"""Reading a draft: every claim and the citations it carries, from Markdown, plain text, DOCX and PDF.

No network and no model: this is the deterministic first step of "Check my draft".
"""

from __future__ import annotations

import io
import zipfile

import pytest
from web import tiny_pdf

from deep_research.drafts.parse import DraftError, parse_bytes, parse_text


def by_claim(draft, start: str):
    return next(s for s in draft.sentences if s.claim.startswith(start))


def urls(sentence) -> list[str]:
    return [c.url for c in sentence.citations]


def test_inline_links_and_bare_urls_cite_their_sentence():
    draft = parse_text(
        "# Lake birds\n\n"
        "The survey recorded 1,240 nesting pairs in 2025 ([survey](https://example.org/survey)). "
        "Boat traffic reduced nesting near the jetty, see https://example.org/marina.\n\n"
        "This paragraph only frames the question.\n"
    )
    first = by_claim(draft, "The survey recorded")
    assert urls(first) == ["https://example.org/survey"]
    assert first.claim == "The survey recorded 1,240 nesting pairs in 2025."
    assert "https://" not in first.claim
    second = by_claim(draft, "Boat traffic")
    assert urls(second) == ["https://example.org/marina"]  # the trailing full stop is not part of the address
    assert draft.title == "Lake birds"
    assert draft.sources == ["https://example.org/survey", "https://example.org/marina"]
    assert not any(s.claim.startswith("Lake birds") for s in draft.sentences)  # a heading is not a claim


def test_numbered_references_with_ranges_and_lists():
    draft = parse_text(
        "Counts rose eleven percent between 2023 and 2025 [1]. Two sites lost pairs [2, 3]. "
        "Winter counts vary more [1-3].\n\n"
        "## References\n\n"
        "1. Northern Lakes Agency. Survey results. https://example.org/survey\n"
        "2. Marina study, 2024. <https://example.org/marina>\n"
        "3. [Winter count](https://example.org/winter)\n"
    )
    assert urls(by_claim(draft, "Counts rose")) == ["https://example.org/survey"]
    assert urls(by_claim(draft, "Two sites")) == ["https://example.org/marina", "https://example.org/winter"]
    assert urls(by_claim(draft, "Winter counts")) == ["https://example.org/survey", "https://example.org/marina", "https://example.org/winter"]
    assert by_claim(draft, "Counts rose").claim == "Counts rose eleven percent between 2023 and 2025."
    assert [c.ref for c in by_claim(draft, "Two sites").citations] == ["[2]", "[3]"]
    # The reference list itself is not checked as claims.
    assert not any("Northern Lakes Agency" in s.claim for s in draft.sentences)


def test_marks_after_the_full_stop_belong_to_the_sentence_before():
    draft = parse_text("The count was 3,050 birds.[1] It is close to the average.[2]\n\n[1]: https://example.org/a\n[2]: https://example.org/b\n")
    assert urls(by_claim(draft, "The count")) == ["https://example.org/a"]
    assert urls(by_claim(draft, "It is close")) == ["https://example.org/b"]


def test_footnotes_and_superscripts():
    draft = parse_text(
        "The marina opened in 2022.[^m] Nesting fell by a third.<sup>2</sup> Sites far away were unaffected.³\n\n"
        "[^m]: Harbour board minutes, https://example.org/minutes\n\n"
        "Notes\n\n"
        "2. https://example.org/study\n"
        "3. https://example.org/far\n"
    )
    assert urls(by_claim(draft, "The marina opened")) == ["https://example.org/minutes"]
    assert urls(by_claim(draft, "Nesting fell")) == ["https://example.org/study"]
    assert urls(by_claim(draft, "Sites far away")) == ["https://example.org/far"]


def test_a_doi_becomes_its_resolver_address():
    draft = parse_text("The effect was small [1].\n\nReferences\n[1] Card and Krueger (1994). doi:10.1257/aer.84.4.772\n")
    assert urls(by_claim(draft, "The effect")) == ["https://doi.org/10.1257/aer.84.4.772"]


def test_a_reference_with_no_address_is_said_plainly():
    draft = parse_text("Something was found [1].\n\nReferences\n1. A book with no link, 2019.\n")
    s = by_claim(draft, "Something was found")
    assert s.citations and s.citations[0].url is None
    assert "no web address" in s.citations[0].note


def test_quoted_words_are_kept_for_the_exact_check():
    draft = parse_text('The agency said counts “rose eleven percent at all twelve sites” in 2025 [1].\n\n[1]: https://example.org/a\n')
    assert by_claim(draft, "The agency said").quotes == ["rose eleven percent at all twelve sites"]


