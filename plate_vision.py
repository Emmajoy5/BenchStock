"""Classical computer-vision analysis of petri-dish plate photographs.

No network calls, no AI model: everything here is deterministic image
processing (OpenCV + numpy + scipy), so it works offline and its behavior
never depends on what an API happens to return that day.

Pipeline:
  1. load_square_rgb       - load + center-crop to a square working image
  2. detect_dish_circle    - Hough-circle auto-crop to the dish boundary
  3. _dominant_color       - estimate background (agar) color inside the dish
  4. estimate_colony_intensity - per-pixel colony-vs-background signal
                                 (color distance + local texture, grid/writing
                                 filtered out by morphological opening)
  5. extract_morphology_features - coverage / elevation / margin description
  6. detect_colonies       - scale-space LoG blob detection for counting
"""
import json

import numpy as np

try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None

try:
    from scipy.ndimage import maximum_filter, gaussian_laplace, binary_opening
except ImportError:  # pragma: no cover
    maximum_filter = gaussian_laplace = binary_opening = None

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None


SQUARE_SIZE = 512


def load_square_rgb(path, size=SQUARE_SIZE):
    """Load an image file, convert to RGB, center-crop to a square, resize."""
    if Image is None:
        return None
    im = Image.open(path).convert("RGB")
    w, h = im.size
    side = min(w, h)
    left = (w - side) // 2
    top = (h - side) // 2
    im = im.crop((left, top, left + side, top + side)).resize((size, size), Image.LANCZOS)
    return np.asarray(im, dtype=np.uint8)


def detect_dish_circle(rgb):
    """Find the petri-dish boundary with a Hough-circle transform so photo
    background (bench, hands, gloves) outside the dish never pollutes the
    colony signal. Returns (cx, cy, radius) in pixel space, or None."""
    if cv2 is None:
        return None
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    gray = cv2.medianBlur(gray, 5)
    n = gray.shape[0]
    circles = cv2.HoughCircles(
        gray, cv2.HOUGH_GRADIENT, dp=1.5, minDist=n,
        param1=80, param2=60, minRadius=int(n * 0.30), maxRadius=int(n * 0.49))
    if circles is None:
        return None
    circles = np.round(circles[0]).astype(int)
    # prefer the circle closest to the image center (the dish should dominate the frame)
    cx0, cy0 = n / 2, n / 2
    best = min(circles, key=lambda c: (c[0] - cx0) ** 2 + (c[1] - cy0) ** 2)
    return int(best[0]), int(best[1]), int(best[2])


def _dish_mask(shape, circle, margin=0.0):
    n = shape[0]
    yy, xx = np.mgrid[0:n, 0:n]
    if circle is None:
        cx = cy = n / 2
        r = n * 0.46
    else:
        cx, cy, r = circle
        r = r * (1.0 - margin)
    return ((xx - cx) ** 2 + (yy - cy) ** 2) <= r ** 2


