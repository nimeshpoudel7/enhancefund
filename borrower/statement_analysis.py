"""
AI bank statement analysis + explainable risk score.

Pipeline:
    PDF -> text (pdfplumber)
        -> transactions   (Claude for any bank; Scotia/RBC regex + keyword labels as fallback)
        -> metrics        (pure Python: verified income, DTI, NSF, gambling, buffer, mismatch)
        -> tamper flags   (balance reconciliation, name vs KYC, PDF editing software)
        -> risk score     (pure Python, fixed weights, every point has a reason)
        -> explanation    (Claude writes 3-4 lines from the computed facts; template fallback)

The model never decides the score. Same statement -> same score.
"""
import io
import logging
import re
from collections import Counter
from datetime import date, datetime

import pdfplumber

from enhancefund import ai_service
from enhancefund.ai_service import AIServiceError

logger = logging.getLogger(__name__)

MAX_STATEMENT_CHARS = 250_000

CATEGORIES = [
    "salary", "government_benefit", "other_income", "transfer_in", "refund",
    "rent", "utilities", "groceries", "dining", "transport", "shopping", "subscription",
    "loan_repayment", "credit_card_payment", "gambling", "nsf_fee", "overdraft_fee",
    "bank_fee", "cash_withdrawal", "transfer_out", "other",
]
INCOME_CATEGORIES = {"salary", "government_benefit", "other_income"}
DEBT_CATEGORIES = {"loan_repayment", "credit_card_payment"}
NON_SPENDING_CATEGORIES = {"transfer_out"}

# PDF producers that indicate a statement was edited after the bank generated it.
EDITING_TOOLS = [
    "photoshop", "illustrator", "pdfescape", "sejda", "ilovepdf", "smallpdf",
    "pdf-xchange editor", "phantompdf", "nitro pro", "canva", "inkscape", "gimp",
    "pdfelement", "pdffiller", "dochub", "microsoft word",
]

TIER_BANDS = [(20, "A"), (40, "B"), (60, "C"), (80, "D"), (100, "E")]
TIER_LABELS = {"A": "Very low risk", "B": "Low risk", "C": "Medium risk", "D": "High risk", "E": "Very high risk"}


class StatementError(Exception):
    """User-facing problem with the uploaded statement."""


# ---------------------------------------------------------------------------
# 1. PDF -> text
# ---------------------------------------------------------------------------

def read_pdf(pdf_bytes):
    try:
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            if not pdf.pages:
                raise StatementError("PDF file has no pages")
            text = "\n".join((page.extract_text() or "") for page in pdf.pages)
            metadata = dict(pdf.metadata or {})
    except StatementError:
        raise
    except Exception as exc:
        raise StatementError("Could not read this PDF file") from exc

    if len(text.strip()) < 50:
        raise StatementError(
            "No text found in this PDF. Please upload the statement downloaded from online banking, not a scan or photo."
        )
    if len(text) > MAX_STATEMENT_CHARS:
        raise StatementError("Statement is too long. Please upload up to 3 months at a time.")
    return text, metadata


# ---------------------------------------------------------------------------
# 2a. Transactions via Claude (any bank)
# ---------------------------------------------------------------------------

_num = {"type": "number"}
_str = {"type": "string"}

EXTRACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "is_bank_statement": {"type": "boolean"},
        "bank_name": ai_service.nullable(_str),
        "account_type": {"type": "string", "enum": ["chequing", "savings", "credit_card", "other"]},
        "account_holder_name": ai_service.nullable(_str),
        "currency": ai_service.nullable(_str),
        "statement_start_date": ai_service.nullable(_str),
        "statement_end_date": ai_service.nullable(_str),
        "opening_balance": ai_service.nullable(_num),
        "closing_balance": ai_service.nullable(_num),
        "transactions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "date": _str,
                    "description": _str,
                    "amount": _num,
                    "category": {"type": "string", "enum": CATEGORIES},
                },
                "required": ["date", "description", "amount", "category"],
                "additionalProperties": False,
            },
        },
    },
    "required": [
        "is_bank_statement", "bank_name", "account_type", "account_holder_name", "currency",
        "statement_start_date", "statement_end_date", "opening_balance", "closing_balance", "transactions",
    ],
    "additionalProperties": False,
}

