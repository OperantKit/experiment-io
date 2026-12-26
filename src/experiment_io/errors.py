"""Errors shared by the host loop, the serial backend and the device mode."""

from __future__ import annotations

from typing import Literal, NoReturn

__all__ = ["DeviceDisconnected"]

Operation = Literal["read", "write"]

PORT_ERRORS: tuple[type[Exception], ...] = (OSError,)
"""What a port raises when it fails.

On macOS and Linux, pyserial's ``flush()`` lets the ``termios.error`` of
``tcdrain`` through, and that is not an ``OSError``.
"""
try:
    import termios
except ImportError:  # Windows
    pass
else:
    PORT_ERRORS = (OSError, termios.error)


class DeviceDisconnected(OSError):  # noqa: N818 - states what happened
    """The port to a device failed while it was being read or written.

    ``operation`` says which: ``"read"`` while waiting for the device's
    lines, or ``"write"`` while sending a command, in which case that
    command may not have reached the device. The error the port raised is
    kept as ``__cause__``. :func:`experiment_io.drive` handles this error
    itself for devices that were given a ``reopen`` function.

    A port that only stays silent raises nothing: on the host-decided wire
    format silence is also what a subject that does not respond looks like.
    """

    def __init__(self, message: str, *, operation: Operation = "read") -> None:
        super().__init__(message)
        self.operation: Operation = operation


def raise_port_error(exc: Exception, operation: Operation) -> NoReturn:
    """Raise :class:`DeviceDisconnected` for ``exc``, one of ``PORT_ERRORS`` from a port.

    ``serial.SerialException`` is an ``OSError``, so pyserial does not have
    to be imported to recognise it. What a socket stream raises to say
    "nothing yet" (``BlockingIOError``, and ``TimeoutError`` without an
    ``errno``) is raised as is; a ``TimeoutError`` from the system
    (``ETIMEDOUT``) means the connection is gone.
    """
    if isinstance(exc, (DeviceDisconnected, BlockingIOError)):
        raise exc
    if isinstance(exc, TimeoutError) and exc.errno is None:
        raise exc
    message = f"device disconnected during {operation}: {exc}"
    raise DeviceDisconnected(message, operation=operation) from exc
