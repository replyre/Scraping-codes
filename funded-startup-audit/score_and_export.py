"""
STAGE 6 — merge everything, rank gap-first, and write the deliverable.

RANKING (Rahul's choice: "spending but leaking")
------------------------------------------------
A row scores high when the company is visibly PUTTING MONEY IN at the top of the
funnel while the conversion layer underneath is missing:

    spend signal   confirmed live ads (Meta / Google / LinkedIn) + installed pixels
    x
    gap signal     no CRO tooling, no or basic-only SEO, thin analytics

A company with a full stack scores LOW here even if it raised $50M — it is not a
gap, it already has an agency. A company with no detectable spend also scores low,
because there is no budget to redirect. The sweet spot is the middle.

Tiers:
  HOT  — spending, no conversion layer   (call first)
  WARM — spending, partial gaps
  COOL — spending, stack already complete
  COLD — no detectable ad spend

Every row carries the evidence columns (`seo_evidence`, `cro_evidence`,
`ad_evidence_urls`) so a claim can be checked before anyone is called.

Inputs: stack_audit.csv (+ ads_live.csv if present)
Output: FUNDED_STARTUPS_AUDIT.csv and .xlsx
Run:    py -3 score_and_export.py
"""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timedelta, timezone

from store import HERE, load_rows, log, norm_key

STACK = HERE / "stack_audit.csv"
ADS = HERE / "ads_live.csv"
OUT_CSV = HERE / "FUNDED_STARTUPS_AUDIT.csv"
OUT_XLSX = HERE / "FUNDED_STARTUPS_AUDIT.xlsx"

FIELDNAMES = [
    "tier", "gap_score", "pitch_angle",
    "company", "website", "geo", "round", "amount_text", "amount_usd", "funded_date",
    "investors",
    # Q1
    "live_platforms", "ads_live_meta", "meta_ad_count", "meta_instagram",
    "ads_live_google", "google_ad_count", "ads_live_linkedin",
    "ad_platforms", "ad_platform_count",
    # Q2
    "analytics_tools", "has_deep_analytics",
    # Q3
    "seo_doing", "seo_score", "content_fresh_90d", "sitemap_urls", "has_blog",
    "newest_content",
    # Q4
    "cro_doing", "cro_score", "cro_tools",
    # evidence + provenance
    "seo_evidence", "cro_evidence", "ad_evidence_urls",
    "site_title", "audit_status", "ads_status", "resolve_status", "confidence",
    "source_url", "publisher", "headline",
]


def _int(v, default=0) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def spend_signal(row: dict) -> tuple[int, list[str]]:
    """How much evidence is there that money is going out the door right now?"""
    pts = 0
    why: list[str] = []

    live = [p for p in (row.get("live_platforms") or "").split(", ") if p]
    if live:
        pts += 22 + 8 * min(len(live), 3)
        why.append("live ads on " + ", ".join(live))
    # Bucketed counts: a big volume of live creative means real budget.
    if row.get("meta_ad_count") in ("6-20", "20+") or row.get("google_ad_count") in ("6-20", "20+"):
        pts += 10
        why.append("high live-ad volume")

    pixels = _int(row.get("ad_platform_count"))
    if pixels >= 4:
        pts += 14
        why.append(f"{pixels} ad pixels installed")
    elif pixels >= 2:
        pts += 9
        why.append(f"{pixels} ad pixels installed")
    elif pixels == 1:
        pts += 4
        why.append("1 ad pixel installed")

    return pts, why


