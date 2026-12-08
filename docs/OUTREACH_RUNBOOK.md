# Outreach runbook: from your profile to sent applications

CareerOS prepares; **you** review, submit and send. It never submits an application,
sends an email, looks people up, or scrapes LinkedIn or Indeed. Everything below costs $0.

## 0. Where your data lives (read once)

Your profile, postings, drafts and tracking live in a database and folder **outside any
git repository**, on the machine where you run CareerOS. Use a personal dataset, which is
kept separate from the synthetic demo data:

```bash
export CAREEROS_DATASET_KIND=personal
```

Optionally choose the folder (it must be outside any git repository):

```bash
export CAREEROS_DATA_DIR="$HOME/careeros-data"
```

```bash
careeros init
```

> In a cloud dev session the disk is temporary. For real use, run CareerOS on your own
> computer, or take a backup (`careeros backup --to <path outside the repo>`) and keep it
> yourself. Never commit your profile, drafts or database.

## 1. Your profile (once; re-import whenever it changes)

```bash
careeros profile template ~/careeros/profile.yaml
```

Fill it in. Rules that keep your drafts honest:

- One bullet = one fact. Drafts can only say what your bullets say, so write every number
  and technology you want used *in a bullet*.
- `work_authorization`: list only what is true for you. Any country you leave out stays
  **unknown**, and every job there will ask you to confirm instead of guessing.
- `writing_samples`: one or two plain-text files of your own writing (a short essay or
  email). They are used to tell you when a draft does not sound like you.

```bash
careeros profile validate ~/careeros/profile.yaml
```

```bash
careeros profile import ~/careeros/profile.yaml
```

```bash
careeros profile show
```

## 2. Add postings

Live fetching from job boards is off until its review is finished (ADR 0009). Add
postings you find yourself (company career pages, your school's job board, or the
Greenhouse, Lever and Ashby boards that companies link to). Paste the posting text into a
file, then:

```bash
careeros jobs add --company "Company" --title "Machine Learning Intern" --description-file posting.txt --url "https://..." --location "Toronto, ON" --deadline 2027-01-31
```

Or put several in one YAML file (a list of `company`, `title`, `description`, `url`,
`location`, `deadline`) and import it:

```bash
careeros jobs import postings.yaml
```

Non-internship roles and locations outside your target countries are filtered out
(`--keep-filtered` keeps them).

## 3. Shortlist and prepare

```bash
careeros shortlist
```

Each line shows the score, why it matched, and eligibility. **`needs_user_confirmation`**
means a rule needs something you have not stated (usually work authorization for that
country); add it to your profile and re-import, or decide yourself.

Prepare the top jobs (or one at a time with `careeros prepare <job id>`):

```bash
careeros pipeline --top 5
```

Each package is a folder in your data directory, `packages/<id>-<company>-<title>/`:

| File | What to do |
|---|---|
| `checklist.md` | **Start here**: apply link, deadline, eligibility, checks, what to fill |
| `resume.md` | Your bullets, most relevant first. Copy into your resume template |
| `cover_letter.md` | Replace the `[[PERSONALIZE ...]]` marker with *your* reason |
| `answers.md` | Common application questions; `[[CONFIRM ...]]` = you must answer |
| `outreach/*.md` | Recruiter, hiring-manager and alumni email drafts |
| `sources.md` | Which of your facts each statement came from |

A package is `ready_for_review` only if the truthfulness check found **zero** statements
that are not backed by your facts or the posting. `[[...]]` markers are things only you
can write. CareerOS does not invent motivation, names or relationships.

## 4. Optional: polish with an AI assistant you already use ($0)

```bash
careeros bridge export <application id> --purpose cover_letter
```

Paste the prompt file into the assistant, save its reply to a file, then:

```bash
careeros bridge import <exchange id> reply.md
```

The reply is accepted only if it adds nothing unsupported (no new employers, numbers,
skills or achievements) and keeps every `[[...]]` marker for you. Otherwise it is rejected
with the reasons, and your draft is unchanged. Outreach drafts work the same way
(`--purpose outreach --outreach <id>`).

## 5. Find the right person (you, not CareerOS)

Good sources: the team or company page, the posting itself, your school's alumni
directory or career centre, people you have met at events. Do not guess email addresses.
Record who you found:

```bash
careeros outreach contact "Name" --company "Company" --role "Recruiter" --email "recruiter@example.com" --source "company careers page"
```

## 6. Submit and send, then record it

1. Fill every `[[...]]` marker in your own words and read each document once more.
2. Submit the application yourself at the link in `checklist.md`.
3. Send the email yourself from your own mail account (`careeros outreach show <id>`
   prints it). Keep it short; one message per person.
4. Record what you did:

```bash
careeros apps status <application id> submitted
```

```bash
careeros outreach sent <outreach id> --contact <contact id>
```

## 7. Follow up and track

```bash
careeros outreach due --draft
```

This lists messages with no reply after 7 days (configurable: `search.follow_up_days`) and
drafts one polite follow-up each. Send at most one follow-up. Record outcomes:

```bash
careeros outreach outcome <outreach id> replied
```

```bash
careeros apps status <application id> interview
```

```bash
careeros apps report --html
```

The report shows response rates, deadlines in the next 14 days, and follow-ups due.

## Etiquette and limits (worth keeping)

- Personalize every message; a generic note to many people at one company does harm.
- No more than one person per team at a time; wait for a reply or a week before the next.
- Respect "no": mark it `closed` and move on.
- Never claim anything that is not in your profile. CareerOS will flag it, but you are the
  final check.
