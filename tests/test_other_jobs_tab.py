"""Tests for Other Jobs tab: parsers, _batch_sync_other, scoring, UI helpers."""
import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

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


def _make_other_job(url="https://example.com/job/1", role="Product Manager",
                    location="Remote", updated_at="", description=""):
    return {
        "role":               role,
        "url":                url,
        "location":           location,
        "department":         "Product",
        "description_html":   description,
        "description_text":   description,
        "updated_at":         updated_at,
        "first_published_at": "",
        "raw_json":           "{}",
    }


def _now_iso(delta=None):
    dt = datetime.now(tz=timezone.utc)
    if delta:
        dt = dt + delta
    return dt.isoformat()


# ---------------------------------------------------------------------------
# TestOtherJobsSchema
# ---------------------------------------------------------------------------

class TestOtherJobsSchema:
    def test_source_other_inserted_and_retrievable(self, tmp_db):
        conn = sqlite3.connect(tmp_db)
        conn.execute(
            "INSERT INTO job_postings (company, role, url, date_added, source) "
            "VALUES ('Groq', 'PM', 'https://x.com/1', '2026-01-01', 'other')"
        )
        conn.commit()
        row = conn.execute(
            "SELECT source FROM job_postings WHERE company='Groq'"
        ).fetchone()
        conn.close()
        assert row[0] == "other"

    def test_fit_score_columns_exist(self, tmp_db):
        conn = sqlite3.connect(tmp_db)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(job_postings)")}
        conn.close()
        assert {"fit_score", "fit_bucket", "fit_reason", "hard_reject_reason"} <= cols


# ---------------------------------------------------------------------------
# TestBatchSyncOther
# ---------------------------------------------------------------------------

class TestBatchSyncOther:
    def test_new_job_inserted(self, tmp_db):
        job = _make_other_job()
        ins, skp = _app._batch_sync_other("Groq", [job])
        assert ins == 1 and skp == 0
        conn = sqlite3.connect(tmp_db)
        row = conn.execute(
            "SELECT company, role, url, source FROM job_postings"
        ).fetchone()
        conn.close()
        assert row == ("Groq", "Product Manager", "https://example.com/job/1", "other")

    def test_source_is_other(self, tmp_db):
        _app._batch_sync_other("Groq", [_make_other_job()])
        conn = sqlite3.connect(tmp_db)
        src = conn.execute("SELECT source FROM job_postings").fetchone()[0]
        conn.close()
        assert src == "other"

    def test_duplicate_url_skipped(self, tmp_db):
        job = _make_other_job(url="https://example.com/dup")
        _app._batch_sync_other("Groq", [job])
        ins, skp = _app._batch_sync_other("Groq", [job])
        assert ins == 0 and skp == 1

    def test_idempotent_multi_sync_single_row(self, tmp_db):
        job = _make_other_job(url="https://example.com/once")
        _app._batch_sync_other("Groq", [job])
        _app._batch_sync_other("Groq", [job])
        conn = sqlite3.connect(tmp_db)
        count = conn.execute("SELECT COUNT(*) FROM job_postings").fetchone()[0]
        conn.close()
        assert count == 1

    def test_empty_jobs_returns_zero(self, tmp_db):
        ins, skp = _app._batch_sync_other("Groq", [])
        assert ins == 0 and skp == 0

    def test_no_role_no_url_skipped(self, tmp_db):
        job = {"role": "", "url": "", "location": "Remote"}
        ins, skp = _app._batch_sync_other("Groq", [job])
        assert ins == 0 and skp == 1

    def test_update_preserves_status(self, tmp_db):
        job = _make_other_job(url="https://example.com/prs")
        _app._batch_sync_other("Groq", [job])
        conn = sqlite3.connect(tmp_db)
        conn.execute("UPDATE job_postings SET status = 'Applied'")
        conn.commit()
        conn.close()
        job2 = _make_other_job(url="https://example.com/prs", role="Senior PM")
        _app._batch_sync_other("Groq", [job2])
        conn = sqlite3.connect(tmp_db)
        row = conn.execute("SELECT status, role FROM job_postings").fetchone()
        conn.close()
        assert row[0] == "Applied"
        assert row[1] == "Senior PM"

    def test_update_preserves_notes(self, tmp_db):
        job = _make_other_job(url="https://example.com/notes")
        _app._batch_sync_other("Groq", [job])
        conn = sqlite3.connect(tmp_db)
        conn.execute("UPDATE job_postings SET notes = 'follow up'")
        conn.commit()
        conn.close()
        _app._batch_sync_other("Groq", [job])
        conn = sqlite3.connect(tmp_db)
        notes = conn.execute("SELECT notes FROM job_postings").fetchone()[0]
        conn.close()
        assert notes == "follow up"

    def test_no_url_fallback_dedup(self, tmp_db):
        """Jobs without a URL are deduped by (source, company, role, location)."""
        job = _make_other_job(url="", role="TPM", location="NYC")
        _app._batch_sync_other("Groq", [job])
        ins, skp = _app._batch_sync_other("Groq", [job])
        assert ins == 0 and skp == 1

    def test_no_date_job_still_inserted(self, tmp_db):
        """A job with no updated_at/first_published_at is still synced."""
        job = _make_other_job(url="https://example.com/nodate", updated_at="")
        ins, skp = _app._batch_sync_other("Groq", [job])
        assert ins == 1
        conn = sqlite3.connect(tmp_db)
        row = conn.execute("SELECT updated_at FROM job_postings").fetchone()
        conn.close()
        assert row[0] == ""

    def test_location_stored(self, tmp_db):
        job = _make_other_job(url="https://example.com/loc", location="New York, NY")
        _app._batch_sync_other("Groq", [job])
        conn = sqlite3.connect(tmp_db)
        loc = conn.execute("SELECT location FROM job_postings").fetchone()[0]
        conn.close()
        assert loc == "New York, NY"


