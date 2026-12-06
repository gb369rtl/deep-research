"""An offline demo: a small made-up corpus served locally, and scripted models for every role.

    deep-research demo --port 8000

Everything except the models is real: the fetcher, robots.txt, the store, the
graph with its parallel searchers, the citation check and the pages. The models
are scripted so the demo needs no key; their behaviour is deterministic, not
intelligent. The corpus is invented for the demo and says so on every page.
"""

from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx

from .agents import constraints, supervisor as sup
from .fetch.fetcher import Fetcher
from .graph import Deps
from .llm import ScriptedLLM, ToolResultsMessage, Turn
from .search.providers import LocalSearch, SearchResult
from .store import open_store

NOTICE = "This page is invented for the deep-research demo."

# What each page declares about itself in its <head>, so the demo shows the source labels at work.
HEADS = {
    "/survey-2025": '<script type="application/ld+json">{"@type": "Dataset", "name": "Northern lake survey", "publisher": {"@type": "GovernmentOrganization", "name": "Northern Lakes Agency (invented)"}}</script>',
    "/marina-study": '<meta name="citation_title" content="Disturbance near the new marina"><meta name="citation_journal_title" content="Journal of Invented Lakes">',
    "/winter-count": '<script type="application/ld+json">{"@type": "NewsArticle", "headline": "Winter count of the northern population"}</script>',
    "/forum-thread": '<script type="application/ld+json">{"@type": "DiscussionForumPosting", "headline": "Are the lake birds disappearing?"}</script>',
    # A syndicated copy of the survey: it names the original as canonical, so the report cites the original.
    "/gazette/survey-republished": '<link rel="canonical" href="/survey-2025"><script type="application/ld+json">{"@type": "NewsArticle"}</script>',
}

# path: (title, published, paragraphs)
CORPUS: dict[str, tuple[str, str, list[str]]] = {
    "/survey-2025": ("Northern lake survey, 2025 results", "2025-04-02", [
        "The northern lake survey counts nesting pairs at the same twelve shoreline sites every spring, using the same method since 2015.",
        "In spring 2025 the survey recorded 1,240 nesting pairs, up from 1,117 pairs in spring 2023, a rise of eleven percent.",
        "Eight of the twelve sites gained pairs; the two sites nearest the new marina lost pairs in both years.",
    ]),
    "/marina-study": ("Disturbance near the new marina", "2024-09-18", [
        "A study of the marina shoreline found that boat traffic during May reduced nesting attempts within 300 metres of the jetty.",
        "Nesting attempts at the two closest sites fell by a third between 2022 and 2024, while sites more than one kilometre away were unaffected.",
    ]),
    "/winter-count": ("Winter count of the northern population", "2026-01-20", [
        "The January 2026 winter count found 3,050 birds on the lake, close to the ten-year average of 3,000.",
        "Winter counts vary more than spring counts because birds move between lakes during cold spells.",
    ]),
    "/forum-thread": ("Forum: are the lake birds disappearing?", "2025-06-01", [
        "A forum member wrote that there seemed to be fewer birds near the marina this summer.",
        "Another replied that numbers further up the shore looked normal to them.",
    ]),
}
CORPUS["/gazette/survey-republished"] = (
    "Northern lake survey, 2025 results (republished)", "2025-04-09",
    [*CORPUS["/survey-2025"][2], "Republished by the Lakeside Gazette, an invented paper, with the survey's permission."],
)
# The one question the scripted models can answer: the plan below and the corpus above are about it. The hosted
# stand-in takes this question and no other, rather than putting a lake report under someone else's question.
SAMPLE_QUESTION = "Are the nesting birds of the northern lake declining, and has the new marina harmed them?"
PLAN = [
    "What do the spring nesting surveys show about the trend?",
    "Has the new marina affected nesting nearby?",
    "What do winter counts show?",
]


