"""Record types: what kinds of stock BenchStock keeps, and the fields of each.

Every record is a row in the organisms table (the name is historical) with a
record_type. The columns that every record has stay there: ID, name, project,
storage position, data category, source, notes, maintenance schedule. Fields
that belong to one type live in record_values, one row per field, so a type can
be added or extended without changing the database.

Built-in types are defined in this file. A lab administrator can add custom
types with their own fields (record_types and record_type_fields tables), and
can hide built-in types the lab does not use.

Organism types (microbial strain, plant line, insect stock) are named by genus
and species; other types by a name. Only microbial strains show the microbe
tools: Gram stain, plate photos, colony analysis, 3D models and brewing notes.
"""
import json
import re
from datetime import date, datetime

CATEGORIES = [
    ("organisms", "Organisms and cell lines"),
    ("molecular", "Molecular biology"),
    ("samples", "Biological and environmental samples"),
    ("other", "Other"),
]

BIOSAFETY = ["BSL-1", "BSL-2", "BSL-3", "BSL-4", "Not assessed"]
GM_STATUS = ["Not genetically modified", "Genetically modified", "Genome edited, no transgene", "Not known"]


def F(key, label, kind="text", required=False, choices=None, help=None, placeholder=None, minimum=None,
      maximum=None, unit=None, summary=False, label_line=False):
    """One field of a record type. summary: shown in the catalog; label_line:
    printed on the tube label."""
    return dict(key=key, label=label, kind=kind, required=required, choices=choices or [], help=help,
                placeholder=placeholder, minimum=minimum, maximum=maximum, unit=unit, summary=summary,
                label_line=label_line)


