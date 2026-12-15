# School Management System (SMS)

A focused school management system with exactly five modules:

1. **Manage Students** – registration, profiles, photos, transfer, deactivate, delete
2. **Attendance** – daily Present / Absent / Late sheets, percentages, trends, frequent absentees
3. **Examination** – examinations, CA + exam components, marks entry, grades, positions, comparisons
4. **Reports** – student, class and school-wide reports (on screen, print, PDF)
5. **Central Command Centre** – one school-wide monitoring dashboard for the Headteacher / Super Administrator

Login, accounts, permissions, school setup, settings, audit log and backups are supporting functions. They live in the user menu (top right), not in the sidebar.

## Technology (and one honest deviation)

| Layer | Used here |
|---|---|
| Backend | Python 3.10+ / Flask |
| Database | SQLite (WAL mode, foreign keys on, transactions, indexes, partial unique indexes, triggers) |
| PDF | ReportLab (bundled DejaVu fonts) |
| Images | Pillow (photos and logo are re-encoded, so uploads cannot carry scripts) |
| Frontend | Dependency-free ES modules, hand-written CSS, custom SVG charts |

The original brief suggested React/Tailwind and PostgreSQL/MySQL. The build environment had no package-network access, so this version uses the stack above. It needs no build step. SQLite is a real relational database (it is not browser storage) and comfortably handles a single school. To move to PostgreSQL later, the SQL is confined to `smsapp/db.py`, `smsapp/migrations/` and a small number of queries. See *Limitations*.

## Quick start (development)

```bash
python3 -m venv venv && . venv/bin/activate
pip install -r requirements-dev.txt
python manage.py init                 # creates data/sms.db
python manage.py create-admin         # first Super Administrator (or use the browser first-run screen)
python manage.py seed-demo            # OPTIONAL: clearly labelled demonstration school
python -c "from smsapp import create_app; create_app().run(port=5000)"
```

Open <http://localhost:5000>. Click **Register your school** and enter the school name, your full name, then a password. A unique username (for example `johnmensah01`) is generated and shown before you finish; you sign in with it. Each registered school gets its own private database, so schools never see one another's data. The welcome screen shows a one-time **recovery code**; keep it safe, it lets you reset a forgotten password without email.

CLI equivalents: `python manage.py create-admin --school-name "My School" --full-name "John Mensah"`; `backup` backs up every school; `restore FILE --school ID` restores one.

### Demonstration data

`python manage.py seed-demo` adds a fictional school: 5 classes, 60 students, 7 accounts, 15 days of attendance and two examinations. Everything is flagged `is_demo` and shows a **Demo** badge. Demo accounts all use the password `Demo#School2026`: `headteacher`, `d.owusu`, `g.mensah`, `p.asante`, `a.boateng`, `k.adjei`, `e.quaye`.

**Remove it before real use:** `python manage.py purge-demo`, or Administration > Settings and branding > *Remove demonstration data*. Real records are never touched. The purge refuses to run if real data depends on demo data. Seeding refuses to run on a database that already holds real students or classes.

## Roles and permissions

| Role | Can do |
|---|---|
| **Super Administrator** | Everything: users, roles/permissions, setup, grading, settings, audit log, backups, all modules |
| **Headteacher / Central Administrator** | School-wide *read-only* monitoring through one login (Command Centre, every class, every report). No teacher passwords are needed. Cannot change records. |
| **Teacher** | Only the classes and subjects assigned to them: students, attendance (class teacher), marks (subject teacher), reports for those classes |

Custom roles can be created, with any combination of 25 permissions. **Every permission is enforced on the server** for each request. Hidden buttons are only a convenience. A teacher requesting another class's data gets "not found", and `/api/command/*` returns 403.

## How the Command Centre keeps its promises

