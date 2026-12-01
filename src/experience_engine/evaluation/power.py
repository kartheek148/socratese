"""Sizing and power for promotion evidence and comparisons (pure, deterministic, stdlib only).

Two questions this module answers *before* any run is made:

* How many observations does a shadow/canary gate need so that it promotes a bad asset with
  probability <= alpha and rejects a good one with probability <= beta? (`sized_acceptance`)
* How many distinct tasks (and repetitions) does a paired comparison need to resolve a given
  difference? (`required_tasks`, `minimum_detectable_effect`)

Model for paired task-level comparisons: task t has a latent success probability q_t shared by
both arms (it cancels in the paired difference); each repetition is an independent Bernoulli draw;
the asset adds an effect `delta` to q_t, optionally varying across tasks with standard deviation
`tau` (heterogeneity that repetitions cannot average away). The between-task variance of q_t is
summarised by the intraclass correlation `icc` of two draws of one procedure on one task.
"""

import math
from dataclasses import dataclass
from statistics import NormalDist

_N = NormalDist()


def z(q: float) -> float:
    return _N.inv_cdf(q)


def binom_pmf(k: int, n: int, p: float) -> float:
    if k < 0 or k > n:
        return 0.0
    if p <= 0.0:
        return 1.0 if k == 0 else 0.0
    if p >= 1.0:
        return 1.0 if k == n else 0.0
    return math.exp(
        math.lgamma(n + 1)
        - math.lgamma(k + 1)
        - math.lgamma(n - k + 1)
        + k * math.log(p)
        + (n - k) * math.log1p(-p)
    )


def binom_sf(k: int, n: int, p: float) -> float:
    """P(X >= k) for X ~ Binomial(n, p)."""
    if k <= 0:
        return 1.0
    if k > n:
        return 0.0
    return min(1.0, sum(binom_pmf(i, n, p) for i in range(k, n + 1)))


# ---- shadow / canary acceptance rules -------------------------------------------------------
@dataclass(frozen=True)
class Acceptance:
    """Accept the asset iff at least `k` of `n` observations verified.

    The registry's rollout gates compare `verified / n` with a rate, so `rate = k / n` encodes
    exactly this rule (X >= k  <=>  X / n >= k / n)."""

    n: int
    k: int
    p_bad: float
    p_good: float
    false_accept: float  # P(accept | true success = p_bad)
    false_reject: float  # P(reject | true success = p_good)

    @property
    def rate(self) -> float:
        return self.k / self.n

    @property
    def canary_success_floor(self) -> float:
        """`min_canary_success_rate`: blocks iff verified / n < rate; k / n is exact."""
        return self.k / self.n

    @property
    def shadow_failure_ceiling(self) -> float:
        """`max_shadow_failure_rate`: the registry blocks iff 1 - verified / n > rate. The epsilon
        keeps float rounding of 1 - v / n from rejecting exactly k verified observations."""
        return (self.n - self.k) / self.n + 1e-9


def acceptance_prob(n: int, k: int, p: float) -> float:
    return binom_sf(k, n, p)


def sized_acceptance(
    p_bad: float, p_good: float, alpha: float, beta: float, *, n_max: int = 400
) -> Acceptance:
    """Smallest n (and then the smallest k) with P(accept | p_bad) <= alpha and
    P(reject | p_good) <= beta."""
    if not (0.0 < p_bad < p_good < 1.0):
        raise ValueError("need 0 < p_bad < p_good < 1")
    if not (0.0 < alpha < 1.0 and 0.0 < beta < 1.0):
        raise ValueError("alpha and beta must be in (0, 1)")
    for n in range(1, n_max + 1):
        k = next((k for k in range(0, n + 1) if binom_sf(k, n, p_bad) <= alpha), None)
        if k is None:
            continue
        accept_good = binom_sf(k, n, p_good)
        if 1.0 - accept_good <= beta:
            return Acceptance(n, k, p_bad, p_good, binom_sf(k, n, p_bad), 1.0 - accept_good)
    raise ValueError(f"no rule with n <= {n_max} meets alpha={alpha}, beta={beta}")