BUILTIN_TYPES = [
    dict(key="microbial_strain", label="Microbial strain", category="organisms", naming="organism",
         code=None, strain_label="Strain", microbe_tools=True,
         schedule=("Revival", None), plural="Microbial strains",
         description="Bacteria, archaea, yeasts, filamentous fungi and other microbes.",
         fields=[
             F("organism_group", "Group", "select", choices=["Bacterium", "Archaeon", "Yeast", "Filamentous fungus",
                                                              "Microalga", "Protist", "Bacteriophage or virus", "Other"],
               summary=True),
             F("biosafety_level", "Biosafety level", "select", choices=BIOSAFETY),
             F("gm_status", "Genetic modification", "select", choices=GM_STATUS),
             F("genotype", "Genotype", placeholder="e.g. MATa his3Δ1 leu2Δ0, or ΔlacZ"),
         ]),
    dict(key="plant_line", label="Plant line", category="organisms", naming="organism", code=None,
         strain_label="Line, cultivar or accession", microbe_tools=False,
         schedule=("Germination test", 365), plural="Plant lines",
         description="Seed stocks of accessions, cultivars, mutants and transgenic lines.",
         fields=[
             F("genotype", "Genotype", placeholder="e.g. Col-0; atg5-1 (SALK_020601)", summary=True, label_line=True),
             F("generation", "Generation", placeholder="e.g. T3, F2, M2", summary=True, label_line=True),
             F("seed_lot", "Seed lot"),
             F("harvest_date", "Harvest date", "date"),
             F("germination_rate", "Germination at last test", "number", minimum=0, maximum=100, unit="%"),
             F("selection_marker", "Selection marker", placeholder="e.g. Kanamycin, BASTA"),
             F("stock_centre_id", "Stock centre ID", placeholder="e.g. NASC N6000, ABRC CS70000"),
             F("gm_status", "Genetic modification", "select", choices=GM_STATUS),
             F("growth_conditions", "Growth conditions", placeholder="e.g. 22 °C, 16 h light"),
         ]),
    dict(key="insect_stock", label="Insect stock", category="organisms", naming="organism", code=None,
         strain_label="Line or strain", microbe_tools=False,
         schedule=("Transfer to fresh food", 14), plural="Insect stocks",
         description="Drosophila and other insect lines kept in culture.",
         fields=[
             F("genotype", "Genotype", placeholder="e.g. w[1118]; P{UAS-GFP}attP2", summary=True, label_line=True),
             F("stock_centre_id", "Stock centre ID", placeholder="e.g. BDSC 5905, VDRC 60000"),
             F("rearing_temp_c", "Rearing temperature", "number", unit="°C", minimum=0, maximum=40),
             F("food_medium", "Food or medium"),
             F("stage_kept", "Stage kept", "select", choices=["Mixed", "Eggs", "Larvae", "Pupae", "Adults"]),
             F("gm_status", "Genetic modification", "select", choices=GM_STATUS),
             F("biosafety_level", "Containment level", "select", choices=BIOSAFETY),
         ]),
    dict(key="cell_line", label="Cell line", category="organisms", naming="name", code="CEL",
         microbe_tools=False, schedule=("Mycoplasma test", 90), plural="Cell lines",
         description="Animal, human, insect and plant cell lines.",
         fields=[
             F("cell_species", "Species", required=True, placeholder="e.g. Homo sapiens", summary=True),
             F("tissue", "Tissue or cell type", placeholder="e.g. cervix, epithelial"),
             F("disease", "Disease", placeholder="e.g. adenocarcinoma, or none"),
             F("sex", "Sex of donor", "select", choices=["Female", "Male", "Mixed", "Not known", "Not applicable"]),
             F("culture_type", "Growth", "select", choices=["Adherent", "Suspension", "Mixed"]),
             F("culture_medium", "Culture medium", placeholder="e.g. DMEM + 10% FBS"),
             F("passage_number", "Passage number", "integer", minimum=0, summary=True, label_line=True),
             F("split_ratio", "Split ratio", placeholder="e.g. 1:4 twice a week"),
             F("mycoplasma_status", "Mycoplasma", "select", choices=["Negative", "Positive", "Not tested"],
               summary=True, label_line=True),
             F("mycoplasma_tested_on", "Mycoplasma tested on", "date"),
             F("authentication", "Authentication", placeholder="e.g. STR profile 2026-03, matches ATCC"),
             F("source_id", "Collection ID", placeholder="e.g. ATCC CCL-2, Cellosaurus CVCL_0030"),
             F("biosafety_level", "Biosafety level", "select", choices=BIOSAFETY),
             F("gm_status", "Genetic modification", "select", choices=GM_STATUS),
         ]),
    dict(key="plasmid", label="Plasmid", category="molecular", naming="name", code="PLS", microbe_tools=False,
         schedule=None, plural="Plasmids", sequence_field="sequence",
         description="Plasmids and vectors, with their sequence and map.",
         fields=[
             F("backbone", "Backbone", placeholder="e.g. pUC19, pET-28a(+)", summary=True),
             F("insert", "Insert", placeholder="e.g. GFP, or none", summary=True, label_line=True),
             F("vector_type", "Use", "select", choices=["Cloning", "Bacterial expression", "Mammalian expression",
                                                        "Yeast expression", "Plant expression", "Insect expression",
                                                        "Lentiviral or retroviral", "CRISPR", "Reporter", "Other"]),
             F("resistance", "Selection", placeholder="e.g. Ampicillin; Kanamycin", summary=True, label_line=True),
             F("host_strain", "Kept in", placeholder="e.g. E. coli DH5α"),
             F("copy_number", "Copy number", "select", choices=["High", "Low", "Not known"]),
             F("promoter", "Promoter"),
             F("fusion_tags", "Tags or fusions", placeholder="e.g. His6, FLAG"),
             F("sequence", "Sequence", "sequence", help="Paste DNA, or upload a GenBank or FASTA file on the record page."),
             F("sequence_verified", "Sequence verified", "select", choices=["Yes, whole plasmid", "Yes, insert only",
                                                                           "No"]),
             F("addgene_id", "Addgene ID", "integer", minimum=1),
             F("reference", "Reference or source", placeholder="e.g. a DOI, or the lab it came from"),
         ]),
    dict(key="oligo", label="Oligo or primer", category="molecular", naming="name", code="OLI", microbe_tools=False,
         schedule=None, plural="Oligos and primers", sequence_field="sequence",
         description="Primers, probes, guide RNAs and other oligonucleotides.",
         fields=[
             F("sequence", "Sequence (5'→3')", "sequence", required=True, summary=True, label_line=True,
               help="DNA letters and IUPAC codes. Put modifications in their own fields."),
             F("purpose", "Purpose", "select", choices=["PCR primer", "qPCR primer", "qPCR probe", "Sequencing primer",
                                                       "Guide RNA", "Cloning or Gibson", "Mutagenesis", "Other"],
               summary=True),
             F("target", "Target", placeholder="e.g. 16S rRNA V4, or GFP"),
             F("direction", "Direction", "select", choices=["Forward", "Reverse", "Not applicable"]),
             F("partner", "Paired with", placeholder="ID of the other primer"),
             F("five_prime_mod", "5' modification", placeholder="e.g. FAM, phosphate"),
             F("three_prime_mod", "3' modification", placeholder="e.g. BHQ1"),
             F("purification", "Purification", "select", choices=["Desalted", "Cartridge", "HPLC", "PAGE"]),
             F("scale_nmol", "Synthesis scale", "number", unit="nmol", minimum=0),
             F("stock_um", "Stock concentration", "number", unit="µM", minimum=0, label_line=True),
             F("supplier_order", "Supplier and order number"),
         ]),
    dict(key="nucleic_acid", label="DNA or RNA extract", category="molecular", naming="name", code="EXT",
         microbe_tools=False, schedule=None, plural="DNA and RNA extracts",
         description="Genomic DNA, RNA, cDNA, PCR products and other nucleic acid preparations.",
         fields=[
             F("kind", "Kind", "select", required=True,
               choices=["Genomic DNA", "Plasmid DNA", "Total RNA", "mRNA", "cDNA", "PCR product",
                        "Metagenomic DNA", "Other"], summary=True, label_line=True),
             F("concentration_ng_ul", "Concentration", "number", unit="ng/µL", minimum=0, summary=True,
               label_line=True),
             F("a260_280", "A260/280", "number", minimum=0, maximum=5),
             F("a260_230", "A260/230", "number", minimum=0, maximum=5),
             F("volume_ul", "Volume", "number", unit="µL", minimum=0),
             F("method", "Extraction method",
               help="Phenol-chloroform, CTAB, magnetic beads, a kit, and so on."),
             # A kit is the commonest reason two extracts of the same material differ,
             # and the lot number is what a troubleshooting lab asks for first.
             F("kit_name", "Kit name", placeholder="e.g. DNeasy Blood & Tissue"),
             F("kit_supplier", "Kit supplier", placeholder="e.g. Qiagen"),
             F("kit_catalogue", "Catalogue number", placeholder="e.g. 69504"),
             F("kit_lot", "Kit lot number"),
             F("extracted_on", "Extracted on", "date", label_line=True),
             F("extracted_by", "Extracted by"),
         ]),
    dict(key="biological_sample", label="Biological sample", category="samples", naming="name", code="BIO",
         microbe_tools=False, schedule=None, plural="Biological samples",
         description="Tissues, plant material, insect specimens, blood and other material from organisms.",
         fields=[
             F("sample_type", "Sample type", "select", required=True,
               choices=["Tissue", "Leaf", "Root", "Seed", "Flower", "Fruit", "Whole organism", "Insect specimen",
                        "Blood", "Serum or plasma", "Swab", "Culture supernatant", "Other"], summary=True,
               label_line=True),
             F("source_organism", "Organism", placeholder="e.g. Zea mays", summary=True),
             F("tissue", "Tissue or part"),
             F("developmental_stage", "Developmental stage", placeholder="e.g. V6, third-instar larva"),
             F("collection_date", "Collection date", "date", label_line=True),
             F("collected_by", "Collected by"),
             F("collection_site", "Where collected"),
             F("preserved_in", "Preservation", "select",
               choices=["Frozen -80 °C", "Liquid nitrogen", "Ethanol", "RNAlater", "Formalin", "Dried", "Fresh",
                        "Other"]),
             F("quantity", "Quantity", placeholder="e.g. 3 leaves, 200 mg"),
             F("ethics_or_permit", "Ethics or permit reference",
               help="A reference number only. Never put names or other personal details of donors here."),
         ]),
    dict(key="environmental_sample", label="Environmental sample", category="samples", naming="name", code="ENV",
         microbe_tools=False, schedule=None, plural="Environmental samples", mixs=True,
         description="Soil, water, sediment, air and other environmental samples, with MIxS fields for NCBI.",
         fields=[
             F("env_package", "MIxS package", "select",
               choices=["soil", "water", "sediment", "host-associated", "plant-associated", "air",
                        "built environment", "wastewater/sludge", "microbial mat/biofilm",
                        "miscellaneous natural or artificial environment"], summary=True),
             F("collection_date", "Collection date (MIxS)", placeholder="2026-05-12", summary=True, label_line=True),
             F("geo_loc_name", "Geographic location (MIxS)", placeholder="United Kingdom:England, Oxford",
               summary=True),
             F("lat_lon", "Latitude and longitude (MIxS)", placeholder="51.7520 -1.2577"),
             F("env_broad_scale", "Broad-scale environment (MIxS)", placeholder="cropland biome [ENVO:01000245]"),
             F("env_local_scale", "Local environment (MIxS)", placeholder="agricultural field [ENVO:00000114]"),
             F("env_medium", "Environmental medium (MIxS)", placeholder="bulk soil [ENVO:00005802]"),
             F("depth", "Depth", placeholder="0.1 m"),
             F("elev", "Elevation", placeholder="62 m"),
             F("alt", "Altitude", placeholder="10 m"),
             F("host", "Host", placeholder="Zea mays"),
             F("env_temp", "Temperature", placeholder="12 °C"),
             F("ph", "pH", placeholder="6.8"),
             F("salinity", "Salinity", placeholder="35 psu"),
             F("samp_collect_device", "Collection device or method", placeholder="soil corer"),
             F("samp_mat_process", "Processing", placeholder="sieved 2 mm"),
             F("samp_size", "Amount collected", placeholder="50 g"),
             F("collected_by", "Collected by"),
         ]),
]
BUILTIN = {t["key"]: t for t in BUILTIN_TYPES}
DEFAULT_TYPE = "microbial_strain"

