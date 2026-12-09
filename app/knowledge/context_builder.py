"""Renders the pack into a bounded, citable context block.

Small packs (the normal case: 3-5 short sources) go into the prompt whole,
which is more faithful than retrieval because nothing can be "missed".
If a curator ships a larger pack, the builder switches to the top-k
paragraphs for the current question so prompt size and latency stay bounded.
"""

from __future__ import annotations

from app.knowledge.pack import SOURCE_TYPE_LABELS, ContextPack
from app.knowledge.retriever import BM25Retriever, Hit


def approx_tokens(text: str) -> int:
    return len(text) // 4 + 1


def render_full_pack(pack: ContextPack, include_curator_notes: bool = True) -> str:
    blocks = []
    for s in pack.sources:
        paras = "\n".join(f"  [{s.id}.p{i}] {p}" for i, p in enumerate(s.paragraphs, start=1))
        header = (f"<source id=\"{s.id}\" type=\"{SOURCE_TYPE_LABELS[s.source_type]}\" date=\"{s.date}\">\n"
                  f"  Title: {s.title}\n  Publisher: {s.publisher}")
        note = f"\n  Curator note (for the mentor only, never quote it): {s.curator_note}" \
            if include_curator_notes and s.curator_note else ""
        blocks.append(f"{header}{note}\n{paras}\n</source>")
    glossary = "\n".join(f"- {g.term}: {g.definition}" for g in pack.glossary)
    return "\n\n".join(blocks) + (f"\n\n<glossary>\n{glossary}\n</glossary>" if glossary else "")


def render_hits(hits: list[Hit]) -> str:
    return "\n".join(f"[{h.chunk.chunk_id}] {h.chunk.text}" for h in hits)


class ContextBuilder:
    def __init__(self, pack: ContextPack, retriever: BM25Retriever, token_budget: int, top_k: int):
        self.pack = pack
        self.retriever = retriever
        self.full_text = render_full_pack(pack)
        self.mode = "full" if approx_tokens(self.full_text) <= token_budget else "top_k"
        self.top_k = top_k

    def static_context(self) -> str:
        """Part of the system prompt; identical every turn (prompt-cache friendly)."""
        if self.mode == "full":
            return self.full_text
        catalogue = "\n".join(f"- {s.id}: {s.title} ({s.publisher}, {s.date})" for s in self.pack.sources)
        return f"Sources in this pack (relevant passages are supplied with each question):\n{catalogue}"

    def turn_context(self, hits: list[Hit]) -> str:
        """Per-turn passages: only used when the pack is too large to include whole."""
        if self.mode == "full":
            return ""
        return render_hits(hits[: self.top_k])
