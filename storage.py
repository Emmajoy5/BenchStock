"""Defined storage: the lab's freezers, racks and boxes, set up once.

Without it, freezer and box are typed on every record, so "-80A", "-80 A" and
"Freezer -80A" end up as three freezers. Once a lab administrator has defined
at least one box (Admin > Storage), the add and edit forms offer the defined
boxes as a list instead of free text, and a position must exist in the chosen
box (A1 to I9 in a 9 x 9 box, or 1 to 81). Records keep their text columns
(storage_freezer, storage_rack, storage_box), filled from the chosen box, so
exports, imports and older code read them as before.

The set-up page also lists the locations already typed on records, groups the
ones that are probably the same place written differently, and lets the
administrator merge them and turn them into defined boxes. Every change made
to records this way goes into their history.
"""
import re

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

bp = Blueprint("storage", __name__)
core = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS storage_freezers (
    freezer_id   INTEGER PRIMARY KEY,
    tenant_id    INTEGER NOT NULL,
    name         TEXT NOT NULL,
    kind         TEXT,
    temperature  TEXT,
    room         TEXT,
    active       INTEGER NOT NULL DEFAULT 1,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (tenant_id, name)
);
CREATE TABLE IF NOT EXISTS storage_boxes (
    box_id       INTEGER PRIMARY KEY,
    tenant_id    INTEGER NOT NULL,
    freezer_id   INTEGER NOT NULL REFERENCES storage_freezers(freezer_id),
    rack         TEXT NOT NULL DEFAULT '',
    name         TEXT NOT NULL,
    rows         INTEGER NOT NULL DEFAULT 9,
    cols         INTEGER NOT NULL DEFAULT 9,
    active       INTEGER NOT NULL DEFAULT 1,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (freezer_id, rack, name)
);
"""
# Not every collection lives in a freezer. Insect and tissue collections are
# kept in fluid or dry, herbarium material in cabinets, and plant lines in
# growth rooms, so the list covers those as well as cold storage.
KINDS = ["-80 °C freezer", "-20 °C freezer", "Fridge (4 °C)", "Liquid nitrogen", "Incubator",
         "Growth room or chamber", "Room temperature", "Cabinet or shelf", "Desiccator",
         "Preserved in formalin", "Preserved in ethanol", "Other preservative",
         "Dry or pinned collection", "Herbarium press", "Other"]
ROW_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
MAX_SIDE = 26


def init(app_module):
    global core
    core = app_module
    app_module.app.register_blueprint(bp)
    g = app_module.app.jinja_env.globals
    g["storage_choices"] = choices_for_form


def ensure_schema(conn):
    conn.executescript(SCHEMA)
    conn.commit()


def _key(text):
    """Comparison key: case, spaces and punctuation ignored, so '-80A',
    '-80 a' and '-80_A' match."""
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def boxes(conn, tid, active_only=True):
    sql = ("SELECT b.*, f.name AS freezer, f.kind, f.temperature, f.active AS freezer_active FROM storage_boxes b "
           "JOIN storage_freezers f ON f.freezer_id=b.freezer_id WHERE b.tenant_id=?")
    if active_only:
        sql += " AND b.active=1 AND f.active=1"
    rows = conn.execute(sql, (tid,)).fetchall()
    return sorted(rows, key=lambda b: (core._natural_key(b["freezer"]), core._natural_key(b["rack"]),
                                       core._natural_key(b["name"])))


def defined(conn, tid):
    return conn.execute("SELECT 1 FROM storage_boxes b JOIN storage_freezers f ON f.freezer_id=b.freezer_id "
                        "WHERE b.tenant_id=? AND b.active=1 AND f.active=1 LIMIT 1", (tid,)).fetchone() is not None


def box_label(b):
    return " / ".join(x for x in (b["freezer"], b["rack"], b["name"]) if x)


def find_box(conn, tid, freezer, rack, box):
    """The defined box a record's text location points at, or None."""
    for b in boxes(conn, tid, active_only=False):
        if (_key(b["freezer"]), _key(b["rack"]), _key(b["name"])) == (_key(freezer), _key(rack), _key(box)):
            return b
    return None