FIELD_KINDS = [("text", "Short text"), ("longtext", "Long text"), ("number", "Number"), ("integer", "Whole number"),
               ("date", "Date"), ("select", "Choice from a list"), ("sequence", "DNA sequence")]

SCHEMA = """
CREATE TABLE IF NOT EXISTS record_values (
    organism_id  INTEGER NOT NULL REFERENCES organisms(organism_id) ON DELETE CASCADE,
    field_key    TEXT NOT NULL,
    value        TEXT,
    PRIMARY KEY (organism_id, field_key)
);
CREATE TABLE IF NOT EXISTS record_types (
    type_id        INTEGER PRIMARY KEY,
    tenant_id      INTEGER NOT NULL,
    key            TEXT NOT NULL,
    label          TEXT NOT NULL,
    category       TEXT NOT NULL DEFAULT 'other',
    code           TEXT NOT NULL,
    naming         TEXT NOT NULL DEFAULT 'name',
    description    TEXT,
    schedule_label TEXT,
    schedule_days  INTEGER,
    active         INTEGER NOT NULL DEFAULT 1,
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (tenant_id, key),
    UNIQUE (tenant_id, code)
);
CREATE TABLE IF NOT EXISTS record_type_fields (
    field_id   INTEGER PRIMARY KEY,
    type_id    INTEGER NOT NULL REFERENCES record_types(type_id) ON DELETE CASCADE,
    key        TEXT NOT NULL,
    label      TEXT NOT NULL,
    kind       TEXT NOT NULL,
    required   INTEGER NOT NULL DEFAULT 0,
    choices    TEXT,
    help       TEXT,
    position   INTEGER NOT NULL DEFAULT 0,
    UNIQUE (type_id, key)
);
CREATE TABLE IF NOT EXISTS hidden_record_types (
    tenant_id  INTEGER NOT NULL,
    type_key   TEXT NOT NULL,
    PRIMARY KEY (tenant_id, type_key)
);
CREATE TABLE IF NOT EXISTS record_links (
    link_id     INTEGER PRIMARY KEY,
    tenant_id   INTEGER NOT NULL,
    from_id     INTEGER NOT NULL REFERENCES organisms(organism_id) ON DELETE CASCADE,
    to_id       INTEGER NOT NULL REFERENCES organisms(organism_id) ON DELETE CASCADE,
    relation    TEXT NOT NULL,
    note        TEXT,
    created_by  TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (from_id, to_id, relation)
);
CREATE INDEX IF NOT EXISTS idx_record_links_to ON record_links(to_id);
"""

