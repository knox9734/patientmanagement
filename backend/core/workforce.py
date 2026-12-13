from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.http import FileResponse, Http404
from django.utils.dateparse import parse_datetime
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.exceptions import ValidationError

from .models import (Employee, EmploymentHistory, Shift, RosterAssignment, AttendancePeriod,
    EmployeeDocument, AttendanceRecord, LeaveType, LeaveApplication, PayrollComponent, SalaryStructure,
    PayrollPeriod, PayrollLine, audit)
from .serializers import (EmployeeSerializer, EmploymentHistorySerializer, ShiftSerializer,
    EmployeeDocumentSerializer, RosterSerializer, AttendancePeriodSerializer, AttendanceRecordSerializer,
    LeaveTypeSerializer, LeaveApplicationSerializer, PayrollComponentSerializer,
    SalaryStructureSerializer, PayrollPeriodSerializer, PayrollLineSerializer)


def roles(user):
    assigned = set(user.groups.values_list("name", flat=True))
    if user.is_superuser:
        return assigned | {"HR Officer", "Manager", "Payroll Officer"}
    return assigned


class WorkforcePermission(IsAuthenticated):
    allowed_roles = set()
    def has_permission(self, request, view):
        return super().has_permission(request, view) and (request.user.is_superuser or bool(roles(request.user) & self.allowed_roles))


class HRPermission(WorkforcePermission):
    allowed_roles = {"HR Officer"}

class HRApproverPermission(WorkforcePermission):
    allowed_roles = {"HR Officer", "Manager"}


class PayrollReadPermission(WorkforcePermission):
    allowed_roles = {"Payroll Officer", "Manager"}


class PayrollPreparePermission(WorkforcePermission):
    allowed_roles = {"Payroll Officer"}


class SalaryReadPermission(WorkforcePermission):
    allowed_roles = {"HR Officer", "Payroll Officer", "Manager"}

class PayslipPermission(IsAuthenticated):
    def has_permission(self,request,view):
        return super().has_permission(request,view) and (bool(roles(request.user)&{"Payroll Officer","Manager"}) or Employee.objects.filter(user=request.user).exists())

class AttendancePermission(IsAuthenticated):
    def has_permission(self,request,view):
        return super().has_permission(request,view) and (bool(roles(request.user)&{"HR Officer","Manager"}) or Employee.objects.filter(user=request.user,status="active").exists())

class LeavePermission(IsAuthenticated):
    def has_permission(self,request,view):
        return super().has_permission(request,view) and (bool(roles(request.user)&{"HR Officer","Manager"}) or Employee.objects.filter(user=request.user).exists())


