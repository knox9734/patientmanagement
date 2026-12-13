import csv
from datetime import timedelta
from decimal import Decimal
from io import StringIO

from django.db.models import Count
from django.db.models.functions import TruncDate
from django.http import HttpResponse
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response

from .models import (Appointment, AuditEvent, AttendanceRecord, Employee, InventoryAlert,
    LeaveApplication, Patient, PayrollPeriod, StockMovement)


REPORT_ROLES = {
    "appointments": {"Receptionist", "Clinician", "Nurse / Assistant", "Manager"},
    "patient_registrations": {"Receptionist", "Clinician", "Nurse / Assistant", "Manager"},
    "inventory_ledger": {"Inventory Officer", "Manager"},
    "attendance": {"HR Officer", "Manager"},
    "leave": {"HR Officer", "Manager"},
    "payroll": {"Payroll Officer", "Manager"},
    "audit": {"Auditor", "Manager"},
}


def user_roles(user):
    return set(user.groups.values_list("name", flat=True))


def report_allowed(user, report):
    return bool(user.is_superuser or user_roles(user).intersection(REPORT_ROLES.get(report, set())))


class ReportPermission(BasePermission):
    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        report = request.query_params.get("report")
        if report:
            return report_allowed(request.user, report)
        roles = user_roles(request.user)
        return bool(request.user.is_superuser or roles.intersection(set().union(*REPORT_ROLES.values())))


def date_window(params):
    today = timezone.localdate()
    end = parse_date(params.get("end_date", "")) if params.get("end_date") else today
    start = parse_date(params.get("start_date", "")) if params.get("start_date") else end - timedelta(days=29)
    if not start or not end:
        return None, None, "Use dates in YYYY-MM-DD format."
    if start > end:
        return None, None, "Start date must be on or before end date."
    if (end - start).days > 366:
        return None, None, "Report date range cannot exceed 367 days."
    return start, end, None


def module_access(user):
    roles = user_roles(user)
    return {
        "appointments": bool(user.is_superuser or roles.intersection(REPORT_ROLES["appointments"])),
        "patient_registrations": bool(user.is_superuser or roles.intersection(REPORT_ROLES["patient_registrations"])),
        "inventory": bool(user.is_superuser or roles.intersection({"Inventory Officer", "Manager", "Pharmacist"})),
        "workforce": bool(user.is_superuser or roles.intersection({"HR Officer", "Manager"})),
        "payroll": bool(user.is_superuser or roles.intersection(REPORT_ROLES["payroll"])),
        "audit": bool(user.is_superuser or roles.intersection(REPORT_ROLES["audit"])),
    }


def summary_data(user, start, end):
    access = module_access(user)
    result = {"start_date": start.isoformat(), "end_date": end.isoformat(), "branch": "Carepoint Medical", "modules": access}
    if access["appointments"]:
        qs = Appointment.objects.filter(starts_at__date__range=(start, end))
        counts = {row["status"]: row["count"] for row in qs.values("status").annotate(count=Count("id"))}
        today = timezone.localdate()
        result["appointments"] = {
            "total": qs.count(), "checked_in": counts.get("checked_in", 0),
            "completed": counts.get("completed", 0), "no_show": counts.get("no_show", 0),
            "waiting": counts.get("booked", 0) + counts.get("confirmed", 0), "by_status": counts,
            "today": Appointment.objects.filter(starts_at__date=today).count(),
        }
    if access["patient_registrations"]:
        trends = Patient.objects.filter(created_at__date__range=(start, end)).annotate(day=TruncDate("created_at")).values("day").annotate(count=Count("id")).order_by("day")
        result["patient_registrations"] = {"total": Patient.objects.filter(created_at__date__range=(start, end)).count(), "trend": [{"date": r["day"].isoformat(), "count": r["count"]} for r in trends]}
    if access["inventory"]:
        alerts = InventoryAlert.objects.filter(active=True)
        kinds = {row["alert_type"]: row["count"] for row in alerts.values("alert_type").annotate(count=Count("id"))}
        result["inventory"] = {"low_stock": kinds.get("low_stock", 0), "out_of_stock": kinds.get("out_of_stock", 0), "near_expiry": kinds.get("near_expiry", 0), "expired": kinds.get("expired", 0), "quarantined": kinds.get("recall_quarantine", 0)}
    if access["workforce"]:
        attendance = AttendanceRecord.objects.filter(work_date__range=(start, end), review_status="pending").count()
        leave = LeaveApplication.objects.filter(starts_on__lte=end, ends_on__gte=start, status="pending").count()
        result["workforce"] = {"attendance_exceptions": attendance, "pending_leave_approvals": leave, "active_employees": Employee.objects.filter(status="active").count()}
    if access["payroll"]:
        periods = PayrollPeriod.objects.filter(starts_on__lte=end, ends_on__gte=start)
        counts = {row["status"]: row["count"] for row in periods.values("status").annotate(count=Count("id"))}
        result["payroll"] = {"periods": periods.count(), "by_status": counts, "pending_approval": counts.get("review", 0)}
    if access["audit"]:
        result["audit"] = {"events": AuditEvent.objects.filter(created_at__date__range=(start, end)).count()}
    return result


