#!/usr/bin/env python3
"""
Greenhouse Enrichment Script
=============================
One-time (re-runnable) script that populates the ``greenhouse_url`` column in
the ``companies`` table without touching ``careers_url``.

Strategy
--------
1. If the row already has ``greenhouse_url`` set → skip (idempotent).
2. If ``careers_url`` is already a Greenhouse board URL → extract the slug,
   normalize to the canonical form, and write ``greenhouse_url``.
3. Otherwise, derive candidate slugs from the company name, probe both
   Greenhouse board hosts, validate the HTTP response, and write only if
   confirmed.

Run modes
---------
    python scripts/greenhouse_enricher.py            # writes to DB
    python scripts/greenhouse_enricher.py --dry-run  # no DB writes
    python scripts/greenhouse_enricher.py --db /path/to/other.db
"""

from __future__ import annotations

import argparse
import csv
import re
import sqlite3
import time
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

# ---------------------------------------------------------------------------
# Paths & constants
# ---------------------------------------------------------------------------

DB_PATH = Path(__file__).parent.parent / "job_tracker.db"
CSV_PATH = Path(__file__).parent.parent / "greenhouse_enrichment_report.csv"

GH_BOARDS_HOST = "boards.greenhouse.io"
GH_JOB_BOARDS_HOST = "job-boards.greenhouse.io"
GH_HOSTS = {GH_BOARDS_HOST, GH_JOB_BOARDS_HOST}

# Markers present in genuine Greenhouse board pages but NOT in generic pages
# or Greenhouse's own error/home pages.
# "grnhse" appears as a CSS class prefix throughout real board HTML.
# "cdn.greenhouse.io" appears in every <script>/<link> tag on real boards.
GH_MARKERS: list[bytes] = [b"grnhse", b"cdn.greenhouse.io"]

REQUEST_TIMEOUT = 8    # seconds per HTTP request
REQUEST_DELAY   = 0.4  # seconds between outbound requests (be polite)
MAX_READ_BYTES  = 32_768  # 32 KB — enough to catch markers in <head>


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------