* **Nothing is hard-coded.** Every figure is calculated from saved records on each request.
* **VIEW CLASS** opens the full class (students, attendance, marks, teachers) for authorised administrators without the teacher's credentials.
* **Teacher monitoring separates three different facts:** *website login*, *record submission*, and *verified classroom activity*. The system can prove the first two. It cannot prove a teacher is physically teaching, and it never says so. The screens and reports carry that disclaimer.
* **Alerts are never duplicated.** Each issue has a stable key, and a database unique index allows one open alert per key. Alerts resolve themselves when the condition clears.
* **Missing marks are never zero.** A subject is graded only when every component has a mark. Incomplete results are excluded from averages, pass rates and positions. Positions appear only when a student has every subject complete.
* **Grading scales are configurable** (Administration > Grading scales), not hard-coded.
* **Declining performance** is flagged when a class's average falls by at least the configured number of points versus the previous examination.

## Fees & Dues Management

An administrator-only module (menu item **Fees & Dues Management**, API under `/api/fees`). Money is stored as whole pesewas and shown in GH₵.

- **Access:** two permissions, `fees.view` (read) and `fees.manage` (change). Only the Super Administrator has them by default; grant them to a role (for example a bursar) in Settings > Roles. Every route checks the permission on the server, so teachers cannot read or change anything by typing a URL or calling the API. The Command Centre only includes school totals for users who hold `fees.view`.
- **Set fees:** categories (seven are pre-loaded; add your own), then a fee per category, term and class (or all classes) with its own amount and deadline. Saving charges every active student in that class. Editing a fee changes the template only; students already charged keep their amount.
- **Dues:** one-off charges with a deadline for a class or chosen students. A new amount applies only to students who have not paid towards it yet.
- **Record payment:** search a student by name or student ID, see their balance and fee breakdown, enter the amount, method (Cash, MTN Mobile Money, Telecel Cash, AT Money, Bank Transfer), reference (required for non-cash), date and note, confirm, save. The server validates everything, blocks duplicates (same transaction reference, double-click, identical payment seconds apart), asks for confirmation before accepting more than the balance (the excess is kept as student credit) and runs inside one database transaction. Payments are never edited: a mistake is **reversed** (with a reason) and re-entered.
- **Receipts:** every payment gets a unique receipt number (`REC-2026-000001`) and a receipt built from the stored record. View, print or download it as a PDF at any time from Payments or the student's account. Reversed receipts are clearly marked.
- **Student accounts:** assigned fees and dues, balances, payment and receipt history, previous-term balances, discounts/waivers/scholarships (with reason and approver) and an audit trail.
- **Outstanding fees and reports:** filter by class, year, term, search and sort; daily, weekly, monthly, termly, yearly, by-class, by-category, status and payment-method reports; PDF, Excel and CSV exports.
- **Statuses** (Fully Paid, Partially Paid, Unpaid, Overpaid) are calculated from the records whenever anything changes. A payment is not verified against Mobile Money or the bank: the administrator records it manually.
- **Database (migration 005, additive only):** `fee_categories`, `fee_structures`, `fee_dues`, `student_charges`, `payments`, `payment_allocations`, `receipts`, `payment_reversals`, `fee_adjustments`, `student_credits`, `fee_audit_logs`, `fee_counters` and the view `v_charges`. Existing tables and data are untouched.

## Design system (light and dark)

One fixed palette (Midnight Navy `#101828`, Electric Indigo `#635BFF`, Deep Indigo `#4338CA`, Fresh Teal `#19C6B4`, Golden Amber `#FFB547`, Coral `#F16B86`, plus Cloud White / Soft Grey / Slate / Charcoal neutrals) defined as CSS variables in `static/css/design.css`.
Users switch between light and dark (top bar or profile menu); the choice is saved on the account (`users.ui_prefs`, `{"mode": ...}`) and on the device.

- `node tests/js/audit.mjs` checks the text/background contrast of every token pair in both modes.
- Server-generated PDFs keep their fixed, print-safe colours.

## Configuration

All settings are environment variables (or a `.env` file, see `.env.example`).