class EmployeeViewSet(viewsets.ModelViewSet):
    queryset = Employee.objects.select_related("manager", "user").all()
    serializer_class = EmployeeSerializer
    permission_classes = [HRPermission]
    http_method_names = ["get", "post", "patch", "put", "head", "options"]

    def perform_create(self, serializer):
        obj = serializer.save()
        for kind, details in (("job", {"department": obj.department, "designation": obj.designation, "employment_type": obj.employment_type}), ("contract", {"employment_type": obj.employment_type})):
            EmploymentHistory.objects.create(employee=obj, kind=kind, effective_from=obj.start_date, details=details, recorded_by=self.request.user)
        audit(self.request.user, "employee_created", obj, "Employee profile created")

    def perform_update(self, serializer):
        previous = self.get_object()
        old = (previous.department, previous.designation, previous.employment_type, previous.status)
        obj = serializer.save()
        new = (obj.department, obj.designation, obj.employment_type, obj.status)
        if old != new:
            EmploymentHistory.objects.filter(employee=obj,kind="job",effective_to__isnull=True,effective_from__lt=timezone.localdate()).update(effective_to=timezone.localdate()-timedelta(days=1))
            EmploymentHistory.objects.create(employee=obj, kind="job", effective_from=timezone.localdate(), details={"department":obj.department,"designation":obj.designation,"employment_type":obj.employment_type,"status":obj.status}, reason="Profile change", recorded_by=self.request.user)
        if old[2] != new[2]:
            EmploymentHistory.objects.filter(employee=obj,kind="contract",effective_to__isnull=True,effective_from__lt=timezone.localdate()).update(effective_to=timezone.localdate()-timedelta(days=1))
            EmploymentHistory.objects.create(employee=obj,kind="contract",effective_from=timezone.localdate(),details={"employment_type":obj.employment_type},reason="Contract change",recorded_by=self.request.user)
        audit(self.request.user, "employee_updated", obj, "Employee profile updated")

    @action(detail=True,methods=["get","post"])
    def documents(self,request,pk=None):
        employee=self.get_object()
        if request.method=="GET":
            docs=employee.documents.select_related("uploaded_by").all()
            return Response(EmployeeDocumentSerializer(docs,many=True).data)
        upload=request.FILES.get("document")
        if not upload: return Response({"document":"Select a file to upload."},status=400)
        if upload.size>10*1024*1024: return Response({"document":"Maximum file size is 10 MB."},status=400)
        ext=Path(upload.name).suffix.lower()
        if ext not in {".pdf",".doc",".docx",".png",".jpg",".jpeg"}: return Response({"document":"Use PDF, DOC, DOCX, PNG, or JPG."},status=400)
        storage=FileSystemStorage(location=str(settings.PRIVATE_EMPLOYEE_DOCUMENT_ROOT))
        key=storage.save(f"{uuid4().hex}{ext}",upload)
        document=EmployeeDocument.objects.create(employee=employee,title=request.data.get("title") or upload.name,document_type=request.data.get("document_type") or "other",storage_key=key,retention_until=request.data.get("retention_until") or None,uploaded_by=request.user)
        audit(request.user,"employee_document_uploaded",document,"Restricted employee document uploaded")
        return Response(EmployeeDocumentSerializer(document).data,status=201)

    @action(detail=True,methods=["get"],url_path=r"documents/(?P<document_id>[^/.]+)")
    def download_document(self,request,pk=None,document_id=None):
        employee=self.get_object()
        try: document=employee.documents.get(pk=document_id)
        except EmployeeDocument.DoesNotExist: raise Http404
        if document.retention_until and document.retention_until<timezone.localdate(): raise Http404
        storage=FileSystemStorage(location=str(settings.PRIVATE_EMPLOYEE_DOCUMENT_ROOT))
        if not storage.exists(document.storage_key): raise Http404
        audit(request.user,"employee_document_accessed",document,"Restricted employee document downloaded")
        response=FileResponse(storage.open(document.storage_key,"rb"),as_attachment=True,filename=Path(document.title).name)
        return response


class EmploymentHistoryViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = EmploymentHistory.objects.select_related("employee", "recorded_by").all()
    serializer_class = EmploymentHistorySerializer
    permission_classes = [HRPermission]


class ShiftViewSet(viewsets.ModelViewSet):
    queryset = Shift.objects.all()
    serializer_class = ShiftSerializer
    permission_classes = [HRPermission]


class RosterViewSet(viewsets.ModelViewSet):
    queryset = RosterAssignment.objects.select_related("employee", "shift").all()
    serializer_class = RosterSerializer
    permission_classes = [HRPermission]


class AttendancePeriodViewSet(viewsets.ModelViewSet):
    queryset = AttendancePeriod.objects.all()
    serializer_class = AttendancePeriodSerializer
    permission_classes = [HRPermission]
    http_method_names = ["get", "post", "head", "options"]

    @action(detail=True, methods=["post"])
    def finalize(self, request, pk=None):
        period = self.get_object()
        if period.status == "finalized": return Response({"detail":"Attendance period is already finalized."}, status=400)
        AttendanceRecord.objects.filter(work_date__range=(period.starts_on,period.ends_on),period__isnull=True).update(period=period)
        roster=RosterAssignment.objects.filter(work_date__range=(period.starts_on,period.ends_on),holiday=False).select_related("employee","shift")
        for assignment in roster:
            AttendanceRecord.objects.get_or_create(employee=assignment.employee,work_date=assignment.work_date,defaults={"period":period,"shift":assignment.shift,"status":"absent","source":"manual","review_status":"approved","reviewed_by":request.user,"exception_reason":"No clock record at period finalization"})
        period.status="finalized"; period.finalized_by=request.user; period.finalized_at=timezone.now(); period.save()
        audit(request.user,"attendance_period_finalized",period,"Attendance period finalized")
        return Response(self.get_serializer(period).data)


