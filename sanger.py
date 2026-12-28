"""Sanger reads checked against a stored sequence.

- read_any(): an ABI trace (.ab1), a FASTQ read, or a plain or FASTA sequence.
  ABI files give base calls, quality values and the four trace channels.
- check(): trims the poor ends of the read by quality (Mott's method, as
  phred and most trace viewers do), finds where the read sits on the
  reference (either strand, going round the origin of a circular plasmid),
  aligns it, and lists every difference with the quality of the read there.
  Differences in bases with quality under 20 are listed apart, as they are
  more likely to be read errors than real changes.
- effects(): what a difference does inside a coding feature (silent, an
  amino acid change, a stop, a frameshift).
- trace_svg(): a stretch of the chromatogram around a difference.
- write_abif(): writes a small ABI file. Used by the tests and the demo data.

Pure Python, no extra packages.
"""
import math
import re
import struct
from html import escape

import dnatools
import seqtools

GOOD_Q = 20
TRIM_CUTOFF = 0.05
MIN_READ = 30


# --------------------------------------------------------------------------- #
# Reading files
# --------------------------------------------------------------------------- #
def read_abif(data):
    """Base calls, qualities, peak positions and traces from an ABI file."""
    if len(data) < 34 or data[:4] != b"ABIF":
        raise ValueError("That is not an ABI trace file.")
    _name, _num, _et, _es, nelem, _dsize, doff, _h = struct.unpack(">4sIHHIIII", data[6:34])
    if nelem > 5000 or doff + 28 * nelem > len(data):
        raise ValueError("The ABI file is damaged or cut short.")
    tags = {}
    for k in range(nelem):
        off = doff + 28 * k
        name, number, etype, esize, count, dsize, dataoff, _h = struct.unpack(">4sIHHIIII", data[off:off + 28])
        raw = data[off + 20:off + 20 + dsize] if dsize <= 4 else data[dataoff:dataoff + dsize]
        if len(raw) < dsize:
            continue
        tags[(name.decode("latin-1"), number)] = (etype, count, raw)

    def get(name, number, kind="bytes"):
        t = tags.get((name, number))
        if t is None:
            return None
        etype, count, raw = t
        if kind == "shorts":
            return list(struct.unpack(f">{count}h", raw[:2 * count]))
        if kind == "pstring":
            return raw[1:1 + raw[0]].decode("latin-1", "replace") if raw else ""
        return raw

    bases = get("PBAS", 2) or get("PBAS", 1)
    if not bases:
        raise ValueError("The ABI file has no base calls in it.")
    bases = bases.decode("latin-1").upper().replace("-", "N")
    quals = get("PCON", 2) or get("PCON", 1)
    quals = list(quals[:len(bases)]) if quals and len(quals) >= len(bases) else None
    peaks = get("PLOC", 2, "shorts") or get("PLOC", 1, "shorts")
    order = (get("FWO_", 1) or b"GATC").decode("latin-1")[:4]
    traces = {}
    for i, base in enumerate(order):
        ch = get("DATA", 9 + i, "shorts")
        if ch:
            traces[base] = ch
    name = get("SMPL", 1, "pstring") or ""
    return dict(name=name, bases=re.sub(r"[^ACGTN]", "N", bases), quals=quals,
                peaks=peaks if peaks and len(peaks) >= len(bases) else None,
                traces=traces if len(traces) == 4 else None)


