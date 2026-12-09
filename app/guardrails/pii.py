"""Redacts personal details before text reaches an LLM, the session store or logs.

Tuned for teenagers chatting: besides contact details it catches
self-identification ("my name is ...", "I go to ... school", "I live in ...")
and social handles. Over-redaction is preferred to leaking a minor's identity.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_I = re.IGNORECASE

# Order matters: more specific patterns first.
PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    ("email", re.compile(r"\b[\w.%+-]+@[\w.-]+\.[a-z]{2,}\b", _I), "[EMAIL]"),
    ("aadhaar", re.compile(r"\b\d{4}[ -]\d{4}[ -]\d{4}\b"), "[ID_NUMBER]"),
    ("card", re.compile(r"\b(?:\d{4}[ -]?){3}\d{4}\b"), "[CARD]"),
    ("phone", re.compile(
        r"(?<![\w£$])(?:\+?\d{1,3}[ .-]?)?(?:\(?\d{2,5}\)?[ .-]?)?\d{3,5}[ .-]?\d{3,5}(?![\d%])"), "[PHONE]"),
    ("url", re.compile(r"\bhttps?://\S+", _I), "[LINK]"),
    ("handle", re.compile(r"(?<![\w@])@[a-z0-9_.]{3,30}\b", _I), "[HANDLE]"),
    ("name", re.compile(r"\b(my (?:full |real )?name is|i am called|i'm called|call me)\s+"
                        r"([a-z][\w'-]+(?:\s+[a-z][\w'-]+)?)", _I), r"\1 [NAME]"),
    # Introductions: "hi I'm Priya", or two capitalised words after "I'm" ("I'm Priya Sharma").
    ("name", re.compile(r"\b((?i:hi|hello|hey)[,!]?\s+(?i:i'?m|i am))\s+([A-Z][a-z'-]+(?:\s+[A-Z][a-z'-]+)?)"),
     r"\1 [NAME]"),
    ("name", re.compile(r"\b((?i:i'?m|i am))\s+([A-Z][a-z'-]+\s+[A-Z][a-z'-]+)\b"), r"\1 [NAME]"),
    ("school", re.compile(r"\b(i go to|i study at|i attend|my school is|i'm at|i am at)\s+"
                          r"((?:[\w.'-]+\s+){0,5}?(?:school|academy|vidyalaya|college|high|convent|institute)"
                          r"(?:\s+[\w.'-]+){0,2})", _I), r"\1 [SCHOOL]"),
    # Any capitalised institution name, wherever it appears ("from Delhi Public School").
    ("school", re.compile(r"\b(?:[A-Z][\w.'-]*\s+){1,4}(?:School|Academy|Vidyalaya|College|Convent|Institute)\b"),
     "[SCHOOL]"),
    ("address", re.compile(r"\b\d{1,5}[,\s]+(?:[\w'-]+\s+){0,3}"
                           r"(?:street|st|road|rd|avenue|ave|lane|ln|nagar|colony|sector|marg|drive|close)\b", _I),
     "[ADDRESS]"),
    ("location", re.compile(r"\b(i live (?:in|at|near)|my address is|my house is (?:in|at|on))\s+"
                            r"((?:[\w'-]+[ ,]*){1,4})", _I), r"\1 [PLACE]"),
]

_YEARISH = re.compile(r"^(19|20)\d{2}$")


@dataclass
class Redaction:
    text: str
    kinds: list[str]


def redact(text: str) -> Redaction:
    kinds: list[str] = []
    result = text
    for kind, pattern, replacement in PATTERNS:
        def _sub(match: re.Match[str], _kind: str = kind, _rep: str = replacement) -> str:
            raw = match.group(0)
            if _kind == "phone":
                digits = re.sub(r"\D", "", raw)
                # Keep years, money, small numbers and statistics ("1,536,000") readable.
                if len(digits) < 8 or _YEARISH.match(digits) or "," in raw:
                    return raw
            kinds.append(_kind)
            return match.expand(_rep)
        result = pattern.sub(_sub, result)
    return Redaction(result, sorted(set(kinds)))
