# ReelTime

A screen-reading Fisch macro for **Sober on KDE Wayland**. It looks at the screen and
presses buttons for you, the same way FischMate does. It never touches game memory.

Everything it needs is already installed on this machine (system Python 3.14 with
PyGObject/GStreamer, python-evdev, numpy, Pillow). No pip or venv needed.

## The window

One-time setup: `sudo pacman -S pyside6` (Qt for Python, so it matches KDE).

Open **ReelTime** from the app menu (Games, or search "ReelTime" / "Fisch"); right-click
it → *Pin to Task Manager* for a one-click button. From a terminal it's still:

```bash
python -m reeltime gui
```

- **Start fishing / Stop**: big button at the top; it shows what the macro is doing.
- **Log** tab: everything the macro prints.
- **Screenshots** tab: take bursts for calibration, open the folder, tick off the checklist.
- **Presets** tab: pick the rod preset. *Standard* covers every rod with Fisch's normal
  reel UI; rods and skins with their own reel UI get their own preset, one at a time.
  Ready: **Black Fairy · Zanshin Zen skin** (reads its reel and does Soul Judgement with
  your special action key, F by default: Settings → Zanshin Zen preset).
- **Settings** tab: cast time, shake keys, timeouts; plus *Test mouse* and
  *Change shared screen*.

When the window opens, it starts the macro's **engine** in the background: a separate
process that opens the screen share and the virtual mouse/keyboard once (~3-4 s) and
then waits, so **Start begins right away** (screenshots and video too). While idle it
drops the frames before doing anything with them. KDE's "screen is being shared"
indicator stays on while the window is open. If the share ends (e.g. you closed
Sober), it opens again on the next Start. Closing the window or pressing Stop always
lets go of the mouse.

## Start/stop from anywhere

While Fisch has focus you can start and stop fishing without touching the window
(a hotkey start skips the countdown):

- **Keyboard key** (default F8): KDE asks which key the first time ReelTime opens;
  change it with **Change…** under the Start button.
- **Mouse button** (e.g. a side button): click **Assign…** and press the button.
  Left and right click can't be used (the macro needs them). This reads your mice
  directly, which needs a one-time rule that gives your user read access to mice
  only, never keyboards:

      sudo install -m 644 tools/70-reeltime-mouse.rules /etc/udev/rules.d/
      sudo udevadm control --reload
      sudo udevadm trigger --subsystem-match=input --action=change

  Undo: delete `/etc/udev/rules.d/70-reeltime-mouse.rules` and run the last two lines again.

## Commands (run from this folder)

| Command | What it does |
|---|---|
| `python -m reeltime snap -n 20 -e 0.5` | Saves 20 screenshots, 0.5 s apart, to `snaps/` (for calibrating) |
| `python -m reeltime record -s 120` | Lossless video of every frame the macro sees (to `recordings/`), for fast things like Soul Judgement |
| `python -m reeltime test-input` | Checks the virtual mouse: the cursor draws a circle (no clicks) |
| `python -m reeltime watch` | Prints live what the detectors see |
| `python -m reeltime run` | Starts fishing. **Ctrl+C** in the terminal stops it |
| `python -m reeltime reset-share` | Shows the screen-share picker again next time |

The first time any capture command runs, KDE asks what to share. Sharing the
**Sober window** works (that's what it's calibrated on); keep the window the same
size. It remembers the choice after that.

## In Fisch

- Equip your rod before starting.
- Turn Roblox's **UI Navigation** on once with `\` before starting. It stays on;
  the macro only presses Enter on each SHAKE.
- Camera Mode on while macroing (hides the hotbar and other clutter).

## Status

- [x] Screen capture (portal + PipeWire), virtual mouse/keyboard (uinput)
- [x] Cast (fixed hold; optional PERFECT aim), bite → shake or straight to reel
- [x] SHAKE and reel bar detection calibrated (40/40 screenshots), live-tested
- [x] Auto reel minigame (simulator-tuned; first live test pending)
- [ ] Rod-specific modes (Black Fairy)
- [ ] Global start/stop hotkey (KDE GlobalShortcuts portal)

All tuning lives in `config.toml`.