EXTRACTION_SYSTEM = """You extract data from bank statement text for a lending platform.

Rules:
- Set is_bank_statement=false (and return no transactions) if the text is not a bank or credit card statement.
- Return EVERY transaction row. Skip running-balance-only rows, headers and totals.
- amount is from the account holder's point of view: money IN is positive, money OUT is negative.
  On credit card statements a purchase is negative and a payment to the card is positive.
- Dates as YYYY-MM-DD. If the year is not printed, infer it from the statement period.
- description: the merchant/payee text, max 60 characters.
- category, choose the closest:
  salary (payroll / employer deposits), government_benefit (CRA, EI, CPP, child benefit),
  other_income (clear business or freelance income), transfer_in (e-transfers or transfers received, unclear source),
  refund, rent, utilities (hydro, gas, phone, internet), groceries, dining, transport, shopping, subscription,
  loan_repayment (payments to lenders or loan companies), credit_card_payment (paying a credit card from this account),
  gambling (casino, betting, lottery, poker sites), nsf_fee (NSF / returned item / bounced payment fee),
  overdraft_fee, bank_fee, cash_withdrawal, transfer_out, other.
- opening_balance / closing_balance exactly as printed, null if not shown.
- Never invent rows or numbers."""


def extract_with_ai(text):
    data = ai_service.ask_json(
        EXTRACTION_SYSTEM,
        "Bank statement text:\n\n" + ai_service.redact(text),
        EXTRACTION_SCHEMA,
        max_tokens=48000,
    )
    if not data.get("is_bank_statement"):
        raise StatementError("This file does not look like a bank statement")

    transactions = []
    for row in data.get("transactions", []):
        parsed = _parse_date(row.get("date"))
        try:
            amount = float(row.get("amount"))
        except (TypeError, ValueError):
            continue
        if parsed is None:
            continue
        category = row.get("category") if row.get("category") in CATEGORIES else "other"
        transactions.append({
            "date": parsed,
            "description": (row.get("description") or "")[:80],
            "amount": amount,
            "category": category,
        })

    return {
        "source": "ai",
        "bank_name": data.get("bank_name"),
        "account_type": data.get("account_type") or "other",
        "account_holder_name": data.get("account_holder_name"),
        "currency": data.get("currency"),
        "start_date": _parse_date(data.get("statement_start_date")),
        "end_date": _parse_date(data.get("statement_end_date")),
        "opening_balance": data.get("opening_balance"),
        "closing_balance": data.get("closing_balance"),
        "transactions": transactions,
    }


# ---------------------------------------------------------------------------
# 2b. Fallback: existing Scotia / RBC regex + keyword labels (no API key needed)
# ---------------------------------------------------------------------------

KEYWORD_RULES = [
    ("nsf_fee", ["nsf", "non-sufficient", "non sufficient", "returned item", "insufficient funds"]),
    ("overdraft_fee", ["overdraft", "od fee", "od interest"]),
    ("gambling", ["casino", "bet365", "betway", "draftkings", "fanduel", "pokerstars", "olg", "lotto", "lottery", "playnow", "sportsbook"]),
    ("salary", ["payroll", "salary", "direct dep", "pay deposit", "employer"]),
    ("government_benefit", ["cra ", "canada child", "gst credit", "ei canada", "cpp ", "service canada"]),
    ("loan_repayment", ["loan", "lending", "fairstone", "easyfinancial", "mogo", "spring financial", "borrowell"]),
    ("rent", ["rent", "property mgmt", "landlord"]),
    ("utilities", ["hydro", "enbridge", "rogers", "bell canada", "telus", "fido", "koodo", "freedom mobile", "internet"]),
    ("groceries", ["walmart", "loblaws", "no frills", "metro", "sobeys", "food basics", "costco", "freshco", "superstore"]),
    ("dining", ["restaurant", "tim hortons", "mcdonald", "starbucks", "uber eats", "doordash", "skipthedishes", "pizza"]),
    ("transport", ["uber", "lyft", "presto", "petro", "shell", "esso", "pioneer", "parking", "transit"]),
    ("subscription", ["netflix", "spotify", "prime", "apple.com", "disney", "youtube"]),
    ("cash_withdrawal", ["atm", "cash withdrawal", "abm"]),
    ("bank_fee", ["service charge", "monthly fee", "account fee", "annual fee", "interest charge"]),
    ("credit_card_payment", ["payment - thank you", "payment thank you", "visa payment", "mastercard payment"]),
    ("shopping", ["amazon", "best buy", "canadian tire", "winners", "ikea", "shoppers"]),
]


