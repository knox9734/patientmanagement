import uuid
from datetime import timedelta
from decimal import Decimal
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone
from rest_framework import filters, status, viewsets
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework_simplejwt.views import TokenObtainPairView
from .auth import LoginSerializer
from .models import Appointment, AuditEvent, Patient, Employee, audit
from .permissions import AuditPermission, DashboardPermission, ModulePermission
from .serializers import AppointmentSerializer, PatientSerializer


class LoginView(TokenObtainPairView):
    serializer_class = LoginSerializer
    throttle_classes = [AnonRateThrottle]


class LogoutView(APIView):
    permission_classes = [IsAuthenticated]
    def post(self, request):
        token = request.data.get("refresh", "")
        try:
            RefreshToken(token).blacklist()
        except Exception:
            return Response({"detail": "Invalid refresh token."}, status=status.HTTP_400_BAD_REQUEST)
        audit(request.user, "logout", summary="User signed out")
        return Response(status=status.HTTP_205_RESET_CONTENT)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def current_user(request):
    user = request.user
    return Response({"id": user.pk, "username": user.get_username(),
        "display_name": user.get_full_name() or user.get_username(),
        "roles": list(user.groups.values_list("name", flat=True)), "is_admin": user.is_superuser,
        "has_employee_profile": Employee.objects.filter(user=user).exists()})


class PatientViewSet(viewsets.ModelViewSet):
    serializer_class = PatientSerializer
    queryset = Patient.objects.filter(status="active").order_by("full_name")
    filter_backends = [filters.SearchFilter]
    search_fields = ["full_name", "patient_number", "phone", "email"]
    permission_classes = [ModulePermission]
    permission_model = Patient

    def get_queryset(self):
        if self.request.user.is_superuser and self.request.query_params.get("include_archived") == "true":
            return Patient.objects.all().order_by("full_name")
        return super().get_queryset()
    http_method_names = ["get", "post", "patch", "put", "head", "options"]

    @action(detail=False, methods=["get"], url_path="possible_duplicates")
    def possible_duplicates(self, request):
        name = request.query_params.get("name", "").strip()
        phone = request.query_params.get("phone", "").strip()
        if not name and not phone:
            return Response([])
        match = Q()
        if name:
            match |= Q(full_name__iexact=name)
        if phone:
            match |= Q(phone__iexact=phone)
        patients = Patient.objects.filter(status="active").filter(match).order_by("full_name")[:5]
        return Response([{"id": p.pk, "patient_number": p.patient_number, "full_name": p.full_name,
            "phone": p.phone} for p in patients])

    @action(detail=True, methods=["get"])
    def timeline(self, request, pk=None):
        if not user_has_role(request.user, "Clinician"):
            return Response({"detail": "Clinical history is available only to authorized clinicians."}, status=status.HTTP_403_FORBIDDEN)
        patient = self.get_object()
        encounters = Encounter.objects.filter(patient=patient).select_related("patient", "clinician", "signed_by").prefetch_related("amendments", "observations")
        prescriptions = Prescription.objects.filter(patient=patient).prefetch_related("items__dispensings")
        if not request.user.is_superuser:
            encounters = encounters.filter(clinician=request.user)
            prescriptions = prescriptions.filter(prescriber=request.user)
        timeline = [{"kind":"encounter", "date":e.created_at, "record":EncounterSerializer(e, context={"request":request}).data} for e in encounters]
        timeline += [{"kind":"prescription", "date":p.created_at, "record":PrescriptionSerializer(p, context={"request":request}).data} for p in prescriptions]
        timeline.sort(key=lambda item: item["date"], reverse=True)
        audit(request.user, "patient_timeline_viewed", patient, "Patient clinical timeline viewed")
        return Response(timeline)

    @action(detail=True, methods=["post"])
    def archive(self, request, pk=None):
        reason = request.data.get("reason", "").strip()
        if not reason:
            return Response({"reason": "A reason is required to archive a patient record."}, status=status.HTTP_400_BAD_REQUEST)
        patient = self.get_object()
        patient.status = "archived"
        patient.save(update_fields=["status", "updated_at"])
        audit(request.user, "patient_archived", patient, f"Patient record archived: {reason[:180]}")
        return Response({"status": "archived"})

    def perform_create(self, serializer):
        patient = serializer.save()
        audit(self.request.user, "patient_created", patient, "Patient record created")

    def perform_update(self, serializer):
        patient = serializer.save()
        audit(self.request.user, "patient_updated", patient, "Patient record updated")


