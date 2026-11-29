from django.urls import path

from staff.views import StaffAnalytics, StaffLoanList, StaffLoanSummary

urlpatterns = [
    path('staff/loans/', StaffLoanList.as_view(), name='staff-loans'),
    path('staff/loans/<int:loan_id>/summary/', StaffLoanSummary.as_view(), name='staff-loan-summary'),
    path('staff/analytics/', StaffAnalytics.as_view(), name='staff-analytics'),
]