# ---------------------------------------------------------------------------
# TestOtherJobsScoring
# ---------------------------------------------------------------------------

class TestOtherJobsScoring:
    def test_scores_other_rows(self, tmp_db):
        job = _make_other_job(url="https://example.com/sc1", role="Product Manager",
                              location="New York, NY")
        _app._batch_sync_other("Groq", [job])
        conn = sqlite3.connect(tmp_db)
        conn.execute("UPDATE job_postings SET fit_score=NULL, fit_bucket=NULL")
        conn.commit()
        conn.close()
        count = _app.score_all_other_jobs()
        assert count == 1
        conn = sqlite3.connect(tmp_db)
        row = conn.execute(
            "SELECT fit_score, fit_bucket FROM job_postings WHERE source='other'"
        ).fetchone()
        conn.close()
        assert row[0] is not None
        assert row[1] is not None

    def test_does_not_score_lever(self, tmp_db):
        conn = sqlite3.connect(tmp_db)
        conn.execute(
            "INSERT INTO job_postings (company, role, url, date_added, source) "
            "VALUES ('LvCo', 'PM', 'https://jobs.lever.co/lv/1', '2026-01-01', 'lever')"
        )
        conn.commit()
        conn.close()
        _app.score_all_other_jobs()
        conn = sqlite3.connect(tmp_db)
        row = conn.execute(
            "SELECT fit_score FROM job_postings WHERE source='lever'"
        ).fetchone()
        conn.close()
        assert row[0] is None

    def test_does_not_score_greenhouse(self, tmp_db):
        conn = sqlite3.connect(tmp_db)
        conn.execute(
            "INSERT INTO job_postings (company, role, url, date_added, source) "
            "VALUES ('GHCo', 'Engineer', 'https://gh.io/j', '2026-01-01', 'greenhouse')"
        )
        conn.commit()
        conn.close()
        _app.score_all_other_jobs()
        conn = sqlite3.connect(tmp_db)
        row = conn.execute(
            "SELECT fit_score FROM job_postings WHERE source='greenhouse'"
        ).fetchone()
        conn.close()
        assert row[0] is None

    def test_does_not_score_manual(self, tmp_db):
        _app.add_posting("ManCo", "PM", "https://example.com", "2026-01-01")
        _app.score_all_other_jobs()
        conn = sqlite3.connect(tmp_db)
        row = conn.execute(
            "SELECT fit_score FROM job_postings WHERE source='manual'"
        ).fetchone()
        conn.close()
        assert row[0] is None


# ---------------------------------------------------------------------------
# TestParseGemPage
# ---------------------------------------------------------------------------