def get_conn(db_path: str | Path = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def ensure_greenhouse_url_column(conn: sqlite3.Connection) -> None:
    """Add greenhouse_url column if absent (idempotent)."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(companies)")}
    if "greenhouse_url" not in cols:
        conn.execute("ALTER TABLE companies ADD COLUMN greenhouse_url TEXT")
        conn.commit()
        print("[schema] Added greenhouse_url column.")
    else:
        print("[schema] greenhouse_url column already present.")


def load_companies(conn: sqlite3.Connection) -> list[dict]:
    cur = conn.execute(
        "SELECT id, name, careers_url, greenhouse_url FROM companies ORDER BY id"
    )
    return [
        {
            "id": row["id"],
            "name": row["name"] or "",
            "careers_url": row["careers_url"] or "",
            "greenhouse_url": row["greenhouse_url"],
        }
        for row in cur.fetchall()
    ]


def save_greenhouse_url(conn: sqlite3.Connection, company_id: int, url: str) -> None:
    """Write greenhouse_url; never touches careers_url."""
    conn.execute(
        "UPDATE companies SET greenhouse_url = ? WHERE id = ?",
        (url, company_id),
    )
    conn.commit()


# ---------------------------------------------------------------------------
# URL detection & normalization
# ---------------------------------------------------------------------------

def parse_greenhouse_slug(url: str) -> Optional[str]:
    """
    If *url* is a Greenhouse board URL, return the slug string; else None.

    Accepted hosts:
      - boards.greenhouse.io/<slug>
      - job-boards.greenhouse.io/<slug>
    """
    if not url:
        return None
    try:
        parsed = urlparse(url)
    except Exception:
        return None
    if parsed.netloc not in GH_HOSTS:
        return None
    parts = [p for p in parsed.path.split("/") if p]
    return parts[0] if parts else None


def normalize_greenhouse_url(slug: str) -> str:
    """Canonical form: boards.greenhouse.io/<slug>."""
    return f"https://{GH_BOARDS_HOST}/{slug}"


# ---------------------------------------------------------------------------
# Slug candidates from company name
# ---------------------------------------------------------------------------

def _base_slug(name: str) -> str:
    """
    Convert a company name to a cleaned ASCII base string.

    'Scale AI'       → 'scale ai'
    'Cockroach Labs' → 'cockroach labs'
    '6sense'         → '6sense'
    """
    # Normalize unicode → ASCII
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    text = text.lower().strip()
    # Strip common legal / domain suffixes that rarely appear in board slugs
    for suffix in (" inc", " llc", " ltd", " corp", " co", ".com", ".ai", ".io"):
        if text.endswith(suffix):
            text = text[: -len(suffix)].strip()
    # Keep only alphanumeric, spaces, hyphens
    text = re.sub(r"[^a-z0-9\s\-]", "", text).strip()
    return text


def company_name_to_slugs(name: str) -> list[str]:
    """
    Return a deduplicated, ordered list of candidate Greenhouse slugs.

    For most companies the no-separator form ('ramp', 'cockroachlabs') is the
    one registered on Greenhouse, but we also try the hyphenated form as a
    fallback.
    """
    base = _base_slug(name)
    if not base:
        return []

    seen: list[str] = []

    def _add(s: str) -> None:
        if s and s not in seen:
            seen.append(s)

    words = base.split()
    # Joined without separator — most common on Greenhouse
    _add("".join(words))
    # Hyphenated — second most common
    _add("-".join(words))
    # If already single word or no-separator already covers it, seen stays short
    return seen


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------

def _fetch_url(url: str, timeout: int = REQUEST_TIMEOUT) -> Optional[bytes]:
    """
    GET *url* and return up to MAX_READ_BYTES of the body, or None on error.

    Returns None for:
    - non-200 final status (404, 4xx, 5xx)
    - network / timeout errors
    """
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "GreenhouseEnricher/1.0 (+job-tracker-enrichment)"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                return resp.read(MAX_READ_BYTES)
            return None
    except urllib.error.HTTPError:
        return None
    except Exception:
        return None


def is_valid_greenhouse_board(url: str) -> bool:
    """
    Return True iff *url* returns HTTP 200 AND contains at least one
    Greenhouse-specific marker in the response body.

    This rejects:
    - 404s / non-existent boards  (non-200 → _fetch_url returns None)
    - Greenhouse's own home/error pages  (no 'grnhse' / 'cdn.greenhouse.io')
    """
    body = _fetch_url(url)
    if body is None:
        return False
    return any(marker in body for marker in GH_MARKERS)


def probe_slugs(slugs: list[str]) -> Optional[str]:
    """
    Try each slug against both Greenhouse hosts (boards first, job-boards second).
    Return the first validated URL, or None if nothing checks out.

    Sleeps REQUEST_DELAY seconds between requests to be polite.
    """
    tried: set[str] = set()
    for slug in slugs:
        for host in (GH_BOARDS_HOST, GH_JOB_BOARDS_HOST):
            candidate = f"https://{host}/{slug}"
            if candidate in tried:
                continue
            tried.add(candidate)
            time.sleep(REQUEST_DELAY)
            if is_valid_greenhouse_board(candidate):
                # Always store as canonical boards.greenhouse.io form
                return normalize_greenhouse_url(slug)
    return None


# ---------------------------------------------------------------------------
# Per-company enrichment
# ---------------------------------------------------------------------------

def enrich_company(company: dict) -> dict:
    """
    Determine the greenhouse_url for one company row.

    Returns a result dict with keys:
      company_name, careers_url, greenhouse_url_candidate,
      validation_status, reason, save_url

    ``save_url`` is the value to write to DB, or None if nothing should change.

    Possible validation_status values:
      "already_valid"  — already stored or careers_url is a GH URL
      "newly_found"    — discovered and validated via HTTP probe
      "failed"         — probe attempted but no valid board found
      "skipped"        — could not derive candidates (e.g. blank name)
    """
    name        = company["name"]
    careers_url = company["careers_url"]
    existing_gh = company["greenhouse_url"]

    # ── Case 0: already enriched (idempotent re-run) ──────────────────────
    if existing_gh:
        return _result(
            name, careers_url,
            greenhouse_url_candidate=existing_gh,
            status="already_valid",
            reason="greenhouse_url already set in DB",
            save_url=None,       # no write needed
        )

    # ── Case 1: careers_url IS a Greenhouse board URL ─────────────────────
    slug = parse_greenhouse_slug(careers_url)
    if slug:
        canonical = normalize_greenhouse_url(slug)
        return _result(
            name, careers_url,
            greenhouse_url_candidate=canonical,
            status="already_valid",
            reason="careers_url is a Greenhouse board URL",
            save_url=canonical,
        )

    # ── Case 2: try to discover via company name ───────────────────────────
    slugs = company_name_to_slugs(name)
    if not slugs:
        return _result(
            name, careers_url,
            greenhouse_url_candidate=None,
            status="skipped",
            reason="cannot derive slug from company name",
            save_url=None,
        )

    found = probe_slugs(slugs)
    if found:
        return _result(
            name, careers_url,
            greenhouse_url_candidate=found,
            status="newly_found",
            reason=f"validated probe (tried slugs: {slugs})",
            save_url=found,
        )

    return _result(
        name, careers_url,
        greenhouse_url_candidate=None,
        status="failed",
        reason=f"no valid board found (tried slugs: {slugs})",
        save_url=None,
    )


def _result(name, careers_url, *, greenhouse_url_candidate, status, reason, save_url) -> dict:
    return {
        "company_name":             name,
        "careers_url":              careers_url,
        "greenhouse_url_candidate": greenhouse_url_candidate,
        "validation_status":        status,
        "reason":                   reason,
        "save_url":                 save_url,
    }


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

CSV_FIELDS = [
    "company_name",
    "careers_url",
    "greenhouse_url_candidate",
    "validation_status",
    "reason",
]


def write_csv(results: list[dict], csv_path: Path) -> None:
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(results)


def print_summary(results: list[dict]) -> None:
    total         = len(results)
    already_valid = sum(1 for r in results if r["validation_status"] == "already_valid")
    newly_found   = sum(1 for r in results if r["validation_status"] == "newly_found")
    failed        = sum(1 for r in results if r["validation_status"] == "failed")
    skipped       = sum(1 for r in results if r["validation_status"] == "skipped")

    print("\n" + "=" * 52)
    print("  Greenhouse Enrichment Summary")
    print("=" * 52)
    print(f"  Total companies checked  : {total}")
    print(f"  Already-valid GH links   : {already_valid}")
    print(f"  Newly found GH links     : {newly_found}")
    print(f"  No board found (failed)  : {failed}")
    print(f"  Skipped / ambiguous      : {skipped}")
    print("=" * 52)


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def run(
    db_path:  str | Path = DB_PATH,
    csv_path: str | Path = CSV_PATH,
    dry_run:  bool       = False,
) -> list[dict]:
    """
    Enrich all companies in *db_path* with Greenhouse board URLs.

    Parameters
    ----------
    db_path:  path to the SQLite database
    csv_path: path for the reviewable CSV report
    dry_run:  if True, compute results but skip all DB writes

    Returns the list of per-company result dicts.
    """
    db_path  = Path(db_path)
    csv_path = Path(csv_path)

    conn = get_conn(db_path)
    ensure_greenhouse_url_column(conn)

    companies = load_companies(conn)
    total = len(companies)
    print(f"[info] Processing {total} companies...")

    results: list[dict] = []
    for i, company in enumerate(companies, 1):
        print(f"  [{i:>3}/{total}] {company['name']:<40}", end=" ", flush=True)
        result = enrich_company(company)
        results.append(result)

        status = result["validation_status"]
        print(status)

        if result["save_url"] and not dry_run:
            save_greenhouse_url(conn, company["id"], result["save_url"])

    conn.close()

    write_csv(results, csv_path)
    print(f"\n[report] CSV written → {csv_path}")
    print_summary(results)

    return results


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Populate greenhouse_url in the companies table."
    )
    parser.add_argument(
        "--db", default=str(DB_PATH),
        help=f"Path to SQLite DB  (default: {DB_PATH})",
    )
    parser.add_argument(
        "--csv", default=str(CSV_PATH),
        help=f"Path for output CSV  (default: {CSV_PATH})",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Print results without writing to DB",
    )
    args = parser.parse_args()
    run(db_path=args.db, csv_path=args.csv, dry_run=args.dry_run)
