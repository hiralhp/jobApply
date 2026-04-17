"""Tests for Greenhouse tab: get_greenhouse_companies, filter_jobs_by_window,
_batch_sync_greenhouse, schema migrations, and the panel helper logic."""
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
    _app.get_postings.clear()
    _app.get_greenhouse_suppressed.clear()
    _app.init_db()
    yield db_file
    _app.get_companies.clear()
    _app._load_stats_data.clear()
    _app.get_greenhouse_companies.clear()
    _app.get_postings.clear()
    _app.get_greenhouse_suppressed.clear()


def _insert_company(db_path, name, greenhouse_url=None):
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO companies (name, greenhouse_url) VALUES (?, ?)",
        (name, greenhouse_url),
    )
    conn.commit()
    conn.close()
    _app.get_greenhouse_companies.clear()


def _make_job(url, updated_at, title="Engineer", location="Remote", job_id=None,
              departments=None, offices=None, content="", metadata=None,
              first_published=None):
    j = {
        "absolute_url": url,
        "title": title,
        "updated_at": updated_at,
        "location": {"name": location},
        "departments": departments or [],
        "offices": offices or [],
        "content": content,
        "metadata": metadata or [],
    }
    if job_id is not None:
        j["id"] = job_id
    if first_published is not None:
        j["first_published"] = first_published
    return j


def _now_iso(delta=None):
    dt = datetime.now(tz=timezone.utc)
    if delta:
        dt = dt + delta
    return dt.isoformat()


# ---------------------------------------------------------------------------
# TestGreenhouseSchemaInit
# ---------------------------------------------------------------------------

class TestGreenhouseSchemaInit:
    def test_greenhouse_url_col_exists(self, tmp_db):
        conn = sqlite3.connect(tmp_db)
        cols = {row[1] for row in conn.execute("PRAGMA table_info(companies)")}
        conn.close()
        assert "greenhouse_url" in cols

    def test_source_col_exists_on_job_postings(self, tmp_db):
        conn = sqlite3.connect(tmp_db)
        cols = {row[1] for row in conn.execute("PRAGMA table_info(job_postings)")}
        conn.close()
        assert "source" in cols

    def test_source_col_default_manual(self, tmp_db):
        _app.add_posting("Acme", "SWE", "https://example.com/job1", "2026-01-01")
        conn = sqlite3.connect(tmp_db)
        row = conn.execute("SELECT source FROM job_postings LIMIT 1").fetchone()
        conn.close()
        assert row[0] == "manual"


# ---------------------------------------------------------------------------
# TestGetGreenhouseCompanies
# ---------------------------------------------------------------------------

class TestGetGreenhouseCompanies:
    def test_null_url_excluded(self, tmp_db):
        _insert_company(tmp_db, "NoURL", greenhouse_url=None)
        rows = _app.get_greenhouse_companies()
        assert all(r[1] != "NoURL" for r in rows)

    def test_empty_string_url_excluded(self, tmp_db):
        _insert_company(tmp_db, "EmptyURL", greenhouse_url="")
        rows = _app.get_greenhouse_companies()
        assert all(r[1] != "EmptyURL" for r in rows)

    def test_valid_url_included(self, tmp_db):
        _insert_company(tmp_db, "GoodCo", greenhouse_url="https://boards.greenhouse.io/goodco")
        rows = _app.get_greenhouse_companies()
        names = [r[1] for r in rows]
        assert "GoodCo" in names

    def test_ordered_by_name(self, tmp_db):
        for name in ["Zebra", "Apple", "Mango"]:
            _insert_company(tmp_db, name, greenhouse_url=f"https://boards.greenhouse.io/{name.lower()}")
        rows = _app.get_greenhouse_companies()
        names = [r[1] for r in rows]
        assert names == sorted(names)

    def test_returns_id_name_url(self, tmp_db):
        _insert_company(tmp_db, "Widgets", greenhouse_url="https://boards.greenhouse.io/widgets")
        rows = _app.get_greenhouse_companies()
        assert len(rows[0]) == 3  # (id, name, greenhouse_url)


# ---------------------------------------------------------------------------
# TestFilterJobsByWindow
# ---------------------------------------------------------------------------

