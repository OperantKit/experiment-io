"""Virtual (in-memory) HAL backend.

Wraps a virtual subject (the Poisson ``VirtualSubject`` or the
reinforcement-sensitive ``ScallopSubject``, ``SpacedRespondingSubject``
and ``MatchingSubject``) and a
deterministic ``ManualClock`` so that the same hardware-driven runner
code path can be exercised with no real I/O. This is the canonical home
for the ``ManualClock`` / ``VirtualSubject`` / ``ScallopSubject`` /
``SpacedRespondingSubject`` / ``IrtCopyistSubject`` /
``MagnitudeSensitiveSubject`` / ``MatchingSubject`` /
``MultiVirtualSubject`` primitives used by
experiment harnesses.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from ...sync_pulse import SyncPulse, SyncPulses
from ..protocols import ResponseSample

# ---------------------------------------------------------------------------
# Clock
# ---------------------------------------------------------------------------


@dataclass
class ManualClock:
    """A monotonic clock advanced explicitly by callers/tests.

    The current time is exposed as the ``now`` attribute. The clock is
    also callable (``clock()``) which is what runners expect from their
    ``clock`` injection point.
    """

    now: float = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += seconds
        return self.now


class SyncPulseClock(ManualClock):
    """A :class:`ManualClock` that reports the sync pulses a device would send.

    Nothing is put out. Whenever the clock passes an onset, ``on_sync_pulse``
    is called with the clock standing at that onset, before whatever happens
    at the time it is advanced to. The first interval begins at ``now``.
    """

    def __init__(
        self,
        sync_pulses: SyncPulses,
        on_sync_pulse: Callable[[SyncPulse], None],
        now: float = 0.0,
    ) -> None:
        super().__init__(now)
        self._start = now
        self._on_sync_pulse = on_sync_pulse
        self._intervals = sync_pulses.intervals_us()
        self._elapsed_us = next(self._intervals)
        self._id = 1

    def advance(self, seconds: float) -> float:
        target = self.now + seconds
        while (onset := self._start + self._elapsed_us / 1e6) <= target:
            self.now = onset
            pulse = SyncPulse(id=self._id, device_time=onset, ts=onset)
            self._id += 1
            self._elapsed_us += next(self._intervals)
            self._on_sync_pulse(pulse)
        self.now = target
        return self.now


# ---------------------------------------------------------------------------
# Virtual subjects (Poisson responders)
# ---------------------------------------------------------------------------


@dataclass
class VirtualSubject:
    """Poisson responder.

    Emits inter-response times drawn from ``Exponential(rate)`` using a
    seeded RNG.
    """

    rate_hz: float = 2.0
    seed: int = 0
    _rng: random.Random = field(init=False)

    def __post_init__(self) -> None:
        self._rng = random.Random(self.seed)

    def next_irt(self) -> float:
        u = self._rng.random()
        return -math.log(1.0 - u) / self.rate_hz


@dataclass
class ScallopSubject:
    """Responder whose rate grows with time since the last reinforcer.

    The rate of responding at time ``t`` since the last reinforcer is
    ``max_rate_hz * min(1, (t / ramp_s) ** exponent)``: zero right after a
    reinforcer, rising as a power of ``t``, and constant at
    ``max_rate_hz`` once ``t >= ramp_s``. Under a fixed-interval schedule
    this yields the post-reinforcement pause followed by accelerated
    responding (the FI scallop). The cumulative record within an interval
    then grows as ``t ** (exponent + 1)``.

    ``cv`` is the coefficient of variation of the IRTs at a constant
    rate. With ``cv = 1`` (the default) responses form a Poisson process,
    drawn by thinning a ``max_rate_hz`` Poisson process. With ``cv < 1``
    responding is more regular: each IRT is a gamma variate with mean 1
    and coefficient of variation ``cv`` in operational time (the
    integrated rate), mapped back onto real time (a time-rescaled gamma
    renewal process). The rate shape is the same either way; only the
    response-to-response variability changes.

    ``freeze_for_reinforcer`` is the reinforcer notification: it resets
    the time since reinforcement to zero.
    """

    max_rate_hz: float = 2.0
    ramp_s: float = 60.0
    seed: int = 0
    exponent: float = 2.0
    cv: float = 1.0
    _rng: random.Random = field(init=False)
    _elapsed: float = field(init=False, default=0.0)

    def __post_init__(self) -> None:
        if self.max_rate_hz <= 0:
            raise ValueError(f"max_rate_hz must be > 0, got {self.max_rate_hz}")
        if self.ramp_s <= 0:
            raise ValueError(f"ramp_s must be > 0, got {self.ramp_s}")
        if self.exponent <= 0:
            raise ValueError(f"exponent must be > 0, got {self.exponent}")
        if self.cv <= 0:
            raise ValueError(f"cv must be > 0, got {self.cv}")
        self._rng = random.Random(self.seed)

    @property
    def elapsed(self) -> float:
        """Time since the last reinforcer (or since start)."""
        return self._elapsed

    def hazard(self, t: float) -> float:
        """Response rate at time ``t`` since the last reinforcer."""
        return self.max_rate_hz * min(1.0, (t / self.ramp_s) ** self.exponent)

    def next_irt(self) -> float:
        start = self._elapsed
        if self.cv == 1.0:
            t = start
            while True:
                t += -math.log(1.0 - self._rng.random()) / self.max_rate_hz
                if self._rng.random() * self.max_rate_hz < self.hazard(t):
                    break
        else:
            shape = 1.0 / (self.cv * self.cv)
            step = self._rng.gammavariate(shape, 1.0 / shape)
            t = self._operational_inverse(self._operational(start) + step)
        self._elapsed = t
        return t - start

    def _operational(self, t: float) -> float:
        """Integrated rate from 0 to ``t`` (expected responses by ``t``)."""
        p = self.exponent + 1.0
        if t <= self.ramp_s:
            return self.max_rate_hz * self.ramp_s / p * (t / self.ramp_s) ** p
        return self.max_rate_hz * (self.ramp_s / p + t - self.ramp_s)

    def _operational_inverse(self, c: float) -> float:
        p = self.exponent + 1.0
        ramp_total = self.max_rate_hz * self.ramp_s / p
        if c <= ramp_total:
            return self.ramp_s * (c / ramp_total) ** (1.0 / p)
        return self.ramp_s + (c - ramp_total) / self.max_rate_hz

    def freeze_for_reinforcer(self, duration: float) -> None:
        self._elapsed = 0.0


class SpacedRespondingSubject:
    """Responder whose inter-response times are shaped by which IRTs pay off.

    The subject holds a mean IRT ``mu`` (``initial_mean_s`` at the start,
    1 s by default, i.e. roughly a 1 Hz responder). Each IRT is drawn from
    a normal distribution with mean ``mu`` and coefficient of variation
    ``cv``, redrawn until positive. When a response is not followed by a
    reinforcer, ``mu`` moves toward ``overshoot`` times that response's
    IRT: ``mu += learning_rate * (overshoot * irt - mu)``. When it is
    reinforced, ``mu`` shrinks: ``mu *= 1 - shrink``.

    The subject knows nothing about the schedule. Under differential
    reinforcement of low rate (DRL), short IRTs go unreinforced and push
    ``mu`` up, reinforced long IRTs pull it back down, and the IRT
    distribution settles around the DRL interval. Because only IRTs
    shorter than the interval go unreinforced, ``mu`` levels off near the
    point where ``overshoot`` times the mean unreinforced IRT equals
    ``mu``. With ``overshoot = 1.2`` that point lies below a 10-s interval
    and fewer than a third of the IRTs reach it, so the default is 2.0.

    ``freeze_for_reinforcer`` is the reinforcer notification: it marks the
    last response as reinforced.
    """

    def __init__(
        self,
        *,
        initial_mean_s: float = 1.0,
        cv: float = 0.3,
        overshoot: float = 2.0,
        learning_rate: float = 0.1,
        shrink: float = 0.02,
        seed: int = 0,
    ) -> None:
        if initial_mean_s <= 0:
            raise ValueError(f"initial_mean_s must be > 0, got {initial_mean_s}")
        if cv <= 0:
            raise ValueError(f"cv must be > 0, got {cv}")
        if overshoot <= 0:
            raise ValueError(f"overshoot must be > 0, got {overshoot}")
        if not 0 < learning_rate <= 1:
            raise ValueError(f"learning_rate must be in (0, 1], got {learning_rate}")
        if not 0 <= shrink < 1:
            raise ValueError(f"shrink must be in [0, 1), got {shrink}")
        self.cv = cv
        self.overshoot = overshoot
        self.learning_rate = learning_rate
        self.shrink = shrink
        self._mean = initial_mean_s
        self._rng = random.Random(seed)
        self._last_irt: float | None = None

    @property
    def mean_irt(self) -> float:
        """Current mean of the IRT distribution, in seconds."""
        return self._mean

    def next_irt(self) -> float:
        if self._last_irt is not None:
            self._mean += self.learning_rate * (self.overshoot * self._last_irt - self._mean)
        while True:
            irt = self._rng.gauss(self._mean, self.cv * self._mean)
            if irt > 0:
                break
        self._last_irt = irt
        return irt

    def freeze_for_reinforcer(self, duration: float) -> None:
        if self._last_irt is not None:
            self._mean *= 1.0 - self.shrink
        self._last_irt = None


class IrtCopyistSubject:
    """Responder that copies the inter-response times that were reinforced.

    The subject holds a pool of ``pool_size`` IRTs. Each IRT is a pool
    member picked at random, multiplied by log-normal noise with mean 1
    and coefficient of variation ``cv``. When a response is reinforced,
    its IRT joins the end of the pool and the oldest member leaves. The
    initial pool is ``initial_irts`` if given, otherwise drawn from an
    exponential distribution at ``initial_rate_hz``. The model follows the
    copyist account of response emission (Tanno & Silberberg, 2012).

    The subject knows nothing about the schedule. A ratio schedule
    reinforces a response regardless of the IRT before it, so the pool
    keeps the IRTs the subject already emits; an interval schedule sets
    up a reinforcer with the passage of time, so the response that
    collects it tends to end a long IRT and the pool drifts toward longer
    IRTs. Any rate difference between the two is left to the contingency.

    ``initial_irts`` lets two subjects start from the same pool while
    ``seed`` keeps their response streams independent (as in a yoked
    pair). ``freeze_for_reinforcer`` is the reinforcer notification: it
    marks the last response as reinforced.

    Tanno, T., & Silberberg, A. (2012). The copyist model of response
    emission. *Psychonomic Bulletin & Review*, *19*(5), 759–778.
    https://doi.org/10.3758/s13423-012-0267-1
    """

    def __init__(
        self,
        *,
        pool_size: int = 10,
        cv: float = 0.3,
        initial_rate_hz: float = 1.0,
        initial_irts: tuple[float, ...] | None = None,
        seed: int = 0,
    ) -> None:
        if pool_size < 1:
            raise ValueError(f"pool_size must be >= 1, got {pool_size}")
        if cv < 0:
            raise ValueError(f"cv must be >= 0, got {cv}")
        if initial_rate_hz <= 0:
            raise ValueError(f"initial_rate_hz must be > 0, got {initial_rate_hz}")
        self._rng = random.Random(seed)
        if initial_irts is None:
            pool = [
                -math.log(1.0 - self._rng.random()) / initial_rate_hz
                for _ in range(pool_size)
            ]
        else:
            if len(initial_irts) != pool_size:
                raise ValueError(
                    f"initial_irts must have {pool_size} values, got {len(initial_irts)}"
                )
            if any(irt <= 0 for irt in initial_irts):
                raise ValueError(f"initial_irts must be > 0, got {initial_irts}")
            pool = [float(irt) for irt in initial_irts]
        self.cv = cv
        self._sigma = math.sqrt(math.log(1.0 + cv * cv))
        self._pool = pool
        self._last_irt: float | None = None

    @property
    def pool(self) -> tuple[float, ...]:
        """The IRTs the next one is copied from, oldest first."""
        return tuple(self._pool)

    def next_irt(self) -> float:
        base = self._pool[self._rng.randrange(len(self._pool))]
        noise = math.exp(self._rng.gauss(-self._sigma * self._sigma / 2.0, self._sigma))
        irt = base * noise
        self._last_irt = irt
        return irt

    def freeze_for_reinforcer(self, duration: float) -> None:
        if self._last_irt is not None:
            self._pool.pop(0)
            self._pool.append(self._last_irt)
        self._last_irt = None


class MagnitudeSensitiveSubject:
    """Responder paced by the previous interreinforcer interval and the reinforcer duration.

    The subject keeps three quantities: ``t_prev``, the last
    interreinforcer interval (from the end of one reinforcer to the start
    of the next, summed over its own IRTs); ``activation``, the time for
    which one reinforcer keeps responding going; and ``elapsed``, the time
    since the end of the last reinforcer.

    - On a reinforcer of duration ``d``, ``t_prev`` takes the value of
      ``elapsed``, ``elapsed`` restarts from zero, and ``activation``
      becomes ``a_max * d / (q + d)``, a rectangular hyperbola that rises
      with ``d`` and levels off at ``a_max`` (``q`` is the duration giving
      half of it).
    - The first IRT after a reinforcer (the post-reinforcement pause) is
      ``t0 + k * t_prev`` times log-normal noise with mean 1 and
      coefficient of variation ``cv``.
    - Every other IRT (the run) is ``delta`` plus an exponential variate
      with mean ``delta * t_prev / activation``, so its mean is
      ``delta * (1 + t_prev / activation)``.
    - Before the first reinforcer, ``t_prev`` is ``t_init`` and
      ``activation`` is computed from ``d_init``; the first IRT is a run
      IRT.

    The subject knows only its own responses and when a reinforcer came
    and how long it lasted; it does not know the schedule, the ratio
    requirement or any break point. Under a progressive-ratio schedule a
    larger requirement lengthens the interreinforcer interval, which
    lengthens the next pause and slows the next run, which lengthens the
    interval again; whether and where responding stops is left to that
    interaction. The reinforcer duration enters only through
    ``activation``. A zero-duration reinforcer gives zero activation: the
    pause is still emitted, after which the run IRT is infinite (the
    subject stops responding). A session that ends only on a number of
    reinforcers then never ends, so give it a time limit as well, and
    ``drive`` a ``max_steps`` times ``poll_interval`` that covers it.

    The pause and run terms follow the real-time form of the theory of
    progressive-ratio performance in Bradshaw and Killeen (2012), where
    the pause is a linear function of the prior interreinforcer interval
    and the specific activation parameter reflects the incentive value of
    the reinforcer. The hyperbolic dependence of activation on reinforcer
    magnitude follows the fits reported by Rickard et al. (2009). The
    defaults ``k = 0.5``, ``t0 = 2.0`` and ``delta = 0.25`` are rounded
    from Killeen et al. (2009); ``t_init = 2.0`` is the nominal interval
    under FR 1 used by Bradshaw and Killeen (2012); ``a_max``, ``q``,
    ``cv`` and ``d_init`` are not taken from the literature.

    Bradshaw, C. M., & Killeen, P. R. (2012). A theory of behaviour on
    progressive ratio schedules, with applications in behavioural
    pharmacology. *Psychopharmacology*, *222*(4), 549–564.
    https://doi.org/10.1007/s00213-012-2771-4

    Killeen, P. R., Posadas-Sanchez, D., Johansen, E. B., & Thrailkill,
    E. A. (2009). Progressive ratio schedules of reinforcement. *Journal
    of Experimental Psychology: Animal Behavior Processes*, *35*(1),
    35–50. https://doi.org/10.1037/a0012497

    Rickard, J. F., Body, S., Zhang, Z., Bradshaw, C. M., & Szabadi, E.
    (2009). Effect of reinforcer magnitude on performance maintained by
    progressive-ratio schedules. *Journal of the Experimental Analysis of
    Behavior*, *91*(1), 75–87. https://doi.org/10.1901/jeab.2009.91-75
    """

    def __init__(
        self,
        *,
        k: float = 0.5,
        t0: float = 2.0,
        delta: float = 0.25,
        a_max: float = 150.0,
        q: float = 2.0,
        cv: float = 0.2,
        t_init: float = 2.0,
        d_init: float = 1.0,
        seed: int = 0,
    ) -> None:
        if not 0 <= k < 1:
            raise ValueError(f"k must be in [0, 1), got {k}")
        if t0 < 0:
            raise ValueError(f"t0 must be >= 0, got {t0}")
        if delta <= 0:
            raise ValueError(f"delta must be > 0, got {delta}")
        if a_max <= 0:
            raise ValueError(f"a_max must be > 0, got {a_max}")
        if q <= 0:
            raise ValueError(f"q must be > 0, got {q}")
        if cv < 0:
            raise ValueError(f"cv must be >= 0, got {cv}")
        if t_init <= 0:
            raise ValueError(f"t_init must be > 0, got {t_init}")
        if d_init <= 0:
            raise ValueError(f"d_init must be > 0, got {d_init}")
        self.k = k
        self.t0 = t0
        self.delta = delta
        self.a_max = a_max
        self.q = q
        self.cv = cv
        self._sigma = math.sqrt(math.log(1.0 + cv * cv))
        self._rng = random.Random(seed)
        self._t_prev = t_init
        self._activation = self._activation_for(d_init)
        self._elapsed = 0.0
        self._after_reinforcer = False

    @property
    def t_prev(self) -> float:
        """The last interreinforcer interval, in seconds."""
        return self._t_prev

    @property
    def activation(self) -> float:
        """Seconds for which the last reinforcer activates responding."""
        return self._activation

    @property
    def elapsed(self) -> float:
        """Time since the end of the last reinforcer (or since start)."""
        return self._elapsed

    def _activation_for(self, duration: float) -> float:
        return self.a_max * duration / (self.q + duration)

    def next_irt(self) -> float:
        if self._after_reinforcer:
            self._after_reinforcer = False
            noise = math.exp(self._rng.gauss(-self._sigma * self._sigma / 2.0, self._sigma))
            irt = (self.t0 + self.k * self._t_prev) * noise
        elif self._activation == 0.0:
            irt = math.inf
        else:
            mean_extra = self.delta * self._t_prev / self._activation
            irt = self.delta - math.log(1.0 - self._rng.random()) * mean_extra
        self._elapsed += irt
        return irt

    def freeze_for_reinforcer(self, duration: float) -> None:
        if duration < 0:
            raise ValueError(f"duration must be >= 0, got {duration}")
        self._t_prev = self._elapsed
        self._elapsed = 0.0
        self._activation = self._activation_for(duration)
        self._after_reinforcer = True


class SingleSubject(Protocol):
    """A single-operandum responder that emits inter-response times."""

    def next_irt(self) -> float: ...


class MultiSubject(Protocol):
    """A responder spread over ``n`` operanda.

    ``next_event`` returns the operandum of the next response and the
    time since the previous one; ``freeze_for_reinforcer`` is called
    after each reinforcer delivery.
    """

    @property
    def n(self) -> int: ...

    def next_event(self) -> tuple[int, float]: ...

    def freeze_for_reinforcer(self, duration: float) -> None: ...


class MatchingSubject:
    """Responder that shifts responses toward the key with the higher local reinforcement rate.

    Each operandum carries a local reinforcement rate: an exponential
    moving average, updated by ``learning_rate`` after every response on
    that operandum, of whether the response was reinforced (1) or not (0).
    A key that is not being visited keeps its last estimate. After each
    update the response allocation moves by ``step_size`` toward the keys
    whose local rate is above the mean (melioration; Herrnstein & Vaughan,
    1980), and no key's allocation falls below ``floor``. The allocation
    starts from ``initial_allocation`` (equal by default).

    Responses arrive as a Poisson process at ``rate_hz``. Before each
    response the subject stays on its current operandum with probability
    ``stay``; otherwise it picks an operandum in proportion to the
    allocation (possibly the current one). The stay bias lowers the
    switching rate but leaves the long-run response share equal to the
    allocation.

    The allocation is never set from the programmed schedule. It stops
    moving when the local rates are equal, i.e. when reinforcers per
    response are the same on every key, which is where relative responses
    equal relative obtained reinforcers. Whether a schedule produces
    matching is therefore left to the contingency.

    ``freeze_for_reinforcer`` is the reinforcer notification: it marks the
    last response as reinforced.
    """

    def __init__(
        self,
        n: int = 2,
        *,
        rate_hz: float = 1.0,
        learning_rate: float = 0.003,
        step_size: float = 0.01,
        stay: float = 0.0,
        floor: float = 0.02,
        initial_allocation: tuple[float, ...] | None = None,
        seed: int = 0,
    ) -> None:
        if n < 2:
            raise ValueError(f"n must be >= 2, got {n}")
        if rate_hz <= 0:
            raise ValueError(f"rate_hz must be > 0, got {rate_hz}")
        if not 0 < learning_rate <= 1:
            raise ValueError(f"learning_rate must be in (0, 1], got {learning_rate}")
        if not 0 < step_size <= 1:
            raise ValueError(f"step_size must be in (0, 1], got {step_size}")
        if not 0 <= stay < 1:
            raise ValueError(f"stay must be in [0, 1), got {stay}")
        if not 0 < floor < 1 / n:
            raise ValueError(f"floor must be in (0, 1/n), got {floor}")
        allocation = initial_allocation if initial_allocation is not None else (1.0,) * n
        if len(allocation) != n:
            raise ValueError(f"initial_allocation must have {n} values, got {len(allocation)}")
        if any(a <= 0 for a in allocation):
            raise ValueError(f"initial_allocation must be > 0, got {allocation}")
        total = sum(allocation)
        self._n = n
        self.rate_hz = rate_hz
        self.learning_rate = learning_rate
        self.step_size = step_size
        self.stay = stay
        self.floor = floor
        self._allocation = [a / total for a in allocation]
        self._local_rates = [0.0] * n
        self._rng = random.Random(seed)
        self._current: int | None = None
        self._awaiting_outcome = False

    @property
    def n(self) -> int:
        return self._n

    @property
    def allocation(self) -> tuple[float, ...]:
        """Probability of choosing each key when not staying (sums to 1)."""
        return tuple(self._allocation)

    @property
    def local_rates(self) -> tuple[float, ...]:
        """Estimated reinforcers per response on each key."""
        return tuple(self._local_rates)

    def _pick(self) -> int:
        u = self._rng.random()
        acc = 0.0
        for k, a in enumerate(self._allocation):
            acc += a
            if u < acc:
                return k
        return self._n - 1

    def _learn(self, key: int, reinforced: float) -> None:
        rates = self._local_rates
        rates[key] += self.learning_rate * (reinforced - rates[key])
        total = sum(rates)
        if total <= 0:
            return
        mean = total / self._n
        moved = [a + self.step_size * (r - mean) / total for a, r in zip(self._allocation, rates)]
        # Lift any allocation below the floor and take the difference from
        # the largest, so the allocation still sums to 1.
        deficit = sum(self.floor - a for a in moved if a < self.floor)
        moved = [max(self.floor, a) for a in moved]
        largest = max(range(self._n), key=lambda k: moved[k])
        moved[largest] -= deficit
        self._allocation = moved

    def next_event(self) -> tuple[int, float]:
        if self._awaiting_outcome and self._current is not None:
            self._learn(self._current, 0.0)
        delta = -math.log(1.0 - self._rng.random()) / self.rate_hz
        if self._current is None or self._rng.random() >= self.stay:
            self._current = self._pick()
        self._awaiting_outcome = True
        return self._current, delta

    def freeze_for_reinforcer(self, duration: float) -> None:
        if self._awaiting_outcome and self._current is not None:
            self._learn(self._current, 1.0)
        self._awaiting_outcome = False


def _rac_option_value(history: list[float], lam: float) -> float:
    """Temporally weighted value of one option (Shahan & Craig, 2017, Eqs. 8-10)."""
    first = next((i for i, r in enumerate(history) if r > 0), None)
    if first is None:
        return 0.0
    counted = history[first:]
    n = len(counted)
    c = lam * (sum(counted) / n) + 1.0
    weights = [math.pow(n - i, -c) for i in range(n)]  # t_x = T - tau_x + 1
    return sum(w * r for w, r in zip(weights, counted, strict=True)) / sum(weights)


def rac_values(
    history_t: list[float] | tuple[float, ...],
    history_alt: list[float] | tuple[float, ...],
    lam: float = 0.006,
) -> tuple[float, float]:
    """Values of the target and alternative options under Resurgence as Choice.

    ``history_t`` and ``history_alt`` hold the reinforcement rate
    (reinforcers/h) of each session, oldest first, up to and including the
    session of interest. Each session ``x`` is weighted by
    ``t_x ** -c / sum_i t_i ** -c`` with ``t_x = T - tau_x + 1`` and
    ``c = lam * r + 1``, where ``r`` is the option's mean reinforcement
    rate; the value is the weighted mean of the rates (Shahan & Craig,
    2017, Eqs. 8-10).

    An option's weights and mean rate are counted from the first session in
    which it was reinforced ("across all of the sessions it has been
    available"). Reading availability as the first reinforced session is
    an addition not stated in the source. An option never reinforced has
    value 0.
    """
    if len(history_t) != len(history_alt):
        raise ValueError(
            f"histories must have the same length, got {len(history_t)} and {len(history_alt)}"
        )
    return (
        _rac_option_value(list(history_t), lam),
        _rac_option_value(list(history_alt), lam),
    )


def rac_rates(
    v_t: float,
    v_alt: float,
    k: float = 60.0,
    a: float = 0.0005,
    b: float = 1.0,
) -> tuple[float, float]:
    """Target and alternative response rates (responses/min) under Resurgence as Choice.

    ``A = a (V_T + V_Alt)``, ``B_T = k V_T / (V_T + V_Alt / b + 1 / A)`` and
    ``B_Alt = k (V_Alt / b) / (V_T + V_Alt / b + 1 / A)`` (Shahan & Craig,
    2017, Eqs. 12-13; Shahan, Browning, & Nall, 2020, Eq. 2). With no value
    on either option there is no responding.
    """
    arousal = a * (v_t + v_alt)
    if arousal <= 0:
        return 0.0, 0.0
    denominator = v_t + v_alt / b + 1.0 / arousal
    return k * v_t / denominator, k * (v_alt / b) / denominator


class RaCSubject:
    """Two-operandum responder governed by Resurgence as Choice (RaC).

    Operandum 0 is the target response, operandum 1 the alternative. The
    subject's response rates are ``rac_rates(*rac_values(...))``: the
    values of the two options are temporally weighted means of the
    session-by-session reinforcement rates the subject obtained, so that
    after the alternative is extinguished the long history of the target
    gives it a larger share again (resurgence). The defaults are the
    parameter values the authors used in their simulations
    (lambda = 0.006, k = 60, a = 0.0005, b = 1; Shahan & Craig, 2017;
    Greer & Shahan, 2019), not best-fitting values.

    The source model computes session rates from arranged reinforcement
    rates and has no rule for emitting single responses. The following are
    additions not in the source, needed to run it as a subject:

    - Responses form a Poisson process at ``(B_T + B_Alt) / 60`` per
      second. Before each response the subject stays on the operandum of
      its previous response with probability ``stay``; otherwise the
      response is the target with probability ``B_T / (B_T + B_Alt)``
      (possibly the previous operandum). As in ``MatchingSubject``, the
      stay bias lowers the switching rate but leaves the long-run response
      share equal to ``B_T / (B_T + B_Alt)``. With the default
      ``stay = 0`` successive responses are independent and the output is
      the same as without the argument.
    - With ``stay = 0`` and a changeover delay (COD) on a concurrent
      schedule, the lean key's reinforcers die out: switching after almost
      every response, the subject seldom stays on the lean key past the
      COD. On Conc VI 108 s VI 540 s with a 1.5-s COD (60 reinforcers and
      4-s reinforcers per session), a new subject run for ten sessions
      obtained a median of 3.5, 0.5, 0, 0 and 0 lean-key reinforcers in
      sessions 1, 2, 3, 5 and 10 (seeds 0-9; 10 per session would match
      the programmed rates), against 9, 6, 7, 8 and 8 with ``stay = 0.5``.
      Use ``stay > 0`` for concurrent schedules with a COD.
    - The subject counts its own time (the delays it returns plus the
      reinforcer durations) and closes a session every ``session_s``
      seconds, adding that session's obtained reinforcement rates
      (reinforcers/h) to its history.
    - A reinforcer (``freeze_for_reinforcer``) is credited to the operandum
      of the last response returned.
    - The source includes the session of interest in the sums. Every
      ``update_s`` seconds the subject enters the current session's rates so
      far (reinforcers obtained / time elapsed) as that session's rates and
      recomputes its response rates; until the first update of a session it
      responds at the rates of the end of the previous one.
    - ``history_t`` / ``history_alt`` give a prior history. With none, the
      first session is emitted at ``initial_rate_per_min`` split equally
      between the operanda.
    - An option counts from the first session in which it was reinforced
      (see ``rac_values``). Until then its value is 0, so the source model
      would never emit it and it could never contact the reinforcement
      arranged for it (for example, an alternative that was on extinction
      in Phase 1). An option not yet reinforced (in the history or so far in
      the current session) is emitted at ``operant_level_per_min``
      (default: half of ``initial_rate_per_min``, the first-session rate of
      each operandum). The rate of a reinforced option is unchanged by this
      rule, because an unreinforced option adds nothing to the
      denominator of Eq. 13.

    ``dm`` is reserved for the bias terms of Resurgence as Choice in
    Context (RaC2; Shahan, Browning, & Nall, 2020, Eqs. 6-11), which has no
    published default; any value other than ``None`` raises
    ``NotImplementedError``.

    Shahan, T. A., & Craig, A. R. (2017). Resurgence as Choice.
    *Behavioural Processes*, *141*, 100-127.
    https://doi.org/10.1016/j.beproc.2016.10.006

    Shahan, T. A., Browning, K. O., & Nall, R. W. (2020). Resurgence as
    Choice in Context: Treatment duration and on/off alternative
    reinforcement. *Journal of the Experimental Analysis of Behavior*,
    *113*(1), 57-76. https://doi.org/10.1002/jeab.563

    Greer, B. D., & Shahan, T. A. (2019). Resurgence as Choice:
    Implications for promoting durable behavior change. *Journal of Applied
    Behavior Analysis*, *52*(3), 816-846. https://doi.org/10.1002/jaba.573
    """

    def __init__(
        self,
        *,
        session_s: float,
        initial_rate_per_min: float,
        operant_level_per_min: float | None = None,
        update_s: float = 60.0,
        lam: float = 0.006,
        k: float = 60.0,
        a: float = 0.0005,
        b: float = 1.0,
        dm: float | None = None,
        history_t: tuple[float, ...] = (),
        history_alt: tuple[float, ...] = (),
        stay: float = 0.0,
        seed: int = 0,
    ) -> None:
        if not 0 <= stay < 1:
            raise ValueError(f"stay must be in [0, 1), got {stay}")
        if session_s <= 0:
            raise ValueError(f"session_s must be > 0, got {session_s}")
        if initial_rate_per_min <= 0:
            raise ValueError(f"initial_rate_per_min must be > 0, got {initial_rate_per_min}")
        if not 0 < update_s <= session_s:
            raise ValueError(f"update_s must be in (0, session_s], got {update_s}")
        if lam < 0:
            raise ValueError(f"lam must be >= 0, got {lam}")
        if k <= 0:
            raise ValueError(f"k must be > 0, got {k}")
        if a <= 0:
            raise ValueError(f"a must be > 0, got {a}")
        if b <= 0:
            raise ValueError(f"b must be > 0, got {b}")
        if len(history_t) != len(history_alt):
            raise ValueError(
                "history_t and history_alt must have the same length, "
                f"got {len(history_t)} and {len(history_alt)}"
            )
        if any(r < 0 for r in (*history_t, *history_alt)):
            raise ValueError("history rates must be >= 0")
        if operant_level_per_min is None:
            operant_level_per_min = initial_rate_per_min / 2.0
        if operant_level_per_min <= 0:
            raise ValueError(f"operant_level_per_min must be > 0, got {operant_level_per_min}")
        if dm is not None:
            raise NotImplementedError("RaC2 bias terms (dm) are not implemented")
        self.session_s = session_s
        self.initial_rate_per_min = initial_rate_per_min
        self.operant_level_per_min = operant_level_per_min
        self.update_s = update_s
        self.lam = lam
        self.k = k
        self.a = a
        self.b = b
        self.stay = stay
        self._previous: int | None = None  # operandum of the previous response
        self._history = ([float(r) for r in history_t], [float(r) for r in history_alt])
        self._rng = random.Random(seed)
        self._t = 0.0  # time within the current session
        self._updates = 0  # updates made in the current session
        self._next_update = min(update_s, session_s)
        self._counts = [0, 0]
        self._last: int | None = None
        self._rates = self._start_of_session_rates()

    @property
    def n(self) -> int:
        return 2

    @property
    def history_t(self) -> tuple[float, ...]:
        """Obtained target reinforcement rate (reinforcers/h) of each closed session."""
        return tuple(self._history[0])

    @property
    def history_alt(self) -> tuple[float, ...]:
        """Obtained alternative reinforcement rate (reinforcers/h) of each closed session."""
        return tuple(self._history[1])

    @property
    def rates(self) -> tuple[float, float]:
        """Current target and alternative response rates (responses/min)."""
        return self._rates

    def _rates_for(self, history_t: list[float], history_alt: list[float]) -> tuple[float, float]:
        v_t, v_alt = rac_values(history_t, history_alt, self.lam)
        b_t, b_alt = rac_rates(v_t, v_alt, self.k, self.a, self.b)
        # An option never reinforced has value 0 and would never be emitted,
        # so it could never contact the reinforcement arranged for it.
        if not any(r > 0 for r in history_t):
            b_t = self.operant_level_per_min
        if not any(r > 0 for r in history_alt):
            b_alt = self.operant_level_per_min
        return b_t, b_alt

    def _start_of_session_rates(self) -> tuple[float, float]:
        if not self._history[0]:
            half = self.initial_rate_per_min / 2.0
            return half, half
        return self._rates_for(*self._history)

    def _on_boundary(self) -> None:
        """Handle reaching ``_next_update``: an update or the end of the session."""
        if self._next_update >= self.session_s:
            for i in range(2):
                self._history[i].append(self._counts[i] * 3600.0 / self.session_s)
            self._counts = [0, 0]
            self._t = 0.0
            self._updates = 0
            self._rates = self._start_of_session_rates()
        else:
            self._t = self._next_update
            self._updates += 1
            if self._history[0]:
                current = [c * 3600.0 / self._t for c in self._counts]
                self._rates = self._rates_for(
                    [*self._history[0], current[0]], [*self._history[1], current[1]]
                )
        self._next_update = min((self._updates + 1) * self.update_s, self.session_s)

    def _advance(self, dt: float) -> None:
        while dt > 0:
            gap = self._next_update - self._t
            if dt < gap:
                self._t += dt
                return
            dt -= gap
            self._on_boundary()

    def next_event(self) -> tuple[int, float]:
        waited = 0.0
        while True:
            b_t, b_alt = self._rates
            total = (b_t + b_alt) / 60.0
            gap = self._next_update - self._t
            if total > 0:
                delay = -math.log(1.0 - self._rng.random()) / total
                if delay < gap:
                    self._t += delay
                    waited += delay
                    break
            waited += gap
            self._on_boundary()
        # With stay = 0 no extra number is drawn, so the output is unchanged.
        if self.stay > 0 and self._previous is not None and self._rng.random() < self.stay:
            operandum = self._previous
        else:
            operandum = 0 if self._rng.random() * (b_t + b_alt) < b_t else 1
        self._previous = operandum
        self._last = operandum
        return operandum, waited

    def freeze_for_reinforcer(self, duration: float) -> None:
        if self._last is not None:
            self._counts[self._last] += 1
        self._last = None
        self._advance(duration)


class MultiVirtualSubject:
    """N independent Poisson responders, one per operandum."""

    def __init__(self, rates_hz: list[float], seeds: list[int]) -> None:
        if len(rates_hz) != len(seeds):
            raise ValueError("rates_hz and seeds must be the same length")
        self.subjects: list[VirtualSubject] = [
            VirtualSubject(rate_hz=r, seed=s) for r, s in zip(rates_hz, seeds, strict=True)
        ]
        self._next_times: list[float] = [s.next_irt() for s in self.subjects]
        self._elapsed: float = 0.0

    @property
    def n(self) -> int:
        return len(self.subjects)

    def next_event(self) -> tuple[int, float]:
        idx = min(range(self.n), key=lambda k: self._next_times[k])
        next_abs = self._next_times[idx]
        delta = next_abs - self._elapsed
        if delta < 0:
            delta = 0.0
        self._elapsed = next_abs
        self._next_times[idx] = next_abs + self.subjects[idx].next_irt()
        return idx, delta

    def freeze_for_reinforcer(self, duration: float) -> None:
        self._elapsed += duration
        self._next_times = [t + duration for t in self._next_times]


# ---------------------------------------------------------------------------
# Killeen's Mathematical Principles of Reinforcement (MPR)
# ---------------------------------------------------------------------------

#: Rats on VR (Killeen & Sitomer, 2003): response time ``delta`` (s),
#: memory-decay ``beta`` (per response), specific activation ``a``
#: (responses per reinforcer).
MPR_RATIO_RAT_VR: dict[str, float] = {"delta": 0.25, "beta": 0.76, "a": 350.0}

#: Pigeons on FI, terminal (running) rate (Killeen, 2023, fitting Schneider,
#: 1969): ``k`` (responses per minute) and ``a`` (seconds).
MPR_INTERVAL_PIGEON_FI: dict[str, float] = {"k_per_min": 147.0, "a_s": 414.0}

_RATIO_KINDS = ("FR", "VR")


def _coupling(kind: str, n: int, beta: float) -> float:
    """Coupling coefficient ``C`` of a ratio schedule.

    ``C_FR = 1 - (1 - beta)^n`` (Killeen & Sitomer, 2003, Eq. 5) and
    ``C_VR = n / (n + (1 - beta) / beta)`` (Killeen, 2023, Eq. 11).
    """
    if kind == "FR":
        return 1.0 - (1.0 - beta) ** n
    return n / (n + (1.0 - beta) / beta)


def mpr_ratio_rate(
    n: int,
    kind: str,
    *,
    delta: float = MPR_RATIO_RAT_VR["delta"],
    beta: float = MPR_RATIO_RAT_VR["beta"],
    a: float = MPR_RATIO_RAT_VR["a"],
) -> float:
    """Steady-state target response rate (per second) on ``FR n`` or ``VR n``.

    ``b = C / delta - n / (delta a)`` (Killeen & Sitomer, 2003, Eq. 4),
    floored at 0 (ratio strain).
    """
    if kind not in _RATIO_KINDS:
        raise ValueError(f"kind must be 'FR' or 'VR', got {kind!r}")
    return max(0.0, _coupling(kind, n, beta) / delta - n / (delta * a))


def mpr_interval_rate(
    r: float,
    *,
    k_per_min: float = MPR_INTERVAL_PIGEON_FI["k_per_min"],
    a_s: float = MPR_INTERVAL_PIGEON_FI["a_s"],
) -> float:
    """Target response rate (per second) at ``r`` reinforcers per second on an interval schedule.

    ``b = k r / (1/a + r)`` (Killeen, 2023, Eq. 13).
    """
    return (k_per_min / 60.0) * r / (1.0 / a_s + r)


class MprSubject:
    """Single-operandum responder following Killeen's (1994) MPR.

    Response rate is set by the obtained rate of reinforcement ``r``
    (arousal), the coupling of reinforcement to the target response, and
    the response time. The parameter defaults are the published values
    (``MPR_RATIO_RAT_VR``, ``MPR_INTERVAL_PIGEON_FI``) and are not tuned
    to any test.

    The subject is not told the schedule; the experimenter passes its form
    as ``coupling``:

    - ``("FR", n)`` / ``("VR", n)``: responding proceeds in cycles of the
      response time ``delta`` plus an exponential wait with mean
      ``1 / (a r)``; each cycle's response is the target response with
      probability ``C`` (``C_FR = 1 - (1 - beta)^n``, ``C_VR = n / (n +
      (1 - beta) / beta)``). The expected target rate is ``C / (delta +
      1 / (a r))``, which on the ratio's feedback ``r = b / n`` gives
      ``b = C / delta - n / (delta a)`` (Killeen & Sitomer, 2003).
    - ``"interval"``: target responses form a Poisson process at
      ``k r / (1/a + r)`` (Killeen, 2023, Eq. 13). With ``pause_fraction``
      the subject withholds responding after each reinforcer for that
      fraction of the preceding inter-reinforcement interval (Killeen,
      1994: the FI pause is "about half of the interval"); ``None`` (the
      default) means no pause.

    Additions not in the sources (the sources give steady-state mean
    rates, not a rule for emitting single responses): the cycle and
    Poisson emission above; the estimate of ``r`` as reinforcers obtained
    divided by the time spent responding (reinforcer access excluded),
    with ``initial_r`` (reinforcers per second, required) used until the
    first reinforcer; passing the schedule form as ``coupling``; and the
    pause as a silent period at the start of each interval.

    ``freeze_for_reinforcer`` is the reinforcer notification.

    Killeen, P. R. (1994). Mathematical principles of reinforcement.
    *Behavioral and Brain Sciences*, *17*(1), 105–172.
    https://doi.org/10.1017/S0140525X00033628

    Killeen, P. R., & Sitomer, M. T. (2003). MPR. *Behavioural Processes*,
    *62*(1–3), 49–64. https://doi.org/10.1016/S0376-6357(03)00017-2

    Killeen, P. R. (2023). Theory of reinforcement schedules. *Journal of
    the Experimental Analysis of Behavior*, *120*(3), 289–319.
    https://doi.org/10.1002/jeab.880
    """

    def __init__(
        self,
        *,
        coupling: tuple[str, int] | str,
        initial_r: float,
        delta: float = MPR_RATIO_RAT_VR["delta"],
        beta: float = MPR_RATIO_RAT_VR["beta"],
        a: float = MPR_RATIO_RAT_VR["a"],
        k_per_min: float = MPR_INTERVAL_PIGEON_FI["k_per_min"],
        a_s: float = MPR_INTERVAL_PIGEON_FI["a_s"],
        pause_fraction: float | None = None,
        seed: int = 0,
    ) -> None:
        if coupling == "interval":
            self._kind: str = "interval"
            self._n = 0
        elif isinstance(coupling, tuple) and len(coupling) == 2 and coupling[0] in _RATIO_KINDS:
            kind, n = coupling
            if not isinstance(n, int) or n < 1:
                raise ValueError(f"ratio must be an int >= 1, got {n!r}")
            self._kind, self._n = kind, n
        else:
            raise ValueError(f"coupling must be ('FR', n), ('VR', n) or 'interval', got {coupling!r}")
        if initial_r <= 0:
            raise ValueError(f"initial_r must be > 0, got {initial_r}")
        if delta <= 0:
            raise ValueError(f"delta must be > 0, got {delta}")
        if not 0 < beta <= 1:
            raise ValueError(f"beta must be in (0, 1], got {beta}")
        if a <= 0 or k_per_min <= 0 or a_s <= 0:
            raise ValueError("a, k_per_min and a_s must be > 0")
        if pause_fraction is not None:
            if self._kind != "interval":
                raise ValueError("pause_fraction applies to the 'interval' coupling only")
            if not 0 <= pause_fraction < 1:
                raise ValueError(f"pause_fraction must be in [0, 1), got {pause_fraction}")
        self.delta = delta
        self.beta = beta
        self.a = a
        self.k_per_min = k_per_min
        self.a_s = a_s
        self.pause_fraction = pause_fraction
        self._initial_r = initial_r
        self._rng = random.Random(seed)
        self._reinforcers = 0
        self._time = 0.0
        self._since_reinforcer = 0.0
        self._pause = 0.0
        self._c = _coupling(self._kind, self._n, beta) if self._kind != "interval" else 1.0

    @property
    def reinforcement_rate(self) -> float:
        """Current estimate of ``r`` (reinforcers per second)."""
        if self._reinforcers == 0 or self._time <= 0:
            return self._initial_r
        return self._reinforcers / self._time

    def _exp(self, rate: float) -> float:
        return -math.log(1.0 - self._rng.random()) / rate

    def next_irt(self) -> float:
        r = self.reinforcement_rate
        irt = self._pause
        self._pause = 0.0
        if self._kind == "interval":
            irt += self._exp(mpr_interval_rate(r, k_per_min=self.k_per_min, a_s=self.a_s))
        else:
            while True:
                irt += self.delta + self._exp(self.a * r)
                if self._rng.random() < self._c:
                    break
        self._time += irt
        self._since_reinforcer += irt
        return irt

    def freeze_for_reinforcer(self, duration: float) -> None:
        self._reinforcers += 1
        if self.pause_fraction is not None:
            self._pause = self.pause_fraction * self._since_reinforcer
        self._since_reinforcer = 0.0


# ---------------------------------------------------------------------------
# Virtual HAL devices
# ---------------------------------------------------------------------------


class VirtualOperandum:
    """Single-operandum virtual operandum.

    On each ``poll()`` call, advances the supplied ``ManualClock`` by
    one IRT drawn from the underlying subject and returns a single
    ``ResponseSample`` at the new clock time. An infinite IRT means the
    subject has stopped responding: ``poll()`` returns no sample and leaves
    the clock where it is. Reinforcer deliveries are forwarded to subjects
    that define ``freeze_for_reinforcer``.
    """

    def __init__(
        self,
        operandum_index: int,
        subject: SingleSubject,
        clock: ManualClock,
    ) -> None:
        self.operandum_index = operandum_index
        self.subject = subject
        self.clock = clock

    def poll(self) -> list[ResponseSample]:
        irt = self.subject.next_irt()
        if math.isinf(irt):
            return []
        ts = self.clock.advance(irt)
        return [
            ResponseSample(operandum_index=self.operandum_index, timestamp=ts)
        ]

    def freeze_for_reinforcer(self, duration: float) -> None:
        freeze = getattr(self.subject, "freeze_for_reinforcer", None)
        if callable(freeze):
            freeze(duration)

    def close(self) -> None:  # pragma: no cover - nothing to release
        pass


class _MultiVirtualChild:
    """One child operandum sharing a MultiVirtualSubject across siblings."""

    def __init__(
        self,
        operandum_index: int,
        parent: MultiVirtualOperandum,
    ) -> None:
        self.operandum_index = operandum_index
        self._parent = parent

    def poll(self) -> list[ResponseSample]:
        return self._parent._poll_for(self.operandum_index)

    def close(self) -> None:  # pragma: no cover
        pass


class MultiVirtualOperandum:
    """Adapter that exposes a MultiVirtualSubject as N HAL Operanda.

    Because the underlying ``MultiVirtualSubject.next_event()`` advances
    a global virtual clock and *returns whichever operandum fires next*,
    we cannot answer ``poll()`` per-operandum independently. Instead,
    when ANY child is polled, the next event is drawn and queued; the
    matching child returns the sample, while non-matching children
    return ``[]``.
    """

    def __init__(
        self,
        subject: MultiSubject,
        clock: ManualClock,
    ) -> None:
        self.subject = subject
        self.clock = clock
        self._pending: list[ResponseSample] = []

    def split(self) -> list[_MultiVirtualChild]:
        return [_MultiVirtualChild(i, self) for i in range(self.subject.n)]

    def freeze_for_reinforcer(self, duration: float) -> None:
        self.subject.freeze_for_reinforcer(duration)

    def _poll_for(self, idx: int) -> list[ResponseSample]:
        if not self._pending:
            op, delta = self.subject.next_event()
            ts = self.clock.advance(delta)
            self._pending.append(
                ResponseSample(operandum_index=op, timestamp=ts)
            )
        if self._pending and self._pending[0].operandum_index == idx:
            return [self._pending.pop(0)]
        return []


# ---------------------------------------------------------------------------
# Recording reinforcer
# ---------------------------------------------------------------------------


class RecordingReinforcer:
    """In-memory reinforcer that records each ``deliver()`` call."""

    def __init__(self, operandum_index: int) -> None:
        self.operandum_index = operandum_index
        self.calls: list[tuple[int, float]] = []

    def deliver(self, duration: float) -> None:
        self.calls.append((self.operandum_index, duration))

    def close(self) -> None:  # pragma: no cover
        pass


__all__ = [
    "ManualClock",
    "SyncPulseClock",
    "VirtualSubject",
    "ScallopSubject",
    "SpacedRespondingSubject",
    "IrtCopyistSubject",
    "MagnitudeSensitiveSubject",
    "SingleSubject",
    "MultiSubject",
    "MatchingSubject",
    "RaCSubject",
    "rac_values",
    "rac_rates",
    "MultiVirtualSubject",
    "MprSubject",
    "mpr_ratio_rate",
    "mpr_interval_rate",
    "MPR_RATIO_RAT_VR",
    "MPR_INTERVAL_PIGEON_FI",
    "VirtualOperandum",
    "MultiVirtualOperandum",
    "RecordingReinforcer",
]
