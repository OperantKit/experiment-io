"""One serial port that carries the responses of several operanda.

``_Port`` behaves like a pyserial ``Serial`` opened with ``timeout=0``:
``readline`` returns ``bytes``, and nothing when no line has arrived.
"""

from __future__ import annotations

import json
import logging

import pytest
from contingency.bridge import from_dsl
from contingency_dsl import parse
from experiment_core import (
    ReinforcerEndEvent,
    ReinforcerStartEvent,
    ResponseEvent,
    TimeLimitExit,
)
from session_runner import SessionConfig, SessionRunner

from experiment_io import (
    DeviceDisconnected,
    PortDisconnected,
    PortReconnected,
    connection,
    drive,
)
from experiment_io.hw import Operandum
from experiment_io.hw.backends.serial import MultiSerialOperandum, SerialReinforcer
from experiment_io.hw.backends.virtual import ManualClock


def _line(op: object, ts: float) -> bytes:
    return (json.dumps({"op": op, "ts": ts, "kind": "response"}) + "\n").encode()


class _Port:
    """Lines that arrive at given times; from ``dies_at`` on, it fails."""

    def __init__(
        self,
        clock: ManualClock | None = None,
        presses: list[tuple[float, int, float]] = (),  # type: ignore[assignment]
        *,
        read_dies_at: float = float("inf"),
        write_dies_at: float = float("inf"),
    ) -> None:
        self.clock = clock if clock is not None else ManualClock()
        self.chunks = [(arrive, _line(op, ts)) for arrive, op, ts in presses]
        self.read_dies_at = read_dies_at
        self.write_dies_at = write_dies_at
        self.commands: list[dict[str, object]] = []
        self.closed = 0

    def feed(self, *chunks: bytes) -> None:
        self.chunks.extend((0.0, chunk) for chunk in chunks)

    def readline(self) -> bytes:
        if self.chunks and self.chunks[0][0] <= self.clock():
            return self.chunks.pop(0)[1]
        if self.clock() >= self.read_dies_at:
            raise OSError(6, "Device not configured")
        return b""

    def write(self, data: bytes) -> int:
        if self.clock() >= self.write_dies_at:
            raise OSError(6, "Device not configured")
        self.commands.append(json.loads(data))
        return len(data)

    def close(self) -> None:
        self.closed += 1


def _times(op: Operandum) -> list[float]:
    samples = op.poll()
    assert all(s.operandum_index == op.operandum_index for s in samples)
    return [s.timestamp for s in samples]


# --- the reader ---------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_each_operandum_gets_all_of_its_own_lines(order: tuple[int, int]) -> None:
    port = _Port()
    port.feed(_line(0, 0.1), _line(1, 0.2), _line(1, 0.3), _line(0, 0.4), _line(1, 0.5))
    operanda = MultiSerialOperandum(port, 2).split()
    assert [op.operandum_index for op in operanda] == [0, 1]
    assert all(isinstance(op, Operandum) for op in operanda)

    got = {i: _times(operanda[i]) for i in order}
    assert got == {0: [0.1, 0.4], 1: [0.2, 0.3, 0.5]}
    assert [op.poll() for op in operanda] == [[], []]


@pytest.mark.unit
def test_a_line_split_across_polls_of_different_operanda_is_kept() -> None:
    port = _Port()
    left, right = MultiSerialOperandum(port, 2).split()
    line = _line(1, 0.5)
    port.feed(line[:10])
    assert left.poll() == []
    port.feed(line[10:])
    assert left.poll() == []
    assert _times(right) == [0.5]


@pytest.mark.unit
def test_lines_that_cannot_be_used_are_skipped(caplog: pytest.LogCaptureFixture) -> None:
    port = _Port()
    port.feed(
        b"not json\n",
        b'{"ts": 0.1, "kind": "response"}\n',  # no op
        b'{"op": 0, "ts": 0.2, "kind": "ready"}\n',
        _line(1, 0.3),
    )
    left, right = MultiSerialOperandum(port, 2).split()
    with caplog.at_level(logging.WARNING):
        assert left.poll() == []
    assert _times(right) == [0.3]
    assert len(caplog.records) == 2


@pytest.mark.unit
def test_an_unknown_operandum_is_warned_about_once(caplog: pytest.LogCaptureFixture) -> None:
    port = _Port()
    port.feed(_line(7, 0.1), _line(0, 0.2), _line(7, 0.3), _line(-1, 0.4))
    left, right = MultiSerialOperandum(port, 2).split()
    with caplog.at_level(logging.WARNING):
        assert _times(left) == [0.2]
        assert right.poll() == []
    assert ["7" in r.getMessage() for r in caplog.records] == [True, False]


@pytest.mark.unit
def test_there_has_to_be_an_operandum() -> None:
    with pytest.raises(ValueError, match="n_operanda"):
        MultiSerialOperandum(_Port(), 0)


@pytest.mark.unit
def test_every_operandum_returns_what_arrived_before_it_reports_the_failure() -> None:
    port = _Port(read_dies_at=0.0)
    port.feed(_line(1, 0.1), _line(0, 0.2))
    left, right = MultiSerialOperandum(port, 2).split()
    assert _times(left) == [0.2]
    with pytest.raises(DeviceDisconnected):
        left.poll()
    assert _times(right) == [0.1]
    with pytest.raises(DeviceDisconnected):
        right.poll()


