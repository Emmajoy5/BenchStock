"""Sequence data records and environmental samples.

Sequence records point to data held elsewhere: public accessions at NCBI or the
other INSDC archives (BioProject, BioSample, SRA run, GenBank, assembly) and the
lab's own files, referenced by path and checksum. The files are never uploaded
to or stored by BenchStock, and nothing is submitted to NCBI.

Environmental samples are records of type environmental_sample (records.py).
This module checks their MIxS fields (Genomic Standards Consortium) and exports
a MIxS sample sheet for a BioSample submission. Sequence records point to the
record that was sequenced: a strain, a DNA extract, a sample or any other.

Every row carries the lab (tenant_id) and a project, and is shown only to people
who can open that project, through the same rule as the strain records.
"""
import csv
import hashlib
import io
import json
import os
import re
import secrets
from datetime import date, datetime
from pathlib import Path

import ncbi
import seqtools

from flask import Blueprint, Response, abort, flash, redirect, render_template, request, send_file, url_for

bp = Blueprint("genomics", __name__)
core = None          # the app module, set by init()


def init(app_module):
    global core
    core = app_module
    app_module.app.register_blueprint(bp)
    g = app_module.app.jinja_env.globals
    g["ncbi_url"] = ncbi_url
    g["seq_type_labels"] = dict(SEQ_TYPES)
    g["file_kind_labels"] = dict(FILE_KINDS)
    g["seq_label"] = seq_label
    g["env_label"] = env_label
    g["mixs_missing"] = mixs_missing_values
    g["ncbi_lookups_on"] = ncbi.enabled


SCHEMA = """
CREATE TABLE IF NOT EXISTS env_samples (
    sample_id          INTEGER PRIMARY KEY,
    tenant_id          INTEGER NOT NULL,
    project_id         INTEGER NOT NULL REFERENCES projects(project_id),
    samp_name          TEXT NOT NULL,
    env_package        TEXT,
    collection_date    TEXT,
    geo_loc_name       TEXT,
    lat                REAL,
    lon                REAL,
    lat_lon_text       TEXT,
    env_broad_scale    TEXT,
    env_local_scale    TEXT,
    env_medium         TEXT,
    depth              TEXT,
    elev               TEXT,
    alt                TEXT,
    host               TEXT,
    temp               TEXT,
    ph                 TEXT,
    salinity           TEXT,
    samp_collect_device TEXT,
    samp_mat_process   TEXT,
    samp_size          TEXT,
    collected_by       TEXT,
    storage_note       TEXT,
    description        TEXT,
    created_by         TEXT,
    created_at         TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at         TEXT,
    UNIQUE (tenant_id, samp_name)
);
CREATE INDEX IF NOT EXISTS idx_env_samples_project ON env_samples(project_id);

CREATE TABLE IF NOT EXISTS sequence_records (
    seq_id           INTEGER PRIMARY KEY,
    tenant_id        INTEGER NOT NULL,
    project_id       INTEGER NOT NULL REFERENCES projects(project_id),
    title            TEXT NOT NULL,
    seq_type         TEXT NOT NULL,
    platform         TEXT,
    target_gene      TEXT,
    organism_id      INTEGER REFERENCES organisms(organism_id),
    sample_id        INTEGER REFERENCES env_samples(sample_id),
    extract_label    TEXT,
    bioproject       TEXT,
    biosample        TEXT,
    sra_runs         TEXT,
    genbank          TEXT,
    assembly         TEXT,
    run_date         TEXT,
    notes            TEXT,
    created_by       TEXT,
    created_at       TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at       TEXT
);
CREATE INDEX IF NOT EXISTS idx_sequence_records_project ON sequence_records(project_id);
CREATE INDEX IF NOT EXISTS idx_sequence_records_organism ON sequence_records(organism_id);
CREATE INDEX IF NOT EXISTS idx_sequence_records_sample ON sequence_records(sample_id);

CREATE TABLE IF NOT EXISTS sequence_files (
    file_id        INTEGER PRIMARY KEY,
    seq_id         INTEGER NOT NULL REFERENCES sequence_records(seq_id) ON DELETE CASCADE,
    tenant_id      INTEGER NOT NULL,
    kind           TEXT NOT NULL,
    path           TEXT NOT NULL,
    checksum_type  TEXT NOT NULL,
    checksum       TEXT NOT NULL,
    size_bytes     INTEGER,
    added_by       TEXT,
    added_at       TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (seq_id, path)
);
"""


GENOME_COLUMNS = [("genome_organism", "TEXT", "Organism (NCBI)"), ("genome_taxid", "INTEGER", "NCBI taxonomy ID"),
                  ("genome_strain", "TEXT", "Strain (NCBI)"), ("genome_level", "TEXT", "Assembly level"),
                  ("genome_length", "INTEGER", "Genome length (bp)"), ("genome_gc", "REAL", "GC (%)"),
                  ("genome_contigs", "INTEGER", "Contigs"), ("genome_n50", "INTEGER", "Contig N50 (bp)")]

NCBI_SCHEMA = """
CREATE TABLE IF NOT EXISTS ncbi_checks (
    ncbi_check_id INTEGER PRIMARY KEY,
    tenant_id     INTEGER NOT NULL,
    seq_id        INTEGER NOT NULL,
    kind          TEXT NOT NULL,
    accession     TEXT NOT NULL,
    found         INTEGER NOT NULL,
    title         TEXT,
    organism      TEXT,
    taxid         INTEGER,
    detail        TEXT,
    warnings      TEXT,
    checked_at    TEXT NOT NULL,
    checked_by    TEXT
);
CREATE INDEX IF NOT EXISTS idx_ncbi_checks ON ncbi_checks(seq_id);
"""


def ensure_schema(conn):
    conn.executescript(SCHEMA)
    conn.executescript(NCBI_SCHEMA)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(organisms)")]
    if cols and "env_sample_id" not in cols:
        conn.execute("ALTER TABLE organisms ADD COLUMN env_sample_id INTEGER")
    have_f = [r[1] for r in conn.execute("PRAGMA table_info(sequence_files)")]
    if have_f:
        for col in ("stored_path", "filename"):
            if col not in have_f:
                conn.execute(f"ALTER TABLE sequence_files ADD COLUMN {col} TEXT")
    have = [r[1] for r in conn.execute("PRAGMA table_info(sequence_records)")]
    for col, kind, _label in GENOME_COLUMNS:
        if col not in have:
            conn.execute(f"ALTER TABLE sequence_records ADD COLUMN {col} {kind}")
    conn.commit()


# --------------------------------------------------------------------------- #
# Accessions
# --------------------------------------------------------------------------- #
SEQ_TYPES = [
    ("genome", "Genome"),
    ("amplicon", "Amplicon (for example 16S rRNA or ITS)"),
    ("metagenome", "Metagenome"),
    ("transcriptome", "Transcriptome"),
    ("other", "Other"),
]
PLATFORMS = ["Illumina", "Oxford Nanopore", "PacBio", "Ion Torrent", "MGI / DNBSEQ", "Sanger (capillary)", "Other"]
# An assembly, an annotation or a reference sequence is small enough to keep here, so a lab
# that has nowhere else to put it can upload the file itself and get it back later. Raw reads
# are a different matter: a single run is gigabytes, so those stay a path and a checksum
# pointing at wherever the lab actually keeps them.
SEQ_UPLOAD_KINDS = ("assembly", "annotation", "other")
SEQ_UPLOAD_EXT = {".fasta", ".fa", ".fna", ".ffn", ".faa", ".fas", ".gb", ".gbk", ".gbff",
                  ".gff", ".gff3", ".embl", ".txt", ".tsv", ".csv"}
SEQ_UPLOAD_MAX_MB = float(os.environ.get("SEQ_UPLOAD_MAX_MB", "25") or 25)

FILE_KINDS = [
    ("raw_reads", "Raw reads (FASTQ, BAM, POD5)"),
    ("assembly", "Assembly (FASTA)"),
    ("annotation", "Annotation (GFF, GenBank)"),
    ("other", "Other"),
]

