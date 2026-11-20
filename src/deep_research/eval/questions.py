"""The question set: 20 public questions with known answers, and 20 written by the owner.

The public half comes from FRAMES (google/frames-benchmark): multi-hop questions
with a gold answer and the Wikipedia pages that hold it. Twenty are drawn with a
fixed seed, spread across FRAMES' reasoning types.
"""

from __future__ import annotations

import json
import random
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path

import httpx

ROWS_API = "https://datasets-server.huggingface.co/rows"


@dataclass(frozen=True)
class Question:
    id: str
    text: str
    gold_answer: str | None
    source: str  # frames | own
    gold_urls: list[str] = field(default_factory=list)
    reasoning: str = ""


def fetch_frames(client: httpx.Client | None = None) -> list[Question]:
    own = client is None
    client = client or httpx.Client(timeout=60.0)
    out: list[Question] = []
    try:
        offset = 0
        while True:
            data = client.get(ROWS_API, params={"dataset": "google/frames-benchmark", "config": "default", "split": "test", "offset": offset, "length": 100}).json()
            rows = data.get("rows", [])
            for r in rows:
                row = r["row"]
                urls = [v for k, v in row.items() if k.startswith("wikipedia_link") and v]
                out.append(Question(f"frames-{row['Unnamed: 0']}", row["Prompt"], row["Answer"], "frames", urls, row.get("reasoning_types") or ""))
            offset += len(rows)
            if not rows or offset >= data.get("num_rows_total", 0):
                return out
    finally:
        if own:
            client.close()


def sample_frames(questions: list[Question], n: int = 20, seed: int = 2026) -> list[Question]:
    """A fixed sample spread across reasoning types, so no one type dominates."""
    rng = random.Random(seed)
    by_type: dict[str, list[Question]] = defaultdict(list)
    for q in sorted(questions, key=lambda q: q.id):
        by_type[q.reasoning].append(q)
    for group in by_type.values():
        rng.shuffle(group)
    kinds = sorted(by_type)
    rng.shuffle(kinds)
    chosen: list[Question] = []
    i = 0
    while len(chosen) < n and any(by_type.values()):
        kind = kinds[i % len(kinds)]
        if by_type[kind]:
            chosen.append(by_type[kind].pop())
        i += 1
    return chosen


def save(questions: list[Question], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(asdict(q)) + "\n" for q in questions), encoding="utf-8")


def load(path: Path) -> list[Question]:
    return [Question(**json.loads(l)) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
