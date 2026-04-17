"""Tests for job_fit_scorer — deterministic Greenhouse job-fit scoring.

Covers all 16 required behavioural tests plus 4 colour-gradient tests.
"""
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from job_fit_scorer import (
    load_scoring_config,
    normalize_title,
    score_job,
    score_to_color,
)

# Use a fresh default config for every test (file-independent)
CFG = load_scoring_config()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _score(role, location="New York, NY", desc="", emp=""):
    return score_job(role, location, desc, emp, CFG)


# ===========================================================================
# 1. PM NYC → high score → auto apply
# ===========================================================================

def test_pm_nyc_auto_apply():
    result = _score("Product Manager", "New York, NY", "ai product roadmap sql analytics")
    assert result["fit_bucket"] == "approved_auto_apply"
    assert result["fit_score"] >= 70


# ===========================================================================
# 2. Strategy & Ops remote → high score
# ===========================================================================

def test_strategy_ops_remote_high_score():
    result = _score("Strategy & Operations", "Remote", "cross-functional strategy operations roadmap")
    assert result["fit_score"] >= 55
    assert result["fit_bucket"] in ("approved_auto_apply", "review")


# ===========================================================================
# 3. Software Engineer → hard rejected (score == 0)
# ===========================================================================

def test_software_engineer_hard_rejected():
    result = _score("Software Engineer", "New York, NY")
    assert result["fit_score"] == 0
    assert result["fit_bucket"] == "rejected"
    assert result["hard_reject_reason"] is not None
    assert result["fit_breakdown"]["matched_role_category"] == "hard_reject_swe"


# ===========================================================================
# 4. ML Engineer hard rejected (same as SWE — both score 0)
# ===========================================================================

def test_ml_engineer_hard_rejected():
    swe = _score("Software Engineer", "New York, NY")
    ml  = _score("Machine Learning Engineer", "New York, NY")
    assert swe["fit_score"] == 0
    assert ml["fit_score"] == 0
    assert swe["fit_bucket"] == "rejected"
    assert ml["fit_bucket"] == "rejected"
    assert swe["hard_reject_reason"] is not None
    assert ml["hard_reject_reason"] is not None


# ===========================================================================
# 5. Internship → always rejected, score == 0
# ===========================================================================

def test_internship_always_rejected():
    result = _score("Product Manager Internship", "New York, NY")
    assert result["fit_bucket"] == "rejected"
    assert result["fit_score"] == 0
    assert result["hard_reject_reason"] is not None
    assert "internship" in result["hard_reject_reason"].lower()


def test_internship_with_great_role_still_rejected():
    result = _score("Senior Product Manager Internship", "New York, NY", "ai product sql roadmap analytics")
    assert result["fit_score"] == 0
    assert result["fit_bucket"] == "rejected"


# ===========================================================================
# 6. Non-US → always rejected, score == 0
# ===========================================================================

def test_non_us_always_rejected():
    result = _score("Product Manager", "London, UK")
    assert result["fit_bucket"] == "rejected"
    assert result["fit_score"] == 0
    assert result["hard_reject_reason"] is not None


def test_non_us_india_rejected():
    result = _score("Product Manager", "Bangalore, India")
    assert result["fit_bucket"] == "rejected"
    assert result["fit_score"] == 0


# ===========================================================================
# 7. Unknown / empty location → NOT rejected on location grounds
# ===========================================================================

def test_empty_location_not_rejected():
    result = _score("Product Manager", "")
    # PM has strong role score; even with unknown location it should not be 0
    assert result["fit_score"] > 0
    assert result["fit_breakdown"]["location_category"] == "unknown"


def test_unknown_location_not_rejected():
    result = _score("Product Manager", "Hybrid")
    # "Hybrid" has no non-US marker → must not be hard-rejected
    assert result["fit_score"] > 0
    assert result["fit_breakdown"]["location_category"] != "non_us"


# ===========================================================================
# 8. Tier-1 hubs (SF/Seattle/Boston/LA) < NYC and Remote, but still score well
# ===========================================================================

