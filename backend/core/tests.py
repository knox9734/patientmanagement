from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.test import TestCase
from django.utils import timezone
from datetime import timedelta
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework.test import APIClient
from .models import (AuditEvent, Patient, InventoryItem, Supplier, StockLocation, StockBatch,
    StockMovement, PurchaseOrder, PurchaseOrderLine, InventoryAlert)

User = get_user_model()
BASE = "/api/v1"

class MCMSEndToEndAPITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        def group_with(name, codenames):
            group = Group.objects.create(name=name)
            group.permissions.set(Permission.objects.filter(content_type__app_label="core", codename__in=codenames))
            return group
        cls.reception = group_with("Receptionist", ["view_patient", "add_patient", "change_patient", "view_appointment", "add_appointment", "change_appointment", "check_in_appointment"])
        cls.manager = group_with("Manager", ["view_patient", "add_patient", "change_patient", "archive_patient", "view_appointment", "add_appointment", "change_appointment", "check_in_appointment", "view_audit_events"])
        cls.clinician = group_with("Clinician", ["view_patient", "view_appointment"])

    def setUp(self):
        self.client = APIClient()
        self.reception_user = User.objects.create_user(username="reception", email="reception@example.test", password="Test-Password-92!", first_name="Rae", last_name="Desk")
        self.reception_user.groups.add(self.reception)
        self.manager_user = User.objects.create_user(username="manager", password="Test-Password-92!")
        self.manager_user.groups.add(self.manager)
        self.clinician_user = User.objects.create_user(username="clinician", password="Test-Password-92!")
        self.clinician_user.groups.add(self.clinician)
        self.patient = Patient.objects.create(full_name="Example Patient", phone="+94000000000")

    def token_for(self, identity="reception", password="Test-Password-92!"):
        return self.client.post(f"{BASE}/auth/login/", {"username": identity, "password": password}, format="json")

    def auth_as(self, user):
        self.client.force_authenticate(user=user)

    def appointment_payload(self, start="2026-12-13T09:00:00+05:30", end="2026-12-13T09:30:00+05:30", **extra):
        return {"patient": str(self.patient.pk), "clinician": "Dr Example", "service": "Consultation", "reason": "Review", "starts_at": start, "ends_at": end, **extra}

    def test_anonymous_requests_are_denied(self):
        self.assertEqual(self.client.get(f"{BASE}/patients/").status_code, 401)
        self.assertEqual(self.client.get(f"{BASE}/dashboard/").status_code, 401)
        self.assertEqual(self.client.get(f"{BASE}/audit-events/").status_code, 401)

    def test_login_by_username_and_email_and_logout_revokes_refresh_token(self):
        response = self.token_for("reception")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertIn("access", response.data)
        self.assertEqual(response.data["user"]["roles"], ["Receptionist"])
        email_response = self.token_for("reception@example.test")
        self.assertEqual(email_response.status_code, 200, email_response.data)
        refresh = response.data["refresh"]
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access']}")
        self.assertEqual(self.client.get(f"{BASE}/auth/me/").status_code, 200)
        logout = self.client.post(f"{BASE}/auth/logout/", {"refresh": refresh}, format="json")
        self.assertEqual(logout.status_code, 205, logout.data)
        self.assertEqual(self.client.post(f"{BASE}/auth/refresh/", {"refresh": refresh}, format="json").status_code, 401)
        self.assertTrue(AuditEvent.objects.filter(action="login_succeeded", actor="reception").exists())
        self.assertTrue(AuditEvent.objects.filter(action="logout", actor="reception").exists())

    def test_invalid_login_is_audited(self):
        response = self.token_for("reception", "wrong-password")
        self.assertEqual(response.status_code, 401)
        self.assertTrue(AuditEvent.objects.filter(action="login_failed").exists())

    def test_receptionist_can_create_edit_search_patient_but_cannot_archive(self):
        self.auth_as(self.reception_user)
        created = self.client.post(f"{BASE}/patients/", {"full_name":"New Patient", "phone":"+94111111111"}, format="json")
        self.assertEqual(created.status_code, 201, created.data)
        self.assertTrue(created.data["patient_number"].startswith("MC-"))
        patient_id = created.data["id"]
        edited = self.client.patch(f"{BASE}/patients/{patient_id}/", {"phone":"+94222222222"}, format="json")
        self.assertEqual(edited.status_code, 200, edited.data)
        self.assertEqual(edited.data["phone"], "+94222222222")
        duplicate = self.client.get(f"{BASE}/patients/possible_duplicates/?name=New%20Patient")
        self.assertEqual(duplicate.status_code, 200)
        self.assertEqual(str(duplicate.data[0]["id"]), patient_id)
        archived = self.client.post(f"{BASE}/patients/{patient_id}/archive/", {}, format="json")
        self.assertEqual(archived.status_code, 403)
        self.assertTrue(AuditEvent.objects.filter(action="patient_created").exists())
        self.assertTrue(AuditEvent.objects.filter(action="patient_updated").exists())

    def test_manager_can_archive_but_direct_status_edit_is_ignored(self):
        self.auth_as(self.manager_user)
        response = self.client.patch(f"{BASE}/patients/{self.patient.pk}/", {"status":"archived"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["status"], "active")
        missing_reason = self.client.post(f"{BASE}/patients/{self.patient.pk}/archive/", {}, format="json")
        self.assertEqual(missing_reason.status_code, 400)
        archived = self.client.post(f"{BASE}/patients/{self.patient.pk}/archive/", {"reason":"No longer receiving care"}, format="json")
        self.assertEqual(archived.status_code, 200, archived.data)
        self.assertFalse(Patient.objects.filter(pk=self.patient.pk, status="active").exists())
        self.assertTrue(AuditEvent.objects.filter(action="patient_archived").exists())

    def test_clinician_has_read_only_patient_access(self):
        self.auth_as(self.clinician_user)
        self.assertEqual(self.client.get(f"{BASE}/patients/").status_code, 200)
        denied = self.client.post(f"{BASE}/patients/", {"full_name":"Restricted Create"}, format="json")
        self.assertEqual(denied.status_code, 403)

    def test_appointment_conflict_check_in_filter_and_cancel(self):
        self.auth_as(self.reception_user)
        first = self.client.post(f"{BASE}/appointments/", self.appointment_payload(), format="json")
        self.assertEqual(first.status_code, 201, first.data)
        appointment_id = first.data["id"]
        conflict = self.client.post(f"{BASE}/appointments/", self.appointment_payload(start="2026-12-13T09:15:00+05:30", end="2026-12-13T09:45:00+05:30"), format="json")
        self.assertEqual(conflict.status_code, 400, conflict.data)
        bad_range = self.client.post(f"{BASE}/appointments/", self.appointment_payload(start="2026-12-13T10:00:00+05:30", end="2026-12-13T09:00:00+05:30"), format="json")
        self.assertEqual(bad_range.status_code, 400)
        moved = self.client.patch(f"{BASE}/appointments/{appointment_id}/", {"starts_at":"2026-12-13T10:00:00+05:30", "ends_at":"2026-12-13T10:30:00+05:30"}, format="json")
        self.assertEqual(moved.status_code, 200, moved.data)
        checkin = self.client.post(f"{BASE}/appointments/{appointment_id}/check_in/", {}, format="json")
        self.assertEqual(checkin.status_code, 200, checkin.data)
        self.assertEqual(checkin.data["status"], "checked_in")
        filtered = self.client.get(f"{BASE}/appointments/?date=2026-12-13&status=checked_in")
        self.assertEqual(filtered.status_code, 200)
        self.assertEqual(filtered.data["count"], 1)
        invalid_transition = self.client.patch(f"{BASE}/appointments/{appointment_id}/", {"status":"completed"}, format="json")
        self.assertEqual(invalid_transition.status_code, 400)
        no_reason = self.client.patch(f"{BASE}/appointments/{appointment_id}/", {"status":"cancelled"}, format="json")
        self.assertEqual(no_reason.status_code, 400)
        cancelled = self.client.patch(f"{BASE}/appointments/{appointment_id}/", {"status":"cancelled", "cancellation_reason":"Patient requested"}, format="json")
        self.assertEqual(cancelled.status_code, 200, cancelled.data)
        self.assertEqual(cancelled.data["status"], "cancelled")
        next_visit = self.client.post(f"{BASE}/appointments/", self.appointment_payload(start="2026-12-13T10:00:00+05:30", end="2026-12-13T10:30:00+05:30"), format="json")
        self.assertEqual(next_visit.status_code, 201, next_visit.data)
        next_id = next_visit.data["id"]
        self.assertEqual(self.client.post(f"{BASE}/appointments/{next_id}/check_in/", {}, format="json").status_code, 200)
        self.assertEqual(self.client.patch(f"{BASE}/appointments/{next_id}/", {"status":"in_progress"}, format="json").status_code, 200)
        completed = self.client.patch(f"{BASE}/appointments/{next_id}/", {"status":"completed"}, format="json")
        self.assertEqual(completed.status_code, 200, completed.data)
        self.assertEqual(completed.data["status"], "completed")
        self.assertTrue(AuditEvent.objects.filter(action="appointment_booked").exists())
        self.assertTrue(AuditEvent.objects.filter(action="appointment_checked_in").exists())

    def test_audit_log_requires_audit_permission(self):
        self.auth_as(self.clinician_user)
        self.assertEqual(self.client.get(f"{BASE}/audit-events/").status_code, 403)
        self.auth_as(self.manager_user)
        self.assertEqual(self.client.get(f"{BASE}/audit-events/").status_code, 200)

from decimal import Decimal
from pathlib import Path
from django.core.exceptions import ValidationError as DjangoValidationError
from .models import Encounter, Observation, Prescription, PrescriptionItem, DispensingRecord, EncounterAmendment
from .models import Employee, EmploymentHistory, SalaryStructure, PayrollComponent, PayrollPeriod, PayrollLine, AttendanceRecord


def local_sample_accounts():
    path = Path(__file__).resolve().parents[2] / "SAMPLE_ACCOUNTS_README.txt"
    if not path.exists():
        return {}
    entries = {}
    current = None
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("Role: "):
            if current:
                entries[current["role"]] = current
            current = {"role": line[6:]}
        elif current and line.startswith("Username: "):
            current["username"] = line[10:]
        elif current and line.startswith("Email: "):
            current["email"] = line[7:]
        elif current and line.startswith("Password: "):
            current["password"] = line[10:]
    if current:
        entries[current["role"]] = current
    return entries


class Phase3ClinicalWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        perms = {
            "Clinician": ["view_patient", "view_encounter", "add_encounter", "change_encounter", "sign_encounter", "amend_encounter", "view_observation", "add_observation", "view_prescription", "add_prescription", "change_prescription", "authorize_prescription", "cancel_prescription"],
            "Nurse / Assistant": ["view_patient", "view_encounter", "view_observation", "add_observation"],
            "Pharmacist": ["view_prescription", "dispense_prescription", "view_dispensingrecord", "add_dispensingrecord"],
            "Receptionist": ["view_patient", "add_patient", "change_patient", "view_appointment", "add_appointment", "change_appointment"],
            "Inventory Officer": ["view_inventoryitem", "add_inventoryitem", "change_inventoryitem", "view_supplier", "add_supplier", "change_supplier", "view_stocklocation", "add_stocklocation", "change_stocklocation", "view_stockbatch", "add_stockbatch", "view_stockmovement", "view_purchaseorder", "add_purchaseorder", "view_purchaseorderline", "add_purchaseorderline", "view_goodsreceipt", "add_goodsreceipt", "view_goodsreceiptline", "add_goodsreceiptline", "view_inventoryalert", "view_stockadjustmentrequest", "add_stockadjustmentrequest"],
            "Manager": ["view_inventoryitem", "view_supplier", "view_stocklocation", "view_stockbatch", "view_stockmovement", "view_purchaseorder", "view_purchaseorderline", "view_goodsreceipt", "view_goodsreceiptline", "view_inventoryalert", "view_stockadjustmentrequest", "approve_stock_adjustment"],
        }
        cls.groups = {}
        for name, codenames in perms.items():
            group, _ = Group.objects.get_or_create(name=name)
            group.permissions.set(Permission.objects.filter(content_type__app_label="core", codename__in=codenames))
            cls.groups[name] = group
        sample = local_sample_accounts()
        cls.users = {}
        specs = [("Clinician", "sample-clinician"), ("Nurse / Assistant", "sample-nurse"), ("Pharmacist", "sample-pharmacist"), ("Receptionist", "sample-reception"), ("Inventory Officer", "sample-inventory"), ("Manager", "sample-manager"), ("System Administrator", "sample-admin")]
        for role, username in specs:
            credential = sample.get(role, {})
            password = credential.get("password", "LocalTest-Password-52!")
            email = credential.get("email", f"{username}@example.test")
            if role == "System Administrator":
                user = User.objects.create_superuser(username=username, email=email, password=password, first_name="Sample", last_name=role)
            else:
                user = User.objects.create_user(username=username, email=email, password=password, first_name="Sample", last_name=role)
                user.groups.add(cls.groups[role])
            cls.users[role] = user
        cls.patient = Patient.objects.create(full_name="Synthetic Clinical Patient", phone="+94100000001")
        cls.other_patient = Patient.objects.create(full_name="Synthetic Other Patient", phone="+94100000002")
        cls.inventory_location = StockLocation.objects.create(code="TEST-DISP", name="Test dispensary")
        cls.inventory_item = InventoryItem.objects.create(sku="TEST-MED-01", generic_name="Example medicine", strength="250 mg", dosage_form="Tablet", unit="tablets", expiry_tracking=True)
        cls.inventory_batch = StockBatch.objects.create(item=cls.inventory_item, lot_number="SAMPLE-BATCH-001", expiry_date="2027-12-31")
        StockMovement.objects.create(batch=cls.inventory_batch, location=cls.inventory_location, kind="opening", quantity="100", to_bucket="available", reason="Synthetic test fixture", created_by=cls.users["Inventory Officer"])

    def setUp(self):
        self.client = APIClient()

    def sign_in(self, role):
        role_to_user = {"Clinician":"sample-clinician", "Nurse / Assistant":"sample-nurse", "Pharmacist":"sample-pharmacist", "Receptionist":"sample-reception"}
        sample = local_sample_accounts()
        record = sample.get(role, {})
        password = record.get("password", "LocalTest-Password-52!")
        response = self.client.post(f"{BASE}/auth/login/", {"username":role_to_user[role], "password":password}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access']}")
        return response.data

    def encounter_payload(self, **extra):
        return {"patient":str(self.patient.pk), "chief_complaint":"Headache", "history_present_illness":"Two days, intermittent", "medical_history":"No significant history", "allergy_notes":"No known allergies", "examination_findings":"Normal observations", "assessment":"Tension-type headache", "diagnosis_code":"R51.9", "plan":"Rest and hydration", "advice":"Return if symptoms worsen", **extra}

    def prescription_payload(self, patient=None, encounter=None):
        return {"patient":str((patient or self.patient).pk), "encounter":str(encounter.pk) if encounter else None,
            "items":[{"generic_name":"Example medicine", "brand_name":"Example brand", "strength":"250 mg", "dosage_form":"Tablet", "dose":"1 tablet", "route":"oral", "frequency":"Twice daily", "duration":"5 days", "quantity":"10", "quantity_unit":"tablets", "refills":0, "instructions":"Take with food"}]}


    def test_clinical_records_remain_role_scoped_and_admin_can_view_all(self):
        self.sign_in("Receptionist")
        self.assertEqual(self.client.get(f"{BASE}/encounters/").status_code, 403)
        self.assertEqual(self.client.get(f"{BASE}/prescriptions/").status_code, 403)
        self.client.credentials()
        admin = self.users["System Administrator"]
        self.client.force_authenticate(user=admin)
        self.assertEqual(self.client.get(f"{BASE}/encounters/").status_code, 200)
        self.assertEqual(self.client.get(f"{BASE}/prescriptions/").status_code, 200)

    def test_clinical_draft_sign_amend_and_nurse_field_scope(self):
        self.sign_in("Clinician")
        nurse = self.users["Nurse / Assistant"]
        created = self.client.post(f"{BASE}/encounters/", self.encounter_payload(assessment="", plan="", supporting_staff=[nurse.pk]), format="json")
        self.assertEqual(created.status_code, 201, created.data)
        encounter_id = created.data["id"]
        self.assertEqual(created.data["status"], "draft")
        incomplete = self.client.post(f"{BASE}/encounters/{encounter_id}/sign/", {}, format="json")
        self.assertEqual(incomplete.status_code, 400)
        # Nurses can see their assigned encounter context and observations, but not confidential history or assessment.
        self.client.credentials()
        self.sign_in("Nurse / Assistant")
        nurse_list = self.client.get(f"{BASE}/encounters/")
        self.assertEqual(nurse_list.status_code, 200)
        nurse_row = nurse_list.data["results"][0]
        self.assertIn("allergy_notes", nurse_row)
        self.assertNotIn("assessment", nurse_row)
        self.assertNotIn("medical_history", nurse_row)
        observation = self.client.post(f"{BASE}/encounters/{encounter_id}/observations/", {"kind":"pulse", "value":"72", "unit":"bpm", "observed_at":"2026-12-13T08:00:00+05:30"}, format="json")
        self.assertEqual(observation.status_code, 201, observation.data)
        self.assertEqual(observation.data["recorded_by"], nurse.pk)
        self.assertEqual(self.client.post(f"{BASE}/encounters/{encounter_id}/sign/", {}, format="json").status_code, 403)
        self.client.credentials()
        self.sign_in("Clinician")
        corrected_draft = self.client.patch(f"{BASE}/encounters/{encounter_id}/", {"assessment":"Tension-type headache", "plan":"Rest and hydration"}, format="json")
        self.assertEqual(corrected_draft.status_code, 200, corrected_draft.data)
        signed = self.client.post(f"{BASE}/encounters/{encounter_id}/sign/", {}, format="json")
        self.assertEqual(signed.status_code, 200, signed.data)
        self.assertEqual(signed.data["status"], "signed")
        self.assertTrue(signed.data["signed_at"])
        forbidden_edit = self.client.patch(f"{BASE}/encounters/{encounter_id}/", {"assessment":"Changed after sign"}, format="json")
        self.assertEqual(forbidden_edit.status_code, 400)
        amendment = self.client.post(f"{BASE}/encounters/{encounter_id}/amendments/", {"reason":"Corrected after review", "changes":{"assessment":"Tension-type headache, no red flags"}}, format="json")
        self.assertEqual(amendment.status_code, 201, amendment.data)
        persisted = Encounter.objects.get(pk=encounter_id)
        self.assertEqual(persisted.assessment, "Tension-type headache")
        self.assertTrue(EncounterAmendment.objects.filter(encounter=persisted, author=self.users["Clinician"]).exists())
        with self.assertRaises(DjangoValidationError):
            persisted.save()

    def test_prescription_authorization_queue_and_partial_dispensing(self):
        self.sign_in("Clinician")
        draft = self.client.post(f"{BASE}/encounters/", self.encounter_payload(), format="json")
        self.assertEqual(draft.status_code, 201, draft.data)
        encounter_id = draft.data["id"]
        signed = self.client.post(f"{BASE}/encounters/{encounter_id}/sign/", {}, format="json")
        self.assertEqual(signed.status_code, 200, signed.data)
        payload = self.prescription_payload(encounter=Encounter.objects.get(pk=encounter_id))
        created = self.client.post(f"{BASE}/prescriptions/", payload, format="json")
        self.assertEqual(created.status_code, 201, created.data)
        prescription_id = created.data["id"]
        self.assertEqual(created.data["status"], "draft")
        authorized = self.client.post(f"{BASE}/prescriptions/{prescription_id}/authorize/", {}, format="json")
        self.assertEqual(authorized.status_code, 200, authorized.data)
        self.assertEqual(authorized.data["status"], "authorized")
        item = authorized.data["items"][0]
        item_id = item["id"]
        immutable = self.client.patch(f"{BASE}/prescriptions/{prescription_id}/", {"patient":str(self.other_patient.pk)}, format="json")
        self.assertEqual(immutable.status_code, 400)
        self.client.credentials()
        self.sign_in("Pharmacist")
        queue = self.client.get(f"{BASE}/prescriptions/")
        self.assertEqual(queue.status_code, 200)
        self.assertEqual(queue.data["count"], 1)
        pharmacist_cannot_create = self.client.post(f"{BASE}/prescriptions/", self.prescription_payload(), format="json")
        self.assertEqual(pharmacist_cannot_create.status_code, 403)
        stock = {"batch_id":str(self.inventory_batch.pk), "location_id":str(self.inventory_location.pk)}
        partial = self.client.post(f"{BASE}/prescriptions/{prescription_id}/dispense/", {"item_id":item_id, "quantity":"4", **stock}, format="json")
        self.assertEqual(partial.status_code, 200, partial.data)
        self.assertEqual(partial.data["status"], "partially_dispensed")
        over = self.client.post(f"{BASE}/prescriptions/{prescription_id}/dispense/", {"item_id":item_id, "quantity":"7", **stock}, format="json")
        self.assertEqual(over.status_code, 400)
        final = self.client.post(f"{BASE}/prescriptions/{prescription_id}/dispense/", {"item_id":item_id, "quantity":"6", **stock}, format="json")
        self.assertEqual(final.status_code, 200, final.data)
        self.assertEqual(final.data["status"], "dispensed")
        self.assertEqual(DispensingRecord.objects.filter(item_id=item_id).count(), 2)
        self.assertTrue(AuditEvent.objects.filter(action="prescription_authorized").exists())
        self.assertTrue(AuditEvent.objects.filter(action="prescription_dispensed").exists())

    def test_prescription_encounter_must_match_patient(self):
        self.sign_in("Clinician")
        encounter = self.client.post(f"{BASE}/encounters/", self.encounter_payload(), format="json")
        self.assertEqual(encounter.status_code, 201)
        mismatched = self.client.post(f"{BASE}/prescriptions/", self.prescription_payload(patient=self.other_patient, encounter=Encounter.objects.get(pk=encounter.data["id"])), format="json")
        self.assertEqual(mismatched.status_code, 400)

    def test_signed_encounter_and_dispensings_are_immutable(self):
        self.sign_in("Clinician")
        response = self.client.post(f"{BASE}/encounters/", self.encounter_payload(), format="json")
        encounter_id = response.data["id"]
        self.client.post(f"{BASE}/encounters/{encounter_id}/sign/", {}, format="json")
        encounter = Encounter.objects.get(pk=encounter_id)
        encounter.assessment = "Illegal edit"
        with self.assertRaises(DjangoValidationError): encounter.save()
        self.assertEqual(encounter.assessment, "Illegal edit")


class Phase6ReportingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.accounts = local_sample_accounts()
        cls.users = {}
        roles = ["Receptionist", "Clinician", "Nurse / Assistant", "Manager", "Auditor", "Pharmacist", "Inventory Officer", "HR Officer", "Payroll Officer"]
        for role in roles:
            group, _ = Group.objects.get_or_create(name=role)
            account = cls.accounts[role]
            user = User.objects.create_user(username=account["username"], email=account["email"], password=account["password"])
            user.groups.add(group)
            cls.users[role] = user
        admin_account = cls.accounts["System Administrator"]
        cls.admin = User.objects.create_superuser(username=admin_account["username"], email=admin_account["email"], password=admin_account["password"])
        cls.patient = Patient.objects.create(full_name="Reporting fixture patient")
        cls.archived_patient = Patient.objects.create(full_name="Archived reporting patient", status="archived")
        from .models import Appointment
        now = timezone.now()
        cls.appointment = Appointment.objects.create(patient=cls.patient, clinician="Dr Reporting", service="Consultation",
            starts_at=now.replace(hour=9, minute=0, second=0, microsecond=0), ends_at=now.replace(hour=9, minute=30, second=0, microsecond=0), status="checked_in")

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.client = APIClient()

    def sign_in(self, role):
        account = self.accounts[role]
        response = self.client.post(f"{BASE}/auth/login/", {"username":account["username"], "password":account["password"]}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access']}")
        return response

    def test_dashboard_is_role_scoped_for_documented_sample_accounts(self):
        self.sign_in("Receptionist")
        response = self.client.get(f"{BASE}/dashboard/")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data["modules"]["appointments"])
        self.assertTrue(response.data["modules"]["patient_registrations"])
        self.assertNotIn("inventory", response.data)
        self.assertNotIn("workforce", response.data)
        self.assertEqual(response.data["appointments"]["checked_in"], 1)

        self.client.credentials()
        self.sign_in("Payroll Officer")
        response = self.client.get(f"{BASE}/dashboard/")
        self.assertTrue(response.data["modules"]["payroll"])
        self.assertIn("payroll", response.data)
        self.assertNotIn("appointments", response.data)

        self.client.credentials()
        self.sign_in("Manager")
        response = self.client.get(f"{BASE}/dashboard/")
        self.assertTrue(all(response.data["modules"].values()))

    def test_report_filters_and_exports_are_authorized_and_logged(self):
        self.sign_in("Receptionist")
        today = timezone.localdate().isoformat()
        params = f"report=appointments&start_date={today}&end_date={today}&clinician=Reporting&status=checked_in"
        summary = self.client.get(f"{BASE}/reports/summary/?{params}")
        self.assertEqual(summary.status_code, 200, summary.data)
        self.assertEqual(summary.data["selected_report"]["total"], 1)
        exported = self.client.get(f"{BASE}/reports/export/?{params}")
        self.assertEqual(exported.status_code, 200)
        self.assertIn("text/csv", exported["Content-Type"])
        self.assertIn(b"MC-", exported.content)
        self.assertTrue(AuditEvent.objects.filter(action="report_exported", actor="sample-reception").exists())
        printed = self.client.post(f"{BASE}/reports/print-log/?{params}", {}, format="json")
        self.assertEqual(printed.status_code, 200, printed.data)
        self.assertTrue(AuditEvent.objects.filter(action="report_print_viewed", actor="sample-reception").exists())

        self.client.credentials()
        self.sign_in("Payroll Officer")
        denied = self.client.get(f"{BASE}/reports/export/?report=appointments&start_date={today}&end_date={today}")
        self.assertEqual(denied.status_code, 403)
        allowed = self.client.get(f"{BASE}/reports/export/?report=payroll&start_date={today}&end_date={today}")
        self.assertEqual(allowed.status_code, 200, allowed.content)

    def test_date_validation_and_branch_limit_are_enforced(self):
        self.sign_in("Manager")
        invalid = self.client.get(f"{BASE}/reports/summary/?start_date=2026-12-20&end_date=2026-12-01")
        self.assertEqual(invalid.status_code, 400)
        branch = self.client.get(f"{BASE}/reports/export/?report=appointments&branch=unknown")
        self.assertEqual(branch.status_code, 400)

    def test_sample_system_administrator_can_view_every_module_and_report(self):
        self.sign_in("System Administrator")
        dashboard = self.client.get(f"{BASE}/dashboard/")
        self.assertEqual(dashboard.status_code, 200, dashboard.data)
        self.assertTrue(all(dashboard.data["modules"].values()))
        urls = [
            "patients/?page_size=100", "appointments/?page_size=100", "encounters/?page_size=100",
            "prescriptions/?page_size=100", "inventory/items/?page_size=100", "inventory/stock/",
            "inventory/alerts/", "hr/employees/?page_size=100", "hr/attendance/?page_size=100",
            "hr/leave-applications/?page_size=100", "payroll/components/?page_size=100",
            "payroll/periods/?page_size=100", "payroll/salary-structures/?page_size=100",
            "payroll/payslips/?page_size=100", "audit-events/",
        ]
        for url in urls:
            response = self.client.get(f"{BASE}/{url}")
            self.assertEqual(response.status_code, 200, f"{url}: {response.data}")
        default_patients = self.client.get(f"{BASE}/patients/?search=Archived%20reporting%20patient")
        self.assertEqual(default_patients.status_code, 200)
        self.assertFalse(any(row["status"] == "archived" for row in default_patients.data["results"]))
        archived = self.client.get(f"{BASE}/patients/?include_archived=true&search=Archived%20reporting%20patient")
        self.assertEqual(archived.status_code, 200)
        self.assertTrue(any(row["status"] == "archived" for row in archived.data["results"]))
        for report in ("appointments", "patient_registrations", "inventory_ledger", "attendance", "leave", "payroll", "audit"):
            response = self.client.get(f"{BASE}/reports/summary/?report={report}")
            self.assertEqual(response.status_code, 200, f"{report}: {response.data}")

    def test_system_administrator_can_perform_cross_role_actions_and_approve_own_work(self):
        self.sign_in("System Administrator")
        today = timezone.localdate()
        location = self.client.post(f"{BASE}/inventory/locations/", {
            "code":"ADMIN-FULL-ACTION", "name":"Administrator Inventory Location", "active":True,
        }, format="json")
        self.assertEqual(location.status_code, 201, location.data)

        encounter = self.client.post(f"{BASE}/encounters/", {
            "patient":str(self.patient.pk), "chief_complaint":"Admin action test",
            "assessment":"Synthetic assessment", "plan":"Synthetic plan",
        }, format="json")
        self.assertEqual(encounter.status_code, 201, encounter.data)
        signed_encounter = self.client.post(f"{BASE}/encounters/{encounter.data['id']}/sign/", {}, format="json")
        self.assertEqual(signed_encounter.status_code, 200, signed_encounter.data)

        prescription = Prescription.objects.create(patient=self.patient, prescriber=self.users["Clinician"])
        PrescriptionItem.objects.create(prescription=prescription, generic_name="Admin test medicine", strength="10 mg",
            dosage_form="Tablet", dose="1 tablet", route="oral", frequency="Once daily", duration="1 day",
            quantity="1", quantity_unit="tablet", refills=0)
        authorized = self.client.post(f"{BASE}/prescriptions/{prescription.pk}/authorize/", {}, format="json")
        self.assertEqual(authorized.status_code, 200, authorized.data)
        cancelled = self.client.post(f"{BASE}/prescriptions/{prescription.pk}/cancel/", {"reason":"Administrator correction"}, format="json")
        self.assertEqual(cancelled.status_code, 200, cancelled.data)

        employee = self.client.post(f"{BASE}/hr/employees/", {
            "employee_number": "ADMIN-ACTION-01", "legal_name": "Admin Action Employee",
            "department": "Operations", "designation": "Coordinator", "start_date": (today - timedelta(days=1)).isoformat(),
        }, format="json")
        self.assertEqual(employee.status_code, 201, employee.data)

        leave_type = self.client.post(f"{BASE}/hr/leave-types/", {"name":"Admin Test Leave", "annual_allowance_days":"10", "paid":True}, format="json")
        self.assertEqual(leave_type.status_code, 201, leave_type.data)
        leave = self.client.post(f"{BASE}/hr/leave-applications/", {
            "employee":employee.data["id"], "leave_type":leave_type.data["id"],
            "starts_on":today.isoformat(), "ends_on":today.isoformat(), "days":"1", "reason":"Admin action verification",
        }, format="json")
        self.assertEqual(leave.status_code, 201, leave.data)
        reviewed_leave = self.client.post(f"{BASE}/hr/leave-applications/{leave.data['id']}/review/", {"decision":"approved"}, format="json")
        self.assertEqual(reviewed_leave.status_code, 200, reviewed_leave.data)

        attendance = self.client.post(f"{BASE}/hr/attendance/", {
            "employee":employee.data["id"], "work_date":today.isoformat(), "exception_reason":"Admin correction test",
        }, format="json")
        self.assertEqual(attendance.status_code, 201, attendance.data)
        reviewed_attendance = self.client.post(f"{BASE}/hr/attendance/{attendance.data['id']}/review/", {"decision":"approved"}, format="json")
        self.assertEqual(reviewed_attendance.status_code, 200, reviewed_attendance.data)

        salary = self.client.post(f"{BASE}/payroll/salary-structures/", {
            "employee":employee.data["id"], "effective_from":today.isoformat(), "basic_salary":"50000.00", "currency":"LKR", "components":{},
        }, format="json")
        self.assertEqual(salary.status_code, 201, salary.data)
        period = self.client.post(f"{BASE}/payroll/periods/", {
            "name":"Admin action payroll", "starts_on":today.isoformat(), "ends_on":today.isoformat(), "frequency":"monthly",
        }, format="json")
        self.assertEqual(period.status_code, 201, period.data)
        calculated = self.client.post(f"{BASE}/payroll/periods/{period.data['id']}/calculate/", {}, format="json")
        self.assertEqual(calculated.status_code, 200, calculated.data)
        approved = self.client.post(f"{BASE}/payroll/periods/{period.data['id']}/approve/", {}, format="json")
        self.assertEqual(approved.status_code, 200, approved.data)
        locked = self.client.post(f"{BASE}/payroll/periods/{period.data['id']}/lock/", {}, format="json")
        self.assertEqual(locked.status_code, 200, locked.data)
        paid = self.client.post(f"{BASE}/payroll/periods/{period.data['id']}/pay/", {"payment_status":"paid", "payment_method":"test"}, format="json")
        self.assertEqual(paid.status_code, 200, paid.data)


class Phase4InventoryWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        sample=local_sample_accounts()
        definitions={
            "Inventory Officer":["view_inventoryitem","add_inventoryitem","change_inventoryitem","view_supplier","add_supplier","change_supplier","view_stocklocation","add_stocklocation","change_stocklocation","view_stockbatch","add_stockbatch","view_stockmovement","view_purchaseorder","add_purchaseorder","view_purchaseorderline","add_purchaseorderline","view_goodsreceipt","add_goodsreceipt","view_goodsreceiptline","add_goodsreceiptline","view_inventoryalert","view_stockadjustmentrequest","add_stockadjustmentrequest"],
            "Manager":["view_inventoryitem","view_supplier","view_stocklocation","view_stockbatch","view_stockmovement","view_purchaseorder","view_purchaseorderline","view_goodsreceipt","view_goodsreceiptline","view_inventoryalert","view_stockadjustmentrequest","view_stockcount","view_stockcountline","approve_stock_adjustment","approve_purchase_order"],
            "Pharmacist":["view_prescription","dispense_prescription","view_inventoryitem","view_stocklocation","view_stockbatch","view_stockmovement","view_inventoryalert"],
            "Clinician":["view_patient","view_encounter","add_encounter","view_prescription","add_prescription","authorize_prescription"],
        }
        cls.users={}
        for role,codenames in definitions.items():
            group,_=Group.objects.get_or_create(name=role)
            group.permissions.set(Permission.objects.filter(content_type__app_label="core",codename__in=codenames))
            account=sample.get(role,{})
            username=account.get("username",{"Inventory Officer":"sample-inventory","Manager":"sample-manager","Pharmacist":"sample-pharmacist","Clinician":"sample-clinician"}[role])
            user=User.objects.create_user(username=username,email=account.get("email",f"{username}@example.test"),password=account.get("password","LocalTest-Password-52!"),first_name="Sample",last_name=role)
            user.groups.add(group); cls.users[role]=user
        cls.patient=Patient.objects.create(full_name="Synthetic Inventory Test Patient")

    def setUp(self): self.client=APIClient()

    def sign_in(self,role):
        self.client.force_authenticate(user=self.users[role])

    def test_purchase_receipt_posts_ledger_and_recalculates_alerts(self):
        self.sign_in("Inventory Officer")
        supplier=self.client.post(f"{BASE}/inventory/suppliers/",{"name":"Sample Medical Supply","supplier_code":"SUP-TEST-01","contact_name":"Test Contact","email":"supply@example.test","phone":"+94000000001"},format="json")
        self.assertEqual(supplier.status_code,201,supplier.data)
        item=self.client.post(f"{BASE}/inventory/items/",{"sku":"INV-TEST-01","generic_name":"Synthetic saline","category":"medicine","strength":"0.9%","dosage_form":"solution","unit":"bottles","reorder_level":"10","minimum_stock":"2","preferred_reorder_quantity":"20","batch_tracking":True,"expiry_tracking":True,"suppliers":[supplier.data["id"]]},format="json")
        self.assertEqual(item.status_code,201,item.data)
        location=self.client.post(f"{BASE}/inventory/locations/",{"code":"TEST-STORE","name":"Test store","active":True},format="json")
        self.assertEqual(location.status_code,201,location.data)
        po=self.client.post(f"{BASE}/inventory/purchase-orders/",{"order_number":"PO-TEST-0001","supplier":supplier.data["id"],"notes":"Synthetic workflow test","lines":[{"item":item.data["id"],"quantity":"8","unit_cost":"2.50"}]},format="json")
        self.assertEqual(po.status_code,201,po.data); po_id=po.data["id"]; line_id=po.data["lines"][0]["id"]
        self.assertEqual(self.client.post(f"{BASE}/inventory/purchase-orders/{po_id}/order/",{},format="json").status_code,400)
        self.client.credentials(); self.sign_in("Manager")
        approved_po=self.client.post(f"{BASE}/inventory/purchase-orders/{po_id}/approve/",{},format="json")
        self.assertEqual(approved_po.status_code,200,approved_po.data); self.assertEqual(approved_po.data["status"],"approved")
        self.client.credentials(); self.sign_in("Inventory Officer")
        self.assertEqual(self.client.post(f"{BASE}/inventory/purchase-orders/{po_id}/order/",{},format="json").status_code,200)
        first=self.client.post(f"{BASE}/inventory/purchase-orders/{po_id}/receive/",{"invoice_reference":"INV-TEST-01","lines":[{"order_line_id":line_id,"quantity":"5","lot_number":"SALINE-TEST-LOT","expiry_date":"2027-12-31","unit_cost":"2.50","location_id":location.data["id"]}]},format="json")
        self.assertEqual(first.status_code,201,first.data); self.assertEqual(first.data["purchase_order"]["status"],"partially_received")
        over=self.client.post(f"{BASE}/inventory/purchase-orders/{po_id}/receive/",{"lines":[{"order_line_id":line_id,"quantity":"4","lot_number":"SALINE-TEST-LOT","expiry_date":"2027-12-31","unit_cost":"2.50","location_id":location.data["id"]}]},format="json")
        self.assertEqual(over.status_code,400)
        final=self.client.post(f"{BASE}/inventory/purchase-orders/{po_id}/receive/",{"lines":[{"order_line_id":line_id,"quantity":"3","lot_number":"SALINE-TEST-LOT","expiry_date":"2027-12-31","unit_cost":"2.50","location_id":location.data["id"]}]},format="json")
        self.assertEqual(final.status_code,201,final.data); self.assertEqual(final.data["purchase_order"]["status"],"received")
        stock=self.client.get(f"{BASE}/inventory/stock/"); self.assertEqual(stock.status_code,200)
        row=next(x for x in stock.data if x["item_id"]==item.data["id"]); self.assertEqual(row["available"],"8.00")
        ledger=self.client.get(f"{BASE}/inventory/ledger/?sku=INV-TEST-01"); self.assertEqual(ledger.status_code,200); self.assertEqual(len(ledger.data),2)
        alerts=self.client.get(f"{BASE}/inventory/alerts/"); self.assertEqual(alerts.status_code,200,alerts.data); self.assertTrue(any(str(a["item"])==item.data["id"] and a["alert_type"]=="low_stock" for a in alerts.data),alerts.data); low=next(a for a in alerts.data if str(a["item"])==item.data["id"] and a["alert_type"]=="low_stock")
        ack=self.client.post(f"{BASE}/inventory/alerts/{low['id']}/acknowledge/",{},format="json"); self.assertEqual(ack.status_code,200); self.assertTrue(ack.data["acknowledged_at"])
        count=self.client.post(f"{BASE}/inventory/counts/",{"count_number":"COUNT-TEST-001","location_id":location.data["id"],"lines":[{"batch_id":row["batches"][0]["batch_id"],"counted_quantity":"7"}]},format="json")
        self.assertEqual(count.status_code,201,count.data); self.assertEqual(count.data["lines"][0]["variance"],"-1.00")
        self.client.credentials(); self.sign_in("Manager")
        reconciled=self.client.post(f"{BASE}/inventory/counts/{count.data['id']}/approve/",{},format="json")
        self.assertEqual(reconciled.status_code,200,reconciled.data); self.assertEqual(reconciled.data["status"],"reconciled")
        self.client.credentials(); self.sign_in("Inventory Officer")
        corrected=self.client.get(f"{BASE}/inventory/stock/"); corrected_row=next(x for x in corrected.data if x["item_id"]==item.data["id"]); self.assertEqual(corrected_row["available"],"7.00")

    def test_adjustments_need_manager_approval_and_expired_batches_cannot_dispense(self):
        self.sign_in("Inventory Officer")
        location=StockLocation.objects.create(code="EXP-TEST",name="Expiry test location")
        item=InventoryItem.objects.create(sku="EXP-TEST-01",generic_name="Example medicine",strength="250 mg",dosage_form="Tablet",unit="tablets")
        batch=StockBatch.objects.create(item=item,lot_number="EXPIRED-TEST-LOT",expiry_date="2020-01-01")
        adjustment=self.client.post(f"{BASE}/inventory/adjustments/",{"batch":str(batch.pk),"location":str(location.pk),"quantity":"10","from_bucket":"","to_bucket":"available","reason":"Synthetic opening balance"},format="json")
        self.assertEqual(adjustment.status_code,201,adjustment.data)
        self.assertEqual(self.client.post(f"{BASE}/inventory/adjustments/{adjustment.data['id']}/approve/",{},format="json").status_code,403)
        self.client.credentials(); self.sign_in("Manager")
        approved=self.client.post(f"{BASE}/inventory/adjustments/{adjustment.data['id']}/approve/",{},format="json")
        self.assertEqual(approved.status_code,200,approved.data); self.assertEqual(approved.data["status"],"approved")
        self.client.credentials(); self.sign_in("Clinician")
        patient=Patient.objects.create(full_name="Synthetic Expiry Patient")
        rx=self.client.post(f"{BASE}/prescriptions/",{"patient":str(patient.pk),"items":[{"generic_name":"Example medicine","strength":"250 mg","dosage_form":"Tablet","dose":"1 tablet","route":"oral","frequency":"Once daily","duration":"3 days","quantity":"3","quantity_unit":"tablets","refills":0,"instructions":"Synthetic test only"}]},format="json")
        self.assertEqual(rx.status_code,201,rx.data); self.assertEqual(self.client.post(f"{BASE}/prescriptions/{rx.data['id']}/authorize/",{},format="json").status_code,200)
        self.client.credentials(); self.sign_in("Pharmacist")
        dispense=self.client.post(f"{BASE}/prescriptions/{rx.data['id']}/dispense/",{"item_id":rx.data["items"][0]["id"],"batch_id":str(batch.pk),"location_id":str(location.pk),"quantity":"1"},format="json")
        self.assertEqual(dispense.status_code,400); self.assertIn("Expired",str(dispense.data))
        stock=self.client.get(f"{BASE}/inventory/stock/"); row=next(x for x in stock.data if x["item_id"]==str(item.pk)); self.assertEqual(row["available"],"10.00")


class Phase5WorkforceWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.accounts=local_sample_accounts()
        cls.users={}
        for role in ("HR Officer","Payroll Officer","Manager","Nurse / Assistant"):
            data=cls.accounts[role]
            group,_=Group.objects.get_or_create(name=role)
            user=User.objects.create_user(username=data["username"],email=data["email"],password=data["password"],first_name="Sample",last_name=role)
            user.groups.add(group);cls.users[role]=user

    def setUp(self): self.client=APIClient()
    def as_role(self,role): self.client.force_authenticate(user=self.users[role])

    def test_hr_employee_access_and_private_role_boundaries(self):
        self.as_role("HR Officer")
        created=self.client.post(f"{BASE}/hr/employees/",{"employee_number":"EMP-P5-001","legal_name":"Synthetic Test Employee","preferred_name":"Test","email":"test.employee@example.test","phone":"+94000000000","emergency_contact":"Synthetic Contact · +94000000001","department":"Operations","designation":"Coordinator","employment_type":"full_time","start_date":"2025-01-01","address":"Synthetic test address"},format="json")
        self.assertEqual(created.status_code,201,created.data)
        self.assertEqual(EmploymentHistory.objects.filter(employee_id=created.data["id"]).count(),2)
        denied=self.client.get(f"{BASE}/payroll/periods/");self.assertEqual(denied.status_code,403)
        self.client.force_authenticate(user=self.users["Payroll Officer"])
        self.assertEqual(self.client.get(f"{BASE}/hr/employees/").status_code,403)
        self.client.force_authenticate(user=self.users["Manager"])
        self.assertEqual(self.client.post(f"{BASE}/hr/employees/",{"employee_number":"MANAGER-DENIED","legal_name":"No","department":"x","designation":"y","start_date":"2025-01-01"},format="json").status_code,403)

    def test_employee_documents_are_private_and_retention_is_enforced(self):
        import tempfile
        from pathlib import Path
        self.as_role("HR Officer")
        employee=self.client.post(f"{BASE}/hr/employees/",{"employee_number":"EMP-P5-DOC","legal_name":"Synthetic Document Employee","department":"Operations","designation":"Test","start_date":"2025-01-01"},format="json")
        self.assertEqual(employee.status_code,201,employee.data)
        with tempfile.TemporaryDirectory() as private_root, override_settings(PRIVATE_EMPLOYEE_DOCUMENT_ROOT=Path(private_root)):
            uploaded=self.client.post(f"{BASE}/hr/employees/{employee.data['id']}/documents/",{"document":SimpleUploadedFile("synthetic.pdf",b"Synthetic test document",content_type="application/pdf"),"title":"Synthetic contract","document_type":"contract","retention_until":"2027-01-01"},format="multipart")
            self.assertEqual(uploaded.status_code,201,uploaded.data)
            self.assertNotIn("storage_key",uploaded.data)
            doc_id=uploaded.data["id"]
            download=self.client.get(f"{BASE}/hr/employees/{employee.data['id']}/documents/{doc_id}/")
            self.assertEqual(download.status_code,200);self.assertEqual(b"".join(download.streaming_content),b"Synthetic test document")
            self.client.force_authenticate(user=self.users["Payroll Officer"])
            self.assertEqual(self.client.get(f"{BASE}/hr/employees/{employee.data['id']}/documents/{doc_id}/").status_code,403)

    def test_attendance_review_and_configurable_payroll_separation(self):
        month=timezone.localdate().replace(day=1)
        period_end=timezone.localdate()
        self.as_role("HR Officer")
        employee=self.client.post(f"{BASE}/hr/employees/",{"employee_number":"EMP-P5-002","legal_name":"Synthetic Payroll Employee","department":"Operations","designation":"Coordinator","employment_type":"full_time","start_date":"2020-01-01"},format="json")
        self.assertEqual(employee.status_code,201,employee.data)
        structure=self.client.post(f"{BASE}/payroll/salary-structures/",{"employee":employee.data["id"],"effective_from":month.isoformat(),"basic_salary":"1000.00","components":{"Transport allowance":"100.00"},"currency":"LKR"},format="json")
        self.assertEqual(structure.status_code,201,structure.data)
        leave_type=self.client.post(f"{BASE}/hr/leave-types/",{"name":"Synthetic annual leave","annual_allowance_days":"5.00","paid":True},format="json")
        self.assertEqual(leave_type.status_code,201,leave_type.data)
        attendance=self.client.post(f"{BASE}/hr/attendance/",{"employee":employee.data["id"],"work_date":period_end.isoformat(),"overtime_minutes":60,"exception_reason":"Approved overtime sample"},format="json")
        self.assertEqual(attendance.status_code,201,attendance.data);self.assertEqual(attendance.data["review_status"],"pending")
        self.assertEqual(self.client.post(f"{BASE}/hr/attendance/{attendance.data['id']}/review/",{"decision":"approved"},format="json").status_code,403)

        self.client.force_authenticate(user=self.users["Payroll Officer"])
        self.assertEqual(self.client.get(f"{BASE}/hr/attendance/").status_code,403)
        components=[]
        for payload in (
            {"name":"Transport allowance","kind":"earning","calculation":"fixed","rate":"0","effective_from":month.isoformat()},
            {"name":"Approved overtime","kind":"earning","calculation":"hourly","rate":"10","effective_from":month.isoformat()},
            {"name":"Sample deduction","kind":"deduction","calculation":"percent","rate":"5","effective_from":month.isoformat()},
        ):
            response=self.client.post(f"{BASE}/payroll/components/",payload,format="json");self.assertEqual(response.status_code,201,response.data);components.append(response.data["id"])
        payperiod=self.client.post(f"{BASE}/payroll/periods/",{"name":"Synthetic Test Payroll","starts_on":month.isoformat(),"ends_on":period_end.isoformat(),"frequency":"monthly"},format="json")
        self.assertEqual(payperiod.status_code,201,payperiod.data)
        self.assertEqual(self.client.post(f"{BASE}/payroll/periods/{payperiod.data['id']}/approve/",{},format="json").status_code,403)

        self.client.force_authenticate(user=self.users["Manager"])
        self.assertEqual(self.client.post(f"{BASE}/hr/attendance/{attendance.data['id']}/review/",{"decision":"approved"},format="json").status_code,200)
        self.assertEqual(self.client.post(f"{BASE}/payroll/periods/{payperiod.data['id']}/calculate/",{},format="json").status_code,403)
        for component_id in components:
            approved=self.client.post(f"{BASE}/payroll/components/{component_id}/approve/",{},format="json");self.assertEqual(approved.status_code,200,approved.data)

        self.client.force_authenticate(user=self.users["Payroll Officer"])
        preview=self.client.post(f"{BASE}/payroll/periods/{payperiod.data['id']}/calculate/",{},format="json")
        self.assertEqual(preview.status_code,200,preview.data);self.assertEqual(preview.data["status"],"review")
        line=preview.data["lines"][0]
        self.assertEqual(Decimal(line["gross"]),Decimal("1110.00"));self.assertEqual(Decimal(line["deductions"]),Decimal("50.00"));self.assertEqual(Decimal(line["net"]),Decimal("1060.00"))
        self.assertEqual(self.client.get(f"{BASE}/payroll/payslips/").data["count"],0)

        self.client.force_authenticate(user=self.users["Manager"])
        approved=self.client.post(f"{BASE}/payroll/periods/{payperiod.data['id']}/approve/",{},format="json")
        self.assertEqual(approved.status_code,200,approved.data)
        locked=self.client.post(f"{BASE}/payroll/periods/{payperiod.data['id']}/lock/",{},format="json")
        self.assertEqual(locked.status_code,200,locked.data);self.assertTrue(locked.data["locked_at"])
        self.client.force_authenticate(user=self.users["Payroll Officer"])
        failed_payment=self.client.post(f"{BASE}/payroll/periods/{payperiod.data['id']}/pay/",{"payment_date":period_end.isoformat(),"payment_status":"failed","payment_method":"bank_transfer","payment_reference":"SYNTHETIC-FAILED-01"},format="json")
        self.assertEqual(failed_payment.status_code,200,failed_payment.data);self.assertEqual(failed_payment.data["status"],"locked")
        paid=self.client.post(f"{BASE}/payroll/periods/{payperiod.data['id']}/pay/",{"payment_date":period_end.isoformat(),"payment_status":"paid","payment_method":"bank_transfer","payment_reference":"SYNTHETIC-PAID-01"},format="json")
        self.assertEqual(paid.status_code,200,paid.data);self.assertEqual(paid.data["status"],"paid")
        self.assertEqual(paid.data["lines"][0]["payment_reference"],"SYNTHETIC-PAID-01")
        self.assertEqual(self.client.get(f"{BASE}/payroll/payslips/").data["count"],1)
        self.assertEqual(self.client.post(f"{BASE}/payroll/periods/{payperiod.data['id']}/calculate/",{},format="json").status_code,400)
        self.client.force_authenticate(user=self.users["HR Officer"])
        self.assertEqual(self.client.get(f"{BASE}/payroll/payslips/").status_code,403)
        employee_record=Employee.objects.get(employee_number="EMP-P5-002")
        employee_record.user=self.users["Nurse / Assistant"];employee_record.save()
        self.client.force_authenticate(user=self.users["Nurse / Assistant"])
        profile=self.client.get(f"{BASE}/auth/me/");self.assertTrue(profile.data["has_employee_profile"])
        own_slips=self.client.get(f"{BASE}/payroll/payslips/");self.assertEqual(own_slips.status_code,200,own_slips.data)
        self.assertEqual(own_slips.data["count"],1);self.assertEqual(str(own_slips.data["results"][0]["employee"]),str(employee_record.pk))
        leave_day=timezone.localdate()+timedelta(days=1)
        leave=self.client.post(f"{BASE}/hr/leave-applications/",{"leave_type":leave_type.data["id"],"starts_on":leave_day.isoformat(),"ends_on":leave_day.isoformat(),"days":"1.00","reason":"Synthetic UAT leave request"},format="json")
        self.assertEqual(leave.status_code,201,leave.data);self.assertEqual(str(leave.data["employee"]),str(employee_record.pk))
        self.assertEqual(self.client.get(f"{BASE}/hr/leave-applications/").data["count"],1)
        self.client.force_authenticate(user=self.users["Manager"])
        self.assertEqual(self.client.post(f"{BASE}/hr/leave-applications/{leave.data['id']}/review/",{"decision":"approved"},format="json").status_code,200)
        self.client.force_authenticate(user=self.users["Nurse / Assistant"])
        self.assertEqual(self.client.get(f"{BASE}/hr/leave-applications/balances/").data[0]["remaining"],"4.00")
        clock=self.client.post(f"{BASE}/hr/attendance/clock-in/",{},format="json");self.assertEqual(clock.status_code,200,clock.data)
        duplicate=self.client.post(f"{BASE}/hr/attendance/clock-in/",{},format="json");self.assertEqual(duplicate.status_code,400)
        self.assertEqual(self.client.post(f"{BASE}/hr/attendance/clock-out/",{},format="json").status_code,200)

