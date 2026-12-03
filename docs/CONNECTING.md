# Connecting CareerOS — what is left for you

Everything that could be built and tested without your data, your accounts or your
approval is done (M0–M9, plus the M10 scaffolding). What remains are the steps only you
can take. Each is independent; do them in any order. `careeros real check` and
`careeros profile validate` show what is still missing.

| # | Step | Needs from you | Unlocks |
|---|---|---|---|
| 1 | Your real profile | your facts, writing samples, work-authorization answers | matching, eligibility, documents about *you* |
| 2 | Where your data lives | a decision (and maybe a place) | data surviving beyond one cloud session |
| 3 | Live job boards | a list of employers, a network-policy change | automatic discovery |
| 4 | Real AI models (M10) | provider, models, monthly cap, expiry, API key | real drafts instead of simulated ones |

**Status (2026-12-02):** step 1 is done except the answers only you can give (work
authorization, graduation date, available terms); step 3 is done (SimplifyJobs, Hacker
News and 30 employer boards, network allowed in the "CareerOS" cloud environment); step 2 is yours,
and step 4 needs only your API key. The profile lives at `~/careeros-private/profile.yaml` (outside git) -
keep your own copy, because a cloud container is temporary.

Nothing here is required for the others: with only step 1 you can already add postings by
hand (`careeros jobs add`) and produce truthful, template-based packages
(`careeros apply prepare <job> --deterministic`) at $0.

---

## 1. Your real profile (personal data — never in git)

1. Use a separate personal database, outside the repository. Create `config/careeros.yaml`
   (gitignored) from `config/careeros.example.yaml` and set:
   ```yaml
   storage:
     dataset_kind: personal
     data_dir: ~/careeros-data        # anywhere outside a git repository
   ```
2. Copy `examples/profile/profile.example.yaml` to a private folder, e.g.
   `~/careeros-private/profile.yaml`, and replace the synthetic content with yours. Rules:
   one atomic, checkable statement per fact; give each fact a stable `key`; put numbers
   only where they are true. Add 1–3 of your own writing samples (`writing_samples`) so
   letters can be compared with your style. A Markdown layout is also accepted
   (`examples/profile/profile.example.md`).
3. Import and check:
   ```bash
   careeros init
   careeros profile import ~/careeros-private/profile.yaml
   careeros profile validate
   ```
   Re-import after every edit; fact ids (and every citation of them) stay stable.
4. **Work authorization is never assumed** (amendment A3). Until you set it, every job
   shows `needs_user_confirmation`. Set it per country only if you are sure:
   ```bash
   careeros profile set-auth CA citizen --confirm
   careeros profile set-auth US requires_sponsorship --confirm
   ```

CareerOS refuses to import a personal profile from inside a git repository and refuses to
put its data directory, backups or snapshots inside one.

## 2. Where your data lives (decision: yours)

A cloud development session's container is **temporary**: when it is reclaimed, a data
directory inside it is gone. Options, cheapest first (architecture §9.4, ADR 0005):

* **Run CareerOS on your own computer** (Python 3.12+, `pip install -e .`). The data
  directory then lives on your disk. Nothing else needed.
* **Encrypted snapshots** you carry between sessions:
  ```bash
  careeros snapshot create --to ~/somewhere-safe/careeros-2026-12-02.snap   # prompts for a passphrase
  careeros snapshot restore ~/somewhere-safe/careeros-2026-12-02.snap
  ```
  AES-256-GCM, scrypt key from your passphrase; lose the passphrase and the snapshot is
  unreadable. Where you keep the file (USB drive, your own cloud folder) is up to you —
  CareerOS never uploads anything. Never commit a snapshot.
* **Durable storage service** — not selected (A2/A11: no paid service without your
  approval). The storage interfaces (`PersonalDataStore`, `BlobStore`) are where a backend
  would plug in.

## 3. Live job boards (ADR 0009)

1. Skim each provider's current terms (links in `docs/decisions/0009-public-job-board-sources.md`).
2. List employers that post on a public Greenhouse, Lever or Ashby board in
   `config/careeros.yaml`:
   ```yaml
   discovery:
     allow_network: true
     boards:
       - {kind: greenhouse, slug: <token from boards.greenhouse.io/TOKEN>, company: <Name>}
       - {kind: lever,      slug: <site from jobs.lever.co/SITE>,           company: <Name>}
       - {kind: ashby,      slug: <name from jobs.ashbyhq.com/NAME>,        company: <Name>}
   ```
