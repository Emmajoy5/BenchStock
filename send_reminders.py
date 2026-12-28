"""Daily housekeeping: reminder emails and the recycle bin.

    python send_reminders.py             # what cron runs once a day
    python send_reminders.py --dry-run   # print today's lists, send nothing
    python send_reminders.py --now LAB   # send one lab's weekly list today (lab name or number)

Each lab's weekly list goes out on the day its administrator chose (Monday by
default). Mail that could not be sent earlier is tried again, up to five
times. Records kept in the recycle bin longer than RECYCLE_BIN_DAYS (30) are
removed for good.

Cron, for example at 07:10 every day:

    10 7 * * *  cd /opt/benchstock && python send_reminders.py
"""
import argparse
import sys
from datetime import date


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="print the lists that would be sent today; send nothing")
    ap.add_argument("--now", metavar="LAB", help="send this lab's weekly list today, whatever its day")
    a = ap.parse_args(argv)

    import app as core
    core.init_db_if_needed()
    import recycle
    import reminders
    conn = core.db()
    try:
        removed = recycle.purge_expired(conn)
        force = None
        if a.now:
            lab = conn.execute("SELECT tenant_id FROM tenants WHERE name=? OR CAST(tenant_id AS TEXT)=?",
                               (a.now, a.now)).fetchone()
            if lab is None:
                print(f"No lab called {a.now}.")
                return 1
            force = lab["tenant_id"]
        if a.dry_run:
            for lab in conn.execute("SELECT * FROM tenants WHERE is_active=1"):
                if force is None and (not lab["reminders_on"] or lab["reminder_day"] != date.today().weekday()):
                    continue
                if force is not None and lab["tenant_id"] != force:
                    continue
                for u in conn.execute("SELECT * FROM users WHERE tenant_id=? AND is_active=1 AND reminder_emails=1 "
                                      "AND COALESCE(email,'')<>''", (lab["tenant_id"],)):
                    items = reminders.due_items(conn, lab["tenant_id"], u)
                    if items:
                        print(f"--- to {u['email']} ---")
                        print(reminders.digest_text(lab["name"], items))
            conn.rollback()
            return 0
        queued = reminders.queue_digests(conn, force_tenant=force)
        if not reminders.mail_ready():
            print(f"Queued {queued} weekly list(s), but mail is not set up (SMTP_HOST, SMTP_FROM, PUBLIC_BASE_URL), "
                  "so nothing was sent.")
        else:
            sent, failed = reminders.send_pending(conn)
            print(f"Queued {queued} weekly list(s). Sent {sent} email(s)" + (f"; {failed} failed and will be retried."
                                                                             if failed else "."))
        if removed:
            print(f"Removed {removed} record(s) from the recycle bin for good after {recycle.BIN_DAYS} days.")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
