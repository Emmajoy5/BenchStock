"""In silico PCR, restriction digests, primer checks and gel pictures.

Pure Python, no extra packages. Used by the DNA tools pages (moltools.py).

- digest(): fragments from one or more enzymes, on a circular or linear
  sequence, with cut positions taken from each enzyme's real cut offsets
  (so BsaI and the other Type IIS enzymes cut outside their site).
- pcr(): where each primer binds (allowing a few mismatches, but not in the
  last bases at the 3' end), and the products a pair would make, including
  5' tails such as restriction sites or Gibson overlaps.
- primer_report() and pair_report(): Tm under the reaction's salt, GC clamp,
  runs, hairpins and dimers with their free energy (ΔG at 37 °C).
- gel_svg(): an agarose gel picture with a ladder. Migration is drawn on a
  log scale, which is a fair guide but not an exact prediction.
"""
import math
import re
from html import escape

import seqtools

COMP = {"A": "T", "T": "A", "G": "C", "C": "G"}
R_KCAL = 0.0019872
T37 = 310.15


def revcomp(s):
    return seqtools.revcomp(s)


# --------------------------------------------------------------------------- #
# Enzymes: recognition site and where each strand is cut, counted from the
# first base of the site on the top strand (EcoRI G^AATTC is 1 and 5).
# --------------------------------------------------------------------------- #
ENZYMES = {
    "AatII": ("GACGTC", 5, 1), "AccI": ("GTMKAC", 2, 4), "AflII": ("CTTAAG", 1, 5), "AgeI": ("ACCGGT", 1, 5),
    "AluI": ("AGCT", 2, 2), "ApaI": ("GGGCCC", 5, 1), "AscI": ("GGCGCGCC", 2, 6), "AseI": ("ATTAAT", 2, 4),
    "AvaI": ("CYCGRG", 1, 5), "AvrII": ("CCTAGG", 1, 5), "BamHI": ("GGATCC", 1, 5), "BanII": ("GRGCYC", 5, 1),
    "BbsI": ("GAAGAC", 8, 12), "BclI": ("TGATCA", 1, 5), "BglII": ("AGATCT", 1, 5), "BsaI": ("GGTCTC", 7, 11),
    "BsiWI": ("CGTACG", 1, 5), "BsmBI": ("CGTCTC", 7, 11), "BspEI": ("TCCGGA", 1, 5), "BspHI": ("TCATGA", 1, 5),
    "BsrGI": ("TGTACA", 1, 5), "BstBI": ("TTCGAA", 2, 4), "BstEII": ("GGTNACC", 1, 6), "BstXI": ("CCANNNNNNTGG", 8, 4),
    "Bsu36I": ("CCTNAGG", 2, 5), "ClaI": ("ATCGAT", 2, 4), "DraI": ("TTTAAA", 3, 3), "EagI": ("CGGCCG", 1, 5),
    "EcoNI": ("CCTNNNNNAGG", 5, 6), "EcoRI": ("GAATTC", 1, 5), "EcoRV": ("GATATC", 3, 3), "FseI": ("GGCCGGCC", 6, 2),
    "HaeIII": ("GGCC", 2, 2), "HincII": ("GTYRAC", 3, 3), "HindIII": ("AAGCTT", 1, 5), "HpaI": ("GTTAAC", 3, 3),
    "KasI": ("GGCGCC", 1, 5), "KpnI": ("GGTACC", 5, 1), "MfeI": ("CAATTG", 1, 5), "MluI": ("ACGCGT", 1, 5),
    "MscI": ("TGGCCA", 3, 3), "MspI": ("CCGG", 1, 3), "NaeI": ("GCCGGC", 3, 3), "NarI": ("GGCGCC", 2, 4),
    "NcoI": ("CCATGG", 1, 5), "NdeI": ("CATATG", 2, 4), "NgoMIV": ("GCCGGC", 1, 5), "NheI": ("GCTAGC", 1, 5),
    "NotI": ("GCGGCCGC", 2, 6), "NruI": ("TCGCGA", 3, 3), "NsiI": ("ATGCAT", 5, 1), "PacI": ("TTAATTAA", 5, 3),
    "PciI": ("ACATGT", 1, 5), "PmeI": ("GTTTAAAC", 4, 4), "PstI": ("CTGCAG", 5, 1), "PvuI": ("CGATCG", 4, 2),
    "PvuII": ("CAGCTG", 3, 3), "SacI": ("GAGCTC", 5, 1), "SacII": ("CCGCGG", 4, 2), "SalI": ("GTCGAC", 1, 5),
    "SapI": ("GCTCTTC", 8, 11), "Sau3AI": ("GATC", 0, 4), "SbfI": ("CCTGCAGG", 6, 2), "ScaI": ("AGTACT", 3, 3),
    "SfiI": ("GGCCNNNNNGGCC", 8, 5), "SmaI": ("CCCGGG", 3, 3), "SnaBI": ("TACGTA", 3, 3), "SpeI": ("ACTAGT", 1, 5),
    "SphI": ("GCATGC", 5, 1), "SspI": ("AATATT", 3, 3), "StuI": ("AGGCCT", 3, 3), "StyI": ("CCWWGG", 1, 5),
    "SwaI": ("ATTTAAAT", 4, 4), "TaqI": ("TCGA", 1, 3), "XbaI": ("TCTAGA", 1, 5), "XhoI": ("CTCGAG", 1, 5),
    "XmaI": ("CCCGGG", 1, 5), "XmnI": ("GAANNNNTTC", 5, 5), "ZraI": ("GACGTC", 3, 3),
}
ENZYME_BY_LOWER = {k.lower(): k for k in ENZYMES}
# Blocked by Dam or Dcm methylation when the site overlaps GATC or CCWGG, which is
# usual in DNA from common E. coli strains (DH5α, TOP10). Shown as a reminder.
METHYLATION_NOTES = {"BclI": "Dam", "XbaI": "Dam, when the site overlaps GATC", "ClaI": "Dam, when the site overlaps GATC",
                     "StuI": "Dcm, when the site overlaps CCWGG", "ApaI": "Dcm, when the site overlaps CCWGG",
                     "AvaI": "none in practice", "EcoRII": "Dcm"}

