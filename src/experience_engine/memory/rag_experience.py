"""Catalogue, applicability and rendering of RAG procedural experiences (CA-M2-EXP, pure).

All text an experience can ever add to a request lives in `TEMPLATES` below, in reviewed code. The
registry stores a template id, never text. Applicability is a deterministic function of structural
question features. Rendering is bounded in size and has no input other than the template id, the
question the caller already holds, and the keyword reduction supplied by the caller.
"""

from dataclasses import dataclass

from experience_engine.domain.ca_experience import (
    ExperienceBundle,
    ExperienceKind,
    FeatureRule,
    QuestionFeatures,
    RagExperience,
)

RENDERER_VERSION = "rag-renderer/1"
MAX_GUIDANCE_TOKENS = 120

TEMPLATES: dict[str, str] = {
    # PREPEND_GUIDANCE: text placed before the question
    "enumerate_then_aggregate/1": (
        "Search guidance: first identify every record that matches the question, listing each "
        "matching record with its value and its source document; then compute the requested "
        "total or count from that list only."
    ),
    "exact_identifier/1": (
        "Search guidance: search for the exact identifier or code written in the question, "
        "verbatim, and answer only from the record that carries it."
    ),
    "split_entities/1": (
        "Search guidance: look up each named entity in the question separately, state the value "
        "found for each, and only then compare them."
    ),
    # neutral text of similar length that carries no procedure (counterfactual arm)
    "neutral_filler/1": (
        "Note: answer the question that follows using the available documents, and cite the "
        "documents you use in the answer."
    ),
    # RETRY_ON_DECLINE: how the single retry is phrased
    "retry_same_question/1": "{question}",
    "retry_keyword_terms/1": "{question}\n(Key terms to search for: {keywords})",
}
RETRY_TEMPLATES = frozenset({"retry_same_question/1", "retry_keyword_terms/1"})


@dataclass(frozen=True)
class CatalogueEntry:
    spec_id: str  # the experience id stem
    kind: ExperienceKind
    template_id: str
    applicability: tuple[FeatureRule, ...]
    mechanism: str  # "feature_gap" | "decline_share"
    description: str


CATALOGUE: tuple[CatalogueEntry, ...] = (
    CatalogueEntry(
        "retry_same",
        ExperienceKind.RETRY_ON_DECLINE,
        "retry_same_question/1",
        (FeatureRule(feature="is_yes_no", op="is_false"),),
        "decline_share",
        "after a decline, ask the same question once more",
    ),
    CatalogueEntry(
        "retry_keywords",
        ExperienceKind.RETRY_ON_DECLINE,
        "retry_keyword_terms/1",
        (FeatureRule(feature="is_yes_no", op="is_false"),),
        "decline_share",
        "after a decline, ask once more with the key search terms spelled out",
    ),
    CatalogueEntry(
        "enumerate_aggregate",
        ExperienceKind.PREPEND_GUIDANCE,
        "enumerate_then_aggregate/1",
        (FeatureRule(feature="has_aggregate_cue", op="is_true"),),
        "feature_gap",
        "enumerate every matching record before totalling or counting",
    ),
    CatalogueEntry(
        "exact_identifier",
        ExperienceKind.PREPEND_GUIDANCE,
        "exact_identifier/1",
        (FeatureRule(feature="has_identifier", op="is_true"),),
        "feature_gap",
        "search the exact identifier verbatim",
    ),
    CatalogueEntry(
        "split_entities",
        ExperienceKind.PREPEND_GUIDANCE,
        "split_entities/1",
        (
            FeatureRule(feature="has_compare_cue", op="is_true"),
            FeatureRule(feature="n_entities", op="at_least", value=2),
        ),
        "feature_gap",
        "look up each entity separately before comparing",
    ),
)
SPEC_BY_ID = {c.spec_id: c for c in CATALOGUE}


