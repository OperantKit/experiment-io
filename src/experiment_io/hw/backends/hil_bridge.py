"""An apparatus in another process, over two streams of lines.

The bridge is the host side of the apparatus wire format, one JSON object
per line, told apart by ``type``. The format is described in contingency-rs:
https://github.com/OperantKit/contingency-rs/blob/main/docs/en/apparatus-wire.md
The host runs the schedule. The apparatus reports responses and presents
reinforcers; ``contingency-hil`` of contingency-rs is one without hardware.

The lines go over the standard input and output of a program that the bridge
starts (``binary``), or over any two streams (``reader`` and ``writer``),
such as those of a TCP socket. A thread reads them, so that
:meth:`HilBridge.poll` returns at once when nothing has arrived.

The apparatus stamps a response with its own clock. That time is kept in
``ResponseSample.timestamp`` as a record; :func:`experiment_io.drive` gives
the session the host's ``clock()`` at the moment it hands the response over.
"""

from __future__ import annotations

import contextlib
import io
import json
import logging
import os
import subprocess
import threading
import time
from collections.abc import Callable, Collection, Sequence
from queue import Empty, SimpleQueue
from typing import Any, Protocol

from ...clock import host_clock
from ...errors import PORT_ERRORS, DeviceDisconnected, raise_port_error
from ..protocols import ResponseSample

logger = logging.getLogger(__name__)

DEFAULT_BINARY = "contingency-hil"
"""The program to start, looked up on ``PATH``, when neither ``binary`` nor
the environment variable ``OPERANTKIT_HIL_BINARY`` names one."""

STOP_TIMEOUT_S = 1.0
"""How long :meth:`HilBridge.stop` waits for the apparatus to end by itself."""


class _Reader(Protocol):
    def readline(self) -> bytes | str: ...
    def close(self) -> None: ...


class _Writer(Protocol):
    def write(self, data: Any) -> Any: ...
    def flush(self) -> None: ...
    def close(self) -> None: ...


def _resolve_binary(binary: str | None) -> str:
    return binary or os.environ.get("OPERANTKIT_HIL_BINARY") or DEFAULT_BINARY


def _pump(reader: _Reader, lines: SimpleQueue[bytes | str | DeviceDisconnected]) -> None:
    """Put every line of ``reader`` in ``lines``, and last of all why there are no more."""
    failure = DeviceDisconnected("the apparatus closed its stream")
    try:
        while line := reader.readline():
            lines.put(line)
    except (OSError, ValueError) as exc:  # ValueError: the stream was closed
        failure = DeviceDisconnected(f"device disconnected during read: {exc}")
        failure.__cause__ = exc
    lines.put(failure)