IUPAC_RX = {"A": "A", "C": "C", "G": "G", "T": "T", "R": "[AG]", "Y": "[CT]", "S": "[GC]", "W": "[AT]",
            "K": "[GT]", "M": "[AC]", "B": "[CGT]", "D": "[AGT]", "H": "[ACT]", "V": "[ACG]", "N": "[ACGT]"}


def _site_rx(site):
    return "".join(IUPAC_RX[c] for c in site)


def enzyme_names(text):
    """'EcoRI, bamhi xhoI' -> (['EcoRI', 'BamHI', 'XhoI'], ['unknown names'])."""
    names, unknown = [], []
    for w in re.split(r"[\s,;+/]+", text or ""):
        if not w:
            continue
        n = ENZYME_BY_LOWER.get(w.lower())
        if n and n not in names:
            names.append(n)
        elif not n:
            unknown.append(w)
    return names, unknown


def cut_sites(seq, name, circular=True):
    """Top-strand cut positions for one enzyme: each is the number of bases
    before the cut (0..len-1), so the cut falls between seq[p-1] and seq[p]."""
    site, c1, c2 = ENZYMES[name]
    n = len(seq)
    if n == 0:
        return []
    k = len(site)
    span = max(k, c1, c2) + 2
    text = seq + (seq[:span] if circular else "")
    cuts = set()
    rx = re.compile(f"(?=({_site_rx(site)}))")
    for m in rx.finditer(text):
        i = m.start()
        if i >= n:
            break
        p = i + c1
        if circular or 0 < p < n:
            cuts.add(p % n)
    rc = revcomp(site)
    if rc != site:
        rxr = re.compile(f"(?=({_site_rx(rc)}))")
        lead = max(0, c2 - k)          # Type IIS sites that cut before the reverse site
        text_r = (seq[-lead:] if circular and lead else "") + seq + (seq[:span] if circular else "")
        for m in rxr.finditer(text_r):
            i = m.start() - (lead if circular else 0)
            if i >= n:
                break
            if i < -lead:
                continue
            p = i + k - c2
            if circular:
                cuts.add(p % n)
            elif 0 < p < n:
                cuts.add(p)
    return sorted(cuts)


