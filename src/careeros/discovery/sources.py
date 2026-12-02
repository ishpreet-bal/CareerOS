"""Public job-board clients (ADR 0009) and the network gate.

Each source is split into a pure *parser* (JSON -> ``RawPosting``; fully tested against
saved fixtures) and a URL builder. Fetching goes through a ``Fetcher``:

* ``OfflineFetcher`` (default) refuses every request - live fetching is off;
* ``DirectoryFetcher`` reads saved responses from a folder (``<kind>-<slug>.json``), for
  demos, tests and boards you downloaded by hand;
* ``HttpFetcher`` performs real GETs, only when ``discovery.allow_network`` is true, only
  to the three verified hosts, with a per-host rate limit and a generic User-Agent.

Nothing here authenticates, posts applications or scrapes HTML pages.
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote, urlparse

from careeros.core.config import JOB_BOARD_HOSTS, BoardConfig, DiscoveryConfig
from careeros.core.errors import CareerOSError
from careeros.discovery.normalize import RawPosting, countries_from_location, html_to_text

USER_AGENT = "CareerOS/0.1 (personal job search tool; low-volume polling)"


class SourceError(CareerOSError):
    pass


class NetworkDisabledError(SourceError):
    pass


# ================================================================== URLs
def board_url(board: BoardConfig) -> str:
    slug = quote(board.slug, safe="")
    if board.kind == "greenhouse":
        return f"https://{JOB_BOARD_HOSTS['greenhouse']}/v1/boards/{slug}/jobs?content=true"
    if board.kind == "lever":
        return f"https://{JOB_BOARD_HOSTS['lever']}/v0/postings/{slug}?mode=json"
    if board.kind == "simplify":
        return (
            f"https://{JOB_BOARD_HOSTS['simplify']}/SimplifyJobs/{slug}/dev/.github/scripts/"
            "listings.json"
        )
    if board.kind == "hn":
        return (
            f"https://{JOB_BOARD_HOSTS['hn']}/api/v1/search_by_date?"
            "tags=story,author_whoishiring&query=who%20is%20hiring&hitsPerPage=5"
        )
    return f"https://{JOB_BOARD_HOSTS['ashby']}/posting-api/job-board/{slug}"


def hn_thread_url(story_id: int) -> str:
    return f"https://{JOB_BOARD_HOSTS['hn']}/api/v1/items/{int(story_id)}"


# ================================================================== parsers
def _iso_from_ms(ms: Any) -> str | None:
    if not isinstance(ms, int | float):
        return None
    return datetime.fromtimestamp(ms / 1000, tz=UTC).isoformat(timespec="seconds")


def parse_greenhouse(payload: Any, company: str) -> list[RawPosting]:
    jobs = payload.get("jobs") if isinstance(payload, dict) else None
    if not isinstance(jobs, list):
        raise SourceError("greenhouse: response has no 'jobs' list")
    out = []
    for j in jobs:
        if not isinstance(j, dict) or "id" not in j or not j.get("title"):
            continue
        loc = (j.get("location") or {}).get("name") if isinstance(j.get("location"), dict) else None
        offices = [o.get("name") for o in j.get("offices") or [] if isinstance(o, dict)]
        out.append(
            RawPosting(
                source="greenhouse",
                external_id=str(j["id"]),
                title=str(j["title"]).strip(),
                company=company,
                url=j.get("absolute_url"),
                location=loc or (", ".join(o for o in offices if o) or None),
                description=html_to_text(j.get("content")),
                posted_at=j.get("updated_at"),
            )
        )
    return out


def parse_lever(payload: Any, company: str) -> list[RawPosting]:
    if not isinstance(payload, list):
        raise SourceError("lever: response is not a list of postings")
    out = []
    for p in payload:
        if not isinstance(p, dict) or not p.get("id") or not p.get("text"):
            continue
        cats = p.get("categories") or {}
        lists = "\n".join(
            f"{li.get('text', '')}\n{html_to_text(li.get('content'))}"
            for li in p.get("lists") or []
            if isinstance(li, dict)
        )
        description = "\n".join(
            x
            for x in (
                p.get("descriptionPlain") or html_to_text(p.get("description")),
                lists,
                p.get("additionalPlain") or "",
            )
            if x
        )
        locs = cats.get("allLocations") or ([cats["location"]] if cats.get("location") else [])
        out.append(
            RawPosting(
                source="lever",
                external_id=str(p["id"]),
                title=str(p["text"]).strip(),
                company=company,
                url=p.get("hostedUrl"),
                location=", ".join(locs) or None,
                description=description,
                employment_type=cats.get("commitment"),
                posted_at=_iso_from_ms(p.get("createdAt")),
                workplace=p.get("workplaceType"),
                extra_countries=[p["country"]] if isinstance(p.get("country"), str) else [],
            )
        )
    return out


def parse_ashby(payload: Any, company: str) -> list[RawPosting]:
    jobs = payload.get("jobs") if isinstance(payload, dict) else None
    if not isinstance(jobs, list):
        raise SourceError("ashby: response has no 'jobs' list")
    out = []
    for j in jobs:
        if not isinstance(j, dict) or not j.get("id") or not j.get("title"):
            continue
        if j.get("isListed") is False:
            continue
        locs = [j.get("location")] + [
            s.get("location") for s in j.get("secondaryLocations") or [] if isinstance(s, dict)
        ]
        country = (((j.get("address") or {}).get("postalAddress") or {}) or {}).get(
            "addressCountry"
        )
        workplace = j.get("workplaceType") or ("Remote" if j.get("isRemote") else None)
        out.append(
            RawPosting(
                source="ashby",
                external_id=str(j["id"]),
                title=str(j["title"]).strip(),
                company=company,
                url=j.get("jobUrl"),
                location=", ".join(x for x in locs if x) or None,
                description=j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml")),
                employment_type=j.get("employmentType"),
                posted_at=j.get("publishedAt"),
                workplace=workplace,
                extra_countries=[country] if isinstance(country, str) and country else [],
            )
        )
    return out


_SPONSORSHIP_TEXT = {
    "Offers Sponsorship": "Visa sponsorship is available.",
    "Does Not Offer Sponsorship": "This role does not offer visa sponsorship.",
    "U.S. Citizenship is Required": "Must be a U.S. citizen.",
}


def parse_simplify(
    payload: Any,
    company: str,
    *,
    categories: tuple[str, ...] = (),
    countries: tuple[str, ...] = (),
) -> list[RawPosting]:
    """SimplifyJobs' open internship list (``listings.json``). Only active, visible
    postings in the wanted categories and countries (or remote). The list has no job
    descriptions: the description is the list's own metadata, labelled as such."""
    del company  # an aggregator: each posting names its employer
    if not isinstance(payload, list):
        raise SourceError("simplify: listings.json is not a list")
    wanted_cat = {c.lower() for c in categories}
    wanted = set(countries)
    out = []
    for x in payload:
        if not isinstance(x, dict) or not x.get("active") or x.get("is_visible") is False:
            continue
        if not x.get("id") or not x.get("title") or not x.get("company_name"):
            continue
        category = str(x.get("category") or "")
        if wanted_cat and category.lower() not in wanted_cat:
            continue
        locations = [str(loc) for loc in x.get("locations") or []]
        remote = any("remote" in loc.lower() for loc in locations)
        found = {c for loc in locations for c in countries_from_location(loc)}
        if wanted and not (found & wanted) and not remote:
            continue
        terms = [t for t in x.get("terms") or [] if t and t != "N/A"]
        parts = [f"Listing data from SimplifyJobs: {category} internship."]
        if terms:
            parts.append("Terms: " + ", ".join(terms) + ".")
        if x.get("degrees"):
            parts.append("Degrees: " + ", ".join(map(str, x["degrees"])) + ".")
        sponsorship = _SPONSORSHIP_TEXT.get(str(x.get("sponsorship")))
        if sponsorship:
            parts.append(sponsorship)
        out.append(
            RawPosting(
                source="simplify",
                external_id=str(x["id"]),
                title=str(x["title"]).strip(),
                company=str(x["company_name"]).strip(),
                url=x.get("url"),
                location="; ".join(locations) or None,
                description=" ".join(parts),
                employment_type="Intern",
                posted_at=_iso_from_ms(int(x["date_posted"]) * 1000)
                if isinstance(x.get("date_posted"), int)
                else None,
                workplace="Remote" if remote else None,
                extra_countries=sorted(found),
            )
        )
    return out


