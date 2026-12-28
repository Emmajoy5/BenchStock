"""Tests for 5.4: stock levels, aliquots, taking tubes out, scan mode, box
checks, attached files, the freezer list, moving a box, and bulk edit.

Run with:  python test_stage2.py
Uses a temporary data folder, so it never touches a real installation.
"""
import atexit
import csv
import io
import os
import shutil
import tempfile
from datetime import date, timedelta

_TEST_DATA = tempfile.mkdtemp(prefix="bs-stage2-test-")
os.environ["APP_DATA_DIR"] = _TEST_DATA
os.environ.setdefault("ADMIN_USERNAME", "superadmin")
os.environ.setdefault("ADMIN_PASSWORD", "stage2-test-super-1")
for k in ("SMTP_HOST", "SMTP_FROM", "PUBLIC_BASE_URL"):
    os.environ.pop(k, None)
atexit.register(shutil.rmtree, _TEST_DATA, True)

import app as core                     # noqa: E402
import attachments                     # noqa: E402
import reminders                       # noqa: E402
import scan                            # noqa: E402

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


def allrows(sql, args=()):
    conn = core.db()
    rows = conn.execute(sql, args).fetchall()
    conn.close()
    return rows


def run(sql, args=()):
    conn = core.db()
    conn.execute(sql, args)
    conn.commit()
    conn.close()


def notes(cid):
    return [r["note"] for r in allrows("SELECT note FROM record_history WHERE record_key=? AND field IS NULL "
                                       "ORDER BY history_id", (cid,))]


client().post("/signup", data=dict(lab_name="Stock Lab", username="pi", password="Pi-pass-2026xyz", full_name="Dr Pi"))
adm = client("pi", "Pi-pass-2026xyz")
for u in ("ada", "ben", "vee"):
    adm.post("/admin/users", data=dict(username=u, password="Member-pass-9876", role="user", full_name=u.title()))
ada, ben, vee = (client(u, "Member-pass-9876") for u in ("ada", "ben", "vee"))
ada.post("/projects/new", data=dict(name="Ada's isolates"))
P = one("SELECT project_id FROM projects WHERE name=?", ("Ada's isolates",))[0]
TID = one("SELECT tenant_id FROM projects WHERE project_id=?", (P,))[0]
for name, role in (("ben", "editor"), ("vee", "viewer")):
    uid = one("SELECT user_id FROM users WHERE username=?", (name,))[0]
    run("INSERT INTO project_members (project_id, user_id, role, status) VALUES (?,?,?,?)", (P, uid, role, "active"))


def add(who, genus, species, strain, box="Box 1", pos=None, project=P):
    data = dict(record_type="microbial_strain", project_id=str(project), genus=genus, species=species, strain=strain,
                storage_freezer="-80 A", storage_box=box)
    if pos:
        data["storage_position"] = pos
    who.post("/species/new", data=data)
    return one("SELECT collection_id FROM organisms WHERE strain=?", (strain,))[0]


A = add(ada, "Bacillus", "subtilis", "BS-168", pos="A2")
B = add(ada, "Escherichia", "coli", "EC-1", pos="C1")

# --- stock ---------------------------------------------------------------------------------------
r = ada.post(f"/species/{A}/stock", data=dict(action="settings", unit="tubes", amount="5", low="2"))
o = one("SELECT * FROM organisms WHERE collection_id=?", (A,))
check("stock settings: unit, amount and low level are saved", (o["stock_unit"], o["stock_amount"], o["stock_low"]) == ("tubes", 5, 2))
ada.post(f"/species/{A}/stock", data=dict(action="used_one"))
check("'Used one' takes one off", one("SELECT stock_amount FROM organisms WHERE collection_id=?", (A,))[0] == 4)
r = ada.post(f"/species/{A}/stock", data=dict(action="used", amount="3", note="for a growth curve"), follow_redirects=True)
check("using stock below the low level says so", b"at or below the low-stock level" in r.data
      and one("SELECT stock_amount FROM organisms WHERE collection_id=?", (A,))[0] == 1)