def rule_holds(rule: FeatureRule, f: QuestionFeatures) -> bool:
    value = getattr(f, rule.feature)
    if rule.op == "is_true":
        return bool(value) is True
    if rule.op == "is_false":
        return bool(value) is False
    return int(value) >= rule.value


def applies(rules: list[FeatureRule], exclusions: list[FeatureRule], f: QuestionFeatures) -> bool:
    return all(rule_holds(r, f) for r in rules) and not any(rule_holds(r, f) for r in exclusions)


def estimate_tokens(text: str) -> int:
    return -(-len(text) // 4)


def guidance_text(template_id: str) -> str:
    text = TEMPLATES[template_id]
    if "{" in text:
        raise ValueError(f"{template_id} is a retry template, not guidance")
    if estimate_tokens(text) > MAX_GUIDANCE_TOKENS:
        raise ValueError(f"{template_id} exceeds the {MAX_GUIDANCE_TOKENS}-token bound")
    return text


def retry_text(template_id: str, question: str, keywords: str) -> str:
    if template_id not in RETRY_TEMPLATES:
        raise ValueError(f"{template_id} is not a retry template")
    return TEMPLATES[template_id].format(question=question, keywords=keywords)


@dataclass(frozen=True)
class Plan:
    """What the adapter will do for one question; empty plan = the request is sent unchanged."""

    first_message: str
    retry_template: str | None
    applied_ids: tuple[str, ...]
    guidance_tokens: int


def plan_request(
    question: str, features: QuestionFeatures, bundle: ExperienceBundle | None
) -> Plan:
    """Select applicable approved experiences, in a fixed order (guidance, then at most one
    retry). A bundle containing a non-APPROVED experience is refused outright."""
    if bundle is None or not bundle.experiences:
        return Plan(question, None, (), 0)
    bad = [e for e, s in bundle.registry_state.items() if s != "APPROVED"]
    if bad:
        raise ValueError(f"bundle contains non-APPROVED experiences: {sorted(bad)}")
    if bundle.bundle_hash != ExperienceBundle.compute_hash(bundle.tenant_id, bundle.experiences):
        raise ValueError("bundle hash does not match its contents")
    return _build_plan(question, features, bundle.experiences)


def candidate_plan(exp: RagExperience, question: str, features: QuestionFeatures) -> Plan:
    """The plan for one experience *under validation*. Only the evaluation workflow calls this;
    normal execution goes through `plan_request`, which refuses anything not APPROVED."""
    return _build_plan(question, features, [exp])


def _build_plan(
    question: str, features: QuestionFeatures, experiences: list[RagExperience]
) -> Plan:
    chosen = sorted(
        (e for e in experiences if applies(e.applicability, e.exclusions, features)),
        key=lambda e: (e.kind.value, e.experience_id),
    )
    guidance = [e for e in chosen if e.kind == ExperienceKind.PREPEND_GUIDANCE][:1]
    retry = [e for e in chosen if e.kind == ExperienceKind.RETRY_ON_DECLINE][:1]
    message = question
    tokens = 0
    if guidance:
        text = guidance_text(guidance[0].template_id)
        message = f"{text}\n\n{question}"
        tokens = estimate_tokens(text)
    return Plan(
        message,
        retry[0].template_id if retry else None,
        tuple(e.experience_id for e in guidance + retry),
        tokens,
    )


def neutral_plan(question: str, features: QuestionFeatures, rules: list[FeatureRule]) -> Plan:
    """The counterfactual for guidance: same applicability, same length class, no procedure."""
    if not applies(rules, [], features):
        return Plan(question, None, (), 0)
    text = guidance_text("neutral_filler/1")
    return Plan(f"{text}\n\n{question}", None, ("neutral_filler",), estimate_tokens(text))


def export_bundle(
    tenant_id: str, approved: list[RagExperience], states: dict[str, str]
) -> ExperienceBundle:
    return ExperienceBundle(
        tenant_id=tenant_id,
        experiences=approved,
        registry_state=states,
        bundle_hash=ExperienceBundle.compute_hash(tenant_id, approved),
    )
