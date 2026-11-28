"""The HTTP layer: authentication and scopes, tenant isolation, bounded inputs, and the rule that
the API only *queues* learning cycles and never decides a promotion."""

import json
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from experience_engine.api.app import ApiServices, create_app
from experience_engine.api.auth import KeyRegistry, Principal, Scope, hash_key
from experience_engine.domain.automation import AssetKind, AssetRef, CycleStatus, Plane
from experience_engine.domain.capability import CapabilityState
from experience_engine.domain.task import TaskSpec
from experience_engine.governance.registry import IllegalTransitionError
from experience_engine.ports.api import InvalidTask, RunView
from experience_engine.ports.automation import AssetView
from loop_support import FakeClock, FakeJournal

S = CapabilityState
TOKENS = {"a-all": "tok-a-all", "a-read": "tok-a-read", "b-all": "tok-b-all"}
ALL = frozenset(Scope)


def registry() -> KeyRegistry:
    return KeyRegistry(
        [
            (hash_key(TOKENS["a-all"]), Principal("a-all", "tenant-a", ALL)),
            (hash_key(TOKENS["a-read"]), Principal("a-read", "tenant-a", frozenset({Scope.READ}))),
            (hash_key(TOKENS["b-all"]), Principal("b-all", "tenant-b", ALL)),
        ]
    )


