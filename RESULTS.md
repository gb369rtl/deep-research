# Results

Only measured numbers go in this file. Anything not yet measured says so, with the reason.

## Check my draft (2026-12-01)

Properties of the build after adding Check my draft, on the Linux server below (amd64, shared with other work). No model was called: the checks below are the word match, and the judged path ran against scripted models and a local fake of the Anthropic API.

| What | Result |
|---|---|
| Test suite | 239 of 239 passed on PostgreSQL 19 and 239 of 239 on SQLite (Python 3.14.10); 180 before this work, 59 added (16 reading drafts, 16 the check and the word match, 9 the exports, stores, service and command line, 6 the web app's routes, 8 the hosted version, 3 the front door and the recorded check, 1 the parsing lock), none of the 180 changed or removed |
| The example draft (word match, no model) | an invented memo citing five real public pages, checked from this server: of 8 citations, 4 came out "words found" (the three that copy their sources' facts and the exact quote), 3 "partly" (a figure changed from 1.1 to 0.8 percent, "thirty times" that no source states, and a finding turned round, which the word match can see only as partly there), 1 "could not read the source" (HTTP 404); the one uncited figure was flagged. Recorded in `replay/data/check-example.json` |
| Memory, two checks at the cap at once | the hosted container (`PUBLIC_MODE=1`) held to 600 MB with a read-only root; two visitors each checked a draft citing 30 large Wikipedia articles, at the same time (60 pages read and stored): idle 107.1 MiB (`docker stats`; cgroup 111.1 MiB), cgroup peak 446.7 MiB, 168.4 MiB after both ended. Under the 600 MB target, so the hosted cap stays at 30 sources |
| A crash found and fixed | the first browser test of a check killed the hosted server with `malloc_consolidate(): unaligned fastbin chunk detected`. Reduced to trafilatura: four threads extracting four public pages aborted the process in 2 of 3 runs ("free(): invalid pointer", "double free or corruption"), one thread never. With page parsing behind a process-wide lock, 4 of 4 runs of 25 rounds finished clean. Downloads still overlap |
| A visitor's journey | the hosted form, the example draft, the check followed to its result, a mark opened in the margin: no console error or failed request at 1440 px or 390 px |
| Time per check | not measured yet (shared machine) |
| The checker's error rate on drafts | not measured yet: needs labelled claim-and-source pairs and a model key (`eval calibrate`) |

## Your own files as the only sources (2026-12-05)

Properties of the build after adding "Only my files", on the Linux server below (amd64, shared with other work). No model was called: runs used the scripted stand-in.

| What | Result |
|---|---|
| Test suite | 265 of 265 passed on PostgreSQL 19 and 265 of 265 on SQLite; 252 on `main` before this feature, 13 added (7 on reading and enforcing files, the web app and the command line, 2 the hosted version's limits, 2 the hosted memory budget and its release, 1 the bound on merging copies, 1 passages for text ending in spaces) |
| A quadratic merge, fixed | the step that points a copy's passages at the original's compared each passage of a copy with every passage of the original, tokenising the original again each time: two identical 2 MB files took 80 s and six never finished within the hosted 10-minute limit. Now identical passages are found by their text and any other is compared only with the original's passages that share the most five-word sequences. A test bounds it: three copies of a 240-passage document, one with a note appended and one with every passage reworded, take at most 6 tokenisations per passage (it took 115,683 for 720 passages before), and each passage maps to the one it came from. The six 2.8 MB PDFs (9,000 passages) now go from question to report with the stand-in without reaching the limit. Seconds are not published: not measured yet (shared machine) |
| Memory, in the hosted container | held to 600 MB with a read-only root, 16 MB `/tmp`. Idle 95.7 MiB (`docker stats`; cgroup 97.1 MiB, cgroup peak 111.5 MiB). Before any cap on files in all, two visitors each uploading six 2.8 MB PDFs and running on them at once: cgroup peak 424.8 MiB, 386 MiB left while their sessions were held, which would fill 600 MB with four such visitors. So the server now holds 24 MB of uploads in total |
| Memory at the worst case the cap allows | one visitor holding two files (5.6 MB), one running on six files (17 MB) and one checking a draft that cites 30 large Wikipedia articles, the last two at once: all three runs finished; cgroup peak 530.0 MiB, 97 to 120 MiB before the run, 219.5 MiB afterwards with the two uploads still held. Under 600 MB, with 70 MiB to spare |
| A visitor's journey | the hosted plan page, "Only my files", two files chosen, the search started and the report opened at 1440 px and at 390 px: no console error or failed request; the sources list shows "your file, stored ..." and the receipt "Read: only your 2 files" |
| Time per run on files | not measured yet (shared machine) |
| Whether the gate misses a claim in a connecting sentence | not measured yet: needs labelled sentences and a model key |

## The export pack (2026-12-05)

Properties of the build after adding the single HTML file, the Word file, BibTeX, RIS and the claims CSV, on the Linux server below. No model was called.

| What | Result |
|---|---|
| Test suite | 278 of 278 passed on PostgreSQL 19 and 278 of 278 on SQLite; 265 before this feature, 13 added (the new `test_exportpack.py`) |
| Size of each file for the recorded real run (`replay/data/ff96bd1f58ee.json`: 92 sentences, 6 pages) | single HTML 247 KB, Word 22 KB, claims CSV 138 KB (one row for each of the report's citations), BibTeX 2 KB, RIS 2 KB. Built with `deep-research export --from`, no database |
| The single HTML file opened from disk (`file://`) in Chromium | at 1440 px and 390 px: the margin opened a cited passage with the checked words highlighted, no request was made to anything, no console error or failed request |
| The Word file | opened by python-docx (60 paragraphs, styles Title, Quote, Heading 1 found); each footnote reference has its note and every style it uses is defined (a test). Not opened in Word itself: not measured yet |
| In the hosted container | idle 96.6 MiB (`docker stats`). Two visitor sessions each took away all six files through the browser (a stand-in run's: HTML 51 KB, Word 4.9 KB, CSV 2.3 KB, BibTeX 1.2 KB, RIS 1.1 KB, Markdown 2.3 KB): cgroup peak 126.2 MiB, 112.4 MiB after. No console error at 1440 px or 390 px |
| Time to build a file | not measured yet (shared machine) |

## Re-checking a saved report (2026-12-05)

Properties of the build after adding `recheck`, `watch` and the web app's and the hosted version's re-check, on the Linux server below. No model was called: the re-checks below are the word match and the quoted words.

| What | Result |
|---|---|
| Test suite | 291 of 291 passed on PostgreSQL 19 and 291 of 291 on SQLite; 278 before this feature, 13 added (10 in `test_recheck.py`, 3 in `test_recheck_web.py`) |
| The recorded real run re-checked against the live pages, seven days after it was made (`replay/data/ff96bd1f58ee.json`: 92 cited claims, 6 pages: 3 Wikipedia articles, the Department of Labor's history page, a Bureau of Labor Statistics report, one more Wikipedia article) | 5 of the 6 pages had every cited passage still on them word for word; Wikipedia's article on the Fair Labor Standards Act had changed: 1 of its 4 cited passages was no longer there word for word. Of 92 claims, 86 were unchanged and 6 were checked again, and all 6 were still supported (the words the original check had quoted are still on the page); no claim was weaker, unsupported or without its source. The same on the hosted container from an uploaded `run.json`, desktop and phone |
| Memory, in the hosted container | idle 97.7 MiB (`docker stats`); two visitors each re-checking that run (6 live pages each): cgroup peak 210.8 MiB, 133 MiB after. No console error at 1440 px or 390 px |
| Time to re-check | not measured yet (shared machine) |
| How often a re-check misses a claim that no longer holds | not measured yet: needs reports whose sources changed in known ways, and the word match cannot see a negation |

## A recency window and constraints (2026-12-05)

Properties of the build after adding the recency window and the constraint check, on the Linux server below. No model was called: the supervisor, the searchers and the checker were scripted, and the stand-in models of the hosted version.

| What | Result |
|---|---|
| Test suite | 312 of 312 passed on PostgreSQL 19 and 312 of 312 on SQLite; 291 before this feature, 21 added (12 in `test_recency.py`, 9 in `test_constraints.py`) |
| The recency window, against a scripted web of three pages (published 2026, 2019, undated) | with a window of 2025: the 2019 result never reached the searcher, its page was never opened, the report cited the other two, and the receipt and the sources list said the undated page's date was unknown. The release gate, tested alone, removed a sentence citing only a 2019 page, kept one citing it beside a 2026 page, and kept one citing a page published in 2019 and updated in 2026 |
| The constraint check, against a scripted checker | with the constraints "remote" and "under $20" and a page saying "It costs $45 a month.": the sentence leaves the report and is listed under Not confirmed with the constraint and the quoted words; a violation whose quote is not in the sentence or its passages moved nothing and was counted as a doubt; with no constraints no model call was made |
| A defect found by driving the hosted version in a browser | typing a constraint in the stand-in's plan made the run fail while checking, because the stand-in's scripted checker did not know the constraint pass's request. It now answers it (the invented sample breaks no requirement), and a failing model call in the pass is a line in the receipt, not a failed run (a test for each) |
| In the hosted container | idle 97.8 MiB (`docker stats`); a stand-in run with a window and a constraint: cgroup peak 133.9 MiB. The plan's new fields and the receipt's new rows, at 1440 px and 390 px: no console error |
| How often the constraint check wrongly moves a sentence, or lets a violation through | not measured yet: needs labelled sentence-and-constraint pairs and a model key |
| Cost of the constraint pass on a real run | not measured yet: it needs a real run (about one checker call for every eight sentences) |

## A model you host (2026-12-05)

Properties of the build after updating the vendored `llm` package to agentllm `244e241` (from `ac3a697`: the `local:` and `compat:` providers, streaming, a usage record that says whether a call was billed) and wiring it in, on the Linux server below. No model server is installed on this machine, so nothing below used a real local model.

| What | Result |
|---|---|
| Test suite | 321 of 321 passed on PostgreSQL 19 and 321 of 321 on SQLite; 312 before this feature, 9 added (`test_local_model.py`); the vendored copy changed 9 source files and left the 312 passing |
| A call to a fake OpenAI-compatible server on 127.0.0.1 | `local:qwen3:8b` through the spend meter: 120 tokens in, 30 out, cost 0.0, billing "local", a $0.01 cap never touched; the request carried no `Authorization` header with the OpenAI key that was set in the environment |
| The check before a run | a server with the model: ready; a server without it: the sentence that names the model and the `ollama pull` that fixes it; a closed port: "No local model server at http://127.0.0.1:... Start one (with Ollama: `ollama serve`) or set LOCAL_LLM_BASE_URL ...", said once for four roles |
| A whole run with every role reporting itself as a local model (scripted) and a $0.01 spend cap | finished, cost 0.0, every role's usage recorded as local; the plan, the receipt and the Markdown export said "local model, no API cost" |
| A defect found on the way | the searcher's running total started as an API call's usage, so a local model's calls summed to "mixed"; it now starts as the kind of usage its model reports |
| In the hosted container (the image with the updated package) | idle 97.8 MiB (`docker stats`); a stand-in run: cgroup peak 138.0 MiB; the hosted version refuses a local model ("Choose one of the models offered."); no console error |
| How well a real local model researches; the checker's error rate on one (`eval calibrate`) | not measured yet: needs a model server (none is installed here) |

## First runs with real models (2026-11-27)

One question, four runs, over six public pages the run was told to read ("my sources": three Wikipedia articles, the Department of Labor's history of the minimum wage, a Bureau of Labor Statistics report, and Wikipedia's David Card article), on the Linux server below, through a local proxy that priced every call. This is one question, not the evaluation the table above describes; those numbers are still not measured.

Question: *How has the US federal minimum wage changed since 1938, and what does the evidence say about its effect on employment?* (`--prefer official --contested`).

| Run | Models | Spend cap | What happened | Cost |
|---|---|---:|---|---:|
| 1 | Opus 5.5 in every role but the checker (Haiku 5.5) | $2.40 | 8 sub-questions and a follow-up wave; stopped at the cap while still searching, before any writing. Findings kept, unchecked. | $2.01 |
| 2 | Opus 5.5 supervisor and writer; Haiku 5.5 searchers and checker | $0.45 | Searching cost $0.11; stopped before writing, because the writer call's worst case ($0.95) would have passed the cap. | $0.11 |
| 3 | as run 2 | $1.10 | Wrote the report; the first check round passed 75 of 91 facts; stopped at the cap before the repair round, and **lost the checked draft** (shown only the findings). A bug, fixed the same day (README, departures). | $0.83 |
| 4 | as run 2, after the fix | $1.10 | Wrote the report; the first check round passed **114 of 137 facts** (83%); stopped at the cap before repair, and released the report with the 114 checked facts and the 23 unrepaired ones listed under "Not confirmed". | $0.94 |

**What these runs show:**
- **Reading only the listed pages works.** Every run read only the six pages; all 59 citations in run 4 point to them (50 to Wikipedia, 9 to the Department of Labor and BLS).
- **The source labels came out as the rules intend:** Wikipedia pages as "reference", the DOL and BLS pages as "official".
- **The contested-question rule fired.** The supervisor judged the question contested, one searcher looked for the strongest evidence against the main finding, and the report has an "Evidence against" section with it (the CBO's job-loss estimate for a $15 minimum, Neumark and Wascher's review, a New York study), and a "Where sources disagree" section.
- **The spend cap stops before passing, every time,** and says which call it refused and why. Its worst-case reservations are large: a writer call at Opus 5.5 prices reserved up to $0.95, about three times what the whole writing step then cost.
- **The estimate before the search was low.** Run 4 was estimated at "about $0.43, up to $1.00"; it cost $0.94 before stopping, with the repair round still to come.
- **The first check round failed 17% of the cited facts** (23 of 137; run 3: 16 of 91). This is the checker's (Haiku 5.5's) judgement, not audited by a person, and the repair rounds that would have tried to fix them did not run.
- **Two smaller faults the runs exposed, both fixed:** the receipt said "Search: tavily" for a run that read only listed pages, and "Cost: not known" because Haiku 5.5's cache prices were missing from the price table.

Reproduce run 4 (needs only `ANTHROPIC_API_KEY`; start PostgreSQL first, as in Quick start): `uv run deep-research ask "<the question>" --sources <the six URLs> --prefer official --contested --spend-cap 1.10 --supervisor anthropic:claude-opus-5-5 --searcher anthropic:claude-haiku-5-5 --writer anthropic:claude-opus-5-5 --checker anthropic:claude-haiku-5-5 --yes`. With a cap of $1.60 (run 6, below) one of the two repair rounds ran.

## A fifth run with real models, which failed (2026-11-28)

The same question, the same six pages and the same models as run 4, with a spend cap of $1.60 so that the repair rounds could run this time, on the Linux server below through the budget gate (`--prefer official --contested --spend-cap 1.60`, Opus 5.5 supervisor and writer, Haiku 5.5 searchers and checker).

| Run | Spend cap | What happened | Facts checked | Repaired | Removed | Time | Cost |
|---|---:|---|---:|---:|---:|---:|---:|
| 5 | $1.60 | Judged complex and contested; 6 sub-questions plus the search for evidence against; estimate "about $0.40, up to $0.79". The six pages were read and stored; 6 of the 7 searchers finished, with 99 findings. The seventh (Haiku 5.5) called `finish` with its findings as plain strings instead of objects with a claim and passage numbers, and the searcher crashed on them (`AttributeError: 'str' object has no attribute 'get'`). Nothing was written or checked. | 0 | 0 | 0 | 41 s | $0.08 |

- **Time** is from the run's creation to its last stored event (40.8 s); the command took 42 s. **Cost** is the budget gate's ledger for those 42 s: $0.0772, of which 2 Opus 5.5 calls (the supervisor's scope and plan) cost $0.0221 and 34 Haiku 5.5 calls (the searchers) $0.0552.
- **A second fault:** `ask` let the exception out, so the run stayed "searching" in the database with no cost recorded, where the web app would have marked it failed. Its failure and its cost were added to its record afterwards, from the log and the ledger, and the replay says so.
- **Both fixed the same day:** a finding that is not an object is now rejected like any finding that cites no passage (and findings sent as one JSON string are read); `ask` records an unexpected failure as a failed run with a sentence, its cost so far and the technical detail. `tests/test_malformed.py` replays the crash through `ask --sources --yes`; it fails on the old code with the same `AttributeError`.
- **The run after the fixes** was refused by the permission system in the session that made this one; with Geetam's approval it was then made from another session: run 6, below.
- The run's record (its findings, the passages they cite, the register and the plan as approved) is in [replay/data/aceb0cbb0b57.json](replay/data/aceb0cbb0b57.json) and replayed at https://gb369rtl.github.io/deep-research/.

## A sixth run with real models (2026-11-28)

The same question, the same six pages, the same models (Opus 5.5 supervisor and writer, Haiku 5.5 searchers and checker) and the same $1.60 cap as run 5, after its fixes, on the Linux server below through the budget gate, with Geetam's approval. Run `ff96bd1f58ee`.

| Run | Spend cap | What happened | Facts checked | Repaired | Removed | Time | Cost |
|---|---:|---|---:|---:|---:|---:|---:|
| 6 | $1.60 | Judged complex and contested; 7 sub-questions plus the search for evidence against, and the gap check added 3 follow-ups: 11 searchers. The first check round passed 81 of 101 cited facts and found the other 20 partly supported; the writer rewrote all 20, and the second check passed 11 of them. Stopped at the cap before repair round 2 (the next writer call could have cost up to $0.49, with $1.25 spent) and released the report: 92 facts, all supported, and the 9 unrepaired under Not confirmed. | 101, then 20 again | 11 | 9 | 5.3 min | $1.25 |

- **Cost:** $1.2477 in the budget gate's ledger (180 calls), the same as the run's own meter. The writer took $1.04 of it (two Opus 5.5 calls: the draft $0.70, the repair $0.34), the supervisor $0.10, the searchers $0.07 and the checker $0.04.
- **The estimate undershot.** Before the search it said about $0.44, up to $0.85 at the full budget; the run spent $1.25 and still stopped before its last repair round. Of the $0.81 gap, $0.69 is the writer: the estimate assumed about 26,000 prompt and 11,000 output tokens of writing for 8 searchers ($0.35), and the draft took 56,478 prompt and 20,851 output tokens, the repair 42,231 and 6,485 ($1.04). The rest is the gap check ($0.08 against $0.02 assumed) and the searchers and checker ($0.11 against $0.05: 11 searchers instead of 8, because the 3 follow-ups count only in the full-budget figure, and 121 checks against 32 assumed). The 147 findings the searchers returned all went to the writer. The estimate's token counts for writing are too low for a question this size.
- **The first check round failed 20% of the cited facts** (20 of 101, all partly supported), close to run 4's 17% (23 of 137). **One repair round recovered 11 of the 20**, the first measure with real models of what repair does, on one question. These are the checker's (Haiku 5.5's) verdicts, not audited by a person.
- **The cap held** and the stop during repair released the checked report, as built after run 3. All 51 cited passages come from the six listed pages: 42 from Wikipedia (reference), 9 from the Department of Labor and BLS (official). The report has 7 facts under Evidence against and 4 points under Where sources disagree.
- **Time:** 5.3 min (317 s) from the run's creation to its stop; the draft took about three of those minutes. Other work shared the machine, so the time is indicative only.
- The report as Markdown is in [results/ff96bd1f58ee.md](results/ff96bd1f58ee.md), the run's record in [replay/data/ff96bd1f58ee.json](replay/data/ff96bd1f58ee.json), and the run page is replayed at https://gb369rtl.github.io/deep-research/runs/ff96bd1f58ee/.

## A seventh real run, through the hosted version (2026-11-30)

The hosted version (`PUBLIC_MODE=1`) on the Linux server below, driven through its API as a visitor's browser drives it, with the budget gate's placeholder as the "visitor's key" (the gate held the real one). Claude Haiku 5.5 in every role, the hosted default; two of the six public pages of the earlier runs (the Department of Labor's history of the minimum wage and the BLS report on minimum wage workers in 2023); the same question; a spend cap of $0.10. Run `a60fabc36ef8`.

| Run | Spend cap | What happened | Facts checked | Repaired | Removed | Time | Cost |
|---:|---:|---|---:|---:|---:|---:|---:|
| 7 | $0.10 | The key check (the model list) passed. Judged complex and contested; 6 sub-questions plus the search for evidence against, and follow-ups from the gap check: 10 searchers, all within the two pages. Estimate before the search: about $0.05, up to $0.13. The first check round passed 28 of 30 cited facts and found 2 partly supported; after two repair rounds the report was released with 29 facts, all supported, and 1 removed. | 30 | 1 | 1 | 101 s | $0.056 |

- **Cost:** $0.0565 in the budget gate's ledger, the same as the run's own meter ($0.05649): searchers $0.035, writer $0.012, checker $0.008, supervisor $0.001. The estimate's typical figure ($0.05) was close this time, unlike run 6's writer on Opus 5.5.
- **What two pages can answer:** the report gives the nominal rates and coverage changes from 1955 to 2009 and the 2023 BLS figures, all cited to the two official pages, and lists under Not confirmed what the pages do not hold: the 1938 rate, real values, and every employment study, so "Evidence against" says nothing found argues against the main finding. That is the check working as designed on a narrow source list, not a finding about the minimum wage.
- **The visitor-key path held:** the page said "Live: Claude Haiku 5.5 on your key", the key was held only while the run worked, the session was ended afterwards and its data deleted, and the server's log holds no key and no page address.
- The report as Markdown is in [results/a60fabc36ef8.md](results/a60fabc36ef8.md). Its database was the session's, in memory, and is gone, as the hosted version intends; there is no replay of it.
- Time is indicative only: other work shared the machine.

## The hosted version (2026-11-30)

Properties of the build after adding the SQLite store, the SSRF guard, the hosted version (`PUBLIC_MODE=1`) and the "Try it live" front door, on the Linux server below.

| What | Result |
|---|---|
| Test suite | 180 of 180 passed on PostgreSQL 19 and 180 of 180 on SQLite (`uv run pytest`, and `DEEP_RESEARCH_TEST_STORE=sqlite uv run pytest`; Python 3.14.10); 109 before this work, 71 added (48 of them the SSRF guard, most a table of addresses and URLs; 16 the hosted version; 4 the SQLite store; 3 the front door and the pages' security policy), none of the 109 changed or removed |
| The key never written | a fake `sk-ant-test-...` key through a whole run against a local fake of the Anthropic API, a second key refused during planning with Anthropic's message repeating the key, and a third refused at the check: none of the three appears in the logs (captured at DEBUG), standard output or error, the session's database, any response body or header, any file written under the working directory or home, or the built replay site |
| Docker image | `deep-research:dev` from `python:3.14.10-slim-trixie` and uv 0.13.10: 552 MB on disk, the same image for self-hosting and the hosted version |
| Cold start (amd64) | `docker start` to `/healthz` 200 with `PUBLIC_MODE=1`: 1.82, 1.50 and 1.50 s; held to 2 CPUs and 600 MB: 1.50, 1.50 and 1.49 s; read-only root: 1.46 s. Indicative only: other work shared the machine |
| Cold start and memory (arm64) | the CI job on GitHub's `ubuntu-24.04-arm` runner built the image for linux/arm64 and started it with `PUBLIC_MODE=1` and a read-only root: `/healthz` 200 1.53 s after `docker start`, a stand-in run from question to report, 106.7 MiB (`docker stats`) after it. The same job on `ubuntu-latest` (amd64): 1.85 s, 106.7 MiB. One start each, on shared runners: indicative |
| Memory (amd64) | the container held to 600 MB with a read-only root, Chromium driving whole visitor sessions against a local fake of the Anthropic API, each a stand-in run then a key run over the six public pages: idle 92.6 MiB (`docker stats`; cgroup peak 108 MiB); one session peaked at 260 MiB; two sessions' runs at once peaked at 331 MiB; after five sessions 182.8 MiB. Before setting `MALLOC_ARENA_MAX=2` and trimming after a session ends, two at once peaked at 531 MiB and stayed at 515 MiB |
| Nothing written | with `--read-only --tmpfs /tmp` and all capabilities dropped, every session finished and `/tmp` stayed empty; the server's log held 151 lines of method, path, status and time, with no key, question or page address |
| A visitor's journey | home, a refused key, the stand-in from question to report with a passage in the margin, a key run from question to report, ending the session: no console error or failed request at 1440 px or 390 px (the one 404 logged is the deliberate visit to an ended session's page) |
| Limits | in the same runs, the sixth session's start was refused by the 10-runs-an-hour limit per address, as designed |

## Where things stand (2026-11-20)

The build is complete and tested, but **none of the system's own numbers has been measured yet**. Each needs real model calls and a search key, and no keys have been provided. Nothing below is an estimate. (This was the state on 2026-11-20. The first real-model runs, of one question, are in the block above; the rates in this table still need the evaluation.)

| Number (from DESIGN.md "How it is measured", as revised) | Value | Why it is not measured yet |
|---|---|---|
| Support rate, strict and lenient, with a 95% interval over questions | not measured | needs model and search keys, and a judge model from a second provider |
| Coverage (fact-stating sentences that carry a citation) | not measured | needs the same |
| Answer correctness on the 20 FRAMES questions | not measured | needs the same |
| Answer correctness on the owner's 20 questions | not measured | the 20 questions are still to be written by the owner |
| Checker calibration (accuracy, kappa, confusion matrix) | not measured | needs a model key; hand-labelled pairs are still to be made |
| Human audit agreement with the checker and the judge | not measured | needs finished runs, then a person to label a fifth of the sentences |
| Ablation: no check vs 0, 1 and 2 repair rounds | not measured | needs model keys |
| Cost and time per report, and cost per role | not measured | needs model and search keys |

## What has been measured

These are properties of the build, measured on the machine below. They are not results of the system.

| What | Result |
|---|---|
| Test suite | 26 of 26 passed in 19.2 s (`uv run pytest`, 2026-11-20, Python 3.14.10, PostgreSQL 19 in Docker) |
| Parallel searchers | 5 of 5 searches overlapped in time in the fan-out test (a search provider that records concurrent calls) |
| Public question set | 20 questions drawn from the 824 in FRAMES with a fixed seed, stored in `eval/questions/frames-20.jsonl` |

## Checks on the Linux server (2026-11-27)

Properties of the build after the product work (history, stop, export, configuration, Docker), on the second machine below. Still no number of the system itself: those need keys. No timing was measured here: other work shared the machine, so the suite's duration is left out on purpose.

| What | Result |
|---|---|
| Test suite | 48 of 48 passed (`uv run pytest`, Python 3.14.10, PostgreSQL 19 in Docker); 26 before this work, 22 added, none changed or removed among the original 26 |
| Parallel searchers | the fan-out test passed: 5 of 5 searches overlapped in time |
| Docker image | `deep-research:dev` built from `python:3.14.10-slim-trixie` and uv 0.13.10: 551 MB on disk (119 MB of compressed layers) |
| One-command start | `docker compose up --build` with no keys: both containers healthy, `GET /healthz` returned `{"status":"ok","database":"ok","mode":"demo","ready":true,...}` with HTTP 200 |
| First run in the container | a demo question went from plan to report: 3 pages read and stored, 3 facts released, the demo writer's planted false sentence removed and listed under Not confirmed. This checks the plumbing; the demo's models are scripted, so it is not a result |
| Missing keys | in the container with a placeholder model key and no search key, `/healthz` reported `"ready": false` and named `TAVILY_API_KEY`; `uv run deep-research serve` with no keys showed both missing variables on the form, and posting a question returned HTTP 503 without starting a run |

## Checks after the work on users' problems (2026-11-27)

Properties of the build after adding chosen sources, source labels, the evidence-against search, the estimate and spend cap, merging of syndicated copies and the consistency step, on the Linux server below. Still no number of the system itself: those need keys. No timing was measured: other work shared the machine.

| What | Result |
|---|---|
| Test suite | 84 of 84 passed (`uv run pytest`, Python 3.14.10, PostgreSQL 19 in Docker); 48 before this work, 36 added, none of the 48 changed or removed. 91 after the fixes the real runs led to later the same day |
| Docker image | `deep-research:dev` rebuilt from the same base and uv: 551 MB on disk |
| One-command start | `docker compose up --build` with no keys: both containers healthy; `GET /healthz` returned `{"status":"ok","database":"ok","mode":"demo","ready":true,"web_search":true,...}` |
| A model key and no search key | in the container with a placeholder `ANTHROPIC_API_KEY` and no search key: `/healthz` reported `"ready": true, "web_search": false` and named `TAVILY_API_KEY`; the home page said the server reads only pages you list, with the form enabled. No run was started with the placeholder key |
| A demo run in the container | a question the demo supervisor calls contested, with official sources preferred, forums avoided and a $1 cap: done, 3 facts released (1 under Evidence against), the planted false sentence removed, the republished copy of the survey merged into the original (chosen by rel=canonical), and the three citations labelled official, paper and news. This checks the plumbing; the demo's models are scripted, so it is not a result |
| Listed pages in the container | a run over two listed demo addresses, one of them missing, read the one and listed the other as unavailable on the report |
| Pages for the real-model check | fetched with the project's fetcher, robots.txt obeyed, all `ok`: Minimum wage in the United States (Wikipedia, 95 passages), Fair Labor Standards Act of 1938 (Wikipedia, 30), the US Department of Labor's minimum wage history (7, labelled official), the BLS report on minimum wage workers in 2023 (20, official), Minimum wage (Wikipedia, 74), David Card (Wikipedia, 15). The CBO's page on raising the federal minimum wage answered HTTP 403, so it is not in the list |

Not measured yet, added by this work (each needs real model calls):

| Number | Value | How it would be measured |
|---|---|---|
| Share of contested questions whose report has evidence against that survives the check | not measured | DeepTRACE-style debate questions through `eval run`, then counting the Evidence against sections |
| Run-to-run overlap of findings, sources and passages | not measured | `uv run deep-research eval consistency --n 5 --k 3` with model and search keys |
| Estimate against actual cost per report | not measured | the estimate each run keeps (`options.estimate`) against its recorded `cost_usd`, over the `eval run` questions |

## Checks after the replay work (2026-11-28)

Properties of the build after adding the run export, the replay site and the two fixes the fifth run led to, on the Linux server below. No number of the system itself, and no timing: other work shared the machine.

| What | Result |
|---|---|
| Test suite | 109 of 109 passed (`uv run pytest`, Python 3.14.10, PostgreSQL 19 in Docker; the same on GitHub Actions); 91 before this work, 18 added, none of the 91 changed or removed |
| Export | a demo run exported as JSON renders, from the file alone, byte for byte the page the app serves, and each margin passage equals the API's |
| Replay site | built from `replay/data` (about 0.3 MB): 11 pages and 3 Markdown files; 0 broken internal links or absolute paths, by the build's own check and by a crawl of the live site at https://gb369rtl.github.io/deep-research/; no console error or failed request on any page at 1440 px or 390 px |
| One-command start from a fresh clone | `git clone` from GitHub, then `docker compose up --build -d --wait` (PostgreSQL on port 8001): both containers healthy, `GET /healthz` returned `{"status":"ok","database":"ok","mode":"demo","ready":true,...}`, a demo question went from plan to report, and the fonts came from the app itself |
| Docker image | `deep-research:dev`: 552 MB on disk |

## Machines

Used for the build and the 2026-11-20 checks:

- CPU: 13th Gen Intel Core i5-13450HX, 10 cores, 16 threads
- Memory: 16 GB
- GPU: NVIDIA GeForce RTX 3050 6 GB Laptop GPU (not used by this project)
- OS: Windows 11 Home; Docker Desktop with Docker Engine 29.1.3
- Python 3.14.10; LangGraph 1.2.24; PostgreSQL 19 (`postgres:19-alpine`)

Used for the 2026-11-27, 2026-11-28 and 2026-11-30 blocks:

- CPU: AMD EPYC 9J14 96-Core Processor, 8 cores available (cloud virtual machine)
- Memory: 31 GB
- GPU: none
- OS: Ubuntu 24.04.5 LTS (Linux 7.0.0-1013-oracle); Docker Engine 29.10.1
- Python 3.14.10; LangGraph 1.2.24; FastAPI 0.165.0; PostgreSQL 19 (`postgres:19-alpine`)

## Models

The four real runs of 2026-11-27 and the fifth and sixth of 2026-11-28 (blocks above) used Claude Opus 5.5 and Claude Haiku 5.5, named per role there. The defaults for the evaluation are Claude Opus 5.5 for the supervisor, searchers and writer, and Claude Haiku 5.5 for the checker; the judge will be a model from another provider, named here when it runs.
