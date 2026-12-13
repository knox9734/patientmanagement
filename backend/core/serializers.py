from django.db.models import Q, Sum
from rest_framework import serializers
from .models import Patient, Appointment
from .models import (Supplier, InventoryItem, StockLocation, StockBatch, StockMovement,
    PurchaseOrder, PurchaseOrderLine, GoodsReceipt, GoodsReceiptLine, InventoryAlert,
    StockAdjustmentRequest, StockCount, StockCountLine)
from .models import (Employee, EmploymentHistory, EmployeeDocument, Shift, RosterAssignment,
    AttendancePeriod, AttendanceRecord, LeaveType, LeaveApplication, PayrollComponent,
    SalaryStructure, PayrollPeriod, PayrollLine)

STATUS_TRANSITIONS = {
    "booked": {"confirmed", "checked_in", "cancelled", "no_show"},
    "confirmed": {"checked_in", "cancelled", "no_show"},
    "checked_in": {"in_progress", "cancelled"},
    "in_progress": {"completed", "cancelled"},
    "completed": set(), "cancelled": set(), "no_show": set(),
}


class PatientSerializer(serializers.ModelSerializer):
    class Meta:
        model = Patient
        fields = "__all__"
        read_only_fields = ("id", "patient_number", "status", "created_at", "updated_at")


class AppointmentSerializer(serializers.ModelSerializer):
    patient_name = serializers.CharField(source="patient.full_name", read_only=True)
    patient_number = serializers.CharField(source="patient.patient_number", read_only=True)

    class Meta:
        model = Appointment
        fields = "__all__"
        read_only_fields = ("id", "created_at", "created_by")

    def validate(self, attrs):
        starts = attrs.get("starts_at", getattr(self.instance, "starts_at", None))
        ends = attrs.get("ends_at", getattr(self.instance, "ends_at", None))
        clinician = attrs.get("clinician", getattr(self.instance, "clinician", ""))
        status = attrs.get("status", getattr(self.instance, "status", "booked"))
        cancel_reason = attrs.get("cancellation_reason", getattr(self.instance, "cancellation_reason", ""))
        if starts and ends and starts >= ends:
            raise serializers.ValidationError({"ends_at": "End time must be after start time."})
        if self.instance and "status" in attrs and status != self.instance.status and status not in STATUS_TRANSITIONS.get(self.instance.status, set()):
            raise serializers.ValidationError({"status": f"Cannot change an appointment from {self.instance.status} to {status}."})
        if status == "cancelled" and not cancel_reason.strip():
            raise serializers.ValidationError({"cancellation_reason": "Add a reason when cancelling an appointment."})
        if starts and ends and status not in ("cancelled", "no_show"):
            conflicts = Appointment.objects.filter(
                clinician__iexact=clinician,
                starts_at__lt=ends,
                ends_at__gt=starts,
            ).exclude(status__in=("cancelled", "no_show"))
            if self.instance:
                conflicts = conflicts.exclude(pk=self.instance.pk)
            if conflicts.exists():
                raise serializers.ValidationError({"starts_at": "This clinician already has an appointment during that time."})
        return attrs

from decimal import Decimal
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.validators import UniqueTogetherValidator
from .models import Encounter, EncounterAmendment, Observation, Prescription, PrescriptionItem, DispensingRecord

User = get_user_model()


class EncounterSerializer(serializers.ModelSerializer):
    patient_name = serializers.CharField(source="patient.full_name", read_only=True)
    patient_number = serializers.CharField(source="patient.patient_number", read_only=True)
    clinician_name = serializers.CharField(source="clinician.get_full_name", read_only=True)
    supporting_staff = serializers.PrimaryKeyRelatedField(many=True, queryset=User.objects.all(), required=False)
    amendments = serializers.SerializerMethodField()
    observations = serializers.SerializerMethodField()

    class Meta:
        model = Encounter
        fields = "__all__"
        read_only_fields = ("id", "clinician", "created_by", "signed_by", "signed_at", "status", "created_at", "updated_at")

    def get_amendments(self, obj):
        return [{"id": str(a.id), "author": a.author.get_full_name() or a.author.get_username(), "reason": a.reason, "changes": a.changes, "created_at": a.created_at} for a in obj.amendments.all()]

    def get_observations(self, obj):
        return ObservationSerializer(obj.observations.all(), many=True).data

    def validate_supporting_staff(self, users):
        for user in users:
            if not user.groups.filter(name="Nurse / Assistant").exists():
                raise serializers.ValidationError("Supporting staff must have the Nurse / Assistant role.")
        return users

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get("request")
        if request and request.user.groups.filter(name="Nurse / Assistant").exists():
            allowed = {"id", "patient", "patient_name", "patient_number", "appointment", "clinician", "clinician_name", "supporting_staff", "location", "chief_complaint", "allergy_notes", "status", "signed_at", "created_at", "observations"}
            return {key: value for key, value in data.items() if key in allowed}
        return data

    def validate(self, attrs):
        if self.instance and self.instance.status == "signed":
            raise serializers.ValidationError("Signed encounters are immutable; add an amendment instead.")
        patient = attrs.get("patient", getattr(self.instance, "patient", None))
        appointment = attrs.get("appointment", getattr(self.instance, "appointment", None))
        if appointment and patient and appointment.patient_id != patient.pk:
            raise serializers.ValidationError({"appointment": "The appointment must belong to this patient."})
        return attrs


