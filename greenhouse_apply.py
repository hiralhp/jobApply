"""
greenhouse_apply.py — Playwright-based Greenhouse application automator.

Design principles:
  - No LLMs, no external APIs, local only.
  - Deterministic: same inputs → same behaviour every run.
  - Missing required profile field → needs_review (never guessed / invented).
  - Demographic fields filled ONLY when profile supplies a value AND the form
    renders the corresponding element.
  - Resume uploaded as raw file (no parsing).

Public API:
    apply_to_job(job_url, profile_path=None) -> dict
        {"status": "submitted"|"failed"|"needs_review",
         "result": str|None,
         "error":  str|None}
"""

import concurrent.futures
import json
import os
import re as _re
import time
import traceback

_HERE = os.path.dirname(os.path.abspath(__file__))
SCREENSHOTS_DIR = os.path.join(_HERE, "screenshots")
PROFILE_PATH_DEFAULT = os.path.join(_HERE, "apply_profile.json")

# ── Debug log ──────────────────────────────────────────────────────────────────
_LOG_PATH = os.path.join(_HERE, "gh_apply_debug.log")

def _log(msg: str) -> None:
    """Append a timestamped line to gh_apply_debug.log (always flushed)."""
    import datetime
    line = f"{datetime.datetime.now().strftime('%H:%M:%S')} {msg}\n"
    try:
        with open(_LOG_PATH, "a", encoding="utf-8") as _f:
            _f.write(line)
    except Exception:
        pass

REQUIRED_FIELDS = [
    "first_name", "last_name", "email", "phone",
    "city", "state", "linkedin_url", "github_url", "resume_path",
    "work_authorization_us", "requires_future_sponsorship",
    "current_company", "current_title",
    "school", "degree", "graduation_month", "graduation_year",
]

OPTIONAL_DEMOGRAPHIC_FIELDS = [
    "gender", "hispanic_latino", "race_ethnicity",
    "veteran_status", "disability_status",
    "pronouns", "sexual_orientation",
]

# Questions matching these topics are skipped by the auto-answer engine;
# the user must answer them manually (validation errors after submit will
# surface any that were required).
MANUAL_REVIEW_KEYWORDS: frozenset = frozenset([
    "security clearance", "clearance", "travel",
])

# ── Public entry point ─────────────────────────────────────────────────────────

def apply_to_job(job_url: str, profile_path: str | None = None) -> dict:
    """
    Attempt to auto-apply to a Greenhouse job posting.

    Returns a dict:
        status  – "submitted" | "failed" | "needs_review"
        result  – human-readable success message or None
        error   – error/reason string or None
    """
    path = profile_path or PROFILE_PATH_DEFAULT

    try:
        profile = _load_profile(path)
    except FileNotFoundError:
        return _needs_review(f"Profile file not found: {path}")
    except json.JSONDecodeError as exc:
        return _needs_review(f"Profile JSON is invalid: {exc}")

    missing = _validate_profile(profile)
    if missing:
        return _needs_review(
            f"Missing required profile fields: {', '.join(missing)}"
        )

    resume = profile["resume_path"]
    if not os.path.exists(resume):
        return _needs_review(f"Resume file not found: {resume}")

    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
    except ImportError:
        return _failed(
            "playwright is not installed.\n"
            "Run: pip install playwright && playwright install chromium"
        )

    # Playwright's sync_api cannot run inside Streamlit's asyncio event loop.
    # Submitting to a ThreadPoolExecutor gives it a fresh thread with no loop.
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(_run_apply, job_url, profile)
            return future.result(timeout=180)
    except concurrent.futures.TimeoutError:
        return _failed("Apply timed out after 3 minutes.")
    except Exception:
        return _failed(traceback.format_exc(limit=10))


# ── Result constructors ────────────────────────────────────────────────────────

def _needs_review(error: str, screenshot: str | None = None) -> dict:
    return {"status": "needs_review", "result": None, "error": error, "screenshot": screenshot}

def _failed(error: str, screenshot: str | None = None) -> dict:
    return {"status": "failed", "result": None, "error": error, "screenshot": screenshot}

def _submitted(result: str, screenshot: str | None = None) -> dict:
    return {"status": "submitted", "result": result, "error": None, "screenshot": screenshot}


def _save_screenshot(page) -> str | None:
    """Take a full-page screenshot and save to screenshots/. Returns path or None."""
    try:
        os.makedirs(SCREENSHOTS_DIR, exist_ok=True)
        path = os.path.join(SCREENSHOTS_DIR, f"apply_{int(time.time())}.png")
        page.screenshot(path=path, full_page=True)
        return path
    except Exception:
        return None


def _norm(text: str) -> str:
    """Lowercase, strip punctuation, collapse whitespace — for keyword matching."""
    t = _re.sub(r"[^\w\s]", " ", text.lower())
    return _re.sub(r"\s+", " ", t).strip()


def _is_manual_review_topic(text: str) -> bool:
    n = _norm(text)
    return any(kw in n for kw in MANUAL_REVIEW_KEYWORDS)


# ── Profile helpers ────────────────────────────────────────────────────────────

def _load_profile(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _validate_profile(profile: dict) -> list:
    missing = []
    for field in REQUIRED_FIELDS:
        val = profile.get(field)
        if val is None or (isinstance(val, str) and not val.strip()):
            missing.append(field)
    return missing


# ── Playwright automation ──────────────────────────────────────────────────────

def _run_apply(job_url: str, profile: dict) -> dict:
    # Clear log at start of each run so the file only contains the latest attempt.
    try:
        open(_LOG_PATH, "w").close()
    except Exception:
        pass
    _log(f"[gh-apply] === run start url={job_url!r} ===")

    # Streamlit on Windows leaves SelectorEventLoop as the policy, which can't
    # spawn subprocesses.  Playwright calls asyncio.new_event_loop() internally,
    # which reads the *policy* — so we must set the policy, not just the loop instance.
    import asyncio, sys
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

    from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=False)
        ctx = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            )
        )
        page = ctx.new_page()
        result = None
        try:
            result = _do_apply(page, job_url, profile)
        except Exception:
            result = _failed(traceback.format_exc(limit=10))
        finally:
            ss = _save_screenshot(page)
            if result is None:
                result = _failed("Unknown error")
            result["screenshot"] = ss
            try:
                ctx.close()
                browser.close()
            except Exception:
                pass
    return result


