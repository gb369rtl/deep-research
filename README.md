# Deep Research

A research agent that answers a question with a written report in which every sentence of findings cites a passage that was actually fetched and stored, and a separate check reads each sentence against that passage before the report is released. Anything the check cannot confirm is taken out and listed at the end, not left in.

The design this was built from is in [DESIGN.md](DESIGN.md). Where the build departs from it, the reason is under [Departures from the design](#departures-from-the-design). Measured numbers are in [RESULTS.md](RESULTS.md).

## How a run works

1. **Scope.** A supervisor restates the question and judges how much research it needs: simple, comparative or complex. The tier sets how many searchers run and how much each may search and read.
2. **Plan.** It writes three to seven sub-questions. The run pauses so the person can edit them.
3. **Search, in parallel.** One searcher per sub-question, all at once (LangGraph's `Send` fan-out). A searcher can search, and open only addresses its searches returned. Every page it opens is stored in PostgreSQL with its text, a hash, the fetch time and its published and modified dates, split into passages of about 200 words. robots.txt is obeyed. Page text reaches the model only as escaped, quoted data.
4. **Findings, not prose.** Each searcher returns short claims, each tied to the 1–3 passages that state it. A claim citing a passage the searcher was never shown is rejected.
5. **One gap check.** The supervisor looks at what was found and may send out at most one follow-up wave.
6. **Write.** The writer sees the findings and their passages, nothing else. Every fact it writes cites passages by number and carries a self-contained version of the claim; code drops any citation to a passage it was not given.
7. **Check and repair.** A small checker model sees one claim and its passages and nothing else, and answers supported, partial or unsupported with the exact supporting words. Code confirms those words are really in the passage and records where. Sentences that fail go back to the writer to be rewritten or dropped, twice at most. What still fails leaves the report.
8. **Release.** The report keeps its citations; the reader opens each passage in the margin with the checked words highlighted, its source, fetch time and published date. A closing "Not confirmed" section lists what was searched for and not found, and what was found but not supported.

## Requirements

- Python 3.14 and [uv](https://docs.astral.sh/uv/)
- PostgreSQL 17 or later (`docker compose up -d` starts PostgreSQL 19 from `compose.yaml`)
- For real runs: a key for one model provider, and a key for one search provider

```
uv sync
docker compose up -d
export DEEP_RESEARCH_DSN=postgresql://postgres:research@127.0.0.1:5432/research
```

## Try it without any key

```
uv run deep-research demo
```

Then open http://127.0.0.1:8000/, ask anything, edit the plan and start the search. The demo serves a small invented corpus from a local web server and uses scripted models, so it needs no key. Everything else is real: fetching with robots.txt, the store, the parallel searchers, the citation check, the repair and the pages. The scripted models are deterministic, not intelligent, and the corpus says on every page that it is invented.

## Run it

```
export DEEP_RESEARCH_SEARCH=tavily        # or exa, or brave
export TAVILY_API_KEY=...                 # EXA_API_KEY or BRAVE_API_KEY for the others
export ANTHROPIC_API_KEY=...              # or another model provider, below
uv run deep-research serve                # the web app on http://127.0.0.1:8000/
uv run deep-research ask "your question"  # one run in the terminal, printing the report
```

Each role can use a different model, written `provider:model`:

| Role | Default | Option |
|---|---|---|
| Supervisor | `anthropic:claude-opus-5-5` | `--supervisor` |
| Searchers | `anthropic:claude-opus-5-5` | `--searcher` |
| Writer | `anthropic:claude-opus-5-5` | `--writer` |
| Checker | `anthropic:claude-haiku-5-5` | `--checker` |

Providers: `anthropic` (`ANTHROPIC_API_KEY`), `openai` (`OPENAI_API_KEY`), `gemini` (`GEMINI_API_KEY`) and `openrouter` (`OPENROUTER_API_KEY`). Keys are read only from the environment.

Search goes through Tavily, Exa or Brave, never through a model provider's own search tool: those return encrypted or shortened page content that cannot be stored and checked, and they would make each model search a different engine.

## Measuring it

```
uv run deep-research eval questions --own eval/questions/own.jsonl   # 20 FRAMES questions + your own
uv run deep-research eval run                                         # one research run per question
uv run deep-research eval judge --judge openai:<model>                # score with an independent judge
uv run deep-research eval ablate --judge openai:<model>               # no check vs 0, 1, 2 repair rounds
uv run deep-research eval planted --n 150                             # pairs with known labels
uv run deep-research eval calibrate --pairs eval/latest/planted_pairs.jsonl eval/questions/hand_labelled.jsonl
```

- **The judge is independent.** The in-run checker already filtered the report, so scoring with it would be circular. The judge is a model from a different family.
- **The checker is calibrated** on sentence–passage pairs with known labels: planted ones made from stored passages (a copied sentence, the same sentence with a number changed or a negation added, a sentence set against another page) and ones a person labels by hand.
- **Numbers have intervals.** Sentence-level rates are bootstrapped over questions, because sentences in one report are not independent.
- **A person audits a fifth of the sentences** from a CSV that shows no verdicts, and the agreement with the checker and the judge is reported.

## Tests

```
uv run pytest
```

PostgreSQL runs in a throwaway Docker container (or set `DEEP_RESEARCH_TEST_DSN`). The tests use a local web of test sites and scripted models, and cover: robots.txt rules and errors, extraction and dates, PDFs, login walls and paywalls; findings tied to passages and a page that tries to steer the searcher; citations resolving to stored passages; five searchers running at once; planted false sentences caught and removed; the API from question to report; and the measurement code.

## Layout

```
src/deep_research/
  fetch/       fetcher, robots.txt, passages
  search/      Tavily, Exa, Brave and an offline search, behind one interface
  agents/      supervisor, searcher, writer, checker
  graph.py     the LangGraph run; checking.py adds check, repair and release
  store.py     PostgreSQL: runs, pages, passages, findings, claims, events
  api.py, web/ the API and the pages (Apparatus theme)
  eval/        questions, judge, calibration, audit, ablation, statistics
  demo.py      the offline demo
  llm/         one interface over Anthropic, OpenAI, Gemini and OpenRouter (vendored)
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
| Python not specified | Python 3.14.10 | 3.15.2 is newer, but zstandard (through LangGraph and LangSmith) has no 3.15 wheel for Windows yet. |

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
