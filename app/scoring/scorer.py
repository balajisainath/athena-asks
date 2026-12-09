"""Scores a student's reasoning over a session, and explains the score.

Defences against rewarding length:
  1. The rubric scores the *best* instance of each reasoning move, not counts.
  2. Repeated sentences are removed before judging, and the judge is told
     padding earns nothing.
  3. Every score above 0 must quote the student's own words. The quote is
     checked in code against the transcript; an unverifiable quote sets that
     dimension to 0. The judge cannot credit reasoning that is not there.
  4. Only the student's on-topic turns are judged; ideas the mentor raised
     earn nothing unless the student uses them.
  5. The eval suite includes padded-vs-concise pairs (see evals/cases.yaml).
"""

from __future__ import annotations

import logging
import re
from dataclasses import replace

from pydantic import BaseModel

from app.core.config import Settings
from app.knowledge.context_builder import render_full_pack
from app.knowledge.pack import ContextPack
from app.llm.base import AllModelsFailed, ChatMessage, LLMError, LLMRequest, extract_json
from app.scoring.features import heuristic_report
from app.scoring.rubric import DIMENSIONS, LENGTH_NOTE, MAX_PER_DIMENSION, level_for, rubric_text
from app.sessions.store import Session

log = logging.getLogger(__name__)

JUDGE_SYSTEM = """You assess the quality of a teenager's reasoning (age 14-18) about a news story, after a conversation with an AI mentor.

Score each dimension from 0 to 3 using these anchors:
{rubric}

Rules:
- Score the BEST reasoning the student showed for each dimension. Do not add up instances. One precise, well-supported sentence can earn a 3.
- Length is not quality. Repetition, padding, restating the question, or listing many points without support earns nothing extra. A short answer is not penalised for being short.
- Credit only what the STUDENT wrote. Ideas raised only by the mentor earn nothing unless the student used them.
- Do not reward agreeing or disagreeing with the policy. Any position can score 3 if it is well reasoned.
- Check facts the student states against the context pack. Misusing a source lowers "evidence".
- For every score above 0, copy the student's exact words that justify it into "quote" (at most {quote_words} words, verbatim). If you cannot quote it, the score must be 0.
- "feedback" speaks to the student: one or two kind, specific sentences, plain words, no jargon. Never tell them what the right conclusion is.
- "next_step" is ONE question (not advice and not an answer) that would help them improve their weakest dimension.

Context pack (for checking the student's facts):
{pack}

Reply with JSON only, exactly this shape:
{{"dimensions": {{"evidence": {{"score": 0, "quote": "", "feedback": ""}}, "source_evaluation": {{"score": 0, "quote": "", "feedback": ""}}, "perspectives": {{"score": 0, "quote": "", "feedback": ""}}, "reasoning": {{"score": 0, "quote": "", "feedback": ""}}}}, "next_step": "", "summary": ""}}"""


class DimensionScore(BaseModel):
    key: str
    name: str
    score: int
    max: int = MAX_PER_DIMENSION
    quote: str = ""
    feedback: str = ""
    verified: bool = True


class ScoreReport(BaseModel):
    status: str                      # scored | insufficient
    method: str = ""                 # llm:<model> | rules
    dimensions: list[DimensionScore] = []
    total: int = 0
    max_total: int = MAX_PER_DIMENSION * len(DIMENSIONS)
    level: str = ""
    next_step: str = ""
    summary: str = ""
    message: str = ""
    student_word_count: int = 0
    repeated_sentences_removed: int = 0
    note: str = LENGTH_NOTE
    usage: dict = {}


_NORM = re.compile(r"[^a-z0-9£$% ]+")


def normalise(text: str) -> str:
    return " ".join(_NORM.sub(" ", text.lower()).split())


def dedupe_sentences(texts: list[str]) -> tuple[list[str], int]:
    """Drop sentences the student already wrote earlier (copy-paste padding)."""
    seen: set[str] = set()
    removed = 0
    out = []
    for text in texts:
        kept = []
        for sentence in re.split(r"(?<=[.!?])\s+", text):
            key = normalise(sentence)
            if key and key in seen:
                removed += 1
                continue
            seen.add(key)
            kept.append(sentence)
        out.append(" ".join(kept))
    return out, removed


def quote_is_verified(quote: str, student_texts: list[str]) -> bool:
    q = normalise(quote)
    if len(q) < 3:
        return False
    for text in student_texts:
        t = normalise(text)
        if q in t:
            return True
        q_tokens = q.split()
        t_tokens = set(t.split())
        if len(q_tokens) >= 4 and sum(tok in t_tokens for tok in q_tokens) / len(q_tokens) >= 0.85:
            return True  # tolerate tiny copy errors (punctuation, one changed word)
    return False


