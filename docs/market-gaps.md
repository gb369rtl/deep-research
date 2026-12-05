# Market gaps: what users ask for that no product serves well, and what deep-research does about it

The evidence below comes from a review of user reports (GitHub issues, Hacker News, vendor forums), vendor documentation
and papers, made in December 2026. Each section says what the gap is, the evidence, what was built, how to
use it, and what is still open. Numbers about this product come from [RESULTS.md](../RESULTS.md); anything not
measured says so.

| # | Gap | What exists now | Still open |
|---|---|---|---|
| 1 | [Checking a draft that already exists](#1-checking-a-draft-that-already-exists) | Check my draft: web app, hosted, CLI, API | The checker's false-accept rate on drafts |
| 2 | [Verification inside your own AI tool](#2-verification-inside-the-users-own-ai-tool) | MCP server, Claude Code plugin, Codex, Cursor, Gemini CLI and Antigravity snippets | Not run inside a real Claude Code, Codex or Cursor session from the build machine; needs a licence for the plugin directory |
| 3 | [Your own files as the only sources](#3-your-own-files-as-the-only-sources-enforced) | Upload PDF, DOCX, Markdown, text, HTML; held in code; hosted within caps | Scanned PDFs; the rule for connecting sentences is a heuristic |
| 4 | [A report you can take away with its evidence](#4-a-report-you-can-take-away-with-its-evidence) | One offline HTML file, Word with footnotes, BibTeX, RIS, claims CSV | CSL-JSON; no DOI enrichment |
| 5 | [Is the report still true?](#5-is-the-report-still-true-a-claim-level-re-check) | `recheck`, `watch` for cron, versions, in the web app and hosted | No new search ("new evidence"), no re-run of the approved plan |
| 6 | [A recency window and constraints](#6-a-recency-window-and-constraints-held-in-code) | Window held three times in code; constraints tested after the citation check | The constraint check's error rate; page dates are the page's own metadata |
| 7 | [A model you host](#7-a-model-you-host-with-no-api-cost) | `local:` and `compat:` for every role, no key, no API cost | No real local model was run: nothing here is measured on one |

Not built from the research notes' list: scholarly search with open-access full text by DOI (feature 7 there, "optional" and a
crowded market), a follow-up that reuses stored pages (second wave), mid-run steering, and flagging machine-written pages.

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

## 2. Verification inside the user's own AI tool

**The gap.** People research inside the tools they already pay for, and the market has moved there: Claude Code ships a
first-party research skill ([paddo.dev](https://paddo.dev/blog/three-ways-deep-research-claude/)); STORM was ported to a
prompt-only Claude Code plugin to avoid separate keys ([STORM #565](https://github.com/stanford-oval/storm/issues/565));
a request to reuse a Codex login was closed by GPT Researcher as not planned
([#1710](https://github.com/assafelovic/gpt-researcher/issues/1710)); "I use Claude Code for deep research"
([HN](https://news.ycombinator.com/item?id=48298827)). The research MCP servers that exist (gptr-mcp, Local Deep
Research's, pminervini/deep-research-mcp) run whole research jobs; none exposes a passage-stored claim check as a tool.
Even with scholarly MCP connectors in Claude and ChatGPT, "the LLM can still occasionally misrepresent what a paper
actually says" ([SMU Libraries](https://library.smu.edu.sg/topics-insights/what-if-claude-or-chatgpt-could-search-academic-databases-you-and-then-do-something)).
And MCP servers in this space have had serious holes: unauthenticated RCE through MCP and arbitrary local file reads in
GPT Researcher ([#1694](https://github.com/assafelovic/gpt-researcher/issues/1694),
[#1805](https://github.com/assafelovic/gpt-researcher/issues/1805)).

**What was built.** [Use it with your own AI tool](../README.md#use-it-with-your-own-ai-tool):

- `deep-research-mcp`, a stdio MCP server (Python SDK 2.3): `store_page`, `get_passage`, `check_claim` (with a verbatim
  quote the agent says supports the claim) and `check_draft`. The user's agent searches and writes on the user's own
  plan; the server stores what was read and checks each sentence by code.
- No model by default, and no reliance on MCP sampling (deprecated in the 2026-07-28 specification). A model judges only
  if the user names one in `DEEP_RESEARCH_CHECKER` with its key, so the agent does not grade its own work and nothing is
  billed unasked.
- Page text is returned under `from_the_page`, marked untrusted; tool annotations are honest; fetches are public
  addresses only unless the user allows their network; no tool runs a command or reads a local file.
- A Claude Code plugin and marketplace in this repository with two skills (research with verified citations; check a
  draft), passing `claude plugin validate`; configuration for Codex, Cursor, Gemini CLI and Antigravity in the README.

**Still open.**

- Not run inside a real Claude Code, Codex or Cursor session from the build machine (those CLIs are not used there);
  tested with the SDK's own client, in memory and over stdio with the console script.
- The plugin directory (Anthropic's catalogue) needs a licence file before a submission; the repository has none yet.
- No MCP App card for the report in clients that render them, and no `store_file` tool for local documents yet.

## 3. Your own files as the only sources, enforced

**The gap.** "Only my documents" modes leak: GPT Researcher's "My Documents" mode pulled information and sources from the
internet ([#1334](https://github.com/assafelovic/gpt-researcher/issues/1334)), and its report "still contains a lot of
information from the pre-existing corpus of the large language model"
([#1231](https://github.com/assafelovic/gpt-researcher/issues/1231)); both were closed without a fix. Uploading files to
an MCP research server is an open request ([gptr-mcp #10](https://github.com/assafelovic/gptr-mcp/issues/10)), and
uploading the PDF is how users get past paywalled full text
([Aaron Tay](https://aarontay.substack.com/p/how-agentic-are-academic-deep-research)). ChatGPT and Gemini mix files with
other sources well but document no hard "only these" guarantee. Constraints users set are treated as suggestions
([Reply, "The constraint trap"](https://www.reply.com/atena-reply/en/blog/the-constraint-trap-how-deep-research-quietly-cheats)).

**What was built.** [Your own files as the only sources](../README.md#your-own-files-as-the-only-sources): upload PDF,
DOCX, Markdown, text or HTML and choose "Only my files" (web app, hosted version within its caps, `ask --files`, the
API). Three layers in code: searchers can search and open only the files (no search, no fetch); the writer can cite only
passage numbers it was given; and a gate at release removes any sentence citing anything else, any disagreement with a
side outside the files, and any connecting sentence that states a figure or finding while citing none of them, listing
each under Not confirmed. The receipt says what the gate removed.

**Hosted.** Files live in the session's memory, so the server holds at most 24 MB of them across all sessions (20 MB in one, 6 files of 3 MB in an upload) and refuses more with a sentence; the measurement is in [RESULTS.md](../RESULTS.md).

**Still open.** Scanned PDFs need OCR (they come back unreadable, and say so). A file's own sources are not followed. The
rule for connecting sentences is a heuristic on their words (figures, "according to", "a study found"), so a claim worded
without either could still pass through a connecting sentence; the citation check does not read connecting sentences.

## 4. A report you can take away with its evidence

**The gap.** The report is the product, and every export loses what makes it checkable. OpenAI's Deep Research exports to
Markdown, Word and PDF, but the export drops the links ([OpenAI forum](https://community.openai.com/t/exporting-deep-research-reports/1149810));
Claude's export names its files wrongly ([claude-code #28161](https://github.com/anthropics/claude-code/issues/28161));
GPT Researcher's exports have open bugs ([#1617](https://github.com/assafelovic/gpt-researcher/issues/1617),
[#1718](https://github.com/assafelovic/gpt-researcher/issues/1718)); STORM's export is "not planned"
([#585](https://github.com/stanford-oval/storm/issues/585)); and sharing is "difficult"
([HN](https://news.ycombinator.com/item?id=48298827)). Claude, ChatGPT and Perplexity share through links tied to their
platform. Nobody ships the report with the passages it rests on.

**What was built.** [Take a report away with its evidence](../README.md#take-a-report-away-with-its-evidence), from the run page,
the API and `deep-research export`:

- One HTML file with the stylesheet, script and every cited passage inside: the margin and the highlighted words work
  offline, and a Content-Security-Policy with the hashes of exactly that script and style lets nothing else run.
- A Word file with a real footnote for each citation (source, address, fetch time, text hash, the supporting words),
  written with the standard library, so no new dependency; python-docx opens it.
- BibTeX and RIS with one entry for each page cited, the access date the day the page was fetched, and the SHA-256 of
  the text read in the note.
- A CSV claims table, one row for each citation: the claim, the status, the words found in the source, the source's
  address, type and dates, and the hash.
- The same on the hosted version, for the visitor's own session, where it matters most: everything is deleted after
  30 minutes.

**Still open.** The BibTeX entries are `@online` with a note, not enriched from a DOI or a publisher record; CSL-JSON is
not written (Zotero reads BibTeX and RIS). The Word file has no table of contents or page headers. The file shows the
SHA-256 of the text read, but a reader cannot recompute it from the file alone (it holds the cited passages, not the whole
page).

## 5. Is the report still true? A claim-level re-check

**The gap.** Reports go stale and nothing says where. Elicit moved Alerts to Routines that "update an existing artifact"
([Elicit](https://support.elicit.com/en/articles/14757570-elicit-alerts)); Perplexity Tasks, ChatGPT and Gemini scheduled
tasks produce a fresh summary, with no diff and no re-verification
([Perplexity](https://intercom.help/perplexity-ai/en/articles/11521526-perplexity-tasks)); a customer asked for the same in
Lightdash ([#31092](https://github.com/lightdash/lightdash/issues/31092)); a re-run destroyed a report
([dismech #12700](https://github.com/monarch-initiative/dismech/issues/12700)); and claim-level update beats full replay
([arXiv 2608.28643](https://arxiv.org/abs/2608.28643)). Nobody offers a claim-level diff with re-verification on the open web.

**What was built.** [Re-check a saved report, and watch it](../README.md#is-the-report-still-true-re-check-it-and-watch-it):

- `deep-research recheck` (and the run page, and an uploaded `run.json`) reads every cited page again and marks each cited
  passage unchanged, changed or gone, by its words and by the text hash; each cited sentence is unchanged, still supported
  after a change, weaker, no longer supported, source gone or not re-checked.
- Only the sentences whose sources changed are checked again (the words the check quoted before, if still there; else the
  word match, or the checker model), so an unchanged report costs the fetches only.
- Every re-check is a new version (2, 3, ...), as JSON and as a digest that leads with what changed; the report and earlier
  versions are never overwritten.
- `deep-research watch` for cron: keeps each version in a folder and prints only when a claim moved.
- The hosted version re-checks the report in the visitor's session, or an uploaded file, under the same guard and limits as
  Check my draft; no scheduling there, because sessions are deleted.

**Still open.** It does not search again, so "new evidence" since the report is not found: that is a new run. The
"re-run the approved plan" option is not built. The word match cannot see a negation: a source that now says the opposite,
in the claim's own words, can read as "still supported" without a checker model (the digest says which method judged).
Passages are compared word for word (whitespace collapsed), so a page whose text extraction changes, a new template for
example, reads as changed when only its layout moved; its claims are then checked again, not dropped.

## 6. A recency window and constraints, held in code

**The gap.** Users set limits and the products treat them as suggestions. OpenAI's Deep Research offers a "manage sites"
list but documents no date control ([OpenAI](https://help.openai.com/en/articles/10500283-deep-research-faq)); Gemini documents
none either; Perplexity's recency filter exists in its API and is reported to leak, as are its domain limits
([Reply, "The constraint trap"](https://www.reply.com/atena-reply/en/blog/the-constraint-trap-how-deep-research-quietly-cheats));
Local Deep Research has recency work only for PubMed
([#9566](https://github.com/LearningCircuit/local-deep-research/issues/9566)). And a report can cite every sentence correctly
while recommending what the question ruled out: outdated information and failed constraints were the commonest errors in
PlusAI's ten tests, 14 of 20 "remote" companies failing the requirement
([PlusAI](https://plusai.com/blog/deep-research-and-fake-information-results-from-10-experiments)).

**What was built.** [Hold the answer to what you asked](../README.md#hold-the-answer-to-what-you-asked-a-recency-window-and-constraints):

- A recency window in the plan, held three times and never by a model: results before it removed before a searcher sees
  them, a page dated before it not stored, and at release any sentence whose every source is older removed and listed with the
  dates. Dated by the later of published and modified. Undated pages are read and flagged.
- Old sources flagged on a question that asks for what is true now, window or not.
- Constraints read from the question by the supervisor, editable in the plan; after the citation check a model names the
  sentences that break one, quoting the words, code confirms the quote and the constraint, and a confirmed conflict moves the
  sentence under Not confirmed. A conflict the model cannot quote is a counted doubt, not an action.
- Domain allow and deny lists, which already existed, are held the same way (results removed, a redirect off the list not
  read); the same Not confirmed list now says plainly which sentences code removed for a rule the person set.
- The same on the hosted version, in the plan.

**Still open.** The constraint check is a model's judgement with a quote to check, not a proof, and its error rate is not
measured (it needs labelled sentence-and-constraint pairs). It does not repair a sentence that breaks a constraint, it only
removes it. Page dates come from the page's own metadata (htmldate) and can be wrong or missing. The cost of the constraint
pass is not in the plan's estimate.

## 7. A model you host, with no API cost

**The gap.** Open-source research tools are asked, again and again, to run on a local model: 21 GPT Researcher, 5 Open Deep
Research and 8 STORM issue titles are about local models, and the two projects built for it, Local Deep Research (9,705 stars)
and local-deep-researcher (9,430 stars), are popular. GPT Researcher's local support is reported buggy. None of the closed
products can run on your machine.

**What was built.** [Run it on a model you host](../README.md#run-it-on-a-model-you-host): the vendored `llm` package is updated
to agentllm's `local:` and `compat:` providers, and the project is wired to them.

- Every role, or only some, can be a model on Ollama, LM Studio, llama.cpp or vLLM (`local:<model>`, `LOCAL_LLM_BASE_URL`), or
  any OpenAI-compatible gateway (`compat:<model>`): `DEEP_RESEARCH_MODEL`, `--model`, the per-role variables and flags.
- A local role needs no key, never receives the OpenAI key, and costs nothing: the plan, the receipt, the Markdown export and the
  command line say "local model, no API cost", a spend cap works, and a server set up for a local model starts for real research
  instead of the demo.
- `serve` and `ask` ask the model server before a run, and say in a sentence what is missing.
- The checker, the re-check and the MCP server's checker can all be a local model.

**Still open.** No model server is installed on the build machine, so every test runs against a fake OpenAI-compatible server:
how a real local model researches is not measured, nor is the checker's error rate on one (`eval calibrate` was not run). Weak
local models fail at the searchers' tool calls, which the README says. The hosted version does not offer local models: it
calls Anthropic with the visitor's key and nothing else.
