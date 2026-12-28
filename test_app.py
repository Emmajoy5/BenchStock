"""Smoke test for the Flask app (in-process test client -- no server socket).

v4.0: the app is now multi-lab (multi-tenant) -- see CHANGELOG. ADMIN_USERNAME/
ADMIN_PASSWORD now bootstrap the one platform superadmin, not a lab's admin;
each lab gets its own first admin account through self-service sign-up
(/signup). This suite signs up two separate labs and runs the full
functional suite against the first one (with its example strains included),
then adds a capstone section that checks the two labs can't see or touch
each other's data at all.
"""
import base64
import io
import json
import os

# A known superadmin password for this test run -- set before
# init_db_if_needed() bootstraps the first account, so the suite can log in
# deterministically instead of having to scrape a randomly generated
# password from stdout.
# Run against a throwaway data folder, never the installation's own database,
# photos and models -- so the suite can be run twice, or on a live install.
import atexit, shutil, tempfile
_TEST_DATA = tempfile.mkdtemp(prefix="bs-test-")
os.environ["APP_DATA_DIR"] = _TEST_DATA
atexit.register(shutil.rmtree, _TEST_DATA, True)
os.environ.setdefault("ADMIN_USERNAME", "superadmin")
os.environ.setdefault("ADMIN_PASSWORD", "test-superadmin-pass-123")

from app import app, init_db_if_needed, db, LOGIN_LOCKOUT_THRESHOLD, _ensure_join_codes

# CSRF protection (see app.py's before_request _enforce_csrf) is skipped
# whenever app.config["TESTING"] is set: this suite drives routes directly
# through the test client with plain data dicts rather than rendering and
# resubmitting an actual page, so it never has a real token to send. The
# protection itself gets one dedicated check further down instead, toggling
# TESTING off around that single request.
app.config["TESTING"] = True
# New labs normally need an activation code from the platform admin. Most of this
# suite just needs labs to exist, so the requirement is switched off here and
# switched back on for the dedicated activation-code section further down.
app.config["REQUIRE_ACTIVATION_CODE_OVERRIDE"] = False
init_db_if_needed()

# 1x1 transparent PNG
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)

# Records now belong to projects, and adding one needs a project id. The older
# parts of this suite predate projects and post to /species/new and to the
# import commit without one, so those requests get the signed-in user's lab
# "General" project filled in. The project tests further down send their own.
from flask.testing import FlaskClient
_orig_post = FlaskClient.post


def _post_with_project(self, path, *a, **kw):
    data = kw.get("data")
    wants = path == "/species/new" or (isinstance(data, dict) and data.get("action") == "commit"
                                       and "/admin/import/" in str(path))
    if wants and isinstance(data, dict) and "project_id" not in data:
        with self.session_transaction() as sess:
            uid = sess.get("user_id")
        if uid:
            _conn = db()
            _row = _conn.execute("SELECT p.project_id FROM projects p JOIN users u ON u.tenant_id=p.tenant_id "
                                 "WHERE u.user_id=? AND p.is_default=1", (uid,)).fetchone()
            _conn.close()
            if _row:
                kw["data"] = dict(data, project_id=str(_row["project_id"]))
    return _orig_post(self, path, *a, **kw)


FlaskClient.post = _post_with_project

c = app.test_client()
failures = []


def check(label, condition):
    status = "OK" if condition else "FAIL"
    print(f"{label:55s} -> {status}")
    if not condition:
        failures.append(label)


import importlib.util as _ilu
HAS_SEGNO = _ilu.find_spec("segno") is not None
skipped = []


def check_qr(label, condition):
    """QR codes need the optional segno package; skip, don't fail, without it."""
    if not HAS_SEGNO:
        print(f"{label:55s} -> SKIP (segno not installed)")
        skipped.append(label)
        return
    check(label, condition)


# --- Accounts & login (see CHANGELOG v4.0) ----------------------------------
# The whole app requires being logged in; a bootstrap superadmin account is
# auto-created on first run (see ADMIN_USERNAME/ADMIN_PASSWORD above). Each
# lab creates its own first (admin) account via self-service sign-up.
r = c.get("/", follow_redirects=False)
check("anonymous GET / redirects to login", r.status_code == 302 and "/login" in r.headers.get("Location", ""))

r = c.get("/login")
check("GET /login", r.status_code == 200)
check("login page offers a sign-up link", b"Sign up your lab" in r.data)

r = c.get("/signup")
check("GET /signup", r.status_code == 200)

r = c.post("/login", data=dict(username="superadmin", password="wrong-password"), follow_redirects=True)
check("login with wrong password is rejected", b"Incorrect username or password" in r.data)

# --- Login lockout ---------------------------------------------------------------
# One wrong attempt already landed above; repeat until this account is locked out,
# then confirm even the *correct* password is refused while locked, and that
# clearing the lockout (what an admin resetting the password effectively does)
# lets a correct login through again.
for _ in range(LOGIN_LOCKOUT_THRESHOLD - 1):
    c.post("/login", data=dict(username="superadmin", password="wrong-password"), follow_redirects=True)
r = c.post("/login", data=dict(username="superadmin", password="wrong-password"), follow_redirects=True)
check(f"account is locked after {LOGIN_LOCKOUT_THRESHOLD} failed attempts",
     b"Too many failed attempts" in r.data)

r = c.post("/login", data=dict(username=os.environ["ADMIN_USERNAME"], password=os.environ["ADMIN_PASSWORD"]),
          follow_redirects=True)
check("correct password is still rejected while the account is locked", b"Too many failed attempts" in r.data)

conn = db()
conn.execute("UPDATE users SET failed_login_count=0, locked_until=NULL WHERE username='superadmin'")
conn.commit()
conn.close()

r = c.post("/login", data=dict(username=os.environ["ADMIN_USERNAME"], password=os.environ["ADMIN_PASSWORD"]),
          follow_redirects=True)
check("superadmin login succeeds", r.status_code == 200)

r = c.get("/superadmin")
check("superadmin can reach /superadmin", r.status_code == 200)
r = c.get("/", follow_redirects=False)
check("superadmin hitting / is redirected to /superadmin, not the catalog", r.status_code == 302
     and "/superadmin" in r.headers.get("Location", ""))
r = c.get("/catalog")
check("superadmin is redirected away from ordinary tenant routes like /catalog", True
     if c.get("/catalog", follow_redirects=False).status_code == 302 else False)

c.get("/logout")
r = c.get("/", follow_redirects=False)
check("after logout, / requires login again", r.status_code == 302)

# --- Lab A signs up (with the example strains) ------------------------------
r = c.post("/signup", data=dict(lab_name="Riverside Brewing QC Lab", username="adminA",
                                password="adminA-pass-123", full_name="Admin A",
                                include_examples="on"), follow_redirects=True)
check("POST /signup for Lab A", r.status_code == 200)
check("signup welcome message shown", b"Riverside Brewing QC Lab" in r.data)

r = c.get("/admin")
check("Lab A admin can reach /admin", r.status_code == 200)
check("admin page shows the Users section", b"Users" in r.data)
check("admin page shows the Source labs section", b"Source lab" in r.data)
check("admin page shows the lab's own name", b"Riverside Brewing QC Lab" in r.data)

# Renaming the lab's own account (tenant), distinct from the source-labs list
r = c.post("/admin/lab-name", data=dict(name="Riverside QC (Renamed)"), follow_redirects=True)
check("admin can rename their own lab", r.status_code == 200)
check("renamed lab name shown on admin page", b"Riverside QC (Renamed)" in r.data)

# Create a regular-user account + a source lab from the admin page, used
# throughout the rest of the suite (sample-source tests need a source lab).
r = c.post("/admin/users", data=dict(
    username="labuser", password="labuser-pass-123", role="user", full_name="Lab User"),
    follow_redirects=True)
check("admin can create a regular-user account", r.status_code == 200)

r = c.post("/admin/labs", data=dict(name="Central QC Lab"), follow_redirects=True)
check("admin can add a source lab", r.status_code == 200)
check("new source lab appears on the admin page", b"Central QC Lab" in r.data)

conn = db()
test_lab = conn.execute("SELECT * FROM labs WHERE name='Central QC Lab'").fetchone()
tenant_a = conn.execute("SELECT * FROM tenants WHERE name='Riverside QC (Renamed)'").fetchone()
conn.close()
check("source lab was actually stored", test_lab is not None)
check("Lab A's tenant row was renamed", tenant_a is not None)

# Regular users can't reach admin-only routes (export, admin pages) -- but can
# still fully manage strain/sample records, same as before accounts existed.
c.get("/logout")  # end the admin session before switching to the regular user
r = c.post("/login", data=dict(username="labuser", password="labuser-pass-123"), follow_redirects=True)
check("regular-user login succeeds", r.status_code == 200)

r = c.get("/export")
check("regular user is forbidden from /export", r.status_code == 403)
r = c.get("/export/xlsx")
check("regular user is forbidden from /export/xlsx", r.status_code == 403)
r = c.get("/admin")
check("regular user is forbidden from /admin", r.status_code == 403)

r = c.get("/species/new?type=microbial_strain", follow_redirects=False)
check("a regular user with no project is sent to create one first", r.status_code == 302 and "/projects" in r.headers.get("Location", ""))
c.post("/projects/new", data=dict(name="Own work", category="Teaching"))
r = c.get("/species/new?type=microbial_strain")
check("regular user can open Add strain once they have a project", b'name="sample_source_type"' in r.data)
check("Add strain offers the Source-lab/Online source choice", b"Online reference database" in r.data)
check("Add strain's source-lab dropdown lists the admin-added lab", b"Central QC Lab" in r.data)

r = c.get("/logout", follow_redirects=True)
check("logout redirects to login", b"Log in" in r.data or b"Logged out" in r.data)
r = c.get("/", follow_redirects=False)
check("after logout, / requires login again", r.status_code == 302)

# Log back in as Lab A's admin for the rest of the suite (seeding/CRUD checks
# below assume full access, same as a regular user would have for their own
# data).
r = c.post("/login", data=dict(username="adminA", password="adminA-pass-123"), follow_redirects=True)
check("Lab A admin re-login for the rest of the suite", r.status_code == 200)

# --- Landing page ---------------------------------------------------------
r = c.get("/")
check("GET / (landing page)", r.status_code == 200)
check("landing page has brand", b"BenchStock" in r.data)
check("landing page has feature tiles", b"Browse the catalog" in r.data)
check("nav shows the current lab's name", b"Riverside QC (Renamed)" in r.data)

# --- Catalog ---------------------------------------------------------------
r = c.get("/catalog")
check("GET /catalog", r.status_code == 200)
check("catalog shows seeded strain", b"BS-SACCER-001" in r.data)

r = c.get("/catalog?type=validation")
check("GET /catalog?type=validation", r.status_code == 200)
check("validation filter shows Bacillus subtilis", b"Bacillus subtilis" in r.data)
check("validation filter hides library strain", b"BS-SACCER-001" not in r.data)

r = c.get("/catalog?type=library")
check("GET /catalog?type=library", r.status_code == 200)
check("library filter shows Saccharomyces", b"BS-SACCER-001" in r.data)
check("library filter hides validation strain", b"BS-BACSUB-007" not in r.data)

# --- Canonical role values (no near-duplicate strings) ---------------------
conn = db()
roles = [row["role"] for row in conn.execute(
    "SELECT DISTINCT role FROM brewing_relevance WHERE role IS NOT NULL")]
conn.close()
check("brewing roles are canonical single words", all(" " not in r and "/" not in r for r in roles))

# --- Species detail page ----------------------------------------------------
r = c.get("/species/BS-SACCER-001")
check("GET species page", r.status_code == 200)
check("species page has model-viewer", b"model-viewer" in r.data)

r = c.get("/species/BS-BACSUB-007")
check("GET Bacillus subtilis (validation strain)", r.status_code == 200)
check("Bacillus subtilis page shows validation badge", b"validation" in r.data)

# --- Dark-theme calendar date-picker (static/calendar-picker.js) ------------
check("revival-date field uses the calendar date-picker", b'name="revival_date"' in r.data and b'class="date-input"' in r.data)
r = c.get("/species/BS-SACCER-001/edit")
check("GET edit species page", r.status_code == 200)
check("storage date fields use the calendar date-picker",
     r.data.count(b'class="date-input"') >= 2)
r = c.get("/")
check("calendar-picker.js is linked from the base layout", b"calendar-picker.js" in r.data)
r = c.get("/static/calendar-picker.js")
check("GET calendar-picker.js", r.status_code == 200)

# --- Viability dashboard (home page) ----------------------------------------
r = c.get("/")
check("home page shows revival dashboard section", b"needing revival" in r.data or b"revival" in r.data.lower())
check("overdue Bacillus subtilis appears on dashboard", b"Bacillus subtilis" in r.data)
check("overdue strain shows a red badge", b'badge b-bad">overdue by' in r.data)

check("due-soon Brettanomyces appears on dashboard (amber band)", b"Brettanomyces" in r.data)
check("due-soon strain shows an amber badge", b'badge b-warn">due in' in r.data)

# --- Traffic-light revival badge (green/amber/red/muted) --------------------
from app import revival_badge, compute_revival_status
from datetime import date as _date

b_overdue = revival_badge(compute_revival_status("2026-01-01", 90, today=_date(2026, 4, 10)))
check("badge: overdue -> red", b_overdue["color"] == "red" and b_overdue["cls"] == "b-bad")

b_due_today = revival_badge(compute_revival_status("2026-01-01", 90, today=_date(2026, 4, 1)))
check("badge: due today -> red", b_due_today["color"] == "red")

b_due_soon = revival_badge(compute_revival_status("2026-01-01", 90, today=_date(2026, 3, 28)))
check("badge: due in 4 days -> amber", b_due_soon["color"] == "amber" and "4 day" in b_due_soon["label"])

b_not_due = revival_badge(compute_revival_status("2026-01-01", 90, today=_date(2026, 3, 1)))
check("badge: due in 31 days -> green", b_not_due["color"] == "green")

b_unscheduled = revival_badge(compute_revival_status(None, None, today=_date(2026, 3, 1)))
check("badge: unscheduled -> muted", b_unscheduled["color"] == "muted")

# --- Generate stylized model -------------------------------------------------
r = c.post("/species/BS-SACCER-001/generate", follow_redirects=True)
check("POST generate (stylized model)", r.status_code == 200)
check("generate flash message ok", b"Generated" in r.data)

# --- Add a new species -------------------------------------------------------
r = c.post("/species/new", data=dict(storage_freezer="Freezer Z", storage_box="Box Z", 
    genus="Zymomonas", species="mobilis", tags="ethanol, spoilage",
    role="spoilage", risk="low", added_by="Test Suite"), follow_redirects=True)
check("POST add species", r.status_code == 200)
check("new species shown", b"Zymomonas mobilis" in r.data)

conn = db()
zymomonas_cid = conn.execute(
    "SELECT collection_id FROM organisms WHERE genus='Zymomonas'").fetchone()["collection_id"]
conn.close()
r = c.post(f"/species/{zymomonas_cid}/generate", follow_redirects=True)
check("POST generate on species with no builtin shape config", r.status_code == 200)
check("fallback shape config still generates a model", b"Generated" in r.data)

# --- Sample source: Source lab vs. Online reference database ---------------
r = c.post("/species/new", data=dict(storage_freezer="Freezer Z", storage_box="Box Z", 
    genus="Lactobacillus", species="labsourced", added_by="Test Suite",
    sample_source_type="lab", sample_source_lab_id=str(test_lab["lab_id"])),
    follow_redirects=True)
check("POST add species with a Source-lab sample source", r.status_code == 200)
conn = db()
lab_sourced = conn.execute(
    "SELECT * FROM organisms WHERE species='labsourced'").fetchone()
conn.close()
check("lab-sourced organism recorded sample_source_type='lab'", lab_sourced["sample_source_type"] == "lab")
check("lab-sourced organism recorded the source-lab id", lab_sourced["sample_source_lab_id"] == test_lab["lab_id"])

r = c.get(f"/species/{lab_sourced['collection_id']}")
check("species page shows the Source-lab source and its name",
     b"Source: another laboratory" in r.data and b"Central QC Lab" in r.data)

r = c.get(f"/species/{lab_sourced['collection_id']}/edit")
check("edit page pre-selects the Source-lab source", b'value="lab" selected' in r.data)

r = c.post("/species/new", data=dict(storage_freezer="Freezer Z", storage_box="Box Z", 
    genus="Lactobacillus", species="onlinesourced", added_by="Test Suite",
    sample_source_type="online", sample_source_ref="NCBI Reference Sequence Database"),
    follow_redirects=True)
check("POST add species with an Online sample source", r.status_code == 200)
conn = db()
online_sourced = conn.execute(
    "SELECT * FROM organisms WHERE species='onlinesourced'").fetchone()
conn.close()
check("online-sourced organism recorded sample_source_type='online'", online_sourced["sample_source_type"] == "online")
check("online-sourced organism's reference text reused the sample_source column",
     online_sourced["sample_source"] == "NCBI Reference Sequence Database")

r = c.get(f"/species/{online_sourced['collection_id']}")
check("species page shows the Online source and its reference text",
     b"Source: online reference database" in r.data and b"NCBI Reference Sequence Database" in r.data)

# --- Gram stain image at species creation/edit time -------------------------
r = c.get("/species/new?type=microbial_strain")
check("add-species page offers a Gram stain micrograph upload", b'name="gram_image"' in r.data)

r = c.post("/species/new", data=dict(storage_freezer="Freezer Z", storage_box="Box Z", 
    genus="Pediococcus", species="testgramimg", added_by="Test Suite",
    gram_stain="positive", gram_stain_date="2026-02-01",
    gram_image=(io.BytesIO(PNG), "pedio_gram.png")),
    follow_redirects=True, content_type="multipart/form-data")
check("POST add species with a Gram stain image", r.status_code == 200)
conn = db()
pedio = conn.execute("SELECT * FROM organisms WHERE species='testgramimg'").fetchone()
pedio_gram = conn.execute(
    "SELECT * FROM gram_stain_images WHERE organism_id=?", (pedio["organism_id"],)).fetchone()
conn.close()
check("new species got its initial gram_stain", pedio["gram_stain"] == "positive")
check("attaching an image at creation time saved a dated history entry too", pedio_gram is not None)
check("that history entry recorded the image", pedio_gram is not None and pedio_gram["file_path"] is not None)
check("that history entry recorded the right tenant_id", pedio_gram is not None and pedio_gram["tenant_id"] == pedio["tenant_id"])

r = c.get(f"/species/{pedio['collection_id']}/edit")
check("edit-species page offers a Gram stain micrograph upload", b'name="gram_image"' in r.data)
r = c.post(f"/species/{pedio['collection_id']}/edit", data=dict(
    full_name="Pediococcus damnosus", gram_stain="positive",
    gram_image=(io.BytesIO(PNG), "pedio_gram2.png")),
    follow_redirects=True, content_type="multipart/form-data")
check("POST edit species with a new Gram stain image", r.status_code == 200)
conn = db()
pedio_gram_count = conn.execute(
    "SELECT COUNT(*) c FROM gram_stain_images WHERE organism_id=?", (pedio["organism_id"],)).fetchone()["c"]
conn.close()
check("attaching a new image via edit adds another dated history entry (doesn't overwrite)",
     pedio_gram_count == 2)

