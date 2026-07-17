"""Drive pfSense upgrades over SSH, idempotently."""

from .config import Endpoint, Firewall, Settings, load_inventory
from .orchestrator import UpgradeHooks, UpgradeOrchestrator
from .ssh import SSHResult, SSHTransport, is_port_open
from .upgrade import PfsenseUpgrader

__version__ = "0.1.0"

__all__ = [
    "Endpoint",
    "Firewall",
    "PfsenseUpgrader",
    "SSHResult",
    "SSHTransport",
    "Settings",
    "UpgradeHooks",
    "UpgradeOrchestrator",
    "is_port_open",
    "load_inventory",
]
