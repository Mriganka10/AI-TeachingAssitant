"""Live services for the framework (pipeline.Services): Claude, web search, page reader, link check
and a similarity check.

- call_model: the Anthropic Messages API, with the fixed instructions cached. It returns the reply and
  a usage record (input, cache write, cache read, output), so cost can be worked out per agent.
- search: DeepSeek Search by default (the cheapest: $0.75 per 1,000 searches, and it returns each
  page's text with the result), then Brave Search or Tavily if their keys are set. Only the search
  phrase leaves the server, never student files or the report.
- read_page: the text the search returned, or else the page read by this server (HTML, or the text
  of a PDF), or else DeepSeek Fetch.
- link_ok: a page that was read opens; any other link is opened once.
- similarity: the share of the report's eight-word runs that also appear in the pages read, so text
  copied from a source is caught (check A18).
"""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import urlparse

from app.core.config import settings

from .pipeline import Services

logger = logging.getLogger(__name__)

MESSAGES_URL = "https://api.anthropic.com/v1/messages"
DEEPSEEK = "https://api.deepseek.com/v1/tools"
BRAVE = "https://api.search.brave.com/res/v1/web/search"
TAVILY = "https://api.tavily.com/search"
USER_AGENT = "Mozilla/5.0 (compatible; KairozScholarStudio/1.0; +https://kairoz.example/bot)"
MAX_PAGE_BYTES = 8_000_000
MAX_PAGE_CHARS = 120_000  # the researcher sees only the passages that match, so this is plenty

# USD per million tokens: (input, cache write 5 min, cache read, output). Claude pricing page.
PRICES = {
    "claude-haiku-5-5": (0.10, 0.125, 0.01, 0.50),
    "claude-sonnet-5-6": (2.00, 2.50, 0.10, 10.00),
    "claude-sonnet-5-5": (2.00, 2.50, 0.10, 10.00),
    "claude-opus-5-6": (4.00, 5.00, 0.20, 20.00),
    "claude-opus-5-5": (4.00, 5.00, 0.20, 20.00),
}
# Per search. Claude's web search also bills the tokens of the search results it reads (Haiku 5.5):
# those are added to search_cost() from the replies themselves.
SEARCH_PRICES = {"deepseek": 0.75 / 1000, "brave": 5.0 / 1000, "tavily": 8.0 / 1000, "claude": 10.0 / 1000}
# Messages shown on the page. The technical reason goes to the server log only.
NOT_SET_UP = "Deep Research is not set up on this server yet. Please ask your administrator to finish the setup."
UNAVAILABLE = "Deep Research is not available just now. Please ask your administrator to check the setup."
BUSY = "The research service is busy just now. Please try again in a few minutes."
SEARCH_BUSY = "The web search is not answering just now. Please try again in a few minutes."


class ServiceError(RuntimeError):
    """A live service could not do its job. The message is fit to show on the page; `detail` is the
    technical reason, written to the server log."""

    def __init__(self, message: str, detail: str = ""):
        super().__init__(message)
        self.detail = detail or message
        if detail:
            logger.warning("Deep Research: %s", detail)


# ---------------------------------------------------------------------------
# Claude
# ---------------------------------------------------------------------------

def cost(model: str, usage: dict) -> float:
    price = PRICES.get(model)
    if not price:
        return 0.0
    inp, write, read, out = price
    return round((usage.get("input", 0) * inp + usage.get("cache_write", 0) * write
                  + usage.get("cache_read", 0) * read + usage.get("output", 0) * out) / 1_000_000, 6)


class TooLong(ServiceError):
    """A reply stopped at its length limit. `usage` holds what the cut-off reply cost."""

    def __init__(self, message: str, detail: str, usage: dict):
        super().__init__(message, detail)
        self.usage = usage


# Room for one reply. A reply that runs out of room is tried once more with LONG_REPLY_TOKENS.
REPLY_TOKENS = 16_000
LONG_REPLY_TOKENS = 32_000