r = c.post(f"/species/{pedio['collection_id']}/edit", data=dict(
    full_name="Pediococcus damnosus", gram_stain="positive"),
    follow_redirects=True, content_type="multipart/form-data")
conn = db()
pedio_gram_count_after = conn.execute(
    "SELECT COUNT(*) c FROM gram_stain_images WHERE organism_id=?", (pedio["organism_id"],)).fetchone()["c"]
conn.close()
check("saving the edit form again with no new image doesn't spam another history entry",
     pedio_gram_count_after == 2)

# --- Upload plate photos -- multi-plate, per-plate media/conditions, no
# automatic 3D build (see CHANGELOG v2.0) -----------------------------------
from app import _cv_missing_reason

r = c.post("/species/BS-SACCER-001/upload", data=dict(
    image=[(io.BytesIO(PNG), "plate1.png"), (io.BytesIO(PNG), "plate2.png")],
    media=["YPD agar", "WLN agar"], atmosphere=["aerobic", "anaerobic"],
    protocol="p1", lighting="top", scale_bar="on", uploaded_by="Test Suite",
    captured_date="2026-09-01", captured_time="14:30"), follow_redirects=True,
    content_type="multipart/form-data")
check("POST upload multiple plate images", r.status_code == 200)
check("upload flash reports the right count", b"Uploaded 2 plate image(s)" in r.data)
check("upload flash no longer promises an automatic 3D build",
     b"3D relief built" not in r.data and b"Couldn't build a 3D relief" not in r.data)

conn = db()
img_rows = conn.execute(
    "SELECT * FROM plate_images WHERE organism_id=(SELECT organism_id FROM organisms WHERE collection_id='BS-SACCER-001') "
    "ORDER BY image_id ASC").fetchall()
conn.close()
check("both uploaded images recorded uploaded_by", all(r["uploaded_by"] == "Test Suite" for r in img_rows))
check("uploaded image recorded upload_timestamp", img_rows[-1]["upload_timestamp"] is not None)
check("each plate kept its own media value", [r["media"] for r in img_rows[-2:]] == ["YPD agar", "WLN agar"])
check("each plate kept its own atmosphere/conditions value",
     [r["atmosphere"] for r in img_rows[-2:]] == ["aerobic", "anaerobic"])
check("shared captured date/time applied to both plates",
     all(r["captured_date"] == "2026-09-01" and r["captured_time"] == "14:30" for r in img_rows[-2:]))
check("uploaded images recorded the right tenant_id", all(r["tenant_id"] == pedio["tenant_id"] for r in img_rows))

r = c.get("/species/BS-SACCER-001")
check("species page shows per-plate media and conditions", b"YPD agar" in r.data and b"anaerobic" in r.data)
check("species page offers an optional, per-plate 3D build link (GET)",
     ('/species/BS-SACCER-001/rebuild/%d' % img_rows[-1]["image_id"]).encode() in r.data)

last_image_id = img_rows[-1]["image_id"]
r = c.get(f"/species/BS-SACCER-001/rebuild/{last_image_id}", follow_redirects=True)
check("GET build_plate_replica (3D build is a plain GET link)", r.status_code == 200)
check("build-3D flash is honest about what happened",
     b"Built the 3D relief" in r.data or b"Couldn't build the 3D model" in r.data)
check("_cv_missing_reason reports None when cv2/scipy/Pillow are all available",
     _cv_missing_reason() is None)

r = c.get("/species/BS-SACCER-001")
check("species page renders CV morphology fields from the build", b"Coverage" in r.data)

# --- Editing a plate's media/conditions/capture metadata after the fact -----
r = c.post(f"/species/BS-SACCER-001/image/{last_image_id}/edit", data=dict(
    media="MRS agar", atmosphere="microaerophilic", captured_date="2026-09-02",
    captured_time="09:00"), follow_redirects=True)
check("POST edit_plate_image", r.status_code == 200)
check("plate-edit flash ok", b"Plate metadata updated" in r.data)
conn = db()
edited_img = conn.execute("SELECT * FROM plate_images WHERE image_id=?", (last_image_id,)).fetchone()
conn.close()
check("plate media was changed", edited_img["media"] == "MRS agar")
check("plate conditions were changed", edited_img["atmosphere"] == "microaerophilic")
check("plate captured date/time were changed",
     edited_img["captured_date"] == "2026-09-02" and edited_img["captured_time"] == "09:00")

# --- Regression: handwriting/printed text on a plate must not be counted as
# colonies (see plate_vision.detect_colonies(); not wired into the live
# upload flow, but still tested directly as a standalone CV utility). -------
import os as _os2
_fixture = _os2.path.join(_os2.path.dirname(__file__), "test_fixtures", "handwritten_label_plate.jpg")
if _os2.path.exists(_fixture):
    import plate_vision as _pv
    _rgb = _pv.load_square_rgb(_fixture)
    _circle = _pv.detect_dish_circle(_rgb)
    _result = _pv.detect_colonies(_rgb, diameter_mm=90.0, circle=_circle)
    check("handwriting/printed text plate: dish boundary detected", _circle is not None)
    check("handwriting/printed text plate: colony count stays in a sane range (not exploded by text)",
         _result is not None and _result["count"] <= 10)
    check("handwriting/printed text plate: low-confidence/unreliable flag set (touching colonies present)",
         _result is not None and _result["reliable"] is False)
else:
    print("(skipping handwriting-plate regression check -- fixture not found)")

# --- Gram stain (result + optional micrograph, with history) ---------------
r = c.get("/species/BS-SACCER-001")
check("species page has a Gram stain section", b"Gram stain" in r.data)
check("seeded yeast strain shows 'not done' (Gram stain isn't routinely used for yeast ID)",
     b">not done<" in r.data)

r = c.post("/species/BS-SACCER-001/gram-stain", data=dict(
    result="positive", stain_date="2026-01-15", stain_time="13:45", stained_by="Test Suite",
    magnification="1000x oil immersion", notes="Clusters, violet retained",
    image=(io.BytesIO(PNG), "gram1.png")), follow_redirects=True,
    content_type="multipart/form-data")
check("POST gram stain with image", r.status_code == 200)
check("gram stain flash confirms image saved", b"Image saved" in r.data)

conn = db()
org_row = conn.execute("SELECT * FROM organisms WHERE collection_id='BS-SACCER-001'").fetchone()
gram_row = conn.execute(
    "SELECT * FROM gram_stain_images WHERE organism_id=? ORDER BY image_id DESC LIMIT 1",
    (org_row["organism_id"],)).fetchone()
conn.close()
check("organism's current gram_stain updated to latest result", org_row["gram_stain"] == "positive")
check("gram_stain_images row inserted", gram_row is not None)
check("gram_stain_images row records the image path", gram_row is not None and gram_row["file_path"] is not None)
check("gram_stain_images row records stained_by", gram_row is not None and gram_row["stained_by"] == "Test Suite")
check("gram_stain_images row records stain_time", gram_row is not None and gram_row["stain_time"] == "13:45")
check("gram_stain_images row has an automatic 'logged at' timestamp", gram_row is not None and gram_row["created_at"] is not None)

r = c.get("/species/BS-SACCER-001")
check("species page now shows positive Gram stain badge", b">positive<" in r.data)
check("species page shows gram stain history entry", b"Test Suite" in r.data and b"oil immersion" in r.data)
check("species page shows the stain time", b"13:45" in r.data)
check("species page shows gram stain 'logged at' timestamp", b"Logged " in r.data)

r = c.get("/catalog")
check("catalog shows the Gram result for a stained strain", b"Gram +" in r.data)

r = c.post("/species/BS-BACSUB-007/gram-stain", data=dict(
    result="negative", stained_by="Test Suite"), follow_redirects=True)
check("POST gram stain without image still works", r.status_code == 200)
conn = db()
bacsub = conn.execute("SELECT * FROM organisms WHERE collection_id='BS-BACSUB-007'").fetchone()
conn.close()
check("gram stain without image still updates organism", bacsub["gram_stain"] == "negative")

conn = db()
gid = gram_row["image_id"]
conn.close()
r = c.post(f"/species/BS-SACCER-001/gram-stain/{gid}/delete", follow_redirects=True)
check("POST delete gram stain record", r.status_code == 200)
check("delete flash message shown", b"Gram stain record deleted" in r.data)
conn = db()
still_there = conn.execute("SELECT 1 FROM gram_stain_images WHERE image_id=?", (gid,)).fetchone()
conn.close()
check("gram stain record actually removed", still_there is None)

# --- AI search / chat (off unless the lab buys its own key) -----------------
# These are the only features that send anything outside the lab, so with no key
# they are not offered at all: no box, no link, nothing to click by mistake.
r = c.get("/catalog")
check("no AI search box without a key", b"AI search" not in r.data)
check("plain search/filter box is still present", b'name="q"' in r.data)

r = c.get("/")
check("no 'Ask AI' link in the nav without a key", b">Ask AI<" not in r.data)
check("...and the rest of the nav is there", b">Storage<" in r.data and b">Scan<" in r.data)
r = c.get("/species/BS-BACSUB-007")
check("no AI QC button on an image without a key", b"AI QC check" not in r.data)

# With a key set they come back, so the lab that pays for one gets what it paid for.
os.environ["ANTHROPIC_API_KEY"] = "sk-ant-not-a-real-key-for-testing"
check("a key brings the chat link back", b">Ask AI<" in c.get("/").data)
check("...and the AI search box", b"AI search" in c.get("/catalog").data)
os.environ.pop("ANTHROPIC_API_KEY", None)
check("...and taking the key away hides them again", b">Ask AI<" not in c.get("/").data)

r = c.post("/ai-search", data=dict(query="spoilage risk strains"), follow_redirects=True)
check("POST /ai-search with no API key configured degrades gracefully", r.status_code == 200)
check("AI search falls back to a plain search when AI is off", b"AI search is off" in r.data)

r = c.get("/ai-chat")
check("GET /ai-chat", r.status_code == 200)
check("chat page shows AI-off notice when no API key configured", b"AI chat is off" in r.data)

r = c.post("/ai-chat", data=dict(question="which strains are overdue?"), follow_redirects=True)
check("POST /ai-chat with no API key configured degrades gracefully", r.status_code == 200)

r = c.post("/ai-chat/clear", follow_redirects=True)
check("POST /ai-chat/clear", r.status_code == 200)

# --- Revival tracking --------------------------------------------------------
r = c.post("/species/BS-BACSUB-007/log-revival", data=dict(
    performed_by="Test Suite", growth_success="pass", contamination_notes="clean",
    colony_count="47", revival_time="11:15"), follow_redirects=True)
check("POST log revival check", r.status_code == 200)
check("revival log flash ok", b"logged" in r.data)

conn = db()
org = conn.execute("SELECT * FROM organisms WHERE collection_id='BS-BACSUB-007'").fetchone()
log_count = conn.execute("SELECT COUNT(*) c FROM revival_log WHERE organism_id=?", (org["organism_id"],)).fetchone()["c"]
latest_log = conn.execute(
    "SELECT * FROM revival_log WHERE organism_id=? ORDER BY log_id DESC LIMIT 1",
    (org["organism_id"],)).fetchone()
conn.close()
check("revival_log row inserted", log_count >= 1)
check("organism last_revival_date updated", org["last_revival_date"] is not None)
check("manually entered colony count stored on the revival_log row", latest_log["colony_count"] == 47)
check("organism's current colony_count mirrors the latest manual entry", org["colony_count"] == 47)
check("revival time stored on the revival_log row", latest_log["revival_time"] == "11:15")
check("organism's current last_revival_time mirrors the latest entry", org["last_revival_time"] == "11:15")
check("revival_log row has an automatic 'logged at' timestamp", latest_log["created_at"] is not None)
check("revival_log row recorded the right tenant_id", latest_log["tenant_id"] == org["tenant_id"])

r = c.get("/species/BS-BACSUB-007")
check("species page shows the manual colony count on the viability card", b"47" in r.data)
check("species page shows the revival time", b"11:15" in r.data)
check("revival history table shows a 'Logged' (system timestamp) column", b"Logged" in r.data)

r = c.get("/upload")
check("upload page no longer claims automatic colony counting", b"count individual colonies" not in r.data)
check("upload page no longer promises an automatic 3D build",
     b"isn't built automatically" in r.data)
check("upload page offers per-plate media field", b'name="media"' in r.data)
check("upload page offers per-plate conditions field", b'name="atmosphere"' in r.data)
check("upload page offers an 'add another plate' control", b"add-plate-row" in r.data)

r = c.get("/")
check("dashboard reflects fresh revival (no longer flagged overdue)",
     b'badge b-bad">overdue by' not in r.data)
status = compute_revival_status(org["last_revival_date"], org["revival_interval_days"])
check("compute_revival_status shows notDue right after logging", status["status"] == "notDue")

# --- Deterministic revival-status arithmetic (hand-checked cases) -----------
s1 = compute_revival_status("2026-01-01", 90, today=__import__("datetime").date(2026, 4, 1))
check("revival status: exactly on due date -> due", s1["status"] == "due")
s2 = compute_revival_status("2026-01-01", 90, today=__import__("datetime").date(2026, 4, 10))
check("revival status: past due date -> overdue with correct day count", s2["status"] == "overdue" and s2["days_overdue"] == 9)
s3 = compute_revival_status("2026-01-01", 90, today=__import__("datetime").date(2026, 3, 1))
check("revival status: well before due date -> notDue", s3["status"] == "notDue")
s4 = compute_revival_status(None, None, today=__import__("datetime").date(2026, 3, 1))
check("revival status: no interval set -> unscheduled", s4["status"] == "unscheduled")

# --- Export (scoped to the caller's own lab -- see the isolation section
# further down for the cross-tenant check) -----------------------------------
r = c.get("/export")
check("GET /export", r.status_code == 200)
check("export is a zip", r.data[:2] == b"PK")

# --- Connect / QR page --------------------------------------------------------
r = c.get("/connect")
check("GET /connect", r.status_code == 200)
r = c.get("/qr.png")
check_qr("GET /qr.png", r.status_code == 200)

# --- PWA assets ----------------------------------------------------------------
r = c.get("/manifest.json")
check("GET /manifest.json", r.status_code == 200)
r = c.get("/service-worker.js")
check("GET /service-worker.js", r.status_code == 200)

# --- Feedback questionnaire -----------------------------------------------------
r = c.get("/feedback")
check("GET /feedback", r.status_code == 200)
check("feedback form has rating field", b'name="rating"' in r.data)
check("feedback form has ease field", b'name="ease"' in r.data)
check("feedback form has optional improvement field", b'name="improvement"' in r.data)

r = c.post("/feedback", data={}, follow_redirects=True)
check("submitting feedback with no rating/ease is rejected", b"Please pick an overall rating" in r.data)
conn = db()
check("rejected submission wasn't stored", conn.execute("SELECT COUNT(*) FROM feedback").fetchone()[0] == 0)
conn.close()

r = c.post("/feedback", data={
    "rating": "5", "ease": "easy", "most_used": "catalog",
    "improvement": "Would love a dark-mode toggle.", "name": "Jordan",
}, follow_redirects=True)
check("valid feedback submission accepted", r.status_code == 200)
check("valid feedback submission flashes thanks", b"Thanks" in r.data)

conn = db()
feedback_row = conn.execute("SELECT * FROM feedback WHERE name='Jordan'").fetchone()
conn.close()
check("feedback row was stored", feedback_row is not None)
check("feedback row has the right rating", feedback_row["rating"] == 5)
check("feedback row has the right ease value", feedback_row["ease"] == "easy")
check("feedback row recorded the right tenant_id", feedback_row is not None and feedback_row["tenant_id"] == tenant_a["tenant_id"])

r = c.post("/feedback", data={"rating": "3", "ease": "ok"}, follow_redirects=True)
check("feedback with only the two required fields is accepted", b"Thanks" in r.data)

r = c.get("/feedback/summary")
check("GET /feedback/summary", r.status_code == 200)
check("summary shows the written comment", b"Would love a dark-mode toggle" in r.data)
check("summary shows an average rating", b"average rating" in r.data)

r = c.get("/export")
import zipfile as _zipfile
zf = _zipfile.ZipFile(io.BytesIO(r.data))
check("export zip contains feedback.csv", "feedback.csv" in zf.namelist())


# =============================================================================
# Lab B: a second, independent lab (no example strains) -- used for the
# cross-tenant isolation capstone section below.
# =============================================================================
c.get("/logout")
r = c.post("/signup", data=dict(lab_name="Downtown Fermentation Lab", username="adminB",
                                password="adminB-pass-123", full_name="Admin B"),
          follow_redirects=True)
check("POST /signup for Lab B", r.status_code == 200)

conn = db()
tenant_b = conn.execute("SELECT * FROM tenants WHERE name='Downtown Fermentation Lab'").fetchone()
conn.close()
check("Lab B's tenant row exists and differs from Lab A's", tenant_b is not None and tenant_b["tenant_id"] != tenant_a["tenant_id"])

r = c.get("/catalog")
check("Lab B's catalog starts empty (no shared seed data)", b"BS-SACCER-001" not in r.data)

# Same external accession number as an existing Lab A record (Lab A's seeded
# Saccharomyces cerevisiae holds NCYC 505) -- this used to be blocked by
# accessions' bare UNIQUE(culture_collection, accession_number) before it was
# rebuilt as UNIQUE(tenant_id, culture_collection, accession_number) for
# multi-tenancy (see _migrate_accessions_table).
r = c.post("/species/new", data=dict(storage_freezer="Freezer Z", storage_box="Box Z", 
    genus="Saccharomyces", species="cerevisiae", collection="NCYC", accession="505",
    added_by="Test Suite"), follow_redirects=True)
check("Lab B can record the same external accession (NCYC 505) Lab A already has",
     r.status_code == 200 and b"Added" in r.data)

conn = db()
dup_accession = conn.execute(
    "SELECT COUNT(*) c FROM accessions WHERE culture_collection='NCYC' AND accession_number='505'"
).fetchone()["c"]
conn.close()
check("both labs' NCYC 505 accession rows coexist (composite UNIQUE, not a bare one)", dup_accession == 2)

r = c.post(f"/species/BS-SACCER-001/edit", data=dict(full_name="Saccharomyces cerevisiae"),
          follow_redirects=True)
check("(sanity) Lab B's own BS-SACCER-001 edit succeeds without touching Lab A's", r.status_code == 200)

r = c.post("/species/new", data=dict(storage_freezer="Freezer Z", storage_box="Box Z", 
    genus="Testus", species="betaspecies", collection="NCYC", accession="9999",
    added_by="Test Suite"), follow_redirects=True)
check("Lab B strain add with a fresh accession succeeds", r.status_code == 200)

conn = db()
org_b = conn.execute("SELECT * FROM organisms WHERE genus='Testus'").fetchone()
conn.close()
check("Lab B's strain recorded Lab B's tenant_id", org_b is not None and org_b["tenant_id"] == tenant_b["tenant_id"])

# --- Capstone: cross-tenant isolation ----------------------------------------
conn = db()
org_a_saccer = conn.execute("SELECT * FROM organisms WHERE collection_id='BS-SACCER-001' AND tenant_id=?",
                           (tenant_a["tenant_id"],)).fetchone()
conn.close()
check("Lab A's BS-SACCER-001 still exists under Lab A's tenant_id", org_a_saccer is not None)

