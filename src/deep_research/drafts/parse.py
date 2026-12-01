"""Reading a draft for "Check my draft": every sentence, and the citations it carries.

    parse_text(markdown_or_plain_text)       -> Draft
    parse_bytes(file_bytes, "memo.docx")     -> Draft   (Markdown, plain text, DOCX or PDF)

What counts as a citation:

- an inline link, `[the survey](https://...)`, or a reference-style one, `[the survey][2]`;
- an address written out, `https://...` or `<https://...>`, or a DOI (`doi:10.…` or `10.1234/…`);
- a footnote mark, `[^note]`, with its definition `[^note]: ... https://...`;
- a number in brackets, `[1]`, `[2, 3]`, `[1-3]`, a `<sup>2</sup>` or a superscript digit (²),
  resolved against the draft's reference list (lines under a heading such as References,
  Sources, Notes or Bibliography, or `[1] ...` / `[1]: ...` lines anywhere).

A mark after a sentence's full stop belongs to that sentence. A reference with no web
address is kept, with a note that it cannot be checked. Sentences that state a figure,
a date or a percentage, or report a finding ("according to", "a study found"), and cite
nothing are flagged as uncited facts; the rule is a heuristic, and says so where it is shown.

DOCX is read with the standard library (it is XML in a zip), with caps on what it unpacks
to; hyperlinks, footnotes and endnotes become the citations above. PDF is read with pypdf,
without layout: only addresses written out in its text are found.
"""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field
from xml.etree import ElementTree as ET

MAX_CHARS = 400_000  # characters of draft text read
MAX_UNPACKED = 25_000_000  # bytes a DOCX may unpack to
MAX_PARTS = 5_000  # files inside a DOCX
MAX_PDF_PAGES = 300

FORMATS = "Markdown, plain text, DOCX or PDF"


class DraftError(ValueError):
    """A draft that cannot be read; the message is a sentence for the person."""


@dataclass
class Citation:
    ref: str  # the mark as written: "[2]", "[^m]", "link", "address"
    url: str | None  # the address it points to; None when the reference has none
    label: str = ""  # the link's words or the reference's text
    note: str = ""  # why it cannot be checked, when it cannot


@dataclass
class Sentence:
    index: int
    block: int  # the paragraph (or list item, or table row) it is in
    text: str  # as shown: links as their words, marks and addresses taken out
    claim: str  # the same, tidied: what is checked against the source
    citations: list[Citation] = field(default_factory=list)
    quotes: list[str] = field(default_factory=list)  # words it puts in quotation marks, checked exactly
    uncited_fact: bool = False  # states a figure or reports a finding, and cites nothing
    heading: str = ""  # the heading it falls under


@dataclass
class Draft:
    title: str
    format: str  # markdown, text, docx, pdf
    sentences: list[Sentence]
    references: dict[str, Citation] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)  # what the reading could not do, in sentences
    chars: int = 0

    @property
    def sources(self) -> list[str]:
        """Every cited address, once, in the order the draft first cites it."""
        return list(dict.fromkeys(c.url for s in self.sentences for c in s.citations if c.url))

    @property
    def cited(self) -> list[Sentence]:
        return [s for s in self.sentences if s.citations]


# ---- addresses ------------------------------------------------------------------------------

_URL = re.compile(r"https?://[^\s<>\"'\[\]{}|\\^`]+", re.I)
_DOI = re.compile(r"(?:\bdoi:\s*|\bhttps?://(?:dx\.)?doi\.org/|(?<![\w/.]))(10\.\d{4,9}/[^\s<>\"'\[\]{}]+)", re.I)
_TRAIL = ".,;:!?'\"”’»"


def clean_url(url: str) -> str:
    """An address without the punctuation that ends the sentence around it, or an unbalanced closing bracket."""
    url = url.strip()
    while url and url[-1] in _TRAIL + ")":
        if url[-1] == ")" and url.count("(") >= url.count(")"):
            break
        url = url[:-1]
    return url


def first_address(text: str) -> str | None:
    """The first web address in a reference's text: a written-out address, else a DOI as https://doi.org/..."""
    m = _URL.search(text)
    if m:
        return clean_url(m.group(0))
    d = _DOI.search(text)
    if d:
        return "https://doi.org/" + clean_url(d.group(1))
    return None


