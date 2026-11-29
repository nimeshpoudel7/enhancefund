from django.db.models import OuterRef, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.db import models
from rest_framework import generics, status

from borrower.models import CreditScoreHistory
from enhancefund.rolebasedauth import BaseStaffView
from enhancefund.utils import enhance_response
from loans.models import Investment, Loan
from staff.ai import run_analytics, summarize_loan


class StaffLoanList(BaseStaffView, generics.GenericAPIView):
    """GET staff/loans/?status=processing -> applications with latest risk tier."""

    def get(self, request, *args, **kwargs):
        latest = CreditScoreHistory.objects.filter(borrower=OuterRef('borrower')).order_by('-date_recorded')
        decimal_field = models.DecimalField(max_digits=10, decimal_places=2)
        loans = Loan.objects.select_related('borrower__user').annotate(
            risk_tier=Subquery(latest.values('risk_tier')[:1]),
            risk_score=Subquery(latest.values('risk_score')[:1]),
            needs_review=Subquery(latest.values('needs_review')[:1]),
            funded=Coalesce(
                Subquery(Investment.objects.filter(loan=OuterRef('pk')).values('loan')
                         .annotate(t=Sum('amount')).values('t')[:1], output_field=decimal_field),
                Value(0), output_field=decimal_field),
        ).order_by('-created_at')

        loan_status = request.query_params.get('status')
        if loan_status:
            loans = loans.filter(status=loan_status)

        data = []
        for loan in loans[:200]:
            user = loan.borrower.user
            data.append({
                "id": loan.id,
                "borrower_name": f"{user.first_name or ''} {user.last_name or ''}".strip() or user.email,
                "borrower_email": user.email,
                "amount": float(loan.amount),
                "funded_amount": float(loan.funded),
                "term_months": loan.term_months,
                "interest_rate": float(loan.interest_rate),
                "loan_purpose": loan.loan_purpose,
                "status": loan.status,
                "risk_tier": loan.risk_tier,
                "risk_score": loan.risk_score,
                "needs_review": bool(loan.needs_review),
                "created_at": loan.created_at,
            })
        return enhance_response(data=data, status=status.HTTP_200_OK, message="Loans retrieved successfully")


class StaffLoanSummary(BaseStaffView, generics.GenericAPIView):
    """GET staff/loans/<id>/summary/ -> one-paragraph AI summary + suggested decision."""

    def get(self, request, loan_id, *args, **kwargs):
        loan = Loan.objects.select_related('borrower__user').filter(id=loan_id).first()
        if loan is None:
            return enhance_response(data={}, status=status.HTTP_404_NOT_FOUND, message="Loan not found")
        return enhance_response(data=summarize_loan(loan), status=status.HTTP_200_OK, message="Summary ready")


class StaffAnalytics(BaseStaffView, generics.GenericAPIView):
    """POST {"question": "how many loans went late this month?"}"""

    def post(self, request, *args, **kwargs):
        question = str(request.data.get("question") or "").strip()
        if not question:
            return enhance_response(data={}, status=status.HTTP_400_BAD_REQUEST, message="Please type a question")
        if len(question) > 300:
            return enhance_response(data={}, status=status.HTTP_400_BAD_REQUEST, message="Question is too long")
        result = run_analytics(question)
        return enhance_response(data=result, status=status.HTTP_200_OK, message=result["answer"])
