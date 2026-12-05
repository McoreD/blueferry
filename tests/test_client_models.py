"""The toolkit-neutral D-Bus client decodes wire JSON at its boundary."""
from __future__ import annotations

import json

import dbus
import pytest

from blueferry.client import BackendClient, BackendError, CompatibilityCache
from blueferry.limits import MAX_CONTACT_ADDRESSES_PER_CARD
from blueferry.models import BackendStatus, EventRecord, Thread
from blueferry.protocol import MESSAGES_API_VERSION


class _Messages:
    def IsHealthy(self, **_kwargs):
        return True

    def GetStatus(self, **_kwargs):
        return json.dumps({"daemon": True, "contacts": 3, "api_version": MESSAGES_API_VERSION})

    def ListThreads(self, *_args, **_kwargs):
        return json.dumps([{
            "key": "address:email:test@example.com",
            "name": "Test",
            "recipients": ["test@example.com"],
            "reply_ready": True,
            "messages": [],
        }])

    def ListEvents(self, *_args, **_kwargs):
        return json.dumps([{"kind": "ancs_notification", "title": "Test"}])

    def ListContacts(self, *_args, **_kwargs):
        return json.dumps([{
            "name": "Alice Example",
            "phones": ["15551234567"],
            "emails": ["alice@example.com"],
        }])

    def GetNotificationPolicy(self, **_kwargs):
        return "messages"

    def SetNotificationPolicy(self, policy, **_kwargs):
        return policy

    def GetContactsOnlyNotifications(self, **_kwargs):
        return False

    def SetContactsOnlyNotifications(self, enabled, **_kwargs):
        return enabled

    def SetAncsNotificationActions(self, enabled, **_kwargs):
        return enabled

    def SetGroupParticipants(self, key, recipients, **_kwargs):
        return json.dumps({
            "key": key,
            "name": "Crew",
            "is_group": True,
            "recipients": list(recipients),
            "reply_ready": True,
            "messages": [],
        })

    def DeleteThreads(self, keys, confirmed, **_kwargs):
        assert bool(confirmed) is True
        return len(keys)

    def MarkThreadRead(self, key, **_kwargs):
        assert key == "address:email:test@example.com"
        return 3

    def SetThreadStarred(self, key, starred, **_kwargs):
        assert key == "address:email:test@example.com"
        return bool(starred)


def test_group_send_carries_the_displayed_roster_without_a_legacy_fallback():
    calls = []
    class Messages(_Messages):
        def SendToThreadChecked(self, *args, **kwargs):
            calls.append(args)
            return "/transfer/test"
    client = BackendClient(interface_factory=lambda _: Messages())
    assert client.send_to_thread(
        "group:test", "private draft", confirm_group=True, expected_group_token="approved-roster",
    ) == "/transfer/test"
    assert calls == [("group:test", "private draft", True, "approved-roster")]


@pytest.mark.parametrize("status", [
    {}, {"api_version": 1}, {"api_version": MESSAGES_API_VERSION + 1},
    {"api_version": True}, {"api_version": str(MESSAGES_API_VERSION)},
])
def test_incompatible_backend_is_rejected_before_reads_or_sends(status):
    operations = []
    class Messages:
        def GetStatus(self, **kwargs):
            return json.dumps(status)

        def __getattr__(self, name):
            return lambda *args, **kwargs: operations.append(name)

    client = BackendClient(interface_factory=lambda _: Messages())
    for action in (
        client.status, client.threads,
        lambda: client.send_to_thread("address:phone:15551111111", "draft"),
        lambda: client.send("+15551111111", "draft"),
    ):
        with pytest.raises(BackendError, match=r"incompatible.*Install the most recent version"):
            action()
    assert operations == []


