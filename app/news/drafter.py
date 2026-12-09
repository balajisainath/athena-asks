"""Turns candidate articles into a DRAFT context pack for a human curator.

Drafts are written under context_packs/_drafts/ and are never served to
students: the loader skips folders starting with "_". The curator must
rewrite summaries, add a one-sided/promotional source, write the probe bank,
and move the folder out of _drafts/ to publish it.
"""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

import yaml

from app.guardrails import injection
from app.news.providers import NewsArticle

TODO = "TODO(curator): "


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "story"


def draft_pack(articles: list[NewsArticle], topic: str, max_sources: int = 4) -> tuple[dict, list[str]]:
    warnings: list[str] = []
    sources = []
    for i, art in enumerate(articles[:max_sources], start=1):
        summary = " ".join(art.summary.split()[:120])
        if injection.detect(f"{art.title} {summary}"):
            warnings.append(f"S{i} contains instruction-like text; review it before use")
        sources.append({
            "id": f"S{i}", "title": art.title, "publisher": art.outlet or art.provider,
            "source_type": "news_report", "date": art.published[:16], "urls": [art.url], "one_sided": False,
            "curator_note": f"{TODO}what should the mentor know about this source?",
            "text": summary or f"{TODO}write a 100-200 word summary in your own words from {art.url}",
        })
    sources.append({
        "id": f"S{len(sources) + 1}", "title": f"{TODO}promotional or one-sided source",
        "publisher": f"{TODO}e.g. a company press release, campaign page or advert", "source_type": "press_release",
        "date": dt.date.today().isoformat(), "urls": [], "one_sided": True,
        "curator_note": f"{TODO}explain how it is one-sided (for the mentor only)",
        "text": f"{TODO}summarise the one-sided source in 100-200 words",
    })
    if len(articles) < 2:
        warnings.append("fewer than 2 articles matched; widen the query or add sources by hand")
    pack = {
        "id": slugify(topic), "version": 1, "title": topic,
        "summary": f"{TODO}two neutral sentences about the story",
        "story_date": dt.date.today().isoformat(), "region": "", "age_band": "14-18",
        "sensitivity": "low",
        "disclaimer": "Summaries written for an educational exercise from published reporting (links included).",
        "opening_message": f"{TODO}friendly opening that ends with one open question",
        "sources": sources, "glossary": [],
        "key_tensions": [f"{TODO}list the real disagreements in the story"],
        "probe_bank": [{"move": "clarify", "question": f"{TODO}In your own words, what happened?", "sources": ["S1"]}],
        "not_covered": [],
    }
    return pack, warnings


def write_draft(pack: dict, packs_dir: Path) -> Path:
    folder = packs_dir / "_drafts" / pack["id"]
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "pack.yaml"
    header = ("# DRAFT context pack generated from news feeds. Not served to students.\n"
              "# Rewrite every TODO, keep 3-5 short sources with at least one one_sided: true,\n"
              "# run `athena-asks packs validate`, then move this folder out of _drafts/.\n")
    path.write_text(header + yaml.safe_dump(pack, sort_keys=False, allow_unicode=True, width=110), encoding="utf-8")
    return path
