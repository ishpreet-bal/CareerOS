# Writing and screening: what CareerOS does and why (research, 2026-12-02)

Question: when CareerOS tailors a resume and cover letter for each posting, what gets an
application past **automated screening** (ATS keyword filters, recruiter search) and past
**human readers who are tired of generic AI text** - without inventing anything?

## 1. Two different "screens"

| Screen | What it does | What works |
|---|---|---|
| **ATS** (Workday, Greenhouse, Lever, iCIMS, ...) | Parses the resume into fields, then matches or lets recruiters search terms from the posting. Systems differ (exact, stemmed or semantic matching; Greenhouse leans on human scorecards) and vendor claims conflict. | A single-column, text-based PDF that parses cleanly; the posting's own words for skills you really have, in the skills line *and* in bullets that prove them. Stuffing terms does not help semantic matchers and fails at interview. |
| **People (and some AI-text detectors)** | Recruiters skim; surveys report generic, inflated, AI-sounding letters as a red flag (about half of hiring managers in a 2026 survey), while AI help with drafting/proofreading is widely accepted. | Specific detail, the employer's name, a link from your real work to what the posting asks for, your own voice. |

**AI-text detectors are unreliable.** Detectors disagree, miss modern model output, and
misfire on plain or formal human writing: Stanford researchers found detectors labelled
61% of non-native speakers' TOEFL essays as AI-written. No tool can guarantee a "pass".
CareerOS therefore does not chase a detector score; it removes the patterns readers and
detectors associate with generated text and keeps every claim true and specific.

## 2. What distinguishes generated text (and what CareerOS checks)

`src/careeros/quality/human_style.py`, rules H1-H7:

* **H1 vocabulary that surged with LLMs** - word-frequency studies of 15M+ PubMed
  abstracts found large "excess" use after ChatGPT of words such as *delves* (28x),
  *showcasing* (10x), *underscores* (11x) (Kobak et al., Science Advances 2025). Wikipedia's
  "Signs of AI writing" adds puffery: *stands as a testament*, *plays a vital/pivotal
  role*, *tapestry*, *seamless*. CareerOS flags these and the job-application equivalents
  (*leverage*, *synergy*, *spearheaded*, *cutting-edge*).
* **H2 stock application phrases** - "I am writing to express my interest", "passionate
  about", "fast-paced environment", "proven track record", "perfect fit".
* **H3 formulaic constructions** - "not only ... but also", "not just X, but Y", and
  reflexive lists of three.
* **H4 em dashes** - used formulaically by models; a comma, colon or full stop reads plainer.
* **H5 uniform rhythm** ("burstiness") - generated text tends to keep sentence length
  and structure uniform; human writing varies. (Measured as the coefficient of variation
  of sentence lengths; newer models narrow this gap, so it is a soft signal.)
* **H6 generic letters** - no employer name or nothing from the posting: the most common
  recruiter complaint ("a letter that could go to ten companies").
* **H7 not your voice** - stylometric distance from your own writing samples (M5).

H1, H2 and H6 fail a draft outright; the others lower its score (pass: 80/100 and no
blocking issue). A model-written draft that fails is sent back with the exact problems;
template drafts are built to pass.

## 3. Resumes for a computer-engineering internship

* **One page** at the internship stage (Rutgers CS, Penn State CS, McGill ECE).
* **Jake's Resume** (LaTeX, MIT; widely recommended by CS career offices): single column,
  standard section names, real text - what ATS parsers handle best. CareerOS renders it
  with `\pdfgentounicode=1` so the PDF text extracts cleanly, compiles it, and drops the
  least relevant bullets until it fits one page.
* **Bullets**: action + how + result, with a measure where one honestly exists (Google's
  "accomplished X as measured by Y by doing Z", Laszlo Bock). CareerOS never invents the
  measure: numbers must come from your facts (truthfulness rule T3).
* **Comp-eng specifics** (McMaster/UAlberta/McGill samples): name the tools and the
  hardware (e.g. *SystemVerilog on an FPGA*, *MSP432 in embedded C*), show both hardware
  and software where the role spans both, list co-op/term availability.
