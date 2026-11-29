"""
Natural-language loan search.

"low risk loans under 12 months with more than 10% interest"
    -> Claude -> {"risk_tiers": ["A","B"], "term_max": 12, "rate_min": 10, ...}
    -> validated -> Django ORM filters.

The model only produces filter JSON; it never sees or touches the database.
"""
import logging
import re

from django.db.models import F, Q

from enhancefund import ai_service
from enhancefund.ai_service import AIServiceError

logger = logging.getLogger(__name__)

TIERS = ["A", "B", "C", "D", "E"]
SORTS = ["best_match", "rate_desc", "rate_asc", "amount_asc", "amount_desc", "term_asc", "newest", "risk_asc"]
MAX_RESULTS = 50

_n = ai_service.nullable({"type": "number"})

FILTER_SCHEMA = {
    "type": "object",
    "properties": {
        "understood": {"type": "boolean"},
        "risk_tiers": {"type": "array", "items": {"type": "string", "enum": TIERS}},
        "term_min": _n,
        "term_max": _n,
        "rate_min": _n,
        "rate_max": _n,
        "amount_min": _n,
        "amount_max": _n,
        "purpose_keywords": {"type": "array", "items": {"type": "string"}},
        "only_open": {"type": "boolean"},
        "sort_by": {"type": "string", "enum": SORTS},
        "summary": {"type": "string"},
    },
    "required": ["understood", "risk_tiers", "term_min", "term_max", "rate_min", "rate_max",
                 "amount_min", "amount_max", "purpose_keywords", "only_open", "sort_by", "summary"],
    "additionalProperties": False,
}

SEARCH_SYSTEM = """Convert an investor's loan search request into filters for a P2P lending marketplace.

Risk tiers: A = very low, B = low, C = medium, D = high, E = very high risk.
- "low risk" / "safe" -> ["A","B"]; "very safe" -> ["A"]; "medium" -> ["C"]; "high risk" / "high return" -> ["D","E"].
- Empty risk_tiers means any tier.
term_* are months ("1 year" = 12). rate_* are annual interest % . amount_* are loan amounts in dollars.
"under 12 months" -> term_max 12; "more than 10%" -> rate_min 10.
purpose_keywords: single lowercase words for the loan purpose (e.g. "business", "education", "medical"), else [].
only_open: true unless the user explicitly asks for fully funded or all loans.
sort_by: pick what the user asked for ("highest interest" -> rate_desc, "safest" -> risk_asc), else best_match.
summary: one short sentence describing the filters, e.g. "Low-risk loans (A-B), up to 12 months, above 10% interest."
understood=false only if the text is not a loan search at all."""


def _clean_number(value, low, high):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number < low or number > high:
        return None
    return number


def normalize_filters(raw):
    """Validate whatever came back so the ORM only ever receives safe values."""
    raw = raw or {}
    filters = {
        "risk_tiers": [t for t in raw.get("risk_tiers") or [] if t in TIERS],
        "term_min": _clean_number(raw.get("term_min"), 0, 600),
        "term_max": _clean_number(raw.get("term_max"), 0, 600),
        "rate_min": _clean_number(raw.get("rate_min"), 0, 100),
        "rate_max": _clean_number(raw.get("rate_max"), 0, 100),
        "amount_min": _clean_number(raw.get("amount_min"), 0, 10_000_000),
        "amount_max": _clean_number(raw.get("amount_max"), 0, 10_000_000),
        "purpose_keywords": [str(k).strip().lower()[:30] for k in raw.get("purpose_keywords") or [] if str(k).strip()][:5],
        "only_open": raw.get("only_open", True) is not False,
        "sort_by": raw.get("sort_by") if raw.get("sort_by") in SORTS else "best_match",
    }
    filters["risk_tiers"] = sorted(set(filters["risk_tiers"]))
    return filters


# --- rule-based fallback (works without an API key) -------------------------