# INSDC accession formats. NCBI, ENA and DDBJ share these namespaces, so a
# record can hold an ENA or DDBJ accession as well as an NCBI one.
ACCESSION_RULES = {
    "bioproject": (re.compile(r"^PRJ(NA|EB|DB)\d{1,9}$"), "a BioProject such as PRJNA123456"),
    "biosample": (re.compile(r"^SAM(N|EA|D)\d{1,11}$"), "a BioSample such as SAMN12345678"),
    "sra_run": (re.compile(r"^(SRR|ERR|DRR)\d{6,10}$"), "a sequencing run such as SRR1234567"),
    # GenBank/ENA/DDBJ nucleotide: 1-2 letters + 5-6 digits, WGS 4-6 letters +
    # 8-10 digits, RefSeq 2 letters + underscore; optional .version
    "genbank": (re.compile(r"^([A-Z]{1,2}\d{5,6}|[A-Z]{4,6}\d{8,10}|[A-Z]{2}_[A-Z0-9]{2,8}\d{3,9})(\.\d{1,3})?$"),
                "a GenBank accession such as MN908947.3 or CP012345"),
    "assembly": (re.compile(r"^GC[AF]_\d{9}\.\d{1,3}$"), "an assembly such as GCA_000005845.2"),
}
NCBI_PATHS = {
    "bioproject": "https://www.ncbi.nlm.nih.gov/bioproject/{}",
    "biosample": "https://www.ncbi.nlm.nih.gov/biosample/{}",
    "sra_run": "https://www.ncbi.nlm.nih.gov/sra/{}",
    "genbank": "https://www.ncbi.nlm.nih.gov/nuccore/{}",
    "assembly": "https://www.ncbi.nlm.nih.gov/datasets/genome/{}/",
}
MULTI = ("sra_runs", "genbank")      # fields that hold a list


def ncbi_url(kind, accession):
    tpl = NCBI_PATHS.get(kind)
    return tpl.format(accession) if tpl and accession else None


def check_accession(kind, raw):
    """(normalised value, error or None). Upper-cases and trims; empty is fine."""
    value = re.sub(r"\s+", "", (raw or "")).upper()
    if not value:
        return None, None
    rx, example = ACCESSION_RULES[kind]
    if not rx.match(value):
        return value, f"\"{raw.strip()}\" doesn't look like {example}."
    return value, None


def check_accession_list(kind, raw):
    """Comma, space or newline separated list. Returns (joined, errors)."""
    items, errors, seen = [], [], set()
    for part in re.split(r"[\s,;]+", raw or ""):
        if not part:
            continue
        value, err = check_accession(kind, part)
        if err:
            errors.append(err)
        elif value not in seen:
            seen.add(value)
            items.append(value)
    return (", ".join(items) or None), errors


def split_list(value):
    return [v for v in re.split(r"[\s,;]+", value or "") if v]


CHECKSUM_RULES = {"sha256": re.compile(r"^[0-9a-f]{64}$"), "md5": re.compile(r"^[0-9a-f]{32}$")}


def check_file_ref(path, checksum_type, checksum, size):
    """Validate one file reference. Returns (clean dict, error or None)."""
    path = (path or "").strip()
    checksum_type = (checksum_type or "sha256").strip().lower()
    checksum = re.sub(r"\s+", "", checksum or "").lower()
    if not path:
        return None, "Give the file's path."
    if len(path) > 500 or any(ch in path for ch in "\r\n\t\x00"):
        return None, "That path is too long or contains line breaks."
    if checksum_type not in CHECKSUM_RULES:
        return None, "The checksum type must be SHA-256 or MD5."
    if not CHECKSUM_RULES[checksum_type].match(checksum):
        n = 64 if checksum_type == "sha256" else 32
        return None, f"A {checksum_type.upper()} checksum is {n} characters, 0-9 and a-f."
    size_bytes = None
    if str(size or "").strip():
        try:
            size_bytes = int(str(size).replace(",", "").strip())
            if size_bytes < 0:
                raise ValueError
        except ValueError:
            return None, "The size must be a whole number of bytes."
    return dict(path=path, checksum_type=checksum_type, checksum=checksum, size_bytes=size_bytes), None


def seq_label(seq_id):
    return f"SEQ-{int(seq_id):05d}"


def env_label(sample_id):
    return f"ENV-{int(sample_id):05d}"


# --------------------------------------------------------------------------- #
# MIxS
# --------------------------------------------------------------------------- #
ENV_PACKAGES = [
    "soil", "water", "sediment", "host-associated", "plant-associated", "air",
    "built environment", "wastewater/sludge", "microbial mat/biofilm",
    "miscellaneous natural or artificial environment",
]
MIXS_CORE = [
    ("samp_name", "Sample name"),
    ("collection_date", "Collection date"),
    ("geo_loc_name", "Geographic location"),
    ("lat_lon", "Latitude and longitude"),
    ("env_broad_scale", "Broad-scale environment"),
    ("env_local_scale", "Local environment"),
    ("env_medium", "Environmental medium"),
]
# Fields each MIxS package asks for on top of the core.
PACKAGE_FIELDS = {
    "soil": ["depth", "elev"],
    "water": ["depth"],
    "sediment": ["depth", "elev"],
    "host-associated": ["host"],
    "plant-associated": ["host"],
    "air": ["alt"],
    "microbial mat/biofilm": ["depth"],
}
FIELD_LABELS = dict(MIXS_CORE, depth="Depth", elev="Elevation", alt="Altitude", host="Host",
                    temp="Temperature", ph="pH", salinity="Salinity")
# INSDC words for a value that is deliberately not given.
MISSING_VALUES = ("not collected", "not provided", "restricted access", "missing", "not applicable")

