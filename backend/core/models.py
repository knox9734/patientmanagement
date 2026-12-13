import uuid
from decimal import Decimal
from django.conf import settings
from django.db import models


class Patient(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    patient_number = models.CharField(max_length=20, unique=True, editable=False)
    full_name = models.CharField(max_length=160)
    date_of_birth = models.DateField(null=True, blank=True)
    gender = models.CharField(max_length=40, blank=True)
    phone = models.CharField(max_length=30, blank=True, db_index=True)
    email = models.EmailField(blank=True)
    address = models.TextField(blank=True)
    emergency_contact = models.CharField(max_length=160, blank=True)
    allergies = models.TextField(blank=True)
    status = models.CharField(max_length=16, choices=[("active", "Active"), ("archived", "Archived")], default="active")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        permissions = [("archive_patient", "Can archive patient records")]

    def save(self, *args, **kwargs):
        if not self.patient_number:
            self.patient_number = "MC-" + uuid.uuid4().hex[:8].upper()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.patient_number} · {self.full_name}"


class Appointment(models.Model):
    STATUSES = [(x, x.replace("_", " ").title()) for x in (
        "booked", "confirmed", "checked_in", "in_progress", "completed", "cancelled", "no_show"
    )]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    patient = models.ForeignKey(Patient, on_delete=models.PROTECT, related_name="appointments")
    clinician = models.CharField(max_length=160)
    service = models.CharField(max_length=120, blank=True)
    starts_at = models.DateTimeField(db_index=True)
    ends_at = models.DateTimeField()
    reason = models.CharField(max_length=240, blank=True)
    notes = models.TextField(blank=True)
    cancellation_reason = models.CharField(max_length=240, blank=True)
    booking_source = models.CharField(max_length=40, default="front_desk")
    status = models.CharField(max_length=20, choices=STATUSES, default="booked")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="appointments_created")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["starts_at"]
        permissions = [("check_in_appointment", "Can check in appointments")]

    def __str__(self):
        return f"{self.patient} · {self.starts_at}"


class AuditEvent(models.Model):
    actor = models.CharField(max_length=160, blank=True)
    action = models.CharField(max_length=60)
    object_type = models.CharField(max_length=60)
    object_id = models.CharField(max_length=64, blank=True)
    summary = models.CharField(max_length=240, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        permissions = [("view_audit_events", "Can view audit events")]


def audit(user, action, obj=None, summary=""):
    AuditEvent.objects.create(
        actor=(user.get_username() if user and user.is_authenticated else "system"),
        action=action,
        object_type=obj.__class__.__name__ if obj is not None else "Authentication",
        object_id=str(getattr(obj, "pk", "")) if obj is not None else "",
        summary=summary[:240],
    )


class Encounter(models.Model):
    STATUSES = [("draft", "Draft"), ("signed", "Signed")]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    patient = models.ForeignKey(Patient, on_delete=models.PROTECT, related_name="encounters")
    appointment = models.OneToOneField(Appointment, on_delete=models.PROTECT, null=True, blank=True, related_name="encounter")
    clinician = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="clinical_encounters")
    supporting_staff = models.ManyToManyField(settings.AUTH_USER_MODEL, blank=True, related_name="supported_encounters")
    location = models.CharField(max_length=160, blank=True)
    chief_complaint = models.TextField(blank=True)
    history_present_illness = models.TextField(blank=True)
    medical_history = models.TextField(blank=True)
    surgical_history = models.TextField(blank=True)
    family_history = models.TextField(blank=True)
    social_history = models.TextField(blank=True)
    allergy_notes = models.TextField(blank=True)
    examination_findings = models.TextField(blank=True)
    assessment = models.TextField(blank=True)
    diagnosis_code = models.CharField(max_length=40, blank=True)
    plan = models.TextField(blank=True)
    advice = models.TextField(blank=True)
    follow_up_instructions = models.TextField(blank=True)
    referral = models.TextField(blank=True)
    clinical_notes = models.TextField(blank=True)
    administrative_notes = models.TextField(blank=True)
    status = models.CharField(max_length=12, choices=STATUSES, default="draft")
    signed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="signed_encounters")
    signed_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="encounters_created")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        permissions = [("sign_encounter", "Can sign clinical encounters"), ("amend_encounter", "Can amend signed encounters")]

    def save(self, *args, **kwargs):
        if self.pk and type(self).objects.filter(pk=self.pk, status="signed").exists():
            from django.core.exceptions import ValidationError
            raise ValidationError("Signed encounters are immutable; add an amendment instead.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        from django.core.exceptions import ValidationError
        if self.status == "signed":
            raise ValidationError("Signed encounters cannot be deleted.")
        return super().delete(*args, **kwargs)

    def __str__(self):
        return f"{self.patient.patient_number} · {self.created_at:%Y-%m-%d} · {self.status}"


class EncounterAmendment(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    encounter = models.ForeignKey(Encounter, on_delete=models.PROTECT, related_name="amendments")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="encounter_amendments")
    reason = models.TextField()
    changes = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]

    def save(self, *args, **kwargs):
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            from django.core.exceptions import ValidationError
            raise ValidationError("Amendments are immutable.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        from django.core.exceptions import ValidationError
        raise ValidationError("Amendments cannot be deleted.")


class Observation(models.Model):
    KINDS = [(x, x.replace("_", " ").title()) for x in (
        "blood_pressure", "pulse", "temperature", "respiratory_rate", "oxygen_saturation", "height", "weight", "pain_score", "other"
    )]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    encounter = models.ForeignKey(Encounter, on_delete=models.PROTECT, related_name="observations")
    kind = models.CharField(max_length=30, choices=KINDS)
    value = models.CharField(max_length=80)
    unit = models.CharField(max_length=30, blank=True)
    notes = models.CharField(max_length=240, blank=True)
    observed_at = models.DateTimeField()
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="observations_recorded")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["observed_at"]

    def __str__(self):
        return f"{self.kind}: {self.value} {self.unit}".strip()


