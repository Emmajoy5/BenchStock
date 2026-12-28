"""Stock levels, aliquots, and taking tubes out of storage.

Stock
    A record can say how much is left: a number of tubes, vials, plates or
    seeds, or a volume or mass, and the level at which it counts as low. "Used
    one" takes one off; "used", "added" and "counted" change the amount with a
    note. Low stock shows on the home page and in the weekly reminder email.

Aliquots
    A record's stock can be split into aliquots, each with its own position,
    amount, label and status (in storage, out, used up, discarded). An aliquot is
    named after its record: BS-STAAUR-001/3 is aliquot 3 of BS-STAAUR-001. When
    the stock unit is "aliquots", the amount is the number in storage.

Taking out and putting back
    The main tube and each aliquot can be taken out (who, when, why, and when it
    is due back) and put back, optionally in a new position. Things out past
    their date show on the home page and in the reminder email of the person who
    has them.

Every change goes into the record's history (audit.py), so the history is also
the record of what was used, by whom and when.
"""
import re
from datetime import date, datetime

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

bp = Blueprint("stock", __name__)
core = None

UNITS = ["tubes", "vials", "aliquots", "plates", "seeds", "µL", "mL", "mg", "g", "units"]
COUNT_UNITS = {"tubes", "vials", "aliquots", "plates", "seeds", "units"}
ORGANISM_COLUMNS = {"stock_amount": "REAL", "stock_unit": "TEXT", "stock_low": "REAL",
                    "out_by": "TEXT", "out_by_id": "INTEGER", "out_at": "TEXT", "out_note": "TEXT", "out_due": "TEXT"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS record_aliquots (
    aliquot_id   INTEGER PRIMARY KEY,
    tenant_id    INTEGER NOT NULL,
    organism_id  INTEGER NOT NULL REFERENCES organisms(organism_id) ON DELETE CASCADE,
    number       INTEGER NOT NULL,
    freezer      TEXT,
    rack         TEXT,
    box          TEXT,
    position     TEXT,
    amount       TEXT,
    status       TEXT NOT NULL DEFAULT 'in_store' CHECK (status IN ('in_store','out','used','discarded')),
    made_on      TEXT,
    made_by      TEXT,
    out_by       TEXT,
    out_by_id    INTEGER,
    out_at       TEXT,
    out_note     TEXT,
    out_due      TEXT,
    UNIQUE (organism_id, number)
);
CREATE INDEX IF NOT EXISTS idx_aliquots_place ON record_aliquots(tenant_id, box, position);
"""
STATUS_LABELS = {"in_store": "in storage", "out": "out", "used": "used up", "discarded": "discarded"}
MAX_ALIQUOTS = 200


def init(app_module):
    global core
    core = app_module
    app_module.app.register_blueprint(bp)
    g = app_module.app.jinja_env.globals
    g["stock_units"] = UNITS
    g["aliquot_status_labels"] = STATUS_LABELS
    g["stock_summary"] = summary
    g["fmt_amount"] = fmt_amount
    g["record_aliquots_for"] = aliquots_for
    g["today_iso"] = lambda: date.today().isoformat()
    g["stock_attention"] = home_lists


def ensure_schema(conn):
    core._ensure_columns(conn, "organisms", ORGANISM_COLUMNS)
    conn.executescript(SCHEMA)
    conn.commit()


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def fmt_amount(v):
    if v is None or v == "":
        return ""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    return str(int(f)) if f.is_integer() else f"{f:g}"


def code(cid, number):
    return f"{cid}/{number}"


def aliquots(conn, oid, include_finished=True):
    sql = "SELECT * FROM record_aliquots WHERE organism_id=?"
    if not include_finished:
        sql += " AND status IN ('in_store','out')"
    return conn.execute(sql + " ORDER BY number", (oid,)).fetchall()


def aliquots_for(org):
    conn = core.db()
    try:
        return aliquots(conn, org["organism_id"])
    finally:
        conn.close()


def where(a):
    return " / ".join(x for x in (a["freezer"], a["rack"], a["box"], a["position"] and "pos. " + a["position"]) if x)


def summary(org):
    """dict(amount, unit, low, is_low, text, in_store, out) for a record."""
    conn = core.db()
    try:
        rows = aliquots(conn, org["organism_id"])
    finally:
        conn.close()
    in_store = sum(1 for a in rows if a["status"] == "in_store")
    out = sum(1 for a in rows if a["status"] == "out")
    keys = org.keys() if hasattr(org, "keys") else org
    unit = org["stock_unit"] if "stock_unit" in keys else None
    amount = in_store if unit == "aliquots" else (org["stock_amount"] if "stock_amount" in keys else None)
    low = org["stock_low"] if "stock_low" in keys else None
    is_low = amount is not None and low is not None and float(amount) <= float(low)
    text = f"{fmt_amount(amount)} {unit or ''}".strip() if amount is not None else ""
    return dict(amount=amount, unit=unit, low=low, is_low=is_low, text=text, in_store=in_store, out=out,
                total=len(rows))


def snapshot_lines(conn, oid):
    """Lines for the record's history snapshot: one per aliquot."""
    out = {}
    for a in aliquots(conn, oid):
        bits = [where(a) or "no position", STATUS_LABELS.get(a["status"], a["status"])]
        if a["amount"]:
            bits.append(a["amount"])
        if a["status"] == "out" and a["out_by"]:
            bits.append(f"with {a['out_by']}")
        out[f"Aliquot {a['number']}"] = ", ".join(bits)
    return out


# --------------------------------------------------------------------------- #
# Positions: records and aliquots share boxes
# --------------------------------------------------------------------------- #
def taken_positions(conn, tid, freezer, rack, box, except_aliquot=None, except_oid=None):
    """{position upper: what holds it} in one box, over records and live aliquots."""
    k = lambda s: re.sub(r"[^a-z0-9]+", "", (s or "").lower())
    key = (k(freezer), k(rack), k(box))
    out = {}
    for r in conn.execute("SELECT organism_id, collection_id, storage_freezer, storage_rack, storage_box, storage_position "
                          "FROM organisms WHERE tenant_id=? AND COALESCE(storage_position,'')<>''", (tid,)):
        if r["organism_id"] != except_oid and (k(r[2]), k(r[3]), k(r[4])) == key:
            out[r[5].strip().upper().replace(" ", "")] = r["collection_id"]
    for a in conn.execute("SELECT a.*, o.collection_id FROM record_aliquots a JOIN organisms o ON o.organism_id=a.organism_id "
                          "WHERE a.tenant_id=? AND a.status IN ('in_store','out') AND COALESCE(a.position,'')<>''", (tid,)):
        if a["aliquot_id"] != except_aliquot and (k(a["freezer"]), k(a["rack"]), k(a["box"])) == key:
            out[a["position"].strip().upper().replace(" ", "")] = code(a["collection_id"], a["number"])
    return out


def _grid(rows, cols):
    import storage
    return [f"{storage.ROW_LETTERS[r]}{c + 1}" for r in range(rows) for c in range(cols)]


def plan_positions(conn, tid, box_row, freezer, rack, boxname, raw, count):
    """Positions for `count` new aliquots. `raw` is a list ("A1, A2, B5") or one
    start position, after which the next free positions in the box are used.
    Returns (positions, problem)."""
    import storage
    parts = [p for p in re.split(r"[\s,;]+", (raw or "").strip().upper()) if p]
    taken = taken_positions(conn, tid, freezer, rack, boxname)
    rows, cols = (box_row["rows"], box_row["cols"]) if box_row is not None else (9, 9)
    if not parts:
        return [None] * count, None
    if len(parts) == count:
        out = []
        for p in parts:
            v, problem = storage.normalise_position(p, rows, cols) if box_row is not None else (p, None)
            if problem:
                return None, problem
            if v.upper() in taken or v in out:
                return None, f"Position {v} is already used ({taken.get(v.upper(), 'twice in this list')})."
            out.append(v)
        return out, None
    if len(parts) != 1:
        return None, f"Give one position for each of the {count} aliquots, or just the first one."
    start, problem = storage.normalise_position(parts[0], rows, cols) if box_row is not None else (parts[0], None)
    if problem:
        return None, problem
    grid = _grid(rows, cols)
    if start not in grid:
        return None, f"Start position {start} is not in a {rows} x {cols} box."
    free = [p for p in grid[grid.index(start):] if p not in taken]
    if len(free) < count:
        return None, f"Only {len(free)} free position(s) from {start} to the end of the box; {count} needed."
    return free[:count], None


# --------------------------------------------------------------------------- #
# Lists for the home page, the stock page and reminders
# --------------------------------------------------------------------------- #
def attention(conn, tid, user=None, vis_sql=None):
    """dict(low=[...], out=[...]) of records low on stock and things out of
    storage. `user` limits to what that person can change; `vis_sql` (an SQL
    fragment over alias o) limits to what the signed-in person can see."""
    import reminders
    allowed = reminders._editable_project_ids(conn, user) if user is not None else None
    extra = f" AND {vis_sql}" if vis_sql else ""
    orgs = conn.execute(f"SELECT o.*, p.name AS project_name FROM organisms o LEFT JOIN projects p "
                        f"ON p.project_id=o.project_id WHERE o.tenant_id=? AND (o.stock_low IS NOT NULL OR "
                        f"o.out_at IS NOT NULL OR o.organism_id IN (SELECT organism_id FROM record_aliquots WHERE "
                        f"tenant_id=? AND status='out')){extra}", (tid, tid)).fetchall()
    counts = {}
    for r in conn.execute("SELECT organism_id, COUNT(*) FROM record_aliquots WHERE tenant_id=? AND status='in_store' "
                          "GROUP BY organism_id", (tid,)):
        counts[r[0]] = r[1]
    today = date.today().isoformat()
    low, out = [], []
    for o in orgs:
        if allowed is not None and o["project_id"] not in allowed:
            continue
        amount = counts.get(o["organism_id"], 0) if o["stock_unit"] == "aliquots" else o["stock_amount"]
        if amount is not None and o["stock_low"] is not None and float(amount) <= float(o["stock_low"]):
            low.append(dict(org=o, amount=amount, unit=o["stock_unit"], project=o["project_name"]))
        if o["out_at"]:
            out.append(dict(org=o, what=o["collection_id"], by=o["out_by"], by_id=o["out_by_id"], at=o["out_at"],
                            due=o["out_due"], note=o["out_note"], late=bool(o["out_due"] and o["out_due"] < today),
                            project=o["project_name"]))
    ids = {o["organism_id"]: o for o in orgs if allowed is None or o["project_id"] in allowed}
    for a in conn.execute("SELECT * FROM record_aliquots WHERE tenant_id=? AND status='out'", (tid,)):
        o = ids.get(a["organism_id"])
        if o is None:
            continue
        out.append(dict(org=o, what=code(o["collection_id"], a["number"]), by=a["out_by"], by_id=a["out_by_id"],
                        at=a["out_at"], due=a["out_due"], note=a["out_note"],
                        late=bool(a["out_due"] and a["out_due"] < today), project=o["project_name"]))
    low.sort(key=lambda x: (float(x["amount"]) - float(x["org"]["stock_low"]), x["org"]["collection_id"]))
    out.sort(key=lambda x: (not x["late"], x["at"] or ""))
    return dict(low=low, out=out)


def home_lists():
    user = core.current_user()
    conn = core.db()
    try:
        return attention(conn, user["tenant_id"], vis_sql=core._vis("o"))
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
def _record(cid):
    data = core.get_organism(cid)
    if data is None:
        abort(404)
    if not data["can_edit"]:
        abort(403)
    return data


def _num(raw):
    raw = (raw or "").strip().replace(",", ".")
    try:
        v = float(raw)
    except ValueError:
        return None
    return v if v >= 0 else None


def _next_or(default):
    """A same-site address to go back to (scan mode passes one), or the default."""
    nxt = request.form.get("next") or ""
    return nxt if nxt.startswith("/") and not nxt.startswith("//") and "\\" not in nxt else default


def _back(cid, anchor="stock"):
    return redirect(url_for("species", cid=cid) + "#" + anchor)


@bp.route("/stock")
def stock_home():
    lists = home_lists()
    me = core.current_user()
    mine = request.args.get("mine") == "1"
    if mine:
        lists["out"] = [x for x in lists["out"] if x["by_id"] == me["user_id"]]
    return render_template("stock.html", low=lists["low"], out=lists["out"], mine=mine)


@bp.route("/species/<cid>/stock", methods=["POST"])
def stock_change(cid):
    import audit
    data = _record(cid)
    org = data["org"]
    action = request.form.get("action", "")
    conn = core.db()
    oid = org["organism_id"]
    note = (request.form.get("note") or "").strip()[:200]
    if action == "settings":
        unit = request.form.get("unit", "").strip()
        unit = unit if unit in UNITS else None
        low = _num(request.form.get("low"))
        amount = _num(request.form.get("amount")) if unit != "aliquots" else None
        if request.form.get("low", "").strip() and low is None:
            conn.close()
            flash("The low-stock level must be a number of 0 or more.")
            return _back(cid)
        with audit.track(conn, oid, "stock", "Stock settings changed.", skip_if_unchanged=True):
            conn.execute("UPDATE organisms SET stock_unit=?, stock_low=?, stock_amount=COALESCE(?, stock_amount), "
                         "updated_at=datetime('now') WHERE organism_id=?", (unit, low, amount, oid))
        conn.commit()
        conn.close()
        flash("Stock settings saved.")
        return _back(cid)
    if org["stock_unit"] == "aliquots":
        conn.close()
        flash("This stock is counted in aliquots: take one out, or mark it used up, in the aliquot list.")
        return _back(cid)
    current = org["stock_amount"] or 0
    if action == "used_one":
        change, words = -1, "Used one"
    else:
        amount = _num(request.form.get("amount"))
        if amount is None or (action != "counted" and amount == 0):
            conn.close()
            flash("Give an amount (a number above 0).")
            return _back(cid)
        change = {"used": -amount, "added": amount, "counted": amount - current}.get(action)
        if change is None:
            conn.close()
            abort(400)
        words = {"used": f"Used {fmt_amount(amount)}", "added": f"Added {fmt_amount(amount)}",
                 "counted": f"Counted: {fmt_amount(amount)}"}[action]
    new = current + change
    if new < 0:
        conn.close()
        flash(f"Only {fmt_amount(current)} {org['stock_unit'] or ''} recorded, so that much cannot be used. "
              "Count the stock and correct it first.")
        return _back(cid)
    unit = org["stock_unit"] or ""
    with audit.track(conn, oid, "stock", f"{words} {unit}".strip() + f", now {fmt_amount(new)} {unit}".rstrip()
                     + (f". {note}" if note else "")):
        conn.execute("UPDATE organisms SET stock_amount=?, updated_at=datetime('now') WHERE organism_id=?", (new, oid))
    conn.commit()
    conn.close()
    low = org["stock_low"]
    flash(f"Stock now {fmt_amount(new)} {unit}.".replace("  ", " ")
          + (" That is at or below the low-stock level." if low is not None and new <= low else ""))
    return _back(cid)


@bp.route("/species/<cid>/checkout", methods=["POST"])
def checkout(cid):
    """Take the main tube out of storage, or put it back."""
    import audit
    data = _record(cid)
    org = data["org"]
    me = core.current_user()
    action = request.form.get("action")
    conn = core.db()
    oid = org["organism_id"]
    if action == "out":
        if org["out_at"]:
            conn.close()
            flash(f"Already out with {org['out_by']} since {org['out_at']}.")
            return _back(cid, "storage")
        due = (request.form.get("due") or "").strip()[:10] or None
        problem = _due_problem(due)
        if problem:
            conn.close()
            flash(problem)
            return _back(cid, "storage")
        note = (request.form.get("note") or "").strip()[:200] or None
        who = me["full_name"] or me["username"]
        with audit.track(conn, oid, "checkout", f"Taken out of storage by {who}" + (f": {note}" if note else "")
                         + (f". Due back {due}." if due else ".")):
            conn.execute("UPDATE organisms SET out_by=?, out_by_id=?, out_at=?, out_note=?, out_due=?, "
                         "updated_at=datetime('now') WHERE organism_id=?", (who, me["user_id"], _now(), note, due, oid))
        msg = "Taken out. Put it back from this page, or scan its label in Scan mode."
    elif action == "in":
        if not org["out_at"]:
            conn.close()
            flash("It is not recorded as out.")
            return _back(cid, "storage")
        pos = (request.form.get("position") or "").strip()
        problem = None
        if pos:
            import storage
            b = storage.find_box(conn, org["tenant_id"], org["storage_freezer"], org["storage_rack"], org["storage_box"])
            if b is not None:
                pos, problem = storage.normalise_position(pos, b["rows"], b["cols"])
            if not problem:
                holder = taken_positions(conn, org["tenant_id"], org["storage_freezer"], org["storage_rack"],
                                         org["storage_box"], except_oid=oid).get(pos.upper().replace(" ", ""))
                if holder:
                    problem = f"Position {pos} is already used by {holder}."
        if problem:
            conn.close()
            flash(problem + " It is still recorded as out.")
            return _back(cid, "storage")
        with audit.track(conn, oid, "checkin", "Put back in storage" + (f" at {pos}" if pos else "") + "."):
            conn.execute("UPDATE organisms SET out_by=NULL, out_by_id=NULL, out_at=NULL, out_note=NULL, out_due=NULL, "
                         "storage_position=COALESCE(?, storage_position), updated_at=datetime('now') WHERE organism_id=?",
                         (pos or None, oid))
        msg = "Put back."
    else:
        conn.close()
        abort(400)
    conn.commit()
    conn.close()
    flash(msg)
    return redirect(_next_or(url_for("species", cid=cid) + "#storage"))


def _due_problem(due):
    if not due:
        return None
    try:
        d = datetime.strptime(due, "%Y-%m-%d").date()
    except ValueError:
        return "Write the date it is due back as YYYY-MM-DD."
    if d < date.today():
        return "The date it is due back is in the past."
    return None


@bp.route("/species/<cid>/aliquots", methods=["POST"])
def make_aliquots(cid):
    import audit
    import storage
    data = _record(cid)
    org = data["org"]
    tid = org["tenant_id"]
    try:
        count = int(request.form.get("count") or 0)
    except ValueError:
        count = 0
    if not 1 <= count <= MAX_ALIQUOTS:
        flash(f"Make between 1 and {MAX_ALIQUOTS} aliquots at a time.")
        return _back(cid, "aliquots")
    conn = core.db()
    form = request.form.copy()
    box_row = None
    if storage.defined(conn, tid):
        raw = (form.get("storage_box_id") or "").strip()
        box_row = conn.execute("SELECT b.*, f.name AS freezer FROM storage_boxes b JOIN storage_freezers f ON "
                               "f.freezer_id=b.freezer_id WHERE b.box_id=? AND b.tenant_id=? AND b.active=1",
                               (int(raw) if raw.isdigit() else -1, tid)).fetchone()
        if box_row is None:
            conn.close()
            flash("Choose the box the aliquots go into.")
            return _back(cid, "aliquots")
        freezer, rack, boxname = box_row["freezer"], box_row["rack"] or "", box_row["name"]
    else:
        freezer = (form.get("freezer") or "").strip()[:80] or (org["storage_freezer"] or "")
        rack = (form.get("rack") or "").strip()[:80]
        boxname = (form.get("box") or "").strip()[:80]
        if not freezer or not boxname:
            conn.close()
            flash("Give the freezer and box the aliquots go into.")
            return _back(cid, "aliquots")
    positions, problem = plan_positions(conn, tid, box_row, freezer, rack, boxname, form.get("positions"), count)
    if problem:
        conn.close()
        flash(problem + " No aliquots were made.")
        return _back(cid, "aliquots")
    amount = (form.get("amount") or "").strip()[:40] or None
    me = core.current_user()
    core.begin_write(conn)                  # so two people splitting one record don't both make /2
    start = (conn.execute("SELECT MAX(number) FROM record_aliquots WHERE organism_id=?",
                          (org["organism_id"],)).fetchone()[0] or 0) + 1
    with audit.track(conn, org["organism_id"], "aliquot",
                     f"{count} aliquot(s) made in {' / '.join(x for x in (freezer, rack, boxname) if x)}"
                     + (f", {amount} each" if amount else "") + "."):
        for i in range(count):
            conn.execute("INSERT INTO record_aliquots (tenant_id, organism_id, number, freezer, rack, box, position, amount, "
                         "made_on, made_by) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (tid, org["organism_id"], start + i, freezer, rack or None, boxname, positions[i], amount,
                          date.today().isoformat(), me["full_name"] or me["username"]))
        if form.get("set_unit") and org["stock_unit"] != "aliquots":
            conn.execute("UPDATE organisms SET stock_unit='aliquots' WHERE organism_id=?", (org["organism_id"],))
    conn.commit()
    conn.close()
    flash(f"Made {count} aliquot(s): {code(cid, start)}" + (f" to {code(cid, start + count - 1)}" if count > 1 else "")
          + ". Print their labels from the aliquot list.")
    return _back(cid, "aliquots")