r = ada.post(f"/species/{A}/stock", data=dict(action="used", amount="5"), follow_redirects=True)
check("stock can't go below zero", b"cannot be used" in r.data
      and one("SELECT stock_amount FROM organisms WHERE collection_id=?", (A,))[0] == 1)
ada.post(f"/species/{A}/stock", data=dict(action="counted", amount="6"))
ada.post(f"/species/{A}/stock", data=dict(action="added", amount="2"))
check("counting and adding set the amount", one("SELECT stock_amount FROM organisms WHERE collection_id=?", (A,))[0] == 8)
check("each stock change is in the history with the note", any("for a growth curve" in (n or "") for n in notes(A))
      and any("Counted: 6" in (n or "") for n in notes(A)))
check("a viewer can't change stock", vee.post(f"/species/{A}/stock", data=dict(action="used_one")).status_code == 403)
ada.post(f"/species/{A}/stock", data=dict(action="used", amount="7"))
check("low stock shows on the home page", b"Low stock" in ada.get("/").data and A.encode() in ada.get("/stock").data)

# --- taking the main tube out ---------------------------------------------------------------------
due = (date.today() + timedelta(days=2)).isoformat()
r = ben.post(f"/species/{B}/checkout", data=dict(action="out", note="streak a plate", due=due), follow_redirects=True)
o = one("SELECT * FROM organisms WHERE collection_id=?", (B,))
check("an editor can take a tube out, with a reason and due date", o["out_by"] == "Ben" and o["out_due"] == due
      and o["out_note"] == "streak a plate")
check("...a second take-out is refused", b"Already out with Ben" in ben.post(f"/species/{B}/checkout",
      data=dict(action="out"), follow_redirects=True).data)
check("...it shows on the home page and the stock page", b"Out of storage" in ada.get("/").data
      and B.encode() in ada.get("/stock").data)
check("...and on the storage map", b"out: Ben" in ada.get("/storage").data)
r = ben.post(f"/species/{B}/checkout", data=dict(action="out", due="2020-01-01"), follow_redirects=True)
r = ben.post(f"/species/{B}/checkout", data=dict(action="in", position="A2"), follow_redirects=True)
check("putting back into a used position is refused", b"already used by" in r.data
      and one("SELECT out_by FROM organisms WHERE collection_id=?", (B,))[0] == "Ben")
ben.post(f"/species/{B}/checkout", data=dict(action="in", position="c 2"))
o = one("SELECT * FROM organisms WHERE collection_id=?", (B,))
check("putting back clears it and can change the position", o["out_by"] is None and o["storage_position"] == "c 2")
check("taking out and putting back are in the history", any("Taken out of storage by Ben" in (n or "") for n in notes(B))
      and any("Put back" in (n or "") for n in notes(B)))
check("a past due date is refused", b"in the past" in ben.post(f"/species/{B}/checkout",
      data=dict(action="out", due="2020-01-01"), follow_redirects=True).data)

# --- aliquots ------------------------------------------------------------------------------------------
r = ada.post(f"/species/{A}/aliquots", data=dict(count="4", amount="50 µL", freezer="-80 A", box="Box 1",
                                                 positions="A1", set_unit="1"), follow_redirects=True)
al = allrows("SELECT * FROM aliquots_view") if False else allrows(
    "SELECT * FROM record_aliquots WHERE organism_id=(SELECT organism_id FROM organisms WHERE collection_id=?) "
    "ORDER BY number", (A,))
check("aliquots fill the next free positions, skipping used ones", [a["position"] for a in al] == ["A1", "A3", "A4", "A5"])
check("...are numbered and named after the record", [a["number"] for a in al] == [1, 2, 3, 4]
      and f"{A}/1".encode() in r.data)
check("...and the stock is now counted in aliquots", one("SELECT stock_unit FROM organisms WHERE collection_id=?",
                                                         (A,))[0] == "aliquots" and b"4 aliquots" in ada.get(f"/species/{A}").data)
