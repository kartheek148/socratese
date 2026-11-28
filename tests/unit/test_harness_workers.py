"""`run_benchmark(workers=N)` runs independent tasks concurrently without changing what is
recorded: same results as the serial path, in the order of the task list."""

import threading
import time

from experience_engine.adapters.llm.fake import HeuristicFakeLLM
from experience_engine.adapters.results import InMemoryResultStore
from experience_engine.bench.dataset import DEFAULT_SEED, generate_split
from experience_engine.bench.harness import run_benchmark
from experience_engine.bench.verifier import SimulationVerifier
from experience_engine.domain.benchmark import DatasetVersion, Split
from experience_engine.execution.controller import FixedPolicy
from experience_engine.ports.llm import LLMRequest, LLMResponse
from support import FakeClock, config

TASKS = generate_split(Split.DISCOVERY, DEFAULT_SEED)
DATASET = DatasetVersion(
    name="d", version="1", split=Split.DISCOVERY, content_hash="h" * 64, n_tasks=len(TASKS)
)


class Staggered:
    """The fake model, but earlier tasks answer later: completions arrive out of task order."""

    def __init__(self, delay_s: float, live: list[int]) -> None:
        self._inner, self._delay, self._live = HeuristicFakeLLM(), delay_s, live
        self._lock = threading.Lock()

    def complete(self, request: LLMRequest) -> LLMResponse:
        with self._lock:
            self._live[0] += 1
            self._live[1] = max(self._live[1], self._live[0])  # peak concurrency
        time.sleep(self._delay)
        try:
            return self._inner.complete(request)
        finally:
            with self._lock:
                self._live[0] -= 1


def run(workers: int, live: list[int]) -> tuple[InMemoryResultStore, list]:  # type: ignore[type-arg]
    store = InMemoryResultStore()
    order = {b.task.task_id: i for i, b in enumerate(TASKS)}
    records = run_benchmark(
        TASKS,
        dataset=DATASET,
        seed=0,
        config=config(),
        llm_factory=lambda bench, _s: Staggered(
            0.002 * (len(TASKS) - order[bench.task.task_id]), live
        ),
        controller=FixedPolicy(),
        verifier=SimulationVerifier(),
        clock=FakeClock(),
        store=store,
        workers=workers,
    )
    return store, records


def summary(records: list) -> list[tuple[str, str, int]]:  # type: ignore[type-arg]
    return [(r.tags["task_id"], r.outcome.status.value, r.outcome.tokens_used) for r in records]


def test_parallel_runs_record_exactly_what_serial_runs_do_in_task_order() -> None:
    serial_live, parallel_live = [0, 0], [0, 0]
    serial_store, serial = run(1, serial_live)
    parallel_store, parallel = run(4, parallel_live)

    assert summary(parallel) == summary(serial)
    assert [r.tags["task_id"] for r in parallel] == [b.task.task_id for b in TASKS]
    saved = [r.tags["task_id"] for r in parallel_store.list_runs("bench")]
    assert saved == [b.task.task_id for b in TASKS]  # persisted in the same order, none lost
    assert len(serial_store.list_runs("bench")) == len(TASKS)
    assert serial_live[1] == 1 and parallel_live[1] > 1  # it really ran concurrently
    assert len({r.run_id for r in parallel}) == len(TASKS)  # every run has its own identity
