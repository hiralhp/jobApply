"""Deterministic job-fit scorer for Greenhouse jobs.

All tunable logic lives in scoring_config.json.
No LLM, no fuzzy matching, no embeddings — only explicit keyword matching.

Pipeline (per job):
  1. normalize title
  2. hard reject: internship
  3. hard reject: non-US location
  4. hard reject: software-engineering role
  5. role matching  (core_direct → strategic_adjacent → commercial_adjacent →
                     weak_adjacent → negative → default_low)
     - bare "program manager" triggers a context-qualifier check that may
       promote, demote, or hard-reject based on title qualifiers
  6. hard reject: non-target PM function (if PM + bad qualifiers only)
  7. component scoring (location, resume, seniority, company)
  8. cap-at-review for commercial keywords
  9. bucket + reason
"""
from __future__ import annotations

import json
import re
from pathlib import Path

SCORING_CONFIG_PATH = Path(__file__).parent / "scoring_config.json"

# ---------------------------------------------------------------------------
# Config I/O
# ---------------------------------------------------------------------------

def load_scoring_config() -> dict:
    if SCORING_CONFIG_PATH.exists():
        try:
            with open(SCORING_CONFIG_PATH) as f:
                return json.load(f)
        except Exception:
            pass
    return _default_config()


def save_scoring_config(config: dict) -> None:
    with open(SCORING_CONFIG_PATH, "w") as f:
        json.dump(config, f, indent=2)


