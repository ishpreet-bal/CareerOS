# Resume and cover-letter playbook: research notes

The rules in `src/careeros/documents/playbook.py` (`RESUME_RULES`, `LETTER_RULES`) come from
this page. They are given verbatim to the drafting model on every request, and every draft is
graded against them (`grade_bullets`, `grade_letter`); a failing draft goes back to the model
with the specific problems. `careeros apply audit` re-grades every stored package, so a
regression shows up across all applications at once. Companion to
[writing-and-screening.md](writing-and-screening.md) (human vs. AI writing, ATS keywords).

## A note on LinkedIn

LinkedIn could not be browsed from here (sign-in wall, and its terms forbid scraping). The
findings below come instead from published analyses of resumes that got interviews at
large tech companies, university and IEEE career-office guides, recruiter surveys, and
resume/letter guides for software, embedded and AI-engineering internships.

## What resumes that land interviews have in common

| Finding | Source(s) | Rule it became |
|---|---|---|
| One page at internship stage; single column; standard section names; no tables/graphics in the body (ATS parses them badly). Jake's template meets all of these. | dev.to 200 FAANG resumes; Extern SWE-intern profile analysis; ATS guides | Jake's template, one page enforced (`fit_one_page`) |
| Bullets follow "did X, measured by Y, by doing Z" (the Google XYZ formula): action verb + what + how/tools + result. | Inc./Laszlo Bock (Google); techinterview.org on quantifying impact; Enhancv intern examples | R1 action verb + what + tools + result |
| Numbers help, but invented or inflated numbers are the fastest way to fail an interview. Scope words ("production", "plant-wide") are an honest substitute. | techinterview.org; r/EngineeringResumes-style wiki guidance; IEEE technical resume guide | R2 numbers only from facts |
| Recruiters skim; bullets of one or two full lines read best, and a line ending in one or two words wastes space and looks unfinished. | dev.to FAANG analysis; university guides (UIC, UNL) | R3 1-2 lines, hanging-line check in the PDF |
| Ownership ("built end to end", "primary developer") reads stronger than a slice of a team effort. Lead with the most relevant bullet per entry. | Extern profile analysis; mentorcruise | R4 lead with best match |
| ATS ranking is mostly exact-term match against the posting; mirror its wording only for skills you have. Soft-skill adjectives carry no weight. | resumegeni, resumeoptimizerpro, jobloo ATS guides | R5 mirror terms, no adjectives |
| AI-engineer intern resumes that do well show shipped LLM features (APIs, tool use, retrieval, evaluation, guardrails), not just course projects. | huntr, careery, resumegeni LLM-engineer guide, beamjobs | Pockit/Vigil lead AI postings |
| Repeated opening verbs ("Developed... Developed...") look templated. | university bullet guides | R6 vary verbs per entry |

## What makes a cover letter work

| Finding | Source(s) | Rule it became |
|---|---|---|
| Length: recruiter surveys split between half a page and a full page; guides converge on 250-400 words for general roles and a full page (about 350-450 words) when there are real projects to tell. You asked for a full page. | Zety recruiter survey; resume.io; quillbot; coverlettercopilot | L1 330-470 words, one page (PDF checked) |
| Open with the role and company and who you are; drop "I am writing to express my interest". | cake.me engineering-internship guide; Extern examples; UBC Science Co-op | L2 opening |
| The body is one or two concrete stories (what you built, how, one specific detail) tied to what the posting asks for. Generic praise of the company adds nothing. | Extern; fonzi engineering examples; engineernow | L3 two stories in the posting's terms |
| Recruiters now spot AI-written letters by stock phrases, even rhythm and no specifics. Specific details and varied sentence length are the tell of a real person. | applygoat red-flags list; paper-checker 2026; dev.to detector testing | L4 own voice paragraph, mixed sentences, H1-H7 checks |
| Close with availability (which terms) and a plain request to talk. | UBC Science Co-op; cake.me | L5 availability + close |
| Name the employer more than once; it is the simplest sign the letter was written for them. | Extern; bestresumehelp | L6 employer named 2+ times |

## How it is enforced

- `grade_bullets`: weak openers, missing action verb, more than about two lines, under 60% of
  bullets naming a tool or a number, repeated opening verb within an entry.
- `grade_letter`: 330-470 words (short letters fail outright), 4+ substantial paragraphs,
  employer named twice, at least one of the posting's own terms, 3+ concrete details, no more
  than 45% of sentences starting with "I", availability stated.
- Both run inside the model workers (a failing draft is rejected with the reasons) and in
  every package report; `careeros apply audit` lists any package that needs work.

## Sources

- https://dev.to/mihaig04/i-looked-at-200-faang-resumes-that-actually-got-interviews-heres-what-i-found-1cg9
- https://www.extern.com/post/swe-intern-profile-analysis
- https://www.extern.com/post/2026-software-engineer-internships-faang-plus-links-resume-templates
- https://www.extern.com/post/internship-cover-letter-examples-by-industry
- https://www.techinterview.org/post/3233474602/software-engineer-resume-guide/
- https://www.techinterview.org/post/3233474604/quantifying-impact-engineering-resume/
- https://enhancv.com/resume-examples/software-engineer-intern/
- https://qz.com/201088/google-just-revealed-the-incredibly-simple-formula-for-killer-resumes
- https://r5.ieee.org/pikespeak/wp-content/uploads/sites/72/sites/72/2025/09/Technical-Resume-Guide.pdf
- https://ecc.uic.edu/career-tools/resume/
- https://careers.unl.edu/job-internship-guide/chapter-1-resumes-references-cover-letters/resume-bullet-statements/
- https://mentorcruise.com/blog/why-your-software-engineering-resume-is-getting-ghosted-and-how-to-hack-the-process-e/
- https://huntr.co/resume-examples/ai-engineer
- https://careery.pro/blog/ai-careers/ai-engineer-resume-guide
- https://resumegeni.com/blog/llm-engineer-generative-ai-resume-guide
- https://resumegeni.com/blog/ats-keywords-how-to-find-and-use-them-correctly
- https://beamjobs.com/resumes/ai-engineer-resume-examples
- https://resumeoptimizerpro.com/blog/how-ats-systems-rank-resumes
- https://jobloo.co/blog/how-ats-systems-read-your-resume/
- https://zety.com/blog/recruiting-preferences
- https://resume.io/blog/cover-letter-length
- https://quillbot.com/blog/job-applications/cover-letter-length/
- https://coverlettercopilot.ai/blog/how-many-words-should-a-cover-letter-be
- https://www.cake.me/resources/engineering-internship-cover-letter?locale=en
- https://sciencecoop.ubc.ca/effective-cover-letters
- https://fonzi.ai/blog/engineering-cover-letter-examples
- https://engineernow.org/post/engineering-cover-letter-examples-complete/99
- https://bestresumehelp.com/article/Engineering-Internship-Cover-Letter.php
- https://applygoat.com/blogs/ai-cover-letter-red-flags-recruiters-spot-in-seconds-2026-tell-list
- https://hub.paper-checker.com/blog/ai-detection-resume-cover-letter-employers-2026/
- https://dev.to/aukedh/what-i-learned-testing-ai-text-detectors-in-2026-they-still-get-it-wrong-171c
