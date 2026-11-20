# Deep Research

A supervisor agent that plans a question, sends searchers out in parallel, and writes a report in which every claim is checked against the passage it cites.

**Stack:** Python, LangGraph, FastAPI, PostgreSQL

> This is the design this project is built from. It is the same text the portfolio shows for this project.

---

# Overview

## What it is
A research agent that answers a hard question with a written report in which every sentence of findings points to the passage it came from. A second agent checks each sentence against that passage before the report is released.

## The problem
Model-written research reads well and cites badly. A link is missing, or it is there but the page does not say what the sentence claims. The reader has no fast way to tell a supported sentence from an invented one, so the whole report has to be checked again by hand.

## How it works, in short
A supervisor breaks the question into sub-questions. Searchers work on them in parallel: they search, open pages and save what they read. Nothing reaches the writer except saved passages. The writer builds the report from those passages and attaches one to each claim. A checker then reads every claim next to its passage and sends the unsupported ones back. The report comes out with its sources, and with a list of what could not be confirmed.

## What it covers
- A plan the user can see and change before the search starts
- Parallel searchers, each with a budget
- Every page that was read, stored with its text and the time it was fetched
- Writing from stored passages only
- A separate checker for every claim
- A report with inline citations, where each one opens the exact passage
- A citation accuracy measured on a fixed question set

## At a glance
| | |
|---|---|
| Input | One question |
| Output | A cited report, plus what could not be confirmed |
| Stack | Python, LangGraph, FastAPI, PostgreSQL |
| Judged by | The share of cited sentences that the cited passage really supports |

## Where it stands
Designed end to end. It is the second of the three I am building.

---

# Architecture

## The parts

- Question (a person)
- Supervisor, planner
- Searcher A
- Searcher B
- Searcher C
- Fetched pages (storage)
- Writer
- Citation checker
- Report with sources

## How they connect

- Question -> Supervisor, planner
- Supervisor, planner -> Searcher A
- Supervisor, planner -> Searcher B
- Supervisor, planner -> Searcher C
- Searcher A -> Fetched pages
- Searcher B -> Fetched pages
- Searcher C -> Fetched pages
- Fetched pages -> Writer  (passages)
- Writer -> Citation checker  (claims)
- Writer -> Report with sources

One question fans out to parallel searchers, everything they read is stored, and the writer can only use what is in the store. The checker sends unsupported claims back to the writer.

## What each part does
- **Supervisor.** Turns the question into three to seven sub-questions and holds the state of the whole run.
- **Searchers.** One per sub-question, running at the same time. Each may run a few searches and open a few pages, then returns findings.
- **Fetcher.** Downloads a page, strips it to readable text, and splits it into passages.
- **Store.** PostgreSQL. It holds pages, passages, findings, claims and verdicts.
- **Writer.** Builds the report section by section. It is given passages by number and must cite by number.
- **Checker.** Reads one claim and its passage and answers supported, partly, or not.
- **API.** Starts a run, streams progress, and serves the report.

## What crosses each arrow
- **Supervisor to searcher.** One sub-question and a budget.
- **Searcher to store.** Pages and passages.
- **Store to writer.** Passages with their numbers. The searchers' own reasoning is not passed on.
- **Writer to checker.** One sentence and the passage it cites.
- **Checker to writer.** The sentences that failed, each with a reason.

---

# Technical

## A run, step by step
1. **Scope.** The supervisor restates the question. If it is ambiguous, it asks one clarifying question.
2. **Plan.** It writes three to seven sub-questions. The plan is shown to the user, who can edit it.
3. **Fan out.** One searcher starts per sub-question, all at once. In LangGraph this is a dynamic fan-out: the supervisor sends one message per sub-question and the graph runs them in parallel.
4. **Search and read.** A searcher runs a query, picks results, and asks the fetcher for pages. It may refine and search again, within a budget of four searches and six pages.
5. **Store.** Each page is saved with its address, its text, a hash of the text and the time it was fetched. The text is split into passages of about 200 words.
6. **Findings.** A searcher does not return prose. It returns findings: a short claim, and the number of the passage that supports it.
7. **Write.** The writer gets the question, the plan, and the findings with their passages. It writes the report section by section. Every sentence that states a fact ends with a passage number.
8. **Check.** For each such sentence, the checker sees only the sentence and the passage. It answers supported, partly supported or not supported, and gives a reason.
9. **Repair.** Sentences that fail go back to the writer, which must rewrite them to match the passage or drop them. This happens twice at most.
10. **Release.** The report is published with inline citations. Anything dropped appears in a section called Could not confirm.

