"""A serial port that goes away in the middle of a session.

Fake ports follow pyserial opened with ``timeout=0``: ``readline()`` returns
``b""`` when nothing is there. ``serial.SerialException`` is an ``OSError``
subclass, so the fakes raise ``_SerialException(OSError)`` and the tests do
not need pyserial.
"""

from __future__ import annotations

import io
import json
import os
import pickle
import threading
import time

import pytest
from contingency.schedules.ratio import CRF
from experiment_core import ReinforcerEndEvent, ReinforcerStartEvent

from experiment_io import DeviceDisconnected, drive
from experiment_io.device import _DevicePort, _send, drive_device, probe_fixture
from experiment_io.hw.backends.serial import SerialOperandum, SerialReinforcer
from experiment_io.hw.backends.virtual import ManualClock

from .test_clock_domain import _runner
from .test_device import _FakeDevicePort

_GONE = "[Errno 6] Device not configured"


class _SerialException(OSError):  # noqa: N818 - named after pyserial's class
    """Stands in for ``serial.SerialException``."""


class _HostPort:
    """Presses every 300 ms; after ``dies_at`` reads and/or writes raise."""

    def __init__(
        self,
        clock: ManualClock,
        *,
        dies_at: float = 1.0,
        read_fails: bool = True,
        write_fails: bool = True,
        close_fails: bool = False,
    ) -> None:
        self.clock = clock
        self.dies_at = dies_at
        self.read_fails = read_fails
        self.write_fails = write_fails
        self.close_fails = close_fails
        self.commands: list[dict[str, object]] = []
        self.closed = 0
        self._next = 0.3

    def _dead(self) -> bool:
        return self.clock() >= self.dies_at

    def readline(self) -> bytes:
        if self._dead() and self.read_fails:
            raise _SerialException(f"read failed: {_GONE}")
        if self.clock() < self._next:
            return b""
        line = {"op": 0, "ts": self._next, "kind": "response"}
        self._next += 0.3
        return (json.dumps(line) + "\n").encode()

    def write(self, data: bytes) -> int:
        if self._dead() and self.write_fails:
            raise _SerialException(f"write failed: {_GONE}")
        self.commands.append(json.loads(data.decode()))
        return len(data)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.closed += 1
        if self.close_fails:
            raise _SerialException("close failed")


def _drive_host(clock: ManualClock, port: _HostPort, **kwargs: object) -> object:
    runner = _runner(clock, CRF(), 20)
    drive(
        runner,
        operanda=[SerialOperandum(port, operandum_index=0)],
        reinforcers=[SerialReinforcer(port, operandum_index=0)],
        clock=clock,
        is_concurrent=False,
        last_reinforced_operandum=lambda: 0,
        max_steps=50_000,
        **kwargs,  # type: ignore[arg-type]
    )
    return runner


@pytest.mark.unit
def test_device_disconnected_is_an_oserror_that_names_the_operation() -> None:
    error = DeviceDisconnected("device disconnected during write: gone", operation="write")

    assert isinstance(error, OSError)
    assert error.operation == "write"
    assert "gone" in str(error)
    copy = pickle.loads(pickle.dumps(error))
    assert (copy.operation, str(copy)) == ("write", str(error))


@pytest.mark.integration
def test_drive_stops_when_the_read_fails() -> None:
    clock = ManualClock()
    port = _HostPort(clock)

    with pytest.raises(DeviceDisconnected, match="Device not configured") as err:
        _drive_host(clock, port, reinforcer_duration=0.05)

    assert err.value.operation == "read"
    assert isinstance(err.value.__cause__, _SerialException)
    assert clock() == pytest.approx(1.0, abs=0.01)
    assert port.closed >= 1


@pytest.mark.integration
def test_drive_stops_when_the_read_fails_during_reinforcer_access() -> None:
    clock = ManualClock()
    port = _HostPort(clock, dies_at=0.4)

    with pytest.raises(DeviceDisconnected) as err:
        _drive_host(clock, port, reinforcer_duration=0.5)

    assert err.value.operation == "read"
    assert len(port.commands) == 1


@pytest.mark.integration
def test_drive_stops_when_the_reinforcer_command_cannot_be_written() -> None:
    clock = ManualClock()
    port = _HostPort(clock, dies_at=0.3, read_fails=False)
    runner = _runner(clock, CRF(), 20)

    with pytest.raises(DeviceDisconnected, match="Device not configured") as err:
        drive(
            runner,
            operanda=[SerialOperandum(port, operandum_index=0)],
            reinforcers=[SerialReinforcer(port, operandum_index=0)],
            clock=clock,
            is_concurrent=False,
            last_reinforced_operandum=lambda: 0,
            max_steps=50_000,
        )

    assert err.value.operation == "write"
    assert isinstance(err.value.__cause__, _SerialException)
    assert port.commands == []
    kinds = [type(e) for e in runner.session.events]  # type: ignore[attr-defined]
    assert kinds.count(ReinforcerStartEvent) == 1
    assert kinds.count(ReinforcerEndEvent) == 0