def test_tier1_less_than_nyc_and_remote():
    desc = "product roadmap ai sql"
    sf      = _score("Product Manager", "San Francisco, CA", desc)
    seattle = _score("Product Manager", "Seattle, WA", desc)
    boston  = _score("Product Manager", "Boston, MA", desc)
    la      = _score("Product Manager", "Los Angeles, CA", desc)
    remote  = _score("Product Manager", "Remote", desc)
    nyc     = _score("Product Manager", "New York, NY", desc)

    # NYC and Remote score higher than any tier-1 hub
    for t1 in (sf, seattle, boston, la):
        assert nyc["fit_breakdown"]["location"] >= t1["fit_breakdown"]["location"]
        assert remote["fit_breakdown"]["location"] >= t1["fit_breakdown"]["location"]
        # All tier-1 hubs map to the same location weight
        assert t1["fit_breakdown"]["location"] == sf["fit_breakdown"]["location"]
        assert t1["fit_score"] > 30  # still reasonable


def test_tier1_hubs_equal_weight():
    desc = "product roadmap"
    cities = ["San Francisco, CA", "Seattle, WA", "Boston, MA", "Los Angeles, CA"]
    scores = [_score("Product Manager", c, desc)["fit_breakdown"]["location"] for c in cities]
    assert len(set(scores)) == 1, f"tier-1 hubs should have equal location scores: {scores}"


# ===========================================================================
# 9. Changing threshold updates bucket without changing score
# ===========================================================================

def test_changing_threshold_updates_buckets():
    import copy
    cfg_low  = copy.deepcopy(CFG)
    cfg_high = copy.deepcopy(CFG)
    cfg_low["thresholds"]["auto_apply"]  = 20
    cfg_low["thresholds"]["review"]      = 10
    cfg_high["thresholds"]["auto_apply"] = 95
    cfg_high["thresholds"]["review"]     = 90

    r_low  = score_job("Product Manager", "New York, NY", "product roadmap", "", cfg_low)
    r_high = score_job("Product Manager", "New York, NY", "product roadmap", "", cfg_high)

    assert r_low["fit_score"] == r_high["fit_score"]
    assert r_low["fit_bucket"] == "approved_auto_apply"
    assert r_high["fit_bucket"] in ("review", "rejected")


# ===========================================================================
# 10. fit_reason is always a non-empty string
# ===========================================================================

@pytest.mark.parametrize("role,loc,desc", [
    ("Product Manager",      "New York, NY",  "ai product sql"),
    ("Software Engineer",    "London, UK",    ""),
    ("Product Manager Intern","Remote",       ""),
    ("Logistics Coordinator","Boston, MA",    ""),
    ("",                     "",              ""),
    ("Finance Manager",      "Chicago, IL",   ""),
])
def test_fit_reason_always_populated(role, loc, desc):
    result = score_job(role, loc, desc, "", CFG)
    assert result["fit_reason"]
    assert isinstance(result["fit_reason"], str)
    assert len(result["fit_reason"]) > 0


# ===========================================================================
# 11. Only greenhouse source jobs are scored (app-level guard)
# ===========================================================================

def test_only_greenhouse_source_scored(tmp_path, monkeypatch):
    import app as _app

    db_file = str(tmp_path / "test.db")
    monkeypatch.setattr(_app, "DB_PATH", db_file)
    for fn in (_app.get_companies, _app._load_stats_data,
               _app.get_greenhouse_companies, _app.get_postings,
               _app.get_greenhouse_suppressed):
        fn.clear()

    _app.init_db()

    conn = sqlite3.connect(db_file)
    conn.execute(
        "INSERT INTO job_postings (company, role, url, date_added, source) "
        "VALUES ('Acme', 'Product Manager', '', '2024-01-01', 'greenhouse')"
    )
    conn.execute(
        "INSERT INTO job_postings (company, role, url, date_added, source) "
        "VALUES ('Acme', 'Product Manager', '', '2024-01-01', 'manual')"
    )
    conn.commit()
    conn.close()

    _app.score_all_greenhouse_jobs()

    conn = sqlite3.connect(db_file)
    rows = conn.execute("SELECT source, fit_score FROM job_postings").fetchall()
    conn.close()

    for source, fit_score in rows:
        if source == "greenhouse":
            assert fit_score is not None, "greenhouse job should have a score"
        else:
            assert fit_score is None, "non-greenhouse job must not be scored"


# ===========================================================================
# 12. Role precedence: "Senior Product Manager" → core_direct
# ===========================================================================

def test_role_precedence_pm_over_project_manager():
    result = _score("Senior Product Manager")
    assert result["fit_breakdown"]["matched_role_category"] == "core_direct"
    assert result["fit_breakdown"]["matched_role_rule"] == "product manager"


