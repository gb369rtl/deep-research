"""A finished report taken away with its evidence: one HTML file, a Word file with footnotes, BibTeX, RIS and a CSV table of claims.

Every format is built from the run and the passages its report cites, the
same data the run page shows, so the numbers match the page and the Markdown
export: citations are numbered by first appearance. Each source carries the
time it was fetched (the access date), the SHA-256 of the page text the
passages were cut from, and its type, so a reader can check the check.

The single HTML file (`standalone_run_html`) is the run's own page with its
stylesheet and script inside and every cited passage in it: the margin and the
highlighted words work offline, and a Content-Security-Policy lets only that
script and style run. The Word file is written with the standard library (a
zip of XML parts): the report as paragraphs with a real footnote for each
citation holding the source's address, fetch time, hash and, where the check
found them, the words that support the sentence.

Text from pages or models is never run as anything: BibTeX specials are
escaped, RIS fields are single lines, and a CSV cell that a spreadsheet would
run as a formula is prefixed with an apostrophe.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from xml.sax.saxutils import escape as xml_escape

from . import labels
from .export import filename, number_citations, outcome, released_words, split_unconfirmed, unconfirmed_why
from .pages import STATUS_WORDS

STATIC = Path(__file__).resolve().parent / "web" / "static"
UPLOAD = "upload://"

# kind -> (file name stem and extension, media type)
FORMATS: dict[str, tuple[str, str]] = {
    "html": ("report.html", "text/html; charset=utf-8"),
    "docx": ("report.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    "bib": ("sources.bib", "application/x-bibtex; charset=utf-8"),
    "ris": ("sources.ris", "application/x-research-info-systems; charset=utf-8"),
    "csv": ("claims.csv", "text/csv; charset=utf-8"),
    "json": ("run.json", "application/json; charset=utf-8"),  # the whole run, to re-check it later (recheck.py) or to render it again (replay.py)
}


class ExportError(ValueError):
    """The run cannot be exported in this format yet; the message is a sentence for the person."""


def require_report(run: dict[str, Any]) -> dict[str, Any]:
    report = run.get("report")
    if report and run["status"] in ("done", "stopped"):
        return report
    if run["status"] in ("done", "stopped", "failed"):
        raise ExportError("This run ended without a report, so only its Markdown export (what it gathered) is available.")
    raise ExportError(f"The run is still {STATUS_WORDS.get(run['status'], run['status'])}. Its report can be exported once it is done.")


def _when(at: Any) -> str:
    if isinstance(at, str):
        try:
            at = datetime.fromisoformat(at)
        except ValueError:
            return at
    return f"{at:%Y-%m-%d %H:%M} UTC" if at else ""


def _day(at: Any) -> str:
    if isinstance(at, str):
        return at[:10]
    return f"{at:%Y-%m-%d}" if at else ""


def _iso(at: Any) -> str:
    return at.isoformat() if hasattr(at, "isoformat") else str(at or "")


def is_upload(url: str) -> bool:
    return str(url or "").startswith(UPLOAD)


def sources_of(report: dict[str, Any], passages: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    """The pages the report cites, in order of first citation, each with the numbers of its cited passages as the page shows them."""
    numbers = number_citations(report)
    pages: dict[int, dict[str, Any]] = {}
    for pid, n in sorted(numbers.items(), key=lambda kv: kv[1]):
        p = passages.get(pid)
        if p is None:
            continue
        entry = pages.get(p["page_id"])
        if entry is None:
            kind = labels.of(p)
            entry = pages[p["page_id"]] = {
                "key": f"dr{len(pages) + 1}", "page_id": p["page_id"], "url": p["url"], "title": p.get("title") or p["url"],
                "fetched_at": p.get("fetched_at"), "published": p.get("published_date"), "sha256": p.get("text_hash"),
                "type": kind.kind, "type_name": kind.name, "type_rule": kind.reason, "marks": [], "passages": [],
            }
        entry["marks"].append(n)
        entry["passages"].append(pid)
    return list(pages.values())


# ---- CSV: one row for each citation of each sentence ----------------------------------------------------------------

CLAIM_COLUMNS = (
    "sentence", "section", "text", "claim_checked", "status", "check_reason", "words_in_source", "mark", "source", "address",
    "source_type", "published", "fetched_at", "source_sha256", "passage_id",
)
STATUS = {"supported": "supported", "partial": "partly supported", "unsupported": "not supported"}


def _cell(value: Any) -> str:
    """A cell as text; one a spreadsheet would run as a formula gets an apostrophe in front."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def claim_rows(report: dict[str, Any], passages: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    """Each cited sentence with the words its check found, one row per cited passage; then what was not confirmed."""
    numbers = number_citations(report)
    rows: list[dict[str, Any]] = []
    n = 0
    for s in report.get("sentences", []):
        if not s.get("passage_ids"):
            continue
        n += 1
        check = s.get("check") or {}
        base = {
            "sentence": n, "section": "Evidence against" if s.get("part") == "against" else s.get("section"), "text": s["text"],
            "claim_checked": s.get("claim") or s["text"], "status": STATUS.get(check.get("verdict"), check.get("verdict") or "not recorded"),
            "check_reason": check.get("reason"),
        }
        for pid in s["passage_ids"]:
            p = passages.get(pid) or {}
            quote_here = check.get("quote_found") and check.get("quote_passage") == pid and check.get("quote_start") is not None
            words = " ".join(p.get("text", "")[check["quote_start"]:check["quote_end"]].split()) if quote_here and p else ""
            rows.append(base | {
                "words_in_source": words, "mark": numbers.get(pid), "source": p.get("title") or p.get("url"), "address": p.get("url"),
                "source_type": labels.of(p).name if p else "", "published": p.get("published_date"), "fetched_at": _iso(p.get("fetched_at")),
                "source_sha256": p.get("text_hash"), "passage_id": pid,
            })
    for c in report.get("could_not_confirm", []):
        rows.append({"sentence": "", "section": "Not confirmed", "text": c["text"], "claim_checked": c.get("claim") or c["text"],
                     "status": "not confirmed", "check_reason": unconfirmed_why(c)})
    for q in report.get("not_found", []):
        rows.append({"sentence": "", "section": "Not confirmed", "text": q, "claim_checked": q, "status": "searched for, not found",
                     "check_reason": "Nothing the run read said this."})
    return rows


def to_csv(report: dict[str, Any], passages: dict[int, dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CLAIM_COLUMNS, extrasaction="ignore", lineterminator="\r\n")
    writer.writeheader()
    for row in claim_rows(report, passages):
        writer.writerow({k: _cell(row.get(k)) for k in CLAIM_COLUMNS})
    return buf.getvalue()


# ---- BibTeX and RIS: one entry for each page, access date = the time it was fetched ---------------------------------

_BIBTEX_SPECIAL = {"\\": r"\textbackslash{}", "{": r"\{", "}": r"\}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_", "^": r"\^{}", "~": r"\~{}"}
_DATE = re.compile(r"\d{4}(-\d\d(-\d\d)?)?")


def bibtex_text(text: str) -> str:
    """Text for a BibTeX field in braces: one line, with the characters BibTeX reads as markup escaped."""
    return "".join(_BIBTEX_SPECIAL.get(ch, ch) for ch in " ".join(str(text).split()))


def _note(src: dict[str, Any]) -> str:
    bits = [f"Cited as {', '.join(f'[{m}]' for m in src['marks'])} in the report", f"source type: {src['type_name']}"]
    if src.get("fetched_at"):
        bits.insert(1, f"fetched {_when(src['fetched_at'])}")
    if src.get("sha256"):
        bits.append(f"text SHA-256 {src['sha256']}")
    return "; ".join(bits)


def to_bibtex(sources: list[dict[str, Any]]) -> str:
    out = ["% Sources cited by a deep-research report. urldate is the day each page was fetched; the note carries the SHA-256 of the text read.", ""]
    for src in sources:
        fields = [("title", bibtex_text(src["title"]))]
        upload = is_upload(src["url"])
        if not upload:
            fields += [("url", src["url"].replace("{", "%7B").replace("}", "%7D")), ("organization", bibtex_text(urlsplit(src["url"]).netloc))]
        if src.get("fetched_at"):
            fields.append(("urldate", _day(src["fetched_at"])))
        if src.get("published") and _DATE.fullmatch(str(src["published"])):
            fields.append(("date", str(src["published"])))
        fields.append(("note", bibtex_text(("A file you uploaded. " if upload else "") + _note(src))))
        body = ",\n".join(f"  {k} = {{{v}}}" for k, v in fields)
        out += [f"@{'misc' if upload else 'online'}{{{src['key']},", body, "}", ""]
    return "\n".join(out)


def _ris_line(tag: str, value: Any) -> str:
    return f"{tag}  - {' '.join(str(value).split())}"


def to_ris(sources: list[dict[str, Any]]) -> str:
    out = []
    for src in sources:
        out += [_ris_line("TY", "ELEC"), _ris_line("ID", src["key"]), _ris_line("TI", src["title"])]
        if not is_upload(src["url"]):
            out += [_ris_line("UR", src["url"]), _ris_line("PB", urlsplit(src["url"]).netloc)]
        if src.get("fetched_at"):
            out.append(_ris_line("Y2", _day(src["fetched_at"]).replace("-", "/") + "/"))
        if src.get("published") and _DATE.fullmatch(str(src["published"])):
            out += [_ris_line("PY", str(src["published"])[:4]), _ris_line("DA", str(src["published"]).replace("-", "/"))]
        out += [_ris_line("N1", ("A file you uploaded. " if is_upload(src["url"]) else "") + _note(src)), "ER  - ", ""]
    return "\r\n".join(out)


# ---- Word: the report with a footnote for each citation ---------------------------------------------------------------

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
REL = "http://schemas.openxmlformats.org/package/2006/relationships"
DOC_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_XML_BAD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")


def _t(text: str) -> str:
    """Text for an XML element: control characters Word refuses are dropped."""
    return xml_escape(_XML_BAD.sub("", str(text)))


def _run(text: str, *, bold: bool = False, italic: bool = False, strike: bool = False) -> str:
    props = "".join(f"<w:{tag}/>" for tag, on in (("b", bold), ("i", italic), ("strike", strike)) if on)
    return f'<w:r>{f"<w:rPr>{props}</w:rPr>" if props else ""}<w:t xml:space="preserve">{_t(text)}</w:t></w:r>'


def _para(runs: str, style: str | None = None) -> str:
    props = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return f"<w:p>{props}{runs}</w:p>"


class _Footnotes:
    def __init__(self) -> None:
        self.items: list[str] = []

    def add(self, text: str) -> str:
        """A footnote's body; returns the reference to put in the text."""
        self.items.append(text)
        return f'<w:r><w:rPr><w:rStyle w:val="FootnoteReference"/></w:rPr><w:footnoteReference w:id="{len(self.items)}"/></w:r>'

    def xml(self) -> str:
        notes = [
            '<w:footnote w:type="separator" w:id="-1"><w:p><w:pPr><w:spacing w:after="0" w:line="240" w:lineRule="auto"/></w:pPr><w:r><w:separator/></w:r></w:p></w:footnote>',
            '<w:footnote w:type="continuationSeparator" w:id="0"><w:p><w:pPr><w:spacing w:after="0" w:line="240" w:lineRule="auto"/></w:pPr><w:r><w:continuationSeparator/></w:r></w:p></w:footnote>',
        ]
        for i, text in enumerate(self.items, 1):
            notes.append(
                f'<w:footnote w:id="{i}"><w:p><w:pPr><w:pStyle w:val="FootnoteText"/></w:pPr>'
                f'<w:r><w:rPr><w:rStyle w:val="FootnoteReference"/></w:rPr><w:footnoteRef/></w:r>'
                f'<w:r><w:t xml:space="preserve"> {_t(text)}</w:t></w:r></w:p></w:footnote>'
            )
        return f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:footnotes xmlns:w="{W}">{"".join(notes)}</w:footnotes>'


