"""JSON-file `RegistryStore` for the isolated experimental experience registry (CA-M2-EXP).

One file per tenant under a private directory, outside the repository. It implements the same port
as the SQL stores so `GovernedRegistry` runs unchanged: transitions are checked against the
expected state and appended to an audit list; evaluations are stored with their report hash.
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from experience_engine.domain.ca_experience import RagExperience
from experience_engine.domain.capability import CapabilityState
from experience_engine.domain.evaluation import EvaluationReport
from experience_engine.domain.trace import ArtifactRef
from experience_engine.ports.registry import (
    EvaluationSummary,
    ObservationStats,
    Pointer,
    StaleStateError,
    TransitionSpec,
    VersionRecord,
)


class FileRagRegistryStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._data: dict[str, Any] = (
            json.loads(path.read_text())
            if path.exists()
            else {
                "versions": {},
                "pointers": {},
                "audit": [],
                "evaluations": [],
                "observations": [],
            }
        )

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps(self._data, indent=1, sort_keys=True))

    @staticmethod
    def _key(tenant_id: str, asset_id: str, version: int) -> str:
        return f"{tenant_id}|{asset_id}|{version}"

    def add_version(self, definition: RagExperience, state: CapabilityState) -> None:
        key = self._key(definition.tenant_id, definition.experience_id, definition.version)
        if key in self._data["versions"]:
            raise ValueError(f"{key} already registered")
        self._data["versions"][key] = {
            "state": state.value,
            "definition": definition.model_dump(mode="json"),
        }
        self._save()

    def get_version(
        self, tenant_id: str, capability_id: str, version: int
    ) -> VersionRecord[RagExperience] | None:
        row = self._data["versions"].get(self._key(tenant_id, capability_id, version))
        if row is None:
            return None
        return VersionRecord(
            tenant_id,
            capability_id,
            version,
            CapabilityState(row["state"]),
            RagExperience.model_validate(row["definition"]),
        )

    def versions(self, tenant_id: str) -> list[VersionRecord[RagExperience]]:
        out = []
        for key in sorted(self._data["versions"]):
            tenant, asset, version = key.split("|")
            if tenant == tenant_id:
                rec = self.get_version(tenant, asset, int(version))
                if rec is not None:
                    out.append(rec)
        return out

    def get_pointer(self, tenant_id: str, capability_id: str) -> Pointer:
        p = self._data["pointers"].get(f"{tenant_id}|{capability_id}", {})
        return Pointer(p.get("active_version"), p.get("previous_version"))

    def apply_transitions(
        self,
        *,
        tenant_id: str,
        capability_id: str,
        transitions: list[TransitionSpec],
        pointer: Pointer | None,
        actor: str,
        reason: str,
        evaluation_id: str | None,
        policy_hash: str | None,
        now: datetime,
    ) -> None:
        staged = {
            t.version: self._data["versions"].get(self._key(tenant_id, capability_id, t.version))
            for t in transitions
        }
        for t in transitions:
            row = staged[t.version]
            if row is None or row["state"] != t.expected_from.value:
                raise StaleStateError(f"{capability_id} v{t.version} is not {t.expected_from}")
        for t in transitions:
            staged[t.version]["state"] = t.to_state.value
            self._data["audit"].append(
                {
                    "asset": capability_id,
                    "version": t.version,
                    "from": t.expected_from.value,
                    "to": t.to_state.value,
                    "actor": actor,
                    "reason": reason,
                    "evaluation_id": evaluation_id,
                    "policy_hash": policy_hash,
                    "at": now.isoformat(),
                }
            )
        if pointer is not None:
            self._data["pointers"][f"{tenant_id}|{capability_id}"] = {
                "active_version": pointer.active_version,
                "previous_version": pointer.previous_version,
            }
        self._save()

    def record_evaluation(self, report: EvaluationReport, report_sha256: str, now: datetime) -> str:
        eid = f"eval-{len(self._data['evaluations']) + 1}"
        self._data["evaluations"].append(
            {
                "id": eid,
                "asset": report.capability_id,
                "version": report.version,
                "tenant": report.tenant_id,
                "verdict": report.verdict.value,
                "policy_hash": report.policy_hash,
                "risk_class": report.risk_class,
                "sha256": report_sha256,
                "at": now.isoformat(),
            }
        )
        self._save()
        return eid

    def register_artifact(self, tenant_id: str, ref: ArtifactRef, uri: str) -> None:
        return None

    def latest_evaluation(
        self, tenant_id: str, capability_id: str, version: int
    ) -> EvaluationSummary | None:
        rows = [
            e
            for e in self._data["evaluations"]
            if e["asset"] == capability_id and e["version"] == version and e["tenant"] == tenant_id
        ]
        if not rows:
            return None
        from experience_engine.domain.evaluation import Verdict

        e = rows[-1]
        return EvaluationSummary(e["id"], Verdict(e["verdict"]), e["policy_hash"], e["risk_class"])

    def record_observation(self, **kw: Any) -> None:
        raise NotImplementedError("shadow/canary rollout is out of scope for CA-M2-EXP")

    def observation_stats(
        self, tenant_id: str, capability_id: str, version: int, mode: str
    ) -> ObservationStats:
        return ObservationStats(0, 0, 0, 0)

    def audit(self) -> list[dict[str, Any]]:
        return list(self._data["audit"])
