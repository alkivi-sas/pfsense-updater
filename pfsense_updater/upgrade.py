"""Upgrade primitives.

Each method maps to one remote operation and returns a boolean telling whether
it succeeded, so the orchestrator can decide whether to carry on. State is read
back from stdout, since there is nothing else to read it from.
"""

import json
import logging
import re
import time
from typing import List, Optional, Union

from .config import Firewall, Settings
from .ssh import SSHResult, SSHTransport

logger = logging.getLogger(__name__)

# Deployed out of band on each firewall (see README, "External dependency").
BOOTENV_HELPER = "php /opt/helpers/manage_bootenv.php"
PKG_HELPER = "php /opt/helpers/pkg_manager.php"


class PfsenseUpgrader:
    def __init__(self, firewall: Firewall, settings: Settings, dry: bool = True) -> None:
        self.firewall = firewall
        self.settings = settings
        self.dry = dry
        self.transport = SSHTransport(firewall, settings)
        # Set by check_upgrade_availability() when an upgrade is pending.
        self.upgrade_version: Optional[str] = None

    @property
    def name(self) -> str:
        return self.firewall.name

    def __str__(self) -> str:
        return self.name

    def run_ssh_cmd(self, command: str) -> Optional[SSHResult]:
        return self.transport.run(command)

    def wait_for_ping(self) -> bool:
        return self.transport.wait_for_ping()

    def wait_for_reboot(self) -> bool:
        return self.transport.wait_for_reboot()

    def has_wireguard(self) -> bool:
        cmd = 'xmllint --xpath "//wireguard" /conf/config.xml >/dev/null 2>&1'
        result = self.run_ssh_cmd(cmd)
        if result is None:
            logger.warning("Unable to send SSH command %s", cmd)
            return False
        return result.exit_code == 0

    def wait_for_it(self) -> bool:
        """Block until no upgrade or certificate rebuild is in flight.

        Acting while pfSense-upgrade or certctl is running corrupts the package
        database, so every state-changing step waits on this first.
        """
        ok_to_bootstrap = False
        while not ok_to_bootstrap:
            cmd = "ps -axo command"
            result = self.run_ssh_cmd(cmd)
            if result is None:
                logger.warning("Unable to send SSH command %s", cmd)
                return False
            if result.exit_code != 0:
                logger.warning(
                    "Weird error running cmd=%r stdout=%s stderr=%s",
                    cmd,
                    result.stdout_lines,
                    result.stderr_lines,
                )
                return False

            has_upgrade_process: Union[str, bool] = False
            has_certctl_process: Union[str, bool] = False
            for process in result.stdout_lines:
                if "pfSense-upgrade" in process:
                    has_upgrade_process = process
                    break
                elif "certctl" in process:
                    has_certctl_process = process
                    break

            if has_upgrade_process or has_certctl_process:
                if isinstance(has_upgrade_process, str):
                    logger.info("Upgrade process %s still running, waiting", has_upgrade_process)
                elif isinstance(has_certctl_process, str):
                    logger.info("certctl process %s running, waiting", has_certctl_process)
                time.sleep(60)
                continue
            logger.info("No blocking process, proceeding")
            ok_to_bootstrap = True
        return True

    def check_upgrade_availability(self) -> bool:
        """Read whether an upgrade is pending, and which one.

        pfSense-upgrade has no machine-readable output. The exit code carries
        the answer (0 = up to date, 2 = upgrade available) and the target
        version has to be scraped from the last line of stdout.
        """
        ok_to_check = self.wait_for_it()
        if not ok_to_check:
            return False

        cmd = "pfSense-upgrade -d -c"
        result = self.run_ssh_cmd(cmd)
        if result is None:
            logger.warning("Unable to send SSH command %s", cmd)
            return False

        if result.exit_code == 0:
            if result.stdout_lines[-1] == "Your system is up to date":
                return False
            logger.warning(
                "Got exit code 0 but stdout is strange, return False: %s",
                result.stdout_lines,
            )
            return False
        elif result.exit_code == 2:
            last_line = result.stdout_lines[-1]
            match = re.match(r"(\S+)\s+(.*)", last_line)
            if match:
                version = match.group(1)
                rest = match.group(2)
                if rest == "version of pfSense is available":
                    self.upgrade_version = version
                    return True
            logger.warning(
                "Got exit code 2 but stdout is strange, returning False: %s",
                result.stdout_lines,
            )
            return False
        else:
            logger.warning(
                "Got weird exit code %s, returning False: %s",
                result.exit_code,
                result.stdout_lines,
            )
            return False

    def fetch_all_new_packages(self) -> bool:
        return self._run_expecting_zero("pkg fetch -u -d -y")

    def launch_upgrade(self) -> bool:
        return self._run_expecting_zero("pfSense-upgrade -4 -d -y")

    def clean_boot_environnements(self) -> bool:
        """List boot environments and delete the ones we no longer keep.

        Boot environments accumulate at every upgrade and eventually fill the
        boot pool, which makes the next upgrade fail. Only inactive ones are
        deleted; an unexpected active one is reported and left alone.
        """
        cmd = f"{BOOTENV_HELPER} --list"
        result = self.run_ssh_cmd(cmd)
        if result is None:
            logger.warning("Unable to send SSH command %s", cmd)
            return False

        boot_environnements = json.loads("\n".join(result.stdout_lines))

        versions_to_keep = self.settings.boot_env_versions_to_keep
        be_to_delete = []
        for be in boot_environnements:
            if be["version"] not in versions_to_keep:
                if be["status"] != "Inactive":
                    logger.warning("Weird boot environnement: %s", be)
                else:
                    be_to_delete.append(be)

        for be in be_to_delete:
            logger.info("[%s] Deleting boot environnement", be["version"])
            name = be["name"]
            cmd = f"{BOOTENV_HELPER} --delete={name}"
            result = self.run_ssh_cmd(cmd)
            if result is None:
                logger.warning("Unable to send SSH command %s", cmd)
                return False
            logger.info("[%s] Boot environnement deleted", be["version"])

        return True

    def update_trains(self) -> bool:
        """Pin the firewall to the wanted release train."""
        cmd = f"{PKG_HELPER} --list"
        result = self.run_ssh_cmd(cmd)
        if result is None:
            logger.warning("Unable to send SSH command %s", cmd)
            return False

        trains = json.loads("\n".join(result.stdout_lines))

        wanted_version = self.settings.wanted_train
        ok_train = None
        for train in trains:
            if train["name"] == wanted_version:
                ok_train = train

        if ok_train is None:
            logger.warning("Unable to find train %s in %s", wanted_version, trains)
            return False

        cmd = f"{PKG_HELPER} --activate={wanted_version}"
        result = self.run_ssh_cmd(cmd)
        if result is None:
            logger.warning("Unable to send SSH command %s", cmd)
            return False
        logger.info("Successfully activated %s", wanted_version)
        return True

    def bootstrap_wireguard(self) -> bool:
        """Force re-installation of WireGuard.

        A major upgrade drops out-of-tree packages, so WireGuard has to be put
        back afterwards or the tunnels stay down.
        """
        if not self.wait_for_it():
            return False
        return self._run_all(
            [
                "pkg install -fy pfSense-pkg-WireGuard",
                "/usr/local/sbin/pfSsh.php playback svc restart wireguard",
            ]
        )

    def _run_expecting_zero(self, cmd: str) -> bool:
        result = self.run_ssh_cmd(cmd)
        if result is None:
            logger.warning("Unable to send SSH command %s", cmd)
            return False
        elif result.exit_code != 0:
            logger.warning("Exit code was %s stopping", result.exit_code)
            return False
        return True

    def _run_all(self, cmds: List[str]) -> bool:
        for cmd in cmds:
            result = self.run_ssh_cmd(cmd)
            if result is None:
                logger.warning("Unable to send SSH command %s", cmd)
                return False
            if result.exit_code != 0:
                logger.warning(
                    "Weird error running cmd=%r stdout=%s stderr=%s",
                    cmd,
                    result.stdout_lines,
                    result.stderr_lines,
                )
                return False
        return True