def read_any(filename, data):
    """dict(name, bases, quals, peaks, traces) from an uploaded read."""
    fn = (filename or "").lower()
    if data[:4] == b"ABIF" or fn.endswith((".ab1", ".abi", ".ab")):
        return read_abif(data)
    text = data.decode("utf-8", "replace").replace("\r", "")
    stem = re.sub(r"\.[^.]+$", "", (filename or "read").split("/")[-1])
    if text.startswith("@"):
        lines = text.split("\n")
        if len(lines) < 4:
            raise ValueError("The FASTQ file is cut short.")
        bases = lines[1].strip().upper()
        qline = lines[3].strip()
        if len(qline) != len(bases):
            raise ValueError("In the FASTQ file the quality line is not the length of the read.")
        return dict(name=lines[0][1:].split()[0] if lines[0][1:].strip() else stem, bases=_clean(bases),
                    quals=[max(0, ord(c) - 33) for c in qline], peaks=None, traces=None)
    name = stem
    if text.lstrip().startswith(">"):
        lines = text.strip().split("\n")
        if sum(1 for l in lines if l.startswith(">")) > 1:
            raise ValueError("The file holds more than one sequence. Upload each read as its own file.")
        name = lines[0][1:].strip().split()[0] if lines[0][1:].strip() else stem
        text = "\n".join(lines[1:])
    bases = re.sub(r"[\s\d]+", "", text).upper()
    if not bases or set(bases) - set("ACGTURYSWKMBDHVN-"):
        raise ValueError("That is not a sequencing read. Upload the .ab1 trace, or the read as FASTQ or FASTA.")
    return dict(name=name, bases=_clean(bases), quals=None, peaks=None, traces=None)


def _clean(bases):
    return re.sub(r"[^ACGTN]", "N", bases.replace("U", "T").replace("-", "N"))


# --------------------------------------------------------------------------- #
# Trimming
# --------------------------------------------------------------------------- #
def mott_trim(quals, cutoff=TRIM_CUTOFF):
    """(start, end) of the best stretch: the most-scoring run of
    cutoff - error probability, as in phred and Mott's algorithm."""
    best, best_s, best_e = 0.0, 0, 0
    run, start = 0.0, 0
    for i, q in enumerate(quals):
        run += cutoff - 10 ** (-q / 10.0)
        if run <= 0:
            run, start = 0.0, i + 1
        elif run > best:
            best, best_s, best_e = run, start, i + 1
    return best_s, best_e


def trim(read):
    bases, quals = read["bases"], read["quals"]
    if quals:
        s, e = mott_trim(quals)
    else:
        s, e = 0, len(bases)
        while s < e and bases[s] == "N":
            s += 1
        while e > s and bases[e - 1] == "N":
            e -= 1
    return s, e


# --------------------------------------------------------------------------- #
# Alignment
# --------------------------------------------------------------------------- #
SEED = 16