def test_compatibility_is_rechecked_when_the_backend_is_replaced():
    active = [_Messages()]
    calls = []
    client = BackendClient(interface_factory=lambda _: active[0])
    assert client.threads()

    class OlderMessages(_Messages):
        def GetStatus(self, **kwargs):
            return json.dumps({"daemon": True})

        def SendToThreadChecked(self, *args, **kwargs):
            calls.append(args)

    active[0] = OlderMessages()
    with pytest.raises(BackendError, match="incompatible"):
        client.send_to_thread("address:phone:15551111111", "draft")
    assert calls == []
    assert client.status(check_compatibility=False).daemon is True


def test_verified_daemon_owner_is_not_rechecked_until_it_is_replaced():
    status_reads = []
    sends = []

    class Messages(_Messages):
        def __init__(self, owner, status):
            self.bus_name = owner
            self._status = status

        def GetStatus(self, **kwargs):
            status_reads.append(self.bus_name)
            return json.dumps(self._status)

        def SendToThreadChecked(self, *args, **kwargs):
            sends.append(self.bus_name)
            return "/transfer/test"

    current = Messages(":1.5", {"api_version": MESSAGES_API_VERSION})
    shared = CompatibilityCache()
    client = BackendClient(interface_factory=lambda _: current, compatibility=shared)
    client.threads()
    client.mark_thread_read("address:email:test@example.com")
    # Another client on the same bus reuses the verification.
    BackendClient(interface_factory=lambda _: current, compatibility=shared).threads()
    assert status_reads == [":1.5"]

    current = Messages(":1.9", {"daemon": True})
    with pytest.raises(BackendError, match="incompatible"):
        client.send_to_thread("address:phone:15551111111", "draft")
    assert status_reads == [":1.5", ":1.9"]
    assert sends == []


def test_backend_client_returns_shared_models(monkeypatch):
    messages = _Messages()
    client = BackendClient(interface_factory=lambda _name: messages)

    assert client.is_healthy() is True
    assert isinstance(client.status(), BackendStatus)
    assert client.status().contacts == 3
    assert isinstance(client.threads()[0], Thread)
    assert client.threads()[0].recipients == ("test@example.com",)
    assert client.mark_thread_read("address:email:test@example.com") == 3
    assert client.set_thread_starred("address:email:test@example.com", True) is True
    assert isinstance(client.events([])[0], EventRecord)
    assert client.events([])[0].title == "Test"
    assert client.list_contacts() == [
        ("Alice Example", ["15551234567"], ["alice@example.com"]),
    ]
    assert client.notification_policy() == "messages"
    assert client.set_notification_policy("none") == "none"
    assert client.contacts_only_notifications() is False
    assert client.set_contacts_only_notifications(True) is True
    assert client.set_ancs_notification_actions(True) is True
    group = client.set_group_participants(
        "group:named:test", ["+15551111111", "+15552222222"]
    )
    assert group.reply_ready is True
    assert group.recipients == ("+15551111111", "+15552222222")
    assert client.delete_threads(["one", "two"]) == 2


def test_backend_client_rejects_wrong_json_shape(monkeypatch):
    client = BackendClient()
    messages = _Messages()
    monkeypatch.setattr(messages, "GetStatus", lambda **_kwargs: "[]")
    monkeypatch.setattr(client, "_raw_iface", lambda _name: messages)

    with pytest.raises(BackendError, match="expected dict"):
        client.status()


def test_backend_client_discards_malformed_contact_address_collections(
    monkeypatch,
) -> None:
    client = BackendClient()
    messages = _Messages()
    monkeypatch.setattr(messages, "ListContacts", lambda *_args, **_kwargs: json.dumps([
        {"name": "Alice", "phones": None, "emails": "alice@example.com"},
        {
            "name": "Bob",
            "phones": ["15551234567", None, 42],
            "emails": ["bob@example.com", {"address": "wrong shape"}],
        },
        {
            "name": None,
            "phones": [str(index) for index in range(
                MAX_CONTACT_ADDRESSES_PER_CARD + 1
            )],
            "emails": [],
        },
    ]))
    monkeypatch.setattr(client, "_iface", lambda _name: messages)

    assert client.list_contacts() == [
        ("Alice", [], []),
        ("Bob", ["15551234567"], ["bob@example.com"]),
        (
            "",
            [str(index) for index in range(MAX_CONTACT_ADDRESSES_PER_CARD)],
            [],
        ),
    ]


