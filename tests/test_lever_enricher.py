"""
Tests for scripts/lever_enricher.py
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
import lever_enricher as lv


# ---------------------------------------------------------------------------
# DB fixture helpers
# ---------------------------------------------------------------------------

def _make_db(tmp_path: Path, companies: list[dict]) -> Path:
    """
    Create a minimal SQLite DB with a companies table and the given rows.
    Supports optional lever_url and greenhouse_url columns.
    """
    db_path = tmp_path / "test.db"
    conn = sqlite3.connect(str(db_path))

    needs_lv_col = any("lever_url"     in c for c in companies)
    needs_gh_col = any("greenhouse_url" in c for c in companies)

    lv_col = ", lever_url TEXT"     if needs_lv_col else ""
    gh_col = ", greenhouse_url TEXT" if needs_gh_col else ""

    conn.execute(f"""
        CREATE TABLE companies (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            name         TEXT NOT NULL,
            careers_url  TEXT DEFAULT '',
            interval_days INTEGER DEFAULT 7
            {gh_col}
            {lv_col}
        )
    """)

    for c in companies:
        if needs_lv_col and needs_gh_col:
            conn.execute(
                "INSERT INTO companies (name, careers_url, greenhouse_url, lever_url) VALUES (?, ?, ?, ?)",
                (c.get("name", "Acme"), c.get("careers_url", ""),
                 c.get("greenhouse_url"), c.get("lever_url")),
            )
        elif needs_lv_col:
            conn.execute(
                "INSERT INTO companies (name, careers_url, lever_url) VALUES (?, ?, ?)",
                (c.get("name", "Acme"), c.get("careers_url", ""), c.get("lever_url")),
            )
        elif needs_gh_col:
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


def _read_lever_url(db_path: Path, name: str) -> str | None:
    conn = sqlite3.connect(str(db_path))
    row = conn.execute(
        "SELECT lever_url FROM companies WHERE name = ?", (name,)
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


def _read_greenhouse_url(db_path: Path, name: str) -> str | None:
    conn = sqlite3.connect(str(db_path))
    row = conn.execute(
        "SELECT greenhouse_url FROM companies WHERE name = ?", (name,)
    ).fetchone()
    conn.close()
    return row[0] if row else None


# ===========================================================================
# 1. parse_lever_slug
# ===========================================================================

class TestParseLeverSlug:
    def test_jobs_lever_host(self):
        assert lv.parse_lever_slug("https://jobs.lever.co/ramp") == "ramp"

    def test_extra_path_segments_ignored(self):
        assert lv.parse_lever_slug("https://jobs.lever.co/ramp/uuid1/apply") == "ramp"

    def test_query_params_ignored(self):
        assert lv.parse_lever_slug("https://jobs.lever.co/ramp?lever-source=xyz") == "ramp"

    def test_non_lever_url_returns_none(self):
        assert lv.parse_lever_slug("https://www.ramp.com/careers") is None

    def test_empty_string_returns_none(self):
        assert lv.parse_lever_slug("") is None

    def test_greenhouse_url_returns_none(self):
        assert lv.parse_lever_slug("https://boards.greenhouse.io/ramp") is None

    def test_lever_apply_url_returns_slug(self):
        # apply URL still has the slug as first segment
        assert lv.parse_lever_slug("https://jobs.lever.co/acme/uuid/apply") == "acme"


# ===========================================================================
# 2. company_name_to_slugs
# ===========================================================================

class TestCompanyNameToSlugs:
    def test_single_word(self):
        assert "ramp" in lv.company_name_to_slugs("Ramp")

    def test_two_word_joined(self):
        assert "cockroachlabs" in lv.company_name_to_slugs("Cockroach Labs")

    def test_two_word_hyphenated_also_included(self):
        assert "cockroach-labs" in lv.company_name_to_slugs("Cockroach Labs")

    def test_multi_word_with_ai(self):
        slugs = lv.company_name_to_slugs("Scale AI")
        assert "scaleai" in slugs

    def test_empty_name_returns_empty_list(self):
        assert lv.company_name_to_slugs("") == []

    def test_whitespace_only_returns_empty_list(self):
        assert lv.company_name_to_slugs("   ") == []

    def test_no_duplicates(self):
        slugs = lv.company_name_to_slugs("Ramp")
        assert len(slugs) == len(set(slugs))


# ===========================================================================
# 3. ensure_lever_url_column  (schema migration)
# ===========================================================================

class TestEnsureLeverUrlColumn:
    def test_adds_column_when_missing(self, tmp_path):
        db_path = tmp_path / "test.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute("CREATE TABLE companies (id INTEGER PRIMARY KEY, name TEXT)")
        conn.commit()

        lv.ensure_lever_url_column(conn)

        cols = {row[1] for row in conn.execute("PRAGMA table_info(companies)")}
        assert "lever_url" in cols
        conn.close()

    def test_idempotent_when_column_already_exists(self, tmp_path):
        db_path = tmp_path / "test.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            "CREATE TABLE companies "
            "(id INTEGER PRIMARY KEY, name TEXT, lever_url TEXT)"
        )
        conn.commit()

        # Should not raise
        lv.ensure_lever_url_column(conn)

        cols = {row[1] for row in conn.execute("PRAGMA table_info(companies)")}
        assert "lever_url" in cols
        conn.close()

    def test_careers_url_and_greenhouse_url_untouched(self, tmp_path):
        db_path = tmp_path / "test.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            "CREATE TABLE companies "
            "(id INTEGER PRIMARY KEY, name TEXT, careers_url TEXT, greenhouse_url TEXT)"
        )
        conn.commit()

        lv.ensure_lever_url_column(conn)

        cols = {row[1] for row in conn.execute("PRAGMA table_info(companies)")}
        assert "careers_url"   in cols
        assert "greenhouse_url" in cols
        assert "lever_url"     in cols
        conn.close()


# ===========================================================================
# 4. is_valid_lever_board  (HTTP mocked)
# ===========================================================================

class TestIsValidLeverBoard:
    def test_valid_body_with_jobs_container(self):
        body = b'<div class="lever-jobs-container">...</div>'
        with patch.object(lv, "_fetch_url", return_value=body):
            assert lv.is_valid_lever_board("https://jobs.lever.co/acme") is True

    def test_valid_body_with_cdn_marker(self):
        body = b'<script src="https://cdn.lever.co/app.js"></script>'
        with patch.object(lv, "_fetch_url", return_value=body):
            assert lv.is_valid_lever_board("https://jobs.lever.co/acme") is True

    def test_404_returns_false(self):
        with patch.object(lv, "_fetch_url", return_value=None):
            assert lv.is_valid_lever_board("https://jobs.lever.co/nonexistent") is False

    def test_body_without_markers_returns_false(self):
        body = b"<html><body><h1>Not Found</h1></body></html>"
        with patch.object(lv, "_fetch_url", return_value=body):
            assert lv.is_valid_lever_board("https://jobs.lever.co/acme") is False

    def test_empty_body_returns_false(self):
        with patch.object(lv, "_fetch_url", return_value=b""):
            assert lv.is_valid_lever_board("https://jobs.lever.co/acme") is False


# ===========================================================================
# 5. enrich_company  (unit — HTTP fully mocked)
# ===========================================================================

class TestEnrichCompany:
    # ── Case 0a: lever_url already in DB ─────────────────────────────────

    def test_existing_lever_url_skipped(self):
        company = {
            "name": "Acme",
            "careers_url": "https://www.acme.com/careers",
            "greenhouse_url": None,
            "lever_url": "https://jobs.lever.co/acme",
        }
        result = lv.enrich_company(company)
        assert result["validation_status"] == "already_valid"
        assert result["save_url"] is None

    def test_existing_lever_url_not_probed(self):
        company = {
            "name": "Acme",
            "careers_url": "https://www.acme.com/careers",
            "greenhouse_url": None,
            "lever_url": "https://jobs.lever.co/acme",
        }
        with patch.object(lv, "probe_slugs") as mock_probe:
            lv.enrich_company(company)
        mock_probe.assert_not_called()

    # ── Case 0b: greenhouse_url already set → skip ────────────────────────

    def test_greenhouse_url_present_skips_lever(self):
        company = {
            "name": "GHCo",
            "careers_url": "https://www.ghco.com/careers",
            "greenhouse_url": "https://boards.greenhouse.io/ghco",
            "lever_url": None,
        }
        result = lv.enrich_company(company)
        assert result["validation_status"] == "skipped"
        assert result["save_url"] is None

    def test_greenhouse_url_not_probed(self):
        company = {
            "name": "GHCo",
            "careers_url": "",
            "greenhouse_url": "https://boards.greenhouse.io/ghco",
            "lever_url": None,
        }
        with patch.object(lv, "probe_slugs") as mock_probe:
            lv.enrich_company(company)
        mock_probe.assert_not_called()

    # ── Case 1: careers_url is already a Lever URL ────────────────────────

    def test_careers_url_already_lever(self):
        company = {
            "name": "LeverCo",
            "careers_url": "https://jobs.lever.co/levercofoo",
            "greenhouse_url": None,
            "lever_url": None,
        }
        result = lv.enrich_company(company)
        assert result["validation_status"] == "already_valid"
        assert result["save_url"] == "https://jobs.lever.co/levercofoo"

    def test_careers_url_lever_normalised(self):
        company = {
            "name": "Acme",
            "careers_url": "https://jobs.lever.co/acme/uuid1/apply",
            "greenhouse_url": None,
            "lever_url": None,
        }
        result = lv.enrich_company(company)
        assert result["save_url"] == "https://jobs.lever.co/acme"

    # ── Case 2: probe succeeds ────────────────────────────────────────────

    def test_newly_found_board_saved(self):
        company = {
            "name": "Ramp",
            "careers_url": "https://ramp.com/careers",
            "greenhouse_url": None,
            "lever_url": None,
        }
        with patch.object(lv, "probe_slugs", return_value="https://jobs.lever.co/ramp"):
            result = lv.enrich_company(company)
        assert result["validation_status"] == "newly_found"
        assert result["save_url"] == "https://jobs.lever.co/ramp"

    # ── Case 2: probe fails ───────────────────────────────────────────────

    def test_probe_failure_leaves_null(self):
        company = {
            "name": "NoBoard Corp",
            "careers_url": "https://noboard.com/careers",
            "greenhouse_url": None,
            "lever_url": None,
        }
        with patch.object(lv, "probe_slugs", return_value=None):
            result = lv.enrich_company(company)
        assert result["validation_status"] == "failed"
        assert result["save_url"] is None

    def test_careers_url_never_appears_as_save_url_for_non_lever(self):
        company = {
            "name": "NoBoard Corp",
            "careers_url": "https://noboard.com/careers",
            "greenhouse_url": None,
            "lever_url": None,
        }
        with patch.object(lv, "probe_slugs", return_value=None):
            result = lv.enrich_company(company)
        assert result["save_url"] != company["careers_url"]

    def test_empty_name_skipped(self):
        company = {"name": "", "careers_url": "", "greenhouse_url": None, "lever_url": None}
        result = lv.enrich_company(company)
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

        with patch.object(lv, "probe_slugs", return_value=None):
            lv.run(db_path=db_path, csv_path=csv_path)

        assert _read_careers_url(db_path, "Ramp") == original

    def test_greenhouse_url_never_modified(self, tmp_path):
        """greenhouse_url must never be touched."""
        original_gh = "https://boards.greenhouse.io/ramp"
        db_path = _make_db(tmp_path, [{
            "name": "Ramp",
            "careers_url": "",
            "greenhouse_url": original_gh,
            "lever_url": None,
        }])
        csv_path = tmp_path / "report.csv"

        with patch.object(lv, "probe_slugs", return_value=None):
            lv.run(db_path=db_path, csv_path=csv_path)

        assert _read_greenhouse_url(db_path, "Ramp") == original_gh

    def test_validated_url_saved_to_db(self, tmp_path):
        db_path  = _make_db(tmp_path, [{"name": "Ramp", "careers_url": "https://ramp.com/careers"}])
        csv_path = tmp_path / "report.csv"

        with patch.object(lv, "probe_slugs", return_value="https://jobs.lever.co/ramp"):
            lv.run(db_path=db_path, csv_path=csv_path)

        assert _read_lever_url(db_path, "Ramp") == "https://jobs.lever.co/ramp"

    def test_unvalidated_url_not_saved(self, tmp_path):
        db_path  = _make_db(tmp_path, [{"name": "NoBoard", "careers_url": "https://noboard.com/jobs"}])
        csv_path = tmp_path / "report.csv"

        with patch.object(lv, "probe_slugs", return_value=None):
            lv.run(db_path=db_path, csv_path=csv_path)

        assert _read_lever_url(db_path, "NoBoard") is None

    def test_dry_run_does_not_write_to_db(self, tmp_path):
        db_path  = _make_db(tmp_path, [{"name": "Ramp", "careers_url": "https://ramp.com/careers"}])
        csv_path = tmp_path / "report.csv"

        with patch.object(lv, "probe_slugs", return_value="https://jobs.lever.co/ramp"):
            lv.run(db_path=db_path, csv_path=csv_path, dry_run=True)

        assert _read_lever_url(db_path, "Ramp") is None

    # ── Idempotency ────────────────────────────────────────────────────────

    def test_idempotent_rerun_does_not_reprobe(self, tmp_path):
        db_path = _make_db(
            tmp_path,
            [{"name": "Ramp",
              "careers_url": "https://ramp.com/careers",
              "lever_url": "https://jobs.lever.co/ramp"}],
        )
        csv_path = tmp_path / "report.csv"

        with patch.object(lv, "probe_slugs") as mock_probe:
            lv.run(db_path=db_path, csv_path=csv_path)
        mock_probe.assert_not_called()

    def test_idempotent_rerun_preserves_existing_lever_url(self, tmp_path):
        stored  = "https://jobs.lever.co/ramp"
        db_path = _make_db(
            tmp_path,
            [{"name": "Ramp", "careers_url": "https://ramp.com/careers",
              "lever_url": stored}],
        )
        csv_path = tmp_path / "report.csv"

        with patch.object(lv, "probe_slugs", return_value=None):
            lv.run(db_path=db_path, csv_path=csv_path)

        assert _read_lever_url(db_path, "Ramp") == stored

    # ── Greenhouse-URL companies are skipped ───────────────────────────────

    def test_company_with_greenhouse_url_not_probed(self, tmp_path):
        db_path = _make_db(
            tmp_path,
            [{"name": "GHCo",
              "careers_url": "",
              "greenhouse_url": "https://boards.greenhouse.io/ghco",
              "lever_url": None}],
        )
        csv_path = tmp_path / "report.csv"

        with patch.object(lv, "probe_slugs") as mock_probe:
            results = lv.run(db_path=db_path, csv_path=csv_path)

        mock_probe.assert_not_called()
        assert results[0]["validation_status"] == "skipped"
        assert _read_lever_url(db_path, "GHCo") is None

    def test_company_with_greenhouse_url_greenhouse_url_unchanged(self, tmp_path):
        original_gh = "https://boards.greenhouse.io/ghco"
        db_path = _make_db(
            tmp_path,
            [{"name": "GHCo",
              "careers_url": "",
              "greenhouse_url": original_gh,
              "lever_url": None}],
        )
        csv_path = tmp_path / "report.csv"

        with patch.object(lv, "probe_slugs", return_value=None):
            lv.run(db_path=db_path, csv_path=csv_path)

        assert _read_greenhouse_url(db_path, "GHCo") == original_gh

    # ── Schema migration in run() ──────────────────────────────────────────

    def test_run_adds_lever_url_column_if_missing(self, tmp_path):
        db_path  = _make_db(tmp_path, [{"name": "Acme", "careers_url": ""}])
        csv_path = tmp_path / "report.csv"

        with patch.object(lv, "probe_slugs", return_value=None):
            lv.run(db_path=db_path, csv_path=csv_path)

        conn = sqlite3.connect(str(db_path))
        cols = {row[1] for row in conn.execute("PRAGMA table_info(companies)")}
        conn.close()
        assert "lever_url" in cols

    # ── CSV report ─────────────────────────────────────────────────────────

    def test_csv_written_with_correct_columns(self, tmp_path):
        db_path  = _make_db(tmp_path, [{"name": "Acme", "careers_url": ""}])
        csv_path = tmp_path / "report.csv"

        with patch.object(lv, "probe_slugs", return_value=None):
            lv.run(db_path=db_path, csv_path=csv_path)

        assert csv_path.exists()
        with open(csv_path, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            rows = list(reader)

        assert len(rows) == 1
        assert set(lv.CSV_FIELDS).issubset(rows[0].keys())

    def test_csv_row_count_matches_companies(self, tmp_path):
        companies = [{"name": "A"}, {"name": "B"}, {"name": "C"}]
        db_path  = _make_db(tmp_path, companies)
        csv_path = tmp_path / "report.csv"

        with patch.object(lv, "probe_slugs", return_value=None):
            lv.run(db_path=db_path, csv_path=csv_path)

        with open(csv_path, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        assert len(rows) == 3

    def test_csv_lever_careers_url_marked_already_valid(self, tmp_path):
        db_path = _make_db(
            tmp_path,
            [{"name": "LeverCo", "careers_url": "https://jobs.lever.co/levercofoo"}],
        )
        csv_path = tmp_path / "report.csv"

        lv.run(db_path=db_path, csv_path=csv_path)

        with open(csv_path, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        assert rows[0]["validation_status"] == "already_valid"

    # ── Mixed companies ────────────────────────────────────────────────────

    def test_mixed_companies(self, tmp_path):
        companies = [
            {"name": "LeverCo",  "careers_url": "https://jobs.lever.co/levercofoo"},
            {"name": "Ramp",     "careers_url": "https://ramp.com/careers"},
            {"name": "NoBoard",  "careers_url": "https://noboard.com/jobs"},
        ]
        db_path  = _make_db(tmp_path, companies)
        csv_path = tmp_path / "report.csv"

        def _fake_probe(slugs):
            if any("ramp" in s for s in slugs):
                return "https://jobs.lever.co/ramp"
            return None

        with patch.object(lv, "probe_slugs", side_effect=_fake_probe):
            results = lv.run(db_path=db_path, csv_path=csv_path)

        statuses = {r["company_name"]: r["validation_status"] for r in results}
        assert statuses["LeverCo"] == "already_valid"
        assert statuses["Ramp"]    == "newly_found"
        assert statuses["NoBoard"] == "failed"

        assert _read_lever_url(db_path, "LeverCo") == "https://jobs.lever.co/levercofoo"
        assert _read_lever_url(db_path, "Ramp")    == "https://jobs.lever.co/ramp"
        assert _read_lever_url(db_path, "NoBoard") is None

    def test_greenhouse_company_excluded_from_lever_results_in_skipped(self, tmp_path):
        companies = [
            {"name": "GHCo",  "careers_url": "", "greenhouse_url": "https://boards.greenhouse.io/ghco", "lever_url": None},
            {"name": "LvCo",  "careers_url": "https://jobs.lever.co/lvco",  "greenhouse_url": None,   "lever_url": None},
        ]
        db_path  = _make_db(tmp_path, companies)
        csv_path = tmp_path / "report.csv"

        lv.run(db_path=db_path, csv_path=csv_path)

        statuses_by_name = {}
        with open(csv_path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                statuses_by_name[row["company_name"]] = row["validation_status"]

        assert statuses_by_name["GHCo"] == "skipped"
        assert statuses_by_name["LvCo"] == "already_valid"
        assert _read_lever_url(db_path, "GHCo") is None
        assert _read_lever_url(db_path, "LvCo") == "https://jobs.lever.co/lvco"