class AppointmentViewSet(viewsets.ModelViewSet):
    serializer_class = AppointmentSerializer
    queryset = Appointment.objects.select_related("patient", "created_by").all()
    filter_backends = [filters.SearchFilter]
    search_fields = ["patient__full_name", "patient__patient_number", "clinician", "service"]
    permission_classes = [ModulePermission]
    permission_model = Appointment
    http_method_names = ["get", "post", "patch", "put", "head", "options"]

    def get_queryset(self):
        qs = super().get_queryset()
        day = self.request.query_params.get("date")
        if day:
            qs = qs.filter(starts_at__date=day)
        status_filter = self.request.query_params.get("status")
        if status_filter:
            qs = qs.filter(status=status_filter)
        clinician = self.request.query_params.get("clinician")
        if clinician:
            qs = qs.filter(clinician__icontains=clinician)
        return qs

    def perform_create(self, serializer):
        appointment = serializer.save(created_by=self.request.user)
        audit(self.request.user, "appointment_booked", appointment, "Appointment booked")

    def perform_update(self, serializer):
        old_status = self.get_object().status
        appointment = serializer.save()
        audit(self.request.user, "appointment_updated", appointment,
              "Appointment status changed" if old_status != appointment.status else "Appointment details updated")

    @action(detail=True, methods=["post"])
    def check_in(self, request, pk=None):
        appointment = self.get_object()
        if appointment.status not in ("booked", "confirmed"):
            return Response({"detail": "Only booked or confirmed appointments can be checked in."}, status=status.HTTP_400_BAD_REQUEST)
        appointment.status = "checked_in"
        appointment.save(update_fields=["status"])
        audit(request.user, "appointment_checked_in", appointment, "Patient checked in")
        return Response(self.get_serializer(appointment).data)


class AuditEventViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = AuditEvent.objects.all()
    permission_classes = [AuditPermission]
    serializer_class = None

    def list(self, request, *args, **kwargs):
        events = self.get_queryset()[:200]
        return Response([{"id": e.pk, "actor": e.actor, "action": e.action, "object_type": e.object_type,
            "object_id": e.object_id, "summary": e.summary, "created_at": e.created_at} for e in events])

    def retrieve(self, request, *args, **kwargs):
        event = self.get_object()
        return Response({"id": event.pk, "actor": event.actor, "action": event.action,
            "object_type": event.object_type, "object_id": event.object_id,
            "summary": event.summary, "created_at": event.created_at})


@api_view(["GET"])
@permission_classes([DashboardPermission])
def dashboard(request):
    from .reporting import date_window, summary_data
    start, end, error = date_window(request.query_params)
    if error:
        return Response({"detail": error}, status=400)
    return Response(summary_data(request.user, start, end))

from decimal import Decimal
from django.db import transaction
from django.db.models import Sum
from .models import Encounter, EncounterAmendment, Observation, Prescription, PrescriptionItem, DispensingRecord
from .permissions import ClinicalPermission, PrescriptionPermission
from .serializers import (
    EncounterSerializer, EncounterAmendmentSerializer, ObservationSerializer,
    PrescriptionSerializer, DispenseRequestSerializer,
    SupplierSerializer, InventoryItemSerializer, StockLocationSerializer,
    StockBatchSerializer, StockMovementSerializer, PurchaseOrderSerializer,
    GoodsReceiptRequestSerializer, StockAdjustmentRequestSerializer, InventoryAlertSerializer,
    StockCountSerializer, StockCountRequestSerializer,
)
from .models import (Supplier, InventoryItem, StockLocation, StockBatch, StockMovement,
    PurchaseOrder, PurchaseOrderLine, GoodsReceipt, GoodsReceiptLine, InventoryAlert,
    StockAdjustmentRequest, StockCount, StockCountLine)
from .permissions import InventoryPermission


def user_has_role(user, *names):
    return bool(user and user.is_authenticated and (user.is_superuser or user.groups.filter(name__in=names).exists()))


