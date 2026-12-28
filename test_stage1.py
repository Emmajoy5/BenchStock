"""Tests for the 5.3 safeguards: change history, edit conflicts, the recycle
bin, check rules (failed stays red, no future dates, voiding), reminder
emails, backup status and /health, and defined storage.

Run with:  python test_stage1.py
Uses a temporary data folder, so it never touches a real installation.
"""
import atexit
import csv
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from datetime import date, timedelta

_TEST_DATA = tempfile.mkdtemp(prefix="bs-stage1-test-")
os.environ["APP_DATA_DIR"] = _TEST_DATA
os.environ.setdefault("ADMIN_USERNAME", "superadmin")
os.environ.setdefault("ADMIN_PASSWORD", "stage1-test-super-1")
for k in ("SMTP_HOST", "SMTP_FROM", "PUBLIC_BASE_URL"):
    os.environ.pop(k, None)
atexit.register(shutil.rmtree, _TEST_DATA, True)

import app as core                     # noqa: E402
import audit                           # noqa: E402
import recycle                         # noqa: E402
import reminders                       # noqa: E402

core.app.config["TESTING"] = True
core.app.config["REQUIRE_ACTIVATION_CODE_OVERRIDE"] = False
core.init_db_if_needed()
failures = []


def check(label, condition):
    print(f"{label:72s} -> {'OK' if condition else 'FAIL'}")
    if not condition:
        failures.append(label)


def client(username=None, password=None):
    c = core.app.test_client()
    if username:
        c.post("/login", data=dict(username=username, password=password))
    return c


def one(sql, args=()):
    conn = core.db()
    row = conn.execute(sql, args).fetchone()
    conn.close()
    return row


def run(sql, args=()):
    conn = core.db()
    conn.execute(sql, args)
    conn.commit()
    conn.close()


def history(cid):
    conn = core.db()
    rows = conn.execute("SELECT * FROM record_history WHERE record_key=? ORDER BY history_id", (cid,)).fetchall()
    conn.close()
    return rows


def flashes(resp):
    import re
    return " | ".join(re.findall(r'class="flash[^"]*"[^>]*>(.*?)</div>', resp.get_data(as_text=True), re.S))


# --- a lab with an administrator and two members ------------------------------------------
client().post("/signup", data=dict(lab_name="Clinical Micro Lab", username="prof", password="Prof-pass-2026xyz",
                                   full_name="Prof Ade"))
adm = client("prof", "Prof-pass-2026xyz")
for u in ("ola", "kemi", "viewer1"):
    adm.post("/admin/users", data=dict(username=u, password="Member-pass-9876", role="user", full_name=u.title()))
ola, kemi, view = (client(u, "Member-pass-9876") for u in ("ola", "kemi", "viewer1"))
ola.post("/projects/new", data=dict(name="Isolates"))
P = one("SELECT project_id FROM projects WHERE name='Isolates'")[0]
TID = one("SELECT tenant_id FROM projects WHERE project_id=?", (P,))[0]
kemi_id = one("SELECT user_id FROM users WHERE username='kemi'")[0]
view_id = one("SELECT user_id FROM users WHERE username='viewer1'")[0]
run("INSERT INTO project_members (project_id, user_id, role, status) VALUES (?,?,?,?)", (P, kemi_id, "editor", "active"))
run("INSERT INTO project_members (project_id, user_id, role, status) VALUES (?,?,?,?)", (P, view_id, "viewer", "active"))
store = dict(storage_freezer="-80 A", storage_box="Box 1")


def add_strain(who, genus="Staphylococcus", species="aureus", strain=None, **extra):
    data = dict(record_type="microbial_strain", project_id=str(P), genus=genus, species=species, **store)
    if strain:
        data["strain"] = strain
    data.update(extra)
    r = who.post("/species/new", data=data, follow_redirects=True)
    row = one("SELECT collection_id FROM organisms WHERE genus=? AND species=? ORDER BY organism_id DESC",
              (genus, species))
    return (row[0] if row else None), r


# --- change history -----------------------------------------------------------------------------
cid, r = add_strain(ola, strain="SA-1", notes="From a blood culture", storage_position="A1")
check("(setup) a strain is added", cid == "BS-STAAUR-001")
h = history(cid)
check("adding a record writes a history entry with its values", h and h[0]["action"] == "created"
      and any(x["field"] == "Notes" and x["new_value"] == "From a blood culture" for x in h)
      and h[0]["username"] == "Ola")