r = ada.post(f"/species/{A}/aliquots", data=dict(count="2", freezer="-80 A", box="Box 1", positions="A5, B1"),
             follow_redirects=True)
check("a listed position that is taken is refused", b"already used" in r.data
      and one("SELECT COUNT(*) FROM record_aliquots")[0] == 4)
r = ada.post(f"/species/{A}/aliquots", data=dict(count="2", freezer="-80 A", box="Box 1", positions="B1 B2 B3"),
             follow_redirects=True)
check("the wrong number of positions is refused", b"one position for each" in r.data)
ben.post(f"/species/{A}/aliquots/2", data=dict(action="out", note="PCR", due=due))
check("an aliquot can be taken out", one("SELECT status, out_by FROM record_aliquots WHERE number=2")[:] == ("out", "Ben"))
check("...and the stock counts only those in storage", b"3 aliquots" in ada.get(f"/species/{A}").data)
r = ben.post(f"/species/{A}/aliquots/2", data=dict(action="in", position="A4"), follow_redirects=True)
check("...putting it back where another aliquot is is refused", b"already used by" in r.data)
ben.post(f"/species/{A}/aliquots/2", data=dict(action="in", position="B9"))
check("...putting it back elsewhere moves it", one("SELECT status, position FROM record_aliquots WHERE number=2")[:]
      == ("in_store", "B9"))
ada.post(f"/species/{A}/aliquots/3", data=dict(action="used"))
ada.post(f"/species/{A}/aliquots/4", data=dict(action="discarded", note="contaminated"))
check("aliquots can be used up or discarded", [a["status"] for a in allrows("SELECT status FROM record_aliquots ORDER BY number")]
      == ["in_store", "in_store", "used", "discarded"])
check("...and a used-up one can't be taken out", b"so that can" in ada.post(
    f"/species/{A}/aliquots/3", data=dict(action="out"), follow_redirects=True).data)
check("an aliquot's QR address opens the record at that aliquot",
      ada.get(f"/species/{A}/aliquots/2").headers["Location"].endswith("#aliquot-2"))
h = [r["field"] for r in allrows("SELECT field FROM record_history WHERE record_key=? AND field LIKE 'Aliquot %'", (A,))]
check("each aliquot's changes are in the history", "Aliquot 2" in h and "Aliquot 4" in h)
r = ada.get(f"/labels/print?cid={A}&aliquots=1")
check("labels print for the aliquots in storage", r.status_code == 200 and f"{A}/1".encode() in r.data
      and f"{A}/3".encode() not in r.data)
check("aliquots show on the storage map", f"{A}/1".encode() in ada.get("/storage").data)
r = ada.post("/species/new", data=dict(record_type="microbial_strain", project_id=str(P), genus="Listeria",
                                       species="innocua", storage_freezer="-80 A", storage_box="Box 1",
                                       storage_position="A1"), follow_redirects=True)
check("adding a record where an aliquot is warns", f"{A}/1".encode() in r.data and b"already recorded" in r.data)

# --- scan mode --------------------------------------------------------------------------------------------
check("codes are read in each form", scan.parse_code("bs-bacsub-001") == ("record", "BS-BACSUB-001", None)
      and scan.parse_code(" BS-BACSUB-001/3 ") == ("record", "BS-BACSUB-001", 3)
      and scan.parse_code("https://lab.example.org/species/BS-BACSUB-001/aliquots/2") == ("record", "BS-BACSUB-001", 2)
      and scan.parse_code("SEQ-00012") == ("sequence", 12, None) and scan.parse_code("") is None)
