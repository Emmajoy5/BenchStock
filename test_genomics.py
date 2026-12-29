"""Tests for sequence data records and environmental samples (genomics.py).

Run with:  python test_genomics.py
Uses a temporary data folder, so it never touches a real installation.
"""
import atexit
import csv
import hashlib
import io
import os
import shutil
import tempfile
import zipfile

_TEST_DATA = tempfile.mkdtemp(prefix="bs-genomics-test-")
os.environ["APP_DATA_DIR"] = _TEST_DATA
os.environ.setdefault("ADMIN_USERNAME", "superadmin")
os.environ.setdefault("ADMIN_PASSWORD", "genomics-test-super-1")
atexit.register(shutil.rmtree, _TEST_DATA, True)

import app as core                     # noqa: E402
import genomics as g                   # noqa: E402
import verify_sequence_files as vsf    # noqa: E402

core.app.config["TESTING"] = True
core.app.config["REQUIRE_ACTIVATION_CODE_OVERRIDE"] = False
core.init_db_if_needed()
failures = []


def check(label, condition):
    print(f"{label:62s} -> {'OK' if condition else 'FAIL'}")
    if not condition:
        failures.append(label)


def client(username=None, password=None):
    c = core.app.test_client()
    if username:
        c.post("/login", data=dict(username=username, password=password))
    return c


def one(sql, args=()):
    conn = core.db()
    row = conn.execute(sql, args).fetchone()
    conn.close()
    return row


# --- formats ---------------------------------------------------------------------
check("BioProject format", g.check_accession("bioproject", " prjna123456 ") == ("PRJNA123456", None)
      and g.check_accession("bioproject", "PRJEB4321")[1] is None and g.check_accession("bioproject", "PRJ12")[1])
check("BioSample format", g.check_accession("biosample", "SAMN12345678")[1] is None
      and g.check_accession("biosample", "SAMEA7654321")[1] is None and g.check_accession("biosample", "SAMX1")[1])
check("SRA run list, de-duplicated", g.check_accession_list("sra_run", "SRR1234567, ERR7654321 SRR1234567")
      == ("SRR1234567, ERR7654321", []))
check("a bad run in a list is reported", g.check_accession_list("sra_run", "SRR1234567, SRX123")[1] != [])
check("GenBank formats (classic, versioned, WGS, RefSeq)",
      all(g.check_accession("genbank", a)[1] is None for a in ("MN908947.3", "U12345", "CP012345.1",
                                                              "JAAAAA010000001", "NZ_CP012345.1", "NC_045512.2"))
      and g.check_accession("genbank", "12345")[1] is not None)
check("assembly format", g.check_accession("assembly", "GCA_000005845.2")[1] is None
      and g.check_accession("assembly", "GCF_12345")[1] is not None)
check("NCBI links", g.ncbi_url("bioproject", "PRJNA1") == "https://www.ncbi.nlm.nih.gov/bioproject/PRJNA1"
      and g.ncbi_url("sra_run", "SRR1234567").endswith("/sra/SRR1234567"))
check("SHA-256 and MD5 checksums are checked", g.check_file_ref("/d/a.fq", "sha256", "a" * 64, "")[1] is None
      and g.check_file_ref("/d/a.fq", "md5", "b" * 32, "1,024")[0]["size_bytes"] == 1024
      and g.check_file_ref("/d/a.fq", "sha256", "a" * 63, "")[1] is not None
      and g.check_file_ref("/d/a.fq", "sha1", "a" * 40, "")[1] is not None)
check("a path with a line break is refused", g.check_file_ref("/d/a\n.fq", "md5", "b" * 32, "")[1] is not None)

# --- MIxS rules --------------------------------------------------------------------
check("lat_lon in decimal and N/S/E/W forms", g.parse_lat_lon("51.7520 -1.2577")[:2] == (51.752, -1.2577)
      and g.parse_lat_lon("51.7520 N 1.2577 W")[:2] == (51.752, -1.2577)
      and g.parse_lat_lon("95 10")[2] is not None and g.parse_lat_lon("north")[2] is not None)
check("NCBI lat_lon form", g.ncbi_lat_lon(51.752, -1.2577) == "51.752 N 1.2577 W")
check("collection dates: ISO, partial, missing words, future",
      g.check_collection_date("2026-05-12")[1] is None and g.check_collection_date("2025")[1] is None
      and g.check_collection_date("not collected")[1] is None
      and g.check_collection_date("12/05/2026")[1] is not None
      and g.check_collection_date("2026-02-30")[1] is not None
      and g.check_collection_date("2999-01-01")[1] is not None)
