# Deep Research

See it: https://gb369rtl.github.io/deep-research/ (recorded runs, replayed)

A research agent that answers a question with a written report in which every sentence of findings cites a passage that was actually fetched and stored, and a separate check reads each sentence against that passage before the report is released. Anything the check cannot confirm is taken out and listed at the end, not left in. You ask in the browser, edit the plan and choose what it may read (the web, only some sites, or only pages you list) before any searching starts, see what it should cost and cap what it may spend, watch the searchers read, stop the run if you want, and take the finished report away as Markdown with numbered sources or as a PDF. Every source is labelled by type beside its citation, and a contested question gets a section for the evidence against.

<p><img src="docs/report.png" alt="A finished report: contents on the left; the text with numbered citations, each followed by its source type (official, paper, news); an Evidence against section; and the cited passage open in the margin with its source type and the checked words highlighted" width="74%"> <img src="docs/report-phone.png" alt="The same report on a phone, with the passage open as a sheet at the bottom" width="22%"></p>

The design this was built from is in [DESIGN.md](DESIGN.md). Where the build departs from it, the reason is under [Departures from the design](#departures-from-the-design). Measured numbers are in [RESULTS.md](RESULTS.md).

## The problem

People use AI deep-research tools to draft reports they will put their name to, and the citations are where the tools fail. An audit of deep-research modes found 12.5% to 97.5% of their statements unsupported by the sources they cited ([DeepTRACE, 2025](https://arxiv.org/abs/2509.04499)); 3% to 13% of the citation URLs that research agents produce never existed ([Rao et al., 2026](https://arxiv.org/abs/2604.03173)); and by June 2026 more than 1,000 US court cases involved AI-fabricated citations ([UNC Law Library](https://library.law.unc.edu/2026/06/handling-hallucinations-a-reflection/)). Checking each citation by hand costs about as much time as the research, so the check gets skipped.

| What users run into | Evidence | What deep-research does | Proof |
|---|---|---|---|
| A citation exists, but the page does not say what the sentence claims | 12.5–97.5% of statements unsupported in deep-research modes ([DeepTRACE](https://arxiv.org/abs/2509.04499)); 78–90% citation accuracy for the best agents ([DeepResearch Bench](https://arxiv.org/abs/2506.11763)) | A separate checker reads each claim against only its 1–3 cited passages and must quote the supporting words; code confirms the quote is in the passage. A failing sentence is rewritten or dropped, twice at most, then removed and listed under Not confirmed. | [test_checking.py](tests/test_checking.py): planted false sentences are removed. In [one real run](RESULTS.md#first-runs-with-real-models-2026-11-27) the checker (Haiku 5.5) failed 23 of 137 cited facts on its first round, and the released report held only the 114 that passed; the support rate over a question set is not measured yet |
| Invented links, titles and quotes | 3–13% of citation URLs invented ([Rao et al.](https://arxiv.org/abs/2604.03173)); over 1,000 US court cases ([UNC Law Library](https://library.law.unc.edu/2026/06/handling-hallucinations-a-reflection/)) | A searcher can open only an address a search returned or you listed; every page read is stored; the writer cites passage numbers, and code drops any number it was not given. | [test_writer.py](tests/test_writer.py), [test_searcher.py](tests/test_searcher.py) |
| Weak, SEO or machine-written sources, and no way to keep to trusted ones | About 16% of sources cited by AI search looked AI-generated ([Allaham and Diakopoulos, 2026](https://arxiv.org/abs/2605.23684)); Anthropic's early research agents "consistently chose SEO-optimized content farms" ([Anthropic](https://www.anthropic.com/engineering/multi-agent-research-system)) | Every source is labelled official, paper, news, reference, company, blog, forum or unknown by rules on its address and page (never a model), shown beside every citation with the rule that set it. The plan can prefer or avoid types, keep to some sites or off others, or read only pages you list. The labels are heuristics. | [test_labels.py](tests/test_labels.py), [test_sources.py](tests/test_sources.py) |
| One-sided answers to contested questions | 54.7–94.8% of answers to debate questions one-sided in deep-research modes ([DeepTRACE](https://arxiv.org/abs/2509.04499)) | The supervisor judges whether a question is contested, or you tick the box; one more searcher looks for the strongest evidence against the likely answer, and the report always has an "Evidence against" section, which says so when nothing was found. | [test_against.py](tests/test_against.py); in [the real run](RESULTS.md#first-runs-with-real-models-2026-11-27) the supervisor judged the question contested and the report carries the strongest contrary evidence it found. One-sidedness over a question set is not measured yet |
| Checking takes as long as the research | "the cost for verifying ... exceeds five or ten minutes" ([Hacker News](https://news.ycombinator.com/item?id=43603574)) | Each citation opens its stored passage in the margin with the checked words highlighted, its source type, fetch time and published date; the report exports as Markdown with numbered sources. | [test_api.py](tests/test_api.py), [test_export.py](tests/test_export.py). Reader time is not measured |
| The same question gives different findings each run | Variance 0.83 for findings and 0.62 for citations on a 0-to-1 scale ([Zhai et al., 2026](https://arxiv.org/abs/2602.23271)) | `deep-research eval consistency` runs each question k times and reports how much the findings, sources and passages overlap between runs. It measures the problem; it does not reduce it yet. | [test_consistency.py](tests/test_consistency.py). Not run with a real model yet |
| Cost you cannot see or bound | Multi-agent research uses about 15 times the tokens of chat ([Anthropic](https://www.anthropic.com/engineering/multi-agent-research-system)); open tools misreport cost ([GPT Researcher #1986](https://github.com/assafelovic/gpt-researcher/issues/1986), [#2251](https://github.com/assafelovic/gpt-researcher/issues/2251)) | An estimate on the plan before the search, labelled as one; a hard spend cap per run that reserves each model call's largest possible cost and stops cleanly when the next call could pass it, keeping what was gathered and, once a check round has finished, the checked report; every call costed as it is made. | [test_costs.py](tests/test_costs.py), [test_stopped_report.py](tests/test_stopped_report.py); [four real runs](RESULTS.md#first-runs-with-real-models-2026-11-27) each stopped before passing their cap ($0.11 to $2.01 spent), and the estimate before the search was low ($0.43 typical against $0.94 spent). Cost per finished report is not measured yet |
| Syndicated copies cited instead of the original | Perplexity Pro cited a copy for 3 of 10 Texas Tribune queries ([Tow Center, CJR](https://www.cjr.org/tow_center/we-compared-eight-ai-search-engines-theyre-all-bad-at-citing-news.php)) | Pages a run read with the same or nearly the same text are grouped; the report cites the original (the page the others name as canonical, else the earliest published) and lists where else the text was found. | [test_copies.py](tests/test_copies.py) |

### Not solved yet

- **Well-cited but wrong answers.** The check tests whether the passage supports the sentence, not whether the source is right. Answer correctness on the FRAMES questions is unmeasured; it takes `eval run` and `eval judge` with model and search keys.
- **The system's own rates.** Four runs of one question with real models are in [RESULTS.md](RESULTS.md#first-runs-with-real-models-2026-11-27); the support rate over a question set, the checker's false-accept rate, one-sidedness, run-to-run overlap and cost per finished report still need the evaluation (commands under [Measuring it](#measuring-it)), and answer correctness needs a search key.
- **Machine-written and content-farm pages.** The labels say what kind of site a page is on, not whether its text was written by a model. Detecting that needs a classifier with its own measured error rate.
- **Outdated information.** Published and fetch dates are shown with every passage, but a plan cannot ask for recent sources and nothing flags an old passage on a time-sensitive question. It would take a recency field in the plan and a check on passage dates.
- **Variance is measured, not reduced.** Making runs agree would take re-running from a stored page set and steadier models, then measuring the change with `eval consistency`.
- **Unmet constraints** ("remote only", "under $20") are not checked against the answer. It would take a pass after the citation check that tests each recommendation against the constraints in the question.
- **Paywalled and academic full text.** Such pages are skipped and listed as not read. Open-access lookup by DOI, or a folder of PDFs, would widen coverage.
- **Not a legal or clinical tool.** It reads the open web (or the pages you list), with no case-law or PubMed connector and no pinpoint citation formats.

The full evidence, with every source, is in [docs/user-problems.md](docs/user-problems.md). Its verdicts were written before the fixes above.

## Quick start

### With Docker (no keys needed)

```
docker compose up --build
```

Then open http://127.0.0.1:8000/. Compose starts the app and PostgreSQL 19, and the app reaches the database through `DEEP_RESEARCH_DSN`. With no search key and no model key set, the app starts the demo: an invented corpus served by a small web server inside the container, and scripted models for every role, so the first run works. Every page says it is the demo. For real research, set a model key (and a search key to search the web) in your shell or in `.env` (copy [.env.example](.env.example)) and run the command again. `docker compose down` stops it; your runs stay in the `pgdata` volume.

If port 8000 or 5432 is taken, set `DEEP_RESEARCH_PORT` or `DEEP_RESEARCH_PG_PORT`. `GET /healthz` returns JSON: whether the database answers, the mode, the search provider, whether web search is available, the model per role, and anything still missing (never a key).

### With uv

#### Requirements

- Python 3.14 and [uv](https://docs.astral.sh/uv/)
- PostgreSQL 17 or later (`docker compose up -d postgres` starts PostgreSQL 19 from `compose.yaml`), or no database server at all: `export DEEP_RESEARCH_DSN=sqlite:///research.db` keeps the runs in a SQLite file
- For real runs: a key for one model provider; to search the web as well, a key for one search provider

```
uv sync
docker compose up -d postgres
export DEEP_RESEARCH_DSN=postgresql://postgres:research@127.0.0.1:5432/research
```

#### Try it without any key

```
uv run deep-research demo
```

Then open http://127.0.0.1:8000/, ask anything, edit the plan and start the search. The demo serves a small invented corpus from a local web server and uses scripted models, so it needs no key. Everything else is real: fetching with robots.txt, the store, the parallel searchers, the source labels, the merging of a republished copy, the citation check, the repair and the pages. The plan editor offers the demo's own page addresses to try "Only pages I list". The scripted models are deterministic, not intelligent, and the corpus says on every page that it is invented.

#### Run it

```
export ANTHROPIC_API_KEY=...              # or another model provider, below
uv run deep-research serve                # the web app on http://127.0.0.1:8000/
uv run deep-research ask "your question" --sources URL [URL ...]   # research only these pages

export DEEP_RESEARCH_SEARCH=tavily        # to search the web as well: tavily, exa or brave
export TAVILY_API_KEY=...                 # EXA_API_KEY or BRAVE_API_KEY for the others
uv run deep-research ask "your question"  # one run in the terminal, printing the report as Markdown
```

A finished or stopped run can be taken away whole as JSON: `uv run deep-research export RUN_ID --out run.json` writes the question, the plan as proposed and as approved with the estimate shown, the options, every page read with its source type, the text of every cited passage, the findings, the report with each sentence's citations and check verdict, the evidence against, what was not confirmed, every check round's verdicts, the cost per role and the timings. The [replay pages](#replay-pages) are rendered from such files, with no database.

A model key is enough to research pages you list: the home page says web search is off, and the plan offers only "Only pages I list". If the model key is missing, the form says which variable to set and will not start a run, and `ask` prints the same sentence and exits. `ask` prints the plan and the cost estimate before it searches; without `--yes` it waits for you to accept or edit the plan.

### Replay pages

https://gb369rtl.github.io/deep-research/ shows recorded runs as static pages, in the app's own templates and stylesheet, with no server, database or key: each page says at the top that it is a recorded run, with its date and models, replayed and not live. The site is built from `replay/data`:

```
uv run deep-research replay --out _site    # then serve _site with any static file server
```

`replay/data/replays.json` lists what to show, in order. A run exported with `deep-research export` becomes its run page (the passages the margin opens are carried in the page), its plan as approved with the estimate shown (controls disabled), and its Markdown export; a run whose data is gone can be listed as the Markdown file it exported. The build fails on a broken internal link or an absolute path, and the Pages workflow (`.github/workflows/pages.yml`) rebuilds and publishes the site on every push to `main`. To add a run: export it into `replay/data`, add it to `replays.json`, push. Wikipedia text quoted in the margin is credited to its contributors under CC BY-SA 4.0, with links.

## Configuration

Settings come from the environment; keys are read only from there and never shown or stored. The new-run form lists the search provider and the model for each role (or that the demo is running), and so does `/healthz`.

| Variable | What it does | Default |
|---|---|---|
| `DEEP_RESEARCH_SEARCH` | Search provider: `tavily`, `exa` or `brave` | `tavily` |
| `TAVILY_API_KEY`, `EXA_API_KEY`, `BRAVE_API_KEY` | The key for the chosen search provider; without it, runs read only pages you list | none |
| `ANTHROPIC_API_KEY` | Anthropic models (the default for every role) | none |
| `OPENAI_API_KEY`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY` | OpenAI, Gemini and OpenRouter models, for roles set to them | none |
| `DEEP_RESEARCH_SUPERVISOR`, `DEEP_RESEARCH_SEARCHER`, `DEEP_RESEARCH_WRITER`, `DEEP_RESEARCH_CHECKER` | The model for a role, as `provider:model` | below |
| `DEEP_RESEARCH_DSN` | PostgreSQL address, or `sqlite:///path/to/research.db` to keep the runs in one SQLite file with no PostgreSQL | `postgresql://postgres:research@127.0.0.1:5432/research` (Compose sets its own) |
| `DEEP_RESEARCH_PORT`, `DEEP_RESEARCH_PG_PORT` | Host ports Compose publishes on 127.0.0.1 | `8000`, `5432` |

| Flag (`serve`) | What it does | Default |
|---|---|---|
| `--host`, `--port` | Where the web app listens | `127.0.0.1`, `8000` |
| `--supervisor`, `--searcher`, `--writer`, `--checker` | The model for a role, as `provider:model`; wins over the variables above | below |
| `--demo-without-keys` | Start the demo instead when no search or model key is set (the Docker image does this) | off |

| Flag (`ask`) | What it does |
|---|---|
| `--sources URL ...` | Read only these pages (up to 20), fetched once with robots.txt obeyed; needs no search key |
| `--allow SITE ...`, `--deny SITE ...` | Search the web, but read only pages on these sites, or never on these (`who.int`, `gov.uk`, `gov`) |
| `--prefer TYPE ...`, `--avoid TYPE ...` | Source types to open first, or (in a web search) not to read: `official`, `research`, `news`, `reference`, `company`, `blog`, `forum`, `unknown` |
| `--contested`, `--no-contested` | Look, or do not look, for evidence against the likely answer; by default the supervisor decides |
| `--spend-cap USD` | Stop before any model call that could take the run past this many US dollars |
| `--yes` | Accept the proposed plan without asking (it and the estimate are still printed) |

Each role can use a different model, written `provider:model`:

| Role | Default | Option |
|---|---|---|
| Supervisor | `anthropic:claude-opus-5-5` (Claude Opus 5.5) | `--supervisor` |
| Searchers | `anthropic:claude-opus-5-5` (Claude Opus 5.5) | `--searcher` |
| Writer | `anthropic:claude-opus-5-5` (Claude Opus 5.5) | `--writer` |
| Checker | `anthropic:claude-haiku-5-5` (Claude Haiku 5.5: its job is narrow) | `--checker` |

Providers: `anthropic` (`ANTHROPIC_API_KEY`), `openai` (`OPENAI_API_KEY`), `gemini` (`GEMINI_API_KEY`) and `openrouter` (`OPENROUTER_API_KEY`), for example `--checker openai:<model>` or `DEEP_RESEARCH_WRITER=openrouter:<vendor>/<model>`. The cost estimate and the spend cap use the prices in `src/deep_research/llm/prices.json`; a model with no price there gets no estimate, and a run that uses one cannot have a cap.

Search goes through Tavily, Exa or Brave, never through a model provider's own search tool: those return encrypted or shortened page content that cannot be stored and checked, and they would make each model search a different engine.

### Running on a remote server

The UI binds to localhost (Compose publishes it on `127.0.0.1` only). To use it from your own machine, forward the port over SSH and open http://127.0.0.1:8000/ locally:

```
ssh -L 8000:127.0.0.1:8000 user@host
```

There is no login, so do not expose it publicly.

## Using it

<img src="docs/home.png" alt="The home page in demo mode: the question box, a note that this server runs the demo with an invented corpus of five pages and scripted models, and the history of earlier questions with status, sources, cost and start time" width="60%">

- **Ask.** The home page has the question box, what the server researches with, and the history of earlier runs: the question, its status, the sources it read, its cost and when it started. Any run opens again, demo runs are marked, and the history is kept in PostgreSQL across restarts.
- **Plan.** The run pauses with a numbered plan; reword, reorder, add or remove sub-questions. Below the plan you choose, before anything is searched:
  - **Sources:** search the web (optionally only on some sites, never on others), or read only pages you list. Listed pages are fetched once, obeying robots.txt, then stored and cited like any page; the searchers search within them and nothing else.
  - **Evidence against:** ticked when the supervisor judged the question contested; tick or untick it yourself, and edit that searcher's sub-question.
  - **Source types:** prefer or avoid official, research, news, reference, company, blog, forum or unknown sources.
  - **Cost:** an estimate for the plan as edited (a typical figure and a full-budget one, model calls only), where it comes from, and a spend cap.
- **Watch.** The accession register fills in live as the searchers search and read, and the status line follows the writer and the check. A run with a cap says so.
- **Stop.** "Stop the run" ends it after the calls already under way return, and the run is recorded as stopped. The page says when and while doing what, then what you are looking at, in the same words as the Markdown export and the API's `outcome`:
  - Stopped before the citation check has finished its first round, it shows what was gathered: the searchers' findings so far (marked as unchecked, each opening its passage), the pages read, the register and the cost so far.
  - Stopped later, during checking or repair, it makes no further model call and releases the report with its usual sections, from the latest verdicts: every fact in it passed its check, and what failed and was not repaired, or was rewritten but not checked again, is under Not confirmed as "not repaired: the run stopped because you stopped it". A banner at the top says where it stopped and that the report may say less than a finished run would have.

  A run that reaches its spend cap ends the same way, says which call would have passed the cap, and lists unrepaired facts as "not repaired: the run stopped at its spend cap".
- **Read and export.** Each citation shows its source type and opens its passage in the margin with the checked words highlighted. The sources list gives each source's type and the rule that set it, and where else the same text was found. The receipt shows what the run read, the mix of source types cited, the estimate and the cap. The contents column offers the report as Markdown (numbered citations, and each number's source address, fetch time, published date and type) and "Print, or save as PDF", which prints the text in one column with full source addresses and no controls. A failed run says why in a sentence, with the technical detail folded away.

<img src="docs/plan.png" alt="The plan editor: the numbered plan, then Sources with Only pages I list chosen and five addresses filled in, Evidence against ticked with its sub-question, a table of source types with official preferred and forum avoided, and Cost with the estimate and a spend cap of 2.00 dollars" width="60%">

The plan step is also an API: `POST /api/runs/{id}/plan` with

```json
{"plan": ["sub-question", "..."],
 "sources": {"mode": "web", "allow": ["who.int", "gov"], "deny": ["pinterest.com"]},
 "prefer": ["official", "research"], "avoid": ["forum"],
 "contested": true, "against": "What is the strongest evidence against ...?",
 "spend_cap_usd": 3.0}
```

or `"sources": {"mode": "mine", "urls": ["https://...", "..."]}`. Every field but `plan` is optional, and a choice that cannot be used comes back as HTTP 400 with a sentence. While a run waits for its plan, `GET /api/runs/{id}` includes the estimate.

## How a run works

1. **Scope.** A supervisor restates the question and judges how much research it needs: simple, comparative or complex. The tier sets how many searchers run and how much each may search and read. It also judges whether the question is contested, and writes one sub-question that would find the strongest evidence against the likely answer.
2. **Plan.** It writes three to seven sub-questions. The run pauses so the person can edit them and choose the sources, the source types, whether to look for evidence against, and a spend cap.
3. **Your pages first.** In a run that reads only listed pages, each one is fetched once (robots.txt obeyed) and stored; a run where none can be read fails with a sentence saying why.
4. **Search, in parallel.** One searcher per sub-question, plus one for the evidence against on a contested question, all at once (LangGraph's `Send` fan-out). A searcher can search (the web, or within the listed pages), and open only addresses its searches returned. Results outside the chosen sites or of an avoided type are removed before it sees them; each result carries its source type, and preferred types come first. Every page it opens is stored in PostgreSQL with its text, a hash, the fetch time, its published and modified dates, its source type and its canonical address, split into passages of about 200 words. robots.txt is obeyed. Page text reaches the model only as escaped, quoted data; of a long page it sees the opening passages and those that best match its searches.
5. **Findings, not prose.** Each searcher returns short claims, each tied to the 1–3 passages that state it. A claim citing a passage the searcher was never shown is rejected.
6. **One gap check.** The supervisor looks at what was found and may send out at most one follow-up wave.
7. **Copies count once.** Pages with the same or nearly the same text are grouped, and findings that cite a copy are moved to the original's passages (see [copies.py](src/deep_research/copies.py) for the rule).
8. **Write.** The writer sees the findings and their passages, nothing else. Every fact it writes cites passages by number and carries a self-contained version of the claim; code drops any citation to a passage it was not given. What argues against the main finding goes in its own part.
9. **Check and repair.** A small checker model sees one claim and its passages and nothing else, and answers supported, partial or unsupported with the exact supporting words. Code confirms those words are really in the passage and records where. Sentences that fail go back to the writer to be rewritten or dropped, twice at most. What still fails leaves the report. A run stopped here (by you or its cap) once the first round has finished goes straight to release with what passed; a rewrite is released only after it has been checked.
10. **Release.** The report keeps its citations; the reader opens each passage in the margin with the checked words highlighted, its source, type, fetch time and published date. A contested question has an "Evidence against" section. A closing "Not confirmed" section lists what was searched for and not found, and what was found but not supported.

Every model call goes through a meter that records its cost from the price table as it is made. With a cap set, the meter first reserves the most the call could cost (its prompt at three characters a token, at the dearest input rate, plus its whole output allowance); if that could take the run past the cap, the call is not made and the run stops as if the person had pressed Stop. Before the first check round has finished, that leaves the findings; after it (say the draft passed its first check but the repair round's worst case would pass the cap), the report is released with what passed and the rest listed as not repaired, and the run is still recorded as stopped at its cap, with the figures.

## Measuring it

```
uv run deep-research eval questions --own eval/questions/own.jsonl   # 20 FRAMES questions + your own
uv run deep-research eval run [--spend-cap 5]                         # one research run per question
uv run deep-research eval judge --judge openai:<model>                # score with an independent judge
uv run deep-research eval ablate --judge openai:<model>               # no check vs 0, 1, 2 repair rounds
uv run deep-research eval planted --n 150                             # pairs with known labels
uv run deep-research eval calibrate --pairs eval/latest/planted_pairs.jsonl eval/questions/hand_labelled.jsonl
uv run deep-research eval consistency --n 5 --k 3 [--spend-cap 5]     # each of 5 questions 3 times: do the runs agree?
```

- **The judge is independent.** The in-run checker already filtered the report, so scoring with it would be circular. The judge is a model from a different family.
- **The checker is calibrated** on sentence–passage pairs with known labels: planted ones made from stored passages (a copied sentence, the same sentence with a number changed or a negation added, a sentence set against another page) and ones a person labels by hand.
- **Numbers have intervals.** Sentence-level rates are bootstrapped over questions, because sentences in one report are not independent.
- **A person audits a fifth of the sentences** from a CSV that shows no verdicts, and the agreement with the checker and the judge is reported.
- **Consistency is measured across repeated runs.** For every pair of runs of a question it reports the overlap of the pages cited, the passages cited and the facts released (two facts match when they state the same numbers and share 60% of their content words, a rough lexical match), and the variation, 1 minus the overlap, on the scale Zhai et al. use. It writes `consistency.jsonl` and `consistency-summary.json` and resumes where it stopped.

## Tests

```
uv run pytest
```

PostgreSQL runs in a throwaway Docker container (or set `DEEP_RESEARCH_TEST_DSN`, as CI does); `DEEP_RESEARCH_TEST_STORE=sqlite uv run pytest` runs the same suite on the SQLite store instead, and CI runs both. The tests use a local web of test sites and scripted models, and cover: robots.txt rules and errors, extraction and dates, PDFs, login walls and paywalls; findings tied to passages and a page that tries to steer the searcher; citations resolving to stored passages; five searchers running at once; planted false sentences caught and removed; the API from question to report; the measurement code; and the product around it: the history, stopping a run (and runs cut off by a restart), a stop or the spend cap during checking or repair releasing the checked report and never an unchecked rewrite ([test_stopped_report.py](tests/test_stopped_report.py)), the Markdown export and print stylesheet, missing keys named as variables, `/healthz`, and failures shown as sentences. They also cover the work against the problems above: site lists and "only pages I list" with no search key at all ([test_sources.py](tests/test_sources.py)), source labels and type preferences ([test_labels.py](tests/test_labels.py)), the evidence-against search and section ([test_against.py](tests/test_against.py)), the estimate and the spend cap with stand-in models priced as Claude Opus 5.5 and Haiku 5.5 ([test_costs.py](tests/test_costs.py)), syndicated copies ([test_copies.py](tests/test_copies.py)) and the consistency step ([test_consistency.py](tests/test_consistency.py)). And they cover the replay: a run exported as JSON renders, from the file alone, the same page and margin the app serves ([test_snapshot.py](tests/test_snapshot.py)); the replay site builds from the committed data with every link and asset resolving, no absolute path, the label on every page and the licence where Wikipedia is quoted ([test_replay.py](tests/test_replay.py)); and a searcher that sends its findings as plain strings no longer crashes the run ([test_malformed.py](tests/test_malformed.py)). CI (`.github/workflows/ci.yml`) runs them, then builds the image and checks that it starts in demo mode.

## Layout

```
src/deep_research/
  fetch/       fetcher, robots.txt, passages
  search/      Tavily, Exa, Brave, an offline search, and search within listed pages, behind one interface
  agents/      supervisor, searcher, writer, checker
  graph.py     the LangGraph run; checking.py adds check, repair and release
  options.py   what a person chooses for a run: sources, source types, evidence against, spend cap
  labels.py    source types from rules on the address and the page
  copies.py    syndicated copies: grouping and choosing the original
  costs.py     the estimate, the per-call meter and the spend cap
  store.py     PostgreSQL: runs, pages, passages, findings, claims, events
  sqlite_store.py  the same store on SQLite: a file, or memory (one per visitor in the hosted version)
  service.py   runs in the background: start, plan, stop, and runs cut off by a restart
  config.py    what the server researches with, and what to set when a key is missing
  explain.py   failures as sentences
  export.py    a run as Markdown with numbered sources
  snapshot.py  a run as JSON, and a read-only store over such files
  replay.py    the replay site: static pages of recorded runs, and its link checker
  pages.py     what the run page shows, from a store (the app's or a snapshot)
  api.py, web/ the API and the pages (Apparatus theme, with a print stylesheet)
  eval/        questions, judge, calibration, audit, ablation, consistency, statistics
  demo.py      the offline demo
  llm/         one interface over Anthropic, OpenAI, Gemini and OpenRouter (vendored)
Dockerfile, compose.yaml, .env.example   the one-command start
docs/user-problems.md                    the research behind "The problem"
replay/data/                             the recorded runs the replay site shows, and replays.json
.github/workflows/pages.yml              builds the replay site and publishes it to GitHub Pages
```

## Departures from the design

The design was reviewed against the state of the field in November 2026 before the build. These are the changes.

| Design | Build | Why |
|---|---|---|
| The checker's verdicts are the score | Scored by an independent judge from another model family; the checker is calibrated on labelled pairs | The checker filtered the report, so it cannot also grade it. |
| "Citation precision" | "Support rate" (strict and lenient), named as ALCE's citation recall | Reviewers who know ALCE or DeepResearch Bench would misread "precision". |
| One passage per sentence | One to three, checked together | Multi-hop sentences need more than one passage. |
| Fixed 4 searches and 6 pages per searcher | Tiered budgets by question type, plus one gap-check wave | Effort should scale with the question; reference systems iterate. |
| Search not specified | Tavily, Exa or Brave behind one interface; the runner fetches pages itself | Model-native search returns content that cannot be stored or checked. |
| "Page text has nothing to trigger" | Only addresses returned by search can be opened; page text is escaped and quoted; injection is tested | Injected text can bias findings and verdicts even without tools to call. |
| Fetching not specified | robots.txt per RFC 9309, an identifiable user agent, per-host pacing, PDFs | Polite and credible fetching. |
| One date per page | Published and modified dates kept apart | They are different facts, and the common extractor returns the modified one by default. |
| "Two sources disagree": no mechanism | The writer lists disagreements; each needs two cited sides | The design named the behaviour but not how. |
| "Could not confirm" | Split into "searched, not found" and "found, not supported" | Different failures with different fixes. |
| The checker checks the sentence | The checker checks a self-contained claim, and returns the exact supporting words | "It grew 20%" cannot be checked without its subject; the quote lets the reader see the evidence. |
| Measured on 40 questions, half from public sets | 20 FRAMES questions (fixed seed, spread across reasoning types) and 20 of the owner's | BrowseComp-Plus, the other suggested set, is built around its own fixed corpus and cannot be read through the dataset API at its size. |
| Most of the cost is the checker | Cost is reported per role | At current prices the small checker is a small share; the claim is measured, not assumed. |
| — | An ablation (no check, 0, 1, 2 repair rounds) | Shows what checking adds instead of asserting it. |
| — | An offline demo | Anyone can try the full flow without a key. |
| The API starts a run, streams progress and serves the report | It also lists past runs, stops a run, exports a report as Markdown and answers `/healthz` | A person has to find earlier runs, end one that is going nowhere, take the report away and know the server is configured. |
| A run ends done or failed | A run can also be stopped, by the person, by a restart or by its spend cap; what it stored is kept and shown, its findings marked unchecked (or, stopped after the first check round, its report: next row) | Stopping should not throw away pages already read and paid for. |
| A sentence the checker rejects twice is dropped and listed under Could not confirm; the report is released after check and repair | A run stopped (by the person or its spend cap) once the first check round has finished makes no further model call and releases the report from the latest verdicts: what passed stays; what failed and was not repaired, or was rewritten but not checked again (listed as it was when checked), goes under Not confirmed as "not repaired: the run stopped ..."; a banner says so, and the run stays recorded as stopped. A stop before that still shows only the findings | A real run passed 75 of 91 facts in its first check, then stopped at its cap before the repair round and showed only unchecked findings, throwing the 75 checked facts away. |
| — | Runs left unfinished when the server stops are marked stopped at the next start | The graph's checkpoints are in memory (LangGraph's `InMemorySaver`), so such a run cannot resume. A Postgres checkpointer would let it; not built. One server per database for the same reason. |
| — | Docker starts the demo when no key is set | The one-command start has to work for someone without keys, and say plainly that it is the demo. |
| Python not specified | Python 3.14.10 | 3.15.2 is newer, but zstandard (through LangGraph and LangSmith) has no 3.15 wheel for Windows yet. |
| In scope: public web pages; "a folder of PDFs" after the first version | The web, the web limited to or kept off chosen sites, or only the pages a person lists (no search key needed) | Professionals need research kept to sources they trust; the large tools already let users limit sites. Listed addresses come first; a folder of files is still to come. |
| A source that is itself wrong: "the reader can weigh it" | Every source is labelled by type by rules (not a model), shown with each citation, and the plan can prefer or avoid types | The reader cannot weigh what they cannot see; agents pick content farms when left alone. |
| Disagreements are reported when found | A contested question also gets a searcher for the evidence against and a section for it, even when empty | Answers to debate questions are mostly one-sided when nothing looks for the other side. |
| A run is capped by sub-questions, searches, pages and repair rounds | Also an estimate before the search and a hard spend cap; every call is costed as it is made | Counts of steps do not tell a person what a run will cost or stop it at a price. |
| — | Syndicated copies are merged before writing, and the original is cited | Copies make one source look like several and hide the original's date and publisher. |
| A searcher is shown a page's passages | Of a long page, the opening passages and the ones that best match its searches (15 at most) | Listed pages are often long articles whose answer is past the first 15 passages. |
| — | `ask` always pauses at the plan, printing it and the estimate, and goes on at once with `--yes` | The estimate has to be seen before anything is searched. |
| — | `eval consistency`: repeated runs and their overlap | Runs of one question vary; that is a number to measure, not assume. |
| — | `export` (a run as JSON) and `replay` (static pages of recorded runs, on GitHub Pages) | The build server goes away; a visitor should see real runs in the product's own pages without a server, a database or a key. |

## Status

| Stage | What | State |
|---|---|---|
| 1 | The fetcher and the store | done |
| 2 | One searcher | done |
| 3 | The writer, limited to passage numbers | done |
| 4 | The supervisor and the parallel fan-out | done; five searchers run at once |
| 5 | The checker and the repair loop | done; planted false sentences are caught and removed |
| 6 | The API and the report page | done |
| 7 | The question set and the score | machinery done; the measured run needs API keys, and 20 questions of the owner's own |
| — | The product around it: history, plan editing, live progress, stop, export, honest configuration, Docker, CI | done; see [RESULTS.md](RESULTS.md) for what was checked |
| — | Against users' problems: chosen sources, source labels, evidence against, estimate and spend cap, syndicated copies, a consistency measure | done and tested with stand-in models; chosen sources, labels, evidence against and the spend cap then ran with real models ([RESULTS](RESULTS.md#first-runs-with-real-models-2026-11-27)) |

## Known limits

- In the demo under Docker, a source's own address points at the corpus server inside the container, so following it from your browser fails; the stored passage in the margin, which is what the report cites, works. The same goes for the demo addresses the plan editor offers.
- One server per database: a server marks every unfinished run in its database stopped when it starts.
- Source labels are heuristics: a list of known sites, domain suffixes, a few path patterns and what a page declares about itself. Many pages come out "unknown", a government press release counts as official, and any page on a university domain counts as research.
- Pages you list are fetched by the server, including addresses on its own network. There is no login, so do not expose it.
- The spend cap errs on the safe side: it reserves each call's whole output allowance, so a run near its cap stops earlier than it strictly had to, and searchers near the cap wait for each other. It counts model calls only; the search provider bills separately. Until the server has finished runs with the same models, the estimate rests on assumed token counts.
- Copies are found among the pages of one run, not across runs, and only by their text.