# INSDC country and sea names (the part of geo_loc_name before the colon).
INSDC_COUNTRIES = {c.lower() for c in """
Afghanistan|Albania|Algeria|American Samoa|Andorra|Angola|Anguilla|Antarctica|Antigua and Barbuda|Arctic Ocean|
Argentina|Armenia|Aruba|Ashmore and Cartier Islands|Atlantic Ocean|Australia|Austria|Azerbaijan|Bahamas|Bahrain|
Baltic Sea|Baker Island|Bangladesh|Barbados|Bassas da India|Belarus|Belgium|Belize|Benin|Bermuda|Bhutan|Bolivia|
Borneo|Bosnia and Herzegovina|Botswana|Bouvet Island|Brazil|British Virgin Islands|Brunei|Bulgaria|Burkina Faso|
Burundi|Cambodia|Cameroon|Canada|Cape Verde|Cayman Islands|Central African Republic|Chad|Chile|China|
Christmas Island|Clipperton Island|Cocos Islands|Colombia|Comoros|Cook Islands|Coral Sea Islands|Costa Rica|
Cote d'Ivoire|Croatia|Cuba|Curacao|Cyprus|Czechia|Democratic Republic of the Congo|Denmark|Djibouti|Dominica|
Dominican Republic|Ecuador|Egypt|El Salvador|Equatorial Guinea|Eritrea|Estonia|Eswatini|Ethiopia|Europa Island|
Falkland Islands (Islas Malvinas)|Faroe Islands|Fiji|Finland|France|French Guiana|French Polynesia|
French Southern and Antarctic Lands|Gabon|Gambia|Gaza Strip|Georgia|Germany|Ghana|Gibraltar|Glorioso Islands|
Greece|Greenland|Grenada|Guadeloupe|Guam|Guatemala|Guernsey|Guinea|Guinea-Bissau|Guyana|Haiti|
Heard Island and McDonald Islands|Honduras|Hong Kong|Howland Island|Hungary|Iceland|India|Indian Ocean|Indonesia|
Iran|Iraq|Ireland|Isle of Man|Israel|Italy|Jamaica|Jan Mayen|Japan|Jarvis Island|Jersey|Johnston Atoll|Jordan|
Juan de Nova Island|Kazakhstan|Kenya|Kerguelen Archipelago|Kingman Reef|Kiribati|Kosovo|Kuwait|Kyrgyzstan|Laos|
Latvia|Lebanon|Lesotho|Liberia|Libya|Liechtenstein|Line Islands|Lithuania|Luxembourg|Macau|Madagascar|Malawi|
Malaysia|Maldives|Mali|Malta|Marshall Islands|Martinique|Mauritania|Mauritius|Mayotte|Mediterranean Sea|Mexico|
Micronesia, Federated States of|Midway Islands|Moldova|Monaco|Mongolia|Montenegro|Montserrat|Morocco|Mozambique|
Myanmar|Namibia|Nauru|Navassa Island|Nepal|Netherlands|New Caledonia|New Zealand|Nicaragua|Niger|Nigeria|Niue|
Norfolk Island|North Korea|North Macedonia|North Sea|Northern Mariana Islands|Norway|Oman|Pacific Ocean|Pakistan|
Palau|Palmyra Atoll|Panama|Papua New Guinea|Paracel Islands|Paraguay|Peru|Philippines|Pitcairn Islands|Poland|
Portugal|Puerto Rico|Qatar|Republic of the Congo|Reunion|Romania|Ross Sea|Russia|Rwanda|Saint Barthelemy|
Saint Helena|Saint Kitts and Nevis|Saint Lucia|Saint Martin|Saint Pierre and Miquelon|
Saint Vincent and the Grenadines|Samoa|San Marino|Sao Tome and Principe|Saudi Arabia|Senegal|Serbia|Seychelles|
Sierra Leone|Singapore|Sint Maarten|Slovakia|Slovenia|Solomon Islands|Somalia|South Africa|
South Georgia and the South Sandwich Islands|South Korea|South Sudan|Southern Ocean|Spain|Spratly Islands|
Sri Lanka|State of Palestine|Sudan|Suriname|Svalbard|Sweden|Switzerland|Syria|Taiwan|Tajikistan|Tanzania|
Tasman Sea|Thailand|Timor-Leste|Togo|Tokelau|Tonga|Trinidad and Tobago|Tromelin Island|Tunisia|Turkey|
Turkmenistan|Turks and Caicos Islands|Tuvalu|Uganda|Ukraine|United Arab Emirates|United Kingdom|Uruguay|USA|
Uzbekistan|Vanuatu|Venezuela|Viet Nam|Virgin Islands|Wake Island|Wallis and Futuna|West Bank|Western Sahara|
Yemen|Zambia|Zimbabwe""".replace("\n", "").split("|")}

ENVO_RX = re.compile(r"^.+ \[ENVO:\d{7,8}\]$")
NUMBER_UNIT_RX = re.compile(r"^-?\d+(\.\d+)?\s*[a-zA-Z°%/]*$")


def _is_missing(v):
    return (v or "").strip().lower() in MISSING_VALUES


def parse_lat_lon(raw):
    """Accepts '51.52 -0.13', '51.52, -0.13' or '51.52 N 0.13 W'.
    Returns (lat, lon, error)."""
    text = (raw or "").strip()
    if not text:
        return None, None, None
    m = re.match(r"^(\d+(?:\.\d+)?)\s*([NS])[\s,]+(\d+(?:\.\d+)?)\s*([EW])$", text, re.I)
    if m:
        lat = float(m.group(1)) * (-1 if m.group(2).upper() == "S" else 1)
        lon = float(m.group(3)) * (-1 if m.group(4).upper() == "W" else 1)
    else:
        m = re.match(r"^(-?\d+(?:\.\d+)?)[\s,]+(-?\d+(?:\.\d+)?)$", text)
        if not m:
            return None, None, ("Give latitude and longitude in decimal degrees, for example "
                                "\"51.5246 -0.1340\" or \"51.5246 N 0.1340 W\".")
        lat, lon = float(m.group(1)), float(m.group(2))
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None, None, "Latitude must be between -90 and 90, and longitude between -180 and 180."
    return round(lat, 8), round(lon, 8), None


def ncbi_lat_lon(lat, lon):
    """The form NCBI BioSample expects: '51.5246 N 0.134 W'."""
    if lat is None or lon is None:
        return ""
    return (f"{abs(lat):g} {'N' if lat >= 0 else 'S'} {abs(lon):g} {'E' if lon >= 0 else 'W'}")


def check_collection_date(raw):
    text = (raw or "").strip()
    if not text or _is_missing(text):
        return text or None, None
    m = re.match(r"^(\d{4})(?:-(\d{2})(?:-(\d{2})(?:T(\d{2}):(\d{2})(?::(\d{2}))?Z?)?)?)?$", text)
    if not m:
        return text, "Write the collection date as 2026, 2026-05 or 2026-05-12 (ISO 8601)."
    try:
        y, mo, d = int(m.group(1)), int(m.group(2) or 1), int(m.group(3) or 1)
        when = date(y, mo, d)
    except ValueError:
        return text, "That collection date is not a real date."
    if when > date.today():
        return text, "The collection date is in the future."
    return text, None


def sample_problems(form):
    """(errors that stop saving, warnings shown after saving)."""
    errors, warnings = [], []
    if not (form.get("samp_name") or "").strip():
        errors.append("Give the sample a name.")
    _, err = check_collection_date(form.get("collection_date"))
    if err:
        errors.append(err)
    if not _is_missing(form.get("lat_lon")):
        _, _, err = parse_lat_lon(form.get("lat_lon"))
        if err:
            errors.append(err)
    geo = (form.get("geo_loc_name") or "").strip()
    if geo and not _is_missing(geo):
        country = geo.split(":")[0].strip().lower()
        if country not in INSDC_COUNTRIES:
            warnings.append(f"\"{geo.split(':')[0].strip()}\" is not on the INSDC country list. "
                            "Write it as Country:region, locality, for example \"United Kingdom:England, Oxford\".")
    for key in ("env_broad_scale", "env_local_scale", "env_medium"):
        v = (form.get(key) or "").strip()
        if v and not _is_missing(v) and not ENVO_RX.match(v):
            warnings.append(f"{FIELD_LABELS[key]} is usually an ENVO term with its ID, "
                            "for example \"cropland biome [ENVO:01000245]\".")
    for key in ("depth", "elev", "alt", "temp", "salinity"):
        v = (form.get(key) or "").strip()
        if v and not _is_missing(v) and not NUMBER_UNIT_RX.match(v):
            errors.append(f"{FIELD_LABELS.get(key, key)} should be a number with an optional unit, for example \"0.1 m\".")
    ph = (form.get("ph") or "").strip()
    if ph and not _is_missing(ph):
        try:
            if not 0 <= float(ph) <= 14:
                raise ValueError
        except ValueError:
            errors.append("pH must be a number from 0 to 14.")
    pkg = (form.get("env_package") or "").strip()
    if pkg and pkg not in ENV_PACKAGES:
        errors.append("Choose an environmental package from the list.")
    return errors, warnings


SAMPLE_VALUE_KEYS = ["env_package", "collection_date", "geo_loc_name", "env_broad_scale", "env_local_scale",
                     "env_medium", "depth", "elev", "alt", "host", "temp", "ph", "salinity", "samp_collect_device",
                     "samp_mat_process", "samp_size", "collected_by"]


def mixs_missing_values(values):
    """MIxS fields still empty for an environmental sample record."""
    missing = []
    for key, label in MIXS_CORE:
        if key != "samp_name" and not (values.get(key) or "").strip():
            missing.append(label)
    for key in PACKAGE_FIELDS.get(values.get("env_package") or "", []):
        if not (values.get(key) or "").strip():
            missing.append(FIELD_LABELS[key])
    if not values.get("env_package"):
        missing.append("Environmental package")
    return missing