def _footnote_text(n: int | None, p: dict[str, Any], words: str) -> str:
    where = "A file you uploaded" if is_upload(p["url"]) else p["url"]
    bits = [f"{p.get('title') or p['url']}, {where}"]
    if p.get("fetched_at"):
        bits.append(f"fetched {_when(p['fetched_at'])}")
    if p.get("published_date"):
        bits.append(f"published {p['published_date']}")
    bits.append(f"source type: {labels.of(p).name}")
    if p.get("text_hash"):
        bits.append(f"text SHA-256 {p['text_hash']}")
    text = f"[{n}] " if n else ""
    text += "; ".join(bits) + "."
    if words:
        text += f" Words in the source that support the sentence: “{words}”."
    return text


def docx_bytes(run: dict[str, Any], passages: dict[int, dict[str, Any]], ended: dict[str, str] | None = None) -> bytes:
    """The report as a Word document: sections, the sentences with a footnote for each citation, what was not confirmed, and how it was made."""
    report = run["report"]
    numbers = number_citations(report)
    notes = _Footnotes()
    body: list[str] = [_para(_run(report.get("title") or run["question"]), "Title")]
    if ended:
        body.append(_para(_run(f"{ended['ending']} {ended['note']}", italic=True), "Quote"))
    body.append(_para(_run(f"Question: {run['question']}", italic=True)))
    body.append(_para(_run(f"Researched {_when(run.get('started_at'))} with deep-research. Every fact cites a stored passage and was checked against it; "
                           "each footnote gives the source, when it was fetched and the SHA-256 of the text read.", italic=True)))

    def sentence_runs(s: dict[str, Any]) -> str:
        check = s.get("check") or {}
        runs = _run(s["text"] + " ")
        for pid in s.get("passage_ids", []):
            p = passages.get(pid)
            if p is None:
                continue
            quoted = check.get("quote_found") and check.get("quote_passage") == pid and check.get("quote_start") is not None
            words = " ".join(p["text"][check["quote_start"]:check["quote_end"]].split()) if quoted else ""
            runs += notes.add(_footnote_text(numbers.get(pid), p, words))
        return runs

    sections: dict[str, list[dict[str, Any]]] = {}
    for s in report.get("sentences", []):
        if s.get("part") != "against":
            sections.setdefault(s["section"], []).append(s)
    for heading, sentences in sections.items():
        body.append(_para(_run(heading), "Heading1"))
        body.append(_para("".join(sentence_runs(s) for s in sentences)))
    if not sections:
        body.append(_para(_run("No sentence survived the check; see Not confirmed.")))

    if report.get("contested"):
        who = "You marked this question contested" if report.get("contested_by") == "you" else "The supervisor judged this question contested"
        body.append(_para(_run("Evidence against"), "Heading1"))
        body.append(_para(_run(f"{who}, so one searcher looked for the strongest evidence against the main finding: {report.get('against_question') or ''}")))
        against = [s for s in report.get("sentences", []) if s.get("part") == "against"]
        body.append(_para("".join(sentence_runs(s) for s in against)) if against else _para(_run("Nothing found argues against the main finding: no passage that this run read and checked says otherwise.")))

    if report.get("disagreements"):
        body.append(_para(_run("Where sources disagree"), "Heading1"))
        for d in report["disagreements"]:
            runs = _run(f"{d['topic']}. ", bold=True)
            for i, pos in enumerate(d["positions"]):
                runs += _run(("By contrast, " if i else "") + pos["claim"] + " ")
                for pid in pos["passage_ids"]:
                    if pid in passages:
                        runs += notes.add(_footnote_text(numbers.get(pid), passages[pid], ""))
            body.append(_para(runs, "ListParagraph"))

    body.append(_para(_run("Not confirmed"), "Heading1"))
    if report.get("not_found"):
        body.append(_para(_run("Searched for, not found:", bold=True)))
        body += [_para(_run(x), "ListParagraph") for x in report["not_found"]]
    failed, by_rule = split_unconfirmed(report)
    if failed:
        body.append(_para(_run("Found, but the cited passage did not support it:", bold=True)))
        body += [_para(_run(c["text"], strike=True) + _run(f" ({unconfirmed_why(c)})"), "ListParagraph") for c in failed]
    if by_rule:
        body.append(_para(_run("Taken out by code because of a rule you set (your sources, your dates or your constraints):", bold=True)))
        body += [_para(_run(c["text"], strike=True) + _run(f" ({unconfirmed_why(c)})"), "ListParagraph") for c in by_rule]
    if not report.get("not_found") and not report.get("could_not_confirm"):
        body.append(_para(_run("Nothing: every planned point was found, and every sentence passed its check.")))

    body.append(_para(_run("Sources"), "Heading1"))
    for src in sources_of(report, passages):
        marks = ", ".join(f"[{m}]" for m in src["marks"])
        where = "a file you uploaded" if is_upload(src["url"]) else src["url"]
        bits = [f"{marks} {src['title']}, {where}"]
        if src.get("fetched_at"):
            bits.append(f"fetched {_when(src['fetched_at'])}")
        if src.get("published"):
            bits.append(f"published {src['published']}")
        bits.append(f"{src['type_name']} ({src['type_rule']})")
        if src.get("sha256"):
            bits.append(f"text SHA-256 {src['sha256']}")
        body.append(_para(_run("; ".join(bits) + "."), "ListParagraph"))

    check = report.get("check") or {}
    body.append(_para(_run("How this was made"), "Heading1"))
    if check.get("first_round"):
        f = check["first_round"]
        body.append(_para(_run(f"First draft: {f['supported']} of {f['facts']} facts fully supported, {f['partial']} partly, {f['unsupported']} not. Released: {released_words(check)}."), "ListParagraph"))
    body.append(_para(_run(f"Cost: {'not known' if run.get('cost_usd') is None else '$%.2f' % run['cost_usd']}."), "ListParagraph"))

    document = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="{W}" xmlns:r="{DOC_REL}"><w:body>'
        + "".join(body)
        + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="708" w:footer="708" w:gutter="0"/></w:sectPr>'
        "</w:body></w:document>"
    )
    return _package(document, notes.xml(), report.get("title") or run["question"], run.get("started_at"))