def page_html(path: str) -> str:
    """One invented page of the corpus, as the demo's web server serves it."""
    title, published, paras = CORPUS[path]
    body = "".join(f"<p>{p}</p>" for p in paras) + f"<p><em>{NOTICE}</em></p>"
    head = HEADS.get(path, "")
    return f'<!doctype html><html><head><title>{title}</title><meta property="article:published_time" content="{published}">{head}</head><body><article><h1>{title}</h1>{body}</article></body></html>'


class _Site:
    def __init__(self) -> None:
        pages = {"/robots.txt": (200, "text/plain", b"User-agent: *\nAllow: /\n")}
        for path in CORPUS:
            pages[path] = (200, "text/html", page_html(path).encode())
        routes = pages

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                status, ctype, body = routes.get(self.path, (404, "text/plain", b"not found"))
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"


# The demo's supervisor calls a question contested when it asks for a judgement of harm or change.
CONTESTED_WORDS = ("harm", "hurt", "damag", "declin", "disappear", "affect", "fall", "should", "worse", "better", "cause")
AGAINST = "Do any counts stay close to their long-term average, against the idea of a decline?"


def supervisor_turn(req):
    if req.system == sup.SCOPE_SYSTEM:
        question = req.messages[0].text
        contested = any(w in question.lower() for w in CONTESTED_WORDS)
        return Turn(text=json.dumps({"restated": question, "tier": "simple", "clarifying_question": "", "contested": contested, "against": AGAINST}))
    if req.system.startswith("You split a research question"):
        return Turn(text=json.dumps({"sub_questions": PLAN}))
    return Turn(text=json.dumps({"sub_questions": []}))


def searcher_turn(req):
    results = [m for m in req.messages if isinstance(m, ToolResultsMessage)]
    sub_q = req.messages[0].text.split("Your sub-question:", 1)[1].strip()
    if not results:
        return Turn(tool_calls=[("web_search", {"query": sub_q})])
    search = results[0].results[0].content
    hits = re.findall(r'url="([^"]+)" type="\w+"[^>]*>\n<title>(.*?)</title>', search)
    if not hits:
        return Turn(tool_calls=[("finish", {"findings": [], "gaps": [sub_q]})])
    # Open the first result, and the second too when its title starts like the first's (the same story elsewhere).
    to_open = [hits[0][0]] + [u for u, t in hits[1:2] if t.startswith(hits[0][1])]
    if len(results) - 1 < len(to_open):
        return Turn(tool_calls=[("fetch_page", {"url": to_open[len(results) - 1]})])
    findings = []
    for opened in results[1:]:
        for pid, text in re.findall(r'<passage id="(\d+)">\n(.+?)\n</passage>', opened.results[0].content, re.S)[:1]:
            # The passage starts with the page title on its own line; take the first real sentence.
            body = next((line for line in text.splitlines() if line.count(" ") > 6), text)
            findings.append({"claim": body.split(". ")[0].strip().rstrip(".") + ".", "passage_ids": [int(pid)]})
    return Turn(tool_calls=[("finish", {"findings": findings, "gaps": []})])


def writer_turn(req):
    text = req.messages[0].text
    if req.system.startswith("Some sentences of a research report failed"):
        repairs = [{"index": int(i), "action": "drop", "text": "", "claim": "", "passage_ids": []} for i in re.findall(r"^(\d+)\. ", text, re.M)]
        return Turn(text=json.dumps({"repairs": repairs}))
    main, _, opposing = text.partition("Findings from the search for evidence against:")
    opposing = opposing.split("\n\nThe passages:", 1)[0]
    pattern = r"^- (.+) \(passages ([\d, ]+)\)$"
    facts = [{"text": c, "kind": "fact", "claim": c, "passage_ids": [int(p) for p in ids.split(",")]} for c, ids in re.findall(pattern, main, re.M)]
    against = [{"text": c, "kind": "fact", "claim": c, "passage_ids": [int(p) for p in ids.split(",")]} for c, ids in re.findall(pattern, opposing, re.M)]
    planted = {"text": "The marina has been closed since 2025.", "kind": "fact", "claim": "The marina has been closed since 2025.", "passage_ids": facts[0]["passage_ids"] if facts else []}
    # What is cited as evidence against is not repeated among the findings.
    opposed = {pid for f in against for pid in f["passage_ids"]}
    facts = [f for f in facts if not set(f["passage_ids"]) & opposed]
    marina = [f for f in facts if "marina" in f["text"].lower()]
    counts = [f for f in facts if f not in marina]
    sections = [
        {"heading": "What the counts show", "sentences": [{"text": "Three kinds of source bear on the question.", "kind": "framing", "claim": "", "passage_ids": []}, *counts]},
        {"heading": "Near the marina", "sentences": [*marina, planted]},
    ]
    return Turn(text=json.dumps({"title": "How the lake's nesting population is changing", "sections": sections, "disagreements": [], "not_found": ["Counts from before 2015."], "against": against}))


