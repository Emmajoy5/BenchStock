"""Tests for the NCBI lookups: filling a sequencing record from an assembly
or GenBank accession, checking that accessions exist and agree, copying the
taxonomy ID, and fetching a plasmid from GenBank.

NCBI is not contacted: ncbi.fetch is replaced with answers in NCBI's formats.
To check the real service from a server, run:  python ncbi.py

Run with:  python test_ncbi.py
"""
import atexit
import io
import json
import os
import shutil
import tempfile
import urllib.error
import zipfile

_TEST_DATA = tempfile.mkdtemp(prefix="bs-ncbi-test-")
os.environ["APP_DATA_DIR"] = _TEST_DATA
os.environ.setdefault("ADMIN_USERNAME", "superadmin")
os.environ.setdefault("ADMIN_PASSWORD", "ncbi-test-super-1")
os.environ["NCBI_API_KEY"] = "testkey123"          # also makes the polite pause shorter
os.environ.pop("NCBI_LOOKUPS", None)
atexit.register(shutil.rmtree, _TEST_DATA, True)

import app as core                     # noqa: E402
import ncbi                            # noqa: E402

core.app.config["TESTING"] = True
core.app.config["REQUIRE_ACTIVATION_CODE_OVERRIDE"] = False
core.init_db_if_needed()
failures = []


def check(label, condition):
    print(f"{label:72s} -> {'OK' if condition else 'FAIL'}")
    if not condition:
        failures.append(label)


def one(sql, args=()):
    conn = core.db()
    row = conn.execute(sql, args).fetchone()
    conn.close()
    return row


def run(sql, args=()):
    conn = core.db()
    conn.execute(sql, args)
    conn.commit()
    conn.close()


# --------------------------------------------------------------------------- #
# NCBI, as far as these tests are concerned
# --------------------------------------------------------------------------- #
ASSEMBLY = {"reports": [{
    "accession": "GCF_000005845.2", "current_accession": "GCF_000005845.2", "paired_accession": "GCA_000005845.2",
    "organism": {"tax_id": 511145, "organism_name": "Escherichia coli str. K-12 substr. MG1655",
                 "infraspecific_names": {"strain": "K-12 substr. MG1655"}},
    "assembly_info": {"assembly_level": "Complete Genome", "assembly_status": "current", "assembly_name": "ASM584v2",
                      "release_date": "2013-09-26", "submitter": "Univ. Wisconsin",
                      "refseq_category": "reference genome", "sequencing_tech": "Illumina MiSeq",
                      "bioproject_lineage": [{"bioprojects": [{"accession": "PRJNA57779", "title": "E. coli K-12"}]}],
                      "biosample": {"accession": "SAMN02604091"}},
    "assembly_stats": {"total_number_of_chromosomes": 1, "total_sequence_length": "4641652", "number_of_contigs": 1,
                       "contig_n50": 4641652, "number_of_scaffolds": 1, "scaffold_n50": 4641652, "gc_percent": 51.0},
    "annotation_info": {"stats": {"gene_counts": {"total": 4651, "protein_coding": 4302}}},
    "checkm_info": {"completeness": 100.0, "contamination": 0.04}}], "total_count": 1}

GENBANK = """LOCUS       PTEST1                  60 bp    DNA     circular SYN 01-JAN-2026
DEFINITION  Test vector pTEST1.
ACCESSION   MZ000001
VERSION     MZ000001.1
FEATURES             Location/Qualifiers
     source          1..60
     CDS             4..30
                     /label="lacZ alpha"
ORIGIN
        1 atgaattcgg atccatggca tgcaagcttg gcactggccg tcgttttaca acgtcgtgac
//
"""

calls = []
mode = {"down": False}