def _do_apply(page, job_url: str, profile: dict) -> dict:
    """Inner apply logic — runs inside an already-open headed browser page."""
    from playwright.sync_api import TimeoutError as PWTimeout

    page.goto(job_url, wait_until="domcontentloaded", timeout=30_000)

    # Some pages show a job description with an "Apply" button that
    # leads to the actual form.  Click it if the form isn't yet visible.
    if not _query(page, "#first_name"):
        apply_btn = (
            _query(page, "a:has-text('Apply for this Job')")
            or _query(page, "a:has-text('Apply Now')")
            or _query(page, "button:has-text('Apply')")
        )
        if apply_btn:
            apply_btn.click()
            try:
                page.wait_for_selector("#first_name", timeout=10_000)
            except PWTimeout:
                pass

    # Greenhouse application forms sometimes live in an iframe.
    frame = _find_gh_frame(page)

    # ── Guard: verify the form is actually present ─────────────────
    if _query(frame, "#first_name") is None:
        frame_url = getattr(frame, "url", "main page")
        return _needs_review(
            f"Could not locate application form (#first_name not found). "
            f"Frame: {frame_url}"
        )

    # ── Required personal fields ───────────────────────────────────
    _log("[gh-apply] step: personal fields")
    _fill(frame, "#first_name", profile["first_name"])
    _fill(frame, "#last_name",  profile["last_name"])
    _fill(frame, "#email",      profile["email"])
    _fill_phone(frame, profile)

    # ── Verify first_name was actually filled ──────────────────────
    _log("[gh-apply] step: verify first_name")
    fn_el = _query(frame, "#first_name")
    if fn_el and not fn_el.input_value():
        _log("[gh-apply] first_name empty after fill — needs_review")
        return _needs_review(
            "#first_name field exists but fill had no effect — "
            "the form may require interaction or use a custom JS input."
        )

    # ── Resume upload ──────────────────────────────────────────────
    _log("[gh-apply] step: resume upload")
    resume_input = _query(frame, "input[type='file']")
    if resume_input is None:
        _log("[gh-apply] resume input not found — needs_review")
        return _needs_review("Could not locate resume upload field.")
    _log(f"[gh-apply] resume path={profile['resume_path']!r}")
    resume_input.set_input_files(profile["resume_path"])
    _log("[gh-apply] resume uploaded")

    # ── Optional standard fields ───────────────────────────────────
    _log("[gh-apply] step: optional fields")
    _fill_opt(frame, "[name*='linkedin']",  profile.get("linkedin_url"))
    _fill_opt(frame, "[name*='github']",    profile.get("github_url"))
    _fill_opt(frame, "[name*='website']",
              profile.get("website_url") or profile.get("portfolio_url"))
    _fill_opt(frame, "[name*='portfolio']", profile.get("portfolio_url"))
    # Label-based fallbacks for non-standard field names
    _fill_by_label(frame, "linkedin", profile.get("linkedin_url", ""))
    _fill_by_label(frame, "github",   profile.get("github_url",   ""))
    # Preferred / legal / display name → always use first name
    _first = profile.get("first_name", "")
    for _kw in ("preferred name", "preferred first name", "legal name", "display name", "nickname"):
        _fill_by_label(frame, _kw, _first)

    loc  = _city_state(profile)
    city = profile.get("city", "")
    # Shorter search term for autocomplete: strip trailing " City" so
    # "New York City" → "New York" which resolves more reliably.
    _city_short = _re.sub(r'\s+city\b', '', city, flags=_re.IGNORECASE).strip()
    _city_search = _city_short if (_city_short and _city_short.lower() != city.lower()) else city
    _log(f"[gh-apply] step: location/city loc={loc!r} city={city!r} search={_city_search!r}")
    # Text inputs — selector-based
    _fill_opt(frame, "#job_application_location",          loc)
    # AlphaSense / some GH forms — candidate_location is a Google Places autocomplete.
    # Type a short search term then ArrowDown+Enter to commit first suggestion.
    _city_filled = False
    _cand_loc_el = (
        _query(frame, "[name='candidate_location']")
        or _query(frame, "#candidate-location")
        or _query(frame, "[id='candidate-location']")
        or _query(frame, "[id*='candidate-location']")
    )
    if _cand_loc_el and city:
        try:
            _cand_loc_el.fill(_city_search)
            _log(f"[gh-apply] candidate_location typed search={_city_search!r}")
            time.sleep(0.7)  # wait for autocomplete suggestions to appear
            _cand_loc_el.press("ArrowDown")
            time.sleep(0.2)
            _cand_loc_el.press("Enter")
            _log("[gh-apply] candidate_location autocomplete: ArrowDown+Enter sent")
            _city_filled = True
        except Exception as _e:
            _log(f"[gh-apply] candidate_location autocomplete error: {_e}")
    if not _city_filled:
        _fill_opt(frame, "[placeholder*='City']",          city)
        _fill_opt(frame, "input[name*='city']",            city)
        _fill_opt(frame, "input[id*='city']",              city)
        _fill_opt(frame, "input[name*='location']",        loc)
    # Dropdown — try full "City, State" then bare city, fuzzy-matching option text
    _loc_sels = [
        "#job_application_location",
        "select[name='candidate_location']",
        "select[name*='location']",
        "select[id*='location']",
        "select[name*='city']",
        "select[id*='city']",
    ]
    _fuzzy_select_opt(frame, _loc_sels, loc)
    _fuzzy_select_opt(frame, _loc_sels, city)
    # Try bare city without " City" suffix (e.g. "New York" for "New York City")
    if _city_short and _city_short.lower() != city.lower():
        _fuzzy_select_opt(frame, _loc_sels, _city_short)
    # Label-based fallback — catches "Location (City)", "City", "Current City", etc.
    # Skip if already filled via explicit selector above.
    _CITY_LABELS = ("location (city)", "current city", "city of residence", "city")
    _CITY_EXCL   = frozenset(("state", "country", "zip", "postal", "address", "province"))
    if city and not _city_filled:
        try:
            for _cit_el in frame.query_selector_all(
                "input[type='text'], input:not([type]), textarea"
            ):
                if not _cit_el.is_visible():
                    continue
                try:
                    if _cit_el.input_value().strip():
                        continue
                except Exception:
                    pass
                _clbl = _norm(_elem_label_text(_cit_el))
                if not _clbl:
                    continue
                if any(w in _clbl for w in _CITY_EXCL):
                    continue
                if any(_clbl == lbl or _clbl.startswith(lbl) for lbl in _CITY_LABELS):
                    try:
                        _cit_el.fill(city)
                        _log(f"[gh-apply] city filled via label={_clbl!r}")
                        time.sleep(0.7)
                        _cit_el.press("ArrowDown")
                        time.sleep(0.2)
                        _cit_el.press("Enter")
                        _log("[gh-apply] city label autocomplete: ArrowDown+Enter sent")
                    except Exception:
                        pass
                    break
        except Exception:
            pass

    # ── Country (standalone field, not phone country code) ─────────
    _log("[gh-apply] step: country")
    _country = profile.get("country", "United States")
    _fuzzy_select_opt(frame, [
        "#job_application_country",
        "select[name='country']",
        "select[id='country']",
        "select[name='applicant[country]']",
        "select[name='job_application[country]']",
        "select[name$='[country]']",
        "select[id$='_country']",
    ], _country)
    # Label-based scan: match selects whose visible label is exactly "Country"
    # (excludes citizenship / nationality / work-authorization selects)
    _COUNTRY_EXCL = frozenset(("citizenship", "nationality", "authorization", "eligible", "work"))
    try:
        for _cel in frame.query_selector_all("select"):
            if not _cel.is_visible():
                continue
            try:
                if _cel.evaluate("el => el.selectedIndex > 0"):
                    continue
            except Exception:
                pass
            _clbl = _norm(_elem_label_text(_cel))
            if not _clbl:
                continue
            if _clbl != "country" and not (
                "country" in _clbl and not any(w in _clbl for w in _COUNTRY_EXCL)
            ):
                continue
            try:
                _cel_id   = _cel.get_attribute("id")   or ""
                _cel_name = _cel.get_attribute("name") or ""
            except Exception:
                _cel_id = _cel_name = ""
            _copts = _cel.evaluate(
                "el => Array.from(el.options).map(o => o.text.trim()).filter(t => t)"
            )
            _log(f"[gh-apply] country select found label={_clbl!r} id={_cel_id!r} name={_cel_name!r} options={_copts[:6]!r}")
            _cbest = _best_option_match(_copts, _country)
            for _copt in filter(None, [_cbest, _country, _country.lower()]):
                if _commit_select(_cel, label=_copt):
                    # Verify the value actually stuck
                    try:
                        _sel_text = _cel.evaluate(
                            "el => el.options[el.selectedIndex] "
                            "? el.options[el.selectedIndex].text.trim() : ''"
                        )
                        if _norm(_country) not in _norm(_sel_text):
                            _log(
                                f"[gh-apply] country select did not stick: "
                                f"expected {_country!r} got {_sel_text!r}"
                            )
                    except Exception:
                        pass
                    break
                if _commit_select(_cel, value=_copt):
                    break
    except Exception:
        pass
    # Text-input fallback only — do NOT call _fill_by_label for selects
    # (_fill_by_label uses .fill() which is a no-op on <select> and leaves
    # selectedIndex=0, causing later handlers to see the field as unfilled)
    try:
        for _ct_el in frame.query_selector_all("input[type='text'], input:not([type])"):
            if not _ct_el.is_visible():
                continue
            _ct_lbl = _norm(_elem_label_text(_ct_el))
            if _ct_lbl and "country" in _ct_lbl and not any(
                w in _ct_lbl for w in _COUNTRY_EXCL
            ):
                try:
                    if not _ct_el.input_value().strip():
                        _ct_el.fill(_country)
                        _log(f"[gh-apply] country text-input filled label={_ct_lbl!r}")
                        time.sleep(0.7)  # wait for autocomplete suggestions
                        _ct_el.press("ArrowDown")
                        time.sleep(0.2)
                        _ct_el.press("Enter")
                        _log("[gh-apply] country text-input autocomplete: ArrowDown+Enter sent")
                except Exception:
                    pass
                break
    except Exception:
        pass

    # ── Cover letter (optional) ────────────────────────────────────
    _fill_opt(frame, "[name*='cover_letter']",    profile.get("cover_letter"))
    _fill_opt(frame, "textarea[id*='cover']",     profile.get("cover_letter"))

    # ── "How did you hear" (optional) ──────────────────────────────
    _select_opt(frame, [
        "select[name*='referral_source']",
        "select[name*='how_did_you_hear']",
        "select[id*='referral']",
        "select[id*='how_did']",
    ], profile.get("how_did_you_hear"))

    # ── Work authorisation ─────────────────────────────────────────
    _fill_work_auth(frame, profile)

    # ── Sponsorship ────────────────────────────────────────────────
    _fill_sponsorship(frame, profile)

    # ── "Previously employed here?" — always No ────────────────────
    _log("[gh-apply] step: prev_employer")
    for _pe_kw in (
        "previously employed", "previously been employed", "previously worked",
        "worked here before", "worked for this company", "former employee",
    ):
        if _select_by_label(frame, _pe_kw, "No"):
            _log(f"[gh-apply] prev_employer answered No via kw={_pe_kw!r}")
            break

    # ── Education ─────────────────────────────────────────────────
    _fill_education(frame, profile)

    # ── Current employment ────────────────────────────────────────
    _fill_employment(frame, profile)

    # ── Previously employed at this company ───────────────────────
    _prev = profile.get("previously_employed", "No")
    for _kw in ("previously employed", "worked at this company", "former employee"):
        if _select_by_label(frame, _kw, _prev):
            break

    # ── Demographic fields (only when form element present) ────────
    _log("[gh-apply] step: demographics")
    for demo_key in OPTIONAL_DEMOGRAPHIC_FIELDS:
        val = profile.get(demo_key)
        if val:
            _fill_demographic(frame, demo_key, str(val))

    # ── Keyword-based rules for custom questions ───────────────────
    _log("[gh-apply] step: question rules")
    unanswered = _apply_question_rules(frame, profile.get("question_rules") or [], profile)
    manual_topics = [q["label"] for q in unanswered if q.get("manual_review")]
    _log(f"[gh-apply] unanswered={[q['label'] for q in unanswered]!r}")

    # ── Pre-submit validation ──────────────────────────────────────
    _log("[gh-apply] step: pre-submit check")
    missing_required = _pre_submit_check(frame)
    if missing_required:
        return _needs_review(
            "Aborting before submit — required fields appear empty: "
            + ", ".join(missing_required)
        )

    # ── Submit ────────────────────────────────────────────────────
    def _find_submit():
        return (
            _query(frame, "input#submit_app")
            or _query(frame, "#submit-app")
            or _query(frame, "button[type='submit']")
            or _query(frame, "input[type='submit']")
        )

    submit = _find_submit()
    if submit is None:
        return _needs_review("Could not locate the submit button.")

    _CONFIRM_JS = """() => {
        const t = (document.body.innerText || '').toLowerCase();
        return t.includes('application has been submitted') ||
               t.includes('your application has been received') ||
               t.includes('thank you for applying to') ||
               t.includes('we received your application') ||
               t.includes('successfully submitted your application');
    }"""

    submit.click()

    # ── Verification code handling ─────────────────────────────────
    time.sleep(2.0)
    _ver_field = _detect_verification_field(frame)
    if _ver_field:
        _log("[gh-apply] verification/security code field detected — fetching from Gmail")
        try:
            from app import fetch_greenhouse_verification_code
            _code = fetch_greenhouse_verification_code()
        except Exception as _ce:
            _log(f"[gh-apply] could not call fetch_greenhouse_verification_code: {_ce}")
            _code = None
        if not _code:
            return _needs_review(
                "Verification code required but could not retrieve it from Gmail.",
                _save_screenshot(page),
            )
        _log(f"[gh-apply] filling verification code={_code!r}")
        _ver_field.fill(_code)
        time.sleep(0.5)
        _ver_submit = _find_submit()
        if _ver_submit:
            _ver_submit.click()
            _log("[gh-apply] re-submitted after verification code")

    # ── Post-submit pause (for 2FA / CAPTCHA verification) ────────
    _pause_secs = int(profile.get("pre_submit_pause_seconds", 0))
    if _pause_secs > 0:
        _log(f"[gh-apply] ⏸  Pausing {_pause_secs}s after submit — complete any verification now...")
        time.sleep(_pause_secs)
        _log("[gh-apply] ▶  Resuming confirmation check")

    # ── Confirm ───────────────────────────────────────────────────
    try:
        page.wait_for_function(_CONFIRM_JS, timeout=15_000)
        return _submitted("Application submitted successfully.")
    except PWTimeout:
        pass

    # Check whether the form is still showing validation errors
    has_errors = bool(
        _query(frame, ".error")
        or _query(frame, "[data-error]")
        or _query(frame, "[aria-invalid='true']")
        or _query(frame, ".field_with_errors")
    )
    _manual_note = (
        f"\nSkipped (manual review required): {'; '.join(manual_topics)}"
        if manual_topics else ""
    )

    if has_errors:
        # Retry once after a brief pause (handles JS-timing edge cases)
        time.sleep(1.0)
        submit_retry = _find_submit()
        if submit_retry:
            submit_retry.click()
            try:
                page.wait_for_function(_CONFIRM_JS, timeout=15_000)
                return _submitted("Application submitted successfully (after retry).")
            except PWTimeout:
                pass
        error_fields = _collect_form_errors(frame)
        field_note = (
            f"\nFailed fields: {', '.join(error_fields)}" if error_fields else ""
        )
        return _needs_review(
            "Form submitted but validation errors persisted after retry."
            + field_note + _manual_note
        )

    return _needs_review(
        "Clicked submit but confirmation not detected — please verify manually."
        + _manual_note
    )


