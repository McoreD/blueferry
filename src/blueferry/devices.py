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
from pathlib import Path  # noqa: F401

from blueferry import config
from blueferry.private_files import (  # noqa: F401
    atomic_write_private_text,
    private_file_lock,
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
