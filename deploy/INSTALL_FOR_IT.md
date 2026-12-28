# BenchStock 5.8.0: installation guide for IT

BenchStock keeps a research group's stocks (strains, plant and insect lines, cell lines, plasmids, primers, extracts, and biological and environmental samples), where each tube is stored, and who may see which records. It is a standalone Python web application that runs on a server you control. It is not a SharePoint, Power Platform or Copilot component, and nothing is sent to the authors.

One installation can serve several labs, for example the groups of a department. Each lab's data is kept apart, and inside a lab every record belongs to a project that only its members can open.

## 1. What you need

- One small server or virtual machine on the internal network (Linux is the tested route). About 2 CPU cores, 2 GB of memory and 10 GB of disk is enough for a department's collections. Add disk if groups upload many plate photographs.
- Python 3.10 or newer, or Docker.
- A DNS name and an HTTPS certificate for the address people will use, through your usual reverse proxy.
- Local disk for the data folder. Do not put the database on a network share, because SQLite is not safe there.
- Outbound internet only for installing packages.

## 2. Choose one way to run it

**A. Docker (shortest).** The image is built and started by the project's automated tests on GitHub on every change. Report any build error as a bug.

```
cp deploy/lab.env.example deploy/lab.env      # then edit lab.env
docker compose -f deploy/docker-compose.yml up -d --build
```

The app listens on 127.0.0.1:8000 and keeps everything in the volume `benchstock-data`.

**B. Linux service without Docker.** Tested with gunicorn and the included backup script.

```
sudo useradd -r -m benchstock
sudo mkdir -p /opt/benchstock /var/lib/benchstock && sudo chown benchstock: /opt/benchstock /var/lib/benchstock
# copy this folder's contents into /opt/benchstock, then:
sudo -u benchstock python3 -m venv /opt/benchstock/venv
sudo -u benchstock /opt/benchstock/venv/bin/pip install -r /opt/benchstock/requirements.txt gunicorn
sudo -u benchstock cp /opt/benchstock/deploy/lab.env.example /opt/benchstock/.env     # then edit .env
sudo cp /opt/benchstock/deploy/benchstock.service /etc/systemd/system/
sudo systemctl enable --now benchstock
```

**C. Windows.** The production server (gunicorn) does not run natively on Windows. Use Docker Desktop (option A) or Ubuntu under WSL2 (option B). Flask's built-in server works for a short trial on a test machine only.

Then put the reverse proxy in front. Examples are in `deploy/Caddyfile.example` and `deploy/nginx.conf.example`. Keep the app on one worker process (threads are fine), because the sign-in rate limits are kept in memory.

## 3. Settings

Everything is set in the `.env` or `lab.env` file, with each line explained in `deploy/lab.env.example`. The ones that matter most:

- `ADMIN_USERNAME` and `ADMIN_PASSWORD` create the platform administrator on first start only. This account sets up labs and can suspend one, but cannot open any lab's records.
- `PUBLIC_BASE_URL` is the address printed on QR labels. Without it, QR codes can point to the wrong host.
- `FORCE_HTTPS_COOKIES=1` and `TRUST_PROXY_HEADERS=1` only when the HTTPS proxy is in place. With plain http, leave them off or sign-ins will not stick.
- `APP_DATA_DIR` holds the database, photos, 3D models and the session key. It is the one folder to back up.
- `PRODUCT_NAME` changes the name shown in the pages, if your institution wants its own.
- `ID_PREFIX` is the first part of new record IDs (`BS` by default, as in BS-PLS-0001). Set `ID_PREFIX=MDL` when upgrading a Microbial Digital Library so new IDs match the old ones.
- `REQUIRE_TWO_FACTOR=admins` (or `everyone`) makes those accounts use an authenticator code.
- `OIDC_ISSUER`, `OIDC_CLIENT_ID` and `OIDC_CLIENT_SECRET` turn on institution sign-in. Register the redirect address `https://<your address>/sso/callback` with your identity provider.
- `SMTP_HOST`, `SMTP_PORT`, `SMTP_SECURITY`, `SMTP_USERNAME`, `SMTP_PASSWORD` and `SMTP_FROM` let people who forget their password get a reset link by email (it is built from `PUBLIC_BASE_URL`, so set that too). Without them, lab administrators make reset links from the Admin page, and `python reset_password.py USERNAME` makes one on the server.

## 4. First start

1. Open the address and sign in as the platform administrator.
2. On the Platform admin page, create a one-time activation code for each lab.
3. Each lab's lead (the PI or lab manager) uses the code on the sign-up page to create the lab and becomes its administrator.
4. The lab administrator creates accounts for group members, or shares the lab's join code so people can ask for an account and be approved.
5. Group members create projects for their work and share each project's access code with the people who should see it. The project's owner approves each request.

## 5. People, projects and access