class HilBridge:
    """The host side of an apparatus in another process.

    Call :meth:`start`, pass :meth:`split` and :meth:`reinforcers` to
    :func:`experiment_io.drive`, which calls :meth:`stop` when it ends.

    Parameters
    ----------
    binary, args:
        The program to start and its arguments. Without ``binary`` it is the
        one that ``OPERANTKIT_HIL_BINARY`` names, or else ``contingency-hil``.
        What the program writes to standard error is not redirected.
    operanda:
        The names of the operanda, in the order of their indices in the
        session. The apparatus has to be set up with the same names. A
        response on another name is dropped, with one warning for each name.
    channel:
        The name of the device that presents the reinforcers: one for all
        operanda, or one for each.
    reader, writer:
        Streams to use instead of starting a program, of ``bytes`` or of
        text. ``reader.readline()`` waits for a line and returns an empty one
        at the end. For a TCP socket without a timeout, pass
        ``sock.makefile("rb")`` and ``sock.makefile("wb")``.
    session_id:
        Sent with ``start``.
    clock:
        The clock that stamps what the host sends; pass the one that
        ``drive`` gets. :func:`experiment_io.host_clock` when omitted.
    """

    def __init__(
        self,
        binary: str | None = None,
        args: Sequence[str] = (),
        *,
        operanda: str | Sequence[str],
        channel: str | Sequence[str] = "food",
        reader: _Reader | None = None,
        writer: _Writer | None = None,
        session_id: str = "default",
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.operanda = (operanda,) if isinstance(operanda, str) else tuple(operanda)
        if not self.operanda or len(set(self.operanda)) != len(self.operanda):
            raise ValueError(f"operanda must be one or more different names, got {operanda!r}")
        self.channels = (
            (channel,) * len(self.operanda) if isinstance(channel, str) else tuple(channel)
        )
        if len(self.channels) != len(self.operanda):
            raise ValueError(
                f"channel must be one name or one for each operandum "
                f"(got {len(self.channels)} for {len(self.operanda)})"
            )
        if (reader is None) != (writer is None):
            raise ValueError("reader and writer go together")
        if reader is not None and (binary is not None or args):
            raise ValueError("give either binary and args, or reader and writer")
        if isinstance(reader, io.TextIOBase) and id(reader) == id(writer):
            # Writing to a text stream discards what it has read ahead.
            raise ValueError("pass two streams, one to read and one to write")

        self.session_id = session_id
        self._clock = clock if clock is not None else host_clock()
        self.process: subprocess.Popen[bytes] | None = None
        if reader is None or writer is None:
            self.process = subprocess.Popen(  # noqa: S603 - the caller names the program
                [_resolve_binary(binary), *args],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
            )
            assert self.process.stdout is not None
            assert self.process.stdin is not None
            reader, writer = self.process.stdout, self.process.stdin
        self._reader: _Reader = reader
        self._writer: _Writer = writer
        self._text = isinstance(writer, io.TextIOBase)

        self._ready = False
        self._stopped = False
        self._failure: DeviceDisconnected | None = None
        # Read but not returned yet, in the order of arrival.
        self._waiting: list[ResponseSample] = []
        self._unknown: set[str] = set()
        self._lines: SimpleQueue[bytes | str | DeviceDisconnected] = SimpleQueue()
        self._thread = threading.Thread(
            target=_pump, args=(reader, self._lines), name="experiment-io-hil", daemon=True
        )
        self._thread.start()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self, timeout: float = 10.0) -> None:
        """Send ``start`` and wait until the apparatus says that it is ready.

        The apparatus reports nothing before ``start``, and a program can take
        a while to come up; start the session clock after this returns.
        Raises :class:`TimeoutError` when there is no ``ready`` within
        ``timeout`` seconds.
        """
        self._send({"type": "start", "session_id": self.session_id})
        deadline = time.monotonic() + timeout
        while not self._ready:
            if self._failure is not None:
                raise self._failure
            try:
                self._take(self._lines.get(timeout=max(0.0, deadline - time.monotonic())))
            except Empty:
                raise TimeoutError(
                    f"no `ready` from the apparatus within {timeout:g} s of `start`"
                ) from None

    def stop(self) -> None:
        """End the session, close both streams and wait for the program to end.

        A program that has not ended after ``STOP_TIMEOUT_S`` is terminated.
        Calling it again does nothing.
        """
        if self._stopped:
            return
        self._stopped = True
        try:
            self._send({"type": "stop"})
        except OSError as exc:
            logger.warning("HilBridge: could not send stop: %s", exc)
        with contextlib.suppress(OSError):
            self._writer.close()
        if self.process is not None:
            try:
                self.process.wait(STOP_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                logger.warning("HilBridge: the program did not end after stop; terminating it")
                self.process.terminate()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    self.process.wait(STOP_TIMEOUT_S)
        self._thread.join(STOP_TIMEOUT_S)
        if self._thread.is_alive():
            # Closing a stream that another thread is reading would wait for it.
            logger.warning("HilBridge: the apparatus did not close its stream after stop")
            return
        with contextlib.suppress(OSError):
            self._reader.close()

    # ------------------------------------------------------------------
    # Devices for ``drive``
    # ------------------------------------------------------------------

    def split(self) -> list[_HilOperandum]:
        """Return the operanda, in the order of ``operanda``."""
        return [_HilOperandum(i, self) for i in range(len(self.operanda))]

    def reinforcers(self) -> list[_HilReinforcer]:
        """Return the reinforcer device of each operandum, in the same order."""
        return [_HilReinforcer(i, self) for i in range(len(self.operanda))]

    # ------------------------------------------------------------------
    # I/O
    # ------------------------------------------------------------------

    def poll(self) -> list[ResponseSample]:
        """Return the responses that have arrived, without waiting for more.

        When the apparatus has closed its stream, what arrived before is
        returned first and the next call raises
        :class:`~experiment_io.DeviceDisconnected`.
        """
        return self.poll_in_order(range(len(self.operanda)))

    def poll_in_order(self, wanted: Collection[int]) -> list[ResponseSample]:
        """Return the responses on the ``wanted`` operanda in the order of arrival."""
        self._require_started()
        with contextlib.suppress(Empty):
            while True:
                self._take(self._lines.get_nowait())
        found = [s for s in self._waiting if s.operandum_index in wanted]
        if self._failure is not None and not found and not self._stopped:
            raise self._failure
        self._waiting = [s for s in self._waiting if s.operandum_index not in wanted]
        return found

    def deliver(self, operandum: int, duration: float) -> None:
        """Present the reinforcer of the operandum with this index for ``duration`` seconds."""
        self._require_started()
        self._send(
            {
                "type": "reinforcer",
                "time": self._clock(),
                "operandum": self.operanda[operandum],
                "channel": self.channels[operandum],
                "duration": float(duration),
            }
        )

    def set_stimulus(self, stimulus: str, on: bool) -> None:
        """Switch the stimulus with this name on or off."""
        self._require_started()
        self._send(
            {"type": "stimulus", "time": self._clock(), "stimulus": stimulus, "on": bool(on)}
        )

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _require_started(self) -> None:
        if not self._ready:
            raise RuntimeError("call start() first; the apparatus does nothing before it")

    def _send(self, message: dict[str, Any]) -> None:
        line = json.dumps(message) + "\n"
        try:
            self._writer.write(line if self._text else line.encode("utf-8"))
            self._writer.flush()
        except PORT_ERRORS as exc:
            raise_port_error(exc, "write")

    def _take(self, line: bytes | str | DeviceDisconnected) -> None:
        """Act on one line, or on the end of them."""
        if isinstance(line, DeviceDisconnected):
            self._failure = line
            return
        text = line.decode("utf-8", errors="replace") if isinstance(line, bytes) else line
        if not text.strip():
            return
        try:
            message = json.loads(text)
            kind = message["type"]
            if kind == "ready":
                self._ready = True
            elif kind == "response":
                self._respond(message["operandum"], message["time"])
            elif kind == "error":
                logger.error("HilBridge: the apparatus reports: %s", message["message"])
            else:  # ``reinforcer_done``, or a type that this version does not know
                logger.debug("HilBridge: %s", text.strip())
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            logger.warning("HilBridge: cannot read line %r: %r", text.strip(), exc)

    def _respond(self, name: object, at: object) -> None:
        if not isinstance(name, str) or isinstance(at, bool) or not isinstance(at, int | float):
            raise TypeError("`operandum` has to be a string and `time` a number")
        timestamp = float(at)
        if name in self.operanda:
            self._waiting.append(ResponseSample(self.operanda.index(name), timestamp))
        elif name not in self._unknown:
            self._unknown.add(name)
            logger.warning(
                "HilBridge: dropping the responses on operandum %r; the operanda are %s",
                name,
                ", ".join(map(repr, self.operanda)),
            )


class _HilOperandum:
    """One operandum of a :class:`HilBridge`."""

    def __init__(self, operandum_index: int, parent: HilBridge) -> None:
        self.operandum_index = operandum_index
        self._parent = parent  # ``drive`` polls the operanda of one parent together

    def poll(self) -> list[ResponseSample]:
        """Return the responses on this operandum that have arrived."""
        return self._parent.poll_in_order((self.operandum_index,))

    def close(self) -> None:
        """End the session of the whole apparatus."""
        self._parent.stop()


class _HilReinforcer:
    """The reinforcer device of one operandum of a :class:`HilBridge`."""

    def __init__(self, operandum_index: int, parent: HilBridge) -> None:
        self.operandum_index = operandum_index
        self._parent = parent

    def deliver(self, duration: float) -> None:
        """Present the reinforcer for ``duration`` seconds."""
        self._parent.deliver(self.operandum_index, duration)

    def close(self) -> None:
        """End the session of the whole apparatus."""
        self._parent.stop()


__all__ = ["DEFAULT_BINARY", "HilBridge"]
