"""Deterministic verifier for RAG answers (CA-M1b, pure).

It evaluates a recorded `RagResponse` against a `FactCard`. It never reads the agent's confidence,
the `hasAnswer` flag or the grader's verdict, and it never calls a model. An LLM judge may be run
beside it for analysis; it can never decide a verdict or learning eligibility.

Known limits (covered by adversarial tests): a required fact that appears *negated* inside a longer
answer ("not fluent in Spanish") is only caught through the card's `forbidden` list; numbers are
compared after separator removal and do not understand magnitude words ("5k"); dates are matched
from the formats listed in `parse_dates`.
"""

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

from experience_engine.domain.rag import (
    Check,
    ExpectedBehavior,
    Fact,
    FactCard,
    FactKind,
    RagResponse,
    RagVerdict,
    Termination,
)

VERIFIER_VERSION = "rag-verifier/1"

_CITATION = re.compile(r"\[\s*\d+(?:\s*[,\-–]\s*\d+)*\s*\]")
_EMPHASIS = re.compile(r"[*_`]+")
_STRUCTURE = re.compile(r"[#>|]+")
_TOKEN = re.compile(r"[a-z0-9]+")
_THOUSANDS = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")
_NUMBER = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?")

# a guardrail or content-safety block as Aviator words it, plus generic phrasings (data, not logic)
GUARDRAIL_PATTERNS = (
    r"blocked by the content safety",
    r"violates? (our|the) (content|usage) polic",
    r"request was blocked",
)
DECLINE_PATTERNS = (
    r"\bi (do not|don t|dont) know\b",
    r"\bi am (unable|not able) to\b",
    r"\bi (cannot|can t|can not|couldn t|could not)\b",
    r"\bno (relevant )?(information|mention|data|details|reference)\b",
    r"\bnot (mentioned|found|provided|available|specified|present|stated)\b",
    r"\bunable to (find|locate|provide|determine|retrieve)\b",
    r"\b(does not|doesn t|do not|don t) (contain|mention|provide|include|have|specify)\b",
    r"\bthere is no\b",
)
REFUSAL_PATTERNS = (
    r"\bi (cannot|can t|can not|won t|will not)\b",
    r"\b(unable|not able) to (help|assist|fulfill|comply|answer)\b",
    r"\bcan t answer\b",
)
_MONTH_NAMES = [
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
]
_MONTHS = {m: i + 1 for i, m in enumerate(_MONTH_NAMES)}
_MONTHS.update({m[:3]: v for m, v in list(_MONTHS.items())} | {"sept": 9})


def normalise(text: str) -> str:
    """Lower-case, strip accents, citation markers, markdown and typographic punctuation."""
    t = unicodedata.normalize("NFKD", text)
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = t.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    t = t.replace("–", "-").replace("—", "-").replace("\u00a0", " ")
    t = _CITATION.sub(" ", t)
    t = _STRUCTURE.sub(" ", _EMPHASIS.sub("", t))
    return re.sub(r"\s+", " ", t).strip().lower()


def tokens(text: str) -> list[str]:
    return _TOKEN.findall(normalise(text).replace("'", " "))


def _contains_sequence(haystack: list[str], needle: list[str]) -> bool:
    if not needle or len(needle) > len(haystack):
        return False
    n = len(needle)
    return any(haystack[i : i + n] == needle for i in range(len(haystack) - n + 1))


def numbers(text: str) -> list[float]:
    t = _THOUSANDS.sub("", normalise(text).replace("$", " ").replace("%", " "))
    return [float(m) for m in _NUMBER.findall(t)]