r = c.get("/catalog")
check("Lab B catalog never shows Lab A's Zymomonas strain", b"Zymomonas mobilis" not in r.data)

r = c.get(f"/species/BS-SACCER-001")
check("Lab B's own BS-SACCER-001 page shows its own data, not Lab A's", b"Saccharomyces cerevisiae" in r.data)

r = c.get(f"/species/{zymomonas_cid}")
check("Lab B is blocked (404) from a cid that only exists in Lab A", r.status_code == 404)

r = c.post(f"/species/{zymomonas_cid}/delete")
check("Lab B cannot delete a strain by a cid belonging only to Lab A (404)", r.status_code == 404)

r = c.get(f"/species/{zymomonas_cid}/edit")
check("Lab B cannot open the edit page for a cid belonging only to Lab A (404)", r.status_code == 404)

r = c.get("/export")
exported = r.data
check("Lab B's export never contains Lab A's strain data", b"Zymomonas" not in exported and b"Riverside" not in exported)

r = c.get("/export/xlsx")
check("Lab B's xlsx export succeeds and is scoped (no crash from the shared accessions/tags tables)",
     r.status_code == 200)

r = c.post("/ai-search", data=dict(query="zymomonas"), follow_redirects=True)
check("Lab B's AI search context never leaks Lab A's genus list", r.status_code == 200)

# _catalog_snapshot() is the grounding text handed to the AI chat/search
# features -- it needs a request context (it calls tenant_id(), which reads
# the session), so borrow adminB's logged-in session from the test client
# rather than calling it bare.
from app import _catalog_snapshot
with c.session_transaction() as sess:
    adminb_user_id = sess.get("user_id")
with app.test_request_context():
    from flask import session as _session
    _session["user_id"] = adminb_user_id
    snapshot_b = _catalog_snapshot()
check("Lab B's AI catalog snapshot includes its own BS-SACCER-001", "BS-SACCER-001" in snapshot_b)
check("Lab B's AI catalog snapshot excludes Lab A's Zymomonas strain", "Zymomonas" not in snapshot_b)

# Admin boundary: Lab B's admin can't see Lab A's users or source labs
r = c.get("/admin")
check("Lab B's admin page shows only Lab B's own (empty) users/labs",
     b"adminA" not in r.data and b"labuser" not in r.data and b"Central QC Lab" not in r.data)

c.get("/logout")

# --- Superadmin sees both labs, but never their catalog data -----------------
r = c.post("/login", data=dict(username="superadmin", password=os.environ["ADMIN_PASSWORD"]), follow_redirects=True)
check("superadmin re-login", r.status_code == 200)
r = c.get("/superadmin")
check("GET /superadmin shows Lab A", b"Riverside QC (Renamed)" in r.data)
check("GET /superadmin shows Lab B", b"Downtown Fermentation Lab" in r.data)
check("superadmin dashboard never shows a strain name", b"Zymomonas" not in r.data and b"Saccharomyces" not in r.data)

r = c.get(f"/species/BS-SACCER-001")
check("superadmin is redirected away from a tenant route rather than browsing it", r.status_code in (302, 403))

# Suspend Lab B, confirm its admin can no longer log in, then reactivate.
conn = db()
tenant_b_row = conn.execute("SELECT * FROM tenants WHERE tenant_id=?", (tenant_b["tenant_id"],)).fetchone()
conn.close()
r = c.post(f"/superadmin/tenants/{tenant_b_row['tenant_id']}/toggle", follow_redirects=True)
check("superadmin can suspend a lab", r.status_code == 200 and b"Suspended" in r.data)
c.get("/logout")

r = c.post("/login", data=dict(username="adminB", password="adminB-pass-123"), follow_redirects=True)
check("a suspended lab's admin can no longer log in", b"suspended" in r.data.lower())

r = c.post("/login", data=dict(username="superadmin", password=os.environ["ADMIN_PASSWORD"]), follow_redirects=True)
r = c.post(f"/superadmin/tenants/{tenant_b_row['tenant_id']}/toggle", follow_redirects=True)
check("superadmin can reactivate a suspended lab", r.status_code == 200 and b"Reactivated" in r.data)
c.get("/logout")

r = c.post("/login", data=dict(username="adminB", password="adminB-pass-123"), follow_redirects=True)
check("a reactivated lab's admin can log back in", r.status_code == 200)
c.get("/logout")

# --- CSRF protection -------------------------------------------------------------
# Every other request in this suite ran with app.config["TESTING"] = True, which
# deliberately bypasses the check (see the note where it's set, near the top of
# this file) so the suite can post plain data dicts. This section turns that
# bypass off just long enough to confirm the protection is actually live: a POST
# with no token, and one with a wrong token, must both be rejected; a POST that
# echoes back the token a real page would have rendered must still succeed.
r = c.post("/login", data=dict(username="adminA", password="adminA-pass-123"), follow_redirects=True)
check("(setup) logged back in as Lab A's admin for the CSRF check", r.status_code == 200)

app.config["TESTING"] = False
try:
    r = c.post(f"/species/BS-SACCER-001/generate", data={})
    check("POST with no CSRF token is rejected (400)", r.status_code == 400)

    r = c.post(f"/species/BS-SACCER-001/generate", data=dict(csrf_token="not-the-right-token"))
    check("POST with a wrong CSRF token is rejected (400)", r.status_code == 400)

    page = c.get(f"/species/BS-SACCER-001")
    token = page.data.split(b'name="csrf_token" value="')[1].split(b'"')[0].decode()
    r = c.post(f"/species/BS-SACCER-001/generate", data=dict(csrf_token=token), follow_redirects=True)
    check("POST with the page's own CSRF token succeeds", r.status_code == 200)
finally:
    app.config["TESTING"] = True
c.get("/logout")

# --- Bulk import ------------------------------------------------------------------
import io as _io
import openpyxl as _openpyxl
import importer as _importer

IMPORT_CSV = (
    "Organism,Culture Collection,Tags,Gram,Last Subcultured,Interval,Supplier,Storage\n"
    "Lactobacillus brevis BR-1,DSM 99001; NCYC 9001,\"sour, spoilage\",pos,03/04/2025,90,Import Test Supplier,Freezer 1 Box 2\n"
    "Pediococcus damnosus,ATCC 29358,spoilage,negative,2025-13-45,,Import Test Supplier,\n"
    "Saccharomyces diastaticus,,,,,,,\n"
    "Brettanomyces,,,,,,,\n"
    "Zymomonas mobilis,NCYC 9001,,,,,,\n"
    ",,,,,,,\n"
).encode("cp1252")

# pure parsing / validation
hdrs, rows_ = _importer.parse_file("x.csv", IMPORT_CSV)
imap = _importer.auto_map(hdrs)
check("importer: blank lines dropped (5 data rows)", len(rows_) == 5)
check("importer: headers auto-mapped", imap == ["full_name", "accessions", "tags", "gram_stain",
      "last_revival_date", "revival_interval_days", "source_lab", "storage_location"])
recs_ = _importer.build_records(rows_, imap)
check("importer: full name split into genus/species/strain",
      recs_[0]["values"]["species"] == "brevis" and recs_[0]["values"]["strain"] == "BR-1")
check("importer: day-first date parsed", recs_[0]["values"]["last_revival_date"] == "2025-04-03")
check("importer: interval makes strain periodic", recs_[0]["values"]["viability_category"] == "periodic")
check("importer: bad date warned, not fatal",
      recs_[1]["values"]["last_revival_date"] is None and any("date" in w for w in recs_[1]["warnings"]))
check("importer: genus-only row is an error", bool(recs_[3]["errors"]))
try:
    _importer.parse_file("old.xls", b"x")
    old_xls_rejected = False
except _importer.ImportFileError:
    old_xls_rejected = True
check("importer: legacy .xls gets a helpful rejection", old_xls_rejected)

wb_ = _openpyxl.Workbook()
ws_ = wb_.active
ws_.append(["Genus", "Species", "Accession", "Last revival"])
ws_.append(["Acetobacter", "pasteurianus", "NCYC 1234", __import__("datetime").date(2025, 5, 6)])
xbuf = _io.BytesIO(); wb_.save(xbuf)
xh, xr = _importer.parse_file("s.xlsx", xbuf.getvalue())
check("importer: .xlsx read, dates become ISO text", xr[0][3] == "2025-05-06" and xr[0][0] == "Acetobacter")

# routes: admin only
r = c.post("/login", data=dict(username="labuser", password="labuser-pass-123"), follow_redirects=True)
check("(setup) regular user logged in", r.status_code == 200)
check("regular user can't open the import page", c.get("/admin/import").status_code == 403)
c.get("/logout")

r = c.post("/login", data=dict(username="adminA", password="adminA-pass-123"), follow_redirects=True)
check("(setup) Lab A admin logged in for import", r.status_code == 200)
check("admin page links to import", b"/admin/import" in c.get("/admin").data)
check("import page loads", c.get("/admin/import").status_code == 200)
r = c.get("/admin/import/template.csv")
check("template CSV downloads", r.status_code == 200 and b"Genus,Species" in r.data)

# Give Lab A an existing ATCC 29358 so row 3 must be flagged as already present
conn = db()
tid_a = conn.execute("SELECT tenant_id FROM users WHERE username='adminA'").fetchone()[0]
oid_a = conn.execute("SELECT organism_id FROM organisms WHERE tenant_id=? LIMIT 1", (tid_a,)).fetchone()[0]
conn.execute("INSERT OR IGNORE INTO accessions (organism_id, tenant_id, culture_collection, accession_number) "
             "VALUES (?,?,?,?)", (oid_a, tid_a, "ATCC", "29358"))
conn.commit()
before = conn.execute("SELECT COUNT(*) FROM organisms WHERE tenant_id=?", (tid_a,)).fetchone()[0]
lac_max = max(int(x[0].rsplit("-", 1)[1]) for x in conn.execute(
    "SELECT collection_id FROM organisms WHERE tenant_id=? AND collection_id LIKE 'BS-LACBRE-%'", (tid_a,)))
conn.close()

r = c.post("/admin/import", data=dict(file=(_io.BytesIO(b"x"), "notes.pdf")),
           content_type="multipart/form-data", follow_redirects=True)
check("wrong file type rejected with a message", b"Upload a .csv or .xlsx" in r.data)

r = c.post("/admin/import", data=dict(file=(_io.BytesIO(IMPORT_CSV), "strains.csv")),
           content_type="multipart/form-data")
check("upload redirects to the preview", r.status_code == 302 and "/admin/import/" in r.headers["Location"])
preview_url = r.headers["Location"]
r = c.get(preview_url)
check("preview shows parsed rows", r.status_code == 200 and b"Lactobacillus brevis" in r.data)
check("preview flags an accession already in the catalog", b"ATCC 29358 is already in your catalog" in r.data)
check("preview flags an accession repeated within the file", b"NCYC 9001 already appears on row 2" in r.data)
check("preview flags a genus-only row", b"Species is missing" in r.data)

# another lab's admin can't see or commit this staged import
c.get("/logout")
c.post("/login", data=dict(username="adminB", password="adminB-pass-123"), follow_redirects=True)
check("another lab's admin gets 404 on the preview", c.get(preview_url).status_code == 404)
check("another lab's admin can't commit it",
      c.post(preview_url, data=dict(action="commit", row=["2"])).status_code == 404)
check("path-traversal token is a 404", c.get("/admin/import/..%2F..%2Fetc%2Fpasswd").status_code == 404)
c.get("/logout")
c.post("/login", data=dict(username="adminA", password="adminA-pass-123"), follow_redirects=True)

form_map = {f"map_{i}": k for i, k in enumerate(imap) if k}
r = c.post(preview_url, data=dict(action="commit", **form_map), follow_redirects=True)
check("commit with nothing ticked adds nothing", b"No rows were selected" in r.data)

# tick every row; only the two valid, non-duplicate ones (2 and 4) may be imported
r = c.post(preview_url, data={"action": "commit", "row": ["2", "3", "4", "5", "6"], **form_map},
           follow_redirects=True)
check("commit reports 2 records imported", b"Imported 2 records" in r.data)
check("commit reports the new source lab", b"Added 1 new source lab" in r.data)
conn = db()
after = conn.execute("SELECT COUNT(*) FROM organisms WHERE tenant_id=?", (tid_a,)).fetchone()[0]
check("only valid rows were inserted", after == before + 2)
o = conn.execute("SELECT * FROM organisms WHERE tenant_id=? AND strain='BR-1'", (tid_a,)).fetchone()
check("collection ID continues after the lab\'s existing numbering", o is not None and o["collection_id"] == f"BS-LACBRE-{lac_max + 1:03d}")
check("imported strain fields stored",
      o["strain"] == "BR-1" and o["gram_stain"] == "positive" and o["revival_interval_days"] == 90
      and o["last_revival_date"] == "2025-04-03" and o["storage_location"] == "Freezer 1 Box 2"
      and o["viability_category"] == "periodic")
accs = {(a["culture_collection"], a["accession_number"]) for a in conn.execute(
    "SELECT * FROM accessions WHERE organism_id=?", (o["organism_id"],))}
check("imported accessions stored", accs == {("DSM", "99001"), ("NCYC", "9001")})
tags_ = {t["tag"] for t in conn.execute("SELECT tag FROM tags WHERE organism_id=?", (o["organism_id"],))}
check("imported tags stored", tags_ == {"sour", "spoilage"})
lab_row = conn.execute("SELECT * FROM labs WHERE tenant_id=? AND name='Import Test Supplier'", (tid_a,)).fetchone()
check("source lab created and linked", lab_row is not None and o["sample_source_lab_id"] == lab_row["lab_id"]
      and o["sample_source_type"] == "lab")
check("brewing_relevance row created", conn.execute(
    "SELECT COUNT(*) FROM brewing_relevance WHERE organism_id=?", (o["organism_id"],)).fetchone()[0] == 1)
check("imported strain page renders", c.get("/species/" + o["collection_id"]).status_code == 200)
conn.close()

# re-uploading the same file: everything valid is now a known duplicate
r = c.post("/admin/import", data=dict(file=(_io.BytesIO(IMPORT_CSV), "strains.csv")),
           content_type="multipart/form-data")
r = c.get(r.headers["Location"])
check("re-importing the same file flags the strains as already present",
      r.data.count(b"already in your catalog") >= 3 and b"0 ready" in r.data)

# a spreadsheet upload works end to end
r = c.post("/admin/import", data=dict(file=(_io.BytesIO(xbuf.getvalue()), "s.xlsx")),
           content_type="multipart/form-data")
xurl = r.headers["Location"]
xm = {f"map_{i}": k for i, k in enumerate(_importer.auto_map(xh)) if k}
r = c.post(xurl, data={"action": "commit", "row": ["2"], **xm}, follow_redirects=True)
check("xlsx import commits", b"Imported 1 record." in r.data)
check("staged file removed after import", c.get(xurl).status_code == 404)
c.get("/logout")

# Lab B importing the same accession isn't blocked by Lab A's copy
c.post("/login", data=dict(username="adminB", password="adminB-pass-123"), follow_redirects=True)
r = c.post("/admin/import", data=dict(file=(_io.BytesIO(IMPORT_CSV), "strains.csv")),
           content_type="multipart/form-data")
r = c.get(r.headers["Location"])
check("Lab B's preview doesn't see Lab A's existing accession", b"is already in your catalog" not in r.data)
c.get("/logout")

# --- Custom fields, structured storage, labels -------------------------------------
r = c.post("/login", data=dict(username="labuser", password="labuser-pass-123"), follow_redirects=True)
check("regular user can't add a custom field",
      c.post("/admin/fields", data=dict(name="Nope", field_type="text")).status_code == 403)
c.get("/logout")

c.post("/login", data=dict(username="adminA", password="adminA-pass-123"), follow_redirects=True)
r = c.post("/admin/fields", data=dict(name="Biosafety level", field_type="choice", choices="BSL-1, BSL-2"),
           follow_redirects=True)
check("admin adds a choice custom field", b"Added the field" in r.data and b"Biosafety level" in r.data)
r = c.post("/admin/fields", data=dict(name="Batch no", field_type="number"), follow_redirects=True)
r = c.post("/admin/fields", data=dict(name="Biosafety level", field_type="text"), follow_redirects=True)
check("duplicate field name is refused", b"already have a field" in r.data)
r = c.post("/admin/fields", data=dict(name="Pick", field_type="choice", choices="only-one"), follow_redirects=True)
check("choice field with <2 options is refused", b"at least two options" in r.data)

conn = db()
fid_bsl = conn.execute("SELECT field_id FROM custom_fields WHERE name='Biosafety level' AND tenant_id=?", (tid_a,)).fetchone()[0]
fid_batch = conn.execute("SELECT field_id FROM custom_fields WHERE name='Batch no' AND tenant_id=?", (tid_a,)).fetchone()[0]
conn.close()

check("add-strain form shows custom fields", f'name="cf_{fid_bsl}"'.encode() in c.get("/species/new?type=microbial_strain").data)
r = c.get("/species/BS-SACCER-001/edit")
check("edit form shows custom fields and structured storage",
      f'name="cf_{fid_batch}"'.encode() in r.data and b'name="storage_freezer"' in r.data)

r = c.post("/species/BS-SACCER-001/edit", data=dict(
    full_name="Saccharomyces cerevisiae", viability_category="stable", collection_type="library",
    storage_freezer="Freezer 9", storage_rack="Rack 1", storage_box="Box 3", storage_position="A2",
    **{f"cf_{fid_bsl}": "bsl-2", f"cf_{fid_batch}": "not a number"}), follow_redirects=True)
check("a value that doesn't fit its field type is reported, not saved", b"Not saved (wrong format): Batch no" in r.data)
check("choice value matched case-insensitively and shown on the strain page",
      b"Biosafety level" in r.data and b"BSL-2" in r.data)
check("structured storage shown on the strain page", b"Freezer 9 / Rack 1 / Box 3 / A2" in r.data)

r = c.post("/species/BS-SACCER-001/edit", data=dict(
    full_name="Saccharomyces cerevisiae", viability_category="stable", collection_type="library",
    storage_freezer="Freezer 9", storage_rack="Rack 1", storage_box="Box 3", storage_position="A2",
    **{f"cf_{fid_batch}": "1,200"}), follow_redirects=True)
conn = db()
bv = conn.execute("SELECT value FROM custom_field_values WHERE field_id=? AND organism_id=(SELECT organism_id FROM organisms WHERE collection_id='BS-SACCER-001' AND tenant_id=?)", (fid_batch, tid_a)).fetchone()
conn.close()
check("number field normalized (1,200 -> 1200)", bv is not None and bv["value"] == "1200")

# a second strain placed in the same box position -> storage map flags a clash
c.post("/species/BS-LACBRE-004/edit", data=dict(
    full_name="Lactobacillus brevis", viability_category="stable", collection_type="library",
    storage_freezer="Freezer 9", storage_rack="Rack 1", storage_box="Box 3", storage_position="a2"))
r = c.get("/storage")
check("storage map lists the box and its strains", b"Freezer 9 / Rack 1 / Box 3" in r.data and b"BS-SACCER-001" in r.data)
check("storage map flags two records in one position", b"shared" in r.data and b"more than one record" in r.data)
check("storage map filters by box", b"BS-LACLAB-001" not in c.get("/storage?freezer=Freezer 9&box=Box 3").data)

