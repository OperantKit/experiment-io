"""Tests for the virtual subject of discrete-trial procedures."""

from __future__ import annotations

import math

import pytest

from experiment_io.hw.backends.trial_subject import TrialSubject


def test_accuracy_one_always_chooses_the_correct_comparison() -> None:
    subject = TrialSubject(accuracy=1.0, seed=3)
    assert [subject.choose(3, correct) for correct in (0, 1, 2) * 20] == [0, 1, 2] * 20


def test_accuracy_zero_never_does_and_uses_every_other_comparison() -> None:
    subject = TrialSubject(accuracy=0.0, seed=3)
    assert {subject.choose(3, 1) for _ in range(100)} == {0, 2}


def test_accuracy_is_the_proportion_of_correct_choices() -> None:
    subject = TrialSubject(accuracy=0.8, seed=1)
    hits = sum(subject.choose(4, 2) == 2 for _ in range(5000))
    assert hits / 5000 == pytest.approx(0.8, abs=0.02)


def test_go_nogo_is_correct_by_responding_and_by_withholding() -> None:
    right, wrong = TrialSubject(accuracy=1.0), TrialSubject(accuracy=0.0)
    assert right.responds(go=True) and not right.responds(go=False)
    assert not wrong.responds(go=True) and wrong.responds(go=False)


def test_latency_stays_inside_the_window_and_is_exponential_without_one() -> None:
    subject = TrialSubject(rate_hz=0.1, seed=0)
    assert all(0 < subject.latency(5.0) < 5.0 for _ in range(2000))
    free = TrialSubject(rate_hz=2.0, seed=0)
    mean = sum(free.latency() for _ in range(5000)) / 5000
    assert mean == pytest.approx(0.5, rel=0.05)


def test_the_same_seed_gives_the_same_behavior() -> None:
    def run(seed: int) -> list[tuple[int, float]]:
        subject = TrialSubject(accuracy=0.5, seed=seed)
        return [(subject.choose(3, 0), subject.latency(5.0)) for _ in range(20)]

    assert run(7) == run(7)
    assert run(7) != run(8)


@pytest.mark.parametrize("accuracy", [-0.1, 1.1, math.nan])
def test_accuracy_outside_zero_to_one_is_refused(accuracy: float) -> None:
    with pytest.raises(ValueError, match="accuracy"):
        TrialSubject(accuracy=accuracy)


@pytest.mark.parametrize("rate", [0.0, -1.0, math.inf, math.nan])
def test_a_rate_that_is_not_positive_and_finite_is_refused(rate: float) -> None:
    with pytest.raises(ValueError, match="rate_hz"):
        TrialSubject(rate_hz=rate)


def test_a_choice_needs_two_comparisons_and_a_correct_one_among_them() -> None:
    subject = TrialSubject()
    with pytest.raises(ValueError, match="n_comparisons"):
        subject.choose(1, 0)
    with pytest.raises(ValueError, match="correct"):
        subject.choose(3, 3)
