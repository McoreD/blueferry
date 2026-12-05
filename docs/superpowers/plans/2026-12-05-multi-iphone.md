# Multiple iPhones in one BlueFerry daemon — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One BlueFerry daemon supervises a default iPhone with every feature plus any number of secondary iPhones with messages and contacts only, and an unconfigured install keeps one idle daemon instead of a restart loop.

**Architecture:** A device registry in `local.env` names the default phone (`BLUEFERRY_MAC`, `BLUEFERRY_PROFILE_ID`, `BLUEFERRY_ADAPTER`) and the others (`BLUEFERRY_EXTRA_DEVICES`, a JSON array). A new `devices` module reads and writes it. Each registry entry gets a `DeviceLink` that owns that phone's OBEX sessions, supervisors, event sink, contact cache and `BackendOperations`; a `DeviceOperations` router in front of `MessagesService` qualifies another phone's thread keys as `dev:<profile_id>/<key>` and merges "all phones" lists. Each phone keeps its history and contacts under `~/.local/state/blueferry/phones/<profile_id>/`.

**Tech Stack:** Python 3.14 (`/usr/bin/python`), dbus-python, PyGObject/GLib, Typer, Textual, QML (Quickshell), SQLite, pytest + pytest-xdist + hypothesis, Arch packaging through `./build.sh`.

## Global Constraints

- Repository `/home/mike/Work/McoreD/blueferry`, branch `feat/multi-iphone`, base commit `9fd6a110`. Never commit to `main`. No upstream pull request.
- Tests run with `.venv/bin/python -m pytest` (Task 1 Step 1 creates it). Baseline at `9fd6a110` on this host: **7020 passed, 189 skipped, 48 failed, 98 errors**. Every failure and error is in `tests/test_qt_*.py`, `tests/test_qml_presenters.py` (the `org.kde.kirigami` QML module is not installed here) and `tests/test_cli_photos.py::test_photos_recent_and_open` (a clock-dependent date). None is in a file this plan changes. A task is green when it adds no failure beyond this floor.
- The suite stays hermetic as `TESTING.md` requires: no live BlueZ, no OBEX, no contact with the installed daemon or notification service; the `glib_source_guard` fixture makes arming a real GLib timer in a unit test an error.
- No personal data in code, tests or docs. Use MACs such as `02:00:00:00:00:01` and names such as `Test iPhone`.
- `MESSAGES_API_VERSION` stays 2. Existing `Messages1` method signatures do not change. Every new D-Bus method is added to `data/io.weirdware.BlueFerry.xml` in the same commit, because `tests/test_dbus_contract.py` compares the exported surface with that file.
- The GTK and Qt clients are not touched and must keep working against the default phone.
- Do not touch the installed BlueFerry (`blueferry.service`, `/usr/bin/blueferry`) or Bluetooth before Task 16.
- Commits follow Conventional Commits 1.0.0: imperative, at most 72 characters, no trailing period, no `Co-Authored-By` trailer and no mention of AI assistance. Push only when Mike asks, through McoreD over `gh` HTTPS.
- Privilege escalation is one `pkexec` invocation bundling every privileged step; never `sudo`.

## File structure

| File | Responsibility | Change |
| --- | --- | --- |
| `src/blueferry/config.py` | environment and `local.env` configuration, private runtime paths | placeholder constant and `is_configured_mac()`; `BLUEFERRY_EXTRA_DEVICES` key; per-phone path helpers |
| `src/blueferry/devices.py` | registry read model, registry writer, key grammar | new |
| `src/blueferry/cli_devices.py` | `blueferry devices` command | new |
| `src/blueferry/pair_setup.py` | pairing orchestration | `add` mode, public service and bond helpers |
| `src/blueferry/setup_client.py` | setup client used by graphical clients | `add=` on `complete` and `complete_isolated` |
| `src/blueferry/cli.py` | CLI entry points | `--add` flag, `devices` sub-app |
| `src/blueferry/storage_preparation.py` | worker-side storage validation | per-phone paths, legacy migration |
| `src/blueferry/contact_repository.py` | contact cache | `path` parameter |
| `src/blueferry/contacts.py` | contact resolver and cache clearing | `path` parameter |
| `src/blueferry/event_dispatcher.py` | event fan-out | `history_path` for its SQLite sink |
| `src/blueferry/message_backfill.py` | missed-message backfill | `path` on `collect_history` and `store_backfill` |
| `src/blueferry/bus.py` | per-thread OBEX profile connections | owner key becomes (MAC, target) |
| `src/blueferry/obex/sessions.py` | MAP and PBAP sessions | takes the phone MAC |
| `src/blueferry/device_link.py` | one phone's runtime | new |
| `src/blueferry/device_operations.py` | router between `MessagesService` and per-phone operations | new |
| `src/blueferry/daemon.py` | process wiring | links from the registry, registry re-read, status `devices` |
| `src/blueferry/dbus_service.py` | `Messages1` transport adapter | new device methods |
| `data/io.weirdware.BlueFerry.xml` | interface contract | new device methods |
| `src/blueferry/client.py`, `client_wire.py`, `models.py` | shared client layer | device argument and fields |
| `src/blueferry/conversation_state.py` | conversation snapshot | optional `device` |
| `src/blueferry/tui.py`, `tui_options.py` | terminal client | phone filter, phone name, Phones section |
| `src/blueferry/quickshell_bridge.py` | Quickshell bridge | device methods and argument |
| `data/quickshell/shell.qml`, `PhoneSettingsPage.qml`, `QuickshellThreadPreview.qml`, `SetupController.qml` | Quickshell client | filter, phone name, Phones section, `--add` |
| `tests/test_devices.py`, `tests/test_cli_devices.py`, `tests/test_phone_storage.py`, `tests/test_device_link.py`, `tests/test_device_operations.py` | new suites | new |
| `tests/test_client_models.py`, `tests/test_conversation_state.py`, `tests/test_tui.py`, `tests/test_tui_options.py`, `tests/test_quickshell_bridge.py` | existing suites | device arguments, phone filter, phone management |

---

### Task 1: Restart-loop fix

**Files:**
- Modify: `src/blueferry/config.py` (`_configured_mac` and the constants above it)
- Modify: `src/blueferry/daemon.py:2189-2229` (`_check_target_config`)
- Test: `tests/test_config_target.py`, `tests/test_daemon_lifecycle.py`

**Interfaces:**
- Consumes: nothing from earlier tasks.
- Produces: `config.PLACEHOLDER_MAC: str` (`"AA:BB:CC:DD:EE:FF"`) and `config.is_configured_mac(value: str) -> bool`, which is `False` for the placeholder, for an empty string and for anything that is not a MAC. Every later task relies on both.

- [ ] **Step 1: Create the test environment (once per machine)**

```bash
cd /home/mike/Work/McoreD/blueferry
uv venv --python /usr/bin/python --system-site-packages .venv
uv pip install --python .venv/bin/python 'pytest>=7' 'hypothesis>=6.100' pytest-xdist 'ruff>=0.5' 'mypy>=1.10' 'bandit>=1.9' PySide6
.venv/bin/python -m pytest tests/test_config_target.py -q
```

Expected: the last line reads `N passed`. `.venv/` is already in `.gitignore`. Skip this step when `.venv/bin/python` already exists.

- [ ] **Step 2: Write the failing tests**

Append to `tests/test_config_target.py`:

```python
@pytest.mark.parametrize("value, expected", [
    ("02:00:00:00:00:01", True),
    ("02:00:00:00:00:01".lower(), True),
    ("AA:BB:CC:DD:EE:FF", False),
    ("", False),
    ("not-a-mac", False),
])
def test_is_configured_mac_treats_the_placeholder_as_unconfigured(value, expected):
    assert config.is_configured_mac(value) is expected
```

Append to `tests/test_daemon_lifecycle.py`:

```python
def test_unconfigured_install_keeps_the_daemon_running(make_daemon, monkeypatch):
    instance = make_daemon()
    stopped = []
    monkeypatch.setattr(daemon_mod.config, "current_target", lambda: ("", "hci0"))
    monkeypatch.setattr(daemon_mod.config, "IPHONE_MAC", "AA:BB:CC:DD:EE:FF")
    monkeypatch.setattr(daemon_mod.config, "ADAPTER", "hci0")
    monkeypatch.setattr(daemon_mod, "bond_status", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(daemon_mod.main_loop, "quit", lambda: stopped.append(True))

    assert instance._check_target_config() is True
    assert instance._restart_after_upgrade is False
    assert stopped == []
```

- [ ] **Step 3: Run the tests to verify they fail**

```bash
.venv/bin/python -m pytest tests/test_config_target.py tests/test_daemon_lifecycle.py -q
```

Expected: `AttributeError: module 'blueferry.config' has no attribute 'is_configured_mac'`, and `test_unconfigured_install_keeps_the_daemon_running` fails with `assert False is True` because the daemon still takes the "saved iPhone target was cleared" exit.

- [ ] **Step 4: Implement the config helper**

In `src/blueferry/config.py`, replace `_configured_mac` and add the constant and the helper directly above it:

```python
PLACEHOLDER_MAC = "AA:BB:CC:DD:EE:FF"
"""What :func:`_configured_mac` returns while no phone is configured."""


def is_configured_mac(value: str) -> bool:
    """Whether `value` names a real phone.

    The placeholder and an empty value both mean "no phone configured", so a
    daemon that started unconfigured and a freshly read `local.env` compare
    equal instead of looking like a cleared target.
    """
    normalized = str(value).strip().upper()
    return is_valid_mac(normalized) and normalized != PLACEHOLDER_MAC


def _configured_mac() -> str:
    value = os.environ.get("BLUEFERRY_MAC", "").strip().upper()
    return value if is_valid_mac(value) else PLACEHOLDER_MAC
```

Leave the literal `"AA:BB:CC:DD:EE:FF"` in `cli.py:101`, `cli.py:104` and `pair_setup.py:117` alone; tests pin those.

- [ ] **Step 5: Keep the daemon running while both sides are unconfigured**

In `src/blueferry/daemon.py`, change the first lines of `_check_target_config`:

```python
    def _check_target_config(self) -> bool:
        mac, adapter = config.current_target()
        if not config.is_configured_mac(mac) and not config.is_configured_mac(
            config.IPHONE_MAC
        ):
            # Nothing is saved and nothing was configured at startup: stay up
            # and idle so a client can pair the first phone.
            return True
        if mac == config.IPHONE_MAC and adapter == config.ADAPTER:
```

Everything below that `if` is unchanged: a cleared target with a configured daemon still stops the daemon, a changed target still sets `_restart_after_upgrade` and quits, and a removed bond still stops it.

- [ ] **Step 6: Run the tests to verify they pass**

```bash
.venv/bin/python -m pytest tests/test_config_target.py tests/test_daemon_lifecycle.py tests/test_pair_setup.py tests/test_cli_pairing.py -q
```

Expected: all pass, including `test_clearing_saved_target_stops_daemon_without_restart` and `test_changing_saved_target_requests_restart`.

- [ ] **Step 7: Commit**

```bash
git add src/blueferry/config.py src/blueferry/daemon.py tests/test_config_target.py tests/test_daemon_lifecycle.py
git commit -m "fix(daemon): stay up while no phone is configured"
```

---

### Task 2: Registry read model and key grammar

**Files:**
- Create: `src/blueferry/devices.py`
- Modify: `src/blueferry/config.py:14-51` (`LOCAL_ENV_KEYS`)
- Test: `tests/test_devices.py`

**Interfaces:**
- Consumes: `config.is_configured_mac`, `config.is_valid_mac`, `config.is_valid_adapter`, `config.is_valid_profile_id`, `config.read_local_env`, `config.EXPLICIT_ENV_KEYS`, `config.PROFILE_ID_KEY`, `config.IPHONE_MAC`, `config.ADAPTER`, `config.current_profile_id`.
- Produces:
  - `devices.EXTRA_DEVICES_KEY: str = "BLUEFERRY_EXTRA_DEVICES"`
  - `devices.RegistryError(ValueError)`
  - `devices.DeviceEntry` — frozen, slotted: `mac: str`, `profile_id: str`, `adapter: str`, `default: bool`, and property `id -> str` (the profile id).
  - `devices.parse_registry(values: Mapping[str, str], *, default_profile_id: str | None = None) -> tuple[DeviceEntry, ...]`
  - `devices.load_registry() -> tuple[DeviceEntry, ...]`
  - `devices.find_entry(entries: Iterable[DeviceEntry], identifier: str) -> DeviceEntry | None`
  - `devices.DEVICE_KEY_PREFIX: str = "dev:"`, `devices.qualified_key(profile_id: str, key: str) -> str`, `devices.split_key(key: str) -> tuple[str, str]`, `devices.is_qualified_key(key: str) -> bool`
  - A `DeviceEntry` with `profile_id == ""` means the legacy single-phone layout: that phone keeps using `config.EVENTS_DB` and `config.SETTINGS_JSON`.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_devices.py`:

```python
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
```

- [ ] **Step 2: Run the tests to verify they fail**

```bash
.venv/bin/python -m pytest tests/test_devices.py -q
```

Expected: collection error, `ModuleNotFoundError: No module named 'blueferry.devices'`.

- [ ] **Step 3: Allow the new key in local.env**

In `src/blueferry/config.py`, add the key to `LOCAL_ENV_KEYS` directly after `"BLUEFERRY_ADAPTER"`:

```python
    "BLUEFERRY_ADAPTER",
    "BLUEFERRY_EXTRA_DEVICES",
```

- [ ] **Step 4: Create the registry read model**

Create `src/blueferry/devices.py`:

```python
"""The device registry: the default phone and the other phones in local.env.

`local.env` stays the only configuration file. The default phone keeps the
keys it always had; `BLUEFERRY_EXTRA_DEVICES` holds a JSON array of the other
phones as objects with `mac`, `profile_id` and `adapter`.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from blueferry import config
from blueferry.private_files import atomic_write_private_text, private_file_lock

log = logging.getLogger(__name__)

EXTRA_DEVICES_KEY = "BLUEFERRY_EXTRA_DEVICES"
DEVICE_KEY_PREFIX = "dev:"
_KEY_SEPARATOR = "/"
# A registry this long is a mistake, not a household.
MAX_EXTRA_DEVICES = 16


class RegistryError(ValueError):
    """A registry change was refused."""


@dataclass(frozen=True, slots=True)
class DeviceEntry:
    """One phone in the registry.

    An empty `profile_id` is the legacy single-phone layout: that phone keeps
    the paths in `config` instead of a directory of its own.
    """

    mac: str
    profile_id: str
    adapter: str
    default: bool

    @property
    def id(self) -> str:
        """The profile id clients use as this phone's device id."""
        return self.profile_id


def _entry(item: object) -> DeviceEntry | None:
    if not isinstance(item, Mapping):
        return None
    mac = str(item.get("mac", "")).strip().upper()
    profile_id = str(item.get("profile_id", "")).strip()
    adapter = str(item.get("adapter", "")).strip()
    if not config.is_configured_mac(mac):
        return None
    if not config.is_valid_profile_id(profile_id):
        return None
    if not config.is_valid_adapter(adapter):
        return None
    return DeviceEntry(mac, profile_id, adapter, False)


def _extra_items(raw: object) -> list[object]:
    text = str(raw or "").strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
    except ValueError:
        log.warning("ignoring %s: it is not valid JSON", EXTRA_DEVICES_KEY)
        return []
    if not isinstance(parsed, list):
        log.warning("ignoring %s: it is not a JSON array", EXTRA_DEVICES_KEY)
        return []
    return parsed[:MAX_EXTRA_DEVICES]


def parse_registry(
    values: Mapping[str, str], *, default_profile_id: str | None = None,
) -> tuple[DeviceEntry, ...]:
    """Build the ordered registry from one `local.env` mapping.

    The default phone comes first and every other phone follows in the order
    it was saved. An entry with an invalid MAC, adapter or profile id is
    ignored and logged, and a MAC may appear only once. With no usable
    default the first remaining phone answers as the default.
    """
    entries: list[DeviceEntry] = []
    seen: set[str] = set()
    default_mac = str(values.get("BLUEFERRY_MAC", "")).strip().upper()
    default_adapter = str(values.get("BLUEFERRY_ADAPTER", "")).strip() or "hci0"
    profile_id = (
        str(values.get(config.PROFILE_ID_KEY, "")).strip()
        if default_profile_id is None
        else str(default_profile_id).strip()
    )
    if config.is_configured_mac(default_mac) and config.is_valid_adapter(default_adapter):
        if profile_id and not config.is_valid_profile_id(profile_id):
            log.warning("the saved phone's profile id is invalid; using the legacy layout")
            profile_id = ""
        entries.append(DeviceEntry(default_mac, profile_id, default_adapter, True))
        seen.add(default_mac)
    elif default_mac:
        log.warning("ignoring the saved phone: its MAC or adapter is invalid")
    for item in _extra_items(values.get(EXTRA_DEVICES_KEY, "")):
        entry = _entry(item)
        if entry is None or entry.mac in seen:
            log.warning("ignoring an invalid or duplicate phone entry")
            continue
        seen.add(entry.mac)
        entries.append(entry)
    if entries and not entries[0].default:
        log.warning("no valid default phone is saved; the first phone answers as the default")
        entries[0] = replace(entries[0], default=True)
    return tuple(entries)


def load_registry() -> tuple[DeviceEntry, ...]:
    """Read the registry a newly started process would use right now.

    An explicit `BLUEFERRY_MAC` in the process environment stays a
    single-phone run, as it has always been.
    """
    if "BLUEFERRY_MAC" in config.EXPLICIT_ENV_KEYS:
        mac = config.IPHONE_MAC
        if not config.is_configured_mac(mac):
            return ()
        return (DeviceEntry(mac, config.current_profile_id(mac) or "", config.ADAPTER, True),)
    values = config.read_local_env()
    default_mac = str(values.get("BLUEFERRY_MAC", "")).strip().upper()
    profile_id = str(values.get(config.PROFILE_ID_KEY, "")).strip()
    if config.is_configured_mac(default_mac) and not config.is_valid_profile_id(profile_id):
        # Pairing writes the id. A legacy file gets one here, under the same
        # lock, so the phone's store has a name.
        profile_id = config.current_profile_id(default_mac) or ""
    return parse_registry(values, default_profile_id=profile_id)


def find_entry(entries: Iterable[DeviceEntry], identifier: str) -> DeviceEntry | None:
    """The phone with this profile id, or with this MAC."""
    wanted = str(identifier).strip()
    for entry in entries:
        if entry.profile_id and entry.profile_id == wanted:
            return entry
    normalized = wanted.upper()
    return next((entry for entry in entries if entry.mac == normalized), None)


def qualified_key(profile_id: str, key: str) -> str:
    """Prefix `key` so only `profile_id`'s phone can be meant."""
    return f"{DEVICE_KEY_PREFIX}{profile_id}{_KEY_SEPARATOR}{key}"


def split_key(key: str) -> tuple[str, str]:
    """`(profile_id, key)`; an unqualified key returns `("", key)`."""
    text = str(key or "")
    if not text.startswith(DEVICE_KEY_PREFIX):
        return "", text
    profile_id, separator, rest = text[len(DEVICE_KEY_PREFIX):].partition(_KEY_SEPARATOR)
    if not separator or not config.is_valid_profile_id(profile_id):
        return "", text
    return profile_id, rest


def is_qualified_key(key: str) -> bool:
    """Whether `key` names another phone than the default one."""
    return split_key(key)[0] != ""
```

The unused imports `Path`, `atomic_write_private_text` and `private_file_lock` are used by Task 3; `replace` is used above. Ruff's `F401` flags unused imports, so if Task 3 is not in the same session add `# noqa: F401` to those three imports until Task 3 lands.

- [ ] **Step 5: Run the tests to verify they pass**

```bash
.venv/bin/python -m pytest tests/test_devices.py tests/test_config_target.py tests/test_pair_setup.py -q
```

Expected: all pass. `test_write_local_env_preserves_settings_and_is_private` still passes because the new key is only written when a phone is registered.

- [ ] **Step 6: Commit**

```bash
git add src/blueferry/config.py src/blueferry/devices.py tests/test_devices.py
git commit -m "feat(devices): read the phone registry from local.env"
```

---

### Task 3: Registry writer and per-phone paths

**Files:**
- Modify: `src/blueferry/devices.py`
- Modify: `src/blueferry/config.py:525-596` (runtime paths and `ensure_dirs`)
- Test: `tests/test_devices.py`, `tests/test_state_permissions.py`

**Interfaces:**
- Consumes: `devices.parse_registry`, `devices.find_entry`, `config.read_local_env`, `private_files.private_file_lock`, `private_files.atomic_write_private_text`.
- Produces:
  - `devices.add_device(mac: str, *, adapter: str, profile_id: str | None = None, path: Path | None = None) -> DeviceEntry` — the first phone in an empty registry becomes the default; a duplicate MAC raises `RegistryError`.
  - `devices.remove_device(identifier: str, *, path: Path | None = None) -> DeviceEntry` — returns the removed phone; a removed default promotes the first remaining phone, which keeps its profile id.
  - `devices.set_default_device(identifier: str, *, path: Path | None = None) -> DeviceEntry` — swaps which phone is default; no phone changes its profile id.
  - `config.phone_state_dir(profile_id: str) -> Path`, `config.phone_events_db(profile_id) -> Path`, `config.phone_contacts_db(profile_id) -> Path`, `config.phone_calls_db(profile_id) -> Path`, `config.phone_settings_json(profile_id) -> Path`, `config.ensure_phone_dirs(profile_id) -> Path`, `config.delete_phone_storage(profile_id) -> tuple[Path, ...]`. An empty profile id returns the legacy paths.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_devices.py`:

```python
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
```

Append to `tests/test_state_permissions.py`:

```python
_PROFILE_ID = "11111111-1111-4111-8111-111111111111"
_SECOND_ID = "22222222-2222-4222-8222-222222222222"


def test_phone_state_directory_is_owner_only(isolated_state):
    directory = config.ensure_phone_dirs(_PROFILE_ID)

    assert directory == config.STATE_DIR / "phones" / _PROFILE_ID
    assert _mode(config.STATE_DIR / "phones") == 0o700
    assert _mode(directory) == 0o700
    assert config.phone_events_db(_PROFILE_ID) == directory / "events.sqlite"
    assert config.phone_contacts_db(_PROFILE_ID) == directory / "contacts.sqlite"
    assert config.phone_calls_db(_PROFILE_ID) == directory / "calls.sqlite"
    assert config.phone_settings_json(_PROFILE_ID).name == f"settings.{_PROFILE_ID}.json"


def test_legacy_layout_keeps_the_existing_paths(isolated_state):
    assert config.phone_events_db("") == config.EVENTS_DB
    assert config.phone_contacts_db("") == config.CONTACTS_DB
    assert config.phone_calls_db("") == config.CALLS_DB
    assert config.phone_settings_json("") == config.SETTINGS_JSON
    assert config.ensure_phone_dirs("") == config.STATE_DIR
    assert config.delete_phone_storage("") == ()


def test_invalid_profile_id_is_refused():
    with pytest.raises(ValueError, match="invalid phone profile id"):
        config.phone_state_dir("nonsense")
    with pytest.raises(ValueError, match="invalid phone profile id"):
        config.phone_settings_json("nonsense")


def test_delete_phone_storage_removes_only_that_phone(isolated_state):
    config.ensure_phone_dirs(_PROFILE_ID)
    config.ensure_phone_dirs(_SECOND_ID)
    (config.phone_state_dir(_SECOND_ID) / "events.sqlite").write_text("x", encoding="utf-8")
    document = config.phone_settings_json(_SECOND_ID)
    document.parent.mkdir(parents=True, exist_ok=True)
    document.write_text("{}", encoding="utf-8")

    removed = config.delete_phone_storage(_SECOND_ID)

    assert set(removed) == {config.phone_state_dir(_SECOND_ID), document}
    assert config.phone_state_dir(_PROFILE_ID).is_dir()
    assert not document.exists()
    assert config.delete_phone_storage(_SECOND_ID) == ()
```

- [ ] **Step 2: Run the tests to verify they fail**

```bash
.venv/bin/python -m pytest tests/test_devices.py tests/test_state_permissions.py -q
```

Expected: `AttributeError: module 'blueferry.devices' has no attribute 'add_device'` and `AttributeError: module 'blueferry.config' has no attribute 'phone_state_dir'`.

- [ ] **Step 3: Add the per-phone paths to config**

In `src/blueferry/config.py`, add `import shutil` next to `import re`, then replace `ensure_dirs` with the helpers below. Everything else in the runtime-path section stays as it is.

```python
PHONES_DIR_NAME = "phones"


def phone_state_dir(profile_id: str) -> Path:
    """One phone's private state directory; an empty id keeps the legacy layout."""
    if not profile_id:
        return STATE_DIR
    if not is_valid_profile_id(profile_id):
        raise ValueError(f"invalid phone profile id: {profile_id!r}")
    return STATE_DIR / PHONES_DIR_NAME / profile_id


def phone_events_db(profile_id: str) -> Path:
    return EVENTS_DB if not profile_id else phone_state_dir(profile_id) / "events.sqlite"


def phone_contacts_db(profile_id: str) -> Path:
    return CONTACTS_DB if not profile_id else phone_state_dir(profile_id) / "contacts.sqlite"


def phone_calls_db(profile_id: str) -> Path:
    return CALLS_DB if not profile_id else phone_state_dir(profile_id) / "calls.sqlite"


def phone_settings_json(profile_id: str) -> Path:
    """The settings document holding one phone's thread-keyed preferences."""
    if not profile_id:
        return SETTINGS_JSON
    if not is_valid_profile_id(profile_id):
        raise ValueError(f"invalid phone profile id: {profile_id!r}")
    return CONFIG_DIR / f"settings.{profile_id}.json"


