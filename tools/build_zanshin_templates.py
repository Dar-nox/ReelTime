"""Build the Zanshin Zen (Black Fairy skin) templates from a ReelTime recording.

    python tools/build_zanshin_templates.py recordings/rec-20261215-211714

Writes reeltime/data/zanshin_zen.npz with:
  kunai_ref/kunai_body   the fish (a hanging kunai), its pixels and which of them
                         belong to the kunai, rows relative to the top of your bar
  blade_ref/blade_mask   the Soul Judgement blade (screen-fixed), its stable pixels
  gem_x                  the middle of the blade (the big black gem)

The frame lists below are from the first recording (4 reels, 4 Soul Judgements,
1366x738 window). For a new recording, pick frames the same way: kunai clearly
visible away from the 禅 glyph, and Soul Judgement frames after the zoom-in.
"""
import csv
import subprocess
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "reeltime" / "data" / "zanshin_zen.npz"
H, W = 738, 1366
BAR_TOP = 616                   # bar's top row once the reel UI has slid up
KUNAI_ROWS = (548, 676)         # rows of the kunai crop at that bar position
BLADE_BOX = (360, 470, 500, 870)  # y0, y1, x0, x1 of the Soul Judgement blade
SJ_STEADY = [range(304, 320), range(503, 520), range(717, 729), range(942, 954)]
GEM_X = 684.5                   # hits at 693 and 677, misses at 662 and 707 (from the frames)


def load_frames(rec: Path):
    raw = rec / "frames.rgb"
    if not raw.exists():
        subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(rec / "video.mkv"),
                        "-f", "rawvideo", "-pix_fmt", "rgb24", str(raw)], check=True)
    return np.memmap(raw, np.uint8, "r").reshape(-1, H, W, 3)


def kunai_candidates(fr):
    """Frames with the bar at rest height and the kunai clearly away from the glyph:
    found with a rough per-column search, then aligned to each other."""
    sys.path.insert(0, str(ROOT))
    from reeltime.zanshin import _bar_in_rows  # noqa: E402
    picks = []
    for i in range(len(fr)):
        f = np.asarray(fr[i])
        bar = _bar_in_rows(f, range(BAR_TOP + 8, BAR_TOP + 22, 4))
        if bar is None:
            continue
        l, r = bar
        rows = f[BAR_TOP + 3:BAR_TOP + 26, l + 4:r - 3].astype(np.int16).max(2)
        grey = ((rows > 8) & (rows < 200)).mean(0)
        c = (r - l) / 2 - 4
        xs = np.arange(len(grey))
        grey[np.abs(xs - c) <= 20] = 0
        k = np.convolve(grey, np.ones(7) / 7, "same")
        j = int(k.argmax())
        if k[j] > 0.7:
            picks.append((i, l + 4 + j))
    return picks


def main(rec):
    fr = load_frames(Path(rec))
    picks = kunai_candidates(fr)
    if len(picks) < 20:
        sys.exit(f"only {len(picks)} usable kunai frames; record more reeling")
    hw = 14
    y0, y1 = KUNAI_ROWS
    crops = np.array([np.asarray(fr[i, y0:y1, x - hw - 6:x + hw + 7]).astype(np.int16)
                      for i, x in picks])
    w = 2 * hw + 1
    ref = np.median(crops[:, :, 6:6 + w], 0)
    for _ in range(4):  # align every crop to the median, then re-take the median
        al = []
        for cr in crops:
            errs = [np.abs(cr[:, 6 + d:6 + d + w] - ref).mean() for d in range(-6, 7)]
            d = int(np.argmin(errs)) - 6
            al.append(cr[:, 6 + d:6 + d + w])
        al = np.array(al)
        ref = np.median(al, 0)
    stable = np.median(np.abs(al - ref), 0).max(2) < 12
    ys = np.arange(y0, y1)[:, None]
    body = stable & (ref.max(2) > 8) & (ys < 652)        # not the pure-black bar
    body |= stable & (ys >= 556) & (ys < 612)              # the ring above the bar
    cols = np.where(body)[1]
    kunai_cx = float(np.median(cols))                      # its middle, in crop columns

    by0, by1, bx0, bx1 = BLADE_BOX
    st = np.array([np.asarray(fr[i, by0:by1, bx0:bx1]) for rng in SJ_STEADY for i in rng]
                  ).astype(np.int16)
    blade = np.median(st, 0)
    blade_mask = (np.abs(st - blade).max(3) <= 25).mean(0) >= 0.85

    OUT.parent.mkdir(exist_ok=True)
    np.savez_compressed(
        OUT, size=np.array([W, H]),
        kunai_ref=ref.astype(np.uint8), kunai_body=body,
        kunai_dy=np.array(y0 - BAR_TOP), kunai_cx=np.array(kunai_cx),
        blade_ref=blade.astype(np.uint8), blade_mask=blade_mask,
        blade_box=np.array(BLADE_BOX), gem_x=np.array(GEM_X))
    print(f"kunai: {len(picks)} frames, {body.sum()} pixels; blade: {blade_mask.sum()} pixels")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else ROOT / "recordings" / "rec-20261215-211714")
