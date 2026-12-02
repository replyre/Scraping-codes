# Scraping codes

Scrapers, one folder each. Public repo — **code only, never data.**

Anything a scraper produces (CSVs, logs, run checkpoints, browser profiles) is
gitignored here and lives in the private data repo instead:

> **Data → [replyre/Scraped-data](https://github.com/replyre/Scraped-data)** *(private)*

Folder names match across the two repos, so `instagram-creators/` here maps to
`instagram-creators/` there.

---

## Scrapers

| Folder | What it collects | Data |
|---|---|---|
| [`instagram-creators/`](instagram-creators/) | Influencer-marketing research — builds a shortlist of creators who advertise a business email for brand collaborations, so a small team can pitch them directly instead of paying for an agency or a marketplace subscription. Built for the Rakhi Sathi campaign. | [`instagram-creators/`](https://github.com/replyre/Scraped-data/tree/main/instagram-creators) |
| [`funded-startup-audit/`](funded-startup-audit/) | Agency lead generation — finds startups funded in the last 12 months and audits each one's live ad platforms, analytics, SEO and CRO from a real browser, then ranks them gap-first so the biggest spend-with-no-conversion-layer prospects come out on top. | [`funded-startup-audit/`](https://github.com/replyre/Scraped-data/tree/main/funded-startup-audit) |
| [`doctor-leads/`](doctor-leads/) | Clinic lead generation — scrapes Google's local pack for doctors and clinics across a city's localities and specialties, merges duplicate listings across sources, and emits a sales-ready Excel sheet with dropdowns. No API key or billing. Built for the Innovgeist voice-agent pitch. | [`doctor-leads/`](https://github.com/replyre/Scraped-data/tree/main/doctor-leads) |
| [`us-public-schools/`](us-public-schools/) | US school directory: pages through the US Department of Education's NCES ELSI table for every public school, fetches each school's NCES detail page (district, address, phone, type, charter, grades, website), and upserts it into MongoDB. Node.js, public government data, no API key. | [`us-public-schools/`](https://github.com/replyre/Scraped-data/tree/main/us-public-schools) |
| [`gujarat-leads/`](gujarat-leads/) | Website-sale lead generation — scrapes Google Maps (plus JustDial and Google local results) for small businesses across a city × category grid in Gujarat → Rajasthan → UP/Uttarakhand → Delhi NCR, scores each on how weak its online presence is, and writes a best-first call sheet. Resumable; tracks coverage per city and category. | [`gujarat-leads/`](https://github.com/replyre/Scraped-data/tree/main/gujarat-leads) |
| [`college-contacts/`](college-contacts/) | Higher-education outreach — given a list of Indian colleges, finds each one's official site without a search engine, then pulls the IQAC coordinator, principal/director, deans and HODs out of the site and the AICTE mandatory-disclosure and NAAC AQAR/SSR PDFs the college is required to publish. Never guesses an address, checks every name against its mailbox, MX-checks every domain, and keeps the source URL on every row. | [`college-contacts/`](https://github.com/replyre/Scraped-data/tree/main/college-contacts) |

---

## Adding a scraper

One self-contained folder per target. Keep the shape consistent:

```
<target-name>/
├── README.md          what it collects, how to run it, how it works, known traps
├── requirements.txt
├── <stage scripts>    e.g. discover.py, enrich.py
└── debug/             one-off diagnostics worth keeping
```

Rules that keep this repo safe to leave public:

1. **No output files.** No CSV, JSON results, logs, or checkpoints — the root
   `.gitignore` blocks them, do not force-add past it.
2. **No browser profiles.** They contain live session cookies. `browser_profile/`
   is ignored; never commit one under another name either.
3. **No real scraped values in docstrings or READMEs.** Example snippets get
   `example.com` addresses and placeholder handles — a real creator's email in a
   code comment is still a public leak.
4. **No credentials.** Log in interactively into a local profile (see
   `instagram-creators/login.py` for the pattern); never store a password or token.

Push the corresponding dataset to the private repo under the same folder name, and
link the two READMEs to each other.

---

## Responsible use

These scrapers are shared for learning and for building your own lead-gen tooling.
If you run them, you are responsible for how:

- **Respect each site's terms of service and `robots.txt`.** Some targets (Google
  Maps, JustDial, Instagram) restrict automated access. Check before you run, and
  prefer an official API where one exists.
- **Go slow.** Keep the built-in delays, run small batches, and never hammer a site.
- **Only collect public business information,** and handle it under the data
  protection rules that apply to you (e.g. India's DPDP Act, GDPR).
- **Contact people responsibly.** Honour opt-outs and DND/anti-spam rules when you
  reach out to anyone found this way.

No warranty: see [LICENSE](LICENSE).

## More coming

New scrapers get added as they're built, one folder each. Ideas or requests?
Open an issue.

## License

[MIT](LICENSE) © 2026 Rahul Gupta
