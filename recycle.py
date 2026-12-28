"""Recycle bin for deleted records.

Deleting a record asks for a reason. The record and everything recorded about
it (field values, checks, Gram stains, plate photo details, links to other
records, accessions, tags) are saved as a snapshot in deleted_records, and its
photos and 3D models are moved into uploads/.recycle-bin/<bin id>/. Nothing is
lost until the bin entry is removed for good: automatically after BIN_DAYS
(30 by default, set RECYCLE_BIN_DAYS), or earlier by a lab administrator.

A restored record gets back its ID, project (or another one chosen when that
project has gone), files and history. Its ID is never given to a new record in
the meantime: next_collection_id() and records.next_id() also look here.
"""
import json
import os
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

bp = Blueprint("recycle", __name__)
core = None

BIN_DAYS = max(1, int(os.environ.get("RECYCLE_BIN_DAYS", "30") or 30))
SCHEMA = """
CREATE TABLE IF NOT EXISTS deleted_records (
    bin_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id      INTEGER NOT NULL,
    organism_id    INTEGER,
    collection_id  TEXT NOT NULL,
    full_name      TEXT,
    record_type    TEXT,
    project_id     INTEGER,
    project_name   TEXT,
    deleted_at     TEXT NOT NULL,
    deleted_by_id  INTEGER,
    deleted_by     TEXT,
    reason         TEXT NOT NULL,
    snapshot       TEXT,
    files          TEXT,
    status         TEXT NOT NULL DEFAULT 'in_bin' CHECK (status IN ('in_bin','restored','purged')),
    finished_at    TEXT,
    finished_by    TEXT
);
CREATE INDEX IF NOT EXISTS idx_bin_tenant ON deleted_records(tenant_id, status, collection_id);
"""
SKIP_TABLES = {"organisms", "record_history", "deleted_records", "sequence_records", "feedback"}


def init(app_module):
    global core
    core = app_module
    app_module.app.register_blueprint(bp)
    app_module.app.jinja_env.globals["bin_count"] = bin_count


def ensure_schema(conn):
    conn.executescript(SCHEMA)
    conn.commit()


def _now():
    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def bin_dir():
    return core.UPLOAD_DIR / ".recycle-bin"


def used_ids(conn, tenant, like):
    """Record IDs kept by the bin (in it, restored or removed), so they are not reused."""
    return [r[0] for r in conn.execute("SELECT collection_id FROM deleted_records WHERE tenant_id=? "
                                       "AND collection_id LIKE ?", (tenant, like))]


def _child_tables(conn):
    out = []
    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'"):
        if name in SKIP_TABLES or name.startswith("sqlite_"):
            continue
        cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{name}")')]
        if "organism_id" in cols:
            out.append(name)
    return sorted(out)


