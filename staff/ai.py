"""
Staff AI tools.

1. Loan summary: facts (ORM) -> Claude writes one paragraph + suggested decision. A human decides.
2. Analytics in plain English: Claude picks ONE pre-defined report + period + filters,
   Django runs that report. No generated SQL, ever.
"""
import json
import logging
from datetime import timedelta

from django.db.models import Avg, Count, Q, Sum
from django.utils import timezone

from borrower.models import CreditScoreHistory
from enhancefund import ai_service
from enhancefund.ai_context import borrower_facts, loan_facts
from enhancefund.ai_service import AIServiceError
from loans.models import EMIPayment, Investment, Loan, LoanRepaymentSchedule, Transaction
from users.models import User

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 1. Loan application summary
# ---------------------------------------------------------------------------

SUMMARY_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "recommendation": {"type": "string", "enum": ["approve", "review", "reject"]},
        "key_points": {"type": "array", "items": {"type": "string"}},
        "concerns": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["summary", "recommendation", "key_points", "concerns"],
    "additionalProperties": False,
}

SUMMARY_SYSTEM = """You help loan officers at a P2P lending platform review applications.
Using ONLY the JSON facts, write:
- summary: one paragraph (60-100 words) covering borrower, KYC, income (declared vs verified), risk tier, loan purpose, repayment record and any flags.
- recommendation: approve (low risk, verified, no flags), review (anything uncertain or flagged), reject (very high risk or strong fraud signs).
- key_points: 3-5 short facts with numbers. concerns: short list, [] if none.
Be factual and neutral. Never invent data. The officer makes the final decision."""


def guard_recommendation(recommendation, facts):
    """Business rules the AI cannot override."""
    risk = (facts["borrower"].get("latest_risk_analysis") or {})
    if facts["borrower"].get("kyc_status") != "verified" and recommendation == "approve":
        return "review"
    if (risk.get("flags") or risk.get("needs_review")) and recommendation == "approve":
        return "review"
    if not risk and recommendation == "approve":
        return "review"
    return recommendation


def template_summary(facts):
    borrower, loan = facts["borrower"], facts["loan"]
    risk = borrower.get("latest_risk_analysis") or {}
    tier = risk.get("risk_tier") or "unrated"
    concerns = list(risk.get("flags") or []) + list(risk.get("risk_factors") or [])[:3]
    if borrower.get("kyc_status") != "verified":
        concerns.insert(0, f"KYC status is {borrower.get('kyc_status')}")
    summary = (
        f"{facts['name']} ({borrower.get('employment_status')}) requests ${loan['amount']:,.0f} over "
        f"{loan['term_months']} months at {loan['interest_rate']}% for '{loan['purpose']}'. "
        f"KYC: {borrower.get('kyc_status')}. Declared income ${borrower.get('declared_annual_income') or 0:,.0f}/year"
        + (f", verified ${risk['verified_monthly_income']:,.0f}/month" if risk.get("verified_monthly_income") is not None else "")
        + f". Risk tier {tier}" + (f" (score {risk['risk_score']})" if risk.get("risk_score") is not None else "") + "."
    )
    if tier in ("A", "B") and not concerns:
        recommendation = "approve"
    elif tier == "E":
        recommendation = "reject"
    else:
        recommendation = "review"
    return {
        "summary": summary,
        "recommendation": recommendation,
        "key_points": list(risk.get("strengths") or [])[:4],
        "concerns": concerns[:5],
    }


def summarize_loan(loan):
    borrower = loan.borrower
    user = borrower.user
    facts = {
        "name": f"{user.first_name or ''} {user.last_name or ''}".strip() or user.email,
        "borrower": borrower_facts(borrower),
        "loan": loan_facts(loan),
    }
    source = "rules"
    result = None
    if ai_service.is_configured():
        try:
            result = ai_service.ask_json(SUMMARY_SYSTEM, f"Facts: {json.dumps(facts, default=str)}",
                                         SUMMARY_SCHEMA, max_tokens=2500)
            source = "ai"
        except AIServiceError as exc:
            logger.warning("AI loan summary failed, using template: %s", exc)
    if result is None:
        result = template_summary(facts)
    result["recommendation"] = guard_recommendation(result["recommendation"], facts)
    result["source"] = source
    result["facts"] = facts
    return result


