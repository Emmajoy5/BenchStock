"""Tests for supervision: a plan the student writes, assignments a supervisor sets,
and comments on both.

Run with:  python test_supervision.py
Uses a temporary data folder, so it never touches a real installation.
"""
import atexit
import os
import shutil
import tempfile
from datetime import date, timedelta

_TEST_DATA = tempfile.mkdtemp(prefix="bs-supervision-test-")
os.environ["APP_DATA_DIR"] = _TEST_DATA
os.environ.setdefault("ADMIN_USERNAME", "superadmin")
os.environ.setdefault("ADMIN_PASSWORD", "supervision-test-super-1")
os.environ.pop("ANTHROPIC_API_KEY", None)
atexit.register(shutil.rmtree, _TEST_DATA, True)

import app as core                     # noqa: E402

core.app.config["TESTING"] = True
core.app.config["REQUIRE_ACTIVATION_CODE_OVERRIDE"] = False
core.init_db_if_needed()
failures = []

YESTERDAY = (date.today() - timedelta(days=1)).isoformat()
NEXT_WEEK = (date.today() + timedelta(days=7)).isoformat()


def check(label, condition):
    print(f"{label:70s} -> {'OK' if condition else 'FAIL'}")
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


def run(sql, args=()):
    conn = core.db()
    conn.execute(sql, args)
    conn.commit()
    conn.close()


# --- a lab: a supervisor, two students, and somebody who may only look -----------------
client().post("/signup", data=dict(lab_name="Microbiology Teaching Lab", username="supervisor",
                                   password="Super-pass-2026xyz", full_name="Dr Ayo"))
sup = client("supervisor", "Super-pass-2026xyz")
for u, name in (("tunde", "Tunde Bello"), ("zainab", "Zainab Musa"), ("onlooker", "Chidi Eze")):
    sup.post("/admin/users", data=dict(username=u, password="Member-pass-9876", role="user", full_name=name))
stu = client("tunde", "Member-pass-9876")
other = client("zainab", "Member-pass-9876")
look = client("onlooker", "Member-pass-9876")

# The supervisor owns the project; one student works in it, one only reads it.
sup.post("/projects/new", data=dict(name="Dry store spoilage, MSc project"))
P = one("SELECT project_id FROM projects WHERE name LIKE 'Dry store%'")["project_id"]
TID = one("SELECT tenant_id FROM projects WHERE project_id=?", (P,))["tenant_id"]
ids = {u: one("SELECT user_id FROM users WHERE username=?", (u,))["user_id"]
       for u in ("tunde", "zainab", "onlooker")}
run("INSERT INTO project_members (project_id, user_id, role, status) VALUES (?,?,'editor','active')",
    (P, ids["tunde"]))
run("INSERT INTO project_members (project_id, user_id, role, status) VALUES (?,?,'viewer','active')",
    (P, ids["onlooker"]))

# --- the plan -------------------------------------------------------------------------
# The student writes the study out. It is one statement, rewritten as the study changes,
# rather than a diary: the diary is the progress list.
r = stu.post(f"/projects/{P}/plan", data=dict(
    aim="Find out which spoilage organisms live in the dry store.",
    question="Does shelf height change what grows there?",
    approach="Swab three shelves at three heights, monthly, for four months.\n\nPlate on MRS and PDA.",
    outputs="A short report and a set of identified isolates.",
    starts_on=date.today().isoformat(), ends_on=NEXT_WEEK), follow_redirects=True)
check("a student can write the plan", b"Plan saved" in r.data)
page = sup.get(f"/projects/{P}").data
check("...and the supervisor reads it on the project page",
      b"Does shelf height change what grows there?" in page and b"Swab three shelves" in page)
check("...with the paragraph breaks kept", b"Plate on MRS and PDA" in page)
check("...and who wrote it", b"Tunde Bello" in page)

r = stu.post(f"/projects/{P}/plan", data=dict(aim="Narrowed to the flour shelves."),
             follow_redirects=True)