def _default_config() -> dict:
    """Fallback — only used when scoring_config.json is missing."""
    return {
        "thresholds": {"auto_apply": 70, "review": 55},
        "role_weights": {
            "core_direct": 45, "strategic_adjacent": 28,
            "commercial_adjacent": 19, "weak_adjacent": 16, "default_low": 5,
        },
        "location_weights": {
            "nyc": 20, "remote_us": 18, "tier_1_hub": 14,
            "major_hub": 12, "other_us": 8, "unknown": 10,
        },
        "seniority_weights": {"senior": 10, "mid": 8, "junior": 6},
        "company_default_score": 3,
        "hard_reject_role_keywords": [
            "software engineer", "backend engineer", "frontend engineer",
            "front end engineer", "full stack engineer", "fullstack engineer",
            "machine learning engineer", "ml engineer", "applied ai engineer",
            "data engineer", "infrastructure engineer", "platform engineer",
            "site reliability engineer", "devops engineer", "cloud engineer",
            "software developer", "web developer", "mobile developer",
            "ios developer", "android developer", "frontend developer",
            "backend developer", "full stack developer", "data scientist",
        ],
        "hard_reject_role_tokens": ["swe", "sre"],
        "hard_reject_engineer": True,
        "engineer_exception_phrases": [
            "solutions engineer", "forward deployed engineer",
            "customer solutions engineer", "technical solutions engineer",
        ],
        "hard_reject_developer": True,
        "developer_exception_phrases": [
            "developer relations", "developer advocate", "developer advocacy",
            "developer programs", "developer program", "developer marketing",
            "developer community", "developer experience", "developer platform",
        ],
        "role_keywords": {
            "core_direct": [
                "product manager", "technical program manager", "tpm",
                "strategy and operations", "business operations",
                "ai strategist", "product strategy", "strategic programs",
                "strategic program", "product programs", "head of product",
                "director of product", "vp of product", "vp product", "product lead",
            ],
            "strategic_adjacent": [
                "sales strategy", "field operations", "research operations",
                "portfolio planning", "business planning", "strategic planning",
                "operating planning", "operational excellence",
                "program manager", "product operations", "platform strategy",
                "forward deployed", "revenue operations", "go-to-market", "gtm",
                "growth strategy", "growth operations", "biz ops", "ai operations",
                "technical strategy", "head of strategy", "strategy manager",
                "strategy director", "strategy lead", "strategic operations",
                "ai product", "growth",
            ],
            "commercial_adjacent": [
                "head of product marketing", "product marketing",
                "product partnerships", "partner manager", "partnerships manager",
                "developer relations", "developer advocate", "developer advocacy",
                "business development", "growth manager", "head of growth",
                "director of growth", "growth product", "product analyst",
            ],
            "weak_adjacent": [
                "chief of staff", "solutions architect", "solutions engineer",
                "technical solutions", "technical account manager", "project manager",
                "implementation manager", "product specialist", "partnerships",
                "consultant", "analyst",
            ],
            "negative": [
                "human resources", "customer support", "customer success",
                "talent acquisition", "accounts payable", "accounts receivable",
                "accounting", "compliance", "recruiting", "recruiter",
                "bookkeeper", "controller", "paralegal", "payroll", "collections",
                "finance", "talent", "legal", "hr",
            ],
        },
        "program_manager_good_qualifiers": [
            "technical", "product", "strategy", "strategic", "business", "ai",
            "transformation", "platform", "revenue", "automation",
        ],
        "program_manager_bad_qualifiers": [
            "legal", "procurement", "workplace", "facilities", "compliance",
            "payroll", "recruiting", "support", "vendor", "hr", "finance",
            "real estate", "benefits", "accounting", "tax", "communications",
        ],
        "cap_at_review_keywords": [
            "product marketing", "head of product marketing",
            "product partnerships", "partner manager", "partnerships manager",
        ],
        "resume_keywords": {
            "ai_automation": ["ai", "automation", "agent", "agents", "llm"],
            "product": ["product", "roadmap", "prd", "strategy"],
            "analytics": ["analytics", "sql", "kpi", "kpis"],
            "platform": ["platform", "infrastructure", "cloud"],
            "cross_functional": [
                "cross-functional", "cross functional", "stakeholder", "stakeholders",
            ],
        },
        "resume_overlap_thresholds": {"strong": 4, "good": 2, "partial": 1},
        "resume_overlap_weights": {"strong": 20, "good": 14, "partial": 8, "weak": 3},
        "nyc_keywords": ["new york", "nyc", "manhattan", "brooklyn", "queens", "bronx", "ny"],
        "tier_1_hub_keywords": [
            "san francisco", "bay area", "silicon valley", "palo alto", "menlo park",
            "mountain view", "sunnyvale", "santa clara", "san jose",
            "los angeles", "seattle", "boston", "sf",
        ],
        "remote_keywords": ["remote", "work from home", "wfh", "distributed"],
        "major_hub_keywords": [
            "washington dc", "washington, dc", "salt lake city", "minneapolis",
            "philadelphia", "san diego", "las vegas", "nashville", "charlotte",
            "portland", "chicago", "atlanta", "houston", "phoenix", "detroit",
            "raleigh", "austin", "denver", "dallas", "miami",
        ],
        "non_us_keywords": [
            "united kingdom", "england", "scotland", "wales",
            "canada", "toronto", "vancouver", "montreal",
            "india", "bangalore", "bengaluru", "mumbai", "delhi",
            "hyderabad", "chennai", "pune",
            "germany", "berlin", "munich", "frankfurt", "hamburg",
            "france", "paris", "australia", "sydney", "melbourne", "brisbane",
            "singapore", "japan", "tokyo", "china", "beijing", "shanghai",
            "ireland", "netherlands", "amsterdam", "brazil", "mexico",
            "spain", "madrid", "barcelona", "sweden", "stockholm",
            "israel", "tel aviv", "switzerland", "zurich",
            "poland", "warsaw", "czech", "philippines",
            "indonesia", "jakarta", "hong kong", "taiwan", "taipei",
            "uk", "emea", "apac", "latam",
        ],
    }


# ---------------------------------------------------------------------------
# Title normalisation
# ---------------------------------------------------------------------------

_ABBREV_SUBS: list[tuple[str, str]] = [
    (r"\bsr\b",  "senior"),
    (r"\bjr\b",  "junior"),
    (r"\bmgr\b", "manager"),
]

_INTERNSHIP_RE = re.compile(r"\bintern(ship|ing|s)?\b")