def test_uncited_factual_sentences_are_flagged_and_framing_is_not():
    draft = parse_text(
        "Nesting pairs rose by 11% in two years. According to local reports, the marina was busier in May. "
        "This raises a question worth asking. Why would that be? A cited one [1].\n\n[1]: https://example.org/a\n"
    )
    assert by_claim(draft, "Nesting pairs").uncited_fact
    assert by_claim(draft, "According to local").uncited_fact
    assert not by_claim(draft, "This raises").uncited_fact
    assert not by_claim(draft, "Why would").uncited_fact
    assert not by_claim(draft, "A cited one").uncited_fact


def test_abbreviations_do_not_split_a_sentence():
    draft = parse_text("The U.S. Department of Labor, e.g. its wage division, set it at $7.25 in 2009 [1]. Next.\n\n[1]: https://example.org/dol\n")
    s = by_claim(draft, "The U.S. Department")
    assert "$7.25 in 2009" in s.claim and urls(s) == ["https://example.org/dol"]


def test_sources_are_unique_in_order_and_capped():
    lines = "\n".join(f"Fact number {i} holds [{i}]." for i in range(1, 6))
    refs = "\n".join(f"{i}. https://example.org/{i}" for i in range(1, 6))
    draft = parse_text(f"{lines}\n\nReferences\n{refs}\n")
    assert draft.sources == [f"https://example.org/{i}" for i in range(1, 6)]


def docx(body: str, rels: str = "", footnotes: str = "") -> bytes:
    """A minimal DOCX, written by hand: the parts a word processor needs and nothing else."""
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="xml" ContentType="application/xml"/></Types>')
        z.writestr("word/document.xml", f'<?xml version="1.0"?><w:document {w}><w:body>{body}</w:body></w:document>')
        z.writestr("word/_rels/document.xml.rels", f'<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{rels}</Relationships>')
        if footnotes:
            z.writestr("word/footnotes.xml", f'<?xml version="1.0"?><w:footnotes {w}>{footnotes}</w:footnotes>')
    return buf.getvalue()


def test_docx_hyperlinks_and_footnotes():
    body = (
        '<w:p><w:pPr><w:pStyle w:val="Title"/></w:pPr><w:r><w:t>Lake memo</w:t></w:r></w:p>'
        '<w:p><w:r><w:t xml:space="preserve">The survey counted 1,240 pairs in </w:t></w:r>'
        '<w:hyperlink r:id="rId7"><w:r><w:t>its 2025 results</w:t></w:r></w:hyperlink><w:r><w:t>.</w:t></w:r>'
        '<w:r><w:t xml:space="preserve"> Nesting fell near the marina.</w:t></w:r><w:r><w:footnoteReference w:id="2"/></w:r></w:p>'
    )
    rels = '<Relationship Id="rId7" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="https://example.org/survey" TargetMode="External"/>'
    notes = '<w:footnote w:id="2"><w:p><w:r><w:t>Marina study, https://example.org/marina</w:t></w:r></w:p></w:footnote>'
    draft = parse_bytes(docx(body, rels, notes), "memo.docx")
    assert draft.format == "docx" and draft.title == "Lake memo"
    assert urls(by_claim(draft, "The survey counted")) == ["https://example.org/survey"]
    assert urls(by_claim(draft, "Nesting fell")) == ["https://example.org/marina"]


def test_docx_that_is_not_a_document_is_refused_in_a_sentence():
    with pytest.raises(DraftError, match="DOCX"):
        parse_bytes(b"PK\x03\x04 not really a zip", "memo.docx")


def test_docx_zip_bomb_is_refused():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", "<a>" + "x" * 30_000_000 + "</a>")
    with pytest.raises(DraftError, match="too large"):
        parse_bytes(buf.getvalue(), "bomb.docx")


def test_pdf_text_and_its_addresses():
    draft = parse_bytes(tiny_pdf("Counts rose eleven percent in 2025, see https://example.org/survey for the table."), "memo.pdf")
    assert draft.format == "pdf"
    assert urls(by_claim(draft, "Counts rose")) == ["https://example.org/survey"]


def test_plain_text_and_unknown_files():
    assert parse_bytes(b"Counts rose [1].\n\n[1]: https://example.org/a\n", "draft.txt").sources == ["https://example.org/a"]
    with pytest.raises(DraftError, match="Markdown, plain text, DOCX or PDF"):
        parse_bytes(b"\x00\x01\x02binary", "image.png")


def test_an_empty_draft_says_so():
    with pytest.raises(DraftError, match="no text"):
        parse_text("   \n\n ")
