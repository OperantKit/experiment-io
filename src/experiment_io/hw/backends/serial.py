"""Serial-port HAL backend (Arduino-style).

The backend does **not** depend on pyserial at import time. Instead, it
accepts any duplex file-like stream (anything implementing
``readline()`` / ``write()`` / ``flush()``) so that tests can pass an
``io.StringIO`` and so that production callers can pass either a
pyserial ``Serial`` instance or a unix pty / TCP socket wrapper.

Both byte streams (pyserial) and text streams work. Reads accept
``bytes`` or ``str`` lines; writes send UTF-8 ``bytes`` unless the
stream is a text stream (``io.TextIOBase``) or rejects bytes with
``TypeError``, in which case ``str`` is written. A non-blocking read
(pyserial with ``timeout=0``) can return a line cut before its newline;
the operandum keeps the partial line and completes it on a later poll,
so a line is parsed only once its newline has arrived.

Wire format
-----------

Device -> host (one JSON object per line)::

    {"op": <int>, "ts": <float>, "kind": "response"}
    {"kind": "sync_pulse", "id": <int>, "ts": <float>}    (when asked for)

Host -> device (one JSON object per line)::

    {"cmd": "reinforcer", "op": <int>, "duration": <float>}

Only one object may read a port, because each line can be read once. For
several operanda on one port, let :class:`MultiSerialOperandum` read it and
hand each operandum its own lines.

A port that fails while it is read or written (pyserial raises
``SerialException``, an ``OSError``) raises
:class:`experiment_io.DeviceDisconnected`. Give the devices ``reopen``, a
function that opens the port again and returns the new stream, and
:func:`experiment_io.drive` goes on with the session and reopens the port
instead of stopping. Devices on one stream are reopened together, with the
first ``reopen`` found among them.

Use :func:`open_serial` for the convenience case of attaching to a real
``/dev/tty*`` port via pyserial (lazy import — pyserial is optional).
"""

from __future__ import annotations

import io
import json
import logging
from collections.abc import Callable, Collection
from typing import Any, Protocol

from ...drain import drain
from ...errors import PORT_ERRORS, DeviceDisconnected, raise_port_error
from ...sync_pulse import SyncPulse, pulse_from_line
from ..protocols import ResponseSample

logger = logging.getLogger(__name__)


class _LineStream(Protocol):
    def readline(self) -> bytes | str: ...
    def write(self, data: Any) -> Any: ...
    def flush(self) -> None: ...