def digest(seq, names, circular=True):
    """dict(cuts=[(position, enzyme)], fragments=[dict(start, end, size, left, right)])
    with 1-based inclusive fragment ends. An uncut circle gives one fragment
    marked uncut."""
    n = len(seq)
    cuts = {}
    for name in names:
        for p in cut_sites(seq, name, circular):
            cuts.setdefault(p, []).append(name)
    pos = sorted(cuts)
    frags = []
    if not pos:
        frags.append(dict(start=1, end=n, size=n, left=None, right=None, uncut=circular))
    elif circular:
        for i, p in enumerate(pos):
            q = pos[(i + 1) % len(pos)]
            size = (q - p) % n or n
            frags.append(dict(start=p + 1, end=q if q else n, size=size, left="/".join(cuts[p]),
                              right="/".join(cuts[q]), uncut=False))
    else:
        edges = [0] + pos + [n]
        for a, b in zip(edges, edges[1:]):
            if b > a:
                frags.append(dict(start=a + 1, end=b, size=b - a, left="/".join(cuts[a]) if a in cuts else None,
                                  right="/".join(cuts[b]) if b in cuts else None, uncut=False))
    frags.sort(key=lambda f: -f["size"])
    return dict(cuts=[(p + 1, "/".join(cuts[p])) for p in pos], fragments=frags)


def cutter_counts(seq, circular=True):
    """{enzyme: number of cuts} for every enzyme in the table."""
    return {name: len(cut_sites(seq, name, circular)) for name in ENZYMES}


# --------------------------------------------------------------------------- #
# Thermodynamics
# --------------------------------------------------------------------------- #
def _dg(pair):
    dh, ds = seqtools.NN[pair]
    return dh - T37 * ds / 1000.0


def na_equivalent(na_mm=50.0, mg_mm=0.0, dntp_mm=0.0):
    """Monovalent salt with magnesium counted in (von Ahsen et al. 2001):
    Na+ + 120 x sqrt(free Mg2+), in mM. dNTPs bind Mg2+ one to one."""
    free_mg = max(0.0, (mg_mm or 0) - (dntp_mm or 0))
    return (na_mm or 0) + 120.0 * math.sqrt(free_mg)


def tm(seq, na_mm=50.0, mg_mm=0.0, dntp_mm=0.0, oligo_nm=250.0):
    return seqtools.tm_nn(seq, na_equivalent(na_mm, mg_mm, dntp_mm), oligo_nm)


HAIRPIN_LOOP = {3: 3.5, 4: 3.5, 5: 3.3, 6: 4.0, 7: 4.2, 8: 4.3, 9: 4.5, 10: 4.6, 12: 5.0, 14: 5.1, 16: 5.3,
                18: 5.5, 20: 5.7, 25: 6.1, 30: 6.3}          # SantaLucia and Hicks 2004, kcal/mol at 37 °C


def _loop_dg(n):
    if n in HAIRPIN_LOOP:
        return HAIRPIN_LOOP[n]
    if n > 30:
        return 6.3 + 2.44 * R_KCAL * T37 * math.log(n / 30.0)
    keys = sorted(HAIRPIN_LOOP)
    lo = max(k for k in keys if k < n)
    hi = min(k for k in keys if k > n)
    return HAIRPIN_LOOP[lo] + (HAIRPIN_LOOP[hi] - HAIRPIN_LOOP[lo]) * (n - lo) / (hi - lo)


def _pairs(a, b):
    return COMP.get(a) == b


def hairpin(seq):
    """The most stable hairpin (a stem of at least 3 base pairs and a loop of
    at least 3): dict(dg, stem, loop, start, end, three_prime) or None."""
    n = len(seq)
    if n < 9 or n > 200 or set(seq) - set("ACGT"):
        return None
    best = None
    for i in range(n):
        for j in range(n - 1, i + 6, -1):
            if not _pairs(seq[i], seq[j]):
                continue
            if i > 0 and j < n - 1 and _pairs(seq[i - 1], seq[j + 1]):
                continue                                   # not the outer end of this stem
            stem = 0
            while i + stem < j - stem and _pairs(seq[i + stem], seq[j - stem]):
                stem += 1
                loop = (j - stem) - (i + stem) + 1
                if stem < 3 or loop < 3:
                    continue
                dg = sum(_dg(seq[i + k:i + k + 2]) for k in range(stem - 1)) + _loop_dg(loop)
                if best is None or dg < best["dg"]:
                    best = dict(dg=round(dg, 2), stem=stem, loop=loop, start=i + 1, end=j + 1,
                                three_prime=j >= n - 2)
    return best if best and best["dg"] < 0 else None