_e, _w = g.sample_problems(dict(samp_name="x", geo_loc_name="Atlantis:north", env_medium="soil", ph="15"))
check("unknown country and a bare ENVO label are warnings", any("INSDC" in w for w in _w) and any("ENVO" in w for w in _w))
check("pH outside 0-14 is an error", any("pH" in e for e in _e))

# --- set up a lab, two people and two projects --------------------------------------
c0 = client()
c0.post("/signup", data=dict(lab_name="Soil Microbiology Group", username="pi", password="Pi-pass-2026xyz", full_name="PI"))
adm = client("pi", "Pi-pass-2026xyz")
for u in ("ana", "ben"):
    adm.post("/admin/users", data=dict(username=u, password="Student-pass-9876", role="user", full_name=u.title()))
ana, ben = client("ana", "Student-pass-9876"), client("ben", "Student-pass-9876")
ana.post("/projects/new", data=dict(name="Wetland metagenomes", category="Field work"))
ben.post("/projects/new", data=dict(name="Ben's isolates"))
PA = one("SELECT project_id FROM projects WHERE name='Wetland metagenomes'")[0]
PB = one("SELECT project_id FROM projects WHERE name='Ben''s isolates'")[0]

# --- environmental samples (records of type environmental_sample) --------------------
good = dict(record_type="environmental_sample", name="WL-04-core2", project_id=str(PA), storage_freezer="Freezer 3",
            storage_box="Box S1", v_env_package="sediment", v_collection_date="2026-05-12",
            v_geo_loc_name="United Kingdom:England, Wicken Fen", v_lat_lon="52.3110 N 0.2820 E",
            v_env_broad_scale="temperate grassland biome [ENVO:01000193]",
            v_env_local_scale="fen [ENVO:00000232]", v_env_medium="sediment [ENVO:00002007]",
            v_depth="0.1 m", v_elev="2 m", v_ph="6.4", v_collected_by="Ana")


def values_of(oid):
    conn = core.db()
    v = {r["field_key"]: r["value"] for r in conn.execute("SELECT * FROM record_values WHERE organism_id=?", (oid,))}
    conn.close()
    return v


r = ana.post("/species/new", data=good, follow_redirects=True)
S = one("SELECT * FROM organisms WHERE full_name='WL-04-core2'")
check("a sample is saved as a record with its MIxS fields", r.status_code == 200 and S is not None
      and S["record_type"] == "environmental_sample" and S["collection_id"].startswith("BS-ENV-")
      and values_of(S["organism_id"]).get("env_package") == "sediment")
SC = S["collection_id"]
check("its page says the MIxS fields are complete", b"All MIxS fields NCBI asks for are filled in" in ana.get(f"/species/{SC}").data)
r = ana.post("/species/new", data=dict(good, name="WL-05", v_depth=""), follow_redirects=True)
check("a missing package field is listed", b"Still needed for a BioSample: Depth" in r.data)
r = ana.post("/species/new", data=dict(good, name="WL-06", v_lat_lon="somewhere"), follow_redirects=True)
check("a bad lat_lon is refused", b"decimal degrees" in r.data and one("SELECT 1 FROM organisms WHERE full_name='WL-06'") is None)
r = ana.post("/species/new", data=dict(good), follow_redirects=True)
check("sample names are unique in the lab", b"already an environmental sample called" in r.data
      and one("SELECT COUNT(*) FROM organisms WHERE full_name='WL-04-core2'")[0] == 1)
r = ana.post("/species/new", data=dict(good, name="WL-07", project_id=str(PB)), follow_redirects=True)
check("a sample cannot be put in someone else's project", b"Choose a project you can add" in r.data)
check("the old sample address opens nothing for an unknown id", ana.get("/env-samples/999").status_code == 404)
check("the old sample list goes to the catalog", "kind=environmental_sample" in ana.get("/env-samples").headers["Location"])

check("another student cannot see the sample", ben.get(f"/species/{SC}").status_code == 404
      and b"WL-04-core2" not in ben.get("/catalog?kind=environmental_sample").data)
check("...or edit it", ben.post(f"/species/{SC}/edit", data=good).status_code == 404)
check("the lab admin can see it", adm.get(f"/species/{SC}").status_code == 200)

