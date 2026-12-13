from rest_framework.permissions import BasePermission, SAFE_METHODS


class ModulePermission(BasePermission):
    """Use Django's model permissions and configured Groups for every API action."""
    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True
        model = getattr(view, "permission_model", None)
        if model is None:
            return False
        action = getattr(view, "action", "list")
        if action in ("list", "retrieve") or request.method in SAFE_METHODS:
            codename = "view_" + model._meta.model_name
        elif action == "create":
            codename = "add_" + model._meta.model_name
        elif action in ("archive",):
            codename = "archive_patient"
        elif action == "check_in":
            codename = "check_in_appointment"
        elif action in ("destroy",):
            return False
        else:
            codename = "change_" + model._meta.model_name
        return user.has_perm(f"{model._meta.app_label}.{codename}")


class AuditPermission(BasePermission):
    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated and (
            request.user.is_superuser or request.user.has_perm("core.view_audit_events")
        ))


class DashboardPermission(BasePermission):
    def has_permission(self, request, view):
        user = request.user
        dashboard_roles = {
            "Receptionist", "Clinician", "Nurse / Assistant", "Manager", "Inventory Officer",
            "Pharmacist", "HR Officer", "Payroll Officer", "Auditor",
        }
        return bool(user and user.is_authenticated and (
            user.is_superuser or user.groups.filter(name__in=dashboard_roles).exists()
        ))


class ClinicalPermission(BasePermission):
    """Clinical routes are role-gated for staff; administrators have full access."""
    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True
        groups = set(user.groups.values_list("name", flat=True))
        if not groups.intersection({"Clinician", "Nurse / Assistant"}):
            return False
        action = getattr(view, "action", "list")
        if action in ("list", "retrieve", "amendments", "observations") and request.method in SAFE_METHODS:
            code = "view_encounter"
        elif action == "create": code = "add_encounter"
        elif action in ("update", "partial_update"): code = "change_encounter"
        elif action == "sign": code = "sign_encounter"
        elif action == "amendments": code = "amend_encounter"
        elif action == "observations": code = "add_observation"
        else: return False
        # Nurses can read assigned encounter context and record observations only.
        if "Nurse / Assistant" in groups and action not in ("list", "retrieve", "observations"):
            return False
        return user.has_perm(f"core.{code}")


class PrescriptionPermission(BasePermission):
    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True
        groups = set(user.groups.values_list("name", flat=True))
        action = getattr(view, "action", "list")
        if "Clinician" in groups:
            code = {"list":"view_prescription", "retrieve":"view_prescription", "create":"add_prescription",
                    "update":"change_prescription", "partial_update":"change_prescription",
                    "authorize":"authorize_prescription", "cancel":"cancel_prescription"}.get(action)
        elif "Pharmacist" in groups:
            code = {"list":"view_prescription", "retrieve":"view_prescription", "dispense":"dispense_prescription"}.get(action)
        else:
            return False
        return bool(code and user.has_perm(f"core.{code}"))


class InventoryPermission(BasePermission):
    """Inventory routes are role-gated for staff; administrators have full access."""
    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True
        roles = set(user.groups.values_list("name", flat=True))
        action = getattr(view, "action", "")
        if action in ("list", "retrieve") or request.method in SAFE_METHODS:
            if request.path.endswith("/inventory/stock/") or request.path.endswith("/inventory/alerts/"):
                return bool(roles.intersection({"Inventory Officer", "Manager", "Pharmacist"}))
            if request.path.endswith("/acknowledge/"):
                return bool(roles.intersection({"Inventory Officer", "Manager", "Pharmacist"}))
            return bool(roles.intersection({"Inventory Officer", "Manager"}))
        if action == "approve":
            permission = getattr(view, "approval_permission", "approve_stock_adjustment")
            return "Manager" in roles and user.has_perm(f"core.{permission}")
        if action in ("acknowledge",) or request.path.endswith("/acknowledge/"):
            return bool(roles.intersection({"Inventory Officer", "Manager", "Pharmacist"}))
        return "Inventory Officer" in roles