# ===========================================================================
# 13. Negative keyword: "Finance Manager" → default_low
# ===========================================================================

def test_negative_keyword_finance_manager():
    result = _score("Finance Manager")
    assert result["fit_breakdown"]["matched_role_category"] == "default_low"
    fb = result["fit_breakdown"]["fallback_reason"] or ""
    assert "finance" in fb.lower()


# ===========================================================================
# 14. Mixed case: "Product Manager, Finance Platform" → core_direct (PM wins first)
# ===========================================================================

def test_mixed_pm_finance_platform_is_direct():
    result = _score("Product Manager, Finance Platform")
    assert result["fit_breakdown"]["matched_role_category"] == "core_direct"


# ===========================================================================
# 15. Unknown role → default_low
# ===========================================================================

def test_unknown_role_default_low():
    result = _score("Logistics Coordinator")
    assert result["fit_breakdown"]["matched_role_category"] == "default_low"


# ===========================================================================
# 16. Normalisation: "Sr. Product Mgr" → matches "product manager" (core_direct)
# ===========================================================================

def test_normalization_sr_mgr_matches_direct():
    result = _score("Sr. Product Mgr")
    assert result["fit_breakdown"]["matched_role_category"] == "core_direct"


def test_normalize_title_sr_mgr():
    assert normalize_title("Sr. Product Mgr, Growth & AI") == "senior product manager growth and ai"


# ===========================================================================
# Colour gradient tests
# ===========================================================================

