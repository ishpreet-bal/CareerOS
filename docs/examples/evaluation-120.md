# CareerOS evaluation: 120 simulated objectives (seed 0)

All model calls simulated (mock adapter); costs are simulated.

| Playbook | Runs | Done | Success | Mean $ | p95 $ | $/success | Calls | Retries | Escalations | Approvals | Quality |
|---|---|---|---|---|---|---|---|---|---|---|---|
| company_research | 40 | 40 | 100% | 0.0443 | 0.0506 | 0.0443 | 2.1 | 3 | 0 | 0 | 0.90 |
| demo_application_package | 40 | 40 | 100% | 0.2180 | 0.2774 | 0.2180 | 8.5 | 15 | 4 | 0 | 0.89 |
| job_triage | 40 | 40 | 100% | 0.0003 | 0.0002 | 0.0003 | 1.1 | 1 | 1 | 0 | n/a |

## Routing-prior calibration

Brier score 0.0723; weighted calibration error 0.0557 over 10 cells.

| Task type | Bucket | Model | Effort | Attempts | Observed | Prior |
|---|---|---|---|---|---|---|
| job.classify_role | low | mock-small | none | 86 | 0.87 | 0.97 |
| research.company | mid | mock-medium | low | 83 | 0.93 | 0.97 |
| resume.tailor | mid | mock-medium | low | 42 | 0.95 | 0.97 |
| cover_letter.draft | mid | mock-medium | medium | 40 | 0.97 | 0.97 |
| manager.strategic_review | high | mock-large | high | 40 | 1.00 | 0.97 |
| job.classify_role | low | mock-medium | none | 7 | 0.71 | 0.97 |
| research.company | mid | mock-medium | medium | 2 | 0.50 | 0.97 |
| research.company | mid | mock-medium | high | 1 | 1.00 | 0.97 |
| cover_letter.draft | mid | mock-large | medium | 1 | 1.00 | 0.97 |
| research.company | mid | mock-large | low | 1 | 1.00 | 0.97 |

Suggested `tier_skill` (best fit; current in brackets):

- tier 1: 0.74 [0.9]
- tier 2: 0.45 [0.7]
- tier 3: 0.30 [0.45]

Edit `config/routing.yaml` to adopt them; nothing is changed automatically.
