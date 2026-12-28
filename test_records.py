"""Tests for record types, links, custom types and the sequence tools
(records.py, seqtools.py and the routes that use them).

Run with:  python test_records.py
Uses a temporary data folder, so it never touches a real installation.
"""
import atexit
import csv
import io
import os
import shutil
import tempfile
import zipfile
from datetime import date, timedelta

_TEST_DATA = tempfile.mkdtemp(prefix="bs-records-test-")
os.environ["APP_DATA_DIR"] = _TEST_DATA
os.environ.setdefault("ADMIN_USERNAME", "superadmin")
os.environ.setdefault("ADMIN_PASSWORD", "records-test-super-1")
atexit.register(shutil.rmtree, _TEST_DATA, True)

import app as core                     # noqa: E402
import importer                        # noqa: E402
import records                         # noqa: E402
import seqtools as st                  # noqa: E402

core.app.config["TESTING"] = True
core.app.config["REQUIRE_ACTIVATION_CODE_OVERRIDE"] = False
core.init_db_if_needed()
failures = []


def check(label, condition):
    print(f"{label:66s} -> {'OK' if condition else 'FAIL'}")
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


def values_of(cid):
    conn = core.db()
    v = {r["field_key"]: r["value"] for r in conn.execute(
        "SELECT v.* FROM record_values v JOIN organisms o ON o.organism_id=v.organism_id WHERE o.collection_id=?",
        (cid,))}
    conn.close()
    return v


# --- sequence tools on their own ------------------------------------------------------
check("reverse complement, with IUPAC codes", st.revcomp("ATGCRYN") == "NRYGCAT")
check("GC content", st.gc_percent("GGCCAATT") == 50.0 and st.gc_percent("") == 0.0)
t_at, t_gc = st.tm_nn("ATATATATATTATATAATAT"), st.tm_nn("GCGCGGCCGCGGCGCCGGCG")
check("Tm rises with GC content", t_at is not None and t_gc is not None and t_gc > t_at + 20)
check("Tm of a typical 20-mer primer is in the usual range", 50 < st.tm_nn("AGAGTTTGATCCTGGCTCAG") < 64)
check("no Tm for ambiguous bases or very short oligos", st.tm_nn("AGAGTTTGATCMTGGCTCAG") is None
      and st.tm_nn("ACGT") is None)
check("a self-complementary oligo is handled", st.tm_nn("GAATTCGAATTC") is not None)

rng_seq = []
x = 12345
for _ in range(3000):                     # a fixed pseudo-random backbone with no EcoRI or BamHI site
    x = (x * 1103515245 + 12345) % (2 ** 31)
    rng_seq.append("ACGT"[(x >> 16) % 4])
backbone = "".join(rng_seq)
for site in ("GAATTC", "GGATCC"):
    backbone = backbone.replace(site, site[:3] + ("A" if site[3] != "A" else "C") + site[4:])
PRIMER = "ACCTGAGCTAGCTTGACCGT"
plasmid = backbone[:200] + "GAATTC" + backbone[200:1400] + PRIMER + backbone[1400:2500] + "GGATCC" + backbone[2500:]
check("unique cutters are found", {c["name"] for c in st.unique_cutters(plasmid)} >= {"EcoRI", "BamHI"}
      and [c for c in st.unique_cutters(plasmid) if c["name"] == "EcoRI"][0]["position"] == 201)
check("a site across the origin of a circular sequence counts",
      st.cut_positions("CGAA" + "C" * 50 + "TT", "TTCGAA", circular=True) == [55]
      and st.cut_positions("CGAA" + "C" * 50 + "TT", "TTCGAA", circular=False) == [])
hits = st.find_matches(PRIMER, plasmid)
check("search finds the exact site", len(hits) == 1 and hits[0]["start"] == 1407 and hits[0]["strand"] == 1)
check("...and the reverse complement on the other strand",
      st.find_matches(st.revcomp(PRIMER), plasmid)[0]["strand"] == -1)
