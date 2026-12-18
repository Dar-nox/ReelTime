"""Reel minigame simulator for tuning auto-reel without playing.

Draws a Fisch-style reel bar onto one of your real screenshots every frame,
runs the real reel loop (vision + controller) against it on a fake clock, and
reports how much of the time the fish stayed inside your bar.

The bar physics are a guess (hold = accelerate right, release = accelerate
left, walls stop it), so results are for comparing settings, not promises.

    python tools/reel_sim.py            # default settings over many conditions
    python tools/reel_sim.py --grid     # also try other brake_margin/fish_lead values
"""
import argparse
import bisect
import glob
import itertools
import logging
import multiprocessing
import random
import sys
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from reeltime import config  # noqa: E402
from reeltime.fishing import Fisher  # noqa: E402

TRACK = (406, 959)  # the walls the bar stops at
BAND = (619, 642)
FPS = 60


class Sim:
    def __init__(self, base, accel, vmax, fish_speed, latency, bar_w=259, seed=0, length=12.0):
        self.buf = [base.copy(), base.copy()]
        self.k = 0
        self.t = 0.0
        self.accel, self.vmax = accel, vmax
        self.fish_speed, self.latency = fish_speed, latency
        self.bar_w = bar_w
        self.rng = random.Random(seed)
        self.x = (TRACK[0] + TRACK[1]) / 2 - bar_w / 2   # bar left edge
        self.v = 0.0
        self.fish = (TRACK[0] + TRACK[1]) / 2
        self.target = self.fish
        self.hold = False
        self.length = length
        self.times, self.history = [], []  # (bar_x, fish) at each time
        self.pending = []  # (when, hold) inputs on their way to the game

    # --- the game -----------------------------------------------------------
    def step(self, dt):
        while self.pending and self.pending[0][0] <= self.t:
            self.hold = self.pending.pop(0)[1]
        a = self.accel if self.hold else -self.accel
        self.v = max(-self.vmax, min(self.vmax, self.v + a * dt))
        self.x += self.v * dt
        lo, hi = TRACK[0], TRACK[1] - self.bar_w
        if self.x < lo:
            self.x, self.v = lo, 0.0
        if self.x > hi:
            self.x, self.v = hi, 0.0
        if abs(self.target - self.fish) < 3 or self.rng.random() < dt * 0.8:
            self.target = self.rng.uniform(TRACK[0] + 5, TRACK[1] - 5)
        d = self.target - self.fish
        self.fish += max(-self.fish_speed * dt, min(self.fish_speed * dt, d))
        self.t += dt
        self.times.append(self.t)
        self.history.append((self.x, self.fish))

    def advance(self, until):
        while self.t < until:
            self.step(min(1 / 300, until - self.t))

    def state_at(self, t):
        i = bisect.bisect_right(self.times, t) - 1
        return self.history[max(i, 0)] if self.history else (self.x, self.fish)

    # --- what the macro sees ---------------------------------------------
    def grab(self, timeout=0):
        self.advance(self.t + 1 / FPS)
        self.k ^= 1
        f = self.buf[self.k]
        y0, y1 = BAND
        f[y0:y1, TRACK[0]:TRACK[1] + 1] = (36, 42, 40)
        f[y0 + 6:y1 - 6, TRACK[0] - 14:TRACK[0] - 11] = (101, 87, 77)  # end markers
        f[y0 + 6:y1 - 6, TRACK[1] + 12:TRACK[1] + 15] = (101, 87, 77)
        if self.t < self.length:
            x, fish = self.state_at(self.t - self.latency)
            xi = int(x)
            inside = xi <= fish <= xi + self.bar_w
            f[y0:y1, xi:xi + self.bar_w] = (241, 241, 241) if inside else (84, 52, 46)
            f[y0:y1, xi + self.bar_w - 30:xi + self.bar_w - 12] = (130, 130, 130)  # arrow icon
            fx = int(fish)
            f[y0:y1, fx - 4:fx + 5] = (67, 75, 91)
        else:
            f[y0 - 5:y1 + 5, TRACK[0] - 20:TRACK[1] + 20] = (110, 130, 125)  # reel bar gone
        return f

    def now(self):
        return self.t

    def sleep(self, s):
        self.advance(self.t + max(s, 0.0005))


