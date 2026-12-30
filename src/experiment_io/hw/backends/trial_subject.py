"""Virtual subject for discrete-trial procedures.

The other virtual subjects say when the next response comes. In
matching-to-sample and Go/NoGo the question is whether the subject is
correct on a trial, so :class:`TrialSubject` answers that instead: which
comparison it chooses, whether it responds, and after how long.
"""

from __future__ import annotations

import math
import random


class TrialSubject:
    """Subject that is correct on a set proportion of trials.

    Each trial is correct with probability ``accuracy``, independently of the
    others: there is no learning, no position preference and no effect of the
    stimuli or of the retention interval.

    * Matching-to-sample: :meth:`choose` gives the correct comparison, or on
      an error one of the others, each equally likely.
    * Go/NoGo: :meth:`responds` is correct by responding on a Go trial and by
      withholding on a NoGo trial.

    :meth:`latency` draws the time to a response from an exponential
    distribution with rate ``rate_hz``. With a ``window`` the distribution is
    cut at the window, so a trial on which the subject responds is never lost
    to the time limit and ``accuracy`` stays the proportion correct.
    """

    def __init__(self, *, accuracy: float = 1.0, rate_hz: float = 1.0, seed: int = 0) -> None:
        if not 0.0 <= accuracy <= 1.0:  # NaN is not
            raise ValueError(f"accuracy must be from 0 to 1, got {accuracy}")
        if not 0.0 < rate_hz < math.inf:
            raise ValueError(f"rate_hz must be > 0 and finite, got {rate_hz}")
        self.accuracy = accuracy
        self.rate_hz = rate_hz
        self.seed = seed
        self._rng = random.Random(seed)

    def choose(self, n_comparisons: int, correct: int) -> int:
        """Return the position chosen among ``n_comparisons``."""
        if n_comparisons < 2:
            raise ValueError(f"n_comparisons must be >= 2, got {n_comparisons}")
        if not 0 <= correct < n_comparisons:
            raise ValueError(f"correct must be from 0 to {n_comparisons - 1}, got {correct}")
        if self._is_correct():
            return correct
        other = self._rng.randrange(n_comparisons - 1)
        return other if other < correct else other + 1

    def responds(self, go: bool) -> bool:
        """Return whether the subject responds on a Go (or NoGo) trial."""
        return self._is_correct() == go

    def latency(self, window: float | None = None) -> float:
        """Return the time to a response, inside ``window`` when there is one."""
        end = math.inf if window is None else window
        reach = -math.expm1(-self.rate_hz * end)
        while True:
            t = -math.log1p(-self._rng.random() * reach) / self.rate_hz
            if 0 < t < end:
                return t

    def _is_correct(self) -> bool:
        return self._rng.random() < self.accuracy
