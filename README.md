# LinkedIn Easy Apply bot — target companies

Searches LinkedIn every day for your keywords at a list of companies (Capital One, Synchrony, ...),
applies automatically to **Easy Apply** jobs, and logs "apply on company website" jobs as
`external` for the Workday part later.

## Easiest: the control panel

```powershell
pip install -r requirements.txt
python -m playwright install chromium   # only needed if Google Chrome isn't installed
python -m linkedin_bot ui                # opens http://127.0.0.1:8765
```

Everything below can be done from there:

- **Run:** start or stop a run (tick *Dry run* the first time), log in to LinkedIn, and watch the live log.
- **Jobs:** every job the bot looked at, with search and a status filter. *Company site* jobs are the ones to apply to on the bank's own careers page. Download them as CSV.
- **Questions:** questions the bot couldn't answer. Pick or type the answer once and it's used from then on.
- **Settings:** keywords, locations, companies, filters, limits, resume upload.
- **Your answers:** your profile, years per skill, and question rules.

The panel only listens on your own computer (127.0.0.1). Saving keeps the comments in your YAML files.

## Command line (same features)

```powershell
pip install -r requirements.txt
python -m linkedin_bot init      # creates config/config.yaml and config/answers.yaml
```

1. Edit **config/config.yaml**: keywords, locations, companies, filters, limits.
2. Edit **config/answers.yaml**: your profile, years per skill, and answers to common questions.
   Blank answers are never guessed: the bot skips that job and logs the question instead.
3. Put your resume at **resume/resume.pdf**. It's uploaded only if LinkedIn has no resume selected.
4. `python -m linkedin_bot login`: log in yourself in the window that opens. The session is saved
   in `.browser_profile/`, so keep that folder private.

## Daily use

```powershell
python -m linkedin_bot run --dry-run --max 3   # FIRST: fills forms, never submits
python -m linkedin_bot run                     # real run
python -m linkedin_bot stats
python -m linkedin_bot export                  # data/jobs.csv, data/unanswered.csv
```

Automate with Windows Task Scheduler (see the top of `scripts/run_daily.ps1`).

## The improvement loop

1. A run hits a question it can't answer, so it discards that application and logs the question.
2. Open `data/unanswered.csv`, add a rule to `config/answers.yaml` (or a skill to `skills_experience`).
3. The next run retries those jobs. Skipped and dry-run jobs are retried; applied, external and filtered jobs are not.

Set `apply.on_unknown_question: pause` to answer unknown questions live in the browser instead.

## Job statuses

| status | meaning |
|---|---|
| applied | submitted |
| dry_run | filled to the Submit step, not submitted |
| external | job uses "Apply on company website" (most big banks), so it's in jobs.csv for you or the Workday bot |
| skipped_unknown | a question had no answer, so it was discarded and logged in unanswered.csv |
| skipped_filter | title or description filter |
| already_applied / closed | nothing to do |
| error | page or form problem, so it's retried next run |

## Safety and limits

- Automating LinkedIn goes against its User Agreement and can get your account restricted.
  Keep the daily cap low (default 40/day, 20/run) and keep the random delays.
- If LinkedIn shows a CAPTCHA or security check, the bot **stops**. Solve it yourself and wait before
  running again. The bot does not try to bypass checks.
- LinkedIn changes its page markup from time to time. If a run finds 0 jobs or no buttons, the CSS
  selectors in `linkedin_bot/search.py` and `linkedin_bot/easy_apply.py` need updating.

## Layout

```
linkedin_bot/
  __main__.py    CLI and the run loop
  search.py      search URLs, job cards, job page, Easy Apply vs external
  easy_apply.py  walks the Easy Apply window step by step
  answers.py     matches questions to config/answers.yaml
  storage.py     SQLite (data/jobs.db), CSV export
  browser.py     persistent Chrome session, login / security-check detection
config/          *.example.yaml templates
scripts/         run_daily.ps1 for Task Scheduler
```
