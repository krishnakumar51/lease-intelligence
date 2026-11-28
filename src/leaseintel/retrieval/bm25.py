"""Lexical passage retrieval (BM25), implemented from scratch: ~60 lines, no dependency.

BM25 score of passage d for query q:
    sum over query terms t of  IDF(t) * tf(t,d)*(k1+1) / (tf(t,d) + k1*(1 - b + b*|d|/avgdl))
It rewards rare terms (IDF), saturates repeated terms (k1) and normalises for length (b).
Used where exact legal wording and numbers matter, and as the "text retrieval where useful"
fallback of the agent. Facts come from the graph; this only supplies supporting passages.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass

_TOKEN = re.compile(r"[a-z0-9]+")
_PARA_BREAK = re.compile(r"\n\s*\n")


@dataclass(frozen=True)
class Passage:
    doc_id: str
    char_start: int
    char_end: int
    text: str
    score: float = 0.0


def tokenize(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


def chunk_text(doc_id: str, text: str, target: int = 700) -> list[Passage]:
    """Merge paragraphs into ~`target`-char passages, keeping exact offsets into `text`."""
    paras: list[tuple[int, int]] = []
    pos = 0
    for m in _PARA_BREAK.finditer(text):
        paras.append((pos, m.start()))
        pos = m.end()
    paras.append((pos, len(text)))

    passages: list[Passage] = []
    cs: int | None = None
    ce = 0
    for s, e in paras:
        if e <= s:
            continue
        if cs is None:
            cs, ce = s, e
        else:
            ce = e
        if ce - cs >= target:
            passages.append(Passage(doc_id, cs, ce, text[cs:ce]))
            cs = None
    if cs is not None:
        passages.append(Passage(doc_id, cs, ce, text[cs:ce]))
    return passages


class Bm25Index:
    def __init__(self, passages: Sequence[Passage], k1: float = 1.5, b: float = 0.75) -> None:
        self._passages = list(passages)
        self._k1, self._b = k1, b
        self._tfs = [Counter(tokenize(p.text)) for p in self._passages]
        self._lens = [sum(tf.values()) for tf in self._tfs]
        self._avgdl = (sum(self._lens) / len(self._lens)) if self._lens else 0.0
        df: Counter[str] = Counter()
        for tf in self._tfs:
            df.update(tf.keys())
        n = len(self._passages)
        self._idf = {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}

    def search(self, query: str, k: int = 5) -> list[Passage]:
        terms = tokenize(query)
        scored: list[Passage] = []
        for p, tf, dl in zip(self._passages, self._tfs, self._lens, strict=True):
            score = 0.0
            for t in terms:
                f = tf.get(t, 0)
                if f:
                    denom = f + self._k1 * (1 - self._b + self._b * dl / (self._avgdl or 1))
                    score += self._idf[t] * f * (self._k1 + 1) / denom
            if score > 0:
                scored.append(Passage(p.doc_id, p.char_start, p.char_end, p.text, score))
        return sorted(scored, key=lambda x: x.score, reverse=True)[:k]


class TextRetriever:
    """Builds a BM25 index over the requested documents on demand."""

    def __init__(self, load_text: Callable[[str], str]) -> None:
        self._load = load_text
        self._chunks: dict[str, list[Passage]] = {}

    def search(self, query: str, doc_ids: Sequence[str], k: int = 5) -> list[Passage]:
        passages: list[Passage] = []
        for doc_id in doc_ids:
            if doc_id not in self._chunks:
                self._chunks[doc_id] = chunk_text(doc_id, self._load(doc_id))
            passages.extend(self._chunks[doc_id])
        return Bm25Index(passages).search(query, k)
