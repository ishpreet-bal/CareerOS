"""Filling and submitting applications (ADR 0012): form parsing, answering, the batch
review/approve/submit flow and its guards. No network and no browser: the form client
and the browser runner are replaced by fakes."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

from careeros.apply import batch as B
from careeros.apply.answers import Answer, Knowledge, pick_option, resolve
from careeros.apply.browser import Outcome
from careeros.apply.forms import (
    FormClient,
    FormField,
    ats_ref,
    parse_ashby,
    parse_greenhouse,
    parse_lever,
)
from careeros.context import AppContext
from careeros.core.config import ApplyConfig
from careeros.discovery.service import add_manual
from careeros.documents.service import prepare_deterministic
from careeros.domain.models import ApplicationStatus
from careeros.profile.importer import import_profile
from tests.conftest import REPO_ROOT

GH_URL = "https://job-boards.greenhouse.io/northwind/jobs/123"

GH_PAYLOAD: dict[str, Any] = {
    "questions": [
        {"label": "First Name", "required": True,
         "fields": [{"name": "first_name", "type": "input_text", "values": []}]},
        {"label": "Last Name", "required": True,
         "fields": [{"name": "last_name", "type": "input_text", "values": []}]},
        {"label": "Email", "required": True,
         "fields": [{"name": "email", "type": "input_text", "values": []}]},
        {"label": "Resume/CV", "required": True,
         "fields": [{"name": "resume", "type": "input_file", "values": []},
                    {"name": "resume_text", "type": "textarea", "values": []}]},
        {"label": "Cover Letter", "required": False,
         "fields": [{"name": "cover_letter", "type": "input_file", "values": []}]},
        {"label": "LinkedIn Profile", "required": False,
         "fields": [{"name": "question_1", "type": "input_text", "values": []}]},
        {"label": "Are you legally authorized to work in the United States?", "required": True,
         "fields": [{"name": "question_2", "type": "multi_value_single_select",
                     "values": [{"label": "Yes", "value": 1}, {"label": "No", "value": 0}]}]},
        {"label": "Can you work in the US without sponsorship now and in the future?",
         "required": True,
         "fields": [{"name": "question_3", "type": "multi_value_single_select",
                     "values": [{"label": "Yes, I can work WITHOUT sponsorship", "value": 1},
                                {"label": "No, I will need sponsorship", "value": 0}]}]},
        {"label": "Why do you want to work at Northwind?", "required": True,
         "fields": [{"name": "question_4", "type": "textarea", "values": []}]},
    ],
    "location_questions": [],
    "compliance": [
        {"type": "eeoc", "questions": [
            {"label": "Gender", "required": False,
             "fields": [{"name": "gender", "type": "multi_value_single_select",
                         "values": [{"label": "Male", "value": 1},
                                    {"label": "Decline To Self Identify", "value": 3}]}]}]}
    ],
}  # fmt: skip


@pytest.fixture
def world(ctx: AppContext, tmp_path: Path) -> AppContext:
    src = REPO_ROOT / "examples" / "profile"
    data = yaml.safe_load((src / "profile.example.yaml").read_text())
    data["profile"]["links"] = ["https://www.linkedin.com/in/test"]
    data["profile"]["preferences"]["application"] = {
        "phone": "+1 555 0100",
        "authorized": {"US": True, "CA": True},
        "sponsorship": {"US": False, "CA": False},
    }
    shutil.copy(src / "sample-essay.md", tmp_path / "sample-essay.md")
    (tmp_path / "p.yaml").write_text(yaml.safe_dump(data))
    import_profile(ctx, tmp_path / "p.yaml")
    return ctx


class FakeClient(FormClient):
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        super().__init__(get=lambda url: json.dumps(self.payload))


def _job(ctx: AppContext, url: str = GH_URL) -> int:
    job, _ = add_manual(
        ctx,
        company="Northwind (synthetic)",
        title="Software Intern - Summer 2027",
        text="Requirements:\n- Python and SQL\nWe will consider candidates in the US.",
        url=url,
        location="New York, NY",
    )
    assert job.id is not None
    prepare_deterministic(ctx, job.id)
    return job.id


def test_ats_detection() -> None:
    assert ats_ref(GH_URL) == ats_ref(GH_URL) and ats_ref(GH_URL).ats == "greenhouse"  # type: ignore[union-attr]
    a = ats_ref("https://jobs.ashbyhq.com/acme/abc-123/application")
    assert a is not None and (a.ats, a.board, a.job) == ("ashby", "acme", "abc-123")
    assert ats_ref("https://jobs.lever.co/acme/xyz/apply").ats == "lever"  # type: ignore[union-attr]
    assert ats_ref("https://acme.wd5.myworkdayjobs.com/x/job/1") is None


def test_parsers() -> None:
    gh = parse_greenhouse(GH_PAYLOAD)
    keys = [f.key for f in gh]
    assert "resume" in keys and "resume_text" not in keys  # file preferred over text
    assert next(f for f in gh if f.key == "gender").section == "eeo"
    ashby = parse_ashby({"data": {"jobPosting": {"applicationForm": {"sections": [{
        "fieldEntries": [{"isRequired": True, "field": {
            "path": "abc", "title": "Graduation", "type": "Date"}}]}]}}}})  # fmt: skip
    assert ashby[0].kind == "date" and ashby[0].required
    page = (
        '<form id="application-form"><input name="name"><input name="email">'
        '<input type="file" name="resume"><input type="hidden" '
        'value="{&quot;fields&quot;:[{&quot;type&quot;:&quot;multiple-choice&quot;,'
        "&quot;text&quot;:&quot;Need sponsorship?&quot;,&quot;required&quot;:true,"
        "&quot;options&quot;:[{&quot;text&quot;:&quot;Yes&quot;},{&quot;text&quot;:"
        '&quot;No&quot;}]}]}" name="cards[c1][baseTemplate]"></form>'
    )
    lever = parse_lever(page)
    card = next(f for f in lever if f.key == "cards[c1][field0]")
    assert card.kind == "select" and card.options == ["Yes", "No"] and card.required


def test_pick_option() -> None:
    assert pick_option(["Yes", "No"], True) == "Yes"
    assert (
        pick_option(["Male", "Decline To Self Identify"], "decline") == "Decline To Self Identify"
    )
    assert pick_option(["Undergraduate", "PhD"], "phd") == "PhD"


def test_answers_are_truthful_and_never_assume(world: AppContext) -> None:
    jid = _job(world)
    p = world.personal.get_profile()
    assert p is not None
    folder = B._package_folder(world, jid)
    k = Knowledge(p, world.personal.list_facts(), "Software Intern", "Northwind", ["US"], "",
                  folder, [], ["Python", "SQL"])  # fmt: skip
    by_key = {a.key: a for a in resolve(parse_greenhouse(GH_PAYLOAD), k)}
    assert by_key["first_name"].value == p.full_name.split()[0]  # type: ignore[union-attr]
    assert str(by_key["resume"].value).endswith("resume.pdf")
    assert by_key["question_1"].value == "https://www.linkedin.com/in/test"
    assert by_key["question_2"].value == "Yes"
    # "without sponsorship" asks the opposite question: authorized and no sponsorship -> Yes
    assert by_key["question_3"].value.startswith("Yes, I can work WITHOUT")
    assert by_key["question_4"].status == "ok" and by_key["question_4"].value
    assert by_key["gender"].value == "Decline To Self Identify"
    # Unknown work authorization is never guessed.
    p2 = p.model_copy(update={"preferences": {**p.preferences, "application": {}}})
    k2 = Knowledge(p2, k.facts, k.job_title, k.company, ["US"], "", folder)
    a2 = {a.key: a for a in resolve(parse_greenhouse(GH_PAYLOAD), k2)}
    assert a2["question_2"].status == "needs_you" and a2["question_3"].status == "needs_you"


def test_human_check_is_never_answered(world: AppContext) -> None:
    p = world.personal.get_profile()
    assert p is not None
    f = FormField("q", "Application Verification: confirm this is submitted directly by the "
                  "applicant", "select", True, ["Option A", "Option B"])  # fmt: skip
    k = Knowledge(p, [], "", "", [], "", None,
                  [{"match": "verification", "answer": "Option A"}])  # fmt: skip
    a = resolve([f], k)[0]
    assert a.status == "needs_you" and "person" in a.note


def _with_apply(ctx: AppContext, **kw: Any) -> AppContext:
    ctx.config = ctx.config.model_copy(update={"apply": ApplyConfig(**kw)})
    return ctx


def _runner(status: str = "submitted") -> Any:
    calls: list[dict[str, Any]] = []

    def run(ats: str, url: str, answers: list[Answer], evidence: Path, **kw: Any) -> Outcome:
        calls.append({"ats": ats, "url": url, "submit": kw["submit"], "n": len(answers)})
        return Outcome(status if kw["submit"] else "filled", status)

    run.calls = calls  # type: ignore[attr-defined]
    return run


def test_batch_review_approve_submit(world: AppContext) -> None:
    jid = _job(world)
    batch = B.fill(world, [jid], client=FakeClient(GH_PAYLOAD))
    item = batch.items[0]
    assert item.state == B.READY, item.note
    review = (B.batch_dir(world, batch.id) / "review.html").read_text()
    assert "Why do you want to work at Northwind?" in review
    # Not approved yet: nothing is sent.
    run = _runner()
    _with_apply(world, allow_submit=True, seconds_between=10)
    assert B.submit(world, batch, dry_run=False, runner=run, sleep=lambda s: None) == []
    B.approve(world, batch)
    assert batch.items[0].state == B.APPROVED
    # A dry run fills but never submits.
    B.submit(world, batch, dry_run=True, runner=run, sleep=lambda s: None)
    assert run.calls[-1]["submit"] is False and batch.items[0].state == B.APPROVED
    out = B.submit(world, batch, dry_run=False, runner=run, sleep=lambda s: None)
    assert out and batch.items[0].state == B.SUBMITTED and run.calls[-1]["submit"] is True
    app = world.personal.get_application_for_job(jid)
    assert app is not None and app.status is ApplicationStatus.SUBMITTED


def test_submit_guards(world: AppContext) -> None:
    jid = _job(world)
    batch = B.fill(world, [jid], client=FakeClient(GH_PAYLOAD))
    B.approve(world, batch)
    run = _runner()
    with pytest.raises(B.BatchError, match="allow_submit"):
        B.submit(_with_apply(world, allow_submit=False), batch, dry_run=False, runner=run)
    _with_apply(world, allow_submit=True)
    # Answers changed after approval: the approval no longer applies.
    batch.items[0].answers[0]["value"] = "Someone Else"
    out = B.submit(world, batch, dry_run=False, runner=run, sleep=lambda s: None)
    assert "changed" in out[0][1] and not run.calls
    # STOP file halts everything.
    batch = B.refresh(world, batch)
    B.approve(world, batch)
    (B.root(world) / B.STOP_FILE).write_text("")
    out = B.submit(world, batch, dry_run=False, runner=run, sleep=lambda s: None)
    assert "STOP" in out[0][1] and not run.calls
    (B.root(world) / B.STOP_FILE).unlink()
    # A bot check hands the application to you.
    out = B.submit(world, batch, dry_run=False, runner=_runner("handed_to_you"),
                   sleep=lambda s: None)  # fmt: skip
    assert batch.items[0].state == B.HANDED_OFF


def test_needs_you_then_remembered(world: AppContext) -> None:
    jid = _job(world)
    payload = json.loads(json.dumps(GH_PAYLOAD))
    payload["questions"].append(
        {"label": "SAT or ACT score", "required": True,
         "fields": [{"name": "question_9", "type": "input_text", "values": []}]}
    )  # fmt: skip
    batch = B.fill(world, [jid], client=FakeClient(payload))
    assert batch.items[0].state == B.NEEDS_YOU
    assert B.approve(world, batch) == []  # can't approve with an unanswered question
    B.remember(world, "SAT or ACT score", "Not applicable")
    batch = B.refresh(world, batch)
    assert batch.items[0].state == B.READY
    assert B.saved_rules(world)[0]["answer"] == "Not applicable"


def test_unsupported_system_is_left_to_you(world: AppContext) -> None:
    jid = _job(world, url="https://acme.wd5.myworkdayjobs.com/x/job/1")
    batch = B.fill(world, [jid], client=FakeClient(GH_PAYLOAD))
    assert batch.items[0].state == B.UNSUPPORTED
