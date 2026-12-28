"""Load test: a lab with 50,000 records.

    python load_test.py [--records 50000] [--budget 2.0]

Builds a throwaway installation in a temporary folder: one lab, an
administrator, a student who can see one project of 5,000 records, 50,000
records spread over 20 projects and 400 boxes, with revival logs, accessions,
sequence records and environmental samples. Then it times the pages people use
most, as the administrator and as the student, and fails if any page takes
longer than the budget (seconds). Nothing touches a real database.
"""
import argparse
import os
import random
import shutil
import sys
import tempfile
import time
from datetime import date, timedelta

ap = argparse.ArgumentParser()
ap.add_argument("--records", type=int, default=50000)
ap.add_argument("--budget", type=float, default=2.0)
args = ap.parse_args()

DATA = tempfile.mkdtemp(prefix="bs-load-")
os.environ["APP_DATA_DIR"] = DATA
os.environ["ADMIN_USERNAME"] = "superadmin"
os.environ["ADMIN_PASSWORD"] = "load-test-super-1"

import app as core          # noqa: E402

core.app.config["TESTING"] = True
core.app.config["REQUIRE_ACTIVATION_CODE_OVERRIDE"] = False
core.init_db_if_needed()

c = core.app.test_client()
c.post("/signup", data=dict(lab_name="Large Department Lab", username="pi", password="Pi-pass-2026xyz"))
c.post("/admin/users", data=dict(username="stud", password="Student-pass-9876", role="user", full_name="Student"))

t0 = time.time()
conn = core.db()
tid = conn.execute("SELECT tenant_id FROM tenants WHERE name='Large Department Lab'").fetchone()[0]
pi = conn.execute("SELECT user_id FROM users WHERE username='pi'").fetchone()[0]
stud = conn.execute("SELECT user_id FROM users WHERE username='stud'").fetchone()[0]
projects = []
for n in range(20):
    cur = conn.execute("INSERT INTO projects (tenant_id, name, owner_user_id, category, status) VALUES (?,?,?,?, 'active')",
                       (tid, f"Project {n + 1:02d}", pi, random.choice(["Field work", "Thesis", "Teaching", "Grant"])))
    pid = cur.lastrowid
    projects.append(pid)
    conn.execute("INSERT INTO project_members (project_id, user_id, role, status) VALUES (?,?, 'owner', 'active')", (pid, pi))
conn.execute("INSERT INTO project_members (project_id, user_id, role, status) VALUES (?,?, 'editor', 'active')",
             (projects[0], stud))
genera = [("Pseudomonas", "fluorescens"), ("Bacillus", "subtilis"), ("Escherichia", "coli"),
          ("Streptomyces", "coelicolor"), ("Saccharomyces", "cerevisiae"), ("Lactobacillus", "plantarum"),
          ("Aspergillus", "niger"), ("Rhizobium", "leguminosarum"), ("Clostridium", "sporogenes"),
          ("Staphylococcus", "epidermidis")]
today = date.today()
rows = []
for i in range(args.records):
    g, s = genera[i % len(genera)]
    pid = projects[0] if i < args.records // 10 else projects[1 + i % 19]
    box = i // 100
    pos = f"{'ABCDEFGHIJ'[(i % 100) // 10]}{i % 10 + 1}"
    last = (today - timedelta(days=random.randint(0, 400))).isoformat()
    rows.append((tid, f"BS-LOAD-{i + 1:06d}", g, s, f"{g} {s}", f"strain {i + 1}", "library",
                 f"Freezer {1 + box // 100}", f"Rack {1 + (box // 10) % 10}", f"Box {box + 1}", pos,
                 "periodic" if i % 3 == 0 else "stable", 180 if i % 3 == 0 else None, last, pid,
                 random.choice(["public", "internal", "internal", "confidential"])))