def _secure_state_directory(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True, mode=STATE_DIR_MODE)
    if directory.is_symlink():
        raise PermissionError(f"private state directory is a symlink: {directory}")
    state = directory.stat()
    if not stat.S_ISDIR(state.st_mode) or state.st_uid != os.getuid():
        raise PermissionError(f"private state directory has the wrong owner/type: {directory}")
    if state.st_mode & 0o777 != STATE_DIR_MODE:
        directory.chmod(STATE_DIR_MODE)
    if directory.stat().st_mode & 0o777 != STATE_DIR_MODE:
        raise PermissionError(f"could not secure private state directory: {directory}")


def _secure_state_file(path: Path) -> None:
    if not path.exists() and not path.is_symlink():
        return
    if path.is_symlink():
        raise PermissionError(f"private state file is a symlink: {path}")
    current = path.stat()
    if not stat.S_ISREG(current.st_mode) or current.st_uid != os.getuid():
        raise PermissionError(f"private state file has the wrong owner/type: {path}")
    if current.st_mode & 0o777 != STATE_FILE_MODE:
        path.chmod(STATE_FILE_MODE)
    if path.stat().st_mode & 0o777 != STATE_FILE_MODE:
        raise PermissionError(f"could not secure private state file: {path}")


def ensure_dirs() -> None:
    """Create the state dir owner-only, and repair the mode if it predates
    this (earlier versions created it 0755, leaking messages + contacts to
    every local account). Also tightens files already sitting in it."""
    _secure_state_directory(STATE_DIR)
    for path in (EVENTS_DB, CONTACTS_DB, CALLS_DB):
        _secure_state_file(path)


def ensure_phone_dirs(profile_id: str) -> Path:
    """Create one phone's private state directory and tighten its files."""
    if not profile_id:
        ensure_dirs()
        return STATE_DIR
    directory = phone_state_dir(profile_id)
    _secure_state_directory(STATE_DIR / PHONES_DIR_NAME)
    _secure_state_directory(directory)
    for path in (
        phone_events_db(profile_id),
        phone_contacts_db(profile_id),
        phone_calls_db(profile_id),
    ):
        _secure_state_file(path)
    return directory


def delete_phone_storage(profile_id: str) -> tuple[Path, ...]:
    """Erase one phone's state directory and settings document.

    Returns the paths that existed and were removed. The legacy layout has no
    profile id and is never deleted here; it belongs to the default phone.
    """
    if not profile_id:
        return ()
    removed: list[Path] = []
    directory = phone_state_dir(profile_id)
    if directory.is_symlink():
        raise PermissionError(f"private state directory is a symlink: {directory}")
    if directory.is_dir():
        shutil.rmtree(directory)
        removed.append(directory)
    document = phone_settings_json(profile_id)
    if document.is_symlink():
        raise PermissionError(f"private settings document is a symlink: {document}")
    if document.exists():
        document.unlink()
        removed.append(document)
    return tuple(removed)
```

- [ ] **Step 4: Add the registry writer**

Append to `src/blueferry/devices.py` (and drop the `# noqa: F401` markers from Task 2 if you added them):

```python
def _write_values(values: Mapping[str, str], target: Path) -> None:
    ordered = [
        "BLUEFERRY_MAC",
        config.PROFILE_ID_KEY,
        "BLUEFERRY_ADAPTER",
        "BLUEFERRY_ANCS_ENABLED",
    ]
    ordered.extend(sorted(config.LOCAL_ENV_KEYS - set(ordered)))
    content = "".join(f"{key}={values[key]}\n" for key in ordered if key in values)
    atomic_write_private_text(
        target, content, maximum_bytes=config.MAX_CONFIG_FILE_BYTES,
    )


def _save(
    target: Path, values: dict[str, str], entries: Sequence[DeviceEntry],
) -> tuple[DeviceEntry, ...]:
    """Write `entries` back: the first phone as the default, the rest as JSON."""
    ordered = [replace(entry, default=index == 0) for index, entry in enumerate(entries)]
    if ordered:
        default = ordered[0]
        values["BLUEFERRY_MAC"] = default.mac
        values["BLUEFERRY_ADAPTER"] = default.adapter
        if default.profile_id:
            values[config.PROFILE_ID_KEY] = default.profile_id
        else:
            values.pop(config.PROFILE_ID_KEY, None)
    else:
        for key in (
            "BLUEFERRY_MAC",
            config.PROFILE_ID_KEY,
            "BLUEFERRY_ADAPTER",
            "BLUEFERRY_ANCS_ENABLED",
        ):
            values.pop(key, None)
    extras = [
        {"mac": entry.mac, "profile_id": entry.profile_id, "adapter": entry.adapter}
        for entry in ordered[1:]
    ]
    if extras:
        values[EXTRA_DEVICES_KEY] = json.dumps(extras, separators=(",", ":"))
    else:
        values.pop(EXTRA_DEVICES_KEY, None)
    _write_values(values, target)
    return tuple(ordered)


def add_device(
    mac: str, *, adapter: str, profile_id: str | None = None, path: Path | None = None,
) -> DeviceEntry:
    """Register one more phone; the first phone in an empty registry is the default."""
    normalized = str(mac).strip().upper()
    if not config.is_configured_mac(normalized):
        raise RegistryError("invalid Bluetooth device address")
    if not config.is_valid_adapter(adapter):
        raise RegistryError("invalid Bluetooth adapter name")
    if profile_id is not None and not config.is_valid_profile_id(profile_id):
        raise RegistryError("invalid phone profile id")
    target = path or config.LOCAL_ENV_PATH
    try:
        with private_file_lock(target):
            values = config.read_local_env(target)
            entries = list(parse_registry(values))
            if any(entry.mac == normalized for entry in entries):
                raise RegistryError("that phone is already registered")
            entries.append(DeviceEntry(normalized, profile_id or str(uuid.uuid4()), adapter, False))
            saved = _save(target, values, entries)
    except RegistryError:
        raise
    except (OSError, ValueError) as error:
        raise RegistryError(f"could not save the device registry: {error}") from error
    return saved[-1]


def remove_device(identifier: str, *, path: Path | None = None) -> DeviceEntry:
    """Drop one phone and return it; a removed default promotes the next phone."""
    target = path or config.LOCAL_ENV_PATH
    try:
        with private_file_lock(target):
            values = config.read_local_env(target)
            entries = list(parse_registry(values))
            removed = find_entry(entries, identifier)
            if removed is None:
                raise RegistryError("no such phone")
            _save(target, values, [entry for entry in entries if entry is not removed])
    except RegistryError:
        raise
    except (OSError, ValueError) as error:
        raise RegistryError(f"could not save the device registry: {error}") from error
    return removed


def set_default_device(identifier: str, *, path: Path | None = None) -> DeviceEntry:
    """Make one phone the default; every phone keeps its profile id and store."""
    target = path or config.LOCAL_ENV_PATH
    try:
        with private_file_lock(target):
            values = config.read_local_env(target)
            entries = list(parse_registry(values))
            chosen = find_entry(entries, identifier)
            if chosen is None:
                raise RegistryError("no such phone")
            if chosen.default:
                return chosen
            saved = _save(target, values, [chosen, *(e for e in entries if e is not chosen)])
    except RegistryError:
        raise
    except (OSError, ValueError) as error:
        raise RegistryError(f"could not save the device registry: {error}") from error
    return saved[0]
```

Add `import uuid` and `Sequence` to the imports at the top of `devices.py`: `from collections.abc import Iterable, Mapping, Sequence`.

- [ ] **Step 5: Run the tests to verify they pass**

```bash
.venv/bin/python -m pytest tests/test_devices.py tests/test_state_permissions.py tests/test_storage_recovery.py tests/test_private_files.py -q
```

Expected: all pass. The existing permission tests still pass because `ensure_dirs` keeps its behaviour.

- [ ] **Step 6: Commit**

```bash
git add src/blueferry/config.py src/blueferry/devices.py tests/test_devices.py tests/test_state_permissions.py
git commit -m "feat(devices): write the registry and add per-phone paths"
```

---

### Task 4: Pair a second phone without losing the first

**Files:**
- Modify: `src/blueferry/pair_setup.py` (`complete_pairing`, `_execute_pairing`, `_handoff_to_daemon`)
- Modify: `src/blueferry/setup_client.py:365-420` (`complete`, `complete_isolated`)
- Modify: `src/blueferry/cli.py:338-413` (`pairing_complete`)
- Test: `tests/test_pair_setup.py`, `tests/test_cli_pairing.py`

**Interfaces:**
- Consumes: `devices.add_device`, `config.is_configured_mac`.
- Produces:
  - `pair_setup.complete_pairing(mac, *, adapter=None, confirmation=None, display=None, compatibility_mode=False, explicit_pairing=False, transports_changed=None, add=False, _allow_headless=False) -> PairingOutcome`
  - `pair_setup._execute_pairing(mac, *, ..., add: bool = False)` and `pair_setup._handoff_to_daemon(device, adapter, policy, attempt, *, add: bool = False, transports_changed=None)`
  - `SetupClient.complete(mac, *, confirmation, adapter=None, display=None, compatibility_mode=False, explicit_pairing=False, transports_changed=None, add=False)`
  - `SetupClient.complete_isolated(mac, *, confirmation, display=None, adapter=None, replace_saved_mac="", compatibility_mode=False, explicit_pairing=False, add=False)`
  - The hidden CLI flag `pairing-complete <mac> --add`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_pair_setup.py`:

```python
def _policy(*, ancs_enabled: bool = True):
    from blueferry.pairing_policy import PairingMode, PairingPolicy

    return PairingPolicy(
        mode=PairingMode.FULL if ancs_enabled else PairingMode.COMPATIBILITY,
        pairing_strategy="host-initiated",
        ancs_capable=ancs_enabled,
        ancs_enabled=ancs_enabled,
        solicitation_enabled=ancs_enabled,
        user_forced=False,
        reason="test",
    )