def normalise_position(pos, rows, cols):
    """'a3', 'A 3' or '21' to the box's own form ('A3'). Returns (value, problem)."""
    p = re.sub(r"\s+", "", (pos or "")).upper()
    if not p:
        return "", None
    m = re.fullmatch(r"([A-Z])-?(\d{1,2})", p)
    if m:
        r = ROW_LETTERS.index(m.group(1)) + 1
        c = int(m.group(2))
        if r <= rows and 1 <= c <= cols:
            return f"{m.group(1)}{c}", None
    elif p.isdigit() and 1 <= int(p) <= rows * cols:
        return str(int(p)), None
    last = ROW_LETTERS[rows - 1] + str(cols)
    return p, f"Position {pos} is not in this box. It has {rows} rows and {cols} columns: A1 to {last}, or 1 to {rows * cols}."


def choices_for_form(org=None):
    """What the storage part of the add and edit forms needs."""
    user = core.current_user()
    if user is None or user["tenant_id"] is None:
        return dict(defined=False, boxes=[], current=None, current_defined=True)
    conn = core.db()
    try:
        tid = user["tenant_id"]
        if not defined(conn, tid):
            return dict(defined=False, boxes=[], current=None, current_defined=True)
        bs = [dict(box_id=b["box_id"], label=box_label(b), rows=b["rows"], cols=b["cols"]) for b in boxes(conn, tid)]
        current, current_defined = None, True
        if org is not None and (org["storage_freezer"] or org["storage_box"]):
            b = find_box(conn, tid, org["storage_freezer"], org["storage_rack"], org["storage_box"])
            current = b["box_id"] if b is not None and b["active"] and b["freezer_active"] else None
            current_defined = current is not None
        return dict(defined=True, boxes=bs, current=current, current_defined=current_defined)
    finally:
        conn.close()


def apply_form(conn, tid, form, org=None):
    """Turn the box chosen on a form into the text location columns and check
    the position. `form` is a mutable MultiDict. Returns a list of problems."""
    if not defined(conn, tid):
        return []
    if org is not None and "storage_box_id" not in form:
        return []                          # a form without the box list (an older page): location as sent
    raw = (form.get("storage_box_id") or "").strip()
    if raw == "keep" and org is not None:
        # an older location that is not a defined box: left as it was
        for k in ("storage_freezer", "storage_rack", "storage_box"):
            form[k] = org[k] or ""
        return []
    if not raw.isdigit():
        if org is None:
            return ["Choose the box it is stored in. (If it is somewhere new, a lab administrator can add the box "
                    "under Admin > Storage.)"]
        return ["Choose the box it is stored in."]
    b = conn.execute("SELECT b.*, f.name AS freezer FROM storage_boxes b JOIN storage_freezers f "
                     "ON f.freezer_id=b.freezer_id WHERE b.box_id=? AND b.tenant_id=? AND b.active=1 AND f.active=1",
                     (int(raw), tid)).fetchone()
    if b is None:
        return ["That box is not on the lab's list any more. Choose another."]
    form["storage_freezer"], form["storage_rack"], form["storage_box"] = b["freezer"], b["rack"] or "", b["name"]
    value, problem = normalise_position(form.get("storage_position"), b["rows"], b["cols"])
    form["storage_position"] = value
    return [problem] if problem else []


def position_ok(conn, tid, freezer, rack, box, position):
    """For the storage map: False when a record's position cannot exist in its defined box."""
    b = find_box(conn, tid, freezer, rack, box)
    if b is None or not position:
        return True
    return normalise_position(position, b["rows"], b["cols"])[1] is None


# --------------------------------------------------------------------------- #
# Set-up page (lab administrators)
# --------------------------------------------------------------------------- #
def _admin():
    user = core.current_user()
    if user is None or user["role"] != "admin":
        abort(403)
    return user


