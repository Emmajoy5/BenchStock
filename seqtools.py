"""Sequence tools for plasmids, oligos and other DNA records. Pure Python, no
extra packages.

- read_sequence_file(): GenBank or FASTA text to a sequence, its features and
  whether it is circular.
- oligo_properties(): length, GC content and melting temperature (nearest
  neighbour, SantaLucia 1998, 50 mM Na+, 250 nM oligo).
- unique_cutters(): common restriction enzymes that cut a plasmid once.
- plasmid_map_svg(): a circular map drawn from the sequence and its features.
- search(): records whose sequence contains a query or a near match, on either
  strand, allowing a few substitutions (not insertions or deletions).
"""
import math
import re
from html import escape

COMPLEMENT = str.maketrans("ACGTRYSWKMBDHVN", "TGCAYRSWMKVHDBN")


def revcomp(seq):
    return seq.translate(COMPLEMENT)[::-1]


def gc_percent(seq):
    if not seq:
        return 0.0
    gc = sum(1 for c in seq if c in "GCS")
    return round(100.0 * gc / len(seq), 1)


# --------------------------------------------------------------------------- #
# Melting temperature
# --------------------------------------------------------------------------- #
# SantaLucia (1998) unified parameters: dH kcal/mol, dS cal/(K mol)
NN = {"AA": (-7.9, -22.2), "TT": (-7.9, -22.2), "AT": (-7.2, -20.4), "TA": (-7.2, -21.3),
      "CA": (-8.5, -22.7), "TG": (-8.5, -22.7), "GT": (-8.4, -22.4), "AC": (-8.4, -22.4),
      "CT": (-7.8, -21.0), "AG": (-7.8, -21.0), "GA": (-8.2, -22.2), "TC": (-8.2, -22.2),
      "CG": (-10.6, -27.2), "GC": (-9.8, -24.4), "GG": (-8.0, -19.9), "CC": (-8.0, -19.9)}


def tm_nn(seq, na_mm=50.0, oligo_nm=250.0):
    """Melting temperature in °C by nearest neighbour, or None when the
    sequence has ambiguous bases or is too short."""
    if len(seq) < 8 or set(seq) - set("ACGT"):
        return None
    dh = sum(NN[seq[i:i + 2]][0] for i in range(len(seq) - 1))
    ds = sum(NN[seq[i:i + 2]][1] for i in range(len(seq) - 1))
    for end in (seq[0], seq[-1]):                      # terminal pairs
        if end in "GC":
            dh, ds = dh + 0.1, ds - 2.8
        else:
            dh, ds = dh + 2.3, ds + 4.1
    self_comp = seq == revcomp(seq)
    if self_comp:
        ds -= 1.4
    ds += 0.368 * (len(seq) - 1) * math.log(na_mm / 1000.0)
    ct = oligo_nm * 1e-9 / (1 if self_comp else 4)
    return round(dh * 1000.0 / (ds + 1.987 * math.log(ct)) - 273.15, 1)


def oligo_properties(seq):
    seq = seq or ""
    tm = tm_nn(seq)
    basic = None
    if seq and not set(seq) - set("ACGT"):
        a, t = seq.count("A"), seq.count("T")
        g, c = seq.count("G"), seq.count("C")
        basic = 2 * (a + t) + 4 * (g + c) if len(seq) < 14 else round(64.9 + 41 * (g + c - 16.4) / len(seq), 1)
    return dict(length=len(seq), gc=gc_percent(seq), tm=tm, tm_basic=basic,
                revcomp=revcomp(seq), three_prime=seq[-5:])


# --------------------------------------------------------------------------- #
# Reading GenBank and FASTA
# --------------------------------------------------------------------------- #
FEATURE_SKIP = {"source"}


def _parse_location(loc):
    """'complement(join(1..20,30..40))' -> (start, end, strand) using the outer bounds."""
    strand = -1 if "complement(" in loc else 1
    nums = [int(n) for n in re.findall(r"\d+", loc)]
    if not nums:
        return None
    return min(nums), max(nums), strand


