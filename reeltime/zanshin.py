"""Black Fairy with the Zanshin Zen skin: its own reel UI and Soul Judgement.

Calibrated on a lossless recording (recordings/rec-20261215-211714: 4 reels,
4 Soul Judgements, Sober window 1366x738). Templates come from
tools/build_zanshin_templates.py and live in reeltime/data/zanshin_zen.npz.

Reel UI
  - Track: a silver blade with yin-yang and katana decorations. Same walls as the
    standard reel (x 406..959 at width 1366).
  - Your bar: a rounded box of pure black (0,0,0), white outline, a white 禅 in
    the middle, ~206 px wide (control 0.08). Pure black almost never happens in
    the game world, so it's found by that plus its white ends.
  - Fish: a hanging kunai (black ring on top, silver blade through your bar).
    It's the same picture every frame, so it's found by matching that picture:
    exact colours, or its shape when it fades (stunned after a Soul Judgement hit,
    with green smoke around it).

Soul Judgement (with the mastery it comes ~2.3-2.5 s into every reel)
  A blade appears above your avatar with a big black gem in its middle and an
  "F" prompt under it. A dark vertical bar slides across the blade (~250-290
  px/s, from the left or right end); stop it on the gem with the special action
  key. Hits stopped at +10 and -6 px from the gem, misses at -21 and +24.
  Before pressing, all of these must hold:
    1. the blade matches its template (>= 80% of its pixels; ~0.1 otherwise),
    2. the F prompt (black key box inside a white diamond) has shown up,
    3. a dark bar is found on the blade, moving steadily one way at a believable
       speed (170-380 px/s) over at least 0.08 s.
  The bar can be hard to see right over the gem, so the press is timed from its
  measured speed, from the last time it was seen (up to 0.45 s back).
  Then F is timed from the bar's speed so the bar stops on the gem, allowing for
  the delay between seeing a frame and the game getting the key. That delay is
  re-learned from where the bar actually stopped after each press.
"""
import logging
import math
from collections import deque
from functools import lru_cache
from pathlib import Path

import numpy as np

from . import vision
from .fishing import Detector

log = logging.getLogger(__name__)

DATA = Path(__file__).resolve().parent / "data" / "zanshin_zen.npz"
REF_W, REF_H = 1366, 738
BLACK = 6           # the bar is exactly 0,0,0; allow a little for blending
BAR_W = (0.11, 0.205)   # bar width as a share of the window width (~206 px)


@lru_cache(maxsize=1)
def _data():
    d = np.load(DATA)
    out = {k: d[k] for k in d.files}
    # kunai pixels, subsampled for speed (every 2nd one is plenty)
    yy, xx = np.where(out["kunai_body"])
    keep = slice(None, None, 2)
    out["k_yy"], out["k_xx"] = yy[keep], xx[keep]
    ref = out["kunai_ref"].astype(np.int16)
    out["k_vals"] = ref[out["k_yy"], out["k_xx"]]
    g = ref.mean(2)[out["k_yy"], out["k_xx"]].astype(np.float32)
    out["k_grey"] = (g - g.mean()) / g.std()
    # blade pixels, every 3rd stable one
    if "blade_live_mask" in out:
        # Only the blade pixels that look the same over every background (its edges
        # are see-through); learned from live runs by tools/refine_zanshin_blade.py.
        by, bx = np.where(out["blade_live_mask"])
        out["b_yy"], out["b_xx"] = by, bx
        out["b_vals"] = out["blade_live_ref"].astype(np.int16)[by, bx]
        out["blade_min"] = 0.45   # shown: ~0.99 (lowest seen 0.53); otherwise <= 0.25
    else:
        by, bx = np.where(out["blade_mask"])
        out["b_yy"], out["b_xx"] = by[::3], bx[::3]
        out["b_vals"] = out["blade_ref"].astype(np.int16)[out["b_yy"], out["b_xx"]]
        out["blade_min"] = 0.8
    if "area_mask" in out:
        ay, ax = np.where(out["area_mask"])
        out["a_yy"], out["a_xx"] = ay[::2], ax[::2]
        out["a_vals"] = out["area_ref"].astype(np.int16)[out["a_yy"], out["a_xx"]]
    # where the blade is bright: a dark bar shows up there
    blade = out["blade_ref"].astype(np.int16)
    out["b_bright"] = out["blade_mask"] & (blade.min(2) > 120)
    return out