def _typed_locations(conn, tid):
    """Every freezer / rack / box combination typed on records, with counts and
    the highest position seen, grouped by comparison key."""
    rows = conn.execute("""SELECT COALESCE(storage_freezer,'') f, COALESCE(storage_rack,'') r, COALESCE(storage_box,'') b,
                                  COUNT(*) n, GROUP_CONCAT(storage_position, '|') AS positions
                           FROM organisms WHERE tenant_id=? AND (COALESCE(storage_freezer,'')<>'' OR COALESCE(storage_box,'')<>'')
                           GROUP BY 1,2,3""", (tid,)).fetchall()
    groups = {}
    for r in rows:
        k = (_key(r["f"]), _key(r["r"]), _key(r["b"]))
        groups.setdefault(k, []).append(dict(freezer=r["f"], rack=r["r"], box=r["b"], n=r["n"],
                                             positions=[p for p in (r["positions"] or "").split("|") if p]))
    out = []
    for k, spellings in groups.items():
        spellings.sort(key=lambda s: -s["n"])
        rows_needed, cols_needed = 0, 0
        for s in spellings:
            for p in s["positions"]:
                m = re.fullmatch(r"([A-Za-z])\s*-?\s*(\d{1,2})", p.strip())
                if m:
                    rows_needed = max(rows_needed, ROW_LETTERS.index(m.group(1).upper()) + 1)
                    cols_needed = max(cols_needed, int(m.group(2)))
        b = find_box(conn, tid, spellings[0]["freezer"], spellings[0]["rack"], spellings[0]["box"])
        out.append(dict(key="|".join(k), spellings=spellings, total=sum(s["n"] for s in spellings),
                        defined=b is not None, rows=max(rows_needed, 9) if rows_needed <= MAX_SIDE else 9,
                        cols=max(cols_needed, 9) if cols_needed <= MAX_SIDE else 9))
    out.sort(key=lambda g: (g["defined"], -len(g["spellings"]), core._natural_key(g["spellings"][0]["freezer"])))
    return out


@bp.route("/admin/storage")
def setup():
    user = _admin()
    tid = user["tenant_id"]
    conn = core.db()
    freezers = conn.execute("SELECT * FROM storage_freezers WHERE tenant_id=? ORDER BY active DESC, name COLLATE NOCASE",
                            (tid,)).fetchall()
    all_boxes = boxes(conn, tid, active_only=False)
    counts = {}
    for r in conn.execute("SELECT storage_freezer, storage_rack, storage_box, COUNT(*) n FROM organisms "
                          "WHERE tenant_id=? GROUP BY 1,2,3", (tid,)):
        k = (_key(r[0]), _key(r[1]), _key(r[2]))
        counts[k] = counts.get(k, 0) + r[3]
    box_rows = [dict(b=b, used=counts.get((_key(b["freezer"]), _key(b["rack"]), _key(b["name"])), 0)) for b in all_boxes]
    typed = _typed_locations(conn, tid)
    import scan
    places = scan._locations(conn, tid)
    conn.close()
    return render_template("storage_setup.html", freezers=freezers, box_rows=box_rows, kinds=KINDS, places=places,
                           typed=[t for t in typed if not t["defined"] or len(t["spellings"]) > 1],
                           is_defined=any(b["active"] and b["freezer_active"] for b in all_boxes))


def _clean(text, n=80):
    return re.sub(r"\s+", " ", (text or "").strip())[:n]


@bp.route("/admin/storage/freezers", methods=["POST"])
def add_freezer():
    user = _admin()
    name = _clean(request.form.get("name"))
    if not name:
        flash("Give the freezer or fridge a name.")
        return redirect(url_for("storage.setup"))
    conn = core.db()
    clash = [f["name"] for f in conn.execute("SELECT name FROM storage_freezers WHERE tenant_id=?", (user["tenant_id"],))
             if _key(f["name"]) == _key(name)]
    if clash:
        conn.close()
        flash(f"There is already a freezer called {clash[0]}.")
        return redirect(url_for("storage.setup"))
    conn.execute("INSERT INTO storage_freezers (tenant_id, name, kind, temperature, room) VALUES (?,?,?,?,?)",
                 (user["tenant_id"], name, _clean(request.form.get("kind"), 40) or None,
                  _clean(request.form.get("temperature"), 20) or None, _clean(request.form.get("room")) or None))
    conn.commit()
    conn.close()
    flash(f"Added {name}.")
    return redirect(url_for("storage.setup"))


