"""
Shared lead scoring + incremental CSV writer for all scrapers
(Google Maps, JustDial, Google Search).

WHY THIS MODULE EXISTS
----------------------
The old design collected every lead in memory and wrote the CSV ONCE, at the
very end of the run, after a slow crash-prone SEO pass. Any error — or even
Ctrl+C — before that final write meant the deliverable CSV was never produced
and the whole run's leads were lost.

`LeadWriter` fixes that: it opens the CSV up front and writes+flushes each lead
to disk THE MOMENT it is scraped. Kill the run at any point and every lead
scraped so far is already safe in the CSV.

Scoring helpers (business_stage / presence_score / lead_rank) live here too so
all three scrapers, merge_leads.py and the writer agree on the 23-column schema.
"""

from __future__ import annotations

import csv
import os
import re
from datetime import datetime, timezone
from pathlib import Path

# 23-column schema — identical across every source so files merge cleanly.
FIELDNAMES = [
    "lead_rank", "business_stage",
    "business_name", "phone", "address", "city", "source",
    "website", "website_title",
    "facebook_url", "instagram_url",
    "google_rating", "review_count",
    "has_website", "ssl", "has_title", "has_meta_desc",
    "mobile_ready", "has_social",
    "digital_presence_score", "lead_priority",
    "search_query", "date_scraped",
]

# Businesses with <= this many reviews are treated as "new" (better lead).
MAX_NEW_REVIEWS = 50


# ── PHONE FORMATTING ────────────────────────────────────────────────────────
# Sales team dials these straight from the sheet, so every phone must come out
# as a bare digit string: no "+91", no spaces/dashes/brackets, no leading zero
# (Excel eats a leading zero anyway and turns the cell into a broken number).

def clean_phone(p: str) -> str:
    """
    '+91 98250 12345' -> '9825012345'   |   '(079) 2630-1234' -> '7926301234'
    Returns digits only. Empty string if there's nothing dialable.
    """
    digits = re.sub(r"\D", "", p or "")
    # Drop the country code, however it was written (+91, 0091, 91).
    while digits.startswith("0"):          # 0091..., 091..., 079...
        digits = digits[1:]
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) > 12 and digits.startswith("91"):
        digits = digits[2:]
    # A stray leading zero can reappear after the country code is removed.
    while digits.startswith("0"):
        digits = digits[1:]
    return digits


# ── LEAD SCORING ────────────────────────────────────────────────────────────

def business_stage(review_count) -> str:
    r = int(review_count or 0)
    if r == 0:     return "BRAND NEW"
    if r <= 15:    return "NEW"
    if r <= 50:    return "GROWING"
    if r <= 200:   return "ESTABLISHED"
    return "LARGE"


def _instagram_of(lead: dict) -> str:
    """Any Instagram handle we found for this business, from any source."""
    seo = lead.get("_seo") or {}
    return seo.get("instagram_url") or lead.get("gmb_instagram") or lead.get("instagram_url") or ""


def is_instagram_only(lead: dict) -> bool:
    """
    The ideal website-package target: active on Instagram but has NO website.
    These float to the very top of the list.
    """
    return bool(_instagram_of(lead)) and not lead.get("website")


def presence_score(lead: dict) -> tuple[int, str]:
    """Higher score = stronger online presence (harder to sell to)."""
    score = 0
    if lead.get("website"):
        score += 30
        seo = lead.get("_seo") or {}
        if seo.get("ssl"):           score += 10
        if seo.get("has_title"):     score += 5
        if seo.get("has_meta_desc"): score += 10
        if seo.get("mobile_ready"):  score += 10
        if seo.get("has_social"):    score += 5

    reviews = int(lead.get("review_count") or 0)
    if reviews >= 51:   score += 15
    elif reviews >= 11: score += 10
    elif reviews >= 1:  score += 5

    rating = float(lead.get("rating") or 0)
    if rating >= 4.0:   score += 15
    elif rating >= 3.5: score += 10
    elif rating > 0:    score += 5

    # Instagram-only, no website = the hottest possible lead for a website pitch.
    if is_instagram_only(lead):
        return score, "HOT - Instagram only, no website"

    if score <= 30:   label = "HOT - No online presence"
    elif score <= 50: label = "WARM - Poor presence"
    elif score <= 70: label = "MEDIUM - Average presence"
    else:             label = "LOW - Decent presence"

    return score, label


