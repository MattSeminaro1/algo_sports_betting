"""Player-name normalization for matching across sources.

PrizePicks and sportsbooks disagree on punctuation, accents, suffixes, and
initials ("A.J. Puk" vs "AJ Puk", "Ronald Acuna Jr." vs "Ronald Acuna").
We normalize to a comparable key and expose a light fuzzy match for the
residual differences.
"""

from __future__ import annotations

import re
import unicodedata

_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}


def strip_accents(s: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)
    )


def normalize_name(name: str) -> str:
    """Lowercase, de-accent, drop punctuation and suffixes, collapse spaces."""
    if not name:
        return ""
    s = strip_accents(name).lower()
    s = s.replace(".", "").replace("'", "").replace("-", " ")
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    tokens = [t for t in s.split() if t and t not in _SUFFIXES]
    return " ".join(tokens)


def name_key(name: str) -> str:
    """A stricter key: 'first last' with any middle tokens dropped.

    Handles 'Michael A. Taylor' vs 'Michael Taylor' by keeping only the first
    and last token when there are 3+ tokens.
    """
    norm = normalize_name(name)
    tokens = norm.split()
    if len(tokens) >= 3:
        return f"{tokens[0]} {tokens[-1]}"
    return norm


def _bigrams(s: str) -> set[str]:
    s = s.replace(" ", "")
    return {s[i : i + 2] for i in range(len(s) - 1)}


def similarity(a: str, b: str) -> float:
    """Dice coefficient on character bigrams of normalized names (0..1)."""
    na, nb = normalize_name(a), normalize_name(b)
    if na == nb:
        return 1.0
    ba, bb = _bigrams(na), _bigrams(nb)
    if not ba or not bb:
        return 0.0
    return 2 * len(ba & bb) / (len(ba) + len(bb))


def best_match(target: str, candidates: dict[str, object], threshold: float = 0.82):
    """Find the candidate name most similar to target.

    candidates: {candidate_name: payload}. Returns (name, payload, score) or
    None. Tries exact key match first, then bigram similarity.
    """
    tkey = name_key(target)
    # Exact normalized-key hit.
    for cand, payload in candidates.items():
        if name_key(cand) == tkey:
            return cand, payload, 1.0
    # Fuzzy fallback.
    best = None
    for cand, payload in candidates.items():
        score = similarity(target, cand)
        if best is None or score > best[2]:
            best = (cand, payload, score)
    if best and best[2] >= threshold:
        return best
    return None


if __name__ == "__main__":
    assert normalize_name("Ronald Acuña Jr.") == "ronald acuna"
    assert normalize_name("A.J. Puk") == "aj puk"
    assert name_key("Michael A. Taylor") == "michael taylor"
    assert similarity("Shohei Ohtani", "Shohei Ohtani") == 1.0
    assert similarity("Aaron Judge", "Aaron Judge") == 1.0
    m = best_match("Ronald Acuna", {"Ronald Acuña Jr.": 1, "Aaron Judge": 2})
    assert m and m[0] == "Ronald Acuña Jr.", m
    print("names self-tests passed")
