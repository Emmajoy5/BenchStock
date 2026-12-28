"""Check the data files that sequence records point to.

BenchStock stores a path and a checksum for each data file, never the file. Run
this on a machine that can read the files (the sequencing server, a share):

    python verify_sequence_files.py check [--root /mnt/seqdata] [--tenant N] [--csv report.csv]
    python verify_sequence_files.py hash FILE [FILE ...]

"check" reads every file reference in the database, finds the file (a relative
path is taken from --root), and reports whether it is missing, a different size,
or has a different checksum. It changes nothing. "hash" prints the SHA-256 and
size of files, to copy into a record. Large files are read in chunks, so memory
use stays small. APP_DATA_DIR selects the database, as for the app.
"""
import argparse
import csv
import hashlib
import os
import sqlite3
import sys
from pathlib import Path


def file_digest(path, algorithm="sha256", chunk=4 * 1024 * 1024):
    h = hashlib.new(algorithm)
    with open(path, "rb") as f:
        while True:
            block = f.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def _inside(path, root):
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


def database_path():
    base = Path(os.environ.get("APP_DATA_DIR") or Path(__file__).resolve().parent)
    return base / "microbe_catalog.db"


def check(root=None, tenant=None, db_path=None):
    """Yield one dict per file reference with a status: ok, missing, size, checksum."""
    conn = sqlite3.connect(db_path or database_path())
    conn.row_factory = sqlite3.Row
    # Files uploaded into BenchStock itself are covered by the backup, not by this
    # checker, which is for data kept out on a share or a sequencing server. A database
    # written before 5.7 has no such column, and everything in it is an external file.
    have = {r[1] for r in conn.execute("PRAGMA table_info(sequence_files)")}
    sql = "SELECT f.*, q.title FROM sequence_files f JOIN sequence_records q ON q.seq_id=f.seq_id WHERE 1=1"
    if "stored_path" in have:
        sql += " AND COALESCE(f.stored_path, '') = ''"
    args = []
    if tenant is not None:
        sql += " AND f.tenant_id=?"
        args.append(tenant)
    rows = conn.execute(sql + " ORDER BY f.seq_id, f.path", args).fetchall()
    conn.close()
    for r in rows:
        p = Path(r["path"])
        if not p.is_absolute() and root:
            p = Path(root) / p
        result = dict(record=f"SEQ-{r['seq_id']:05d}", path=r["path"], resolved=str(p))
        if root and not _inside(p, root):
            # paths are typed in by people with edit rights; never read outside the data area
            result["status"] = "outside"
            result["detail"] = f"not under {root}; not read"
        elif not p.is_file():
            result["status"] = "missing"
        elif r["size_bytes"] is not None and p.stat().st_size != r["size_bytes"]:
            result["status"] = "size"
            result["detail"] = f"recorded {r['size_bytes']}, found {p.stat().st_size}"
        else:
            found = file_digest(p, r["checksum_type"])
            result["status"] = "ok" if found == r["checksum"] else "checksum"
            if found != r["checksum"]:
                result["detail"] = f"recorded {r['checksum']}, found {found}"
        yield result


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--root", help="folder that holds the data; relative paths start here, and paths outside it are not read")
    c.add_argument("--tenant", type=int)
    c.add_argument("--csv")
    h = sub.add_parser("hash")
    h.add_argument("files", nargs="+")
    a = ap.parse_args(argv)
    if a.cmd == "hash":
        for f in a.files:
            print(f"{file_digest(f)}  {os.path.getsize(f)}  {f}")
        return 0
    results = list(check(a.root, a.tenant))
    bad = [r for r in results if r["status"] != "ok"]
    if a.csv:
        with open(a.csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=["record", "path", "resolved", "status", "detail"])
            w.writeheader()
            for r in results:
                w.writerow(r)
    for r in bad:
        print(f"{r['status'].upper():9s} {r['record']}  {r['path']}  {r.get('detail', '')}")
    print(f"{len(results)} file reference(s) checked, {len(results) - len(bad)} ok, {len(bad)} with a problem.")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