class EncounterViewSet(viewsets.ModelViewSet):
    serializer_class = EncounterSerializer
    permission_classes = [ClinicalPermission]
    queryset = Encounter.objects.select_related("patient", "appointment", "clinician", "signed_by", "created_by").prefetch_related("supporting_staff", "amendments", "observations")
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        user = self.request.user
        if user.is_superuser:
            qs = self.queryset
        elif user_has_role(user, "Clinician"):
            qs = self.queryset.filter(clinician=user)
        elif user_has_role(user, "Nurse / Assistant"):
            qs = self.queryset.filter(supporting_staff=user)
        else:
            return self.queryset.none()
        patient_id = self.request.query_params.get("patient")
        if patient_id: qs = qs.filter(patient_id=patient_id)
        encounter_status = self.request.query_params.get("status")
        if encounter_status: qs = qs.filter(status=encounter_status)
        return qs

    def perform_create(self, serializer):
        encounter = serializer.save(clinician=self.request.user, created_by=self.request.user)
        audit(self.request.user, "encounter_created", encounter, "Clinical encounter draft created")

    def perform_update(self, serializer):
        encounter = serializer.save()
        audit(self.request.user, "encounter_updated", encounter, "Clinical encounter draft updated")

    def retrieve(self, request, *args, **kwargs):
        encounter = self.get_object()
        audit(request.user, "encounter_viewed", encounter, "Clinical encounter viewed")
        return Response(self.get_serializer(encounter).data)

    def list(self, request, *args, **kwargs):
        audit(request.user, "encounter_list_viewed", summary="Clinical encounter list viewed")
        return super().list(request, *args, **kwargs)

    @action(detail=True, methods=["post"])
    def sign(self, request, pk=None):
        encounter = self.get_object()
        if encounter.status != "draft":
            return Response({"detail": "Only draft encounters can be signed."}, status=status.HTTP_400_BAD_REQUEST)
        missing = [name for name in ("chief_complaint", "assessment", "plan") if not getattr(encounter, name).strip()]
        if missing:
            return Response({"detail": "Complete chief complaint, assessment, and plan before signing.", "required_fields": missing}, status=status.HTTP_400_BAD_REQUEST)
        encounter.status = "signed"
        encounter.signed_by = request.user
        encounter.signed_at = timezone.now()
        encounter.save(update_fields=["status", "signed_by", "signed_at", "updated_at"])
        audit(request.user, "encounter_signed", encounter, "Clinical encounter signed")
        return Response(self.get_serializer(encounter).data)

    @action(detail=True, methods=["get", "post"])
    def amendments(self, request, pk=None):
        encounter = self.get_object()
        if request.method == "GET":
            audit(request.user, "encounter_amendments_viewed", encounter, "Encounter amendments viewed")
            return Response(EncounterAmendmentSerializer(encounter.amendments.select_related("author").all(), many=True).data)
        if encounter.status != "signed":
            return Response({"detail": "Amendments are only added to signed encounters."}, status=status.HTTP_400_BAD_REQUEST)
        reason = str(request.data.get("reason", "")).strip()
        changes = request.data.get("changes")
        amendable = {"chief_complaint", "history_present_illness", "medical_history", "surgical_history", "family_history", "social_history", "allergy_notes", "examination_findings", "assessment", "diagnosis_code", "plan", "advice", "follow_up_instructions", "referral", "clinical_notes", "administrative_notes"}
        if not reason or not isinstance(changes, dict) or not changes:
            return Response({"detail": "Provide a reason and at least one field correction."}, status=status.HTTP_400_BAD_REQUEST)
        if set(changes) - amendable or not all(isinstance(value, str) for value in changes.values()):
            return Response({"detail": "Amendment contains unsupported fields."}, status=status.HTTP_400_BAD_REQUEST)
        amendment = EncounterAmendment.objects.create(encounter=encounter, author=request.user, reason=reason, changes=changes)
        audit(request.user, "encounter_amended", encounter, "Signed encounter amendment added")
        return Response(EncounterAmendmentSerializer(amendment).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["get", "post"])
    def observations(self, request, pk=None):
        encounter = self.get_object()
        if request.method == "GET":
            audit(request.user, "observations_viewed", encounter, "Encounter observations viewed")
            return Response(ObservationSerializer(encounter.observations.select_related("recorded_by").all(), many=True).data)
        serializer = ObservationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        observation = serializer.save(encounter=encounter, recorded_by=request.user)
        audit(request.user, "observation_recorded", encounter, "Clinical observation recorded")
        return Response(ObservationSerializer(observation).data, status=status.HTTP_201_CREATED)


