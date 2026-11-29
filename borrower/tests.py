from datetime import date
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework.test import APIClient

from borrower import statement_analysis as sa
from borrower.models import CreditScoreHistory
from enhancefund.testing import ai_disabled, ai_enabled, make_borrower


def txn(day, description, amount, category):
    return {"date": day, "description": description, "amount": amount, "category": category}


def healthy_statement():
    txns = []
    for month in (1, 2, 3):
        txns += [
            txn(date(2026, month, 1), "ACME PAYROLL", 2500.0, "salary"),
            txn(date(2026, month, 15), "ACME PAYROLL", 2500.0, "salary"),
            txn(date(2026, month, 2), "RENT PAYMENT", -1500.0, "rent"),
            txn(date(2026, month, 5), "LOBLAWS", -400.0, "groceries"),
            txn(date(2026, month, 10), "ROGERS", -100.0, "utilities"),
            txn(date(2026, month, 20), "CAR LOAN TD", -300.0, "loan_repayment"),
        ]
    return {
        "source": "ai", "bank_name": "TD", "account_type": "chequing", "account_holder_name": "JANE DOE",
        "currency": "CAD", "start_date": date(2026, 1, 1), "end_date": date(2026, 3, 31),
        "opening_balance": 10000.0, "closing_balance": 10000.0 + sum(t["amount"] for t in txns),
        "transactions": txns,
    }


def risky_statement():
    txns = [
        txn(date(2026, 1, 3), "E-TRANSFER FROM BOB", 900.0, "transfer_in"),
        txn(date(2026, 1, 4), "BET365", -400.0, "gambling"),
        txn(date(2026, 1, 5), "NSF FEE", -48.0, "nsf_fee"),
        txn(date(2026, 1, 6), "NSF FEE", -48.0, "nsf_fee"),
        txn(date(2026, 1, 7), "EASYFINANCIAL", -350.0, "loan_repayment"),
        txn(date(2026, 1, 8), "MOGO LOAN", -200.0, "loan_repayment"),
        txn(date(2026, 1, 9), "OVERDRAFT FEE", -5.0, "overdraft_fee"),
    ]
    return {
        "source": "ai", "bank_name": "BMO", "account_type": "chequing", "account_holder_name": "JOHN SMITH",
        "currency": "CAD", "start_date": date(2026, 1, 1), "end_date": date(2026, 1, 31),
        "opening_balance": 200.0, "closing_balance": 9999.0, "transactions": txns,
    }


class MetricsAndScoreTests(TestCase):
    def test_healthy_borrower_gets_good_tier(self):
        stmt = healthy_statement()
        metrics = sa.compute_metrics(stmt, declared_annual_income=60000)
        self.assertAlmostEqual(metrics["verified_monthly_income"], 15000 / (90 / 30.44), delta=1)
        self.assertEqual(metrics["income_regularity"], 1.0)
        self.assertLess(metrics["debt_to_income"], 0.1)
        self.assertEqual(metrics["nsf_count"], 0)

        flags = sa.detect_flags(stmt, {"Producer": "TD Bank statement server"}, None)
        self.assertEqual(flags, [])
        score, tier, factors, strengths = sa.score_risk(metrics, flags)
        self.assertIn(tier, ("A", "B"))
        self.assertTrue(strengths)

    def test_risky_borrower_is_penalised_with_reasons(self):
        stmt = risky_statement()
        user = mock.Mock(first_name="Jane", last_name="Doe")
        metrics = sa.compute_metrics(stmt, declared_annual_income=90000)
        flags = sa.detect_flags(stmt, {"Producer": "Adobe Photoshop 25"}, user)
        codes = {f["code"] for f in flags}
        self.assertEqual(codes, {"balance_mismatch", "name_mismatch", "edited_pdf"})

        score, tier, factors, _ = sa.score_risk(metrics, flags)
        factor_codes = {f["code"] for f in factors}
        self.assertIn("no_income", factor_codes)  # e-transfers are NOT verified income
        self.assertIn("nsf", factor_codes)
        self.assertIn("gambling", factor_codes)
        self.assertIn("multiple_lenders", factor_codes)
        # 30 no income + 10 NSF + 3 overdraft + 15 gambling + 5 lenders + 30 flags
        self.assertEqual(score, 93)
        self.assertEqual(tier, "E")
        self.assertEqual(score, sum(f["points"] for f in factors))

    def test_score_is_deterministic(self):
        metrics = sa.compute_metrics(healthy_statement(), 60000)
        self.assertEqual(sa.score_risk(metrics, []), sa.score_risk(metrics, []))

    def test_income_mismatch(self):
        metrics = sa.compute_metrics(healthy_statement(), declared_annual_income=150000)
        _, _, factors, _ = sa.score_risk(metrics, [])
        self.assertIn("income_mismatch", {f["code"] for f in factors})

    def test_tiers(self):
        self.assertEqual([sa.tier_for(s) for s in (0, 20, 21, 40, 60, 80, 81, 100)],
                         ["A", "A", "B", "B", "C", "D", "E", "E"])

    def test_keyword_categories(self):
        self.assertEqual(sa.categorize_by_keywords("ACME PAYROLL DEP", 2000), "salary")
        self.assertEqual(sa.categorize_by_keywords("NSF SERVICE CHARGE", -45), "nsf_fee")
        self.assertEqual(sa.categorize_by_keywords("BET365 CA", -50), "gambling")
        self.assertEqual(sa.categorize_by_keywords("RANDOM DEPOSIT", 500), "transfer_in")

    def test_redaction(self):
        from enhancefund.ai_service import redact
        self.assertEqual(redact("Account 1234 5678 9012"), "Account ****9012")
        self.assertEqual(redact("Total 123.45"), "Total 123.45")


