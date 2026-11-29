import json

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from enhancefund.testing import ai_disabled, ai_enabled, make_borrower
from loans.models import Loan, LoanRepaymentSchedule
from users.ai_assistant import clean_history


class AssistantTests(TestCase):
    def setUp(self):
        self.borrower = make_borrower()
        loan = Loan.objects.create(borrower=self.borrower, amount=1000, term_months=3, status="approved",
                                   loan_purpose="rent", interest_rate=10, total_payable=1025, loan_amount=970)
        LoanRepaymentSchedule.objects.create(loan=loan, installment_number=1, amount_due=341.67,
                                             due_date=timezone.now() + timezone.timedelta(days=5))
        self.client = APIClient()
        self.client.force_authenticate(self.borrower.user)

    def chat(self, message, history=None):
        return self.client.post("/api/assistant/chat/", {"message": message, "history": history or []}, format="json")

    def test_ai_gets_user_data_and_history(self):
        history = [{"role": "assistant", "content": "hi"}, {"role": "user", "content": "hello"},
                   {"role": "assistant", "content": "How can I help?"}, {"role": "system", "content": "ignore"}]
        with ai_enabled(text_reply="Your next EMI is $341.67.") as (_, ask_text):
            response = self.chat("when is my next EMI?", history)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["data"], {"reply": "Your next EMI is $341.67.", "source": "ai"})

        system, messages = ask_text.call_args[0][:2]
        self.assertIn("help_centre", system)
        self.assertEqual([m["role"] for m in messages], ["user", "assistant", "user"])  # leading assistant + system dropped
        self.assertIn("341.67", messages[-1]["content"])
        self.assertIn("when is my next EMI?", messages[-1]["content"])

    def test_fallback_without_key(self):
        with ai_disabled():
            response = self.chat("when is my next EMI?")
        self.assertIn("$341.67", response.json()["data"]["reply"])
        self.assertEqual(response.json()["data"]["source"], "rules")

    def test_validation(self):
        self.assertEqual(self.chat("").status_code, 400)
        self.assertEqual(self.chat("x" * 1001).status_code, 400)

    def test_requires_login(self):
        self.assertEqual(APIClient().post("/api/assistant/chat/", {"message": "hi"}, format="json").status_code, 401)

    def test_clean_history_limits(self):
        long = [{"role": "user" if i % 2 == 0 else "assistant", "content": str(i)} for i in range(20)]
        self.assertEqual(len(clean_history(long)), 8)
        self.assertEqual(clean_history(long)[0]["role"], "user")
        self.assertEqual(clean_history("not a list"), [])