def categorize_by_keywords(description, amount):
    text = (description or "").lower()
    for category, words in KEYWORD_RULES:
        if any(word in text for word in words):
            if category in INCOME_CATEGORIES and amount < 0:
                continue
            return category
    if "transfer" in text or "e-tfr" in text or "etransfer" in text:
        return "transfer_in" if amount > 0 else "transfer_out"
    # Unknown deposits are NOT counted as verified income.
    return "transfer_in" if amount > 0 else "other"


def extract_with_regex(text):
    from borrower.credit_utils import parse_rbc_statement, parse_scotia_statement

    if "scotia" in text.lower():
        df, bank = parse_scotia_statement(text), "Scotiabank"
    elif "RBC" in text:
        df, bank = parse_rbc_statement(text), "RBC"
    else:
        raise StatementError(
            "This bank is not supported yet without AI. Ask the admin to set ANTHROPIC_API_KEY to support every bank."
        )
    if df is None or df.empty:
        raise StatementError("No transactions found in this statement")

    transactions = []
    for _, row in df.iterrows():
        txn_date = row["transaction_date"]
        txn_date = txn_date.date() if hasattr(txn_date, "date") else txn_date
        # Scotia/RBC credit card statements print purchases as positive and payments as "-".
        # Normalise to the account holder's view: money out is negative.
        amount = -float(row["amount"])
        transactions.append({
            "date": txn_date,
            "description": str(row["description"])[:80],
            "amount": amount,
            "category": categorize_by_keywords(row["description"], amount),
        })

    return {
        "source": "regex",
        "bank_name": bank,
        "account_type": "credit_card",
        "account_holder_name": None,
        "currency": "CAD",
        "start_date": None,
        "end_date": None,
        "opening_balance": None,
        "closing_balance": None,
        "transactions": transactions,
    }


def extract_statement(text):
    if ai_service.is_configured():
        try:
            return extract_with_ai(text)
        except StatementError:
            raise
        except AIServiceError as exc:
            logger.warning("AI extraction failed, trying regex fallback: %s", exc)
            try:
                return extract_with_regex(text)
            except StatementError:
                raise StatementError(f"Could not analyse statement: {exc}")
    return extract_with_regex(text)


# ---------------------------------------------------------------------------
# 3. Metrics (pure Python)
# ---------------------------------------------------------------------------

def _parse_date(value):
    if not value:
        return None
    if isinstance(value, date):
        return value
    try:
        return datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _payee_key(description):
    words = re.sub(r"[^a-z ]", " ", (description or "").lower()).split()
    return " ".join(words[:2]) or "unknown"