AI_EXTRACTION = {
    "is_bank_statement": True, "bank_name": "TD Canada Trust", "account_type": "chequing",
    "account_holder_name": "Jane Doe", "currency": "CAD",
    "statement_start_date": "2026-01-01", "statement_end_date": "2026-01-31",
    "opening_balance": 1000.0, "closing_balance": 3600.0,
    "transactions": [
        {"date": "2026-01-01", "description": "ACME PAYROLL", "amount": 2500.0, "category": "salary"},
        {"date": "2026-01-15", "description": "ACME PAYROLL", "amount": 2500.0, "category": "salary"},
        {"date": "2026-01-02", "description": "RENT", "amount": -1500.0, "category": "rent"},
        {"date": "2026-01-05", "description": "LOBLAWS", "amount": -600.0, "category": "groceries"},
        {"date": "2026-01-20", "description": "TD CAR LOAN", "amount": -300.0, "category": "loan_repayment"},
        {"date": "bad-date", "description": "IGNORED", "amount": -1.0, "category": "other"},
    ],
}


class StatementUploadViewTests(TestCase):
    def setUp(self):
        self.borrower = make_borrower(annual_income=60000, checklist=["BANK_ACCOUNT"])
        self.client = APIClient()
        self.client.force_authenticate(self.borrower.user)

    def upload(self):
        return self.client.post("/api/borrower/credit-statement/",
                                {"file": SimpleUploadedFile("statement.pdf", b"%PDF-1.4 fake", "application/pdf")},
                                format="multipart")

    @mock.patch("borrower.statement_analysis.read_pdf", return_value=("TD statement text " * 10, {"Producer": "TD"}))
    def test_any_bank_with_ai(self, _read):
        with ai_enabled(json_reply=AI_EXTRACTION, text_reply="Stable payroll of $5,000/month.") as (ask_json, ask_text):
            response = self.upload()
        self.assertEqual(response.status_code, 200, response.json())
        data = response.json()["data"]
        self.assertEqual(data["bank_name"], "TD Canada Trust")
        self.assertEqual(data["analysis_source"], "ai")
        self.assertIn(data["risk_tier"], ("A", "B"))
        self.assertEqual(data["ai_explanation"], "Stable payroll of $5,000/month.")
        self.assertAlmostEqual(data["verified_monthly_income"], 5000 / (31 / 30.44), places=1)
        self.assertEqual(data["flags"], [])
        self.assertFalse(data["needs_review"])
        ask_json.assert_called_once()
        ask_text.assert_called_once()

        history = CreditScoreHistory.objects.get(borrower=self.borrower)
        self.assertEqual(history.risk_score, data["risk_score"])
        self.borrower.user.refresh_from_db()
        self.assertIn("CREDIT_STATEMENT", str(self.borrower.user.checklist))

    @mock.patch("borrower.statement_analysis.read_pdf", return_value=("Some unknown bank text " * 10, {}))
    def test_unknown_bank_without_ai_gives_clear_error(self, _read):
        with ai_disabled():
            response = self.upload()
        self.assertEqual(response.status_code, 400)
        self.assertIn("ANTHROPIC_API_KEY", response.json()["message"])

    @mock.patch("borrower.statement_analysis.read_pdf", return_value=("not a statement " * 10, {}))
    def test_non_statement_rejected(self, _read):
        with ai_enabled(json_reply={**AI_EXTRACTION, "is_bank_statement": False, "transactions": []}):
            response = self.upload()
        self.assertEqual(response.status_code, 400)
        self.assertIn("does not look like a bank statement", response.json()["message"])

    def test_rejects_non_pdf(self):
        response = self.client.post("/api/borrower/credit-statement/",
                                    {"file": SimpleUploadedFile("x.txt", b"hello", "text/plain")}, format="multipart")
        self.assertEqual(response.status_code, 400)

    def test_real_pdf_read_errors_are_friendly(self):
        response = self.upload()  # "%PDF-1.4 fake" is not a valid PDF
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["message"], "Could not read this PDF file")