def normalize_title(title: str) -> str:
    """Lowercase, expand abbreviations, strip punctuation, collapse whitespace.

    "Sr. Product Mgr, Growth & AI" → "senior product manager growth and ai"
    """
    t = title.lower()
    t = re.sub(r"\s*&\s*", " and ", t)          # & → and
    t = re.sub(r"[^\w\s]", " ", t)              # strip punctuation
    for pattern, replacement in _ABBREV_SUBS:
        t = re.sub(pattern, replacement, t)
    t = re.sub(r"\s+", " ", t)
    return t.strip()


# ---------------------------------------------------------------------------
# Keyword helpers
# ---------------------------------------------------------------------------

def _kw_match(keyword: str, text: str) -> bool:
    """Word-boundary-aware substring match (both keyword and text already normalised)."""
    pattern = r"(?<![a-z])" + re.escape(keyword) + r"(?![a-z])"
    return bool(re.search(pattern, text))


def _normalise_kw(kw: str) -> str:
    return normalize_title(kw)


# ---------------------------------------------------------------------------
# Hard filter helpers
# ---------------------------------------------------------------------------

def _is_internship(normalized_title: str) -> bool:
    return bool(_INTERNSHIP_RE.search(normalized_title))


def _is_swe_hard_reject(normalized_title: str, config: dict) -> tuple[bool, str | None]:
    """Return (should_reject, matched_rule).

    Checks in order:
      1. Explicit hard-reject keyword list (longest first).
      2. Role tokens  ("swe", "sre")  as whole words.
      3. Generic  "engineer"  token unless an exception phrase is present.
      4. Generic  "developer" token unless an exception phrase is present.
    """
    # 1. Explicit keyword list
    for kw in sorted(config.get("hard_reject_role_keywords", []), key=len, reverse=True):
        if _kw_match(_normalise_kw(kw), normalized_title):
            return True, kw

    # 2. Short role tokens
    for token in config.get("hard_reject_role_tokens", []):
        if re.search(r"\b" + re.escape(token) + r"\b", normalized_title):
            return True, token

    # 3. Generic "engineer" (with exceptions)
    if config.get("hard_reject_engineer", True):
        if re.search(r"\bengineer\b", normalized_title):
            exceptions = [_normalise_kw(e) for e in config.get("engineer_exception_phrases", [])]
            if not any(_kw_match(exc, normalized_title) for exc in exceptions):
                return True, "engineer"

    # 4. Generic "developer" (with exceptions)
    if config.get("hard_reject_developer", True):
        if re.search(r"\bdeveloper\b", normalized_title):
            exceptions = [_normalise_kw(e) for e in config.get("developer_exception_phrases", [])]
            if not any(_kw_match(exc, normalized_title) for exc in exceptions):
                return True, "developer"

    return False, None


# ---------------------------------------------------------------------------
# Scoring components
# ---------------------------------------------------------------------------

# Priority order for same-length keyword tiebreaking
_CATEGORY_ORDER: dict[str, int] = {
    "core_direct":         0,
    "strategic_adjacent":  1,
    "commercial_adjacent": 2,
    "weak_adjacent":       3,
}

_POSITIVE_CATS = ("core_direct", "strategic_adjacent", "commercial_adjacent", "weak_adjacent")


def _pm_context_check(
    normalized_title: str,
    matched_category: str,
    config: dict,
) -> tuple[str, str | None, str | None]:
    """Context-aware qualifier check for bare 'program manager' titles.

    Returns (category, matched_rule, fallback_reason).

    - Pure bad qualifiers  → default_low + non-target reason (triggers hard reject upstream)
    - Mixed good+bad       → weak_adjacent (downranked)
    - Good qualifier only  → core_direct (promoted)
    - No qualifiers        → keep as strategic_adjacent (plain PM is not direct)
    """
    good = [_normalise_kw(q) for q in config.get("program_manager_good_qualifiers", [])]
    bad  = [_normalise_kw(q) for q in config.get("program_manager_bad_qualifiers", [])]

    has_good = any(_kw_match(q, normalized_title) for q in good)
    has_bad  = any(_kw_match(q, normalized_title) for q in bad)

    if has_bad and not has_good:
        matched_bad = next(q for q in bad if _kw_match(q, normalized_title))
        return "default_low", None, f"non-target program function: {matched_bad}"
    if has_bad and has_good:
        return "weak_adjacent", "program manager", None
    if has_good:
        return "core_direct", "program manager", None
    # no qualifiers — plain PM is strategic_adjacent (not a direct match)
    return matched_category, "program manager", None