class PrescriptionViewSet(viewsets.ModelViewSet):
    serializer_class = PrescriptionSerializer
    permission_classes = [PrescriptionPermission]
    queryset = Prescription.objects.select_related("patient", "encounter", "prescriber").prefetch_related("items__dispensings__dispensed_by")
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        user = self.request.user
        if user.is_superuser:
            qs = self.queryset
        elif user_has_role(user, "Clinician"):
            qs = self.queryset.filter(prescriber=user)
        elif user_has_role(user, "Pharmacist"):
            qs = self.queryset.filter(status__in=("authorized", "partially_dispensed"))
        else:
            return self.queryset.none()
        status_filter = self.request.query_params.get("status")
        if status_filter and user_has_role(user, "Clinician"):
            qs = qs.filter(status=status_filter)
        patient_id = self.request.query_params.get("patient")
        if patient_id and user_has_role(user, "Clinician"):
            qs = qs.filter(patient_id=patient_id)
        return qs

    def perform_create(self, serializer):
        prescription = serializer.save(prescriber=self.request.user)
        audit(self.request.user, "prescription_created", prescription, "Prescription draft created")

    def perform_update(self, serializer):
        prescription = serializer.save()
        audit(self.request.user, "prescription_updated", prescription, "Prescription draft updated")

    def retrieve(self, request, *args, **kwargs):
        prescription = self.get_object()
        audit(request.user, "prescription_viewed", prescription, "Prescription viewed")
        return Response(self.get_serializer(prescription).data)

    def list(self, request, *args, **kwargs):
        audit(request.user, "prescription_queue_viewed", summary="Prescription list or dispensing queue viewed")
        return super().list(request, *args, **kwargs)

    @action(detail=True, methods=["post"])
    def authorize(self, request, pk=None):
        prescription=self.get_object()
        if not request.user.is_superuser and prescription.prescriber_id != request.user.pk: return Response({"detail":"Only the prescribing clinician can authorize this prescription."},status=403)
        if prescription.status != "draft": return Response({"detail":"Only draft prescriptions can be authorized."},status=400)
        if not prescription.items.exists(): return Response({"detail":"Add at least one medicine before authorization."},status=400)
        prescription.status="authorized"; prescription.authorized_at=timezone.now(); prescription.save(update_fields=["status","authorized_at","updated_at"])
        audit(request.user,"prescription_authorized",prescription,"Prescription authorized")
        return Response(self.get_serializer(prescription).data)

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        prescription=self.get_object(); reason=str(request.data.get("reason","")).strip()
        if not request.user.is_superuser and prescription.prescriber_id != request.user.pk: return Response({"detail":"Only the prescribing clinician can cancel this prescription."},status=403)
        if not reason: return Response({"reason":"A cancellation reason is required."},status=400)
        if prescription.status not in ("draft","authorized"): return Response({"detail":"A partially or fully dispensed prescription cannot be cancelled."},status=400)
        prescription.status="cancelled"; prescription.cancelled_at=timezone.now(); prescription.cancellation_reason=reason; prescription.save(update_fields=["status","cancelled_at","cancellation_reason","updated_at"])
        audit(request.user,"prescription_cancelled",prescription,"Prescription cancelled with reason")
        return Response(self.get_serializer(prescription).data)

    @action(detail=True, methods=["post"])
    def dispense(self, request, pk=None):
        prescription=self.get_object()
        if prescription.status not in ("authorized","partially_dispensed"): return Response({"detail":"Only authorized prescriptions can be dispensed."},status=400)
        serializer=DispenseRequestSerializer(data=request.data); serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                item=prescription.items.get(pk=serializer.validated_data["item_id"])
                batch=StockBatch.objects.select_related("item").get(pk=serializer.validated_data["batch_id"])
                location=StockLocation.objects.get(pk=serializer.validated_data["location_id"],active=True)
                quantity=serializer.validated_data["quantity"]
                if batch.item.generic_name.casefold()!=item.generic_name.casefold() or (item.strength and batch.item.strength.casefold()!=item.strength.casefold()) or (item.dosage_form and batch.item.dosage_form.casefold()!=item.dosage_form.casefold()):
                    return Response({"batch_id":"Selected stock does not match the prescribed medicine."},status=400)
                if batch.expiry_date and batch.expiry_date < timezone.localdate(): return Response({"batch_id":"Expired stock cannot be dispensed."},status=400)
                dispensed=item.dispensings.aggregate(total=Sum("quantity"))["total"] or Decimal("0")
                if dispensed+quantity>item.quantity: return Response({"quantity":"Dispensing would exceed the authorized quantity."},status=400)
                post_stock_movement(batch=batch,location=location,kind="dispense",quantity=quantity,from_bucket="available",reason="Prescription dispensing",reference=str(prescription.pk),actor=request.user)
                DispensingRecord.objects.create(item=item,quantity=quantity,batch_lot=batch.lot_number,stock_batch=batch,stock_location=location,dispensed_by=request.user)
                all_complete=all((line.dispensings.aggregate(total=Sum("quantity"))["total"] or Decimal("0"))>=line.quantity for line in prescription.items.all())
                prescription.status="dispensed" if all_complete else "partially_dispensed"; prescription.save(update_fields=["status","updated_at"])
        except PrescriptionItem.DoesNotExist: return Response({"item_id":"This medicine is not on the prescription."},status=400)
        except StockBatch.DoesNotExist: return Response({"batch_id":"Stock batch not found."},status=400)
        except StockLocation.DoesNotExist: return Response({"location_id":"Active stock location not found."},status=400)
        except ValueError as exc: return Response({"detail":str(exc)},status=400)
        audit(request.user,"prescription_dispensed",prescription,"Prescription quantity dispensed from stock")
        return Response(self.get_serializer(prescription).data)