# ---- the reference list ---------------------------------------------------------------------

_REF_HEADING = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:\*\*)?(references|sources|notes|bibliography|works cited|citations|footnotes|endnotes|"
    r"further reading|literature cited|reference list)(?:\*\*)?\s*:?\s*$",
    re.I,
)
_FOOTNOTE_DEF = re.compile(r"^\s*\[\^([^\]\s]+)\]:\s*(.*)$")
_LINK_DEF = re.compile(r"^\s*\[([^\]^][^\]]*)\]:\s*<?(\S+?)>?(?:\s+[\"'(].*)?$")
_NUMBERED = re.compile(r"^\s*(?:\[(\d{1,3})\]|(\d{1,3})[.)]|\^(\d{1,3}))\s+(.+)$")
_HEADING = re.compile(r"^\s*#{1,6}\s+(.*?)\s*#*\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")


def _reference(key: str, text: str, ref: str) -> Citation:
    url = first_address(text)
    label = " ".join(_MD_LINK.sub(lambda m: m.group(1), text).split())[:300]
    note = "" if url else f"Reference {ref} has no web address, so it cannot be checked."
    return Citation(ref, url, label, note)


# ---- inline marks ---------------------------------------------------------------------------

_MD_LINK = re.compile(r"\[([^\[\]]*)\]\(\s*<?(https?://[^)\s>]+|10\.\d{4,9}/[^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)", re.I)
_REF_LINK = re.compile(r"\[([^\[\]]+)\]\[([^\[\]]*)\]")
_AUTOLINK = re.compile(r"<(https?://[^>\s]+)>", re.I)
_FOOTNOTE = re.compile(r"\[\^([^\]\s]+)\]")
_BRACKETS = re.compile(r"\[(\d{1,3}(?:\s*[-–—,;]\s*\d{1,3})*)\](?![(:])")
_SUP = re.compile(r"<sup>\s*(\d{1,3}(?:\s*[-–,]\s*\d{1,3})*)\s*</sup>", re.I)
_SUPERSCRIPT = re.compile(r"(?<=[\w.,;:)\]”\"’'])([⁰¹²³⁴⁵⁶⁷⁸⁹]+(?:[⁻,][⁰¹²³⁴⁵⁶⁷⁸⁹]+)*)")
_SUP_DIGITS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻", "0123456789-")
_TOKEN = re.compile(r"\x00(\d+)\x00")
_QUOTE = re.compile(r"[“\"]([^”\"]{12,400})[”\"]")

_ABBREV = {
    "e.g", "i.e", "etc", "vs", "cf", "al", "approx", "ca", "dr", "mr", "mrs", "ms", "prof", "st", "no", "nos", "fig", "figs",
    "vol", "pp", "p", "inc", "ltd", "co", "corp", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov",
    "dec", "u.s", "u.k", "u.n", "e.u", "jr", "sr", "gov", "dept", "est", "op", "ed", "eds", "rev",
}
_SPLIT = re.compile(r"[.!?…]+[\"”’)\]]*(?=\s+|\x00)")
_REPORTING = re.compile(
    r"\b(according to|found that|finds that|find that|reported|reports that|study|studies|survey|surveys|data show|data shows|"
    r"research shows|evidence shows|estimated|estimates|percent|per cent|million|billion|thousand)\b",
    re.I,
)
_FIGURE = re.compile(r"\d|%|\$|€|£")


@dataclass
class _Mark:
    kind: str  # link (shown as its words) or mark (taken out of the text)
    shown: str
    citations: list[Citation]


def _numbers(spec: str) -> list[str]:
    """ "1-3, 5" -> ["1", "2", "3", "5"] (a range of at most 20)."""
    out: list[str] = []
    for part in re.split(r"\s*[,;]\s*", spec.strip()):
        bounds = re.split(r"\s*[-–—]\s*", part)
        if len(bounds) == 2 and bounds[0].isdigit() and bounds[1].isdigit() and 0 < int(bounds[1]) - int(bounds[0]) <= 20:
            out += [str(n) for n in range(int(bounds[0]), int(bounds[1]) + 1)]
        elif part.isdigit():
            out.append(str(int(part)))
    return out


