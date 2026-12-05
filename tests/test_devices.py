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


def _saved(path, *lines: str) -> None:
    path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")


def test_add_device_appends_a_second_phone(tmp_path):
    path = tmp_path / "local.env"
    _saved(
        path,
        "BLUEFERRY_MAC=02:00:00:00:00:01",
        f"BLUEFERRY_PROFILE_ID={_DEFAULT_ID}",
        "BLUEFERRY_ADAPTER=hci0",
        "BLUEFERRY_SHOW_NOTIFICATION_CONTENT=false",
    )

    entry = devices.add_device(
        "02:00:00:00:00:02", adapter="hci1", profile_id=_SECOND_ID, path=path,
    )

    assert entry == devices.DeviceEntry("02:00:00:00:00:02", _SECOND_ID, "hci1", False)
    assert devices.parse_registry(config.read_local_env(path)) == (
        devices.DeviceEntry("02:00:00:00:00:01", _DEFAULT_ID, "hci0", True),
        entry,
    )
    values = config.read_local_env(path)
    assert values["BLUEFERRY_SHOW_NOTIFICATION_CONTENT"] == "false"
    assert json.loads(values[devices.EXTRA_DEVICES_KEY]) == [
        {"mac": "02:00:00:00:00:02", "profile_id": _SECOND_ID, "adapter": "hci1"},
    ]


def test_add_device_makes_the_first_phone_the_default(tmp_path):
    path = tmp_path / "local.env"

    entry = devices.add_device(
        "02:00:00:00:00:02", adapter="hci1", profile_id=_SECOND_ID, path=path,
    )

    assert entry.default is True
    values = config.read_local_env(path)
    assert values["BLUEFERRY_MAC"] == "02:00:00:00:00:02"
    assert values[config.PROFILE_ID_KEY] == _SECOND_ID
    assert devices.EXTRA_DEVICES_KEY not in values


def test_add_device_generates_a_uuid4_profile_id(tmp_path):
    import uuid

    entry = devices.add_device("02:00:00:00:00:02", adapter="hci0", path=tmp_path / "local.env")

    assert uuid.UUID(entry.profile_id).version == 4


def test_add_device_refuses_a_duplicate_and_invalid_input(tmp_path):
    path = tmp_path / "local.env"
    _saved(path, "BLUEFERRY_MAC=02:00:00:00:00:01", "BLUEFERRY_ADAPTER=hci0")

    with pytest.raises(devices.RegistryError, match="already registered"):
        devices.add_device("02:00:00:00:00:01", adapter="hci0", path=path)
    with pytest.raises(devices.RegistryError, match="invalid Bluetooth device address"):
        devices.add_device("nonsense", adapter="hci0", path=path)
    with pytest.raises(devices.RegistryError, match="invalid Bluetooth adapter name"):
        devices.add_device("02:00:00:00:00:02", adapter="usb0", path=path)
    with pytest.raises(devices.RegistryError, match="invalid phone profile id"):
        devices.add_device("02:00:00:00:00:02", adapter="hci0", profile_id="x", path=path)


def test_remove_device_promotes_the_next_phone_and_keeps_their_ids(tmp_path):
    path = tmp_path / "local.env"
    _saved(
        path,
        "BLUEFERRY_MAC=02:00:00:00:00:01",
        f"BLUEFERRY_PROFILE_ID={_DEFAULT_ID}",
        "BLUEFERRY_ADAPTER=hci0",
        f"{devices.EXTRA_DEVICES_KEY}=" + json.dumps([
            {"mac": "02:00:00:00:00:02", "profile_id": _SECOND_ID, "adapter": "hci0"},
            {"mac": "02:00:00:00:00:03", "profile_id": _THIRD_ID, "adapter": "hci0"},
        ]),
    )

    removed = devices.remove_device(_DEFAULT_ID, path=path)

    assert removed.profile_id == _DEFAULT_ID
    assert [(e.mac, e.profile_id, e.default) for e in devices.parse_registry(
        config.read_local_env(path)
    )] == [
        ("02:00:00:00:00:02", _SECOND_ID, True),
        ("02:00:00:00:00:03", _THIRD_ID, False),
    ]