def build_pdf(lines):
    """Tiny valid one-page PDF with the given text lines (no extra dependencies)."""
    def esc(text):
        return text.replace("\\", "\\\\").replace("(", "\(").replace(")", "\)")
    stream = "BT /F1 10 Tf 40 800 Td 14 TL " + " ".join(f"({esc(line)}) Tj T*" for line in lines) + " ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = "%PDF-1.4\n", []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{obj}\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n" + "".join(f"{o:010d} 00000 n \n" for o in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF"
    return out.encode("latin-1")


class RealPdfFallbackTests(TestCase):
    def test_scotia_pdf_without_ai_end_to_end(self):
        borrower = make_borrower(annual_income=48000)
        lines = ["Scotiabank Credit Card Statement", "Statement period Jan 1 - Jan 31"]
        lines += [
            "001 Jan 3 Jan 4 LOBLAWS TORONTO 120.50",
            "002 Jan 5 Jan 6 BET365 ONLINE 80.00",
            "003 Jan 9 Jan 10 PAYMENT THANK YOU 500.00-",
            "004 Jan 15 Jan 16 TIM HORTONS 9.25",
            "005 Jan 20 Jan 21 NETFLIX.COM 16.99",
            "006 Jan 28 Jan 29 SHELL GAS 60.00",
        ]
        client = APIClient()
        client.force_authenticate(borrower.user)
        with ai_disabled():
            response = client.post("/api/borrower/credit-statement/",
                                   {"file": SimpleUploadedFile("scotia.pdf", build_pdf(lines), "application/pdf")},
                                   format="multipart")
        self.assertEqual(response.status_code, 200, response.json())
        data = response.json()["data"]
        self.assertEqual(data["analysis_source"], "regex")
        self.assertEqual(data["bank_name"], "Scotiabank")
        self.assertIn(data["risk_tier"], ["A", "B", "C", "D", "E"])
        self.assertTrue(data["ai_explanation"].startswith("Tier "))  # template explanation
        self.assertEqual(data["metrics"]["transaction_count"], 6)
        spending = data["metrics"]["spending_by_category"]
        self.assertEqual(spending["gambling"], 80.0)       # purchases are money out
        self.assertNotIn("credit_card_payment", spending)  # card payment is money in


class SeedDevRiskTests(TestCase):
    def run_cmd(self, *args):
        from io import StringIO
        from django.core.management import call_command
        call_command("seed_dev_risk", *args, stdout=StringIO())

    def test_seed_is_consistent_and_undo_restores(self):
        from django.test import override_settings
        old = make_borrower()
        CreditScoreHistory.objects.create(borrower=old, risk_score=55, average_transaction=1,
                                          credit_utilization=1, payment_consistency=0)
        fresh = make_borrower()  # no record at all

        with override_settings(DEBUG=True):
            self.run_cmd()
        rows = CreditScoreHistory.objects.filter(analysis_source="dev_seed")
        self.assertEqual(rows.count(), 2)
        for row in rows:
            self.assertEqual(row.risk_score, min(sum(f["points"] for f in row.risk_factors), 100))
            self.assertEqual(sa.tier_for(row.risk_score), row.risk_tier)
            self.assertTrue(row.ai_explanation.startswith("[Dev sample]"))

        with override_settings(DEBUG=True):
            self.run_cmd("--undo")
        self.assertFalse(CreditScoreHistory.objects.filter(borrower=fresh).exists())
        restored = CreditScoreHistory.objects.get(borrower=old)
        self.assertIsNone(restored.risk_tier)
        self.assertEqual(restored.risk_score, 55)

    def test_refuses_in_production(self):
        from django.core.management.base import CommandError
        with mock.patch.dict("os.environ", {"APP_ENV": "production"}), self.assertRaises(CommandError):
            self.run_cmd()
        with mock.patch.dict("os.environ", {"APP_ENV": "development"}):
            self.run_cmd()  # dev deploys work even with DEBUG=False
