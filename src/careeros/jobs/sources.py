"""Job sources (M6): public ATS board parsers, a gated fetcher, and manual import.

Parsers turn a board's JSON into ``RawPosting``. They are tested against synthetic
fixtures shaped like each board's documented response (ADR 0009 records which fields were
verified against the provider's own documentation and which are not yet).

Live fetching is OFF by default; the user turns it on with ``sources.live_fetch_enabled``
(ADR 0009 records the response shapes verified against the live APIs on 2026-12-08).
LinkedIn and Indeed are never fetched.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from careeros.core.config import BoardConfig, SourcesConfig
from careeros.core.errors import CareerOSError
from careeros.text import html_to_text

BLOCKED_HOSTS = ("linkedin.com", "indeed.com", "indeed.ca")


class SourceError(CareerOSError):
    pass


class LiveFetchDisabledError(SourceError):
    pass


@dataclass
class RawPosting:
    company: str
    title: str
    description: str
    url: str | None = None
    location: str | None = None
    external_id: str | None = None
    source_kind: str = "manual"
    posted_at: str | None = None
    employment_type: str | None = None
    workplace: str | None = None  # remote / hybrid / onsite, when the board says so
    country_hint: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def board_url(board: BoardConfig) -> str:
    slug = urllib.parse.quote(board.slug)
    if board.kind == "greenhouse":
        return f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
    if board.kind == "lever":
        return f"https://api.lever.co/v0/postings/{slug}?mode=json"
    return f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"


# ------------------------------------------------------------------ parsers
def parse_greenhouse(data: Any, company: str) -> list[RawPosting]:
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(jobs, list):
        raise SourceError("Greenhouse response has no 'jobs' list")
    out = []
    for j in jobs:
        loc = (j.get("location") or {}).get("name")
        out.append(
            RawPosting(
                company=company,
                title=str(j.get("title") or "").strip(),
                description=html_to_text(j.get("content")),
                url=j.get("absolute_url"),
                location=loc,
                external_id=str(j["id"]) if j.get("id") is not None else None,
                source_kind="greenhouse",
                posted_at=j.get("updated_at") or j.get("first_published"),
                extra={
                    "departments": [d.get("name") for d in j.get("departments") or []],
                    **(
                        {"deadline": str(j["application_deadline"])[:10]}
                        if j.get("application_deadline")
                        else {}
                    ),
                },
            )
        )
    return [p for p in out if p.title]


def parse_lever(data: Any, company: str) -> list[RawPosting]:
    if not isinstance(data, list):
        raise SourceError("Lever response must be a list of postings")
    out = []
    for j in data:
        cats = j.get("categories") or {}
        parts = [j.get("descriptionPlain") or html_to_text(j.get("description"))]
        for lst in j.get("lists") or []:
            parts.append(f"{lst.get('text', '')}\n{html_to_text(lst.get('content'))}")
        parts.append(j.get("additionalPlain") or html_to_text(j.get("additional")))
        workplace = {"on-site": "onsite", "remote": "remote", "hybrid": "hybrid"}.get(
            str(j.get("workplaceType") or "")
        )
        out.append(
            RawPosting(
                company=company,
                title=str(j.get("text") or "").strip(),
                description="\n\n".join(p for p in parts if p).strip(),
                url=j.get("hostedUrl") or j.get("applyUrl"),
                location=cats.get("location"),
                external_id=str(j["id"]) if j.get("id") else None,
                source_kind="lever",
                employment_type=cats.get("commitment"),
                workplace=workplace,
                country_hint=j.get("country"),
                extra={"team": cats.get("team"), "department": cats.get("department")},
            )
        )
    return [p for p in out if p.title]


def parse_ashby(data: Any, company: str) -> list[RawPosting]:
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(jobs, list):
        raise SourceError("Ashby response has no 'jobs' list")
    out = []
    for j in jobs:
        if j.get("isListed") is False:
            continue
        workplace = None
        if j.get("isRemote"):
            workplace = "remote"
        out.append(
            RawPosting(
                company=company,
                title=str(j.get("title") or "").strip(),
                description=j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml")),
                url=j.get("jobUrl") or j.get("applyUrl"),
                location="; ".join(
                    [str(j.get("location") or "")]
                    + [str(x.get("location")) for x in j.get("secondaryLocations") or []]
                ).strip("; ")
                or None,
                external_id=str(j["id"]) if j.get("id") else None,
                source_kind="ashby",
                posted_at=j.get("publishedAt"),
                employment_type=j.get("employmentType"),
                workplace=workplace,
                extra={"department": j.get("department"), "team": j.get("team")},
            )
        )
    return [p for p in out if p.title]


PARSERS = {"greenhouse": parse_greenhouse, "lever": parse_lever, "ashby": parse_ashby}


def parse_board(kind: str, data: Any, company: str) -> list[RawPosting]:
    try:
        return PARSERS[kind](data, company)
    except KeyError as exc:
        raise SourceError(f"Unknown board kind {kind!r}") from exc


def parse_manual(items: Any) -> list[RawPosting]:
    """Postings the user pasted or saved: a list of {company, title, description, ...}."""
    if isinstance(items, dict):
        items = items.get("postings", [items])
    if not isinstance(items, list):
        raise SourceError("Manual import must be a list of postings")
    out = []
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            raise SourceError(f"posting {i} must be a mapping")
        missing = [k for k in ("company", "title", "description") if not it.get(k)]
        if missing:
            raise SourceError(f"posting {i} is missing: {', '.join(missing)}")
        url = it.get("url")  # recorded as given; manual postings are never fetched
        out.append(
            RawPosting(
                company=str(it["company"]).strip(),
                title=str(it["title"]).strip(),
                description=html_to_text(str(it["description"])),
                url=url,
                location=it.get("location"),
                external_id=it.get("external_id"),
                source_kind="manual",
                posted_at=it.get("posted_at"),
                employment_type=it.get("employment_type"),
                workplace=it.get("workplace"),
                extra={"deadline": it.get("deadline")} if it.get("deadline") else {},
            )
        )
    return out


# ------------------------------------------------------------------ fetcher
class Fetcher:
    """Polite, gated HTTP GET for public board JSON. One request at a time per host."""

    def __init__(self, cfg: SourcesConfig, opener: Any = None) -> None:
        self.cfg = cfg
        self._open = opener or urllib.request.urlopen
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()

    def get_json(self, url: str) -> Any:
        if not self.cfg.live_fetch_enabled:
            raise LiveFetchDisabledError(
                "Live fetching is off (sources.live_fetch_enabled: false). Turn it on in your "
                "config/careeros.yaml and list boards under sources.boards (ADR 0009), or "
                "add postings with `careeros jobs add` / `careeros jobs import`."
            )
        host = urllib.parse.urlparse(url).hostname or ""
        if url.split(":", 1)[0] != "https" or any(host.endswith(b) for b in BLOCKED_HOSTS):
            raise SourceError(f"Refusing to fetch {url}")
        with self._lock:
            wait = self.cfg.min_interval_seconds - (time.monotonic() - self._last.get(host, -1e9))
            if wait > 0:
                time.sleep(wait)
            self._last[host] = time.monotonic()
        req = urllib.request.Request(  # noqa: S310 - https only, checked above
            url, headers={"User-Agent": self.cfg.user_agent, "Accept": "application/json"}
        )
        try:
            with self._open(req, timeout=self.cfg.timeout_seconds) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (OSError, ValueError) as exc:
            raise SourceError(f"Fetching {url} failed: {exc}") from exc

    def fetch_board(self, board: BoardConfig) -> list[RawPosting]:
        return parse_board(board.kind, self.get_json(board_url(board)), board.company)