def fake_fetch(url, headers):
    calls.append((url, headers))
    if mode["down"]:
        raise urllib.error.URLError("no route to host")
    if "datasets/v2/genome/accession/GCF_000005845.2" in url:
        return 200, json.dumps(ASSEMBLY).encode()
    if "datasets/v2/genome/accession/" in url:
        return 200, b'{"total_count": 0}'
    if "esearch.fcgi" in url:
        if "db=biosample" in url and "SAMN02604091" in url:
            return 200, b'{"esearchresult": {"count": "1", "idlist": ["2604091"]}}'
        if "db=bioproject" in url and "PRJNA57779" in url:
            return 200, b'{"esearchresult": {"count": "1", "idlist": ["57779"]}}'
        if "db=sra" in url and "SRR1770413" in url:
            return 200, b'{"esearchresult": {"count": "1", "idlist": ["1130000"]}}'
        return 200, b'{"esearchresult": {"count": "0", "idlist": []}}'
    if "esummary.fcgi" in url:
        if "db=biosample" in url:
            return 200, json.dumps({"result": {"uids": ["2604091"], "2604091": {
                "uid": "2604091", "accession": "SAMN02604091", "title": "Escherichia coli K-12 MG1655",
                "organism": "Escherichia coli str. K-12 substr. MG1655", "taxonomy": "511145",
                "publicationdate": "2014/01/30", "organization": "NCBI",
                "sampledata": '<BioSample><Attributes><Attribute attribute_name="strain">K-12</Attribute>'
                              '</Attributes></BioSample>'}}}).encode()
        if "db=bioproject" in url:
            return 200, json.dumps({"result": {"uids": ["57779"], "57779": {
                "project_acc": "PRJNA57779", "project_title": "Escherichia coli str. K-12 substr. MG1655 genome",
                "organism_name": "Escherichia coli str. K-12 substr. MG1655", "taxid": 511145,
                "registration_date": "2003/02/26 00:00"}}}).encode()
        if "db=sra" in url:
            return 200, json.dumps({"result": {"uids": ["1130000"], "1130000": {
                "expxml": '<Summary><Title>WGS of E. coli K-12</Title><Platform instrument_model="Illumina MiSeq">'
                          'ILLUMINA</Platform></Summary><Organism taxid="562" ScientificName="Escherichia coli"/>'
                          '<Biosample>SAMN00000001</Biosample><Bioproject>PRJNA57779</Bioproject>',
                "runs": '<Run acc="SRR1770413" total_spots="1000" total_bases="300000" is_public="true"/>',
                "createdate": "2015/01/20"}}}).encode()
        if "db=nuccore" in url and "id=MZ000001" in url:
            return 200, json.dumps({"result": {"uids": ["111"], "111": {
                "accessionversion": "MZ000001.1", "title": "Test vector pTEST1, complete sequence",
                "organism": "synthetic construct", "taxid": 32630, "slen": 60, "topology": "circular",
                "biomol": "genomic"}}}).encode()
        if "db=nuccore" in url and "id=NC_000913" in url:
            return 200, json.dumps({"result": {"uids": ["556503834"], "556503834": {
                "accessionversion": "NC_000913.3", "title": "Escherichia coli str. K-12 substr. MG1655, complete genome",
                "organism": "Escherichia coli str. K-12 substr. MG1655", "taxid": 511145, "slen": 4641652,
                "topology": "circular"}}}).encode()
        return 200, b'{"header": {}, "esummaryresult": ["Invalid uid at position=0"]}'
    if "efetch.fcgi" in url and "MZ000001" in url:
        return 200, GENBANK.encode()
    return 404, b""


ncbi.fetch = fake_fetch

# --- reading NCBI's answers ---------------------------------------------------------------------------------------
a = ncbi.assembly("GCF_000005845.2")
check("an assembly is read: organism, strain, level, stats", a["found"] and a["taxid"] == 511145
      and a["strain"] == "K-12 substr. MG1655" and a["level"] == "Complete Genome" and a["length"] == 4641652
      and a["gc"] == 51.0 and a["contigs"] == 1 and a["biosample"] == "SAMN02604091" and a["bioprojects"] == ["PRJNA57779"])
check("...with genes and CheckM figures", a["genes"] == 4651 and a["completeness"] == 100.0)
check("an assembly NCBI doesn't have is reported as not found", ncbi.assembly("GCA_999999999.1")["found"] is False)
b = ncbi.biosample("SAMN02604091")
check("a BioSample is found, with its organism and strain", b["found"] and b["taxid"] == 511145 and b["strain"] == "K-12")
check("an unknown BioSample is not found", ncbi.biosample("SAMN99999999")["found"] is False)
check("a BioProject is found", ncbi.bioproject("PRJNA57779")["found"] and ncbi.bioproject("PRJNA57779")["date"] == "2003/02/26")
s = ncbi.sra_run("SRR1770413")
check("an SRA run is found, with its platform and size", s["found"] and s["instrument"] == "Illumina MiSeq"
      and s["bases"] == 300000 and s["biosample"] == "SAMN00000001")
