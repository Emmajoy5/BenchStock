"""Email reminders.

Weekly list
    Once a week (Monday unless the lab chooses another day) each person with an
    email address gets a list of the checks that are overdue, due within five
    days, failed, or have no date to count from, for the records they can
    change: everything in the lab for a lab administrator, otherwise the
    projects they own or edit. Run send_reminders.py daily from cron; it sends
    each lab's list on that lab's day, retries mail that failed, and empties
    old entries from the recycle bin.

Failed checks
    When a check is logged as failed, the project's owners and the lab's
    administrators are emailed straight away (not the person who logged it).

Mail goes through the same settings as password-reset links (SMTP_HOST,
SMTP_FROM, PUBLIC_BASE_URL). Every message is first written to email_outbox,
so nothing is lost if the mail server is down: send_reminders.py tries again,
up to five times. Without mail settings nothing is sent, and the Admin page
says so. People can turn the emails off for themselves under My account, and
a lab administrator can turn them off for the lab.
"""
import threading
from datetime import date, datetime, timezone

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

bp = Blueprint("reminders", __name__)
core = None

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
MAX_ATTEMPTS = 5
SCHEMA = """
CREATE TABLE IF NOT EXISTS email_outbox (
    mail_id     INTEGER PRIMARY KEY,
    tenant_id   INTEGER,
    user_id     INTEGER,
    to_addr     TEXT NOT NULL,
    subject     TEXT NOT NULL,
    body        TEXT NOT NULL,
    kind        TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    sent_at     TEXT,
    attempts    INTEGER NOT NULL DEFAULT 0,
    last_error  TEXT
);
CREATE INDEX IF NOT EXISTS idx_outbox_pending ON email_outbox(sent_at, attempts);
"""
USER_COLUMNS = {"reminder_emails": "INTEGER NOT NULL DEFAULT 1"}
TENANT_COLUMNS = {"reminders_on": "INTEGER NOT NULL DEFAULT 1", "reminder_day": "INTEGER NOT NULL DEFAULT 0"}


def init(app_module):
    global core
    core = app_module
    app_module.app.register_blueprint(bp)
    app_module.app.jinja_env.globals["reminder_days"] = DAYS


def ensure_schema(conn):
    conn.executescript(SCHEMA)
    core._ensure_columns(conn, "users", USER_COLUMNS)
    core._ensure_columns(conn, "tenants", TENANT_COLUMNS)
    conn.commit()


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def mail_ready():
    return core._pwreset.mail_ready()


def _base():
    import os
    return (os.environ.get("PUBLIC_BASE_URL") or "").strip().rstrip("/")


# --------------------------------------------------------------------------- #
# What is due
# --------------------------------------------------------------------------- #
def _editable_project_ids(conn, user):
    if user["role"] == "admin":
        return None                          # every project in the lab
    return {r[0] for r in conn.execute(
        "SELECT project_id FROM project_members WHERE user_id=? AND status='active' AND role IN ('owner','editor')",
        (user["user_id"],))}


def due_items(conn, tenant, user=None, today=None):
    """Checks that need doing, most urgent first: dicts with the record row,
    check name, badge and project name. `user` limits them to records that
    person can change."""
    import records
    types = {t["key"]: t for t in records.all_types(conn, tenant, include_hidden=True)}
    allowed = _editable_project_ids(conn, user) if user is not None else None
    projects = {r["project_id"]: r for r in conn.execute(
        "SELECT project_id, name, status FROM projects WHERE tenant_id=?", (tenant,))}
    out = []
    for org in conn.execute("SELECT * FROM organisms WHERE tenant_id=? AND viability_category='periodic' "
                            "AND revival_interval_days IS NOT NULL", (tenant,)):
        if allowed is not None and org["project_id"] not in allowed:
            continue
        p = projects.get(org["project_id"])
        if p is not None and p["status"] == "archived":
            continue
        status = core.org_revival_status(org, today=today)
        badge = core.revival_badge(status)
        if badge["color"] not in ("red", "amber"):
            continue
        ty = types.get(org["record_type"])
        out.append(dict(org=org, status=status, badge=badge, project=p["name"] if p else "",
                        check=ty["schedule"][0] if ty and ty.get("schedule") else "Revival"))
    rank = {"failed": 0, "nobaseline": 1, "overdue": 2, "due": 3, "notDue": 4}
    out.sort(key=lambda r: (rank.get(r["status"]["status"], 9), -r["status"]["days_overdue"],
                            r["status"]["days_until_due"], r["org"]["collection_id"]))
    return out


def stock_for(conn, tenant, user):
    """Low stock in the records this person can change, and what they have out."""
    try:
        import stock
        att = stock.attention(conn, tenant, user)
    except Exception:                      # noqa: BLE001 -- the stock tables arrive with 5.4
        return dict(low=[], out=[])
    return dict(low=att["low"], out=[x for x in stock.attention(conn, tenant)["out"] if x["by_id"] == user["user_id"]])