def test_remove_device_accepts_a_mac_and_empties_the_registry(tmp_path):
    path = tmp_path / "local.env"
    _saved(
        path,
        "BLUEFERRY_MAC=02:00:00:00:00:01",
        f"BLUEFERRY_PROFILE_ID={_DEFAULT_ID}",
        "BLUEFERRY_ADAPTER=hci0",
        "BLUEFERRY_ANCS_ENABLED=true",
        f"{devices.EXTRA_DEVICES_KEY}=" + json.dumps([
            {"mac": "02:00:00:00:00:02", "profile_id": _SECOND_ID, "adapter": "hci0"},
        ]),
    )

    assert devices.remove_device("02:00:00:00:00:02", path=path).mac == "02:00:00:00:00:02"
    assert devices.parse_registry(config.read_local_env(path)) == (
        devices.DeviceEntry("02:00:00:00:00:01", _DEFAULT_ID, "hci0", True),
    )
    devices.remove_device("02:00:00:00:00:01", path=path)
    values = config.read_local_env(path)
    assert devices.parse_registry(values) == ()
    assert "BLUEFERRY_MAC" not in values
    assert "BLUEFERRY_ANCS_ENABLED" not in values
    assert devices.EXTRA_DEVICES_KEY not in values


def test_remove_device_reports_an_unknown_phone(tmp_path):
    path = tmp_path / "local.env"
    _saved(path, "BLUEFERRY_MAC=02:00:00:00:00:01", "BLUEFERRY_ADAPTER=hci0")

    with pytest.raises(devices.RegistryError, match="no such phone"):
        devices.remove_device("02:00:00:00:00:09", path=path)


def test_set_default_device_swaps_without_changing_ids(tmp_path):
    path = tmp_path / "local.env"
    _saved(
        path,
        "BLUEFERRY_MAC=02:00:00:00:00:01",
        f"BLUEFERRY_PROFILE_ID={_DEFAULT_ID}",
        "BLUEFERRY_ADAPTER=hci0",
        f"{devices.EXTRA_DEVICES_KEY}=" + json.dumps([
            {"mac": "02:00:00:00:00:02", "profile_id": _SECOND_ID, "adapter": "hci1"},
        ]),
    )

    chosen = devices.set_default_device("02:00:00:00:00:02", path=path)

    assert chosen == devices.DeviceEntry("02:00:00:00:00:02", _SECOND_ID, "hci1", True)
    assert [(e.mac, e.profile_id, e.default) for e in devices.parse_registry(
        config.read_local_env(path)
    )] == [
        ("02:00:00:00:00:02", _SECOND_ID, True),
        ("02:00:00:00:00:01", _DEFAULT_ID, False),
    ]


def test_set_default_device_is_a_no_op_for_the_current_default(tmp_path):
    path = tmp_path / "local.env"
    _saved(
        path,
        "BLUEFERRY_MAC=02:00:00:00:00:01",
        f"BLUEFERRY_PROFILE_ID={_DEFAULT_ID}",
        "BLUEFERRY_ADAPTER=hci0",
    )
    before = path.read_text(encoding="utf-8")

    assert devices.set_default_device("02:00:00:00:00:01", path=path).default is True
    assert path.read_text(encoding="utf-8") == before
    with pytest.raises(devices.RegistryError, match="no such phone"):
        devices.set_default_device("02:00:00:00:00:09", path=path)


def test_registry_writes_stay_owner_only(tmp_path):
    import stat

    path = tmp_path / "blueferry" / "local.env"

    devices.add_device("02:00:00:00:00:01", adapter="hci0", path=path)

    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_set_default_device_refuses_to_demote_a_phone_without_an_id(tmp_path):
    path = tmp_path / "local.env"
    _saved(
        path,
        "BLUEFERRY_MAC=02:00:00:00:00:01",
        "BLUEFERRY_ADAPTER=hci0",
        f"{devices.EXTRA_DEVICES_KEY}=" + json.dumps([
            {"mac": "02:00:00:00:00:02", "profile_id": _SECOND_ID, "adapter": "hci0"},
        ]),
    )
    before = path.read_text(encoding="utf-8")

    with pytest.raises(devices.RegistryError, match="no profile id"):
        devices.set_default_device("02:00:00:00:00:02", path=path)
    assert path.read_text(encoding="utf-8") == before


