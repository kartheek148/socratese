"""The HTTP layer (M6.6): a thin FastAPI application over injected ports.

It authenticates, scopes, validates and delegates. It never runs a learning cycle (it only queues
one in the journal; the workers run it) and never decides a promotion. Handlers are synchronous
so a long task run occupies a worker thread, not the event loop.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from experience_engine.api.auth import KeyRegistry, Principal, Scope
from experience_engine.api.schemas import (
    MAX_BODY_BYTES,
    AssetResponse,
    CycleRequest,
    CycleResponse,
    EventResponse,
    RollbackRequest,
    RunResponse,
    TaskRequest,
)
from experience_engine.domain.automation import AssetKind, AssetRef, Trigger
from experience_engine.domain.capability import CapabilityState
from experience_engine.domain.ids import new_id
from experience_engine.domain.task import TaskSpec
from experience_engine.governance.registry import RegistryError
from experience_engine.ports.api import InvalidTask, ReadinessProbe, RunQuery, TaskExecutor
from experience_engine.ports.automation import AssetCatalog, AssetGovernor, CycleJournal
from experience_engine.ports.clock import Clock

API_VERSION = "api/1"
ALL_STATES = frozenset(CapabilityState)


@dataclass(frozen=True)
class ApiServices:
    executor: TaskExecutor
    runs: RunQuery
    catalog: AssetCatalog
    governor: AssetGovernor
    cycles: CycleJournal
    clock: Clock
    ready: ReadinessProbe


def create_app(services: ApiServices, keys: KeyRegistry, *, expose_docs: bool = False) -> FastAPI:
    app = FastAPI(
        title="Experience engine API",
        version=API_VERSION,
        docs_url="/docs" if expose_docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if expose_docs else None,
    )
    bearer = HTTPBearer(auto_error=False)

    @app.middleware("http")
    async def limit_body(request: Request, call_next: Callable) -> Response:  # type: ignore[type-arg]
        length = request.headers.get("content-length")
        if length is not None and (not length.isdigit() or int(length) > MAX_BODY_BYTES):
            return JSONResponse({"detail": "request body too large"}, status_code=413)
        return await call_next(request)  # type: ignore[no-any-return]

    def require(scope: Scope) -> Callable[..., Principal]:
        def dependency(
            creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)] = None,
        ) -> Principal:
            principal = keys.authenticate(creds.credentials) if creds else None
            if principal is None:
                raise HTTPException(
                    401, "missing or invalid API key", headers={"WWW-Authenticate": "Bearer"}
                )
            if scope not in principal.scopes:
                raise HTTPException(403, f"the {scope.value!r} scope is required")
            return principal

        return dependency

    Runner = Annotated[Principal, Depends(require(Scope.RUN))]
    Reader = Annotated[Principal, Depends(require(Scope.READ))]
    Learner = Annotated[Principal, Depends(require(Scope.LEARN))]
    Admin = Annotated[Principal, Depends(require(Scope.ADMIN))]

    # ---- probes (unauthenticated, no tenant data) ----------------------------------------------
    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "api": API_VERSION}

    @app.get("/readyz")
    def readyz(response: Response) -> dict[str, str]:
        try:
            ok = services.ready()
        except Exception:  # noqa: BLE001 - a probe reports, it does not raise
            ok = False
        if not ok:
            response.status_code = 503
        return {"status": "ready" if ok else "unavailable"}

    # ---- execution -----------------------------------------------------------------------------
    @app.post("/v1/tasks", response_model=RunResponse)
    def submit_task(body: TaskRequest, who: Runner) -> RunResponse:
        task = TaskSpec(
            task_id=new_id(),
            tenant_id=who.tenant_id,  # always the key's tenant
            objective=body.objective,
            inputs=body.inputs,
            task_family=body.task_family,
            success_criteria=body.success_criteria,
            max_tokens=body.max_tokens,
            max_steps=body.max_steps,
            max_tool_calls=body.max_tool_calls,
            deadline_ms=body.deadline_ms,
            risk_level=body.risk_level,
            allowed_tools=body.allowed_tools,
        )
        try:
            view = services.executor.execute(who.tenant_id, task, body.files)
        except InvalidTask as exc:
            raise HTTPException(422, str(exc)) from exc
        return RunResponse.of(view)

    @app.get("/v1/runs/{run_id}", response_model=RunResponse)
    def get_run(run_id: UUID, who: Reader) -> RunResponse:
        view = services.runs.get(who.tenant_id, str(run_id))
        if view is None:
            raise HTTPException(404, "run not found")
        return RunResponse.of(view)

    # ---- governed assets -----------------------------------------------------------------------
    @app.get("/v1/assets", response_model=list[AssetResponse])
    def list_assets(who: Reader) -> list[AssetResponse]:
        views = services.catalog.assets(who.tenant_id, ALL_STATES)
        ordered = sorted(views, key=lambda v: (v.ref.kind.value, v.ref.asset_id, v.ref.version))
        return [AssetResponse.of(v) for v in ordered]

    @app.post("/v1/assets/{kind}/{asset_id}/{version}/rollback", response_model=AssetResponse)
    def rollback_asset(
        kind: AssetKind,
        asset_id: str,
        version: int,
        body: RollbackRequest,
        who: Admin,
    ) -> AssetResponse:
        ref = AssetRef(kind=kind, asset_id=asset_id, version=version)
        try:
            services.catalog.state_of(who.tenant_id, ref)  # 404 before any state change
            services.governor.rollback(who.tenant_id, ref, who.actor, body.reason)
        except LookupError as exc:
            raise HTTPException(404, "asset not found") from exc
        except RegistryError as exc:
            raise HTTPException(409, str(exc)) from exc
        view = next(
            (v for v in services.catalog.assets(who.tenant_id, ALL_STATES) if v.ref == ref),
            None,
        )
        if view is None:
            raise HTTPException(404, "asset not found")
        return AssetResponse.of(view)

    # ---- learning loop (queue only) --------------------------------------------------------------
    @app.post("/v1/learning/cycles", response_model=CycleResponse, status_code=202)
    def request_cycle(body: CycleRequest, who: Learner) -> CycleResponse:
        options = {"force": True} if body.force else {}
        rec = services.cycles.request(
            who.tenant_id, body.plane, Trigger.API, who.actor, options, services.clock.now()
        )
        return CycleResponse.of(rec)

    @app.get("/v1/learning/cycles", response_model=list[CycleResponse])
    def list_cycles(
        who: Reader, limit: Annotated[int, Query(ge=1, le=100)] = 20
    ) -> list[CycleResponse]:
        return [CycleResponse.of(c) for c in services.cycles.recent(who.tenant_id, limit)]

    @app.get("/v1/learning/cycles/{cycle_id}", response_model=CycleResponse)
    def get_cycle(cycle_id: UUID, who: Reader) -> CycleResponse:
        rec = services.cycles.get(who.tenant_id, str(cycle_id))
        if rec is None:
            raise HTTPException(404, "cycle not found")
        return CycleResponse.of(rec)

    @app.get("/v1/learning/cycles/{cycle_id}/events", response_model=list[EventResponse])
    def cycle_events(cycle_id: UUID, who: Reader) -> list[EventResponse]:
        if services.cycles.get(who.tenant_id, str(cycle_id)) is None:
            raise HTTPException(404, "cycle not found")
        return [EventResponse.of(e) for e in services.cycles.events(who.tenant_id, str(cycle_id))]

    return app
