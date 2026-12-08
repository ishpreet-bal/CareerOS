# Runbook: from your profile to submitted applications and sent outreach

CareerOS can run the whole process: find postings, prepare applications, fill and submit
them in a browser, email the people you found, follow up once, and tell you what needs
you. Submitting and sending stay **off until you turn them on** (ADR 0010). Everything
below costs $0. LinkedIn and Indeed are never scraped, and CAPTCHAs are always left to you.

## 0. Set up once, on your own computer

Your data lives **outside any git repository**: a database, your packages and a browser
profile for CareerOS. Run it on your own computer; a cloud dev session's disk is temporary.

```bash
pip install -e ".[apply]"
```

```bash
playwright install chromium
```

```bash
export CAREEROS_DATASET_KIND=personal
```

```bash
export CAREEROS_DATA_DIR="$HOME/careeros-data"
```

```bash
careeros init
```

## 1. Your profile

```bash
careeros profile template ~/careeros/profile.yaml
```

Fill it in. What you write here is all CareerOS will ever say or answer for you:

- **One bullet = one fact.** Put every number and technology you want used *in a bullet*.
- **`work_authorization`**: only what is true. A country you leave out stays **unknown**:
  jobs there are never auto-submitted, and authorization questions are asked, not guessed.
- **`application:`**: answers forms ask. These are:
  - `motivation`: two sentences in your own words; it fills the "why" in letters and emails.
  - `country`, `earliest_start`, `willing_to_relocate`, `field_of_study`, and the rest.
  - Demographic questions are answered "decline to self-identify" unless you set `eeo`.
- **`writing_samples`**: one or two files of your own writing, used to flag drafts that
  don't sound like you.

```bash
careeros profile validate ~/careeros/profile.yaml
```

```bash
careeros profile import ~/careeros/profile.yaml
```

## 2. Choose what CareerOS may do

Copy `config/careeros.example.yaml` to `config/careeros.yaml` (git ignores it). Then edit:

```yaml
sources:
  live_fetch_enabled: true
  boards:
    - {kind: lever, slug: examplecompany, company: "Example Company"}
    - {kind: greenhouse, slug: anothercompany, company: "Another Company"}
automation:
  auto_submit: true          # submit when every check passes
  auto_send_email: true      # email recorded contacts from your mailbox
  headless: false            # watch the browser; solve a CAPTCHA if one appears
```

The slug is the part of a company's job-board address after the host: for example
`jobs.lever.co/<slug>`, `job-boards.greenhouse.io/<slug>` or `jobs.ashbyhq.com/<slug>`.

For email (Gmail), create an **app password** in your Google account's security settings,
then set it for the session. CareerOS never stores it:

```bash
export CAREEROS_SMTP_PASSWORD="your-app-password"
```

```bash
careeros mail test --send-to-self
```

## 3. Record the people to contact (you find them; CareerOS never looks people up)

Good sources: the posting, the team page, your school's alumni directory, people you have
met. Don't guess addresses.

```bash
careeros outreach contact "Name" --company "Example Company" --role "University Recruiter" --email "recruiter@example.com" --source "careers page"
```

Alumni: add `--connection "We both studied at <school>"`. Without it, no alumni email goes out.

## 4. Rehearse, then run

```bash
careeros autopilot run --dry-run
```

The dry run finds, scores and prepares everything, then opens each form and works out
every answer. It fills nothing, submits nothing and sends nothing. Then:

```bash
careeros answers pending
```

```bash
careeros answers set 12 "No"
```

Each question you answer is reused on every later form that asks it. Answers must match
one of the form's options (the pending list shows them).

When you're ready:

```bash
careeros autopilot run
```

For each shortlisted job, autopilot does the following:
1. Prepares the package.
2. Opens the form and fills it, saving a screenshot.
3. Submits **only if** all of these hold:
   - the truth check found 0 unsupported statements;
   - eligibility is `eligible`;
   - every required question has your answer;
   - no `[[...]]` marker would be sent;
   - the posting doesn't ask applicants not to use automated tools;
   - the daily and per-company caps allow it;
   - no CAPTCHA challenge is showing.

   It counts as submitted only when the page confirms. Otherwise the filled form stays
   open for you to finish, or it is listed under **Needs you**.
4. After a submission, emails one contact at that company (the first they haven't been
   contacted about), attaching your resume.
5. Reads your inbox for replies and bounces, and sends at most one follow-up after
   `search.follow_up_days`, in the same thread.

Run it once a day by hand, or schedule it. For example, with cron at 09:10 each weekday:

```bash
crontab -e
```

```
10 9 * * 1-5 cd /path/to/CareerOS && CAREEROS_DATASET_KIND=personal CAREEROS_SMTP_PASSWORD=... .venv/bin/careeros autopilot run >> ~/careeros-data/autopilot.log 2>&1
```

A scheduled run has no one watching, so set `headless: true`. CAPTCHA challenges then
stop for you instead of waiting.

## 5. Stay in control

```bash
careeros autopilot status
```

```bash
careeros autopilot pause
```

```bash
careeros apps attempts
```

```bash
careeros apps report --html
```

- **One application by hand, in a browser:** `careeros apply <application id>`. It fills
  the form and you press submit. Add `--mode check` for a dry run.
- **Company-specific motivation:** `careeros apps why <application id> "..."`, then
  `careeros prepare <job id>` again.
- **Outcomes CareerOS can't see** (interviews, offers): `careeros apps status <id> interview`.

## Limits worth knowing

- Every application board uses CAPTCHAs. Most are invisible, but when one shows a
  challenge, you solve it (visible browser) or the application waits for you.
- Essay questions ("show us something you've built") are answered by you, once each, via
  `careeros answers`. A real AI writer (M10) needs your written OK: provider, monthly
  budget cap and expiry date.
- Caps by default: 10 submissions a day, 2 applications per company per 30 days, 5 emails
  a day. Quality beats volume. Personalized notes to one person per team work best.
