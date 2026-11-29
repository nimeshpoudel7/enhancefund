import logging
from datetime import datetime, time

from django.utils import timezone
from rest_framework import generics
from rest_framework import status

from borrower.models import Borrower, CreditScoreHistory
from borrower.serializer import CreditScoreHistorySerializer, BorrowerSerializer
from borrower.statement_analysis import StatementError, analyze_statement
from enhancefund.Constant import REQUIRED_CREATE_BORROWER_FIELD
from enhancefund.postvalidators import BaseValidator
from enhancefund.rolebasedauth import BaseBorrowerView
from enhancefund.utils import enhance_response
from users.models import User

logger = logging.getLogger(__name__)

MAX_STATEMENT_BYTES = 10 * 1024 * 1024


def _aware(day):
    return timezone.make_aware(datetime.combine(day, time.min)) if day else None


class CreditStatementAnalysis(BaseBorrowerView, BaseValidator, generics.GenericAPIView):
    """Upload a bank statement PDF -> AI analysis -> explainable risk score."""

    def post(self, request, *args, **kwargs):
        file = request.FILES.get('file')
        if file is None or file.name == '':
            return enhance_response(data={}, status=status.HTTP_400_BAD_REQUEST, message="No file is selected")
        if not file.name.lower().endswith('.pdf'):
            return enhance_response(data={}, status=status.HTTP_400_BAD_REQUEST, message="Invalid file type")
        if file.size > MAX_STATEMENT_BYTES:
            return enhance_response(data={}, status=status.HTTP_400_BAD_REQUEST, message="File is larger than 10MB")

        pdf_bytes = file.read()
        if not pdf_bytes:
            return enhance_response(data={}, status=status.HTTP_400_BAD_REQUEST, message="Uploaded file is empty")

        user = request.user
        borrower = Borrower.objects.filter(user=user).first()
        if borrower is None:
            return enhance_response(data={}, status=status.HTTP_400_BAD_REQUEST,
                                    message="Please create your borrower profile first")

        try:
            result = analyze_statement(pdf_bytes, declared_annual_income=borrower.annual_income, user=user)
        except StatementError as exc:
            return enhance_response(data={}, status=status.HTTP_400_BAD_REQUEST, message=str(exc))
        except Exception:
            logger.exception("Statement analysis failed")
            return enhance_response(data={}, status=status.HTTP_500_INTERNAL_SERVER_ERROR,
                                    message="Error processing file, please try again")

        metrics = result["metrics"]
        statement = result["statement"]
        stored_metrics = {k: v for k, v in metrics.items() if k not in ("start_date", "end_date")}

        history = CreditScoreHistory.objects.create(
            borrower=borrower,
            risk_score=result["risk_score"],
            risk_tier=result["risk_tier"],
            average_transaction=metrics["average_transaction"],
            credit_utilization=metrics["credit_utilization"],
            payment_consistency=metrics["payment_consistency"],
            statement_start_date=_aware(metrics["start_date"]),
            statement_end_date=_aware(metrics["end_date"]),
            bank_name=statement.get("bank_name"),
            analysis_source=statement.get("source"),
            verified_monthly_income=metrics["verified_monthly_income"],
            declared_monthly_income=metrics["declared_monthly_income"],
            income_mismatch_ratio=metrics["income_mismatch_ratio"],
            debt_to_income=metrics["debt_to_income"],
            monthly_debt_payments=metrics["monthly_debt_payments"],
            nsf_count=metrics["nsf_count"],
            gambling_share=metrics["gambling_share"],
            balance_buffer_months=metrics["balance_buffer_months"],
            risk_factors=result["risk_factors"],
            strengths=result["strengths"],
            flags=result["flags"],
            metrics=stored_metrics,
            ai_explanation=result["ai_explanation"],
            needs_review=result["needs_review"],
        )

        user.checklist = ['CREDIT_STATEMENT']
        user.save()

        data = CreditScoreHistorySerializer(history).data
        data["risk_label"] = result["risk_label"]
        data["metrics"] = stored_metrics
        return enhance_response(data=data, status=status.HTTP_200_OK, message="Successfully processed file")

class CreateBorrower(BaseBorrowerView, BaseValidator, generics.CreateAPIView):
    def post(self, request, *args, **kwargs):
        validation_errors = self.validate_data(request.data, REQUIRED_CREATE_BORROWER_FIELD)
        if validation_errors:
            return enhance_response(data=validation_errors, status=status.HTTP_400_BAD_REQUEST,
                                    message="Please enter required fields")
        user = request.user
        user_id = User.objects.get(email=user.email)
        borrowerDetails = Borrower.objects.filter(user=user_id).first()
        if borrowerDetails is not None:
            return enhance_response(data={}, status=status.HTTP_400_BAD_REQUEST,
                                    message="You have already borrower account")

        data_to_send={
            "bank_statement_url":"null",
            "employment_status":request.data.get("employment_status"),
            "annual_income": request.data.get("annual_income"),
            "account_balance":0
        }
        serializer = BorrowerSerializer(data=data_to_send, context={"user": user_id})
        if serializer.is_valid():
            serializer.save()
        else:
            return enhance_response(data={}, status=status.HTTP_400_BAD_REQUEST,
                                    message="Invalid data")


        return enhance_response(data={}, status=status.HTTP_200_OK,
                                    message="Your loan is created successfully")