def _runs(mask):
    d = np.diff(np.r_[0, mask.astype(np.int8), 0])
    return list(np.where(d == 1)[0]), list(np.where(d == -1)[0])


def _end_marked(px):
    """The bar's end: its white outline, or red (a rare fish's ability turns an
    end of the bar red). `px`: the few pixels just outside that end."""
    if not len(px):
        return False
    px = px.astype(np.int16)
    white = px.min(-1) > 150
    red = (px[..., 0] > 120) & (px[..., 1] < 100) & (px[..., 2] < 100)
    return bool((white | red).any())


def _bar_in_row(f, y, lo, hi):
    """(l, r) of the black bar in row y between columns lo..hi, or None."""
    W = f.shape[1]
    row = f[y, lo:hi].astype(np.int16)
    blk = row.max(1) <= BLACK
    st, en = _runs(blk)
    # the glyph and the kunai cut the black into pieces: bridge short gaps
    ms, me = [], []
    for s, e in zip(st, en):
        if ms and s - me[-1] <= 0.033 * W:
            me[-1] = e
        else:
            ms.append(s)
            me.append(e)
    best = None
    for s, e in zip(ms, me):
        if not BAR_W[0] * W <= e - s <= BAR_W[1] * W or blk[s:e].mean() < 0.6:
            continue
        l, r = s + lo, e - 1 + lo
        if _end_marked(f[y, max(l - 6, 0):l]) and _end_marked(f[y, r + 1:r + 7]):
            if best is None or e - s > best[1] - best[0]:
                best = (l, r)
    return best


def _bar_in_rows(f, rows, lo=None, hi=None):
    """The bar seen consistently (within 4 px) in at least two of `rows`."""
    W = f.shape[1]
    wl, wr = vision._expected_walls(W)
    lo = max(0, wl - 10) if lo is None else lo
    hi = min(W, wr + 11) if hi is None else hi
    hits = [b for y in rows if 0 <= y < f.shape[0] and (b := _bar_in_row(f, y, lo, hi))]
    if len(hits) < 2:
        return None
    ls = np.array([h[0] for h in hits])
    rs = np.array([h[1] for h in hits])
    l, r = int(np.median(ls)), int(np.median(rs))
    if (np.abs(ls - l) <= 4).sum() < 2 or (np.abs(rs - r) <= 4).sum() < 2:
        return None
    return l, r


def _bar_top(f, l, r, y):
    """Top and bottom rows of the bar, scanning up/down from row y."""
    W = f.shape[1]
    inset = int(0.018 * W)
    cols = (f[:, [l + inset, r - inset]].astype(np.int16).max(2) <= BLACK).any(1)
    top = y
    while top > 0 and cols[top - 1]:
        top -= 1
    bot = y
    while bot < f.shape[0] - 1 and cols[bot + 1]:
        bot += 1
    return top, bot


def _bar_through_smoke(f, near):
    """Hit effects (smoke) tint the bar: look for a nearly-black stretch of the
    same width right where the bar just was."""
    top, bot, l, r = near
    w = r - l
    W = f.shape[1]
    lo, hi = max(0, l - 40), min(W, r + 41)
    found = []
    for y in (top + 8, top + 14, top + 20):
        dk = f[y, lo:hi].astype(np.int16).max(1) <= 60
        if len(dk) <= w:
            return None
        c = np.convolve(dk, np.ones(w + 1), "valid")
        j = int(c.argmax())
        if c[j] / (w + 1) >= 0.8:
            found.append(lo + j)
    if len(found) < 2 or max(found) - min(found) > 4:
        return None
    nl = int(np.median(found))
    return top, bot, nl, nl + w


CHAIN_W = (0.04, 0.205)  # a chained bar is smaller (~82 px seen); share of the width


