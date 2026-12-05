"""Route Messages1 calls to the phone that owns the key, id or address.

The router sits between dbus_service.MessagesService and each phone's
BackendOperations. A key, contact id or address that carries a
`dev:<profile_id>/` prefix belongs to that phone; everything else belongs to
the default phone, so an older client keeps its meaning. A device-scoped call
with an empty device merges every phone.

Prefixed input is checked against the phones the router was built with, and
only the stripped key reaches that phone's operations:

- `dev:<profile_id>/` of a phone outside the registry is `NotFound`, and so
  is any other text that starts with `dev:` but does not name a phone.
- A prefix naming the default phone itself is accepted and routes to the
  default phone, whose replies keep their unprefixed keys.
- A key may carry one prefix only: a nested `dev:` after the prefix is
  `NotFound`, so input never reaches one phone's store through another.

GetContactPhoto and GetContactCardPhotos document no `NotFound`; there an
address or id of an unknown phone answers like any other unknown one, with
empty bytes or a left-out id.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from blueferry import devices
from blueferry.errors import ConfirmationRequiredError, NotFoundError, NotReadyError
from blueferry.global_search import normalize_query
from blueferry.limits import (
    MAX_CONTACT_PHOTO_BATCH,
    MAX_CONTACT_PHOTO_BATCH_BYTES,
    MAX_CONTACT_RESULTS,
    MAX_EVENT_QUERY_LIMIT,
    MAX_SEARCH_RESULTS,
    MAX_THREAD_DELETE_COUNT,
    MAX_THREAD_QUERY_LIMIT,
)
from blueferry.storage_security import STORAGE_POLICIES
from blueferry.threads import bound_thread_response, timestamp_order

log = logging.getLogger(__name__)

_SEARCH_SECTIONS = ("conversations", "messages", "contacts", "calls")
# Sections whose hits are ordered by time; the others keep phone order.
_TIMED_SECTIONS = frozenset({"conversations", "messages"})
# Fields that name a thread, contact or address another phone owns.
_QUALIFIED_FIELDS = ("key", "thread_key", "id", "address")
_QUALIFIED_LISTS = ("aliases", "phones", "emails")
_Reply = Callable[[dict], None]
_Failure = Callable[[Exception], None]


@dataclass(frozen=True, slots=True)
class DeviceManagement:
    """Registry and link actions the router needs from the daemon."""

    list_devices: Callable[[], list[dict]]
    set_default: Callable[[str], dict]
    remove: Callable[[str], dict]
    reconnect: Callable[[str], str]
    # remove_async(identifier, reply, failure): the same removal with its
    # blocking BlueZ and file steps off the main loop.
    remove_async: Callable[[str, _Reply, _Failure], None] | None = None


class DeviceOperations:
    """The operations object MessagesService holds when several phones exist."""

    def __init__(self, links: Sequence[Any], *, management: DeviceManagement) -> None:
        self._links = tuple(links)
        self._management = management
        self._by_id = {link.profile_id: link for link in self._links if link.profile_id}
        default = next((link for link in self._links if link.is_default), None)
        if default is None or default.operations is None:
            raise ValueError("the default phone needs its operations first")
        self._default = default

    # ---- default-phone passthrough ---------------------------------------

    @property
    def dependencies(self):
        return self._default.operations.dependencies

    @property
    def sessions(self):
        return self._default.sessions

    def __getattr__(self, name: str):
        # Only reached for names this class does not define, so an older
        # client's Send, ListThreads, GetStatus and the rest answer for the
        # default phone exactly as before.
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._default.operations, name)

    # ---- routing helpers -------------------------------------------------

    def _live(self) -> list[Any]:
        """Every phone with operations, the default phone first."""
        return [self._default, *(
            link for link in self._links
            if link is not self._default and link.operations is not None
        )]

    def _link_for(self, key: object) -> tuple[Any, str]:
        """(link, unqualified key) for a thread key, contact id or address."""
        text = str(key)
        profile_id, plain = devices.split_key(text)
        if not profile_id:
            if text.startswith(devices.DEVICE_KEY_PREFIX):
                raise NotFoundError("unknown phone")
            return self._default, text
        link = self._by_id.get(profile_id)
        if link is None or link.operations is None:
            raise NotFoundError("unknown phone")
        if plain.startswith(devices.DEVICE_KEY_PREFIX):
            raise NotFoundError("unknown phone")
        return link, plain

    def _operations_for(self, key: object):
        link, plain = self._link_for(key)
        return link.operations, plain

    def _group(self, keys: Iterable[object]) -> list[tuple[Any, list[str]]]:
        """Group keys by the phone that owns them, in first-seen order."""
        grouped: dict[int, tuple[Any, list[str]]] = {}
        for key in keys:
            link, plain = self._link_for(key)
            grouped.setdefault(id(link), (link, []))[1].append(plain)
        return list(grouped.values())

    def _selected(self, device: str) -> list[Any]:
        """The links a device-scoped call reads: all of them, or one."""
        selected = str(device or "").strip()
        if not selected:
            return self._live()
        link = self._by_id.get(selected)
        if link is None:
            normalized = selected.upper()
            link = next((item for item in self._links if item.mac == normalized), None)
        if link is None or link.operations is None:
            raise NotFoundError("unknown phone")
        return [link]

    def _read(self, device: str, read: Callable[[Any], Any]) -> list[tuple[Any, Any]]:
        """`(link, answer)` per selected phone.

        For all phones a secondary phone that fails is logged and left out,
        so it never blocks the default phone's answer.
        """
        links = self._selected(device)
        merged = not str(device or "").strip()
        answers: list[tuple[Any, Any]] = []
        for link in links:
            try:
                answers.append((link, read(link)))
            except Exception as error:
                if not merged or link is self._default:
                    raise
                log.warning("leaving %s out of an all-phones answer: %s", link.mac, error)
        return answers

    def _present(self, link: Any, item: object) -> object:
        """Add the phone's identity and qualify its keys for another phone."""
        if not isinstance(item, Mapping):
            return item
        presented = dict(item)
        presented["device"] = link.profile_id
        presented["device_name"] = link.name
        if link.is_default:
            return presented
        for field in _QUALIFIED_FIELDS:
            value = presented.get(field)
            if isinstance(value, str) and value:
                presented[field] = devices.qualified_key(link.profile_id, value)
        for field in _QUALIFIED_LISTS:
            values = presented.get(field)
            if isinstance(values, list):
                presented[field] = [
                    devices.qualified_key(link.profile_id, value)
                    if isinstance(value, str) and value else value
                    for value in values
                ]
        return presented

    def _present_other(self, link: Any, item: object) -> object:
        """The default phone's answer stays exactly what an older client gets."""
        return item if link.is_default else self._present(link, item)

    @staticmethod
    def _event_order(event: Mapping[str, Any]) -> float:
        return timestamp_order(str(event.get("timestamp") or event.get("seen_at") or ""))

    # ---- routed by key ---------------------------------------------------

    def send_to_thread(
        self, thread_key: str, body: str, confirm_group, success, failure,
        *, expected_group_token: str = "", refresh=None,
    ):
        operations, plain = self._operations_for(thread_key)
        return operations.send_to_thread(
            plain, body, confirm_group, success, failure,
            expected_group_token=expected_group_token, refresh=refresh,
        )

    def mark_thread_read(self, thread_key: str) -> int:
        operations, plain = self._operations_for(thread_key)
        return operations.mark_thread_read(plain)

    def set_thread_starred(self, thread_key: str, starred: bool) -> bool:
        operations, plain = self._operations_for(thread_key)
        return operations.set_thread_starred(plain, starred)

    def _deletion_valid(self, thread_keys, confirmed: bool) -> bool:
        """Whether the default phone would accept this request's shape."""
        return (
            bool(confirmed)
            and not isinstance(thread_keys, str | bytes)
            and 1 <= len(thread_keys) <= MAX_THREAD_DELETE_COUNT
        )

    def delete_threads(self, thread_keys, confirmed: bool) -> int:
        if not self._deletion_valid(thread_keys, confirmed):
            return self._default.operations.delete_threads(thread_keys, confirmed)
        return sum(
            link.operations.delete_threads(keys, confirmed)
            for link, keys in self._group(thread_keys)
        )

    def delete_threads_async(
        self, submit, thread_keys, confirmed: bool, success, failure,
    ) -> None:
        if not self._deletion_valid(thread_keys, confirmed):
            # The default phone refuses it with its own error.
            self._default.operations.delete_threads_async(
                submit, thread_keys, confirmed, success, failure,
            )
            return
        # Every key is resolved to a known phone before any phone deletes.
        pending = self._group(thread_keys)
        totals: list[int] = []

        def run(index: int) -> None:
            link, keys = pending[index]

            def deleted(count: int) -> None:
                totals.append(int(count))
                if index + 1 == len(pending):
                    success(sum(totals))
                    return
                # A later phone's refusal arrives inside the earlier phone's
                # callback, so it is reported rather than raised.
                try:
                    run(index + 1)
                except Exception as error:
                    failure(error)

            link.operations.delete_threads_async(submit, keys, confirmed, deleted, failure)

        run(0)

    def set_group_participants(self, thread_key: str, recipients) -> dict:
        link, plain = self._link_for(thread_key)
        return self._present_other(
            link, link.operations.set_group_participants(plain, recipients),
        )

    def set_group_participants_async(
        self, submit, thread_key: str, recipients, success, failure,
    ) -> None:
        link, plain = self._link_for(thread_key)
        link.operations.set_group_participants_async(
            submit, plain, recipients,
            lambda thread: success(self._present_other(link, thread)), failure,
        )

    def contact_card(self, contact_id: str):
        link, plain = self._link_for(contact_id)
        document, photo = link.operations.contact_card(plain)
        return self._present_other(link, document), photo

    def contact_card_photos(self, contact_ids) -> dict[str, bytes]:
        if isinstance(contact_ids, str | bytes) or len(contact_ids) > MAX_CONTACT_PHOTO_BATCH:
            return self._default.operations.contact_card_photos(contact_ids)
        grouped: dict[int, tuple[Any, list[str], dict[str, str]]] = {}
        for contact_id in contact_ids:
            try:
                link, plain = self._link_for(contact_id)
            except NotFoundError:
                # Like a stale id: left out, never an error.
                continue
            entry = grouped.setdefault(id(link), (link, [], {}))
            entry[1].append(plain)
            entry[2].setdefault(plain, str(contact_id))
        if not grouped:
            return self._default.operations.contact_card_photos([])
        photos: dict[str, bytes] = {}
        budget = MAX_CONTACT_PHOTO_BATCH_BYTES
        for link, ids, asked in grouped.values():
            for card_id, photo in link.operations.contact_card_photos(ids).items():
                if len(photo) > budget:
                    continue
                photos[asked.get(str(card_id), str(card_id))] = photo
                budget -= len(photo)
        return photos

    def contact_photo(self, address: str) -> bytes:
        try:
            operations, plain = self._operations_for(address)
        except NotFoundError:
            # Like an unknown address: no photo, never an error.
            return b""
        return operations.contact_photo(plain)

    # ---- every phone -----------------------------------------------------

    def sync_contacts(self, success, failure) -> None:
        """One reply: the summed count once any phone synced.

        A phone that is away does not fail the others' sync. Only when every
        phone fails does the caller get an error, the default phone's first.
        """
        pending = self._live()
        counts: list[int] = []
        errors: list[tuple[bool, Exception]] = []

        def settle() -> None:
            if len(counts) + len(errors) != len(pending):
                return
            if counts:
                success(sum(counts))
                return
            errors.sort(key=lambda item: not item[0])
            failure(errors[0][1])

        for link in pending:
            answered = {"done": False}

            def done(count: int, answered=answered) -> None:
                if answered["done"]:
                    return
                answered["done"] = True
                counts.append(int(count))
                settle()

            def failed(error: Exception, answered=answered, link=link) -> None:
                if answered["done"]:
                    return
                answered["done"] = True
                if link is not self._default:
                    log.warning("contact sync failed for %s: %s", link.mac, error)
                errors.append((link is self._default, error))
                settle()

            try:
                link.operations.sync_contacts(done, failed)
            except Exception as error:
                failed(error)

    def clear_history(self, confirmed: bool) -> None:
        if not confirmed:
            raise ConfirmationRequiredError(
                "history deletion requires explicit confirmation"
            )
        self._default.operations.clear_history(confirmed)
        for link in self._others():
            link.operations.clear_history(confirmed)

    def _others(self) -> list[Any]:
        return [link for link in self._live() if link is not self._default]

    def _erase_others(self, *, discard_damaged: bool = False) -> None:
        for link in self._links:
            if link is not self._default:
                link.erase_stores(discard_damaged=discard_damaged)

    def _prepare_others(self) -> None:
        for link in self._links:
            if link is not self._default:
                link.prepare_stores()
                if link.operations is not None:
                    link.operations.invalidate_conversations()

    def _claim_storage(self):
        """Refuse a key change the default phone would refuse, before any erase."""
        storage = self.dependencies.storage
        if storage is None:
            raise NotReadyError("local storage is unavailable")
        if storage.busy and not storage.cancel_passive_request():
            raise NotReadyError("a desktop wallet request is already pending")
        return storage

    def reset_storage_async(self, submit, success, failure, *, confirmed: bool) -> None:
        if not confirmed:
            raise ConfirmationRequiredError(
                "local storage reset requires explicit confirmation"
            )
        storage = self._claim_storage()
        storage.require_known_policy()
        # Erase before the shared key goes, as the default phone does.
        self._erase_others(discard_damaged=True)

        def succeeded(payload):
            self._prepare_others()
            success(payload)

        self._default.operations.reset_storage_async(
            submit, succeeded, failure, confirmed=confirmed,
        )

    def _policy_changes(self, policy: str | None) -> bool:
        """Whether this request switches the shared policy, which erases data."""
        if policy is None:
            return False
        storage = self.dependencies.storage
        selected = str(policy).strip().casefold()
        if storage is None or selected not in STORAGE_POLICIES:
            # The default phone refuses it with its own error.
            return False
        storage.require_known_policy()
        return selected != storage.status.policy

    def change_storage_async(self, submit, success, failure, *, policy=None) -> None:
        # An unlock or an unchanged policy keeps every phone's data; only a
        # policy switch erases, and the other phones go first, as on the
        # default phone, so no store mixes plaintext and ciphertext.
        if self._policy_changes(policy):
            self._claim_storage()
            self._erase_others()

        def succeeded(payload):
            self._prepare_others()
            success(payload)

        self._default.operations.change_storage_async(
            submit, succeeded, failure, policy=policy,
        )

    def retry_storage_async(self, submit, success, failure, *, initialize: bool = False):
        def succeeded(payload):
            self._prepare_others()
            success(payload)

        self._default.operations.retry_storage_async(
            submit, succeeded, failure, initialize=initialize,
        )

    def prepare_conversations(self, submit, ready, failure, retry=None) -> None:
        """Prepare every phone's projection; only the default phone's failure fails.

        A secondary phone that cannot be read is logged and its own calls
        answer with its own error later, so it never blocks the default phone.
        """
        pending = self._live()
        state = {"remaining": len(pending), "failed": False}

        def finish() -> None:
            state["remaining"] -= 1
            if state["remaining"] == 0 and not state["failed"]:
                ready()

        for link in pending:
            answered = {"done": False}

            def done(answered=answered) -> None:
                if not answered["done"]:
                    answered["done"] = True
                    finish()

            def failed(error: Exception, answered=answered, link=link) -> None:
                if answered["done"]:
                    return
                answered["done"] = True
                if link is self._default:
                    if not state["failed"]:
                        state["failed"] = True
                        failure(error)
                    return
                log.warning("could not prepare conversations for %s: %s", link.mac, error)
                finish()

            try:
                link.operations.prepare_conversations(submit, done, failed, retry)
            except Exception as error:
                failed(error)

    def invalidate_conversations(self) -> None:
        for link in self._live():
            link.operations.invalidate_conversations()

    def hold_roster_warnings(self, submit) -> None:
        for link in self._live():
            link.operations.hold_roster_warnings(submit)

    # ---- device management ----------------------------------------------

    def list_devices(self) -> list[dict]:
        return self._management.list_devices()

    def set_default_device(self, identifier: str) -> dict:
        return self._management.set_default(identifier)

    def remove_device(self, identifier: str) -> dict:
        return self._management.remove(identifier)

    def remove_device_async(self, identifier: str, reply, failure) -> None:
        remove_async = getattr(self._management, "remove_async", None)
        if remove_async is None:
            reply(self._management.remove(identifier))
            return
        remove_async(identifier, reply, failure)

    def reconnect_device(self, identifier: str) -> str:
        return self._management.reconnect(identifier)

    # ---- device-scoped and merged reads ---------------------------------

    def list_threads_for_device(self, device: str, limit: int) -> list[dict]:
        bounded = max(1, min(int(limit), MAX_THREAD_QUERY_LIMIT))
        threads = [
            self._present(link, thread)
            for link, answer in self._read(
                device, lambda link: link.operations.list_threads(bounded),
            )
            for thread in answer
        ]
        # Each phone's order: starred first, then newest first.
        threads.sort(
            key=lambda item: (
                bool(item.get("starred")),
                timestamp_order(str(item.get("last_ts") or "")),
            ),
            reverse=True,
        )
        return bound_thread_response(threads[:bounded])

    def list_events_for_device(self, device: str, kinds, limit: int) -> list[dict]:
        bounded = max(1, min(int(limit), MAX_EVENT_QUERY_LIMIT))
        selected_kinds = list(kinds)
        events = [
            self._present(link, event)
            for link, answer in self._read(
                device, lambda link: link.operations.list_events(selected_kinds, bounded),
            )
            for event in answer
        ]
        # The newest across phones, in ListEvents' oldest-first order.
        events.sort(key=self._event_order, reverse=True)
        newest = events[:bounded]
        newest.reverse()
        return newest

    def _search_limit(self, limit: int) -> int:
        return max(1, min(int(limit), MAX_SEARCH_RESULTS))

    def _merge_search(
        self, query: str, bounded: int, answers: Sequence[tuple[Any, object]],
    ) -> dict:
        merged: dict[str, dict[str, Any]] = {
            name: {"total": 0, "results": [], "available": False}
            for name in _SEARCH_SECTIONS
        }
        selected_query = normalize_query(query)
        for link, result in answers:
            if not isinstance(result, Mapping):
                continue
            if link is self._default and isinstance(result.get("query"), str):
                selected_query = result["query"]
            for name in _SEARCH_SECTIONS:
                group = result.get(name)
                if not isinstance(group, Mapping):
                    continue
                merged[name]["total"] += int(group.get("total") or 0)
                merged[name]["available"] = bool(
                    merged[name]["available"] or group.get("available")
                )
                merged[name]["results"].extend(
                    self._present(link, item) for item in group.get("results") or []
                )
        for name in _SEARCH_SECTIONS:
            results = merged[name]["results"]
            if name in _TIMED_SECTIONS:
                results.sort(
                    key=lambda item: timestamp_order(str(item.get("timestamp") or "")),
                    reverse=True,
                )
            merged[name]["results"] = results[:bounded]
        return {"query": selected_query, "limit": bounded, **merged}

    def search_for_device(self, device: str, query: str, limit: int) -> dict:
        bounded = self._search_limit(limit)
        return self._merge_search(query, bounded, self._read(
            device, lambda link: link.operations.search(query, bounded),
        ))

    def search_for_device_async(
        self, submit, device: str, query: str, limit: int, reply, failure,
    ) -> None:
        """Search each selected phone in turn on `submit`'s worker, then merge.

        Call `prepare_conversations` first, as for `search_async`.
        """
        bounded = self._search_limit(limit)
        links = self._selected(device)
        merged = not str(device or "").strip()
        answers: list[tuple[Any, object]] = []

        def run(index: int) -> None:
            if index == len(links):
                try:
                    result = self._merge_search(query, bounded, answers)
                except Exception as error:
                    failure(error)
                    return
                reply(result)
                return
            link = links[index]

            def answered(result: object) -> None:
                answers.append((link, result))
                run(index + 1)

            def failed(error: Exception) -> None:
                if merged and link is not self._default:
                    log.warning("leaving %s out of a search: %s", link.mac, error)
                    run(index + 1)
                    return
                failure(error)

            try:
                link.operations.search_async(query, bounded, submit, answered, failed)
            except Exception as error:
                if index == 0 and not (merged and link is not self._default):
                    raise
                failed(error)

        run(0)

    def find_contacts_for_device(self, device: str, query: str) -> list[dict]:
        found = [
            self._present(link, record)
            for link, answer in self._read(
                device, lambda link: link.operations.find_contacts(query),
            )
            for record in answer
        ]
        return found[:MAX_CONTACT_RESULTS]

    def list_contacts_for_device(self, device: str, offset: int, limit: int) -> list[dict]:
        # One page per phone, the default phone first.
        return [
            self._present(link, record)
            for link, answer in self._read(
                device, lambda link: link.operations.list_contacts(offset, limit),
            )
            for record in answer
        ]

    def list_contact_cards_for_device(
        self, device: str, offset: int, limit: int, query: str,
    ) -> dict:
        cards: list[object] = []
        total = 0
        for link, page in self._read(
            device, lambda link: link.operations.list_contact_cards(offset, limit, query),
        ):
            total += int(page.get("total") or 0)
            cards.extend(self._present(link, card) for card in page.get("contacts") or [])
        return {
            "contacts": cards,
            "total": total,
            "offset": max(0, int(offset)),
            "query": " ".join(str(query).split()),
        }