r = ben.post("/scan", data=dict(code=A.lower(), mode="open"))
check("scanning in 'open' mode goes to the record", r.status_code == 302 and r.headers["Location"].endswith(f"/species/{A}"))
r = ben.post("/scan", data=dict(code=f"http://x/species/{A}/aliquots/2", mode="open"))
check("...an aliquot's QR address goes to that aliquot", f"/species/{A}/aliquots/2" in r.headers["Location"])
r = ben.post("/scan", data=dict(code=B, mode="out"))
check("in 'take out' mode it asks to confirm, with one button", r.status_code == 200 and f"Take out {B}".encode() in r.data)
out_before = one("SELECT out_at FROM organisms WHERE collection_id=?", (B,))[0]
r = ben.get(f"/scan?mode=out&code={B}")
check("a scan link shows the same confirmation and changes nothing by itself", B.encode() in r.data
      and b'name="action"' in r.data and one("SELECT out_at FROM organisms WHERE collection_id=?", (B,))[0] == out_before)
r = ben.post("/scan", data=dict(code="BS-NOPE-999", mode="open"))
check("an unknown code says so", b"No record BS-NOPE-999" in r.data)
import cv2                             # noqa: E402
img = cv2.QRCodeEncoder.create().encode(f"http://lab/species/{B}")
img = cv2.resize(img, (img.shape[1] * 12, img.shape[0] * 12), interpolation=cv2.INTER_NEAREST)
img = cv2.copyMakeBorder(img, 60, 60, 60, 60, cv2.BORDER_CONSTANT, value=255)
ok, png = cv2.imencode(".png", img)
r = ben.post("/scan", data=dict(mode="open", photo=(io.BytesIO(png.tobytes()), "label.png")),
             content_type="multipart/form-data")
check("a photo of a QR label is read on the server", r.status_code == 302 and r.headers["Location"].endswith(f"/species/{B}"))
r = ben.post("/scan", data=dict(mode="open", photo=(io.BytesIO(b"not an image"), "x.jpg")),
             content_type="multipart/form-data")
check("...and a photo with no code says so", b"No QR code could be read" in r.data)
check("the scan page may use the camera, and only this site", "camera=(self)" in ben.get("/scan").headers["Permissions-Policy"])

# --- box check ------------------------------------------------------------------------------------------
ada.get("/scan/check")
r = ada.post("/scan/check", data=dict(place="-80 A||Box 1"))
chk = int(r.headers["Location"].rsplit("/", 1)[1])
ada.post(f"/scan/check/{chk}", data=dict(code=f"{A}/1"))
ada.post(f"/scan/check/{chk}", data=dict(code=A))
C = add(ada, "Pseudomonas", "putida", "PP-1", box="Box 7", pos="A1")
r = ada.post(f"/scan/check/{chk}", data=dict(code=C))
check("a box check spots a tube that is recorded somewhere else", b"recorded at" in r.data and b"Box 7" in r.data)
r = ada.get(f"/scan/check/{chk}")
check("...and lists what is found and what is not yet", b"found" in r.data and b"not yet" in r.data)
ada.post(f"/scan/check/{chk}/finish")
check("finishing marks found records as verified today", one("SELECT last_verified_date FROM organisms WHERE collection_id=?",
                                                             (A,))[0] == date.today().isoformat())
check("...and writes found and NOT FOUND into the history", any("Box check of -80 A / Box 1" in (n or "") and "NOT FOUND" in n
                                                                for n in notes(A)))
check("...and a finished check takes no more scans", b"Finished" in ada.post(f"/scan/check/{chk}", data=dict(code=B)).data
      and one("SELECT found FROM box_checks WHERE check_id=?", (chk,))[0].count(B) == 0)

# --- files ---------------------------------------------------------------------------------------------
r = ada.post(f"/species/{A}/files", data=dict(kind="Material transfer agreement", title="Signed MTA",
                                              file=(io.BytesIO(b"%PDF-1.4 test mta"), "MTA signed.pdf")),
             content_type="multipart/form-data", follow_redirects=True)
fr = one("SELECT * FROM record_files")
check("a file can be attached, with a checksum", fr is not None and fr["filename"] == "MTA signed.pdf"
      and len(fr["sha256"]) == 64 and b"MTA signed.pdf" in r.data)
