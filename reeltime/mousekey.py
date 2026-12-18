"""Use a mouse button (e.g. a side button) as the start/stop key.

Wayland only gives input to the window in focus, and Roblox has focus while you
fish, so ReelTime reads the mouse devices directly. That needs read access to
mice, which tools/70-reeltime-mouse.rules grants (mice only, never keyboards).

The listener runs in a background thread and reports presses through callbacks;
the GUI turns them into Qt signals.
"""
import logging
import selectors
import threading
import time

try:
    import evdev
    from evdev import ecodes
except ImportError:  # pragma: no cover
    evdev = None

log = logging.getLogger(__name__)

# Buttons the macro itself uses (left = cast/reel) can't be the hotkey.
NOT_ALLOWED = {"BTN_LEFT", "BTN_RIGHT"}
NICE = {
    "BTN_SIDE": "Side button (back)",
    "BTN_EXTRA": "Side button (forward)",
    "BTN_BACK": "Back button",
    "BTN_FORWARD": "Forward button",
    "BTN_MIDDLE": "Middle button (wheel click)",
    "BTN_TASK": "Task button",
}
OWN_DEVICES = ("ReelTime Virtual",)


def nice_name(code_name: str) -> str:
    if not code_name:
        return "none"
    return NICE.get(code_name, code_name.replace("BTN_", "Button ").title())


def _mice():
    """Readable mouse devices (not our own virtual ones)."""
    out = []
    if evdev is None:
        return out
    for path in evdev.list_devices():
        try:
            dev = evdev.InputDevice(path)
        except OSError:
            continue  # no permission (or gone)
        keys = dev.capabilities().get(ecodes.EV_KEY, [])
        if ecodes.BTN_LEFT in keys and not dev.name.startswith(OWN_DEVICES):
            out.append(dev)
        else:
            dev.close()
    return out


def access_ok() -> bool:
    """Can we read at least one mouse? (False until the udev rule is installed.)"""
    devs = _mice()
    for d in devs:
        d.close()
    return bool(devs)


class MouseButtonListener:
    """Calls on_press(code_name) for button presses on any mouse.

    set_button("BTN_SIDE") picks which one counts as the hotkey (on_hotkey()).
    capture(callback) reports the next allowed button press instead (for "Assign").
    """

    def __init__(self, on_hotkey, button=""):
        self.on_hotkey = on_hotkey
        self.button = button
        self._capture = None
        self._stop = threading.Event()
        self._thread = None

    def set_button(self, name):
        self.button = name or ""

    def capture(self, callback):
        """Next press of an allowed button goes to callback(code_name) once."""
        self._capture = callback

    def cancel_capture(self):
        self._capture = None

    def start(self):
        if evdev is None or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="mouse-hotkey", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _run(self):
        sel = selectors.DefaultSelector()
        devices = {}
        next_scan = 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            if now >= next_scan:  # pick up mice that (re)connected
                known = {d.path for d in devices.values()}
                for dev in _mice():
                    if dev.path in known:
                        dev.close()
                        continue
                    sel.register(dev, selectors.EVENT_READ)
                    devices[dev.fd] = dev
                    log.debug("listening to %s (%s)", dev.name, dev.path)
                next_scan = now + 3.0
            if not devices:
                self._stop.wait(1.0)
                continue
            for key, _ in sel.select(timeout=0.5):
                dev = key.fileobj
                try:
                    events = list(dev.read())
                except OSError:  # unplugged
                    sel.unregister(dev)
                    devices.pop(dev.fd, None)
                    dev.close()
                    continue
                for ev in events:
                    if ev.type == ecodes.EV_KEY and ev.value == 1:
                        self._pressed(ev.code)

    def _pressed(self, code):
        names = ecodes.BTN.get(code) or ecodes.KEY.get(code) or str(code)
        if isinstance(names, str):
            names = (names,)
        if any(n in NOT_ALLOWED for n in names):  # e.g. ('BTN_LEFT', 'BTN_MOUSE')
            return
        name = next((n for n in names if n in NICE), names[0])  # prefer a known name
        if self._capture is not None:
            cb, self._capture = self._capture, None
            cb(name)
            return
        if self.button and name == self.button:
            self.on_hotkey()
