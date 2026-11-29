from borrower.models import CreditScoreHistory, Borrower
from enhancefund.commonserializer import CommonSerializer


class CreditScoreHistorySerializer(CommonSerializer):
    class Meta:
        model = CreditScoreHistory
        fields = [
            'risk_score', 'average_transaction', 'payment_consistency', 'date_recorded',
            'statement_start_date', 'statement_end_date', 'credit_utilization',
            # AI analysis
            'risk_tier', 'bank_name', 'analysis_source', 'verified_monthly_income',
            'declared_monthly_income', 'income_mismatch_ratio', 'debt_to_income',
            'monthly_debt_payments', 'nsf_count', 'gambling_share', 'balance_buffer_months',
            'risk_factors', 'strengths', 'flags', 'ai_explanation', 'needs_review',
        ]

    def create(self, validated_data):
        borrower = self.context.get('borrower')
        if not borrower:
            raise CommonSerializer.ValidationError("borrower not found in context")
        return CreditScoreHistory.objects.create(borrower=borrower, **validated_data)

    def update(self, instance, validated_data):
        for field, value in validated_data.items():
            setattr(instance, field, value)
        instance.save()
        return instance


class BorrowerSerializer(CommonSerializer):
    class Meta:
        model = Borrower
        fields = ['annual_income', 'employment_status', 'account_balance']

    def create(self, validated_data):
        user = self.context.get('user')
        if not user:
            raise CommonSerializer.ValidationError("User not found in context")
        return Borrower.objects.create(user=user, **validated_data)
