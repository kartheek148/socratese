"""M6.6 integration (real PostgreSQL, fake model, real filesystem sandbox): the API drives the
whole loop and is tenant-isolated, while promotion stays with the evaluator plane."""

from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from test_learning_e2e import Env
from test_loop_e2e import Loop
from test_registry_e2e import COMMITTED

from experience_engine.adapters.db import tables as t
from experience_engine.adapters.llm.fake import HeuristicDecisionProvider, HeuristicFakeLLM
from experience_engine.api.app import create_app
from experience_engine.api.auth import KeyRegistry, Principal, Scope, hash_key
from experience_engine.api_wiring import SqlTaskExecutor, build_services
from experience_engine.bench.dataset import DatasetLoader, EvaluatorAccess
from experience_engine.domain.automation import LoopPolicy
from experience_engine.domain.benchmark import ModelSettings, Split
from experience_engine.evaluation.policy import builtin_policies
from experience_engine.loop_wiring import Registries

pytestmark = pytest.mark.integration


def pool_task_body() -> dict[str, Any]:
    """A public discovery task of the pool family, as an API request body."""
    bench = next(
        b
        for b in DatasetLoader(COMMITTED, EvaluatorAccess()).load(Split.DISCOVERY).tasks
        if b.family == "pool"
    )
    task = bench.task
    return {
        "objective": task.objective,
        "inputs": task.inputs,
        "task_family": task.task_family,
        "allowed_tools": task.allowed_tools,
        "risk_level": task.risk_level,
        "max_tokens": task.max_tokens,
        "max_steps": task.max_steps,
        "max_tool_calls": task.max_tool_calls,
        "deadline_ms": task.deadline_ms,
        "success_criteria": [c.model_dump(mode="json") for c in task.success_criteria],
        "files": bench.environment.files,
    }


