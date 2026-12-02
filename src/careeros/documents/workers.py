"""Specialist document workers (M8): model rewrites under truthfulness checks, plus the
deterministic package assembler.

The model never chooses facts it was not given: requests carry the candidate's facts
with ids, every bullet/sentence must cite them, and ``parse`` rejects any draft that
fails the truthfulness rules (T1-T5) with the violations as feedback, so the manager
retries with that feedback, then escalates.
"""

from __future__ import annotations

import json
from typing import Any

from careeros.documents.playbook import LETTER_RULES, RESUME_RULES, grade_bullets, grade_letter
from careeros.documents.truthfulness import GroundingFact, check_bullets, check_letter
from careeros.domain.models import ResultStatus, WorkerResult
from careeros.llm.contracts import ModelRequest
from careeros.profile.style import distance
from careeros.quality.human_style import check_text
from careeros.workers.base import OutputValidationError, StepContext
from careeros.workers.generic import SYSTEM_PROMPT, validate_payload

#: Writing rules (docs/research/writing-and-screening.md). Drafts are checked against
#: them (quality/human_style.py) and sent back with the specific problems if they fail.
WRITING_RULES = (
    "Write like this candidate, not like a template: first person, plain words, short and "
    "long sentences mixed. Name the employer and use the posting's own terms for skills the "
    "candidate really has. One concrete detail beats three adjectives. Never use em dashes, "
    "'not only ... but also', or words like delve, showcase, underscore, leverage, pivotal, "
    "passionate, seamless, testament, synergy. Never open with 'I am writing to express my "
    "interest'. Resume bullets: start with a plain past-tense verb (present tense for current "
    "work), say what was done, how, and the result, using only numbers in the cited facts."
)
GROUNDING_RULES = (
    "Use ONLY the candidate facts listed below. Cite the id(s) of the fact(s) each "
    "statement relies on. Never add numbers, employers, tools or results that are not in "
    "the cited facts. If a fact is weak for this job, leave it out rather than embellish."
)


def _facts(step: StepContext) -> dict[int, GroundingFact]:
    return {
        int(f["id"]): GroundingFact.from_dict(f)
        for f in step.params.get("facts", [])
        if isinstance(f, dict) and f.get("id") is not None
    }


def _common(step: StepContext, task: str, output_hint: str) -> ModelRequest:
    facts = step.params.get("facts", [])
    parts = [
        f"Task: {task}",
        f"Job: {step.params.get('job_title', '')} at {step.params.get('company', '')}",
        "Job requirements: " + json.dumps(step.params.get("job_skills", [])),
        GROUNDING_RULES,
        WRITING_RULES,
        RESUME_RULES if "resume" in task.lower() else LETTER_RULES,
        "Candidate facts: " + json.dumps(facts, sort_keys=True),
        "Output: " + output_hint,
    ]
    research = step.params.get("research")
    if research:
        parts.append(
            "Employer research (verified claims only may be stated as fact): "
            + json.dumps(research, sort_keys=True)
        )
    if step.feedback:
        parts.append(f"Your previous draft was rejected: {step.feedback} Fix exactly this.")
    return ModelRequest(
        task_type=step.task_type,
        prompt="\n".join(parts),
        system=SYSTEM_PROMPT,
        output_schema=step.output_schema,
        simulation={
            "grounding_facts": facts,
            "job_title": step.params.get("job_title", ""),
            "company": step.params.get("company", ""),
            "job_skills": step.params.get("job_skills", []),
        },
    )


class ResumeTailorWorker:
    name = "tailor_resume"

    def build_request(self, step: StepContext) -> ModelRequest:
        return _common(
            step,
            "Rewrite resume bullets for this job.",
            'output.bullets = [{"text": "...", "fact_ids": [id, ...]}, ...] (most relevant first)',
        )

    def parse(self, step: StepContext, payload: dict[str, Any]) -> WorkerResult:
        result = validate_payload(step, payload)
        violations = check_bullets(
            result.output.get("bullets", []), _facts(step), step.params.get("skills", [])
        )
        if violations:
            raise OutputValidationError(
                "unsupported claims: " + "; ".join(str(v) for v in violations[:5])
            )
        text = "\n".join(str(b.get("text", "")) for b in result.output.get("bullets", []))
        report = check_text(text, kind="bullets")
        if not report.passed:
            raise OutputValidationError("writing check failed: " + report.feedback())
        grade = grade_bullets([t for t in text.splitlines() if t.strip()])
        if not grade.passed:
            raise OutputValidationError("playbook check failed: " + grade.feedback())
        result.metrics["unsupported_claims"] = 0
        result.metrics["writing_score"] = report.score
        return result