# ── Verification-code helpers ──────────────────────────────────────────────────

_VERIF_SELECTORS = [
    "input[name*='security_code']",
    "input[name*='verification_code']",
    "input[id*='security_code']",
    "input[id*='verification_code']",
    "input[placeholder*='security code']",
    "input[placeholder*='verification']",
    "input[aria-label*='security code']",
    "input[aria-label*='verification']",
]


def _detect_verification_field(frame):
    """Return a visible verification/security-code input, or None."""
    for sel in _VERIF_SELECTORS:
        el = _query(frame, sel)
        if el:
            return el
    try:
        for el in frame.query_selector_all(
            "input[type='text'], input[type='number'], input:not([type])"
        ):
            if not el.is_visible():
                continue
            lbl = _norm(_elem_label_text(el))
            if "security code" in lbl or "verification code" in lbl:
                return el
    except Exception:
        pass
    return None


# ── Frame / element helpers ────────────────────────────────────────────────────

def _find_gh_frame(page):
    """Return the Greenhouse apply frame, or the main page if not found."""
    for frame in page.frames:
        url = frame.url or ""
        if "greenhouse.io" in url or "grnhse" in url:
            return frame
    return page


def _query(frame, selector: str):
    """Return a visible element matching selector, or None."""
    try:
        el = frame.query_selector(selector)
        if el and el.is_visible():
            return el
    except Exception:
        pass
    return None


