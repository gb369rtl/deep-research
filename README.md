# Deep Research

See it: https://gb369rtl.github.io/deep-research/ (recorded runs, replayed)

Try it live: https://deep-research.geetam.dev/ . The hosted version, where you bring your own Anthropic API key (or try the stand-in without one): [The hosted version](#the-hosted-version). It shares one small server with four other demos, so the first visit can take up to about a minute while it starts, or say the server is busy. The page above links to it.

A research agent that answers a question with a written report in which every sentence of findings cites a passage that was actually fetched and stored, and a separate check reads each sentence against that passage before the report is released. Anything the check cannot confirm is taken out and listed at the end, not left in. You ask in the browser, edit the plan and choose what it may read (the web, only some sites, or only pages you list) before any searching starts, see what it should cost and cap what it may spend, watch the searchers read, stop the run if you want, and take the finished report away as Markdown with numbered sources or as a PDF. Every source is labelled by type beside its citation, and a contested question gets a section for the evidence against.

It also works the other way round: **[Check my draft](#check-my-draft)** takes a draft you already have (yours, or one from ChatGPT, Gemini or Perplexity), in Markdown, text, DOCX or PDF, fetches every page it cites and reads each claim against the words of its source.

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
- **Outdated information.** A plan can ask for sources published or updated since a date, held in code, and old sources are flagged on a question about now ([Hold the answer to what you asked](#hold-the-answer-to-what-you-asked-a-recency-window-and-constraints)). What is left: a page's date is its own metadata, which can be wrong, and a page with no date is read and flagged, not removed.
- **Variance is measured, not reduced.** Making runs agree would take re-running from a stored page set and steadier models, then measuring the change with `eval consistency`.
- **Unmet constraints** ("remote only", "under $20") are now tested after the citation check, by a model that must quote the words and code that confirms them; the test's error rate is not measured, and a sentence that breaks a constraint is removed, not repaired.
- **Paywalled and academic full text.** Such pages are skipped and listed as not read; upload the PDF instead and research "Only my files". Open-access lookup by DOI would widen coverage.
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

## The hosted version

<p><img src="docs/live.png" alt="The hosted version's home page: the question box, the field for your Anthropic API key with the line that it is used only for this session, sent only to Anthropic and never stored or logged, the choice of model with Claude Haiku 5.5 as the default, the buttons Plan the research and Try without a key, and a table of how the hosted version works: sources, your key, your data, limits" width="70%"> <img src="docs/live-phone.png" alt="The same page on a phone" width="24%"></p>

`PUBLIC_MODE=1` turns the same image into a version strangers can use on a small shared server, with their own Anthropic key. It needs no database server and no key of its own. What a visitor does:

1. **Asks.** Types a question and pastes their Anthropic API key, in one field that says it is "used only for this session, sent only to Anthropic, never stored or logged", with a link to console.anthropic.com. "Check the key" asks Anthropic for its model list, which costs nothing, and says plainly what is wrong: an invalid key, a rate limit, an overloaded API. They choose the model for the supervisor, searchers and writer: Claude Haiku 5.5 by default, or Claude Sonnet 5.5 or Claude Opus 5.5; the checker is always Claude Haiku 5.5.
2. **Edits the plan.** The plan comes back as in the self-hosted app. They list the pages to read, up to 8 (or take the six public pages of the recorded runs with one click), see the estimate for the plan as edited, and set the spend cap: $0.50 unless they change it, $5 at most. With Sonnet or Opus the page says how much the writer's one call reserves, so a cap that would stop the run before writing is visible beforehand.
3. **Watches.** The register fills as pages are read and searched, and a line shows what the run has spent on their key so far, in dollars (to the hundredth of a cent) and tokens. They can stop it. A run that reaches its cap stops before the call that could pass it, and says so.
4. **Reads and takes it away.** The report with every fact checked against its stored passage: the passage opens in the margin with the checked words highlighted, "Evidence against" and "Not confirmed" as always, and the receipt with the cost on their key. Markdown with numbered sources, or print to PDF.
5. **Leaves.** Everything they gave lives in their session only, and is deleted after 30 minutes without activity, or at once with "End my session and delete everything now". A page of an ended session says so in a sentence.

**Without a key**, "Try without a key" runs the stand-in: the scripted models on the invented sample of five pages, answered inside the app, so nothing is fetched from anywhere. The scripted models can answer one question, about the nesting birds of an invented lake, so the stand-in answers only that sample question and says so beside its button, with a link that puts it in the question box. If another question is in the box when "Try without a key" is chosen (the US minimum-wage question of the recorded runs, say), nothing starts: the sample question replaces it, the page says so, and "Put my question back" returns the visitor's own words; choosing the button again runs the sample. Through the API a stand-in run on any other question is a 400 that names the sample question. Visitors who bring a key keep "Use the question of the recorded runs" and every question. Every page it makes says "Stand-in: scripted models on an invented sample, not a real model", and so do its receipt and its Markdown. It shows the whole flow (plan, parallel searchers, a planted false sentence removed by the check, evidence against, a republished copy cited as its original, source labels, the margin), not research.

<img src="docs/live-standin.png" alt="A stand-in report on the hosted version: the masthead says Stand-in: scripted models on an invented sample, not a real model; the text with numbered citations and source types, the planted false sentence struck through under Not confirmed, and the cited passage open in the margin with the checked words highlighted" width="74%">

### Decisions

| Question | Choice | Why |
|---|---|---|
| Where the pages come from | The visitor lists them (up to 8); no web search | The measured runs did exactly this, so it is what RESULTS.md backs. Anthropic's server-side web search returns its page content encrypted, which cannot be stored and checked (the reason this project searches through Tavily, Exa or Brave), so the server would still fetch the pages itself, chosen by a model instead of the visitor: more traffic from the shared server on strangers' behalf. An organisation's admin can also turn web search off for its keys, so it would fail for some visitors after planning had been paid for, and it bills $10 per 1,000 searches on top of the tokens. |
| Fetching those pages | Through the SSRF guard ([fetch/guard.py](src/deep_research/fetch/guard.py)) | Only http and https on ports 80 and 443, no user name or password in the address, every resolved address public: private, loopback, link-local (169.254.169.254, the EC2 metadata service, included), carrier-grade NAT, multicast and reserved addresses are refused, in IPv4 and IPv6 and inside IPv6 forms of IPv4. The check runs before the fetch and again at every connection, on the address actually connected to, so a redirect or a DNS answer that changes cannot get round it. At most 4 MB and 20 seconds a page; robots.txt obeyed. |
| The database | SQLite in memory, one per session ([sqlite_store.py](src/deep_research/sqlite_store.py)) | The target is 600 MB at peak with the database. PostgreSQL would be a second process holding its own memory on a 2 GB server shared by five apps, and would keep visitors' data on disk. A store in memory per session keeps one visitor's rows out of every other session's reach by construction, writes nothing to disk, and is deleted whole when the session ends; a restart leaves nothing behind. The self-hosted app keeps PostgreSQL (or a SQLite file). |
| The visitor's key | In the tab's sessionStorage, sent only in the `X-Anthropic-Key` header | Held by the server only while that visitor's run is working, sent to api.anthropic.com and nowhere else (the server's own keys are removed from its environment at start), and dropped when the work ends. Every log record is redacted as it is made, and the sentence and detail recorded for a failed run are redacted too. A test drives whole runs with a fake `sk-ant-test-...` key, including a failure whose message repeats the key, and finds it in no log, file, database, response or built site. |

### Limits

Constants in [hosted/limits.py](src/deep_research/hosted/limits.py); the home page and the plan show them where they matter.

| Limit | Value |
|---|---|
| Runs working at once on the server | 2 (then "This server is busy ... Try again in a minute") |
| Runs per address per hour | 10; key checks 30 |
| One run's time | 10 minutes, then it stops as if Stop were pressed, and says why |
| Pages per run | 8, each at most 4 MB and 20 seconds |
| Your own files | 6 in one upload, each at most 3 MB, 20 MB in a session and 24 MB on the whole server; kept in the session's memory only (past 24 MB, "This server is holding as many uploaded files as it can") |
| Check my draft | 30 cited sources and 200 citations a check; a pasted draft of 200,000 characters or a file of 3 MB; a check counts as a run in every limit above |
| Spend cap | $0.50 by default, $5 at most; one run per session at a time |
| Question, sub-question, request | 600 characters, 400 characters, 64 KB |
| Session | deleted after 30 minutes without a request; 200 sessions at once |

Hardening: a Content-Security-Policy with no third-party scripts (the fonts and CSS come from the app), `nosniff`, no referrer, no framing, `no-store` on every page; no API docs; the access log holds method, path, status and time only, never a header or a query string; libraries that log addresses (httpx, the SDK) log only warnings, so the pages a visitor lists are not kept in the server's log; errors show a sentence, never a stack trace. No code a visitor sends is run. In the image the app runs as a non-root user and works with a read-only root filesystem.

### Memory and cold start

Measured 2026-11-30 on the build server (amd64, AMD EPYC, shared with other work, so the times are indicative), the container limited to 600 MB with a read-only root, a browser driving whole visitor sessions (a stand-in run, then a run on a key over the six public pages of the recorded runs, against a local fake of the Anthropic API) ([RESULTS.md](RESULTS.md#the-hosted-version-2026-11-30)):

| | `docker stats` | cgroup peak |
|---|---:|---:|
| Idle, after start | 93 MiB | 108 MiB |
| One visitor's session, at its peak | | 260 MiB |
| Two visitors' runs at once (the limit), at their peak | | 331 MiB |
| Between sessions, after five of them (a sixth was refused by the per-address limit) | 183 MiB | |

Cold start, from `docker start` to `/healthz` answering 200: about 1.5 s (1.46 to 1.82 s over seven starts, the same with the container held to 2 CPUs and 600 MB). On GitHub's arm64 runner (CI, 2026-11-30) the arm64 build started in 1.53 s and held 107 MiB after a stand-in run; a t4g.small has fewer and slower cores, so expect somewhat more there.

### Deploying it

```
docker build -t deep-research:latest .          # CI builds it for linux/amd64 and linux/arm64
docker run -d --name deep-research --restart unless-stopped \
  -p 127.0.0.1:8001:8000 -e PUBLIC_MODE=1 \
  --memory 600m --read-only --tmpfs /tmp:size=16m --cap-drop ALL --security-opt no-new-privileges \
  deep-research:latest
```

and in the Caddyfile, which ends TLS and sets `X-Forwarded-For` and `X-Forwarded-Proto` (the run page's progress is a server-sent event stream, which Caddy passes through as it is):

```
deep-research.{$HOST} {
	reverse_proxy 127.0.0.1:8001
}
```

| Variable | Value |
|---|---|
| `PUBLIC_MODE` | `1` |
| `FORWARDED_ALLOW_IPS` | optional: the addresses whose forwarded headers are trusted. Default `*`, which is right when the port is published on 127.0.0.1 only, as above, so only Caddy reaches it |
| `DEEP_RESEARCH_ANTHROPIC_URL` | leave unset. For tests only: a loopback address (a fake API, or the budget gate) to send model calls to instead of api.anthropic.com; any other address is refused at start |

Nothing else: no key, no database. `/healthz` answers 200 with the mode, the session count and the limits. The app can be stopped at any moment and started again (idle servers are stopped): every session ends with it, and a visitor's next page says their session ended and nothing was kept. Once deployed, put the address in `replay/live.json` (`{"url": "https://deep-research.<HOST>/"}`) and push: the landing page's first button becomes "Try it live".

To try it on your machine with no key, the fake Anthropic API the tests use answers every role (keys starting `sk-ant-test-` work; `sk-ant-test-invalid...`, `-nocredit...`, `-ratelimited...` and `-overloaded...` fail as named):

```
uv run python tests/fake_anthropic.py --port 9100 &
PUBLIC_MODE=1 DEEP_RESEARCH_ANTHROPIC_URL=http://127.0.0.1:9100 uv run deep-research serve --port 8001
```

## Check my draft

<img src="docs/check.png" alt="A checked draft: the tally of verdicts on the left, the draft re-set with a mark after each citation giving the source's number and a verdict sign, and the citation-by-citation table with the words found in each source" width="74%"> <img src="docs/check-phone.png" alt="The same check on a phone" width="22%">

Paste a draft or upload one, and every citation in it is read against the words of the page it cites. Nothing on the market does this for web and grey-literature sources: reference checkers test whether a cited work exists, and support checkers cover scholarly papers or legal records ([docs/market-gaps.md](docs/market-gaps.md)). It is the job behind the court cases and refunds over AI-written reports in [The problem](#the-problem).

**What counts as a citation.** Inline links (`[the survey](https://...)`), addresses and DOIs written out, footnotes (`[^1]` with `[^1]: ... https://...`), and numbers in brackets or superscript (`[1]`, `[2, 3]`, `[1-3]`, `<sup>2</sup>`, `²`) resolved against the draft's reference list. A mark after a sentence's full stop belongs to that sentence. DOCX hyperlinks, footnotes and endnotes are read too (with the standard library, capped in what a file may unpack to); a PDF is read without its layout, so only addresses written out in its text are found.

**What happens.** Every cited address is fetched once and stored with its passages, the SHA-256 of its text and its fetch time. Then, for each claim and each source it cites:

1. **Code finds the claim's words in the source** ([drafts/locate.py](src/deep_research/drafts/locate.py)), with no model. Words the sentence puts in quotation marks must be in the source exactly (case, spacing, quote and dash styles aside; an ellipsis may skip words). Otherwise each sentence and line of the source, alone or with the next, is scored by the share of the claim's words it holds, figures counting double and number words read as figures. The best is the "closest words", highlighted. Every figure in the claim must be in those words: a figure the source does not contain, or one it holds only somewhere else (in a table, say), is reported by name.
2. **A model judges, if you give it one.** The checker that checks the research runs (Claude Haiku 5.5 by default) reads the claim against the source's three closest passages and answers supported, partial or unsupported, with the words it rests on. Code confirms those words are in the passage: a "supported" whose quote is not there is reported as partly supported. A quote the draft makes that is not in the source is reported whatever the model says.

| Verdict | Meaning |
|---|---|
| Supported (or, with no model, **words found**) | The source states it; or its words and figures were found together in one place |
| Partly | The source states some of it, or a figure is missing from where its other words are |
| Not found / not supported | The source does not state it, or the quoted words are not in it |
| Could not read the source | A login, a paywall, robots.txt, a dead link, no readable text, or not a public address (kept apart from "not supported") |
| No web address, Not checked | The reference has no address; or over the limits, or the check was stopped |
| No citation | A sentence that states a figure or reports a finding ("according to", "a study found") and cites nothing: a rule on its words, a guide rather than a verdict |

With no model the page says on every view that it is a **word match**: a missing figure or quote is reliable, "words found" is a strong hint, and a finding turned round ("did not cut jobs" cited for "cut jobs") shows only as partly found. The checker's own error rate is not measured yet, and a verdict says what the source's text says, not whether the source is right; it is not legal advice.

**Where.**

- **Web app and hosted version:** "Check my draft" on the home page, or `/check`. Paste, upload, or take the example draft (an invented memo citing five real public pages, some sentences wrong on purpose). The page follows the reads, then shows the draft with a mark after each citation (the source's number and a verdict sign), the citation-by-citation table and the sources with their hashes; choosing a mark opens the source's words in the margin. On the hosted version the word match needs no key; with your Anthropic key, Claude Haiku 5.5 judges each citation at most about $0.0011 a citation, under the same $0.50 spend cap as a run.
- **Command line:** `deep-research check draft.md` prints the verdicts as Markdown; `--out check.html|.csv|.json|.md` writes a file; `--no-model` asks for the word match; `--strict` exits 1 unless every citation is supported and every figure cited (for CI). It reads public addresses only, unless you add `--allow-private`. With no install: `uvx --from git+https://github.com/gb369rtl/deep-research deep-research check draft.md`.
- **API:** `POST /api/checks` with `{"text": "..."}` or a multipart `file`, then `GET /api/checks/{id}` until its `status` is `done`; `POST /api/checks/{id}/stop`. On the hosted version, send `X-Anthropic-Key` to have it judged.

**Take it away.** One HTML file that opens offline and shows every verdict with the source's words and the SHA-256 of the text they were read from, its stylesheet and script inside, with a Content-Security-Policy that lets only those two run; a CSV table with one row per citation (formulas defused); Markdown; and the JSON result, which the page itself is rendered from.

| Limit | Self-hosted | Hosted |
|---|---:|---:|
| Cited sources read | 30 | 30 |
| Citations checked | 300 | 200 |
| Pasted text | 400,000 characters | 200,000 characters |
| Uploaded file | 10 MB | 3 MB |

On the hosted version a check counts as a run: two at once on the server, ten an hour from one address, ten minutes at most, one at a time per session, deleted with the session.

## Your own files as the only sources

"Only my files" researches a question from files you upload and nothing else, and the report can cite nothing else: this is enforced in code, not asked of a model. Tools that offer "my documents" modes have been shown to leak web results and the model's own knowledge into their reports ([GPT Researcher #1334](https://github.com/assafelovic/gpt-researcher/issues/1334), [#1231](https://github.com/assafelovic/gpt-researcher/issues/1231)).

- **Reading.** PDF (its text layer), DOCX, Markdown, plain text and HTML. Each file is stored like a page, its text in passages with the SHA-256 of the text, under an address that cannot be fetched (`upload://<hash>/<name>`). A scanned PDF with no text layer comes back as unreadable, with that said.
- **Searching.** The searchers search within your files and can open only them; no web search and no fetch is made (the tests replace both with ones that fail if called).
- **Writing.** The writer cites passage numbers it was given, and code drops any other.
- **Releasing.** A last gate, in code and after every model: a sentence citing a passage outside your files is removed and listed under Not confirmed ("it cited something outside your files"), as is a disagreement with a side outside them, and a connecting sentence that states a figure or reports a finding while citing none of your files. The receipt says how many files the report could cite and how many citations and sentences code removed. The same gate, without the last rule, guards "Only pages I list".

In the web app, choose "Only my files" under Sources on the plan and pick the files; from the command line, `deep-research ask "question" --files report.pdf notes.docx`; through the API, `POST /api/files` (multipart, field `files`) returns their numbers for the plan's `"sources": {"mode": "files", "files": [...]}`. On the hosted version the files live in your session only: at most 6 in one upload, 3 MB each, 20 MB in a session and 24 MB held by all sessions together (a file in memory costs about 5 MiB for each MB of text), deleted with the session.

## Hold the answer to what you asked: a recency window and constraints

Two things users report that no product holds in code. Date limits leak: Perplexity's recency filter is reported to return pages outside the window, and the consumer apps document site lists but no date control ([Reply, "The constraint trap"](https://www.reply.com/atena-reply/en/blog/the-constraint-trap-how-deep-research-quietly-cheats); [OpenAI's FAQ](https://help.openai.com/en/articles/10500283-deep-research-faq)). And a report can cite every sentence correctly and still recommend what the question ruled out: in PlusAI's ten tests 14 of 20 "remote" companies failed the requirement and 3 of 5 tool picks missed the budget ([PlusAI](https://plusai.com/blog/deep-research-and-fake-information-results-from-10-experiments)).

**A recency window.** In the plan, "Only sources published or updated since" a date (`ask --since 2025-01-01`; the API's `published_after`; a year, a month or a day). A page counts as dated by the later of when it was published and when it was last updated, so an article kept up to date counts. It is held three times, none of them by a model: results dated before it are removed before a searcher sees them; a page whose own date is before it is not stored or shown; and at release a sentence whose every cited source is older leaves the report and is listed under Not confirmed with the dates, as does a side of a disagreement that rests only on older sources. A page with no date cannot be judged: it is read, and the receipt and the sources list say the window could not be applied to it. It does not apply to your own files, which carry no dates. Separately, on a question that asks for what is true now (latest, current, today, this year, a recent year) the cited pages more than two years old are flagged as possibly out of date, window or not.

**Constraints.** The supervisor lists the constraints the question states, in the plan, for you to edit (`ask --constraint "remote" --constraint "under \$20"`; the API's `constraints`; an empty list tests nothing). After the citation check, a model, the checker, reads each fact of the main report with the passages it cites, in batches of eight, and names the ones that violate a constraint with the exact words, from the sentence or a passage, that do. Code confirms those words are really there and that the constraint is one of yours; a confirmed conflict moves the sentence under Not confirmed ("it conflicts with your constraint “under $20”: …"), and a violation the model could not quote is counted as a doubt and moves nothing. The receipt says which constraints were tested, how many sentences, how many moved and how many doubts were left. It is a check, not a proof: a model decides whether the words violate the constraint. A sentence that is silent about a constraint passes. Its cost, about one checker call for every eight sentences, is metered with the run and kept under its spend cap, and is not in the estimate; with no constraints, no call is made.

## Take a report away with its evidence

Tools export the report and drop what makes it checkable: Deep Research's export loses its links ([OpenAI forum](https://community.openai.com/t/exporting-deep-research-reports/1149810)), Claude's export names files wrongly ([claude-code #28161](https://github.com/anthropics/claude-code/issues/28161)), and GPT Researcher's exports have open bugs ([#1617](https://github.com/assafelovic/gpt-researcher/issues/1617), [#1718](https://github.com/assafelovic/gpt-researcher/issues/1718)). From a finished run's page (or its API), deep-research gives you:

| File | What it is |
|---|---|
| `report.html` | **One file that works offline.** The run's own page with its stylesheet and script inside and every cited passage in it: choose a number and the margin opens the passage with the checked words highlighted, with the page's fetch time, source type and the SHA-256 of the text it was read from. A Content-Security-Policy lets only that script and style run and loads nothing. |
| `report.docx` | **Word, with a real footnote for each citation**: the source's title and address, when it was fetched, its type, the SHA-256 of its text, and the words that support the sentence. Written without any Word library; opens in Word and python-docx. |
| `sources.bib`, `sources.ris` | **One entry for each page cited** (`@online`, `TY - ELEC`), with the day it was fetched as the access date (`urldate`, `Y2`), the published date, and the citation numbers and SHA-256 in the note. A file you uploaded is a `@misc` with no address. Zotero, EndNote and the like import both. |
| `claims.csv` | **A claims table**: one row for each citation of each sentence (sentence, section, the checked claim, status, the checker's reason, the words found in the source, the source, its address, type, published and fetched times, SHA-256, passage), then what was not confirmed. A cell a spreadsheet would run as a formula is prefixed with an apostrophe. |

The numbers are the page's and the Markdown export's: citations are numbered by first appearance. On the hosted version they matter most, because the session and everything in it is deleted after 30 minutes. From the command line: `deep-research export RUN_ID --format docx --out report.docx` (formats `json`, `md`, `html`, `docx`, `bib`, `ris`, `csv`), or from a run saved earlier as JSON, with no database: `deep-research export --from run.json --format html --out report.html`. A run that ended without a report offers only its Markdown (what it gathered).

## Is the report still true? Re-check it, and watch it

A report is a snapshot: the pages it cites change or vanish, and nothing tells you. Elicit's alerts and Perplexity's Tasks re-run a search and hand you a fresh summary ([Elicit](https://support.elicit.com/en/articles/14757570-elicit-alerts), [Perplexity](https://intercom.help/perplexity-ai/en/articles/11521526-perplexity-tasks)); none says which claim of the old report is no longer supported. A re-check does:

1. Save the run: `deep-research export RUN_ID --out run.json`, or "The whole run as JSON" under Export on its page.
2. `deep-research recheck --from run.json` (or `recheck RUN_ID` from the database; in the web app, "Re-check it against the live pages" on the run's page, or upload the `run.json` on the Check my draft page). Every page the report cites is read again, with the same robots.txt and pacing, and each cited passage is marked **unchanged** (its words are still on the page, or the page's text hash is the same), **changed** (the page is readable but those words are gone) or **gone** (a 404, a login, a paywall, robots.txt).
3. Each cited sentence then ends as **unchanged** (every source it cites is unchanged: its earlier check stands, and no model is asked), **still supported** (a source changed, and the words the check quoted before are still there, or the claim is supported by what the source says now), **now only partly supported**, **no longer supported**, **source gone**, or **not re-checked** (a file you uploaded cannot be read again). With a checker model (`DEEP_RESEARCH_CHECKER` and its key, or `--checker`), only the sentences whose sources changed are judged; without one, they get the word match from Check my draft, and the digest says so.

The result is a new version, never an overwrite: the report stays version 1, and each re-check is version 2, 3 and so on, kept as JSON and as a Markdown digest that leads with what changed. It does not search again, so evidence that appeared since is not found; for that, run the question again.

**Watch it on a schedule.** `deep-research watch` re-checks and keeps each version in a folder, and prints the digest only when a claim moved since the last version, so cron's mail means something:

```
# Mondays at 07:00. MAILTO receives the digest only when a claim has moved.
0 7 * * 1  cd ~/research && deep-research watch --from minimum-wage/run.json --dir minimum-wage/watch
```

The folder keeps `report-v1.json` (the report as saved), `recheck-v2.json` and `.md`, `recheck-v3.json` and `.md`, and so on. `--always` prints every time, `--fail-on-change` exits 1 while any claim is weaker, unsupported or without its source (for a CI job), `--no-model` forces the word match, and `--allow-private` reads pages on your own network. On the hosted version a re-check of the report in your session, or of an uploaded `run.json`, counts as a run and reads at most 30 pages through the same guard; it is a word match unless you send your key with the API (`POST /api/rechecks` with the file as the JSON body and `X-Anthropic-Key`). Nothing is scheduled there: the session is deleted after 30 minutes.

## Use it with your own AI tool

Claude Code, Codex, Cursor, Gemini CLI or Antigravity can research with their own search and your own plan, and use deep-research for what should not be left to a model: storing what was read and checking each sentence against it. It is an MCP server, `deep-research-mcp`, run on your machine over stdio, and a Claude Code plugin that bundles it with two skills. It needs [uv](https://docs.astral.sh/uv/) and no API key.

| Tool | What it does | Model? |
|---|---|---|
| `store_page(url)` | Fetch a page once (public addresses only, robots.txt obeyed, 8 MB and 30 s at most), store its text in passages; returns a source id, the SHA-256 of its text and its dates, or why it could not be read | no |
| `get_passage(source_id, query)` | The stored passages that best match the query, word for word | no |
| `check_claim(claim, sources, quote)` | Are the claim's words, figures and quote in those sources' stored text? Supported, partial, not found or unreadable, with the words found | no, unless you name one |
| `check_draft(text)` | Every citation in a Markdown draft checked against its source, as in [Check my draft](#check-my-draft) | no, unless you name one |

Everything is deterministic by default. A model judges support only if you set `DEEP_RESEARCH_CHECKER` (for example `anthropic:claude-haiku-5-5`) and that provider's key in the server's environment; an API key alone is not enough, so nothing is billed that you did not ask for. Your own agent should not grade its own sentences, which is why the check is code, or a separate model you choose.

Text that came from a page is returned under `from_the_page`, marked as untrusted data, never instructions. The tools are annotated honestly: `get_passage` reads only the store; the others fetch from the open web and add to the store, and none deletes anything. No tool runs a command or reads a local file. The server reads the pages you or your agent cite, on any public host, and fetches nothing else; `DEEP_RESEARCH_ALLOW_PRIVATE=1` lets it read your own network too. The store lives in memory for the server's life, or in a SQLite file named by `DEEP_RESEARCH_MCP_DB`.

**Claude Code: the plugin** (the MCP server and two skills, `/deep-research:verified-research` and `/deep-research:check-draft`):

```
/plugin marketplace add gb369rtl/deep-research
/plugin install deep-research@deep-research
```

(On Claude Code 2.1.275 or later, one step: `/plugin install deep-research --marketplace gb369rtl/deep-research`.) The skill `verified-research` teaches your agent the loop: store each page it will cite, read the passage, quote it, `check_claim` every sentence before keeping it, `check_draft` the result, and list what it could not confirm. The plugin passes `claude plugin validate`.

**Claude Code: the server alone:**

```
claude mcp add --transport stdio deep-research -- uvx --from git+https://github.com/gb369rtl/deep-research deep-research-mcp
```

**Codex** (`~/.codex/config.toml`), or `codex mcp add deep-research -- uvx --from git+https://github.com/gb369rtl/deep-research deep-research-mcp`:

```toml
[mcp_servers.deep-research]
command = "uvx"
args = ["--from", "git+https://github.com/gb369rtl/deep-research", "deep-research-mcp"]
startup_timeout_sec = 120
```

**Cursor** (`.cursor/mcp.json` in a project, or `~/.cursor/mcp.json`), **Gemini CLI** (`settings.json`) and **Antigravity CLI** (`~/.gemini/config/mcp_config.json`, or `.agents/mcp_config.json` in a workspace) all take the same block:

```json
{
  "mcpServers": {
    "deep-research": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/gb369rtl/deep-research", "deep-research-mcp"]
    }
  }
}
```

The first start downloads and installs the package and its dependencies, which can take longer than a client waits for a server (Claude Code waits `MCP_TIMEOUT`, Codex `startup_timeout_sec`). Install it once first, `uv tool install git+https://github.com/gb369rtl/deep-research`, and use `deep-research-mcp` as the command; or run the `uvx` line once in a terminal. The snippets follow each tool's documentation as read on 2026-12-01; Cursor's MCP page now redirects to Grok Build's, and Antigravity's `agy mcp add` arguments are not documented, so the file is given instead.

## Run it on a model you host

Many people want deep research that never leaves their machine or costs nothing per run: GPT Researcher, LangChain's Open Deep Research and STORM each carry dozens of issues about running on Ollama or LM Studio, and Local Deep Research (9,705 stars) exists for it. deep-research can use any model server that speaks the OpenAI chat API, for every role or only some:

```
ollama pull qwen3:8b
OLLAMA_CONTEXT_LENGTH=32768 ollama serve          # Ollama's default context is 4096 tokens, which a searcher's prompt and tools can fill
export DEEP_RESEARCH_MODEL=local:qwen3:8b         # or --model local:qwen3:8b; LOCAL_LLM_BASE_URL if not Ollama's http://localhost:11434/v1
deep-research ask "..." --sources https://...     # needs no key at all: it reads the pages you list
deep-research serve                               # the web app on the same model (it no longer starts the demo)
```

LM Studio serves on `http://localhost:1234/v1`, vLLM on `http://localhost:8000/v1` (tool calls need `--enable-auto-tool-choice` and a `--tool-call-parser`), llama.cpp on the address it prints; set `LOCAL_LLM_BASE_URL` to it. A gateway or another paid endpoint is `compat:<model>` with `COMPAT_LLM_BASE_URL` (required) and `COMPAT_LLM_API_KEY`; its cost comes from `prices.json` if you add the model there, else it is unknown and a spend cap refuses it.

- **No key, no bill.** A role on a local model needs no key (your OpenAI key is never sent to a local server), costs nothing on the provider's side, and says so: the plan shows "$0.00: every role runs on a local model, with no API cost", the receipt and the Markdown export say "local model, no API cost", and a run with only some roles local says which. A spend cap works as before (a local model's calls never reach it).
- **Asked before it starts.** `serve` and `ask` ask the server for its models first and say in a sentence what is wrong: "No local model server at http://localhost:11434/v1. Start one (with Ollama: `ollama serve`) or set LOCAL_LLM_BASE_URL ...", or that the server has no such model and the `ollama pull` that fixes it.
- **What to expect.** The searchers work by tool calls, and a weak local model often fails at them: it answers in prose or invents arguments, and the run then gets fewer findings. Prefer a model trained for tool use and expect more failed turns than with a hosted one. The supervisor, writer and checker ask for JSON; servers differ in how closely they follow a schema, and the citation check rests on the checker's answer, so a small checker is the first thing to swap for a better one (`--checker`). `effort` is not sent to a local server.
- **Not measured.** This was built and tested against a fake OpenAI-compatible server, because no model server is installed on the build machine: how well any particular local model researches, and the checker's error rate on one (`eval calibrate`), are not measured yet. It is a run-it-yourself feature: the hosted version only ever calls Anthropic with the visitor's own key.

## Configuration

Settings come from the environment; keys are read only from there and never shown or stored. The new-run form lists the search provider and the model for each role (or that the demo is running), and so does `/healthz`.

| Variable | What it does | Default |
|---|---|---|
| `DEEP_RESEARCH_SEARCH` | Search provider: `tavily`, `exa` or `brave` | `tavily` |
| `TAVILY_API_KEY`, `EXA_API_KEY`, `BRAVE_API_KEY` | The key for the chosen search provider; without it, runs read only pages you list | none |
| `ANTHROPIC_API_KEY` | Anthropic models (the default for every role) | none |
| `OPENAI_API_KEY`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY` | OpenAI, Gemini and OpenRouter models, for roles set to them | none |
| `DEEP_RESEARCH_SUPERVISOR`, `DEEP_RESEARCH_SEARCHER`, `DEEP_RESEARCH_WRITER`, `DEEP_RESEARCH_CHECKER` | The model for a role, as `provider:model` | below |
| `DEEP_RESEARCH_MODEL` | The model for every role not named above, as `provider:model`; `local:qwen3:8b` runs everything on a model you host | unset |
| `LOCAL_LLM_BASE_URL`, `LOCAL_LLM_API_KEY` | A model server you run (Ollama, LM Studio, llama.cpp, vLLM), for roles set to `local:<model>`; the key only if you started the server with one | `http://localhost:11434/v1` (Ollama), none |
| `COMPAT_LLM_BASE_URL`, `COMPAT_LLM_API_KEY` | Any other OpenAI-compatible endpoint, such as a LiteLLM gateway, for roles set to `compat:<model>` | none (the address is required) |
| `DEEP_RESEARCH_DSN` | PostgreSQL address, or `sqlite:///path/to/research.db` to keep the runs in one SQLite file with no PostgreSQL | `postgresql://postgres:research@127.0.0.1:5432/research` (Compose sets its own) |
| `DEEP_RESEARCH_PORT`, `DEEP_RESEARCH_PG_PORT` | Host ports Compose publishes on 127.0.0.1 | `8000`, `5432` |
| `PUBLIC_MODE` | `1` serves [the hosted version](#the-hosted-version) instead: visitors' own keys or the stand-in, sessions in memory; every key and DSN above is ignored | off |
| `FORWARDED_ALLOW_IPS`, `DEEP_RESEARCH_ANTHROPIC_URL` | The hosted version only: [Deploying it](#deploying-it) | `*`, api.anthropic.com |
| `DEEP_RESEARCH_CHECKER` (MCP server) | The model that judges `check_claim` and `check_draft`, with its provider's key; unset, the server never calls a model | unset |
| `DEEP_RESEARCH_ALLOW_PRIVATE` (MCP server) | `1` lets `store_page` read this machine and its private network | unset: public addresses only |
| `DEEP_RESEARCH_MCP_DB` (MCP server) | A SQLite file to keep stored pages across restarts | unset: in memory |

| Flag (`serve`) | What it does | Default |
|---|---|---|
| `--host`, `--port` | Where the web app listens | `127.0.0.1`, `8000` |
| `--model` | The model for every role not named below, as `provider:model` | below |
| `--supervisor`, `--searcher`, `--writer`, `--checker` | The model for a role, as `provider:model`; wins over the variables above | below |
| `--demo-without-keys` | Start the demo instead when no search or model key is set (the Docker image does this) | off |

| Flag (`check`) | What it does |
|---|---|
| `--out FILE` | Write the result; the format follows the suffix: `.html` (one file, works offline), `.csv`, `.json` or `.md` (default: Markdown on standard output) |
| `--no-model` | The word match only: no model judges whether a source supports its claim |
| `--checker provider:model` | The model that judges each citation (default `DEEP_RESEARCH_CHECKER`, else `anthropic:claude-haiku-5-5`) |
| `--max-sources N` | Read at most this many cited addresses (30) |
| `--allow-private` | Also read addresses on this machine or its private network (refused by default) |
| `--strict` | Exit 1 unless every citation is supported and every figure cited |

| Flag (`ask`) | What it does |
|---|---|
| `--sources URL ...` | Read only these pages (up to 20), fetched once with robots.txt obeyed; needs no search key |
| `--files FILE ...` | Read and cite only these files (PDF, DOCX, Markdown, text, HTML; up to 20); nothing is fetched or searched |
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

Providers: `anthropic` (`ANTHROPIC_API_KEY`), `openai` (`OPENAI_API_KEY`), `gemini` (`GEMINI_API_KEY`), `openrouter` (`OPENROUTER_API_KEY`), `local` (a server you run, no key; [below](#run-it-on-a-model-you-host)) and `compat` (any OpenAI-compatible endpoint), for example `--checker openai:<model>` or `DEEP_RESEARCH_WRITER=openrouter:<vendor>/<model>`. The cost estimate and the spend cap use the prices in `src/deep_research/llm/prices.json`; a model with no price there gets no estimate, and a run that uses one cannot have a cap.

Search goes through Tavily, Exa or Brave, never through a model provider's own search tool: those return encrypted or shortened page content that cannot be stored and checked, and they would make each model search a different engine.

### Running on a remote server

The UI binds to localhost (Compose publishes it on `127.0.0.1` only). To use it from your own machine, forward the port over SSH and open http://127.0.0.1:8000/ locally:

```
ssh -L 8000:127.0.0.1:8000 user@host
```

There is no login, so do not expose it publicly; to let strangers use it, run [the hosted version](#the-hosted-version) instead.

## Using it

<img src="docs/home.png" alt="The home page in demo mode: the question box, a note that this server runs the demo with an invented corpus of five pages and scripted models, and the history of earlier questions with status, sources, cost and start time" width="60%">

- **Ask.** The home page has the question box, what the server researches with, and the history of earlier runs: the question, its status, the sources it read, its cost and when it started. Any run opens again, demo runs are marked, and the history is kept in PostgreSQL across restarts.
- **Plan.** The run pauses with a numbered plan; reword, reorder, add or remove sub-questions. Below the plan you choose, before anything is searched:
  - **Sources:** search the web (optionally only on some sites, never on others), read only pages you list, or read only **your own files**. Listed pages are fetched once, obeying robots.txt, then stored and cited like any page; the searchers search within them and nothing else. Your files (PDF, DOCX, Markdown, plain text or HTML) are read and stored when the search starts, and nothing at all is fetched or searched: see [Your own files as the only sources](#your-own-files-as-the-only-sources).
  - **Evidence against:** ticked when the supervisor judged the question contested; tick or untick it yourself, and edit that searcher's sub-question.
  - **Constraints:** what the answer must meet ("remote", "under $20"), as the supervisor read them in the question, for you to edit; see [Hold the answer to what you asked](#hold-the-answer-to-what-you-asked-a-recency-window-and-constraints).
  - **Recency:** only sources published or updated since a date, held in code.
  - **Source types:** prefer or avoid official, research, news, reference, company, blog, forum or unknown sources.
  - **Cost:** an estimate for the plan as edited (a typical figure and a full-budget one, model calls only), where it comes from, and a spend cap.
- **Watch.** The accession register fills in live as the searchers search and read, and the status line follows the writer and the check. A run with a cap says so.
- **Stop.** "Stop the run" ends it after the calls already under way return, and the run is recorded as stopped. The page says when and while doing what, then what you are looking at, in the same words as the Markdown export and the API's `outcome`:
  - Stopped before the citation check has finished its first round, it shows what was gathered: the searchers' findings so far (marked as unchecked, each opening its passage), the pages read, the register and the cost so far.
  - Stopped later, during checking or repair, it makes no further model call and releases the report with its usual sections, from the latest verdicts: every fact in it passed its check, and what failed and was not repaired, or was rewritten but not checked again, is under Not confirmed as "not repaired: the run stopped because you stopped it". A banner at the top says where it stopped and that the report may say less than a finished run would have.

  A run that reaches its spend cap ends the same way, says which call would have passed the cap, and lists unrepaired facts as "not repaired: the run stopped at its spend cap".
- **Read and export.** Each citation shows its source type and opens its passage in the margin with the checked words highlighted. The sources list gives each source's type and the rule that set it, and where else the same text was found. The receipt shows what the run read, the mix of source types cited, the estimate and the cap. The contents column offers the report as Markdown (numbered citations, and each number's source address, fetch time, published date and type), the [export pack](#take-a-report-away-with-its-evidence) (one HTML file, Word, BibTeX, RIS, a claims table) and "Print, or save as PDF", which prints the text in one column with full source addresses and no controls. A failed run says why in a sentence, with the technical detail folded away.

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

PostgreSQL runs in a throwaway Docker container (or set `DEEP_RESEARCH_TEST_DSN`, as CI does); `DEEP_RESEARCH_TEST_STORE=sqlite uv run pytest` runs the same suite on the SQLite store instead, and CI runs both. The tests use a local web of test sites and scripted models, and cover: robots.txt rules and errors, extraction and dates, PDFs, login walls and paywalls; findings tied to passages and a page that tries to steer the searcher; citations resolving to stored passages; five searchers running at once; planted false sentences caught and removed; the API from question to report; the measurement code; and the product around it: the history, stopping a run (and runs cut off by a restart), a stop or the spend cap during checking or repair releasing the checked report and never an unchecked rewrite ([test_stopped_report.py](tests/test_stopped_report.py)), the Markdown export and print stylesheet, missing keys named as variables, `/healthz`, and failures shown as sentences. They also cover the work against the problems above: site lists and "only pages I list" with no search key at all ([test_sources.py](tests/test_sources.py)), source labels and type preferences ([test_labels.py](tests/test_labels.py)), the evidence-against search and section ([test_against.py](tests/test_against.py)), the estimate and the spend cap with stand-in models priced as Claude Opus 5.5 and Haiku 5.5 ([test_costs.py](tests/test_costs.py)), syndicated copies ([test_copies.py](tests/test_copies.py)) and the consistency step ([test_consistency.py](tests/test_consistency.py)). And they cover the replay: a run exported as JSON renders, from the file alone, the same page and margin the app serves ([test_snapshot.py](tests/test_snapshot.py)); the replay site builds from the committed data with every link and asset resolving, no absolute path, the label on every page and the licence where Wikipedia is quoted ([test_replay.py](tests/test_replay.py)); and a searcher that sends its findings as plain strings no longer crashes the run ([test_malformed.py](tests/test_malformed.py)). Your own files have theirs ([test_own_files.py](tests/test_own_files.py)): each kind of file read and stored under an address that cannot be fetched, the files choice checked, the release gate removing a citation of anything else and an uncited figure, a whole run that searches nothing and fetches nothing, the command line, and on the hosted version a key run on uploaded files with no page fetched, the upload limits and another session unable to use a file. The export pack has its own ([test_exportpack.py](tests/test_exportpack.py)): each file built from a finished run and agreeing with the page's numbers, the Word file's parts well-formed with every footnote reference matched to its note and every style defined, the single HTML file's policy hashes matching its script and style, every cited passage and its hash carried, no link or control that needs a server, hostile page text staying text in all of them, the same files on the hosted version for the visitor's own session only, and the command line from the database or from a saved JSON run. Re-checking has its own ([test_recheck.py](tests/test_recheck.py), [test_recheck_web.py](tests/test_recheck_web.py)): pages changed, rewritten round a quote, gone or unchanged between the report and the re-check, only the affected claims judged, the stop and the limits, a stranger's file shape-checked, the digest and versions, `watch` keeping each version and speaking only when a claim moves, and in the web app and on the hosted version the same through the run's page and an uploaded file, with another visitor unable to see it and a file naming the metadata service not read. The recency window and the constraint check have theirs ([test_recency.py](tests/test_recency.py), [test_constraints.py](tests/test_constraints.py)): results and pages before the window not read, a page updated inside it read whatever year it was published, the release gate removing what cites only older sources and flagging undated ones, old sources flagged on a question about now, a whole run through the plan's API with the receipt and the sources list, the constraint pass in batches with a quote that must be in the sentence or its passages, a doubt moving nothing, the person's list replacing the supervisor's, no model call when there are no constraints, and the same plan fields on the hosted version. Running on a model you host has its own ([test_local_model.py](tests/test_local_model.py)): no key needed for a local model and an endpoint needing its address, `--model` and `DEEP_RESEARCH_MODEL` for every role with a role's own setting winning, a server set up for a local model not starting the demo, the server asked before a run for its models, a missing server or model named in a sentence, a price of nothing so the estimate and a spend cap work, a real call to a fake server through the meter that never carries the OpenAI key, a whole run whose receipt and export say "local model, no API cost", and the hosted version refusing a local model. The MCP server has its own, through the SDK's in-memory client and over stdio with the console script: every tool, the annotations, untrusted text kept under `from_the_page`, a page that tries to steer the verdict, the metadata service refused, a model only when the user names one ([test_mcp.py](tests/test_mcp.py)); and the plugin's files agree with the package, with no `.mcp.json` or hooks a clone would load ([test_plugin.py](tests/test_plugin.py)). Check my draft has its own: reading drafts in Markdown, text, DOCX and PDF, with links, footnotes, numbered references, ranges and superscripts, and refusing a zip bomb ([test_drafts_parse.py](tests/test_drafts_parse.py)); the word match, exact quotes, a figure found elsewhere in the source, number words and table rows, the judged check with a quote confirmed or not, a failing model, a stop ([test_drafts_check.py](tests/test_drafts_check.py)); the exports, the stores, the background service and the command line ([test_drafts_service.py](tests/test_drafts_service.py)); the web app's routes and the single-file export standing alone ([test_drafts_api.py](tests/test_drafts_api.py)); and on the hosted version, the word match without a key, a judged check on a fake key with the key written nowhere, the metadata service never read, sessions kept apart and the limits ([test_hosted_checks.py](tests/test_hosted_checks.py)). The hosted version has its own: [test_hosted.py](tests/test_hosted.py) drives it as visitors do, with runs on a fake key against a local fake of the Anthropic API ([fake_anthropic.py](tests/fake_anthropic.py), which answers 401, 429, 529 and "credit balance too low" too): the key is never written anywhere (logs, files, the database, responses, the built site), Anthropic's errors become sentences, the spend cap stops a run and the spend is shown while it works, one session's runs, pages and passages are never visible to another, expiry and "end my session" delete the data, the limits hold, a listed page that redirects to the metadata service is not read, the stand-in answers only its sample question (another is refused with a sentence that names it, starts nothing and costs the visitor none of their runs an hour, with or without JavaScript, while a visitor with a key can ask any question), and the headers and access log are as above; [test_guard.py](tests/test_guard.py) covers the SSRF guard alone; [test_sqlite_store.py](tests/test_sqlite_store.py) the SQLite store; and [test_replay.py](tests/test_replay.py) the landing page's "Try it live" in both states. CI (`.github/workflows/ci.yml`) runs the suite on PostgreSQL and on SQLite, builds the image, checks that it starts in demo mode, starts it in public mode with a read-only root and takes a stand-in run to its report, and does the same on GitHub's arm64 runner.

## Layout

```
src/deep_research/
  fetch/       fetcher, robots.txt, passages, and the SSRF guard the hosted version fetches through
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
  files.py     your own files (PDF, DOCX, Markdown, text, HTML) stored as sources a run may cite
  mcp_server.py  deep-research as an MCP server (`deep-research-mcp`): store_page, get_passage, check_claim, check_draft
  drafts/      Check my draft: reading a draft (parse), finding a claim's words in its source (locate),
               the check (check), background checks (service), the page and its single-file export (page, export)
  export.py    a run as Markdown with numbered sources
  exportpack.py  a report as one offline HTML file, Word with footnotes, BibTeX, RIS, a claims CSV and run.json
  agents/constraints.py  the constraint pass: each fact tested against the question's requirements, the model's quote confirmed by code
  recheck.py   re-check a saved report: which cited sources changed, which claims still stand; `recheck` and `watch`
  snapshot.py  a run as JSON, and a read-only store over such files
  replay.py    the replay site: static pages of recorded runs, and its link checker
  pages.py     what the run page shows, from a store (the app's or a snapshot)
  api.py, web/ the API and the pages (Apparatus theme, with a print stylesheet)
  hosted/      the hosted version (PUBLIC_MODE=1): sessions, the visitor's key, limits, its app
  eval/        questions, judge, calibration, audit, ablation, consistency, statistics
  demo.py      the offline demo
  llm/         one interface over Anthropic, OpenAI, Gemini and OpenRouter, a local or compatible endpoint, and streaming (vendored from agentllm 244e241)
Dockerfile, compose.yaml, .env.example   the one-command start
docs/user-problems.md                    the research behind "The problem"
docs/market-gaps.md                      what users ask for that no product serves well, and what was built for it
.claude-plugin/, skills/                 the Claude Code plugin and marketplace, and its two skills
replay/data/                             the recorded runs the replay site shows, and replays.json
.github/workflows/pages.yml              builds the replay site and publishes it to GitHub Pages
replay/live.json                         the hosted version's address, for the landing page ("" until deployed)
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
| In scope: public web pages; "a folder of PDFs" after the first version | The web, the web limited to or kept off chosen sites, only the pages a person lists (no search key needed), or only files they upload (PDF, DOCX, Markdown, text, HTML), with a gate in code at release that removes any citation of anything else | Professionals need research kept to sources they trust, and "my documents" modes elsewhere leak the web and the model's knowledge into reports. |
| A source that is itself wrong: "the reader can weigh it" | Every source is labelled by type by rules (not a model), shown with each citation, and the plan can prefer or avoid types | The reader cannot weigh what they cannot see; agents pick content farms when left alone. |
| Disagreements are reported when found | A contested question also gets a searcher for the evidence against and a section for it, even when empty | Answers to debate questions are mostly one-sided when nothing looks for the other side. |
| A run is capped by sub-questions, searches, pages and repair rounds | Also an estimate before the search and a hard spend cap; every call is costed as it is made | Counts of steps do not tell a person what a run will cost or stop it at a price. |
| — | Syndicated copies are merged before writing, and the original is cited | Copies make one source look like several and hide the original's date and publisher. |
| A searcher is shown a page's passages | Of a long page, the opening passages and the ones that best match its searches (15 at most) | Listed pages are often long articles whose answer is past the first 15 passages. |
| — | `ask` always pauses at the plan, printing it and the estimate, and goes on at once with `--yes` | The estimate has to be seen before anything is searched. |
| — | `eval consistency`: repeated runs and their overlap | Runs of one question vary; that is a number to measure, not assume. |
| — | `export` (a run as JSON) and `replay` (static pages of recorded runs, on GitHub Pages) | The build server goes away; a visitor should see real runs in the product's own pages without a server, a database or a key. |
| The store is PostgreSQL | PostgreSQL for the self-hosted app; SQLite (a file, or memory) behind the same interface; the hosted version keeps each visitor's session in its own SQLite store in memory | The hosted version must fit 600 MB with its database on a shared 2 GB server and delete each visitor's data when their session ends; one store per session in memory does both and isolates sessions by construction. The whole suite runs on both stores. |
| — | The hosted version (`PUBLIC_MODE=1`): visitors bring their own Anthropic key, read only pages they list, Anthropic models only | Strangers should be able to use it, at their own cost and with nothing of theirs kept. Web search and the other providers would need keys of the server's own, or send model-chosen fetches from the shared server. |
| — | An SSRF guard on the hosted version's fetches | A server that fetches addresses strangers type must not read its own network or the cloud metadata service. |
| — | An MCP server and a Claude Code plugin: the user's own agent searches and writes; deep-research stores what was read and checks each sentence by code | People research in the AI tools they already pay for; what those tools lack is a check that cannot be talked round. A tool for verification, not another research agent ([docs/market-gaps.md](docs/market-gaps.md)). |
| — | Check my draft: the same fetcher, store and checker pointed at a draft that already exists, with a word match by code when there is no model | The citations people are caught out by are in drafts they already have; nothing on the market checks web and grey-literature citations against the source's words ([docs/market-gaps.md](docs/market-gaps.md)). |
| Searchers fetch and parse pages in parallel | Downloads overlap, but pages are parsed one at a time | trafilatura corrupts memory when two threads extract at once (it crashed the hosted server during a draft check's parallel reads). |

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
| — | Use it with your own AI tool: an MCP server (stdio) and a Claude Code plugin with two skills | done and tested with the SDK's client; not run inside a real Claude Code, Codex or Cursor session from this machine (their CLIs are not used here) |
| — | Check my draft: web app, hosted version (word match without a key, Claude Haiku 5.5 on the visitor's key), command line, API, single-file HTML, CSV, Markdown and JSON | done and tested with stand-in and fake models; the checker's error rate on drafts is not measured yet |
| — | Market gaps (December 2026): your own files as the only sources, the export pack (one offline HTML file, Word with footnotes, BibTeX, RIS, claims CSV), re-checking a saved report and `watch` for cron, a recency window and a constraint check, a model you host | done and tested with stand-in and fake models and, for the re-check, a run against the live pages ([docs/market-gaps.md](docs/market-gaps.md), [RESULTS](RESULTS.md)); the constraint check's and a local model's error rates are not measured yet |
| — | The hosted version: visitors' own keys or the stand-in, sessions in memory, limits, the SSRF guard | built and tested; one real run through it on Claude Haiku 5.5 ([RESULTS](RESULTS.md#a-seventh-real-run-through-the-hosted-version-2026-11-30)); deployment is Geetam's step |
| — | Against users' problems: chosen sources, source labels, evidence against, estimate and spend cap, syndicated copies, a consistency measure | done and tested with stand-in models; chosen sources, labels, evidence against and the spend cap then ran with real models ([RESULTS](RESULTS.md#first-runs-with-real-models-2026-11-27)) |

## Known limits

- In the demo under Docker, a source's own address points at the corpus server inside the container, so following it from your browser fails; the stored passage in the margin, which is what the report cites, works. The same goes for the demo addresses the plan editor offers.
- One server per database: a server marks every unfinished run in its database stopped when it starts.
- Source labels are heuristics: a list of known sites, domain suffixes, a few path patterns and what a page declares about itself. Many pages come out "unknown", a government press release counts as official, and any page on a university domain counts as research.
- In the self-hosted app, pages you list are fetched by the server, including addresses on its own network (so you can list intranet pages). There is no login, so do not expose it; the hosted version guards every fetch.
- The hosted version keeps sessions in the memory of one process: its limits count per container, a restart ends every session, the per-address limit relies on the proxy's `X-Forwarded-For`, and its estimate rests on assumed token counts, since no session keeps finished runs to learn from. It reads only listed pages, and only Anthropic models.
- The spend cap errs on the safe side: it reserves each call's whole output allowance, so a run near its cap stops earlier than it strictly had to, and searchers near the cap wait for each other. It counts model calls only; the search provider bills separately. Until the server has finished runs with the same models, the estimate rests on assumed token counts.
- Copies are found among the pages of one run, not across runs, and only by their text.