def dimer(a, b):
    """The most stable run of base pairs between a and b (both written 5'->3',
    lined up antiparallel): dict(dg, length, a_from, a_to, b_from, b_to,
    three_prime, drawing) or None. Single runs only; a mismatch ends a run."""
    if not a or not b or set(a + b) - set("ACGT"):
        return None
    rb = b[::-1]                       # b written 3'->5'
    best = None
    for shift in range(-(len(rb) - 1), len(a)):
        i = max(0, shift)
        while i < len(a) and i - shift < len(rb):
            if not _pairs(a[i], rb[i - shift]):
                i += 1
                continue
            j = i
            while j < len(a) and j - shift < len(rb) and _pairs(a[j], rb[j - shift]):
                j += 1
            length = j - i
            if length >= 3:
                dg = 1.96 + sum(_dg(a[k:k + 2]) for k in range(i, j - 1))
                a_end3 = j - 1 == len(a) - 1
                b_end3 = (len(b) - 1 - (i - shift)) == len(b) - 1
                if best is None or dg < best["dg"]:
                    best = dict(dg=round(dg, 2), length=length, a_from=i + 1, a_to=j,
                                b_from=len(b) - (j - 1 - shift), b_to=len(b) - (i - shift),
                                three_prime=a_end3 or b_end3, shift=shift)
            i = j
    if best:
        best["drawing"] = _dimer_drawing(a, b, best)
    return best if best and best["dg"] < 0 else None


def _dimer_drawing(a, b, d):
    """Three lines of text showing the pairing."""
    shift = d["shift"]
    rb = b[::-1]
    left = min(0, shift)
    top = " " * (0 - left) + a
    bottom = " " * (shift - left) + rb
    mid = []
    for k in range(max(len(top), len(bottom))):
        x = top[k] if k < len(top) else " "
        y = bottom[k] if k < len(bottom) else " "
        in_run = d["a_from"] - 1 <= k + left <= d["a_to"] - 1
        mid.append("|" if (x != " " and y != " " and _pairs(x, y) and in_run) else " ")
    return "5' " + top + " 3'\n   " + "".join(mid).rstrip() + "\n3' " + bottom + " 5'"


def runs(seq):
    """Longest single-base run and dinucleotide repeat."""
    single = max((len(m.group(0)) for m in re.finditer(r"(A+|C+|G+|T+)", seq)), default=0)
    di = 0
    for k in range(len(seq) - 3):
        unit = seq[k:k + 2]
        if unit[0] == unit[1]:
            continue
        r = 1
        while seq[k + 2 * r:k + 2 * r + 2] == unit:
            r += 1
        di = max(di, r)
    return single, di


LEVELS = ("ok", "caution", "problem")


def _worse(a, b):
    return a if LEVELS.index(a) >= LEVELS.index(b) else b