class EncounterAmendmentSerializer(serializers.ModelSerializer):
    author_name = serializers.CharField(source="author.get_full_name", read_only=True)
    class Meta:
        model = EncounterAmendment
        fields = ("id", "encounter", "author", "author_name", "reason", "changes", "created_at")
        read_only_fields = fields


class ObservationSerializer(serializers.ModelSerializer):
    recorded_by_name = serializers.CharField(source="recorded_by.get_full_name", read_only=True)
    class Meta:
        model = Observation
        fields = "__all__"
        read_only_fields = ("id", "encounter", "recorded_by", "created_at")


class PrescriptionItemSerializer(serializers.ModelSerializer):
    dispensed_quantity = serializers.SerializerMethodField()
    dispensing_records = serializers.SerializerMethodField()
    class Meta:
        model = PrescriptionItem
        fields = "__all__"
        read_only_fields = ("id", "prescription")

    def get_dispensed_quantity(self, obj):
        total = sum((d.quantity for d in obj.dispensings.all()), start=0)
        return str(total)

    def get_dispensing_records(self, obj):
        return [{"id": str(d.id), "quantity": str(d.quantity), "batch_lot": d.batch_lot,
            "location": d.stock_location.name if d.stock_location_id else "—",
            "dispenser": d.dispensed_by.get_full_name() or d.dispensed_by.get_username(), "dispensed_at": d.dispensed_at} for d in obj.dispensings.select_related("dispensed_by", "stock_location").all()]

    def validate_quantity(self, value):
        if value <= 0:
            raise serializers.ValidationError("Quantity must be greater than zero.")
        return value


class PrescriptionSerializer(serializers.ModelSerializer):
    patient_name = serializers.CharField(source="patient.full_name", read_only=True)
    patient_number = serializers.CharField(source="patient.patient_number", read_only=True)
    prescriber_name = serializers.CharField(source="prescriber.get_full_name", read_only=True)
    items = PrescriptionItemSerializer(many=True)

    class Meta:
        model = Prescription
        fields = "__all__"
        read_only_fields = ("id", "prescriber", "status", "authorized_at", "cancelled_at", "created_at", "updated_at")

    def validate(self, attrs):
        if self.instance and self.instance.status != "draft":
            raise serializers.ValidationError("Authorized prescriptions are immutable; cancel and reissue to make corrections.")
        patient = attrs.get("patient", getattr(self.instance, "patient", None))
        encounter = attrs.get("encounter", getattr(self.instance, "encounter", None))
        if patient and patient.status != "active":
            raise serializers.ValidationError({"patient": "A prescription cannot be issued for an archived patient."})
        if encounter and patient and encounter.patient_id != patient.pk:
            raise serializers.ValidationError({"encounter": "The encounter must belong to this patient."})
        items = attrs.get("items")
        if items is not None and not items:
            raise serializers.ValidationError({"items": "Add at least one medicine item."})
        return attrs

    def create(self, validated_data):
        items = validated_data.pop("items")
        prescription = Prescription.objects.create(**validated_data)
        PrescriptionItem.objects.bulk_create([PrescriptionItem(prescription=prescription, **item) for item in items])
        return prescription

    def update(self, instance, validated_data):
        items = validated_data.pop("items", None)
        for key, value in validated_data.items():
            setattr(instance, key, value)
        instance.save()
        if items is not None:
            instance.items.all().delete()
            PrescriptionItem.objects.bulk_create([PrescriptionItem(prescription=instance, **item) for item in items])
        return instance


class DispenseRequestSerializer(serializers.Serializer):
    item_id = serializers.UUIDField()
    quantity = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0.01"))
    batch_id = serializers.UUIDField()
    location_id = serializers.UUIDField()


