"""Command line: python -m reeltime {run,snap,watch,test-input,reset-share}"""
import argparse
import json
import logging
import math
import signal
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

from . import config as config_mod

log = logging.getLogger("reeltime")
SNAP_DIR = Path(__file__).resolve().parent.parent / "snaps"
LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
RECORD_DIR = Path(__file__).resolve().parent.parent / "recordings"
EVENT_PREFIX = "@@"
_events_on = False


def emit(**event):
    """Machine-readable status line for the GUI (only with --events)."""
    if _events_on:
        print(EVENT_PREFIX + json.dumps(event), flush=True)


def screen_size() -> tuple[int, int]:
    """Size of the whole KDE desktop (all monitors), for the virtual mouse."""
    try:
        out = subprocess.run(["kscreen-doctor", "-j"], capture_output=True, text=True,
                             timeout=5).stdout
        outputs = [o for o in json.loads(out)["outputs"] if o.get("enabled")]
        right = max(o["pos"]["x"] + o["size"]["width"] / o.get("scale", 1) for o in outputs)
        bottom = max(o["pos"]["y"] + o["size"]["height"] / o.get("scale", 1) for o in outputs)
        return int(right), int(bottom)
    except Exception as ex:  # noqa: BLE001
        log.warning("couldn't read the screen size from kscreen-doctor (%s); assuming 1920x1080", ex)
        return 1920, 1080


def countdown(seconds: float, what: str):
    for n in range(int(seconds), 0, -1):
        log.info("%s in %d…", what, n)
        emit(phase="countdown", countdown=n)
        time.sleep(1)


def cmd_snap(args, cfg):
    from .capture import ScreenCapture

    with ScreenCapture() as cap:
        _do_snap(args, cap)


def _do_snap(args, cap):
    from PIL import Image

    from concurrent.futures import ThreadPoolExecutor

    def save(frame, path):
        Image.fromarray(frame).save(path, compress_level=1)

    SNAP_DIR.mkdir(exist_ok=True)
    # PNG saving takes ~0.5 s per frame here, so it runs in the background and the
    # shots stay on schedule (they used to drift to ~1.1 s apart).
    with ThreadPoolExecutor(max_workers=3) as pool:
        countdown(args.delay, "first snap")
        start = time.monotonic()
        stamp = time.strftime('%Y%m%d-%H%M%S')
        for i in range(args.count):
            wait = start + i * args.every - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            frame = cap.grab(timeout=0.02)
            path = SNAP_DIR / f"{stamp}-{i:03d}.png"
            pool.submit(save, frame, path)
            log.info("snap %d/%d at +%.2fs", i + 1, args.count, time.monotonic() - start)
            emit(snap=i + 1, of=args.count)
        log.info("writing the last files…")
    log.info("saved %d screenshots to %s", args.count, SNAP_DIR)


def cmd_record(args, cfg):
    """Lossless video of exactly what the macro sees, at full speed, plus each
    frame's time (frames.csv), for studying fast things like Soul Judgement."""
    from .capture import ScreenCapture

    with ScreenCapture() as cap:
        _do_record(args, cap)


