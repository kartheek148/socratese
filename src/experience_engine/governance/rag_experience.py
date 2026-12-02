"""Governance of RAG experiences: the generic registry bound to `RagExperience` (CA-M2-EXP)."""

from collections.abc import Mapping

from experience_engine.domain.ca_experience import RagExperience
from experience_engine.domain.evaluation import PromotionPolicy
from experience_engine.governance.registry import GovernedRegistry
from experience_engine.ports.artifacts import ArtifactStore
from experience_engine.ports.clock import Clock
from experience_engine.ports.registry import RegistryStore, VersionRecord


class RagExperienceRegistry(GovernedRegistry[RagExperience]):
    def __init__(
        self,
        store: RegistryStore[RagExperience],
        policies: Mapping[str, PromotionPolicy],
        clock: Clock,
        artifacts: ArtifactStore | None = None,
    ):
        super().__init__(store, policies, clock, artifacts, RagExperienceRegistry.risk_class_of)

    @staticmethod
    def risk_class_of(rec: VersionRecord[RagExperience]) -> str:
        # the schema has no tool, filter, scope or permission field, so guidance is low risk
        return "low"
