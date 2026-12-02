"""CA-M1c: Aviator client, resumable runner, `ca-exp/1` privacy, and the pilot gate."""

import hashlib
import json
from pathlib import Path

import httpx
import pytest

from experience_engine.adapters.external.aviator.client import (
    AviatorClient,
    UsageReader,
    document_id,
    workspace_id,
)
from experience_engine.adapters.external.aviator.runner import (
    PilotQuestion,
    make_jobs,
    run_pilot,
    sample,
)
from experience_engine.domain.ca_exp import Arm, CaRunRecord, config_hash, run_id
from experience_engine.domain.rag import (
    CardSource,
    ExpectedBehavior,
    Fact,
    FactCard,
    FactKind,
    Family,
    Split,
)
from experience_engine.evaluation.rag_pilot import evaluate_gate, summarize

QUESTION = "SENTINEL-QUESTION what is the deductible?"
ANSWER = "SENTINEL-ANSWER the deductible is $500."
CHUNK = "SENTINEL-CHUNK raw document text"
CFG = config_hash({"image": "sha256:x"})
WS = "Workspace"


def card(qid: str, *, family: Family = Family.LOOKUP, split: Split | None = Split.DISCOVERY):  # type: ignore[no-untyped-def]
    return FactCard(
        question_id=qid,
        workspace=WS,
        question_sha256=hashlib.sha256(qid.encode()).hexdigest(),
        family=family,
        expected_behavior=ExpectedBehavior.ANSWER,
        required_facts=[Fact(id="f1", kind=FactKind.NUMBER, value="500")],
        evidence_docs=["Policy"],
        source=CardSource.SYNTHETIC,
        split=split,
    )


def question(qid: str, **kw) -> PilotQuestion:  # type: ignore[no-untyped-def]
    return PilotQuestion(qid, QUESTION, card(qid, **kw), ())


class FakeAviator:
    def __init__(self, fail: set[str] | None = None) -> None:
        self.calls: list[dict[str, object]] = []
        self.fail = fail or set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.calls.append(body)
        if body["caller"] in self.fail:
            return httpx.Response(500, text="boom")
        return httpx.Response(
            200,
            json={
                "result": ANSWER,
                "references": [
                    {
                        "document_id": document_id(WS, "Policy"),
                        "chunks": [{"content": CHUNK}],
                    }
                ],
                "queryMetadata": {"usedQuery": "deductible dental plan"},
            },
        )


def usage_reader(callers: list[str]) -> UsageReader:
    def run(argv: list[str]) -> str:
        return "\n".join(f"{c}|100|10|3" for c in callers)

    return UsageReader(run=run)


def setup(tmp_path: Path, fake: FakeAviator, qs: list[PilotQuestion]):  # type: ignore[no-untyped-def]
    client = AviatorClient("http://aviator", transport=httpx.MockTransport(fake))
    jobs = make_jobs(qs, [Arm.A, Arm.A_PRIME], CFG, "t1")
    reader = usage_reader([j.caller for j in jobs])
    return client, reader, jobs


def run(tmp_path: Path, client, reader, jobs):  # type: ignore[no-untyped-def]
    return run_pilot(
        client,
        reader,
        jobs,
        stems_by_doc_id={document_id(WS, "Policy"): "Policy"},
        cfg_hash=CFG,
        records_path=tmp_path / "rec.jsonl",
        raw_path=tmp_path / "raw.jsonl",
        workers=2,
        batch=3,
    )


def test_records_carry_no_question_answer_or_document_text(tmp_path: Path) -> None:
    fake = FakeAviator()
    client, reader, jobs = setup(tmp_path, fake, [question("q1"), question("q2")])
    recs = run(tmp_path, client, reader, jobs)
    public = (tmp_path / "rec.jsonl").read_text()
    assert "SENTINEL" not in public
    assert all(r.status == "VERIFIED_SUCCESS" and r.cited_documents == ["Policy"] for r in recs)
    assert all(r.tokens_in == 100 and r.used_query_words == 3 for r in recs)
    assert "SENTINEL-ANSWER" in (tmp_path / "raw.jsonl").read_text()  # private log only


def test_each_run_is_a_fresh_thread_tagged_with_a_unique_caller(tmp_path: Path) -> None:
    fake = FakeAviator()
    client, reader, jobs = setup(tmp_path, fake, [question("q1"), question("q2")])
    run(tmp_path, client, reader, jobs)
    threads = {json.loads(c["context"])["thread_id"] for c in fake.calls}  # type: ignore[arg-type]
    assert len(threads) == len(fake.calls) == 4
    assert len({c["caller"] for c in fake.calls}) == 4
    assert all(c["where"] == [{"workspaceID": workspace_id(WS)}] for c in fake.calls)


def test_an_interrupted_pilot_resumes_without_repeating_runs(tmp_path: Path) -> None:
    fake = FakeAviator()
    client, reader, jobs = setup(tmp_path, fake, [question("q1"), question("q2")])
    run(tmp_path, client, reader, jobs[:2])
    assert len(fake.calls) == 2
    recs = run(tmp_path, client, reader, jobs)
    assert len(fake.calls) == 4 and len(recs) == 4
    assert len((tmp_path / "rec.jsonl").read_text().splitlines()) == 4


