"""Background-swap test for the reel reader.

Takes your real reel screenshots, replaces everything behind the reel UI with
other kinds of places (cave, magma, crystal cove, snow, ...) and re-tints the
see-through track the way the game does (about 26% of what's behind it). Then
checks the reader still finds the bar, the fish and the walls.

    python tools/bg_test.py
"""
import glob
import sys
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from reeltime import vision  # noqa: E402

BOX = (560, 720, 370, 1000)   # y0, y1, x0, x1 around the reel UI (1366x738 shots)
TRACK_ALPHA = 0.26
REGION = [0.20, 0.75, 0.80, 0.98]


def texture(h, w, base, spots=None, noise=10, seed=0, stripes=None):
    rng = np.random.default_rng(seed)
    img = np.empty((h, w, 3), float)
    img[:] = base
    if stripes:
        xx = (np.arange(w)[None, :] + np.arange(h)[:, None] * 0.6) // 45
        for i, col in enumerate(stripes):
            img[(xx % len(stripes)) == i] = col
    if spots:
        col, n, r = spots
        yy, xx = np.mgrid[0:h, 0:w]
        for _ in range(n):
            cy, cx = rng.integers(0, h), rng.integers(0, w)
            img[(yy - cy) ** 2 + (xx - cx) ** 2 < r * r] = col
    img += rng.normal(0, noise, img.shape)
    return np.clip(img, 0, 255)


PLACES = {
    "dark cave":      dict(base=(14, 14, 20), spots=((40, 35, 30), 40, 25), noise=5),
    "pitch black":    dict(base=(3, 3, 5), noise=2),
    "magma lake":     dict(base=(235, 95, 20), spots=((255, 210, 70), 60, 18)),
    "dark magma":     dict(base=(120, 30, 10), spots=((250, 120, 20), 50, 15)),
    "crystal cove":   dict(base=(200, 80, 210), stripes=[(210, 70, 200), (60, 210, 230), (130, 60, 210), (240, 240, 120)]),
    "snowy mountain": dict(base=(236, 242, 250), spots=((200, 215, 235), 40, 30), noise=6),
    "deep ocean":     dict(base=(15, 45, 95), noise=8),
    "fish-blue water": dict(base=(68, 78, 96), noise=6),   # close to the fish line's colour
    "swamp":          dict(base=(70, 80, 40), spots=((40, 50, 25), 50, 20)),
    "sunset":         dict(base=(220, 130, 90), noise=12),
    "camera mode teal": dict(base=(80, 140, 112), noise=10),
}


def ui_masks(a):
    a = a.astype(int)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    mx, mn = a.max(axis=2), a.min(axis=2)
    light = (mn > 170) & ((mx - mn) < 25)
    tinted = (r - b > 12) & (r > g) & (r < 150) & (g < 120)
    fish = vision._fish_color(r, g, b)
    icon = ((mx - mn) < 8) & (mn > 100) & (mx < 165)
    dark = (mx < 75)
    solid = light | tinted | fish | icon
    return solid, dark & ~solid


def swap(a, place, seed):
    h, w = a.shape[:2]
    bg = texture(h, w, seed=seed, **PLACES[place])
    out = bg.copy()
    y0, y1, x0, x1 = BOX
    sub = a[y0:y1, x0:x1]
    solid, track = ui_masks(sub)
    o = out[y0:y1, x0:x1]
    o[track] = bg[y0:y1, x0:x1][track] * TRACK_ALPHA + 4
    o[solid] = sub[solid]
    return np.clip(out, 0, 255).astype(np.uint8)


def main():
    snaps = sorted(glob.glob(str(ROOT / "snaps" / "*.png")))
    frames = [8, 10, 12, 14, 16, 27, 29]   # middle, bar right+tinted, left wall, ...
    truth = {}
    for i in frames:
        a = np.asarray(Image.open(snaps[i]).convert("RGB"))
        truth[i] = (a, vision.find_reel_bar(a, REGION))
    total = bad = 0
    for place in PLACES:
        fails = []
        for i in frames:
            a, t = truth[i]
            img = swap(a, place, seed=i)
            st = vision.find_reel_bar(img, REGION)
            total += 1
            problem = None
            if st is None:
                problem = "not found"
            else:
                if max(abs(st["bar"][0] - t["bar"][0]), abs(st["bar"][1] - t["bar"][1])) > 4:
                    problem = f"bar {tuple(map(int, st['bar']))} vs {tuple(map(int, t['bar']))}"
                elif (st["fish_x"] is None) != (t["fish_x"] is None) or (
                        st["fish_x"] is not None and abs(st["fish_x"] - t["fish_x"]) > 4):
                    problem = f"fish {st['fish_x']} vs {t['fish_x']}"
                elif max(abs(st["inner"][0] - 406), abs(st["inner"][1] - 959)) > 4:
                    problem = f"walls {tuple(map(int, st['inner']))}"
                else:
                    fast = vision.read_reel_row(img, st["y"], st["track"])
                    if fast is None or fast["bar"] != st["bar"]:
                        problem = "fast reader disagrees"
            if problem:
                bad += 1
                fails.append(f"frame {i}: {problem}")
        print(f"{place:18s} {'ok' if not fails else '; '.join(fails)}")
    print(f"\n{total - bad}/{total} correct")
    return bad


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
