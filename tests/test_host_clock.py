"""The default clock of a session on real hardware."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from experiment_io import host_clock
from experiment_io import device


def _resolution(monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    """Make ``time.monotonic`` report ``seconds`` as its resolution."""
    monkeypatch.setattr(
        time, "get_clock_info", lambda name: SimpleNamespace(resolution=seconds)
    )


def test_a_fine_monotonic_clock_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    _resolution(monkeypatch, 1e-9)
    assert host_clock() is time.monotonic


def test_a_monotonic_clock_of_15_6_ms_is_replaced(monkeypatch: pytest.MonkeyPatch) -> None:
    # Windows before Python 3.13: GetTickCount64().
    _resolution(monkeypatch, 0.015625)
    assert host_clock() is time.perf_counter


def test_the_device_run_takes_its_default_from_host_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Asked(Exception):
        pass

    def asked() -> None:
        raise Asked

    monkeypatch.setattr(device, "host_clock", asked)
    with pytest.raises(Asked):
        device.probe_fixture(object(), {})  # type: ignore[arg-type]