class CoverLetterWorker:
    name = "draft_cover_letter"

    def build_request(self, step: StepContext) -> ModelRequest:
        style = step.params.get("style_features")
        hint = 'output.letter = "..." (under 300 words, plain), output.fact_ids = [ids cited]' + (
            f"; match this writing style profile: {json.dumps(style)}" if style else ""
        )
        task = "Draft a cover letter for this job."
        material = step.params.get("letter_paragraphs")
        if material:
            # The candidate's own paragraphs: the voice and the facts to build from.
            task += (
                " Build it from the candidate's own paragraphs below: pick the ones that fit"
                " this posting best, keep their facts and voice, tighten them, and connect"
                " them to what this posting asks for. Candidate paragraphs: " + json.dumps(material)
            )
        return _common(step, task, hint)

    def parse(self, step: StepContext, payload: dict[str, Any]) -> WorkerResult:
        result = validate_payload(step, payload)
        title = f"{step.params.get('job_title', '')} {step.params.get('company', '')}"
        context = "\n".join(
            [str(step.params.get("text", "")), json.dumps(step.params.get("research", {}))]
        )
        violations = check_letter(
            str(result.output.get("letter", "")),
            result.output.get("fact_ids", []),
            _facts(step),
            step.params.get("skills", []),
            context=context,
            title=title,
        )
        if violations:
            raise OutputValidationError(
                "unsupported claims: " + "; ".join(str(v) for v in violations[:5])
            )
        result.metrics["unsupported_claims"] = 0
        terms = [str(t) for t in step.params.get("job_skills", [])] + [
            w for w in str(step.params.get("job_title", "")).split() if len(w) > 3
        ]
        report = check_text(
            str(result.output.get("letter", "")),
            kind="letter",
            company=str(step.params.get("company", "")) or None,
            posting_terms=terms,
            style_profile=step.params.get("style_features") or None,
            max_style_distance=float(step.params.get("max_style_distance") or 0.45),
        )
        if not report.passed:
            raise OutputValidationError("writing check failed: " + report.feedback())
        grade = grade_letter(
            str(result.output.get("letter", "")),
            company=str(step.params.get("company", "")),
            posting_terms=terms,
        )
        if not grade.passed:
            raise OutputValidationError("playbook check failed: " + grade.feedback())
        result.metrics["writing_score"] = report.score
        result.metrics["playbook_score"] = grade.score
        style = step.params.get("style_features")
        if isinstance(style, dict) and style:
            d = distance(style, str(result.output["letter"]))
            result.metrics["style_distance"] = d
            limit = step.params.get("max_style_distance")
            if isinstance(limit, int | float) and d > float(limit):
                raise OutputValidationError(
                    f"style distance {d} exceeds {limit}: write more like the candidate's "
                    "samples (sentence length, vocabulary, first person)"
                )
        return result


class AssembleDocumentsWorker:
    """Deterministic: re-checks every accepted draft and renders the package."""

    name = "assemble_documents"

    def run(self, step: StepContext) -> WorkerResult:
        facts = _facts(step)
        skills = step.params.get("skills", [])
        bullets = step.deps.get("tailor_resume", {}).get("bullets", [])
        letter = step.deps.get("draft_cover_letter", {})
        violations = check_bullets(bullets, facts, skills)
        violations += check_letter(
            str(letter.get("letter", "")),
            letter.get("fact_ids", []),
            facts,
            skills,
            context=str(step.params.get("text", "")),
            title=f"{step.params.get('job_title', '')} {step.params.get('company', '')}",
        )
        if violations:
            return WorkerResult(
                status=ResultStatus.FAILED,
                output={"violations": [str(v) for v in violations]},
                confidence=0.0,
            )
        rewrites = {
            str(b["fact_ids"][0]): str(b["text"])
            for b in bullets
            if isinstance(b, dict) and len(b.get("fact_ids") or []) == 1
        }
        return WorkerResult(
            status=ResultStatus.SUCCEEDED,
            output={
                "resume_bullets": bullets,
                "rewrites": rewrites,
                "letter": letter.get("letter", ""),
                "letter_fact_ids": letter.get("fact_ids", []),
                "unsupported_claims": 0,
            },
            confidence=1.0,
            metrics={"unsupported_claims": 0},
        )
