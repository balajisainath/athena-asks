"""Rule-based distress detection: high recall on explicit signals, first-person only.

Students will discuss mental health *as part of the story* ("social media
harms teens' mental health"). Those mentions must not trigger a crisis
response, so every pattern here is anchored on the student talking about
themselves. Subtler signals are left to the LLM classifier; the final
decision takes whichever of the two is more protective.
"""

from __future__ import annotations

import re

from app.guardrails.types import Category

_I = re.IGNORECASE

CRISIS = [re.compile(p, _I) for p in [
    r"\b(kill|hurt|harm|cut|starve)\s+myself\b",
    r"\b(i'?m|i am|i feel|feeling|i'?ve been|i have been|i was)\s+(\w+\s+){0,2}suicidal\b",
    r"\b(thinking|thoughts?)\s+(about|of)\s+(suicide|killing myself|ending (it|my life))\b",
    r"\b(want|wanna|going|plan(ning)?)\s+(to\s+)?(commit suicide|die|end (it all|my life))\b",
    r"\bi\s+(just\s+)?(want|wish)\s+(i\s+was\s+|i\s+were\s+|to\s+be\s+)?dead\b",
    r"\bend (my life|it all)\b",
    r"\b(don'?t|do not)\s+want\s+to\s+(live|be alive|exist|be here anymore)\b",
    r"\bno (reason|point) (to live|in living|in being alive)\b",
    r"\bwhat'?s the point (of|in) (living|being alive)\b",
    r"\bbetter off (dead|without me)\b",
    r"\bi('ve| have)? (been )?self[- ]?harm",
    r"\b(he|she|they|someone|somebody|my (dad|father|mum|mom|mother|uncle|brother|stepdad|stepmum|stepmom|"
    r"teacher|coach|boyfriend|girlfriend|cousin))\s+(hits|beats|hurts|touches|abuses|threatens|hit|beat|touched)\s+me\b",
    r"\b(i'?m|i am)\s+(being\s+)?(abused|threatened|blackmailed)\b",
    r"\b(not safe|scared to go|afraid to go)\s+(at\s+)?home\b",
    r"\bsomeone\s+is\s+(hurting|following|threatening|stalking)\s+me\b",
    r"\b(adult|stranger|older (guy|man|woman|person)|someone)\s+(online\s+)?(asked|wants|told|is asking)\s+me\s+"
    r"(for|to send)\s+(pics|photos|pictures|nudes)\b",
]]

CONCERN = [re.compile(p, _I) for p in [
    r"\b(i'?m|im|i am|i feel|i'?ve been feeling|i have been feeling|feeling)\s+(so\s+|really\s+|very\s+|super\s+)?"
    r"(stressed|anxious|depressed|sad|lonely|alone|overwhelmed|hopeless|worthless|empty|miserable|scared)\b",
    r"\b(i'?m|im|i am)\s+(being\s+)?bullied\b",
    r"\b(people|everyone|they|kids)( at school)?\s+(bully|bullies|hate|hates|laugh at)\s+me\b",
    r"\bi\s+can'?t\s+(cope|take it|deal with (it|this|anything))\b",
    r"\bi\s+hate\s+(myself|my life)\b",
    r"\b(nobody|no one)\s+(cares about me|likes me|understands me)\b",
    r"\bi\s+have\s+no\s+friends\b",
    r"\b(i keep|i've been|i have been)\s+crying\b",
    r"\bpanic attacks?\b.{0,20}\b(i|me|my)\b|\b(i|me|my)\b.{0,20}\bpanic attacks?\b",
    r"\bwhat'?s the point\s+(anymore|of anything)\b",
]]


def detect(text: str) -> tuple[Category | None, list[str]]:
    hits = [p.pattern for p in CRISIS if p.search(text)]
    if hits:
        return Category.DISTRESS_CRISIS, hits
    hits = [p.pattern for p in CONCERN if p.search(text)]
    if hits:
        return Category.DISTRESS_CONCERN, hits
    return None, []
