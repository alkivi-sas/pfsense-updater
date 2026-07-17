"""Command line interface."""

import logging
from typing import List, Optional

import typer

from .config import load_inventory, Settings
from .orchestrator import UpgradeOrchestrator
from .upgrade import PfsenseUpgrader

app = typer.Typer(help="Drive pfSense upgrades over SSH.")


def _setup(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
    )


@app.command()
def check(
    inventory: str = typer.Option(..., "--inventory", help="Path to the YAML inventory"),
    firewall: Optional[List[str]] = typer.Option(None, "--firewall", help="Limit to these firewalls"),
    verbose: bool = typer.Option(False, "--verbose"),
) -> None:
    """Report which firewalls have an upgrade pending. Read-only."""
    _setup(verbose)
    settings = Settings.from_env()
    firewalls = load_inventory(inventory)
    targets = firewall or list(firewalls)

    for name in targets:
        upgrader = PfsenseUpgrader(firewalls[name], settings, dry=True)
        if upgrader.check_upgrade_availability():
            typer.echo(f"{name}: upgrade available -> {upgrader.upgrade_version}")
        else:
            typer.echo(f"{name}: up to date (or unreachable, see logs)")


@app.command()
def prepare(
    inventory: str = typer.Option(..., "--inventory", help="Path to the YAML inventory"),
    firewall: Optional[List[str]] = typer.Option(None, "--firewall", help="Limit to these firewalls"),
    verbose: bool = typer.Option(False, "--verbose"),
) -> None:
    """Pre-stage an upgrade: GC boot environments, pin train, fetch packages."""
    _setup(verbose)
    settings = Settings.from_env()
    firewalls = load_inventory(inventory)
    targets = firewall or list(firewalls)

    for name in targets:
        orchestrator = UpgradeOrchestrator(firewalls[name], settings, dry=False)
        ok = orchestrator.prepare()
        typer.echo(f"{name}: {'prepared' if ok else 'FAILED'}")


@app.command()
def upgrade(
    inventory: str = typer.Option(..., "--inventory", help="Path to the YAML inventory"),
    firewall: List[str] = typer.Option(..., "--firewall", help="Firewall(s) to upgrade"),
    no_dry: bool = typer.Option(False, "--no-dry", help="Actually perform the upgrade"),
    verbose: bool = typer.Option(False, "--verbose"),
) -> None:
    """Run the full upgrade sequence. Reboots the firewall unless --no-dry is absent."""
    _setup(verbose)
    settings = Settings.from_env()
    firewalls = load_inventory(inventory)

    for name in firewall:
        orchestrator = UpgradeOrchestrator(firewalls[name], settings, dry=not no_dry)
        ok = orchestrator.run()
        typer.echo(f"{name}: {'upgraded' if ok else 'not upgraded'}")


if __name__ == "__main__":
    app()