class TestParseGemPage:
    def _make_next_data(self, jobs):
        return json.dumps({"props": {"pageProps": {"jobs": jobs}}})

    def _wrap_html(self, next_data_json):
        return (
            f'<html><head>'
            f'<script id="__NEXT_DATA__" type="application/json">{next_data_json}</script>'
            f'</head><body></body></html>'
        )

    def test_extracts_jobs_from_next_data(self):
        raw = [{"title": "Product Manager", "applyUrl": "https://apply.example.com/1",
                "location": "San Francisco, CA"}]
        html = self._wrap_html(self._make_next_data(raw))
        jobs = _app._parse_gem_page(html)
        assert len(jobs) == 1
        assert jobs[0]["role"] == "Product Manager"
        assert jobs[0]["url"] == "https://apply.example.com/1"
        assert jobs[0]["location"] == "San Francisco, CA"

    def test_returns_empty_on_missing_next_data(self):
        html = "<html><body><h1>Jobs</h1></body></html>"
        jobs = _app._parse_gem_page(html)
        assert jobs == []

    def test_returns_empty_on_malformed_json(self):
        html = '<script id="__NEXT_DATA__" type="application/json">{INVALID}</script>'
        jobs = _app._parse_gem_page(html)
        assert jobs == []

    def test_uses_postings_key_fallback(self):
        raw = [{"title": "TPM", "applyUrl": "https://x.com/1"}]
        data = json.dumps({"props": {"pageProps": {"postings": raw}}})
        html = self._wrap_html(data)
        jobs = _app._parse_gem_page(html)
        assert len(jobs) == 1
        assert jobs[0]["role"] == "TPM"

    def test_location_dict_normalized(self):
        raw = [{"title": "PM", "applyUrl": "https://x.com/2",
                "location": {"name": "Remote US"}}]
        html = self._wrap_html(self._make_next_data(raw))
        jobs = _app._parse_gem_page(html)
        assert jobs[0]["location"] == "Remote US"

    def test_description_html_stored_and_text_extracted(self):
        raw = [{"title": "PM", "applyUrl": "https://x.com/3",
                "description": "<p>Great <b>role</b></p>"}]
        html = self._wrap_html(self._make_next_data(raw))
        jobs = _app._parse_gem_page(html)
        assert jobs[0]["description_html"] == "<p>Great <b>role</b></p>"
        assert "Great" in jobs[0]["description_text"]
        assert "<" not in jobs[0]["description_text"]


# ---------------------------------------------------------------------------
# TestParseLeenaPage
# ---------------------------------------------------------------------------

class TestParseLeenaPage:
    def _wrap_next(self, data: dict) -> str:
        nd = json.dumps({"props": {"pageProps": data}})
        return f'<script id="__NEXT_DATA__" type="application/json">{nd}</script>'

    def test_extracts_jobs_from_next_data_jobs_key(self):
        jobs_raw = [{"title": "Strategy & Operations", "url": "https://leena.ai/apply/1",
                     "location": "Remote"}]
        html = self._wrap_next({"jobs": jobs_raw})
        jobs = _app._parse_leena_page(html)
        assert len(jobs) == 1
        assert jobs[0]["role"] == "Strategy & Operations"

    def test_extracts_jobs_from_jsonld(self):
        ld = json.dumps({"@type": "JobPosting", "title": "Business Operations",
                         "url": "https://leena.ai/jobs/2",
                         "datePosted": "2026-01-01"})
        html = f'<script type="application/ld+json">{ld}</script>'
        jobs = _app._parse_leena_page(html)
        assert len(jobs) == 1
        assert jobs[0]["role"] == "Business Operations"
        assert jobs[0]["first_published_at"] == "2026-01-01"

    def test_jsonld_list_of_postings(self):
        ld = json.dumps([
            {"@type": "JobPosting", "title": "PM", "url": "https://x.com/a"},
            {"@type": "JobPosting", "title": "TPM", "url": "https://x.com/b"},
        ])
        html = f'<script type="application/ld+json">{ld}</script>'
        jobs = _app._parse_leena_page(html)
        assert len(jobs) == 2

    def test_returns_empty_on_no_structure(self):
        html = "<html><body>No jobs here</body></html>"
        jobs = _app._parse_leena_page(html)
        assert jobs == []

    def test_prefers_next_data_over_jsonld(self):
        """__NEXT_DATA__ result is returned without parsing JSON-LD."""
        nd = json.dumps({"props": {"pageProps": {
            "jobs": [{"title": "From NEXT", "url": "https://x.com/n"}]
        }}})
        ld = json.dumps({"@type": "JobPosting", "title": "From LD", "url": "https://x.com/ld"})
        html = (
            f'<script id="__NEXT_DATA__" type="application/json">{nd}</script>'
            f'<script type="application/ld+json">{ld}</script>'
        )
        jobs = _app._parse_leena_page(html)
        assert len(jobs) == 1
        assert jobs[0]["role"] == "From NEXT"


# ---------------------------------------------------------------------------
# TestParseLinkedInJobsPage
# ---------------------------------------------------------------------------

