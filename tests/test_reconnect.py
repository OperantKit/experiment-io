"""A session that goes on while the port to a device is gone.

``_Rig`` is an apparatus on a manual clock: a subject that presses at fixed
times and a cable that is out between two times. A press made while the cable
is out never reaches the host. Except where a test is about the thread itself,
the attempts to reopen the port run in the calling thread, so that the runs
are exact.
"""

from __future__ import annotations

import gc
import json
import threading
import time
from collections.abc import Callable

import pytest
from contingency.schedules.interval import FI
from contingency.schedules.ratio import CRF, FR
from experiment_core import ReinforcerStartEvent, ResponseEvent, TimeLimitExit
from session_runner import SessionConfig, SessionRunner

from experiment_io import (
    DeviceDisconnected,
    PortDisconnected,
    PortReconnected,
    ReinforcerUndelivered,
    connection,
    drive,
)
from experiment_io.hw.backends.serial import SerialOperandum, SerialReinforcer
from experiment_io.hw.backends.virtual import ManualClock

NEVER = 1e9


class _SerialException(OSError):  # noqa: N818 - named after pyserial's class
    """Stands in for ``serial.SerialException``."""


class _Rig:
    def __init__(
        self, clock: ManualClock, presses: list[float], *, out: tuple[float, float]
    ) -> None:
        self.clock = clock
        self.presses = presses
        self.out = out
        self.commands: list[tuple[float, dict[str, object]]] = []
        self.ports: list[_Port] = []
        self.opened_at: list[float] = []

    def open(self) -> _Port:
        self.opened_at.append(self.clock())
        if self.out[0] <= self.clock() < self.out[1]:
            raise _SerialException("could not open port")
        port = _Port(self)
        self.ports.append(port)
        return port


class _Port:
    """One opening of the port; it stays dead once the cable came out."""

    def __init__(self, rig: _Rig) -> None:
        self.rig = rig
        self.since = rig.clock()
        self.until = rig.out[0] if self.since < rig.out[0] else NEVER
        self.sent = 0
        self.closed = 0

    def _check(self, what: str) -> None:
        if self.closed or self.rig.clock() >= self.until:
            raise _SerialException(f"{what} failed")

    def readline(self) -> bytes:
        # What arrived before the cable came out can still be read.
        arrived = [
            t for t in self.rig.presses if self.since <= t < self.until and t <= self.rig.clock()
        ]
        if self.sent < len(arrived):
            line = {"op": 0, "ts": arrived[self.sent], "kind": "response"}
            self.sent += 1
            return (json.dumps(line) + "\n").encode()
        self._check("read")
        return b""

    def write(self, data: bytes) -> int:
        self._check("write")
        self.rig.commands.append((self.rig.clock(), json.loads(data)))
        return len(data)

    def close(self) -> None:
        self.closed += 1


