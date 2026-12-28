"""Basic accessibility and security-policy checks in a real browser.

    python test_accessibility.py            (needs: pip install playwright; playwright install chromium)

Starts BenchStock on a free port with a throwaway lab, opens every main page in
Chromium and checks, on each:
  - the page has a language, a title and one main heading, and heading levels
    do not skip (an h2 followed by an h4);
  - every form field has a label, every image has alternative text, every button
    and link has a name, and no id is used twice;
  - text meets WCAG 2.1 AA contrast (4.5:1, or 3:1 for large text);
  - keyboard focus is visible;
  - nothing scrolls sideways on a 390 px wide phone screen;
  - the Content-Security-Policy blocked nothing and no script failed.
It also checks that confirmation prompts, the source-type toggle and the 3D
viewer still work under the security policy.

These are automated basics, not a full accessibility audit: they cannot judge
whether labels make sense, how a screen reader announces a page, or keyboard
order through complex widgets.
"""
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
failures = []


def check(label, condition, detail=""):
    print(f"{label:62s} -> {'OK' if condition else 'FAIL'}")
    if not condition:
        failures.append(label)
        if detail:
            print("     " + str(detail)[:1500].replace("\n", "\n     "))


SEED = r'''
import io, os, sys
sys.path.insert(0, os.getcwd())
import app as core
from PIL import Image
core.app.config["TESTING"] = True
core.app.config["REQUIRE_ACTIVATION_CODE_OVERRIDE"] = False
core.init_db_if_needed()
c = core.app.test_client()
c.post("/signup", data=dict(lab_name="Accessibility Lab", username="pi", password="Pi-pass-2026xyz", full_name="Dr Lee", include_examples="on"))
c.post("/admin/users", data=dict(username="stu", password="Stu-pass-2026xyz", role="user", full_name="Stu"))
c.post("/projects/new", data=dict(name="Soil isolates", category="Field work"))
conn = core.db(); pid = conn.execute("SELECT project_id FROM projects WHERE name='Soil isolates'").fetchone()[0]; conn.close()
c.post("/species/new", data=dict(record_type="environmental_sample", name="SOIL-01", project_id=str(pid),
       storage_freezer="Freezer 1", storage_box="Box S", v_env_package="soil", v_collection_date="2026-05-01",
       v_geo_loc_name="United Kingdom:England, Oxford", v_lat_lon="51.75 -1.25",
       v_env_broad_scale="cropland biome [ENVO:01000245]", v_env_local_scale="agricultural field [ENVO:00000114]",
       v_env_medium="bulk soil [ENVO:00005802]", v_depth="0.1 m", v_elev="60 m"))
conn = core.db(); sid = conn.execute("SELECT collection_id FROM organisms WHERE full_name='SOIL-01'").fetchone()[0]; conn.close()
c.post("/species/new", data=dict(genus="Bacillus", species="subtilis", project_id=str(pid), storage_freezer="Freezer 1",
       storage_box="Box 2", storage_position="A1", link_relation="isolated_from", link_to=sid, data_category="internal"))
c.post("/species/new", data=dict(record_type="plasmid", name="pMAP-1", project_id=str(pid), storage_freezer="Freezer 1",
       storage_box="Box P", v_backbone="pUC19", v_insert="GFP", v_resistance="Ampicillin",
       v_sequence=("GAATTC" + "ACGTTGCAAC" * 300 + "GGATCC" + "TTGACCAGTA" * 100)))
conn = core.db(); cid = conn.execute("SELECT collection_id FROM organisms WHERE genus='Bacillus' AND project_id=?", (pid,)).fetchone()[0]; conn.close()
img = io.BytesIO(); Image.new("RGB", (80, 80), (225, 215, 170)).save(img, "PNG"); img.seek(0)
c.post(f"/species/{cid}/upload", data=dict(image=(img, "plate.png"), media="LB agar"), content_type="multipart/form-data")
c.post(f"/species/{cid}/generate")
c.post("/sequences/new", data=dict(title="Draft genome", project_id=str(pid), seq_type="genome", collection_id=cid,
       bioproject="PRJNA123456", sra_runs="SRR1234567", genome_organism="Bacillus subtilis", genome_taxid="1423",
       genome_length="4215606", genome_gc="43.5", genome_level="Complete Genome"))
conn = core.db(); qid = conn.execute("SELECT seq_id FROM sequence_records").fetchone()[0]
tid = conn.execute("SELECT tenant_id FROM sequence_records").fetchone()[0]
conn.execute("INSERT INTO ncbi_checks (tenant_id, seq_id, kind, accession, found, title, organism, checked_at) "
             "VALUES (?,?,?,?,1,?,?,?)", (tid, qid, "bioproject", "PRJNA123456", "Soil isolates", "Bacillus subtilis", "2026-11-22 10:00"))
conn.execute("INSERT INTO ncbi_checks (tenant_id, seq_id, kind, accession, found, warnings, checked_at) "
             "VALUES (?,?,?,?,0,NULL,?)", (tid, qid, "sra_run", "SRR1234567", "2026-11-22 10:00"))
conn.commit(); conn.close()
c.post(f"/sequences/{qid}/files", data=dict(kind="raw_reads", path="/data/run1/r1.fastq.gz", checksum_type="sha256", checksum="a"*64))
c.post("/species/new", data=dict(record_type="plasmid", name="pDEL-1", project_id=str(pid), storage_freezer="Freezer 1",
       storage_box="Box P"))
conn = core.db(); did = conn.execute("SELECT collection_id FROM organisms WHERE full_name='pDEL-1'").fetchone()[0]; conn.close()
c.post(f"/species/{did}/delete", data=dict(reason="entered by mistake"))
c.post("/admin/storage/freezers", data=dict(name="Freezer 1", kind="-80 °C freezer", temperature="-80"))
conn = core.db(); fid = conn.execute("SELECT freezer_id FROM storage_freezers").fetchone()[0]; conn.close()
c.post("/admin/storage/boxes", data=dict(freezer_id=str(fid), name="Box P", rows="9", cols="9"))
c.post(f"/species/{cid}/stock", data=dict(action="settings", amount="6", unit="vials", low="2"))
conn = core.db(); bxid = conn.execute("SELECT box_id FROM storage_boxes").fetchone()[0]; conn.close()
c.post(f"/species/{cid}/aliquots", data=dict(count="3", amount="50", storage_box_id=str(bxid), positions="B1"))
c.post(f"/species/{cid}/aliquots/2", data=dict(action="out", note="PCR"))
c.post(f"/species/{sid}/checkout", data=dict(action="out", note="Plating", due="2026-12-01"))
pdf = io.BytesIO(b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n")
c.post(f"/species/{cid}/files", data=dict(file=(pdf, "protocol.pdf"), kind="Protocol", title="Growth protocol"),
       content_type="multipart/form-data")
r = c.post("/scan/check", data=dict(place="Freezer 1||Box 2"))
conn = core.db(); bid = conn.execute("SELECT check_id FROM box_checks").fetchone(); conn.close()
print("BOXCHECK", bid[0] if bid else 0)
print(f"{pid} {sid} {cid} {qid}")
'''