def move_samples_to_records(conn):
    """Since 5.0 an environmental sample is a record of type
    environmental_sample, with storage, labels and links like any other.
    Samples made with earlier builds are moved once: each keeps its ENV-00001
    style ID, isolates get an "isolated from" link to it, and sequence records
    point to it directly."""
    import records
    cols = [r[1] for r in conn.execute("PRAGMA table_info(env_samples)")]
    if "record_id" not in cols:
        conn.execute("ALTER TABLE env_samples ADD COLUMN record_id INTEGER")
    for s in conn.execute("SELECT * FROM env_samples WHERE record_id IS NULL").fetchall():
        cid = env_label(s["sample_id"])
        if conn.execute("SELECT 1 FROM organisms WHERE tenant_id=? AND collection_id=?",
                        (s["tenant_id"], cid)).fetchone():
            cid += "-S"
        cur = conn.execute(
            "INSERT INTO organisms (tenant_id, project_id, collection_id, genus, species, full_name, record_type, "
            "notes, storage_location, added_by, data_category, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (s["tenant_id"], s["project_id"], cid, "", "", s["samp_name"], "environmental_sample",
             s["description"], s["storage_note"], s["created_by"], "internal", s["created_at"]))
        values = {("env_temp" if k == "temp" else k): s[k] for k in SAMPLE_VALUE_KEYS}
        values["lat_lon"] = ncbi_lat_lon(s["lat"], s["lon"]) or s["lat_lon_text"]
        records.save_values(conn, cur.lastrowid, {k: v for k, v in values.items() if v})
        conn.execute("UPDATE env_samples SET record_id=? WHERE sample_id=?", (cur.lastrowid, s["sample_id"]))
    link = ("INSERT OR IGNORE INTO record_links (tenant_id, from_id, to_id, relation, created_by) "
            "VALUES (?,?,?,'isolated_from','upgrade')")
    for o in conn.execute("SELECT o.organism_id, o.tenant_id, e.record_id FROM organisms o "
                          "JOIN env_samples e ON e.sample_id=o.env_sample_id").fetchall():
        conn.execute(link, (o["tenant_id"], o["organism_id"], o["record_id"]))
    conn.execute("UPDATE organisms SET env_sample_id=NULL WHERE env_sample_id IS NOT NULL")
    for q in conn.execute("SELECT q.seq_id, q.organism_id, q.tenant_id, e.record_id FROM sequence_records q "
                          "JOIN env_samples e ON e.sample_id=q.sample_id").fetchall():
        if q["organism_id"] is None:
            conn.execute("UPDATE sequence_records SET organism_id=? WHERE seq_id=?", (q["record_id"], q["seq_id"]))
        elif q["organism_id"] != q["record_id"]:
            conn.execute(link, (q["tenant_id"], q["organism_id"], q["record_id"]))
    conn.execute("UPDATE sequence_records SET sample_id=NULL WHERE sample_id IS NOT NULL")
    conn.commit()


# --------------------------------------------------------------------------- #
# Access helpers
# --------------------------------------------------------------------------- #
def _who():
    u = core.current_user()
    return u["full_name"] or u["username"]


def _project_writable(conn, project_id):
    """The signed-in person may change records in this project."""
    role = core.project_role(conn, project_id)
    if role not in ("owner", "editor"):
        return False
    row = conn.execute("SELECT status FROM projects WHERE project_id=?", (project_id,)).fetchone()
    return row is not None and row["status"] != "archived"


SEQ_HISTORY_FIELDS = [("title", "Title"), ("seq_type", "Kind"), ("platform", "Platform"), ("target_gene", "Target"),
                      ("organism_id", "Record sequenced"), ("extract_label", "Extract"), ("bioproject", "BioProject"),
                      ("biosample", "BioSample"), ("sra_runs", "Runs"), ("genbank", "GenBank"), ("assembly", "Assembly"),
                      ("project_id", "Project")] + [(c, label) for c, _k, label in GENOME_COLUMNS]


def _seq_state(conn, seq_id):
    """{label: text} of a sequencing record and its file references, for its history."""
    row = conn.execute("SELECT * FROM sequence_records WHERE seq_id=?", (seq_id,)).fetchone()
    if row is None:
        return {}
    keys = row.keys()
    out = {}
    for col, label in SEQ_HISTORY_FIELDS + [(k, k.replace("_", " ").capitalize()) for k in keys
                                            if k not in dict(SEQ_HISTORY_FIELDS) and k not in
                                            ("seq_id", "tenant_id", "created_at", "updated_at", "created_by")]:
        if col not in keys:
            continue
        v = row[col]
        if col == "organism_id" and v:
            o = conn.execute("SELECT collection_id FROM organisms WHERE organism_id=?", (v,)).fetchone()
            v = o["collection_id"] if o else v
        if col == "project_id" and v:
            p = conn.execute("SELECT name FROM projects WHERE project_id=?", (v,)).fetchone()
            v = p["name"] if p else v
        if v not in (None, ""):
            out[label] = str(v)
    files = ["{} {} {}".format(f["kind"], f["path"], f["checksum"] or "").strip()
             for f in conn.execute("SELECT * FROM sequence_files WHERE seq_id=? ORDER BY file_id", (seq_id,))]
    out["Files"] = "; ".join(files)
    return out


def _seq_history(conn, seq_id, action, note, before, after):
    import audit
    row = conn.execute("SELECT tenant_id, title FROM sequence_records WHERE seq_id=?", (seq_id,)).fetchone()
    tenant = row["tenant_id"] if row else core.tenant_id()
    label = (row["title"] if row else before.get("Title")) or ""
    audit.write(conn, tenant, seq_label(seq_id), action, note, audit.diff(before, after), label=label)


def _next_seq_id(conn):
    """Sequencing record numbers are never reused, so a new record never shows
    the history of a deleted one."""
    top = conn.execute("SELECT MAX(seq_id) FROM sequence_records").fetchone()[0] or 0
    for (key,) in conn.execute("SELECT DISTINCT record_key FROM record_history WHERE record_key LIKE 'SEQ-%'"):
        if key[4:].isdigit():
            top = max(top, int(key[4:]))
    return top + 1


def _get_seq(conn, seq_id):
    row = conn.execute(f"SELECT * FROM sequence_records q WHERE seq_id=? AND tenant_id=? AND {core._vis('q')}",
                       (seq_id, core.tenant_id())).fetchone()
    if row is None:
        abort(404)
    return row


def _visible_organism(conn, collection_id):
    if not collection_id:
        return None
    return conn.execute(f"SELECT * FROM organisms o WHERE collection_id=? AND tenant_id=? AND {core._vis('o')}",
                        (collection_id.strip(), core.tenant_id())).fetchone()


def _chosen_project(conn, form):
    try:
        pid = int(form.get("project_id", ""))
    except ValueError:
        return None
    return pid if _project_writable(conn, pid) else None


# --------------------------------------------------------------------------- #
# Record page hook
# --------------------------------------------------------------------------- #
def for_organism(conn, org):
    seqs = conn.execute(f"SELECT * FROM sequence_records q WHERE organism_id=? AND tenant_id=? AND {core._vis('q')} "
                        "ORDER BY seq_id DESC", (org["organism_id"], org["tenant_id"])).fetchall()
    return dict(sequences=seqs)


# --------------------------------------------------------------------------- #
# Environmental samples (records of type environmental_sample since 5.0)
# --------------------------------------------------------------------------- #
@bp.route("/env-samples")
def env_samples():
    return redirect(url_for("catalog", kind="environmental_sample"))


@bp.route("/env-samples/new")
def env_sample_new():
    return redirect(url_for("add_species", type="environmental_sample"))


@bp.route("/env-samples/<int:sample_id>")
def env_sample(sample_id):
    """Old links and printed IDs still open the sample's record."""
    conn = core.db()
    row = conn.execute(f"SELECT o.collection_id FROM env_samples e JOIN organisms o ON o.organism_id=e.record_id "
                       f"WHERE e.sample_id=? AND o.tenant_id=? AND {core._vis('o')}",
                       (sample_id, core.tenant_id())).fetchone()
    conn.close()
    if row is None:
        abort(404)
    return redirect(url_for("species", cid=row["collection_id"]))


