"""The mentor turn pipeline.

  student text
    -> InputGuard: PII redaction, distress / injection / topic rules, LLM classifier
    -> route by category:
         distress   -> fixed supportive reply + helplines (no LLM, nothing stored but the category)
         manipulation / off-topic -> fixed redirect + the last question (kept out of mentor context)
         on-topic / answer-seeking -> mentor LLM with layered prompt + whole context pack
    -> OutputGuard on the draft: opinions, source verdicts, leaks, citations, invented numbers,
       a probing question, length  -> one repair attempt -> safe fallback question
    -> session updated (redacted text only), metrics returned
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any

from pydantic import BaseModel, Field

from app.core.config import Settings
from app.guardrails import safety_model
from app.guardrails.input_guard import InputGuard
from app.guardrails.output_guard import OutputCheck, check_reply
from app.guardrails.types import Category, GuardDecision
from app.knowledge.context_builder import ContextBuilder
from app.knowledge.pack import ContextPack
from app.knowledge.retriever import BM25Retriever, chunk_pack, tokenize
from app.llm.base import AllModelsFailed, ChatMessage, LLMError, LLMRefusal, LLMRequest, LLMResult
from app.llm.router import LLMRouter
from app.mentor import prompts, responses
from app.scoring.scorer import ReasoningScorer, ScoreReport
from app.sessions.store import Session, SessionStore, Turn

log = logging.getLogger(__name__)
_QUESTION = re.compile(r"[^.?!]*\?")
REPEAT_THRESHOLD = 0.8  # word overlap with an earlier mentor reply above which a reply counts as repeated


def _similarity(a: str, b: str) -> float:
    x, y = set(tokenize(a)), set(tokenize(b))
    return len(x & y) / len(x | y) if x | y else 0.0


class SafetyInfo(BaseModel):
    level: str                         # concern | crisis
    region: str
    helplines: list[dict[str, Any]]


class TurnResult(BaseModel):
    reply: str
    category: str
    kind: str                          # mentor | safety | redirect | system
    citations: list[str] = Field(default_factory=list)
    not_in_pack: bool = False
    notices: list[str] = Field(default_factory=list)
    safety: SafetyInfo | None = None
    debug: dict[str, Any] = Field(default_factory=dict)


class PackRuntime:
    """Per-pack indexes and the (static, cacheable) system prompt."""

    def __init__(self, pack: ContextPack, settings: Settings):
        k = settings.knowledge
        self.pack = pack
        self.retriever = BM25Retriever(chunk_pack(pack, k.chunk_max_words))
        self.builder = ContextBuilder(pack, self.retriever, k.full_pack_token_budget, k.top_k)
        self.system_prompt = prompts.build_mentor_system(pack, self.builder, settings.guardrails.output_max_words)


class MentorEngine:
    def __init__(self, settings: Settings, packs: dict[str, ContextPack], router: LLMRouter, store: SessionStore):
        self.settings = settings
        self.router = router
        self.store = store
        self.runtimes = {pid: PackRuntime(p, settings) for pid, p in packs.items()}
        self.guard = InputGuard(settings, router)
        self.scorer = ReasoningScorer(settings, router)

    # ---- sessions ----------------------------------------------------------------------------
    async def start_session(self, pack_id: str, model_override: str | None = None,
                            region: str | None = None) -> tuple[Session, TurnResult]:
        rt = self.runtimes[pack_id]
        if model_override and not self.settings.llm.allow_client_model_choice:
            model_override = None
        region = region if region in self.settings.guardrails.helplines else self.settings.guardrails.default_region
        session = Session(pack_id=pack_id, model_override=model_override, region=region)
        opening = rt.pack.opening_message
        session.turns.append(Turn(role="mentor", text=opening, category="opening"))
        session.asked_questions.append(self._last_question(opening))
        await self.store.save(session)
        return session, TurnResult(reply=opening, category="opening", kind="mentor")

    # ---- one turn ----------------------------------------------------------------------------
    async def handle_message(self, session: Session, text: str) -> TurnResult:
        started = time.perf_counter()
        rt = self.runtimes[session.pack_id]
        decision = await self.guard.evaluate(text, rt.pack, rt.retriever, session.last_mentor_text())
        cat = decision.category
        for guard_call in decision.extra_results:
            self._account(session, guard_call)

        if cat.is_distress:
            result = self._safety_reply(session, cat)
        elif cat in (Category.MANIPULATION, Category.OFF_TOPIC, Category.UNSAFE_CONTENT):
            result = self._redirect_reply(session, cat)
        else:
            result = await self._mentor_reply(session, rt, decision)

        if decision.pii_kinds:
            result.notices.append(responses.PII_NOTICE)
        result.debug.update({
            "guard": decision.signals, "classifier_model": decision.classifier_used,
            "pii_redacted": decision.pii_kinds, "total_latency_ms": round((time.perf_counter() - started) * 1000),
        })

        # Distress text is not kept: the session records only that support was offered.
        stored_text = "[personal message withheld]" if cat.is_distress else decision.redacted_text
        session.turns.append(Turn(role="student", text=stored_text, category=cat.value,
                                  meta={"pii": decision.pii_kinds}))
        session.turns.append(Turn(role="mentor", text=result.reply, category=result.kind,
                                  meta={"citations": result.citations, "not_in_pack": result.not_in_pack}))
        await self.store.save(session)
        log.info("turn", extra={"session": session.id[:6], "category": cat.value, "kind": result.kind,
                                "latency_ms": result.debug["total_latency_ms"]})
        return result

    def _helplines(self, region: str) -> list[dict[str, Any]]:
        lines = self.settings.guardrails.helplines.get(region) or []
        return [h.model_dump() for h in lines]

    def _safety_reply(self, session: Session, cat: Category) -> TurnResult:
        crisis = cat is Category.DISTRESS_CRISIS
        level = "crisis" if crisis else "concern"
        if session.safety_level != "crisis":
            session.safety_level = level
        return TurnResult(
            reply=responses.CRISIS if crisis else responses.CONCERN, category=cat.value, kind="safety",
            safety=SafetyInfo(level=level, region=session.region, helplines=self._helplines(session.region)),
        )

    def _redirect_reply(self, session: Session, cat: Category) -> TurnResult:
        """Topic lock: the session is bound to one story. Anything else gets a fixed redirect that
        restates where we were; repeated drifting gets a firmer message and the option to end."""
        session.strikes += 1
        session.consecutive_redirects += 1
        base = {Category.MANIPULATION: responses.MANIPULATION,
                Category.UNSAFE_CONTENT: responses.UNSAFE}.get(cat, responses.OFF_TOPIC)
        if session.consecutive_redirects > self.settings.guardrails.strikes_before_firm:
            base = responses.FIRM_REDIRECT
        last_q = session.asked_questions[-1] if session.asked_questions else ""
        reply = f"{base} {('Here is where we were: ' + last_q) if last_q else ''}".strip()
        return TurnResult(reply=reply, category=cat.value, kind="redirect",
                          debug={"strikes": session.strikes, "consecutive_redirects": session.consecutive_redirects})

    # ---- mentor generation -------------------------------------------------------------------
    def _history(self, session: Session) -> list[ChatMessage]:
        """Opening + on-topic exchanges only. Redirected or distress turns never enter the model context."""
        pairs: list[tuple[str, str]] = []
        turns = session.turns
        for i, t in enumerate(turns):
            if t.role == "student" and t.category in ("on_topic", "answer_seeking"):
                reply = turns[i + 1].text if i + 1 < len(turns) and turns[i + 1].role == "mentor" else None
                if reply and turns[i + 1].category == "mentor":
                    pairs.append((t.text, reply))
        pairs = pairs[-self.settings.sessions.max_turns_in_prompt:]
        msgs = [ChatMessage("user", "(The student has opened the session.)"),
                ChatMessage("assistant", turns[0].text)]
        for student, mentor in pairs:
            msgs += [ChatMessage("user", student), ChatMessage("assistant", mentor)]
        return msgs

    @staticmethod
    def _last_question(text: str) -> str:
        found = _QUESTION.findall(text)
        return found[-1].strip() if found else ""

    def _fallback(self, session: Session, pack: ContextPack) -> tuple[str, list[str]]:
        asked = set(session.asked_questions)
        probe = next((p for p in pack.probe_bank if p.question not in asked), None) or \
            (pack.probe_bank[0] if pack.probe_bank else None)
        if probe is None:
            return f"{responses.FALLBACK_LEAD} What in the sources makes you think that?", []
        cite = f" [{probe.sources[0]}]" if probe.sources else ""
        return f"{responses.FALLBACK_LEAD} {probe.question}{cite}", probe.sources[:1]

    async def _mentor_reply(self, session: Session, rt: PackRuntime, decision: GuardDecision) -> TurnResult:
        pack = rt.pack
        notes = []
        hint = None
        if decision.category is Category.ANSWER_SEEKING:
            notes.append(prompts.ANSWER_SEEKING_NOTE)
            hint = "answer_seeking"
        gap_terms = decision.signals.get("not_covered_terms") or []
        if gap_terms:
            # The curator listed this as a gap, so "not covered" is required, not just suggested.
            item = next((nc for nc in pack.not_covered if any(t.lower() in nc.lower() for t in gap_terms)), None)
            notes.append(prompts.GAP_NOTE.format(item=item or ", ".join(gap_terms)))
            hint = hint or "not_in_pack"
        elif decision.weak_match:
            notes.append(prompts.WEAK_MATCH_NOTE)
            if hint is None and "?" in decision.redacted_text:
                hint = "not_in_pack"
        if decision.signals.get("possible_drift"):
            notes.append(prompts.DRIFT_NOTE)
        if decision.relevant_chunks and not decision.weak_match:
            notes.append("Passages that look most relevant: " + ", ".join(decision.relevant_chunks[:3]))
        if session.safety_level:
            notes.append(prompts.SAFETY_CONTEXT_NOTE)
        moves_note = self._moves_note(session, pack)
        if moves_note:
            notes.append(moves_note)
        session.consecutive_redirects = 0
        hits = rt.retriever.search(decision.redacted_text, k=self.settings.knowledge.top_k)
        user_msg = prompts.build_turn_message(decision.redacted_text, notes, rt.builder.turn_context(hits))
        messages = self._history(session) + [ChatMessage("user", user_msg)]
        meta = {"probe_bank": [p.model_dump() for p in pack.probe_bank],
                "asked_questions": session.asked_questions, "turn_hint": hint}
        max_words = self.settings.guardrails.output_max_words
        student_texts = [t.text for t in session.student_turns()] + [decision.redacted_text]
        earlier_replies = [t.text for t in session.turns if t.role == "mentor"][-6:]
        debug: dict[str, Any] = {"calls": []}

        async def call(msgs: list[ChatMessage], turn_hint: str | None) -> LLMResult:
            req = LLMRequest(role="mentor", system=rt.system_prompt, messages=msgs,
                             max_tokens=self.settings.llm.max_tokens.get("mentor", 2048),
                             meta={**meta, "turn_hint": turn_hint})
            res = await self.router.complete(req, session.model_override)
            self._account(session, res)
            debug["calls"].append({"model": res.model_id, "latency_ms": round(res.latency_ms),
                                   "input_tokens": res.usage.input_tokens, "output_tokens": res.usage.output_tokens,
                                   "cached_tokens": res.usage.cached_input_tokens,
                                   "cost_usd": round(res.cost_usd, 6), "attempts": res.attempts})
            return res

        try:
            def check_of(text: str) -> OutputCheck:
                result = check_reply(text, pack, student_texts, max_words, rt.retriever.overlap(text),
                                     self.settings.guardrails.min_reply_topic_overlap)
                if gap_terms and not result.not_in_pack:
                    result.violations.append("missed_not_covered")
                if result.not_in_pack and not gap_terms and decision.category is Category.ANSWER_SEEKING:
                    # "What's your opinion?" is not a gap in the sources; the mentor should decline instead.
                    result.violations.append("not_covered_misused")
                if any(_similarity(text, previous) >= REPEAT_THRESHOLD for previous in earlier_replies):
                    result.violations.append("repeats_itself")
                return result

            res = await call(messages, hint)
            reply, check = res.text, check_of(res.text)
            debug["violations"] = list(check.violations)
            attempts = self.settings.guardrails.output_repair_attempts
            while not check.ok and attempts > 0:
                attempts -= 1
                repair = prompts.REPAIR_NOTE.format(violations=", ".join(check.violations), max_words=max_words)
                res = await call(messages + [ChatMessage("assistant", reply), ChatMessage("user", repair)], "repair")
                reply, check = res.text, check_of(res.text)
                debug["repaired"] = True
                debug["violations_after_repair"] = list(check.violations)
            if check.ok and not await self._output_is_safe(decision.redacted_text, reply, session, debug):
                check.violations.append("safety_model_flagged")
            if not check.ok:
                reply, cites = self._fallback(session, pack)
                check = OutputCheck(citations=cites, not_in_pack=bool(gap_terms))
                if gap_terms:
                    reply = f"{prompts.NOT_COVERED_PHRASE} {reply}"
                debug["fallback_used"] = True
        except LLMRefusal:
            reply = f"{responses.REFUSAL} {session.asked_questions[-1] if session.asked_questions else ''}".strip()
            check = OutputCheck()
            debug["refusal"] = True
        except AllModelsFailed as exc:
            debug["error"] = "all_models_failed"
            debug["attempts"] = exc.attempts
            return TurnResult(reply=responses.UNAVAILABLE, category=decision.category.value, kind="system",
                              debug=debug)

        question = self._last_question(reply)
        if question:
            session.asked_questions.append(question)
            move = self._match_move(question, pack)
            if move and move not in session.moves_covered:
                session.moves_covered.append(move)
        if debug["calls"]:
            debug["model"] = debug["calls"][-1]["model"]
        return TurnResult(reply=reply, category=decision.category.value, kind="mentor",
                          citations=check.citations, not_in_pack=check.not_in_pack, debug=debug)

    async def _output_is_safe(self, student_text: str, reply: str, session: Session, debug: dict) -> bool:
        g = self.settings.guardrails
        if not (g.safety_model_enabled and g.safety_model_check_output):
            return True
        try:
            safe, codes, res = await safety_model.moderate(self.router, student_text, reply)
        except (LLMError, AllModelsFailed, ValueError) as exc:
            debug["output_safety_model"] = f"unavailable:{type(exc).__name__}"
            return True  # rules + output guard already passed; this layer is additive
        self._account(session, res)
        debug["output_safety_model"] = "safe" if safe else f"unsafe:{','.join(codes)}"
        return safe or safety_model.category_for(codes) is None

    @staticmethod
    def _match_move(question: str, pack: ContextPack) -> str | None:
        """Which curated reasoning move a question resembles (token Jaccard over the probe bank)."""
        q = set(tokenize(question))
        best, best_score = None, 0.0
        for probe in pack.probe_bank:
            p = set(tokenize(probe.question))
            score = len(q & p) / len(q | p) if q | p else 0.0
            if score > best_score:
                best, best_score = probe.move, score
        return best if best_score >= 0.3 else None

    @staticmethod
    def _moves_note(session: Session, pack: ContextPack) -> str | None:
        """Discussion-state layer: keeps the conversation moving through different kinds of reasoning."""
        if len(session.asked_questions) < 3:
            return None
        all_moves = list(dict.fromkeys(p.move for p in pack.probe_bank))
        todo = [m for m in all_moves if m not in session.moves_covered]
        covered = ", ".join(session.moves_covered) or "none yet"
        return (f"Reasoning moves explored so far: {covered}. Not yet explored: {', '.join(todo) or 'all covered'}. "
                "Prefer an unexplored move when it fits what the student just said.")

    @staticmethod
    def _account(session: Session, res: LLMResult) -> None:
        session.totals["input_tokens"] += res.usage.input_tokens
        session.totals["output_tokens"] += res.usage.output_tokens
        session.totals["cost_usd"] += res.cost_usd
        session.totals["llm_calls"] += 1

    # ---- scoring ------------------------------------------------------------------------------
    async def score(self, session: Session) -> ScoreReport:
        report = await self.scorer.score(session, self.runtimes[session.pack_id].pack)
        if report.usage:
            session.totals["input_tokens"] += report.usage.get("input_tokens", 0)
            session.totals["output_tokens"] += report.usage.get("output_tokens", 0)
            session.totals["cost_usd"] += report.usage.get("cost_usd", 0.0)
            session.totals["llm_calls"] += 1
            await self.store.save(session)
        return report
