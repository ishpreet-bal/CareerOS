"""M6: job-board parsers (fixtures), network gate, normalization, analysis, eligibility."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from careeros.cli.main import app
from careeros.context import AppContext
from careeros.core.config import BoardConfig, DiscoveryConfig
from careeros.discovery import analysis as an
from careeros.discovery.normalize import (
    countries_from_location,
    html_to_text,
    is_internship,
    remote_type,
    role_family,
    term_from,
)
from careeros.discovery.service import add_manual, assess_job, discover
from careeros.discovery.sources import (
    DirectoryFetcher,
    HttpFetcher,
    NetworkDisabledError,
    OfflineFetcher,
    SourceError,
    board_url,
    make_fetcher,
    parse_ashby,
    parse_greenhouse,
    parse_hn,
    parse_lever,
)
from careeros.domain.models import (
    EligibilityVerdict,
    JobStatus,
    RemoteType,
    RoleFamily,
    WorkAuthorization,
    WorkAuthStatus,
)
from careeros.profile.importer import import_profile
from tests.conftest import REPO_ROOT

BOARDS = REPO_ROOT / "examples" / "boards"
PROFILE = REPO_ROOT / "examples" / "profile" / "profile.example.yaml"
ALL = (
    BoardConfig(kind="greenhouse", slug="examplarai", company="Examplar AI"),
    BoardConfig(kind="lever", slug="widgetdevices", company="Widget Devices"),
    BoardConfig(kind="ashby", slug="quantumleaf", company="QuantumLeaf"),
)


def _load(name: str) -> Any:
    return json.loads((BOARDS / name).read_text())


# ====================================================================== parsers
def test_greenhouse_parser() -> None:
    posts = parse_greenhouse(_load("greenhouse-examplarai.json"), "Examplar AI")
    assert [p.external_id for p in posts] == ["4001", "4002", "4003"]
    ml = posts[0]
    assert ml.location == "Toronto, ON, Canada" and ml.url and ml.url.endswith("/4001")
    assert "<" not in ml.description and "Requirements:" in ml.description


def test_lever_parser() -> None:
    posts = parse_lever(_load("lever-widgetdevices.json"), "Widget Devices")
    fw = posts[0]
    assert fw.employment_type == "Internship" and fw.workplace == "onsite"
    assert fw.extra_countries == ["CA"] and fw.posted_at and fw.posted_at.startswith("2025")
    assert "FreeRTOS" in fw.description and "Class of 2028" in fw.description


def test_ashby_parser_skips_unlisted() -> None:
    posts = parse_ashby(_load("ashby-quantumleaf.json"), "QuantumLeaf")
    assert len(posts) == 1 and posts[0].employment_type == "Intern"
    assert posts[0].extra_countries == ["CA"] and posts[0].workplace == "Remote"


@pytest.mark.parametrize(
    ("parser", "bad"),
    [(parse_greenhouse, []), (parse_lever, {"jobs": []}), (parse_ashby, {"x": 1})],
)
def test_parsers_reject_unexpected_shapes(parser: Any, bad: Any) -> None:
    with pytest.raises(SourceError):
        parser(bad, "X")


def test_board_urls_use_only_verified_hosts() -> None:
    assert board_url(ALL[0]) == (
        "https://boards-api.greenhouse.io/v1/boards/examplarai/jobs?content=true"
    )
    assert board_url(ALL[1]) == "https://api.lever.co/v0/postings/widgetdevices?mode=json"
    assert board_url(ALL[2]) == "https://api.ashbyhq.com/posting-api/job-board/quantumleaf"
    with pytest.raises(ValueError):
        BoardConfig(kind="lever", slug="../evil", company="x")


# ====================================================================== network gate
def test_network_is_off_by_default() -> None:
    cfg = DiscoveryConfig()
    assert isinstance(make_fetcher(cfg), OfflineFetcher)
    with pytest.raises(NetworkDisabledError):
        OfflineFetcher().get_json(ALL[0])
    with pytest.raises(NetworkDisabledError):
        HttpFetcher(cfg)


class _Resp:
    status = 200

    def __init__(self, body: Any) -> None:
        self.body = json.dumps(body).encode()

    def read(self) -> bytes:
        return self.body

    def __enter__(self) -> _Resp:
        return self

    def __exit__(self, *a: object) -> None:
        return None


def test_http_fetcher_is_rate_limited_and_identifies_itself() -> None:
    seen: list[Any] = []
    sleeps: list[float] = []
    clock = [100.0]

    def opener(req: Any, timeout: float) -> _Resp:
        seen.append((req.full_url, req.headers, timeout))
        return _Resp({"jobs": []})

    f = HttpFetcher(
        DiscoveryConfig(allow_network=True, requests_per_minute=6),
        opener=opener,
        sleep=lambda s: (sleeps.append(s), clock.__setitem__(0, clock[0] + s)),  # type: ignore[func-returns-value]
        monotonic=lambda: clock[0],
    )
    f.get_json(ALL[0])
    f.get_json(ALL[0])
    assert sleeps == [10.0]  # 6/min -> one request per 10 s per host
    assert seen[0][1]["User-agent"].startswith("CareerOS/")
    assert "@" not in seen[0][1]["User-agent"]  # no personal contact details


def test_http_errors_become_source_errors() -> None:
    def boom(req: Any, timeout: float) -> Any:
        raise OSError("connection refused")

    f = HttpFetcher(DiscoveryConfig(allow_network=True), opener=boom)
    with pytest.raises(SourceError, match="connection refused"):
        f.get_json(ALL[1])


# ====================================================================== normalization
@pytest.mark.parametrize(
    ("loc", "want"),
    [
        ("Toronto, ON, Canada", ["CA"]),
        ("Waterloo, Ontario", ["CA"]),
        ("New York, NY", ["US"]),
        ("San Francisco, CA", ["US"]),
        ("Remote - Canada", ["CA"]),
        ("London, United Kingdom", ["GB"]),
        ("Remote", []),
        (None, []),
    ],
)
def test_countries(loc: str | None, want: list[str]) -> None:
    assert countries_from_location(loc) == want


def test_other_normalizers() -> None:
    assert html_to_text("&amp;lt;p&amp;gt;Hi &amp;amp; bye&amp;lt;/p&amp;gt;") == "Hi & bye"
    assert term_from("ML Intern (Summer 2027)") == "Summer 2027"
    assert term_from("Co-op, Fall '27") == "Fall 2027"
    assert term_from("Intern") is None
    assert is_internship("Software Engineering Co-op") and not is_internship("Senior SWE")
    assert is_internship("Engineer", "Intern")
    assert remote_type("Remote") is RemoteType.REMOTE
    assert remote_type("Hybrid - Toronto") is RemoteType.HYBRID
    assert remote_type("onsite") is RemoteType.ONSITE
    assert role_family("Machine Learning Intern") is RoleFamily.AI_ML
    assert role_family("Firmware Co-op") is RoleFamily.EMBEDDED
    assert role_family("Data Science Intern") is RoleFamily.DATA
    assert role_family("Software Engineering Intern") is RoleFamily.SWE
    assert role_family("Marketing Intern") is RoleFamily.OTHER


# ====================================================================== analysis
def test_analysis_rules() -> None:
    text = (
        "Requirements:\n- Python and C++ experience\n- Pursuing a Master's degree\n"
        "Nice to have:\n- Kubernetes\n"
        "Graduating in December 2027. We will not sponsor visas. "
        "Must be authorized to work in the United States."
    )
    a = an.analyze("Intern", text)
    assert a.required_skills == ["C++", "Python"] and a.preferred_skills == ["Kubernetes"]
    assert a.degree_requirements == "master"
    assert a.graduation_window == "2027-12..2027-12"
    assert a.work_auth_requirements == {
        "requires_authorization_in": ["US"],
        "sponsorship": "not_available",
        "citizenship_required": False,
    }
    assert an.work_auth_requirements("Requires security clearance")["citizenship_required"]
    assert an.graduation_window("Class of 2028") == "2028-01..2028-12"
    assert an.find_skills("Section C of the form") == []


# ====================================================================== pipeline
@pytest.fixture
def seeded(ctx: AppContext) -> AppContext:
    import_profile(ctx, PROFILE)
    return ctx


def test_discover_stores_filters_dedupes_and_closes(seeded: AppContext, tmp_path: Path) -> None:
    ctx = seeded
    s = discover(ctx, DirectoryFetcher(BOARDS), ALL)
    assert [(b.fetched, b.kept, b.new) for b in s.boards] == [(3, 2, 2), (2, 1, 1), (1, 1, 1)]
    assert ctx.jobs.count() == 4
    assert all(ctx.jobs.get_analysis(i) for i in s.new_job_ids)
    again = discover(ctx, DirectoryFetcher(BOARDS), ALL)
    assert again.new_job_ids == [] and ctx.jobs.count() == 4

    d = tmp_path / "later"
    shutil.copytree(BOARDS, d)
    gh = json.loads((d / "greenhouse-examplarai.json").read_text())
    gh["jobs"] = [j for j in gh["jobs"] if j["id"] != 4003]  # taken down
    (d / "greenhouse-examplarai.json").write_text(json.dumps(gh))
    later = discover(ctx, DirectoryFetcher(d), ALL[:1])
    assert later.boards[0].closed == 1
    assert len(ctx.jobs.list_jobs(status=JobStatus.CLOSED)) == 1


def test_disabled_network_stops_after_first_board(seeded: AppContext) -> None:
    s = discover(seeded, OfflineFetcher(), ALL)
    assert len(s.boards) == 1 and "disabled" in (s.boards[0].error or "")


def test_manual_add_and_eligibility_never_guesses(seeded: AppContext) -> None:
    ctx = seeded
    job, created = add_manual(
        ctx,
        company="Fictional Robotics",
        title="Robotics Software Intern - Summer 2027",
        text="Requirements:\n- Python, ROS\nMust be legally authorized to work in Canada.",
        location="Ottawa, Ontario",
    )
    assert created and job.id is not None and job.countries == ["CA"]
    a, _ = assess_job(ctx, job.id)
    assert a.verdict is EligibilityVerdict.NEEDS_USER_CONFIRMATION
    assert a.unknown_inputs == ["work_authorization"]

    profile = ctx.personal.get_profile()
    assert profile is not None and profile.id is not None

    def set_ca(status: WorkAuthStatus) -> None:
        ctx.personal.set_work_authorization(
            WorkAuthorization(
                profile_id=profile.id or 0, country="CA", status=status, confirmed_by_user=True
            )
        )

    set_ca(WorkAuthStatus.CITIZEN)
    assert assess_job(ctx, job.id)[0].verdict is EligibilityVerdict.ELIGIBLE
    set_ca(WorkAuthStatus.NOT_AUTHORIZED)
    a, _ = assess_job(ctx, job.id)
    assert a.verdict is EligibilityVerdict.INELIGIBLE
    assert a.blocking_criteria == ["work_authorization"]


def test_sponsorship_rules(seeded: AppContext) -> None:
    ctx = seeded
    profile = ctx.personal.get_profile()
    assert profile is not None and profile.id is not None
    ctx.personal.set_work_authorization(
        WorkAuthorization(
            profile_id=profile.id,
            country="US",
            status=WorkAuthStatus.REQUIRES_SPONSORSHIP,
            confirmed_by_user=True,
        )
    )
    no, _ = add_manual(
        ctx, company="A", title="SWE Intern", text="We are unable to sponsor visas.",
        location="Austin, TX",
    )  # fmt: skip
    silent, _ = add_manual(
        ctx, company="B", title="SWE Intern", text="Build things in Go.", location="Austin, TX"
    )
    yes, _ = add_manual(
        ctx, company="C", title="SWE Intern", text="Visa sponsorship is available.",
        location="Austin, TX",
    )  # fmt: skip
    verdicts = [assess_job(ctx, j.id or 0)[0] for j in (no, silent, yes)]
    assert verdicts[0].verdict is EligibilityVerdict.INELIGIBLE
    assert verdicts[1].verdict is EligibilityVerdict.NEEDS_USER_CONFIRMATION
    assert "work_authorization" not in verdicts[2].unknown_inputs


def test_jobs_cli(seeded: AppContext) -> None:
    r = CliRunner()
    args = ["jobs", "discover", "--from-dir", str(BOARDS)]
    for b in ALL:
        args += ["--board", f"{b.kind}:{b.slug}:{b.company}"]
    res = r.invoke(app, args)
    assert res.exit_code == 0, res.output
    assert "New jobs: 4" in res.output
    assert "needs_user_confirmation" in r.invoke(app, ["jobs", "assess"]).output
    out = r.invoke(app, ["jobs", "list"]).output
    assert "Machine Learning Intern" in out and "needs_user_confirmation" in out
    out = r.invoke(app, ["jobs", "show", "1"]).output
    assert "graduation_window: 2027-05..2028-06" in out
    res = r.invoke(app, ["jobs", "add", "--company", "X", "--title", "Intern", "--text", " "])
    assert res.exit_code == 1


# ====================================================================== aggregators
def test_simplify_parser_filters_and_labels() -> None:
    from careeros.discovery.sources import parse_simplify

    data = _load("simplify-Summer2027-Internships.json")
    posts = parse_simplify(data, "SimplifyJobs", categories=("Software", "AI/ML/Data"),
                           countries=("CA", "US"))  # fmt: skip
    assert [p.external_id for p in posts] == ["s1", "s2"]  # inactive, Quant, Berlin dropped
    s1, s2 = posts
    assert s1.company == "Northwind (synthetic)" and s1.extra_countries == ["CA"]
    assert "does not offer visa sponsorship" in s1.description
    assert s1.description.startswith("Listing data from SimplifyJobs")
    assert s2.workplace == "Remote" and "Must be a U.S. citizen" in s2.description
    a = an.analyze(s1.title, s1.description)
    assert a.work_auth_requirements["sponsorship"] == "not_available"
    assert an.work_auth_requirements(s2.description)["citizenship_required"]


def test_hn_parser() -> None:
    posts = parse_hn(_load("hn-latest.json"), "Hacker News")
    assert [p.external_id for p in posts] == ["101", "102"]
    assert posts[0].company == "Tailspin (synthetic)"
    assert posts[0].title == "Software Engineering Intern" and posts[0].location == "Toronto, ON"
    assert posts[0].url == "https://news.ycombinator.com/item?id=101"
    assert posts[1].workplace == "Remote"


def test_aggregators_through_the_pipeline(seeded: AppContext) -> None:
    boards = (
        BoardConfig(kind="simplify", slug="Summer2027-Internships", company="SimplifyJobs"),
        BoardConfig(kind="hn", slug="latest", company="Hacker News"),
    )
    s = discover(seeded, DirectoryFetcher(BOARDS), boards)
    assert [(b.kept, b.new) for b in s.boards] == [(2, 2), (1, 1)]  # HN: interns only
    kinds = {r["kind"] for r in seeded.db.query("SELECT kind FROM job_sources")}
    assert kinds == {"simplify", "hn"}


def test_http_fetcher_hn_two_steps_and_host_rules() -> None:
    seen: list[str] = []

    def opener(req: Any, timeout: float) -> _Resp:
        seen.append(req.full_url)
        if "search_by_date" in req.full_url:
            return _Resp({"hits": [{"objectID": "7", "title": "Ask HN: Who is hiring? (Dec)",
                                    "created_at_i": 2}]})  # fmt: skip
        return _Resp(_load("hn-latest.json"))

    f = HttpFetcher(DiscoveryConfig(allow_network=True, requests_per_minute=60), opener=opener,
                    sleep=lambda s: None)  # fmt: skip
    payload = f.get_json(BoardConfig(kind="hn", slug="latest", company="HN"))
    assert payload["children"] and seen[1] == "https://hn.algolia.com/api/v1/items/7"
    url = board_url(BoardConfig(kind="simplify", slug="Summer2027-Internships", company="S"))
    assert url.startswith("https://raw.githubusercontent.com/SimplifyJobs/")