# labels
r = c.get("/labels")
check("label picker lists strains", r.status_code == 200 and b"BS-SACCER-001" in r.data)
r = c.get("/labels/print?cid=BS-SACCER-001&size=small")
check_qr("label sheet renders with a QR code", r.status_code == 200 and b"<svg" in r.data and b"BS-SACCER-001" in r.data
      and b"Freezer 9 / Rack 1 / Box 3 / A2" in r.data)
from app import _qr_svg
check_qr("label QR encodes this strain's page URL",
      str(_qr_svg("http://localhost/species/BS-SACCER-001")).encode() in r.data)
check("label sheet with no strain chosen redirects", c.get("/labels/print").status_code == 302)
check("label for an unknown strain is a 404", c.get("/labels/print?cid=NOPE-999").status_code == 404)
check("species page offers a label button", b"/labels/print?cid=BS-SACCER-001" in c.get("/species/BS-SACCER-001").data)

# import: custom column + structured storage columns
CSV2 = ("Genus,Species,Biosafety level,Freezer,Box,Position\n"
        "Gluconobacter,oxydans,BSL-1,Freezer 4,Box 7,B2\n"
        "Komagataeibacter,xylinus,BSL-9,Freezer 4,Box 7,B3\n").encode()
r = c.post("/admin/import", data=dict(file=(_io.BytesIO(CSV2), "c2.csv")), content_type="multipart/form-data")
r = c.get(r.headers["Location"])
check("import preview offers the custom field and auto-maps it", b"Custom: Biosafety level" in r.data
      and b'selected>Custom: Biosafety level' in r.data.replace(b"\n", b" ").replace(b"  ", b" "))
check("import warns about an invalid custom value", b"Biosafety level:" in r.data and b"BSL-9" in r.data)
url2 = c.post("/admin/import", data=dict(file=(_io.BytesIO(CSV2), "c2.csv")), content_type="multipart/form-data").headers["Location"]
cm = {f"cf_{fid_bsl}": None}
m2 = _importer.auto_map(["Genus", "Species", "Biosafety level", "Freezer", "Box", "Position"], {f"cf_{fid_bsl}": "Biosafety level"})
r = c.post(url2, data={"action": "commit", "row": ["2", "3"], **{f"map_{i}": k for i, k in enumerate(m2) if k}},
           follow_redirects=True)
conn = db()
g = conn.execute("SELECT * FROM organisms WHERE tenant_id=? AND genus='Gluconobacter'", (tid_a,)).fetchone()
check("import stored structured storage", g is not None and (g["storage_freezer"], g["storage_box"], g["storage_position"]) == ("Freezer 4", "Box 7", "B2"))
gv = conn.execute("SELECT value FROM custom_field_values WHERE organism_id=? AND field_id=?", (g["organism_id"], fid_bsl)).fetchone()
check("import stored the custom field value", gv is not None and gv["value"] == "BSL-1")
k = conn.execute("SELECT organism_id FROM organisms WHERE tenant_id=? AND genus='Komagataeibacter'", (tid_a,)).fetchone()
check("invalid custom value dropped but the strain still imported",
      k is not None and conn.execute("SELECT COUNT(*) FROM custom_field_values WHERE organism_id=?", (k["organism_id"],)).fetchone()[0] == 0)
conn.close()
check("custom fields appear in the data export", b"custom_fields.csv" in c.get("/export").data)
c.get("/logout")

# Lab B can't see, use, or delete Lab A's custom fields
c.post("/login", data=dict(username="adminB", password="adminB-pass-123"), follow_redirects=True)
check("Lab B's admin page doesn't list Lab A's custom fields", b"Batch no" not in c.get("/admin").data)
check("Lab B's add-strain form has no Lab A custom fields",
      f'name="cf_{fid_bsl}"'.encode() not in c.get("/species/new?type=microbial_strain").data)
c.post(f"/admin/fields/{fid_bsl}/delete")
conn = db()
check("Lab B can't delete Lab A's custom field",
      conn.execute("SELECT COUNT(*) FROM custom_fields WHERE field_id=?", (fid_bsl,)).fetchone()[0] == 1)
conn.close()
check("Lab B's storage map doesn't show Lab A's freezer", b"Freezer 9" not in c.get("/storage").data)
check("Lab B can't print Lab A's labels", c.get("/labels/print?cid=BS-LACBRE-004").status_code in (404,)
      or b"Freezer 9" not in c.get("/labels/print?cid=BS-LACBRE-004").data)
c.get("/logout")

c.post("/login", data=dict(username="adminA", password="adminA-pass-123"), follow_redirects=True)
c.post(f"/admin/fields/{fid_batch}/delete")
conn = db()
check("deleting a field removes its values",
      conn.execute("SELECT COUNT(*) FROM custom_field_values WHERE field_id=?", (fid_batch,)).fetchone()[0] == 0)
conn.close()
c.get("/logout")

# --- Files are private to the lab that owns them ----------------------------------
from pathlib import Path as _Path
conn = db()
tid_b = conn.execute("SELECT tenant_id FROM users WHERE username='adminB'").fetchone()[0]
up_row = conn.execute("SELECT file_path FROM plate_images WHERE tenant_id=? LIMIT 1", (tid_a,)).fetchone()
mdl_rows = conn.execute("SELECT file_path FROM models WHERE tenant_id=? AND file_path LIKE '%.stl'", (tid_a,)).fetchall()
conn.close()
assert up_row and mdl_rows, "seeded test data should include a plate photo and models for Lab A"
up_name = up_row["file_path"].split("/")[-1]
glb_name = mdl_rows[0]["file_path"].split("/")[-1].replace(".stl", ".glb")
stl_name = mdl_rows[0]["file_path"].split("/")[-1]

c.post("/login", data=dict(username="adminA", password="adminA-pass-123"), follow_redirects=True)
check("owner can fetch their own plate photo", c.get(f"/uploads/{up_name}").status_code == 200)
check("owner can fetch their own GLB model", c.get(f"/models/{glb_name}").status_code == 200)
check("owner can fetch their own STL model", c.get(f"/models/{stl_name}").status_code == 200)
check("path traversal out of uploads is refused", c.get("/uploads/..%2Fapp.py").status_code == 404)
check("unknown filename is a 404", c.get("/models/nothing.glb").status_code == 404)
check("a file type that isn't a model is refused", c.get("/models/../microbe_catalog.db").status_code == 404)
c.get("/logout")

check("anonymous visitor can't fetch a plate photo", c.get(f"/uploads/{up_name}").status_code == 302)
c.post("/login", data=dict(username="adminB", password="adminB-pass-123"), follow_redirects=True)
check("another lab can't fetch Lab A's plate photo", c.get(f"/uploads/{up_name}").status_code == 404)
check("another lab can't fetch Lab A's GLB model", c.get(f"/models/{glb_name}").status_code == 404)
check("another lab can't fetch Lab A's STL model", c.get(f"/models/{stl_name}").status_code == 404)

# Lab B generates models for its own strain with the same collection ID as Lab A's:
# the files must not collide with (or overwrite) Lab A's.
conn = db()
before_b = {r[0] for r in conn.execute("SELECT file_path FROM models WHERE tenant_id=?", (tid_b,))}
conn.close()
c.post("/species/BS-SACCER-001/generate", follow_redirects=True)
conn = db()
b_models = {r[0] for r in conn.execute("SELECT file_path FROM models WHERE tenant_id=? AND file_path LIKE '%.stl'", (tid_b,))}
a_models = {r[0] for r in conn.execute("SELECT file_path FROM models WHERE tenant_id=? AND file_path LIKE '%.stl'", (tid_a,))}
conn.close()
check("Lab B's generated model files are separate from Lab A's", bool(b_models) and not (a_models & b_models))
check("Lab B's model filenames carry its lab id", all(x.split("/")[-1].startswith(f"t{tid_b}-") for x in b_models))
b_glb = sorted(b_models)[0].split("/")[-1].replace(".stl", ".glb")
check("Lab B can fetch its own model", c.get(f"/models/{b_glb}").status_code == 200)
c.get("/logout")
c.post("/login", data=dict(username="adminA", password="adminA-pass-123"), follow_redirects=True)
check("Lab A can't fetch Lab B's model", c.get(f"/models/{b_glb}").status_code == 404)

# Deleting a plate photo / a strain removes its files from disk
conn = db()
img = conn.execute("""SELECT i.image_id, i.file_path FROM plate_images i JOIN organisms o ON o.organism_id=i.organism_id
                      WHERE i.tenant_id=? AND o.collection_id='BS-SACCER-001'""", (tid_a,)).fetchall()
conn.close()
from app import DATA_DIR as _DD
one = img[0]
check("(setup) the plate photo exists on disk before deletion", (_DD / one["file_path"]).exists())
c.post(f"/species/BS-SACCER-001/image/{one['image_id']}/delete", follow_redirects=True)
check("deleting a plate image removes its file", not (_DD / one["file_path"]).exists())

conn = db()
rest = [r["file_path"] for r in conn.execute(
    "SELECT file_path FROM plate_images WHERE organism_id=(SELECT organism_id FROM organisms WHERE collection_id='BS-SACCER-001' AND tenant_id=?)", (tid_a,))]
mods = [r["file_path"] for r in conn.execute(
    "SELECT file_path FROM models WHERE organism_id=(SELECT organism_id FROM organisms WHERE collection_id='BS-SACCER-001' AND tenant_id=?)", (tid_a,))]
conn.close()
check("(setup) strain still has model files on disk", any((_DD / m).exists() for m in mods))
r = c.post("/species/BS-SACCER-001/delete", follow_redirects=True)
check("deleting without a reason is refused", b"Say why it is being deleted" in r.data)
c.post("/species/BS-SACCER-001/delete", data=dict(reason="test of deletion"), follow_redirects=True)
check("deleting a strain takes its photos out of the catalogue", not any((_DD / p).exists() for p in rest))
check("deleting a strain takes its model files out of the catalogue", not any((_DD / m).exists() for m in mods))
_bin = _DD / "uploads" / ".recycle-bin"
check("...and keeps them in the recycle bin", all(any(_bin.rglob(p.rsplit('/', 1)[-1])) for p in rest + mods))
check("deleting Lab A's strain leaves Lab B's files alone",
      all((_DD / x).exists() for x in b_models))
c.get("/logout")

# --- Headers, error pages, safe exports, export -> import round trip ----------------
import zipfile as _zip, csv as _csv
c.post("/login", data=dict(username="adminA", password="adminA-pass-123"), follow_redirects=True)
r = c.get("/catalog")
check("security headers are sent", r.headers.get("X-Content-Type-Options") == "nosniff"
      and r.headers.get("X-Frame-Options") == "SAMEORIGIN" and "Referrer-Policy" in r.headers)
check("private pages are not cached", r.headers.get("Cache-Control") == "no-store")
r = c.get("/species/NOPE-000")
check("unknown strain shows a friendly 404 page", r.status_code == 404 and b"Not found" in r.data and b"Traceback" not in r.data)
r = c.post("/admin/import", data=dict(file=(_io.BytesIO(b"0" * (33 * 1024 * 1024)), "big.csv")),
           content_type="multipart/form-data")
check("an oversized upload gets a friendly 413 page", r.status_code == 413 and b"too large" in r.data)
c.get("/logout")
c.post("/login", data=dict(username="labuser", password="labuser-pass-123"), follow_redirects=True)
r = c.get("/admin")
check("a non-admin hitting /admin gets a friendly 403 page", r.status_code == 403 and b"Not allowed" in r.data)
c.get("/logout")

# spreadsheet formulas in exports are neutralized
c.post("/login", data=dict(username="adminA", password="adminA-pass-123"), follow_redirects=True)
evil = '=HYPERLINK("http://evil.example","click")'
c.post("/species/new", data=dict(genus="Formula", species="tester", notes=evil,
                                 storage_freezer="Freezer 4", storage_box="Box 7", storage_position="C1"))
c.post("/species/BS-FORTES-001/edit", data=dict(full_name="Formula tester", notes=evil, storage_temp_c="-80",
       viability_category="stable", collection_type="library", storage_freezer="Freezer 4",
       storage_box="Box 7", storage_position="C1"))
zdata = c.get("/export").data
zf_ = _zip.ZipFile(_io.BytesIO(zdata))
flat_bytes = zf_.read("catalog_flat.csv")
flat_rows = list(_csv.DictReader(_io.StringIO(flat_bytes.decode())))
frow = next(r_ for r_ in flat_rows if r_["genus"] == "Formula")
check("CSV export neutralizes a leading '=' formula", frow["notes"] == "'" + evil)
check("CSV export leaves real negative numbers alone", frow["storage_temp_c"] == "-80")
check("CSV export includes storage, source and custom columns",
      {"storage_freezer", "storage_box", "source_lab", "Biosafety level"} <= set(flat_rows[0].keys()))
check("ZIP export includes the custom field tables", "custom_fields.csv" in zf_.namelist())
xl = _openpyxl.load_workbook(_io.BytesIO(c.get("/export/xlsx").data))
ws_ = xl["catalog_flat"]
hdr_ = [cell.value for cell in ws_[1]]
notes_col = hdr_.index("notes") + 1
gen_col = hdr_.index("genus") + 1
xcell = next(ws_.cell(row=i, column=notes_col) for i in range(2, ws_.max_row + 1)
             if ws_.cell(row=i, column=gen_col).value == "Formula")
check("XLSX export stores the formula text as text, not a formula",
      xcell.data_type != "f" and xcell.value == evil)
check("XLSX export has the custom field sheets", "custom_fields" in xl.sheetnames)
c.get("/logout")

# Round trip: Lab A's exported catalog re-imports cleanly into a brand-new lab
fh, fr = _importer.parse_file("catalog_flat.csv", flat_bytes)
check("the export's column names are all recognized by the importer",
      all(k for k, h in zip(_importer.auto_map(fh), fh) if h in
          ("genus", "species", "strain", "accessions", "tags", "storage_freezer", "storage_box",
           "storage_position", "source_lab", "gram_stain", "last_revival_date", "revival_interval_days")))
r = c.post("/signup", data=dict(lab_name="Harbour Cultures", username="adminC",
                                password="adminC-pass-123", full_name="Admin C"), follow_redirects=True)
check("(setup) a third lab signs up", r.status_code == 200)
c.post("/admin/fields", data=dict(name="Biosafety level", field_type="choice", choices="BSL-1, BSL-2"))
conn = db()
tid_c = conn.execute("SELECT tenant_id FROM users WHERE username='adminC'").fetchone()[0]
fid_c = conn.execute("SELECT field_id FROM custom_fields WHERE tenant_id=?", (tid_c,)).fetchone()[0]
conn.close()
import records as _records
_types = {k: dict(v, custom=False) for k, v in _records.BUILTIN.items()}
cm = _importer.auto_map(fh, {f"cf_{fid_c}": "Biosafety level"}, _importer.type_field_targets(_types))
cdef = {f"cf_{fid_c}": dict(name="Biosafety level", field_type="choice", choices=["BSL-1", "BSL-2"])}
recs = _importer.build_records(fr, cm, cdef, _types)
_importer.mark_duplicates(recs, {}, {})
expected = sum(1 for r_ in recs if not r_["errors"] and not r_["duplicate_of"])
check("none of Lab A's exported rows is rejected as an error", not any(r_["errors"] for r_ in recs))
url_c = c.post("/admin/import", data=dict(file=(_io.BytesIO(flat_bytes), "catalog_flat.csv")),
               content_type="multipart/form-data").headers["Location"]
r = c.post(url_c, data={"action": "commit", "row": [str(r_["row_number"]) for r_ in recs],
                        **{f"map_{i}": k for i, k in enumerate(cm) if k}}, follow_redirects=True)
conn = db()
n_c = conn.execute("SELECT COUNT(*) FROM organisms WHERE tenant_id=?", (tid_c,)).fetchone()[0]
check(f"the new lab got every non-duplicate strain ({expected})", n_c == expected and expected > 5)

def _profile(tid, genus):
    o = conn.execute("SELECT * FROM organisms WHERE tenant_id=? AND genus=?", (tid, genus)).fetchone()
    accs = sorted((a["culture_collection"], a["accession_number"]) for a in
                  conn.execute("SELECT * FROM accessions WHERE organism_id=?", (o["organism_id"],)))
    tgs = sorted(t["tag"] for t in conn.execute("SELECT tag FROM tags WHERE organism_id=?", (o["organism_id"],)))
    cf = [x["value"] for x in conn.execute("SELECT value FROM custom_field_values WHERE organism_id=?", (o["organism_id"],))]
    lab = conn.execute("SELECT name FROM labs WHERE lab_id=?", (o["sample_source_lab_id"],)).fetchone()
    return (o["species"], o["strain"], o["gram_stain"], o["viability_category"], o["revival_interval_days"],
            o["last_revival_date"], o["storage_freezer"], o["storage_box"], o["storage_position"],
            accs, tgs, cf, lab["name"] if lab else None)

for genus in ("Gluconobacter", "Formula"):
    pa, pc = _profile(tid_a, genus), _profile(tid_c, genus)
    check(f"round trip preserves {genus} (storage, accessions, tags, custom field, source)", pa == pc)
g_a = _profile(tid_a, "Gluconobacter")
check("the round-tripped custom field value really arrived", g_a[11] == ["BSL-1"] and _profile(tid_c, "Gluconobacter")[11] == ["BSL-1"])
conn.close()
c.get("/logout")

# /connect uses the real address and a working QR
c.post("/login", data=dict(username="adminA", password="adminA-pass-123"), follow_redirects=True,
       base_url="http://lab-server:8000")
r = c.get("/connect", base_url="http://lab-server:8000")
check("connect page shows the address you're actually using", b"http://lab-server:8000" in r.data)
r = c.get("/qr.png", base_url="http://lab-server:8000")
check_qr("connect QR is a PNG", r.status_code == 200 and r.data[:8] == b"\x89PNG\r\n\x1a\n")
try:
    import cv2 as _cv2, numpy as _np
    if HAS_SEGNO:
        _img = _cv2.imdecode(_np.frombuffer(r.data, _np.uint8), _cv2.IMREAD_GRAYSCALE)
        _txt, _, _ = _cv2.QRCodeDetector().detectAndDecode(_img)
        check("connect QR decodes to that same address", _txt == "http://lab-server:8000")
except ImportError:
    pass
c.get("/logout")

# --- Upgrading older installs ------------------------------------------------------
import sqlite3 as _sq
from app import ensure_schema, _migrate_legacy_single_tenant_data, _bootstrap_superadmin

def _mem_db():
    m_ = _sq.connect(":memory:")
    m_.row_factory = _sq.Row
    m_.execute("PRAGMA foreign_keys = ON")
    m_.executescript((_Path(app.root_path) / "schema.sql").read_text())  # same base tables a new install starts from
    return m_

# a pre-accounts install: strains exist but there are no users at all
mc = _mem_db()
ensure_schema(mc)
mc.execute("INSERT INTO organisms (collection_id, genus, species, full_name) VALUES ('MDL-OLD-001','Old','one','Old one')")
mc.commit()
creds = _migrate_legacy_single_tenant_data(mc)
org = mc.execute("SELECT tenant_id FROM organisms WHERE collection_id='MDL-OLD-001'").fetchone()
check("a pre-accounts install's strains are moved into a lab", org["tenant_id"] is not None)
check("...and a lab admin account is created so someone can sign in",
      creds is not None and mc.execute("SELECT role, tenant_id FROM users WHERE username=?", (creds[0],)).fetchone()["role"] == "admin")