class AttendanceRecordViewSet(viewsets.ModelViewSet):
    queryset = AttendanceRecord.objects.select_related("employee", "period", "shift").all()
    serializer_class = AttendanceRecordSerializer
    permission_classes = [AttendancePermission]
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        qs = super().get_queryset()
        if not roles(self.request.user).intersection({"HR Officer","Manager"}):
            qs=qs.filter(employee__user=self.request.user)
        employee = self.request.query_params.get("employee")
        date = self.request.query_params.get("date")
        if employee: qs=qs.filter(employee_id=employee)
        if date: qs=qs.filter(work_date=date)
        return qs

    def perform_create(self,serializer):
        if "HR Officer" not in roles(self.request.user): raise ValidationError({"detail":"Only HR may enter manual attendance."})
        reason=str(self.request.data.get("exception_reason","")).strip()
        if len(reason)<5: raise ValidationError({"exception_reason":"A reason of at least 5 characters is required."})
        employee=serializer.validated_data["employee"]; date=serializer.validated_data["work_date"]
        period=AttendancePeriod.objects.filter(starts_on__lte=date,ends_on__gte=date).first()
        if period and period.status=="finalized": raise ValidationError({"work_date":"This attendance period is finalized."})
        pending={key:self.request.data[key] for key in ("clock_in","clock_out","status","overtime_minutes") if self.request.data.get(key) not in (None,"")}
        assignment=RosterAssignment.objects.select_related("shift").filter(employee=employee,work_date=date).first()
        row=serializer.save(period=period,shift=assignment.shift if assignment else None,source="manual",review_status="pending",requested_by=self.request.user,clock_in=None,clock_out=None,overtime_minutes=0,status="exception",pending_correction=pending)
        audit(self.request.user,"attendance_manual_entry",row,reason)

    @action(detail=False, methods=["post"], url_path="clock-in")
    def clock_in(self, request):
        profile = Employee.objects.filter(user=request.user, status="active").first()
        if not profile: return Response({"detail":"No active employee profile is linked to this account."}, status=403)
        today=timezone.localdate()
        period=AttendancePeriod.objects.filter(starts_on__lte=today,ends_on__gte=today).first()
        if period and period.status=="finalized": return Response({"detail":"This attendance period is finalized."},status=400)
        assignment=RosterAssignment.objects.select_related("shift").filter(employee=profile,work_date=today).first()
        row,created=AttendanceRecord.objects.get_or_create(employee=profile,work_date=today,defaults={"clock_in":timezone.now(),"source":"web","shift":assignment.shift if assignment else None,"period":period})
        if not created and row.clock_in: return Response({"detail":"Clock-in is already recorded for today."},status=400)
        row.clock_in=timezone.now(); row.status="present"; row.source="web"; row.period=period
        if assignment:
            scheduled=datetime.combine(today,assignment.shift.starts_at)+timedelta(minutes=assignment.shift.grace_minutes)
            actual=timezone.localtime(row.clock_in).replace(tzinfo=None)
            row.lateness_minutes=max(0,int((actual-scheduled).total_seconds()//60))
        row.save()
        audit(request.user,"attendance_clock_in",row,"Employee clocked in")
        return Response(self.get_serializer(row).data,status=201 if created else 200)

    @action(detail=False, methods=["post"], url_path="clock-out")
    def clock_out(self, request):
        profile=Employee.objects.filter(user=request.user,status="active").first()
        if not profile: return Response({"detail":"No active employee profile is linked to this account."},status=403)
        row=AttendanceRecord.objects.filter(employee=profile,work_date=timezone.localdate()).first()
        if not row or not row.clock_in: return Response({"detail":"Clock in before clocking out."},status=400)
        if row.clock_out: return Response({"detail":"Clock-out is already recorded for today."},status=400)
        if row.period_id and row.period.status=="finalized": return Response({"detail":"This attendance period is finalized."},status=400)
        row.clock_out=timezone.now(); row.worked_minutes=max(0,int((row.clock_out-row.clock_in).total_seconds()//60)-(row.shift.break_minutes if row.shift_id else 0))
        if row.shift_id:
            shift=row.shift
            expected_minutes=(datetime.combine(row.work_date,shift.ends_at)-datetime.combine(row.work_date,shift.starts_at)).total_seconds()//60
            if expected_minutes<=0: expected_minutes+=1440
            row.overtime_minutes=max(0,row.worked_minutes-int(expected_minutes-shift.break_minutes))
            actual=timezone.localtime(row.clock_out).replace(tzinfo=None)
            expected=datetime.combine(row.work_date,shift.ends_at)
            if shift.ends_at<=shift.starts_at: expected+=timedelta(days=1)
            if actual<datetime.combine(row.work_date,shift.starts_at): actual+=timedelta(days=1)
            row.early_departure_minutes=max(0,int((expected-actual).total_seconds()//60))
        row.save()
        audit(request.user,"attendance_clock_out",row,"Employee clocked out")
        return Response(self.get_serializer(row).data)

    @action(detail=True, methods=["post"])
    def correct(self, request, pk=None):
        if "HR Officer" not in roles(request.user): return Response({"detail":"Only HR may request an attendance correction."},status=403)
        row=self.get_object()
        if row.period_id and row.period.status=="finalized": return Response({"detail":"Finalized attendance cannot be edited."},status=400)
        reason=str(request.data.get("reason","")).strip()
        if len(reason)<5: return Response({"reason":"Provide a reason of at least 5 characters."},status=400)
        if row.review_status=="pending": return Response({"detail":"An attendance change is already awaiting review."},status=400)
        row.exception_reason=reason; row.review_status="pending"; row.requested_by=request.user
        pending={}
        for field in ("clock_in","clock_out","status","overtime_minutes"):
            if field in request.data: pending[field]=request.data[field]
        row.pending_correction=pending; row.source="manual"; row.save()
        audit(request.user,"attendance_correction_requested",row,reason)
        return Response(self.get_serializer(row).data)

    @action(detail=True, methods=["post"])
    def review(self, request, pk=None):
        if not roles(request.user).intersection({"HR Officer","Manager"}): return Response({"detail":"An HR officer or manager must review exceptions."},status=403)
        row=self.get_object()
        if row.period_id and row.period.status=="finalized": return Response({"detail":"Finalized attendance cannot be changed."},status=400)
        if row.review_status!="pending": return Response({"detail":"No pending attendance exception."},status=400)
        if row.requested_by_id==request.user.id and not request.user.is_superuser: return Response({"detail":"A different HR officer must review this correction."},status=403)
        row.review_status=request.data.get("decision","approved")
        if row.review_status not in ("approved","rejected"): return Response({"detail":"Decision must be approved or rejected."},status=400)
        if row.review_status=="approved" and row.pending_correction:
            for field,value in row.pending_correction.items():
                if field in ("clock_in","clock_out") and isinstance(value,str):
                    value=parse_datetime(value)
                    if value and timezone.is_naive(value): value=timezone.make_aware(value,timezone.get_current_timezone())
                setattr(row,field,value)
            if row.clock_in and row.clock_out:
                started=timezone.localtime(row.clock_in); ended=timezone.localtime(row.clock_out)
                row.worked_minutes=max(0,int((row.clock_out-row.clock_in).total_seconds()//60)-(row.shift.break_minutes if row.shift_id else 0))
                if row.shift_id:
                    expected=(datetime.combine(row.work_date,row.shift.ends_at)-datetime.combine(row.work_date,row.shift.starts_at)).total_seconds()//60
                    if expected<=0: expected+=1440
                    row.overtime_minutes=max(0,row.worked_minutes-int(expected-row.shift.break_minutes))
                    row.early_departure_minutes=max(0,int((datetime.combine(row.work_date,row.shift.ends_at)-datetime.combine(row.work_date,ended.time().replace(tzinfo=None))).total_seconds()//60))
            row.pending_correction=None
        elif row.review_status=="rejected": row.pending_correction=None
        row.reviewed_by=request.user; row.save(); audit(request.user,"attendance_exception_reviewed",row,row.review_status)
        return Response(self.get_serializer(row).data)

class LeaveTypeViewSet(viewsets.ModelViewSet):
    queryset=LeaveType.objects.all(); serializer_class=LeaveTypeSerializer; permission_classes=[LeavePermission]
    def create(self,request,*args,**kwargs):
        if "HR Officer" not in roles(request.user): return Response({"detail":"Only HR may configure leave types."},status=403)
        return super().create(request,*args,**kwargs)
    def partial_update(self,request,*args,**kwargs):
        if "HR Officer" not in roles(request.user): return Response({"detail":"Only HR may configure leave types."},status=403)
        return super().partial_update(request,*args,**kwargs)


class LeaveApplicationViewSet(viewsets.ModelViewSet):
    queryset=LeaveApplication.objects.select_related("employee","leave_type").order_by("-created_at")
    serializer_class=LeaveApplicationSerializer; permission_classes=[LeavePermission]
    http_method_names=["get","post","head","options"]

    def get_queryset(self):
        qs=super().get_queryset()
        if not roles(self.request.user).intersection({"HR Officer","Manager"}): qs=qs.filter(employee__user=self.request.user)
        return qs

    def create(self,request,*args,**kwargs):
        if not roles(request.user).intersection({"HR Officer"}) and not Employee.objects.filter(user=request.user).exists():
            return Response({"detail":"Only HR or a linked employee may submit leave."},status=403)
        return super().create(request,*args,**kwargs)

    def perform_create(self, serializer):
        profile=Employee.objects.filter(user=self.request.user).first()
        employee=profile if profile and "HR Officer" not in roles(self.request.user) else serializer.validated_data.get("employee")
        app=serializer.save(employee=employee,requested_by=self.request.user)
        audit(self.request.user,"leave_requested",app,"Leave application created")

    @action(detail=False,methods=["get"])
    def balances(self,request):
        year=timezone.localdate().year; result=[]
        employees=Employee.objects.all() if roles(request.user).intersection({"HR Officer"}) else Employee.objects.filter(user=request.user)
        for employee in employees:
            for leave_type in LeaveType.objects.filter(active=True):
                used=LeaveApplication.objects.filter(employee=employee,leave_type=leave_type,status="approved",starts_on__year=year).aggregate(total=Sum("days"))["total"] or Decimal("0")
                result.append({"employee_id":str(employee.pk),"employee":employee.legal_name,"leave_type":leave_type.name,"allowance":str(leave_type.annual_allowance_days),"used":str(used),"remaining":str(leave_type.annual_allowance_days-used)})
        return Response(result)

    @action(detail=True,methods=["post"])
    def review(self,request,pk=None):
        app=self.get_object()
        if app.status!="pending": return Response({"detail":"Only pending leave can be reviewed."},status=400)
        if app.requested_by_id==request.user.id and not request.user.is_superuser: return Response({"detail":"A different HR officer must review this leave request."},status=403)
        decision=request.data.get("decision")
        if decision not in ("approved","rejected"): return Response({"decision":"Choose approved or rejected."},status=400)
        app.status=decision; app.reviewed_by=request.user; app.reviewed_at=timezone.now(); app.save()
        audit(request.user,"leave_reviewed",app,decision)
        return Response(self.get_serializer(app).data)


class PayrollComponentViewSet(viewsets.ModelViewSet):
    queryset=PayrollComponent.objects.all(); serializer_class=PayrollComponentSerializer
    permission_classes=[PayrollReadPermission]
    http_method_names=["get","post","patch","head","options"]

    def create(self,request,*args,**kwargs):
        if "Payroll Officer" not in roles(request.user): return Response({"detail":"Only payroll staff may propose components."},status=403)
        return super().create(request,*args,**kwargs)
    def partial_update(self,request,*args,**kwargs):
        if "Payroll Officer" not in roles(request.user): return Response({"detail":"Only payroll staff may edit a proposed component."},status=403)
        component=self.get_object()
        if component.approved_at: return Response({"detail":"Approved payroll components are immutable; create a dated replacement."},status=400)
        return super().partial_update(request,*args,**kwargs)
    def perform_create(self,serializer):
        obj=serializer.save(); audit(self.request.user,"payroll_component_created",obj,"Payroll component proposed")

    @action(detail=True,methods=["post"])
    def approve(self,request,pk=None):
        component=self.get_object()
        if "Manager" not in roles(request.user): return Response({"detail":"Manager approval required."},status=403)
        if component.statutory and (not component.source_version or not component.effective_from): return Response({"detail":"Statutory rules require an effective date and source/version."},status=400)
        component.approved_by=request.user; component.approved_at=timezone.now(); component.save()
        audit(request.user,"payroll_component_approved",component,"Payroll component approved")
        return Response(self.get_serializer(component).data)


class SalaryStructureViewSet(viewsets.ModelViewSet):
    queryset=SalaryStructure.objects.select_related("employee").all()
    serializer_class=SalaryStructureSerializer; permission_classes=[HRPermission]
    http_method_names=["get","post","head","options"]
    def create(self,request,*args,**kwargs):
        if "HR Officer" not in roles(request.user): return Response({"detail":"Only HR may record salary structures."},status=403)
        return super().create(request,*args,**kwargs)
    def perform_create(self,serializer):
        obj=serializer.save(recorded_by=self.request.user)
        SalaryStructure.objects.filter(employee=obj.employee,effective_to__isnull=True,effective_from__lt=obj.effective_from).update(effective_to=obj.effective_from-timedelta(days=1))
        EmploymentHistory.objects.create(employee=obj.employee,kind="salary",effective_from=obj.effective_from,effective_to=obj.effective_to,details={"basic_salary":str(obj.basic_salary),"components":obj.components,"currency":obj.currency},recorded_by=self.request.user)
        audit(self.request.user,"salary_structure_created",obj,"Effective-dated salary structure recorded")

    def get_permissions(self):
        # HR maintains compensation history; payroll staff and approvers only read it.
        if self.request.method in ("GET", "HEAD", "OPTIONS"):
            return [SalaryReadPermission()]
        return [HRPermission()]


class PayrollPeriodViewSet(viewsets.ModelViewSet):
    queryset=PayrollPeriod.objects.prefetch_related("lines__employee").all()
    serializer_class=PayrollPeriodSerializer; permission_classes=[PayrollReadPermission]
    http_method_names=["get","post","head","options"]
    def create(self,request,*args,**kwargs):
        if "Payroll Officer" not in roles(request.user): return Response({"detail":"Only payroll staff may prepare payroll."},status=403)
        return super().create(request,*args,**kwargs)
    def perform_create(self,serializer):
        obj=serializer.save(prepared_by=self.request.user); audit(self.request.user,"payroll_period_created",obj,"Payroll period created")

    def _prepare(self,period):
        if "Payroll Officer" not in roles(self.request.user): return Response({"detail":"Payroll preparer role required."},status=403)
        if period.status!="draft": return Response({"detail":"Only draft payroll can be recalculated."},status=400)
        with transaction.atomic():
            period.lines.all().delete()
            employees=Employee.objects.filter(status__in=["active","on_leave"],start_date__lte=period.ends_on).prefetch_related("salary_structures")
            components=list(PayrollComponent.objects.filter(active=True,approved_at__isnull=False,effective_from__lte=period.ends_on).filter(effective_to__isnull=True).union(PayrollComponent.objects.filter(active=True,approved_at__isnull=False,effective_from__lte=period.ends_on,effective_to__gte=period.starts_on)))
            for employee in employees:
                structure=employee.salary_structures.filter(effective_from__lte=period.ends_on).filter(effective_to__isnull=True).order_by("-effective_from").first() or employee.salary_structures.filter(effective_from__lte=period.ends_on,effective_to__gte=period.starts_on).order_by("-effective_from").first()
                if not structure: continue
                basic=Decimal(structure.basic_salary); earnings=basic; deductions=Decimal("0"); contributions=Decimal("0"); breakdown={"Basic salary":str(basic)}
                approved_minutes=AttendanceRecord.objects.filter(employee=employee,work_date__range=(period.starts_on,period.ends_on),review_status="approved").aggregate(total=Sum("overtime_minutes"))["total"] or 0
                for component in components:
                    if component.effective_from>period.ends_on or (component.effective_to and component.effective_to<period.starts_on): continue
                    if component.calculation=="fixed": amount=Decimal(str(structure.components.get(component.name,0)))
                    elif component.calculation=="percent": amount=(basic*component.rate/Decimal("100"))
                    else: amount=(Decimal(approved_minutes)/Decimal("60"))*component.rate
                    amount=amount.quantize(Decimal("0.01"),rounding=ROUND_HALF_UP)
                    if not amount: continue
                    breakdown[component.name]=str(amount)
                    if component.kind=="earning": earnings+=amount
                    elif component.kind=="deduction": deductions+=amount
                    else: contributions+=amount
                PayrollLine.objects.create(period=period,employee=employee,breakdown=breakdown,gross=earnings,deductions=deductions,employer_contributions=contributions,net=earnings-deductions)
            period.status="review"; period.save(); audit(self.request.user,"payroll_calculated",period,"Payroll preview prepared")
        return Response(PayrollPeriodSerializer(period).data)

    @action(detail=True,methods=["post"])
    def calculate(self,request,pk=None): return self._prepare(self.get_object())

    @action(detail=True,methods=["post"])
    def approve(self,request,pk=None):
        period=self.get_object()
        if "Manager" not in roles(request.user): return Response({"detail":"Manager approval required."},status=403)
        if period.prepared_by_id==request.user.id and not request.user.is_superuser: return Response({"detail":"Payroll must be approved by someone other than its preparer."},status=403)
        if period.status!="review": return Response({"detail":"Calculate a preview before approval."},status=400)
        period.status="approved";period.reviewed_by=request.user;period.save();audit(request.user,"payroll_approved",period,"Payroll approved")
        return Response(self.get_serializer(period).data)

    @action(detail=True,methods=["post"])
    def lock(self,request,pk=None):
        period=self.get_object()
        if "Manager" not in roles(request.user): return Response({"detail":"Manager approval required."},status=403)
        if period.status!="approved": return Response({"detail":"Only approved payroll can be locked."},status=400)
        period.status="locked";period.locked_at=timezone.now();period.save();audit(request.user,"payroll_locked",period,"Payroll period locked")
        return Response(self.get_serializer(period).data)

    @action(detail=True,methods=["post"])
    def pay(self,request,pk=None):
        period=self.get_object()
        if "Payroll Officer" not in roles(request.user): return Response({"detail":"Payroll staff role required."},status=403)
        if period.status!="locked": return Response({"detail":"Lock payroll before recording payment."},status=400)
        payment_status=request.data.get("payment_status","paid")
        if payment_status not in ("paid","pending","failed"): return Response({"payment_status":"Choose paid, pending, or failed."},status=400)
        lines=list(period.lines.all())
        if not lines: return Response({"detail":"There are no payroll lines to pay."},status=400)
        period.payment_date=request.data.get("payment_date") or timezone.localdate()
        for line in period.lines.all():
            line.payment_status=payment_status;line.payment_method=request.data.get("payment_method","");line.payment_reference=request.data.get("payment_reference","");line.save()
        period.status="paid" if all(line.payment_status=="paid" for line in lines) else "locked";period.save()
        audit(request.user,"payroll_paid",period,"Payroll payments recorded")
        return Response(self.get_serializer(period).data)


class PayrollPayslipViewSet(viewsets.ReadOnlyModelViewSet):
    queryset=PayrollLine.objects.select_related("employee","period").order_by("period__starts_on","employee__legal_name")
    serializer_class=PayrollLineSerializer
    permission_classes=[PayslipPermission]
    def get_queryset(self):
        qs=super().get_queryset().filter(period__status__in=["locked","paid"])
        if roles(self.request.user).intersection({"Payroll Officer","Manager"}): return qs
        profile=Employee.objects.filter(user=self.request.user).first()
        return qs.filter(employee=profile) if profile else qs.none()