def compute_metrics(statement, declared_annual_income=None):
    txns = statement["transactions"]
    if len(txns) == 0:
        raise StatementError("No transactions found in this statement")

    dates = [t["date"] for t in txns]
    start = statement.get("start_date") or min(dates)
    end = statement.get("end_date") or max(dates)
    if end < start:
        start, end = end, start
    days = (end - start).days + 1
    months = max(days / 30.44, 1.0)

    def total(predicate):
        return sum(t["amount"] for t in txns if predicate(t))

    income_total = total(lambda t: t["amount"] > 0 and t["category"] in INCOME_CATEGORIES)
    salary_total = total(lambda t: t["amount"] > 0 and t["category"] == "salary")
    spending_total = -total(lambda t: t["amount"] < 0 and t["category"] not in NON_SPENDING_CATEGORIES)
    debt_total = -total(lambda t: t["amount"] < 0 and t["category"] in DEBT_CATEGORIES)
    gambling_total = -total(lambda t: t["amount"] < 0 and t["category"] == "gambling")

    counts = Counter(t["category"] for t in txns)

    covered_months = set()
    cursor = date(start.year, start.month, 1)
    while cursor <= end:
        covered_months.add((cursor.year, cursor.month))
        cursor = date(cursor.year + (cursor.month == 12), cursor.month % 12 + 1, 1)
    income_months = {(t["date"].year, t["date"].month) for t in txns
                     if t["amount"] > 0 and t["category"] in INCOME_CATEGORIES}
    income_regularity = len(income_months & covered_months) / len(covered_months) if covered_months else 0.0

    monthly_income = income_total / months
    monthly_spending = spending_total / months
    monthly_debt = debt_total / months

    lenders = sorted({_payee_key(t["description"]) for t in txns
                      if t["category"] == "loan_repayment" and t["amount"] < 0})

    closing = statement.get("closing_balance")
    if closing is not None and statement.get("account_type") == "credit_card":
        closing = None  # credit card balance is debt, not a cash buffer
    buffer_months = None
    if closing is not None and monthly_spending > 0:
        buffer_months = closing / monthly_spending

    declared_monthly = None
    income_mismatch = None
    if declared_annual_income:
        declared_monthly = float(declared_annual_income) / 12
        if declared_monthly > 0:
            income_mismatch = (declared_monthly - monthly_income) / declared_monthly

    amounts = [abs(t["amount"]) for t in txns]

    return {
        "start_date": start,
        "end_date": end,
        "months_covered": round(months, 2),
        "transaction_count": len(txns),
        "verified_monthly_income": round(monthly_income, 2),
        "salary_monthly": round(salary_total / months, 2),
        "declared_monthly_income": round(declared_monthly, 2) if declared_monthly is not None else None,
        "income_mismatch_ratio": round(income_mismatch, 3) if income_mismatch is not None else None,
        "income_regularity": round(income_regularity, 3),
        "monthly_spending": round(monthly_spending, 2),
        "monthly_debt_payments": round(monthly_debt, 2),
        "debt_to_income": round(monthly_debt / monthly_income, 3) if monthly_income > 0 else None,
        "nsf_count": counts.get("nsf_fee", 0),
        "overdraft_count": counts.get("overdraft_fee", 0),
        "gambling_share": round(gambling_total / spending_total, 3) if spending_total > 0 else 0.0,
        "gambling_monthly": round(gambling_total / months, 2),
        "existing_lenders": lenders,
        "closing_balance": closing,
        "balance_buffer_months": round(buffer_months, 2) if buffer_months is not None else None,
        "average_transaction": round(sum(amounts) / len(amounts), 2),
        # Legacy fields kept for the existing UI:
        "payment_consistency": round(income_regularity, 3),
        "credit_utilization": round(min(monthly_spending / monthly_income, 1.0), 3) if monthly_income > 0 else 1.0,
        "spending_by_category": _spending_by_category(txns),
    }


def _spending_by_category(txns):
    totals = Counter()
    for t in txns:
        if t["amount"] < 0:
            totals[t["category"]] += -t["amount"]
    return {category: round(value, 2) for category, value in totals.most_common()}


# ---------------------------------------------------------------------------
# 4. Tamper / fraud flags
# ---------------------------------------------------------------------------

def _name_tokens(value):
    return {w for w in re.sub(r"[^a-z ]", " ", (value or "").lower()).split() if len(w) > 1}