class TestFilterJobsByWindow:
    def test_within_window_included(self):
        job = _make_job("https://gh.io/j1", _now_iso(timedelta(minutes=-30)))
        result = _app.filter_jobs_by_window([job], timedelta(hours=1))
        assert len(result) == 1

    def test_outside_window_excluded(self):
        job = _make_job("https://gh.io/j2", _now_iso(timedelta(days=-10)))
        result = _app.filter_jobs_by_window([job], timedelta(days=7))
        assert len(result) == 0

    def test_no_timestamp_skipped(self):
        job = {"absolute_url": "https://gh.io/j3", "title": "Dev", "location": {"name": "NY"}}
        result = _app.filter_jobs_by_window([job], timedelta(days=1))
        assert len(result) == 0

    def test_midnight_skipped_for_sub_day_window(self):
        # Midnight UTC timestamp — looks like day-level data; skip for sub-day windows
        midnight = datetime.now(tz=timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        job = _make_job("https://gh.io/j4", midnight.isoformat())
        result = _app.filter_jobs_by_window([job], timedelta(hours=6))
        assert len(result) == 0

    def test_non_midnight_included_for_sub_day_window(self):
        recent = datetime.now(tz=timezone.utc).replace(hour=10, minute=5, second=0, microsecond=0)
        job = _make_job("https://gh.io/j5", recent.isoformat())
        result = _app.filter_jobs_by_window([job], timedelta(hours=12))
        assert len(result) == 1

    def test_empty_jobs_list(self):
        assert _app.filter_jobs_by_window([], timedelta(days=1)) == []

    def test_invalid_timestamp_skipped(self):
        job = _make_job("https://gh.io/j6", "not-a-date")
        result = _app.filter_jobs_by_window([job], timedelta(days=1))
        assert len(result) == 0

    def test_multi_day_window_includes_midnight(self):
        # For >= 1d windows, midnight timestamps should NOT be skipped
        recent_midnight = datetime.now(tz=timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        job = _make_job("https://gh.io/j7", recent_midnight.isoformat())
        result = _app.filter_jobs_by_window([job], timedelta(days=1))
        assert len(result) == 1


# ---------------------------------------------------------------------------
# TestBatchSyncGreenhouse
# ---------------------------------------------------------------------------

class TestBatchSyncGreenhouse:
    def test_new_job_inserted(self, tmp_db):
        job = _make_job("https://gh.io/abc", _now_iso())
        ins, skp = _app._batch_sync_greenhouse("Acme", [job])
        assert ins == 1 and skp == 0
        conn = sqlite3.connect(tmp_db)
        row = conn.execute("SELECT company, role, url, source FROM job_postings").fetchone()
        conn.close()
        assert row == ("Acme", "Engineer", "https://gh.io/abc", "greenhouse")

    def test_duplicate_url_skipped(self, tmp_db):
        job = _make_job("https://gh.io/dup", _now_iso())
        _app._batch_sync_greenhouse("Acme", [job])
        ins, skp = _app._batch_sync_greenhouse("Acme", [job])
        assert ins == 0 and skp == 1

    def test_idempotent_multi_sync_single_row(self, tmp_db):
        job = _make_job("https://gh.io/once", _now_iso())
        _app._batch_sync_greenhouse("Acme", [job])
        _app._batch_sync_greenhouse("Acme", [job])
        conn = sqlite3.connect(tmp_db)
        count = conn.execute("SELECT COUNT(*) FROM job_postings").fetchone()[0]
        conn.close()
        assert count == 1

    def test_source_is_greenhouse(self, tmp_db):
        job = _make_job("https://gh.io/src", _now_iso())
        _app._batch_sync_greenhouse("Acme", [job])
        conn = sqlite3.connect(tmp_db)
        source = conn.execute("SELECT source FROM job_postings").fetchone()[0]
        conn.close()
        assert source == "greenhouse"

    def test_no_url_and_no_id_skipped(self, tmp_db):
        """A job with neither a URL nor an id must be skipped."""
        job = {"title": "Dev", "updated_at": _now_iso(), "location": {"name": "NY"}}
        ins, skp = _app._batch_sync_greenhouse("Acme", [job])
        assert ins == 0 and skp == 1

    def test_location_stored_in_location_column(self, tmp_db):
        job = _make_job("https://gh.io/loc", _now_iso(), location="San Francisco")
        _app._batch_sync_greenhouse("Acme", [job])
        conn = sqlite3.connect(tmp_db)
        row = conn.execute("SELECT location, notes FROM job_postings").fetchone()
        conn.close()
        assert row[0] == "San Francisco"
        # notes is no longer used as the canonical location field
        assert row[1] == ""

    def test_empty_jobs_returns_zero(self, tmp_db):
        ins, skp = _app._batch_sync_greenhouse("Acme", [])
        assert ins == 0 and skp == 0


# ---------------------------------------------------------------------------
# TestGreenhouseCompaniesPanel (logic layer, no Streamlit rendering)
# ---------------------------------------------------------------------------

class TestGreenhouseCompaniesPanel:
    def test_null_gh_url_excluded_from_panel(self, tmp_db):
        _insert_company(tmp_db, "NullCo", greenhouse_url=None)
        rows = _app.get_greenhouse_companies()
        assert all(r[1] != "NullCo" for r in rows)

    def test_empty_gh_url_excluded_from_panel(self, tmp_db):
        _insert_company(tmp_db, "EmptyCo", greenhouse_url="")
        rows = _app.get_greenhouse_companies()
        assert all(r[1] != "EmptyCo" for r in rows)

    def test_valid_gh_url_included_in_panel(self, tmp_db):
        _insert_company(tmp_db, "ValidCo", greenhouse_url="https://boards.greenhouse.io/validco")
        rows = _app.get_greenhouse_companies()
        names = [r[1] for r in rows]
        assert "ValidCo" in names

    def test_panel_returns_correct_count(self, tmp_db):
        for i in range(3):
            _insert_company(tmp_db, f"Co{i}", greenhouse_url=f"https://boards.greenhouse.io/co{i}")
        _insert_company(tmp_db, "NoCo", greenhouse_url=None)
        rows = _app.get_greenhouse_companies()
        assert len(rows) == 3


# ---------------------------------------------------------------------------
# TestGhJobKey
# ---------------------------------------------------------------------------

class TestGhJobKey:
    def test_prefers_greenhouse_job_id(self):
        key = _app._gh_job_key("12345", "Acme", "SWE", "NY", "https://gh.io/j")
        assert key == "gh:12345"

    def test_fallback_norm_key(self):
        key = _app._gh_job_key("", "Acme", "SWE", "NY", "https://gh.io/j")
        assert key.startswith("norm:")
        assert "acme" in key

    def test_norm_key_is_lowercase(self):
        key = _app._gh_job_key("", "ACME", "SWE", "NY", "https://gh.io/j")
        assert "acme" in key
        assert "ACME" not in key

    def test_api_key_uses_job_id(self):
        job = _make_job("https://gh.io/j", _now_iso(), job_id=99)
        key = _app._gh_job_key_from_api(job, "Acme")
        assert key == "gh:99"

    def test_api_key_fallback_without_id(self):
        job = _make_job("https://gh.io/j", _now_iso())  # no job_id
        key = _app._gh_job_key_from_api(job, "Acme")
        assert key.startswith("norm:")

    def test_greenhouse_job_id_stored_on_insert(self, tmp_db):
        job = _make_job("https://gh.io/id-test", _now_iso(), job_id=777)
        _app._batch_sync_greenhouse("Acme", [job])
        conn = sqlite3.connect(tmp_db)
        row = conn.execute("SELECT greenhouse_job_id FROM job_postings").fetchone()
        conn.close()
        assert row[0] == "777"


# ---------------------------------------------------------------------------
# TestSuppressGreenhouse
# ---------------------------------------------------------------------------

class TestSuppressGreenhouse:
    def _sync_one(self, company, url, job_id=None):
        job = _make_job(url, _now_iso(), job_id=job_id)
        _app._batch_sync_greenhouse(company, [job])
        conn = _app.get_conn()
        row = conn.execute(
            "SELECT id, greenhouse_job_id FROM job_postings WHERE url = ?", (url,)
        ).fetchone()
        conn.close()
        return row  # (pid, gh_job_id)

    def test_hidden_job_disappears_immediately(self, tmp_db):
        pid, gh_id = self._sync_one("Acme", "https://gh.io/hide1", job_id=100)
        job_key = _app._gh_job_key(gh_id, "Acme", "Engineer", "Remote", "https://gh.io/hide1")
        _app.suppress_greenhouse_job(pid, job_key, "Acme", "Engineer", "Remote", "https://gh.io/hide1", gh_id)
        # posting gone from job_postings
        conn = sqlite3.connect(tmp_db)
        row = conn.execute("SELECT id FROM job_postings WHERE url = ?", ("https://gh.io/hide1",)).fetchone()
        conn.close()
        assert row is None

    def test_hidden_job_in_suppression_table(self, tmp_db):
        pid, gh_id = self._sync_one("Acme", "https://gh.io/hide2", job_id=101)
        job_key = _app._gh_job_key(gh_id, "Acme", "Engineer", "Remote", "https://gh.io/hide2")
        _app.suppress_greenhouse_job(pid, job_key, "Acme", "Engineer", "Remote", "https://gh.io/hide2", gh_id)
        conn = sqlite3.connect(tmp_db)
        row = conn.execute("SELECT job_key FROM suppressed_greenhouse_jobs WHERE job_key = ?", (job_key,)).fetchone()
        conn.close()
        assert row is not None

    def test_hidden_job_does_not_return_after_sync(self, tmp_db):
        pid, gh_id = self._sync_one("Acme", "https://gh.io/hide3", job_id=102)
        job_key = _app._gh_job_key(gh_id, "Acme", "Engineer", "Remote", "https://gh.io/hide3")
        _app.suppress_greenhouse_job(pid, job_key, "Acme", "Engineer", "Remote", "https://gh.io/hide3", gh_id)
        # now sync the same job again — should be skipped
        job = _make_job("https://gh.io/hide3", _now_iso(), job_id=102)
        ins, skp = _app._batch_sync_greenhouse("Acme", [job])
        assert ins == 0 and skp == 1
        conn = sqlite3.connect(tmp_db)
        count = conn.execute("SELECT COUNT(*) FROM job_postings WHERE url = ?", ("https://gh.io/hide3",)).fetchone()[0]
        conn.close()
        assert count == 0

    def test_suppress_is_idempotent(self, tmp_db):
        pid, gh_id = self._sync_one("Acme", "https://gh.io/idem", job_id=103)
        job_key = _app._gh_job_key(gh_id, "Acme", "Engineer", "Remote", "https://gh.io/idem")
        _app.suppress_greenhouse_job(pid, job_key, "Acme", "Engineer", "Remote", "https://gh.io/idem", gh_id)
        # calling again with same job_key should not raise (INSERT OR IGNORE)
        _app.suppress_greenhouse_job(pid, job_key, "Acme", "Engineer", "Remote", "https://gh.io/idem", gh_id)
        conn = sqlite3.connect(tmp_db)
        count = conn.execute("SELECT COUNT(*) FROM suppressed_greenhouse_jobs WHERE job_key = ?", (job_key,)).fetchone()[0]
        conn.close()
        assert count == 1


# ---------------------------------------------------------------------------
# TestRestoreGreenhouse
# ---------------------------------------------------------------------------

class TestRestoreGreenhouse:
    def _suppress(self, url, job_id, db_path):
        job = _make_job(url, _now_iso(), job_id=job_id)
        _app._batch_sync_greenhouse("Acme", [job])
        conn = _app.get_conn()
        row = conn.execute("SELECT id, greenhouse_job_id FROM job_postings WHERE url = ?", (url,)).fetchone()
        conn.close()
        pid, gh_id = row
        job_key = _app._gh_job_key(gh_id, "Acme", "Engineer", "Remote", url)
        _app.suppress_greenhouse_job(pid, job_key, "Acme", "Engineer", "Remote", url, gh_id)
        return job_key

    def test_restored_job_removed_from_suppression_table(self, tmp_db):
        job_key = self._suppress("https://gh.io/restore1", 200, tmp_db)
        _app.restore_greenhouse_job(job_key)
        conn = sqlite3.connect(tmp_db)
        row = conn.execute("SELECT job_key FROM suppressed_greenhouse_jobs WHERE job_key = ?", (job_key,)).fetchone()
        conn.close()
        assert row is None

    def test_restored_job_can_return_after_sync(self, tmp_db):
        job_key = self._suppress("https://gh.io/restore2", 201, tmp_db)
        _app.restore_greenhouse_job(job_key)
        # sync the same job — should be inserted now
        job = _make_job("https://gh.io/restore2", _now_iso(), job_id=201)
        ins, skp = _app._batch_sync_greenhouse("Acme", [job])
        assert ins == 1
        conn = sqlite3.connect(tmp_db)
        count = conn.execute("SELECT COUNT(*) FROM job_postings WHERE url = ?", ("https://gh.io/restore2",)).fetchone()[0]
        conn.close()
        assert count == 1

    def test_restore_nonexistent_key_is_safe(self, tmp_db):
        # should not raise
        _app.restore_greenhouse_job("gh:99999")


# ---------------------------------------------------------------------------
# TestGreenhouseSchemaFull
# ---------------------------------------------------------------------------

class TestGreenhouseSchemaFull:
    def test_suppressed_table_exists(self, tmp_db):
        conn = sqlite3.connect(tmp_db)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        conn.close()
        assert "suppressed_greenhouse_jobs" in tables

    def test_suppressed_table_job_key_unique(self, tmp_db):
        conn = sqlite3.connect(tmp_db)
        conn.execute("INSERT INTO suppressed_greenhouse_jobs (job_key) VALUES ('gh:1')")
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO suppressed_greenhouse_jobs (job_key) VALUES ('gh:1')")
            conn.commit()
        conn.close()

    def test_greenhouse_job_id_col_on_job_postings(self, tmp_db):
        conn = sqlite3.connect(tmp_db)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(job_postings)")}
        conn.close()
        assert "greenhouse_job_id" in cols


# ---------------------------------------------------------------------------
# TestRichColumnsSchema
# ---------------------------------------------------------------------------

class TestRichColumnsSchema:
    EXPECTED_COLS = {
        "location", "updated_at", "first_published_at", "department", "team",
        "employment_type", "workplace_type", "description_html",
        "description_text", "raw_json",
    }

    def test_all_rich_columns_present(self, tmp_db):
        conn = sqlite3.connect(tmp_db)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(job_postings)")}
        conn.close()
        missing = self.EXPECTED_COLS - cols
        assert not missing, f"Missing columns: {missing}"


# ---------------------------------------------------------------------------
# TestBatchSyncGreenhouseRich — new rich-field behaviour
# ---------------------------------------------------------------------------

class TestBatchSyncGreenhouseRich:
    def test_insert_stores_raw_json(self, tmp_db):
        job = _make_job("https://gh.io/rj", _now_iso(), job_id=42)
        _app._batch_sync_greenhouse("Acme", [job])
        conn = sqlite3.connect(tmp_db)
        raw = conn.execute("SELECT raw_json FROM job_postings").fetchone()[0]
        conn.close()
        import json
        parsed = json.loads(raw)
        assert parsed["id"] == 42

    def test_insert_stores_greenhouse_job_id(self, tmp_db):
        job = _make_job("https://gh.io/gid", _now_iso(), job_id=999)
        _app._batch_sync_greenhouse("Acme", [job])
        conn = sqlite3.connect(tmp_db)
        gid = conn.execute("SELECT greenhouse_job_id FROM job_postings").fetchone()[0]
        conn.close()
        assert gid == "999"

    def test_insert_stores_location_column(self, tmp_db):
        job = _make_job("https://gh.io/lc", _now_iso(), location="Austin, TX", job_id=1)
        _app._batch_sync_greenhouse("Acme", [job])
        conn = sqlite3.connect(tmp_db)
        loc = conn.execute("SELECT location FROM job_postings").fetchone()[0]
        conn.close()
        assert loc == "Austin, TX"

    def test_insert_stores_description_html_and_text(self, tmp_db):
        html = "<p>We are <b>hiring</b> a great engineer.</p>"
        job = _make_job("https://gh.io/desc", _now_iso(), job_id=2, content=html)
        _app._batch_sync_greenhouse("Acme", [job])
        conn = sqlite3.connect(tmp_db)
        row = conn.execute("SELECT description_html, description_text FROM job_postings").fetchone()
        conn.close()
        assert row[0] == html
        assert "hiring" in row[1]
        assert "<" not in row[1]  # tags stripped

    def test_insert_stores_department(self, tmp_db):
        job = _make_job(
            "https://gh.io/dept", _now_iso(), job_id=3,
            departments=[{"id": 1, "name": "Engineering"}],
        )
        _app._batch_sync_greenhouse("Acme", [job])
        conn = sqlite3.connect(tmp_db)
        dept = conn.execute("SELECT department FROM job_postings").fetchone()[0]
        conn.close()
        assert dept == "Engineering"

    def test_insert_stores_first_published(self, tmp_db):
        fp = "2026-01-10T08:00:00+00:00"
        job = _make_job("https://gh.io/fp", _now_iso(), job_id=4, first_published=fp)
        _app._batch_sync_greenhouse("Acme", [job])
        conn = sqlite3.connect(tmp_db)
        val = conn.execute("SELECT first_published_at FROM job_postings").fetchone()[0]
        conn.close()
        assert val == fp

    def test_update_existing_by_job_id_not_duplicated(self, tmp_db):
        """Re-syncing the same greenhouse_job_id updates in place, no new row."""
        job = _make_job("https://gh.io/upd", _now_iso(), job_id=77)
        _app._batch_sync_greenhouse("Acme", [job])
        # Second sync — different URL but same job_id
        job2 = _make_job("https://gh.io/upd?v=2", _now_iso(), title="Senior Eng", job_id=77)
        ins, skp = _app._batch_sync_greenhouse("Acme", [job2])
        assert ins == 0 and skp == 1
        conn = sqlite3.connect(tmp_db)
        count = conn.execute("SELECT COUNT(*) FROM job_postings").fetchone()[0]
        role  = conn.execute("SELECT role FROM job_postings").fetchone()[0]
        conn.close()
        assert count == 1
        assert role == "Senior Eng"

    def test_update_by_url_not_duplicated(self, tmp_db):
        """Re-syncing the same URL (no job_id) updates in place, no new row."""
        job = _make_job("https://gh.io/urlkey", _now_iso())
        _app._batch_sync_greenhouse("Acme", [job])
        job2 = _make_job("https://gh.io/urlkey", _now_iso(), title="Lead Eng")
        ins, skp = _app._batch_sync_greenhouse("Acme", [job2])
        assert ins == 0 and skp == 1
        conn = sqlite3.connect(tmp_db)
        count = conn.execute("SELECT COUNT(*) FROM job_postings").fetchone()[0]
        role  = conn.execute("SELECT role FROM job_postings").fetchone()[0]
        conn.close()
        assert count == 1
        assert role == "Lead Eng"

    def test_update_preserves_status(self, tmp_db):
        job = _make_job("https://gh.io/prs", _now_iso(), job_id=88)
        _app._batch_sync_greenhouse("Acme", [job])
        # Manually set status
        conn = sqlite3.connect(tmp_db)
        conn.execute("UPDATE job_postings SET status = 'Applied' WHERE greenhouse_job_id = '88'")
        conn.commit()
        conn.close()
        # Re-sync
        _app._batch_sync_greenhouse("Acme", [job])
        conn = sqlite3.connect(tmp_db)
        status = conn.execute("SELECT status FROM job_postings").fetchone()[0]
        conn.close()
        assert status == "Applied"

    def test_update_preserves_notes(self, tmp_db):
        job = _make_job("https://gh.io/prn", _now_iso(), job_id=89)
        _app._batch_sync_greenhouse("Acme", [job])
        conn = sqlite3.connect(tmp_db)
        conn.execute("UPDATE job_postings SET notes = 'my note' WHERE greenhouse_job_id = '89'")
        conn.commit()
        conn.close()
        # Re-sync
        _app._batch_sync_greenhouse("Acme", [job])
        conn = sqlite3.connect(tmp_db)
        notes = conn.execute("SELECT notes FROM job_postings").fetchone()[0]
        conn.close()
        assert notes == "my note"

    def test_notes_default_empty_on_insert(self, tmp_db):
        """notes is no longer pre-filled with location on new inserts."""
        job = _make_job("https://gh.io/ne", _now_iso(), location="NYC", job_id=90)
        _app._batch_sync_greenhouse("Acme", [job])
        conn = sqlite3.connect(tmp_db)
        notes = conn.execute("SELECT notes FROM job_postings").fetchone()[0]
        conn.close()
        assert notes == ""


# ---------------------------------------------------------------------------
# TestHtmlToText
# ---------------------------------------------------------------------------

class TestHtmlToText:
    def test_strips_tags(self):
        assert "<" not in _app._html_to_text("<p>Hello</p>")

    def test_preserves_text(self):
        assert "Hello" in _app._html_to_text("<p>Hello</p>")

    def test_decodes_entities(self):
        result = _app._html_to_text("a &amp; b &lt;tag&gt;")
        assert result == "a & b <tag>"

    def test_empty_string(self):
        assert _app._html_to_text("") == ""

    def test_block_tags_become_newlines(self):
        result = _app._html_to_text("<p>Line 1</p><p>Line 2</p>")
        assert "Line 1" in result and "Line 2" in result
        assert "\n" in result


# ---------------------------------------------------------------------------
# TestBackfillGreenhouse
# ---------------------------------------------------------------------------

class TestBackfillGreenhouse:
    def _insert_old_row(self, db_path, company, role, url, status="To Do", notes=""):
        """Insert a minimal greenhouse job_postings row (pre-rich-metadata)."""
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO job_postings (company, role, url, date_added, status, notes, source) "
            "VALUES (?, ?, ?, '2026-01-01', ?, ?, 'greenhouse')",
            (company, role, url, status, notes),
        )
        conn.commit()
        conn.close()
        _app.get_postings.clear()

    def test_backfill_updates_old_row(self, tmp_db, monkeypatch):
        _insert_company(tmp_db, "Acme", greenhouse_url="https://boards.greenhouse.io/acme")
        self._insert_old_row(tmp_db, "Acme", "Engineer", "https://gh.io/old1")

        live_job = _make_job(
            "https://gh.io/old1", _now_iso(), job_id=500,
            location="Boston", content="<p>Great role</p>",
        )
        monkeypatch.setattr(_app, "fetch_greenhouse_jobs", lambda slug: [live_job])

        updated = _app.backfill_greenhouse_job_details()
        assert updated == 1

        conn = sqlite3.connect(tmp_db)
        row = conn.execute(
            "SELECT greenhouse_job_id, location, description_text, raw_json FROM job_postings"
        ).fetchone()
        conn.close()
        assert row[0] == "500"
        assert row[1] == "Boston"
        assert "Great role" in row[2]
        assert row[3] != ""

    def test_backfill_preserves_status_and_notes(self, tmp_db, monkeypatch):
        _insert_company(tmp_db, "Acme", greenhouse_url="https://boards.greenhouse.io/acme")
        self._insert_old_row(tmp_db, "Acme", "Dev", "https://gh.io/old2",
                             status="Applied", notes="talked to recruiter")

        live_job = _make_job("https://gh.io/old2", _now_iso(), job_id=501, location="NYC")
        monkeypatch.setattr(_app, "fetch_greenhouse_jobs", lambda slug: [live_job])

        _app.backfill_greenhouse_job_details()

        conn = sqlite3.connect(tmp_db)
        row = conn.execute("SELECT status, notes FROM job_postings").fetchone()
        conn.close()
        assert row[0] == "Applied"
        assert row[1] == "talked to recruiter"

    def test_backfill_no_duplicates(self, tmp_db, monkeypatch):
        _insert_company(tmp_db, "Acme", greenhouse_url="https://boards.greenhouse.io/acme")
        self._insert_old_row(tmp_db, "Acme", "Dev", "https://gh.io/old3")

        live_job = _make_job("https://gh.io/old3", _now_iso(), job_id=502)
        monkeypatch.setattr(_app, "fetch_greenhouse_jobs", lambda slug: [live_job])

        _app.backfill_greenhouse_job_details()
        _app.backfill_greenhouse_job_details()  # run twice

        conn = sqlite3.connect(tmp_db)
        count = conn.execute("SELECT COUNT(*) FROM job_postings").fetchone()[0]
        conn.close()
        assert count == 1

    def test_backfill_skips_already_rich_rows(self, tmp_db, monkeypatch):
        _insert_company(tmp_db, "Acme", greenhouse_url="https://boards.greenhouse.io/acme")
        # Insert a row that already has all rich fields populated
        job = _make_job("https://gh.io/rich1", _now_iso(), job_id=600,
                        location="SF", content="<p>desc</p>")
        _app._batch_sync_greenhouse("Acme", [job])

        fetch_called = []
        monkeypatch.setattr(_app, "fetch_greenhouse_jobs", lambda slug: fetch_called.append(slug) or [])

        updated = _app.backfill_greenhouse_job_details()
        # Row should be considered rich; nothing to update
        assert updated == 0

    def test_backfill_leaves_unmatched_row_untouched(self, tmp_db, monkeypatch):
        """If the live board no longer has the job, the row is left unchanged."""
        _insert_company(tmp_db, "Acme", greenhouse_url="https://boards.greenhouse.io/acme")
        self._insert_old_row(tmp_db, "Acme", "Gone Job", "https://gh.io/gone")

        monkeypatch.setattr(_app, "fetch_greenhouse_jobs", lambda slug: [])  # empty board

        updated = _app.backfill_greenhouse_job_details()
        assert updated == 0
        conn = sqlite3.connect(tmp_db)
        row = conn.execute("SELECT role FROM job_postings").fetchone()
        conn.close()
        assert row[0] == "Gone Job"  # row untouched
