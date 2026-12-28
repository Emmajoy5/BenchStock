"""Make a password reset link for anyone in a lab (run on the machine that hosts the app).

    python reset_password.py USERNAME

Prints a single-use link, valid for 24 hours, that lets the person choose a new
password. Useful when a lab has one administrator and that person is locked out,
or when nobody can reach the Admin page. Anyone who can run this already has the
app's files. The link is listed in the lab's password resets as "made on the
server". For the platform administrator, use reset_superadmin.py instead.
Respects APP_DATA_DIR and PUBLIC_BASE_URL like the app does.
"""
import os
import sys

from app import db, init_db_if_needed
import password_reset

if len(sys.argv) != 2:
    sys.exit("Usage: python reset_password.py USERNAME")
init_db_if_needed()
conn = db()
user = conn.execute("SELECT * FROM users WHERE username=?", (sys.argv[1],)).fetchone()
if user is None:
    sys.exit(f"No account is called \"{sys.argv[1]}\".")
if user["role"] == "superadmin":
    sys.exit("That is the platform administrator. Use reset_superadmin.py instead.")
if not user["is_active"] or user["pending_approval"]:
    sys.exit("That account is deactivated or still waiting for approval. Reactivate or approve it first.")
token = password_reset.make_link(conn, user, "server", minutes=password_reset.ADMIN_LINK_HOURS * 60)
conn.commit()
conn.close()
base = os.environ.get("PUBLIC_BASE_URL", "").strip() or "http://localhost:5000"
print(f"Reset link for {user['username']}, valid for {password_reset.ADMIN_LINK_HOURS} hours and usable once:\n")
print(password_reset.link_url(token, base=base))
if not os.environ.get("PUBLIC_BASE_URL"):
    print("\n(PUBLIC_BASE_URL is not set, so the address above may need changing to the one your lab uses.)")
