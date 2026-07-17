"""Upgrade orchestration.

The state machine that drives one firewall from "running an old release" to
"running the wanted release, rebooted and reachable".

The internal version notifies a ticketing system and a chat channel at each
step. Those are business concerns, so here they are reduced to a hook object
that does nothing by default.
"""

import logging
import time
from typing import Optional

from .cache import Cache, build_cache
from .config import Firewall, Settings
from .upgrade import PfsenseUpgrader

logger = logging.getLogger(__name__)

PREPARE_CACHE_TTL = 7 * 24 * 3600


class UpgradeHooks:
    """Notification points. Override to plug in a ticketing system or chat."""

    def on_message(self, firewall: str, message: str) -> None:
        """Called at every step with a human-readable progress message."""

    def on_start(self, firewall: str) -> None:
        """Called once when an upgrade campaign starts on a firewall."""

    def on_success(self, firewall: str, version: Optional[str]) -> None:
        """Called once when a firewall has been upgraded and is back up."""


class UpgradeOrchestrator:
    def __init__(
        self,
        firewall: Firewall,
        settings: Settings,
        dry: bool = True,
        hooks: Optional[UpgradeHooks] = None,
        cache: Optional[Cache] = None,
    ) -> None:
        self.firewall = firewall
        self.settings = settings
        self.dry = dry
        self.hooks = hooks or UpgradeHooks()
        self.cache = cache if cache is not None else build_cache(settings.redis_url)
        self.upgrader = PfsenseUpgrader(firewall, settings, dry=dry)

    def _say(self, message: str) -> None:
        logger.info("[%s] %s", self.firewall.name, message)
        self.hooks.on_message(self.firewall.name, message)

    def prepare(self) -> bool:
        """Everything that can be done ahead of the maintenance window.

        Guarded as a whole: re-running within the TTL is a no-op, so a campaign
        can be prepared over several passes without re-fetching packages.
        """
        redis_key = f"prepare-upgrade-{self.firewall.name}"
        cache = self.cache.get(redis_key)
        if cache is not None:
            self._say(f"Already prepared: {cache}")
            return True

        steps = [
            ("Cleaning boot environnements", self.upgrader.clean_boot_environnements),
            ("Updating trains", self.upgrader.update_trains),
            ("Checking upgrade availability", self.upgrader.check_upgrade_availability),
            ("Fetching new packages", self.upgrader.fetch_all_new_packages),
        ]
        for section, step in steps:
            self._say(section)
            if not step():
                logger.warning("[%s] Unable to %s", self.firewall.name, section)
                return False
            self._say(f"{section} OK")

        self.cache.set(
            redis_key,
            {"date": time.strftime("%Y-%m-%d %H:%M:%S")},
            ttl=PREPARE_CACHE_TTL,
        )
        return True

    def run(self) -> bool:
        """Full upgrade sequence for one firewall."""
        self.hooks.on_start(self.firewall.name)

        self._say("Waiting for telnet to be OK")
        if not self.upgrader.wait_for_ping():
            self._say("Unable to contact firewall")
            return False

        self._say("Cleaning boot_environnements")
        if self.dry:
            logger.info("[%s] DRY: skipping clean_boot_environnements", self.firewall.name)
        elif not self.upgrader.clean_boot_environnements():
            self._say("Unable to clean boot environnements")
            return False

        self._say("Changing wanted version")
        if self.dry:
            logger.info("[%s] DRY: skipping update_trains", self.firewall.name)
        elif not self.upgrader.update_trains():
            self._say("Unable to update_trains")
            return False

        self._say("Checking upgrade availability")
        if not self.upgrader.check_upgrade_availability():
            self._say("No upgrade available")
            return False

        version = self.upgrader.upgrade_version
        self._say(f"Upgrade {version} available, launching it")

        if self.dry:
            logger.info("[%s] DRY: skipping launch_upgrade", self.firewall.name)
            return True

        if not self.upgrader.launch_upgrade():
            self._say("No result for upgrade ? Stopping here")
            return False

        self._say("Upgrade command went OK, waiting for reboot to start")
        self.upgrader.wait_for_reboot()

        self._say("Reboot started, waiting for connection to be up again !")
        if not self.upgrader.wait_for_ping():
            self._say("Reboot did not occur")
            return False

        self._say(f"Upgrade completed, firewall now at version={version}")
        self.hooks.on_success(self.firewall.name, version)

        if self.upgrader.has_wireguard():
            self._say("Wireguard detected, forcing re-installation")
            self.upgrader.bootstrap_wireguard()

        return True