def lead_rank(lead: dict) -> int:
    """
    Lower rank = better lead. Sort order (top to bottom):
      -1000 bucket: Instagram-only, no website (perfect website-package targets)
      0-9999:       new businesses (<=MAX_NEW_REVIEWS), weakest presence first
      10000+:       established businesses, also weakest presence first
    """
    reviews = int(lead.get("review_count") or 0)
    score, _ = presence_score(lead)

    if is_instagram_only(lead):
        return -1000 + score

    if reviews <= MAX_NEW_REVIEWS:
        if reviews == 0:    tier = 0
        elif reviews <= 10: tier = 1
        elif reviews <= 20: tier = 2
        else:               tier = 3
        return tier * 100 + score
    else:
        if reviews <= 100:   tier = 0
        elif reviews <= 300: tier = 1
        else:                tier = 2
        return 10000 + tier * 100 + score


def lead_to_row(lead: dict) -> dict:
    """Map one enriched lead dict to the 23-column CSV row."""
    seo          = lead.get("_seo") or {}
    score, label = presence_score(lead)
    rank         = lead_rank(lead)
    today        = datetime.now(timezone.utc).strftime("%d/%m/%Y")

    # Website-SEO social takes priority, fallback to social found on the listing.
    fb_url = seo.get("facebook_url") or lead.get("gmb_facebook", "")
    ig_url = seo.get("instagram_url") or lead.get("gmb_instagram", "")

    return {
        "lead_rank":              rank,
        "business_stage":         business_stage(lead.get("review_count")),
        "business_name":          lead.get("name", ""),
        "phone":                  clean_phone(lead.get("phone", "")),
        "address":                lead.get("address", ""),
        "city":                   lead.get("city", ""),
        "source":                 lead.get("source", ""),
        "website":                lead.get("website", ""),
        "website_title":          seo.get("title", ""),
        "facebook_url":           fb_url,
        "instagram_url":          ig_url,
        "google_rating":          lead.get("rating", ""),
        "review_count":           lead.get("review_count", ""),
        "has_website":            "Yes" if lead.get("website") else "No",
        "ssl":                    "Yes" if seo.get("ssl") else "No",
        "has_title":              "Yes" if seo.get("has_title") else "No",
        "has_meta_desc":          "Yes" if seo.get("has_meta_desc") else "No",
        "mobile_ready":           "Yes" if seo.get("mobile_ready") else "No",
        "has_social":             "Yes" if (fb_url or ig_url) else "No",
        "digital_presence_score": score,
        "lead_priority":          label,
        "search_query":           lead.get("query", ""),
        "date_scraped":           today,
    }


# ── INCREMENTAL WRITER ──────────────────────────────────────────────────────

