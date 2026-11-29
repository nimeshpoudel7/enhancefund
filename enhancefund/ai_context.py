"""
Facts about a user / borrower / loan, gathered with plain ORM queries.
These dicts are what the AI features are allowed to see (no account numbers, no secrets).
"""
from django.db.models import Count, Q, Sum
from django.utils import timezone

from borrower.models import Borrower, CreditScoreHistory
from investor.models import InvestorBalance
from loans.models import Investment, Loan, LoanRepaymentSchedule, Transaction
from users.models import UserVerification

# checklist holds the LAST completed onboarding step
ONBOARDING_NEXT = {
    "Register": "add your address and complete KYC",
    "KYC": "add your bank account details",
    "BANK_ACCOUNT": "upload your bank statement (borrowers) or start investing (investors)",
    "CREDIT_STATEMENT": "you are fully set up",
}


def _money(value):
    return round(float(value), 2) if value is not None else None


def _day(value):
    return value.date().isoformat() if hasattr(value, "date") else (value.isoformat() if value else None)


def kyc_status(user):
    checklist = user.checklist or []
    verification = (UserVerification.objects.filter(user=user, verification_type="identity")
                    .order_by("-submitted_at").first())
    if verification is not None:
        return verification.verification_status  # pending | verified | failed
    if not checklist or any(step in checklist for step in ("KYC", "BANK_ACCOUNT", "CREDIT_STATEMENT")):
        return "verified"
    return "not_started"


def onboarding(user):
    checklist = user.checklist or []
    last_step = checklist[-1] if checklist else "CREDIT_STATEMENT"
    if user.role == "investor" and last_step == "BANK_ACCOUNT":
        return {"last_completed_step": last_step, "next_step": "you are fully set up"}
    return {"last_completed_step": last_step, "next_step": ONBOARDING_NEXT.get(last_step, "you are fully set up")}


def risk_facts(borrower):
    latest = CreditScoreHistory.objects.filter(borrower=borrower).order_by("-date_recorded").first()
    if latest is None:
        return None
    return {
        "risk_score": latest.risk_score,
        "risk_tier": latest.risk_tier,
        "analysed_on": _day(latest.date_recorded),
        "bank_name": latest.bank_name,
        "verified_monthly_income": latest.verified_monthly_income,
        "declared_monthly_income": latest.declared_monthly_income,
        "income_mismatch_ratio": latest.income_mismatch_ratio,
        "debt_to_income": latest.debt_to_income,
        "nsf_count": latest.nsf_count,
        "gambling_share": latest.gambling_share,
        "balance_buffer_months": latest.balance_buffer_months,
        "risk_factors": [f.get("detail") for f in latest.risk_factors or []],
        "strengths": latest.strengths or [],
        "flags": [f.get("label") for f in latest.flags or []],
        "needs_review": latest.needs_review,
        "explanation": latest.ai_explanation,
    }


def repayment_facts(loan):
    schedules = LoanRepaymentSchedule.objects.filter(loan=loan).order_by("installment_number")
    today = timezone.now()
    paid = schedules.filter(payment_status="paid").count()
    missed = schedules.filter(Q(payment_status="missed") | Q(payment_status="pending", due_date__lt=today)).count()
    upcoming = schedules.filter(payment_status="pending").order_by("installment_number").first()
    return {
        "installments_total": schedules.count(),
        "installments_paid": paid,
        "installments_missed_or_late": missed,
        "next_installment": {
            "number": upcoming.installment_number,
            "amount_due": _money(upcoming.amount_due),
            "due_date": _day(upcoming.due_date) or "set once the loan is fully funded",
        } if upcoming else None,
    }


def loan_facts(loan):
    funded = Investment.objects.filter(loan=loan).aggregate(total=Sum("amount"))["total"] or 0
    return {
        "loan_id": loan.id,
        "amount": _money(loan.amount),
        "amount_borrower_receives": _money(loan.loan_amount),
        "term_months": loan.term_months,
        "interest_rate": _money(loan.interest_rate),
        "total_payable": _money(loan.total_payable),
        "purpose": loan.loan_purpose,
        "status": loan.status,
        "fully_funded": loan.is_fulfill,
        "funded_amount": _money(funded),
        "applied_on": _day(loan.created_at),
        **repayment_facts(loan),
    }


def borrower_facts(borrower):
    user = borrower.user
    previous = Loan.objects.filter(borrower=borrower).aggregate(
        total=Count("id"),
        repaid=Count("id", filter=Q(status="repaid")),
        defaulted=Count("id", filter=Q(status="defaulted")),
    )
    return {
        "employment_status": borrower.employment_status,
        "declared_annual_income": _money(borrower.annual_income),
        "wallet_balance": _money(borrower.account_balance),
        "member_since": _day(user.created_at),
        "kyc_status": kyc_status(user),
        "loan_history": previous,
        "latest_risk_analysis": risk_facts(borrower),
    }


def investor_facts(user):
    balance = InvestorBalance.objects.filter(user=user).first()
    investments = Investment.objects.filter(investor=user)
    totals = investments.aggregate(
        count=Count("id"),
        invested=Sum("amount"),
        open=Count("id", filter=Q(status="Open")),
        returns=Sum("net_return"),
    )
    recent = Transaction.objects.filter(user=user).order_by("-transaction_date")[:5]
    return {
        "wallet_balance": _money(balance.account_balance) if balance else 0.0,
        "investments_count": totals["count"],
        "open_investments": totals["open"],
        "total_invested": _money(totals["invested"]) or 0.0,
        "total_net_return_recorded": _money(totals["returns"]) or 0.0,
        "recent_transactions": [
            {"type": t.transaction_type, "amount": _money(t.amount), "date": _day(t.transaction_date)}
            for t in recent
        ],
    }


def user_context(user):
    context = {
        "first_name": user.first_name,
        "role": user.role,
        "kyc_status": kyc_status(user),
        "onboarding": onboarding(user),
        "today": timezone.now().date().isoformat(),
    }
    if user.role == "borrower":
        borrower = Borrower.objects.filter(user=user).first()
        if borrower is None:
            context["borrower_profile"] = "not created yet"
        else:
            context["borrower_profile"] = borrower_facts(borrower)
            current = Loan.objects.filter(borrower=borrower).order_by("-created_at").first()
            context["current_loan"] = loan_facts(current) if current else None
    elif user.role == "investor":
        context["investor"] = investor_facts(user)
    return context