# viewer access
_code = one("SELECT access_code FROM projects WHERE project_id=?", (PA,))[0]
ben.post("/projects/join", data=dict(code=_code))
ana.post(f"/projects/{PA}/members/{one('SELECT user_id FROM users WHERE username=?', ('ben',))[0]}/approve",
         data=dict(role="viewer"))
check("once given viewer access, Ben can read the sample", ben.get(f"/species/{SC}").status_code == 200)
check("...but not change it", ben.post(f"/species/{SC}/edit", data=good).status_code == 403
      and ben.get(f"/species/{SC}/edit").status_code == 403)

# --- isolates and sequence records ----------------------------------------------------
ana.post("/species/new", data=dict(record_type="microbial_strain", genus="Pseudomonas", species="fluorescens",
                                   project_id=str(PA), storage_freezer="Freezer 3", storage_box="Box 12",
                                   link_relation="isolated_from", link_to=SC, data_category="internal"))
ISO = one("SELECT * FROM organisms WHERE genus='Pseudomonas'")
check("an isolate records the sample it came from", one(
    "SELECT 1 FROM record_links WHERE from_id=? AND to_id=? AND relation='isolated_from'",
    (ISO["organism_id"], S["organism_id"])) is not None)
pg = ana.get(f"/species/{ISO['collection_id']}").data
check("the isolate page links to the sample", b"Isolated from" in pg and b"WL-04-core2" in pg)
check("the sample page lists the isolate", ISO["collection_id"].encode() in ana.get(f"/species/{SC}").data)

seq = dict(title="Draft genome of WL-04 isolate", project_id=str(PA), seq_type="genome", platform="Oxford Nanopore",
           collection_id=ISO["collection_id"], extract_label="EX-2026-031",
           bioproject="prjna123456", biosample="SAMN12345678", sra_runs="SRR1234567 SRR1234568",
           genbank="CP012345.1", assembly="GCA_000005845.2", run_date="2026-06-01")
r = ana.post("/sequences/new", data=seq, follow_redirects=True)
Q = one("SELECT * FROM sequence_records WHERE title LIKE 'Draft genome%'")
check("a sequence record is saved", Q is not None and Q["bioproject"] == "PRJNA123456"
      and Q["sra_runs"] == "SRR1234567, SRR1234568" and Q["organism_id"] == ISO["organism_id"])
pg = ana.get(f"/sequences/{Q['seq_id']}").data.decode()
check("its page links each accession to NCBI", "https://www.ncbi.nlm.nih.gov/bioproject/PRJNA123456" in pg
      and "https://www.ncbi.nlm.nih.gov/sra/SRR1234568" in pg and "/nuccore/CP012345.1" in pg
      and "/datasets/genome/GCA_000005845.2/" in pg)
check("...and shows what it was made from", ISO["collection_id"] in pg and "EX-2026-031" in pg)
r = ana.post("/sequences/new", data=dict(seq, title="Soil metagenome", seq_type="metagenome", collection_id=SC,
                                         biosample="SAMN12345679", sra_runs="", genbank="", assembly=""),
             follow_redirects=True)
check("a metagenome can point straight at the sample", one(
    "SELECT organism_id FROM sequence_records WHERE title='Soil metagenome'")[0] == S["organism_id"])
r = ana.post("/sequences/new", data=dict(seq, bioproject="PRJXX1", title="Bad"), follow_redirects=True)
check("a malformed accession is refused with a reason", b"doesn&#39;t look like a BioProject" in r.data
      and one("SELECT 1 FROM sequence_records WHERE title='Bad'") is None)
r = ana.post("/sequences/new", data=dict(seq, collection_id="BS-NOPE-999", title="Bad2"), follow_redirects=True)
check("an unknown record ID is refused", b"that you can see" in r.data)
check("the strain page lists the sequence record", g.seq_label(Q["seq_id"]).encode() in ana.get(f"/species/{ISO['collection_id']}").data)
check("searching by any accession finds it", b"Draft genome" in ana.get("/sequences?q=SRR1234568").data
      and b"Draft genome" in ana.get("/sequences?q=gca_000005845").data
      and b"Draft genome" not in ana.get("/sequences?q=SRR9999999").data)

# files
fdir = tempfile.mkdtemp(dir=_TEST_DATA)
fpath = os.path.join(fdir, "reads_R1.fastq.gz")
with open(fpath, "wb") as fh:
    fh.write(b"@r1\nACGT\n+\nIIII\n" * 1000)