# ---- evidence sizes --------------------------------------------------------------------------
def zero_event_tasks(margin: float, confidence: float = 0.95, *, floor: float = 0.02) -> int:
    """Tasks needed so that *no* observed difference still bounds the true harm below `margin`
    (exact: (1 - margin)^n <= 1 - confidence). A zero margin is treated as `floor`."""
    m = max(margin, floor)
    return math.ceil(math.log(1.0 - confidence) / math.log(1.0 - m))


def icc_two_draws(pairs: list[tuple[float, float]]) -> float:
    """One-way ANOVA estimate of the intraclass correlation from two draws per task."""
    n = len(pairs)
    if n < 2:
        raise ValueError("need at least two tasks")
    grand = sum(a + b for a, b in pairs) / (2 * n)
    msb = 2 * sum(((a + b) / 2 - grand) ** 2 for a, b in pairs) / (n - 1)
    msw = sum((a - b) ** 2 / 2 for a, b in pairs) / n
    total = msb + msw
    return 0.0 if total == 0 else max(0.0, (msb - msw) / total)


def design_effect(reps: int, icc: float) -> float:
    """Variance inflation of a task-level *unpaired* rate from `reps` correlated repetitions."""
    return 1.0 + (reps - 1) * icc


def paired_sd(mu: float, icc: float, reps: int, tau: float = 0.0) -> float:
    """SD of the task-level paired difference (asset mean - baseline mean over `reps` draws).

    The shared task difficulty cancels; what remains is draw noise, 2 E[q(1-q)] / reps with
    E[q(1-q)] = mu (1 - mu) (1 - icc), plus any heterogeneity of the asset effect (`tau`)."""
    if not 0.0 <= mu <= 1.0 or not 0.0 <= icc <= 1.0 or reps < 1 or tau < 0.0:
        raise ValueError("invalid paired_sd arguments")
    return math.sqrt(2.0 * mu * (1.0 - mu) * (1.0 - icc) / reps + tau**2)


def required_tasks(
    effect: float,
    sd: float,
    *,
    margin: float = 0.0,
    alpha: float = 0.05,
    power: float = 0.8,
    two_sided: bool = False,
) -> int:
    """Distinct tasks for a paired test of H0: diff <= -margin to reach `power` when the true
    difference is `effect` (margin 0: superiority; two_sided halves alpha)."""
    gap = effect + margin
    if gap <= 0:
        raise ValueError("effect + margin must be positive")
    a = alpha / 2 if two_sided else alpha
    return math.ceil(((z(1.0 - a) + z(power)) * sd / gap) ** 2)


def minimum_detectable_effect(
    n_tasks: int,
    sd: float,
    *,
    margin: float = 0.0,
    alpha: float = 0.05,
    power: float = 0.8,
    two_sided: bool = False,
) -> float:
    """Smallest true difference proven (non-inferior to -margin) with probability `power`."""
    a = alpha / 2 if two_sided else alpha
    return (z(1.0 - a) + z(power)) * sd / math.sqrt(n_tasks) - margin


def power_paired(
    n_tasks: int,
    effect: float,
    sd: float,
    *,
    margin: float = 0.0,
    alpha: float = 0.05,
    two_sided: bool = False,
) -> float:
    """Normal-approximation power of the paired test for a true difference `effect`."""
    a = alpha / 2 if two_sided else alpha
    return _N.cdf((effect + margin) * math.sqrt(n_tasks) / sd - z(1.0 - a))


@dataclass(frozen=True)
class ReplicateCalibration:
    """What two draws of the *same* procedure on the same tasks say about run-to-run noise."""

    n_tasks: int
    mean: float
    agreement: float  # share of tasks with the same outcome in both draws
    icc: float
    null_regression_rate: float  # P(draw 2 fails | draw 1 solved): the regression rate of a no-op


def calibrate_replicates(pairs: list[tuple[bool, bool]]) -> ReplicateCalibration:
    n = len(pairs)
    mean = sum(a + b for a, b in pairs) / (2 * n)
    solved = [b for a, b in pairs if a]
    return ReplicateCalibration(
        n_tasks=n,
        mean=mean,
        agreement=sum(a == b for a, b in pairs) / n,
        icc=icc_two_draws([(float(a), float(b)) for a, b in pairs]),
        null_regression_rate=(sum(1 for b in solved if not b) / len(solved)) if solved else 0.0,
    )
