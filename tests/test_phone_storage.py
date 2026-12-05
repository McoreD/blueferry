"""Every store can be pointed at one phone's directory."""
from __future__ import annotations

import inspect
import os
from types import SimpleNamespace

import pytest

from blueferry import config, history
from blueferry.contact_repository import ContactRepository
from blueferry.contact_sync import ContactSync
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
    # Checked before the legacy count below, which creates an empty file.
    assert not config.EVENTS_DB.exists()
    assert history.history_count() == 0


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


def test_contact_sync_pulls_into_the_named_phone(phone):
    storage = StorageSecurity(
        settings=SettingsStore(config.phone_settings_json(_ID)), key_provider=_Wallet(),
    )
    path = config.phone_contacts_db(_ID)
    contacts = ContactsResolver(storage=storage, path=path)
    jobs, paths = [], []

    def pull(_sessions, *, storage, path=None):
        paths.append(path)
        return ContactRepository(storage, path=path).replace(
            [("Test Contact", ["15550000001"], [])],
        )

    sync = ContactSync(
        sessions=SimpleNamespace(map=object(), pbap=object(), report_error=lambda _e: None),
        storage=storage,
        contacts=contacts,
        submit=lambda operation, **handlers: jobs.append((operation, handlers)),
        on_refreshed=lambda: None,
        pull=pull,
        schedule=lambda *_args: 1,
        cancel=lambda _source: None,
        path=path,
    )
    try:
        sync.sync()
        operation, handlers = jobs.pop(0)
        handlers["on_success"](operation())

        assert paths == [path]
        assert contacts.resolve("+15550000001") == "Test Contact"
        assert not config.CONTACTS_DB.exists()
    finally:
        storage.close()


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


def _sidecar(path, suffix):
    return path.with_name(path.name + suffix)


def test_migration_moves_a_hot_journal_with_its_database(isolated_state):
    config.ensure_dirs()
    config.CONTACTS_DB.write_text("legacy", encoding="utf-8")
    _sidecar(config.CONTACTS_DB, "-journal").write_text("journal", encoding="utf-8")

    config.migrate_legacy_storage(_ID)

    target = config.phone_contacts_db(_ID)
    assert target.read_text(encoding="utf-8") == "legacy"
    assert _sidecar(target, "-journal").read_text(encoding="utf-8") == "journal"
    assert not _sidecar(config.CONTACTS_DB, "-journal").exists()
    assert target.stat().st_mode & 0o777 == config.STATE_FILE_MODE


def test_migration_keeps_a_store_whole_when_a_target_sidecar_exists(isolated_state):
    config.ensure_dirs()
    config.EVENTS_DB.write_text("legacy", encoding="utf-8")
    _sidecar(config.EVENTS_DB, "-journal").write_text("legacy journal", encoding="utf-8")
    target = config.phone_events_db(_ID)
    target.parent.mkdir(parents=True, exist_ok=True)
    # A stray journal next to no database must never meet the legacy file.
    _sidecar(target, "-journal").write_text("stray", encoding="utf-8")

    assert config.migrate_legacy_storage(_ID) == ()
    assert config.EVENTS_DB.read_text(encoding="utf-8") == "legacy"
    assert _sidecar(config.EVENTS_DB, "-journal").exists()
    assert not target.exists()
    assert _sidecar(target, "-journal").read_text(encoding="utf-8") == "stray"


def test_migration_keeps_both_files_and_logs_after_a_legacy_run(isolated_state, caplog):
    """A run without a profile id writes the legacy file again; nothing is lost."""
    config.ensure_dirs()
    config.EVENTS_DB.write_text("first", encoding="utf-8")
    assert config.migrate_legacy_storage("") == ()
    assert config.migrate_legacy_storage(_ID) == (config.phone_events_db(_ID),)
    # One later run could not take the local.env lock and used the legacy path.
    config.EVENTS_DB.write_text("written by a legacy run", encoding="utf-8")

    with caplog.at_level("WARNING", logger="blueferry.config"):
        assert config.migrate_legacy_storage(_ID) == ()

    assert config.phone_events_db(_ID).read_text(encoding="utf-8") == "first"
    assert config.EVENTS_DB.read_text(encoding="utf-8") == "written by a legacy run"
    assert "events.sqlite" in caplog.text


