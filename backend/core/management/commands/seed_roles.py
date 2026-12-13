from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand

ROLE_PERMISSIONS = {
    "Receptionist": ["view_patient", "add_patient", "change_patient", "view_appointment", "add_appointment", "change_appointment", "check_in_appointment"],
    "Clinician": ["view_patient", "view_appointment", "view_encounter", "add_encounter", "change_encounter", "sign_encounter", "amend_encounter", "view_observation", "add_observation", "view_prescription", "add_prescription", "change_prescription", "authorize_prescription", "cancel_prescription"],
    "Nurse / Assistant": ["view_patient", "view_appointment", "view_encounter", "view_observation", "add_observation"],
    "Manager": ["view_patient", "add_patient", "change_patient", "archive_patient", "view_appointment", "add_appointment", "change_appointment", "check_in_appointment", "view_audit_events", "view_inventoryitem", "view_supplier", "view_stocklocation", "view_stockbatch", "view_stockmovement", "view_purchaseorder", "view_purchaseorderline", "view_goodsreceipt", "view_goodsreceiptline", "view_inventoryalert", "view_stockadjustmentrequest", "view_stockcount", "view_stockcountline", "approve_stock_adjustment", "approve_purchase_order", "view_payrollcomponent", "approve_payrollcomponent", "view_salarystructure", "view_payrollperiod", "view_payrollline"],
    "Auditor": ["view_patient", "view_appointment", "view_audit_events"],
    "Pharmacist": ["view_prescription", "dispense_prescription", "view_dispensingrecord", "add_dispensingrecord", "view_inventoryitem", "view_stocklocation", "view_stockbatch", "view_stockmovement", "view_inventoryalert"],
    "Inventory Officer": ["view_inventoryitem", "add_inventoryitem", "change_inventoryitem", "view_supplier", "add_supplier", "change_supplier", "view_stocklocation", "add_stocklocation", "change_stocklocation", "view_stockbatch", "add_stockbatch", "view_stockmovement", "view_purchaseorder", "add_purchaseorder", "view_purchaseorderline", "add_purchaseorderline", "view_goodsreceipt", "add_goodsreceipt", "view_goodsreceiptline", "add_goodsreceiptline", "view_inventoryalert", "view_stockadjustmentrequest", "add_stockadjustmentrequest", "view_stockcount", "add_stockcount", "view_stockcountline", "add_stockcountline"],
    "HR Officer": ["view_employee", "add_employee", "change_employee", "view_employee_private", "view_employmenthistory", "view_employeedocument", "add_employeedocument", "view_shift", "add_shift", "change_shift", "view_rosterassignment", "add_rosterassignment", "change_rosterassignment", "view_attendanceperiod", "add_attendanceperiod", "view_attendancerecord", "add_attendancerecord", "change_attendancerecord", "view_leavetype", "add_leavetype", "change_leavetype", "view_leaveapplication", "add_leaveapplication", "view_salarystructure"],
    "Payroll Officer": ["view_employee", "view_payrollcomponent", "add_payrollcomponent", "change_payrollcomponent", "view_salarystructure", "add_salarystructure", "view_payrollperiod", "add_payrollperiod", "view_payrollline"],
    "Finance Officer": [],
}

class Command(BaseCommand):
    help = "Create the initial MCMS role groups with least-privilege patient and appointment access."

    def handle(self, *args, **options):
        for role, codenames in ROLE_PERMISSIONS.items():
            group, _ = Group.objects.get_or_create(name=role)
            permissions = Permission.objects.filter(content_type__app_label="core", codename__in=codenames)
            group.permissions.set(permissions)
            self.stdout.write(f"Configured {role}")
