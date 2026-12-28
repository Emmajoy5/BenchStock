"""Scan mode and box checks.

Scan mode (/scan) takes a label's code three ways:
  - typed, or from a USB or Bluetooth barcode scanner (they type the code and
    press Enter, so the box is focused and ready);
  - a photo of the label taken with the phone's camera, read here on the
    server (works on any phone, including iPhones);
  - live from the camera, in browsers that can read QR codes themselves
    (Chrome and Edge on Android, for example); others fall back to the photo.

A code can be a record ID (BS-STAAUR-001), an aliquot (BS-STAAUR-001/3), a
sequencing record (SEQ-00012) or the address printed in a label's QR code. In
"open" mode the record opens; in "take out" and "put back" mode the tube is
shown with one button to confirm, so the wrong tube is not moved by accident.

Box check (/scan/check) goes through one box: scan every tube in it, and the
page shows what has been found, what is still missing, and anything that is
recorded somewhere else. Finishing writes the result into each record's
history and sets "last verified" on the records found.
"""
import json
import re
from datetime import date, datetime

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

bp = Blueprint("scan", __name__)
core = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS box_checks (
    check_id     INTEGER PRIMARY KEY,
    tenant_id    INTEGER NOT NULL,
    freezer      TEXT,
    rack         TEXT,
    box          TEXT,
    started_by   TEXT,
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    found        TEXT NOT NULL DEFAULT '[]',
    elsewhere    TEXT NOT NULL DEFAULT '[]',
    unknown      TEXT NOT NULL DEFAULT '[]'
);
"""
MODES = {"open": "Open the record", "out": "Take out", "in": "Put back"}


def init(app_module):
    global core
    core = app_module
    app_module.app.register_blueprint(bp)


def ensure_schema(conn):
    conn.executescript(SCHEMA)
    conn.commit()


def parse_code(text):
    """(kind, id, aliquot number) from what was typed or scanned, or None.
    kind is 'record' or 'sequence'."""
    t = (text or "").strip()
    if not t:
        return None
    m = re.search(r"/species/([A-Za-z0-9][A-Za-z0-9_.-]*)(?:/aliquots/(\d+))?", t)
    if m:
        return "record", m.group(1).upper(), int(m.group(2)) if m.group(2) else None
    m = re.search(r"/sequences/(\d+)", t)
    if m:
        return "sequence", int(m.group(1)), None
    m = re.fullmatch(r"SEQ-?(\d+)", t, re.I)
    if m:
        return "sequence", int(m.group(1)), None
    m = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9_.-]*?)(?:\s*/\s*(\d+))?", t)
    if m:
        return "record", m.group(1).upper(), int(m.group(2)) if m.group(2) else None
    return None


def decode_photo(file_storage):
    """The text of the first QR code in an uploaded photo, or None."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return None
    raw = file_storage.read(15 * 1024 * 1024)
    img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return None
    det = cv2.QRCodeDetector()
    h, w = img.shape[:2]
    tries = [img]
    scale = 1600 / max(h, w)
    if scale < 1:
        tries.insert(0, cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA))
    for im in tries:
        for candidate in (im, cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)):
            try:
                text, pts, _ = det.detectAndDecode(candidate)
            except cv2.error:
                continue
            if text:
                return text
    return None


def _resolve(text):
    """dict(cid, number, data, aliquot, label) for something the person can
    see, or (None, message)."""
    parsed = parse_code(text)
    if parsed is None:
        return None, "That isn't a record ID or label code."
    kind, ident, number = parsed
    if kind == "sequence":
        return dict(sequence=ident), None
    data = core.get_organism(ident)
    if data is None:
        return None, f"No record {ident} that you can open."
    item = dict(cid=ident, number=number, data=data, aliquot=None, label=ident)
    if number is not None:
        conn = core.db()
        a = conn.execute("SELECT * FROM record_aliquots WHERE organism_id=? AND number=?",
                         (data["org"]["organism_id"], number)).fetchone()
        conn.close()
        if a is None:
            return None, f"{ident} has no aliquot {number}."
        item["aliquot"] = a
        item["label"] = f"{ident}/{number}"
    return item, None


