"""Tests for Lever tab: get_lever_companies, filter_jobs_by_window (Lever),
_batch_sync_lever, schema migrations, scoring, and helpers."""
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import app as _app


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture()
def tmp_db(tmp_path, monkeypatch):
    """Fresh DB in a temp file, patched into app, with caches cleared."""
    db_file = str(tmp_path / "test.db")
    monkeypatch.setattr(_app, "DB_PATH", db_file)
    _app.get_companies.clear()
    _app._load_stats_data.clear()
    _app.get_greenhouse_companies.clear()
    _app.get_lever_companies.clear()
    _app.get_postings.clear()
    _app.get_greenhouse_suppressed.clear()
    _app.init_db()
    yield db_file
    _app.get_companies.clear()
    _app._load_stats_data.clear()
    _app.get_greenhouse_companies.clear()
    _app.get_lever_companies.clear()
    _app.get_postings.clear()
    _app.get_greenhouse_suppressed.clear()


def _insert_company(db_path, name, lever_url=None, greenhouse_url=None):
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO companies (name, lever_url, greenhouse_url) VALUES (?, ?, ?)",
        (name, lever_url, greenhouse_url),
    )
    conn.commit()
    conn.close()
    _app.get_lever_companies.clear()
    _app.get_greenhouse_companies.clear()


def _make_lever_job(url, updated_at, title="Product Manager", location="Remote",
                    categories=None, content="", created_at_ms=None):
    """Build a normalized Lever job dict (as returned by fetch_lever_jobs)."""
    now_ms = int(datetime.now(tz=timezone.utc).timestamp() * 1000)
    cats = categories or {
        "location": location,
        "department": "",
        "team": "",
        "commitment": "Full-time",
    }
    return {
        "hostedUrl":       url,
        "text":            title,
        "categories":      cats,
        "description":     content,
        "descriptionPlain": "",
        "createdAt":       created_at_ms or now_ms,
        "workplaceType":   "",
        # normalized by fetch_lever_jobs:
        "updated_at":      updated_at,
    }


def _now_iso(delta=None):
    dt = datetime.now(tz=timezone.utc)
    if delta:
        dt = dt + delta
    return dt.isoformat()


# ---------------------------------------------------------------------------
# TestLeverSchemaInit
# ---------------------------------------------------------------------------

class TestLeverSchemaInit:
    def test_lever_url_col_exists(self, tmp_db):
        conn = sqlite3.connect(tmp_db)
        cols = {row[1] for row in conn.execute("PRAGMA table_info(companies)")}
        conn.close()
        assert "lever_url" in cols

    def test_lever_url_col_is_nullable(self, tmp_db):
        conn = sqlite3.connect(tmp_db)
        rows = conn.execute("PRAGMA table_info(companies)").fetchall()
        col = next((r for r in rows if r[1] == "lever_url"), None)
        conn.close()
        assert col is not None
        # notnull == 0 means nullable
        assert col[3] == 0

    def test_greenhouse_url_still_exists(self, tmp_db):
        conn = sqlite3.connect(tmp_db)
        cols = {row[1] for row in conn.execute("PRAGMA table_info(companies)")}
        conn.close()
        assert "greenhouse_url" in cols


# ---------------------------------------------------------------------------
# TestGetLeverCompanies
# ---------------------------------------------------------------------------