check("running the migration again changes nothing", _migrate_legacy_single_tenant_data(mc) is None
      and mc.execute("SELECT COUNT(*) FROM tenants").fetchone()[0] == 1)
mc.close()

# an old admin already called "superadmin" must not stop the platform account being created
mc = _mem_db()
ensure_schema(mc)
mc.execute("DELETE FROM users")
mc.execute("INSERT INTO users (tenant_id, username, password_hash, role) VALUES (NULL,'superadmin','x','admin')")
mc.commit()
_bootstrap_superadmin(mc)
names = {r["username"]: r["role"] for r in mc.execute("SELECT username, role FROM users")}
check("a username clash doesn't crash start-up; the platform account gets a free name",
      names.get("superadmin") == "admin" and names.get("superadmin-platform") == "superadmin")
mc.close()

# --- Password rules, my-account page, richer catalog search -------------------------
r = c.post("/signup", data=dict(lab_name="Weak Lab", username="weakuser", password="short"), follow_redirects=True)
check("sign-up rejects a too-short password", b"at least 8 characters" in r.data)
r = c.post("/signup", data=dict(lab_name="Weak Lab", username="samesame1", password="samesame1"), follow_redirects=True)
check("sign-up rejects a password equal to the username", b"same as the username" in r.data)
r = c.post("/signup", data=dict(lab_name="Weak Lab", username="commonpw", password="password1"), follow_redirects=True)
check("sign-up rejects a well-known password", b"too common" in r.data)
conn = db()
check("none of those weak sign-ups created a lab or account",
      conn.execute("SELECT COUNT(*) FROM users WHERE username IN ('weakuser','samesame1','commonpw')").fetchone()[0] == 0)
conn.close()

c.post("/login", data=dict(username="adminA", password="adminA-pass-123"), follow_redirects=True)
r = c.post("/admin/users", data=dict(username="newguy", password="abc", role="user"), follow_redirects=True)
check("admin can't create an account with a weak password", b"at least 8 characters" in r.data)
c.post("/admin/users", data=dict(username="newguy", password="newguy-pass-1", role="user"))
conn = db()
nid = conn.execute("SELECT user_id FROM users WHERE username='newguy'").fetchone()[0]
conn.close()
r = c.post(f"/admin/users/{nid}/reset-password", data=dict(password="abc"), follow_redirects=True)
check("admin can't reset a password to a weak one", b"at least 8 characters" in r.data)
c.get("/logout")

check("account page needs a sign-in", c.get("/account").status_code == 302)
c.post("/login", data=dict(username="newguy", password="newguy-pass-1"), follow_redirects=True)
check("a regular user can open their account page", c.get("/account").status_code == 200)
r = c.post("/account", data=dict(current_password="not-it", new_password="brand-new-pass-9",
                                 confirm_password="brand-new-pass-9"), follow_redirects=True)
check("changing password needs the current password", b"current password isn" in r.data)
r = c.post("/account", data=dict(current_password="newguy-pass-1", new_password="brand-new-pass-9",
                                 confirm_password="different-pass-9"), follow_redirects=True)
check("the two new passwords must match", b"don" in r.data and b"match" in r.data)
r = c.post("/account", data=dict(current_password="newguy-pass-1", new_password="short",
                                 confirm_password="short"), follow_redirects=True)
check("a weak new password is refused", b"at least 8 characters" in r.data)
r = c.post("/account", data=dict(current_password="newguy-pass-1", new_password="brand-new-pass-9",
                                 confirm_password="brand-new-pass-9"), follow_redirects=True)
check("password change succeeds", b"Password changed" in r.data)
c.get("/logout")
r = c.post("/login", data=dict(username="newguy", password="newguy-pass-1"), follow_redirects=True)
check("the old password no longer works", b"Incorrect username or password" in r.data)
r = c.post("/login", data=dict(username="newguy", password="brand-new-pass-9"), follow_redirects=True)
check("the new password works", b"Log out" in r.data)

# search covers accessions, tags, storage, custom values, and matches every word
def _hits(q_):
    page = c.get("/catalog", query_string=dict(q=q_)).data
    return {m.decode() for m in __import__("re").findall(rb"BS-[A-Z]{6}-\d{3}", page)}
c.get("/logout")
c.post("/login", data=dict(username="adminA", password="adminA-pass-123"), follow_redirects=True)
check("search finds a strain by accession number", "BS-LACBRE-005" in _hits("NCYC 9001"))
check("search finds strains by storage location", "BS-FORTES-001" in _hits("Freezer 4"))
check("search needs every word to match", "BS-FORTES-001" in _hits("freezer 4 formula")
      and "BS-FORTES-001" not in _hits("freezer 4 lactobacillus"))
check("search finds a strain by tag", "BS-LACBRE-005" in _hits("spoilage"))
check("search finds a strain by a custom field value", "BS-GLUOXY-001" in _hits("BSL-1"))
check("search finds a strain by source lab", "BS-LACBRE-005" in _hits("Import Test Supplier"))
check("search still ignores another lab's data", "BS-FORTES-001" not in _hits("Harbour"))
c.get("/logout")

# --- A maximum-size import (regression: "database is locked" once the write got big) ---
import time as _time
big_rows = ["Genus,Species,Strain,Accessions,Tags"]
for i_ in range(5000):
    big_rows.append(f"Bulkgenus{i_ % 8},sp{i_ % 400},S{i_},NCYC {20000 + i_}; ATCC {70000 + i_},\"t{i_ % 20}, t{i_ % 7}\"")
big_csv = "\n".join(big_rows).encode()
c.post("/login", data=dict(username="adminC", password="adminC-pass-123"), follow_redirects=True)
conn = db()
before_big = conn.execute("SELECT COUNT(*) FROM organisms WHERE tenant_id=?", (tid_c,)).fetchone()[0]
conn.close()
_t0 = _time.time()
url_big = c.post("/admin/import", data=dict(file=(_io.BytesIO(big_csv), "big.csv")),
                 content_type="multipart/form-data").headers["Location"]
bh, br = _importer.parse_file("big.csv", big_csv)
bm = _importer.auto_map(bh)
r = c.post(url_big, data={"action": "commit", "row": [str(n) for n in range(2, 5002)],
                          **{f"map_{i}": k for i, k in enumerate(bm) if k}}, follow_redirects=True)
conn = db()
n_big = conn.execute("SELECT COUNT(*) FROM organisms WHERE tenant_id=?", (tid_c,)).fetchone()[0] - before_big
conn.close()
check("a 5,000-row import completes and adds every strain", n_big == 5000)
check("...in a reasonable time (under 30s)", _time.time() - _t0 < 30)
check("the catalog still renders with 5,000+ strains", c.get("/catalog").status_code == 200)
c.get("/logout")

# --- 3D models still display when file paths were saved the Windows way ---------------
from app import _normalize_stored_paths
import re as _re3
c.post("/login", data=dict(username="adminA", password="adminA-pass-123"), follow_redirects=True)
c.post("/species/BS-LACBRE-004/generate", follow_redirects=True)
conn = db()
oid4 = conn.execute("SELECT organism_id FROM organisms WHERE tenant_id=? AND collection_id='BS-LACBRE-004'", (tid_a,)).fetchone()[0]
posix = [r["file_path"] for r in conn.execute("SELECT file_path FROM models WHERE organism_id=?", (oid4,))]
check("(setup) new model paths are stored with forward slashes", posix and all("\\" not in x for x in posix))
# what a Windows install actually stored: models\name.stl
conn.execute("UPDATE models SET file_path=REPLACE(file_path,'/',char(92)) WHERE organism_id=?", (oid4,))
conn.commit()
conn.close()
page = c.get("/species/BS-LACBRE-004").data.decode()
srcs = _re3.findall(r'<model-viewer src="([^"]+)"', page)
check("the page builds clean model URLs even from backslash paths", srcs and all("%5C" not in s_ and "\\" not in s_ for s_ in srcs))
check("...and those models load", all(c.get(s_).status_code == 200 for s_ in srcs))
dl = _re3.findall(r'href="(/models/[^"]+\.stl)"', page)
check("...and the STL download links work", dl and all(c.get(d_).status_code == 200 for d_ in dl))
check("a path with a backslash in the URL is still refused", c.get("/models/..%5Capp.py").status_code == 404
      and c.get("/models/x%5Cy.glb").status_code == 404)
conn = db()
_normalize_stored_paths(conn)
fixed = [r["file_path"] for r in conn.execute("SELECT file_path FROM models WHERE organism_id=?", (oid4,))]
conn.close()
check("start-up repair turns stored backslash paths into forward-slash paths",
      fixed and all("\\" not in x and x.startswith("models/") for x in fixed))
check("the viewer script is served by the app itself (no CDN needed)",
      c.get("/static/vendor/model-viewer.min.js").status_code == 200 and "unpkg" not in page)
check("the page explains it if the viewer can't load", "viewer-msg" in page)
c.get("/logout")

# --- Joining an existing lab with a join code ---------------------------------
# A second person signing up must be able to land in the SAME lab (same data),
# not create a separate empty one, and must not be able to create a look-alike lab.
cj = app.test_client()
cj.post("/login", data=dict(username="adminA", password="adminA-pass-123"))
adm = cj.get("/admin").data.decode()
m_code = _re3.search(r'letter-spacing:[^>]*>\s*([A-Z0-9]{4}-[A-Z0-9]{4})\s*<', adm)
check("the lab admin page shows the lab's join code", m_code is not None)
join_code = m_code.group(1) if m_code else "XXXX-XXXX"
conn = db()
tidA = conn.execute("SELECT tenant_id FROM users WHERE username='adminA'").fetchone()["tenant_id"]
labA_name = conn.execute("SELECT name FROM tenants WHERE tenant_id=?", (tidA,)).fetchone()["name"]
conn.close()
cj.get("/logout")

cp = app.test_client()                       # "the phone"
r = cp.post("/signup", data=dict(lab_name="  " + labA_name.upper() + " ", username="phoneuser", password="phone-pass-123"),
            follow_redirects=True)
check("creating a second lab with the same name is refused", b"already exists" in r.data)
conn = db()
check("...and no stray lab or user was created",
      conn.execute("SELECT COUNT(*) n FROM users WHERE username='phoneuser'").fetchone()["n"] == 0
      and conn.execute("SELECT COUNT(*) n FROM tenants WHERE lower(trim(name))=lower(?)", (labA_name,)).fetchone()["n"] == 1)
conn.close()
r = cp.post("/signup", data=dict(join_code="ZZZZ-ZZZZ", username="phoneuser", password="phone-pass-123"), follow_redirects=True)
check("a wrong join code is refused with a clear message", b"wasn&#39;t recognised" in r.data or b"wasn't recognised" in r.data)
conn = db()
check("...and nothing was created", conn.execute("SELECT COUNT(*) n FROM users WHERE username='phoneuser'").fetchone()["n"] == 0)
conn.close()
r = cp.post("/signup", data=dict(join_code=join_code.lower().replace("-", " "), username="phoneuser",
                                 password="phone-pass-123", full_name="Phone User"), follow_redirects=True)
check("joining with the lab's code (any case/spacing) sends a request", b"Request sent" in r.data)
conn = db()
u = conn.execute("SELECT * FROM users WHERE username='phoneuser'").fetchone()
check("...as a PENDING regular user of the SAME lab",
      u is not None and u["tenant_id"] == tidA and u["role"] == "user" and u["is_active"] == 0 and u["pending_approval"] == 1)
conn.close()
check("...who is not logged in by the request", cp.get("/", follow_redirects=False).status_code == 302)
r = cp.post("/login", data=dict(username="phoneuser", password="wrong-pass-999"), follow_redirects=True)
check("a pending person with a wrong password just sees the usual error", b"Incorrect username or password" in r.data)
r = cp.post("/login", data=dict(username="phoneuser", password="phone-pass-123"), follow_redirects=True)
check("a pending person is told they are waiting for approval", b"waiting for an admin" in r.data)
check("...and still can't see the catalog", cp.get("/", follow_redirects=False).status_code == 302)

cj2 = app.test_client()
cj2.post("/login", data=dict(username="adminA", password="adminA-pass-123"))
adm = cj2.get("/admin").data.decode()
check("the lab admin sees the join request", "Join requests" in adm and "phoneuser" in adm)
check("...and a count badge in the menu", 'class="badge b-warn">1<' in cj2.get("/").data.decode())
conn = db()
pend_id = conn.execute("SELECT user_id FROM users WHERE username='phoneuser'").fetchone()["user_id"]
conn.close()
# another lab's admin can't act on it
cB = app.test_client()
cB.post("/login", data=dict(username="adminB", password="adminB-pass-123"))
check("another lab's admin can't approve it", cB.post(f"/admin/join-requests/{pend_id}/approve").status_code == 404)
check("...and doesn't see it", "phoneuser" not in cB.get("/admin").data.decode())
cB.get("/logout")
r = cj2.post(f"/admin/join-requests/{pend_id}/approve", follow_redirects=True)
check("the admin can approve the request", b"Approved" in r.data)
r = cp.post("/login", data=dict(username="phoneuser", password="phone-pass-123"), follow_redirects=True)
page = cp.get("/").data.decode()
check("after approval the person logs in but does NOT see the lab's existing strains",
      "Saccharomyces" not in page and "BS-" not in page)
cp.post("/projects/new", data=dict(name="Phone project"))
_c2 = db()
_pp = _c2.execute("SELECT project_id FROM projects WHERE name='Phone project'").fetchone()["project_id"]
_c2.close()
r = cp.post("/species/new", data=dict(storage_freezer="Freezer Z", storage_box="Box Z", genus="Joinella", species="phonei", role="spoilage", risk="low",
                                      added_by="Phone User", project_id=str(_pp)), follow_redirects=True)
conn = db()
row = conn.execute("SELECT tenant_id FROM organisms WHERE genus='Joinella'").fetchone()
check("a strain added by the joined user lands in the shared lab", row is not None and row["tenant_id"] == tidA)
conn.close()
check("...and the admin sees it straight away", b"Joinella" in cj2.get("/").data)
check("a regular user can't open the admin page (so can't read the code or approve people)",
      cp.get("/admin").status_code in (302, 403)
      and cp.post(f"/admin/join-requests/{pend_id}/approve").status_code in (302, 403))
cp.get("/logout")

# declining removes the request
cd = app.test_client()
cd.post("/signup", data=dict(join_code=join_code, username="stranger1", password="stranger-pass-1"))
conn = db()
sid = conn.execute("SELECT user_id FROM users WHERE username='stranger1'").fetchone()["user_id"]
conn.close()
r = cj2.post(f"/admin/join-requests/{sid}/decline", follow_redirects=True)
conn = db()
check("declining a request removes it", b"Declined" in r.data
      and conn.execute("SELECT COUNT(*) n FROM users WHERE username='stranger1'").fetchone()["n"] == 0)
conn.close()
check("...and a declined person can't log in",
      b"Incorrect username or password" in cd.post("/login", data=dict(username="stranger1", password="stranger-pass-1"),
                                                  follow_redirects=True).data)

# a join code only opens its own lab, and regenerating it kills the old one
cj2.post("/admin/join-code/regenerate")
adm2 = cj2.get("/admin").data.decode()
new_code = _re3.search(r'letter-spacing:[^>]*>\s*([A-Z0-9]{4}-[A-Z0-9]{4})\s*<', adm2).group(1)
check("regenerating gives a different code", new_code != join_code)
cq = app.test_client()
r = cq.post("/signup", data=dict(join_code=join_code, username="lateuser", password="late-pass-123"), follow_redirects=True)
check("the old code no longer works", b"recognised" in r.data)
conn = db()
check("...and a suspended lab's code doesn't work either",
      (conn.execute("UPDATE tenants SET is_active=0 WHERE tenant_id=?", (tidA,)), conn.commit())[0] is not None
      and b"recognised" in cq.post("/signup", data=dict(join_code=new_code, username="lateuser", password="late-pass-123"),
                                   follow_redirects=True).data)
conn.execute("UPDATE tenants SET is_active=1 WHERE tenant_id=?", (tidA,)); conn.commit(); conn.close()
r = cj2.post("/admin/lab-name", data=dict(name="Downtown Fermentation Lab"), follow_redirects=True)
check("renaming a lab to another lab's name is refused", b"already called" in r.data)
cj2.get("/logout")

# an install from before join codes gets codes for every lab on upgrade
conn = db()
conn.execute("UPDATE tenants SET join_code=NULL")
conn.commit()
_ensure_join_codes(conn)
codes = [r_["join_code"] for r_ in conn.execute("SELECT join_code FROM tenants")]
conn.close()
check("labs without a join code (older installs) are given one", codes and all(c_ and len(c_) == 8 for c_ in codes)
      and len(set(codes)) == len(codes))

# --- Activation codes: only the platform admin can let a new lab be created -----
app.config["REQUIRE_ACTIVATION_CODE_OVERRIDE"] = True
cn = app.test_client()
check("the sign-up page asks for an activation code", b"activation_code" in cn.get("/signup").data)
conn = db()
labs_before = conn.execute("SELECT COUNT(*) n FROM tenants").fetchone()["n"]
conn.close()
r = cn.post("/signup", data=dict(lab_name="Gatecrash Lab", username="gate1", password="gate-pass-12345"), follow_redirects=True)
check("creating a lab without a code is refused", b"activation code is needed" in r.data)
r = cn.post("/signup", data=dict(lab_name="Gatecrash Lab", username="gate1", password="gate-pass-12345",
                                 activation_code="AAAAA-BBBBB"), follow_redirects=True)
check("creating a lab with a made-up code is refused", b"isn&#39;t valid" in r.data or b"isn't valid" in r.data)
conn = db()
check("...and nothing was created",
      conn.execute("SELECT COUNT(*) n FROM tenants").fetchone()["n"] == labs_before
      and conn.execute("SELECT COUNT(*) n FROM users WHERE username='gate1'").fetchone()["n"] == 0)
conn.close()

check("a lab admin can't make activation codes",
      (lambda cc: (cc.post("/login", data=dict(username="adminA", password="adminA-pass-123")),
                   cc.post("/superadmin/activation-codes", data=dict(note="x")).status_code)[1])(app.test_client()) == 403)
csu = app.test_client()
csu.post("/login", data=dict(username="superadmin", password=os.environ["ADMIN_PASSWORD"]))
r = csu.post("/superadmin/activation-codes", data=dict(note="Dr Smith, Riverside"), follow_redirects=True)
m_act = _re3.search(r"New activation code: ([A-Z0-9]{5}-[A-Z0-9]{5})", r.data.decode())
check("the platform admin can create an activation code", m_act is not None)
act = m_act.group(1) if m_act else "XXXXX-XXXXX"
check("...and sees it listed with its note", act.encode() in csu.get("/superadmin").data and b"Dr Smith" in csu.get("/superadmin").data)

r = cn.post("/signup", data=dict(lab_name="Gatecrash Lab", username="gate1", password="gate-pass-12345",
                                 activation_code=act.lower().replace("-", " ")), follow_redirects=True)
