"""Choice of the host clock for sessions on real hardware."""

from __future__ import annotations

import time
from collections.abc import Callable

_COARSE_S = 1e-3


def host_clock() -> Callable[[], float]:
    """Return a monotonic clock that is fine enough to time a session.

    This is ``time.monotonic``, unless its resolution is coarser than 1 ms: on
    Windows, Python 3.11 reads it from ``GetTickCount64()``, which moves in
    steps of about 15.6 ms, and a 50 ms reinforcer is then logged as 62 to
    78 ms. In that case it is ``time.perf_counter``.

    The two clocks have different zero points. Call this once per session and
    take every time of that session from the result.
    """
    if time.get_clock_info("monotonic").resolution > _COARSE_S:
        return time.perf_counter
    return time.monotonic
