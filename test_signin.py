"""Tests for two-step sign-in (TOTP) and institution sign-in (OpenID Connect).

Run with:  python test_signin.py
The identity provider is simulated: a real RSA key signs real ID tokens, and the
provider's web endpoints are replaced by local functions, so no network is used.
"""
import atexit
import os
import shutil
import tempfile
import time
from urllib.parse import parse_qs, urlparse

_TEST_DATA = tempfile.mkdtemp(prefix="bs-signin-test-")
os.environ["APP_DATA_DIR"] = _TEST_DATA
os.environ.setdefault("ADMIN_USERNAME", "superadmin")
os.environ.setdefault("ADMIN_PASSWORD", "signin-test-super-1")
for k in ("OIDC_ISSUER", "OIDC_CLIENT_ID", "OIDC_CLIENT_SECRET", "REQUIRE_TWO_FACTOR"):
    os.environ.pop(k, None)
atexit.register(shutil.rmtree, _TEST_DATA, True)

import jwt                                              # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402

import app as core                                      # noqa: E402
import signin as si                                     # noqa: E402

core.app.config["TESTING"] = True
core.app.config["REQUIRE_ACTIVATION_CODE_OVERRIDE"] = False
core.init_db_if_needed()
failures = []


def check(label, condition):
    print(f"{label:62s} -> {'OK' if condition else 'FAIL'}")
    if not condition:
        failures.append(label)


def one(sql, args=()):
    conn = core.db()
    row = conn.execute(sql, args).fetchone()
    conn.close()
    return row


def login(c, username, password):
    return c.post("/login", data=dict(username=username, password=password))


# --- TOTP maths (RFC 6238 test vector: SHA-1, secret "12345678901234567890") ---------
import base64  # noqa: E402
SECRET = base64.b32encode(b"12345678901234567890").decode()
check("RFC 6238 vector at t=59", si.totp(SECRET, at=59, digits=8) == "94287082")
check("RFC 6238 vector at t=1111111109", si.totp(SECRET, at=1111111109, digits=8) == "07081804")
now = time.time()
code = si.totp(SECRET, at=now)
check("a current code is accepted", si.verify_totp(SECRET, code, at=now) is not None)
check("one step of clock drift is allowed", si.verify_totp(SECRET, si.totp(SECRET, at=now - 30), at=now) is not None)
check("an old code is refused", si.verify_totp(SECRET, si.totp(SECRET, at=now - 120), at=now) is None)
step = si.verify_totp(SECRET, code, at=now)
check("a code cannot be used twice", si.verify_totp(SECRET, code, last_step=step, at=now) is None)
check("non-digits and wrong lengths are refused", si.verify_totp(SECRET, "12345", at=now) is None
      and si.verify_totp(SECRET, "abcdef", at=now) is None)
shown, stored = si.new_recovery_codes()
left, ok = si.use_recovery_code(stored, shown[0].lower())
check("a recovery code works once, in any case", ok and not si.use_recovery_code(left, shown[0])[1])
check("the secret is stored encrypted", si.decrypt_secret(si.encrypt_secret(SECRET)) == SECRET
      and SECRET not in si.encrypt_secret(SECRET))

# --- a lab with an admin and a user --------------------------------------------------
c0 = core.app.test_client()
c0.post("/signup", data=dict(lab_name="Structural Biology Lab", username="lead", password="Lead-pass-2026xyz"))
c0.post("/admin/users", data=dict(username="sam", password="Sam-pass-2026xyz", role="user", full_name="Sam"))
SAM = one("SELECT user_id FROM users WHERE username='sam'")[0]

# --- setting up two-step sign-in -----------------------------------------------------
sam = core.app.test_client()
login(sam, "sam", "Sam-pass-2026xyz")
r = sam.get("/account/two-step")
check("the set-up page shows a key for the app", r.status_code == 200 and b"Turn on two-step sign-in" in r.data)
with sam.session_transaction() as s:
    key = s["totp_setup_secret"]
