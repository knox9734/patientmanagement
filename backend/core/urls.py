from django.urls import include, path
from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.views import TokenRefreshView
from .views import AppointmentViewSet, AuditEventViewSet, EncounterViewSet, LoginView, LogoutView, PatientViewSet, PrescriptionViewSet, clinical_support_staff, current_user, dashboard, InventoryItemViewSet, SupplierViewSet, StockLocationViewSet, StockBatchViewSet, PurchaseOrderViewSet, StockAdjustmentViewSet, StockCountViewSet, inventory_stock, inventory_alerts, acknowledge_inventory_alert, inventory_ledger, inventory_transfer
from .workforce import EmployeeViewSet, EmploymentHistoryViewSet, ShiftViewSet, RosterViewSet, AttendancePeriodViewSet, AttendanceRecordViewSet, LeaveTypeViewSet, LeaveApplicationViewSet, PayrollComponentViewSet, SalaryStructureViewSet, PayrollPeriodViewSet, PayrollPayslipViewSet
from .reporting import dashboard_summary, export_report, log_report_print

router = DefaultRouter()
router.register("patients", PatientViewSet)
router.register("appointments", AppointmentViewSet)
router.register("encounters", EncounterViewSet)
router.register("prescriptions", PrescriptionViewSet)
router.register("inventory/items", InventoryItemViewSet)
router.register("inventory/suppliers", SupplierViewSet)
router.register("inventory/locations", StockLocationViewSet)
router.register("inventory/batches", StockBatchViewSet)
router.register("inventory/purchase-orders", PurchaseOrderViewSet)
router.register("inventory/adjustments", StockAdjustmentViewSet)
router.register("inventory/counts", StockCountViewSet)
router.register("hr/employees", EmployeeViewSet)
router.register("hr/employment-history", EmploymentHistoryViewSet)
router.register("hr/shifts", ShiftViewSet)
router.register("hr/roster", RosterViewSet)
router.register("hr/attendance-periods", AttendancePeriodViewSet)
router.register("hr/attendance", AttendanceRecordViewSet)
router.register("hr/leave-types", LeaveTypeViewSet)
router.register("hr/leave-applications", LeaveApplicationViewSet)
router.register("payroll/components", PayrollComponentViewSet)
router.register("payroll/salary-structures", SalaryStructureViewSet)
router.register("payroll/periods", PayrollPeriodViewSet)
router.register("payroll/payslips", PayrollPayslipViewSet)
router.register("audit-events", AuditEventViewSet, basename="audit-event")
urlpatterns = [
    path("auth/login/", LoginView.as_view(), name="token_obtain_pair"),
    path("auth/refresh/", TokenRefreshView.as_view(), name="token_refresh"),
    path("auth/logout/", LogoutView.as_view(), name="token_blacklist"),
    path("auth/me/", current_user),
    path("dashboard/", dashboard),
    path("reports/summary/", dashboard_summary),
    path("reports/export/", export_report),
    path("reports/print-log/", log_report_print),
    path("clinical/support-staff/", clinical_support_staff),
    path("inventory/stock/", inventory_stock),
    path("inventory/alerts/", inventory_alerts),
    path("inventory/alerts/<uuid:pk>/acknowledge/", acknowledge_inventory_alert),
    path("inventory/ledger/", inventory_ledger),
    path("inventory/transfer/", inventory_transfer),
    path("", include(router.urls)),
]