# ---------------------------------------------------------------------------
# 2. Analytics in plain English
# ---------------------------------------------------------------------------

PERIODS = ["today", "yesterday", "this_week", "last_7_days", "this_month", "last_month",
           "last_30_days", "this_year", "all_time"]
PERIOD_LABELS = {p: p.replace("_", " ") for p in PERIODS}
LOAN_STATUSES = ["pending", "processing", "approved", "repaid", "defaulted"]
ROLES = ["borrower", "investor", "staff"]


def period_range(period):
    now = timezone.now()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "today":
        return today, None
    if period == "yesterday":
        return today - timedelta(days=1), today
    if period == "this_week":
        return today - timedelta(days=today.weekday()), None
    if period == "last_7_days":
        return now - timedelta(days=7), None
    if period == "this_month":
        return today.replace(day=1), None
    if period == "last_month":
        first_this = today.replace(day=1)
        first_last = (first_this - timedelta(days=1)).replace(day=1)
        return first_last, first_this
    if period == "last_30_days":
        return now - timedelta(days=30), None
    if period == "this_year":
        return today.replace(month=1, day=1), None
    return None, None


def in_period(queryset, field, period):
    start, end = period_range(period)
    if start is not None:
        queryset = queryset.filter(**{f"{field}__gte": start})
    if end is not None:
        queryset = queryset.filter(**{f"{field}__lt": end})
    return queryset


def _num(value):
    return round(float(value or 0), 2)


def _loans(period, status=None, **_):
    qs = in_period(Loan.objects.all(), "created_at", period)
    return qs.filter(status=status) if status else qs


def r_loan_count(period, status=None, **_):
    return {"value": _loans(period, status).count(), "unit": "loans"}


def r_loan_volume(period, status=None, **_):
    return {"value": _num(_loans(period, status).aggregate(v=Sum("amount"))["v"]), "unit": "$"}


def r_average_interest_rate(period, status=None, **_):
    return {"value": _num(_loans(period, status).aggregate(v=Avg("interest_rate"))["v"]), "unit": "%"}


def r_loans_by_status(period, **_):
    rows = (_loans(period).values("status").annotate(count=Count("id"), amount=Sum("amount")).order_by("-count"))
    return {"rows": [{"status": r["status"], "count": r["count"], "amount": _num(r["amount"])} for r in rows]}


def _late_qs(period):
    now = timezone.now()
    qs = LoanRepaymentSchedule.objects.filter(
        Q(payment_status="missed") | Q(payment_status="pending", due_date__lt=now))
    return in_period(qs, "due_date", period)


def r_late_installments(period, **_):
    agg = _late_qs(period).aggregate(count=Count("id"), amount=Sum("amount_due"),
                                     loans=Count("loan", distinct=True))
    return {"value": agg["count"], "unit": "late instalments",
            "extra": {"loans_affected": agg["loans"], "amount_overdue": _num(agg["amount"])}}


def r_late_loans_list(period, **_):
    rows = (_late_qs(period).values("loan_id", "loan__borrower__user__email")
            .annotate(late=Count("id"), overdue=Sum("amount_due")).order_by("-late")[:20])
    return {"rows": [{"loan_id": r["loan_id"], "borrower": r["loan__borrower__user__email"],
                      "late_instalments": r["late"], "amount_overdue": _num(r["overdue"])} for r in rows]}


def r_total_invested(period, **_):
    qs = in_period(Investment.objects.all(), "created_at", period)
    return {"value": _num(qs.aggregate(v=Sum("amount"))["v"]), "unit": "$",
            "extra": {"investments": qs.count()}}


def r_top_investors(period, **_):
    rows = (in_period(Investment.objects.all(), "created_at", period)
            .values("investor__email").annotate(total=Sum("amount"), count=Count("id")).order_by("-total")[:10])
    return {"rows": [{"investor": r["investor__email"], "invested": _num(r["total"]), "investments": r["count"]}
                     for r in rows]}


