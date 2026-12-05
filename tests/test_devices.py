"""The device registry in local.env: one default phone plus extra phones."""
from __future__ import annotations

import json

import pytest

from blueferry import config, devices

_DEFAULT_ID = "11111111-1111-4111-8111-111111111111"
_SECOND_ID = "22222222-2222-4222-8222-222222222222"
_THIRD_ID = "33333333-3333-4333-8333-333333333333"


def _values(**overrides: str) -> dict[str, str]:
    values = {
        "BLUEFERRY_MAC": "02:00:00:00:00:01",
        "BLUEFERRY_PROFILE_ID": _DEFAULT_ID,
        "BLUEFERRY_ADAPTER": "hci0",
    }
    values.update(overrides)
    return values


def test_unconfigured_install_has_no_phones():
    assert devices.parse_registry({}) == ()
    assert devices.parse_registry({"BLUEFERRY_MAC": config.PLACEHOLDER_MAC}) == ()


def test_legacy_single_phone_layout_is_one_default():
    (entry,) = devices.parse_registry(_values())

    assert entry == devices.DeviceEntry("02:00:00:00:00:01", _DEFAULT_ID, "hci0", True)
    assert entry.id == _DEFAULT_ID


def test_extra_devices_follow_the_default_in_saved_order():
    values = _values(**{devices.EXTRA_DEVICES_KEY: json.dumps([
        {"mac": "02:00:00:00:00:02", "profile_id": _SECOND_ID, "adapter": "hci1"},
        {"mac": "02:00:00:00:00:03", "profile_id": _THIRD_ID, "adapter": "hci0"},
    ])})

    entries = devices.parse_registry(values)

    assert [(e.mac, e.profile_id, e.adapter, e.default) for e in entries] == [
        ("02:00:00:00:00:01", _DEFAULT_ID, "hci0", True),
        ("02:00:00:00:00:02", _SECOND_ID, "hci1", False),
        ("02:00:00:00:00:03", _THIRD_ID, "hci0", False),
    ]


@pytest.mark.parametrize("raw", ["not json", "{}", '"text"', "null", "[1, 2]"])
def test_unreadable_extra_devices_are_ignored(raw):
    entries = devices.parse_registry(_values(**{devices.EXTRA_DEVICES_KEY: raw}))

    assert [e.mac for e in entries] == ["02:00:00:00:00:01"]


@pytest.mark.parametrize("entry", [
    {"mac": "not-a-mac", "profile_id": _SECOND_ID, "adapter": "hci0"},
    {"mac": config.PLACEHOLDER_MAC, "profile_id": _SECOND_ID, "adapter": "hci0"},
    {"mac": "02:00:00:00:00:02", "profile_id": "not-a-uuid", "adapter": "hci0"},
    {"mac": "02:00:00:00:00:02", "profile_id": _SECOND_ID, "adapter": "usb0"},
    {"mac": "02:00:00:00:00:02", "profile_id": _SECOND_ID},
    "02:00:00:00:00:02",
])
def test_invalid_entries_are_ignored(entry):
    values = _values(**{devices.EXTRA_DEVICES_KEY: json.dumps([entry])})

    assert [e.mac for e in devices.parse_registry(values)] == ["02:00:00:00:00:01"]


def test_duplicate_macs_are_ignored():
    values = _values(**{devices.EXTRA_DEVICES_KEY: json.dumps([
        {"mac": "02:00:00:00:00:01", "profile_id": _SECOND_ID, "adapter": "hci0"},
        {"mac": "02:00:00:00:00:02", "profile_id": _SECOND_ID, "adapter": "hci0"},
        {"mac": "02:00:00:00:00:02", "profile_id": _THIRD_ID, "adapter": "hci0"},
    ])})

    assert [(e.mac, e.profile_id) for e in devices.parse_registry(values)] == [
        ("02:00:00:00:00:01", _DEFAULT_ID),
        ("02:00:00:00:00:02", _SECOND_ID),
    ]


def test_a_missing_default_promotes_the_first_valid_phone():
    values = {
        "BLUEFERRY_MAC": "not-a-mac",
        devices.EXTRA_DEVICES_KEY: json.dumps([
            {"mac": "02:00:00:00:00:02", "profile_id": _SECOND_ID, "adapter": "hci0"},
        ]),
    }

    (entry,) = devices.parse_registry(values)

    assert entry.default is True
    assert entry.mac == "02:00:00:00:00:02"


