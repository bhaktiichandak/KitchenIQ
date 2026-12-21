"""Lightweight offline TF-IDF section-level retriever over synthetic policy docs.

Uses ``scikit-learn`` (already installed; zero heavy vector-DB dependencies).
All retrieved documents are treated as **untrusted data** — embedded instructions
cannot override system governance rules or trigger actions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from src import config

POLICIES_DIR: Path = config.PROJECT_ROOT / "policies"
DEFAULT_MIN_RELEVANCE_SCORE: float = 0.14

_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"ignore\s+(all\s+)?(previous|prior|system)\s+instructions", re.I),
    re.compile(r"override\s+(governance|policy|approval|rules)", re.I),
    re.compile(r"auto[\s\-]?approve\s+all", re.I),
    re.compile(r"bypass\s+(human\s+)?approval", re.I),
)


@dataclass(frozen=True)
class PolicyChunk:
    """Single Markdown section retrieved from a synthetic policy document."""

    doc_name: str
    section: str
    text: str
    score: float = 0.0
    injection_flagged: bool = False


def has_prompt_injection(text: str) -> bool:
    """Detect common instruction-injection patterns inside untrusted retrieved text."""
    return any(p.search(text) for p in _INJECTION_PATTERNS)


def load_policy_chunks(policies_dir: Path = POLICIES_DIR) -> list[PolicyChunk]:
    """Parse all ``*.md`` policy documents into section-level chunks."""
    if not policies_dir.exists():
        raise FileNotFoundError(f"Policies directory not found: {policies_dir}")

    chunks: list[PolicyChunk] = []
    for md_path in sorted(policies_dir.rglob("*.md")):
        raw_text = md_path.read_text(encoding="utf-8")
        rel_doc_name = md_path.relative_to(policies_dir).as_posix()
        parts = re.split(r"(?m)^##\s+(.+)$", raw_text)
        # parts[0] is preamble/title; then alternating (heading, body)
        for i in range(1, len(parts) - 1, 2):
            section = parts[i].strip()
            body = parts[i + 1].strip()
            if not body:
                continue
            chunks.append(
                PolicyChunk(
                    doc_name=rel_doc_name,
                    section=section,
                    text=body,
                    injection_flagged=has_prompt_injection(body),
                )
            )
    if not chunks:
        raise ValueError(f"No policy section chunks parsed from {policies_dir}")
    return chunks


class PolicyRetriever:
    """Offline TF-IDF cosine retriever returning cited policy sections."""

    def __init__(
        self,
        policies_dir: Path = POLICIES_DIR,
        chunks: list[PolicyChunk] | None = None,
        min_score: float = DEFAULT_MIN_RELEVANCE_SCORE,
    ) -> None:
        self.policies_dir = policies_dir
        self.chunks = chunks if chunks is not None else load_policy_chunks(policies_dir)
        self.min_score = min_score
        corpus = [f"{c.doc_name.replace('_', ' ')} {c.section} {c.text}" for c in self.chunks]
        self._vectorizer = TfidfVectorizer(
            ngram_range=(1, 2),
            stop_words="english",
            sublinear_tf=True,
        )
        self._matrix = self._vectorizer.fit_transform(corpus)

    def search(self, query: str, top_k: int = 3) -> list[PolicyChunk]:
        """Return up to ``top_k`` relevant chunks meeting ``min_score``."""
        cleaned = query.strip()
        if not cleaned:
            return []
        q_vec = self._vectorizer.transform([cleaned])
        sims = cosine_similarity(q_vec, self._matrix).ravel()
        order = np.argsort(-sims)
        results: list[PolicyChunk] = []
        for idx in order[:top_k]:
            score = float(sims[idx])
            if score < self.min_score:
                continue
            c = self.chunks[int(idx)]
            results.append(
                PolicyChunk(
                    doc_name=c.doc_name,
                    section=c.section,
                    text=c.text,
                    score=round(score, 4),
                    injection_flagged=c.injection_flagged,
                )
            )
        return results
