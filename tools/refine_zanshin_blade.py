"""Re-learn the Soul Judgement blade check from live runs.

The blade's edges are see-through, so they take on whatever is behind them
(sky, water, lighting), and a template from one recording matched live frames
at only ~0.75-0.85. This keeps only the blade pixels that look the same in
(nearly) every saved Soul Judgement, over many backgrounds, and stores them as
blade_live_ref / blade_live_mask in reeltime/data/zanshin_zen.npz.

    python tools/refine_zanshin_blade.py logs/run-A logs/run-B ...

Uses the logs/run-*/soul-NN.npz files a Zanshin run saves.
"""
import glob
import sys
from pathlib import Path

import numpy as np

DATA = Path(__file__).resolve().parent.parent / "reeltime" / "data" / "zanshin_zen.npz"


def main(dirs):
    z0 = dict(np.load(DATA))
    by0, by1, bx0, bx1 = (int(v) for v in z0["blade_box"])
    old = z0["blade_mask"].astype(bool)
    crops = []
    for d in dirs:
        for fn in sorted(glob.glob(f"{d}/soul-*.npz")):
            z = np.load(fn)
            y0, y1, x0, x1 = (int(v) for v in z["box"])
            # first frames of each: the blade is fully shown, before any hit effect
            for c in z["frames"][:15]:
                crops.append(c[by0 - y0:by1 - y0, bx0 - x0:bx1 - x0])
    F = np.array(crops).astype(np.int16)
    print(f"{len(F)} frames from {len(dirs)} runs")
    med = np.median(F, 0)
    close = (np.abs(F - med[None]).max(3) <= 20).mean(0)    # how often each pixel is ~itself
    mask = old & (close >= 0.97)
    print(f"stable blade pixels: {mask.sum()} of {old.sum()}")
    z0["blade_live_ref"] = med.astype(np.uint8)
    z0["blade_live_mask"] = mask
    np.savez_compressed(DATA, **z0)
    print("saved", DATA)


if __name__ == "__main__":
    main(sys.argv[1:])