def _style(style_id: str, name: str, *, based: str | None = "Normal", ppr: str = "", rpr: str = "", kind: str = "paragraph") -> str:
    return (
        f'<w:style w:type="{kind}" w:styleId="{style_id}"><w:name w:val="{name}"/>'
        + (f'<w:basedOn w:val="{based}"/>' if based else "")
        + ("<w:qFormat/>" if kind == "paragraph" else "")
        + (f"<w:pPr>{ppr}</w:pPr>" if ppr else "") + (f"<w:rPr>{rpr}</w:rPr>" if rpr else "") + "</w:style>"
    )


def _styles_xml() -> str:
    styles = [
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/>'
        '<w:pPr><w:spacing w:after="160" w:line="276" w:lineRule="auto"/></w:pPr><w:rPr><w:rFonts w:ascii="Georgia" w:hAnsi="Georgia"/><w:sz w:val="22"/></w:rPr></w:style>',
        _style("Title", "Title", ppr='<w:spacing w:after="240"/>', rpr='<w:b/><w:sz w:val="44"/>'),
        _style("Heading1", "heading 1", ppr='<w:keepNext/><w:spacing w:before="320" w:after="120"/><w:outlineLvl w:val="0"/>', rpr='<w:b/><w:sz w:val="30"/>'),
        _style("Quote", "Quote", ppr='<w:ind w:left="567"/>', rpr="<w:i/>"),
        _style("ListParagraph", "List Paragraph", ppr='<w:ind w:left="567"/><w:spacing w:after="80"/>'),
        _style("FootnoteText", "footnote text", ppr='<w:spacing w:after="0" w:line="240" w:lineRule="auto"/>', rpr='<w:sz w:val="18"/>'),
        _style("FootnoteReference", "footnote reference", based=None, rpr='<w:vertAlign w:val="superscript"/>', kind="character"),
    ]
    return f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:styles xmlns:w="{W}">{"".join(styles)}</w:styles>'


