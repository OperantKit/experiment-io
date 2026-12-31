"""The host side of the apparatus wire format, over a child process and over TCP.

``_APPARATUS`` is a small apparatus in its own process: it answers ``start``
with ``ready`` and one response per 20 ms, and each ``reinforcer`` with
``reinforcer_done``. The example lines are those of the format's description,
``docs/en/apparatus-wire.md`` of contingency-rs.
"""

from __future__ import annotations

import io
import json
import logging
import socket
import sys
import threading
import time
from collections.abc import Callable, Iterator

import pytest
from contingency import ScheduleBuilder
from experiment_core import ReinforcementCountExit
from session_runner import SessionConfig, SessionRunner

from experiment_io import DeviceDisconnected, drive, host_clock
from experiment_io.hw import Operandum, Reinforcer, ResponseSample
from experiment_io.hw.backends.hil_bridge import DEFAULT_BINARY, HilBridge, _resolve_binary

HOST_EXAMPLES = """\
{"type":"start","session_id":"s1"}
{"type":"reinforcer","time":4.0,"operandum":"left","channel":"food","duration":3.0,"magnitude":1.0,"label":"SR+"}
{"type":"reinforcer","time":9.5,"channel":"food"}
{"type":"stimulus","time":0.0,"stimulus":"house_light","on":true}
{"type":"stop"}
"""  # noqa: E501
APPARATUS_EXAMPLES = """\
{"type":"ready","time":0.0}
{"type":"response","time":1.25,"operandum":"left"}
{"type":"reinforcer_done","time":7.0,"channel":"food"}
{"type":"error","message":"unknown reinforcer channel: \\"water\\""}
"""

_APPARATUS = """
import json, sys, threading, time
def say(**message):
    sys.stdout.write(json.dumps(message) + "\\n")
    sys.stdout.flush()
def respond():
    for i in range(1, 500):
        time.sleep(0.02)
        say(type="response", time=i * 0.02, operandum="left")
for line in sys.stdin:
    message = json.loads(line)
    if message["type"] == "start":
        say(type="ready", time=0.0)
        threading.Thread(target=respond, daemon=True).start()
    elif message["type"] == "reinforcer":
        say(type="reinforcer_done", time=message["time"], channel=message["channel"])
    elif message["type"] == "stop":
        break
"""
_SILENT = "import time; time.sleep(30)"


class _Sent:
    """The stream that the bridge writes to."""

    def __init__(self, fails: bool = False) -> None:
        self.lines: list[bytes] = []
        self.fails = fails
        self.closed = False

    def write(self, data: bytes) -> int:
        if self.fails:
            raise BrokenPipeError(32, "Broken pipe")
        self.lines.append(data)
        return len(data)

    def flush(self) -> None: ...

    def close(self) -> None:
        self.closed = True

    @property
    def messages(self) -> list[dict[str, object]]:
        return [json.loads(line) for line in self.lines]


class _Lines:
    """The stream that the bridge reads: ``lines``, then silence until ``end()``."""

    def __init__(self, *lines: str) -> None:
        self._left = [(line + "\n").encode() for line in lines]
        self._over = threading.Event()

    def readline(self) -> bytes:
        if self._left:
            return self._left.pop(0)
        self._over.wait(10)
        return b""

    def end(self) -> None:
        self._over.set()

    def close(self) -> None: ...


READY = '{"type":"ready","time":0.0}'


@pytest.fixture
def connect() -> Iterator[Callable[..., tuple[HilBridge, _Lines, _Sent]]]:
    opened: list[tuple[HilBridge, _Lines]] = []

    def make(*lines: str, **kwargs: object) -> tuple[HilBridge, _Lines, _Sent]:
        reader, writer = _Lines(READY, *lines), _Sent()
        settings: dict[str, object] = {"operanda": ("left", "right"), "clock": lambda: 4.0}
        settings |= kwargs
        bridge = HilBridge(reader=reader, writer=writer, **settings)  # type: ignore[arg-type]
        opened.append((bridge, reader))
        return bridge, reader, writer

    yield make
    for bridge, reader in opened:
        reader.end()
        bridge.stop()