class TestParseLinkedInJobsPage:
    def _jsonld_html(self, title, url):
        ld = json.dumps({"@type": "JobPosting", "title": title, "url": url})
        return f'<script type="application/ld+json">{ld}</script>'

    def test_extracts_from_jsonld(self):
        html = self._jsonld_html("Product Manager", "https://www.linkedin.com/jobs/view/1")
        jobs = _app._parse_linkedin_jobs_page(html)
        assert len(jobs) == 1
        assert jobs[0]["role"] == "Product Manager"
        assert jobs[0]["url"] == "https://www.linkedin.com/jobs/view/1"

    def test_extracts_from_code_tag_json(self):
        data = json.dumps({
            "title": "TPM",
            "jobPostingId": "abc123",
            "jobUrl": "https://www.linkedin.com/jobs/view/2",
            "formattedLocation": "Remote",
        })
        html = f'<code>{data}</code>'
        jobs = _app._parse_linkedin_jobs_page(html)
        assert len(jobs) == 1
        assert jobs[0]["role"] == "TPM"
        assert jobs[0]["location"] == "Remote"

    def test_code_tag_preferred_over_jsonld(self):
        code_data = json.dumps({
            "title": "From Code",
            "jobPostingId": "x1",
            "jobUrl": "https://www.linkedin.com/jobs/view/3",
        })
        ld = json.dumps({"@type": "JobPosting", "title": "From LD",
                         "url": "https://www.linkedin.com/jobs/view/4"})
        html = (f'<code>{code_data}</code>'
                f'<script type="application/ld+json">{ld}</script>')
        jobs = _app._parse_linkedin_jobs_page(html)
        assert len(jobs) == 1
        assert jobs[0]["role"] == "From Code"

    def test_html_card_fallback(self):
        html = (
            '<a href="https://www.linkedin.com/jobs/view/5">'
            '<h3 class="base-search-card__title">Strategy Analyst</h3>'
            '</a>'
        )
        jobs = _app._parse_linkedin_jobs_page(html)
        assert len(jobs) == 1
        assert jobs[0]["role"] == "Strategy Analyst"

    def test_returns_empty_on_no_structure(self):
        jobs = _app._parse_linkedin_jobs_page("<html><body>nothing here</body></html>")
        assert jobs == []

    def test_jsonld_list(self):
        ld = json.dumps([
            {"@type": "JobPosting", "title": "PM",  "url": "https://linkedin.com/jobs/view/6"},
            {"@type": "JobPosting", "title": "TPM", "url": "https://linkedin.com/jobs/view/7"},
        ])
        html = f'<script type="application/ld+json">{ld}</script>'
        jobs = _app._parse_linkedin_jobs_page(html)
        assert len(jobs) == 2


# ---------------------------------------------------------------------------
# TestFetchOtherJobs  (HTTP mocked)
# ---------------------------------------------------------------------------

class TestFetchOtherJobs:
    def _gem_html(self):
        data = json.dumps({"props": {"pageProps": {
            "jobs": [{"title": "Product Manager", "applyUrl": "https://jobs.gem.com/groq/1"}]
        }}})
        return (
            f'<html><head>'
            f'<script id="__NEXT_DATA__" type="application/json">{data}</script>'
            f'</head></html>'
        ).encode()

    def _leena_html(self):
        ld = json.dumps({"@type": "JobPosting", "title": "Business Ops",
                         "url": "https://leena.ai/jobs/1"})
        return f'<script type="application/ld+json">{ld}</script>'.encode()

    def test_dispatches_to_gem_parser(self):
        with patch.object(_app, "_fetch_url_bytes", return_value=self._gem_html()):
            jobs = _app.fetch_other_jobs("Groq", "https://jobs.gem.com/groq")
        assert len(jobs) == 1
        assert jobs[0]["role"] == "Product Manager"

    def test_dispatches_to_linkedin_parser(self):
        ld = json.dumps({"@type": "JobPosting", "title": "Business Ops",
                         "url": "https://www.linkedin.com/jobs/view/123"})
        html = f'<script type="application/ld+json">{ld}</script>'.encode()
        with patch.object(_app, "_fetch_url_bytes", return_value=html):
            jobs = _app.fetch_other_jobs("Leena AI", "https://www.linkedin.com/company/leena-ai/jobs/")
        assert len(jobs) == 1
        assert jobs[0]["role"] == "Business Ops"

    def test_returns_empty_on_fetch_failure(self):
        with patch.object(_app, "_fetch_url_bytes", return_value=b""):
            jobs = _app.fetch_other_jobs("Groq", "https://jobs.gem.com/groq")
        assert jobs == []


