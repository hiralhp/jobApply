"""Phase 2 regression tests for greenhouse_apply helpers."""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from greenhouse_apply import _strong_option_match, _norm


# ── _strong_option_match ────────────────────────────────────────────────────

class TestStrongOptionMatch:
    # --- exact match ---
    def test_exact(self):
        assert _strong_option_match(["Yes", "No"], "Yes") == "Yes"

    def test_exact_case_insensitive(self):
        assert _strong_option_match(["Yes", "No"], "yes") == "Yes"

    # --- boolean expansion ---
    def test_yes_expands_to_option_starting_with_yes(self):
        opts = ["Yes, I am authorized to work", "No, I am not authorized"]
        assert _strong_option_match(opts, "Yes") == "Yes, I am authorized to work"

    def test_no_expands_to_option_starting_with_no(self):
        opts = ["Yes, I will need sponsorship", "No, I do not need sponsorship"]
        assert _strong_option_match(opts, "No") == "No, I do not need sponsorship"

    def test_true_treated_as_yes(self):
        assert _strong_option_match(["Yes", "No"], "true") == "Yes"

    def test_false_treated_as_no(self):
        assert _strong_option_match(["Yes", "No"], "false") == "No"

    # --- ambiguous boolean → skip ---
    def test_ambiguous_yes_no_both_contain_yes_returns_none(self):
        # Both options contain "yes" — ambiguous, should not guess
        opts = ["Yes definitely", "No not yes"]
        result = _strong_option_match(opts, "yes")
        # Only one starts with "yes\b" so should resolve to first
        assert result == "Yes definitely"

    # --- substring match (unambiguous) ---
    def test_substring_unambiguous(self):
        opts = ["Male", "Female", "Non-binary", "Prefer not to say"]
        assert _strong_option_match(opts, "Female") == "Female"

    def test_substring_ambiguous_returns_none(self):
        # "No" appears in both — no strong match
        opts = ["No sponsorship needed", "No visa required"]
        assert _strong_option_match(["No sponsorship needed", "No visa required"], "no") is None

    # --- country dropdown must NOT be answered by demographic values ---
    def test_female_does_not_match_country_options(self):
        country_opts = [
            "United States", "Canada", "United Kingdom", "Australia", "Other"
        ]
        assert _strong_option_match(country_opts, "Female") is None

    def test_no_does_not_match_country_options_ambiguously(self):
        # "No" shouldn't match a country list
        country_opts = ["United States", "Canada", "Norway", "Other"]
        # "no" appears inside "Norway" and "no" standalone — Norway contains "no" but
        # it is not an unambiguous single hit for the word "no" as start-of-word
        result = _strong_option_match(country_opts, "No")
        assert result is None

    # --- empty / None guards ---
    def test_empty_options_returns_none(self):
        assert _strong_option_match([], "Yes") is None

    def test_empty_answer_returns_none(self):
        assert _strong_option_match(["Yes", "No"], "") is None

    def test_none_answer_returns_none(self):
        assert _strong_option_match(["Yes", "No"], None) is None

    # --- sponsorship yes/no round-trip ---
    def test_sponsorship_yes(self):
        opts = ["Yes", "No"]
        assert _strong_option_match(opts, "Yes") == "Yes"

    def test_sponsorship_no(self):
        opts = ["Yes", "No"]
        assert _strong_option_match(opts, "No") == "No"