class Mouse:
    def __init__(self, sim, delay):
        self.sim, self.delay, self.pending = sim, delay, []

    def mouse_down(self, b="left"):
        self._at(True)

    def mouse_up(self, b="left"):
        self._at(False)

    def _at(self, value):
        self.sim.pending.append((self.sim.t + self.delay, value))  # reaches the game later

    def release_all(self):
        pass


def score(sim):
    """(share of time the fish is inside the bar, mean distance fish↔bar middle
    as a share of the bar width)."""
    pts = [h for t, h in zip(sim.times, sim.history) if 0.5 < t < sim.length]
    inside = float(np.mean([x <= f <= x + sim.bar_w for x, f in pts]))
    off = float(np.mean([abs(f - (x + sim.bar_w / 2)) / sim.bar_w for x, f in pts]))
    return inside, off


def run_one(base, cfg, **phys):
    delay = phys.pop("input_delay", 0.03)
    sim = Sim(base, **phys)
    fi = Fisher(cfg, sim, Mouse(sim, delay), clock=sim.now, sleep=sim.sleep)
    fi.reel()
    return score(sim)


CONDITIONS = list(itertools.product(
    (400, 600, 900),         # bar acceleration px/s² (live fit: ~600 both ways)
    (250, 400),              # bar top speed px/s
    (60, 150, 300),          # fish speed px/s (live: ~50 cruising, faster darts)
    (0.07, 0.11),            # capture delay s (+0.03 s input delay: 0.10-0.14 total, live ~0.12-0.14)
    (100, 259, 400),         # bar width px (rods differ; yours is ~259)
))


_BASE = None


def _init():
    global _BASE
    logging.basicConfig(level=logging.WARNING)
    snaps = sorted(glob.glob(str(ROOT / "snaps" / "*.png")))
    _BASE = np.asarray(Image.open(snaps[8]).convert("RGB")).copy()


def _job(args):
    cfg, (accel, vmax, fspeed, lat, width), seed = args
    inside, off = run_one(_BASE, cfg, accel=accel, vmax=vmax, fish_speed=fspeed,
                          latency=lat, bar_w=width, seed=seed)
    return width, inside, off


def evaluate(pool, cfg, label, seeds=(1,)):
    jobs = [(cfg, cond, seed) for cond in CONDITIONS for seed in seeds]
    rows = np.array(pool.map(_job, jobs, chunksize=4))
    parts = []
    for width in sorted(set(rows[:, 0])):
        sel = rows[rows[:, 0] == width]
        parts.append(f"{int(width)}px bar: in {sel[:, 1].mean()*100:4.1f}% "
                     f"(worst {sel[:, 1].min()*100:4.1f}%), off-middle {sel[:, 2].mean()*100:4.1f}%")
    print(f"{label:30s} | " + " | ".join(parts), flush=True)
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--grid", action="store_true")
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()
    cfg = config.load()
    cfg["reel"]["mode"] = "auto"
    print(f"{len(CONDITIONS)} simulated reels per setting:", flush=True)
    with multiprocessing.Pool(args.workers, initializer=_init) as pool:
        evaluate(pool, cfg, f"current (brake {cfg['reel'].get('brake_margin')}, "
                            f"lead {cfg['reel'].get('fish_lead')})")
        if args.grid:
            for brake, lead in itertools.product((1.0, 0.9, 0.75), (0.0, 0.5, 1.0)):
                cfg["reel"]["brake_margin"], cfg["reel"]["fish_lead"] = brake, lead
                evaluate(pool, dict(cfg, reel=dict(cfg["reel"])), f"brake {brake}, lead {lead}")


if __name__ == "__main__":
    main()