def _do_record(args, cap):
    import queue
    import threading

    out_dir = RECORD_DIR / time.strftime("rec-%Y%m%d-%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    countdown(args.delay, "recording")
    frame = None
    while frame is None:
        frame = cap.grab()
    h, w = frame.shape[:2]
    # libx264rgb at qp 0 is lossless RGB: colours stay exact for calibration.
    ff = subprocess.Popen(
        ["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr0",
         "-s", f"{w}x{h}", "-framerate", "60", "-i", "-",
         "-c:v", "libx264rgb", "-qp", "0", "-preset", "ultrafast",
         str(out_dir / "video.mkv")],
        stdin=subprocess.PIPE)
    frames = queue.Queue(maxsize=120)  # ~2 s of slack if the encoder falls behind

    def writer():
        while (buf := frames.get()) is not None:
            ff.stdin.write(buf)

    t = threading.Thread(target=writer, daemon=True)
    t.start()
    times = open(out_dir / "frames.csv", "w")
    times.write("frame,t\n")
    n = dropped = 0
    start = time.monotonic()
    last_log = start
    prev = None
    try:
        while (now := time.monotonic()) - start < args.seconds:
            frame = cap.grab(timeout=0.05)
            if frame is prev or frame is None:
                continue
            prev = frame
            try:
                frames.put_nowait(np.ascontiguousarray(cap.last_bgrx).tobytes())
            except queue.Full:
                dropped += 1
                continue
            times.write(f"{n},{now - start:.4f}\n")
            n += 1
            if now - last_log >= 1.0:
                last_log = now
                emit(recording=int(now - start), of=int(args.seconds))
                log.info("recording: %.0fs, %d frames (%.0f fps)", now - start, n,
                         n / (now - start))
    except KeyboardInterrupt:
        log.info("stopped early")
    finally:
        times.close()
        frames.put(None)
        t.join()
        ff.stdin.close()
        ff.wait()
    took = time.monotonic() - start
    log.info("recorded %d frames in %.1fs (%.0f fps, %d dropped) to %s",
             n, took, n / max(took, 1e-6), dropped, out_dir)


def cmd_watch(args, cfg):
    from .capture import ScreenCapture
    from . import presets

    preset = presets.active(cfg)
    cfg = preset.configure(cfg)
    det = preset.make_detector(cfg)
    log.info("preset: %s", preset.name)
    with ScreenCapture() as cap:
        log.info("watching — Ctrl+C to stop")
        while True:
            frame = cap.grab(timeout=0.1)
            reel = det.reel_visible(frame)
            buttons = det.shake_buttons(frame)
            log.info("reel bar: %-13s shake buttons: %s",
                     "not set" if reel is None else ("VISIBLE" if reel else "no"),
                     [(int(x), int(y)) for x, y in buttons[:3]] or "-")
            time.sleep(args.every)


def cmd_test_input(args, cfg):
    from .inputs import VirtualInput

    w, h = screen_size()
    log.info("screen is %dx%d; the cursor will draw a small circle (no clicks, no keys)", w, h)
    with VirtualInput(w, h) as inp:
        countdown(3, "moving the cursor")
        cx, cy, r = w / 2, h / 2, min(w, h) / 6
        for i in range(121):
            a = i / 120 * 2 * math.pi
            inp.move(cx + r * math.cos(a), cy + r * math.sin(a))
            time.sleep(0.015)
        inp.move(cx, cy)
    log.info("done — did the cursor go around in a circle?")


def cmd_run(args, cfg):
    from .capture import ScreenCapture
    from .inputs import VirtualInput

    w, h = screen_size()
    with ScreenCapture() as cap, VirtualInput(w, h) as inp:
        _do_run(args, cfg, cap, inp, (w, h))


def _do_run(args, cfg, cap, inp, screen):
    from .fishing import Fisher

    from concurrent.futures import ThreadPoolExecutor
    from PIL import Image

    # Every run gets its own folder: the full log, plus a screenshot each time the
    # stage changes, so a live run can be checked afterwards.
    if getattr(args, "now", False):
        cfg["general"]["start_delay"] = 0
    run_dir = LOG_DIR / time.strftime("run-%Y%m%d-%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)
    fh = logging.FileHandler(run_dir / "run.log")
    fh.setFormatter(logging.Formatter("%(asctime)s.%(msecs)03d %(levelname)-7s %(message)s",
                                      "%H:%M:%S"))
    logging.getLogger().addHandler(fh)
    try:
        log.info("logging this run to %s", run_dir)
        with ThreadPoolExecutor(max_workers=2) as pool:
            log.info("capturing %dx%d, screen %dx%d", *cap.size, *screen)
            counter = [0]

            def on_event(**ev):
                emit(**ev)
                phase = ev.get("phase")
                if phase in (None, "countdown") or cap.last is None:
                    return
                counter[0] += 1
                path = run_dir / f"{counter[0]:04d}-{phase}.png"
                pool.submit(lambda f=cap.last, p=path: Image.fromarray(f).save(p, compress_level=1))

            emit(phase="ready")
            fisher = Fisher(cfg, cap, inp, on_event=on_event)
            log.info("preset: %s", fisher.preset.name)
            fisher.trace_dir = run_dir  # reel-NNN.csv: bar, fish and mouse each frame
            fisher.run()
    finally:
        logging.getLogger().removeHandler(fh)
        fh.close()


def cmd_serve(args, cfg):
    """The app's engine: opens the screen share and the virtual mouse/keyboard
    once, when the app opens, then runs what the app asks for (one JSON command
    per line on stdin), so Start doesn't wait ~3-4 s for all that every time.

    {"cmd": "run", "now": true} · {"cmd": "snap", "count": 40, "every": 0.5,
    "delay": 3} · {"cmd": "record", "seconds": 120, "delay": 5} · {"cmd": "stop"}
    · {"cmd": "quit"}. Between jobs, frames are dropped before any work."""
    import _thread
    import queue
    import threading
    from types import SimpleNamespace

    from .capture import CaptureError, ScreenCapture
    from .inputs import VirtualInput
    from . import fishing, presets, zanshin  # noqa: F401  (loaded now, not on Start)

    t0 = time.monotonic()
    emit(engine="starting")
    w, h = screen_size()
    cap = ScreenCapture().start()
    inp = VirtualInput(w, h)
    try:
        zanshin._data()  # the Zanshin templates, so a run doesn't load them
    except Exception:  # noqa: BLE001
        pass
    cap.set_active(False)
    log.info("ready in %.1fs: screen share open (%dx%d), virtual mouse/keyboard made",
             time.monotonic() - t0, *cap.size)
    emit(engine="ready")

    commands = queue.Queue()
    state = {"job": None, "quit": False}

    def reader():
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                c = json.loads(line)
            except ValueError:
                log.warning("engine: bad command %r", line)
                continue
            if c.get("cmd") == "stop":
                if state["job"] is not None:
                    _thread.interrupt_main()   # like Ctrl+C: buttons get released
                continue
            commands.put(c)
        commands.put({"cmd": "quit"})          # the app went away

    threading.Thread(target=reader, daemon=True).start()

    def on_term(*_):
        state["quit"] = True
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, on_term)

    def fresh_capture():
        nonlocal cap
        if cap.healthy() and cap.set_active(True):
            return
        # No fresh picture: Fisch is always moving, so the stream is stuck.
        log.info("the screen share sent no new picture; reopening it")
        cap.stop()
        cap = ScreenCapture().start()

    try:
        while not state["quit"]:
            try:
                c = commands.get()
            except KeyboardInterrupt:          # a late Stop, or SIGTERM
                continue
            kind = c.get("cmd")
            if kind == "quit":
                break
            if kind not in ("run", "snap", "record"):
                log.warning("engine: unknown command %r", kind)
                continue
            state["job"] = kind
            try:
                job_cfg = config_mod.load(args.config)
                logging.getLogger().setLevel(job_cfg["general"].get("log_level", "INFO"))
                fresh_capture()
                if kind == "run":
                    _do_run(SimpleNamespace(now=c.get("now", False)), job_cfg, cap, inp, (w, h))
                elif kind == "snap":
                    _do_snap(SimpleNamespace(count=int(c.get("count", 1)),
                                             every=float(c.get("every", 0.5)),
                                             delay=float(c.get("delay", 3))), cap)
                else:
                    _do_record(SimpleNamespace(seconds=float(c.get("seconds", 60)),
                                               delay=float(c.get("delay", 3))), cap)
            except KeyboardInterrupt:
                log.info("stopped")
            except CaptureError as ex:
                log.error("%s", ex)
                emit(error=str(ex))
            except Exception:  # noqa: BLE001
                log.exception("%s failed", kind)
                emit(error=f"{kind} failed (see the log)")
            finally:
                state["job"] = None
                inp.release_all()
                cap.set_active(False)
                emit(done=kind)
    finally:
        inp.close()
        cap.stop()


def cmd_reset_share(args, cfg):
    from .capture import forget_saved_share

    forget_saved_share()
    log.info("forgot the saved screen share; the picker will show next time")


def cmd_gui(args, cfg):
    from .gui import main as gui_main

    gui_main()


def main(argv=None):
    p = argparse.ArgumentParser(prog="reeltime", description="Fisch macro for Sober on Wayland")
    p.add_argument("-c", "--config", help="path to config.toml")
    p.add_argument("--events", action="store_true", help=argparse.SUPPRESS)
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="start fishing")
    r.add_argument("--now", action="store_true", help="skip the countdown (you're already in Sober)")
    s = sub.add_parser("snap", help="save screenshots of the shared screen to snaps/")
    s.add_argument("-n", "--count", type=int, default=1)
    s.add_argument("-e", "--every", type=float, default=0.5, help="seconds between snaps")
    s.add_argument("-d", "--delay", type=float, default=3, help="seconds before the first snap")
    w = sub.add_parser("watch", help="print what the detectors see, live")
    w.add_argument("-e", "--every", type=float, default=0.25)
    rc = sub.add_parser("record", help="record a lossless video of the shared screen")
    rc.add_argument("-s", "--seconds", type=float, default=60)
    rc.add_argument("-d", "--delay", type=float, default=3, help="seconds before recording")
    sub.add_parser("test-input", help="check the virtual mouse works (draws a circle)")
    sub.add_parser("reset-share", help="pick a different screen/window next time")
    sub.add_parser("gui", help="open the ReelTime window")
    sub.add_parser("serve", help=argparse.SUPPRESS)  # the app's engine

    args = p.parse_args(argv)
    global _events_on
    _events_on = args.events
    # The GUI stops us with SIGTERM: treat it like Ctrl+C so buttons get released.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    cfg = config_mod.load(args.config)
    logging.basicConfig(level=cfg["general"].get("log_level", "INFO"),
                        format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S",
                        stream=sys.stdout)
    handlers = {"run": cmd_run, "snap": cmd_snap, "watch": cmd_watch,
                "test-input": cmd_test_input, "record": cmd_record, "reset-share": cmd_reset_share, "gui": cmd_gui,
                "serve": cmd_serve}
    try:
        handlers[args.cmd](args, cfg)
    except KeyboardInterrupt:
        log.info("stopped")
    except Exception as ex:  # noqa: BLE001
        from .capture import CaptureError
        if isinstance(ex, CaptureError):
            log.error("%s", ex)
            emit(error=str(ex))
            sys.exit(1)
        raise


if __name__ == "__main__":
    main()