page = ola.get(f"/species/{cid}/edit").get_data(as_text=True)
check("the edit form carries the record's version", 'name="_version"' in page and 'name="_opened"' in page)


def form_of(page):
    import re
    out = {}
    for m in re.finditer(r'<input[^>]*name="([^"]+)"[^>]*>', page):
        tag = m.group(0)
        if 'type="file"' in tag or 'type="checkbox"' in tag:
            continue
        v = re.search(r'value="([^"]*)"', tag)
        out[m.group(1)] = (v.group(1) if v else "").replace("&#39;", "'").replace("&amp;", "&")
    for m in re.finditer(r'<select[^>]*name="([^"]+)"[^>]*>(.*?)</select>', page, re.S):
        sel = re.search(r'<option value="([^"]*)"[^>]*selected', m.group(2))
        out[m.group(1)] = sel.group(1) if sel else ""
    for m in re.finditer(r'<textarea[^>]*name="([^"]+)"[^>]*>(.*?)</textarea>', page, re.S):
        out[m.group(1)] = m.group(2)
    return out


f = form_of(page)
f.update(media="Mannitol salt agar", notes="Coagulase positive.")
r = ola.post(f"/species/{cid}/edit", data=f, follow_redirects=True)
h = history(cid)
edits = [x for x in h if x["action"] == "edited" and x["field"]]
check("an edit lists each changed field with before and after",
      any(x["field"] == "Media" and x["old_value"] == "" and x["new_value"] == "Mannitol salt agar" for x in edits)
      and any(x["field"] == "Notes" and x["old_value"] == "From a blood culture"
              and x["new_value"] == "Coagulase positive." for x in edits))
check("...and only the fields that changed", not any(x["field"] == "Genus" for x in edits))
ola.post(f"/species/{cid}/edit", data=dict(form_of(ola.get(f"/species/{cid}/edit").get_data(as_text=True))))
check("saving without a change adds nothing", len([x for x in history(cid) if x["action"] == "edited"
                                                   and x["field"] is None]) == 1)
r = ola.get(f"/species/{cid}")
check("the record page shows recent changes", b"Recent changes" in r.data and b"Mannitol salt agar" in r.data)
r = ola.get(f"/species/{cid}/history")
check("the full history page opens for someone who can see the record", r.status_code == 200
      and b"From a blood culture" in r.data)
r = ola.get(f"/species/{cid}/history?format=csv")
rows = list(csv.reader(io.StringIO(r.get_data(as_text=True).lstrip("﻿"))))
check("...and downloads as CSV", rows[0][:3] == ["when_utc", "record_id", "record"] and any("From a blood culture" in x for x in rows))
check("a viewer can read it too", view.get(f"/species/{cid}/history").status_code == 200)
check("the lab-wide history is for administrators only", ola.get("/admin/history").status_code == 403
      and adm.get("/admin/history").status_code == 200 and cid.encode() in adm.get("/admin/history?q=STAAUR").data)
check("...and filters by person", b"Mannitol" in adm.get("/admin/history?who=Ola").data
      and b"Mannitol" not in adm.get("/admin/history?who=Kemi").data)
conn = core.db()
try:
    conn.execute("UPDATE record_history SET new_value='forged' WHERE record_key=?", (cid,))
    conn.commit()
    tampered = True
except sqlite3.DatabaseError:
    tampered = False
try:
    conn.execute("DELETE FROM record_history WHERE record_key=?", (cid,))
    conn.commit()
    deleted = True
except sqlite3.DatabaseError:
    deleted = False
conn.close()
check("history rows cannot be changed or deleted, even directly in the database", not tampered and not deleted)

# --- edit conflicts -----------------------------------------------------------------------------
page_ola = ola.get(f"/species/{cid}/edit").get_data(as_text=True)
page_kemi = kemi.get(f"/species/{cid}/edit").get_data(as_text=True)
fk = form_of(page_kemi)
fk.update(media="Columbia agar")
kemi.post(f"/species/{cid}/edit", data=fk)
fo = form_of(page_ola)
fo.update(notes="My note from the old form")
r = ola.post(f"/species/{cid}/edit", data=fo)
check("a save made from an out-of-date form is stopped", r.status_code == 409
      and b"someone else changed this record" in r.data)
check("...it shows what the other person changed", b"Columbia agar" in r.data and b"Kemi" in r.data)
check("...and nothing of the old form was saved", one("SELECT media, notes FROM organisms WHERE collection_id=?",
                                                      (cid,))[:] == ("Columbia agar", "Coagulase positive."))
