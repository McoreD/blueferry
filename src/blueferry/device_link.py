"""One phone's runtime inside the daemon.

A link owns everything that belongs to one phone: its OBEX sessions, its
bearer and profile supervisors, its event sinks, its contact cache and its
BackendOperations. The daemon owns what every phone shares and what only the
default phone has. Every host callback is late-bound through a lambda, so the
daemon may build its links before the default-only components exist.

A link without the full feature set contains its own callback failures: an
exception is logged and goes no further, so a failing secondary phone never
takes the default phone's supervision down with it.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from gi.repository import GLib

from blueferry import config
from blueferry.bearer_supervisor import BearerSupervisor
from blueferry.confirmed_groups import ConfirmedGroupsStore
from blueferry.connectivity import Connectivity
from blueferry.contact_repository import ContactRepository
from blueferry.contact_sync import ContactSync
from blueferry.contacts import ContactsResolver
from blueferry.event_dispatcher import EventDispatcher
from blueferry.group_routes import GroupRoutesStore
from blueferry.history import history_count, mark_event_handles_read
from blueferry.message_backfill import (
    MessageBackfill,
    collect_history,
    history_enabled,
    store_backfill,
)
from blueferry.obex.map_events import MapEventListener
from blueferry.obex.map_query import list_inbox_since
from blueferry.obex.mns_watch import MnsWatch
from blueferry.obex.sessions import SessionManager
from blueferry.profile_supervisor import ProfileSupervisor
from blueferry.read_receipts import ReadReceiptQueue
from blueferry.setup_verification import CONTACTS, MESSAGE_NOTIFICATIONS
from blueferry.starred_threads import StarredThreadsStore

if TYPE_CHECKING:
    from blueferry.backend_operations import BackendDependencies, BackendOperations
    from blueferry.daemon import Daemon
    from blueferry.devices import DeviceEntry

log = logging.getLogger(__name__)

_Callback = Callable[..., None]


class DeviceLink:
    """Everything one phone owns: sessions, supervisors, sinks, caches, operations."""

    def __init__(self, host: Daemon, entry: DeviceEntry) -> None:
        # daemon imports this module, so its module-level helper is imported
        # here rather than at the top.
        from blueferry.daemon import classic_reachable

        self.host = host
        self.entry = entry
        self.mac = entry.mac
        self.adapter = entry.adapter
        self.profile_id = entry.profile_id
        self.is_default = entry.default
        self.configured = config.is_configured_mac(self.mac)
        # The default-only features are wired to config.IPHONE_MAC. A promoted
        # default that local.env has not caught up with stays messages-only
        # until the devices command rewrites local.env.
        self.full_features = (
            self.is_default and self.configured and self.mac == config.IPHONE_MAC
        )
        self.device_path = f"/org/bluez/{self.adapter}/dev_{self.mac.replace(':', '_')}"
        self.events_path = config.phone_events_db(self.profile_id)
        self.contacts_path = config.phone_contacts_db(self.profile_id)
        self.calls_path = config.phone_calls_db(self.profile_id)
        # settings.json keeps every global setting and the default phone's
        # thread-keyed preferences; another phone gets its own document.
        self.settings_path = (
            config.SETTINGS_JSON if self.is_default
            else config.phone_settings_json(self.profile_id)
        )
        self.name = self.mac
        self.operations: BackendOperations | None = None

        self.sessions = SessionManager(self.mac)
        self.read_receipts = ReadReceiptQueue(
            self.sessions,
            submit=host.obex_worker.submit,
            schedule=GLib.timeout_add_seconds,
            cancel=GLib.source_remove,
        )
        self.contacts = ContactsResolver(
            storage=host.storage,
            photos=lambda: host._contact_photos_enabled(),
            path=self.contacts_path,
        )
        self.connectivity = Connectivity()
        self.starred_threads = StarredThreadsStore(self.settings_path, storage=host.storage)
        self.confirmed_groups = ConfirmedGroupsStore(self.settings_path, storage=host.storage)
        self.group_routes = GroupRoutesStore(self.settings_path, storage=host.storage)
        self.events = EventDispatcher(
            self.contacts,
            defer_mark_read=self._contained(self._defer_message_read_path),
            notification_policy=lambda: host.notification_policy.value,
            contacts_only_notifications=lambda: host.notification_policy.contacts_only,
            notification_open_target=lambda *args: host.notification_policy.open_target(*args),
            storage=host.storage,
            history_path=self.events_path,
            on_incoming_message=(
                (lambda: host._verify_setup_task(MESSAGE_NOTIFICATIONS))
                if self.full_features else None
            ),
            perform_ancs_action=(
                (lambda *args: host._perform_ancs_action(*args))
                if self.full_features else None
            ),
            ancs_actions_enabled=(
                (lambda: host._ancs_actions_active()) if self.full_features else None
            ),
            ancs_app_seen=(
                (lambda app_id, title: host.notification_apps.observe(app_id, title))
                if self.full_features else None
            ),
            ancs_app_muted=(
                (lambda app_id: host.notification_apps.is_muted(app_id))
                if self.full_features else None
            ),
            on_call_action=(
                (lambda call_id, action: host._notification_call_action(call_id, action))
                if self.full_features else None
            ),
            contact_photo=(
                (lambda address: host._contact_photo_path(address))
                if self.full_features else None
            ),
            resolve_otp_metadata=(
                (lambda *args, **kwargs: host._resolve_otp_metadata(*args, **kwargs))
                if self.full_features else None
            ),
            plugin_action=(
                (lambda popup: host._plugin_popup_action(popup))
                if self.full_features else None
            ),
            otp_autocopy=lambda: host.otp_settings.enabled,
        )
        self.listener: MapEventListener | None = None
        self.mns_watch: MnsWatch | None = None
        self._mns_reconnect_spent = False
        self.backfill = MessageBackfill(
            enabled=lambda: history_enabled(host.storage),
            session_path=lambda: getattr(self.sessions.map, "path", None),
            submit=lambda *args, **kwargs: host.obex_worker.submit(*args, **kwargs),
            list_inbox=list_inbox_since,
            collect=lambda: collect_history(host.storage, path=self.events_path),
            store=lambda payloads, handles, floor: store_backfill(
                host.storage, payloads, handles, floor, path=self.events_path,
            ),
            resolve_contact=lambda raw: self.contacts.resolve(raw),
            on_changed=self._contained(self._backfill_changed),
            schedule=lambda delay, callback: GLib.timeout_add_seconds(delay, callback),
            cancel=lambda source: GLib.source_remove(source),
        )
        self.contact_sync = ContactSync(
            sessions=self.sessions,
            storage=host.storage,
            contacts=self.contacts,
            submit=lambda *args, **kwargs: host.obex_worker.submit(*args, **kwargs),
            on_refreshed=self._contained(self._contacts_refreshed),
            photos=lambda: host.photo_settings.saved,
            path=self.contacts_path,
        )
        self.bearers = BearerSupervisor(
            self.device_path,
            le_enabled=False,
            on_status=(
                (lambda: host._bearer_status_changed()) if self.full_features
                else (lambda: host._emit_status())
            ),
            on_le_state=(
                (lambda connected: host._observe_le_state(connected))
                if self.full_features else None
            ),
            on_le_dial=(
                (lambda *args: host.solicitation.set_dialing(*args))
                if self.full_features else None
            ),
            on_reconnect_state=lambda: host._emit_status(),
            inbound_le_primed=(
                (lambda: host.solicitation.active()) if self.full_features
                else (lambda: False)
            ),
            le_bond_detection=(
                (lambda: host._le_bond_detection_applies()) if self.full_features
                else (lambda: False)
            ),
            on_le_bond_report=(lambda: host._emit_status()) if self.full_features else None,
            bluez_blocked=lambda: host.bluez_health.unresponsive,
            profile_busy=(
                (lambda: host.phone_audio_route.busy) if self.full_features
                else (lambda: False)
            ),
            on_bluez_error=lambda error: host.bluez_health.report(error),
            on_bluez_ok=lambda: host.bluez_health.report_success(),
        )
        self.profiles = ProfileSupervisor(
            self.sessions,
            host.obex_worker,
            self.connectivity,
            on_ready=self._contained(self._post_sessions_setup),
            on_lost=self._contained(self._profiles_lost),
            on_status=lambda: host._emit_status(),
            on_partial_ready=self._contained(self._post_available_sessions_setup),
            on_attempt_pending=(
                self.bearers.hold_le if self.full_features and config.ANCS_ENABLED else None
            ),
            on_first_attempt_complete=(
                self.bearers.enable_le
                if self.full_features and config.ANCS_ENABLED else None
            ),
            attempt_ready=lambda: classic_reachable(self.bearers, self.sessions),
        )

    def _contained(self, callback: _Callback) -> _Callback:
        """Log and stop a secondary phone's callback failure at the link.

        The full-featured default phone keeps the daemon's existing behaviour.
        """
        if self.full_features:
            return callback

        def run(*args, **kwargs) -> None:
            try:
                callback(*args, **kwargs)
            except Exception:
                log.exception(
                    "%s failed for %s", getattr(callback, "__name__", "callback"), self.mac,
                )

        return run

    # ---- lifecycle -------------------------------------------------------

    def attach_operations(self, dependencies: BackendDependencies) -> None:
        """Give this phone its own BackendOperations over its own sessions."""
        from blueferry.backend_operations import BackendOperations

        self.operations = BackendOperations(self.sessions, dependencies)

    def refresh_name(self) -> None:
        """Read the phone's BlueZ alias; keep the MAC when BlueZ has none."""
        from blueferry import pair_setup

        try:
            self.name = pair_setup.device_name(self.mac, adapter=self.adapter) or self.mac
        except Exception:
            log.debug("could not read the phone name for %s", self.mac, exc_info=True)

    def start(self) -> None:
        """Bring up this phone's Bluetooth supervision."""
        if not self.configured:
            return
        self.refresh_name()
        self.bearers.start()
        self.events.setup()
        self.profiles.start()

    def stop(self) -> None:
        """Stop every part of this phone; one failing part never skips the rest."""
        mns_watch, self.mns_watch = self.mns_watch, None
        listener, self.listener = self.listener, None
        steps: list[tuple[str, Callable[[], object]]] = [
            ("read receipts", self.read_receipts.close),
            ("bearers", self.bearers.stop),
            ("profiles", self.profiles.stop),
            ("contact sync", self.contact_sync.stop),
            ("backfill", self.backfill.stop),
        ]
        if mns_watch is not None:
            steps.append(("MNS watch", mns_watch.stop))
        if listener is not None:
            steps.append(("MAP listener", listener.stop))
        steps += [
            ("event sinks", self.events.stop),
            ("session monitoring", self.sessions.stop_monitoring),
        ]
        for label, step in steps:
            try:
                step()
            except Exception:
                log.warning("could not stop %s for %s", label, self.mac, exc_info=True)

    def close_sessions(self) -> None:
        """Drop local OBEX state on the worker; BlueZ cleans up on owner loss."""
        self.sessions.close_all(remove_remote=False)

    def status(self) -> dict[str, object]:
        from blueferry import pair_setup

        try:
            bonded = pair_setup.bond_status(self.mac, self.adapter, cached=True)
        except Exception:
            bonded = None
        try:
            events = history_count(storage=self.host.storage, path=self.events_path)
        except Exception:
            log.debug("could not count stored events for %s", self.mac, exc_info=True)
            events = 0
        return {
            "id": self.profile_id,
            "mac": self.mac,
            "adapter": self.adapter,
            "name": self.name,
            "default": self.is_default,
            "role": "default" if self.is_default else "secondary",
            "bonded": bool(bonded),
            "connected": bool(self.bearers.bredr_connected),
            "map": self.sessions.map is not None,
            "pbap": self.sessions.pbap is not None,
            "contacts": self.contacts.count(),
            "events": events,
        }

    # ---- storage ---------------------------------------------------------

    def prepare_stores(self) -> None:
        """Prepare this phone's stores under the shared storage key."""
        from blueferry.storage_preparation import prepare_storage

        if self.host.storage is None:
            return
        try:
            prepared = prepare_storage(
                self.host.storage,
                photos=lambda: self.host._contact_photos_enabled(),
                events_path=self.events_path,
                contacts_path=self.contacts_path,
                calls_path=self.calls_path,
                settings_path=self.settings_path,
            )
        except Exception:
            log.warning("could not prepare storage for %s", self.mac, exc_info=True)
            return
        self._apply_storage_preparation(prepared)

    def erase_stores(self, *, discard_damaged: bool = False) -> None:
        """Erase this phone's retained data without touching the storage key."""
        from blueferry.call_history_repository import clear_call_history
        from blueferry.contacts import clear_contact_cache
        from blueferry.history import clear_events

        try:
            clear_events(path=self.events_path, discard_damaged=discard_damaged)
            clear_contact_cache(path=self.contacts_path, discard_damaged=discard_damaged)
            clear_call_history(path=self.calls_path, discard_damaged=discard_damaged)
        except Exception:
            log.warning("could not erase stored data for %s", self.mac, exc_info=True)

    def clear_contact_photos(self) -> bool:
        """Erase this phone's retained contact photos; return whether any existed.

        Raises like ``ContactRepository.clear_photos`` so the caller can keep
        the erase owed and retry it.
        """
        return ContactRepository(self.host.storage, path=self.contacts_path).clear_photos()

    def _apply_storage_preparation(self, prepared) -> None:
        if self.full_features:
            self.host._clear_photo_files()
        self.contacts.adopt_cache(prepared.contacts)
        self.contact_sync.storage_prepared()
        if self.full_features and self.host.call_history is not None:
            self.host.call_history.adopt(prepared.call_history)
        if prepared.has_messages and self.full_features:
            self.host._mark_setup_task(MESSAGE_NOTIFICATIONS)
        if self.full_features:
            self.host._settle_contact_photos()

    def _on_storage_changed(self) -> None:
        if self.full_features:
            self.host._clear_photo_files()
            if self.host.storage.status.can_write and self.contacts.count() > 0:
                self.host._mark_setup_task(CONTACTS)
        self.contact_sync.storage_changed()
        if self.full_features and self.host.call_history is not None:
            self.host.call_history.storage_changed()
        if self.full_features and self.host.notification_log is not None:
            self.host.notification_log.storage_changed()
        if self.full_features:
            self.host.notification_apps.storage_changed()
        # Unlocking (or enabling) history catches up on what MAP missed.
        self.backfill.request("storage changed")
        self.host._emit_status()

    # ---- per-phone callbacks --------------------------------------------

    def _post_available_sessions_setup(self) -> None:
        """Start consumers for whichever OBEX profiles are currently live."""
        self.contact_sync.profiles_available()
        if self.full_features and self.host.call_history is not None:
            self.host.call_history.profiles_available()
        # Wire up MAP MNS listener. Resolve through the current cache;
        # contacts refreshes in place.
        if self.sessions.map is not None and self.listener is None:
            self.listener = MapEventListener(
                sessions=self.sessions,
                on_sms=self._contained(self._map_message),
                on_read=self._contained(self._message_read),
                resolve_contact=lambda raw: self.contacts.resolve(raw),
                submit_obex=self.host.obex_worker.submit,
            )
            self.listener.start()
            self.mns_watch = MnsWatch(
                self.mac,
                on_missing=self._contained(self._mns_missing),
                on_present=self._contained(self._mns_present),
            )
            self.mns_watch.start()
            self.backfill.request("MAP connected")

    def _post_sessions_setup(self) -> None:
        """Finish setup once both MAP and PBAP are live."""
        self._post_available_sessions_setup()
        if self.full_features:
            self.host._sync_solicitation()
            # Only when tethering and automatic tethering are both enabled, and
            # never ahead of MAP/PBAP.
            self.host.tether.maybe_autoconnect()
        log.info(
            "=== %s ready (contacts=%d, sinks=%s) ===",
            self.name, self.contacts.count(), self.events.names,
        )

    def _profiles_lost(self, _reason: str) -> None:
        """Stop consumers that hold objects belonging to old sessions."""
        if self.full_features:
            self.host.solicitation.set_needed(True)
        self.backfill.stop()
        if self.mns_watch is not None:
            self.mns_watch.stop()
            self.mns_watch = None
        if self.listener is not None:
            self.listener.stop()
            self.listener = None

    def _map_message(self, event) -> None:
        """A live MNS message; a copy the backfill already stored only notifies."""
        self.events.message(event, persist=self.backfill.live_message(event))

    def _message_read(self, handle: str) -> None:
        self.events.message_read(handle)
        if mark_event_handles_read(
            [handle], storage=self.host.storage, path=self.events_path,
        ):
            self._emit_history_changed()

    def _defer_message_reads(self, session_path: str, handles: Sequence[str]) -> None:
        session = self.sessions.map
        if session is None or session_path != session.path:
            return
        for handle in handles:
            self.events.message_read(handle)
        self.read_receipts.defer(session_path, handles)

    def _defer_message_read_path(self, path: str) -> None:
        session_path, _, handle = path.rpartition("/")
        self._defer_message_reads(session_path, [handle])

    def _backfill_changed(self) -> None:
        self._emit_history_changed()

    def _mns_present(self) -> None:
        self._mns_reconnect_spent = False
        self.backfill.request("MAP notifications connected")

    def _mns_missing(self, reason: str) -> None:
        """Recreate MAP, whose registration is what makes the iPhone open MNS."""
        if self._mns_reconnect_spent:
            log.warning(
                "%s again after reconnecting MAP; new messages will not arrive "
                "until the iPhone reconnects",
                reason,
            )
            return
        self._mns_reconnect_spent = True
        log.warning("%s; reconnecting MAP", reason)
        self.profiles.reconnect(reason)

    def _contacts_refreshed(self) -> None:
        """GLib-side follow-up after a pull replaced the contact cache."""
        if self.full_features:
            # Completing PullAll proves that the iPhone granted Sync Contacts,
            # even when its phonebook is empty.
            self.host._mark_setup_task(CONTACTS)
            self.host._retire_photo_files()
        service = self.host._dbus_service
        if service is not None:
            service.operations.invalidate_conversations()
            service.emit_history_changed()
        self.host._emit_status()

    def _emit_history_changed(self) -> None:
        service = self.host._dbus_service
        if service is not None:
            service.emit_history_changed()