def test_add_device_refuses_more_phones_than_the_parser_keeps(tmp_path):
    path = tmp_path / "local.env"
    for index in range(devices.MAX_EXTRA_DEVICES + 1):
        devices.add_device(f"02:00:00:00:01:{index:02X}", adapter="hci0", path=path)

    with pytest.raises(devices.RegistryError, match="too many phones"):
        devices.add_device("02:00:00:00:02:00", adapter="hci0", path=path)
    assert len(devices.parse_registry(config.read_local_env(path))) == devices.MAX_EXTRA_DEVICES + 1


def test_registry_writers_refuse_an_unreadable_file(tmp_path):
    path = tmp_path / "local.env"
    _saved(path, "BLUEFERRY_MAC=02:00:00:00:00:01", "BLUEFERRY_ADAPTER=hci0")
    path.write_bytes(path.read_bytes() + b"\xff\n")  # not UTF-8: unreadable
    before = path.read_bytes()

    with pytest.raises(devices.RegistryError, match="could not read"):
        devices.add_device("02:00:00:00:00:02", adapter="hci0", path=path)
    assert path.read_bytes() == before


def test_remove_device_refuses_a_phone_without_a_profile_id(tmp_path):
    """Its stores are the legacy files, which no removal can erase."""
    path = tmp_path / "local.env"
    _saved(
        path,
        "BLUEFERRY_MAC=02:00:00:00:00:01",
        "BLUEFERRY_ADAPTER=hci0",
        f"{devices.EXTRA_DEVICES_KEY}=" + json.dumps([
            {"mac": "02:00:00:00:00:02", "profile_id": _SECOND_ID, "adapter": "hci0"},
        ]),
    )
    before = path.read_text(encoding="utf-8")

    with pytest.raises(devices.RegistryError, match="no profile id"):
        devices.remove_device("02:00:00:00:00:01", path=path)
    assert path.read_text(encoding="utf-8") == before


def test_a_repeated_profile_id_is_ignored_and_the_first_kept():
    values = _values(**{devices.EXTRA_DEVICES_KEY: json.dumps([
        {"mac": "02:00:00:00:00:02", "profile_id": _DEFAULT_ID, "adapter": "hci0"},
        {"mac": "02:00:00:00:00:03", "profile_id": _SECOND_ID, "adapter": "hci0"},
        {"mac": "02:00:00:00:00:04", "profile_id": _SECOND_ID, "adapter": "hci0"},
    ])})

    assert [(e.mac, e.profile_id) for e in devices.parse_registry(values)] == [
        ("02:00:00:00:00:01", _DEFAULT_ID),
        ("02:00:00:00:00:03", _SECOND_ID),
    ]


def _two_phones(path, *, second_id=_SECOND_ID, second_adapter="hci0"):
    _saved(
        path,
        "BLUEFERRY_MAC=02:00:00:00:00:01",
        f"BLUEFERRY_PROFILE_ID={_DEFAULT_ID}",
        "BLUEFERRY_ADAPTER=hci0",
        f"{devices.EXTRA_DEVICES_KEY}=" + json.dumps([
            {"mac": "02:00:00:00:00:02", "profile_id": second_id, "adapter": second_adapter},
        ]),
    )


def test_remove_device_and_storage_erases_the_removed_phones_folder(isolated_state):
    path = config.LOCAL_ENV_PATH
    path.parent.mkdir(parents=True)
    _two_phones(path)
    config.ensure_phone_dirs(_SECOND_ID)
    config.ensure_phone_dirs(_DEFAULT_ID)
    expected = devices.DeviceEntry("02:00:00:00:00:02", _SECOND_ID, "hci0", False)

    removed = devices.remove_device_and_storage(expected, path=path)

    assert removed == (config.phone_state_dir(_SECOND_ID),)
    assert not config.phone_state_dir(_SECOND_ID).exists()
    assert config.phone_state_dir(_DEFAULT_ID).exists()
    assert [e.mac for e in devices.parse_registry(config.read_local_env(path))] == [
        "02:00:00:00:00:01",
    ]