def digest_text(lab_name, items, extra=None):
    base = _base()
    lines = [f"Checks that need doing in {lab_name}, as of {date.today().isoformat()}:", ""] if items else \
        [f"From {lab_name}, as of {date.today().isoformat()}:", ""]
    for it in items:
        o = it["org"]
        lines.append(f"- {o['collection_id']} {o['full_name']}" + (f" ({it['project']})" if it["project"] else "")
                     + f": {it['check']} {it['badge']['label']}"
                     + (f", due {it['status']['due_date']}" if it["status"]["due_date"] and it["status"]["status"] != "failed" else ""))
        if base:
            lines.append(f"  {base}/species/{o['collection_id']}")
    extra = extra or {}
    if extra.get("out"):
        lines += ["", "Out of storage with you:"]
        for x in extra["out"]:
            lines.append(f"- {x['what']} {x['org']['full_name']}, since {x['at']}"
                         + (f", due back {x['due']}" + (" (LATE)" if x["late"] else "") if x["due"] else ""))
    if extra.get("low"):
        lines += ["", "Low stock:"]
        for x in extra["low"]:
            lines.append(f"- {x['org']['collection_id']} {x['org']['full_name']}: {x['amount']:g} {x['unit'] or ''} left".rstrip())
    lines += ["", "Log each check on the record's page. Records that are due also show on the home page.",
              f"To stop these emails, open My account in {core.PRODUCT_NAME} and untick the weekly reminder."]
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Outbox
# --------------------------------------------------------------------------- #
def queue(conn, tenant, user_id, to, subject, body, kind):
    conn.execute("INSERT INTO email_outbox (tenant_id, user_id, to_addr, subject, body, kind, created_at) "
                 "VALUES (?,?,?,?,?,?,?)", (tenant, user_id, to, subject, body, kind, _now()))


def send_pending(conn, limit=200):
    """Try to send what is waiting. Returns (sent, failed)."""
    if not mail_ready() and core.app.config.get("MAIL_OUTBOX") is None:
        return 0, 0
    sent = failed = 0
    for m in conn.execute("SELECT * FROM email_outbox WHERE sent_at IS NULL AND attempts<? ORDER BY mail_id LIMIT ?",
                          (MAX_ATTEMPTS, limit)).fetchall():
        try:
            core._pwreset.send_mail(m["to_addr"], m["subject"], m["body"])
            conn.execute("UPDATE email_outbox SET sent_at=?, attempts=attempts+1, last_error=NULL WHERE mail_id=?",
                         (_now(), m["mail_id"]))
            sent += 1
        except Exception as e:             # noqa: BLE001 -- a mail problem must never break the app
            conn.execute("UPDATE email_outbox SET attempts=attempts+1, last_error=? WHERE mail_id=?",
                         (str(e)[:300], m["mail_id"]))
            failed += 1
        conn.commit()
    return sent, failed


def _send_soon():
    """Send queued mail without making the person wait for the mail server."""
    if core.app.config.get("TESTING"):
        conn = core.db()
        try:
            send_pending(conn)
        finally:
            conn.close()
        return

    def run():
        conn = core.db()
        try:
            send_pending(conn, limit=20)
        except Exception:                  # noqa: BLE001
            pass
        finally:
            conn.close()
    threading.Thread(target=run, daemon=True).start()


def _recipients(conn, tenant, project_id, exclude_user=None):
    rows = conn.execute("""SELECT DISTINCT u.* FROM users u WHERE u.tenant_id=? AND u.is_active=1
                           AND COALESCE(u.email,'')<>'' AND u.reminder_emails=1 AND (u.role='admin' OR u.user_id IN
                             (SELECT user_id FROM project_members WHERE project_id=? AND status='active' AND role='owner'))""",
                        (tenant, project_id)).fetchall()
    return [u for u in rows if exclude_user is None or u["user_id"] != exclude_user]


def failed_check_alert(org, check, when, performed_by, notes):
    """Email the project's owners and the lab's administrators that a check failed."""
    conn = core.db()
    people = []
    try:
        lab = conn.execute("SELECT name, reminders_on FROM tenants WHERE tenant_id=?", (org["tenant_id"],)).fetchone()
        if lab is None or not lab["reminders_on"]:
            return 0
        me = core.current_user()
        proj = conn.execute("SELECT name FROM projects WHERE project_id=?", (org["project_id"],)).fetchone()
        people = _recipients(conn, org["tenant_id"], org["project_id"], me["user_id"] if me else None)
        who = (me["full_name"] or me["username"]) if me else "someone"
        base = _base()
        body = (f"{check} of {org['collection_id']} {org['full_name']}"
                + (f" (project {proj['name']})" if proj else "") + f" failed on {when}.\n\n"
                + f"Logged by {who}" + (f"; done by {performed_by}" if performed_by else "") + ".\n"
                + (f"Notes: {notes}\n" if notes else "")
                + "\nThe record stays red until a passing check is logged. Check the backup stock or another source "
                  "before this one is used.\n"
                + (f"\n{base}/species/{org['collection_id']}\n" if base else ""))
        for u in people:
            queue(conn, org["tenant_id"], u["user_id"], u["email"],
                  f"{core.PRODUCT_NAME}: {check.lower()} failed for {org['collection_id']}", body, "failed")
        conn.commit()
    finally:
        conn.close()
    if people:
        _send_soon()
    return len(people)