def _aliquot(conn, org, number):
    a = conn.execute("SELECT * FROM record_aliquots WHERE organism_id=? AND number=?",
                     (org["organism_id"], number)).fetchone()
    if a is None:
        abort(404)
    return a


@bp.route("/species/<cid>/aliquots/<int:number>")
def aliquot_page(cid, number):
    """Where an aliquot's label QR code leads: the record, at that aliquot."""
    data = core.get_organism(cid)
    if data is None:
        abort(404)
    conn = core.db()
    _aliquot(conn, data["org"], number)
    conn.close()
    return redirect(url_for("species", cid=cid, aliquot=number) + f"#aliquot-{number}")


@bp.route("/species/<cid>/aliquots/<int:number>", methods=["POST"])
def aliquot_action(cid, number):
    import audit
    data = _record(cid)
    org = data["org"]
    me = core.current_user()
    who = me["full_name"] or me["username"]
    conn = core.db()
    a = _aliquot(conn, org, number)
    action = request.form.get("action")
    label = code(cid, number)
    note = (request.form.get("note") or "").strip()[:200] or None
    if action == "out" and a["status"] == "in_store":
        due = (request.form.get("due") or "").strip()[:10] or None
        problem = _due_problem(due)
        if problem:
            conn.close()
            flash(problem)
            return _back(cid, f"aliquot-{number}")
        text = f"{label} taken out by {who}" + (f": {note}" if note else "") + (f". Due back {due}." if due else ".")
        sql, args = ("UPDATE record_aliquots SET status='out', out_by=?, out_by_id=?, out_at=?, out_note=?, out_due=? "
                     "WHERE aliquot_id=?", (who, me["user_id"], _now(), note, due, a["aliquot_id"]))
    elif action == "in" and a["status"] == "out":
        pos = (request.form.get("position") or "").strip() or a["position"]
        if pos and pos != a["position"]:
            import storage
            b = storage.find_box(conn, org["tenant_id"], a["freezer"], a["rack"], a["box"])
            problem = None
            if b is not None:
                pos, problem = storage.normalise_position(pos, b["rows"], b["cols"])
            holder = None if problem else taken_positions(conn, org["tenant_id"], a["freezer"], a["rack"], a["box"],
                                                          except_aliquot=a["aliquot_id"]).get(pos.upper())
            if problem or holder:
                conn.close()
                flash((problem or f"Position {pos} is already used by {holder}.") + " It is still recorded as out.")
                return _back(cid, f"aliquot-{number}")
        text = f"{label} put back" + (f" at {pos}" if pos else "") + "."
        sql, args = ("UPDATE record_aliquots SET status='in_store', position=?, out_by=NULL, out_by_id=NULL, out_at=NULL, "
                     "out_note=NULL, out_due=NULL WHERE aliquot_id=?", (pos, a["aliquot_id"]))
    elif action in ("used", "discarded") and a["status"] in ("in_store", "out"):
        text = f"{label} {'used up' if action == 'used' else 'discarded'}" + (f": {note}" if note else "") + "."
        sql, args = ("UPDATE record_aliquots SET status=?, out_by=NULL, out_by_id=NULL, out_at=NULL, out_due=NULL, "
                     "out_note=? WHERE aliquot_id=?", (action, note, a["aliquot_id"]))
    else:
        conn.close()
        flash(f"{label} is {STATUS_LABELS.get(a['status'], a['status'])}, so that can't be done.")
        return _back(cid, f"aliquot-{number}")
    with audit.track(conn, org["organism_id"], "checkout" if action == "out" else "checkin" if action == "in"
                     else "aliquot", text):
        conn.execute(sql, args)
    conn.commit()
    conn.close()
    flash(text)
    return redirect(_next_or(url_for("species", cid=cid) + f"#aliquot-{number}"))