def _match_role(
    normalized_title: str,
    config: dict,
) -> tuple[str, str | None, str | None]:
    """Return (category, matched_rule, fallback_reason).

    All positive-bucket keywords are sorted globally by phrase length (descending)
    so longer, more-specific phrases always win regardless of bucket.  Within
    equal-length phrases, bucket priority (core_direct first) acts as tiebreaker.

    Bare 'program manager' triggers _pm_context_check for qualifier-aware routing.
    Negative keywords are checked last (only if no positive match).
    """
    kws = config.get("role_keywords", {})

    # Build flat list: sort key = (-len, category_priority)
    candidates: list[tuple[int, int, str, str]] = []
    for cat in _POSITIVE_CATS:
        for kw in kws.get(cat, []):
            candidates.append((-len(kw), _CATEGORY_ORDER.get(cat, 99), cat, kw))
    candidates.sort()

    for _, _, category, kw in candidates:
        if _kw_match(_normalise_kw(kw), normalized_title):
            if kw == "program manager":
                return _pm_context_check(normalized_title, category, config)
            return category, kw, None

    # Negative keywords (only if no positive match)
    for kw in sorted(kws.get("negative", []), key=len, reverse=True):
        if _kw_match(_normalise_kw(kw), normalized_title):
            return "default_low", None, f"negative keyword: {kw}"

    return "default_low", None, "no role keyword match"


def _score_location(location: str, config: dict) -> tuple[int, str]:
    """Return (score, category).  'non_us' triggers a hard reject upstream."""
    lw = config["location_weights"]

    if not location or not location.strip():
        return lw["unknown"], "unknown"

    loc = location.lower()

    for kw in config["non_us_keywords"]:
        if _kw_match(kw, loc):
            return 0, "non_us"

    for kw in config["nyc_keywords"]:
        if _kw_match(kw, loc):
            return lw["nyc"], "nyc"

    for kw in config["remote_keywords"]:
        if kw in loc:
            return lw["remote_us"], "remote_us"

    for kw in config.get("tier_1_hub_keywords", []):
        if _kw_match(kw, loc):
            return lw.get("tier_1_hub", lw.get("sf", 14)), "tier_1_hub"

    for kw in config["major_hub_keywords"]:
        if kw in loc:
            return lw["major_hub"], "major_hub"

    return lw["other_us"], "other_us"


def _score_resume(description_text: str, config: dict) -> tuple[int, list[str]]:
    """Return (score, matched_theme_names)."""
    weights = config["resume_overlap_weights"]

    if not description_text or not description_text.strip():
        return weights.get("weak", 3), []

    text = description_text.lower()
    matched: list[str] = []

    for theme, keywords in config["resume_keywords"].items():
        if any(kw in text for kw in keywords):
            matched.append(theme)

    n = len(matched)
    thresholds = config["resume_overlap_thresholds"]

    if n >= thresholds["strong"]:
        score = weights["strong"]
    elif n >= thresholds["good"]:
        score = weights["good"]
    elif n >= thresholds["partial"]:
        score = weights["partial"]
    else:
        score = weights.get("weak", 3)

    return score, sorted(matched)


_SENIOR_RE = re.compile(
    r"\b(senior|lead|principal|staff|manager|director|vp|vice president|head of|chief)\b"
)
_JUNIOR_RE = re.compile(
    r"\b(junior|associate|entry level|entry-level|new grad|graduate)\b"
)


def _score_seniority(normalized_title: str, config: dict) -> tuple[int, str]:
    sw = config["seniority_weights"]
    if _SENIOR_RE.search(normalized_title):
        return sw["senior"], "senior"
    if _JUNIOR_RE.search(normalized_title):
        return sw["junior"], "junior"
    return sw["mid"], "mid"


# ---------------------------------------------------------------------------
# Reason builder
# ---------------------------------------------------------------------------

