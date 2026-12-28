"""Save the demo lab as a folder of plain files, for a host that serves files
and cannot run Python (GitHub Pages, say).

    python make_static_demo.py [output folder] [--with-stl]

What this is: the real application's own pages, with the real demo data, saved
as they came out. Somebody can click through every screen, open a strain, see
where it is stored, read its revival history, look at its plate photographs and
turn its 3D colony model. What they cannot do is change anything, because there
is no application running behind it: forms are turned off and marked as such.

What it is not: a drawing of the software. Nothing here was written by hand, so
nothing in it can be prettier than the real thing.

The live demo (BS_DEMO=1, see deploy/huggingface/README.md) is still the one
to use for actually trying it. This exists because it never sleeps, costs
nothing to host, and works from a project page that already exists.

The saved pages carry the date they were made: the home page opens by saying
what is due today. Regenerate it before pointing anyone at it, or it greets
them with a date from weeks ago.
"""
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

args = [a for a in sys.argv[1:] if not a.startswith("--")]
OUT = Path(args[0] if args else "static_demo").resolve()
_DATA = tempfile.mkdtemp(prefix="bs-static-demo-")
os.environ.update(APP_DATA_DIR=_DATA, BS_DEMO="1", BS_DEMO_RESET_HOURS="9999")

import app as core          # noqa: E402  (after APP_DATA_DIR is set)
import demo                 # noqa: E402

BANNER = """<div style="background:#1f3a5f;color:#fff;padding:9px 16px;font-size:14px;text-align:center;">
  A saved copy of a working installation, for looking around. Nothing here can be changed or saved.
  <a href="{src}" style="color:#cfe3ff;">Get the software</a> to run your own.
</div>"""

# Forms would post to nothing, so they are turned off rather than left to fail
# silently. A disabled control that explains itself beats one that does nothing.
FREEZE = """<script>
document.addEventListener('DOMContentLoaded', function () {
  document.querySelectorAll('form').forEach(function (f) {
    f.addEventListener('submit', function (e) { e.preventDefault(); });
    f.querySelectorAll('input,select,textarea,button').forEach(function (el) {
      el.disabled = true; el.title = 'This copy is for looking around; nothing can be saved.';
    });
  });
});
</script>"""

# Pages a saved copy has no business holding, or that cannot work without a
# server: anything that signs you in or out, anything that writes.
SKIP = {"/login", "/login/code", "/logout", "/signup", "/forgot", "/account",
        "/account/two-step", "/contact", "/superadmin", "/sso/start", "/sso/callback",
        "/service-worker.js", "/manifest.json", "/qr.png", "/health",
        "/export", "/export/xlsx", "/feedback/export", "/env-samples/mixs.csv",
        "/admin/import/template.csv", "/ai-chat"}


def local_name(path):
    """The file a URL becomes. '/catalog' -> 'catalog.html', '/' -> 'index.html'."""
    path = unquote(urlsplit(path).path)
    if path in ("", "/"):
        return "index.html"
    p = path.lstrip("/")
    if p.endswith("/"):
        p += "index"
    return p if Path(p).suffix else p + ".html"


def rewrite(html, from_path, saved):
    """Point every link at the file it became, relative to the page it is on."""
    here = Path(local_name(from_path)).parent

    def fix(m):
        attr, url = m.group(1), m.group(2)
        if url.startswith(("http://", "https://", "#", "mailto:", "data:", "//")):
            return m.group(0)
        split = urlsplit(url)
        target = split.path or from_path
        if not target.startswith("/"):
            return m.group(0)
        name = local_name(target)
        if name not in saved:
            return f'{attr}="#" data-gone="{target}"'
        rel = os.path.relpath(name, here) if str(here) != "." else name
        return f'{attr}="{rel}{("#" + split.fragment) if split.fragment else ""}"'

    return re.sub(r'(href|src|action)="([^"]*)"', fix, html)


def blank_csrf(html):
    """Empty the hidden form tokens. They belong to the throwaway database this
    copy was made from, which no longer exists, and the forms are turned off in
    any case. Left in, they also make every rebuild look like a change to every
    page that holds a form."""
    return re.sub(r'(name="csrf_token" value=")[^"]*"', r'\1"', html)