def _rename_on_records(conn, tid, old, new, note):
    """Change the text location on every record at `old` (freezer, rack, box)
    to `new`, with a history entry on each. Returns how many records."""
    import audit
    n = 0
    for r in conn.execute("SELECT organism_id, storage_freezer, storage_rack, storage_box FROM organisms "
                          "WHERE tenant_id=?", (tid,)).fetchall():
        if (_key(r["storage_freezer"]), _key(r["storage_rack"]), _key(r["storage_box"])) != tuple(_key(x) for x in old):
            continue
        if (r["storage_freezer"] or "", r["storage_rack"] or "", r["storage_box"] or "") == tuple(new):
            continue
        with audit.track(conn, r["organism_id"], "storage", note):
            conn.execute("UPDATE organisms SET storage_freezer=?, storage_rack=?, storage_box=?, "
                         "updated_at=datetime('now') WHERE organism_id=?",
                         (new[0] or None, new[1] or None, new[2] or None, r["organism_id"]))
        n += 1
    return n


@bp.route("/admin/storage/freezers/<int:freezer_id>", methods=["POST"])
def edit_freezer(freezer_id):
    user = _admin()
    tid = user["tenant_id"]
    conn = core.db()
    f = conn.execute("SELECT * FROM storage_freezers WHERE freezer_id=? AND tenant_id=?", (freezer_id, tid)).fetchone()
    if f is None:
        conn.close()
        abort(404)
    if request.form.get("action") == "toggle":
        conn.execute("UPDATE storage_freezers SET active=1-active WHERE freezer_id=?", (freezer_id,))
        conn.commit()
        conn.close()
        flash(f"{f['name']} {'taken off the list' if f['active'] else 'back on the list'}.")
        return redirect(url_for("storage.setup"))
    name = _clean(request.form.get("name")) or f["name"]
    if any(_key(o["name"]) == _key(name) and o["freezer_id"] != freezer_id
           for o in conn.execute("SELECT * FROM storage_freezers WHERE tenant_id=?", (tid,))):
        conn.close()
        flash(f"There is already a freezer called {name}.")
        return redirect(url_for("storage.setup"))
    moved = 0
    if name != f["name"]:
        for b in conn.execute("SELECT * FROM storage_boxes WHERE freezer_id=?", (freezer_id,)).fetchall():
            moved += _rename_on_records(conn, tid, (f["name"], b["rack"], b["name"]), (name, b["rack"], b["name"]),
                                        f"Freezer renamed from {f['name']} to {name}.")
    conn.execute("UPDATE storage_freezers SET name=?, kind=?, temperature=?, room=? WHERE freezer_id=?",
                 (name, _clean(request.form.get("kind"), 40) or None, _clean(request.form.get("temperature"), 20) or None,
                  _clean(request.form.get("room")) or None, freezer_id))
    conn.commit()
    conn.close()
    flash(f"Saved {name}." + (f" {moved} record(s) updated to the new name." if moved else ""))
    return redirect(url_for("storage.setup"))


def _size(form):
    try:
        rows, cols = int(form.get("rows") or 9), int(form.get("cols") or 9)
    except ValueError:
        return None
    if not (1 <= rows <= MAX_SIDE and 1 <= cols <= 99):
        return None
    return rows, cols


@bp.route("/admin/storage/boxes", methods=["POST"])
def add_box():
    user = _admin()
    tid = user["tenant_id"]
    name, rack = _clean(request.form.get("name")), _clean(request.form.get("rack"))
    size = _size(request.form)
    fid = request.form.get("freezer_id", "")
    conn = core.db()
    f = conn.execute("SELECT * FROM storage_freezers WHERE freezer_id=? AND tenant_id=?",
                     (int(fid) if fid.isdigit() else -1, tid)).fetchone()
    problem = (None if f else "Choose the freezer the box is in.") or (None if name else "Give the box a name.") or \
              (None if size else f"A box has 1 to {MAX_SIDE} rows and 1 to 99 columns.")
    if not problem and find_box(conn, tid, f["name"], rack, name):
        problem = "That box is already on the list."
    if problem:
        conn.close()
        flash(problem)
        return redirect(url_for("storage.setup"))
    conn.execute("INSERT INTO storage_boxes (tenant_id, freezer_id, rack, name, rows, cols) VALUES (?,?,?,?,?,?)",
                 (tid, f["freezer_id"], rack, name, size[0], size[1]))
    conn.commit()
    conn.close()
    flash(f"Added box {name} in {f['name']}.")
    return redirect(url_for("storage.setup"))


