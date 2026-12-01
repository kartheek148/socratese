import pytest

from experience_engine.evaluation.noise import noise_table, render_noise
from experience_engine.evaluation.power import (
    binom_pmf,
    binom_sf,
    calibrate_replicates,
    design_effect,
    icc_two_draws,
    minimum_detectable_effect,
    paired_sd,
    power_paired,
    required_tasks,
    sized_acceptance,
    zero_event_tasks,
)


def test_binomial_tail_matches_direct_sum() -> None:
    assert binom_sf(4, 5, 0.6) == pytest.approx(0.33696, abs=1e-5)
    assert sum(binom_pmf(k, 9, 0.3) for k in range(10)) == pytest.approx(1.0)
    assert binom_sf(0, 5, 0.1) == 1.0
    assert binom_sf(6, 5, 0.9) == 0.0
    assert binom_pmf(0, 4, 0.0) == 1.0 and binom_pmf(4, 4, 1.0) == 1.0


def test_existing_canary_cannot_enforce_a_tolerance() -> None:
    # 4 of 5 (the M6 canary) promotes a 60% asset one time in three and rejects a 85% one 1 in 6
    assert binom_sf(4, 5, 0.6) == pytest.approx(0.337, abs=1e-3)
    assert 1 - binom_sf(4, 5, 0.85) == pytest.approx(0.165, abs=1e-3)


@pytest.mark.parametrize(
    ("p_bad", "p_good", "alpha", "beta", "n", "k"),
    [
        (0.5, 0.85, 0.10, 0.15, 9, 7),
        (0.6, 0.85, 0.10, 0.10, 21, 16),
        (0.7, 0.92, 0.05, 0.10, 28, 24),
        (0.8, 0.97, 0.025, 0.10, 34, 32),
    ],
)
def test_sized_acceptance_is_minimal_and_meets_both_error_bounds(
    p_bad: float, p_good: float, alpha: float, beta: float, n: int, k: int
) -> None:
    a = sized_acceptance(p_bad, p_good, alpha, beta)
    assert (a.n, a.k) == (n, k)
    assert a.false_accept <= alpha and a.false_reject <= beta
    # minimal: no smaller n has any k meeting both bounds
    for m in range(1, a.n):
        assert not any(
            binom_sf(j, m, p_bad) <= alpha and 1 - binom_sf(j, m, p_good) <= beta
            for j in range(m + 1)
        )


def test_sized_acceptance_rejects_impossible_or_invalid_specs() -> None:
    with pytest.raises(ValueError):
        sized_acceptance(0.9, 0.5, 0.1, 0.1)
    with pytest.raises(ValueError):
        sized_acceptance(0.5, 0.85, 0.0, 0.1)
    with pytest.raises(ValueError):
        sized_acceptance(0.5, 0.51, 0.01, 0.01, n_max=50)


@pytest.mark.parametrize("spec", [(0.5, 0.85, 0.10, 0.15), (0.6, 0.85, 0.10, 0.10)])
def test_rates_reproduce_the_rule_under_the_registrys_own_float_arithmetic(
    spec: tuple[float, float, float, float],
) -> None:
    a = sized_acceptance(*spec)
    for v in range(a.n + 1):
        # governance/registry.py: shadow blocks iff 1 - v/n > ceiling; canary iff v/n < floor
        shadow_ok = not (1 - v / a.n > a.shadow_failure_ceiling)
        canary_ok = not (v / a.n < a.canary_success_floor)
        assert shadow_ok == canary_ok == (v >= a.k), (v, a)


def test_every_size_up_to_100_round_trips_through_the_rate_encoding() -> None:
    for n in range(1, 101):
        for k in range(n + 1):
            floor = k / n
            ceiling = (n - k) / n + 1e-9
            for v in range(n + 1):
                assert (not (v / n < floor)) == (v >= k)
                assert (not (1 - v / n > ceiling)) == (v >= k)


def test_zero_event_tasks_is_exact() -> None:
    assert zero_event_tasks(0.10) == 29
    assert zero_event_tasks(0.05) == 59
    assert zero_event_tasks(0.02) == 149
    assert zero_event_tasks(0.0) == zero_event_tasks(0.02)  # zero margin is floored
    assert zero_event_tasks(0.0, 0.975) == 183
    n = zero_event_tasks(0.05)
    assert (1 - 0.05) ** n <= 0.05 < (1 - 0.05) ** (n - 1)


