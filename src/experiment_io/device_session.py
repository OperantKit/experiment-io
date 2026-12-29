"""What a session decided on the device looks like from the host.

:class:`DeviceSession` turns the device's lines into events on one session
clock and counts the reinforcers, also when the port was gone for a while,
the device restarted, or its run was stopped and started again.
:func:`experiment_io.device.drive_device` does the reading and writing.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from .errors import DeviceDisconnected
from .sync_pulse import SyncPulse, pulse_from_line

EVENT_KINDS = ("response", "reinforcer_start", "reinforcer_end")
# How far the device's clock may be from the host's between two lines and
# still count as having gone on: a fixed part for the delays of arrival, and
# a part that grows with the time for the clocks' drift.
_CLOCK_SLACK_S = 0.1
_CLOCK_DRIFT = 0.001

StatusKind = Literal["disconnected", "reconnected", "resumed", "stopped", "started", "finished"]


@dataclass(frozen=True)
class DeviceEvent:
    """One ``response`` / ``reinforcer_start`` / ``reinforcer_end`` from the device.

    ``ts`` is session time, which is the device's clock (``device_time``)
    until that clock starts again; from then on it is ``device_time`` plus a
    constant, so that session time goes on. A line that arrives after session
    time has passed its ``device_time`` (kept by the device during an outage)
    gets the later time. ``index`` counts from 1: the n-th recorded response,
    or the n-th recorded reinforcer for both its start and its end.
    """

    kind: str
    ts: float
    index: int
    op: int = 0
    seq: int | None = None
    device_time: float | None = None


@dataclass(frozen=True)
class DeviceStatus:
    """Something that happened to the port, the device or its run.

    ``ts`` is session time as in :class:`DeviceEvent` and ``host_time`` the
    host's clock. By ``kind``:

    - ``disconnected``: the port failed with ``error``. ``ts`` is the last
      time that arrived, ``device_time`` the same on the device's clock.
    - ``reconnected``: the port is open again after ``outage`` seconds.
    - ``resumed``: the first line since a reconnection, or since the device's
      clock started again; it follows that line. ``ts - device_time`` is how
      session time and the device's clock are joined from here on, unless the
      line was kept by the device. ``clock_restarted`` and ``lost_lines`` are
      ``None`` when that cannot be told.
    - ``stopped`` / ``started``: the device's run stopped before the target,
      and began again. A run whose ``started`` line was lost begins with its
      first response or reinforcer.
    - ``finished``: the session is over.
    """

    kind: StatusKind
    ts: float
    host_time: float
    device_time: float | None = None
    error: DeviceDisconnected | None = None
    outage: float | None = None
    clock_restarted: bool | None = None
    lost_lines: int | None = None


class DeviceSession:
    """The state of one session from ``started`` to its end."""

    def __init__(
        self,
        *,
        target: int,
        session_start: float,
        seq: int,
        now: float,
        on_event: Callable[[DeviceEvent], None] | None,
        on_status: Callable[[DeviceStatus], None] | None,
        on_sync_pulse: Callable[[SyncPulse], None] | None = None,
    ) -> None:
        self._target = target
        self._on_event = on_event if on_event is not None else lambda _event: None
        self._on_status = on_status if on_status is not None else lambda _status: None
        self._on_sync_pulse = on_sync_pulse if on_sync_pulse is not None else lambda _pulse: None
        self._host_start = now
        self._session_start = session_start
        # Session time = the device's clock + offset, and never goes back.
        self._offset = 0.0
        self._last = session_start  # session time of the latest event or status
        self._device_time = session_start
        self._arrival = (now, session_start)  # host and session time of the last line
        self._seq = seq
        self._renumbered = False  # the numbers began again, not yet looked into
        self._lost: int | None = 0  # lines lost since the last outage or ``resumed``
        self._awaiting = False  # nothing has arrived since the port failed
        self._running = True
        self._counted_before = 0  # reinforcers of the device's earlier runs
        self._in_run = 0  # recorded in this run
        self._in_run_by_device = 0  # what ``stopped`` said of it
        self._may_have_missed = False
        self._reached = False
        self.n_responses = 0
        self.n_reinforcers = 0
        self.seq_gaps = 0
        self.outages = 0
        self.lags_ms: list[float] = []

    @property
    def reached(self) -> bool:
        """Whether the target number of reinforcers is known to be reached."""
        return self._reached or self._total() >= self._target

    @property
    def exact(self) -> bool:
        """Whether every reinforcer of the session is known to be recorded."""
        return not self._may_have_missed and self._total() == self.n_reinforcers

    def _total(self) -> int:
        return self._counted_before + max(self._in_run, self._in_run_by_device)

    def session_time(self, now: float) -> float:
        """Estimate session time at host time ``now`` from the last line's arrival."""
        host, session = self._arrival
        return max(self._last, session + (now - host))

    def handle(self, data: Mapping[str, Any], now: float) -> None:
        """Take one line of the device other than a report."""
        seq = data.get("seq")
        lines_missing = self._number(seq) if isinstance(seq, int) else None
        kind = data.get("kind")
        if kind not in (*EVENT_KINDS, "started", "stopped", "sync_pulse") or "ts" not in data:
            return
        device_time = float(data["ts"])
        restarted = self._clock_restarted(device_time, now, in_sequence=lines_missing == 0)
        resumed = self._awaiting or restarted is True or (self._renumbered and kind != "started")
        if restarted is True or (self._renumbered and restarted is None):
            self._offset = self.session_time(now) - device_time
        ts = max(device_time + self._offset, self._last)
        self._device_time, self._last, self._arrival = device_time, ts, (now, ts)

        # A run is over when the next one begins, whether or not that was seen.
        begins = kind == "started" or (not self._running and kind in EVENT_KINDS[:2])
        if begins or self._renumbered:
            self._counted_before = self._total()
            self._in_run = self._in_run_by_device = 0
        if begins:
            self._running = True
            self._status("started", ts, now, device_time=device_time)
        if kind in EVENT_KINDS:
            self._event(str(kind), ts, data, device_time, now)
        elif kind == "sync_pulse":
            pulse = pulse_from_line(data, ts)
            if pulse is not None:
                self._on_sync_pulse(pulse)
        elif kind == "stopped":
            count = data.get("n_reinforcers")
            if isinstance(count, int):
                self._in_run_by_device = count
            self._running = False
            if not self.reached:
                self._status("stopped", ts, now, device_time=device_time)
        if resumed:
            unknown = restarted is not False or self._renumbered
            lost = self._lost if not unknown or self._numbers_go_on(lines_missing) else None
            self._may_have_missed |= lost is None
            self._status(
                "resumed", ts, now, device_time=device_time,
                clock_restarted=restarted, lost_lines=lost,
            )  # fmt: skip
            self._lost, self._awaiting = 0, False
        self._renumbered = False

    def _number(self, seq: int) -> int | None:
        """Take note of a line's number; return how many before it are missing."""
        missing = seq - self._seq - 1
        self._seq = seq
        if missing < 0:
            self._renumbered, self._lost = True, None
            return None
        self.seq_gaps += missing
        self._may_have_missed |= missing > 0
        if self._lost is not None:
            self._lost += missing
        return missing

    def _numbers_go_on(self, lines_missing: int | None) -> bool:
        """Whether the count of lost lines holds although the clock says nothing."""
        return lines_missing == 0 and not self._renumbered

    def _clock_restarted(self, device_time: float, now: float, *, in_sequence: bool) -> bool | None:
        """Say whether the device's clock started again before this line.

        A clock that is behind its last time did, and so did one that
        advanced more than the host's. One that advanced less may have, or
        the line was kept for a while (``None``).
        """
        advance = device_time - self._device_time
        if advance < 0 and not in_sequence:
            return True
        if not (self._awaiting or self._renumbered):
            return False
        elapsed = now - self._arrival[0]
        off = advance - elapsed
        if abs(off) <= _CLOCK_SLACK_S + _CLOCK_DRIFT * elapsed:
            return False
        return True if off > 0 else None

    def _event(
        self, kind: str, ts: float, data: Mapping[str, Any], device_time: float, now: float
    ) -> None:
        if kind == "response":
            self.n_responses += 1
            lag = now - self._host_start - (ts - self._session_start)
            self.lags_ms.append(round(lag * 1e3, 3))
        elif kind == "reinforcer_start":
            self.n_reinforcers += 1
            self._in_run += 1
        index = self.n_responses if kind == "response" else self.n_reinforcers
        seq = data.get("seq")
        self._on_event(
            DeviceEvent(
                kind=kind,
                ts=ts,
                index=index,
                op=int(data.get("op", 0)),
                seq=seq if isinstance(seq, int) else None,
                device_time=device_time,
            )
        )

    def _status(self, kind: StatusKind, ts: float, now: float, **more: Any) -> None:
        self._last = ts
        self._on_status(DeviceStatus(kind, ts, now, **more))

    def report(self, data: Mapping[str, Any]) -> None:
        """Take the count of a ``report``, a lower bound for the device's run.

        The firmware stops counting at a maximum and leaves out reinforcers
        that no response preceded, so a low count says nothing.
        """
        count = data.get("n")
        if isinstance(count, int) and self._counted_before + count >= self._target:
            self._reached = True
            self._may_have_missed |= self.n_reinforcers < self._target

    def disconnected(self, error: DeviceDisconnected, now: float) -> None:
        self.outages += 1
        if not self._awaiting:
            self._lost = 0  # what was lost earlier is not part of the outage
        self._awaiting = True
        self._status("disconnected", self._last, now, device_time=self._device_time, error=error)

    def reconnected(self, now: float, outage: float) -> None:
        self._status("reconnected", self.session_time(now), now, outage=outage)

    def finish(self, now: float) -> None:
        # After an outage in which nothing arrived, what was missed is not known.
        self._may_have_missed |= self._awaiting
        self._status("finished", self.session_time(now), now)
