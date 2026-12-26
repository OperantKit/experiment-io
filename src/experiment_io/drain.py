"""Wait for a port to take the bytes written to it, but not forever."""

from __future__ import annotations

import errno
import time
from typing import Any

DRAIN_TIMEOUT_S = 1.0
_POLL_S = 0.001


def drain(stream: Any) -> None:
    """Return once ``stream`` has taken what was written to it.

    pyserial's ``flush()`` is ``tcdrain`` on macOS and Linux. It has no
    timeout: when the port is open but the device takes nothing, it does not
    return, and the session would not reach its end condition. A stream that
    tells how much is still queued (pyserial's ``out_waiting``) is therefore
    watched for up to ``DRAIN_TIMEOUT_S`` instead; after that the queued bytes
    are discarded, because closing the port would wait for them as well, and
    the port is reported as failed (``ETIMEDOUT``). Other streams are flushed.
    """
    if not hasattr(stream, "out_waiting"):
        flush = getattr(stream, "flush", None)
        if callable(flush):
            flush()
        return
    deadline = time.monotonic() + DRAIN_TIMEOUT_S
    while stream.out_waiting:
        if time.monotonic() >= deadline:
            discard = getattr(stream, "reset_output_buffer", None)
            if callable(discard):
                discard()
            raise OSError(errno.ETIMEDOUT, f"the port took no bytes for {DRAIN_TIMEOUT_S:g} s")
        time.sleep(_POLL_S)