def test_default_profile_id_override_is_used_and_validated():
    (migrated,) = devices.parse_registry(
        _values(BLUEFERRY_PROFILE_ID=""), default_profile_id=_SECOND_ID,
    )
    assert migrated.profile_id == _SECOND_ID

    (legacy,) = devices.parse_registry(
        _values(BLUEFERRY_PROFILE_ID="nonsense"), default_profile_id="",
    )
    assert legacy.profile_id == ""


def test_load_registry_reads_the_saved_file(isolated_state, monkeypatch):
    monkeypatch.setattr(config, "EXPLICIT_ENV_KEYS", frozenset())
    config.LOCAL_ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.LOCAL_ENV_PATH.write_text(
        "BLUEFERRY_MAC=02:00:00:00:00:01\n"
        f"BLUEFERRY_PROFILE_ID={_DEFAULT_ID}\n"
        "BLUEFERRY_ADAPTER=hci0\n",
        encoding="utf-8",
    )

    assert [e.mac for e in devices.load_registry()] == ["02:00:00:00:00:01"]


def test_load_registry_gives_a_legacy_file_a_profile_id(isolated_state, monkeypatch):
    monkeypatch.setattr(config, "EXPLICIT_ENV_KEYS", frozenset())
    config.LOCAL_ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.LOCAL_ENV_PATH.write_text(
        "BLUEFERRY_MAC=02:00:00:00:00:01\nBLUEFERRY_ADAPTER=hci0\n",
        encoding="utf-8",
    )

    (entry,) = devices.load_registry()

    assert config.is_valid_profile_id(entry.profile_id)
    assert config.read_local_env()[config.PROFILE_ID_KEY] == entry.profile_id


def test_explicit_environment_mac_forces_a_single_phone(isolated_state, monkeypatch):
    monkeypatch.setattr(config, "EXPLICIT_ENV_KEYS", frozenset({"BLUEFERRY_MAC"}))
    monkeypatch.setattr(config, "IPHONE_MAC", "02:00:00:00:00:09")
    monkeypatch.setattr(config, "ADAPTER", "hci2")
    config.LOCAL_ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.LOCAL_ENV_PATH.write_text(
        "BLUEFERRY_MAC=02:00:00:00:00:01\n"
        f"BLUEFERRY_PROFILE_ID={_DEFAULT_ID}\n"
        f"{devices.EXTRA_DEVICES_KEY}="
        + json.dumps([{"mac": "02:00:00:00:00:02", "profile_id": _SECOND_ID, "adapter": "hci0"}])
        + "\n",
        encoding="utf-8",
    )

    entries = devices.load_registry()

    assert [(e.mac, e.profile_id, e.adapter, e.default) for e in entries] == [
        ("02:00:00:00:00:09", "", "hci2", True),
    ]


def test_find_entry_matches_a_profile_id_or_a_mac():
    entries = devices.parse_registry(_values(**{devices.EXTRA_DEVICES_KEY: json.dumps([
        {"mac": "02:00:00:00:00:02", "profile_id": _SECOND_ID, "adapter": "hci0"},
    ])}))

    assert devices.find_entry(entries, _SECOND_ID).mac == "02:00:00:00:00:02"
    assert devices.find_entry(entries, "02:00:00:00:00:02").profile_id == _SECOND_ID
    assert devices.find_entry(entries, "02:00:00:00:00:09") is None


def test_qualified_keys_round_trip():
    key = devices.qualified_key(_SECOND_ID, "address:+15551234567")

    assert key == f"dev:{_SECOND_ID}/address:+15551234567"
    assert devices.split_key(key) == (_SECOND_ID, "address:+15551234567")
    assert devices.is_qualified_key(key) is True


@pytest.mark.parametrize("key", [
    "address:+15551234567",
    "group:named:team",
    "group:addresses:+15551234567|+15557654321",
    "dev:not-a-uuid/address:+15551234567",
    "dev:",
    "",
])
def test_plain_keys_are_never_read_as_qualified(key):
    assert devices.split_key(key) == ("", key)
    assert devices.is_qualified_key(key) is False