def test_status_model_normalizes_legacy_map_refusal_detail() -> None:
    status = BackendStatus.from_dict({
        "connectivity_detail": (
            "CreateSession(MAP) failed: Connection refused (111)"
        )
    })

    assert status.map_connection_refused is True
    assert status.to_dict()["map_connection_refused"] is True


def test_status_decodes_the_additive_otp_autocopy_flag() -> None:
    # None tells clients that the daemon has no one-time code setting.
    assert BackendStatus.from_dict({}).otp_autocopy is None
    assert "otp_autocopy" not in BackendStatus.from_dict({}).to_dict()
    status = BackendStatus.from_dict({"otp_autocopy": True})
    assert status.otp_autocopy is True
    assert status.to_dict()["otp_autocopy"] is True
    assert "otp_autocopy" not in status.extra


def test_status_reports_the_contact_photo_opt_in_only_when_the_daemon_does() -> None:
    assert BackendStatus.from_dict({}).contact_photos is None
    assert "contact_photos" not in BackendStatus.from_dict({}).to_dict()
    status = BackendStatus.from_dict({"contact_photos": True, "contact_photo_count": 4})
    assert status.contact_photos is True
    assert status.to_dict()["contact_photos"] is True
    assert status.extra == {"contact_photo_count": 4}


def test_status_keeps_the_contact_photo_state_beside_the_boolean() -> None:
    assert "contact_photos_state" not in BackendStatus.from_dict({}).to_dict()
    status = BackendStatus.from_dict(
        {"contact_photos": False, "contact_photos_state": "unknown"}
    )
    assert status.contact_photos is False and status.contact_photos_state == "unknown"
    assert status.to_dict()["contact_photos_state"] == "unknown"
    assert status.extra == {}
    # A state this client doesn't know leaves it with the boolean.
    newer = BackendStatus.from_dict({"contact_photos": True, "contact_photos_state": "later"})
    assert newer.contact_photos_state is None and newer.contact_photos is True


def test_status_decodes_only_canonical_opaque_phone_profile_ids() -> None:
    profile_id = "01234567-89ab-4cde-8fab-0123456789ab"
    assert BackendStatus.from_dict({}).phone_profile_id is None
    status = BackendStatus.from_dict({"phone_profile_id": profile_id})
    assert status.phone_profile_id == profile_id
    assert status.to_dict()["phone_profile_id"] == profile_id
    assert BackendStatus.from_dict({"phone_profile_id": "02:00:00:00:00:01"}).phone_profile_id is None


def test_backend_error_keeps_the_dbus_error_name() -> None:
    import dbus.exceptions

    assert BackendError("plain").dbus_name == ""
    assert str(BackendError("plain")) == "plain"

    def failing(name: str, message: str):
        def call(*_args, **_kwargs):
            raise dbus.exceptions.DBusException(message, name=name)
        return call

    messages = _Messages()
    client = BackendClient(interface_factory=lambda _name: messages)
    messages.SetNotificationPinned = failing(  # type: ignore[attr-defined]
        "org.blueferry.Error.NotReady", "local history is locked",
    )
    with pytest.raises(BackendError, match="local history is locked") as raised:
        client.set_notification_pinned("k1", True)
    assert raised.value.dbus_name == "org.blueferry.Error.NotReady"

    messages.SetNotificationPinned = failing(  # type: ignore[attr-defined]
        "org.freedesktop.DBus.Error.UnknownMethod", "no such method",
    )
    with pytest.raises(BackendError, match="cannot pin notifications") as raised:
        client.set_notification_pinned("k1", True)
    assert raised.value.dbus_name == "org.freedesktop.DBus.Error.UnknownMethod"

    # Generically, through the shared conversion helper too.
    messages.MarkThreadRead = failing(  # type: ignore[attr-defined]
        "org.blueferry.Error.NotFound", "no such conversation",
    )
    with pytest.raises(BackendError) as raised:
        client.mark_thread_read("address:email:test@example.com")
    assert raised.value.dbus_name == "org.blueferry.Error.NotFound"