def _fill(frame, selector: str, value: str):
    el = _query(frame, selector)
    if el:
        el.fill(str(value))


def _fill_opt(frame, selector: str, value):
    if value:
        _fill(frame, selector, str(value))


def _city_state(profile: dict) -> str:
    city  = (profile.get("city")  or "").strip()
    state = (profile.get("state") or "").strip()
    if city and state:
        return f"{city}, {state}"
    return city or state


# ── Field-specific helpers ─────────────────────────────────────────────────────

_LABEL_JS = """el => {
    if (el.id) {
        const lbl = document.querySelector('label[for="' + el.id + '"]');
        if (lbl) return lbl.innerText.trim();
    }
    const aria = el.getAttribute('aria-label');
    if (aria) return aria.trim();
    const labelledby = el.getAttribute('aria-labelledby');
    if (labelledby) {
        const lbl = document.getElementById(labelledby);
        if (lbl) return lbl.innerText.trim();
    }
    const fs = el.closest('fieldset');
    if (fs) {
        const lg = fs.querySelector('legend');
        if (lg) return lg.innerText.trim();
    }
    // Parent-container fallback: only trust it when the container holds exactly
    // one visible form control, so we don't inherit a shared section heading.
    const parent = el.closest(
        '.field, .form-group, .application-question, [class*="field"], [class*="question"]'
    );
    if (parent) {
        const controls = parent.querySelectorAll('input, select, textarea');
        const visible = Array.from(controls).filter(c => c.offsetParent !== null);
        if (visible.length === 1) {
            const lbl = parent.querySelector('label');
            if (lbl) return lbl.innerText.trim();
        }
    }
    const ph = el.getAttribute('placeholder');
    if (ph) return ph.trim();
    return '';
}"""


def _elem_label_text(el) -> str:
    """Extract question label for a form element via multiple DOM strategies."""
    try:
        return (el.evaluate(_LABEL_JS) or "").strip()
    except Exception:
        return ""


def _best_option_match(options: list, answer: str) -> str | None:
    """Return the best-matching option text for *answer*, or None."""
    if not answer or not options:
        return None
    norm_ans = _norm(answer)
    # 1. exact
    for opt in options:
        if _norm(opt) == norm_ans:
            return opt
    # 2. option text contains the answer  (e.g. answer="Yes", opt="Yes, authorized")
    for opt in options:
        if norm_ans in _norm(opt):
            return opt
    # 3. answer contains the option text  (e.g. answer="Heterosexual/Straight", opt="Heterosexual")
    for opt in options:
        nopt = _norm(opt)
        if nopt and len(nopt) > 2 and nopt in norm_ans:
            return opt
    return None


def _strong_option_match(options: list, answer: str) -> str | None:
    """Like _best_option_match but only returns on high-confidence matches.
    Returns None when uncertain — callers should skip, not guess."""
    if not options or not answer:
        return None
    norm_ans = _norm(answer)
    # 1. Exact normalized match
    for opt in options:
        if _norm(opt) == norm_ans:
            return opt
    # 2. Boolean synonyms — match options that START with yes/no as a whole word.
    #    This covers "Yes, I am authorized" when answer="yes".
    _BOOL = {"yes": "yes", "y": "yes", "true": "yes",
             "no":  "no",  "n":  "no",  "false": "no"}
    canonical = _BOOL.get(norm_ans)
    if canonical:
        hits = [o for o in options if _re.match(canonical + r"\b", _norm(o))]
        if len(hits) == 1:
            return hits[0]
        hits = [o for o in options if _re.search(r"\b" + canonical + r"\b", _norm(o))]
        if len(hits) == 1:
            return hits[0]
    # 3. Answer is a meaningful substring of exactly one option
    if len(norm_ans) > 3:
        hits = [o for o in options if norm_ans in _norm(o)]
        if len(hits) == 1:
            return hits[0]
    return None


def _commit_select(el, *, label: str | None = None, value: str | None = None) -> bool:
    """Select an option then fire input/change events and blur to commit the value.

    Pass exactly one of *label* or *value*.
    Returns True if the select_option call succeeded."""
    if label is None and value is None:
        return False
    _log(f"[gh-apply] select commit start label={label!r} value={value!r}")
    try:
        if label is not None:
            el.select_option(label=label)
        else:
            el.select_option(value=value)
    except Exception:
        return False
    # Fire DOM events so JS form libraries (React, Vue, etc.) detect the change.
    try:
        el.dispatch_event("input")
        el.dispatch_event("change")
        el.evaluate("el => el.blur()")
    except Exception:
        pass
    try:
        el.press("Tab")
    except Exception:
        pass
    time.sleep(0.15)
    try:
        selected = el.evaluate(
            "el => el.options[el.selectedIndex] ? el.options[el.selectedIndex].text.trim() : ''"
        )
    except Exception:
        selected = ""
    _log(f"[gh-apply] select commit done selected={selected!r}")
    return True


