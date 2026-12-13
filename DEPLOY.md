# Deploying on a hosting platform

This is a **Python** project. It has no `package.json`, so **npm is never needed**.
If your log says `npm: not found`, the platform's *Build/Install command* or *Start command* is set to an npm command. Change them to:

| Setting | Value |
|---|---|
| Runtime / language | Python (3.10 or newer; 3.13 is fine) |
| Build / Install command | `pip install -r requirements.txt` |
| Start command | `python run.py` |
| Port | the platform's `PORT` variable is used automatically |

Environment variables (Settings > Environment Variables):

| Name | Value |
|---|---|
| `SMS_ENV` | `production` |
| `SECRET_KEY` | a random 32+ character string, e.g. from `python -c "import secrets; print(secrets.token_hex(32))"` |
| `SMS_DATA_DIR` | a folder on a **persistent volume**, e.g. `/data` |
| `SMS_TRUST_PROXY` | `1` (the platform sits behind a proxy that provides HTTPS) |

Upload the **contents** of the project so that `run.py`, `requirements.txt` and the `smsapp` folder are at the top level of the repository.

Open the site: the first screen creates the Super Administrator. Without a persistent volume, records are lost whenever the container restarts.

---

## Updates must never lose data (read this before every deploy)

**Why data disappears after a redeploy.** SMS keeps all customer data (accounts, students, attendance, results,
fees, uploads) in `SMS_DATA_DIR`. Platforms such as Joytree build a *brand-new container* for every deploy. If
`SMS_DATA_DIR` is inside the app folder (the default `./data`) or on the container's own disk, the new container
starts empty, the site shows the first-run screen, and every school looks "deleted". The code is not at fault; the
folder was simply never kept. **Code and data must live in different places.**

### One-time fix
1. In your hosting panel attach a **persistent volume / disk** and mount it at `/data`.
2. Set `SMS_DATA_DIR=/data` and `SMS_ENV=production`.
3. Optional hard stop: set `SMS_REQUIRE_PERSISTENT=1`. The app then *refuses to start* on a disk that is not
   persistent, instead of quietly starting empty.
4. Optional second copy: set `SMS_OFFSITE_BACKUP_DIR` to another disk/share; every daily full backup is copied there.
5. If your host cannot give you a persistent volume, do not rely on the server's disk. Download a **full system
   backup** before each deploy and restore it afterwards (below). Moving to a host with a volume is the real fix.

After deploying, sign in as the Super Administrator: **Administration > Backups** shows "Data folder is on a
persistent location" when it is right, and a red warning on every page when it is not. `python manage.py status` says the same.

### Safe update procedure
1. `bash scripts/predeploy_check.sh` (or Administration > Backups > *Create full backup* and download it).
   This writes one zip with every school, then re-reads it and checks checksums and database integrity.
2. Deploy the new code. Never delete `/data`, never run `rm`, and never reset or re-create the database.
3. On start the app only *adds* what is missing: migrations are additive and numbered (`smsapp/migrations`), each
   applied once and recorded; nothing is dropped, truncated or re-seeded. Demo data is never added automatically.
4. Sign in and confirm students, attendance and results are there.

### If a school's data is ever missing
Open the site's welcome page and choose **Restore all schools from a backup file**, then upload the latest
`sms-full-*.zip`. This works only on an empty server, brings back every school, user, record and upload, and everyone
signs in with the same username and password. Command line equivalent:
`python manage.py restore-full sms-full-YYYYMMDD-HHMMSS.zip` (add `--force` to replace existing data; the current
data is saved first).

### Backups
- Automatic: a verified full-system zip daily (newest `SMS_BACKUP_KEEP`, default 14), plus per-school database copies.
- Manual: Administration > Backups (school admins: their own school database; platform owner: the full system zip).
- `python manage.py verify-backup FILE` proves a file is restorable without touching live data.
- Practise a restore on a spare server now and then; a backup you have never restored is a guess.

### If a page seems stuck on "Loading..."
The app now cuts every request off after 30 seconds, retries a failed read once, shows a "Try again" message, and
shows a Reload screen if it has not started within 15 seconds. Administrators can open Administration > System health
to see database status, disk space, the last backup result and recent technical errors (browser errors are reported there too).
A stale browser copy is the most common cause after an update: clear the site's data or hard-refresh.
Deleted students go to Manage Students > Recycle bin and can be restored with their attendance and marks.

---

## Durable storage in PostgreSQL (for hosts without a persistent disk, e.g. Joytree)

If your host erases the app's disk on every deploy and offers a managed PostgreSQL database, connect it and the
data survives anyway.

1. Create the PostgreSQL database in your hosting panel and **set a long random password** (20+ characters).
2. In the app's environment variables add `DATABASE_URL` with the database's **internal** connection string, e.g.
   `postgresql://USER:PASSWORD@localhost:14014/DBNAME` (the host/port are shown on the database's Connect tab).
   The app also accepts `SMS_PG_URL`. Optional: `SMS_PG_SYNC_SECONDS` (default 30), `SMS_PG_KEEP` (default 10).
3. Deploy. The app keeps working from its fast local files, and copies every change to PostgreSQL as a verified full
   snapshot within ~30 seconds, and again when the server is told to stop for a redeploy.
4. On start-up, **if the local disk holds no schools** (a fresh container) the newest complete snapshot is restored
   automatically before the first page loads: schools, accounts, students, attendance, results, fees and uploads.
   If the local disk already has data it is never overwritten, and an empty server never pushes over good snapshots.
5. Check Administration > System health > "Durable copy in PostgreSQL" (shows the time of the latest snapshot).

Limits: it is a copy made every ~30 seconds, not a per-keystroke database, so a crash can lose the last half-minute of
changes. Do not run two *different* servers against the same PostgreSQL database. During a deploy there can be a few
seconds where old and new containers both run; avoid editing data during a deploy. Keep downloading full backups too.

## Single-school mode
Set `SMS_SINGLE_SCHOOL=1` to run this as one school's system. The first school can still be created; after that the Register/Create Account pages are hidden and `/api/auth/register` is refused. Existing schools and data are not touched.

## Sending results to parents (SMS / WhatsApp)
Nothing is sent until you configure a provider under Parent Messaging > Settings (or by environment variables). You need: an Arkesel API key or Hubtel client ID/secret plus an approved sender ID; for WhatsApp, a Cloud API Phone Number ID, access token, an approved template (one body variable) and the app secret, with the callback URL shown in Settings registered in Meta. Use the Test buttons first. Delivery is only shown as Delivered/Read when the provider reports it.

## Requiring two-factor sign-in
Set `SMS_REQUIRE_MFA=1` and every account that can manage users, roles, settings or backups must turn on authenticator-app sign-in before using anything else (the server blocks all other requests until they do). Tell your administrators first, and make sure at least one of them has saved their backup codes, because there is no email-based bypass.