class Prescription(models.Model):
    STATUSES = [(x, x.replace("_", " ").title()) for x in ("draft", "authorized", "partially_dispensed", "dispensed", "cancelled")]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    patient = models.ForeignKey(Patient, on_delete=models.PROTECT, related_name="prescriptions")
    encounter = models.ForeignKey(Encounter, on_delete=models.PROTECT, null=True, blank=True, related_name="prescriptions")
    prescriber = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="prescriptions_written")
    status = models.CharField(max_length=24, choices=STATUSES, default="draft")
    authorized_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancellation_reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        permissions = [("authorize_prescription", "Can authorize prescriptions"), ("cancel_prescription", "Can cancel prescriptions"), ("dispense_prescription", "Can dispense prescriptions")]

    def save(self, *args, **kwargs):
        if self.pk:
            existing = type(self).objects.filter(pk=self.pk).values("status", "patient_id", "encounter_id", "prescriber_id").first()
            if existing and existing["status"] != "draft":
                if any(existing[field] != getattr(self, field) for field in ("patient_id", "encounter_id", "prescriber_id")):
                    from django.core.exceptions import ValidationError
                    raise ValidationError("Authorized prescriptions are immutable; cancel and reissue to make a correction.")
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Rx · {self.patient.patient_number} · {self.status}"


