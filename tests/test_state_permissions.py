"""Private message and contact state remains owner-only."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from blueferry import config
from blueferry.history import read_events
from blueferry.sinks.sqlite import SqliteSink


@pytest.fixture
def state_paths(tmp_path, monkeypatch):
    state_dir = tmp_path / "blueferry"
    events = state_dir / "events.sqlite"
    contacts = state_dir / "contacts.sqlite"
    monkeypatch.setattr(config, "STATE_DIR", state_dir)
    monkeypatch.setattr(config, "EVENTS_DB", events)
    monkeypatch.setattr(config, "CONTACTS_DB", contacts)
    return state_dir, events


def _mode(path):
    return path.stat().st_mode & 0o777


def test_state_dir_is_owner_only(state_paths) -> None:
    state_dir, _events = state_paths
    config.ensure_dirs()
    assert _mode(state_dir) == 0o700


def test_existing_world_readable_state_is_repaired(state_paths) -> None:
    state_dir, events = state_paths
    state_dir.mkdir(parents=True)
    state_dir.chmod(0o755)
    events.write_text("{}\n")
    events.chmod(0o644)

    config.ensure_dirs()

    assert _mode(state_dir) == 0o700
    assert _mode(events) == 0o600


def test_open_state_file_creates_owner_only_file(state_paths) -> None:
    _state_dir, events = state_paths
    config.ensure_dirs()
    with config.open_state_file(events, "a") as stream:
        stream.write("{}\n")
    assert _mode(events) == 0o600


def test_sqlite_sink_preserves_private_message_content(state_paths) -> None:
    _state_dir, events = state_paths
    sink = SqliteSink(path=events)
    sink._append({"kind": "sms_received", "body": "private"})

    assert _mode(events) == 0o600
    assert read_events(path=events)[0]["body"] == "private"


def test_sqlite_sink_refuses_non_messages_ancs_content(state_paths) -> None:
    _state_dir, events = state_paths
    sink = SqliteSink(path=events)
    event = SimpleNamespace(
        app_id="com.example.Private",
        correlation_dict=lambda: {"body": "must not be called"},
    )

    sink.handle_ancs(event)

    assert read_events(path=events) == []


def test_symlinked_state_directory_is_rejected(tmp_path, monkeypatch) -> None:
    target = tmp_path / "shared"
    target.mkdir()
    state_dir = tmp_path / "blueferry"
    state_dir.symlink_to(target, target_is_directory=True)
    monkeypatch.setattr(config, "STATE_DIR", state_dir)
    monkeypatch.setattr(config, "EVENTS_DB", state_dir / "events.sqlite")
    monkeypatch.setattr(config, "CONTACTS_DB", state_dir / "contacts.sqlite")

    with pytest.raises(PermissionError, match="symlink"):
        config.ensure_dirs()


_PROFILE_ID = "11111111-1111-4111-8111-111111111111"
_SECOND_ID = "22222222-2222-4222-8222-222222222222"


def test_phone_state_directory_is_owner_only(isolated_state):
    directory = config.ensure_phone_dirs(_PROFILE_ID)

    assert directory == config.STATE_DIR / "phones" / _PROFILE_ID
    assert _mode(config.STATE_DIR) == 0o700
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


_SECONDARY_ID = "44444444-4444-4444-8444-444444444444"


@pytest.fixture
def loose_umask():
    """The common desktop umask, under which a plain mkdir gives 0755."""
    import os

    previous = os.umask(0o022)
    try:
        yield
    finally:
        os.umask(previous)


@pytest.mark.parametrize("store", ["events", "contacts", "calls"])
def test_a_store_opened_first_creates_its_phone_directory_owner_only(
    isolated_state, loose_umask, store,
):
    """A secondary phone never goes through the legacy migration."""
    from blueferry import history
    from blueferry.call_history_repository import CallHistoryRepository
    from blueferry.contact_repository import ContactRepository

    if store == "events":
        history.append_event({"kind": "sms_received", "body": "hi"},
                             path=config.phone_events_db(_SECONDARY_ID))
    elif store == "contacts":
        ContactRepository(path=config.phone_contacts_db(_SECONDARY_ID)).clear()
    else:
        CallHistoryRepository(None, path=config.phone_calls_db(_SECONDARY_ID))._open().close()

    directory = config.phone_state_dir(_SECONDARY_ID)
    assert _mode(config.STATE_DIR) == 0o700
    assert _mode(directory.parent) == 0o700
    assert _mode(directory) == 0o700


def test_the_daemon_secures_every_phones_directory_before_its_stores_open(
    make_daemon, monkeypatch, loose_umask,
):
    from blueferry import daemon as daemon_mod
    from blueferry import devices

    default_id = "11111111-1111-4111-8111-111111111111"
    entries = (
        devices.DeviceEntry("02:00:00:00:00:01", default_id, "hci0", True),
        devices.DeviceEntry("02:00:00:00:00:02", _SECONDARY_ID, "hci0", False),
    )
    monkeypatch.setattr(daemon_mod.devices, "load_registry", lambda: entries)
    secured = []
    real = config.ensure_phone_dirs
    monkeypatch.setattr(
        daemon_mod.config, "ensure_phone_dirs",
        lambda profile_id: secured.append(profile_id) or real(profile_id),
    )
    link_class = daemon_mod.DeviceLink

    def link(host, entry):
        assert entry.profile_id in secured, "a store opened before its directory was secured"
        return link_class(host, entry)

    monkeypatch.setattr(daemon_mod, "DeviceLink", link)

    make_daemon()

    assert _SECONDARY_ID in secured
    assert _mode(config.phone_state_dir(_SECONDARY_ID)) == 0o700