# relation key: (how it reads from the record that has it, how it reads from the other end)
RELATIONS = {
    "derived_from": ("Derived from", "Source of"),
    "isolated_from": ("Isolated from", "Isolates"),
    "extracted_from": ("Extracted from", "Extracts"),
    "contains": ("Contains", "Found in"),
    "made_with": ("Made with", "Used to make"),
    "related": ("Related to", "Related to"),
}


def ensure_schema(conn):
    conn.executescript(SCHEMA)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(organisms)")]
    if cols and "record_type" not in cols:
        conn.execute(f"ALTER TABLE organisms ADD COLUMN record_type TEXT NOT NULL DEFAULT '{DEFAULT_TYPE}'")
    conn.commit()


# --------------------------------------------------------------------------- #
# Looking up types
# --------------------------------------------------------------------------- #
def _custom_type(row, fields):
    return dict(key=row["key"], label=row["label"], category=row["category"], naming=row["naming"],
                code=row["code"], microbe_tools=False, custom=True, type_id=row["type_id"],
                strain_label="Line or strain",
                schedule=(row["schedule_label"], row["schedule_days"]) if row["schedule_label"] else None,
                plural=row["label"], description=row["description"] or "", active=bool(row["active"]),
                fields=[F(f["key"], f["label"], f["kind"], bool(f["required"]),
                          [c.strip() for c in (f["choices"] or "").splitlines() if c.strip()], f["help"])
                        for f in fields])


