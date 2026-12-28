# Security

## Reporting a security problem

Please do not open a public issue for a security problem, because that would
show other people how to misuse it before a fix exists.

Instead, use the private route on the repository's page: open the **Security**
tab and choose **Report a vulnerability**. Please include:

- what you found and where in the app,
- the steps to reproduce it,
- the version number (shown on the About page), and
- whether any data was exposed.

You will get a reply as soon as the maintainer can, and a fix will be released
in a new version when one is needed. This is a free project run by one person,
so there is no guaranteed response time.

## Which versions get fixes

Only the latest release. Please upgrade before reporting.

## What BenchStock protects, and what it does not

BenchStock decides what each person sees. It is not a substitute for the
security of the server it runs on.

**Labs.** One installation can hold several labs. Each lab's records, photos,
models and accounts are kept apart from every other lab's, in every page,
search, export and file download. A new lab needs a one-time activation code
from the platform administrator, who can see lab names and totals but cannot
open any lab's records.

**Projects inside a lab.** Every record belongs to one project. A person sees a
record only if they own its project, have been given access to it, or are a
lab administrator. Access is given with the project's 8 character code and
the owner's approval, as viewer (read only) or editor. Records in projects a
person cannot open answer exactly like records that do not exist.

**Access codes.**
- A code on its own only creates a request: nothing is visible until the owner approves it.
- After 5 wrong codes in 15 minutes an account must wait before trying again,
  and each connection is limited as well. The lockout is stored in the
  database, so restarting the app does not reset it.
- Owners can replace a code or switch it off at any time. Archiving a project
  switches its code off and turns away anyone still waiting.

**Access history.** Every request, approval, refusal, removal, role change, code
change, hand-over and lockout is recorded with who did it, to whom and when.
Owners see their project's history; lab administrators see the whole lab's, on
the access report (Admin > Who can see what), which also lists every project,
its owner and its members, and downloads as a spreadsheet. The application
never edits or deletes these entries.

**Accounts and sign-in.** Passwords are stored as salted hashes, must be at
least 8 characters, may not equal the username and may not be a common
password. An account locks for 15 minutes after 6 wrong passwords. Each
connection is limited to 20 sign-in and 20 sign-up attempts per 5 minutes.
Every form carries a CSRF token. Session cookies are HttpOnly and SameSite=Lax,
and can be marked Secure behind HTTPS. Changing or resetting a password ends
every other session of that account.

**Forgotten passwords.** A person asks from the log-in page; the answer is the
same whether or not the account exists. The reset link is emailed when the
account has an address and SMTP is set up, or made by a lab administrator, who
never learns the new password. Links work once, are stored only as SHA-256
hashes, last 60 minutes (email) or 24 hours (administrator), and a new link
cancels older ones. Two-step sign-in stays on after a reset. Every link and
every password set by an administrator is listed on the Admin page.

**Two-step and institution sign-in.** Anyone can add an authenticator code to
their sign-in; administrators can be required to (`REQUIRE_TWO_FACTOR`). Codes
work once, wrong codes count toward the account lockout, and the secrets are
stored encrypted. Institution sign-in uses OpenID Connect with PKCE, and the
provider's ID tokens are checked for signature, issuer, audience, expiry and
nonce. Linking an institution identity needs a signed-in session and the form's
CSRF token.

**Content-Security-Policy.** Every page allows scripts only from the app's own
files or from inline blocks carrying that response's nonce, so injected script
cannot run.

**Data category.** Each record carries a data category (public, internal,
confidential or restricted). It is a label for people handling the data. It
does not change who can open the record, which is set by the project.

**What it does not protect against.**
- Whoever can read the server's disk can read every lab's data, because the
  database and files are not encrypted at rest. Use disk encryption if your
  policy requires it, and choose who runs the server with care.
- The optional AI features, when switched on, send a question and a text summary
  of the records the person can see to the AI provider.
- Inline style attributes are still allowed by the Content-Security-Policy
  (scripts are not).
- Institution sign-in relies on the identity provider's own security, and
  accounts and approvals are still managed inside BenchStock.
- No independent security review has been done. `docs/SECURITY_REVIEW_BRIEF.md`
  sets out what a reviewer should look at. Until one has been done, do not
  describe an installation as secure, or use it for regulated (GLP or GMP)
  records, on the strength of this project's own tests.

## Your responsibility as the person running an installation

Each installation is run by whoever installed it. The maintainer has no access
to your data and cannot see or recover it. You are responsible for backups,
passwords, who can reach the app, and for following the rules that apply to
your institution, including any data protection, ethics or material transfer
agreements that cover the records. See "Before you rely on it" in the README.

## No warranty

The software is provided as is, without warranty, under the MIT licence. The
author and contributors are not liable for lost data, unauthorised access or
leaks from any installation.
