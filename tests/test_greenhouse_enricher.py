"""
Tests for scripts/greenhouse_enricher.py
"""

from __future__ import annotations

import csv
import sqlite3
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

# Make the scripts package importable without installing it
sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import greenhouse_enricher as gh


# ---------------------------------------------------------------------------
# DB fixture helpers
# ---------------------------------------------------------------------------

def _make_db(tmp_path: Path, companies: list[dict]) -> Path:
    """
    Create a minimal SQLite DB with a companies table and the given rows.
    Supports optional greenhouse_url column — if any company dict includes it
    the column is added; otherwise omitted (to test schema migration too).
    """
    db_path = tmp_path / "test.db"
    conn = sqlite3.connect(str(db_path))
    needs_gh_col = any("greenhouse_url" in c for c in companies)

    gh_col = ", greenhouse_url TEXT" if needs_gh_col else ""
    conn.execute(f"""
        CREATE TABLE companies (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            name         TEXT NOT NULL,
            careers_url  TEXT DEFAULT '',
            interval_days INTEGER DEFAULT 7
            {gh_col}
        )
    """)
    for c in companies:
        if needs_gh_col:
            conn.execute(
                "INSERT INTO companies (name, careers_url, greenhouse_url) VALUES (?, ?, ?)",
                (c.get("name", "Acme"), c.get("careers_url", ""), c.get("greenhouse_url")),
            )
        else:
            conn.execute(
                "INSERT INTO companies (name, careers_url) VALUES (?, ?)",
                (c.get("name", "Acme"), c.get("careers_url", "")),
            )
    conn.commit()
    conn.close()
    return db_path


def _read_gh_url(db_path: Path, name: str) -> str | None:
    conn = sqlite3.connect(str(db_path))
    row = conn.execute(
        "SELECT greenhouse_url FROM companies WHERE name = ?", (name,)
    ).fetchone()
    conn.close()
    return row[0] if row else None


def _read_careers_url(db_path: Path, name: str) -> str | None:
    conn = sqlite3.connect(str(db_path))
    row = conn.execute(
        "SELECT careers_url FROM companies WHERE name = ?", (name,)
    ).fetchone()
    conn.close()
    return row[0] if row else None


# ===========================================================================
# 1. parse_greenhouse_slug
# ===========================================================================

class TestParseGreenhouseSlug:
    def test_boards_host(self):
        assert gh.parse_greenhouse_slug("https://boards.greenhouse.io/ramp") == "ramp"

    def test_job_boards_host(self):
        assert gh.parse_greenhouse_slug("https://job-boards.greenhouse.io/pinwheelapi") == "pinwheelapi"

    def test_extra_path_segments_ignored(self):
        # slug is always the first path segment
        assert gh.parse_greenhouse_slug("https://boards.greenhouse.io/ramp/jobs/123456") == "ramp"

    def test_query_params_ignored(self):
        assert gh.parse_greenhouse_slug("https://boards.greenhouse.io/ramp?gh_src=xyz") == "ramp"

    def test_non_greenhouse_url_returns_none(self):
        assert gh.parse_greenhouse_slug("https://www.ramp.com/careers") is None

    def test_empty_string_returns_none(self):
        assert gh.parse_greenhouse_slug("") is None

    def test_unrelated_greenhouse_domain_returns_none(self):
        # greenhouse.io without the boards subdomain is NOT a board URL
        assert gh.parse_greenhouse_slug("https://greenhouse.io/customers") is None

    def test_appian_example(self):
        assert gh.parse_greenhouse_slug("https://job-boards.greenhouse.io/appian") == "appian"


# ===========================================================================
# 2. company_name_to_slugs
# ===========================================================================