def stock_bucket_balance(batch, location, bucket):
    rows = StockMovement.objects.filter(batch=batch, location=location)
    incoming = rows.filter(to_bucket=bucket).aggregate(total=Sum("quantity"))["total"] or Decimal("0")
    outgoing = rows.filter(from_bucket=bucket).aggregate(total=Sum("quantity"))["total"] or Decimal("0")
    return incoming - outgoing


def post_stock_movement(*, batch, location, kind, quantity, from_bucket="", to_bucket="", reason="", reference="", actor=None, reverses=None):
    quantity = Decimal(str(quantity))
    if quantity <= 0: raise ValueError("Quantity must be greater than zero.")
    if from_bucket and stock_bucket_balance(batch, location, from_bucket) < quantity:
        raise ValueError("The requested movement exceeds the quantity in the source stock bucket.")
    return StockMovement.objects.create(batch=batch, location=location, kind=kind, quantity=quantity,
        from_bucket=from_bucket, to_bucket=to_bucket, reason=reason, reference=reference,
        created_by=actor, reverses=reverses)


class InventoryItemViewSet(viewsets.ModelViewSet):
    queryset = InventoryItem.objects.prefetch_related("suppliers").all()
    serializer_class = InventoryItemSerializer
    permission_classes = [InventoryPermission]
    http_method_names = ["get", "post", "patch", "head", "options"]
    def perform_create(self, serializer):
        item = serializer.save(); audit(self.request.user, "inventory_item_created", item, "Inventory catalogue item created")
    def perform_update(self, serializer):
        item = serializer.save(); audit(self.request.user, "inventory_item_updated", item, "Inventory catalogue item updated")


class SupplierViewSet(viewsets.ModelViewSet):
    queryset = Supplier.objects.all(); serializer_class = SupplierSerializer
    permission_classes = [InventoryPermission]
    http_method_names = ["get", "post", "patch", "head", "options"]
    def perform_create(self, serializer):
        supplier = serializer.save(); audit(self.request.user, "supplier_created", supplier, "Supplier record created")


class StockLocationViewSet(viewsets.ModelViewSet):
    queryset = StockLocation.objects.all(); serializer_class = StockLocationSerializer
    permission_classes = [InventoryPermission]
    http_method_names = ["get", "post", "patch", "head", "options"]
    def perform_create(self, serializer):
        location = serializer.save(); audit(self.request.user, "stock_location_created", location, "Stock location created")


class StockBatchViewSet(viewsets.ModelViewSet):
    queryset = StockBatch.objects.select_related("item", "supplier").all()
    serializer_class = StockBatchSerializer
    permission_classes = [InventoryPermission]
    http_method_names = ["get", "post", "head", "options"]
    def perform_create(self, serializer):
        batch = serializer.save(); audit(self.request.user, "stock_batch_created", batch, "Stock batch metadata created")