class TestGetLeverCompanies:
    def test_null_url_excluded(self, tmp_db):
        _insert_company(tmp_db, "NoURL", lever_url=None)
        rows = _app.get_lever_companies()
        assert all(r[1] != "NoURL" for r in rows)

    def test_empty_string_url_excluded(self, tmp_db):
        _insert_company(tmp_db, "EmptyURL", lever_url="")
        rows = _app.get_lever_companies()
        assert all(r[1] != "EmptyURL" for r in rows)

    def test_valid_url_included(self, tmp_db):
        _insert_company(tmp_db, "GoodCo", lever_url="https://jobs.lever.co/goodco")
        rows = _app.get_lever_companies()
        names = [r[1] for r in rows]
        assert "GoodCo" in names

    def test_ordered_by_name(self, tmp_db):
        for name in ["Zebra", "Apple", "Mango"]:
            _insert_company(tmp_db, name, lever_url=f"https://jobs.lever.co/{name.lower()}")
        rows = _app.get_lever_companies()
        names = [r[1] for r in rows]
        assert names == sorted(names)

    def test_returns_id_name_url(self, tmp_db):
        _insert_company(tmp_db, "Widgets", lever_url="https://jobs.lever.co/widgets")
        rows = _app.get_lever_companies()
        assert len(rows[0]) == 3  # (id, name, lever_url)

    def test_does_not_return_greenhouse_only_companies(self, tmp_db):
        _insert_company(tmp_db, "GHOnly", greenhouse_url="https://boards.greenhouse.io/ghonly", lever_url=None)
        rows = _app.get_lever_companies()
        assert all(r[1] != "GHOnly" for r in rows)


# ---------------------------------------------------------------------------
# TestFilterJobsByWindowLever  (reuses filter_jobs_by_window with Lever jobs)
# ---------------------------------------------------------------------------

class TestFilterJobsByWindowLever:
    def test_within_window_included(self):
        job = _make_lever_job("https://jobs.lever.co/a/1", _now_iso(timedelta(minutes=-30)))
        result = _app.filter_jobs_by_window([job], timedelta(hours=1))
        assert len(result) == 1

    def test_outside_window_excluded(self):
        job = _make_lever_job("https://jobs.lever.co/a/2", _now_iso(timedelta(days=-10)))
        result = _app.filter_jobs_by_window([job], timedelta(days=7))
        assert len(result) == 0

    def test_no_timestamp_skipped(self):
        job = {"hostedUrl": "https://jobs.lever.co/a/3", "text": "PM"}
        result = _app.filter_jobs_by_window([job], timedelta(days=1))
        assert len(result) == 0

    def test_empty_jobs_list(self):
        assert _app.filter_jobs_by_window([], timedelta(days=1)) == []


# ---------------------------------------------------------------------------
# TestBatchSyncLever
# ---------------------------------------------------------------------------

