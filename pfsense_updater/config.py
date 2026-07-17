"""Configuration loading.

The internal version reads its firewall inventory from a shared ini file and its
SSH key from a secret manager. This extract reads a YAML inventory and takes the
key path from the environment instead.
"""

import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import yaml


@dataclass
class Endpoint:
    """One reachable address for a firewall.

    A firewall usually answers on several addresses (primary WAN, backup WAN,
    management link). They are tried in order until one answers.
    """

    host: str
    port: int = 22


@dataclass
class Firewall:
    name: str
    endpoints: List[Endpoint] = field(default_factory=list)
    is_backup: bool = False


@dataclass
class Settings:
    """Runtime settings, read from the environment."""

    ssh_key_path: str
    ssh_user: str = "root"
    ssh_timeout: int = 10
    redis_url: Optional[str] = None

    # pfSense release train to pin, as named by pkg_manager.php --list.
    wanted_train: str = "26_03_1"
    # Boot environments whose version is not in this list get garbage collected.
    boot_env_versions_to_keep: List[str] = field(default_factory=lambda: ["25.11", "25.11.1"])

    # Polling.
    ping_max_retries: int = 40
    ping_wait_seconds: int = 60

    @classmethod
    def from_env(cls) -> "Settings":
        key_path = os.environ.get("PFSENSE_SSH_KEY_PATH")
        if not key_path:
            raise RuntimeError("PFSENSE_SSH_KEY_PATH is not set. See .env.example.")

        keep = os.environ.get("PFSENSE_BOOT_ENV_KEEP")
        return cls(
            ssh_key_path=key_path,
            ssh_user=os.environ.get("PFSENSE_SSH_USER", "root"),
            ssh_timeout=int(os.environ.get("PFSENSE_SSH_TIMEOUT", "10")),
            redis_url=os.environ.get("REDIS_URL") or None,
            wanted_train=os.environ.get("PFSENSE_WANTED_TRAIN", "26_03_1"),
            boot_env_versions_to_keep=(
                [v.strip() for v in keep.split(",") if v.strip()] if keep else ["25.11", "25.11.1"]
            ),
        )


def load_inventory(path: str) -> Dict[str, Firewall]:
    """Load the firewall inventory from a YAML file.

    See examples/config.example.yaml for the expected shape.
    """
    with open(path, "r", encoding="utf-8") as handle:
        raw: Dict[str, Any] = yaml.safe_load(handle) or {}

    firewalls: Dict[str, Firewall] = {}
    for name, data in (raw.get("firewalls") or {}).items():
        endpoints = []
        for item in data.get("endpoints", []):
            host, _, port = item.partition(":")
            endpoints.append(Endpoint(host=host, port=int(port) if port else 22))
        if not endpoints:
            raise ValueError(f"Firewall {name!r} has no endpoint")
        firewalls[name] = Firewall(
            name=name,
            endpoints=endpoints,
            is_backup=bool(data.get("is_backup", False)),
        )
    return firewalls