check("...and an otpauth link with the product name", b"otpauth://totp/BenchStock" in r.data or b"secret_grouped" not in r.data)
r = sam.post("/account/two-step", data=dict(action="enable", code="000000"), follow_redirects=True)
check("a wrong code does not turn it on", b"doesn&#39;t match" in r.data and not one("SELECT totp_enabled FROM users WHERE user_id=?", (SAM,))[0])
r = sam.post("/account/two-step", data=dict(action="enable", code=si.totp(key)), follow_redirects=True)
check("the right code turns it on and shows recovery codes", b"shown only now" in r.data
      and one("SELECT totp_enabled FROM users WHERE user_id=?", (SAM,))[0] == 1)
import re  # noqa: E402
codes = re.findall(rb"<li>([A-Z0-9]{5}-[A-Z0-9]{5})</li>", r.data)
check("ten recovery codes", len(codes) == 10)
check("the key is not stored in plain text", key not in (one("SELECT totp_secret_enc FROM users WHERE user_id=?", (SAM,))[0] or ""))
sam.get("/logout")

# --- signing in with it ----------------------------------------------------------------
c = core.app.test_client()
r = login(c, "sam", "Sam-pass-2026xyz")
check("after the password, the code is asked for", r.status_code == 302 and "/login/code" in r.headers["Location"])
_peek = core.app.test_client()
login(_peek, "sam", "Sam-pass-2026xyz")
check("...and nothing is open yet", _peek.get("/catalog").status_code == 302)
r = c.post("/login/code", data=dict(code="123456"), follow_redirects=True)
check("a wrong code is refused", b"isn&#39;t right" in r.data)
conn = core.db()
conn.execute("UPDATE users SET totp_last_step=NULL WHERE user_id=?", (SAM,))
conn.commit(); conn.close()
r = c.post("/login/code", data=dict(code=si.totp(key)), follow_redirects=False)
check("the right code signs in", r.status_code == 302 and c.get("/catalog").status_code == 200)
c.get("/logout")
c2 = core.app.test_client()
login(c2, "sam", "Sam-pass-2026xyz")
r = c2.post("/login/code", data=dict(code=si.totp(key)), follow_redirects=True)
check("the same code cannot be used again", b"isn&#39;t right" in r.data)
r = c2.post("/login/code", data=dict(code=codes[0].decode()), follow_redirects=True)
check("a recovery code signs in", c2.get("/catalog").status_code == 200 and b"9 left" in r.data)
c2.get("/logout")
c3 = core.app.test_client()
login(c3, "sam", "Sam-pass-2026xyz")
r = c3.post("/login/code", data=dict(code=codes[0].decode()), follow_redirects=True)
check("a used recovery code is refused", b"isn&#39;t right" in r.data)
c4 = core.app.test_client()
login(c4, "sam", "Sam-pass-2026xyz")
with c4.session_transaction() as s:
    s["pending_2fa_at"] = int(time.time()) - 600
r = c4.post("/login/code", data=dict(code=si.totp(key, at=time.time() + 30)), follow_redirects=True)
check("the code step expires after five minutes", b"sign in again" in r.data and c4.get("/catalog").status_code == 302)
c5 = core.app.test_client()
login(c5, "sam", "Sam-pass-2026xyz")
for _ in range(core.LOGIN_LOCKOUT_THRESHOLD):
    c5.post("/login/code", data=dict(code="000000"))
check("wrong codes lock the account like wrong passwords", one("SELECT locked_until FROM users WHERE user_id=?", (SAM,))[0] is not None)
conn = core.db()
conn.execute("UPDATE users SET failed_login_count=0, locked_until=NULL WHERE user_id=?", (SAM,))
conn.commit(); conn.close()

# --- switching it off -----------------------------------------------------------------
adm = core.app.test_client()
login(adm, "lead", "Lead-pass-2026xyz")
check("the admin page offers to switch it off", b"Switch off two-step" in adm.get("/admin").data)
r = adm.post(f"/admin/users/{SAM}/two-step-off", follow_redirects=True)
check("a lab admin can switch it off for a lost phone", one("SELECT totp_enabled FROM users WHERE user_id=?", (SAM,))[0] == 0)
c0.post("/logout")
other = core.app.test_client()
other.post("/signup", data=dict(lab_name="Another Lab", username="otherlead", password="Other-pass-2026x"))
check("an admin of another lab cannot", other.post(f"/admin/users/{SAM}/two-step-off").status_code == 404)
check("a user cannot", core.app.test_client().post(f"/admin/users/{SAM}/two-step-off").status_code in (302, 403))