def _place(rr, ref2, n):
    """Best diagonal (ref index minus read index) by seed votes, or None."""
    votes = {}
    step = max(4, len(rr) // 120)
    for i in range(0, len(rr) - SEED + 1, step):
        seed = rr[i:i + SEED]
        if "N" in seed:
            continue
        j, hits = ref2.find(seed), 0
        while j != -1 and hits < 20:
            if j < n + len(rr):
                d = j - i
                votes[d] = votes.get(d, 0) + 1
            hits += 1
            j = ref2.find(seed, j + 1)
    if not votes:
        return None, 0
    # group diagonals within a few bases of each other (indels shift them)
    best_d, best_v = None, 0
    for d in votes:
        v = sum(c for e, c in votes.items() if abs(e - d) <= 8)
        if v > best_v or (v == best_v and best_d is not None and votes[d] > votes.get(best_d, 0)):
            best_d, best_v = d, v
    return best_d, best_v


def _banded_local(read, quals, win, off, band):
    """Smith-Waterman in a band around the diagonal j = i + off. Returns
    (score, i0, i1, j0, j1, ops) with ops a string of M, I (read base not in
    the reference) and D (reference base not in the read)."""
    m = len(read)
    W = band
    width = 2 * W + 1
    NEG = -10 ** 9
    prev = [0] * width
    trace = []
    best = (0, 0, 0)
    nwin = len(win)
    for i in range(1, m + 1):
        row = [NEG] * width
        ptr = bytearray(width)
        rb = read[i - 1]
        q = quals[i - 1] if quals else 30
        good = q >= GOOD_Q
        c = i + off
        for k in range(width):
            j = c - W + k
            if j < 0 or j > nwin:
                continue
            if j == 0:
                row[k] = 0
                continue
            tb = win[j - 1]
            if rb == "N":
                s = 0
            elif rb == tb or seqtools._same(rb, tb):
                s = 2 if good else 1
            else:
                s = -3 if good else -1
            dg = prev[k] + s
            up = prev[k + 1] - 5 if k + 1 < width else NEG
            left = row[k - 1] - 5 if k > 0 else NEG
            v, p = 0, 0
            if dg > v:
                v, p = dg, 1
            if up > v:
                v, p = up, 2
            if left > v:
                v, p = left, 3
            row[k] = v
            ptr[k] = p
            if v > best[0]:
                best = (v, i, k)
        trace.append(ptr)
        prev = row
    score, i, k = best
    if score <= 0:
        return 0, 0, 0, 0, 0, ""
    i1 = i
    j1 = i + off - W + k
    ops = []
    while i > 0:
        p = trace[i - 1][k]
        if p == 0:
            break
        if p == 1:
            ops.append("M")
            i -= 1
        elif p == 2:
            ops.append("I")
            i -= 1
            k += 1
        else:
            ops.append("D")
            k -= 1
    j0 = i + off - W + k
    return score, i, i1, j0, j1, "".join(reversed(ops))


def check(read, ref, circular=True):
    """Compare one read with the reference. Returns a dict that the pages
    show and the database keeps (as JSON)."""
    n = len(ref)
    bases, quals = read["bases"], read["quals"]
    ts, te = trim(read)
    out = dict(read_length=len(bases), trim_start=ts, trim_end=te, has_quality=quals is not None,
               mean_q=round(sum(quals[ts:te]) / (te - ts), 1) if quals and te > ts else None,
               ref_length=n, differences=[], low_quality=[], uncalled=0, unmatched=[], covered=[],
               ref_start=None, ref_end=None, orientation=None, aligned=0, identity=None, alignment=None)
    if te - ts < MIN_READ:
        out.update(status="poor", summary=f"Only {te - ts} bases of usable quality. Sequence it again.")
        return out
    r = bases[ts:te]
    q = quals[ts:te] if quals else None
    ref2 = ref + (ref[:te - ts + 200] if circular else "")
    best = None
    for orient, rr, qq in (("forward", r, q), ("reverse", seqtools.revcomp(r), q[::-1] if q else None)):
        d, votes = _place(rr, ref2, n)
        if d is not None and (best is None or votes > best[3]):
            best = (orient, rr, qq, votes, d)
    if best is None or best[3] < 2:
        out.update(status="no_match", summary="The read does not match this sequence anywhere, on either strand.")
        return out
    orient, rr, qq, _v, d = best
    band = max(30, len(rr) // 25)
    w0 = max(0, d - band)
    win = ref2[w0:d + len(rr) + band]
    score, i0, i1, j0, j1, ops = _banded_local(rr, qq, win, d - w0, band)
    if i1 - i0 < MIN_READ:
        out.update(status="no_match", summary="Only a short stretch of the read matches this sequence.")
        return out
    # walk the alignment
    ri, rj = i0, j0
    ref_line, read_line, cols = [], [], []
    for op in ops:
        if op == "M":
            ref_line.append(win[rj])
            read_line.append(rr[ri])
            cols.append((w0 + rj, ri))
            ri += 1
            rj += 1
        elif op == "I":
            ref_line.append("-")
            read_line.append(rr[ri])
            cols.append((None, ri))
            ri += 1
        else:
            ref_line.append(win[rj])
            read_line.append("-")
            cols.append((w0 + rj, None))
            rj += 1

    def qual(idx):
        return qq[idx] if qq and idx is not None and 0 <= idx < len(qq) else None

    def original(idx):
        """Index in the read as it came off the machine (for the trace)."""
        if idx is None:
            return None
        return ts + idx if orient == "forward" else ts + (len(rr) - 1 - idx)

    events, same, compared = [], 0, 0
    k = 0
    last_ref = None
    while k < len(cols):
        rpos, ridx = cols[k]
        a, b = ref_line[k], read_line[k]
        if a != "-" and b != "-":
            compared += 1
            if b == "N":
                out["uncalled"] += 1
            elif seqtools._same(a, b):
                same += 1
            else:
                events.append(dict(kind="substitution", pos=rpos % n + 1, ref=a, read=b, q=qual(ridx),
                                   read_index=original(ridx)))
            last_ref = rpos
            k += 1
            continue
        kind = "insertion" if a == "-" else "deletion"
        j = k
        while j < len(cols) and (ref_line[j] == "-" if kind == "insertion" else read_line[j] == "-"):
            j += 1
        if kind == "insertion":
            idxs = [cols[x][1] for x in range(k, j)]
            qs = [qual(x) for x in idxs if qual(x) is not None]
            events.append(dict(kind="insertion", pos=(last_ref % n + 1) if last_ref is not None else 1,
                               ref="", read="".join(read_line[k:j]), q=min(qs) if qs else None,
                               read_index=original(idxs[0])))
        else:
            before = cols[k - 1][1] if k > 0 else None
            after = cols[j][1] if j < len(cols) else None
            qs = [qual(x) for x in (before, after) if qual(x) is not None]
            events.append(dict(kind="deletion", pos=cols[k][0] % n + 1, ref="".join(ref_line[k:j]), read="",
                               q=min(qs) if qs else None, read_index=original(before if before is not None else after)))
            last_ref = cols[j - 1][0]
        k = j
    for e in events:
        e["confident"] = (e["q"] is None and "N" not in e["read"]) or (e["q"] is not None and e["q"] >= GOOD_Q)
        (out["differences"] if e["confident"] else out["low_quality"]).append(e)
    # what the read vouches for: reference bases aligned to good-quality read bases
    covered, run = [], None
    for rpos, ridx in cols:
        if rpos is None:
            continue
        if ridx is None:
            ok = True                  # a deletion: the read spans this base and says it is missing
        else:
            qv = qual(ridx)
            ok = rr[ridx] != "N" and (qv is None or qv >= GOOD_Q)
        p = rpos % n
        if ok and run is not None and p == run[1] + 1:
            run[1] = p
        elif ok:
            if run:
                covered.append(run)
            run = [p, p]
        else:
            if run:
                covered.append(run)
            run = None
    if run:
        covered.append(run)
    out["covered"] = [[a + 1, b + 1] for a, b in covered]
    lead, tail = i0, len(rr) - i1
    if lead >= 25:
        out["unmatched"].append([1, lead])
    if tail >= 25:
        out["unmatched"].append([i1 + 1, len(rr)])
    ref_from = cols[0][0] % n + 1 if cols[0][0] is not None else None
    last = next(c[0] for c in reversed(cols) if c[0] is not None)
    out.update(orientation=orient, ref_start=ref_from, ref_end=last % n + 1, aligned=compared,
               wraps=ref_from is not None and ref_from > last % n + 1,
               identity=round(100.0 * same / max(1, compared - out["uncalled"]), 2),
               alignment=dict(ref="".join(ref_line), read="".join(read_line), ref_start=ref_from,
                              read_start=i0 + 1, reverse=orient == "reverse"))
    nd, nl = len(out["differences"]), len(out["low_quality"])
    span = f"{ref_from:,}..{last % n + 1:,}"
    if nd == 0 and not out["unmatched"]:
        out["status"] = "match"
        out["summary"] = (f"Matches {span} ({compared:,} bases, {orient} strand) with no differences in good-quality bases"
                          + (f"; {nl} low-quality base{'s' if nl != 1 else ''} differ" if nl else "") + ".")
    else:
        out["status"] = "differences"
        bits = []
        if nd:
            bits.append(f"{nd} difference{'s' if nd != 1 else ''} in good-quality bases")
        if out["unmatched"]:
            bits.append("part of the read does not match")
        out["summary"] = f"Aligns to {span} ({orient} strand): " + " and ".join(bits) + "."
    return out


# --------------------------------------------------------------------------- #
# What a difference does
# --------------------------------------------------------------------------- #
def effects(diffs, features, ref):
    """Adds 'where' (feature names) and 'effect' (for coding features) to each difference."""
    for d in diffs:
        p = d["pos"]
        inside = [f for f in features or [] if f.get("start") and f["start"] <= p <= f["end"]]
        d["where"] = ", ".join(dict.fromkeys(f["label"] for f in inside))[:120]
        d["effect"] = None
        cds = next((f for f in inside if f.get("type") == "CDS"), None)
        if not cds:
            continue
        if d["kind"] != "substitution":
            k = len(d["ref"] or d["read"])
            d["effect"] = (f"frameshift in {cds['label']}" if k % 3 else
                           f"in-frame {'loss' if d['kind'] == 'deletion' else 'gain'} of {k // 3} codon"
                           f"{'s' if k // 3 != 1 else ''} in {cds['label']}")
            continue
        s, e = cds["start"], cds["end"]
        coding = ref[s - 1:e]
        if cds.get("strand", 1) < 0:
            coding = seqtools.revcomp(coding)
            offset = e - p
            alt_base = dnatools.COMP.get(d["read"], "N")
        else:
            offset = p - s
            alt_base = d["read"]
        ci = offset // 3
        codon = coding[3 * ci:3 * ci + 3]
        if len(codon) < 3:
            continue
        alt = codon[:offset % 3] + alt_base + codon[offset % 3 + 1:]
        a, b = dnatools.CODON.get(codon, "X"), dnatools.CODON.get(alt, "X")
        name = f"{dnatools.AA3.get(a, a)}{ci + 1}{dnatools.AA3.get(b, b)}"
        if a == b:
            d["effect"] = f"silent ({dnatools.AA3.get(a, a)}{ci + 1}) in {cds['label']}"
        elif b == "*":
            d["effect"] = f"stop codon, {name} in {cds['label']}"
        else:
            d["effect"] = f"{name} in {cds['label']}"
    return diffs


# --------------------------------------------------------------------------- #
# Chromatogram
# --------------------------------------------------------------------------- #
TRACE_COLOURS = {"A": "#1a8f3a", "C": "#1f5fbf", "G": "#202020", "T": "#d12b2b"}


def trace_svg(read, centre, flank=8, label=""):
    """The four channels around one base of the read (as sequenced)."""
    peaks, traces, bases, quals = read.get("peaks"), read.get("traces"), read["bases"], read.get("quals")
    if not peaks or not traces or centre is None or not 0 <= centre < len(bases):
        return ""
    lo, hi = max(0, centre - flank), min(len(bases) - 1, centre + flank)
    x0 = max(0, peaks[lo] - 6)
    x1 = min(len(next(iter(traces.values()))) - 1, peaks[hi] + 6)
    if x1 <= x0:
        return ""
    top = max(max(ch[x0:x1 + 1]) for ch in traces.values()) or 1
    w, h, base_h = 360.0, 120.0, 30.0
    sx = w / (x1 - x0)
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w:.0f} {h + base_h:.0f}" class="trace" role="img" '
             f'aria-label="{escape(label or "Chromatogram")}">', f'<rect width="{w:.0f}" height="{h + base_h:.0f}" fill="#fff"/>']
    for b, ch in traces.items():
        pts = " ".join(f"{(x - x0) * sx:.1f},{h - 4 - (ch[x] / top) * (h - 10):.1f}" for x in range(x0, x1 + 1))
        parts.append(f'<polyline fill="none" stroke="{TRACE_COLOURS[b]}" stroke-width="1.2" points="{pts}"/>')
    pc = (peaks[centre] - x0) * sx
    parts.append(f'<rect x="{pc - 7:.1f}" y="0" width="14" height="{h + base_h:.0f}" fill="#f0b429" opacity="0.25"/>')
    for i in range(lo, hi + 1):
        x = (peaks[i] - x0) * sx
        qv = quals[i] if quals else None
        parts.append(f'<text x="{x:.1f}" y="{h + 14:.0f}" text-anchor="middle" font-size="11" font-family="monospace" '
                     f'font-weight="{700 if i == centre else 400}" fill="{TRACE_COLOURS.get(bases[i], "#888")}">'
                     f'{bases[i]}</text>')
        if qv is not None:
            parts.append(f'<rect x="{x - 4:.1f}" y="{h + 18:.0f}" width="8" height="{min(10, qv / 6):.1f}" '
                         f'fill="{"#94a3b8" if qv >= GOOD_Q else "#f87171"}"><title>quality {qv}</title></rect>')
    parts.append("</svg>")
    return "".join(parts)