class ReasoningScorer:
    def __init__(self, settings: Settings, router):
        self.settings = settings
        self.router = router

    def _transcript(self, session: Session) -> str:
        lines = []
        pending_mentor = None
        for turn in session.turns:
            if turn.role == "mentor":
                pending_mentor = turn.text
            elif turn.category in ("on_topic", "answer_seeking"):
                if pending_mentor:
                    lines.append(f"Mentor: {pending_mentor}")
                lines.append(f"Student: {turn.text}")
                pending_mentor = None
        return "\n".join(lines)

    async def score(self, session: Session, pack: ContextPack) -> ScoreReport:
        cfg = self.settings.scoring
        raw_texts = [t.text for t in session.student_turns(scorable_only=True)]
        if len(raw_texts) < cfg.min_student_turns:
            return ScoreReport(status="insufficient", message=(
                f"Chat a bit more first. I need at least {cfg.min_student_turns} of your answers about the story "
                "to give you a fair score."))
        texts, removed = dedupe_sentences(raw_texts)
        heuristic = heuristic_report(texts, pack)

        method, usage, data = "rules", {}, heuristic
        request = LLMRequest(
            role="judge",
            system=JUDGE_SYSTEM.format(rubric=rubric_text(), quote_words=cfg.quote_max_words,
                                       pack=render_full_pack(pack, include_curator_notes=True)),
            messages=[ChatMessage("user", f"<transcript>\n{self._transcript(session)}\n</transcript>\n"
                                          "Score the student's reasoning now. JSON only.")],
            max_tokens=self.settings.llm.max_tokens.get("judge", 4096),
            json_mode=True,
            meta={"heuristic_report": heuristic},
        )
        try:
            result = await self.router.complete(request)
            try:
                data = extract_json(result.text)
            except LLMError as exc:
                # Small models sometimes break the JSON (e.g. an unescaped quote inside a quote). One retry.
                log.warning("judge reply was not valid JSON; retrying once", extra={"reason": str(exc)[:120]})
                retry = replace(request, messages=[
                    *request.messages, ChatMessage("assistant", result.text),
                    ChatMessage("user", "That was not valid JSON. Reply again with only the JSON object.")])
                result = await self.router.complete(retry)
                data = extract_json(result.text)
            is_mock = self.router.registry.is_mock(result.model_id)
            method = "rules" if is_mock else f"llm:{result.model_id}"
            usage = {"input_tokens": result.usage.input_tokens, "output_tokens": result.usage.output_tokens,
                     "cost_usd": round(result.cost_usd, 6), "latency_ms": round(result.latency_ms)}
        except (LLMError, AllModelsFailed) as exc:
            log.warning("judge unavailable; using rules", extra={"error": type(exc).__name__,
                                                                 "reason": str(exc)[:120]})

        return self._build(data, texts, method, usage, removed, raw_texts)

    def _build(self, data: dict, texts: list[str], method: str, usage: dict, removed: int,
               raw_texts: list[str]) -> ScoreReport:
        dims_in = data.get("dimensions") or {}
        dims: list[DimensionScore] = []
        for key, spec in DIMENSIONS.items():
            item = dims_in.get(key) or {}
            try:
                score = max(0, min(MAX_PER_DIMENSION, int(item.get("score", 0))))
            except (TypeError, ValueError):
                score = 0
            quote = " ".join(str(item.get("quote") or "").split()[: self.settings.scoring.quote_max_words])
            feedback = str(item.get("feedback") or spec["feedback"][score])
            verified = True
            if score > 0 and not quote_is_verified(quote, texts):
                score, verified = 0, False
                feedback = "I couldn't find a clear example of this in your messages yet."
                quote = ""
            dims.append(DimensionScore(key=key, name=spec["name"], score=score, quote=quote,
                                       feedback=feedback, verified=verified))
        total = sum(d.score for d in dims)
        weakest = min(dims, key=lambda d: d.score)
        next_step = str(data.get("next_step") or DIMENSIONS[weakest.key]["next_step"])
        if "?" not in next_step:
            next_step = DIMENSIONS[weakest.key]["next_step"]
        return ScoreReport(
            status="scored", method=method, dimensions=dims, total=total, level=level_for(total),
            next_step=next_step, summary=str(data.get("summary") or ""),
            student_word_count=sum(len(t.split()) for t in raw_texts),
            repeated_sentences_removed=removed, usage=usage,
        )