def mute_dead_links(html):
    """A link to a page this copy does not hold is turned into plain grey text.
    A link that goes nowhere when clicked is worse than no link at all."""
    return re.sub(
        r'<a [^>]*href="#" data-gone="[^"]*"[^>]*>(.*?)</a>',
        r'<span style="color:#9aa3ad;" title="Not in this saved copy">\1</span>',
        html, flags=re.S)


def main():
    demo.build(core)
    core.app.config["TESTING"] = True
    c = core.app.test_client()
    c.post("/login", data=dict(username=demo.DEMO_USERNAME, password=demo.DEMO_PASSWORD))
    # Sign in first, then turn the demo dressing off for the crawl: its banner
    # promises a reset that cannot happen here, and its "try this first" card
    # asks for a Gram stain to be logged, which a saved copy cannot accept.
    core.app.jinja_env.globals["demo_mode"] = False

    conn = core.db()
    tid = conn.execute("SELECT tenant_id FROM tenants").fetchone()[0]
    cids = [r[0] for r in conn.execute("SELECT collection_id FROM organisms WHERE tenant_id=?", (tid,))]
    conn.close()

    paths = ["/", "/catalog", "/storage", "/storage/report", "/stock", "/revivals", "/projects",
             "/labels", "/labels/print", "/scan", "/scan/check", "/sequences", "/sequences/new",
             "/sequence-search", "/env-samples", "/env-samples/new", "/bulk", "/bin", "/about",
             "/connect", "/species/new", "/upload", "/feedback", "/feedback/summary",
             "/admin", "/admin/storage", "/admin/record-types", "/admin/reminders",
             "/admin/history", "/admin/access", "/admin/import"]
    paths += [f"/species/{cid}" for cid in cids]
    # A project page is where the plan, the assignments and the comments live, so a
    # saved copy that stops at the project list hides half of what a supervisor came
    # to look at.
    conn = core.db()
    paths += [f"/projects/{r[0]}" for r in conn.execute(
        "SELECT project_id FROM projects WHERE tenant_id=? ORDER BY project_id", (tid,))]
    conn.close()
    # A printed label's code points straight at the strain's own page, so there
    # is no separate address for a scan to mirror. Aliquots do have their own
    # pages, and taking one tube out of a record is the commonest thing anybody
    # does here, so the copy carries them.
    conn = core.db()
    paths += [f"/species/{r[0]}/aliquots/{r[1]}" for r in conn.execute(
        "SELECT o.collection_id, a.number FROM record_aliquots a "
        "JOIN organisms o ON o.organism_id = a.organism_id ORDER BY a.number")]
    conn.close()
    paths = [p for p in paths if p not in SKIP]

    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)

    pages, assets = {}, set()
    for path in paths:
        r = c.get(path, follow_redirects=True)
        if r.status_code != 200 or b"<html" not in r.data[:4000].lower():
            print(f"  skipped {path} ({r.status_code})")
            continue
        pages[local_name(path)] = (path, r.get_data(as_text=True))
        for m in re.finditer(r'(?:href|src)="(/(?:static|uploads|models)/[^"]+)"', r.get_data(as_text=True)):
            assets.add(unquote(urlsplit(m.group(1)).path))

    # The 3D viewer reads the .glb; the .stl beside it is only there to be
    # downloaded, and the two together are most of the weight. A saved copy is
    # for looking around, so the .stl files are left out unless asked for, and
    # their download links go grey like any other page this copy does not hold.
    if "--with-stl" not in sys.argv:
        assets = {a for a in assets if not a.endswith(".stl")}

    saved = set(pages) | {local_name(a) for a in assets}
    src = os.environ.get("BS_SOURCE_URL", "https://github.com/Emmajoy5/BenchStock")
    for name, (path, html) in pages.items():
        html = rewrite(html, path, saved)
        html = mute_dead_links(blank_csrf(html))
        html = html.replace("<body>", "<body>" + BANNER.format(src=src), 1)
        html = html.replace("</body>", FREEZE + "</body>", 1)
        out = OUT / name
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(html, encoding="utf-8")

    for a in sorted(assets):
        r = c.get(a)
        if r.status_code != 200:
            print(f"  missing asset {a} ({r.status_code})")
            continue
        out = OUT / local_name(a)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(r.data)

    print(f"{len(pages)} pages and {len(assets)} files written to {OUT}")
    shutil.rmtree(_DATA, ignore_errors=True)


if __name__ == "__main__":
    main()
