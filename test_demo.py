"""Checks for the public demo mode (BS_DEMO=1). Runs in its own temporary data
folder, because the demo deletes and rebuilds everything it finds there.

    python test_demo.py
"""
import os
import shutil
import sys
import tempfile

tmp = tempfile.mkdtemp(prefix="bs-demo-")
os.environ.update(APP_DATA_DIR=tmp, BS_DEMO="1", BS_DEMO_RESET_HOURS="6")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app as A      # noqa: E402
import demo          # noqa: E402

failures = []


def check(label, ok):
    print(f"{label:62s} -> {'OK' if ok else 'FAIL'}")
    if not ok:
        failures.append(label)


A.app.config["TESTING"] = True
A.start_up()
c = A.app.test_client()

conn = A.db()
n_records = conn.execute("SELECT COUNT(*) FROM organisms").fetchone()[0]
n_aliquots = conn.execute("SELECT COUNT(*) FROM record_aliquots").fetchone()[0]
n_boxes = conn.execute("SELECT COUNT(*) FROM storage_boxes").fetchone()[0]
kinds = {r[0] for r in conn.execute("SELECT DISTINCT record_type FROM organisms")}
placed = conn.execute("SELECT COUNT(*) FROM organisms WHERE storage_position IS NOT NULL "
                      "AND storage_position<>''").fetchone()[0]
first = conn.execute("SELECT collection_id FROM organisms ORDER BY organism_id").fetchone()[0]
conn.close()

check("demo: the lab is built with records in it", n_records >= 8)
check("demo: more than one kind of record, not only strains", len(kinds) >= 3)
check("demo: tubes are in named positions in real boxes", placed >= 8 and n_boxes == 2)
check("demo: one record is split into aliquots", n_aliquots == 3)

check("demo: the sign-in page shows the demo account", demo.DEMO_PASSWORD.encode() in c.get("/login").data)
r = c.post("/login", data=dict(username=demo.DEMO_USERNAME, password=demo.DEMO_PASSWORD),
           follow_redirects=True)
check("demo: the demo account signs in", r.status_code == 200)
check("demo: the banner warns that data is wiped", b"Do not enter real data" in r.data)

# The landing page panel is the first thing a visitor reads, so the demo has work in flight.
_home = c.get("/").data
check("demo: the landing page shows projects on the go", b"Projects on the go" in _home
      and b"Spoilage survey, dry store" in _home and b"%" in _home)

# A visitor clicking into a project should find the supervision side working, not
# four empty sections.
_pid = A.db().execute("SELECT project_id FROM projects WHERE name LIKE 'Spoilage%'").fetchone()[0]
_proj = c.get(f"/projects/{_pid}").data
check("demo: the project carries a plan", b"Does shelf height change what grows there?" in _proj)
check("demo: ...assignments, with one late and one done", b"Streak the 12 dry store isolates" in _proj
      and b"late" in _proj and b"milestone" in _proj)
check("demo: ...and a word between supervisor and student", b"Three heights is thin" in _proj)

for path in ["/", "/catalog", "/storage", "/scan", f"/species/{first}"]:
    check(f"demo: {path} renders", c.get(path).status_code == 200)

# What a shared public account must not be able to do.
for path, method in [("/account", "get"), ("/contact", "get"), ("/admin/users", "post"),
                     ("/admin/lab-name", "post"), ("/admin/join-code/regenerate", "post")]:
    r = getattr(c, method)(path, follow_redirects=True)
    check(f"demo: {path} is blocked", b"available in the public demo" in r.data)
r = c.get("/signup", follow_redirects=True)
check("demo: sign-up is off", b"Sign-up is off in the public demo" in r.data)
check("demo: uploads are capped at 8 MB", A.app.config["MAX_CONTENT_LENGTH"] == 8 * 1024 * 1024)
check("demo: a new lab needs no activation code, since sign-up is off anyway",
      A.app.config.get("REQUIRE_ACTIVATION_CODE_OVERRIDE") is False)

# A reset throws away whatever a visitor did. This is the promise on the banner,
# so it is worth testing rather than assuming.
c.post("/species/new", data=dict(record_type="microbial_strain", genus="Visitor", species="added"))
demo.build(A)
conn = A.db()
gone = conn.execute("SELECT COUNT(*) FROM organisms WHERE genus='Visitor'").fetchone()[0] == 0
again = conn.execute("SELECT COUNT(*) FROM organisms").fetchone()[0]
one_lab = conn.execute("SELECT COUNT(*) FROM tenants").fetchone()[0]
conn.close()
check("demo: a reset removes what visitors added", gone)
check("demo: ...and rebuilds the same lab, not a second one",
      again == n_records and one_lab == 1)

shutil.rmtree(tmp, ignore_errors=True)
print()
if failures:
    print(f"{len(failures)} FAILURE(S)")
    raise SystemExit(1)
print("All demo checks passed.")