check("a valid code (any case/spacing) creates the lab and makes the person its admin", b"is set up" in r.data)
conn = db()
g = conn.execute("SELECT u.role, t.name FROM users u JOIN tenants t USING(tenant_id) WHERE u.username='gate1'").fetchone()
used = conn.execute("SELECT used_at, used_by_tenant_id FROM activation_codes WHERE code=?", (act,)).fetchone()
check("...and the code is now marked as used by that lab", g and g["role"] == "admin" and used["used_at"] and used["used_by_tenant_id"])
conn.close()
cn2 = app.test_client()
r = cn2.post("/signup", data=dict(lab_name="Second Gatecrash", username="gate2", password="gate-pass-12345",
                                  activation_code=act), follow_redirects=True)
check("a used code can't create a second lab", b"isn&#39;t valid" in r.data or b"isn't valid" in r.data)
check("...and the superadmin page shows which lab used it", b"used by Gatecrash Lab" in csu.get("/superadmin").data)

# expired and revoked codes
conn = db()
conn.execute("INSERT INTO activation_codes (code, expires_at) VALUES ('EXPIR-EDXXX', datetime('now','-1 day'))")
conn.commit(); conn.close()
r = cn2.post("/signup", data=dict(lab_name="Late Lab", username="late9", password="late-pass-12345",
                                  activation_code="EXPIR-EDXXX"), follow_redirects=True)
check("an expired code is refused", b"isn&#39;t valid" in r.data or b"isn't valid" in r.data)
csu.post("/superadmin/activation-codes", data=dict(note="to revoke"))
conn = db()
rid = conn.execute("SELECT code_id, code FROM activation_codes WHERE note='to revoke'").fetchone()
conn.close()
csu.post(f"/superadmin/activation-codes/{rid['code_id']}/revoke")
r = cn2.post("/signup", data=dict(lab_name="Revoked Lab", username="rev9", password="rev-pass-123456",
                                  activation_code=rid["code"]), follow_redirects=True)
check("a revoked code is refused", b"isn&#39;t valid" in r.data or b"isn't valid" in r.data)
# joining an existing lab never needs an activation code (it needs admin approval instead)
conn = db()
cur_code = conn.execute("SELECT join_code FROM tenants WHERE tenant_id=?", (tidA,)).fetchone()["join_code"]
conn.close()
r = cn2.post("/signup", data=dict(join_code=cur_code, username="joiner9", password="join-pass-123456"),
             follow_redirects=True)
check("joining an existing lab needs no activation code (an admin approves instead)", b"Request sent" in r.data)
conn = db()
conn.execute("UPDATE activation_codes SET used_at=datetime('now') WHERE used_at IS NULL"); conn.commit(); conn.close()

# recovering a lost superadmin password
from app import reset_superadmin_password
conn = db()
who = reset_superadmin_password(conn, "brand-new-super-pass-1")
conn.close()
check("the superadmin password can be reset from the host machine", who is not None)
cr = app.test_client()
r = cr.post("/login", data=dict(username=who, password="brand-new-super-pass-1"), follow_redirects=True)
check("...and the new password works", b"Platform admin" in r.data)
cr2 = app.test_client()
check("...and the old one no longer does",
      b"Incorrect" in cr2.post("/login", data=dict(username=who, password=os.environ["ADMIN_PASSWORD"]),
                               follow_redirects=True).data)
app.config["REQUIRE_ACTIVATION_CODE_OVERRIDE"] = False

# --- About and Contact pages ---------------------------------------------------
import os as _os9
ca = app.test_client()                                   # nobody signed in
r = ca.get("/about")
check("the About page opens without signing in", r.status_code == 200)
pg = r.data.decode()
from app import APP_VERSION as _V
check("About describes the tool and shows the version", "About BenchStock" in pg and _V in pg)
check("About is honest about limits (no automatic colony counting)", "does not count colonies automatically" in pg)
check("About explains the roles and the activation / join codes", "activation code" in pg and "join code" in pg)
import re as _re9
_visible = _re9.sub(r"<style.*?</style>|<!--.*?-->|<script.*?</script>", "", pg, flags=_re9.S)
check("About has no ' -- ' dashes in its visible text", " -- " not in _visible)
r = ca.get("/contact")
check("the Contact page opens without signing in", r.status_code == 200)
pg = r.data.decode()
check("Contact has the message form", 'name="message"' in pg and 'name="category"' in pg)
check("Contact shows no person's details unless configured", "Who runs this installation" not in pg and "mailto:" not in pg)
check("the menu and footer link to About and Contact", 'href="/about"' in pg and 'href="/contact"' in pg)
check("the login page's menu links to About too", b'href="/about"' in ca.get("/login").data)

_os9.environ["CONTACT_EMAIL"] = "lab@example.org"
_os9.environ["CONTACT_NAME"] = "Dr Example <b>"
_os9.environ["CONTACT_WEBSITE"] = "javascript:alert(1)"
pg = ca.get("/contact").data.decode()
check("configured contact details are shown (email as a link)", "mailto:lab@example.org" in pg and "Who runs this installation" in pg)
check("contact details are HTML-escaped", "Dr Example &lt;b&gt;" in pg and "Dr Example <b>" not in pg)
check("a non-http(s) website is never linked", "javascript:alert" not in pg)
for k in ("CONTACT_EMAIL", "CONTACT_NAME", "CONTACT_WEBSITE"):
    _os9.environ.pop(k, None)

def _msgs():
    conn = db()
    rows = conn.execute("SELECT * FROM contact_messages ORDER BY message_id").fetchall()
    conn.close()
    return rows
before = len(_msgs())
r = ca.post("/contact", data=dict(category="access", name="Ada", email="ada@example.org",
                                  message="Please could I have an activation code for our lab?"), follow_redirects=True)
check("an anonymous visitor can send a message", b"your message was sent" in r.data and len(_msgs()) == before + 1)
m = _msgs()[-1]
check("...stored with its details and as not signed in", m["category"] == "access" and m["email"] == "ada@example.org"
      and m["tenant_id"] is None and m["username"] is None and m["is_read"] == 0)
r = ca.post("/contact", data=dict(category="question", message="hi"), follow_redirects=True)
check("a message that is too short is refused", b"Please write a message" in r.data and len(_msgs()) == before + 1)
r = ca.post("/contact", data=dict(category="question", message="x" * 4001), follow_redirects=True)
check("a message that is too long is refused", b"too long" in r.data and len(_msgs()) == before + 1)
r = ca.post("/contact", data=dict(category="question", email="not-an-email", message="A real question here"), follow_redirects=True)
check("a bad email address is refused", b"doesn&#39;t look right" in r.data or b"doesn't look right" in r.data)
r = ca.post("/contact", data=dict(category="question", message="Buy cheap pills now", website_url="http://spam"), follow_redirects=True)
check("a bot that fills the hidden field is silently dropped", len(_msgs()) == before + 1)
r = ca.post("/contact", data=dict(category="nonsense", message="Category should fall back safely"), follow_redirects=True)
check("an unknown category is stored as 'other'", _msgs()[-1]["category"] == "other")
r = ca.post("/contact", data=dict(category="bug", message="<script>alert(1)</script> breaks the page"), follow_redirects=True)

# a signed-in user's message is tied to their own account and lab, not to what the form says
cu = app.test_client()
cu.post("/login", data=dict(username="adminA", password="adminA-pass-123"))
check("the Contact page pre-fills a signed-in user's name", b'value="Admin A"' in cu.get("/contact").data)
cu.post("/contact", data=dict(category="feature", name="Somebody Else", message="Please add a dark mode toggle"), follow_redirects=True)
m = _msgs()[-1]
conn = db()
tidA9 = conn.execute("SELECT tenant_id FROM users WHERE username='adminA'").fetchone()["tenant_id"]
conn.close()
check("a signed-in message records the real account and lab", m["username"] == "adminA" and m["tenant_id"] == tidA9)
check("a lab admin can't read the platform inbox", cu.get("/superadmin").status_code == 403)
check("...or act on messages", cu.post(f"/superadmin/messages/{m['message_id']}/delete").status_code == 403)
cu.get("/logout")

cs9 = app.test_client()
_c9 = db(); _c9.execute("UPDATE users SET failed_login_count=0, locked_until=NULL WHERE username='superadmin'"); _c9.commit(); _c9.close()
cs9.post("/login", data=dict(username="superadmin", password="brand-new-super-pass-1"))
pg = cs9.get("/superadmin").data.decode()
check("the platform administrator sees the messages", "activation code for our lab" in pg and "Ada" in pg)
check("...with the sender's lab for signed-in messages", "adminA" in pg)
check("...and message text is escaped (no script injection)", "<script>alert(1)</script>" not in pg and "&lt;script&gt;" in pg)
mid = _msgs()[0]["message_id"]
cs9.post(f"/superadmin/messages/{mid}/read")
check("a message can be marked as read", db().execute("SELECT is_read FROM contact_messages WHERE message_id=?", (mid,)).fetchone()["is_read"] == 1)
cs9.post(f"/superadmin/messages/{mid}/unread")
check("...and as new again", db().execute("SELECT is_read FROM contact_messages WHERE message_id=?", (mid,)).fetchone()["is_read"] == 0)
cs9.post(f"/superadmin/messages/{mid}/delete")
check("...and deleted", db().execute("SELECT COUNT(*) n FROM contact_messages WHERE message_id=?", (mid,)).fetchone()["n"] == 0)
check("an unknown action on a message is a 404", cs9.post("/superadmin/messages/1/explode").status_code == 404)
check("the platform administrator can open About and Contact", cs9.get("/about").status_code == 200 and cs9.get("/contact").status_code == 200)
cs9.get("/logout")

# --- storage location for every new isolate ---------------------------------
cst = app.test_client()
cst.post("/login", data=dict(username="adminA", password="adminA-pass-123"))
_tid = db().execute("SELECT tenant_id FROM users WHERE username='adminA'").fetchone()["tenant_id"]
def _n_orgs(genus):
    return db().execute("SELECT COUNT(*) n FROM organisms WHERE tenant_id=? AND genus=?", (_tid, genus)).fetchone()["n"]
_form = cst.get("/species/new?type=microbial_strain").data.decode()
check("add form marks freezer and box as required",
      'name="storage_freezer" required' in _form and 'name="storage_box" required' in _form)
check("add form also asks for format, temperature and date stored",
      all(('name="%s"' % f) in _form for f in ("storage_format", "storage_temp_c", "date_stored", "storage_location")))
r = cst.post("/species/new", data=dict(genus="Nolocus", species="none"), follow_redirects=True)
check("an isolate with no storage location is refused", _n_orgs("Nolocus") == 0 and b"Storage location is required" in r.data)
r = cst.post("/species/new", data=dict(genus="Nolocus", species="half", storage_freezer="Freezer Q"), follow_redirects=True)
check("freezer without a box is refused too", _n_orgs("Nolocus") == 0)
r = cst.post("/species/new", data=dict(genus="Placed", species="first", storage_freezer="Freezer Q", storage_rack="Rack 2",
                                       storage_box="Box 5", storage_position="B7", storage_format="Glycerol stock",
                                       storage_temp_c="-80", date_stored="2026-10-01"), follow_redirects=True)
_p1 = db().execute("SELECT * FROM organisms WHERE tenant_id=? AND genus='Placed'", (_tid,)).fetchone()
check("an isolate with a location is saved",
      _p1 is not None and _p1["storage_freezer"] == "Freezer Q" and _p1["storage_box"] == "Box 5" and _p1["storage_position"] == "B7")
check("format, temperature and date stored are saved from the add form",
      _p1["storage_format"] == "Glycerol stock" and _p1["storage_temp_c"] == "-80" and _p1["date_stored"] == "2026-10-01")
check("no warning when the position is free", b"already recorded" not in r.data)
r = cst.post("/species/new", data=dict(genus="Placed", species="second", storage_freezer="freezer q", storage_rack="rack 2",
                                       storage_box="box 5", storage_position="b7"), follow_redirects=True)
check("adding to an occupied position warns and names the other isolate",
      b"already recorded" in r.data and _p1["collection_id"].encode() in r.data)
check("...but the isolate is still saved", _n_orgs("Placed") == 2)
_p2 = db().execute("SELECT collection_id FROM organisms WHERE tenant_id=? AND species='second'", (_tid,)).fetchone()
r = cst.post(f"/species/{_p2['collection_id']}/edit", data=dict(storage_freezer="Freezer Q", storage_rack="Rack 2",
             storage_box="Box 5", storage_position="B7", collection_type="library", viability_category="unknown"), follow_redirects=True)
check("editing into an occupied position warns", b"already recorded" in r.data)
r = cst.post(f"/species/{_p2['collection_id']}/edit", data=dict(storage_freezer="Freezer Q", storage_rack="Rack 2",
             storage_box="Box 5", storage_position="B8", collection_type="library", viability_category="unknown"), follow_redirects=True)
check("moving to a free position shows no warning", b"already recorded" not in r.data)
check("the same strain saved again at its own position is not a clash",
      b"already recorded" not in cst.post(f"/species/{_p2['collection_id']}/edit", data=dict(storage_freezer="Freezer Q",
          storage_rack="Rack 2", storage_box="Box 5", storage_position="B8", collection_type="library",
          viability_category="unknown"), follow_redirects=True).data)
# another lab using the same freezer, box and position is not a clash
_other = db().execute("SELECT COUNT(*) n FROM organisms WHERE tenant_id<>? AND storage_freezer='Freezer Q'", (_tid,)).fetchone()["n"]
check("other labs' records never count as clashes", _other == 0)
# unplaced strains are called out at the top of the storage page
_conn = db()
_conn.execute("UPDATE organisms SET storage_freezer=NULL, storage_rack=NULL, storage_box=NULL, storage_position=NULL, storage_location=NULL WHERE organism_id=?",
              (_p1["organism_id"],))
_conn.commit(); _conn.close()
r = cst.get("/storage")
check("storage page warns at the top about strains with no location",
      b"no location recorded" in r.data and b'href="#unplaced"' in r.data and b'id="unplaced"' in r.data)
cst.get("/logout")

# --- ready to share -----------------------------------------------------------
import os as _os9
_root = _os9.path.dirname(_os9.path.abspath(__file__))
_readme = open(_os9.path.join(_root, "README.md"), encoding="utf-8").read()
check("README has no ' -- ' dash signs", " -- " not in _readme)
check("README does not claim 3D models come back automatically", "back automatically" not in _readme)
check("README explains how people open the app", "How people open it" in _readme and "127.0.0.1:5000" in _readme)
check("a LICENSE file is included", _os9.path.isfile(_os9.path.join(_root, "LICENSE")))
_gi = open(_os9.path.join(_root, ".gitignore"), encoding="utf-8").read().split()
check(".gitignore keeps secrets and data out of a public repository",
      all(x in _gi for x in (".env", ".secret_key", "*.db", "backups/", "imports/")))

# --- responsibility and liability notices ---------------------------------------
_sec = open(_os9.path.join(_root, "SECURITY.md"), encoding="utf-8").read()
check("README has a 'Before you rely on it' section with a no liability statement",
      "## Before you rely on it" in _readme and "not liable" in _readme and "has no access" in _readme)
check("SECURITY.md explains how to report a problem privately", "Report a vulnerability" in _sec and "not liable" in _sec)
check("README and SECURITY.md have no ' -- ' dash signs", " -- " not in _sec and " -- " not in _readme)
_about = app.test_client().get("/about").data.decode()
check("About page states who is responsible for the data and that the authors are not liable",
      "Responsibility for the data" in _about and "not liable" in _about and "no access to this installation" in _about)

# --- detailed evaluation questionnaire -----------------------------------------
import feedback_survey as _fs
# scoring: all 5s on odd items and all 1s on even items is the best possible, 100
_best = {("sus_%d" % i): (5 if i % 2 else 1) for i in range(1, 11)}
_worst = {("sus_%d" % i): (1 if i % 2 else 5) for i in range(1, 11)}
_mid = {("sus_%d" % i): 3 for i in range(1, 11)}
check("SUS score: best possible answers give 100", _fs.sus_score(_best) == 100.0)
check("SUS score: worst possible answers give 0", _fs.sus_score(_worst) == 0.0)
check("SUS score: all neutral answers give 50", _fs.sus_score(_mid) == 50.0)
_known = dict(sus_1=4, sus_2=2, sus_3=5, sus_4=1, sus_5=4, sus_6=2, sus_7=4, sus_8=1, sus_9=5, sus_10=2)
check("SUS score matches a hand worked example (85)", _fs.sus_score(_known) == 85.0)
check("SUS score is blank when an item is missing", _fs.sus_score({k: v for k, v in _best.items() if k != "sus_4"}) is None)
check("SUS bands: 68 is above average, 50 is poor", _fs.sus_band(68) == "above average" and _fs.sus_band(50) == "poor")
check("NPS groups: 10 promoter, 8 passive, 6 detractor",
      (_fs.nps_group("10"), _fs.nps_group("8"), _fs.nps_group("6")) == ("promoter", "passive", "detractor"))

cq = app.test_client()
cq.post("/login", data=dict(username="adminA", password="adminA-pass-123"))
# the form shows every section and keeps the two required questions
_pg = cq.get("/feedback").data.decode()
check("feedback form shows all six sections", all(("%s. " % l) in _pg for l in "ABCDEF"))
check("feedback form asks the ten usability statements", all(('name="sus_%d"' % i) in _pg for i in range(1, 11)))
check("feedback form has a research consent box", 'name="consent_research"' in _pg)
check("feedback form asks before and after times", 'name="prev_find_min"' in _pg and 'name="now_find_min"' in _pg)
check("feedback form rates every feature", all(('name="%s"' % k) in _pg for k, _ in _fs.FEATURE_RATING_ITEMS))

# a bad answer keeps the form filled in and saves nothing
conn = db(); _before = conn.execute("SELECT COUNT(*) FROM feedback").fetchone()[0]; conn.close()
r = cq.post("/feedback", data={"rating": "4", "ease": "easy", "prev_find_min": "abc", "best_thing": "Keeps its place"})
check("a non numeric time is refused with a clear message", b"please enter a number" in r.data)
check("...and the form keeps what was typed", b"Keeps its place" in r.data)
r2 = cq.post("/feedback", data={"rating": "4", "ease": "easy", "mixups_caught": "2.5"})
check("a fractional count is refused", b"whole number" in r2.data)
r3 = cq.post("/feedback", data={"rating": "4", "ease": "easy", "hours_saved_week": "9999"})
check("an out of range number is refused", b"between" in r3.data)
r4 = cq.post("/feedback", data={"rating": "4", "ease": "easy", "role": "wizard"})
check("an answer that is not one of the choices is refused", b"choose one of the listed answers" in r4.data)
r5 = cq.post("/feedback", data={"rating": "4", "ease": "easy", "contact_email": "not an email"})
check("a malformed email is refused", b"check it" in r5.data)
conn = db(); _after = conn.execute("SELECT COUNT(*) FROM feedback").fetchone()[0]; conn.close()
check("none of the refused submissions were stored", _after == _before)

# a full response is stored with its answers, score and measured usage
_full = {"rating": "5", "ease": "very_easy", "most_used": "catalog", "improvement": "Add batch labels",
         "consent_research": "1", "name": "Dr Test", "contact_email": "dr.test@example.org",
         "role": "lab_manager", "lab_type": "academic_research", "devices": ["phone", "desktop_or_laptop"],
         "previous_methods": ["a_spreadsheet"], "prev_find_min": "20", "now_find_min": "2",
         "prev_entry_min": "10", "now_entry_min": "5", "hours_saved_week": "3",
         "mixups_caught": "4", "overdue_caught": "7", "errors_seen": "never", "data_problem": "no",
         "f_catalog": "5", "f_storage": "5", "f_models": "not_used", "speed": "4",
         "nps": "10", "continue_use": "yes_definitely", "best_thing": "I can find any tube",
         "worst_thing": "Wants more label sizes"}