def _fill_phone(frame, profile: dict):
    """Set phone country code, then fill the phone number.
    Tries dropdown first; falls back to text input.
    Never touches standalone country selects."""
    country_code = profile.get("phone_country_code", "+1")
    cc_digits = country_code.lstrip("+")          # "1"

    cc_el = (
        _query(frame, "select[id*='phone_country_code']")
        or _query(frame, "select[name*='phone_country_code']")
    )
    # Guard: only treat the element as a phone-country-code control if "phone"
    # appears in its id or name.  A standalone country select (e.g. id="country")
    # must never be filled with "+1".
    if cc_el:
        try:
            el_id   = (cc_el.get_attribute("id")   or "").lower()
            el_name = (cc_el.get_attribute("name") or "").lower()
            if "phone" not in el_id and "phone" not in el_name:
                cc_el = None
        except Exception:
            cc_el = None

    if cc_el:
        # Try human-readable country labels FIRST so the displayed text is
        # "United States" (not "+1") even when the option value is a code.
        label_first = [
            "United States",
            "United States (+1)",
            "United States +1",
            "+1 United States",
            "US",
            "US (+1)",
        ]
        value_fallback = [cc_digits, country_code]  # "1", "+1"
        filled = False
        for opt in label_first:
            if _commit_select(cc_el, label=opt):
                filled = True
                break
        if not filled:
            for opt in value_fallback:
                if _commit_select(cc_el, value=opt):
                    break
                if _commit_select(cc_el, label=opt):
                    break
    else:
        # Some forms render country code as a plain text input
        cc_text = (
            _query(frame, "input[id*='phone_country_code']")
            or _query(frame, "input[name*='phone_country_code']")
        )
        if cc_text:
            try:
                cc_text.fill(cc_digits)
            except Exception:
                pass

    phone = profile.get("phone", "")
    if phone:
        # Strip leading country code prefix if caller included it (e.g. "+1 555-1234")
        phone = _re.sub(r'^\+\d{1,3}[\s\-.]?', '', phone).strip()
        filled_phone = False
        for _ph_sel in [
            "#phone",
            "input[name='phone']",
            "input[id*='phone'][type='text']:not([id*='country']):not([id*='code'])",
            "input[name*='phone']:not([name*='country']):not([name*='code'])",
        ]:
            _ph_el = _query(frame, _ph_sel)
            if _ph_el:
                try:
                    if not _ph_el.input_value().strip():
                        _ph_el.fill(phone)
                        _log(f"[gh-apply] phone number filled via {_ph_sel!r}")
                        filled_phone = True
                        break
                except Exception:
                    pass
        if not filled_phone:
            _log("[gh-apply] phone number: no suitable input found")


def _select_opt(frame, selectors: list, value):
    """Select an option by label/value from the first matching select, if value provided."""
    if not value:
        return
    for sel in selectors:
        el = _query(frame, sel)
        if el is None:
            continue
        for opt in (value, value.lower()):
            if _commit_select(el, label=opt):
                return
            if _commit_select(el, value=opt):
                return


def _fuzzy_select_opt(frame, selectors: list, value: str):
    """Like _select_opt but falls back to _best_option_match when exact matching fails."""
    if not value:
        return
    for sel in selectors:
        el = _query(frame, sel)
        if el is None:
            continue
        # Exact first
        for opt in (value, value.lower()):
            if _commit_select(el, label=opt):
                return
            if _commit_select(el, value=opt):
                return
        # Fuzzy fallback
        try:
            options = el.evaluate(
                "el => Array.from(el.options).map(o => o.text.trim()).filter(t => t)"
            )
            best = _best_option_match(options, value)
            if best:
                _commit_select(el, label=best)
                return
        except Exception:
            pass


def _fill_by_label(frame, keyword: str, value: str) -> bool:
    """Fill the first empty text/textarea input whose label contains *keyword*.
    Skips already-filled inputs so it never overwrites structured fills.
    Returns True if an element was found and filled."""
    if not value:
        return False
    norm_kw = _norm(keyword)
    for css in ("input[type='text'], input:not([type])", "textarea"):
        try:
            for el in frame.query_selector_all(css):
                if not el.is_visible():
                    continue
                try:
                    if el.input_value().strip():
                        continue          # already filled
                except Exception:
                    pass
                if norm_kw in _norm(_elem_label_text(el)):
                    try:
                        el.fill(str(value))
                        return True
                    except Exception:
                        pass
        except Exception:
            continue
    return False


def _select_by_label(frame, keyword: str, value: str) -> bool:
    """Select the best-matching option in a <select> or [role=combobox] whose
    label contains *keyword*.  Handles native selects and simple combobox
    patterns (react-select / Selectize style).
    Skips elements whose selectedIndex is already > 0.
    Returns True if an option was selected."""
    if not value:
        return False
    norm_kw = _norm(keyword)

    # ── Native <select> ────────────────────────────────────────────
    try:
        for el in frame.query_selector_all("select"):
            if not el.is_visible():
                continue
            lbl = _elem_label_text(el)
            if not (lbl and norm_kw in _norm(lbl)):
                continue
            if _is_structured_select_target(lbl, el):
                continue
            try:
                if el.evaluate("el => el.selectedIndex > 0"):
                    continue              # already set by structured handler
            except Exception:
                pass
            opts = el.evaluate(
                "el => Array.from(el.options).map(o => o.text.trim()).filter(t => t)"
            )
            best = _best_option_match(opts, value)
            for opt in filter(None, [best, value, value.lower()]):
                if _commit_select(el, label=opt):
                    return True
                if _commit_select(el, value=opt):
                    return True
    except Exception:
        pass

    # ── Simple combobox (role=combobox / react-select / Selectize) ──
    try:
        for el in frame.query_selector_all(
            "[role='combobox'], .select__control, .Select-control, [class*='combobox']"
        ):
            if not el.is_visible():
                continue
            lbl = _elem_label_text(el)
            if not (lbl and norm_kw in _norm(lbl)):
                continue
            # Skip structured fields (country, location, phone, etc.)
            if _is_structured_select_target(lbl, el):
                continue
            el.click()
            time.sleep(0.25)
            # Scope the search input to THIS combobox's parent container first,
            # then fall back to document.activeElement (not frame-wide, which would
            # accidentally grab the country/location autocomplete input).
            search = None
            try:
                # After click, the active element is the search box for this combobox
                _active = frame.evaluate_handle("() => document.activeElement")
                _tag = _active.evaluate("el => el ? el.tagName.toLowerCase() : ''")
                if _tag == "input":
                    search = _active
            except Exception:
                pass
            if search is None:
                try:
                    search = (
                        el.query_selector("input[aria-autocomplete='list']")
                        or el.query_selector("input")
                    )
                except Exception:
                    pass
            if search:
                try:
                    search.fill(value)
                    time.sleep(0.25)
                except Exception:
                    pass
            # Click the best visible option from the open listbox
            for opt_el in frame.query_selector_all(
                "[role='option'], [class*='select__option'], li[class*='option']"
            ):
                if not opt_el.is_visible():
                    continue
                if _best_option_match([opt_el.inner_text().strip()], value):
                    opt_el.click()
                    return True
    except Exception:
        pass

    return False


def _pre_submit_check(frame) -> list:
    """Check that the core personal fields are non-empty before clicking Submit.

    Only checks the four standard Greenhouse personal fields (first_name, last_name,
    email, phone) because those use plain <input type="text"> where input_value() is
    reliable.  Custom widgets (react-select, Google Places autocomplete, comboboxes)
    store their values in React/Vue state — input_value() returns '' even when the
    field is visually filled, causing false positives.  Everything else is handled by
    dedicated fill handlers; genuine failures will surface via server-side validation
    after submit."""
    missing = []
    for fid, lbl in [
        ("first_name", "First Name"),
        ("last_name",  "Last Name"),
        ("email",      "Email"),
        ("phone",      "Phone"),
    ]:
        el = _query(frame, f"#{fid}")
        if el:
            try:
                if not el.input_value().strip():
                    missing.append(lbl)
            except Exception:
                pass
    return missing