@pytest.mark.integration
def test_a_close_that_fails_does_not_hide_the_disconnect() -> None:
    clock = ManualClock()
    port = _HostPort(clock, close_fails=True)

    with pytest.raises(DeviceDisconnected):
        _drive_host(clock, port, reinforcer_duration=0.05)

    assert port.closed == 2  # the operandum and the reinforcer were both closed


@pytest.mark.integration
def test_a_close_that_fails_after_a_normal_end_is_still_reported() -> None:
    clock = ManualClock()
    port = _HostPort(clock, dies_at=1e9, close_fails=True)

    with pytest.raises(_SerialException, match="close failed"):
        _drive_host(clock, port, reinforcer_duration=0.05, max_duration=0.5)


@pytest.mark.integration
def test_a_silent_port_is_not_taken_for_a_disconnect() -> None:
    """No line for an hour is also what a subject that does not respond looks like."""
    clock = ManualClock()
    port = _HostPort(clock, dies_at=1e9)
    port._next = 1e9

    _drive_host(clock, port, max_duration=3600.0, poll_interval=1.0)

    assert clock() == pytest.approx(3600.0, abs=1.0)


@pytest.mark.unit
@pytest.mark.parametrize(
    "no_data_yet",
    [TimeoutError("timed out"), BlockingIOError(35, "Resource temporarily unavailable")],
)
def test_no_data_yet_errors_of_a_socket_stream_are_not_disconnects(no_data_yet: OSError) -> None:
    class _Stream(io.BytesIO):
        def readline(self, *args: object) -> bytes:  # type: ignore[override]
            raise no_data_yet

    with pytest.raises(OSError) as err:
        SerialOperandum(_Stream(), operandum_index=0).poll()
    assert err.value is no_data_yet


@pytest.mark.unit
def test_a_connection_timed_out_by_the_system_is_a_disconnect() -> None:
    class _Stream(io.BytesIO):
        def readline(self, *args: object) -> bytes:  # type: ignore[override]
            raise TimeoutError(60, "Operation timed out")

    with pytest.raises(DeviceDisconnected):
        SerialOperandum(_Stream(), operandum_index=0).poll()


@pytest.mark.unit
def test_a_text_stream_write_that_fails_is_a_disconnect() -> None:
    class _Stream(io.StringIO):
        def write(self, data: str) -> int:
            raise BrokenPipeError(32, "Broken pipe")

    with pytest.raises(DeviceDisconnected) as err:
        SerialReinforcer(_Stream(), operandum_index=0).deliver(0.5)
    assert err.value.operation == "write"


@pytest.mark.unit
def test_a_flush_that_fails_is_a_disconnect() -> None:
    class _Stream(io.BytesIO):
        def flush(self) -> None:
            raise _SerialException(f"write failed: {_GONE}")

    with pytest.raises(DeviceDisconnected) as err:
        SerialReinforcer(_Stream(), operandum_index=0).deliver(0.5)
    assert err.value.operation == "write"


class _DyingDevicePort(_FakeDevicePort):
    """The device-mode fake; the named operation raises once the clock passes ``dies_at``."""

    def __init__(
        self,
        clock: ManualClock,
        *,
        dies_at: float,
        read_fails: bool = False,
        write_fails: bool = False,
        close_fails: bool = False,
    ) -> None:
        super().__init__(clock)
        self.dies_at = dies_at
        self.read_fails = read_fails
        self.write_fails = write_fails
        self.close_fails = close_fails

    def readline(self) -> bytes:
        if self.read_fails and self.clock() >= self.dies_at:
            raise _SerialException(f"read failed: {_GONE}")
        return super().readline()

    def write(self, data: bytes) -> int:
        if self.write_fails and self.clock() >= self.dies_at:
            raise _SerialException(f"write failed: {_GONE}")
        return super().write(data)

    def close(self) -> None:
        super().close()
        if self.close_fails:
            raise _SerialException("close failed")


_CRF = {"type": "CRF", "params": {}}


@pytest.mark.integration
@pytest.mark.parametrize("close_fails", [False, True])
def test_drive_device_stops_when_the_read_fails(close_fails: bool) -> None:
    clock = ManualClock()
    port = _DyingDevicePort(clock, dies_at=1.5, read_fails=True, close_fails=close_fails)
    events: list[object] = []

    with pytest.raises(DeviceDisconnected, match="Device not configured") as err:
        drive_device(lambda: port, _CRF, reinforcers=20, clock=clock, on_event=events.append)

    assert err.value.operation == "read"
    assert isinstance(err.value.__cause__, _SerialException)
    assert events  # what arrived before the disconnect was handed over
    assert port.closed == 1


@pytest.mark.integration
def test_drive_device_stops_when_a_command_cannot_be_written() -> None:
    clock = ManualClock()
    port = _DyingDevicePort(clock, dies_at=1.0, write_fails=True)

    with pytest.raises(DeviceDisconnected) as err:
        drive_device(lambda: port, _CRF, reinforcers=20, clock=clock, max_duration=2.0)

    assert err.value.operation == "write"
    assert port.closed == 1


