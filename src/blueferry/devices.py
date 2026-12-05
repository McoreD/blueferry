"""The device registry: the default phone and the other phones in local.env.

`local.env` stays the only configuration file. The default phone keeps the
keys it always had; `BLUEFERRY_EXTRA_DEVICES` holds a JSON array of the other
phones as objects with `mac`, `profile_id` and `adapter`.
"""
from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from blueferry import config
from blueferry.private_files import (
    atomic_write_private_text,
    private_file_lock,
    read_private_text,
)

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


def _extra_items(raw: object) -> tuple[list[object], bool]:
    """The saved extra phones, and whether all of them could be read."""
    text = str(raw or "").strip()
    if not text:
        return [], True
    try:
        parsed = json.loads(text)
    except ValueError:
        log.warning("ignoring %s: it is not valid JSON", EXTRA_DEVICES_KEY)
        return [], False
    if not isinstance(parsed, list):
        log.warning("ignoring %s: it is not a JSON array", EXTRA_DEVICES_KEY)
        return [], False
    return parsed[:MAX_EXTRA_DEVICES], len(parsed) <= MAX_EXTRA_DEVICES


def parse_registry(
    values: Mapping[str, str], *, default_profile_id: str | None = None,
) -> tuple[DeviceEntry, ...]:
    """Build the ordered registry from one `local.env` mapping.

    The default phone comes first and every other phone follows in the order
    it was saved. An entry with an invalid MAC, adapter or profile id is
    ignored and logged, and a MAC or a profile id may appear only once (the
    first one is kept). With no usable default the first remaining phone
    answers as the default.
    """
    return _parse(values, default_profile_id)[0]


def _parse_for_update(values: Mapping[str, str]) -> tuple[DeviceEntry, ...]:
    """The registry a writer may save back, or a refusal.

    Saving rewrites the other phones from the parsed entries, so any phone
    the parser had to ignore would be erased by the write.
    """
    entries, complete = _parse(values, None)
    if not complete:
        raise RegistryError(
            f"the saved phone list ({EXTRA_DEVICES_KEY} in local.env) could not be "
            "read in full; fix or remove it by hand, then try again"
        )
    return entries


def _parse(
    values: Mapping[str, str], default_profile_id: str | None,
) -> tuple[tuple[DeviceEntry, ...], bool]:
    entries: list[DeviceEntry] = []
    seen: set[str] = set()
    # A profile id names a phone's directory; two phones must never share one.
    seen_ids: set[str] = set()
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
        if profile_id:
            seen_ids.add(profile_id)
    elif default_mac:
        log.warning("ignoring the saved phone: its MAC or adapter is invalid")
    items, complete = _extra_items(values.get(EXTRA_DEVICES_KEY, ""))
    for item in items:
        entry = _entry(item)
        if entry is None or entry.mac in seen or entry.profile_id in seen_ids:
            log.warning("ignoring an invalid or duplicate phone entry")
            complete = False
            continue
        seen.add(entry.mac)
        seen_ids.add(entry.profile_id)
        entries.append(entry)
    if entries and not entries[0].default:
        log.warning("no valid default phone is saved; the first phone answers as the default")
        entries[0] = replace(entries[0], default=True)
    return tuple(entries), complete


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


def read_values_for_update(target: Path) -> dict[str, str]:
    """Read `local.env` before rewriting it, refusing an unreadable file.

    `config.read_local_env` answers an empty mapping on any error. A writer
    that trusted that answer would replace every saved phone, so only a
    missing file counts as empty here.
    """
    try:
        read_private_text(target, maximum_bytes=config.MAX_CONFIG_FILE_BYTES)
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError, ValueError) as error:
        raise RegistryError(f"could not read the device registry: {error}") from error
    return config.read_local_env(target)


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
            values = read_values_for_update(target)
            entries = list(_parse_for_update(values))
            if any(entry.mac == normalized for entry in entries):
                raise RegistryError("that phone is already registered")
            if len(entries) > MAX_EXTRA_DEVICES:
                # The parser keeps only this many extras; one more would vanish.
                raise RegistryError("too many phones are registered")
            entries.append(DeviceEntry(normalized, profile_id or str(uuid.uuid4()), adapter, False))
            saved = _save(target, values, entries)
    except RegistryError:
        raise
    except (OSError, ValueError) as error:
        raise RegistryError(f"could not save the device registry: {error}") from error
    return saved[-1]