def _bar_chained(f, near):
    """A rare-fish mechanic shrinks your bar and wraps it in chains: the black is
    cut up by grey chain links, so the normal finder can't
    see it. In the bar's rows, look for a stretch of columns that are mostly black
    or red (chains bridged) whose both ends look like the bar's ends.
    (Seen once so far: 82 px wide; its left end was red from another ability.)"""
    top, bot, l0, r0 = near
    W = f.shape[1]
    wl, wr = vision._expected_walls(W)
    lo, hi = max(0, wl - 10), min(W, wr + 11)
    band = f[top + 3:bot - 2, lo:hi].astype(np.int16)
    if band.shape[0] < 10:
        return None
    dark = band.max(2) <= 40
    red = (band[..., 0] > 120) & (band[..., 1] < 100) & (band[..., 2] < 100)
    frac = np.convolve((dark | red).mean(0), np.ones(7) / 7, "same")
    st, en = _runs(frac >= 0.35)
    ms, me = [], []
    for a, b in zip(st, en):                 # a chain link can split it: bridge
        if ms and a - me[-1] <= 8:
            me[-1] = b
        else:
            ms.append(a)
            me.append(b)
    best = None
    for a, b in zip(ms, me):
        if not CHAIN_W[0] * W <= b - a <= CHAIN_W[1] * W:
            continue
        l, r = a + lo, b - 1 + lo
        # both ends must look like the bar's ends (white outline, or red), which
        # a bar half hidden by smoke doesn't have on its smoky side
        rows = f[top + 6:bot - 4]
        lw = np.mean([_end_marked(rw[max(l - 8, 0):l + 1]) for rw in rows])
        rw_ = np.mean([_end_marked(rw[r:r + 9]) for rw in rows])
        if min(lw, rw_) < 0.5:
            continue
        # the bar's own rows only: right above and below it isn't black
        above = (f[top - 4, l:r].astype(np.int16).max(1) <= 40).mean()
        below = (f[bot + 4, l:r].astype(np.int16).max(1) <= 40).mean() if bot + 4 < f.shape[0] else 0
        if max(above, below) > 0.5:
            continue
        d = abs((l + r) / 2 - (l0 + r0) / 2)
        if best is None or d < best[0]:
            best = (d, l, r)
    if best is None:
        return None
    return top, bot, best[1], best[2]


