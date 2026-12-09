"""Reasoning rubric: four dimensions, 0-3 each, scored by the best evidence shown (never by volume)."""

from __future__ import annotations

DIMENSIONS: dict[str, dict] = {
    "evidence": {
        "name": "Using evidence",
        "anchors": {
            0: "No reference to what the sources say.",
            1: "Refers to the sources only vaguely.",
            2: "Uses a specific detail from a source (a date, figure or claim) to support a point.",
            3: "Uses specific details accurately and connects or compares details across sources.",
        },
        "feedback": {
            0: "I didn't see you use details from the sources yet.",
            1: "You referred to the sources, but in general terms.",
            2: "You backed up a point with a specific detail from a source.",
            3: "You used specific details and connected them across more than one source.",
        },
        "next_step": "Which one detail in the sources best supports what you think, and why that one?",
    },
    "source_evaluation": {
        "name": "Weighing sources",
        "anchors": {
            0: "Treats every source as equally trustworthy, or does not consider sources at all.",
            1: "Notices who produced a source or that sources differ, without saying why it matters.",
            2: "Questions a source's purpose, interests or framing (who benefits, emotive wording, self-reported data).",
            3: "Explains how a source's purpose or method affects how much weight it deserves, compared with another source.",
        },
        "feedback": {
            0: "You haven't yet asked who is behind a source or why they published it.",
            1: "You noticed who a source came from, but not yet why that matters.",
            2: "You questioned a source's purpose or framing instead of taking it at face value.",
            3: "You weighed sources against each other based on who made them and how.",
        },
        "next_step": "Who produced the source you relied on most, and what might they want readers to think?",
    },
    "perspectives": {
        "name": "Considering perspectives",
        "anchors": {
            0: "Considers a single viewpoint only.",
            1: "Mentions that others might disagree, without detail.",
            2: "Describes a specific other group's view and the reason behind it.",
            3: "Engages fairly with a strong counter-argument and weighs it against their own view.",
        },
        "feedback": {
            0: "So far you've looked at this from one point of view.",
            1: "You noted that others might see it differently.",
            2: "You described how a specific group sees it, and why.",
            3: "You took a strong opposing argument seriously and weighed it fairly.",
        },
        "next_step": "Who would disagree with you most strongly, and what is their best reason?",
    },
    "reasoning": {
        "name": "Logic and uncertainty",
        "anchors": {
            0: "States conclusions without reasons.",
            1: "Gives a reason, but it does not really support the claim, or overgeneralises.",
            2: "Gives reasons that clearly support the claim, or separates facts from opinions.",
            3: "Builds a clear chain from evidence to conclusion and notes uncertainty, limits or missing information.",
        },
        "feedback": {
            0: "Your points don't have reasons attached yet.",
            1: "You gave a reason, but the link to your conclusion could be tighter.",
            2: "Your reasons clearly support your point.",
            3: "You linked evidence to a conclusion and were honest about what we can't be sure of.",
        },
        "next_step": "What would you need to know to be more confident in your conclusion?",
    },
}

MAX_PER_DIMENSION = 3
LEVELS = [(10, "Strong"), (7, "Solid"), (4, "Developing"), (0, "Getting started")]

LENGTH_NOTE = ("This score is about the quality of your reasoning, not how much you wrote. "
               "One sharp, well-supported sentence can score full marks.")


def level_for(total: int) -> str:
    return next(name for threshold, name in LEVELS if total >= threshold)


def rubric_text() -> str:
    lines = []
    for key, dim in DIMENSIONS.items():
        lines.append(f"{key} ({dim['name']}):")
        lines += [f"  {score}: {text}" for score, text in dim["anchors"].items()]
    return "\n".join(lines)
