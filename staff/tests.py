from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from borrower.models import CreditScoreHistory
from enhancefund.testing import ai_disabled, ai_enabled, make_borrower, make_user
from loans.models import Investment, Loan, LoanRepaymentSchedule
from staff.ai import parse_question_rules


class StaffAITests(TestCase):
    def setUp(self):
        self.borrower = make_borrower(first_name="Sam", last_name="Lee")
        CreditScoreHistory.objects.create(
            borrower=self.borrower, risk_score=15, risk_tier="A", average_transaction=50, credit_utilization=0.4,
            payment_consistency=1, verified_monthly_income=5000, declared_monthly_income=5000, flags=[],
            strengths=["Regular income of about $5,000/month"])
        self.loan = Loan.objects.create(borrower=self.borrower, amount=2000, term_months=6, status="processing",
                                        loan_purpose="business", interest_rate=8, total_payable=2100,
                                        loan_amount=1940)
        LoanRepaymentSchedule.objects.create(loan=self.loan, installment_number=1, amount_due=350,
                                             payment_status="missed", due_date=timezone.now() - timezone.timedelta(days=3))
        investor = make_user("investor")
        Investment.objects.create(loan=self.loan, investor=investor, amount=500)

        self.staff = make_user("staff")
        self.client = APIClient()
        self.client.force_authenticate(self.staff)

    def test_loan_list(self):
        response = self.client.get("/api/staff/loans/")
        self.assertEqual(response.status_code, 200, response.content)
        row = response.json()["data"][0]
        self.assertEqual(row["risk_tier"], "A")
        self.assertEqual(row["funded_amount"], 500.0)
        self.assertEqual(row["borrower_name"], "Sam Lee")

    def test_summary_ai_and_guard(self):
        reply = {"summary": "Sam is low risk.", "recommendation": "approve", "key_points": ["Tier A"], "concerns": []}
        with ai_enabled(json_reply=reply) as (ask_json, _):
            response = self.client.get(f"/api/staff/loans/{self.loan.id}/summary/")
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()["data"]
        self.assertEqual(data["summary"], "Sam is low risk.")
        self.assertEqual(data["recommendation"], "approve")
        self.assertEqual(data["facts"]["loan"]["installments_missed_or_late"], 1)

        # A flagged statement can never be auto-"approve"
        CreditScoreHistory.objects.create(borrower=self.borrower, risk_score=20, risk_tier="A", average_transaction=1,
                                          credit_utilization=0, payment_consistency=1, needs_review=True,
                                          flags=[{"code": "edited_pdf", "label": "PDF edited", "detail": "x"}])
        with ai_enabled(json_reply=dict(reply)):
            data = self.client.get(f"/api/staff/loans/{self.loan.id}/summary/").json()["data"]
        self.assertEqual(data["recommendation"], "review")

    def test_summary_template_without_key(self):
        with ai_disabled():
            data = self.client.get(f"/api/staff/loans/{self.loan.id}/summary/").json()["data"]
        self.assertEqual(data["source"], "rules")
        self.assertIn("Sam Lee", data["summary"])

    def test_summary_404(self):
        self.assertEqual(self.client.get("/api/staff/loans/9999/summary/").status_code, 404)

    def test_analytics_with_ai(self):
        with ai_enabled(json_reply={"report": "late_installments", "period": "this_month", "status": None, "role": None}):
            response = self.client.post("/api/staff/analytics/", {"question": "how many loans went late this month?"},
                                        format="json")
        data = response.json()["data"]
        self.assertTrue(data["supported"])
        self.assertEqual(data["result"]["value"], 1)
        self.assertEqual(data["result"]["extra"]["amount_overdue"], 350.0)
        self.assertIn("Late instalments", data["answer"])

    def test_analytics_rules_and_unsupported(self):
        with ai_disabled():
            data = self.client.post("/api/staff/analytics/", {"question": "total invested this week"},
                                    format="json").json()["data"]
            self.assertEqual(data["report"], "total_invested")
            self.assertEqual(data["result"]["value"], 500.0)
            data = self.client.post("/api/staff/analytics/", {"question": "what is the weather"},
                                    format="json").json()["data"]
            self.assertFalse(data["supported"])

    def test_rule_parser(self):
        plan = parse_question_rules("How many defaulted loans last month?")
        self.assertEqual((plan["report"], plan["period"], plan["status"]), ("loan_count", "last_month", "defaulted"))

    def test_every_report_runs(self):
        from staff.ai import PERIODS, REPORTS
        for key, (_, _, func) in REPORTS.items():
            for period in PERIODS:
                func(period, status=None, role=None)

    def test_non_staff_blocked(self):
        client = APIClient()
        client.force_authenticate(make_user("investor"))
        self.assertEqual(client.get("/api/staff/loans/").status_code, 403)
        self.assertEqual(client.post("/api/staff/analytics/", {"question": "x"}, format="json").status_code, 403)


class StaffAccountTests(TestCase):
    def test_public_signup_cannot_create_staff(self):
        response = APIClient().post("/api/auth/create-user/", {
            "email": "evil@x.com", "phone_number": "5559990000", "password": "pass12345",
            "date_of_birth": "1990-01-01", "role": "staff"}, format="json")
        self.assertEqual(response.status_code, 400)
        from users.models import User
        self.assertFalse(User.objects.filter(email="evil@x.com").exists())

    def test_create_staff_command_gives_portal_access(self):
        from django.core.management import call_command
        from users.models import User
        call_command("create_staff", "ops@x.com", "--phone", "5558887777", "--password", "pass12345",
                     "--name", "Alex Admin", stdout=open("nul" if __import__("os").name == "nt" else "/dev/null", "w"))
        user = User.objects.get(email="ops@x.com")
        self.assertEqual((user.role, user.checklist, user.first_name), ("staff", [], "Alex"))
        client = APIClient()
        client.force_authenticate(user)
        self.assertEqual(client.get("/api/staff/loans/").status_code, 200)
