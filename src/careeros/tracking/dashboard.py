"""Static HTML dashboard (M9): one self-contained file, no external assets.

Written to ``<data dir>/dashboard.html`` next to ``exports/`` (it contains personal data,
so it lives with the database, never in the repository). Open it in any browser. Links to
resumes, letters and reports are relative, so the folder can be copied as a whole.
"""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

from careeros.context import AppContext
from careeros.core.clock import utc_now
from careeros.matching.shortlist import shortlist
from careeros.tracking.lifecycle import analytics, deadlines

_CSS = """
:root{--fg:#1c1d21;--muted:#6b6d76;--line:#e6e6ea;--bg:#fbfbfc;--card:#fff;--accent:#2f5fd0;
--ok:#1f7a4d;--warn:#a15c00;--bad:#b42318;--chip:#eef1f7}
@media (prefers-color-scheme:dark){:root{--fg:#ececf1;--muted:#9fa1ab;--line:#2e3038;
--bg:#14151a;--card:#1b1c22;--accent:#86a8ff;--ok:#5fd39a;--warn:#f0b35a;--bad:#ff8a80;
--chip:#262833}}
*{box-sizing:border-box}
body{font:14px/1.5 system-ui,-apple-system,Segoe UI,sans-serif;color:var(--fg);
background:var(--bg);margin:0}
main{max-width:1200px;margin:auto;padding:28px 24px 60px}
h1{font-size:24px;margin:0}h2{font-size:16px;margin:34px 0 10px}
.muted{color:var(--muted)}.tiles{display:grid;grid-template-columns:repeat(auto-fit,
minmax(130px,1fr));gap:10px;margin-top:18px}
.tile{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.tile b{display:block;font-size:22px;font-variant-numeric:tabular-nums}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:auto}
table{border-collapse:collapse;width:100%}
th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top;
white-space:nowrap}td.wrap{white-space:normal;min-width:220px}
th{color:var(--muted);font-weight:600;font-size:12px;cursor:pointer;user-select:none;
position:sticky;top:0;background:var(--card)}
th:after{content:" \\2195";opacity:.35}tr:last-child td{border-bottom:0}
td.docs{white-space:normal;min-width:170px;max-width:220px;line-height:1.7}
td.num{text-align:right;font-variant-numeric:tabular-nums}a{color:var(--accent)}
.pill{display:inline-block;padding:1px 8px;border-radius:99px;font-size:12px;background:var(--chip)}
.s-submitted,.s-assessment,.s-interview{color:var(--accent)}.s-offer,.s-accepted{color:var(--ok)}
.s-rejected,.s-withdrawn,.s-no_response{color:var(--muted)}.s-ready_for_review{color:var(--warn)}
.good{color:var(--ok)}.meh{color:var(--warn)}.bad{color:var(--bad)}
.filters{display:flex;gap:6px;flex-wrap:wrap;margin:0 0 10px}
.filters button{border:1px solid var(--line);background:var(--card);color:var(--fg);
border-radius:99px;padding:3px 11px;font:inherit;font-size:12px;cursor:pointer}
.filters button.on{background:var(--accent);color:#fff;border-color:var(--accent)}
.bar{display:inline-block;background:var(--accent);height:6px;border-radius:3px;vertical-align:middle}
"""

_JS = """
document.querySelectorAll('table.sortable').forEach(t=>{
 t.querySelectorAll('th').forEach((th,i)=>th.onclick=()=>{
  const rows=[...t.tBodies[0].rows],asc=th.dataset.asc!=='1';th.dataset.asc=asc?'1':'0';
  rows.sort((a,b)=>{const x=a.cells[i].dataset.v??a.cells[i].innerText,
   y=b.cells[i].dataset.v??b.cells[i].innerText,n=parseFloat(x)-parseFloat(y);
   return (isNaN(n)?x.localeCompare(y):n)*(asc?1:-1)});rows.forEach(r=>t.tBodies[0].append(r))})});
document.querySelectorAll('.filters').forEach(f=>{const t=document.getElementById(f.dataset.for);
 f.querySelectorAll('button').forEach(b=>b.onclick=()=>{f.querySelectorAll('button')
  .forEach(x=>x.classList.toggle('on',x===b));[...t.tBodies[0].rows].forEach(r=>
  r.style.display=(b.dataset.s==='all'||r.dataset.s===b.dataset.s)?'':'none')})});
"""


def _e(x: Any) -> str:
    return html.escape("" if x is None else str(x))


