"""`blueferry devices`: list, adopt, remove and promote the registered phones."""
from __future__ import annotations

import json

import typer

from blueferry import config, devices
from blueferry.audio_activity import audio_activity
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
        devices.check_removable(entry)
    except devices.RegistryError as error:
        _fail(str(error))
        return
    removed: tuple[object, ...] = ()
    try:
        # The same lock forget_device() holds, so a pairing helper or the
        # daemon cannot race this over the phone's audio rule.
        with audio_activity():
            pair_setup.stop_user_service()
            try:
                current = devices.find_entry(devices.load_registry(), entry.mac)
                if current is None or not devices.same_phone(current, entry):
                    # Changed since the first read: the bond and the folder
                    # may belong to another phone now.
                    raise devices.RegistryError(
                        "that phone changed while it was being removed; try again"
                    )
                pair_setup.remove_bond(
                    entry.mac, adapter=entry.adapter, clear_audio=entry.default,
                )
                # Erases only what the entry removed under the registry lock owns.
                removed = devices.remove_device_and_storage(entry)
            finally:
                # Never leave BlueFerry stopped, whatever failed above.
                _restart()
    except (devices.RegistryError, PairingError, OSError) as error:
        _fail(str(error))
        return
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
