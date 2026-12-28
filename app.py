"""Microbial Digital Library -- self-hosted lab web app.

Run locally in the lab:

    pip install -r requirements.txt
    python app.py            # then open http://localhost:5000

For other lab machines on the same network, open http://<this-machine-ip>:5000
(the app binds 0.0.0.0 by default). Scan the QR code at /connect to open it
on a phone with no install needed.

No SharePoint, no Power BI, no cloud -- everything stays in this folder
(SQLite DB + uploads/ + models/). AI-assisted features are entirely optional
and stay off unless ANTHROPIC_API_KEY is set in the environment.
"""
import csv
import hashlib
import io
import json
import os
import sys
import re
import secrets
import socket
import sqlite3
import threading
import zipfile
from datetime import date, datetime, timedelta
from functools import wraps
from pathlib import Path

from flask import (Flask, g, Response, abort, flash, redirect, render_template, request,
                   send_file, send_from_directory, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

import feedback_survey as fs
import importer
import microbe3d as m3
import records
import seqtools
import scene3d
try:
    import segno  # QR codes for printed labels
except ImportError:  # labels still print, just without a QR
    segno = None
import plate_vision as pv
from shape_config import resolve_shape_config

BASE = Path(__file__).resolve().parent

# Load ANTHROPIC_API_KEY (and any other setting) from a .env file next to this
# script, if one exists -- a much easier way to set it than exporting a shell
# variable every time you start the app. Entirely optional: if python-dotenv
# isn't installed, or there's no .env file, the app just falls back to
# whatever's already in the environment (or stays off, for the AI features).
try:
    from dotenv import load_dotenv
    load_dotenv(BASE / ".env")
except ImportError:
    pass
# Where the app keeps everything it writes. Defaults to the app folder (the
# original behavior); set APP_DATA_DIR to put the database, uploaded photos,
# 3D models, and the session key under one separate directory instead -- what
# the Dockerfile does, so a single mounted volume is the whole backup surface.
DATA_DIR = Path(os.environ.get("APP_DATA_DIR") or BASE)
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "microbe_catalog.db"
UPLOAD_DIR = DATA_DIR / "uploads"
MODEL_DIR = DATA_DIR / "models"
UPLOAD_DIR.mkdir(exist_ok=True)
MODEL_DIR.mkdir(exist_ok=True)

ALLOWED_IMG = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".tif", ".tiff"}

ROLE_CHOICES = ["fermentation", "souring", "spoilage", "conditioning", "flavor", "other"]
VIABILITY_CHOICES = ["periodic", "stable", "longTerm", "unknown"]
COLLECTION_TYPE_CHOICES = ["library", "validation", "reference", "other"]
GRAM_CHOICES = ["positive", "negative", "variable", "not_done"]

# Evaluation questionnaire (see /feedback). The questions, checking and scoring
# live in feedback_survey.py.
EASE_CHOICES = fs.EASE_CHOICES
FEEDBACK_FEATURE_CHOICES = fs.FEATURE_CHOICES

# Login / accounts (see README "Accounts & access"). Two roles: 'admin' can
# do everything a regular 'user' can, plus the things that affect every
# user's data or the tool's own configuration -- bulk export and managing
# the Labs/Users lists. Regular users can fully add, edit, and delete the
# strain/sample records themselves; that's not an admin-only action.
USER_ROLE_CHOICES = ["admin", "user"]
SAMPLE_SOURCE_CHOICES = [
    ("lab", "Another laboratory"),
    ("collection", "Culture collection or supplier"),
    ("in_house", "Isolated or made in this lab"),
    ("field", "Field or environmental sampling"),
    ("clinical", "Clinical or patient sample"),
    ("online", "Online reference database"),
    ("other", "Other"),
]
SOURCE_DETAIL_HINTS = {
    "collection": "e.g. DSMZ, ATCC, a company and catalogue number",
    "in_house": "e.g. isolated from which sample, by whom",
    "field": "e.g. site, date, coordinates",
    "clinical": "e.g. study or ethics reference (no patient identifiers)",
    "online": "e.g. NCBI, a published strain collection",
    "other": "Where it came from",
}

# How carefully a record's data must be handled, set on each record. This is a
# label for people; who can open a record is decided by its project.
DATA_CATEGORY_CHOICES = [
    ("public", "Public", "can be shared or published"),
    ("internal", "Internal", "for use in the lab"),
    ("confidential", "Confidential", "unpublished or commercially sensitive"),
    ("restricted", "Restricted", "personal, clinical or under a legal agreement such as an MTA"),
]
DATA_CATEGORY_KEYS = [k for k, _, _ in DATA_CATEGORY_CHOICES]
DATA_CATEGORY_LABELS = {k: label for k, label, _ in DATA_CATEGORY_CHOICES}
DEFAULT_DATA_CATEGORY = "internal"


def clean_data_category(raw):
    raw = (raw or "").strip().lower()
    for k, label, _ in DATA_CATEGORY_CHOICES:
        if raw in (k, label.lower()):
            return k
    return DEFAULT_DATA_CATEGORY

app = Flask(__name__)


def _get_or_create_secret_key():
    """Persist the Flask session-signing key across restarts in a local
    dotfile, so logging in isn't undone every time the app is restarted.
    Generated once, on first run; never committed (see .gitignore-style
    advice in the README) since it's effectively a credential."""
    key_path = DATA_DIR / ".secret_key"
    if key_path.exists():
        return key_path.read_text(encoding="utf-8").strip()
    key = secrets.token_hex(32)
    key_path.write_text(key, encoding="utf-8")
    return key


app.config["SECRET_KEY"] = _get_or_create_secret_key()
# 32 MB upload cap, raised if attachments are allowed to be larger (ATTACHMENT_MAX_MB)
app.config["MAX_CONTENT_LENGTH"] = int(max(32, float(os.environ.get("ATTACHMENT_MAX_MB", "25") or 25) + 2)) * 1024 * 1024
app.jinja_env.filters["fromjson"] = lambda s: json.loads(s) if s else {}
app.jinja_env.globals["revival_badge"] = lambda status: revival_badge(status)

# Session cookie hardening. SESSION_COOKIE_SECURE is opt-in via an env var
# rather than always-on: a lab trying this out over plain http://<lan-ip>:5000
# (see the module docstring) would otherwise get silently logged out, since a
# Secure cookie is never sent back over a non-HTTPS connection. Turn this on
# once the app sits behind HTTPS (see README "Deploying for real use").
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("FORCE_HTTPS_COOKIES", "").lower() in ("1", "true", "yes")
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=14)


# --------------------------------------------------------------------------- #
# CSRF protection
# --------------------------------------------------------------------------- #
# Every POST route in this app is a plain HTML form submission (no JSON/AJAX
# API calls), so one site-wide check covers all of them: a hidden csrf_token
# field (emitted by the csrf_field() template helper) must match the token
# stashed in the signed session cookie when the form was rendered. Without
# this, a malicious page could silently submit any of this app's forms (add a
# user, delete a strain, suspend a lab...) using a logged-in visitor's own
# session, since cookies are sent automatically by the browser regardless of
# which site the request came from.
def _csrf_token():
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_hex(32)
        session["csrf_token"] = token
    return token


def pending_join_count():
    """Number of people waiting for the signed-in admin to approve them (nav badge)."""
    u = current_user()
    if u is None or u["role"] != "admin" or u["tenant_id"] is None:
        return 0
    conn = db()
    n = conn.execute("SELECT COUNT(*) n FROM users WHERE tenant_id=? AND pending_approval=1",
                     (u["tenant_id"],)).fetchone()["n"]
    conn.close()
    return n


def csrf_field():
    from markupsafe import Markup, escape
    return Markup(f'<input type="hidden" name="csrf_token" value="{escape(_csrf_token())}">')


app.jinja_env.globals["csrf_token"] = _csrf_token
app.jinja_env.globals["csrf_field"] = csrf_field
app.jinja_env.globals["pending_join_count"] = pending_join_count


@app.before_request
def _enforce_csrf():
    if request.method != "POST":
        return
    if app.config.get("TESTING"):
        # test_app.py exercises routes directly via Flask's test client without
        # a browser rendering+resubmitting each form; CSRF protection itself is
        # covered by a dedicated check there instead (see "CSRF" section).
        return
    expected = session.get("csrf_token")
    sent = request.form.get("csrf_token")
    if not expected or not sent or not secrets.compare_digest(expected, sent):
        abort(400, description="This form's session token was missing or stale. "
                               "Go back, reload the page, and try again.")


def _error_page(code, heading, message):
    try:
        return render_template("error.html", heading=heading, message=message), code
    except Exception:  # the error page itself must never take the app down
        return f"{heading}: {message}", code


@app.errorhandler(400)
def _handle_bad_request(err):
    return _error_page(400, "Request not accepted", getattr(err, "description", None) or "Bad request.")


@app.errorhandler(403)
def _handle_forbidden(err):
    return _error_page(403, "Not allowed", "You don't have permission to do that. "
                       "If you think you should, ask your lab's admin.")


@app.errorhandler(404)
def _handle_not_found(err):
    # Deliberately the same message whether a record doesn't exist or belongs
    # to another lab, so nobody can probe for other labs' strain IDs.
    return _error_page(404, "Not found", "That page or record wasn't found.")


@app.errorhandler(413)
def _handle_too_large(err):
    mb = app.config["MAX_CONTENT_LENGTH"] // (1024 * 1024)
    return _error_page(413, "That upload is too large",
                       f"Uploads are limited to {mb} MB in total. Try fewer or smaller photos at a time.")


@app.errorhandler(500)
def _handle_server_error(err):
    app.logger.exception("Unhandled error")
    return _error_page(500, "Something went wrong", "That didn't work, and it's not your fault. If you were "
                       "saving something, it was not saved, so check the record before typing it again. If it keeps "
                       "happening tell your admin.")


def csp_nonce():
    """A random value for this response; inline <script> blocks carry it."""
    if "csp_nonce" not in g:
        g.csp_nonce = secrets.token_urlsafe(18)
    return g.csp_nonce


def csp_header():
    return ("default-src 'self'; "
            f"script-src 'self' 'nonce-{csp_nonce()}'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; connect-src 'self' data: blob:; worker-src 'self' blob:; "
            "font-src 'self' data:; object-src 'none'; base-uri 'self'; frame-ancestors 'self'; "
            "form-action 'self'")


app.jinja_env.globals["csp_nonce"] = csp_nonce


@app.after_request
def _security_headers(resp):
    """Browser protections, including a Content-Security-Policy. Scripts run only
    from this server's own files or from inline blocks carrying this response's
    nonce; inline event handlers (onclick=...) and injected <script> tags are
    refused. Styles still allow inline style attributes, which the templates use."""
    if resp.mimetype == "text/html":
        resp.headers.setdefault("Content-Security-Policy", csp_header())
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    # the camera may be used by this site's own pages only (scan mode reads labels live)
    resp.headers.setdefault("Permissions-Policy", "camera=(self), microphone=(), geolocation=()")
    if app.config.get("SESSION_COOKIE_SECURE"):
        resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    # Pages show one lab's private data: keep proxies and shared browsers from caching them.
    if request.endpoint not in ("static", "manifest", "service_worker") and "Cache-Control" not in resp.headers:
        resp.headers["Cache-Control"] = "no-store" if resp.mimetype == "text/html" else "private, max-age=300"
    return resp


# --------------------------------------------------------------------------- #
# Login rate limiting / account lockout
# --------------------------------------------------------------------------- #
# Two layers, deliberately simple rather than pulling in a dependency (like
# Flask-Limiter) or an external store (like Redis) for a lab-scale tool:
#   1. Per-account lockout, persisted on the users row (failed_login_count /
#      locked_until) -- survives a restart, the main defense against a
#      focused brute-force on one username.
#   2. A per-IP sliding-window limiter, in-process memory only, as a second
#      layer against one source hammering many different usernames. This
#      resets on restart and isn't shared across multiple app processes --
#      fine for the single-process deployment this app targets (see README
#      "Deploying for real use"); a multi-instance deployment would need a
#      shared store instead.
LOGIN_LOCKOUT_THRESHOLD = 6
LOGIN_LOCKOUT_MINUTES = 15
IP_RATE_LIMIT_MAX = 20
IP_RATE_LIMIT_WINDOW_SECONDS = 300

_rate_limit_lock = threading.Lock()
_rate_limit_buckets = {}  # key -> list[datetime] of recent attempts


def pending_project_count():
    """Requests to join projects the signed-in person owns (nav badge). A lab
    administrator sees the requests for every project in the lab."""
    u = current_user()
    if u is None or u["tenant_id"] is None:
        return 0
    conn = db()
    if u["role"] == "admin":
        n = conn.execute("SELECT COUNT(*) n FROM project_members m JOIN projects p ON p.project_id=m.project_id "
                         "WHERE p.tenant_id=? AND m.status='pending'", (u["tenant_id"],)).fetchone()["n"]
    else:
        n = conn.execute("SELECT COUNT(*) n FROM project_members m JOIN project_members me "
                         "ON me.project_id=m.project_id AND me.user_id=? AND me.role='owner' AND me.status='active' "
                         "WHERE m.status='pending'", (u["user_id"],)).fetchone()["n"]
    conn.close()
    return n


def _ip_rate_limited(key):
    """True if `key` (e.g. "login:1.2.3.4") has made too many attempts in
    the current window; otherwise records this attempt and returns False."""
    now = datetime.now()
    cutoff = now - timedelta(seconds=IP_RATE_LIMIT_WINDOW_SECONDS)
    with _rate_limit_lock:
        attempts = [t for t in _rate_limit_buckets.get(key, []) if t > cutoff]
        if len(attempts) >= IP_RATE_LIMIT_MAX:
            _rate_limit_buckets[key] = attempts
            return True
        attempts.append(now)
        _rate_limit_buckets[key] = attempts
        return False


def _client_ip():
    # Trusts X-Forwarded-For only when the app is actually behind a reverse
    # proxy that sets it (see README) -- otherwise this is spoofable, since
    # the client controls any header they send directly.
    if os.environ.get("TRUST_PROXY_HEADERS", "").lower() in ("1", "true", "yes"):
        fwd = request.headers.get("X-Forwarded-For", "")
        if fwd:
            return fwd.split(",")[0].strip()
    return request.remote_addr or "unknown"


def _account_locked(user):
    if not user["locked_until"]:
        return False
    try:
        return datetime.fromisoformat(user["locked_until"]) > datetime.now()
    except ValueError:
        return False


def _register_failed_login(conn, user):
    count = (user["failed_login_count"] or 0) + 1
    locked_until = None
    if count >= LOGIN_LOCKOUT_THRESHOLD:
        locked_until = (datetime.now() + timedelta(minutes=LOGIN_LOCKOUT_MINUTES)).isoformat(timespec="seconds")
    conn.execute("UPDATE users SET failed_login_count=?, locked_until=? WHERE user_id=?",
                (count, locked_until, user["user_id"]))
    conn.commit()
    return locked_until is not None


def _register_successful_login(conn, user):
    conn.execute("UPDATE users SET failed_login_count=0, locked_until=NULL WHERE user_id=?",
                (user["user_id"],))
    conn.commit()


# --------------------------------------------------------------------------- #
# Database helpers + in-place schema migration
# --------------------------------------------------------------------------- #
BUSY_WAIT_MS = int(os.environ.get("DB_BUSY_WAIT_MS", "30000"))


def db():
    # SQLite allows one writer at a time. Without a wait, a save that lands
    # while someone else is writing (a spreadsheet import, say) fails at once
    # and the person loses what they typed, so we wait our turn instead.
    conn = sqlite3.connect(DB_PATH, timeout=BUSY_WAIT_MS / 1000.0)
    conn.execute(f"PRAGMA busy_timeout={BUSY_WAIT_MS}")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


# Multi-lab accounts (see CHANGELOG v4.0): each signed-up lab is a tenant
# with its own walled-off data. Every data table below carries a tenant_id
# so a query that forgets to filter by it fails safe (returns nothing)
# rather than leaking another lab's records -- but every route is still
# expected to filter explicitly; this column is the last line of defense,
# not a substitute for that. Nullable at the column level (SQLite can't
# add a NOT NULL column with no default to a populated table), and backfilled
# for any pre-existing single-tenant data by _migrate_legacy_single_tenant_data().
NEW_ORGANISM_COLUMNS = {
    "collection_type": "TEXT NOT NULL DEFAULT 'library'",
    "gram_stain": "TEXT", "media": "TEXT", "sample_source": "TEXT",
    "oxygen_requirement": "TEXT", "optimal_temp_c": "TEXT",
    "morphology_notes": "TEXT", "storage_location": "TEXT",
    "storage_format": "TEXT", "storage_temp_c": "TEXT",
    "storage_freezer": "TEXT", "storage_rack": "TEXT",
    "storage_box": "TEXT", "storage_position": "TEXT",
    "date_stored": "TEXT", "last_verified_date": "TEXT",
    "shape_config": "TEXT",
    "added_by": "TEXT",
    "viability_category": "TEXT NOT NULL DEFAULT 'unknown'",
    "revival_interval_days": "INTEGER",
    "last_revival_date": "TEXT",
    "growth_success": "TEXT",
    "contamination_notes": "TEXT",
    "colony_count": "INTEGER",
    "last_revival_time": "TEXT",
    # 5.3: the date of the last check made before the record was entered here
    # (from the form or an import). The due date counts from the later of this
    # and the last passing check in the log, so a failed check never moves it.
    "revival_baseline_date": "TEXT",
    # Structured sample provenance (see CHANGELOG v3.0): sample_source_type
    # is 'lab' or 'online'; sample_source_lab_id points at a row in the
    # admin-managed source-labs table when type='lab'. The existing free-text
    # sample_source column is reused to hold the online reference's name
    # when type='online', instead of adding a redundant new column.
    "sample_source_type": "TEXT", "sample_source_lab_id": "INTEGER",
    # How carefully the record must be handled (DATA_CATEGORY_CHOICES).
    "data_category": "TEXT DEFAULT 'internal'",
    # The environmental sample an isolate was grown from (before 5.0, now a record link).
    "env_sample_id": "INTEGER",
    # What kind of stock this is (records.py): microbial_strain, plasmid, cell_line...
    "record_type": "TEXT NOT NULL DEFAULT 'microbial_strain'",
    "tenant_id": "INTEGER REFERENCES tenants(tenant_id)",
    # Which project the record belongs to (see PROJECTS_TABLE). Who may see or
    # change the record follows from the project, not from the lab alone.
    "project_id": "INTEGER REFERENCES projects(project_id)",
}

# schema.sql's original organisms table has collection_id TEXT NOT NULL
# UNIQUE -- a platform-wide uniqueness constraint. Collection IDs (see
# next_collection_id()) are only meant to be unique within one lab, so two
# different labs landing on the same code (both registering the same
# genus/species as their first strain, say) would otherwise collide on
# INSERT. Rebuilt under UNIQUE(tenant_id, collection_id) the same way
# accessions/labs/users were (see _migrate_organisms_table).
ORGANISMS_TABLE = """
CREATE TABLE IF NOT EXISTS organisms (
    organism_id        INTEGER PRIMARY KEY,
    collection_id      TEXT    NOT NULL,
    tenant_id           INTEGER REFERENCES tenants(tenant_id),
    genus              TEXT    NOT NULL,
    species            TEXT    NOT NULL,
    strain             TEXT,
    full_name          TEXT    NOT NULL,
    ncbi_taxonomy_id   INTEGER,
    target_status      TEXT    NOT NULL DEFAULT 'initial'
                       CHECK (target_status IN ('initial','candidate','curated','retired')),
    collection_type    TEXT    NOT NULL DEFAULT 'library'
                       CHECK (collection_type IN ('library','validation','reference','other')),
    notes              TEXT,
    gram_stain         TEXT,
    media              TEXT,
    sample_source      TEXT,
    oxygen_requirement TEXT,
    optimal_temp_c     TEXT,
    morphology_notes   TEXT,
    storage_location   TEXT,
    storage_format     TEXT,
    storage_temp_c     TEXT,
    storage_freezer    TEXT,
    storage_rack       TEXT,
    storage_box        TEXT,
    storage_position   TEXT,
    date_stored        TEXT,
    last_verified_date TEXT,
    shape_config       TEXT,
    added_by           TEXT,
    viability_category  TEXT NOT NULL DEFAULT 'unknown'
                        CHECK (viability_category IN ('periodic','stable','longTerm','unknown')),
    revival_interval_days INTEGER,
    last_revival_date     TEXT,
    last_revival_time     TEXT,
    revival_baseline_date TEXT,
    stock_amount          REAL,
    stock_unit            TEXT,
    stock_low             REAL,
    out_by                TEXT,
    out_by_id             INTEGER,
    out_at                TEXT,
    out_note              TEXT,
    out_due               TEXT,
    growth_success         TEXT CHECK (growth_success IN ('pass','fail')),
    contamination_notes    TEXT,
    colony_count            INTEGER,
    sample_source_type    TEXT,
    sample_source_lab_id  INTEGER,
    data_category         TEXT DEFAULT 'internal',
    env_sample_id         INTEGER,
    record_type           TEXT NOT NULL DEFAULT 'microbial_strain',
    project_id         INTEGER REFERENCES projects(project_id),
    created_at         TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at         TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE (tenant_id, collection_id)
);
"""


def _migrate_organisms_table(conn):
    """Upgrading from v3.0 (or an earlier v4.0 build): the organisms table
    had a bare UNIQUE on collection_id, which would stop two different
    tenants from both landing on the same code (e.g. both registering
    Saccharomyces cerevisiae as their first strain). Rebuilds under the
    current UNIQUE(tenant_id, collection_id) definition. A no-op once
    already in that shape."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='organisms'").fetchone()
    sql = row["sql"] or "" if row else ""
    if row and "UNIQUE(tenant_id, collection_id)" not in sql and "UNIQUE (tenant_id, collection_id)" not in sql:
        _rebuild_table(conn, "organisms", ORGANISMS_TABLE)

NEW_MODEL_COLUMNS = {"tenant_id": "INTEGER REFERENCES tenants(tenant_id)"}

NEW_PLATE_IMAGE_COLUMNS = {
    "morphology_json": "TEXT", "cv_morphology_json": "TEXT",
    "bg_marker_x": "REAL", "bg_marker_y": "REAL",
    "qc_status": "TEXT", "qc_notes": "TEXT",
    "detected_artifacts": "TEXT", "ai_analyzed_at": "TEXT",
    "uploaded_by": "TEXT", "upload_timestamp": "TEXT",
    "colony_count": "INTEGER", "colony_coordinates": "TEXT",
    "segmentation_confidence": "REAL",
    # Per-plate media + incubation conditions -- different plates in the same
    # upload batch can use different media/atmosphere, so these live on each
    # plate_images row rather than the strain as a whole (see CHANGELOG v2.0).
    "media": "TEXT", "atmosphere": "TEXT", "captured_time": "TEXT",
    # A lab photographs more than plates: gels, slides, instrument screens, the
    # sample itself. Everything is kept against the record; only a culture plate
    # is offered the dish crop, the coverage estimate and the relief model,
    # because those only mean anything on a plate.
    "image_type": "TEXT",
    "tenant_id": "INTEGER REFERENCES tenants(tenant_id)",
}

IMAGE_TYPES = ["Culture plate", "Gel or blot", "Microscopy", "Instrument readout",
               "Sample or specimen", "Equipment or setup", "Other"]
PLATE_IMAGE_TYPE = "Culture plate"

NEW_BREWING_RELEVANCE_COLUMNS = {
    "spoilage_score": "REAL", "relevance_category": "TEXT",
    "ai_rationale": "TEXT", "ai_assessed_at": "TEXT",
    "tenant_id": "INTEGER REFERENCES tenants(tenant_id)",
}

NEW_ACCESSION_COLUMNS = {"tenant_id": "INTEGER REFERENCES tenants(tenant_id)"}
NEW_TAG_COLUMNS = {"tenant_id": "INTEGER REFERENCES tenants(tenant_id)"}

# Culture-collection cross-references (NCYC/DSM/ATCC/CBS, yeast labs...). The
# original schema.sql had a bare UNIQUE(culture_collection, accession_number)
# -- fine for one lab, but two different labs legitimately referencing the
# same external accession (both importing "NCYC 1245", say) would collide
# under it. Rebuilt under UNIQUE(tenant_id, culture_collection,
# accession_number) the same way labs.name was (see _migrate_accessions_table).
ACCESSIONS_TABLE = """
CREATE TABLE IF NOT EXISTS accessions (
    accession_id       INTEGER PRIMARY KEY,
    organism_id        INTEGER NOT NULL REFERENCES organisms(organism_id) ON DELETE CASCADE,
    tenant_id          INTEGER REFERENCES tenants(tenant_id),
    culture_collection TEXT    NOT NULL,
    accession_number   TEXT    NOT NULL,
    date_acquired      TEXT,
    UNIQUE (tenant_id, culture_collection, accession_number)
);
"""


def _migrate_accessions_table(conn):
    """Upgrading from v3.0: the accessions table had a bare UNIQUE
    (culture_collection, accession_number), which would stop two different
    tenants from each holding a record for the same external accession.
    Rebuilds under the current UNIQUE(tenant_id, culture_collection,
    accession_number) definition. A no-op once already in that shape."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='accessions'").fetchone()
    if row and "UNIQUE (tenant_id" not in (row["sql"] or "") and "UNIQUE(tenant_id" not in (row["sql"] or ""):
        _rebuild_table(conn, "accessions", ACCESSIONS_TABLE)

# Platform-level record of each signed-up lab. is_active lets the platform
# superadmin suspend a lab (e.g. an abuse or billing issue) without deleting
# its data -- a suspended lab's accounts can no longer log in.
APP_VERSION = "5.8.0"
# The name shown in pages, the browser tab and the phone app icon, for an
# institution that wants its own.
PRODUCT_NAME = (os.environ.get("PRODUCT_NAME") or "BenchStock").strip()[:60] or "BenchStock"
app.jinja_env.globals["product_name"] = PRODUCT_NAME


def ai_available():
    """Whether the AI helpers are usable here.

    They are off unless the lab supplies its own Anthropic API key, bought from
    Anthropic and paid for by the lab, because using them sends the record text
    in question to a service outside the lab. Everything else in BenchStock
    works with no network at all, so the pages that need the key stay out of
    sight until somebody sets one.
    """
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


app.jinja_env.globals["ai_available"] = ai_available

# Messages sent from the public Contact page. They are read by the platform's
# primary administrator (the superadmin) on the Platform admin page. tenant_id /
# user_id are filled from the signed-in session, never from the form, so a
# message can't claim to come from someone else's lab.
CONTACT_MESSAGES_TABLE = """
CREATE TABLE IF NOT EXISTS contact_messages (
    message_id  INTEGER PRIMARY KEY,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    category    TEXT NOT NULL,
    name        TEXT,
    email       TEXT,
    message     TEXT NOT NULL,
    tenant_id   INTEGER,
    username    TEXT,
    is_read     INTEGER NOT NULL DEFAULT 0
);
"""

TENANTS_TABLE = """
CREATE TABLE IF NOT EXISTS tenants (
    tenant_id  INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    is_active  INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    join_code  TEXT
);
"""

# Activation codes: creating a NEW lab (which makes you that lab's admin) needs a
# single-use code issued by the platform's primary administrator (the
# superadmin), so a stranger who can reach the install can't just set up a lab.
# Codes are consumed when a lab is created, and expire after ACTIVATION_CODE_DAYS.
ACTIVATION_CODES_TABLE = """
CREATE TABLE IF NOT EXISTS activation_codes (
    code_id             INTEGER PRIMARY KEY,
    code                TEXT NOT NULL UNIQUE,
    note                TEXT,
    created_at          TEXT NOT NULL DEFAULT (datetime('now')),
    expires_at          TEXT NOT NULL,
    used_at             TEXT,
    used_by_tenant_id   INTEGER
);
"""

REVIVAL_LOG_TABLE = """
CREATE TABLE IF NOT EXISTS revival_log (
    log_id              INTEGER PRIMARY KEY,
    organism_id         INTEGER NOT NULL REFERENCES organisms(organism_id) ON DELETE CASCADE,
    revival_date        TEXT    NOT NULL,
    revival_time        TEXT,
    performed_by        TEXT,
    growth_success      TEXT CHECK (growth_success IN ('pass','fail')),
    contamination_notes TEXT,
    colony_count        INTEGER,
    created_at          TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_revival_org ON revival_log(organism_id);
"""

# Manually entered by the person doing the revival check (a hand count of
# colonies/CFUs on the viability plate) -- added after we removed automatic
# colony counting from plate-photo uploads (see CHANGELOG v1.7). Migrated in
# for any revival_log table created before this column existed.
NEW_REVIVAL_LOG_COLUMNS = {"colony_count": "INTEGER", "revival_time": "TEXT",
                          "tenant_id": "INTEGER REFERENCES tenants(tenant_id)",
                          # 5.3: a wrong entry is voided (kept, with who, when and why), not deleted
                          "voided_at": "TEXT", "voided_by": "TEXT", "void_reason": "TEXT",
                          "entered_by_user": "TEXT"}

GRAM_STAIN_IMAGES_TABLE = """
CREATE TABLE IF NOT EXISTS gram_stain_images (
    image_id         INTEGER PRIMARY KEY,
    organism_id      INTEGER NOT NULL REFERENCES organisms(organism_id) ON DELETE CASCADE,
    file_path        TEXT,
    result           TEXT CHECK (result IN ('positive','negative','variable','not_done')),
    magnification    TEXT,
    stained_by       TEXT,
    stain_date       TEXT,
    stain_time       TEXT,
    notes            TEXT,
    uploaded_by      TEXT,
    upload_timestamp TEXT,
    created_at       TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_gram_org ON gram_stain_images(organism_id);
"""

# Migrated in for any gram_stain_images table created before this column
# existed (same pattern as NEW_REVIVAL_LOG_COLUMNS above).
NEW_GRAM_STAIN_IMAGE_COLUMNS = {"stain_time": "TEXT",
                               "tenant_id": "INTEGER REFERENCES tenants(tenant_id)"}