check("rewriting the plan replaces it rather than piling up",
      one("SELECT COUNT(*) c FROM project_plan WHERE project_id=?", (P,))["c"] == 1
      and one("SELECT aim FROM project_plan WHERE project_id=?", (P,))["aim"] == "Narrowed to the flour shelves.")
r = stu.post(f"/projects/{P}/plan", data=dict(aim="x", starts_on="next March"), follow_redirects=True)
check("a date that is not a date is refused", b"year-month-day" in r.data)
r = stu.post(f"/projects/{P}/plan", data=dict(aim="x", starts_on=NEXT_WEEK, ends_on=YESTERDAY),
             follow_redirects=True)
check("...as is an end before the start", b"end date is before the start" in r.data)
check("a viewer cannot write the plan",
      look.post(f"/projects/{P}/plan", data=dict(aim="mine now")).status_code == 403)
check("somebody with no part in the project cannot even see it",
      other.get(f"/projects/{P}").status_code == 404)

# --- assignments ----------------------------------------------------------------------
r = sup.post(f"/projects/{P}/tasks", data=dict(
    title="Streak the 12 dry store isolates for purity", assigned_to=str(ids["tunde"]),
    due_on=YESTERDAY, detail="One plate each, MRS, 30 degrees."), follow_redirects=True)
check("the supervisor can set work", b"Assignment added" in r.data)
T = one("SELECT task_id FROM project_tasks ORDER BY task_id DESC")["task_id"]
r = sup.post(f"/projects/{P}/tasks", data=dict(title="Hand in the first draft", assigned_to=str(ids["tunde"]),
                                               due_on=NEXT_WEEK, is_milestone="1"), follow_redirects=True)
check("...and mark one a milestone", b"milestone" in r.data)
r = stu.post(f"/projects/{P}/tasks", data=dict(title="Order MRS agar", assigned_to=str(ids["tunde"])),
             follow_redirects=True)
check("a student can add work of their own", b"Order MRS agar" in r.data)
check("...and the form puts their own name in by default",
      b'value="%d" selected' % ids["tunde"] in stu.get(f"/projects/{P}").data)
r = sup.post(f"/projects/{P}/tasks", data=dict(title=""), follow_redirects=True)
check("an assignment with no title is refused", b"Give the assignment a title" in r.data)
r = sup.post(f"/projects/{P}/tasks", data=dict(title="x", assigned_to=str(ids["zainab"])),
             follow_redirects=True)
check("work cannot be given to somebody outside the project", b"not on this project" in r.data)
check("a viewer cannot set work",
      look.post(f"/projects/{P}/tasks", data=dict(title="do my washing up")).status_code == 403)

# The person the work belongs to moves it along; nobody else's is theirs to move.
r = stu.post(f"/projects/{P}/tasks/{T}/state", data=dict(state="in progress"), follow_redirects=True)
check("the student moves their own work along",
      one("SELECT state FROM project_tasks WHERE task_id=?", (T,))["state"] == "in progress")
sup.post(f"/projects/{P}/tasks/{T}/state", data=dict(state="done"))
row = one("SELECT state, done_at FROM project_tasks WHERE task_id=?", (T,))
check("...and the supervisor can move any of it", row["state"] == "done")
check("...with the date it was finished kept", bool(row["done_at"]))
sup.post(f"/projects/{P}/tasks/{T}/state", data=dict(state="to do"))
check("...and reopening it clears that date",
      one("SELECT done_at FROM project_tasks WHERE task_id=?", (T,))["done_at"] is None)
check("a made-up state is refused",
      b"not one of the states" in sup.post(f"/projects/{P}/tasks/{T}/state", data=dict(state="nearly"),
                                           follow_redirects=True).data)
OWN = one("SELECT task_id FROM project_tasks WHERE title='Order MRS agar'")["task_id"]
check("a viewer cannot move somebody else's work",
      look.post(f"/projects/{P}/tasks/{OWN}/state", data=dict(state="done")).status_code == 403)

# The late one is on the student's home page, where it is hard to miss.
home = stu.get("/").data
check("the student's own work is on their home page", b"Your assignments" in home
      and b"Streak the 12 dry store isolates" in home)