def all_types(conn, tenant_id, include_hidden=False):
    """Built-in types first, then the lab's custom types, in category order."""
    hidden = {r[0] for r in conn.execute("SELECT type_key FROM hidden_record_types WHERE tenant_id=?", (tenant_id,))}
    out = []
    for t in BUILTIN_TYPES:
        if include_hidden or t["key"] not in hidden:
            out.append(dict(t, custom=False, hidden=t["key"] in hidden))
    for row in conn.execute("SELECT * FROM record_types WHERE tenant_id=? ORDER BY label", (tenant_id,)):
        if not row["active"] and not include_hidden:
            continue
        fields = conn.execute("SELECT * FROM record_type_fields WHERE type_id=? ORDER BY position, field_id",
                              (row["type_id"],)).fetchall()
        out.append(dict(_custom_type(row, fields), hidden=not row["active"]))
    order = {c: i for i, (c, _) in enumerate(CATEGORIES)}
    return sorted(out, key=lambda t: order.get(t["category"], 99))


def get_type(conn, tenant_id, key):
    """The type with this key for this lab (hidden types included, so existing
    records still open), or the default type."""
    if key in BUILTIN:
        return dict(BUILTIN[key], custom=False)
    if key:
        row = conn.execute("SELECT * FROM record_types WHERE tenant_id=? AND key=?", (tenant_id, key)).fetchone()
        if row is not None:
            fields = conn.execute("SELECT * FROM record_type_fields WHERE type_id=? ORDER BY position, field_id",
                                  (row["type_id"],)).fetchall()
            return _custom_type(row, fields)
    return dict(BUILTIN[DEFAULT_TYPE], custom=False)