check("...while the person's own typing is kept on the form", b"My note from the old form" in r.data)
fo2 = form_of(r.get_data(as_text=True))
fo2.update(notes="My note from the old form")
r = ola.post(f"/species/{cid}/edit", data=fo2, follow_redirects=True)
check("saving again after reading the notice keeps their version", one(
    "SELECT notes FROM organisms WHERE collection_id=?", (cid,))[0] == "My note from the old form")
log_page = ola.get(f"/species/{cid}").get_data(as_text=True)
r = kemi.post(f"/species/{cid}/log-revival", data=dict(growth_success="pass", revival_date=date.today().isoformat()))
fo3 = form_of(page_ola)
r = ola.post(f"/species/{cid}/edit", data=fo3)
check("a check logged meanwhile also stops a stale save", r.status_code == 409)

# --- checks: failed stays red, no future dates, voiding -------------------------------------------
cid2, _ = add_strain(ola, "Escherichia", "coli", "EC-9", viability_category="periodic", revival_interval_days="30",
                     revival_baseline_date=(date.today() - timedelta(days=10)).isoformat())
org = one("SELECT * FROM organisms WHERE collection_id=?", (cid2,))
check("the date of an earlier check counts as the start of the schedule",
      org["last_revival_date"] == (date.today() - timedelta(days=10)).isoformat()
      and core.org_revival_status(org)["status"] == "notDue")
r = ola.post(f"/species/{cid2}/log-revival", data=dict(growth_success="pass",
                                                       revival_date=(date.today() + timedelta(days=3)).isoformat()),
             follow_redirects=True)
check("a check dated in the future is refused", b"in the future" in r.data
      and one("SELECT COUNT(*) FROM revival_log WHERE organism_id=?", (org["organism_id"],))[0] == 0)
r = ola.post(f"/species/{cid2}/log-revival", data=dict(revival_date=date.today().isoformat()), follow_redirects=True)
check("a check without a result is refused", b"passed or failed" in r.data)
core.app.config["MAIL_OUTBOX"] = []
os.environ.update(SMTP_HOST="mail.example.org", SMTP_FROM="benchstock@example.org",
                  PUBLIC_BASE_URL="https://bench.example.org")
run("UPDATE users SET email=? WHERE username='prof'", ("prof@example.org",))
run("UPDATE users SET email=? WHERE username='ola'", ("ola@example.org",))
run("UPDATE users SET email=? WHERE username='kemi'", ("kemi@example.org",))
r = kemi.post(f"/species/{cid2}/log-revival", data=dict(growth_success="fail", revival_date=date.today().isoformat(),
                                                        contamination_notes="no growth after 48 h"),
              follow_redirects=True)
org = one("SELECT * FROM organisms WHERE collection_id=?", (cid2,))
st = core.org_revival_status(org)
check("a failed check stays red and does not move the due date",
      st["status"] == "failed" and core.revival_badge(st)["color"] == "red"
      and org["last_revival_date"] == (date.today() - timedelta(days=10)).isoformat())
check("...and says so", b"FAILED" in r.data and b"stays red" in r.data)
sent = core.app.config["MAIL_OUTBOX"]
check("a failed check emails the project owner and the lab administrators at once",
      {m["to"] for m in sent} == {"ola@example.org", "prof@example.org"}
      and all("failed" in m["subject"] and cid2 in m["body"] and "no growth after 48 h" in m["body"] for m in sent))
check("...but not the person who logged it", "kemi@example.org" not in {m["to"] for m in sent})
check("...and the message is kept in the outbox as sent", one(
    "SELECT COUNT(*) FROM email_outbox WHERE kind='failed' AND sent_at IS NOT NULL")[0] == 2)
check("the failure shows on the home page's due list", cid2.encode() in ola.get("/").data)
log_id = one("SELECT log_id FROM revival_log WHERE organism_id=? AND growth_success='fail'", (org["organism_id"],))[0]
r = ola.post(f"/species/{cid2}/revival/{log_id}/void", data=dict(reason=""), follow_redirects=True)
check("voiding needs a reason", b"Give a reason" in r.data)
r = ola.post(f"/species/{cid2}/revival/{log_id}/void", data=dict(reason="logged against the wrong strain"),
             follow_redirects=True)
org = one("SELECT * FROM organisms WHERE collection_id=?", (cid2,))
check("a voided check is kept but no longer counts", core.org_revival_status(org)["status"] == "notDue"
      and one("SELECT void_reason FROM revival_log WHERE log_id=?", (log_id,))[0] == "logged against the wrong strain")