mutant = PRIMER[:8] + ("A" if PRIMER[8] != "A" else "C") + PRIMER[9:]
check("one mismatch is found only when allowed", not st.find_matches(mutant, plasmid, 0)
      and st.find_matches(mutant, plasmid, 1)[0]["mismatches"] == 1)
bad3 = PRIMER[:-1] + ("A" if PRIMER[-1] != "A" else "C")
check("a mismatch at the 3' end is flagged", st.find_matches(bad3, plasmid, 1)[0]["three_prime_ok"] is False)
check("IUPAC codes in the query match", bool(st.find_matches(PRIMER[:5] + "N" + PRIMER[6:], plasmid)))
check("...and IUPAC codes in the stored sequence match too",
      bool(st.find_matches(PRIMER, plasmid[:1410] + "N" + plasmid[1411:]))
      and bool(st.find_matches(st.revcomp(PRIMER), plasmid[:1410] + "R" + plasmid[1411:])))

GENBANK = (f"LOCUS       pTEST-1               {len(plasmid)} bp    DNA     circular SYN 01-JAN-2026\n"
           "DEFINITION  Test plasmid.\n"
           "FEATURES             Location/Qualifiers\n"
           f"     source          1..{len(plasmid)}\n"
           "                     /organism=\"synthetic DNA construct\"\n"
           "     CDS             complement(300..1100)\n"
           "                     /gene=\"bla\"\n"
           "                     /label=\"AmpR\"\n"
           "     rep_origin      1600..2189\n"
           "                     /label=\"ori\"\n"
           "     promoter        join(2300..2330,2340..2400)\n"
           "                     /note=\"lac promoter for the\n"
           "                     multiple cloning site\"\n"
           "ORIGIN\n"
           + "".join(f"{i + 1:>9} " + " ".join(plasmid[i + j:i + j + 10].lower() for j in range(0, 60, 10)) + "\n"
                     for i in range(0, len(plasmid), 60))
           + "//\n")
gb = st.read_sequence_file(GENBANK)
check("GenBank: sequence, circularity and features are read", gb["sequence"].upper() == plasmid and gb["circular"]
      and [f["label"] for f in gb["features"]][:2] == ["AmpR", "ori"]
      and gb["features"][2]["label"].startswith("lac promoter for the multiple")
      and gb["features"][0]["strand"] == -1 and gb["features"][2]["start"] == 2300)
check("FASTA is read", st.read_sequence_file(">pX some text\nACGT\nACGT\n")["sequence"] == "ACGTACGT")
for text, label in (("", "empty"), (">a\nAC\n>b\nGT\n", "two sequences"), ("hello", "not a sequence file")):
    try:
        st.read_sequence_file(text)
        ok = False
    except ValueError:
        ok = True
    check(f"a bad file ({label}) gives a clear error", ok)
svg = st.plasmid_map_svg(len(plasmid), gb["features"], st.unique_cutters(plasmid), name="<pTEST>")
check("the map is an SVG with the features and the name escaped", svg.startswith("<svg") and "AmpR" in svg
      and "EcoRI" in svg and "&lt;pTEST&gt;" in svg and "<pTEST>" not in svg)

check("custom field lines are parsed", records.parse_field_lines(
    "Host species | choice | required | Mouse; Rabbit\nClone\nReceived on | date")[0]
      == [dict(key="host_species", label="Host species", kind="select", required=True, choices="Mouse\nRabbit"),
          dict(key="clone", label="Clone", kind="text", required=False, choices=""),
          dict(key="received_on", label="Received on", kind="date", required=False, choices="")])
check("...and mistakes are explained", len(records.parse_field_lines("Isotype | colour\nMethod | choice | | one")[1]) == 2)
check("sequences are cleaned: case, spaces, numbers, U to T", records.clean_sequence("  1 acgu nn\n61 ggc")
      == ("ACGTNNGGC", None) and records.clean_sequence("ACGTXZ")[1] is not None)

# --- a lab, two people, two projects ----------------------------------------------------
client().post("/signup", data=dict(lab_name="Plant and Soil Lab", username="lead", password="Lead-pass-2026xyz",
                                   full_name="Lab Lead"))
