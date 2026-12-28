"""Restore a backup made by backup.py.

    python restore.py ARCHIVE                       # into the data folder (APP_DATA_DIR or the app folder)
    python restore.py ARCHIVE --into /new/folder    # into another folder, e.g. to check a backup
    python restore.py ARCHIVE --force               # replace an existing installation's data

Stop the app first. The archive is checked before anything is changed: it may
only hold the database, the uploads and models folders and the session key, with
no paths that point outside the folder and no links; the database must pass
SQLite's integrity check. With --force, the data already in the folder is moved
to a "pre-restore-<date>" folder next to it rather than deleted, so a mistaken
restore can be undone by moving it back.
"""
import argparse
import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile
from datetime import datetime
from pathlib import Path, PurePosixPath

ALLOWED_TOP = {"microbe_catalog.db", "uploads", "models", ".secret_key"}
DATA_ITEMS = ["microbe_catalog.db", "microbe_catalog.db-wal", "microbe_catalog.db-shm",
              "uploads", "models", ".secret_key"]


class RestoreError(Exception):
    pass


def check_archive(archive):
    """Raise RestoreError unless every member is a plain file or folder we expect."""
    with tarfile.open(archive, "r:gz") as tar:
        names = []
        for m in tar.getmembers():
            p = PurePosixPath(m.name)
            if p.is_absolute() or ".." in p.parts or not p.parts:
                raise RestoreError(f"unsafe path in archive: {m.name}")
            if p.parts[0] not in ALLOWED_TOP:
                raise RestoreError(f"unexpected file in archive: {m.name}")
            if not (m.isfile() or m.isdir()):
                raise RestoreError(f"links and special files are not allowed: {m.name}")
            names.append(m.name)
    if "microbe_catalog.db" not in names:
        raise RestoreError("the archive holds no database")
    return names


def check_database(path):
    conn = sqlite3.connect(path)
    try:
        ok = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if ok != "ok":
            raise RestoreError(f"the database in the archive is damaged: {ok}")
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        missing = {"organisms", "users", "tenants"} - tables
        if missing:
            raise RestoreError("the archive's database is not a BenchStock database")
        return dict(labs=conn.execute("SELECT COUNT(*) FROM tenants").fetchone()[0],
                    accounts=conn.execute("SELECT COUNT(*) FROM users").fetchone()[0],
                    records=conn.execute("SELECT COUNT(*) FROM organisms").fetchone()[0])
    except sqlite3.DatabaseError as e:
        raise RestoreError(f"the database in the archive cannot be read: {e}")
    finally:
        conn.close()


def restore(archive, into, force=False):
    """Restore archive into the folder `into`. Returns a summary dict."""
    archive, into = Path(archive), Path(into)
    if not archive.is_file():
        raise RestoreError(f"no such archive: {archive}")
    try:
        check_archive(archive)
    except tarfile.TarError as e:
        raise RestoreError(f"not a readable backup archive: {e}")
    into.mkdir(parents=True, exist_ok=True)
    existing = [n for n in DATA_ITEMS if (into / n).exists()]
    if existing and not force:
        raise RestoreError(f"{into} already holds an installation's data. Use --force to replace it "
                           "(the current data is kept in a pre-restore folder).")
    with tempfile.TemporaryDirectory(dir=into) as tmp:
        with tarfile.open(archive, "r:gz") as tar:
            for m in tar.getmembers():          # already checked: plain files and folders only
                tar.extract(m, tmp, set_attrs=False)
        summary = check_database(Path(tmp) / "microbe_catalog.db")
        kept = None
        if existing:
            kept = into / f"pre-restore-{datetime.now():%Y%m%d-%H%M%S}"
            kept.mkdir()
            for n in existing:
                shutil.move(str(into / n), str(kept / n))
        for n in os.listdir(tmp):
            shutil.move(os.path.join(tmp, n), str(into / n))
    for folder in ("uploads", "models"):
        (into / folder).mkdir(exist_ok=True)
    summary["photos"] = sum(1 for p in (into / "uploads").rglob("*") if p.is_file())
    summary["model_files"] = sum(1 for p in (into / "models").rglob("*") if p.is_file())
    summary["previous_data"] = str(kept) if kept else None
    return summary


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("archive")
    ap.add_argument("--into", default=os.environ.get("APP_DATA_DIR") or str(Path(__file__).resolve().parent))
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    try:
        s = restore(a.archive, a.into, a.force)
    except RestoreError as e:
        print(f"Nothing was restored: {e}")
        return 1
    print(f"Restored into {a.into}: {s['labs']} lab(s), {s['accounts']} account(s), {s['records']} record(s), "
          f"{s['photos']} photo file(s), {s['model_files']} model file(s).")
    live = os.environ.get("APP_DATA_DIR") or str(Path(__file__).resolve().parent)
    if Path(a.into).resolve() != Path(live).resolve():
        # a restore somewhere else is a check of the backup: note it for the Admin pages
        try:
            import ops
            from datetime import timezone
            ops.write_status(live, last_check=dict(at=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                                                   archive=Path(a.archive).name, ok=True,
                                                   detail=f"{s['labs']} lab(s), {s['records']} record(s)"))
        except OSError:
            pass
    if s["previous_data"]:
        print(f"The data that was there before is in {s['previous_data']}.")
    print("Start the app; the database upgrades itself if the backup came from an older version.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