def _collect_form_errors(frame) -> list:
    """After a failed submit, return labels of fields showing validation errors.
    Checks aria-invalid elements and Greenhouse's .field_with_errors wrappers."""
    labels: list = []
    seen:   set  = set()

    def _add(text: str):
        t = (text or "").strip()
        if t and t not in seen:
            seen.add(t)
            labels.append(t)

    try:
        for el in frame.query_selector_all("[aria-invalid='true']"):
            if el.is_visible():
                _add(
                    _elem_label_text(el)
                    or el.get_attribute("name")
                    or el.get_attribute("id")
                    or "unknown field"
                )
    except Exception:
        pass

    try:
        for el in frame.query_selector_all(
            ".field_with_errors label, [data-error] label"
        ):
            if el.is_visible():
                _add(el.inner_text())
    except Exception:
        pass

    return labels


def _fill_work_auth(frame, profile: dict):
    raw = str(profile.get("work_authorization_us", "")).strip().lower()
    is_auth = raw in ("yes", "true", "1", "authorized")
    answer  = "Yes" if is_auth else "No"
    _log(f"[gh-apply] step: work_auth raw={raw!r} answer={answer!r}")
    _set_yes_no(frame, [
        "select[name*='work_auth']",
        "select[name*='authorized']",
        "select[name*='authorization']",
        "select[id*='work_auth']",
        "select[id*='authorized']",
        "select[id*='authorization']",
        "[id*='work_auth']",
    ], is_auth)
    for _kw in ("eligible to work", "work authorization", "authorized to work",
                "legally authorized", "eligible to work in"):
        if _select_by_label(frame, _kw, answer):
            _log(f"[gh-apply] work_auth filled via label kw={_kw!r}")
            break


def _fill_sponsorship(frame, profile: dict):
    raw = str(profile.get("requires_future_sponsorship", "")).strip().lower()
    needs  = raw in ("yes", "true", "1")
    answer = "Yes" if needs else "No"
    _log(f"[gh-apply] step: sponsorship raw={raw!r} answer={answer!r}")
    # Greenhouse typically labels "Requires Visa" / "Does Not Require Visa"
    _set_yes_no(frame, [
        "select[name*='visa']",
        "select[name*='sponsor']",
        "select[name*='sponsorship']",
        "select[id*='visa']",
        "select[id*='sponsor']",
        "select[id*='sponsorship']",
        "[id*='visa']",
    ], needs)
    for _kw in ("visa sponsorship", "require sponsorship", "sponsorship"):
        if _select_by_label(frame, _kw, answer):
            break


def _set_yes_no(frame, selectors: list, is_yes: bool):
    """Try select → radio to set a yes/no answer."""
    label = "Yes" if is_yes else "No"
    for sel in selectors:
        el = _query(frame, sel)
        if el is None:
            continue
        tag = el.evaluate("el => el.tagName.toLowerCase()")
        if tag == "select":
            for opt in (label, label.lower(), str(int(is_yes))):
                try:
                    el.select_option(label=opt)
                    return
                except Exception:
                    pass
                try:
                    el.select_option(value=opt)
                    return
                except Exception:
                    pass
        elif tag == "input":
            try:
                el.check()
                return
            except Exception:
                pass


def _fill_education(frame, profile: dict):
    # Graduate / primary education
    _fill_opt(frame, "[name*='school'][name*='[0]']",    profile.get("school"))
    _fill_opt(frame, "[placeholder*='School']",           profile.get("school"))
    _fill_opt(frame, "[placeholder*='University']",       profile.get("school"))
    _fill_opt(frame, "[name*='degree'][name*='[0]']",    profile.get("degree"))
    _fill_opt(frame, "[placeholder*='Degree']",           profile.get("degree"))
    # Graduation dates (graduate / primary)
    _select_opt(frame, [
        "select[name*='graduation'][name*='month']",
        "select[name*='grad_month']",
        "select[id*='graduation_month']",
    ], profile.get("graduation_month"))
    grad_year = str(profile.get("graduation_year", "") or "")
    _select_opt(frame, [
        "select[name*='graduation'][name*='year']",
        "select[name*='grad_year']",
        "select[id*='graduation_year']",
    ], grad_year)
    _fill_opt(frame, "input[name*='graduation_year']",   grad_year)
    # Undergraduate
    _fill_opt(frame, "[name*='school'][name*='[1]']",    profile.get("undergraduate_school"))
    _fill_opt(frame, "[name*='degree'][name*='[1]']",    profile.get("undergraduate_degree"))


def _fill_employment(frame, profile: dict):
    _fill_opt(frame, "#job_application_current_company",     profile.get("current_company"))
    _fill_opt(frame, "[name*='company'][name*='[0]']",       profile.get("current_company"))
    _fill_opt(frame, "[placeholder*='Company']",             profile.get("current_company"))
    _fill_opt(frame, "[placeholder*='Employer']",            profile.get("current_company"))
    _fill_opt(frame, "[placeholder*='Organization']",        profile.get("current_company"))
    _fill_opt(frame, "#job_application_current_title",       profile.get("current_title"))
    _fill_opt(frame, "[name*='title'][name*='[0]']",         profile.get("current_title"))
    _fill_opt(frame, "[placeholder*='Title']",               profile.get("current_title"))
    _fill_opt(frame, "[placeholder*='Position']",            profile.get("current_title"))
    _fill_opt(frame, "[placeholder*='Role']",                profile.get("current_title"))
    # Label-based fallbacks for non-standard field names / IDs
    if profile.get("current_company"):
        for _kw in ("current company", "current employer", "employer name", "company name"):
            if _fill_by_label(frame, _kw, profile["current_company"]):
                break
    if profile.get("current_title"):
        for _kw in ("current title", "job title", "current position", "position title"):
            if _fill_by_label(frame, _kw, profile["current_title"]):
                break


# Built-in rules applied to every form regardless of profile["question_rules"].
# User-defined rules take precedence (they are prepended at call time).
_BUILTIN_QUESTION_RULES: list = [
    {
        "keywords": [
            "eligible to work", "authorized to work", "work authorization",
            "legally authorized", "right to work",
        ],
        "profile_field": "work_authorization_us",
    },
    {
        "keywords": [
            "visa sponsorship", "require sponsorship", "need sponsorship",
            "sponsorship now", "sponsorship in the future", "future sponsorship",
        ],
        "profile_field": "requires_future_sponsorship",
    },
    {
        "keywords": [
            "previously employed", "previously been employed",
            "previously worked", "former employee",
            "worked here before", "worked for this company",
        ],
        "answer": "No",
    },
]


_DEMO_SELECTORS: dict = {
    "gender":            ["select[name*='gender']",       "select[id*='gender']",         "[id*='gender']"],
    "hispanic_latino":   ["select[name*='hispanic']",     "select[name*='latino']",       "[id*='hispanic']"],
    "race_ethnicity":    ["select[name*='race']",         "select[name*='ethnicity']",    "select[id*='race']",    "select[id*='ethnicity']"],
    "veteran_status":    ["select[name*='veteran']",      "select[id*='veteran']",        "[id*='veteran']"],
    "disability_status": ["select[name*='disability']",   "select[id*='disability']",     "[id*='disability']"],
    "pronouns":          ["select[name*='pronoun']",      "input[name*='pronoun']",       "[placeholder*='Pronoun']"],
    "sexual_orientation":["select[name*='sexual']",       "select[name*='orientation']",  "select[id*='orientation']"],
}

