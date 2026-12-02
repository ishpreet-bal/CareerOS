"""Static HTML dashboard (M9): one self-contained file, no scripts, no external assets.

Written to ``<data dir>/dashboard.html`` (it contains personal data, so it lives with the
database, never in the repository). Open it in any browser.
"""

from __future__ import annotations

import html
from pathlib import Path
from typing import Any

from careeros.context import AppContext
from careeros.core.clock import utc_now
from careeros.matching.shortlist import shortlist
from careeros.tracking.lifecycle import analytics, application_rows, deadlines

_CSS = """
:root{--fg:#1d1d1f;--muted:#6b6b70;--line:#e3e3e8;--bg:#fff;--card:#f7f7f9;--accent:#2f5fd0}
@media (prefers-color-scheme:dark){:root{--fg:#ececf1;--muted:#a0a0aa;--line:#33343b;
--bg:#16171b;--card:#1f2026;--accent:#7aa2ff}}
body{font:14px/1.45 system-ui,-apple-system,Segoe UI,sans-serif;color:var(--fg);
background:var(--bg);margin:0;padding:24px;max-width:1100px;margin:auto}
h1{font-size:22px;margin:0 0 4px}h2{font-size:16px;margin:28px 0 8px}
.muted{color:var(--muted)}.tiles{display:flex;gap:12px;flex-wrap:wrap}
.tile{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px 14px;
min-width:120px}.tile b{display:block;font-size:20px}
table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:6px 8px;
border-bottom:1px solid var(--line);vertical-align:top}th{color:var(--muted);font-weight:600}
td.num{text-align:right;font-variant-numeric:tabular-nums}a{color:var(--accent)}
.bar{background:var(--accent);height:8px;border-radius:4px}
"""


def _e(x: Any) -> str:
    return html.escape("" if x is None else str(x))


def _link(text: Any, url: str | None) -> str:
    if url and url.startswith(("https://", "http://")):
        return f'<a href="{_e(url)}">{_e(text)}</a>'
    return _e(text)


def _table(headers: list[str], rows: list[list[str]], numeric: set[int] | None = None) -> str:
    if not rows:
        return '<p class="muted">Nothing here yet.</p>'
    numeric = numeric or set()
    head = "".join(f"<th>{_e(h)}</th>" for h in headers)
    body = "".join(
        "<tr>"
        + "".join(
            f'<td class="num">{c}</td>' if i in numeric else f"<td>{c}</td>"
            for i, c in enumerate(r)
        )
        + "</tr>"
        for r in rows
    )
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def build_dashboard(ctx: AppContext) -> str:
    a = analytics(ctx)
    spend = ctx.db.query_one(
        "SELECT COUNT(*) AS n, COALESCE(SUM(cost_usd),0) AS usd FROM model_calls"
    )
    tiles = [
        ("Open jobs", ctx.jobs.count()),
        ("Applications", a.total),
        ("Submitted", a.submitted),
        ("Interviews", a.interviews),
        ("Offers", a.offers),
        ("Model calls", spend["n"] if spend else 0),
        ("Simulated cost", f"${(spend['usd'] if spend else 0):.4f}"),
    ]
    parts = [
        "<!DOCTYPE html><html lang=en><head><meta charset=utf-8>",
        '<meta name=viewport content="width=device-width,initial-scale=1">',
        f"<title>CareerOS dashboard</title><style>{_CSS}</style></head><body>",
        "<h1>CareerOS</h1>",
        f'<p class="muted">Generated {_e(utc_now().isoformat(timespec="minutes"))} '
        f"· dataset {_e(ctx.db.dataset_kind)} · personal data: keep this file private</p>",
        '<div class="tiles">'
        + "".join(
            f'<div class="tile"><span class="muted">{_e(k)}</span><b>{_e(v)}</b></div>'
            for k, v in tiles
        )
        + "</div>",
    ]
    dl = deadlines(ctx, within_days=21)
    parts += [
        "<h2>Deadlines (next 3 weeks)</h2>",
        _table(
            ["Due", "Days", "Job", "Company", "Status"],
            [
                [
                    _e(r.deadline),
                    _e(r.days_left),
                    _link(r.job.title, r.job.url),
                    _e(r.company),
                    _e(r.status.value),
                ]
                for r in dl
            ],
            {1},
        ),
    ]
    sl = shortlist(ctx, top=15)
    parts += [
        "<h2>Shortlist</h2>",
        _table(
            ["Score", "", "Job", "Company", "Eligibility", "Why"],
            [
                [
                    f"{r.score:.2f}",
                    f'<div class="bar" style="width:{int(60 * r.score)}px"></div>',
                    _link(r.title, r.url),
                    _e(r.company),
                    _e(r.verdict),
                    _e(r.rationale),
                ]
                for r in sl
            ],
            {0},
        ),
    ]
    parts += [
        "<h2>Applications</h2>",
        _table(
            ["#", "Job", "Company", "Status", "Priority", "Deadline", "Documents"],
            [
                [
                    _e(r["id"]),
                    _link(r["title"], r["url"]),
                    _e(r["company"]),
                    _e(r["status"]),
                    _e(r["priority"]),
                    _e(r["deadline"] or ""),
                    "ready" if r["has_documents"] else "",
                ]
                for r in application_rows(ctx)
            ],
            {0},
        ),
        "<h2>Outcomes</h2>",
        "<p>" + "<br>".join(_e(line) for line in a.lines()) + "</p>",
        '<p class="muted">CareerOS prepares packages; you review and submit them.</p>',
        "</body></html>",
    ]
    return "\n".join(parts)


def write_dashboard(ctx: AppContext, path: Path | None = None) -> Path:
    out = path or ctx.data_dir / "dashboard.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(build_dashboard(ctx), encoding="utf-8")
    return out
