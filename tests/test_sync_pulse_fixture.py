"""The reference for other implementations of :class:`SyncPulses`.

``fixtures/sync_pulses.tsv`` holds what this package answers to a set of
settings: that it refuses them, or the first intervals it draws. The Rust crate
in ``crates/experiment-io`` is tested against the same file.

Write the file anew with ``UPDATE_FIXTURES=1 pytest tests/test_sync_pulse_fixture.py``.
"""

from __future__ import annotations

import os
from itertools import islice
from pathlib import Path
from typing import Any

from experiment_io import SyncPulses

FIXTURE = Path(__file__).parent / "fixtures" / "sync_pulses.tsv"

_SHOWN = 40
_SUMMED = 10_000

_NAN, _INF = float("nan"), float("inf")

# mode, interval, width, seed
_SETTINGS: list[tuple[Any, float, float, int]] = [
    ("random", 5.0, 0.05, 7),
    ("random", 5.0, 0.05, 0),
    ("random", 5.0, 0.05, 2**32 - 1),
    ("random", 0.02, 0.001, 1),
    ("random", 0.123456, 0.00617, 42),
    ("random", 1000.0, 50.0, 3),
    ("random", 1.0, 0.05, 11),
    ("fixed", 0.25, 0.01, 0),
    ("fixed", 0.1, 0.05, 9),
    ("fixed", 1000.0, 500.0, 0),
    ("fixed", 0.0025005, 0.001, 0),
    ("random", 0.9, 0.05, 0),
    ("random", 0.99999, 0.05, 0),
    ("fixed", 0.09, 0.05, 0),
    ("fixed", 0.099999, 0.05, 0),
    ("random", 5.0, 0.0005, 0),
    ("random", 5.0, 0.0009999, 0),
    ("random", 0.0005, 0.001, 0),
    ("random", 1000.5, 0.05, 0),
    ("fixed", 1000.5, 1000.5, 0),
    ("random", 0.0, 0.05, 0),
    ("random", -5.0, 0.05, 0),
    ("random", 5.0, -0.05, 0),
    ("random", _NAN, 0.05, 0),
    ("random", 5.0, _NAN, 0),
    ("random", _INF, 0.05, 0),
    ("random", 5.0, _INF, 0),
    ("fixed", -_INF, 0.05, 0),
]


def _answer(mode: Any, interval: float, width: float, seed: int) -> str:
    try:
        pulses = SyncPulses(mode=mode, interval=interval, width=width, seed=seed)
    except ValueError:
        return "refused\t-"
    values = list(islice(pulses.intervals_us(), _SUMMED))
    return f"{sum(values)}\t{' '.join(map(str, values[:_SHOWN]))}"


def _table() -> str:
    rows = [f"mode\tinterval\twidth\tseed\tsum_us_of_{_SUMMED}\tfirst_intervals_us"]
    rows += [
        f"{mode}\t{interval!r}\t{width!r}\t{seed}\t{_answer(mode, interval, width, seed)}"
        for mode, interval, width, seed in _SETTINGS
    ]
    return "\n".join(rows) + "\n"


def test_the_reference_is_what_this_package_answers() -> None:
    table = _table()
    if os.environ.get("UPDATE_FIXTURES"):
        FIXTURE.parent.mkdir(exist_ok=True)
        FIXTURE.write_text(table, encoding="utf-8", newline="\n")
    assert [row for row in table.splitlines() if row != row.rstrip()] == []
    assert FIXTURE.read_text(encoding="utf-8") == table