check("...and a late one says so", b"late" in home)
check("...along with the rest of their own", b"Order MRS agar" in home
      and b"Hand in the first draft" in home)
check("the supervisor's home page is not filled with the student's work",
      b"Streak the 12 dry store isolates" not in sup.get("/").data)

# --- comments -------------------------------------------------------------------------
r = sup.post(f"/projects/{P}/comments", data=dict(body="Three heights is thin. Try five."),
             follow_redirects=True)
check("the supervisor can comment on the project", b"Three heights is thin" in r.data)
r = stu.post(f"/projects/{P}/comments", data=dict(body="Five it is, from next week."),
             follow_redirects=True)
check("...and the student can answer", b"Five it is" in r.data)
r = sup.post(f"/projects/{P}/comments", data=dict(task_id=str(T), body="Label the plates this time."),
             follow_redirects=True)
check("a comment can hang off one assignment", b"Label the plates this time" in r.data
      and one("SELECT task_id FROM project_comments ORDER BY comment_id DESC")["task_id"] == T)
r = look.post(f"/projects/{P}/comments", data=dict(body="Reading along."), follow_redirects=True)
check("a viewer can still say something", b"Reading along" in r.data)
check("an empty comment is refused",
      b"Write something first" in sup.post(f"/projects/{P}/comments", data=dict(body="   "),
                                           follow_redirects=True).data)
C = one("SELECT comment_id FROM project_comments WHERE body LIKE 'Five it is%'")["comment_id"]
check("one person cannot delete another's comment",
      look.post(f"/projects/{P}/comments/{C}/delete").status_code == 403)
check("...but you can delete your own",
      b"Comment removed" in stu.post(f"/projects/{P}/comments/{C}/delete", follow_redirects=True).data)
LOOK_C = one("SELECT comment_id FROM project_comments WHERE body LIKE 'Reading along%'")["comment_id"]
check("...and the supervisor can delete anybody's",
      b"Comment removed" in sup.post(f"/projects/{P}/comments/{LOOK_C}/delete", follow_redirects=True).data)

# Removing an assignment takes its comments with it, rather than leaving them orphaned.
before = one("SELECT COUNT(*) c FROM project_comments WHERE task_id=?", (T,))["c"]
sup.post(f"/projects/{P}/tasks/{T}/delete", follow_redirects=True)
check("removing an assignment takes its comments with it", before > 0
      and one("SELECT COUNT(*) c FROM project_comments WHERE task_id=?", (T,))["c"] == 0)
check("a student cannot remove an assignment",
      stu.post(f"/projects/{P}/tasks/{OWN}/delete").status_code == 403)

# --- an archived project is a closed book ---------------------------------------------
sup.post(f"/projects/{P}/edit", data=dict(name="Dry store spoilage, MSc project", status="archived"))
check("an archived project takes no new plan", stu.post(f"/projects/{P}/plan",
                                                        data=dict(aim="one more")).status_code == 403)
check("...no new assignments", sup.post(f"/projects/{P}/tasks", data=dict(title="x")).status_code == 403)
check("...and no new comments", sup.post(f"/projects/{P}/comments",
                                         data=dict(body="x")).status_code == 403)
check("...but it can still be read", sup.get(f"/projects/{P}").status_code == 200)
check("...and its work is off the home page", b"Order MRS agar" not in stu.get("/").data)

# Deleting a project takes its supervision with it rather than leaving loose rows behind.
sup.post(f"/projects/{P}/edit", data=dict(name="Dry store spoilage, MSc project", status="active"))
sup.post(f"/projects/{P}/delete", follow_redirects=True)
check("deleting the project clears its plan, work and comments",
      one("SELECT COUNT(*) c FROM project_plan WHERE project_id=?", (P,))["c"] == 0
      and one("SELECT COUNT(*) c FROM project_tasks WHERE project_id=?", (P,))["c"] == 0
      and one("SELECT COUNT(*) c FROM project_comments WHERE project_id=?", (P,))["c"] == 0)

if failures:
    print()
    print(f"{len(failures)} check(s) FAILED:")
    for f in failures:
        print("  -", f)
    raise SystemExit(1)
print("All checks passed.")
