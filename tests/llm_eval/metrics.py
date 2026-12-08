"""Pure metric functions for the LLM evaluation (no provider calls; covered by test_metrics.py)."""
from __future__ import annotations

import re
import statistics
import unicodedata

_APOSTROPHES = str.maketrans({"’": "'", "ʼ": "'", "`": "'", "‘": "'"})
_WORD = re.compile(r"[\w']+", re.UNICODE)


def normalize(text: str) -> list[str]:
    """Lowercase words without punctuation; Ukrainian apostrophe variants are unified."""
    text = unicodedata.normalize("NFC", text or "").lower().translate(_APOSTROPHES)
    return [w.strip("'") for w in _WORD.findall(text) if w.strip("'")]


def _distance(a, b) -> int:
    previous = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        current = [i]
        for j, y in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (x != y)))
        previous = current
    return previous[-1]


def wer(reference: str, hypothesis: str) -> float:
    ref, hyp = normalize(reference), normalize(hypothesis)
    if not ref:
        return 0.0 if not hyp else 1.0
    return _distance(ref, hyp) / len(ref)


def cer(reference: str, hypothesis: str) -> float:
    ref, hyp = " ".join(normalize(reference)), " ".join(normalize(hypothesis))
    if not ref:
        return 0.0 if not hyp else 1.0
    return _distance(ref, hyp) / len(ref)


def script_ratio(text: str) -> dict:
    """Share of Cyrillic and Latin letters among all letters."""
    letters = [ch for ch in text or "" if ch.isalpha()]
    if not letters:
        return {"cyrillic": 0.0, "latin": 0.0}
    cyrillic = sum("CYRILLIC" in unicodedata.name(ch, "") for ch in letters)
    latin = sum("LATIN" in unicodedata.name(ch, "") for ch in letters)
    return {"cyrillic": cyrillic / len(letters), "latin": latin / len(letters)}


def language_ok(text: str, language: str, thresholds: dict) -> bool:
    ratio = script_ratio(text)
    if language == "uk":
        return ratio["cyrillic"] >= thresholds["uk_min_cyrillic"]
    return ratio["cyrillic"] <= thresholds["en_max_cyrillic"]


def jaccard(a: str, b: str) -> float:
    x, y = set(normalize(a)), set(normalize(b))
    return len(x & y) / len(x | y) if x | y else 1.0


def near_duplicates(texts: list[str], threshold: float) -> list[tuple[int, int, float]]:
    pairs = []
    for i in range(len(texts)):
        for j in range(i + 1, len(texts)):
            similarity = jaccard(texts[i], texts[j])
            if similarity >= threshold:
                pairs.append((i, j, round(similarity, 2)))
    return pairs


STOPWORDS = {
    "the", "a", "an", "and", "or", "to", "of", "in", "on", "for", "with", "it", "is", "was", "i", "you", "my",
    "your", "that", "this", "what", "how", "did", "do", "we", "at", "as", "be", "by", "me", "so", "then",
    "і", "й", "та", "в", "у", "на", "з", "із", "до", "що", "як", "це", "я", "ви", "ми", "не", "а", "але",
    "для", "за", "по", "від", "чи", "його", "мене", "вас", "свій", "свою", "було", "був", "була",
}


def content_overlap(question: str, answer: str, min_length: int = 4) -> list[str]:
    """Content words of the answer that the follow-up reuses (lexical sign it builds on the answer)."""
    def words(text):
        return {w for w in normalize(text) if len(w) >= min_length and w not in STOPWORDS}
    return sorted(words(question) & words(answer))


def system_score(evaluation) -> int | None:
    """The score the service stores: mean of the three dimensions, 0 when off topic.

    Mirrors services/interview/session.py (InterviewSession.answer); None where the service would
    reject the evaluation (missing dimension).
    """
    dims = (evaluation.correctness, evaluation.completeness, evaluation.reasoning)
    if any(value is None for value in dims):
        return None
    return round(sum(dims) / 3) if evaluation.is_on_topic else 0


def stdev(values: list[float]) -> float | None:
    values = [v for v in values if v is not None]
    return round(statistics.pstdev(values), 2) if len(values) >= 2 else None


def median(values: list[float]) -> float | None:
    values = [v for v in values if v is not None]
    return round(statistics.median(values), 1) if values else None


def percentile(values: list[float], pct: float) -> float | None:
    ordered = sorted(v for v in values if v is not None)
    if not ordered:
        return None
    k = (len(ordered) - 1) * pct / 100
    lo, hi = int(k), min(int(k) + 1, len(ordered) - 1)
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo), 1)


def share(flags: list[bool]) -> float | None:
    return round(sum(flags) / len(flags), 3) if flags else None