_HN_ROLE = re.compile(r"intern|co-?op|engineer|developer|scientist|researcher", re.I)


def parse_hn(payload: Any, company: str) -> list[RawPosting]:
    """Top-level comments of one "Ask HN: Who is hiring?" thread. By convention the
    first line is ``Company | Role | Location | ...``."""
    del company
    if not isinstance(payload, dict) or not isinstance(payload.get("children"), list):
        raise SourceError("hn: thread has no comments")
    out = []
    for c in payload["children"]:
        if not isinstance(c, dict) or not c.get("text") or not c.get("id"):
            continue
        text = html_to_text(c["text"])
        first = text.split("\n", 1)[0]
        cells = [p.strip() for p in first.split("|") if p.strip()]
        if len(cells) < 2:
            continue
        role = next((p for p in cells[1:] if _HN_ROLE.search(p)), cells[1])
        location = next(
            (p for p in cells[1:] if p is not role and countries_from_location(p)), None
        )
        remote = any(re.search(r"\bremote\b", p, re.I) for p in cells)
        out.append(
            RawPosting(
                source="hn",
                external_id=str(c["id"]),
                title=role[:160],
                company=cells[0][:120],
                url=f"https://news.ycombinator.com/item?id={int(c['id'])}",
                location=location,
                description=text,
                posted_at=c.get("created_at"),
                workplace="Remote" if remote else None,
            )
        )
    return out