class PurchaseOrderViewSet(viewsets.ModelViewSet):
    queryset = PurchaseOrder.objects.select_related("supplier", "created_by").prefetch_related("lines__item")
    serializer_class = PurchaseOrderSerializer
    permission_classes = [InventoryPermission]
    approval_permission = "approve_purchase_order"
    http_method_names = ["get", "post", "head", "options"]
    def perform_create(self, serializer):
        order = serializer.save(created_by=self.request.user); audit(self.request.user, "purchase_order_created", order, "Purchase order draft created")

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        po=self.get_object()
        if po.status!="draft": return Response({"detail":"Only draft purchase orders can be approved."},status=400)
        po.status="approved"; po.save(update_fields=["status"])
        audit(request.user,"purchase_order_approved",po,"Purchase order approved for placement")
        return Response(self.get_serializer(po).data)

    @action(detail=True, methods=["post"])
    def order(self, request, pk=None):
        po = self.get_object()
        if po.status != "approved": return Response({"detail":"A manager must approve this order before placement."}, status=400)
        po.status = "ordered"; po.save(update_fields=["status"])
        audit(request.user, "purchase_order_placed", po, "Purchase order placed with supplier")
        return Response(self.get_serializer(po).data)

    @action(detail=True, methods=["post"])
    def receive(self, request, pk=None):
        po = self.get_object()
        if po.status not in ("ordered", "partially_received"):
            return Response({"detail":"Only placed purchase orders can receive goods."}, status=400)
        serializer = GoodsReceiptRequestSerializer(data=request.data); serializer.is_valid(raise_exception=True)
        if not serializer.validated_data["lines"]: return Response({"lines":"Add at least one received line."}, status=400)
        try:
            with transaction.atomic():
                receipt = GoodsReceipt.objects.create(order=po, invoice_reference=serializer.validated_data.get("invoice_reference", ""), received_by=request.user)
                for incoming in serializer.validated_data["lines"]:
                    line = PurchaseOrderLine.objects.select_for_update().select_related("item").get(pk=incoming["order_line_id"], order=po)
                    if line.received_quantity + incoming["quantity"] > line.quantity:
                        raise ValueError("Received quantity exceeds the ordered quantity.")
                    location = StockLocation.objects.get(pk=incoming["location_id"], active=True)
                    item = line.item
                    expiry = incoming.get("expiry_date")
                    if item.expiry_tracking and not expiry: raise ValueError(f"An expiry date is required for {item.sku}.")
                    if expiry and expiry < timezone.localdate(): raise ValueError("Expired stock cannot be received into available inventory.")
                    batch, created = StockBatch.objects.get_or_create(item=item, lot_number=incoming["lot_number"], defaults={"expiry_date":expiry,"supplier":po.supplier,"unit_cost":incoming["unit_cost"]})
                    if not created and (batch.expiry_date != expiry or batch.supplier_id != po.supplier_id): raise ValueError("Existing lot metadata does not match this receipt.")
                    receipt_line = GoodsReceiptLine.objects.create(receipt=receipt, order_line=line, batch=batch, location=location, quantity=incoming["quantity"])
                    post_stock_movement(batch=batch, location=location, kind="receipt", quantity=incoming["quantity"], to_bucket="available", reason="Goods received", reference=f"{po.order_number}/{receipt.pk}", actor=request.user)
                    line.received_quantity += incoming["quantity"]; line.save(update_fields=["received_quantity"])
                po.refresh_from_db()
                all_lines = list(po.lines.all())
                po.status = "received" if all(line.received_quantity >= line.quantity for line in all_lines) else "partially_received"
                po.save(update_fields=["status"])
        except (ValueError, StockLocation.DoesNotExist, PurchaseOrderLine.DoesNotExist) as exc:
            return Response({"detail":str(exc)}, status=400)
        audit(request.user, "goods_received", po, "Goods receipt posted to stock ledger")
        return Response({"receipt_id":str(receipt.pk), "purchase_order":self.get_serializer(po).data}, status=201)


class StockAdjustmentViewSet(viewsets.ModelViewSet):
    queryset = StockAdjustmentRequest.objects.select_related("batch__item", "location", "requested_by", "reviewed_by").all()
    serializer_class = StockAdjustmentRequestSerializer
    permission_classes = [InventoryPermission]
    http_method_names = ["get", "post", "head", "options"]
    def perform_create(self, serializer):
        request_obj = serializer.save(requested_by=self.request.user); audit(self.request.user, "stock_adjustment_requested", request_obj, f"Adjustment awaiting review: {request_obj.reason}")

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        adjustment = self.get_object()
        if adjustment.status != "pending": return Response({"detail":"Only pending adjustments can be reviewed."}, status=400)
        try:
            with transaction.atomic():
                post_stock_movement(batch=adjustment.batch, location=adjustment.location, kind=adjustment.kind, quantity=adjustment.quantity, from_bucket=adjustment.from_bucket, to_bucket=adjustment.to_bucket, reason=adjustment.reason, reference=str(adjustment.pk), actor=request.user)
                adjustment.status="approved"; adjustment.reviewed_by=request.user; adjustment.reviewed_at=timezone.now(); adjustment.save(update_fields=["status","reviewed_by","reviewed_at"])
        except ValueError as exc: return Response({"detail":str(exc)}, status=400)
        audit(request.user, "stock_adjustment_approved", adjustment, "Stock adjustment approved and posted")
        return Response(self.get_serializer(adjustment).data)