class TestBatchSyncLever:
    def test_new_job_inserted(self, tmp_db):
        job = _make_lever_job("https://jobs.lever.co/acme/uuid1", _now_iso())
        ins, skp = _app._batch_sync_lever("Acme", [job])
        assert ins == 1 and skp == 0
        conn = sqlite3.connect(tmp_db)
        row = conn.execute("SELECT company, role, url, source FROM job_postings").fetchone()
        conn.close()
        assert row == ("Acme", "Product Manager", "https://jobs.lever.co/acme/uuid1", "lever")

    def test_source_is_lever(self, tmp_db):
        job = _make_lever_job("https://jobs.lever.co/acme/uuid2", _now_iso())
        _app._batch_sync_lever("Acme", [job])
        conn = sqlite3.connect(tmp_db)
        source = conn.execute("SELECT source FROM job_postings").fetchone()[0]
        conn.close()
        assert source == "lever"

    def test_duplicate_url_skipped(self, tmp_db):
        job = _make_lever_job("https://jobs.lever.co/dup/uuid3", _now_iso())
        _app._batch_sync_lever("Acme", [job])
        ins, skp = _app._batch_sync_lever("Acme", [job])
        assert ins == 0 and skp == 1

    def test_idempotent_multi_sync_single_row(self, tmp_db):
        job = _make_lever_job("https://jobs.lever.co/once/uuid4", _now_iso())
        _app._batch_sync_lever("Acme", [job])
        _app._batch_sync_lever("Acme", [job])
        conn = sqlite3.connect(tmp_db)
        count = conn.execute("SELECT COUNT(*) FROM job_postings").fetchone()[0]
        conn.close()
        assert count == 1

    def test_empty_jobs_returns_zero(self, tmp_db):
        ins, skp = _app._batch_sync_lever("Acme", [])
        assert ins == 0 and skp == 0

    def test_no_hosted_url_skipped(self, tmp_db):
        job = {"text": "PM", "updated_at": _now_iso(), "categories": {}}
        ins, skp = _app._batch_sync_lever("Acme", [job])
        assert ins == 0 and skp == 1

    def test_location_stored(self, tmp_db):
        job = _make_lever_job("https://jobs.lever.co/loc/uuid5", _now_iso(), location="New York, NY")
        _app._batch_sync_lever("Acme", [job])
        conn = sqlite3.connect(tmp_db)
        loc = conn.execute("SELECT location FROM job_postings").fetchone()[0]
        conn.close()
        assert loc == "New York, NY"

    def test_update_preserves_status(self, tmp_db):
        job = _make_lever_job("https://jobs.lever.co/prs/uuid6", _now_iso())
        _app._batch_sync_lever("Acme", [job])
        conn = sqlite3.connect(tmp_db)
        conn.execute("UPDATE job_postings SET status = 'Applied'")
        conn.commit()
        conn.close()
        # Re-sync with updated title
        job2 = _make_lever_job("https://jobs.lever.co/prs/uuid6", _now_iso(), title="Senior PM")
        _app._batch_sync_lever("Acme", [job2])
        conn = sqlite3.connect(tmp_db)
        row = conn.execute("SELECT status, role FROM job_postings").fetchone()
        conn.close()
        assert row[0] == "Applied"
        assert row[1] == "Senior PM"

    def test_update_preserves_notes(self, tmp_db):
        job = _make_lever_job("https://jobs.lever.co/prn/uuid7", _now_iso())
        _app._batch_sync_lever("Acme", [job])
        conn = sqlite3.connect(tmp_db)
        conn.execute("UPDATE job_postings SET notes = 'follow up'")
        conn.commit()
        conn.close()
        _app._batch_sync_lever("Acme", [job])
        conn = sqlite3.connect(tmp_db)
        notes = conn.execute("SELECT notes FROM job_postings").fetchone()[0]
        conn.close()
        assert notes == "follow up"

    def test_insert_stores_department(self, tmp_db):
        job = _make_lever_job(
            "https://jobs.lever.co/dept/uuid8", _now_iso(),
            categories={"location": "NY", "department": "Product", "team": "Core", "commitment": "Full-time"},
        )
        _app._batch_sync_lever("Acme", [job])
        conn = sqlite3.connect(tmp_db)
        dept = conn.execute("SELECT department FROM job_postings").fetchone()[0]
        conn.close()
        assert dept == "Product"

    def test_insert_stores_description(self, tmp_db):
        html = "<p>We are <b>hiring</b>.</p>"
        job = _make_lever_job("https://jobs.lever.co/desc/uuid9", _now_iso(), content=html)
        _app._batch_sync_lever("Acme", [job])
        conn = sqlite3.connect(tmp_db)
        row = conn.execute("SELECT description_html, description_text FROM job_postings").fetchone()
        conn.close()
        assert row[0] == html
        # descriptionPlain is empty, so falls back to _html_to_text
        assert "hiring" in row[1]


# ---------------------------------------------------------------------------
# TestLeverScoring
# ---------------------------------------------------------------------------