class _ResponseReader:
    """The one reader of a stream: turns its lines into response samples.

    ``on_sync_pulse`` receives the device's ``sync_pulse`` lines while the
    stream is read. Without it they are skipped, like any other kind.
    """

    def __init__(
        self,
        stream: _LineStream,
        *,
        reopen: Callable[[], _LineStream] | None = None,
        on_sync_pulse: Callable[[SyncPulse], None] | None = None,
    ) -> None:
        self.stream = stream
        self.reopen = reopen
        self._on_sync_pulse = on_sync_pulse
        self._partial: bytes | str = ""
        self._failure: DeviceDisconnected | None = None

    def reconnect(self, stream: _LineStream) -> None:
        """Read from ``stream`` from now on; half a line from the old one is dropped."""
        self.stream = stream
        self._partial = ""
        self._failure = None

    def _next_line(self) -> str | None:
        """Return the next complete line, or ``None`` when none is ready."""
        while True:
            try:
                chunk = self.stream.readline()
            except PORT_ERRORS as exc:
                raise_port_error(exc, "read")
            if not chunk:
                return None
            if self._partial:
                if isinstance(chunk, bytes) and isinstance(self._partial, str):
                    chunk = self._partial.encode("utf-8") + chunk
                elif isinstance(chunk, str) and isinstance(self._partial, bytes):
                    chunk = self._partial.decode("utf-8", errors="replace") + chunk
                else:
                    chunk = self._partial + chunk  # type: ignore[operator]
                self._partial = ""
            newline = b"\n" if isinstance(chunk, bytes) else "\n"
            if not chunk.endswith(newline):  # type: ignore[arg-type]
                self._partial = chunk
                return None
            if isinstance(chunk, bytes):
                return chunk.decode("utf-8", errors="replace")
            return chunk

    def _accepts(self, op: int) -> bool:
        """Say whether responses on operandum ``op`` are read or dropped."""
        raise NotImplementedError

    def _read(self) -> list[ResponseSample]:
        """Return the accepted responses that have arrived, in that order.

        When the port fails after some were read, they are returned and the
        next call raises the :class:`~experiment_io.DeviceDisconnected`.
        """
        if self._failure is not None:
            raise self._failure
        samples: list[ResponseSample] = []
        while True:
            try:
                line = self._next_line()
            except DeviceDisconnected as exc:
                if not samples:
                    raise
                self._failure = exc
                break
            if line is None:
                break
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                logger.warning("%s: skipping malformed line: %r", type(self).__name__, line)
                continue
            if not isinstance(payload, dict):
                logger.warning(
                    "%s: skipping non-object payload: %r", type(self).__name__, payload
                )
                continue
            if payload.get("kind") == "sync_pulse" and self._on_sync_pulse is not None:
                pulse = pulse_from_line(payload)
                if pulse is not None:
                    self._on_sync_pulse(pulse)
            if payload.get("kind") != "response":
                continue
            try:
                op = int(payload["op"])
                ts = float(payload["ts"])
            except (KeyError, TypeError, ValueError):
                logger.warning(
                    "%s: skipping payload with bad fields: %r",
                    type(self).__name__,
                    payload,
                )
                continue
            if not self._accepts(op):
                continue
            samples.append(
                ResponseSample(operandum_index=op, timestamp=ts)
            )
        return samples

    def close(self) -> None:
        close = getattr(self.stream, "close", None)
        if callable(close):
            close()


class SerialOperandum(_ResponseReader):
    """Operandum that reads JSONL response events from a stream.

    It drops the lines of other operanda. When the stream carries several
    that are all used, read it with :class:`MultiSerialOperandum` instead.
    ``on_sync_pulse`` receives the device's ``sync_pulse`` lines.
    """

    def __init__(
        self,
        stream: _LineStream,
        operandum_index: int,
        *,
        reopen: Callable[[], _LineStream] | None = None,
        on_sync_pulse: Callable[[SyncPulse], None] | None = None,
    ) -> None:
        super().__init__(stream, reopen=reopen, on_sync_pulse=on_sync_pulse)
        self.operandum_index = operandum_index

    def _accepts(self, op: int) -> bool:
        return op == self.operandum_index

    def poll(self) -> list[ResponseSample]:
        """Return the responses that have arrived.

        When the port fails after some were read, they are returned and the
        next call raises the :class:`~experiment_io.DeviceDisconnected`.
        """
        return self._read()


class MultiSerialOperandum(_ResponseReader):
    """Reads one stream that carries the responses of ``n_operanda`` operanda.

    :meth:`split` returns the operanda to pass to :func:`experiment_io.drive`,
    one for each ``op`` from 0 to ``n_operanda - 1``. Pair each with a
    :class:`SerialReinforcer` of the same index. Lines with another ``op`` are
    dropped, with one warning for each such ``op``. Reconnecting keeps the
    responses that were read and not returned yet. ``on_sync_pulse`` receives
    the device's ``sync_pulse`` lines, each once.
    """

    def __init__(
        self,
        stream: _LineStream,
        n_operanda: int,
        *,
        reopen: Callable[[], _LineStream] | None = None,
        on_sync_pulse: Callable[[SyncPulse], None] | None = None,
    ) -> None:
        if n_operanda < 1:
            raise ValueError(f"n_operanda must be >= 1, got {n_operanda}")
        super().__init__(stream, reopen=reopen, on_sync_pulse=on_sync_pulse)
        self.n_operanda = n_operanda
        # Read but not returned yet, in the order of arrival.
        self._waiting: list[ResponseSample] = []
        self._unknown: set[int] = set()

    def split(self) -> list[_MultiSerialChild]:
        return [_MultiSerialChild(i, self) for i in range(self.n_operanda)]

    def _accepts(self, op: int) -> bool:
        if 0 <= op < self.n_operanda:
            return True
        if op not in self._unknown:
            self._unknown.add(op)
            logger.warning(
                "MultiSerialOperandum: dropping the responses on operandum %d; "
                "the operanda are 0 to %d",
                op,
                self.n_operanda - 1,
            )
        return False

    def poll_in_order(self, wanted: Collection[int]) -> list[ResponseSample]:
        """Return the responses on the ``wanted`` operanda in the order of arrival.

        When the port has failed, what arrived before is returned first; the
        :class:`~experiment_io.DeviceDisconnected` is raised once nothing on
        the ``wanted`` operanda is left.
        """
        failure: DeviceDisconnected | None = None
        try:
            self._waiting.extend(self._read())
        except DeviceDisconnected as exc:
            failure = exc
        found = [s for s in self._waiting if s.operandum_index in wanted]
        if failure is not None and not found:
            raise failure
        self._waiting = [s for s in self._waiting if s.operandum_index not in wanted]
        return found