* **Order**: reverse-chronological experience; projects ranked by relevance to the posting;
  skills line ordered with the posting's terms first, only skills you can evidence.

## 4. Cover letters

Connect your real work to what this posting asks for; do not summarize the resume (UAlberta,
McGill). Name the employer, cite one or two concrete things you built, keep it short,
plain and in your voice, proofread. CareerOS's letters cite fact ids (truthfulness T1-T5)
and must pass the writing check.

## 5. Keywords (`src/careeros/documents/keywords.py`)

For every posting: terms = required + preferred skills + skills in the title. Each is
reported as *in the document*, *you have it but the document does not show it* (surfaced
by tailoring) or *not backed by your profile* (never claimed - a gap to know about, or a
reason to add a real fact to your profile if it is true).

## 6. Detector test (2026-12-02)

Three open-source detectors from Hugging Face, run locally (`careeros apply detect`),
scoring P(AI) for: the candidate's own portfolio writing (human baseline), CareerOS
template letters for four real postings, a typical AI-generated cover letter, and the same
letter rewritten to the rules above (same true facts).

| Text | chatgpt-detector-roberta (2023) | fakespot roberta | desklib v1.01 |
|---|---|---|---|
| Typical AI-generated letter | 0.01 | **1.00** | **1.00** |
| CareerOS template letters (4) | 0.00 | 0.00-0.05 | 0.02-0.22 |
| AI letter rewritten to the rules | 0.00 | 0.00 | 0.01 |
| Candidate's own writing (2 texts) | 0.00 | 0.00-0.03 | 0.00-**0.30** |

Takeaways: the rules in section 2 remove what current detectors key on (both modern
detectors went from 1.00 to about 0.01 on the rewrite); the 2023 detector misses modern
AI text entirely; and a human text scored 0.30 on one detector - detector output is a
noisy signal, not a verdict. Small sample: treat as a sanity check.

## Sources

* Kobak et al., *Delving into LLM-assisted writing in biomedical publications through
  excess vocabulary* - https://arxiv.org/abs/2406.07016 (Science Advances 2025)
* Wikipedia: Signs of AI writing (coverage) - https://techcrunch.com/2025/11/20/the-best-guide-to-spotting-ai-writing-comes-from-wikipedia/
* Liang et al. via Stanford HAI, *AI detectors biased against non-native English writers* - https://hai.stanford.edu/news/ai-detectors-biased-against-non-native-english-writers
* Detection accuracy - https://pmc.ncbi.nlm.nih.gov/articles/PMC12752165/ ; https://arxiv.org/pdf/2310.05030
* Recruiter views on AI applications (vendor/survey summaries; indicative) - https://www.forbes.com/sites/juliakorn/2026/08/18/perfect-resumes-now-a-red-flag-for-recruiters/ ; https://applygoat.com/blogs/ai-cover-letter-red-flags-recruiters-spot-in-seconds-2026-tell-list
* ATS behaviour (vendor blogs; conflicting) - https://atsverification.com/blog/how-ats-scoring-works/ ; https://jobloo.co/blog/ats-score-keyword-matching-explained/ ; https://github.com/sunnypatell/ats-screener
* Jake's Resume - https://www.overleaf.com/latex/templates/jakes-resume/syzfjbzwjncs ; one-page guidance: https://usacs.cs.rutgers.edu/resources/career/resume , https://cdarlington-dev.github.io/psu-cs-guide/resume.html
* XYZ formula (Laszlo Bock) - https://www.inc.com/bill-murphy-jr/google-recruiters-say-these-5-resume-tips-including-x-y-z-formula-will-improve-your-odds-of-getting-hired-at-google.html
* Comp-eng resumes and letters - https://www.eng.mcmaster.ca//app/uploads/2025/11/BEng-Computer-Eng-Resume-Sample-2025-2.pdf ; https://www.mcgill.ca/ece/undergrad/information/software-engineering-co-op/information-students/preparing-co-op/job-search-tips ; https://www.ualberta.ca/en/engineering/programs/co-op/student-resources/job-search/application-documents.html

Caveat: ATS and recruiter-survey sources are largely vendor content with conflicting
details; the design leans only on points where they agree (clean parsing, real keywords in
context, specificity).