@pytest.mark.parametrize("changed", [
    {"second_id": _THIRD_ID},
    {"second_adapter": "hci1"},
])
def test_remove_device_and_storage_refuses_a_phone_that_changed(isolated_state, changed):
    """local.env changed since the caller looked: neither entry nor folder goes."""
    path = config.LOCAL_ENV_PATH
    path.parent.mkdir(parents=True)
    _two_phones(path, **changed)
    before = path.read_text(encoding="utf-8")
    for profile_id in (_SECOND_ID, _THIRD_ID):
        config.ensure_phone_dirs(profile_id)
    expected = devices.DeviceEntry("02:00:00:00:00:02", _SECOND_ID, "hci0", False)

    with pytest.raises(devices.RegistryError, match="changed"):
        devices.remove_device_and_storage(expected, path=path)

    assert path.read_text(encoding="utf-8") == before
    assert config.phone_state_dir(_SECOND_ID).exists()
    assert config.phone_state_dir(_THIRD_ID).exists()


def test_remove_device_and_storage_keeps_a_folder_another_phone_names(
    isolated_state, monkeypatch,
):
    path = config.LOCAL_ENV_PATH
    path.parent.mkdir(parents=True)
    _two_phones(path)
    before = path.read_text(encoding="utf-8")
    config.ensure_phone_dirs(_SECOND_ID)
    shared = (
        devices.DeviceEntry("02:00:00:00:00:01", _DEFAULT_ID, "hci0", True),
        devices.DeviceEntry("02:00:00:00:00:02", _SECOND_ID, "hci0", False),
        devices.DeviceEntry("02:00:00:00:00:03", _SECOND_ID, "hci0", False),
    )
    monkeypatch.setattr(devices, "_parse_for_update", lambda _values: shared)

    with pytest.raises(devices.RegistryError, match="another phone"):
        devices.remove_device_and_storage(shared[1], path=path)

    assert path.read_text(encoding="utf-8") == before
    assert config.phone_state_dir(_SECOND_ID).exists()


@pytest.mark.parametrize("raw", [
    "not json",
    "{}",
    json.dumps([{"mac": "not-a-mac", "profile_id": _THIRD_ID, "adapter": "hci0"}]),
    json.dumps([
        {"mac": "02:00:00:00:00:03", "profile_id": _THIRD_ID, "adapter": "hci0"},
        {"mac": "02:00:00:00:00:04", "profile_id": _THIRD_ID, "adapter": "hci0"},
    ]),
    json.dumps([
        {"mac": f"02:00:00:00:03:{index:02X}",
         "profile_id": f"00000000-0000-4000-8000-{index:012d}", "adapter": "hci0"}
        for index in range(devices.MAX_EXTRA_DEVICES + 1)
    ]),
])
@pytest.mark.parametrize("write", ["add", "remove", "default"])
def test_registry_writers_refuse_phone_data_they_could_not_read_in_full(
    tmp_path, raw, write,
):
    """A rewrite would silently drop every phone the parser ignored."""
    path = tmp_path / "local.env"
    _saved(
        path,
        "BLUEFERRY_MAC=02:00:00:00:00:01",
        f"BLUEFERRY_PROFILE_ID={_DEFAULT_ID}",
        "BLUEFERRY_ADAPTER=hci0",
        f"{devices.EXTRA_DEVICES_KEY}={raw}",
    )
    before = path.read_text(encoding="utf-8")
    action = {
        "add": lambda: devices.add_device("02:00:00:00:00:09", adapter="hci0", path=path),
        "remove": lambda: devices.remove_device("02:00:00:00:00:01", path=path),
        "default": lambda: devices.set_default_device("02:00:00:00:00:03", path=path),
    }[write]

    with pytest.raises(devices.RegistryError, match="could not be read in full"):
        action()
    assert path.read_text(encoding="utf-8") == before