class CallModel:
    """(model, system, user) -> (text, usage). usage["tokens"] is what the framework adds up.
    `max_tokens` can be raised for one retry (see AppProject.ask)."""

    def __init__(self, max_tokens: int = REPLY_TOKENS, post=None):
        self.max_tokens, self.post = max_tokens, post

    def __call__(self, model: str, system: str, user: str):
        max_tokens = self.max_tokens
        if not settings.anthropic_api_key:
            raise ServiceError(NOT_SET_UP, "ANTHROPIC_API_KEY is not set")
        body = {"model": model, "max_tokens": max_tokens,
                # The fixed instructions and schema are the same for every project: cached.
                "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                "messages": [{"role": "user", "content": user}]}
        reply = (self.post or _post_claude)(body)
        u = reply.get("usage") or {}
        usage = {"input": int(u.get("input_tokens") or 0), "output": int(u.get("output_tokens") or 0),
                 "cache_write": int(u.get("cache_creation_input_tokens") or 0),
                 "cache_read": int(u.get("cache_read_input_tokens") or 0)}
        usage["tokens"] = sum(usage.values())
        usage["cost_usd"] = cost(model, usage)
        if reply.get("stop_reason") == "max_tokens":
            raise TooLong("This step could not finish. Please try again.",
                          f"{model} stopped at max_tokens ({max_tokens})", usage)
        text = "".join(block.get("text", "") for block in reply.get("content") or [] if block.get("type") == "text")
        return text, usage


def make_call_model(*, max_tokens: int = REPLY_TOKENS, post=None) -> CallModel:
    return CallModel(max_tokens, post)


def _post_claude(body: dict) -> dict:
    data = json.dumps(body).encode("utf-8")
    last = ""
    for attempt in range(4):
        request = urllib.request.Request(MESSAGES_URL, data=data, method="POST", headers={
            "x-api-key": settings.anthropic_api_key, "anthropic-version": "2023-06-01",
            "content-type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=settings.deep_research_timeout_seconds) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:400] if exc.fp else ""
            logger.warning("Claude HTTP %s (%s): %s", exc.code, body.get("model"), detail)
            last = f"HTTP {exc.code}"
            if exc.code in (401, 403):
                raise ServiceError(UNAVAILABLE, f"Anthropic refused the API key (HTTP {exc.code})") from exc
            if exc.code == 404:
                raise ServiceError(UNAVAILABLE, f"model {body.get('model')} is not available to this account") from exc
            if exc.code == 400:
                if "credit" in detail.lower():
                    raise ServiceError(UNAVAILABLE, "the Anthropic account has no credit left") from exc
                raise ServiceError("This step could not finish. Please try again.", f"Anthropic HTTP 400: {detail}") from exc
            wait = float(exc.headers.get("retry-after") or 0) if exc.headers else 0
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            logger.warning("Claude unreachable (%s): %s", body.get("model"), exc)
            last, wait = str(exc), 0
        time.sleep(min(60.0, wait or 5 * (attempt + 1)))
    raise ServiceError(BUSY, f"Claude busy or unreachable after 4 tries ({last})")


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------

@dataclass
class Found:
    """What the search said about a page, kept for the page reader."""

    title: str = ""
    site: str = ""
    date: str = ""
    text: str = ""


@dataclass
class Web:
    """Search and page reading for one project. `searches` counts the paid searches."""

    provider: str = ""
    found: dict[str, Found] = field(default_factory=dict)
    searches: dict[str, int] = field(default_factory=dict)
    read_ok: set[str] = field(default_factory=set)
    texts: dict[str, str] = field(default_factory=dict)
    search_usage: dict = field(default_factory=dict)   # tokens of Claude's web search, when it is used
    http_get: object = None   # tests replace these
    http_post: object = None
    claude_post: object = None

    def providers(self) -> list[str]:
        # Without a search key, Claude's own web search runs on the Anthropic key.
        keys = {"deepseek": settings.deepseek_api_key, "brave": settings.brave_search_api_key,
                "tavily": settings.tavily_api_key, "claude": settings.anthropic_api_key}
        wanted = (settings.deep_research_search_provider or "auto").lower()
        order = ["deepseek", "brave", "tavily", "claude"] if wanted == "auto" else [wanted]
        return [name for name in order if keys.get(name)]

    def search(self, query: str) -> list[str]:
        names = self.providers()
        if not names:
            raise ServiceError(NOT_SET_UP, "no search service: set ANTHROPIC_API_KEY or DEEPSEEK_API_KEY "
                                           "(or BRAVE_SEARCH_API_KEY / TAVILY_API_KEY)")
        for name in names:
            try:
                urls = getattr(self, f"_{name}")(query)
            except Exception as exc:  # noqa: BLE001 - try the next search service
                logger.warning("Search on %s failed for %r: %s", name, query, exc)
                continue
            self.searches[name] = self.searches.get(name, 0) + 1
            self.provider = self.provider or name
            return urls
        raise ServiceError(SEARCH_BUSY, f"every search service failed for {query!r} ({', '.join(names)})")

    def search_cost(self) -> float:
        per_search = sum(SEARCH_PRICES.get(n, 0) * c for n, c in self.searches.items())
        return round(per_search + self.search_usage.get("cost_usd", 0.0), 6)

    def _claude(self, query: str) -> list[str]:
        """One search with Claude's web search tool, run by the light model (Haiku 5.5). Only the
        result list is used: pages are then read by read_page, like any other search's results."""
        from .checks import CONFIG

        model = CONFIG["models"]["researcher"]
        tool = {"type": "web_search_20250305", "name": "web_search", "max_uses": 1}
        country = (settings.deep_research_search_country or "").strip().upper()
        if len(country) == 2:
            tool["user_location"] = {"type": "approximate", "country": country}
        body = {"model": model, "max_tokens": 64, "tools": [tool],
                "messages": [{"role": "user", "content": f"Search the web once for: {query[:400]}\n"
                                                         "Then reply with the single word: done"}]}
        reply = (self.claude_post or _post_claude)(body)
        u = reply.get("usage") or {}
        usage = {"input": int(u.get("input_tokens") or 0), "output": int(u.get("output_tokens") or 0),
                 "cache_write": int(u.get("cache_creation_input_tokens") or 0),
                 "cache_read": int(u.get("cache_read_input_tokens") or 0)}
        for key, value in usage.items():
            self.search_usage[key] = self.search_usage.get(key, 0) + value
        self.search_usage["tokens"] = self.search_usage.get("tokens", 0) + sum(usage.values())
        self.search_usage["cost_usd"] = round(self.search_usage.get("cost_usd", 0.0) + cost(model, usage), 6)
        urls = []
        for block in reply.get("content") or []:
            if block.get("type") != "web_search_tool_result":
                continue
            results = block.get("content")
            if not isinstance(results, list):   # an error result: {"type": "web_search_tool_result_error", ...}
                raise TypeError(f"Claude web search error: {(results or {}).get('error_code', 'unknown')}")
            for result in results[: settings.deep_research_results_per_search]:
                url = result.get("url") or ""
                if not url.startswith("http") or url in urls:
                    continue
                urls.append(url)
                self.found.setdefault(url, Found(title=result.get("title") or "",
                                                 date=_iso_date(result.get("page_age") or "")))
        return urls

    def _deepseek(self, query: str) -> list[str]:
        data = self._post(f"{DEEPSEEK}/search", {"query": query[:500], "count": settings.deep_research_results_per_search,
                                                 "need_content": True},
                          {"Authorization": f"Bearer {settings.deepseek_api_key}"})
        urls = []
        for item in data.get("results") or []:
            url = item.get("url") or ""
            if not url or (item.get("rerank_score") is not None and float(item["rerank_score"]) < 0.5):
                continue  # DeepSeek scores 1.5 and above as high quality; below 0.5 is off the subject
            self.found[url] = Found(title=item.get("title") or "", site=item.get("site_name") or "",
                                    date=(item.get("date") or "")[:10], text=item.get("content") or "")
            urls.append(url)
        return urls

    def _brave(self, query: str) -> list[str]:
        from urllib.parse import urlencode

        data = self._get(f"{BRAVE}?{urlencode({'q': query[:400], 'count': settings.deep_research_results_per_search})}",
                         {"Accept": "application/json", "X-Subscription-Token": settings.brave_search_api_key})
        urls = []
        for item in (data.get("web") or {}).get("results") or []:
            url = item.get("url") or ""
            if url:
                self.found[url] = Found(title=item.get("title") or "", site=(item.get("profile") or {}).get("name") or "",
                                        date=_iso_date(item.get("page_age") or ""))
                urls.append(url)
        return urls

    def _tavily(self, query: str) -> list[str]:
        data = self._post(TAVILY, {"query": query[:400], "max_results": settings.deep_research_results_per_search,
                                   "include_raw_content": True},
                          {"Authorization": f"Bearer {settings.tavily_api_key}"})
        urls = []
        for item in data.get("results") or []:
            url = item.get("url") or ""
            if url:
                self.found[url] = Found(title=item.get("title") or "", date=_iso_date(item.get("published_date") or ""),
                                        text=item.get("raw_content") or "")
                urls.append(url)
        return urls

    # ---- page reader ----

    def read_page(self, url: str) -> dict | None:
        hit = self.found.get(url) or Found()
        text, meta = "", {}
        if len(hit.text.strip()) >= 300:
            text = hit.text
        else:
            try:
                text, meta = self._read_here(url)
            except Exception as exc:  # noqa: BLE001 - a page that cannot be read is skipped
                logger.info("Page not read (%s): %s", url, exc)
            if len(text.strip()) < 300 and settings.deepseek_api_key:
                try:
                    data = self._post(f"{DEEPSEEK}/fetch", {"url": url},
                                      {"Authorization": f"Bearer {settings.deepseek_api_key}"})
                    text = data.get("content") or data.get("markdown") or ""
                    meta = {"title": data.get("title") or "", "date": (data.get("date") or "")[:10]}
                except Exception as exc:  # noqa: BLE001
                    logger.info("DeepSeek Fetch could not read %s: %s", url, exc)
        text = _clean(text)
        if len(text) < 300:
            return None
        self.read_ok.add(url)
        self.texts[url] = text
        host = (urlparse(url).hostname or "").removeprefix("www.")
        return {"title": (meta.get("title") or hit.title or host)[:300], "authors": meta.get("authors") or [],
                "publisher": (meta.get("publisher") or hit.site or _publisher(host))[:200],
                "date": meta.get("date") or hit.date or "", "journal": meta.get("journal") or "",
                "text": text[:MAX_PAGE_CHARS]}

    def _read_here(self, url: str) -> tuple[str, dict]:
        _safe_url(url)
        body, kind = self._download(url)
        if "pdf" in kind or url.lower().split("?")[0].endswith(".pdf") or body[:5] == b"%PDF-":
            return _pdf_text(body), {}
        return _html_text(body.decode(_charset(kind), "replace"))

    def link_ok(self, url: str) -> bool:
        if url in self.read_ok:
            return True  # the page was read for this report, so it opens
        try:
            _safe_url(url)
            self._download(url, limit=4096)
            return True
        except urllib.error.HTTPError as exc:
            return exc.code not in (404, 410)  # many sites refuse robots (403) but open for readers
        except Exception:  # noqa: BLE001
            return False

    def similarity(self, report_text: str) -> float:
        """Share (percent) of the report's eight-word runs found word for word in the pages read."""
        # The reference list, search record and links name the sources on purpose: left out.
        body = "\n".join(line for line in report_text.splitlines()
                         if "http" not in line and not line.startswith("**Search record.**"))
        runs = _shingles(body)
        if not runs:
            return 0.0
        source = set()
        for text in self.texts.values():
            source |= _shingles(text)
        return round(100 * len(runs & source) / len(runs), 1)

    # ---- HTTP ----

    def _download(self, url: str, limit: int = MAX_PAGE_BYTES) -> tuple[bytes, str]:
        if self.http_get:
            return self.http_get(url)
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/pdf,*/*"})
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.read(limit), response.headers.get("content-type") or ""

    def _get(self, url: str, headers: dict) -> dict:
        if self.http_get:
            body, _ = self.http_get(url, headers)
            return json.loads(body)
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))

    def _post(self, url: str, payload: dict, headers: dict) -> dict:
        if self.http_post:
            return self.http_post(url, payload, headers)
        request = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), method="POST",
                                         headers={**headers, "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read().decode("utf-8"))


def make_services(web: Web | None = None, call_model=None) -> tuple[Services, Web]:
    web = web or Web()
    return Services(call_model=call_model or make_call_model(), search=web.search, read_page=web.read_page,
                    similarity=web.similarity, link_ok=web.link_ok), web


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

def _safe_url(url: str) -> None:
    """Only public web pages: no local or private addresses (the page reader runs on the server)."""
    parts = urlparse(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ServiceError("not a web address")
    for info in socket.getaddrinfo(parts.hostname, None):
        address = ipaddress.ip_address(info[4][0])
        if address.is_private or address.is_loopback or address.is_link_local or address.is_reserved:
            raise ServiceError("private address")


def _charset(kind: str) -> str:
    match = re.search(r"charset=([\w-]+)", kind or "", re.IGNORECASE)
    return match.group(1) if match else "utf-8"


def _iso_date(text: str) -> str:
    """2026-03-04, "April 30, 2025", "30 April 2025" or "1 week ago"-style text -> YYYY-MM-DD or ""."""
    match = re.search(r"(\d{4})-(\d{2})-(\d{2})", text or "")
    if match:
        return match.group(0)
    from datetime import datetime

    cleaned = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", (text or "").strip())
    for layout in ("%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%d %b %Y", "%B %Y"):
        try:
            return datetime.strptime(cleaned, layout).date().isoformat()  # noqa: DTZ007 - a date, no time
        except ValueError:
            continue
    return ""


def _publisher(host: str) -> str:
    known = {"rbi.org.in": "Reserve Bank of India", "sebi.gov.in": "Securities and Exchange Board of India",
             "irdai.gov.in": "Insurance Regulatory and Development Authority of India", "pib.gov.in": "Press Information Bureau"}
    return known.get(host) or host


def _clean(text: str) -> str:
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text or "")          # markdown images
    text = re.sub(r"\[([^\]]+)\]\((?:https?:)?[^)]*\)", r"\1", text)   # markdown links: keep the words
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()


def _html_text(html: str) -> tuple[str, dict]:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")

    def meta(*names: str) -> str:
        for name in names:
            tag = soup.find("meta", attrs={"name": name}) or soup.find("meta", attrs={"property": name})
            if tag and tag.get("content"):
                return tag["content"].strip()
        return ""

    authors = [tag["content"].strip() for tag in soup.find_all("meta", attrs={"name": "citation_author"}) if tag.get("content")]
    if not authors and meta("author") and len(meta("author")) < 80:
        authors = [meta("author")]
    info = {"title": meta("citation_title", "og:title") or (soup.title.get_text(" ", strip=True) if soup.title else ""),
            "publisher": meta("og:site_name", "citation_publisher"),
            "date": _iso_date(meta("citation_publication_date", "article:published_time", "date", "DC.date") or ""),
            "journal": meta("citation_journal_title"), "authors": [_apa_name(a) for a in authors[:8]]}
    for tag in soup(["script", "style", "noscript", "nav", "header", "footer", "aside", "form", "svg", "iframe"]):
        tag.decompose()
    for table in soup.find_all("table"):   # one row per line, cells kept apart, as the framework asks
        rows = [" | ".join(cell.get_text(" ", strip=True) for cell in row.find_all(["th", "td"]))
                for row in table.find_all("tr")]
        table.replace_with("\n" + "\n".join(r for r in rows if r.strip(" |")) + "\n")
    main = soup.find("article") or soup.find("main") or soup.body or soup
    lines = [line.strip() for line in main.get_text("\n").splitlines()]
    return "\n".join(line for line in lines if len(line) > 1), info


def _apa_name(name: str) -> str:
    """'Asha Rao' or 'Rao, Asha' -> 'Rao, A.'"""
    name = re.sub(r"\s+", " ", name).strip()
    if "," in name:
        family, given = [p.strip() for p in name.split(",", 1)]
    else:
        bits = name.split(" ")
        family, given = bits[-1], " ".join(bits[:-1])
    initials = " ".join(f"{g[0]}." for g in re.split(r"[\s-]+", given) if g)
    return f"{family}, {initials}".strip(", ")


def _pdf_text(body: bytes) -> str:
    import fitz  # PyMuPDF

    with fitz.open(stream=body, filetype="pdf") as document:
        return "\n".join(page.get_text("text") for page in list(document)[:60])


def _shingles(text: str, size: int = 8) -> set[str]:
    words = re.findall(r"[a-z0-9]+", re.sub(r"\[(?:E\d+|C\d+|S|J)\]", " ", text.lower()))
    return {" ".join(words[i:i + size]) for i in range(len(words) - size + 1)}
