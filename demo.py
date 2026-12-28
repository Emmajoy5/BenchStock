"""Public demo mode for BenchStock.

Turn it on with BS_DEMO=1. The installation then:
  - holds one lab, "Demo Lab", with the example records (strains, a sample, an
    extract, a primer), a freezer with two boxes and a tube in a named position
    in each, a split into aliquots, and one shared account whose username and
    password are shown on the sign-in page;
  - wipes everything and rebuilds it at start-up and every BS_DEMO_RESET_HOURS
    hours (default 6), so nothing anyone enters survives;
  - turns off what a shared public account must not do: sign-up, account and
    password changes and reset links, two-factor, managing users, join codes,
    renaming the lab, the contact form, and anything belonging to the platform
    administrator;
  - limits uploads to 8 MB per request and shows a banner on every page.

The point of it is that somebody can try the thing in a minute without
installing anything. Never turn it on for an installation that holds real
work: the reset deletes it.
"""
import os
import shutil
import threading
import time
from datetime import date, timedelta
from pathlib import Path

DEMO_USERNAME = "demo"
DEMO_PASSWORD = "demo-bench-2026"
DEMO_LAB = "Demo Lab"
FREEZER, BOX_A, BOX_B = "Freezer 1", "Box 1", "Box 2"

# What a shared public account must not be able to do. Everything else is left
# alone on purpose: importing a spreadsheet, exporting, the recycle bin and the
# storage setup are the parts worth trying, and a reset undoes them anyway.
BLOCKED_ENDPOINTS = {
    "signup", "account", "contact",
    "admin_add_user", "admin_toggle_user", "admin_reset_password", "admin_access",
    "admin_regenerate_join_code", "admin_join_request", "admin_rename_tenant",
    "pwreset.forgot", "pwreset.reset", "pwreset.admin_link", "pwreset.admin_dismiss",
    "pwreset.account_email", "pwreset.platform_link", "pwreset.platform_dismiss",
    "signin.two_factor_setup", "signin.admin_two_factor_off",
    "reminders.account_reminders",
    "superadmin_home", "superadmin_create_activation_code", "superadmin_revoke_activation_code",
    "superadmin_toggle_tenant", "superadmin_message_action",
}

_lock = threading.Lock()


def enabled():
    return os.environ.get("BS_DEMO", "").strip().lower() in ("1", "true", "yes", "on")


def reset_hours():
    try:
        return max(0.25, float(os.environ.get("BS_DEMO_RESET_HOURS", "6")))
    except ValueError:
        return 6.0


def _wipe(app_module):
    """Delete the database and everything stored alongside it."""
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(app_module.DB_PATH) + suffix)
        if p.exists():
            p.unlink()
    for folder in (app_module.UPLOAD_DIR, app_module.MODEL_DIR):
        if not folder.exists():
            continue
        for p in folder.iterdir():
            if p.name == ".gitkeep":
                continue
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink()


def _place(conn, tid, freezer_name, boxes):
    """Define a freezer and its boxes. The lab's list of real boxes is what
    makes a position checkable at all: a record carries the freezer, rack and
    box as text, and the box on this list says how many rows and columns it has.
    """
    fid = conn.execute("INSERT INTO storage_freezers (tenant_id, name) VALUES (?,?)",
                       (tid, freezer_name)).lastrowid
    for name, rows, cols in boxes:
        conn.execute(
            "INSERT INTO storage_boxes (tenant_id, freezer_id, name, rows, cols) VALUES (?,?,?,?,?)",
            (tid, fid, name, rows, cols))
    return fid