# ---------------------------------------------------------------------------
# TestDateWindowHandlingOther
# ---------------------------------------------------------------------------

class TestDateWindowHandlingOther:
    """Verify date-window logic used in render_other_jobs_tab sync loop."""

    def test_all_time_key_is_in_other_time_windows(self):
        assert "All time" in _app.OTHER_TIME_WINDOWS

    def test_all_time_value_is_none(self):
        assert _app.OTHER_TIME_WINDOWS["All time"] is None

    def test_all_time_is_first_option(self):
        assert list(_app.OTHER_TIME_WINDOWS.keys())[0] == "All time"

    def test_all_time_syncs_all_jobs_regardless_of_date(self, tmp_db):
        """window=None (All time) inserts jobs with and without timestamps."""
        jobs = [
            _make_other_job(url="https://x.com/a", updated_at=""),
            _make_other_job(url="https://x.com/b",
                            updated_at=_now_iso(timedelta(days=-60))),  # old
        ]
        # Simulate the All-time branch: window is None → filtered = all_jobs
        window = _app.OTHER_TIME_WINDOWS["All time"]
        filtered = jobs if window is None else []
        ins, _ = _app._batch_sync_other("Groq", filtered)
        assert ins == 2

    def test_no_date_jobs_not_filtered_when_has_dates_is_false(self):
        """If no job has a timestamp, has_dates is False → all jobs pass through."""
        jobs = [
            {"role": "PM", "url": "https://x.com/1", "updated_at": "", "first_published_at": ""},
            {"role": "TPM", "url": "https://x.com/2", "updated_at": "", "first_published_at": ""},
        ]
        has_dates = any(j.get("updated_at") or j.get("first_published_at") for j in jobs)
        filtered  = _app.filter_jobs_by_window(jobs, timedelta(days=7)) if has_dates else jobs
        assert len(filtered) == 2

    def test_dated_jobs_filtered_by_window(self):
        """Jobs with timestamps outside the window are dropped."""
        jobs = [
            {"role": "PM",  "url": "https://x.com/3",
             "updated_at": _now_iso(timedelta(hours=-1)), "first_published_at": ""},
            {"role": "TPM", "url": "https://x.com/4",
             "updated_at": _now_iso(timedelta(days=-10)), "first_published_at": ""},
        ]
        has_dates = any(j.get("updated_at") for j in jobs)
        filtered  = _app.filter_jobs_by_window(jobs, timedelta(days=7)) if has_dates else jobs
        assert len(filtered) == 1
        assert filtered[0]["role"] == "PM"

    def test_mixed_date_no_date_jobs_with_window(self, tmp_db):
        """When some jobs have dates and some don't, filter_jobs_by_window skips the no-date ones.
        Only dated-and-in-window jobs are synced in that case."""
        recent = _now_iso(timedelta(hours=-1))
        jobs = [
            {"role": "PM",  "url": "https://x.com/5", "updated_at": recent, "first_published_at": ""},
            {"role": "TPM", "url": "https://x.com/6", "updated_at": "", "first_published_at": ""},
        ]
        has_dates = any(j.get("updated_at") or j.get("first_published_at") for j in jobs)
        assert has_dates is True  # PM has a date
        filtered = _app.filter_jobs_by_window(jobs, timedelta(days=7))
        # filter_jobs_by_window skips jobs without timestamps
        assert len(filtered) == 1
        assert filtered[0]["role"] == "PM"


# ---------------------------------------------------------------------------
# TestFetchOtherJobsForUi
# ---------------------------------------------------------------------------

class TestFetchOtherJobsForUi:
    def test_returns_only_other_source(self, tmp_db):
        _app._batch_sync_other("Groq", [_make_other_job(url="https://x.com/other1")])
        conn = sqlite3.connect(tmp_db)
        conn.execute(
            "INSERT INTO job_postings (company, role, url, date_added, source) "
            "VALUES ('LvCo', 'PM', 'https://jobs.lever.co/lv/2', '2026-01-01', 'lever')"
        )
        conn.commit()
        conn.close()
        rows = _app._fetch_other_jobs_for_ui()
        sources = {r[0] for r in rows}  # id field... actually check company
        companies = {r[1] for r in rows}
        assert "Groq" in companies
        assert "LvCo" not in companies

    def test_returns_expected_columns(self, tmp_db):
        _app._batch_sync_other("Groq", [_make_other_job(url="https://x.com/cols")])
        rows = _app._fetch_other_jobs_for_ui()
        assert len(rows) == 1
        assert len(rows[0]) == 10  # id,company,role,url,date_added,status,location,fit_score,fit_bucket,fit_reason
