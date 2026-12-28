"""Backup and restore, end to end.

    python test_backup_restore.py

1. Builds an installation in a temporary folder (in its own process): a lab with
   two people, a project, a record with a plate photo, 3D models, a sequence
   record and an account with two-step sign-in.
2. Backs it up with backup.py while the app's database is open.
3. Restores the archive into a second, empty folder with restore.py.
4. Starts the app on the restored folder (a fresh process) and checks that people
   can sign in (two-step sign-in included), and that the records, photos, models,
   project access and sequence data all came back.
5. Checks that restore refuses unsafe or damaged archives and will not overwrite
   data without --force, and that --force keeps the old data aside.
"""
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
failures = []


def check(label, condition):
    print(f"{label:62s} -> {'OK' if condition else 'FAIL'}")
    if not condition:
        failures.append(label)


def child(phase, data_dir, extra=""):
    env = dict(os.environ, APP_DATA_DIR=str(data_dir), ADMIN_USERNAME="superadmin",
               ADMIN_PASSWORD="restore-test-super-1")
    env.pop("REQUIRE_TWO_FACTOR", None)
    r = subprocess.run([sys.executable, str(HERE / "test_backup_restore.py"), "--phase", phase, extra],
                       env=env, capture_output=True, text=True, cwd=str(HERE), timeout=300)
    if r.returncode != 0:
        print(r.stdout[-3000:], r.stderr[-3000:])
    return r


# --------------------------------------------------------------------------- #
def phase_build(info_path):
    import app as core
    import signin as si
    from PIL import Image
    core.app.config["TESTING"] = True
    core.app.config["REQUIRE_ACTIVATION_CODE_OVERRIDE"] = False
    core.init_db_if_needed()
    c = core.app.test_client()
    c.post("/signup", data=dict(lab_name="Restore Test Lab", username="pi", password="Pi-pass-2026xyz"))
    c.post("/admin/users", data=dict(username="stu", password="Stu-pass-2026xyz", role="user", full_name="Stu"))
    s = core.app.test_client()
    s.post("/login", data=dict(username="stu", password="Stu-pass-2026xyz"))
    s.post("/projects/new", data=dict(name="Thesis strains"))
    conn = core.db()
    pid = conn.execute("SELECT project_id FROM projects WHERE name='Thesis strains'").fetchone()[0]
    conn.close()
    s.post("/species/new", data=dict(genus="Bacillus", species="subtilis", project_id=str(pid),
                                     storage_freezer="Freezer 1", storage_box="Box 4", storage_position="C2",
                                     data_category="confidential"))
    conn = core.db()
    cid = conn.execute("SELECT collection_id FROM organisms WHERE genus='Bacillus'").fetchone()[0]
    conn.close()
    img = io.BytesIO()
    Image.new("RGB", (64, 64), (230, 220, 180)).save(img, "PNG")
    img.seek(0)
    s.post(f"/species/{cid}/upload", data=dict(image=(img, "plate.png"), media="LB agar", atmosphere="aerobic"),
           content_type="multipart/form-data")
    s.post(f"/species/{cid}/generate")
    s.post("/sequences/new", data=dict(title="Draft genome", project_id=str(pid), seq_type="genome",
                                       collection_id=cid, bioproject="PRJNA123456"))
    s.get("/account/two-step")
    with s.session_transaction() as ss:
        key = ss["totp_setup_secret"]
    s.post("/account/two-step", data=dict(action="enable", code=si.totp(key)))
    conn = core.db()
    assert conn.execute("SELECT COUNT(*) FROM plate_images").fetchone()[0] == 1, "the photo upload failed"
    counts = dict(photos=conn.execute("SELECT COUNT(*) FROM plate_images").fetchone()[0],
                  models=conn.execute("SELECT COUNT(*) FROM models").fetchone()[0])
    conn.close()
    # back up while a connection is open, as on a running server
    import backup
    hold = core.db()
    hold.execute("BEGIN")
    hold.execute("UPDATE organisms SET notes='being edited' WHERE collection_id=?", (cid,))
    archive = backup.make_backup(Path(core.DATA_DIR) / "backups")
    hold.rollback()
    hold.close()
    Path(info_path).write_text(json.dumps(dict(key=key, cid=cid, archive=str(archive), **counts)))


def phase_verify(info_path):
    import app as core
    import signin as si
    info = json.loads(Path(info_path).read_text())
    core.app.config["TESTING"] = True
    core.init_db_if_needed()
    out = {}
    s = core.app.test_client()
    r = s.post("/login", data=dict(username="stu", password="Stu-pass-2026xyz"))
    out["code_asked"] = "/login/code" in r.headers.get("Location", "")
    import time
    s.post("/login/code", data=dict(code=si.totp(info["key"], at=time.time() + 30)))
    page = s.get(f"/species/{info['cid']}")
    out["record"] = page.status_code == 200 and b"Bacillus" in page.data and b"Confidential data" in page.data
    conn = core.db()
    img = conn.execute("SELECT file_path FROM plate_images").fetchone()
    model = conn.execute("SELECT file_path FROM models WHERE file_path LIKE '%.glb' OR file_path LIKE '%.stl' LIMIT 1").fetchone()
    out["counts"] = dict(photos=conn.execute("SELECT COUNT(*) FROM plate_images").fetchone()[0],
                         models=conn.execute("SELECT COUNT(*) FROM models").fetchone()[0])
    out["notes_clean"] = conn.execute("SELECT notes FROM organisms WHERE collection_id=?",
                                      (info["cid"],)).fetchone()[0] != "being edited"
    conn.close()
    out["photo_served"] = bool(img) and s.get("/" + img["file_path"]).status_code == 200
    out["model_served"] = bool(model) and s.get("/" + model["file_path"]).status_code == 200
    out["sequence"] = b"PRJNA123456" in s.get("/sequences").data
    other = core.app.test_client()
    other.post("/login", data=dict(username="pi", password="Pi-pass-2026xyz"))
    out["admin_sees_project"] = b"Thesis strains" in other.get("/admin/access").data
    print(json.dumps(out))