def read_sequence_file(text):
    """Returns dict(name, sequence, features, circular) or raises ValueError."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        raise ValueError("The file is empty.")
    if text.lstrip().startswith(">"):
        lines = text.strip().split("\n")
        name = lines[0][1:].strip().split()[0] if lines[0][1:].strip() else ""
        seq = "".join(l.strip() for l in lines[1:] if not l.startswith(">"))
        if sum(1 for l in lines if l.startswith(">")) > 1:
            raise ValueError("The FASTA file holds more than one sequence. Upload one at a time.")
        return dict(name=name, sequence=seq, features=[], circular=None)
    if not text.lstrip().startswith("LOCUS"):
        raise ValueError("That is not a GenBank or FASTA file. From SnapGene, Benchling or ApE, export as GenBank.")
    locus = text.lstrip().split("\n", 1)[0]
    parts = locus.split()
    name = parts[1] if len(parts) > 1 else ""
    circular = "circular" in locus.lower()
    seq_part = text.split("\nORIGIN", 1)
    if len(seq_part) < 2:
        raise ValueError("The GenBank file has no ORIGIN section with the sequence.")
    seq = re.sub(r"[^A-Za-z]", "", seq_part[1].split("//")[0])
    features = []
    feat_block = text.split("\nFEATURES", 1)[1].split("\nORIGIN", 1)[0] if "\nFEATURES" in text else ""
    current = None
    for line in feat_block.split("\n")[1:]:
        if len(line) > 5 and line[5] != " " and line[:5].strip() == "":
            key = line[5:21].strip()
            loc = line[21:].strip()
            current = dict(type=key, location=loc, quals={})
            features.append(current)
        elif current is not None and line[21:].startswith("/"):
            q = line[21:].strip()[1:]
            k, _, v = q.partition("=")
            current["quals"][k] = v.strip('"')
            current["_last"] = k
        elif current is not None and line.strip():
            if current.get("_last") and current["quals"].get(current["_last"]) is not None:
                current["quals"][current["_last"]] += " " + line.strip().strip('"')
            else:
                current["location"] += line.strip()
    out = []
    for f in features:
        if f["type"] in FEATURE_SKIP:
            continue
        pos = _parse_location(f["location"])
        if not pos:
            continue
        q = f["quals"]
        label = q.get("label") or q.get("gene") or q.get("product") or q.get("note") or f["type"]
        out.append(dict(type=f["type"], start=pos[0], end=pos[1], strand=pos[2], label=label[:40]))
    return dict(name=name, sequence=seq, features=out, circular=circular)


# --------------------------------------------------------------------------- #
# Restriction sites
# --------------------------------------------------------------------------- #
ENZYMES = {
    "EcoRI": "GAATTC", "BamHI": "GGATCC", "HindIII": "AAGCTT", "XhoI": "CTCGAG", "NotI": "GCGGCCGC",
    "XbaI": "TCTAGA", "SalI": "GTCGAC", "PstI": "CTGCAG", "KpnI": "GGTACC", "SacI": "GAGCTC",
    "NcoI": "CCATGG", "NdeI": "CATATG", "SpeI": "ACTAGT", "NheI": "GCTAGC", "BglII": "AGATCT",
    "EcoRV": "GATATC", "SmaI": "CCCGGG", "ClaI": "ATCGAT", "MluI": "ACGCGT", "AgeI": "ACCGGT",
    "AscI": "GGCGCGCC", "PacI": "TTAATTAA", "SphI": "GCATGC", "ApaI": "GGGCCC", "SacII": "CCGCGG",
    "AvrII": "CCTAGG", "HpaI": "GTTAAC", "NsiI": "ATGCAT", "PvuI": "CGATCG", "SbfI": "CCTGCAGG",
    "SfiI": None, "AflII": "CTTAAG", "BsrGI": "TGTACA", "MfeI": "CAATTG", "NruI": "TCGCGA",
}
ENZYMES = {k: v for k, v in ENZYMES.items() if v}


def cut_positions(seq, site, circular=True):
    s = seq + (seq[:len(site) - 1] if circular else "")
    out, i = [], s.find(site)
    while i != -1:
        if i < len(seq):
            out.append(i + 1)
        i = s.find(site, i + 1)
    return out


def unique_cutters(seq, circular=True):
    out = []
    for name, site in ENZYMES.items():
        pos = cut_positions(seq, site, circular)
        if len(pos) == 1:
            out.append(dict(name=name, position=pos[0]))
    return sorted(out, key=lambda c: c["position"])


# --------------------------------------------------------------------------- #
# The map
# --------------------------------------------------------------------------- #
FEATURE_COLOURS = {"CDS": "#3b6fb6", "gene": "#3b6fb6", "promoter": "#2e8b57", "rep_origin": "#d0812a",
                   "terminator": "#a33a3a", "primer_bind": "#7a4fb0", "misc_feature": "#7d8796",
                   "protein_bind": "#4a9aa5", "RBS": "#6aa84f", "regulatory": "#2e8b57"}


def plasmid_map_svg(seq_len, features=(), cutters=(), name="", size=420):
    """A circular map as an SVG string (safe to place in a page)."""
    if not seq_len:
        return ""
    cx = cy = size / 2
    r = size * 0.30
    tau = 2 * math.pi

    def ang(pos):
        return tau * (pos - 1) / seq_len - math.pi / 2

    def pt(pos, rad):
        a = ang(pos)
        return cx + rad * math.cos(a), cy + rad * math.sin(a)

    pad = 170
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{-pad} 0 {size + 2 * pad} {size}" role="img" '
             f'aria-label="Map of {escape(name or "the plasmid")}, {seq_len:,} bp" class="plasmid-map">',
             f"<title>{escape(name or 'Plasmid')} ({seq_len:,} bp)</title>",
             f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="#9aa3b2" stroke-width="2"/>',
             f'<text x="{cx}" y="{cy - 6}" text-anchor="middle" font-size="15" font-weight="700" '
             f'fill="#172033">{escape(name[:28])}</text>',
             f'<text x="{cx}" y="{cy + 14}" text-anchor="middle" font-size="12" fill="#4b5565">{seq_len:,} bp</text>']
    step = 1000 if seq_len > 3000 else (500 if seq_len > 1200 else 100)
    for p in range(step, seq_len, step):
        x1, y1 = pt(p, r - 4)
        x2, y2 = pt(p, r + 4)
        parts.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="#9aa3b2"/>')
    # features on rings so overlapping ones do not cover each other
    rings = []
    placed = []
    for f in sorted(features, key=lambda f: (f["start"], -(f["end"] - f["start"]))):
        for i, last_end in enumerate(rings):
            if f["start"] > last_end:
                rings[i] = f["end"]
                break
        else:
            rings.append(f["end"])
            i = len(rings) - 1
        if i > 3:
            continue
        placed.append((f, i))
    labels = []
    for f, ring in placed:
        rad = r - 12 - ring * 13
        colour = FEATURE_COLOURS.get(f["type"], "#7d8796")
        a0, a1 = f["start"], max(f["end"], f["start"] + 1)
        large = 1 if (a1 - a0) / seq_len > 0.5 else 0
        x0, y0 = pt(a0, rad)
        x1, y1 = pt(a1, rad)
        parts.append(f'<path d="M{x0:.1f},{y0:.1f} A{rad:.1f},{rad:.1f} 0 {large} 1 {x1:.1f},{y1:.1f}" '
                     f'fill="none" stroke="{colour}" stroke-width="9"><title>{escape(f["label"])} '
                     f'({f["start"]:,}..{f["end"]:,}{", reverse" if f["strand"] < 0 else ""})</title></path>')
        tip = a1 if f["strand"] > 0 else a0
        back = (tip - seq_len * 0.012) if f["strand"] > 0 else (tip + seq_len * 0.012)
        if abs(a1 - a0) > seq_len * 0.02:
            tx, ty = pt(tip, rad)
            bx1, by1 = pt(back, rad - 7)
            bx2, by2 = pt(back, rad + 7)
            parts.append(f'<polygon points="{tx:.1f},{ty:.1f} {bx1:.1f},{by1:.1f} {bx2:.1f},{by2:.1f}" '
                         f'fill="{colour}"/>')
        labels.append(((a0 + a1) / 2, f["label"], colour, rad))
    for c in cutters[:12]:
        x1, y1 = pt(c["position"], r)
        x2, y2 = pt(c["position"], r + 16)
        parts.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="#172033"/>')
        labels.append((c["position"], f'{c["name"]} ({c["position"]:,})', "#172033", None))
    # labels outside the circle, on the side they belong to, pushed apart so
    # none overlap
    gap = 13
    lr = r + 32
    sides = {"R": [], "L": []}
    for pos, text, colour, rad in labels:
        a = ang(pos)
        sides["R" if math.cos(a) >= 0 else "L"].append(dict(pos=pos, text=text, colour=colour, rad=rad,
                                                           y=cy + lr * math.sin(a)))
    for side, items in sides.items():
        items.sort(key=lambda l: l["y"])
        for i in range(1, len(items)):
            items[i]["y"] = max(items[i]["y"], items[i - 1]["y"] + gap)
        overflow = (items[-1]["y"] - (size - 8)) if items else 0
        if overflow > 0:
            for l in items:
                l["y"] -= overflow
            for i in range(len(items) - 2, -1, -1):
                items[i]["y"] = min(items[i]["y"], items[i + 1]["y"] - gap)
        for l in items:
            dy = max(-lr, min(lr, l["y"] - cy))
            dx = math.sqrt(max(lr * lr - dy * dy, (lr * 0.35) ** 2))
            x = cx + dx if side == "R" else cx - dx
            sx, sy = pt(l["pos"], (l["rad"] + 5) if l["rad"] else (r + 17))
            parts.append(f'<line x1="{sx:.1f}" y1="{sy:.1f}" x2="{x:.1f}" y2="{l["y"]:.1f}" stroke="#c4cad4" '
                         f'stroke-width="0.8"/>')
            parts.append(f'<text x="{x + (3 if side == "R" else -3):.1f}" y="{l["y"] + 4:.1f}" '
                         f'text-anchor="{"start" if side == "R" else "end"}" font-size="11" '
                         f'fill="{l["colour"]}">{escape(l["text"][:32])}</text>')
    parts.append("</svg>")
    return "".join(parts)


# --------------------------------------------------------------------------- #
# Search
# --------------------------------------------------------------------------- #
MATCH = {c: set(c) for c in "ACGT"}
MATCH.update(R=set("AG"), Y=set("CT"), S=set("GC"), W=set("AT"), K=set("GT"), M=set("AC"), B=set("CGT"),
             D=set("AGT"), H=set("ACT"), V=set("ACG"), N=set("ACGT"))


def _same(a, b):
    """Bases match, counting IUPAC codes in either sequence."""
    return a == b or bool(MATCH.get(a, {a}) & MATCH.get(b, {b}))


def _mismatches(query, target, limit):
    n = 0
    for a, b in zip(query, target):
        if not _same(a, b):
            n += 1
            if n > limit:
                return n
    return n


def find_matches(query, seq, max_mismatches=0, circular=False):
    """Every place query (or its reverse complement) matches seq with at most
    max_mismatches substitutions. Returns dicts: start, end (1-based), strand,
    mismatches, three_prime_ok (last 5 bases of the query match exactly)."""
    if not query or not seq or len(query) > len(seq) + (len(query) - 1 if circular else 0):
        return []
    target = seq + (seq[:len(query) - 1] if circular else "")
    # Places where the stored sequence itself has an ambiguous base (N, R, Y...)
    # can't be found by an exact lookup, so every start overlapping one is tried.
    ambiguous_starts = set()
    for m in re.finditer(r"[^ACGT]", target):
        ambiguous_starts.update(range(max(0, m.start() - len(query) + 1), min(m.start(), len(target) - len(query)) + 1))
        if len(ambiguous_starts) > 200000:
            break
    hits, seen = [], set()
    for strand, q in ((1, query), (-1, revcomp(query))):
        pieces = max_mismatches + 1
        size = max(1, len(q) // pieces)
        starts = set(ambiguous_starts)
        for k in range(pieces):
            chunk = q[k * size:(k + 1) * size] if k < pieces - 1 else q[k * size:]
            if not chunk:
                continue
            if set(chunk) - set("ACGT"):          # ambiguous chunk: scan instead
                starts.update(range(0, len(target) - len(q) + 1))
                continue
            i = target.find(chunk)
            while i != -1:
                s = i - k * size
                if 0 <= s <= len(target) - len(q):
                    starts.add(s)
                i = target.find(chunk, i + 1)
        for s in sorted(starts):
            mm = _mismatches(q, target[s:s + len(q)], max_mismatches)
            if mm <= max_mismatches and (s, strand) not in seen and s < len(seq):
                seen.add((s, strand))
                window = target[s:s + len(q)]
                if strand == 1:
                    ok3 = _mismatches(q[-5:], window[-5:], 0) == 0
                else:
                    ok3 = _mismatches(q[:5], window[:5], 0) == 0
                end = s + len(q)
                hits.append(dict(start=s + 1, end=end if end <= len(seq) else end - len(seq), strand=strand,
                                 mismatches=mm, three_prime_ok=ok3))
    return sorted(hits, key=lambda h: (h["mismatches"], h["start"]))
