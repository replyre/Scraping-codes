# instagram-creators

Influencer-marketing research. Builds a shortlist of Instagram creators who **advertise
a business email for brand collaborations**, so a small team can approach them directly
instead of paying for an agency or a creator-marketplace subscription.

It reads only what creators chose to publish for exactly this purpose: the "DM for paid
collab" address in a public bio, plus the follower count, as they appear in ordinary
search results. No private data, no scraping behind a login, no contact details that
were not put up to be contacted through. See [Scope](#scope).

Built for **Rakhi Sathi**, a personalised digital rakhi card — the people who send one
are sisters, so the default query set targets Indian women creators in family,
lifestyle and festive niches at 50k–600k followers. That is campaign fit, not the tool:
the targeting lives entirely in `queries.py` and swaps out for another brief.

No Instagram API, no paid proxy, no rate-limited account. ₹0 to run.

> **Output data → [Scraped-data / instagram-creators](https://github.com/replyre/Scraped-data/tree/main/instagram-creators)** *(private)*
> Nothing this scraper produces is committed to this repo.

---

## Quick start

```bat
py -3 -m pip install -r requirements.txt
py -3 -m playwright install chromium     REM only if Chrome is not installed

run_sample.bat        REM proof run: ~5 creators end to end
run_full.bat          REM the real sweep (resumable, safe to close mid-run)
```

Stage 2 is optional and needs a login:

```bat
py -3 login.py          REM log in by hand in the window that opens
py -3 login.py --check  REM report whether a session already exists
```

Nothing is ever held in memory waiting for a final write. **Every creator is flushed
to the CSV the instant it is parsed**, and both stages dedupe on `handle` against
whatever is already in the file — so you can open the CSV mid-run, kill the run at any
point, and relaunch to resume.

| Script | Role |
|---|---|
| `queries.py` | builds the search queries (tier 1/2/3) |
| `discover.py` | **stage 1** — mine search snippets, no login |
| `enrich.py` | **stage 2** — exact counts + `business_email` from Instagram |
| `creator_writer.py` | schema, parsing, scoring, incremental CSV writer |
| `browser_utils.py` | anti-bot hardening, captcha pause, human delays |
| `login.py` | one-time interactive Instagram login |
| `report.py` | prints a ranked table from a CSV |
| `debug/` | engine + SERP diagnostics |

---

## 1. The core trick

You never log into Instagram to *find* creators. A search result for an Instagram
profile already carries the follower count, the display name and the bio:

```
Example Name (@example_handle) · Instagram · example_handle
78.4K+ followers · creator@example.com · mom of two ...
```

So stage 1 scrapes **search engine result pages**, not Instagram. That is the whole
reason this costs nothing. Instagram is touched only in stage 2, optionally, to upgrade
rows you already have.

## 2. Query construction

Each query is three parts joined by spaces:

```
site:instagram.com  +  <contact marker>  +  <female marker + geo>
```

- **`site:instagram.com`** — profiles only. Post/reel URLs are rejected later by
  requiring the URL path to have exactly one segment.
- **Contact marker** — forces bios that actually publish an address. Strongest first:
  `"gmail.com"`, `"@gmail.com"`, `"for collabs"`, `"business enquiries"`,
  `"brand collabs"`, then `"outlook.com"`, `"yahoo.com"`, `"pr and collabs"`.
- **Female marker** — a phrase women write about themselves (`"she/her"`, `"mom of"`,
  `"makeup artist"`, `"lifestyle blogger"`), **always with a geo term**. Without
  `india`, `"gmail.com" "mom of"` returns mostly US/UK accounts.

Three levers scale the sweep, in increasing volume:

1. **Marker pairing** — contact × female markers. Tier 1 is about 24 queries.
2. **First-name sweeps** — `"gmail.com" "priya" creator india`. An Instagram page title
   is literally `<Real Name> (@handle)`, so a name query matches the title directly.
   ~100 first names × 6 role words. Highest-volume lever; widening the name list scales
   the whole run.
3. **City bias** — `"gmail.com" "she/her" mumbai`. Surfaces mid-size creators that
   national queries bury under the big accounts. 25 cities × 4 patterns.

Tier 1 = 24 queries, tier 2 = 222, tier 3 = 864. Yield on queries that actually run is
roughly **3–4 new creators per productive query**.

**Two things already tried that are wrong** — don't re-discover them:

- **Do not filter on the product niche.** An early version searched rakhi/festive
  keywords and returned only rakhi-themed accounts, burying the far larger pool of
  general creators who are better targets. Niche is recorded as a *tag* for sorting;
  it never restricts discovery.
- **Do not stack a fourth exact phrase** to force profile pages (e.g. adding
  `"Followers" "on Instagram"`). On top of `site:` it collapses Google's result count
  to near zero. Keep queries loose and filter on your side.

## 3. Engines

Verified live, 2026-08-14, with `debug/debug_engines.py`:

| Engine | Result | Use it? |
|---|---|---|
| **Google** | ~10 profiles/page, honours `site:`, occasional captcha | yes, primary |
| **Startpage** | ~11 profiles/page, honours `site:`, no captcha (proxied Google) | yes, failover |
| **Bing** | **0 profiles — silently ignores `site:instagram.com`** | no |
| DDG / Mojeek / Brave | 0 profiles — no `site:` support, or bot-challenge | no |

`--engine both` tries them in order, so a bot-wall fails the query over instead of
losing it. They rarely wall at the same moment.

## 4. Reading a result page

**One selector-agnostic reader** for every engine, instead of per-engine CSS selectors —
it survives markup changes:

```js
Array.from(document.querySelectorAll('a[href]'))
  .filter(a => a.href.includes('instagram.com'))
  .map(a => {
    const block = a.closest('li, article, div.result, div.w-gl__result, div[data-hveid], tr')
                  || a.parentElement;
    return [a.href, a.innerText || '', block ? block.innerText : ''];
  })
```

Each Instagram anchor plus its nearest containing result block. Then per result:

1. **Handle** — from the URL. Exactly one path segment, `[a-z0-9._]{2,30}`, not in the
   not-a-profile set (`p`, `reel`, `tv`, `stories`, `explore`, …), and not a platform
   account (`instagram`, `google`, `youtube` — those leak in from page footers, not
   from real results). Bing wraps URLs in a base64 `u=a1…` redirect.
2. **Display name** — the text immediately before `(@handle)` is the strongest signal;
   fall back to Google's `handle - Real Name - Instagram` title shape.
3. **Bio** — text after the follower count, or after `(@handle)` when no count is shown.
   Scrub search-engine chrome (`Translate this page`, `Missing:`, bare URLs).
4. **Followers** — parse `104K` / `1.2L+` / `78.4K+`, including the Indian lakh suffix.

Regex trap worth inheriting: **use a trailing `\b`**. An early niche matcher used
`\bmum` (matches **Mum**bai) and `\bart` (matches **art**ist), so a Mumbai makeup artist
got tagged `mom,diy`.

## 5. Scoring

**Gender** starts at 0.5 = *no idea*, deliberately not "probably not". Female first name
+0.35, male −0.40; a name in the handle is weaker at ±0.15/0.20; bio phrases adjust
further. Anything between 0.35 and 0.65 needs a human glance. It is a regex over names
and bio phrases, not truth — treat it as a sort key, not a fact.

**Rank** turns on three things only — size, reachability, gender. Niche is recorded but
is *never* a gate:

```
followers < 0, or outside 50k–600k       -> REJECT
no email and no phone                    -> COLD
female_confidence < 0.5                  -> COLD
60k–200k and female_confidence >= 0.65   -> HOT
otherwise                                -> WARM
```

## 6. Run discipline

- **Flush every row the instant it is parsed**, dedupe on `handle` against the existing
  CSV. That is what makes the run resumable and Ctrl+C free.
- **Checkpoint progress per query**, not per run.
- **Persistent browser profile** + real Chrome (`channel="chrome"`) + a small stealth
  init script (`navigator.webdriver`, `languages`, `plugins`) + jittered delays. Cookies
  warming across runs is what stops Google treating each run as a brand-new suspicious
  visitor.
- **On captcha, pause and let a human solve it** in the visible browser; don't burn the
  query. `--unattended` skips instead, at a real cost in yield.

## 7. Stage 2 — enrichment (optional)

Only for rows you already have. Hits Instagram's own endpoint:

```
/api/v1/users/web_profile_info/?username=<handle>
```

Logged in (a `sessionid` cookie in the local profile), it returns the exact follower
count, the **full** bio, and `business_email` — the field creators set on professional
accounts. That field is the real prize: a deliberate "contact me" address, not a regex
guess. Logged out it falls back to the page's `og:description` meta tag — followers and
name, usually no bio.

This uses your own account, so it is deliberately slow (4–9s between profiles) and
aborts after a few consecutive auth errors rather than hammering through. Rows it cannot
read keep their stage-1 values and are marked `blocked`. Nothing is ever invented to
fill a gap.

Last run: 105 of 111 enriched, 1 blocked — it corrected 101 follower counts and moved 7
creators between ranks. Worth running.

---

## 8. Known bug — fix before the next big sweep

**Progress is checkpointed even when a query fails.** In `discover.py`, `done.add(query)`
runs unconditionally after the engine loop, and `scrape_query` swallows navigation errors
internally. So a query that died on `TargetClosedError` is marked done and never retried.

This already cost a full run: of 125 queries attempted in the Aug-2026 sweep, **124 died
with `TargetClosedError`** (the browser was closed mid-run) and were all checkpointed as
done. One produced creators.

Fix: only checkpoint when a query actually returned results, or cleanly returned nothing.
A navigation or bot-wall error must not mark it done.

The per-query outcome of that run — which queries are proven, which are unexplored and
worth retrying — is in
[`collection/search_queries.csv`](https://github.com/replyre/Scraped-data/tree/main/instagram-creators/2026-08-india-female-creators/collection)
in the data repo.

---

## Scope

The output is a **business contact list for brand outreach** — the professional
equivalent of collecting the "for enquiries" addresses off a directory of shops. Every
address in it was published by the creator, on their own public profile, asking brands
to get in touch.

Keep it in that lane:

- **Business bios only.** If a creator has not advertised a way to reach them for
  collabs, they are not a lead. Don't chase people who didn't ask to be chased.
- **Personalise every approach, and take no for an answer.** The list is for writing to
  a few dozen people properly, not for a mail blast.
- **Treat the output as confidential.** It holds other people's contact details — keep
  it in the private data repo, don't resell or redistribute it.
- **Be a polite client.** Keep the delays, honour the follower-band filters so you are
  not spamming creators the brief doesn't fit, and don't run stage 2 on an account you
  can't afford to lose.

The `female_confidence` score exists because the campaign's audience is sisters; it is a
rough regex over public bio wording, it is often wrong, and it is a sort key for
relevance — never a judgement about anyone.