class _Inline:
    """Replaces every citation in a block's text with a numbered token, remembering what each one cites."""

    def __init__(self, refs: dict[str, Citation], link_defs: dict[str, str], numbered: bool):
        self.refs, self.link_defs, self.numbered = refs, link_defs, numbered
        self.marks: list[_Mark] = []

    def _token(self, kind: str, shown: str, citations: list[Citation]) -> str:
        self.marks.append(_Mark(kind, shown, citations))
        return f"\x00{len(self.marks) - 1}\x00"

    def _numbered(self, spec: str, shown: str) -> str | None:
        nums = _numbers(spec)
        if not nums or not self.numbered:
            return None
        cites = []
        for n in nums:
            ref = self.refs.get(n)
            cites.append(Citation(f"[{n}]", ref.url, ref.label, ref.note) if ref else Citation(f"[{n}]", None, "", f"Reference [{n}] is not in the draft's reference list."))
        return self._token("mark", shown, cites)

    def __call__(self, text: str) -> str:
        def link(m: re.Match) -> str:
            url = m.group(2)
            url = "https://doi.org/" + url if url.startswith("10.") else clean_url(url)
            return self._token("link", m.group(1), [Citation("link", url, m.group(1).strip())])

        def ref_link(m: re.Match) -> str:
            key = (m.group(2) or m.group(1)).strip().lower()
            url = self.link_defs.get(key)
            if not url and key in self.refs:
                url = self.refs[key].url
            if not url:
                return m.group(0)
            return self._token("link", m.group(1), [Citation(f"[{key}]", url, m.group(1).strip())])

        def footnote(m: re.Match) -> str:
            key = m.group(1)
            ref = self.refs.get(f"^{key}")
            cite = Citation(f"[^{key}]", ref.url, ref.label, ref.note) if ref else Citation(f"[^{key}]", None, "", f"Footnote {key} has no text in the draft.")
            return self._token("mark", "", [cite])

        def address(m: re.Match) -> str:
            raw = m.group(0)
            url = clean_url(raw)
            return self._token("mark", "", [Citation("address", url, url)]) + raw[len(url):]

        def doi(m: re.Match) -> str:
            url = "https://doi.org/" + clean_url(m.group(1))
            return self._token("mark", "", [Citation("address", url, url)]) + m.group(0)[len(m.group(0).rstrip(_TRAIL)):]

        def bracketed(m: re.Match) -> str:
            # "([the survey](https://...))": a citation in brackets, not part of the sentence's wording.
            marks = [self.marks[int(t)] for t in _TOKEN.findall(link_tokens(m.group(1)))]
            return self._token("mark", "", [c for mk in marks for c in mk.citations])

        def link_tokens(inner: str) -> str:
            return _MD_LINK.sub(link, inner)

        text = re.sub(r"\(\s*((?:" + _MD_LINK.pattern + r"[\s,;]*)+)\)", bracketed, text)
        text = _MD_LINK.sub(link, text)
        text = _REF_LINK.sub(ref_link, text)
        text = _AUTOLINK.sub(lambda m: self._token("mark", "", [Citation("address", clean_url(m.group(1)), m.group(1))]), text)
        text = _FOOTNOTE.sub(footnote, text)
        text = _SUP.sub(lambda m: self._numbered(m.group(1), m.group(0)) or m.group(0), text)
        text = _BRACKETS.sub(lambda m: self._numbered(m.group(1), m.group(0)) or m.group(0), text)
        text = _SUPERSCRIPT.sub(lambda m: self._numbered(m.group(1).translate(_SUP_DIGITS), m.group(0)) or m.group(0), text)
        text = _URL.sub(address, text)
        text = re.sub(r"(?:\bdoi:\s*)(10\.\d{4,9}/[^\s<>\"'\[\]{}]+)", doi, text, flags=re.I)
        return text