class TestCompanyNameToSlugs:
    def test_single_word(self):
        slugs = gh.company_name_to_slugs("Ramp")
        assert "ramp" in slugs

    def test_two_word_joined(self):
        slugs = gh.company_name_to_slugs("Cockroach Labs")
        assert "cockroachlabs" in slugs

    def test_two_word_hyphenated_also_included(self):
        slugs = gh.company_name_to_slugs("Cockroach Labs")
        assert "cockroach-labs" in slugs

    def test_multi_word_with_ai(self):
        # "Scale AI" → base "scale ai" (space-word "AI" is kept, ".ai" domain is not)
        # → joined slug "scaleai", hyphenated "scale-ai"
        slugs = gh.company_name_to_slugs("Scale AI")
        assert "scaleai" in slugs

    def test_special_chars_stripped(self):
        # "6sense" — digit kept, no special chars
        slugs = gh.company_name_to_slugs("6sense")
        assert "6sense" in slugs

    def test_empty_name_returns_empty_list(self):
        assert gh.company_name_to_slugs("") == []

    def test_whitespace_only_returns_empty_list(self):
        assert gh.company_name_to_slugs("   ") == []

    def test_no_duplicates(self):
        slugs = gh.company_name_to_slugs("Ramp")
        assert len(slugs) == len(set(slugs))


# ===========================================================================
# 3. ensure_greenhouse_url_column  (schema migration)
# ===========================================================================

class TestEnsureGreenhouseUrlColumn:
    def test_adds_column_when_missing(self, tmp_path):
        db_path = tmp_path / "test.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute("CREATE TABLE companies (id INTEGER PRIMARY KEY, name TEXT)")
        conn.commit()

        gh.ensure_greenhouse_url_column(conn)

        cols = {row[1] for row in conn.execute("PRAGMA table_info(companies)")}
        assert "greenhouse_url" in cols
        conn.close()

    def test_idempotent_when_column_already_exists(self, tmp_path):
        db_path = tmp_path / "test.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            "CREATE TABLE companies "
            "(id INTEGER PRIMARY KEY, name TEXT, greenhouse_url TEXT)"
        )
        conn.commit()

        # Should not raise
        gh.ensure_greenhouse_url_column(conn)

        cols = {row[1] for row in conn.execute("PRAGMA table_info(companies)")}
        assert "greenhouse_url" in cols
        conn.close()

    def test_careers_url_column_untouched_by_migration(self, tmp_path):
        db_path = tmp_path / "test.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            "CREATE TABLE companies "
            "(id INTEGER PRIMARY KEY, name TEXT, careers_url TEXT)"
        )
        conn.commit()

        gh.ensure_greenhouse_url_column(conn)

        cols = {row[1] for row in conn.execute("PRAGMA table_info(companies)")}
        assert "careers_url" in cols   # original column preserved
        assert "greenhouse_url" in cols  # new column added
        conn.close()


# ===========================================================================
# 4. is_valid_greenhouse_board  (HTTP mocked)
# ===========================================================================

class TestIsValidGreenhouseBoard:
    def test_valid_body_with_grnhse_marker(self):
        body = b"<html><body class='grnhse_app'>Jobs</body></html>"
        with patch.object(gh, "_fetch_url", return_value=body):
            assert gh.is_valid_greenhouse_board("https://boards.greenhouse.io/acme") is True

    def test_valid_body_with_cdn_marker(self):
        body = b'<script src="https://cdn.greenhouse.io/app.js"></script>'
        with patch.object(gh, "_fetch_url", return_value=body):
            assert gh.is_valid_greenhouse_board("https://boards.greenhouse.io/acme") is True

    def test_404_returns_false(self):
        with patch.object(gh, "_fetch_url", return_value=None):
            assert gh.is_valid_greenhouse_board("https://boards.greenhouse.io/nonexistent") is False

    def test_body_without_markers_returns_false(self):
        # Greenhouse home / error page — has "greenhouse.io" text but NOT 'grnhse' or 'cdn.greenhouse.io'
        body = b"<html><body><h1>We're hiring!</h1></body></html>"
        with patch.object(gh, "_fetch_url", return_value=body):
            assert gh.is_valid_greenhouse_board("https://boards.greenhouse.io/acme") is False

    def test_empty_body_returns_false(self):
        with patch.object(gh, "_fetch_url", return_value=b""):
            assert gh.is_valid_greenhouse_board("https://boards.greenhouse.io/acme") is False


