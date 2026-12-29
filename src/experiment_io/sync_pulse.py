"""Sync pulses: one line that goes to every other recording device.

Physiology, photometry and video are recorded by devices with clocks of
their own. When the apparatus sends the same pulses to all of them, each
records the pulse times on its own clock, and its times can be mapped to the
apparatus's afterwards. With random intervals the order of the intervals
tells which pulse is which even when a device missed some (Akam et al.,
2022); with a fixed interval a missed pulse leaves that open.

The apparatus decides when a pulse is sent and stamps it with its own clock.
The host only passes on :class:`SyncPulses` before the session and receives a
:class:`SyncPulse` for each. No pulses are sent unless asked for.

References
----------
Akam, T., Lustig, A., Rowland, J. M., Kapanaiah, S. K., Esteve-Agraz, J.,
Panniello, M., Márquez, C., Kohl, M. M., Kätzel, D., Costa, R. M., & Walton,
M. E. (2022). Open-source, Python-based, hardware and software for
controlling behavioural neuroscience experiments. *eLife*, *11*, e67846.
https://doi.org/10.7554/eLife.67846
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, get_args

__all__ = ["SyncPulse", "SyncPulses"]

SyncPulseMode = Literal["random", "fixed"]

_MIN_WIDTH_S = 0.001
_MAX_INTERVAL_S = 1000.0
_MAX_SEED = 2**32 - 1
_MASK64 = 2**64 - 1


def _us(seconds: float) -> int:
    return int(seconds * 1e6 + 0.5)


@dataclass(frozen=True)
class SyncPulses:
    """How the apparatus is to send sync pulses during a session.

    ``interval`` is the time in seconds from one onset to the next: with
    ``mode="random"`` the mean of a uniform distribution from 0.1 to 1.9
    times ``interval``, with ``mode="fixed"`` always the same. The first
    pulse comes one interval after the start. ``width`` is how long each
    pulse is on. The shortest interval must be at least two widths.

    ``seed`` sets the random intervals. The device has no source of
    randomness, so one is drawn here when none is given; it differs from
    session to session. The pulses have no part in the contingency.
    """

    mode: SyncPulseMode = "random"
    interval: float = 5.0
    width: float = 0.05
    seed: int = field(default_factory=lambda: secrets.randbelow(_MAX_SEED + 1))

    def __post_init__(self) -> None:
        if self.mode not in get_args(SyncPulseMode):
            raise ValueError(f"mode must be 'random' or 'fixed', not {self.mode!r}")
        for name, value in (("width", self.width), ("interval", self.interval)):
            if not _MIN_WIDTH_S <= value <= _MAX_INTERVAL_S:  # refuses nan too
                raise ValueError(
                    f"{name} must be from {_MIN_WIDTH_S} to {_MAX_INTERVAL_S} s, got {value}"
                )
        shortest = self._shortest_us()
        if shortest < 2 * _us(self.width):
            raise ValueError(
                f"the shortest interval ({shortest / 1e6} s) must be at least two widths "
                f"(2 x {self.width} s)"
            )
        if not 0 <= self.seed <= _MAX_SEED:
            raise ValueError(f"seed must be from 0 to {_MAX_SEED}, got {self.seed}")

    def _shortest_us(self) -> int:
        interval = _us(self.interval)
        return interval // 10 if self.mode == "random" else interval

    def command(self) -> dict[str, Any]:
        """The line that asks a device for these pulses."""
        command: dict[str, Any] = {
            "cmd": "sync_pulse",
            "mode": self.mode,
            "interval": self.interval,
            "width": self.width,
        }
        if self.mode == "random":
            command["seed"] = self.seed
        return command

    def intervals_us(self) -> Iterator[int]:
        """Yield the intervals in microseconds, without an end.

        Random ones come from SplitMix64 started at ``seed``, whose upper 32
        bits are scaled to the range in integers, so that a device can draw
        the same ones.
        """
        interval = _us(self.interval)
        if self.mode == "fixed":
            while True:
                yield interval
        shortest = self._shortest_us()
        span = 2 * (interval - shortest) + 1
        state = self.seed
        while True:
            state = (state + 0x9E3779B97F4A7C15) & _MASK64
            z = state
            z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & _MASK64
            z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & _MASK64
            z ^= z >> 31
            yield shortest + (((z >> 32) * span) >> 32)


@dataclass(frozen=True)
class SyncPulse:
    """One pulse that was sent.

    ``id`` is the number the device gave it, from 1; a number left out is a
    pulse whose line was lost. ``device_time`` is its onset on the device's
    clock. ``ts`` is that moment in session time, or ``None`` when the
    session runs on the host's clock, which the device cannot read.
    """

    id: int
    device_time: float
    ts: float | None = None


def pulse_from_line(data: Mapping[str, Any], ts: float | None = None) -> SyncPulse | None:
    """Read a device's ``sync_pulse`` line; ``None`` if it is not a whole one."""
    number, device_time = data.get("id"), data.get("ts")
    if not isinstance(number, int) or not isinstance(device_time, int | float):
        return None
    return SyncPulse(id=number, device_time=float(device_time), ts=ts)
