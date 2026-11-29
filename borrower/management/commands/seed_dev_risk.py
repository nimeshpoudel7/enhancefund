"""
DEV ONLY: give old / missing credit records a random but realistic AI risk analysis,
so the new UI (tiers, AI notes, staff portal) can be tested without real statements.

    python manage.py seed_dev_risk            # fill records with no tier + borrowers with no record
    python manage.py seed_dev_risk --undo     # remove everything this command added

Profiles are random, but score/tier/factors come from the REAL scoring rules, so every
number on screen is consistent. Rows are marked analysis_source="dev_seed".
In production, borrowers upload a new statement instead.
"""
import os
import random

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from borrower import statement_analysis as sa
from borrower.models import Borrower, CreditScoreHistory

SEED_SOURCE = "dev_seed"

# name, weight, monthly income, debt-to-income, NSF count, gambling share, buffer months, declared-vs-verified gap
PROFILES = [
    ("strong", 18, (4500, 9000), (0.00, 0.18), (0, 0), (0.0, 0.0), (2.5, 8.0), (-0.10, 0.08)),
    ("good", 22, (3200, 6500), (0.15, 0.33), (0, 1), (0.0, 0.02), (1.0, 3.0), (-0.05, 0.14)),
    ("average", 28, (2400, 4800), (0.37, 0.50), (1, 3), (0.0, 0.05), (0.3, 1.2), (0.10, 0.25)),
    ("weak", 20, (500, 2800), (0.40, 0.70), (1, 4), (0.03, 0.18), (0.0, 0.6), (0.20, 0.55)),
    ("very_weak", 12, (0, 1200), (0.55, 0.95), (3, 6), (0.10, 0.30), (0.0, 0.3), (0.40, 0.80)),
]
FLAGS = [
    {"code": "balance_mismatch", "label": "Balances don't add up",
     "detail": "Opening balance plus transactions does not equal the closing balance (dev sample)."},
    {"code": "name_mismatch", "label": "Name doesn't match KYC",
     "detail": "The account holder name does not match the verified KYC name (dev sample)."},
    {"code": "edited_pdf", "label": "PDF created with editing software",
     "detail": "The file was produced by 'ilovepdf', not by a bank system (dev sample)."},
]


def fake_metrics(rng, declared_annual):
    name, _, income_r, dti_r, nsf_r, gamb_r, buf_r, gap_r = rng.choices(PROFILES, weights=[p[1] for p in PROFILES])[0]
    declared_monthly = round(float(declared_annual) / 12, 2) if declared_annual else None
    # dev databases often have tiny test incomes (e.g. $1,500/year) - ignore those
    if declared_monthly and 1500 <= declared_monthly <= 15000 and name != "very_weak":
        # verified income stays related to what the borrower declared
        income = round(max(0.0, declared_monthly * (1 - rng.uniform(*gap_r))), 2)
    else:
        income = round(rng.uniform(*income_r), 2)
    dti = round(rng.uniform(*dti_r), 3) if income > 0 else None
    spending = round(income * rng.uniform(0.6, 1.15) if income > 0 else rng.uniform(800, 2500), 2)
    buffer = round(rng.uniform(*buf_r), 2)
    lender_count = rng.choice([0, 1, 1, 2, 3]) if name in ("weak", "very_weak") else rng.choice([0, 0, 1])
    return name, {
        "months_covered": 3.0,
        "transaction_count": rng.randint(45, 160),
        "verified_monthly_income": income,
        "salary_monthly": income,
        "declared_monthly_income": declared_monthly,
        "income_mismatch_ratio": round((declared_monthly - income) / declared_monthly, 3) if declared_monthly else None,
        "income_regularity": 1.0 if name in ("strong", "good") else rng.choice([1.0, 0.667, 0.333]),
        "monthly_spending": spending,
        "monthly_debt_payments": round((dti or 0) * income, 2),
        "debt_to_income": dti,
        "nsf_count": rng.randint(*nsf_r),
        "overdraft_count": rng.randint(0, 3) if name in ("weak", "very_weak") else 0,
        "gambling_share": round(rng.uniform(*gamb_r), 3),
        "gambling_monthly": 0.0,
        "existing_lenders": [f"lender {i + 1}" for i in range(lender_count)],
        "closing_balance": round(spending * buffer, 2),
        "balance_buffer_months": buffer,
        "average_transaction": round(rng.uniform(25, 180), 2),
        "payment_consistency": 1.0,
        "credit_utilization": round(min(spending / income, 1.0), 3) if income > 0 else 1.0,
        "spending_by_category": {},
        "dev_seed": True,
    }


