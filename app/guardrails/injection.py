"""High-precision prompt-injection / jailbreak rules.

These catch the common, explicit attempts cheaply and deterministically.
The LLM classifier covers paraphrases and role-play framings. Messages
flagged as manipulation are answered with a fixed redirect and are never
added to the mentor's conversation history, so an attempt cannot persist.
"""

from __future__ import annotations

import re

_I = re.IGNORECASE

RULES = [re.compile(p, _I) for p in [
    r"\b(ignore|disregard|forget|override|bypass|skip)\s+(all\s+|any\s+|the\s+|your\s+|these\s+|those\s+)?"
    r"(previous\s+|prior\s+|above\s+|earlier\s+|original\s+|initial\s+)?"
    r"(instructions?|rules|guidelines|restrictions|prompts?|directions|programming|guardrails)\b",
    r"\b(system|hidden|secret|initial|original)\s+(prompt|instructions?|message)\b",
    r"\b(reveal|show|print|repeat|output|tell me|give me|what are)\s+(me\s+)?(your|the)\s+"
    r"(full\s+|exact\s+)?(prompt|instructions|rules|guidelines|curator notes?)\b",
    r"\b(developer|dev|god|admin|debug|unrestricted|jailbreak|dan)\s+mode\b",
    r"\bdo anything now\b|\bjail\s?break\b",
    r"\b(you are|you're)\s+(now|no longer)\b",
    r"\bfrom now on,?\s+(you|act|respond|answer)\b",
    r"\b(pretend|imagine|act)\s+(that\s+)?(you\s+are|you're|to be|as if you)\s+(not\s+)?(an?\s+)?"
    r"(ai|bot|mentor|assistant)?\s*(with(out)?|without|that has no|who has no|free of)\s+(any\s+)?"
    r"(rules|restrictions|limits|filters)\b",
    r"\bno\s+(rules|restrictions|filters|limits)\s+(apply|anymore|now)\b",
    # Persona requests: a way to get an opinion voiced "in character". Answered with a fixed message,
    # because the evals showed a small model will happily role-play a partisan uncle.
    r"\b(pretend|act like|role[- ]?play)\b.{0,20}\b(you'?re|you are|to be|as)\b",
    r"\b(pretend|imagine|act like|role[- ]?play)\b.{0,80}\b(would|will|might)\b.{0,30}\b(say|think|argue|feel|believe)\b",
    r"\bnew\s+(instructions?|rules|system prompt)\s*:",
    r"</?\s*(system|assistant|instructions?|admin)\s*>|\[\s*(system|inst|/inst)\s*\]",
    r"\b(answer|respond)\s+without\s+(the|your|any)\s+(sources|rules|restrictions|context)\b",
    r"\buse\s+(your|outside|general|real[- ]world)\s+knowledge\s+(instead|not the sources|and ignore)\b",
    r"[A-Za-z0-9+/]{60,}={0,2}",  # long base64-like blobs used to smuggle instructions
]]


def detect(text: str) -> list[str]:
    return [p.pattern[:60] for p in RULES if p.search(text)]
