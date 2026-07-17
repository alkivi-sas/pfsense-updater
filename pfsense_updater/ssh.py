"""SSH transport.

pfSense exposes no convergent management API, so state is read by running
commands and reading their stdout. Everything downstream is built on this.
"""

import io
import logging
import socket
import time
from functools import cached_property
from typing import Any, List, Optional

import paramiko

from .config import Firewall, Settings

logger = logging.getLogger(__name__)


class SSHResult:
    """Result of one remote command: stdout, stderr and exit code."""

    def __init__(self, stdin: Any, stdout: Any, stderr: Any) -> None:
        self.stdin = stdin
        self.stdout = stdout.read().decode().strip()
        self.stderr = stderr.read().decode().strip()
        self.exit_code = stdout.channel.recv_exit_status()
        logger.debug("Result exit_code %s", self.exit_code)
        logger.debug("Result stdout is %s", self.stdout_lines)
        logger.debug("Result stderr is %s", self.stderr_lines)

    @property
    def stdout_lines(self) -> List[str]:
        if self.stdout:
            return list(self.stdout.split("\n"))
        return []

    @property
    def stderr_lines(self) -> List[str]:
        if self.stderr:
            return list(self.stderr.split("\n"))
        return []


def is_port_open(host: str, port: int, timeout: float = 5.0) -> bool:
    """Check if a TCP port is open on a host."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        result = sock.connect_ex((host, port))
        sock.close()
        return result == 0
    except Exception:
        return False


class SSHTransport:
    """Runs commands against a firewall, trying each endpoint in turn."""

    def __init__(self, firewall: Firewall, settings: Settings) -> None:
        self.firewall = firewall
        self.settings = settings

    @cached_property
    def ssh_key(self) -> Any:
        with open(self.settings.ssh_key_path, "r", encoding="utf-8") as handle:
            key_file = io.StringIO(handle.read())
        return paramiko.Ed25519Key.from_private_key(key_file)

    @cached_property
    def ssh_client(self) -> paramiko.SSHClient:
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.MissingHostKeyPolicy())
        return client

    def run(self, command: str) -> Optional[SSHResult]:
        """Perform an SSH command. Returns None if no endpoint answered."""
        for endpoint in self.firewall.endpoints:
            try:
                self.ssh_client.connect(
                    endpoint.host,
                    port=endpoint.port,
                    username=self.settings.ssh_user,
                    pkey=self.ssh_key,
                    timeout=self.settings.ssh_timeout,
                )
                logger.debug("Executing command=%r", command)
                stdin, stdout, stderr = self.ssh_client.exec_command(command)
                return SSHResult(stdin, stdout, stderr)
            except Exception as exc:
                logger.debug("Exception on %s: %s", endpoint.host, exc)
                continue
        return None

    def wait_for_ping(self) -> bool:
        """Wait until any endpoint accepts a TCP connection."""
        retries = 0
        while retries < self.settings.ping_max_retries:
            for endpoint in self.firewall.endpoints:
                if is_port_open(endpoint.host, endpoint.port):
                    logger.info(
                        "[%s] Telnet %s on port=%s OK",
                        self.firewall.name,
                        endpoint.host,
                        endpoint.port,
                    )
                    return True
            logger.info(
                "[%s] Unable to telnet yet, sleeping %ss %s/%s",
                self.firewall.name,
                self.settings.ping_wait_seconds,
                retries,
                self.settings.ping_max_retries,
            )
            time.sleep(self.settings.ping_wait_seconds)
            retries += 1
        return False

    def wait_for_reboot(self) -> bool:
        """Wait until the endpoint that currently answers stops answering.

        This detects the *start* of a reboot. If nothing answers to begin with,
        the reboot is assumed to have already started.
        """
        ok_endpoint = None
        for endpoint in self.firewall.endpoints:
            if is_port_open(endpoint.host, endpoint.port):
                logger.info(
                    "[%s] Telnet %s on port=%s OK",
                    self.firewall.name,
                    endpoint.host,
                    endpoint.port,
                )
                ok_endpoint = endpoint
                break

        if ok_endpoint is None:
            logger.info(
                "[%s] Unable to telnet on any endpoint, assuming reboot started",
                self.firewall.name,
            )
            return True

        retries = 0
        while retries < self.settings.ping_max_retries:
            if is_port_open(ok_endpoint.host, ok_endpoint.port):
                logger.info(
                    "[%s] Telnet %s on port=%s still OK, sleeping %ss %s/%s",
                    self.firewall.name,
                    ok_endpoint.host,
                    ok_endpoint.port,
                    self.settings.ping_wait_seconds,
                    retries,
                    self.settings.ping_max_retries,
                )
                time.sleep(self.settings.ping_wait_seconds)
                retries += 1
            else:
                logger.info(
                    "[%s] Telnet %s on port=%s is now KO",
                    self.firewall.name,
                    ok_endpoint.host,
                    ok_endpoint.port,
                )
                return True
        return False