def _package(document: str, footnotes: str, title: str, started: Any) -> bytes:
    """The parts of a .docx: a zip with its content types, relationships, document, styles, settings, footnotes and properties."""
    created = (started if isinstance(started, datetime) else datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    parts = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
            '<Override PartName="/word/settings.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.settings+xml"/>'
            '<Override PartName="/word/footnotes.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/>'
            '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/></Types>'
        ),
        "_rels/.rels": (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{REL}">'
            f'<Relationship Id="rId1" Type="{DOC_REL}/officeDocument" Target="word/document.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/></Relationships>'
        ),
        "word/_rels/document.xml.rels": (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{REL}">'
            f'<Relationship Id="rId1" Type="{DOC_REL}/styles" Target="styles.xml"/><Relationship Id="rId2" Type="{DOC_REL}/settings" Target="settings.xml"/>'
            f'<Relationship Id="rId3" Type="{DOC_REL}/footnotes" Target="footnotes.xml"/></Relationships>'
        ),
        "word/document.xml": document,
        "word/styles.xml": _styles_xml(),
        "word/settings.xml": (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:settings xmlns:w="{W}">'
            '<w:footnotePr><w:footnote w:id="-1"/><w:footnote w:id="0"/></w:footnotePr></w:settings>'
        ),
        "word/footnotes.xml": footnotes,
        "docProps/core.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            f'<dc:title>{_t(title)}</dc:title><dc:creator>deep-research</dc:creator>'
            f'<dcterms:created xsi:type="dcterms:W3CDTF">{created}</dcterms:created></cp:coreProperties>'
        ),
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in parts.items():  # [Content_Types].xml first, as Word writes it
            z.writestr(zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0)), data, zipfile.ZIP_DEFLATED)
    return buf.getvalue()