PAGE_CHECKS = r'''() => {
  const out = {problems: []};
  const P = (kind, el, msg) => out.problems.push(kind + ": " + msg + (el ? "  <" + el.tagName.toLowerCase() +
      (el.id ? "#" + el.id : "") + (el.getAttribute && el.getAttribute("name") ? " name=" + el.getAttribute("name") : "") + ">" : ""));
  const visible = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
      return r.width > 0 && r.height > 0 && s.visibility !== "hidden" && s.display !== "none"; };
  if (!document.documentElement.lang) P("lang", null, "no lang on <html>");
  if (!document.title.trim()) P("title", null, "empty <title>");
  const h1 = document.querySelectorAll("h1"); if (h1.length !== 1) P("h1", null, h1.length + " h1 headings");
  let last = 0;
  document.querySelectorAll("h1,h2,h3,h4,h5,h6").forEach(h => { const n = +h.tagName[1];
      if (last && n > last + 1) P("headings", h, "h" + last + " followed by h" + n); last = n; });
  const name = el => (el.getAttribute("aria-label") || "").trim() ||
      (el.getAttribute("aria-labelledby") ? el.getAttribute("aria-labelledby").split(" ").map(i => (document.getElementById(i)||{}).textContent||"").join(" ").trim() : "") ||
      (el.labels && Array.from(el.labels).map(l => l.textContent).join(" ").trim()) || (el.getAttribute("title") || "").trim();
  document.querySelectorAll("input,select,textarea").forEach(el => {
      const t = (el.getAttribute("type") || "").toLowerCase();
      if (["hidden","submit","button","reset","image"].includes(t)) return;
      if (!name(el)) P("label", el, "form field without a label"); });
  document.querySelectorAll("img").forEach(el => { if (!el.hasAttribute("alt")) P("alt", el, "image without alt"); });
  document.querySelectorAll("button, a[href]").forEach(el => {
      if (!visible(el)) return;
      const txt = (el.textContent || "").trim() || (el.getAttribute("aria-label") || "").trim() || (el.getAttribute("title") || "").trim() ||
          Array.from(el.querySelectorAll("img[alt]")).map(i => i.alt).join("").trim();
      if (!txt) P("name", el, "button or link without a name"); });
  const ids = {}; document.querySelectorAll("[id]").forEach(el => { ids[el.id] = (ids[el.id] || 0) + 1; });
  Object.keys(ids).forEach(i => { if (ids[i] > 1) P("id", null, "id used " + ids[i] + " times: " + i); });
  // contrast
  const rgb = s => { const m = s.match(/rgba?\(([^)]+)\)/); if (!m) return null; const p = m[1].split(",").map(x => parseFloat(x)); return {r:p[0],g:p[1],b:p[2],a:p.length>3?p[3]:1}; };
  const lum = c => { const f = v => { v /= 255; return v <= 0.03928 ? v/12.92 : Math.pow((v+0.055)/1.055, 2.4); }; return 0.2126*f(c.r)+0.7152*f(c.g)+0.0722*f(c.b); };
  const bgOf = el => { let e = el; while (e) { const c = rgb(getComputedStyle(e).backgroundColor); if (c && c.a > 0.5) return c; e = e.parentElement; } return {r:255,g:255,b:255,a:1}; };
  const seen = new Set();
  document.querySelectorAll("body *").forEach(el => {
      if (!visible(el) || ["SCRIPT","STYLE","SVG","PATH","MODEL-VIEWER","OPTION"].includes(el.tagName.toUpperCase())) return;
      const own = Array.from(el.childNodes).filter(n => n.nodeType === 3 && n.textContent.trim()).length;
      if (!own) return;
      const s = getComputedStyle(el); const fg = rgb(s.color); if (!fg) return;
      const bg = bgOf(el); const op = parseFloat(s.opacity);
      const blend = (a, b, t) => ({r: a.r*t + b.r*(1-t), g: a.g*t + b.g*(1-t), b: a.b*t + b.b*(1-t)});
      let f = fg.a < 1 ? blend(fg, bg, fg.a) : fg;
      let e = el, o = 1; while (e) { o *= parseFloat(getComputedStyle(e).opacity); e = e.parentElement; }
      if (o < 1) f = blend(f, bg, o);
      const L1 = lum(f), L2 = lum(bg); const ratio = (Math.max(L1,L2)+0.05)/(Math.min(L1,L2)+0.05);
      const size = parseFloat(s.fontSize); const bold = parseInt(s.fontWeight) >= 700;
      const need = (size >= 24 || (bold && size >= 18.66)) ? 3 : 4.5;
      if (ratio < need) { const key = s.color + "|" + getComputedStyle(el).backgroundColor + "|" + el.className;
          if (!seen.has(key)) { seen.add(key); P("contrast", el, ratio.toFixed(2) + ":1 (needs " + need + ") '" + el.textContent.trim().slice(0, 40) + "'"); } }
  });
  out.scrollWidth = document.documentElement.scrollWidth;
  return out;
}'''


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        sys.exit("Install Playwright first: pip install playwright && python -m playwright install chromium")
    data = tempfile.mkdtemp(prefix="bs-a11y-")
    env = dict(os.environ, APP_DATA_DIR=data, ADMIN_USERNAME="superadmin", ADMIN_PASSWORD="a11y-super-pass-2026",
               REQUIRE_ACTIVATION_CODE="0")
    for k in ("OIDC_ISSUER", "REQUIRE_TWO_FACTOR"):
        env.pop(k, None)
    seeded = subprocess.run([sys.executable, "-c", SEED], env=env, cwd=str(HERE), capture_output=True, text=True, timeout=300)
    if seeded.returncode != 0:
        print(seeded.stdout, seeded.stderr)
        sys.exit("Could not set up the test lab.")
    pid, sid, cid, qid = seeded.stdout.split()[-4:]
    global boxcheck
    boxcheck = seeded.stdout.split("BOXCHECK ")[1].split()[0]
    port = free_port()
    server = subprocess.Popen([sys.executable, "-c",
                               f"import app; app.init_db_if_needed(); app.app.run(host='127.0.0.1', port={port})"],
                              env=env, cwd=str(HERE), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(60):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
                break
            except OSError:
                time.sleep(0.25)
        run_checks(sync_playwright, base, pid, sid, cid, qid)
    finally:
        server.terminate()
        server.wait(timeout=10)
    print()
    if failures:
        print(f"{len(failures)} check(s) FAILED:")
        for f in failures:
            print("  -", f)
        sys.exit(1)
    print("All checks passed.")


def run_checks(sync_playwright, base, pid, sid, cid, qid):
    anon_pages = ["/login", "/signup", "/about", "/forgot", "/reset/expired-or-unknown-link"]
    pages = ["/", "/catalog", f"/species/{cid}", "/species/new", f"/species/{cid}/edit", "/storage", "/labels",
             "/projects", f"/projects/{pid}", "/sequences", f"/sequences/{qid}", "/sequences/new",
             f"/species/{sid}", "/species/new?type=environmental_sample", f"/species/{sid}/edit",
             "/species/new?type=microbial_strain", "/species/new?type=plasmid", "/species/BS-PLS-0001",
             "/catalog?kind=cat:samples", "/sequence-search?q=ACGTTGCAACACGTTGCAAC&mismatches=1",
             "/admin/record-types", "/admin/import", "/account",
             "/account/two-step", "/admin", "/admin/access", "/upload", "/contact", "/revivals", "/connect", "/feedback",
             f"/species/{cid}/history", "/admin/history", "/bin", "/admin/storage", "/admin/reminders",
             f"/sequences/{qid}/history", "/scan", "/scan?mode=out", f"/scan?code={cid}&mode=in", "/scan/check",
             f"/scan/check/{boxcheck}", "/stock", "/storage/report?freezer=Freezer%201",
             f"/bulk?cid={cid}&cid={sid}", "/labels?aliquots=1"]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-gl=swiftshader", "--enable-unsafe-swiftshader"])
        for width in (1280, 390):
            ctx = browser.new_context(viewport=dict(width=width, height=900))
            page = ctx.new_page()
            events = []
            page.on("console", lambda m: events.append(f"console {m.type}: {m.text}") if m.type in ("error",) else None)
            page.on("pageerror", lambda e: events.append(f"script error: {e}"))
            page.add_init_script("document.addEventListener('securitypolicyviolation', e => console.error("
                                 "'CSP blocked ' + e.violatedDirective + ' ' + (e.blockedURI || 'inline')))")
            for url in anon_pages:
                events.clear()
                page.goto(base + url)
                if url.startswith("/reset/"):   # a dead reset link answers 410 Gone on purpose
                    events[:] = [e for e in events if "status of 410" not in e]
                report(page, url, width, events)
            page.goto(base + "/login")
            page.fill("#username", "pi")
            page.fill("#password", "Pi-pass-2026xyz")
            page.click("button[type=submit]")
            for url in pages:
                events.clear()
                page.goto(base + url)
                if url == f"/species/{cid}":
                    page.wait_for_timeout(1500)
                report(page, url, width, events)
            if width == 1280:
                behaviour(page, base, cid)
            ctx.close()
        browser.close()


def report(page, url, width, events):
    res = page.evaluate(PAGE_CHECKS)
    probs = res["problems"]
    if width == 390:            # on the phone pass, only layout and the policy matter
        probs = []
    if res["scrollWidth"] > width + 1:
        probs.append(f"layout: page is {res['scrollWidth']} px wide on a {width} px screen")
    focus_ok = page.evaluate("""() => { const el = document.querySelector('main a[href], main button, main input:not([type=hidden])');
        if (!el) return true; el.focus(); const s = getComputedStyle(el);
        return (s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) > 0) || s.boxShadow !== 'none'; }""")
    if not focus_ok and width == 1280:
        probs.append("focus: the focused element shows no outline")
    probs += [e for e in events if "favicon" not in e]
    check(f"{url} ({width} px)", not probs, "\n".join(probs))


def behaviour(page, base, cid):
    # data-confirm still asks, and cancelling stops the form
    page.goto(base + f"/species/{cid}")
    asked = []
    page.once("dialog", lambda d: (asked.append(d.message), d.dismiss()))
    form = page.locator("form[data-confirm]").first
    if form.count():
        form.locator("button[type=submit]").first.click()
        page.wait_for_timeout(300)
    check("confirmation prompts still appear under the security policy", bool(asked) and page.url.endswith(cid))
    page.goto(base + "/species/new?type=microbial_strain")
    page.select_option("#sample_source_type", "field")
    check("the source-type field still reacts", page.is_visible("#sample_source_ref_field")
          and "site" in (page.get_attribute("input[name=sample_source_ref]", "placeholder") or ""))
    page.goto(base + f"/species/{cid}")
    page.wait_for_timeout(2500)
    ok = page.evaluate("() => !!(window.customElements && customElements.get('model-viewer')) && "
                       "document.querySelectorAll('model-viewer').length > 0")
    check("the 3D viewer loads under the security policy", ok)
    blocked = page.evaluate("""() => new Promise(res => {
        let hit = false; document.addEventListener('securitypolicyviolation', () => { hit = true; });
        const s = document.createElement('script'); s.textContent = 'window.__injected = 1'; document.body.appendChild(s);
        setTimeout(() => res(hit && !window.__injected), 200); })""")
    check("an injected inline script is blocked", blocked)


if __name__ == "__main__":
    main()
