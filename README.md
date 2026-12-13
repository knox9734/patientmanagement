# Carepoint Medical Center (MCMS)

React + Django REST Framework medical-center starter using SQLite for local development.

## Run locally

Backend (Python 3.9+):

```sh
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py seed_roles
python manage.py createsuperuser
python manage.py runserver
```

Frontend (Node.js):

```sh
cd frontend
pnpm install
pnpm dev
```

Open http://localhost:5173. The API is at http://localhost:8000/api/v1/ and Django administration is at http://localhost:8000/admin/.

## Accounts and roles

Sign into Django admin with the superuser account created above. Add staff accounts and assign a group such as `Receptionist`, `Clinician`, `Manager`, or `Auditor`. The `seed_roles` command creates the groups with initial patient and appointment permissions. Django Groups and permissions are checked server-side on each API request. Sign into the React app with the username or email and password you assigned.

## Implemented

- JWT login/logout with short-lived access tokens, refresh rotation, and login throttling.
- Django admin user and group management; account and role changes are audited.
- Role-protected patient and appointment API access.
- Patient registration, search, edit, duplicate warnings, and archive workflow.
- Appointment booking, rescheduling, cancellation with reason, check-in, date/status filtering, and clinician conflict prevention.
- Read-only audit history for authorized roles.
- SQLite database and dashboard summary.

## Still to build

Clinical encounters and signed amendments, prescriptions, medicine inventory and dispensing, suppliers and purchasing, HR, attendance, payroll, MFA, password reset, branch and record-level permissions, full reporting/export, and production hosting, backups, and security hardening remain future work. Use synthetic data only; this development setup is not suitable for real patient records or production.
