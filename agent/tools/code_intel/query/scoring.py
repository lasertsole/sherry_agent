"""Name tokenization and fuzzy scoring for symbol matching."""

from __future__ import annotations

import re

from ..indexer import levenshtein

_SPLIT_RE = re.compile(r"[^0-9a-zA-Z]+")
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_KIND_PRIORITY = {"function": 0, "method": 1, "class": 2, "variable": 3}


def _tokenize(text: str) -> list[str]:
    """Split a query into lowercased words, breaking camelCase boundaries."""
    tokens: list[str] = []
    for chunk in _SPLIT_RE.split(text):
        if not chunk:
            continue
        tokens.extend(_CAMEL_RE.split(chunk))
    return [token.lower() for token in tokens if len(token) >= 2]


def _score(name: str, query: str, tokens: list[str]) -> float:
    """Score a symbol name against a query on a 0..1 scale."""
    lowered = name.lower()
    needle = query.strip().lower()
    if needle and lowered == needle:
        return 1.0
    if needle and lowered.startswith(needle):
        return 0.9
    if needle and needle in lowered:
        return 0.75
    best = 0.0
    for token in tokens:
        if token == lowered:
            best = max(best, 0.8)
        elif lowered.startswith(token):
            best = max(best, 0.65)
        elif token in lowered:
            best = max(best, 0.55)
    if tokens:
        hits = sum(1 for token in tokens if token in lowered)
        if hits:
            best = max(best, 0.35 + 0.2 * (hits / len(tokens)))
    if needle and len(needle) >= 3:
        distance = levenshtein(lowered, needle)
        if distance <= 2:
            best = max(best, max(0.0, 1.0 - distance / max(len(needle), 1)))
    return best