check("...and the record page still shows it, marked voided", b"logged against the wrong strain" in r.data
      and b"voided" in r.data)
check("both the check and the void are in the history", [x["action"] for x in history(cid2) if x["field"] is None][-2:]
      == ["check", "check_voided"])
ola.post(f"/species/{cid2}/log-revival", data=dict(growth_success="pass", revival_date=date.today().isoformat()))
org = one("SELECT * FROM organisms WHERE collection_id=?", (cid2,))
check("a passing check moves the schedule on", org["last_revival_date"] == date.today().isoformat()
      and core.org_revival_status(org)["status"] == "notDue")
cid3, _ = add_strain(ola, "Klebsiella", "pneumoniae", viability_category="periodic", revival_interval_days="60",
                     date_stored="")
org = one("SELECT * FROM organisms WHERE collection_id=?", (cid3,))
check("a schedule with no date to count from is red, not 'not due'",
      core.org_revival_status(org)["status"] == "nobaseline")

# an installation upgraded from 5.2, where logging a failed check had moved the date on
cid_up, _ = add_strain(ola, "Salmonella", "enterica", "SE-1", viability_category="periodic", revival_interval_days="30")
o_up = one("SELECT organism_id FROM organisms WHERE collection_id=?", (cid_up,))[0]
fail_day, pass_day = (date.today() - timedelta(days=2)).isoformat(), (date.today() - timedelta(days=20)).isoformat()
run("INSERT INTO revival_log (organism_id, tenant_id, revival_date, growth_success) VALUES (?,?,?,?)", (o_up, TID, pass_day, "pass"))
run("INSERT INTO revival_log (organism_id, tenant_id, revival_date, growth_success) VALUES (?,?,?,?)", (o_up, TID, fail_day, "fail"))
run("UPDATE organisms SET last_revival_date=?, growth_success='fail', revival_baseline_date=NULL WHERE organism_id=?",
    (fail_day, o_up))
old_status = core.compute_revival_status(fail_day, 30)["status"]
conn = core.db()
core._backfill_revival_baselines(conn)
conn.close()
org = one("SELECT * FROM organisms WHERE organism_id=?", (o_up,))
check("upgrading turns a failed stock shown as 'not due' back to red", old_status == "notDue"
      and core.org_revival_status(org)["status"] == "failed" and org["last_revival_date"] == pass_day
      and org["revival_baseline_date"] is None)

# --- weekly reminders -------------------------------------------------------------------------------
core.app.config["MAIL_OUTBOX"] = []
conn = core.db()
items = reminders.due_items(conn, TID, conn.execute("SELECT * FROM users WHERE username='ola'").fetchone())
check("the weekly list holds the records that need a check", any(i["org"]["collection_id"] == cid3 for i in items)
      and not any(i["org"]["collection_id"] == cid2 for i in items))
n = reminders.queue_digests(conn, force_tenant=TID)
sent_n, failed_n = reminders.send_pending(conn)
conn.close()
mail = core.app.config["MAIL_OUTBOX"]
check("weekly lists go to each person with something due", n >= 2 and sent_n == n
      and {"ola@example.org", "prof@example.org"} <= {m["to"] for m in mail})
check("...with the record, the check and a link", any(cid3 in m["body"] and "no check date on record" in m["body"]
                                                       and f"https://bench.example.org/species/{cid3}" in m["body"]
                                                       for m in mail))
conn = core.db()
again = reminders.queue_digests(conn, force_tenant=TID)
conn.close()
check("...at most once a day", again == 0)
ola.post("/account/reminders", data={})
check("people can turn the emails off for themselves", one("SELECT reminder_emails FROM users WHERE username='ola'")[0] == 0)
core.app.config["MAIL_OUTBOX"] = []
ola_alerts = kemi.post(f"/species/{cid3}/log-revival", data=dict(growth_success="fail",
                                                                  revival_date=date.today().isoformat()))
check("...and then get no failure alerts either", "ola@example.org" not in {m["to"] for m in core.app.config["MAIL_OUTBOX"]})
r = adm.get("/admin/reminders")
check("administrators see the settings, their own list and the outbox", r.status_code == 200
      and b"Weekly list on" in r.data and cid3.encode() in r.data and b"sent" in r.data)