# Label keywords tried (in order) when CSS selectors don't find the element.
_DEMO_LABELS: dict = {
    "gender":            ["gender"],
    "hispanic_latino":   ["hispanic or latino", "hispanic", "latino"],
    "race_ethnicity":    ["race/ethnicity", "race or ethnicity", "race", "ethnicity"],
    "veteran_status":    ["veteran"],
    "disability_status": ["disability"],
    "pronouns":          ["pronoun"],
    "sexual_orientation":["sexual orientation", "orientation"],
}

# ── Structured-select guard ────────────────────────────────────────────────────
# Word tokens matched against word-split id/name parts.
_STRUCT_ID_WORDS: frozenset = frozenset((
    "country", "location", "city", "state", "province", "region",
    "referral", "source",
    "school", "degree", "graduation",
    "company", "employer", "title",
    "phone", "dialing",
))
# Multi-word label phrases safe for substring match (specific enough to not false-match).
_STRUCT_LBL_PHRASES: frozenset = frozenset((
    "phone country", "country code", "dialing code",
    "how did you hear", "how did you find",
    "current company", "current employer", "current title",
    "company name", "employer name", "job title",
))
# Single-word geographic/contact terms: only match when the WHOLE label is short
# (≤ 5 words) so we don't false-match "United States" or "currently eligible".
_STRUCT_LBL_SHORT_WORDS: frozenset = frozenset((
    "country", "location", "city", "state", "province", "region",
    "phone", "referral", "school", "degree", "graduation",
))


def _is_structured_select_target(label_text: str, el=None) -> bool:
    """Return True if this select is owned by a dedicated structured handler
    and must never be touched by generic question-rules logic."""
    norm_lbl = _norm(label_text)
    # 1. Multi-word phrase substring match
    if any(phrase in norm_lbl for phrase in _STRUCT_LBL_PHRASES):
        return True
    # 2. Short-label single-word match: only when label is ≤ 5 words.
    #    Prevents "state" matching "United States of America" in long questions.
    if len(norm_lbl.split()) <= 5:
        if any(_re.search(r'\b' + w + r'\b', norm_lbl) for w in _STRUCT_LBL_SHORT_WORDS):
            return True
    # 3. id/name word match
    if el is not None:
        try:
            raw_id   = (el.get_attribute("id")   or "").lower()
            raw_name = (el.get_attribute("name") or "").lower()
            parts = set(_re.split(r"[\W_]+", raw_id + " " + raw_name)) - {""}
            if parts & _STRUCT_ID_WORDS:
                return True
            full = raw_id + " " + raw_name
            if any(tok in full for tok in ("phone_country", "country_code", "how_did")):
                return True
        except Exception:
            return True  # conservative
    return False