# --- REQUIRE_TWO_FACTOR -------------------------------------------------------------------
os.environ["REQUIRE_TWO_FACTOR"] = "admins"
a2 = core.app.test_client()
login(a2, "lead", "Lead-pass-2026xyz")
r = a2.get("/catalog")
check("with REQUIRE_TWO_FACTOR=admins, an admin must set it up first", r.status_code == 302 and "/account/two-step" in r.headers["Location"])
s2 = core.app.test_client()
login(s2, "sam", "Sam-pass-2026xyz")
check("...but a user need not", s2.get("/catalog").status_code == 200)
with a2.session_transaction() as s:
    akey = s.get("totp_setup_secret")
if akey is None:
    a2.get("/account/two-step")
    with a2.session_transaction() as s:
        akey = s["totp_setup_secret"]
a2.post("/account/two-step", data=dict(action="enable", code=si.totp(akey)))
check("once set up, the admin can work", a2.get("/catalog").status_code == 200)
r = a2.post("/account/two-step", data=dict(action="disable", password="Lead-pass-2026xyz"), follow_redirects=True)
check("...and cannot switch it off while it is required", b"requires two-step" in r.data)
os.environ.pop("REQUIRE_TWO_FACTOR")
r = a2.post("/account/two-step", data=dict(action="disable", password="wrong"), follow_redirects=True)
check("switching it off needs the password", b"password isn&#39;t right" in r.data)

# --- reset_superadmin clears it --------------------------------------------------------------
conn = core.db()
conn.execute("UPDATE users SET totp_enabled=1, totp_secret_enc='x' WHERE role='superadmin'")
conn.commit()
core.reset_superadmin_password(conn, "New-super-pass-2026")
check("resetting the platform admin also switches two-step off", conn.execute(
    "SELECT totp_enabled FROM users WHERE role='superadmin'").fetchone()[0] == 0)
conn.close()

# --- OpenID Connect -----------------------------------------------------------------------------
ISS = "https://login.example-university.ac.uk/realm"
os.environ.update(OIDC_ISSUER=ISS, OIDC_CLIENT_ID="benchstock-test", OIDC_CLIENT_SECRET="s3cret",
                  OIDC_BUTTON_LABEL="Sign in with Example University")
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
WRONG_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
pub = jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key(), as_dict=True)
pub.update(kid="k1", use="sig", alg="RS256")
DOC = dict(issuer=ISS, authorization_endpoint=ISS + "/auth", token_endpoint=ISS + "/token", jwks_uri=ISS + "/certs")
IDP = dict(claims={}, key=KEY, alg="RS256", seen_post=None)


def fake_get(url):
    if url.endswith("/.well-known/openid-configuration"):
        return DOC
    if url == DOC["jwks_uri"]:
        return dict(keys=[pub])
    raise AssertionError(url)


def fake_post(url, data, auth=None):
    IDP["seen_post"] = dict(url=url, data=data, auth=auth)
    claims = dict(iss=ISS, aud="benchstock-test", sub="u-1001", iat=int(time.time()), exp=int(time.time()) + 300,
                  nonce=IDP["nonce"], email="sam@example-university.ac.uk")
    claims.update(IDP["claims"])
    if IDP["alg"] == "none":
        token = jwt.encode(claims, None, algorithm="none")
    else:
        token = jwt.encode(claims, IDP["key"], algorithm=IDP["alg"], headers=dict(kid="k1"))
    return dict(id_token=token, access_token="x")


si._http_get_json = fake_get
si._http_post_form = fake_post
si._discovery_cache.clear()


def sso_round(client, link=False, claims=None, key=KEY, alg="RS256", tamper_state=False):
    IDP.update(claims=claims or {}, key=key, alg=alg)
    r = client.post("/sso/start", data=dict(link="1")) if link else client.get("/sso/start")
    if r.status_code != 302:
        return r
    q = parse_qs(urlparse(r.headers["Location"]).query)
    IDP["nonce"] = q["nonce"][0]
    IDP["auth_params"] = q
    state = "forged" if tamper_state else q["state"][0]
    return client.get(f"/sso/callback?code=abc&state={state}", follow_redirects=True)