class PrescriptionItem(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    prescription = models.ForeignKey(Prescription, on_delete=models.PROTECT, related_name="items")
    generic_name = models.CharField(max_length=160)
    brand_name = models.CharField(max_length=160, blank=True)
    strength = models.CharField(max_length=80, blank=True)
    dosage_form = models.CharField(max_length=80, blank=True)
    dose = models.CharField(max_length=80)
    route = models.CharField(max_length=80, blank=True)
    frequency = models.CharField(max_length=120)
    duration = models.CharField(max_length=80, blank=True)
    quantity = models.DecimalField(max_digits=10, decimal_places=2)
    quantity_unit = models.CharField(max_length=40, default="units")
    refills = models.PositiveSmallIntegerField(default=0)
    instructions = models.TextField(blank=True)

    class Meta:
        ordering = ["id"]

    def save(self, *args, **kwargs):
        if self.prescription_id and self.prescription.status != "draft":
            from django.core.exceptions import ValidationError
            raise ValidationError("Prescription items cannot be changed after authorization.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.prescription.status != "draft":
            from django.core.exceptions import ValidationError
            raise ValidationError("Prescription items cannot be changed after authorization.")
        return super().delete(*args, **kwargs)


class DispensingRecord(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    item = models.ForeignKey(PrescriptionItem, on_delete=models.PROTECT, related_name="dispensings")
    quantity = models.DecimalField(max_digits=10, decimal_places=2)
    batch_lot = models.CharField(max_length=100)
    stock_batch = models.ForeignKey("StockBatch", on_delete=models.PROTECT, null=True, blank=True, related_name="dispensing_records")
    stock_location = models.ForeignKey("StockLocation", on_delete=models.PROTECT, null=True, blank=True, related_name="dispensing_records")
    dispensed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="prescription_dispensings")
    dispensed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["dispensed_at"]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            from django.core.exceptions import ValidationError
            raise ValidationError("Dispensing records are immutable.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        from django.core.exceptions import ValidationError
        raise ValidationError("Dispensing records cannot be deleted; use a reversal in the inventory phase.")


class Supplier(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=180)
    supplier_code = models.CharField(max_length=40, unique=True)
    contact_name = models.CharField(max_length=160, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=40, blank=True)
    address = models.TextField(blank=True)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self): return self.name


class InventoryItem(models.Model):
    CATEGORIES = [(x, x.title()) for x in ("medicine", "consumable", "equipment", "other")]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sku = models.CharField(max_length=50, unique=True)
    barcode = models.CharField(max_length=80, blank=True, unique=True, null=True)
    generic_name = models.CharField(max_length=180)
    brand_name = models.CharField(max_length=180, blank=True)
    category = models.CharField(max_length=24, choices=CATEGORIES, default="medicine")
    description = models.TextField(blank=True)
    strength = models.CharField(max_length=80, blank=True)
    dosage_form = models.CharField(max_length=80, blank=True)
    pack_size = models.DecimalField(max_digits=10, decimal_places=2, default=1)
    unit = models.CharField(max_length=40, default="units")
    manufacturer = models.CharField(max_length=160, blank=True)
    registration_reference = models.CharField(max_length=100, blank=True)
    suppliers = models.ManyToManyField(Supplier, blank=True, related_name="items")
    reorder_level = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    minimum_stock = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    maximum_stock = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    preferred_reorder_quantity = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    storage_requirements = models.CharField(max_length=180, blank=True)
    handling_notes = models.TextField(blank=True)
    batch_tracking = models.BooleanField(default=True)
    expiry_tracking = models.BooleanField(default=True)
    controlled = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["generic_name", "brand_name"]

    def __str__(self): return f"{self.sku} · {self.generic_name}"


class StockLocation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.CharField(max_length=40, unique=True)
    name = models.CharField(max_length=140)
    description = models.CharField(max_length=240, blank=True)
    active = models.BooleanField(default=True)

    class Meta: ordering = ["name"]
    def __str__(self): return f"{self.code} · {self.name}"


class StockBatch(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    item = models.ForeignKey(InventoryItem, on_delete=models.PROTECT, related_name="batches")
    lot_number = models.CharField(max_length=100)
    expiry_date = models.DateField(null=True, blank=True)
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, null=True, blank=True, related_name="batches")
    unit_cost = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["expiry_date", "received_at"]
        constraints = [models.UniqueConstraint(fields=["item", "lot_number"], name="unique_inventory_item_lot")]

    def __str__(self): return f"{self.item.sku} · {self.lot_number}"


class StockMovement(models.Model):
    BUCKETS = [(x, x.replace("_", " ").title()) for x in ("available", "reserved", "quarantined", "damaged", "expired")]
    KINDS = [(x, x.replace("_", " ").title()) for x in ("receipt", "opening", "dispense", "issue", "transfer", "adjustment", "quarantine", "release", "damage", "expiry", "supplier_return", "department_issue", "patient_return", "department_return", "writeoff", "stock_count", "reversal")]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    batch = models.ForeignKey(StockBatch, on_delete=models.PROTECT, related_name="movements")
    location = models.ForeignKey(StockLocation, on_delete=models.PROTECT, related_name="movements")
    kind = models.CharField(max_length=30, choices=KINDS)
    quantity = models.DecimalField(max_digits=12, decimal_places=2)
    from_bucket = models.CharField(max_length=24, choices=BUCKETS, blank=True)
    to_bucket = models.CharField(max_length=24, choices=BUCKETS, blank=True)
    reason = models.CharField(max_length=240, blank=True)
    reference = models.CharField(max_length=120, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="stock_movements_created")
    created_at = models.DateTimeField(auto_now_add=True)
    reverses = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="reversed_by")

    class Meta: ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            from django.core.exceptions import ValidationError
            raise ValidationError("Posted stock movements are immutable; post a compensating movement.")
        if Decimal(str(self.quantity)) <= 0 or not (self.from_bucket or self.to_bucket) or self.from_bucket == self.to_bucket:
            from django.core.exceptions import ValidationError
            raise ValidationError("A stock movement needs a positive quantity and distinct source and destination buckets.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        from django.core.exceptions import ValidationError
        raise ValidationError("Posted stock movements cannot be deleted; post a reversal.")


class PurchaseOrder(models.Model):
    STATUSES = [(x, x.replace("_", " ").title()) for x in ("draft", "approved", "ordered", "partially_received", "received", "cancelled")]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order_number = models.CharField(max_length=40, unique=True)
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="purchase_orders")
    status = models.CharField(max_length=24, choices=STATUSES, default="draft")
    expected_date = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="purchase_orders_created")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        permissions = [("approve_purchase_order", "Can approve purchase orders")]
    def __str__(self): return self.order_number