def test_search_and_contact_card_errors_keep_the_dbus_error_name() -> None:
    import dbus.exceptions

    from blueferry.client import ContactNotFoundError
    from blueferry.protocol import ERROR_PREFIX

    def failing(name: str, message: str):
        def call(*_args, **_kwargs):
            raise dbus.exceptions.DBusException(message, name=name)
        return call

    messages = _Messages()
    client = BackendClient(interface_factory=lambda _name: messages)
    # A full search queue: the TUI retries once on this name.
    messages.Search = failing(  # type: ignore[attr-defined]
        f"{ERROR_PREFIX}.NotReady", "search busy",
    )
    with pytest.raises(BackendError, match="search busy") as raised:
        client.search("alice")
    assert raised.value.dbus_name == f"{ERROR_PREFIX}.NotReady"

    messages.ListContactCards = failing(  # type: ignore[attr-defined]
        f"{ERROR_PREFIX}.NotReady", "contacts locked",
    )
    with pytest.raises(BackendError) as raised:
        client.contact_cards()
    assert raised.value.dbus_name == f"{ERROR_PREFIX}.NotReady"

    messages.GetContact = failing(  # type: ignore[attr-defined]
        f"{ERROR_PREFIX}.NotFound", "no such card",
    )
    with pytest.raises(ContactNotFoundError):
        client.contact("stale")


_DEFAULT_ID = "11111111-1111-4111-8111-111111111111"
_SECOND_ID = "22222222-2222-4222-8222-222222222222"


def _missing_method():
    return dbus.exceptions.DBusException(
        "no such method", name="org.freedesktop.DBus.Error.UnknownMethod",
    )


def test_threads_for_one_phone_uses_the_device_method():
    calls = []

    class Messages(_Messages):
        def ListThreadsForDevice(self, device, limit, **_kwargs):
            calls.append((device, limit))
            return json.dumps([{
                "key": "dev:" + _SECOND_ID + "/address:email:test@example.com",
                "name": "Test",
                "recipients": ["test@example.com"],
                "reply_ready": True,
                "messages": [],
                "device": _SECOND_ID,
                "device_name": "Test iPhone",
            }])

    client = BackendClient(interface_factory=lambda _: Messages())
    thread = client.threads(10, device=_SECOND_ID)[0]

    assert calls == [(_SECOND_ID, 10)]
    assert thread.device == _SECOND_ID
    assert thread.device_name == "Test iPhone"


def test_threads_without_a_device_keeps_the_single_phone_call():
    calls = []

    class Messages(_Messages):
        def ListThreadsForDevice(self, *_args, **_kwargs):
            calls.append("for-device")
            return json.dumps([])

    client = BackendClient(interface_factory=lambda _: Messages())

    assert len(client.threads()) == 1
    assert calls == []


def test_an_older_daemon_answers_every_phone_from_its_one_phone():
    class Messages(_Messages):
        def ListThreadsForDevice(self, *_args, **_kwargs):
            raise _missing_method()

    client = BackendClient(interface_factory=lambda _: Messages())

    assert len(client.threads(10, device="")) == 1


