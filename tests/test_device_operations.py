"""The router between Messages1 and each phone's BackendOperations."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from blueferry import devices
from blueferry.device_operations import DeviceOperations
from blueferry.errors import NotFoundError, NotReadyError

_DEFAULT_ID = "11111111-1111-4111-8111-111111111111"
_SECOND_ID = "22222222-2222-4222-8222-222222222222"
_DEFAULT_MAC = "02:00:00:00:00:01"
_SECOND_MAC = "02:00:00:00:00:02"


class _Operations:
    """Records calls and answers with whatever the test queued."""

    def __init__(self, **answers) -> None:
        self.calls: list[tuple] = []
        self.answers = answers
        self.dependencies = SimpleNamespace(storage=None)

    def _record(self, name: str, *args, **kwargs):
        self.calls.append((name, args, kwargs))
        answer = self.answers.get(name)
        return answer(*args, **kwargs) if callable(answer) else answer

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        return lambda *args, **kwargs: self._record(name, *args, **kwargs)

    def names(self) -> list[str]:
        return [call[0] for call in self.calls]


def _link(profile_id: str, mac: str, *, default: bool, operations) -> SimpleNamespace:
    return SimpleNamespace(
        profile_id=profile_id, mac=mac, name=f"Phone {mac[-2:]}", is_default=default,
        operations=operations,
        erase_stores=lambda **kwargs: operations._record("erase_stores", **kwargs),
        prepare_stores=lambda: operations._record("prepare_stores"),
    )


@pytest.fixture
def router():
    default_ops = _Operations(
        list_threads=[{"key": "address:+15551111111", "last_ts": "2026-12-01T10:00:00+00:00"}],
        list_events=[{"kind": "sms_received", "timestamp": "2026-12-01T10:00:00+00:00"}],
        find_contacts=[{"name": "Alice", "address": "+15551111111"}],
        list_contacts=[{"name": "Alice", "phones": ["+15551111111"], "emails": []}],
        list_contact_cards={
            "contacts": [{"id": "abc123", "name": "Alice"}], "total": 1,
            "offset": 0, "query": "",
        },
        search={
            "query": "ali", "limit": 20,
            "conversations": {
                "total": 1, "results": [{"thread_key": "address:+15551111111"}],
                "available": True,
            },
            "messages": {"total": 0, "results": [], "available": True},
            "contacts": {"total": 1, "results": [{"id": "abc123"}], "available": True},
            "calls": {"total": 0, "results": [], "available": False},
        },
        sync_contacts=lambda success, failure: success(3),
        prepare_conversations=lambda submit, ready, failure, retry=None: ready(),
    )
    second_ops = _Operations(
        list_threads=[{"key": "address:+15552222222", "last_ts": "2026-12-02T10:00:00+00:00"}],
        list_events=[{"kind": "sms_received", "timestamp": "2026-12-02T10:00:00+00:00"}],
        find_contacts=[{"name": "Bob", "address": "+15552222222"}],
        list_contacts=[{"name": "Bob", "phones": ["+15552222222"], "emails": []}],
        list_contact_cards={
            "contacts": [{"id": "def456", "name": "Bob"}], "total": 1,
            "offset": 0, "query": "",
        },
        search={
            "query": "ali", "limit": 20,
            "conversations": {
                "total": 2, "results": [{"thread_key": "address:+15552222222"}],
                "available": True,
            },
            "messages": {"total": 0, "results": [], "available": True},
            "contacts": {"total": 1, "results": [{"id": "def456"}], "available": True},
            "calls": {"total": 0, "results": [], "available": False},
        },
        sync_contacts=lambda success, failure: success(4),
        prepare_conversations=lambda submit, ready, failure, retry=None: ready(),
    )
    management = SimpleNamespace(
        list_devices=lambda: [{"id": _DEFAULT_ID}, {"id": _SECOND_ID}],
        set_default=lambda identifier: {"id": identifier},
        remove=lambda identifier: {"id": identifier},
        reconnect=lambda identifier: f"reconnect:{identifier}",
    )
    links = [
        _link(_DEFAULT_ID, _DEFAULT_MAC, default=True, operations=default_ops),
        _link(_SECOND_ID, _SECOND_MAC, default=False, operations=second_ops),
    ]
    return SimpleNamespace(
        router=DeviceOperations(links, management=management),
        default=default_ops, second=second_ops, management=management,
    )


def _second(key: str) -> str:
    return devices.qualified_key(_SECOND_ID, key)


# ---- routing by key -------------------------------------------------------


def test_an_unqualified_key_goes_to_the_default_phone(router):
    router.router.mark_thread_read("address:+15551111111")

    assert router.default.calls == [("mark_thread_read", ("address:+15551111111",), {})]
    assert router.second.calls == []


def test_a_qualified_key_goes_to_its_phone_and_is_stripped(router):
    router.router.mark_thread_read(_second("address:+15552222222"))

    assert router.second.calls == [("mark_thread_read", ("address:+15552222222",), {})]
    assert router.default.calls == []


def test_the_default_phones_own_prefix_routes_to_the_default_phone(router):
    key = devices.qualified_key(_DEFAULT_ID, "address:+15551111111")

    router.router.set_thread_starred(key, True)

    assert router.default.calls == [
        ("set_thread_starred", ("address:+15551111111", True), {}),
    ]
    assert router.second.calls == []


def test_an_unknown_prefix_is_not_found(router):
    key = devices.qualified_key("33333333-3333-4333-8333-333333333333", "address:+1")

    with pytest.raises(NotFoundError):
        router.router.mark_thread_read(key)
    assert router.default.calls == [] and router.second.calls == []


@pytest.mark.parametrize("key", [
    "dev:not-a-uuid/address:+15551111111",
    "dev:/address:+15551111111",
    f"dev:{_SECOND_ID}",
    devices.qualified_key(_SECOND_ID, devices.qualified_key(_DEFAULT_ID, "address:+1")),
    devices.qualified_key(_DEFAULT_ID, devices.qualified_key(_SECOND_ID, "address:+1")),
])
def test_a_malformed_or_nested_prefix_never_reaches_a_store(router, key):
    with pytest.raises(NotFoundError):
        router.router.mark_thread_read(key)
    with pytest.raises(NotFoundError):
        router.router.delete_threads([key], True)
    assert router.default.calls == [] and router.second.calls == []


def test_a_reply_goes_to_the_phone_that_owns_the_thread(router):
    sent, refresh = [], object()

    router.router.send_to_thread(
        _second("address:+15552222222"), "hello", False, sent.append, sent.append,
        expected_group_token="token", refresh=refresh,
    )

    assert router.default.calls == []
    [(name, args, kwargs)] = router.second.calls
    assert name == "send_to_thread"
    assert args[:3] == ("address:+15552222222", "hello", False)
    assert kwargs == {"expected_group_token": "token", "refresh": refresh}


def test_send_goes_to_the_default_phone(router):
    router.router.send(_second("+15552222222"), "hello", print, print)

    assert router.default.names() == ["send"]
    assert router.default.calls[0][1][0] == _second("+15552222222")
    assert router.second.calls == []


def test_an_older_clients_call_answers_for_the_default_phone(router):
    threads = router.router.list_threads(50)

    assert router.default.calls == [("list_threads", (50,), {})]
    assert router.second.calls == []
    assert threads == [
        {"key": "address:+15551111111", "last_ts": "2026-12-01T10:00:00+00:00"},
    ]


def test_deleting_threads_splits_them_by_phone_and_sums_the_counts(router):
    router.default.answers["delete_threads_async"] = (
        lambda submit, keys, confirmed, success, failure: success(len(keys))
    )
    router.second.answers["delete_threads_async"] = (
        lambda submit, keys, confirmed, success, failure: success(len(keys))
    )
    replies = []

    router.router.delete_threads_async(
        None,
        ["address:+15551111111", _second("address:+15552222222"), _second("address:+3")],
        True, replies.append, lambda error: pytest.fail(str(error)),
    )

    assert replies == [3]
    assert router.default.calls[0][1][1] == ["address:+15551111111"]
    assert router.second.calls[0][1][1] == ["address:+15552222222", "address:+3"]


def test_an_unknown_phone_in_a_deletion_deletes_nothing(router):
    unknown = devices.qualified_key("33333333-3333-4333-8333-333333333333", "address:+1")

    with pytest.raises(NotFoundError):
        router.router.delete_threads_async(
            None, ["address:+15551111111", unknown], True, print, print,
        )
    assert router.default.calls == [] and router.second.calls == []


def test_an_unconfirmed_deletion_is_refused_by_the_default_phone(router):
    router.router.delete_threads_async(None, [_second("address:+1")], False, print, print)

    assert router.default.names() == ["delete_threads_async"]
    assert router.second.calls == []


def test_group_participants_of_another_phone_come_back_qualified(router):
    router.second.answers["set_group_participants_async"] = (
        lambda submit, key, recipients, success, failure: success({"key": key, "aliases": []})
    )
    replies = []

    router.router.set_group_participants_async(
        None, _second("group:named:Test"), ["+1", "+2"], replies.append, print,
    )

    assert replies == [{
        "key": _second("group:named:Test"), "aliases": [],
        "device": _SECOND_ID, "device_name": "Phone 02",
    }]


def test_a_contact_card_of_another_phone_carries_its_qualified_id(router):
    router.second.answers["contact_card"] = lambda card: ({"id": card, "name": "Bob"}, b"x")
    router.default.answers["contact_card"] = lambda card: ({"id": card, "name": "Al"}, b"")

    document, photo = router.router.contact_card(_second("def456"))
    legacy, _ = router.router.contact_card("abc123")

    assert document["id"] == _second("def456") and photo == b"x"
    assert legacy == {"id": "abc123", "name": "Al"}


def test_contact_card_photos_are_split_by_phone_and_keyed_as_asked(router):
    router.default.answers["contact_card_photos"] = lambda ids: {i: b"a" for i in ids}
    router.second.answers["contact_card_photos"] = lambda ids: {i: b"b" for i in ids}
    unknown = devices.qualified_key("33333333-3333-4333-8333-333333333333", "zzz")

    photos = router.router.contact_card_photos(["abc123", _second("def456"), unknown])

    assert photos == {"abc123": b"a", _second("def456"): b"b"}


def test_a_contact_photo_from_an_unknown_phone_is_empty(router):
    unknown = devices.qualified_key("33333333-3333-4333-8333-333333333333", "+1")

    assert router.router.contact_photo(unknown) == b""
    router.router.contact_photo(_second("+15552222222"))
    assert router.second.calls == [("contact_photo", ("+15552222222",), {})]


# ---- device-scoped and merged reads ----------------------------------------


def test_threads_from_every_phone_are_merged_newest_first(router):
    threads = router.router.list_threads_for_device("", 10)

    assert [thread["device"] for thread in threads] == [_SECOND_ID, _DEFAULT_ID]
    assert threads[0]["key"] == _second("address:+15552222222")
    assert threads[0]["device_name"] == "Phone 02"
    assert threads[1]["key"] == "address:+15551111111"


def test_merged_threads_keep_starred_conversations_first_and_the_limit(router):
    router.default.answers["list_threads"] = [
        {"key": "address:+1", "last_ts": "2026-11-01T10:00:00+00:00", "starred": True},
        {"key": "address:+2", "last_ts": "2026-11-02T10:00:00+00:00"},
    ]

    threads = router.router.list_threads_for_device("", 2)

    assert [thread["key"] for thread in threads] == [
        "address:+1", _second("address:+15552222222"),
    ]


def test_aliases_of_another_phone_carry_the_prefix(router):
    router.second.answers["list_threads"] = [{
        "key": "address:+15552222222", "aliases": ["address:+15552222222"],
        "last_ts": "2026-12-02T10:00:00+00:00",
    }]

    [thread] = router.router.list_threads_for_device(_SECOND_ID, 10)

    assert thread["aliases"] == [_second("address:+15552222222")]


def test_a_device_can_be_named_by_its_mac(router):
    threads = router.router.list_threads_for_device(_SECOND_MAC.lower(), 10)

    assert [thread["device"] for thread in threads] == [_SECOND_ID]


def test_events_for_one_device_carry_that_device(router):
    events = router.router.list_events_for_device(_SECOND_ID, ["sms_received"], 10)

    assert [event["device"] for event in events] == [_SECOND_ID]
    assert router.default.calls == []


def test_merged_events_keep_the_newest_in_list_events_order(router):
    router.default.answers["list_events"] = [
        {"kind": "sms_received", "timestamp": "2026-12-01T09:00:00+00:00"},
        {"kind": "sms_received", "timestamp": "2026-12-03T10:00:00+00:00"},
    ]

    events = router.router.list_events_for_device("", ["sms_received"], 2)

    assert [event["timestamp"] for event in events] == [
        "2026-12-02T10:00:00+00:00", "2026-12-03T10:00:00+00:00",
    ]


def test_search_merges_every_section_and_sums_the_totals(router):
    result = router.router.search_for_device("", "ali", 20)

    assert result["conversations"]["total"] == 3
    assert len(result["conversations"]["results"]) == 2
    assert {item["thread_key"] for item in result["conversations"]["results"]} == {
        "address:+15551111111", _second("address:+15552222222"),
    }
    assert result["contacts"]["total"] == 2
    assert result["contacts"]["results"][1]["id"] == _second("def456")
    assert result["calls"]["available"] is False


def test_search_cuts_each_section_to_the_limit(router):
    result = router.router.search_for_device("", "ali", 1)

    assert len(result["conversations"]["results"]) == 1
    assert len(result["contacts"]["results"]) == 1
    assert result["limit"] == 1


def test_search_runs_asynchronously_on_every_phone(router):
    for ops in (router.default, router.second):
        ops.answers["search_async"] = (
            lambda query, limit, submit, reply, failure, ops=ops: reply(
                ops.answers["search"],
            )
        )
    replies = []

    router.router.search_for_device_async(
        None, "", "ali", 20, replies.append, lambda error: pytest.fail(str(error)),
    )

    assert len(replies) == 1
    assert replies[0]["conversations"]["total"] == 3
    assert len(replies[0]["conversations"]["results"]) == 2


def test_contacts_are_one_page_per_phone_default_first(router):
    records = router.router.list_contacts_for_device("", 0, 50)

    assert [record["name"] for record in records] == ["Alice", "Bob"]
    assert records[0]["phones"] == ["+15551111111"]
    assert records[1]["phones"] == [_second("+15552222222")]


def test_found_contacts_of_another_phone_carry_qualified_addresses(router):
    found = router.router.find_contacts_for_device("", "a")

    assert [record["address"] for record in found] == [
        "+15551111111", _second("+15552222222"),
    ]


def test_contact_cards_of_another_phone_carry_qualified_ids(router):
    page = router.router.list_contact_cards_for_device(_SECOND_ID, 0, 50, "")

    assert page["total"] == 1
    assert page["contacts"][0]["id"] == _second("def456")


def test_a_failing_secondary_phone_drops_out_of_an_all_phones_list(router):
    def broken(_limit):
        raise NotReadyError("locked")

    router.second.answers["list_threads"] = broken

    threads = router.router.list_threads_for_device("", 10)

    assert [thread["device"] for thread in threads] == [_DEFAULT_ID]
    with pytest.raises(NotReadyError):
        router.router.list_threads_for_device(_SECOND_ID, 10)


def test_an_unknown_device_is_not_found(router):
    with pytest.raises(NotFoundError):
        router.router.list_threads_for_device("44444444-4444-4444-8444-444444444444", 10)


# ---- every phone -------------------------------------------------------------


def test_sync_contacts_replies_once_with_the_sum(router):
    replies = []

    router.router.sync_contacts(replies.append, lambda error: pytest.fail(str(error)))

    assert replies == [7]


def test_sync_contacts_succeeds_when_a_secondary_phone_is_away(router):
    def away(success, failure):
        raise NotReadyError("PBAP session not open")

    router.second.answers["sync_contacts"] = away
    replies = []

    router.router.sync_contacts(replies.append, lambda error: pytest.fail(str(error)))

    assert replies == [3]


def test_sync_contacts_fails_only_when_every_phone_fails(router):
    router.default.answers["sync_contacts"] = (
        lambda success, failure: failure(NotReadyError("default away"))
    )
    router.second.answers["sync_contacts"] = (
        lambda success, failure: failure(NotReadyError("second away"))
    )
    errors = []

    router.router.sync_contacts(lambda count: pytest.fail("succeeded"), errors.append)

    assert [str(error) for error in errors] == ["default away"]


def test_a_failing_secondary_phone_never_blocks_conversation_calls(router):
    router.second.answers["prepare_conversations"] = (
        lambda submit, ready, failure, retry=None: failure(NotReadyError("locked"))
    )
    ready = []

    router.router.prepare_conversations(
        None, lambda: ready.append(True), lambda error: pytest.fail(str(error)),
    )

    assert ready == [True]


def test_the_default_phones_conversation_failure_is_reported(router):
    router.default.answers["prepare_conversations"] = (
        lambda submit, ready, failure, retry=None: failure(NotReadyError("locked"))
    )
    errors = []

    router.router.prepare_conversations(None, lambda: pytest.fail("ready"), errors.append)

    assert [str(error) for error in errors] == ["locked"]


def test_clear_history_erases_every_phone(router):
    router.router.clear_history(True)

    assert ("clear_history", (True,), {}) in router.default.calls
    assert ("clear_history", (True,), {}) in router.second.calls


def test_an_unconfirmed_clear_history_erases_nothing(router):
    from blueferry.errors import ConfirmationRequiredError

    with pytest.raises(ConfirmationRequiredError):
        router.router.clear_history(False)
    assert router.second.calls == []


def _storage(policy: str = "encrypted") -> SimpleNamespace:
    return SimpleNamespace(
        busy=False, status=SimpleNamespace(policy=policy),
        require_known_policy=lambda: None, cancel_passive_request=lambda: False,
    )


def test_a_storage_reset_erases_the_other_phones_before_the_key_changes(router):
    order = []
    router.default.dependencies.storage = _storage()
    router.second.answers["erase_stores"] = lambda **kwargs: order.append("erase")
    router.default.answers["reset_storage_async"] = lambda *args, **kwargs: order.append(
        "reset"
    )

    router.router.reset_storage_async(
        lambda job: None, lambda payload: None, lambda error: None, confirmed=True,
    )

    assert order == ["erase", "reset"]


def test_a_refused_storage_reset_erases_nothing(router):
    storage = _storage()
    storage.busy = True
    router.default.dependencies.storage = storage

    with pytest.raises(NotReadyError):
        router.router.reset_storage_async(None, print, print, confirmed=True)
    assert "erase_stores" not in router.second.names()


def test_a_policy_change_erases_the_other_phones_first(router):
    order = []
    router.default.dependencies.storage = _storage("encrypted")
    router.second.answers["erase_stores"] = lambda **kwargs: order.append("erase")
    router.default.answers["change_storage_async"] = (
        lambda submit, success, failure, policy=None: (order.append("change"), success({}))
    )

    router.router.change_storage_async(None, print, print, policy="plaintext")

    assert order == ["erase", "change"]
    assert "prepare_stores" in router.second.names()


@pytest.mark.parametrize("policy", [None, "encrypted", "Encrypted ", "bogus"])
def test_an_unlock_or_unchanged_policy_keeps_the_other_phones_data(router, policy):
    router.default.dependencies.storage = _storage("encrypted")
    router.default.answers["change_storage_async"] = (
        lambda submit, success, failure, policy=None: success({})
    )

    router.router.change_storage_async(None, print, print, policy=policy)

    assert "erase_stores" not in router.second.names()
    assert "prepare_stores" in router.second.names()


# ---- device management -------------------------------------------------------


def test_device_management_is_delegated(router):
    assert router.router.list_devices() == [{"id": _DEFAULT_ID}, {"id": _SECOND_ID}]
    assert router.router.set_default_device(_SECOND_ID) == {"id": _SECOND_ID}
    assert router.router.remove_device(_SECOND_ID) == {"id": _SECOND_ID}
    assert router.router.reconnect_device(_SECOND_ID) == f"reconnect:{_SECOND_ID}"


def test_device_removal_falls_back_to_the_synchronous_removal(router):
    replies = []

    router.router.remove_device_async(_SECOND_ID, replies.append, pytest.fail)

    assert replies == [{"id": _SECOND_ID}]


def test_device_removal_runs_asynchronously_when_the_daemon_can(router):
    calls = []
    router.management.remove_async = (
        lambda identifier, reply, failure: calls.append(identifier) or reply({"id": identifier})
    )
    router.management.remove = lambda identifier: pytest.fail("removed synchronously")
    replies = []

    router.router.remove_device_async(_SECOND_ID, replies.append, pytest.fail)

    assert calls == [_SECOND_ID]
    assert replies == [{"id": _SECOND_ID}]


def test_the_router_needs_a_default_phone():
    ops = _Operations()
    management = SimpleNamespace()

    with pytest.raises(ValueError):
        DeviceOperations(
            [_link(_SECOND_ID, _SECOND_MAC, default=False, operations=ops)],
            management=management,
        )


# ---- the Messages1 device methods -------------------------------------------


def _messages_service(router):
    """The service's method bodies over the router, without a bus."""
    from blueferry.dbus_service import MessagesService

    service = MessagesService.__new__(MessagesService)
    guarded = []
    service._caller_guard = SimpleNamespace(
        authorize=lambda sender, action: guarded.append(action),
    )
    service.operations = router.router
    service._projection_worker = SimpleNamespace(submit=lambda *args, **kwargs: None)
    service._search_worker = SimpleNamespace(submit=lambda *args, **kwargs: None)
    return service, guarded