class PurchaseOrderLine(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey(PurchaseOrder, on_delete=models.PROTECT, related_name="lines")
    item = models.ForeignKey(InventoryItem, on_delete=models.PROTECT, related_name="purchase_lines")
    quantity = models.DecimalField(max_digits=12, decimal_places=2)
    unit_cost = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    received_quantity = models.DecimalField(max_digits=12, decimal_places=2, default=0)


class GoodsReceipt(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey(PurchaseOrder, on_delete=models.PROTECT, related_name="receipts")
    invoice_reference = models.CharField(max_length=120, blank=True)
    received_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="goods_receipts")
    received_at = models.DateTimeField(auto_now_add=True)


class GoodsReceiptLine(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    receipt = models.ForeignKey(GoodsReceipt, on_delete=models.PROTECT, related_name="lines")
    order_line = models.ForeignKey(PurchaseOrderLine, on_delete=models.PROTECT, related_name="receipt_lines")
    batch = models.ForeignKey(StockBatch, on_delete=models.PROTECT, related_name="receipt_lines")
    location = models.ForeignKey(StockLocation, on_delete=models.PROTECT, related_name="receipt_lines")
    quantity = models.DecimalField(max_digits=12, decimal_places=2)


class StockAdjustmentRequest(models.Model):
    STATUSES = [(x, x.title()) for x in ("pending", "approved", "rejected")]
    KINDS = [(x, x.replace("_", " ").title()) for x in ("opening", "adjustment", "issue", "quarantine", "release", "damage", "expiry", "supplier_return", "department_issue", "writeoff", "stock_count")]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    batch = models.ForeignKey(StockBatch, on_delete=models.PROTECT, related_name="adjustment_requests")
    location = models.ForeignKey(StockLocation, on_delete=models.PROTECT, related_name="adjustment_requests")
    quantity = models.DecimalField(max_digits=12, decimal_places=2)
    kind = models.CharField(max_length=30, choices=KINDS, default="adjustment")
    from_bucket = models.CharField(max_length=24, blank=True)
    to_bucket = models.CharField(max_length=24, blank=True)
    reason = models.CharField(max_length=240)
    status = models.CharField(max_length=16, choices=STATUSES, default="pending")
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="stock_adjustments_requested")
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="stock_adjustments_reviewed")
    created_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        permissions = [("approve_stock_adjustment", "Can approve stock adjustments")]


class StockCount(models.Model):
    STATUSES = [(x, x.title()) for x in ("pending", "reconciled", "cancelled")]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    count_number = models.CharField(max_length=40, unique=True)
    location = models.ForeignKey(StockLocation, on_delete=models.PROTECT, related_name="stock_counts")
    status = models.CharField(max_length=16, choices=STATUSES, default="pending")
    counted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="stock_counts_created")
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="stock_counts_reviewed")
    created_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)


