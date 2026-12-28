"""Looking things up at NCBI.

- assembly(): a genome assembly (GCA_ or GCF_) from NCBI Datasets: organism,
  strain, level, length, GC, contigs, N50, BioSample and BioProject.
- nucleotide(): a GenBank or RefSeq sequence summary (title, length,
  organism, topology).
- genbank_text(): the GenBank flat file for a sequence, to fill a plasmid.
- exists(): whether a BioProject, BioSample, SRA run, GenBank or assembly
  accession is real and public, with its title and organism.

Requests go to eutils.ncbi.nlm.nih.gov and api.ncbi.nlm.nih.gov only, with a
short timeout, no more than three a second (ten with NCBI_API_KEY), and are
remembered for 15 minutes. Set NCBI_LOOKUPS=0 for an installation with no
internet access; the buttons are then hidden.

Run "python ncbi.py GCF_000005845.2 SAMN02604091" on the server to check
that NCBI can be reached and the answers read.
"""
import html
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
DATASETS = "https://api.ncbi.nlm.nih.gov/datasets/v2/"
TIMEOUT = 12
CACHE_SECONDS = 15 * 60


def enabled():
    return os.environ.get("NCBI_LOOKUPS", "1").strip().lower() not in ("0", "no", "off", "false")


def _key():
    return os.environ.get("NCBI_API_KEY", "").strip()


class Unreachable(Exception):
    """NCBI could not be reached or answered with an error."""


_lock = threading.Lock()
_last = [0.0]
_cache = {}


def _http_fetch(url, headers):
    """(status, body bytes). The tests replace this function."""
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.status, r.read(20 * 1024 * 1024)
    except urllib.error.HTTPError as e:
        return e.code, e.read(1024 * 1024) if e.fp else b""


fetch = _http_fetch


def _get(url, params=None, as_json=True):
    params = dict(params or {})
    headers = {"User-Agent": "BenchStock (lab stock manager)", "Accept": "application/json" if as_json else "*/*"}
    if url.startswith(EUTILS):
        params.setdefault("tool", "benchstock")
        email = os.environ.get("NCBI_EMAIL", "").strip()
        if email:
            params.setdefault("email", email)
        if _key():
            params["api_key"] = _key()
    elif _key():
        headers["api-key"] = _key()
    full = url + ("?" + urllib.parse.urlencode(params) if params else "")
    cache_key = full.replace(_key(), "") if _key() else full
    hit = _cache.get(cache_key)
    if hit and time.time() - hit[0] < CACHE_SECONDS:
        return hit[1]
    if not enabled():
        raise Unreachable("NCBI lookups are turned off on this installation.")
    with _lock:                                   # NCBI asks for at most 3 requests a second without a key
        wait = (0.11 if _key() else 0.34) - (time.time() - _last[0])
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()
    try:
        status, body = fetch(full, headers)
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise Unreachable(f"NCBI could not be reached ({getattr(e, 'reason', e)}).")
    if status == 404:
        result = None
    elif status == 429:
        raise Unreachable("NCBI asked us to slow down. Try again in a minute.")
    elif status >= 400:
        raise Unreachable(f"NCBI answered with an error (HTTP {status}).")
    elif as_json:
        try:
            result = json.loads(body.decode("utf-8", "replace") or "null")
        except ValueError:
            raise Unreachable("NCBI's answer could not be read.")
    else:
        result = body.decode("utf-8", "replace")
    if len(_cache) > 500:
        _cache.clear()
    _cache[cache_key] = (time.time(), result)
    return result


