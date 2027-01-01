"""Unit tests for ``MagnitudeSensitiveSubject``.

The subject paces its pause and its run from the previous
interreinforcer interval, and the reinforcer duration sets how long one
reinforcer activates responding.
"""

from __future__ import annotations

import statistics

import pytest
from contingency.schedules import FR
from experiment_core import (
    InMemorySink,
    ReinforcementCountExit,
    ReinforcerStartEvent,
    ResponseEvent,
    TimeLimitExit,
)
from session_runner import SessionConfig, SessionRunner

from experiment_io import drive
from experiment_io.hw import Operandum
from experiment_io.hw.backends.virtual import (
    MagnitudeSensitiveSubject,
    ManualClock,
    RecordingReinforcer,
    VirtualOperandum,
)


def _run_fixed_ratio(
    subject: MagnitudeSensitiveSubject, ratio: int, n_reinforcers: int, duration: float
) -> list[float]:
    """Emit responses, reinforcing every ``ratio``-th one with ``duration``."""
    irts = []
    for _ in range(n_reinforcers):
        for _ in range(ratio):
            irts.append(subject.next_irt())
        subject.freeze_for_reinforcer(duration)
    return irts


def test_is_deterministic_under_seed() -> None:
    a = MagnitudeSensitiveSubject(seed=3)
    b = MagnitudeSensitiveSubject(seed=3)
    assert _run_fixed_ratio(a, 7, 50, 2.0) == _run_fixed_ratio(b, 7, 50, 2.0)
    assert (a.t_prev, a.activation, a.elapsed) == (b.t_prev, b.activation, b.elapsed)


def test_different_seeds_give_different_streams() -> None:
    a = MagnitudeSensitiveSubject(seed=0)
    b = MagnitudeSensitiveSubject(seed=1)
    assert _run_fixed_ratio(a, 5, 20, 1.0) != _run_fixed_ratio(b, 5, 20, 1.0)


def test_irts_are_positive() -> None:
    subject = MagnitudeSensitiveSubject(seed=1)
    irts = _run_fixed_ratio(subject, 10, 100, 4.0)
    assert all(irt > 0 for irt in irts)


def test_response_times_are_monotonic_through_the_operandum() -> None:
    clock = ManualClock()
    op = VirtualOperandum(0, MagnitudeSensitiveSubject(seed=2), clock)
    assert isinstance(op, Operandum)
    stamps = []
    for i in range(1, 301):
        stamps.append(op.poll()[0].timestamp)
        if i % 6 == 0:
            op.freeze_for_reinforcer(2.0)
    assert all(b > a for a, b in zip(stamps, stamps[1:], strict=False))


def test_state_changes_only_on_the_reinforcer_notification() -> None:
    subject = MagnitudeSensitiveSubject(t_init=3.0, d_init=1.0, seed=0)
    t_prev, activation = subject.t_prev, subject.activation
    total = sum(subject.next_irt() for _ in range(200))
    assert (subject.t_prev, subject.activation) == (t_prev, activation)
    assert subject.elapsed == pytest.approx(total)
    subject.freeze_for_reinforcer(4.0)
    assert subject.t_prev == pytest.approx(total)
    assert subject.elapsed == 0.0
    assert subject.activation != activation


def test_initial_state_follows_t_init_and_d_init() -> None:
    subject = MagnitudeSensitiveSubject(a_max=150.0, q=2.0, t_init=2.0, d_init=1.0)
    assert subject.t_prev == 2.0
    assert subject.activation == pytest.approx(150.0 * 1.0 / (2.0 + 1.0))
    assert subject.elapsed == 0.0


def test_activation_grows_with_duration_and_stays_below_a_max() -> None:
    values = []
    for d in (0.5, 1.0, 2.0, 4.0, 8.0, 1000.0):
        subject = MagnitudeSensitiveSubject(a_max=150.0, q=2.0, seed=0)
        subject.next_irt()
        subject.freeze_for_reinforcer(d)
        values.append(subject.activation)
    assert all(b > a for a, b in zip(values, values[1:], strict=False))
    assert all(v < 150.0 for v in values)
    assert values[2] == pytest.approx(75.0)  # d == q gives half of a_max


