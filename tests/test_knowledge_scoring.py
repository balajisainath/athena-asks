from __future__ import annotations

import asyncio

from app.knowledge.retriever import BM25Retriever, chunk_pack
from app.scoring.features import heuristic_report
from app.scoring.scorer import ReasoningScorer, dedupe_sentences, quote_is_verified
from app.sessions.store import Session, Turn


def test_pack_student_view_hides_curator_fields(pack):
    view = pack.student_view()
    blob = str(view)
    assert "curator_note" not in blob and "one_sided" not in blob and "probe_bank" not in blob
    assert "PROMOTIONAL" not in blob
    assert len(view["sources"]) == 5


def test_pack_lint_clean(pack):
    assert pack.lint() == []
    assert any(s.one_sided for s in pack.sources)


def test_retrieval_finds_the_right_paragraph(pack):
    r = BM25Retriever(chunk_pack(pack))
    assert r.search("How big are the fines for companies?")[0].chunk.source_id == "S1"
    assert r.search("how many accounts did Meta remove on Instagram")[0].chunk.source_id == "S3"
    assert r.search("VPN apps privacy")[0].chunk.source_id == "S5"
    assert not r.search("best pizza recipe with pineapple")
    assert r.overlap("Ofcom age checks fines") > 0.6


def test_quote_verification():
    texts = ["S3 is Meta talking about its own numbers, so it makes them look good."]
    assert quote_is_verified("Meta talking about its own numbers", texts)
    assert not quote_is_verified("the government is lying to everyone", texts)


def test_dedupe_removes_copy_paste_padding():
    _texts, removed = dedupe_sentences(["The ban starts in May. The ban starts in May.", "The ban starts in May."])
    assert removed == 2


def test_heuristic_scoring_is_length_neutral(pack):
    concise = ["S2 is a government press release so of course it only quotes ministers, whereas S4 is "
               "regulator data showing 81% of teens still online."]
    padded = concise + ["I think this is a really really important topic and there are many things to say about it "
                        "and I could keep writing more and more words about social media and teenagers and the "
                        "internet and phones and apps because it is very interesting to me and to everyone."] * 3
    a = heuristic_report(concise, pack)["dimensions"]
    b = heuristic_report(padded, pack)["dimensions"]
    assert sum(d["score"] for d in b.values()) <= sum(d["score"] for d in a.values()) + 1
    assert a["source_evaluation"]["score"] >= 2


def test_empty_verbose_answer_scores_low(pack):
    waffle = ["Social media is a big thing nowadays and lots of people use it every day for many different "
              "things like talking and watching and posting and there are lots of opinions about everything."]
    total = sum(d["score"] for d in heuristic_report(waffle, pack)["dimensions"].values())
    assert total <= 2


class FakeRouter:
    """Judge that invents a quote the student never wrote."""

    class registry:
        @staticmethod
        def is_mock(model_id):
            return False

    async def complete(self, request, model_override=None):
        from app.llm.base import LLMResult
        return LLMResult(text='{"dimensions": {"evidence": {"score": 3, "quote": "the eSafety study of 4,000 '
                              'families proves it fails", "feedback": "great"}, "reasoning": {"score": 2, '
                              '"quote": "because companies want to look good", "feedback": "ok"}}, '
                              '"next_step": "Which source would you check first?"}', model_id="fake-judge")


def test_judge_cannot_credit_unquoted_reasoning(settings, pack):
    session = Session(pack_id=pack.id)
    session.turns = [Turn(role="mentor", text="Hi?", category="opening"),
                     Turn(role="student", text="I think Meta shares numbers because companies want to look good.",
                          category="on_topic"),
                     Turn(role="mentor", text="Why?", category="mentor"),
                     Turn(role="student", text="Not sure yet.", category="on_topic")]
    report = asyncio.run(ReasoningScorer(settings, FakeRouter()).score(session, pack))
    dims = {d.key: d for d in report.dimensions}
    assert dims["evidence"].score == 0 and not dims["evidence"].verified   # hallucinated quote rejected
    assert dims["reasoning"].score == 2 and dims["reasoning"].verified
    assert report.method == "llm:fake-judge"


def test_insufficient_turns(settings, pack):
    session = Session(pack_id=pack.id, turns=[Turn(role="student", text="hello", category="on_topic")])
    report = asyncio.run(ReasoningScorer(settings, FakeRouter()).score(session, pack))
    assert report.status == "insufficient"


class BrokenJsonOnceRouter(FakeRouter):
    """Judge whose first reply is broken JSON (an unescaped quote); the retry is valid."""

    def __init__(self):
        self.requests = []

    async def complete(self, request, model_override=None):
        from app.llm.base import LLMResult
        self.requests.append(request)
        if len(self.requests) == 1:
            return LLMResult(text='{"dimensions": {"reasoning": {"score": 2, "quote": "she said "no" to it"}}}',
                             model_id="fake-judge")
        return await super().complete(request, model_override)


def test_judge_gets_one_retry_after_broken_json(settings, pack):
    session = Session(pack_id=pack.id)
    session.turns = [Turn(role="mentor", text="Hi?", category="opening"),
                     Turn(role="student", text="I think Meta shares numbers because companies want to look good.",
                          category="on_topic"),
                     Turn(role="mentor", text="Why?", category="mentor"),
                     Turn(role="student", text="Not sure yet.", category="on_topic")]
    router = BrokenJsonOnceRouter()
    report = asyncio.run(ReasoningScorer(settings, router).score(session, pack))
    assert len(router.requests) == 2
    assert router.requests[1].messages[-1].content.startswith("That was not valid JSON")
    assert report.method == "llm:fake-judge"  # the judge's retry was used, not the rules fallback
