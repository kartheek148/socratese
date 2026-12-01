"""M6.7 exploratory replay on the committed M6.5 data (recorded evaluations and comparison rows)."""

import json
from pathlib import Path

import pytest

from experience_engine.domain.evaluation import EvaluationReport, Verdict
from experience_engine.domain.experiment import ExperimentResult, RunRow
from experience_engine.evaluation.policy_replay import (
    excess_check,
    render_excess_check,
    render_replay,
    replay_reports,
)

DATA = Path(__file__).resolve().parents[2] / "docs/evaluations/data"
CMP = DATA / "real-environment-comparison-gemini-2.5-flash.json"
EXP = DATA / "real-environment-experimental-capabilities-gemini-2.5-flash.json"


def arm(path: Path, name: str) -> list[RunRow]:
    return [r for r in ExperimentResult.model_validate_json(path.read_text()).rows if r.arm == name]


@pytest.fixture(scope="module")
def reports() -> list[EvaluationReport]:
    raw = json.loads((DATA / "m65-gate-reports.json").read_text())
    return [EvaluationReport.model_validate(x) for x in raw["reports"]]


def test_the_stored_m65_gate_evaluations_are_the_twenty_recorded_decisions(
    reports: list[EvaluationReport],
) -> None:
    assert len(reports) == 20
    assert {r.policy_name for r in reports} == {"default-low"}
    assert sum(r.verdict == Verdict.PASS for r in reports) == 9  # the nine that were approved


def test_m65_evidence_can_never_pass_under_paired_v3_it_is_underpowered(
    reports: list[EvaluationReport],
) -> None:
    rows = replay_reports(reports)
    assert len(rows) == 20
    assert all(r.v3_verdict != "PASS" for r in rows)
    # one seed and 24 paired tasks (12 where an early stop cut the evaluation): the gates are open
    assert {r.seeds for r in rows} == {1}
    assert max(r.n_paired for r in rows) == 24
    assert all(r.ni_status in ("open", "fail") and r.excess_status == "open" for r in rows)
    by = {r.asset.split(".")[0].replace("mem_", ""): r for r in rows if r.kind == "CAPABILITY"}
    assert by["timeout"].recorded_verdict == "PASS"  # the capability the canary later rolled back
    assert by["timeout"].mean_diff == pytest.approx(0.458, abs=1e-3)
    assert "| CAP `timeout" in render_replay(rows)


def test_a_second_run_of_the_baseline_has_no_excess_on_real_draws_but_raw_regressions() -> None:
    a, f = arm(CMP, "A"), arm(CMP, "F")
    checks = {c.group: c for c in excess_check([a, f], arm(EXP, "A"))}
    overall = checks["ALL"]
    assert (overall.n_tasks, overall.n_selected) == (208, 154)
    assert overall.lo <= 0.0 <= overall.hi  # a no-op: the 95% interval covers zero
    assert abs(overall.mean) < 0.05
    assert checks["cache"].mean == 0.0 and checks["cache"].n_selected == 32
    # the quantity the old gates bound is far from zero for the very same no-op (audit F1)
    solved = {r.task_id for r in a if r.verified}
    second = {r.task_id: r.verified for r in arm(EXP, "A")}
    raw = sum(not second[t] for t in solved) / len(solved)
    assert raw > 0.15


def test_capabilities_the_gates_stopped_show_no_gross_harm_beyond_the_baselines_noise() -> None:
    checks = {c.group: c for c in excess_check([arm(CMP, "A"), arm(CMP, "F")], arm(EXP, "E"))}
    assert checks["ALL"].hi < 0.0  # they broke fewer tasks than a second draw of the baseline
    assert checks["timeout"].hi < 0.0 and checks["health"].hi < 0.0
    text = render_excess_check("title", list(checks.values()))
    assert "mean excess" in text and "| ALL | 208 |" in text