check("a GenBank sequence is found; an unknown one isn't", ncbi.nucleotide("MZ000001")["length"] == 60
      and ncbi.nucleotide("AB999999")["found"] is False)
check("the platform is read from NCBI's wording", ncbi.platform_from("Illumina MiSeq") == "Illumina"
      and ncbi.platform_from("Oxford Nanopore MinION; Illumina") is None)

# --- being polite to NCBI -----------------------------------------------------------------------------------------
eu = [u for u, h in calls if "eutils" in u]
ds = [(u, h) for u, h in calls if "datasets" in u]
check("E-utilities calls name the tool and carry the API key", eu and all("tool=benchstock" in u and "api_key=testkey123" in u
                                                                           for u in eu))
check("Datasets calls send the API key as a header, not in the address", ds and all(h.get("api-key") == "testkey123"
                                                                                      and "testkey123" not in u for u, h in ds))
n = len(calls)
ncbi.assembly("GCF_000005845.2")
check("answers are remembered for a while, not asked again", len(calls) == n)
mode["down"] = True
ncbi._cache.clear()
try:
    ncbi.biosample("SAMN02604091")
    check("NCBI being unreachable is reported", False)
except ncbi.Unreachable as e:
    check("NCBI being unreachable is reported", "could not be reached" in str(e))
mode["down"] = False
os.environ["NCBI_LOOKUPS"] = "0"
try:
    ncbi.assembly("GCF_000005845.2")
    check("lookups can be turned off for offline installations", False)
except ncbi.Unreachable:
    check("lookups can be turned off for offline installations", True)
os.environ.pop("NCBI_LOOKUPS")

# --- people and records -------------------------------------------------------------------------------------------
core.app.test_client().post("/signup", data=dict(lab_name="Genome Lab", username="pi", password="Pi-pass-2026xyz",
                                                  full_name="Dr Pi"))


def client(u, p):
    c = core.app.test_client()
    c.post("/login", data=dict(username=u, password=p))
    return c


pi = client("pi", "Pi-pass-2026xyz")
pi.post("/admin/users", data=dict(username="vee", password="Member-pass-9876", role="user", full_name="Vee"))
vee = client("vee", "Member-pass-9876")
pi.post("/projects/new", data=dict(name="Genomes"))
P = one("SELECT project_id FROM projects WHERE name='Genomes'")[0]
uid = one("SELECT user_id FROM users WHERE username='vee'")[0]
run("INSERT INTO project_members (project_id, user_id, role, status) VALUES (?,?,?,?)", (P, uid, "viewer", "active"))
STORE = dict(storage_freezer="-80 A", storage_box="Box 1")
pi.post("/species/new", data=dict(record_type="microbial_strain", project_id=str(P), genus="Escherichia",
                                  species="coli", strain="K-12 MG1655", **STORE), follow_redirects=True)
STRAIN = one("SELECT collection_id FROM organisms WHERE record_type='microbial_strain'")[0]

# --- filling in a sequencing record -------------------------------------------------------------------------------
before = one("SELECT COUNT(*) FROM sequence_records")[0]
r = pi.post("/sequences/new", data=dict(project_id=str(P), title="", seq_type="", ncbi_accession="gcf_000005845.2",
                                        ncbi_fill="1", collection_id=STRAIN))
page = r.data.decode()
check("Fill in puts the assembly's details into the form", r.status_code == 200 and "SAMN02604091" in page
      and "PRJNA57779" in page and "4641652" in page and "Complete Genome" in page and "511145" in page)
check("...with a title, the type and the platform", "Genome of Escherichia coli str. K-12 substr. MG1655" in page
      and 'value="genome" selected' in page and 'value="Illumina" selected' in page)
check("...says what it filled, and saves nothing yet", "Filled in:" in page
      and one("SELECT COUNT(*) FROM sequence_records")[0] == before)
r = pi.post("/sequences/new", data=dict(project_id=str(P), title="Our K-12 resequencing", ncbi_accession="GCF_000005845.2",
                                        ncbi_fill="1"))
