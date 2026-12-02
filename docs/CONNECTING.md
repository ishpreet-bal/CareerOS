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

## 4. Real AI models (M10 — only with your written approval)

Today every model call is simulated and four independent locks make real calls
impossible. The adapter for Claude is already written and tested
(`src/careeros/llm/real/anthropic_adapter.py`, official SDK, SDK retries disabled so every
retry is budgeted). To go live:

1. **Decide and record the approval** (provider, models, monthly cap, expiry ≤ 90 days):
   ```bash
   careeros real approve --model claude-tier3 --model claude-tier2 --cap 5 --days 30 \
     --by "<you>" --i-understand-this-costs-money
   ```
   The record goes to `<data dir>/approvals/real-execution.yaml`. A file named `KILL` in
   the data directory blocks real calls at any time.
2. **API key**: create one in the Anthropic Console. In a cloud session, add it as an
   environment secret for host `api.anthropic.com` (never paste it into chat or a file in
   the repository); on your computer, export `ANTHROPIC_API_KEY`.
3. **Network**: allow `api.anthropic.com` in the environment's network policy.
4. **SDK**: `pip install -e ".[anthropic]"`.
5. **Model profiles**: copy the entries from `config/models.real.example.yaml` into
   `config/models.yaml`, re-check prices on the provider's pricing page and set
   `verified_at`; set `enabled: true` only for approved models. In
   `config/careeros.yaml` set `budgets.real_monthly_usd` ≤ your cap.
6. **Open the code locks (the M10 change).** This is a reviewed code change, deliberately
   not done yet. It touches exactly:
   * `core/config.py` — `ExecutionConfig._no_real_execution`, `BudgetConfig._real_budget_zero`,
     `ModelProfile._offline_only`: accept `mode: real` / a real budget / enabled real
     profiles only when a valid, unexpired approval record covers them;
   * `llm/registry.py` — `AdapterRegistry.register`: accept `AnthropicAdapter` under the same
     condition, and hold one adapter per provider alongside the mock;
   * `llm/safety.py` — `check_call_allowed`: per call, re-check the approval (provider,
     model listed, not expired), the kill switch and the monthly cap against recorded spend;
   * `manager/manager.py` — construct the registry with the real adapter when approved;
   * tests in `tests/test_no_real_execution.py` updated to assert the new, approval-bound
     behaviour (still blocked without a record, with an expired one, with `KILL`, above cap).
   Ask for it with the provider, models, cap and expiry you approved, and it can be made
   and tested in one session.
7. Verify: `careeros real check` shows every box ticked; start with
   `careeros apply prepare <job>` on one job and `careeros report <objective>`.

## Not built (optional, by design)

* **Manual AI bridge** (amendment A5: optional future capability) — copying prompts into a
  chat by hand. Not needed for normal operation; ask if you want it.
* **PDF rendering** — documents are Markdown today; convert with any tool you like.
