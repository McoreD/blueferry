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
    assert [entry.mac for entry in devices.load_registry()] == ["02:00:00:00:00:01"]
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


def test_remove_restarts_the_service_when_the_bond_cannot_be_removed(calls, monkeypatch):
    from blueferry.errors import PairingError

    def refuse(mac, **_kwargs):
        calls.append(f"bond:{mac}")
        raise PairingError("BlueZ refused")

    monkeypatch.setattr(pair_setup, "remove_bond", refuse)

    result = CliRunner().invoke(cli.app, ["devices", "remove", "02:00:00:00:00:02"])

    assert result.exit_code == 2
    assert calls == ["stop", "bond:02:00:00:00:00:02", "restart"]
    assert [e.mac for e in devices.load_registry()] == [
        "02:00:00:00:00:01", "02:00:00:00:00:02",
    ]


def test_remove_refuses_a_phone_without_a_profile_id(calls, monkeypatch):
    """Its stores are the legacy files; removing it would leave them behind."""
    config.LOCAL_ENV_PATH.write_text(
        "BLUEFERRY_MAC=02:00:00:00:00:01\nBLUEFERRY_ADAPTER=hci0\n", encoding="utf-8",
    )
    # The local.env lock was busy, so no profile id could be saved yet.
    monkeypatch.setattr(config, "current_profile_id", lambda _mac: None)
    before = config.LOCAL_ENV_PATH.read_text(encoding="utf-8")

    result = CliRunner().invoke(cli.app, ["devices", "remove", "02:00:00:00:00:01"])

    assert result.exit_code == 2
    assert "no profile id" in result.output
    assert calls == []
    assert config.LOCAL_ENV_PATH.read_text(encoding="utf-8") == before


def test_remove_keeps_everything_when_the_phone_changed_meanwhile(calls, monkeypatch):
    """local.env changed between the first read and the removal."""
    third = "33333333-3333-4333-8333-333333333333"
    for profile_id in (_SECOND_ID, third):
        config.ensure_phone_dirs(profile_id)

    def stop_and_change():
        calls.append("stop")
        text = config.LOCAL_ENV_PATH.read_text(encoding="utf-8")
        config.LOCAL_ENV_PATH.write_text(text.replace(_SECOND_ID, third), encoding="utf-8")

    monkeypatch.setattr(pair_setup, "stop_user_service", stop_and_change)

    result = CliRunner().invoke(cli.app, ["devices", "remove", "02:00:00:00:00:02"])

    assert result.exit_code == 2
    assert "changed" in result.output
    assert calls == ["stop", "restart"]
    assert [(e.mac, e.profile_id) for e in devices.load_registry()] == [
        ("02:00:00:00:00:01", _DEFAULT_ID), ("02:00:00:00:00:02", third),
    ]
    assert config.phone_state_dir(_SECOND_ID).exists()
    assert config.phone_state_dir(third).exists()