check("...and others cannot", ola.get("/admin/reminders").status_code == 403)
adm.post("/admin/reminders", data=dict(action="settings", day="3"))
check("the lab chooses the day", one("SELECT reminder_day, reminders_on FROM tenants WHERE tenant_id=?", (TID,))[:] == (3, 0))
adm.post("/admin/reminders", data=dict(action="settings", day="3", on="1"))
core.app.config["MAIL_OUTBOX"] = []
r = adm.post("/admin/reminders", data=dict(action="test"), follow_redirects=True)
check("a test email can be sent from the page", b"Test email sent" in r.data and core.app.config["MAIL_OUTBOX"])
del core.app.config["MAIL_OUTBOX"]
r = subprocess.run([sys.executable, "send_reminders.py", "--dry-run", "--now", "Clinical Micro Lab"],
                   capture_output=True, text=True, env=dict(os.environ, APP_DATA_DIR=_TEST_DATA),
                   cwd=os.path.dirname(os.path.abspath(__file__)))
check("send_reminders.py --dry-run prints the lists", r.returncode == 0 and cid3 in r.stdout)
for k in ("SMTP_HOST", "SMTP_FROM", "PUBLIC_BASE_URL"):
    os.environ.pop(k, None)
r = adm.get("/admin/reminders")
check("without mail settings the page says nothing is sent", b"Mail is not set up" in r.data)

# --- recycle bin ------------------------------------------------------------------------------------
cid4, _ = add_strain(ola, "Pseudomonas", "aeruginosa", "PA-7", storage_position="B2")
o4 = one("SELECT organism_id FROM organisms WHERE collection_id=?", (cid4,))[0]
ola.post(f"/species/{cid4}/log-revival", data=dict(growth_success="pass", revival_date=date.today().isoformat()))
ola.post(f"/species/{cid4}/links", data=dict(link_relation="related", link_to=cid3))
photo_dir = os.path.join(_TEST_DATA, "uploads")
with open(os.path.join(photo_dir, "pa7_plate.png"), "wb") as fh:
    fh.write(b"\x89PNG fake")
run("INSERT INTO plate_images (organism_id, tenant_id, file_path, media) VALUES (?,?,?,?)",
    (o4, TID, "uploads/pa7_plate.png", "Cetrimide agar"))
r = view.post(f"/species/{cid4}/delete", data=dict(reason="viewer tries"))
check("a viewer cannot delete", r.status_code == 403)
r = ola.post(f"/species/{cid4}/delete", data=dict(reason=""), follow_redirects=True)
check("deleting asks for a reason", b"Say why" in r.data and one("SELECT 1 FROM organisms WHERE collection_id=?", (cid4,)))
r = ola.post(f"/species/{cid4}/delete", data=dict(reason="entered twice, see the paper log"), follow_redirects=True)
check("with a reason it goes to the recycle bin", b"recycle bin" in r.data
      and one("SELECT 1 FROM organisms WHERE collection_id=?", (cid4,)) is None
      and one("SELECT status FROM deleted_records WHERE collection_id=?", (cid4,))[0] == "in_bin")
check("its photo leaves the catalogue but is kept", not os.path.exists(os.path.join(photo_dir, "pa7_plate.png"))
      and any(p.name == "pa7_plate.png" for p in recycle.bin_dir().rglob("*")))
check("the deletion and its reason are in the history", history(cid4)[-1]["action"] == "deleted"
      and "entered twice" in history(cid4)[-1]["note"])
cid5, _ = add_strain(ola, "Pseudomonas", "aeruginosa", "PA-8")
check("a new record never takes a deleted record's ID", cid5 == "BS-PSEAER-002")
r = ola.get("/bin")
check("the project owner sees it in the bin with who, when and why", cid4.encode() in r.data
      and b"entered twice" in r.data and b"Ola" in r.data)
check("a viewer does not", cid4.encode() not in view.get("/bin").data)
check("the catalog points to the bin", b"Recycle bin (" in ola.get("/catalog").data)
bin_id = one("SELECT bin_id FROM deleted_records WHERE collection_id=?", (cid4,))[0]
r = ola.post(f"/bin/{bin_id}/restore", follow_redirects=True)
o4b = one("SELECT * FROM organisms WHERE collection_id=?", (cid4,))
check("restoring brings the record back under its own ID and project", o4b is not None and o4b["project_id"] == P
      and b"restored" in r.data)