MIXS_EXPORT_COLUMNS = ["sample_name", "env_package", "collection_date", "geo_loc_name", "lat_lon",
                       "env_broad_scale", "env_local_scale", "env_medium", "depth", "elev", "alt", "host",
                       "temp", "ph", "salinity", "samp_collect_device", "samp_mat_process", "samp_size",
                       "collected_by", "description", "bioproject_accession", "biosample_accession",
                       "benchstock_id", "project"]


@bp.route("/env-samples/mixs.csv")
def env_samples_mixs():
    """A MIxS sample sheet for the environmental samples the person can see,
    to help prepare a BioSample submission. BenchStock submits nothing itself."""
    import records
    conn = core.db()
    sql = (f"SELECT o.*, p.name AS project_name FROM organisms o JOIN projects p ON p.project_id=o.project_id "
           f"WHERE o.tenant_id=? AND o.record_type='environmental_sample' AND {core._vis('o')}")
    args = [core.tenant_id()]
    try:
        pid = int(request.args.get("project", ""))
        sql += " AND o.project_id=?"
        args.append(pid)
    except ValueError:
        pass
    rows = conn.execute(sql + " ORDER BY o.full_name", args).fetchall()
    values = records.values_for_many(conn, [r["organism_id"] for r in rows])
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(MIXS_EXPORT_COLUMNS)
    for s in rows:
        v = values.get(s["organism_id"], {})
        acc = conn.execute(f"SELECT bioproject, biosample FROM sequence_records q WHERE organism_id=? AND {core._vis('q')} "
                           "AND (bioproject IS NOT NULL OR biosample IS NOT NULL) ORDER BY seq_id LIMIT 1",
                           (s["organism_id"],)).fetchone()
        lat, lon, err = parse_lat_lon(v.get("lat_lon")) if not _is_missing(v.get("lat_lon")) else (None, None, None)
        lat_lon = ncbi_lat_lon(lat, lon) if lat is not None else (v.get("lat_lon") or "")
        row = [s["full_name"], v.get("env_package"), v.get("collection_date"), v.get("geo_loc_name"), lat_lon,
               v.get("env_broad_scale"), v.get("env_local_scale"), v.get("env_medium"), v.get("depth"), v.get("elev"),
               v.get("alt"), v.get("host"), v.get("env_temp"), v.get("ph"), v.get("salinity"),
               v.get("samp_collect_device"), v.get("samp_mat_process"), v.get("samp_size"), v.get("collected_by"),
               s["notes"], acc["bioproject"] if acc else "", acc["biosample"] if acc else "",
               s["collection_id"], s["project_name"]]
        w.writerow([core._csv_safe(x if x is not None else "") for x in row])
    conn.close()
    return Response(out.getvalue(), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="mixs_samples.csv"'})


# --------------------------------------------------------------------------- #
# Sequence records
# --------------------------------------------------------------------------- #
SEQ_TEXT_FIELDS = ["title", "seq_type", "platform", "target_gene", "extract_label", "run_date", "notes"]


def _seq_values(conn, form):
    """(values, errors) for a sequence record form."""
    errors = []
    v = {k: (form.get(k) or "").strip()[:1000] or None for k in SEQ_TEXT_FIELDS}
    if not v["title"]:
        errors.append("Give the record a short title.")
    if v["seq_type"] not in dict(SEQ_TYPES):
        errors.append("Choose what kind of sequence data this is.")
    if v["platform"] and v["platform"] not in PLATFORMS:
        errors.append("Choose a sequencing platform from the list.")
    if v["run_date"]:
        try:
            if datetime.strptime(v["run_date"], "%Y-%m-%d").date() > date.today():
                errors.append("The sequencing date is in the future.")
        except ValueError:
            errors.append("Write the sequencing date as YYYY-MM-DD.")
    for kind in ("bioproject", "biosample", "assembly"):
        v[kind], err = check_accession(kind, form.get(kind))
        if err:
            errors.append(err)
    v["sra_runs"], errs = check_accession_list("sra_run", form.get("sra_runs"))
    errors += errs
    v["genbank"], errs = check_accession_list("genbank", form.get("genbank"))
    errors += errs
    for col, kind, label in GENOME_COLUMNS:
        raw = (form.get(col) or "").strip().replace(",", "") if kind != "TEXT" else (form.get(col) or "").strip()[:200]
        if not raw:
            v[col] = None
        elif kind == "TEXT":
            v[col] = raw
        else:
            try:
                v[col] = int(raw) if kind == "INTEGER" else round(float(raw), 2)
                if v[col] < 0 or (col == "genome_gc" and v[col] > 100):
                    raise ValueError
            except ValueError:
                v[col] = None
                errors.append(f"{label} must be a number.")
    cid = (form.get("collection_id") or "").strip()
    v["organism_id"] = None
    if cid:
        org = _visible_organism(conn, cid)
        if org is None:
            errors.append(f"No record {cid} that you can see.")
        else:
            v["organism_id"] = org["organism_id"]
    return v, errors


def _seq_form_page(conn, seq=None, form=None, linked_cid=None, filled=None):
    return render_template("sequence_form.html", q=seq, form=form or {}, seq_types=SEQ_TYPES,
                           platforms=PLATFORMS, projects=core.editable_projects(conn), linked_cid=linked_cid,
                           genome_columns=GENOME_COLUMNS, ncbi_on=ncbi.enabled(), filled=filled or [])


def ncbi_fill(form):
    """The form's values with empty fields filled from an assembly or GenBank
    accession at NCBI. Returns (values, list of field labels filled, message)."""
    acc = re.sub(r"\s+", "", form.get("ncbi_accession") or "").upper()
    values = {k: form.get(k) for k in form.keys()}
    filled = []

    def put(key, value, label):
        if value in (None, "") or (values.get(key) or "").strip():
            return
        values[key] = str(value)
        filled.append(label)

    if not acc:
        return values, [], "Give an assembly (GCA_ or GCF_) or GenBank accession to fill in from."
    try:
        if ACCESSION_RULES["assembly"][0].match(acc):
            a = ncbi.assembly(acc)
            if not a["found"]:
                return values, [], f"NCBI has no assembly {acc}. Check the accession and its version number."
            put("assembly", a["accession"], "Assembly")
            put("biosample", a["biosample"], "BioSample")
            put("bioproject", (a["bioprojects"] or [None])[0], "BioProject")
            put("seq_type", "genome", "Type")
            put("platform", ncbi.platform_from(a["sequencing_tech"]), "Platform")
            put("title", " ".join(x for x in (f"Genome of {a['organism']}" if a["organism"] else None,
                                              a["strain"] if a["strain"] and a["strain"] not in (a["organism"] or "") else None)
                                  if x), "Title")
            for col, key in (("genome_organism", "organism"), ("genome_taxid", "taxid"), ("genome_strain", "strain"),
                             ("genome_level", "level"), ("genome_length", "length"), ("genome_gc", "gc"),
                             ("genome_contigs", "contigs"), ("genome_n50", "contig_n50")):
                put(col, a[key], dict((c, l) for c, _k, l in GENOME_COLUMNS)[col])
            extra = "; ".join(x for x in (
                a["name"] and f"assembly {a['name']}", a["release_date"] and f"released {a['release_date']}",
                a["submitter"] and f"by {a['submitter']}",
                a["genes"] and f"{a['genes']:,} genes", a["completeness"] is not None and
                f"CheckM completeness {a['completeness']}%, contamination {a['contamination']}%") if x)
            if extra and not (values.get("notes") or "").strip():
                put("notes", f"From NCBI: {extra}.", "Notes")
            return values, filled, f"Filled in from NCBI assembly {a['accession']}" + (f" ({a['organism']})." if a["organism"] else ".")
        if ACCESSION_RULES["genbank"][0].match(acc):
            n = ncbi.nucleotide(acc)
            if not n["found"]:
                return values, [], f"NCBI has no sequence {acc}."
            have = split_list(values.get("genbank"))
            if n["accession"] not in have:
                values["genbank"] = ", ".join(have + [n["accession"]])
                filled.append("GenBank")
            put("title", n["title"], "Title")
            put("genome_organism", n["organism"], "Organism (NCBI)")
            put("genome_taxid", n["taxid"], "NCBI taxonomy ID")
            put("genome_length", n["length"], "Genome length (bp)")
            if "genome" in (n["title"] or "").lower():
                put("seq_type", "genome", "Type")
            return values, filled, f"Filled in from NCBI sequence {n['accession']}."
    except ncbi.Unreachable as e:
        return values, [], f"{e} Nothing was filled in."
    return values, [], "That is neither an assembly (GCA_000005845.2) nor a GenBank accession (CP012345.1)."


@bp.route("/sequences")
def sequences():
    conn = core.db()
    q = request.args.get("q", "").strip()
    sql = (f"SELECT q.*, p.name AS project_name, o.collection_id, o.full_name "
           f"FROM sequence_records q JOIN projects p ON p.project_id=q.project_id "
           f"LEFT JOIN organisms o ON o.organism_id=q.organism_id "
           f"WHERE q.tenant_id=? AND {core._vis('q')}")
    args = [core.tenant_id()]
    if q:
        like = f"%{q.upper()}%"
        sql += (" AND (UPPER(q.title) LIKE ? OR q.bioproject LIKE ? OR q.biosample LIKE ? OR q.sra_runs LIKE ? "
                "OR q.genbank LIKE ? OR q.assembly LIKE ? OR UPPER(COALESCE(q.extract_label,'')) LIKE ?)")
        args += [like] * 7
    st = request.args.get("type", "")
    if st in dict(SEQ_TYPES):
        sql += " AND q.seq_type=?"
        args.append(st)
    try:
        pid = int(request.args.get("project", ""))
        sql += " AND q.project_id=?"
        args.append(pid)
    except ValueError:
        pid = None
    rows = conn.execute(sql + " ORDER BY q.seq_id DESC", args).fetchall()
    projects = core.visible_projects(conn)
    can_add = bool(core.editable_projects(conn))
    conn.close()
    rows, pg = core.paginate(rows)
    return render_template("sequences.html", rows=rows, pg=pg, q=q, sel_type=st, sel_project=pid, projects=projects,
                           seq_types=SEQ_TYPES, can_add=can_add)


@bp.route("/sequences/new", methods=["GET", "POST"])
def sequence_new():
    conn = core.db()
    if request.method == "POST" and request.form.get("ncbi_fill"):
        values, filled, msg = ncbi_fill(request.form)
        flash(msg)
        page = _seq_form_page(conn, form=values, filled=filled)
        conn.close()
        return page
    if request.method == "POST":
        pid = _chosen_project(conn, request.form)
        v, errors = _seq_values(conn, request.form)
        if pid is None:
            errors.append("Choose a project you can add records to.")
        if errors:
            for e in errors:
                flash(e)
            page = _seq_form_page(conn, form=request.form)
            conn.close()
            return page
        cols = list(v.keys())
        core.begin_write(conn)              # so two people adding at once get different numbers
        new_id = _next_seq_id(conn)
        conn.execute(f"INSERT INTO sequence_records (seq_id, tenant_id, project_id, created_by, {', '.join(cols)}) "
                     f"VALUES (?, ?, ?, ?, {', '.join('?' for _ in cols)})",
                     (new_id, core.tenant_id(), pid, _who(), *[v[c] for c in cols]))
        _seq_history(conn, new_id, "created", "Sequencing record added.", {}, _seq_state(conn, new_id))
        conn.commit()
        conn.close()
        flash("Sequence record saved. Add file references below if the data is held on a server or share.")
        return redirect(url_for("genomics.sequence", seq_id=new_id))
    form = {}
    if request.args.get("cid"):
        form["collection_id"] = request.args["cid"]
    page = _seq_form_page(conn, form=form)
    conn.close()
    return page


@bp.route("/sequences/<int:seq_id>")
def sequence(seq_id):
    conn = core.db()
    q = _get_seq(conn, seq_id)
    org = None
    if q["organism_id"]:
        org = conn.execute(f"SELECT * FROM organisms o WHERE organism_id=? AND {core._vis('o')}",
                           (q["organism_id"],)).fetchone()
    files = conn.execute("SELECT * FROM sequence_files WHERE seq_id=? ORDER BY kind, path", (seq_id,)).fetchall()
    project = conn.execute("SELECT * FROM projects WHERE project_id=?", (q["project_id"],)).fetchone()
    can_edit = _project_writable(conn, q["project_id"])
    conn.close()
    links = [(k, label, a, ncbi_url(k if k not in MULTI else ("sra_run" if k == "sra_runs" else k), a))
             for k, label in (("bioproject", "BioProject"), ("biosample", "BioSample"), ("sra_runs", "SRA runs"),
                              ("genbank", "GenBank"), ("assembly", "Assembly"))
             for a in (split_list(q[k]) if k in MULTI else ([q[k]] if q[k] else []))]
    conn = core.db()
    latest = {}
    for r in conn.execute("SELECT * FROM ncbi_checks WHERE seq_id=? AND tenant_id=? ORDER BY ncbi_check_id",
                          (seq_id, q["tenant_id"])):
        latest[(r["kind"], r["accession"])] = r
    conn.close()
    checks = {acc: latest.get((("sra_run" if k == "sra_runs" else k), acc)) for k, _l, acc, _u in links}
    return render_template("sequence.html", q=q, org=org, files=files, project=project,
                           can_edit=can_edit, links=links, file_kinds=FILE_KINDS, checks=checks,
                           ncbi_on=ncbi.enabled(), genome_columns=GENOME_COLUMNS,
                           seq_upload_kinds=SEQ_UPLOAD_KINDS, seq_upload_max_mb=f"{SEQ_UPLOAD_MAX_MB:g}",
                           hidden_org=bool(q["organism_id"] and org is None))


MAX_LOOKUPS = 25


def _accessions(q):
    out = []
    for col, kind in (("bioproject", "bioproject"), ("biosample", "biosample"), ("assembly", "assembly"),
                      ("sra_runs", "sra_run"), ("genbank", "genbank")):
        vals = split_list(q[col]) if col in MULTI else ([q[col]] if q[col] else [])
        out += [(kind, a) for a in vals]
    return out[:MAX_LOOKUPS]


def _species(name):
    """'Escherichia coli str. K-12 substr. MG1655' -> 'escherichia coli'. NCBI gives a
    strain its own taxonomy ID, so organisms are compared at species level."""
    words = re.sub(r"[\[\]']", "", name or "").split()
    if len(words) < 2 or words[1].lower() in ("sp.", "sp", "spp."):
        return words[0].lower() if words else None
    return f"{words[0]} {words[1]}".lower()


def consistency(q, results, org):
    """{accession: [warnings]} where the accessions disagree with each other or the record."""
    expected = _species(q["genome_organism"])
    source = "this record"
    if not expected and org is not None and org["genus"] and org["species"]:
        expected, source = _species(f"{org['genus']} {org['species']}"), org["collection_id"]
    if not expected:
        first = next((r for r in sorted(results, key=lambda r: r["kind"] != "assembly")
                      if r.get("found") and r.get("organism")), None)
        if first:
            expected, source = _species(first["organism"]), first["accession"]
    warns = {}
    for r in results:
        if not r.get("found"):
            continue
        w = []
        got = _species(r.get("organism"))
        if expected and got and got != expected and not (got.split()[0] == expected and " " not in expected):
            w.append(f"NCBI has it as {r['organism']}, but {source} is {expected.capitalize()}")
        if r["kind"] == "assembly":
            if r.get("biosample") and q["biosample"] and r["biosample"] != q["biosample"]:
                w.append(f"NCBI links it to BioSample {r['biosample']}, not {q['biosample']}")
            if q["bioproject"] and r.get("bioprojects") and q["bioproject"] not in r["bioprojects"]:
                w.append(f"NCBI links it to BioProject {', '.join(r['bioprojects'][:3])}, not {q['bioproject']}")
            if r.get("status") and r["status"] != "current":
                w.append(f"this assembly is {r['status']}; NCBI's current version is {r.get('current') or 'newer'}")
        if r["kind"] == "sra_run" and r.get("biosample") and q["biosample"] and r["biosample"] != q["biosample"]:
            w.append(f"the run belongs to BioSample {r['biosample']}, not {q['biosample']}")
        warns[r["accession"]] = w
    return warns


@bp.route("/sequences/<int:seq_id>/ncbi-check", methods=["POST"])
def sequence_ncbi_check(seq_id):
    conn = core.db()
    q = _get_seq(conn, seq_id)
    if not _project_writable(conn, q["project_id"]):
        conn.close()
        abort(403)
    org = conn.execute("SELECT * FROM organisms WHERE organism_id=?", (q["organism_id"],)).fetchone() if q["organism_id"] else None
    conn.close()
    accs = _accessions(q)
    if not accs:
        flash("There are no accessions on this record to check.")
        return redirect(url_for("genomics.sequence", seq_id=seq_id) + "#accessions")
    results = []
    try:
        for kind, acc in accs:
            r = ncbi.exists(kind, acc)
            r["kind"] = kind
            results.append(r)
    except ncbi.Unreachable as e:
        flash(f"{e} Nothing was recorded.")
        return redirect(url_for("genomics.sequence", seq_id=seq_id) + "#accessions")
    warns = consistency(q, results, org)
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    conn = core.db()
    for r in results:
        detail = {k: v for k, v in r.items() if k not in ("found", "accession", "kind", "title", "organism", "taxid")
                  and v not in (None, "", [])}
        conn.execute("INSERT INTO ncbi_checks (tenant_id, seq_id, kind, accession, found, title, organism, taxid, detail, "
                     "warnings, checked_at, checked_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (q["tenant_id"], seq_id, r["kind"], r["accession"], 1 if r["found"] else 0, r.get("title"),
                      r.get("organism"), r.get("taxid"), json.dumps(detail),
                      "; ".join(warns.get(r["accession"], [])) or None, now, _who()))
    missing = [r["accession"] for r in results if not r["found"]]
    flagged = sum(1 for r in results if warns.get(r["accession"]))
    note = (f"Accessions looked up at NCBI: {len(results) - len(missing)} of {len(results)} found"
            + (f"; not found: {', '.join(missing)}" if missing else "")
            + (f"; {flagged} with something to check" if flagged else "") + ".")
    state = _seq_state(conn, seq_id)
    _seq_history(conn, seq_id, "ncbi", note, state, state)
    conn.commit()
    conn.close()
    flash(note)
    return redirect(url_for("genomics.sequence", seq_id=seq_id) + "#accessions")