def find_bar(f, near=None):
    """(top, bot, l, r) of your bar, or None. `near`: the last (top, bot, l, r)."""
    if near is not None:
        top = near[0]
        rows = [top + 8, top + 14, top + 20]
        b = _bar_in_rows(f, rows)
        if b is None:   # still sliding up at the start of the reel
            rows = range(top - 30, top + 40, 4)
            b = _bar_in_rows(f, rows)
        if b is None:
            return _bar_through_smoke(f, near) or _bar_chained(f, near)
    else:
        H = f.shape[0]
        rows = range(int(0.74 * H), int(0.96 * H), 3)
        b = _bar_in_rows(f, rows)
    if b is None:
        return None
    l, r = b
    mid = [y for y in rows if 0 <= y < f.shape[0] and _bar_in_row(f, y, l - 3, r + 4)]
    if not mid:
        return None
    top, bot = _bar_top(f, l, r, mid[len(mid) // 2])
    if not 0.017 * f.shape[1] <= bot - top + 1 <= 0.027 * f.shape[1]:   # ~29 px tall
        return None
    return top, bot, l, r


def find_kunai(f, top, lo, hi):
    """Kunai middle x between columns lo..hi (its middle), and a 0..1 score.

    Exact colours first; its shape (normalised correlation) when it's faded."""
    d = _data()
    H, W = f.shape[:2]
    ref = d["kunai_ref"]
    hw = ref.shape[1] // 2
    cx = float(d["kunai_cx"])
    y0 = top + int(d["kunai_dy"])
    if y0 < 0 or y0 + ref.shape[0] > H:
        return None, 0.0
    lo, hi = max(lo, hw), min(hi, W - hw - 1)
    if hi <= lo:
        return None, 0.0
    a = f[y0:y0 + ref.shape[0], lo - hw:hi + hw + 1].astype(np.int16)
    n = hi - lo + 1
    g = a[d["k_yy"][:, None], d["k_xx"][:, None] + np.arange(n)[None, :]]   # P, X, 3
    exact = (np.abs(g - d["k_vals"][:, None, :]).max(2) <= 30).mean(0)
    j = int(exact.argmax())
    if exact[j] >= 0.6:
        return lo + j + (cx - hw), float(exact[j])
    gg = g.mean(2).astype(np.float32)
    gg = (gg - gg.mean(0)) / (gg.std(0) + 1e-3)
    ncc = (gg * d["k_grey"][:, None]).mean(0)
    j = int(ncc.argmax())
    rest = ncc.copy()
    rest[max(0, j - 12):j + 13] = -1
    if ncc[j] >= 0.6 and ncc[j] - rest.max() >= 0.2:
        return lo + j + (cx - hw), float(ncc[j])
    return None, float(max(exact.max(), ncc[j]))


class ZanshinDetector(Detector):
    """Reads the Zanshin Zen reel; everything before the reel is standard."""

    def __init__(self, cfg):
        super().__init__(cfg)
        _data()  # fail early if the templates are missing
        self._warned_size = False

    def _size_ok(self, frame):
        h, w = frame.shape[:2]
        if (w, h) == (REF_W, REF_H):
            return True
        if not self._warned_size:
            log.warning("the Zanshin Zen preset is calibrated for a %dx%d window, this one "
                        "is %dx%d: share the same Sober window size", REF_W, REF_H, w, h)
            self._warned_size = True
        return False

    def _state(self, frame, bar, fish, score):
        W = frame.shape[1]
        walls = vision._expected_walls(W)
        top, bot, l, r = bar
        return {"y": (top + bot) // 2, "top": top, "bot": bot, "raw_bar": (l, r),
                "track": walls, "inner": walls,
                "bar": (max(l, walls[0]), min(r, walls[1])), "fish_x": fish,
                "fish_score": score, "tinted": False}

    def reel_state(self, frame):
        """The reel as it appears at its start: bar centred, kunai in its middle.
        Strict, so nothing else (catch popups, other UI) passes for a new reel."""
        if not self.reel_calibrated or frame is None or not self._size_ok(frame):
            return None
        bar = find_bar(frame)
        if bar is None:
            return None
        top, bot, l, r = bar
        W = frame.shape[1]
        centre = (W - 1) / 2
        if abs((l + r) / 2 - centre) > 0.01 * W:
            return None
        fish, score = find_kunai(frame, top, int(centre - 0.03 * W), int(centre + 0.03 * W))
        if fish is None or score < 0.7:
            return None
        return self._state(frame, bar, fish, score)

    def reel_track(self, frame, prev, allow_full=True):
        if not self.reel_calibrated or frame is None or not self._size_ok(frame):
            return None
        near = (prev["top"], prev["bot"], *prev["raw_bar"]) if prev is not None else None
        bar = find_bar(frame, near=near)
        if bar is None and prev is not None and allow_full:
            bar = find_bar(frame)
        if bar is None:
            return None
        W = frame.shape[1]
        wl, wr = vision._expected_walls(W)
        fish, score = None, 0.0
        if prev is not None and prev.get("fish_x") is not None:
            px = int(prev["fish_x"])
            fish, score = find_kunai(frame, bar[0], px - int(0.045 * W), px + int(0.045 * W))
        if fish is None:
            fish, score = find_kunai(frame, bar[0], wl, wr)
        return self._state(frame, bar, fish, score)

    def reel_area(self, frame, prev):
        """The Zanshin reel area (track, katanas, yin-yang; learned from live runs by
        tools/learn_zanshin_reel_area.py) at your bar's last height. In reels it
        scores 0.49-0.86 even when the bar can't be read; otherwise <= 0.31."""
        if prev is None or frame is None or not self._size_ok(frame):
            return False
        d = _data()
        if "area_mask" not in d:
            return self.reel_fish(frame, prev) is not None
        up, down, x0, x1 = (int(v) for v in d["area_box"])
        top = prev["top"]
        if top - up < 0 or top + down > frame.shape[0]:
            return False
        a = frame[top - up:top + down, x0:x1].astype(np.int16)[d["a_yy"], d["a_xx"]]
        return float((np.abs(a - d["a_vals"]).max(1) <= 30).mean()) >= 0.4

    def reel_fish(self, frame, prev):
        """The kunai's x while the bar can't be read, if it's clearly still there."""
        if not self.reel_calibrated or frame is None or not self._size_ok(frame):
            return None
        W = frame.shape[1]
        wl, wr = vision._expected_walls(W)
        fish, score = find_kunai(frame, prev["top"], wl, wr)
        return fish if fish is not None and score >= 0.6 else None

    def reel_visible(self, frame):
        if not self.reel_calibrated:
            return None
        return self.reel_state(frame) is not None


LEAD_SAVE = (0.05, 0.16)    # key leads worth keeping for the next run (s)
LEAD_START = 0.095          # start here if the saved one is outside LEAD_SAVE


class SoulJudgement:
    """Watches every reel frame for Soul Judgement and presses the key on the gem."""

    def __init__(self, cfg, inputs, clock, sleep):
        z = cfg.get("zanshin", {})
        self.key = z.get("special_key", "F")
        self.lead = float(z.get("sj_lead", LEAD_START))
        if not LEAD_SAVE[0] <= self.lead <= LEAD_SAVE[1]:   # left over from a laggy run
            log.info("Soul Judgement: saved key lead %.0f ms looks wrong, starting at %.0f ms",
                     self.lead * 1000, LEAD_START * 1000)
            self.lead = LEAD_START
        self.gaps = deque(maxlen=40)   # recent time between frames
        self.prev_t = None
        self.lag_warned = False
        self.enabled = bool(z.get("soul_judgement", True))
        self.inp, self.now, self.sleep = inputs, clock, sleep
        d = _data()
        self.gem_x = float(d["gem_x"])
        self.box = [int(v) for v in d["blade_box"]]  # y0, y1, x0, x1
        self.hits = self.presses = self.events = 0
        self.debug_dir = None   # set by the fisher: where to save what it saw
        self.ended_at = -math.inf
        self._reset()

    def _reset(self):
        self.active = False
        self.samples = []       # (t, bar x)
        self.pressed_at = None
        self.press_v = 0.0
        self.press_x = 0.0
        self.done = False
        self.after = []         # bar x after the press
        self.last_seen = -math.inf
        self.crops = []         # (t, blade area) while it's up, saved for checking
        self.prompt_seen = False

    # --- the tells --------------------------------------------------------------
    def prompt(self, f):
        """Black key box with white diamond edges above and below it."""
        a = f[476:500, 640:730].astype(np.int16)
        mx, mn = a.max(2), a.min(2)
        dark = (mx[8:15, 22:72] < 60).mean()
        bright = ((mn[2:5, 30:60] > 200).mean() + (mn[19:22, 30:60] > 200).mean()) / 2
        return dark > 0.7 and bright > 0.5

    def blade(self, f):
        d = _data()
        y0, y1, x0, x1 = self.box
        a = f[y0:y1, x0:x1].astype(np.int16)
        g = a[d["b_yy"], d["b_xx"]]
        return float((np.abs(g - d["b_vals"]).max(1) <= 30).mean())

    def bar_x(self, f):
        """The sliding bar: columns that are dark where the blade is bright."""
        d = _data()
        y0, y1, x0, x1 = self.box
        a = f[y0:y1, x0:x1].astype(np.int16).max(2)
        dark = (a < 70) & d["b_bright"]
        prof = dark.sum(0).astype(np.float32)
        prof = np.convolve(prof, np.ones(5) / 5, "same")
        j = int(prof.argmax())
        return (x0 + j) if prof[j] >= 6 else None

    # --- per frame ----------------------------------------------------------------
    DEBUG_BOX = (340, 520, 480, 890)   # y0, y1, x0, x1: blade + prompt, saved per event

    def on_frame(self, t, f):
        if not self.enabled or f is None or f.shape[1] != REF_W or f.shape[0] != REF_H:
            return
        if self.prev_t is not None and t - self.prev_t < 1.0:
            self.gaps.append(t - self.prev_t)
        self.prev_t = t
        if self.active and len(self.crops) < 120:
            y0, y1, x0, x1 = self.DEBUG_BOX
            self.crops.append((t, f[y0:y1, x0:x1].copy()))
        if self.pressed_at is not None and not self.done:
            # Where did the bar stop? Frames right after the press still show it
            # moving (the key takes a moment to reach the game), and the blade
            # flashes or smokes after that, so just follow the bar for a bit.
            x = self.bar_x(f)
            # it keeps going the same way until the key arrives, never back
            ahead = (x - self.press_x) * np.sign(self.press_v) if x is not None else None
            if ahead is not None and -12 <= ahead <= 0.35 * abs(self.press_v):
                self.after.append(x)
            if t - self.pressed_at > 0.5 or self._stop_x() is not None:
                self._judge()
            return
        # The blade alone starts it (so the bar is followed from its first frames:
        # the F prompt comes 0.1-0.3 s later); no press until the prompt was seen too.
        seen = self.blade(f) >= _data()["blade_min"]
        if seen and not self.active and t - self.ended_at < 1.0:
            return   # the last one's fade-out flickering, not a new one
        if seen:
            if not self.active:
                self.active = True
                self.events += 1
                self.crops = []
                log.info("Soul Judgement!")
            self.last_seen = t
            if not self.prompt_seen and self.prompt(f):
                self.prompt_seen = True
        elif self.active and t - self.last_seen > 0.4:
            self._end()
            return
        if not self.active or self.pressed_at is not None:
            return
        # Read the bar from the blade's first frame (the F prompt can come 0.1-0.3 s
        # later). While the blade fades in, something dark sits still around x 800;
        # _fit ignores it, as it only accepts readings that slide at a bar's speed.
        x = self.bar_x(f)
        if x is not None:
            self.samples.append((t, x))
            self.samples = self.samples[-24:]
        self._maybe_press(t)

    def _end(self):
        if self.pressed_at is None:
            log.info("Soul Judgement passed without a press; bar readings: %s",
                     " ".join(f"{t - self.samples[0][0]:.2f}s:{x}" for t, x in self.samples)
                     if self.samples else "none")
        self._save_crops()
        self._reset()
        self.ended_at = self.now()

    def _save_crops(self):
        """What it saw, for checking afterwards (logs/run-*/soul-NN.npz)."""
        if not self.debug_dir or not self.crops:
            return
        crops, n = self.crops, self.events
        path = Path(self.debug_dir) / f"soul-{n:02d}.npz"

        def save():
            np.savez_compressed(path, t=np.array([c[0] for c in crops]),
                                frames=np.array([c[1] for c in crops]),
                                box=np.array(self.DEBUG_BOX))
        import threading
        threading.Thread(target=save, daemon=True).start()

    def _fit(self):
        """Speed and position (at the last reading) of the bar, from the last ~0.5 s.

        Frames arrive unevenly and a reading can be wrong (something dark that
        isn't the bar), so: try the line through each pair of readings that gives
        a believable speed, keep the one most readings agree with (within 8 px),
        then fit those readings properly. Wrong readings can't drag it off."""
        if len(self.samples) < 2:
            return None
        t_last = self.samples[-1][0]
        pts = [(t - t_last, x) for t, x in self.samples if t >= t_last - 0.5]
        ts = np.array([p[0] for p in pts])
        xs = np.array([p[1] for p in pts], dtype=float)
        best = None
        for a in range(len(pts)):
            for b in range(a + 1, len(pts)):
                dt = ts[b] - ts[a]
                if dt < 0.06:
                    continue
                v = (xs[b] - xs[a]) / dt
                if not 170 <= abs(v) <= 380:
                    continue
                inl = np.abs(xs - (xs[a] + v * (ts - ts[a]))) <= 8
                key = (int(inl.sum()), dt)
                if best is None or key > best[0]:
                    best = (key, inl)
        if best is None:
            return None
        inl = best[1]
        ti, xi = ts[inl], xs[inl]
        if len(ti) == 2:
            v = (xi[1] - xi[0]) / (ti[1] - ti[0])
            return v, float(xi[1] + v * (0 - ti[1])), 0.0
        if ti[-1] - ti[0] < 0.08:
            return None
        v, x0 = np.polyfit(ti, xi, 1)
        rms = float(np.sqrt(((xi - (v * ti + x0)) ** 2).mean()))
        # x0 is where the line is at the last reading's time (t = 0)
        return v, float(x0), rms

    def _maybe_press(self, t):
        if not self.prompt_seen:
            return
        fit = self._fit()
        if fit is None:
            return
        v, x_last, rms = fit
        # measured 218-290 px/s; anything far off is a misread
        if not 170 <= abs(v) <= 380 or rms > 7:
            return
        since = t - self.samples[-1][0]
        if since > 0.45:                           # too long without seeing it
            return
        # The bar can be hard to see right over the gem: go by its measured
        # speed from the last reading on (it slides at a steady speed).
        x_now = x_last + v * since
        to_gem = (self.gem_x - x_now) / v          # seconds until it reaches the gem
        if to_gem < -0.05:                         # already well past it
            return
        wait = to_gem - self.lead
        # press now (after a short sleep) if the next frame would likely come too late
        gaps = np.diff([s[0] for s in self.samples[-6:]])
        horizon = float(np.clip(1.5 * np.median(gaps), 0.045, 0.12)) if len(gaps) else 0.045
        if wait > horizon:
            return
        if wait > 0:
            self.sleep(wait)
        self.inp.tap(self.key)
        self.presses += 1
        if len(self.gaps) >= 20 and not self.lag_warned:
            fps = 1 / float(np.median(self.gaps))
            if fps < 15:
                self.lag_warned = True
                log.warning("Soul Judgement: only %.0f fps right now (normally ~20+): the "
                            "game or PC is lagging, so F lands late and the timing drifts", fps)
        self.pressed_at = self.now()
        self.press_v = v
        self.press_x = x_now + v * max(wait, 0)
        log.info("Soul Judgement: pressed %s with the bar %+.0f px from the gem "
                 "(%.0f px/s, key lead %.0f ms%s)", self.key, self.press_x - self.gem_x, v,
                 self.lead * 1000, f", last seen {since * 1000:.0f} ms ago" if since > 0.06 else "")

    def _stop_x(self):
        """First place the bar stood still (3 readings within 3 px) after the press."""
        a = self.after
        for i in range(len(a) - 2):
            if max(a[i:i + 3]) - min(a[i:i + 3]) <= 3:
                return float(np.median(a[i:i + 3]))
        return None

    def _judge(self):
        self.done = True
        stop = self._stop_x()
        if stop is None:
            # The hit effect (smoke, knife) often hides the bar right away. If it
            # was last seen closing in on the gem and never past it, it stopped there.
            past = [x for x in self.after
                    if (x - self.gem_x) * np.sign(self.press_v) > 12]
            near = self.after and abs(self.after[-1] - self.gem_x) <= 30
            if near and not past:
                self.hits += 1
                log.info("Soul Judgement: bar last seen %+.0f px from the gem, then hidden "
                         "(by the hit effect, most likely); key lead stays %.0f ms",
                         self.after[-1] - self.gem_x, self.lead * 1000)
            else:
                log.info("Soul Judgement: pressed, but didn't see where the bar stopped")
            return
        err = (stop - self.gem_x) * np.sign(self.press_v)   # + = late, - = early
        hit = abs(stop - self.gem_x) <= 12
        self.hits += hit
        old = self.lead
        # A stop within a few px of the gem is mostly frame-to-frame jitter, so
        # nudge gently then; correct harder when it actually missed.
        gain = 0.3 if hit else 0.7
        step = float(np.clip(gain * err / abs(self.press_v), -0.04, 0.04))
        self.lead = float(np.clip(self.lead + step, 0.0, 0.3))
        log.info("Soul Judgement: bar stopped %+.0f px from the gem (%s, %s); key lead "
                 "%.0f -> %.0f ms", stop - self.gem_x, "on the gem" if hit else "off",
                 "late" if err > 0 else "early", old * 1000, self.lead * 1000)
        # Keep it for next time, but only a normal value: when the game lags (seen
        # at 10-12 fps) F lands ~0.35 s late and the lead runs up to 300 ms, which
        # then makes a normal run press far too early. Healthy runs: 77-127 ms.
        if abs(self.lead - old) >= 0.005 and LEAD_SAVE[0] <= self.lead <= LEAD_SAVE[1]:
            try:
                from . import config
                config.save_values({"zanshin": {"sj_lead": round(self.lead, 3)}})
            except Exception as ex:  # noqa: BLE001
                log.debug("couldn't save the key lead: %s", ex)

    def summary(self):
        return f"{self.events} Soul Judgements, {self.presses} pressed, ~{self.hits} on the gem"