def _txn_total(kind, period):
    qs = in_period(Transaction.objects.filter(transaction_type=kind), "transaction_date", period)
    return {"value": _num(qs.aggregate(v=Sum("amount"))["v"]), "unit": "$", "extra": {"transactions": qs.count()}}


def r_deposits_total(period, **_):
    return _txn_total("deposit", period)


def r_withdrawals_total(period, **_):
    return _txn_total("withdrawal", period)


def r_emi_collected(period, **_):
    qs = in_period(EMIPayment.objects.filter(status="completed"), "payment_date", period)
    return {"value": _num(qs.aggregate(v=Sum("amount"))["v"]), "unit": "$", "extra": {"payments": qs.count()}}


def r_new_users(period, role=None, **_):
    qs = in_period(User.objects.all(), "created_at", period)
    if role:
        qs = qs.filter(role=role)
    return {"value": qs.count(), "unit": "users"}


def r_risk_tier_distribution(period, **_):
    rows = (in_period(CreditScoreHistory.objects.exclude(risk_tier__isnull=True), "date_recorded", period)
            .values("risk_tier").annotate(count=Count("id"), avg_score=Avg("risk_score")).order_by("risk_tier"))
    return {"rows": [{"tier": r["risk_tier"], "statements": r["count"], "avg_score": _num(r["avg_score"])}
                     for r in rows]}


def r_flagged_statements(period, **_):
    qs = in_period(CreditScoreHistory.objects.filter(needs_review=True), "date_recorded", period)
    rows = qs.select_related("borrower__user").order_by("-date_recorded")[:20]
    return {"value": qs.count(), "unit": "statements",
            "rows": [{"borrower": h.borrower.user.email if h.borrower else None, "tier": h.risk_tier,
                      "flags": ", ".join(f.get("label", "") for f in h.flags or []) or "tier E",
                      "date": h.date_recorded.date().isoformat()} for h in rows]}


REPORTS = {
    "loan_count": ("Number of loans", "count of loans created, optional status filter", r_loan_count),
    "loan_volume": ("Total loan amount", "sum of loan amounts, optional status filter", r_loan_volume),
    "average_interest_rate": ("Average interest rate", "average loan interest rate", r_average_interest_rate),
    "loans_by_status": ("Loans by status", "table of loan counts and amounts per status", r_loans_by_status),
    "late_installments": ("Late instalments", "EMIs missed or past due (count, overdue amount)", r_late_installments),
    "late_loans_list": ("Loans with late payments", "table of loans that have late EMIs", r_late_loans_list),
    "total_invested": ("Total invested", "sum invested by investors", r_total_invested),
    "top_investors": ("Top investors", "table of investors by amount invested", r_top_investors),
    "deposits_total": ("Wallet deposits", "money added to wallets", r_deposits_total),
    "withdrawals_total": ("Withdrawals", "money withdrawn from wallets", r_withdrawals_total),
    "emi_collected": ("EMI collected", "completed EMI payments from borrowers", r_emi_collected),
    "new_users": ("New users", "users who signed up, optional role filter", r_new_users),
    "risk_tier_distribution": ("Risk tier distribution", "statements analysed per risk tier A-E", r_risk_tier_distribution),
    "flagged_statements": ("Flagged statements", "bank statements needing manual review (tamper flags or tier E)", r_flagged_statements),
}

ANALYTICS_SCHEMA = {
    "type": "object",
    "properties": {
        "report": {"type": "string", "enum": list(REPORTS) + ["unsupported"]},
        "period": {"type": "string", "enum": PERIODS},
        "status": ai_service.nullable({"type": "string", "enum": LOAN_STATUSES}),
        "role": ai_service.nullable({"type": "string", "enum": ROLES}),
    },
    "required": ["report", "period", "status", "role"],
    "additionalProperties": False,
}


