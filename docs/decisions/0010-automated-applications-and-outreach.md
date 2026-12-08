# ADR 0010: Automated applications and outreach (user-authorized)

- Status: accepted
- Date: 2026-12-08
- Supersedes: hard constraint 6 in ARCHITECTURE §1 ("CareerOS never submits an application
  by itself") and the "never sends" statements of M8/M9.

## Context

The user asked for the application process to be automated "front to end, every bit", and,
asked explicitly, chose (2026-12-08):

1. **Applications:** auto-submit when possible (replacing the "never submits" rule).
2. **Email:** send outreach automatically from the user's own mailbox.
3. **Writing:** authorize a real model provider. *Provider, budget cap and expiry not yet
   given in writing*, so M10 stays not started (see "Open").
4. **Discovery:** enable live fetching from the public Greenhouse, Lever and Ashby boards.

The three boards' application forms were inspected on 2026-12-08 (read-only, nothing
submitted): every one runs a CAPTCHA (Greenhouse and Ashby: invisible reCAPTCHA
Enterprise; Lever: hCaptcha), and every one asks custom questions (languages, "show us
something you built", consent to AI note-takers) that no profile answers in advance.

## Decision

### 1. Everything is opt-in and capped, in the user's own configuration

`automation.auto_submit` and `automation.auto_send_email` default to **false**; the user
turns them on in their own `config/careeros.yaml` on their own computer. Caps:
submissions per day (10), applications per company per 30 days (2), emails per day (5).
`careeros autopilot pause` stops all submitting and sending immediately.

### 2. Submission gates (apply/runner.py) - all must hold

- The package is `ready_for_review`: zero unsupported statements (truthfulness gate).
- Eligibility is `eligible`. `needs_user_confirmation` / `uncertain` never submit (A3).
- The posting does not ask applicants not to use automated tools.
- The form is on a supported board (Greenhouse, Lever, Ashby hosted forms).
- Every **required** field has a value the user stated: profile, `application:` section,
  answer bank, or the reviewed package. Nothing is guessed. Unknown questions are saved as
  *pending* and asked once (`careeros answers pending`); the answer is reused after that.
- No `[[...]]` marker is submitted (a cover letter with one is not uploaded; if required,
  the application waits for the user).
- Voluntary demographic questions are answered "decline to self-identify" unless the user
  set an answer. Optional marketing/SMS consents are never ticked.
- **No CAPTCHA challenge is showing.** CareerOS does not solve, hide from or work around a
  CAPTCHA, and it does not disguise the browser. In a visible browser (the default) it
  waits for the user to solve a challenge; headless, it stops and lists the application
  under "needs you".
- A submission counts only when the page confirms it; otherwise it is `unconfirmed`, the
  status does not change, and the user is told to check.

When a gate fails, a visible browser keeps the filled form open for the user to review and
submit; CareerOS records it as submitted only if the page then confirms.

### 3. Email rules (mail/auto.py)

Only after the application is submitted; only to contacts the user recorded, with an email
address and a source (no lookups, no guessed addresses); one first message per company at
a time; every marker filled from what the user stated (name, connection, motivation); the
final text passes the truthfulness check; the resume is attached only if the email says so
and a PDF exists; at most one follow-up, sent as a reply in the same thread; a reply or a
bounce (read from the inbox over IMAP) stops everything for that contact.

Credentials come from `CAREEROS_SMTP_PASSWORD` (a Gmail *app password*) and optionally
`CAREEROS_SMTP_USER`, at run time only. They are never stored by CareerOS.

### 4. Network boundary

Three modules may import network code, each named in `tests/test_no_real_execution.py`:
`jobs/sources.py` (`urllib.request`), `mail/mailer.py` (`smtplib`, `imaplib`), and
`apply/browser.py`, which loads Playwright lazily by name. The model layer imports none of
them. Playwright is an optional dependency (`pip install 'careeros[apply]'`).

### 5. Live job fetching

Enabled by the user's choice. ADR 0009 now records the response shapes verified against
the live public APIs on 2026-12-08.

## Consequences

- With automation on, CareerOS submits real applications and sends real email in the
  user's name. Everything it does is logged (`apply_attempts`, `email_log`, application
  events, a screenshot of every filled form) and summarized after each autopilot run.
- In practice many applications will stop for the user the first few times (custom
  questions, CAPTCHAs). The answer bank makes later forms progressively more automatic.
- Whether a board's terms permit automated submission is the user's call. CareerOS refuses
  postings that ask applicants not to use automated tools, never bypasses a CAPTCHA, and
  keeps volume low with caps.
- Contact discovery stays with the user: CareerOS does not look people up or scrape any
  site (LinkedIn and Indeed remain excluded).

## Open

- **M10 (real model for writing):** the user chose to authorize a provider; it starts once
  they state in writing the provider, a monthly budget cap and an expiry date. Until then,
  the "why this company" text comes from the user's own `application.motivation` (or
  `careeros apps why`), and essay questions go to the answer bank.
- Form-filling has been verified on live Greenhouse, Lever and Ashby forms (fill only, no
  submission, synthetic data). End-to-end submission on a live board has not been
  exercised, by design; the first real runs should be watched (visible browser).