def _poll(bridge: HilBridge | Operandum, n: int) -> list[ResponseSample]:
    """Poll until ``n`` responses have come, for up to 5 s."""
    samples: list[ResponseSample] = []
    deadline = time.monotonic() + 5
    while len(samples) < n and time.monotonic() < deadline:
        samples += bridge.poll()
        time.sleep(0.001)
    return samples


# --- the format ------------------------------------------------------------


def test_reads_every_apparatus_example(
    connect: Callable[..., tuple[HilBridge, _Lines, _Sent]], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    reader, writer = _Lines(*APPARATUS_EXAMPLES.splitlines()), _Sent()
    bridge = HilBridge(reader=reader, writer=writer, operanda=("left",))
    bridge.start()
    assert _poll(bridge, 1) == [ResponseSample(operandum_index=0, timestamp=1.25)]
    reader.end()
    with pytest.raises(DeviceDisconnected):
        while True:
            assert bridge.poll() == []
    assert 'unknown reinforcer channel: "water"' in caplog.text
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]


def test_writes_the_host_examples(
    connect: Callable[..., tuple[HilBridge, _Lines, _Sent]],
) -> None:
    now = iter([4.0, 0.0])
    bridge, reader, writer = connect(session_id="s1", clock=lambda: next(now))
    bridge.start()
    bridge.deliver(0, 3.0)
    bridge.set_stimulus("house_light", True)
    reader.end()
    bridge.stop()
    start, reinforcer, _, stimulus, stop = map(json.loads, HOST_EXAMPLES.splitlines())
    # ``drive`` gives a duration and no magnitude or label; the format has them optional.
    del reinforcer["magnitude"], reinforcer["label"]
    assert writer.messages == [start, reinforcer, stimulus, stop]
    assert all(line.endswith(b"\n") for line in writer.lines)


def test_lines_it_cannot_use_are_skipped(
    connect: Callable[..., tuple[HilBridge, _Lines, _Sent]], caplog: pytest.LogCaptureFixture
) -> None:
    bridge, _, _ = connect(
        "not json",
        "[1, 2]",
        '{"event":"response","op":0,"ts":1.0}',
        '{"type":"response","time":"x","operandum":"left"}',
        '{"type":"response","time":1.0}',
        '{"type":"response","time":1.0,"operandum":0}',
        "",
        '{"type":"new_in_a_later_version"}',
        '{"type":"response","time":2.0,"operandum":"right","extra":1}',
    )
    bridge.start()
    assert _poll(bridge, 1) == [ResponseSample(operandum_index=1, timestamp=2.0)]
    skipped = [r for r in caplog.records if "cannot read" in r.getMessage()]
    assert len(skipped) == 6


def test_an_undeclared_operandum_is_dropped_with_one_warning(
    connect: Callable[..., tuple[HilBridge, _Lines, _Sent]], caplog: pytest.LogCaptureFixture
) -> None:
    other = '{"type":"response","time":1.0,"operandum":"middle"}'
    bridge, _, _ = connect(other, other, '{"type":"response","time":2.0,"operandum":"left"}')
    bridge.start()
    assert [s.timestamp for s in _poll(bridge, 1)] == [2.0]
    assert caplog.text.count("middle") == 1


def test_text_streams_work() -> None:
    writer = io.StringIO()
    bridge = HilBridge(reader=io.StringIO(APPARATUS_EXAMPLES), writer=writer, operanda="left")
    bridge.start()
    assert json.loads(writer.getvalue()) == {"type": "start", "session_id": "default"}
    assert len(_poll(bridge, 1)) == 1
    bridge.stop()


# --- waiting ---------------------------------------------------------------


def test_poll_returns_at_once_when_the_program_is_silent(
    connect: Callable[..., tuple[HilBridge, _Lines, _Sent]],
) -> None:
    script = "print('" + READY + "', flush=True); " + _SILENT
    bridge = HilBridge(binary=sys.executable, args=["-c", script], operanda=["left"])
    bridge.start()
    results: list[object] = []
    poll = threading.Thread(target=lambda: results.append(bridge.poll()), daemon=True)
    poll.start()
    poll.join(2.0)
    returned = not poll.is_alive()
    bridge.stop()
    assert returned
    assert results == [[]]


