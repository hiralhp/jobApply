"""Tests for companies-tab business logic: log_application, delete_latest_application,
delete_company, and the Never Applied / Checked grouping rule."""
import os
import sqlite3
import sys
import tempfile
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import app as _app


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture()
def tmp_db(tmp_path, monkeypatch):
    """Spin up a fresh DB in a temp file, patch app.DB_PATH, and run init_db."""
    db_file = str(tmp_path / "test.db")
    monkeypatch.setattr(_app, "DB_PATH", db_file)
    # get_conn() reads DB_PATH at call-time, so patching the module attr is enough.
    # Clear any cached data so the patched DB is used.
    _app.get_companies.clear()
    _app._load_stats_data.clear()
    _app.init_db()
    yield db_file
    _app.get_companies.clear()
    _app._load_stats_data.clear()


def _add_company(name, last_checked=None, last_applied=None):
    """Insert a minimal company row and return its id."""
    with _app.get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO companies (name, last_checked, last_applied, interval_days) VALUES (?,?,?,7)",
            (name, last_checked, last_applied),
        )
        conn.commit()
        return cur.lastrowid


# ---------------------------------------------------------------------------
# log_application — deduplication
# ---------------------------------------------------------------------------

class TestLogApplication:
    def test_inserts_new_application(self, tmp_db):
        _app.log_application("Acme", "Engineer", "2026-01-01")
        with _app.get_conn() as conn:
            rows = conn.execute("SELECT company_name, job_title FROM applications").fetchall()
        assert rows == [("Acme", "Engineer")]

    def test_dedup_by_msg_id(self, tmp_db):
        _app.log_application("Acme", "Engineer", "2026-01-01", gmail_msg_id="msg1")
        _app.log_application("Acme", "Engineer", "2026-01-01", gmail_msg_id="msg1")
        with _app.get_conn() as conn:
            count = conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0]
        assert count == 1

    def test_different_msg_ids_both_inserted(self, tmp_db):
        """Two confirmation emails with different msg_ids → two rows even if title is None."""
        _app.log_application("Acme", None, "2026-01-01", gmail_msg_id="msg1")
        _app.log_application("Acme", None, "2026-01-01", gmail_msg_id="msg2")
        with _app.get_conn() as conn:
            count = conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0]
        assert count == 2

    def test_dedup_by_company_date_title_without_msg_id(self, tmp_db):
        _app.log_application("Acme", "Engineer", "2026-01-01")
        _app.log_application("Acme", "Engineer", "2026-01-01")
        with _app.get_conn() as conn:
            count = conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0]
        assert count == 1

    def test_different_titles_same_company_date_both_inserted(self, tmp_db):
        _app.log_application("Acme", "Engineer", "2026-01-01")
        _app.log_application("Acme", "Designer", "2026-01-01")
        with _app.get_conn() as conn:
            count = conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0]
        assert count == 2


# ---------------------------------------------------------------------------
# delete_latest_application
# ---------------------------------------------------------------------------

class TestDeleteLatestApplication:
    def test_deletes_most_recent_keeps_older(self, tmp_db):
        cid = _add_company("Acme")
        _app.log_application("Acme", "Engineer", "2026-01-01")
        _app.log_application("Acme", "Engineer", "2026-02-01")
        _app.delete_latest_application(cid, "Acme")
        with _app.get_conn() as conn:
            rows = conn.execute(
                "SELECT applied_date FROM applications WHERE LOWER(company_name)='acme'"
            ).fetchall()
        assert len(rows) == 1
        assert rows[0][0] == "2026-01-01"

    def test_company_stays_after_delete(self, tmp_db):
        cid = _add_company("Acme")
        _app.log_application("Acme", "Engineer", "2026-01-01")
        _app.delete_latest_application(cid, "Acme")
        with _app.get_conn() as conn:
            exists = conn.execute("SELECT 1 FROM companies WHERE id=?", (cid,)).fetchone()
        assert exists is not None

    def test_last_applied_updated_after_delete(self, tmp_db):
        cid = _add_company("Acme")
        _app.log_application("Acme", "Engineer", "2026-01-01")
        _app.log_application("Acme", "Engineer", "2026-02-01")
        _app.delete_latest_application(cid, "Acme")
        with _app.get_conn() as conn:
            last_applied = conn.execute(
                "SELECT last_applied FROM companies WHERE id=?", (cid,)
            ).fetchone()[0]
        assert last_applied == "2026-01-01"

    def test_last_applied_null_when_no_apps_remain(self, tmp_db):
        cid = _add_company("Acme")
        _app.log_application("Acme", "Engineer", "2026-01-01")
        _app.delete_latest_application(cid, "Acme")
        with _app.get_conn() as conn:
            last_applied = conn.execute(
                "SELECT last_applied FROM companies WHERE id=?", (cid,)
            ).fetchone()[0]
        assert last_applied is None


# ---------------------------------------------------------------------------
# delete_company
# ---------------------------------------------------------------------------

class TestDeleteCompany:
    def test_removes_company_row(self, tmp_db):
        cid = _add_company("Acme")
        _app.delete_company(cid)
        with _app.get_conn() as conn:
            exists = conn.execute("SELECT 1 FROM companies WHERE id=?", (cid,)).fetchone()
        assert exists is None

    def test_other_companies_unaffected(self, tmp_db):
        cid1 = _add_company("Acme")
        cid2 = _add_company("Beta")
        _app.delete_company(cid1)
        with _app.get_conn() as conn:
            exists = conn.execute("SELECT 1 FROM companies WHERE id=?", (cid2,)).fetchone()
        assert exists is not None


# ---------------------------------------------------------------------------
# Grouping rules — Never Applied vs Checked
# ---------------------------------------------------------------------------

class TestGroupingRules:
    """Verify the Never Applied / Checked split used in the Companies tab."""

    def _groups(self):
        """Return (never_applied_ids, checked_ids) based on current DB state."""
        companies = _app.get_companies()
        never_applied = [r for r in companies if r[7] is None and r[2] is None]
        checked = [
            r for r in companies
            if r[0] not in {x[0] for x in never_applied}
            and r[7] is None
            and r[2] is not None
        ]
        return {r[0] for r in never_applied}, {r[0] for r in checked}

    def test_no_activity_goes_to_never_applied(self, tmp_db):
        cid = _add_company("Acme")
        never, checked = self._groups()
        assert cid in never
        assert cid not in checked

    def test_checked_supersedes_never_applied(self, tmp_db):
        cid = _add_company("Acme", last_checked="2026-03-01")
        never, checked = self._groups()
        assert cid not in never
        assert cid in checked

    def test_applied_not_in_never_applied(self, tmp_db):
        cid = _add_company("Acme", last_applied="2026-03-01")
        never, _ = self._groups()
        assert cid not in never

    def test_both_checked_and_applied_not_in_never_applied(self, tmp_db):
        cid = _add_company("Acme", last_checked="2026-03-01", last_applied="2026-03-15")
        never, checked = self._groups()
        assert cid not in never
        assert cid not in checked  # has last_applied so goes to applied group