class StockCountLine(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    stock_count = models.ForeignKey(StockCount, on_delete=models.PROTECT, related_name="lines")
    batch = models.ForeignKey(StockBatch, on_delete=models.PROTECT, related_name="count_lines")
    expected_quantity = models.DecimalField(max_digits=12, decimal_places=2)
    counted_quantity = models.DecimalField(max_digits=12, decimal_places=2)
    variance = models.DecimalField(max_digits=12, decimal_places=2)


class InventoryAlert(models.Model):
    TYPES = [(x, x.replace("_", " ").title()) for x in ("low_stock", "out_of_stock", "near_expiry", "expired", "recall_quarantine")]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    alert_key = models.CharField(max_length=180, unique=True)
    alert_type = models.CharField(max_length=30, choices=TYPES)
    item = models.ForeignKey(InventoryItem, on_delete=models.PROTECT, related_name="alerts")
    batch = models.ForeignKey(StockBatch, on_delete=models.PROTECT, null=True, blank=True, related_name="alerts")
    location = models.ForeignKey(StockLocation, on_delete=models.PROTECT, null=True, blank=True, related_name="alerts")
    available_quantity = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    reorder_level = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    recommended_action = models.CharField(max_length=240)
    active = models.BooleanField(default=True)
    acknowledged_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="inventory_alerts_acknowledged")
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)


# Phase 5 workforce records. Payroll rules are deliberately data-driven; this
# application does not encode statutory rates for any jurisdiction.
class Employee(models.Model):
    STATUSES = [(x, x.replace("_", " ").title()) for x in ("active", "on_leave", "suspended", "resigned", "terminated")]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    employee_number = models.CharField(max_length=32, unique=True)
    legal_name = models.CharField(max_length=180)
    preferred_name = models.CharField(max_length=180, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=40, blank=True)
    address = models.TextField(blank=True)
    emergency_contact = models.CharField(max_length=180, blank=True)
    department = models.CharField(max_length=120)
    designation = models.CharField(max_length=120)
    employment_type = models.CharField(max_length=40, default="full_time")
    start_date = models.DateField()
    manager = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="direct_reports")
    status = models.CharField(max_length=20, choices=STATUSES, default="active")
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="employee_profile")
    onboarding_checklist = models.JSONField(default=list, blank=True)
    offboarding_checklist = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["legal_name"]
        permissions = [("view_employee_private", "Can view private employee records")]

    def __str__(self): return f"{self.employee_number} · {self.legal_name}"


class EmploymentHistory(models.Model):
    KINDS = [(x, x.title()) for x in ("job", "salary", "contract")]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="history")
    kind = models.CharField(max_length=16, choices=KINDS)
    effective_from = models.DateField()
    effective_to = models.DateField(null=True, blank=True)
    details = models.JSONField(default=dict)
    reason = models.CharField(max_length=240, blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="employment_history_recorded")
    created_at = models.DateTimeField(auto_now_add=True)


