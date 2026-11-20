"""The human audit: a person reads a fifth of the cited sentences against their passages.

Export writes a CSV with the sentence, the passage text and an empty verdict
column, in random order and without the checker's or judge's verdicts, so the
reader is not anchored. Import compares the person's verdicts with the checker's
and the judge's and reports agreement and Cohen's kappa.
"""

from __future__ import annotations

import csv
import random
from pathlib import Path
from typing import Any

from .stats import cohen_kappa

FIELDS = ["item", "run_id", "sentence", "passages", "your_verdict (supported / partial / unsupported)"]


def export(rows: list[dict[str, Any]], path: Path, fraction: float = 0.2, seed: int = 5) -> list[dict[str, Any]]:
    """`rows`: {run_id, sentence, passages (text), checker, judge}. Returns the sampled rows with item numbers."""
    rng = random.Random(seed)
    k = max(1, round(len(rows) * fraction)) if rows else 0
    sample = rng.sample(rows, k)
    for i, r in enumerate(sample, start=1):
        r["item"] = i
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(FIELDS)
        for r in sample:
            w.writerow([r["item"], r["run_id"], r["sentence"], r["passages"], ""])
    return sample


def compare(sample: list[dict[str, Any]], filled: Path) -> dict[str, Any]:
    with filled.open(encoding="utf-8", newline="") as fh:
        human = {int(row["item"]): row[FIELDS[-1]].strip().lower() for row in csv.DictReader(fh) if row[FIELDS[-1]].strip()}
    rows = [r for r in sample if r["item"] in human]
    h = [human[r["item"]] for r in rows]
    c = [r["checker"] for r in rows]
    j = [r["judge"] for r in rows]
    agree = lambda a, b: sum(x == y for x, y in zip(a, b)) / len(a) if a else None  # noqa: E731
    return {
        "labelled": len(rows),
        "human_vs_checker": {"agreement": agree(h, c), "kappa": cohen_kappa(h, c)},
        "human_vs_judge": {"agreement": agree(h, j), "kappa": cohen_kappa(h, j)},
        "human_supported_share": h.count("supported") / len(h) if h else None,
    }
