"""The fishing loop, following how Fisch actually plays (see FISCH_LOOP.md):

    cast ──► wait for bite ──► SHAKE buttons? ──► shake ──► reel ──► cast again
                          └──► reel bar right away (100% lure speed) ──┘

Every detector is optional: until its color is calibrated in config.toml,
that stage falls back to timing so the loop still runs.
"""
import bisect
import logging
import threading
import time
from collections import deque

import numpy as np

from . import presets, vision

log = logging.getLogger(__name__)


class Detector:
    """Reads game state from frames (calibrated on your screenshots, see vision.py)."""

    def __init__(self, cfg: dict):
        self.cast = cfg["cast"]
        self.shake = cfg["shake"]
        self.reel = cfg["reel"]
        self._bar_box = None  # last place the cast bar was seen (x, top, bottom)

    @property
    def cast_calibrated(self) -> bool:
        return bool(self.cast.get("detect_bar", True))

    @property
    def shake_calibrated(self) -> bool:
        return bool(self.shake.get("detect", True))

    @property
    def reel_calibrated(self) -> bool:
        return bool(self.reel.get("detect", True))

    def cast_fill(self, frame) -> float | None:
        """How high the white part of the cast bar is, 0.0–1.0 (None if no bar).

        Looks near where the bar was last seen first (fast), then the whole
        search area around the avatar.
        """
        if not self.cast_calibrated or frame is None:
            return None
        h, w = frame.shape[:2]
        hit = None
        if self._bar_box is not None:
            x, top, bottom = self._bar_box
            pad_y = (bottom - top) // 2 + 10
            near = [(x - 40) / w, (top - pad_y) / h, (x + 40) / w, (bottom + pad_y) / h]
            hit = vision.find_cast_bar(frame, [min(max(v, 0.0), 1.0) for v in near])
        if hit is None:
            hit = vision.find_cast_bar(frame, self.cast["search_region"])
        if hit is None:
            return None
        fill, self._bar_box = hit
        return fill

    def shake_buttons(self, frame):
        """Frame points of SHAKE buttons; [] if none or detection is off."""
        if not self.shake_calibrated or frame is None:
            return []
        return vision.find_shake_buttons(frame, self.shake["region"])

    def reel_state(self, frame):
        """Reel bar details (track, your bar, fish, tinted) or None."""
        if not self.reel_calibrated or frame is None:
            return None
        return vision.find_reel_bar(frame, self.reel["region"], start=True)

    def reel_track(self, frame, prev, allow_full=True):
        """Like reel_state, but re-reads just the known row when we have one (fast).

        The full search (~50 ms) only runs when `allow_full` is set.
        """
        if not self.reel_calibrated or frame is None:
            return None
        if prev is not None:
            width = prev["bar"][1] - prev["bar"][0] + 1
            hit = vision.read_reel_row(frame, prev["y"], prev["inner"], width)
            if hit is not None:
                return hit
        if not allow_full:
            return None
        if prev is not None:  # look near where it was (it may have slid a bit)
            hit = vision.find_reel_bar(frame, self.reel["region"], near=prev)
            if hit is not None:
                return hit
        # Not locked on yet, or it slid further (it slides up as it appears):
        # only the freshly-appeared look counts.
        return vision.find_reel_bar(frame, self.reel["region"], start=True)

    def reel_area(self, frame, prev) -> bool:
        """Is the reel minigame still on screen (whatever your bar looks like)?
        While it is, a reel is never over: a fish ability can hide or change your
        bar (chains, ...), and casting again mid-reel would lose the fish."""
        if prev is None or frame is None:
            return False
        return vision.reel_area_score(frame, prev["y"], prev["inner"]) >= 0.25

    def reel_fish(self, frame, prev):
        """Where the fish is while your bar can't be read, or None."""
        if prev is None or frame is None:
            return None
        return vision.fish_line_x(frame, prev["y"], prev["inner"])

    def reel_visible(self, frame) -> bool | None:
        """True/False; None while reel detection is off."""
        if not self.reel_calibrated:
            return None
        return self.reel_state(frame) is not None