class SupplierSerializer(serializers.ModelSerializer):
    class Meta:
        model = Supplier
        fields = "__all__"
        read_only_fields = ("id", "created_at")


class InventoryItemSerializer(serializers.ModelSerializer):
    suppliers = serializers.PrimaryKeyRelatedField(many=True, queryset=Supplier.objects.all(), required=False)
    class Meta:
        model = InventoryItem
        fields = "__all__"
        read_only_fields = ("id", "created_at", "updated_at")


class StockLocationSerializer(serializers.ModelSerializer):
    class Meta:
        model = StockLocation
        fields = "__all__"
        read_only_fields = ("id",)


class StockBatchSerializer(serializers.ModelSerializer):
    item_name = serializers.CharField(source="item.generic_name", read_only=True)
    sku = serializers.CharField(source="item.sku", read_only=True)
    class Meta:
        model = StockBatch
        fields = "__all__"
        read_only_fields = ("id", "received_at")


class StockMovementSerializer(serializers.ModelSerializer):
    item_name = serializers.CharField(source="batch.item.generic_name", read_only=True)
    sku = serializers.CharField(source="batch.item.sku", read_only=True)
    lot_number = serializers.CharField(source="batch.lot_number", read_only=True)
    location_name = serializers.CharField(source="location.name", read_only=True)
    actor_name = serializers.CharField(source="created_by.get_full_name", read_only=True)
    class Meta:
        model = StockMovement
        fields = ("id", "batch", "location", "kind", "quantity", "from_bucket", "to_bucket", "reason", "reference", "created_by", "created_at", "reverses", "item_name", "sku", "lot_number", "location_name", "actor_name")
        read_only_fields = fields


class PurchaseOrderLineSerializer(serializers.ModelSerializer):
    item_name = serializers.CharField(source="item.generic_name", read_only=True)
    class Meta:
        model = PurchaseOrderLine
        fields = ("id", "item", "item_name", "quantity", "unit_cost", "received_quantity")
        read_only_fields = ("id", "received_quantity")


class PurchaseOrderSerializer(serializers.ModelSerializer):
    lines = PurchaseOrderLineSerializer(many=True)
    supplier_name = serializers.CharField(source="supplier.name", read_only=True)
    class Meta:
        model = PurchaseOrder
        fields = "__all__"
        read_only_fields = ("id", "status", "created_by", "created_at")

    def validate(self, attrs):
        lines = attrs.get("lines", [])
        if not lines: raise serializers.ValidationError({"lines": "Add at least one order line."})
        if any(line["quantity"] <= 0 or line["unit_cost"] < 0 for line in lines):
            raise serializers.ValidationError({"lines": "Quantities must be positive and costs cannot be negative."})
        return attrs

    def create(self, validated_data):
        lines = validated_data.pop("lines")
        order = PurchaseOrder.objects.create(**validated_data)
        PurchaseOrderLine.objects.bulk_create([PurchaseOrderLine(order=order, **line) for line in lines])
        return order


class ReceiptLineInputSerializer(serializers.Serializer):
    order_line_id = serializers.UUIDField()
    quantity = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"))
    lot_number = serializers.CharField(max_length=100, trim_whitespace=True)
    expiry_date = serializers.DateField(required=False, allow_null=True)
    unit_cost = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0"))
    location_id = serializers.UUIDField()


class GoodsReceiptRequestSerializer(serializers.Serializer):
    invoice_reference = serializers.CharField(max_length=120, required=False, allow_blank=True)
    lines = ReceiptLineInputSerializer(many=True)


class StockAdjustmentRequestSerializer(serializers.ModelSerializer):
    class Meta:
        model = StockAdjustmentRequest
        fields = "__all__"
        read_only_fields = ("id", "status", "requested_by", "reviewed_by", "created_at", "reviewed_at")
    def validate(self, attrs):
        if attrs.get("quantity", 0) <= 0: raise serializers.ValidationError({"quantity": "Quantity must be greater than zero."})
        if attrs.get("from_bucket", "") == attrs.get("to_bucket", ""): raise serializers.ValidationError("Choose different source and destination buckets.")
        if not attrs.get("reason", "").strip(): raise serializers.ValidationError({"reason": "A reason is required."})
        return attrs


