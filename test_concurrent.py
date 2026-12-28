"""Tests for several people using the app at the same moment.

A lab runs one installation for everybody, so two people pressing Save in the
same second is normal. Before 5.5.1 they could be handed the same new ID and
one of them lost the record. Each test here starts its clients together on a
barrier, so they really do overlap.

Run with:  python test_concurrent.py
"""
import atexit
import os
import shutil
import sqlite3
import tempfile
import threading
import time

_TEST_DATA = tempfile.mkdtemp(prefix="bs-concurrent-test-")
os.environ["APP_DATA_DIR"] = _TEST_DATA
os.environ.setdefault("ADMIN_USERNAME", "superadmin")
os.environ.setdefault("ADMIN_PASSWORD", "concurrent-test-super-1")
atexit.register(shutil.rmtree, _TEST_DATA, True)

import app as core                     # noqa: E402

core.app.config["TESTING"] = True
core.app.config["REQUIRE_ACTIVATION_CODE_OVERRIDE"] = False
core.init_db_if_needed()
failures = []
PEOPLE = 6


def check(label, condition):
    print(f"{label:72s} -> {'OK' if condition else 'FAIL'}")
    if not condition:
        failures.append(label)


def one(sql, args=()):
    conn = core.db()
    row = conn.execute(sql, args).fetchone()
    conn.close()
    return row


def client(u, p):
    c = core.app.test_client()
    c.post("/login", data=dict(username=u, password=p))
    return c


def together(work, n=PEOPLE):
    """Run work(i) in n threads that all start at the same moment."""
    barrier = threading.Barrier(n)
    out = [None] * n

    def go(i):
        barrier.wait()
        try:
            out[i] = work(i)
        except Exception as e:                       # noqa: BLE001 - the point is to report it
            out[i] = f"{type(e).__name__}: {e}"

    threads = [threading.Thread(target=go, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return out


core.app.test_client().post("/signup", data=dict(lab_name="Busy Lab", username="pi", password="Pi-pass-2026xyz",
                                                 full_name="Dr Pi"))
P = one("SELECT project_id FROM projects")[0]
STORE = dict(storage_freezer="-80 A", storage_box="Box 1")

# --- the database is set up to wait its turn ----------------------------------------------------------------------
conn = core.db()
check("the database reads and writes at the same time (write-ahead logging)",
      conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal")
check("a save waits for a busy database instead of giving up at once",
      conn.execute("PRAGMA busy_timeout").fetchone()[0] >= 10000)
conn.close()

# --- six people adding the same species at once -------------------------------------------------------------------
codes = together(lambda i: client("pi", "Pi-pass-2026xyz").post(
    "/species/new", data=dict(record_type="microbial_strain", project_id=str(P), genus="Bacillus", species="subtilis",
                              strain=f"isolate {i}", **STORE)).status_code)
saved = one("SELECT COUNT(*) FROM organisms WHERE genus='Bacillus'")[0]
check(f"{PEOPLE} people adding the same species at once: every record is saved", saved == PEOPLE)
check("...and nobody gets an error page", all(c == 302 for c in codes))
ids = [r[0] for r in core.db().execute("SELECT collection_id FROM organisms WHERE genus='Bacillus'")]
check("...each with its own ID, numbered without gaps", sorted(ids) == sorted(f"BS-BACSUB-{n:03d}" for n in range(1, PEOPLE + 1)))

# --- six people adding records of a type numbered by code ---------------------------------------------------------
codes = together(lambda i: client("pi", "Pi-pass-2026xyz").post(
    "/species/new", data=dict(record_type="plasmid", project_id=str(P), name=f"pBS-{i}", **STORE)).status_code)
plasmids = [r[0] for r in core.db().execute("SELECT collection_id FROM organisms WHERE record_type='plasmid'")]
check(f"{PEOPLE} people adding plasmids at once: every record is saved, each with its own ID",
      len(plasmids) == PEOPLE and len(set(plasmids)) == PEOPLE and all(c == 302 for c in codes))

# --- six people adding sequencing records at once -----------------------------------------------------------------
codes = together(lambda i: client("pi", "Pi-pass-2026xyz").post(
    "/sequences/new", data=dict(project_id=str(P), title=f"Run {i}", seq_type="genome")).status_code)
seqs = [r[0] for r in core.db().execute("SELECT seq_id FROM sequence_records")]
check(f"{PEOPLE} people adding sequencing records at once: all saved with their own numbers",
      len(seqs) == PEOPLE and len(set(seqs)) == PEOPLE and all(c == 302 for c in codes))

# --- six people splitting one record into aliquots at once --------------------------------------------------------
CID = sorted(ids)[0]
conn = core.db()
fid = conn.execute("INSERT INTO storage_freezers (tenant_id, name) VALUES (1, 'Freezer 9')").lastrowid
conn.execute("INSERT INTO storage_boxes (tenant_id, freezer_id, name, rows, cols) VALUES (1,?,'Box 9',9,9)", (fid,))
conn.commit()
box = conn.execute("SELECT box_id FROM storage_boxes WHERE name='Box 9'").fetchone()[0]
conn.close()
codes = together(lambda i: client("pi", "Pi-pass-2026xyz").post(
    f"/species/{CID}/aliquots", data=dict(count="2", amount="50", storage_box_id=str(box),
                                          positions=f"{'ABCDEFGHI'[i]}1, {'ABCDEFGHI'[i]}2")).status_code)
numbers = [r[0] for r in core.db().execute("SELECT number FROM record_aliquots")]
check(f"{PEOPLE} people splitting one record at once: every aliquot gets its own number",
      len(numbers) == 2 * PEOPLE and len(set(numbers)) == 2 * PEOPLE)

# --- saving while a long import holds the database ----------------------------------------------------------------
# An import is one transaction, so a save landing mid-import has to wait. Before
# the fix it gave up after 5 seconds and the person lost what they typed.
me = client("pi", "Pi-pass-2026xyz")        # sign in first: signing in writes, so it would wait too
holder_ready = threading.Event()
release = threading.Event()


def hold_the_database():
    conn = sqlite3.connect(core.DB_PATH, timeout=30)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE tenants SET name = name")        # a write, so the write lock is held
    assert conn.in_transaction
    holder_ready.set()
    release.wait(25)
    conn.rollback()
    conn.close()


t = threading.Thread(target=hold_the_database, daemon=True)
t.start()
if not holder_ready.wait(5):
    raise SystemExit("the test could not hold the database open")
done = {}


def save_meanwhile():
    start = time.time()
    try:
        _save_now(start)
    except Exception as e:                           # noqa: BLE001 - a refused save must be reported, not silent
        done["code"], done["waited"] = f"{type(e).__name__}: {e}", time.time() - start


def _save_now(start):
    r = me.post("/species/new", data=dict(record_type="microbial_strain", project_id=str(P), genus="Escherichia",
                                          species="coli", strain="waited its turn", storage_box_id=str(box),
                                          storage_position="I9"))
    done["code"], done["waited"] = r.status_code, time.time() - start


saver = threading.Thread(target=save_meanwhile)
saver.start()
time.sleep(7)                                   # longer than the old 5 second limit
check("a save during a long import is still waiting after 7 seconds, not refused", not done)
release.set()
saver.join(20)
t.join(5)
check("...and goes through once the import finishes",
      done.get("code") == 302 and one("SELECT 1 FROM organisms WHERE strain='waited its turn'"))
check("...having waited for it rather than failing", done.get("waited", 0) > 6)

print()
if failures:
    print(f"{len(failures)} check(s) failed:")
    for f in failures:
        print("  -", f)
    raise SystemExit(1)
print("All checks passed.")