check("...with its checks, photo details, links and position",
      one("SELECT COUNT(*) FROM revival_log WHERE organism_id=?", (o4b["organism_id"],))[0] == 1
      and one("SELECT media FROM plate_images WHERE organism_id=?", (o4b["organism_id"],))[0] == "Cetrimide agar"
      and one("SELECT COUNT(*) FROM record_links WHERE from_id=?", (o4b["organism_id"],))[0] == 1
      and o4b["storage_position"] == "B2")
check("...and its photo file", os.path.exists(os.path.join(photo_dir, "pa7_plate.png")))
check("...and its history, with the restore added", [x["action"] for x in history(cid4) if x["field"] is None][-2:]
      == ["deleted", "restored"] and history(cid4)[0]["action"] == "created")
ola.post(f"/species/{cid4}/links/{one('SELECT link_id FROM record_links WHERE from_id=?', (o4b['organism_id'],))[0]}/delete")
ola.post(f"/species/{cid4}/delete", data=dict(reason="really a duplicate"))
bin_id = one("SELECT bin_id FROM deleted_records WHERE collection_id=? AND status='in_bin'", (cid4,))[0]
r = adm.post(f"/bin/{bin_id}/purge", data=dict(confirm="wrong"), follow_redirects=True)
check("removing for good needs the ID typed", b"Type the record ID" in r.data
      and one("SELECT status FROM deleted_records WHERE bin_id=?", (bin_id,))[0] == "in_bin")
check("...and only an administrator can do it", ola.post(f"/bin/{bin_id}/purge", data=dict(confirm=cid4)).status_code == 403)
run("UPDATE deleted_records SET deleted_at=? WHERE bin_id=?",
    ((date.today() - timedelta(days=recycle.BIN_DAYS + 1)).isoformat() + " 00:00:00", bin_id))
ola.get("/bin")
check(f"after {recycle.BIN_DAYS} days it is removed for good on its own",
      one("SELECT status, snapshot FROM deleted_records WHERE bin_id=?", (bin_id,))[:] == ("purged", None)
      and not any(recycle.bin_dir().glob(f"{bin_id}/*")))
check("...the history says so", history(cid4)[-1]["action"] == "purged" and history(cid4)[-1]["username"] == "automatic")
cid6, _ = add_strain(ola, "Pseudomonas", "aeruginosa", "PA-9")
check("...and its ID is still never reused", cid6 == "BS-PSEAER-003")

# --- backups and /health ------------------------------------------------------------------------------
h = client().get("/health")
check("/health answers without signing in, as JSON", h.status_code == 200 and h.is_json
      and h.get_json()["database"] == "ok")
check("...and warns that no backup is recorded", h.get_json()["status"] == "warning" and h.get_json()["backup"] == "never")
check("...without saying anything about labs or records", set(h.get_json()) ==
      {"status", "database", "backup", "backup_age_hours", "backup_checked"})
dest = tempfile.mkdtemp(prefix="bs-stage1-bk-")
atexit.register(shutil.rmtree, dest, True)
r = subprocess.run([sys.executable, "backup.py", "--dest", dest, "--verify"], capture_output=True, text=True,
                   env=dict(os.environ, APP_DATA_DIR=_TEST_DATA), cwd=os.path.dirname(os.path.abspath(__file__)))
check("backup.py --verify makes a backup and checks it by a trial restore", r.returncode == 0
      and "Checked by a trial restore" in r.stdout)
status = json.load(open(os.path.join(_TEST_DATA, "backup_status.json")))
check("...and records both in backup_status.json", status["last_backup"]["size_bytes"] > 0 and status["last_check"]["ok"])
h = client().get("/health").get_json()
check("/health then reports a fresh, checked backup", h["status"] == "ok" and h["backup"] == "ok" and h["backup_checked"])
r = adm.get("/admin")
check("the lab administrator sees when the last backup was made", b"Newest backup" in r.data and b"worked" in r.data)
old = dict(status)
old["last_backup"]["at"] = "2020-01-01 00:00:00"
json.dump(old, open(os.path.join(_TEST_DATA, "backup_status.json"), "w"))
check("an old backup is a warning", client().get("/health").get_json()["backup"] == "old"
      and b"days old" in adm.get("/admin").data)
sa = client(os.environ["ADMIN_USERNAME"], os.environ["ADMIN_PASSWORD"])
check("the platform administrator sees it too", b"days old" in sa.get("/superadmin").data)

# --- defined storage ------------------------------------------------------------------------------------
check("without defined boxes the forms keep free text", b'name="storage_freezer"' in
      ola.get("/species/new?type=microbial_strain").data and b'name="storage_box_id"' not in
      ola.get("/species/new?type=microbial_strain").data)
