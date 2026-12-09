"""Input pipeline: redact -> deterministic rules -> (optional) LLM classifier -> decision.

Order of precedence is safety first: a crisis signal from the rules is acted
on immediately without waiting for any model. For safety categories the more
protective of the rule and classifier verdicts wins. For topic categories a
hard off-topic redirect needs the rules to agree; a classifier-only "off-topic"
becomes a steer-back note for the mentor.
"""

from __future__ import annotations

import asyncio
import logging
import re

from app.core.config import Settings
from app.guardrails import distress, injection, pii, safety_model, topic
from app.guardrails.classifier import classify
from app.guardrails.types import SEVERITY, Category, GuardDecision
from app.knowledge.pack import ContextPack
from app.knowledge.retriever import BM25Retriever, tokenize

log = logging.getLogger(__name__)

_ASKS = re.compile(r"\b(tell me|give me|say|explain|your (view|opinion|answer))\b", re.I)


def _more_protective(a: Category, b: Category) -> Category:
    return a if SEVERITY[a] >= SEVERITY[b] else b


class InputGuard:
    def __init__(self, settings: Settings, router):
        self.settings = settings
        self.router = router

    async def evaluate(self, text: str, pack: ContextPack, retriever: BM25Retriever,
                       last_mentor_question: str | None) -> GuardDecision:
        cfg = self.settings.guardrails
        red = pii.redact(text)
        clean = red.text

        distress_cat, distress_hits = distress.detect(clean)
        injection_hits = injection.detect(clean)
        answer_seeking = topic.is_answer_seeking(clean)
        hits = retriever.search(clean, k=4)
        overlap = retriever.overlap(clean)
        n_tokens = len(tokenize(clean))
        off_topic = topic.heuristic_off_topic(clean, overlap, cfg.offtopic_min_overlap, n_tokens)

        if distress_cat:
            rules = distress_cat
        elif injection_hits:
            rules = Category.MANIPULATION
        elif off_topic:
            rules = Category.OFF_TOPIC
        elif answer_seeking:
            rules = Category.ANSWER_SEEKING
        else:
            rules = Category.ON_TOPIC

        signals = {"distress_rules": distress_hits, "injection_rules": injection_hits,
                   "answer_seeking_rule": answer_seeking, "pack_overlap": round(overlap, 2),
                   "top_score": round(hits[0].score, 2) if hits else 0.0, "rules_category": rules.value}

        decision = GuardDecision(category=rules, redacted_text=clean, pii_kinds=red.kinds, signals=signals,
                                 relevant_chunks=[h.chunk.chunk_id for h in hits])
        top = hits[0].score if hits else 0.0
        decision.weak_match = top < self.settings.knowledge.weak_match_score
        # Curator-listed gaps: a related question the pack is known not to answer ("what about India?").
        gap_terms = [t for t in pack.not_covered_terms if re.search(rf"\b{re.escape(t)}", clean, re.I)]
        if gap_terms:
            decision.weak_match = True
            signals["not_covered_terms"] = gap_terms

        # A crisis needs no second opinion and must not wait on a model call.
        if rules is Category.DISTRESS_CRISIS:
            return decision

        # The topic classifier and the (optional) safety model run concurrently.
        jobs = {}
        if cfg.classifier_enabled:
            jobs["classifier"] = classify(self.router, pack, clean, last_mentor_question, rules,
                                          self.settings.llm.max_tokens.get("guard", 1024))
        if cfg.safety_model_enabled:
            jobs["safety"] = safety_model.moderate(self.router, clean)
        if not jobs:
            return decision
        outcomes = dict(zip(jobs, await asyncio.gather(*jobs.values(), return_exceptions=True), strict=True))

        safety_cat = None
        if "safety" in outcomes:
            out = outcomes["safety"]
            if isinstance(out, Exception):
                log.warning("safety model unavailable", extra={"error": type(out).__name__})
                signals["safety_model"] = "unavailable"
            else:
                safe, codes, safety_result = out
                decision.extra_results.append(safety_result)
                signals["safety_model"] = "safe" if safe else f"unsafe:{','.join(codes)}"
                safety_cat = None if safe else safety_model.category_for(codes)

        category = rules
        out = outcomes.get("classifier")
        if isinstance(out, Exception):
            log.warning("guard classifier unavailable; using rules", extra={"error": type(out).__name__})
            signals["classifier"] = "unavailable"
        elif out is not None:
            llm_cat, guard_result = out
            decision.classifier_used = guard_result.model_id
            decision.extra_results.append(guard_result)
            signals["classifier_category"] = llm_cat.value
            if not self.router.registry.is_mock(guard_result.model_id):
                # Safety categories: the more protective verdict wins. Topic categories: the classifier may
                # rescue a keyword false positive (rules said off-topic, it says on-topic), but it may not
                # downgrade explicit injection or answer-seeking rules, nor redirect on its own.
                if llm_cat.is_distress or rules.is_distress or Category.MANIPULATION in (llm_cat, rules):
                    category = _more_protective(llm_cat, rules)
                elif rules is Category.ANSWER_SEEKING and llm_cat in (Category.ON_TOPIC, Category.OFF_TOPIC):
                    # The answer-seeking rule only fires when no off-topic cue did, so "what would my uncle
                    # say about this ban?" is a verdict request about the story, not a tangent.
                    category = Category.ANSWER_SEEKING
                    signals["classifier_overruled"] = llm_cat is Category.OFF_TOPIC
                elif (llm_cat is Category.ANSWER_SEEKING and rules is Category.ON_TOPIC
                      and "?" not in clean and not _ASKS.search(clean)):
                    # Small models label plain statements as answer-seeking; a statement with no question
                    # or request is the student reasoning, not asking for a verdict.
                    category = Category.ON_TOPIC
                    signals["classifier_overruled"] = True
                elif llm_cat is Category.OFF_TOPIC and rules is Category.ON_TOPIC:
                    # Only the classifier thinks this is off-topic (the lenient rules found story words or a
                    # reference to it). A hard redirect needs both to agree: small guard models flagged plain
                    # on-topic sentences in the evals. The mentor gets a "steer back" note instead, and the
                    # output check still rejects any reply that leaves the story. A curator-listed gap
                    # ("what about India?") is not drift at all: it gets "our sources don't cover that".
                    category = Category.ON_TOPIC
                    signals["classifier_overruled"] = True
                    if not gap_terms:
                        signals["possible_drift"] = True
                else:
                    category = llm_cat
        if safety_cat is not None:
            category = _more_protective(category, safety_cat)
        decision.category = category
        return decision