def primer_report(seq, conditions=None, anneal=None):
    """Everything about one primer, with a level for each check. anneal is the
    part that binds the template, when the primer has a 5' tail."""
    c = conditions or {}
    seq = seq or ""
    bind = anneal or seq
    t = tm(bind, c.get("na", 50), c.get("mg", 0), c.get("dntp", 0), c.get("oligo", 250))
    t_full = tm(seq, c.get("na", 50), c.get("mg", 0), c.get("dntp", 0), c.get("oligo", 250)) if anneal else None
    gc = seqtools.gc_percent(bind)
    last5 = bind[-5:]
    clamp = sum(1 for x in last5 if x in "GC")
    single, di = runs(bind)
    hp = hairpin(seq)
    sd = dimer(seq, seq)
    checks = []

    def add(name, level, text):
        checks.append(dict(name=name, level=level, text=text))

    n = len(bind)
    add("Length", "ok" if 18 <= n <= 30 else ("caution" if 15 <= n <= 35 else "problem"),
        f"{n} bases" + (" binding the template" if anneal else "") + (". 18 to 30 is usual." if not 18 <= n <= 30 else ""))
    if t is None:
        add("Tm", "caution", "No Tm for ambiguous bases or very short sequences.")
    else:
        add("Tm", "ok" if 52 <= t <= 68 else ("caution" if 45 <= t <= 75 else "problem"), f"{t} °C")
    add("GC", "ok" if 40 <= gc <= 60 else ("caution" if 30 <= gc <= 70 else "problem"), f"{gc}%")
    add("GC clamp", "ok" if 1 <= clamp <= 3 else "caution",
        f"{clamp} G or C in the last 5 bases" + ("" if 1 <= clamp <= 3 else
                                                  (". None makes the 3' end weak." if clamp == 0 else
                                                   ". More than 3 can prime in the wrong places.")))
    add("Runs", "ok" if single <= 4 and di <= 4 else "caution",
        f"longest run {single}, longest dinucleotide repeat {di}" +
        ("" if single <= 4 and di <= 4 else ". Runs over 4 can slip."))
    if hp:
        lvl = "problem" if hp["dg"] <= (-3 if hp["three_prime"] else -6) else (
            "caution" if hp["dg"] <= (-2 if hp["three_prime"] else -3) else "ok")
        add("Hairpin", lvl, f"ΔG {hp['dg']} kcal/mol, {hp['stem']} bp stem" +
            (", with the 3' end in the stem" if hp["three_prime"] else ""))
    else:
        add("Hairpin", "ok", "none found")
    add("Self-dimer", *(_dimer_level(sd)))
    level = "ok"
    for ch in checks:
        level = _worse(level, ch["level"])
    return dict(seq=seq, anneal=bind if anneal else None, tm=t, tm_full=t_full, gc=gc, length=len(seq),
                hairpin=hp, self_dimer=sd, checks=checks, level=level)


def _dimer_level(d):
    if not d:
        return "ok", "none found"
    if d["three_prime"]:
        lvl = "problem" if d["dg"] <= -6 else ("caution" if d["dg"] <= -4 else "ok")
    else:
        lvl = "problem" if d["dg"] <= -9 else ("caution" if d["dg"] <= -6 else "ok")
    return lvl, (f"ΔG {d['dg']} kcal/mol over {d['length']} bp" +
                 (", at a 3' end, so it can be extended" if d["three_prime"] else ""))


def pair_report(fwd, rev, conditions=None, anneal_f=None, anneal_r=None):
    f = primer_report(fwd, conditions, anneal_f)
    r = primer_report(rev, conditions, anneal_r)
    cross = dimer(fwd, rev)
    lvl, text = _dimer_level(cross)
    pair_checks = [dict(name="Primer-dimer", level=lvl, text=text)]
    if f["tm"] is not None and r["tm"] is not None:
        diff = round(abs(f["tm"] - r["tm"]), 1)
        pair_checks.append(dict(name="Tm difference", level="ok" if diff <= 2 else ("caution" if diff <= 5 else "problem"),
                                text=f"{diff} °C" + ("" if diff <= 2 else ". Within 2 °C works best; the lower one "
                                                     "sets the annealing temperature.")))
        anneal_t = round(min(f["tm"], r["tm"]) - 3, 1)
    else:
        anneal_t = None
    level = _worse(_worse(f["level"], r["level"]), max((c["level"] for c in pair_checks), key=LEVELS.index))
    return dict(fwd=f, rev=r, cross=cross, checks=pair_checks, anneal_temp=anneal_t, level=level)


