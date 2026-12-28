"""Two-step sign-in (TOTP authenticator codes) and institution sign-in (OpenID Connect).

Two-step sign-in
    Anyone can turn it on from My account with an authenticator app (Microsoft
    Authenticator, Google Authenticator, FreeOTP, 1Password and the like). After
    the password, the app asks for the 6-digit code; ten one-time recovery codes
    cover a lost phone. A lab administrator can switch it off for someone in their
    lab, and reset_superadmin.py switches it off for the platform administrator.
    REQUIRE_TWO_FACTOR=admins (or =everyone) makes those accounts set it up before
    they can use the app. The secret is stored encrypted with a key derived from
    the app's session key, so the database file alone does not give it away.

Institution sign-in (single sign-on)
    Set OIDC_ISSUER, OIDC_CLIENT_ID and OIDC_CLIENT_SECRET and a "Sign in with your
    institution" button appears. It works with any OpenID Connect provider:
    Microsoft Entra ID, Google Workspace, Okta, Keycloak, and Shibboleth or
    SimpleSAMLphp through an OpenID Connect bridge. A person links their
    institution identity once, from My account, after signing in with their
    password; from then on either way works. The institution's own sign-in
    (including its multi-factor rules) replaces the authenticator code for that
    sign-in. The platform administrator cannot use it, so the password route
    always stays available as a way back in.
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import time
from urllib.parse import quote, urlencode

from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for

bp = Blueprint("signin", __name__)
core = None

PUBLIC = {"signin.second_factor", "signin.sso_start", "signin.sso_callback"}
PENDING_SECONDS = 300            # time allowed between the password and the code
SSO_STATE_SECONDS = 600


def init(app_module):
    global core
    core = app_module
    app_module.app.register_blueprint(bp)
    app_module.PUBLIC_ENDPOINTS.update(PUBLIC)
    g = app_module.app.jinja_env.globals
    g["sso_enabled"] = sso_enabled
    g["sso_button_label"] = lambda: os.environ.get("OIDC_BUTTON_LABEL", "").strip() or "Sign in with your institution"
    app_module.app.before_request(_require_second_factor_setup)


COLUMNS = {
    "totp_secret_enc": "TEXT",
    "totp_enabled": "INTEGER NOT NULL DEFAULT 0",
    "totp_last_step": "INTEGER",
    "recovery_codes": "TEXT",
    "sso_issuer": "TEXT",
    "sso_subject": "TEXT",
}


def ensure_schema(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
    for name, decl in COLUMNS.items():
        if name not in cols:
            conn.execute(f"ALTER TABLE users ADD COLUMN {name} {decl}")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_sso ON users(sso_issuer, sso_subject) "
                 "WHERE sso_subject IS NOT NULL")
    conn.commit()


# --------------------------------------------------------------------------- #
# TOTP (RFC 6238, SHA-1, 6 digits, 30 seconds: what every authenticator app uses)
# --------------------------------------------------------------------------- #
STEP = 30
DIGITS = 6


def new_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _key(secret_b32):
    pad = "=" * (-len(secret_b32) % 8)
    return base64.b32decode(secret_b32.upper() + pad)


def hotp(secret_b32, counter, digits=DIGITS):
    mac = hmac.new(_key(secret_b32), struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = mac[-1] & 0x0F
    value = struct.unpack(">I", mac[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % (10 ** digits)).zfill(digits)


def totp(secret_b32, at=None, digits=DIGITS):
    return hotp(secret_b32, int((time.time() if at is None else at) // STEP), digits)


def verify_totp(secret_b32, code, last_step=None, at=None):
    """The matching time step (one step either side allowed for clock drift),
    or None. A step at or before last_step is refused, so a code works once."""
    code = "".join(ch for ch in (code or "") if ch.isdigit())
    if len(code) != DIGITS:
        return None
    now = int((time.time() if at is None else at) // STEP)
    for step in (now - 1, now, now + 1):
        if last_step is not None and step <= last_step:
            continue
        if hmac.compare_digest(hotp(secret_b32, step), code):
            return step
    return None


def otpauth_uri(secret_b32, username):
    issuer = core.PRODUCT_NAME
    return "otpauth://totp/" + quote(f"{issuer}:{username}", safe="") + "?" + urlencode(
        dict(secret=secret_b32, issuer=issuer, algorithm="SHA1", digits=DIGITS, period=STEP))


def _fernet():
    from cryptography.fernet import Fernet
    key = core.app.secret_key
    key = key.encode() if isinstance(key, str) else key
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"benchstock-two-factor:" + key).digest()))


def encrypt_secret(secret_b32):
    return _fernet().encrypt(secret_b32.encode()).decode()


def decrypt_secret(token):
    try:
        return _fernet().decrypt(token.encode()).decode()
    except Exception:
        return None


RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def new_recovery_codes(n=10):
    codes = ["".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(10)) for _ in range(n)]
    shown = [f"{c[:5]}-{c[5:]}" for c in codes]
    stored = json.dumps([hashlib.sha256(c.encode()).hexdigest() for c in codes])
    return shown, stored


def use_recovery_code(stored_json, code):
    """(remaining json, True) if the code matches one not yet used."""
    clean = "".join(ch for ch in (code or "").upper() if ch.isalnum())
    if len(clean) != 10:
        return stored_json, False
    digest = hashlib.sha256(clean.encode()).hexdigest()
    hashes = json.loads(stored_json or "[]")
    for h in hashes:
        if hmac.compare_digest(h, digest):
            hashes.remove(h)
            return json.dumps(hashes), True
    return stored_json, False


def recovery_left(user):
    try:
        return len(json.loads(user["recovery_codes"] or "[]"))
    except ValueError:
        return 0


def two_factor_required_for(user):
    rule = os.environ.get("REQUIRE_TWO_FACTOR", "").strip().lower()
    if rule in ("everyone", "all", "1", "yes", "true"):
        return True
    if rule == "admins":
        return user["role"] in ("admin", "superadmin")
    return False


# --------------------------------------------------------------------------- #
# Sign-in, step two
# --------------------------------------------------------------------------- #
def needs_second_factor(user):
    return bool(user["totp_enabled"] and user["totp_secret_enc"])


def begin_second_factor(user, dest):
    """Called by the login route after a correct password."""
    session.clear()
    session["pending_2fa"] = user["user_id"]
    session["pending_2fa_at"] = int(time.time())
    if dest:
        session["login_next"] = dest
    return redirect(url_for("signin.second_factor"))


def _safe_next(dest):
    """Only a path on this site, and never one that signs out or back in."""
    if not dest or not dest.startswith("/") or dest.startswith("//") or "\\" in dest:
        return None
    if dest.split("?")[0].rstrip("/") in ("/logout", "/login", "/login/code", "/sso/callback", "/sso/start"):
        return None
    return dest


def finish_sign_in(conn, user, via_sso=False):
    core._register_successful_login(conn, user)
    dest = _safe_next(session.get("login_next"))
    session.clear()
    session["user_id"] = user["user_id"]
    session["stamp"] = user["session_stamp"] or ""
    if via_sso:
        session["via_sso"] = True
    if user["role"] == "superadmin":
        return redirect(url_for("superadmin_home"))
    return redirect(dest or url_for("home"))


@bp.route("/login/code", methods=["GET", "POST"])
def second_factor():
    uid = session.get("pending_2fa")
    started = session.get("pending_2fa_at", 0)
    if not uid or time.time() - started > PENDING_SECONDS:
        session.clear()
        flash("Please sign in again.")
        return redirect(url_for("login"))
    conn = core.db()
    user = conn.execute("SELECT * FROM users WHERE user_id=? AND is_active=1", (uid,)).fetchone()
    if user is None or not needs_second_factor(user):
        conn.close()
        session.clear()
        return redirect(url_for("login"))
    if request.method == "POST":
        if not core.app.config.get("TESTING") and core._ip_rate_limited(f"2fa:{core._client_ip()}"):
            conn.close()
            flash("Too many attempts from this connection. Wait a few minutes and try again.")
            return redirect(url_for("signin.second_factor"))
        if core._account_locked(user):
            conn.close()
            session.clear()
            flash("Too many failed attempts on this account. Try again in a few minutes.")
            return redirect(url_for("login"))
        code = request.form.get("code", "")
        secret = decrypt_secret(user["totp_secret_enc"])
        step = verify_totp(secret, code, user["totp_last_step"]) if secret else None
        if step is not None:
            conn.execute("UPDATE users SET totp_last_step=? WHERE user_id=?", (step, uid))
            conn.commit()
            resp = finish_sign_in(conn, user)
            conn.close()
            return resp
        remaining, ok = use_recovery_code(user["recovery_codes"], code)
        if ok:
            conn.execute("UPDATE users SET recovery_codes=? WHERE user_id=?", (remaining, uid))
            conn.commit()
            left = len(json.loads(remaining))
            resp = finish_sign_in(conn, user)
            conn.close()
            flash(f"Signed in with a recovery code. {left} left. Make new ones from My account if you are running low.")
            return resp
        locked = core._register_failed_login(conn, user)
        conn.close()
        if locked:
            session.clear()
            flash("Too many failed attempts on this account. Try again in a few minutes.")
            return redirect(url_for("login"))
        flash("That code isn't right. Use the current code from your authenticator app, or a recovery code.")
        return redirect(url_for("signin.second_factor"))
    conn.close()
    return render_template("login_code.html")


def _require_second_factor_setup():
    """With REQUIRE_TWO_FACTOR set, an account that needs it but has not set it up
    can only reach the set-up page (and sign out) until it does."""
    if request.endpoint in core.PUBLIC_ENDPOINTS or request.endpoint is None:
        return None
    if request.endpoint in ("signin.two_factor_setup", "logout", "static"):
        return None
    if session.get("via_sso"):
        return None
    user = core.current_user()
    if user is None or needs_second_factor(user) or not two_factor_required_for(user):
        return None
    flash("Your lab requires two-step sign-in. Set it up to continue.")
    return redirect(url_for("signin.two_factor_setup"))


# --------------------------------------------------------------------------- #
# Setting it up and switching it off
# --------------------------------------------------------------------------- #
def _qr_svg(text):
    try:
        import segno
    except ImportError:
        return None
    return segno.make(text, error="m").svg_inline(scale=4, dark="#172033")


@bp.route("/account/two-step", methods=["GET", "POST"])
def two_factor_setup():
    user = core.current_user()
    if user is None:
        abort(403)
    conn = core.db()
    if request.method == "POST":
        action = request.form.get("action")
        if action == "enable":
            secret = session.get("totp_setup_secret")
            step = verify_totp(secret, request.form.get("code", "")) if secret else None
            if step is None:
                conn.close()
                flash("That code doesn't match. Check that your phone's clock is right, then try the current code.")
                return redirect(url_for("signin.two_factor_setup"))
            shown, stored = new_recovery_codes()
            conn.execute("UPDATE users SET totp_secret_enc=?, totp_enabled=1, totp_last_step=?, recovery_codes=? "
                         "WHERE user_id=?", (encrypt_secret(secret), step, stored, user["user_id"]))
            conn.commit()
            conn.close()
            session.pop("totp_setup_secret", None)
            return render_template("two_step_codes.html", codes=shown, first_time=True)
        if action in ("disable", "new_codes"):
            if not core.check_password_hash(user["password_hash"], request.form.get("password", "")):
                conn.close()
                flash("Your password isn't right.")
                return redirect(url_for("signin.two_factor_setup"))
            if action == "disable":
                if two_factor_required_for(user):
                    conn.close()
                    flash("Your lab requires two-step sign-in, so it can't be switched off.")
                    return redirect(url_for("signin.two_factor_setup"))
                conn.execute("UPDATE users SET totp_secret_enc=NULL, totp_enabled=0, totp_last_step=NULL, "
                             "recovery_codes=NULL WHERE user_id=?", (user["user_id"],))
                conn.commit()
                conn.close()
                flash("Two-step sign-in is off.")
                return redirect(url_for("account"))
            shown, stored = new_recovery_codes()
            conn.execute("UPDATE users SET recovery_codes=? WHERE user_id=?", (stored, user["user_id"]))
            conn.commit()
            conn.close()
            return render_template("two_step_codes.html", codes=shown, first_time=False)
        conn.close()
        abort(400)
    conn.close()
    if needs_second_factor(user):
        return render_template("two_step.html", enabled=True, recovery_left=recovery_left(user),
                               required=two_factor_required_for(user))
    secret = session.get("totp_setup_secret") or new_secret()
    session["totp_setup_secret"] = secret
    uri = otpauth_uri(secret, user["username"])
    return render_template("two_step.html", enabled=False, secret=secret,
                           secret_grouped=" ".join(secret[i:i + 4] for i in range(0, len(secret), 4)),
                           uri=uri, qr=_qr_svg(uri), required=two_factor_required_for(user))


@bp.route("/admin/users/<int:user_id>/two-step-off", methods=["POST"])
def admin_two_factor_off(user_id):
    me = core.current_user()
    if me is None or me["role"] != "admin":
        abort(403)
    conn = core.db()
    n = conn.execute("UPDATE users SET totp_secret_enc=NULL, totp_enabled=0, totp_last_step=NULL, recovery_codes=NULL "
                     "WHERE user_id=? AND tenant_id=?", (user_id, me["tenant_id"])).rowcount
    conn.commit()
    conn.close()
    if not n:
        abort(404)
    flash("Two-step sign-in switched off for that account. They can set it up again from My account.")
    return redirect(url_for("admin_home"))


# --------------------------------------------------------------------------- #
# OpenID Connect
# --------------------------------------------------------------------------- #
ALLOWED_ALGS = ["RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512"]
_discovery_cache = {}


def sso_enabled():
    return all(os.environ.get(k, "").strip() for k in ("OIDC_ISSUER", "OIDC_CLIENT_ID", "OIDC_CLIENT_SECRET"))


def _http_get_json(url):
    import requests
    r = requests.get(url, timeout=10)
    r.raise_for_status()
    return r.json()


def _http_post_form(url, data, auth=None):
    import requests
    r = requests.post(url, data=data, auth=auth, timeout=10, headers={"Accept": "application/json"})
    if r.status_code >= 400:
        raise ValueError(f"token endpoint answered {r.status_code}")
    return r.json()


def discovery():
    issuer = os.environ["OIDC_ISSUER"].strip().rstrip("/")
    cached = _discovery_cache.get(issuer)
    if cached and time.time() - cached[0] < 3600:
        return cached[1]
    doc = _http_get_json(issuer + "/.well-known/openid-configuration")
    if doc.get("issuer", "").rstrip("/") != issuer:
        raise ValueError("the provider's discovery document names a different issuer")
    _discovery_cache[issuer] = (time.time(), doc)
    return doc


def _redirect_uri():
    base = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
    path = url_for("signin.sso_callback")
    return base + path if base else url_for("signin.sso_callback", _external=True)


def _b64url(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


@bp.route("/sso/start", methods=["GET", "POST"])
def sso_start():
    if not sso_enabled():
        abort(404)
    # Linking changes the account, so it must come from the app's own form (POST,
    # with the CSRF token); a plain link elsewhere can only start a sign-in.
    link = request.method == "POST" and request.form.get("link") == "1"
    if request.method == "GET" and request.args.get("link"):
        abort(405)
    user = core.current_user()
    if link and (user is None or user["role"] == "superadmin"):
        abort(403)
    try:
        doc = discovery()
    except Exception:
        flash("Institution sign-in is not available right now. Use your password, or try again later.")
        return redirect(url_for("account" if link else "login"))
    verifier = _b64url(secrets.token_bytes(32))
    state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    session["sso"] = dict(state=state, nonce=nonce, verifier=verifier, at=int(time.time()),
                          link_uid=user["user_id"] if link else None)
    params = dict(response_type="code", client_id=os.environ["OIDC_CLIENT_ID"].strip(),
                  redirect_uri=_redirect_uri(),
                  scope=os.environ.get("OIDC_SCOPES", "").strip() or "openid email profile",
                  state=state, nonce=nonce,
                  code_challenge=_b64url(hashlib.sha256(verifier.encode()).digest()),
                  code_challenge_method="S256")
    return redirect(doc["authorization_endpoint"] + "?" + urlencode(params))


def verify_id_token(token, nonce, doc):
    """Check the ID token's signature against the provider's published keys, and
    its issuer, audience, expiry and nonce. Returns the claims or raises."""
    import jwt
    header = jwt.get_unverified_header(token)
    if header.get("alg") not in ALLOWED_ALGS:
        raise ValueError("unsupported signature algorithm")
    jwks = _http_get_json(doc["jwks_uri"])
    keys = [k for k in jwks.get("keys", []) if not header.get("kid") or k.get("kid") == header.get("kid")]
    if not keys:
        raise ValueError("no matching signing key")
    key = jwt.PyJWK(keys[0]).key
    claims = jwt.decode(token, key=key, algorithms=[header["alg"]],
                        audience=os.environ["OIDC_CLIENT_ID"].strip(),
                        issuer=os.environ["OIDC_ISSUER"].strip().rstrip("/"),
                        leeway=60, options={"require": ["exp", "iat", "sub", "iss", "aud"]})
    if not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
        raise ValueError("nonce does not match")
    return claims


@bp.route("/sso/callback")
def sso_callback():
    if not sso_enabled():
        abort(404)
    pending = session.pop("sso", None)
    if (not pending or not hmac.compare_digest(request.args.get("state", ""), pending["state"])
            or time.time() - pending["at"] > SSO_STATE_SECONDS):
        flash("That sign-in link has expired or was not started here. Please try again.")
        return redirect(url_for("login"))
    if request.args.get("error"):
        flash("Institution sign-in was cancelled or refused.")
        return redirect(url_for("account" if pending["link_uid"] else "login"))
    try:
        doc = discovery()
        auth_mode = os.environ.get("OIDC_TOKEN_AUTH", "basic").strip().lower()
        data = dict(grant_type="authorization_code", code=request.args.get("code", ""),
                    redirect_uri=_redirect_uri(), code_verifier=pending["verifier"])
        auth = None
        if auth_mode == "post":
            data.update(client_id=os.environ["OIDC_CLIENT_ID"].strip(),
                        client_secret=os.environ["OIDC_CLIENT_SECRET"].strip())
        else:
            auth = (os.environ["OIDC_CLIENT_ID"].strip(), os.environ["OIDC_CLIENT_SECRET"].strip())
        tokens = _http_post_form(doc["token_endpoint"], data, auth=auth)
        claims = verify_id_token(tokens.get("id_token", ""), pending["nonce"], doc)
    except Exception as exc:
        core.app.logger.warning("Institution sign-in refused: %s", exc)
        flash("Institution sign-in could not be completed. Use your password, or ask your IT team.")
        return redirect(url_for("account" if pending["link_uid"] else "login"))
    iss, sub = claims["iss"].rstrip("/"), str(claims["sub"])
    conn = core.db()
    if pending["link_uid"]:
        me = core.current_user()
        if me is None or me["user_id"] != pending["link_uid"]:
            conn.close()
            abort(403)
        other = conn.execute("SELECT user_id FROM users WHERE sso_issuer=? AND sso_subject=?", (iss, sub)).fetchone()
        if other is not None and other["user_id"] != me["user_id"]:
            conn.close()
            flash("That institution identity is already linked to another account.")
            return redirect(url_for("account"))
        conn.execute("UPDATE users SET sso_issuer=?, sso_subject=? WHERE user_id=?", (iss, sub, me["user_id"]))
        conn.commit()
        conn.close()
        who = claims.get("email") or claims.get("preferred_username") or "your institution account"
        flash(f"Linked to {who}. You can now sign in with your institution.")
        return redirect(url_for("account"))
    user = conn.execute("SELECT * FROM users WHERE sso_issuer=? AND sso_subject=?", (iss, sub)).fetchone()
    if user is None:
        conn.close()
        flash("No account here is linked to that institution sign-in yet. Sign in with your password once and "
              "link it from My account, or ask your lab administrator for an account.")
        return redirect(url_for("login"))
    if not user["is_active"] or user["pending_approval"] or user["role"] == "superadmin":
        conn.close()
        flash("That account can't sign in right now. Ask your lab administrator.")
        return redirect(url_for("login"))
    if user["tenant_id"] is not None:
        tenant = conn.execute("SELECT is_active FROM tenants WHERE tenant_id=?", (user["tenant_id"],)).fetchone()
        if tenant is None or not tenant["is_active"]:
            conn.close()
            flash("This lab's account has been suspended. Contact the platform admin.")
            return redirect(url_for("login"))
    resp = finish_sign_in(conn, user, via_sso=True)
    conn.close()
    return resp


@bp.route("/account/sso/unlink", methods=["POST"])
def sso_unlink():
    user = core.current_user()
    if user is None:
        abort(403)
    conn = core.db()
    conn.execute("UPDATE users SET sso_issuer=NULL, sso_subject=NULL WHERE user_id=?", (user["user_id"],))
    conn.commit()
    conn.close()
    flash("Institution sign-in unlinked. Sign in with your password.")
    return redirect(url_for("account"))
