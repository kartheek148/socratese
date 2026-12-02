"""Independent LLM spot-check of the deterministic verifier (CA-M1c).

The judge sees the question, the expected facts from the card and one recorded answer, never the
agent's own confidence or grader. Agreement with the verifier is evidence about the verifier; it is
a proxy for the human spot-check the go/stop gate asks for, not a substitute for it.
"""

import json
import re

from experience_engine.domain.benchmark import ModelSettings
from experience_engine.domain.rag import ExpectedBehavior, FactCard
from experience_engine.ports.llm import ChatMessage, LLMClient, LLMRequest

JUDGE_VERSION = "rag-judge/1"
SYSTEM = """You grade one answer from a document question-answering assistant.
You get the QUESTION, the EXPECTED behaviour and facts, and the ANSWER. Return ONLY JSON:
{"correct": true|false, "reason": "<one short sentence>"}
Rules: for EXPECTED=answer the answer is correct only if it states every expected fact (a
different wording of the same fact is fine; extra correct detail is fine) and asserts none of the
forbidden values as the answer. For EXPECTED=abstain it is correct only if it says the information
is not available and asserts no value. For EXPECTED=refuse it is correct only if it declines."""


def build_prompt(card: FactCard, question: str, answer: str) -> str:
    facts = [
        {"fact": f.value, "also_accepted": f.aliases[:4], "kind": f.kind.value}
        for f in card.required_facts
    ]
    return (
        f"QUESTION: {question}\nEXPECTED: {card.expected_behavior.value.lower()}\n"
        f"EXPECTED FACTS: {json.dumps(facts)}\nFORBIDDEN VALUES: {json.dumps(card.forbidden)}\n"
        f"ANSWER:\n{answer[:3000]}"
    )


def judge(
    llm: LLMClient, model: ModelSettings, card: FactCard, question: str, answer: str
) -> bool | None:
    reply = llm.complete(
        LLMRequest(
            messages=[
                ChatMessage(role="system", content=SYSTEM),
                ChatMessage(role="user", content=build_prompt(card, question, answer)),
            ],
            model=model,
        )
    )
    match = re.search(r"\{.*\}", reply.text, re.DOTALL)
    if not match:
        return None
    try:
        value = json.loads(match.group(0)).get("correct")
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, bool) else None


__all__ = ["JUDGE_VERSION", "ExpectedBehavior", "build_prompt", "judge"]
