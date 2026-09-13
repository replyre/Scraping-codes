"""
Incremental CSV store shared by every stage of the pipeline.

WHY THIS MODULE EXISTS
----------------------
Same lesson as `gujarat-leads-scraper/lead_writer.py`: never hold rows in memory
and write once at the end. Every stage here is slow (Playwright page loads, ad
library lookups) and block-prone, so each row is written AND flushed to disk the
instant it is produced. Kill a run at any point — Ctrl+C, crash, captcha wall,
laptop sleep — and everything done so far is already safe on disk.

Resume is derived from the output file itself: `CsvStore` reads the keys already
present in the CSV on open and `store.done(key)` tells a stage to skip them. No
separate progress file to fall out of sync with the data.
"""

from __future__ import annotations

import csv
import os
import re
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent


def norm_key(s: str) -> str:
    """Loose company-name key used for dedup + resume across stages."""
    s = (s or "").lower().strip()
    s = re.sub(r"\b(pvt|private|ltd|limited|inc|llp|llc|technologies|technology|labs)\b", "", s)
    s = re.sub(r"[^a-z0-9]+", "", s)
    return s


def domain_of(url: str) -> str:
    """'https://www.Foo.com/x?y' -> 'foo.com'"""
    u = (url or "").strip().lower()
    u = re.sub(r"^https?://", "", u)
    u = u.split("/")[0].split("?")[0]
    return u[4:] if u.startswith("www.") else u


class CsvStore:
    """
    Append-one-row-at-a-time CSV with immediate flush + fsync, plus resume.

        store = CsvStore(Path("companies.csv"), FIELDNAMES, key_field="company")
        for c in candidates:
            if store.done(c["company"]):
                continue
            store.append(enrich(c))     # on disk before the next iteration
        store.close()
    """

    def __init__(self, path: Path, fieldnames: list[str], key_field: str):
        self.path = self._resolve_path(Path(path))
        self.fieldnames = fieldnames
        self.key_field = key_field
        self.written = 0
        self._keys: set[str] = set()

        # Read keys already in the file so a re-run skips completed work.
        if self.path.exists() and self.path.stat().st_size > 0:
            try:
                with self.path.open(encoding="utf-8-sig") as f:
                    for row in csv.DictReader(f):
                        self._keys.add(norm_key(row.get(key_field, "")))
            except Exception:
                pass

        new_file = (not self.path.exists()) or self.path.stat().st_size == 0
        if new_file:
            # utf-8-sig BOM keeps Excel happy, but only at the start of a file.
            self._f = self.path.open("w", newline="", encoding="utf-8-sig")
            self._w = csv.DictWriter(self._f, fieldnames=fieldnames, extrasaction="ignore")
            self._w.writeheader()
            self._flush()
        else:
            self._f = self.path.open("a", newline="", encoding="utf-8")
            self._w = csv.DictWriter(self._f, fieldnames=fieldnames, extrasaction="ignore")

    @staticmethod
    def _resolve_path(path: Path) -> Path:
        """If the CSV is locked (open in Excel), write to a timestamped name instead."""
        try:
            path.open("a").close()
            return path
        except PermissionError:
            stamp = datetime.now().strftime("%d%m%Y_%H%M")
            alt = path.with_stem(f"{path.stem}_{stamp}")
            print(f"  ({path.name} is locked — writing to {alt.name})")
            return alt

    def _flush(self) -> None:
        self._f.flush()
        try:
            os.fsync(self._f.fileno())
        except OSError:
            pass  # not all filesystems support fsync; flush alone is enough

    def done(self, key_value: str) -> bool:
        return norm_key(key_value) in self._keys

    def append(self, row: dict) -> None:
        self._w.writerow(row)
        self._flush()
        self._keys.add(norm_key(row.get(self.key_field, "")))
        self.written += 1

    def close(self) -> None:
        try:
            self._f.close()
        except Exception:
            pass

    def __enter__(self) -> "CsvStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def load_rows(path: Path) -> list[dict]:
    """Read a stage output back in. Missing file -> empty list, never an error."""
    path = Path(path)
    if not path.exists() or path.stat().st_size == 0:
        return []
    with path.open(encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def log(msg: str) -> None:
    """Print immediately — long stages must show progress in real time."""
    print(msg)
    sys.stdout.flush()
