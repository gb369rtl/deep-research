"""Finding a claim's words in a source: the deterministic step of "Check my draft", with no model.

Two checks, both by code:

- **Quoted words.** Words a sentence puts in quotation marks must appear in the
  source exactly (ignoring case, runs of whitespace, curly or straight quotes and
  dash styles; an ellipsis may stand for skipped words). This is a strong test:
  a quote that is not in the source is reported whatever a model says.
- **Word match.** Every passage of the source is split into sentences, and each
  window of one or two sentences is scored by the share of the claim's content
  words (numbers count double) it contains. The best window is the "closest
  words" shown to the reader. All the claim's figures present and at least 80% of
  its words in one window counts as "words found"; at least half, "partly found".
  This says where the claim's words are, not whether the source supports the
  claim: a model, or the reader, judges that.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

SUPPORTED_SHARE = 0.8
PARTIAL_SHARE = 0.5
STOP = frozenset(
    "a an and are as at be been being but by can could did do does for from had has have he her his i if in into is it its "
    "may might more most no not of on or our she should so than that the their them then there these they this those to "
    "was we were what when where which while who will with would you your also about over under after before between "
    "during per one since until both each such other only".split()
)
# Number words are figures: "thirty times" and "30 times" say the same, and a source that says neither does not support it.
NUMBER_WORDS = {
    w: str(n) for n, w in enumerate(
        "zero _ two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split()
    ) if w != "_"
} | {"thirty": "30", "forty": "40", "fifty": "50", "sixty": "60", "seventy": "70", "eighty": "80", "ninety": "90", "hundred": "100"}
_TOKEN = re.compile(r"\d+(?:[.,]\d+)*%?|[a-z][a-z'’-]*", re.I)
_SENTENCE = re.compile(r"\S.*?(?:[.!?]+[\"”’)]*(?=\s|$)|$)", re.S)
_DASH = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-", "‑": "-", " ": " "})


def _number(token: str) -> str:
    """1,240 -> 1240; 7.25 stays; 11% -> 11 (a figure is a figure however it is written)."""
    t = token.rstrip("%")
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", t):
        t = t.replace(",", "")
    return t.rstrip(".,")


def terms(text: str) -> list[str]:
    """Content words, lower-cased with a plural s taken off, and figures normalised."""
    out = []
    for raw in _TOKEN.findall(text.translate(_DASH).lower()):
        if raw[0].isdigit():
            out.append(_number(raw))
            continue
        word = raw.strip("'-")
        if word in NUMBER_WORDS:
            out.append(NUMBER_WORDS[word])
            continue
        if len(word) < 2 or word in STOP:
            continue
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        out.append(word)
    return out


def figures(text: str) -> list[str]:
    return [t for t in terms(text) if t[:1].isdigit()]


@dataclass
class Located:
    """Where a claim's words are in a source: the best window, and each quoted span."""

    passage_id: int | None = None
    start: int | None = None  # offsets of the highlighted words in that passage's text
    end: int | None = None
    share: float = 0.0  # share of the claim's words (figures double) in that window
    found: int = 0  # claim words found there
    total: int = 0  # claim words
    missing_figures: list[str] = field(default_factory=list)  # as the claim writes them: not in the matched words
    absent_figures: list[str] = field(default_factory=list)  # of those, the ones not anywhere in the source
    quotes: list[dict] = field(default_factory=list)  # {"quote", "found", "passage_id", "start", "end"}
    ranked: list[int] = field(default_factory=list)  # passage ids, best first

    @property
    def quoted(self) -> bool:
        return bool(self.quotes)


def _normal_map(text: str) -> tuple[str, list[int]]:
    """Text normalised for matching (lower case, one space, plain quotes and dashes), and each character's original offset."""
    out, where = [], []
    space = False
    for i, ch in enumerate(text.translate(_DASH)):
        if ch.isspace():
            if space or not out:
                continue
            out.append(" ")
            space = True
        else:
            out.append(ch.lower())
            space = False
        where.append(i)
    return "".join(out), where


def find_quote(quote: str, passages: dict[int, str]) -> tuple[int | None, int | None, int | None]:
    """The quote in one passage, ignoring case, spacing, quote and dash styles; an ellipsis may skip words. (passage, start, end)."""
    parts = [p for p in (_normal_map(x)[0].strip() for x in re.split(r"\s*(?:\.\.\.|…|\[\.\.\.\])\s*", quote)) if p]
    if not parts:
        return None, None, None
    for pid, text in passages.items():
        normed, where = _normal_map(text)
        at = normed.find(parts[0])
        while at >= 0:
            end = at + len(parts[0])
            ok = True
            for part in parts[1:]:
                nxt = normed.find(part, end)
                if nxt < 0:
                    ok = False
                    break
                end = nxt + len(part)
            if ok:
                return pid, where[at], where[end - 1] + 1
            at = normed.find(parts[0], at + 1)
    return None, None, None