3. Allow exactly these hosts in the cloud environment's network policy (environment
   settings in the Claude app; not needed on your own computer):
   `boards-api.greenhouse.io`, `api.lever.co`, `api.ashbyhq.com`.
4. Run the pipeline:
   ```bash
   careeros jobs discover && careeros jobs assess && careeros jobs match && careeros shortlist
   ```

Without step 3 you can still save a board's JSON by hand and import it:
`careeros jobs discover --from-dir <folder> --board greenhouse:<token>:<Name>`.
LinkedIn and Indeed are never scraped; paste such postings with `careeros jobs add`.

## 4. Real AI models (M10 — approved 2026-12-02)

**Approved:** Anthropic, Claude Haiku 5.5 (`claude-tier3`) and Sonnet 5.5 (`claude-tier2`),
**$5/month hard cap**, expires 2027-01-01 (renew with `careeros real approve ...`). Opus is
not approved, so the two Opus-only task types (novel-objective planning and the critical
strategic review in the demo playbook) stop and ask you instead of running.

How it is enforced, on **every** call (`llm/safety.py`, `llm/real/approval.py`):
`execution.mode: real` + `allow_real_models` + the model listed in `real_models`; a valid,
unexpired approval record naming the model; no `KILL` file in the data directory;
`budgets.real_monthly_usd` ≤ the approved cap; and a reservation against a separate
**real** monthly ledger before the call is made. In real mode no simulator is used, so an
output is never silently fake. The committed config stays `mock`; only your local,
gitignored `config/careeros.yaml` switches to real.

**What to load:** a Claude-written package (resume rewrite + cover letter on Sonnet 5.5,
each independently reviewed) measured about **$0.08**, roughly $0.10-0.15 when a draft is
sent back for a rewrite. The $5/month cap is therefore about 35-60 packages a month.
Loading **$10** of credit covers two months at the cap; set a $5 monthly spend limit on
the key's workspace in the Anthropic Console as a second safety net. Template packages
(`--deterministic`) cost $0 and are always available.

**Your one remaining step — the API key.** Anthropic keys cannot be stored as network
secrets, so it goes in an environment variable:
1. Create a key in the Anthropic Console (consider a workspace spend limit of $5 too).
2. Cloud: open the environment menu in the session title bar → the **CareerOS**
   environment → Edit → environment variables → add `ANTHROPIC_API_KEY`. Note that anyone
   and any command using that environment can read environment variables. Start a new
   session to pick it up. On your own computer: run `careeros real set-key` (hidden
   prompt; stored at `~/.config/careeros/anthropic_api_key`, readable only by you).
3. `careeros real check` → every box ticked. Then e.g. `careeros apply prepare <job>`.

Emergency stop: `touch <data dir>/KILL` (blocks the next call). Back to simulated: set
`execution.mode: mock`, remove `allow_real_models`/`real_models` and set
`real_monthly_usd: 0.0` in `config/careeros.yaml`.

## 5. Applying for you (ADR 0012)

CareerOS fills Greenhouse, Ashby and Lever application forms and submits the batches you
approve. Other systems (Workday, company sites) keep the apply kit in each package.

1. **Standing answers** - fill `preferences.application` in your private profile (phone,
   address, city, work authorization and sponsorship for CA/US, graduation, in-person,
   full-time-after, demographic choices) and re-import it. Anything left null is asked the
   first time a form needs it.
2. **Network** - the environment must allow `job-boards.greenhouse.io`,
   `boards.greenhouse.io`, `job-boards.cdn.greenhouse.io`,
   `api-geocode-earth-proxy.greenhouse.io`, `jobs.ashbyhq.com`, `cdn.ashbyprd.com`,
   `jobs.lever.co` and the reCAPTCHA/hCaptcha hosts those forms load.
3. **Browser** - `pip install -e '.[apply]'`, then `playwright install chromium` (not needed
   where a Chromium is already installed).
4. **Config** - `apply.allow_network: true` to read forms; `apply.allow_submit: true` to
   send approved batches. Limits: `max_per_day`, `seconds_between`.
5. **Each batch** - `careeros apply fill` -> open `review.html` -> `careeros apply answer
   "<question>" "<answer>"` for anything marked NEEDS YOUR ANSWER -> `careeros apply
   approve` -> `careeros apply submit` (try `--dry-run` first: it fills each form and
   screenshots it without sending). Create `<data dir>/apply/STOP` to halt submitting.

## Not built (optional, by design)

* **Manual AI bridge** (amendment A5: optional future capability) — copying prompts into a
  chat by hand. Not needed for normal operation; ask if you want it.
* **PDF rendering** — documents are Markdown today; convert with any tool you like.
