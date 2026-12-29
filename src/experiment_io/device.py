"""Drive a device that decides the contingency itself.

Where the contingency is decided is chosen by the researcher: on the host
(the session runner steps the schedule; :func:`experiment_io.drive`) or on
the device (this module). Nothing switches between them on its own. A
schedule the device cannot decide is refused before it starts — before the
caller's ``on_start`` runs and before ``start`` is sent — with a message
that says how to run it on the host instead.

The device speaks JSON lines. Commands: ``load`` (``schedule: {type,
params}`` in the conformance fixture form, ``reinforcer: {op, duration}``,
``stop_after: {reinforcers}``), ``start``, ``stop``, ``report`` and
``probe``; ``sync_pulse`` when the device is to send sync pulses
(:class:`experiment_io.SyncPulses`). Events: ``loaded {firmware}``,
``error {code, msg}``, ``started {ts,
seq}``, ``response``, ``reinforcer_start``, ``reinforcer_end``,
``stopped``, ``report``, ``outcome``, ``sync_pulse_set`` and
``sync_pulse {id, ts, seq}``. Session time is the device clock:
``session_start`` is the ``ts`` of ``started`` and every event carries the
device's time. A log of such a run says ``clock_type = "device"`` and
``decision = "device"``; :func:`check_decision_clock` refuses a pair that
does not belong together.

This module knows the wire format only. Turning a schedule expression into
a ``{type, params}`` spec, and writing the events to a log, are the
caller's (``on_start`` / ``on_event`` / ``on_status``).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .clock import host_clock
from .connection import ConnectionEvent, Connections, PortDisconnected, PortReconnected
from .connection import close_quietly as _close_quietly
from .device_session import EVENT_KINDS, DeviceEvent, DeviceSession, DeviceStatus
from .drain import drain
from .errors import PORT_ERRORS, DeviceDisconnected, raise_port_error
from .sync_pulse import SyncPulse, SyncPulses

__all__ = [
    "DECISIONS",
    "DEVICE_CLOCK_TYPE",
    "SEEDED_ON_DEVICE",
    "SUPPORTED_ON_DEVICE",
    "DeviceEvent",
    "DeviceRun",
    "DeviceStatus",
    "DeviceUnsupportedError",
    "ProbeResult",
    "check_decision_clock",
    "configure_sync_pulses",
    "device_schedule_from_spec",
    "drive_device",
    "probe_fixture",
]

DECISIONS = ("host", "device")
DEVICE_CLOCK_TYPE = "device"
SUPPORTED_ON_DEVICE = ("CRF", "EXT", "FR", "VR", "RR", "FI", "VI", "RI", "FT", "VT", "RT")
SEEDED_ON_DEVICE = ("VR", "RR", "VI", "RI", "VT", "RT")
_REPLY_TIMEOUT_S = 2.0
_POLL_S = 0.001
_SETTLE_S = 0.2

Port = Any
Clock = Callable[[], float]


class DeviceUnsupportedError(ValueError):
    """The schedule cannot be decided on the device; nothing was started."""


def _host_hint(label: str, reason: str) -> str:
    supported = ", ".join(SUPPORTED_ON_DEVICE)
    return (
        f'schedule "{label}" cannot run on the device ({reason}; supported: {supported}); '
        "run it on the host with --decision host"
    )


def check_decision_clock(decision: str, clock_type: str) -> None:
    """Refuse a header whose decision and clock type do not belong together."""
    if decision not in DECISIONS:
        raise ValueError(f"decision must be one of {DECISIONS}, not {decision!r}")
    if decision == "device" and clock_type != DEVICE_CLOCK_TYPE:
        raise ValueError('decision = "device" needs clock_type = "device"')
    if decision == "host" and clock_type == DEVICE_CLOCK_TYPE:
        raise ValueError('decision = "host" runs on the host clock, not clock_type = "device"')


def device_schedule_from_spec(spec: Mapping[str, Any], label: str) -> dict[str, Any]:
    """Return the ``load`` schedule for a conformance spec, or refuse it.

    ``label`` names the schedule in the message (the expression the
    researcher wrote). Every atomic schedule in :data:`SUPPORTED_ON_DEVICE`
    is kept; FR's ``n`` becomes an integer. A random one
    (:data:`SEEDED_ON_DEVICE`) needs ``params.seed``, because the device has
    no entropy source: without it the schedule is refused here, before
    anything starts, rather than by the device.
    """
    kind = spec.get("type")
    if kind not in SUPPORTED_ON_DEVICE:
        raise DeviceUnsupportedError(
            _host_hint(label, f"{kind} is not an atomic schedule this firmware decides")
        )
    params = dict(spec.get("params") or {})
    if kind == "FR":
        n = float(params.get("n", 0))
        if not (n >= 1 and n.is_integer()):
            raise DeviceUnsupportedError(_host_hint(label, "FR needs an integer n >= 1"))
        params["n"] = int(n)
    if kind in SEEDED_ON_DEVICE and params.get("seed") is None:
        raise DeviceUnsupportedError(
            f'schedule "{label}" draws random numbers and the device needs a seed for it; '
            'add @algorithm("fleshler-hoffman", seed=N) to the schedule, '
            "or run it on the host with --decision host"
        )
    return {"type": kind, "params": params}


def _send(port: Port, command: dict[str, Any]) -> None:
    try:
        port.write((json.dumps(command) + "\n").encode())
        drain(port)
    except PORT_ERRORS as exc:
        raise_port_error(exc, "write")


def _wait(clock: Clock, seconds: float) -> None:
    advance = getattr(clock, "advance", None)
    if callable(advance):
        advance(seconds)
    else:
        time.sleep(seconds)


def _read_json(port: Port) -> dict[str, Any] | None:
    try:
        raw = port.readline()
    except PORT_ERRORS as exc:
        raise_port_error(exc, "read")
    text = (raw.decode(errors="replace") if isinstance(raw, bytes) else str(raw)).strip()
    if not text:
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _await(port: Port, clock: Clock, kinds: set[str], timeout_s: float) -> dict[str, Any] | None:
    deadline = clock() + timeout_s
    while clock() < deadline:
        data = _read_json(port)
        if data is None:
            _wait(clock, _POLL_S)
            continue
        if data.get("kind") in kinds:
            return data
    return None


def _quiet(port: Port, clock: Clock) -> None:
    _send(port, {"cmd": "stop"})
    _wait(clock, _SETTLE_S)
    reset = getattr(port, "reset_input_buffer", None)
    if callable(reset):
        reset()


def _error_text(reply: Mapping[str, Any]) -> str:
    code, msg = reply.get("code"), reply.get("msg")
    return f"device error {code}: {msg}" if msg else f"device error {code}"


def _load(port: Port, clock: Clock, label: str, command: dict[str, Any]) -> dict[str, Any]:
    _send(port, command)
    reply = _await(port, clock, {"loaded", "error"}, _REPLY_TIMEOUT_S)
    if reply is None:
        raise OSError("the device did not answer load")
    if reply["kind"] == "error":
        raise DeviceUnsupportedError(_host_hint(label, _error_text(reply)))
    return reply


def configure_sync_pulses(
    port: Port, sync_pulses: SyncPulses, *, clock: Clock | None = None
) -> dict[str, Any]:
    """Ask the device on ``port`` for sync pulses in its next session.

    Call it between sessions. The device sends them from the start of the
    session to its end, whoever decides the contingency, and none in the
    session after that. Returns the device's answer; raises
    :class:`OSError` when it refuses or does not know the command.
    :func:`drive_device` calls this itself.
    """
    clock = clock or time.monotonic
    _send(port, sync_pulses.command())
    reply = _await(port, clock, {"sync_pulse_set", "error"}, _REPLY_TIMEOUT_S)
    if reply is None:
        raise OSError(
            "the device did not answer sync_pulse; its firmware may not send sync pulses"
        )
    if reply["kind"] == "error":
        raise OSError(f"the device refused sync_pulse ({_error_text(reply)})")
    return reply


@dataclass(frozen=True)
class DeviceRun:
    """Outcome of one session decided on the device.

    ``n_reinforcers`` and ``n_responses`` are what was recorded.
    ``reinforcers_exact`` is false when the device may have delivered more,
    because lines were lost or the port was gone. ``device`` is the device's
    last report, or ``None`` when it could not be fetched. ``n_errors``
    counts the ``error`` lines read between ``started`` and the end of the
    session, and ``first_error`` is the ``code`` and ``msg`` of the first one
    (``None`` when there was none). An error does not end the session.
    """

    label: str
    target_reinforcers: int
    reinforcer_duration_s: float
    finished: bool
    n_reinforcers: int
    n_responses: int
    elapsed_s: float
    seq_gaps: int
    decision: str = "device"
    firmware: str | None = None
    session_start: float | None = None
    host_minus_device_ms: list[float] = field(default_factory=list)
    device: dict[str, Any] | None = None
    n_errors: int = 0
    first_error: dict[str, Any] | None = None
    reinforcers_exact: bool = True
    outages: int = 0


class _DevicePort:
    """The port of a device, which can be replaced when it fails.

    Reads return whole lines: a port opened without a timeout hands over
    what has arrived so far.
    """

    def __init__(self, stream: Port, reopen: Callable[[], Port] | None) -> None:
        self.stream = stream
        self.reopen = reopen
        self._partial = b""

    def reconnect(self, stream: Port) -> None:
        self.stream = stream
        self._partial = b""

    def readline(self) -> bytes:
        chunk = self.stream.readline()
        self._partial += chunk if isinstance(chunk, bytes) else str(chunk).encode()
        if not self._partial.endswith(b"\n"):
            return b""
        line, self._partial = self._partial, b""
        return line

    def write(self, data: bytes) -> Any:
        return self.stream.write(data)

    def flush(self) -> None:
        drain(self.stream)

    def reset_input_buffer(self) -> None:
        self._partial = b""
        reset = getattr(self.stream, "reset_input_buffer", None)
        if callable(reset):
            reset()

    def close(self) -> None:
        self.stream.close()


def drive_device(
    open_port: Callable[[], Port],
    schedule: Mapping[str, Any],
    *,
    reinforcers: int,
    reinforcer_duration: float = 0.05,
    clock: Clock | None = None,
    on_start: Callable[[float, str | None], None] | None = None,
    on_event: Callable[[DeviceEvent], None] | None = None,
    max_duration: float = 600.0,
    report_timeout: float = 5.0,
    label: str | None = None,
    reopen: Callable[[], Port] | None = None,
    reconnect_interval: float = 0.5,
    on_status: Callable[[DeviceStatus], None] | None = None,
    sync_pulses: SyncPulses | None = None,
    on_sync_pulse: Callable[[SyncPulse], None] | None = None,
) -> DeviceRun:
    """Load ``schedule`` on the device, run until ``reinforcers``, and fetch its report.

    ``schedule`` is a conformance spec ``{type, params}``; it is checked with
    :func:`device_schedule_from_spec` before the port is opened. An
    ``error`` in answer to ``start`` raises :class:`OSError` with the device's
    code and message, before ``on_start``; errors later in the session are
    counted in the result and do not stop it.
    ``on_start(session_start, firmware)`` runs once the device has started,
    before any event; ``on_event`` receives each response and reinforcer
    edge in order, and ``on_status`` what else happened (see
    :class:`DeviceStatus`). Raises :class:`DeviceUnsupportedError` before
    anything starts when the device cannot decide the schedule.

    With ``sync_pulses`` the device also sends sync pulses to other recording
    devices during the session, and ``on_sync_pulse`` receives each of them,
    in order with the events. A device that cannot is not started
    (:class:`OSError`). A device that restarts during the session sends none
    until it is told to again. By default there are none.

    Only the number of reinforcers and ``max_duration`` (host clock) end the
    session. A device that stops earlier, or restarts, is listened to until
    somebody starts it again; it is never sent ``load`` or ``start`` a second
    time, and the reinforcers of all its runs are added up.

    When the port fails after the start, ``reopen`` is called every
    ``reconnect_interval`` seconds, in a thread and without a limit, until it
    returns the port again. The device is then asked for its report, because
    it may have reached the number and stopped in the meantime. Without
    ``reopen``, and before the start, :class:`experiment_io.DeviceDisconnected`
    is raised; the device may then still be running the schedule on its own.
    """
    if reinforcers < 1:
        raise ValueError("reinforcers must be >= 1")
    name = label if label is not None else str(schedule.get("type"))
    load_schedule = device_schedule_from_spec(schedule, name)  # before the port is touched
    check_decision_clock("device", DEVICE_CLOCK_TYPE)
    clock = clock or host_clock()

    port = _DevicePort(open_port(), reopen)
    failed = False
    loop: _Loop | None = None
    try:
        _quiet(port, clock)
        loaded = _load(
            port,
            clock,
            name,
            {
                "cmd": "load",
                "schedule": load_schedule,
                "reinforcer": {"op": 0, "duration": reinforcer_duration},
                "stop_after": {"reinforcers": reinforcers},
            },
        )
        firmware = loaded.get("firmware")
        firmware = None if firmware is None else str(firmware)
        if sync_pulses is not None:
            configure_sync_pulses(port, sync_pulses, clock=clock)
        _send(port, {"cmd": "start"})
        host_start = clock()
        started = _await(port, clock, {"started", "error"}, _REPLY_TIMEOUT_S)
        if started is None:
            raise OSError("the device did not answer start")
        if started["kind"] == "error":
            raise OSError(f"the device refused start ({_error_text(started)})")
        session_start = float(started["ts"])
        if on_start is not None:
            on_start(session_start, firmware)

        session = DeviceSession(
            target=reinforcers,
            session_start=session_start,
            seq=int(started.get("seq", 0)),
            now=host_start,
            on_event=on_event,
            on_status=on_status,
            on_sync_pulse=on_sync_pulse,
        )
        loop = _Loop(port, clock, session, reconnect_interval, report_timeout)
        loop.run(host_start + max_duration)
        elapsed = clock() - host_start
        session.finish(clock())
        report = loop.last_report()
    except DeviceDisconnected:
        failed = True
        raise
    finally:
        if loop is not None:
            loop.connections.abandon()
        if loop is not None and loop.connections.is_down(port):
            pass  # closed before the first attempt to reopen it
        elif failed or reopen is not None:
            _close_quietly(port)  # the session, or its error, is what to report
        else:
            port.close()

    return DeviceRun(
        label=name,
        target_reinforcers=reinforcers,
        reinforcer_duration_s=reinforcer_duration,
        finished=session.reached,
        n_reinforcers=session.n_reinforcers,
        n_responses=session.n_responses,
        elapsed_s=round(elapsed, 3),
        seq_gaps=session.seq_gaps,
        firmware=firmware,
        session_start=session_start,
        host_minus_device_ms=session.lags_ms,
        device=report,
        n_errors=loop.n_errors,
        first_error=loop.first_error,
        reinforcers_exact=session.exact,
        outages=session.outages,
    )


class _Loop:
    """Read the device's lines from its start to the end of the session."""

    def __init__(
        self,
        port: _DevicePort,
        clock: Clock,
        session: DeviceSession,
        reconnect_interval: float,
        report_timeout: float,
    ) -> None:
        self._port = port
        self._clock = clock
        self._session = session
        self._report_timeout = report_timeout
        self._ask_at: float | None = None  # when to ask for the report
        self._stopped = False  # by the device, or told to
        self._write_error: DeviceDisconnected | None = None
        self.n_errors = 0
        self.first_error: dict[str, Any] | None = None
        self.connections = Connections(
            [port], [], interval=reconnect_interval, notify=self._on_connection
        )

    def _on_connection(self, event: ConnectionEvent) -> None:
        if isinstance(event, PortDisconnected):
            self._session.disconnected(event.error, event.timestamp)
            self._ask_at = None
        elif isinstance(event, PortReconnected):
            self._session.reconnected(event.timestamp, event.timestamp - event.disconnected_at)
            self._ask_at = event.timestamp

    def _command(self, name: str) -> None:
        """Send ``name``; a failure is dealt with once what has arrived is read."""
        try:
            _send(self._port, {"cmd": name})
        except DeviceDisconnected as exc:
            if not self.connections.can_reopen(self._port):
                raise
            self._write_error = exc

    def _read(self) -> dict[str, Any] | None:
        try:
            data = _read_json(self._port)
            error = self._write_error if data is None else None
        except DeviceDisconnected as exc:
            if not self.connections.can_reopen(self._port):
                raise
            data, error = None, self._write_error or exc
        if error is not None:
            self._write_error = None
            self.connections.lost(self._port, error, self._clock())
        return data

    def run(self, deadline: float) -> None:
        session, clock = self._session, self._clock
        while clock() < deadline:
            self.connections.step(clock())
            if self.connections.is_down(self._port):
                if session.reached:
                    return
                _wait(clock, _POLL_S)
                continue
            if self._ask_at is not None and clock() >= self._ask_at:
                self._ask_at = clock() + self._report_timeout
                self._command("report")
            data = self._read()
            if data is None:
                _wait(clock, _POLL_S)
                continue
            kind = data.get("kind")
            if kind == "report":
                self._ask_at = None
                session.report(data)
                if session.reached:
                    return
                continue
            if kind == "error":
                self.n_errors += 1
                if self.first_error is None:
                    self.first_error = {"code": data.get("code"), "msg": data.get("msg")}
            session.handle(data, clock())
            if kind in EVENT_KINDS or kind == "started":
                self._ask_at = None
                self._stopped = False
            if kind == "stopped":
                self._stopped = True
                if session.reached:
                    return
                if not isinstance(data.get("n_reinforcers"), int):
                    self._ask_at = clock()  # it may have delivered more than arrived
            if kind == "reinforcer_end" and session.reached and not self._stopped:
                self._command("stop")  # the device stops itself too
                deadline = min(deadline, clock() + self._report_timeout)

    def last_report(self) -> dict[str, Any] | None:
        """Stop the device if it still runs and fetch its report."""
        if self.connections.is_down(self._port):
            return None
        try:
            if not self._stopped:
                _send(self._port, {"cmd": "stop"})
            _send(self._port, {"cmd": "report"})
            return _await(self._port, self._clock, {"report"}, self._report_timeout)
        except DeviceDisconnected:
            if not self.connections.can_reopen(self._port):
                raise
            return None


@dataclass(frozen=True)
class ProbeResult:
    """Outcome of one conformance fixture sent step by step with ``probe``."""

    name: str
    n_steps: int
    mismatches: list[dict[str, Any]]


def probe_fixture(
    port: Port, fixture: Mapping[str, Any], *, clock: Clock | None = None
) -> ProbeResult:
    """Load the fixture's schedule and compare each ``probe`` outcome with ``expect``."""
    clock = clock or host_clock()
    name = str(fixture.get("name", "?"))
    _quiet(port, clock)
    _load(port, clock, name, {"cmd": "load", "schedule": fixture["schedule"]})
    mismatches: list[dict[str, Any]] = []
    for i, step in enumerate(fixture["steps"]):
        _send(port, {"cmd": "probe", "now": step["now"], "event": step["event"]})
        reply = _await(port, clock, {"outcome", "error"}, _REPLY_TIMEOUT_S)
        got = None if reply is None else {k: v for k, v in reply.items() if k != "kind"}
        if got != step["expect"]:
            mismatches.append({"step": i, "expect": step["expect"], "got": got})
    return ProbeResult(name=name, n_steps=len(fixture["steps"]), mismatches=mismatches)