def _int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def _float(v):
    try:
        return round(float(v), 2)
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------- #
# Assemblies (NCBI Datasets)
# --------------------------------------------------------------------------- #
def assembly(acc):
    data = _get(DATASETS + f"genome/accession/{urllib.parse.quote(acc)}/dataset_report")
    reports = (data or {}).get("reports") or []
    if not reports:
        return dict(found=False, accession=acc)
    r = reports[0]
    org = r.get("organism") or {}
    info = r.get("assembly_info") or {}
    stats = r.get("assembly_stats") or {}
    ann = r.get("annotation_info") or {}
    genes = ((ann.get("stats") or {}).get("gene_counts") or {})
    projects = []
    for lineage in info.get("bioproject_lineage") or []:
        for p in lineage.get("bioprojects") or []:
            if p.get("accession") and p["accession"] not in projects:
                projects.append(p["accession"])
    infra = org.get("infraspecific_names") or {}
    checkm = r.get("checkm_info") or {}
    return dict(
        found=True, accession=r.get("accession") or acc, current=r.get("current_accession"),
        paired=r.get("paired_accession"), organism=org.get("organism_name"), taxid=_int(org.get("tax_id")),
        strain=infra.get("strain") or infra.get("isolate") or infra.get("cultivar"),
        name=info.get("assembly_name"), level=info.get("assembly_level"), status=info.get("assembly_status"),
        release_date=info.get("release_date"), submitter=info.get("submitter"),
        refseq_category=info.get("refseq_category"), sequencing_tech=info.get("sequencing_tech"),
        biosample=(info.get("biosample") or {}).get("accession"), bioprojects=projects,
        length=_int(stats.get("total_sequence_length")), gc=_float(stats.get("gc_percent")),
        contigs=_int(stats.get("number_of_contigs")), contig_n50=_int(stats.get("contig_n50")),
        scaffolds=_int(stats.get("number_of_scaffolds")), scaffold_n50=_int(stats.get("scaffold_n50")),
        chromosomes=_int(stats.get("total_number_of_chromosomes")),
        genes=_int(genes.get("total")), protein_coding=_int(genes.get("protein_coding")),
        completeness=_float(checkm.get("completeness")), contamination=_float(checkm.get("contamination")))


# --------------------------------------------------------------------------- #
# E-utilities
# --------------------------------------------------------------------------- #
def _esummary(db, ids):
    data = _get(EUTILS + "esummary.fcgi", dict(db=db, id=ids, retmode="json")) or {}
    res = data.get("result") or {}
    out = []
    for uid in res.get("uids") or []:
        item = res.get(uid) or {}
        if item and not item.get("error"):
            out.append(item)
    return out


def _esearch(db, term):
    data = _get(EUTILS + "esearch.fcgi", dict(db=db, term=term, retmode="json", retmax="5")) or {}
    return (data.get("esearchresult") or {}).get("idlist") or []


def nucleotide(acc):
    items = _esummary("nuccore", acc)
    base = acc.split(".")[0].upper()
    item = next((i for i in items if (i.get("accessionversion") or i.get("caption") or "").upper().split(".")[0] == base),
                None)
    if item is None:
        return dict(found=False, accession=acc)
    return dict(found=True, accession=item.get("accessionversion") or acc, title=item.get("title"),
                organism=item.get("organism"), taxid=_int(item.get("taxid")), length=_int(item.get("slen")),
                topology=item.get("topology"), molecule=item.get("biomol") or item.get("moltype"),
                created=item.get("createdate"), updated=item.get("updatedate"), status=item.get("status"))


def genbank_text(acc):
    return _get(EUTILS + "efetch.fcgi", dict(db="nuccore", id=acc, rettype="gbwithparts", retmode="text"), as_json=False)


def _xml_attr(xml, tag, attr):
    m = re.search(rf"<{tag}\b[^>]*\b{attr}=\"([^\"]*)\"", xml or "")
    return html.unescape(m.group(1)) if m else None


def _xml_text(xml, tag):
    m = re.search(rf"<{tag}\b[^>]*>([^<]*)</{tag}>", xml or "")
    return html.unescape(m.group(1)).strip() if m else None


