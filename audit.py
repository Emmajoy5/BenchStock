"""Change history for every record.

What is kept
    Each change is one or more rows that share a change_id: a summary row
    (no field) saying what happened, and one row for each field that changed,
    with the value before and after. Field changes are found by comparing a
    snapshot of the record taken before the change with one taken after, so a
    new field or a new kind of change is covered without extra code.

Rows are only added
    Triggers in the database refuse any UPDATE or DELETE on record_history, so
    nothing in the application can rewrite or remove it. Whoever runs the
    server can still open the database file itself; see "Before you rely on
    it" in the README.

How records are found
    By lab and record ID (BS-PLS-0001). An ID is never given to another record,
    even after a record is deleted, so a deleted record keeps its history and
    gets it back when it is restored from the recycle bin.

Edit conflicts
    fingerprint() is a hash of the snapshot. The edit form carries the
    fingerprint of the record as it was when the form opened; if the record
    has changed since, the save is stopped and the person is shown what
    changed (see conflict_changes()).
"""
import csv
import hashlib
import io
import json
import secrets
from contextlib import contextmanager
from datetime import datetime, timezone

from flask import Blueprint, Response, abort, g, has_request_context, render_template, request

bp = Blueprint("history", __name__)
core = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS record_history (
    history_id    INTEGER PRIMARY KEY,
    change_id     TEXT NOT NULL,
    tenant_id     INTEGER NOT NULL,
    record_key    TEXT NOT NULL,
    organism_id   INTEGER,
    record_label  TEXT,
    at            TEXT NOT NULL,
    user_id       INTEGER,
    username      TEXT,
    action        TEXT NOT NULL,
    field         TEXT,
    old_value     TEXT,
    new_value     TEXT,
    note          TEXT
);
CREATE INDEX IF NOT EXISTS idx_history_record ON record_history(tenant_id, record_key, history_id);
CREATE INDEX IF NOT EXISTS idx_history_time ON record_history(tenant_id, at);
CREATE INDEX IF NOT EXISTS idx_history_change ON record_history(change_id);
CREATE TRIGGER IF NOT EXISTS record_history_keep_rows BEFORE UPDATE ON record_history
BEGIN SELECT RAISE(ABORT, 'record history cannot be changed'); END;
CREATE TRIGGER IF NOT EXISTS record_history_keep_rows_del BEFORE DELETE ON record_history
BEGIN SELECT RAISE(ABORT, 'record history cannot be deleted'); END;
"""

ACTIONS = {
    "created": "Added", "imported": "Imported", "edited": "Edited", "moved": "Moved to another project",
    "deleted": "Deleted (to the recycle bin)", "restored": "Restored from the recycle bin",
    "purged": "Removed for good from the recycle bin",
    "check": "Check logged", "check_voided": "Check voided",
    "gram": "Gram stain logged", "gram_voided": "Gram stain voided",
    "plate": "Plate photo added", "plate_changed": "Plate photo changed", "plate_voided": "Plate photo voided",
    "link_added": "Link added", "link_removed": "Link removed",
    "sequence": "Sequence changed", "accession_removed": "Accession removed",
    "model": "3D model made", "ai": "AI assistance", "storage": "Storage tidied",
    "lab": "Lab setting", "ncbi": "Checked at NCBI",
    "stock": "Stock changed", "aliquot": "Aliquots", "checkout": "Taken out", "checkin": "Put back",
    "file": "File added", "file_voided": "File removed", "bulk": "Bulk edit", "audit": "Box checked",
}

# organisms columns people see, with the names used on the forms
ORG_FIELDS = [
    ("full_name", "Name"), ("genus", "Genus"), ("species", "Species"), ("strain", "Strain"),
    ("ncbi_taxonomy_id", "NCBI taxonomy ID"), ("collection_type", "Collection"),
    ("target_status", "Status"), ("gram_stain", "Gram stain"), ("media", "Media"),
    ("sample_source_type", "Source"), ("sample_source", "Source details"),
    ("oxygen_requirement", "Oxygen requirement"), ("optimal_temp_c", "Optimal temperature"),
    ("morphology_notes", "Morphology notes"), ("storage_location", "Storage location (text)"),
    ("storage_format", "Storage format"), ("storage_temp_c", "Storage temperature"),
    ("storage_freezer", "Freezer"), ("storage_rack", "Rack"), ("storage_box", "Box"),
    ("storage_position", "Position"), ("date_stored", "Date stored"),
    ("last_verified_date", "Last verified"), ("added_by", "Added by"),
    ("viability_category", "Viability"), ("revival_interval_days", "Check every (days)"),
    ("revival_baseline_date", "Last check before this app"),
    ("last_revival_date", "Last passing check"), ("growth_success", "Latest check result"),
    ("contamination_notes", "Check notes"), ("colony_count", "Colony count"),
    ("data_category", "Data category"), ("shape_config", "3D shape settings"), ("notes", "Notes"),
    ("stock_amount", "Stock"), ("stock_unit", "Stock unit"), ("stock_low", "Low stock at"),
    ("out_by", "Taken out by"), ("out_at", "Taken out at"), ("out_note", "Taken out for"), ("out_due", "Due back"),
]
RELEVANCE_FIELDS = [
    ("role", "Brewing role"), ("attenuation_min", "Attenuation min"), ("attenuation_max", "Attenuation max"),
    ("temp_range_c", "Brewing temperature range"), ("flavor_compounds", "Flavour compounds"),
    ("off_flavor_potential", "Off-flavour potential"), ("spoilage_risk", "Spoilage risk"),
    ("application_notes", "Application notes"),
]
HIDDEN_VALUES = {"_features": "Sequence features", "_topology": "Topology"}
LONG = 160          # longer values are shortened on screen (kept in full in the database and CSV)


def init(app_module):
    global core
    core = app_module
    app_module.app.register_blueprint(bp)
    g = app_module.app.jinja_env.globals
    g["recent_changes"] = recent_changes
    g["history_action_label"] = lambda a: ACTIONS.get(a, a)
    g["short_value"] = short_value


def ensure_schema(conn):
    conn.executescript(SCHEMA)
    conn.commit()


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def short_value(v):
    v = "" if v is None else str(v)
    if len(v) > LONG and v.isalpha() and v.isupper():
        return f"(sequence of {len(v):,} letters)"
    return v if len(v) <= LONG else v[:LONG] + "…"


# --------------------------------------------------------------------------- #
# Snapshots
# --------------------------------------------------------------------------- #
def _clean(v):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def snapshot(conn, oid):
    """Everything a person can see about a record, as {field label: text}.
    Child lists (photos, checks) are covered by their own history entries."""
    org = conn.execute("SELECT * FROM organisms WHERE organism_id=?", (oid,)).fetchone()
    if org is None:
        return {}
    keys = org.keys()
    out = {}
    for col, label in ORG_FIELDS:
        if col in keys:
            out[label] = _clean(org[col])
    proj = conn.execute("SELECT name FROM projects WHERE project_id=?", (org["project_id"],)).fetchone()
    out["Project"] = proj["name"] if proj else _clean(org["project_id"])
    if org["sample_source_lab_id"]:
        lab = conn.execute("SELECT name FROM labs WHERE lab_id=?", (org["sample_source_lab_id"],)).fetchone()
        out["Source lab"] = lab["name"] if lab else str(org["sample_source_lab_id"])
    rel = conn.execute("SELECT * FROM brewing_relevance WHERE organism_id=?", (oid,)).fetchone()
    if rel is not None:
        for col, label in RELEVANCE_FIELDS:
            out[label] = _clean(rel[col])
    import records
    try:
        rtype = records.get_type(conn, org["tenant_id"], org["record_type"])
        labels = {f["key"]: f["label"] for f in rtype["fields"]}
    except Exception:                      # a removed custom type: fall back to the keys
        labels = {}
    for r in conn.execute("SELECT field_key, value FROM record_values WHERE organism_id=?", (oid,)):
        k = r["field_key"]
        out[HIDDEN_VALUES.get(k) or labels.get(k) or k] = _clean(r["value"])
    for r in conn.execute("SELECT f.name, v.value FROM custom_field_values v JOIN custom_fields f "
                          "ON f.field_id=v.field_id WHERE v.organism_id=?", (oid,)):
        out["Custom: " + r["name"]] = _clean(r["value"])
    accs = [f"{r['culture_collection']} {r['accession_number']}" for r in conn.execute(
        "SELECT culture_collection, accession_number FROM accessions WHERE organism_id=? "
        "ORDER BY culture_collection, accession_number", (oid,))]
    out["Accessions"] = "; ".join(accs)
    out["Tags"] = ", ".join(r["tag"] for r in conn.execute(
        "SELECT tag FROM tags WHERE organism_id=? ORDER BY tag", (oid,)))
    links = []
    for r in conn.execute("SELECT l.relation, o.collection_id FROM record_links l JOIN organisms o "
                          "ON o.organism_id=l.to_id WHERE l.from_id=? ORDER BY o.collection_id, l.relation", (oid,)):
        links.append(f"{records.RELATIONS.get(r['relation'], (r['relation'],))[0].lower()} {r['collection_id']}")
    out["Links"] = "; ".join(links)
    try:
        import stock
        out.update(stock.snapshot_lines(conn, oid))
        files = [f"{r['kind']}: {r['filename']}" for r in conn.execute(
            "SELECT kind, filename FROM record_files WHERE organism_id=? AND voided_at IS NULL ORDER BY file_id", (oid,))]
        out["Files"] = "; ".join(files)
    except Exception:                      # tables not there yet during an upgrade
        pass
    return {k: v for k, v in out.items() if v != "" or k in ("Links", "Accessions", "Tags", "Files")}


def fingerprint(snap):
    return hashlib.sha256(json.dumps(snap, sort_keys=True).encode()).hexdigest()[:24]


def diff(before, after):
    """[(field, old, new)] for every field whose text differs."""
    out = []
    for k in list(before) + [k for k in after if k not in before]:
        a, b = before.get(k, ""), after.get(k, "")
        if a != b:
            out.append((k, a, b))
    return out


# --------------------------------------------------------------------------- #
# Writing
# --------------------------------------------------------------------------- #
def _who(user=None):
    """(user_id, name) of whoever is making the change. user=False means the
    application itself (an automatic step), not the person viewing a page."""
    if user is False:
        return None, "automatic"
    if user is None and core is not None and has_request_context():
        # looked up once per request: inside a big write (a bulk import) a second
        # connection could not read the users table until the write commits
        if "audit_user" not in g:
            g.audit_user = core.current_user()
        user = g.audit_user
    u = user
    if u is None:
        return None, None
    return u["user_id"], (u["full_name"] or u["username"]) if "full_name" in u.keys() else u["username"]


def write(conn, tenant, key, action, note=None, changes=(), organism_id=None, label=None, user=None):
    """Add one change (a summary row and its field rows). Returns the change_id."""
    cid = secrets.token_hex(8)
    uid, uname = _who(user)
    at = now_iso()
    rows = [(cid, tenant, key, organism_id, label, at, uid, uname, action, None, None, None, note)]
    for field, old, new in changes:
        rows.append((cid, tenant, key, organism_id, label, at, uid, uname, action, field, old, new, None))
    conn.executemany("""INSERT INTO record_history (change_id, tenant_id, record_key, organism_id, record_label,
                        at, user_id, username, action, field, old_value, new_value, note)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""", rows)
    return cid


def log(conn, oid, action, note=None, before=None, after=None, user=None, skip_if_unchanged=False):
    """History entry for record `oid`. With before/after snapshots the changed
    fields are listed too; skip_if_unchanged drops an edit that changed nothing."""
    org = conn.execute("SELECT organism_id, tenant_id, collection_id, full_name FROM organisms WHERE organism_id=?",
                       (oid,)).fetchone()
    if org is None:
        return None
    changes = diff(before, after) if before is not None and after is not None else []
    if skip_if_unchanged and not changes:
        return None
    return write(conn, org["tenant_id"], org["collection_id"], action, note, changes,
                 organism_id=oid, label=org["full_name"], user=user)


@contextmanager
def track(conn, oid, action, note=None, skip_if_unchanged=False):
    """with track(conn, oid, "edited"): ...change the record...
    Writes the history entry with every field that changed inside the block."""
    before = snapshot(conn, oid)
    box = {"note": note}
    yield box
    after = snapshot(conn, oid)
    log(conn, oid, action, box["note"], before, after, skip_if_unchanged=skip_if_unchanged)


# --------------------------------------------------------------------------- #
# Reading
# --------------------------------------------------------------------------- #
def _group(rows):
    changes, order = {}, []
    for r in rows:
        c = changes.get(r["change_id"])
        if c is None:
            c = changes[r["change_id"]] = dict(change_id=r["change_id"], at=r["at"], who=r["username"] or "",
                                               action=r["action"], label=ACTIONS.get(r["action"], r["action"]),
                                               key=r["record_key"], record=r["record_label"] or "",
                                               note="", fields=[])
            order.append(r["change_id"])
        if r["field"] is None:
            c["note"] = r["note"] or ""
        else:
            c["fields"].append(dict(field=r["field"], old=r["old_value"] or "", new=r["new_value"] or ""))
    return [changes[k] for k in order]


def changes_for(conn, tenant, key, limit=None, since=None):
    sql = "SELECT * FROM record_history WHERE tenant_id=? AND record_key=?"
    args = [tenant, key]
    if since:
        sql += " AND at>=?"
        args.append(since)
    ids = [r[0] for r in conn.execute(
        f"SELECT change_id FROM ({sql}) GROUP BY change_id ORDER BY MAX(history_id) DESC"
        + (f" LIMIT {int(limit)}" if limit else ""), args)]
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    rows = conn.execute(f"SELECT * FROM record_history WHERE change_id IN ({marks}) "
                        "ORDER BY history_id DESC", ids).fetchall()
    grouped = _group(rows)
    for c in grouped:
        c["fields"].reverse()
    return grouped


def recent_changes(org, n=5):
    conn = core.db()
    try:
        return changes_for(conn, org["tenant_id"], org["collection_id"], limit=n)
    finally:
        conn.close()


def conflict_changes(conn, org, since):
    """Changes to a record made since `since` (UTC), for the edit-conflict notice."""
    return list(reversed(changes_for(conn, org["tenant_id"], org["collection_id"], since=since)))


def _csv(changes, filename):
    s = io.StringIO()
    w = csv.writer(s)
    w.writerow(["when_utc", "record_id", "record", "who", "what", "note", "field", "before", "after"])
    for c in changes:
        base = [c["at"], c["key"], c["record"], c["who"], c["label"], c["note"]]
        if not c["fields"]:
            w.writerow([core._csv_safe(x) for x in base + ["", "", ""]])
        for f in c["fields"]:
            w.writerow([core._csv_safe(x) for x in base + [f["field"], f["old"], f["new"]]])
    return Response("﻿" + s.getvalue(), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@bp.route("/species/<cid>/history")
def record_history(cid):
    data = core.get_organism(cid)
    if data is None:
        abort(404)
    conn = core.db()
    changes = changes_for(conn, data["org"]["tenant_id"], cid)
    conn.close()
    if request.args.get("format") == "csv":
        return _csv(changes, f"{cid}_history.csv")
    page, pg = core.paginate(changes, per_page=50)
    return render_template("history.html", changes=page, pg=pg, cid=cid, org=data["org"], lab_wide=False)


@bp.route("/sequences/<int:seq_id>/history")
def sequence_history(seq_id):
    import genomics
    conn = core.db()
    q = genomics._get_seq(conn, seq_id)            # 404 unless the person can open it
    key = genomics.seq_label(seq_id)
    changes = changes_for(conn, q["tenant_id"], key)
    conn.close()
    if request.args.get("format") == "csv":
        return _csv(changes, f"{key}_history.csv")
    page, pg = core.paginate(changes, per_page=50)
    return render_template("history.html", changes=page, pg=pg, cid=key, seq_id=seq_id,
                           org=dict(full_name=q["title"]), lab_wide=False)


@bp.route("/admin/history")
def lab_history():
    user = core.current_user()
    if user is None or user["role"] != "admin":
        abort(403)
    tid = user["tenant_id"]
    q = request.args.get("q", "").strip()
    who = request.args.get("who", "").strip()
    action = request.args.get("action", "").strip()
    since = request.args.get("since", "").strip()
    until = request.args.get("until", "").strip()
    sql, args = "SELECT change_id FROM record_history WHERE tenant_id=?", [tid]
    if q:
        sql += " AND (record_key LIKE ? OR record_label LIKE ?)"
        args += [f"%{q}%", f"%{q}%"]
    if who:
        sql += " AND username=?"
        args.append(who)
    if action in ACTIONS:
        sql += " AND action=?"
        args.append(action)
    if since:
        sql += " AND at>=?"
        args.append(since[:10])
    if until:
        sql += " AND at<?"
        args.append(until[:10] + " 99")
    conn = core.db()
    ids = [r[0] for r in conn.execute(sql + " GROUP BY change_id ORDER BY MAX(history_id) DESC LIMIT 20000", args)]
    people = [r[0] for r in conn.execute("SELECT DISTINCT username FROM record_history WHERE tenant_id=? "
                                         "AND username IS NOT NULL ORDER BY username", (tid,))]
    csv_wanted = request.args.get("format") == "csv"
    chosen = ids if csv_wanted else core.paginate(ids, per_page=100)[0]
    pg = core.paginate(ids, per_page=100)[1]
    changes = []
    for i in range(0, len(chosen), 500):
        part = chosen[i:i + 500]
        marks = ",".join("?" * len(part))
        rows = conn.execute(f"SELECT * FROM record_history WHERE change_id IN ({marks}) ORDER BY history_id DESC",
                            part).fetchall()
        grouped = _group(rows)
        for c in grouped:
            c["fields"].reverse()
        changes += grouped
    conn.close()
    if csv_wanted:
        return _csv(changes, f"change_history_{datetime.now().date().isoformat()}.csv")
    return render_template("history.html", changes=changes, pg=pg, lab_wide=True, people=people,
                           actions=ACTIONS, f=dict(q=q, who=who, action=action, since=since, until=until))


def export_rows(conn, tenant):
    """Every history row of a lab, for the data export."""
    return conn.execute("SELECT at AS when_utc, record_key AS record_id, record_label AS record, username AS who, "
                        "action, field, old_value AS before, new_value AS after, note, change_id "
                        "FROM record_history WHERE tenant_id=? ORDER BY history_id", (tenant,)).fetchall()