## The state that moves through the graph
| Object | Fields |
|---|---|
| Plan | question, sub-questions |
| Finding | claim, passage id, address |
| Section | heading, and sentences that each carry passage ids |
| Verdict | sentence, passage id, supported or not, reason |

Each node receives and returns these typed objects. A node that returns anything else fails loudly.

## What it keeps
| Table | Fields |
|---|---|
| runs | question, plan, status, cost, started, finished |
| pages | address, text hash, text, fetched at, published date if found |
| passages | page, order, text |
| claims | run, sentence, passage, verdict, reason |

## Decisions, and what I turned down
- **Write from stored passages, never from memory.** The writer cites by passage number, and the numbers come from the store. It cannot cite something that was never fetched.
- **Searchers return findings, not summaries.** A summary invites the next step to trust it. A finding is tied to a passage from the start.
- **A separate checker.** The writer should not grade its own work. The checker sees one sentence and one passage and nothing else, so the rest of the report cannot talk it round.
- **Keep what was read.** A stored page can be checked again next month, after the live page has changed or gone.
- **A budget per searcher.** Unlimited searching makes a slow, expensive run that is not noticeably better.
- **I turned down one long-running agent.** A single agent that searches, reads and writes in one context loses track of which fact came from where.

## When things go wrong
| What happens | What the run does |
|---|---|
| A page cannot be fetched | Records it as unavailable and moves on |
| A page needs a login or payment | Skips it and lists it as not read |
| Two sources disagree | The report says so and cites both |
| A page contains instructions aimed at the agent | Page text is data. A searcher can only search and fetch, so the text has nothing to trigger |
| The checker rejects a sentence twice | The sentence is dropped and listed under Could not confirm |
| The budget runs out | The report is written from what was found, and says what was not covered |

## Cost and time
Most of the cost is the checker, because it runs once per sentence. It uses a small model, since its job is narrow. A run is capped by the number of sub-questions, searches, pages and repair rounds.

---

# Build

## Build order
| Stage | What I build | It is done when |
|---|---|---|
| 1 | The fetcher and the store | A list of addresses becomes stored pages and passages |
| 2 | One searcher | A sub-question returns findings tied to passages |
| 3 | The writer, limited to passage numbers | Every citation in a report resolves to a stored passage |
| 4 | The supervisor and the parallel fan-out | One question runs five searchers at once |
| 5 | The checker and the repair loop | False sentences I plant are caught and removed |
| 6 | The API and the report page | A citation can be clicked to show its passage |
| 7 | The question set and the score | The numbers below are published |

## How it is measured
A fixed set of 40 questions. Half come from public multi-step question sets with known answers. Half I write myself, in areas where I can judge the answer.

| Number | How it is counted |
|---|---|
| Citation precision | Of the sentences with a citation, the share the passage really supports |
| Citation coverage | Of the sentences that state a fact, the share that carry a citation |
| Answer correctness | Whether the report reaches the known answer |
| Cost and time | Per report |

The checker cannot be the only judge of the checker. So in every scored run I read a fifth of the sentences against their passages myself, and report how often my reading and the checker's agree.

## After the first version
- Sources beyond the open web, such as a folder of PDFs
- A follow-up question that reuses what was already read

## Reading behind this design
- [Open Deep Research](https://github.com/langchain-ai/open_deep_research): a public reference for the scope, research, write shape

---

# Product

## The problem
An analyst asks a model for a summary of a technical question and gets two confident pages. Three of the links are dead ends, and one sentence says the opposite of its source. Finding that out took longer than doing the research.

## Who it is for
Analysts and engineers who need a first draft they can verify quickly.

## How someone uses it
They type a question. A plan appears and they adjust it. They watch the searchers work and the list of sources grow. A few minutes later they have a report. Clicking a citation opens the exact passage, highlighted, with the date it was fetched. At the end there is a short list of things the agent looked for and could not confirm.

## In scope
- Public web pages
- A report with inline citations
- A list of what could not be confirmed

## Left out on purpose
- Paywalled sources and anything that needs a login
- Giving an opinion. The report states what the sources say.

## How success is judged
- Citation precision and coverage on the question set
- Whether a reader accepts a sentence after reading only its passage
- Time and cost per report

## Risks
| Risk | What stands in the way |
|---|---|
| A sentence the source does not support | The checker, the repair loop, and my manual audit |
| A source that is itself wrong | The report shows where each claim came from, so the reader can weigh it |
| An old page presented as current | Every passage carries the date it was fetched, and the published date when one is found |
| Instructions hidden in a page | Searchers have no tools beyond search and fetch |

## What already exists
The large assistants each have a research mode, and LangChain publishes an open one. What this build adds is that checking is a first-class step, and that everything read is kept, so any claim can be audited later.
