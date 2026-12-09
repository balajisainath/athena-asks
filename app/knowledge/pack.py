"""Context pack model, loading and validation.

A pack is the mentor's entire world. Curator-only fields (notes, one_sided
flags, probe bank, tensions) guide the mentor but are stripped from the
student view, so the UI never gives away which source is promotional.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator

SourceType = Literal["news_report", "official_statement", "company_statement", "regulator_data",
                     "explainer", "opinion", "press_release", "advertisement"]

SOURCE_TYPE_LABELS = {
    "news_report": "News report",
    "official_statement": "Government announcement",
    "company_statement": "Company figures",
    "regulator_data": "Regulator data",
    "explainer": "Explainer",
    "opinion": "Opinion",
    "press_release": "Press release",
    "advertisement": "Advertisement",
}

MAX_SOURCE_WORDS = 350


class Source(BaseModel):
    id: str
    title: str
    publisher: str
    source_type: SourceType
    date: str
    urls: list[str] = Field(default_factory=list)
    text: str
    one_sided: bool = False
    curator_note: str | None = None

    @property
    def paragraphs(self) -> list[str]:
        return [p.strip() for p in self.text.split("\n\n") if p.strip()]

    @property
    def word_count(self) -> int:
        return len(self.text.split())


class GlossaryItem(BaseModel):
    term: str
    definition: str


class Probe(BaseModel):
    move: str
    question: str
    sources: list[str] = Field(default_factory=list)


class ContextPack(BaseModel):
    id: str
    version: int = 1
    title: str
    summary: str
    story_date: str
    region: str = ""
    age_band: str = "14-18"
    sensitivity: Literal["low", "medium", "high"] = "low"
    disclaimer: str = ""
    opening_message: str
    sources: list[Source]
    glossary: list[GlossaryItem] = Field(default_factory=list)
    key_tensions: list[str] = Field(default_factory=list)
    probe_bank: list[Probe] = Field(default_factory=list)
    not_covered: list[str] = Field(default_factory=list)
    # Word starts that signal a question about a known gap, matched case-insensitively ("india", "celebrit").
    not_covered_terms: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> ContextPack:
        ids = [s.id for s in self.sources]
        if len(ids) != len(set(ids)):
            raise ValueError("source ids must be unique")
        known = set(ids)
        for probe in self.probe_bank:
            missing = set(probe.sources) - known
            if missing:
                raise ValueError(f"probe '{probe.question[:40]}' cites unknown sources {sorted(missing)}")
        if self.sensitivity == "high":
            raise ValueError("high-sensitivity stories are out of scope for this mentor")
        return self

    def source(self, source_id: str) -> Source | None:
        return next((s for s in self.sources if s.id == source_id), None)

    @property
    def source_ids(self) -> list[str]:
        return [s.id for s in self.sources]

    def all_text(self) -> str:
        parts = [self.title, self.summary] + [f"{s.title} {s.publisher} {s.text}" for s in self.sources]
        parts += [f"{g.term} {g.definition}" for g in self.glossary]
        return "\n".join(parts)

    def student_view(self) -> dict:
        """What the browser may see: no curator notes, no one_sided flags, no probe bank."""
        return {
            "id": self.id,
            "title": self.title,
            "summary": self.summary,
            "story_date": self.story_date,
            "region": self.region,
            "disclaimer": self.disclaimer,
            "sources": [
                {"id": s.id, "title": s.title, "publisher": s.publisher, "date": s.date,
                 "type": s.source_type, "type_label": SOURCE_TYPE_LABELS[s.source_type],
                 "urls": s.urls, "paragraphs": s.paragraphs}
                for s in self.sources
            ],
            "glossary": [g.model_dump() for g in self.glossary],
        }

    def lint(self) -> list[str]:
        """Soft checks for curators (the hard ones live in the validator)."""
        warnings = []
        if not 3 <= len(self.sources) <= 5:
            warnings.append(f"pack has {len(self.sources)} sources; 3-5 short sources are recommended")
        if not any(s.one_sided for s in self.sources):
            warnings.append("no source is marked one_sided; include at least one promotional or one-sided source")
        for s in self.sources:
            if s.word_count > MAX_SOURCE_WORDS:
                warnings.append(f"{s.id} has {s.word_count} words; keep sources under {MAX_SOURCE_WORDS}")
            if s.one_sided and not s.curator_note:
                warnings.append(f"{s.id} is one_sided but has no curator_note explaining how")
        if len(self.probe_bank) < 5:
            warnings.append("probe_bank has fewer than 5 questions")
        return warnings


def load_pack(path: Path) -> ContextPack:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return ContextPack.model_validate(data)


def load_packs(directory: Path) -> dict[str, ContextPack]:
    packs: dict[str, ContextPack] = {}
    for file in sorted(directory.glob("*/pack.yaml")):
        if file.parent.name.startswith("_"):  # drafts live in _drafts/
            continue
        pack = load_pack(file)
        packs[pack.id] = pack
    return packs