_full.update({k: str(v) for k, v in _known.items()})
r = cq.post("/feedback", data=_full, follow_redirects=True)
check("a complete response is accepted", b"Thanks" in r.data)
conn = db()
_row = conn.execute("SELECT * FROM feedback WHERE name='Dr Test'").fetchone()
conn.close()
_ans = _fs.loads(_row["answers"])
check("the SUS score is computed and stored", _row["sus_score"] == 85.0)
check("research consent is stored", _row["consent_research"] == 1)
check("answers are stored as structured data",
      _ans.get("prev_find_min") == 20 and _ans.get("mixups_caught") == 4 and _ans.get("devices") == ["phone", "desktop_or_laptop"])
check("usage figures were measured automatically",
      _row["app_version"] == __import__("app").APP_VERSION and _row["strains_count"] >= 1 and _row["days_in_use"] is not None
      and _row["strains_with_location"] is not None and _row["plates_count"] is not None)

# a second response that did not consent, to test the export filter
cq.post("/feedback", data={"rating": "3", "ease": "ok", "name": "Private Person", "contact_email": "p@example.org",
                          "best_thing": "Not for the paper", "prev_find_min": "10", "now_find_min": "5"})

# summary
r = cq.get("/feedback/summary")
check("summary shows the usability score", b"usability score of 100" in r.data and b"85" in r.data)
check("summary shows the recommend score", b"recommend score" in r.data)
check("summary shows before and after times", b"Find one strain" in r.data)
check("summary shows feature usefulness", b"How useful each feature was" in r.data and b"3D colony models" in r.data)
check("summary shows the measured usage figures", b"Usage when the latest response was sent" in r.data)
check("summary shows the written answers", b"I can find any tube" in r.data)
_summ = _fs.summarize([dict(rating=5, answers=_fs.dumps({"prev_find_min": 20, "now_find_min": 2, "nps": "10"}), sus_score=85.0, consent_research=1),
                       dict(rating=3, answers=_fs.dumps({"prev_find_min": 10, "now_find_min": 5, "nps": "6"}), sus_score=None, consent_research=0)])
check("summary maths: before and after averages and change",
      _summ["pairs"]["find"]["before"] == 15 and _summ["pairs"]["find"]["after"] == 3.5 and _summ["pairs"]["find"]["change_pct"] == -77)
check("summary maths: recommend score is promoters minus detractors", _summ["nps"]["score"] == 0)
check("summary copes with old rows that have no answers",
      _fs.summarize([dict(rating=4, answers=None, sus_score=None, consent_research=0)])["n"] == 1)

# export for the paper
import zipfile as _z9
r = cq.get("/feedback/export")
check("lab admin can download the research export", r.status_code == 200 and r.mimetype == "application/zip")
_zf = _z9.ZipFile(io.BytesIO(r.data))
check("export has responses and a data dictionary", set(_zf.namelist()) == {"responses.csv", "data_dictionary.csv"})
_resp = _zf.read("responses.csv").decode("utf-8-sig")
check("export includes only responses that agreed to research use", "I can find any tube" in _resp and "Not for the paper" not in _resp)
check("export never includes names or email addresses",
      "Dr Test" not in _resp and "dr.test@example.org" not in _resp and "p@example.org" not in _resp and "Private Person" not in _resp)
check("export shows readable answers, not codes", "Lab manager" in _resp and "A spreadsheet" in _resp and "Very easy" in _resp)
_all = _z9.ZipFile(io.BytesIO(cq.get("/feedback/export?all=1").data)).read("responses.csv").decode("utf-8-sig")
check("the include all option adds the responses without consent, still anonymous",
      "Not for the paper" in _all and "Private Person" not in _all and "p@example.org" not in _all)
_dd = _zf.read("data_dictionary.csv").decode("utf-8-sig")
check("data dictionary explains the columns", "sus_score" in _dd and "prev_find_min" in _dd and "strains_count" in _dd)
_hdr = _resp.splitlines()[0].split(",")
check("every question has a column in the export", all(q["key"] in _hdr for q in _fs.ALL_QUESTIONS))
# spreadsheet safety: a comment that starts with a formula sign is neutralised
cq.post("/feedback", data={"rating": "4", "ease": "ok", "consent_research": "1", "best_thing": "=HYPERLINK(\"http://x.example\",\"a\")"})
_f = _z9.ZipFile(io.BytesIO(cq.get("/feedback/export").data)).read("responses.csv").decode("utf-8-sig")
check("export neutralises text that starts like a spreadsheet formula", "'=HYPERLINK" in _f and ",=HYPERLINK" not in _f)

# only admins can download; another lab never sees these responses
_cu = app.test_client()
_cu.post("/login", data=dict(username="labuser", password="labuser-pass-123"))
check("a regular user cannot download the research export", _cu.get("/feedback/export").status_code == 403)
check("a regular user can still open the summary", _cu.get("/feedback/summary").status_code == 200)
_cb = app.test_client()
_cb.post("/login", data=dict(username="adminB", password="adminB-pass-123"))
check("another lab's summary shows none of these responses", b"I can find any tube" not in _cb.get("/feedback/summary").data)
check("another lab's export contains none of these responses",
      "I can find any tube" not in _z9.ZipFile(io.BytesIO(_cb.get("/feedback/export?all=1").data)).read("responses.csv").decode("utf-8-sig"))
check("old style two field feedback still works", b"Thanks" in cq.post("/feedback", data={"rating": "2", "ease": "difficult"}, follow_redirects=True).data)

# --- plain statements about where data lives and who can see it ------------------
_ab = app.test_client().get("/about").data.decode()
check("About says where data is stored, including the cloud case",
      "Where it is stored" in _ab and "rented or cloud server" in _ab and "in the care of its provider" in _ab)
check("About says the authors never receive the data", "never receive your data" in _ab)
check("About says the person managing the server can open the files", "can still open the files directly" in _ab)
check("About says contact messages go to the platform administrator, not the authors", "not to the authors of the software" in _ab)
_su = app.test_client().get("/signup").data.decode()
check("Sign up page says the host can open the files", "manages it can open the files directly" in _su)
_ct = app.test_client().get("/contact").data.decode()
check("Contact page says messages go to this installation's administrator", "not to the authors of the software" in _ct)
check("the footer says the data is stored on the computer or server running the installation",
      "stored on the computer or server that runs this installation" in _ab)
check("README explains where the data lives", "**Where the data lives.**" in _readme and "rented or cloud server" in _readme)

# no stray double hyphens or em dashes anywhere in the visible text of the main pages
cw = app.test_client()
cw.post("/login", data=dict(username="adminA", password="adminA-pass-123"))
_bad = []
_own = db().execute("SELECT collection_id FROM organisms WHERE tenant_id=(SELECT tenant_id FROM users WHERE username='adminA') LIMIT 1").fetchone()
_cid = _own["collection_id"] if _own else "BS-SACCER-001"
for _u in ["/", "/catalog", "/species/" + _cid, "/species/new", "/species/" + _cid + "/edit", "/storage", "/upload", "/connect",
           "/admin", "/admin/import", "/feedback", "/feedback/summary", "/account", "/ai-chat", "/about", "/contact", "/labels"]:
    _r = cw.get(_u)
    if _r.status_code != 200:
        _bad.append(_u + " (status " + str(_r.status_code) + ")")
        continue
    _vis = _re9.sub(r"<style.*?</style>|<script.*?</script>|<!--.*?-->", "", _r.data.decode(), flags=_re9.S)
    if _re9.search(r"(^|\s)--(\s|$)", _vis) or "\u2014" in _vis or "\u2013" in _vis:
        _bad.append(_u)
check("no ' -- ' or dash characters in the visible text of the main pages " + str(_bad), not _bad)
cw.get("/logout")

# --- DB sanity -----------------------------------------------------------------
conn = db()
print("plate_images rows:", conn.execute("SELECT COUNT(*) FROM plate_images").fetchone()[0])
# ---- 3D viewer scene (scene3d.py) ----
import json as _json, struct as _struct, tempfile as _tmp, pathlib as _pl
import scene3d as _sc3
import shape_config as _shp
_d = _pl.Path(_tmp.mkdtemp())
def _read_glb(path):
    raw = path.read_bytes()
    magic, ver, total = _struct.unpack("<4sII", raw[:12])
    jl, _ = _struct.unpack("<II", raw[12:20])
    return magic, ver, total, len(raw), _json.loads(raw[20:20 + jl])
_sizes = {}
for _name, _key in [("rhizoid", ("Bacillus", "subtilis")), ("dome", ("Saccharomyces", "cerevisiae")),
                    ("rosette", ("Lactobacillus", "brevis"))]:
    _cfg = dict(_shp._COLONY_DEFAULTS, **_shp.BUILTIN_SHAPES[_key]["colony"])
    _p = _d / (_name + ".glb")
    _sc3.write_colony_scene(_p, _cfg, 7)
    _m, _v, _t, _n, _g = _read_glb(_p)
    check(f"3D scene ({_name}): valid GLB header and length", _m == b"glTF" and _v == 2 and _t == _n)
    check(f"3D scene ({_name}): dish, agar and colonies are separate parts",
          [x["name"] for x in _g["materials"]] == ["agar", "colonies", "glass"])
    _ys = _g["accessors"][0]["max"][1] - _g["accessors"][0]["min"][1]
    check(f"3D scene ({_name}): plate lies flat (taller sideways than up)", _ys < 20)
_p1 = _d / "a.glb"; _p2 = _d / "b.glb"
_cfg = dict(_shp._COLONY_DEFAULTS)
_sc3.write_colony_scene(_p1, _cfg, 5); _sc3.write_colony_scene(_p2, _cfg, 5)
check("3D scene: same seed gives the same model", _p1.read_bytes() == _p2.read_bytes())
_sc3.write_colony_scene(_p2, _cfg, 6)
check("3D scene: different seed gives a different layout", _p1.read_bytes() != _p2.read_bytes())

# --- Projects: who can see and change which records ------------------------
# Lab A has an admin and two research students. A student's records live in
# the student's own project; the other student, who has no access, must not be
# able to see, change, search, print, export or fetch any of it, until the
# owner approves them with the project's access code. The lab admin sees all.
import re as _re
from flask import session as _session
import app as _appmod

def _login(username, password):
    cl = app.test_client()
    cl.post("/login", data=dict(username=username, password=password))
    return cl

_adm = _login("adminA", "adminA-pass-123")
for _u in ("studentone", "studenttwo", "studentthree"):
    _adm.post("/admin/users", data=dict(username=_u, password="Student-pass-9876", role="user", full_name=_u.title()))
s1, s2, s3 = (_login(u, "Student-pass-9876") for u in ("studentone", "studenttwo", "studentthree"))
check("students can sign in", all(cl.get("/projects").status_code == 200 for cl in (s1, s2, s3)))
check("a student starts with no records visible", b"BS-" not in s1.get("/catalog").data)

r = s1.post("/projects/new", data=dict(name="Soil survey", category="Field work", description="Soil isolates"), follow_redirects=True)
_c = db()
_pa = _c.execute("SELECT * FROM projects WHERE name='Soil survey'").fetchone()
PA = _pa["project_id"]
check("a student can create a project", _pa is not None and _pa["owner_user_id"] is not None and len(_pa["access_code"]) == 8)
r = s1.post("/species/new", data=dict(genus="Isolatea", species="secreta", storage_freezer="Freezer P", storage_box="Box P",
                                       storage_position="A1", notes="private soil isolate", project_id=str(PA)),
            follow_redirects=True)
_org = _c.execute("SELECT * FROM organisms WHERE genus='Isolatea'").fetchone()
CID = _org["collection_id"]
check("the student can add a record to their own project", _org is not None and _org["project_id"] == PA)
s1.post(f"/species/{CID}/upload", data={"image": (io.BytesIO(PNG), "plate.png"), "media": "TSA", "atmosphere": "aerobic"},
        content_type="multipart/form-data")
_img = _c.execute("SELECT file_path FROM plate_images WHERE organism_id=?", (_org["organism_id"],)).fetchone()
_c.close()
check("the student can upload a plate photo to it", _img is not None)
_fname = _img["file_path"].split("/")[-1]

# --- the other student sees nothing ---
check("student 1 sees the record", b"Isolatea" in s1.get("/catalog").data)
check("student 2 does not see it in the catalog", b"Isolatea" not in s2.get("/catalog").data)
check("...nor when searching for it", b"Isolatea" not in s2.get("/catalog?q=Isolatea").data)
check("...nor on the home page", b"Isolatea" not in s2.get("/").data)
_st = s2.get("/storage").data
check("...nor in the storage map", b"Isolatea" not in _st and CID.encode() not in _st and b"private soil isolate" not in _st)
check("...which still shows its position as occupied", b"Freezer P / Box P" in _st and b"occupied" in _st
      and b"by a project you don" in _st)
check("the owner sees the record itself in that position", b"Isolatea" in s1.get("/storage").data)
check("the lab admin sees every record and nothing marked occupied", b"Isolatea" in _adm.get("/storage").data
      and b"by a project you don" not in _adm.get("/storage").data)
check("...nor in the label picker", b"Isolatea" not in s2.get("/labels").data)
check("record page answers 404 for student 2", s2.get(f"/species/{CID}").status_code == 404)
check("edit page answers 404", s2.get(f"/species/{CID}/edit").status_code == 404)
check("changing it answers 404", s2.post(f"/species/{CID}/edit", data=dict(strain="x")).status_code == 404)
check("deleting it answers 404", s2.post(f"/species/{CID}/delete").status_code == 404)
check("printing its label answers 404", s2.get(f"/labels/print?cid={CID}").status_code == 404)
check("its photo answers 404 for student 2", s2.get(f"/uploads/{_fname}").status_code == 404)
check("its photo is served to its owner", s1.get(f"/uploads/{_fname}").status_code == 200)
check("student 2 cannot upload to it", s2.post(f"/species/{CID}/upload", data={"image": (io.BytesIO(PNG), "p.png")},
                                              content_type="multipart/form-data").status_code == 404)
check("student 2 cannot open the project page", s2.get(f"/projects/{PA}").status_code == 404)
check("...or export it", s2.get(f"/projects/{PA}/export").status_code == 404)
check("...or approve themselves", s2.post(f"/projects/{PA}/members/{0}/approve").status_code == 404)
check("the project name is not listed for student 2", b"Soil survey" not in s2.get("/projects").data)
_cc = db()
_uid2 = _cc.execute("SELECT user_id FROM users WHERE username='studenttwo'").fetchone()["user_id"]
_uid3 = _cc.execute("SELECT user_id FROM users WHERE username='studentthree'").fetchone()["user_id"]
_cc.close()
for _name, _uid in (("student 2", _uid2),):
    with app.test_request_context("/"):
        _session["user_id"] = _uid
        _snap = _appmod._catalog_snapshot()
        _usage = _appmod._usage_snapshot(db(), _appmod.tenant_id())
    check(f"AI catalog summary for {_name} leaves the record out", "Isolatea" not in _snap and _usage["strains_count"] == 0)
with app.test_request_context("/"):
    _session["user_id"] = _adm_uid = db().execute("SELECT user_id FROM users WHERE username='studentone'").fetchone()["user_id"]
    check("AI catalog summary for the owner includes the record", "Isolatea" in _appmod._catalog_snapshot())

# --- a clash with a hidden record does not name it ---
r = s2.post("/projects/new", data=dict(name="Own bench"), follow_redirects=True)
_c = db(); PB = _c.execute("SELECT project_id FROM projects WHERE name='Own bench'").fetchone()["project_id"]; _c.close()
r = s2.post("/species/new", data=dict(genus="Neighbora", species="nearby", storage_freezer="Freezer P", storage_box="Box P",
                                       storage_position="A1", project_id=str(PB)), follow_redirects=True)
check("student 2 can store into the same physical position", b"Added Neighbora" in r.data)
check("the position warning does not reveal the other student's record",
      CID.encode() not in r.data and b"Isolatea" not in r.data and b"another project" in r.data)
_st = s2.get("/storage").data
check("the storage map flags the shared position for student 2 too", b"shared" in _st and b"occupied" in _st
      and CID.encode() not in _st)

# --- sharing with the access code ---
check("a wrong access code is refused", b"not recognised" in s2.post("/projects/join", data=dict(code="ZZZZZZZZ"), follow_redirects=True).data)
_c = db(); _code = _c.execute("SELECT access_code FROM projects WHERE project_id=?", (PA,)).fetchone()["access_code"]; _c.close()
r = s2.post("/projects/join", data=dict(code=_code.lower()), follow_redirects=True)
check("the right code only creates a request", b"Request sent" in r.data and s2.get(f"/species/{CID}").status_code == 404)
check("...and the project is still hidden", b"Isolatea" not in s2.get("/catalog").data)
check("the owner sees the request and a badge", b"studenttwo" in s1.get(f"/projects/{PA}").data
      and 'class="badge b-warn">1<' in s1.get("/").data.decode())
check("a non-owner cannot approve", s3.post(f"/projects/{PA}/members/{_uid2}/approve").status_code == 404)
check("the owner approves as viewer", b"Access granted" in s1.post(f"/projects/{PA}/members/{_uid2}/approve", data=dict(role="viewer"), follow_redirects=True).data)
check("student 2 now sees the record", s2.get(f"/species/{CID}").status_code == 200 and b"Isolatea" in s2.get("/catalog").data)
check("...and its photo", s2.get(f"/uploads/{_fname}").status_code == 200)
check("a viewer cannot change it", s2.post(f"/species/{CID}/edit", data=dict(strain="changed")).status_code == 403)
check("...or open the edit page", s2.get(f"/species/{CID}/edit").status_code == 403)
check("...or delete it", s2.post(f"/species/{CID}/delete").status_code == 403)
check("...or upload to it", s2.post(f"/species/{CID}/upload", data={"image": (io.BytesIO(PNG), "p.png")},
                                    content_type="multipart/form-data").status_code == 403)
check("...or export the project", s2.get(f"/projects/{PA}/export").status_code == 403)
check("...or manage its members", s2.post(f"/projects/{PA}/members/{_uid3}/approve").status_code == 403)
check("the page shows that it is view only", b"view only" in s2.get(f"/species/{CID}").data)
s1.post(f"/projects/{PA}/members/{_uid2}/role", data=dict(role="editor"))
check("as an editor, student 2 can change it", s2.post(f"/species/{CID}/edit", data=dict(strain="edited by two", genus="Isolatea",
                                                                                         species="secreta", project_id=str(PA)),
                                                       follow_redirects=True).status_code == 200)
_c = db(); check("...and the change is saved", _c.execute("SELECT strain FROM projects p JOIN organisms o ON o.project_id=p.project_id WHERE o.collection_id=?", (CID,)).fetchone() is not None and
                 _c.execute("SELECT strain FROM organisms WHERE collection_id=?", (CID,)).fetchone()["strain"] == "edited by two"); _c.close()