class LeadWriter:
    """
    Append one lead to the CSV at a time, flushing to disk immediately.

    Usage:
        with LeadWriter(Path("gujarat_leads.csv")) as writer:
            ...
            writer.append(lead)   # written + fsync'd right now

    Leads with no phone number are skipped (useless for cold-call outreach) —
    `append` returns True if the lead was written, False if skipped.
    """

    def __init__(self, out_path: Path, session_export: bool = True,
                 session_dir: str = "new_leads"):
        self.requested_path = Path(out_path)
        self.path = self._resolve_path(self.requested_path)
        self.written = 0
        self.skipped_no_phone = 0

        # utf-8-sig writes a BOM (needed by Excel) — only correct at the START
        # of a file. When appending to an existing file we must NOT re-emit it,
        # so use plain utf-8 and skip the header.
        file_is_new = (not self.path.exists()) or self.path.stat().st_size == 0
        if file_is_new:
            self._f = self.path.open("w", newline="", encoding="utf-8-sig")
            self._writer = csv.DictWriter(self._f, fieldnames=FIELDNAMES)
            self._writer.writeheader()
            self._flush()
        else:
            self._f = self.path.open("a", newline="", encoding="utf-8")
            self._writer = csv.DictWriter(self._f, fieldnames=FIELDNAMES)

        # Per-run export: a BRAND-NEW timestamped file (date + time) holding only
        # the leads THIS run scrapes. Created fresh every run, so each run has its
        # own dated list alongside the cumulative main CSV.
        self._session_f = None
        self._session_writer = None
        self.session_path = None
        if session_export:
            stamp = datetime.now().strftime("%d-%m-%Y_%H-%M-%S")
            sdir = Path(session_dir)
            sdir.mkdir(exist_ok=True)
            self.session_path = sdir / f"{self.path.stem}_{stamp}.csv"
            self._session_f = self.session_path.open("w", newline="", encoding="utf-8-sig")
            self._session_writer = csv.DictWriter(self._session_f, fieldnames=FIELDNAMES)
            self._session_writer.writeheader()

    @staticmethod
    def _resolve_path(out_path: Path) -> Path:
        """If the CSV is locked (open in Excel), fall back to a timestamped name."""
        try:
            out_path.open("a").close()
            return out_path
        except PermissionError:
            stamp = datetime.now(timezone.utc).strftime("%d%m%Y_%H%M")
            fallback = out_path.with_stem(f"{out_path.stem}_{stamp}")
            print(f"  (original file locked — writing to {fallback.name})")
            return fallback

    def _flush(self) -> None:
        self._f.flush()
        try:
            os.fsync(self._f.fileno())
        except OSError:
            pass  # some filesystems / pipes don't support fsync — flush is enough

    def append(self, lead: dict) -> bool:
        if not (lead.get("phone") or "").strip():
            self.skipped_no_phone += 1
            return False
        row = lead_to_row(lead)
        self._writer.writerow(row)
        self._flush()
        if self._session_writer is not None:
            self._session_writer.writerow(row)
            self._session_f.flush()
        self.written += 1
        return True

    def close(self) -> None:
        try:
            self._f.close()
        except Exception:
            pass
        if self._session_f is not None:
            try:
                self._session_f.close()
            except Exception:
                pass
            # Don't leave an empty timestamped file behind if the run added nothing.
            if self.written == 0 and self.session_path and self.session_path.exists():
                try:
                    self.session_path.unlink()
                except OSError:
                    pass

    def __enter__(self) -> "LeadWriter":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def sort_csv_in_place(path: Path) -> None:
    """
    Best-effort final pass: re-read the CSV and rewrite it sorted by lead_rank
    (best leads first). The rows are already safe on disk before this runs, so
    if it fails (file locked, etc.) the unsorted data is not lost.
    """
    path = Path(path)
    if not path.exists() or path.stat().st_size == 0:
        return
    try:
        with path.open(encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        if not rows:
            return

        def key(r: dict) -> int:
            try:
                return int(r.get("lead_rank") or 999999)
            except (TypeError, ValueError):
                return 999999

        rows.sort(key=key)
        with path.open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=FIELDNAMES)
            w.writeheader()
            w.writerows(rows)
        print(f"  Sorted {len(rows)} rows in {path.name} (best leads first)")
    except PermissionError:
        print(f"  (could not sort {path.name} — file is open elsewhere; rows are still saved)")
    except Exception as exc:
        print(f"  (sort skipped for {path.name}: {exc}; rows are still saved)")


def _norm_phone(p: str) -> str:
    digits = re.sub(r"\D", "", p or "")
    if digits.startswith("91") and len(digits) == 12:
        digits = digits[2:]
    return digits[-10:] if len(digits) >= 10 else ""


def dedupe_csv_in_place(path) -> None:
    """
    Remove duplicate leads from a single CSV and sort best-first, in place.

    Dedup rule (same as merge_leads): keep one row per NORMALISED PHONE; for rows
    with no phone, fall back to business name. Because we sort by lead_rank first,
    the row kept for each duplicate is always the best-scored one. This is the
    "check and remove duplicates" safety net for re-runs that re-scrape a region.
    """
    path = Path(path)
    if not path.exists() or path.stat().st_size == 0:
        return
    try:
        with path.open(encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        if not rows:
            return

        def rank(r: dict) -> int:
            try:
                return int(r.get("lead_rank") or 999999)
            except (TypeError, ValueError):
                return 999999

        rows.sort(key=rank)  # best first -> dedup keeps the best of each duplicate

        seen_phone: set[str] = set()
        seen_name: set[str] = set()
        kept: list[dict] = []
        for r in rows:
            phone = _norm_phone(r.get("phone", ""))
            name  = (r.get("business_name", "") or "").lower().strip()
            if phone:
                if phone in seen_phone:
                    continue
                seen_phone.add(phone)
            else:
                if name and name in seen_name:
                    continue
                if name:
                    seen_name.add(name)
            # Normalise on the way out so older rows scraped before clean_phone
            # existed also end up as bare, no-leading-zero digit strings.
            r["phone"] = clean_phone(r.get("phone", ""))
            kept.append(r)

        removed = len(rows) - len(kept)
        with path.open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=FIELDNAMES, extrasaction="ignore")
            w.writeheader()
            w.writerows(kept)
        print(f"  Deduped {path.name}: {len(kept)} kept, {removed} duplicate(s) removed "
              f"(best leads first)")
    except PermissionError:
        print(f"  (could not dedupe {path.name} — file is open elsewhere; rows are still saved)")
    except Exception as exc:
        print(f"  (dedupe skipped for {path.name}: {exc}; rows are still saved)")