def checker_turn(req):
    if req.system == constraints.SYSTEM:  # the constraint pass: the invented sample breaks no requirement, and this model says so
        return Turn(text=json.dumps({"violations": []}))
    text = req.messages[0].text
    claim = text.split("Claim: ", 1)[1].split("\n\nPassages:", 1)[0].strip().rstrip(".")
    found = claim in text.split("\n\nPassages:", 1)[1]
    return Turn(text=json.dumps({"verdict": "supported" if found else "unsupported", "quote": claim if found else "", "reason": "The passage states this." if found else "No passage says this."}))


TURNS = {"supervisor": supervisor_turn, "searcher": searcher_turn, "writer": writer_turn, "checker": checker_turn}


def scripted(role: str) -> ScriptedLLM:
    """A fresh scripted model for `role`: deterministic rules, no network, no cost."""
    return ScriptedLLM(TURNS[role], model=f"demo-{role}")


def demo_service(dsn: str, note: str = ""):
    """The demo's research service, offering its corpus addresses to try "only pages I list"."""
    from .config import demo_config
    from .service import ResearchService

    deps = demo_deps(dsn)
    return ResearchService(deps, config=demo_config(note, examples=tuple(d.url for d in deps.search.documents)))


def demo_deps(dsn: str) -> Deps:
    site = _Site()
    docs = [SearchResult(site.base + path, title, " ".join(paras)[:300], published) for path, (title, published, paras) in CORPUS.items()]
    return Deps(
        llm_for=scripted,
        search=LocalSearch(docs),
        fetcher=Fetcher(httpx.Client(timeout=10.0), per_host_delay=0.2),
        store=open_store(dsn),
    )


# ---- the stand-in of the hosted version ------------------------------------------

SAMPLE = "https://sample.invalid"  # .invalid never resolves: these addresses exist only inside this app


def sample_transport() -> httpx.MockTransport:
    """The invented corpus, answered inside the process: no server, no socket, nothing fetched from anywhere."""
    pages = {"/robots.txt": ("text/plain", b"User-agent: *\nAllow: /\n")}
    for path in CORPUS:
        pages[path] = ("text/html", page_html(path).encode())

    def answer(request: httpx.Request) -> httpx.Response:
        found = pages.get(request.url.path) if request.url.host == "sample.invalid" else None
        if found is None:
            return httpx.Response(404, headers={"Content-Type": "text/plain"}, content=b"not part of the invented sample")
        return httpx.Response(200, headers={"Content-Type": found[0]}, content=found[1])

    return httpx.MockTransport(answer)


def sample_documents() -> list[SearchResult]:
    return [SearchResult(SAMPLE + path, title, " ".join(paras)[:300], published) for path, (title, published, paras) in CORPUS.items()]


def standin_deps(store) -> Deps:
    """The hosted version's "Try without a key": scripted models on the invented sample, served in-process, on the visitor's store."""
    return Deps(
        llm_for=scripted,
        search=LocalSearch(sample_documents()),
        fetcher=Fetcher(httpx.Client(transport=sample_transport(), timeout=10.0), per_host_delay=0.2),
        store=store,
    )

