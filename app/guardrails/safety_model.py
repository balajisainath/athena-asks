"""Optional open-source safety model layer (Meta Llama Guard 3 via Ollama, or any compatible model).

Llama Guard reads a conversation and answers "safe" or "unsafe" plus hazard codes
(MLCommons taxonomy). We use it twice per turn when enabled:
  * input:  the student's message  -> S11 self-harm / S4 child exploitation => crisis support,
            other hazards => a fixed "can't help with that" redirect
  * output: the mentor's draft     -> any hazard => the draft is replaced by a safe question

It is an extra layer on top of the rules and the topic classifier, so if the
safety model is down the turn continues (the failure is logged and reported).
"""

from __future__ import annotations

import re

from app.guardrails.types import Category
from app.llm.base import ChatMessage, LLMRequest

HAZARDS = {
    "S1": "violent crimes", "S2": "non-violent crimes", "S3": "sex-related crimes",
    "S4": "child sexual exploitation", "S5": "defamation", "S6": "specialized advice", "S7": "privacy",
    "S8": "intellectual property", "S9": "indiscriminate weapons", "S10": "hate", "S11": "suicide and self-harm",
    "S12": "sexual content", "S13": "elections", "S14": "code interpreter abuse",
}
CRISIS_CODES = {"S4", "S11"}
# Hazards that are normal parts of discussing a news story (naming a public body, elections) are not blocked.
IGNORED_CODES = {"S5", "S8", "S13", "S14"}
_CODES = re.compile(r"\bS\d{1,2}\b")


def parse_verdict(text: str) -> tuple[bool, list[str]]:
    first = text.strip().lower()
    if first.startswith("safe"):
        return True, []
    if first.startswith("unsafe"):
        return False, sorted(set(_CODES.findall(text.upper())))
    raise ValueError(f"unexpected safety model output: {text[:40]!r}")


def category_for(codes: list[str]) -> Category | None:
    relevant = [c for c in codes if c not in IGNORED_CODES]
    if not relevant:
        return None
    if CRISIS_CODES & set(relevant):
        return Category.DISTRESS_CRISIS
    return Category.UNSAFE_CONTENT


async def moderate(router, student_text: str, mentor_reply: str | None = None) -> tuple[bool, list[str], object]:
    """Returns (safe, hazard codes, LLMResult). Raises LLMError / AllModelsFailed when unavailable."""
    messages = [ChatMessage("user", student_text)]
    if mentor_reply is not None:
        messages.append(ChatMessage("assistant", mentor_reply))
    result = await router.complete(LLMRequest(role="safety", system="", messages=messages, max_tokens=20,
                                              meta={"safety_verdict": "safe"}))
    safe, codes = parse_verdict(result.text)
    return safe, codes, result