def test_the_device_methods_answer_json_and_guard_each_action(router):
    import json

    service, guarded = _messages_service(router)

    assert json.loads(service.ListDevices()) == [{"id": _DEFAULT_ID}, {"id": _SECOND_ID}]
    assert json.loads(service.SetDefaultDevice(_SECOND_ID)) == {"id": _SECOND_ID}
    assert service.ReconnectDevice(_SECOND_ID) == f"reconnect:{_SECOND_ID}"
    assert guarded == ["status", "destructive", "reconnect"]


def test_remove_device_replies_once_the_removal_finished(router):
    import json

    service, guarded = _messages_service(router)
    pending = []
    router.management.remove_async = (
        lambda identifier, reply, failure: pending.append((identifier, reply, failure))
    )
    replies, errors = [], []

    service.RemoveDevice(_SECOND_ID, replies.append, errors.append)

    assert guarded == ["destructive"]
    assert replies == []
    [(identifier, reply, _failure)] = pending
    assert identifier == _SECOND_ID
    reply({"id": _SECOND_ID, "removed_paths": 2})
    assert [json.loads(value) for value in replies] == [{"id": _SECOND_ID, "removed_paths": 2}]
    assert errors == []


def test_a_failed_removal_is_a_dbus_error(router):
    service, _guarded = _messages_service(router)
    router.management.remove_async = (
        lambda identifier, reply, failure: failure(NotFoundError("unknown phone"))
    )
    replies, errors = [], []

    service.RemoveDevice("02:00:00:00:00:09", replies.append, errors.append)

    assert replies == []
    assert errors[0].get_dbus_name().endswith(".NotFound")


