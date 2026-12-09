"""Deterministic, presence-based reasoning signals.

Used by the offline rules model and as the fallback when no judge model is
available. Every signal is "did this kind of move appear at least once",
never "how many times", so padding or repetition cannot raise a score.
"""

from __future__ import annotations

import re

from app.knowledge.pack import ContextPack
from app.scoring.rubric import DIMENSIONS

_I = re.IGNORECASE
_SENT = re.compile(r"(?<=[.!?])\s+|\n+")

GENERIC_REF = re.compile(r"\b(source|article|report|it says|they say|the news|the government|meta|australia|ofcom)\b", _I)
SOURCE_ID = re.compile(r"\bS([1-9])\b", _I)

SRC_L1 = re.compile(r"\b(who (wrote|published|made|said)|written by|according to|the government (said|says|claims?)|"
                    r"meta (said|says|claims?|reported)|comes? from|press release|company)\b", _I)
SRC_L2 = re.compile(r"\b(bias(ed)?|one[- ]sided|promot\w*|propaganda|spin|persua\w*|emotive|slogans?|marketing|"
                    r"self[- ]reported|their own (numbers|figures|data|platforms?)|conflict of interest|benefit\w*|"
                    r"agenda|wants? (us|people|readers|parents) to|sells?|selling|make (themselves|it|them) look|"
                    r"look good|interest in|of course (it|they|the government|meta)|"
                    r"only (quotes?|mentions?|shows?|gives?|talks? about|includes?)|leaves? out|doesn'?t mention)\b", _I)
SRC_L3 = re.compile(r"\b(compared? (to|with)|whereas|unlike|more (reliable|trustworthy|believable)|"
                    r"less (reliable|trustworthy|believable)|independent|regulator|weight|trust .{0,20} more|"
                    r"rather than)\b", _I)

PER_L1 = re.compile(r"\b(some people|others? (might|may|would|could)|not everyone|people disagree|other side|"
                    r"different (view|opinion)s?)\b", _I)
PER_L2 = re.compile(r"\b(parents?|teens?|teenagers|young people|kids|children|students|privacy (groups?|campaigners?|"
                    r"advocates?)|tech (companies|giants|firms)|platforms|government|ofcom|charit(y|ies)|nspcc|"
                    r"vpn companies|adults)\b.{0,60}\b(might|may|would|could|worr(y|ied|ies)|wants?|thinks?|feels?|"
                    r"argues?|says?|lose|benefit|concern\w*|care)\b", _I)
PER_L3 = re.compile(r"\b(on the other hand|however|although|even though|that said|then again|"
                    r"(strongest|best) (argument|point|reason)|fair point|they have a point|i can see why|"
                    r"to be fair)\b", _I)

REA_L1 = re.compile(r"\b(because|since|so|that'?s why|as a result)\b", _I)
REA_L2 = re.compile(r"\b(therefore|this means|which means|this shows|that shows|suggests|so (it|this|that)|"
                    r"is a fact|is an opinion|evidence|proves?)\b", _I)
REA_L3 = re.compile(r"\b(not sure|unclear|we don'?t know|doesn'?t (prove|show|tell us)|depends|might not|may not|"
                    r"could be|limited|missing|need (more|to know)|too early|only (three|3) months|sample|"
                    r"not (all|every)|uncertain|can'?t (tell|be sure))\b", _I)

NUM = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)")


def sentences(texts: list[str]) -> list[str]:
    out = []
    for t in texts:
        out += [s.strip() for s in _SENT.split(t) if s and s.strip()]
    return out


def _first(pattern: re.Pattern[str], sents: list[str]) -> str | None:
    return next((s for s in sents if pattern.search(s)), None)


def _pack_numbers(pack: ContextPack) -> dict[str, set[str]]:
    """number -> ids of the sources that mention it (two-plus digit numbers only)."""
    index: dict[str, set[str]] = {}
    for s in pack.sources:
        for m in NUM.finditer(s.text):
            n = m.group(1).replace(",", "")
            if len(n.replace(".", "")) >= 2:
                index.setdefault(n, set()).add(s.id)
    return index


STRONG_TERMS = ["ofcom", "esafety", "nspcc", "internet matters", "consultation", "vpn compan", "expressvpn", "proton",
                "parliament", "age check", "age assurance"]


def evidence_score(sents: list[str], pack: ContextPack) -> tuple[int, str | None]:
    """3: precise facts from 2+ sources; 2: one precise fact or a specific named detail; 1: vague reference."""
    numbers = _pack_numbers(pack)
    precise_sources: set[str] = set()
    best: str | None = None
    for s in sents:
        hit: set[str] = set()
        for m in NUM.finditer(s):
            hit |= numbers.get(m.group(1).replace(",", ""), set())
        hit |= {f"S{m.group(1)}" for m in SOURCE_ID.finditer(s) if f"S{m.group(1)}" in pack.source_ids}
        named = any(term in s.lower() for term in STRONG_TERMS)
        if hit or named:
            precise_sources |= hit
            best = best or s
    if len(precise_sources) >= 2:
        return 3, best
    if best:
        return 2, best
    generic = _first(GENERIC_REF, sents)
    return (1, generic) if generic else (0, None)


def leveled(sents: list[str], l1: re.Pattern[str], l2: re.Pattern[str], l3: re.Pattern[str],
            top_needs: str = "l2") -> tuple[int, str | None]:
    """Presence-based levels. top_needs="l2": 3 = L2 and L3 cues; top_needs="any": 3 = L3 with L1 or L2."""
    s1, s2, s3 = _first(l1, sents), _first(l2, sents), _first(l3, sents)
    if s3 and (s2 if top_needs == "l2" else (s1 or s2)):
        return 3, s3 if top_needs == "any" else s2
    if s2:
        return 2, s2
    if s1:
        return 1, s1
    return 0, None


def heuristic_report(student_texts: list[str], pack: ContextPack) -> dict:
    sents = sentences(student_texts)
    scores = {
        "evidence": evidence_score(sents, pack),
        "source_evaluation": leveled(sents, SRC_L1, SRC_L2, SRC_L3),
        "perspectives": leveled(sents, PER_L1, PER_L2, PER_L3),
        "reasoning": leveled(sents, REA_L1, REA_L2, REA_L3, top_needs="any"),
    }
    dims = {}
    for key, (score, quote) in scores.items():
        dims[key] = {"score": score, "quote": quote or "", "feedback": DIMENSIONS[key]["feedback"][score]}
    weakest = min(dims, key=lambda k: dims[k]["score"])
    return {"dimensions": dims, "next_step": DIMENSIONS[weakest]["next_step"],
            "summary": "Scored with the offline rules (no AI judge was available)."}