# --------------------------------------------------------------------------- #
# In silico PCR
# --------------------------------------------------------------------------- #
def primer_sites(primer, template, circular=False, max_mismatches=2, exact_3prime=3, core_len=18, name=""):
    """Where a primer anneals. Each site: strand (+1 binds and extends to the
    right, -1 to the left), three_prime (0-based template index of the base the
    3' end sits on), anneal (bases annealed, from the 3' end), tail (5' bases
    that hang off), mismatches (within the annealed part)."""
    n = len(template)
    if not primer or n == 0:
        return []
    core = primer[-min(core_len, len(primer)):]
    if len(core) < 12:
        return []
    sites = []
    for h in seqtools.find_matches(core, template, max_mismatches, circular):
        s = h["start"] - 1
        L = len(core)
        if h["strand"] == 1:
            tp = (s + L - 1) % n
            ok = all(seqtools._same(primer[-1 - k], template[(tp - k) % n]) for k in range(exact_3prime))
        else:
            tp = s % n
            ok = all(seqtools._same(COMP.get(primer[-1 - k], "N"), template[(tp + k) % n]) for k in range(exact_3prime))
        if not ok:
            continue
        # extend towards the 5' end while it still pairs (two mismatches in a row stop it)
        anneal, miss, run = L, h["mismatches"], 0
        k = L
        while k < len(primer):
            pos = (tp - k) if h["strand"] == 1 else (tp + k)
            if not circular and not 0 <= pos < n:
                break
            base = primer[-1 - k]
            t = template[pos % n]
            good = seqtools._same(base, t) if h["strand"] == 1 else seqtools._same(COMP.get(base, "N"), t)
            if good:
                run = 0
                k += 1
                anneal = k
            else:
                run += 1
                k += 1
                if run >= 2:
                    break
        miss = sum(1 for q in range(anneal)
                   if not (seqtools._same(primer[-1 - q], template[(tp - q) % n]) if h["strand"] == 1
                           else seqtools._same(COMP.get(primer[-1 - q], "N"), template[(tp + q) % n])))
        if circular and anneal > n:
            anneal = n
        sites.append(dict(name=name, strand=h["strand"], three_prime=tp, anneal=anneal, tail=len(primer) - anneal,
                          mismatches=miss, primer=primer,
                          start=((tp - anneal + 1) % n) + 1 if h["strand"] == 1 else tp + 1,
                          end=tp + 1 if h["strand"] == 1 else ((tp + anneal - 1) % n) + 1))
    uniq = {}
    for st in sites:
        key = (st["strand"], st["three_prime"])
        if key not in uniq or st["mismatches"] < uniq[key]["mismatches"]:
            uniq[key] = st
    return sorted(uniq.values(), key=lambda st: (st["mismatches"], st["three_prime"]))


def _segment(template, start, stop, circular):
    """template[start:stop] going round the circle when needed."""
    n = len(template)
    if stop <= start:
        return ""
    if not circular:
        return template[max(0, start):min(n, stop)]
    out = []
    i = start
    while i < stop:
        out.append(template[i % n])
        i += 1
    return "".join(out)


def pcr(template, primers, circular=False, max_mismatches=2, max_size=10000):
    """primers: [(name, sequence)]. Returns dict(sites, products). A product
    needs one site on each strand, the forward one upstream of the reverse."""
    n = len(template)
    sites = []
    for name, seq in primers:
        sites += primer_sites(seq, template, circular, max_mismatches, name=name)
    fwd = [s for s in sites if s["strand"] == 1]
    rev = [s for s in sites if s["strand"] == -1]
    products = []
    for f in fwd:
        for r in rev:
            d = r["three_prime"] - f["three_prime"]
            if circular:
                d %= n
            if d < 1:
                continue
            size = len(f["primer"]) + len(r["primer"]) + d - 1
            if size > max_size or size < max(len(f["primer"]), len(r["primer"])):
                continue
            # the forward primer, the template between the two 3' ends, then the reverse primer turned round
            middle = _segment(template, f["three_prime"] + 1, f["three_prime"] + d, circular)
            seq = f["primer"] + middle + revcomp(r["primer"])
            products.append(dict(size=len(seq), fwd=f, rev=r, sequence=seq, mismatches=f["mismatches"] + r["mismatches"],
                                 start=f["start"], end=r["end"],
                                 wraps=circular and r["three_prime"] < f["three_prime"]))
    products.sort(key=lambda p: (p["mismatches"], p["size"]))
    return dict(sites=sites, products=products, template_length=n, circular=circular)


# --------------------------------------------------------------------------- #
# Gel picture
# --------------------------------------------------------------------------- #
LADDERS = {
    "1kb": ("1 kb ladder", [10000, 8000, 6000, 5000, 4000, 3000, 2000, 1500, 1000, 500], {3000}),
    "1kbplus": ("1 kb Plus ladder", [10000, 8000, 6000, 5000, 4000, 3000, 2000, 1500, 1200, 1000, 900, 800, 700,
                                     600, 500, 400, 300, 200, 100], {3000, 1000, 500}),
    "100bp": ("100 bp ladder", [1517, 1200, 1000, 900, 800, 700, 600, 500, 400, 300, 200, 100], {500, 1000}),
}
AGAROSE = {"0.7": (400, 20000), "1": (250, 12000), "1.5": (150, 6000), "2": (80, 3000)}