def detect_flags(statement, pdf_metadata=None, user=None):
    flags = []

    opening, closing = statement.get("opening_balance"), statement.get("closing_balance")
    if (opening is not None and closing is not None
            and statement.get("account_type") in ("chequing", "savings")):
        expected = float(opening) + sum(t["amount"] for t in statement["transactions"])
        tolerance = max(1.0, abs(float(closing)) * 0.01)
        if abs(expected - float(closing)) > tolerance:
            flags.append({
                "code": "balance_mismatch",
                "label": "Balances don't add up",
                "detail": f"Opening ${float(opening):,.2f} + transactions = ${expected:,.2f}, "
                          f"but the statement shows closing ${float(closing):,.2f}.",
            })

    holder = statement.get("account_holder_name")
    if user is not None and holder:
        kyc_tokens = _name_tokens(f"{user.first_name or ''} {user.last_name or ''}")
        holder_tokens = _name_tokens(holder)
        if kyc_tokens and holder_tokens and not (kyc_tokens & holder_tokens):
            flags.append({
                "code": "name_mismatch",
                "label": "Name doesn't match KYC",
                "detail": "The account holder name on the statement does not match the verified KYC name.",
            })

    producer = " ".join(str((pdf_metadata or {}).get(key, "")) for key in ("Producer", "Creator")).lower()
    tool = next((t for t in EDITING_TOOLS if t in producer), None)
    if tool:
        flags.append({
            "code": "edited_pdf",
            "label": "PDF created with editing software",
            "detail": f"The file was produced by '{tool}', not by a bank system.",
        })

    if len(statement["transactions"]) < 5:
        flags.append({
            "code": "too_few_transactions",
            "label": "Very few transactions",
            "detail": "Less than 5 transactions found; the statement may be incomplete.",
        })
    return flags


# ---------------------------------------------------------------------------
# 5. Explainable risk score (higher = riskier, 0-100)
# ---------------------------------------------------------------------------

FLAG_POINTS = {"balance_mismatch": 10, "name_mismatch": 10, "edited_pdf": 10, "too_few_transactions": 5}


def tier_for(score):
    for limit, tier in TIER_BANDS:
        if score <= limit:
            return tier
    return "E"


def score_risk(metrics, flags):
    factors, strengths = [], []

    def add(code, label, points, detail):
        factors.append({"code": code, "label": label, "points": points, "detail": detail})

    income = metrics["verified_monthly_income"]
    if income <= 0:
        add("no_income", "No verified income", 30, "No salary or other regular income deposits were found.")
    else:
        if metrics["income_regularity"] < 0.67:
            add("irregular_income", "Irregular income", 10,
                f"Income arrived in only {metrics['income_regularity']:.0%} of the months covered.")
        else:
            strengths.append(f"Regular income of about ${income:,.0f}/month")

    dti = metrics["debt_to_income"]
    if dti is not None:
        if dti > 0.5:
            add("high_dti", "Very high debt-to-income", 25, f"{dti:.0%} of income already goes to debt payments.")
        elif dti > 0.36:
            add("high_dti", "High debt-to-income", 15, f"{dti:.0%} of income already goes to debt payments.")
        elif dti > 0.2:
            add("moderate_dti", "Moderate debt-to-income", 5, f"{dti:.0%} of income goes to debt payments.")
        else:
            strengths.append(f"Low debt load ({dti:.0%} of income)")

    if metrics["nsf_count"]:
        add("nsf", "Bounced payments (NSF)", min(metrics["nsf_count"] * 5, 20),
            f"{metrics['nsf_count']} NSF / returned payment fee(s).")
    if metrics["overdraft_count"]:
        add("overdraft", "Overdraft usage", min(metrics["overdraft_count"] * 3, 9),
            f"{metrics['overdraft_count']} overdraft fee(s).")
    if not metrics["nsf_count"] and not metrics["overdraft_count"]:
        strengths.append("No bounced payments or overdraft fees")

    gambling = metrics["gambling_share"]
    if gambling > 0.10:
        add("gambling", "Heavy gambling spending", 15, f"{gambling:.0%} of spending is gambling.")
    elif gambling > 0.03:
        add("gambling", "Some gambling spending", 7, f"{gambling:.0%} of spending is gambling.")

    buffer = metrics["balance_buffer_months"]
    if buffer is not None:
        if buffer < 0.5:
            add("low_buffer", "Very low savings buffer", 10, f"Balance covers only {max(buffer, 0):.1f} months of spending.")
        elif buffer < 1:
            add("low_buffer", "Low savings buffer", 5, f"Balance covers {buffer:.1f} months of spending.")
        elif buffer >= 3:
            strengths.append(f"Savings cover {buffer:.1f} months of spending")

    if income > 0 and metrics["monthly_spending"] > income * 1.05:
        add("negative_cash_flow", "Spending exceeds income", 5,
            f"Spends ${metrics['monthly_spending']:,.0f}/month vs income ${income:,.0f}/month.")

    mismatch = metrics["income_mismatch_ratio"]
    if mismatch is not None and income > 0:
        if mismatch > 0.30:
            add("income_mismatch", "Declared income not supported", 15,
                f"Declared ${metrics['declared_monthly_income']:,.0f}/month but the statement shows ${income:,.0f}/month.")
        elif mismatch > 0.15:
            add("income_mismatch", "Declared income slightly high", 7,
                f"Declared ${metrics['declared_monthly_income']:,.0f}/month vs verified ${income:,.0f}/month.")
        elif mismatch <= 0.15:
            strengths.append("Declared income matches the statement")

    if len(metrics["existing_lenders"]) >= 2:
        add("multiple_lenders", "Repaying several lenders", 5,
            f"Payments to {len(metrics['existing_lenders'])} different lenders.")

    for flag in flags:
        add(flag["code"], flag["label"], FLAG_POINTS.get(flag["code"], 5), flag["detail"])

    score = min(sum(f["points"] for f in factors), 100)
    factors.sort(key=lambda f: -f["points"])
    return score, tier_for(score), factors, strengths