class InventoryAlertSerializer(serializers.ModelSerializer):
    item_name = serializers.CharField(source="item.generic_name", read_only=True)
    sku = serializers.CharField(source="item.sku", read_only=True)
    batch_lot = serializers.CharField(source="batch.lot_number", read_only=True, allow_null=True)
    location_name = serializers.CharField(source="location.name", read_only=True, allow_null=True)
    class Meta:
        model = InventoryAlert
        fields = ("id", "alert_key", "alert_type", "item", "batch", "location", "available_quantity", "reorder_level", "recommended_action", "active", "acknowledged_by", "acknowledged_at", "updated_at", "item_name", "sku", "batch_lot", "location_name")
        read_only_fields = fields


class StockCountLineInputSerializer(serializers.Serializer):
    batch_id = serializers.UUIDField()
    counted_quantity = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0"))


class StockCountLineSerializer(serializers.ModelSerializer):
    sku = serializers.CharField(source="batch.item.sku", read_only=True)
    item_name = serializers.CharField(source="batch.item.generic_name", read_only=True)
    lot_number = serializers.CharField(source="batch.lot_number", read_only=True)
    class Meta:
        model = StockCountLine
        fields = ("id", "batch", "sku", "item_name", "lot_number", "expected_quantity", "counted_quantity", "variance")
        read_only_fields = fields


class StockCountSerializer(serializers.ModelSerializer):
    lines = StockCountLineSerializer(many=True, read_only=True)
    location_name = serializers.CharField(source="location.name", read_only=True)
    class Meta:
        model = StockCount
        fields = "__all__"
        read_only_fields = ("id", "status", "counted_by", "reviewed_by", "created_at", "reviewed_at")


class StockCountRequestSerializer(serializers.Serializer):
    count_number = serializers.CharField(max_length=40)
    location_id = serializers.UUIDField()
    lines = StockCountLineInputSerializer(many=True)
    def validate_lines(self, lines):
        if not lines: raise serializers.ValidationError("Add at least one batch count.")
        ids=[x["batch_id"] for x in lines]
        if len(ids)!=len(set(ids)): raise serializers.ValidationError("Each batch can be counted once per location.")
        return lines


class EmployeeSerializer(serializers.ModelSerializer):
    manager_name = serializers.CharField(source="manager.legal_name", read_only=True)
    username = serializers.CharField(source="user.username", read_only=True)
    class Meta:
        model = Employee
        fields = "__all__"
        read_only_fields = ("id", "created_at", "updated_at")
    def validate(self,attrs):
        manager=attrs.get("manager",getattr(self.instance,"manager",None))
        if self.instance and manager and manager.pk==self.instance.pk: raise serializers.ValidationError({"manager":"An employee cannot manage themselves."})
        return attrs

class EmploymentHistorySerializer(serializers.ModelSerializer):
    class Meta:
        model = EmploymentHistory
        fields = "__all__"
        read_only_fields = ("id", "recorded_by", "created_at")

class EmployeeDocumentSerializer(serializers.ModelSerializer):
    uploaded_by_name = serializers.CharField(source="uploaded_by.username", read_only=True)
    class Meta:
        model = EmployeeDocument
        fields = ("id", "employee", "title", "document_type", "retention_until", "uploaded_by", "uploaded_by_name", "uploaded_at")
        read_only_fields = ("id", "uploaded_by", "uploaded_at")

class ShiftSerializer(serializers.ModelSerializer):
    class Meta:
        model = Shift
        fields = "__all__"
        read_only_fields = ("id",)

class RosterSerializer(serializers.ModelSerializer):
    employee_name = serializers.CharField(source="employee.legal_name", read_only=True)
    shift_name = serializers.CharField(source="shift.name", read_only=True)
    class Meta:
        model = RosterAssignment
        fields = "__all__"
        read_only_fields = ("id",)

class AttendancePeriodSerializer(serializers.ModelSerializer):
    class Meta:
        model = AttendancePeriod
        fields = "__all__"
        read_only_fields = ("id", "status", "finalized_by", "finalized_at")
    def validate(self,attrs):
        starts=attrs.get("starts_on"); ends=attrs.get("ends_on")
        if starts and ends and ends<starts: raise serializers.ValidationError({"ends_on":"End date must be on or after the start date."})
        if starts and ends and AttendancePeriod.objects.filter(starts_on__lte=ends,ends_on__gte=starts).exists(): raise serializers.ValidationError({"starts_on":"Attendance periods cannot overlap."})
        return attrs

class AttendanceRecordSerializer(serializers.ModelSerializer):
    employee_name = serializers.CharField(source="employee.legal_name", read_only=True)
    class Meta:
        model = AttendanceRecord
        fields = "__all__"
        read_only_fields = ("id", "source", "worked_minutes", "lateness_minutes", "early_departure_minutes", "review_status", "requested_by", "reviewed_by", "created_at")