sha = hashlib.sha256(open(fpath, "rb").read()).hexdigest()
r = ana.post(f"/sequences/{Q['seq_id']}/files", data=dict(kind="raw_reads", path=fpath, checksum_type="sha256",
                                                         checksum=sha.upper(), size_bytes=str(os.path.getsize(fpath))),
             follow_redirects=True)
check("a file is referenced by path and checksum", b"File reference added" in r.data and sha.encode() in r.data)
check("nothing was copied into the app's data folder", not any(p.name == "reads_R1.fastq.gz"
                                                               for p in core.UPLOAD_DIR.rglob("*")))
r = ana.post(f"/sequences/{Q['seq_id']}/files", data=dict(kind="raw_reads", path=fpath, checksum_type="sha256", checksum=sha),
             follow_redirects=True)
check("the same path twice is refused", b"already listed" in r.data)
r = ana.post(f"/sequences/{Q['seq_id']}/files", data=dict(kind="assembly", path="/x/asm.fa", checksum_type="md5", checksum="zz"),
             follow_redirects=True)
check("a malformed checksum is refused", b"MD5 checksum is 32 characters" in r.data)
ana.post(f"/sequences/{Q['seq_id']}/files", data=dict(kind="assembly", path="relative/asm.fa", checksum_type="md5", checksum="0" * 32))
res = {r["path"]: r for r in vsf.check(root=fdir, db_path=core.DB_PATH)}
check("the file checker confirms a matching file", res[fpath]["status"] == "ok")
check("...and reports a missing one", res["relative/asm.fa"]["status"] == "missing")
with open(fpath, "ab") as fh:
    fh.write(b"x")
res = {r["path"]: r for r in vsf.check(root=fdir, db_path=core.DB_PATH)}
check("...and a changed one", res[fpath]["status"] in ("size", "checksum"))
ana.post(f"/sequences/{Q['seq_id']}/files", data=dict(kind="other", path="/etc/hostname", checksum_type="md5", checksum="0" * 32))
res = {r["path"]: r for r in vsf.check(root=fdir, db_path=core.DB_PATH)}
check("...and never reads a path outside the data folder", res["/etc/hostname"]["status"] == "outside")
# An assembly or an annotation is small enough to keep in BenchStock itself.
_fa = b">contig_1 Bacillus subtilis assembly\n" + b"ATGCGTACGTTAGC\n" * 40
r = ana.post(f"/sequences/{Q['seq_id']}/files/upload",
             data=dict(kind="assembly", file=(io.BytesIO(_fa), "assembly.fasta")),
             content_type="multipart/form-data", follow_redirects=True)
check("a FASTA assembly can be uploaded to the record", b"SHA-256 recorded" in r.data)
_row = core.db().execute("SELECT * FROM sequence_files WHERE filename='assembly.fasta'").fetchone()
check("...with the checksum worked out here, not typed",
      _row["checksum"] == hashlib.sha256(_fa).hexdigest() and _row["size_bytes"] == len(_fa))
check("...and the file kept where the backup reaches it",
      (core.DATA_DIR / _row["stored_path"]).is_file())
_dl = ana.get(f"/sequences/{Q['seq_id']}/files/{_row['file_id']}/download")
check("...and it comes back byte for byte", _dl.data == _fa)
check("...as a download, not something the browser runs",
      "attachment" in _dl.headers.get("Content-Disposition", ""))
_dl.close()  # Windows cannot delete a file that is still open
check("the file checker leaves uploaded files alone",
      not any(x["path"].startswith("uploaded:") for x in vsf.check(root=fdir, db_path=core.DB_PATH)))
r = ana.post(f"/sequences/{Q['seq_id']}/files/upload",
             data=dict(kind="raw_reads", file=(io.BytesIO(b"@read\nACGT\n+\nIIII\n"), "r1.fastq")),
             content_type="multipart/form-data", follow_redirects=True)
check("raw reads are not accepted as an upload", b"Raw reads stay where the lab keeps them" in r.data)
r = ana.post(f"/sequences/{Q['seq_id']}/files/upload",
             data=dict(kind="assembly", file=(io.BytesIO(b"MZ..."), "tool.exe")),
             content_type="multipart/form-data", follow_redirects=True)
