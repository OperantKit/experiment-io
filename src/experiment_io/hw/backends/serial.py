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

Host -> device (one JSON object per line)::

    {"cmd": "reinforcer", "op": <int>, "duration": <float>}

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
from collections.abc import Callable
from typing import Any, Protocol

from ...errors import DeviceDisconnected, raise_port_error
from ..protocols import ResponseSample

logger = logging.getLogger(__name__)


class _LineStream(Protocol):
    def readline(self) -> bytes | str: ...
    def write(self, data: Any) -> Any: ...
    def flush(self) -> None: ...


class SerialOperandum:
    """Operandum that reads JSONL response events from a stream."""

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
            except OSError as exc:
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

    def poll(self) -> list[ResponseSample]:
        """Return the responses that have arrived.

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
                logger.warning("SerialOperandum: skipping malformed line: %r", line)
                continue
            if not isinstance(payload, dict):
                logger.warning(
                    "SerialOperandum: skipping non-object payload: %r", payload
                )
                continue
            if payload.get("kind") != "response":
                continue
            try:
                op = int(payload["op"])
                ts = float(payload["ts"])
            except (KeyError, TypeError, ValueError):
                logger.warning(
                    "SerialOperandum: skipping payload with bad fields: %r",
                    payload,
                )
                continue
            if op != self.operandum_index:
                continue
            samples.append(
                ResponseSample(operandum_index=op, timestamp=ts)
            )
        return samples

    def close(self) -> None:
        close = getattr(self.stream, "close", None)
        if callable(close):
            close()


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
            flush = getattr(self.stream, "flush", None)
            if callable(flush):
                flush()
        except OSError as exc:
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
    "SerialOperandum",
    "SerialReinforcer",
    "open_serial",
]
