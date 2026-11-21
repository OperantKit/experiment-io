"""Unit tests for ``MprSubject`` (Killeen's Mathematical Principles of Reinforcement).

The closed-form rates are those of Killeen & Sitomer (2003, Eqs. 4-6) and
Killeen (2023, Eqs. 11 and 13) at the published parameter values; the
simulated subject must reproduce them in the steady state.
"""

from __future__ import annotations

import random

import pytest

from experiment_io.hw.backends.virtual import (
    MPR_INTERVAL_PIGEON_FI,
    MPR_RATIO_RAT_VR,
    MprSubject,
    mpr_interval_rate,
    mpr_ratio_rate,
)

# ---------------------------------------------------------------------------
# Helpers: run the subject on simple schedules without the session runner
# ---------------------------------------------------------------------------


def _run_ratio(subject: MprSubject, n: int, *, variable: bool, reinforcers: int, seed: int) -> float:
    """Target responses per second over the second half of a ratio session.

    ``variable`` reinforces each response with probability ``1/n`` (random
    ratio, the usual stand-in for VR); otherwise every ``n``-th response.
    """
    rng = random.Random(seed)
    t = 0.0
    count = 0
    since = 0
    half_start_t = half_start_n = None
    reinforced = 0
    while reinforced < reinforcers:
        t += subject.next_irt()
        count += 1
        since += 1
        hit = rng.random() < 1.0 / n if variable else since >= n
        if hit:
            reinforced += 1
            since = 0
            subject.freeze_for_reinforcer(0.0)
            if reinforced == reinforcers // 2:
                half_start_t, half_start_n = t, count
    assert half_start_t is not None and half_start_n is not None
    return (count - half_start_n) / (t - half_start_t)


def _run_random_interval(subject: MprSubject, mean_s: float, *, reinforcers: int, seed: int) -> float:
    """Target responses per second over the second half of a random-interval session."""
    rng = random.Random(seed)
    t = 0.0
    armed_at = rng.expovariate(1.0 / mean_s)
    count = 0
    reinforced = 0
    half_start_t = half_start_n = None
    while reinforced < reinforcers:
        t += subject.next_irt()
        count += 1
        if t >= armed_at:
            reinforced += 1
            subject.freeze_for_reinforcer(0.0)
            armed_at = t + rng.expovariate(1.0 / mean_s)
            if reinforced == reinforcers // 2:
                half_start_t, half_start_n = t, count
    assert half_start_t is not None and half_start_n is not None
    return (count - half_start_n) / (t - half_start_t)


# ---------------------------------------------------------------------------
# Published parameter values (fixed, not tuned)
# ---------------------------------------------------------------------------


def test_defaults_are_the_published_values() -> None:
    # Killeen & Sitomer (2003): rats on VR, delta 0.25 s, beta 0.76, a 350.
    assert MPR_RATIO_RAT_VR == {"delta": 0.25, "beta": 0.76, "a": 350.0}
    # Killeen (2023), Schneider's (1969) pigeons on FI: k 147 /min, a 414 s.
    assert MPR_INTERVAL_PIGEON_FI == {"k_per_min": 147.0, "a_s": 414.0}
    s = MprSubject(coupling=("VR", 10), initial_r=0.01)
    assert (s.delta, s.beta, s.a) == (0.25, 0.76, 350.0)
    i = MprSubject(coupling="interval", initial_r=0.01)
    assert (i.k_per_min, i.a_s) == (147.0, 414.0)
    assert i.pause_fraction is None


# ---------------------------------------------------------------------------
# Closed forms
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("n", "per_min"), [(10, 226), (30, 217), (100, 171)])
def test_vr_closed_form_matches_hand_calculation(n: int, per_min: float) -> None:
    assert mpr_ratio_rate(n, "VR") * 60.0 == pytest.approx(per_min, abs=1.0)


def test_fr_closed_form_falls_linearly_with_the_ratio() -> None:
    rates = [mpr_ratio_rate(n, "FR") for n in (10, 50, 150)]
    slope_low = (rates[0] - rates[1]) / 40
    slope_high = (rates[1] - rates[2]) / 100
    assert slope_low == pytest.approx(1 / (0.25 * 350), rel=0.01)
    assert slope_high == pytest.approx(1 / (0.25 * 350), rel=0.01)
    assert mpr_ratio_rate(350, "FR") == pytest.approx(0.0, abs=1e-6)


def test_interval_closed_form_rises_with_reinforcement_rate() -> None:
    per_min = [mpr_interval_rate(1.0 / s) * 60.0 for s in (120.0, 60.0, 30.0)]
    assert per_min == pytest.approx([114, 128, 137], abs=1.0)
    assert per_min[0] < per_min[1] < per_min[2]