adm = client("lead", "Lead-pass-2026xyz")
for u in ("mia", "tom"):
    adm.post("/admin/users", data=dict(username=u, password="Member-pass-9876", role="user", full_name=u.title()))
mia, tom = client("mia", "Member-pass-9876"), client("tom", "Member-pass-9876")
mia.post("/projects/new", data=dict(name="Root microbiome"))
tom.post("/projects/new", data=dict(name="Tom's cloning"))
PM = one("SELECT project_id FROM projects WHERE name='Root microbiome'")[0]
PT = one("SELECT project_id FROM projects WHERE name='Tom''s cloning'")[0]
store = dict(storage_freezer="Freezer 1", storage_box="Box 3")

r = mia.get("/species/new")
check("Add record starts with a choice of type, grouped", r.status_code == 200 and b"Molecular biology" in r.data
      and b"Biological and environmental samples" in r.data and b"type=plasmid" in r.data)
r = mia.get("/species/new?type=plasmid")
check("the plasmid form asks for a name and plasmid fields, not genus or Gram stain",
      b'name="name"' in r.data and b'name="v_backbone"' in r.data and b'name="genus"' not in r.data
      and b"gram_stain" not in r.data and b"Brewing relevance" not in r.data)
r = mia.get("/species/new?type=microbial_strain")
check("the strain form keeps the microbe sections", b'name="genus"' in r.data and b"gram_stain" in r.data)
# Brewing relevance came out in 5.7: a plant line or an insect collection had no use for an
# attenuation range, and the tool is not brewing-specific.
check("...without brewing relevance", b"Brewing relevance" not in r.data)
check("an unknown type goes back to the choice", b"not available in this lab" in mia.get(
    "/species/new?type=nonsense", follow_redirects=True).data)

# every built-in type can be added
samples = {
    "plant_line": dict(genus="Arabidopsis", species="thaliana", strain="Col-0", v_genotype="Col-0", v_generation="T3",
                       v_germination_rate="96"),
    "insect_stock": dict(genus="Drosophila", species="melanogaster", strain="w1118", v_genotype="w[1118]",
                         v_rearing_temp_c="25"),
    "cell_line": dict(name="HEK293T", v_cell_species="Homo sapiens", v_passage_number="12",
                      v_mycoplasma_status="Negative", revival_interval_days="90"),
    "plasmid": dict(name="pTEST-1", v_backbone="pUC19", v_insert="none", v_resistance="Ampicillin"),
    "oligo": dict(name="TEST-F", v_sequence="acct gagc tagc ttga ccgt", v_purpose="PCR primer", v_direction="Forward"),
    "nucleic_acid": dict(name="Root DNA 1", v_kind="Genomic DNA", v_concentration_ng_ul="52,5"),
    "biological_sample": dict(name="Root, plant 4", v_sample_type="Root", v_source_organism="Zea mays"),
    "microbial_strain": dict(genus="Bacillus", species="subtilis", v_organism_group="Bacterium"),
}
ids = {}
for key, data in samples.items():
    proj = PT if key in ("plasmid", "oligo") else PM
    who = tom if proj == PT else mia
    r = who.post("/species/new", data=dict(record_type=key, project_id=str(proj), **store, **data),
                 follow_redirects=True)
    row = one("SELECT collection_id FROM organisms WHERE record_type=? ORDER BY organism_id DESC", (key,))
    ids[key] = row[0] if row else None
check("every built-in type can be added", all(ids.values()))
check("organisms get genus-species IDs, others a type code",
      ids["plant_line"] == "BS-ARATHA-001" and ids["insect_stock"] == "BS-DROMEL-001"
      and ids["plasmid"] == "BS-PLS-0001" and ids["oligo"] == "BS-OLI-0001" and ids["cell_line"] == "BS-CEL-0001")
check("type fields are stored and cleaned", values_of(ids["oligo"])["sequence"] == "ACCTGAGCTAGCTTGACCGT"
      and values_of(ids["nucleic_acid"])["concentration_ng_ul"] == "52.5"
      and values_of(ids["plant_line"])["generation"] == "T3")
