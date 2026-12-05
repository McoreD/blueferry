"""Every store can be pointed at one phone's directory."""
from __future__ import annotations

import inspect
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
