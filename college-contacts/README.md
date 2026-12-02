# College Contact Harvester

Give it a list of Indian colleges (name, city, optionally the website). It returns the
**people who run them**: IQAC coordinator, principal or director, deans and heads of
department. You get each person's name and their official email and phone wherever the
college published them. Every contact comes with the exact page or PDF it was found on.

It's built for anyone who sells to, partners with or researches higher-education
institutions: ed-tech and accreditation-software sales, campus hiring and placement
partnerships, event and workshop outreach, and academic surveys. No API key, no paid
database, no search engine needed for the common case.

Datasets this produced live in the private data repo, under the matching folder name:
**[`college-contacts/`](https://github.com/replyre/Scraped-data/tree/main/college-contacts)**.
Nothing scraped is published here.

## What it brings to the table

**1. It reads the documents colleges are required to publish, not just their web pages.**
Most private colleges don't list individual staff emails on their sites. But the
regulators make them publish documents that do:

| Source | Hosted on | What it usually contains |
|---|---|---|
| **AICTE Mandatory Disclosure** (PDF) | the college's own site, legally required | Principal / Director named, with official email and phone |
| **NAAC AQAR / SSR** (PDF) | the college's IQAC page | IQAC Coordinator named, with email and mobile (a mandatory field) |
| **Website**: IQAC, administration, leadership, department and contact pages | the college's own site | Heads of department, role mailboxes like `hod.cse@`, landlines |

The harvester crawls the site priority-first, finds those PDFs, downloads them and
extracts the contact blocks. That's where the highest-value contacts turn up.

**2. It finds the official website without a search engine.**
Search engines rate-limit after a handful of queries. Instead, the harvester generates
likely domains from the college's abbreviation and name (`abc.ac.in`, `abccity.edu.in`…),
checks which ones exist, then **confirms the homepage really is that college**: it must
mention the city and at least half the words of the college's own name. That stops a
short acronym from resolving to an unrelated organisation or a sister institution.
Search is only a fallback, and aggregator sites (Shiksha, Collegedunia and similar)
are never accepted as the official site.

**3. It refuses to guess.**
- **No email addresses are invented.** A row exists only if the address was actually
  published somewhere.
- **No name is attached to an address that contradicts it.** If a mailbox is clearly
  personal (`a.kumar@`), the name next to it on the page is kept only if it matches the
  address, and swapped for the right one if another person at the same college matches
  better. Addressing someone by the wrong name is worse than not naming them.
- **Names on shared mailboxes are flagged.** When a name sits next to a desk mailbox
  like `director@`, it's marked *verify*: it came from the page, not from the address.
- **Every domain is MX-checked**, so you know before sending whether mail will bounce.

**4. Nothing silently disappears.**
Dead domains, free-webmail addresses found inside PDFs (usually students or applicants),
and people named with no email published are all kept in the output with a status and
a reason. You can audit every decision.

**5. It handles the realities of college websites.**
- Pages that load their content with JavaScript are re-fetched through headless Chromium.
- Hosts that block plain HTTP clients are detected and switched to the browser.
- Broken TLS certificates are retried without verification.
- Sites whose mail and faculty pages live on a second, older domain are followed onto it.
- Obfuscated addresses like `name [at] college [dot] ac [dot] in` are decoded.

## Output

`build_sheet.py` writes **one workbook**, `college_contacts.xlsx`:

- **Contacts**: one table of every contact. Filter the `Status` column:
  - `Contactable`: a published address whose domain accepts mail. Work from these.
  - `Name only`: an office-holder named on the site or in the PDFs, but no email was
    published. Ask for them by name, or find them on LinkedIn.
  - `Excluded`: kept for audit, with the reason in `Notes`.
- **Coverage**: per college, how many contacts were found for each key role and
  which roles are still missing, so you know where to spend manual effort.

Columns: college, role, department, name, email, phone, *verify name?*, mailbox type
(shared or personal/role), confidence (HIGH/MED/LOW), MX result, source type (website or
pdf), **source URL**, notes.

`harvest.py` also writes `contacts_raw.csv`. It has everything found, plus the
surrounding text each contact was read from. The source PDFs are saved to `pdfs/`, which
is useful when you want to quote a college's own filing back to it.

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
playwright install chromium   # first time only, for JS-rendered sites
```

## Run it

1. Copy `colleges.example.csv` to `colleges.csv` and list your colleges:

   ```csv
   abbr,name,city,website
   ABC,ABC Institute of Technology,Lucknow,
   ```

   Leave `website` blank to auto-discover it. The abbreviation matters: it's the
   strongest signal in domain discovery, so use the one the college itself uses.
   Discovered domains are written back into `colleges.csv`, so reruns skip discovery.

2. Harvest, then build the workbook:

   ```powershell
   py harvest.py                 # every college in colleges.csv
   py harvest.py ABC XYZ         # just these (matched on the abbr column)
   py harvest.py --no-pdf        # skip the PDFs - much faster, much lower yield
   py harvest.py --no-browser    # never fall back to headless Chromium
   py build_sheet.py             # -> college_contacts.xlsx
   ```

   Or just `run.bat`. Both scripts take `--colleges`, `--out` (and `--raw` for
   `build_sheet.py`) if you keep several lists side by side.

Rerunning `harvest.py` for some colleges tops up `contacts_raw.csv`; rows for the
colleges you didn't name are kept. The CSV is rewritten after every college, so Ctrl+C
never loses finished work.

## How it works

```
colleges.csv
   ↓ resolve official site     DNS-probe candidate domains → confirm the homepage
   ↓                           (search engine only as a fallback)
   ↓ crawl, priority-first     IQAC / AQAR / disclosure → leadership / dean / HOD
   ↓                           → faculty / departments → contact   (≤ 45 pages/site)
   ↓ read PDFs                 newest accreditation & disclosure PDFs (≤ 6/site, ≤ 20 MB)
   ↓ extract                   each email + the name, role, dept, phone around it
   ↓ dedupe + MX-check
contacts_raw.csv
   ↓ build_sheet.py            clean names, role from the mailbox, name/address check,
   ↓                           filter dead and noise addresses, coverage
college_contacts.xlsx
```

Roles are worked out from the designation text near the address and from the mailbox
itself (`iqac@`, `hod.civil@`, `dean.acad@`). When the two disagree, the mailbox wins,
because it's the college's own label for whose desk it is.

## Reading the results

Trust in this order:

1. **HIGH confidence + a name + source `pdf`**: usually an IQAC coordinator or principal
   taken from a regulatory filing. The best contact in the file.
2. **HIGH/MED + a name, from the website**: check the name is current. Sites go stale
   and heads of department rotate.
3. **`Mailbox = shared`** (`info@`, `admissions@`): real, but it reaches a front desk.
   Use it to ask for the right person by name.
4. **`MX = no`**: don't send. The domain won't accept mail.

## Known limits

- **Private colleges rarely publish individual faculty emails.** Expect role mailboxes and
  named office-holders, not a faculty-wide directory. Government and autonomous
  institutions publish far more.
- **What a typical run looks like:** about one contactable address in three rows, with
  the rest being names without email or audit rows. The `Coverage` sheet shows which
  colleges came back thin.
- **Group-wide domains** (one domain for many campuses) can return contacts from other
  campuses. Check the source URL.
- **Sources it doesn't automate:** the AICTE central approved-institutions export is
  password-gated. NIRF data, the Vidwan faculty registry and AISHE nodal officers are
  worth a few manual minutes for the colleges that come back thin.
- It's **India-specific** in what it looks for (AICTE, NAAC, `.ac.in`, Indian mobile
  numbers). The crawler and extraction work elsewhere, but the priority keywords and TLD
  ordering would need adjusting.

## Responsible use

- It crawls only each college's own domain (and close aliases of it), with about 1.2 s
  between requests and page/PDF caps per site. Keep those limits, and check each site's
  terms and `robots.txt` before running.
- These are institutional contacts published in a professional capacity. Use them for
  relevant B2B or academic outreach, with a working opt-out. Don't resell them or build
  a resale list.
- Handle the output under the data-protection rules that apply to you (India's DPDP Act,
  GDPR). See the [repo-level notes](../README.md#responsible-use).