add_strain(ola, "Candida", "albicans", "CA-1", storage_freezer="-80A", storage_box="Box 1")
add_strain(ola, "Candida", "auris", "CU-1", storage_freezer="-80 a", storage_box="box 1")
r = adm.get("/admin/storage")
check("the set-up page groups spellings that look like the same place", r.status_code == 200
      and b"spellings of one place" in r.data)
check("...for administrators only", ola.get("/admin/storage").status_code == 403)
key = "|".join(["80a", "", "box1"])
r = adm.post("/admin/storage/tidy", data=dict(key=key, freezer="-80 A", rack="", box="Box 1", define="1",
                                              rows="9", cols="9"), follow_redirects=True)
check("tidying puts every record under one spelling", one(
    "SELECT COUNT(DISTINCT storage_freezer || storage_box) FROM organisms WHERE tenant_id=? AND genus='Candida'",
    (TID,))[0] == 1 and one("SELECT storage_freezer FROM organisms WHERE strain='CU-1'")[0] == "-80 A")
check("...with a history entry on each record changed", any(x["action"] == "storage" for x in history(
    one("SELECT collection_id FROM organisms WHERE strain='CU-1'")[0])))
check("...and adds the place as a defined box", one("SELECT rows, cols FROM storage_boxes WHERE name='Box 1'")[:] == (9, 9))
box_id = one("SELECT box_id FROM storage_boxes WHERE name='Box 1'")[0]
page = ola.get("/species/new?type=microbial_strain").get_data(as_text=True)
check("now the add form offers the lab's boxes", 'name="storage_box_id"' in page and "-80 A / Box 1 (9" in page)
r = ola.post("/species/new", data=dict(record_type="microbial_strain", project_id=str(P), genus="Listeria",
                                       species="monocytogenes", storage_box_id=str(box_id), storage_position="K12"),
             follow_redirects=True)
check("a position that is not in the box is refused", b"not in this box" in r.data
      and one("SELECT 1 FROM organisms WHERE genus='Listeria'") is None)
r = ola.post("/species/new", data=dict(record_type="microbial_strain", project_id=str(P), genus="Listeria",
                                       species="monocytogenes"), follow_redirects=True)
check("a box must be chosen", b"Choose the box" in r.data)
ola.post("/species/new", data=dict(record_type="microbial_strain", project_id=str(P), genus="Listeria",
                                   species="monocytogenes", storage_box_id=str(box_id), storage_position="c 4"))
lm = one("SELECT * FROM organisms WHERE genus='Listeria'")
check("a valid position is written the box's way and the location filled in", lm is not None
      and (lm["storage_freezer"], lm["storage_box"], lm["storage_position"]) == ("-80 A", "Box 1", "C4"))
r = adm.post(f"/admin/storage/boxes/{box_id}", data=dict(name="Box 1", rack="", rows="2", cols="2"), follow_redirects=True)
check("a box can't be made smaller than the positions in use", b"Move them first" in r.data
      and one("SELECT rows FROM storage_boxes WHERE box_id=?", (box_id,))[0] == 9)
adm.post(f"/admin/storage/boxes/{box_id}", data=dict(name="Box 01", rack="R1", rows="9", cols="9"))
check("renaming a box changes it on every record stored there", one(
    "SELECT storage_box, storage_rack FROM organisms WHERE genus='Listeria'")[:] == ("Box 01", "R1"))
lm_cid = lm["collection_id"]
page = ola.get(f"/species/{lm_cid}/edit").get_data(as_text=True)
check("the edit form has the record's box chosen", f'value="{box_id}" data-rows="9" data-cols="9" selected' in page)
other_cid = one("SELECT collection_id FROM organisms WHERE genus='Klebsiella'")[0]
run("UPDATE organisms SET storage_freezer='Old fridge', storage_rack=NULL, storage_box='Shelf 2' WHERE collection_id=?",
    (other_cid,))
page = ola.get(f"/species/{other_cid}/edit").get_data(as_text=True)
check("a record in a place that is not on the list keeps it unless moved", 'value="keep"' in page)
f = form_of(page)
f["notes"] = "kept where it was"
ola.post(f"/species/{other_cid}/edit", data=f)
check("...and saving other changes leaves its location alone", one(
    "SELECT storage_freezer, storage_box, notes FROM organisms WHERE collection_id=?", (other_cid,))[:]
      == ("Old fridge", "Shelf 2", "kept where it was"))