check("...stored under a random name, not the uploaded one", "MTA" not in fr["file_path"])
d = vee.get(f"/files/{fr['file_id']}")
check("a viewer of the project can open it", d.status_code == 200 and d.data == b"%PDF-1.4 test mta"
      and d.headers["X-Content-Type-Options"] == "nosniff")
check("...it is not reachable through the photo address", ada.get("/" + fr["file_path"]).status_code == 404)
r = ada.post(f"/species/{A}/files", data=dict(kind="Other", file=(io.BytesIO(b"<script>x</script>"), "page.html")),
             content_type="multipart/form-data", follow_redirects=True)
check("web pages and scripts can't be attached", b"be attached. Use PDF" in r.data and one("SELECT COUNT(*) FROM record_files")[0] == 1)
attachments.MAX_MB = 0.0001
r = ada.post(f"/species/{A}/files", data=dict(kind="Other", file=(io.BytesIO(b"x" * 500), "big.txt")),
             content_type="multipart/form-data", follow_redirects=True)
attachments.MAX_MB = 25
check("files over the size limit are refused and not kept", b"larger than" in r.data
      and one("SELECT COUNT(*) FROM record_files")[0] == 1
      and len(list((core.UPLOAD_DIR / "files").rglob("*.txt"))) == 0)
check("a viewer can't attach or remove", vee.post(f"/species/{A}/files", data=dict(kind="Other")).status_code == 403
      and vee.post(f"/files/{fr['file_id']}/remove", data=dict(reason="no")).status_code == 403)
ada.post(f"/files/{fr['file_id']}/remove", data=dict(reason=""))
check("removing a file needs a reason", one("SELECT voided_at FROM record_files")[0] is None)
ada.post(f"/files/{fr['file_id']}/remove", data=dict(reason="superseded by the 2027 MTA"))
fr2 = one("SELECT * FROM record_files")
check("a removed file is kept, marked removed", fr2["voided_at"] and fr2["void_reason"] == "superseded by the 2027 MTA"
      and (core.DATA_DIR / fr2["file_path"]).exists())
check("adding and removing files are in the history", any("MTA signed.pdf" in (n or "") and "Material" in n for n in notes(A))
      and any("superseded" in (n or "") for n in notes(A)))
client().post("/signup", data=dict(lab_name="Other Lab", username="oth", password="Other-pass-2026xyz"))
oth = client("oth", "Other-pass-2026xyz")
check("another lab can't open the file", oth.get(f"/files/{fr['file_id']}").status_code == 404)

# --- deleting keeps aliquots and files in the recycle bin ---------------------------------------------------
X = add(ada, "Serratia", "marcescens", "SM-1", box="Box 3", pos="A1")
ada.post(f"/species/{X}/aliquots", data=dict(count="2", freezer="-80 A", box="Box 3", positions="B1"))
ada.post(f"/species/{X}/files", data=dict(kind="Datasheet", file=(io.BytesIO(b"datasheet"), "sheet.txt")),
         content_type="multipart/form-data")
path = one("SELECT file_path FROM record_files WHERE filename='sheet.txt'")[0]
ada.post(f"/species/{X}/delete", data=dict(reason="test"))
check("deleting a record takes its file out of the catalogue", not (core.DATA_DIR / path).exists())
bin_id = one("SELECT bin_id FROM deleted_records WHERE collection_id=?", (X,))[0]
ada.post(f"/bin/{bin_id}/restore")
check("restoring brings back its aliquots and file", one(
    "SELECT COUNT(*) FROM record_aliquots a JOIN organisms o ON o.organism_id=a.organism_id WHERE o.collection_id=?",
    (X,))[0] == 2 and (core.DATA_DIR / path).exists())

# --- freezer list and moving a box ---------------------------------------------------------------------------
r = ada.get("/storage/report?freezer=-80 A")
check("the freezer list shows every tube there, box by box", r.status_code == 200 and A.encode() in r.data
      and f"{A}/1".encode() in r.data and b"Box 7" in r.data)
