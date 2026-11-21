"""Tests for the Resurgence as Choice (RaC) core and ``RaCSubject``.

The deterministic values below were computed from the published equations
(Shahan & Craig, 2017, Eqs. 8-13; Shahan, Browning, & Nall, 2020, Eq. 2)
with the published simulation parameters (lambda = 0.006, k = 60,
a = 0.0005, b = 1) and the arranged reinforcement rates of five
three-phase conditions (sessions of 600 s; Phase 1, 2, 3 = 30, 20, 5
sessions, except HH5 whose Phase 2 is 5 sessions). Phase 1 reinforces the
target on VI 15 s (LH: VI 60 s) with the alternative on extinction;
Phase 2 extinguishes the target and reinforces the alternative on
VI 15 s (HL: VI 60 s; HE: extinction); Phase 3 extinguishes both.
"""

from __future__ import annotations

import inspect
import math
import random

import pytest

from experiment_io.hw.backends.virtual import (
    ManualClock,
    MultiVirtualOperandum,
    RaCSubject,
    rac_rates,
    rac_values,
)

# condition: (target VI s in Phase 1, alternative VI s in Phase 2, n1, n2, n3)
CONDITIONS: dict[str, tuple[float, float | None, int, int, int]] = {
    "HH": (15.0, 15.0, 30, 20, 5),
    "HL": (15.0, 60.0, 30, 20, 5),
    "HE": (15.0, None, 30, 20, 5),
    "LH": (60.0, 15.0, 30, 20, 5),
    "HH5": (15.0, 15.0, 30, 5, 5),
}

# (B_T, B_Alt) in responses/min: last session of Phase 1, first and last of
# Phase 2, first of Phase 3.
EXPECTED: dict[str, dict[str, tuple[float, float]]] = {
    "HH": {
        "p1_last": (57.987, 0.0),
        "p2_first": (12.692, 46.055),
        "p2_last": (1.486, 56.599),
        "p3_first": (3.710, 39.921),
    },
    "HL": {
        "p1_last": (57.987, 0.0),
        "p2_first": (27.947, 25.353),
        "p2_last": (3.918, 37.319),
        "p3_first": (4.158, 24.106),
    },
    "HE": {
        "p1_last": (57.987, 0.0),
        "p2_first": (41.175, 0.0),
        "p2_last": (1.167, 0.0),
        "p3_first": (1.134, 0.0),
    },
    "LH": {
        "p1_last": (38.571, 0.0),
        "p2_first": (7.812, 50.664),
        "p2_last": (1.853, 56.256),
        "p3_first": (4.531, 39.561),
    },
    "HH5": {
        "p1_last": (57.987, 0.0),
        "p2_first": (12.692, 46.055),
        "p2_last": (3.329, 54.875),
        "p3_first": (7.059, 39.017),
    },
}


def _per_hour(vi_s: float | None) -> float:
    return 0.0 if vi_s is None else 3600.0 / vi_s


def _arranged_rates(name: str) -> list[tuple[float, float]]:
    p1, p2, n1, n2, n3 = CONDITIONS[name]
    hist_t = [_per_hour(p1)] * n1 + [0.0] * (n2 + n3)
    hist_alt = [0.0] * n1 + [_per_hour(p2)] * n2 + [0.0] * n3
    out = []
    for t in range(1, n1 + n2 + n3 + 1):
        v_t, v_alt = rac_values(hist_t[:t], hist_alt[:t])
        out.append(rac_rates(v_t, v_alt))
    return out


@pytest.mark.parametrize("name", sorted(CONDITIONS))
def test_core_reproduces_reference_values(name: str) -> None:
    _p1, _p2, n1, n2, _n3 = CONDITIONS[name]
    rates = _arranged_rates(name)
    got = {
        "p1_last": rates[n1 - 1],
        "p2_first": rates[n1],
        "p2_last": rates[n1 + n2 - 1],
        "p3_first": rates[n1 + n2],
    }
    for key, (bt, balt) in EXPECTED[name].items():
        assert got[key][0] == pytest.approx(bt, abs=5e-4), (name, key)
        assert got[key][1] == pytest.approx(balt, abs=5e-4), (name, key)