conn.executemany("""INSERT INTO organisms (tenant_id, collection_id, genus, species, full_name, strain, collection_type,
                    storage_freezer, storage_rack, storage_box, storage_position, viability_category,
                    revival_interval_days, last_revival_date, project_id, data_category)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", rows)
ids = [r[0] for r in conn.execute("SELECT organism_id FROM organisms WHERE tenant_id=?", (tid,))]
conn.executemany("INSERT INTO revival_log (organism_id, tenant_id, revival_date, growth_success) VALUES (?,?,?, 'pass')",
                 [(oid, tid, (today - timedelta(days=random.randint(0, 400))).isoformat()) for oid in ids[::2]])
conn.executemany("INSERT INTO accessions (organism_id, tenant_id, culture_collection, accession_number) VALUES (?,?,?,?)",
                 [(oid, tid, "DSM", str(10000 + n)) for n, oid in enumerate(ids[::5])])
def insert_named(kind, code, n, name, values, project):
    cur = conn.execute("INSERT INTO organisms (tenant_id, collection_id, record_type, genus, species, full_name, "
                       "storage_freezer, storage_box, project_id) VALUES (?,?,?,?,?,?,?,?,?)",
                       (tid, f"BS-{code}-{n + 1:04d}", kind, "", "", name, "Freezer 9", f"Box {code} {n // 100}", project))
    conn.executemany("INSERT INTO record_values (organism_id, field_key, value) VALUES (?,?,?)",
                     [(cur.lastrowid, k, v) for k, v in values.items()])
    return cur.lastrowid


rnd = random.Random(7)
for n in range(2000):
    sid = insert_named("environmental_sample", "ENV", n, f"SOIL-{n:05d}",
                       dict(env_package="soil", collection_date="2026-04-01", geo_loc_name="Kenya:Nakuru"),
                       projects[n % 20])
    conn.execute("INSERT INTO record_links (tenant_id, from_id, to_id, relation) VALUES (?,?,?, 'isolated_from')",
                 (tid, ids[n * 7], sid))
    conn.execute("INSERT INTO sequence_records (tenant_id, project_id, title, seq_type, organism_id, sra_runs) "
                 "VALUES (?,?,?, 'genome', ?, ?)", (tid, projects[n % 20], f"Genome {n}", ids[n * 7],
                                                    f"SRR{1000000 + n}"))
for n in range(1000):          # plasmids of 3 to 9 kb and 3,000 primers, for the sequence search
    seq = "".join(rnd.choice("ACGT") for _ in range(rnd.randint(3000, 9000)))
    insert_named("plasmid", "PLS", n, f"pLOAD-{n}", dict(backbone="pET-28a(+)", sequence=seq), projects[n % 20])
for n in range(3000):
    insert_named("oligo", "OLI", n, f"P{n}", dict(sequence="".join(rnd.choice("ACGT") for _ in range(22))),
                 projects[n % 20])
conn.commit()
conn.close()
print(f"Built {args.records:,} strains, {len(ids) // 2:,} revival checks, 2,000 samples and sequence records, "
      f"1,000 plasmids and 3,000 primers in {time.time() - t0:.1f} s")

admin = core.app.test_client()
admin.post("/login", data=dict(username="pi", password="Pi-pass-2026xyz"))
student = core.app.test_client()
student.post("/login", data=dict(username="stud", password="Student-pass-9876"))

pages = [
    ("Home", "/"), ("All strains needing revival", "/revivals"), ("Catalog, page 1", "/catalog"), ("Catalog, page 200", "/catalog?page=200"),
    ("Catalog search 'subtilis'", "/catalog?q=subtilis"), ("Catalog filtered by project", f"/catalog?project={projects[3]}"),
    ("Catalog filter: confidential", "/catalog?data=confidential"), ("A record page", "/species/BS-LOAD-025000"),
    ("Storage map", "/storage"), ("Storage map, one box", "/storage?freezer=Freezer+3&box=Box+250"),
    ("Projects", "/projects"), ("Project page", f"/projects/{projects[3]}"), ("Sequence data", "/sequences"),
    ("Sequence search by run", "/sequences?q=SRR1001500"),
    ("Environmental samples", "/catalog?kind=environmental_sample"), ("Catalog search in type fields", "/catalog?q=pET-28a"),
    ("A plasmid page with its map", "/species/BS-PLS-0004"), ("A sample page with its isolate", "/species/BS-ENV-0001"),
    ("Sequence search, 22 bases, exact", "/sequence-search?q=ACGTTGCAGGTCAAGCTTGACC"),
    ("Sequence search, 22 bases, 2 mismatches", "/sequence-search?q=ACGTTGCAGGTCAAGCTTGACC&mismatches=2"),
    ("Label picker", "/labels"), ("Who can see what", "/admin/access"),
    ("Stock and tubes out", "/stock"), ("Freezer list for a breakdown", "/storage/report?freezer=Freezer+3"),
    ("Freezer list, one rack", "/storage/report?freezer=Freezer+3&rack=Rack+4"),
    ("Box check, choosing a box", "/scan/check"),
]
failures = []
MAX_PAGE_KB = 600          # a page that a phone on a slow connection can still load
print(f"\n{'Page':38s} {'admin':>8s} {'student':>8s} {'size':>8s}")
for label, url in pages:
    times, size = [], 0
    for who in (admin, student):
        t = time.time()
        r = who.get(url)
        times.append(time.time() - t)
        size = max(size, len(r.data))
        if r.status_code not in (200, 403, 404):
            failures.append(f"{label}: HTTP {r.status_code}")
    flag = "  SLOW" if max(times) > args.budget else ""
    if flag:
        failures.append(f"{label}: {max(times):.2f} s")
    if size > MAX_PAGE_KB * 1024:
        flag += "  LARGE"
        failures.append(f"{label}: {size // 1024} KB")
    print(f"{label:38s} {times[0]:7.2f}s {times[1]:7.2f}s {size // 1024:6d} KB{flag}")
t = time.time()
r = admin.get("/export")
print(f"{'Full lab export (ZIP)':38s} {time.time() - t:7.2f}s  ({len(r.data) / 1e6:.1f} MB)")
if time.time() - t > args.budget * 10:
    failures.append("export too slow")

shutil.rmtree(DATA, ignore_errors=True)
if failures:
    print("\nToo slow or failed:", "; ".join(failures))
    sys.exit(1)
print(f"\nEvery page answered within {args.budget:g} s at {args.records:,} records.")