check("a schedule type with a default interval is periodic", one(
    "SELECT viability_category, revival_interval_days FROM organisms WHERE collection_id=?", (ids["cell_line"],))[:]
      == ("periodic", 90))
r = mia.post("/species/new", data=dict(record_type="cell_line", project_id=str(PM), name="No species", **store),
             follow_redirects=True)
check("a missing required type field is refused and the form keeps the input",
      b"Species is required" in r.data and b'value="No species"' in r.data
      and one("SELECT 1 FROM organisms WHERE full_name='No species'") is None)
r = mia.post("/species/new", data=dict(record_type="nucleic_acid", project_id=str(PM), name="Bad", v_kind="Genomic DNA",
                                       v_a260_280="9", v_extracted_on=(date.today() + timedelta(days=3)).isoformat(),
                                       **store), follow_redirects=True)
check("numbers out of range and future dates are refused", b"at most 5" in r.data and b"in the future" in r.data)
r = tom.post("/species/new", data=dict(record_type="oligo", project_id=str(PT), name="BAD-F", v_sequence="ACGTJJ", **store),
             follow_redirects=True)
check("letters that are not DNA are refused", b"not DNA letters" in r.data)
r = tom.post("/species/new", data=dict(record_type="oligo", project_id=str(PT), name="TEST-F", v_sequence="ACGTACGTAC",
                                       **store), follow_redirects=True)
check("a second oligo with the same name is allowed, with a warning", b"already an oligo or primer called" in r.data)

# record pages
pg = mia.get(f"/species/{ids['cell_line']}").data
check("a cell line page shows its fields and its schedule, not the microbe tools",
      b"HEK293T" in pg and b"Homo sapiens" in pg and b"Mycoplasma test" in pg and b"Generate 3D model" not in pg
      and b"Gram stain" not in pg and b"Plate images" not in pg)
pg = mia.get(f"/species/{ids['microbial_strain']}").data
check("a strain page still has the microbe tools", b"Generate 3D model" in pg and b"Gram stain" in pg)
pg = tom.get(f"/species/{ids['oligo']}").data
check("an oligo page shows length, GC and Tm", b"20 nt" in pg and b"GC 55.0%" in pg and b"Tm " in pg
      and st.revcomp("ACCTGAGCTAGCTTGACCGT").encode() in pg)

# plasmid file upload, map and FASTA
up = tom.post(f"/species/{ids['plasmid']}/sequence", data=dict(seqfile=(io.BytesIO(GENBANK.encode()), "pTEST.gb")),
              content_type="multipart/form-data", follow_redirects=True)
check("a GenBank file fills the plasmid's sequence and features",
      f"Sequence saved: {len(plasmid):,} bp, 3 features".encode() in up.data
      and values_of(ids["plasmid"])["sequence"] == plasmid)
pg = tom.get(f"/species/{ids['plasmid']}").data
check("the plasmid page draws the map and lists unique cutters", b"<svg" in pg and b"AmpR" in pg
      and b"Unique cutters" in pg and b"EcoRI (201)" in pg)
bad = tom.post(f"/species/{ids['plasmid']}/sequence", data=dict(seqfile=(io.BytesIO(b"not a file"), "x.txt")),
               content_type="multipart/form-data", follow_redirects=True)
check("a file that is not GenBank or FASTA is refused, sequence unchanged", b"was not changed" in bad.data
      and len(values_of(ids["plasmid"])["sequence"]) == len(plasmid))
big = tom.post(f"/species/{ids['plasmid']}/sequence",
               data=dict(seqfile=(io.BytesIO(b">x\n" + b"A" * (2 * 1024 * 1024 + 10)), "big.fa")),
               content_type="multipart/form-data", follow_redirects=True)
check("a file over 2 MB is refused", b"larger than 2 MB" in big.data)
fa = tom.get(f"/species/{ids['plasmid']}/sequence.fasta")
check("the sequence downloads as FASTA", fa.status_code == 200 and fa.data.startswith(f">{ids['plasmid']} pTEST-1".encode())
      and len(fa.data.decode().split("\n")[1]) == 70)