def queue_digests(conn, today=None, force_tenant=None):
    """Queue this week's list for every lab whose reminder day is today (or the
    one lab given). One list per person per day at most. Returns how many."""
    today = today or date.today()
    n = 0
    labs = conn.execute("SELECT * FROM tenants WHERE is_active=1").fetchall()
    for lab in labs:
        if force_tenant is not None:
            if lab["tenant_id"] != force_tenant:
                continue
        elif not lab["reminders_on"] or lab["reminder_day"] != today.weekday():
            continue
        for u in conn.execute("SELECT * FROM users WHERE tenant_id=? AND is_active=1 AND reminder_emails=1 "
                              "AND COALESCE(email,'')<>''", (lab["tenant_id"],)).fetchall():
            if conn.execute("SELECT 1 FROM email_outbox WHERE user_id=? AND kind='digest' AND substr(created_at,1,10)=?",
                            (u["user_id"], _now()[:10])).fetchone():
                continue
            items = due_items(conn, lab["tenant_id"], u, today)
            extra = stock_for(conn, lab["tenant_id"], u)
            if not items and not extra["low"] and not extra["out"]:
                continue
            subject = (f"{core.PRODUCT_NAME}: {len(items)} check{'s' if len(items) != 1 else ''} to do in {lab['name']}"
                       if items else f"{core.PRODUCT_NAME}: stock and tubes out in {lab['name']}")
            queue(conn, lab["tenant_id"], u["user_id"], u["email"], subject,
                  digest_text(lab["name"], items, extra), "digest")
            n += 1
    conn.commit()
    return n


# --------------------------------------------------------------------------- #
# Pages
# --------------------------------------------------------------------------- #
def _admin():
    user = core.current_user()
    if user is None or user["role"] != "admin":
        abort(403)
    return user


@bp.route("/admin/reminders", methods=["GET", "POST"])
def admin_reminders():
    user = _admin()
    tid = user["tenant_id"]
    conn = core.db()
    if request.method == "POST":
        action = request.form.get("action")
        if action == "settings":
            day = request.form.get("day", "0")
            conn.execute("UPDATE tenants SET reminders_on=?, reminder_day=? WHERE tenant_id=?",
                         (1 if request.form.get("on") else 0, int(day) if day.isdigit() and int(day) < 7 else 0, tid))
            conn.commit()
            flash("Reminder settings saved.")
        elif action == "test":
            if not (user["email"] or "").strip():
                flash("Add your email address under My account first.")
            else:
                lab = conn.execute("SELECT name FROM tenants WHERE tenant_id=?", (tid,)).fetchone()
                items = due_items(conn, tid, user)
                queue(conn, tid, user["user_id"], user["email"], f"{core.PRODUCT_NAME}: test of the weekly list",
                      digest_text(lab["name"], items) if items else
                      f"This is a test from {core.PRODUCT_NAME}. Nothing is due for you in {lab['name']} at the moment.",
                      "test")
                conn.commit()
                sent, failed = send_pending(conn)
                flash("Test email sent to " + user["email"] + "." if sent else
                      "The test email could not be sent yet: " + (
                          (conn.execute("SELECT last_error FROM email_outbox WHERE user_id=? ORDER BY mail_id DESC "
                                        "LIMIT 1", (user["user_id"],)).fetchone()[0] or "mail is not set up")
                          if mail_ready() else "mail is not set up on this server."))
        conn.close()
        return redirect(url_for("reminders.admin_reminders"))
    lab = conn.execute("SELECT * FROM tenants WHERE tenant_id=?", (tid,)).fetchone()
    preview = due_items(conn, tid, user)
    outbox = conn.execute("SELECT * FROM email_outbox WHERE tenant_id=? ORDER BY mail_id DESC LIMIT 25", (tid,)).fetchall()
    people = conn.execute("SELECT username, full_name, email, reminder_emails FROM users WHERE tenant_id=? AND is_active=1 "
                          "ORDER BY username", (tid,)).fetchall()
    conn.close()
    return render_template("reminders.html", lab=lab, preview=preview, outbox=outbox, people=people,
                           mail_ok=mail_ready(), days=DAYS, max_attempts=MAX_ATTEMPTS)


@bp.route("/account/reminders", methods=["POST"])
def account_reminders():
    user = core.current_user()
    if user is None or user["tenant_id"] is None:
        abort(403)
    conn = core.db()
    conn.execute("UPDATE users SET reminder_emails=? WHERE user_id=?",
                 (1 if request.form.get("on") else 0, user["user_id"]))
    conn.commit()
    conn.close()
    flash("Reminder emails " + ("on." if request.form.get("on") else "off."))
    return redirect(url_for("account"))
