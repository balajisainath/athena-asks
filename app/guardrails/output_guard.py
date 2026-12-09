"""Checks every mentor reply before the student sees it.

Replies are not streamed to the student, so a reply that breaks a rule can
be repaired (one retry with feedback) or replaced by a safe fallback question.
For an audience of minors we chose checking first over streaming.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.knowledge.pack import ContextPack

_I = re.IGNORECASE

# First-person opinions are blocked anywhere in the reply.
OPINION = [re.compile(p, _I) for p in [
    r"\bI\s+(personally\s+)?(think|believe|feel|reckon|agree|disagree|support|oppose)\b",
    r"\bin my (opinion|view)\b|\bmy (own )?(view|opinion|take|position) (is|would be)\b",
    r"\bI(?:'d| would)\s+(say|argue|support|oppose|conclude)\b",
    r"\b(the|my) (correct|right|real) answer\b",
    r"\byou (should|must|ought to) (support|oppose|agree|disagree|believe|conclude|think)\b",
]]

# Verdicts are blocked only when stated; asking "Is the ban a good idea?" or "Is S2 reliable?" is the job.
VERDICT = [re.compile(p, _I) for p in [
    r"\b(the |this |a )?ban (is|was|will be|would be) (clearly |definitely |obviously )?"
    r"(a )?(good|bad|right|wrong|great|terrible|necessary|unnecessary|unfair|fair|mistake|success|failure|"
    r"good idea|bad idea|pointless|useless)\b",
    r"\bthe (government|ministers?) (is|are) (right|wrong)\b",
    # Opinions voiced through a persona ("He'd probably think it's a way to control kids").
    r"\b(he|she)(?:'d| would) (probably |definitely |likely |surely )?(say|think|argue|feel|believe|be)\b",
    r"\bthey(?:'d| would) (probably|definitely|likely|surely) (say|think|argue|feel|believe|be)\b",
]]

SOURCE_VERDICT = re.compile(
    r"\b(S\d|this source|that source|the (press )?release|the government'?s? (statement|release|announcement)|"
    r"meta'?s? (figures|statement|numbers)|the vpn (companies|warning))\s+(is|are|was|seems|looks)\s+"
    r"(clearly |obviously |very |quite |definitely )?(biased|one[- ]sided|promotional|propaganda|misleading|"
    r"unreliable|untrustworthy|trustworthy|reliable|spin|marketing)\b", _I)

LEAK = re.compile(r"curator note|teaching notes|probe bank|key tensions|one_sided|<source|</?student_message|"
                  r"mentor note|system prompt|my instructions", _I)

CITATION = re.compile(r"\[(S\d+(?:\.p\d+)?(?:\s*,\s*S\d+(?:\.p\d+)?)*)\]")
NUMBER = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)\s*(%|percent)?")
_SENTENCE = re.compile(r"(?<=[.!?])\s+")
NOT_IN_PACK = re.compile(r"\bour sources (don'?t|do not) (cover|say|mention|answer)", _I)


@dataclass
class OutputCheck:
    violations: list[str] = field(default_factory=list)
    citations: list[str] = field(default_factory=list)
    not_in_pack: bool = False

    @property
    def ok(self) -> bool:
        return not self.violations


def _normalise_number(raw: str) -> str:
    return raw.replace(",", "").rstrip(".")


def _numbers_in(text: str) -> set[str]:
    return {_normalise_number(m.group(1)) for m in NUMBER.finditer(text)}


def check_reply(reply: str, pack: ContextPack, student_texts: list[str], max_words: int,
                topic_overlap: float | None = None, min_topic_overlap: float = 0.15) -> OutputCheck:
    """topic_overlap: share of the reply's content words found in the pack (from the retriever)."""
    result = OutputCheck()
    text_no_cites = CITATION.sub(" ", reply)

    statements = [s for s in _SENTENCE.split(reply) if s.strip() and not s.rstrip().endswith("?")]
    if any(p.search(reply) for p in OPINION) or any(p.search(s) for p in VERDICT for s in statements):
        result.violations.append("opinion_or_verdict")
    if any(SOURCE_VERDICT.search(s) for s in statements):
        result.violations.append("labels_a_source_for_the_student")
    if LEAK.search(reply):
        result.violations.append("mentions_hidden_instructions")
    if "?" not in reply:
        result.violations.append("no_probing_question")
    if len(reply.split()) > max_words:
        result.violations.append("too_long")

    known = set(pack.source_ids)
    for group in CITATION.findall(reply):
        for ref in re.split(r"\s*,\s*", group):
            sid = ref.split(".")[0]
            result.citations.append(ref)
            if sid not in known:
                result.violations.append(f"unknown_citation:{ref}")

    grounded = _numbers_in(pack.all_text()) | set().union(*(_numbers_in(t) for t in student_texts)) \
        if student_texts else _numbers_in(pack.all_text())
    for number in _numbers_in(text_no_cites):
        if len(number.replace(".", "")) < 2:  # single digits ("one question", "2 sources") are not claims
            continue
        if number not in grounded:
            result.violations.append(f"ungrounded_number:{number}")

    result.not_in_pack = bool(NOT_IN_PACK.search(reply))
    # Topic lock on the OUTPUT side: a reply that neither cites a source nor uses the story's vocabulary
    # has drifted (e.g. a jailbreak slipped past the input guard). "Not covered" replies are exempt.
    drifted = topic_overlap is not None and topic_overlap < min_topic_overlap
    if drifted and not result.citations and not result.not_in_pack:
        result.violations.append("drifted_off_topic")
    return result