check("...with the people to contact", b"People to contact" in r.data and b"Ada" in r.data)
rows = list(csv.reader(io.StringIO(ada.get("/storage/report?freezer=-80 A&format=csv").get_data(as_text=True).lstrip("﻿"))))
check("...and as CSV", rows[0][:4] == ["freezer", "rack", "box", "position"] and any(r[4] == f"{A}/1" for r in rows))
import storage                         # noqa: E402
storage.REPORT_ROWS_ON_SCREEN = 2
r = ada.get("/storage/report?freezer=-80 A")
check("a freezer too big for one page lists its racks instead", b"too many for one page" in r.data
      and A.encode() not in r.data and b"rack=" in r.data)
r = ada.get("/storage/report?freezer=-80 A&rack=")
check("...and opens one rack at a time", A.encode() in r.data and b"Whole freezer" in r.data)
storage.REPORT_ROWS_ON_SCREEN = 1500
check("moving a box is for administrators", ada.post("/admin/storage/move-box", data={"from": "-80 A||Box 1",
                                                                                     "to_freezer": "-20 B"}).status_code == 403)
r = adm.post("/admin/storage/move-box", data={"from": "-80 A||Box 1", "to_freezer": "-80 A", "to_box": "Box 7"},
             follow_redirects=True)
check("moving onto a box that has tubes is refused", b"Give the moved box another name" in r.data)
r = adm.post("/admin/storage/move-box", data={"from": "-80 A||Box 1", "to_freezer": "-20 B", "to_rack": "R2"},
             follow_redirects=True)
check("a whole box moves in one step: records and aliquots",
      one("SELECT storage_freezer, storage_rack, storage_box, storage_position FROM organisms WHERE collection_id=?",
          (A,))[:] == ("-20 B", "R2", "Box 1", "A2")
      and one("SELECT freezer, rack FROM record_aliquots WHERE number=1 AND organism_id=(SELECT organism_id FROM "
              "organisms WHERE collection_id=?)", (A,))[:] == ("-20 B", "R2"))
check("...with a history entry on each record", any("Box moved from -80 A / Box 1 to -20 B / R2 / Box 1" in (n or "")
                                                    for n in notes(B)))

# --- bulk edit -----------------------------------------------------------------------------------------------
ben.post("/projects/new", data=dict(name="Ben's own"))
P2 = one("SELECT project_id FROM projects WHERE name=?", ("Ben's own",))[0]
D = add(ben, "Vibrio", "fischeri", "VF-1", project=P2)
r = ben.get(f"/bulk?cid={A}&cid={B}&cid={D}&action=tag_add&tag=heat-shock")
check("bulk edit previews each record", r.status_code == 200 and A.encode() in r.data and D.encode() in r.data
      and b"Apply to 3" in r.data)
ben.post("/bulk", data=dict(cid=[A, B, D], action="tag_add", tag="heat-shock", confirm="1"))
check("...and applies to each one", one("SELECT COUNT(*) FROM tags WHERE tag='heat-shock'")[0] == 3)
check("...with a history entry on each", all(any("Bulk edit of 3 record(s)" in (n or "") for n in notes(c)) for c in (A, B, D)))
r = ben.get(f"/bulk?cid={A}&cid={D}&action=project&project_id={P2}")
check("moving out of a project needs its owner", b"only the project&#39;s owner" in r.data or b"only the project's owner" in r.data)
ben.post("/bulk", data=dict(cid=[A, D], action="project", project_id=str(P2), confirm="1"))
check("...so only the allowed records move", one("SELECT project_id FROM organisms WHERE collection_id=?", (A,))[0] == P)
ada.post("/bulk", data=dict(cid=[A, B], action="schedule", days="90", confirm="1"))
check("a check schedule can be set on many records", all(one(
    "SELECT viability_category, revival_interval_days FROM organisms WHERE collection_id=?", (c,))[:] == ("periodic", 90)
    for c in (A, B)))
