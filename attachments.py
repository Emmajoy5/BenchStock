"""Files attached to a record: datasheets, MTAs, certificates, gel images,
sequencing traces, protocols.

Files are stored under uploads/files/<lab>/ with a random name, never the
uploaded one, and are only served through /files/<id>, which checks that the
signed-in person can see the record. Images and PDFs open in the browser;
everything else downloads. Only common document, image and sequence formats
are accepted (no web pages, scripts or programs), up to ATTACHMENT_MAX_MB
(25 by default). A SHA-256 checksum is kept so a copy can be checked later.

A file is never deleted from the record: removing it marks it removed, with
who, when and why, and keeps it. A deleted record's files go to the recycle
bin with it.
"""
import hashlib
import mimetypes
import os
import re
import secrets
from datetime import datetime
from pathlib import Path

from flask import Blueprint, abort, flash, redirect, request, send_file, url_for

bp = Blueprint("attachments", __name__)
core = None

KINDS = ["Datasheet", "Material transfer agreement", "Certificate of analysis", "Permit or licence",
         "Gel or blot image", "Sequencing trace or result", "Protocol", "Safety document", "Other"]
ALLOWED = {".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp", ".gif", ".txt", ".csv", ".tsv", ".xlsx",
           ".xls", ".docx", ".doc", ".pptx", ".odt", ".ods", ".rtf", ".ab1", ".scf", ".gb", ".gbk", ".fasta", ".fa",
           ".fastq", ".dna", ".zip", ".json", ".xml"}
INLINE = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".gif"}
MAX_MB = float(os.environ.get("ATTACHMENT_MAX_MB", "25") or 25)
SCHEMA = """
CREATE TABLE IF NOT EXISTS record_files (
    file_id      INTEGER PRIMARY KEY,
    tenant_id    INTEGER NOT NULL,
    organism_id  INTEGER NOT NULL REFERENCES organisms(organism_id) ON DELETE CASCADE,
    kind         TEXT NOT NULL,
    title        TEXT,
    filename     TEXT NOT NULL,
    file_path    TEXT NOT NULL UNIQUE,
    size_bytes   INTEGER,
    sha256       TEXT,
    uploaded_by  TEXT,
    uploaded_at  TEXT NOT NULL,
    voided_at    TEXT,
    voided_by    TEXT,
    void_reason  TEXT
);
CREATE INDEX IF NOT EXISTS idx_record_files ON record_files(organism_id);
"""


def init(app_module):
    global core
    core = app_module
    app_module.app.register_blueprint(bp)
    g = app_module.app.jinja_env.globals
    g["attachment_kinds"] = KINDS
    g["attachment_max_mb"] = MAX_MB
    g["attachment_types"] = ",".join(sorted(ALLOWED))
    g["record_files"] = files_for
    g["human_size"] = human_size


def ensure_schema(conn):
    conn.executescript(SCHEMA)
    conn.commit()


def human_size(n):
    n = n or 0
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:,.0f} {unit}" if unit == "bytes" else f"{n:,.1f} {unit}"
        n /= 1024


def files_for(org):
    conn = core.db()
    try:
        return conn.execute("SELECT * FROM record_files WHERE organism_id=? ORDER BY voided_at IS NOT NULL, file_id DESC",
                            (org["organism_id"],)).fetchall()
    finally:
        conn.close()


def _clean_name(name):
    name = Path(name or "file").name
    name = re.sub(r"[^\w.\- ()]+", "_", name).strip(" .") or "file"
    return name[:120]


@bp.route("/species/<cid>/files", methods=["POST"])
def upload(cid):
    import audit
    data = core.get_organism(cid)
    if data is None:
        abort(404)
    if not data["can_edit"]:
        abort(403)
    org = data["org"]
    f = request.files.get("file")
    kind = request.form.get("kind", "")
    title = (request.form.get("title") or "").strip()[:150] or None
    if f is None or not f.filename:
        flash("Choose a file to attach.")
        return redirect(url_for("species", cid=cid) + "#files")
    if kind not in KINDS:
        kind = "Other"
    me = core.current_user()
    conn = core.db()
    try:
        with audit.track(conn, org["organism_id"], "file", "") as t:
            file_id, name, size, sha = store(conn, org, f, kind, title, me)
            t["note"] = f"{kind}: {name} ({human_size(size)}, SHA-256 {sha[:16]}…)" + (f", {title}" if title else "")
    except ValueError as e:
        conn.close()
        flash(str(e))
        return redirect(url_for("species", cid=cid) + "#files")
    conn.commit()
    conn.close()
    flash(f"Attached {name}.")
    return redirect(url_for("species", cid=cid) + "#files")


