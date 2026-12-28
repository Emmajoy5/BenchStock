# Brief for an independent security review of BenchStock 5.8.0

No independent review has been done yet. This brief is for whoever does one:
what BenchStock is, what it is meant to protect, what has already been tested
by the project itself, and where to look hardest. Please report findings
privately, as described in `SECURITY.md`.

## What it is

A self-hosted Flask web application (Python 3.10+, SQLite, Jinja2 templates)
for research laboratories. It holds records of several types (strains, plant
and insect lines, cell lines, plasmids, primers, extracts, samples, and types a
lab defines itself), links between records, DNA sequences with uploaded GenBank
or FASTA files, freezer positions, plate photographs, 3D models, and sequencing
records (accessions and file references, not the files). It runs on
the institution's own server behind an HTTPS reverse proxy, with one gunicorn
worker process.

## Who uses it and what must not happen

| Role | Can | Must never |
|---|---|---|
| Platform administrator | create labs (activation codes), suspend a lab, read Contact messages | open any lab's records |
| Lab administrator (PI, lab manager) | everything in their lab: every project, accounts, exports, access report | reach another lab's data |
| Project owner | manage their project's members, code, hand-over, archive | reach projects they are not in |
| Editor | add and change records in their projects | change records in archived projects or projects where they are viewers |
| Viewer | read records in their projects | change anything |
| Anyone else, signed in | their own projects only | learn anything about records in projects they are not in, beyond "this storage position is occupied" |
| Not signed in | the sign-in, sign-up, forgotten-password, About and Contact pages, and a reset page for a valid link | anything else, or learning whether an account exists |

The main promise: **a person sees a record only if they own its project, were
given access to it, or are an administrator of its lab.** Records they cannot
open must answer exactly like records that do not exist (404), in every page,
search, filter, export, label sheet, 3D model, photo and API route.

## Areas to probe first

1. **Project and lab scoping.** Every query is meant to carry the lab
   (`tenant_id`) and, for non-administrators, the project-membership filter
   (`_vis()` in `app.py`). Look for routes, joins, exports or file downloads
   that skip either. Newer places to check: record links (a link may point to
   a record in a project the person cannot open; the page must not show it),
   sequence search across records, the FASTA download, and the per-type
   export sheets. Collection IDs, sample ids and sequence ids in URLs are
   guessable on purpose; access must not depend on secrecy of ids.
2. **Access codes and joining.** 8-character project codes; 5 wrong codes per
   account per 15 minutes; per-IP limit; owner approval. Look for ways to join
   without approval, to enumerate codes, or to keep access after removal,
   hand-over or archiving.
3. **Sign-in.** Password hashing (Werkzeug), lockout after 6 failures, two-step
   sign-in (`signin.py`: TOTP with replay protection, recovery codes, secrets
   encrypted with a key derived from the session key), institution sign-in
   (OpenID Connect authorization code flow with PKCE, state, nonce, issuer,
   audience and expiry checks, algorithm allow-list). Look at session fixation,
   the step between password and code, account linking, and the "return to"
   address after sign-in.
4. **Password recovery** (`password_reset.py`). Single-use links stored as
   SHA-256 hashes, 60 minutes by email and 24 hours from an administrator; a new
   link cancels older ones; using one changes the password, clears the lockout
   and changes the account's session stamp, which ends every other session. Look
   at account enumeration through `/forgot` (the answer should not change),
   token guessing and reuse, the email link's address (built from
   `PUBLIC_BASE_URL`, never from the request's Host header), whether an
   administrator can make links outside their lab, and the platform
   administrator's route, which only works for an open request from a lab
   administrator.
5. **Cross-site request forgery.** One site-wide check on every POST
   (`_enforce_csrf`). Look for state-changing GET routes.
6. **Cross-site scripting.** Jinja2 autoescaping; a Content-Security-Policy that
   allows scripts only from the app's own files or inline blocks with a
   per-response nonce. Inline style attributes are still allowed. Look for
   `|safe`, `Markup`, and user text placed into attributes or scripts.
7. **File handling.** Plate photos and Gram stain images are uploaded, checked
   by content and served only when a database row refers to them. Spreadsheet
   imports (CSV, XLSX). GenBank and FASTA files (up to 2 MB) are parsed in
   `seqtools.py` and only their sequence and features are kept; the plasmid
   map is SVG built from those features with every label escaped, and placed
   in the page with `|safe`. Backup archives are restored with `restore.py`, which
   refuses links, absolute paths and `..`. `verify_sequence_files.py` reads the
   paths stored on sequence records, and with `--root` only inside that folder.
8. **Exports.** CSV and XLSX exports neutralise text that starts with `=`, `+`,
   `-` or `@`. The access report and MIxS sheet go through the same function.
9. **The optional AI features.** Off unless an API key is set. When on, a
   summary of the records the person can see is sent to the provider. Look for
   records outside the person's projects reaching the prompt.

## Already tested by the project

These are the project's own tests, not a substitute for a review:

- `test_app.py`: about 660 checks, including two labs and several projects with
  every route tried across the boundaries.
- `test_records.py`: record types, custom types, links, sequence upload,
  search and export, including other projects and other labs.
- `test_genomics.py`: sequencing records and samples, including other projects and
  other labs.
- `test_signin.py`: TOTP against the RFC 6238 vectors, replay, lockout, recovery
  codes; OpenID Connect against a simulated provider with wrong keys, audience,
  issuer, nonce, state, expiry and unsigned tokens.
- `test_password_reset.py`: forgotten passwords with and without email, the
  same answer for real and unknown accounts, single use, expiry, cancellation,
  sign-out everywhere, two-step sign-in kept, links across labs, the platform
  route and the server script.
- `test_backup_restore.py`: a full backup and restore, and archives with links,
  path traversal, extra files and damaged databases.
- `test_accessibility.py`: in a real browser, that the security policy blocks
  injected inline scripts and that nothing in the app is blocked.
- `load_test.py`: 50,000 records.

## Out of scope

- The server, operating system, reverse proxy and TLS set-up, which belong to
  the institution.
- Encryption at rest: the database and files are not encrypted by the app.
- The AI provider's handling of data, if the AI features are switched on.

## Setting up a test installation

```
python -m pip install -r requirements.txt
REQUIRE_ACTIVATION_CODE=0 ADMIN_PASSWORD=choose-one python app.py
```

Then create two labs from the sign-up page, two or three accounts in one lab,
and projects shared with some accounts and not others. `python load_test.py
--records 2000` shows how test data can be generated directly.
