"""`paired-v3-rag/1`: the experiment-scale instance of the unchanged `paired-v3` method (pure).

Same method, gate structure, confidence, bootstrap and non-inferiority margin as `paired-v3` (low
risk class: RAG guidance text can grant no tool, filter, scope or permission). Two documented
changes, both decided before any treatment run (docs/research/ca_m2_exp_protocol.md):

1. The evidence-size floors are derived with the same `zero_event_tasks` rule at a 15% excess
   tolerance instead of 5% (19 paired tasks instead of 59). The excess gate therefore bounds harm
   at 15%, not 10%; a pass is *experimental-grade* and never a production promotion.
2. The absolute success floors (75% held-out/transfer, 80% source replay, Wilson 50% bound) are set
   to zero: they encode a capability that must solve its tasks, while this baseline succeeds on
   about half of them. The relative gates (excess regression, paired non-inferiority, variant) are
   unchanged in kind.
`paired-v3` itself is not modified; its verdict on the same evidence is always reported beside this
one.
"""

from experience_engine.domain.evaluation import PairedPolicy, PromotionPolicy, default_policies_v3
from experience_engine.evaluation.power import zero_event_tasks

RAG_POLICY_NAME = "paired-v3-rag-low"
RAG_EXCESS_TOLERANCE = 0.15
GUARD_HARM_TOLERANCE = 0.10


def rag_policy() -> PairedPolicy:
    base = default_policies_v3()["low"]
    return PairedPolicy.model_validate(
        {
            **base.model_dump(),
            "name": RAG_POLICY_NAME,
            "max_excess_regression": RAG_EXCESS_TOLERANCE,
            "min_paired_tasks": zero_event_tasks(RAG_EXCESS_TOLERANCE),
            "max_variant_excess": 0.30,
            "min_heldout_n": 8,
            "min_transfer_n": 8,
            "min_negative_n": 8,
            "min_source_replay_success_rate": 0.0,
            "min_heldout_success_rate": 0.0,
            "min_transfer_success_rate": 0.0,
            "min_success_lower_bound": 0.0,
            "max_false_applicability_rate": GUARD_HARM_TOLERANCE,
        }
    )


def rag_policies() -> dict[str, PromotionPolicy]:
    p = rag_policy()
    return {"low": p, "medium": p, "high": p}  # RAG guidance has a single (low) risk class