check("...nor is a program", b"Upload FASTA, GenBank, EMBL, GFF" in r.data)
r = ben.post(f"/sequences/{Q['seq_id']}/files/upload",
             data=dict(kind="assembly", file=(io.BytesIO(_fa), "x.fasta")),
             content_type="multipart/form-data")
check("a viewer cannot upload to someone else's record", r.status_code == 403)
_path = core.DATA_DIR / _row["stored_path"]
ana.post(f"/sequences/{Q['seq_id']}/files/{_row['file_id']}/delete", follow_redirects=True)
check("deleting the row deletes the uploaded file with it", not _path.exists())

check("the hash helper matches sha256sum", vsf.file_digest(fpath) == hashlib.sha256(open(fpath, "rb").read()).hexdigest())

# viewers and other people
check("a viewer can read the record but not change it", ben.get(f"/sequences/{Q['seq_id']}").status_code == 200
      and ben.post(f"/sequences/{Q['seq_id']}/edit", data=seq).status_code == 403
      and ben.post(f"/sequences/{Q['seq_id']}/files", data=dict(kind="other", path="/a", checksum_type="md5",
                                                                checksum="0" * 32)).status_code == 403
      and ben.post(f"/sequences/{Q['seq_id']}/delete").status_code == 403)
cara_c = client()
adm.post("/admin/users", data=dict(username="cara", password="Student-pass-9876", role="user", full_name="Cara"))
cara = client("cara", "Student-pass-9876")
check("someone without access gets not found", cara.get(f"/sequences/{Q['seq_id']}").status_code == 404
      and b"Draft genome" not in cara.get("/sequences").data and b"Draft genome" not in cara.get("/sequences?q=PRJNA123456").data)
check("...and cannot link their record to Ana's strain", b"that you can see" in cara.post(
    "/sequences/new", data=dict(seq, project_id=str(one("SELECT project_id FROM projects WHERE is_default=1")[0])),
    follow_redirects=True).data)
check("the MIxS sheet leaves out samples you can't see", b"WL-04-core2" not in cara.get("/env-samples/mixs.csv").data)

# other labs
client().post("/signup", data=dict(lab_name="Other Institute", username="otheradmin", password="Other-pass-2026x"))
other = client("otheradmin", "Other-pass-2026x")
check("the other lab exists and its admin is signed in", other.get("/sequences").status_code == 200)
check("another lab's admin sees none of it", other.get(f"/sequences/{Q['seq_id']}").status_code == 404
      and other.get(f"/species/{SC}").status_code == 404
      and b"WL-04" not in other.get("/env-samples/mixs.csv").data and b"Draft genome" not in other.get("/sequences").data)

# MIxS sheet
sheet = list(csv.reader(io.StringIO(ana.get(f"/env-samples/mixs.csv?project={PA}").data.decode())))
hdr = sheet[0]
row = [r for r in sheet if r[0] == "WL-04-core2"][0]
check("the MIxS sheet has the MIxS column names", hdr[:8] == ["sample_name", "env_package", "collection_date", "geo_loc_name",
                                                              "lat_lon", "env_broad_scale", "env_local_scale", "env_medium"])
check("...with lat_lon in NCBI form and the accessions", row[hdr.index("lat_lon")] == "52.311 N 0.282 E"
      and row[hdr.index("bioproject_accession")] == "PRJNA123456"
      and row[hdr.index("biosample_accession")] in ("SAMN12345678", "SAMN12345679")
      and row[hdr.index("benchstock_id")] == SC)

# exports and deletion rules
z = zipfile.ZipFile(io.BytesIO(adm.get("/export").data))
check("the lab export includes links, sequence records, files and a sheet per type",
      {"record_links.csv", "sequence_records.csv", "sequence_files.csv", "records_environmental_sample.csv"}
      <= set(z.namelist())
      and b"PRJNA123456" in z.read("sequence_records.csv") and sha.encode() in z.read("sequence_files.csv")
      and b"Wicken Fen" in z.read("records_environmental_sample.csv"))
check("other labs' rows are not in it", b"Other Institute" not in z.read("records_environmental_sample.csv"))
r = ana.post(f"/species/{SC}/delete", follow_redirects=True)
check("a sample with linked records cannot be deleted", b"Remove those links first" in r.data
      and one("SELECT 1 FROM organisms WHERE organism_id=?", (S["organism_id"],)) is not None)