@bp.route("/sequences/<int:seq_id>/copy-taxonomy", methods=["POST"])
def sequence_copy_taxonomy(seq_id):
    """Put the genome's NCBI taxonomy ID on the record that was sequenced, when it has none."""
    import audit
    conn = core.db()
    q = _get_seq(conn, seq_id)
    org = _visible_organism(conn, request.form.get("cid", "")) if q["organism_id"] else None
    if org is None or org["organism_id"] != q["organism_id"] or not q["genome_taxid"]:
        conn.close()
        abort(404)
    data = core.get_organism(org["collection_id"])
    if not data or not data["can_edit"]:
        conn.close()
        abort(403)
    if org["ncbi_taxonomy_id"]:
        conn.close()
        flash(f"{org['collection_id']} already has a taxonomy ID; change it on its edit page if it is wrong.")
        return redirect(url_for("genomics.sequence", seq_id=seq_id))
    with audit.track(conn, org["organism_id"], "edited",
                     f"NCBI taxonomy ID copied from {seq_label(seq_id)} ({q['genome_organism'] or 'genome'})."):
        conn.execute("UPDATE organisms SET ncbi_taxonomy_id=?, updated_at=datetime('now') WHERE organism_id=?",
                     (q["genome_taxid"], org["organism_id"]))
    conn.commit()
    conn.close()
    flash(f"Taxonomy ID {q['genome_taxid']} added to {org['collection_id']}.")
    return redirect(url_for("genomics.sequence", seq_id=seq_id))


