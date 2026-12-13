import uuid
from django.db import migrations, models
import django.db.models.deletion

class Migration(migrations.Migration):
    initial = True
    dependencies = []
    operations = [
        migrations.CreateModel(
            name="AuditEvent",
            fields=[("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("actor", models.CharField(blank=True, max_length=160)), ("action", models.CharField(max_length=60)),
                ("object_type", models.CharField(max_length=60)), ("object_id", models.CharField(max_length=64)),
                ("summary", models.CharField(blank=True, max_length=240)), ("created_at", models.DateTimeField(auto_now_add=True))],
            options={"ordering":["-created_at"]}),
        migrations.CreateModel(
            name="Patient",
            fields=[("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("patient_number", models.CharField(editable=False, max_length=20, unique=True)),
                ("full_name", models.CharField(max_length=160)), ("date_of_birth", models.DateField(blank=True, null=True)),
                ("gender", models.CharField(blank=True, max_length=40)), ("phone", models.CharField(blank=True, db_index=True, max_length=30)),
                ("email", models.EmailField(blank=True, max_length=254)), ("address", models.TextField(blank=True)),
                ("emergency_contact", models.CharField(blank=True, max_length=160)), ("allergies", models.TextField(blank=True)),
                ("status", models.CharField(choices=[("active", "Active"), ("archived", "Archived")], default="active", max_length=16)),
                ("created_at", models.DateTimeField(auto_now_add=True)), ("updated_at", models.DateTimeField(auto_now=True))]),
        migrations.CreateModel(
            name="Appointment",
            fields=[("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("clinician", models.CharField(max_length=160)), ("service", models.CharField(blank=True, max_length=120)),
                ("starts_at", models.DateTimeField(db_index=True)), ("ends_at", models.DateTimeField()),
                ("reason", models.CharField(blank=True, max_length=240)), ("notes", models.TextField(blank=True)),
                ("status", models.CharField(choices=[("booked", "Booked"), ("confirmed", "Confirmed"), ("checked_in", "Checked in"), ("in_progress", "In progress"), ("completed", "Completed"), ("cancelled", "Cancelled"), ("no_show", "No show")], default="booked", max_length=20)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("patient", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="appointments", to="core.patient"))],
            options={"ordering":["starts_at"]}),
    ]