@bp.route("/admin/storage/boxes/<int:box_id>", methods=["POST"])
def edit_box(box_id):
    user = _admin()
    tid = user["tenant_id"]
    conn = core.db()
    b = conn.execute("SELECT b.*, f.name AS freezer FROM storage_boxes b JOIN storage_freezers f "
                     "ON f.freezer_id=b.freezer_id WHERE b.box_id=? AND b.tenant_id=?", (box_id, tid)).fetchone()
    if b is None:
        conn.close()
        abort(404)
    if request.form.get("action") == "toggle":
        conn.execute("UPDATE storage_boxes SET active=1-active WHERE box_id=?", (box_id,))
        conn.commit()
        conn.close()
        flash(f"Box {b['name']} {'taken off the list' if b['active'] else 'back on the list'}.")
        return redirect(url_for("storage.setup"))
    name = _clean(request.form.get("name")) or b["name"]
    rack = _clean(request.form.get("rack")) if "rack" in request.form else b["rack"]
    size = _size(request.form)
    if size is None:
        conn.close()
        flash(f"A box has 1 to {MAX_SIDE} rows and 1 to 99 columns.")
        return redirect(url_for("storage.setup"))
    other = find_box(conn, tid, b["freezer"], rack, name)
    if other is not None and other["box_id"] != box_id:
        conn.close()
        flash("Another box already has that rack and name in this freezer.")
        return redirect(url_for("storage.setup"))
    outside = [r["collection_id"] for r in conn.execute(
        "SELECT collection_id, storage_freezer, storage_rack, storage_box, storage_position FROM organisms WHERE tenant_id=?",
        (tid,)) if (_key(r["storage_freezer"]), _key(r["storage_rack"]), _key(r["storage_box"]))
        == (_key(b["freezer"]), _key(b["rack"]), _key(b["name"])) and r["storage_position"]
        and normalise_position(r["storage_position"], size[0], size[1])[1]]
    if outside:
        conn.close()
        flash(f"Not changed: {len(outside)} record(s) sit outside a {size[0]} x {size[1]} box "
              f"({', '.join(outside[:5])}). Move them first.")
        return redirect(url_for("storage.setup"))
    moved = 0
    if (name, rack) != (b["name"], b["rack"]):
        moved = _rename_on_records(conn, tid, (b["freezer"], b["rack"], b["name"]), (b["freezer"], rack, name),
                                   f"Box renamed from {box_label(b)} to {' / '.join(x for x in (b['freezer'], rack, name) if x)}.")
    conn.execute("UPDATE storage_boxes SET name=?, rack=?, rows=?, cols=? WHERE box_id=?",
                 (name, rack, size[0], size[1], box_id))
    conn.commit()
    conn.close()
    flash(f"Saved box {name}." + (f" {moved} record(s) updated." if moved else ""))
    return redirect(url_for("storage.setup"))


