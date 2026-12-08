# ADR 0009: Public job-board sources (Greenhouse, Lever, Ashby) and manual import

- Status: accepted; live fetching enabled by the user (see ADR 0010 and the update below)
- Date: 2026-12-08

## Context

Amendment A4 approves the free public job-board APIs of Greenhouse, Lever and Ashby for
M6, but requires their current endpoints, rate limits and terms to be verified and recorded
here *before* implementation, and live fetching only after this ADR and the environment's
network allowlist are approved. LinkedIn and Indeed are never scraped.

## What was verified (2026-12-08)

The provider documentation was read from this development session. Only one of the three
sources was reachable; the others failed DNS resolution through the session's network
allowlist, so they are **not verified** and nothing below claims otherwise.

| Source | Page read | Result |
|---|---|---|
| Lever | `github.com/lever/postings-api` (README) | **Verified (README only).** Below. |
| Lever | `hire.lever.co/developer/documentation` | Not reachable (DNS). Unverified. |
| Greenhouse | `developers.greenhouse.io/job-board.html` | Not reachable (DNS). **Unverified.** |
| Ashby | `developers.ashbyhq.com/docs/public-job-posting-api` | Not reachable (DNS). **Unverified.** |

**Lever (from the README):**

- List: `GET https://api.lever.co/v0/postings/<site>?mode=json` (EU:
  `api.eu.lever.co`), optional `skip`/`limit` and filters (location, commitment, team,
  department, level, group). Single posting: `/v0/postings/<site>/<posting-id>`.
- No authentication for reading published postings. An API key is needed only to POST
  applications - which CareerOS never does.
- Fields used: `id`, `text` (title), `categories` (location, commitment, team,
  department), `country`, `descriptionPlain`/`description`, `lists` (`text`, `content`),
  `additionalPlain`, `hostedUrl`, `applyUrl`, `workplaceType`
  (`unspecified`/`on-site`/`remote`/`hybrid`). No timestamps are documented.
- Rate limits: only the application POST is documented (2 requests per second, may change
  without notice). Nothing is documented for reads.
- Terms: the README describes the API as designed to help build a job site, and says
  published postings are publicly viewable and "may be scraped by third parties". It does
  not state full terms of use; those were on the unreachable documentation site.

**Greenhouse and Ashby:** the parsers use response shapes recalled from prior knowledge, not read
from current documentation
(Greenhouse: `GET boards-api.greenhouse.io/v1/boards/<token>/jobs?content=true`, fields
`jobs[].id/title/absolute_url/location.name/updated_at/content/departments`; Ashby:
`GET api.ashbyhq.com/posting-api/job-board/<name>`, fields
`jobs[].id/title/location/isRemote/isListed/descriptionPlain/descriptionHtml/jobUrl/
employmentType/publishedAt`). **These are assumptions until checked against the
providers' pages**; the tests run on synthetic fixtures of that shape and would not detect
a difference from the real responses.

## Decision

1. Implement parsers for all three formats, tested on synthetic fixtures, plus **manual
   import** (`careeros jobs add` for pasted postings, `careeros jobs import` for a list or
   for a board's JSON the user saved from their own browser). Manual import is the
   supported route until live fetching is enabled; it needs no network access from
   CareerOS.
2. Implement a fetcher that is **off by default** (`sources.live_fetch_enabled: false`).
   When enabled it: fetches only `https` URLs; refuses LinkedIn and Indeed hosts; sends
   an identifying User-Agent; makes one request at a time per host with at least
   `min_interval_seconds` (default 6 s) between requests; and reads only the boards the
   user lists in configuration. It never POSTs.
3. It is the only module allowed a network import (`urllib.request`, standard library);
   a test enforces this and that the model layer never imports it.

## Before enabling live fetching (open items)

1. Read the Greenhouse and Ashby developer pages (and Lever's full documentation) and
   update this ADR: endpoints, response fields, any rate-limit or caching guidance, and
   any terms restricting third-party use. Adjust the parsers if a field differs.
2. Approve the environment's network allowlist for the exact API hosts
   (`boards-api.greenhouse.io`, `api.lever.co`, `api.ashbyhq.com`).
3. Then set `sources.live_fetch_enabled: true` and list boards under `sources.boards`.

## Consequences

- The full workflow works today on postings the user adds by hand, at $0 and with no
  network access from CareerOS.
- Volume stays tiny (a handful of boards, polled on demand), well inside any reasonable
  use of a public endpoint; the polite-fetch rules apply regardless of documentation.

## Update (2026-12-08): live responses verified; live fetching enabled

The user chose to enable live fetching (ADR 0010). Through the session's approved network
allowlist, the three public read endpoints were called once each on real company boards
(a Greenhouse board, a Lever board, an Ashby board) and the response shapes compared with
the parsers' assumptions:

| Source | Endpoint | Result |
|---|---|---|
| Greenhouse | `GET boards-api.greenhouse.io/v1/boards/<token>/jobs?content=true` | Matches: `jobs[].id/title/absolute_url/location.name/updated_at/first_published/content/departments`, plus `application_deadline` (now used), `company_name`, `offices`. `content` is HTML-escaped (handled). `Cache-Control: max-age=0`. |
| Lever | `GET api.lever.co/v0/postings/<site>?mode=json` | Matches the README: `id/text/categories/country/descriptionPlain/lists/additionalPlain/hostedUrl/applyUrl/workplaceType`, plus `createdAt`. |
| Ashby | `GET api.ashbyhq.com/posting-api/job-board/<name>?includeCompensation=true` | Matches: `jobs[].id/title/location/isRemote/isListed/descriptionPlain/descriptionHtml/jobUrl/applyUrl/employmentType/publishedAt`, plus `secondaryLocations` (now used), `address`, `workplaceType`, `compensation`. `Cache-Control: max-age=60`. |

None of the responses carried rate-limit headers. The developer documentation sites
(`developers.greenhouse.io`, `developers.ashbyhq.com`, `hire.lever.co/developer`) are still
not on the network allowlist, so their written terms were **not** read; the decision to
proceed is the user's. The polite-fetch rules above (https only, one request at a time per
host, at least 6 s apart, only the boards the user lists, never POST) keep volume tiny.

To use it: in your `config/careeros.yaml` set `sources.live_fetch_enabled: true` and list
boards, e.g. `{kind: lever, slug: <company>, company: "<Company>"}`. The slug is the part
of the board's public URL after the host.
