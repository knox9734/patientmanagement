from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.models import Group
from .models import Appointment, AuditEvent, Patient, audit

class AuditedUserAdmin(UserAdmin):
    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        audit(request.user, "user_updated" if change else "user_created", obj, "Account or access settings changed")
    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        audit(request.user, "user_roles_updated", form.instance, "User roles or permissions updated")

class AuditedGroupAdmin(admin.ModelAdmin):
    search_fields = ("name",)
    filter_horizontal = ("permissions",)
    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        audit(request.user, "role_updated" if change else "role_created", obj, "Role permissions changed")
    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        audit(request.user, "role_permissions_updated", form.instance, "Role permission set updated")

class ReadOnlyAuditAdmin(admin.ModelAdmin):
    list_display = ("created_at", "actor", "action", "object_type", "object_id", "summary")
    list_filter = ("action", "object_type", "created_at")
    search_fields = ("actor", "object_id", "summary")
    readonly_fields = ("actor", "action", "object_type", "object_id", "summary", "created_at")
    def has_add_permission(self, request): return False
    def has_change_permission(self, request, obj=None): return False
    def has_delete_permission(self, request, obj=None): return False

admin.site.register(Patient)
admin.site.register(Appointment)
admin.site.register(AuditEvent, ReadOnlyAuditAdmin)
admin.site.unregister(get_user_model())
admin.site.register(get_user_model(), AuditedUserAdmin)
admin.site.unregister(Group)
admin.site.register(Group, AuditedGroupAdmin)