def test_icc_is_zero_for_independent_draws_and_one_for_identical_tasks_with_spread() -> None:
    assert icc_two_draws([(0.0, 0.0), (1.0, 1.0), (0.0, 0.0), (1.0, 1.0)]) == pytest.approx(1.0)
    assert icc_two_draws([(1.0, 1.0)] * 5) == 0.0  # no variance at all
    assert icc_two_draws([(1.0, 0.0), (0.0, 1.0), (1.0, 0.0), (0.0, 1.0)]) == 0.0  # clamped
    with pytest.raises(ValueError):
        icc_two_draws([(1.0, 1.0)])


def test_design_effect_and_paired_sd() -> None:
    assert design_effect(1, 0.9) == 1.0
    assert design_effect(3, 0.2) == pytest.approx(1.4)
    # shared task difficulty cancels: sd depends on within-task noise, shrinks with repetitions
    sd1 = paired_sd(0.6, 0.15, 1)
    assert sd1 == pytest.approx(0.6387, abs=1e-4)
    assert paired_sd(0.6, 0.15, 4) == pytest.approx(sd1 / 2)
    assert paired_sd(0.6, 0.15, 4, tau=0.2) > paired_sd(0.6, 0.15, 4)
    assert paired_sd(0.5, 0.0, 1, tau=0.3) == pytest.approx(
        (0.5 + 0.3**2) ** 0.5
    )  # tau adds variance
    assert paired_sd(1.0, 0.0, 1) == 0.0  # ceiling family: no draw noise
    with pytest.raises(ValueError):
        paired_sd(1.2, 0.1, 1)


def test_required_tasks_mde_and_power_are_consistent() -> None:
    sd = paired_sd(0.6, 0.15, 1)
    assert required_tasks(0.10, sd, margin=0.05) == 113
    assert required_tasks(0.0, sd, margin=0.05) == 1009  # a neutral asset needs ~9x the evidence
    n = required_tasks(0.10, sd, margin=0.05)
    assert (
        power_paired(n, 0.10, sd, margin=0.05) >= 0.80 > power_paired(n - 5, 0.10, sd, margin=0.05)
    )
    mde = minimum_detectable_effect(24, sd, margin=0.05)
    assert mde == pytest.approx(0.274, abs=1e-3)
    assert power_paired(24, mde, sd, margin=0.05) == pytest.approx(0.80, abs=1e-6)
    with pytest.raises(ValueError):
        required_tasks(-0.05, sd, margin=0.05)


def test_two_sided_needs_more_tasks_than_one_sided() -> None:
    sd = 0.5
    assert required_tasks(0.1, sd, two_sided=True) > required_tasks(0.1, sd)


def test_calibrate_replicates() -> None:
    # 4 tasks: solved/solved, solved/failed, failed/failed, failed/solved
    cal = calibrate_replicates([(True, True), (True, False), (False, False), (False, True)])
    assert cal.n_tasks == 4
    assert cal.mean == pytest.approx(0.5)
    assert cal.agreement == pytest.approx(0.5)
    assert cal.null_regression_rate == pytest.approx(0.5)  # 1 of the 2 first-draw successes failed
    ceiling = calibrate_replicates([(True, True)] * 6)
    assert ceiling.null_regression_rate == 0.0 and ceiling.icc == 0.0
    nothing = calibrate_replicates([(False, False)] * 3)
    assert nothing.null_regression_rate == 0.0


def test_noise_table_groups_and_renders() -> None:
    first = {"a1": 1.0, "a2": 1.0, "b1": 1.0, "b2": 0.0, "b3": 1.0, "b4": 0.0}
    second = {"a1": 1.0, "a2": 1.0, "b1": 0.0, "b2": 0.0, "b3": 1.0, "b4": 1.0, "zz": 1.0}
    group = {"a1": "A", "a2": "A", "b1": "B", "b2": "B", "b3": "B", "b4": "B", "zz": "B"}
    rows = {r.group: r for r in noise_table(first, second, group)}
    assert set(rows) == {"A", "B", "ALL"}  # `zz` has no first draw and is excluded
    assert rows["A"].calibration.null_regression_rate == 0.0
    assert rows["B"].solved_first == 2 and rows["B"].null_regressions == 1
    assert rows["ALL"].calibration.n_tasks == 6
    text = render_noise(list(rows.values()))
    assert "null regression rate" in text and "| B | 4 |" in text