def _pk(conn, table):
    pks = [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")') if r[5]]
    return pks[0] if len(pks) == 1 else None


def _columns(conn, table):
    return [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]


def _companions(rel_paths, image_ids):
    """The files on disk that belong to a record: its photos and models, plus
    each model's GLB and texture and each plate's relief texture."""
    out = []
    for rel in rel_paths:
        p = Path(rel)
        out.append(p)
        if p.suffix == ".stl":
            out += [p.with_suffix(".glb"), p.with_name(p.stem + "-texture.png")]
    for iid in image_ids:
        out.append(Path("models") / f"img{iid}-texture.png")
    seen, unique = set(), []
    for p in out:
        if str(p) not in seen:
            seen.add(str(p))
            unique.append(p)
    return unique


def _inside_data(p):
    try:
        r = p.resolve()
    except OSError:
        return False
    return core.UPLOAD_DIR.resolve() in r.parents or core.MODEL_DIR.resolve() in r.parents


def move_to_bin(conn, org, reason, rel_paths, image_ids, user):
    """Snapshot and delete one record. The caller has checked permission and
    links. Commits; returns the bin id."""
    oid = org["organism_id"]
    snap = {"organisms": [dict(org)]}
    for t in _child_tables(conn):
        rows = [dict(r) for r in conn.execute(f'SELECT * FROM "{t}" WHERE organism_id=?', (oid,))]
        if rows:
            snap[t] = rows
    snap["record_links"] = [dict(r) for r in conn.execute("SELECT * FROM record_links WHERE from_id=?", (oid,))]
    proj = conn.execute("SELECT name FROM projects WHERE project_id=?", (org["project_id"],)).fetchone()
    who = (user["full_name"] or user["username"]) if user else None
    cur = conn.execute("""INSERT INTO deleted_records (tenant_id, organism_id, collection_id, full_name, record_type,
                          project_id, project_name, deleted_at, deleted_by_id, deleted_by, reason, snapshot)
                          VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (org["tenant_id"], oid, org["collection_id"], org["full_name"], org["record_type"],
                        org["project_id"], proj["name"] if proj else None, _iso(_now()),
                        user["user_id"] if user else None, who, reason, json.dumps(snap, default=str)))
    bin_id = cur.lastrowid
    import audit
    audit.write(conn, org["tenant_id"], org["collection_id"], "deleted", "Reason: " + reason,
                organism_id=oid, label=org["full_name"], user=user)
    moved = []
    target_root = bin_dir() / str(bin_id)
    try:
        for rel in _companions(rel_paths, image_ids):
            src = core.DATA_DIR / rel
            if not src.is_file() or not _inside_data(src):
                continue
            dst = target_root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
            moved.append(str(rel))
        conn.execute("UPDATE deleted_records SET files=? WHERE bin_id=?", (json.dumps(moved), bin_id))
        conn.execute("DELETE FROM organisms WHERE organism_id=? AND tenant_id=?", (oid, org["tenant_id"]))
        conn.commit()
    except Exception:
        conn.rollback()
        for rel in moved:                  # put the files back; the record was not deleted
            try:
                (core.DATA_DIR / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(target_root / rel), str(core.DATA_DIR / rel))
            except OSError:
                pass
        raise
    return bin_id


def restore(conn, entry, project_id, user):
    """Put a bin entry back. Returns (ok, message). Commits when ok."""
    if entry["status"] != "in_bin" or not entry["snapshot"]:
        return False, "That entry is no longer in the recycle bin."
    tid = entry["tenant_id"]
    if conn.execute("SELECT 1 FROM organisms WHERE tenant_id=? AND collection_id=?",
                    (tid, entry["collection_id"])).fetchone():
        return False, f"A record with the ID {entry['collection_id']} already exists, so this one can't come back."
    snap = json.loads(entry["snapshot"])
    org = dict(snap["organisms"][0])
    org["project_id"] = project_id
    notes = []
    cols = set(_columns(conn, "organisms"))
    old_oid = org["organism_id"]
    if conn.execute("SELECT 1 FROM organisms WHERE organism_id=?", (old_oid,)).fetchone():
        org.pop("organism_id")
    row = {k: v for k, v in org.items() if k in cols}
    try:
        cur = conn.execute(f"INSERT INTO organisms ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                           list(row.values()))
    except sqlite3.IntegrityError as e:
        conn.rollback()
        return False, f"The record could not be put back ({e})."
    new_oid = cur.lastrowid if "organism_id" not in row else old_oid
    for table, rows in snap.items():
        if table in ("organisms", "record_links"):
            continue
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            continue
        tcols = set(_columns(conn, table))
        pk = _pk(conn, table)
        skipped = 0
        for r in rows:
            r = {k: v for k, v in r.items() if k in tcols}
            r["organism_id"] = new_oid
            for attempt in ("with_id", "new_id"):
                if attempt == "new_id":
                    if not pk or pk not in r or pk == "organism_id":
                        skipped += 1
                        break
                    r.pop(pk)
                try:
                    conn.execute(f'INSERT INTO "{table}" ({", ".join(r)}) VALUES ({", ".join("?" * len(r))})',
                                 list(r.values()))
                    break
                except sqlite3.IntegrityError:
                    if attempt == "new_id":
                        skipped += 1
        if skipped:
            notes.append(f"{skipped} {table.replace('_', ' ')} row(s) clashed with newer entries and were left out")
    lost_links = 0
    for l in snap.get("record_links", []):
        if conn.execute("SELECT 1 FROM organisms WHERE organism_id=? AND tenant_id=?", (l["to_id"], tid)).fetchone():
            conn.execute("INSERT OR IGNORE INTO record_links (tenant_id, from_id, to_id, relation, note, created_by, "
                         "created_at) VALUES (?,?,?,?,?,?,?)",
                         (tid, new_oid, l["to_id"], l["relation"], l.get("note"), l.get("created_by"),
                          l.get("created_at")))
        else:
            lost_links += 1
    if lost_links:
        notes.append(f"{lost_links} link(s) to records that no longer exist were left out")
    root = bin_dir() / str(entry["bin_id"])
    for rel in json.loads(entry["files"] or "[]"):
        src, dst = root / rel, core.DATA_DIR / rel
        if src.is_file() and not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
    shutil.rmtree(root, ignore_errors=True)
    who = (user["full_name"] or user["username"]) if user else None
    conn.execute("UPDATE deleted_records SET status='restored', finished_at=?, finished_by=?, snapshot=NULL "
                 "WHERE bin_id=?", (_iso(_now()), who, entry["bin_id"]))
    import audit
    proj = conn.execute("SELECT name FROM projects WHERE project_id=?", (project_id,)).fetchone()
    audit.write(conn, tid, entry["collection_id"], "restored",
                f"Into project {proj['name'] if proj else project_id}." + (" " + "; ".join(notes) + "." if notes else ""),
                organism_id=new_oid, label=entry["full_name"], user=user)
    conn.commit()
    return True, "; ".join(notes)


def purge(conn, entry, who, reason="kept for the full time"):
    shutil.rmtree(bin_dir() / str(entry["bin_id"]), ignore_errors=True)
    conn.execute("UPDATE deleted_records SET status='purged', finished_at=?, finished_by=?, snapshot=NULL "
                 "WHERE bin_id=?", (_iso(_now()), who, entry["bin_id"]))
    import audit
    audit.write(conn, entry["tenant_id"], entry["collection_id"], "purged", reason,
                organism_id=entry["organism_id"], label=entry["full_name"],
                user=core.current_user() if who != "automatic" else False)


def purge_expired(conn, tenant=None):
    """Remove bin entries older than BIN_DAYS. Returns how many."""
    cutoff = _iso(_now() - timedelta(days=BIN_DAYS))
    sql, args = "SELECT * FROM deleted_records WHERE status='in_bin' AND deleted_at<?", [cutoff]
    if tenant is not None:
        sql += " AND tenant_id=?"
        args.append(tenant)
    rows = conn.execute(sql, args).fetchall()
    for r in rows:
        purge(conn, r, "automatic", f"Kept {BIN_DAYS} days in the recycle bin.")
    conn.commit()
    return len(rows)


# --------------------------------------------------------------------------- #
# Pages
# --------------------------------------------------------------------------- #
def _may_restore(conn, entry, user):
    if user["role"] == "admin":
        return True
    role = core.project_role(conn, entry["project_id"])
    return role == "owner" or (role == "editor" and entry["deleted_by_id"] == user["user_id"])


def bin_count():
    user = core.current_user()
    if user is None or user["tenant_id"] is None:
        return 0
    conn = core.db()
    try:
        rows = conn.execute("SELECT * FROM deleted_records WHERE tenant_id=? AND status='in_bin'",
                            (user["tenant_id"],)).fetchall()
        return sum(1 for r in rows if _may_restore(conn, r, user))
    finally:
        conn.close()


@bp.route("/bin")
def bin_home():
    user = core.current_user()
    tid = core.tenant_id()
    conn = core.db()
    purge_expired(conn, tid)
    rows = conn.execute("SELECT * FROM deleted_records WHERE tenant_id=? AND status='in_bin' ORDER BY bin_id DESC",
                        (tid,)).fetchall()
    entries = []
    for r in rows:
        if not _may_restore(conn, r, user):
            continue
        proj = conn.execute("SELECT project_id, status FROM projects WHERE project_id=? AND tenant_id=?",
                            (r["project_id"], tid)).fetchone()
        deleted = datetime.strptime(r["deleted_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        left = BIN_DAYS - (_now() - deleted).days
        entries.append(dict(r=r, left=max(left, 0), project_ok=bool(proj and proj["status"] != "archived")))
    choices = core.editable_projects(conn)
    recent = conn.execute("SELECT * FROM deleted_records WHERE tenant_id=? AND status<>'in_bin' "
                          "ORDER BY finished_at DESC LIMIT 15", (tid,)).fetchall() if user["role"] == "admin" else []
    conn.close()
    return render_template("recycle_bin.html", entries=entries, projects=choices, days=BIN_DAYS, recent=recent,
                           type_labels_map=core._type_labels())


def _entry_or_404(conn, bin_id):
    row = conn.execute("SELECT * FROM deleted_records WHERE bin_id=? AND tenant_id=?",
                       (bin_id, core.tenant_id())).fetchone()
    if row is None or not _may_restore(conn, row, core.current_user()):
        abort(404)
    return row


@bp.route("/bin/<int:bin_id>/restore", methods=["POST"])
def bin_restore(bin_id):
    conn = core.db()
    entry = _entry_or_404(conn, bin_id)
    allowed = {p["project_id"] for p in core.editable_projects(conn)}
    wanted = request.form.get("project_id", "").strip()
    target = int(wanted) if wanted.isdigit() and int(wanted) in allowed else (
        entry["project_id"] if entry["project_id"] in allowed else None)
    if target is None:
        conn.close()
        flash("Choose a project you can add records to, then restore.")
        return redirect(url_for("recycle.bin_home"))
    ok, notes = restore(conn, entry, target, core.current_user())
    conn.close()
    if not ok:
        flash(notes)
        return redirect(url_for("recycle.bin_home"))
    flash(f"{entry['collection_id']} restored." + (f" Note: {notes}." if notes else ""))
    return redirect(url_for("species", cid=entry["collection_id"]))


@bp.route("/bin/<int:bin_id>/purge", methods=["POST"])
def bin_purge(bin_id):
    user = core.current_user()
    if user["role"] != "admin":
        abort(403)
    conn = core.db()
    entry = _entry_or_404(conn, bin_id)
    if request.form.get("confirm", "").strip().upper() != entry["collection_id"].upper():
        conn.close()
        flash(f"Type the record ID ({entry['collection_id']}) to remove it for good.")
        return redirect(url_for("recycle.bin_home"))
    if entry["status"] == "in_bin":
        purge(conn, entry, user["full_name"] or user["username"], "Removed for good by a lab administrator.")
        conn.commit()
    conn.close()
    flash(f"{entry['collection_id']} removed for good. Its ID will not be used again.")
    return redirect(url_for("recycle.bin_home"))
