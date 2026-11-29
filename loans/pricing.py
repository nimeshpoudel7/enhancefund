"""Risk-based interest rate: base rate + payment frequency + risk tier."""
from borrower.models import CreditScoreHistory

BASE_RATE = 10.0
FREQUENCY_ADJUSTMENT = {'monthly': 0.0, '3_monthly': 1.5, 'one_time': 5.5}
TIER_ADJUSTMENT = {'A': -2.0, 'B': 0.0, 'C': 2.0, 'D': 4.5, 'E': 7.0}
UNRATED_TIER = 'C'  # borrowers without an AI-rated statement are priced as medium risk


def latest_tier(borrower):
    if borrower is None:
        return None
    latest = (CreditScoreHistory.objects.filter(borrower=borrower, risk_tier__isnull=False)
              .order_by('-date_recorded').values_list('risk_tier', flat=True).first())
    return latest


def interest_rate(payment_frequency, tier=None):
    tier = tier or UNRATED_TIER
    return round(BASE_RATE + FREQUENCY_ADJUSTMENT.get(payment_frequency, 0.0) + TIER_ADJUSTMENT.get(tier, 0.0), 2)