check("records without a sequence have no FASTA", tom.get(f"/species/{ids['cell_line']}/sequence.fasta").status_code == 404)
check("a cell line has no sequence upload", mia.post(f"/species/{ids['cell_line']}/sequence",
                                                     data=dict(seqfile=(io.BytesIO(b">x\nACGT"), "x.fa")),
                                                     content_type="multipart/form-data").status_code == 404)

# sequence search
r = tom.get(f"/sequence-search?q={PRIMER}")
check("search finds the oligo and the plasmid it sits in", ids["plasmid"].encode() in r.data
      and ids["oligo"].encode() in r.data)
r = tom.get(f"/sequence-search?q={st.revcomp(mutant)}&mismatches=1")
check("...on the other strand with a mismatch", ids["plasmid"].encode() in r.data and b"reverse" in r.data
      and b"1 mismatch" in r.data)
check("short queries are refused", b"at least 8 bases" in tom.get("/sequence-search?q=ACGT").data)
check("Mia cannot find Tom's plasmid", ids["plasmid"].encode() not in mia.get(f"/sequence-search?q={PRIMER}").data)

# links
r = mia.post(f"/species/{ids['nucleic_acid']}/links", data=dict(link_relation="extracted_from",
                                                                 link_to=ids["biological_sample"]), follow_redirects=True)
check("records can be linked", b"Linked." in r.data and b"Extracted from" in r.data)
check("the other record shows the link from its side", b"Extracts" in mia.get(f"/species/{ids['biological_sample']}").data
      and ids["nucleic_acid"].encode() in mia.get(f"/species/{ids['biological_sample']}").data)
r = mia.post(f"/species/{ids['nucleic_acid']}/links", data=dict(link_relation="made_with", link_to=ids["plasmid"]),
             follow_redirects=True)
check("you cannot link to a record you cannot open", b"that you can see" in r.data
      and one("SELECT COUNT(*) FROM record_links WHERE from_id=(SELECT organism_id FROM organisms WHERE collection_id=?)",
              (ids["nucleic_acid"],))[0] == 1)
tom.post(f"/species/{ids['plasmid']}/links", data=dict(link_relation="related", link_to=ids["oligo"]))
adm.post(f"/species/{ids['microbial_strain']}/links", data=dict(link_relation="made_with", link_to=ids["plasmid"]))
pg = mia.get(f"/species/{ids['microbial_strain']}").data
check("a link to a hidden record says so without naming it", b"a record in a project you don't have access to" in pg
      and b"pTEST-1" not in pg)
r = tom.post(f"/species/{ids['plasmid']}/delete", follow_redirects=True)
check("a record others link to is not deleted", b"Remove those links first" in r.data
      and one("SELECT 1 FROM organisms WHERE collection_id=?", (ids["plasmid"],)) is not None)
link_id = one("SELECT link_id FROM record_links WHERE relation='related'")[0]
check("a viewer-less stranger cannot remove a link", mia.post(f"/species/{ids['plasmid']}/links/{link_id}/delete").status_code == 404)
tom.post(f"/species/{ids['plasmid']}/links/{link_id}/delete")
check("the owner can remove a link", one("SELECT 1 FROM record_links WHERE link_id=?", (link_id,)) is None)
r = mia.get(f"/species/new?type=microbial_strain&link_to={ids['biological_sample']}&link_relation=isolated_from")
check("'add an isolate' pre-fills the link", ids["biological_sample"].encode() in r.data)

# catalog, labels, edit
r = mia.get("/catalog?kind=cat:organisms")
check("the catalog filters by group of types", ids["cell_line"].encode() in r.data and ids["plant_line"].encode() in r.data
      and ids["nucleic_acid"].encode() not in r.data)
r = mia.get("/catalog?kind=cell_line")
check("...and by one type", ids["cell_line"].encode() in r.data and ids["plant_line"].encode() not in r.data)
check("search reaches type fields", ids["biological_sample"].encode() in mia.get("/catalog?q=zea mays").data)
check("the catalog shows each record's type", b"Cell line" in mia.get("/catalog").data)
lab = mia.get(f"/labels/print?cid={ids['cell_line']}&cid={ids['plant_line']}").data
check("labels carry the type's label lines", b"Negative" in lab and b"T3" in lab)
r = mia.post(f"/species/{ids['cell_line']}/edit", data=dict(name="HEK293T (lab stock)", v_cell_species="Homo sapiens",
                                                             v_passage_number="15", revival_interval_days="60"),
             follow_redirects=True)