class _MultiSerialChild:
    """One operandum of a :class:`MultiSerialOperandum`."""

    def __init__(self, operandum_index: int, parent: MultiSerialOperandum) -> None:
        self.operandum_index = operandum_index
        self._parent = parent

    @property
    def stream(self) -> _LineStream:
        return self._parent.stream

    @property
    def reopen(self) -> Callable[[], _LineStream] | None:
        return self._parent.reopen

    def reconnect(self, stream: _LineStream) -> None:
        """Let every operandum of this port read from ``stream`` from now on."""
        self._parent.reconnect(stream)

    def poll(self) -> list[ResponseSample]:
        """Return the responses on this operandum that have arrived."""
        return self._parent.poll_in_order((self.operandum_index,))

    def close(self) -> None:
        self._parent.close()


class SerialReinforcer:
    """Reinforcer that emits a JSONL command line per delivery."""

    def __init__(
        self,
        stream: _LineStream,
        operandum_index: int,
        *,
        reopen: Callable[[], _LineStream] | None = None,
    ) -> None:
        self.stream = stream
        self.operandum_index = operandum_index
        self.reopen = reopen
        self._text = isinstance(stream, io.TextIOBase)

    def reconnect(self, stream: _LineStream) -> None:
        """Write to ``stream`` from now on."""
        self.stream = stream
        self._text = isinstance(stream, io.TextIOBase)

    def _write_line(self, line: str) -> None:
        if self._text:
            self.stream.write(line)
            return
        try:
            self.stream.write(line.encode("utf-8"))
        except TypeError:
            self._text = True
            self.stream.write(line)

    def deliver(self, duration: float) -> None:
        cmd = {
            "cmd": "reinforcer",
            "op": self.operandum_index,
            "duration": float(duration),
        }
        try:
            self._write_line(json.dumps(cmd) + "\n")
            drain(self.stream)
        except PORT_ERRORS as exc:
            raise_port_error(exc, "write")

    def close(self) -> None:
        close = getattr(self.stream, "close", None)
        if callable(close):
            close()


def open_serial(port: str, baud: int = 115200, timeout: float = 0.0) -> Any:
    """Open a real serial port via pyserial (lazy import).

    Raises a clear ``ImportError`` if pyserial is not installed.
    Returned object is a pyserial ``Serial`` instance and can be passed
    directly to ``SerialOperandum`` / ``SerialReinforcer``.
    """
    try:
        import serial as _pyserial  # type: ignore
    except ImportError as exc:  # pragma: no cover - exercised manually
        raise ImportError(
            "pyserial is required for open_serial(); install with "
            "`pip install pyserial`."
        ) from exc
    return _pyserial.Serial(port=port, baudrate=baud, timeout=timeout)


__all__ = [
    "MultiSerialOperandum",
    "SerialOperandum",
    "SerialReinforcer",
    "open_serial",
]