@api_view(["GET"])
@permission_classes([ReportPermission])
def dashboard_summary(request):
    start, end, error = date_window(request.query_params)
    if error:
        return Response({"detail": error}, status=status.HTTP_400_BAD_REQUEST)
    report = request.query_params.get("report")
    data = summary_data(request.user, start, end)
    if not report:
        return Response(data)
    branch = request.query_params.get("branch", "Carepoint Medical")
    if branch not in ("all", "Carepoint Medical"):
        return Response({"detail": "Only the Carepoint Medical branch is configured."}, status=status.HTTP_400_BAD_REQUEST)
    if report not in REPORT_ROLES or not report_allowed(request.user, report):
        return Response({"detail": "You do not have access to this report."}, status=status.HTTP_403_FORBIDDEN)
    rows = report_queryset(report, request, start, end)
    if rows is None:
        return Response({"detail": "Choose a supported report."}, status=status.HTTP_400_BAD_REQUEST)
    row_data = list(csv_rows(report, rows))
    headers, values = row_data[0], row_data[1:]
    statuses = {}
    status_col = {"appointments": 4, "patient_registrations": 2, "inventory_ledger": 5,
        "attendance": 4, "leave": 7, "payroll": 8, "audit": 2}[report]
    for row in values:
        if status_col < len(row):
            value = str(row[status_col])
            statuses[value] = statuses.get(value, 0) + 1
    data["selected_report"] = {"name": report, "total": len(values), "by_status": statuses,
        "columns": headers, "rows": values, "truncated": False}
    return Response(data)


def report_queryset(report, request, start, end):
    params = request.query_params
    status_filter = params.get("status", "").strip()
    clinician = params.get("clinician", "").strip()
    department = params.get("department", "").strip()
    if report == "appointments":
        qs = Appointment.objects.select_related("patient").filter(starts_at__date__range=(start, end))
        if status_filter: qs = qs.filter(status=status_filter)
        if clinician: qs = qs.filter(clinician__icontains=clinician)
        return qs.order_by("starts_at")
    if report == "patient_registrations":
        qs = Patient.objects.filter(created_at__date__range=(start, end))
        if status_filter: qs = qs.filter(status=status_filter)
        return qs.order_by("created_at")
    if report == "inventory_ledger":
        qs = StockMovement.objects.select_related("batch__item", "location", "created_by").filter(created_at__date__range=(start, end))
        if status_filter: qs = qs.filter(kind=status_filter)
        return qs.order_by("created_at")
    if report == "attendance":
        qs = AttendanceRecord.objects.select_related("employee").filter(work_date__range=(start, end))
        if status_filter: qs = qs.filter(status=status_filter)
        if department: qs = qs.filter(employee__department__icontains=department)
        return qs.order_by("work_date", "employee__legal_name")
    if report == "leave":
        qs = LeaveApplication.objects.select_related("employee", "leave_type").filter(starts_on__lte=end, ends_on__gte=start)
        if status_filter: qs = qs.filter(status=status_filter)
        if department: qs = qs.filter(employee__department__icontains=department)
        return qs.order_by("starts_on", "employee__legal_name")
    if report == "payroll":
        qs = PayrollPeriod.objects.filter(starts_on__lte=end, ends_on__gte=start, status__in=("review", "locked", "paid"))
        if status_filter: qs = qs.filter(status=status_filter)
        return qs.prefetch_related("lines__employee").order_by("starts_on")
    if report == "audit":
        qs = AuditEvent.objects.filter(created_at__date__range=(start, end))
        if status_filter: qs = qs.filter(action=status_filter)
        return qs.order_by("created_at")
    return None


def csv_safe(value):
    if isinstance(value, (int, float, Decimal)):
        return str(value)
    value = "" if value is None else str(value)
    if value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return value