_LOC_LABEL: dict[str, str] = {
    "nyc":        "NYC preferred location",
    "remote_us":  "remote US",
    "tier_1_hub": "tier-1 tech hub",
    "sf":         "tier-1 tech hub",   # backward compat for stored reasons
    "major_hub":  "major US hub",
    "other_us":   "other US location",
    "unknown":    "unknown location",
}

_ROLE_LABEL: dict[str, str] = {
    "core_direct":         "direct match",
    "strategic_adjacent":  "strategic adjacent match",
    "commercial_adjacent": "commercial adjacent match",
    "weak_adjacent":       "weak adjacent match",
    "default_low":         "low-priority match",
    # Legacy aliases kept for stored reasons
    "direct":          "direct match",
    "strong_adjacent": "strong adjacent match",
}


def _build_reason(
    bucket: str,
    role_category: str,
    matched_rule: str | None,
    loc_category: str,
    resume_matches: list[str],
    fallback_reason: str | None,
) -> str:
    if bucket == "rejected":
        if fallback_reason == "no role keyword match":
            return "Rejected: no role match (default fallback)"
        if fallback_reason and fallback_reason.startswith("negative keyword"):
            kw = fallback_reason.split(":", 1)[-1].strip()
            return f"Rejected: non-target function ({kw})"
        return "Rejected: low fit score"

    prefix = "Approved" if bucket == "approved_auto_apply" else "Review"

    cat_label = _ROLE_LABEL.get(role_category, role_category.replace("_", " "))
    role_part  = f"{cat_label} ({matched_rule})" if matched_rule else cat_label

    loc_part = _LOC_LABEL.get(loc_category, loc_category)

    parts = [role_part, loc_part]
    if resume_matches:
        n = len(resume_matches)
        if n >= 4:
            parts.append("strong skill overlap")
        elif n >= 2:
            parts.append(f"skill overlap ({', '.join(resume_matches[:2])})")
        else:
            parts.append(f"partial skill match ({resume_matches[0]})")

    return f"{prefix}: {', '.join(parts)}"


# ---------------------------------------------------------------------------
# Main scoring entry point
# ---------------------------------------------------------------------------