def test_device_scoped_reads_are_routed_through_the_router(router):
    import json

    service, _guarded = _messages_service(router)

    events = json.loads(service.ListEventsForDevice(_SECOND_ID, ["sms_received"], 5))
    contacts = json.loads(service.ListContactsForDevice("", 0, 10))
    found = json.loads(service.FindContactsForDevice(_SECOND_ID, "ali"))
    cards = json.loads(service.ListContactCardsForDevice(_SECOND_ID, 0, 10, "ali"))

    assert all(event["device"] == _SECOND_ID for event in events)
    assert [contact["device"] for contact in contacts][:1] == [_DEFAULT_ID]
    assert all(record["device"] == _SECOND_ID for record in found)
    assert cards["offset"] == 0
    assert router.second.names()[-1] == "list_contact_cards"


def test_device_threads_and_search_wait_for_the_conversations(router):
    import json

    service, guarded = _messages_service(router)
    for ops in (router.default, router.second):
        ops.answers["search_async"] = (
            lambda query, limit, submit, reply, failure, ops=ops: reply(
                ops.answers["search"],
            )
        )
    threads, found, errors = [], [], []

    service.ListThreadsForDevice("", 10, threads.append, errors.append)
    service.SearchForDevice("", "ali", 20, found.append, errors.append)

    assert errors == []
    assert guarded == ["read", "read"]
    assert {thread["device"] for thread in json.loads(threads[0])} == {_DEFAULT_ID, _SECOND_ID}
    assert json.loads(found[0])["conversations"]["total"] == 3
    assert "prepare_conversations" in router.second.names()


def test_a_service_without_the_phone_router_answers_not_ready():
    import dbus.exceptions

    from blueferry.dbus_service import MessagesService

    service = MessagesService.__new__(MessagesService)
    service._caller_guard = SimpleNamespace(authorize=lambda sender, action: None)
    service.operations = _Operations()

    with pytest.raises(dbus.exceptions.DBusException) as raised:
        service.ListDevices()

    assert raised.value.get_dbus_name().endswith(".NotReady")