def in_sentence(label):
    """A type label for the middle of a sentence: "plant line", but "DNA or
    RNA extract" keeps its capitals."""
    if not label:
        return label
    return label if label[:2].isupper() else label[0].lower() + label[1:]


def type_labels(conn, tenant_id):
    return {t["key"]: t["label"] for t in all_types(conn, tenant_id, include_hidden=True)}


# --------------------------------------------------------------------------- #
# Values
# --------------------------------------------------------------------------- #
IUPAC = set("ACGTURYSWKMBDHVN")
DATE_RX = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def clean_sequence(raw):
    """Upper-case DNA letters, with spaces, numbers and line breaks (as in a
    GenBank ORIGIN block) removed. Returns (sequence, error)."""
    text = re.sub(r"[\s\d/]+", "", raw or "").upper()
    if text.startswith(">"):
        return None, "Paste the sequence without its FASTA header line, or upload the file on the record page."
    bad = sorted(set(text) - IUPAC)
    if bad:
        return None, f"The sequence contains characters that are not DNA letters or IUPAC codes: {' '.join(bad[:8])}."
    return text.replace("U", "T") or None, None


def check_value(field, raw):
    """(clean value or None, error or None) for one field."""
    v = (raw or "").strip()
    if not v:
        return None, (f"{field['label']} is required." if field["required"] else None)
    kind = field["kind"]
    if kind == "sequence":
        return clean_sequence(v)
    if kind in ("number", "integer"):
        try:
            num = int(v) if kind == "integer" else float(v.replace(",", "."))
        except ValueError:
            return None, f"{field['label']} must be {'a whole number' if kind == 'integer' else 'a number'}."
        if field.get("minimum") is not None and num < field["minimum"]:
            return None, f"{field['label']} must be at least {field['minimum']:g}."
        if field.get("maximum") is not None and num > field["maximum"]:
            return None, f"{field['label']} must be at most {field['maximum']:g}."
        return (str(num) if kind == "integer" else f"{num:g}"), None
    if kind == "date":
        if not DATE_RX.match(v):
            return None, f"Write {field['label'].lower()} as YYYY-MM-DD."
        try:
            when = datetime.strptime(v, "%Y-%m-%d").date()
        except ValueError:
            return None, f"{field['label']} is not a real date."
        if when > date.today():
            return None, f"{field['label']} is in the future."
        return v, None
    if kind == "select":
        for c in field["choices"]:
            if v.lower() == c.lower():
                return c, None
        return None, f"Choose {field['label'].lower()} from the list."
    limit = 5000 if kind == "longtext" else 500
    return v[:limit], None


def check_values(rtype, form, keep_missing=False):
    """Check every field of a type against a submitted form. Returns
    (values dict, errors, warnings). With keep_missing, fields absent from the
    form are left out of the result (so a partial form changes nothing)."""
    values, errors, warnings = {}, [], []
    for f in rtype["fields"]:
        name = "v_" + f["key"]
        if keep_missing and name not in form:
            continue
        val, err = check_value(f, form.get(name))
        if err:
            errors.append(err)
        else:
            values[f["key"]] = val
    if rtype.get("mixs"):
        import genomics
        mixs_form = {k: (values.get(k) or "") for k in values}
        mixs_form["temp"] = mixs_form.pop("env_temp", "")
        mixs_form["samp_name"] = form.get("name") or "x"
        e, w = genomics.sample_problems(mixs_form)
        errors += [x for x in e if "sample a name" not in x]
        warnings += w
    return values, errors, warnings


def save_values(conn, organism_id, values):
    for key, val in values.items():
        if val is None:
            conn.execute("DELETE FROM record_values WHERE organism_id=? AND field_key=?", (organism_id, key))
        else:
            conn.execute("INSERT INTO record_values (organism_id, field_key, value) VALUES (?,?,?) "
                         "ON CONFLICT(organism_id, field_key) DO UPDATE SET value=excluded.value",
                         (organism_id, key, val))


def get_values(conn, organism_id):
    return {r["field_key"]: r["value"] for r in
            conn.execute("SELECT field_key, value FROM record_values WHERE organism_id=?", (organism_id,))}