def score_job(
    role: str,
    location: str,
    description_text: str,
    employment_type: str,
    config: dict | None = None,
) -> dict:
    """Score a single Greenhouse job deterministically.

    Returns dict with:
        fit_score, fit_bucket, fit_reason, hard_reject_reason, fit_breakdown
    """
    if config is None:
        config = load_scoring_config()

    normalized = normalize_title(role)

    # ── Hard filter: internship ────────────────────────────────────────────
    if _is_internship(normalized):
        return _hard_reject(
            reason="Rejected: internship role",
            hard_reject_reason="Internship role",
            role_category="rejected",
            fallback_reason="internship",
            location_category=None,
        )

    # ── Hard filter: non-US ────────────────────────────────────────────────
    loc_score, loc_category = _score_location(location, config)
    if loc_category == "non_us":
        return _hard_reject(
            reason="Rejected: international / non-US role",
            hard_reject_reason="International / non-US role",
            role_category="rejected",
            fallback_reason="non_us_location",
            location_category="non_us",
        )

    # ── Hard filter: software engineering role ────────────────────────────
    is_swe, swe_rule = _is_swe_hard_reject(normalized, config)
    if is_swe:
        return _hard_reject(
            reason=f"Rejected: software engineering role ({swe_rule})",
            hard_reject_reason=f"Software engineering role ({swe_rule})",
            role_category="hard_reject_swe",
            matched_rule=swe_rule,
            fallback_reason="software engineering role",
            location_category=loc_category,
        )

    # ── Hard filter: seniority too high ───────────────────────────────────
    _SENIOR_TITLE_RE = re.compile(
        r'\b(senior staff|staff|principal|director|head|vp|vice president)\b'
    )
    _SENIORITY_EXCEPTION_RE = re.compile(
        r'[456]\+?\s*years?|4-6\s*years?|5-6\s*years?|up to 6 years?',
        re.IGNORECASE,
    )
    if _SENIOR_TITLE_RE.search(normalized):
        if not _SENIORITY_EXCEPTION_RE.search(description_text):
            return _hard_reject(
                reason="Rejected: seniority too high",
                hard_reject_reason="Seniority too high",
                role_category="rejected",
                fallback_reason="seniority_too_high",
                location_category=loc_category,
            )

    # ── Hard filter: degree requirements ──────────────────────────────────
    _combined_text = (role + " " + description_text).lower()
    _JD_RE  = re.compile(r'\bjd\b|juris doctor|law degree|bar exam|bar admission')
    _PHD_RE = re.compile(r'\bphd\b|\bph\.d\b|doctorate|doctoral degree')
    _MD_RE  = re.compile(r'\bmd\b|\bm\.d\b|medical degree|medical doctor')
    if _JD_RE.search(_combined_text):
        return _hard_reject(
            reason="Rejected: requires JD",
            hard_reject_reason="Requires JD",
            role_category="rejected",
            fallback_reason="requires_jd",
            location_category=loc_category,
        )
    if _PHD_RE.search(_combined_text):
        return _hard_reject(
            reason="Rejected: requires PhD",
            hard_reject_reason="Requires PhD",
            role_category="rejected",
            fallback_reason="requires_phd",
            location_category=loc_category,
        )
    if _MD_RE.search(_combined_text):
        return _hard_reject(
            reason="Rejected: requires MD",
            hard_reject_reason="Requires MD",
            role_category="rejected",
            fallback_reason="requires_md",
            location_category=loc_category,
        )

    # ── Hard filter: legal / compliance role ──────────────────────────────
    # Check title only — these words appear in many non-legal JD descriptions
    # (e.g. "compliance" in an EIR or strategy role).
    _LEGAL_KWS = {
        "legal", "counsel", "litigation", "regulatory", "contracts",
        "contracting", "procurement", "vendor management", "outside counsel",
        "paralegal", "compliance", "privacy",
    }
    if any(kw in normalized for kw in _LEGAL_KWS):
        return _hard_reject(
            reason="Rejected: legal / compliance role",
            hard_reject_reason="Legal / compliance role",
            role_category="rejected",
            fallback_reason="legal_compliance_role",
            location_category=loc_category,
        )

    # ── Marketing overlap check ────────────────────────────────────────────
    _MARKETING_TITLE_RE = re.compile(
        r'\b(marketing|product marketing|brand|communications)\b'
    )
    _MARKETING_TECH_KWS = [
        "product", "roadmap", "sql", "analytics", "experimentation",
        "platform", "technical", "api", "automation", "ai",
    ]
    cap_at_review = False
    if _MARKETING_TITLE_RE.search(normalized):
        _desc_lower = description_text.lower()
        _overlap_count = sum(1 for kw in _MARKETING_TECH_KWS if kw in _desc_lower)
        if _overlap_count < 2:
            return _hard_reject(
                reason="Rejected: marketing role without technical/product overlap",
                hard_reject_reason="Marketing role without technical/product overlap",
                role_category="rejected",
                fallback_reason="marketing_no_overlap",
                location_category=loc_category,
            )
        cap_at_review = True

    # ── Role matching ──────────────────────────────────────────────────────
    role_category, matched_rule, fallback_reason = _match_role(normalized, config)

    # Hard reject: non-target PM function (bare PM + only bad qualifiers)
    if fallback_reason and fallback_reason.startswith("non-target program function"):
        func_name = fallback_reason.split(":", 1)[-1].strip()
        return _hard_reject(
            reason=f"Rejected: non-target program function ({func_name})",
            hard_reject_reason=f"Non-target program function ({func_name})",
            role_category="rejected",
            fallback_reason=fallback_reason,
            location_category=loc_category,
        )

    # ── Description-based fallback promotion ──────────────────────────────
    # Unconventional titles (EIR, etc.) that get no role match can still be
    # promoted to strategic_adjacent when the description carries enough
    # strategy/ops signal words.  Fully config-driven — no hard-coded lists.
    if role_category == "default_low" and fallback_reason == "no role keyword match":
        _fb_kws     = config.get("desc_fallback_strategic_keywords", [])
        _fb_min     = config.get("desc_fallback_min_matches", 4)
        if _fb_kws and description_text:
            _desc_l = description_text.lower()
            _hits   = sum(1 for kw in _fb_kws if kw in _desc_l)
            if _hits >= _fb_min:
                role_category  = "strategic_adjacent"
                matched_rule   = "desc:strategy/ops signals"
                fallback_reason = None

    # ── Scoring ────────────────────────────────────────────────────────────
    role_score = config["role_weights"].get(role_category, config["role_weights"]["default_low"])

    resume_score, resume_matches = _score_resume(description_text, config)
    seniority_score, _level      = _score_seniority(normalized, config)
    company_score                = config["company_default_score"]

    total = max(0, min(100, role_score + loc_score + resume_score + seniority_score + company_score))

    auto_thresh   = config["thresholds"]["auto_apply"]
    review_thresh = config["thresholds"]["review"]

    if total >= auto_thresh:
        bucket = "approved_auto_apply"
    elif total >= review_thresh:
        bucket = "review"
    else:
        bucket = "rejected"

    # ── Cap-at-review for commercial roles ────────────────────────────────
    if bucket == "approved_auto_apply" and matched_rule:
        cap_set = {_normalise_kw(k) for k in config.get("cap_at_review_keywords", [])}
        if _normalise_kw(matched_rule) in cap_set:
            bucket = "review"

    # ── Cap-at-review for marketing overlap ───────────────────────────────
    if cap_at_review and bucket == "approved_auto_apply":
        bucket = "review"

    reason = _build_reason(bucket, role_category, matched_rule, loc_category, resume_matches, fallback_reason)

    return {
        "fit_score":         total,
        "fit_bucket":        bucket,
        "fit_reason":        reason,
        "hard_reject_reason": None,
        "fit_breakdown": {
            "role":                  role_score,
            "location":              loc_score,
            "resume":                resume_score,
            "seniority":             seniority_score,
            "company":               company_score,
            "total":                 total,
            "matched_role_category": role_category,
            "matched_role_rule":     matched_rule,
            "location_category":     loc_category,
            "resume_matches":        resume_matches,
            "fallback_reason":       fallback_reason,
        },
    }


