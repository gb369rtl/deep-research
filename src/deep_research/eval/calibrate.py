"""How good is a checker? Run it over labelled pairs and compare with the labels.

The headline is binary: does the checker say "supported" exactly when the pair
is supported? Three-way agreement and the confusion matrix are reported too,
because "partial" is where checkers and people disagree most.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from typing import Any

from ..agents.checker import check_all
from ..llm import LLM
from .planted import Pair
from .stats import cohen_kappa, confusion

LABELS = ("supported", "partial", "unsupported")


def calibrate(llm_for: Callable[[str], LLM], pairs: list[Pair], workers: int = 8) -> dict[str, Any]:
    verdicts = check_all(llm_for, [(p.claim, p.passages) for p in pairs], workers=workers)
    truth = [p.label for p in pairs]
    predicted = [v.verdict for v in verdicts]
    binary_truth = ["supported" if t == "supported" else "not" for t in truth]
    binary_pred = ["supported" if p == "supported" else "not" for p in predicted]
    caught = [p for p, t in zip(binary_pred, binary_truth) if t == "not"]
    false_alarms = [p for p, t in zip(binary_pred, binary_truth) if t == "supported"]
    by_source: dict[str, Counter] = {}
    for pair, pred in zip(pairs, binary_pred):
        ok = (pred == "supported") == (pair.label == "supported")
        by_source.setdefault(pair.source, Counter())["right" if ok else "wrong"] += 1
    costs = [v.usage.cost_usd for v in verdicts]
    return {
        "pairs": len(pairs),
        "binary_accuracy": sum(a == b for a, b in zip(binary_truth, binary_pred)) / len(pairs) if pairs else None,
        "three_way_accuracy": sum(a == b for a, b in zip(truth, predicted)) / len(pairs) if pairs else None,
        "kappa_three_way": cohen_kappa(truth, predicted),
        "unsupported_caught": (caught.count("not") / len(caught)) if caught else None,
        "supported_wrongly_rejected": (false_alarms.count("not") / len(false_alarms)) if false_alarms else None,
        "confusion": confusion(truth, predicted, LABELS),
        "by_source": {k: dict(v) for k, v in by_source.items()},
        "quotes_found": sum(v.quote_found for v in verdicts if v.verdict == "supported"),
        "cost_usd": None if any(c is None for c in costs) else sum(costs),
    }