@pytest.fixture
def in_line(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(connection, "_spawn", lambda run: run())


def _session(clock: Callable[[], float], schedule: object, limit: float) -> SessionRunner:
    runner = SessionRunner(
        SessionConfig(name="cut", schedule=schedule, exit_condition=TimeLimitExit(limit=limit)),
        clock=clock,
    )
    runner.start(start_time=clock())
    return runner


def _run(
    runner: SessionRunner,
    clock: Callable[[], float],
    lever: SerialOperandum,
    feeder: SerialReinforcer,
    **kwargs: object,
) -> list[object]:
    events: list[object] = []
    drive(
        runner,
        operanda=[lever],
        reinforcers=[feeder],
        clock=clock,
        max_steps=1_000_000,
        poll_interval=0.01,
        reinforcer_duration=0.05,
        on_connection=events.append,
        **kwargs,  # type: ignore[arg-type]
    )
    return events


def _on(port: object, reopen: Callable[[], object]) -> tuple[SerialOperandum, SerialReinforcer]:
    """A lever and a feeder behind one port."""
    return (
        SerialOperandum(port, 0, reopen=reopen),  # type: ignore[arg-type]
        SerialReinforcer(port, 0, reopen=reopen),  # type: ignore[arg-type]
    )


def _device_times(runner: SessionRunner) -> list[float | None]:
    return [e.device_time for e in runner.session.events if isinstance(e, ResponseEvent)]


def _reinforcers(runner: SessionRunner) -> list[float]:
    return [e.timestamp for e in runner.session.events if isinstance(e, ReinforcerStartEvent)]


@pytest.mark.unit
def test_poll_returns_what_it_read_before_the_port_failed() -> None:
    clock = ManualClock()
    rig = _Rig(clock, [0.1, 0.2, 0.3], out=(0.4, NEVER))
    lever = SerialOperandum(rig.open(), 0)
    clock.advance(0.5)

    assert [s.timestamp for s in lever.poll()] == [0.1, 0.2, 0.3]
    with pytest.raises(DeviceDisconnected):
        lever.poll()


@pytest.mark.unit
def test_a_failure_held_back_by_poll_is_raised_once_and_not_after_reconnect() -> None:
    """The port fails once, after a line, and is silent from then on."""

    class _FailsOnce:
        def __init__(self) -> None:
            self.left: list[bytes | Exception] = [
                b'{"op": 0, "ts": 1.0, "kind": "response"}\n',
                _SerialException("read failed"),
            ]

        def readline(self) -> bytes:
            item = self.left.pop(0) if self.left else b""
            if isinstance(item, Exception):
                raise item
            return item

    lever = SerialOperandum(_FailsOnce(), 0)  # type: ignore[arg-type]
    assert len(lever.poll()) == 1
    with pytest.raises(DeviceDisconnected):
        lever.poll()
    lever.reconnect(_FailsOnce())  # type: ignore[arg-type]
    assert len(lever.poll()) == 1


@pytest.mark.integration
def test_responses_read_with_the_failure_are_recorded_without_reopen() -> None:
    """Eight presses, the last three in the poll that meets the failure."""
    clock = ManualClock()
    rig = _Rig(clock, [0.1, 0.2, 0.3, 0.4, 0.5, 0.91, 0.92, 0.93], out=(0.95, NEVER))
    port = rig.open()
    runner = _session(clock, FR(100), 10.0)

    with pytest.raises(DeviceDisconnected):
        drive(
            runner,
            operanda=[SerialOperandum(port, 0)],
            reinforcers=[SerialReinforcer(port, 0)],
            clock=clock,
            poll_interval=0.3,
        )
    assert _device_times(runner) == rig.presses


@pytest.mark.integration
def test_responses_are_recorded_again_after_the_port_is_back(in_line: None) -> None:
    clock = ManualClock()
    rig = _Rig(clock, [float(t) for t in range(1, 20)], out=(5.5, 10.2))
    runner = _session(clock, FR(100), 20.0)
    events = _run(runner, clock, *_on(rig.open(), rig.open))

    assert _device_times(runner) == [1, 2, 3, 4, 5, *range(11, 20)]
    down, up = events
    assert isinstance(down, PortDisconnected)
    assert (down.operanda, down.reinforcers) == ((0,), (0,))
    assert down.error.operation == "read"
    assert down.timestamp == pytest.approx(5.5, abs=0.02)
    assert isinstance(up, PortReconnected)
    assert up.disconnected_at == down.timestamp
    assert 10.2 <= up.timestamp < 10.2 + 0.5 + 0.02  # the next attempt after the cable is back
    assert [p.closed for p in rig.ports] == [1, 2]  # the new one is closed by both devices


@pytest.mark.integration
def test_a_time_limit_ends_the_session_while_the_port_is_gone(in_line: None) -> None:
    clock = ManualClock()
    rig = _Rig(clock, [1.0, 2.0], out=(3.0, NEVER))
    runner = _session(clock, FR(100), 30.0)
    events = _run(runner, clock, *_on(rig.open(), rig.open))

    assert runner.is_finished
    assert clock() == pytest.approx(30.0, abs=0.02)
    assert [type(e) for e in events] == [PortDisconnected]
    # Tried to the end, every half second and not on every step of the loop.
    assert 50 <= len(rig.opened_at) <= 56


@pytest.mark.integration
def test_max_duration_ends_the_loop_while_the_port_is_gone(in_line: None) -> None:
    clock = ManualClock()
    rig = _Rig(clock, [], out=(3.0, NEVER))
    _run(_session(clock, FR(100), NEVER), clock, *_on(rig.open(), rig.open), max_duration=12.0)
    assert clock() == pytest.approx(12.0, abs=0.02)


@pytest.mark.integration
def test_an_interval_keeps_elapsing_while_the_port_is_gone(in_line: None) -> None:
    clock = ManualClock()
    rig = _Rig(clock, [10.0, 58.0, 61.0, 62.0], out=(20.0, 50.0))
    runner = _session(clock, FI(60.0), 65.0)
    _run(runner, clock, *_on(rig.open(), rig.open))

    assert _device_times(runner) == [10.0, 58.0, 61.0, 62.0]
    assert _reinforcers(runner) == [pytest.approx(61.0, abs=0.02)]
    assert [round(at) for at, _ in rig.commands] == [61]


@pytest.mark.integration
def test_a_command_that_could_not_be_sent_is_not_sent_later(in_line: None) -> None:
    """Only the feeder's port fails; the lever's port goes on being read."""
    clock = ManualClock()
    lever = _Rig(clock, [1.0, 5.0, 6.0, 12.0], out=(NEVER, NEVER))
    feeder = _Rig(clock, [], out=(4.0, 8.0))
    runner = _session(clock, CRF(), 15.0)
    events = _run(
        runner,
        clock,
        SerialOperandum(lever.open(), 0, reopen=lever.open),
        SerialReinforcer(feeder.open(), 0, reopen=feeder.open),
    )

    assert _device_times(runner) == [1.0, 5.0, 6.0, 12.0]
    assert len(_reinforcers(runner)) == 4
    assert [round(at) for at, _ in feeder.commands] == [1, 12]
    down, first, second, up = events
    assert isinstance(down, PortDisconnected)
    assert (down.operanda, down.reinforcers, down.error.operation) == ((), (0,), "write")
    assert isinstance(first, ReinforcerUndelivered)
    assert isinstance(second, ReinforcerUndelivered)
    assert [round(first.timestamp), round(second.timestamp)] == [5, 6]
    assert (first.reinforcer, second.reinforcer) == (0, 0)
    assert (first.attempted, second.attempted) == (True, False)
    assert isinstance(up, PortReconnected)
    assert len(lever.opened_at) == 1  # the lever's port was left alone


@pytest.mark.integration
def test_responses_waiting_in_a_port_that_fails_on_write_are_kept(in_line: None) -> None:
    clock = ManualClock()
    rig = _Rig(clock, [1.0, 2.0], out=(NEVER, NEVER))

    class _WriteFails(_Port):
        def write(self, data: bytes) -> int:
            clock.advance(1.5)  # the press of 2 s arrives while the write is stuck
            raise _SerialException("write failed")

    runner = _session(clock, CRF(), 5.0)
    _run(runner, clock, *_on(_WriteFails(rig), rig.open))
    assert _device_times(runner) == [1.0, 2.0]


@pytest.mark.integration
def test_responses_read_before_a_failed_write_come_before_those_still_in_the_port(
    in_line: None,
) -> None:
    clock = ManualClock()
    rig = _Rig(clock, [1.001, 1.002, 2.0], out=(NEVER, NEVER))  # the first two in one read

    class _WriteFails(_Port):
        def write(self, data: bytes) -> int:
            clock.advance(1.5)
            raise _SerialException("write failed")

    runner = _session(clock, CRF(), 5.0)
    _run(runner, clock, *_on(_WriteFails(rig), rig.open))
    assert _device_times(runner) == [1.001, 1.002, 2.0]


@pytest.mark.integration
def test_the_port_can_come_back_during_reinforcer_access(in_line: None) -> None:
    clock = ManualClock()
    rig = _Rig(clock, [1.0, 4.0], out=(2.0, 3.0))
    runner = _session(clock, CRF(), 8.0)
    events: list[object] = []
    lever, feeder = _on(rig.open(), rig.open)
    drive(
        runner,
        operanda=[lever],
        reinforcers=[feeder],
        clock=clock,
        reinforcer_duration=5.0,
        poll_interval=0.01,
        max_steps=100_000,
        on_connection=events.append,
    )
    assert _device_times(runner) == [1.0, 4.0]
    assert [type(e) for e in events] == [PortDisconnected, PortReconnected]


@pytest.mark.integration
def test_the_other_operandum_is_read_while_one_port_is_gone(in_line: None) -> None:
    clock = ManualClock()
    broken = _Rig(clock, [1.0], out=(2.0, NEVER))
    intact = _Rig(clock, [3.0, 4.0], out=(NEVER, NEVER))
    seen: list[float] = []

    class _Driver:
        is_reinforcing = False
        is_finished = False

        def handle_response_on(self, operandum: int, timestamp: float) -> None: ...
        def handle_response(self, timestamp: float) -> None: ...
        def handle_tick(self, timestamp: float) -> None: ...
        def end_reinforcement(self, timestamp: float) -> None: ...

    ports = [broken.open(), intact.open()]
    drive(
        _Driver(),
        operanda=[
            SerialOperandum(ports[0], 0, reopen=broken.open),
            SerialOperandum(ports[1], 0, reopen=intact.open),
        ],
        # Given to the operandum only; the reinforcer is on the same port.
        reinforcers=[SerialReinforcer(ports[0], 0), SerialReinforcer(ports[1], 0)],
        clock=clock,
        max_duration=6.0,
        max_steps=100_000,
        poll_interval=0.01,
        on_response=lambda sample, _now: seen.append(sample.timestamp),
    )
    assert seen == [1.0, 3.0, 4.0]
    assert len(intact.opened_at) == 1


@pytest.mark.integration
def test_any_error_from_reopen_is_tried_again(in_line: None) -> None:
    """Another program can hold the port for a moment, for example."""
    clock = ManualClock()
    rig = _Rig(clock, [1.0, 9.0], out=(2.0, 3.0))
    held = [ValueError("another program is reading the port")] * 3

    def reopen() -> _Port:
        if held:
            raise held.pop()
        return rig.open()

    runner = _session(clock, FR(100), 10.0)
    _run(runner, clock, *_on(rig.open(), reopen))
    assert _device_times(runner) == [1.0, 9.0]


@pytest.mark.integration
def test_half_a_line_from_the_old_port_is_not_joined_to_the_new_one(in_line: None) -> None:
    clock = ManualClock()
    rig = _Rig(clock, [5.0], out=(1.0, 2.0))

    class _HalfLine(_Port):
        def readline(self) -> bytes:
            if not self.sent:
                self.sent = 1
                return b'{"op": 0, "ts": 0.'
            return super().readline()

    runner = _session(clock, FR(100), 8.0)
    _run(runner, clock, *_on(_HalfLine(rig), rig.open))
    assert _device_times(runner) == [5.0]


@pytest.mark.integration
def test_a_close_that_fails_at_the_end_does_not_undo_the_session(in_line: None) -> None:
    clock = ManualClock()
    rig = _Rig(clock, [1.0], out=(NEVER, NEVER))

    class _CloseFails(_Port):
        def close(self) -> None:
            raise _SerialException("close failed")

    runner = _session(clock, FR(100), 3.0)
    _run(runner, clock, *_on(_CloseFails(rig), rig.open))
    assert runner.is_finished


@pytest.fixture
def no_garbage() -> None:
    """Free the schedules of earlier tests here: they may only be freed in their own thread.

    A garbage collection that happens to run in the thread that reopens the
    port would try to, and warn.
    """
    gc.collect()


class _Quiet:
    """A port on the real clock with nothing to read."""

    def readline(self) -> bytes:
        return b""

    def write(self, data: bytes) -> int:
        return len(data)

    def close(self) -> None: ...


@pytest.mark.integration
def test_a_slow_reopen_does_not_hold_up_the_session(no_garbage: None) -> None:
    release = threading.Event()
    late_closed = threading.Event()

    class _Dead(_Quiet):
        def readline(self) -> bytes:
            raise _SerialException("read failed")

    class _Late(_Quiet):
        def close(self) -> None:
            late_closed.set()

    def reopen() -> _Late:
        release.wait(10.0)
        return _Late()

    runner = _session(time.monotonic, FR(100), 0.3)
    started = time.monotonic()
    _run(runner, time.monotonic, *_on(_Dead(), reopen))

    assert runner.is_finished
    assert time.monotonic() - started < 3.0
    assert not late_closed.is_set()
    release.set()
    assert late_closed.wait(5.0)  # a port that opens after the session is not left open


@pytest.mark.integration
def test_the_old_port_is_closed_and_the_new_one_opened_off_the_loop(no_garbage: None) -> None:
    closed_in: list[str] = []

    class _Dead(_Quiet):
        def readline(self) -> bytes:
            raise _SerialException("read failed")

        def close(self) -> None:
            closed_in.append(threading.current_thread().name)
            raise _SerialException("close failed")

    class _Back(_Quiet):
        lines = [b'{"op": 0, "ts": 7.0, "kind": "response"}\n']

        def readline(self) -> bytes:
            return self.lines.pop() if self.lines else b""

    runner = _session(time.monotonic, FR(100), 0.5)
    events = _run(runner, time.monotonic, *_on(_Dead(), _Back))

    assert _device_times(runner) == [7.0]
    assert [type(e) for e in events] == [PortDisconnected, PortReconnected]
    assert len(closed_in) == 1
    assert closed_in[0] != threading.current_thread().name