def csv_rows(report, rows):
    headers = {
        "appointments": ("appointment_date", "patient_number", "clinician", "service", "status"),
        "patient_registrations": ("registered_at", "patient_number", "status"),
        "inventory_ledger": ("posted_at", "sku", "item", "lot", "location", "kind", "quantity", "from_bucket", "to_bucket", "reason"),
        "attendance": ("employee_number", "employee", "department", "work_date", "status", "worked_minutes", "overtime_minutes", "lateness_minutes", "exception_reason"),
        "leave": ("employee_number", "employee", "department", "leave_type", "starts_on", "ends_on", "days", "status"),
        "payroll": ("period", "employee_number", "employee", "breakdown", "gross", "deductions", "employer_contributions", "net", "payment_status", "payment_reference"),
        "audit": ("created_at", "actor", "action", "object_type", "object_id", "summary"),
    }[report]
    yield headers
    for row in rows:
        if report == "appointments": values = (row.starts_at.isoformat(), row.patient.patient_number, row.clinician, row.service, row.status)
        elif report == "patient_registrations": values = (row.created_at.isoformat(), row.patient_number, row.status)
        elif report == "inventory_ledger": values = (row.created_at.isoformat(), row.batch.item.sku, row.batch.item.generic_name, row.batch.lot_number, row.location.name, row.kind, row.quantity, row.from_bucket, row.to_bucket, row.reason)
        elif report == "attendance": values = (row.employee.employee_number, row.employee.legal_name, row.employee.department, row.work_date, row.status, row.worked_minutes, row.overtime_minutes, row.lateness_minutes, row.exception_reason)
        elif report == "leave": values = (row.employee.employee_number, row.employee.legal_name, row.employee.department, row.leave_type.name, row.starts_on, row.ends_on, row.days, row.status)
        elif report == "payroll":
            for line in row.lines.all():
                yield tuple(csv_safe(v) for v in (row.name, line.employee.employee_number, line.employee.legal_name, line.breakdown, line.gross, line.deductions, line.employer_contributions, line.net, line.payment_status, line.payment_reference))
            continue
        else: values = (row.created_at.isoformat(), row.actor, row.action, row.object_type, row.object_id, row.summary)
        yield tuple(csv_safe(v) for v in values)


@api_view(["GET"])
@permission_classes([ReportPermission])
def export_report(request):
    report = request.query_params.get("report", "")
    if report not in REPORT_ROLES:
        return Response({"detail": "Choose a supported report."}, status=status.HTTP_400_BAD_REQUEST)
    start, end, error = date_window(request.query_params)
    if error:
        return Response({"detail": error}, status=status.HTTP_400_BAD_REQUEST)
    branch = request.query_params.get("branch", "Carepoint Medical")
    if branch not in ("all", "Carepoint Medical"):
        return Response({"detail": "Only the Carepoint Medical branch is configured."}, status=status.HTTP_400_BAD_REQUEST)
    rows = report_queryset(report, request, start, end)
    content = StringIO()
    writer = csv.writer(content)
    writer.writerows(csv_rows(report, rows))
    response = HttpResponse("\ufeff" + content.getvalue(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{report}-{start.isoformat()}-{end.isoformat()}.csv"'
    filters = f"{start.isoformat()} through {end.isoformat()}"
    if request.query_params.get("status"): filters += f" · status={request.query_params['status']}"
    if request.query_params.get("clinician"): filters += f" · clinician={request.query_params['clinician'][:40]}"
    if request.query_params.get("department"): filters += f" · department={request.query_params['department'][:40]}"
    AuditEvent.objects.create(actor=request.user.get_username(), action="report_exported", object_type="Report", summary=f"Exported {report}: {filters}"[:240])
    return response


@api_view(["POST"])
@permission_classes([ReportPermission])
def log_report_print(request):
    report = request.query_params.get("report", "")
    if report not in REPORT_ROLES:
        return Response({"detail": "Choose a supported report."}, status=status.HTTP_400_BAD_REQUEST)
    start, end, error = date_window(request.query_params)
    if error:
        return Response({"detail": error}, status=status.HTTP_400_BAD_REQUEST)
    branch = request.query_params.get("branch", "Carepoint Medical")
    if branch not in ("all", "Carepoint Medical"):
        return Response({"detail": "Only the Carepoint Medical branch is configured."}, status=status.HTTP_400_BAD_REQUEST)
    filters = f"{start.isoformat()} through {end.isoformat()}"
    for key in ("clinician", "department", "status"):
        value = request.query_params.get(key, "").strip()
        if value:
            filters += f" · {key}={value[:40]}"
    AuditEvent.objects.create(actor=request.user.get_username(), action="report_print_viewed", object_type="Report", summary=f"Opened print/PDF view for {report}: {filters}"[:240])
    return Response({"logged": True})
