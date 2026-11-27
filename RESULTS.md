# Results

Only measured numbers go in this file. Anything not yet measured says so, with the reason.

## Where things stand (2026-11-20)

The build is complete and tested, but **none of the system's own numbers has been measured yet**. Each needs real model calls and a search key, and no keys have been provided. Nothing below is an estimate.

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
| Test suite | 84 of 84 passed (`uv run pytest`, Python 3.14.10, PostgreSQL 19 in Docker); 48 before this work, 36 added, none of the 48 changed or removed |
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

## Machines

Used for the build and the 2026-11-20 checks:

- CPU: 13th Gen Intel Core i5-13450HX, 10 cores, 16 threads
- Memory: 16 GB
- GPU: NVIDIA GeForce RTX 3050 6 GB Laptop GPU (not used by this project)
- OS: Windows 11 Home; Docker Desktop with Docker Engine 29.1.3
- Python 3.14.10; LangGraph 1.2.24; PostgreSQL 19 (`postgres:19-alpine`)

Used for both 2026-11-27 blocks:

- CPU: AMD EPYC 9J14 96-Core Processor, 8 cores available (cloud virtual machine)
- Memory: 31 GB
- GPU: none
- OS: Ubuntu 24.04.5 LTS (Linux 7.0.0-1013-oracle); Docker Engine 29.10.1
- Python 3.14.10; LangGraph 1.2.24; FastAPI 0.165.0; PostgreSQL 19 (`postgres:19-alpine`)

## Models

None yet. The defaults for the measured runs are Claude Opus 5.5 for the supervisor, searchers and writer, and Claude Haiku 5.5 for the checker; the judge will be a model from another provider, named here when it runs.
