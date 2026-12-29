"""Hardware abstraction layer for the OperantKit experiment runtime.

This package defines the protocol contracts (``Clock``, ``Operandum``,
``Reinforcer``, ``ResponseSample``) and concrete backends that let the same
Session/Runner code drive in-memory virtual subjects, serial-attached
hardware, and a ``contingency-rs`` HIL bridge subprocess.
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("operantkit-experiment-io")
except PackageNotFoundError:  # pragma: no cover - fallback when not installed
    __version__ = "0.0.0+unknown"

from .clock import host_clock
from .connection import (
    ConnectionEvent,
    PortDisconnected,
    PortReconnected,
    ReinforcerUndelivered,
)
from .driver import SessionDriverLike, drive
from .errors import DeviceDisconnected
from .sync_pulse import SyncPulse, SyncPulses

__all__ = [
    "ConnectionEvent",
    "DeviceDisconnected",
    "PortDisconnected",
    "PortReconnected",
    "ReinforcerUndelivered",
    "SessionDriverLike",
    "SyncPulse",
    "SyncPulses",
    "__version__",
    "drive",
    "host_clock",
]
