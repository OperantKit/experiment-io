"""Sync pulses for other recording devices: the settings, the virtual clock,
the serial reader and a device that decides the contingency itself."""

from __future__ import annotations

import io
import json
from itertools import islice
from typing import Any

import pytest

from experiment_io import SyncPulse, SyncPulses, drive
from experiment_io.device import configure_sync_pulses, drive_device
from experiment_io.hw.backends.serial import SerialOperandum
from experiment_io.hw.backends.virtual import (
    ManualClock,
    RecordingReinforcer,
    SyncPulseClock,
    VirtualOperandum,
    VirtualSubject,
)

from .test_device import _EPOCH, _FakeDevicePort

# --- settings ---------------------------------------------------------------


def test_the_defaults_are_random_intervals_of_five_seconds_on_average() -> None:
    pulses = SyncPulses()
    assert (pulses.mode, pulses.interval, pulses.width) == ("random", 5.0, 0.05)
    assert pulses.command() == {
        "cmd": "sync_pulse",
        "mode": "random",
        "interval": 5.0,
        "width": 0.05,
        "seed": pulses.seed,
    }
    assert len({SyncPulses().seed for _ in range(5)}) > 1  # drawn anew each time


def test_random_intervals_are_uniform_around_the_mean_and_repeat_with_the_seed() -> None:
    values = list(islice(SyncPulses(seed=7).intervals_us(), 20_000))
    assert values == list(islice(SyncPulses(seed=7).intervals_us(), 20_000))
    assert values != list(islice(SyncPulses(seed=8).intervals_us(), 20_000))
    assert min(values) >= 500_000
    assert max(values) <= 9_500_000
    assert min(values) < 550_000
    assert max(values) > 9_450_000
    assert sum(values) / len(values) == pytest.approx(5_000_000, rel=0.02)


def test_fixed_intervals_are_all_the_same() -> None:
    pulses = SyncPulses(mode="fixed", interval=0.25, width=0.01)
    assert list(islice(pulses.intervals_us(), 3)) == [250_000] * 3
    assert "seed" not in pulses.command()