def biosample(acc):
    ids = _esearch("biosample", f"{acc}[accn]")
    for item in _esummary("biosample", ",".join(ids)) if ids else []:
        if (item.get("accession") or "").upper() != acc.upper():
            continue
        sd = html.unescape(item.get("sampledata") or "")
        strain = None
        m = re.search(r'<Attribute[^>]*attribute_name="(?:strain|isolate)"[^>]*>([^<]+)</Attribute>', sd)
        if m:
            strain = m.group(1).strip()
        taxid = _int(item.get("taxonomy")) or _int(_xml_attr(sd, "Organism", "taxonomy_id"))
        return dict(found=True, accession=item.get("accession"), title=item.get("title"), organism=item.get("organism"),
                    taxid=taxid, strain=strain, date=item.get("publicationdate") or item.get("date"),
                    owner=item.get("organization"), sample=item.get("sourcesample"))
    return dict(found=False, accession=acc)


def bioproject(acc):
    ids = _esearch("bioproject", f"{acc}[PRJA]")
    for item in _esummary("bioproject", ",".join(ids)) if ids else []:
        if (item.get("project_acc") or "").upper() != acc.upper():
            continue
        return dict(found=True, accession=item.get("project_acc"), title=item.get("project_title") or item.get("project_name"),
                    organism=item.get("organism_name"), taxid=_int(item.get("taxid")),
                    date=(item.get("registration_date") or "")[:10] or None)
    return dict(found=False, accession=acc)


def sra_run(acc):
    ids = _esearch("sra", f"{acc}[ACCN]")
    for item in _esummary("sra", ",".join(ids)) if ids else []:
        runs = html.unescape(item.get("runs") or "")
        m = re.search(rf'<Run[^>]*acc="{re.escape(acc)}"[^>]*>', runs, re.I)
        if not m:
            continue                                  # a different run of the same experiment
        run_tag = m.group(0)
        exp = html.unescape(item.get("expxml") or "")
        return dict(found=True, accession=acc, title=_xml_text(exp, "Title"),
                    organism=_xml_attr(exp, "Organism", "ScientificName"), taxid=_int(_xml_attr(exp, "Organism", "taxid")),
                    platform=_xml_text(exp, "Platform"), instrument=_xml_attr(exp, "Platform", "instrument_model"),
                    bases=_int(_xml_attr(run_tag, "Run", "total_bases")), spots=_int(_xml_attr(run_tag, "Run", "total_spots")),
                    biosample=_xml_text(exp, "Biosample"), bioproject=_xml_text(exp, "Bioproject"),
                    date=(item.get("createdate") or "")[:10] or None)
    return dict(found=False, accession=acc)


def exists(kind, acc):
    """One accession of a sequencing record, looked up. kind as in genomics.ACCESSION_RULES."""
    if kind == "assembly":
        r = assembly(acc)
        if r["found"]:
            r["title"] = " ".join(x for x in (r.get("organism"), r.get("name"), r.get("level")) if x)
        return r
    if kind == "genbank":
        return nucleotide(acc)
    if kind == "biosample":
        return biosample(acc)
    if kind == "bioproject":
        return bioproject(acc)
    if kind == "sra_run":
        return sra_run(acc)
    raise ValueError(kind)


PLATFORM_WORDS = [("illumina", "Illumina"), ("nanopore", "Oxford Nanopore"), ("pacbio", "PacBio"),
                  ("ion torrent", "Ion Torrent"), ("dnbseq", "MGI / DNBSEQ"), ("bgiseq", "MGI / DNBSEQ"),
                  ("sanger", "Sanger (capillary)")]


def platform_from(text):
    t = (text or "").lower()
    found = [name for word, name in PLATFORM_WORDS if word in t]
    return found[0] if len(found) == 1 else None


if __name__ == "__main__":                       # a quick check from the server
    for a in sys.argv[1:] or ["GCF_000005845.2", "SAMN02604091", "PRJNA57779", "U00096.3"]:
        kind = ("assembly" if a.startswith("GC") else "biosample" if a.startswith("SAM") else
                "bioproject" if a.startswith("PRJ") else "sra_run" if a[:3] in ("SRR", "ERR", "DRR") else "genbank")
        try:
            print(a, json.dumps(exists(kind, a), indent=1))
        except Unreachable as e:
            print(a, "could not be checked:", e)