def _link(text: Any, url: str | None) -> str:
    if url and url.startswith(("https://", "http://")):
        return f'<a href="{_e(url)}" target="_blank" rel="noopener">{_e(text)}</a>'
    return _e(text)


def _file(label: str, data_dir: Path, path: Path) -> str:
    if not path.exists():
        return ""
    return f'<a href="{_e(path.relative_to(data_dir).as_posix())}">{_e(label)}</a>'


def _day(ts: str | None) -> str:
    return (ts or "")[:10]


def application_records(ctx: AppContext) -> list[dict[str, Any]]:
    """One record per application, with the exact document versions it uses."""
    out = []
    for app in ctx.personal.list_applications():
        job = ctx.jobs.get(app.job_id)
        assert app.id is not None and job.id is not None
        version, folder, meta = None, None, {}
        if app.resume_document_id is not None:
            doc = ctx.personal.get_document(app.resume_document_id)
            version = doc.version
            folder = ctx.data_dir / "exports" / f"job-{job.id}" / f"v{version}"
            mf = folder / "meta.json"
            if mf.exists():
                meta = json.loads(mf.read_text())
        events = ctx.personal.list_application_events(app.id)
        prepared = next(
            (e.occurred_at for e in reversed(events) if e.event_type.startswith("documents")),
            None,
        )
        out.append(
            {
                "id": app.id,
                "job_id": job.id,
                "title": job.title,
                "company": ctx.companies.get(job.company_id).name,
                "url": job.url,
                "status": app.status.value,
                "prepared": _day(meta.get("prepared_at") or prepared),
                "applied": _day(app.submitted_at),
                "deadline": _day(app.deadline or job.closes_at),
                "version": version,
                "folder": folder,
                "letter_score": meta.get("letter_score"),
                "coverage": meta.get("keyword_coverage"),
                "method": meta.get("method"),
                "updated": _day(events[-1].occurred_at if events else None),
            }
        )
    out.sort(key=lambda r: (r["applied"] or "", r["prepared"] or ""), reverse=True)
    return out


def _applications(ctx: AppContext, rows: list[dict[str, Any]]) -> str:
    if not rows:
        return '<p class="muted">No applications yet. Run <code>careeros run</code>.</p>'
    statuses = sorted({r["status"] for r in rows})
    chips = '<button class="on" data-s="all">all</button>' + "".join(
        f'<button data-s="{_e(s)}">{_e(s.replace("_", " "))}</button>' for s in statuses
    )
    body = []
    for r in rows:
        f: Path | None = r["folder"]
        docs = ""
        if f is not None:
            docs = " · ".join(
                x
                for x in (
                    _file(f"resume v{r['version']}", ctx.data_dir, f / "resume.pdf")
                    or _file(f"resume v{r['version']} (.tex)", ctx.data_dir, f / "resume.tex"),
                    _file("letter", ctx.data_dir, f / "cover_letter.md"),
                    _file("answers", ctx.data_dir, f / "answers.md"),
                    _file("apply kit", ctx.data_dir, f / "apply.md"),
                    _file("report", ctx.data_dir, f / "report.md"),
                )
                if x
            )
        score = r["letter_score"]
        cls = "" if score is None else "good" if score >= 90 else "meh" if score >= 80 else "bad"
        cov = r["coverage"]
        body.append(
            f'<tr data-s="{_e(r["status"])}">'
            f'<td class="num" data-v="{r["id"]}">{r["id"]}</td>'
            f'<td class="wrap">{_link(r["title"], r["url"])}</td>'
            f"<td>{_e(r['company'])}</td>"
            f'<td><span class="pill s-{_e(r["status"])}">'
            f"{_e(r['status'].replace('_', ' '))}</span></td>"
            f"<td>{_e(r['prepared'])}</td><td>{_e(r['applied'])}</td>"
            f"<td>{_e(r['deadline'])}</td>"
            f'<td class="docs">{docs}</td>'
            f'<td class="num {cls}" data-v="{score if score is not None else -1}">'
            f"{'' if score is None else score}</td>"
            f'<td class="num" data-v="{cov if cov is not None else -1}">'
            f"{'' if cov is None else f'{cov:.0%}'}</td></tr>"
        )
    return (
        f'<div class="filters" data-for="apps">{chips}</div><div class="card">'
        '<table id="apps" class="sortable"><thead><tr><th>#</th><th>Position</th>'
        "<th>Company</th><th>Status</th><th>Prepared</th><th>Applied</th><th>Deadline</th>"
        "<th>Resume &amp; letter used</th><th>Letter</th><th>Keywords</th></tr></thead>"
        f"<tbody>{''.join(body)}</tbody></table></div>"
    )