@bp.route("/admin/storage/tidy", methods=["POST"])
def tidy():
    """Merge spellings of one place into one, and optionally add it as a defined box."""
    user = _admin()
    tid = user["tenant_id"]
    key = request.form.get("key", "")
    conn = core.db()
    group = next((g for g in _typed_locations(conn, tid) if g["key"] == key), None)
    if group is None:
        conn.close()
        flash("That location is no longer on the list.")
        return redirect(url_for("storage.setup"))
    chosen = (_clean(request.form.get("freezer")), _clean(request.form.get("rack")), _clean(request.form.get("box")))
    if not chosen[0] or not chosen[2]:
        conn.close()
        flash("Give the freezer and the box.")
        return redirect(url_for("storage.setup"))
    moved = 0
    for sp in group["spellings"]:
        old = (sp["freezer"], sp["rack"], sp["box"])
        if old != chosen:
            moved += _rename_on_records_exact(conn, tid, old, chosen)
    added = ""
    if request.form.get("define"):
        size = _size(request.form) or (group["rows"], group["cols"])
        f = next((x for x in conn.execute("SELECT * FROM storage_freezers WHERE tenant_id=?", (tid,))
                  if _key(x["name"]) == _key(chosen[0])), None)
        if f is None:
            fid = conn.execute("INSERT INTO storage_freezers (tenant_id, name) VALUES (?,?)", (tid, chosen[0])).lastrowid
        else:
            fid = f["freezer_id"]
            if f["name"] != chosen[0]:
                chosen = (f["name"], chosen[1], chosen[2])
                moved += _rename_on_records_exact(conn, tid, (_clean(request.form.get("freezer")), chosen[1], chosen[2]), chosen)
        if not find_box(conn, tid, chosen[0], chosen[1], chosen[2]):
            conn.execute("INSERT INTO storage_boxes (tenant_id, freezer_id, rack, name, rows, cols) VALUES (?,?,?,?,?,?)",
                         (tid, fid, chosen[1], chosen[2], size[0], size[1]))
            added = f" Added it as a {size[0]} x {size[1]} box."
    conn.commit()
    conn.close()
    flash(f"{' / '.join(x for x in chosen if x)}: {moved} record(s) updated.{added}")
    return redirect(url_for("storage.setup"))


def _rename_on_records_exact(conn, tid, old, new):
    import audit
    n = 0
    for r in conn.execute("SELECT organism_id FROM organisms WHERE tenant_id=? AND COALESCE(storage_freezer,'')=? "
                          "AND COALESCE(storage_rack,'')=? AND COALESCE(storage_box,'')=?", (tid,) + tuple(old)).fetchall():
        with audit.track(conn, r["organism_id"], "storage", "Location spelling tidied on the storage set-up page."):
            conn.execute("UPDATE organisms SET storage_freezer=?, storage_rack=?, storage_box=?, updated_at=datetime('now') "
                         "WHERE organism_id=?", (new[0] or None, new[1] or None, new[2] or None, r["organism_id"]))
        n += 1
    return n


# --------------------------------------------------------------------------- #
# Freezer report (for a breakdown) and moving a whole box
# --------------------------------------------------------------------------- #
def _contents(conn, tid, freezer=None, vis_sql=None):
    """Records and live aliquots, optionally in one freezer: list of dicts."""
    extra = f" AND {vis_sql}" if vis_sql else ""
    owners = {}
    for r in conn.execute("SELECT m.project_id, u.full_name, u.username, u.email FROM project_members m JOIN users u "
                          "ON u.user_id=m.user_id WHERE m.role='owner' AND m.status='active' AND u.tenant_id=?", (tid,)):
        owners.setdefault(r["project_id"], []).append(dict(name=r["full_name"] or r["username"], email=r["email"] or ""))
    rows = []
    for o in conn.execute(f"SELECT o.*, p.name AS project_name FROM organisms o LEFT JOIN projects p ON "
                          f"p.project_id=o.project_id WHERE o.tenant_id=?{extra}", (tid,)):
        if freezer is None or _key(o["storage_freezer"]) == _key(freezer):
            rows.append(dict(code=o["collection_id"], cid=o["collection_id"], name=o["full_name"], type=o["record_type"],
                             freezer=o["storage_freezer"] or "", rack=o["storage_rack"] or "", box=o["storage_box"] or "",
                             position=o["storage_position"] or "", project=o["project_name"] or "",
                             owners=owners.get(o["project_id"], []), out=o["out_by"] if o["out_at"] else "",
                             data_category=o["data_category"] or ""))
    for a in conn.execute(f"SELECT a.*, o.collection_id, o.full_name, o.record_type, o.project_id, o.data_category, "
                          f"p.name AS project_name FROM record_aliquots a JOIN organisms o ON o.organism_id=a.organism_id "
                          f"LEFT JOIN projects p ON p.project_id=o.project_id WHERE a.tenant_id=? AND "
                          f"a.status IN ('in_store','out'){extra}", (tid,)):
        if freezer is None or _key(a["freezer"]) == _key(freezer):
            rows.append(dict(code=f"{a['collection_id']}/{a['number']}", cid=a["collection_id"], name=a["full_name"],
                             type=a["record_type"], freezer=a["freezer"] or "", rack=a["rack"] or "", box=a["box"] or "",
                             position=a["position"] or "", project=a["project_name"] or "",
                             owners=owners.get(a["project_id"], []), out=a["out_by"] if a["status"] == "out" else "",
                             data_category=a["data_category"] or ""))
    rows.sort(key=lambda r: tuple(core._natural_key(x) for x in (r["rack"], r["box"], r["position"] or "~", r["code"])))
    return rows


