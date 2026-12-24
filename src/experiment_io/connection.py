"""Keep a session going while the port to a device is gone.

:func:`~experiment_io.drive` uses this module for devices that carry a
``reopen`` function. Devices on the same stream are one connection: when it
fails, the old stream is closed and ``reopen`` is called until it returns a
new one, which is then handed to every device of that connection. The loop
goes on in the meantime, because closing and opening happen in a thread.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from .errors import DeviceDisconnected

__all__ = [
    "ConnectionEvent",
    "PortDisconnected",
    "PortReconnected",
    "ReinforcerUndelivered",
]

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PortDisconnected:
    """The port behind ``operanda`` and ``reinforcers`` (indices) failed.

    ``timestamp`` is the session time at which the host noticed. Responses
    made from then until :class:`PortReconnected` may not have been recorded.
    ``error`` says whether a read or a write failed, and why.
    """

    timestamp: float
    operanda: tuple[int, ...]
    reinforcers: tuple[int, ...]
    error: DeviceDisconnected


@dataclass(frozen=True)
class PortReconnected:
    """The port behind ``operanda`` and ``reinforcers`` was opened again.

    ``disconnected_at`` is the ``timestamp`` of the matching
    :class:`PortDisconnected`.
    """

    timestamp: float
    operanda: tuple[int, ...]
    reinforcers: tuple[int, ...]
    disconnected_at: float


@dataclass(frozen=True)
class ReinforcerUndelivered:
    """The command for a scheduled reinforcer did not go out; it is not repeated.

    ``attempted`` is true when writing the command is what failed, in which
    case the device may still have received it, and false when the port was
    already gone.
    """

    timestamp: float
    reinforcer: int
    attempted: bool


ConnectionEvent = PortDisconnected | PortReconnected | ReinforcerUndelivered


def _spawn(run: Callable[[], None]) -> None:
    threading.Thread(target=run, name="experiment-io-reopen", daemon=True).start()


class _Attempt:
    """One call of ``reopen``, which may outlive the session that made it."""

    def __init__(self, reopen: Callable[[], Any], old: Any) -> None:
        self._reopen = reopen
        self._old = old
        self._lock = threading.Lock()
        self._abandoned = False
        self.done = False
        self.stream: Any = None
        self.error: Exception | None = None

    def run(self) -> None:
        # The old stream first: it can hold a lock that the new one needs.
        if self._old is not None:
            close_quietly(self._old)
        stream, error = None, None
        try:
            stream = self._reopen()
        except Exception as exc:  # noqa: BLE001 - whatever it is, the session goes on
            error = exc
        with self._lock:
            self.stream, self.error, self.done = stream, error, True
            abandoned = self._abandoned
        if abandoned and stream is not None:
            close_quietly(stream)

    def abandon(self) -> None:
        with self._lock:
            self._abandoned = True
            done = self.done
        if done and self.stream is not None:
            close_quietly(self.stream)


@dataclass(eq=False)
class _Connection:
    stream: Any
    reopen: Callable[[], Any] | None = None
    devices: list[Any] = field(default_factory=list)
    operanda: list[int] = field(default_factory=list)
    reinforcers: list[int] = field(default_factory=list)
    disconnected_at: float | None = None
    attempt: _Attempt | None = None
    next_attempt_at: float = float("-inf")
    last_error: str | None = None


class Connections:
    """The reopenable connections behind the devices of one session."""

    def __init__(
        self,
        operanda: Sequence[object],
        reinforcers: Sequence[object],
        *,
        interval: float,
        notify: Callable[[ConnectionEvent], None] | None,
    ) -> None:
        self._interval = interval
        self._notify = notify if notify is not None else lambda _event: None
        by_stream: dict[int, _Connection] = {}
        self._of: dict[int, _Connection] = {}
        for devices, indices in ((operanda, "operanda"), (reinforcers, "reinforcers")):
            for index, device in enumerate(devices):
                stream = getattr(device, "stream", None)
                if stream is None or not callable(getattr(device, "reconnect", None)):
                    continue
                conn = by_stream.setdefault(id(stream), _Connection(stream))
                conn.devices.append(device)
                getattr(conn, indices).append(index)
                if conn.reopen is None:
                    conn.reopen = getattr(device, "reopen", None)
                self._of[id(device)] = conn
        self._all = [c for c in by_stream.values() if c.reopen is not None]
        self._of = {key: c for key, c in self._of.items() if c.reopen is not None}

    def can_reopen(self, device: object) -> bool:
        return id(device) in self._of

    def is_down(self, device: object) -> bool:
        conn = self._of.get(id(device))
        return conn is not None and conn.disconnected_at is not None

    def operanda_with(self, device: object) -> list[int]:
        """Return the indices of the operanda on the same connection as ``device``."""
        return self._of[id(device)].operanda

    def lost(self, device: object, error: DeviceDisconnected, now: float) -> None:
        """Record that the port of ``device`` failed and begin to reopen it."""
        conn = self._of[id(device)]
        conn.disconnected_at = now
        self._notify(
            PortDisconnected(now, tuple(conn.operanda), tuple(conn.reinforcers), error)
        )
        self.step(now)

    def undelivered(self, reinforcer: int, now: float, *, attempted: bool) -> None:
        self._notify(ReinforcerUndelivered(now, reinforcer, attempted))

    def step(self, now: float) -> None:
        """Take over the ports that are open again and start the attempts that are due."""
        for conn in self._all:
            if conn.disconnected_at is None:
                continue
            if conn.attempt is None and now >= conn.next_attempt_at:
                assert conn.reopen is not None
                conn.next_attempt_at = now + self._interval
                conn.attempt = _Attempt(conn.reopen, conn.stream)
                conn.stream = None
                _spawn(conn.attempt.run)
            if conn.attempt is not None and conn.attempt.done:
                attempt, conn.attempt = conn.attempt, None
                if attempt.error is None:
                    self._restore(conn, attempt.stream, now)
                elif str(attempt.error) != conn.last_error:
                    conn.last_error = str(attempt.error)
                    logger.warning("could not reopen the port, trying again: %s", attempt.error)

    def _restore(self, conn: _Connection, stream: Any, now: float) -> None:
        for device in conn.devices:
            device.reconnect(stream)
        assert conn.disconnected_at is not None
        event = PortReconnected(
            now, tuple(conn.operanda), tuple(conn.reinforcers), conn.disconnected_at
        )
        conn.stream, conn.disconnected_at, conn.last_error = stream, None, None
        self._notify(event)

    def abandon(self) -> None:
        """Give up the attempts under way; a port that opens later is closed again."""
        for conn in self._all:
            if conn.attempt is not None:
                conn.attempt.abandon()


def close_quietly(device: object) -> None:
    """Close ``device``, logging an ``OSError`` instead of raising it."""
    close = getattr(device, "close", None)
    if not callable(close):
        return
    try:
        close()
    except OSError as exc:
        logger.warning("closing a port failed: %s", exc)
