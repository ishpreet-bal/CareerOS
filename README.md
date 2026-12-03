# CareerOS

Local-first AI career intelligence and internship application agent.
Design: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).
**What is left for you to connect: [`docs/CONNECTING.md`](docs/CONNECTING.md).**

**Current status: M0–M10 built.** Real Claude calls are available only in real mode within a written approval (provider, models, monthly cap, expiry); the committed config is mock.

| Milestone | What you get |
|---|---|
| M0–M3 + hardening C1–C8 | Config, storage, schema; provider-neutral model layer with mock adapters; adaptive routing and budgets; the Career Manager (playbooks, planning, review, retries, escalation, approvals); bounded concurrent execution with crash recovery, fencing, graceful shutdown, durable backups |
| M4 | Seeded simulation harness over 100+ objectives, cost/quality report, routing-prior calibration, opt-in exploration (`careeros eval`) |
| M5 | Profile import from YAML/Markdown into citable facts, writing samples, stylometric style profile (`careeros profile …`) |
| M6 | SimplifyJobs internship lists, Hacker News "Who is hiring", Greenhouse / Lever / Ashby boards (network **off** by default, ADR 0009), manual import, normalization, deterministic job analysis, eligibility rules that never guess (`careeros jobs …`) |
| M7 | Explainable TF-IDF/rule matching, ranked shortlist, cached employer research (`careeros jobs match`, `careeros shortlist`, `careeros jobs research`) |
| M8 | Tailored resume, cover letter and answers; every statement must cite your facts (truthfulness rules T1–T5); style distance; Markdown exports (`careeros apply prepare`) |
| M9 | Application lifecycle and events, deadlines, outcome analytics, static HTML dashboard, encrypted snapshots (`careeros app …`, `careeros dashboard`, `careeros snapshot …`) |
| M10 | Claude (Haiku/Sonnet) via the official SDK, approval record, kill switch, real-money ledger, per-call checks (`careeros real check`) |

## Safety defaults

- **Simulated by default.** Real model calls need real mode in your local config plus a
  written approval (provider, models, cap, expiry), re-checked on every call with a kill
  switch and a hard monthly cap — see `docs/CONNECTING.md`.
- **No network by default.** The only network client (public job boards) is off until you
  enable it and allow its hosts.
- **No personal data in git.** Data lives outside the repository
  (`~/.local/share/careeros/<dataset_kind>` or `$CAREEROS_DATA_DIR`); CareerOS refuses to
  put its database, backups, snapshots or a personal profile inside a git working tree.
  All committed fixtures are synthetic.
- **No eligibility assumptions.** Work authorization defaults to `unknown`; only you set it.
- **Submits only what you approved.** CareerOS fills Greenhouse, Ashby and Lever forms,
  shows every answer on one review page per batch, and sends only the batch you approve,
  exactly as approved (ADR 0012). Everything else gets an apply kit for you.
- **No invented claims.** Documents may only state what your profile facts say.

## Quick start (Python 3.12+)

```bash
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -e ".[dev]"
export CAREEROS_DATA_DIR=/tmp/careeros-demo      # throwaway, synthetic
.venv/bin/careeros init
```

Everyday use (your own profile and config): **`careeros run`** - discover jobs, check
eligibility, rank (target roles first), tailor packages for the top matches (one-page
Jake's resume PDF, cover letter, answers, apply kit, report), and refresh the dashboard at
`<data dir>/dashboard.html`. You submit; then `careeros app update <id> submitted`.

End-to-end with the synthetic example profile and saved job-board responses:

```bash
C=.venv/bin/careeros
$C profile import examples/profile/profile.example.yaml
$C jobs discover --from-dir examples/boards \
   --board "greenhouse:examplarai:Examplar AI" --board "lever:widgetdevices:Widget Devices" \
   --board "ashby:quantumleaf:QuantumLeaf"
$C jobs assess          # eligibility (unknown work authorization -> needs_user_confirmation)
$C jobs match           # deterministic scores
$C shortlist
$C jobs research 1      # employer research from the posting (mock model; cached afterwards)
$C apply prepare 1      # fact-checked resume, letter, answers (mock models)
$C apply prepare 1 --deterministic   # same, with no model at all
$C apply audit          # grade every package against the resume/letter playbook
$C apply fill           # read the next batch of forms and answer them; writes a review page
$C apply answer "SAT" "Not applicable"   # answer a question once; remembered
$C apply approve        # approve the batch exactly as shown
$C apply submit         # send it (or --dry-run: fill and screenshot only)
$C app update 1 submitted            # after YOU submitted it
$C app stats && $C dashboard
```

Manager demos and tools: `careeros demo --scenario standard|escalation|budget|interrupt|novel`,
`careeros approvals`, `careeros approve <id> --usd <simulated>`, `careeros resume <objective>`,
`careeros report <objective>`, `careeros eval --objectives 100`, `careeros backup`,
`careeros snapshot create --to <file>`.

## Checks

```bash
make check
```

Runs `ruff check`, `ruff format --check`, `mypy --strict` and `pytest`. GitHub Actions
(`.github/workflows/ci.yml`) runs the same steps on pushes and pull requests.

## Layout

```
config/            YAML: execution, storage, budgets, limits, discovery, eligibility, models,
                   routing; playbooks/; models.real.example.yaml (template)
examples/          synthetic profile + saved job-board responses (for demos and tests)
src/careeros/
  core/            config loader, SQLite wrapper, migrations/, backup
  storage/         data-dir guard, PersonalDataStore / BlobStore + local backends
  domain/          pydantic models and repositories
  llm/             provider-neutral interface, offline adapters, safety gate, gateway;
                   real/ = Claude adapter + approval (M10)
  routing/ cost/ cache/ orchestration/ manager/ quality/   the Career Manager stack
  workers/         worker contracts and generic workers
  profile/         profile import, validation, stylometrics            (M5)
  discovery/       job-board clients, normalization, analysis, eligibility (M6)
  matching/ research/                                                  (M7)
  documents/       builders, truthfulness checker, document workers     (M8)
  tracking/        lifecycle, analytics, dashboard, encrypted snapshots (M9)
  evaluation/      simulation harness and calibration                   (M4)
  cli/             `careeros` command
tests/             unit and integration tests (synthetic data only)
docs/              architecture, decisions (ADRs), audits, CONNECTING.md, examples
```