ada.post("/bulk", data=dict(cid=[A, B], action="category", data_category="confidential", confirm="1"))
check("...and a data category", one("SELECT data_category FROM organisms WHERE collection_id=?", (B,))[0] == "confidential")
r = vee.post("/bulk", data=dict(cid=[A, B], action="tag_remove", tag="heat-shock", confirm="1"), follow_redirects=True)
check("a viewer's bulk edit changes nothing", one("SELECT COUNT(*) FROM tags WHERE tag='heat-shock'")[0] == 3)
check("the catalogue has tick boxes for it", b'name="cid"' in ada.get("/catalog").data)

# --- weekly email includes stock and tubes out ------------------------------------------------------------------
run("UPDATE users SET email='ben@example.org' WHERE username='ben'")
run("UPDATE organisms SET stock_unit='tubes', stock_amount=1, stock_low=2 WHERE collection_id=?", (B,))
ben.post(f"/species/{B}/checkout", data=dict(action="out", note="assay", due=due))
conn = core.db()
u = conn.execute("SELECT * FROM users WHERE username='ben'").fetchone()
extra = reminders.stock_for(conn, TID, u)
text = reminders.digest_text("Stock Lab", reminders.due_items(conn, TID, u), extra)
conn.close()
check("the weekly email lists what the person has out and low stock", "Out of storage with you" in text
      and B in text and "Low stock" in text)

# --- the lab's data export carries the new tables ----------------------------------------------------------------
import zipfile                         # noqa: E402
z = zipfile.ZipFile(io.BytesIO(adm.get("/export").data))
check("the data export includes aliquots, attached files and box checks",
      {"record_aliquots.csv", "record_files.csv", "box_checks.csv"} <= set(z.namelist())
      and len(z.read("record_aliquots.csv").splitlines()) > 1)

# --- storage is not only freezers -----------------------------------------------------
# Insect collections sit in fluid, herbarium material in cabinets and plant lines in
# growth rooms. The forms used to say "Freezer" everywhere, which told those labs the
# tool was not for them.
import storage as _st                                                    # noqa: E402
for _k in ("Preserved in formalin", "Preserved in ethanol", "Growth room or chamber",
           "Dry or pinned collection", "Herbarium press", "Desiccator"):
    check(f"storage kinds offer {_k.lower()}", _k in _st.KINDS)
_setup = adm.get("/admin/storage").data
check("the storage page asks which lab or room a unit stands in", b"Lab or room" in _setup)
check("...and no longer calls every unit a freezer",
      b"Storage units:" in _setup and b"Freezers, fridges and other places" not in _setup)

# A tube is fetched by somebody walking to a room, so the room comes before the box.
_c = core.db()
_c.execute("INSERT INTO storage_freezers (tenant_id, name, kind, room) VALUES (?,?,?,?)",
           (TID, "Specimen cupboard", "Preserved in formalin", "Micro lab"))
_c.execute("""UPDATE organisms SET storage_freezer='Specimen cupboard', storage_rack='',
              storage_box='Jar 3', storage_position='A1' WHERE collection_id=?""", (A,))
_c.commit(); _c.close()
_page = adm.get(f"/species/{A}").data
check("a record names the lab the unit stands in", b"Micro lab" in _page)
check("...before the unit and the position",
      _page.index(b"Micro lab") < _page.index(b"Specimen cupboard"))

# --- sending a sequence to NCBI is the person's decision, not the tool's -------------
_oli = adm.post("/species/new", data=dict(record_type="oligo", project_id=str(P), name="BLAST-test",
                                          v_sequence="ATGCGTACGTTAGCACTGGATCCGTTAACGGCATTAGCCGT",
                                          storage_freezer="-20 A", storage_box="Box 1"))