class StockCountViewSet(viewsets.ModelViewSet):
    queryset=StockCount.objects.select_related("location","counted_by","reviewed_by").prefetch_related("lines__batch__item").all()
    serializer_class=StockCountSerializer
    permission_classes=[InventoryPermission]
    http_method_names=["get","post","head","options"]
    def create(self, request, *args, **kwargs):
        serializer=StockCountRequestSerializer(data=request.data); serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                location=StockLocation.objects.get(pk=serializer.validated_data["location_id"],active=True)
                count=StockCount.objects.create(count_number=serializer.validated_data["count_number"],location=location,counted_by=request.user)
                for incoming in serializer.validated_data["lines"]:
                    batch=StockBatch.objects.select_related("item").get(pk=incoming["batch_id"])
                    expected=stock_bucket_balance(batch,location,"available")
                    actual=incoming["counted_quantity"]
                    StockCountLine.objects.create(stock_count=count,batch=batch,expected_quantity=expected,counted_quantity=actual,variance=actual-expected)
        except (StockLocation.DoesNotExist,StockBatch.DoesNotExist) as exc: return Response({"detail":str(exc)},status=400)
        audit(request.user,"stock_count_submitted",count,"Physical count submitted for manager reconciliation")
        return Response(StockCountSerializer(count).data,status=201)

    @action(detail=True,methods=["post"])
    def approve(self,request,pk=None):
        count=self.get_object()
        if count.status!="pending": return Response({"detail":"Only pending counts can be reconciled."},status=400)
        try:
            with transaction.atomic():
                for line in count.lines.select_related("batch").all():
                    if line.variance>0: post_stock_movement(batch=line.batch,location=count.location,kind="stock_count",quantity=line.variance,to_bucket="available",reason=f"Stock count {count.count_number}",reference=str(count.pk),actor=request.user)
                    elif line.variance<0: post_stock_movement(batch=line.batch,location=count.location,kind="stock_count",quantity=abs(line.variance),from_bucket="available",reason=f"Stock count {count.count_number}",reference=str(count.pk),actor=request.user)
                count.status="reconciled"; count.reviewed_by=request.user; count.reviewed_at=timezone.now(); count.save(update_fields=["status","reviewed_by","reviewed_at"])
        except ValueError as exc: return Response({"detail":str(exc)},status=400)
        audit(request.user,"stock_count_reconciled",count,"Stock count variances posted to ledger")
        return Response(StockCountSerializer(count).data)


def inventory_balances():
    balances = {}
    for movement in StockMovement.objects.select_related("batch__item", "location"):
        key=(str(movement.batch_id),str(movement.location_id))
        row=balances.setdefault(key,{"batch":movement.batch,"location":movement.location,"available":Decimal("0"),"reserved":Decimal("0"),"quarantined":Decimal("0"),"damaged":Decimal("0"),"expired":Decimal("0")})
        if movement.from_bucket: row[movement.from_bucket]-=movement.quantity
        if movement.to_bucket: row[movement.to_bucket]+=movement.quantity
    return balances


@api_view(["GET"])
@permission_classes([InventoryPermission])
def inventory_stock(request):
    balances=inventory_balances(); totals={}
    for row in balances.values():
        item=row["batch"].item; item_row=totals.setdefault(str(item.pk),{"item":item,"available":Decimal("0"),"reserved":Decimal("0"),"quarantined":Decimal("0"),"damaged":Decimal("0"),"expired":Decimal("0"),"batches":[]})
        for bucket in ("available","reserved","quarantined","damaged","expired"): item_row[bucket]+=row[bucket]
        item_row["batches"].append({"batch_id":str(row["batch"].pk),"lot_number":row["batch"].lot_number,"expiry_date":row["batch"].expiry_date,"location_id":str(row["location"].pk),"location":row["location"].name,**{k:str(row[k]) for k in ("available","reserved","quarantined","damaged","expired")}})
    result=[]
    for item in InventoryItem.objects.filter(active=True):
        x=totals.get(str(item.pk),{"available":Decimal("0"),"reserved":Decimal("0"),"quarantined":Decimal("0"),"damaged":Decimal("0"),"expired":Decimal("0"),"batches":[]})
        x["batches"].sort(key=lambda b: b["expiry_date"] or "9999-12-31")
        result.append({"item_id":str(item.pk),"sku":item.sku,"name":item.generic_name,"brand_name":item.brand_name,"category":item.category,"strength":item.strength,"dosage_form":item.dosage_form,"unit":item.unit,"reorder_level":str(item.reorder_level),**{k:str(x[k]) for k in ("available","reserved","quarantined","damaged","expired")},"batches":x["batches"]})
    return Response(result)