class FakeExecutor:
    def __init__(self) -> None:
        self.calls: list[tuple[str, TaskSpec, Mapping[str, str]]] = []
        self.error: Exception | None = None
        self.store: dict[tuple[str, str], RunView] = {}

    def execute(self, tenant_id: str, task: TaskSpec, files: Mapping[str, str]) -> RunView:
        self.calls.append((tenant_id, task, files))
        if self.error:
            raise self.error
        view = RunView(
            run_id=str(uuid.uuid4()),
            task_id=task.task_id,
            tenant_id=tenant_id,
            status="VERIFIED_SUCCESS",
            verified=True,
            termination="FINAL",
            policy_version="p/1",
            capability_version=None,
            tokens=10,
            tool_calls=2,
            wall_ms=5,
            started_at=datetime(2026, 1, 1, tzinfo=UTC),
            ended_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
        self.store[(tenant_id, view.run_id)] = view
        return view

    def get(self, tenant_id: str, run_id: str) -> RunView | None:
        return self.store.get((tenant_id, run_id))


class FakeGoverned:
    def __init__(self) -> None:
        self.state: dict[tuple[str, str], CapabilityState] = {}
        self.refs: dict[tuple[str, str], AssetRef] = {}
        self.rollbacks: list[tuple[str, str, str, str]] = []

    def add(
        self, tenant: str, asset_id: str, state: CapabilityState, kind=AssetKind.CAPABILITY
    ) -> None:  # type: ignore[no-untyped-def]
        ref = AssetRef(kind=kind, asset_id=asset_id, version=1)
        self.state[(tenant, ref.key())] = state
        self.refs[(tenant, ref.key())] = ref

    def assets(self, tenant_id: str, states: frozenset[CapabilityState]) -> list[AssetView]:
        return [
            AssetView(self.refs[k], s, "pool", "low")
            for k, s in self.state.items()
            if k[0] == tenant_id and s in states
        ]

    def state_of(self, tenant_id: str, ref: AssetRef) -> CapabilityState:
        try:
            return self.state[(tenant_id, ref.key())]
        except KeyError:
            raise LookupError(ref.key()) from None

    def rollback(self, tenant_id: str, ref: AssetRef, actor: str, reason: str) -> None:
        if self.state[(tenant_id, ref.key())] is not S.ACTIVE:
            raise IllegalTransitionError("only an ACTIVE version can be rolled back here")
        self.rollbacks.append((tenant_id, ref.key(), actor, reason))
        self.state[(tenant_id, ref.key())] = S.ROLLED_BACK


class World:
    def __init__(self) -> None:
        self.executor = FakeExecutor()
        self.governed = FakeGoverned()
        self.journal = FakeJournal()
        self.ready = True
        self.services = ApiServices(
            executor=self.executor,
            runs=self.executor,
            catalog=self.governed,  # type: ignore[arg-type]
            governor=self.governed,  # type: ignore[arg-type]
            cycles=self.journal,
            clock=FakeClock(),
            ready=lambda: self.ready,
        )

    def client(self, **kw: bool) -> TestClient:
        return TestClient(create_app(self.services, registry(), **kw))


def auth(name: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKENS[name]}"}


CRITERIA = [
    {"kind": "value_unchanged", "role": "guard", "path": "a.json", "key": "k", "expected": 1}
]


def task_body(**extra: object) -> dict[str, object]:
    return {
        "objective": "fix it",
        "success_criteria": [
            {"kind": "value_in_range", "role": "goal", "config_path": "a.json",
             "keys": ["k"], "min_value": 1, "max_value": 2, "unit": "n"},
            *CRITERIA,
        ],
        "allowed_tools": ["read_file"],
        "files": {"a.json": '{"k": 1}'},
        **extra,
    }  # fmt: skip


# ---- authentication and scopes --------------------------------------------------------------
@pytest.mark.parametrize(
    "method,path",
    [("get", "/v1/assets"), ("get", "/v1/learning/cycles"), ("post", "/v1/tasks"),
     ("get", f"/v1/runs/{uuid.uuid4()}"), ("post", "/v1/learning/cycles")],
)  # fmt: skip
def test_every_v1_route_requires_a_valid_key(method: str, path: str) -> None:
    c = World().client()
    for headers in ({}, {"Authorization": "Bearer nope"}, {"Authorization": "Basic abc"}):
        r = getattr(c, method)(path, headers=headers)
        assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"


def test_a_key_without_the_scope_is_forbidden_not_unauthenticated() -> None:
    w = World()
    c = w.client()
    h = auth("a-read")
    assert c.get("/v1/assets", headers=h).status_code == 200
    assert c.post("/v1/tasks", headers=h, json=task_body()).status_code == 403
    assert c.post("/v1/learning/cycles", headers=h, json={"plane": "LEARNING"}).status_code == 403
    w.governed.add("tenant-a", "cap", S.ACTIVE)
    r = c.post("/v1/assets/CAPABILITY/cap/1/rollback", headers=h, json={"reason": "x"})
    assert r.status_code == 403 and w.governed.rollbacks == []
    assert w.executor.calls == [] and w.journal.cycles == {}


def test_probes_need_no_key_and_report_readiness() -> None:
    w = World()
    c = w.client()
    assert c.get("/healthz").json()["status"] == "ok"
    assert c.get("/readyz").status_code == 200
    w.ready = False
    assert c.get("/readyz").status_code == 503
    w.services = ApiServices(**{**w.services.__dict__, "ready": lambda: 1 / 0})  # type: ignore[arg-type]
    assert w.client().get("/readyz").status_code == 503  # a failing probe reports, never raises


def test_docs_are_off_unless_asked_for() -> None:
    w = World()
    assert w.client().get("/docs").status_code == 404
    assert w.client().get("/openapi.json").status_code == 404
    c = w.client(expose_docs=True)
    assert "/v1/tasks" in c.get("/openapi.json").json()["paths"]


def test_key_registry_validates_its_configuration() -> None:
    def entry(**kw: object) -> str:
        base = {"key_id": "k", "sha256": hash_key("t"), "tenant_id": "x", "scopes": ["read"]}
        return json.dumps([{**base, **kw}])

    assert KeyRegistry.parse(entry()).authenticate("t") == Principal(
        "k", "x", frozenset({Scope.READ})
    )
    assert KeyRegistry.parse(entry()).authenticate("other") is None
    for bad in (
        entry(sha256="abc"),
        entry(sha256=hash_key("t").upper()),
        entry(scopes=[]),
        entry(scopes=["root"]),
        entry(tenant_id=""),
        json.dumps({"not": "a list"}),
        json.dumps([{"key_id": "k"}]),
    ):
        with pytest.raises(ValueError):
            KeyRegistry.parse(bad)
    twice = json.loads(entry())
    with pytest.raises(ValueError):
        KeyRegistry.parse(json.dumps(twice + twice))


# ---- execution ------------------------------------------------------------------------------
def test_a_task_runs_in_the_keys_tenant_and_the_body_cannot_name_another() -> None:
    w = World()
    c = w.client()
    r = c.post("/v1/tasks", headers=auth("a-all"), json=task_body())
    assert r.status_code == 200 and r.json()["verified"] is True
    tenant, task, files = w.executor.calls[0]
    assert tenant == "tenant-a" and task.tenant_id == "tenant-a"
    assert task.task_id and dict(files) == {"a.json": '{"k": 1}'}

    for smuggled in ({"tenant_id": "tenant-b"}, {"task_id": "mine"}, {"unknown": 1}):
        r = c.post("/v1/tasks", headers=auth("a-all"), json=task_body(**smuggled))
        assert r.status_code == 422
    assert len(w.executor.calls) == 1


def test_task_input_is_bounded_and_validated() -> None:
    w = World()
    c, h = w.client(), auth("a-all")
    cases = {
        "no criteria": task_body(success_criteria=[]),
        "unknown criterion": task_body(success_criteria=[{"kind": "run_code", "src": "x"}]),
        "too many files": task_body(files={f"f{i}.json": "{}" for i in range(65)}),
        "huge file": task_body(files={"a.json": "x" * (64 * 1024 + 1)}),
        "unbounded tokens": task_body(max_tokens=10**9),
        "bad risk": task_body(risk_level="critical"),
        "empty objective": task_body(objective=""),
    }
    for name, body in cases.items():
        assert c.post("/v1/tasks", headers=h, json=body).status_code == 422, name
    big = c.post("/v1/tasks", headers=h, content=b"x" * (1024 * 1024 + 1))
    assert big.status_code == 413
    assert w.executor.calls == []


def test_an_unsafe_environment_is_a_client_error() -> None:
    w = World()
    w.executor.error = InvalidTask("unsafe path '../etc/passwd'")
    r = w.client().post("/v1/tasks", headers=auth("a-all"), json=task_body())
    assert r.status_code == 422 and "unsafe path" in r.json()["detail"]


def test_a_run_is_visible_only_to_its_own_tenant() -> None:
    w = World()
    c = w.client()
    run_id = c.post("/v1/tasks", headers=auth("a-all"), json=task_body()).json()["run_id"]
    assert c.get(f"/v1/runs/{run_id}", headers=auth("a-read")).status_code == 200
    assert c.get(f"/v1/runs/{run_id}", headers=auth("b-all")).status_code == 404  # looks missing
    assert c.get(f"/v1/runs/{uuid.uuid4()}", headers=auth("a-all")).status_code == 404
    assert c.get("/v1/runs/not-a-uuid", headers=auth("a-all")).status_code == 422


# ---- governed assets ------------------------------------------------------------------------
def test_assets_are_listed_per_tenant_in_a_stable_order() -> None:
    w = World()
    w.governed.add("tenant-a", "z-cap", S.ACTIVE)
    w.governed.add("tenant-a", "a-cap", S.REJECTED)
    w.governed.add("tenant-a", "mem", S.SHADOW, AssetKind.MEMORY)
    w.governed.add("tenant-b", "secret", S.ACTIVE)
    body = w.client().get("/v1/assets", headers=auth("a-read")).json()
    assert [(a["kind"], a["asset_id"], a["state"]) for a in body] == [
        ("CAPABILITY", "a-cap", "REJECTED"),
        ("CAPABILITY", "z-cap", "ACTIVE"),
        ("MEMORY", "mem", "SHADOW"),
    ]


def test_rollback_is_admin_only_tenant_scoped_and_attributed() -> None:
    w = World()
    w.governed.add("tenant-a", "cap", S.ACTIVE)
    w.governed.add("tenant-b", "cap", S.ACTIVE)
    c = w.client()
    url = "/v1/assets/CAPABILITY/cap/1/rollback"
    r = c.post(url, headers=auth("a-all"), json={"reason": "regression seen"})
    assert r.status_code == 200 and r.json()["state"] == "ROLLED_BACK"
    assert w.governed.rollbacks == [
        ("tenant-a", "CAPABILITY:cap@1", "api:a-all", "regression seen")
    ]
    assert w.governed.state[("tenant-b", "CAPABILITY:cap@1")] is S.ACTIVE  # untouched

    again = c.post(url, headers=auth("a-all"), json={"reason": "again"})
    assert again.status_code == 409  # not ACTIVE any more: the registry says no
    assert c.post(url.replace("/cap/", "/nope/"), headers=auth("a-all"), json={"reason": "x"}
                  ).status_code == 404  # fmt: skip
    assert c.post("/v1/assets/BOGUS/cap/1/rollback", headers=auth("a-all"),
                  json={"reason": "x"}).status_code == 422  # fmt: skip
    assert c.post(url, headers=auth("a-all"), json={}).status_code == 422  # a reason is required


# ---- the learning loop: queue only ----------------------------------------------------------
def test_requesting_a_cycle_only_queues_it_and_is_idempotent() -> None:
    w = World()
    c, h = w.client(), auth("a-all")
    first = c.post("/v1/learning/cycles", headers=h, json={"plane": "LEARNING", "force": True})
    again = c.post("/v1/learning/cycles", headers=h, json={"plane": "LEARNING"})
    assert first.status_code == again.status_code == 202
    assert first.json()["cycle_id"] == again.json()["cycle_id"]
    cycle = w.journal.cycles[first.json()["cycle_id"]]
    assert cycle.status is CycleStatus.REQUESTED and cycle.started_at is None  # not run inline
    assert (cycle.tenant_id, cycle.plane, cycle.requested_by) == (
        "tenant-a", Plane.LEARNING, "api:a-all"
    )  # fmt: skip
    assert cycle.options == {"force": True} and w.journal.event_log == []
    other = c.post("/v1/learning/cycles", headers=h, json={"plane": "EVALUATOR"})
    assert other.json()["cycle_id"] != first.json()["cycle_id"]  # planes queue independently
    assert c.post("/v1/learning/cycles", headers=h, json={"plane": "BOGUS"}).status_code == 422
    smuggled = {"plane": "LEARNING", "tenant_id": "tenant-b"}
    assert c.post("/v1/learning/cycles", headers=h, json=smuggled).status_code == 422


def test_cycles_and_their_events_are_visible_only_to_their_tenant() -> None:
    w = World()
    c = w.client()
    mine = c.post("/v1/learning/cycles", headers=auth("a-all"), json={"plane": "LEARNING"}).json()
    c.post("/v1/learning/cycles", headers=auth("b-all"), json={"plane": "LEARNING"})
    listed = c.get("/v1/learning/cycles", headers=auth("a-read")).json()
    assert [x["cycle_id"] for x in listed] == [mine["cycle_id"]]  # never tenant-b's
    assert (
        c.get(f"/v1/learning/cycles/{mine['cycle_id']}", headers=auth("a-read")).status_code == 200
    )
    for path in (f"/v1/learning/cycles/{mine['cycle_id']}",
                 f"/v1/learning/cycles/{mine['cycle_id']}/events"):  # fmt: skip
        assert c.get(path, headers=auth("b-all")).status_code == 404
    assert (
        c.get(f"/v1/learning/cycles/{mine['cycle_id']}/events", headers=auth("a-read")).json() == []
    )
    assert c.get("/v1/learning/cycles?limit=0", headers=auth("a-read")).status_code == 422
    assert c.get("/v1/learning/cycles?limit=101", headers=auth("a-read")).status_code == 422