def _parse_hex(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def test_score_to_color_100_is_green():
    bg, fg = score_to_color(100)
    r, g, b = _parse_hex(bg)
    # Green end: green channel dominates
    assert g > r
    assert g > b


def test_score_to_color_50_is_yellow():
    bg, fg = score_to_color(50)
    r, g, b = _parse_hex(bg)
    # Yellow: high red and green, low blue
    assert r > b
    assert g > b


def test_score_to_color_0_is_red():
    bg, fg = score_to_color(0)
    r, g, b = _parse_hex(bg)
    # Red end: red channel dominates over green
    assert r > g


def test_score_to_color_null_is_gray():
    bg, fg = score_to_color(None)
    assert bg == "#f3f4f6"
    assert fg == "#6b7280"


# ===========================================================================
# Regression tests — SWE hard reject
# ===========================================================================

def test_swe_growth_hard_rejected():
    """'Software Engineer, Growth' must be rejected even though 'growth' is positive."""
    result = _score("Software Engineer, Growth")
    assert result["fit_score"] == 0
    assert result["fit_bucket"] == "rejected"
    assert result["fit_breakdown"]["matched_role_category"] == "hard_reject_swe"


def test_senior_swe_trust_safety_hard_rejected():
    result = _score("Senior Software Engineer, Trust & Safety")
    assert result["fit_score"] == 0
    assert result["fit_bucket"] == "rejected"


def test_swe_agent_hard_rejected():
    result = _score("Software Engineer, Agent")
    assert result["fit_score"] == 0


def test_swe_ai_gateway_hard_rejected():
    result = _score("Software Engineer, AI Gateway")
    assert result["fit_score"] == 0


def test_ml_engineer_hard_rejected_regression():
    result = _score("ML Engineer")
    assert result["fit_score"] == 0
    assert result["fit_bucket"] == "rejected"


def test_applied_ai_engineer_hard_rejected():
    result = _score("Applied AI Engineer")
    assert result["fit_score"] == 0


def test_backend_engineer_hard_rejected():
    result = _score("Backend Engineer")
    assert result["fit_score"] == 0


def test_frontend_engineer_hard_rejected():
    result = _score("Frontend Engineer")
    assert result["fit_score"] == 0


def test_full_stack_engineer_hard_rejected():
    result = _score("Full Stack Engineer")
    assert result["fit_score"] == 0


def test_growth_engineer_hard_rejected():
    """Generic 'engineer' token triggers SWE reject unless an exception phrase matches."""
    result = _score("Growth Engineer")
    assert result["fit_score"] == 0
    assert result["fit_bucket"] == "rejected"


# ===========================================================================
# Regression tests — SWE engineer exceptions (should NOT be hard rejected)
# ===========================================================================

def test_solutions_engineer_not_hard_rejected():
    result = _score("Solutions Engineer", "New York, NY")
    assert result["fit_score"] > 0
    assert result["fit_breakdown"]["matched_role_category"] != "hard_reject_swe"


def test_forward_deployed_engineer_not_hard_rejected():
    result = _score("Forward Deployed Engineer", "New York, NY")
    assert result["fit_score"] > 0
    assert result["fit_breakdown"]["matched_role_category"] in ("strategic_adjacent", "weak_adjacent")


def test_developer_relations_not_hard_rejected():
    """'Developer Relations Manager' should not be rejected via the developer token."""
    result = _score("Developer Relations Manager", "New York, NY")
    assert result["fit_score"] > 0
    assert result["fit_breakdown"]["matched_role_category"] in (
        "core_direct", "strategic_adjacent", "commercial_adjacent", "weak_adjacent"
    )


# ===========================================================================
# Regression tests — target roles score appropriately
# ===========================================================================

def test_tpm_ai_approved_or_high_review():
    result = _score("Technical Program Manager, AI", "New York, NY", "ai product roadmap strategy")
    assert result["fit_score"] >= 55
    assert result["fit_bucket"] in ("approved_auto_apply", "review")


def test_strategy_ops_manager_approved():
    result = _score("Strategy & Operations Manager", "New York, NY")
    assert result["fit_bucket"] in ("approved_auto_apply", "review")
    assert result["fit_score"] >= 55


def test_partner_manager_growth_review():
    result = _score("Partner Manager, Growth", "New York, NY")
    assert result["fit_bucket"] in ("review", "approved_auto_apply")
    assert result["fit_breakdown"]["matched_role_category"] == "commercial_adjacent"


def test_senior_product_partnerships_review_or_approved():
    result = _score("Senior Product Partnerships Manager", "New York, NY")
    assert result["fit_bucket"] in ("review", "approved_auto_apply")
    assert result["fit_breakdown"]["matched_role_category"] == "commercial_adjacent"


def test_head_of_product_marketing_review_not_default_fallback():
    """Head of Product Marketing must be review (capped), never approved_auto_apply."""
    result = _score("Head of Product Marketing", "New York, NY",
                    "product marketing strategy ai growth")
    assert result["fit_bucket"] == "review"
    assert result["fit_breakdown"]["matched_role_category"] == "commercial_adjacent"


# ===========================================================================
# Regression tests — negative / non-target roles rejected
# ===========================================================================

def test_customer_success_manager_rejected():
    result = _score("Customer Success Manager", "New York, NY")
    assert result["fit_bucket"] == "rejected"
    assert result["fit_breakdown"]["matched_role_category"] == "default_low"


def test_legal_counsel_rejected():
    result = _score("Legal Counsel", "New York, NY")
    assert result["fit_bucket"] == "rejected"


def test_accounting_manager_rejected():
    result = _score("Accounting Manager", "New York, NY")
    assert result["fit_bucket"] == "rejected"


# ===========================================================================
# Regression tests — reason strings
# ===========================================================================

def test_swe_reason_says_software_engineering():
    result = _score("Software Engineer, Growth")
    assert "software engineering" in result["fit_reason"].lower()


def test_approved_reason_format():
    result = _score("Technical Program Manager", "New York, NY", "ai product roadmap sql analytics")
    assert result["fit_reason"].startswith("Approved:")
    assert "direct match" in result["fit_reason"]


def test_review_reason_format():
    result = _score("Partner Manager, Growth", "New York, NY")
    assert result["fit_reason"].startswith("Review:")
    assert "commercial adjacent match" in result["fit_reason"]


def test_location_reason_tier1():
    """Tier-1 hub cities show 'tier-1 tech hub' in reason."""
    for city in ("San Francisco, CA", "Seattle, WA", "Boston, MA", "Los Angeles, CA"):
        result = _score("Product Manager", city)
        if result["fit_bucket"] in ("approved_auto_apply", "review"):
            assert "tier-1 tech hub" in result["fit_reason"], f"failed for {city}: {result['fit_reason']}"


# ===========================================================================
# Regression tests — PM context qualifier logic
# ===========================================================================

def test_legal_program_manager_rejected():
    """Legal Vendor Program Manager — bad qualifier 'legal' → hard reject (score 0)."""
    result = _score("Legal Vendor Program Manager", "New York, NY")
    assert result["fit_score"] == 0
    assert result["fit_bucket"] == "rejected"
    assert result["hard_reject_reason"] is not None
    assert "legal" in result["fit_reason"].lower()


def test_workplace_program_manager_rejected():
    """Workplace Operations Program Manager — bad qualifier 'workplace' → hard reject."""
    result = _score("Workplace Operations Program Manager", "New York, NY")
    assert result["fit_score"] == 0
    assert result["fit_bucket"] == "rejected"
    assert result["hard_reject_reason"] is not None


def test_procurement_program_manager_not_approved():
    """Senior Strategic Procurement Program Manager — mixed qualifiers → never approved."""
    result = _score("Senior Strategic Procurement Program Manager", "New York, NY")
    assert result["fit_bucket"] != "approved_auto_apply"


def test_business_program_manager_is_core_direct():
    """Business Program Manager — 'business' is a good qualifier → promotes to core_direct."""
    result = _score("Business Program Manager", "New York, NY")
    assert result["fit_breakdown"]["matched_role_category"] == "core_direct"
    assert result["fit_bucket"] in ("approved_auto_apply", "review")


def test_technical_program_manager_is_core_direct():
    """Technical Program Manager — explicit phrase in core_direct (no context check needed)."""
    result = _score("Technical Program Manager, AI", "New York, NY",
                    "ai product roadmap strategy")
    assert result["fit_breakdown"]["matched_role_category"] == "core_direct"
    assert result["fit_bucket"] == "approved_auto_apply"


def test_plain_program_manager_is_not_direct():
    """Plain 'Program Manager' without qualifiers — strategic_adjacent, not core_direct."""
    result = _score("Program Manager", "New York, NY")
    assert result["fit_breakdown"]["matched_role_category"] in (
        "strategic_adjacent", "weak_adjacent"
    )
    assert result["fit_breakdown"]["matched_role_category"] != "core_direct"


# ===========================================================================
# Regression tests — product marketing is commercial_adjacent (capped at review)
# ===========================================================================

def test_staff_product_marketing_manager_review():
    """Staff Product Marketing Manager → commercial_adjacent, capped at review."""
    result = _score("Staff Product Marketing Manager", "New York, NY",
                    "product marketing strategy ai")
    assert result["fit_bucket"] == "review"
    assert result["fit_breakdown"]["matched_role_category"] == "commercial_adjacent"


def test_product_marketing_never_approved():
    """Product Marketing role must never reach approved_auto_apply (cap enforced)."""
    result = _score("Head of Product Marketing", "New York, NY",
                    "ai product analytics strategy cross-functional stakeholders roadmap")
    assert result["fit_bucket"] != "approved_auto_apply"


# ===========================================================================
# Regression tests — strategy / ops / planning phrases → strategic_adjacent
# ===========================================================================

def test_sales_strategy_field_ops_review():
    """Senior Manager, Sales Strategy & Field Operations → strategic_adjacent, review."""
    result = _score("Senior Manager, Sales Strategy & Field Operations", "New York, NY")
    assert result["fit_breakdown"]["matched_role_category"] == "strategic_adjacent"
    assert result["fit_bucket"] in ("review", "approved_auto_apply")
    assert result["fit_score"] >= 55


def test_research_operations_review():
    """Research Operations, Economic Research → strategic_adjacent, review."""
    result = _score("Research Operations, Economic Research", "New York, NY")
    assert result["fit_breakdown"]["matched_role_category"] == "strategic_adjacent"
    assert result["fit_bucket"] in ("review", "approved_auto_apply")
    assert result["fit_score"] >= 55


def test_portfolio_planning_review():
    """Data Center Portfolio Planning & Execution Lead → strategic_adjacent, review."""
    result = _score("Data Center Portfolio Planning & Execution Lead", "New York, NY")
    assert result["fit_breakdown"]["matched_role_category"] == "strategic_adjacent"
    assert result["fit_bucket"] in ("review", "approved_auto_apply")
    assert result["fit_score"] >= 55


# ===========================================================================
# Regression tests — target roles that must be approved
# ===========================================================================

def test_director_business_operations_approved():
    """Director, Business Operations → core_direct → approved at NYC."""
    result = _score("Director, Business Operations", "New York, NY")
    assert result["fit_breakdown"]["matched_role_category"] == "core_direct"
    assert result["fit_bucket"] == "approved_auto_apply"