@pytest.mark.integration
def test_drive_device_disconnected_before_start_never_calls_on_start() -> None:
    clock = ManualClock()
    port = _DyingDevicePort(clock, dies_at=0.0, read_fails=True)
    starts: list[object] = []

    with pytest.raises(DeviceDisconnected):
        drive_device(
            lambda: port, _CRF, reinforcers=1, clock=clock, on_start=lambda *a: starts.append(a)
        )
    assert starts == []
    assert port.closed == 1


@pytest.mark.integration
def test_probe_fixture_reports_a_disconnect() -> None:
    clock = ManualClock()
    port = _DyingDevicePort(clock, dies_at=0.0, write_fails=True)

    with pytest.raises(DeviceDisconnected):
        probe_fixture(port, {"name": "x", "schedule": _CRF, "steps": []}, clock=clock)


@pytest.mark.integration
def test_a_device_that_does_not_answer_load_is_not_called_disconnected() -> None:
    clock = ManualClock()

    class _Mute(_FakeDevicePort):
        def readline(self) -> bytes:
            return b""

    with pytest.raises(OSError, match="did not answer load") as err:
        drive_device(lambda: _Mute(clock), _CRF, reinforcers=1, clock=clock)
    assert not isinstance(err.value, DeviceDisconnected)


class _DrainFailsPort(_HostPort):
    """pyserial on macOS and Linux: ``write()`` is accepted, ``flush()`` calls ``tcdrain``.

    ``termios.error`` is not an ``OSError``.
    """

    def __init__(self, clock: ManualClock, error: type[Exception]) -> None:
        super().__init__(clock, dies_at=0.0, read_fails=False, write_fails=False)
        self.error = error

    def flush(self) -> None:
        raise self.error(6, "Device not configured")


@pytest.mark.unit
def test_a_port_that_goes_away_while_draining_is_a_disconnect() -> None:
    termios = pytest.importorskip("termios")
    port = _DrainFailsPort(ManualClock(), termios.error)

    with pytest.raises(DeviceDisconnected, match="Device not configured") as err:
        SerialReinforcer(port, operandum_index=0).deliver(0.05)

    assert err.value.operation == "write"
    assert isinstance(err.value.__cause__, termios.error)


@pytest.mark.unit
def test_a_device_command_that_fails_while_draining_is_a_disconnect() -> None:
    termios = pytest.importorskip("termios")
    port = _DrainFailsPort(ManualClock(), termios.error)

    with pytest.raises(DeviceDisconnected, match="Device not configured") as err:
        _send(port, {"cmd": "start"})  # type: ignore[arg-type]

    assert err.value.operation == "write"


class _StalledPort(_HostPort):
    """A port that is open but whose device takes nothing: the bytes stay queued."""

    def __init__(self, clock: ManualClock) -> None:
        super().__init__(clock, dies_at=0.0, read_fails=False, write_fails=False)
        self.out_waiting = 0
        self.discarded = 0

    def write(self, data: bytes) -> int:
        self.out_waiting += len(data)
        return len(data)

    def flush(self) -> None:
        pytest.fail("tcdrain has no timeout and would not return")

    def reset_output_buffer(self) -> None:
        self.discarded += self.out_waiting
        self.out_waiting = 0


@pytest.mark.unit
def test_a_port_that_takes_no_bytes_is_a_disconnect_and_does_not_block() -> None:
    port = _StalledPort(ManualClock())
    before = time.monotonic()

    with pytest.raises(DeviceDisconnected, match="took no bytes") as err:
        SerialReinforcer(port, operandum_index=0).deliver(0.05)

    assert err.value.operation == "write"
    assert time.monotonic() - before < 5.0
    assert port.discarded > 0  # otherwise closing the port would wait for them


@pytest.mark.unit
def test_a_device_command_to_a_port_that_takes_no_bytes_does_not_block() -> None:
    port = _DevicePort(_StalledPort(ManualClock()), None)  # type: ignore[arg-type]

    with pytest.raises(DeviceDisconnected, match="took no bytes") as err:
        _send(port, {"cmd": "report"})

    assert err.value.operation == "write"


@pytest.mark.unit
def test_a_real_terminal_nobody_reads_does_not_block() -> None:
    serial = pytest.importorskip("serial")
    pty = pytest.importorskip("pty")
    tty = pytest.importorskip("tty")
    master, slave = pty.openpty()
    tty.setraw(slave)
    port = serial.Serial(os.ttyname(slave), 115200, timeout=0)
    outcome: list[BaseException | None] = []

    def send() -> None:
        try:
            _send(port, {"cmd": "report"})
            outcome.append(None)
        except DeviceDisconnected as exc:
            outcome.append(exc)

    sender = threading.Thread(target=send, daemon=True)
    sender.start()
    sender.join(5.0)
    blocked = sender.is_alive()
    if blocked:
        os.read(master, 4096)
        sender.join(5.0)
    port.close()
    os.close(master)
    os.close(slave)
    assert not blocked
    assert len(outcome) == 1