check("...and leaves fields people have typed alone", "Our K-12 resequencing" in r.data.decode()
      and "Genome of Escherichia" not in r.data.decode())
r = pi.post("/sequences/new", data=dict(project_id=str(P), ncbi_accession="GCA_999999999.1", ncbi_fill="1"))
check("an assembly NCBI doesn't have is said plainly", b"NCBI has no assembly GCA_999999999.1" in r.data)
r = pi.post("/sequences/new", data=dict(project_id=str(P), ncbi_accession="NC_000913.3", ncbi_fill="1"))
check("a GenBank accession fills in too", b"NC_000913.3" in r.data and b"complete genome" in r.data)
mode["down"] = True
ncbi._cache.clear()
r = pi.post("/sequences/new", data=dict(project_id=str(P), ncbi_accession="GCF_000005845.2", ncbi_fill="1"))
check("if NCBI can't be reached the form says so and keeps what was typed", b"could not be reached" in r.data)
mode["down"] = False

form = dict(project_id=str(P), title="E. coli K-12 genome", seq_type="genome", platform="Illumina",
            collection_id=STRAIN, assembly="GCF_000005845.2", biosample="SAMN11111111", bioproject="PRJNA57779",
            sra_runs="SRR1770413, SRR0000001", genome_organism="Escherichia coli str. K-12 substr. MG1655",
            genome_taxid="511145", genome_length="4,641,652", genome_gc="51", genome_level="Complete Genome",
            genome_contigs="1", genome_n50="4641652")
r = pi.post("/sequences/new", data=form, follow_redirects=True)
q = one("SELECT * FROM sequence_records ORDER BY seq_id DESC")
check("the genome details are saved with the record", q["genome_length"] == 4641652 and q["genome_gc"] == 51
      and q["genome_taxid"] == 511145)
check("...and shown on its page", b"4,641,652 bp" in r.data and b"GC 51.0%" in r.data)
r = pi.post("/sequences/new", data=dict(form, genome_gc="151"), follow_redirects=True)
check("a GC above 100% is refused", b"GC (%) must be a number" in r.data)
SEQ = q["seq_id"]

# --- checking the accessions -------------------------------------------------------------------------------------
check("someone who can only view can't run the check", vee.post(f"/sequences/{SEQ}/ncbi-check").status_code == 403)
r = pi.post(f"/sequences/{SEQ}/ncbi-check", follow_redirects=True)
page = r.data.decode()
rows = {x["accession"]: x for x in core.db().execute("SELECT * FROM ncbi_checks WHERE seq_id=?", (SEQ,)).fetchall()}
check("every accession is looked up and the result kept", set(rows) == {"PRJNA57779", "SAMN11111111", "GCF_000005845.2",
                                                                        "SRR1770413", "SRR0000001"})
check("real ones are found, made-up ones are not", rows["GCF_000005845.2"]["found"] == 1 and rows["SRR0000001"]["found"] == 0
      and rows["SAMN11111111"]["found"] == 0)
check("an assembly linked to a different BioSample is flagged", "not SAMN11111111" in (rows["GCF_000005845.2"]["warnings"] or ""))
check("a strain-level and a species-level name for one organism are not flagged",
      "NCBI has it as" not in (rows["SRR1770413"]["warnings"] or "")
      and "NCBI has it as" not in (rows["GCF_000005845.2"]["warnings"] or ""))
check("a run from another BioSample is flagged", "belongs to BioSample SAMN00000001" in (rows["SRR1770413"]["warnings"] or ""))
check("the page shows found, not found and what to check", "badge b-good\">found" in page and "not found" in page
      and "b-warn\">check" in page)
hist = one("SELECT note FROM record_history WHERE record_key=? AND action='ncbi' AND field IS NULL", (f"SEQ-{SEQ:05d}",))
check("the lookup goes into the record's history", hist is not None and "3 of 5 found" in hist["note"]
      and "SRR0000001" in hist["note"])
mode["down"] = True
ncbi._cache.clear()
n = one("SELECT COUNT(*) FROM ncbi_checks")[0]
r = pi.post(f"/sequences/{SEQ}/ncbi-check", follow_redirects=True)
check("when NCBI is down nothing is recorded", b"could not be reached" in r.data and one("SELECT COUNT(*) FROM ncbi_checks")[0] == n)
mode["down"] = False

