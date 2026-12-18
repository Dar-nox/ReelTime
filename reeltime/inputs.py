"""Virtual mouse and keyboard through /dev/uinput.

These show up to KDE as real devices, so they work on Wayland and inside
Sober. The mouse uses absolute coordinates matching the captured frame,
so a pixel found in a frame can be clicked directly.
"""
import logging
import time

from evdev import AbsInfo, UInput
from evdev import ecodes as e

log = logging.getLogger(__name__)

BUTTONS = {"left": e.BTN_LEFT, "right": e.BTN_RIGHT, "middle": e.BTN_MIDDLE}


def keycode(name: str) -> int:
    """'ENTER' / 'enter' / 'KEY_ENTER' -> evdev key code."""
    name = name.upper()
    if not name.startswith("KEY_"):
        name = "KEY_" + name
    code = getattr(e, name, None)
    if not isinstance(code, int):
        raise ValueError(f"unknown key name: {name}")
    return code


class VirtualInput:
    def __init__(self, width: int, height: int):
        self.width, self.height = width, height
        self.mouse = UInput(
            {
                e.EV_KEY: list(BUTTONS.values()),
                e.EV_ABS: [
                    (e.ABS_X, AbsInfo(0, 0, width - 1, 0, 0, 0)),
                    (e.ABS_Y, AbsInfo(0, 0, height - 1, 0, 0, 0)),
                ],
            },
            name="ReelTime Virtual Mouse",
        )
        self.keyboard = UInput({e.EV_KEY: list(range(1, 249))}, name="ReelTime Virtual Keyboard")
        self._held_buttons: set[int] = set()
        self._held_keys: set[int] = set()
        time.sleep(0.6)  # give KDE a moment to notice the new devices

    # --- mouse -------------------------------------------------------------
    def move(self, x: float, y: float):
        x = int(min(max(x, 0), self.width - 1))
        y = int(min(max(y, 0), self.height - 1))
        self.mouse.write(e.EV_ABS, e.ABS_X, x)
        self.mouse.write(e.EV_ABS, e.ABS_Y, y)
        self.mouse.syn()

    def mouse_down(self, button: str = "left"):
        code = BUTTONS[button]
        self.mouse.write(e.EV_KEY, code, 1)
        self.mouse.syn()
        self._held_buttons.add(code)

    def mouse_up(self, button: str = "left"):
        code = BUTTONS[button]
        self.mouse.write(e.EV_KEY, code, 0)
        self.mouse.syn()
        self._held_buttons.discard(code)

    def click(self, x: float | None = None, y: float | None = None,
              button: str = "left", hold: float = 0.03):
        if x is not None and y is not None:
            self.move(x, y)
            time.sleep(0.02)
        self.mouse_down(button)
        time.sleep(hold)
        self.mouse_up(button)

    # --- keyboard ----------------------------------------------------------
    def key_down(self, name: str):
        code = keycode(name)
        self.keyboard.write(e.EV_KEY, code, 1)
        self.keyboard.syn()
        self._held_keys.add(code)

    def key_up(self, name: str):
        code = keycode(name)
        self.keyboard.write(e.EV_KEY, code, 0)
        self.keyboard.syn()
        self._held_keys.discard(code)

    def tap(self, name: str, hold: float = 0.03):
        self.key_down(name)
        time.sleep(hold)
        self.key_up(name)

    # --- cleanup -----------------------------------------------------------
    def release_all(self):
        for code in list(self._held_buttons):
            self.mouse.write(e.EV_KEY, code, 0)
        self.mouse.syn()
        for code in list(self._held_keys):
            self.keyboard.write(e.EV_KEY, code, 0)
        self.keyboard.syn()
        self._held_buttons.clear()
        self._held_keys.clear()

    def close(self):
        self.release_all()
        self.mouse.close()
        self.keyboard.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