@bp.route("/scan", methods=["GET", "POST"])
def scan_home():
    mode = request.values.get("mode", "open")
    mode = mode if mode in MODES else "open"
    item, problem, text = None, None, ""
    if request.method == "POST":
        f = request.files.get("photo")
        if f is not None and f.filename:
            text = decode_photo(f) or ""
            if not text:
                problem = ("No QR code could be read in that photo. Hold the phone closer, keep the label flat and "
                           "in good light, or type the ID.")
        else:
            text = (request.form.get("code") or "").strip()[:300]
        if text and not problem:
            item, problem = _resolve(text)
            if item and "sequence" in item:
                return redirect(url_for("genomics.sequence", seq_id=item["sequence"]))
            if item and mode == "open":
                if item["number"] is not None:
                    return redirect(url_for("stock.aliquot_page", cid=item["cid"], number=item["number"]))
                return redirect(url_for("species", cid=item["cid"]))
    elif mode != "open" and request.args.get("code"):
        # a link such as /scan?mode=in&code=BS-XXX-001/2 shows the confirmation; nothing changes until it is sent
        text = request.args["code"].strip()[:300]
        item, problem = _resolve(text)
        if item and "sequence" in item:
            item, problem = None, "Sequencing records are not taken out or put back."
    return render_template("scan.html", mode=mode, modes=MODES, item=item, problem=problem, text=text,
                           today=date.today().isoformat())


# --------------------------------------------------------------------------- #
# Box check
# --------------------------------------------------------------------------- #
def _k(s):
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def _box_contents(conn, tid, freezer, rack, box):
    """Everything recorded in one box: [dict(code, cid, number, position, name, status, out_by)]."""
    key = (_k(freezer), _k(rack), _k(box))
    vis = core._vis("o")
    out = []
    for o in conn.execute(f"SELECT o.* FROM organisms o WHERE o.tenant_id=? AND {vis}", (tid,)):
        if (_k(o["storage_freezer"]), _k(o["storage_rack"]), _k(o["storage_box"])) == key:
            out.append(dict(code=o["collection_id"], cid=o["collection_id"], number=None, position=o["storage_position"],
                            name=o["full_name"], status="out" if o["out_at"] else "in_store", out_by=o["out_by"]))
    for a in conn.execute(f"SELECT a.*, o.collection_id, o.full_name FROM record_aliquots a JOIN organisms o ON "
                          f"o.organism_id=a.organism_id WHERE a.tenant_id=? AND a.status IN ('in_store','out') AND {vis}",
                          (tid,)):
        if (_k(a["freezer"]), _k(a["rack"]), _k(a["box"])) == key:
            out.append(dict(code=f"{a['collection_id']}/{a['number']}", cid=a["collection_id"], number=a["number"],
                            position=a["position"], name=a["full_name"], status=a["status"], out_by=a["out_by"]))
    return sorted(out, key=lambda x: core._natural_key(x["position"] or "~"))


def _locations(conn, tid):
    seen = {}
    vis = core._vis("o")
    for o in conn.execute(f"SELECT o.storage_freezer f, o.storage_rack r, o.storage_box b FROM organisms o "
                          f"WHERE o.tenant_id=? AND COALESCE(o.storage_box,'')<>'' AND {vis}", (tid,)):
        seen.setdefault((_k(o["f"]), _k(o["r"]), _k(o["b"])), (o["f"] or "", o["r"] or "", o["b"] or ""))
    for a in conn.execute("SELECT freezer f, rack r, box b FROM record_aliquots WHERE tenant_id=? AND "
                          "status IN ('in_store','out') AND COALESCE(box,'')<>''", (tid,)):
        seen.setdefault((_k(a["f"]), _k(a["r"]), _k(a["b"])), (a["f"] or "", a["r"] or "", a["b"] or ""))
    import storage
    for b in storage.boxes(conn, tid):
        seen.setdefault((_k(b["freezer"]), _k(b["rack"]), _k(b["name"])), (b["freezer"], b["rack"] or "", b["name"]))
    return sorted(seen.values(), key=lambda t: tuple(core._natural_key(x) for x in t))


@bp.route("/scan/check", methods=["GET", "POST"])
def check_home():
    tid = core.tenant_id()
    conn = core.db()
    if request.method == "POST":
        raw = request.form.get("place", "")
        places = {"|".join(p): p for p in _locations(conn, tid)}
        place = places.get(raw)
        if place is None:
            conn.close()
            flash("Choose a box.")
            return redirect(url_for("scan.check_home"))
        me = core.current_user()
        cur = conn.execute("INSERT INTO box_checks (tenant_id, freezer, rack, box, started_by, started_at) "
                           "VALUES (?,?,?,?,?,?)", (tid, place[0], place[1], place[2], me["full_name"] or me["username"],
                                                    datetime.now().strftime("%Y-%m-%d %H:%M")))
        conn.commit()
        conn.close()
        return redirect(url_for("scan.check_page", check_id=cur.lastrowid))
    places = _locations(conn, tid)
    recent = conn.execute("SELECT * FROM box_checks WHERE tenant_id=? ORDER BY check_id DESC LIMIT 10", (tid,)).fetchall()
    conn.close()
    return render_template("box_check_start.html", places=places, recent=recent)


