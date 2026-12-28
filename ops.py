"""Backup status and a health check.

backup.py writes backup_status.json in the data folder after every run: when
the last backup was made, where, how big it was, and (with --verify) whether a
trial restore of it worked. The platform and lab administrators see this on
their pages, with a warning when the newest backup is older than
BACKUP_WARN_HOURS (48 by default) or has never been checked by a restore.

/health answers without signing in, for the IT team's monitoring. It says only
whether the database answers and how old the last backup is, never anything
about labs or records:

    {"status": "ok", "database": "ok", "backup": "ok", "backup_age_hours": 7.5}

status is "ok", "warning" (backup old, missing, or never checked) or "error"
(the database does not answer; HTTP 503).
"""
import json
import os
from datetime import datetime, timezone

from flask import Blueprint, jsonify

bp = Blueprint("ops", __name__)
core = None

STATUS_FILE = "backup_status.json"
WARN_HOURS = float(os.environ.get("BACKUP_WARN_HOURS", "48") or 48)
CHECK_WARN_DAYS = 31


def init(app_module):
    global core
    core = app_module
    app_module.app.register_blueprint(bp)
    app_module.PUBLIC_ENDPOINTS.add("ops.health")
    app_module.app.jinja_env.globals["backup_status"] = backup_status


def status_path(data_dir):
    return os.path.join(str(data_dir), STATUS_FILE)


def write_status(data_dir, **parts):
    """Merge parts into backup_status.json (used by backup.py and restore.py)."""
    path = status_path(data_dir)
    try:
        with open(path, encoding="utf-8") as f:
            current = json.load(f)
    except (OSError, ValueError):
        current = {}
    current.update(parts)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(current, f, indent=2)
    os.replace(tmp, path)


def _age_hours(stamp):
    try:
        t = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    return round((datetime.now(timezone.utc) - t).total_seconds() / 3600, 1)


def backup_status():
    """dict(last, check, failure, age_hours, check_age_days, problems[])."""
    try:
        with open(status_path(core.DATA_DIR), encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = {}
    last, check, failure = st.get("last_backup"), st.get("last_check"), st.get("last_failure")
    age = _age_hours(last["at"]) if last else None
    check_age = _age_hours(check["at"]) if check else None
    problems = []
    if last is None:
        problems.append("No backup has been recorded on this server.")
    elif age is not None and age > WARN_HOURS:
        problems.append(f"The newest backup is {int(age // 24)} days old.")
    if failure and (not last or failure.get("at", "") > last.get("at", "")):
        problems.append(f"The last backup attempt failed: {failure.get('error', 'unknown error')}.")
    if last is not None and (check is None or (check_age is not None and check_age > CHECK_WARN_DAYS * 24)):
        problems.append("No backup has been checked by a trial restore in the last month "
                        "(run backup.py with --verify).")
    elif check is not None and not check.get("ok"):
        problems.append(f"The last trial restore failed: {check.get('detail', '')}")
    return dict(last=last, check=check, failure=failure, age_hours=age,
                check_age_days=round(check_age / 24, 1) if check_age is not None else None, problems=problems)


@bp.route("/health")
def health():
    db_ok = True
    try:
        conn = core.db()
        conn.execute("SELECT 1 FROM tenants LIMIT 1").fetchall()
        conn.close()
    except Exception:                      # noqa: BLE001
        db_ok = False
    st = backup_status()
    backup = "never" if st["last"] is None else ("old" if st["age_hours"] is not None and st["age_hours"] > WARN_HOURS
                                                 else "ok")
    status = "error" if not db_ok else ("ok" if not st["problems"] else "warning")
    resp = jsonify(status=status, database="ok" if db_ok else "error", backup=backup,
                   backup_age_hours=st["age_hours"],
                   backup_checked=bool(st["check"] and st["check"].get("ok")))
    resp.status_code = 503 if not db_ok else 200
    resp.headers["Cache-Control"] = "no-store"
    return resp
