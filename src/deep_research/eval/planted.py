"""Sentence-passage pairs with labels known by construction, for calibrating the checker.

From real stored passages: a sentence copied from the passage is supported; the
same sentence with a number changed, or a negation added, is unsupported; a
sentence from a different page is unsupported. These complement the pairs a
person labels by hand, which also cover partial support and paraphrase.
"""

from __future__ import annotations

import json
import random
import re
from dataclasses import asdict, dataclass
from pathlib import Path

_SENTENCE = re.compile(r"(?<=[.!?])\s+")
_NUMBER = re.compile(r"\b\d[\d,.]*\b")
_NEGATABLE = re.compile(r"\b(is|are|was|were|has|have|had|can|will|did|does|do)\b")


@dataclass(frozen=True)
class Pair:
    claim: str
    passages: dict[int, str]
    label: str  # supported | partial | unsupported
    source: str  # how the label was made: copied, number_changed, negated, other_page, human

    def to_json(self) -> str:
        return json.dumps({**asdict(self), "passages": {str(k): v for k, v in self.passages.items()}})

    @classmethod
    def from_json(cls, line: str) -> Pair:
        d = json.loads(line)
        return cls(d["claim"], {int(k): v for k, v in d["passages"].items()}, d["label"], d["source"])


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE.split(text) if len(s.split()) >= 8 and not s.strip().endswith(":")]


def _change_number(sentence: str, rng: random.Random) -> str | None:
    numbers = _NUMBER.findall(sentence)
    if not numbers:
        return None
    target = rng.choice(numbers)
    digits = target.replace(",", "")
    try:
        value = float(digits)
    except ValueError:
        return None
    new = value * rng.choice([2, 3, 0.5]) + rng.choice([1, 7, 13])
    replacement = str(int(new)) if "." not in digits else f"{new:.1f}"
    return sentence.replace(target, replacement, 1) if replacement != target else None


def _negate(sentence: str) -> str | None:
    m = _NEGATABLE.search(sentence)
    if not m or re.search(r"\bnot\b|n't\b", sentence):
        return None
    return sentence[: m.end()] + " not" + sentence[m.end() :]


def make_pairs(passages: dict[int, dict], n: int = 100, seed: int = 11) -> list[Pair]:
    """`passages` maps id -> a row with at least text and page_id."""
    rng = random.Random(seed)
    ids = sorted(passages)
    pairs: list[Pair] = []
    attempts = 0
    while len(pairs) < n and attempts < n * 20 and ids:
        attempts += 1
        pid = rng.choice(ids)
        row = passages[pid]
        sents = _sentences(row["text"])
        if not sents:
            continue
        s = rng.choice(sents)
        kind = rng.choice(["copied", "copied", "number_changed", "negated", "other_page"])
        own = {pid: row["text"]}
        if kind == "copied":
            pairs.append(Pair(s, own, "supported", "copied"))
        elif kind == "number_changed" and (changed := _change_number(s, rng)):
            pairs.append(Pair(changed, own, "unsupported", "number_changed"))
        elif kind == "negated" and (neg := _negate(s)):
            pairs.append(Pair(neg, own, "unsupported", "negated"))
        elif kind == "other_page":
            others = [o for o in ids if passages[o]["page_id"] != row["page_id"]]
            if others:
                other = rng.choice(others)
                pairs.append(Pair(s, {other: passages[other]["text"]}, "unsupported", "other_page"))
    return pairs


def save(pairs: list[Pair], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(p.to_json() + "\n" for p in pairs), encoding="utf-8")


def load(path: Path) -> list[Pair]:
    return [Pair.from_json(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