def _check_or_404(conn, check_id):
    row = conn.execute("SELECT * FROM box_checks WHERE check_id=? AND tenant_id=?", (check_id, core.tenant_id())).fetchone()
    if row is None:
        abort(404)
    return row


@bp.route("/scan/check/<int:check_id>", methods=["GET", "POST"])
def check_page(check_id):
    conn = core.db()
    chk = _check_or_404(conn, check_id)
    tid = chk["tenant_id"]
    expected = _box_contents(conn, tid, chk["freezer"], chk["rack"], chk["box"])
    found, elsewhere, unknown = json.loads(chk["found"]), json.loads(chk["elsewhere"]), json.loads(chk["unknown"])
    message = None
    if request.method == "POST" and not chk["finished_at"]:
        f = request.files.get("photo")
        text = (decode_photo(f) or "") if f is not None and f.filename else (request.form.get("code") or "").strip()[:300]
        parsed = parse_code(text) if text else None
        codes = {e["code"]: e for e in expected}
        if not text:
            message = ("warn", "No QR code could be read in that photo." if f is not None and f.filename else
                       "Scan or type a label.")
        elif parsed is None or parsed[0] != "record":
            unknown.append(text)
            message = ("warn", f"{text}: not a record label.")
        else:
            code = parsed[1] + (f"/{parsed[2]}" if parsed[2] is not None else "")
            if code in found or any(x["code"] == code for x in elsewhere):
                message = ("ok", f"{code} was already scanned.")
            elif code in codes:
                found.append(code)
                e = codes[code]
                message = ("ok", f"{code} found" + (f" (recorded at {e['position']})" if e["position"] else "") + ".")
            else:
                item, problem = _resolve(code)
                if item is None:
                    unknown.append(code)
                    message = ("warn", f"{code}: {problem}")
                else:
                    o = item["data"]["org"]
                    rec = (core.storage_summary(o) if item["aliquot"] is None else
                           " / ".join(x for x in (item["aliquot"]["freezer"], item["aliquot"]["rack"],
                                                  item["aliquot"]["box"], item["aliquot"]["position"]) if x))
                    elsewhere.append(dict(code=code, recorded=rec or "no location", name=o["full_name"]))
                    message = ("warn", f"{code} is here, but it is recorded at {rec or 'no location'}.")
        conn.execute("UPDATE box_checks SET found=?, elsewhere=?, unknown=? WHERE check_id=?",
                     (json.dumps(found), json.dumps(elsewhere), json.dumps(unknown[-50:]), check_id))
        conn.commit()
    conn.close()
    missing = [e for e in expected if e["code"] not in found]
    return render_template("box_check.html", chk=chk, expected=expected, found=set(found), missing=missing,
                           elsewhere=elsewhere, unknown=unknown, message=message)


@bp.route("/scan/check/<int:check_id>/finish", methods=["POST"])
def check_finish(check_id):
    import audit
    conn = core.db()
    chk = _check_or_404(conn, check_id)
    if chk["finished_at"]:
        conn.close()
        return redirect(url_for("scan.check_page", check_id=check_id))
    tid = chk["tenant_id"]
    place = " / ".join(x for x in (chk["freezer"], chk["rack"], chk["box"]) if x)
    expected = _box_contents(conn, tid, chk["freezer"], chk["rack"], chk["box"])
    found = set(json.loads(chk["found"]))
    today = date.today().isoformat()
    by_record = {}
    for e in expected:
        by_record.setdefault(e["cid"], []).append(e)
    for cid, items in by_record.items():
        org = conn.execute("SELECT * FROM organisms WHERE tenant_id=? AND collection_id=?", (tid, cid)).fetchone()
        if org is None:
            continue
        seen = [e["code"] for e in items if e["code"] in found]
        lost = [e["code"] for e in items if e["code"] not in found and e["status"] != "out"]
        if not seen and not lost:
            continue
        note = (f"Box check of {place}: " + (f"found {', '.join(seen)}" if seen else "")
                + ("; " if seen and lost else "") + (f"NOT FOUND {', '.join(lost)}" if lost else "") + ".")
        with audit.track(conn, org["organism_id"], "audit", note):
            if cid in found:
                conn.execute("UPDATE organisms SET last_verified_date=? WHERE organism_id=?", (today, org["organism_id"]))
    conn.execute("UPDATE box_checks SET finished_at=? WHERE check_id=?", (datetime.now().strftime("%Y-%m-%d %H:%M"),
                                                                          check_id))
    conn.commit()
    conn.close()
    missing = [e["code"] for e in expected if e["code"] not in found and e["status"] != "out"]
    flash(f"Box check of {place} finished: {len(found)} found" + (f", {len(missing)} not found" if missing else "")
          + ". The result is in each record's history.")
    return redirect(url_for("scan.check_page", check_id=check_id))