def gap_signal(row: dict) -> tuple[int, list[str], list[str]]:
    """Where is the funnel leaking? -> (points, evidence, gap labels)"""
    pts = 0
    why: list[str] = []
    gaps: list[str] = []

    cro = (row.get("cro_doing") or "").strip()
    if cro == "No":
        pts += 32
        gaps.append("CRO")
        why.append("no CRO layer at all")
    elif cro == "Partial":
        pts += 16
        gaps.append("CRO-partial")
        why.append("CRO only partial (no A/B testing)")

    seo = (row.get("seo_doing") or "").strip()
    if seo == "No":
        pts += 26
        gaps.append("SEO")
        why.append("no SEO")
    elif seo == "Basic only":
        pts += 17
        gaps.append("SEO-dormant")
        why.append("SEO set up once, not maintained")

    analytics = (row.get("analytics_tools") or "").strip()
    if not analytics:
        pts += 20
        gaps.append("Analytics")
        why.append("no analytics at all")
    elif (row.get("has_deep_analytics") or "") != "Yes":
        pts += 12
        gaps.append("Analytics-shallow")
        why.append("only basic GA/GTM, no product analytics")

    if _int(row.get("content_fresh_90d")) == 0 and _int(row.get("sitemap_urls")) > 0:
        pts += 6
        why.append("nothing published in 90 days")

    return pts, why, gaps


def funding_bonus(row: dict) -> tuple[int, list[str]]:
    """A small nudge for fresh, non-trivial rounds — budget exists and is unspent."""
    pts = 0
    why: list[str] = []
    usd = _int(row.get("amount_usd"))
    if usd >= 20_000_000:
        pts += 8
    elif usd >= 5_000_000:
        pts += 6
    elif usd >= 1_000_000:
        pts += 4
    elif usd > 0:
        pts += 2

    date = (row.get("funded_date") or "").strip()
    if date:
        recent = (datetime.now(timezone.utc) - timedelta(days=120)).strftime("%Y-%m-%d")
        if date >= recent:
            pts += 6
            why.append("funded in the last 4 months")
    return pts, why


PITCHES = {
    "CRO": "Fresh funding is going into ads, but there is no CRO layer — no A/B "
           "testing, no heatmaps. Every rupee of that ad spend is landing on an "
           "untested page. Start with a conversion audit.",
    "SEO": "All acquisition is paid — no SEO at all. The moment ads pause, traffic "
           "goes to zero. Pitch organic as the cost-per-lead hedge.",
    "SEO-dormant": "The site was built SEO-correct once and then abandoned — nothing "
                   "published in months. Pitch a content engine, not a rebuild.",
    "Analytics": "They are spending on ads with no analytics installed — they cannot "
                 "know which campaign works. Pitch measurement first; it makes every "
                 "later retainer provable.",
    "Analytics-shallow": "Only GA/GTM — no funnel or product analytics. They can see "
                         "traffic but not where it drops. Pitch funnel instrumentation.",
    "CRO-partial": "Some conversion tooling but no real A/B testing — they are guessing. "
                   "Pitch structured experimentation.",
}


def pitch_angle(gaps: list[str], row: dict, spending: bool) -> str:
    if not gaps:
        return ("Full stack already — only worth a call as a specialist/overflow "
                "pitch, not a gap pitch.")
    live = row.get("live_platforms") or ""
    lead = None
    for key in ("CRO", "SEO", "Analytics", "SEO-dormant", "Analytics-shallow", "CRO-partial"):
        if key in gaps:
            lead = key
            break
    text = PITCHES.get(lead, "")

    if live:
        text = f"Confirmed live on {live}. " + text
    elif not spending:
        # Never claim ad spend we did not find — the old wording said "funding is
        # going into ads" on companies with zero pixels and zero live ads, which
        # would get a rep contradicted in the first 30 seconds of the call.
        text = ("No ad spend detected yet — freshly funded but not acquiring. "
                "Lead with the growth-setup pitch (tracking + landing page + first "
                "campaign), not a CRO/SEO fix.")
    else:
        text = ("Pixels installed but no live ads found — likely paused or between "
                "campaigns. ") + text
    return text[:400]


