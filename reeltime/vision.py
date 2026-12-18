"""Small pixel helpers. Frames are RGB uint8 arrays shaped (H, W, 3)."""
from collections import deque

import numpy as np


def crop(frame: np.ndarray, region) -> tuple[np.ndarray, tuple[int, int]]:
    """Cut out a fractional region [l, t, r, b]; returns (pixels, (x0, y0))."""
    h, w = frame.shape[:2]
    l, t, r, b = region
    x0, y0, x1, y1 = int(l * w), int(t * h), int(r * w), int(b * h)
    return frame[y0:y1, x0:x1], (x0, y0)


def color_mask(img: np.ndarray, rgb, tol: int) -> np.ndarray:
    """True where every channel is within `tol` of `rgb`."""
    diff = np.abs(img.astype(np.int16) - np.asarray(rgb, dtype=np.int16))
    return (diff <= tol).all(axis=-1)


def best_row_fraction(mask: np.ndarray) -> float:
    """Largest share of matching pixels found in any single row."""
    if mask.size == 0:
        return 0.0
    return float(mask.mean(axis=1).max())


def find_blobs(mask: np.ndarray, min_area: int, step: int = 4, with_box: bool = False):
    """Connected areas of True pixels, as (cx, cy, area) in mask coordinates
    (plus box width and height with `with_box`).

    Works on a grid sampled every `step` pixels, which is plenty for
    finding big things like buttons and keeps it fast in plain Python.
    """
    small = mask[::step, ::step]
    h, w = small.shape
    seen = np.zeros_like(small, dtype=bool)
    blobs = []
    for y, x in zip(*np.nonzero(small)):
        if seen[y, x]:
            continue
        seen[y, x] = True
        queue, count, sx, sy = deque([(y, x)]), 0, 0, 0
        minx = maxx = x
        miny = maxy = y
        while queue:
            cy, cx = queue.popleft()
            count += 1
            sx += cx
            sy += cy
            minx, maxx = min(minx, cx), max(maxx, cx)
            miny, maxy = min(miny, cy), max(maxy, cy)
            for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                if 0 <= ny < h and 0 <= nx < w and small[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    queue.append((ny, nx))
        area = count * step * step
        if area >= min_area:
            blob = (sx / count * step, sy / count * step, area)
            if with_box:
                blob += ((maxx - minx + 1) * step, (maxy - miny + 1) * step)
            blobs.append(blob)
    blobs.sort(key=lambda b: -b[2])
    return blobs


def _longest_runs(mask: np.ndarray):
    """For each column: (length, start, end) of its longest vertical True run."""
    h, w = mask.shape
    out = np.zeros((w, 3), dtype=np.int32)
    padded = np.zeros((h + 2, w), dtype=np.int8)
    padded[1:-1] = mask
    d = np.diff(padded, axis=0)
    for x in np.nonzero(mask.any(axis=0))[0]:
        starts = np.nonzero(d[:, x] == 1)[0]
        ends = np.nonzero(d[:, x] == -1)[0]
        lengths = ends - starts
        k = int(lengths.argmax())
        out[x] = (lengths[k], starts[k], ends[k] - 1)
    return out


def find_cast_bar(frame: np.ndarray, region, min_height_frac: float = 0.04):
    """Find Fisch's cast power bar and how full its white part is.

    The bar is a thin vertical tube drawn with a black outline on both sides,
    a green cap on top, and a white fill that rises from the bottom. It moves
    with the avatar and scales with camera zoom, so it's found by shape, not
    by a fixed position. Returns (fill 0–1, (x, top, bottom)) or None.
    """
    img, (x0, y0) = crop(frame, region)
    if img.size == 0:
        return None
    a = img.astype(np.int16)
    black = a.max(axis=2) < 32
    min_len = max(16, int(min_height_frac * frame.shape[0]))
    runs = _longest_runs(black)
    cols = [x for x in range(len(runs)) if runs[x, 0] >= min_len]
    if len(cols) < 2:
        return None

    # Group neighbouring columns (an outline can be 1–3 px thick at high zoom).
    groups, cur = [], [cols[0]]
    for x in cols[1:]:
        if x - cur[-1] <= 1:
            cur.append(x)
        else:
            groups.append(cur)
            cur = [x]
    groups.append(cur)

    best = None
    for gl, gr in zip(groups, groups[1:]):
        left, right = gl[-1], gr[0]
        gap = right - left - 1
        if not 2 <= gap <= 30:
            continue
        l_len, l_top, l_bot = runs[left]
        r_len, r_top, r_bot = runs[right]
        top, bottom = max(l_top, r_top), min(l_bot, r_bot)
        if bottom - top < min_len or abs(l_len - r_len) > 0.25 * max(l_len, r_len):
            continue
        inner = a[top:bottom + 1, left + 1:right]
        if (inner.max(axis=2) < 32).mean() > 0.3:  # the inside must not be outline-black
            continue
        # The tube should be much taller than wide.
        if (bottom - top) < 4 * (gap + 2):
            continue
        center = inner[:, gap // 2]
        whiteish = (center.min(axis=1) > 140) & ((center.max(axis=1) - center.min(axis=1)) < 45)
        if whiteish.any():
            white_top = int(np.nonzero(whiteish)[0][0])
            fill = (len(center) - white_top) / len(center)
        else:
            fill = 0.0
        height = bottom - top
        if best is None or height > best[2]:
            best = (fill, (x0 + left + 1 + gap // 2, y0 + top, y0 + bottom), height)
    if best is None:
        return None
    return best[0], best[1]


def _row_runs(mask_row: np.ndarray):
    """(start, end) of every True run in a 1-D mask, end inclusive."""
    padded = np.concatenate(([0], mask_row.astype(np.int8), [0]))
    d = np.diff(padded)
    return list(zip(np.nonzero(d == 1)[0], np.nonzero(d == -1)[0] - 1))


def _pool2(mask: np.ndarray) -> np.ndarray:
    """Half-size mask: a cell is True if any of its 2x2 pixels is."""
    h, w = mask.shape[0] // 2 * 2, mask.shape[1] // 2 * 2
    m = mask[:h, :w]
    return m[0::2, 0::2] | m[1::2, 0::2] | m[0::2, 1::2] | m[1::2, 1::2]


def _circle_cover(m, cy, cx, rad, points):
    """Share of `points` evenly spaced on a circle that land on True cells."""
    angles = np.linspace(0, 2 * np.pi, points, endpoint=False)
    ys = np.clip(np.round(cy + rad * np.sin(angles)).astype(int), 0, m.shape[0] - 1)
    xs = np.clip(np.round(cx + rad * np.cos(angles)).astype(int), 0, m.shape[1] - 1)
    return float(m[ys, xs].mean())


def find_shake_buttons(frame, region, radius_fracs=(0.052, 0.058, 0.064, 0.070, 0.076),
                       min_cover=0.55, points=48):
    """SHAKE buttons, found by their bright light-blue ring.

    The disc inside is see-through (navy over water, grey-green over land) and
    the button pops in with a small size animation, so this looks for circles
    of ring color: for each point, how much of a circle of radius R around it
    lands on ring pixels (a small Hough transform). Gaps in the ring and other
    light-blue things (an icy rod, bright water) don't form circles.
    Returns [(x, y), ...] in frame pixels, best first.
    """
    img, (x0, y0) = crop(frame, region)
    if img.size == 0:
        return []
    H = frame.shape[0]
    a = img.astype(np.int16)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    ring = (b > 242) & (g > 130) & (r < 165) & (b - r > 95)
    m = _pool2(ring)
    # widen by one cell so a slightly-off radius still hits
    m = m | np.roll(m, 1, 0) | np.roll(m, -1, 0) | np.roll(m, 1, 1) | np.roll(m, -1, 1)
    mh, mw = m.shape
    angles = np.linspace(0, 2 * np.pi, points, endpoint=False)
    best = np.zeros((mh, mw), dtype=np.float32)
    best_r = np.zeros((mh, mw), dtype=np.float32)
    for frac in radius_fracs:
        rad = frac * H / 2  # in half-size cells
        acc = np.zeros((mh, mw), dtype=np.int16)
        for ang in angles:
            dy, dx = int(round(rad * np.sin(ang))), int(round(rad * np.cos(ang)))
            ys = slice(max(0, -dy), min(mh, mh - dy))
            xs = slice(max(0, -dx), min(mw, mw - dx))
            acc[ys, xs] += m[max(0, dy):mh + min(0, dy), max(0, dx):mw + min(0, dx)]
        cover = acc / points
        better = cover > best
        best[better] = cover[better]
        best_r[better] = rad
    out = []
    work = best.copy()
    while True:
        k = int(work.argmax())
        cy, cx = divmod(k, mw)
        if work[cy, cx] < min_cover:
            break
        rad = best_r[cy, cx]
        # A real ring stands alone: inside is the see-through disc, outside is the
        # game. Bright busy water is ring-colored everywhere, so it fails this.
        inner = _circle_cover(m, cy, cx, rad * 0.6, points)
        outer = _circle_cover(m, cy, cx, rad * 1.35, points)
        if work[cy, cx] - max(inner, outer) >= 0.35:
            out.append((x0 + cx * 2 + 1, y0 + cy * 2 + 1))
        y_a, y_b = max(0, int(cy - rad)), int(cy + rad) + 1
        x_a, x_b = max(0, int(cx - rad)), int(cx + rad) + 1
        work[y_a:y_b, x_a:x_b] = 0
    return out


def _merge_runs(runs, max_gap):
    """Join runs separated by gaps of at most `max_gap` pixels."""
    out = []
    for s, e in runs:
        if out and s - out[-1][1] - 1 <= max_gap:
            out[-1] = (out[-1][0], e)
        else:
            out.append((s, e))
    return out


# --- reel minigame -----------------------------------------------------------
#
# What the reel UI looks like, whatever place you fish in:
#   * your bar: solid white (241), or brown -> red while the fish is outside it;
#     grey arrow icons on it. Solid, so the background never changes it.
#   * the fish line: always exactly (67, 75, 91), drawn on top.
#   * the track: SEE-THROUGH, about a quarter of the brightness of what's behind
#     it. Its colour changes (dark orange over magma, near-black in caves) but it
#     is always dark: no channel above ~70.
#   * the walls (where the bar stops): the track is centred in the Fisch window
#     and is TRACK_WIDTH of its width. Where the background is brighter than the
#     track the walls are measured; in dark places the known geometry is used.

TRACK_WIDTH = 553 / 1366      # measured at 1366 px wide: walls at x 406 and 959
TRACK_DARK = 72               # track pixels never get brighter than this


def _fish_color(r, g, b):
    """The fish line is always (67, 75, 91). Loose 'bluish' tests also matched
    water with Camera Mode on, so match that colour closely."""
    return ((abs(r - 67) <= 12) & (abs(g - 75) <= 12) & (abs(b - 91) <= 12)
            & (b - g >= 8) & (b - r >= 12))


def _reel_classes(a):
    a = a.astype(np.int16)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    mx, mn = a.max(axis=-1), a.min(axis=-1)
    track = mx <= TRACK_DARK
    white = (mn > 170) & ((mx - mn) < 25)
    tint = (r > TRACK_DARK) & (r <= 105) & (r - b >= 12) & (r > g) & (g <= 85) & (b <= 75)
    fish = _fish_color(r, g, b)
    icon = ((mx - mn) < 8) & (mn > 100) & (mx < 165)
    body = white | tint
    return track, body, body | icon, fish, tint


def _bar_runs(body, barish, W, lo=0, hi=None):
    """Bar-like stretches of one row: white/tinted with grey icons. Gaps up to a
    fish line's width are bridged (the line can sit on the bar); not the fish
    colour itself, which water can have too."""
    hi = len(body) - 1 if hi is None else hi
    seg = barish[lo:hi + 1]
    out = []
    for s, e in _merge_runs(_row_runs(seg), max(3, int(0.012 * W))):
        n = e - s + 1
        if 0.03 * W <= n <= 0.5 * W and body[lo + s:lo + e + 1].mean() > 0.5:
            out.append((lo + s, lo + e))
    return out


def _side_track(track, s, e, W):
    """How much of the stretch just left / right of the bar is track."""
    L = max(4, int(0.02 * W))
    left = track[max(0, s - L):s]
    right = track[e + 1:e + 1 + L]
    return (left.mean() if len(left) == L else 0.0), (right.mean() if len(right) == L else 0.0)


def _expected_walls(W):
    half = TRACK_WIDTH * W / 2
    return round((W - 1) / 2 - half), round((W - 1) / 2 + half)


def _walls(track_row, s, e, W):
    """Walls for a bar at s..e: measured where the dark track visibly ends,
    otherwise from the known track size (centred in the window)."""
    half = TRACK_WIDTH * W / 2
    exp_l, exp_r = (W - 1) / 2 - half, (W - 1) / 2 + half
    tol = 2  # trust a measured wall only if it agrees with the geometry anyway

    def walk(i, step):
        last, gap = i, 0
        while 0 <= i < len(track_row):
            if track_row[i]:
                last, gap = i, 0
            else:
                gap += 1
                if gap > 2:
                    break
            i += step
        return last

    ml = walk(s - 1, -1) if s > 0 and track_row[s - 1] else s
    mr = walk(e + 1, +1) if e + 1 < len(track_row) and track_row[e + 1] else e
    wl = ml if abs(ml - exp_l) <= tol else round(exp_l)
    wr = mr if abs(mr - exp_r) <= tol else round(exp_r)
    return wl, wr


def _fish_rows(frame, y, wl, wr):
    """Fish-line pixels on a few rows of the bar (a fast-moving line blurs out on
    some rows). Between the walls only the track and your bar can be behind it,
    and neither can ever have the fish line's colour."""
    H = frame.shape[0]
    dy = max(2, int(0.008 * H))
    hit = np.zeros(wr - wl + 1, bool)
    for yy in (y - dy, y, y + dy):
        if 0 <= yy < H:
            a = frame[yy, wl:wr + 1].astype(np.int16)
            hit |= _fish_color(a[:, 0], a[:, 1], a[:, 2])
    return hit


def _result(frame, frame_row_cls, y, s, e, walls, W):
    track, body, barish, fish, tint = frame_row_cls
    wl, wr = walls
    fish_x = None
    runs = [(a, b) for a, b in _row_runs(_fish_rows(frame, y, wl, wr)) if 1 <= b - a + 1 <= 0.03 * W]
    if runs:
        a, b = max(runs, key=lambda t: t[1] - t[0])
        fish_x = wl + (a + b) / 2
    return {
        "y": int(y),
        "track": (int(wl), int(wr)),
        "inner": (int(wl), int(wr)),
        "bar": (int(max(s, wl)), int(min(e, wr))),
        "fish_x": fish_x,
        "tinted": bool(tint[s:e + 1].mean() > 0.5),
    }


def _track_band(frame, y, cols):
    """Per column: a dark band 16-28 px tall near row y with lighter pixels right
    above and below it (the reel track; it's see-through, so no colour test).
    Returns (ok per column, the band's (top, bottom) rows where ok)."""
    H = frame.shape[0]
    y0, y1 = max(0, y - 18), min(H, y + 26)
    dark = frame[y0:y1, cols].astype(np.int16).max(2) <= TRACK_DARK
    n = dark.shape[0]
    ok = np.zeros(len(cols), bool)
    rows = []
    for c in range(dark.shape[1]):
        d = np.diff(np.r_[0, dark[:, c].astype(np.int8), 0])
        st, en = np.where(d == 1)[0], np.where(d == -1)[0]
        if not len(st):
            continue
        k = int(np.argmax(en - st))
        if 16 <= en[k] - st[k] <= 28 and st[k] > 0 and en[k] < n:
            ok[c] = True
            rows.append((y0 + st[k], y0 + en[k]))
    return ok, rows


def reel_area_score(frame, y, walls):
    """Is the reel minigame still on screen around row y, whatever your bar looks
    like? Share (0..1) of columns between the walls showing the track (~0.5 with
    your bar on it), or 0 unless the track also visibly ends at a wall: dark just
    inside, lighter just outside. Scenery never passed both (5,148 checks)."""
    H, W = frame.shape[:2]
    wl, wr = walls
    if wl - 12 < 0 or wr + 13 > W:
        return 0.0
    wall = False
    for inside, outside in ((np.arange(wl + 2, wl + 14, 2), np.arange(wl - 12, wl - 3, 2)),
                            (np.arange(wr - 12, wr - 1, 2), np.arange(wr + 4, wr + 13, 2))):
        ok, rows = _track_band(frame, y, inside)
        if ok.mean() < 0.8:
            continue
        r0 = int(np.median([r[0] for r in rows]))
        r1 = int(np.median([r[1] for r in rows]))
        if (frame[r0 + 3:r1 - 3, outside].astype(np.int16).max(2) > TRACK_DARK).mean() >= 0.7:
            wall = True
            break
    if not wall:
        return 0.0
    ok, _ = _track_band(frame, y, np.arange(wl + 4, wr - 3, 3))
    return float(ok.mean())


def fish_line_x(frame, y, walls):
    """x of the fish line on the reel's rows, or None."""
    wl, wr = walls
    W = frame.shape[1]
    runs = [(a, b) for a, b in _row_runs(_fish_rows(frame, y, wl, wr)) if 1 <= b - a + 1 <= 0.03 * W]
    if not runs:
        return None
    a, b = max(runs, key=lambda t: t[1] - t[0])
    return wl + (a + b) / 2


def read_reel_row(frame, y, walls, width=None):
    """Fast re-read of a reel bar we already found: one row, between the walls.

    Well under a millisecond. Returns the same dict as find_reel_bar, or None if
    the reel bar isn't on that row any more.
    """
    H, W = frame.shape[:2]
    if not 0 <= y < H:
        return None
    wl, wr = walls
    cls = _reel_classes(frame[y])
    track, body, barish, fish, tint = cls
    runs = _bar_runs(body, barish, W, wl, wr)
    if width:
        runs = [(s, e) for s, e in runs if 0.75 * width <= e - s + 1 <= 1.25 * width]
    if not runs:
        return None
    if width:
        s, e = min(runs, key=lambda t: abs(t[1] - t[0] + 1 - width))
    else:
        s, e = max(runs, key=lambda t: t[1] - t[0])
    # The rest of the span between the walls must be track (or the fish line).
    rest = np.ones(wr - wl + 1, bool)
    rest[s - wl:e - wl + 1] = False
    ok = (track | fish)[wl:wr + 1][rest]
    if len(ok) and ok.mean() < 0.8:
        return None
    return _result(frame, cls, y, s, e, (wl, wr), W)


def find_reel_bar(frame, region, near=None, start=False, **_):
    """Find the reel minigame bar. Returns a dict (y, bar, inner walls, fish_x,
    tinted) or None.

    near: a previous result; then only rows close to it are searched.
    start: only accept the minigame as it looks when it appears: a white bar
        centred in the window with the fish line in its middle and track on
        both sides. Stops things like a caught fish's model from counting.
    """
    H, W = frame.shape[:2]
    if near is not None:
        ys = range(max(0, near["y"] - 14), min(H, near["y"] + 15))
        width = near["bar"][1] - near["bar"][0] + 1
        hits = [h for h in (read_reel_row(frame, y, near["inner"], width) for y in ys) if h]
        if hits:
            return hits[len(hits) // 2]
        return None

    img, (ox, oy) = crop(frame, region)
    if img.size == 0:
        return None
    track, body, barish, fish, tint = _reel_classes(img)
    dy = max(2, int(0.008 * H))
    # Nothing of the bar is past the walls: cut there (end markers, snow, ...).
    el, er = _expected_walls(W)
    lo, hi = max(0, el - ox), min(img.shape[1] - 1, er - ox)
    cands = []
    for y in range(dy, img.shape[0] - dy, 2):
        for s, e in _bar_runs(body[y], barish[y], W, lo, hi):
            lt, rt = _side_track(track[y], s, e, W)
            if max(lt, rt) < 0.8:
                continue
            # A real bar is a thick rectangle: the same stretch a few rows up and down.
            if not all(any(abs(s2 - s) <= 3 and abs(e2 - e) <= 3
                           for s2, e2 in _bar_runs(body[yy], barish[yy], W, lo, hi))
                       for yy in (y - dy, y + dy)):
                continue
            c = ox + (s + e) / 2
            if start and (min(lt, rt) < 0.8 or abs(c - (W - 1) / 2) > 0.01 * W):
                continue
            score = (2 if min(lt, rt) >= 0.8 else 1, -abs(c - (W - 1) / 2))
            cands.append((score, y, s, e))
    if not cands:
        return None
    best = max(cands)
    _, _, s, e = best
    ys = sorted(y for _, y, s2, e2 in cands if abs(s2 - s) <= 3 and abs(e2 - e) <= 3)
    y = ys[len(ys) // 2]
    row_cls = _reel_classes(frame[oy + y])
    walls = _walls(row_cls[0], ox + s, ox + e, W)
    s, e = max(ox + s, walls[0]) - ox, min(ox + e, walls[1]) - ox  # bright places past a wall
    if e - s + 1 < 0.03 * W:
        return None
    res = _result(frame, row_cls, oy + y, ox + s, ox + e, walls, W)
    if start:
        b0, b1 = res["bar"]
        mid, quarter = (b0 + b1) / 2, (b1 - b0) / 4
        if res["tinted"] or res["fish_x"] is None or abs(res["fish_x"] - mid) > quarter:
            return None
    return res
