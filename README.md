# CareerOS

Local-first AI career intelligence and internship application agent.
Design: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

**Current status: M0–M9.** The workflow from your profile to review-ready applications
and outreach drafts runs offline at $0. You import a profile; add postings; get a ranked
shortlist with eligibility (never assumed); and get packages with a resume, cover letter,
answers and outreach emails. Each package is checked so every statement traces back to
your own facts. You then submit, send and track progress. CareerOS never submits or sends
anything. **Start with [`docs/OUTREACH_RUNBOOK.md`](docs/OUTREACH_RUNBOOK.md).**

Underneath: the provider-neutral model layer with mock adapters, adaptive routing, the
Career Manager, and bounded concurrent execution with crash recovery (M2–M3, hardened in
C1–C8). All model calls are simulated; real providers (M10) need your written approval.

## Safety defaults

- **Mock execution only.** The config loader rejects `mode: real`, any enabled non-mock
  model provider, and any non-zero real-money budget. Only offline adapters exist, and a
  safety gate re-checks every call.
- **No personal data in git.** Data lives outside the repository
  (`~/.local/share/careeros/<dataset_kind>` or `$CAREEROS_DATA_DIR`). CareerOS refuses to
  create a data directory inside any git working tree. All committed fixtures are synthetic.
- **No eligibility assumptions.** Work authorization defaults to `unknown` and only you can
  set it.

## Quick start (cloud session or any machine with Python 3.12+)

```bash
uv venv .venv --python 3.12
```

```bash
uv pip install --python .venv/bin/python -e ".[dev]"
```

```bash
.venv/bin/careeros config validate
```

```bash
.venv/bin/careeros init --synthetic
```

```bash
.venv/bin/careeros status
```

Run an offline demonstration (synthetic data, mock models, simulated costs):

```bash
.venv/bin/careeros demo --scenario escalation
```

Scenarios: `standard`, `escalation`, `budget`, `interrupt`, `novel`. Related commands:
`careeros approvals`, `careeros approve <id> --usd <simulated amount>` (or
`--accept-downgrade`), `careeros resume <objective>` (add `--force-recover` only when no other
CareerOS process is running), `careeros report <objective>`.

Use a throwaway location for experiments:

```bash
CAREEROS_DATA_DIR=/tmp/careeros-demo .venv/bin/careeros init --synthetic
```

Try the full workflow on synthetic data:

```bash
CAREEROS_DATA_DIR=/tmp/careeros-try .venv/bin/careeros profile import tests/fixtures/synthetic_profile.yaml
```

```bash
CAREEROS_DATA_DIR=/tmp/careeros-try .venv/bin/careeros pipeline --postings tests/fixtures/synthetic_postings.yaml
```

Other commands: `careeros shortlist`, `prepare <job>`, `jobs add/import/show`,
`research <company>`, `bridge export/import`, `apps list/status/report`,
`outreach list/show/sent/due`, `eval --runs 100`.

## Checks

```bash
make check
```

That runs `ruff check`, `ruff format --check`, `mypy --strict` and `pytest`. GitHub Actions
(`.github/workflows/ci.yml`) runs the same steps on pushes and pull requests.

## Layout

```
config/            YAML templates (execution, storage, budgets, limits, eligibility, models,
                   routing) and demonstration playbooks
src/careeros/
  core/            config loader, SQLite wrapper, migration runner, migrations/
  storage/         data-dir guard, PersonalDataStore / BlobStore interfaces + local backends
  domain/          pydantic models and operational repositories
  llm/             provider-neutral model interface, offline adapters, safety gate, gateway
  routing/         complexity estimation, model + effort router, outcome history
  cost/            pricing, budgets, cost/quality report
  cache/           cache of accepted results
  workers/         worker contracts and generic workers
  manager/         Career Manager, plans/playbooks, decision table
  simulation.py    offline demo scenarios
  cli/             `careeros` command
  synthetic.py     fictional development dataset
tests/             unit and integration tests (synthetic data only)
docs/              architecture and decision records
```
