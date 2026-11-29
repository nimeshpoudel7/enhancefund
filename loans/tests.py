from django.test import TestCase
from rest_framework.test import APIClient

from borrower.models import CreditScoreHistory
from enhancefund.testing import ai_disabled, ai_enabled, make_borrower, make_user
from loans import pricing
from loans.ai_search import normalize_filters, parse_query_rules
from loans.models import Investment, Loan


def make_loan(borrower, amount=1000, term=12, rate=10, purpose="business inventory", tier=None):
    if tier:
        CreditScoreHistory.objects.create(borrower=borrower, risk_score={"A": 10, "B": 30, "C": 50, "D": 70, "E": 90}[tier],
                                          risk_tier=tier, average_transaction=1, credit_utilization=0.1,
                                          payment_consistency=1)
    return Loan.objects.create(borrower=borrower, amount=amount, term_months=term, status="processing",
                               loan_purpose=purpose, interest_rate=rate, total_payable=amount * 1.1,
                               loan_amount=amount * 0.97)


class PricingTests(TestCase):
    def test_rate_depends_on_tier(self):
        self.assertEqual(pricing.interest_rate("monthly", "A"), 8.0)
        self.assertEqual(pricing.interest_rate("monthly", "E"), 17.0)
        self.assertEqual(pricing.interest_rate("3_monthly", None), 13.5)  # unrated -> C

    def test_calculate_loan_uses_latest_tier(self):
        borrower = make_borrower()
        CreditScoreHistory.objects.create(borrower=borrower, risk_score=10, risk_tier="A",
                                          average_transaction=1, credit_utilization=0, payment_consistency=1)
        client = APIClient()
        client.force_authenticate(borrower.user)
        response = client.get("/api/loan/calculate-loan/?amount=1000&term_months=12&payment_frequency=monthly")
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()["data"]
        self.assertEqual(data["interest_rate"], 8.0)
        self.assertEqual(data["risk_tier"], "A")
        self.assertFalse(data["risk_tier_is_estimated"])


class FilterParsingTests(TestCase):
    def test_rules_parser(self):
        filters = normalize_filters(parse_query_rules("low risk loans under 12 months with more than 10% interest"))
        self.assertEqual(filters["risk_tiers"], ["A", "B"])
        self.assertEqual(filters["term_max"], 12)
        self.assertEqual(filters["rate_min"], 10)
        self.assertTrue(filters["only_open"])

    def test_normalize_drops_bad_values(self):
        filters = normalize_filters({"risk_tiers": ["A", "Z", "A"], "term_max": "DROP TABLE", "rate_min": 999,
                                     "sort_by": "evil", "purpose_keywords": ["  Business ", ""]})
        self.assertEqual(filters["risk_tiers"], ["A"])
        self.assertIsNone(filters["term_max"])
        self.assertIsNone(filters["rate_min"])
        self.assertEqual(filters["sort_by"], "best_match")
        self.assertEqual(filters["purpose_keywords"], ["business"])


class AISearchViewTests(TestCase):
    def setUp(self):
        b1, b2, b3 = make_borrower(), make_borrower(), make_borrower()
        self.safe_short = make_loan(b1, term=6, rate=12, tier="A")
        self.risky = make_loan(b2, term=6, rate=16, tier="D")
        self.safe_long = make_loan(b3, term=36, rate=11, tier="B", purpose="education")
        self.investor = make_user("investor")
        Investment.objects.create(loan=self.safe_long, investor=self.investor, amount=200)
        self.client = APIClient()
        self.client.force_authenticate(self.investor)

    def search(self, query):
        return self.client.post("/api/loan/ai-search/", {"query": query}, format="json")

    def test_ai_filters_applied(self):
        reply = {"understood": True, "risk_tiers": ["A", "B"], "term_min": None, "term_max": 12, "rate_min": 10,
                 "rate_max": None, "amount_min": None, "amount_max": None, "purpose_keywords": [],
                 "only_open": True, "sort_by": "rate_desc", "summary": "Low-risk loans up to 12 months above 10%."}
        with ai_enabled(json_reply=reply):
            response = self.search("low risk loans under 12 months with more than 10% interest")
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()["data"]
        self.assertEqual([loan["id"] for loan in data["loans"]], [self.safe_short.id])
        self.assertEqual(data["loans"][0]["risk_tier"], "A")
        self.assertEqual(data["source"], "ai")
        self.assertEqual(data["summary"], "Low-risk loans up to 12 months above 10%.")

    def test_rules_fallback_without_key(self):
        with ai_disabled():
            response = self.search("safe loans for education")
        data = response.json()["data"]
        self.assertEqual(data["source"], "rules")
        self.assertEqual([loan["id"] for loan in data["loans"]], [self.safe_long.id])
        self.assertEqual(data["loans"][0]["funded_amount"], 200.0)

    def test_not_a_search(self):
        with ai_enabled(json_reply={"understood": False}):
            response = self.search("tell me a joke")
        self.assertEqual(response.json()["data"]["loans"], [])

    def test_borrower_cannot_search(self):
        client = APIClient()
        client.force_authenticate(make_borrower().user)
        self.assertEqual(client.post("/api/loan/ai-search/", {"query": "x"}, format="json").status_code, 403)

    def test_loan_list_still_works_and_has_tier(self):
        response = self.client.get("/api/loan/loan-list/")
        self.assertEqual(response.status_code, 200)
        tiers = {loan["id"]: loan["risk_tier"] for loan in response.json()["data"]}
        self.assertEqual(tiers[self.risky.id], "D")