print("   [oligo post]", _oli.status_code)
import re as _re
_txt = _re.sub(rb"<[^>]+>", b" ", _oli.data)
_flash = _re.findall(rb'class="flash[^"]*"[^>]*>([^<]{3,160})', _oli.data) or _re.findall(rb"error[^>]*>([^<]{3,160})", _oli.data)
print("   [oligo err]", [b" ".join(f.split()) for f in _flash][:3])
_row = one("SELECT collection_id FROM organisms WHERE record_type='oligo' ORDER BY organism_id DESC")
print("   [oligo row]", _row and _row[0])
_ocid = _row[0]
_op = adm.get(f"/species/{_ocid}").data
check("a sequence record offers a BLAST at NCBI", b"BLAST this sequence at NCBI" in _op)
check("...opening in a new tab at NCBI's own form",
      b'action="https://blast.ncbi.nlm.nih.gov/Blast.cgi"' in _op and b'target="_blank"' in _op)
check("...carrying the sequence as FASTA, named by its record",
      b"ATGCGTACGTTAGCACTGGATCCGTTAACGGCATTAGCCGT" in _op and _ocid.encode() in _op)
check("...and saying plainly that this sends it outside the lab",
      b"leaves your" in _op and b"laboratory only when you press the button" in _op)
check("...without starting the search itself", b'name="CMD"' not in _op)

# --- the tool is not brewing-specific -------------------------------------------------
# Attenuation and off-flavour meant nothing to a plant line or an insect collection,
# and a strain form that asks for them tells those labs it is not for them.
for _url, _what in ((f"/species/{A}", "the record page"),
                    (f"/species/{A}/edit", "the edit form"),
                    ("/species/new?record_type=microbial_strain", "the add form")):
    _d = adm.get(_url).data
    check(f"no brewing relevance on {_what}",
          b"Brewing relevance" not in _d and b"Attenuation" not in _d and b"Off-flavor" not in _d)
check("the AI relevance scoring went with it",
      adm.post(f"/species/{A}/ai-relevance").status_code == 404)
# Nothing a lab already typed is thrown away.
_c = core.db()
# --- a lab photographs more than plates -----------------------------------------------
# A gel, a slide or an instrument screen is worth keeping against the record, but a dish
# crop and a coverage estimate mean nothing on one, so the plate tools are offered only
# where they apply.
import PIL.Image as _PI
_buf = io.BytesIO()
_PI.new("RGB", (60, 60), (30, 30, 30)).save(_buf, "PNG")
_r = ada.post(f"/species/{A}/upload", data={
        "collection_id": A, "image": (io.BytesIO(_buf.getvalue()), "gel.png"),
        "image_type": "Gel or blot", "uploaded_by": "Ada"},
    content_type="multipart/form-data", follow_redirects=True)
check("a gel image uploads against a strain", _r.status_code == 200)
_page = ada.get(f"/species/{A}").data
check("...and is labelled as what it is", b"Gel or blot" in _page)
check("...with no dish crop or relief offered for it",
      _page.count(b"Build 3D model (optional)") == 0)
# With a real plate beside it, the plate-only tools appear once: for the plate.
ada.post(f"/species/{A}/upload", data={
        "collection_id": A, "image": (io.BytesIO(_buf.getvalue()), "plate.png"),
        "image_type": "Culture plate", "media": "YPD agar"},
    content_type="multipart/form-data", follow_redirects=True)
_page2 = ada.get(f"/species/{A}").data
check("...while a culture plate still gets them",
      _page2.count(b"Build 3D model (optional)") == 1)

_bad = ada.post(f"/species/{A}/upload", data={
        "collection_id": A, "image": (io.BytesIO(_buf.getvalue()), "p.png"),
        "image_type": "Something made up"},
    content_type="multipart/form-data", follow_redirects=True)
_c2 = core.db()
check("an unknown kind falls back to a culture plate",
      _c2.execute("SELECT image_type FROM plate_images ORDER BY image_id DESC LIMIT 1"
                  ).fetchone()[0] == "Culture plate")
_c2.close()

check("...but the stored values are kept",
      _c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='brewing_relevance'").fetchone()
      is not None)
_c.close()

print()
if failures:
    print(f"{len(failures)} check(s) FAILED:")
    for f in failures:
        print("  -", f)
    raise SystemExit(1)
print("All checks passed.")