- **Roles.** A lab administrator can open every project in the lab. Everyone else sees only the projects they own or have been given access to, as viewer (read only) or editor.
- **Who can see what.** Admin > Who can see what lists every project in the lab with its owner and members, and the lab's access history. It downloads as a spreadsheet for audits.
- **Access history.** Requests, approvals, removals, role changes, new or switched-off codes, hand-overs and lockouts are recorded with who, to whom and when. The application never changes or deletes these entries.
- **Wrong codes.** After 5 wrong project codes in 15 minutes an account must wait before trying again.
- **People leaving.** Before deactivating someone's account, hand their projects to another person (open the project, then "Hand the project to someone else"). Deactivating an owner takes the administrator straight to the access report, which marks their projects. Archiving a project switches its code off.
- **Storage.** The storage map shows every position in use. Positions used by projects a person cannot open are shown as occupied, with no details, so tubes are not put in the same place.
- **Several people at once.** One person writes to the database at a time, so a save landing during someone else's import waits its turn (up to 30 seconds, `DB_BUSY_WAIT_MS`) rather than failing. Signing in writes too, so it waits the same way. A spreadsheet import of a few thousand rows takes well under a second; an import of tens of thousands makes others wait a moment. The database is put in write-ahead logging mode on first run, which is also why it must be on local disk, not a network share.
- **NCBI lookups.** The server makes HTTPS requests to `eutils.ncbi.nlm.nih.gov` and `api.ncbi.nlm.nih.gov` when someone fills in or checks a sequencing record. Allow them through the firewall or proxy, or set `NCBI_LOOKUPS=0`. Run `python ncbi.py` on the server to check. An `NCBI_API_KEY` and `NCBI_EMAIL` are optional but NCBI asks for them.
- **Scanning labels.** Phones scan labels with the camera only over HTTPS (or on localhost); the app allows the camera for its own pages and nothing else. Without HTTPS people can still take a photo of a label, which the server reads.
- **Attached files.** Files attached to records are stored in `uploads/files/` in the data folder under random names, up to 25 MB each (`ATTACHMENT_MAX_MB`). Set the web server's upload limit (for nginx, `client_max_body_size`) at least that high. They are in the nightly backup with the rest of `uploads/`.
- **Data category.** Each record is labelled public, internal, confidential or restricted, and has a source (another laboratory, a culture collection or supplier, isolated in the lab, field or environmental sampling, clinical, an online database, or other). The label guides people; access is set by the project.

## 6. Sequence data files

Sequence records list where data files are kept (a path and a checksum); the files themselves stay on your storage and are never uploaded. On a machine that can read that storage, `python verify_sequence_files.py check --root /path/to/sequence/data --csv report.csv` checks each listed file and never reads outside that folder. Run it after moving data, or on a schedule.

## 7. Backups and updates

- Run `python backup.py --keep 14 --verify --dest /path/to/backups` nightly. It uses SQLite's online backup, so it is safe while the app runs, and `--verify` restores each new archive into a temporary folder to prove it can be read. Archives contain every lab's data, so store them like the database and copy them off the machine. Each run is recorded in `backup_status.json` in the data folder; the Admin pages warn when the newest backup is more than two days old.
- Run `python send_reminders.py` once a day (for example `10 7 * * *`). It sends each lab's weekly list of checks that are due, retries mail that failed, and removes records kept in the recycle bin longer than 30 days. Without the SMTP settings it sends nothing.
- `/health` answers without signing in, for monitoring: `{"status": "ok", "database": "ok", "backup": "ok", ...}`. It returns HTTP 503 if the database does not answer, and "warning" when the backup is old, missing or never checked. It says nothing about labs or records.
- To restore, stop the app and run `python restore.py ARCHIVE --force`. It checks the archive first and keeps the data it replaces in a `pre-restore` folder. The project's tests run a full backup and restore on every change; still, restore one backup on a test machine (`--into /tmp/check`) before you rely on it.
- To update, back up, replace the code folder with the new release, keep the same data folder and restart. The database upgrades itself. An installation of the Microbial Digital Library 4.6 or earlier upgrades too: each lab gets a "General" project holding its existing records. From 5.0.0, environmental samples become records with their old IDs, and their isolates are linked to them.

## 8. Fitting in with SharePoint, Power BI and Copilot

- **SharePoint and Teams:** add a link or a quick link on the group's SharePoint site. Embedding the app in a page or a Teams tab does not work as it is, because the app sends the header `X-Frame-Options: SAMEORIGIN` and uses `SameSite=Lax` cookies.
- **Power BI:** there is no live connector. A lab administrator can download a ZIP of CSV files with the lab's records, and a project's editors can download that project's records. Those files can be placed in SharePoint and read by Power BI on a schedule.
- **Copilot:** not connected. The optional AI helpers use their own key (`ANTHROPIC_API_KEY`) and stay off when it is not set. When on, a question and a summary of the records the person can see go to the AI provider. Leave it unset unless you approve it.

## 9. Security facts for your review

See `SECURITY.md` for the full list. In short:

- Passwords are stored hashed. Every form carries a CSRF token. An account locks for 15 minutes after 6 wrong passwords, and each IP address is limited to 20 sign-in and 20 sign-up attempts per 5 minutes. Session cookies are HttpOnly and SameSite=Lax.
- Labs on one installation are kept apart, and inside a lab records are limited to their project's members and the lab administrators. In the project's own tests nobody could read, change, search, print, export or fetch a record or file they had no access to.
- Whoever can read the server's disk can read every lab's data, because it is not encrypted at rest. Use disk encryption if your policy requires it.
- Two-step sign-in with authenticator apps; `REQUIRE_TWO_FACTOR=admins` or `=everyone` makes it compulsory.
- Single sign-on through OpenID Connect (Entra ID, Google Workspace, Okta, Keycloak, or a SAML bridge). See README, "Deploying for real use", step 6.
- A Content-Security-Policy on every page that refuses injected scripts.
- No independent security review has been done, and the tool is not validated for GLP or GMP records. `docs/SECURITY_REVIEW_BRIEF.md` is written for whoever does that review.

## 10. Quick checks after installing

- The sign-in page opens over HTTPS and the browser shows a valid certificate.
- You can create a lab, sign in as its administrator, create a project, add a record and upload a plate photo.
- A second test account cannot see that record until it is given the project's code and approved.
- A printed label's QR code opens the record from a phone on the network.
- Admin > Who can see what lists the project and its members.
- A backup file appears after running `backup.py`, and the data folder is the one you expect.

Problems and questions: see `SECURITY.md` for how to report a security issue, and `README.md` for the full documentation.