class LeaveTypeSerializer(serializers.ModelSerializer):
    class Meta:
        model = LeaveType
        fields = "__all__"

class LeaveApplicationSerializer(serializers.ModelSerializer):
    employee_name = serializers.CharField(source="employee.legal_name", read_only=True)
    leave_type_name = serializers.CharField(source="leave_type.name", read_only=True)
    class Meta:
        model = LeaveApplication
        fields = "__all__"
        read_only_fields = ("id", "status", "requested_by", "reviewed_by", "reviewed_at", "created_at")
        extra_kwargs = {"employee": {"required": False}}
    def validate(self, attrs):
        starts=attrs.get("starts_on",getattr(self.instance,"starts_on",None)); ends=attrs.get("ends_on",getattr(self.instance,"ends_on",None))
        employee=attrs.get("employee",getattr(self.instance,"employee",None)); leave_type=attrs.get("leave_type",getattr(self.instance,"leave_type",None)); days=attrs.get("days",getattr(self.instance,"days",None))
        request=self.context.get("request")
        if not employee and request:
            employee=Employee.objects.filter(user=request.user).first()
            if employee: attrs["employee"]=employee
        if starts and ends and ends<starts: raise serializers.ValidationError({"ends_on":"End date must be on or after the start date."})
        if days is not None and days<=0: raise serializers.ValidationError({"days":"Requested leave days must be greater than zero."})
        if starts and ends and employee and LeaveApplication.objects.filter(employee=employee,status__in=("pending","approved"),starts_on__lte=ends,ends_on__gte=starts).exclude(pk=getattr(self.instance,"pk",None)).exists():
            raise serializers.ValidationError({"starts_on":"This employee already has overlapping leave."})
        if starts and employee and leave_type and days:
            used=LeaveApplication.objects.filter(employee=employee,leave_type=leave_type,status="approved",starts_on__year=starts.year).exclude(pk=getattr(self.instance,"pk",None)).aggregate(total=Sum("days"))["total"] or 0
            if float(used)+float(days)>float(leave_type.annual_allowance_days): raise serializers.ValidationError({"days":"Requested days exceed this leave type's remaining annual allowance."})
        return attrs

class PayrollComponentSerializer(serializers.ModelSerializer):
    class Meta:
        model = PayrollComponent
        fields = "__all__"
        read_only_fields = ("id", "approved_by", "approved_at")

class SalaryStructureSerializer(serializers.ModelSerializer):
    employee_name = serializers.CharField(source="employee.legal_name", read_only=True)
    class Meta:
        model = SalaryStructure
        fields = "__all__"
        read_only_fields = ("id", "recorded_by")
    def validate(self,attrs):
        employee=attrs.get("employee"); starts=attrs.get("effective_from"); ends=attrs.get("effective_to")
        if starts and ends and ends<starts: raise serializers.ValidationError({"effective_to":"End date must be on or after the effective date."})
        if employee and starts:
            for existing in SalaryStructure.objects.filter(employee=employee).exclude(pk=getattr(self.instance,"pk",None)):
                if existing.effective_from>=starts and (ends is None or existing.effective_from<=ends):
                    raise serializers.ValidationError({"effective_from":"Salary structures for one employee cannot overlap."})
                if existing.effective_from<starts and existing.effective_to and existing.effective_to>=starts:
                    raise serializers.ValidationError({"effective_from":"Salary structures for one employee cannot overlap."})
        return attrs

class PayrollLineSerializer(serializers.ModelSerializer):
    employee_name = serializers.CharField(source="employee.legal_name", read_only=True)
    employee_number = serializers.CharField(source="employee.employee_number", read_only=True)
    period_name = serializers.CharField(source="period.name", read_only=True)
    class Meta:
        model = PayrollLine
        fields = "__all__"
        read_only_fields = ("id", "period", "employee", "breakdown", "gross", "deductions", "employer_contributions", "net", "payment_status", "payment_method", "payment_reference")

class PayrollPeriodSerializer(serializers.ModelSerializer):
    lines = PayrollLineSerializer(many=True, read_only=True)
    prepared_by_name = serializers.CharField(source="prepared_by.username", read_only=True)
    class Meta:
        model = PayrollPeriod
        fields = "__all__"
        read_only_fields = ("id", "status", "prepared_by", "reviewed_by", "locked_at", "created_at")
