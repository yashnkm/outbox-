# Outbox: LinkedIn job postings collector

Collects every LinkedIn job posting from a list of companies (Synchrony, Capital One, Morgan Stanley,
RBC, Wells Fargo, Goldman Sachs, Citi, Navy Federal, LPL, Vanguard, Fidelity, MUFG, ...) into one
searchable list and CSV. It only **reads** postings: it never applies, messages or clicks Apply.

## How it works

- A Chrome window logged in to your LinkedIn account opens LinkedIn's job search with the
  **exact company filter** (`f_C=<company id>`), newest first, plus your location, date and keyword filters.
- It reads each results page (25 postings), moves to the next page, then the next company.
- Postings go into `data/postings.db`. A posting seen for the first time is marked **new**.
- Each run writes `data/postings.csv` (everything) and `data/new-YYYY-MM-DD.csv` (new today).
- Optional: open each new posting to also save its description, applicant count and salary/level chips.

LinkedIn's logged-out job search refuses automated requests ("429 too many requests"), which is why
this uses a logged-in browser.

## Start

```powershell
pip install -r requirements.txt
python -m linkedin_bot ui        # control panel at http://127.0.0.1:8765
```

1. **Log in to LinkedIn** (once; the session is saved in `.browser_profile/`, so keep that folder private).
2. Click **Collect** on one company first. The first time, it finds the company's LinkedIn page and ID.
   Check the *LinkedIn page* column shows the right company.
3. **Collect all companies.** Tick *Everything currently posted* for the first full pull; after that the
   default (posted in the last 24 hours) picks up new postings each day.
4. **Postings:** search, filter by company / new today / workplace, read descriptions, download CSV.

## Limits worth knowing

- LinkedIn shows at most about **1,000 results per search** (40 pages). Big employers like Capital One or
  Wells Fargo can have more. Add keywords or several locations in Settings to split the search.
- Pages-per-search (default 10 = 250 postings) caps each search; the Collect page tells you when a
  company hit it.
- Automated browsing is against LinkedIn's User Agreement. The collector pauses between pages and
  companies and **stops at any security check**. Don't shorten the pauses or run it many times a day.
- LinkedIn changes its page markup now and then. If a run finds 0 postings for every company, the CSS
  selectors in `linkedin_bot/collector.py` need updating.

## Command line

```powershell
python -m linkedin_bot login
python -m linkedin_bot resolve                     # find all companies' LinkedIn pages and IDs
python -m linkedin_bot collect                     # all companies, posted within your window
python -m linkedin_bot collect --company "Citi" --all-time --details
python -m linkedin_bot stats
```

Daily schedule: see `scripts/run_daily.ps1`.