def _hard_reject(
    *,
    reason: str,
    hard_reject_reason: str,
    role_category: str,
    fallback_reason: str,
    location_category: str | None,
    matched_rule: str | None = None,
) -> dict:
    return {
        "fit_score":         0,
        "fit_bucket":        "rejected",
        "fit_reason":        reason,
        "hard_reject_reason": hard_reject_reason,
        "fit_breakdown": {
            "role": 0, "location": 0, "resume": 0,
            "seniority": 0, "company": 0, "total": 0,
            "matched_role_category": role_category,
            "matched_role_rule":     matched_rule,
            "location_category":     location_category,
            "resume_matches":        [],
            "fallback_reason":       fallback_reason,
        },
    }


# ---------------------------------------------------------------------------
# UI colour helper (unchanged)
# ---------------------------------------------------------------------------

def score_to_color(score) -> tuple[str, str]:
    """Return (bg_hex, text_hex).  Gradient: 0=red, 50=yellow, 100=green.  None→gray."""
    if score is None:
        return "#f3f4f6", "#6b7280"

    score = max(0, min(100, int(score)))
    hue   = score * 1.2  # 0→0, 50→60, 100→120

    def _hsl_to_hex(h: float, s: float, l: float) -> str:
        h_norm = h / 360.0
        if s == 0:
            v = round(l * 255)
            return f"#{v:02x}{v:02x}{v:02x}"

        def _ch(n: float) -> int:
            k = (n + h_norm * 12) % 12
            a = s * min(l, 1 - l)
            return round((l - a * max(-1.0, min(k - 3, 9 - k, 1.0))) * 255)

        return f"#{_ch(0):02x}{_ch(8):02x}{_ch(4):02x}"

    return _hsl_to_hex(hue, 0.75, 0.88), _hsl_to_hex(hue, 0.60, 0.28)
