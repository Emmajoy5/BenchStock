"""Snapshot the whole catalog (database + photos + 3D models) into one archive.

    python backup.py                 # writes backups/benchstock-backup-YYYYmmdd-HHMMSS.tar.gz
    python backup.py --keep 14       # also delete all but the 14 newest archives
    python backup.py --dest /mnt/nas/benchstock-backups
    python backup.py --verify        # also restore the new archive into a temporary folder to prove it works

Safe to run while the app is up: the database is copied with SQLite's own
online-backup API (a consistent snapshot even mid-write), not by copying the
file out from under a running process. Every lab on the install is included,
since they all share one database; archives therefore hold every lab's data,
so store them like the database itself.

Run it nightly with cron, e.g.:

    0 2 * * *  cd /opt/benchstock && python backup.py --keep 14 --verify

Each run is recorded in backup_status.json in the data folder (time, file,
size, and the trial restore with --verify). The Admin pages show it and warn
when the newest backup is more than two days old, and /health reports it.

To restore: stop the app, run "python restore.py ARCHIVE" (it checks the
archive first, and with --force keeps the data it replaces), and start the app
again. test_backup_restore.py runs a full backup and restore.
"""
import argparse
import os
import sqlite3
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("APP_DATA_DIR") or BASE)
DB_PATH = DATA_DIR / "microbe_catalog.db"


def snapshot_database(dest_file):
    """Copy the live database to dest_file using SQLite's online backup API."""
    src = sqlite3.connect(DB_PATH)
    dst = sqlite3.connect(dest_file)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def make_backup(dest_dir):
    if not DB_PATH.exists():
        raise SystemExit(f"No database found at {DB_PATH}. Nothing to back up.")
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    archive = dest_dir / f"benchstock-backup-{stamp}.tar.gz"
    n = 1
    while archive.exists():  # two runs in the same second must not overwrite each other
        n += 1
        archive = dest_dir / f"benchstock-backup-{stamp}-{n}.tar.gz"
    with tempfile.TemporaryDirectory() as tmp:
        db_copy = Path(tmp) / "microbe_catalog.db"
        snapshot_database(db_copy)
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(db_copy, arcname="microbe_catalog.db")
            for folder in ("uploads", "models"):
                path = DATA_DIR / folder
                if path.exists():
                    tar.add(path, arcname=folder)
            key = DATA_DIR / ".secret_key"
            if key.exists():
                tar.add(key, arcname=".secret_key")
    return archive


def prune(dest_dir, keep):
    # by modification time, not name: "...-2.tar.gz" sorts *before* the plain
    # "....tar.gz" alphabetically even though it was written after it
    archives = sorted([*Path(dest_dir).glob("benchstock-backup-*.tar.gz"), *Path(dest_dir).glob("mdl-backup-*.tar.gz")],
                      key=lambda p: p.stat().st_mtime_ns)
    removed = archives[:-keep] if keep > 0 else []
    for old in removed:
        old.unlink()
    return removed


def _utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def verify(archive):
    """Restore the archive into a temporary folder and check it. Returns (ok, detail)."""
    import restore
    with tempfile.TemporaryDirectory() as tmp:
        try:
            s = restore.restore(archive, Path(tmp) / "check")
        except restore.RestoreError as e:
            return False, str(e)
    return True, (f"{s['labs']} lab(s), {s['accounts']} account(s), {s['records']} record(s), "
                  f"{s['photos']} photo file(s), {s['model_files']} model file(s)")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--dest", default=str(DATA_DIR / "backups"),
                        help="folder to write archives into (default: <data folder>/backups)")
    parser.add_argument("--keep", type=int, default=0,
                        help="keep only this many newest archives (default: keep all)")
    parser.add_argument("--verify", action="store_true",
                        help="restore the new archive into a temporary folder and check it")
    args = parser.parse_args()

    import ops
    try:
        archive = make_backup(args.dest)
    except BaseException as e:
        ops.write_status(DATA_DIR, last_failure=dict(at=_utc(), error=str(e)[:300] or e.__class__.__name__))
        raise
    size = archive.stat().st_size
    ops.write_status(DATA_DIR, last_backup=dict(at=_utc(), file=archive.name, folder=str(archive.parent),
                                                size_bytes=size))
    print(f"Wrote {archive} ({size / (1024 * 1024):.1f} MB)")
    if args.verify:
        ok, detail = verify(archive)
        ops.write_status(DATA_DIR, last_check=dict(at=_utc(), archive=archive.name, ok=ok, detail=detail))
        print(("Checked by a trial restore: " if ok else "TRIAL RESTORE FAILED: ") + detail)
        if not ok:
            raise SystemExit(1)
    if args.keep:
        for old in prune(args.dest, args.keep):
            print(f"Removed old backup {old.name}")


if __name__ == "__main__":
    main()
