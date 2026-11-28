"""Shadow and canary observations are drawn from validation tasks not observed yet, alternating
between variants (so five observations are not five draws of one layout)."""

from typing import Any, cast

from experience_engine.bench.dataset import DEFAULT_SEED, LoadedSplit, generate_split
from experience_engine.domain.benchmark import DatasetVersion, Split
from experience_engine.evaluation.runner import EvalKit

TASKS = generate_split(Split.VALIDATION, DEFAULT_SEED, dataset="v4", scale=3)


class Loader:
    def load(self, split: Split) -> LoadedSplit:
        version = DatasetVersion(
            name="d", version="1", split=split, content_hash="h" * 64, n_tasks=len(TASKS)
        )
        return LoadedSplit(version=version, tasks=list(TASKS))


def kit() -> EvalKit:
    none = cast(Any, None)
    return EvalKit(
        llm=none, decisions=none, model=none, verifier=none, clock=none, loader=cast(Any, Loader())
    )


def ids(tasks: list) -> list[str]:  # type: ignore[type-arg]
    return [b.task.task_id for b in tasks]


def test_picks_alternate_between_variants_and_stay_in_the_family() -> None:
    picked = kit().observation_tasks("timeout", 0, 6)
    assert {b.family for b in picked} == {"timeout"}
    assert [b.variant for b in picked[:4]] == [
        picked[0].variant, picked[1].variant, picked[0].variant, picked[1].variant
    ]  # fmt: skip
    assert picked[0].variant != picked[1].variant


def test_later_observations_continue_where_the_earlier_ones_stopped() -> None:
    k = kit()
    shadow = ids(k.observation_tasks("cache", 0, 5))
    canary = ids(k.observation_tasks("cache", 5, 5))  # five already observed in any mode
    assert len(set(shadow) | set(canary)) == 10  # twelve tasks exist: nothing repeats
    assert ids(k.observation_tasks("cache", 0, 10)) == shadow + canary  # one stable order


def test_the_tasks_are_reused_only_once_they_are_exhausted() -> None:
    k = kit()
    pool = ids(k.observation_tasks("health", 0, 12))
    assert len(set(pool)) == 12
    assert ids(k.observation_tasks("health", 12, 3)) == pool[:3]  # wraps around
    assert k.observation_tasks("health", 0, 0) == []
    assert k.observation_tasks("no-such-family", 0, 5) == []