MAX_WINDOW = 500  # characters a two-unit window may span


def _windows(text: str) -> list[tuple[int, int]]:
    """Sentences, and lines (a table row has no full stop), alone or two together when short enough."""
    spans: list[tuple[int, int]] = []
    at = 0
    for line in text.split("\n"):
        for m in _SENTENCE.finditer(line):
            if line[m.start():m.end()].strip():
                spans.append((at + m.start(), at + m.end()))
        at += len(line) + 1
    out = list(spans)
    out += [(a[0], b[1]) for a, b in zip(spans, spans[1:]) if b[1] - a[0] <= MAX_WINDOW]
    return out


def _score(claim_terms: list[str], window: set[str]) -> tuple[float, int]:
    weight = lambda t: 2 if t[:1].isdigit() else 1  # noqa: E731
    total = sum(weight(t) for t in claim_terms) or 1
    hit = [t for t in claim_terms if t in window]
    return sum(weight(t) for t in hit) / total, len(hit)


def locate(claim: str, quotes: list[str], passages: dict[int, str]) -> Located:
    """Where the claim's words (and its quoted words) are in these passages of one source."""
    found = Located()
    for q in quotes:
        pid, start, end = find_quote(q, passages)
        found.quotes.append({"quote": q, "found": pid is not None, "passage_id": pid, "start": start, "end": end})
    claim_terms = list(dict.fromkeys(terms(claim)))
    found.total = len(claim_terms)
    best = (-1.0, 0, None, None, None)
    per_passage: dict[int, float] = {}
    for pid, text in passages.items():
        for a, b in _windows(text):
            share, hit = _score(claim_terms, set(terms(text[a:b])))
            # A longer window must earn its length: prefer one sentence on a tie.
            if share > best[0] + 1e-9:
                best = (share, hit, pid, a, b)
            per_passage[pid] = max(per_passage.get(pid, 0.0), share)
    found.ranked = [pid for pid, _ in sorted(per_passage.items(), key=lambda kv: -kv[1])]
    if best[2] is not None:
        found.share, found.found, found.passage_id = round(max(best[0], 0.0), 3), best[1], best[2]
        text = passages[best[2]]
        a, b = best[3], best[4]
        while a < b and text[a].isspace():
            a += 1
        while b > a and text[b - 1].isspace():
            b -= 1
        found.start, found.end = a, b
        window_figures = set(figures(text[a:b]))
        source_figures = set(figures(" ".join(passages.values())))
        claimed = list(dict.fromkeys(_raw_figures(claim)))
        found.missing_figures = [f for f in claimed if _figure(f) not in window_figures]
        found.absent_figures = [f for f in found.missing_figures if _figure(f) not in source_figures]
    # A quote found takes the highlight: it is the exact evidence.
    hit = next((q for q in found.quotes if q["found"]), None)
    if hit:
        found.passage_id, found.start, found.end = hit["passage_id"], hit["start"], hit["end"]
    return found


def _raw_figures(text: str) -> list[str]:
    """The figures as the claim writes them: digits, or number words."""
    return [t.rstrip("%").rstrip(".,") for t in _TOKEN.findall(text) if t[:1].isdigit() or t.lower() in NUMBER_WORDS]


def _figure(raw: str) -> str:
    return NUMBER_WORDS.get(raw.lower()) or _number(raw)


def word_verdict(found: Located) -> tuple[str, str]:
    """supported, partial or not_found by the deterministic rules above, with the reason in a sentence."""
    if found.quotes:
        missing = [q["quote"] for q in found.quotes if not q["found"]]
        if missing:
            return "not_found", "The quoted words “" + "”, “".join(missing) + "” are not in the source."
        return "supported", "The quoted words are in the source, exactly."
    if found.passage_id is None or found.total == 0:
        return "not_found", "The source has no text to match the claim against."
    counted = f"{found.found} of its {found.total} words"
    if found.missing_figures:
        many = len(found.missing_figures) > 1
        figs = (", ".join(found.missing_figures[:-1]) + " and " + found.missing_figures[-1]) if many else found.missing_figures[0]
        noun, verb = ("figures", "are") if many else ("figure", "is")
        where = f"{verb} not in the source" if found.absent_figures == found.missing_figures else f"{verb} not where the claim's other words are in the source"
        if found.share >= PARTIAL_SHARE:
            return "partial", f"Most of its words were found together ({counted}), but the {noun} {figs} {where}."
        return "not_found", f"The {noun} {figs} {where}, and its other words were not found together ({counted})."
    if found.share >= SUPPORTED_SHARE:
        return "supported", f"Its words were found together in one place in the source ({counted})."
    if found.share >= PARTIAL_SHARE:
        return "partial", f"Some of its words were found together ({counted}); the rest are not there."
    return "not_found", f"Its words were not found together in the source (at best {counted})."