| Variable | Meaning |
|---|---|
| `SMS_ENV` | `development` or `production` |
| `SMS_SECRET_KEY` (or `SECRET_KEY`) | Signs session cookies; set a random 32+ character value in production. If missing, a key is generated and kept in the data folder (with a warning). |
| `SMS_DATA_DIR` | Folder for database, photos, backups, logs (default `./data`) |
| `SMS_DATABASE_PATH`, `SMS_UPLOAD_DIR`, `SMS_BACKUP_DIR`, `SMS_LOG_DIR` | Individual overrides |
| `SMS_SESSION_IDLE_MINUTES` / `SMS_SESSION_MAX_HOURS` | Idle and absolute session limits (60 / 12) |
| `SMS_AUTO_BACKUP`, `SMS_BACKUP_KEEP` | Daily automatic backup and how many to keep (1 / 14) |
| `SMS_TRUST_PROXY` | `1` when behind a reverse proxy |
| `SMS_MAX_UPLOAD_MB` | Upload limit (5) |
| `SMS_SMTP_HOST`, `SMS_SMTP_PORT`, `SMS_SMTP_USER`, `SMS_SMTP_PASSWORD`, `SMS_SMTP_FROM` | Optional. When set, email verification and password-reset links are sent. When unset, no email is sent and the recovery code is the way to reset a password |

School name, motto, address, logo, time zone, school days, attendance deadline, thresholds (poor attendance, frequent absences, inactive teachers, decline, support) and refresh rate are edited in **Administration > Settings and branding**. Nothing is hard-coded to a particular school.

### First-time school setup

1. Administration > **School setup**: add the academic year and its terms (mark current), classes, subjects, and the subjects taught in each class.
2. Administration > **Users and permissions**: create teacher and headteacher accounts. The system shows a temporary password once; the user must change it at first sign-in.
3. Administration > **Teaching assignments**: assign each class its class teacher (records attendance) and subject teachers (enter marks).
4. **Manage Students**: register students into classes. **Examination**: create examinations.

## Production deployment

```bash
sudo useradd -r -m -d /opt/sms sms
sudo -u sms git clone <your repo> /opt/sms   # or copy the folder
cd /opt/sms && sudo -u sms python3 -m venv venv && sudo -u sms venv/bin/pip install -r requirements.txt
sudo -u sms cp .env.example .env && sudo -u sms nano .env     # set SMS_SECRET_KEY and SMS_DATA_DIR
sudo mkdir -p /var/lib/sms && sudo chown sms /var/lib/sms
sudo cp deploy/sms.service /etc/systemd/system/ && sudo systemctl enable --now sms
```

* `deploy/nginx.conf` is a reverse-proxy example with HTTPS. **Run behind HTTPS in production.** Cookies are `Secure` and HSTS is sent when `SMS_ENV=production`.
* `Dockerfile` is provided: `docker build -t sms . && docker run -d -p 8000:8000 -e SMS_SECRET_KEY=... -v sms-data:/data sms`.
* `python run.py` serves the app (waitress, one process, many threads) on `$PORT` on any OS.
* **Use a single application process group with threads** (as in the examples). SQLite allows one writer at a time, and the app serialises writes with `BEGIN IMMEDIATE`.
* Health check: `GET /healthz`. Errors are logged to `SMS_LOG_DIR/sms.log` (rotating).
* Upgrades: pull the new code and run `python manage.py init`. Migrations are applied in order and recorded in `schema_migrations`.

## Hosting platforms (Render, Railway, Heroku-style, joytree, etc.)

See **DEPLOY.md** for the exact settings. In short: Python runtime, build `pip install -r requirements.txt`, start `python run.py`, env `SMS_ENV=production`, `SECRET_KEY`, `SMS_DATA_DIR` on a persistent volume. **Never use npm commands.** If a platform reports `npm: not found`, its build/start command is set to an npm command and must be changed. Without a persistent volume, all records are lost at each restart.

## Backups and restore

* A consistent backup (SQLite online backup, integrity-checked) is made **automatically once a day** and kept for `SMS_BACKUP_KEEP` days.
* Manual: Administration > **Backups** > *Back up now*, or `python manage.py backup`. Files can be downloaded from the same page.
* **Restore** (stop the app first): `python manage.py restore data/backups/sms-YYYYmmdd-HHMMSS.db`. The current database is saved aside before it is replaced.
* Uploaded photos and the logo live in `SMS_DATA_DIR/uploads`. Copy that folder as well. `deploy/backup-cron.example` shows an off-site copy. **Keep at least one copy on another machine.**
* Test a restore occasionally on a spare machine.