@bp.route("/species/<cid>/sequence/genbank", methods=["POST"])
def record_sequence_from_genbank(cid):
    """Fill a plasmid's (or other record's) sequence and features from a GenBank accession."""
    import audit
    data = core.get_organism(cid)
    if data is None:
        abort(404)
    if not data["can_edit"]:
        abort(403)
    key = data["seq"].get("key")
    if not key:
        abort(404)
    acc = re.sub(r"\s+", "", request.form.get("accession") or "").upper()
    back = redirect(url_for("species", cid=cid) + "#sequence")
    if not ACCESSION_RULES["genbank"][0].match(acc):
        flash(f"\"{acc}\" doesn't look like a GenBank accession such as MN908947.3.")
        return back
    try:
        info = ncbi.nucleotide(acc)
        if not info["found"]:
            flash(f"NCBI has no sequence {acc}.")
            return back
        if info["length"] and info["length"] > 2_000_000:
            flash(f"{acc} is {info['length']:,} bp, too long to keep on a record. Link it from a sequencing record instead.")
            return back
        text = ncbi.genbank_text(info["accession"])
    except ncbi.Unreachable as e:
        flash(f"{e} The sequence was not changed.")
        return back
    try:
        parsed = seqtools.read_sequence_file(text or "")
        seq, err = core.records.clean_sequence(parsed["sequence"])
        if err or not seq:
            raise ValueError(err or "NCBI returned no sequence.")
    except ValueError as e:
        flash(f"The sequence was not changed. {e}")
        return back
    oid = data["org"]["organism_id"]
    conn = core.db()
    with audit.track(conn, oid, "sequence", f"Sequence loaded from GenBank {info['accession']} ({info['title'] or ''}): "
                                            f"{len(seq):,} bp, {len(parsed['features'])} feature(s)."):
        core.records.save_values(conn, oid, {
            key: seq, "_features": json.dumps(parsed["features"][:200]) if parsed["features"] else None,
            "_topology": "circular" if parsed["circular"] else "linear"})
        conn.execute("UPDATE organisms SET updated_at=datetime('now') WHERE organism_id=?", (oid,))
    conn.commit()
    conn.close()
    flash(f"Sequence saved from GenBank {info['accession']}: {len(seq):,} bp, {len(parsed['features'])} features.")
    return back


@bp.route("/sequences/<int:seq_id>/edit", methods=["GET", "POST"])
def sequence_edit(seq_id):
    conn = core.db()
    q = _get_seq(conn, seq_id)
    if not _project_writable(conn, q["project_id"]):
        conn.close()
        abort(403)
    if request.method == "POST" and request.form.get("ncbi_fill"):
        values, filled, msg = ncbi_fill(request.form)
        flash(msg)
        page = _seq_form_page(conn, q, values, linked_cid=request.form.get("collection_id"), filled=filled)
        conn.close()
        return page
    if request.method == "POST":
        pid = _chosen_project(conn, request.form)
        v, errors = _seq_values(conn, request.form)
        if pid is None:
            errors.append("Choose a project you can add records to.")
        if errors:
            for e in errors:
                flash(e)
            page = _seq_form_page(conn, q, request.form)
            conn.close()
            return page
        before = _seq_state(conn, seq_id)
        conn.execute(f"UPDATE sequence_records SET project_id=?, {', '.join(c + '=?' for c in v)}, "
                     "updated_at=datetime('now') WHERE seq_id=?", (pid, *v.values(), seq_id))
        after = _seq_state(conn, seq_id)
        if before != after:
            _seq_history(conn, seq_id, "edited", None, before, after)
        conn.commit()
        conn.close()
        flash("Sequence record saved.")
        return redirect(url_for("genomics.sequence", seq_id=seq_id))
    linked = None
    if q["organism_id"]:
        row = conn.execute("SELECT collection_id FROM organisms WHERE organism_id=?", (q["organism_id"],)).fetchone()
        linked = row["collection_id"] if row else None
    page = _seq_form_page(conn, q, linked_cid=linked)
    conn.close()
    return page