def _sentences(text: str) -> list[str]:
    """Split at sentence ends, not after an abbreviation or an initial; tokens after a full stop stay with the sentence before."""
    pieces, start = [], 0
    for m in _SPLIT.finditer(text):
        end = m.end()
        before = text[start:m.start()].rsplit(None, 1)
        word = before[-1].lower().strip("(\"“") if before else ""
        if m.group(0).startswith(".") and (word in _ABBREV or re.fullmatch(r"[a-z]", word) or re.fullmatch(r"(?:[a-z]\.)+[a-z]", word)):
            continue
        # Marks right after the stop belong to this sentence.
        rest = re.match(r"(?:\s*\x00\d+\x00)+", text[end:])
        if rest:
            end += rest.end()
        following = text[end:].lstrip()
        if following and not (following[0].isupper() or following[0].isdigit() or following[0] in "\"“(['\x00"):
            continue
        pieces.append(text[start:end])
        start = end
    pieces.append(text[start:])
    return [p.strip() for p in pieces if p.strip()]


def _tidy(text: str) -> str:
    text = re.sub(r"\(\s*[,;]?\s*\)", "", text)  # brackets left empty by a removed address
    text = re.sub(r"\s+([.,;:!?])", r"\1", text)
    text = re.sub(r"\s{2,}", " ", text)
    text = re.sub(r"[,;:]\s*([.!?])$", r"\1", text.strip())
    return text.strip()


def _strip_markup(line: str) -> str:
    line = re.sub(r"^\s*(?:>\s*)+", "", line)
    line = re.sub(r"^\s*(?:[-*+]|\d{1,3}[.)])\s+", "", line)
    line = line.replace("**", "").replace("__", "")
    line = re.sub(r"`([^`]*)`", r"\1", line)
    if line.strip().startswith("|"):
        line = " · ".join(c.strip() for c in line.strip().strip("|").split("|"))
    return line


def _blocks(lines: list[str]) -> list[tuple[str, bool]]:
    """(text, is_heading) for each paragraph, list item, table row or heading."""
    blocks: list[tuple[str, bool]] = []
    current: list[str] = []

    def flush() -> None:
        if current:
            blocks.append((" ".join(s.strip() for s in current), False))
            current.clear()

    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            flush()
            continue
        if re.fullmatch(r"\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?", stripped) or re.fullmatch(r"[-=*_]{3,}", stripped):
            if re.fullmatch(r"=+|-+", stripped) and current and len(current) == 1:  # a setext heading underline
                blocks.append((current.pop().strip(), True))
            else:
                flush()
            continue
        heading = _HEADING.match(line)
        if heading:
            flush()
            blocks.append((heading.group(1), True))
            continue
        if re.match(r"^\s*(?:[-*+]|\d{1,3}[.)])\s+", line) or stripped.startswith("|"):
            flush()
            current.append(_strip_markup(line))
            flush()
            continue
        current.append(_strip_markup(line))
    flush()
    return blocks


def _is_fact(claim: str) -> bool:
    words = claim.split()
    if len(words) < 5 or claim.rstrip().endswith("?"):
        return False
    return bool(_FIGURE.search(claim) or _REPORTING.search(claim))