def build(app_module):
    """Wipe and rebuild the demo lab. Safe to call while the app is serving:
    requests wait on the lock only during the rebuild itself."""
    a = app_module
    from werkzeug.security import generate_password_hash
    with _lock:
        _wipe(a)
        for k in ("ADMIN_USERNAME", "ADMIN_PASSWORD"):      # the demo makes its own account
            os.environ.pop(k, None)
        a.init_db_if_needed()
        conn = a.db()
        tid = conn.execute("INSERT INTO tenants (name, join_code) VALUES (?,?)",
                           (DEMO_LAB, a._new_join_code())).lastrowid
        uid = conn.execute(
            "INSERT INTO users (tenant_id, username, password_hash, role, full_name) "
            "VALUES (?,?,?,'admin',?)",
            (tid, DEMO_USERNAME, generate_password_hash(DEMO_PASSWORD), "Demo user")).lastrowid
        a._make_default_project(conn, tid, uid)
        conn.commit()
        a.seed_example_data(conn, tid)

        _place(conn, tid, FREEZER, [(BOX_A, 9, 9), (BOX_B, 9, 9)])
        stored = (date.today() - timedelta(days=50)).isoformat()
        rows = conn.execute("SELECT organism_id, collection_id FROM organisms WHERE tenant_id=? "
                            "ORDER BY organism_id", (tid,)).fetchall()
        slots = ["A1", "A2", "A3", "B1", "B2", "B3", "C1", "C2", "C3", "D1"]
        first = None
        for i, org in enumerate(rows[:len(slots)]):
            conn.execute("""UPDATE organisms SET storage_freezer=?, storage_box=?, storage_position=?,
                            storage_format='Glycerol stock', storage_temp_c='-80', date_stored=?
                            WHERE organism_id=?""",
                         (FREEZER, BOX_A if i < 5 else BOX_B, slots[i], stored, org["organism_id"]))
            if first is None:
                first = org
        conn.commit()

        # One record split into aliquots, so the demo shows tubes rather than an
        # abstract "record": taking one out is the commonest thing anybody does.
        if first is not None:
            for n, slot in enumerate(["E1", "E2", "E3"], start=1):
                conn.execute("""INSERT INTO record_aliquots
                    (tenant_id, organism_id, number, amount, freezer, box, position, made_on, made_by)
                    VALUES (?,?,?,?,?,?,?,?,?)""",
                    (tid, first["organism_id"], n, "50 uL", FREEZER, BOX_B, slot, stored, DEMO_USERNAME))
        conn.commit()

        # A second project with a run of progress updates, so the landing page shows what the
        # panel is for: two pieces of work, one of them part way through.
        proj = conn.execute("SELECT project_id FROM projects WHERE tenant_id=? ORDER BY project_id",
                            (tid,)).fetchone()
        second = conn.execute("INSERT INTO projects (tenant_id, name, category, description, status, "
                              "owner_user_id) VALUES (?,?,?,?,'active',?)",
                              (tid, "Spoilage survey, dry store", "Survey",
                               "Swabs from the dry store, worked up to identification.", uid)).lastrowid
        conn.execute("INSERT INTO project_members (project_id, user_id, role) VALUES (?,?,'owner')",
                     (second, uid))
        diary = [
            (proj["project_id"] if proj else second, "Bench work", 45, "Ten isolates revived and streaked.", 9),
            (second, "Sampling or collection", 20, "Eighteen swabs taken, four shelves left.", 6),
            (second, "Bench work", 55, "Plated out; twelve pure cultures so far.", 2),
        ]
        # A few of the records belong to the survey, so the panel's record counts mean something.
        for org in rows[-3:]:
            conn.execute("UPDATE organisms SET project_id=? WHERE organism_id=?",
                         (second, org["organism_id"]))
        # A plan, some work set and a word between supervisor and student, so the
        # project page shows what those sections are for rather than four empty ones.
        conn.execute("""INSERT INTO project_plan (project_id, tenant_id, aim, question, approach,
                        outputs, starts_on, ends_on, written_by, updated_at)
                        VALUES (?,?,?,?,?,?,?,?,?,datetime('now'))""",
                     (second, tid,
                      "Find out which spoilage organisms live in the dry store.",
                      "Does shelf height change what grows there?",
                      "Swab three shelves at three heights, monthly, for four months.\n\n"
                      "Plate on MRS and PDA, 30 degrees, read at 48 h. Pick anything that grows, "
                      "streak for purity, Gram stain, then 16S for the ones that persist.",
                      "A short report and a set of identified isolates, deposited here.",
                      (date.today() - timedelta(days=40)).isoformat(),
                      (date.today() + timedelta(days=80)).isoformat(), "Demo user"))
        work = [("Swab the remaining four shelves", "Same three heights as before.",
                 -3, "in progress", 0),
                ("Streak the 12 dry store isolates for purity", "One plate each, MRS, 30 degrees.",
                 4, "to do", 0),
                ("Send 16S for the eight that persisted", None, 21, "to do", 0),
                ("Hand in the first draft", None, 60, "to do", 1),
                ("Book the microscope for Thursday", None, -9, "done", 0)]
        for title, detail, due_in, state, milestone in work:
            conn.execute("""INSERT INTO project_tasks (project_id, tenant_id, title, detail,
                            assigned_to, due_on, state, is_milestone, set_by, done_at)
                            VALUES (?,?,?,?,?,?,?,?,?,?)""",
                         (second, tid, title, detail, uid,
                          (date.today() + timedelta(days=due_in)).isoformat(), state, milestone,
                          "Demo user", (date.today() - timedelta(days=8)).isoformat() + " 16:20"
                          if state == "done" else None))
        talk = [(None, "Three heights is thin for a shelf effect. Try five if the time allows.", 11),
                (None, "Five it is, from the next round of swabs.", 10),
                (None, "Label the plates before they go in this time. Two were unreadable.", 4)]
        for task_id, body, days_ago in talk:
            conn.execute("""INSERT INTO project_comments (project_id, tenant_id, task_id, body,
                            written_by, user_id, written_at) VALUES (?,?,?,?,?,?,?)""",
                         (second, tid, task_id, body, "Demo user", uid,
                          (date.today() - timedelta(days=days_ago)).isoformat() + " 10:05"))

        for pid, stage, pct, note, days_ago in diary:
            conn.execute("INSERT INTO project_progress (project_id, tenant_id, stage, percent, note, "
                         "entered_by, entered_at) VALUES (?,?,?,?,?,?,?)",
                         (pid, tid, stage, pct, note, "Demo user",
                          (date.today() - timedelta(days=days_ago)).isoformat() + " 09:00"))
        conn.commit()
        conn.close()