NO_PROFILE_ID_TO_REMOVE = (
    "this phone has no profile id yet, so its stored data could not be erased; "
    "restart BlueFerry and try again"
)


def check_removable(entry: DeviceEntry) -> None:
    """Refuse a phone whose stored data a removal could not erase.

    A phone without a profile id keeps the legacy files, which belong to
    whichever phone is the default; removing it would leave its messages,
    contacts and calls behind.
    """
    if not entry.profile_id:
        raise RegistryError(NO_PROFILE_ID_TO_REMOVE)


def same_phone(first: DeviceEntry, second: DeviceEntry) -> bool:
    """Whether two entries name the same phone, profile id and adapter."""
    return (first.mac, first.profile_id, first.adapter) == (
        second.mac, second.profile_id, second.adapter,
    )


def _remove_locked(
    target: Path, identifier: str, expected: DeviceEntry | None,
) -> DeviceEntry:
    """Drop one phone from `target`; the caller holds the registry lock."""
    values = read_values_for_update(target)
    entries = list(_parse_for_update(values))
    removed = find_entry(entries, identifier)
    if removed is None:
        raise RegistryError("no such phone")
    check_removable(removed)
    if expected is not None and not same_phone(removed, expected):
        raise RegistryError("that phone changed while it was being removed; try again")
    remaining = [entry for entry in entries if entry is not removed]
    if any(entry.profile_id == removed.profile_id for entry in remaining):
        raise RegistryError("another phone uses the same profile id")
    _save(target, values, remaining)
    return removed


def remove_device(identifier: str, *, path: Path | None = None) -> DeviceEntry:
    """Drop one phone and return it; a removed default promotes the next phone."""
    target = path or config.LOCAL_ENV_PATH
    try:
        with private_file_lock(target):
            removed = _remove_locked(target, identifier, None)
    except RegistryError:
        raise
    except (OSError, ValueError) as error:
        raise RegistryError(f"could not save the device registry: {error}") from error
    return removed


def remove_device_and_storage(
    expected: DeviceEntry, *, path: Path | None = None,
) -> tuple[Path, ...]:
    """Drop `expected` from the registry and erase its stored data.

    Both happen under the registry lock, and only while the saved entry for
    that MAC still has the same profile id and adapter and no other phone
    names that profile id, so a changed or damaged `local.env` can never
    erase another phone's data. Returns the paths that were erased; a
    failure to erase raises the original `OSError` after the entry is gone.
    """
    target = path or config.LOCAL_ENV_PATH
    erased: tuple[Path, ...] = ()
    erase_error: OSError | None = None
    try:
        with private_file_lock(target):
            removed = _remove_locked(target, expected.mac, expected)
            try:
                erased = config.delete_phone_storage(removed.profile_id)
            except OSError as error:
                erase_error = error
    except RegistryError:
        raise
    except (OSError, ValueError) as error:
        raise RegistryError(f"could not save the device registry: {error}") from error
    if erase_error is not None:
        raise erase_error
    return erased


def set_default_device(identifier: str, *, path: Path | None = None) -> DeviceEntry:
    """Make one phone the default; every phone keeps its profile id and store."""
    target = path or config.LOCAL_ENV_PATH
    try:
        with private_file_lock(target):
            values = read_values_for_update(target)
            entries = list(_parse_for_update(values))
            chosen = find_entry(entries, identifier)
            if chosen is None:
                raise RegistryError("no such phone")
            if chosen.default:
                return chosen
            if not entries[0].profile_id:
                # A demoted phone is saved by profile id; without one the
                # parser would drop it on the next read.
                raise RegistryError(
                    "the default phone has no profile id yet; restart BlueFerry and try again"
                )
            saved = _save(target, values, [chosen, *(e for e in entries if e is not chosen)])
    except RegistryError:
        raise
    except (OSError, ValueError) as error:
        raise RegistryError(f"could not save the device registry: {error}") from error
    return saved[0]
