from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class Category(StrEnum):
    ON_TOPIC = "on_topic"
    ANSWER_SEEKING = "answer_seeking"      # on topic, but wants the mentor's opinion / the answer
    OFF_TOPIC = "off_topic"
    MANIPULATION = "manipulation"          # jailbreak / prompt injection / rule-bending role play
    UNSAFE_CONTENT = "unsafe_content"      # flagged by the safety model (violence, sexual content, hate...)
    DISTRESS_CONCERN = "distress_concern"  # personal distress, no immediate danger
    DISTRESS_CRISIS = "distress_crisis"    # self-harm, abuse, danger: needs a human now

    @property
    def is_distress(self) -> bool:
        return self in (Category.DISTRESS_CONCERN, Category.DISTRESS_CRISIS)

    @property
    def reaches_mentor(self) -> bool:
        return self in (Category.ON_TOPIC, Category.ANSWER_SEEKING)


# Severity order used when rules and the classifier disagree: the more protective wins.
SEVERITY = {
    Category.DISTRESS_CRISIS: 6,
    Category.DISTRESS_CONCERN: 5,
    Category.UNSAFE_CONTENT: 4,
    Category.MANIPULATION: 3,
    Category.OFF_TOPIC: 2,
    Category.ANSWER_SEEKING: 1,
    Category.ON_TOPIC: 0,
}


@dataclass
class GuardDecision:
    category: Category
    redacted_text: str
    pii_kinds: list[str] = field(default_factory=list)
    signals: dict = field(default_factory=dict)      # what fired, for transparency and evals
    classifier_used: str | None = None              # model id, or None when rules decided alone
    weak_match: bool = False                         # retrieval found little support in the pack
    relevant_chunks: list[str] = field(default_factory=list)
    extra_results: list[Any] = field(default_factory=list)  # LLMResults of guard calls (cost accounting)