def _dominant_color(rgb, mask, bg_marker=None):
    """Estimate the agar/background color. If the user manually marked a
    background point (bg_marker, fractional x/y), sample a small patch around
    it directly -- the most reliable signal when the auto-estimate is fooled
    by a dense/confluent plate. Otherwise use the modal color within the dish,
    which is robust to the glass rim's specular highlight (border sampling is
    not, since the rim is almost never the agar's true color)."""
    n = rgb.shape[0]
    if bg_marker is not None:
        bx = int(np.clip(bg_marker[0], 0, 1) * (n - 1))
        by = int(np.clip(bg_marker[1], 0, 1) * (n - 1))
        r0, r1 = max(0, by - 6), min(n, by + 7)
        c0, c1 = max(0, bx - 6), min(n, bx + 7)
        patch = rgb[r0:r1, c0:c1].reshape(-1, 3)
        if patch.size:
            return patch.mean(axis=0)
    pixels = rgb[mask]
    if pixels.size == 0:
        return np.array([200.0, 200.0, 200.0])
    # coarse-bin modal color (robust to a long tail of colony-colored pixels)
    bins = (pixels // 16).astype(np.int32)
    keys, counts = np.unique(bins, axis=0, return_counts=True)
    mode_bin = keys[np.argmax(counts)]
    close = np.all(bins == mode_bin, axis=1)
    return pixels[close].mean(axis=0)


def _keep_blob_like(region, min_area, extent_min=0.40, aspect_max=3.0):
    """Connected-component shape filter that tells real colonies apart from
    handwriting, printed lot/expiry text, or a counting grid: a colony --
    even an irregular one -- forms a comparatively compact, well-filled
    blob, while a pen stroke or a line of print forms a thin, sparsely
    filled shape relative to its own bounding box. Returns a boolean mask of
    the same shape keeping only components that look blob-like.

    This can mistakenly drop a genuinely thread-like/filamentous or very
    elongated colony morphology; cheap classical CV has no way to tell that
    case apart from a line of handwriting by shape alone, so on a plate
    with that kind of growth this will under-count the affected colonies
    rather than fold handwriting into the height map."""
    if cv2 is None:
        return region
    region_u8 = region.astype(np.uint8)
    n_labels, labels, stats, _ = cv2.connectedComponentsWithStats(region_u8, connectivity=8)
    keep = np.zeros_like(region)
    for i in range(1, n_labels):
        area = stats[i, cv2.CC_STAT_AREA]
        if area < min_area:
            continue
        w = stats[i, cv2.CC_STAT_WIDTH]
        h = stats[i, cv2.CC_STAT_HEIGHT]
        extent = area / float(w * h)
        aspect = max(w, h) / max(1, min(w, h))
        if extent >= extent_min and aspect <= aspect_max:
            keep |= (labels == i)
    return keep


def estimate_colony_intensity(rgb, circle=None, bg_marker=None):
    """Return an (n,n) float array in [0,1]: how 'colony-like' each pixel is.

    Combines two independent signals and takes their max, so either one
    firing (strong color difference OR strong local texture) counts a pixel
    as colony:
      - color distance from the estimated agar background color
      - local texture (std-dev in a small window), since colonies usually
        have more local structure than flat agar

    A morphological opening removes thin line-like structures from the
    texture signal specifically, but handwriting and printed manufacturer
    text (lot/expiry info, a strain label) are often a strongly different
    *color* from the agar too -- dark ink on a bright indicator agar reads
    as a large color-distance spike just as confidently as a real colony
    does, so that artifact slips straight past the texture-only opening.
    A shape-based pass (_keep_blob_like) on the combined signal catches
    that case: real colonies are compact blobs, pen strokes and printed
    characters are thin shapes relative to their bounding box, so most of
    what the color channel flags as "ink" gets suppressed here regardless
    of which signal flagged it.
    """
    n = rgb.shape[0]
    mask = _dish_mask(rgb.shape, circle, margin=0.03)
    bg = _dominant_color(rgb, mask, bg_marker=bg_marker)

    rgbf = rgb.astype(np.float32)
    dist = np.linalg.norm(rgbf - bg[None, None, :], axis=2)
    dist_n = dist / (dist[mask].max() + 1e-6) if mask.any() else dist / 255.0
    dist_n = np.clip(dist_n, 0, 1)

    if cv2 is not None:
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
        mean = cv2.blur(gray, (9, 9))
        sqmean = cv2.blur(gray * gray, (9, 9))
        var = np.clip(sqmean - mean * mean, 0, None)
        texture = np.sqrt(var)
        texture_n = texture / (texture[mask].max() + 1e-6) if mask.any() else texture / 64.0
        texture_n = np.clip(texture_n, 0, 1)

        if binary_opening is not None:
            # Kill thin line artifacts: a structuring element wider than a grid
            # line / handwriting stroke but smaller than a real colony blob.
            strong_tex = texture_n > 0.35
            opened = binary_opening(strong_tex, structure=np.ones((5, 5)))
            texture_n = np.where(opened, texture_n, texture_n * 0.15)
    else:
        texture_n = np.zeros_like(dist_n)

    signal = np.maximum(dist_n, texture_n)
    signal = np.where(mask, signal, 0.0)

    if cv2 is not None:
        min_area = max(4, int(0.00015 * n * n))  # ~1mm-scale on a typical crop; ignores speckle
        strong = signal > 0.28
        blob_like = _keep_blob_like(strong, min_area)
        # soften rather than zero: a real colony's own faint penumbra at its
        # edge can fall just outside the kept blob, and this still lets a
        # manually-marked background point or a second CV pass override it
        signal = np.where(strong & ~blob_like, signal * 0.15, signal)

    return signal


def extract_morphology_features(intensity, circle=None):
    """Classical-CV-derived morphology description from the intensity map."""
    mask = _dish_mask(intensity.shape, circle, margin=0.03)
    dish_px = intensity[mask]
    if dish_px.size == 0:
        return dict(coverage_pct=0.0, elevation_desc="unknown", margin_desc="unknown")

    coverage_pct = float((dish_px > 0.28).mean() * 100.0)

    if coverage_pct > 60:
        elevation_desc = "confluent growth (individual colony elevation not distinguishable)"
    elif coverage_pct > 25:
        elevation_desc = "moderate, raised colony growth across much of the plate"
    elif coverage_pct > 3:
        elevation_desc = "discrete, low-to-moderate raised colonies"
    else:
        elevation_desc = "sparse growth, mostly bare agar"

    if cv2 is not None:
        binary = (intensity > 0.28).astype(np.uint8)
        contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        irregular = 0
        checked = 0
        for c in contours:
            area = cv2.contourArea(c)
            if area < 15:
                continue
            perim = cv2.arcLength(c, True)
            if perim == 0:
                continue
            circularity = 4 * np.pi * area / (perim * perim)
            checked += 1
            if circularity < 0.6:
                irregular += 1
        if checked == 0:
            margin_desc = "unknown"
        elif irregular / checked > 0.5:
            margin_desc = "irregular / undulate margins"
        else:
            margin_desc = "entire / circular margins"
    else:
        margin_desc = "unknown"

    return dict(coverage_pct=round(coverage_pct, 1),
               elevation_desc=elevation_desc,
               margin_desc=margin_desc)


# --------------------------------------------------------------------------- #
# Colony counting: scale-space Laplacian-of-Gaussian blob detection
# --------------------------------------------------------------------------- #
def detect_colonies(rgb, diameter_mm=90.0, circle=None, bg_marker=None,
                    sigmas=(6.5, 8.0, 10.0, 12.5, 15.0),
                    abs_threshold=0.08, rel_threshold=0.42, rim_margin=0.89):
    """Count and size individual colonies directly from the photo using
    scale-space LoG blob detection (not the smoothed relief/intensity map,
    which over-merges adjacent colonies).

    Returns a dict with count, colonies (list of {x_frac,y_frac,diameter_mm}),
    median_diameter_mm, confidence (0..1), reliable (bool), and a short note
    -- or None if scipy is unavailable. On a confluent/dense plate, individual
    colonies can't be reliably separated, so confidence is capped low and the
    note says so explicitly rather than returning a confident-looking number.
    """
    if gaussian_laplace is None or maximum_filter is None or cv2 is None:
        return None

    n = rgb.shape[0]
    mask = _dish_mask(rgb.shape, circle, margin=1.0 - rim_margin)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float64) / 255.0

    intensity = estimate_colony_intensity(rgb, circle=circle, bg_marker=bg_marker)
    coverage_hint = float(intensity[mask].mean()) if mask.any() else 0.0
    colony_region = intensity > 0.28

    # LoG alone responds to any dark-blob-shaped structure in the raw photo --
    # including handwriting loops, printed lot-code characters, and grid-line
    # junctions, none of which are biological growth, and a single-pixel gate
    # against colony_region is too strict in the other direction: a real
    # colony's own LoG-detected center can land on a specular highlight (a
    # camera-flash reflection off glossy growth), which briefly reads close to
    # the agar background color at that exact pixel even though the colony
    # all around it is unambiguous. So artifacts are screened out by *shape*
    # instead of by a single pixel: handwriting and grid lines form thin,
    # sparsely-filled connected components (low area-to-bounding-box ratio),
    # while colonies -- even irregular ones -- form comparatively compact,
    # well-filled blobs. Only components passing that shape test survive,
    # and candidate colony blobs are then matched against this cleaned,
    # physical-size-aware region (slightly dilated, so a peak a few pixels
    # from a kept component's edge due to the glare above still counts).
    px_per_mm = n / diameter_mm
    min_colony_area = np.pi * (0.5 * 1.2 * px_per_mm) ** 2  # ~1.2 mm minimum countable colony
    region_u8 = colony_region.astype(np.uint8)
    n_labels, labels, stats, _ = cv2.connectedComponentsWithStats(region_u8, connectivity=8)
    shape_ok = np.zeros_like(colony_region)
    for i in range(1, n_labels):
        area = stats[i, cv2.CC_STAT_AREA]
        if area < min_colony_area:
            continue
        w = stats[i, cv2.CC_STAT_WIDTH]
        h = stats[i, cv2.CC_STAT_HEIGHT]
        extent = area / float(w * h)        # filled fraction of the bounding box
        aspect = max(w, h) / max(1, min(w, h))
        if extent >= 0.40 and aspect <= 2.8:  # compact & roundish; rejects thin ink strokes
            shape_ok |= (labels == i)
    if binary_opening is not None:
        from scipy.ndimage import binary_dilation
        colony_region_clean = binary_dilation(shape_ok, structure=np.ones((5, 5)))
    else:
        colony_region_clean = shape_ok

    # detected_area backs the confidence ratio below, so it must count the same
    # shape-filtered growth area the counting step actually searches -- using
    # the raw, unfiltered colony_region here would let leftover ink/grid pixels
    # (correctly excluded from the count) still drag confidence down.
    detected_area = float(shape_ok[mask].sum()) if mask.any() else 0.0

    # Multi-scale LoG response stack (scipy's gaussian_laplace already sign-flips,
    # so a bright-or-dark blob both give a strong negative/positive response
    # depending on contrast direction; we use the signed response consistently).
    stack = []
    for s in sigmas:
        resp = -gaussian_laplace(gray, sigma=s) * (s ** 2)
        stack.append(resp)
    stack = np.stack(stack, axis=0)

    candidates = []
    for si, s in enumerate(sigmas):
        layer = stack[si]
        local_max = maximum_filter(layer, size=max(3, int(s)))
        peak_mask = (layer == local_max) & mask & (layer > abs_threshold) & colony_region_clean
        ys, xs = np.nonzero(peak_mask)
        for y, x in zip(ys, xs):
            val = layer[y, x]
            candidates.append((val, x, y, s))

    if not candidates:
        return dict(count=0, colonies=[], median_diameter_mm=None,
                   confidence=0.15 if coverage_hint < 0.05 else 0.2,
                   reliable=False,
                   note="No distinct colonies detected; plate may be blank or too low-contrast to analyze.")

    candidates.sort(key=lambda c: -c[0])
    max_val = candidates[0][0]
    accepted = []
    for val, x, y, s in candidates:
        if val < rel_threshold * max_val:
            continue
        r = s * np.sqrt(2)
        too_close = False
        for (ax, ay, ar) in accepted:
            d = np.hypot(x - ax, y - ay)
            if d < 0.85 * max(r, ar):
                too_close = True
                break
        if not too_close:
            accepted.append((x, y, r))

    px_per_mm = n / diameter_mm
    colonies = []
    for x, y, r in accepted:
        colonies.append(dict(
            x_frac=round(x / n, 4),
            y_frac=round(y / n, 4),
            diameter_mm=round((2 * r) / px_per_mm, 2),
        ))

    count = len(colonies)
    diam_list = sorted(c["diameter_mm"] for c in colonies)
    median_d = diam_list[len(diam_list) // 2] if diam_list else None

    explained_area = sum(np.pi * (c["diameter_mm"] * px_per_mm / 2) ** 2 for c in colonies)
    coverage_ratio = (explained_area / detected_area) if detected_area > 0 else 0.0
    confidence = float(np.clip(coverage_ratio, 0.0, 1.0))

    reliable = True
    note = f"Detected {count} colonies."
    if coverage_hint > 0.5:
        confidence = min(confidence, 0.25)
        reliable = False
        note = ("Growth looks confluent/overlapping across much of the plate. "
               "Individual colonies can't be reliably counted here. Treat this "
               "count as a rough lower bound, not a true tally.")
    elif count == 0:
        reliable = False
        note = "No distinct colonies detected; plate may be blank or too low-contrast to analyze."
    elif confidence < 0.35:
        reliable = False
        note = f"Detected {count} candidate colonies, but with low confidence, so it is worth a visual double-check."

    return dict(count=count, colonies=colonies, median_diameter_mm=median_d,
               confidence=round(confidence, 2), reliable=reliable, note=note)