def values_for_many(conn, organism_ids):
    """{organism_id: {key: value}} for a list of records, in one query per 500."""
    out = {}
    ids = list(organism_ids)
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        q = ",".join("?" * len(chunk))
        for r in conn.execute(f"SELECT organism_id, field_key, value FROM record_values WHERE organism_id IN ({q})",
                              chunk):
            out.setdefault(r["organism_id"], {})[r["field_key"]] = r["value"]
    return out


def summary(rtype, values, limit=3):
    """A short line describing a record, from its summary fields."""
    parts = []
    for f in rtype["fields"]:
        if f.get("summary") and values.get(f["key"]):
            v = values[f["key"]]
            if f["kind"] == "sequence":
                v = (v[:24] + "…") if len(v) > 24 else v
            parts.append(f"{v} {f['unit']}" if f.get("unit") else v)
        if len(parts) >= limit:
            break
    return " · ".join(parts)


def label_lines(rtype, values, limit=2):
    out = []
    for f in rtype["fields"]:
        if f.get("label_line") and values.get(f["key"]):
            v = values[f["key"]]
            if f["kind"] == "sequence":
                v = (v[:22] + "…") if len(v) > 22 else v
            out.append(f"{v} {f['unit']}" if f.get("unit") else v)
        if len(out) >= limit:
            break
    return out


def search_text(values):
    return " ".join(v for v in values.values() if v)


# --------------------------------------------------------------------------- #
# IDs
# --------------------------------------------------------------------------- #
def next_id(conn, tenant_id, prefix, code):
    """PREFIX-CODE-0001 style IDs for named types, unique within the lab."""
    stem = f"{prefix}-{code}-"
    taken = [r[0] for r in conn.execute(
        "SELECT collection_id FROM organisms WHERE tenant_id=? AND collection_id LIKE ? "
        "UNION SELECT collection_id FROM deleted_records WHERE tenant_id=? AND collection_id LIKE ?",
        (tenant_id, stem + "%", tenant_id, stem + "%"))]      # deleted IDs (recycle bin) are never reused
    nums = [int(c[len(stem):]) for c in taken if c[len(stem):].isdigit()]
    return f"{stem}{max(nums, default=0) + 1:04d}"


# --------------------------------------------------------------------------- #
# Custom types
# --------------------------------------------------------------------------- #
def slug(text):
    return re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")[:40]


def parse_field_lines(text):
    """Fields for a custom type, one per line:  Label | kind | required | choice1; choice2
    Only the label is needed; the kind defaults to short text."""
    fields, errors, seen = [], [], set()
    kinds = dict(FIELD_KINDS)
    for n, line in enumerate((text or "").splitlines(), 1):
        if not line.strip():
            continue
        parts = [p.strip() for p in line.split("|")]
        label = parts[0][:80]
        kind = (parts[1].lower() if len(parts) > 1 and parts[1] else "text")
        kind = {"short text": "text", "long text": "longtext", "whole number": "integer", "dna": "sequence",
                "dna sequence": "sequence", "choice": "select", "list": "select"}.get(kind, kind)
        required = len(parts) > 2 and parts[2].lower() in ("required", "yes", "y", "1", "true")
        choices = [c.strip() for c in parts[3].split(";")] if len(parts) > 3 else []
        key = slug(label)
        if not key:
            errors.append(f"Line {n}: give the field a name.")
            continue
        if kind not in kinds:
            errors.append(f"Line {n}: \"{parts[1]}\" is not a field kind. Use one of: {', '.join(kinds)}.")
            continue
        if kind == "select" and len([c for c in choices if c]) < 2:
            errors.append(f"Line {n}: a choice field needs at least two choices, separated by semicolons.")
            continue
        if key in seen or key in ("name", "genus", "species", "strain", "notes"):
            errors.append(f"Line {n}: \"{label}\" is used twice or is already a standard field.")
            continue
        seen.add(key)
        fields.append(dict(key=key, label=label, kind=kind, required=required,
                           choices="\n".join(c for c in choices if c)))
    return fields, errors
