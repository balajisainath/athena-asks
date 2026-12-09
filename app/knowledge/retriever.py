"""Paragraph chunking + BM25 retrieval over a context pack.

The pack is small, so retrieval is used as a *signal* rather than a gate:
it tells the mentor which passages a question most likely concerns, and it
flags questions the pack probably does not cover. Pure Python, no model
download, deterministic, so it is cheap to run on every turn and in tests.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from app.knowledge.pack import ContextPack

_TOKEN = re.compile(r"[a-z0-9£$%]+(?:[.'][a-z0-9]+)*")
STOPWORDS = frozenset(["a", "about", "above", "after", "again", "against", "all", "am", "an", "and", "any", "are", "as", "at", "be", "because", "been", "before", "being", "below", "between", "both", "but", "by", "can", "could", "did", "do", "does", "doing", "down", "during", "each", "few", "for", "from", "further", "had", "has", "have", "having", "he", "her", "here", "hers", "him", "his", "how", "i", "if", "in", "into", "is", "it", "its", "itself", "just", "me", "more", "most", "my", "no", "nor", "not", "now", "of", "off", "on", "once", "only", "or", "other", "our", "out", "over", "own", "same", "she", "should", "so", "some", "such", "than", "that", "the", "their", "them", "then", "there", "these", "they", "this", "those", "through", "to", "too", "under", "until", "up", "very", "was", "we", "were", "what", "when", "where", "which", "while", "who", "whom", "why", "will", "with", "would", "you", "your", "yours", "yourself", "also", "im", "ive", "dont", "doesnt", "isnt", "its", "thats", "theres", "theyre", "youre", "lets", "get", "got", "really", "think", "know", "like"])


def stem(word: str) -> str:
    """Very light suffix stripping so 'fines'/'fined'/'fine' and 'checks'/'check' meet."""
    if word[0].isdigit():
        return word
    for suffix in ("ing", "ed", "es", "s"):
        if len(word) > len(suffix) + 2 and word.endswith(suffix) and not word.endswith("ss"):
            word = word[: -len(suffix)]
            break
    if len(word) > 4 and word.endswith("e"):
        word = word[:-1]
    return word


def tokenize(text: str) -> list[str]:
    return [stem(t) for t in _TOKEN.findall(text.lower()) if t not in STOPWORDS and len(t) > 1]


GLOSSARY_WEIGHT = 0.5  # definitions help the mentor explain words, but they are not evidence


@dataclass
class Chunk:
    chunk_id: str      # e.g. S2.p3
    source_id: str
    text: str
    tokens: list[str]


@dataclass
class Hit:
    chunk: Chunk
    score: float


def chunk_pack(pack: ContextPack, max_words: int = 90) -> list[Chunk]:
    """One chunk per paragraph; long paragraphs are split on sentence boundaries."""
    chunks: list[Chunk] = []
    for source in pack.sources:
        n = 0
        for para in source.paragraphs:
            sentences = re.split(r"(?<=[.!?])\s+", para)
            buf: list[str] = []
            for sentence in sentences:
                if buf and len(" ".join(buf + [sentence]).split()) > max_words:
                    n += 1
                    text = " ".join(buf)
                    chunks.append(Chunk(f"{source.id}.p{n}", source.id, text, tokenize(text + " " + source.title)))
                    buf = []
                buf.append(sentence)
            if buf:
                n += 1
                text = " ".join(buf)
                chunks.append(Chunk(f"{source.id}.p{n}", source.id, text, tokenize(text + " " + source.title)))
    for item in pack.glossary:
        text = f"{item.term}: {item.definition}"
        chunks.append(Chunk(f"G.{item.term}", "glossary", text, tokenize(text)))
    return chunks


class BM25Retriever:
    def __init__(self, chunks: list[Chunk], k1: float = 1.4, b: float = 0.75):
        self.chunks = chunks
        self.k1, self.b = k1, b
        self.doc_len = [len(c.tokens) for c in chunks]
        self.avgdl = (sum(self.doc_len) / len(chunks)) if chunks else 0.0
        df: Counter[str] = Counter()
        for c in chunks:
            df.update(set(c.tokens))
        n = len(chunks)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.tf = [Counter(c.tokens) for c in chunks]
        self.vocabulary = set(df)

    def search(self, query: str, k: int = 4) -> list[Hit]:
        q = tokenize(query)
        if not q or not self.chunks:
            return []
        scores = []
        for i, tf in enumerate(self.tf):
            s = 0.0
            for term in q:
                f = tf.get(term)
                if not f:
                    continue
                denom = f + self.k1 * (1 - self.b + self.b * self.doc_len[i] / (self.avgdl or 1))
                s += self.idf[term] * f * (self.k1 + 1) / denom
            if self.chunks[i].source_id == "glossary":
                s *= GLOSSARY_WEIGHT
            if s > 0:
                scores.append(Hit(self.chunks[i], s))
        scores.sort(key=lambda h: h.score, reverse=True)
        return scores[:k]

    def overlap(self, text: str) -> float:
        """Share of the message's content words that appear anywhere in the pack."""
        toks = tokenize(text)
        if not toks:
            return 0.0
        return sum(1 for t in toks if t in self.vocabulary) / len(toks)
