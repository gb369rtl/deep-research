"""Statistics for the scores: agreement between raters, and intervals that respect clustering."""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Callable, Sequence


def cohen_kappa(a: Sequence[str], b: Sequence[str]) -> float | None:
    """Agreement between two raters beyond chance. 1 is perfect, 0 is chance level."""
    if len(a) != len(b) or not a:
        return None
    n = len(a)
    observed = sum(x == y for x, y in zip(a, b)) / n
    ca, cb = Counter(a), Counter(b)
    expected = sum(ca[k] * cb[k] for k in set(ca) | set(cb)) / (n * n)
    return 1.0 if expected == 1 else (observed - expected) / (1 - expected)


def confusion(truth: Sequence[str], predicted: Sequence[str], labels: Sequence[str]) -> dict[str, dict[str, int]]:
    table = {t: {p: 0 for p in labels} for t in labels}
    for t, p in zip(truth, predicted):
        table.setdefault(t, {q: 0 for q in labels})[p] = table.get(t, {}).get(p, 0) + 1
    return table


def bootstrap_ci(
    clusters: Sequence[Sequence[float]],
    statistic: Callable[[list[float]], float] | None = None,
    *,
    iterations: int = 2000,
    seed: int = 7,
    level: float = 0.95,
) -> tuple[float, float] | None:
    """Percentile bootstrap that resamples whole questions, not sentences.

    Sentences from one report are not independent, so resampling sentences
    would give intervals that are too narrow.
    """
    clusters = [list(c) for c in clusters if c]
    if not clusters:
        return None
    stat = statistic or (lambda xs: sum(xs) / len(xs))
    rng = random.Random(seed)
    values = []
    for _ in range(iterations):
        sample = [x for _ in clusters for x in rng.choice(clusters)]
        values.append(stat(sample))
    values.sort()
    lo = values[int((1 - level) / 2 * iterations)]
    hi = values[int((1 + level) / 2 * iterations) - 1]
    return lo, hi