PARSERS: dict[str, Callable[[Any, str], list[RawPosting]]] = {
    "greenhouse": parse_greenhouse,
    "lever": parse_lever,
    "ashby": parse_ashby,
    "simplify": parse_simplify,
    "hn": parse_hn,
}


# ================================================================== fetchers
class Fetcher(Protocol):
    def get_json(self, board: BoardConfig) -> Any: ...


class OfflineFetcher:
    """Default: live fetching is off (ADR 0009)."""

    def get_json(self, board: BoardConfig) -> Any:
        raise NetworkDisabledError(
            "Live job-board fetching is disabled. Set discovery.allow_network: true in "
            "config/careeros.yaml and allow the board hosts in the environment's network "
            "policy (see docs/CONNECTING.md), or use --from-dir with saved responses."
        )


class DirectoryFetcher:
    """Saved responses: ``<dir>/<kind>-<slug>.json``."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def get_json(self, board: BoardConfig) -> Any:
        path = self.directory / f"{board.kind}-{board.slug}.json"
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise SourceError(f"no saved response {path.name} in {self.directory}") from exc
        except json.JSONDecodeError as exc:
            raise SourceError(f"{path.name} is not valid JSON: {exc}") from exc


class HttpFetcher:
    """Real GETs to the verified job-board hosts only. Rate-limited per host."""

    def __init__(
        self,
        config: DiscoveryConfig,
        *,
        opener: Callable[..., Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if not config.allow_network:
            raise NetworkDisabledError("discovery.allow_network is false")
        self.config = config
        self._open = opener or urllib.request.urlopen
        self._sleep, self._now = sleep, monotonic
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()

    def _throttle(self, host: str) -> None:
        gap = 60.0 / self.config.requests_per_minute
        with self._lock:
            last = self._last.get(host)
            now = self._now()
            if last is not None and now - last < gap:
                self._sleep(gap - (now - last))
            self._last[host] = self._now()

    def get_json(self, board: BoardConfig) -> Any:
        payload = self._get(board, board_url(board))
        if board.kind != "hn":
            return payload
        hits = [h for h in (payload or {}).get("hits", []) if "hiring" in str(h.get("title"))]
        if not hits:
            raise SourceError("hn: no 'Who is hiring?' thread found")
        newest = max(hits, key=lambda h: int(h.get("created_at_i") or 0))
        return self._get(board, hn_thread_url(int(newest["objectID"])))

    def _get(self, board: BoardConfig, url: str) -> Any:
        parsed = urlparse(url)
        host = parsed.hostname or ""
        if host != JOB_BOARD_HOSTS[board.kind]:
            raise SourceError(f"host {host!r} is not the approved host for {board.kind}")
        if board.kind == "simplify" and not parsed.path.startswith("/SimplifyJobs/"):
            raise SourceError("simplify: only SimplifyJobs repositories may be read")
        self._throttle(host)
        req = urllib.request.Request(  # noqa: S310 - https URL to an allowlisted host
            url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
        )
        try:
            with self._open(req, timeout=self.config.timeout_seconds) as resp:
                status = getattr(resp, "status", 200)
                if status != 200:
                    raise SourceError(f"{board.kind}/{board.slug}: HTTP {status}")
                return json.loads(resp.read().decode("utf-8"))
        except SourceError:
            raise
        except Exception as exc:  # network errors, HTTP errors, bad JSON
            raise SourceError(f"{board.kind}/{board.slug}: {type(exc).__name__}: {exc}") from exc


def make_fetcher(config: DiscoveryConfig, from_dir: Path | None = None) -> Fetcher:
    if from_dir is not None:
        return DirectoryFetcher(from_dir)
    if config.allow_network:
        return HttpFetcher(config)
    return OfflineFetcher()