class EmployeeDocument(models.Model):
    """Private metadata only; physical files are not exposed through public media URLs."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="documents")
    title = models.CharField(max_length=160)
    document_type = models.CharField(max_length=60)
    storage_key = models.CharField(max_length=240)
    retention_until = models.DateField(null=True, blank=True)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="employee_documents_uploaded")
    uploaded_at = models.DateTimeField(auto_now_add=True)


class Shift(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=100, unique=True)
    starts_at = models.TimeField()
    ends_at = models.TimeField()
    working_days = models.JSONField(default=list)
    grace_minutes = models.PositiveSmallIntegerField(default=0)
    break_minutes = models.PositiveSmallIntegerField(default=0)
    active = models.BooleanField(default=True)


class RosterAssignment(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="roster")
    shift = models.ForeignKey(Shift, on_delete=models.PROTECT, related_name="assignments")
    work_date = models.DateField()
    holiday = models.BooleanField(default=False)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["employee", "work_date"], name="unique_employee_roster_day")]


class AttendancePeriod(models.Model):
    STATUSES = [("open", "Open"), ("finalized", "Finalized")]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=80, unique=True)
    starts_on = models.DateField()
    ends_on = models.DateField()
    status = models.CharField(max_length=12, choices=STATUSES, default="open")
    finalized_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="attendance_periods_finalized")
    finalized_at = models.DateTimeField(null=True, blank=True)


class AttendanceRecord(models.Model):
    STATUSES = [(x, x.replace("_", " ").title()) for x in ("present", "absent", "leave", "exception")]
    SOURCES = [(x, x.title()) for x in ("web", "manual", "device_import")]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="attendance")
    work_date = models.DateField()
    period = models.ForeignKey(AttendancePeriod, on_delete=models.PROTECT, null=True, blank=True, related_name="records")
    shift = models.ForeignKey(Shift, on_delete=models.PROTECT, null=True, blank=True, related_name="attendance")
    clock_in = models.DateTimeField(null=True, blank=True)
    clock_out = models.DateTimeField(null=True, blank=True)
    source = models.CharField(max_length=20, choices=SOURCES, default="web")
    status = models.CharField(max_length=16, choices=STATUSES, default="present")
    worked_minutes = models.PositiveIntegerField(default=0)
    overtime_minutes = models.PositiveIntegerField(default=0)
    lateness_minutes = models.PositiveIntegerField(default=0)
    early_departure_minutes = models.PositiveIntegerField(default=0)
    exception_reason = models.CharField(max_length=240, blank=True)
    review_status = models.CharField(max_length=16, default="none")
    pending_correction = models.JSONField(null=True, blank=True)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="attendance_changes_requested")
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="attendance_changes_reviewed")
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering = ["-work_date"]
        constraints = [models.UniqueConstraint(fields=["employee", "work_date"], name="unique_employee_attendance_day")]


class LeaveType(models.Model):
    name = models.CharField(max_length=80, unique=True)
    annual_allowance_days = models.DecimalField(max_digits=7, decimal_places=2, default=0)
    paid = models.BooleanField(default=True)
    active = models.BooleanField(default=True)


class LeaveApplication(models.Model):
    STATUSES = [(x, x.title()) for x in ("pending", "approved", "rejected", "cancelled")]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="leave_applications")
    leave_type = models.ForeignKey(LeaveType, on_delete=models.PROTECT, related_name="applications")
    starts_on = models.DateField()
    ends_on = models.DateField()
    days = models.DecimalField(max_digits=7, decimal_places=2)
    reason = models.CharField(max_length=240, blank=True)
    status = models.CharField(max_length=16, choices=STATUSES, default="pending")
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="leave_requested")
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="leave_reviewed")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class PayrollComponent(models.Model):
    KINDS = [(x, x.title()) for x in ("earning", "deduction", "employer_contribution")]
    name = models.CharField(max_length=120, unique=True)
    kind = models.CharField(max_length=24, choices=KINDS)
    calculation = models.CharField(max_length=20, choices=[("fixed", "Fixed"), ("percent", "Percent"), ("hourly", "Hourly")], default="fixed")
    taxable = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    statutory = models.BooleanField(default=False)
    effective_from = models.DateField()
    effective_to = models.DateField(null=True, blank=True)
    rate = models.DecimalField(max_digits=9, decimal_places=4, default=0)
    source_version = models.CharField(max_length=120, blank=True)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="payroll_rules_approved")
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        permissions = [("approve_payrollcomponent", "Can approve payroll components")]


class SalaryStructure(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="salary_structures")
    effective_from = models.DateField()
    effective_to = models.DateField(null=True, blank=True)
    basic_salary = models.DecimalField(max_digits=12, decimal_places=2)
    components = models.JSONField(default=dict, blank=True)  # component name -> monthly amount/input
    currency = models.CharField(max_length=3, default="LKR")
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="salary_structures_recorded")


class PayrollPeriod(models.Model):
    STATUSES = [(x, x.title()) for x in ("draft", "review", "approved", "locked", "paid")]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=80, unique=True)
    starts_on = models.DateField()
    ends_on = models.DateField()
    payment_date = models.DateField(null=True, blank=True)
    frequency = models.CharField(max_length=24, default="monthly")
    status = models.CharField(max_length=16, choices=STATUSES, default="draft")
    prepared_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="payroll_periods_prepared")
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="payroll_periods_reviewed")
    locked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class PayrollLine(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    period = models.ForeignKey(PayrollPeriod, on_delete=models.PROTECT, related_name="lines")
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="payroll_lines")
    breakdown = models.JSONField(default=dict)
    gross = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    deductions = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    employer_contributions = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    net = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    payment_status = models.CharField(max_length=16, default="pending")
    payment_method = models.CharField(max_length=40, blank=True)
    payment_reference = models.CharField(max_length=120, blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["period", "employee"], name="unique_payroll_employee_period")]
