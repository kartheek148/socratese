"""M6.7 operating-characteristic study: deterministic, runs the production gates."""

import pytest

from experience_engine.domain.evaluation import Verdict
from experience_engine.evaluation.policy_oc import (
    Cell,
    CellResult,
    beta_params,
    check_spec,
    evaluate_cell,
    results_from_json,
    results_to_json,
    sized_rule_table,
    specification_grid,
    verdict_of,
)
from experience_engine.evaluation.policy_oc_report import render_oc
from experience_engine.evaluation.power import sized_acceptance


def fake(cell: Cell, n: int, *, v3: dict[str, int], excess: float = 0.0) -> CellResult:
    return CellResult(
        cell=cell,
        n_sim=n,
        resamples=1000,
        verdicts={"count": {"FAIL": n}, "v2": {"FAIL": n}, "v3": v3},
        gates={"v3:excess": {"pass": n}, "v3:noninferiority": {"pass": n}},
        mean_excess=excess,
        mean_diff=0.0,
        mean_realised_effect=cell.delta,
    )


def test_verdict_combination_is_a_conjunction_with_fail_dominating() -> None:
    assert verdict_of([("pass", ""), None, ("pass", "")]) == Verdict.PASS
    assert verdict_of([("pass", ""), ("open", "")]) == Verdict.INCONCLUSIVE
    assert verdict_of([("open", ""), ("fail", "")]) == Verdict.FAIL
    assert verdict_of([]) == Verdict.PASS


def test_beta_parameters_have_the_requested_mean_and_icc() -> None:
    a, b = beta_params(0.6, 0.15)
    assert a / (a + b) == pytest.approx(0.6)
    assert 1 / (a + b + 1) == pytest.approx(0.15)  # intraclass correlation of a beta-binomial


def test_a_cell_is_reproducible_and_the_salt_changes_the_draws() -> None:
    c = Cell(0.6, 0.10)
    a, b = evaluate_cell(c, 6), evaluate_cell(c, 6)
    assert a == b
    assert evaluate_cell(c, 6, salt="x") != a
    assert sum(a.verdicts["v3"].values()) == sum(a.verdicts["count"].values()) == 6


def test_production_gates_separate_good_harmful_and_underpowered_assets() -> None:
    good = evaluate_cell(Cell(0.6, 0.10), 12)
    harmful = evaluate_cell(Cell(0.6, -0.20), 12)
    small = evaluate_cell(Cell(0.6, 0.10, tasks=24, reps=1), 12)
    assert good.p("v3", Verdict.PASS) >= 0.75 and good.p("count", Verdict.PASS) == 0.0
    assert harmful.p("v3", Verdict.PASS) == 0.0 and harmful.p("v3", Verdict.FAIL) > 0.5
    assert small.p("v3", Verdict.PASS) == 0.0  # below the 59-task floor, one baseline draw
    assert small.gates["v3:excess"].get("open") == 12


def test_the_specification_check_applies_the_stated_thresholds() -> None:
    n = 1000
    ok = [
        fake(Cell(0.6, -0.15), n, v3={"FAIL": n - 50, "PASS": 50}),  # S1: exactly 5% is allowed
        fake(Cell(0.6, 0.10), n, v3={"PASS": 800, "INCONCLUSIVE": 200}),  # S2: exactly 80%
        fake(Cell(0.98, 0.0), n, v3={"PASS": 801, "INCONCLUSIVE": 199}),  # S3
    ]
    lines = {(ln.id, ln.cell): ln for ln in check_spec(ok)}
    assert all(ln.met for ln in lines.values()), lines
    bad = [
        fake(Cell(0.6, -0.15), n, v3={"FAIL": n - 51, "PASS": 51}),
        fake(Cell(0.6, 0.10), n, v3={"PASS": 799, "INCONCLUSIVE": 201}),
        fake(Cell(0.6, 0.0), n, v3={"FAIL": 51, "INCONCLUSIVE": n - 51}),  # S4
        fake(Cell(0.6, -0.05), n, v3={"PASS": 71, "FAIL": n - 71}),  # S1b: more than 7%
    ]
    met = {(ln.id, ln.cell): ln.met for ln in check_spec(bad)}
    assert met == {
        ("S1", Cell(0.6, -0.15).label): False,
        ("S2", Cell(0.6, 0.10).label): False,
        ("S4", Cell(0.6, 0.0).label): False,
        ("S7", Cell(0.6, 0.0).label): True,  # the statistic itself is unbiased in this fake
        ("S1b", Cell(0.6, -0.05).label): False,
    }


def test_s7_flags_a_biased_excess_statistic() -> None:
    lines = check_spec([fake(Cell(0.6, 0.0), 2000, v3={"INCONCLUSIVE": 2000}, excess=0.011)])
    assert [(ln.id, ln.met) for ln in lines if ln.id == "S7"] == [("S7", False)]
    lines = check_spec([fake(Cell(0.6, 0.0), 2000, v3={"INCONCLUSIVE": 2000}, excess=-0.01)])
    assert [(ln.id, ln.met) for ln in lines if ln.id == "S7"] == [("S7", True)]


def test_s5_requires_exactly_zero_promotions_below_the_floor() -> None:
    c = Cell(0.6, 0.10, tasks=24, reps=1)
    zero = [fake(c, 100, v3={"INCONCLUSIVE": 100})]
    one = [fake(c, 100, v3={"INCONCLUSIVE": 99, "PASS": 1})]
    assert all(ln.met for ln in check_spec(zero))
    assert not all(ln.met for ln in check_spec(one))


def test_the_grid_covers_every_preregistered_cell() -> None:
    labels = {c.label: n for c, n in specification_grid()}
    for mu in (0.30, 0.60, 0.90, 0.98):
        for d in (-0.20, -0.15, -0.05, 0.0, 0.10):
            assert Cell(mu, d).label in labels
        for d in (-0.05, 0.0, 0.10):
            assert Cell(mu, d, tasks=24, reps=1).label in labels
        assert labels[Cell(mu, 0.0).label] == 2000  # S7 needs 2,000 simulations
        assert labels[Cell(mu, -0.15).label] == 1000


def test_sized_rules_realise_their_error_rates_and_monte_carlo_agrees() -> None:
    rows = sized_rule_table(mc=4000)
    assert len(rows) == 6
    for r in rows:
        assert float(r["false_accept_exact"]) <= float(r["alpha"])
        assert float(r["false_reject_exact"]) <= float(r["beta"])
        assert abs(float(r["false_accept_mc"]) - float(r["false_accept_exact"])) < 0.03
        assert abs(float(r["false_reject_mc"]) - float(r["false_reject_exact"])) < 0.03
    low = next(r for r in rows if r["rule"] == "low canary")
    assert (low["n"], low["k"]) == (sized_acceptance(0.6, 0.85, 0.10, 0.10).n, 16)


def test_results_round_trip_and_the_report_renders() -> None:
    results = [evaluate_cell(Cell(0.6, 0.0), 3), evaluate_cell(Cell(0.6, -0.15), 3)]
    meta = {"n_sim": 3}
    text = results_to_json(results, meta)
    assert results_from_json(text) == (meta, results)
    md = render_oc(meta, results, sized_rule_table(mc=500))
    assert "Pre-registered requirements" in md and "**mu = 0.60**" in md
    assert "low canary" in md