## Security summary

Scrypt password hashing with a strength policy; account lockout after repeated failures; login rate limit; timing-equalised unknown-user responses; forced change of temporary passwords; signed HttpOnly SameSite cookies; idle and absolute session expiry; session invalidation on password change; CSRF token and Origin check on every write; server-side RBAC and class scoping on every endpoint; parameterised SQL only; strict Content-Security-Policy (`script-src 'self'`, no inline script); data rendered with `textContent` only; image uploads re-encoded; audit log of sign-ins, record changes, settings and exports.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest tests -q        # ~40 s (password hashing is deliberately slow)
```

The suite covers: first-run setup, login/lockout/rate-limit, CSRF and cross-origin, security headers, SQL-injection and XSS inputs, role enforcement (teacher vs other class, headteacher read-only, Command Centre admin-only), student registration/validation/transfer/delete, attendance saving with duplicate prevention and percentages, marks validation, totals/grades/ties/positions, **missing marks never zero**, submit/reopen locking, configurable grading, decline detection, all reports as JSON and PDF, alert de-duplication, persistence across a new app instance, backup and restore, and demo seed/purge.

## Project layout

```
manage.py              command-line tools
smsapp/                Flask application
  api/                 HTTP endpoints, one module per area
  migrations/          SQL schema (applied in order)
  calc.py monitor.py alerts.py   calculation, monitoring and alert engines
  pdfgen.py            PDF renderer
static/                single-page frontend (js/pages = modules, js/lib = helpers)
tests/                 pytest suite
deploy/                systemd, nginx and cron examples
```

## Limitations

* Many schools can share one server (one SQLite file each plus a small master registry). For very large deployments or a multi-server cluster, port to PostgreSQL.
* Reports use the shared structured-document renderer; the PDF layout is tidy but intentionally simple.
* Screen reports with many columns scroll horizontally on narrow screens.
* Email is used only for verification and password reset, and only when SMTP is configured. SMS is not included; alerts and announcements are in-app.
* No school-fees module, by design.
* Teacher "verified classroom activity" requires a physical process (e.g. signed timetable checks). The system records website and record activity only.


## Data safety and updates

All data lives in `SMS_DATA_DIR`, which must be on a persistent volume (see DEPLOY.md, "Updates must never lose data").
`python manage.py status|full-backup|verify-backup|restore-full` and Administration > Backups provide verified
whole-system backups and one-step restore on an empty server. `tests/test_data_safety.py` simulates repeated
redeploys, a wiped server, corrupted/tampered backups and multi-school restores.

## Timetable system

Tabs under Timetable & Calendar: class timetable (versioned sets: draft, published, archived), teacher timetable and workload, exam timetable (school-wide, class, subject, invigilator, venue, calendar), auto-generate, analytics, setup (periods, rooms, teacher availability, lessons per week) and the school calendar.
Rules live in `smsapp/scheduler.py`. The generator is a rule-based constraint solver (depth-first search with a node budget), not an AI model: it never places a teacher or class twice, honours unavailability and lessons per week, and explains why when a timetable is impossible. A timetable with conflicts cannot be published. Permissions: `timetable.manage`, `timetable.publish`, `timetable.exams`.

## Report cards

Workflow: teachers submit marks, the system validates, drafts are generated, remarks/conduct/promotion are added, the Headmaster approves (`reports.approve`), then final PDFs are available. Previews are watermarked. Approved versions are frozen in `report_card_versions`; if marks change afterwards the report is marked "revised" and needs a new version. Colours come from the school badge (Pillow) or a manual choice, always contrast-checked. QR codes link to `#/verify-report/<code>`, a public page that confirms authenticity without showing marks. Class arm is part of the class name (there is no separate arm field).
