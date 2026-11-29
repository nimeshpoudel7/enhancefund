from django.db import models
from users.models import User


class Borrower(models.Model):
    class Meta:
        db_table = 'Borrower'
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    EMPLOYMENT_CHOICES = [
        ('employed', 'Employed'),
        ('self-employed', 'Self-Employed'),
        ('unemployed', 'Unemployed'),
        ('student', 'Student'),
    ]
    employment_status = models.CharField(max_length=20, choices=EMPLOYMENT_CHOICES)
    annual_income = models.DecimalField(max_digits=10, decimal_places=2)
    account_balance = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return ("{"
                f"user: '{self.user }', "
                f"employment_status: '{self.employment_status }', "
                f"account_balance: '{self.account_balance or 0}', "
                f"annual_income: '{self.annual_income or ''}', "
                "}")


class CreditScoreHistory(models.Model):
    borrower = models.ForeignKey(Borrower, on_delete=models.CASCADE, null=True, blank=True)
    risk_score = models.IntegerField()
    average_transaction = models.FloatField()
    credit_utilization = models.FloatField()
    payment_consistency = models.FloatField(blank=True)
    date_recorded = models.DateTimeField(auto_now_add=True)
    statement_start_date = models.DateTimeField(null=True, blank=True)
    statement_end_date = models.DateTimeField(null=True, blank=True)

    # AI statement analysis (all optional so old rows stay valid)
    RISK_TIER_CHOICES = [('A', 'A'), ('B', 'B'), ('C', 'C'), ('D', 'D'), ('E', 'E')]
    risk_tier = models.CharField(max_length=1, choices=RISK_TIER_CHOICES, null=True, blank=True)
    bank_name = models.CharField(max_length=120, null=True, blank=True)
    analysis_source = models.CharField(max_length=10, null=True, blank=True)  # 'ai' | 'regex'
    verified_monthly_income = models.FloatField(null=True, blank=True)
    declared_monthly_income = models.FloatField(null=True, blank=True)
    income_mismatch_ratio = models.FloatField(null=True, blank=True)
    debt_to_income = models.FloatField(null=True, blank=True)
    monthly_debt_payments = models.FloatField(null=True, blank=True)
    nsf_count = models.IntegerField(null=True, blank=True)
    gambling_share = models.FloatField(null=True, blank=True)
    balance_buffer_months = models.FloatField(null=True, blank=True)
    risk_factors = models.JSONField(default=list, blank=True)
    strengths = models.JSONField(default=list, blank=True)
    flags = models.JSONField(default=list, blank=True)
    metrics = models.JSONField(default=dict, blank=True)
    ai_explanation = models.TextField(null=True, blank=True)
    needs_review = models.BooleanField(default=False)

    class Meta:
        db_table = 'credit_score_history'
        ordering = ['-date_recorded']

    def __str__(self):
        return ("{"
                f"risk_score: '{self.risk_score or 100}', "
                f"average_transaction: '{self.average_transaction or 100}', "
                f"credit_utilization: '{self.credit_utilization or 100}', "
                f"statement_start_date: '{self.statement_start_date or ''}', "
                f"statement_end_date: '{self.statement_end_date or ''}', "

                "}")