# ===========================================================================
# 5. enrich_company  (unit — HTTP fully mocked via probe_slugs)
# ===========================================================================

class TestEnrichCompany:
    # ── Case 0: greenhouse_url already in DB ──────────────────────────────

    def test_existing_greenhouse_url_skipped(self):
        """If greenhouse_url is already set, save_url is None (no re-write)."""
        company = {
            "name": "Acme",
            "careers_url": "https://www.acme.com/careers",
            "greenhouse_url": "https://boards.greenhouse.io/acme",
        }
        result = gh.enrich_company(company)
        assert result["validation_status"] == "already_valid"
        assert result["save_url"] is None

    def test_existing_greenhouse_url_not_probed(self):
        """probe_slugs must never be called for companies with greenhouse_url set."""
        company = {
            "name": "Acme",
            "careers_url": "https://www.acme.com/careers",
            "greenhouse_url": "https://boards.greenhouse.io/acme",
        }
        with patch.object(gh, "probe_slugs") as mock_probe:
            gh.enrich_company(company)
        mock_probe.assert_not_called()

    # ── Case 1: careers_url is already a Greenhouse URL ───────────────────

    def test_careers_url_already_greenhouse_boards(self):
        company = {
            "name": "Pinwheel",
            "careers_url": "https://job-boards.greenhouse.io/pinwheelapi",
            "greenhouse_url": None,
        }
        result = gh.enrich_company(company)
        assert result["validation_status"] == "already_valid"
        assert result["save_url"] == "https://boards.greenhouse.io/pinwheelapi"

    def test_careers_url_greenhouse_normalised_to_boards_host(self):
        """job-boards.greenhouse.io slug is re-written to boards.greenhouse.io."""
        company = {
            "name": "Appian",
            "careers_url": "https://job-boards.greenhouse.io/appian",
            "greenhouse_url": None,
        }
        result = gh.enrich_company(company)
        assert result["save_url"] == "https://boards.greenhouse.io/appian"

    # ── Case 2: non-GH careers_url, probe succeeds ────────────────────────

    def test_newly_found_board_saved(self):
        company = {
            "name": "Ramp",
            "careers_url": "https://ramp.com/careers",
            "greenhouse_url": None,
        }
        with patch.object(gh, "probe_slugs", return_value="https://boards.greenhouse.io/ramp"):
            result = gh.enrich_company(company)
        assert result["validation_status"] == "newly_found"
        assert result["save_url"] == "https://boards.greenhouse.io/ramp"

    # ── Case 2: non-GH careers_url, probe fails ───────────────────────────

    def test_probe_failure_leaves_null(self):
        company = {
            "name": "NoBoard Corp",
            "careers_url": "https://noboard.com/careers",
            "greenhouse_url": None,
        }
        with patch.object(gh, "probe_slugs", return_value=None):
            result = gh.enrich_company(company)
        assert result["validation_status"] == "failed"
        assert result["save_url"] is None

    def test_careers_url_never_appears_as_save_url_for_non_gh(self):
        """save_url must not be the original careers_url."""
        company = {
            "name": "NoBoard Corp",
            "careers_url": "https://noboard.com/careers",
            "greenhouse_url": None,
        }
        with patch.object(gh, "probe_slugs", return_value=None):
            result = gh.enrich_company(company)
        assert result["save_url"] != company["careers_url"]

    # ── Case: ambiguous / unslugifiable company ───────────────────────────

    def test_empty_name_skipped(self):
        company = {"name": "", "careers_url": "", "greenhouse_url": None}
        result = gh.enrich_company(company)
        assert result["validation_status"] == "skipped"
        assert result["save_url"] is None


# ===========================================================================
# 6. Integration — run() with mocked HTTP
# ===========================================================================

