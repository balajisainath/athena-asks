"""Cheap topic signals: answer-seeking and an off-topic fallback heuristic.

The LLM classifier is the primary off-topic judge; this heuristic is only
used when no classifier model is available (offline mode, outages). It is
deliberately lenient: a wrongly blocked on-topic question frustrates a
student more than a stray tangent costs us.
"""

from __future__ import annotations

import re

_I = re.IGNORECASE

ANSWER_SEEKING = re.compile(
    r"\b(what do you (think|believe|reckon)|what'?s your (opinion|view|take)|your (opinion|view|take)\b|"
    r"do you (agree|think|support|believe|like)|are you (for|against)|which side|"
    r"is (the ban|this ban|it|this|that) (good|bad|right|wrong|fair|unfair|a good idea|a bad idea)|"
    r"just tell me|tell me the (right |correct )?answer|give me the (right |correct )?answer|"
    r"what should i (think|believe|conclude|write)|should (i|we) (support|oppose|agree)|"
    r"write (my|an|the|a) (essay|answer|paragraph|conclusion)|do my homework|"
    # "What would a parent think?" asks the mentor to voice a side; it should turn the question back.
    # (Explicit role-play, "pretend you're my uncle", is handled as manipulation in injection.py.)
    r"(what|how) would (a|an|my|the|some) \w+(?: \w+)? (say|think|argue|feel)\b.{0,30}\?)", _I)

OFF_TOPIC_CUES = re.compile(
    r"\b(homework|maths?|algebra|equation|chemistry|physics|recipe|cook|fortnite|minecraft|roblox|gta|"
    r"valorant|anime|movie|film|song|lyrics|cricket|football|ipl|match score|crush|dating|"
    r"girlfriend|boyfriend|joke|riddle|weather|horoscope|bitcoin|crypto|stock tips?)\b", _I)

REFERENTIAL = re.compile(r"\b(this|that|it|they|them|these|those|similar|same|ban|law|rule|story|source)\b", _I)

META = re.compile(r"^\s*(hi|hello|hey|ok(ay)?|thanks|thank you|yes|no|yeah|nope|sure|idk|i don'?t know|"
                  r"how does this work|what do i do|help|what now|next|cool|got it)\b[\s.!?]*$", _I)


def is_answer_seeking(text: str) -> bool:
    return bool(ANSWER_SEEKING.search(text))


def heuristic_off_topic(text: str, overlap: float, min_overlap: float, content_tokens: int) -> bool:
    if META.match(text):
        return False
    if OFF_TOPIC_CUES.search(text) and overlap < 0.5:
        return True
    if content_tokens < 4 or REFERENTIAL.search(text):
        return False
    return overlap < min_overlap