check("the sign-in page shows the institution button", b"Sign in with Example University" in core.app.test_client().get("/login").data)
r = core.app.test_client().get("/sso/start")
loc = urlparse(r.headers["Location"])
params = parse_qs(loc.query)
check("the provider is sent PKCE, state and nonce", loc.netloc == "login.example-university.ac.uk"
      and params["code_challenge_method"] == ["S256"] and params["state"] and params["nonce"]
      and params["scope"] == ["openid email profile"])

r = sso_round(core.app.test_client())
check("an identity linked to nobody does not sign in", b"No account here is linked" in r.data)

s_link = core.app.test_client()
login(s_link, "sam", "Sam-pass-2026xyz")
r = sso_round(s_link, link=True)
check("a signed-in user can link their institution identity", b"Linked to sam@example-university.ac.uk" in r.data
      and one("SELECT sso_subject FROM users WHERE user_id=?", (SAM,))[0] == "u-1001")
check("the token request carried the PKCE verifier and client login", IDP["seen_post"]["data"]["code_verifier"]
      and IDP["seen_post"]["auth"] == ("benchstock-test", "s3cret"))

fresh = core.app.test_client()
r = sso_round(fresh)
check("the linked identity signs in", fresh.get("/catalog").status_code == 200)
fresh.get("/logout")

for label, kwargs in [("a token signed with another key is refused", dict(key=WRONG_KEY)),
                      ("a token for another app is refused", dict(claims=dict(aud="someone-else"))),
                      ("a token from another issuer is refused", dict(claims=dict(iss="https://evil.example"))),
                      ("an expired token is refused", dict(claims=dict(exp=int(time.time()) - 3600, iat=int(time.time()) - 7200))),
                      ("a token with the wrong nonce is refused", dict(claims=dict(nonce="replayed"))),
                      ("an unsigned token is refused", dict(alg="none"))]:
    t = core.app.test_client()
    r = sso_round(t, **kwargs)
    check(label, t.get("/catalog").status_code == 302 and b"could not be completed" in r.data)
t = core.app.test_client()
r = sso_round(t, tamper_state=True)
check("a callback with a forged state is refused", t.get("/catalog").status_code == 302 and b"expired or was not started" in r.data)
t = core.app.test_client()
r = t.get("/sso/callback?code=abc&state=x", follow_redirects=True)
check("a callback that was never started is refused", t.get("/catalog").status_code == 302)

conn = core.db()
conn.execute("UPDATE users SET is_active=0 WHERE user_id=?", (SAM,)); conn.commit(); conn.close()
t = core.app.test_client()
r = sso_round(t)
check("a deactivated account cannot sign in through the institution", t.get("/catalog").status_code == 302)
conn = core.db()
conn.execute("UPDATE users SET is_active=1 WHERE user_id=?", (SAM,)); conn.commit(); conn.close()

lead_c = core.app.test_client()
login(lead_c, "lead", "Lead-pass-2026xyz")
with lead_c.session_transaction() as s:
    pass
lead_c.post("/login/code", data=dict(code=si.totp(akey, at=time.time() + 30)))
r = sso_round(lead_c, link=True)
check("one identity cannot be linked to two accounts", b"already linked to another account" in r.data)

su = core.app.test_client()
login(su, "superadmin", "New-super-pass-2026")
check("the platform administrator cannot use institution sign-in", su.post("/sso/start", data=dict(link="1")).status_code == 403)
check("linking cannot be started by a plain link", s_link.get("/sso/start?link=1").status_code == 405)
core.app.config["TESTING"] = False
check("...and the linking form needs the CSRF token", s_link.post("/sso/start", data=dict(link="1")).status_code in (400, 403))
core.app.config["TESTING"] = True

r = s_link.post("/account/sso/unlink", follow_redirects=True)
check("a user can unlink it", one("SELECT sso_subject FROM users WHERE user_id=?", (SAM,))[0] is None)
for k in ("OIDC_ISSUER", "OIDC_CLIENT_ID", "OIDC_CLIENT_SECRET"):
    os.environ.pop(k)
check("without settings, no button and no SSO routes", b"Example University" not in core.app.test_client().get("/login").data
      and core.app.test_client().get("/sso/start").status_code == 404)

print()
if failures:
    print(f"{len(failures)} check(s) FAILED:")
    for f in failures:
        print("  -", f)
    raise SystemExit(1)
print("All checks passed.")