@pytest.fixture
def stack(engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setenv("EE_ENVIRONMENT", "fs")
    env = Env(engine, tmp_path)
    loop = Loop(env, tmp_path, LoopPolicy(min_new_cases_to_compile=1))
    env.persist(Split.DISCOVERY, tenant=loop.tenant)
    env.deliver_events()
    keys = KeyRegistry(
        [
            (hash_key("tok-mine"), Principal("mine", loop.tenant, frozenset(Scope))),
            (hash_key("tok-other"), Principal("other", "someone-else", frozenset(Scope))),
        ]
    )
    model = ModelSettings(provider="fake", model="heuristic-fake/1")
    executor = SqlTaskExecutor(
        engine=engine,
        artifacts=env.artifacts,
        llm=HeuristicFakeLLM(),
        decisions_for=lambda _llm: HeuristicDecisionProvider(),
        model=model,
    )
    regs = Registries(engine, builtin_policies("default"), loop.clock, env.artifacts)
    services = build_services(engine=engine, artifacts=env.artifacts, executor=executor, regs=regs)
    return {
        "loop": loop,
        "client": TestClient(create_app(services, keys)),
        "mine": {"Authorization": "Bearer tok-mine"},
        "other": {"Authorization": "Bearer tok-other"},
        "engine": engine,
    }


def request_and_run(stack: dict[str, Any], plane: str) -> dict[str, Any]:
    """The API queues the cycle; only the worker of that plane runs it."""
    c, h, loop = stack["client"], stack["mine"], stack["loop"]
    queued = c.post("/v1/learning/cycles", headers=h, json={"plane": plane})
    assert queued.status_code == 202 and queued.json()["status"] == "REQUESTED"
    assert queued.json()["started_at"] is None and queued.json()["trigger"] == "API"
    cycle_id = queued.json()["cycle_id"]
    assert c.get(f"/v1/learning/cycles/{cycle_id}/events", headers=h).json() == []  # nothing ran
    worker = loop.learner if plane == "LEARNING" else loop.evaluator
    assert worker.tick(loop.tenant) is not None
    done = c.get(f"/v1/learning/cycles/{cycle_id}", headers=h).json()
    assert done["status"] == "SUCCEEDED" and done["requested_by"] == "api:mine"
    return done  # type: ignore[no-any-return]


def asset_states(stack: dict[str, Any], headers: dict[str, str]) -> dict[str, str]:
    body = stack["client"].get("/v1/assets", headers=headers).json()
    return {f"{a['kind']}:{a['asset_id']}": a["state"] for a in body}


def test_the_api_closes_the_loop_from_request_to_a_served_capability_and_back(
    stack: dict[str, Any],
) -> None:
    c, h, other = stack["client"], stack["mine"], stack["other"]
    body = pool_task_body()

    baseline = c.post("/v1/tasks", headers=h, json=body).json()  # nothing learned yet
    assert baseline["verified"] and baseline["capability_version"] is None
    assert baseline["status"] == "VERIFIED_SUCCESS" and baseline["tokens"] > 1000
    stack["loop"].env.deliver_events()  # (the run above is not part of the learning below)

    learned = request_and_run(stack, "LEARNING")
    assert learned["summary"]["candidates_registered"] == 2 and learned["summary"]["compiled"]
    assert set(asset_states(stack, h).values()) == {"CANDIDATE"}  # proposing is not promoting
    events = c.get(f"/v1/learning/cycles/{learned['cycle_id']}/events", headers=h).json()
    assert {e["stage"] for e in events} >= {"INGEST", "COMPILE", "BUILD_MEMORY"}

    request_and_run(stack, "EVALUATOR")
    states = asset_states(stack, h)
    active = sorted(a for a, s in states.items() if s == "ACTIVE")
    assert len(active) == 2 and all(a.startswith("CAPABILITY:") for a in active)

    served = c.post("/v1/tasks", headers=h, json=body).json()  # now answered by the capability
    assert served["verified"] and served["capability_version"] == "pool.f12f4fa920@1"
    assert served["tokens"] < baseline["tokens"] / 5

    pool = next(a for a in active if a.startswith("CAPABILITY:pool"))
    asset_id = pool.split(":", 1)[1]
    url = f"/v1/assets/CAPABILITY/{asset_id}/1/rollback"
    assert c.post(url, headers=other, json={"reason": "not mine"}).status_code == 404
    assert asset_states(stack, h)[pool] == "ACTIVE"  # another tenant cannot touch it
    rolled = c.post(url, headers=h, json={"reason": "regression seen in production"})
    assert rolled.status_code == 200 and rolled.json()["state"] == "ROLLED_BACK"
    fallback = c.post("/v1/tasks", headers=h, json=body).json()  # back to general planning
    assert fallback["verified"] and fallback["capability_version"] is None
    assert fallback["tokens"] > served["tokens"]

    with stack["engine"].connect() as conn:  # the rollback is audited with the API caller
        actors = conn.execute(
            sa.select(t.capability_transitions.c.actor, t.capability_transitions.c.reason).where(
                t.capability_transitions.c.tenant_id == stack["loop"].tenant,
                t.capability_transitions.c.to_state == "ROLLED_BACK",
            )
        ).all()
    assert [a for a, _ in actors] == ["api:mine"]
    assert "regression seen in production" in actors[0][1]


def test_runs_are_persisted_tagged_by_source_and_never_become_learning_input(
    stack: dict[str, Any],
) -> None:
    c, h, loop = stack["client"], stack["mine"], stack["loop"]
    run = c.post("/v1/tasks", headers=h, json=pool_task_body()).json()
    with stack["engine"].connect() as conn:
        tags = conn.execute(
            sa.select(t.task_runs.c.tags).where(t.task_runs.c.run_id == run["run_id"])
        ).scalar_one()
    assert tags == {"source": "api"}
    assert c.get(f"/v1/runs/{run['run_id']}", headers=h).json()["status"] == "VERIFIED_SUCCESS"

    loop.env.deliver_events()
    loop.env.process_jobs()
    with stack["engine"].connect() as conn:
        eligible = conn.execute(
            sa.select(t.experience_cases.c.eligible).where(
                t.experience_cases.c.tenant_id == loop.tenant,
                t.experience_cases.c.run_id == run["run_id"],
            )
        ).scalar_one()
    assert eligible is False  # production traffic has no dataset split: not learning evidence


def test_another_tenant_sees_nothing_and_is_never_served_this_tenants_capabilities(
    stack: dict[str, Any],
) -> None:
    c, h, other = stack["client"], stack["mine"], stack["other"]
    request_and_run(stack, "LEARNING")
    cycle_id = request_and_run(stack, "EVALUATOR")["cycle_id"]
    run_id = c.post("/v1/tasks", headers=h, json=pool_task_body()).json()["run_id"]

    assert asset_states(stack, h) and asset_states(stack, other) == {}
    assert c.get("/v1/learning/cycles", headers=other).json() == []
    for path in (f"/v1/runs/{run_id}", f"/v1/learning/cycles/{cycle_id}",
                 f"/v1/learning/cycles/{cycle_id}/events"):  # fmt: skip
        assert c.get(path, headers=other).status_code == 404
    theirs = c.post("/v1/tasks", headers=other, json=pool_task_body()).json()
    assert theirs["verified"] and theirs["capability_version"] is None  # nothing of ours leaks


def test_an_unsafe_environment_is_refused_before_anything_runs(stack: dict[str, Any]) -> None:
    c, h = stack["client"], stack["mine"]

    def runs() -> int:
        with stack["engine"].connect() as conn:
            return int(
                conn.execute(
                    sa.select(sa.func.count())
                    .select_from(t.task_runs)
                    .where(t.task_runs.c.tenant_id == stack["loop"].tenant)
                ).scalar_one()
            )

    before = runs()
    for bad in ("../escape.json", "/abs.json", "a/../../b.json", "back\\slash.json"):
        body = pool_task_body()
        body["files"] = {**body["files"], bad: "{}"}
        assert c.post("/v1/tasks", headers=h, json=body).status_code == 422, bad
    assert runs() == before  # nothing was run or recorded


def test_readiness_follows_the_database(stack: dict[str, Any]) -> None:
    assert stack["client"].get("/readyz").status_code == 200
    assert stack["client"].get("/healthz").status_code == 200