def test_core_counts_an_option_from_its_first_reinforced_session() -> None:
    # Leading sessions without reinforcement do not enter the option's
    # weights or mean rate: the value equals that of the history without them.
    lead = rac_values([0.0, 0.0, 240.0, 120.0], [0.0, 0.0, 60.0, 0.0])
    plain = rac_values([240.0, 120.0], [60.0, 0.0])
    assert lead == pytest.approx(plain)


def test_core_without_reinforcement_gives_no_responding() -> None:
    assert rac_values([], []) == (0.0, 0.0)
    assert rac_values([0.0, 0.0], [0.0, 0.0]) == (0.0, 0.0)
    assert rac_rates(0.0, 0.0) == (0.0, 0.0)


def test_core_response_ratio_equals_value_ratio_with_no_bias() -> None:
    bt, balt = rac_rates(180.0, 60.0)
    assert bt / balt == pytest.approx(3.0)
    bt2, balt2 = rac_rates(180.0, 60.0, b=2.0)
    assert bt2 / balt2 == pytest.approx(6.0)


def test_published_parameters_are_the_defaults() -> None:
    subject = inspect.signature(RaCSubject).parameters
    assert subject["lam"].default == 0.006
    assert subject["k"].default == 60.0
    assert subject["a"].default == 0.0005
    assert subject["b"].default == 1.0
    assert subject["update_s"].default == 60.0
    assert subject["dm"].default is None
    assert subject["session_s"].default is inspect.Parameter.empty
    assert subject["initial_rate_per_min"].default is inspect.Parameter.empty
    rates = inspect.signature(rac_rates).parameters
    assert (rates["k"].default, rates["a"].default, rates["b"].default) == (60.0, 0.0005, 1.0)
    assert inspect.signature(rac_values).parameters["lam"].default == 0.006


@pytest.mark.parametrize(
    "kwargs",
    [
        {"session_s": 0.0},
        {"initial_rate_per_min": 0.0},
        {"update_s": 0.0},
        {"update_s": 700.0},
        {"lam": -0.1},
        {"k": 0.0},
        {"a": 0.0},
        {"b": 0.0},
        {"history_t": (240.0,), "history_alt": ()},
        {"history_t": (-1.0,), "history_alt": (0.0,)},
        {"operant_level_per_min": 0.0},
    ],
)
def test_rac_subject_rejects_invalid_parameters(kwargs: dict[str, object]) -> None:
    base: dict[str, object] = {"session_s": 600.0, "initial_rate_per_min": 30.0}
    with pytest.raises(ValueError):
        RaCSubject(**{**base, **kwargs})  # type: ignore[arg-type]


def test_rac_subject_requires_session_length_and_initial_rate() -> None:
    with pytest.raises(TypeError):
        RaCSubject(initial_rate_per_min=30.0)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        RaCSubject(session_s=600.0)  # type: ignore[call-arg]


def test_unreinforced_option_is_emitted_at_operant_level() -> None:
    # Target reinforced in the history, alternative never: the target keeps
    # its RaC rate and the alternative responds at the operant level
    # (half the initial rate by default), so it can contact reinforcement.
    history = (240.0,) * 5
    s = RaCSubject(
        session_s=600.0, initial_rate_per_min=30.0, history_t=history, history_alt=(0.0,) * 5
    )
    expected_t, _ = rac_rates(*rac_values(list(history), [0.0] * 5))
    assert s.rates == pytest.approx((expected_t, 15.0))
    s2 = RaCSubject(
        session_s=600.0,
        initial_rate_per_min=30.0,
        operant_level_per_min=2.0,
        history_t=history,
        history_alt=(0.0,) * 5,
    )
    assert s2.rates == pytest.approx((expected_t, 2.0))
    assert inspect.signature(RaCSubject).parameters["operant_level_per_min"].default is None


def test_rac2_bias_is_not_implemented() -> None:
    with pytest.raises(NotImplementedError):
        RaCSubject(session_s=600.0, initial_rate_per_min=30.0, dm=2.0)


def test_rac_subject_is_deterministic_under_seed() -> None:
    def events(seed: int) -> list[tuple[int, float]]:
        s = RaCSubject(session_s=600.0, initial_rate_per_min=30.0, seed=seed)
        out = []
        for i in range(400):
            out.append(s.next_event())
            if i % 7 == 0:
                s.freeze_for_reinforcer(0.0)
        return out

    assert events(4) == events(4)
    assert events(4) != events(5)