r = ola.get("/storage")
check("the storage map shows the box size", b"9 &times; 9 box" in r.data or "9 × 9 box".encode() in r.data)

# --- sequencing records keep a history and numbers are not reused ---------------------------------------
r = ola.post("/sequences/new", data=dict(title="SA-1 genome", seq_type="genome", project_id=str(P),
                                         collection_id=cid), follow_redirects=True)
sq = one("SELECT seq_id FROM sequence_records WHERE title='SA-1 genome'")
check("(setup) a sequencing record is added", sq is not None)
seq_key = f"SEQ-{sq[0]:05d}"
check("its creation is in the history", history(seq_key) and history(seq_key)[0]["action"] == "created")
check("its history page opens", ola.get(f"/sequences/{sq[0]}/history").status_code == 200)
ola.post(f"/sequences/{sq[0]}/delete")
check("deleting it keeps every value in the history", any(x["field"] == "Title" and x["old_value"] == "SA-1 genome"
                                                          for x in history(seq_key)))
ola.post("/sequences/new", data=dict(title="SA-1 genome again", seq_type="genome", project_id=str(P)))
check("a new sequencing record does not reuse the deleted number",
      one("SELECT seq_id FROM sequence_records WHERE title='SA-1 genome again'")[0] == sq[0] + 1)

# --- export and other labs ------------------------------------------------------------------------------
z = zipfile.ZipFile(io.BytesIO(adm.get("/export").data))
check("the export holds the change history and the bin list", {"change_history.csv", "recycle_bin.csv",
                                                                "storage_boxes.csv"} <= set(z.namelist())
      and b"Mannitol salt agar" in z.read("change_history.csv") and cid4.encode() in z.read("recycle_bin.csv"))
client().post("/signup", data=dict(lab_name="Other Lab", username="other", password="Other-pass-2026xyz"))
oth = client("other", "Other-pass-2026xyz")
check("another lab cannot open a record's history", oth.get(f"/species/{cid}/history").status_code == 404)
check("...or see this lab's history or bin", cid.encode() not in oth.get("/admin/history").data
      and cid4.encode() not in oth.get("/bin").data)
check("...or restore from it", oth.post(f"/bin/{bin_id}/restore").status_code == 404)

print()
# --- where each project has got to ----------------------------------------------------
# A lab runs several pieces of work at once, so the landing page says which is where and
# lets whoever is doing it say so without leaving the page.
r = ola.post(f"/projects/{P}/progress", data=dict(stage="Bench work", percent="35",
                                                  note="24 isolates streaked", back="/"),
             follow_redirects=True)
check("the owner can record progress", b"Progress recorded" in r.data)
check("...and the landing page shows it",
      b"Bench work" in r.data and b"24 isolates streaked" in r.data and b"35%" in r.data)
r = kemi.post(f"/projects/{P}/progress", data=dict(stage="Sequencing or analysis", percent="60",
                                                   note="16S sent off"), follow_redirects=True)
check("an editor can record it too", b"Progress recorded" in r.data)
check("...and the earlier update is kept, not overwritten",
      b"Earlier updates" in r.data and b"24 isolates streaked" in r.data)
check("a viewer cannot record progress",
      view.post(f"/projects/{P}/progress", data=dict(percent="90")).status_code == 403)
r = ola.post(f"/projects/{P}/progress", data=dict(percent="410"), follow_redirects=True)
check("a percentage over 100 is pulled back to 100",
      one("SELECT percent FROM project_progress ORDER BY entry_id DESC LIMIT 1")[0] == 100)
r = ola.post(f"/projects/{P}/progress", data=dict(stage="Having a think"), follow_redirects=True)
check("a stage that is not on the list is refused", b"Choose a stage from the list" in r.data)
r = ola.post(f"/projects/{P}/progress", data=dict(stage="", percent="", note=""), follow_redirects=True)
check("an empty update is refused", b"Nothing to record" in r.data)
r = ola.post(f"/projects/{P}/progress", data=dict(percent="50", back="https://example.invalid/x"),
             follow_redirects=False)
check("...and an off-site return address is ignored",
      "example.invalid" not in r.headers.get("Location", ""))
check("the projects list shows where each one is", b"Sequencing or analysis" in ola.get("/projects").data
      or b"100%" in ola.get("/projects").data)

if failures:
    print(f"{len(failures)} check(s) FAILED:")
    for f in failures:
        print("  -", f)
    raise SystemExit(1)
print("All checks passed.")