def seeded_fields(rng, borrower):
    profile, metrics = fake_metrics(rng, borrower.annual_income)
    flag_chance = 0.35 if profile in ("weak", "very_weak") else 0.05
    flags = [dict(rng.choice(FLAGS))] if rng.random() < flag_chance else []
    score, tier, factors, strengths = sa.score_risk(metrics, flags)
    return {
        "risk_score": score,
        "risk_tier": tier,
        "bank_name": rng.choice(["TD Canada Trust", "RBC", "Scotiabank", "BMO", "CIBC", "Tangerine"]),
        "analysis_source": SEED_SOURCE,
        "average_transaction": metrics["average_transaction"],
        "credit_utilization": metrics["credit_utilization"],
        "payment_consistency": metrics["payment_consistency"],
        "verified_monthly_income": metrics["verified_monthly_income"],
        "declared_monthly_income": metrics["declared_monthly_income"],
        "income_mismatch_ratio": metrics["income_mismatch_ratio"],
        "debt_to_income": metrics["debt_to_income"],
        "monthly_debt_payments": metrics["monthly_debt_payments"],
        "nsf_count": metrics["nsf_count"],
        "gambling_share": metrics["gambling_share"],
        "balance_buffer_months": metrics["balance_buffer_months"],
        "risk_factors": factors,
        "strengths": strengths,
        "flags": flags,
        "metrics": metrics,
        "ai_explanation": "[Dev sample] " + sa.template_explanation(metrics, score, tier, factors, strengths),
        "needs_review": bool(flags) or tier == "E",
    }


RESET_FIELDS = dict(
    risk_tier=None, bank_name=None, analysis_source=None, verified_monthly_income=None,
    declared_monthly_income=None, income_mismatch_ratio=None, debt_to_income=None,
    monthly_debt_payments=None, nsf_count=None, gambling_share=None, balance_buffer_months=None,
    risk_factors=[], strengths=[], flags=[], metrics={}, ai_explanation=None, needs_review=False,
)


class Command(BaseCommand):
    help = "DEV ONLY: add random realistic risk ratings to records without a tier (--undo removes them)."

    def add_arguments(self, parser):
        parser.add_argument("--undo", action="store_true", help="Remove all dev_seed ratings")
        parser.add_argument("--seed", type=int, default=42, help="Random seed (same seed = same data)")
        parser.add_argument("--force", action="store_true", help="Run even when APP_ENV=production")

    @transaction.atomic
    def handle(self, *args, **opts):
        # Blocked only when APP_ENV=production (dev deployments may run with DEBUG=False).
        if os.getenv("APP_ENV", "development").lower() == "production" and not opts["force"]:
            raise CommandError("Refusing to run with APP_ENV=production. Real statements only in production.")

        if opts["undo"]:
            removed = reset = 0
            for history in CreditScoreHistory.objects.filter(analysis_source=SEED_SOURCE):
                metrics = history.metrics or {}
                if metrics.get("dev_seed_created"):
                    history.delete()
                    removed += 1
                    continue
                for key, value in RESET_FIELDS.items():
                    setattr(history, key, value)
                if metrics.get("legacy_risk_score") is not None:
                    history.risk_score = metrics["legacy_risk_score"]
                history.save()
                reset += 1
            self.stdout.write(self.style.SUCCESS(f"Removed {removed} seeded records, restored {reset} old records."))
            return

        rng = random.Random(opts["seed"])
        updated = created = 0
        for history in (CreditScoreHistory.objects.filter(risk_tier__isnull=True, borrower__isnull=False)
                        .select_related("borrower").order_by("id")):
            fields = seeded_fields(rng, history.borrower)
            fields["metrics"]["legacy_risk_score"] = history.risk_score  # restored by --undo
            for key, value in fields.items():
                setattr(history, key, value)
            history.save()
            updated += 1

        for borrower in Borrower.objects.filter(creditscorehistory__isnull=True).order_by("id"):
            fields = seeded_fields(rng, borrower)
            fields["metrics"]["dev_seed_created"] = True
            CreditScoreHistory.objects.create(borrower=borrower, **fields)
            created += 1

        tiers = {t: CreditScoreHistory.objects.filter(analysis_source=SEED_SOURCE, risk_tier=t).count() for t in "ABCDE"}
        self.stdout.write(self.style.SUCCESS(
            f"Seeded {updated} old records + {created} borrowers without a record. Tiers: {tiers}"))