# ---------------------------------------------------------------------------
# The simulated subject
# ---------------------------------------------------------------------------


def test_subject_is_deterministic_under_seed() -> None:
    for coupling in (("VR", 10), ("FR", 5), "interval"):
        a = MprSubject(coupling=coupling, initial_r=0.05, seed=7)
        b = MprSubject(coupling=coupling, initial_r=0.05, seed=7)
        assert [a.next_irt() for _ in range(50)] == [b.next_irt() for _ in range(50)]


def test_irts_are_positive_and_at_least_the_response_time_on_ratios() -> None:
    s = MprSubject(coupling=("VR", 10), initial_r=0.05, seed=1)
    assert all(s.next_irt() >= s.delta for _ in range(200))
    i = MprSubject(coupling="interval", initial_r=0.05, seed=1)
    assert all(i.next_irt() > 0 for _ in range(200))


@pytest.mark.parametrize(("n", "per_min"), [(10, 226), (30, 217), (100, 171)])
def test_vr_steady_state_rate_matches_the_closed_form(n: int, per_min: float) -> None:
    subject = MprSubject(coupling=("VR", n), initial_r=0.05, seed=n)
    rate = _run_ratio(subject, n, variable=True, reinforcers=600, seed=100 + n)
    assert rate * 60.0 == pytest.approx(per_min, rel=0.10)


def test_fr_steady_state_rate_falls_with_the_ratio_and_vanishes_near_a() -> None:
    measured = {}
    for n in (10, 50, 150, 340):
        start = max(mpr_ratio_rate(n, "FR"), 1e-3) / n  # start at the steady state
        subject = MprSubject(coupling=("FR", n), initial_r=start, seed=n)
        measured[n] = _run_ratio(subject, n, variable=False, reinforcers=200, seed=n)
    assert measured[10] > measured[50] > measured[150] > measured[340]
    for n in (10, 50, 150):
        assert measured[n] == pytest.approx(mpr_ratio_rate(n, "FR"), rel=0.10)
    assert measured[340] < 0.1 * measured[10]


def test_interval_rate_rises_with_the_obtained_reinforcement_rate() -> None:
    rates = []
    for mean_s in (120.0, 30.0):
        subject = MprSubject(coupling="interval", initial_r=1.0 / mean_s, seed=3)
        rates.append(_run_random_interval(subject, mean_s, reinforcers=400, seed=4))
    assert rates[0] < rates[1]
    assert rates[0] * 60.0 == pytest.approx(mpr_interval_rate(1.0 / 120.0) * 60.0, rel=0.10)
    assert rates[1] * 60.0 == pytest.approx(mpr_interval_rate(1.0 / 30.0) * 60.0, rel=0.10)


def test_pause_fraction_withholds_responding_after_a_reinforcer() -> None:
    subject = MprSubject(coupling="interval", initial_r=1.0 / 60.0, pause_fraction=0.5, seed=2)
    # First interrupted interval: 40 s of responding, then a reinforcer.
    elapsed = 0.0
    while elapsed < 40.0:
        elapsed += subject.next_irt()
    subject.freeze_for_reinforcer(0.5)
    assert subject.next_irt() >= 0.5 * elapsed


def test_no_pause_by_default() -> None:
    subject = MprSubject(coupling="interval", initial_r=1.0 / 60.0, seed=2)
    elapsed = 0.0
    while elapsed < 40.0:
        elapsed += subject.next_irt()
    subject.freeze_for_reinforcer(0.5)
    irts = [subject.next_irt() for _ in range(200)]
    assert min(irts) < 1.0


def test_obtained_rate_replaces_the_initial_estimate() -> None:
    subject = MprSubject(coupling="interval", initial_r=1.0, seed=5)
    assert subject.reinforcement_rate == 1.0
    elapsed = 0.0
    while elapsed < 100.0:
        elapsed += subject.next_irt()
    subject.freeze_for_reinforcer(0.0)
    assert subject.reinforcement_rate == pytest.approx(1.0 / elapsed)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"coupling": ("VR", 0), "initial_r": 0.1},
        {"coupling": ("XR", 5), "initial_r": 0.1},
        {"coupling": "ratio", "initial_r": 0.1},
        {"coupling": "interval", "initial_r": 0.0},
        {"coupling": "interval", "initial_r": 0.1, "pause_fraction": 1.0},
        {"coupling": ("FR", 5), "initial_r": 0.1, "pause_fraction": 0.5},
        {"coupling": ("FR", 5), "initial_r": 0.1, "beta": 0.0},
        {"coupling": ("FR", 5), "initial_r": 0.1, "delta": 0.0},
    ],
)
def test_invalid_arguments_raise(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        MprSubject(**kwargs)