# --------------------------------------------------------------------------- #
def main():
    sys.path.insert(0, str(HERE))
    import restore as rs
    work = Path(tempfile.mkdtemp(prefix="bs-restore-test-"))
    a, b = work / "original", work / "restored"
    a.mkdir()
    info = work / "info.json"
    r = child("build", a, str(info))
    check("an installation with photos, models and two-step sign-in is built", r.returncode == 0 and info.exists())
    meta = json.loads(info.read_text())
    archive = Path(meta["archive"])
    check("backup.py made an archive while the database was in use", archive.is_file())
    with tarfile.open(archive) as t:
        names = t.getnames()
    check("the archive holds the database, photos, models and session key",
          "microbe_catalog.db" in names and any(n.startswith("uploads/") for n in names)
          and any(n.startswith("models/") for n in names) and ".secret_key" in names)

    summary = rs.restore(archive, b)
    check("restore.py restores into an empty folder", summary["records"] == 1 and summary["labs"] == 1
          and summary["photos"] >= 1 and summary["model_files"] >= 1)
    r = child("verify", b, str(info))
    out = json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 else {}
    check("the app starts on the restored data", r.returncode == 0)
    check("people sign in, with two-step sign-in still working", out.get("code_asked") and out.get("record"))
    check("the record, its data category and project access came back", out.get("record") and out.get("admin_sees_project"))
    check("plate photos are served", out.get("photo_served"))
    check("3D model files are served", out.get("model_served"))
    check("sequence records came back", out.get("sequence"))
    check("photo and model counts match the original", out.get("counts") == dict(photos=meta["photos"], models=meta["models"]))
    check("an unfinished edit at backup time is not in the backup", out.get("notes_clean"))

    try:
        rs.restore(archive, b)
        refused = False
    except rs.RestoreError:
        refused = True
    check("restore will not overwrite data without --force", refused)
    summary = rs.restore(archive, b, force=True)
    kept = summary["previous_data"]
    check("--force keeps the old data in a pre-restore folder", kept and (Path(kept) / "microbe_catalog.db").exists())

    def bad_archive(name, members):
        p = work / name
        with tarfile.open(p, "w:gz") as t:
            for arcname, data, kind in members:
                ti = tarfile.TarInfo(arcname)
                if kind == "link":
                    ti.type, ti.linkname = tarfile.SYMTYPE, "/etc/passwd"
                    t.addfile(ti)
                else:
                    ti.size = len(data)
                    t.addfile(ti, io.BytesIO(data))
        return p

    def refused_with(p, word):
        target = work / ("t-" + p.name)
        try:
            rs.restore(p, target)
            return False
        except rs.RestoreError as e:
            nothing = not (target / "microbe_catalog.db").exists()
            return word in str(e) and nothing

    db_bytes = (b / "microbe_catalog.db").read_bytes()
    check("an archive with ../ paths is refused", refused_with(
        bad_archive("trav.tar.gz", [("microbe_catalog.db", db_bytes, "f"), ("uploads/../../evil.txt", b"x", "f")]), "unsafe"))
    check("an archive with a link is refused", refused_with(
        bad_archive("link.tar.gz", [("microbe_catalog.db", db_bytes, "f"), ("uploads/x", b"", "link")]), "links"))
    check("an archive with unexpected files is refused", refused_with(
        bad_archive("extra.tar.gz", [("microbe_catalog.db", db_bytes, "f"), ("run.sh", b"rm -rf /", "f")]), "unexpected"))
    check("a damaged database is refused", refused_with(
        bad_archive("corrupt.tar.gz", [("microbe_catalog.db", b"SQLite format 3\x00" + b"\x00" * 200, "f")]), "database"))
    check("an archive without a database is refused", refused_with(
        bad_archive("nodb.tar.gz", [("uploads/a.png", b"x", "f")]), "no database"))
    check("a file that is not an archive is refused", refused_with(_not_archive(work), "readable"))
    import shutil
    shutil.rmtree(work, ignore_errors=True)
    print()
    if failures:
        print(f"{len(failures)} check(s) FAILED:")
        for f in failures:
            print("  -", f)
        sys.exit(1)
    print("All checks passed.")


def _not_archive(work):
    p = work / "notes.tar.gz"
    p.write_text("just text")
    return p


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--phase":
        sys.path.insert(0, str(HERE))
        {"build": phase_build, "verify": phase_verify}[sys.argv[2]](sys.argv[3])
    else:
        main()