def test_migration_finishes_an_interrupted_move(isolated_state):
    config.ensure_dirs()
    config.EVENTS_DB.write_text("legacy", encoding="utf-8")
    _sidecar(config.EVENTS_DB, "-journal").write_text("journal", encoding="utf-8")
    target = config.ensure_phone_dirs(_ID) / config.EVENTS_DB.name
    # The previous run linked the database and stopped before the journal.
    os.link(config.EVENTS_DB, target)

    moved = config.migrate_legacy_storage(_ID)

    assert set(moved) == {target, _sidecar(target, "-journal")}
    assert target.read_text(encoding="utf-8") == "legacy"
    assert _sidecar(target, "-journal").read_text(encoding="utf-8") == "journal"
    assert not config.EVENTS_DB.exists()
    assert not _sidecar(config.EVENTS_DB, "-journal").exists()


def test_migration_leaves_a_symlinked_legacy_store(isolated_state, tmp_path):
    config.ensure_dirs()
    elsewhere = tmp_path / "elsewhere.sqlite"
    elsewhere.write_text("not ours", encoding="utf-8")
    config.EVENTS_DB.symlink_to(elsewhere)

    assert config.migrate_legacy_storage(_ID) == ()
    assert config.EVENTS_DB.is_symlink()
    assert not config.phone_events_db(_ID).exists()


def test_migration_keeps_the_legacy_store_when_a_link_fails(isolated_state, monkeypatch):
    config.ensure_dirs()
    config.EVENTS_DB.write_text("legacy", encoding="utf-8")
    _sidecar(config.EVENTS_DB, "-journal").write_text("journal", encoding="utf-8")
    real_link = os.link

    def link(source, destination, **kwargs):
        if str(destination).endswith("-journal"):
            raise OSError(1, "hard links are not supported")
        return real_link(source, destination, **kwargs)

    monkeypatch.setattr(config.os, "link", link)

    assert config.migrate_legacy_storage(_ID) == ()
    assert config.EVENTS_DB.read_text(encoding="utf-8") == "legacy"
    assert _sidecar(config.EVENTS_DB, "-journal").exists()
    assert not config.phone_events_db(_ID).exists()


_SECOND = "33333333-3333-4333-8333-333333333333"


def test_migration_never_moves_a_removed_phones_leftovers_to_the_next_default(isolated_state):
    """Legacy files belong to the phone of the first start, not to a later default."""
    config.ensure_dirs()
    config.EVENTS_DB.write_text("first phone's messages", encoding="utf-8")
    config.CALLS_DB.write_text("first phone's calls", encoding="utf-8")
    # The first phone already had a call history, so the legacy one stays.
    config.ensure_phone_dirs(_ID)
    config.phone_calls_db(_ID).write_text("newer", encoding="utf-8")
    assert config.migrate_legacy_storage(_ID) == (config.phone_events_db(_ID),)
    # A second phone was added, then the first one removed.
    config.ensure_phone_dirs(_SECOND)
    config.phone_events_db(_SECOND).write_text("second phone", encoding="utf-8")
    config.delete_phone_storage(_ID)

    assert config.migrate_legacy_storage(_SECOND) == ()
    assert config.CALLS_DB.read_text(encoding="utf-8") == "first phone's calls"
    assert not config.phone_calls_db(_SECOND).exists()


def test_migration_skips_an_install_that_already_has_another_phone(isolated_state):
    """Without a record of the first start, another phone's folder means it is over."""
    config.ensure_dirs()
    config.CALLS_DB.write_text("someone's calls", encoding="utf-8")
    config.ensure_phone_dirs(_SECOND)

    assert config.migrate_legacy_storage(_ID) == ()
    assert config.CALLS_DB.read_text(encoding="utf-8") == "someone's calls"
    assert not config.phone_calls_db(_ID).exists()


def test_migration_finishes_an_interrupted_move_after_a_phone_was_added(isolated_state):
    config.ensure_dirs()
    config.EVENTS_DB.write_text("legacy", encoding="utf-8")
    config.CALLS_DB.write_text("legacy calls", encoding="utf-8")
    real_link = os.link

    def stop_at_calls(source, destination, **kwargs):
        if str(destination).endswith("calls.sqlite"):
            raise OSError(5, "interrupted")
        return real_link(source, destination, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(config.os, "link", stop_at_calls)
        assert config.migrate_legacy_storage(_ID) == (config.phone_events_db(_ID),)
    assert config.CALLS_DB.exists()
    # A second phone's folder appears before the next start.
    config.ensure_phone_dirs(_SECOND)

    assert config.migrate_legacy_storage(_ID) == (config.phone_calls_db(_ID),)
    assert config.phone_calls_db(_ID).read_text(encoding="utf-8") == "legacy calls"
    assert not config.CALLS_DB.exists()