@pytest.mark.parametrize(
    "settings",
    [
        {"mode": "off"},
        {"width": 0.0005},
        {"interval": 0.9},  # the shortest interval, 0.09 s, is less than two widths
        {"mode": "fixed", "interval": 0.09},
        {"interval": 1000.5},
        {"interval": float("nan")},
        {"width": float("nan")},
        {"width": float("inf")},
        {"seed": -1},
        {"seed": 2**32},
    ],
)
def test_settings_the_device_cannot_follow_are_refused(settings: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        SyncPulses(**settings)


# --- virtual ----------------------------------------------------------------


def test_the_virtual_clock_reports_each_pulse_at_its_time() -> None:
    got: list[SyncPulse] = []
    seen_at: list[float] = []
    clock = SyncPulseClock(
        SyncPulses(mode="fixed", interval=2.0),
        lambda pulse: (got.append(pulse), seen_at.append(clock())),
        now=10.0,
    )
    clock.advance(1.5)
    assert got == []
    clock.advance(5.0)  # to 16.5, over three onsets
    assert got == [
        SyncPulse(id=1, device_time=12.0, ts=12.0),
        SyncPulse(id=2, device_time=14.0, ts=14.0),
        SyncPulse(id=3, device_time=16.0, ts=16.0),
    ]
    assert seen_at == [12.0, 14.0, 16.0]
    assert clock() == 16.5


class _Runner:
    """Records what a session would write to its log; FR 1, ends after ``n``."""

    def __init__(self, n: int) -> None:
        self.n = n
        self.rows: list[tuple[float, str]] = []
        self.is_reinforcing = False
        self.is_finished = False

    def handle_response_on(self, operandum: int, timestamp: float) -> None:
        self.handle_response(timestamp)

    def handle_response(self, timestamp: float) -> None:
        self.rows += [(timestamp, "response"), (timestamp, "reinforcer_start")]
        self.is_reinforcing = True

    def handle_tick(self, timestamp: float) -> None:
        pass

    def end_reinforcement(self, timestamp: float) -> None:
        self.rows.append((timestamp, "reinforcer_end"))
        self.is_reinforcing = False
        self.n -= 1
        self.is_finished = self.n == 0


def _virtual_session(pulses: SyncPulses | None) -> tuple[_Runner, list[SyncPulse], float]:
    runner = _Runner(20)
    got: list[SyncPulse] = []

    def record(pulse: SyncPulse) -> None:
        got.append(pulse)
        assert pulse.ts is not None
        runner.rows.append((pulse.ts, "sync_pulse"))

    clock = ManualClock() if pulses is None else SyncPulseClock(pulses, record)
    lever = VirtualOperandum(0, VirtualSubject(rate_hz=1.0, seed=3), clock)
    drive(runner, [lever], [RecordingReinforcer(0)], clock, reinforcer_duration=1.0)
    return runner, got, clock()


@pytest.mark.parametrize("mode", ["random", "fixed"])
def test_a_virtual_session_records_the_pulses_in_order(mode: Any) -> None:
    pulses = SyncPulses(mode=mode, interval=3.0, seed=5)
    runner, got, end = _virtual_session(pulses)

    onsets: list[float] = []
    total_us = 0
    for interval in pulses.intervals_us():
        total_us += interval
        if total_us / 1e6 > end:
            break
        onsets.append(total_us / 1e6)
    assert len(onsets) > 5
    assert [p.device_time for p in got] == onsets
    assert [p.id for p in got] == list(range(1, len(onsets) + 1))
    times = [t for t, _ in runner.rows]
    assert times == sorted(times)
    without, none, same_end = _virtual_session(None)
    assert none == []
    assert same_end == end
    assert [row for row in runner.rows if row[1] != "sync_pulse"] == without.rows


# --- serial, the host decides -----------------------------------------------

_LINES = (
    '{"op":0,"ts":1.0,"kind":"response","seq":0}\n'
    '{"kind":"sync_pulse","id":1,"ts":1.5,"seq":1}\n'
    '{"kind":"sync_pulse","ts":1.6,"seq":2}\n'
    '{"op":0,"ts":2.0,"kind":"response","seq":3}\n'
)


def test_the_serial_operandum_hands_over_pulses_beside_the_responses() -> None:
    got: list[SyncPulse] = []
    lever = SerialOperandum(io.StringIO(_LINES), 0, on_sync_pulse=got.append)
    assert [s.timestamp for s in lever.poll()] == [1.0, 2.0]
    assert got == [SyncPulse(id=1, device_time=1.5)]  # the line without an id is skipped


def test_without_a_callback_the_serial_operandum_ignores_pulses() -> None:
    assert [s.timestamp for s in SerialOperandum(io.StringIO(_LINES), 0).poll()] == [1.0, 2.0]


# --- a device that decides --------------------------------------------------


class _PulsingDevice(_FakeDevicePort):
    """The fake device, with pulses when it has been told to send them."""

    def __init__(self, clock: ManualClock, *, answer: str = "sync_pulse_set") -> None:
        super().__init__(clock)
        self._answer = answer
        self._intervals: Any = None
        self._next_pulse: float | None = None
        self._pulse_id = 0

    def write(self, data: bytes) -> int:
        cmd = json.loads(data)
        if cmd["cmd"] == "sync_pulse":
            self.commands.append(cmd)
            if self._answer == "error":
                self._say(self.clock(), {"kind": "error", "code": "bad_params", "msg": "no"}, False)
            elif self._answer:
                self._say(self.clock(), {**cmd, "kind": self._answer}, False)
            settings = {k: v for k, v in cmd.items() if k != "cmd"}
            self._intervals = SyncPulses(**settings).intervals_us()
            return len(data)
        n = super().write(data)
        if cmd["cmd"] == "start" and self._intervals is not None:
            self._next_pulse = self.clock() + next(self._intervals) / 1e6
        return n

    def _advance(self) -> None:
        clock = self.clock
        while self._next_pulse is not None and self._next_pulse <= clock():
            t = self._next_pulse
            self.clock = ManualClock(t)
            super()._advance()
            if self._running:
                self._pulse_id += 1
                self._say(t, {"kind": "sync_pulse", "id": self._pulse_id, "ts": self._ts(t)})
                self._next_pulse = t + next(self._intervals) / 1e6
            else:
                self._next_pulse = None
        self.clock = clock
        super()._advance()


def _device_session(
    port: _FakeDevicePort, clock: ManualClock, **more: Any
) -> tuple[Any, list[tuple[float, str]]]:
    rows: list[tuple[float, str]] = []
    run = drive_device(
        lambda: port,
        {"type": "FR", "params": {"n": 2}},
        reinforcers=4,
        clock=clock,
        on_event=lambda e: rows.append((e.ts, e.kind)),
        **more,
    )
    return run, rows


def test_a_device_session_with_pulses() -> None:
    clock = ManualClock()
    port = _PulsingDevice(clock)
    pulses = SyncPulses(mode="fixed", interval=0.5)
    got: list[SyncPulse] = []

    run, rows = _device_session(port, clock, sync_pulses=pulses, on_sync_pulse=got.append)

    assert run.finished
    assert run.seq_gaps == 0  # the pulses are numbered with the other lines
    assert [p.id for p in got] == [1, 2, 3, 4, 5]
    assert all(p.ts == p.device_time and p.device_time >= _EPOCH for p in got)
    gaps = [b.device_time - a.device_time for a, b in zip(got, got[1:], strict=False)]
    assert gaps == pytest.approx([0.5] * 4)
    assert {kind for _, kind in rows} == {"response", "reinforcer_start", "reinforcer_end"}
    names = [c["cmd"] for c in port.commands]
    assert names.index("load") < names.index("sync_pulse") < names.index("start")
    assert port.commands[names.index("sync_pulse")] == pulses.command()


def test_by_default_nothing_about_pulses_is_sent_or_received() -> None:
    clock, with_pulses_clock = ManualClock(), ManualClock()
    port = _FakeDevicePort(clock)
    run, rows = _device_session(port, clock)
    assert [c["cmd"] for c in port.commands] == ["stop", "load", "start", "stop", "report"]
    assert run.finished
    # A session with pulses has the same other events; its start is later by one answer.
    _, same = _device_session(
        _PulsingDevice(with_pulses_clock), with_pulses_clock, sync_pulses=SyncPulses(interval=1.0)
    )
    assert [kind for _, kind in same] == [kind for _, kind in rows]
    assert [t - same[0][0] for t, _ in same] == pytest.approx([t - rows[0][0] for t, _ in rows])


@pytest.mark.parametrize(
    ("answer", "message"), [("", "did not answer sync_pulse"), ("error", "bad_params: no")]
)
def test_a_device_that_cannot_send_pulses_is_not_started(answer: str, message: str) -> None:
    clock = ManualClock()
    port = _PulsingDevice(clock, answer=answer)
    with pytest.raises(OSError, match=message):
        _device_session(port, clock, sync_pulses=SyncPulses())
    assert "start" not in [c["cmd"] for c in port.commands]
    assert port.closed == 1


def test_session_time_of_a_pulse_after_the_devices_clock_started_again() -> None:
    from experiment_io.device_session import DeviceSession

    got: list[SyncPulse] = []
    session = DeviceSession(
        target=5,
        session_start=100.0,
        seq=0,
        now=0.0,
        on_event=None,
        on_status=None,
        on_sync_pulse=got.append,
    )
    session.handle({"kind": "sync_pulse", "id": 1, "ts": 104.0, "seq": 1}, 4.0)
    session.handle({"kind": "started", "ts": 1.0, "seq": 0}, 10.0)
    session.handle({"kind": "sync_pulse", "id": 1, "ts": 3.0, "seq": 1}, 12.0)
    assert got == [
        SyncPulse(id=1, device_time=104.0, ts=104.0),
        SyncPulse(id=1, device_time=3.0, ts=112.0),
    ]
    assert session.n_responses == session.n_reinforcers == 0


def test_configure_sync_pulses_works_on_any_port() -> None:
    clock = ManualClock()
    port = _PulsingDevice(clock)
    pulses = SyncPulses(seed=3)
    assert configure_sync_pulses(port, pulses, clock=clock)["seed"] == 3
    assert port.commands == [pulses.command()]


def test_a_reader_of_several_operanda_hands_over_each_pulse_once() -> None:
    from experiment_io.hw.backends.serial import MultiSerialOperandum

    stream = io.StringIO(
        '{"op":0,"ts":0.1,"kind":"response"}\n'
        '{"kind":"sync_pulse","id":1,"ts":0.2,"seq":1}\n'
        '{"op":1,"ts":0.3,"kind":"response"}\n'
    )
    pulses: list[SyncPulse] = []
    first, second = MultiSerialOperandum(stream, 2, on_sync_pulse=pulses.append).split()
    assert [s.timestamp for s in first.poll()] == [0.1]
    assert [s.timestamp for s in second.poll()] == [0.3]
    assert [p.id for p in pulses] == [1]
