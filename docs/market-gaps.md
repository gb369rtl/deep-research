# Market gaps: what users ask for that no product serves well, and what deep-research does about it

The evidence below comes from a review of user reports (GitHub issues, Hacker News, vendor forums), vendor documentation
and papers, made in December 2026. Each section says what the gap is, the evidence, what was built, how to
use it, and what is still open. Numbers about this product come from [RESULTS.md](../RESULTS.md); anything not
measured says so.

## 1. Checking a draft that already exists

**The gap.** People are fined, refunded and retracted over drafts they already wrote, often with an AI tool, whose
citations do not say what the sentence claims. The tools that exist split in two:

- *Existence checkers* ask whether a cited work exists: GPTZero's Hallucination Check
  ([technical report](https://gptzero.me/news/how-does-gptzeros-hallucination-check-detector-work-a-technical-report/)),
  CheckIfExist ([arXiv 2602.15871](https://arxiv.org/abs/2602.15871)),
  HalluCiteChecker ([AACL 2026](https://aclanthology.org/2026.aacl-demo.5.pdf)). They check that a reference matches a
  real work, not that the work supports the sentence.
- *Support checkers* cover scholarly papers (SciSpace's Citation Verifier,
  [announcement](https://scispace.com/resources/blog/introducing-scispace-citation-verifier-do-your-sources-support-your-claims/))
  or legal records in a Word add-in (Clearbrief's Cite Check Report,
  [LawNext, Dec 2025](https://www.lawnext.com/2025/12/clearbrief-launches-cite-check-report-to-give-law-firm-partners-an-audit-trail-against-ai-hallucinations.html)).
  A "post-report claim review" step was proposed to GPT Researcher and declined for its core
  ([#2226](https://github.com/assafelovic/gpt-researcher/issues/2226)).

Nothing served web, government, news and AI-report citations with the source's own words shown as evidence.

**What was built.** [Check my draft](../README.md#check-my-draft), in the web app, the hosted version, the command line
and the API:

- Reads Markdown, plain text, DOCX and PDF; finds inline links, written-out addresses and DOIs, footnotes, and numbered
  references in brackets or superscript, resolved against the draft's reference list.
- Fetches every cited page once (the hosted version and the command line through the SSRF guard), stores its passages
  with the SHA-256 of its text, and gives a verdict per citation: supported (with the supporting words highlighted),
  partly, not found in the source, could not read the source (login, paywall, robots.txt, dead link: kept apart from
  "not supported"), no web address, and "no citation" for a sentence that states a figure and cites nothing.
- The locating step is code and needs no key: quoted words must be in the source exactly, and every figure in a claim
  must be where its other words are. With a model (the visitor's key on the hosted version, the user's own provider
  elsewhere), the checker judges support and code confirms the words it quotes. Without one, every page says it is a
  word match.
- Exports: one HTML file that works offline (each verdict with the source's words and hash), CSV, Markdown, JSON.

**Still open.**

- The checker's false-accept rate on drafts is not measured (nor in research runs: `eval calibrate` has not been run
  with a real model). A "supported" verdict on someone's legal draft needs that number; the page says it is not legal
  advice.
- The word match cannot see a negation or a changed relation: a finding turned round shows as "partly found". With a
  model it is judged.
- Author-year citations ("(Smith, 2020)") are not resolved to addresses; PDF links attached to words (not written out)
  are counted but not checked; paywalled sources come out "could not read", which is honest but not an answer.
