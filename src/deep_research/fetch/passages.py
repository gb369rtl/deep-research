"""Split page text into passages of about 200 words, keeping each passage's character offsets.

Offsets let the reader highlight the exact words a sentence rests on, and they
stay valid because the page text is stored unchanged.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

TARGET_WORDS = 200
MAX_WORDS = 300

_PARAGRAPH = re.compile(r"\S(?:.*?\S)?(?=[ \t]*(?:\n\s*\n|\Z)|\s*\Z)", re.DOTALL)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])")


@dataclass(frozen=True)
class Passage:
    order: int
    start: int
    end: int
    text: str

    @property
    def words(self) -> int:
        return len(self.text.split())


def _spans(text: str) -> list[tuple[int, int]]:
    """Paragraph spans; a paragraph longer than MAX_WORDS is cut at sentence ends."""
    spans: list[tuple[int, int]] = []
    for m in _PARAGRAPH.finditer(text):
        start, end = m.start(), m.end()
        if len(text[start:end].split()) <= MAX_WORDS:
            spans.append((start, end))
            continue
        piece_start = start
        words = 0
        last_cut = start
        for s in _SENTENCE_END.finditer(text, start, end):
            words += len(text[last_cut : s.start()].split())
            last_cut = s.end()
            if words >= TARGET_WORDS:
                spans.append((piece_start, s.start()))
                piece_start, words = s.end(), 0
        spans.append((piece_start, end))
    return [s for s in spans if text[s[0] : s[1]].strip()]


def split_passages(text: str, target: int = TARGET_WORDS) -> list[Passage]:
    """Group paragraphs into passages of roughly `target` words, never splitting a sentence."""
    passages: list[Passage] = []
    group_start: int | None = None
    group_end = 0
    words = 0
    for start, end in _spans(text):
        n = len(text[start:end].split())
        if group_start is not None and words + n > target * 1.3 and words >= target * 0.5:
            passages.append(Passage(len(passages), group_start, group_end, text[group_start:group_end]))
            group_start, words = None, 0
        if group_start is None:
            group_start = start
        group_end = end
        words += n
    if group_start is not None:
        passages.append(Passage(len(passages), group_start, group_end, text[group_start:group_end]))
    return passages
