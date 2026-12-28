"""Reset the platform superadmin's password (run on the machine that hosts the app).

    python reset_superadmin.py

Use this if the one-time password printed at first start was lost. Anyone who can
run it already has access to the app's files, so it asks for nothing else. It
changes only the superadmin's password (and clears any sign-in lockout and
switches off two-step sign-in, for a lost phone); labs,
accounts and data are untouched. Respects APP_DATA_DIR like the app does.
"""
import getpass
import sys

from app import db, init_db_if_needed, reset_superadmin_password, _password_problem

init_db_if_needed()
pw1 = getpass.getpass("New superadmin password: ")
pw2 = getpass.getpass("Repeat it: ")
if pw1 != pw2:
    sys.exit("The two passwords differ. Nothing was changed.")
conn = db()
row = conn.execute("SELECT username FROM users WHERE role='superadmin' LIMIT 1").fetchone()
if row is None:
    sys.exit("No superadmin account exists yet.")
problem = _password_problem(pw1, row["username"])
if problem:
    sys.exit(f"{problem} Nothing was changed.")
username = reset_superadmin_password(conn, pw1)
conn.close()
print(f"Done. Log in as \"{username}\" with the new password.")