REPORT_ROWS_ON_SCREEN = 1500


@bp.route("/storage/report")
def freezer_report():
    """Everything in one freezer, by rack and box, with the people to call:
    for moving stock when a freezer fails."""
    tid = core.tenant_id()
    conn = core.db()
    names = {}
    for (f,) in conn.execute("SELECT DISTINCT storage_freezer FROM organisms WHERE tenant_id=? AND "
                             "COALESCE(storage_freezer,'')<>''", (tid,)):
        names.setdefault(_key(f), f)
    for (f,) in conn.execute("SELECT DISTINCT freezer FROM record_aliquots WHERE tenant_id=? AND COALESCE(freezer,'')<>''",
                             (tid,)):
        names.setdefault(_key(f), f)
    for (f,) in conn.execute("SELECT name FROM storage_freezers WHERE tenant_id=? AND active=1", (tid,)):
        names[_key(f)] = f
    freezer = request.args.get("freezer", "").strip()
    rows = _contents(conn, tid, freezer, core._vis("o")) if freezer else []
    unit = conn.execute("SELECT * FROM storage_freezers WHERE tenant_id=?", (tid,)).fetchall()
    unit = next((u for u in unit if _key(u["name"]) == _key(freezer)), None)
    conn.close()
    if freezer and request.args.get("format") == "csv":
        import csv as _csv
        import io
        from flask import Response
        s = io.StringIO()
        w = _csv.writer(s)
        w.writerow(["freezer", "rack", "box", "position", "id", "name", "project", "owners", "owner_emails", "out_with"])
        for r in rows:
            w.writerow([core._csv_safe(x) for x in (r["freezer"], r["rack"], r["box"], r["position"], r["code"], r["name"],
                        r["project"], "; ".join(o["name"] for o in r["owners"]),
                        "; ".join(o["email"] for o in r["owners"] if o["email"]), r["out"])])
        return Response("﻿" + s.getvalue(), mimetype="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="freezer_{_key(freezer) or "list"}.csv"'})
    # A big freezer is listed one rack at a time on screen; the CSV always has everything.
    racks = {}
    for r in rows:
        racks.setdefault(r["rack"] or "", {}).setdefault(r["box"] or "", 0)
        racks[r["rack"] or ""][r["box"] or ""] += 1
    rack = request.args.get("rack")
    whole = len(rows)
    if rack is not None:
        rows = [r for r in rows if (r["rack"] or "") == rack]
    summary_only = rack is None and len(rows) > REPORT_ROWS_ON_SCREEN
    boxes_in = {}
    for r in rows:
        boxes_in.setdefault((r["rack"], r["box"]), []).append(r)
    contacts = {}
    for r in rows:
        for o in r["owners"]:
            c = contacts.setdefault(o["name"], dict(name=o["name"], email=o["email"], projects=set(), n=0))
            c["projects"].add(r["project"])
            c["n"] += 1
    return render_template("freezer_report.html", freezers=sorted(names.values(), key=core._natural_key),
                           freezer=freezer, groups=sorted(boxes_in.items(), key=lambda kv: tuple(core._natural_key(x) for x in kv[0])),
                           total=len(rows), contacts=sorted(contacts.values(), key=lambda c: -c["n"]), unit=unit,
                           sensitive=sum(1 for r in rows if r["data_category"] in ("confidential", "restricted")),
                           printed=datetime_now(), whole=whole, rack=rack, summary_only=summary_only,
                           racks=[(k, sorted(v.items(), key=lambda kv: core._natural_key(kv[0])), sum(v.values()))
                                  for k, v in sorted(racks.items(), key=lambda kv: core._natural_key(kv[0]))])


def datetime_now():
    from datetime import datetime
    return datetime.now().strftime("%Y-%m-%d %H:%M")


@bp.route("/admin/storage/move-box", methods=["POST"])
def move_box():
    """Move every tube in one box (records and aliquots) to another freezer or
    rack, in one step, with a history entry on each record."""
    import audit
    user = _admin()
    tid = user["tenant_id"]
    parts = (request.form.get("from") or "").split("|")
    src = [_clean(x) for x in (parts + ["", "", ""])[:3]] if len(parts) == 3 else \
        [_clean(request.form.get(k)) for k in ("from_freezer", "from_rack", "from_box")]
    dst = [_clean(request.form.get(k)) for k in ("to_freezer", "to_rack")]
    if not src[0] or not src[2] or not dst[0]:
        flash("Choose the box and the freezer it is moving to.")
        return redirect(url_for("storage.setup") + "#move")
    new_name = _clean(request.form.get("to_box")) or src[2]
    conn = core.db()
    f = next((x for x in conn.execute("SELECT * FROM storage_freezers WHERE tenant_id=?", (tid,))
              if _key(x["name"]) == _key(dst[0])), None)
    if defined(conn, tid) and f is None:
        conn.close()
        flash(f"{dst[0]} is not on the lab's list of freezers. Add it first.")
        return redirect(url_for("storage.setup") + "#move")
    if f is not None:
        dst[0] = f["name"]
    target = (dst[0], dst[1], new_name)
    if tuple(_key(x) for x in target) == tuple(_key(x) for x in src):
        conn.close()
        flash("That is where the box already is.")
        return redirect(url_for("storage.setup") + "#move")
    import stock
    if stock.taken_positions(conn, tid, *target):
        conn.close()
        flash(f"There is already a box called {new_name} with tubes in it at {' / '.join(x for x in dst if x)}. "
              "Give the moved box another name.")
        return redirect(url_for("storage.setup") + "#move")
    srckey = tuple(_key(x) for x in src)
    place_from, place_to = " / ".join(x for x in src if x), " / ".join(x for x in target if x)
    note = f"Box moved from {place_from} to {place_to}."
    moved = 0
    for o in conn.execute("SELECT * FROM organisms WHERE tenant_id=?", (tid,)).fetchall():
        own = (_key(o["storage_freezer"]), _key(o["storage_rack"]), _key(o["storage_box"])) == srckey
        al = [a for a in conn.execute("SELECT * FROM record_aliquots WHERE organism_id=? AND status IN ('in_store','out')",
                                      (o["organism_id"],)) if (_key(a["freezer"]), _key(a["rack"]), _key(a["box"])) == srckey]
        if not own and not al:
            continue
        with audit.track(conn, o["organism_id"], "storage", note):
            if own:
                conn.execute("UPDATE organisms SET storage_freezer=?, storage_rack=?, storage_box=?, "
                             "updated_at=datetime('now') WHERE organism_id=?",
                             (target[0], target[1] or None, target[2], o["organism_id"]))
                moved += 1
            for a in al:
                conn.execute("UPDATE record_aliquots SET freezer=?, rack=?, box=? WHERE aliquot_id=?",
                             (target[0], target[1] or None, target[2], a["aliquot_id"]))
                moved += 1
    b = find_box(conn, tid, *src)
    if b is not None and f is not None:
        conn.execute("UPDATE storage_boxes SET freezer_id=?, rack=?, name=? WHERE box_id=?",
                     (f["freezer_id"], target[1], target[2], b["box_id"]))
    conn.commit()
    conn.close()
    flash(f"Moved {place_from} to {place_to}: {moved} tube(s) updated.")
    return redirect(url_for("storage.setup") + "#move")