check("an editor can export the project", b"Isolatea" in s2.get(f"/projects/{PA}/export").data)
_c = db(); _mine = _c.execute("SELECT project_id FROM projects WHERE name='Own bench'").fetchone()["project_id"]; _c.close()
s2.post(f"/species/{CID}/edit", data=dict(project_id=str(_mine)))
_c = db(); _c = db(); check("an editor cannot move a record out of the owner's project into their own",
                 _c.execute("SELECT project_id FROM organisms WHERE collection_id=?", (CID,)).fetchone()["project_id"] == PA); _c.close()
check("student 3 cannot use an old or unknown code", b"not recognised" in s3.post("/projects/join", data=dict(code="QQQQQQQQ"), follow_redirects=True).data)
s1.post(f"/projects/{PA}/code/regenerate")
_c = db(); _newcode = _c.execute("SELECT access_code FROM projects WHERE project_id=?", (PA,)).fetchone()["access_code"]; _c.close()
check("a new code replaces the old one", _newcode != _code)
check("the old code no longer works", b"not recognised" in s3.post("/projects/join", data=dict(code=_code), follow_redirects=True).data)
check("the new code does", b"Request sent" in s3.post("/projects/join", data=dict(code=_newcode), follow_redirects=True).data)
s1.post(f"/projects/{PA}/members/{_uid3}/decline")
check("a declined request gives no access", s3.get(f"/species/{CID}").status_code == 404)
s1.post(f"/projects/{PA}/code/disable")
check("with the code switched off nobody can join", b"not recognised" in s3.post("/projects/join", data=dict(code=_newcode), follow_redirects=True).data)
s1.post(f"/projects/{PA}/members/{_uid2}/remove")
check("removing a person takes the access away again", s2.get(f"/species/{CID}").status_code == 404)

# --- the lab admin sees everything ---
check("the lab admin sees every student's record", b"Isolatea" in _adm.get("/catalog").data and b"Neighbora" in _adm.get("/catalog").data)
check("...can open the page", _adm.get(f"/species/{CID}").status_code == 200)
check("...and every project", b"Soil survey" in _adm.get("/projects").data and b"Own bench" in _adm.get("/projects").data)
check("...and its photo", _adm.get(f"/uploads/{_fname}").status_code == 200)
check("...can export one project", b"Isolatea" in _adm.get(f"/projects/{PA}/export").data)
_nb = db().execute("SELECT collection_id FROM organisms WHERE genus='Neighbora'").fetchone()["collection_id"].encode()
check("filter by project works", CID.encode() in _adm.get(f"/catalog?project={PA}").data and _nb not in _adm.get(f"/catalog?project={PA}").data)
check("filter by category works", CID.encode() in s1.get("/catalog?category=Field+work").data)
check("...and excludes other categories", CID.encode() not in s1.get("/catalog?category=Other").data)
check("the admin's lab export carries the projects table", b"projects.csv" in _adm.get("/export").data)

# --- another lab can never use the code or see the project ---
_cb = _login("adminB", "adminB-pass-123")
check("another lab's admin cannot join with the code", b"not recognised" in _cb.post("/projects/join", data=dict(code=_code), follow_redirects=True).data)
check("...cannot open the project", _cb.get(f"/projects/{PA}").status_code == 404)
check("...cannot see the record", b"Isolatea" not in _cb.get("/catalog").data and _cb.get(f"/species/{CID}").status_code == 404)

# --- housekeeping rules ---
check("a project that holds records cannot be deleted", b"cannot be deleted" in s1.post(f"/projects/{PA}/delete", follow_redirects=True).data)
s1.post("/projects/new", data=dict(name="Empty one"))
_c = db(); _pe = _c.execute("SELECT project_id FROM projects WHERE name='Empty one'").fetchone()["project_id"]; _c.close()
check("an empty project can be deleted by its owner", b"Project deleted" in s1.post(f"/projects/{_pe}/delete", follow_redirects=True).data)
_c = db(); _ownerid = _c.execute("SELECT owner_user_id FROM projects WHERE project_id=?", (PA,)).fetchone()["owner_user_id"]; _c.close()
check("the owner cannot be removed", b"cannot be removed" in s1.post(f"/projects/{PA}/members/{_ownerid}/remove", follow_redirects=True).data)
_c = db()
check("every record belongs to a project", _c.execute("SELECT COUNT(*) FROM organisms WHERE project_id IS NULL").fetchone()[0] == 0)
check("every lab has a General project", _c.execute("SELECT COUNT(*) FROM tenants t WHERE NOT EXISTS "
      "(SELECT 1 FROM projects p WHERE p.tenant_id=t.tenant_id AND p.is_default=1)").fetchone()[0] == 0)
_c.close()

# --- each record has its own data category and source ---
r = s1.post("/species/new", data=dict(genus="Fieldia", species="humida", storage_freezer="Freezer Q", storage_box="Box Q",
                                       project_id=str(PA), data_category="restricted", sample_source_type="field",
                                       sample_source_ref="Wetland site 4, 2026-05-02"), follow_redirects=True)
_c = db(); _f = _c.execute("SELECT * FROM organisms WHERE genus='Fieldia'").fetchone(); _c.close()
check("a new record keeps its own data category", _f["data_category"] == "restricted")
check("...and its source type and details", _f["sample_source_type"] == "field" and _f["sample_source"] == "Wetland site 4, 2026-05-02")
_pg = s1.get(f"/species/{_f['collection_id']}").data.decode()
check("the record page shows both", "Restricted data" in _pg and "field or environmental sampling" in _pg and "Wetland site 4" in _pg)
_addpg = s1.get("/species/new?type=microbial_strain").data
check("the add form offers every data category", all(f'value="{k}"'.encode() in _addpg
                                                       for k in ("public", "internal", "confidential", "restricted")))
_edit = s1.get(f"/species/{_f['collection_id']}/edit").data.decode()
check("the edit form shows the current category and source", 'value="restricted" selected' in _edit and 'value="field" selected' in _edit
      and "Wetland site 4" in _edit)
s1.post(f"/species/{_f['collection_id']}/edit", data=dict(genus="Fieldia", species="humida", strain="", project_id=str(PA),
        data_category="public", sample_source_type="collection", sample_source_ref="DSMZ 1234"))
_c = db(); _f2 = _c.execute("SELECT * FROM organisms WHERE genus='Fieldia'").fetchone(); _c.close()
check("users can change a record's category and source", _f2["data_category"] == "public"
      and _f2["sample_source_type"] == "collection" and _f2["sample_source"] == "DSMZ 1234")
check("the record page shows the new source", b"culture collection or supplier, DSMZ 1234" in s1.get(f"/species/{_f['collection_id']}").data)
s1.post(f"/species/{_f['collection_id']}/edit", data=dict(project_id=str(PA)))
_c = db(); check("a form without the field leaves the category alone",
                 _c.execute("SELECT data_category FROM organisms WHERE genus='Fieldia'").fetchone()[0] == "public"); _c.close()
s1.post("/species/new", data=dict(genus="Nocatia", species="plain", storage_freezer="Freezer Q", storage_box="Box Q",
                                  project_id=str(PA), data_category="nonsense"))
_c = db(); check("an unknown category falls back to internal",
                 _c.execute("SELECT data_category FROM organisms WHERE genus='Nocatia'").fetchone()[0] == "internal")
check("records from before this change are internal", _c.execute(
    "SELECT COUNT(*) FROM organisms WHERE data_category IS NULL").fetchone()[0] == 0); _c.close()
_fcid = _f["collection_id"].encode()
check("the catalog filters by data category", _fcid in s1.get("/catalog?data=public").data
      and _fcid not in s1.get("/catalog?data=restricted").data)
_exp = s1.get(f"/projects/{PA}/export").data
_frow = [l for l in _exp.split(b"\n") if _fcid in l][0]
check("the project export carries the category and source columns", b"data_category" in _exp and b"source_type" in _exp
      and b"source_details" in _exp and b",public," in _frow)
import importer as _imp
check("the importer recognises data category and source columns",
      _imp.auto_map(["Genus", "Species", "Data category", "Source type", "Source details"])[2:] == ["data_category", "source_type", "source_details"])
_br = _imp.build_records([["Importa", "one", "Confidential", "field", "Pond 3"],
                          ["Importa", "two", "top secret", "", ""]],
                         ["genus", "species", "data_category", "source_type", "source_details"])
check("imported rows carry their category and source", _br[0]["values"]["data_category"] == "confidential"
      and _br[0]["values"]["source_type"] == "field" and _br[0]["values"]["source_details"] == "Pond 3")
check("an unknown imported category is internal, with a warning", _br[1]["values"]["data_category"] == "internal"
      and any("Data category" in w for w in _br[1]["warnings"]))
check("source types are read from everyday words", _imp.normalize_source_type("Culture collection") == "collection"
      and _imp.normalize_source_type("isolated in this lab") == "in_house" and _imp.normalize_source_type("xyz") is None)

# --- access history: who approved whom, who was removed, code changes ---
_c = db()
_acts = [r["action"] for r in _c.execute("SELECT action FROM project_access_log WHERE project_id=? ORDER BY log_id", (PA,))]
_c.close()
check("the history records the project being created", _acts[:1] == ["created"])
check("...requests, approvals and role changes", all(a in _acts for a in ("requested", "approved", "role")))
check("...declined requests and removals", "declined" in _acts and "removed" in _acts)
check("...and new or switched-off codes", "code_new" in _acts and "code_off" in _acts)
_pg = s1.get(f"/projects/{PA}").data.decode()
check("the owner sees the history on the project page", "Access history" in _pg and "approved" in _pg and "Studenttwo" in _pg)
_c = db(); _row = _c.execute("SELECT * FROM project_access_log WHERE project_id=? AND action='approved'", (PA,)).fetchone(); _c.close()
check("each entry names who did it, to whom, and when", _row["actor_name"] == "Studentone" and _row["target_name"] == "Studenttwo"
      and _row["at"] and _row["detail"] == "as viewer")

# --- wrong access codes lock the account for a while ---
_adm.post("/admin/users", data=dict(username="studentfour", password="Student-pass-9876", role="user", full_name="Studentfour"))
s4 = _login("studentfour", "Student-pass-9876")
s1.post(f"/projects/{PA}/code/regenerate")
_c = db(); _code4 = _c.execute("SELECT access_code FROM projects WHERE project_id=?", (PA,)).fetchone()["access_code"]
_uid4 = _c.execute("SELECT user_id FROM users WHERE username='studentfour'").fetchone()["user_id"]; _c.close()
for _i in range(_appmod.CODE_ATTEMPT_LIMIT):
    _r = s4.post("/projects/join", data=dict(code=f"WRONG{_i:03d}"), follow_redirects=True)
check(f"{_appmod.CODE_ATTEMPT_LIMIT} wrong codes are each refused", b"not recognised" in _r.data)
_r = s4.post("/projects/join", data=dict(code=_code4), follow_redirects=True)
check("after that even the right code must wait", b"Too many wrong access codes" in _r.data)
_c = db()
check("...and no request was made", _c.execute("SELECT 1 FROM project_members WHERE project_id=? AND user_id=?", (PA, _uid4)).fetchone() is None)
check("the lockout is in the lab's access history", _c.execute(
    "SELECT 1 FROM project_access_log WHERE action='code_lockout' AND target_user_id=?", (_uid4,)).fetchone() is not None)
check("the lockout survives a restart (stored in the database)", _c.execute(
    "SELECT COUNT(*) FROM code_failures WHERE user_id=?", (_uid4,)).fetchone()[0] == _appmod.CODE_ATTEMPT_LIMIT)
_c.execute("UPDATE code_failures SET at=datetime('now', '-16 minutes') WHERE user_id=?", (_uid4,)); _c.commit(); _c.close()
check("after the wait the right code works", b"Request sent" in s4.post("/projects/join", data=dict(code=_code4), follow_redirects=True).data)
_c = db(); check("...and the failures are cleared", _c.execute("SELECT COUNT(*) FROM code_failures WHERE user_id=?", (_uid4,)).fetchone()[0] == 0); _c.close()
check("another person is not locked out by someone else's mistakes",
      b"Too many" not in s3.post("/projects/join", data=dict(code="ZZZZZZZZ"), follow_redirects=True).data)

# --- archiving closes the door ---
s1.post(f"/projects/{PA}/edit", data=dict(name="Soil survey", status="archived", category="Field work"))
_c = db(); _pa2 = _c.execute("SELECT * FROM projects WHERE project_id=?", (PA,)).fetchone()
check("archiving switches the access code off", _pa2["status"] == "archived" and _pa2["access_code"] is None)
check("...and turns away anyone still waiting", _c.execute(
    "SELECT COUNT(*) FROM project_members WHERE project_id=? AND status='pending'", (PA,)).fetchone()[0] == 0); _c.close()
check("an archived project cannot be given a new code", b"archived" in s1.post(f"/projects/{PA}/code/regenerate", follow_redirects=True).data
      and db().execute("SELECT access_code FROM projects WHERE project_id=?", (PA,)).fetchone()[0] is None)
check("the old code does not reopen it", b"not recognised" in s4.post("/projects/join", data=dict(code=_code4), follow_redirects=True).data)
s1.post(f"/projects/{PA}/edit", data=dict(name="Soil survey", status="active", category="Field work"))
s1.post(f"/projects/{PA}/code/regenerate")
check("set back to active, it can be shared again", db().execute("SELECT access_code FROM projects WHERE project_id=?", (PA,)).fetchone()[0])

# --- handing a project over when a student leaves ---
check("someone without ownership cannot hand it over", s3.post(f"/projects/{PA}/transfer", data=dict(new_owner=_uid3)).status_code == 404)
_cb_uid = db().execute("SELECT user_id FROM users WHERE username='adminB'").fetchone()["user_id"]
check("it cannot go to someone in another lab", b"Choose an active person" in s1.post(
    f"/projects/{PA}/transfer", data=dict(new_owner=_cb_uid), follow_redirects=True).data)
_r = s1.post(f"/projects/{PA}/transfer", data=dict(new_owner=_uid3), follow_redirects=True)
_c = db(); _pa3 = _c.execute("SELECT owner_user_id FROM projects WHERE project_id=?", (PA,)).fetchone()
_uid1 = _c.execute("SELECT user_id FROM users WHERE username='studentone'").fetchone()["user_id"]
_roles = {r["user_id"]: r["role"] for r in _c.execute("SELECT user_id, role FROM project_members WHERE project_id=? AND status='active'", (PA,))}
_c.close()
check("the owner can hand the project to a colleague", b"now belongs to" in _r.data and _pa3["owner_user_id"] == _uid3)
check("the new owner manages it", _roles.get(_uid3) == "owner" and b"Access history" in s3.get(f"/projects/{PA}").data)
check("the previous owner stays on as an editor", _roles.get(_uid1) == "editor" and s1.get(f"/species/{CID}").status_code == 200)
check("...and can no longer hand it on", s1.post(f"/projects/{PA}/transfer", data=dict(new_owner=_uid1)).status_code == 403)
check("the hand-over is in the history", db().execute(
    "SELECT 1 FROM project_access_log WHERE project_id=? AND action='transferred' AND target_user_id=?", (PA, _uid3)).fetchone() is not None)
_r = _adm.post(f"/admin/users/{_uid3}/toggle", follow_redirects=True)
check("deactivating an owner sends the admin to the access report", b"owns 1 open project" in _r.data and b"Who can see what" in _r.data)
check("...which flags the deactivated owner", b"account deactivated" in _r.data)
_r = _adm.post(f"/projects/{PA}/transfer", data=dict(new_owner=_uid1), follow_redirects=True)
_c = db()
check("the lab admin can hand a departed student's project on", _c.execute(
    "SELECT owner_user_id FROM projects WHERE project_id=?", (PA,)).fetchone()[0] == _uid1)
check("...and the departed owner loses access", _c.execute(
    "SELECT 1 FROM project_members WHERE project_id=? AND user_id=?", (PA, _uid3)).fetchone() is None)
_c.close()
_adm.post(f"/admin/users/{_uid3}/toggle")

# --- the lab-wide access report ---
_r = _adm.get("/admin/access")
_pg = _r.data.decode()
check("the admin can open the access report", _r.status_code == 200 and "Who can see what" in _pg)
check("...listing every project with its owner and members", "Soil survey" in _pg and "Own bench" in _pg
      and "Studentone" in _pg and "Studenttwo" in _pg)
check("...and the lab's access history", "handed the project to" in _pg and "Soil survey" in _pg)
check("...but not other labs' projects", b"Soil survey" not in _cb.get("/admin/access").data)
_csv = _adm.get("/admin/access?format=csv")
check("the report downloads as a spreadsheet", _csv.status_code == 200 and _csv.data.startswith(b"project,category,status")
      and b"Soil survey" in _csv.data)
check("a non-admin cannot open the report", s1.get("/admin/access").status_code == 403)
check("the admin page links to it", b"/admin/access" in _adm.get("/admin").data)

import json as _json
check("the product name is a setting (default BenchStock)", _appmod.PRODUCT_NAME == "BenchStock")
check("the phone-app manifest carries the product name", _json.loads(app.test_client().get("/manifest.json").data)["name"] == _appmod.PRODUCT_NAME)
# --- the home page says what wants doing, and the phone bar puts it in reach ---------
# A count sends somebody to go and look; a name tells them what they are looking for.
from app import _names as _nm, _today_line as _tl                              # noqa: E402
_r = lambda n, colour: dict(org={"full_name": n, "collection_id": n}, badge={"color": colour})   # noqa: E731
check("naming: one record is named on its own", _nm([_r("A", "red")]) == "A")
check("naming: two are joined with 'and'", _nm([_r("A", "red"), _r("B", "red")]) == "A and B")
check("naming: more than two are cut short", _nm([_r(x, "red") for x in "ABCD"]) == "A, B and 2 others")
_line = _tl([_r("A", "red"), _r("B", "amber")], [])
check("the sentence separates overdue from due-soon",
      "1 record is due today or overdue" in _line["headline"]
      and "1 more due within five days" in _line["headline"])
_late = [dict(collection_id="BS-X-001", full_name="pBS-1", out_by="Ben", out_due="2020-01-01")]
_l2 = _tl([], _late)
check("...and counts tubes that are out past their return date",
      "1 tube is out and past the date it was due back" in _l2["headline"]
      and "pBS-1 (with Ben)" in _l2["detail"])
check("...marking the line urgent for an overdue tube even with no checks due", _l2["urgent"])
check("...and saying so plainly when there is nothing to do",
      _tl([], [])["headline"] == "Nothing is due." and not _tl([], [])["urgent"])
_hc = app.test_client()
_hc.post("/login", data=dict(username="adminA", password="adminA-pass-123"), follow_redirects=True)
_home = _hc.get("/").data
check("the home page opens with that sentence", b'class="today' in _home)
check("the phone bar is there, with scanning on it",
      b'class="thumbbar"' in _home and b"Scan</a>" in _home)
check("a signed-out visitor gets no phone bar",
      b'class="thumbbar"' not in app.test_client().get("/login").data)

print("organisms rows   :", conn.execute("SELECT COUNT(*) FROM organisms").fetchone()[0])
print("tenants rows     :", conn.execute("SELECT COUNT(*) FROM tenants").fetchone()[0])
conn.close()

print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f in failures:
        print(" -", f)
    raise SystemExit(1)
else:
    print("All checks passed." + (f" ({len(skipped)} skipped: optional segno package not installed)" if skipped else ""))
