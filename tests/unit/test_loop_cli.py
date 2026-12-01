"""ee-loop keeps the two planes apart: each worker refuses the wrong access and the supervisor
gives each child only the environment its plane may hold."""

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from experience_engine import loop_cli
from experience_engine.domain.automation import LoopPolicy


def test_the_learning_worker_refuses_to_start_with_evaluator_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EE_EVALUATOR_ROLE", "evaluator")
    assert loop_cli.main(["learn", "--tenant", "t", "--once"]) == 3


def test_the_evaluator_worker_refuses_to_start_without_evaluator_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("EE_EVALUATOR_ROLE", raising=False)
    assert loop_cli.main(["evaluate", "--tenant", "t", "--once"]) == 3


def test_the_evaluator_worker_needs_private_data(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EE_EVALUATOR_ROLE", "evaluator")
    monkeypatch.delenv("EE_PRIVATE_DATASET_ROOT", raising=False)
    assert loop_cli.main(["evaluate", "--tenant", "t", "--once"]) == 3


class FakePopen:
    started: list[tuple[list[str], dict[str, str]]] = []

    def __init__(self, argv: list[str], env: dict[str, str]) -> None:
        FakePopen.started.append((argv, env))

    def poll(self) -> int:
        return 0

    def terminate(self) -> None: ...

    def wait(self, timeout: float | None = None) -> int:
        return 0


def test_the_supervisor_gives_each_worker_only_the_access_its_plane_may_hold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakePopen.started = []
    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    monkeypatch.setenv("EE_PRIVATE_DATASET_ROOT", "/secret/validation")
    monkeypatch.setenv("EE_PRIVATE_DATASET_SEED", "12345")
    monkeypatch.setenv("EE_GCP_CREDENTIALS_FILE", "/secret/key.json")
    monkeypatch.setenv("EE_DATABASE_URL", "postgresql://db")
    monkeypatch.setenv("EE_EVALUATOR_ROLE", "somebody-elses")
    code = loop_cli.main(
        ["run", "--tenant", "a", "--tenant", "b", "--llm", "vertex", "--workers", "8",
         "--private-root", "/secret/validation", "--no-auto-activate", "--every", "60"]
    )  # fmt: skip
    assert code == 0
    (learn_argv, learn_env), (eval_argv, eval_env) = FakePopen.started

    assert not set(loop_cli.EVALUATOR_ONLY_ENV) & set(learn_env)
    assert learn_env["EE_DATABASE_URL"] == "postgresql://db"  # it still reaches its own database
    assert eval_env["EE_EVALUATOR_ROLE"] == "evaluator"
    assert eval_env["EE_PRIVATE_DATASET_ROOT"] == "/secret/validation"

    assert "--llm" not in learn_argv
    assert "--private-root" not in learn_argv and "--min-support" in learn_argv
    assert eval_argv[eval_argv.index("--llm") + 1] == "vertex"
    assert eval_argv[eval_argv.index("--workers") + 1] == "8"
    for argv in (learn_argv, eval_argv):
        assert argv.count("--tenant") == 2 and "--no-auto-activate" in argv
        assert argv[argv.index("--every") + 1] == "60.0"


def test_the_supervisor_forwards_policy_set_seeds_and_counterfactuals_to_the_evaluator_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakePopen.started = []
    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    monkeypatch.setenv("EE_PRIVATE_DATASET_ROOT", "/secret/validation")
    code = loop_cli.main(
        ["run", "--tenant", "a", "--policy-set", "paired-v3", "--seeds", "0", "1",
         "--counterfactual-policy-set", "default", "--counterfactual-policy-set", "risk-v2"]
    )  # fmt: skip
    assert code == 0
    (learn_argv, _), (eval_argv, _) = FakePopen.started
    assert eval_argv[eval_argv.index("--policy-set") + 1] == "paired-v3"
    assert eval_argv[eval_argv.index("--seeds") + 1 : eval_argv.index("--seeds") + 3] == ["0", "1"]
    cf = [eval_argv[i + 1] for i, a in enumerate(eval_argv) if a == "--counterfactual-policy-set"]
    assert cf == ["default", "risk-v2"]
    assert "--counterfactual-policy-set" not in learn_argv and "--policy-set" not in learn_argv


def parse(*extra: str) -> Any:
    from argparse import ArgumentParser

    p = ArgumentParser()
    loop_cli._common(p)
    return p.parse_args(["--tenant", "t", *extra])


def test_policy_comes_from_defaults_then_a_file_then_explicit_flags(tmp_path: Path) -> None:
    assert loop_cli._policy(parse()) == LoopPolicy()
    cfg = tmp_path / "loop.json"
    cfg.write_text(json.dumps({"min_new_cases_to_compile": 20, "auto_activate": True}))
    from_file = loop_cli._policy(parse("--loop-policy", str(cfg)))
    assert from_file.min_new_cases_to_compile == 20 and from_file.auto_activate is True
    flagged = loop_cli._policy(
        parse("--loop-policy", str(cfg), "--no-auto-activate", "--max-tokens-per-cycle", "5000")
    )
    assert flagged.auto_activate is False and flagged.max_tokens_per_cycle == 5000
    assert flagged.min_new_cases_to_compile == 20  # flags override only what they name
    cfg.write_text(json.dumps({"min_new_cases_to_compile": 0}))
    with pytest.raises(ValueError):  # an invalid policy never runs
        loop_cli._policy(parse("--loop-policy", str(cfg)))
