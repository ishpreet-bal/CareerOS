# 0009 — Public job-board sources (Greenhouse, Lever, Ashby)

Status: accepted for implementation (M6); **live fetching stays off until you enable it**
Date: 2026-12-02

## Context

Amendment A4 approved free public job-board APIs for M6, on condition that the current
endpoints, rate limits and terms are verified first and recorded here. LinkedIn and Indeed
scraping are excluded.

## Verification (2026-12-02)

| Source | Endpoint used (GET, read-only) | Auth | Documented rate limit | Evidence |
|---|---|---|---|---|
| Greenhouse Job Board API | `https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs?content=true` | none for GET (only the application POST needs a key, which we never use) | none published for the GET board feed | Official docs: https://developers.greenhouse.io/job-board.html |
| Lever Postings API | `https://api.lever.co/v0/postings/{site}?mode=json` (some accounts are served from `api.eu.lever.co`) | none for GET | none found for the GET feed; third-party guides quote 2–10 req/s for *other* Lever APIs and for application POSTs | Developer portal: https://hire.lever.co/developer/postings ; third-party summaries disagree, so treated as unverified |
| Ashby Job Postings API | `https://api.ashbyhq.com/posting-api/job-board/{jobBoardName}` | none (public, documented for populating your own careers page) | none published; one response returns the whole board (no pagination) | Official page: https://developers.ashbyhq.com/docs/public-job-posting-api |

Field names used by the parsers (verified against documentation and public examples):
Greenhouse `jobs[].{id,title,absolute_url,location.name,offices,updated_at,content}` (HTML,
entity-escaped); Lever `[].{id,text,hostedUrl,createdAt(ms),categories.{location,
commitment,allLocations},workplaceType,country,descriptionPlain,lists,additionalPlain}`;
Ashby `jobs[].{id,title,location,secondaryLocations,isListed,isRemote,workplaceType,
employmentType,publishedAt,jobUrl,descriptionPlain,descriptionHtml,address.postalAddress.
addressCountry}`.

**Terms.** All three endpoints exist so that employers' postings can be displayed by third
parties and on custom careers pages. None of the pages reviewed forbids low-volume,
read-only polling of public boards. CareerOS uses them for one person's job search: it
never re-publishes postings, never submits applications through the APIs and never
authenticates. **You should still skim each provider's current terms before enabling
network access** (links above) — this ADR is not legal advice, and terms change.

## Decision

1. Only the three hosts above (`JOB_BOARD_HOSTS` in `core/config.py`) can be contacted,
   only with GET, only for boards you list in `discovery.boards`.
2. **Off by default.** `discovery.allow_network: false`; the default fetcher refuses every
   request. Enabling it requires *both* `allow_network: true` and allowing the three hosts
   in the cloud environment's network policy (see `docs/CONNECTING.md`).
3. Because no limits are published, the client limits itself to
   `requests_per_minute` (default 10) **per host**, with a generic User-Agent that carries
   no personal details, and a 20 s timeout. A typical poll is one request per board.
4. Parsers are pure functions tested against saved, synthetic responses in the real shapes
   (`examples/boards/`). `--from-dir` imports saved responses without any network access.
5. Postings a board no longer lists are marked `closed`, never deleted.
6. Manual import (`careeros jobs add`) covers every other site: you paste the text.

## Consequences

* M6 is fully usable offline (manual + saved responses); live polling is a one-line config
  change plus a network-policy change that only you can make.
* If a provider changes its response shape, the parser raises `SourceError` for that board
  and the others continue.

## Addendum (2026-12-02): aggregated lists, Hacker News, LinkedIn / Indeed / Built In

The owner asked for every source, including LinkedIn, Indeed and Built In.

**Added**
* **SimplifyJobs internship lists** (`kind: simplify`), open data on GitHub
  (`raw.githubusercontent.com/SimplifyJobs/<repo>/dev/.github/scripts/listings.json`).
  One request returns ~18k listings (≈4k active CA/US internships in our categories),
  gathered from company career sites, Workday, iCIMS, Greenhouse and job sites. Each
  listing has title, company, locations, terms, degrees and a sponsorship flag but no
  description; the flags are turned into labelled text ("Listing data from SimplifyJobs:
  ...") so eligibility rules can read them. Only the `SimplifyJobs/` path is allowed.
* **Hacker News "Ask HN: Who is hiring?"** (`kind: hn`) through the public Algolia HN API
  (`hn.algolia.com`): find the newest thread, read its top-level comments.
* Hosts allowed in the "CareerOS" cloud environment: `boards-api.greenhouse.io`,
  `api.lever.co`, `api.ashbyhq.com`, `hn.algolia.com` (GitHub raw content was already
  reachable).

**Not added: automated LinkedIn, Indeed and Built In scraping.** Their terms of service
prohibit automated collection, their robots.txt files disallow it, and Indeed and
LinkedIn block it with bot detection that would have to be evaded. Doing it anyway would
put your own accounts and IP at risk for little gain: much of what they list is already
in the SimplifyJobs data or on the employers' own Greenhouse/Lever/Ashby/Workday boards.
For a posting you find there, `careeros jobs add --company ... --title ... --file
posting.txt --url ...` imports it in seconds. If a site offers an official feed or API
later (or you get partner API access), it can be added like the sources above.