# --------------------------------------------------------------------------- #
# Writing ABI files (tests and demo data)
# --------------------------------------------------------------------------- #
def write_abif(bases, quals=None, name="read", spacing=12):
    """A small but valid ABI file with base calls, qualities, peaks and traces."""
    bases = bases.upper()
    quals = list(quals) if quals is not None else [40] * len(bases)
    peaks = [spacing // 2 + i * spacing for i in range(len(bases))]
    length = peaks[-1] + spacing if peaks else spacing
    order = "GATC"
    chans = {b: [0] * length for b in order}
    for i, (b, p) in enumerate(zip(bases, peaks)):
        height = 300 + 25 * min(quals[i], 40)
        for x in range(max(0, p - 8), min(length, p + 9)):
            g = math.exp(-((x - p) ** 2) / 8.0)
            if b in chans:
                chans[b][x] = max(chans[b][x], int(height * g))
            for o in order:
                if o != b:
                    chans[o][x] = max(chans[o][x], int((900 - 20 * min(quals[i], 40)) * g * 0.3))
    entries = []
    blob = bytearray()
    start = 128

    def add(tag, number, etype, esize, count, raw):
        if len(raw) <= 4:
            entries.append((tag, number, etype, esize, count, len(raw), raw.ljust(4, b"\0")))
        else:
            off = start + len(blob)
            blob.extend(raw)
            entries.append((tag, number, etype, esize, count, len(raw), struct.pack(">I", off)))

    for i, b in enumerate(order):
        add(b"DATA", 9 + i, 4, 2, length, struct.pack(f">{length}h", *chans[b]))
    add(b"FWO_", 1, 2, 1, 4, order.encode())
    add(b"PBAS", 2, 2, 1, len(bases), bases.encode())
    add(b"PCON", 2, 2, 1, len(quals), bytes(min(q, 93) for q in quals))
    add(b"PLOC", 2, 4, 2, len(peaks), struct.pack(f">{len(peaks)}h", *peaks))
    nm = name.encode()[:255]
    add(b"SMPL", 1, 18, 1, len(nm) + 1, bytes([len(nm)]) + nm)
    dir_off = start + len(blob)
    directory = b"".join(struct.pack(">4sIHHII", t, num, et, es, c, ds) + dataf + b"\0\0\0\0"
                         for t, num, et, es, c, ds, dataf in entries)
    header = b"ABIF" + struct.pack(">H", 101) + struct.pack(">4sIHHIIII", b"tdir", 1, 1023, 28, len(entries),
                                                             len(directory), dir_off, 0)
    return header.ljust(start, b"\0") + bytes(blob) + directory