def _table(headers: list[str], rows: list[list[str]], numeric: set[int] | None = None) -> str:
    if not rows:
        return '<p class="muted">Nothing here yet.</p>'
    numeric = numeric or set()
    head = "".join(f"<th>{_e(h)}</th>" for h in headers)
    body = "".join(
        "<tr>"
        + "".join(
            f'<td class="num">{c}</td>' if i in numeric else f'<td class="wrap">{c}</td>'
            for i, c in enumerate(r)
        )
        + "</tr>"
        for r in rows
    )
    return (
        f'<div class="card"><table class="sortable"><thead><tr>{head}</tr></thead>'
        f"<tbody>{body}</tbody></table></div>"
    )


def build_dashboard(ctx: AppContext) -> str:
    a = analytics(ctx)
    rows = application_records(ctx)
    spend = ctx.db.query_one(
        "SELECT COALESCE(SUM(CASE WHEN cost_is_simulated=0 THEN cost_usd END),0) AS real_usd,"
        " COUNT(CASE WHEN cost_is_simulated=0 THEN 1 END) AS real_calls FROM model_calls"
    )
    real = float(spend["real_usd"] if spend else 0.0)
    ready = sum(r["status"] == "ready_for_review" for r in rows)
    tiles = [
        ("Open jobs", ctx.jobs.count()),
        ("Ready to submit", ready),
        ("Submitted", a.submitted),
        ("Interviews", a.interviews),
        ("Offers", a.offers),
        ("Response rate", "-" if a.response_rate is None else f"{a.response_rate:.0%}"),
        ("Claude spend", f"${real:.2f}"),
    ]
    sl = shortlist(ctx, top=25)
    targets = [str(t).lower() for t in (ctx.personal.get_profile() or _Empty()).preferences.get(
        "target_roles", []) or []]  # fmt: skip
    dl = deadlines(ctx, within_days=21)
    parts = [
        "<!DOCTYPE html><html lang=en><head><meta charset=utf-8>",
        '<meta name=viewport content="width=device-width,initial-scale=1">',
        f"<title>CareerOS - applications</title><style>{_CSS}</style></head><body><main>",
        "<h1>CareerOS</h1>",
        f'<p class="muted">Updated {_e(utc_now().strftime("%Y-%m-%d %H:%M UTC"))} · '
        "personal data: keep this file private · CareerOS prepares, you submit</p>",
        '<div class="tiles">'
        + "".join(
            f'<div class="tile"><span class="muted">{_e(k)}</span><b>{_e(v)}</b></div>'
            for k, v in tiles
        )
        + "</div>",
        "<h2>Applications</h2>",
        _applications(ctx, rows),
        "<h2>Deadlines (next 3 weeks)</h2>",
        _table(
            ["Due", "Days", "Position", "Company", "Status"],
            [
                [
                    _e(r.deadline),
                    _e(r.days_left),
                    _link(r.job.title, r.job.url),
                    _e(r.company),
                    _e(r.status.value.replace("_", " ")),
                ]
                for r in dl
            ],
            {1},
        ),
        "<h2>Top matches not yet prepared</h2>",
        _table(
            ["Score", "Position", "Company", "Eligibility", "Why"],
            [
                [
                    f'<span class="bar" style="width:{int(50 * r.score)}px"></span> {r.score:.2f}',
                    _link(r.title, r.url)
                    + (
                        ' <span class="pill">target role</span>'
                        if any(t in r.title.lower() for t in targets)
                        else ""
                    ),
                    _e(r.company),
                    _e(r.verdict.replace("_", " ")),
                    _e(r.rationale),
                ]
                for r in sl
                if r.application_status is None
            ][:15],
            {0},
        ),
        "<h2>Outcomes</h2>",
        '<div class="card" style="padding:12px 14px">'
        + "<br>".join(_e(line) for line in a.lines())
        + "</div>",
        f"</main><script>{_JS}</script></body></html>",
    ]
    return "\n".join(parts)


class _Empty:
    preferences: dict[str, Any] = {}  # noqa: RUF012


def write_dashboard(ctx: AppContext, path: Path | None = None) -> Path:
    out = path or ctx.data_dir / "dashboard.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(build_dashboard(ctx), encoding="utf-8")
    return out
