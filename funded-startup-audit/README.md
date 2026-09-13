# Funded-startup stack audit

Builds a prospect list of startups **funded in the last 12 months (any stage)** and
audits each one's marketing stack, so an agency can walk into the call already knowing
where the gaps are.

Every row answers four questions:

1. **Media buying** — which ad platforms, and are ads *actually live right now*
2. **Analytics** — which analytics service is installed
3. **SEO** — are they doing it (`Yes` / `Basic only` / `No`)
4. **CRO** — are they doing it (`Yes` / `Partial` / `No`)

Ranked **gap-first**: a company visibly spending on ads with no CRO layer and weak SEO
sits at the top. A fully-equipped company ranks low even with a huge round — it already
has an agency. A company with no detectable ad spend also ranks low — there is no budget
to redirect yet.

**Total tooling cost: zero.** No Crunchbase, Tracxn, BuiltWith, Wappalyzer API or
SEMrush. Only public RSS/HTML, public ad libraries, and local Chrome.

> **Data → [`funded-startup-audit/`](https://github.com/replyre/Scraped-data/tree/main/funded-startup-audit)**
> in the private data repo. Column dictionary and per-run caveats live there.

---

## Install

```bat
py -3 -m pip install -r requirements.txt
py -3 -m playwright install chromium
```

Stages 4 and 5 drive a real Chrome via Playwright and need a display — this is not a
headless-server pipeline.

## Run

```bat
run_all.bat 5      :: smoke test — 5 companies end to end, ~10 minutes
run_all.bat        :: full run — hours, resumable
```

Any stage also runs alone, and each takes `--limit N`:

```bat
py -3 funding_discovery.py --limit 200
py -3 funding_discovery.py --source entrackr    :: slow opt-in depth pass
py -3 extract_companies.py
py -3 resolve_sites.py --no-browser             :: domain guessing only, fast
py -3 audit_stack.py --only <brand>             :: ground-truth one site
py -3 ad_libraries.py --only <brand>
py -3 score_and_export.py --geo IN              :: India-only report
```

**Everything is resumable.** Each stage writes and `fsync`s one row at a time and reads
its own output on startup to skip finished work. Ctrl+C, a crash, or a captcha wall never
loses progress — run the same command again.

## The 6 stages

| # | Script | Reads | Writes | What it does |
|---|--------|-------|--------|--------------|
| 1 | `funding_discovery.py` | — | `funding_raw.csv` | Google News RSS (round-term x verb x geo matrix, `when:365d`) plus Inc42 / VCCircle / YourStory listings. Optional Entrackr per-day sitemap depth pass. |
| 2 | `extract_companies.py` | `funding_raw.csv` | `companies.csv` | Rules/regex parse of headlines into company, round, amount (USD + INR), investors, geo. Drops roundups, M&A, IPOs, VC fund raises, "in talks to raise". |
| 3 | `resolve_sites.py` | `companies.csv` | `companies_sites.csv` | Finds the company's own site. |
| 4 | `audit_stack.py` | `companies_sites.csv` | `stack_audit.csv` | **The core.** Real browser, records every network request, matches them against `signatures.py`. Plus `seo_audit.py` for the SEO verdict and an inline CRO verdict. |
| 5 | `ad_libraries.py` | `stack_audit.csv` | `ads_live.csv` | Confirms ads are live via Meta Ad Library and Google Ads Transparency Center (plus LinkedIn, blocked — see below). |
| 6 | `score_and_export.py` | `stack_audit.csv` + `ads_live.csv` | `FUNDED_STARTUPS_AUDIT.csv` / `.xlsx` | Gap score, tier, and an auto-written `pitch_angle` per row. |

Support modules: `store.py` (incremental CSV + resume), `http_utils.py` (keyless GETs),
`signatures.py` (~140 tech patterns), `browser_utils.py` (hardened Playwright + captcha
pause).

## The deliverable appends — it is safe for a sales team to write in

Stage 6's output is **one row per company**, and it **appends only**. Re-running never
reorders, rewrites or wipes what is already in the file. New companies are added at the
bottom; existing rows are not even read back, so their bytes are untouched.

So the sales team can add their own columns (`sales_status`, `sales_notes`, whatever) and
type into them, and every future run preserves them.

Two consequences:

- **New rows append in audit order, not ranked order.** Sort by `tier` or `gap_score` in
  Excel to see the best leads first — the file is not pre-sorted, by design.
- If the team adds columns, appended rows are written against the header **that is in the
  file**, so new columns come out blank (correct) and nothing shifts. If an audit column
  is missing from their header it is skipped, and Stage 6 says so in its output.

`py -3 score_and_export.py --rebuild` forces a full rewrite, sorted best-first. **It
discards anything the team typed in.** Only use it on a fresh file, or when you
deliberately want a clean re-rank.

## Things learned the hard way (do not "fix" these back)

- **Playwright is not optional for Stage 4.** GA4, Meta Pixel, VWO and Hotjar are injected
  at runtime by GTM. A `requests.get()` sees only the GTM snippet, so a company spending
  lakhs a month reads as "no ads, no CRO". The evidence blob is the **network request
  log**, not the HTML.
- **Accept the cookie banner and wait.** Consent-gated tags never fire otherwise.
- **Scraping search engines no longer works.** DuckDuckGo's HTML endpoint and Bing both
  return a challenge page to scripted GETs (verified: 0 extractable results). Stage 3
  therefore guesses `<brand>.<tld>` and *verifies* the hit against the page's own title or
  `og:site_name` — this resolved 9 of 14 test companies where search resolved 2.
  Real-browser Bing is the fallback.
- **The Meta Ad Library renders in Hindi** under the `en-IN` locale. English-only matching
  reported "No ads" for large brands that run ads constantly. Detection matches both
  languages — keep it that way.
- **The captcha detector must read visible text, not HTML.** Meta's and LinkedIn's JS
  bundles contain the string "recaptcha" on every page load, which made a naive
  `pause_if_captcha` stall on perfectly working pages. `browser_utils.py` checks
  `inner_text` with stricter phrases.
- **Word boundaries on both sides of the raise-verb regex.** Without them `bags?` matched
  inside a brand name, so "Multibagg AI raises ..." parsed as company "Multi".
- **Publisher listing URLs carry no date**, so `funded_date` came out blank on exactly the
  rows that get filtered by date. Stage 2 recovers it from the article's
  `article:published_time` or JSON-LD `datePublished`.

## Ground-truth check (run this before trusting a bulk run)

Pick a few large consumer brands you know spend heavily and audit them by hand:

```bat
py -3 audit_stack.py --only <brand>
```

A healthy run reports roughly 6-10 ad platforms and 4-6 analytics tools for a big D2C
brand. If it reports one or two, the consent-accept or wait logic has broken — fix that
before auditing hundreds of companies.

## Honest limits — read before quoting any of this on a call

- **Ad spend amounts are not obtainable free, anywhere.** The report gives platform
  presence and bucketed live-ad counts (`1-5`, `6-20`, `20+`), never budget. Spend still
  has to be asked on the call.
- **LinkedIn Ad Library blocks anonymous search** — it returns "Failed to load" for every
  query. The column honestly reports `blocked (anon search unavailable)` rather than a
  false "No". Use the **LinkedIn Insight Tag** from Stage 4's pixel detection as the B2B
  proxy instead.
- **Meta Ad Library search is by keyword, not verified advertiser.** A generic brand name
  can match a different advertiser entirely. Open the `ad_evidence_urls` and confirm
  before using a live-ad claim in a pitch.
- **Stage 3 can resolve the wrong company** for generic names, even when verified —
  `resolve_status` ships in the export; treat `unverified_guess` as unconfirmed.
- **SEO and CRO verdicts are heuristics, not ground truth.** Off-site SEO (PR/backlinks)
  or server-side A/B testing both read as "No". Every verdict ships with `seo_evidence` /
  `cro_evidence` so it can be checked in seconds.
- **Server-side GTM under-reports.** Mitigated by consent-accept and wait, not solved.
- **Funding data is news-derived.** Many rounds are "undisclosed"; a company that raised
  twice in the window needs a manual merge. There is no free Crunchbase-grade canonical
  company ID.
- **Throughput:** roughly 30-60 s/company for Stage 4 and 60-90 s for Stage 5. A
  500-company audit is about 6-10 hours, unattended and resumable.

## Output files — never committed here

`funding_raw.csv`, `companies.csv`, `companies_sites.csv`, `stack_audit.csv`,
`ads_live.csv`, `FUNDED_STARTUPS_AUDIT.csv` / `.xlsx`, `run_*.log` and `browser_profile/`
are all produced by a run. The root `.gitignore` blocks them; they belong in the private
data repo.
