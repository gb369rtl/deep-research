"""Label every source by type, from rules on its address and its page. No model is involved.

The labels are heuristics: a list of known sites, domain suffixes, a few path
patterns, and what a page declares about itself (scholarly citation tags,
schema.org types). Each label carries the rule that set it, so a reader can see
why a page was called official or a forum, and disagree. The first rule that
matches wins; the order is the order of the checks in `label`.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

KINDS = ("official", "research", "news", "reference", "company", "blog", "forum", "unknown")
NAMES = {
    "official": "official or primary",
    "research": "research paper",
    "news": "news",
    "reference": "reference",
    "company": "company page",
    "blog": "blog or self-published",
    "forum": "forum or social",
    "unknown": "unknown",
}
SHORT = {"official": "official", "research": "paper", "news": "news", "reference": "reference", "company": "company", "blog": "blog", "forum": "forum", "unknown": "unknown"}
EXAMPLES = {
    "official": "government, statistics offices, standards bodies, international organisations",
    "research": "journals, preprint servers, universities, pages with scholarly citation tags",
    "news": "news organisations, pages that declare themselves news articles",
    "reference": "encyclopedias, dictionaries",
    "company": "product, pricing and solution pages",
    "blog": "blog platforms and /blog pages",
    "forum": "forums, Q&A sites, social networks, issue threads",
    "unknown": "no rule matched",
}

RESEARCH_SITES = {
    "arxiv.org": "a preprint server", "biorxiv.org": "a preprint server", "medrxiv.org": "a preprint server", "ssrn.com": "a preprint server",
    "osf.io": "a research repository", "zenodo.org": "a research repository", "hal.science": "a research repository",
    "doi.org": "the DOI resolver", "ncbi.nlm.nih.gov": "PubMed and PubMed Central", "europepmc.org": "Europe PMC",
    "semanticscholar.org": "a paper index", "jstor.org": "a journal archive", "openreview.net": "a peer-review site",
    "aclanthology.org": "a paper archive", "neurips.cc": "a conference's proceedings", "dl.acm.org": "the ACM library",
    "ieeexplore.ieee.org": "the IEEE library", "nature.com": "a journal publisher", "science.org": "a journal publisher",
    "cell.com": "a journal publisher", "thelancet.com": "a journal publisher", "nejm.org": "a journal publisher", "bmj.com": "a journal publisher",
    "jamanetwork.com": "a journal publisher", "pnas.org": "a journal publisher", "plos.org": "a journal publisher",
    "sciencedirect.com": "a journal publisher", "springer.com": "a journal publisher", "wiley.com": "a journal publisher",
    "tandfonline.com": "a journal publisher", "sagepub.com": "a journal publisher", "mdpi.com": "a journal publisher",
    "frontiersin.org": "a journal publisher", "cochranelibrary.com": "systematic reviews", "academic.oup.com": "a journal publisher",
    "cambridge.org": "a journal publisher",
}
OFFICIAL_SITES = {
    "un.org": "the United Nations", "oecd.org": "the OECD", "worldbank.org": "the World Bank", "imf.org": "the IMF",
    "wto.org": "the WTO", "bis.org": "the Bank for International Settlements", "iso.org": "a standards body", "ietf.org": "a standards body",
    "rfc-editor.org": "a standards body", "w3.org": "a standards body", "ipcc.ch": "the IPCC", "unesco.org": "UNESCO", "unicef.org": "UNICEF",
    "fao.org": "the FAO", "iea.org": "the IEA", "irena.org": "IRENA", "bankofengland.co.uk": "a central bank", "canada.ca": "the Government of Canada",
}
# A government's own second-level domain under a country code: gov.uk, gob.mx, go.jp, govt.nz, gouv.fr, and so on.
OFFICIAL_SECOND = {"gov", "gob", "go", "govt", "gouv", "mil", "gv"}
OFFICIAL_SUFFIXES = {"gov", "mil", "int", "gc.ca", "europa.eu", "admin.ch", "bund.de"}
REFERENCE_SITES = {
    "wikipedia.org": "an encyclopedia", "wiktionary.org": "a dictionary", "wikidata.org": "a knowledge base", "wikimedia.org": "Wikimedia",
    "britannica.com": "an encyclopedia", "merriam-webster.com": "a dictionary", "dictionary.com": "a dictionary", "oed.com": "a dictionary",
    "plato.stanford.edu": "an encyclopedia of philosophy", "mathworld.wolfram.com": "a mathematics encyclopedia",
    "ourworldindata.org": "a data publisher", "encyclopedia.com": "an encyclopedia",
}
NEWS_SITES = {
    "reuters.com", "apnews.com", "bbc.com", "bbc.co.uk", "nytimes.com", "washingtonpost.com", "wsj.com", "ft.com", "bloomberg.com",
    "economist.com", "theguardian.com", "npr.org", "cnn.com", "nbcnews.com", "cbsnews.com", "abcnews.go.com", "foxnews.com", "usatoday.com",
    "latimes.com", "politico.com", "politico.eu", "axios.com", "theatlantic.com", "newyorker.com", "time.com", "forbes.com", "cnbc.com",
    "aljazeera.com", "dw.com", "france24.com", "lemonde.fr", "spiegel.de", "elpais.com", "theverge.com", "arstechnica.com",
    "techcrunch.com", "wired.com", "theregister.com", "statnews.com", "propublica.org", "sciencenews.org", "newscientist.com",
    "scientificamerican.com", "vox.com", "independent.co.uk", "telegraph.co.uk", "thetimes.co.uk", "smh.com.au", "abc.net.au", "cbc.ca",
    "theglobeandmail.com", "hindustantimes.com", "indiatimes.com", "scmp.com", "japantimes.co.jp", "nikkei.com", "niemanlab.org", "cjr.org",
}
FORUM_SITES = {
    "reddit.com", "news.ycombinator.com", "stackoverflow.com", "stackexchange.com", "superuser.com", "serverfault.com", "askubuntu.com",
    "quora.com", "x.com", "twitter.com", "facebook.com", "instagram.com", "tiktok.com", "linkedin.com", "youtube.com", "threads.net",
    "bsky.app", "mastodon.social", "discord.com", "tripadvisor.com",
}
FORUM_HOST_PREFIXES = ("forum.", "forums.", "community.", "discuss.", "discourse.", "answers.")
FORUM_PATHS = {"forum", "forums", "community", "discussions", "discussion", "threads", "thread", "t", "questions"}
BLOG_SITES = {"medium.com", "substack.com", "wordpress.com", "blogspot.com", "blogger.com", "tumblr.com", "ghost.io", "hashnode.dev", "dev.to", "beehiiv.com", "wixsite.com", "livejournal.com"}
COMPANY_PATHS = {"pricing", "product", "products", "solutions", "features", "customers", "case-studies", "platform", "enterprise", "buy", "shop"}
COMMERCIAL_TLDS = {"com", "io", "ai", "co", "app", "dev", "biz", "tech", "shop"}

RESEARCH_TYPES = {"ScholarlyArticle", "MedicalScholarlyArticle", "Thesis"}
NEWS_TYPES = {"NewsArticle", "ReportageNewsArticle", "AnalysisNewsArticle", "BackgroundNewsArticle", "OpinionNewsArticle", "ReviewNewsArticle"}
FORUM_TYPES = {"DiscussionForumPosting", "QAPage", "SocialMediaPosting"}
BLOG_TYPES = {"BlogPosting", "Blog"}
OFFICIAL_TYPES = {"GovernmentOrganization", "GovernmentService", "GovernmentBuilding"}
COMPANY_TYPES = {"Product", "SoftwareApplication", "Offer", "Store"}


@dataclass(frozen=True)
class PageSignals:
    """What a page says about itself, read from its HTML."""

    citation: bool = False  # scholarly citation_* meta tags (Highwire Press, used by Google Scholar)
    types: tuple[str, ...] = ()  # schema.org @type of the page's JSON-LD items
    publisher_types: tuple[str, ...] = ()  # @type of their publisher or author
    canonical: str | None = None  # <link rel="canonical">


@dataclass(frozen=True)
class Label:
    kind: str
    reason: str

    @property
    def name(self) -> str:
        return NAMES[self.kind]

    @property
    def short(self) -> str:
        return SHORT[self.kind]


_TAG = re.compile(r"<(meta|link)\b([^>]*)>", re.I)
_ATTR = re.compile(r"""([a-zA-Z_:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_LD = re.compile(r"""<script\b[^>]*type\s*=\s*["']application/ld\+json["'][^>]*>(.*?)</script>""", re.I | re.S)


def _types(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value.rsplit("/", 1)[-1]]
    if isinstance(value, list):
        return [t.rsplit("/", 1)[-1] for t in value if isinstance(t, str)]
    return []


def page_signals(html: str) -> PageSignals:
    citation, canonical = False, None
    for tag, attrs in _TAG.findall(html[:200_000]):
        a = {k.lower(): v1 or v2 for k, v1, v2 in _ATTR.findall(attrs)}
        if tag.lower() == "meta" and a.get("name", "").lower().startswith("citation_") and a.get("content"):
            citation = True
        elif tag.lower() == "link" and "canonical" in a.get("rel", "").lower().split() and a.get("href"):
            canonical = canonical or a["href"].strip()
    types: list[str] = []
    publishers: list[str] = []
    for block in _LD.findall(html):
        try:
            data = json.loads(block.strip())
        except (json.JSONDecodeError, ValueError):
            continue
        items = data if isinstance(data, list) else [data]
        items = [i for d in items if isinstance(d, dict) for i in ([d] + [g for g in d.get("@graph", []) if isinstance(g, dict)])]
        for item in items:
            types += _types(item.get("@type"))
            for key in ("publisher", "author", "sourceOrganization"):
                for who in item.get(key) if isinstance(item.get(key), list) else [item.get(key)]:
                    if isinstance(who, dict):
                        publishers += _types(who.get("@type"))
    return PageSignals(citation, tuple(dict.fromkeys(types)), tuple(dict.fromkeys(publishers)), canonical)


def _on(host: str, sites) -> str | None:
    """The listed site that `host` is on (itself or a subdomain), if any."""
    for site in sites:
        if host == site or host.endswith("." + site):
            return site
    return None


def _official_suffix(host: str) -> str | None:
    labels = host.split(".")
    for suffix in OFFICIAL_SUFFIXES:
        if host == suffix or host.endswith("." + suffix):
            return "." + suffix
    if len(labels) >= 3 and labels[-2] in OFFICIAL_SECOND and len(labels[-1]) == 2:
        return f".{labels[-2]}.{labels[-1]}"
    return None


def _university(host: str) -> str | None:
    labels = host.split(".")
    if labels[-1] == "edu":
        return ".edu"
    if len(labels) >= 3 and labels[-2] in ("ac", "edu") and len(labels[-1]) == 2:
        return f".{labels[-2]}.{labels[-1]}"
    return None


def label(url: str, signals: PageSignals | None = None) -> Label:
    """The type of the source at `url`, from its address and (once fetched) what its page declares."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    segments = [s for s in parts.path.lower().split("/") if s]
    first = segments[0] if segments else ""
    s = signals or PageSignals()
    types, publishers = set(s.types), set(s.publisher_types)

    if site := _on(host, RESEARCH_SITES):
        return Label("research", f"on {site}, {RESEARCH_SITES[site]}")
    if site := _on(host, OFFICIAL_SITES):
        return Label("official", f"on {site}, {OFFICIAL_SITES[site]}")
    if suffix := _official_suffix(host):
        return Label("official", f"a government or intergovernmental domain ({suffix})")
    if s.citation:
        return Label("research", "the page carries scholarly citation tags (citation_*)")
    if types & RESEARCH_TYPES:
        return Label("research", f"the page declares itself a {sorted(types & RESEARCH_TYPES)[0]}")
    if site := _on(host, REFERENCE_SITES):
        return Label("reference", f"on {site}, {REFERENCE_SITES[site]}")
    if site := _on(host, FORUM_SITES):
        return Label("forum", f"on {site}, a forum or social site")
    if host.startswith(FORUM_HOST_PREFIXES):
        return Label("forum", f"the site name starts with {host.split('.', 1)[0]}.")
    if host == "github.com" and len(segments) >= 3 and segments[2] in ("issues", "discussions", "pull"):
        return Label("forum", f"a GitHub {segments[2].rstrip('s')} thread")
    if first.startswith("forum") or first in FORUM_PATHS - {"t", "questions"} or (first in ("t", "questions") and len(segments) >= 2):
        return Label("forum", f"the address path starts with /{first}")
    if types & FORUM_TYPES:
        return Label("forum", f"the page declares itself a {sorted(types & FORUM_TYPES)[0]}")
    if site := _on(host, NEWS_SITES):
        return Label("news", f"on {site}, a news organisation")
    if types & NEWS_TYPES:
        return Label("news", f"the page declares itself a {sorted(types & NEWS_TYPES)[0]}")
    if site := _on(host, BLOG_SITES):
        return Label("blog", f"on {site}, a blogging platform")
    if types & BLOG_TYPES or first in ("blog", "blogs"):
        return Label("blog", f"the page declares itself a {sorted(types & BLOG_TYPES)[0]}" if types & BLOG_TYPES else f"the address path starts with /{first}")
    if (types | publishers) & OFFICIAL_TYPES:
        return Label("official", f"the page names a {sorted((types | publishers) & OFFICIAL_TYPES)[0]} as its publisher or subject")
    if suffix := _university(host):
        return Label("research", f"a university domain ({suffix})")
    if types & COMPANY_TYPES:
        return Label("company", f"the page declares itself a {sorted(types & COMPANY_TYPES)[0]}")
    if first in COMPANY_PATHS:
        return Label("company", f"the address path starts with /{first}")
    if not segments and host.rsplit(".", 1)[-1] in COMMERCIAL_TLDS:
        return Label("company", "the home page of a commercial domain")
    return Label("unknown", "no rule matched")


def of(row: dict[str, Any]) -> Label:
    """The stored label of a page (or passage) row; pages stored before labels existed are labelled by address."""
    if row.get("source_type") in NAMES:
        return Label(row["source_type"], row.get("source_reason") or "")
    return label(row.get("final_url") or row.get("url") or "")


def mix(labels: list[Label]) -> list[tuple[str, int]]:
    """How many sources of each type, most first."""
    counts: dict[str, int] = {}
    for lab in labels:
        counts[lab.kind] = counts.get(lab.kind, 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], KINDS.index(kv[0])))