check("editing changes the name and type fields", one("SELECT full_name FROM organisms WHERE collection_id=?",
                                                       (ids["cell_line"],))[0] == "HEK293T (lab stock)"
      and values_of(ids["cell_line"])["passage_number"] == "15"
      and values_of(ids["cell_line"])["mycoplasma_status"] == "Negative")
r = mia.post(f"/species/{ids['cell_line']}/edit", data=dict(name="HEK293T", v_cell_species=""), follow_redirects=True)
check("an edit that empties a required field is refused", r.status_code == 400
      and values_of(ids["cell_line"])["cell_species"] == "Homo sapiens")
conn = core.db()
conn.execute("UPDATE organisms SET last_revival_date=? WHERE collection_id=?",
             ((date.today() - timedelta(days=70)).isoformat(), ids["cell_line"]))
conn.commit()
conn.close()
check("an overdue mycoplasma test shows with the other due checks", ids["cell_line"].encode() in mia.get("/revivals").data)
r = mia.post(f"/species/{ids['cell_line']}/log-revival", data=dict(revival_date=date.today().isoformat(),
                                                                    growth_success="pass"), follow_redirects=True)
check("logging the test clears it", ids["cell_line"].encode() not in mia.get("/revivals").data)

# custom record types
check("only an administrator manages record types", mia.get("/admin/record-types").status_code in (302, 403)
      and mia.post("/admin/record-types", data=dict(label="X", code="XX")).status_code in (302, 403))
r = adm.post("/admin/record-types", data=dict(label="Antibody", code="ant", category="molecular",
                                              fields="Host species | choice | required | Mouse; Rabbit; Goat\nClone\n"
                                                     "Dilution for western blot\nReceived on | date",
                                              schedule_label="", schedule_days=""), follow_redirects=True)
check("an administrator adds a custom type", b"Added the record type" in r.data)
r = adm.post("/admin/record-types", data=dict(label="Antibody 2", code="PLS", fields="Clone"), follow_redirects=True)
check("a built-in ID code cannot be reused", b"already used by a built-in type" in r.data)
check("the new type is offered to everyone in the lab", b"Antibody" in mia.get("/species/new").data)
r = mia.post("/species/new", data=dict(record_type="c_antibody", project_id=str(PM), name="Anti-GFP", v_host_species="rabbit",
                                       v_clone="polyclonal", **store), follow_redirects=True)
ab = one("SELECT collection_id FROM organisms WHERE record_type='c_antibody'")
check("a record of the custom type is saved with its fields", ab is not None and ab[0] == "BS-ANT-0001"
      and values_of(ab[0])["host_species"] == "Rabbit")
r = mia.post("/species/new", data=dict(record_type="c_antibody", project_id=str(PM), name="Anti-X", v_host_species="Llama",
                                       **store), follow_redirects=True)
check("a choice outside the list is refused", b"from the list" in r.data)
adm.post("/admin/record-types/c_antibody/fields", data=dict(fields="Isotype | choice | | IgG; IgM"))
check("fields can be added to a custom type later", b'name="v_isotype"' in mia.get("/species/new?type=c_antibody").data)
r = adm.post("/admin/record-types/c_antibody/delete", follow_redirects=True)
check("a type with records cannot be deleted", b"cannot be deleted" in r.data)
adm.post("/admin/record-types/insect_stock/toggle")
check("a hidden built-in type leaves the Add page", b"type=insect_stock" not in mia.get("/species/new").data
      and b"not available" in mia.get("/species/new?type=insect_stock", follow_redirects=True).data)
check("...but its records still open", mia.get(f"/species/{ids['insect_stock']}").status_code == 200)
adm.post("/admin/record-types/insect_stock/toggle")
check("...and it can be shown again", b"type=insect_stock" in mia.get("/species/new").data)

