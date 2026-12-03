# ADR 0012: Filling and submitting applications, after batch approval

Status: accepted (2026-12-02). Supersedes the "never submits" rule in ARCHITECTURE §6,
README and ADR 0009 for the three systems below.

## Context

CareerOS prepared packages and left every application to be typed in by hand. The owner
asked for the whole process to run front to end, including forms that ask for an address,
work authorization and screening questions, and chose **batch approval**: CareerOS fills a
batch, the owner reviews every answer on one page and approves it, then CareerOS submits.

## Decision

1. **Supported systems:** Greenhouse, Ashby and Lever, whose application forms are public
   (Greenhouse job-board API with `questions=true`; the Ashby posting query its hosted page
   uses; Lever's hosted `/apply` page). Workday, company sites and other systems are marked
   `unsupported` and keep the manual apply kit.
2. **Answers** (`apply/answers.py`) come only from: saved answers the owner gave, the
   profile, `preferences.application`, and the fact-checked package. Work authorization
   and sponsorship are never assumed; demographic questions default to "decline".
   A required question nothing answers truthfully is `needs_you`; the owner's answer is
   saved and reused (`careeros apply answer`).
3. **Person checks:** a question that exists to confirm a person is applying is never
   answered by CareerOS; that application is `handed_to_you`. A visible CAPTCHA after
   submit also hands the application to the owner. CareerOS never solves or bypasses one.
4. **Approval** binds to a SHA-256 of each application's exact answers. If anything
   changes after approval, the approval no longer applies.
5. **Submitting** needs `apply.allow_submit: true`, an approved item whose answers still
   match, no unanswered required question, the daily cap (`max_per_day`) not reached and
   no `apply/STOP` file; submissions are spaced (`seconds_between`). A required field the
   browser can't fill, or no confirmation from the board, stops that application.
   Screenshots before and after are kept per application. A submitted application is
   recorded as `submitted` with the batch id and approval hash.
6. **Off by default:** `apply.allow_network` (read forms) and `apply.allow_submit` are
   both false in the example config.

## Consequences

The owner reviews once per batch instead of typing each form. Mistakes are limited by the
approval hash, the daily cap, the STOP file and screenshots, but a submitted application
cannot be recalled, so the review page is the real control.
