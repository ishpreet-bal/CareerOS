"""M5 profile, M6 sources/normalization/analysis/eligibility, M7 research and matching."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from careeros.context import AppContext
from careeros.core.config import BoardConfig, SourcesConfig
from careeros.domain.models import Company, EligibilityVerdict, Job, RemoteType, RoleFamily
from careeros.jobs import analysis
from careeros.jobs.eligibility import assess
from careeros.jobs.normalize import ingest, normalize
from careeros.jobs.sources import (
    Fetcher,
    LiveFetchDisabledError,
    RawPosting,
    SourceError,
    board_url,
    parse_ashby,
    parse_greenhouse,
    parse_lever,
    parse_manual,
)
from careeros.matching import shortlist
from careeros.pipeline import score_all
from careeros.profile import importer
from careeros.profile.style import distance
from careeros.research import add_note, research
from tests.product_helpers import (
    PROFILE,
    base_profile,
    load_profile,
    model_calls,
    postings_data,
    write_profile,
)


# ====================================================================== M5 profile
def test_profile_import_makes_one_citable_fact_per_bullet(ctx: AppContext) -> None:
    s = load_profile(ctx)
    facts = ctx.personal.list_facts()
    assert s.facts == len(facts) == 7
    bullets = {f.description for f in facts}
    assert "Built a Python service that logged sensor data from 12 test robots" in bullets
    assert all(f.id is not None and f.verified for f in facts)
    assert s.samples == 1 and importer.latest_style(ctx) is not None


def test_work_authorization_is_only_what_the_file_states(ctx: AppContext, tmp_path: Path) -> None:
    load_profile(ctx)
    p = ctx.personal.get_profile()
    assert p is not None and p.id is not None
    assert ctx.personal.get_work_authorization(p.id, "CA").status.value == "citizen"
    assert ctx.personal.get_work_authorization(p.id, "US").needs_user_confirmation
    data = base_profile()
    data["work_authorization"] = []  # re-import without CA: it goes back to unknown
    importer.import_profile(ctx, write_profile(tmp_path, data))
    assert ctx.personal.get_work_authorization(p.id, "CA").needs_user_confirmation


def test_reimport_deactivates_old_facts_but_keeps_them(ctx: AppContext, tmp_path: Path) -> None:
    load_profile(ctx)
    old = {f.id for f in ctx.personal.list_facts()}
    data = base_profile()
    data["projects"] = data["projects"][:1]
    s = importer.import_profile(ctx, write_profile(tmp_path, data))
    assert s.profile_version == 2
    active = {f.id for f in ctx.personal.list_facts()}
    assert not active & old  # new ids
    for fid in old:  # old facts still resolve for documents that cite them
        assert ctx.personal.get_fact(fid) is not None  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda d: d["profile"].pop("full_name"), "full_name is required"),
        (
            lambda d: d.update(work_authorization=[{"country": "US", "status": "probably"}]),
            "status must be one of",
        ),
        (lambda d: d["experience"][0].update(start="May 2025"), "must be YYYY"),
        (lambda d: d.update(experience=[], projects=[], education=[]), "no facts"),
        (lambda d: d["projects"][0].update(bullets=[]), "needs bullets"),
    ],
)
def test_validation_reports_errors(tmp_path: Path, change: Any, message: str) -> None:
    data = base_profile()
    change(data)
    v = importer.validate(importer.parse_file(write_profile(tmp_path, data)))
    assert not v.ok and any(message in e for e in v.errors), v.errors


def test_invalid_profile_is_not_imported(ctx: AppContext, tmp_path: Path) -> None:
    data = base_profile()
    data["profile"]["graduation_date"] = "soon"
    with pytest.raises(importer.ProfileImportError):
        importer.import_profile(ctx, write_profile(tmp_path, data))
    assert ctx.personal.get_profile() is None


def test_personal_profile_inside_a_git_tree_is_refused(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(type(ctx.db), "dataset_kind", property(lambda self: "personal"))
    with pytest.raises(importer.ProfileImportError, match="git working tree"):
        importer.import_profile(ctx, PROFILE)


def test_markdown_profile_with_writing_sample(ctx: AppContext, tmp_path: Path) -> None:
    import yaml

    data = base_profile()
    md = tmp_path / "me.md"
    md.write_text(
        "---\n" + yaml.safe_dump(data) + "---\n\n## Writing sample: blog\n"
        "I write short sentences. I like tests. They keep me honest.\n",
        encoding="utf-8",
    )
    s = importer.import_profile(ctx, md)
    assert s.samples == 1
    style = importer.latest_style(ctx)
    assert style is not None and style["sentence_len_mean"] < 6


def test_style_distance_separates_styles() -> None:
    from careeros.profile.style import build_profile

    prof = build_profile(["I like tests. I write short notes. It works. I ship it."] * 5)
    close = distance(prof, "I like small tools. I test them. It helps.")
    far = distance(
        prof,
        "Notwithstanding the aforementioned considerations, it was determined by the "
        "committee, after extensive deliberation, that the proposal would be adopted; "
        "furthermore, implementation was scheduled for the subsequent fiscal period.",
    )
    assert close["distance"] < far["distance"]


# ====================================================================== M6 sources
GREENHOUSE = {
    "jobs": [
        {
            "id": 11,
            "title": "ML Intern",
            "absolute_url": "https://example.com/gh/11",
            "location": {"name": "Toronto, ON"},
            "updated_at": "2026-11-01T00:00:00Z",
            "content": "&lt;p&gt;We build &lt;b&gt;robots&lt;/b&gt;.&lt;/p&gt;"
            "&lt;ul&gt;&lt;li&gt;Python&lt;/li&gt;&lt;/ul&gt;",
            "departments": [{"name": "Research"}],
        }
    ]
}
LEVER = [
    {
        "id": "abc",
        "text": "Firmware Intern",
        "hostedUrl": "https://example.com/lever/abc",
        "categories": {"location": "Austin, TX", "commitment": "Intern", "team": "HW"},
        "country": "US",
        "workplaceType": "on-site",
        "descriptionPlain": "Write C firmware.",
        "lists": [{"text": "Requirements", "content": "<li>C</li><li>RTOS</li>"}],
    }
]
ASHBY = {
    "jobs": [
        {
            "id": "j1",
            "title": "Data Intern",
            "location": "Remote",
            "isRemote": True,
            "descriptionPlain": "SQL and pandas.",
            "jobUrl": "https://example.com/ashby/j1",
            "employmentType": "Intern",
            "isListed": True,
        },
        {"id": "j2", "title": "Hidden", "isListed": False, "descriptionPlain": "x"},
    ]
}


def test_board_parsers_on_synthetic_fixtures() -> None:
    [g] = parse_greenhouse(GREENHOUSE, "Example Co")
    assert g.title == "ML Intern" and g.external_id == "11" and "robots" in g.description
    assert "- Python" in g.description and "<" not in g.description
    [lv] = parse_lever(LEVER, "Example Co")
    assert lv.workplace == "onsite" and lv.country_hint == "US" and "RTOS" in lv.description
    [a] = parse_ashby(ASHBY, "Example Co")
    assert a.workplace == "remote" and a.title == "Data Intern"
    with pytest.raises(SourceError):
        parse_greenhouse({"nope": 1}, "x")


def test_manual_postings_need_company_title_and_text() -> None:
    with pytest.raises(SourceError, match="missing"):
        parse_manual([{"company": "X", "title": "Y"}])
    assert len(parse_manual(postings_data())) == 4


def test_live_fetch_is_off_by_default() -> None:
    f = Fetcher(SourcesConfig(), opener=lambda *a, **k: pytest.fail("network used"))
    with pytest.raises(LiveFetchDisabledError):
        f.fetch_board(BoardConfig(kind="greenhouse", slug="example", company="Example"))


class _Resp:
    def __init__(self, body: Any) -> None:
        self.body = json.dumps(body).encode()

    def read(self) -> bytes:
        return self.body

    def __enter__(self) -> _Resp:
        return self

    def __exit__(self, *a: object) -> None:
        return None


def test_enabled_fetch_is_https_only_polite_and_never_linkedin() -> None:
    seen: list[Any] = []

    def opener(req: Any, timeout: float) -> _Resp:
        seen.append(req)
        return _Resp(GREENHOUSE)

    f = Fetcher(SourcesConfig(live_fetch_enabled=True, min_interval_seconds=1.0), opener=opener)
    board = BoardConfig(kind="greenhouse", slug="exampleco", company="Example Co")
    assert [p.title for p in f.fetch_board(board)] == ["ML Intern"]
    assert seen[0].full_url == board_url(board)
    assert "CareerOS" in seen[0].get_header("User-agent")
    for bad in (
        "http://boards-api.greenhouse.io/x",
        "https://www.linkedin.com/jobs/1",
        "https://ca.indeed.com/viewjob",
    ):
        with pytest.raises(SourceError):
            f.get_json(bad)
    assert len(seen) == 1


def test_normalization_and_filters(ctx: AppContext) -> None:
    n = normalize(RawPosting("Co", "Embedded Firmware Co-op", "C on STM32", location="Ottawa, ON"))
    assert n.is_internship and n.job.role_family is RoleFamily.EMBEDDED
    assert n.job.countries == ["CA"]
    r = normalize(RawPosting("Co", "ML Intern", "x", location="Remote", workplace=None))
    assert r.job.remote_type is RemoteType.REMOTE and r.job.countries == []
    s = ingest(ctx, parse_manual(postings_data()))
    assert (s.seen, s.created, s.duplicates, s.filtered) == (4, 2, 1, 1)
    assert s.reasons == {"not an internship/co-op": 1}


# ====================================================================== M6 analysis/eligibility
POSTING = """Example Co builds robots.
Requirements
- Python and PyTorch
- Must be legally authorized to work in the United States; we do not sponsor visas.
- Graduating between May 2027 and December 2028
- Currently enrolled in a degree program
Nice to have
- Docker
"""


def test_analysis_reads_sections_and_signals() -> None:
    a = analysis.analyze_text(1, "ML Intern", POSTING)
    assert a.required_skills == ["Python", "PyTorch"] and a.preferred_skills == ["Docker"]
    assert a.work_auth["no_sponsorship"] and a.work_auth["authorization_required"]
    assert not a.work_auth["citizenship_required"]
    assert a.graduation_window == {
        "text": a.graduation_window["text"],
        "earliest": "2027-05",
        "latest": "2028-12",
    }
    assert a.enrollment_required


def _job(ctx: AppContext, countries: list[str], text: str = POSTING) -> tuple[Job, Any]:
    co = ctx.companies.get_or_create(Company(name="Example Co"))
    assert co.id is not None
    job, _ = ctx.jobs.upsert(
        Job(
            company_id=co.id,
            title=f"ML Intern {countries}",
            countries=countries,
            description_raw=text,
        )
    )
    assert job.id is not None
    return job, analysis.analyze_text(job.id, job.title, text)


def _auth(ctx: AppContext, tmp_path: Path, auth: list[dict[str, str]], **profile: Any) -> None:
    data = base_profile()
    data["work_authorization"] = auth
    data["profile"].update(profile)
    importer.import_profile(ctx, write_profile(tmp_path, data))


@pytest.mark.parametrize(
    ("auth", "profile", "verdict", "unknown"),
    [
        ([], {}, "needs_user_confirmation", ["work_authorization:US"]),
        ([{"country": "US", "status": "citizen"}], {}, "eligible", []),
        ([{"country": "US", "status": "authorized"}], {}, "eligible", []),
        ([{"country": "US", "status": "requires_sponsorship"}], {}, "ineligible", []),
        ([{"country": "US", "status": "not_authorized"}], {}, "ineligible", []),
        (
            [{"country": "US", "status": "citizen"}],
            {"graduation_date": "2030-05"},
            "ineligible",
            [],
        ),
        (
            [{"country": "US", "status": "citizen"}],
            {"graduation_date": None},
            "needs_user_confirmation",
            ["graduation_date"],
        ),
    ],
)
def test_eligibility_never_assumes(
    ctx: AppContext, tmp_path: Path, auth: Any, profile: Any, verdict: str, unknown: list[str]
) -> None:
    _auth(ctx, tmp_path, auth, **profile)
    job, a = _job(ctx, ["US"])
    e = assess(ctx, job, a, ctx.personal.get_profile())
    assert e.verdict.value == verdict, e
    assert e.unknown_inputs == unknown
    if e.unknown_inputs:
        assert e.verdict is not EligibilityVerdict.ELIGIBLE
    ctx.jobs.save_eligibility(e)  # the schema accepts it (A3 CHECK)


def test_citizenship_requirement_blocks_non_citizens(ctx: AppContext, tmp_path: Path) -> None:
    _auth(ctx, tmp_path, [{"country": "US", "status": "permanent_resident"}])
    job, a = _job(ctx, ["US"], "Embedded intern. U.S. citizenship required (ITAR).")
    e = assess(ctx, job, a, ctx.personal.get_profile())
    assert e.verdict is EligibilityVerdict.INELIGIBLE and e.blocking_criteria


def test_unknown_country_needs_confirmation(ctx: AppContext) -> None:
    load_profile(ctx)
    job, a = _job(ctx, [], "Intern. Python.")
    e = assess(ctx, job, a, ctx.personal.get_profile())
    assert e.verdict is EligibilityVerdict.NEEDS_USER_CONFIRMATION
    assert e.unknown_inputs == ["job_country"]


# ====================================================================== M7 research/matching
def test_research_is_cached_and_costs_nothing(ctx: AppContext) -> None:
    ingest(ctx, parse_manual(postings_data()))
    cid = int(ctx.db.query_one("SELECT id FROM companies WHERE name='Examplar AI'")["id"])
    first = research(ctx, cid)
    again = research(ctx, cid)
    assert not first.cached and again.cached and again.facts == first.facts
    assert any("forecasting tools" in f["text"] for f in first.facts)
    assert all(f["source_ref"].startswith("job:") for f in first.facts)
    assert model_calls(ctx) == 0


def test_research_notes_need_a_source_and_refresh_the_brief(ctx: AppContext) -> None:
    ingest(ctx, parse_manual(postings_data()))
    cid = int(ctx.db.query_one("SELECT id FROM companies WHERE name='Examplar AI'")["id"])
    research(ctx, cid)
    with pytest.raises(ValueError, match="source"):
        add_note(ctx, cid, "Has 40 staff.", "")
    add_note(ctx, cid, "Examplar AI opened a Waterloo office.", "https://example.com/news")
    b = research(ctx, cid)
    assert not b.cached
    assert b.facts[0] == {
        "text": "Examplar AI opened a Waterloo office.",
        "source_ref": "https://example.com/news",
    }


def test_matching_ranks_the_better_fit_first_and_drops_ineligible(
    ctx: AppContext, tmp_path: Path
) -> None:
    _auth(
        ctx,
        tmp_path,
        [
            {"country": "CA", "status": "citizen"},
            {"country": "US", "status": "requires_sponsorship"},
        ],
    )
    ingest(ctx, parse_manual(postings_data()))
    score_all(ctx)
    rows = shortlist(ctx)
    assert [r.company for r in rows] == ["Examplar AI"]  # US job: no sponsorship -> dropped
    allrows = shortlist(ctx, include_ineligible=True)
    assert allrows[0].company == "Examplar AI" and allrows[0].score > allrows[1].score
    assert allrows[1].verdict == "ineligible"