class ReelController:
    """Decides, frame by frame, whether to hold the mouse so the MIDDLE of your bar
    sits on the fish.

    Your bar: holding speeds it up to the right, letting go speeds it up to the
    left, both at about the same rate (~600 px/s² measured live), and it stops
    at the walls. Everything you do shows up on screen only after a delay
    (~0.12 s: game, screen capture, processing). So the controller:

    1. keeps an estimate of the bar's position and speed (smoothing the noisy
       readings with that model),
    2. replays the clicks it already sent that haven't shown up yet, to know
       where the bar will be when its next click takes effect,
    3. picks hold/let-go so the bar can brake to a stop right on the fish (or
       match its speed while it moves), the fastest way to get there without
       overshooting. Near the fish this flips every frame, which keeps the bar
       hovering instead of swaying.
    4. optionally (reel.learn) re-measures the acceleration and delay while reeling.

    Bar size doesn't matter: everything is measured from the bar each frame.
    """

    STEP = 0.004  # model time step (s)

    def __init__(self, r: dict, learned=None):
        self.A = float(r.get("accel", 600.0))      # px/s², hold or let go
        self.D = float(r.get("delay", 0.12))       # s, click -> visible on screen
        if learned:
            self.A, self.D = learned
        self.vmax = float(r.get("max_speed", 450.0))
        self.brake = float(r.get("brake_margin", 0.9))
        self.lead = float(r.get("fish_lead", 0.5))   # how far to trust the fish's speed
        self.learn = bool(r.get("learn", False))
        self.alpha, self.beta = 0.5, 0.17            # position/speed smoothing
        self.cmd_t, self.cmd_u = [-1e9], [False]     # clicks: when sent, hold or not
        self.meas = deque(maxlen=600)                # (t, bar middle) readings
        self.fish_hist = deque(maxlen=30)
        self.walls = deque(maxlen=31)
        self.x = self.v = self.t = None
        self.fish = None
        self.hold = False
        self.next_adapt = None
        self._adapting = None
        self.bounds = (0.0, 1e9)

    # --- model ---------------------------------------------------------------
    def _u_at(self, t_sent):
        """Was the mouse held at time t_sent?"""
        i = bisect.bisect_right(self.cmd_t, t_sent) - 1
        return self.cmd_u[max(i, 0)]

    def _sim(self, x, v, t0, t1, A=None, D=None):
        """Where the bar's middle will be (and how fast) at t1, given the clicks sent."""
        A = self.A if A is None else A
        D = self.D if D is None else D
        lo, hi = self.bounds
        t = t0
        while t < t1 - 1e-9:
            dt = min(self.STEP, t1 - t)
            v += (A if self._u_at(t - D) else -A) * dt
            v = max(-self.vmax, min(self.vmax, v))
            x += v * dt
            if x <= lo:
                x, v = lo, max(v, 0.0)
            elif x >= hi:
                x, v = hi, min(v, 0.0)
            t += dt
        return x, v

    @staticmethod
    def _slope(pts):
        if len(pts) < 2:
            return 0.0
        ts = [p[0] for p in pts]
        vs = [p[1] for p in pts]
        mt, mv = sum(ts) / len(ts), sum(vs) / len(vs)
        den = sum((t - mt) ** 2 for t in ts)
        if den < 1e-6:
            return 0.0
        return sum((t - mt) * (v - mv) for t, v in zip(ts, vs)) / den

    def _adapt(self, t):
        """Re-fit acceleration and delay to the last few seconds of readings.

        A generator: tries one candidate per frame so no frame is held up.
        """
        pts = [(tt, xx) for tt, xx in self.meas if tt >= t - 3.0]
        if len(pts) < 40 or pts[-1][0] - pts[0][0] < 1.5 or len(self.cmd_t) < 6:
            return
        ts = np.array([p[0] for p in pts])
        xs = np.array([p[1] for p in pts])
        lo, hi = self.bounds
        H, step = 0.3, 0.01
        n = int(H / step)
        starts = [k for k in range(3, len(ts) - 3)
                  if ts[k] - ts[0] > 0.1 and ts[k] + H < ts[-1]
                  and lo + 2 < xs[k] < hi - 2]
        if len(starts) < 8:
            return
        st = np.array(starts[:: max(1, len(starts) // 24)])
        x0 = xs[st]
        v0 = (xs[st + 3] - xs[st - 3]) / (ts[st + 3] - ts[st - 3])
        truth = np.interp(ts[st] + H, ts, xs)
        cmd_t = np.array(self.cmd_t)
        cmd_u = np.array(self.cmd_u, bool)
        steps = np.arange(n) * step
        vmax = self.vmax

        def err(A, D):
            when = ts[st][:, None] + steps[None, :] - D
            acc = np.where(cmd_u[np.maximum(np.searchsorted(cmd_t, when, side="right") - 1, 0)], A, -A)
            x, v = x0.copy(), v0.copy()
            for k in range(n):
                v = np.minimum(np.maximum(v + acc[:, k] * step, -vmax), vmax)
                x = x + v * step
                v = np.where(x <= lo, np.maximum(v, 0), np.where(x >= hi, np.minimum(v, 0), v))
                x = np.minimum(np.maximum(x, lo), hi)
            return float(np.median(np.abs(x - truth)))

        A0, D0 = self.A, self.D
        yield
        best = (err(A0, D0), A0, D0)
        for fa in (0.8, 1.0, 1.25):
            for dd in (-0.02, 0.0, 0.02):
                A = min(4000.0, max(100.0, A0 * fa))
                D = min(0.3, max(0.02, D0 + dd))
                if (A, D) != (A0, D0):
                    yield
                    e = err(A, D)
                    if e < best[0] * 0.95:
                        best = (e, A, D)
        self.A, self.D = best[1], best[2]

    def _wall_positions(self, st):
        self.walls.append(st.get("inner", st["track"]))
        lefts = sorted(w[0] for w in self.walls)
        rights = sorted(w[1] for w in self.walls)
        return lefts[len(lefts) // 2], rights[len(rights) // 2]

    # --- decide ----------------------------------------------------------------
    def coast(self, t: float) -> bool:
        """No reading this frame (effects drawn over the bar): keep steering on the
        model alone, toward where the fish was last seen, instead of leaving the
        mouse as it was (that let the bar drift away for a moment)."""
        if self.x is None or self.fish is None or self.bounds is None:
            return self.hold
        lo, hi = self.bounds
        width = getattr(self, "_width", 0.0)
        edge = 0.04 * width
        if self.fish >= hi - edge:
            return self._send(t, True)
        if self.fish <= lo + edge:
            return self._send(t, False)
        x, v = self._sim(self.x, self.v, self.t, t + self.D)
        e = x - min(max(self.fish, lo), hi)
        a = self.A * self.brake
        return self._send(t, e + v * abs(v) / (2 * a) < 0)

    def update(self, t: float, st: dict) -> bool:
        b0, b1 = st["bar"]
        center, width = (b0 + b1) / 2, max(b1 - b0, 1)
        wall_l, wall_r = self._wall_positions(st)
        lo, hi = wall_l + width / 2, wall_r - width / 2   # where the middle can go
        self.bounds = (lo, hi)
        self._width = width
        self.meas.append((t, center))

        # 1. smooth the reading with the model
        if self.x is None:
            self.x, self.v, self.t = center, 0.0, t
            self.next_adapt = t + 1.5
        else:
            xp, vp = self._sim(self.x, self.v, self.t, t)
            r = center - xp
            dt = max(t - self.t, 1e-3)
            self.x, self.v, self.t = xp + self.alpha * r, vp + self.beta * r / dt, t
        if self.learn:
            if self._adapting is None and t >= self.next_adapt:
                self._adapting = self._adapt(t)
            if self._adapting is not None:
                try:
                    next(self._adapting)
                except StopIteration:
                    self._adapting = None
                    self.next_adapt = t + 0.5

        fish = st["fish_x"] if st["fish_x"] is not None else self.fish
        if fish is None:
            return self._send(t, self.hold)
        self.fish = fish
        self.fish_hist.append((t, fish))
        vfish = self._slope([p for p in self.fish_hist if p[0] >= t - 0.15]) * self.lead

        # the middle can't get to the fish: push against that wall
        edge = 0.04 * width
        if fish >= hi - edge:
            return self._send(t, True)
        if fish <= lo + edge:
            return self._send(t, False)

        # 2. where the bar will be when a click sent now takes effect
        x, v = self._sim(self.x, self.v, t, t + self.D)
        target = fish + vfish * self.D
        if target <= lo or target >= hi:
            target, vfish = min(max(target, lo), hi), 0.0
        # 3. brake so it stops (relative to the fish) right on it
        e, ve = x - target, v - vfish
        a = self.A * self.brake
        return self._send(t, e + ve * abs(ve) / (2 * a) < 0)

    def _send(self, t, hold):
        if hold != self.hold:
            self.cmd_t.append(t)
            self.cmd_u.append(hold)
            if len(self.cmd_t) > 400:  # keep ~the last few seconds
                del self.cmd_t[:100], self.cmd_u[:100]
        self.hold = hold
        return hold

    @property
    def learned(self):
        return (self.A, self.D)


class Fisher:
    def __init__(self, cfg: dict, capture, inputs, on_event=None,
                 clock=time.monotonic, sleep=time.sleep):
        self.preset = presets.active(cfg)
        cfg = self.preset.configure(cfg)
        self.cfg = cfg
        self.cap = capture
        self.inp = inputs
        self.det = self.preset.make_detector(cfg)
        self.now = clock
        self.sleep = sleep
        self.reels = 0
        self.cycles = 0
        self.trace_dir = None  # set by the run command: per-reel CSV traces go here
        self.reel_model = None  # (accel, delay) learned while reeling, kept between reels
        # preset extras that watch every reel frame (Soul Judgement), kept between reels
        self.reel_helper = self.preset.make_reel_helper(cfg, inputs, clock, sleep)
        self.emit = on_event or (lambda **_: None)

    # --- cast --------------------------------------------------------------
    def cast(self):
        c = self.cfg["cast"]
        self.emit(phase="casting")
        self.inp.mouse_down()
        try:
            if self.det.cast_calibrated:
                self._hold_until_top(c)
            else:
                log.info("casting (fixed %.2fs hold; bar detection is off)",
                         c["hold_seconds"])
                self.sleep(c["hold_seconds"])
        finally:
            self.inp.mouse_up()
        self.sleep(c.get("settle_seconds", 0.3))

    def _hold_until_top(self, c):
        """The bar bounces up and down: let go while it's rising into the top zone."""
        max_hold = c.get("max_hold", 6.0)
        started = self.now()
        deadline = started + max_hold
        prev = None
        seen = False
        while self.now() < deadline:
            fill = self.det.cast_fill(self.cap.grab())
            if fill is None and not seen and self.now() - started >= c["hold_seconds"]:
                log.warning("casting: couldn't find the power bar, let go after the "
                            "fixed %.2fs instead", c["hold_seconds"])
                return
            if fill is not None:
                seen = True
                if fill >= c["release_at"] and (prev is None or fill >= prev):
                    log.info("casting: released at %.0f%%", fill * 100)
                    return
                prev = fill
            self.sleep(0.004)
        log.warning("casting: the bar never reached %.0f%%, let go after %.1fs",
                    c["release_at"] * 100, max_hold)

    # --- bite --------------------------------------------------------------
    def wait_for_bite(self) -> str | None:
        """'shake', 'reel' (no shake at 100% lure speed), or None if nothing bit."""
        self.emit(phase="waiting_bite")
        s = self.cfg["shake"]
        if not self.det.reel_calibrated:
            # Can't see the reel bar yet, so we can't tell shake from reel: shake blindly.
            return "shake"
        if not self.det.shake_calibrated:
            # We see the reel bar but not SHAKE buttons: go press confirm while
            # watching for the reel bar (presses are harmless if no SHAKE is up).
            return "shake"
        timeout = self.cfg["bite"]["timeout"]
        log.info("waiting for a bite (up to %.0fs)", timeout)
        deadline = self.now() + timeout
        while self.now() < deadline:
            frame = self.cap.grab()
            if self.det.reel_visible(frame):
                log.info("bite! straight to the reel (no shake)")
                return "reel"
            if self.det.shake_buttons(frame):
                log.info("bite! SHAKE showed up")
                return "shake"
            self.sleep(0.02)
        return None

    # --- shake -------------------------------------------------------------
    def shake(self) -> bool:
        """Shake until the reel bar shows up. False if we gave up."""
        s = self.cfg["shake"]
        self.emit(phase="shaking")
        log.info("shaking (pressing %s)", s["confirm_key"])
        return self._shake_navigation(s)

    def _shake_timeout(self, s) -> float:
        # When we couldn't see the bite, the bite wait happens in here too.
        if self.det.shake_calibrated and self.det.reel_calibrated:
            return s["timeout"]
        return s["timeout"] + self.cfg["bite"]["timeout"]

    def _shake_navigation(self, s) -> bool:
        toggle = s.get("nav_toggle_key") or ""
        timeout = self._shake_timeout(s)
        deadline = self.now() + timeout
        # Once a SHAKE has shown up, Fisch's navigation highlight sits on the
        # SHAKE buttons, so ENTER can only press a SHAKE: just keep pressing until
        # the reel minigame appears. (Looking for the buttons each frame cost
        # ~100 ms and halved the press rate; text drawn over a button could also
        # hide it and stall the shake.)
        started = self.now()
        presses = 0
        if toggle:
            self.inp.tap(toggle)
        next_press = started
        try:
            while self.now() < deadline:
                if self.det.reel_visible(self.cap.grab()):
                    took = self.now() - started
                    log.info("reel bar showed up, shaking done (%.1fs, %d presses)", took, presses)
                    return True
                # Press at its own pace; keep checking for the reel in between.
                if self.now() >= next_press:
                    self.inp.tap(s["confirm_key"])
                    presses += 1
                    next_press = self.now() + s["press_interval"]
                self.sleep(0.01)
        finally:
            if toggle:
                self.inp.tap(toggle)
        if not self.det.reel_calibrated:
            return True  # can't tell; assume the reel started
        log.warning("no reel bar after %.0fs of shaking, casting again", timeout)
        return False

    # --- reel --------------------------------------------------------------
    def reel(self):
        r = self.cfg["reel"]
        self.emit(phase="reeling")
        if not self.det.reel_calibrated:
            log.info("reel it in yourself! casting again in %.0fs (reel detection is off)",
                     r["manual_wait"])
            self.sleep(r["manual_wait"])
            return
        if self.reel_helper is not None and hasattr(self.reel_helper, "debug_dir"):
            self.reel_helper.debug_dir = self.trace_dir
        auto = r["mode"] == "auto"
        log.info("reeling (%s)", "auto" if auto else "manual: you play it")
        ctl = ReelController(r, self.reel_model) if auto else None
        gone_after = r.get("gone_after", 0.8)
        started = self.now()
        deadline = started + r["timeout"]
        state, last_seen, prev_frame, last_full = None, started, None, -1.0
        holding, frames, inside = False, 0, 0
        blind_since = 0.0
        blind_shot, blind_shots = -1.0, 0   # screenshots while the bar can't be read
        trace = []
        try:
            while self.now() < deadline:
                frame = self.cap.grab(timeout=0.02)
                if frame is prev_frame:  # no new frame yet
                    self.sleep(0.002)
                    continue
                prev_frame = frame
                t = self.now()
                if self.reel_helper is not None:
                    self.reel_helper.on_frame(t, frame)
                # The full search is slow, so while the bar is lost it runs at most 10x/s.
                allow_full = state is None or t - last_full >= 0.1
                if allow_full and state is not None:
                    last_full = t
                st = self.det.reel_track(frame, state, allow_full=allow_full)
                if st is None:
                    if t - last_seen > gone_after:
                        # The reel area still on screen means the reel isn't over
                        # (e.g. a fish ability changed your bar): never recast mid-reel.
                        if not self.det.reel_area(frame, state):
                            break
                        if not blind_since:
                            blind_since = t
                            log.warning("can't read your bar, but the reel is still on "
                                        "screen: keeping the reel going")
                        fx = self.det.reel_fish(frame, state)
                        if ctl is not None and fx is not None:
                            ctl.fish = fx
                        if t - blind_shot >= 0.5 and blind_shots < 12:
                            blind_shot, blind_shots = t, blind_shots + 1
                            self._save_frame(frame, f"reel-{self.reels + 1:03d}-blind-{blind_shots:02d}")
                    if ctl is not None and state is not None:
                        want = ctl.coast(t)
                        if want != holding:
                            (self.inp.mouse_down if want else self.inp.mouse_up)()
                            holding = want
                    continue
                if blind_since:
                    log.info("reading your bar again after %.1fs", t - blind_since)
                    blind_since = 0.0
                state, last_seen = st, t
                frames += 1
                fish = st["fish_x"]
                if fish is not None and st["bar"][0] <= fish <= st["bar"][1]:
                    inside += 1
                if ctl is not None:
                    want = ctl.update(t, st)
                    if want != holding:
                        (self.inp.mouse_down if want else self.inp.mouse_up)()
                        holding = want
                trace.append((round(t - started, 4), st["bar"][0], st["bar"][1],
                              -1 if fish is None else round(fish, 1), int(holding),
                              int(st["tinted"])))
            else:
                log.warning("reel took longer than %.0fs, moving on", r["timeout"])
        finally:
            if holding:
                self.inp.mouse_up()
        took = self.now() - started
        if ctl is not None and frames > 60:
            self.reel_model = ctl.learned
            log.info("bar model: accel %.0f px/s², delay %.0f ms", ctl.A, ctl.D * 1000)
        self.reels += 1
        self.emit(reels=self.reels)
        if self.reel_helper is not None and hasattr(self.reel_helper, "summary"):
            log.info("so far: %s", self.reel_helper.summary())
        share = inside / frames * 100 if frames else 0
        log.info("reel bar gone after %.1fs (#%d): fish inside the bar %.0f%% of %d frames "
                 "(%.0f fps), casting again", took, self.reels, share, frames,
                 frames / took if took > 0 else 0)
        self._write_trace(trace)

    def _save_frame(self, frame, name):
        """Keep a frame in the run's log folder (in the background), for checking."""
        if not self.trace_dir or frame is None:
            return
        path = self.trace_dir / f"{name}.png"
        img = np.ascontiguousarray(frame)

        def save():
            try:
                from PIL import Image
                Image.fromarray(img).save(path)
            except Exception as ex:  # noqa: BLE001
                log.debug("couldn't save %s: %s", path, ex)
        threading.Thread(target=save, daemon=True).start()

    def _write_trace(self, trace):
        if not self.trace_dir or not trace:
            return
        path = self.trace_dir / f"reel-{self.reels:03d}.csv"
        with open(path, "w") as fh:
            fh.write("t,bar_left,bar_right,fish_x,holding,tinted\n")
            for row in trace:
                fh.write(",".join(str(v) for v in row) + "\n")

    # --- loop --------------------------------------------------------------
    def fish_once(self) -> str:
        """One full attempt: 'no_bite', 'shake_failed' or 'reeled'."""
        self.cast()
        bite = self.wait_for_bite()
        if bite is None:
            log.info("no bite within %.0fs, casting again", self.cfg["bite"]["timeout"])
            return "no_bite"
        if bite == "shake" and not self.shake():
            return "shake_failed"
        self.reel()
        return "reeled"

    def run(self):
        g = self.cfg["general"]
        for n in range(int(g["start_delay"]), 0, -1):
            log.info("starting in %d… click into Sober now", n)
            self.emit(phase="countdown", countdown=n)
            self.sleep(1)
        log.info("running: press Stop (or Ctrl+C) to stop")
        try:
            while True:
                self.fish_once()
                self.cycles += 1
                self.emit(phase="waiting", cycles=self.cycles)
                self.sleep(g["loop_delay"])
        finally:
            self.inp.release_all()