def test_a_server_error_is_unknown_not_a_failure_and_missing_usage_is_not_zero(
    tmp_path: Path,
) -> None:
    fake = FakeAviator()
    client, _, jobs = setup(tmp_path, fake, [question("q1")])
    fake.fail = {jobs[0].caller}
    reader = usage_reader([jobs[1].caller])
    recs = run(tmp_path, client, reader, jobs)
    bad = next(r for r in recs if r.caller == jobs[0].caller)
    assert bad.status == "UNKNOWN" and bad.http_status == 500
    assert bad.tokens_in is None and bad.usage_source.value == "missing"


def test_scoped_questions_filter_by_document(tmp_path: Path) -> None:
    fake = FakeAviator()
    q = PilotQuestion("q1", QUESTION, card("q1"), ("Policy",))
    client, reader, jobs = setup(tmp_path, fake, [q])
    run(tmp_path, client, reader, jobs)
    assert fake.calls[0]["where"] == [{"documentID": document_id(WS, "Policy")}]


def test_run_ids_are_stable_and_distinguish_arm_and_config() -> None:
    assert run_id("q", Arm.A, 0, CFG) == run_id("q", Arm.A, 0, CFG)
    assert run_id("q", Arm.A, 0, CFG) != run_id("q", Arm.A_PRIME, 0, CFG)
    assert run_id("q", Arm.A, 0, CFG) != run_id("q", Arm.A, 0, config_hash({"image": "other"}))


def test_sampling_is_deterministic_and_stratified() -> None:
    qs = [question(f"q{i}") for i in range(30)] + [
        question(f"m{i}", family=Family.MULTI_HOP) for i in range(30)
    ]
    a = sample(qs, per_family_synthetic=5, seed=1)
    assert a == sample(qs, per_family_synthetic=5, seed=1)
    assert sum(q.card.family == Family.LOOKUP for q in a) == 5 == len(a) - 5


def records(pairs: dict[str, tuple[bool, bool]], family: str = "F1_LOOKUP") -> list[CaRunRecord]:
    out = []
    for qid, (a, b) in pairs.items():
        for arm, ok in ((Arm.A, a), (Arm.A_PRIME, b)):
            out.append(
                CaRunRecord(
                    run_id=run_id(qid, arm, 0, CFG),
                    question_id=qid,
                    split="DISCOVERY",
                    family=family,
                    source="synthetic",
                    arm=arm,
                    repetition=0,
                    config_hash=CFG,
                    card_hash=CFG,
                    verifier_version="v",
                    status="VERIFIED_SUCCESS" if ok else "FAILURE",
                    termination="ANSWERED",
                    http_status=200,
                    latency_ms=1000,
                    tokens_in=1000,
                    tokens_out=100,
                    llm_requests=6,
                    usage_source="usage_table",  # type: ignore[arg-type]
                    thread_id="t",
                    caller="c",
                )
            )
    return out


def mixed(n: int) -> dict[str, tuple[bool, bool]]:
    pattern = [(True, True), (False, False), (True, False), (False, True)]
    return {f"q{i}": pattern[i % 4] for i in range(n)}


def test_gate_passes_headroom_and_power_only_with_enough_signal() -> None:
    recs = records(mixed(40)) + records(
        {f"m{k}": v for k, v in mixed(40).items()}, family="F2_MULTI_HOP"
    )
    s = summarize(recs)
    g = {x.criterion: x for x in evaluate_gate(
        s, planned_runs=4500, token_cap=10_000_000, spot_check_agreement=0.97,
        sentinel_test_passed=True,
    )}  # fmt: skip
    assert g["G1 headroom"].passed is True
    assert g["G4 budget"].passed is True  # 4500 x 1,100 = 4.95 M <= 10 M
    assert g["G3 verifier trust"].passed is True


def test_gate_fails_closed_when_inputs_are_missing_or_a_family_sits_at_the_ceiling() -> None:
    s = summarize(records({f"q{i}": (True, True) for i in range(30)}))
    g = {x.criterion: x for x in evaluate_gate(
        s, planned_runs=4500, token_cap=None, spot_check_agreement=None,
        sentinel_test_passed=False,
    )}  # fmt: skip
    assert g["G1 headroom"].passed is False
    assert g["G3 verifier trust"].passed is None and g["G4 budget"].passed is None
    assert g["G5 isolation"].passed is False


def test_usage_prefix_is_validated_before_it_reaches_sql() -> None:
    with pytest.raises(ValueError):
        usage_reader([]).usage_by_caller("x'; drop table usage_transactions; --")


def test_synthetic_questions_take_their_split_from_the_generator_row(tmp_path: Path) -> None:
    from experience_engine.adapters.external.aviator.runner import load_questions

    base = card("s1", split=None).model_dump(mode="json")
    row = {"usable": True, "question": QUESTION, "split": "VALIDATION", "card": base}
    (tmp_path / "synthetic.jsonl").write_text(json.dumps(row) + "\n")
    (q,) = load_questions(tmp_path, [])
    assert q.card.split == Split.VALIDATION


def test_scoped_document_names_resolve_to_ingested_stems_and_unresolved_scopes_are_dropped() -> (
    None
):
    from experience_engine.adapters.external.aviator.runner import resolve_scope
    from experience_engine.bench.rag_corpus import Corpus

    corpus = Corpus(texts={WS: {"Meeting Spaces": "text", "Other": "text"}})
    good = PilotQuestion("a", QUESTION, card("a"), ("Meeting Spaces.pdf",))
    bad = PilotQuestion("b", QUESTION, card("b"), ("Missing.pdf",))
    whole = question("c")
    out = resolve_scope([good, bad, whole], corpus)
    assert [q.question_id for q in out] == ["a", "c"]
    assert out[0].documents_in_scope == ("Meeting Spaces",)