import genomics                        # noqa: E402
fake_q = dict(genome_organism="Bacillus subtilis subsp. subtilis str. 168", biosample=None, bioproject=None)
w = genomics.consistency(fake_q, [dict(kind="biosample", accession="SAMN1", found=True, organism="Escherichia coli")], None)
check("a different species is flagged", "NCBI has it as Escherichia coli, but this record is Bacillus subtilis" in w["SAMN1"][0])

# --- the taxonomy ID onto the strain ------------------------------------------------------------------------------
r = pi.get(f"/sequences/{SEQ}")
check("the genome page offers to add the taxonomy ID to the strain", f"Add taxonomy ID 511145 to {STRAIN}".encode() in r.data)
check("...which a viewer can't do", vee.post(f"/sequences/{SEQ}/copy-taxonomy", data=dict(cid=STRAIN)).status_code == 403)
pi.post(f"/sequences/{SEQ}/copy-taxonomy", data=dict(cid=STRAIN))
check("the strain gets the taxonomy ID, with a history entry",
      one("SELECT ncbi_taxonomy_id FROM organisms WHERE collection_id=?", (STRAIN,))[0] in (511145, "511145")
      and one("SELECT 1 FROM record_history WHERE record_key=? AND note LIKE 'NCBI taxonomy ID copied%'", (STRAIN,)))

# --- a plasmid from GenBank ---------------------------------------------------------------------------------------
pi.post("/species/new", data=dict(record_type="plasmid", project_id=str(P), name="pTEST1", **STORE),
        follow_redirects=True)
PL = one("SELECT collection_id FROM organisms WHERE record_type='plasmid'")[0]
check("the plasmid page offers to fetch from GenBank", b"Fetch it from a GenBank accession" in pi.get(f"/species/{PL}").data)
r = pi.post(f"/species/{PL}/sequence/genbank", data=dict(accession="MZ000001"), follow_redirects=True)
oid = one("SELECT organism_id FROM organisms WHERE collection_id=?", (PL,))[0]
vals = {x["field_key"]: x["value"] for x in core.db().execute("SELECT * FROM record_values WHERE organism_id=?", (oid,))}
check("the sequence and features are filled from GenBank", len(vals.get("sequence", "")) == 60
      and "lacZ alpha" in vals.get("_features", "") and vals.get("_topology") == "circular")
check("...and the history names the accession", one("SELECT 1 FROM record_history WHERE record_key=? AND note LIKE "
                                                    "'Sequence loaded from GenBank MZ000001.1%'", (PL,)))
r = pi.post(f"/species/{PL}/sequence/genbank", data=dict(accession="NC_000913.3"), follow_redirects=True)
check("a whole genome is not loaded onto a record", b"too long to keep on a record" in r.data
      and len(one("SELECT value FROM record_values WHERE organism_id=? AND field_key='sequence'", (oid,))[0]) == 60)
r = pi.post(f"/species/{PL}/sequence/genbank", data=dict(accession="not an accession"), follow_redirects=True)
check("something that isn't an accession is refused", b"look like a GenBank accession" in r.data)
check("a viewer can't fetch a sequence", vee.post(f"/species/{PL}/sequence/genbank", data=dict(accession="MZ000001")).status_code == 403)

# --- switched off --------------------------------------------------------------------------------------------------
os.environ["NCBI_LOOKUPS"] = "0"
check("with lookups off the buttons are hidden", b"Look up at NCBI" not in pi.get(f"/sequences/{SEQ}").data
      and b"Fill in from NCBI" not in pi.get("/sequences/new").data and b"Fetch it from a GenBank" not in pi.get(f"/species/{PL}").data)
os.environ.pop("NCBI_LOOKUPS")

# --- export --------------------------------------------------------------------------------------------------------
z = zipfile.ZipFile(io.BytesIO(pi.get("/export").data))
check("the lab's export includes the NCBI lookups", "ncbi_checks.csv" in z.namelist()
      and b"GCF_000005845.2" in z.read("ncbi_checks.csv"))

print()
if failures:
    print(f"{len(failures)} check(s) failed:")
    for f in failures:
        print("  -", f)
    raise SystemExit(1)
print("All checks passed.")
