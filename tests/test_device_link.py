"""One phone's runtime: its own sessions, supervisors, sinks and caches."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from blueferry import config, pair_setup
from blueferry.device_link import DeviceLink
from blueferry.devices import DeviceEntry

_DEFAULT_ID = "11111111-1111-4111-8111-111111111111"
_SECOND_ID = "22222222-2222-4222-8222-222222222222"
_DEFAULT_MAC = "02:00:00:00:00:01"
_SECOND_MAC = "02:00:00:00:00:02"


class _Host:
    """The daemon services a link reads, without a Daemon instance."""

    def __init__(self) -> None:
        self.obex_worker = SimpleNamespace(submit=lambda *args, **kwargs: None)
        self.storage = None
        self.photo_settings = SimpleNamespace(saved=False, enabled=False, known=False)
        self.notification_policy = SimpleNamespace(
            value="messages", contacts_only=False, open_target=lambda *args: None,
        )
        self.notification_apps = SimpleNamespace(
            observe=lambda *args: None, is_muted=lambda app_id: False,
        )
        self.otp_settings = SimpleNamespace(enabled=False)
        self.bluez_health = SimpleNamespace(
            unresponsive=False, report=lambda error: None, report_success=lambda: None,
        )
        self.solicitation = SimpleNamespace(
            set_dialing=lambda *args: None, active=lambda: False,
            set_needed=lambda value: None,
        )
        self.phone_audio_route = SimpleNamespace(busy=False)
        self.tether = SimpleNamespace(maybe_autoconnect=lambda: None)
        self.call_history = None
        self.notification_log = None
        self._dbus_service = None
        self._contact_photos_enabled = lambda: False
        self._emit_status = lambda: None
        self._verify_setup_task = lambda task: None
        self._perform_ancs_action = lambda *args: None
        self._ancs_actions_active = lambda: False
        self._notification_call_action = lambda call_id, action: None
        self._contact_photo_path = lambda address: None
        self._resolve_otp_metadata = lambda *args, **kwargs: None
        self._plugin_popup_action = lambda popup: None
        self._bearer_status_changed = lambda: None
        self._observe_le_state = lambda connected: None
        self._le_bond_detection_applies = lambda: False
        self._sync_solicitation = lambda: None
        self._mark_setup_task = lambda task: False
        self._retire_photo_files = lambda: None
        self._clear_photo_files = lambda: None
        self._settle_contact_photos = lambda: None


@pytest.fixture
def host():
    return _Host()


def _secondary() -> DeviceEntry:
    return DeviceEntry(_SECOND_MAC, _SECOND_ID, "hci0", False)


def test_a_secondary_link_owns_its_own_sessions_and_paths(isolated_state, host):
    link = DeviceLink(host, _secondary())

    assert link.sessions.device_mac == _SECOND_MAC
    assert link.device_path == "/org/bluez/hci0/dev_02_00_00_00_00_02"
    assert link.events_path == config.phone_events_db(_SECOND_ID)
    assert link.contacts_path == config.phone_contacts_db(_SECOND_ID)
    assert link.settings_path == config.phone_settings_json(_SECOND_ID)
    assert link.events.history_path == link.events_path
    assert link.is_default is False
    assert link.full_features is False
    assert link.operations is None


def test_a_secondary_link_never_wires_default_only_features(isolated_state, host):
    link = DeviceLink(host, _secondary())

    assert link.events.perform_ancs_action is None
    assert link.events.on_call_action is None
    assert link.events.contact_photo is None
    assert link.events.ancs_app_seen is None


def test_the_default_link_keeps_the_full_feature_set(isolated_state, host, monkeypatch):
    monkeypatch.setattr(config, "IPHONE_MAC", _DEFAULT_MAC)
    entry = DeviceEntry(_DEFAULT_MAC, _DEFAULT_ID, "hci0", True)

    link = DeviceLink(host, entry)

    assert link.full_features is True
    assert link.settings_path == config.SETTINGS_JSON
    assert link.events.perform_ancs_action is not None
    assert link.events.contact_photo is not None


def test_a_promoted_default_stays_messages_only(isolated_state, host, monkeypatch):
    monkeypatch.setattr(config, "IPHONE_MAC", _DEFAULT_MAC)
    entry = DeviceEntry(_SECOND_MAC, _SECOND_ID, "hci0", True)

    assert DeviceLink(host, entry).full_features is False


def test_status_reports_this_phone(isolated_state, host, monkeypatch):
    monkeypatch.setattr(pair_setup, "bond_status", lambda *args, **kwargs: True)
    monkeypatch.setattr(pair_setup, "device_name", lambda *args, **kwargs: "Test iPhone")
    link = DeviceLink(host, _secondary())
    link.refresh_name()

    status = link.status()

    assert status["id"] == _SECOND_ID
    assert status["mac"] == _SECOND_MAC
    assert status["name"] == "Test iPhone"
    assert status["role"] == "secondary"
    assert status["default"] is False
    assert status["bonded"] is True
    assert status["map"] is False
    assert status["pbap"] is False
    assert status["contacts"] == 0
    assert status["events"] == 0


def test_an_unconfigured_install_has_an_inert_link(isolated_state, host):
    link = DeviceLink(host, DeviceEntry(config.PLACEHOLDER_MAC, "", "hci0", True))

    assert link.configured is False
    assert link.full_features is False
    assert link.events_path == config.EVENTS_DB
    link.start()  # must not touch Bluetooth
    assert link.bearers is not None


def test_read_receipts_go_to_the_links_own_queue(isolated_state, host):
    link = DeviceLink(host, _secondary())
    deferred = []
    link.sessions.map = SimpleNamespace(path="/session1")
    link.read_receipts = SimpleNamespace(
        defer=lambda path, handles: deferred.append((path, list(handles))),
    )
    link.events.message_read = lambda handle: None

    link._defer_message_read_path("/session1/message7")

    assert deferred == [("/session1", ["message7"])]


def test_a_link_erases_only_its_own_contact_photos(isolated_state, host, monkeypatch):
    from blueferry import device_link

    cleared = []

    class _Repository:
        def __init__(self, storage, *, path):
            self.path = path

        def clear_photos(self):
            cleared.append(self.path)
            return True

    monkeypatch.setattr(device_link, "ContactRepository", _Repository)
    link = DeviceLink(host, _secondary())

    assert link.clear_contact_photos() is True
    assert cleared == [config.phone_contacts_db(_SECOND_ID)]


def test_a_secondary_link_never_enables_le(isolated_state, host, monkeypatch):
    monkeypatch.setattr(config, "ANCS_ENABLED", True)
    link = DeviceLink(host, _secondary())

    assert link.bearers._le_enabled is False
    assert link.profiles._on_attempt_pending is None
    assert link.profiles._on_first_attempt_complete is None


def test_a_secondary_link_contains_its_callback_failures(isolated_state, host, caplog):
    link = DeviceLink(host, _secondary())

    def broken() -> None:
        raise RuntimeError("secondary consumer failed")

    link.contact_sync.profiles_available = broken
    link.backfill.stop = broken

    link.profiles._on_ready()
    link.profiles._on_partial_ready()
    link.profiles._on_lost("MAP session disappeared")

    assert "secondary consumer failed" in caplog.text
    assert _SECOND_MAC in caplog.text


def test_a_failing_stop_step_never_skips_the_others(isolated_state, host):
    link = DeviceLink(host, _secondary())
    stopped = []

    def broken() -> None:
        raise RuntimeError("bearer watch already gone")

    link.bearers.stop = broken
    link.profiles.stop = lambda: stopped.append("profiles")
    link.events.stop = lambda: stopped.append("events")
    link.sessions.stop_monitoring = lambda: stopped.append("sessions")

    link.stop()

    assert stopped == ["profiles", "events", "sessions"]


def test_status_survives_an_unreadable_history(isolated_state, host, monkeypatch):
    from blueferry import device_link

    def unreadable(**_kwargs):
        raise OSError("database is locked")

    monkeypatch.setattr(pair_setup, "bond_status", lambda *args, **kwargs: None)
    monkeypatch.setattr(device_link, "history_count", unreadable)

    assert DeviceLink(host, _secondary()).status()["events"] == 0