def store(conn, org, f, kind, title, me):
    """Save an uploaded file for a record and add its row. Returns
    (file_id, name, size, sha256); raises ValueError with a message for the
    person. The caller commits and writes the history entry."""
    name = _clean_name(f.filename)
    ext = Path(name).suffix.lower()
    if ext not in ALLOWED:
        raise ValueError(f"{ext or 'That kind of file'} can't be attached. Use PDF, an image, an office document, a "
                         "spreadsheet, a text or CSV file, or a sequence file (.ab1, .gb, .fasta, .dna).")
    folder = core.UPLOAD_DIR / "files" / str(org["tenant_id"])
    folder.mkdir(parents=True, exist_ok=True)
    stored = folder / f"{secrets.token_hex(12)}{ext}"
    h, size, limit = hashlib.sha256(), 0, int(MAX_MB * 1024 * 1024)
    with open(stored, "wb") as out:
        while True:
            chunk = f.stream.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > limit:
                out.close()
                stored.unlink(missing_ok=True)
                raise ValueError(f"{name} is larger than {MAX_MB:g} MB. Store it on the lab's shared drive and "
                                 "note where.")
            h.update(chunk)
            out.write(chunk)
    if size == 0:
        stored.unlink(missing_ok=True)
        raise ValueError(f"{name} is empty.")
    rel = str(stored.relative_to(core.DATA_DIR)).replace("\\", "/")
    cur = conn.execute("INSERT INTO record_files (tenant_id, organism_id, kind, title, filename, file_path, size_bytes, "
                       "sha256, uploaded_by, uploaded_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (org["tenant_id"], org["organism_id"], kind, title, name, rel, size, h.hexdigest(),
                        me["full_name"] or me["username"], datetime.now().strftime("%Y-%m-%d %H:%M")))
    return cur.lastrowid, name, size, h.hexdigest()


def stored_path(row):
    path = (core.DATA_DIR / row["file_path"]).resolve()
    if core.UPLOAD_DIR.resolve() not in path.parents or not path.is_file():
        return None
    return path


def _file_for_viewer(file_id):
    conn = core.db()
    row = conn.execute(f"SELECT f.*, o.collection_id FROM record_files f JOIN organisms o ON o.organism_id=f.organism_id "
                       f"WHERE f.file_id=? AND f.tenant_id=? AND {core._vis('o')}", (file_id, core.tenant_id())).fetchone()
    conn.close()
    if row is None:
        abort(404)
    return row


@bp.route("/files/<int:file_id>")
def download(file_id):
    row = _file_for_viewer(file_id)
    path = (core.DATA_DIR / row["file_path"]).resolve()
    if core.UPLOAD_DIR.resolve() not in path.parents or not path.is_file():
        abort(404)
    ext = path.suffix.lower()
    inline = ext in INLINE and request.args.get("download") != "1"
    mime = mimetypes.guess_type(row["filename"])[0] or "application/octet-stream"
    if not inline:
        mime = "application/octet-stream" if mime.startswith("text/html") else mime
    resp = send_file(path, mimetype=mime, as_attachment=not inline, download_name=row["filename"], max_age=0)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Content-Security-Policy"] = "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; sandbox"
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


@bp.route("/files/<int:file_id>/remove", methods=["POST"])
def remove(file_id):
    import audit
    row = _file_for_viewer(file_id)
    data = core.get_organism(row["collection_id"])
    if data is None or not data["can_edit"]:
        abort(403)
    reason = (request.form.get("reason") or "").strip()[:300]
    if len(reason) < 3:
        flash("Give a reason to remove a file.")
        return redirect(url_for("species", cid=row["collection_id"]) + "#files")
    if row["voided_at"]:
        return redirect(url_for("species", cid=row["collection_id"]) + "#files")
    me = core.current_user()
    conn = core.db()
    with audit.track(conn, row["organism_id"], "file_voided", f"{row['kind']}: {row['filename']} removed. Reason: {reason}"):
        conn.execute("UPDATE record_files SET voided_at=?, voided_by=?, void_reason=? WHERE file_id=?",
                     (datetime.now().strftime("%Y-%m-%d %H:%M"), me["full_name"] or me["username"], reason, file_id))
    conn.commit()
    conn.close()
    flash(f"{row['filename']} removed from the list. It is kept, marked removed, in case it is needed.")
    return redirect(url_for("species", cid=row["collection_id"]) + "#files")