def install(app_module):
    """Hook demo behaviour into the Flask app (called from app.py when enabled)."""
    from flask import flash, redirect, request, url_for

    flask_app = app_module.app
    flask_app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024
    flask_app.config["REQUIRE_ACTIVATION_CODE_OVERRIDE"] = False
    flask_app.jinja_env.globals["demo_mode"] = True
    flask_app.jinja_env.globals["demo_credentials"] = (DEMO_USERNAME, DEMO_PASSWORD)
    flask_app.jinja_env.globals["demo_reset_hours"] = reset_hours()
    flask_app.jinja_env.globals["demo_source_url"] = os.environ.get(
        "BS_SOURCE_URL", "https://github.com/Emmajoy5/benchstock")

    @flask_app.before_request
    def _demo_guard():
        if request.endpoint in BLOCKED_ENDPOINTS:
            if request.endpoint == "signup" and request.method == "GET":
                flash("Sign-up is off in the public demo. Sign in with the demo account below.")
                return redirect(url_for("login"))
            flash("That isn't available in the public demo.")
            return redirect(url_for("home"))
        if _lock.locked():
            return ("The demo is being reset. Try again in a minute.", 503)
        return None

    def _loop():
        while True:
            time.sleep(reset_hours() * 3600)
            try:
                build(app_module)
            except Exception:
                flask_app.logger.exception("demo reset failed")

    threading.Thread(target=_loop, name="demo-reset", daemon=True).start()