def refresh_inventory_alerts():
    today=timezone.localdate(); cutoff=today+timedelta(days=30); balances=inventory_balances(); active_keys=set()
    totals={}
    for row in balances.values():
        item=row["batch"].item; totals[item.pk]=totals.get(item.pk,Decimal("0"))+row["available"]
    def activate(key, alert_type, item, batch, location, available, reorder, action):
        active_keys.add(key); InventoryAlert.objects.update_or_create(alert_key=key,defaults={"alert_type":alert_type,"item":item,"batch":batch,"location":location,"available_quantity":available,"reorder_level":reorder,"recommended_action":action,"active":True})
    for item in InventoryItem.objects.filter(active=True):
        quantity=totals.get(item.pk,Decimal("0"))
        if quantity <= 0: activate(f"stock:{item.pk}","out_of_stock",item,None,None,quantity,item.reorder_level,"Review purchase requirements.")
        elif item.reorder_level and quantity <= item.reorder_level: activate(f"stock:{item.pk}","low_stock",item,None,None,quantity,item.reorder_level,"Review reorder quantity and supplier lead time.")
    for (batch_id, location_id), row in balances.items():
        batch,loc=row["batch"],row["location"]
        if batch.expiry_date and row["available"]>0:
            if batch.expiry_date < today: activate(f"expiry:{batch_id}:{location_id}","expired",batch.item,batch,loc,row["available"],batch.item.reorder_level,"Quarantine and record an approved disposal.")
            elif batch.expiry_date <= cutoff: activate(f"expiry:{batch_id}:{location_id}","near_expiry",batch.item,batch,loc,row["available"],batch.item.reorder_level,"Prioritize FEFO picking and review expiry policy.")
        if row["quarantined"]>0: activate(f"quarantine:{batch_id}:{location_id}","recall_quarantine",batch.item,batch,loc,row["quarantined"],batch.item.reorder_level,"Inspect the quarantined batch before release or disposal.")
    InventoryAlert.objects.filter(active=True).exclude(alert_key__in=active_keys).update(active=False)


@api_view(["GET"])
@permission_classes([InventoryPermission])
def inventory_alerts(request):
    refresh_inventory_alerts()
    alerts=InventoryAlert.objects.filter(active=True).select_related("item","batch","location")
    return Response(InventoryAlertSerializer(alerts,many=True).data)


@api_view(["POST"])
@permission_classes([InventoryPermission])
def acknowledge_inventory_alert(request, pk):
    try: alert=InventoryAlert.objects.get(pk=pk,active=True)
    except InventoryAlert.DoesNotExist: return Response({"detail":"Active alert not found."},status=404)
    alert.acknowledged_by=request.user; alert.acknowledged_at=timezone.now(); alert.save(update_fields=["acknowledged_by","acknowledged_at","updated_at"])
    audit(request.user,"inventory_alert_acknowledged",alert,"Inventory alert acknowledged")
    return Response(InventoryAlertSerializer(alert).data)


@api_view(["GET"])
@permission_classes([InventoryPermission])
def inventory_ledger(request):
    qs=StockMovement.objects.select_related("batch__item","location","created_by").all()
    sku=request.query_params.get("sku")
    if sku: qs=qs.filter(batch__item__sku=sku)
    start=request.query_params.get("start"); end=request.query_params.get("end")
    if start: qs=qs.filter(created_at__date__gte=start)
    if end: qs=qs.filter(created_at__date__lte=end)
    return Response(StockMovementSerializer(qs[:500],many=True).data)


@api_view(["POST"])
@permission_classes([InventoryPermission])
def inventory_transfer(request):
    try:
        batch=StockBatch.objects.get(pk=request.data.get("batch_id")); source=StockLocation.objects.get(pk=request.data.get("from_location_id")); target=StockLocation.objects.get(pk=request.data.get("to_location_id")); quantity=Decimal(str(request.data.get("quantity"))); reason=str(request.data.get("reason","")).strip()
        if source.pk==target.pk or not reason: return Response({"detail":"Choose two different locations and provide a reason."},status=400)
        reference=str(uuid.uuid4())
        with transaction.atomic():
            post_stock_movement(batch=batch,location=source,kind="transfer",quantity=quantity,from_bucket="available",reason=reason,reference=reference,actor=request.user)
            post_stock_movement(batch=batch,location=target,kind="transfer",quantity=quantity,to_bucket="available",reason=reason,reference=reference,actor=request.user)
    except (StockBatch.DoesNotExist,StockLocation.DoesNotExist,ValueError,TypeError) as exc: return Response({"detail":str(exc)},status=400)
    audit(request.user,"stock_transferred",batch,f"Stock transferred: {quantity} {batch.item.unit}")
    return Response({"reference":reference,"status":"transferred"},status=201)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def clinical_support_staff(request):
    if not user_has_role(request.user, "Clinician") or not request.user.has_perm("core.view_encounter"):
        return Response({"detail": "Only clinicians can assign encounter support staff."}, status=status.HTTP_403_FORBIDDEN)
    from django.contrib.auth import get_user_model
    User = get_user_model()
    staff = User.objects.filter(is_active=True, groups__name="Nurse / Assistant").distinct().order_by("last_name", "first_name")
    return Response([{"id": user.pk, "name": user.get_full_name() or user.get_username()} for user in staff])