# ---- the single HTML file ----------------------------------------------------------------------------------------------


def standalone_run_html(store: Any, run: dict[str, Any]) -> str:
    """The run's page as one file: stylesheet and script inside, every cited passage in it, nothing fetched when it opens."""
    from markupsafe import Markup

    from .drafts.page import csp_hash
    from .pages import environment, passage_body, run_context
    from .replay import config_of

    run = dict(run)
    context = run_context(store, run)
    passages = {str(pid): passage_body(pid, p) for pid, p in store.passages(context["numbers"]).items()}
    css = (STATIC / "apparatus.css").read_text(encoding="utf-8")
    css = css[css.index(":root"):]  # the web fonts stay with the app; the file falls back to Georgia and the system's sans-serif
    js = (STATIC / "run.js").read_text(encoding="utf-8").replace("</script", "<\\/script")
    env = environment(config_of(run.get("settings") or {}), root="")
    return env.get_template("run.html").render(
        context | {
            "standalone": True, "standalone_passages": passages, "inline_css": Markup(css), "inline_js": Markup(js),
            "inline_css_hash": csp_hash(css), "inline_js_hash": csp_hash(js),
        }
    )


# ---- one entry point for the web app, the hosted version and the command line -------------------------------------------


def build(store: Any, run: dict[str, Any], kind: str) -> tuple[bytes, str, str]:
    """(content, media type, file name) of one export of a finished run. ExportError if it cannot be made yet."""
    if kind not in FORMATS:
        raise ExportError(f"There is no export called {kind}; choose from {', '.join(FORMATS)}.")
    report = require_report(run)
    stem, media = FORMATS[kind]
    word, ext = stem.split(".")
    name = f"{filename(run).removesuffix('.md')}.{ext}" if kind in ("html", "docx") else f"{word}-{run['id']}.{ext}"
    cited = store.passages(number_citations(report))
    if kind == "html":
        data = standalone_run_html(store, run).encode("utf-8")
    elif kind == "docx":
        data = docx_bytes(run, cited, outcome(run, store.events(run["id"])))
    elif kind == "bib":
        data = to_bibtex(sources_of(report, cited)).encode("utf-8")
    elif kind == "ris":
        data = to_ris(sources_of(report, cited)).encode("utf-8")
    elif kind == "json":
        import json

        from .snapshot import export_run

        data = (json.dumps(export_run(store, run["id"]), ensure_ascii=False, indent=1) + "\n").encode("utf-8")
    else:
        data = ("﻿" + to_csv(report, cited)).encode("utf-8")  # a byte-order mark, so a spreadsheet reads the accents
    return data, media, name