def test_start_waits_for_ready() -> None:
    script = "import time; time.sleep(0.3); " + _APPARATUS
    bridge = HilBridge(binary=sys.executable, args=["-c", script], operanda=["left"])
    before = time.monotonic()
    bridge.start()
    assert time.monotonic() - before >= 0.3
    bridge.stop()


def test_start_gives_up_without_ready() -> None:
    bridge = HilBridge(binary=sys.executable, args=["-c", _SILENT], operanda=["left"])
    with pytest.raises(TimeoutError, match="ready"):
        bridge.start(timeout=0.1)
    bridge.stop()


def test_start_says_so_when_the_program_ends_before_ready() -> None:
    bridge = HilBridge(binary=sys.executable, args=["-c", "pass"], operanda=["left"])
    with pytest.raises(DeviceDisconnected):
        bridge.start()
    bridge.stop()


def test_responses_that_come_with_ready_are_kept(
    connect: Callable[..., tuple[HilBridge, _Lines, _Sent]],
) -> None:
    line = '{"type":"response","time":0.0,"operandum":"left"}'
    reader = _Lines(line, READY, line)
    bridge = HilBridge(reader=reader, writer=_Sent(), operanda=["left"])
    bridge.start()
    assert len(_poll(bridge, 2)) == 2
    reader.end()
    bridge.stop()


@pytest.mark.parametrize(
    "use",
    [
        lambda b: b.poll(),
        lambda b: b.deliver(0, 1.0),
        lambda b: b.set_stimulus("house_light", True),
    ],
)
def test_using_the_bridge_before_start_is_an_error(
    connect: Callable[..., tuple[HilBridge, _Lines, _Sent]], use: Callable[[HilBridge], object]
) -> None:
    bridge, _, writer = connect()
    with pytest.raises(RuntimeError, match="start"):
        use(bridge)
    assert writer.lines == []


# --- the end ---------------------------------------------------------------


def test_the_end_of_the_program_is_not_silence(
    connect: Callable[..., tuple[HilBridge, _Lines, _Sent]],
) -> None:
    bridge, reader, _ = connect('{"type":"response","time":1.0,"operandum":"left"}')
    bridge.start()
    reader.end()
    assert len(_poll(bridge, 1)) == 1  # what arrived before comes first
    with pytest.raises(DeviceDisconnected) as caught:
        _poll(bridge, 1)
    assert caught.value.operation == "read"


def test_a_failed_write_is_a_disconnect(
    connect: Callable[..., tuple[HilBridge, _Lines, _Sent]],
) -> None:
    bridge, _, writer = connect()
    bridge.start()
    writer.fails = True
    with pytest.raises(DeviceDisconnected) as caught:
        bridge.deliver(0, 1.0)
    assert caught.value.operation == "write"


def test_stop_lets_the_program_end_by_itself_and_can_be_repeated() -> None:
    bridge = HilBridge(binary=sys.executable, args=["-c", _APPARATUS], operanda=["left"])
    bridge.start()
    bridge.stop()
    assert bridge.process is not None
    assert bridge.process.returncode == 0
    bridge.stop()


def test_stop_terminates_a_program_that_does_not_end() -> None:
    bridge = HilBridge(binary=sys.executable, args=["-c", _SILENT], operanda=["left"])
    bridge.stop()
    assert bridge.process is not None
    assert bridge.process.returncode not in (None, 0)


# --- in a session ----------------------------------------------------------


def test_views_satisfy_the_protocols_and_keep_the_order_of_arrival(
    connect: Callable[..., tuple[HilBridge, _Lines, _Sent]],
) -> None:
    bridge, _, writer = connect(
        '{"type":"response","time":1.0,"operandum":"right"}',
        '{"type":"response","time":2.0,"operandum":"left"}',
        '{"type":"response","time":3.0,"operandum":"right"}',
        channel=("food", "water"),
    )
    left, right = bridge.split()
    feeders = bridge.reinforcers()
    assert isinstance(left, Operandum)
    assert all(isinstance(f, Reinforcer) for f in feeders)
    bridge.start()
    assert [s.timestamp for s in _poll(left, 1)] == [2.0]
    assert [s.timestamp for s in _poll(right, 2)] == [1.0, 3.0]
    feeders[1].deliver(0.5)
    assert writer.messages[-1] == {
        "type": "reinforcer",
        "time": 4.0,
        "operandum": "right",
        "channel": "water",
        "duration": 0.5,
    }


