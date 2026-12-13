# Phase 5: Workforce development slice

This document covers the local React + Django/SQLite workforce implementation.

## Included workflows

- HR maintains employee profiles and optional login links, employment status, emergency contacts, onboarding/offboarding checklist fields, and effective-dated job, contract, and salary history.
- HR can configure shifts, assign daily rosters, record manual attendance with a reason, and finalize attendance periods. Linked employees can clock in/out and view their own timecard. HR corrections remain pending until a different HR Officer or Manager reviews them. Finalized periods reject new or corrected entries; finalization records absences for scheduled employees without a timecard entry.
- HR configures leave types, allowance balances, and can submit requests. Linked employees can submit and track their own requests; HR or a Manager reviews them. Requests are checked for overlapping dates and remaining annual allowance.
- Payroll staff enter effective-dated salary structures and propose earning, deduction, and employer-contribution components. Fixed amounts are supplied by a salary structure; percentage and hourly components use the configured component rate. Hourly components consume overtime that has passed attendance review.
- Payroll staff prepare a line-by-line preview. A different Manager approves and locks it. Finalized payslips are visible to payroll staff and managers; linked employees can only see their own locked/paid payslips and print from the browser. Payroll staff can record payment date, method, reference, and status after locking.
- Statutory components have no prefilled rates. A Manager must approve the rule, and statutory rules require an effective date and source/version.
- Employee documents use authenticated HR-only upload and download endpoints. They are stored outside Django's static/media serving paths, with a retention date on the document record.

## Role access

| Role | Workforce access |
| --- | --- |
| HR Officer | Employee profiles and documents, job history, shifts/roster, attendance, leave, salary history |
| Payroll Officer | Salary structures, payroll components, payroll preparation, finalized payroll register and payslips |
| Manager | Attendance and leave review, payroll review/approval/lock, read-only payroll data |
| Linked employee | Own clock actions/timecard, own leave requests/balance, own finalized payslips |

Server-side permissions enforce these boundaries; hiding a navigation item is not the authorization control.

## API groups

- `/api/v1/hr/employees/` and nested `documents/` for HR profiles and restricted documents
- `/api/v1/hr/employment-history/`, `/shifts/`, `/roster/`, `/attendance/`, `/attendance-periods/`, `/leave-types/`, and `/leave-applications/`
- `/api/v1/payroll/components/`, `/salary-structures/`, `/periods/`, and `/payslips/`
- Attendance actions include `clock-in`, `clock-out`, `correct`, `review`, and period `finalize`; leave applications provide `review` and `balances`; payroll periods provide `calculate`, `approve`, `lock`, and `pay`.

## Local verification

Run migrations and seed role groups:

```sh
backend/.venv/bin/python backend/manage.py migrate
backend/.venv/bin/python backend/manage.py seed_roles
```

Run the automated workflow suite:

```sh
backend/.venv/bin/python backend/manage.py test core
```

Phase 5 tests read the synthetic HR Officer, Payroll Officer, Manager, and Nurse credentials from `SAMPLE_ACCOUNTS_README.txt`. The suite covers access boundaries, private documents, employee history, attendance review and clocking, leave balances and review, configured payroll calculation, preparer/approver separation, locking, and self-only payslip access.

## Local-only limits

- The test payroll calculation is a configurable preparation preview, not jurisdictional payroll advice. It does not encode Sri Lankan tax, pension, social-security, or other statutory rates. A qualified local payroll specialist must validate rules and sample calculations before payroll use.
- Private employee documents are not encrypted at rest by this SQLite development configuration. Keep real employee documents out of the local test app; production needs encrypted private object storage, retention automation, and security review.
- Clock and attendance entries are an operational first slice; biometric imports, advanced roster planning, leave carryover/accrual policy, and organization-specific holiday/overtime rules remain follow-on work.
- Live SQLite contains a synthetic demo employee (`DEMO-HR-001`), demo shift (`Synthetic Demo Day Shift`), leave type, and pending request. The request is intentionally left pending to demonstrate the Manager approval queue. These are synthetic development records, not staff data.