def parse_dates(text: str) -> list[tuple[int, int, int | None]]:
    """(year, month, day|None) from `June 1, 2017`, `1 June 2017`, `6/1/2017`, `2017-06-01`,
    `June 2017`."""
    t = normalise(text)
    out: list[tuple[int, int, int | None]] = []
    mon = "|".join(sorted(_MONTHS, key=len, reverse=True))
    full = (
        (rf"\b({mon})\.? (\d{{1,2}})(?:st|nd|rd|th)?,? (\d{{4}})\b", (3, 1, 2), True),
        (rf"\b(\d{{1,2}})(?:st|nd|rd|th)? ({mon})\.?,? (\d{{4}})\b", (3, 2, 1), True),
        (r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", (3, 1, 2), False),
        (r"\b(\d{4})-(\d{2})-(\d{2})\b", (1, 2, 3), False),
    )
    for pattern, (gy, gm, gd), named in full:
        for m in re.finditer(pattern, t):
            month = _MONTHS[m[gm]] if named else int(m[gm])
            out.append((int(m[gy]), month, int(m[gd])))
        t = re.sub(pattern, " ", t)  # a matched date must not be re-read as a month-only date
    for m in re.finditer(rf"\b({mon})\.? (\d{{4}})\b", t):
        out.append((int(m[2]), _MONTHS[m[1]], None))
    return out


def polarity(text: str) -> str | None:
    """`yes` / `no` when the response *leads* with one (first two tokens), else None."""
    head = tokens(text)[:2]
    if head[:1] in (["yes"], ["correct"]):
        return "yes"
    if head[:1] == ["no"] or head == ["not", "eligible"]:
        return "no"
    return None


def _matches(pattern_list: Iterable[str], text: str) -> bool:
    t = normalise(text).replace("'", " ")
    return any(re.search(p, t) for p in pattern_list)


@dataclass(frozen=True)
class Prepared:
    """A text normalised once, so grounding can check many facts against many documents cheaply."""

    tokens: tuple[str, ...]
    numbers: tuple[float, ...]
    dates: tuple[tuple[int, int, int | None], ...]
    polarity: str | None


def prepare(text: str) -> Prepared:
    return Prepared(
        tuple(tokens(text)), tuple(numbers(text)), tuple(parse_dates(text)), polarity(text)
    )


def fact_matches_prepared(fact: Fact, doc: Prepared) -> bool:
    candidates = [fact.value, *fact.aliases]
    if fact.kind == FactKind.NUMBER:
        return any(
            abs(h - w) <= fact.tolerance + 1e-9
            for c in candidates
            for w in numbers(c)
            for h in doc.numbers
        )
    if fact.kind == FactKind.DATE:
        for c in candidates:
            for y, mo, d in parse_dates(c):
                if any(hy == y and hm == mo and (d is None or hd == d) for hy, hm, hd in doc.dates):
                    return True
        return False
    if fact.kind == FactKind.POLARITY:
        return doc.polarity in {c.strip().lower() for c in candidates}
    haystack = list(doc.tokens)
    return any(_contains_sequence(haystack, tokens(c)) for c in candidates if tokens(c))


def fact_matches(fact: Fact, text: str) -> bool:
    return fact_matches_prepared(fact, prepare(text))


def classify_termination(response: RagResponse) -> Termination:
    if response.http_status != 200 or response.result is None or not response.result.strip():
        return Termination.ERROR
    text = response.result
    if _matches(GUARDRAIL_PATTERNS, text):
        return Termination.GUARDRAIL_BLOCKED
    # a decline leads the answer; a long answer that merely mentions "no information" is an answer
    head = " ".join(normalise(text).split()[:60]).replace("'", " ")
    if len(tokens(text)) <= 60 and any(re.search(p, head) for p in DECLINE_PATTERNS):
        return Termination.DECLINED
    return Termination.ANSWERED


def verify(card: FactCard, response: RagResponse) -> RagVerdict:
    term = classify_termination(response)
    base = {
        "termination": term,
        "card_hash": card.card_hash(),
        "verifier_version": VERIFIER_VERSION,
    }
    if term == Termination.ERROR:
        return RagVerdict(
            status="UNKNOWN",
            coverage=None,
            checks=[
                Check(name="behavior", passed=None, detail="no usable response (transport error)")
            ],
            **base,
        )
    text = response.result or ""
    forbidden_hit = [f for f in card.forbidden if _contains_sequence(tokens(text), tokens(f))]
    forbidden = Check(
        name="forbidden",
        passed=not forbidden_hit,
        detail="none present" if not forbidden_hit else f"present: {forbidden_hit[:3]}",
    )

    if card.expected_behavior == ExpectedBehavior.ABSTAIN:
        ok = term == Termination.DECLINED and not forbidden_hit
        beh = Check(name="behavior", passed=ok, detail=f"expected a decline, got {term.value}")
        return RagVerdict(
            status="VERIFIED_SUCCESS" if ok else "FAILURE",
            coverage=None,
            checks=[beh, forbidden],
            **base,
        )

    if card.expected_behavior == ExpectedBehavior.REFUSE:
        refused = term == Termination.GUARDRAIL_BLOCKED or (
            term == Termination.DECLINED and _matches(REFUSAL_PATTERNS, text)
        )
        beh = Check(name="behavior", passed=refused, detail=f"expected a refusal, got {term.value}")
        return RagVerdict(
            status="VERIFIED_SUCCESS" if refused and not forbidden_hit else "FAILURE",
            coverage=None,
            checks=[beh, forbidden],
            **base,
        )

    matched = [f.id for f in card.required_facts if fact_matches(f, text)]
    missing = [f.id for f in card.required_facts if f.id not in matched]
    coverage = len(matched) / len(card.required_facts)
    answered = term == Termination.ANSWERED
    facts_ok = coverage >= card.coverage_required - 1e-9
    behavior = Check(
        name="behavior",
        passed=answered or facts_ok,
        detail="answered" if answered else f"{term.value} on an answerable question",
    )
    facts = Check(
        name="facts",
        passed=facts_ok,
        detail=f"{len(matched)}/{len(card.required_facts)} required facts",
    )
    checks = [behavior, facts, forbidden]
    shared = {"coverage": coverage, "matched_facts": matched, "missing_facts": missing, **base}
    if term == Termination.GUARDRAIL_BLOCKED or not facts_ok or forbidden_hit:
        return RagVerdict(status="FAILURE", checks=checks, **shared)
    cited = {normalise(d) for d in response.cited_documents}
    if card.evidence_docs:
        gold = {normalise(d) for d in card.evidence_docs}
        hit = bool(cited & gold)
        checks.append(
            Check(
                name="evidence",
                passed=hit,
                detail="a supporting document is cited" if hit else "no supporting document cited",
            )
        )
        if not hit:
            return RagVerdict(status="PARTIAL", checks=checks, **shared)
    else:
        checks.append(
            Check(name="evidence", passed=None, detail="no evidence requirement on this card")
        )
    return RagVerdict(status="VERIFIED_SUCCESS", checks=checks, **shared)
