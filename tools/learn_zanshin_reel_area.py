"""Learn what the Zanshin Zen reel area looks like (the track, katanas and
yin-yang around your bar), so a reel is never treated as over while it's on
screen, even when a fish's ability hides or changes your bar.

The reel area slides up at the start of a reel, so every screenshot is lined up
on your bar's top row first. Keeps the pixels that look the same in (nearly)
every reel screenshot of the given runs (over many backgrounds), and stores them
as area_ref / area_mask / area_box in reeltime/data/zanshin_zen.npz. area_box is
(rows above the bar's top, rows below it, x0, x1).

    python tools/learn_zanshin_reel_area.py logs/run-A logs/run-B ...
"""
import glob
import sys
from pathlib import Path

import numpy as np
from PIL import Image

DATA = Path(__file__).resolve().parent.parent / "reeltime" / "data" / "zanshin_zen.npz"
BOX = (80, 60, 380, 990)    # rows above / below the bar's top, x0, x1 (1366x738)


def crops(files):
    sys.path.insert(0, str(DATA.parent.parent.parent))
    from reeltime.zanshin import find_bar
    up, down, x0, x1 = BOX
    for fn in files:
        im = Image.open(fn).convert("RGB")
        if im.size != (1366, 738):
            continue
        f = np.asarray(im)
        bar = find_bar(f)
        if bar is None or bar[0] - up < 0 or bar[0] + down > f.shape[0]:
            continue
        yield f[bar[0] - up:bar[0] + down, x0:x1]


def main(dirs):
    files = [f for d in dirs for f in sorted(glob.glob(f"{d}/*-reeling.png"))]
    F = np.array(list(crops(files))).astype(np.int16)
    print(f"{len(F)} reel screenshots")
    med = np.median(F, 0)
    close = (np.abs(F - med[None]).max(3) <= 20).mean(0)
    mask = close >= 0.97
    print(f"stable pixels: {mask.sum()} of {mask.size}")
    z = dict(np.load(DATA))
    z["area_ref"], z["area_mask"], z["area_box"] = med.astype(np.uint8), mask, np.array(BOX)
    np.savez_compressed(DATA, **z)
    print("saved", DATA)


if __name__ == "__main__":
    main(sys.argv[1:])