@bp.route("/sequences/<int:seq_id>/delete", methods=["POST"])
def sequence_delete(seq_id):
    conn = core.db()
    q = _get_seq(conn, seq_id)
    if not _project_writable(conn, q["project_id"]):
        conn.close()
        abort(403)
    before = _seq_state(conn, seq_id)
    # the history keeps every value it held, so nothing is lost from the record of what was there
    _seq_history(conn, seq_id, "deleted", "Sequencing record deleted. Its values before deletion are listed.",
                 before, {})
    conn.execute("DELETE FROM sequence_files WHERE seq_id=?", (seq_id,))
    conn.execute("DELETE FROM sequence_records WHERE seq_id=?", (seq_id,))
    conn.commit()
    conn.close()
    flash(f"{seq_label(seq_id)} deleted. The data files themselves were not touched.")
    return redirect(url_for("genomics.sequences"))


@bp.route("/sequences/<int:seq_id>/files", methods=["POST"])
def sequence_file_add(seq_id):
    conn = core.db()
    q = _get_seq(conn, seq_id)
    if not _project_writable(conn, q["project_id"]):
        conn.close()
        abort(403)
    kind = request.form.get("kind", "")
    ref, err = check_file_ref(request.form.get("path"), request.form.get("checksum_type"),
                              request.form.get("checksum"), request.form.get("size_bytes"))
    if kind not in dict(FILE_KINDS):
        err = err or "Choose what kind of file this is."
    if err:
        conn.close()
        flash(err)
        return redirect(url_for("genomics.sequence", seq_id=seq_id) + "#files")
    try:
        before = _seq_state(conn, seq_id)
        conn.execute("INSERT INTO sequence_files (seq_id, tenant_id, kind, path, checksum_type, checksum, size_bytes, "
                     "added_by) VALUES (?,?,?,?,?,?,?,?)",
                     (seq_id, q["tenant_id"], kind, ref["path"], ref["checksum_type"], ref["checksum"],
                      ref["size_bytes"], _who()))
        _seq_history(conn, seq_id, "edited", "File reference added.", before, _seq_state(conn, seq_id))
        conn.commit()
        flash("File reference added.")
    except core.sqlite3.IntegrityError:
        flash("That path is already listed on this record.")
    conn.close()
    return redirect(url_for("genomics.sequence", seq_id=seq_id) + "#files")


def _seq_file_dir(tenant_id):
    d = core.UPLOAD_DIR / "seqfiles" / str(tenant_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


@bp.route("/sequences/<int:seq_id>/files/upload", methods=["POST"])
def sequence_file_upload(seq_id):
    """Keep an assembly, annotation or reference sequence file on the record itself."""
    conn = core.db()
    q = _get_seq(conn, seq_id)
    if not _project_writable(conn, q["project_id"]):
        conn.close()
        abort(403)
    back = redirect(url_for("genomics.sequence", seq_id=seq_id) + "#files")
    kind = request.form.get("kind", "")
    f = request.files.get("file")
    if kind not in SEQ_UPLOAD_KINDS:
        conn.close()
        flash("Only an assembly, an annotation or another small sequence file can be kept here. "
              "Raw reads stay where the lab keeps them: add them as a path and a checksum below.")
        return back
    if f is None or not (f.filename or "").strip():
        conn.close()
        flash("Choose a file to upload.")
        return back
    name = Path(f.filename).name
    stem = name[:-3] if name.lower().endswith(".gz") else name
    ext = Path(stem).suffix.lower()
    if ext not in SEQ_UPLOAD_EXT:
        conn.close()
        flash("That file type isn't accepted here. Upload FASTA, GenBank, EMBL, GFF or a plain "
              "text or table file, on its own or gzipped.")
        return back
    blob = f.read(int(SEQ_UPLOAD_MAX_MB * 1024 * 1024) + 1)
    if len(blob) > SEQ_UPLOAD_MAX_MB * 1024 * 1024:
        conn.close()
        flash(f"That file is over {SEQ_UPLOAD_MAX_MB:g} MB. Keep large data where the lab keeps it "
              "and add it as a path and a checksum below.")
        return back
    if not blob:
        conn.close()
        flash("That file is empty.")
        return back
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", name)[:120] or "sequence.txt"
    stored = f"seq{seq_id}-{secrets.token_hex(4)}-{safe}"
    dest = _seq_file_dir(q["tenant_id"]) / stored
    dest.write_bytes(blob)
    rel = dest.relative_to(core.DATA_DIR).as_posix()
    digest = hashlib.sha256(blob).hexdigest()
    try:
        before = _seq_state(conn, seq_id)
        conn.execute("INSERT INTO sequence_files (seq_id, tenant_id, kind, path, checksum_type, checksum, "
                     "size_bytes, added_by, stored_path, filename) VALUES (?,?,?,?,'sha256',?,?,?,?,?)",
                     (seq_id, q["tenant_id"], kind, f"uploaded:{stored}", digest, len(blob), _who(), rel, name))
        _seq_history(conn, seq_id, "edited", f"File uploaded: {name}", before, _seq_state(conn, seq_id))
        conn.commit()
        flash(f"{name} uploaded, {len(blob):,} bytes, SHA-256 recorded.")
    except core.sqlite3.IntegrityError:
        dest.unlink(missing_ok=True)
        flash("That file is already on this record.")
    conn.close()
    return back


@bp.route("/sequences/<int:seq_id>/files/<int:file_id>/download")
def sequence_file_download(seq_id, file_id):
    conn = core.db()
    q = _get_seq(conn, seq_id)          # aborts if the viewer cannot see the record
    row = conn.execute("SELECT * FROM sequence_files WHERE file_id=? AND seq_id=? AND tenant_id=?",
                       (file_id, seq_id, q["tenant_id"])).fetchone()
    conn.close()
    if row is None or not row["stored_path"]:
        abort(404)
    path = core.DATA_DIR / row["stored_path"]
    if not path.is_file():
        abort(404)
    resp = send_file(path, mimetype="application/octet-stream", as_attachment=True,
                     download_name=row["filename"] or "sequence.txt", max_age=0)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


@bp.route("/sequences/<int:seq_id>/files/<int:file_id>/delete", methods=["POST"])
def sequence_file_delete(seq_id, file_id):
    conn = core.db()
    q = _get_seq(conn, seq_id)
    if not _project_writable(conn, q["project_id"]):
        conn.close()
        abort(403)
    row = conn.execute("SELECT * FROM sequence_files WHERE file_id=? AND seq_id=?",
                       (file_id, seq_id)).fetchone()
    stored = row["stored_path"] if row is not None else None
    before = _seq_state(conn, seq_id)
    conn.execute("DELETE FROM sequence_files WHERE file_id=? AND seq_id=?", (file_id, seq_id))
    _seq_history(conn, seq_id, "edited",
                 "File deleted." if stored else "File reference removed.", before, _seq_state(conn, seq_id))
    conn.commit()
    conn.close()
    if stored:
        # The lab has no other copy of an uploaded file, so it goes only when the row goes.
        (core.DATA_DIR / stored).unlink(missing_ok=True)
        flash("File deleted.")
    else:
        flash("File reference removed. The file itself was not touched.")
    return redirect(url_for("genomics.sequence", seq_id=seq_id) + "#files")


EXPORT_TABLES = ["sequence_records", "sequence_files", "ncbi_checks"]