@pytest.mark.unit
def test_reconnecting_keeps_responses_and_drops_half_a_line() -> None:
    old = _Port()
    old.feed(_line(1, 0.1), _line(0, 0.2)[:9])
    left, right = MultiSerialOperandum(old, 2).split()
    assert left.poll() == []

    new = _Port()
    new.feed(_line(0, 0.3))
    for op in (left, right):  # as ``drive`` does
        op.reconnect(new)
    assert left.stream is right.stream is new
    assert _times(left) == [0.3]
    assert _times(right) == [0.1]


# --- in a session -------------------------------------------------------------


def _session(clock: ManualClock, schedule: str, limit: float) -> SessionRunner:
    runner = SessionRunner(
        SessionConfig(
            name="conc",
            schedule=from_dsl(parse(schedule)),
            exit_condition=TimeLimitExit(limit=limit),
        ),
        clock=clock,
    )
    runner.start(start_time=clock())
    return runner


def _drive(
    port: _Port, schedule: str, *, limit: float = 5.0, access: float = 0.05, **kwargs: object
) -> tuple[SessionRunner, list[object]]:
    runner = _session(port.clock, schedule, limit)
    reopen = kwargs.pop("reopen", None)
    events: list[object] = []
    drive(
        runner,
        operanda=MultiSerialOperandum(port, 2, reopen=reopen).split(),  # type: ignore[arg-type]
        reinforcers=[SerialReinforcer(port, i, reopen=reopen) for i in range(2)],  # type: ignore[arg-type]
        clock=port.clock,
        reinforcer_duration=access,
        poll_interval=0.01,
        max_steps=1_000_000,
        on_connection=events.append,
    )
    return runner, events


def _responses(runner: SessionRunner) -> list[tuple[int | None, float | None]]:
    return [
        (e.operandum, e.device_time) for e in runner.session.events if isinstance(e, ResponseEvent)
    ]


@pytest.mark.integration
def test_both_components_are_reinforced_through_one_port() -> None:
    presses = [(t, i % 2, t) for i, t in enumerate(0.1 * k for k in range(1, 13))]
    port = _Port(ManualClock(), presses)
    runner, _ = _drive(port, "Conc(FR2, FR3)")

    assert _responses(runner) == [(op, ts) for _, op, ts in presses]
    assert {c["op"] for c in port.commands} == {0, 1}
    starts = [e.operandum for e in runner.session.events if isinstance(e, ReinforcerStartEvent)]
    assert starts == [c["op"] for c in port.commands]


# Lines that arrive together at 1.0 s, out of the order of the operanda.
_TOGETHER = [(1.0, op, 0.1 * i) for i, op in enumerate([1, 0, 1, 1, 0, 0, 1], start=1)]


@pytest.mark.integration
def test_responses_that_arrive_together_keep_their_order_across_operanda() -> None:
    port = _Port(ManualClock(), _TOGETHER)
    runner, _ = _drive(port, "Conc(FR50, FR50)")

    assert _responses(runner) == [(op, ts) for _, op, ts in _TOGETHER]


@pytest.mark.integration
@pytest.mark.parametrize("access", [0.0, 0.05])
def test_responses_after_the_reinforced_one_come_before_the_end_of_access(access: float) -> None:
    port = _Port(ManualClock(), _TOGETHER)
    runner, _ = _drive(port, "Conc(FR50, FR2)", access=access)

    # The third line completes FR 2 on operandum 1; the rest are not counted.
    assert _responses(runner) == [(op, ts) for _, op, ts in _TOGETHER]
    kinds = [
        type(e)
        for e in runner.session.events
        if isinstance(e, (ResponseEvent, ReinforcerStartEvent, ReinforcerEndEvent))
    ]
    assert kinds == [
        *[ResponseEvent] * 3, ReinforcerStartEvent, *[ResponseEvent] * 4, ReinforcerEndEvent,
    ]  # fmt: skip
    assert [c["op"] for c in port.commands] == [1]


@pytest.mark.integration
@pytest.mark.parametrize("fails", ["read_dies_at", "write_dies_at"])
def test_a_port_that_comes_back_serves_every_operandum(
    monkeypatch: pytest.MonkeyPatch, fails: str
) -> None:
    monkeypatch.setattr(connection, "_spawn", lambda run: run())
    clock = ManualClock()
    before = [(1.0, 1, 0.8), (1.0, 0, 0.9), (1.0, 1, 1.0), (1.0, 0, 1.1)]
    after = [(3.0, 1, 3.0), (3.1, 1, 3.1), (3.2, 0, 3.2), (3.3, 0, 3.3)]
    first = _Port(clock, before, **{fails: 1.0})  # type: ignore[arg-type]
    second = _Port(clock, after)

    def reopen() -> _Port:
        if clock() < 2.0:
            raise OSError(2, "No such file or directory")
        return second

    runner, events = _drive(first, "Conc(FR2, FR2)", reopen=reopen)

    assert _responses(runner) == [(op, ts) for _, op, ts in before + after]
    ports = [e for e in events if isinstance(e, (PortDisconnected, PortReconnected))]
    assert [type(e) for e in ports] == [PortDisconnected, PortReconnected]
    assert all(e.operanda == e.reinforcers == (0, 1) for e in ports)
    assert [c["op"] for c in second.commands] == [1, 0]
    assert first.closed == 1