def analytics_system():
    catalog = "\n".join(f"- {key}: {desc}" for key, (_, desc, _) in REPORTS.items())
    return f"""Map a staff member's analytics question to ONE report from this catalog:
{catalog}

period: the time window asked for; default all_time when none is mentioned ("this week" -> this_week).
status: only for loan reports when the question names a loan status ("defaulted loans" -> defaulted), else null.
role: only for new_users when borrowers/investors are named, else null.
"late" / "missed" / "overdue" payments -> late_installments (or late_loans_list if they want a list of loans).
Use "unsupported" if no report fits."""


ANALYTICS_RULES = [
    ("late_loans_list", ["which loans", "list of late", "who is late", "late loans"]),
    ("late_installments", ["late", "missed", "overdue"]),
    ("flagged_statements", ["flag", "tamper", "suspicious", "review"]),
    ("risk_tier_distribution", ["tier", "risk distribution"]),
    ("top_investors", ["top investor", "biggest investor"]),
    ("total_invested", ["invested", "investment"]),
    ("withdrawals_total", ["withdraw"]),
    ("deposits_total", ["deposit", "add fund", "added"]),
    ("emi_collected", ["emi collected", "repayment collected", "collected"]),
    ("new_users", ["new user", "sign up", "signup", "registered", "new borrower", "new investor"]),
    ("average_interest_rate", ["interest rate", "average rate"]),
    ("loans_by_status", ["by status", "breakdown"]),
    ("loan_volume", ["loan amount", "volume", "how much lent", "total loan"]),
    ("loan_count", ["how many loans", "number of loans", "loans"]),
]


def parse_question_rules(question):
    text = question.lower()
    report = next((key for key, words in ANALYTICS_RULES if any(w in text for w in words)), "unsupported")
    period = "all_time"
    for candidate in sorted(PERIODS, key=len, reverse=True):
        if candidate.replace("_", " ") in text:
            period = candidate
            break
    status = next((s for s in LOAN_STATUSES if s in text), None)
    role = "borrower" if "borrower" in text else "investor" if "investor" in text else None
    return {"report": report, "period": period, "status": status, "role": role}


def interpret_question(question):
    if ai_service.is_configured():
        try:
            return ai_service.ask_json(analytics_system(), question, ANALYTICS_SCHEMA, max_tokens=1000), "ai"
        except AIServiceError as exc:
            logger.warning("AI analytics routing failed, using rules: %s", exc)
    return parse_question_rules(question), "rules"


def format_answer(title, period, result):
    label = PERIOD_LABELS[period]
    if "value" in result:
        unit = result.get("unit")
        value = result["value"]
        shown = f"${value:,.2f}" if unit == "$" else f"{value}%" if unit == "%" else f"{value:,} {unit}"
        text = f"{title} ({label}): {shown}."
        extra = result.get("extra") or {}
        if extra:
            text += " " + ", ".join(f"{k.replace('_', ' ')}: {v:,}" if isinstance(v, int) else
                                    f"{k.replace('_', ' ')}: ${v:,.2f}" for k, v in extra.items()) + "."
        return text
    return f"{title} ({label}): {len(result.get('rows', []))} row(s)."


def run_analytics(question):
    plan, source = interpret_question(question)
    report = plan.get("report")
    if report not in REPORTS:
        return {
            "supported": False,
            "answer": "I can't answer that yet. Try asking about loans, late payments, investments, deposits, "
                      "withdrawals, EMI collected, new users, risk tiers or flagged statements.",
            "available_reports": [title for title, _, _ in REPORTS.values()],
            "source": source,
        }
    period = plan.get("period") if plan.get("period") in PERIODS else "all_time"
    status = plan.get("status") if plan.get("status") in LOAN_STATUSES else None
    role = plan.get("role") if plan.get("role") in ROLES else None

    title, _, func = REPORTS[report]
    if status:
        title = f"{title} - {status}"
    if role and report == "new_users":
        title = f"New {role}s"
    result = func(period, status=status, role=role)
    return {
        "supported": True,
        "report": report,
        "title": title,
        "period": period,
        "filters": {"status": status, "role": role},
        "answer": format_answer(title, period, result),
        "result": result,
        "source": source,
    }