def parse_text(text: str, *, format: str = "markdown", title: str = "") -> Draft:
    """Read a draft in Markdown or plain text (plain text is read as Markdown with no markup)."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace(" ", " ")
    text = re.sub(r"[​‌‍﻿]", "", text)
    notes: list[str] = []
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS]
        notes.append(f"The draft is longer than {MAX_CHARS:,} characters; only the first {MAX_CHARS:,} were read.")
    if not text.strip():
        raise DraftError("The draft has no text to check.")
    lines = text.split("\n")

    refs: dict[str, Citation] = {}
    link_defs: dict[str, str] = {}
    body: list[str] = []
    in_refs = False
    fenced = False
    last_ref: str | None = None
    for line in lines:
        if _FENCE.match(line):
            fenced = not fenced
            body.append("")
            continue
        if fenced:
            body.append("")
            continue
        fn = _FOOTNOTE_DEF.match(line)
        if fn:
            refs[f"^{fn.group(1)}"] = _reference(f"^{fn.group(1)}", fn.group(2), f"[^{fn.group(1)}]")
            last_ref = f"^{fn.group(1)}"
            body.append("")
            continue
        if last_ref and line.startswith(("    ", "\t")) and line.strip():  # a definition's continuation
            prev = refs[last_ref]
            refs[last_ref] = _reference(last_ref, f"{prev.label} {line.strip()}", prev.ref)
            body.append("")
            continue
        last_ref = None
        if _REF_HEADING.match(line):
            in_refs = True
            body.append("")
            continue
        if in_refs and _HEADING.match(line):
            in_refs = False
        numbered = _NUMBERED.match(line)
        if numbered and (in_refs or (line.lstrip().startswith("[") and first_address(numbered.group(4)))):
            n = str(int(numbered.group(1) or numbered.group(2) or numbered.group(3)))
            refs[n] = _reference(n, numbered.group(4), f"[{n}]")
            last_ref = n
            body.append("")
            continue
        link_def = _LINK_DEF.match(line)
        if link_def and first_address(link_def.group(2)):
            key = link_def.group(1).strip().lower()
            url = first_address(link_def.group(2))
            link_defs[key] = url  # type: ignore[assignment]
            if key.isdigit():
                refs[str(int(key))] = Citation(f"[{int(key)}]", url, url)
            body.append("")
            continue
        if in_refs and line.strip():
            continue  # unnumbered lines in a reference list are not claims
        body.append(line)

    inline = _Inline(refs, link_defs, numbered=any(k.isdigit() for k in refs))
    sentences: list[Sentence] = []
    heading = ""
    found_title = title
    for b, (block, is_heading) in enumerate(_blocks(body)):
        if is_heading:
            heading = _tidy(_MD_LINK.sub(lambda m: m.group(1), block))
            found_title = found_title or heading
            continue
        tokenized = inline(block)
        for piece in _sentences(tokenized):
            cites: list[Citation] = []
            for m in _TOKEN.finditer(piece):
                cites += inline.marks[int(m.group(1))].citations
            shown = _TOKEN.sub(lambda m: inline.marks[int(m.group(1))].shown if inline.marks[int(m.group(1))].kind == "link" else "", piece)
            claim = _tidy(shown)
            if not re.search(r"[A-Za-z]{2}", claim):
                continue
            unique: list[Citation] = []
            seen: set[tuple[str | None, str]] = set()
            for c in cites:
                key = (c.url, c.ref if c.url is None else "")
                if key not in seen:
                    seen.add(key)
                    unique.append(c)
            quotes = [q.strip() for q in _QUOTE.findall(claim) if len(q.split()) >= 3]
            sentences.append(Sentence(
                len(sentences), b, claim, claim, unique, quotes, uncited_fact=not unique and _is_fact(claim), heading=heading,
            ))
    if not sentences:
        raise DraftError("The draft has no sentences to check: only headings, references or addresses.")
    return Draft(found_title[:200], format, sentences, refs, notes, len(text))


# ---- files ------------------------------------------------------------------------------------

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"


def _read_part(z: zipfile.ZipFile, name: str) -> bytes | None:
    try:
        info = z.getinfo(name)
    except KeyError:
        return None
    with z.open(info) as f:
        data = f.read(MAX_UNPACKED + 1)
    if len(data) > MAX_UNPACKED:
        raise DraftError(f"This DOCX is too large when unpacked (over {MAX_UNPACKED // 1_000_000} MB).")
    return data


def _xml(data: bytes, what: str) -> ET.Element:
    if b"<!DOCTYPE" in data[:2000] or b"<!ENTITY" in data[:4000]:
        raise DraftError(f"This DOCX's {what} declares entities, which are not read.")
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise DraftError(f"This DOCX's {what} could not be read ({exc}).") from None


class _DocxText:
    """A WordprocessingML paragraph as Markdown-like text: hyperlinks as [words](address), note marks as [^fn2]."""

    def __init__(self, links: dict[str, str]):
        self.links = links

    def _runs(self, el: ET.Element, out: list[tuple]) -> None:
        for child in el:
            tag = child.tag
            if tag == W + "r":
                for part in child:
                    if part.tag == W + "t":
                        out.append(("text", part.text or ""))
                    elif part.tag in (W + "tab",):
                        out.append(("text", " "))
                    elif part.tag in (W + "br", W + "cr"):
                        out.append(("text", " "))
                    elif part.tag == W + "footnoteReference":
                        out.append(("text", f"[^fn{part.get(W + 'id')}]"))
                    elif part.tag == W + "endnoteReference":
                        out.append(("text", f"[^en{part.get(W + 'id')}]"))
                    elif part.tag == W + "fldChar":
                        out.append(("fld", part.get(W + "fldCharType")))
                    elif part.tag == W + "instrText":
                        out.append(("instr", part.text or ""))
            elif tag == W + "hyperlink":
                inner: list[tuple] = []
                self._runs(child, inner)
                words = "".join(t[1] for t in inner if t[0] == "text")
                url = self.links.get(child.get(R + "id") or "")
                out.append(("text", f"[{words}]({url})" if url and words.strip() else words))
            elif tag == W + "fldSimple":
                inner = []
                self._runs(child, inner)
                words = "".join(t[1] for t in inner if t[0] == "text")
                m = re.search(r'HYPERLINK\s+"([^"]+)"', child.get(W + "instr") or "")
                out.append(("text", f"[{words}]({m.group(1)})" if m and m.group(1).startswith("http") and words.strip() else words))
            elif tag == W + "del":
                continue
            elif tag in (W + "ins", W + "smartTag", W + "customXml", W + "sdt", W + "sdtContent"):
                self._runs(child, out)

    def paragraph(self, p: ET.Element) -> str:
        parts: list[tuple] = []
        self._runs(p, parts)
        # Complex fields: { HYPERLINK "address" } followed by the words shown.
        text, stack = [], []  # stack of [instruction, shown words]
        for kind, value in parts:
            if kind == "fld" and value == "begin":
                stack.append(["", [], False])
            elif kind == "instr" and stack:
                stack[-1][0] += value
            elif kind == "fld" and value == "separate" and stack:
                stack[-1][2] = True
            elif kind == "fld" and value == "end" and stack:
                instr, words, _ = stack.pop()
                shown = "".join(words)
                m = re.search(r'HYPERLINK\s+"([^"]+)"', instr)
                piece = f"[{shown}]({m.group(1)})" if m and m.group(1).startswith("http") and shown.strip() else shown
                (stack[-1][1] if stack else text).append(piece)
            elif kind == "text":
                if stack and stack[-1][2]:
                    stack[-1][1].append(value)
                elif not stack:
                    text.append(value)
        return "".join(text)


def _docx(data: bytes) -> tuple[str, str]:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        infos = z.infolist()
    except (zipfile.BadZipFile, OSError, ValueError):
        raise DraftError("This file is not a DOCX document that can be read (it is not a valid zip).") from None
    if len(infos) > MAX_PARTS:
        raise DraftError("This DOCX has too many parts to read.")
    if sum(i.file_size for i in infos) > MAX_UNPACKED:
        raise DraftError(f"This DOCX is too large when unpacked (over {MAX_UNPACKED // 1_000_000} MB).")
    document = _read_part(z, "word/document.xml")
    if document is None:
        raise DraftError("This DOCX has no document body (word/document.xml).")
    links: dict[str, str] = {}
    rels = _read_part(z, "word/_rels/document.xml.rels")
    if rels:
        for rel in _xml(rels, "relationships").iter(PKG_REL + "Relationship"):
            target = rel.get("Target") or ""
            if rel.get("Type", "").endswith("/hyperlink") and target.startswith(("http://", "https://")):
                links[rel.get("Id") or ""] = target
    reader = _DocxText(links)
    root = _xml(document, "document body")
    body = root.find(W + "body")
    out: list[str] = []
    title = ""

    def walk(el: ET.Element) -> None:
        nonlocal title
        for child in el:
            if child.tag == W + "p":
                style = child.find(f"{W}pPr/{W}pStyle")
                style_name = (style.get(W + "val") if style is not None else "") or ""
                text = reader.paragraph(child).strip()
                if not text:
                    continue
                if style_name == "Title" or style_name.lower().startswith("heading"):
                    title = title or text
                    out.append(f"# {text}")
                elif child.find(f"{W}pPr/{W}numPr") is not None:
                    out.append(f"- {text}")
                else:
                    out.append(text)
            elif child.tag == W + "tbl":
                for row in child.iter(W + "tr"):
                    cells = [" ".join(reader.paragraph(p).strip() for p in tc.iter(W + "p")).strip() for tc in row.iter(W + "tc")]
                    if any(cells):
                        out.append("| " + " | ".join(cells) + " |")
            elif child.tag in (W + "sdt", W + "sdtContent", W + "customXml"):
                walk(child)

    if body is not None:
        walk(body)
    for part, prefix in (("word/footnotes.xml", "fn"), ("word/endnotes.xml", "en")):
        data_part = _read_part(z, part)
        if not data_part:
            continue
        notes_root = _xml(data_part, part.split("/")[1])
        tag = W + ("footnote" if prefix == "fn" else "endnote")
        for note in notes_root.iter(tag):
            if note.get(W + "type") in ("separator", "continuationSeparator", "continuationNotice"):
                continue
            words = " ".join(reader.paragraph(p).strip() for p in note.iter(W + "p")).strip()
            words = _MD_LINK.sub(lambda m: f"{m.group(1)} {m.group(2)}", words)
            if words:
                out.append(f"[^{prefix}{note.get(W + 'id')}]: {words}")
    return "\n\n".join(out), title


def _pdf(data: bytes) -> tuple[str, list[str]]:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise DraftError("This PDF is encrypted and cannot be read.")
        pages = reader.pages[:MAX_PDF_PAGES]
        texts = [(page.extract_text() or "") for page in pages]
        annotated = 0
        for page in pages:
            for annot in page.get("/Annots") or []:
                try:
                    action = annot.get_object().get("/A") or {}
                    if action.get("/URI"):
                        annotated += 1
                except Exception:  # a broken annotation does not stop the reading
                    continue
    except DraftError:
        raise
    except Exception as exc:  # malformed PDFs raise many kinds of errors
        raise DraftError(f"This PDF could not be read ({type(exc).__name__}).") from None
    notes = []
    if len(reader.pages) > MAX_PDF_PAGES:
        notes.append(f"Only the first {MAX_PDF_PAGES} pages of the PDF were read.")
    if annotated:
        notes.append(f"The PDF has {annotated} links attached to words; only addresses written out in its text are found and checked.")
    notes.append("PDF text is read without its layout, so a sentence may be split or joined wrongly.")
    lines: list[str] = []
    for text in texts:
        for line in text.split("\n"):
            s = line.rstrip()
            if lines and lines[-1] and s and not _NUMBERED.match(s) and not _REF_HEADING.match(s):
                if lines[-1].endswith("-") and s[:1].islower():
                    lines[-1] = lines[-1][:-1] + s.lstrip()
                    continue
                if not re.search(r"[.!?:]$", lines[-1]) or re.search(r"https?://\S*$", lines[-1]) and not lines[-1].endswith("."):
                    joiner = "" if re.search(r"https?://\S*[/\-_.]$", lines[-1]) else " "
                    lines[-1] = lines[-1] + joiner + s.lstrip()
                    continue
            lines.append(s)
        lines.append("")
    return "\n".join(lines), notes


def parse_bytes(data: bytes, filename: str = "") -> Draft:
    """Read an uploaded draft: Markdown or plain text (UTF-8), DOCX or PDF, by its content and name."""
    name = filename.lower()
    if data[:5] == b"%PDF-" or name.endswith(".pdf"):
        text, notes = _pdf(data)
        draft = parse_text(text, format="pdf")
        draft.notes = notes + draft.notes
        return draft
    if data[:4] == b"PK\x03\x04" or name.endswith(".docx"):
        text, title = _docx(data)
        return parse_text(text, format="docx", title=title)
    if b"\x00" in data[:4096] and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
        raise DraftError(f"This file is not a draft that can be read: send {FORMATS}.")
    for encoding in ("utf-8-sig", "utf-16"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise DraftError(f"This file is not UTF-8 text: send {FORMATS}.")
    return parse_text(text, format="text" if name.endswith((".txt", ".text")) else "markdown")