FEEDBACK_TABLE = """
CREATE TABLE IF NOT EXISTS feedback (
    feedback_id  INTEGER PRIMARY KEY,
    tenant_id    INTEGER REFERENCES tenants(tenant_id),
    rating       INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
    ease         TEXT    NOT NULL,
    most_used    TEXT,
    improvement  TEXT,
    name         TEXT,
    submitted_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""
NEW_FEEDBACK_COLUMNS = {
    "tenant_id": "INTEGER REFERENCES tenants(tenant_id)",
    "answers": "TEXT",                      # JSON of the longer questionnaire
    "sus_score": "REAL",                    # System Usability Scale, 0 to 100
    "consent_research": "INTEGER DEFAULT 0",
    "contact_email": "TEXT",
    "app_version": "TEXT",
    "strains_count": "INTEGER",             # measured when the response is sent
    "plates_count": "INTEGER",
    "revival_checks_count": "INTEGER",
    "strains_with_location": "INTEGER",
    "days_in_use": "INTEGER",
}

# Named individual accounts (see README "Accounts & access"). Passwords are
# never stored in plain text -- only a salted hash (werkzeug's
# generate_password_hash). is_active lets admin revoke a departed
# colleague's access without deleting their name from history everywhere
# else (added_by/performed_by fields are plain text, not a foreign key, so
# a deactivated or renamed account never breaks old records). Every account
# belongs to exactly one lab (tenant_id) except the platform superadmin
# (tenant_id NULL, role='superadmin') -- see "Accounts & access" in the
# README and CHANGELOG v4.0. The valid-roles list is enforced in code
# (USER_ROLE_CHOICES / is_superadmin checks), not a DB-level CHECK, so a
# new role can be added later without a table rebuild.
# Projects (stage 1 of the research edition). A project is a walled-off space
# inside one lab: every record belongs to exactly one project, and a person
# sees a record only when they are an active member of its project. Lab
# administrators see every project of their own lab. People join a project
# with its access code and the owner's approval. Roles inside a project:
# 'owner' (manage members, code and settings), 'editor' (change records) and
# 'viewer' (read only).
PROJECTS_TABLE = """
CREATE TABLE IF NOT EXISTS projects (
    project_id      INTEGER PRIMARY KEY,
    tenant_id       INTEGER NOT NULL REFERENCES tenants(tenant_id),
    name            TEXT    NOT NULL,
    category        TEXT,
    description     TEXT,
    status          TEXT    NOT NULL DEFAULT 'active',
    owner_user_id   INTEGER REFERENCES users(user_id),
    access_code     TEXT,
    code_created_at TEXT,
    is_default      INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE (tenant_id, owner_user_id, name)
);
CREATE TABLE IF NOT EXISTS project_plan (
    project_id   INTEGER PRIMARY KEY REFERENCES projects(project_id) ON DELETE CASCADE,
    tenant_id    INTEGER NOT NULL,
    aim          TEXT,
    question     TEXT,
    approach     TEXT,
    outputs      TEXT,
    starts_on    TEXT,
    ends_on      TEXT,
    written_by   TEXT,
    updated_at   TEXT
);
CREATE TABLE IF NOT EXISTS project_tasks (
    task_id      INTEGER PRIMARY KEY,
    project_id   INTEGER NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    tenant_id    INTEGER NOT NULL,
    title        TEXT NOT NULL,
    detail       TEXT,
    assigned_to  INTEGER REFERENCES users(user_id),
    due_on       TEXT,
    state        TEXT NOT NULL DEFAULT 'to do',
    is_milestone INTEGER NOT NULL DEFAULT 0,
    set_by       TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    done_at      TEXT
);
CREATE INDEX IF NOT EXISTS idx_project_tasks ON project_tasks(project_id, state);
CREATE INDEX IF NOT EXISTS idx_project_tasks_who ON project_tasks(assigned_to, state);
CREATE TABLE IF NOT EXISTS project_comments (
    comment_id   INTEGER PRIMARY KEY,
    project_id   INTEGER NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    tenant_id    INTEGER NOT NULL,
    task_id      INTEGER REFERENCES project_tasks(task_id) ON DELETE CASCADE,
    body         TEXT NOT NULL,
    written_by   TEXT,
    user_id      INTEGER REFERENCES users(user_id),
    written_at   TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_project_comments ON project_comments(project_id, comment_id);
CREATE TABLE IF NOT EXISTS project_progress (
    entry_id    INTEGER PRIMARY KEY,
    project_id  INTEGER NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    tenant_id   INTEGER NOT NULL,
    stage       TEXT,
    percent     INTEGER,
    note        TEXT,
    entered_by  TEXT,
    entered_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_project_progress ON project_progress(project_id, entry_id DESC);
CREATE TABLE IF NOT EXISTS project_members (
    project_id  INTEGER NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    user_id     INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    role        TEXT    NOT NULL DEFAULT 'viewer',
    status      TEXT    NOT NULL DEFAULT 'active',
    joined_at   TEXT    NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (project_id, user_id)
);
"""

# Who gave or lost access to what, and when. Rows are only ever added: the
# application never edits or deletes them, so the history survives a project
# being renamed, archived or deleted (its name is copied into each row).
PROJECT_LOG_TABLE = """
CREATE TABLE IF NOT EXISTS project_access_log (
    log_id         INTEGER PRIMARY KEY,
    tenant_id      INTEGER NOT NULL,
    project_id     INTEGER,
    project_name   TEXT,
    at             TEXT NOT NULL DEFAULT (datetime('now')),
    actor_user_id  INTEGER,
    actor_name     TEXT,
    action         TEXT NOT NULL,
    target_user_id INTEGER,
    target_name    TEXT,
    detail         TEXT
);
CREATE INDEX IF NOT EXISTS idx_access_log_project ON project_access_log(project_id);
CREATE TABLE IF NOT EXISTS code_failures (
    user_id  INTEGER NOT NULL,
    at       TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_code_failures_user ON code_failures(user_id);
"""

USERS_TABLE = """
CREATE TABLE IF NOT EXISTS users (
    user_id             INTEGER PRIMARY KEY,
    tenant_id           INTEGER REFERENCES tenants(tenant_id),
    username            TEXT    NOT NULL UNIQUE,
    password_hash       TEXT    NOT NULL,
    role                TEXT    NOT NULL,
    full_name           TEXT,
    is_active           INTEGER NOT NULL DEFAULT 1,
    failed_login_count  INTEGER NOT NULL DEFAULT 0,
    locked_until        TEXT,
    created_at          TEXT    NOT NULL DEFAULT (datetime('now'))
);
"""
NEW_USERS_COLUMNS = {
    "tenant_id": "INTEGER REFERENCES tenants(tenant_id)",
    # Login lockout (see _check_login_rate_limit / the login route): a count
    # of consecutive failed password attempts and, once it crosses the
    # threshold, how long the account stays locked. Both reset to 0/NULL on
    # any successful login.
    "failed_login_count": "INTEGER NOT NULL DEFAULT 0",
    "locked_until": "TEXT",
    # Someone who joined a lab with its join code waits here (is_active=0,
    # pending_approval=1) until one of the lab's admins approves them.
    "pending_approval": "INTEGER NOT NULL DEFAULT 0",
}

# Admin-managed list of source labs, offered as a dropdown when a sample's
# source is 'lab' (see organisms.sample_source_lab_id) -- where a physical
# sample came from, not to be confused with the tenants table above (the
# lab account that owns this data). Kept as a real table rather than a
# free-text suggestion (unlike media/atmosphere) because the whole point
# here is a controlled, per-lab-account-curated list. Scoped per tenant, so
# two different lab accounts can each have their own "Central QC Lab"
# entry without colliding (hence UNIQUE(tenant_id, name), not a bare
# UNIQUE(name)).
LABS_TABLE = """
CREATE TABLE IF NOT EXISTS labs (
    lab_id     INTEGER PRIMARY KEY,
    tenant_id  INTEGER REFERENCES tenants(tenant_id),
    name       TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(tenant_id, name)
);
"""
NEW_LABS_COLUMNS = {"tenant_id": "INTEGER REFERENCES tenants(tenant_id)"}


# Per-lab custom fields (see CHANGELOG v4.3): a lab defines extra fields for
# its own strains (e.g. "Isolation source", "Biosafety level", "Batch") and
# every strain can carry a value for each. Values are stored as text and
# validated against the field's type when saved.
CUSTOM_FIELDS_TABLE = """
CREATE TABLE IF NOT EXISTS custom_fields (
    field_id   INTEGER PRIMARY KEY,
    tenant_id  INTEGER NOT NULL REFERENCES tenants(tenant_id),
    name       TEXT NOT NULL,
    field_type TEXT NOT NULL DEFAULT 'text' CHECK (field_type IN ('text','number','date','choice')),
    choices    TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (tenant_id, name)
);
CREATE TABLE IF NOT EXISTS custom_field_values (
    organism_id INTEGER NOT NULL REFERENCES organisms(organism_id) ON DELETE CASCADE,
    field_id    INTEGER NOT NULL REFERENCES custom_fields(field_id) ON DELETE CASCADE,
    tenant_id   INTEGER NOT NULL REFERENCES tenants(tenant_id),
    value       TEXT NOT NULL,
    PRIMARY KEY (organism_id, field_id)
);
"""
MAX_CUSTOM_FIELDS = 30


def _ensure_columns(conn, table, columns):
    """Add any missing columns. Returns the names that were added."""
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    added = []
    for col, decl in columns.items():
        if col not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
            added.append(col)
    return added


def _rebuild_table(conn, table, create_sql, column_map=None):
    """Rebuild `table` under the new `create_sql` definition, copying every
    row across. Used only for the handful of constraints SQLite won't let
    ALTER TABLE change in place (a CHECK, or a UNIQUE that needs to become a
    composite one) -- see _migrate_users_table() and _migrate_labs_table().
    `column_map` renames/computes a destination column from the old row
    when the two schemas don't share a name 1:1; columns present in the new
    table but absent from the old one (and not in column_map) are left at
    their default/NULL. Safe to run more than once: if `table` is already
    the new shape this is a no-op copy.

    Follows SQLite's own documented procedure for this
    (https://www.sqlite.org/lang_altertable.html, "Making other kinds of
    table schema changes"): foreign keys are turned off around the
    drop-and-rename. Without that, dropping the old table with FK
    enforcement on doesn't just fail or block -- SQLite treats it as an
    implicit delete of every row and cascades to every child table with
    ON DELETE CASCADE, silently wiping out everything that referenced it
    (this bit organisms specifically: accessions/plate_images/models/
    brewing_relevance/tags/revival_log/gram_stain_images all cascade off
    organism_id). PRAGMA foreign_keys can't be changed mid-transaction, so
    this commits first and the caller's own transaction resumes after."""
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        tmp = f"{table}__migrating"
        conn.execute(f"DROP TABLE IF EXISTS {tmp}")
        conn.executescript(create_sql.replace(f"EXISTS {table} ", f"EXISTS {tmp} ", 1)
                           .replace(f"TABLE {table} ", f"TABLE {tmp} ", 1))
        old_cols = [row["name"] for row in conn.execute(f"PRAGMA table_info({table})")]
        new_cols = [row["name"] for row in conn.execute(f"PRAGMA table_info({tmp})")]
        column_map = column_map or {}
        select_cols = []
        insert_cols = []
        for col in new_cols:
            if col in old_cols:
                select_cols.append(col)
                insert_cols.append(col)
            elif col in column_map:
                select_cols.append(column_map[col])
                insert_cols.append(col)
        conn.execute(
            f"INSERT INTO {tmp} ({', '.join(insert_cols)}) "
            f"SELECT {', '.join(select_cols)} FROM {table}")
        conn.execute(f"DROP TABLE {table}")
        conn.execute(f"ALTER TABLE {tmp} RENAME TO {table}")
        conn.commit()
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def _migrate_users_table(conn):
    """Upgrading from v3.0: the users table was created with
    CHECK (role IN ('admin','user')), which blocks inserting a
    'superadmin' row. SQLite can't drop a CHECK constraint with ALTER
    TABLE, so this rebuilds the table under the current USERS_TABLE
    definition (no CHECK; roles are validated in code instead) the first
    time it's needed. A no-op once the table is already in that shape."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='users'").fetchone()
    if row and "CHECK" in (row["sql"] or ""):
        _rebuild_table(conn, "users", USERS_TABLE)


def _migrate_labs_table(conn):
    """Upgrading from v3.0: the labs table had a bare UNIQUE(name), which
    would stop two different tenants from each having their own
    identically-named source lab. Rebuilds under the current UNIQUE
    (tenant_id, name) definition. A no-op once already in that shape."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='labs'").fetchone()
    if row and "UNIQUE(tenant_id" not in (row["sql"] or ""):
        _rebuild_table(conn, "labs", LABS_TABLE)


# Every tenant-owned table, used by the legacy-data migration and by the
# per-tenant export/admin helpers below. organisms is listed first since
# everything else hangs off organism_id.
TENANT_SCOPED_TABLES = [
    "organisms", "accessions", "plate_images", "models", "brewing_relevance",
    "tags", "revival_log", "gram_stain_images", "feedback", "labs",
]


def _normalize_stored_paths(conn):
    """Saved file paths always use forward slashes. Versions that ran on Windows
    stored model paths like "models\\x.stl" (Python's native separator there),
    which made every 3D model and STL download a "not found". Repairs them in
    place; a no-op once they're all clean."""
    for table in ("models", "plate_images", "gram_stain_images"):
        conn.execute(f"UPDATE {table} SET file_path=REPLACE(file_path, char(92), '/') "
                     f"WHERE file_path LIKE '%' || char(92) || '%'")
    conn.commit()


def _free_username(conn, base):
    """base, or base-2, base-3... -- whichever isn't taken yet."""
    name, n = base, 1
    while conn.execute("SELECT 1 FROM users WHERE username=?", (name,)).fetchone():
        n += 1
        name = f"{base}-{n}"
    return name


def _migrate_legacy_single_tenant_data(conn):
    """Upgrading from a pre-v4.0, single-tenant install: every data table
    already has rows, all with tenant_id NULL, and no tenants table entry
    exists for them yet. Creates one "Default Lab" tenant and backfills
    every NULL tenant_id (including any pre-existing admin/user accounts,
    who keep their role, just now scoped to that lab) so the upgrade
    doesn't lose or orphan any data. Does nothing on a brand-new install
    (no users yet at all) or one that's already been migrated (no NULL
    tenant_id rows left anywhere)."""
    legacy_user = conn.execute(
        "SELECT 1 FROM users WHERE tenant_id IS NULL AND role IN ('admin','user') LIMIT 1"
    ).fetchone()
    # An install from before accounts existed (v2.x) has strains but no users at
    # all. Its data still has to land in a lab someone can sign in to.
    legacy_data = conn.execute("SELECT 1 FROM organisms WHERE tenant_id IS NULL LIMIT 1").fetchone()
    if not legacy_user and not legacy_data:
        return None
    cur = conn.execute("INSERT INTO tenants (name) VALUES ('Default Lab')")
    tenant_id = cur.lastrowid
    for table in TENANT_SCOPED_TABLES:
        conn.execute(f"UPDATE {table} SET tenant_id=? WHERE tenant_id IS NULL", (tenant_id,))
    conn.execute(
        "UPDATE users SET tenant_id=? WHERE tenant_id IS NULL AND role IN ('admin','user')",
        (tenant_id,))
    conn.commit()
    print("Upgrading from a single-lab install: existing data and accounts "
         "were moved into a new \"Default Lab\". Rename it any time from "
         "the Admin page.")
    if legacy_user:
        return None
    # No accounts existed before, so create the lab's first admin; nobody could
    # otherwise open the data that was just moved in.
    username = _free_username(conn, "labadmin")
    password = secrets.token_urlsafe(9)
    conn.execute("INSERT INTO users (tenant_id, username, password_hash, role, full_name) "
                 "VALUES (?, ?, ?, 'admin', 'Lab admin')",
                 (tenant_id, username, generate_password_hash(password)))
    conn.commit()
    return username, password


PROJECT_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"   # no look-alike characters


def _new_project_code():
    return "".join(secrets.choice(PROJECT_CODE_ALPHABET) for _ in range(8))


def _make_default_project(conn, tenant_id, owner_user_id):
    """Create the lab's first project, "General", and return its id. Records
    that existed before projects did live here, so nothing is lost on upgrade."""
    row = conn.execute("SELECT project_id FROM projects WHERE tenant_id=? AND is_default=1",
                       (tenant_id,)).fetchone()
    if row:
        return row["project_id"]
    cur = conn.execute(
        "INSERT INTO projects (tenant_id, name, category, description, owner_user_id, access_code, "
        "code_created_at, is_default) VALUES (?, 'General', 'Lab collection', "
        "'The lab''s shared collection. Records that existed before projects were added are here.', "
        "?, ?, datetime('now'), 1)", (tenant_id, owner_user_id, _new_project_code()))
    pid = cur.lastrowid
    if owner_user_id:
        conn.execute("INSERT OR IGNORE INTO project_members (project_id, user_id, role, status) "
                     "VALUES (?, ?, 'owner', 'active')", (pid, owner_user_id))
    return pid


def _migrate_projects(conn):
    """Upgrading from a release without projects: every lab gets a "General"
    project holding all of its existing records, and the lab's existing
    accounts keep the access they had (administrators own it, everyone else
    can edit it). A no-op once every record belongs to a project."""
    for t in conn.execute("SELECT tenant_id FROM tenants").fetchall():
        tid = t["tenant_id"]
        orphan = conn.execute("SELECT 1 FROM organisms WHERE tenant_id=? AND project_id IS NULL LIMIT 1",
                              (tid,)).fetchone()
        has_default = conn.execute("SELECT 1 FROM projects WHERE tenant_id=? AND is_default=1", (tid,)).fetchone()
        if not orphan and has_default:
            continue
        first_admin = conn.execute("SELECT user_id FROM users WHERE tenant_id=? AND role='admin' "
                                   "ORDER BY user_id LIMIT 1", (tid,)).fetchone()
        pid = _make_default_project(conn, tid, first_admin["user_id"] if first_admin else None)
        if orphan:
            conn.execute("UPDATE organisms SET project_id=? WHERE tenant_id=? AND project_id IS NULL", (pid, tid))
            for u in conn.execute("SELECT user_id, role FROM users WHERE tenant_id=? AND is_active=1",
                                  (tid,)).fetchall():
                conn.execute("INSERT OR IGNORE INTO project_members (project_id, user_id, role, status) "
                             "VALUES (?, ?, ?, 'active')",
                             (pid, u["user_id"], "owner" if u["role"] == "admin" else "editor"))
    conn.commit()


def _bootstrap_superadmin(conn):
    """Create the one platform superadmin account if none exists yet (fresh
    install, or an install upgrading from before labs had their own
    accounts). The superadmin isn't scoped to any lab (tenant_id NULL) --
    it can only see the /superadmin dashboard (names, counts, suspend/
    reactivate), never a lab's actual catalog data. Username/password can
    be set via ADMIN_USERNAME/ADMIN_PASSWORD (e.g. in .env); otherwise a
    random password is generated and printed once to the console at
    startup. Each individual lab gets its own first admin account through
    self-service sign-up (/signup), not through this."""
    has_superadmin = conn.execute("SELECT 1 FROM users WHERE role='superadmin' LIMIT 1").fetchone()
    if has_superadmin:
        return None
    username = os.environ.get("ADMIN_USERNAME", "superadmin").strip() or "superadmin"
    if conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
        # An existing lab account already uses this name (an upgraded install's old
        # admin, say). Starting up must not fail over it: pick a free name instead.
        taken = username
        username = _free_username(conn, f"{username}-platform")
        print(f"Note: an account named \"{taken}\" already exists, so the platform "
              f"superadmin account is named \"{username}\" instead.")
    password = os.environ.get("ADMIN_PASSWORD", "").strip() or secrets.token_urlsafe(9)
    conn.execute(
        "INSERT INTO users (tenant_id, username, password_hash, role, full_name) "
        "VALUES (NULL, ?, ?, 'superadmin', ?)",
        (username, generate_password_hash(password), "Platform Superadmin"))
    conn.commit()
    return (username, password) if not os.environ.get("ADMIN_PASSWORD") else None


# --- Lab join codes -------------------------------------------------------
# Sign-up with a lab name always creates a NEW lab. To let a colleague join an
# EXISTING lab (and see the same data), each lab has a join code that its admin
# shares; entering it at sign-up creates a normal 'user' account in that lab.
# 8 characters from an alphabet without look-alikes (no 0/O, 1/I/L) = 32^8
# (~10^12) possibilities, and sign-up attempts are rate-limited per address.
JOIN_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def _new_join_code():
    return "".join(secrets.choice(JOIN_CODE_ALPHABET) for _ in range(8))


def _normalize_join_code(raw):
    return re.sub(r"[^A-Z0-9]", "", (raw or "").upper())


def _show_join_code(code):
    return f"{code[:4]}-{code[4:]}" if code and len(code) == 8 else (code or "")


def _ensure_join_codes(conn):
    """Give every lab that has no join code one (existing installs, and any lab
    created by an older path)."""
    for row in conn.execute("SELECT tenant_id FROM tenants WHERE join_code IS NULL OR join_code=''").fetchall():
        conn.execute("UPDATE tenants SET join_code=? WHERE tenant_id=?", (_new_join_code(), row["tenant_id"]))
    conn.commit()


def _lab_name_taken(conn, name, except_tenant_id=None):
    row = conn.execute(
        "SELECT tenant_id FROM tenants WHERE lower(trim(name))=lower(trim(?)) AND tenant_id IS NOT ?",
        (name, except_tenant_id)).fetchone()
    return row is not None


ACTIVATION_CODE_DAYS = 14
ACTIVATION_CODE_ALPHABET = JOIN_CODE_ALPHABET


def require_activation_code():
    """New labs need an activation code unless REQUIRE_ACTIVATION_CODE=0 is set
    (for a private single-user install). Read per request so tests can flip it."""
    if "REQUIRE_ACTIVATION_CODE_OVERRIDE" in app.config:
        return bool(app.config["REQUIRE_ACTIVATION_CODE_OVERRIDE"])
    return os.environ.get("REQUIRE_ACTIVATION_CODE", "1").strip().lower() not in ("0", "false", "no", "off")


def _new_activation_code():
    raw = "".join(secrets.choice(ACTIVATION_CODE_ALPHABET) for _ in range(10))
    return f"{raw[:5]}-{raw[5:]}"


def _normalize_activation_code(raw):
    c = re.sub(r"[^A-Z0-9]", "", (raw or "").upper())
    return f"{c[:5]}-{c[5:]}" if len(c) == 10 else c


def reset_superadmin_password(conn, new_password):
    """Set a new password for the platform superadmin and clear any lockout.
    Used by reset_superadmin.py, run on the machine that hosts the app."""
    row = conn.execute("SELECT user_id, username FROM users WHERE role='superadmin' LIMIT 1").fetchone()
    if row is None:
        return None
    conn.execute("UPDATE users SET password_hash=?, failed_login_count=0, locked_until=NULL, is_active=1, "
                 "totp_enabled=0, totp_secret_enc=NULL, totp_last_step=NULL, recovery_codes=NULL "
                 "WHERE user_id=?", (generate_password_hash(new_password), row["user_id"]))
    import password_reset
    password_reset.new_stamp(conn, row["user_id"])
    conn.commit()
    return row["username"]


def ensure_schema(conn):
    conn.executescript(TENANTS_TABLE)
    conn.executescript(ACTIVATION_CODES_TABLE)
    conn.commit()
    _ensure_columns(conn, "tenants", {"join_code": "TEXT"})
    organism_added = _ensure_columns(conn, "organisms", NEW_ORGANISM_COLUMNS)
    _ensure_columns(conn, "models", NEW_MODEL_COLUMNS)
    _ensure_columns(conn, "plate_images", NEW_PLATE_IMAGE_COLUMNS)
    _ensure_columns(conn, "brewing_relevance", NEW_BREWING_RELEVANCE_COLUMNS)
    _ensure_columns(conn, "accessions", NEW_ACCESSION_COLUMNS)
    _ensure_columns(conn, "tags", NEW_TAG_COLUMNS)
    conn.executescript(REVIVAL_LOG_TABLE)
    conn.executescript(GRAM_STAIN_IMAGES_TABLE)
    conn.executescript(FEEDBACK_TABLE)
    conn.executescript(CONTACT_MESSAGES_TABLE)
    conn.executescript(USERS_TABLE)
    conn.executescript(PROJECTS_TABLE)
    conn.executescript(PROJECT_LOG_TABLE)
    import genomics
    genomics.ensure_schema(conn)
    import signin
    signin.ensure_schema(conn)
    import password_reset
    password_reset.ensure_schema(conn)
    import records
    records.ensure_schema(conn)
    _audit.ensure_schema(conn)          # 5.3: change history, recycle bin, defined storage
    _recycle.ensure_schema(conn)
    _storage.ensure_schema(conn)
    _stock.ensure_schema(conn)          # 5.4: stock, aliquots, files, box checks
    _attachments.ensure_schema(conn)
    _scan.ensure_schema(conn)
    conn.execute("UPDATE organisms SET data_category=? WHERE data_category IS NULL OR data_category=''",
                 (DEFAULT_DATA_CATEGORY,))
    conn.executescript(LABS_TABLE)
    conn.executescript(CUSTOM_FIELDS_TABLE)
    _ensure_columns(conn, "revival_log", NEW_REVIVAL_LOG_COLUMNS)
    if "revival_baseline_date" in organism_added:
        _backfill_revival_baselines(conn)
    _ensure_columns(conn, "gram_stain_images", NEW_GRAM_STAIN_IMAGE_COLUMNS)
    _ensure_columns(conn, "feedback", NEW_FEEDBACK_COLUMNS)
    _ensure_columns(conn, "users", NEW_USERS_COLUMNS)
    _reminders.ensure_schema(conn)      # 5.3: reminder emails (needs the users table above)
    # Before 5.3 the edit form wrote the word "None" into empty brewing fields; clear those
    for col in ("role", "attenuation_min", "attenuation_max", "temp_range_c", "flavor_compounds",
                "off_flavor_potential", "spoilage_risk", "application_notes"):
        conn.execute(f"UPDATE brewing_relevance SET {col}=NULL WHERE CAST({col} AS TEXT)='None'")
    _ensure_columns(conn, "labs", NEW_LABS_COLUMNS)
    conn.commit()
    _migrate_users_table(conn)
    _migrate_labs_table(conn)
    _migrate_accessions_table(conn)
    _migrate_organisms_table(conn)
    conn.commit()
    _normalize_stored_paths(conn)
    legacy_admin = _migrate_legacy_single_tenant_data(conn)
    if legacy_admin:
        print("=" * 60)
        print("Your existing strains were moved into a lab called \"Default Lab\".")
        print("This version needs an account to sign in, so one was created for it:")
        print(f"  Username: {legacy_admin[0]}")
        print(f"  Password: {legacy_admin[1]}")
        print("  Sign in with it, then change the password from the Admin page.")
        print("=" * 60)
    _ensure_join_codes(conn)
    _migrate_projects(conn)
    genomics.move_samples_to_records(conn)
    generated = _bootstrap_superadmin(conn)
    if generated:
        username, password = generated
        print("=" * 60)
        print("First run: created the platform superadmin account.")
        print(f"  Username: {username}")
        print(f"  Password: {password}")
        print("  (Set ADMIN_USERNAME / ADMIN_PASSWORD in .env to choose your own instead.)")
        print("  A new lab needs an activation code: log in as the superadmin, open")
        print("  Platform admin, and create one, then give it to the lab at /signup.")
        print("=" * 60)


def set_write_mode():
    """Put the database in write-ahead logging mode, once per install.

    In the older rollback mode a page being read had to wait for a save to
    finish and the other way round. With write-ahead logging, reading and
    writing go on at the same time, which roughly doubled the work done per
    second in a test with several people saving and reading at once. The
    setting is kept in the database file, so this is a no-op after the first
    run. A database on a network share can't use it, hence the quiet failure.
    """
    try:
        conn = sqlite3.connect(DB_PATH, timeout=BUSY_WAIT_MS / 1000.0)
        mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        conn.close()
        return mode
    except sqlite3.Error as e:
        app.logger.warning("Could not turn on write-ahead logging: %s", e)
        return None


def init_db_if_needed():
    if not DB_PATH.exists():
        _build_db()
        set_write_mode()
        return
    set_write_mode()
    conn = db()
    has = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='organisms'"
    ).fetchone()
    if has is None:
        conn.close()
        _build_db()
    else:
        ensure_schema(conn)
        conn.close()


def _build_db():
    conn = db()
    conn.executescript((BASE / "schema.sql").read_text(encoding="utf-8"))
    ensure_schema(conn)
    conn.close()


def seed_example_data(conn, tenant_id):
    """Insert the illustrative example strains (seed_data.py) into one
    lab's catalog -- offered as a checkbox at sign-up so a newly created lab
    isn't staring at an empty catalog. Safe to call when the organisms table
    already holds other tenants' rows: each seed organism's real,
    DB-assigned organism_id is tracked and used to link its accessions/
    tags/brewing_relevance rows, rather than assuming (as the old
    single-tenant _build_db() could) that the table was empty beforehand."""
    from seed_data import build_seed_rows
    default_pid = _make_default_project(conn, tenant_id, None)
    orgs, accs, tgs, rels = build_seed_rows()
    logical_to_real = {}
    for i, o in enumerate(orgs, start=1):
        cur = conn.execute(
            """INSERT INTO organisms
               (tenant_id, collection_id, genus, species, strain, full_name, ncbi_taxonomy_id, notes,
                collection_type, gram_stain, added_by, viability_category, revival_interval_days, last_revival_date,
                project_id)
               VALUES (:tenant_id, :collection_id, :genus, :species, :strain, :full_name, :ncbi_taxonomy_id, :notes,
                       :collection_type, :gram_stain, :added_by, :viability_category, :revival_interval_days, :last_revival_date,
                       :project_id)""",
            {**o, "tenant_id": tenant_id, "project_id": default_pid,
             "collection_id": o["collection_id"].replace("MDL-", f"{ID_PREFIX}-", 1)})
        logical_to_real[i] = cur.lastrowid
    for a in accs:
        conn.execute(
            "INSERT INTO accessions (tenant_id, organism_id, culture_collection, accession_number) "
            "VALUES (?, ?, ?, ?)",
            (tenant_id, logical_to_real[a["organism_id"]], a["culture_collection"], a["accession_number"]))
    for t in tgs:
        conn.execute("INSERT INTO tags (tenant_id, organism_id, tag) VALUES (?, ?, ?)",
                     (tenant_id, logical_to_real[t["organism_id"]], t["tag"]))
    for r in rels:
        conn.execute("""INSERT INTO brewing_relevance
            (tenant_id, organism_id, role, attenuation_min, attenuation_max, temp_range_c,
             flavor_compounds, off_flavor_potential, spoilage_risk, application_notes)
            VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (tenant_id, logical_to_real[r["organism_id"]], r["role"], r["attenuation_min"],
             r["attenuation_max"], r["temp_range_c"], r["flavor_compounds"],
             r["off_flavor_potential"], r["spoilage_risk"], r["application_notes"]))
    _seed_other_types(conn, tenant_id, default_pid)
    conn.execute("UPDATE organisms SET revival_baseline_date=last_revival_date WHERE tenant_id=? "
                 "AND revival_baseline_date IS NULL AND last_revival_date IS NOT NULL", (tenant_id,))
    conn.commit()


def _seed_other_types(conn, tid, project_id):
    """A few records of other types, so a new lab sees how samples, extracts
    and primers sit next to strains and link to each other."""
    when = (date.today() - timedelta(days=30)).isoformat()
    examples = [
        ("environmental_sample", "Example: allotment topsoil", "Freezer 1", "Box S1",
         dict(env_package="soil", collection_date=when, geo_loc_name="United Kingdom:England, Oxford",
              lat_lon="51.7520 -1.2577", env_broad_scale="cropland biome [ENVO:01000245]",
              env_local_scale="agricultural field [ENVO:00000114]", env_medium="bulk soil [ENVO:00005802]",
              depth="0.1 m", elev="62 m", samp_collect_device="soil corer", samp_size="50 g"), None),
        ("nucleic_acid", "Example: topsoil metagenomic DNA", "Freezer 1", "Box D1",
         dict(kind="Metagenomic DNA", concentration_ng_ul="38.5", a260_280="1.82", volume_ul="50",
              method="Soil DNA kit, bead beating", extracted_on=when), ("extracted_from", 0)),
        ("oligo", "16S-27F", "Freezer 1", "Box P1",
         dict(sequence="AGAGTTTGATCMTGGCTCAG", purpose="PCR primer", target="16S rRNA gene", direction="Forward",
              stock_um="100", purification="Desalted"), None),
        ("oligo", "16S-1492R", "Freezer 1", "Box P1",
         dict(sequence="GGTTACCTTGTTACGACTT", purpose="PCR primer", target="16S rRNA gene", direction="Reverse",
              stock_um="100", purification="Desalted"), None),
    ]
    made = []
    for key, name, freezer, box, values, link in examples:
        rtype = records.BUILTIN[key]
        begin_write(conn)
        cid = records.next_id(conn, tid, ID_PREFIX, rtype["code"])
        cur = conn.execute("INSERT INTO organisms (tenant_id, collection_id, record_type, genus, species, full_name, "
                           "notes, added_by, storage_freezer, storage_box, project_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                           (tid, cid, key, "", "", name, "Example record. Edit or delete it.", "Example data",
                            freezer, box, project_id))
        made.append((cur.lastrowid, cid))
        if key == "oligo" and name.endswith("R"):
            values = dict(values, partner=made[-2][1])
        records.save_values(conn, cur.lastrowid, values)
        if link:
            conn.execute("INSERT INTO record_links (tenant_id, from_id, to_id, relation, created_by) "
                         "VALUES (?,?,?,?,?)", (tid, cur.lastrowid, made[link[1]][0], link[0], "Example data"))


# --------------------------------------------------------------------------- #
# Accounts & access control
# --------------------------------------------------------------------------- #
# Every account belongs to exactly one lab (tenant) except the platform
# superadmin, who belongs to none. Within a lab, two roles: 'user' can fully
# manage strain/sample records -- add, edit, delete, log revivals/Gram
# stains/plates -- exactly as before accounts existed. 'admin' can do all of
# that too, plus the handful of things that affect everyone *in that lab* or
# the lab's own configuration rather than one record: bulk export, and
# managing that lab's Users and source-Labs lists. 'superadmin' sits above
# all of that -- it can see every lab's name and basic counts on the
# /superadmin dashboard and suspend/reactivate a lab, but never a lab's
# actual catalog data (see superadmin_required below). The whole app
# requires being logged in; a short allowlist (login, sign-up, and the
# static/PWA assets needed before a page can even render) is the only
# exception.
PUBLIC_ENDPOINTS = {"login", "signup", "about", "contact", "static", "manifest", "service_worker"}


def current_user():
    if "user_id" not in session:
        return None
    conn = db()
    row = conn.execute("SELECT * FROM users WHERE user_id=? AND is_active=1",
                       (session["user_id"],)).fetchone()
    conn.close()
    if row is not None and not _pwreset.session_matches(row):
        return None             # the password was reset or changed after this browser signed in
    return row


def current_tenant():
    """The logged-in user's lab (tenant) row, or None for a superadmin (who
    has no lab) or when nobody's logged in."""
    user = current_user()
    if user is None or user["tenant_id"] is None:
        return None
    conn = db()
    row = conn.execute("SELECT * FROM tenants WHERE tenant_id=?", (user["tenant_id"],)).fetchone()
    conn.close()
    return row


def tenant_id():
    """The scoping value every tenant-owned query must filter by. Aborts
    rather than returning None/0, because a query that silently dropped its
    tenant filter on a falsy value would return every lab's data instead of
    none of it -- the opposite of fail-safe. Only called from routes a
    logged-in, non-superadmin user can reach (the before_request hook below
    keeps a superadmin out of every tenant-scoped route), so this should
    never actually fire in normal use."""
    user = current_user()
    if user is None or user["tenant_id"] is None:
        abort(403)
    return user["tenant_id"]


app.jinja_env.globals["current_user"] = current_user
app.jinja_env.globals["current_tenant"] = current_tenant
app.jinja_env.globals["data_category_labels"] = DATA_CATEGORY_LABELS
app.jinja_env.globals["data_category_choices"] = DATA_CATEGORY_CHOICES
app.jinja_env.globals["source_labels"] = dict(SAMPLE_SOURCE_CHOICES)


@app.before_request
def _require_login():
    if request.endpoint in PUBLIC_ENDPOINTS or request.endpoint is None:
        return None
    user = current_user()
    if user is None:
        session.clear()
        if request.method == "GET":
            session["login_next"] = request.full_path
        return redirect(url_for("login"))
    if user["tenant_id"] is not None:
        conn = db()
        tenant = conn.execute("SELECT is_active FROM tenants WHERE tenant_id=?",
                              (user["tenant_id"],)).fetchone()
        conn.close()
        if tenant is None or not tenant["is_active"]:
            session.clear()
            flash("This lab's account has been suspended. Contact the platform admin.")
            return redirect(url_for("login"))
    # A superadmin has no lab of its own, so it can only use the platform
    # dashboard and logging out -- every ordinary route below is tenant data
    # it has no business browsing day to day.
    if user["role"] == "superadmin" and request.endpoint not in (
            "superadmin_home", "superadmin_toggle_tenant", "superadmin_create_activation_code",
            "superadmin_revoke_activation_code", "superadmin_message_action", "logout", "account",
            "pwreset.platform_link", "pwreset.platform_dismiss"):
        return redirect(url_for("superadmin_home"))
    return None


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = current_user()
        if user is None or user["role"] != "admin":
            abort(403)
        return view(*args, **kwargs)
    return wrapped


def superadmin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = current_user()
        if user is None or user["role"] != "superadmin":
            abort(403)
        return view(*args, **kwargs)
    return wrapped


# --------------------------------------------------------------------------- #
# Projects: who may see and change which records
# --------------------------------------------------------------------------- #
def _vis(alias="o"):
    """SQL fragment that keeps an organisms query to the records the signed-in
    person may see. A lab administrator sees the whole lab (the tenant filter
    each query already carries does the walling-off between labs); everyone
    else sees only records in projects they are an active member of. The only
    value formatted into the SQL is the user's integer id, which comes from the
    database and never from the request. Fails closed ("0") when nobody is
    signed in."""
    user = current_user()
    if user is None or user["tenant_id"] is None:
        return "0"
    if user["role"] == "admin":
        return "1=1"
    col = f"{alias}.project_id" if alias else "project_id"
    return (f"{col} IN (SELECT project_id FROM project_members "
            f"WHERE user_id={int(user['user_id'])} AND status='active')")


def project_role(conn, project_id):
    """The signed-in person's role in a project of their own lab: 'owner',
    'editor', 'viewer', or None when they have no access (or the project
    belongs to another lab). A lab administrator counts as owner of every
    project in their lab."""
    user = current_user()
    if user is None or user["tenant_id"] is None or project_id is None:
        return None
    proj = conn.execute("SELECT project_id FROM projects WHERE project_id=? AND tenant_id=?",
                        (project_id, user["tenant_id"])).fetchone()
    if proj is None:
        return None
    if user["role"] == "admin":
        return "owner"
    m = conn.execute("SELECT role FROM project_members WHERE project_id=? AND user_id=? AND status='active'",
                     (project_id, user["user_id"])).fetchone()
    return m["role"] if m else None


def visible_projects(conn):
    """Projects the signed-in person can open, newest first."""
    user = current_user()
    if user["role"] == "admin":
        return conn.execute("SELECT * FROM projects WHERE tenant_id=? ORDER BY name COLLATE NOCASE",
                            (user["tenant_id"],)).fetchall()
    return conn.execute(
        "SELECT p.* FROM projects p JOIN project_members m ON m.project_id=p.project_id "
        "WHERE p.tenant_id=? AND m.user_id=? AND m.status='active' ORDER BY p.name COLLATE NOCASE",
        (user["tenant_id"], user["user_id"])).fetchall()


def editable_projects(conn):
    """Projects the signed-in person may add or change records in (not archived)."""
    user = current_user()
    if user["role"] == "admin":
        return conn.execute("SELECT * FROM projects WHERE tenant_id=? AND status<>'archived' "
                            "ORDER BY name COLLATE NOCASE", (user["tenant_id"],)).fetchall()
    return conn.execute(
        "SELECT p.* FROM projects p JOIN project_members m ON m.project_id=p.project_id "
        "WHERE p.tenant_id=? AND m.user_id=? AND m.status='active' AND m.role IN ('owner','editor') "
        "AND p.status<>'archived' ORDER BY p.name COLLATE NOCASE",
        (user["tenant_id"], user["user_id"])).fetchall()


@app.before_request
def _project_guard():
    """One check for every /species/<cid>/... route, whatever query the route
    runs inside: a record in a project the person cannot open answers exactly
    like a record that does not exist, and a viewer cannot change anything."""
    if request.endpoint in PUBLIC_ENDPOINTS or request.endpoint is None:
        return None
    cid = (request.view_args or {}).get("cid")
    if not cid:
        return None
    user = current_user()
    if user is None or user["tenant_id"] is None:
        return None
    conn = db()
    try:
        org = conn.execute("SELECT project_id FROM organisms WHERE collection_id=? AND tenant_id=?",
                           (cid, user["tenant_id"])).fetchone()
        if org is None:
            return None
        role = project_role(conn, org["project_id"])
    finally:
        conn.close()
    if role is None:
        abort(404)
    changing = (request.method not in ("GET", "HEAD")
                or request.endpoint in ("edit_species", "upload", "build_plate_replica"))
    if role == "viewer" and changing:
        abort(403)
    if changing and _project_archived(org["project_id"]):
        abort(403)          # an archived project's records can be read but not changed
    return None


def _project_archived(project_id):
    conn = db()
    row = conn.execute("SELECT status FROM projects WHERE project_id=?", (project_id,)).fetchone()
    conn.close()
    return row is not None and row["status"] == "archived"


def get_labs():
    conn = db()
    rows = conn.execute("SELECT * FROM labs WHERE tenant_id=? ORDER BY name",
                       (tenant_id(),)).fetchall()
    conn.close()
    return rows


def get_custom_fields():
    """This lab's custom field definitions, in display order, with the
    comma-separated choices column parsed into a list."""
    conn = db()
    rows = conn.execute("SELECT * FROM custom_fields WHERE tenant_id=? ORDER BY sort_order, name",
                        (tenant_id(),)).fetchall()
    conn.close()
    return [dict(field_id=r["field_id"], name=r["name"], field_type=r["field_type"],
                 choices=[c for c in (r["choices"] or "").split("\n") if c]) for r in rows]


def custom_inputs(oid=None):
    """Each custom field with this strain's current value (None for a new
    strain), shaped for the shared edit/add/view templates."""
    fields = get_custom_fields()
    values = {}
    if oid is not None and fields:
        conn = db()
        values = {r["field_id"]: r["value"] for r in conn.execute(
            "SELECT field_id, value FROM custom_field_values WHERE organism_id=? AND tenant_id=?",
            (oid, tenant_id()))}
        conn.close()
    return [dict(f, value=values.get(f["field_id"])) for f in fields]


def _save_custom_values(conn, oid, tid, form):
    """Store the cf_<field_id> inputs of a submitted form. A blank input clears
    that field; a value that doesn't fit the field's type is skipped and its
    field name returned so the caller can tell the user."""
    rejected = []
    for f in conn.execute("SELECT * FROM custom_fields WHERE tenant_id=?", (tid,)).fetchall():
        key = f"cf_{f['field_id']}"
        if key not in form:
            continue
        choices = [c for c in (f["choices"] or "").split("\n") if c]
        val, problem = importer.normalize_custom(f["field_type"], choices, form.get(key))
        if problem:
            rejected.append(f["name"])
            continue
        if val is None:
            conn.execute("DELETE FROM custom_field_values WHERE organism_id=? AND field_id=?",
                         (oid, f["field_id"]))
        else:
            conn.execute("""INSERT INTO custom_field_values (organism_id, field_id, tenant_id, value)
                            VALUES (?,?,?,?)
                            ON CONFLICT(organism_id, field_id) DO UPDATE SET value=excluded.value""",
                         (oid, f["field_id"], tid, val))
    return rejected


def storage_summary(org, with_room=False):
    """"Freezer 2 / Rack 1 / Box 4 / A3" from the structured fields, falling
    back to the free-text location older records (and imports) use.

    with_room prefixes the lab or room the unit stands in, as "Micro lab .
    Freezer 2 / ...". Somebody sent to fetch a tube in a building with several
    labs needs to know which room before they need the box."""
    parts = [org[k] for k in ("storage_freezer", "storage_rack", "storage_box", "storage_position")
             if org[k]]
    line = " / ".join(parts) if parts else (org["storage_location"] or "")
    if with_room and line:
        room = _unit_room(org["tenant_id"], org["storage_freezer"])
        if room:
            return f"{room} \u00b7 {line}"
    return line


def _unit_room(tid, unit_name):
    """The room a storage unit stands in, or None. Cached per request, since a
    catalog page asks for the same few units over and over."""
    if not unit_name:
        return None
    if "unit_rooms" not in g:
        conn = db()
        g.unit_rooms = {(r["tenant_id"], (r["name"] or "").strip().lower()): r["room"]
                        for r in conn.execute(
                            "SELECT tenant_id, name, room FROM storage_freezers WHERE room IS NOT NULL AND room<>''")}
        conn.close()
    return g.unit_rooms.get((tid, unit_name.strip().lower()))


app.jinja_env.globals["storage_summary"] = storage_summary
app.jinja_env.globals["record_summary"] = records.summary
app.jinja_env.filters["in_sentence"] = records.in_sentence


def _type_labels():
    if "type_labels" not in g:
        conn = db()
        g.type_labels = records.type_labels(conn, tenant_id()) if current_user() else {}
        conn.close()
    return g.type_labels


app.jinja_env.globals["type_labels"] = _type_labels


def _position_clash(conn, tid, form, exclude_oid=None):
    """IDs of other strains in this lab recorded at the same freezer, rack, box
    and position as the submitted form. Empty when no position was given."""
    pos = (form.get("storage_position") or "").strip().lower()
    if not pos:
        return []
    key = [(form.get(k) or "").strip().lower() for k in ("storage_freezer", "storage_rack", "storage_box")]
    rows = conn.execute(f"""SELECT organism_id, collection_id, ({_vis('organisms')}) AS can_see FROM organisms
                           WHERE tenant_id=? AND lower(trim(COALESCE(storage_position,'')))=?
                             AND lower(trim(COALESCE(storage_freezer,'')))=?
                             AND lower(trim(COALESCE(storage_rack,'')))=?
                             AND lower(trim(COALESCE(storage_box,'')))=?""",
                        (tid, pos, key[0], key[1], key[2])).fetchall()
    # A tube in a project the person cannot open is reported without its ID or name.
    out = [r["collection_id"] if r["can_see"] else "a record in another project"
           for r in rows if r["organism_id"] != exclude_oid]
    # 5.4: aliquots share boxes with records
    for a in conn.execute(f"""SELECT a.number, o.collection_id, ({_vis('o')}) AS can_see FROM record_aliquots a
                              JOIN organisms o ON o.organism_id=a.organism_id
                              WHERE a.tenant_id=? AND a.status IN ('in_store','out')
                                AND lower(trim(COALESCE(a.position,'')))=? AND lower(trim(COALESCE(a.freezer,'')))=?
                                AND lower(trim(COALESCE(a.rack,'')))=? AND lower(trim(COALESCE(a.box,'')))=?""",
                          (tid, pos, key[0], key[1], key[2])):
        out.append(f"{a['collection_id']}/{a['number']}" if a["can_see"] else "an aliquot in another project")
    return out


def _flash_position_clash(conn, tid, form, exclude_oid=None):
    ids = _position_clash(conn, tid, form, exclude_oid)
    if ids:
        flash("Saved, but that position is already recorded for " + ", ".join(ids[:5])
              + ". Check which tube is really there and fix one of the records.")
app.jinja_env.filters["basename"] = lambda p: re.split(r"[\\/]", p or "")[-1]


# The first part of every new record ID, e.g. BS-SACCER-001 or BS-PLS-0001.
# Set ID_PREFIX=MDL to keep the IDs of an upgraded Microbial Digital Library.
ID_PREFIX = re.sub(r"[^A-Z0-9]", "", (os.environ.get("ID_PREFIX") or "BS").upper())[:6] or "BS"
app.jinja_env.globals["id_prefix"] = ID_PREFIX


def _code(genus, species):
    g = re.sub(r"[^A-Z]", "", genus.upper())[:3] or "XXX"
    s = "SPP" if species.lower() in ("spp.", "spp", "sp.", "sp") else (re.sub(r"[^A-Z]", "", species.upper())[:3] or "XXX")
    return f"{ID_PREFIX}-{g}{s}"


def begin_write(conn):
    """Take the database's write lock now, before reading the numbers a new ID
    is worked out from.

    Two people saving at the same moment used to be given the same new ID, and
    whichever saved second lost the record. Starting the transaction before the
    read means the second save waits, then sees the first one's ID and takes
    the next. Harmless if the connection is already in a transaction.
    """
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")


def new_record_id(conn, rtype, genus=None, species=None):
    """IDs for organisms come from genus and species (BS-SACCER-001); other
    types use the type's code (BS-PLS-0001)."""
    if rtype["naming"] == "organism":
        return next_collection_id(genus, species, conn)
    return records.next_id(conn, tenant_id(), ID_PREFIX, rtype["code"])


def next_collection_id(genus, species, conn=None):
    """Collection IDs (BS-XXXXXX-NNN) are only unique within a lab, not
    platform-wide -- two different labs can register the same genus/species
    and land on the same code, since every lookup by collection_id is also
    scoped by tenant_id (see get_organism)."""
    prefix = _code(genus, species)
    tid = tenant_id()
    own = conn is None                 # the caller's connection when there is one, so the
    if own:                            # read happens inside the transaction that saves
        conn = db()
    rows = [r["collection_id"] for r in conn.execute(
        "SELECT collection_id FROM organisms WHERE tenant_id=? AND collection_id LIKE ?",
        (tid, prefix + "-%")
    ).fetchall()]
    rows += _recycle.used_ids(conn, tid, prefix + "-%")     # deleted IDs are never given out again
    if own:
        conn.close()
    nums = [int(c.rsplit("-", 1)[1]) for c in rows if c.rsplit("-", 1)[1].isdigit()]
    return f"{prefix}-{max(nums, default=0) + 1:03d}"


# --------------------------------------------------------------------------- #
# Viability / revival-due logic (deterministic -- dates matter too much to
# leave to an AI guess)
# --------------------------------------------------------------------------- #
def compute_revival_status(last_revival_date, revival_interval_days, today=None,
                           last_result=None, baseline_source="revival"):
    """Returns dict(status, due_date, days_overdue, days_until_due, baseline_source).

    status is one of:
      'failed'      -- the most recent check failed (red until a passing check)
      'nobaseline'  -- an interval is set but there is no date to count from (red)
      'overdue', 'due', 'notDue' -- date arithmetic from the last passing check
      'unscheduled' -- no interval set

    A missing or unreadable date is never treated as "today": that would let a
    record that was never checked roll forward and stay "not due" for ever."""
    today = today or date.today()
    if not revival_interval_days:
        return dict(status="unscheduled", due_date=None, days_overdue=0, days_until_due=0,
                    baseline_source=None)
    last = None
    if last_revival_date:
        try:
            last = datetime.strptime(str(last_revival_date)[:10], "%Y-%m-%d").date()
        except ValueError:
            last = None
    if last_result == "fail":
        due = (last + timedelta(days=int(revival_interval_days))).isoformat() if last else None
        return dict(status="failed", due_date=due, days_overdue=0, days_until_due=0,
                    baseline_source=baseline_source)
    if last is None:
        return dict(status="nobaseline", due_date=None, days_overdue=0, days_until_due=0,
                    baseline_source=None)
    due = last + timedelta(days=int(revival_interval_days))
    delta = (today - due).days
    base = dict(due_date=due.isoformat(), baseline_source=baseline_source)
    if delta > 0:
        return dict(base, status="overdue", days_overdue=delta, days_until_due=0)
    if delta == 0:
        return dict(base, status="due", days_overdue=0, days_until_due=0)
    return dict(base, status="notDue", days_overdue=0, days_until_due=-delta)


def org_revival_status(org, today=None):
    """Check status for an organisms row: counts from the last passing check,
    or the date stored when there is none; a failed latest check overrides
    everything until a passing one is logged."""
    keys = org.keys()
    last, source = org["last_revival_date"], "revival"
    if not last and "date_stored" in keys and org["date_stored"]:
        last, source = org["date_stored"], "date_stored"
    result = org["growth_success"] if "growth_success" in keys else None
    return compute_revival_status(last, org["revival_interval_days"], today=today,
                                  last_result=result, baseline_source=source)


def recompute_revival_summary(conn, organism_id):
    """Rebuild a record's check summary from its log (voided entries left out).

    last_revival_date = the latest PASSING check, or the date given on the form
    or by an import, whichever is later; growth_success = the result of the
    most recent check. A failed check therefore never moves the schedule on,
    and a back-dated entry never moves it backwards."""
    org = conn.execute("SELECT revival_baseline_date FROM organisms WHERE organism_id=?",
                       (organism_id,)).fetchone()
    baseline = org["revival_baseline_date"] if org else None
    rows = conn.execute("""SELECT * FROM revival_log WHERE organism_id=? AND voided_at IS NULL
                           ORDER BY revival_date, COALESCE(revival_time,''), log_id""",
                        (organism_id,)).fetchall()
    passes = [r for r in rows if r["growth_success"] == "pass"]
    last_pass = passes[-1] if passes else None
    latest = rows[-1] if rows else None
    candidates = [d for d in (baseline, last_pass["revival_date"] if last_pass else None) if d]
    last_date = max(candidates) if candidates else None
    last_time = last_pass["revival_time"] if last_pass and last_pass["revival_date"] == last_date else None
    result = None
    if latest is not None:
        if latest["growth_success"] == "fail" and (last_date is None or latest["revival_date"] >= last_date):
            result = "fail"
        elif latest["growth_success"] == "pass":
            result = "pass"
    conn.execute("""UPDATE organisms SET last_revival_date=?, last_revival_time=?, growth_success=?,
                    contamination_notes=?, colony_count=?, updated_at=datetime('now')
                    WHERE organism_id=?""",
                 (last_date, last_time, result,
                  latest["contamination_notes"] if latest else None,
                  latest["colony_count"] if latest else None, organism_id))


def _date_problem(value, label):
    """None if value is an ISO date not in the future, else a message."""
    if not value:
        return None
    try:
        d = datetime.strptime(value[:10], "%Y-%m-%d").date()
    except ValueError:
        return f"{label} isn't a valid date (use YYYY-MM-DD)."
    if d > date.today():
        return f"{label} ({value}) is in the future. Record a check on or after the day it happens."
    return None


def _backfill_revival_baselines(conn):
    """Once, when upgrading to 5.3: keep each record's current last-check date
    as its baseline unless it came from the log (a date in the log was set by
    logging a check, and before 5.3 a failed check also set it), then rebuild
    every summary from the log so a failed latest check shows red."""
    conn.execute("""UPDATE organisms SET revival_baseline_date=last_revival_date
                    WHERE last_revival_date IS NOT NULL AND revival_baseline_date IS NULL
                      AND NOT EXISTS (SELECT 1 FROM revival_log r WHERE r.organism_id=organisms.organism_id
                                      AND r.revival_date=organisms.last_revival_date)""")
    for (oid,) in conn.execute("SELECT DISTINCT organism_id FROM revival_log").fetchall():
        recompute_revival_summary(conn, oid)
    conn.commit()


# Days-until-due at or below this counts as the "amber" early-warning band;
# above it is "green" (comfortably not due yet).
DUE_SOON_WINDOW_DAYS = 5


def revival_badge(status):
    """Maps a compute_revival_status() dict to a traffic-light display:
    red (due today or overdue), amber (due within the next few days -- a
    heads-up window), green (comfortably not due yet), or muted (no
    schedule). Returns dict(cls, color, label) -- `cls` is the CSS badge
    class already used elsewhere in the app, `color` is the plain semantic
    name, `label` is ready-to-display text."""
    s = status["status"]
    if s == "failed":
        return dict(cls="b-bad", color="red", label="last check failed: re-check now")
    if s == "nobaseline":
        return dict(cls="b-bad", color="red", label="no check date on record: check now")
    if s == "overdue":
        d = status["days_overdue"]
        return dict(cls="b-bad", color="red",
                   label=f"overdue by {d} day{'s' if d != 1 else ''}")
    if s == "due":
        return dict(cls="b-bad", color="red", label="due today")
    if s == "notDue":
        days = status["days_until_due"]
        if days <= DUE_SOON_WINDOW_DAYS:
            return dict(cls="b-warn", color="amber",
                       label=f"due in {days} day{'s' if days != 1 else ''}")
        return dict(cls="b-good", color="green", label=f"not due ({status['due_date']})")
    return dict(cls="b-muted", color="muted", label="unscheduled")


def revival_notification_message(strain_name, status, due_date, days_overdue):
    if status == "overdue":
        plural = "day" if days_overdue == 1 else "days"
        return f"{strain_name} is overdue for revival by {days_overdue} {plural} (was due {due_date})."
    if status == "due":
        return f"{strain_name} is due for revival today ({due_date})."
    if status == "notDue":
        return f"{strain_name} isn't due for revival until {due_date}."
    if status == "failed":
        return f"{strain_name}: the last check failed. Re-check it before relying on this stock."
    if status == "nobaseline":
        return f"{strain_name} has a check interval but no check or storage date to count from."
    return f"{strain_name} has no revival schedule set."


# --------------------------------------------------------------------------- #
# Organism queries
# --------------------------------------------------------------------------- #
PAGE_SIZE = 100


def paginate(items, per_page=PAGE_SIZE):
    """One page of a list, chosen by ?page=N. Returns (items on the page, info)."""
    try:
        page = max(1, int(request.args.get("page", 1)))
    except (TypeError, ValueError):
        page = 1
    total = len(items)
    pages = max(1, -(-total // per_page))
    page = min(page, pages)
    start = (page - 1) * per_page
    return items[start:start + per_page], dict(page=page, pages=pages, total=total,
                                                start=start + 1 if total else 0,
                                                end=min(start + per_page, total))


def page_url(n):
    """The current address with ?page=n, keeping every other filter."""
    args = request.args.to_dict()
    args["page"] = n
    return url_for(request.endpoint, **(request.view_args or {}), **args)


app.jinja_env.globals["page_url"] = page_url


def get_organisms():
    conn = db()
    rows = conn.execute("""
        SELECT o.*,
               COUNT(DISTINCT m.model_id) AS model_count,
               SUM(CASE WHEN m.is_print_ready = 1 THEN 1 ELSE 0 END) AS print_ready,
               COUNT(DISTINCT i.image_id) AS image_count
        FROM organisms o
        LEFT JOIN models m ON m.organism_id = o.organism_id
        LEFT JOIN plate_images i ON i.organism_id = o.organism_id
        WHERE o.tenant_id = ? AND """ + _vis("o") + """
        GROUP BY o.organism_id ORDER BY o.collection_id
    """, (tenant_id(),)).fetchall()
    conn.close()
    return rows


def get_organism(cid):
    """Looks up one strain by its collection_id, scoped to the current
    lab -- this is the one place that decides whether a cid in a URL
    belongs to the caller's own lab. Every /species/<cid>/... route either
    calls this first, or (for a child row like a plate image) verifies the
    organism_id it's handed belongs to an organism this returns, so a lab
    can never reach another lab's record just by guessing or incrementing
    an id in the URL."""
    conn = db()
    org = conn.execute(f"SELECT * FROM organisms WHERE collection_id = ? AND tenant_id = ? AND {_vis('organisms')}",
                      (cid, tenant_id())).fetchone()
    if org is None:
        conn.close()
        return None
    project = conn.execute("SELECT * FROM projects WHERE project_id=?", (org["project_id"],)).fetchone()
    my_role = project_role(conn, org["project_id"])
    accs = conn.execute("SELECT * FROM accessions WHERE organism_id=? ORDER BY culture_collection",
                        (org["organism_id"],)).fetchall()
    tags = conn.execute("SELECT * FROM tags WHERE organism_id=? ORDER BY tag",
                        (org["organism_id"],)).fetchall()
    rel = conn.execute("SELECT * FROM brewing_relevance WHERE organism_id=?",
                       (org["organism_id"],)).fetchone()
    imgs = conn.execute("SELECT * FROM plate_images WHERE organism_id=? ORDER BY image_id DESC",
                        (org["organism_id"],)).fetchall()
    models = conn.execute("SELECT * FROM models WHERE organism_id=? ORDER BY model_type",
                          (org["organism_id"],)).fetchall()
    revivals = conn.execute("SELECT * FROM revival_log WHERE organism_id=? ORDER BY revival_date DESC",
                            (org["organism_id"],)).fetchall()
    gram_images = conn.execute(
        "SELECT * FROM gram_stain_images WHERE organism_id=? ORDER BY image_id DESC",
        (org["organism_id"],)).fetchall()
    lab_name = None
    if org["sample_source_type"] == "lab" and org["sample_source_lab_id"]:
        lab_row = conn.execute("SELECT name FROM labs WHERE lab_id=?",
                               (org["sample_source_lab_id"],)).fetchone()
        lab_name = lab_row["name"] if lab_row else None
    import genomics
    linked = genomics.for_organism(conn, org)
    rtype = records.get_type(conn, org["tenant_id"], org["record_type"])
    values = records.get_values(conn, org["organism_id"])
    links = record_links(conn, org)
    conn.close()
    revival = org_revival_status(org)
    return dict(org=org, accs=accs, sequences=linked["sequences"], tags=tags, rel=rel, imgs=imgs, models=models,
                revivals=revivals, revival=revival, gram_images=gram_images,
                sample_source_lab_name=lab_name, custom=custom_inputs(org["organism_id"]),
                project=project, my_role=my_role, rtype=rtype, values=values, links=links,
                seq=sequence_view(rtype, values),
                can_edit=my_role in ("owner", "editor") and project is not None and project["status"] != "archived")


def record_links(conn, org):
    """Links to and from a record, as dicts with the other record (None when it
    is in a project the person cannot open) and how the link reads from here."""
    out = []
    vis = _vis("o")
    for direction, mine, other in (("out", "from_id", "to_id"), ("in", "to_id", "from_id")):
        for l in conn.execute(f"SELECT * FROM record_links WHERE {mine}=? AND tenant_id=? ORDER BY link_id",
                              (org["organism_id"], org["tenant_id"])).fetchall():
            o = conn.execute(f"SELECT organism_id, collection_id, full_name, record_type FROM organisms o "
                             f"WHERE organism_id=? AND tenant_id=? AND {vis}", (l[other], org["tenant_id"])).fetchone()
            words = records.RELATIONS.get(l["relation"], ("Linked to", "Linked to"))
            out.append(dict(link_id=l["link_id"], direction=direction, relation=l["relation"],
                            reads=words[0] if direction == "out" else words[1], other=o, note=l["note"]))
    return out


def sequence_view(rtype, values):
    """What the record page shows for a type with a DNA sequence: oligo
    properties, or a plasmid map with unique cutters."""
    key = rtype.get("sequence_field") or next((f["key"] for f in rtype["fields"] if f["kind"] == "sequence"), None)
    seq = values.get(key) if key else None
    if not seq:
        return dict(key=key, sequence=None)
    out = dict(key=key, sequence=seq, length=len(seq), gc=seqtools.gc_percent(seq))
    if rtype["key"] == "oligo" or len(seq) <= 120:
        out["oligo"] = seqtools.oligo_properties(seq)
        return out
    try:
        features = json.loads(values.get("_features") or "[]")
    except ValueError:
        features = []
    circular = values.get("_topology", "circular" if rtype["key"] == "plasmid" else "linear") == "circular"
    cutters = seqtools.unique_cutters(seq, circular)
    out.update(features=features, cutters=cutters, circular=circular)
    if circular:
        out["map_svg"] = seqtools.plasmid_map_svg(len(seq), features, cutters, name="")
    return out


def _parsed_int(form, key):
    v = (form.get(key) or "").strip()
    return int(v) if v.isdigit() else None


def _sample_source_fields(form):
    """Parse the Lab / Online-reference-database source choice into the
    three DB fields that represent it: a type, a lab_id (when type='lab'),
    and the existing free-text sample_source column repurposed to hold the
    online reference's name (when type='online'). See CHANGELOG v3.0."""
    source_type = form.get("sample_source_type", "").strip()
    if source_type not in dict(SAMPLE_SOURCE_CHOICES):
        source_type = None
    lab_id = _parsed_int(form, "sample_source_lab_id") if source_type == "lab" else None
    # For every source except a listed lab, sample_source holds the details typed in.
    details = (form.get("sample_source_ref", "").strip()[:300] or None) if source_type and source_type != "lab" else None
    return source_type, lab_id, details


def _save_organism_form(conn, oid, form):
    source_type, lab_id, online_ref = _sample_source_fields(form)
    conn.execute("""
        UPDATE organisms SET
            strain=?, full_name=COALESCE(?, full_name), ncbi_taxonomy_id=?, notes=?, target_status=?,
            collection_type=?, gram_stain=?, media=?, sample_source=?,
            sample_source_type=?, sample_source_lab_id=?,
            oxygen_requirement=?, optimal_temp_c=?, morphology_notes=?,
            storage_location=?, storage_format=?, storage_temp_c=?,
            storage_freezer=?, storage_rack=?, storage_box=?, storage_position=?,
            date_stored=?, last_verified_date=?,
            added_by=?, viability_category=?, revival_interval_days=?,
            data_category=COALESCE(?, data_category),
            updated_at=datetime('now')
        WHERE organism_id=?
    """, (
        form.get("strain", "").strip() or None,
        form.get("full_name", "").strip() or None,
        form.get("ncbi", "").strip() or None,
        form.get("notes", "").strip() or None,
        form.get("target_status", "initial").strip() or "initial",
        form.get("collection_type", "library").strip() or "library",
        form.get("gram_stain", "").strip() or None,
        form.get("media", "").strip() or None,
        online_ref,
        source_type, lab_id,
        form.get("oxygen_requirement", "").strip() or None,
        form.get("optimal_temp_c", "").strip() or None,
        form.get("morphology_notes", "").strip() or None,
        form.get("storage_location", "").strip() or None,
        form.get("storage_format", "").strip() or None,
        form.get("storage_temp_c", "").strip() or None,
        form.get("storage_freezer", "").strip() or None,
        form.get("storage_rack", "").strip() or None,
        form.get("storage_box", "").strip() or None,
        form.get("storage_position", "").strip() or None,
        form.get("date_stored", "").strip() or None,
        form.get("last_verified_date", "").strip() or None,
        form.get("added_by", "").strip() or None,
        form.get("viability_category", "unknown").strip() or "unknown",
        _parsed_int(form, "revival_interval_days"),
        clean_data_category(form["data_category"]) if "data_category" in form else None,
        oid,
    ))
    conn.execute("""
        UPDATE brewing_relevance SET
            role=?, attenuation_min=?, attenuation_max=?, temp_range_c=?,
            flavor_compounds=?, off_flavor_potential=?, spoilage_risk=?, application_notes=?
        WHERE organism_id=?
    """, (
        form.get("role", "").strip() or None,
        form.get("att_min", "").strip() or None,
        form.get("att_max", "").strip() or None,
        form.get("temp", "").strip() or None,
        form.get("flavor", "").strip() or None,
        form.get("off_flavor", "").strip() or None,
        form.get("risk", "").strip() or None,
        form.get("application", "").strip() or None,
        oid,
    ))
    conn.commit()


# --------------------------------------------------------------------------- #
# Model generation (stylized procedural + photo-driven relief)
# --------------------------------------------------------------------------- #
def build_mesh(kind, params):
    if kind == "ellipsoid":
        return m3.ellipsoid(params["rx"], params["ry"], params["rz"])
    if kind == "rod":
        return m3.capsule(params["radius"], params["length"])
    if kind == "coccus":
        return m3.sphere(params["radius"])
    raise ValueError(f"unknown kind: {kind}")


def _stable_seed(text):
    """Deterministic seed from a collection ID, so regenerating a species's
    model reproduces the same colony layout rather than reshuffling it on
    every click (Python's built-in hash() is randomized per process)."""
    return int(hashlib.md5(text.encode("utf-8")).hexdigest()[:8], 16)


def build_colony_mesh_and_texture(name_prefix, params, seed):
    """Build a textured colony-cluster mesh from the shape config's colony
    params: a synthetic plate scene (colony_cluster_scene) fed into the same
    photo_colony_plate() mesh builder a real uploaded photo goes through, so
    the default model is a cluster of individually shaped, colored, textured
    colonies rather than one smooth stylized dome."""
    height, tex_img = m3.colony_cluster_scene(
        color=tuple(params.get("color", (0.87, 0.84, 0.76))),
        n_colonies=params.get("n_colonies", 14),
        colony_radius_mm=tuple(params.get("colony_radius_mm", (5.0, 13.0))),
        profile=params.get("profile", "raised"),
        texture_style=params.get("texture_style", "granular"),
        edge=params.get("edge", "entire"),
        seed=seed,
    )
    mesh = m3.photo_colony_plate(height)
    return mesh, None


def generate_models_for(org):
    """Stylized procedural models -- always available, for any species,
    via the shape_config fallback chain (custom override -> built-in table ->
    generic default), so this never silently produces nothing.

    The colony model is a textured cluster of individually colored, shaped
    colonies (see build_colony_mesh_and_texture); the cell model is a single
    stylized shape colored to match the strain's Gram reaction where known."""
    cfg = resolve_shape_config(org)
    cid = org["collection_id"]
    # Collection IDs are only unique within a lab, so model files carry the
    # lab's id too -- otherwise two labs with the same ID would overwrite
    # each other's files (and serve each other's models).
    prefix = f"t{org['tenant_id']}-{cid}"
    conn = db()
    conn.execute("DELETE FROM models WHERE organism_id=? AND source='procedural'",
                 (org["organism_id"],))
    made = 0
    seed = _stable_seed(cid)
    for mtype, shape in [("colony", cfg["colony"]), ("cell", cfg["cell"])]:
        base = f"{prefix}-{mtype}-STL-v1"
        stl = MODEL_DIR / f"{base}.stl"
        glb = MODEL_DIR / f"{base}.glb"
        if mtype == "colony":
            # STL: the printable relief. GLB: the viewer scene (glass dish, agar,
            # colonies built from the strain's growth style), see scene3d.py.
            mesh, _ = build_colony_mesh_and_texture(prefix, shape, seed)
            m3.write_stl_binary(mesh, stl)
            scene3d.write_colony_scene(glb, shape, seed)
        else:
            mesh = build_mesh(shape["kind"], shape)
            m3.write_stl_binary(mesh, stl)
            scene3d.write_cell_scene(glb, mesh, tuple(shape.get("color", (0.92, 0.90, 0.85))))
        conn.execute("""INSERT INTO models
            (organism_id, tenant_id, model_type, source, file_format, file_path, scale_factor,
             level_of_detail, is_print_ready, is_watertight, qa_status, version, created_date, notes)
            VALUES (?, ?, ?, 'procedural', 'STL', ?, 1.0, 'low', 1, 1, 'review', 1, ?, ?)""",
            (org["organism_id"], org["tenant_id"], mtype, stl.relative_to(DATA_DIR).as_posix(), date.today().isoformat(),
             f"Procedural {mtype}; GLB companion: {glb.name}"))
        made += 1
    conn.commit()
    conn.close()
    return made


def build_photo_relief(image_row, org):
    """Real photo -> height map -> watertight textured dish mesh.

    This used to also run automatic colony counting (scale-space blob
    detection) and store a count/confidence on the image. That's been
    removed as a user-facing feature (see CHANGELOG v1.7): it could
    misread handwriting/labels on the plate as colonies, and more
    generally can't reliably split colonies that are touching in the
    photo. Colony counts for viability/validation isolates are now a
    plain manual number entered when logging a revival check (see
    log_revival()) rather than a CV estimate.

    Returns dict(made, error=...) -- made is False if the relief couldn't
    be built (missing file, or Pillow/opencv/scipy not available)."""
    img_path = DATA_DIR / image_row["file_path"]
    if not img_path.exists():
        return dict(made=False, error="image file missing on disk")

    rgb = pv.load_square_rgb(img_path)
    if rgb is None:
        return dict(made=False, error="Pillow not available")

    circle = pv.detect_dish_circle(rgb)
    bg_marker = None
    if image_row["bg_marker_x"] is not None and image_row["bg_marker_y"] is not None:
        bg_marker = (image_row["bg_marker_x"], image_row["bg_marker_y"])

    intensity = pv.estimate_colony_intensity(rgb, circle=circle, bg_marker=bg_marker)
    morph = pv.extract_morphology_features(intensity, circle=circle)

    # bake the (cropped-to-square) source photo as the texture
    tex_path = MODEL_DIR / f"img{image_row['image_id']}-texture.png"
    try:
        from PIL import Image
        Image.fromarray(rgb).save(tex_path)
    except Exception:
        tex_path = None

    mesh = m3.photo_colony_plate(intensity)
    cid = org["collection_id"]
    base = f"t{org['tenant_id']}-{cid}-img{image_row['image_id']}-photorelief-v1"
    stl_path = MODEL_DIR / f"{base}.stl"
    glb_path = MODEL_DIR / f"{base}.glb"
    m3.write_stl_binary(mesh, stl_path)
    scene3d.write_photo_scene(glb_path, mesh, texture_path=tex_path)
    watertight = mesh.is_watertight()

    conn = db()
    conn.execute("DELETE FROM models WHERE organism_id=? AND file_path LIKE ?",
                 (org["organism_id"], f"%img{image_row['image_id']}-photorelief%"))
    conn.execute("""INSERT INTO models
        (organism_id, tenant_id, model_type, source, file_format, file_path, scale_factor,
         level_of_detail, is_print_ready, is_watertight, qa_status, version, created_date, notes)
        VALUES (?, ?, 'photo_relief', 'photo', 'STL', ?, 1.0, 'medium', ?, ?, 'review', 1, ?, ?)""",
        (org["organism_id"], org["tenant_id"], stl_path.relative_to(DATA_DIR).as_posix(), 1 if watertight else 0,
         1 if watertight else 0, date.today().isoformat(),
         f"Photo-driven relief from plate image #{image_row['image_id']}; GLB: {glb_path.name}"))
    conn.execute("UPDATE plate_images SET cv_morphology_json=? WHERE image_id=?",
                (json.dumps(morph), image_row["image_id"]))
    conn.commit()
    conn.close()
    return dict(made=True, morphology=morph)


def _cv_missing_reason():
    """Why the photo-driven 3D relief might be unavailable on this machine,
    if it is. Returns None when everything needed is present."""
    missing = []
    if pv.cv2 is None:
        missing.append("opencv-python-headless")
    if pv.gaussian_laplace is None or pv.maximum_filter is None:
        missing.append("scipy")
    if pv.Image is None:
        missing.append("Pillow")
    if not missing:
        return None
    return ("the photo-driven 3D relief needs " + " and ".join(missing) +
           f"; run: pip install {' '.join(missing)}")


# --------------------------------------------------------------------------- #
# Export
# --------------------------------------------------------------------------- #
def _csv_safe(value):
    """Spreadsheet programs run a cell that starts with = + - @ as a formula,
    so a strain note like =HYPERLINK(...) -- typed in, or arriving via an
    imported file -- would execute when the export is opened. Prefix such text
    with an apostrophe (genuine numbers such as -80 are left alone)."""
    if isinstance(value, str) and value and value[0] in ("=", "+", "-", "@", "\t", "\r"):
        try:
            float(value.replace(",", ""))
        except ValueError:
            return "'" + value
    return value


FLAT_CATALOG_SQL = """
    SELECT o.collection_id, o.record_type, o.full_name, o.genus, o.species, o.strain, o.collection_type,
           o.ncbi_taxonomy_id, o.target_status, o.notes, o.added_by, o.viability_category,
           o.revival_interval_days, o.last_revival_date, o.gram_stain,
           o.media, o.oxygen_requirement, o.optimal_temp_c, o.morphology_notes,
           o.storage_freezer, o.storage_rack, o.storage_box, o.storage_position,
           o.storage_location, o.storage_format, o.storage_temp_c, o.date_stored,
           CASE WHEN o.sample_source_type='lab' THEN l.name END AS source_lab,
           CASE WHEN o.sample_source_type='online' THEN o.sample_source END AS online_reference,
           CASE WHEN o.sample_source_type NOT IN ('lab','online') THEN o.sample_source_type END AS source_type,
           CASE WHEN o.sample_source_type NOT IN ('lab','online') THEN o.sample_source END AS source_details,
           o.data_category,
           GROUP_CONCAT(DISTINCT a.culture_collection || ' ' || a.accession_number) AS accessions,
           GROUP_CONCAT(DISTINCT t.tag) AS tags,
           b.role, b.attenuation_min, b.attenuation_max, b.temp_range_c,
           b.flavor_compounds, b.off_flavor_potential, b.spoilage_risk, b.application_notes
    FROM organisms o
    LEFT JOIN accessions a ON a.organism_id=o.organism_id
    LEFT JOIN tags t ON t.organism_id=o.organism_id
    LEFT JOIN brewing_relevance b ON b.organism_id=o.organism_id
    LEFT JOIN labs l ON l.lab_id=o.sample_source_lab_id
    WHERE o.tenant_id=?
    GROUP BY o.organism_id ORDER BY o.collection_id"""


def flat_catalog(conn, tid):
    """One row per strain with everything people want in a spreadsheet: the
    core fields, storage, source, accessions/tags, brewing relevance, and one
    column per custom field. Column names are ones the importer recognizes, so
    this file can be re-imported (to move strains between labs, say).
    Returns (column_names, list_of_dicts)."""
    rows = [dict(r) for r in conn.execute(FLAT_CATALOG_SQL, (tid,)).fetchall()]
    cols = [d[0] for d in conn.execute(FLAT_CATALOG_SQL + " LIMIT 0", (tid,)).description] if not rows \
        else list(rows[0].keys())
    fields = conn.execute("SELECT field_id, name FROM custom_fields WHERE tenant_id=? ORDER BY sort_order, name",
                          (tid,)).fetchall()
    # the fields of each record type, one column per field key
    types = {ty["key"]: ty for ty in records.all_types(conn, tid, include_hidden=True)}
    ids = {r["collection_id"]: r for r in rows}
    oid_by_cid = {x["collection_id"]: x["organism_id"] for x in
                  conn.execute("SELECT organism_id, collection_id FROM organisms WHERE tenant_id=?", (tid,))}
    vals = records.values_for_many(conn, oid_by_cid.values())
    used = {r["record_type"] for r in rows}
    for ty in types.values():
        if ty["key"] not in used:
            continue
        for f in ty["fields"]:
            if f["key"] in cols:
                continue
            cols.append(f["key"])
            for r in rows:
                r.setdefault(f["key"], None)
    for cid, r in ids.items():
        for k, v in vals.get(oid_by_cid.get(cid), {}).items():
            if k in r:
                r[k] = v
    if fields:
        values = {}
        for v in conn.execute("""SELECT v.field_id, o.collection_id, v.value FROM custom_field_values v
                                 JOIN organisms o ON o.organism_id=v.organism_id WHERE v.tenant_id=?""", (tid,)):
            values[(v["field_id"], v["collection_id"])] = v["value"]
        for f in fields:
            name = f["name"] if f["name"] not in cols else f"{f['name']} (custom)"
            cols.append(name)
            for r in rows:
                r[name] = values.get((f["field_id"], r["collection_id"]))
    return cols, rows


def records_by_type(conn, tid, project_id=None):
    """{type key: (header, rows)}: one table per record type, with the type's
    own fields as columns under their labels."""
    sql = ("SELECT o.*, p.name AS project_name FROM organisms o LEFT JOIN projects p ON p.project_id=o.project_id "
           "WHERE o.tenant_id=?")
    args = [tid]
    if project_id is not None:
        sql += " AND o.project_id=?"
        args.append(project_id)
    orgs = conn.execute(sql + " ORDER BY o.collection_id", args).fetchall()
    vals = records.values_for_many(conn, [o["organism_id"] for o in orgs])
    out = {}
    for o in orgs:
        rtype = records.get_type(conn, tid, o["record_type"])
        if rtype["key"] not in out:
            head = ["ID", "Name"] + (["Genus", "Species", rtype.get("strain_label", "Strain")]
                                     if rtype["naming"] == "organism" else []) \
                   + [f["label"] for f in rtype["fields"]] + ["Project", "Storage", "Data category", "Notes"]
            out[rtype["key"]] = (head, [], rtype)
        v = vals.get(o["organism_id"], {})
        row = [o["collection_id"], o["full_name"]] + ([o["genus"], o["species"], o["strain"]]
                                                       if rtype["naming"] == "organism" else []) \
              + [v.get(f["key"]) for f in rtype["fields"]] \
              + [o["project_name"], storage_summary(o), o["data_category"], o["notes"]]
        out[rtype["key"]][1].append(row)
    return {k: (h, r) for k, (h, r, _) in out.items()}


def build_export_zip():
    """Admin-only export of the caller's own lab -- every table is filtered
    to tenant_id() so one lab's export never carries another lab's rows."""
    conn = db()
    tid = tenant_id()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for table in ["organisms", "accessions", "plate_images", "models",
                      "brewing_relevance", "tags", "revival_log", "gram_stain_images",
                      "feedback", "labs", "custom_fields", "custom_field_values", "projects",
                      "record_links", "sequence_records", "sequence_files", "storage_freezers", "storage_boxes",
                      "record_aliquots", "record_files", "box_checks", "ncbi_checks"]:
            rows = conn.execute(f"SELECT * FROM {table} WHERE tenant_id=?", (tid,)).fetchall()
            cols = rows[0].keys() if rows else []
            s = io.StringIO()
            w = csv.writer(s)
            w.writerow(cols)
            for r in rows:
                w.writerow([_csv_safe(r[c]) for c in cols])
            zf.writestr(f"{table}.csv", s.getvalue())
        # 5.3: the full change history, and what is in or has passed through the recycle bin
        for name, rows in (("change_history", _audit.export_rows(conn, tid)),
                           ("recycle_bin", conn.execute(
                               "SELECT collection_id, full_name, record_type, project_name, deleted_at, deleted_by, "
                               "reason, status, finished_at, finished_by FROM deleted_records WHERE tenant_id=? "
                               "ORDER BY bin_id", (tid,)).fetchall())):
            s = io.StringIO()
            w = csv.writer(s)
            if rows:
                w.writerow(rows[0].keys())
            for r in rows:
                w.writerow([_csv_safe(x) for x in tuple(r)])
            zf.writestr(f"{name}.csv", s.getvalue())
        cols, rows = flat_catalog(conn, tid)
        s = io.StringIO()
        w = csv.writer(s)
        w.writerow(cols)
        for r in rows:
            w.writerow([_csv_safe(r[c]) for c in cols])
        zf.writestr("catalog_flat.csv", s.getvalue())
        for name, (cols, rows) in records_by_type(conn, tid).items():
            s = io.StringIO()
            w = csv.writer(s)
            w.writerow(cols)
            for r in rows:
                w.writerow([_csv_safe(x) for x in r])
            zf.writestr(f"records_{name}.csv", s.getvalue())
    conn.close()
    buf.seek(0)
    return buf


def build_export_xlsx():
    """Admin-only "Excel profile" of the caller's own lab's catalog -- one
    sheet per table, plus the same flat catalog_flat view as the CSV export,
    as a single real .xlsx workbook rather than a zip of CSVs. Every table is
    filtered to tenant_id() so one lab's workbook never carries another
    lab's rows. The users table is left out on purpose -- it holds password
    hashes, and that stays true no matter who's exporting."""
    import openpyxl
    from openpyxl.utils import get_column_letter

    conn = db()
    tid = tenant_id()
    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    def _sheet(name, cols, rows):
        ws = wb.create_sheet(title=name[:31])
        ws.append(list(cols))
        for cell in ws[1]:
            cell.font = openpyxl.styles.Font(bold=True)
        for row_no, r in enumerate(rows, start=2):
            for col_no, c in enumerate(cols, start=1):
                value = r[c]
                cell = ws.cell(row=row_no, column=col_no, value=value)
                if isinstance(value, str):
                    cell.data_type = "s"  # text, never a formula, even if it starts with "="
        for i, col in enumerate(cols, start=1):
            width = max(10, min(40, len(col) + 2))
            ws.column_dimensions[get_column_letter(i)].width = width

    for table in ["organisms", "accessions", "plate_images", "models",
                  "brewing_relevance", "tags", "revival_log", "gram_stain_images",
                  "feedback", "labs", "custom_fields", "custom_field_values", "record_links"]:
        rows = conn.execute(f"SELECT * FROM {table} WHERE tenant_id=?", (tid,)).fetchall()
        cols = rows[0].keys() if rows else [
            r["name"] for r in conn.execute(f"PRAGMA table_info({table})")]
        _sheet(table, cols, rows)

    flat_cols, flat_rows = flat_catalog(conn, tid)
    _sheet("catalog_flat", flat_cols, flat_rows)
    for name, (cols, rows) in records_by_type(conn, tid).items():
        _sheet(name, cols, [dict(zip(cols, r)) for r in rows])
    conn.close()

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def get_lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
    except OSError:
        ip = "127.0.0.1"
    finally:
        s.close()
    return ip


# --------------------------------------------------------------------------- #
# Routes -- login/logout + admin (accounts, labs)
# --------------------------------------------------------------------------- #
MIN_PASSWORD_LENGTH = 8
_COMMON_PASSWORDS = {"password", "password1", "12345678", "123456789", "qwertyui", "qwerty123",
                     "11111111", "iloveyou", "letmein1", "admin123", "welcome1"}


def _password_problem(password, username=None):
    """None if the password is acceptable, else a sentence telling the person
    what to change. Deliberately modest (length, not the username, not a
    well-known password): sign-in is also rate-limited and accounts lock."""
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"Use a password of at least {MIN_PASSWORD_LENGTH} characters."
    if username and password.lower() == username.lower():
        return "The password can't be the same as the username."
    if password.lower() in _COMMON_PASSWORDS:
        return "That password is too common. Pick something less guessable."
    return None


@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user() is not None:
        return redirect(url_for("home"))
    if request.method == "POST":
        if not app.config.get("TESTING") and _ip_rate_limited(f"login:{_client_ip()}"):
            flash("Too many login attempts from this connection. Wait a few minutes and try again.")
            return redirect(url_for("login"))
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        conn = db()
        user = conn.execute(
            "SELECT * FROM users WHERE username=? AND (is_active=1 OR pending_approval=1)",
            (username,)).fetchone()
        if user is not None and user["tenant_id"] is not None:
            tenant = conn.execute("SELECT is_active FROM tenants WHERE tenant_id=?",
                                  (user["tenant_id"],)).fetchone()
            if tenant is None or not tenant["is_active"]:
                conn.close()
                flash("This lab's account has been suspended. Contact the platform admin.")
                return redirect(url_for("login"))
        if user is not None and _account_locked(user):
            conn.close()
            flash(f"Too many failed attempts on this account. Try again in a few minutes, "
                 f"or ask your lab admin to reset the password.")
            return redirect(url_for("login"))
        if user is None or not check_password_hash(user["password_hash"], password):
            if user is not None:
                _register_failed_login(conn, user)
            conn.close()
            flash("Incorrect username or password.")
            return redirect(url_for("login"))
        if user["pending_approval"]:
            # Correct password, but a lab admin hasn't approved this person yet.
            conn.close()
            flash("Your request to join this lab is waiting for an admin to approve it. "
                  "Ask your lab admin to approve you (Admin page > Join requests), then log in again.")
            return redirect(url_for("login"))
        dest = session.get("login_next")
        if _signin.needs_second_factor(user):
            conn.close()
            return _signin.begin_second_factor(user, dest)
        resp = _signin.finish_sign_in(conn, user)
        conn.close()
        return resp
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    flash("Logged out.")
    return redirect(url_for("login"))


@app.route("/signup", methods=["GET", "POST"])
def signup():
    """Self-service sign-up: a lab names itself and creates its own first
    (admin) account, right here, with no approval step -- see CHANGELOG
    v4.0. Usernames are shared across the whole platform (login is by
    username alone, with no separate "which lab" step), so a lab's chosen
    admin username has to be globally unique; the form says so and a
    collision is reported plainly rather than as a generic error."""
    if current_user() is not None:
        return redirect(url_for("home"))
    if request.method == "POST":
        if not app.config.get("TESTING") and _ip_rate_limited(f"signup:{_client_ip()}"):
            flash("Too many sign-up attempts from this connection. Wait a few minutes and try again.")
            return redirect(url_for("signup"))
        join_code = _normalize_join_code(request.form.get("join_code", ""))
        lab_name = request.form.get("lab_name", "").strip()
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        full_name = request.form.get("full_name", "").strip() or None
        include_examples = bool(request.form.get("include_examples"))
        joining = bool(join_code)
        if joining:
            if not username or not password:
                flash("Username and password are both required.")
                return redirect(url_for("signup"))
        elif not lab_name or not username or not password:
            flash("Lab name, username, and password are all required.")
            return redirect(url_for("signup"))
        problem = _password_problem(password, username)
        if problem:
            flash(problem)
            return redirect(url_for("signup"))
        conn = db()
        existing = conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone()
        if existing:
            conn.close()
            flash(f"\"{username}\" is already taken. Usernames are shared across every lab on this install.")
            return redirect(url_for("signup"))
        if joining:
            target = conn.execute("SELECT * FROM tenants WHERE join_code=? AND is_active=1",
                                  (join_code,)).fetchone()
            if target is None:
                conn.close()
                flash("That join code wasn't recognised. Check it with your lab's admin "
                      "(Admin page > Join code), or leave it empty to create a new lab.")
                return redirect(url_for("signup"))
            conn.execute(
                "INSERT INTO users (tenant_id, username, password_hash, role, full_name, is_active, pending_approval) "
                "VALUES (?, ?, ?, 'user', ?, 0, 1)",
                (target["tenant_id"], username, generate_password_hash(password), full_name))
            conn.commit()
            conn.close()
            flash(f"Request sent. An admin of \"{target['name']}\" has to approve you before you can log in. "
                  "Ask them to check Admin > Join requests. Use the username and password you just chose.")
            return redirect(url_for("login"))
        activation = None
        if require_activation_code():
            act_code = _normalize_activation_code(request.form.get("activation_code", ""))
            if not act_code:
                conn.close()
                flash("An activation code is needed to create a new lab. Ask the platform administrator "
                      "for one. (If you are joining a lab that already exists, use its join code instead.)")
                return redirect(url_for("signup"))
            activation = conn.execute(
                "SELECT * FROM activation_codes WHERE code=? AND used_at IS NULL AND expires_at > datetime('now')",
                (act_code,)).fetchone()
            if activation is None:
                conn.close()
                flash("That activation code isn't valid. It may be mistyped, already used, or expired. "
                      "Ask the platform administrator for a new one.")
                return redirect(url_for("signup"))
        if _lab_name_taken(conn, lab_name):
            conn.close()
            flash(f"A lab called \"{lab_name}\" already exists on this install. A new sign-up would create a "
                  "separate, empty lab. To join the existing one, ask its admin for the join code "
                  "(Admin page > Join code) and enter it below; otherwise choose a different lab name.")
            return redirect(url_for("signup"))
        cur = conn.execute("INSERT INTO tenants (name, join_code) VALUES (?, ?)", (lab_name, _new_join_code()))
        new_tenant_id = cur.lastrowid
        if activation is not None:
            used = conn.execute(
                "UPDATE activation_codes SET used_at=datetime('now'), used_by_tenant_id=? "
                "WHERE code_id=? AND used_at IS NULL", (new_tenant_id, activation["code_id"]))
            if used.rowcount != 1:      # someone used it a moment ago
                conn.rollback()
                conn.close()
                flash("That activation code has just been used. Ask the platform administrator for a new one.")
                return redirect(url_for("signup"))
        conn.execute(
            "INSERT INTO users (tenant_id, username, password_hash, role, full_name) "
            "VALUES (?, ?, ?, 'admin', ?)",
            (new_tenant_id, username, generate_password_hash(password), full_name))
        conn.commit()
        new_user = conn.execute("SELECT user_id FROM users WHERE username=?", (username,)).fetchone()
        _make_default_project(conn, new_tenant_id, new_user["user_id"])
        conn.commit()
        if include_examples:
            seed_example_data(conn, new_tenant_id)
        conn.close()
        session.clear()
        session["user_id"] = new_user["user_id"]
        session["stamp"] = ""
        flash(f"Welcome. \"{lab_name}\" is set up, and you're its first admin. "
              "Colleagues join the lab with the join code on the Admin page. You can open every project in the lab; "
              "they see only the projects they create or are given access to.")
        return redirect(url_for("home"))
    return render_template("signup.html", code_required=require_activation_code())


@app.route("/superadmin")
@superadmin_required
def superadmin_home():
    conn = db()
    tenants = conn.execute("""
        SELECT t.*,
               (SELECT COUNT(*) FROM users u WHERE u.tenant_id=t.tenant_id) AS user_count,
               (SELECT COUNT(*) FROM organisms o WHERE o.tenant_id=t.tenant_id) AS strain_count
        FROM tenants t ORDER BY t.created_at DESC
    """).fetchall()
    codes = conn.execute("""
        SELECT a.*, t.name AS used_by_name,
               CASE WHEN a.used_at IS NOT NULL THEN 'used'
                    WHEN a.expires_at <= datetime('now') THEN 'expired' ELSE 'unused' END AS state
        FROM activation_codes a LEFT JOIN tenants t ON t.tenant_id=a.used_by_tenant_id
        ORDER BY a.code_id DESC LIMIT 100
    """).fetchall()
    messages = conn.execute("""
        SELECT m.*, t.name AS lab_name FROM contact_messages m
        LEFT JOIN tenants t ON t.tenant_id=m.tenant_id
        ORDER BY m.is_read ASC, m.message_id DESC LIMIT 200
    """).fetchall()
    conn.close()
    return render_template("superadmin.html", tenants=tenants, codes=codes, messages=messages,
                           category_labels=dict(CONTACT_CATEGORIES),
                           unread_messages=sum(1 for m in messages if not m["is_read"]),
                           code_days=ACTIVATION_CODE_DAYS, code_required=require_activation_code())


@app.route("/superadmin/activation-codes", methods=["POST"])
@superadmin_required
def superadmin_create_activation_code():
    note = request.form.get("note", "").strip()[:120] or None
    conn = db()
    code = _new_activation_code()
    conn.execute("INSERT INTO activation_codes (code, note, expires_at) VALUES (?, ?, datetime('now', ?))",
                 (code, note, f"+{ACTIVATION_CODE_DAYS} days"))
    conn.commit()
    conn.close()
    flash(f"New activation code: {code}. Give it to the person setting up the lab. "
          f"It works once and expires in {ACTIVATION_CODE_DAYS} days.")
    return redirect(url_for("superadmin_home"))


@app.route("/superadmin/activation-codes/<int:code_id>/revoke", methods=["POST"])
@superadmin_required
def superadmin_revoke_activation_code(code_id):
    conn = db()
    conn.execute("DELETE FROM activation_codes WHERE code_id=? AND used_at IS NULL", (code_id,))
    conn.commit()
    conn.close()
    flash("Activation code revoked.")
    return redirect(url_for("superadmin_home"))


@app.route("/superadmin/tenants/<int:tid>/toggle", methods=["POST"])
@superadmin_required
def superadmin_toggle_tenant(tid):
    conn = db()
    target = conn.execute("SELECT * FROM tenants WHERE tenant_id=?", (tid,)).fetchone()
    if target is None:
        conn.close()
        abort(404)
    conn.execute("UPDATE tenants SET is_active = 1 - is_active WHERE tenant_id=?", (tid,))
    conn.commit()
    conn.close()
    flash(f"{'Suspended' if target['is_active'] else 'Reactivated'} \"{target['name']}\".")
    return redirect(url_for("superadmin_home"))


@app.route("/admin")
@admin_required
def admin_home():
    tid = tenant_id()
    conn = db()
    users = conn.execute("SELECT * FROM users WHERE tenant_id=? AND pending_approval=0 ORDER BY username",
                         (tid,)).fetchall()
    pending = conn.execute("SELECT * FROM users WHERE tenant_id=? AND pending_approval=1 ORDER BY user_id",
                           (tid,)).fetchall()
    labs = conn.execute("SELECT * FROM labs WHERE tenant_id=? ORDER BY name", (tid,)).fetchall()
    _ensure_join_codes(conn)
    code_row = conn.execute("SELECT join_code FROM tenants WHERE tenant_id=?", (tid,)).fetchone()
    conn.close()
    return render_template("admin.html", users=users, labs=labs, pending=pending,
                           join_code=_show_join_code(code_row["join_code"] if code_row else ""),
                           role_choices=USER_ROLE_CHOICES, tenant=current_tenant(),
                           custom_fields=get_custom_fields())


# --------------------------------------------------------------------------- #
# Record types: hide built-in ones the lab does not use, add the lab's own
# --------------------------------------------------------------------------- #
RESERVED_CODES = {ty["code"] for ty in records.BUILTIN_TYPES if ty["code"]}


@app.route("/admin/record-types")
@admin_required
def admin_record_types():
    conn = db()
    tid = tenant_id()
    types = records.all_types(conn, tid, include_hidden=True)
    counts = dict(conn.execute("SELECT record_type, COUNT(*) FROM organisms WHERE tenant_id=? GROUP BY record_type",
                               (tid,)).fetchall())
    conn.close()
    return render_template("admin_record_types.html", types=types, counts=counts, categories=records.CATEGORIES,
                           field_kinds=records.FIELD_KINDS, form=request.args)


@app.route("/admin/record-types", methods=["POST"])
@admin_required
def admin_record_type_add():
    f = request.form
    label = f.get("label", "").strip()[:60]
    code = re.sub(r"[^A-Z0-9]", "", f.get("code", "").upper())
    category = f.get("category", "other")
    naming = "organism" if f.get("naming") == "organism" else "name"
    fields, errors = records.parse_field_lines(f.get("fields", ""))
    if not label:
        errors.insert(0, "Give the record type a name.")
    if not 2 <= len(code) <= 5:
        errors.append("The ID code needs 2 to 5 letters or digits, for example ANT for antibodies.")
    if code in RESERVED_CODES:
        errors.append(f"{code} is already used by a built-in type.")
    if category not in dict(records.CATEGORIES):
        category = "other"
    days = f.get("schedule_days", "").strip()
    schedule_label = f.get("schedule_label", "").strip()[:40] or None
    schedule_days = int(days) if days.isdigit() and int(days) > 0 else None
    if schedule_days and not schedule_label:
        errors.append("Name the regular check (for example \"Titre check\") or leave the interval empty.")
    key = "c_" + records.slug(label)
    conn = db()
    tid = tenant_id()
    if conn.execute("SELECT 1 FROM record_types WHERE tenant_id=? AND (key=? OR code=?)", (tid, key, code)).fetchone():
        errors.append("Your lab already has a type with that name or ID code.")
    if errors:
        types = records.all_types(conn, tid, include_hidden=True)
        conn.close()
        for e in errors:
            flash(e)
        return render_template("admin_record_types.html", types=types, counts={}, categories=records.CATEGORIES,
                               field_kinds=records.FIELD_KINDS, form=f), 400
    cur = conn.execute("INSERT INTO record_types (tenant_id, key, label, category, code, naming, description, "
                       "schedule_label, schedule_days) VALUES (?,?,?,?,?,?,?,?,?)",
                       (tid, key, label, category, code, naming, f.get("description", "").strip()[:300] or None,
                        schedule_label, schedule_days))
    for i, fld in enumerate(fields):
        conn.execute("INSERT INTO record_type_fields (type_id, key, label, kind, required, choices, position) "
                     "VALUES (?,?,?,?,?,?,?)", (cur.lastrowid, fld["key"], fld["label"], fld["kind"],
                                                int(fld["required"]), fld["choices"] or None, i))
    conn.commit()
    conn.close()
    flash(f"Added the record type \"{label}\". It is now on the Add record page.")
    return redirect(url_for("admin_record_types"))


@app.route("/admin/record-types/<key>/fields", methods=["POST"])
@admin_required
def admin_record_type_fields(key):
    conn = db()
    tid = tenant_id()
    row = conn.execute("SELECT * FROM record_types WHERE tenant_id=? AND key=?", (tid, key)).fetchone()
    if row is None:
        conn.close()
        abort(404)
    fields, errors = records.parse_field_lines(request.form.get("fields", ""))
    existing = {r["key"] for r in conn.execute("SELECT key FROM record_type_fields WHERE type_id=?", (row["type_id"],))}
    for fld in fields:
        if fld["key"] in existing:
            errors.append(f"\"{fld['label']}\" is already a field of this type.")
    if errors or not fields:
        conn.close()
        for e in errors or ["Write at least one field."]:
            flash(e)
        return redirect(url_for("admin_record_types") + f"#type-{key}")
    start = conn.execute("SELECT COALESCE(MAX(position), 0) + 1 FROM record_type_fields WHERE type_id=?",
                         (row["type_id"],)).fetchone()[0]
    for i, fld in enumerate(fields):
        conn.execute("INSERT INTO record_type_fields (type_id, key, label, kind, required, choices, position) "
                     "VALUES (?,?,?,?,?,?,?)", (row["type_id"], fld["key"], fld["label"], fld["kind"],
                                                int(fld["required"]), fld["choices"] or None, start + i))
    conn.commit()
    conn.close()
    flash(f"Added {len(fields)} field{'s' if len(fields) != 1 else ''} to {row['label']}.")
    return redirect(url_for("admin_record_types") + f"#type-{key}")


@app.route("/admin/record-types/<key>/toggle", methods=["POST"])
@admin_required
def admin_record_type_toggle(key):
    """Hide a type from the Add record page, or show it again. Existing
    records of a hidden type still open and can be edited."""
    conn = db()
    tid = tenant_id()
    if key in records.BUILTIN:
        if conn.execute("SELECT 1 FROM hidden_record_types WHERE tenant_id=? AND type_key=?", (tid, key)).fetchone():
            conn.execute("DELETE FROM hidden_record_types WHERE tenant_id=? AND type_key=?", (tid, key))
        else:
            conn.execute("INSERT INTO hidden_record_types (tenant_id, type_key) VALUES (?,?)", (tid, key))
    else:
        cur = conn.execute("UPDATE record_types SET active=1-active WHERE tenant_id=? AND key=?", (tid, key))
        if not cur.rowcount:
            conn.close()
            abort(404)
    conn.commit()
    conn.close()
    flash("Saved.")
    return redirect(url_for("admin_record_types"))


@app.route("/admin/record-types/<key>/delete", methods=["POST"])
@admin_required
def admin_record_type_delete(key):
    conn = db()
    tid = tenant_id()
    row = conn.execute("SELECT * FROM record_types WHERE tenant_id=? AND key=?", (tid, key)).fetchone()
    if row is None:
        conn.close()
        abort(404)
    if conn.execute("SELECT 1 FROM organisms WHERE tenant_id=? AND record_type=?", (tid, key)).fetchone():
        conn.close()
        flash("Records of this type exist, so it cannot be deleted. Hide it instead.")
        return redirect(url_for("admin_record_types"))
    conn.execute("DELETE FROM record_type_fields WHERE type_id=?", (row["type_id"],))
    conn.execute("DELETE FROM record_types WHERE type_id=?", (row["type_id"],))
    conn.commit()
    conn.close()
    flash(f"Deleted the record type \"{row['label']}\".")
    return redirect(url_for("admin_record_types"))


@app.route("/admin/lab-name", methods=["POST"])
@admin_required
def admin_rename_tenant():
    name = request.form.get("name", "").strip()
    if not name:
        flash("Lab name can't be empty.")
        return redirect(url_for("admin_home"))
    conn = db()
    if _lab_name_taken(conn, name, except_tenant_id=tenant_id()):
        conn.close()
        flash(f"Another lab on this install is already called \"{name}\". Choose a different name.")
        return redirect(url_for("admin_home"))
    conn.execute("UPDATE tenants SET name=? WHERE tenant_id=?", (name, tenant_id()))
    conn.commit()
    conn.close()
    flash("Lab name updated.")
    return redirect(url_for("admin_home"))


@app.route("/admin/join-requests/<int:user_id>/<action>", methods=["POST"])
@admin_required
def admin_join_request(user_id, action):
    if action not in ("approve", "decline"):
        abort(404)
    conn = db()
    target = conn.execute("SELECT * FROM users WHERE user_id=? AND tenant_id=? AND pending_approval=1",
                          (user_id, tenant_id())).fetchone()
    if target is None:
        conn.close()
        abort(404)
    if action == "approve":
        conn.execute("UPDATE users SET is_active=1, pending_approval=0 WHERE user_id=?", (user_id,))
        flash(f"Approved \"{target['username']}\". They can log in now as a regular user.")
    else:
        conn.execute("DELETE FROM users WHERE user_id=?", (user_id,))
        flash(f"Declined \"{target['username']}\". Their request was removed.")
    conn.commit()
    conn.close()
    return redirect(url_for("admin_home"))


@app.route("/admin/join-code/regenerate", methods=["POST"])
@admin_required
def admin_regenerate_join_code():
    conn = db()
    conn.execute("UPDATE tenants SET join_code=? WHERE tenant_id=?", (_new_join_code(), tenant_id()))
    conn.commit()
    conn.close()
    flash("New join code created. The old one no longer works; people who already joined are unaffected.")
    return redirect(url_for("admin_home"))


@app.route("/admin/labs", methods=["POST"])
@admin_required
def admin_add_lab():
    name = request.form.get("name", "").strip()
    if name:
        conn = db()
        try:
            conn.execute("INSERT INTO labs (tenant_id, name) VALUES (?, ?)", (tenant_id(), name))
            conn.commit()
        except sqlite3.IntegrityError:
            flash(f"\"{name}\" is already in your source-labs list.")
        conn.close()
    return redirect(url_for("admin_home"))


# --------------------------------------------------------------------------- #
# Bulk import (admin only): upload an existing strain list, check it on a
# preview page, then import the rows you keep. The uploaded file is parsed once
# and held as JSON under DATA_DIR/imports until the import is confirmed.
# --------------------------------------------------------------------------- #
IMPORT_DIR = DATA_DIR / "imports"
_IMPORT_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")


def _import_path(token):
    if not _IMPORT_TOKEN_RE.match(token or ""):
        abort(404)
    return IMPORT_DIR / f"{token}.json"


def _load_import(token):
    """Staged import for this admin's lab only; 404 for anyone else's token."""
    path = _import_path(token)
    if not path.exists():
        abort(404)
    staged = json.loads(path.read_text())
    if staged.get("tenant_id") != tenant_id():
        abort(404)
    return staged


def _cleanup_old_imports(max_age_hours=24):
    if not IMPORT_DIR.exists():
        return
    cutoff = datetime.now().timestamp() - max_age_hours * 3600
    for f in IMPORT_DIR.glob("*.json"):
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError:
            pass


def _existing_for_dupes(conn, tid):
    acc = {(r["culture_collection"].lower(), r["accession_number"].lower()): r["collection_id"]
           for r in conn.execute(
               """SELECT a.culture_collection, a.accession_number, o.collection_id
                  FROM accessions a JOIN organisms o ON o.organism_id=a.organism_id
                  WHERE a.tenant_id=?""", (tid,))}
    strains = {}
    for r in conn.execute("SELECT genus, species, strain, full_name, record_type, collection_id "
                          "FROM organisms WHERE tenant_id=?", (tid,)):
        if r["genus"]:
            strains[(r["genus"].lower(), r["species"].lower(), (r["strain"] or "").lower())] = r["collection_id"]
        else:
            strains[(r["record_type"], "", (r["full_name"] or "").lower())] = r["collection_id"]
    return acc, strains


def _import_types():
    conn = db()
    types = {ty["key"]: ty for ty in records.all_types(conn, tenant_id())}
    conn.close()
    return types


def _import_default_type(types, form):
    key = (form.get("default_type") or "").strip()
    return key if key in types else importer.DEFAULT_TYPE


def _import_custom_defs():
    """This lab's custom fields keyed the way the importer expects: cf_<id>."""
    return {f"cf_{f['field_id']}": f for f in get_custom_fields()}


def _mapping_from_form(form, ncols):
    valid = set(importer.FIELDS) | set(_import_custom_defs()) | set(importer.type_field_targets(_import_types()))
    mapping, used = [], set()
    for i in range(ncols):
        key = form.get(f"map_{i}", "").strip()
        if key in valid and key not in used:
            used.add(key)
            mapping.append(key)
        else:
            mapping.append(None)
    return mapping


def _render_import_preview(token, staged, mapping, default_type=None):
    cdefs = _import_custom_defs()
    types = _import_types()
    default_type = default_type if default_type in types else importer.DEFAULT_TYPE
    records = importer.build_records(staged["rows"], mapping, cdefs, types, default_type)
    conn = db()
    acc, strains = _existing_for_dupes(conn, staged["tenant_id"])
    import_projects = editable_projects(conn)
    conn.close()
    importer.mark_duplicates(records, acc, strains)
    counts = dict(ok=sum(1 for r in records if not r["errors"] and not r["duplicate_of"]),
                  errors=sum(1 for r in records if r["errors"]),
                  dupes=sum(1 for r in records if r["duplicate_of"] and not r["errors"]))
    examples = []
    for i in range(len(staged["headers"])):
        ex = next((row[i] for row in staged["rows"] if i < len(row) and row[i]), "")
        examples.append(ex[:40])
    return render_template("import_preview.html", token=token, filename=staged["filename"],
                           headers=staged["headers"], mapping=mapping, fields=importer.FIELDS,
                           custom_defs=cdefs, examples=examples, types=types, default_type=default_type,
                           type_targets=importer.type_field_targets(types),
                           records=records, counts=counts, projects=import_projects,
                           has_name=bool({"genus", "species"} <= set(mapping) or "full_name" in mapping))


@app.route("/admin/import", methods=["GET", "POST"])
@admin_required
def admin_import():
    if request.method == "POST":
        f = request.files.get("file")
        if not f or not f.filename:
            flash("Choose a .csv or .xlsx file first.")
            return redirect(url_for("admin_import"))
        try:
            headers, rows = importer.parse_file(f.filename, f.read())
        except importer.ImportFileError as e:
            flash(str(e))
            return redirect(url_for("admin_import"))
        IMPORT_DIR.mkdir(parents=True, exist_ok=True)
        _cleanup_old_imports()
        token = secrets.token_urlsafe(24)
        _import_path(token).write_text(json.dumps(
            dict(tenant_id=tenant_id(), filename=secure_filename(f.filename) or "import",
                 headers=headers, rows=rows)))
        return redirect(url_for("admin_import_preview", token=token))
    return render_template("import.html")


@app.route("/admin/import/template.csv")
@admin_required
def admin_import_template():
    return Response(importer.template_csv(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=import-template.csv"})


@app.route("/admin/import/<token>", methods=["GET", "POST"])
@admin_required
def admin_import_preview(token):
    staged = _load_import(token)
    ncols = len(staged["headers"])
    types = _import_types()
    if request.method == "GET":
        cmap = {k: f["name"] for k, f in _import_custom_defs().items()}
        return _render_import_preview(token, staged, importer.auto_map(staged["headers"], cmap,
                                                                       importer.type_field_targets(types)))

    mapping = _mapping_from_form(request.form, ncols)
    default_type = _import_default_type(types, request.form)
    if request.form.get("action") != "commit":
        return _render_import_preview(token, staged, mapping, default_type)

    chosen = {int(x) for x in request.form.getlist("row") if x.isdigit()}
    cdefs = _import_custom_defs()
    rows_in = importer.build_records(staged["rows"], mapping, cdefs, types, default_type)
    conn = db()
    tid = staged["tenant_id"]
    import_project = _chosen_project(conn, request.form.get("project_id"))
    if import_project is None:
        conn.close()
        flash("Choose the project these records should go into.")
        return redirect(url_for("admin_import_preview", token=token))
    acc, strains = _existing_for_dupes(conn, tid)
    importer.mark_duplicates(rows_in, acc, strains)
    # Only rows the admin ticked, and never rows with errors or known duplicates.
    todo = [r for r in rows_in if r["row_number"] in chosen and not r["errors"] and not r["duplicate_of"]]
    if not todo:
        conn.close()
        flash("No rows were selected to import.")
        return redirect(url_for("admin_import_preview", token=token))

    # Look this up before writing anything: current_user() opens its own database
    # connection, and a second connection can't read while this one holds a large
    # uncommitted write ("database is locked").
    importing_user = current_user()["username"]
    counters = {}   # collection-ID prefix -> highest number used so far (existing + this import)
    labs = {r["name"].lower(): r["lab_id"]
            for r in conn.execute("SELECT lab_id, name FROM labs WHERE tenant_id=?", (tid,))}
    new_labs = 0
    try:
        for rec in todo:
            v = rec["values"]
            rtype = types[v["record_type"]]
            begin_write(conn)
            prefix = _code(v["genus"], v["species"]) if rtype["naming"] == "organism" \
                else f"{ID_PREFIX}-{rtype['code']}"
            if prefix not in counters:
                nums = [int(r["collection_id"].rsplit("-", 1)[1]) for r in conn.execute(
                    "SELECT collection_id FROM organisms WHERE tenant_id=? AND collection_id LIKE ?",
                    (tid, prefix + "-%")) if r["collection_id"].rsplit("-", 1)[1].isdigit()]
                counters[prefix] = max(nums, default=0)
            counters[prefix] += 1
            cid = f"{prefix}-{counters[prefix]:03d}" if rtype["naming"] == "organism" \
                else f"{prefix}-{counters[prefix]:04d}"

            source_type = lab_id = online_ref = None
            if v["source_lab"]:
                lab_id = labs.get(v["source_lab"].lower())
                if lab_id is None:
                    lab_id = conn.execute("INSERT INTO labs (tenant_id, name) VALUES (?,?)",
                                          (tid, v["source_lab"])).lastrowid
                    labs[v["source_lab"].lower()] = lab_id
                    new_labs += 1
                source_type = "lab"
            elif v["online_reference"]:
                source_type, online_ref = "online", v["online_reference"]
            elif v["source_type"] and v["source_type"] != "lab":
                source_type, online_ref = v["source_type"], v["source_details"]

            ncbi = int(v["ncbi_taxonomy_id"]) if (v["ncbi_taxonomy_id"] or "").isdigit() else None
            cur = conn.execute("""INSERT INTO organisms
                (tenant_id, collection_id, record_type, genus, species, strain, full_name, ncbi_taxonomy_id, notes,
                 collection_type, gram_stain, added_by, viability_category, revival_interval_days,
                 last_revival_date, media, oxygen_requirement, optimal_temp_c, morphology_notes,
                 storage_location, storage_format, storage_temp_c, date_stored,
                 sample_source, sample_source_type, sample_source_lab_id,
                 storage_freezer, storage_rack, storage_box, storage_position, project_id, data_category,
                 revival_baseline_date)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (tid, cid, v["record_type"], v["genus"], v["species"], v["strain"], v["full_name"], ncbi, v["notes"],
                 v["collection_type"], v["gram_stain"], v["added_by"] or importing_user,
                 v["viability_category"], v["revival_interval_days"], v["last_revival_date"],
                 v["media"], v["oxygen_requirement"], v["optimal_temp_c"], v["morphology_notes"],
                 v["storage_location"], v["storage_format"], v["storage_temp_c"], v["date_stored"],
                 online_ref, source_type, lab_id,
                 v["storage_freezer"], v["storage_rack"], v["storage_box"], v["storage_position"],
                 import_project, v["data_category"], v["last_revival_date"]))
            oid = cur.lastrowid
            for key, val in rec["custom"].items():
                conn.execute("""INSERT INTO custom_field_values (organism_id, field_id, tenant_id, value)
                                VALUES (?,?,?,?)""", (oid, int(key[3:]), tid, val))
            for cc, num in rec["accessions"]:
                conn.execute("""INSERT OR IGNORE INTO accessions
                    (organism_id, tenant_id, culture_collection, accession_number) VALUES (?,?,?,?)""",
                             (oid, tid, cc, num))
            for tag in dict.fromkeys(rec["tags"]):
                conn.execute("INSERT OR IGNORE INTO tags (organism_id, tenant_id, tag) VALUES (?,?,?)",
                             (oid, tid, tag))
            records.save_values(conn, oid, rec["type_values"])
            if rtype.get("microbe_tools"):
                conn.execute("""INSERT INTO brewing_relevance (organism_id, tenant_id, role, spoilage_risk)
                                VALUES (?,?,?,?)""", (oid, tid, v["role"], v["spoilage_risk"]))
            if v["last_revival_date"]:
                recompute_revival_summary(conn, oid)
            _audit.log(conn, oid, "imported", "Added by a bulk import from a spreadsheet.", {}, _audit.snapshot(conn, oid))
        conn.commit()
    except sqlite3.Error:
        conn.rollback()
        conn.close()
        app.logger.exception("bulk import failed")
        flash("The import failed and nothing was added. Check the file and try again.")
        return redirect(url_for("admin_import_preview", token=token))
    conn.close()
    try:
        _import_path(token).unlink()
    except OSError:
        pass
    msg = f"Imported {len(todo)} record{'s' if len(todo) != 1 else ''}."
    if new_labs:
        msg += f" Added {new_labs} new source lab{'s' if new_labs != 1 else ''}."
    flash(msg)
    return redirect(url_for("catalog"))


@app.route("/admin/fields", methods=["POST"])
@admin_required
def admin_add_field():
    name = " ".join(request.form.get("name", "").split())[:60]
    ftype = request.form.get("field_type", "text")
    choices = [c.strip() for c in request.form.get("choices", "").replace(",", "\n").split("\n") if c.strip()]
    if not name:
        flash("Give the field a name.")
    elif ftype not in importer.CUSTOM_TYPES:
        flash("Pick a field type.")
    elif ftype == "choice" and len(choices) < 2:
        flash("A choice field needs at least two options (comma or line separated).")
    else:
        tid = tenant_id()
        conn = db()
        n = conn.execute("SELECT COUNT(*) FROM custom_fields WHERE tenant_id=?", (tid,)).fetchone()[0]
        if n >= MAX_CUSTOM_FIELDS:
            flash(f"A lab can have up to {MAX_CUSTOM_FIELDS} custom fields.")
        else:
            try:
                conn.execute("""INSERT INTO custom_fields (tenant_id, name, field_type, choices, sort_order)
                                VALUES (?,?,?,?,?)""",
                             (tid, name, ftype, "\n".join(choices) if ftype == "choice" else None, n))
                conn.commit()
                flash(f"Added the field \"{name}\". It now appears on every record's add and edit form.")
            except sqlite3.IntegrityError:
                flash(f"You already have a field called \"{name}\".")
        conn.close()
    return redirect(url_for("admin_home"))


@app.route("/admin/fields/<int:field_id>/delete", methods=["POST"])
@admin_required
def admin_delete_field(field_id):
    conn = db()
    field = conn.execute("SELECT name FROM custom_fields WHERE field_id=? AND tenant_id=?", (field_id, tenant_id())).fetchone()
    if field is not None:
        # the values go with the field, so each record's history keeps what it held
        for r in conn.execute("SELECT organism_id, value FROM custom_field_values WHERE field_id=? AND tenant_id=?",
                              (field_id, tenant_id())).fetchall():
            _audit.log(conn, r["organism_id"], "lab", f"The custom field {field['name']} was removed from the lab.",
                       {"Custom: " + field["name"]: r["value"] or ""}, {})
    conn.execute("DELETE FROM custom_field_values WHERE field_id=? AND tenant_id=?", (field_id, tenant_id()))
    conn.execute("DELETE FROM custom_fields WHERE field_id=? AND tenant_id=?", (field_id, tenant_id()))
    conn.commit()
    conn.close()
    flash("Field removed, along with the values recorded for it.")
    return redirect(url_for("admin_home"))


@app.route("/admin/labs/<int:lab_id>/delete", methods=["POST"])
@admin_required
def admin_delete_lab(lab_id):
    conn = db()
    conn.execute("DELETE FROM labs WHERE lab_id=? AND tenant_id=?", (lab_id, tenant_id()))
    conn.commit()
    conn.close()
    flash("Source lab removed. Records already linked to it keep showing its name.")
    return redirect(url_for("admin_home"))


@app.route("/admin/users", methods=["POST"])
@admin_required
def admin_add_user():
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    role = request.form.get("role", "user").strip()
    full_name = request.form.get("full_name", "").strip() or None
    if role not in USER_ROLE_CHOICES:
        role = "user"
    if username and password and _password_problem(password, username):
        flash(_password_problem(password, username))
        return redirect(url_for("admin_home"))
    if not username or not password:
        flash("Username and password are both required.")
        return redirect(url_for("admin_home"))
    conn = db()
    try:
        conn.execute(
            "INSERT INTO users (tenant_id, username, password_hash, role, full_name) VALUES (?,?,?,?,?)",
            (tenant_id(), username, generate_password_hash(password), role, full_name))
        conn.commit()
        flash(f"Added {role} account \"{username}\".")
    except sqlite3.IntegrityError:
        flash(f"\"{username}\" is already taken. Usernames are shared across every lab on this install.")
    conn.close()
    return redirect(url_for("admin_home"))


@app.route("/admin/users/<int:user_id>/toggle", methods=["POST"])
@admin_required
def admin_toggle_user(user_id):
    tid = tenant_id()
    conn = db()
    target = conn.execute("SELECT * FROM users WHERE user_id=? AND tenant_id=?",
                          (user_id, tid)).fetchone()
    if target is None:
        conn.close()
        abort(404)
    if target["is_active"] and target["role"] == "admin":
        active_admins = conn.execute(
            "SELECT COUNT(*) c FROM users WHERE tenant_id=? AND role='admin' AND is_active=1",
            (tid,)).fetchone()["c"]
        if active_admins <= 1:
            conn.close()
            flash("Can't deactivate the last active admin account in this lab.")
            return redirect(url_for("admin_home"))
    conn.execute("UPDATE users SET is_active = 1 - is_active WHERE user_id=? AND tenant_id=?",
                (user_id, tid))
    conn.commit()
    owned = conn.execute("SELECT COUNT(*) FROM projects WHERE tenant_id=? AND owner_user_id=? AND status<>'archived'",
                         (tid, user_id)).fetchone()[0]
    conn.close()
    if target["is_active"] and owned:
        flash(f"{target['full_name'] or target['username']} owns {owned} open project{'s' if owned != 1 else ''}. "
              "Hand them to someone else from the access report.")
        return redirect(url_for("admin_access"))
    return redirect(url_for("admin_home"))


@app.route("/admin/access")
@admin_required
def admin_access():
    """Who can see which data: every project in the lab, its owner and members."""
    tid = tenant_id()
    conn = db()
    projects = []
    for p in conn.execute("SELECT * FROM projects WHERE tenant_id=? ORDER BY status='archived', name COLLATE NOCASE",
                          (tid,)).fetchall():
        owner = conn.execute("SELECT user_id, username, is_active, COALESCE(NULLIF(full_name,''), username) AS name "
                             "FROM users WHERE user_id=?", (p["owner_user_id"],)).fetchone()
        members = conn.execute(
            "SELECT m.role, m.status, u.user_id, u.username, u.is_active, COALESCE(NULLIF(u.full_name,''), u.username) AS name "
            "FROM project_members m JOIN users u ON u.user_id=m.user_id WHERE m.project_id=? "
            "ORDER BY m.status, CASE m.role WHEN 'owner' THEN 0 WHEN 'editor' THEN 1 ELSE 2 END, name",
            (p["project_id"],)).fetchall()
        records = conn.execute("SELECT COUNT(*) FROM organisms WHERE project_id=?", (p["project_id"],)).fetchone()[0]
        projects.append(dict(p=p, owner=owner, members=members, records=records))
    admins = conn.execute("SELECT COALESCE(NULLIF(full_name,''), username) AS name FROM users "
                          "WHERE tenant_id=? AND role='admin' AND is_active=1 ORDER BY name", (tid,)).fetchall()
    history = access_history(conn, tid, limit=200)
    conn.close()
    if request.args.get("format") == "csv":
        s = io.StringIO()
        w = csv.writer(s)
        w.writerow(["project", "category", "status", "records", "access_code", "owner", "person", "username",
                    "role", "membership", "account_active"])
        for item in projects:
            p = item["p"]
            for m in item["members"] or [None]:
                w.writerow([_csv_safe(x) for x in (
                    p["name"], p["category"] or "", p["status"], item["records"], "on" if p["access_code"] else "off",
                    item["owner"]["name"] if item["owner"] else "",
                    m["name"] if m else "", m["username"] if m else "", m["role"] if m else "",
                    m["status"] if m else "", ("yes" if m["is_active"] else "no") if m else "")])
        return Response(s.getvalue(), mimetype="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="project_access.csv"'})
    return render_template("admin_access.html", projects=projects, admins=admins, history=history)


@app.route("/admin/users/<int:user_id>/reset-password", methods=["POST"])
@admin_required
def admin_reset_password(user_id):
    password = request.form.get("password", "")
    if not password:
        flash("Enter a new password.")
        return redirect(url_for("admin_home"))
    conn = db()
    target = conn.execute("SELECT * FROM users WHERE user_id=? AND tenant_id=?",
                         (user_id, tenant_id())).fetchone()
    if target is None:
        conn.close()
        abort(404)
    problem = _password_problem(password, target["username"])
    if problem:
        conn.close()
        flash(problem)
        return redirect(url_for("admin_home"))
    me = current_user()
    _pwreset.set_password(conn, user_id, generate_password_hash(password), keep_session=(user_id == me["user_id"]))
    _pwreset.record_set_by_admin(conn, target, me["user_id"])
    conn.commit()
    conn.close()
    flash("Password updated. Tell the person in person; any sign-ins they had have ended.")
    return redirect(url_for("admin_home"))


# --------------------------------------------------------------------------- #
# Routes -- projects
# --------------------------------------------------------------------------- #
PROJECT_STATUSES = ("active", "completed", "archived")

# Where a piece of work has got to. A lab runs several at once, and the question asked
# across the bench is which one is where, so a project carries a stage, a rough percentage
# and a line saying what happened. Each update is kept, so the run of them reads as a diary.
PROJECT_STAGES = ("Planning", "Sampling or collection", "Bench work", "Sequencing or analysis",
                  "Writing up", "On hold", "Finished")

# Where an assignment has got to. A supervisor sets work, the person doing it moves it
# along, and "blocked" is there because waiting on a reagent or a machine is the normal
# reason a piece of work stops, and saying so is more use than letting it go quietly late.
TASK_STATES = ("to do", "in progress", "blocked", "done")

# Wrong project codes allowed per account before it must wait. Codes have 31^8
# (about 850 billion) possibilities, so this is a second line of defence.
CODE_ATTEMPT_LIMIT = 5
CODE_ATTEMPT_WINDOW_MINUTES = 15

ACCESS_ACTIONS = {
    "created": "created the project",
    "requested": "asked for access",
    "approved": "approved",
    "declined": "declined the request of",
    "removed": "removed",
    "left": "left the project",
    "role": "changed the role of",
    "code_new": "made a new access code",
    "code_off": "switched the access code off",
    "status": "changed the status",
    "renamed": "renamed the project",
    "transferred": "handed the project to",
    "deleted": "deleted the project",
    "code_lockout": "was locked out after wrong access codes",
}


def _person_name(conn, user_id):
    if not user_id:
        return None
    row = conn.execute("SELECT COALESCE(NULLIF(full_name,''), username) AS n FROM users WHERE user_id=?",
                       (user_id,)).fetchone()
    return row["n"] if row else None


def log_access(conn, proj, action, target_user_id=None, detail=None):
    """Add one row to the access history. proj may be None for lab-level events."""
    user = current_user()
    conn.execute(
        "INSERT INTO project_access_log (tenant_id, project_id, project_name, actor_user_id, actor_name, "
        "action, target_user_id, target_name, detail) VALUES (?,?,?,?,?,?,?,?,?)",
        (user["tenant_id"], proj["project_id"] if proj else None, proj["name"] if proj else None,
         user["user_id"], _person_name(conn, user["user_id"]), action,
         target_user_id, _person_name(conn, target_user_id), detail))


def access_history(conn, tenant_id, project_id=None, limit=200):
    sql = "SELECT * FROM project_access_log WHERE tenant_id=?"
    args = [tenant_id]
    if project_id is not None:
        sql += " AND project_id=?"
        args.append(project_id)
    rows = conn.execute(sql + " ORDER BY log_id DESC LIMIT ?", (*args, limit)).fetchall()
    return [dict(r, verb=ACCESS_ACTIONS.get(r["action"], r["action"])) for r in rows]


def _code_lock_minutes(conn, user_id):
    """Minutes this account must still wait before trying another code, or 0."""
    window = f"-{CODE_ATTEMPT_WINDOW_MINUTES} minutes"
    rows = conn.execute("SELECT at FROM code_failures WHERE user_id=? AND at > datetime('now', ?) "
                        "ORDER BY at", (user_id, window)).fetchall()
    if len(rows) < CODE_ATTEMPT_LIMIT:
        return 0
    first = datetime.strptime(rows[-CODE_ATTEMPT_LIMIT]["at"], "%Y-%m-%d %H:%M:%S")
    left = first + timedelta(minutes=CODE_ATTEMPT_WINDOW_MINUTES) - datetime.utcnow()
    return max(1, int(left.total_seconds() // 60) + 1)
PROJECT_ROLES = ("owner", "editor", "viewer")
app.jinja_env.globals["pending_project_count"] = pending_project_count


def _clean(text, limit):
    return " ".join((text or "").split())[:limit]


def _clean_lines(text, limit):
    """Like _clean, but keeps the line breaks somebody typed on purpose."""
    lines = [" ".join(ln.split()) for ln in (text or "").replace("\r\n", "\n").split("\n")]
    out, blank = [], 0
    for ln in lines:
        blank = blank + 1 if ln == "" else 0
        if blank < 2:                      # one empty line between paragraphs, not five
            out.append(ln)
    return "\n".join(out).strip()[:limit]


def _is_iso_date(value):
    try:
        date.fromisoformat((value or "").strip())
        return True
    except ValueError:
        return False


def _project_or_404(conn, project_id):
    role = project_role(conn, project_id)
    if role is None:
        abort(404)
    return conn.execute("SELECT * FROM projects WHERE project_id=?", (project_id,)).fetchone(), role


@app.route("/projects")
def projects_home():
    conn = db()
    user = current_user()
    cat = request.args.get("category", "").strip()
    status = request.args.get("status", "").strip()
    everything = visible_projects(conn)
    categories = sorted({p["category"] for p in everything if p["category"]}, key=str.lower)
    rows = []
    for p in everything:
        if cat and p["category"] != cat:
            continue
        if status and p["status"] != status:
            continue
        pid = p["project_id"]
        role = project_role(conn, pid)
        count = lambda sql: conn.execute(sql, (pid,)).fetchone()[0]
        owner = conn.execute("SELECT COALESCE(NULLIF(full_name,''), username) AS n FROM users WHERE user_id=?",
                             (p["owner_user_id"],)).fetchone()
        rows.append(dict(p=p, role=role, owner=owner["n"] if owner else "",
                         latest=project_progress_now(conn, pid),
                         records=count("SELECT COUNT(*) FROM organisms WHERE project_id=?"),
                         members=count("SELECT COUNT(*) FROM project_members WHERE project_id=? AND status='active'"),
                         pending=count("SELECT COUNT(*) FROM project_members WHERE project_id=? AND status='pending'")
                         if role == "owner" else 0))
    waiting = conn.execute(
        "SELECT p.name FROM project_members m JOIN projects p ON p.project_id=m.project_id "
        "WHERE m.user_id=? AND m.status='pending' AND p.tenant_id=?", (user["user_id"], user["tenant_id"])).fetchall()
    conn.close()
    return render_template("projects.html", rows=rows, categories=categories, sel_category=cat,
                           sel_status=status, statuses=PROJECT_STATUSES, waiting=waiting)


@app.route("/projects/new", methods=["POST"])
def projects_new():
    name = _clean(request.form.get("name"), 80)
    if not name:
        flash("Give the project a name.")
        return redirect(url_for("projects_home"))
    user = current_user()
    conn = db()
    try:
        cur = conn.execute(
            "INSERT INTO projects (tenant_id, name, category, description, owner_user_id, access_code, code_created_at) "
            "VALUES (?,?,?,?,?,?,datetime('now'))",
            (user["tenant_id"], name, _clean(request.form.get("category"), 60) or None,
             _clean(request.form.get("description"), 500) or None, user["user_id"], _new_project_code()))
    except sqlite3.IntegrityError:
        conn.close()
        flash("You already have a project with that name.")
        return redirect(url_for("projects_home"))
    conn.execute("INSERT INTO project_members (project_id, user_id, role, status) VALUES (?,?, 'owner', 'active')",
                 (cur.lastrowid, user["user_id"]))
    log_access(conn, dict(project_id=cur.lastrowid, name=name), "created")
    conn.commit()
    conn.close()
    flash(f"Project \"{name}\" created. Add records to it, and share its access code only with people who should see them.")
    return redirect(url_for("project_detail", project_id=cur.lastrowid))


@app.route("/projects/join", methods=["POST"])
def projects_join():
    user = current_user()
    if _ip_rate_limited(f"projectjoin:{_client_ip()}"):
        flash("Too many attempts. Wait a few minutes and try again.")
        return redirect(url_for("projects_home"))
    code = _normalize_join_code(request.form.get("code"))
    conn = db()
    wait = _code_lock_minutes(conn, user["user_id"])
    if wait:
        conn.close()
        flash(f"Too many wrong access codes. Try again in {wait} minute{'s' if wait != 1 else ''}, "
              "or ask the project owner to check the code.")
        return redirect(url_for("projects_home"))
    proj = conn.execute("SELECT * FROM projects WHERE tenant_id=? AND access_code=? AND status<>'archived'",
                        (user["tenant_id"], code)).fetchone() if len(code) == 8 else None
    if proj is None:
        conn.execute("INSERT INTO code_failures (user_id) VALUES (?)", (user["user_id"],))
        if _code_lock_minutes(conn, user["user_id"]):
            log_access(conn, None, "code_lockout", user["user_id"],
                       f"{CODE_ATTEMPT_LIMIT} wrong codes in {CODE_ATTEMPT_WINDOW_MINUTES} minutes")
        conn.commit()
        conn.close()
        flash("That access code was not recognised. Check it with the person who gave it to you.")
        return redirect(url_for("projects_home"))
    conn.execute("DELETE FROM code_failures WHERE user_id=?", (user["user_id"],))
    existing = conn.execute("SELECT status FROM project_members WHERE project_id=? AND user_id=?",
                            (proj["project_id"], user["user_id"])).fetchone()
    if existing and existing["status"] == "active":
        conn.close()
        flash("You already have access to that project.")
        return redirect(url_for("project_detail", project_id=proj["project_id"]))
    if existing is None:
        conn.execute("INSERT INTO project_members (project_id, user_id, role, status) VALUES (?,?, 'viewer', 'pending')",
                     (proj["project_id"], user["user_id"]))
        log_access(conn, proj, "requested", user["user_id"])
    conn.commit()
    conn.close()
    flash("Request sent. The project's owner has to approve you before you can see anything in it.")
    return redirect(url_for("projects_home"))


@app.route("/projects/<int:project_id>")
def project_detail(project_id):
    conn = db()
    proj, role = _project_or_404(conn, project_id)
    members = conn.execute(
        "SELECT m.user_id, m.role, m.status, m.joined_at, u.username, COALESCE(NULLIF(u.full_name,''), u.username) AS name "
        "FROM project_members m JOIN users u ON u.user_id=m.user_id WHERE m.project_id=? "
        "ORDER BY m.status, m.role, name", (project_id,)).fetchall() if role == "owner" else []
    records = conn.execute("SELECT COUNT(*) FROM organisms WHERE project_id=?", (project_id,)).fetchone()[0]
    owner = conn.execute("SELECT COALESCE(NULLIF(full_name,''), username) AS n FROM users WHERE user_id=?",
                         (proj["owner_user_id"],)).fetchone()
    history = access_history(conn, proj["tenant_id"], project_id, limit=100) if role == "owner" else []
    progress = conn.execute("SELECT * FROM project_progress WHERE project_id=? ORDER BY entry_id DESC LIMIT 20",
                            (project_id,)).fetchall()
    plan = conn.execute("SELECT * FROM project_plan WHERE project_id=?", (project_id,)).fetchone()
    tasks = _tasks_for_project(conn, project_id)
    people = _project_people(conn, project_id, proj["tenant_id"])
    comments = conn.execute(
        "SELECT * FROM project_comments WHERE project_id=? ORDER BY comment_id", (project_id,)).fetchall()
    talk = [c for c in comments if c["task_id"] is None]
    by_task = {}
    for c in comments:
        if c["task_id"] is not None:
            by_task.setdefault(c["task_id"], []).append(c)
    candidates = conn.execute(
        "SELECT user_id, username, COALESCE(NULLIF(full_name,''), username) AS name FROM users "
        "WHERE tenant_id=? AND is_active=1 AND pending_approval=0 AND user_id IS NOT ? ORDER BY name",
        (proj["tenant_id"], proj["owner_user_id"])).fetchall() if role == "owner" else []
    conn.close()
    return render_template("project.html", p=proj, role=role, members=members, records=records,
                           owner=owner["n"] if owner else "", statuses=PROJECT_STATUSES,
                           roles=PROJECT_ROLES, code_shown=_show_join_code(proj["access_code"]),
                           history=history, candidates=candidates,
                           progress=progress, project_stages=PROJECT_STAGES,
                           plan=plan, tasks=tasks, people=people, talk=talk, task_comments=by_task,
                           task_states=TASK_STATES, today=date.today().isoformat(),
                           me=(current_user() or {})["user_id"] if current_user() else None)


@app.route("/projects/<int:project_id>/edit", methods=["POST"])
def project_edit(project_id):
    conn = db()
    proj, role = _project_or_404(conn, project_id)
    if role != "owner":
        conn.close()
        abort(403)
    name = _clean(request.form.get("name"), 80) or proj["name"]
    status = request.form.get("status", proj["status"])
    if status not in PROJECT_STATUSES:
        status = proj["status"]
    try:
        conn.execute("UPDATE projects SET name=?, category=?, description=?, status=? WHERE project_id=?",
                     (name, _clean(request.form.get("category"), 60) or None,
                      _clean(request.form.get("description"), 500) or None, status, project_id))
    except sqlite3.IntegrityError:
        conn.close()
        flash("You already have a project with that name.")
        return redirect(url_for("project_detail", project_id=project_id))
    if name != proj["name"]:
        log_access(conn, dict(project_id=project_id, name=name), "renamed", detail=f"was \"{proj['name']}\"")
    if status != proj["status"]:
        log_access(conn, dict(project_id=project_id, name=name), "status", detail=f"{proj['status']} to {status}")
    msg = "Project saved."
    if status == "archived" and proj["status"] != "archived":
        # An archived project takes no new members: the code stops working and
        # anyone still waiting is turned away.
        pending = conn.execute("SELECT user_id FROM project_members WHERE project_id=? AND status='pending'",
                               (project_id,)).fetchall()
        for row in pending:
            log_access(conn, dict(project_id=project_id, name=name), "declined", row["user_id"], "project archived")
        conn.execute("DELETE FROM project_members WHERE project_id=? AND status='pending'", (project_id,))
        if proj["access_code"]:
            conn.execute("UPDATE projects SET access_code=NULL, code_created_at=datetime('now') WHERE project_id=?",
                         (project_id,))
            log_access(conn, dict(project_id=project_id, name=name), "code_off", detail="project archived")
        msg = "Project archived. Its access code is switched off, and its records can be read but not changed."
    conn.commit()
    flash(msg)
    conn.close()
    return redirect(url_for("project_detail", project_id=project_id))


def project_progress_now(conn, project_id):
    """The latest progress entry for a project, or None if nobody has set one."""
    return conn.execute("SELECT * FROM project_progress WHERE project_id=? ORDER BY entry_id DESC LIMIT 1",
                        (project_id,)).fetchone()


def _ongoing_projects(conn):
    """Active projects the signed-in person can open, with where each has got to."""
    rows = []
    for pr in visible_projects(conn):
        if pr["status"] != "active":
            continue
        latest = project_progress_now(conn, pr["project_id"])
        rows.append(dict(p=pr, latest=latest,
                         can_edit=project_role(conn, pr["project_id"]) in ("owner", "editor"),
                         records=conn.execute("SELECT COUNT(*) FROM organisms WHERE project_id=?",
                                              (pr["project_id"],)).fetchone()[0]))
    # The one that moved most recently first, then the ones nobody has updated.
    rows.sort(key=lambda r: (r["latest"]["entered_at"] if r["latest"] else ""), reverse=True)
    return rows


def _project_people(conn, project_id, tenant_id):
    """Everyone who can be given work on this project: its members, plus the lab's
    admins, who count as owners of every project."""
    return conn.execute(
        "SELECT DISTINCT u.user_id, COALESCE(NULLIF(u.full_name,''), u.username) AS name "
        "FROM users u LEFT JOIN project_members m ON m.user_id=u.user_id AND m.project_id=? "
        "WHERE u.tenant_id=? AND u.is_active=1 AND u.pending_approval=0 "
        "AND (m.status='active' OR u.role='admin') ORDER BY name", (project_id, tenant_id)).fetchall()


def _tasks_for_project(conn, project_id):
    return conn.execute(
        "SELECT t.*, COALESCE(NULLIF(u.full_name,''), u.username) AS who, "
        "(SELECT COUNT(*) FROM project_comments c WHERE c.task_id=t.task_id) AS comments "
        "FROM project_tasks t LEFT JOIN users u ON u.user_id=t.assigned_to "
        "WHERE t.project_id=? ORDER BY t.state='done', COALESCE(t.due_on,'9999'), t.task_id",
        (project_id,)).fetchall()


def my_open_assignments(conn=None, limit=None):
    """Work set for the signed-in person that is not done, soonest first."""
    user = current_user()
    if user is None or user["tenant_id"] is None:
        return []
    own = conn or db()
    rows = own.execute(
        "SELECT t.*, p.name AS project_name FROM project_tasks t JOIN projects p ON p.project_id=t.project_id "
        "WHERE t.assigned_to=? AND t.tenant_id=? AND t.state<>'done' AND p.status<>'archived' "
        "ORDER BY COALESCE(t.due_on,'9999'), t.task_id" + (f" LIMIT {int(limit)}" if limit else ""),
        (user["user_id"], user["tenant_id"])).fetchall()
    if conn is None:
        own.close()
    return rows


app.jinja_env.globals["my_open_assignments"] = my_open_assignments


@app.route("/projects/<int:project_id>/tasks", methods=["POST"])
def project_task_add(project_id):
    """Set a piece of work. A supervisor gives it to somebody; a student can add their
    own, which is the same row with themselves in it."""
    conn = db()
    proj, role = _project_or_404(conn, project_id)
    if role not in ("owner", "editor") or proj["status"] == "archived":
        conn.close()
        abort(403)
    title = _clean(request.form.get("title"), 160)
    if not title:
        conn.close()
        flash("Give the assignment a title.")
        return redirect(url_for("project_detail", project_id=project_id) + "#work")
    due = (request.form.get("due_on") or "").strip() or None
    if due and not _is_iso_date(due):
        conn.close()
        flash("The due date goes in as year-month-day, for example 2027-03-01.")
        return redirect(url_for("project_detail", project_id=project_id) + "#work")
    who = (request.form.get("assigned_to") or "").strip()
    assigned = None
    if who:
        people = {str(r["user_id"]) for r in _project_people(conn, project_id, proj["tenant_id"])}
        if who not in people:
            conn.close()
            flash("That person is not on this project.")
            return redirect(url_for("project_detail", project_id=project_id) + "#work")
        assigned = int(who)
    user = current_user()
    conn.execute("INSERT INTO project_tasks (project_id, tenant_id, title, detail, assigned_to, due_on, "
                 "state, is_milestone, set_by) VALUES (?,?,?,?,?,?,'to do',?,?)",
                 (project_id, proj["tenant_id"], title, _clean_lines(request.form.get("detail"), 2000) or None,
                  assigned, due, 1 if request.form.get("is_milestone") else 0,
                  (user["full_name"] or user["username"]) if user else None))
    conn.commit()
    conn.close()
    flash("Assignment added.")
    return redirect(url_for("project_detail", project_id=project_id) + "#work")


@app.route("/projects/<int:project_id>/tasks/<int:task_id>/state", methods=["POST"])
def project_task_state(project_id, task_id):
    """Move a piece of work along. Whoever it was given to can move their own, and the
    supervisor can move any of them."""
    conn = db()
    proj, role = _project_or_404(conn, project_id)
    task = conn.execute("SELECT * FROM project_tasks WHERE task_id=? AND project_id=?",
                        (task_id, project_id)).fetchone()
    user = current_user()
    mine = task is not None and user is not None and task["assigned_to"] == user["user_id"]
    if task is None or proj["status"] == "archived" or not (role == "owner" or (role == "editor" and mine)):
        conn.close()
        abort(403 if task is not None else 404)
    state = request.form.get("state", "")
    if state not in TASK_STATES:
        conn.close()
        flash("That is not one of the states.")
        return redirect(url_for("project_detail", project_id=project_id) + "#work")
    conn.execute("UPDATE project_tasks SET state=?, done_at=CASE WHEN ?='done' THEN datetime('now') END "
                 "WHERE task_id=?", (state, state, task_id))
    conn.commit()
    conn.close()
    return redirect((request.form.get("back") if (request.form.get("back") or "").startswith("/")
                     and not (request.form.get("back") or "").startswith("//")
                     else url_for("project_detail", project_id=project_id) + "#work"))


@app.route("/projects/<int:project_id>/tasks/<int:task_id>/delete", methods=["POST"])
def project_task_delete(project_id, task_id):
    conn = db()
    proj, role = _project_or_404(conn, project_id)
    if role != "owner" or proj["status"] == "archived":
        conn.close()
        abort(403)
    conn.execute("DELETE FROM project_tasks WHERE task_id=? AND project_id=?", (task_id, project_id))
    conn.commit()
    conn.close()
    flash("Assignment removed, with its comments.")
    return redirect(url_for("project_detail", project_id=project_id) + "#work")


@app.route("/projects/<int:project_id>/comments", methods=["POST"])
def project_comment_add(project_id):
    """A note on the project, or on one assignment. Anybody on the project can write
    one, including a viewer, because a student reading someone else's project may
    still have something to say, and supervision that cannot be answered is not
    supervision."""
    conn = db()
    proj, role = _project_or_404(conn, project_id)
    if proj["status"] == "archived":
        conn.close()
        abort(403)
    body = _clean_lines(request.form.get("body"), 4000)
    if not body:
        conn.close()
        flash("Write something first.")
        return redirect(url_for("project_detail", project_id=project_id) + "#talk")
    raw_task = (request.form.get("task_id") or "").strip()
    task_id = None
    if raw_task:
        row = conn.execute("SELECT task_id FROM project_tasks WHERE task_id=? AND project_id=?",
                           (raw_task, project_id)).fetchone()
        if row is None:
            conn.close()
            abort(404)
        task_id = row["task_id"]
    user = current_user()
    conn.execute("INSERT INTO project_comments (project_id, tenant_id, task_id, body, written_by, user_id) "
                 "VALUES (?,?,?,?,?,?)",
                 (project_id, proj["tenant_id"], task_id, body,
                  (user["full_name"] or user["username"]) if user else None,
                  user["user_id"] if user else None))
    conn.commit()
    conn.close()
    flash("Comment added.")
    return redirect(url_for("project_detail", project_id=project_id) +
                    (f"#task-{task_id}" if task_id else "#talk"))


@app.route("/projects/<int:project_id>/comments/<int:comment_id>/delete", methods=["POST"])
def project_comment_delete(project_id, comment_id):
    """Your own words, or the supervisor tidying up. Nobody else's."""
    conn = db()
    proj, role = _project_or_404(conn, project_id)
    row = conn.execute("SELECT * FROM project_comments WHERE comment_id=? AND project_id=?",
                       (comment_id, project_id)).fetchone()
    user = current_user()
    if row is None:
        conn.close()
        abort(404)
    if not (role == "owner" or (user is not None and row["user_id"] == user["user_id"])):
        conn.close()
        abort(403)
    conn.execute("DELETE FROM project_comments WHERE comment_id=?", (comment_id,))
    conn.commit()
    conn.close()
    flash("Comment removed.")
    return redirect(url_for("project_detail", project_id=project_id) + "#talk")


@app.route("/projects/<int:project_id>/plan", methods=["POST"])
def project_plan_save(project_id):
    """The study as the person doing it describes it: what it is for, what it asks,
    how it will be done, and by when. One per project, rewritten in place, because a
    plan is a current statement rather than a diary; the diary is the progress list."""
    conn = db()
    proj, role = _project_or_404(conn, project_id)
    if role not in ("owner", "editor") or proj["status"] == "archived":
        conn.close()
        abort(403)
    starts = (request.form.get("starts_on") or "").strip() or None
    ends = (request.form.get("ends_on") or "").strip() or None
    for d in (starts, ends):
        if d and not _is_iso_date(d):
            conn.close()
            flash("Dates go in as year-month-day, for example 2027-03-01.")
            return redirect(url_for("project_detail", project_id=project_id) + "#plan")
    if starts and ends and ends < starts:
        conn.close()
        flash("The end date is before the start date.")
        return redirect(url_for("project_detail", project_id=project_id) + "#plan")
    user = current_user()
    conn.execute("""INSERT INTO project_plan
        (project_id, tenant_id, aim, question, approach, outputs, starts_on, ends_on, written_by, updated_at)
        VALUES (?,?,?,?,?,?,?,?,?,datetime('now'))
        ON CONFLICT(project_id) DO UPDATE SET aim=excluded.aim, question=excluded.question,
            approach=excluded.approach, outputs=excluded.outputs, starts_on=excluded.starts_on,
            ends_on=excluded.ends_on, written_by=excluded.written_by, updated_at=datetime('now')""",
        (project_id, proj["tenant_id"], _clean_lines(request.form.get("aim"), 1000) or None,
         _clean_lines(request.form.get("question"), 1000) or None,
         _clean_lines(request.form.get("approach"), 4000) or None,
         _clean_lines(request.form.get("outputs"), 1000) or None, starts, ends,
         (user["full_name"] or user["username"]) if user else None))
    conn.commit()
    conn.close()
    flash("Plan saved.")
    return redirect(url_for("project_detail", project_id=project_id) + "#plan")


@app.route("/projects/<int:project_id>/progress", methods=["POST"])
def project_progress_add(project_id):
    conn = db()
    proj, role = _project_or_404(conn, project_id)
    if role not in ("owner", "editor") or proj["status"] == "archived":
        conn.close()
        abort(403)
    # The landing page posts its own address back so the update returns there. Anything
    # that is not a plain path on this site is ignored rather than followed.
    raw_back = request.form.get("back") or ""
    back_to = raw_back if (raw_back.startswith("/") and not raw_back.startswith("//")
                           and "\\" not in raw_back) else url_for("project_detail", project_id=project_id)
    stage = request.form.get("stage", "").strip()
    if stage and stage not in PROJECT_STAGES:
        conn.close()
        flash("Choose a stage from the list.")
        return redirect(back_to)
    raw = (request.form.get("percent") or "").strip()
    percent = None
    if raw:
        try:
            percent = min(100, max(0, int(round(float(raw)))))
        except ValueError:
            conn.close()
            flash("Progress is a number between 0 and 100.")
            return redirect(back_to)
    note = _clean(request.form.get("note"), 300) or None
    if stage == "" and percent is None and note is None:
        conn.close()
        flash("Nothing to record: set a stage, a percentage or a note.")
        return redirect(back_to)
    user = current_user()
    conn.execute("INSERT INTO project_progress (project_id, tenant_id, stage, percent, note, entered_by) "
                 "VALUES (?,?,?,?,?,?)",
                 (project_id, proj["tenant_id"], stage or None, percent, note,
                  (user["full_name"] or user["username"]) if user else None))
    conn.commit()
    conn.close()
    flash("Progress recorded.")
    return redirect(back_to)


@app.route("/projects/<int:project_id>/code/<action>", methods=["POST"])
def project_code(project_id, action):
    conn = db()
    proj, role = _project_or_404(conn, project_id)
    if role != "owner" or action not in ("regenerate", "disable"):
        conn.close()
        abort(403 if role != "owner" else 404)
    if action == "regenerate" and proj["status"] == "archived":
        conn.close()
        flash("This project is archived. Set it back to active before sharing it again.")
        return redirect(url_for("project_detail", project_id=project_id))
    new = _new_project_code() if action == "regenerate" else None
    conn.execute("UPDATE projects SET access_code=?, code_created_at=datetime('now') WHERE project_id=?",
                 (new, project_id))
    log_access(conn, proj, "code_new" if new else "code_off")
    conn.commit()
    conn.close()
    flash("A new access code was created. The old one no longer works." if new
          else "Access by code is switched off. Create a new code when you want to share the project again.")
    return redirect(url_for("project_detail", project_id=project_id))


@app.route("/projects/<int:project_id>/members/<int:member_id>/<action>", methods=["POST"])
def project_member(project_id, member_id, action):
    conn = db()
    proj, role = _project_or_404(conn, project_id)
    if role != "owner" or action not in ("approve", "decline", "remove", "role"):
        conn.close()
        abort(403 if role != "owner" else 404)
    target = conn.execute(
        "SELECT m.*, u.tenant_id FROM project_members m JOIN users u ON u.user_id=m.user_id "
        "WHERE m.project_id=? AND m.user_id=?", (project_id, member_id)).fetchone()
    if target is None or target["tenant_id"] != proj["tenant_id"]:
        conn.close()
        abort(404)
    new_role = request.form.get("role", "viewer")
    if new_role not in PROJECT_ROLES:
        new_role = "viewer"
    if target["role"] == "owner" and target["status"] == "active" and action in ("remove", "role"):
        conn.close()
        flash("The owner's access cannot be removed or changed here.")
        return redirect(url_for("project_detail", project_id=project_id))
    if action == "approve" and target["status"] == "pending":
        conn.execute("UPDATE project_members SET status='active', role=? WHERE project_id=? AND user_id=?",
                     (new_role, project_id, member_id))
        log_access(conn, proj, "approved", member_id, f"as {new_role}")
        flash("Access granted.")
    elif action in ("decline", "remove"):
        conn.execute("DELETE FROM project_members WHERE project_id=? AND user_id=?", (project_id, member_id))
        log_access(conn, proj, "declined" if action == "decline" else "removed", member_id,
                   None if action == "decline" else f"was {target['role']}")
        flash("Request declined." if action == "decline" else "Access removed.")
    elif action == "role" and target["status"] == "active" and new_role != target["role"]:
        conn.execute("UPDATE project_members SET role=? WHERE project_id=? AND user_id=?",
                     (new_role, project_id, member_id))
        log_access(conn, proj, "role", member_id, f"{target['role']} to {new_role}")
        flash("Role changed.")
    conn.commit()
    conn.close()
    return redirect(url_for("project_detail", project_id=project_id))


@app.route("/projects/<int:project_id>/leave", methods=["POST"])
def project_leave(project_id):
    conn = db()
    proj, role = _project_or_404(conn, project_id)
    user = current_user()
    mine = conn.execute("SELECT role FROM project_members WHERE project_id=? AND user_id=?",
                        (project_id, user["user_id"])).fetchone()
    if mine is None or mine["role"] == "owner":
        conn.close()
        flash("The owner cannot leave a project.")
        return redirect(url_for("project_detail", project_id=project_id))
    conn.execute("DELETE FROM project_members WHERE project_id=? AND user_id=?", (project_id, user["user_id"]))
    log_access(conn, proj, "left", user["user_id"])
    conn.commit()
    conn.close()
    flash("You no longer have access to that project.")
    return redirect(url_for("projects_home"))


@app.route("/projects/<int:project_id>/transfer", methods=["POST"])
def project_transfer(project_id):
    """Hand a project to another person in the lab, for example when a student
    leaves. The owner or a lab administrator can do it. The new owner gets full
    control; the previous owner stays on as an editor unless their account is
    deactivated."""
    conn = db()
    proj, role = _project_or_404(conn, project_id)
    if role != "owner":
        conn.close()
        abort(403)
    try:
        new_owner = int(request.form.get("new_owner", ""))
    except ValueError:
        new_owner = None
    target = conn.execute("SELECT * FROM users WHERE user_id=? AND tenant_id=? AND is_active=1 AND pending_approval=0",
                          (new_owner, proj["tenant_id"])).fetchone() if new_owner else None
    if target is None or target["user_id"] == proj["owner_user_id"]:
        conn.close()
        flash("Choose an active person in the lab to hand the project to.")
        return redirect(url_for("project_detail", project_id=project_id))
    old = proj["owner_user_id"]
    try:
        conn.execute("UPDATE projects SET owner_user_id=? WHERE project_id=?", (target["user_id"], project_id))
    except sqlite3.IntegrityError:
        who = _person_name(conn, target["user_id"])
        conn.close()
        flash(f"{who} already owns a project with this name. Rename one of them first.")
        return redirect(url_for("project_detail", project_id=project_id))
    conn.execute("INSERT INTO project_members (project_id, user_id, role, status) VALUES (?,?, 'owner', 'active') "
                 "ON CONFLICT(project_id, user_id) DO UPDATE SET role='owner', status='active'",
                 (project_id, target["user_id"]))
    if old:
        old_user = conn.execute("SELECT is_active FROM users WHERE user_id=?", (old,)).fetchone()
        if old_user and old_user["is_active"]:
            conn.execute("UPDATE project_members SET role='editor' WHERE project_id=? AND user_id=?", (project_id, old))
        else:
            conn.execute("DELETE FROM project_members WHERE project_id=? AND user_id=?", (project_id, old))
    log_access(conn, proj, "transferred", target["user_id"],
               f"from {_person_name(conn, old) or 'nobody'}")
    conn.commit()
    conn.close()
    flash(f"The project now belongs to {target['full_name'] or target['username']}.")
    return redirect(url_for("project_detail", project_id=project_id))


@app.route("/projects/<int:project_id>/delete", methods=["POST"])
def project_delete(project_id):
    conn = db()
    proj, role = _project_or_404(conn, project_id)
    if role != "owner":
        conn.close()
        abort(403)
    if proj["is_default"]:
        conn.close()
        flash("The lab's General project cannot be deleted.")
        return redirect(url_for("project_detail", project_id=project_id))
    if conn.execute("SELECT 1 FROM organisms WHERE project_id=? UNION ALL SELECT 1 FROM sequence_records "
                    "WHERE project_id=? LIMIT 1", (project_id, project_id)).fetchone():
        conn.close()
        flash("A project that still holds records cannot be deleted. Move or delete its records first.")
        return redirect(url_for("project_detail", project_id=project_id))
    conn.execute("DELETE FROM project_members WHERE project_id=?", (project_id,))
    conn.execute("DELETE FROM env_samples WHERE project_id=?", (project_id,))   # pre-5.0 rows, already moved
    conn.execute("DELETE FROM projects WHERE project_id=?", (project_id,))
    log_access(conn, proj, "deleted")
    conn.commit()
    conn.close()
    flash("Project deleted.")
    return redirect(url_for("projects_home"))


@app.route("/projects/<int:project_id>/export")
def project_export(project_id):
    """A spreadsheet of one project's records, for owners, editors and the lab admin."""
    conn = db()
    proj, role = _project_or_404(conn, project_id)
    if role not in ("owner", "editor"):
        conn.close()
        abort(403)
    ids = {r["collection_id"] for r in conn.execute(
        "SELECT collection_id FROM organisms WHERE project_id=? AND tenant_id=?", (project_id, proj["tenant_id"]))}
    cols, rows = flat_catalog(conn, proj["tenant_id"])
    conn.close()
    s = io.StringIO()
    w = csv.writer(s)
    w.writerow(cols)
    for r in rows:
        if r["collection_id"] in ids:
            w.writerow([_csv_safe(r[c]) for c in cols])
    fname = re.sub(r"[^A-Za-z0-9_-]+", "_", proj["name"]).strip("_") or "project"
    return Response(s.getvalue(), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{fname}_records.csv"'})


@app.route("/account", methods=["GET", "POST"])
def account():
    """Anyone signed in can change their own password (no admin needed)."""
    user = current_user()
    if request.method == "POST":
        if not app.config.get("TESTING") and _ip_rate_limited(f"pw:{user['user_id']}"):
            flash("Too many attempts. Wait a few minutes and try again.")
            return redirect(url_for("account"))
        current = request.form.get("current_password", "")
        new = request.form.get("new_password", "")
        if not check_password_hash(user["password_hash"], current):
            flash("Your current password isn't right.")
            return redirect(url_for("account"))
        if new != request.form.get("confirm_password", ""):
            flash("The two new passwords don't match.")
            return redirect(url_for("account"))
        problem = _password_problem(new, user["username"])
        if problem:
            flash(problem)
            return redirect(url_for("account"))
        conn = db()
        _pwreset.set_password(conn, user["user_id"], generate_password_hash(new), keep_session=True)
        conn.commit()
        conn.close()
        flash("Password changed. Any other sign-ins to your account have ended.")
        return redirect(url_for("account"))
    return render_template("account.html", min_length=MIN_PASSWORD_LENGTH)


# --------------------------------------------------------------------------- #
# Routes -- landing + catalog
# --------------------------------------------------------------------------- #
HOME_REVIVAL_ROWS = 25


def strains_needing_revival():
    """Strains due within five days or overdue (amber and red), most urgent first."""
    conn = db()
    vis = _vis("o")
    periodic = conn.execute(
        f"SELECT * FROM organisms o WHERE o.tenant_id=? AND o.viability_category='periodic' "
        f"AND o.revival_interval_days IS NOT NULL AND {vis}",
        (tenant_id(),)
    ).fetchall()
    types = {ty["key"]: ty for ty in records.all_types(conn, tenant_id(), include_hidden=True)}
    conn.close()

    def check_name(org):
        ty = types.get(org["record_type"])
        return (ty["schedule"][0] if ty and ty.get("schedule") else "Revival")

    needs_revival = []
    for org in periodic:
        status = org_revival_status(org)
        badge = revival_badge(status)
        # surface overdue/due (red) and the amber "due soon" early-warning
        # window, but not strains that are comfortably not due yet (green)
        if badge["color"] in ("red", "amber"):
            needs_revival.append(dict(org=org, status=status, badge=badge, check=check_name(org),
                                      message=revival_notification_message(
                                          org["full_name"], status["status"],
                                          status["due_date"], status["days_overdue"])))
    # red first (most overdue first), then amber (soonest due first)
    needs_revival.sort(key=lambda r: (
        0 if r["badge"]["color"] == "red" else 1,
        -r["status"]["days_overdue"],
        r["status"]["days_until_due"],
    ))

    return needs_revival


def _names(rows, limit=2):
    """'pBS-1 and 2 others', for naming what needs doing rather than only
    counting it. A count tells somebody to go and look; a name tells them what
    they are looking for."""
    names = [r["org"]["full_name"] or r["org"]["collection_id"] for r in rows]
    if len(names) <= limit:
        return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)
    rest = len(names) - limit
    return ", ".join(names[:limit]) + f" and {rest} other{'s' if rest > 1 else ''}"


def _out_overdue(conn, tid, vis):
    """Tubes signed out and past the date they were due back. The lab already
    records this on every take-out; nothing was reading it back."""
    today = date.today().isoformat()
    return conn.execute(
        f"""SELECT o.collection_id, o.full_name, o.out_by, o.out_due FROM organisms o
            WHERE o.tenant_id=? AND o.out_by IS NOT NULL AND o.out_by<>''
              AND o.out_due IS NOT NULL AND o.out_due<>'' AND o.out_due < ?
              AND {vis} ORDER BY o.out_due""", (tid, today)).fetchall()


def _today_line(needs_revival, out_late):
    """One plain sentence for the top of the home page: what wants doing today,
    worst first, with the records named. All of it is already on the page
    somewhere; the point is that it can be read standing up, in a second."""
    red = [r for r in needs_revival if r["badge"]["color"] == "red"]
    amber = [r for r in needs_revival if r["badge"]["color"] == "amber"]
    today = date.today().strftime("%A %d %B").replace(" 0", " ")
    if not red and not amber and not out_late:
        return dict(date=today, headline="Nothing is due.", detail="", urgent=False)
    bits = []
    if red:
        bits.append(f"{len(red)} record{'s' if len(red) > 1 else ''} "
                    f"{'are' if len(red) > 1 else 'is'} due today or overdue for a check")
    if amber:
        bits.append(f"{len(amber)} {'more ' if red else ''}due within five days")
    if out_late:
        bits.append(f"{len(out_late)} tube{'s' if len(out_late) > 1 else ''} "
                    f"{'are' if len(out_late) > 1 else 'is'} out and past the date "
                    f"{'they were' if len(out_late) > 1 else 'it was'} due back")
    detail = []
    if red:
        detail.append("Overdue: " + _names(red) + ".")
    if out_late:
        detail.append("Still out: " + ", ".join(
            f"{r['full_name'] or r['collection_id']} (with {r['out_by'] or 'someone'})"
            for r in out_late[:2]) + ("." if len(out_late) <= 2 else f" and {len(out_late) - 2} more."))
    return dict(date=today, headline=", and ".join(bits) + ".",
                detail=" ".join(detail), urgent=bool(red or out_late))


@app.route("/")
def home():
    conn = db()
    tid = tenant_id()
    vis = _vis("o")
    by_type = dict(conn.execute(f"SELECT o.record_type, COUNT(*) FROM organisms o WHERE o.tenant_id=? AND {vis} "
                                "GROUP BY o.record_type", (tid,)).fetchall())
    category_of = {ty["key"]: ty["category"] for ty in records.all_types(conn, tid, include_hidden=True)}
    by_category = {}
    for key, n in by_type.items():
        by_category[category_of.get(key, "other")] = by_category.get(category_of.get(key, "other"), 0) + n
    stats = dict(
        species=sum(by_type.values()), by_category=by_category,
        library=conn.execute(f"SELECT COUNT(*) c FROM organisms o WHERE o.tenant_id=? AND o.collection_type='library' AND {vis}", (tid,)).fetchone()["c"],
        validation=conn.execute(f"SELECT COUNT(*) c FROM organisms o WHERE o.tenant_id=? AND o.collection_type='validation' AND {vis}", (tid,)).fetchone()["c"],
        models=conn.execute(f"SELECT COUNT(*) c FROM models x JOIN organisms o ON o.organism_id=x.organism_id WHERE x.tenant_id=? AND {vis}", (tid,)).fetchone()["c"],
        images=conn.execute(f"SELECT COUNT(*) c FROM plate_images x JOIN organisms o ON o.organism_id=x.organism_id WHERE x.tenant_id=? AND {vis}", (tid,)).fetchone()["c"],
    )
    recent = conn.execute(
        f"SELECT * FROM organisms o WHERE o.tenant_id=? AND {vis} ORDER BY o.organism_id DESC LIMIT 4", (tid,)
    ).fetchall()

    my_projects = visible_projects(conn)
    ongoing = _ongoing_projects(conn)
    assignments = my_open_assignments(conn)
    out_late = _out_overdue(conn, tid, vis)
    conn.close()
    needs_revival = strains_needing_revival()
    return render_template("home.html", stats=stats, recent=recent, needs_revival=needs_revival[:HOME_REVIVAL_ROWS],
                           revival_total=len(needs_revival), my_projects=my_projects, categories=records.CATEGORIES,
                           out_late=out_late, today=_today_line(needs_revival, out_late),
                           ongoing=ongoing, project_stages=PROJECT_STAGES,
                           assignments=assignments, task_states=TASK_STATES,
                           today_date=date.today().isoformat())


@app.route("/revivals")
def revivals_due():
    """Every strain the person can see that is due or nearly due, most urgent first."""
    rows, pg = paginate(strains_needing_revival())
    return render_template("revivals.html", needs_revival=rows, pg=pg)


@app.route("/catalog")
def catalog():
    q = request.args.get("q", "").strip().lower()
    genus = request.args.get("genus", "").strip()
    role = request.args.get("role", "").strip()
    ctype = request.args.get("type", "").strip()
    gram = request.args.get("gram", "").strip()
    sel_project = request.args.get("project", "").strip()
    sel_category = request.args.get("category", "").strip()
    sel_datacat = request.args.get("data", "").strip()
    kind = request.args.get("kind", "").strip()
    orgs = get_organisms()
    result = []
    conn = db()
    tid = tenant_id()
    my_projects = visible_projects(conn)
    project_by_id = {p["project_id"]: p for p in my_projects}
    categories = sorted({p["category"] for p in my_projects if p["category"]}, key=str.lower)
    # Everything searchable that lives outside the organisms row, loaded in a
    # handful of queries (not one per strain).
    extra, roles_by_org = {}, {}
    for r in conn.execute("SELECT organism_id, culture_collection || ' ' || accession_number AS t "
                          "FROM accessions WHERE tenant_id=?", (tid,)):
        extra.setdefault(r["organism_id"], []).append(r["t"])
    for r in conn.execute("SELECT organism_id, tag AS t FROM tags WHERE tenant_id=?", (tid,)):
        extra.setdefault(r["organism_id"], []).append(r["t"])
    for r in conn.execute("SELECT organism_id, value AS t FROM custom_field_values WHERE tenant_id=?", (tid,)):
        extra.setdefault(r["organism_id"], []).append(r["t"])
    for r in conn.execute("SELECT o.organism_id, l.name AS t FROM organisms o JOIN labs l "
                          "ON l.lab_id=o.sample_source_lab_id WHERE o.tenant_id=?", (tid,)):
        extra.setdefault(r["organism_id"], []).append(r["t"])
    for r in conn.execute("SELECT organism_id, role FROM brewing_relevance WHERE tenant_id=?", (tid,)):
        roles_by_org[r["organism_id"]] = r["role"]
    if q:
        for r in conn.execute("SELECT v.organism_id, v.value AS t FROM record_values v JOIN organisms o "
                              "ON o.organism_id=v.organism_id WHERE o.tenant_id=? AND v.field_key NOT LIKE '\\_%' "
                              "ESCAPE '\\'", (tid,)):
            extra.setdefault(r["organism_id"], []).append(r["t"])
    types = records.all_types(conn, tid, include_hidden=True)
    type_by_key = {ty["key"]: ty for ty in types}
    kind_keys = None
    if kind.startswith("cat:"):
        kind_keys = {ty["key"] for ty in types if ty["category"] == kind[4:]}
    elif kind:
        kind_keys = {kind}
    for o in orgs:
        if kind_keys is not None and o["record_type"] not in kind_keys:
            continue
        if sel_project and str(o["project_id"]) != sel_project:
            continue
        if sel_category and (project_by_id[o["project_id"]]["category"] if o["project_id"] in project_by_id else None) != sel_category:
            continue
        if genus and o["genus"] != genus:
            continue
        if sel_datacat and (o["data_category"] or DEFAULT_DATA_CATEGORY) != sel_datacat:
            continue
        if ctype and o["collection_type"] != ctype:
            continue
        if gram and o["gram_stain"] != gram:
            continue
        if role and roles_by_org.get(o["organism_id"]) != role:
            continue
        if q:
            hay = " ".join([str(o[c]) for c in ("collection_id", "full_name", "genus", "species", "strain", "notes",
                                                "storage_freezer", "storage_rack", "storage_box",
                                                "storage_position", "storage_location", "media")
                            if o[c] is not None] + extra.get(o["organism_id"], [])).lower()
            # every word must appear somewhere ("freezer 2 ale" finds the ale strain in freezer 2)
            if not all(word in hay for word in q.split()):
                continue
        result.append(o)
    vis = _vis("o")
    genera = [r["genus"] for r in conn.execute(
        f"SELECT DISTINCT o.genus FROM organisms o WHERE o.tenant_id=? AND o.genus<>'' AND {vis} ORDER BY o.genus", (tid,))]
    roles = [r["role"] for r in conn.execute(
        f"SELECT DISTINCT b.role FROM brewing_relevance b JOIN organisms o ON o.organism_id=b.organism_id "
        f"WHERE b.tenant_id=? AND b.role IS NOT NULL AND {vis} ORDER BY b.role", (tid,))]
    stats = dict(
        species=conn.execute(f"SELECT COUNT(*) c FROM organisms o WHERE o.tenant_id=? AND {vis}", (tid,)).fetchone()["c"],
        models=conn.execute(f"SELECT COUNT(*) c FROM models x JOIN organisms o ON o.organism_id=x.organism_id WHERE x.tenant_id=? AND {vis}", (tid,)).fetchone()["c"],
        print_ready=conn.execute(f"SELECT COUNT(*) c FROM models x JOIN organisms o ON o.organism_id=x.organism_id WHERE x.tenant_id=? AND x.is_print_ready=1 AND {vis}", (tid,)).fetchone()["c"],
        images=conn.execute(f"SELECT COUNT(*) c FROM plate_images x JOIN organisms o ON o.organism_id=x.organism_id WHERE x.tenant_id=? AND {vis}", (tid,)).fetchone()["c"],
    )
    type_counts = dict(conn.execute(f"SELECT o.record_type, COUNT(*) FROM organisms o WHERE o.tenant_id=? AND {vis} "
                                    "GROUP BY o.record_type", (tid,)).fetchall())
    result, pg = paginate(result)
    page_values = records.values_for_many(conn, [o["organism_id"] for o in result])
    conn.close()
    rows = []
    for o in result:
        ty = type_by_key.get(o["record_type"]) or dict(records.BUILTIN[records.DEFAULT_TYPE], custom=False)
        if ty["naming"] == "organism":
            detail = " ".join(x for x in (o["genus"], o["species"]) if x) + (f" · {o['strain']}" if o["strain"] else "")
            extra_bits = records.summary(ty, page_values.get(o["organism_id"], {}), limit=1)
            if extra_bits and extra_bits != o["strain"]:
                detail += " · " + extra_bits
        else:
            detail = records.summary(ty, page_values.get(o["organism_id"], {}))
        rows.append(dict(o=o, type_label=ty["label"], detail=detail, microbe=bool(ty.get("microbe_tools"))))
    present = [ty for ty in types if type_counts.get(ty["key"])]
    microbes_here = bool(type_counts.get("microbial_strain"))
    return render_template("index.html", rows=rows, orgs=result, pg=pg, genera=genera, roles=roles,
                           kind=kind, types_present=present, type_counts=type_counts,
                           record_categories=records.CATEGORIES, microbes_here=microbes_here,
                           projects=my_projects, categories=categories, project_by_id=project_by_id,
                           sel_project=sel_project, sel_category=sel_category, sel_datacat=sel_datacat,
                           stats=stats, q=q, sel_genus=genus, sel_role=role, sel_type=ctype,
                           sel_gram=gram, type_choices=COLLECTION_TYPE_CHOICES,
                           gram_choices=GRAM_CHOICES)


# --------------------------------------------------------------------------- #
# Routes -- species detail / CRUD
# --------------------------------------------------------------------------- #
@app.route("/species/<cid>")
def species(cid):
    data = get_organism(cid)
    if data is None:
        abort(404)
    return render_template("species.html", cid=cid, role_choices=ROLE_CHOICES,
                           gram_choices=GRAM_CHOICES, relations=records.RELATIONS,
                           enzyme_count=len(seqtools.ENZYMES),
                           today=date.today().isoformat(), **data)


def _editable_record(cid):
    """The record, if the person may change it; 404 or 403 otherwise."""
    data = get_organism(cid)
    if data is None:
        abort(404)
    if not data["can_edit"]:
        abort(403)
    return data


@app.route("/species/<cid>/links", methods=["POST"])
def record_link_add(cid):
    data = _editable_record(cid)
    conn = db()
    with _audit.track(conn, data["org"]["organism_id"], "link_added", skip_if_unchanged=True):
        error = _link_from_form(conn, data["org"]["organism_id"], request.form)
    conn.commit()
    conn.close()
    flash(error or "Linked.")
    return redirect(url_for("species", cid=cid) + "#links")


@app.route("/species/<cid>/links/<int:link_id>/delete", methods=["POST"])
def record_link_delete(cid, link_id):
    """Either end of a link can remove it, if the person may change that record."""
    data = _editable_record(cid)
    oid = data["org"]["organism_id"]
    conn = db()
    link = conn.execute("SELECT l.*, a.collection_id AS a_id, b.collection_id AS b_id FROM record_links l "
                        "JOIN organisms a ON a.organism_id=l.from_id JOIN organisms b ON b.organism_id=l.to_id "
                        "WHERE l.link_id=? AND l.tenant_id=? AND (l.from_id=? OR l.to_id=?)",
                        (link_id, tenant_id(), oid, oid)).fetchone()
    if link is not None:
        words = records.RELATIONS.get(link["relation"], ("linked to",))[0].lower()
        note = f"Link removed: {link['a_id']} {words} {link['b_id']}."
        before = _audit.snapshot(conn, link["from_id"])
        conn.execute("DELETE FROM record_links WHERE link_id=?", (link_id,))
        _audit.log(conn, link["from_id"], "link_removed", note, before, _audit.snapshot(conn, link["from_id"]))
        _audit.log(conn, link["to_id"], "link_removed", note)          # the other end shows it too
    conn.commit()
    conn.close()
    flash("Link removed.")
    return redirect(url_for("species", cid=cid) + "#links")


SEQUENCE_FILE_LIMIT = 2 * 1024 * 1024


@app.route("/species/<cid>/sequence", methods=["POST"])
def record_sequence_upload(cid):
    """Fill a record's sequence (and plasmid features) from a GenBank or FASTA file."""
    data = _editable_record(cid)
    key = data["seq"].get("key")
    if not key:
        abort(404)
    f = request.files.get("seqfile")
    raw = f.read(SEQUENCE_FILE_LIMIT + 1) if f else b""
    if len(raw) > SEQUENCE_FILE_LIMIT:
        flash("That file is larger than 2 MB. Upload one sequence at a time.")
        return redirect(url_for("species", cid=cid) + "#sequence")
    try:
        parsed = seqtools.read_sequence_file(raw.decode("utf-8", errors="replace"))
        seq, err = records.clean_sequence(parsed["sequence"])
        if err or not seq:
            raise ValueError(err or "The file has no sequence in it.")
    except ValueError as e:
        flash(f"The sequence was not changed. {e}")
        return redirect(url_for("species", cid=cid) + "#sequence")
    conn = db()
    oid = data["org"]["organism_id"]
    before = _audit.snapshot(conn, oid)
    records.save_values(conn, oid, {key: seq,
                                    "_features": json.dumps(parsed["features"][:200]) if parsed["features"] else None,
                                    "_topology": None if parsed["circular"] is None
                                    else ("circular" if parsed["circular"] else "linear")})
    conn.execute("UPDATE organisms SET updated_at=datetime('now') WHERE organism_id=?", (oid,))
    _audit.log(conn, oid, "sequence", f"Sequence loaded from the file {f.filename or 'uploaded'}: {len(seq):,} bp, "
               f"{len(parsed['features'])} feature(s).", before, _audit.snapshot(conn, oid))
    conn.commit()
    conn.close()
    n = len(parsed["features"])
    flash(f"Sequence saved: {len(seq):,} bp" + (f", {n} feature{'s' if n != 1 else ''}." if n else "."))
    return redirect(url_for("species", cid=cid) + "#sequence")


@app.route("/species/<cid>/sequence.fasta")
def record_fasta(cid):
    data = get_organism(cid)
    if data is None or not data["seq"].get("sequence"):
        abort(404)
    seq = data["seq"]["sequence"]
    name = re.sub(r"\s+", "_", data["org"]["full_name"])[:60]
    body = f">{cid} {name}\n" + "\n".join(seq[i:i + 70] for i in range(0, len(seq), 70)) + "\n"
    return Response(body, mimetype="text/plain; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{cid}.fasta"'})


def _sequence_field_keys(conn, tid):
    return sorted({f["key"] for ty in records.all_types(conn, tid, include_hidden=True)
                   for f in ty["fields"] if f["kind"] == "sequence"})


SEARCH_MAX_QUERY = 2000
SEARCH_MAX_HITS = 200


@app.route("/sequence-search")
def sequence_search():
    """Find records whose stored sequence contains the query, on either strand,
    allowing a few mismatches. Only records the person can open are searched."""
    raw = request.args.get("q", "")
    try:
        mm = max(0, min(3, int(request.args.get("mismatches", "0"))))
    except ValueError:
        mm = 0
    query, error, hits = None, None, []
    searched = 0
    if raw.strip():
        query, error = records.clean_sequence(raw)
        if not error and query and len(query) < 8:
            error = "Give at least 8 bases, so the matches mean something."
        elif not error and query and len(query) > SEARCH_MAX_QUERY:
            error = f"Search with up to {SEARCH_MAX_QUERY:,} bases."
        if not error and query:
            conn = db()
            tid = tenant_id()
            keys = _sequence_field_keys(conn, tid)
            marks = ",".join("?" * len(keys)) or "''"
            rows = conn.execute(
                f"SELECT o.collection_id, o.full_name, o.record_type, v.value, "
                f"(SELECT value FROM record_values t WHERE t.organism_id=o.organism_id AND t.field_key='_topology') AS topo "
                f"FROM record_values v JOIN organisms o ON o.organism_id=v.organism_id "
                f"WHERE o.tenant_id=? AND v.field_key IN ({marks}) AND {_vis('o')} ORDER BY o.collection_id",
                (tid, *keys)).fetchall()
            conn.close()
            for r in rows:
                searched += 1
                circular = (r["topo"] or ("circular" if r["record_type"] == "plasmid" else "linear")) == "circular"
                found = seqtools.find_matches(query, r["value"], mm, circular)
                if found:
                    hits.append(dict(cid=r["collection_id"], name=r["full_name"], record_type=r["record_type"],
                                     length=len(r["value"]), matches=found[:5], more=max(0, len(found) - 5),
                                     best=found[0]["mismatches"]))
                if len(hits) >= SEARCH_MAX_HITS:
                    break
            hits.sort(key=lambda h: (h["best"], h["cid"]))
    return render_template("sequence_search.html", raw=raw, query=query, mismatches=mm, error=error,
                           hits=hits, searched=searched, limit=SEARCH_MAX_HITS)


# --------------------------------------------------------------------------- #
# Storage map and printable labels
# --------------------------------------------------------------------------- #
def _natural_key(text):
    """A2 < A10 < B1 (so box positions sort the way people read them)."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", text or "")]


@app.route("/storage")
def storage_map():
    """Where everything lives: strains grouped freezer > rack > box, each box
    listing its positions. Flags two strains recorded in the same position."""
    tid = tenant_id()
    flt_freezer = request.args.get("freezer", "").strip()
    flt_box = request.args.get("box", "").strip()
    conn = db()
    rows = conn.execute("""SELECT collection_id, full_name, strain, storage_freezer, storage_rack,
                                  storage_box, storage_position, storage_location, viability_category, out_by
                           FROM organisms o WHERE o.tenant_id=? AND """ + _vis("o") + """ ORDER BY collection_id""", (tid,)).fetchall()
    # 5.4: aliquots sit in boxes too
    aliquot_rows = [dict(collection_id=f"{a['collection_id']}/{a['number']}", link_cid=a["collection_id"],
                         full_name=f"aliquot of {a['full_name']}", strain=None, storage_freezer=a["freezer"],
                         storage_rack=a["rack"], storage_box=a["box"], storage_position=a["position"],
                         storage_location=None, viability_category=None,
                         out_by=a["out_by"] if a["status"] == "out" else None, hidden=False)
                    for a in conn.execute("SELECT a.*, o.collection_id, o.full_name FROM record_aliquots a JOIN organisms o "
                                          "ON o.organism_id=a.organism_id WHERE a.tenant_id=? AND "
                                          "a.status IN ('in_store','out') AND " + _vis("o"), (tid,))]
    # Positions taken by records in projects this person cannot open: shown as
    # occupied, with nothing about the record itself, so nobody stores a tube in
    # a place that is already used.
    hidden = conn.execute("""SELECT storage_freezer, storage_rack, storage_box, storage_position
                             FROM organisms o WHERE o.tenant_id=? AND NOT (""" + _vis("o") + """)
                             AND COALESCE(storage_box, '') <> '' AND COALESCE(storage_position, '') <> ''""",
                          (tid,)).fetchall()
    conn.close()
    rows = [dict(r, hidden=False) for r in rows] + aliquot_rows
    total = len(rows)
    for n, h in enumerate(hidden):
        rows.append(dict(h, hidden=True, collection_id=f"~hidden{n}", full_name=None, strain=None))
    tree, unplaced, conflicts = {}, [], 0
    seen = {}
    for r in rows:
        if not (r["storage_freezer"] or r["storage_rack"] or r["storage_box"] or r["storage_position"]):
            unplaced.append(r)
            continue
        if flt_freezer and (r["storage_freezer"] or "") != flt_freezer:
            continue
        if flt_box and (r["storage_box"] or "") != flt_box:
            continue
        key = (r["storage_freezer"] or "(no freezer)", r["storage_rack"] or "", r["storage_box"] or "(no box)")
        if r["storage_position"]:
            pk = tuple(x.lower() for x in key) + (r["storage_position"].lower(),)
            seen.setdefault(pk, []).append(r["collection_id"])
        tree.setdefault(key, []).append(r)
    clash = {cid for ids in seen.values() if len(ids) > 1 for cid in ids}
    conflicts = sum(1 for ids in seen.values() if len(ids) > 1)
    # 5.3: boxes on the lab's list show their size, and empty ones show too
    conn = db()
    defined = _storage.boxes(conn, tid)
    conn.close()
    by_key = {(_storage._key(b["freezer"]), _storage._key(b["rack"]), _storage._key(b["name"])): b for b in defined}
    for b in defined:
        k = (b["freezer"], b["rack"] or "", b["name"])
        if not any((_storage._key(t[0]), _storage._key(t[1]), _storage._key(t[2])) ==
                   (_storage._key(k[0]), _storage._key(k[1]), _storage._key(k[2])) for t in tree):
            if (not flt_freezer or b["freezer"] == flt_freezer) and (not flt_box or b["name"] == flt_box):
                tree[k] = []
    boxes, outside = [], 0
    for key in sorted(tree, key=lambda k: tuple(_natural_key(x) for x in k)):
        entries = sorted(tree[key], key=lambda r: _natural_key(r["storage_position"] or "~"))
        d = by_key.get((_storage._key(key[0]), _storage._key(key[1]), _storage._key(key[2])))
        if d is not None:
            entries = [dict(e, outside=bool(e["storage_position"]) and
                            _storage.normalise_position(e["storage_position"], d["rows"], d["cols"])[1] is not None)
                       for e in entries]
            outside += sum(1 for e in entries if e["outside"])
        boxes.append(dict(freezer=key[0], rack=key[1], box=key[2], entries=entries,
                          size=(d["rows"], d["cols"]) if d is not None else None))
    boxes, pg = paginate(boxes, per_page=20)
    return render_template("storage.html", boxes=boxes, pg=pg, unplaced=unplaced, clash=clash,
                           conflicts=conflicts, flt_freezer=flt_freezer, flt_box=flt_box, outside=outside,
                           total=total, hidden_count=len(hidden))


def _qr_svg(url):
    if segno is None:
        return None
    from markupsafe import Markup
    return Markup(segno.make(url, error="m").svg_inline(scale=3, border=0, dark="#000", light=None, omitsize=True))


@app.route("/labels")
def label_picker():
    """Choose records to print labels for, then open the print sheet."""
    flt_freezer = request.args.get("freezer", "").strip()
    flt_box = request.args.get("box", "").strip()
    q = request.args.get("q", "").strip().lower()
    orgs = [o for o in get_organisms()
            if (not flt_freezer or (o["storage_freezer"] or "") == flt_freezer)
            and (not flt_box or (o["storage_box"] or "") == flt_box)
            and (not q or q in " ".join(str(o[c] or "") for c in ("collection_id", "full_name", "strain",
                                                                  "storage_box")).lower())]
    orgs, pg = paginate(orgs, per_page=200)
    return render_template("label_picker.html", orgs=orgs, pg=pg, q=q,
                           flt_freezer=flt_freezer, flt_box=flt_box)


@app.route("/labels/print")
def print_labels():
    """A sheet of labels: QR code (links to the strain's page), ID, name,
    accessions and storage position. Scoped to this lab's own strains."""
    cids = list(dict.fromkeys(request.args.getlist("cid")))[:300]
    if not cids:
        flash("Pick at least one record to print a label for.")
        return redirect(url_for("label_picker"))
    tid = tenant_id()
    conn = db()
    marks = ",".join("?" * len(cids))
    vis = _vis("o")
    orgs = conn.execute(f"SELECT * FROM organisms o WHERE o.tenant_id=? AND o.collection_id IN ({marks}) "
                        f"AND {vis} ORDER BY o.collection_id", (tid, *cids)).fetchall()
    accs = {}
    for a in conn.execute(f"""SELECT o.collection_id, a.culture_collection, a.accession_number
                              FROM accessions a JOIN organisms o ON o.organism_id=a.organism_id
                              WHERE o.tenant_id=? AND o.collection_id IN ({marks}) AND {vis}""", (tid, *cids)):
        accs.setdefault(a["collection_id"], []).append(f"{a['culture_collection']} {a['accession_number']}")
    vals = records.values_for_many(conn, [o["organism_id"] for o in orgs])
    types = {ty["key"]: ty for ty in records.all_types(conn, tid, include_hidden=True)}
    conn.close()
    if not orgs:
        abort(404)
    base = (os.environ.get("PUBLIC_BASE_URL") or request.url_root).rstrip("/")

    def lines(o):
        ty = types.get(o["record_type"])
        return records.label_lines(ty, vals.get(o["organism_id"], {})) if ty else []
    if request.args.get("aliquots") == "1":
        # 5.4: one label per aliquot in storage, its QR code leading to that aliquot
        conn = db()
        labels = []
        for o in orgs:
            for a in _stock.aliquots(conn, o["organism_id"], include_finished=False):
                labels.append(dict(cid=_stock.code(o["collection_id"], a["number"]), name=o["full_name"], strain=o["strain"],
                                   lines=[a["amount"]] if a["amount"] else [], accessions="",
                                   where=_stock.where(a),
                                   qr=_qr_svg(f"{base}{url_for('stock.aliquot_page', cid=o['collection_id'], number=a['number'])}")))
        conn.close()
    else:
        labels = [dict(cid=o["collection_id"], name=o["full_name"], strain=o["strain"], lines=lines(o),
                       accessions="; ".join(accs.get(o["collection_id"], [])[:3]),
                       where=storage_summary(o),
                       qr=_qr_svg(f"{base}{url_for('species', cid=o['collection_id'])}"))
                  for o in orgs]
    size = request.args.get("size", "standard")
    if size not in ("small", "standard", "large"):
        size = "standard"
    tenant = current_tenant()
    return render_template("labels.html", labels=labels, size=size, base=base,
                           lab_name=tenant["name"] if tenant else "", cids=[o["collection_id"] for o in orgs],
                           has_qr=segno is not None, public_url_set=bool(os.environ.get("PUBLIC_BASE_URL")))


@app.route("/species/<cid>/generate", methods=["POST"])
def generate(cid):
    data = get_organism(cid)
    if data is None:
        abort(404)
    n = generate_models_for(data["org"])
    if n:
        conn = db()
        _audit.log(conn, data["org"]["organism_id"], "model", f"{n} procedural 3D model(s) made.")
        conn.commit()
        conn.close()
    flash(f"Generated {n} procedural models for {data['org']['full_name']}." if n else
          f"Couldn't generate models for {data['org']['full_name']}.")
    return redirect(url_for("species", cid=cid))


@app.route("/species/<cid>/rebuild/<int:image_id>", methods=["GET", "POST"])
def build_plate_replica(cid, image_id):
    """Build (or rebuild) the 3D photo relief for one specific plate image.
    3D generation is opt-in per plate, not automatic on upload (see
    CHANGELOG v2.0) -- this is a plain GET link on the species page so
    picking a plate to build is as low-friction as clicking a link."""
    data = get_organism(cid)
    if data is None:
        abort(404)
    conn = db()
    img = conn.execute("SELECT * FROM plate_images WHERE image_id=? AND organism_id=?",
                       (image_id, data["org"]["organism_id"])).fetchone()
    conn.close()
    if img is None:
        abort(404)
    try:
        result = build_photo_relief(img, data["org"])
    except Exception as exc:
        result = dict(made=False, error=str(exc))
    if result.get("made"):
        conn = db()
        _audit.log(conn, data["org"]["organism_id"], "model", f"3D relief built from plate photo {image_id}.")
        conn.commit()
        conn.close()
        flash("Built the 3D relief from this plate photo.")
    else:
        reason = result.get("error", "unknown error")
        cv_note = _cv_missing_reason()
        extra = f" ({cv_note})" if cv_note else ""
        flash(f"Couldn't build the 3D model: {reason}.{extra}")
    return redirect(url_for("species", cid=cid))


@app.route("/species/<cid>/mark-background/<int:image_id>", methods=["POST"])
def mark_background(cid, image_id):
    data = get_organism(cid)
    if data is None:
        abort(404)
    x = request.form.get("x", type=float)
    y = request.form.get("y", type=float)
    conn = db()
    cur = conn.execute("UPDATE plate_images SET bg_marker_x=?, bg_marker_y=? WHERE image_id=? AND organism_id=?",
                       (x, y, image_id, data["org"]["organism_id"]))
    if cur.rowcount:
        _audit.log(conn, data["org"]["organism_id"], "plate_changed",
                   f"Plate photo {image_id}: background marker set at x={x}, y={y}.")
    conn.commit()
    conn.close()
    flash("Background marker saved. Rebuild the model to use it.")
    return redirect(url_for("species", cid=cid))


@app.route("/species/<cid>/clear-background/<int:image_id>", methods=["POST"])
def clear_background_marker(cid, image_id):
    data = get_organism(cid)
    if data is None:
        abort(404)
    conn = db()
    cur = conn.execute("UPDATE plate_images SET bg_marker_x=NULL, bg_marker_y=NULL WHERE image_id=? AND organism_id=?",
                       (image_id, data["org"]["organism_id"]))
    if cur.rowcount:
        _audit.log(conn, data["org"]["organism_id"], "plate_changed", f"Plate photo {image_id}: background marker cleared.")
    conn.commit()
    conn.close()
    flash("Background marker cleared.")
    return redirect(url_for("species", cid=cid))


@app.route("/species/<cid>/log-revival", methods=["POST"])
def log_revival(cid):
    data = get_organism(cid)
    if data is None:
        abort(404)
    oid = data["org"]["organism_id"]
    revival_date = request.form.get("revival_date", "").strip() or date.today().isoformat()
    revival_time = request.form.get("revival_time", "").strip() or None
    performed_by = request.form.get("performed_by", "").strip() or None
    growth_success = request.form.get("growth_success", "").strip() or None
    contamination_notes = request.form.get("contamination_notes", "").strip() or None
    colony_count = _parsed_int(request.form, "colony_count")
    problem = _date_problem(revival_date, "The check date")
    if growth_success not in ("pass", "fail"):
        problem = problem or "Choose whether the check passed or failed."
    if problem:
        flash(problem + " Nothing was saved.")
        return redirect(url_for("species", cid=cid))
    check = (data["rtype"]["schedule"][0] if data["rtype"].get("schedule") else "Revival")
    conn = db()
    with _audit.track(conn, oid, "check",
                      f"{check} on {revival_date}{' ' + revival_time if revival_time else ''}: "
                      f"{'passed' if growth_success == 'pass' else 'FAILED'}"
                      + (f", {colony_count} colonies" if colony_count is not None else "")
                      + (f", by {performed_by}" if performed_by else "")
                      + (f". Notes: {contamination_notes}" if contamination_notes else "")):
        conn.execute("""INSERT INTO revival_log
            (organism_id, tenant_id, revival_date, revival_time, performed_by, growth_success, contamination_notes,
             colony_count, entered_by_user)
            VALUES (?,?,?,?,?,?,?,?,?)""",
            (oid, data["org"]["tenant_id"], revival_date, revival_time, performed_by, growth_success,
             contamination_notes, colony_count, _username()))
        recompute_revival_summary(conn, oid)
    conn.commit()
    org = conn.execute("SELECT * FROM organisms WHERE organism_id=?", (oid,)).fetchone()
    conn.close()
    if growth_success == "fail":
        _reminders.failed_check_alert(org, check, revival_date, performed_by, contamination_notes)
        flash(f"{check} logged as FAILED. The record stays red until a passing check is logged.")
    else:
        flash("Check logged.")
    return redirect(url_for("species", cid=cid))


@app.route("/species/<cid>/revival/<int:log_id>/void", methods=["POST"])
def void_revival(cid, log_id):
    """A wrong check entry is voided, not deleted: it stays on the page, struck
    out, with who voided it, when and why, and stops counting."""
    data = get_organism(cid)
    if data is None:
        abort(404)
    reason = request.form.get("reason", "").strip()[:300]
    if len(reason) < 3:
        flash("Give a reason to void a check entry.")
        return redirect(url_for("species", cid=cid))
    oid = data["org"]["organism_id"]
    conn = db()
    row = conn.execute("SELECT * FROM revival_log WHERE log_id=? AND organism_id=? AND voided_at IS NULL",
                       (log_id, oid)).fetchone()
    if row is None:
        conn.close()
        abort(404)
    with _audit.track(conn, oid, "check_voided",
                      f"Check of {row['revival_date']} ({'passed' if row['growth_success'] == 'pass' else 'failed'}) "
                      f"voided. Reason: {reason}"):
        conn.execute("UPDATE revival_log SET voided_at=?, voided_by=?, void_reason=? WHERE log_id=?",
                     (datetime.now().isoformat(timespec="seconds"), _username(), reason, log_id))
        recompute_revival_summary(conn, oid)
    conn.commit()
    conn.close()
    flash("Entry voided. It stays in the log, marked as voided, and no longer counts.")
    return redirect(url_for("species", cid=cid))


@app.route("/species/<cid>/edit", methods=["GET", "POST"])
def edit_species(cid):
    data = get_organism(cid)
    if data is None:
        abort(404)
    rtype = data["rtype"]
    if request.method == "POST":
        if not data["can_edit"]:
            abort(403)
        form = request.form.copy()
        values, errors, warnings = records.check_values(rtype, form, keep_missing=True)
        if rtype["naming"] == "organism":
            if "full_name" in form and not form.get("full_name", "").strip():
                form["full_name"] = data["org"]["full_name"]
        elif "name" in form:
            form["full_name"] = form.get("name", "").strip()[:200]
            if not form["full_name"]:
                errors.append(f"The {records.in_sentence(rtype['label'])} needs a name.")
            else:
                conn = db()
                problem = _same_name(conn, rtype, form["full_name"], data["org"]["organism_id"])
                conn.close()
                if problem and rtype.get("mixs"):
                    errors.append(problem)
                elif problem:
                    warnings.append(problem)
        conn = db()
        errors += _storage.apply_form(conn, tenant_id(), form, org=data["org"])
        conn.close()
        if "revival_baseline_date" in form:
            problem = _date_problem(form.get("revival_baseline_date", "").strip(), "The date of the last check")
            if problem:
                errors.append(problem)
        if errors:
            for e in errors:
                flash(e)
            return _edit_form(cid, data, form), 400
        if not rtype.get("microbe_tools"):
            viability, interval = _schedule_fields(rtype, form)
            form["viability_category"] = viability
            form["revival_interval_days"] = str(interval or "")
            form["collection_type"] = data["org"]["collection_type"]
        oid = data["org"]["organism_id"]
        conn = db()
        conn.execute("BEGIN IMMEDIATE")          # nobody else saves this record between the check and the save
        before = _audit.snapshot(conn, oid)
        opened_version, opened_at = form.get("_version", ""), form.get("_opened", "")
        if opened_version and opened_version != _audit.fingerprint(before):
            others = _audit.conflict_changes(conn, data["org"], opened_at) if opened_at else []
            conn.rollback()
            conn.close()
            fresh = get_organism(cid)
            return _edit_form(cid, fresh, form, conflict=others), 409
        _save_organism_form(conn, oid, form)
        records.save_values(conn, data["org"]["organism_id"], values)
        rejected = _save_custom_values(conn, data["org"]["organism_id"], tenant_id(), form)
        if rejected:
            flash("Not saved (wrong format): " + ", ".join(rejected) + ".")
        for w in warnings:
            flash("Check: " + w)
        gram_image = request.files.get("gram_image") if rtype.get("microbe_tools") else None
        if gram_image and gram_image.filename:
            result = request.form.get("gram_stain", "").strip() or None
            _, rejected = _save_gram_stain(
                conn, data["org"], result,
                request.form.get("gram_stain_date", "").strip() or date.today().isoformat(),
                request.form.get("gram_stain_time", "").strip() or None,
                request.form.get("gram_stained_by", "").strip() or None,
                None, None, gram_image)
            if rejected:
                flash("Gram stain image wasn't saved. Use PNG/JPG/WebP/TIFF.")
        _flash_position_clash(conn, tenant_id(), request.form, exclude_oid=data["org"]["organism_id"])
        new_pid = request.form.get("project_id", "").strip()
        if new_pid and new_pid != str(data["org"]["project_id"]):
            target = _chosen_project(conn, new_pid)
            if project_role(conn, data["org"]["project_id"]) != "owner":
                flash("The record was not moved: only the project owner or the lab administrator can move records out of a project.")
            elif target is None:
                flash("The record was not moved: you can only move it to a project you can add records to.")
            else:
                conn.execute("UPDATE organisms SET project_id=? WHERE organism_id=? AND tenant_id=?",
                             (target, data["org"]["organism_id"], tenant_id()))
        if "revival_baseline_date" in form:
            conn.execute("UPDATE organisms SET revival_baseline_date=? WHERE organism_id=?",
                         (form.get("revival_baseline_date", "").strip() or None, oid))
            recompute_revival_summary(conn, oid)
        after = _audit.snapshot(conn, oid)
        moved = before.get("Project") != after.get("Project")
        _audit.log(conn, oid, "moved" if moved and len(_audit.diff(before, after)) == 1 else "edited",
                   None, before, after, skip_if_unchanged=True)
        conn.commit()
        conn.close()
        flash(f"Saved changes to {form.get('full_name') or data['org']['full_name']}.")
        return redirect(url_for("species", cid=cid))
    if not data["can_edit"]:
        abort(403)
    return _edit_form(cid, data)


def _edit_form(cid, data, form=None, conflict=None):
    """The edit page. It carries a fingerprint of the record as it is now, so a
    save made after someone else changed the record is stopped (see audit.py)."""
    conn = db()
    my_editable = editable_projects(conn)
    version = _audit.fingerprint(_audit.snapshot(conn, data["org"]["organism_id"]))
    conn.close()
    if form is not None:
        data = _with_typed_values(data, form)
    return render_template("edit_species.html", cid=cid, role_choices=ROLE_CHOICES, projects=my_editable,
                           record_version=version, opened_at=_audit.now_iso(), conflict=conflict,
                           viability_choices=VIABILITY_CHOICES,
                           type_choices=COLLECTION_TYPE_CHOICES, form=form,
                           gram_choices=GRAM_CHOICES, today=date.today().isoformat(),
                           source_choices=SAMPLE_SOURCE_CHOICES, labs=get_labs(), source_hints=SOURCE_DETAIL_HINTS, **data)


# form input name -> organisms column, where they differ
_FORM_TO_ORG = {"ncbi": "ncbi_taxonomy_id", "sample_source_ref": "sample_source"}
_FORM_TO_REL = {"role": "role", "risk": "spoilage_risk", "att_min": "attenuation_min", "att_max": "attenuation_max",
                "temp": "temp_range_c", "flavor": "flavor_compounds", "off_flavor": "off_flavor_potential",
                "application": "application_notes"}


def _with_typed_values(data, form):
    """The record as the person typed it, so a form shown again (after an error
    or an edit conflict) keeps their input instead of the saved values."""
    data = dict(data)
    org = dict(data["org"])
    for k in form.keys():
        col = _FORM_TO_ORG.get(k, k)
        if col in org and not k.startswith("_"):
            org[col] = form.get(k)
    if "name" in form and data["rtype"]["naming"] != "organism":
        org["full_name"] = form.get("name")
    data["org"] = org
    values = dict(data.get("values") or {})
    for k in form.keys():
        if k.startswith("v_"):
            values[k[2:]] = form.get(k)
    data["values"] = values
    rel = dict(data["rel"]) if data.get("rel") else {}
    for k, col in _FORM_TO_REL.items():
        if k in form:
            rel[col] = form.get(k)
    data["rel"] = rel or data.get("rel")
    data["custom"] = [dict(c, value=form.get(f"cf_{c['field_id']}", c["value"])) for c in data.get("custom") or []]
    return data


def _chosen_project(conn, raw):
    """The project id the form asked for, but only if the person may add or
    change records in it; otherwise None."""
    raw = (raw or "").strip()
    if not raw.isdigit():
        return None
    ids = {p["project_id"] for p in editable_projects(conn)}
    return int(raw) if int(raw) in ids else None


def _types_for_new(conn):
    return records.all_types(conn, tenant_id())


def _link_from_form(conn, oid, form):
    """The optional "linked to" pair on the add form. Returns an error or None."""
    relation = (form.get("link_relation") or "").strip()
    target_cid = (form.get("link_to") or "").strip()
    if not target_cid:
        return None
    if relation not in records.RELATIONS:
        return "Choose how the records are linked."
    target = conn.execute(f"SELECT organism_id FROM organisms o WHERE collection_id=? AND tenant_id=? AND {_vis('o')}",
                          (target_cid, tenant_id())).fetchone()
    if target is None:
        return f"No record {target_cid} that you can see, so no link was made."
    if target["organism_id"] == oid:
        return "A record cannot be linked to itself."
    conn.execute("INSERT OR IGNORE INTO record_links (tenant_id, from_id, to_id, relation, created_by) "
                 "VALUES (?,?,?,?,?)", (tenant_id(), oid, target["organism_id"], relation, _username()))
    return None


def _username():
    u = current_user()
    return (u["full_name"] or u["username"]) if u else None


def _schedule_fields(rtype, form):
    """(viability_category, interval) for the maintenance schedule. Microbial
    strains choose a viability category; other types with a schedule are
    periodic when an interval is given."""
    if rtype.get("microbe_tools"):
        return (form.get("viability_category", "unknown").strip() or "unknown"), _parsed_int(form, "revival_interval_days")
    days = _parsed_int(form, "revival_interval_days")
    return ("periodic" if rtype.get("schedule") and days else "unknown"), (days if rtype.get("schedule") else None)


def _same_name(conn, rtype, name, except_oid=None):
    """Another record of this type in the lab with the same name? (Any
    project, so a sample sheet never carries two samples of one name.)"""
    row = conn.execute("SELECT collection_id FROM organisms WHERE tenant_id=? AND record_type=? "
                       "AND lower(full_name)=lower(?) AND organism_id IS NOT ?",
                       (tenant_id(), rtype["key"], name, except_oid)).fetchone()
    if row is None:
        return None
    label = records.in_sentence(rtype["label"])
    return f"There is already {'an' if label[0].lower() in 'aeiou' else 'a'} {label} called \"{name}\" in your lab ({row['collection_id']})."


def _add_form(rtype, my_editable, form=None):
    return render_template("add_species.html", rtype=rtype, form=form or {}, role_choices=ROLE_CHOICES,
                           viability_choices=VIABILITY_CHOICES, type_choices=COLLECTION_TYPE_CHOICES,
                           gram_choices=GRAM_CHOICES, today=date.today().isoformat(),
                           source_choices=SAMPLE_SOURCE_CHOICES, labs=get_labs(), source_hints=SOURCE_DETAIL_HINTS,
                           custom=custom_inputs(), projects=my_editable, relations=records.RELATIONS,
                           sel_project=(form or {}).get("project_id") or request.args.get("project", ""))


@app.route("/species/new", methods=["GET", "POST"])
def add_species():
    conn = db()
    my_editable = editable_projects(conn)
    types = _types_for_new(conn)
    conn.close()
    if not my_editable:
        flash("Records belong to projects. Create a project first, or enter the access code you were given "
              "(Projects page).")
        return redirect(url_for("projects_home"))
    type_key = (request.form.get("record_type") if request.method == "POST" else request.args.get("type")) or ""
    if request.method == "POST" and not type_key:
        type_key = records.DEFAULT_TYPE
    rtype = next((ty for ty in types if ty["key"] == type_key), None)
    if rtype is None:
        if type_key:
            flash("That record type is not available in this lab.")
        conn = db()
        counts = dict(conn.execute(f"SELECT o.record_type, COUNT(*) FROM organisms o WHERE o.tenant_id=? AND "
                                   f"{_vis('o')} GROUP BY o.record_type", (tenant_id(),)).fetchall())
        conn.close()
        return render_template("record_type_picker.html", types=types, categories=records.CATEGORIES,
                               counts=counts, keep=request.args)
    if request.method == "GET":
        form = {k: v for k, v in request.args.items() if k in ("link_to", "link_relation", "project")}
        return _add_form(rtype, my_editable, form)

    form = request.form.copy()
    errors = []
    genus = species_name = ""
    if rtype["naming"] == "organism":
        genus = form.get("genus", "").strip()
        species_name = form.get("species", "").strip()
        if not genus or not species_name:
            errors.append("Genus and species are required.")
        full = form.get("full_name", "").strip() or f"{genus} {species_name}"
    else:
        full = form.get("name", "").strip()[:200]
        if not full:
            errors.append(f"Give the {records.in_sentence(rtype['label'])} a name.")
    conn = db()
    storage_errors = _storage.apply_form(conn, tenant_id(), form)
    conn.close()
    errors += storage_errors
    if not storage_errors and (not form.get("storage_freezer", "").strip() or not form.get("storage_box", "").strip()):
        errors.append("Storage location is required: enter the freezer or fridge and the box so it can be found later.")
    for key, label in (("revival_baseline_date", "The date of the last check"), ("date_stored", "The date stored")):
        problem = _date_problem(form.get(key, "").strip(), label)
        if problem:
            errors.append(problem)
    values, verrors, warnings = records.check_values(rtype, form)
    errors += verrors
    conn = db()
    if rtype["naming"] == "name" and full:
        problem = _same_name(conn, rtype, full)
        if problem and rtype.get("mixs"):
            errors.append(problem)
        elif problem:
            warnings.append(problem)
    project_id = _chosen_project(conn, form.get("project_id"))
    if project_id is None:
        errors.append("Choose a project you can add records to.")
    if errors:
        conn.close()
        for e in errors:
            flash(e)
        return _add_form(rtype, my_editable, form), 400
    tid = tenant_id()
    conn.close()
    conn = db()
    begin_write(conn)
    cid = new_record_id(conn, rtype, genus, species_name)
    source_type, lab_id, online_ref = _sample_source_fields(form)
    microbe = bool(rtype.get("microbe_tools"))
    viability, interval = _schedule_fields(rtype, form)
    cur = conn.execute("""INSERT INTO organisms
        (tenant_id, collection_id, record_type, genus, species, strain, full_name, ncbi_taxonomy_id, notes,
         collection_type, gram_stain, added_by, viability_category, revival_interval_days,
         sample_source, sample_source_type, sample_source_lab_id,
         storage_freezer, storage_rack, storage_box, storage_position,
         storage_location, storage_format, storage_temp_c, date_stored, project_id, data_category,
         revival_baseline_date)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (tid, cid, rtype["key"], genus, species_name,
         (form.get("strain", "").strip() or None) if rtype["naming"] == "organism" else None,
         full, (form.get("ncbi", "").strip() or None) if rtype["naming"] == "organism" else None,
         form.get("notes", "").strip() or None,
         (form.get("collection_type", "library").strip() or "library") if microbe else "library",
         (form.get("gram_stain", "").strip() or None) if microbe else None,
         form.get("added_by", "").strip() or _username(),
         viability, interval,
         online_ref, source_type, lab_id,
         form.get("storage_freezer", "").strip() or None,
         form.get("storage_rack", "").strip() or None,
         form.get("storage_box", "").strip() or None,
         form.get("storage_position", "").strip() or None,
         form.get("storage_location", "").strip() or None,
         form.get("storage_format", "").strip() or None,
         form.get("storage_temp_c", "").strip() or None,
         form.get("date_stored", "").strip() or None, project_id,
         clean_data_category(form.get("data_category")),
         form.get("revival_baseline_date", "").strip() or None))
    oid = cur.lastrowid
    records.save_values(conn, oid, {k: v for k, v in values.items() if v is not None})
    rejected = _save_custom_values(conn, oid, tid, form)
    if rejected:
        flash("Not saved (wrong format): " + ", ".join(rejected) + ".")
    link_error = _link_from_form(conn, oid, form)
    if link_error:
        flash(link_error)
    cc = form.get("collection", "").strip()
    acc = form.get("accession", "").strip()
    if cc and acc:
        conn.execute("INSERT INTO accessions (organism_id, tenant_id, culture_collection, accession_number) VALUES (?,?,?,?)",
                     (oid, tid, cc, acc))
    for tag in [x.strip() for x in form.get("tags", "").split(",") if x.strip()]:
        conn.execute("INSERT INTO tags (organism_id, tenant_id, tag) VALUES (?,?,?)", (oid, tid, tag))
    if microbe:
        conn.execute("""INSERT INTO brewing_relevance
            (organism_id, tenant_id, role, attenuation_min, attenuation_max, temp_range_c,
             flavor_compounds, off_flavor_potential, spoilage_risk, application_notes)
            VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (oid, tid, form.get("role", "").strip() or None,
             form.get("att_min", "").strip() or None,
             form.get("att_max", "").strip() or None,
             form.get("temp", "").strip() or None,
             form.get("flavor", "").strip() or None,
             form.get("off_flavor", "").strip() or None,
             form.get("risk", "").strip() or None,
             form.get("application", "").strip() or None))
        gram_image = request.files.get("gram_image")
        if gram_image and gram_image.filename:
            gram_result = form.get("gram_stain", "").strip() or None
            org_stub = dict(organism_id=oid, collection_id=cid, tenant_id=tid)
            _, rejected = _save_gram_stain(
                conn, org_stub, gram_result,
                form.get("gram_stain_date", "").strip() or date.today().isoformat(),
                form.get("gram_stain_time", "").strip() or None,
                form.get("added_by", "").strip() or None,
                None, None, gram_image)
            if rejected:
                flash("Gram stain image wasn't saved. Use PNG/JPG/WebP/TIFF.")
    _flash_position_clash(conn, tid, form, exclude_oid=oid)
    recompute_revival_summary(conn, oid)
    proj = conn.execute("SELECT name FROM projects WHERE project_id=?", (project_id,)).fetchone()
    _audit.log(conn, oid, "created", f"Added as {records.in_sentence(rtype['label'])} in {proj['name'] if proj else 'a project'}.",
               {}, _audit.snapshot(conn, oid))
    conn.commit()
    conn.close()
    for w in warnings:
        flash("Check: " + w)
    flash(f"Added {full} ({cid}).")
    return redirect(url_for("species", cid=cid))


def _remove_files(rel_paths, image_ids=()):
    """Delete a removed strain's photos and models (plus each model's GLB and
    texture companions) from disk. Only ever touches uploads/ and models/."""
    victims = set()
    for rel in rel_paths:
        p = DATA_DIR / rel
        victims.add(p)
        if p.suffix == ".stl":
            victims.add(p.with_suffix(".glb"))
            victims.add(p.with_name(p.stem + "-texture.png"))
    for iid in image_ids:
        victims.add(MODEL_DIR / f"img{iid}-texture.png")
    for p in victims:
        try:
            resolved = p.resolve()
            if resolved.is_file() and (UPLOAD_DIR.resolve() in resolved.parents
                                       or MODEL_DIR.resolve() in resolved.parents):
                resolved.unlink()
        except OSError:
            pass


@app.route("/species/<cid>/delete", methods=["POST"])
def delete_species(cid):
    """Deleting needs a reason and moves the record, with its photos, checks
    and links, to the recycle bin (recycle.py), where it can be restored."""
    data = get_organism(cid)
    if data is None:
        abort(404)
    reason = re.sub(r"\s+", " ", request.form.get("reason", "")).strip()[:300]
    oid = data["org"]["organism_id"]
    conn = db()
    held = conn.execute("SELECT (SELECT COUNT(*) FROM record_links WHERE to_id=?), "
                        "(SELECT COUNT(*) FROM sequence_records WHERE organism_id=?)", (oid, oid)).fetchone()
    if held[0] or held[1]:
        conn.close()
        what = " and ".join(x for x in (f"{held[0]} linked record{'s' if held[0] != 1 else ''}" if held[0] else "",
                                        f"{held[1]} sequencing record{'s' if held[1] != 1 else ''}" if held[1] else "")
                            if x)
        flash(f"Not deleted: {what} point{'s' if held[0] + held[1] == 1 else ''} to it, some perhaps in projects "
              "you cannot open. Remove those links first, so their history is not lost.")
        return redirect(url_for("species", cid=cid))
    if len(reason) < 3:
        conn.close()
        flash("Say why it is being deleted (a few words), then delete again.")
        return redirect(url_for("species", cid=cid))
    files = [r["file_path"] for r in conn.execute(
        "SELECT file_path FROM plate_images WHERE organism_id=? UNION ALL "
        "SELECT file_path FROM gram_stain_images WHERE organism_id=? UNION ALL "
        "SELECT file_path FROM models WHERE organism_id=? UNION ALL "
        "SELECT file_path FROM record_files WHERE organism_id=?", (oid, oid, oid, oid)) if r["file_path"]]
    image_ids = [r["image_id"] for r in conn.execute(
        "SELECT image_id FROM plate_images WHERE organism_id=?", (oid,))]
    org = conn.execute("SELECT * FROM organisms WHERE organism_id=? AND tenant_id=?", (oid, tenant_id())).fetchone()
    _recycle.move_to_bin(conn, org, reason, files, image_ids, current_user())
    conn.close()
    flash(f"{data['rtype']['label']} {cid} moved to the recycle bin. It can be restored for "
          f"{_recycle.BIN_DAYS} days from Recycle bin.")
    return redirect(url_for("catalog"))


@app.route("/species/<cid>/accession/<int:accession_id>/delete", methods=["POST"])
def delete_accession(cid, accession_id):
    data = get_organism(cid)
    if data is None:
        abort(404)
    conn = db()
    with _audit.track(conn, data["org"]["organism_id"], "accession_removed", skip_if_unchanged=True):
        conn.execute("DELETE FROM accessions WHERE accession_id=? AND organism_id=?",
                     (accession_id, data["org"]["organism_id"]))
    conn.commit()
    conn.close()
    return redirect(url_for("species", cid=cid))


@app.route("/species/<cid>/image/<int:image_id>/delete", methods=["POST"])
def delete_image(cid, image_id):
    data = get_organism(cid)
    if data is None:
        abort(404)
    oid = data["org"]["organism_id"]
    conn = db()
    img = conn.execute("SELECT * FROM plate_images WHERE image_id=? AND organism_id=?",
                       (image_id, oid)).fetchone()
    if img is not None:
        _audit.log(conn, oid, "plate_voided",
                   f"Plate photo {image_id} deleted ({(img['file_path'] or '').rsplit('/', 1)[-1]}"
                   + (f", {img['media']}" if img["media"] else "") + (f", taken {img['captured_date']}" if img["captured_date"] else "")
                   + (f", uploaded by {img['uploaded_by']}" if img["uploaded_by"] else "") + ").")
    files = [img["file_path"]] if img and img["file_path"] else []
    # a 3D relief built from this photo goes with it
    for m in conn.execute("SELECT file_path FROM models WHERE organism_id=? AND file_path LIKE ?",
                          (oid, f"%-img{image_id}-photorelief-%")).fetchall():
        files.append(m["file_path"])
    conn.execute("DELETE FROM models WHERE organism_id=? AND file_path LIKE ?",
                 (oid, f"%-img{image_id}-photorelief-%"))
    conn.execute("DELETE FROM plate_images WHERE image_id=? AND organism_id=?", (image_id, oid))
    conn.commit()
    conn.close()
    _remove_files(files, [image_id])
    flash("Plate image deleted.")
    return redirect(url_for("species", cid=cid))


@app.route("/species/<cid>/image/<int:image_id>/edit", methods=["POST"])
def edit_plate_image(cid, image_id):
    """Change a plate's media/incubation conditions or capture metadata
    after the fact -- a batch upload can mix media/plates, and the right
    values aren't always known (or correct) at upload time."""
    data = get_organism(cid)
    if data is None:
        abort(404)
    conn = db()
    img = conn.execute("SELECT * FROM plate_images WHERE image_id=? AND organism_id=?",
                       (image_id, data["org"]["organism_id"])).fetchone()
    if img is None:
        conn.close()
        abort(404)
    labels = dict(media="Media", atmosphere="Conditions", capture_protocol_version="Protocol", lighting="Lighting",
                  angle="Angle", resolution="Resolution", background="Background", captured_by="Captured by",
                  captured_date="Captured date", captured_time="Captured time")
    form_keys = dict(capture_protocol_version="protocol")
    changes = []
    for col, label in labels.items():
        new = request.form.get(form_keys.get(col, col), "").strip()
        if (img[col] or "") != new:
            changes.append((f"Plate {image_id}: {label}", img[col] or "", new))
    if changes:
        _audit.write(conn, data["org"]["tenant_id"], cid, "plate_changed", f"Plate photo {image_id} details changed.",
                     changes, organism_id=data["org"]["organism_id"], label=data["org"]["full_name"])
    conn.execute("""UPDATE plate_images SET
        media=?, atmosphere=?, capture_protocol_version=?, lighting=?, angle=?,
        resolution=?, background=?, captured_by=?, captured_date=?, captured_time=?
        WHERE image_id=?""",
        (request.form.get("media", "").strip() or None,
         request.form.get("atmosphere", "").strip() or None,
         request.form.get("protocol", "").strip() or None,
         request.form.get("lighting", "").strip() or None,
         request.form.get("angle", "").strip() or None,
         request.form.get("resolution", "").strip() or None,
         request.form.get("background", "").strip() or None,
         request.form.get("captured_by", "").strip() or None,
         request.form.get("captured_date", "").strip() or None,
         request.form.get("captured_time", "").strip() or None,
         image_id))
    conn.commit()
    conn.close()
    flash("Plate metadata updated.")
    return redirect(url_for("species", cid=cid))


def _save_gram_stain(conn, org, result, stain_date, stain_time, stained_by,
                     magnification, notes, image_file):
    """Shared by log_gram_stain() and the add/edit-species forms -- saves an
    optional micrograph as a dated Gram-stain history entry (the same
    pattern as plate photos and revival checks, so a strain can be
    re-stained later without losing the record) and updates the strain's
    current gram_stain field if a result was given. Returns
    (saved_image_path_or_None, image_rejected_bool) -- image_rejected is
    True only when a file was actually offered but had an unsupported
    extension, so the caller can flash a specific warning."""
    rel_path = None
    image_rejected = False
    if image_file and image_file.filename:
        ext = Path(image_file.filename).suffix.lower()
        if ext not in ALLOWED_IMG:
            image_rejected = True
        else:
            safe = secure_filename(image_file.filename)
            name = f"{org['collection_id']}-gram-{date.today().strftime('%Y%m%d')}-{secrets.token_hex(3)}-{safe}"
            dest = UPLOAD_DIR / name
            image_file.save(dest)
            rel_path = f"uploads/{name}"

    conn.execute("""INSERT INTO gram_stain_images
        (organism_id, tenant_id, file_path, result, magnification, stained_by, stain_date, stain_time, notes,
         uploaded_by, upload_timestamp)
        VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (org["organism_id"], org["tenant_id"], rel_path, result, magnification, stained_by, stain_date, stain_time, notes,
         stained_by, datetime.now().isoformat(timespec="seconds")))
    if result:
        conn.execute("UPDATE organisms SET gram_stain=?, updated_at=datetime('now') WHERE organism_id=?",
                     (result, org["organism_id"]))
    return rel_path, image_rejected


@app.route("/species/<cid>/gram-stain", methods=["POST"])
def log_gram_stain(cid):
    """Record a Gram stain result, optionally with a micrograph."""
    data = get_organism(cid)
    if data is None:
        abort(404)
    org = data["org"]
    result = request.form.get("result", "").strip() or None
    if result and result not in GRAM_CHOICES:
        result = None
    stained_by = request.form.get("stained_by", "").strip() or None
    stain_date = request.form.get("stain_date", "").strip() or date.today().isoformat()
    stain_time = request.form.get("stain_time", "").strip() or None
    magnification = request.form.get("magnification", "").strip() or None
    notes = request.form.get("notes", "").strip() or None
    f = request.files.get("image")

    conn = db()
    with _audit.track(conn, org["organism_id"], "gram",
                      f"Gram stain of {stain_date}: {result or 'no result'}"
                      + (f", by {stained_by}" if stained_by else "") + (f", {magnification}" if magnification else "")
                      + (f". Notes: {notes}" if notes else "")) as box:
        rel_path, rejected = _save_gram_stain(conn, org, result, stain_date, stain_time, stained_by,
                                             magnification, notes, f)
        if rel_path:
            box["note"] += " With a photo."
    conn.commit()
    conn.close()
    if rejected:
        flash("Gram stain image wasn't saved. Use PNG/JPG/WebP/TIFF. The result was still recorded.")
    flash("Gram stain recorded." + (" Image saved." if rel_path else ""))
    return redirect(url_for("species", cid=cid))


@app.route("/species/<cid>/gram-stain/<int:image_id>/delete", methods=["POST"])
def delete_gram_stain(cid, image_id):
    data = get_organism(cid)
    if data is None:
        abort(404)
    conn = db()
    g_row = conn.execute("SELECT * FROM gram_stain_images WHERE image_id=? AND organism_id=?",
                         (image_id, data["org"]["organism_id"])).fetchone()
    if g_row is not None:
        _audit.log(conn, data["org"]["organism_id"], "gram_voided",
                   f"Gram stain of {g_row['stain_date'] or 'unknown date'} ({g_row['result'] or 'no result'}"
                   + (f", by {g_row['stained_by']}" if g_row["stained_by"] else "") + ") deleted.")
    conn.execute("DELETE FROM gram_stain_images WHERE image_id=? AND organism_id=?",
                 (image_id, data["org"]["organism_id"]))
    conn.commit()
    conn.close()
    flash("Gram stain record deleted.")
    return redirect(url_for("species", cid=cid))


# --------------------------------------------------------------------------- #
# Routes -- upload
# --------------------------------------------------------------------------- #
@app.route("/upload", methods=["GET", "POST"])
@app.route("/species/<cid>/upload", methods=["GET", "POST"])
def upload(cid=None):
    conn = db()
    tid = tenant_id()
    # Only records the person may change are offered, and only those are accepted.
    orgs = [o for o in conn.execute(
        f"SELECT collection_id, full_name, project_id FROM organisms o WHERE o.tenant_id=? AND {_vis('o')} "
        f"ORDER BY o.collection_id", (tid,)).fetchall()
        if project_role(conn, o["project_id"]) in ("owner", "editor")]
    if request.method == "POST":
        cid = cid or request.form.get("collection_id")
        org = conn.execute("SELECT * FROM organisms WHERE collection_id=? AND tenant_id=?", (cid, tid)).fetchone()
        if org is None or project_role(conn, org["project_id"]) not in ("owner", "editor"):
            conn.close()
            flash("Unknown organism.")
            return redirect(url_for("upload"))
        # Each plate row in the form repeats the same field names (image/
        # media/atmosphere), so Werkzeug's getlist() gives parallel lists in
        # the same order the rows were submitted -- that's how one upload
        # covers several plates, each with its own photo + media + condition,
        # rather than one set of metadata forced onto every file.
        files = request.files.getlist("image")
        medias = request.form.getlist("media")
        atmospheres = request.form.getlist("atmosphere")
        kinds = request.form.getlist("image_type")
        if not files or all(f.filename == "" for f in files):
            conn.close()
            flash("No file selected.")
            return redirect(url_for("upload", cid=cid))

        uploaded_by = request.form.get("uploaded_by", "").strip() or None
        captured_date = request.form.get("captured_date", "").strip() or date.today().isoformat()
        captured_time = request.form.get("captured_time", "").strip() or None
        now_iso = datetime.now().isoformat(timespec="seconds")
        saved = 0
        for i, f in enumerate(files):
            if f.filename == "":
                continue
            ext = Path(f.filename).suffix.lower()
            if ext not in ALLOWED_IMG:
                continue
            media = (medias[i].strip() if i < len(medias) else "") or None
            kind = (kinds[i].strip() if i < len(kinds) else "") or PLATE_IMAGE_TYPE
            if kind not in IMAGE_TYPES:
                kind = PLATE_IMAGE_TYPE
            atmosphere = (atmospheres[i].strip() if i < len(atmospheres) else "") or None
            safe = secure_filename(f.filename)
            name = f"{org['collection_id']}-{date.today().strftime('%Y%m%d')}-{secrets.token_hex(3)}-{safe}"
            dest = UPLOAD_DIR / name
            f.save(dest)
            rel_path = f"uploads/{name}"
            conn.execute("""INSERT INTO plate_images
                (organism_id, tenant_id, file_path, capture_protocol_version, lighting, angle,
                 scale_bar_present, resolution, background, license, captured_by, captured_date,
                 captured_time, media, atmosphere, uploaded_by, upload_timestamp, image_type)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (org["organism_id"], tid, rel_path,
                 request.form.get("protocol", "").strip() or None,
                 request.form.get("lighting", "").strip() or None,
                 request.form.get("angle", "").strip() or None,
                 1 if request.form.get("scale_bar") else 0,
                 request.form.get("resolution", "").strip() or None,
                 request.form.get("background", "").strip() or None,
                 request.form.get("license", "").strip() or None,
                 request.form.get("captured_by", "").strip() or None,
                 captured_date, captured_time, media, atmosphere,
                 uploaded_by, now_iso, kind))
            saved += 1
        if saved:
            used = sorted({m.strip() for m in medias if m.strip()})
            _audit.log(conn, org["organism_id"], "plate", f"{saved} plate photo(s) added"
                       + (f" ({', '.join(used)})" if used else "") + ".")
        conn.commit()
        conn.close()

        # No automatic 3D build here -- it's optional per plate (see
        # build_plate_replica, a plain GET link on the species page) since
        # not every photo needs a model, and building one for every upload
        # used to happen whether or not anyone wanted it.
        if saved:
            flash(f"Uploaded {saved} plate image(s) for {org['full_name']}. "
                 f"Build a 3D model for any of them from its card below, if you want one.")
        else:
            flash("No supported image files were uploaded (use PNG/JPG/WebP/TIFF).")
        return redirect(url_for("species", cid=cid))
    conn.close()
    return render_template("upload.html", orgs=orgs, cid=cid,
                           image_types=IMAGE_TYPES, plate_type=PLATE_IMAGE_TYPE)


# --------------------------------------------------------------------------- #
# Routes -- static file serving, export, connect/QR
# --------------------------------------------------------------------------- #
def _lab_owns_file(folder, fn):
    """True only if a record belonging to the signed-in lab points at this
    file. Filenames are guessable (they contain the collection ID), and every
    lab shares one uploads/ and models/ folder, so being logged in is not
    enough: without this check any lab could fetch another's photos/models."""
    if not fn or re.search(r"[\\/]", fn):
        return False
    tid = tenant_id()
    conn = db()
    try:
        if folder == "uploads":
            rel = f"uploads/{fn}"
            vis = _vis("o")
            return any(conn.execute(f"SELECT 1 FROM {t} x JOIN organisms o ON o.organism_id=x.organism_id "
                                    f"WHERE x.tenant_id=? AND REPLACE(x.file_path, char(92), '/')=? AND {vis}",
                                    (tid, rel)).fetchone()
                       for t in ("plate_images", "gram_stain_images"))
        m = re.match(r"^img(\d+)-texture\.png$", fn)
        if m:  # baked texture of a photo relief, keyed by the (global) plate image id
            return conn.execute(f"SELECT 1 FROM plate_images x JOIN organisms o ON o.organism_id=x.organism_id "
                                f"WHERE x.tenant_id=? AND x.image_id=? AND {_vis('o')}",
                                (tid, int(m.group(1)))).fetchone() is not None
        for suffix in ("-texture.png", ".stl", ".glb"):
            if fn.endswith(suffix):
                stem = fn[:-len(suffix)]
                break
        else:
            return False
        return conn.execute(f"SELECT 1 FROM models x JOIN organisms o ON o.organism_id=x.organism_id "
                            f"WHERE x.tenant_id=? AND REPLACE(x.file_path, char(92), '/') IN (?,?) AND {_vis('o')}",
                            (tid, f"models/{stem}.stl", f"models/{stem}.glb")).fetchone() is not None
    finally:
        conn.close()


@app.route("/models/<path:fn>")
def serve_model(fn):
    if not _lab_owns_file("models", fn):
        abort(404)
    return send_from_directory(MODEL_DIR, fn)


@app.route("/uploads/<path:fn>")
def serve_upload(fn):
    if not _lab_owns_file("uploads", fn):
        abort(404)
    return send_from_directory(UPLOAD_DIR, fn)


@app.route("/export")
@admin_required
def export():
    buf = build_export_zip()
    return send_file(buf, as_attachment=True,
                     download_name=f"microbial_digital_library_{date.today().isoformat()}.zip",
                     mimetype="application/zip")


@app.route("/export/xlsx")
@admin_required
def export_xlsx():
    buf = build_export_xlsx()
    return send_file(buf, as_attachment=True,
                     download_name=f"microbial_digital_library_{date.today().isoformat()}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def _phone_url():
    """The address a phone on the same network should open. PUBLIC_BASE_URL
    wins; otherwise the address you're browsing at -- unless that's localhost,
    which a phone can't reach, so swap in this computer's LAN address."""
    configured = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
    if configured:
        return configured
    host = request.host
    name, _, port = host.partition(":") if not host.startswith("[") else (host, "", "")
    if name in ("localhost", "127.0.0.1", "0.0.0.0", "::1"):
        return f"{request.scheme}://{get_lan_ip()}" + (f":{port}" if port else "")
    return request.url_root.rstrip("/")


@app.route("/connect")
def connect():
    return render_template("connect.html", lan_url=_phone_url(), qr_available=segno is not None)


@app.route("/qr.png")
def qr_png():
    if segno is None:
        abort(501)
    buf = io.BytesIO()
    segno.make(_phone_url(), error="m").save(buf, kind="png", scale=8, border=2)
    buf.seek(0)
    return send_file(buf, mimetype="image/png")


@app.route("/manifest.json")
def manifest():
    data = json.loads((BASE / "static" / "manifest.json").read_text(encoding="utf8"))
    data["name"] = PRODUCT_NAME
    data["short_name"] = PRODUCT_NAME[:12]
    return Response(json.dumps(data), mimetype="application/manifest+json")


@app.route("/service-worker.js")
def service_worker():
    return send_from_directory(BASE / "static", "service-worker.js", mimetype="application/javascript")


def _usage_snapshot(conn, tid):
    """Facts measured from the lab's own catalog at the moment a response is
    sent, so the paper can quote real usage next to what people say."""
    one = lambda sql, *a: conn.execute(sql, a).fetchone()[0]
    vis = _vis("o")
    strains = one(f"SELECT COUNT(*) FROM organisms o WHERE o.tenant_id=? AND {vis}", tid)
    plates = one(f"SELECT COUNT(*) FROM plate_images x JOIN organisms o ON o.organism_id=x.organism_id "
                 f"WHERE x.tenant_id=? AND {vis}", tid)
    checks = one(f"""SELECT COUNT(*) FROM revival_log r JOIN organisms o ON o.organism_id=r.organism_id
                    WHERE o.tenant_id=? AND {vis}""", tid)
    located = one(f"""SELECT COUNT(*) FROM organisms o WHERE o.tenant_id=? AND {vis} AND (
                       COALESCE(o.storage_freezer,'')<>'' OR COALESCE(o.storage_rack,'')<>'' OR
                       COALESCE(o.storage_box,'')<>'' OR COALESCE(o.storage_position,'')<>'')""", tid)
    days = one(f"SELECT CAST(julianday('now') - julianday(MIN(o.created_at)) AS INTEGER) FROM organisms o "
               f"WHERE o.tenant_id=? AND {vis}", tid)
    return dict(app_version=APP_VERSION, strains_count=strains, plates_count=plates,
                revival_checks_count=checks, strains_with_location=located,
                days_in_use=days if days is not None else 0)


def _render_feedback_form(form=None):
    from werkzeug.datastructures import MultiDict
    return render_template("feedback.html", ease_choices=fs.EASE_CHOICES,
                           feature_choices=fs.FEATURE_CHOICES, sections=fs.SECTIONS,
                           form=form if form is not None else MultiDict())


@app.route("/feedback", methods=["GET", "POST"])
def feedback():
    if request.method == "POST":
        f = request.form
        rating = _parsed_int(f, "rating")
        ease = f.get("ease", "").strip()
        valid_ease = {k for k, _ in fs.EASE_CHOICES}
        if not rating or not (1 <= rating <= 5) or ease not in valid_ease:
            flash("Please pick an overall rating and how easy it was to use. Everything else is optional.")
            return _render_feedback_form(f)
        answers, errors = fs.parse_answers(f)
        email = f.get("contact_email", "").strip()
        if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            errors.append("Email address: please check it, or leave it empty.")
        most_used = f.get("most_used", "").strip()
        if most_used and most_used not in {k for k, _ in fs.FEATURE_CHOICES}:
            most_used = ""
        if errors:
            for e in errors[:6]:
                flash(e)
            flash("Nothing was saved yet. Your answers are still in the form: fix the points above and send it again.")
            return _render_feedback_form(f)
        conn = db()
        tid = tenant_id()
        snap = _usage_snapshot(conn, tid)
        conn.execute(
            """INSERT INTO feedback (tenant_id, rating, ease, most_used, improvement, name,
                                     answers, sus_score, consent_research, contact_email,
                                     app_version, strains_count, plates_count,
                                     revival_checks_count, strains_with_location, days_in_use)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (tid, rating, ease, most_used or None,
             f.get("improvement", "").strip()[:fs.MAX_TEXT] or None,
             f.get("name", "").strip()[:120] or None,
             fs.dumps(answers) if answers else None,
             fs.sus_score(answers),
             1 if f.get("consent_research") else 0,
             email[:200] or None,
             snap["app_version"], snap["strains_count"], snap["plates_count"],
             snap["revival_checks_count"], snap["strains_with_location"], snap["days_in_use"]))
        conn.commit()
        conn.close()
        flash("Thanks, your feedback was recorded.")
        return redirect(url_for("feedback"))
    return _render_feedback_form()


@app.route("/feedback/summary")
def feedback_summary():
    conn = db()
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM feedback WHERE tenant_id=? ORDER BY submitted_at DESC", (tenant_id(),)).fetchall()]
    conn.close()
    summary = fs.summarize(rows)
    ease_labels = dict(fs.EASE_CHOICES)
    feature_labels = dict(fs.FEATURE_CHOICES)
    count = len(rows)
    avg_rating = round(sum(r["rating"] for r in rows) / count, 1) if count else None
    ease_counts, feature_counts = {}, {}
    for r in rows:
        ease_counts[r["ease"]] = ease_counts.get(r["ease"], 0) + 1
        if r["most_used"]:
            feature_counts[r["most_used"]] = feature_counts.get(r["most_used"], 0) + 1
    ease_breakdown = [(ease_labels.get(k, k), v) for k, v in
                      sorted(ease_counts.items(), key=lambda kv: -kv[1])]
    feature_breakdown = [(feature_labels.get(k, k), v) for k, v in
                         sorted(feature_counts.items(), key=lambda kv: -kv[1])]
    comments = [r for r in rows if r["improvement"]]
    latest = rows[0] if rows else None
    return render_template("feedback_summary.html", rows=rows, count=count,
                           avg_rating=avg_rating, ease_breakdown=ease_breakdown,
                           feature_breakdown=feature_breakdown, comments=comments,
                           ease_labels=ease_labels, feature_labels=feature_labels,
                           s=summary, latest=latest, is_lab_admin=(current_user() or {"role": ""})["role"] == "admin")


@app.route("/feedback/export")
@admin_required
def feedback_export():
    """Anonymous results for a paper: responses.csv and data_dictionary.csv in one
    ZIP. Only responses whose author agreed to research use are included unless
    ?all=1 is given. Names and email addresses are never included."""
    include_all = request.args.get("all") == "1"
    conn = db()
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM feedback WHERE tenant_id=? ORDER BY submitted_at", (tenant_id(),)).fetchall()]
    conn.close()
    cols, data = fs.export_rows(rows, consent_only=not include_all)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        s = io.StringIO()
        w = csv.writer(s)
        w.writerow(cols)
        for r in data:
            w.writerow([_csv_safe(r.get(c, "")) if r.get(c) is not None else "" for c in cols])
        zf.writestr("responses.csv", "\ufeff" + s.getvalue())
        dcols, drows = fs.data_dictionary()
        s = io.StringIO()
        w = csv.writer(s)
        w.writerow(dcols)
        for r in drows:
            w.writerow([_csv_safe(x) for x in r])
        zf.writestr("data_dictionary.csv", "\ufeff" + s.getvalue())
    buf.seek(0)
    return send_file(buf, as_attachment=True,
                     download_name="evaluation_responses_%s.zip" % date.today().isoformat(),
                     mimetype="application/zip")


# --------------------------------------------------------------------------- #
# Routes -- About and Contact (public: readable without signing in)
# --------------------------------------------------------------------------- #
CONTACT_CATEGORIES = [
    ("question", "A question"),
    ("access", "Access request (activation code or join code)"),
    ("bug", "Something isn't working"),
    ("feature", "A feature request"),
    ("other", "Something else"),
]
CONTACT_MESSAGE_MAX = 4000


def _contact_details():
    """Who to contact, from the environment (set in .env), so the person running
    the install decides what is shown. Nothing is shown that isn't set."""
    def env(name):
        return os.environ.get(name, "").strip()
    d = {"name": env("CONTACT_NAME"), "org": env("CONTACT_ORG"), "email": env("CONTACT_EMAIL"),
         "phone": env("CONTACT_PHONE"), "website": env("CONTACT_WEBSITE"), "note": env("CONTACT_NOTE")}
    if d["website"] and not re.match(r"^https?://", d["website"], re.I):
        d["website"] = ""        # only ever link to http(s) addresses
    if d["email"] and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", d["email"]):
        d["email"] = ""
    d["any"] = any(d[k] for k in ("name", "org", "email", "phone", "website"))
    return d


@app.route("/about")
def about():
    return render_template("about.html", version=APP_VERSION, contact=_contact_details(),
                           ai_on=ai_available(),
                           activation_required=require_activation_code())


@app.route("/contact", methods=["GET", "POST"])
def contact():
    user = current_user()
    if request.method == "POST":
        if not app.config.get("TESTING") and _ip_rate_limited(f"contact:{_client_ip()}"):
            flash("Too many messages from this connection. Please wait a few minutes and try again.")
            return redirect(url_for("contact"))
        if request.form.get("website_url", "").strip():
            # Hidden field only automated form-fillers complete: pretend it worked.
            flash("Thanks, your message was sent.")
            return redirect(url_for("contact"))
        category = request.form.get("category", "question")
        if category not in {k for k, _ in CONTACT_CATEGORIES}:
            category = "other"
        name = request.form.get("name", "").strip()[:100] or None
        email = request.form.get("email", "").strip()[:200] or None
        message = request.form.get("message", "").strip()
        if len(message) < 5:
            flash("Please write a message (at least a few words).")
            return redirect(url_for("contact"))
        if len(message) > CONTACT_MESSAGE_MAX:
            flash(f"That message is too long. Please keep it under {CONTACT_MESSAGE_MAX} characters.")
            return redirect(url_for("contact"))
        if email and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            flash("That email address doesn't look right. Fix it, or leave it empty.")
            return redirect(url_for("contact"))
        conn = db()
        conn.execute(
            "INSERT INTO contact_messages (category, name, email, message, tenant_id, username) "
            "VALUES (?,?,?,?,?,?)",
            (category, name, email, message,
             user["tenant_id"] if user else None, user["username"] if user else None))
        conn.commit()
        conn.close()
        flash("Thanks, your message was sent to the platform administrator.")
        return redirect(url_for("contact"))
    return render_template("contact.html", contact=_contact_details(), categories=CONTACT_CATEGORIES,
                           version=APP_VERSION, max_len=CONTACT_MESSAGE_MAX,
                           prefill_name=(user["full_name"] or user["username"]) if user else "")


@app.route("/superadmin/messages/<int:message_id>/<action>", methods=["POST"])
@superadmin_required
def superadmin_message_action(message_id, action):
    if action not in ("read", "unread", "delete"):
        abort(404)
    conn = db()
    if action == "delete":
        conn.execute("DELETE FROM contact_messages WHERE message_id=?", (message_id,))
    else:
        conn.execute("UPDATE contact_messages SET is_read=? WHERE message_id=?",
                     (1 if action == "read" else 0, message_id))
    conn.commit()
    conn.close()
    return redirect(url_for("superadmin_home") + "#messages")


# --------------------------------------------------------------------------- #
# Routes -- optional AI-assisted features (only active with ANTHROPIC_API_KEY)
# --------------------------------------------------------------------------- #
def _ai_client():
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return None
    try:
        import anthropic
    except ImportError:
        return None
    return anthropic.Anthropic(api_key=key)


def _ai_text(client, prompt, max_tokens=500):
    msg = client.messages.create(
        model="claude-sonnet-5",
        max_tokens=max_tokens,
        messages=[{"role": "user", "content": prompt}],
    )
    return "".join(block.text for block in msg.content if getattr(block, "type", "") == "text").strip()


def _ai_chat(client, messages, system=None, max_tokens=700):
    """Like _ai_text but for a multi-turn conversation (list of
    {"role": "user"/"assistant", "content": "..."} dicts)."""
    kwargs = dict(model="claude-sonnet-5", max_tokens=max_tokens, messages=messages)
    if system:
        kwargs["system"] = system
    msg = client.messages.create(**kwargs)
    return "".join(block.text for block in msg.content if getattr(block, "type", "") == "text").strip()


def _catalog_snapshot(limit=300):
    """A compact, deterministic text summary of the caller's own lab's
    collection, used as grounding context for AI search/chat -- so answers
    are based on what's actually in that lab's catalog, not a guess, and
    never leak another lab's strains into the AI's context."""
    conn = db()
    rows = conn.execute("""
        SELECT o.organism_id, o.record_type, o.collection_id, o.full_name, o.genus, o.species, o.collection_type,
               o.viability_category, o.revival_interval_days, o.last_revival_date, o.growth_success, o.date_stored,
               o.added_by, o.notes, o.gram_stain,
               b.role, b.spoilage_risk,
               (SELECT COUNT(*) FROM plate_images i WHERE i.organism_id=o.organism_id) AS image_count,
               (SELECT COUNT(*) FROM models m WHERE m.organism_id=o.organism_id) AS model_count
        FROM organisms o
        LEFT JOIN brewing_relevance b ON b.organism_id = o.organism_id
        WHERE o.tenant_id = ? AND """ + _vis("o") + """
        ORDER BY o.collection_id LIMIT ?
    """, (tenant_id(), limit)).fetchall()
    labels = records.type_labels(conn, tenant_id())
    vals = records.values_for_many(conn, [r["organism_id"] for r in rows])
    conn.close()
    lines = []
    for r in rows:
        revival = org_revival_status(r)
        bits = [r["collection_id"], r["full_name"], f"kind={labels.get(r['record_type'], r['record_type'])}"]
        if r["record_type"] == "microbial_strain":
            bits += [f"collection={r['collection_type']}",
                     f"role={r['role'] or 'n/a'}", f"spoilage_risk={r['spoilage_risk'] or 'n/a'}",
                     f"gram_stain={r['gram_stain'] or 'not recorded'}", f"viability={r['viability_category']}"]
        fields = [f"{k}={v[:60]}" for k, v in vals.get(r["organism_id"], {}).items()
                  if v and not k.startswith("_") and k != "sequence"]
        bits += fields[:8]
        if r["viability_category"] == "periodic":
            bits.append(f"revival_status={revival['status']}"
                       + (f"(due {revival['due_date']})" if revival["due_date"] else ""))
        if r["image_count"] or r["model_count"]:
            bits.append(f"images={r['image_count']}, models={r['model_count']}")
        if r["added_by"]:
            bits.append(f"added_by={r['added_by']}")
        if r["notes"]:
            note = r["notes"].replace("\n", " ")
            bits.append(f"notes={note[:160]}")
        lines.append(" | ".join(bits))
    return "\n".join(lines) if lines else "(the catalog is currently empty)"


@app.route("/species/<cid>/ai-draft", methods=["POST"])
def ai_species_draft(cid):
    client = _ai_client()
    if client is None:
        flash("AI drafting is off. It needs an Anthropic API key of the lab's own, and using it sends the record text to a service outside the lab. Set ANTHROPIC_API_KEY to turn it on.")
        return redirect(url_for("species", cid=cid))
    data = get_organism(cid)
    if data is None:
        abort(404)
    org = data["org"]
    rtype = data["rtype"]
    known = "; ".join(f"{f['label']}: {data['values'][f['key']][:80]}" for f in rtype["fields"]
                      if data["values"].get(f["key"]) and f["kind"] != "sequence")
    prompt = (f"Write a concise (2-3 sentence) lab-notebook style description of "
              f"{org['full_name']}, a {records.in_sentence(rtype['label'])} in a research lab's collection"
              + (f" ({known})" if known else "") + ". "
              f"Plain, natural prose a scientist would actually write, with no bullet "
              f"points, no marketing tone, no filler phrases. Say what it is and what it is "
              f"usually used for; do not invent details that are not given.")
    try:
        draft = _ai_text(client, prompt)
    except Exception as exc:
        flash(f"AI drafting failed: {exc}")
        return redirect(url_for("species", cid=cid))
    conn = db()
    with _audit.track(conn, org["organism_id"], "ai", "Notes replaced by an AI draft."):
        conn.execute("UPDATE organisms SET notes=?, updated_at=datetime('now') WHERE organism_id=?",
                    (draft, org["organism_id"]))
    conn.commit()
    conn.close()
    flash("AI-drafted notes saved. Please read them over before relying on them.")
    return redirect(url_for("species", cid=cid))


@app.route("/species/<cid>/image/<int:image_id>/ai-qc", methods=["POST"])
def ai_qc_check(cid, image_id):
    client = _ai_client()
    if client is None:
        flash("AI QC checking is off. It needs an Anthropic API key of the lab's own, and using it sends the image to a service outside the lab. Set ANTHROPIC_API_KEY to turn it on.")
        return redirect(url_for("species", cid=cid))
    data = get_organism(cid)
    if data is None:
        abort(404)
    conn = db()
    img = conn.execute("SELECT * FROM plate_images WHERE image_id=? AND organism_id=?",
                       (image_id, data["org"]["organism_id"])).fetchone()
    if img is None:
        conn.close()
        abort(404)
    missing = [f for f in ("lighting", "angle", "resolution", "captured_by", "captured_date")
              if not img[f]]
    prompt = (f"A lab plate-image record is missing these capture-metadata fields: "
             f"{', '.join(missing) if missing else 'none'}. Classification-only task: "
             f"respond with a short, natural one-sentence QC note for the lab (not a "
             f"generic disclaimer) and a qc_status of either 'ok' or 'incomplete'. "
             f"Respond as JSON: {{\"qc_status\": \"...\", \"qc_notes\": \"...\"}}")
    try:
        raw = _ai_text(client, prompt, max_tokens=200)
        parsed = json.loads(raw[raw.find("{"):raw.rfind("}") + 1])
    except Exception as exc:
        conn.close()
        flash(f"AI QC check failed: {exc}")
        return redirect(url_for("species", cid=cid))
    conn.execute("""UPDATE plate_images SET
        qc_status=?, qc_notes=?, ai_analyzed_at=datetime('now') WHERE image_id=?""",
        (parsed.get("qc_status"), parsed.get("qc_notes"), image_id))
    conn.commit()
    conn.close()
    flash("AI QC check saved.")
    return redirect(url_for("species", cid=cid))


# --------------------------------------------------------------------------- #
# Routes -- AI-assisted search & navigation (also gated behind ANTHROPIC_API_KEY)
# --------------------------------------------------------------------------- #
@app.route("/ai-search", methods=["POST"])
def ai_search():
    """Natural-language search box on the catalog page. The AI's only job is
    to translate plain English into the catalog's existing, deterministic
    filter parameters (q / genus / role / type) -- it never writes a query
    against the database itself, and any value it proposes that doesn't match
    a real genus/role/type in this catalog is simply dropped, so a bad guess
    degrades to "no filter" rather than a wrong or unsafe one."""
    query = request.form.get("query", "").strip()
    if not query:
        return redirect(url_for("catalog"))

    client = _ai_client()
    if client is None:
        flash("AI search is off. It needs an Anthropic API key of the lab's own. The filters below search the catalogue without it, and without anything leaving the lab.")
        return redirect(url_for("catalog", q=query))

    conn = db()
    tid = tenant_id()
    genera = [r["genus"] for r in conn.execute(
        f"SELECT DISTINCT o.genus FROM organisms o WHERE o.tenant_id=? AND {_vis('o')} ORDER BY o.genus", (tid,))]
    roles = [r["role"] for r in conn.execute(
        f"SELECT DISTINCT b.role FROM brewing_relevance b JOIN organisms o ON o.organism_id=b.organism_id "
        f"WHERE b.tenant_id=? AND b.role IS NOT NULL AND {_vis('o')} ORDER BY b.role", (tid,))]
    kinds = records.type_labels(conn, tid)
    kinds_text = ", ".join(f"{k}: {v}" for k, v in kinds.items())
    conn.close()

    prompt = (
        f"A lab member typed this into the search box of a lab stock catalog: \"{query}\"\n\n"
        f"Available record kinds (key: label): {kinds_text}\n"
        f"Available genera in this catalog: {', '.join(genera) or 'none yet'}\n"
        f"Available brewing roles: {', '.join(roles) or 'none yet'}\n"
        f"Available collection types: {', '.join(COLLECTION_TYPE_CHOICES)}\n"
        f"Available Gram stain results: {', '.join(GRAM_CHOICES)}\n\n"
        f"Translate the request into filter values for this catalog's search. Only use "
        f"values from the lists above (or leave blank) for genus/role/type/gram, and don't "
        f"invent new ones. Put any remaining free-text search terms (species name, keyword, "
        f"strain name) in \"q\". Leave a field as an empty string if the request doesn't "
        f"specify it.\n\n"
        f"Use \"kind\" for the record kind key when the request names one (plasmids, primers, cell lines...).\n\n"
        f"Respond as JSON only: "
        f"{{\"q\": \"...\", \"kind\": \"...\", \"genus\": \"...\", \"role\": \"...\", \"type\": \"...\", \"gram\": \"...\"}}")
    try:
        raw = _ai_text(client, prompt, max_tokens=200)
        parsed = json.loads(raw[raw.find("{"):raw.rfind("}") + 1])
    except Exception as exc:
        flash(f"AI search couldn't parse that request ({exc}). Try the filters below instead.")
        return redirect(url_for("catalog", q=query))

    params = {}
    if parsed.get("q"):
        params["q"] = parsed["q"]
    if parsed.get("kind") in kinds:
        params["kind"] = parsed["kind"]
    if parsed.get("genus") in genera:
        params["genus"] = parsed["genus"]
    if parsed.get("role") in roles:
        params["role"] = parsed["role"]
    if parsed.get("type") in COLLECTION_TYPE_CHOICES:
        params["type"] = parsed["type"]
    if parsed.get("gram") in GRAM_CHOICES:
        params["gram"] = parsed["gram"]
    if not params:
        params["q"] = query  # fall back to a plain substring search of the raw query
    return redirect(url_for("catalog", **params))


@app.route("/ai-chat", methods=["GET", "POST"])
def ai_chat():
    """A small chat assistant that can answer open-ended questions about the
    whole collection (not just filter it), grounded in a deterministic
    snapshot of the actual catalog data -- it answers from what's really in
    the database, not from guessing. History is kept per-browser-session only
    (not saved to the database), so it's a helper, not a record."""
    client = _ai_client()
    history = session.get("ai_chat_history", [])

    if request.method == "POST":
        question = request.form.get("question", "").strip()
        if question and client is not None:
            system = (
                f"You are a helpful lab assistant for {PRODUCT_NAME}, a research lab's stock catalog: "
                "microbial strains, plant and insect lines, cell lines, plasmids, primers, extracts and "
                "samples. Answer plainly and naturally, "
                "like a colleague who knows the collection, with no bullet-point dumps unless "
                "the user asked for a list, no filler phrases. Base your answer only on the "
                "catalog snapshot given below; if it doesn't cover the question, say so "
                "plainly rather than guessing. The figures in the snapshot were typed in by "
                "lab members, so suggest checking the record itself before relying on exact numbers.\n\n"
                f"Current catalog snapshot:\n{_catalog_snapshot()}"
            )
            messages = history + [{"role": "user", "content": question}]
            try:
                answer = _ai_chat(client, messages, system=system)
            except Exception as exc:
                answer = f"Sorry, that request failed: {exc}"
            history = messages + [{"role": "assistant", "content": answer}]
            history = history[-12:]  # keep the last ~6 exchanges
            session["ai_chat_history"] = history
        elif question and client is None:
            flash("AI chat is off. It needs an Anthropic API key of the lab's own, and using it "
                  "sends catalogue text to a service outside the lab. Set ANTHROPIC_API_KEY to turn it on.")
        return redirect(url_for("ai_chat"))

    return render_template("chat.html", history=history, ai_enabled=client is not None)


@app.route("/ai-chat/clear", methods=["POST"])
def ai_chat_clear():
    session.pop("ai_chat_history", None)
    return redirect(url_for("ai_chat"))


def _print_startup_diagnostics():
    print(PRODUCT_NAME)
    cv_note = _cv_missing_reason()
    print("  Photo-driven 3D relief: "
         + ("OFF: " + cv_note if cv_note else "ON"))
    ai_on = os.environ.get("ANTHROPIC_API_KEY") is not None
    print("  AI-assisted features (drafting/search/chat): "
         + ("ON" if ai_on else "OFF (set ANTHROPIC_API_KEY to enable, see README)"))
    conn = db()
    n_users = conn.execute("SELECT COUNT(*) c FROM users WHERE is_active=1").fetchone()["c"]
    n_admins = conn.execute(
        "SELECT COUNT(*) c FROM users WHERE is_active=1 AND role='admin'").fetchone()["c"]
    n_tenants = conn.execute("SELECT COUNT(*) c FROM tenants WHERE is_active=1").fetchone()["c"]
    conn.close()
    print(f"  Accounts: login required, {n_tenants} active lab(s), {n_users} active user(s) "
         f"({n_admins} admin), each lab self-service sign-up at /signup")
    print("  QR codes (phone access, labels): " + ("ON" if segno is not None
          else "OFF (run: pip install segno)"))
    print(f"  Open http://localhost:5000, or http://{get_lan_ip()}:5000 from another device on this network")


import genomics as _genomics            # noqa: E402  (sequence records, environmental samples)
_genomics.init(sys.modules[__name__])
import signin as _signin                # noqa: E402  (two-step sign-in, institution sign-in)
_signin.init(sys.modules[__name__])
import password_reset as _pwreset       # noqa: E402  (forgot password, reset links)
_pwreset.init(sys.modules[__name__])
import audit as _audit                  # noqa: E402  (5.3: change history, edit conflicts)
_audit.init(sys.modules[__name__])
import recycle as _recycle              # noqa: E402  (5.3: recycle bin)
_recycle.init(sys.modules[__name__])
import storage as _storage              # noqa: E402  (5.3: defined freezers and boxes)
_storage.init(sys.modules[__name__])
import reminders as _reminders          # noqa: E402  (5.3: reminder emails)
_reminders.init(sys.modules[__name__])
import ops as _ops                      # noqa: E402  (5.3: backup status, /health)
_ops.init(sys.modules[__name__])
import stock as _stock                  # noqa: E402  (5.4: stock levels, aliquots, taking out)
_stock.init(sys.modules[__name__])
import attachments as _attachments      # noqa: E402  (5.4: files attached to records)
_attachments.init(sys.modules[__name__])
import scan as _scan                    # noqa: E402  (5.4: scan mode, box checks)
_scan.init(sys.modules[__name__])
import bulk as _bulk                    # noqa: E402  (5.4: bulk edit)
_bulk.init(sys.modules[__name__])
app.jinja_env.globals["recycle_days"] = _recycle.BIN_DAYS


def field_value(source, key):
    """A value from a record row, a submitted form or a plain dict, or ''."""
    if source is None:
        return ""
    try:
        if hasattr(source, "get") and not isinstance(source, sqlite3.Row):
            v = source.get(key)
        else:
            v = source[key] if key in source.keys() else None
    except (KeyError, IndexError):
        v = None
    return "" if v is None else v


app.jinja_env.globals["field_value"] = field_value

# --------------------------------------------------------------------------- #
# Public demo mode (BS_DEMO=1; see demo.py). Off by default.
# --------------------------------------------------------------------------- #
import demo as _demo                      # noqa: E402
app.jinja_env.globals.setdefault("demo_mode", False)
if _demo.enabled():
    _demo.install(sys.modules[__name__])


def start_up():
    """Prepare the database (and, in demo mode, rebuild the demo lab)."""
    if _demo.enabled():
        _demo.build(sys.modules[__name__])
    else:
        init_db_if_needed()


if __name__ == "__main__":
    start_up()
    _print_startup_diagnostics()
    app.run(host="0.0.0.0", port=5000, debug=False)