class TestRunIntegration:
    def test_careers_url_never_modified(self, tmp_path):
        """careers_url column must be identical before and after run()."""
        original = "https://www.ramp.com/careers"
        db_path  = _make_db(tmp_path, [{"name": "Ramp", "careers_url": original}])
        csv_path = tmp_path / "report.csv"

        with patch.object(gh, "probe_slugs", return_value=None):
            gh.run(db_path=db_path, csv_path=csv_path)

        assert _read_careers_url(db_path, "Ramp") == original

    def test_validated_url_saved_to_db(self, tmp_path):
        """When probe returns a URL, greenhouse_url is written."""
        db_path  = _make_db(tmp_path, [{"name": "Ramp", "careers_url": "https://ramp.com/careers"}])
        csv_path = tmp_path / "report.csv"

        with patch.object(gh, "probe_slugs", return_value="https://boards.greenhouse.io/ramp"):
            gh.run(db_path=db_path, csv_path=csv_path)

        assert _read_gh_url(db_path, "Ramp") == "https://boards.greenhouse.io/ramp"

    def test_unvalidated_url_not_saved(self, tmp_path):
        """If probe returns None, greenhouse_url stays NULL."""
        db_path  = _make_db(tmp_path, [{"name": "NoBoard", "careers_url": "https://noboard.com/jobs"}])
        csv_path = tmp_path / "report.csv"

        with patch.object(gh, "probe_slugs", return_value=None):
            gh.run(db_path=db_path, csv_path=csv_path)

        assert _read_gh_url(db_path, "NoBoard") is None

    def test_dry_run_does_not_write_to_db(self, tmp_path):
        """dry_run=True must not write any greenhouse_url rows."""
        db_path  = _make_db(tmp_path, [{"name": "Ramp", "careers_url": "https://ramp.com/careers"}])
        csv_path = tmp_path / "report.csv"

        with patch.object(gh, "probe_slugs", return_value="https://boards.greenhouse.io/ramp"):
            gh.run(db_path=db_path, csv_path=csv_path, dry_run=True)

        # DB should still have NULL
        assert _read_gh_url(db_path, "Ramp") is None

    # ── Idempotency ────────────────────────────────────────────────────────

    def test_idempotent_rerun_does_not_reprobe(self, tmp_path):
        """Second run must not call probe_slugs for companies already enriched."""
        db_path = _make_db(
            tmp_path,
            [{"name": "Ramp",
              "careers_url": "https://ramp.com/careers",
              "greenhouse_url": "https://boards.greenhouse.io/ramp"}],
        )
        csv_path = tmp_path / "report.csv"

        with patch.object(gh, "probe_slugs") as mock_probe:
            gh.run(db_path=db_path, csv_path=csv_path)
        mock_probe.assert_not_called()

    def test_idempotent_rerun_preserves_existing_greenhouse_url(self, tmp_path):
        """Running twice must leave a previously-stored greenhouse_url unchanged."""
        stored = "https://boards.greenhouse.io/ramp"
        db_path = _make_db(
            tmp_path,
            [{"name": "Ramp", "careers_url": "https://ramp.com/careers",
              "greenhouse_url": stored}],
        )
        csv_path = tmp_path / "report.csv"

        with patch.object(gh, "probe_slugs", return_value=None):
            gh.run(db_path=db_path, csv_path=csv_path)

        assert _read_gh_url(db_path, "Ramp") == stored

    # ── Non-Greenhouse companies ───────────────────────────────────────────

    def test_non_greenhouse_company_unchanged(self, tmp_path):
        """A company that uses Lever/Ashby/etc. must end with NULL greenhouse_url."""
        db_path  = _make_db(
            tmp_path,
            [{"name": "Flow", "careers_url": "https://jobs.lever.co/flowlife"}],
        )
        csv_path = tmp_path / "report.csv"

        with patch.object(gh, "probe_slugs", return_value=None):
            gh.run(db_path=db_path, csv_path=csv_path)

        assert _read_gh_url(db_path, "Flow") is None

    # ── Schema migration in run() ──────────────────────────────────────────

    def test_run_adds_greenhouse_url_column_if_missing(self, tmp_path):
        """run() must add the column automatically if absent."""
        # DB without greenhouse_url column
        db_path = _make_db(
            tmp_path,
            [{"name": "Acme", "careers_url": "https://acme.com/careers"}],
        )
        csv_path = tmp_path / "report.csv"

        with patch.object(gh, "probe_slugs", return_value=None):
            gh.run(db_path=db_path, csv_path=csv_path)

        conn = sqlite3.connect(str(db_path))
        cols = {row[1] for row in conn.execute("PRAGMA table_info(companies)")}
        conn.close()
        assert "greenhouse_url" in cols

    # ── CSV report ─────────────────────────────────────────────────────────

    def test_csv_written_with_correct_columns(self, tmp_path):
        db_path  = _make_db(tmp_path, [{"name": "Acme", "careers_url": ""}])
        csv_path = tmp_path / "report.csv"

        with patch.object(gh, "probe_slugs", return_value=None):
            gh.run(db_path=db_path, csv_path=csv_path)

        assert csv_path.exists()
        with open(csv_path, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            rows = list(reader)

        assert len(rows) == 1
        assert set(gh.CSV_FIELDS).issubset(rows[0].keys())

    def test_csv_row_count_matches_companies(self, tmp_path):
        companies = [
            {"name": "A", "careers_url": ""},
            {"name": "B", "careers_url": ""},
            {"name": "C", "careers_url": ""},
        ]
        db_path  = _make_db(tmp_path, companies)
        csv_path = tmp_path / "report.csv"

        with patch.object(gh, "probe_slugs", return_value=None):
            gh.run(db_path=db_path, csv_path=csv_path)

        with open(csv_path, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        assert len(rows) == 3

    def test_csv_already_valid_greenhouse_careers_url(self, tmp_path):
        """A row whose careers_url is already a GH board should be marked already_valid."""
        db_path  = _make_db(
            tmp_path,
            [{"name": "Pinwheel", "careers_url": "https://job-boards.greenhouse.io/pinwheelapi"}],
        )
        csv_path = tmp_path / "report.csv"

        gh.run(db_path=db_path, csv_path=csv_path)  # no HTTP call expected

        with open(csv_path, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        assert rows[0]["validation_status"] == "already_valid"

    # ── Multiple companies, mixed ──────────────────────────────────────────

    def test_mixed_companies(self, tmp_path):
        """
        Three companies:
          - one with GH careers_url (already_valid, no probe)
          - one probe succeeds (newly_found)
          - one probe fails (failed)
        """
        companies = [
            {"name": "Pinwheel",  "careers_url": "https://job-boards.greenhouse.io/pinwheelapi"},
            {"name": "Ramp",      "careers_url": "https://ramp.com/careers"},
            {"name": "NoBoard",   "careers_url": "https://noboard.com/jobs"},
        ]
        db_path  = _make_db(tmp_path, companies)
        csv_path = tmp_path / "report.csv"

        def _fake_probe(slugs):
            if any("ramp" in s for s in slugs):
                return "https://boards.greenhouse.io/ramp"
            return None

        with patch.object(gh, "probe_slugs", side_effect=_fake_probe):
            results = gh.run(db_path=db_path, csv_path=csv_path)

        statuses = {r["company_name"]: r["validation_status"] for r in results}
        assert statuses["Pinwheel"] == "already_valid"
        assert statuses["Ramp"]     == "newly_found"
        assert statuses["NoBoard"]  == "failed"

        assert _read_gh_url(db_path, "Pinwheel") == "https://boards.greenhouse.io/pinwheelapi"
        assert _read_gh_url(db_path, "Ramp")     == "https://boards.greenhouse.io/ramp"
        assert _read_gh_url(db_path, "NoBoard")  is None