def parse_query_rules(query):
    text = query.lower()
    raw = {"risk_tiers": [], "purpose_keywords": [], "only_open": True, "sort_by": "best_match"}

    if re.search(r"very (low|safe)", text):
        raw["risk_tiers"] = ["A"]
    elif re.search(r"low[- ]risk|safe", text):
        raw["risk_tiers"] = ["A", "B"]
    elif "medium" in text:
        raw["risk_tiers"] = ["C"]
    elif re.search(r"high[- ]risk|risky", text):
        raw["risk_tiers"] = ["D", "E"]

    term = re.search(r"(under|less than|below|max|up to|within)\s*(\d+)\s*(month|year)", text)
    if term:
        raw["term_max"] = float(term.group(2)) * (12 if term.group(3) == "year" else 1)
    term = re.search(r"(over|more than|above|at least|min)\s*(\d+)\s*(month|year)", text)
    if term:
        raw["term_min"] = float(term.group(2)) * (12 if term.group(3) == "year" else 1)

    rate = re.search(r"(more than|above|over|at least|min|>)\s*(\d+(\.\d+)?)\s*%", text)
    if rate:
        raw["rate_min"] = float(rate.group(2))
    rate = re.search(r"(less than|below|under|max|<)\s*(\d+(\.\d+)?)\s*%", text)
    if rate:
        raw["rate_max"] = float(rate.group(2))

    amount = re.search(r"(under|less than|below|max)\s*\$\s*([\d,]+)", text)
    if amount:
        raw["amount_max"] = float(amount.group(2).replace(",", ""))
    amount = re.search(r"(over|more than|above|at least|min)\s*\$\s*([\d,]+)", text)
    if amount:
        raw["amount_min"] = float(amount.group(2).replace(",", ""))

    for word in ["business", "education", "medical", "home", "vehicle", "car", "personal", "emergency", "debt", "wedding", "travel"]:
        if word in text:
            raw["purpose_keywords"].append(word)

    if "highest" in text and ("interest" in text or "rate" in text or "return" in text):
        raw["sort_by"] = "rate_desc"
    elif "safest" in text:
        raw["sort_by"] = "risk_asc"
    return raw


def describe(filters):
    parts = []
    if filters["risk_tiers"]:
        parts.append("tier " + "/".join(filters["risk_tiers"]))
    if filters["term_min"] is not None:
        parts.append(f"at least {filters['term_min']:g} months")
    if filters["term_max"] is not None:
        parts.append(f"up to {filters['term_max']:g} months")
    if filters["rate_min"] is not None:
        parts.append(f"rate ≥ {filters['rate_min']:g}%")
    if filters["rate_max"] is not None:
        parts.append(f"rate ≤ {filters['rate_max']:g}%")
    if filters["amount_min"] is not None:
        parts.append(f"amount ≥ ${filters['amount_min']:,.0f}")
    if filters["amount_max"] is not None:
        parts.append(f"amount ≤ ${filters['amount_max']:,.0f}")
    if filters["purpose_keywords"]:
        parts.append("purpose: " + ", ".join(filters["purpose_keywords"]))
    return ("Loans with " + ", ".join(parts) + ".") if parts else "All open loans."


def interpret_query(query):
    """Return (filters, summary, source)."""
    if ai_service.is_configured():
        try:
            raw = ai_service.ask_json(SEARCH_SYSTEM, query, FILTER_SCHEMA, max_tokens=2000)
            if not raw.get("understood", True):
                return None, "That doesn't look like a loan search. Try: \"low risk loans under 12 months above 10%\".", "ai"
            filters = normalize_filters(raw)
            return filters, (raw.get("summary") or describe(filters))[:200], "ai"
        except AIServiceError as exc:
            logger.warning("AI search failed, using rule parser: %s", exc)
    filters = normalize_filters(parse_query_rules(query))
    return filters, describe(filters), "rules"


SORT_ORDER = {
    "best_match": ["-created_at"],
    "rate_desc": ["-interest_rate"],
    "rate_asc": ["interest_rate"],
    "amount_asc": ["amount"],
    "amount_desc": ["-amount"],
    "term_asc": ["term_months"],
    "newest": ["-created_at"],
    "risk_asc": [F("latest_risk_tier").asc(nulls_last=True), "-interest_rate"],
}


def apply_filters(queryset, filters):
    if filters["only_open"]:
        queryset = queryset.filter(is_fulfill=False, funded_amount__lt=F("amount"))
    if filters["risk_tiers"]:
        queryset = queryset.filter(latest_risk_tier__in=filters["risk_tiers"])
    if filters["term_min"] is not None:
        queryset = queryset.filter(term_months__gte=filters["term_min"])
    if filters["term_max"] is not None:
        queryset = queryset.filter(term_months__lte=filters["term_max"])
    if filters["rate_min"] is not None:
        queryset = queryset.filter(interest_rate__gte=filters["rate_min"])
    if filters["rate_max"] is not None:
        queryset = queryset.filter(interest_rate__lte=filters["rate_max"])
    if filters["amount_min"] is not None:
        queryset = queryset.filter(amount__gte=filters["amount_min"])
    if filters["amount_max"] is not None:
        queryset = queryset.filter(amount__lte=filters["amount_max"])
    if filters["purpose_keywords"]:
        purpose = Q()
        for keyword in filters["purpose_keywords"]:
            purpose |= Q(loan_purpose__icontains=keyword)
        queryset = queryset.filter(purpose)
    return queryset.order_by(*SORT_ORDER[filters["sort_by"]])[:MAX_RESULTS]