# ---------------------------------------------------------------------------
# 6. Investor explanation
# ---------------------------------------------------------------------------

EXPLAIN_SYSTEM = """You write short, factual risk notes for investors on a peer-to-peer lending platform.
Write 3-4 short sentences (max 70 words) in plain English using ONLY the facts provided.
Mention the most important strengths and risks with their numbers. No advice, no names, no score maths, no markdown."""


def template_explanation(metrics, score, tier, factors, strengths):
    parts = [f"Tier {tier} ({TIER_LABELS[tier].lower()}), risk score {score}/100."]
    if strengths:
        parts.append(strengths[0] + ".")
    for factor in factors[:2]:
        parts.append(factor["detail"])
    return " ".join(parts)


def explain(metrics, score, tier, factors, strengths):
    if not ai_service.is_configured():
        return template_explanation(metrics, score, tier, factors, strengths)
    facts = {
        "risk_tier": f"{tier} - {TIER_LABELS[tier]}",
        "months_covered": metrics["months_covered"],
        "verified_monthly_income": metrics["verified_monthly_income"],
        "declared_monthly_income": metrics["declared_monthly_income"],
        "income_regularity": metrics["income_regularity"],
        "debt_to_income": metrics["debt_to_income"],
        "monthly_debt_payments": metrics["monthly_debt_payments"],
        "nsf_count": metrics["nsf_count"],
        "gambling_share_of_spending": metrics["gambling_share"],
        "balance_buffer_months": metrics["balance_buffer_months"],
        "existing_lender_count": len(metrics["existing_lenders"]),
        "risk_factors": [f["detail"] for f in factors],
        "strengths": strengths,
    }
    try:
        return ai_service.ask_text(EXPLAIN_SYSTEM, f"Facts (JSON): {facts}", max_tokens=600)
    except AIServiceError as exc:
        logger.warning("AI explanation failed, using template: %s", exc)
        return template_explanation(metrics, score, tier, factors, strengths)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def analyze_statement(pdf_bytes, declared_annual_income=None, user=None):
    text, metadata = read_pdf(pdf_bytes)
    statement = extract_statement(text)
    metrics = compute_metrics(statement, declared_annual_income)
    flags = detect_flags(statement, metadata, user)
    score, tier, factors, strengths = score_risk(metrics, flags)
    explanation = explain(metrics, score, tier, factors, strengths)

    return {
        "statement": statement,
        "metrics": metrics,
        "flags": flags,
        "risk_score": score,
        "risk_tier": tier,
        "risk_label": TIER_LABELS[tier],
        "risk_factors": factors,
        "strengths": strengths,
        "ai_explanation": explanation,
        "needs_review": bool(flags) or tier == "E",
    }