def test_pause_after_reinforcer_scales_with_previous_interval() -> None:
    subject = MagnitudeSensitiveSubject(k=0.5, t0=2.0, cv=0.2, seed=5)
    ratios = []
    for i in range(2000):
        for _ in range(1 + i % 40):
            subject.next_irt()
        subject.freeze_for_reinforcer(2.0)
        expected = 2.0 + 0.5 * subject.t_prev
        ratios.append(subject.next_irt() / expected)
    assert statistics.fmean(ratios) == pytest.approx(1.0, rel=0.10)


def test_run_irt_mean_follows_previous_interval_over_activation() -> None:
    subject = MagnitudeSensitiveSubject(delta=0.25, t_init=100.0, d_init=1.0, seed=4)
    expected = 0.25 * (1.0 + subject.t_prev / subject.activation)
    irts = [subject.next_irt() for _ in range(2000)]
    assert statistics.fmean(irts) == pytest.approx(expected, rel=0.10)
    assert min(irts) >= 0.25


def test_short_interreinforcer_intervals_leave_run_speed_near_delta() -> None:
    # The model must not write a magnitude effect on response speed: while
    # interreinforcer intervals stay short, the run IRTs stay near delta
    # whatever the reinforcer duration.
    for d in (1.0, 2.0, 4.0, 8.0):
        subject = MagnitudeSensitiveSubject(delta=0.25, seed=6)
        runs = []
        for _ in range(400):
            irts = [subject.next_irt() for _ in range(5)]
            runs.extend(irts[1:])  # irts[0] is the pause after the reinforcer
            subject.freeze_for_reinforcer(d)
        assert statistics.fmean(runs) <= 0.25 * 1.2


def test_zero_duration_reinforcer_stops_the_run() -> None:
    subject = MagnitudeSensitiveSubject(seed=0)
    subject.next_irt()
    subject.freeze_for_reinforcer(0.0)
    assert subject.activation == 0.0
    pause = subject.next_irt()
    assert 0 < pause < float("inf")
    assert subject.next_irt() == float("inf")


@pytest.mark.parametrize("count_exit", [False, True])
def test_stopped_subject_produces_no_response_and_no_reinforcer(count_exit: bool) -> None:
    clock = ManualClock()
    exit_condition = ReinforcementCountExit(count=3) if count_exit else TimeLimitExit(limit=600.0)
    runner = SessionRunner(
        SessionConfig(name="stopped", schedule=FR(5), exit_condition=exit_condition),
        sink=InMemorySink(),
        clock=clock,
    )
    runner.start(start_time=clock())
    feeder = RecordingReinforcer(0)

    def run() -> None:
        drive(
            runner,
            [VirtualOperandum(0, MagnitudeSensitiveSubject(seed=0), clock)],
            [feeder],
            clock,
            reinforcer_duration=0.0,
            poll_interval=1.0,
            max_steps=2_000,
        )

    if count_exit:
        # The count is never reached, so only the step limit ends the loop.
        with pytest.raises(RuntimeError, match="did not finish"):
            run()
    else:
        run()
        assert runner.is_finished
        assert clock() == pytest.approx(600.0, abs=1.0)

    events = runner.session.events
    responses = [e for e in events if isinstance(e, ResponseEvent)]
    assert len(responses) == 6  # five for the reinforcer, one ending the pause
    assert sum(isinstance(e, ReinforcerStartEvent) for e in events) == 1
    assert len(feeder.calls) == 1
    assert all(e.timestamp < float("inf") for e in events)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"k": -0.1},
        {"k": 1.0},
        {"delta": 0.0},
        {"a_max": 0.0},
        {"q": 0.0},
        {"t0": -1.0},
        {"cv": -0.1},
        {"t_init": 0.0},
        {"d_init": 0.0},
    ],
)
def test_rejects_invalid_parameters(kwargs: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        MagnitudeSensitiveSubject(**kwargs)


def test_rejects_negative_reinforcer_duration() -> None:
    subject = MagnitudeSensitiveSubject()
    with pytest.raises(ValueError):
        subject.freeze_for_reinforcer(-1.0)