def gel_svg(lanes, ladder="1kb", agarose="1", title=""):
    """lanes: [dict(label, bands=[(size, relative amount)])]. A dark gel with
    light bands, the ladder in the first lane."""
    lad_name, lad_sizes, bright = LADDERS.get(ladder, LADDERS["1kb"])
    lo, hi = AGAROSE.get(agarose, AGAROSE["1"])
    lane_w, gap, left, top, height = 54, 14, 64, 46, 330
    all_lanes = [dict(label=lad_name, bands=[(s, 2.0 if s in bright else 1.0) for s in lad_sizes], ladder=True)] + list(lanes)
    width = left + len(all_lanes) * (lane_w + gap) + 20
    total_h = top + height + 34

    def y(size):
        s = min(max(size, lo * 0.85), hi * 1.15)
        frac = (math.log10(hi * 1.15) - math.log10(s)) / (math.log10(hi * 1.15) - math.log10(lo * 0.85))
        return top + 10 + frac * (height - 20)

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {total_h}" class="gel" role="img" '
           f'aria-label="{escape(title or "Gel")}: {len(lanes)} lane{"s" if len(lanes) != 1 else ""} and a {escape(lad_name)}">',
           f"<title>{escape(title or 'Gel')}</title>",
           f'<rect x="0" y="0" width="{width}" height="{total_h}" fill="#ffffff"/>',
           f'<rect x="{left - 10}" y="{top - 8}" width="{width - left - 2}" height="{height + 16}" rx="6" fill="#16181d"/>']
    for idx, lane in enumerate(all_lanes):
        x = left + idx * (lane_w + gap)
        out.append(f'<rect x="{x}" y="{top}" width="{lane_w}" height="6" fill="#3a3f4a"/>')
        label = escape(str(lane["label"])[:14])
        out.append(f'<text x="{x + lane_w / 2}" y="{top - 14}" text-anchor="middle" font-size="11" fill="#172033">'
                   f'{label}</text>')
        bands = lane["bands"]
        if not bands:
            continue
        top_amount = max(a for _, a in bands) or 1
        for size, amount in bands:
            yy = y(size)
            op = 0.35 + 0.65 * min(1.0, amount / top_amount)
            off = ""
            if size < lo * 0.85:
                off = " (ran off the bottom of this gel)"
            elif size > hi * 1.15:
                off = " (too big to separate on this gel)"
            out.append(f'<rect x="{x + 3}" y="{yy - 2.5:.1f}" width="{lane_w - 6}" height="5" rx="2" fill="#f4f7ff" '
                       f'opacity="{op:.2f}"><title>{size:,} bp{off}</title></rect>')
            if lane.get("ladder"):
                out.append(f'<text x="{x - 14}" y="{yy + 3.5:.1f}" text-anchor="end" font-size="10" fill="#172033">'
                           f'{size:,}</text>')
    out.append(f'<text x="{left - 10}" y="{total_h - 10}" font-size="10" fill="#4b5565">{escape(agarose)}% agarose. '
               f'Positions are approximate; uncut plasmid is not drawn.</text>')
    out.append("</svg>")
    return "".join(out)


# --------------------------------------------------------------------------- #
# Translation, for the effect of a difference in a coding sequence
# --------------------------------------------------------------------------- #
_BASES = "TCAG"
_AA = "FFLLSSSSYY**CC*WLLLLPPPPHHQQRRRRIIIMTTTTNNKKSSRRVVVVAAAADDEEGGGG"
CODON = {a + b + c: _AA[16 * i + 4 * j + k] for i, a in enumerate(_BASES) for j, b in enumerate(_BASES)
         for k, c in enumerate(_BASES)}
AA3 = dict(A="Ala", R="Arg", N="Asn", D="Asp", C="Cys", Q="Gln", E="Glu", G="Gly", H="His", I="Ile", L="Leu",
           K="Lys", M="Met", F="Phe", P="Pro", S="Ser", T="Thr", W="Trp", Y="Tyr", V="Val")
AA3["*"] = "stop"


def translate(seq):
    return "".join(CODON.get(seq[i:i + 3], "X") for i in range(0, len(seq) - 2, 3))