def _run_fr3(bridge: HilBridge, clock: Callable[[], float]) -> SessionRunner:
    runner = SessionRunner(
        SessionConfig(
            name="hil",
            schedule=ScheduleBuilder.fr(3),
            exit_condition=ReinforcementCountExit(count=2),
        ),
        clock=clock,
    )
    bridge.start()
    runner.start(start_time=clock())
    drive(
        runner,
        bridge.split(),
        bridge.reinforcers(),
        clock,
        reinforcer_duration=0.01,
        max_duration=20.0,
        max_steps=100_000,
    )
    return runner


def test_drive_runs_a_session_over_a_child_process() -> None:
    clock = host_clock()
    bridge = HilBridge(
        binary=sys.executable, args=["-c", _APPARATUS], operanda=["left"], clock=clock
    )
    runner = _run_fr3(bridge, clock)
    assert (runner.state_name, runner.reinforcement_count) == ("FINISHED", 2)
    assert bridge.process is not None
    assert bridge.process.returncode == 0  # ``drive`` closed the devices


def test_drive_runs_a_session_over_tcp() -> None:
    received: list[dict[str, object]] = []
    over = threading.Event()

    def respond(conn: socket.socket) -> None:
        while not over.wait(0.02):
            conn.sendall(b'{"type":"response","time":1.0,"operandum":"left"}\n')

    def serve(server: socket.socket) -> None:
        conn, _ = server.accept()
        with conn, conn.makefile("rb") as lines:
            for line in lines:
                message = json.loads(line)
                received.append(message)
                if message["type"] == "stop":
                    over.set()
                    return
                if message["type"] == "start":
                    conn.sendall((READY + "\n").encode())
                    threading.Thread(target=respond, args=(conn,), daemon=True).start()

    with socket.create_server(("127.0.0.1", 0)) as server:
        thread = threading.Thread(target=serve, args=(server,), daemon=True)
        thread.start()
        with socket.create_connection(server.getsockname()) as sock:
            clock = host_clock()
            bridge = HilBridge(
                reader=sock.makefile("rb"),
                writer=sock.makefile("wb"),
                operanda=["left"],
                clock=clock,
            )
            runner = _run_fr3(bridge, clock)
        thread.join(5)
    assert (runner.state_name, runner.reinforcement_count) == ("FINISHED", 2)
    assert [m["type"] for m in received] == ["start", "reinforcer", "reinforcer", "stop"]


# --- settings --------------------------------------------------------------


def test_resolve_binary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPERANTKIT_HIL_BINARY", "/from/env")
    assert _resolve_binary("/explicit") == "/explicit"
    assert _resolve_binary(None) == "/from/env"
    monkeypatch.delenv("OPERANTKIT_HIL_BINARY")
    assert _resolve_binary(None) == DEFAULT_BINARY == "contingency-hil"


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ({"operanda": []}, "operand"),
        ({"operanda": ["left", "left"]}, "operand"),
        ({"operanda": ["left", "right"], "channel": ["food"]}, "channel"),
        ({"operanda": ["left"], "writer": None}, "writer"),
        ({"operanda": ["left"], "binary": "contingency-hil"}, "binary"),
    ],
)
def test_settings_that_do_not_fit_are_refused(settings: dict[str, object], message: str) -> None:
    streams: dict[str, object] = {"reader": io.StringIO(), "writer": io.StringIO()}
    with pytest.raises(ValueError, match=message):
        HilBridge(**(streams | settings))  # type: ignore[arg-type]


def test_one_text_stream_for_both_directions_is_refused() -> None:
    near, far = socket.socketpair()
    with near, far, near.makefile("rw") as both, pytest.raises(ValueError, match="two streams"):
        HilBridge(reader=both, writer=both, operanda=["left"])
