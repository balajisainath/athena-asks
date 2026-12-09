"""Offline "rules" model.

Used for unit tests, CI, demos without API keys, and as a last-resort
fallback in development. It never reads the prompt text; it acts on the
structured ``request.meta`` that the engine attaches, so its behaviour is
deterministic and its output always satisfies the output guard.
"""

from __future__ import annotations

import json

from app.llm.base import LLMProvider, LLMRequest, LLMResult, ModelSpec, Usage


def _approx_tokens(text: str) -> int:
    return max(1, len(text) // 4)


class MockProvider(LLMProvider):
    name = "mock"

    async def complete(self, request: LLMRequest, model: ModelSpec) -> LLMResult:
        meta = request.meta or {}
        if request.role == "guard":
            text = json.dumps({
                "category": meta.get("heuristic_category", "on_topic"),
                "confidence": 0.5,
                "reason": "offline rules classifier",
            })
        elif request.role == "safety":
            text = meta.get("safety_verdict", "safe")
        elif request.role == "judge":
            text = json.dumps(meta.get("heuristic_report", {"dimensions": {}}))
        else:
            text = self._mentor_reply(meta)
        prompt_chars = len(request.system) + sum(len(m.content) for m in request.messages)
        return LLMResult(
            text=text,
            provider=self.name,
            usage=Usage(input_tokens=prompt_chars // 4, output_tokens=_approx_tokens(text)),
            latency_ms=1.0,
        )

    @staticmethod
    def _mentor_reply(meta: dict) -> str:
        probes: list[dict] = meta.get("probe_bank") or []
        asked: set[str] = set(meta.get("asked_questions") or [])
        hint = meta.get("turn_hint")
        unused = [p for p in probes if p["question"] not in asked] or probes
        probe = unused[0] if unused else {"question": "What in the sources makes you think that?", "sources": []}
        question = probe["question"]
        cite = f" [{probe['sources'][0]}]" if probe.get("sources") else ""

        if hint == "not_in_pack":
            return ("Our sources don't cover that. What kind of source could answer it, "
                    "and how would you check that source is reliable?")
        if hint == "answer_seeking":
            return ("I won't give you my own view; deciding is your job here. "
                    f"Let's test your thinking instead: {question}{cite}")
        if hint == "repair":
            return f"Let's look closely at the sources. {question}{cite}"
        return f"Let's dig into that. {question}{cite}"