def test_events_and_search_take_a_device():
    calls = []

    class Messages(_Messages):
        def ListEventsForDevice(self, device, kinds, limit, **_kwargs):
            calls.append(("events", device, list(kinds), limit))
            return json.dumps([{
                "kind": "ancs_notification",
                "title": "Test",
                "device": _SECOND_ID,
                "device_name": "Test iPhone",
            }])

        def SearchForDevice(self, device, query, limit, **_kwargs):
            calls.append(("search", device, query, limit))
            return json.dumps({"query": query})

    client = BackendClient(interface_factory=lambda _: Messages())
    event = client.events(["ancs_notification"], 5, device=_SECOND_ID)[0]
    assert client.search("ali", 20, device=_SECOND_ID) == {"query": "ali"}

    assert event.device == _SECOND_ID
    assert event.device_name == "Test iPhone"
    assert calls == [
        ("events", _SECOND_ID, ["ancs_notification"], 5),
        ("search", _SECOND_ID, "ali", 20),
    ]


def test_devices_lists_every_phone():
    class Messages(_Messages):
        def ListDevices(self, **_kwargs):
            return json.dumps([
                {"id": _DEFAULT_ID, "name": "Test iPhone", "default": True},
                {"id": _SECOND_ID, "name": "Second iPhone", "default": False},
            ])

    client = BackendClient(interface_factory=lambda _: Messages())

    assert [phone["id"] for phone in client.devices()] == [_DEFAULT_ID, _SECOND_ID]


def test_devices_reads_one_default_phone_from_an_older_daemon():
    class Messages(_Messages):
        def ListDevices(self, **_kwargs):
            raise _missing_method()

    client = BackendClient(interface_factory=lambda _: Messages())
    phones = client.devices()

    assert len(phones) == 1
    assert phones[0]["default"] is True
    assert phones[0]["role"] == "default"
    assert phones[0]["map"] is False


def test_status_reports_every_phone():
    class Messages(_Messages):
        def GetStatus(self, **_kwargs):
            return json.dumps({
                "daemon": True,
                "api_version": MESSAGES_API_VERSION,
                "default_device": _DEFAULT_ID,
                "devices": [{"id": _DEFAULT_ID, "default": True}],
            })

    client = BackendClient(interface_factory=lambda _: Messages())
    status = client.status()

    assert status.default_device == _DEFAULT_ID
    assert status.devices[0]["id"] == _DEFAULT_ID
    assert status.to_dict()["devices"] == [{"id": _DEFAULT_ID, "default": True}]
    assert status.to_dict()["default_device"] == _DEFAULT_ID


def test_device_management_calls():
    calls = []

    class Messages(_Messages):
        def SetDefaultDevice(self, device, **_kwargs):
            calls.append(("set", device))
            return json.dumps({"id": device})

        def RemoveDevice(self, device, **_kwargs):
            calls.append(("remove", device))
            return json.dumps({"id": device})

        def ReconnectDevice(self, device, **_kwargs):
            calls.append(("reconnect", device))
            return "paging"

    client = BackendClient(interface_factory=lambda _: Messages())

    assert client.set_default_device(_SECOND_ID) == {"id": _SECOND_ID}
    assert client.remove_device(_SECOND_ID) == {"id": _SECOND_ID}
    assert client.reconnect_device(_SECOND_ID) == "paging"
    assert calls == [
        ("set", _SECOND_ID), ("remove", _SECOND_ID), ("reconnect", _SECOND_ID),
    ]


def test_device_management_needs_a_newer_daemon():
    class Messages(_Messages):
        def SetDefaultDevice(self, *_args, **_kwargs):
            raise _missing_method()

    client = BackendClient(interface_factory=lambda _: Messages())

    with pytest.raises(BackendError) as error:
        client.set_default_device(_SECOND_ID)
    assert "multiple phones" in str(error.value)


def test_remove_device_waits_as_long_as_an_obex_call():
    from blueferry.protocol import OBEX_CALL_TIMEOUT_SEC

    timeouts = []

    class Messages(_Messages):
        def RemoveDevice(self, device, *, timeout, **_kwargs):
            timeouts.append(timeout)
            return json.dumps({"id": device})

    client = BackendClient(interface_factory=lambda _: Messages())

    assert client.remove_device(_SECOND_ID) == {"id": _SECOND_ID}
    assert timeouts == [OBEX_CALL_TIMEOUT_SEC]