def test_add_mode_registers_a_second_phone_and_keeps_the_saved_one(tmp_path, monkeypatch):
    destination = tmp_path / "local.env"
    destination.write_text(
        "BLUEFERRY_MAC=02:00:00:00:00:01\n"
        "BLUEFERRY_PROFILE_ID=11111111-1111-4111-8111-111111111111\n"
        "BLUEFERRY_ADAPTER=hci0\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(pair_setup, "LOCAL_ENV_PATH", destination)
    monkeypatch.setattr(pair_setup, "_restart_user_service", lambda: None)
    monkeypatch.setattr(pair_setup, "_record_bluez_state", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(pair_setup.quirks_report, "mark", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        pair_setup,
        "_wait_for_daemon_transports",
        lambda **_kwargs: pair_setup.PairingTransports(map=True, pbap=True),
    )
    second = pair_setup.PairedDevice(
        mac="02:00:00:00:00:02",
        name="Second iPhone",
        icon="phone",
        trusted=True,
        connected=True,
        paired=True,
        adapter_path="/org/bluez/hci0",
        device_path="/org/bluez/hci0/dev_02_00_00_00_00_02",
        uuids=frozenset(),
        services_resolved=True,
    )

    transports = pair_setup._handoff_to_daemon(second, "hci0", _policy(), {}, add=True)

    assert transports.map is True
    values = config.read_local_env(destination)
    assert values["BLUEFERRY_MAC"] == "02:00:00:00:00:01"
    assert values["BLUEFERRY_PROFILE_ID"] == "11111111-1111-4111-8111-111111111111"
    (extra,) = json.loads(values["BLUEFERRY_EXTRA_DEVICES"])
    assert extra["mac"] == "02:00:00:00:00:02"
    assert extra["adapter"] == "hci0"
    assert uuid.UUID(extra["profile_id"]).version == 4


def test_add_mode_on_an_unconfigured_install_saves_the_first_phone(tmp_path, monkeypatch):
    destination = tmp_path / "local.env"
    monkeypatch.setattr(pair_setup, "LOCAL_ENV_PATH", destination)
    monkeypatch.setattr(pair_setup, "_restart_user_service", lambda: None)
    monkeypatch.setattr(pair_setup, "_record_bluez_state", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(pair_setup.quirks_report, "mark", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        pair_setup,
        "_wait_for_daemon_transports",
        lambda **_kwargs: pair_setup.PairingTransports(),
    )
    phone = _device(paired=True)

    pair_setup._handoff_to_daemon(phone, "hci0", _policy(ancs_enabled=False), {}, add=True)

    values = config.read_local_env(destination)
    assert values["BLUEFERRY_MAC"] == "02:00:00:00:00:01"
    assert values["BLUEFERRY_ANCS_ENABLED"] == "false"
    assert "BLUEFERRY_EXTRA_DEVICES" not in values


def test_add_mode_refuses_a_phone_that_is_already_registered(tmp_path, monkeypatch):
    destination = tmp_path / "local.env"
    destination.write_text(
        "BLUEFERRY_MAC=02:00:00:00:00:01\n"
        "BLUEFERRY_PROFILE_ID=11111111-1111-4111-8111-111111111111\n"
        "BLUEFERRY_ADAPTER=hci0\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(pair_setup, "LOCAL_ENV_PATH", destination)
    monkeypatch.setattr(pair_setup, "_restart_user_service", lambda: None)
    monkeypatch.setattr(pair_setup, "_record_bluez_state", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(pair_setup.quirks_report, "mark", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        pair_setup,
        "_wait_for_daemon_transports",
        lambda **_kwargs: pair_setup.PairingTransports(),
    )

    with pytest.raises(pair_setup.PairingError, match="already registered"):
        pair_setup._handoff_to_daemon(_device(paired=True), "hci0", _policy(), {}, add=True)
```

Append to `tests/test_cli_pairing.py`:

```python
def test_add_mode_never_prepares_a_replacement(monkeypatch):
    observed = []

    class Setup:
        def complete(
            self, mac, *, confirmation, display, adapter=None,
            compatibility_mode=False, explicit_pairing=False,
            transports_changed=None, add=False,
        ):
            observed.append((mac, adapter, add))
            return SimpleNamespace(to_dict=lambda: {"ok": True, "device": {"mac": mac}})

    monkeypatch.setattr(setup_client, "SetupClient", Setup)
    monkeypatch.setattr(devices, "load_registry", lambda: ())

    result = CliRunner().invoke(
        cli.app,
        ["pairing-complete", "02:00:00:00:00:02", "--interactive-agent", "--add"],
        input="yes\n",
    )

    assert result.exit_code == 0, result.output
    assert observed == [("02:00:00:00:00:02", None, True)]


def test_add_mode_refuses_a_registered_phone_and_a_replacement(monkeypatch):
    calls = []

    class Setup:
        def prepare_replacement(self, *_args, **_kwargs):
            calls.append("replace")

        def complete(self, *_args, **_kwargs):
            calls.append("pair")

    monkeypatch.setattr(setup_client, "SetupClient", Setup)
    monkeypatch.setattr(
        devices, "load_registry",
        lambda: (devices.DeviceEntry("02:00:00:00:00:02", "11111111-1111-4111-8111-111111111111", "hci0", True),),
    )

    registered = CliRunner().invoke(
        cli.app,
        ["pairing-complete", "02:00:00:00:00:02", "--interactive-agent", "--add"],
        input="yes\n",
    )
    both = CliRunner().invoke(
        cli.app,
        [
            "pairing-complete", "02:00:00:00:00:02", "--interactive-agent",
            "--add", "--replace-saved-mac", "02:00:00:00:00:01",
        ],
        input="yes\n",
    )

    assert registered.exit_code == 2
    assert json.loads(registered.stdout.splitlines()[-1])["error"] == "that phone is already registered"
    assert both.exit_code == 2
    assert "--add cannot be combined" in both.stdout
    assert calls == []
```

Add `devices` to the imports at the top of `tests/test_cli_pairing.py`: `from blueferry import cli, devices, pairing_cli, quirks_report, setup_client`.

- [ ] **Step 2: Run the tests to verify they fail**

```bash
.venv/bin/python -m pytest tests/test_pair_setup.py tests/test_cli_pairing.py -q
```

Expected: `TypeError: _handoff_to_daemon() got an unexpected keyword argument 'add'` and `No such option: --add`.

- [ ] **Step 3: Thread add mode through pairing**

In `src/blueferry/pair_setup.py`:

1. Add `from blueferry import devices` to the imports.
2. Give `complete_pairing` the keyword and record it:

```python
    transports_changed: TransportCallback | None = None,
    add: bool = False,
    _allow_headless: bool = False,
) -> PairingOutcome:
    """Pair if needed and finish every Linux-side BlueFerry setup step.

    With `add` the phone joins the registry as a secondary instead of
    replacing the saved one, and nothing already paired is forgotten.
    """
    if confirmation is None and not _allow_headless:
        raise PairingError("Pairing requires an interactive confirmation callback")
    attempt = quirks_report.start_attempt(interactive=confirmation is not None)
    attempt["pairing_options"] = {
        "compatibility_mode": bool(compatibility_mode),
        "explicit_pairing": bool(explicit_pairing),
        "add": bool(add),
    }
    try:
        outcome = _execute_pairing(
            mac,
            adapter=adapter,
            confirmation=confirmation,
            display=display,
            compatibility_mode=compatibility_mode,
            explicit_pairing=explicit_pairing,
            transports_changed=transports_changed,
            attempt=attempt,
            add=add,
        )
```

3. Add `add: bool = False` to `_execute_pairing` and pass it on:

```python
        transports = _handoff_to_daemon(
            device,
            selected_adapter,
            policy,
            attempt,
            add=add,
            transports_changed=transports_changed,
        )
```

4. Replace the first lines of `_handoff_to_daemon`:

```python
def _handoff_to_daemon(
    device: PairedDevice,
    adapter: str,
    policy: PairingPolicy,
    attempt: PairingAttempt,
    *,
    add: bool = False,
    transports_changed: TransportCallback | None = None,
) -> PairingTransports:
    saved = config.read_local_env(LOCAL_ENV_PATH)
    if add and config.is_configured_mac(saved.get("BLUEFERRY_MAC", "")):
        # A second phone: keep the saved default and append this one. An
        # already bonded phone is adopted here without re-pairing, because
        # _run_pairing_transaction() returns early for a paired device.
        try:
            devices.add_device(device.mac, adapter=adapter, path=LOCAL_ENV_PATH)
        except devices.RegistryError as error:
            raise PairingError(str(error)) from error
        log.debug("added %s to the device registry; restarting user service", device.mac)
    elif policy.ancs_enabled:
        write_local_env(device.mac, adapter)
    else:
        write_local_env(device.mac, adapter, False)
    log.debug("saved paired target %s; restarting user service", device.mac)
```

Everything after that in `_handoff_to_daemon` is unchanged: the service restart and `_wait_for_daemon_transports` still run.

- [ ] **Step 4: Forward the flag from the setup client and the CLI**

In `src/blueferry/setup_client.py`, add `add: bool = False` to `complete` and pass `add=add` to `pair_setup.complete_pairing`; add `add: bool = False` to `complete_isolated` and, next to the other flags:

```python
        if explicit_pairing:
            command.append("--explicit-pairing")
        if add:
            command.append("--add")
```

In `src/blueferry/cli.py`, add `from blueferry import devices` to the top-level imports, add the option and the two refusals, and pass the flag:

```python
@app.command("pairing-complete", hidden=True)
def pairing_complete(
    mac: str,
    interactive_agent: bool = typer.Option(False, "--interactive-agent", hidden=True),
    adapter: str = typer.Option("", "--adapter"),
    replace_saved_mac: str = typer.Option("", "--replace-saved-mac", hidden=True),
    add: bool = typer.Option(False, "--add", hidden=True),
    compatibility_mode: bool = typer.Option(
        False, "--compatibility-mode", hidden=True,
    ),
    explicit_pairing: bool = typer.Option(
        False, "--explicit-pairing", hidden=True,
    ),
    debug: bool = typer.Option(False, "--debug"),
) -> None:
```

```python
        setup = SetupClient()
        selected = adapter.strip() or None
        if add:
            if replace_saved_mac:
                raise PairingError(
                    "--add cannot be combined with --replace-saved-mac"
                )
            if any(entry.mac == mac.strip().upper() for entry in devices.load_registry()):
                raise PairingError("that phone is already registered")
        if replace_saved_mac:
            compatibility = setup.compatibility(selected)
            if not compatibility.pairing_ready:
                raise PairingError(compatibility.issue)
            saved = setup.configuration().adapter or None
            setup.prepare_replacement(replace_saved_mac, mac, adapter=saved)
        result = setup.complete(
            mac,
            adapter=selected,
            confirmation=confirm,
            display=display,
            compatibility_mode=compatibility_mode,
            explicit_pairing=explicit_pairing,
            transports_changed=transports_changed,
            add=add,
        )
```

- [ ] **Step 5: Run the tests to verify they pass**

```bash
.venv/bin/python -m pytest tests/test_pair_setup.py tests/test_cli_pairing.py tests/test_pairing_helper_pipes.py tests/test_pair_setup_dbus.py -q
```

Expected: all pass, including the existing `--replace-saved-mac` tests.

- [ ] **Step 6: Commit**

```bash
git add src/blueferry/pair_setup.py src/blueferry/setup_client.py src/blueferry/cli.py tests/test_pair_setup.py tests/test_cli_pairing.py
git commit -m "feat(pairing): add a second phone without forgetting the first"
```

---

### Task 5: The devices command

**Files:**
- Create: `src/blueferry/cli_devices.py`
- Modify: `src/blueferry/pair_setup.py:1706-1762` (`forget_device`)
- Modify: `src/blueferry/cli.py` (imports and `app.add_typer`)
- Test: `tests/test_cli_devices.py`

**Interfaces:**
- Consumes: `devices.load_registry`, `devices.find_entry`, `devices.add_device`, `devices.remove_device`, `devices.set_default_device`, `config.delete_phone_storage`, `pair_setup.bond_status`.
- Produces:
  - `pair_setup.restart_user_service() -> None` and `pair_setup.stop_user_service() -> None` — public wrappers over the private helpers.
  - `pair_setup.remove_bond(mac: str, *, adapter: str | None = None, clear_audio: bool = False) -> None` — removes one phone's BlueZ bond and saves the teardown trace, without stopping the service or touching `local.env`. `forget_device()` now calls it.
  - `cli_devices.devices_app` and the commands `blueferry devices list [--json]`, `blueferry devices add <mac> [--adapter hciN]`, `blueferry devices remove <mac>`, `blueferry devices default <mac>`. Errors print to stderr and exit 2.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_cli_devices.py`:

```python
"""`blueferry devices` edits the registry, the bonds and the stored data."""
from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from blueferry import cli, config, devices, pair_setup

_DEFAULT_ID = "11111111-1111-4111-8111-111111111111"
_SECOND_ID = "22222222-2222-4222-8222-222222222222"


@pytest.fixture
def calls(isolated_state, monkeypatch):
    """A saved two-phone registry and a record of every service action."""
    monkeypatch.setattr(config, "EXPLICIT_ENV_KEYS", frozenset())
    monkeypatch.setattr(pair_setup, "LOCAL_ENV_PATH", config.LOCAL_ENV_PATH)
    config.LOCAL_ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.LOCAL_ENV_PATH.write_text(
        "BLUEFERRY_MAC=02:00:00:00:00:01\n"
        f"BLUEFERRY_PROFILE_ID={_DEFAULT_ID}\n"
        "BLUEFERRY_ADAPTER=hci0\n"
        "BLUEFERRY_EXTRA_DEVICES="
        + json.dumps([
            {"mac": "02:00:00:00:00:02", "profile_id": _SECOND_ID, "adapter": "hci0"},
        ])
        + "\n",
        encoding="utf-8",
    )
    recorded: list[str] = []
    monkeypatch.setattr(pair_setup, "restart_user_service", lambda: recorded.append("restart"))
    monkeypatch.setattr(pair_setup, "stop_user_service", lambda: recorded.append("stop"))
    monkeypatch.setattr(
        pair_setup, "remove_bond",
        lambda mac, **_kwargs: recorded.append(f"bond:{mac}"),
    )
    monkeypatch.setattr(pair_setup, "bond_status", lambda *_args, **_kwargs: True)
    return recorded


def test_list_reports_every_phone_default_first(calls):
    result = CliRunner().invoke(cli.app, ["devices", "list", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == [
        {
            "id": _DEFAULT_ID, "mac": "02:00:00:00:00:01", "adapter": "hci0",
            "default": True, "role": "default",
        },
        {
            "id": _SECOND_ID, "mac": "02:00:00:00:00:02", "adapter": "hci0",
            "default": False, "role": "secondary",
        },
    ]


def test_list_explains_an_empty_registry(isolated_state, monkeypatch):
    monkeypatch.setattr(config, "EXPLICIT_ENV_KEYS", frozenset())

    result = CliRunner().invoke(cli.app, ["devices", "list"])

    assert result.exit_code == 0
    assert "No phone is registered" in result.stdout


def test_add_adopts_a_bonded_phone(calls):
    result = CliRunner().invoke(cli.app, ["devices", "add", "02:00:00:00:00:03"])

    assert result.exit_code == 0, result.output
    assert [entry.mac for entry in devices.load_registry()] == [
        "02:00:00:00:00:01", "02:00:00:00:00:02", "02:00:00:00:00:03",
    ]
    assert calls == ["restart"]


def test_add_refuses_an_unbonded_phone(calls, monkeypatch):
    monkeypatch.setattr(pair_setup, "bond_status", lambda *_args, **_kwargs: False)

    result = CliRunner().invoke(cli.app, ["devices", "add", "02:00:00:00:00:03"])

    assert result.exit_code == 2
    assert "not bonded" in result.output
    assert calls == []


def test_remove_erases_the_bond_the_entry_and_the_stored_data(calls):
    config.ensure_phone_dirs(_SECOND_ID)
    (config.phone_state_dir(_SECOND_ID) / "events.sqlite").write_text("x", encoding="utf-8")

    result = CliRunner().invoke(cli.app, ["devices", "remove", "02:00:00:00:00:02"])

    assert result.exit_code == 0, result.output
    assert calls == ["stop", "bond:02:00:00:00:00:02", "restart"]
    assert [entry.mac for entry in devices.load_registry()] == ["02:00:00:00:00:00:01"]
    assert not config.phone_state_dir(_SECOND_ID).exists()


def test_remove_promotes_the_next_phone_when_the_default_goes(calls):
    result = CliRunner().invoke(cli.app, ["devices", "remove", "02:00:00:00:00:01"])

    assert result.exit_code == 0, result.output
    (entry,) = devices.load_registry()
    assert (entry.mac, entry.profile_id, entry.default) == (
        "02:00:00:00:00:02", _SECOND_ID, True,
    )


def test_default_swaps_the_phones_and_restarts(calls):
    result = CliRunner().invoke(cli.app, ["devices", "default", "02:00:00:00:00:02"])

    assert result.exit_code == 0, result.output
    assert [(e.mac, e.profile_id, e.default) for e in devices.load_registry()] == [
        ("02:00:00:00:00:02", _SECOND_ID, True),
        ("02:00:00:00:00:01", _DEFAULT_ID, False),
    ]
    assert calls == ["restart"]


@pytest.mark.parametrize("command", ["remove", "default"])
def test_unknown_phone_is_reported(calls, command):
    result = CliRunner().invoke(cli.app, ["devices", command, "02:00:00:00:00:09"])

    assert result.exit_code == 2
    assert "no such phone" in result.output
    assert calls == []
```

- [ ] **Step 2: Run the tests to verify they fail**

```bash
.venv/bin/python -m pytest tests/test_cli_devices.py -q
```

Expected: `No such command 'devices'`, exit code 2 for every test.

- [ ] **Step 3: Split bond removal out of forget_device**

In `src/blueferry/pair_setup.py`, replace `forget_device` with the two functions below. The body of `remove_bond` is the existing device lookup, `RemoveDevice` call and teardown trace, moved without change; only the service stop, the `clear_local_target()` call and the audio rule move back into `forget_device`.

```python
def remove_bond(
    mac: str, *, adapter: str | None = None, clear_audio: bool = False,
) -> None:
    """Remove one phone's BlueZ bond without touching the saved registry."""
    normalized = mac.strip().upper()
    if not config.is_valid_mac(normalized):
        raise PairingError("invalid Bluetooth device address")
    device = _find_device(normalized, adapter=adapter)
    adapter_name = (
        device.adapter_path.rsplit("/", 1)[-1]
        if device is not None
        else (adapter or config.ADAPTER)
    )
    device_path = (
        device.device_path
        if device is not None
        else f"/org/bluez/{adapter_name}/dev_{normalized.replace(':', '_')}"
    )
    teardown: dict[str, object] = {
        "reason": "forget_device",
        "remove_requested": device is not None,
        "before_remove": _bluez_device_snapshot(device_path),
    }
    started = time.monotonic()
    if device is not None:
        try:
            log.info("sending Adapter1.RemoveDevice for %s", device.device_path)
            dbus.Interface(
                get_system_bus().get_object("org.bluez", device.adapter_path),
                "org.bluez.Adapter1",
            ).RemoveDevice(dbus.ObjectPath(device.device_path), timeout=30.0)
            teardown["remove_result"] = "replied"
        except dbus.exceptions.DBusException as error:
            if error.get_dbus_name() != "org.bluez.Error.DoesNotExist":
                teardown["remove_result"] = "failed"
                teardown["remove_error"] = error.get_dbus_name() or type(error).__name__
                teardown["after_remove_reply"] = _bluez_device_snapshot(device_path)
                teardown["remove_elapsed_s"] = round(time.monotonic() - started, 3)
                _save_pending_teardown(adapter_name, teardown)
                raise PairingError(
                    error.get_dbus_message() or error.get_dbus_name() or str(error)
                ) from error
            teardown["remove_result"] = "already_absent"
    else:
        log.debug("no BlueZ device record remains for %s", normalized)
        teardown["remove_result"] = "not_found"
    teardown["after_remove_reply"] = _bluez_device_snapshot(device_path)
    teardown["remove_elapsed_s"] = round(time.monotonic() - started, 3)
    _save_pending_teardown(adapter_name, teardown)
    log.debug("BlueZ teardown trace: %s", teardown)
    if clear_audio:
        try:
            PhoneAudioAutoConnectPolicy().configure(None)
        except Exception:
            log.warning("could not remove the forgotten phone's audio rule", exc_info=True)


@audio_activity()
def forget_device(mac: str, *, adapter: str | None = None) -> None:
    """Stop BlueFerry, remove the local bond, and clear the selected phone."""
    normalized = mac.strip().upper()
    if not config.is_valid_mac(normalized):
        raise PairingError("invalid Bluetooth device address")
    log.info("stopping the user service before forgetting target %s", normalized)
    _stop_user_service()
    remove_bond(normalized, adapter=adapter, clear_audio=True)
    clear_local_target()
    log.info("cleared configured BlueFerry target %s", normalized)


def restart_user_service() -> None:
    """Restart the user service so it picks up a changed registry."""
    _restart_user_service()


def stop_user_service() -> None:
    """Stop the user service before changing bonds or the registry."""
    _stop_user_service()
```

- [ ] **Step 4: Create the command**

Create `src/blueferry/cli_devices.py`:

```python
"""`blueferry devices`: list, adopt, remove and promote the registered phones."""
from __future__ import annotations

import json

import typer

from blueferry import config, devices
from blueferry.errors import PairingError

devices_app = typer.Typer(
    help="Manage the iPhones this daemon supervises.", no_args_is_help=True,
)


def _row(entry: devices.DeviceEntry) -> dict[str, object]:
    return {
        "id": entry.id,
        "mac": entry.mac,
        "adapter": entry.adapter,
        "default": entry.default,
        "role": "default" if entry.default else "secondary",
    }


def _fail(message: str) -> None:
    typer.echo(message, err=True)
    raise typer.Exit(code=2)


def _restart() -> None:
    from blueferry import pair_setup

    try:
        pair_setup.restart_user_service()
    except PairingError as error:
        _fail(str(error))


@devices_app.command("list")
def list_devices(as_json: bool = typer.Option(False, "--json")) -> None:
    """Show every registered phone, the default first."""
    entries = devices.load_registry()
    if as_json:
        typer.echo(json.dumps([_row(entry) for entry in entries]))
        return
    if not entries:
        typer.echo("No phone is registered. Pair one with: blueferry pair-setup")
        return
    for entry in entries:
        marker = "*" if entry.default else " "
        typer.echo(f"{marker} {entry.mac}  {entry.adapter}  {entry.id or 'legacy'}")


@devices_app.command("add")
def add_device(
    mac: str,
    adapter: str = typer.Option("", "--adapter"),
) -> None:
    """Adopt an iPhone that is already bonded to this computer."""
    from blueferry import pair_setup

    normalized = mac.strip().upper()
    selected = adapter.strip() or config.ADAPTER
    try:
        if pair_setup.bond_status(normalized, selected) is not True:
            raise PairingError(
                "that phone is not bonded; pair it with: "
                f"blueferry pairing-complete {normalized} --add"
            )
        entry = devices.add_device(normalized, adapter=selected)
    except (devices.RegistryError, PairingError) as error:
        _fail(str(error))
        return
    _restart()
    role = "the default phone" if entry.default else "a secondary phone"
    typer.echo(f"Added {entry.mac} as {role}.")


@devices_app.command("remove")
def remove_device(mac: str) -> None:
    """Forget one phone: its bond, its registry entry and its stored data."""
    from blueferry import pair_setup

    entry = devices.find_entry(devices.load_registry(), mac)
    if entry is None:
        _fail("no such phone")
        return
    try:
        pair_setup.stop_user_service()
        pair_setup.remove_bond(entry.mac, adapter=entry.adapter, clear_audio=entry.default)
        devices.remove_device(entry.mac)
        removed = config.delete_phone_storage(entry.profile_id)
    except (devices.RegistryError, PairingError) as error:
        _fail(str(error))
        return
    _restart()
    tail = f" and erased {len(removed)} stored paths" if removed else ""
    typer.echo(f"Removed {entry.mac}{tail}.")


@devices_app.command("default")
def make_default(mac: str) -> None:
    """Make one phone the default; every phone keeps its stored data."""
    try:
        entry = devices.set_default_device(mac)
    except devices.RegistryError as error:
        _fail(str(error))
        return
    _restart()
    typer.echo(f"{entry.mac} is now the default phone.")
```

In `src/blueferry/cli.py`, add `from blueferry.cli_devices import devices_app` to the imports and register it next to the other sub-apps:

```python
app.add_typer(devices_app, name="devices")
```

- [ ] **Step 5: Run the tests to verify they pass**

```bash
.venv/bin/python -m pytest tests/test_cli_devices.py tests/test_pair_setup.py tests/test_cli_pairing.py tests/test_cli.py -q
```

Expected: all pass.

- [ ] **Step 6: Commit**

```bash
git add src/blueferry/cli_devices.py src/blueferry/cli.py src/blueferry/pair_setup.py tests/test_cli_devices.py
git commit -m "feat(cli): add the devices command"
```

---

### Task 6: Per-phone storage plumbing

**Files:**
- Modify: `src/blueferry/contact_repository.py:128-166` (`_open_read_only`, `_open_db`, `ContactRepository.__init__`) and every use of `config.CONTACTS_DB` inside the class (lines 176-234, 411, 463-467)
- Modify: `src/blueferry/contacts.py:349-352` (`clear_contact_cache`), `:518` and `:532` (`pull_phonebook`), `:611-628` (`ContactsResolver.__init__`), `:752-756` (`refresh`)
- Modify: `src/blueferry/contact_sync.py` (`ContactSync.__init__`, `_pulled` at line 238)
- Modify: `src/blueferry/event_dispatcher.py:67-129` (`__init__`, `setup`)
- Modify: `src/blueferry/message_backfill.py:327-360` (`collect_history`, `store_backfill`)
- Modify: `src/blueferry/storage_preparation.py:35-95` (`prepare_storage`, `_prepare_call_history`, `_move_group_routes_out_of_history`)
- Modify: `src/blueferry/backend_operations.py:339-387` (`BackendDependencies`) and the history and cache call sites at lines 408, 414, 454, 705, 868, 1065, 1366, 1384, 1480, 1552, 1580, 1666, 1713-1715
- Test: `tests/test_phone_storage.py`

**Interfaces:**
- Consumes: `config.phone_events_db`, `config.phone_contacts_db`, `config.phone_calls_db`, `config.phone_settings_json`, `config.ensure_phone_dirs`, `config.STATE_DIR`, `config.open_state_file` (Task 3). `history.py` needs no change: every function there already takes a keyword-only `path`.
- Produces:
  - `ContactRepository(storage: StorageSecurity | None = None, *, path: Path | None = None)` — `path=None` keeps `config.CONTACTS_DB`.
  - `clear_contact_cache(*, discard_damaged: bool = False, path: Path | None = None) -> None`
  - `pull_phonebook(sessions, *, max_contacts=65535, storage=None, photos=None, path: Path | None = None)`
  - `ContactsResolver(*, storage=None, strict=False, photos=None, path: Path | None = None)`; `refresh()` keeps the resolver's own path.
  - `ContactSync(*, sessions, storage, contacts, submit, on_refreshed, pull=None, schedule=None, cancel=None, photos=None, path: Path | None = None)`
  - `EventDispatcher(contacts, *, ..., storage=None, history_path: Path | None = None, ...)` — `history_path` is handed to its `SqliteSink`.
  - `collect_history(storage, *, path: Path | None = None)` and `store_backfill(storage, payloads, read_handles, floor, *, path: Path | None = None)`
  - `prepare_storage(storage, *, photos=None, events_path: Path | None = None, contacts_path: Path | None = None, calls_path: Path | None = None, settings_path: Path | None = None) -> PreparedStorage` — muted apps and pinned notifications keep reading `storage.settings_path`, so they stay global.
  - `BackendDependencies` gains `events_path: Path | None = None`, `contacts_path: Path | None = None` and `calls_path: Path | None = None`; `None` means the legacy paths.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_phone_storage.py`:

```python
"""Every store can be pointed at one phone's directory."""
from __future__ import annotations

import inspect

import pytest

from blueferry import config, history
from blueferry.contact_repository import ContactRepository
from blueferry.contacts import ContactsResolver, clear_contact_cache
from blueferry.message_backfill import collect_history, store_backfill
from blueferry.settings_store import SettingsStore
from blueferry.storage_preparation import prepare_storage
from blueferry.storage_security import StorageSecurity

_ID = "22222222-2222-4222-8222-222222222222"


class _Wallet:
    def get_or_create(self, *, allow_prompt: bool, cancellable=None, create=True) -> bytes:
        return b"K" * 32

    def delete(self, *, allow_prompt: bool, cancellable=None) -> bool:
        return True


@pytest.fixture
def phone(isolated_state):
    """One secondary phone's private directory, already created."""
    return config.ensure_phone_dirs(_ID)


def test_history_stays_inside_the_phone_directory(phone):
    path = config.phone_events_db(_ID)

    history.append_event({"kind": "sms_received", "body": "hi"}, path=path)

    assert history.history_count(path=path) == 1
    assert history.history_count() == 0
    assert not config.EVENTS_DB.exists()


def test_contact_cache_is_written_inside_the_phone_directory(phone):
    ContactRepository(path=config.phone_contacts_db(_ID)).clear()

    assert config.phone_contacts_db(_ID).exists()
    assert not config.CONTACTS_DB.exists()


def test_clear_contact_cache_erases_only_the_named_phone(phone):
    clear_contact_cache(path=config.phone_contacts_db(_ID))

    assert config.phone_contacts_db(_ID).exists()
    assert not config.CONTACTS_DB.exists()


def test_resolver_reads_the_named_phone(phone):
    resolver = ContactsResolver(path=config.phone_contacts_db(_ID))

    assert resolver.count() == 0
    assert resolver.refresh() == 0
    assert not config.CONTACTS_DB.exists()


def test_prepare_storage_touches_only_the_named_phone(phone):
    storage = StorageSecurity(
        settings=SettingsStore(config.phone_settings_json(_ID)), key_provider=_Wallet(),
    )
    try:
        prepared = prepare_storage(
            storage,
            events_path=config.phone_events_db(_ID),
            contacts_path=config.phone_contacts_db(_ID),
            calls_path=config.phone_calls_db(_ID),
            settings_path=config.phone_settings_json(_ID),
        )
        assert prepared.contacts.count() == 0
        assert prepared.has_messages is False
    finally:
        storage.close()

    assert config.phone_events_db(_ID).exists()
    assert config.phone_contacts_db(_ID).exists()
    assert not config.EVENTS_DB.exists()
    assert not config.CONTACTS_DB.exists()


def test_backfill_helpers_take_a_path():
    assert "path" in inspect.signature(collect_history).parameters
    assert "path" in inspect.signature(store_backfill).parameters
```

- [ ] **Step 2: Run the tests to verify they fail**

```bash
.venv/bin/python -m pytest tests/test_phone_storage.py -q
```

Expected: `TypeError: ContactRepository.__init__() got an unexpected keyword argument 'path'`, the same for `clear_contact_cache`, `ContactsResolver` and `prepare_storage`, and an `AssertionError` for `test_backfill_helpers_take_a_path`. `test_history_stays_inside_the_phone_directory` already passes; it pins the invariant the rest of this task must not break.

- [ ] **Step 3: Point the contact repository at a path**

In `src/blueferry/contact_repository.py`, add `from pathlib import Path` to the imports if it is missing, then replace the two openers and the constructor:

```python
def _open_read_only(
    *, timeout: float, path: Path | None = None,
) -> sqlite3.Connection:
    """Open the existing cache without creating files or running the schema."""
    target = path or config.CONTACTS_DB
    return sqlite3.connect(
        f"{target.resolve().as_uri()}?mode=ro",
        uri=True,
        timeout=timeout,
    )
```

```python
def _open_db(path: Path | None = None) -> sqlite3.Connection:
    target = path or config.CONTACTS_DB
    # The legacy file lives in the state directory that ensure_dirs() secures;
    # a phone's directory was already secured by ensure_phone_dirs().
    if target.parent == config.STATE_DIR:
        config.ensure_dirs()
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
    with config.open_state_file(target, "a"):
        pass
    connection = sqlite3.connect(target)
    try:
        connection.executescript(_SCHEMA)
        return connection
    except Exception:
        connection.close()
        raise
```

```python
    def __init__(
        self, storage: StorageSecurity | None = None, *, path: Path | None = None,
    ) -> None:
        self.storage = storage
        self.path = path or config.CONTACTS_DB
```

Then, inside the class only, replace every remaining use of the module constant with the instance path:

- `_open_db()` → `_open_db(self.path)` (lines 176, 206, 234, 411)
- `_open_read_only(timeout=5.0)` → `_open_read_only(timeout=5.0, path=self.path)` (line 197)
- `_open_read_only(timeout=_PHOTO_READ_TIMEOUT_SECONDS)` → `_open_read_only(timeout=_PHOTO_READ_TIMEOUT_SECONDS, path=self.path)` (line 467)
- `remove_database(config.CONTACTS_DB)` → `remove_database(self.path)` (line 184)
- `config.CONTACTS_DB.exists()` → `self.path.exists()` (lines 194 and 463)

- [ ] **Step 4: Thread the path through contacts.py and contact_sync.py**

In `src/blueferry/contacts.py`:

```python
def clear_contact_cache(
    *, discard_damaged: bool = False, path: Path | None = None,
) -> None:
    """Erase every retained contact representation."""
    ContactRepository(path=path).clear(discard_damaged=discard_damaged)
```

Add `path: Path | None = None` to `pull_phonebook`'s keyword-only parameters and change both `ContactRepository(storage)` calls (lines 518 and 532) to `ContactRepository(storage, path=path)`.

Add the same keyword to `ContactsResolver.__init__` and keep it for `refresh()`:

```python
    def __init__(
        self,
        *,
        storage: StorageSecurity | None = None,
        strict: bool = False,
        photos: Callable[[], bool] | None = None,
        path: Path | None = None,
    ) -> None:
        self.storage = storage
        self._path = path
```

Change `self._repository = ContactRepository(storage)` to `self._repository = ContactRepository(storage, path=path)`, and `refresh()` to:

```python
    def refresh(self) -> int:
        """Replace the cache only after a successful read; propagate failures."""
        prepared = ContactsResolver(
            storage=self.storage, strict=True, photos=self._photos, path=self._path,
        )
        self.adopt_cache(prepared)
        return self.count()
```

In `src/blueferry/contact_sync.py`, add `path: Path | None = None` to `ContactSync.__init__`'s keyword-only parameters, store it next to `self._storage = storage` as `self._path = path`, and change line 238 in `_pulled` to:

```python
            clear_contact_cache(path=self._path)
```

- [ ] **Step 5: Give the event dispatcher and the backfill helpers a path**

In `src/blueferry/event_dispatcher.py`, add `history_path: Path | None = None` after the `storage=None` parameter, store `self.history_path = history_path` next to `self.storage = storage`, and change `setup()`:

```python
        self.sinks.append(SqliteSink(self.history_path, storage=self.storage))
```

In `src/blueferry/message_backfill.py` (add `from pathlib import Path` if it is missing):

```python
def collect_history(
    storage: StorageSecurity, *, path: Path | None = None,
) -> tuple[list[dict], datetime | None]:
    """Stored received messages and the erase floor, on the OBEX worker."""
    if not history_enabled(storage):
        raise RuntimeError("message history is not available")
    return (
        read_events(kinds={"sms_received"}, storage=storage, path=path),
        backfill_floor(path=path),
    )


def store_backfill(
    storage: StorageSecurity, payloads: list[dict], read_handles: list[str],
    floor: datetime | None, *, path: Path | None = None,
) -> bool:
    """Persist missed messages in one transaction, on the OBEX worker.

    `floor` is the erase floor the listing was planned under. If history
    was cleared or a conversation deleted since, nothing is added, so the
    erased messages do not come back (`HistoryErasedError`).
    """
    if not history_enabled(storage):
        raise RuntimeError("message history is not available")
    changed = False
    if payloads:
        append_events(payloads, storage=storage, floor=floor, path=path)
        changed = True
        # The count and size ceilings; every payload is inside retention.
        prune_events(storage=storage, path=path)
    if read_handles and mark_event_handles_read(read_handles, storage=storage, path=path):
        changed = True
    return changed
```

- [ ] **Step 6: Give prepare_storage the four paths**

In `src/blueferry/storage_preparation.py` (add `from pathlib import Path` if it is missing), replace `prepare_storage`, `_prepare_call_history` and `_move_group_routes_out_of_history`:

```python
def prepare_storage(
    storage: StorageSecurity, *, photos: Callable[[], bool] | None = None,
    events_path: Path | None = None, contacts_path: Path | None = None,
    calls_path: Path | None = None, settings_path: Path | None = None,
) -> PreparedStorage:
    """Use only the request's private key snapshot, never the live daemon state.

    `photos` is the daemon's contact-photo setting for the prepared cache.
    The four paths name one phone's stores; each defaults to the shared
    legacy path. Muted apps and pinned notifications stay global, so they
    keep reading `storage.settings_path`.
    """
    settings = settings_path or storage.settings_path
    StarredThreadsStore(settings, storage=storage).migrate()
    MutedAppsStore(storage.settings_path, storage=storage).migrate()
    ConfirmedGroupsStore(settings, storage=storage).migrate()
    PinnedNotificationsStore(storage.settings_path, storage=storage).migrate()
    routes = GroupRoutesStore(settings, storage=storage)
    routes.migrate()
    calls: list[CallRecord] = []
    if storage.status.policy == NO_STORAGE:
        clear_events(path=events_path)
        clear_contact_cache(path=contacts_path)
        clear_call_history(path=calls_path)
    elif storage.status.can_read:
        scrub_unprotected_events(storage=storage, path=events_path)
        # Before pruning: retention must not discard a roster still in use.
        _move_group_routes_out_of_history(storage, routes, events_path)
        prune_events(storage=storage, path=events_path)
        minimize_ancs_history(storage=storage, path=events_path)
        calls = _prepare_call_history(storage, calls_path)
    contacts = ContactsResolver(
        storage=storage, strict=True, photos=photos, path=contacts_path,
    )
    has_messages = bool(read_events(
        kinds={"sms_received"}, limit=1, storage=storage, path=events_path,
    ))
    if storage.status.state == "error":
        raise CorruptStorageError(storage.status.detail)
    return PreparedStorage(contacts, has_messages, calls)


def _prepare_call_history(
    storage: StorageSecurity, path: Path | None = None,
) -> list[CallRecord]:
    """Apply retention to the call mirror, or erase it once the feature is off."""
    if not call_history_enabled():
        # Turning the opt-in off must not leave who-called-whom on disk.
        clear_call_history(path=path)
        return []
    repository = CallHistoryRepository(storage, path=path)
    repository.prune()
    return repository.load()


def _move_group_routes_out_of_history(
    storage: StorageSecurity, routes: GroupRoutesStore, path: Path | None = None,
) -> None:
    """Adopt rosters that older releases saved as history events."""
    if not storage.status.can_write:
        return
    legacy = [
        (event_id, event) for event_id, event in read_event_rows(storage=storage, path=path)
        if event.get("kind") == "group_route"
    ]
    if not legacy:
        return
    routes.add_missing(event for _event_id, event in legacy)
    delete_event_rows((event_id for event_id, _event in legacy), storage=storage, path=path)
```

- [ ] **Step 7: Route BackendOperations through the dependencies' paths**

In `src/blueferry/backend_operations.py`, add `from pathlib import Path` to the imports and three fields to `BackendDependencies` directly after `storage`:

```python
    storage: StorageSecurity | None = None
    # One phone's stores; None means the shared legacy paths.
    events_path: Path | None = None
    contacts_path: Path | None = None
    calls_path: Path | None = None
```

Then add the path to every history and contact-cache call. Each replacement is the old call with one keyword added:

| Line | New call |
| --- | --- |
| 408 | `read_events(limit=..., max_body_chars=MAX_THREAD_BODY_CHARS, storage=self.dependencies.storage, path=self.dependencies.events_path)` |
| 414 | `revision=lambda: history_revision(storage=self.dependencies.storage, path=self.dependencies.events_path)` |
| 454 | `read_events(limit=..., max_body_chars=MAX_THREAD_BODY_CHARS, storage=reader, path=self.dependencies.events_path)` |
| 705 | `read_events(kinds=selected or set(_PUBLIC_EVENT_KINDS), limit=bounded, max_body_chars=MAX_THREAD_BODY_CHARS, storage=self.dependencies.storage, path=self.dependencies.events_path)` |
| 868 | `mark_event_handles_read(handles, storage=storage, path=self.dependencies.events_path)` |
| 1065 | `history_revision(storage=storage, path=self.dependencies.events_path)` |
| 1366 | `clear_events(path=self.dependencies.events_path)` |
| 1384 | `clear_call_history(discard_damaged=discard_damaged, path=self.dependencies.calls_path)` |
| 1480 | `history_revision(storage=self.dependencies.storage, path=self.dependencies.events_path)` |
| 1552 | `read_event_rows(limit=MAX_CONVERSATION_EVENTS, storage=storage, path=self.dependencies.events_path)` |
| 1580 | `read_event_rows(storage=storage, path=self.dependencies.events_path)` |
| 1666 | `delete_event_rows(event_ids, storage=storage, raise_floor=True, path=self.dependencies.events_path)` |
| 1713 | `clear_events(path=self.dependencies.events_path, discard_damaged=discard_damaged)` |
| 1714 | `clear_contact_cache(discard_damaged=discard_damaged, path=self.dependencies.contacts_path)` |

Line 1715 (`self._clear_call_history(discard_damaged=discard_damaged)`) needs no change: that method now passes `calls_path` itself.

- [ ] **Step 8: Run the new tests to verify they pass**

```bash
.venv/bin/python -m pytest tests/test_phone_storage.py -q
```

Expected: 7 passed.

- [ ] **Step 9: Run the suites that cover the changed modules**

```bash
.venv/bin/python -m pytest tests/test_phone_storage.py tests/test_contact_repository.py tests/test_contacts.py tests/test_contact_sync.py tests/test_contact_sync_storage.py tests/test_history.py tests/test_storage_preparation.py tests/test_message_backfill.py tests/test_event_dispatcher.py tests/test_backend_operations.py -q
```

Expected: no failure beyond the pinned baseline floor. If a file in that list does not exist, drop it from the command; the storage suites are `tests/test_phone_storage.py`, `tests/test_contact_sync_storage.py` and `tests/test_storage_preparation.py`.

- [ ] **Step 10: Commit**

```bash
git add src/blueferry/contact_repository.py src/blueferry/contacts.py src/blueferry/contact_sync.py src/blueferry/event_dispatcher.py src/blueferry/message_backfill.py src/blueferry/storage_preparation.py src/blueferry/backend_operations.py tests/test_phone_storage.py
git commit -m "feat(storage): let every store target one phone"
```

---

### Task 7: Move a legacy install's stores into its phone directory

**Files:**
- Modify: `src/blueferry/config.py` (next to the per-phone path helpers from Task 3)
- Test: `tests/test_phone_storage.py`

**Interfaces:**
- Consumes: `config.EVENTS_DB`, `config.CONTACTS_DB`, `config.CALLS_DB`, `config.ensure_phone_dirs`, `config.phone_events_db`, `config.phone_contacts_db`, `config.phone_calls_db`, `config.is_valid_profile_id`.
- Produces: `config.migrate_legacy_storage(profile_id: str) -> tuple[Path, ...]` — the paths that were moved, empty for an empty profile id. A legacy file whose target already exists is left in place, so a second run never overwrites newer data. `config.SETTINGS_JSON` is not moved: the default phone keeps the shared settings document, which also holds the global muted apps and pinned notifications. Task 11 calls this once for the default phone before it opens any store.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_phone_storage.py`:

```python
def test_migration_moves_the_three_stores_and_their_sidecars(isolated_state):
    config.ensure_dirs()
    for path in (config.EVENTS_DB, config.CONTACTS_DB, config.CALLS_DB):
        path.write_text("legacy", encoding="utf-8")
    wal = config.EVENTS_DB.with_name(config.EVENTS_DB.name + "-wal")
    wal.write_text("wal", encoding="utf-8")

    moved = config.migrate_legacy_storage(_ID)

    events = config.phone_events_db(_ID)
    assert set(moved) == {
        events,
        config.phone_contacts_db(_ID),
        config.phone_calls_db(_ID),
        events.with_name(events.name + "-wal"),
    }
    assert events.read_text(encoding="utf-8") == "legacy"
    assert events.with_name(events.name + "-wal").read_text(encoding="utf-8") == "wal"
    for path in (config.EVENTS_DB, config.CONTACTS_DB, config.CALLS_DB, wal):
        assert not path.exists()


def test_migration_leaves_a_legacy_file_when_the_target_exists(isolated_state):
    config.ensure_dirs()
    config.EVENTS_DB.write_text("legacy", encoding="utf-8")
    target = config.phone_events_db(_ID)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("newer", encoding="utf-8")

    assert config.migrate_legacy_storage(_ID) == ()
    assert config.EVENTS_DB.read_text(encoding="utf-8") == "legacy"
    assert target.read_text(encoding="utf-8") == "newer"


def test_migration_is_a_no_op_without_a_profile_id(isolated_state):
    config.ensure_dirs()
    config.EVENTS_DB.write_text("legacy", encoding="utf-8")

    assert config.migrate_legacy_storage("") == ()
    assert config.EVENTS_DB.exists()


def test_migration_refuses_an_invalid_profile_id():
    with pytest.raises(ValueError):
        config.migrate_legacy_storage("not-a-uuid")
```

- [ ] **Step 2: Run the tests to verify they fail**

```bash
.venv/bin/python -m pytest tests/test_phone_storage.py -q
```

Expected: the four new tests fail with `AttributeError: module 'blueferry.config' has no attribute 'migrate_legacy_storage'`.

- [ ] **Step 3: Implement the migration**

In `src/blueferry/config.py`, add this directly after `delete_phone_storage`:

```python
_SQLITE_SIDECAR_SUFFIXES = ("-journal", "-wal", "-shm")


def migrate_legacy_storage(profile_id: str) -> tuple[Path, ...]:
    """Move the legacy single-phone stores into one phone's directory.

    Only for a phone that was paired before per-phone directories existed.
    A legacy file whose target already exists is left in place, so a second
    run never overwrites newer data. The shared settings document is not
    moved. Returns the paths that were moved.
    """
    if not profile_id:
        return ()
    if not is_valid_profile_id(profile_id):
        raise ValueError(f"invalid phone profile id: {profile_id!r}")
    directory = ensure_phone_dirs(profile_id)
    moved: list[Path] = []
    for legacy in (EVENTS_DB, CONTACTS_DB, CALLS_DB):
        target = directory / legacy.name
        if legacy.is_symlink() or target.exists():
            continue
        if not legacy.exists():
            continue
        legacy.replace(target)
        moved.append(target)
        for suffix in _SQLITE_SIDECAR_SUFFIXES:
            sidecar = legacy.with_name(legacy.name + suffix)
            moved_sidecar = target.with_name(target.name + suffix)
            if sidecar.exists() and not moved_sidecar.exists():
                sidecar.replace(moved_sidecar)
                moved.append(moved_sidecar)
    return tuple(moved)
```

- [ ] **Step 4: Run the tests to verify they pass**

```bash
.venv/bin/python -m pytest tests/test_phone_storage.py tests/test_state_permissions.py -q
```

Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/blueferry/config.py tests/test_phone_storage.py
git commit -m "feat(storage): migrate a legacy install to a phone directory"
```

---

### Task 8: One OBEX owner per phone and profile

**Files:**
- Modify: `src/blueferry/bus.py:69-115` (`close_obex_worker_bus`, `close_obex_profile_bus`, `new_obex_profile_bus`, `bind_obex_profile_session`)
- Modify: `src/blueferry/obex/sessions.py:54-81` (`_create_session`), `:93-107` (`SessionManager.__init__`), `:200`, `:231`, `:252`
- Modify: `tests/test_bus.py:112-116` and `:141-154`
- Modify: `tests/test_session_reconnect.py` (the `create` fakes, the two `close_obex_profile_bus` fakes and the two direct `_create_session` calls)
- Test: `tests/test_bus.py`, `tests/test_session_reconnect.py`

**Interfaces:**
- Consumes: `config.IPHONE_MAC`.
- Produces:
  - `bus.new_obex_profile_bus(mac: str, target: str)`, `bus.bind_obex_profile_session(mac: str, target: str, path: str) -> None`, `bus.close_obex_profile_bus(mac: str, target: str) -> None` — the owner key is now `(mac.upper(), target)`, so two phones never share a session owner. `bus.get_obex_bus(path)` is unchanged: it still matches by session path.
  - `sessions._create_session(target: str, mac: str, *, retry_on_forbidden: bool = True) -> ObexSession`
  - `SessionManager(device_mac: str = "", on_lost: Callable[[str], None] | None = None)` with a public `device_mac: str` attribute; an empty argument falls back to `config.IPHONE_MAC`, so every existing caller keeps working.

- [ ] **Step 1: Write the failing tests**

In `tests/test_bus.py`, change the four calls in `test_obex_worker_connections_are_never_attached_to_glib` and the five calls in `test_profile_owner_replacement_keeps_sibling_and_routes_child_objects` to pass a MAC first, for example `bus.new_obex_profile_bus('02:00:00:00:00:01', 'MAP')` and `bus.bind_obex_profile_session('02:00:00:00:00:01', 'MAP', '/session1')`. Then append:

```python
def test_two_phones_own_separate_profile_connections(monkeypatch):
    connections = []

    def connect(*, private, mainloop):
        connection = SimpleNamespace(closed=False)
        connection.set_exit_on_disconnect = lambda value: None
        connection.close = lambda: setattr(connection, 'closed', True)
        connections.append(connection)
        return connection

    monkeypatch.setattr(bus.dbus, 'SessionBus', connect)
    first = bus.new_obex_profile_bus('02:00:00:00:00:01', 'MAP')
    second = bus.new_obex_profile_bus('02:00:00:00:00:02', 'MAP')
    bus.bind_obex_profile_session('02:00:00:00:00:01', 'MAP', '/session1')
    bus.bind_obex_profile_session('02:00:00:00:00:02', 'MAP', '/session2')

    assert bus.get_obex_bus('/session1') is first
    assert bus.get_obex_bus('/session2') is second

    bus.close_obex_profile_bus('02:00:00:00:00:01', 'MAP')

    assert first.closed
    assert not second.closed
    assert bus.get_obex_bus('/session2') is second
    bus.close_obex_worker_bus()
    assert all(connection.closed for connection in connections)
```

In `tests/test_session_reconnect.py`, update the fakes to the new signatures:

- every `def create(target):` becomes `def create(target, mac):`
- `monkeypatch.setattr(sessions_mod, "close_obex_profile_bus", released.append)` becomes `monkeypatch.setattr(sessions_mod, "close_obex_profile_bus", lambda mac, target: released.append(target))`
- both `lambda _target: (_ for _ in ()).throw(...)` fakes become `lambda _mac, _target: (_ for _ in ()).throw(...)`
- both `sessions_mod._create_session('MAP')` calls become `sessions_mod._create_session('MAP', '02:00:00:00:00:01')`

Then append:

```python
def test_sessions_are_opened_against_the_managers_phone(owned_sessions):
    owners, active, calls, _ = owned_sessions
    manager = SessionManager('02:00:00:00:00:02')
    manager.start_monitoring = lambda: None

    manager.open_all()

    assert manager.device_mac == '02:00:00:00:00:02'
    assert {entry[2] for entry in active.values()} == {'02:00:00:00:00:02'}
```

- [ ] **Step 2: Run the tests to verify they fail**

```bash
.venv/bin/python -m pytest tests/test_bus.py tests/test_session_reconnect.py -q
```

Expected: `TypeError: new_obex_profile_bus() takes 1 positional argument but 2 were given` and `TypeError: _create_session() takes 1 positional argument but 2 were given`.

- [ ] **Step 3: Key the profile owners by phone and profile**

In `src/blueferry/bus.py`, replace the four functions:

```python
def _profile_key(mac: str, target: str) -> tuple[str, str]:
    """One owner per phone and profile, so two phones never share a session."""
    return (str(mac).strip().upper(), str(target))


def close_obex_worker_bus() -> None:
    """Close the current worker thread's private connection, if any."""
    for key in tuple(getattr(_thread_state, "obex_profiles", {})):
        close_obex_profile_bus(*key)
    bus = getattr(_thread_state, "obex_bus", None)
    if bus is None:
        return
    try:
        bus.close()
    finally:
        del _thread_state.obex_bus


def close_obex_profile_bus(mac: str, target: str) -> None:
    """Release only sessions owned by our connection for this phone's profile.

    BlueZ tears down sessions when their unique D-Bus owner disappears. This
    avoids its unsafe RemoveSession path and never touches another client's
    sessions, another phone's profile or our healthy sibling profile.
    """
    profiles = getattr(_thread_state, "obex_profiles", {})
    entry = profiles.pop(_profile_key(mac, target), None)
    if entry is not None:
        entry[0].close()


def new_obex_profile_bus(mac: str, target: str):
    """Start one profile attempt with a fresh, independently owned session."""
    close_obex_profile_bus(mac, target)
    profiles = getattr(_thread_state, "obex_profiles", None)
    if profiles is None:
        profiles = _thread_state.obex_profiles = {}
    connection = dbus.SessionBus(private=True, mainloop=_worker_mainloop())
    # The worker closes these during recovery. Worker connections must never
    # be dispatched by the main thread, or teardown can race libdbus dispatch.
    # Signal watches use the main thread's session bus instead.
    connection.set_exit_on_disconnect(False)
    profiles[_profile_key(mac, target)] = (connection, None)
    return connection


def bind_obex_profile_session(mac: str, target: str, path: str) -> None:
    """Route subsequent session/message/transfer calls through their owner."""
    profiles = _thread_state.obex_profiles
    key = _profile_key(mac, target)
    connection, _previous = profiles[key]
    profiles[key] = (connection, path)
```

`get_obex_bus` needs no change: it iterates the values and matches on the session path.

- [ ] **Step 4: Bind a SessionManager to one phone**

In `src/blueferry/obex/sessions.py`, replace `_create_session` and the constructor:

```python
def _create_session(
    target: str, mac: str, *, retry_on_forbidden: bool = True,
) -> ObexSession:
    log.info("creating OBEX session (Target=%s) for %s", target, mac)
    log.debug("OBEX destination: %s", mac)
    # A per-phone, per-profile owner lets us discard stale or timed-out
    # attempts without RemoveSession (which crashes some BlueZ 5.87 paths) or
    # dropping PBAP just because MAP needs another attempt. Session1.Target is
    # a UUID, not the MAP/PBAP alias accepted by CreateSession; do not infer
    # ownership from a global ObjectManager inventory.
    bus = new_obex_profile_bus(mac, target)
    try:
        client = dbus.Interface(
            bus.get_object("org.bluez.obex", "/org/bluez/obex"),
            "org.bluez.obex.Client1",
        )
        path = str(client.CreateSession(mac, {"Target": target}, timeout=30.0))
        bind_obex_profile_session(mac, target, path)
        return ObexSession(target=target, path=path)
    except dbus.exceptions.DBusException as e:
        close_obex_profile_bus(mac, target)
        msg = e.get_dbus_message() or ""
        if retry_on_forbidden and ("Forbidden" in msg or "0x43" in msg):
            log.warning("OBEX %s got Forbidden — retrying once with a fresh owner", target)
            return _create_session(target, mac, retry_on_forbidden=False)
        raise SessionError(f"CreateSession({target}) failed: {e.get_dbus_name()}: {msg}")
    except Exception:
        close_obex_profile_bus(mac, target)
        raise
```

```python
    def __init__(
        self, device_mac: str = "", on_lost: Callable[[str], None] | None = None,
    ) -> None:
        self.device_mac = (device_mac or config.IPHONE_MAC).strip().upper()
        self.map: ObexSession | None = None
        self.pbap: ObexSession | None = None
        self._on_lost = on_lost
        self._signal_matches: list = []
        self._closing = False
        self._monitoring = False
        # open_all() runs on the OBEX worker, but removals are dispatched on
        # the main loop and can arrive before the worker publishes the new
        # path. Remember them for the duration of the open so that a session
        # removed before publication is reported as a failed open.
        self._publish_lock = threading.Lock()
        self._removed_while_opening: set[str] | None = None
        self._obexd_exited_while_opening = False
```

Then update the three call sites:

- line 200 in `open_all`: `session = _create_session(target, self.device_mac)`
- line 231 in `open_pbap_only`: `self.pbap = _create_session("PBAP", self.device_mac)`
- line 252 in `close_all`: `close_obex_profile_bus(self.device_mac, target)`

- [ ] **Step 5: Run the tests to verify they pass**

```bash
.venv/bin/python -m pytest tests/test_bus.py tests/test_session_reconnect.py tests/test_obex_worker.py tests/test_obex_dispatch_dbus.py tests/test_bluetooth_setup_dbus.py -q
```

Expected: all pass.

- [ ] **Step 6: Commit**

```bash
git add src/blueferry/bus.py src/blueferry/obex/sessions.py tests/test_bus.py tests/test_session_reconnect.py
git commit -m "feat(obex): own one session per phone and profile"
```

---

### Task 9: One DeviceLink per phone

**Files:**
- Create: `src/blueferry/device_link.py`
- Modify: `src/blueferry/pair_setup.py:460-480` (add a public `device_name` next to `_find_device`)
- Test: `tests/test_device_link.py`

**Interfaces:**
- Consumes: `devices.DeviceEntry` (Task 2), `config.phone_events_db` / `phone_contacts_db` / `phone_calls_db` / `phone_settings_json` (Task 3), the `path=` parameters from Task 6, `SessionManager(device_mac)` (Task 8), `config.is_configured_mac` (Task 1).
- Produces:
  - `DeviceLink(host, entry)` where `host` is the `Daemon`. Public attributes: `mac`, `adapter`, `profile_id`, `is_default`, `configured`, `full_features`, `device_path`, `events_path`, `contacts_path`, `calls_path`, `settings_path`, `name`, `sessions`, `read_receipts`, `contacts`, `connectivity`, `starred_threads`, `confirmed_groups`, `group_routes`, `events`, `listener`, `mns_watch`, `backfill`, `contact_sync`, `bearers`, `profiles`, `operations`.
  - `full_features` is true only for the default phone whose MAC equals `config.IPHONE_MAC`; every other link gets messages and contacts only.
  - Methods: `attach_operations(dependencies) -> None`, `refresh_name() -> None`, `start() -> None`, `stop() -> None`, `close_sessions() -> None`, `status() -> dict`, `prepare_stores() -> None`, `erase_stores(*, discard_damaged: bool = False) -> None`, and the per-phone callbacks `_post_available_sessions_setup`, `_post_sessions_setup`, `_profiles_lost`, `_map_message`, `_message_read`, `_defer_message_reads`, `_defer_message_read_path`, `_backfill_changed`, `_mns_present`, `_mns_missing`, `_contacts_refreshed`, `_apply_storage_preparation`, `_on_storage_changed`.
  - `pair_setup.device_name(mac: str, *, adapter: str | None = None) -> str` — the phone's BlueZ alias, or an empty string.
  - Every host callback is late-bound through a lambda, so the daemon may build its links before the default-only components exist.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_device_link.py`:

```python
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
```

- [ ] **Step 2: Run the tests to verify they fail**

```bash
.venv/bin/python -m pytest tests/test_device_link.py -q
```

Expected: `ModuleNotFoundError: No module named 'blueferry.device_link'`.

- [ ] **Step 3: Add the public name lookup**

In `src/blueferry/pair_setup.py`, add this directly after `_find_device`:

```python
def device_name(mac: str, *, adapter: str | None = None) -> str:
    """The phone's BlueZ alias, or an empty string when BlueZ has no record."""
    device = _find_device(mac, adapter=adapter)
    return device.name if device is not None else ""
```

- [ ] **Step 4: Create the link**

Create `src/blueferry/device_link.py`:

```python
"""One phone's runtime inside the daemon.

A link owns everything that belongs to one phone: its OBEX sessions, its
bearer and profile supervisors, its event sinks, its contact cache and its
BackendOperations. The daemon owns what every phone shares and what only the
default phone has. Every host callback is late-bound through a lambda, so the
daemon may build its links before the default-only components exist.
"""
from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import TYPE_CHECKING

from gi.repository import GLib

from blueferry import config
from blueferry.bearer_supervisor import BearerSupervisor
from blueferry.confirmed_groups import ConfirmedGroupsStore
from blueferry.connectivity import Connectivity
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
            defer_mark_read=self._defer_message_read_path,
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
            on_changed=self._backfill_changed,
            schedule=lambda delay, callback: GLib.timeout_add_seconds(delay, callback),
            cancel=lambda source: GLib.source_remove(source),
        )
        self.contact_sync = ContactSync(
            sessions=self.sessions,
            storage=host.storage,
            contacts=self.contacts,
            submit=lambda *args, **kwargs: host.obex_worker.submit(*args, **kwargs),
            on_refreshed=self._contacts_refreshed,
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
            on_ready=self._post_sessions_setup,
            on_lost=self._profiles_lost,
            on_status=lambda: host._emit_status(),
            on_partial_ready=self._post_available_sessions_setup,
            on_attempt_pending=(
                self.bearers.hold_le if self.full_features and config.ANCS_ENABLED else None
            ),
            on_first_attempt_complete=(
                self.bearers.enable_le
                if self.full_features and config.ANCS_ENABLED else None
            ),
            attempt_ready=lambda: classic_reachable(self.bearers, self.sessions),
        )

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
        self.read_receipts.close()
        self.bearers.stop()
        self.profiles.stop()
        self.contact_sync.stop()
        self.backfill.stop()
        if self.mns_watch is not None:
            self.mns_watch.stop()
            self.mns_watch = None
        if self.listener is not None:
            self.listener.stop()
            self.listener = None
        self.events.stop()
        self.sessions.stop_monitoring()

    def close_sessions(self) -> None:
        """Drop local OBEX state on the worker; BlueZ cleans up on owner loss."""
        self.sessions.close_all(remove_remote=False)

    def status(self) -> dict[str, object]:
        from blueferry import pair_setup

        try:
            bonded = pair_setup.bond_status(self.mac, self.adapter, cached=True)
        except Exception:
            bonded = None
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
            "events": history_count(storage=self.host.storage, path=self.events_path),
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
                on_sms=self._map_message,
                on_read=self._message_read,
                resolve_contact=lambda raw: self.contacts.resolve(raw),
                submit_obex=self.host.obex_worker.submit,
            )
            self.listener.start()
            self.mns_watch = MnsWatch(
                self.mac, on_missing=self._mns_missing, on_present=self._mns_present,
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
```

- [ ] **Step 5: Run the tests to verify they pass**

```bash
.venv/bin/python -m pytest tests/test_device_link.py tests/test_pair_setup.py -q
```

Expected: all pass.

- [ ] **Step 6: Commit**

```bash
git add src/blueferry/device_link.py src/blueferry/pair_setup.py tests/test_device_link.py
git commit -m "feat(daemon): add one device link per phone"
```

---

### Task 10: Route Messages1 calls to the phone that owns them

**Files:**
- Create: `src/blueferry/device_operations.py`
- Test: `tests/test_device_operations.py`

**Interfaces:**
- Consumes: `devices.split_key` / `devices.qualified_key` (Task 2), `DeviceLink` (Task 9), `BackendOperations`.
- Produces:
  - `DeviceManagement` — a frozen dataclass of four callables: `list_devices() -> list[dict]`, `set_default(identifier) -> dict`, `remove(identifier) -> dict`, `reconnect(identifier) -> str`.
  - `DeviceOperations(links, *, management)` — the object `MessagesService` holds as `operations`.
    - Routed by key prefix: `send_to_thread`, `mark_thread_read`, `set_thread_starred`, `delete_threads`, `delete_threads_async`, `set_group_participants`, `set_group_participants_async`, `contact_card`, `contact_card_photos`, `contact_photo`.
    - Every phone: `sync_contacts` (one reply, the summed count), `clear_history`, `reset_storage_async` and `change_storage_async` (other phones' stores are erased before the shared key changes, then prepared again), `prepare_conversations`, `invalidate_conversations`, `hold_roster_warnings`.
    - Device-scoped and merged: `list_devices()`, `set_default_device(id)`, `remove_device(id)`, `reconnect_device(id)`, `list_threads_for_device(device, limit)`, `list_events_for_device(device, kinds, limit)`, `search_for_device(device, query, limit)`, `find_contacts_for_device(device, query)`, `list_contacts_for_device(device, offset, limit)`, `list_contact_cards_for_device(device, offset, limit, query)`.
    - Everything else answers for the default phone through `__getattr__` and a `dependencies` property, so an older client's `ListThreads`, `Send`, `GetStatus` and the rest keep their meaning. An unknown prefix raises `NotFoundError`.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_device_operations.py`:

```python
"""The router between Messages1 and each phone's BackendOperations."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from blueferry import devices
from blueferry.device_operations import DeviceOperations
from blueferry.errors import NotFoundError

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
                "total": 1, "results": [{"key": "address:+15551111111"}], "available": True,
            },
            "messages": {"total": 0, "results": [], "available": True},
            "contacts": {"total": 1, "results": [{"id": "abc123"}], "available": True},
            "calls": {"total": 0, "results": [], "available": False},
        },
        sync_contacts=lambda success, failure: success(3),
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
                "total": 2, "results": [{"key": "address:+15552222222"}], "available": True,
            },
            "messages": {"total": 0, "results": [], "available": True},
            "contacts": {"total": 1, "results": [{"id": "def456"}], "available": True},
            "calls": {"total": 0, "results": [], "available": False},
        },
        sync_contacts=lambda success, failure: success(4),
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


def test_an_unqualified_key_goes_to_the_default_phone(router):
    router.router.mark_thread_read("address:+15551111111")

    assert router.default.calls == [("mark_thread_read", ("address:+15551111111",), {})]
    assert router.second.calls == []


def test_a_qualified_key_goes_to_its_phone_and_is_stripped(router):
    key = devices.qualified_key(_SECOND_ID, "address:+15552222222")

    router.router.mark_thread_read(key)

    assert router.second.calls == [("mark_thread_read", ("address:+15552222222",), {})]
    assert router.default.calls == []


def test_an_unknown_prefix_is_not_found(router):
    key = devices.qualified_key("33333333-3333-4333-8333-333333333333", "address:+1")

    with pytest.raises(NotFoundError):
        router.router.mark_thread_read(key)


def test_an_older_clients_call_answers_for_the_default_phone(router):
    router.router.list_threads(50)

    assert router.default.calls == [("list_threads", (50,), {})]
    assert router.second.calls == []


def test_threads_from_every_phone_are_merged_newest_first(router):
    threads = router.router.list_threads_for_device("", 10)

    assert [thread["device"] for thread in threads] == [_SECOND_ID, _DEFAULT_ID]
    assert threads[0]["key"] == devices.qualified_key(_SECOND_ID, "address:+15552222222")
    assert threads[0]["device_name"] == "Phone 02"
    assert threads[1]["key"] == "address:+15551111111"


def test_events_for_one_device_carry_that_device(router):
    events = router.router.list_events_for_device(_SECOND_ID, ["sms_received"], 10)

    assert [event["device"] for event in events] == [_SECOND_ID]
    assert router.default.calls == []


def test_search_merges_every_section_and_sums_the_totals(router):
    result = router.router.search_for_device("", "ali", 20)

    assert result["conversations"]["total"] == 3
    assert len(result["conversations"]["results"]) == 2
    assert result["contacts"]["total"] == 2
    assert result["calls"]["available"] is False


def test_contacts_are_one_page_per_phone_default_first(router):
    records = router.router.list_contacts_for_device("", 0, 50)

    assert [record["name"] for record in records] == ["Alice", "Bob"]
    assert records[1]["address"] == devices.qualified_key(_SECOND_ID, "+15552222222")


def test_contact_cards_of_another_phone_carry_qualified_ids(router):
    page = router.router.list_contact_cards_for_device(_SECOND_ID, 0, 50, "")

    assert page["total"] == 1
    assert page["contacts"][0]["id"] == devices.qualified_key(_SECOND_ID, "def456")


def test_sync_contacts_replies_once_with_the_sum(router):
    replies = []

    router.router.sync_contacts(replies.append, lambda error: pytest.fail(str(error)))

    assert replies == [7]


def test_clear_history_erases_every_phone(router):
    router.router.clear_history(True)

    assert ("clear_history", (True,), {}) in router.default.calls
    assert ("clear_history", (True,), {}) in router.second.calls


def test_a_storage_reset_erases_the_other_phones_before_the_key_changes(router):
    order = []
    router.second.answers["erase_stores"] = lambda **kwargs: order.append("erase")
    router.default.answers["reset_storage_async"] = lambda *args, **kwargs: order.append(
        "reset"
    )

    router.router.reset_storage_async(
        lambda job: None, lambda payload: None, lambda error: None, confirmed=True,
    )

    assert order == ["erase", "reset"]


def test_device_management_is_delegated(router):
    assert router.router.list_devices() == [{"id": _DEFAULT_ID}, {"id": _SECOND_ID}]
    assert router.router.set_default_device(_SECOND_ID) == {"id": _SECOND_ID}
    assert router.router.remove_device(_SECOND_ID) == {"id": _SECOND_ID}
    assert router.router.reconnect_device(_SECOND_ID) == f"reconnect:{_SECOND_ID}"


def test_an_unknown_device_is_not_found(router):
    with pytest.raises(NotFoundError):
        router.router.list_threads_for_device("44444444-4444-4444-8444-444444444444", 10)
```

- [ ] **Step 2: Run the tests to verify they fail**

```bash
.venv/bin/python -m pytest tests/test_device_operations.py -q
```

Expected: `ModuleNotFoundError: No module named 'blueferry.device_operations'`.

- [ ] **Step 3: Create the router**

Create `src/blueferry/device_operations.py`:

```python
"""Route Messages1 calls to the phone that owns the key, id or address.

The router sits between dbus_service.MessagesService and each phone's
BackendOperations. A key, contact id or address that carries a
`dev:<profile_id>/` prefix belongs to that phone; everything else belongs to
the default phone, so an older client keeps its meaning. A device-scoped call
with an empty device merges every phone.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from blueferry import devices
from blueferry.errors import ConfirmationRequiredError, NotFoundError
from blueferry.limits import (
    MAX_CONTACT_RESULTS,
    MAX_EVENT_QUERY_LIMIT,
    MAX_THREAD_QUERY_LIMIT,
)
from blueferry.threads import timestamp_order

log = logging.getLogger(__name__)

_SEARCH_SECTIONS = ("conversations", "messages", "contacts", "calls")


@dataclass(frozen=True, slots=True)
class DeviceManagement:
    """Registry and link actions the router needs from the daemon."""

    list_devices: Callable[[], list[dict]]
    set_default: Callable[[str], dict]
    remove: Callable[[str], dict]
    reconnect: Callable[[str], str]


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

    def _link_for(self, key: str) -> tuple[Any, str]:
        """(link, unqualified key) for a thread key, contact id or address."""
        profile_id, plain = devices.split_key(str(key))
        if not profile_id:
            return self._default, plain
        link = self._by_id.get(profile_id)
        if link is None or link.operations is None:
            raise NotFoundError("unknown phone")
        return link, plain

    def _operations_for(self, key: str):
        link, plain = self._link_for(key)
        return link.operations, plain

    def _group(self, keys: Iterable[str]) -> list[tuple[Any, list[str]]]:
        """Group keys by the phone that owns them, in first-seen order."""
        grouped: dict[int, tuple[Any, list[str]]] = {}
        for key in keys:
            link, plain = self._link_for(str(key))
            grouped.setdefault(id(link), (link, []))[1].append(plain)
        return list(grouped.values())

    def _selected(self, device: str) -> list[Any]:
        """The links a device-scoped call reads: all of them, or one."""
        selected = str(device or "").strip()
        if not selected:
            return [link for link in self._links if link.operations is not None]
        link = self._by_id.get(selected)
        if link is None:
            normalized = selected.upper()
            link = next((item for item in self._links if item.mac == normalized), None)
        if link is None or link.operations is None:
            raise NotFoundError("unknown phone")
        return [link]

    def _present(self, link: Any, item: object) -> object:
        """Add the phone's identity and qualify its keys for another phone."""
        if not isinstance(item, Mapping):
            return item
        presented = dict(item)
        presented["device"] = link.profile_id
        presented["device_name"] = link.name
        if link.is_default:
            return presented
        for field in ("key", "id", "address"):
            value = presented.get(field)
            if isinstance(value, str) and value:
                presented[field] = devices.qualified_key(link.profile_id, value)
        aliases = presented.get("aliases")
        if isinstance(aliases, list):
            presented["aliases"] = [
                devices.qualified_key(link.profile_id, str(alias))
                if isinstance(alias, str) and alias else alias
                for alias in aliases
            ]
        return presented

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

    def delete_threads(self, thread_keys, confirmed: bool) -> int:
        return sum(
            link.operations.delete_threads(keys, confirmed)
            for link, keys in self._group(thread_keys)
        )

    def delete_threads_async(
        self, submit, thread_keys, confirmed: bool, success, failure,
    ) -> None:
        pending = self._group(thread_keys)
        totals: list[int] = []

        def run_next() -> None:
            if not pending:
                success(sum(totals))
                return
            link, keys = pending.pop(0)

            def deleted(count: int) -> None:
                totals.append(int(count))
                run_next()

            link.operations.delete_threads_async(submit, keys, confirmed, deleted, failure)

        run_next()

    def set_group_participants(self, thread_key: str, recipients) -> dict:
        operations, plain = self._operations_for(thread_key)
        return operations.set_group_participants(plain, recipients)

    def set_group_participants_async(
        self, submit, thread_key: str, recipients, success, failure,
    ) -> None:
        operations, plain = self._operations_for(thread_key)
        operations.set_group_participants_async(submit, plain, recipients, success, failure)

    def contact_card(self, contact_id: str):
        operations, plain = self._operations_for(contact_id)
        return operations.contact_card(plain)

    def contact_card_photos(self, contact_ids) -> dict[str, bytes]:
        photos: dict[str, bytes] = {}
        for link, ids in self._group(contact_ids):
            for card_id, photo in link.operations.contact_card_photos(ids).items():
                photos[
                    str(card_id) if link.is_default
                    else devices.qualified_key(link.profile_id, str(card_id))
                ] = photo
        return photos

    def contact_photo(self, address: str) -> bytes:
        operations, plain = self._operations_for(address)
        return operations.contact_photo(plain)

    # ---- every phone -----------------------------------------------------

    def sync_contacts(self, success, failure) -> None:
        pending = [link for link in self._links if link.operations is not None]
        if not pending:
            success(0)
            return
        counts: list[int] = []
        state = {"failed": False}

        def done(count: int) -> None:
            counts.append(int(count))
            if len(counts) == len(pending) and not state["failed"]:
                success(sum(counts))

        def failed(error: Exception) -> None:
            if not state["failed"]:
                state["failed"] = True
                failure(error)

        for link in pending:
            link.operations.sync_contacts(done, failed)

    def clear_history(self, confirmed: bool) -> None:
        for link in self._links:
            if link.operations is not None:
                link.operations.clear_history(confirmed)

    def reset_storage_async(self, submit, success, failure, *, confirmed: bool) -> None:
        if not confirmed:
            raise ConfirmationRequiredError(
                "local storage reset requires explicit confirmation"
            )
        # Erase before the shared key goes, as the default phone does.
        for link in self._links:
            if link is not self._default:
                link.erase_stores(discard_damaged=True)

        def succeeded(payload):
            self._prepare_others()
            success(payload)

        self._default.operations.reset_storage_async(
            submit, succeeded, failure, confirmed=confirmed,
        )

    def change_storage_async(self, submit, success, failure, *, policy=None) -> None:
        for link in self._links:
            if link is not self._default:
                link.erase_stores()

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

    def _prepare_others(self) -> None:
        for link in self._links:
            if link is not self._default:
                link.prepare_stores()

    def prepare_conversations(self, submit, ready, failure, retry=None) -> None:
        pending = [link for link in self._links if link.operations is not None]
        if not pending:
            ready()
            return
        state = {"remaining": len(pending), "failed": False}

        def done() -> None:
            state["remaining"] -= 1
            if state["remaining"] == 0 and not state["failed"]:
                ready()

        def failed(error: Exception) -> None:
            if not state["failed"]:
                state["failed"] = True
                failure(error)

        for link in pending:
            link.operations.prepare_conversations(submit, done, failed, retry)

    def invalidate_conversations(self) -> None:
        for link in self._links:
            if link.operations is not None:
                link.operations.invalidate_conversations()

    def hold_roster_warnings(self, submit) -> None:
        for link in self._links:
            if link.operations is not None:
                link.operations.hold_roster_warnings(submit)

    # ---- device management ----------------------------------------------

    def list_devices(self) -> list[dict]:
        return self._management.list_devices()

    def set_default_device(self, identifier: str) -> dict:
        return self._management.set_default(identifier)

    def remove_device(self, identifier: str) -> dict:
        return self._management.remove(identifier)

    def reconnect_device(self, identifier: str) -> str:
        return self._management.reconnect(identifier)

    # ---- device-scoped and merged reads ---------------------------------

    def list_threads_for_device(self, device: str, limit: int) -> list[dict]:
        bounded = max(1, min(int(limit), MAX_THREAD_QUERY_LIMIT))
        threads = [
            self._present(link, thread)
            for link in self._selected(device)
            for thread in link.operations.list_threads(bounded)
        ]
        threads.sort(
            key=lambda item: timestamp_order(str(item.get("last_ts") or "")), reverse=True,
        )
        return threads[:bounded]

    def list_events_for_device(self, device: str, kinds, limit: int) -> list[dict]:
        bounded = max(1, min(int(limit), MAX_EVENT_QUERY_LIMIT))
        events = [
            self._present(link, event)
            for link in self._selected(device)
            for event in link.operations.list_events(kinds, bounded)
        ]
        events.sort(key=self._event_order, reverse=True)
        return events[:bounded]

    def search_for_device(self, device: str, query: str, limit: int) -> dict:
        bounded = max(1, int(limit))
        merged: dict[str, dict[str, Any]] = {
            name: {"total": 0, "results": [], "available": False}
            for name in _SEARCH_SECTIONS
        }
        for link in self._selected(device):
            result = link.operations.search(query, bounded)
            for name in _SEARCH_SECTIONS:
                group = result.get(name) if isinstance(result, Mapping) else None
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
            merged[name]["results"] = merged[name]["results"][:bounded]
        return {"query": query, "limit": bounded, **merged}

    def find_contacts_for_device(self, device: str, query: str) -> list[dict]:
        found = [
            self._present(link, record)
            for link in self._selected(device)
            for record in link.operations.find_contacts(query)
        ]
        return found[:MAX_CONTACT_RESULTS]

    def list_contacts_for_device(self, device: str, offset: int, limit: int) -> list[dict]:
        # One page per phone, the default phone first.
        return [
            self._present(link, record)
            for link in self._selected(device)
            for record in link.operations.list_contacts(offset, limit)
        ]

    def list_contact_cards_for_device(
        self, device: str, offset: int, limit: int, query: str,
    ) -> dict:
        cards: list[object] = []
        total = 0
        for link in self._selected(device):
            page = link.operations.list_contact_cards(offset, limit, query)
            total += int(page.get("total") or 0)
            cards.extend(self._present(link, card) for card in page.get("contacts") or [])
        return {
            "contacts": cards,
            "total": total,
            "offset": max(0, int(offset)),
            "query": " ".join(str(query).split()),
        }
```

- [ ] **Step 4: Run the tests to verify they pass**

```bash
.venv/bin/python -m pytest tests/test_device_operations.py -q
```

Expected: 15 passed.

- [ ] **Step 5: Commit**

```bash
git add src/blueferry/device_operations.py tests/test_device_operations.py
git commit -m "feat(dbus): route operations to the owning phone"
```

---

### Task 11: Wire the daemon to the registry and the links

**Files:**
- Modify: `src/blueferry/daemon.py` — imports; `__init__` 188-578; `start()` 984-1070; `_initialize` 1427; `_initialize_bluetooth` 1447-1560; the per-phone methods 1744-1900 and 1974; `_apply_storage_preparation` 1402; `_on_storage_changed` 1412; `_status` 2061-2124; `_check_target_config` 2189-2229; `stop()` 2284-2378; `_cleanup_bluetooth_worker`
- Test: `tests/test_daemon_lifecycle.py`

**Interfaces:**
- Consumes: `devices.load_registry` / `find_entry` / `set_default_device` / `remove_device` (Tasks 2-3), `config.migrate_legacy_storage` (Task 7), `DeviceLink` (Task 9), `DeviceOperations` / `DeviceManagement` (Task 10), `pair_setup.remove_bond` (Task 5), `config.delete_phone_storage` (Task 3).
- Produces:
  - `Daemon._links: list[DeviceLink]`, `_default: DeviceLink`, `_secondary_links: list[DeviceLink]`, `_entries: tuple[DeviceEntry, ...]`, `_started_links: set[str]`.
  - The daemon keeps its attribute names for the default phone (they are the default link's objects) and its private per-phone method names as one-line delegations, so every existing test and caller keeps working. `listener`, `mns_watch` and `_mns_reconnect_spent` become properties with setters that write through to the default link.
  - New methods: `_dependencies_for(link) -> BackendDependencies`, `_start_link(link) -> None`, `_initialize_links_only() -> None`, `_link_for(identifier) -> DeviceLink`, `_list_devices() -> list[dict]`, `_set_default_device(identifier) -> dict`, `_remove_device(identifier) -> dict`, `_reconnect_device(identifier) -> str`, `_reconnect_link(link) -> str`, `_restart_for_registry_change() -> None`, `_quit_for_restart() -> bool`, `_check_default_target_config() -> bool`.
  - `GetStatus` gains `devices` (one object per phone, as `DeviceLink.status()` returns) and `default_device` (the default phone's profile id).
  - `_check_target_config()` restarts the daemon with exit 75 when the saved set of phones, the default phone or any adapter changed, and stops a secondary link whose bond is gone while the daemon keeps running.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_daemon_lifecycle.py` (add `from blueferry import devices, pair_setup` to the imports if they are missing):

```python
_DEFAULT_ID = "11111111-1111-4111-8111-111111111111"
_SECOND_ID = "22222222-2222-4222-8222-222222222222"
_DEFAULT_MAC = "02:00:00:00:00:01"
_SECOND_MAC = "02:00:00:00:00:02"


def _entries():
    return (
        devices.DeviceEntry(_DEFAULT_MAC, _DEFAULT_ID, "hci0", True),
        devices.DeviceEntry(_SECOND_MAC, _SECOND_ID, "hci0", False),
    )


def test_the_daemon_builds_one_link_per_registry_entry(make_daemon, monkeypatch):
    monkeypatch.setattr(daemon_mod.devices, "load_registry", _entries)

    instance = make_daemon()

    assert [link.mac for link in instance._links] == [_DEFAULT_MAC, _SECOND_MAC]
    assert instance.sessions is instance._default.sessions
    assert instance.events is instance._default.events
    assert instance.bearers is instance._default.bearers
    assert instance._secondary_links[0].sessions.device_mac == _SECOND_MAC


def test_an_unconfigured_install_builds_an_inert_default_link(make_daemon, monkeypatch):
    monkeypatch.setattr(daemon_mod.devices, "load_registry", lambda: ())

    instance = make_daemon()

    assert len(instance._links) == 1
    assert instance._default.configured is False
    assert instance._default.full_features is False


def test_a_secondary_link_gets_messages_and_contacts_only(make_daemon, monkeypatch):
    monkeypatch.setattr(daemon_mod.devices, "load_registry", _entries)

    instance = make_daemon()
    secondary = instance._secondary_links[0]

    dependencies = instance._dependencies_for(secondary)

    assert dependencies.events_path == secondary.events_path
    assert dependencies.contacts_path == secondary.contacts_path
    assert dependencies.contacts is secondary.contacts
    assert dependencies.calls is None
    assert dependencies.media is None
    assert dependencies.tether is None
    assert dependencies.notification_log is None


def test_status_reports_every_phone(make_daemon, monkeypatch):
    monkeypatch.setattr(daemon_mod.devices, "load_registry", _entries)
    monkeypatch.setattr(pair_setup, "bond_status", lambda *args, **kwargs: True)
    monkeypatch.setattr(pair_setup, "device_name", lambda *args, **kwargs: "Test iPhone")

    instance = make_daemon()
    status = instance._status()

    assert status["default_device"] == _DEFAULT_ID
    assert [device["id"] for device in status["devices"]] == [_DEFAULT_ID, _SECOND_ID]


def test_a_changed_registry_restarts_the_daemon(make_daemon, monkeypatch):
    monkeypatch.setattr(daemon_mod.devices, "load_registry", _entries)
    instance = make_daemon()
    stopped = []
    monkeypatch.setattr(daemon_mod.main_loop, "quit", lambda: stopped.append(True))
    monkeypatch.setattr(daemon_mod, "bond_status", lambda *args, **kwargs: True)
    monkeypatch.setattr(daemon_mod.config, "current_target", lambda: (_DEFAULT_MAC, "hci0"))
    monkeypatch.setattr(daemon_mod.config, "IPHONE_MAC", _DEFAULT_MAC)
    monkeypatch.setattr(daemon_mod.config, "ADAPTER", "hci0")

    instance._entries = _entries()[:1]

    assert instance._check_target_config() is False
    assert instance._restart_after_upgrade is True
    assert stopped == [True]


def test_a_secondary_that_lost_its_bond_stops_only_its_link(make_daemon, monkeypatch):
    monkeypatch.setattr(daemon_mod.devices, "load_registry", _entries)
    instance = make_daemon()
    stopped = []
    secondary = instance._secondary_links[0]
    instance._started_links.add(_SECOND_MAC)
    monkeypatch.setattr(secondary, "stop", lambda: stopped.append(_SECOND_MAC))
    monkeypatch.setattr(
        daemon_mod, "bond_status", lambda mac, adapter, **kwargs: mac != _SECOND_MAC,
    )
    monkeypatch.setattr(daemon_mod.config, "current_target", lambda: (_DEFAULT_MAC, "hci0"))
    monkeypatch.setattr(daemon_mod.config, "IPHONE_MAC", _DEFAULT_MAC)
    monkeypatch.setattr(daemon_mod.config, "ADAPTER", "hci0")

    assert instance._check_target_config() is True
    assert stopped == [_SECOND_MAC]


def test_removing_a_phone_stops_its_link_and_requests_a_restart(make_daemon, monkeypatch):
    monkeypatch.setattr(daemon_mod.devices, "load_registry", _entries)
    instance = make_daemon()
    calls = []
    secondary = instance._secondary_links[0]
    monkeypatch.setattr(secondary, "stop", lambda: calls.append("stop"))
    monkeypatch.setattr(
        daemon_mod, "remove_bond", lambda mac, **kwargs: calls.append(f"bond:{mac}"),
    )
    monkeypatch.setattr(daemon_mod.devices, "remove_device", lambda mac: _entries()[1])
    monkeypatch.setattr(daemon_mod.config, "delete_phone_storage", lambda profile_id: ())
    monkeypatch.setattr(daemon_mod.GLib, "idle_add", lambda callback: calls.append("restart"))

    result = instance._remove_device(_SECOND_MAC)

    assert calls == ["stop", f"bond:{_SECOND_MAC}", "restart"]
    assert result["mac"] == _SECOND_MAC
```

- [ ] **Step 2: Run the tests to verify they fail**

```bash
.venv/bin/python -m pytest tests/test_daemon_lifecycle.py -q
```

Expected: the seven new tests fail with `AttributeError: module 'blueferry.daemon' has no attribute 'devices'` or `AttributeError: 'Daemon' object has no attribute '_links'`.

- [ ] **Step 3: Build the links and keep the daemon's attribute names**

In `src/blueferry/daemon.py`, change the imports:

```python
from blueferry import __version__, bluez_setup, config, devices
```

```python
from blueferry.device_link import DeviceLink
from blueferry.device_operations import DeviceManagement, DeviceOperations
```

```python
from blueferry.errors import BlueFerryError, NotFoundError, NotReadyError
```

```python
from blueferry.pair_setup import bond_status, remove_bond
```

Then, in `__init__`, delete the per-phone constructions — `self.sessions` and `self.read_receipts` (189-196), `self.contacts` (205-207), `self.connectivity` (224), `self.starred_threads` (228), `self.confirmed_groups` and `self.group_routes` (235-236), `self.events` (239-262), `self.listener` and `self.mns_watch` (264-265), `self.backfill` (268-283), `self._mns_reconnect_spent` (285), `self.bearers` (338-356), `self.contact_sync` (504-512) and `self.profiles` (545-560) — and insert this directly after `self.storage.require_preparation()`:

```python
        # The registry names every phone. An install with no phone still gets
        # one inert default link, so the daemon's attribute names keep working
        # and a client can pair the first phone.
        self._entries = devices.load_registry()
        self._started_links: set[str] = set()
        if self._entries:
            # Move a legacy install's stores before any link opens one.
            config.migrate_legacy_storage(self._entries[0].profile_id)
            links = [DeviceLink(self, entry) for entry in self._entries]
        else:
            links = [DeviceLink(self, devices.DeviceEntry(
                config.IPHONE_MAC, "", config.ADAPTER, True,
            ))]
        self._links = links
        self._default = links[0]
        self._secondary_links = links[1:]
        # The daemon keeps its attribute names for the default phone.
        self.sessions = self._default.sessions
        self.read_receipts = self._default.read_receipts
        self.contacts = self._default.contacts
        self.connectivity = self._default.connectivity
        self.starred_threads = self._default.starred_threads
        self.confirmed_groups = self._default.confirmed_groups
        self.group_routes = self._default.group_routes
        self.events = self._default.events
        self.backfill = self._default.backfill
        self.contact_sync = self._default.contact_sync
        self.bearers = self._default.bearers
        self.profiles = self._default.profiles
```

Add the three write-through properties as methods of `Daemon` (they replace the deleted `__init__` assignments):

```python
    @property
    def listener(self) -> MapEventListener | None:
        return self._default.listener

    @listener.setter
    def listener(self, value: MapEventListener | None) -> None:
        self._default.listener = value

    @property
    def mns_watch(self) -> MnsWatch | None:
        return self._default.mns_watch

    @mns_watch.setter
    def mns_watch(self, value: MnsWatch | None) -> None:
        self._default.mns_watch = value

    @property
    def _mns_reconnect_spent(self) -> bool:
        return self._default._mns_reconnect_spent

    @_mns_reconnect_spent.setter
    def _mns_reconnect_spent(self, value: bool) -> None:
        self._default._mns_reconnect_spent = value
```

- [ ] **Step 4: Turn the per-phone methods into delegations**

Replace the bodies of these methods with the one-line delegations below; the docstrings may stay.

```python
    def _post_available_sessions_setup(self) -> None:
        self._default._post_available_sessions_setup()

    def _post_sessions_setup(self) -> None:
        self._default._post_sessions_setup()

    def _profiles_lost(self, reason: str) -> None:
        self._default._profiles_lost(reason)

    def _map_message(self, event) -> None:
        self._default._map_message(event)

    def _message_read(self, handle: str) -> None:
        self._default._message_read(handle)

    def _defer_message_reads(self, session_path: str, handles: Sequence[str]) -> None:
        self._default._defer_message_reads(session_path, handles)

    def _defer_message_read_path(self, path: str) -> None:
        self._default._defer_message_read_path(path)

    def _backfill_changed(self) -> None:
        self._default._backfill_changed()

    def _mns_present(self) -> None:
        self._default._mns_present()

    def _mns_missing(self, reason: str) -> None:
        self._default._mns_missing(reason)

    def _contacts_refreshed(self) -> None:
        self._default._contacts_refreshed()

    def _apply_storage_preparation(self, prepared: PreparedStorage) -> None:
        self._default._apply_storage_preparation(prepared)

    def _on_storage_changed(self) -> None:
        self._default._on_storage_changed()
```

- [ ] **Step 5: Give every phone its operations and publish the router**

In `start()`, replace the `MessagesService(...)` construction with:

```python
        for link in self._links:
            link.attach_operations(self._dependencies_for(link))
        self._dbus_service = MessagesService(
            self._bus_name,
            self.sessions,
            operations=DeviceOperations(
                self._links,
                management=DeviceManagement(
                    list_devices=self._list_devices,
                    set_default=self._set_default_device,
                    remove=self._remove_device,
                    reconnect=self._reconnect_device,
                ),
            ),
        )
```

Add the dependency builder as a method of `Daemon`:

```python
    def _dependencies_for(self, link: DeviceLink) -> BackendDependencies:
        """One phone's BackendDependencies over the shared daemon services."""
        common = dict(
            on_sent=link.events.sent,
            on_group_sent=link.events.group_sent,
            submit_obex=self.obex_worker.submit,
            defer_mark_read=link._defer_message_reads,
            sync_contacts=link.contact_sync.sync,
            contacts=link.contacts,
            status_provider=self._status,
            notification_policy=self.notification_policy,
            on_notification_policy_changed=self._notification_policy_changed,
            starred_threads=link.starred_threads,
            notification_apps=self.notification_apps,
            confirmed_groups=link.confirmed_groups,
            group_routes=link.group_routes,
            storage=self.storage,
            events_path=link.events_path,
            contacts_path=link.contacts_path,
            calls_path=link.calls_path,
            prepare_storage=lambda storage: prepare_storage(
                storage,
                photos=self._contact_photos_enabled,
                events_path=link.events_path,
                contacts_path=link.contacts_path,
                calls_path=link.calls_path,
                settings_path=link.settings_path,
            ),
            on_storage_prepared=link._apply_storage_preparation,
            on_storage_changed=link._on_storage_changed,
            reconnect_phone=lambda: self._reconnect_link(link),
            open_notification_click=link.events.open_notification_click,
            features=FeatureSettings(),
            contact_photos=self._contact_photos_enabled,
            set_contact_photos=self._set_contact_photos,
            set_otp_autocopy=self._set_otp_autocopy,
        )
        if not link.full_features:
            # Messages and contacts only: no calls, media, audio, tether,
            # proximity, notification history or battery warning.
            return BackendDependencies(**common)
        return BackendDependencies(
            **common,
            set_proximity_lock=self._set_proximity_lock,
            call_history=lambda: self.call_history,
            set_call_history=self._set_call_history,
            media=lambda: self.media,
            set_media_control=self._set_media_control,
            calls=self.calls,
            set_calls_enabled=self._set_calls_enabled,
            call_audio=self.call_audio,
            set_phone_battery_warning=self._set_battery_warning,
            set_auto_profile_reset=self._set_auto_profile_reset,
            set_media_mpris=self._set_media_mpris,
            tether=self.tether,
            set_tethering=self._set_tethering,
            phone_audio=self.audio_preference,
            notification_log=self.notification_log,
            notification_content=config.SHOW_NOTIFICATION_CONTENT,
        )
```

- [ ] **Step 6: Start and stop every link**

Add these methods to `Daemon`:

```python
    def _start_link(self, link: DeviceLink) -> None:
        """Start one phone's link; a failure never blocks the other phones."""
        if not link.configured:
            return
        if bond_status(
            link.mac, link.adapter, timeout=BOND_CHECK_TIMEOUT_SEC,
        ) is not True:
            log.warning("%s is not bonded; its link stays stopped", link.mac)
            return
        try:
            link.start()
        except Exception:
            log.exception("could not start the link for %s", link.mac)
            return
        self._started_links.add(link.mac)

    def _initialize_links_only(self) -> None:
        """Messages and contacts only: no ANCS, calls, media, audio or tether."""
        for link in self._links:
            self._start_link(link)
        self._bluetooth_initialized = True
```

In `_initialize`, return early while no phone is configured:

```python
    def _initialize(self) -> bool:
        self._startup_id = None
        self._initialization_retry_id = None
        if not self._default.configured:
            # No phone is configured: keep the control surface up and stay
            # idle. Pairing changes the registry, which restarts the daemon.
            log.info("no iPhone is configured; staying idle for pairing")
            self._initializing = False
            self._emit_status()
            return False
        try:
            self._initialize_bluetooth()
```

At the top of `_initialize_bluetooth`, add:

```python
        if not self._default.full_features:
            # A promoted default that local.env has not caught up with, or an
            # install whose saved phone differs from the module constants.
            self._initialize_links_only()
            return
```

and directly after `self._bluetooth_initialized = True` in the same method, add:

```python
        for link in self._secondary_links:
            self._start_link(link)
```

In `stop()`, add this directly before `self.obex_worker.shutdown(`:

```python
        for link in self._secondary_links:
            link.stop()
        self._started_links.clear()
```

In `_cleanup_bluetooth_worker`, add after `self.sessions.close_all(remove_remote=False)`:

```python
        for link in self._secondary_links:
            link.close_sessions()
```

- [ ] **Step 7: Re-read the registry and check every bond**

Rename the existing `_check_target_config` to `_check_default_target_config` (its body is unchanged) and add:

```python
    def _check_target_config(self) -> bool:
        entries = devices.load_registry()
        if self._registry_changed(entries):
            log.info("the phone registry changed; restarting daemon")
            self._restart_after_upgrade = True
            main_loop.quit()
            return False
        for link in self._secondary_links:
            if link.mac not in self._started_links:
                continue
            if bond_status(link.mac, link.adapter, cached=True) is False:
                log.warning("%s lost its bond; stopping its link", link.mac)
                link.stop()
                self._started_links.discard(link.mac)
        return self._check_default_target_config()

    def _registry_changed(self, entries: tuple[devices.DeviceEntry, ...]) -> bool:
        """Whether the saved phones, the default phone or an adapter changed."""
        def shape(items):
            return [
                (entry.mac, entry.profile_id, entry.adapter, entry.default)
                for entry in items
            ]

        return shape(entries) != shape(self._entries)
```

- [ ] **Step 8: Report every phone in the status**

In `_status()`, add these two keys next to `phone_profile_id`:

```python
            "devices": [link.status() for link in self._links],
            "default_device": self._default.profile_id,
```

- [ ] **Step 9: Add the device management actions**

Add these methods to `Daemon`:

```python
    def _link_for(self, identifier: str) -> DeviceLink:
        entry = devices.find_entry(self._entries, identifier)
        link = next(
            (item for item in self._links if entry is not None and item.mac == entry.mac),
            None,
        )
        if link is None:
            raise NotFoundError("unknown phone")
        return link

    def _list_devices(self) -> list[dict]:
        return [link.status() for link in self._links]

    def _set_default_device(self, identifier: str) -> dict:
        entry = devices.set_default_device(identifier)
        self._restart_for_registry_change()
        return {"id": entry.id, "mac": entry.mac, "default": entry.default}

    def _remove_device(self, identifier: str) -> dict:
        entry = devices.find_entry(self._entries, identifier)
        if entry is None:
            raise NotFoundError("unknown phone")
        link = self._link_for(identifier)
        link.stop()
        self._started_links.discard(link.mac)
        remove_bond(entry.mac, adapter=entry.adapter, clear_audio=entry.default)
        devices.remove_device(entry.mac)
        removed = config.delete_phone_storage(entry.profile_id)
        self._restart_for_registry_change()
        return {"id": entry.id, "mac": entry.mac, "removed_paths": len(removed)}

    def _reconnect_device(self, identifier: str) -> str:
        return self._reconnect_link(self._link_for(identifier))

    def _reconnect_link(self, link: DeviceLink) -> str:
        if link.full_features:
            return self._reconnect_phone()
        result = link.bearers.reconnect_now()
        log.info("manual reconnect for %s: %s", link.mac, result)
        if result == "unavailable":
            raise NotReadyError("no iPhone is being supervised")
        return result

    def _restart_for_registry_change(self) -> None:
        """Answer the caller first, then ask for a restart that reads local.env."""
        self._restart_after_upgrade = True
        GLib.idle_add(self._quit_for_restart)

    def _quit_for_restart(self) -> bool:
        main_loop.quit()
        return False
```

- [ ] **Step 10: Run the tests to verify they pass**

```bash
.venv/bin/python -m pytest tests/test_daemon_lifecycle.py tests/test_device_link.py tests/test_device_operations.py tests/test_phone_storage.py -q
```

Expected: all pass.

- [ ] **Step 11: Run the suites that exercise the daemon**

```bash
.venv/bin/python -m pytest tests/test_daemon_lifecycle.py tests/test_session_reconnect.py tests/test_contact_sync.py tests/test_contact_sync_storage.py tests/test_message_backfill.py tests/test_backend_operations.py tests/test_dbus_contract.py tests/test_cli_pairing.py tests/test_devices.py -q
```

Expected: no failure beyond the pinned baseline floor. Fix any test that constructs a per-phone component on the daemon by pointing it at `instance._default`.

- [ ] **Step 12: Commit**

```bash
git add src/blueferry/daemon.py tests/test_daemon_lifecycle.py
git commit -m "feat(daemon): supervise every registered phone"
```

---

### Task 12: Publish the device methods on Messages1

**Files:**
- Modify: `src/blueferry/device_operations.py` (`search_for_device` refactor, new `search_for_device_async` and `_merge_search`)
- Modify: `src/blueferry/dbus_service.py` (ten new methods on `MessagesService`)
- Modify: `data/io.weirdware.BlueFerry.xml` (the same ten methods on `io.weirdware.BlueFerry.Messages1`)
- Test: `tests/test_device_operations.py`, `tests/test_dbus_contract.py` (existing)

**Interfaces:**
- Consumes: `DeviceOperations` (Task 10), `MessagesService` helpers `_sync`, `_async`, `_authorized`, `_json_response`, `_conversation_call`.
- Produces the ten new `Messages1` methods, all additive, so `MESSAGES_API_VERSION` stays 2:
  - `ListDevices() -> s`
  - `SetDefaultDevice(s device) -> s`
  - `RemoveDevice(s device) -> s`
  - `ReconnectDevice(s device) -> s`
  - `ListThreadsForDevice(s device, u limit) -> s`
  - `ListEventsForDevice(s device, as kinds, u limit) -> s`
  - `SearchForDevice(s device, s query, u limit) -> s`
  - `FindContactsForDevice(s device, s query) -> s`
  - `ListContactsForDevice(s device, u offset, u limit) -> s`
  - `ListContactCardsForDevice(s device, u offset, u limit, s query) -> s`
  - `DeviceOperations.search_for_device_async(submit, device, query, limit, reply, failure) -> None` — the same merge as `search_for_device`, run on the search worker.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_device_operations.py`:

```python
def test_search_for_device_async_merges_every_phone(router):
    router.default.answers["search_async"] = (
        lambda query, limit, submit, reply, failure: reply(router.default.answers["search"])
    )
    router.second.answers["search_async"] = (
        lambda query, limit, submit, reply, failure: reply(router.second.answers["search"])
    )
    replies = []

    router.router.search_for_device_async(
        lambda job: None, "", "ali", 20, replies.append,
        lambda error: pytest.fail(str(error)),
    )

    assert len(replies) == 1
    assert replies[0]["conversations"]["total"] == 3
    assert len(replies[0]["conversations"]["results"]) == 2
```

- [ ] **Step 2: Run the test to verify it fails**

```bash
.venv/bin/python -m pytest tests/test_device_operations.py -q
```

Expected: `AttributeError: 'DeviceOperations' object has no attribute 'search_for_device_async'`.

- [ ] **Step 3: Add the asynchronous search merge**

In `src/blueferry/device_operations.py`, replace `search_for_device` with the three methods below:

```python
    def search_for_device(self, device: str, query: str, limit: int) -> dict:
        bounded = max(1, int(limit))
        pairs = [
            (link, link.operations.search(query, bounded))
            for link in self._selected(device)
        ]
        return self._merge_search(pairs, query, bounded)

    def search_for_device_async(
        self, submit, device: str, query: str, limit: int, reply, failure,
    ) -> None:
        """The same merge off the main loop: one phone's search at a time."""
        links = self._selected(device)
        bounded = max(1, int(limit))
        if not links:
            reply(self._merge_search((), query, bounded))
            return
        pairs: list[tuple[Any, Mapping[str, Any]]] = []
        state = {"remaining": len(links), "failed": False}

        def failed(error: Exception) -> None:
            if not state["failed"]:
                state["failed"] = True
                failure(error)

        def collector(link):
            def done(result: Mapping[str, Any]) -> None:
                pairs.append((link, result))
                state["remaining"] -= 1
                if state["remaining"] == 0 and not state["failed"]:
                    reply(self._merge_search(pairs, query, bounded))

            return done

        for link in links:
            link.operations.search_async(
                query, bounded, submit, collector(link), failed,
            )

    def _merge_search(
        self, pairs: Sequence[tuple[Any, Mapping[str, Any]]], query: str, bounded: int,
    ) -> dict:
        merged: dict[str, dict[str, Any]] = {
            name: {"total": 0, "results": [], "available": False}
            for name in _SEARCH_SECTIONS
        }
        for link, result in pairs:
            for name in _SEARCH_SECTIONS:
                group = result.get(name) if isinstance(result, Mapping) else None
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
            merged[name]["results"] = merged[name]["results"][:bounded]
        return {"query": query, "limit": bounded, **merged}
```

- [ ] **Step 4: Add the ten methods to the service**

In `src/blueferry/dbus_service.py`, add these methods to `MessagesService`, next to the other `Messages1` methods:

```python
    @dbus.service.method(
        IFACE, in_signature="", out_signature="s", sender_keyword="sender"
    )
    def ListDevices(self, sender=None) -> str:
        return self._sync(lambda: self._authorized(
            sender, "status",
            lambda: self._json_response(self.operations.list_devices()),
        ))

    @dbus.service.method(
        IFACE, in_signature="s", out_signature="s", sender_keyword="sender"
    )
    def SetDefaultDevice(self, device: str, sender=None) -> str:
        return self._sync(lambda: self._authorized(
            sender, "destructive",
            lambda: self._json_response(
                self.operations.set_default_device(str(device)),
            ),
        ))

    @dbus.service.method(
        IFACE, in_signature="s", out_signature="s", sender_keyword="sender"
    )
    def RemoveDevice(self, device: str, sender=None) -> str:
        return self._sync(lambda: self._authorized(
            sender, "destructive",
            lambda: self._json_response(self.operations.remove_device(str(device))),
        ))

    @dbus.service.method(
        IFACE, in_signature="s", out_signature="s", sender_keyword="sender"
    )
    def ReconnectDevice(self, device: str, sender=None) -> str:
        return self._sync(lambda: self._authorized(
            sender, "reconnect", lambda: self.operations.reconnect_device(str(device)),
        ))

    @dbus.service.method(
        IFACE, in_signature="su", out_signature="s",
        async_callbacks=("reply_handler", "error_handler"),
        sender_keyword="sender",
    )
    def ListThreadsForDevice(
        self, device: str, limit: int, reply_handler, error_handler, sender=None,
    ) -> None:
        self._conversation_call(
            sender, "read", lambda: reply_handler(self._json_response(
                self.operations.list_threads_for_device(device, limit),
            )), error_handler,
        )

    @dbus.service.method(
        IFACE, in_signature="sasu", out_signature="s", sender_keyword="sender"
    )
    def ListEventsForDevice(self, device: str, kinds, limit: int, sender=None) -> str:
        return self._sync(lambda: self._authorized(
            sender, "read",
            lambda: self._json_response(
                self.operations.list_events_for_device(device, kinds, limit),
            ),
        ))

    @dbus.service.method(
        IFACE, in_signature="ssu", out_signature="s",
        async_callbacks=("reply_handler", "error_handler"),
        sender_keyword="sender",
    )
    def SearchForDevice(
        self, device: str, query: str, limit: int, reply_handler, error_handler,
        sender=None,
    ) -> None:
        def respond(result: dict) -> None:
            reply_handler(self._json_response(result))

        self._async(lambda: self._authorized(
            sender, "read",
            lambda: self.operations.search_for_device_async(
                self._search_worker.submit, device, query, limit, respond,
                lambda error: error_handler(self._dbus_error(error)),
            ),
        ), error_handler)

    @dbus.service.method(
        IFACE, in_signature="ss", out_signature="s", sender_keyword="sender"
    )
    def FindContactsForDevice(self, device: str, query: str, sender=None) -> str:
        return self._sync(lambda: self._authorized(
            sender, "read",
            lambda: self._json_response(
                self.operations.find_contacts_for_device(device, query),
            ),
        ))

    @dbus.service.method(
        IFACE, in_signature="suu", out_signature="s", sender_keyword="sender"
    )
    def ListContactsForDevice(
        self, device: str, offset: int, limit: int, sender=None,
    ) -> str:
        return self._sync(lambda: self._authorized(
            sender, "read",
            lambda: self._json_response(
                self.operations.list_contacts_for_device(device, offset, limit),
            ),
        ))

    @dbus.service.method(
        IFACE, in_signature="suus", out_signature="s", sender_keyword="sender"
    )
    def ListContactCardsForDevice(
        self, device: str, offset: int, limit: int, query: str, sender=None,
    ) -> str:
        return self._sync(lambda: self._authorized(
            sender, "read",
            lambda: self._json_response(
                self.operations.list_contact_cards_for_device(
                    device, offset, limit, query,
                ),
            ),
        ))
```

- [ ] **Step 5: Add the same ten methods to the contract file**

In `data/io.weirdware.BlueFerry.xml`, add these `method` elements inside the `io.weirdware.BlueFerry.Messages1` interface, before its closing tag. `tests/test_dbus_contract.py` compares the exported signatures with this file, so the argument types must match Step 4 exactly.

```xml
    <method name="ListDevices">
      <annotation name="org.freedesktop.DBus.Description"
                  value="JSON array of the supervised phones: id, mac, adapter, name, default, role, bonded, connected, map, pbap, contacts and events"/>
      <arg name="json" type="s" direction="out"/>
      <annotation name="io.weirdware.BlueFerry.Errors"
                  value="NotReady,ResponseTooLarge"/>
    </method>
    <method name="SetDefaultDevice">
      <annotation name="org.freedesktop.DBus.Description"
                  value="Make one phone the default; every phone keeps its stored data. The daemon restarts after answering."/>
      <arg name="device" type="s" direction="in"/>
      <arg name="json" type="s" direction="out"/>
      <annotation name="io.weirdware.BlueFerry.Errors"
                  value="InvalidArgs,NotFound"/>
    </method>
    <method name="RemoveDevice">
      <annotation name="org.freedesktop.DBus.Description"
                  value="Forget one phone: stop its link, remove its bond, drop its registry entry and erase its stored data. The daemon restarts after answering."/>
      <arg name="device" type="s" direction="in"/>
      <arg name="json" type="s" direction="out"/>
      <annotation name="io.weirdware.BlueFerry.Errors"
                  value="InvalidArgs,NotFound"/>
    </method>
    <method name="ReconnectDevice">
      <arg name="device" type="s" direction="in"/>
      <arg name="result" type="s" direction="out"/>
      <annotation name="io.weirdware.BlueFerry.Errors"
                  value="InvalidArgs,NotFound,NotReady"/>
    </method>
    <method name="ListThreadsForDevice">
      <annotation name="org.freedesktop.DBus.Description"
                  value="ListThreads for one phone, or for every phone when device is empty: newest first across phones, then cut to limit. Another phone's keys carry a dev:&lt;profile_id&gt;/ prefix, and every thread gains device and device_name."/>
      <arg name="device" type="s" direction="in"/>
      <arg name="limit" type="u" direction="in"/>
      <arg name="json" type="s" direction="out"/>
      <annotation name="io.weirdware.BlueFerry.Errors"
                  value="InvalidArgs,NotFound,ResponseTooLarge"/>
    </method>
    <method name="ListEventsForDevice">
      <arg name="device" type="s" direction="in"/>
      <arg name="kinds" type="as" direction="in"/>
      <arg name="limit" type="u" direction="in"/>
      <arg name="json" type="s" direction="out"/>
      <annotation name="io.weirdware.BlueFerry.Errors"
                  value="InvalidArgs,NotFound,ResponseTooLarge"/>
    </method>
    <method name="SearchForDevice">
      <arg name="device" type="s" direction="in"/>
      <arg name="query" type="s" direction="in"/>
      <arg name="limit" type="u" direction="in"/>
      <arg name="json" type="s" direction="out"/>
      <annotation name="io.weirdware.BlueFerry.Errors"
                  value="InvalidArgs,NotFound,NotReady,ResponseTooLarge"/>
    </method>
    <method name="FindContactsForDevice">
      <arg name="device" type="s" direction="in"/>
      <arg name="query" type="s" direction="in"/>
      <arg name="json" type="s" direction="out"/>
      <annotation name="io.weirdware.BlueFerry.Errors"
                  value="InvalidArgs,NotFound,NotReady,ResponseTooLarge"/>
    </method>
    <method name="ListContactsForDevice">
      <annotation name="org.freedesktop.DBus.Description"
                  value="One page per phone, the default phone first; another phone's addresses carry a dev:&lt;profile_id&gt;/ prefix."/>
      <arg name="device" type="s" direction="in"/>
      <arg name="offset" type="u" direction="in"/>
      <arg name="limit" type="u" direction="in"/>
      <arg name="json" type="s" direction="out"/>
      <annotation name="io.weirdware.BlueFerry.Errors"
                  value="InvalidArgs,NotFound,NotReady,ResponseTooLarge"/>
    </method>
    <method name="ListContactCardsForDevice">
      <arg name="device" type="s" direction="in"/>
      <arg name="offset" type="u" direction="in"/>
      <arg name="limit" type="u" direction="in"/>
      <arg name="query" type="s" direction="in"/>
      <arg name="json" type="s" direction="out"/>
      <annotation name="io.weirdware.BlueFerry.Errors"
                  value="InvalidArgs,NotFound,NotReady,ResponseTooLarge"/>
    </method>
```

- [ ] **Step 6: Run the tests to verify they pass**

```bash
.venv/bin/python -m pytest tests/test_device_operations.py tests/test_dbus_contract.py -q
```

Expected: all pass. `test_contract_matches_exported_methods_and_signals` fails if a signature in Step 4 and Step 5 disagree; fix the pair, not the test.

- [ ] **Step 7: Commit**

```bash
git add src/blueferry/device_operations.py src/blueferry/dbus_service.py data/io.weirdware.BlueFerry.xml tests/test_device_operations.py
git commit -m "feat(dbus): add the device methods to Messages1"
```


### Task 13: Teach the shared client layer about phones

**Files:**
- Modify: `src/blueferry/models.py` (`Thread` fields, `known` sets, `from_dict` and `to_dict`; `EventRecord` properties)
- Modify: `src/blueferry/client_wire.py` (new `decode_devices`)
- Modify: `src/blueferry/client.py` (device argument on six calls, four new calls, three private helpers)
- Modify: `src/blueferry/conversation_state.py` (`SnapshotClient` and `fetch_conversation_snapshot`)
- Test: `tests/test_client_models.py`, `tests/test_conversation_state.py` (both existing)

**Interfaces:**
- Consumes: the ten `Messages1` methods from Task 12, and the `device` / `device_name` keys the router adds to thread and event JSON.
- Produces:
  - `models.Thread.device: str` and `models.Thread.device_name: str`, both empty for a daemon that predates them, both kept by `from_dict` and `to_dict`.
  - `models.EventRecord.device` and `models.EventRecord.device_name` properties, read from the record's data.
  - `models.BackendStatus.devices: tuple[Mapping[str, Any], ...]` and `models.BackendStatus.default_device: str`, both in `known` and both re-emitted by `to_dict`.
  - `client_wire.decode_devices(value) -> list[dict[str, Any]]`.
  - `BackendClient.devices() -> list[dict]`, `set_default_device(device: str) -> dict`, `remove_device(device: str) -> dict` and `reconnect_device(device: str) -> str`.
  - `device: str | None = None` on `BackendClient.threads`, `events`, `search`, `find_contacts`, `list_contacts` and `contact_cards`. `None` keeps today's single-phone call (`ListThreads` and its siblings), so the GTK and Qt clients are unchanged; an empty string asks for every phone; a profile id asks for that phone. An older daemon answers every request from its one phone.
  - `fetch_conversation_snapshot(client, *, limit=1000, device=None)`. It passes `device` to `client.threads` only when it is not `None`, so every existing snapshot fake keeps working.

- [ ] **Step 1: Write the failing client tests**

Add `import dbus` to the imports at the top of `tests/test_client_models.py` (it imports `json` and `pytest` today, not `dbus`), then append to the same file:

```python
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
```

- [ ] **Step 2: Write the failing snapshot test**

Append to `tests/test_conversation_state.py`, and add `fetch_conversation_snapshot` to its `from blueferry.conversation_state import (...)` block if it is not already imported:

```python
def test_fetch_conversation_snapshot_passes_the_device_only_when_asked():
    class Client:
        def __init__(self):
            self.calls = []

        def status(self):
            return BackendStatus(daemon=True)

        def threads(self, limit=1000, device=None):
            self.calls.append((limit, device))
            return []

    client = Client()
    fetch_conversation_snapshot(client, limit=200)
    fetch_conversation_snapshot(client, limit=200, device="")

    assert client.calls == [(200, None), (200, "")]
```

- [ ] **Step 3: Run the tests to verify they fail**

```bash
.venv/bin/python -m pytest tests/test_client_models.py tests/test_conversation_state.py -q
```

Expected: the new tests fail. `test_devices_lists_every_phone` fails with `AttributeError: 'BackendClient' object has no attribute 'devices'`, `test_threads_for_one_phone_uses_the_device_method` with `TypeError: threads() got an unexpected keyword argument 'device'`, `test_status_reports_every_phone` with `AttributeError: 'BackendStatus' object has no attribute 'devices'`, and the snapshot test with `TypeError: fetch_conversation_snapshot() got an unexpected keyword argument 'device'`.

- [ ] **Step 4: Add the phone fields to the models**

In `src/blueferry/models.py`, add two fields to `Thread` directly after `group_confirmed: bool = False`:

```python
    device: str = ""
    device_name: str = ""
```

Add `"device"` and `"device_name"` to the `known` set inside `Thread.from_dict`, and two arguments to its `cls(...)` call, directly above its `extra=...` line:

```python
            device=_str(value.get("device")),
            device_name=_str(value.get("device_name")),
```

Add the two keys to the dictionary `Thread.to_dict` returns, directly after `"group_confirmed": self.group_confirmed,`:

```python
            "device": self.device,
            "device_name": self.device_name,
```

Add two fields to `BackendStatus` directly above `extra: Mapping[str, Any] = field(default_factory=dict, repr=False)`:

```python
    # One object per phone, as ListDevices reports it; empty for a daemon
    # that predates multiple phones.
    devices: tuple[Mapping[str, Any], ...] = ()
    default_device: str = ""
```

Add `"devices"` and `"default_device"` to the `known` set inside `BackendStatus.from_dict`, and two arguments to its `cls(...)` call, directly above its `extra=...` line:

```python
            devices=tuple(
                dict(item)
                for item in value.get("devices", ())
                if isinstance(item, Mapping)
            ),
            default_device=_str(value.get("default_device")),
```

Add the two keys to the dictionary `BackendStatus.to_dict` returns, directly after `"phone_network_status": self.phone_network_status,`:

```python
            "devices": [dict(item) for item in self.devices],
            "default_device": self.default_device,
```

Add two properties to `EventRecord` directly after its `app_name` property:

```python
    @property
    def device(self) -> str:
        return _str(self.data.get("device"))

    @property
    def device_name(self) -> str:
        return _str(self.data.get("device_name"))
```

- [ ] **Step 5: Add the device decoder**

In `src/blueferry/client_wire.py`, add this function directly after `decode_events`:

```python
def decode_devices(value: object) -> list[dict[str, Any]]:
    """ListDevices: one object per phone, the default phone first."""
    items = decode_json(value, list)
    return [dict(item) for item in items if isinstance(item, Mapping)]
```

- [ ] **Step 6: Add the device calls to the client**

In `src/blueferry/client.py`, add `decode_devices` to the `from blueferry.client_wire import (...)` block (alphabetically, after `decode_contacts`), and add this constant directly after `_MISSING_API_ERRORS`:

```python
_NO_DEVICES_MESSAGE = (
    "the running backend does not support multiple phones; restart it after upgrading"
)
```

Add these methods to `BackendClient` directly after `status()`:

```python
    def _device_call(
        self, method: str, fallback: str, device: str | None,
        args: tuple[object, ...], *, timeout: float,
    ) -> object:
        """Call a device-scoped method, or the single-phone one.

        The device is None for the default phone (the call older clients make),
        an empty string for every phone and a profile id for one phone. A
        daemon without the device methods answers from its one phone.
        """
        interface = self._iface(MESSAGES_IFACE)
        if device is None:
            return getattr(interface, fallback)(*args, timeout=timeout)
        try:
            return getattr(interface, method)(str(device), *args, timeout=timeout)
        except dbus.exceptions.DBusException as error:
            if error.get_dbus_name() not in _MISSING_API_ERRORS:
                raise
            return getattr(interface, fallback)(*args, timeout=timeout)

    def devices(self) -> list[dict]:
        """ListDevices: one object per phone, the default phone first."""
        try:
            return decode_devices(
                self._iface(MESSAGES_IFACE).ListDevices(timeout=STATUS_CALL_TIMEOUT_SEC)
            )
        except dbus.exceptions.DBusException as error:
            if error.get_dbus_name() not in _MISSING_API_ERRORS:
                raise BackendError(str(error)) from error
            return [self._single_phone()]
        except ValueError as error:
            raise BackendError(str(error)) from error

    def _single_phone(self) -> dict:
        """How a daemon without ListDevices reads: one default phone."""
        status = self.status(check_compatibility=False)
        return {
            "id": status.phone_profile_id or "",
            "mac": "",
            "adapter": "",
            "name": "",
            "default": True,
            "role": "default",
            "bonded": bool(status.map or status.pbap),
            "connected": bool(status.map or status.pbap),
            "map": status.map,
            "pbap": status.pbap,
            "contacts": status.contacts,
            "events": status.events,
        }

    def _device_action(self, method: str, device: str) -> dict:
        try:
            return decode_mapping(
                getattr(self._iface(MESSAGES_IFACE), method)(
                    str(device), timeout=POLICY_CALL_TIMEOUT_SEC
                )
            )
        except dbus.exceptions.DBusException as error:
            if error.get_dbus_name() in _MISSING_API_ERRORS:
                raise BackendError(_NO_DEVICES_MESSAGE) from error
            raise _backend_error(error) from error
        except ValueError as error:
            raise BackendError(str(error)) from error

    def set_default_device(self, device: str) -> dict:
        """SetDefaultDevice; the daemon restarts itself after answering."""
        return self._device_action("SetDefaultDevice", device)

    def remove_device(self, device: str) -> dict:
        """RemoveDevice; the daemon restarts itself after answering."""
        return self._device_action("RemoveDevice", device)

    def reconnect_device(self, device: str) -> str:
        try:
            return str(
                self._iface(MESSAGES_IFACE).ReconnectDevice(
                    str(device), timeout=POLICY_CALL_TIMEOUT_SEC
                )
            )
        except dbus.exceptions.DBusException as error:
            if error.get_dbus_name() in _MISSING_API_ERRORS:
                raise BackendError(_NO_DEVICES_MESSAGE) from error
            raise _backend_error(error) from error
```

Replace the six existing calls with these versions, keeping each method where it is in the file:

```python
    def threads(self, limit: int = 1000, device: str | None = None) -> list[Thread]:
        try:
            return decode_threads(self._device_call(
                "ListThreadsForDevice", "ListThreads", device,
                (dbus.UInt32(limit),), timeout=SNAPSHOT_CALL_TIMEOUT_SEC,
            ))
        except (dbus.exceptions.DBusException, ValueError) as error:
            raise BackendError(str(error)) from error
```

```python
    def events(
        self, kinds: list[str], limit: int = 1000, device: str | None = None,
    ) -> list[EventRecord]:
        try:
            return decode_events(self._device_call(
                "ListEventsForDevice", "ListEvents", device,
                (dbus.Array(kinds, signature="s"), dbus.UInt32(limit)),
                timeout=SNAPSHOT_CALL_TIMEOUT_SEC,
            ))
        except (dbus.exceptions.DBusException, ValueError) as error:
            raise BackendError(str(error)) from error
```

```python
    def find_contacts(
        self, query: str, device: str | None = None,
    ) -> list[tuple[str, str]]:
        try:
            return decode_contacts(self._device_call(
                "FindContactsForDevice", "FindContacts", device,
                (query,), timeout=CONTACT_CALL_TIMEOUT_SEC,
            ))
        except (dbus.exceptions.DBusException, ValueError) as error:
            raise BackendError(str(error)) from error
```

```python
    def list_contacts(
        self, offset: int = 0, limit: int = MAX_CONTACT_PAGE,
        device: str | None = None,
    ) -> list[tuple[str, list[str], list[str]]]:
        """One page of the cached phonebook, addresses grouped per person."""
        try:
            return decode_contact_records(self._device_call(
                "ListContactsForDevice", "ListContacts", device,
                (dbus.UInt32(offset), dbus.UInt32(limit)),
                timeout=CONTACT_CALL_TIMEOUT_SEC,
            ))
        except (dbus.exceptions.DBusException, ValueError) as error:
            raise BackendError(str(error)) from error
```

```python
    def search(self, query: str, limit: int = 20, device: str | None = None) -> dict:
        """Search: conversations, messages, contacts and calls matching the query.

        Shape it with blueferry.search_view for display.
        """
        try:
            return decode_mapping(self._device_call(
                "SearchForDevice", "Search", device,
                (query, dbus.UInt32(max(0, limit))),
                timeout=SNAPSHOT_CALL_TIMEOUT_SEC,
            ))
        except (dbus.exceptions.DBusException, ValueError) as error:
            raise _search_error(error) from error
```

```python
    def contact_cards(
        self, offset: int = 0, limit: int = MAX_CONTACT_PAGE, query: str = "",
        device: str | None = None,
    ) -> dict:
        """ListContactCards: one page of cards with ids, optionally filtered.

        Shape it with blueferry.contacts_view for display.
        """
        try:
            return decode_mapping(self._device_call(
                "ListContactCardsForDevice", "ListContactCards", device,
                (dbus.UInt32(max(0, offset)), dbus.UInt32(max(0, limit)), query),
                timeout=CONTACT_CALL_TIMEOUT_SEC,
            ))
        except (dbus.exceptions.DBusException, ValueError) as error:
            raise _contact_cards_error(error) from error
```

- [ ] **Step 7: Let the snapshot ask for one phone**

In `src/blueferry/conversation_state.py`, replace `SnapshotClient` and `fetch_conversation_snapshot` with:

```python
class SnapshotClient(Protocol):
    def status(self) -> BackendStatus: ...
    def threads(
        self, limit: int = 1000, device: str | None = None,
    ) -> list[Thread]: ...


def fetch_conversation_snapshot(
    client: SnapshotClient, *, limit: int = 1000, device: str | None = None,
) -> ConversationSnapshot:
    """Fetch each independently; None distinguishes failure from an empty result."""
    status_error = thread_error = ""
    status: BackendStatus | None = None
    threads: tuple[Thread, ...] | None = None
    try:
        status = client.status()
    except BackendError as error:
        status_error = str(error)
    try:
        # Pass the phone only when one was asked for, so a snapshot client
        # written before multiple phones keeps answering.
        threads = tuple(
            client.threads(limit) if device is None
            else client.threads(limit, device=device)
        )
    except BackendError as error:
        thread_error = str(error)
    return ConversationSnapshot(status, threads, status_error, thread_error)
```

- [ ] **Step 8: Run the tests to verify they pass**

```bash
.venv/bin/python -m pytest tests/test_client_models.py tests/test_conversation_state.py -q
```

Expected: all pass.

- [ ] **Step 9: Check that no other client broke**

```bash
.venv/bin/python -m pytest tests/test_client_models.py tests/test_conversation_state.py tests/test_conversations.py tests/test_ui_client.py tests/test_tui.py tests/test_tui_calls.py tests/test_tui_notification_rules.py tests/test_quickshell_bridge.py -q
```

Expected: no failure beyond the pinned baseline. The GTK and Qt clients call `threads()`, `events()`, `search()` and the contact calls without `device`, so they keep the single-phone call. `tests/test_qt_*.py` and `tests/test_qml_presenters.py` already fail in the baseline for a missing QML module and are not run here.

- [ ] **Step 10: Commit**

```bash
git add src/blueferry/models.py src/blueferry/client_wire.py src/blueferry/client.py src/blueferry/conversation_state.py tests/test_client_models.py tests/test_conversation_state.py
git commit -m "feat(client): add the phone fields and device calls"
```


### Task 14: Phone filter and phone management in the terminal client

**Files:**
- Modify: `src/blueferry/tui.py` (imports, `_DEFAULT_PHONE_FILTER`, `TuiState.device`, `ConversationItem`, `compose`, `_apply_snapshot`, `_populate_threads`, three new methods)
- Modify: `src/blueferry/tui_options.py` (`OptionsClient`, `GROUPS`, `_compose_row`, `__init__`, `_render_state`, `_render_rows`, `PhoneRow` and the phone render and action methods)
- Test: `tests/test_tui.py`, `tests/test_tui_options.py` (both existing)

**Interfaces:**
- Consumes: Task 13 (`BackendClient` device argument, `Thread.device` / `Thread.device_name`, `BackendStatus.devices` / `BackendStatus.default_device`, `fetch_conversation_snapshot(device=)`), Task 12 (`SetDefaultDevice`, `RemoveDevice`, `ReconnectDevice`) and Task 10 (a reply is routed by its thread key, so it already leaves from the phone that owns the thread).
- Produces:
  - `TuiState.device: str | None` — `None` for the default phone, `""` for every phone, a profile id for one phone. `fetch_snapshot()` passes it.
  - `tui._DEFAULT_PHONE_FILTER: str` — the sidebar filter's value for "the default phone".
  - `BlueFerryApp._sync_phone_filter()`, `BlueFerryApp._phone_filter_changed(event)` and `BlueFerryApp._phone_label(thread) -> str`.
  - `ConversationItem(thread, *, phone: str = "")`.
  - `tui_options.PhoneRow(phone, index)` with `phone_id`, and `OptionsScreen._render_phones(values, daemon)`.
  - `OptionsClient` gains `set_default_device(device) -> dict`, `remove_device(device) -> dict` and `reconnect_device(device) -> str`.
  - Nothing here changes the GTK or Qt clients.

- [ ] **Step 1: Teach the fakes about phones and write the failing tests**

In `tests/test_tui.py`, add `Select` to `from textual.widgets import Input, ListView, OptionList, Static, TextArea`, add `_DEFAULT_PHONE_FILTER` to the `from blueferry.tui import (...)` block, and change `_Backend.threads` to record the phone:

```python
    def threads(self, limit: int = 1000, device: str | None = None) -> list[Thread]:
        assert limit == 200
        self.device_calls.append(device)
        return self.loaded
```

Add `self.device_calls: list[str | None] = []` to `_Backend.__init__`, then append to the same file:

```python
_DEFAULT_ID = "11111111-1111-4111-8111-111111111111"
_SECOND_ID = "22222222-2222-4222-8222-222222222222"


class _PhonesBackend(_Backend):
    """Reports two phones and records the phone each snapshot asked for."""

    def __init__(self) -> None:
        super().__init__()
        self.device_calls = []

    def status(self) -> BackendStatus:
        return BackendStatus(
            daemon=True, map=True, pbap=True, ancs=True,
            default_device=_DEFAULT_ID,
            devices=(
                {"id": _DEFAULT_ID, "name": "Test iPhone", "default": True},
                {"id": _SECOND_ID, "name": "Second iPhone", "default": False},
            ),
        )


def test_state_asks_the_daemon_for_the_selected_phone() -> None:
    backend = _PhonesBackend()
    state = TuiState(backend)

    state.refresh()
    state.device = ""
    state.refresh()
    state.device = _SECOND_ID
    state.refresh()

    assert backend.device_calls == [None, "", _SECOND_ID]


def test_phone_filter_offers_every_phone_and_reloads_the_list() -> None:
    async def scenario() -> None:
        backend = _PhonesBackend()
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)

        async with app.run_test(size=(120, 40)) as pilot:
            await _wait_for_threads(app, pilot, 2)
            select = app.query_one("#phone-filter", Select)
            assert select.display is True

            app._phone_filter_changed(Select.Changed(select, ""))
            for _attempt in range(30):
                if backend.device_calls and backend.device_calls[-1] == "":
                    break
                await pilot.pause(0.05)
            assert app.state.device == ""
            assert backend.device_calls[-1] == ""

            app._phone_filter_changed(Select.Changed(select, _DEFAULT_PHONE_FILTER))
            for _attempt in range(30):
                if backend.device_calls[-1] is None:
                    break
                await pilot.pause(0.05)
            assert app.state.device is None

    _run_headless(scenario())


def test_another_phones_conversation_shows_its_name() -> None:
    async def scenario() -> None:
        backend = _PhonesBackend()
        backend.loaded = [
            _thread("one", "Alice", "hello"),
            replace(
                _thread("two", "Bob", "hi"),
                device=_SECOND_ID,
                device_name="Second iPhone",
            ),
        ]
        app = BlueFerryApp(TuiState(backend), monitor_factory=lambda: None)

        async with app.run_test(size=(120, 40)) as pilot:
            await _wait_for_threads(app, pilot, 2)
            details = [
                widget.render().plain
                for widget in app.query(".thread-detail")
                if isinstance(widget, Static)
            ]
            assert any("Second iPhone" in text for text in details)

    _run_headless(scenario())
```

Append to `tests/test_tui_options.py`:

```python
_DEFAULT_ID = "11111111-1111-4111-8111-111111111111"
_SECOND_ID = "22222222-2222-4222-8222-222222222222"


class _PhonesOptionsBackend(_OptionsBackend):
    """Reports two phones and records the management calls."""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.phones = [
            {"id": _DEFAULT_ID, "name": "Test iPhone", "default": True,
             "role": "default", "connected": True},
            {"id": _SECOND_ID, "name": "Second iPhone", "default": False,
             "role": "secondary", "connected": False},
        ]
        self.device_calls: list[tuple] = []

    def status(self) -> BackendStatus:
        return BackendStatus(
            daemon=True, map=True, pbap=True, ancs=True,
            storage_policy="encrypted", storage_state="ready",
            default_device=_DEFAULT_ID, devices=tuple(self.phones),
        )

    def set_default_device(self, device: str) -> dict:
        self.device_calls.append(("default", device))
        return {"id": device}

    def remove_device(self, device: str) -> dict:
        self.device_calls.append(("remove", device))
        return {"id": device}

    def reconnect_device(self, device: str) -> str:
        self.device_calls.append(("reconnect", device))
        return "started"


def test_phones_section_lists_every_phone_and_acts_on_it() -> None:
    async def scenario() -> None:
        backend = _PhonesOptionsBackend()
        app = _app(backend)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open(app, pilot)
            await _until(pilot, lambda: bool(screen.query("#options-phone-1-remove")))
            await pilot.click("#options-phone-1-default")
            await _until(pilot, lambda: ("default", _SECOND_ID) in backend.device_calls)
            await pilot.click("#options-phone-1-reconnect")
            await _until(pilot, lambda: ("reconnect", _SECOND_ID) in backend.device_calls)

    asyncio.run(scenario())


def test_phones_section_is_hidden_without_devices() -> None:
    async def scenario() -> None:
        app = _app(_OptionsBackend())
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open(app, pilot)
            assert screen.query_one("#options-group-phones").display is False

    asyncio.run(scenario())
```

- [ ] **Step 2: Run the tests to verify they fail**

```bash
.venv/bin/python -m pytest tests/test_tui.py tests/test_tui_options.py -q
```

Expected: collection fails with `ImportError: cannot import name '_DEFAULT_PHONE_FILTER' from 'blueferry.tui'`, and the new tests fail. Fix the import only after Step 3 adds the constant.

- [ ] **Step 3: Add the phone filter to the terminal client**

In `src/blueferry/tui.py`:

1. Add `Select` to the `from textual.widgets import (...)` block, after `OptionList`.
2. Add this constant directly after `_MAX_INPUT = 4096`:

```python
# The sidebar phone filter's value for "the default phone". An empty string
# asks the daemon for every phone and a profile id for one phone.
_DEFAULT_PHONE_FILTER = "default-phone"
```

3. Give `TuiState` the selected phone:

```python
class TuiState(ConversationState):
    def __init__(self, client: _Client) -> None:
        super().__init__()
        self.client = client
        # None asks for the default phone, "" for every phone, an id for one.
        self.device: str | None = None

    def fetch_snapshot(self) -> ConversationSnapshot:
        return fetch_conversation_snapshot(self.client, limit=200, device=self.device)
```

4. Let a conversation item show its phone. Change `ConversationItem.__init__`'s signature and its `detail` line:

```python
class ConversationItem(ListItem):
    def __init__(self, thread: Thread, *, phone: str = "") -> None:
        self.thread_key = thread.key
        latest = thread.messages[-1] if thread.messages else None
        preview = _one_line(latest.body) if latest else "No messages yet"
        unread = thread.unread_count
        detail = f"{unread} unread" if unread else ("group" if thread.is_group else "direct")
        if phone:
            detail = f"{detail} · {phone}"
```

5. In `compose`, add the filter to the sidebar directly above `yield Input(placeholder="Search conversations  /", id="thread-search")`:

```python
                yield Select(
                    [(_("Default phone"), _DEFAULT_PHONE_FILTER)],
                    id="phone-filter",
                    allow_blank=False,
                    value=_DEFAULT_PHONE_FILTER,
                )
```

6. In `_apply_snapshot`, call `self._sync_phone_filter()` directly after `self.state.apply_snapshot(snapshot)`.
7. Add these three methods to `BlueFerryApp`, next to `_filtered_threads`:

```python
    def _sync_phone_filter(self) -> None:
        """Offer every phone the daemon reports; hide the filter for one."""
        try:
            select = self.query_one("#phone-filter", Select)
        except NoMatches:
            return
        phones = list(self.state.status.devices)
        select.display = len(phones) > 1
        options: list[tuple[str, str]] = [(_("Default phone"), _DEFAULT_PHONE_FILTER)]
        for phone in phones:
            if phone.get("default") is True:
                continue
            label = str(phone.get("name") or phone.get("mac") or phone.get("id") or "")
            options.append((label, str(phone.get("id") or "")))
        options.append((_("All phones"), ""))
        value = _DEFAULT_PHONE_FILTER if self.state.device is None else self.state.device
        if value not in {option for _label, option in options}:
            # The phone went away: removed, or a daemon without phones.
            self.state.device = None
            value = _DEFAULT_PHONE_FILTER
        with self.prevent(Select.Changed):
            select.set_options(options)
            select.value = value

    @on(Select.Changed, "#phone-filter")
    def _phone_filter_changed(self, event: Select.Changed) -> None:
        value = str(event.value)
        self.state.device = None if value == _DEFAULT_PHONE_FILTER else value
        self._load_data()

    def _phone_label(self, thread: Thread) -> str:
        """Another phone's name beside its conversations."""
        if not thread.device_name or thread.device == self.state.status.default_device:
            return ""
        return thread.device_name
```

8. In `_populate_threads`, replace the line that extends the list:

```python
            await thread_list.extend(ConversationItem(thread) for thread in visible)
```

with:

```python
            await thread_list.extend(
                ConversationItem(thread, phone=self._phone_label(thread))
                for thread in visible
            )
```

- [ ] **Step 4: Add the Phones section to Settings**

In `src/blueferry/tui_options.py`:

1. Add three methods to the `OptionsClient` protocol, after `set_notification_app_muted`:

```python
    # Messages1.SetDefaultDevice / RemoveDevice / ReconnectDevice.
    def set_default_device(self, device: str) -> dict: ...

    def remove_device(self, device: str) -> dict: ...

    def reconnect_device(self, device: str) -> str: ...
```

2. Add the group as the first `phone` entry of `GROUPS`, above `Group("connection", ...)`:

```python
    Group("phones", "phone", _("Phones"), ("row:phones",)),
```

3. Add this branch to `_compose_row` after the existing `elif name == "help":` block:

```python
        elif name == "phones":
            yield Static("", id="options-phones-hint", classes="options-caption")
            yield Vertical(id="options-phones-list")
            with Horizontal(classes="options-action"):
                yield Static(
                    _("Pairing runs in a terminal so the iPhone's passkey can be "
                      "confirmed: blueferry pairing-complete <mac> --add"),
                    classes="options-action-text",
                )
                yield Button(_("Add another iPhone"), id="options-add-phone")
```

4. Add two fields to `OptionsScreen.__init__`, after `self._apps_tasks = TextualTaskRunner(self, group="options-apps")`:

```python
        # Phones: the ids last drawn, and each row button's action and phone.
        self._phones_shown: tuple[str, ...] | None = None
        self._phone_actions: dict[str, tuple[str, str]] = {}
```

5. In `_render_state`, add `self._render_phones(values, daemon)` directly after `self._render_apps(values, daemon)`.
6. In `_render_rows`, add this line next to the other button states:

```python
        self.query_one("#options-add-phone", Button).disabled = not daemon
```

7. Add the row widget at module level, after `GROUPS`:

```python
class PhoneRow(Horizontal):
    """One phone in Settings: its name, role and state, with its actions."""

    def __init__(self, phone: Mapping[str, Any], index: int) -> None:
        device = str(phone.get("id") or "")
        name = str(phone.get("name") or phone.get("mac") or device)
        role = _("default") if phone.get("default") is True else _("secondary")
        state = _("connected") if phone.get("connected") else _("not connected")
        super().__init__(
            Static(Text(f"{name} · {role} · {state}"), classes="options-action-text"),
            Button(_("Make default"), id=f"options-phone-{index}-default",
                   classes="phone-action"),
            Button(_("Reconnect"), id=f"options-phone-{index}-reconnect",
                   classes="phone-action"),
            Button(_("Remove"), id=f"options-phone-{index}-remove",
                   classes="phone-action"),
            classes="options-action",
        )
        self.phone_id = device
```

8. Add the render and action methods to `OptionsScreen`, after `_apply_apps`:

```python
    def _render_phones(self, values: Values, daemon: bool) -> None:
        group = self.query_one("#options-group-phones")
        phones = [
            phone for phone in values.get("devices") or ()
            if isinstance(phone, Mapping)
        ]
        group.display = bool(phones)
        if not phones:
            return
        ids = tuple(str(phone.get("id") or "") for phone in phones)
        if ids != self._phones_shown:
            self._phones_shown = ids

            async def rebuild() -> None:
                try:
                    await self._rebuild_phones(phones)
                except NoMatches:
                    # Only while the screen closes; otherwise it is a bug.
                    if not tearing_down(self):
                        raise

            # Textual's overloads infer Never for an async function.
            self.run_worker(rebuild, group="options-phones-render", exclusive=True)  # type: ignore[arg-type]
            return
        self._apply_phones(phones, daemon)

    async def _rebuild_phones(self, phones: list[Mapping[str, Any]]) -> None:
        container = self.query_one("#options-phones-list", Vertical)
        await container.remove_children()
        widgets: list[PhoneRow] = []
        self._phone_actions = {}
        for index, phone in enumerate(phones):
            row = PhoneRow(phone, index)
            widgets.append(row)
            for action in ("default", "reconnect", "remove"):
                self._phone_actions[f"options-phone-{index}-{action}"] = (
                    action, row.phone_id,
                )
        if widgets:
            await container.mount_all(widgets)
        self._apply_phones(phones, (self.values or {}).get("daemon") is True)

    def _apply_phones(self, phones: list[Mapping[str, Any]], daemon: bool) -> None:
        for index, phone in enumerate(phones):
            is_default = phone.get("default") is True
            self.query_one(f"#options-phone-{index}-default", Button).disabled = (
                not daemon or is_default
            )
            self.query_one(f"#options-phone-{index}-reconnect", Button).disabled = not daemon
            self.query_one(f"#options-phone-{index}-remove", Button).disabled = not daemon

    @on(Button.Pressed, "#options-add-phone")
    def add_phone_button(self, event: Button.Pressed) -> None:
        self.query_one("#options-phones-hint", Static).update(Text(_(
            "In a terminal run: blueferry pairing-complete <mac> --add "
            "--interactive-agent, then reopen Settings."
        )))

    @on(Button.Pressed, ".phone-action")
    def phone_action_button(self, event: Button.Pressed) -> None:
        entry = self._phone_actions.get(event.button.id or "")
        if entry is None:
            return
        action, device = entry
        event.button.disabled = True

        def finished() -> None:
            if not tearing_down(self):
                event.button.disabled = False

        if action == "default":
            self._tasks.submit(
                lambda: self.client.set_default_device(device),
                lambda _result: self._phone_changed(_("Default phone changed")),
                self._phone_failed, finished,
            )
        elif action == "reconnect":
            self._tasks.submit(
                lambda: self.client.reconnect_device(device),
                lambda _result: self._phone_changed(_("Reconnect requested")),
                self._phone_failed, finished,
            )
        else:
            self._tasks.submit(
                lambda: self.client.remove_device(device),
                lambda _result: self._phone_changed(_("Phone removed")),
                self._phone_failed, finished,
            )

    def _phone_changed(self, message: str) -> None:
        self.app.notify(message, markup=False)
        self.load_status()

    def _phone_failed(self, message: str) -> None:
        self.app.notify(
            _("Phone change failed: {error}").format(error=_one_line(message)),
            severity="error", markup=False,
        )
```

- [ ] **Step 5: Run the tests to verify they pass**

```bash
.venv/bin/python -m pytest tests/test_tui.py tests/test_tui_options.py -q
```

Expected: all pass. A failure in `test_phones_section_lists_every_phone_and_acts_on_it` that names a missing `#options-phone-1-remove` means `_render_phones` never rebuilt the list: check that `_render_state` calls it and that `status()` in the fake reports `devices`.

- [ ] **Step 6: Check the other terminal-client suites**

```bash
.venv/bin/python -m pytest tests/test_tui.py tests/test_tui_options.py tests/test_tui_calls.py tests/test_tui_notification_rules.py tests/test_tui_contacts.py tests/test_tui_search.py tests/test_conversation_state.py tests/test_client_models.py -q
```

Expected: no failure beyond the pinned baseline. The fakes in `tests/test_tui_calls.py` and `tests/test_tui_notification_rules.py` keep a one-argument `threads(limit)` and still work, because `fetch_conversation_snapshot` passes `device` only when one was chosen.

- [ ] **Step 7: Commit**

```bash
git add src/blueferry/tui.py src/blueferry/tui_options.py tests/test_tui.py tests/test_tui_options.py
git commit -m "feat(tui): add the phone filter and phone settings"
```


### Task 15: Phone filter, phone name and phone management in the Quickshell client

**Files:**
- Modify: `src/blueferry/quickshell_bridge.py` (`_device` helper, `device` argument on four handlers, four new handlers)
- Modify: `data/quickshell/QuickshellThreadPreview.qml` (phone name in the preview)
- Modify: `data/quickshell/shell.qml` (phone filter state, filter combo above the conversation list, device argument on the threads request)
- Modify: `data/quickshell/PhoneSettingsPage.qml` (Phones section)
- Modify: `data/quickshell/SetupController.qml` (add-phone mode that runs `pairing-complete --add`)
- Test: `tests/test_quickshell_bridge.py` (existing)

**Interfaces:**
- Consumes: Task 13 (`BackendClient.devices`, `set_default_device`, `remove_device`, `reconnect_device` and the `device` argument), Task 12 (the device methods on `Messages1`), Task 4 (`pairing-complete <mac> --add`), Task 10 (a reply is routed by its thread key).
- Produces:
  - Bridge methods `devices`, `set_default_device`, `remove_device` and `reconnect_device`, and an optional `device` argument on `threads`, `contacts`, `contact_cards` and `search`. An absent `device` keeps the default-phone call, `""` asks for every phone and a profile id for one phone.
  - `quickshell_bridge._device(args) -> str | None`.
  - `shell.qml` root properties `phoneFilter`, `phones`, `phoneFilterShown` and `phoneFilterOptions`.
  - `QuickshellThreadPreview.defaultDevice: string`.
  - `SetupController.addingPhone`, `beginAddPhone()` and `cancelAddPhone()`.
  - `PhoneSettingsPage.phoneRows` and the Phones section.

- [ ] **Step 1: Write the failing bridge tests**

Append to `tests/test_quickshell_bridge.py` (it already imports `pytest`, `QuickshellBridge`, `RequestError` and defines `FakeClient`):

```python
_DEFAULT_ID = "11111111-1111-4111-8111-111111111111"
_SECOND_ID = "22222222-2222-4222-8222-222222222222"


def test_bridge_threads_take_an_optional_phone():
    calls = []

    class Client(FakeClient):
        def threads(self, limit=200, device=None):
            calls.append((limit, device))
            return []

    bridge = QuickshellBridge(Client())

    assert bridge.dispatch("threads", {}) == []
    assert bridge.dispatch("threads", {"limit": 50, "device": ""}) == []
    assert bridge.dispatch("threads", {"device": _SECOND_ID}) == []
    assert calls == [(200, None), (50, ""), (200, _SECOND_ID)]


def test_bridge_rejects_a_phone_that_is_not_a_string():
    bridge = QuickshellBridge(FakeClient())

    with pytest.raises(RequestError, match="device must be a string"):
        bridge.dispatch("threads", {"device": 7})


def test_bridge_exposes_phone_management():
    calls = []

    class Client(FakeClient):
        def devices(self):
            calls.append(("devices",))
            return [{"id": _DEFAULT_ID, "default": True}]

        def set_default_device(self, device):
            calls.append(("set", device))
            return {"id": device}

        def remove_device(self, device):
            calls.append(("remove", device))
            return {"id": device}

        def reconnect_device(self, device):
            calls.append(("reconnect", device))
            return "paging"

    bridge = QuickshellBridge(Client())

    assert bridge.dispatch("devices", {}) == [{"id": _DEFAULT_ID, "default": True}]
    assert bridge.dispatch("set_default_device", {"device": _SECOND_ID}) == {"id": _SECOND_ID}
    assert bridge.dispatch("remove_device", {"device": _SECOND_ID}) == {"id": _SECOND_ID}
    assert bridge.dispatch("reconnect_device", {"device": _SECOND_ID}) == "paging"
    assert calls == [
        ("devices",), ("set", _SECOND_ID), ("remove", _SECOND_ID), ("reconnect", _SECOND_ID),
    ]
```

- [ ] **Step 2: Run the tests to verify they fail**

```bash
.venv/bin/python -m pytest tests/test_quickshell_bridge.py -q
```

Expected: `test_bridge_exposes_phone_management` fails with `RequestError: unsupported method: devices` and `test_bridge_threads_take_an_optional_phone` with `TypeError: threads() got an unexpected keyword argument 'device'`.

- [ ] **Step 3: Add the device argument and the device methods to the bridge**

In `src/blueferry/quickshell_bridge.py`, add this helper directly after `_text`:

```python
def _device(args: Mapping[str, Any]) -> str | None:
    """The phone a request is scoped to; None means the default phone.

    An absent key keeps the single-phone call, an empty string asks for every
    phone and a profile id for one phone.
    """
    if "device" not in args:
        return None
    value = args.get("device")
    if value is None:
        return None
    if not isinstance(value, str):
        raise RequestError("device must be a string")
    return value.strip()
```

Replace the `threads` handler with:

```python
        if method == "threads":
            limit = args.get("limit", 200)
            if isinstance(limit, bool) or not isinstance(limit, int):
                raise RequestError("limit must be an integer")
            device = _device(args)
            return [
                thread.to_dict()
                for thread in self.client.threads(limit, device=device)
            ]
```

Replace the `contacts` handler with:

```python
        if method == "contacts":
            device = _device(args)
            return [
                {"name": name, "address": address}
                for name, address in self.client.find_contacts(
                    _text(args, "query"), device=device
                )
            ]
```

In the `contact_cards` handler, read the phone and pass it:

```python
        if method == "contact_cards":
            offset = _index(args, "offset")
            if offset < 0:
                raise RequestError("offset must not be negative")
            device = _device(args)
            return contact_cards_reply(
                self.client.contact_cards(
                    offset, CONTACT_PAGE, _text(args, "query"), device=device
                ),
            )
```

In the `search` handler, pass the phone to the one call:

```python
            device = _device(args)
            try:
                payload = self.client.search(query, SEARCH_LIMIT, device=device)
            except BackendError as error:
```

Add these four handlers directly above `if method in _TETHER_METHODS:`:

```python
        if method == "devices":
            return self.client.devices()
        if method == "set_default_device":
            return self.client.set_default_device(_text(args, "device"))
        if method == "remove_device":
            return self.client.remove_device(_text(args, "device"))
        if method == "reconnect_device":
            return str(self.client.reconnect_device(_text(args, "device")))
```

- [ ] **Step 4: Run the bridge tests to verify they pass**

```bash
.venv/bin/python -m pytest tests/test_quickshell_bridge.py -q
```

Expected: all pass.

- [ ] **Step 5: Show another phone's name in the conversation list**

Replace `data/quickshell/QuickshellThreadPreview.qml` with:

```qml
import QtQuick

Text {
  id: root

  required property var thread
  required property var ferryTheme
  // The default phone's profile id; another phone's name is shown.
  property string defaultDevice: ""

  readonly property var latestMessage: thread.messages.length
    ? thread.messages[thread.messages.length - 1] : null
  readonly property bool showsPhone: String(thread.device_name || "") !== ""
    && String(thread.device || "") !== root.defaultDevice
  readonly property string phoneLabel: root.showsPhone
    ? String(thread.device_name) + " · " : ""

  text: root.phoneLabel + (latestMessage
    ? (latestMessage.outgoing ? "You: " : "") + latestMessage.body
    : "No messages")
  textFormat: Text.PlainText
  color: ferryTheme.muted
  font.family: ferryTheme.fontFamily
  font.pixelSize: ferryTheme.captionSize
  wrapMode: Text.NoWrap
  maximumLineCount: 1
  elide: Text.ElideRight
  clip: true
}
```

In `data/quickshell/shell.qml`, pass the default phone to the preview in the conversation delegate:

```qml
                      QuickshellThreadPreview {
                        width: parent.width
                        thread: threadDelegate.modelData
                        ferryTheme: theme
                        defaultDevice: String(root.backendStatus.default_device || "")
                      }
```

- [ ] **Step 6: Add the phone filter above the conversation list**

In `data/quickshell/shell.qml`, add these properties next to the other root properties (for example directly after `readonly property bool searchSupported`):

```qml
  // "default" keeps the daemon's default phone, "" asks for every phone and
  // a profile id for one phone.
  property string phoneFilter: "default"
  readonly property var phones: root.backendStatus.devices
    && root.backendStatus.devices.length !== undefined
    ? Array.prototype.slice.call(root.backendStatus.devices) : []
  readonly property bool phoneFilterShown: root.phones.length > 1
  readonly property var phoneFilterOptions: {
    const options = [{label: "Default phone", value: "default"}]
    for (var index = 0; index < root.phones.length; ++index) {
      const phone = root.phones[index]
      if (!phone || phone.default === true) continue
      options.push({
        label: String(phone.name || phone.mac || phone.id || ""),
        value: String(phone.id || "")
      })
    }
    options.push({label: "All phones", value: ""})
    return options
  }
```

In `reload()`, scope the threads request to the chosen phone:

```qml
    if (!threadsBusy) {
      threadsRequestId = backendBridge.request("threads",
        root.phoneFilter === "default"
          ? {limit: 200} : {limit: 200, device: root.phoneFilter})
    }
```

Insert this combo directly above `ListView {` (the `id: threadList` conversation list, after the header row that ends with the "+" button):

```qml
              FerryComboBox {
                id: phoneFilterCombo
                objectName: "phoneFilter"
                ferryTheme: theme
                Layout.fillWidth: true
                visible: root.phoneFilterShown
                model: root.phoneFilterOptions
                textRole: "label"
                currentIndex: root.phoneFilterOptions.findIndex(
                  option => option.value === root.phoneFilter)
                onActivated: {
                  var option = root.phoneFilterOptions[currentIndex]
                  if (!option || option.value === root.phoneFilter) return
                  root.phoneFilter = option.value
                  root.selectedThreadKey = ""
                  root.reload()
                }
              }
```

- [ ] **Step 7: Add the Phones section to the settings page**

In `data/quickshell/PhoneSettingsPage.qml`, add this property next to `readonly property var knownFeatures`:

```qml
  readonly property var phoneRows: root.status.devices
    && root.status.devices.length !== undefined
    ? Array.prototype.slice.call(root.status.devices) : []
```

Insert this block directly after the saved-phone `RowLayout` (the one that ends with the "Unpair" button), so the phones appear at the top of the Phone category:

```qml
        FerrySectionLabel {
          ferryTheme: root.theme
          objectName: "phonesHeading"
          text: "Phones"
          visible: root.phoneRows.length > 0
        }
        Repeater {
          objectName: "phoneRows"
          model: root.phoneRows
          delegate: RowLayout {
            id: phoneRow
            required property var modelData
            required property int index
            readonly property var row: phoneRow.modelData || ({})
            Layout.fillWidth: true
            spacing: root.theme.scaled(6)
            FerryLabel {
              ferryTheme: root.theme
              Layout.fillWidth: true
              elide: Text.ElideRight
              textFormat: Text.PlainText
              text: String(phoneRow.row.name || phoneRow.row.mac || "")
                + (phoneRow.row.default === true ? " · default" : " · secondary")
                + (phoneRow.row.connected === true ? " · connected" : " · not connected")
            }
            FerryButton {
              ferryTheme: root.theme
              objectName: "phoneMakeDefault" + phoneRow.index
              text: "Make default"
              enabled: root.setup.configured && phoneRow.row.default !== true
                && !root.busy.phones
              onClicked: {
                root.operationRequested("set_default_device", {
                  device: String(phoneRow.row.id || "")
                })
                root.reloadRequested()
              }
            }
            FerryButton {
              ferryTheme: root.theme
              objectName: "phoneRemove" + phoneRow.index
              text: "Remove"
              enabled: root.setup.configured && !root.busy.phones
              onClicked: {
                root.operationRequested("remove_device", {
                  device: String(phoneRow.row.id || "")
                })
                root.reloadRequested()
              }
            }
          }
        }
        FerryButton {
          ferryTheme: root.theme
          objectName: "addPhoneButton"
          text: root.setup.addingPhone ? "Cancel adding" : "Add another iPhone"
          visible: root.setup.configured
          enabled: !root.setup.changingPhone
          onClicked: root.setup.addingPhone ? root.setup.cancelAddPhone()
                                            : root.setup.beginAddPhone()
        }
```

In the same file, the pairing controls are hidden once a phone is saved. Change `visible: !root.setup.configured` to `visible: !root.setup.configured || root.setup.addingPhone` in the five controls that pair a phone: the scan button, `pairingDeviceCombo`, `compatibilityMode`, `explicitPairing` and the pair button.

- [ ] **Step 8: Add the add-phone mode to the setup controller**

In `data/quickshell/SetupController.qml`, add this property directly after `property var pendingReplacement: null`:

```qml
  // Pairing a second phone: the saved phone stays paired and configured.
  property bool addingPhone: false
```

Add these two functions directly after `loadDevices(scan)`:

```qml
  function beginAddPhone() {
    if (changingPhone || activating) return
    addingPhone = true
    pairingStatus = "Select the other iPhone, then pair. The saved phone stays paired."
    loadCompatibility(adapterName)
  }

  function cancelAddPhone() {
    if (changingPhone) return
    addingPhone = false
    pairingStatus = ""
  }
```

In `requestPairing()`, add the add-mode branch directly after the `explicitPairing` push and before the `if (!device.paired && targetSaved)` branch:

```qml
    if (addingPhone) {
      command.push("--add")
      beginPairing(command, adapter)
      return
    }
```

In `finish()`, replace the `kind === "pair"` branch so an added phone does not become the saved one:

```qml
      } else if (kind === "pair") {
        if (data.ok !== true || !data.device || !data.device.mac) throw new Error("Invalid pairing result")
        if (addingPhone) {
          addingPhone = false
          pairingIssueReport = String(data.quirks_report || data.report_path || "")
          pairingStatus = "Added " + String(data.device.name || data.device.mac)
            + ". Enable Show Message Notifications and Sync Contacts on that iPhone."
          loadDevices(false)
          reloadRequested()
        } else {
          configured = true
          targetSaved = true
          targetBonded = true
          bondStateKnown = true
          configuredMac = String(data.device.mac)
          configuredAdapter = data.device.adapter_path
            ? String(data.device.adapter_path).split("/").pop() : active.context.adapter
          ancsEnabled = data.ancs_enabled !== false
          pairingIssueReport = String(data.quirks_report || data.report_path || "")
          pairingStatus = "Paired. Enable Show Message Notifications and Sync Contacts on the iPhone."
          loadDevices(false)
          reloadRequested()
        }
      } else if (kind === "forget") {
```

- [ ] **Step 9: Check the QML parses**

```bash
/usr/lib/qt6/bin/qmllint data/quickshell/QuickshellThreadPreview.qml data/quickshell/PhoneSettingsPage.qml data/quickshell/SetupController.qml data/quickshell/shell.qml
echo "exit=$?"
```

Expected: exit code 0. The files already carry warnings (`block-scope-var-declaration` and `id-shadows-member` in `shell.qml`); a syntax error in a changed file makes qmllint exit non-zero and names the file and line. Fix the QML, not the linter.

- [ ] **Step 10: Run the bridge suite again**

```bash
.venv/bin/python -m pytest tests/test_quickshell_bridge.py tests/test_client_models.py -q
```

Expected: all pass.

- [ ] **Step 11: Commit**

```bash
git add src/blueferry/quickshell_bridge.py data/quickshell/QuickshellThreadPreview.qml data/quickshell/shell.qml data/quickshell/PhoneSettingsPage.qml data/quickshell/SetupController.qml tests/test_quickshell_bridge.py
git commit -m "feat(quickshell): add the phone filter and phone management"
```


### Task 16: Build, replace the installed BlueFerry, pair and verify on hardware

**Files:**
- No source file changes. This task builds the packages, replaces the installed BlueFerry in place and checks the result on real hardware.

**Interfaces:**
- Consumes: every earlier task. The daemon must idle with no phone configured, pair a phone without losing a saved one, and answer the new device methods; the terminal client and the Quickshell client must offer the phone filter and phone management.
- Produces: a running fork build on this machine, with Mike's iPhone paired and set as the default phone, and a written record of which hardware checks passed.

- [ ] **Step 1: Confirm the tree is committed**

```bash
cd /home/mike/Work/McoreD/blueferry
git status --short
git log --oneline b0ba743b..HEAD | cat
```

Expected: no unstaged or untracked source file. `build.sh` snapshots the Git index, so an uncommitted file is silently left out of the package. The plan file itself and `.venv/` may be untracked; `.venv/` is gitignored and `docs/superpowers/plans/` must be committed before this step.

- [ ] **Step 2: Run the checks the package build would run**

```bash
.venv/bin/ruff check .
.venv/bin/bandit -r src/blueferry -q
.venv/bin/mypy src/blueferry
```

Expected: all three clean. The package's `check()` runs the same three commands; fix a finding in the code, never by relaxing the tool.

- [ ] **Step 3: Run the full suite and compare it with the baseline**

```bash
.venv/bin/python -m pytest -n auto -q -p no:cacheprovider 2>&1 | tail -n 5
```

Expected: no failure beyond the pinned baseline of 48 failed and 98 errors, all in `tests/test_qt_*.py`, `tests/test_qml_presenters.py` and `tests/test_cli_photos.py::test_photos_recent_and_open`. The new tests from Tasks 2 to 15 add passes. A new failure anywhere else blocks the build.

- [ ] **Step 4: Build the packages**

```bash
./build.sh -- --nocheck
ls -1 packaging/arch/*.pkg.tar.zst
```

Expected: four packages in `packaging/arch/`: `blueferry-backend`, `blueferry-gtk`, `blueferry-qt` and `blueferry-quickshell`, all at version 0.9.1-1. `--nocheck` is required on this host: the package's `check()` runs `tests/test_qml_presenters.py`, which needs the `org.kde.kirigami` QML module that is not installed here. Steps 2 and 3 cover what `check()` would have verified.

- [ ] **Step 5: Stop the running daemon**

```bash
systemctl --user stop blueferry.service
systemctl --user show blueferry.service -p ActiveState
```

Expected: `ActiveState=inactive`. The Omarchy bar widget asks D-Bus to start the service again, which is harmless: the next start runs whatever is installed after Step 6.

- [ ] **Step 6: Replace the installed packages in place**

One privileged invocation installs both packages over the existing installation:

```bash
pkexec bash -c 'pacman -U --noconfirm /home/mike/Work/McoreD/blueferry/packaging/arch/blueferry-backend-*.pkg.tar.zst /home/mike/Work/McoreD/blueferry/packaging/arch/blueferry-quickshell-*.pkg.tar.zst'
pacman -Q blueferry-backend blueferry-quickshell
```

Expected: both packages reinstall at 0.9.1-1. The backend package ships an alpm hook that restarts Bluetooth, so every Bluetooth device disconnects for a moment; that is the package's own behaviour, not a fault.

- [ ] **Step 7: Start the daemon and prove it no longer restarts**

```bash
systemctl --user start blueferry.service
sleep 30
systemctl --user show blueferry.service -p ActiveState -p MainPID -p NRestarts
journalctl --user -u blueferry.service -n 60 --no-pager
```

Expected: `ActiveState=active`, one Main PID that is the same before and after the 30 seconds, and `NRestarts=0`. Before Task 1 the unit was started thousands of times a day. The journal must not contain "saved iPhone target was cleared; stopping daemon".

- [ ] **Step 8: Ask Mike to restart the Quickshell shell**

The bar widget owns its own `blueferry-quickshell-bridge` process, which keeps the old Python code until it restarts. Ask Mike to restart the Quickshell shell (or log out and back in). Do not kill the bridge process directly: the widget may not start it again.

```bash
pgrep -af blueferry-quickshell-bridge
```

Expected: a bridge process with a PID newer than the install.

- [ ] **Step 9: Pair Mike's iPhone and make it the default**

This step needs Mike at the phone: the iPhone must be in Bluetooth pairing mode and he has to confirm the passkey.

Find the phone:

```bash
bluetoothctl devices
blueferry pairing-devices-json --scan-seconds 24
```

Pair it. On an install with no phone configured, add mode makes the new phone the default (Task 4). Either use the Quickshell client's setup flow, or run this in a terminal where Mike can answer:

```bash
blueferry pairing-complete <MAC> --interactive-agent --add
```

Answer `yes` to the bind confirmation and confirm the passkey on the iPhone. Then check:

```bash
blueferry devices list
systemctl --user show blueferry.service -p ActiveState -p NRestarts
```

Expected: one phone, marked as the default, and a daemon that is still running with `NRestarts=0`. When a second phone is available, pair it the same way; if the second phone is not the one Mike wants as default, run `blueferry devices default <MAC>`.

- [ ] **Step 10: Check the clients**

```bash
blueferry-tui
/usr/bin/blueferry-quickshell
```

Expected in the terminal client: the phone filter above the conversation list offers the default phone, each other phone and all phones; another phone's conversations show its name; Settings has a Phones section with Make default, Remove and Add another iPhone. Expected in the Quickshell client: the same filter, the phone name in the conversation list and the Phones section. Close both again.

- [ ] **Step 11: Record the hardware checks from the spec**

Check each item and write the result down; an item that cannot be checked on this machine is recorded as not verified, never as passed.

1. iOS shows the MAP and PBAP toggles for a secondary phone while the default phone owns the ANCS solicitation advert. Needs a second iPhone.
2. Both phones stay connected at the same time: `blueferry devices list --json` shows `connected: true` for both.
3. A reply in a secondary phone's thread leaves from that phone: reply from the terminal client with the filter on that phone and check the iPhone's sent messages.
4. With no phone configured the daemon idles instead of restarting: already shown in Step 7.
5. The first pairing from the Quickshell setup flow works: Step 9 or the Quickshell client's own flow.
6. The GTK and Qt clients still work against the default phone. Neither is installed on this host, so this stays covered by the test suite only.

- [ ] **Step 12: Roll back if the fork misbehaves**

Build the base commit in a worktree and install it the same way:

```bash
repo=/home/mike/Work/McoreD/blueferry
common="$(git -C "$repo" rev-parse --git-common-dir)"
case "$common" in /*) ;; *) common="$repo/$common" ;; esac
grep -qxF '/worktrees/' "$common/info/exclude" || printf '\n/worktrees/\n' >> "$common/info/exclude"
git -C "$repo" worktree add "$repo/worktrees/upstream-base" b0ba743b
cd "$repo/worktrees/upstream-base" && ./build.sh -- --nocheck
systemctl --user stop blueferry.service
pkexec bash -c 'pacman -U --noconfirm /home/mike/Work/McoreD/blueferry/worktrees/upstream-base/packaging/arch/blueferry-backend-*.pkg.tar.zst /home/mike/Work/McoreD/blueferry/worktrees/upstream-base/packaging/arch/blueferry-quickshell-*.pkg.tar.zst'
systemctl --user start blueferry.service
```

Then remove the worktree once the rollback is confirmed:

```bash
repo=/home/mike/Work/McoreD/blueferry
git -C "$repo" worktree remove "$repo/worktrees/upstream-base"
git -C "$repo" worktree prune
rmdir "$repo/worktrees" 2>/dev/null || true
```

- [ ] **Step 13: No commit**

This task changes no source file. If a hardware check finds a defect, add a task for the fix, implement it with a test, commit it, and repeat from Step 1.