# import: plasmids and primers from one sheet
CSV = ("Record type,Name,Backbone,Selection,Sequence,Purpose,Freezer,Box\n"
       "Plasmid,pIMPORT-1,pET-28a(+),Kanamycin,,,Freezer 2,Box P\n"
       "Oligos,IMP-F,,,AGCTAGCTAGGATCCTTAGC,PCR primer,Freezer 2,Box O\n"
       "Oligo or primer,IMP-R,,,GCTAAGGATCCTAGCTAGCT,Something odd,Freezer 2,Box O\n"
       "Fridge magnet,Whatever,,,,,,\n").encode()
r = adm.post("/admin/import", data=dict(file=(io.BytesIO(CSV), "mixed.csv")), content_type="multipart/form-data")
url = r.headers["Location"]
pv = adm.get(url).data
check("the import preview maps the type and its fields", b'selected>Record type' in pv.replace(b"\n", b" ").replace(b"  ", b" ")
      and b"Backbone (Plasmid)" in pv)
check("an unknown type is an error on its row", b"is not a record type in this lab" in pv)
types = {t["key"]: t for t in records.all_types(core.db(), one("SELECT tenant_id FROM users WHERE username='lead'")[0])}
hdr, rows = importer.parse_file("mixed.csv", CSV)
mapping = importer.auto_map(hdr, None, importer.type_field_targets(types))
form = {f"map_{i}": k for i, k in enumerate(mapping) if k}
r = adm.post(url, data={"action": "commit", "row": ["2", "3", "4", "5"], "project_id": str(PM), **form},
             follow_redirects=True)
check("rows of different types import together", b"Imported 3 records" in r.data)
p = one("SELECT collection_id FROM organisms WHERE full_name='pIMPORT-1'")
o = one("SELECT collection_id FROM organisms WHERE full_name='IMP-F'")
check("each got its type's ID and fields", p[0].startswith("BS-PLS-") and o[0].startswith("BS-OLI-")
      and values_of(p[0])["backbone"] == "pET-28a(+)" and values_of(o[0])["sequence"] == "AGCTAGCTAGGATCCTTAGC")
check("a bad choice is left blank with a warning, not lost rows",
      "purpose" not in values_of(one("SELECT collection_id FROM organisms WHERE full_name='IMP-R'")[0]))

# export
z = zipfile.ZipFile(io.BytesIO(adm.get("/export").data))
names = set(z.namelist())
check("the export has one sheet per record type", {"records_plasmid.csv", "records_oligo.csv", "records_cell_line.csv",
                                                    "records_c_antibody.csv"} <= names)
rows = list(csv.reader(io.StringIO(z.read("records_cell_line.csv").decode())))
check("...with the type's fields as columns", "Passage number" in rows[0] and "15" in rows[1])
flat = list(csv.reader(io.StringIO(z.read("catalog_flat.csv").decode())))
check("the flat catalog carries record_type and field columns", "record_type" in flat[0] and "passage_number" in flat[0]
      and "backbone" in flat[0])

# other labs
client().post("/signup", data=dict(lab_name="Elsewhere", username="other", password="Other-pass-2026xyz"))
oth = client("other", "Other-pass-2026xyz")
check("another lab cannot open, search or label these records", oth.get(f"/species/{ids['plasmid']}").status_code == 404
      and ids["plasmid"].encode() not in oth.get(f"/sequence-search?q={PRIMER}").data
      and oth.get(f"/species/{ids['plasmid']}/sequence.fasta").status_code == 404
      and b"Antibody" not in oth.get("/species/new").data)
check("...or link to them", b"that you can see" in oth.post("/species/new", data=dict(
    record_type="oligo", name="X-F", v_sequence="ACGTACGTAC", link_relation="related", link_to=ids["plasmid"],
    project_id=str(one("SELECT project_id FROM projects WHERE tenant_id=(SELECT tenant_id FROM users WHERE username='other')")[0]),
    **store), follow_redirects=True).data)

print()
if failures:
    print(f"{len(failures)} check(s) FAILED:")
    for f in failures:
        print("  -", f)
    raise SystemExit(1)
print("All checks passed.")