def test_reinforcer_is_credited_to_the_last_operandum() -> None:
    s = RaCSubject(session_s=60.0, initial_rate_per_min=60.0, update_s=60.0, seed=1)
    while s.next_event()[0] != 1:
        pass
    s.freeze_for_reinforcer(0.0)
    # Close the 60-s session by drawing past its end.
    while not s.history_alt:
        s.next_event()
    assert s.history_t[0] == 0.0
    assert s.history_alt[0] == pytest.approx(60.0)  # 1 reinforcer in 60 s = 60/h


class _VI:
    """Variable-interval schedule with exponential intervals (held when set up)."""

    def __init__(self, mean_s: float | None, rng: random.Random, now: float) -> None:
        self.mean_s = mean_s
        self.rng = rng
        self.armed_at = math.inf if mean_s is None else now + rng.expovariate(1.0 / mean_s)

    def respond(self, now: float) -> bool:
        if now < self.armed_at:
            return False
        assert self.mean_s is not None
        self.armed_at = now + self.rng.expovariate(1.0 / self.mean_s)
        return True


def _run(
    subject: RaCSubject,
    phases: list[tuple[float | None, float | None, int]],
    session_s: float,
    seed: int,
) -> tuple[list[list[int]], list[list[int]]]:
    """Run phases of (VI target, VI alternative, sessions); return per-session counts."""
    rng = random.Random(10_000 + seed)
    n = sum(p[2] for p in phases)
    responses = [[0, 0] for _ in range(n)]
    reinforcers = [[0, 0] for _ in range(n)]
    schedules = [_VI(None, rng, 0.0), _VI(None, rng, 0.0)]
    phase_of = [i for i, p in enumerate(phases) for _ in range(p[2])]
    current = -1
    now = 0.0
    while True:
        op, delta = subject.next_event()
        now += delta
        idx = int(now // session_s)
        if idx >= n:
            break
        if phase_of[idx] != current:  # a new phase starts with fresh schedules
            current = phase_of[idx]
            vi_t, vi_alt, _ = phases[current]
            start = idx * session_s
            schedules = [_VI(vi_t, rng, start), _VI(vi_alt, rng, start)]
        responses[idx][op] += 1
        if schedules[op].respond(now):
            reinforcers[idx][op] += 1
            subject.freeze_for_reinforcer(0.0)
    return responses, reinforcers


@pytest.mark.parametrize("seed", range(10))
def test_hh_three_phases_show_suppression_then_resurgence(seed: int) -> None:
    subject = RaCSubject(session_s=600.0, initial_rate_per_min=30.0, seed=seed)
    responses, _ = _run(subject, [(15.0, None, 30), (None, 15.0, 20), (None, None, 5)], 600.0, seed)
    target = [r[0] / 10.0 for r in responses]  # responses/min
    assert target[49] < target[29]  # Phase 2 suppresses the target
    assert target[50] > target[49]  # first Phase 3 session: resurgence


def test_concurrent_vi_vi_response_ratio_tracks_reinforcer_ratio() -> None:
    xs, ys = [], []
    for seed, (vi_t, vi_alt) in enumerate([(20.0, 60.0), (40.0, 40.0), (60.0, 20.0)]):
        subject = RaCSubject(session_s=600.0, initial_rate_per_min=30.0, seed=seed)
        responses, reinforcers = _run(subject, [(vi_t, vi_alt, 30)], 600.0, seed)
        b = [sum(r[i] for r in responses[10:]) for i in range(2)]
        r = [sum(x[i] for x in reinforcers[10:]) for i in range(2)]
        xs.append(math.log(r[0] / r[1]))
        ys.append(math.log(b[0] / b[1]))
    mx, my = sum(xs) / 3, sum(ys) / 3
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / sum(
        (x - mx) ** 2 for x in xs
    )
    assert slope == pytest.approx(1.0, abs=0.15)
    assert abs(my - mx) < 0.1  # no bias with b = 1


def test_rac_subject_drives_multi_virtual_operandum() -> None:
    clock = ManualClock()
    children = MultiVirtualOperandum(
        RaCSubject(session_s=600.0, initial_rate_per_min=30.0, seed=2), clock
    ).split()
    seen: set[int] = set()
    for _ in range(200):
        for child in children:
            for sample in child.poll():
                seen.add(sample.operandum_index)
    assert seen == {0, 1}
    assert clock.now > 0