def score_row(row: dict) -> dict:
    s_pts, s_why = spend_signal(row)
    g_pts, g_why, gaps = gap_signal(row)
    f_pts, f_why = funding_bonus(row)

    live = [p for p in (row.get("live_platforms") or "").split(", ") if p]
    pixels = _int(row.get("ad_platform_count"))
    # HOT means "money is going out RIGHT NOW". A single installed pixel is not
    # that — it could have been pasted in once and forgotten. Confirmed live ads,
    # or a genuine multi-platform setup, is the bar.
    confirmed_spending = bool(live) or pixels >= 2
    spending_at_all = s_pts > 0

    if not spending_at_all:
        # No spend evidence = no budget to redirect yet, so the gaps do not carry
        # the same weight. Scored on a compressed scale so these never outrank a
        # real advertiser with the same gaps.
        gap_score = min(25, g_pts // 3)
        tier = "COLD - no ad spend detected"
    else:
        # Not capped at 100: capping collapsed the top of the list into a wall of
        # identical 100s and destroyed the ranking Rahul actually sorts by.
        gap_score = s_pts + g_pts + f_pts
        if confirmed_spending and "CRO" in gaps and ("SEO" in gaps or "SEO-dormant" in gaps):
            tier = "HOT - spending, no conversion layer"
        elif confirmed_spending and gaps:
            tier = "WARM - spending, partial gaps"
        elif gaps:
            tier = "WARM - pixel only, no live ads found"
        else:
            tier = "COOL - full stack already"

    if (row.get("audit_status") or "") not in ("ok", ""):
        tier = f"CHECK - {row.get('audit_status')}"
        gap_score = 0

    out = dict(row)
    out["gap_score"] = gap_score
    out["tier"] = tier
    out["pitch_angle"] = pitch_angle(gaps, row, spending_at_all)
    return out


TIER_ORDER = {"HOT": 0, "WARM": 1, "COOL": 2, "COLD": 3, "CHECK": 4}


def _existing(path) -> tuple[list[str], set[str]]:
    """-> (header actually in the file, normalised company keys already present)"""
    if not path.exists() or path.stat().st_size == 0:
        return [], set()
    with path.open(encoding="utf-8-sig") as f:
        r = csv.DictReader(f)
        header = list(r.fieldnames or [])
        keys = {norm_key(row.get("company", "")) for row in r}
    return header, keys


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--geo", choices=["all", "IN", "GLOBAL"], default="all")
    ap.add_argument("--rebuild", action="store_true",
                    help="rewrite the whole file sorted best-first "
                         "(DISCARDS any notes the sales team typed into it)")
    args = ap.parse_args()

    stack = load_rows(STACK)
    if not stack:
        log(f"No input — run audit_stack.py first ({STACK.name} is empty).")
        return

    ads_by_key = {norm_key(r["company"]): r for r in load_rows(ADS)}
    log(f"STAGE 6 — scoring {len(stack)} audited company(ies)")
    log(f"  live-ad data available for {len(ads_by_key)} of them")

    rows = []
    for r in stack:
        merged = dict(r)
        merged.update(ads_by_key.get(norm_key(r["company"]), {}))
        merged["company"] = r["company"]          # never let the merge rename it
        if args.geo != "all" and (merged.get("geo") or "") != args.geo:
            continue
        rows.append(score_row(merged))

    header, seen = _existing(OUT_CSV)

    if args.rebuild or not header:
        # Full rewrite, sorted best-first. Only on an explicit --rebuild (or the
        # very first run), because it throws away anything typed into the file.
        rows.sort(key=lambda r: (TIER_ORDER.get(r["tier"].split(" ")[0], 9),
                                 -_int(r["gap_score"])))
        with OUT_CSV.open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=FIELDNAMES, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        new_rows = rows
        log(f"\nWrote {len(rows)} row(s) -> {OUT_CSV.name} (full rebuild, sorted)")
    else:
        # APPEND ONLY. Existing rows are not read back, reordered or rewritten —
        # the file's bytes above the append point are untouched, so notes/columns
        # the sales team added to it survive every future run.
        new_rows = [r for r in rows if norm_key(r["company"]) not in seen]
        if new_rows:
            with OUT_CSV.open("a", newline="", encoding="utf-8") as f:
                # Write against the header ALREADY in the file, so appended
                # values line up even if the team inserted their own columns.
                w = csv.DictWriter(f, fieldnames=header, extrasaction="ignore")
                w.writerows(new_rows)
        log(f"\nAppended {len(new_rows)} new row(s) -> {OUT_CSV.name} "
            f"({len(seen)} already there, left untouched)")
        if len(header) != len(FIELDNAMES):
            extra = [c for c in FIELDNAMES if c not in header]
            if extra:
                log(f"  note: these audit columns are not in the existing file and "
                    f"were not written: {', '.join(extra)}")
                log("        run with --rebuild if you want the full column set back")

    counts: dict[str, int] = {}
    for r in new_rows:
        counts[r["tier"]] = counts.get(r["tier"], 0) + 1
    for tier, n in sorted(counts.items(), key=lambda kv: TIER_ORDER.get(kv[0].split(" ")[0], 9)):
        log(f"  {tier}: {n}")

    _to_xlsx(new_rows, append=not (args.rebuild or not header))


def _to_xlsx(rows: list[dict], append: bool = False) -> None:
    """Excel copy with a frozen header and sane column widths. Optional."""
    try:
        from openpyxl import Workbook, load_workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError:
        log("  (openpyxl not installed — skipped .xlsx; the CSV is the deliverable)")
        return

    # Append mode: open the existing workbook and add rows to the bottom, so any
    # notes, colours or extra columns the sales team put in it are preserved.
    if append and OUT_XLSX.exists():
        if not rows:
            return
        try:
            wb = load_workbook(OUT_XLSX)
        except Exception as exc:
            log(f"  (could not open {OUT_XLSX.name} to append: {exc}; CSV is written)")
            return
        ws = wb["Audit"] if "Audit" in wb.sheetnames else wb.active
        header = [c.value for c in ws[1]]
        for r in rows:
            ws.append([r.get(k, "") for k in header])
        try:
            wb.save(OUT_XLSX)
            log(f"  appended {len(rows)} row(s) to {OUT_XLSX.name}")
        except PermissionError:
            log(f"  ({OUT_XLSX.name} is open in Excel — close it and re-run "
                f"score_and_export.py; the CSV is already updated)")
        return

    wb = Workbook()
    ws = wb.active
    ws.title = "Audit"
    ws.append(FIELDNAMES)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", start_color="1F3864")
        c.alignment = Alignment(vertical="center")
    for r in rows:
        ws.append([r.get(k, "") for k in FIELDNAMES])

    tier_fill = {
        "HOT": PatternFill("solid", start_color="FFC7CE"),
        "WARM": PatternFill("solid", start_color="FFEB9C"),
        "COOL": PatternFill("solid", start_color="DDEBF7"),
    }
    for row_cells in ws.iter_rows(min_row=2, max_col=1):
        cell = row_cells[0]
        fill = tier_fill.get(str(cell.value).split(" ")[0])
        if fill:
            cell.fill = fill

    widths = {"tier": 34, "pitch_angle": 60, "company": 24, "website": 30,
              "seo_evidence": 60, "cro_evidence": 60, "ad_evidence_urls": 40,
              "headline": 60, "analytics_tools": 34, "ad_platforms": 34,
              "cro_tools": 30, "investors": 26}
    for i, name in enumerate(FIELDNAMES, 1):
        ws.column_dimensions[get_column_letter(i)].width = widths.get(name, 15)
    ws.freeze_panes = "D2"

    try:
        wb.save(OUT_XLSX)
        log(f"  also wrote {OUT_XLSX.name}")
    except PermissionError:
        log(f"  ({OUT_XLSX.name} is open in Excel — CSV was still written)")


if __name__ == "__main__":
    main()