class TestLeverScoring:
    def test_score_all_lever_jobs_scores_lever_rows(self, tmp_db):
        job = _make_lever_job("https://jobs.lever.co/sc/uuid10", _now_iso(),
                              title="Product Manager", location="New York, NY")
        _app._batch_sync_lever("Acme", [job])
        # Unset score to simulate fresh insert
        conn = sqlite3.connect(tmp_db)
        conn.execute("UPDATE job_postings SET fit_score=NULL, fit_bucket=NULL")
        conn.commit()
        conn.close()

        count = _app.score_all_lever_jobs()
        assert count == 1

        conn = sqlite3.connect(tmp_db)
        row = conn.execute("SELECT fit_score, fit_bucket FROM job_postings WHERE source='lever'").fetchone()
        conn.close()
        assert row[0] is not None
        assert row[1] is not None

    def test_score_all_lever_jobs_does_not_score_manual(self, tmp_db):
        # Insert a manual posting
        _app.add_posting("Manual Co", "PM", "https://example.com", "2026-01-01")
        count = _app.score_all_lever_jobs()
        assert count == 0

        conn = sqlite3.connect(tmp_db)
        row = conn.execute(
            "SELECT fit_score FROM job_postings WHERE source='manual'"
        ).fetchone()
        conn.close()
        # Manual jobs should remain unscored
        assert row[0] is None

    def test_score_all_lever_jobs_does_not_score_greenhouse(self, tmp_db):
        # Simulate a greenhouse row
        conn = sqlite3.connect(tmp_db)
        conn.execute(
            "INSERT INTO job_postings (company, role, url, date_added, source) "
            "VALUES ('GHCo', 'Engineer', 'https://gh.io/j', '2026-01-01', 'greenhouse')"
        )
        conn.commit()
        conn.close()
        _app.score_all_lever_jobs()
        conn = sqlite3.connect(tmp_db)
        row = conn.execute(
            "SELECT fit_score FROM job_postings WHERE source='greenhouse'"
        ).fetchone()
        conn.close()
        assert row[0] is None


# ---------------------------------------------------------------------------
# TestLeverTsToIso
# ---------------------------------------------------------------------------

class TestLeverTsToIso:
    def test_converts_ms_to_iso(self):
        ms = 1708924800000  # 2024-02-26T00:00:00+00:00
        result = _app._lever_ts_to_iso(ms)
        assert "2024-02-26" in result

    def test_zero_returns_empty(self):
        assert _app._lever_ts_to_iso(0) == ""

    def test_none_returns_empty(self):
        assert _app._lever_ts_to_iso(None) == ""


# ---------------------------------------------------------------------------
# TestLeverSlugFromUrl
# ---------------------------------------------------------------------------

class TestLeverSlugFromUrl:
    def test_extracts_slug(self):
        assert _app._lever_slug_from_url("https://jobs.lever.co/acme") == "acme"

    def test_extracts_slug_with_trailing_path(self):
        assert _app._lever_slug_from_url("https://jobs.lever.co/acme/uuid1") == "acme"


# ---------------------------------------------------------------------------
# TestExtractLeverRichFields
# ---------------------------------------------------------------------------

class TestExtractLeverRichFields:
    def test_extracts_role_and_url(self):
        job = {
            "text": "Product Manager",
            "hostedUrl": "https://jobs.lever.co/acme/uuid1",
            "categories": {"location": "NY", "department": "Product",
                           "team": "Core", "commitment": "Full-time"},
            "description": "",
            "workplaceType": "hybrid",
            "createdAt": 1708924800000,
        }
        fields = _app._extract_lever_rich_fields(job)
        assert fields["role"] == "Product Manager"
        assert fields["url"] == "https://jobs.lever.co/acme/uuid1"
        assert fields["location"] == "NY"
        assert fields["department"] == "Product"
        assert fields["team"] == "Core"
        assert fields["employment_type"] == "Full-time"
        assert fields["workplace_type"] == "hybrid"
        assert "2024-02-26" in fields["first_published_at"]

    def test_missing_categories_defaults_to_empty(self):
        job = {"text": "PM", "hostedUrl": "https://jobs.lever.co/x/1"}
        fields = _app._extract_lever_rich_fields(job)
        assert fields["location"] == ""
        assert fields["department"] == ""

    def test_description_html_stored(self):
        job = {
            "text": "PM", "hostedUrl": "https://jobs.lever.co/x/2",
            "description": "<p>Great role</p>",
        }
        fields = _app._extract_lever_rich_fields(job)
        assert fields["description_html"] == "<p>Great role</p>"
        assert "Great role" in fields["description_text"]

    def test_plain_text_preferred_over_html_conversion(self):
        job = {
            "text": "PM", "hostedUrl": "https://jobs.lever.co/x/3",
            "description": "<p>Some HTML</p>",
            "descriptionPlain": "Plain text here",
        }
        fields = _app._extract_lever_rich_fields(job)
        assert fields["description_text"] == "Plain text here"