r = ana.post(f"/projects/{PA}/delete", follow_redirects=True)
check("a project holding sequence records cannot be deleted", b"still holds records" in r.data)

# archived projects are read-only
ana.post(f"/projects/{PA}/edit", data=dict(name="Wetland metagenomes", status="archived", category="Field work"))
check("in an archived project, sequence records cannot be changed",
      ana.post(f"/sequences/{Q['seq_id']}/edit", data=seq).status_code == 403
      and b"Edit</a>" not in ana.get(f"/sequences/{Q['seq_id']}").data)
check("...nor samples", ana.get(f"/species/{SC}/edit").status_code == 403)
check("...nor strains", ana.post(f"/species/{ISO['collection_id']}/edit", data=dict(genus="X", species="y")).status_code == 403
      and one("SELECT genus FROM organisms WHERE organism_id=?", (ISO["organism_id"],))[0] == "Pseudomonas")
check("...but they can still be read", ana.get(f"/sequences/{Q['seq_id']}").status_code == 200
      and ana.get(f"/species/{ISO['collection_id']}").status_code == 200)
ana.post(f"/projects/{PA}/edit", data=dict(name="Wetland metagenomes", status="active", category="Field work"))

r = ana.post(f"/sequences/{Q['seq_id']}/delete", follow_redirects=True)
check("deleting a sequence record leaves the files alone", b"not touched" in r.data and os.path.exists(fpath)
      and one("SELECT COUNT(*) FROM sequence_files WHERE seq_id=?", (Q["seq_id"],))[0] == 0)

# --- samples made before 5.0 move into records once ----------------------------------
conn = core.db()
tid = one("SELECT tenant_id FROM users WHERE username='ana'")[0]
cur = conn.execute("INSERT INTO env_samples (tenant_id, project_id, samp_name, env_package, collection_date, "
                   "geo_loc_name, lat, lon, env_medium, depth, temp, description, storage_note, created_by) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (tid, PA, "Old pond water", "water", "2025-08-01", "United Kingdom:England, Cambridge",
                    52.2, 0.12, "pond water [ENVO:00002228]", "0.5 m", "14 C", "From the 2025 survey", "Fridge 1 shelf 2",
                    "Ana"))
old_id = cur.lastrowid
cur = conn.execute("INSERT INTO organisms (tenant_id, project_id, collection_id, genus, species, full_name, env_sample_id) "
                   "VALUES (?,?,?,?,?,?,?)", (tid, PA, "BS-AERHYD-001", "Aeromonas", "hydrophila",
                                              "Aeromonas hydrophila", old_id))
old_iso = cur.lastrowid
conn.execute("INSERT INTO sequence_records (tenant_id, project_id, title, seq_type, sample_id) VALUES (?,?,?,?,?)",
             (tid, PA, "Pond 16S survey", "amplicon", old_id))
conn.commit()
g.move_samples_to_records(conn)
g.move_samples_to_records(conn)          # a second run changes nothing
moved = conn.execute("SELECT * FROM organisms WHERE full_name='Old pond water'").fetchall()
conn.close()
check("an old sample becomes one record with its old ID", len(moved) == 1 and moved[0]["collection_id"] == g.env_label(old_id)
      and moved[0]["record_type"] == "environmental_sample" and moved[0]["storage_location"] == "Fridge 1 shelf 2")
mv = values_of(moved[0]["organism_id"])
check("...keeping its MIxS values", mv.get("env_package") == "water" and mv.get("lat_lon") == "52.2 N 0.12 E"
      and mv.get("env_temp") == "14 C" and mv.get("depth") == "0.5 m")
check("...its isolate is linked to it", one("SELECT 1 FROM record_links WHERE from_id=? AND to_id=? AND relation='isolated_from'",
                                            (old_iso, moved[0]["organism_id"])) is not None
      and one("SELECT env_sample_id FROM organisms WHERE organism_id=?", (old_iso,))[0] is None)
check("...and its sequence record points to it", one("SELECT organism_id FROM sequence_records WHERE title='Pond 16S survey'")[0]
      == moved[0]["organism_id"])
check("the old sample address opens the record", ana.get(f"/env-samples/{old_id}").headers.get("Location", "").endswith(
    f"/species/{g.env_label(old_id)}"))

print()
if failures:
    print(f"{len(failures)} check(s) FAILED:")
    for f in failures:
        print("  -", f)
    raise SystemExit(1)
print("All checks passed.")