def _apply_question_rules(frame, rules: list, profile: dict) -> list:
    """
    Scan form fields and apply keyword-based rules to unanswered questions.

    Handles <select>, radio <fieldset>, text <input>, and <textarea>.
    Skips elements already filled and elements matching MANUAL_REVIEW_KEYWORDS.
    Rules may specify ``"profile_field"`` (looked up in *profile*) or a
    hardcoded ``"answer"`` string.

    Returns a list of dicts for unanswered / skipped questions:
        {"label": str, "type": str, "options": list, "manual_review": bool}
    """
    # User rules take precedence; built-ins fill gaps for common questions.
    _all_rules = list(rules) + _BUILTIN_QUESTION_RULES
    if not _all_rules:
        return []

    unanswered: list = []

    def _resolve(rule: dict) -> str:
        """Return the answer string for a rule; empty string if profile field missing."""
        if "profile_field" in rule:
            return str(profile.get(rule["profile_field"], "") or "")
        return str(rule.get("answer", ""))

    def _find_rule(label_text: str) -> dict | None:
        """Return the first matching rule, or None (no match or manual-review topic)."""
        norm_lbl = _norm(label_text)
        for rule in _all_rules:
            for kw in rule.get("keywords", []):
                if _norm(kw) in norm_lbl:
                    return rule
        return None

    def _select_options(el) -> list:
        try:
            return el.evaluate(
                "el => Array.from(el.options).map(o => o.text.trim()).filter(t => t)"
            )
        except Exception:
            return []

    def _already_selected(el) -> bool:
        try:
            return bool(el.evaluate("el => el.selectedIndex > 0"))
        except Exception:
            return False

    # ── <select> elements ──────────────────────────────────────────
    try:
        selects = frame.query_selector_all("select")
    except Exception:
        selects = []

    for sel_el in selects:
        try:
            if not sel_el.is_visible():
                continue
            if _already_selected(sel_el):
                continue
            label_text = _elem_label_text(sel_el)
            if not label_text:
                continue
            if _is_structured_select_target(label_text, sel_el):
                try:
                    el_id   = sel_el.get_attribute("id")   or ""
                    el_name = sel_el.get_attribute("name") or ""
                except Exception:
                    el_id = el_name = ""
                _log(
                    f"[gh-apply] skip structured select "
                    f"label={label_text!r} id={el_id!r} name={el_name!r}"
                )
                continue
            options = _select_options(sel_el)
            if _is_manual_review_topic(label_text):
                try:
                    _mr_id   = sel_el.get_attribute("id")   or ""
                    _mr_name = sel_el.get_attribute("name") or ""
                except Exception:
                    _mr_id = _mr_name = ""
                _log(f"[gh-apply] unanswered select (manual-review) label={label_text!r} id={_mr_id!r} name={_mr_name!r}")
                unanswered.append({"label": label_text, "type": "select",
                                   "options": options, "manual_review": True})
                continue
            rule = _find_rule(label_text)
            if rule is None:
                try:
                    _ul_id   = sel_el.get_attribute("id")   or ""
                    _ul_name = sel_el.get_attribute("name") or ""
                except Exception:
                    _ul_id = _ul_name = ""
                _log(f"[gh-apply] unanswered select label={label_text!r} id={_ul_id!r} name={_ul_name!r} opts={options!r}")
                unanswered.append({"label": label_text, "type": "select",
                                   "options": options, "manual_review": False})
                continue
            answer = _resolve(rule)
            if not answer:
                continue
            try:
                el_id   = sel_el.get_attribute("id")   or ""
                el_name = sel_el.get_attribute("name") or ""
            except Exception:
                el_id = el_name = ""
            matched_kw = next(
                (kw for kw in rule.get("keywords", []) if _norm(kw) in _norm(label_text)),
                ""
            )
            chosen = _strong_option_match(options, answer)
            if chosen is None:
                _log(
                    f"[gh-apply] SKIP select id={el_id!r} label={label_text!r} "
                    f"answer={answer!r} — no strong option match in {options}"
                )
                unanswered.append({"label": label_text, "type": "select",
                                   "options": options, "manual_review": False})
                continue
            _log(
                f"[gh-apply] custom select label={label_text!r} "
                f"answer={answer!r} best={chosen!r}"
            )
            ok = _commit_select(sel_el, label=chosen)
            if not ok:
                _commit_select(sel_el, value=chosen)
            # Guard: if focus is still on this select after committing, skip and move on.
            try:
                still_active = sel_el.evaluate(
                    "el => el === document.activeElement"
                )
                if still_active:
                    _log(
                        f"[gh-apply] select still active after commit label={label_text!r}"
                    )
            except Exception:
                pass
        except Exception:
            continue

    # ── Radio fieldsets ────────────────────────────────────────────
    try:
        fieldsets = frame.query_selector_all("fieldset")
    except Exception:
        fieldsets = []

    for fs in fieldsets:
        try:
            if fs.query_selector("input[type='radio']:checked"):
                continue
            legend = fs.query_selector("legend")
            if not legend:
                continue
            label_text = legend.inner_text().strip()
            if not label_text:
                continue
            if _is_structured_select_target(label_text):
                _log(f"[gh-apply] skip structured radio label={label_text!r}")
                continue
            radio_texts = [lb.inner_text() for lb in fs.query_selector_all("label")]
            if _is_manual_review_topic(label_text):
                unanswered.append({"label": label_text, "type": "radio",
                                   "options": radio_texts, "manual_review": True})
                continue
            rule = _find_rule(label_text)
            if rule is None:
                unanswered.append({"label": label_text, "type": "radio",
                                   "options": radio_texts, "manual_review": False})
                continue
            answer = _resolve(rule)
            if not answer:
                continue
            radio_labels = fs.query_selector_all("label")
            radio_texts  = [lb.inner_text().strip() for lb in radio_labels]
            chosen_opt   = _strong_option_match(radio_texts, answer)
            if chosen_opt is None:
                _log(
                    f"[gh-apply] SKIP radio label={label_text!r} answer={answer!r} "
                    f"— no strong match in {radio_texts}"
                )
                continue
            _log(
                f"[gh-apply] radio label={label_text!r} answer={answer!r} → {chosen_opt!r}"
            )
            for lbl in radio_labels:
                if lbl.inner_text().strip() != chosen_opt:
                    continue
                radio = lbl.query_selector("input[type='radio']")
                if radio is None:
                    for_id = lbl.get_attribute("for")
                    if for_id:
                        radio = fs.query_selector(f"#{for_id}")
                if radio and radio.is_visible():
                    try:
                        radio.check()
                    except Exception:
                        pass
                break
        except Exception:
            continue

    # ── Loose radio groups (no fieldset wrapper) ────────────────────
    # Group by name; skip groups already inside a <fieldset>.
    try:
        _seen_radio_names: set = set()
        for _radio in frame.query_selector_all("input[type='radio']"):
            try:
                if not _radio.is_visible():
                    continue
                _rname = (_radio.get_attribute("name") or "").strip()
                if not _rname or _rname in _seen_radio_names:
                    continue
                # Skip if inside a fieldset (handled above)
                in_fs = _radio.evaluate(
                    "el => el.closest('fieldset') !== null"
                )
                if in_fs:
                    _seen_radio_names.add(_rname)
                    continue
                _seen_radio_names.add(_rname)
                # Already answered?
                group_checked = frame.query_selector(
                    f"input[type='radio'][name='{_rname}']:checked"
                )
                if group_checked:
                    continue
                # Collect all radios + their visible label texts
                _group = frame.query_selector_all(
                    f"input[type='radio'][name='{_rname}']"
                )
                _opt_texts = []
                for _r in _group:
                    try:
                        _lbl_el = frame.query_selector(
                            f"label[for='{_r.get_attribute('id') or ''}']"
                        )
                        _opt_texts.append(
                            (_lbl_el.inner_text().strip() if _lbl_el else "")
                        )
                    except Exception:
                        _opt_texts.append("")
                # Derive group question from closest container label
                _qlabel = _elem_label_text(_group[0]) if _group else ""
                if not _qlabel:
                    continue
                if _is_manual_review_topic(_qlabel):
                    continue
                _rule = _find_rule(_qlabel)
                if _rule is None:
                    continue
                _ans = _resolve(_rule)
                if not _ans:
                    continue
                _chosen = _strong_option_match(
                    [t for t in _opt_texts if t], _ans
                )
                if _chosen is None:
                    _log(
                        f"[gh-apply] SKIP loose-radio label={_qlabel!r} "
                        f"answer={_ans!r} — no strong match"
                    )
                    continue
                _log(
                    f"[gh-apply] loose-radio label={_qlabel!r} "
                    f"answer={_ans!r} → {_chosen!r}"
                )
                for _r, _t in zip(_group, _opt_texts):
                    if _t == _chosen and _r.is_visible():
                        try:
                            _r.check()
                        except Exception:
                            pass
                        break
            except Exception:
                continue
    except Exception:
        pass

    # ── Text inputs and textareas ──────────────────────────────────
    # Skip IDs already handled by structured fill code above.
    _SKIP_IDS = frozenset({
        "first_name", "last_name", "email", "phone",
        "job_application_location",
        "job_application_current_company",
        "job_application_current_title",
    })
    # Skip elements whose name/id contains these substrings (dedicated handlers exist).
    _SKIP_NAME_PARTS = (
        "linkedin", "github", "website", "portfolio",
        "cover_letter", "cover",
        "phone_country", "phone",
    )

    for css, field_type in [
        ("input[type='text'], input:not([type])", "text"),
        ("textarea", "textarea"),
    ]:
        try:
            elements = frame.query_selector_all(css)
        except Exception:
            elements = []

        for el in elements:
            try:
                if not el.is_visible():
                    continue
                el_id   = (el.get_attribute("id")   or "").lower()
                el_name = (el.get_attribute("name") or "").lower()
                if el_id in _SKIP_IDS:
                    continue
                if any(s in el_id or s in el_name for s in _SKIP_NAME_PARTS):
                    continue
                # Skip if the field already has a value (handled earlier).
                try:
                    if el.input_value().strip():
                        continue
                except Exception:
                    pass
                label_text = _elem_label_text(el)
                if not label_text:
                    continue
                # Skip text inputs that have dedicated fill handlers (country, location,
                # phone, city, etc.) — same guard used in the select and radio loops.
                if _is_structured_select_target(label_text, el):
                    _log(f"[gh-apply] skip structured text input label={label_text!r} id={el_id!r} name={el_name!r}")
                    continue
                if _is_manual_review_topic(label_text):
                    unanswered.append({"label": label_text, "type": field_type,
                                       "options": [], "manual_review": True})
                    continue
                rule = _find_rule(label_text)
                if rule is None:
                    _log(f"[gh-apply] unanswered {field_type} label={label_text!r} id={el_id!r} name={el_name!r}")
                    unanswered.append({"label": label_text, "type": field_type,
                                       "options": [], "manual_review": False})
                    continue
                answer = _resolve(rule)
                if answer:
                    try:
                        el.fill(answer)
                    except Exception:
                        pass
            except Exception:
                continue

    return unanswered


def _fill_demographic(frame, field: str, value: str):
    """Fill a demographic select/input ONLY if the element exists in the form."""
    if not value:
        return

    def _try_select(el) -> bool:
        try:
            opts = el.evaluate(
                "el => Array.from(el.options).map(o => o.text.trim()).filter(t => t)"
            )
        except Exception:
            opts = []
        best = _best_option_match(opts, value)
        for opt in filter(None, [best, value, value.lower()]):
            try:
                el.select_option(label=opt)
                return True
            except Exception:
                pass
            try:
                el.select_option(value=opt)
                return True
            except Exception:
                pass
        return False

    # ── CSS-selector pass ───────────────────────────────────────────
    for sel in _DEMO_SELECTORS.get(field, []):
        el = _query(frame, sel)
        if el is None:
            continue
        try:
            tag = el.evaluate("el => el.tagName.toLowerCase()")
        except Exception:
            continue
        if tag == "select":
            if _try_select(el):
                return
        else:
            try:
                el.fill(value)
                return
            except Exception:
                pass

    # ── Label-based fallback ────────────────────────────────────────
    for kw in _DEMO_LABELS.get(field, []):
        if _select_by_label(frame, kw, value):
            return
