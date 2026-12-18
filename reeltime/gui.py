"""ReelTime window (Qt / PySide6).

The window never touches the screen or the mouse itself: it starts the macro
(`python -m reeltime ...`) as a child process, shows what it reports, and stops
it with SIGTERM, which the macro handles like Ctrl+C (buttons get released).
"""
import json
import os
import sys
import time
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFontDatabase, QIcon, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QFrame, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow,
    QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSpinBox, QTabWidget, QVBoxLayout,
    QWidget,
)

from . import config as config_mod
from . import presets

PROJECT_DIR = Path(__file__).resolve().parent.parent
SNAP_DIR = PROJECT_DIR / "snaps"
RECORD_DIR = PROJECT_DIR / "recordings"
EVENT_PREFIX = "@@"
STATE_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "reeltime"
CHECKLIST_FILE = STATE_DIR / "checklist.json"

PHASES = {
    "idle": ("Idle", "#7f8c8d"),
    "starting": ("Starting…", "#7f8c8d"),
    "ready": ("Ready", "#7f8c8d"),
    "countdown": ("Starting in {n}… click into Fisch!", "#e67e22"),
    "casting": ("Casting", "#3daee9"),
    "waiting_bite": ("Waiting for a bite", "#3daee9"),
    "shaking": ("Shaking", "#f39c12"),
    "reeling": ("Reeling", "#27ae60"),
    "waiting": ("Recasting soon", "#7f8c8d"),
    "snapping": ("Screenshot {n} of {of}", "#9b59b6"),
    "recording": ("Recording {n} of {of} s", "#da4453"),
    "testing": ("Testing the mouse…", "#9b59b6"),
    "error": ("Error: {msg}", "#da4453"),
}

CHECKLIST = [
    ("Setup", [
        "Standing at the water, rod equipped, nothing happening",
    ]),
    ("Cast", [
        "Power bar while holding: low",
        "Power bar in the green zone at the top",
        "Right after release: PERFECT! (or whatever text shows)",
        "Bobber in the water, waiting for a bite",
    ]),
    ("Shake", [
        "SHAKE circles in a few different spots",
        "SHAKE with UI navigation on (highlight around it)",
        "The moment the last shake turns into the reel bar",
        "A bite with NO shake (100% lure speed): straight to the reel bar",
    ]),
    ("Reel", [
        "First frame of the reel bar",
        "Holding click: white bar moving right",
        "Released: white bar drifting left",
        "Fish inside the white bar",
        "Fish outside the white bar",
        "Progress line nearly empty and nearly full",
    ]),
    ("End of a catch", [
        "Catch message (\"You just caught…\")",
        "Failure: \"It got away..\"",
        "What the screen looks like right before the next cast",
    ]),
    ("Same stages with Camera Mode on", [
        "Shake and reel with Camera Mode on (does the HUD disappear?)",
    ]),
]

# (section, key, label, kind, extra)
SETTINGS = [
    ("general", "start_delay", "Countdown before start", "float", (0, 15, 0.5, " s")),
    ("general", "loop_delay", "Pause between catches", "float", (0, 10, 0.1, " s")),
    ("general", "hotkey", "Start/stop hotkey (restart ReelTime)", "bool", None),
    ("cast", "hold_seconds", "Hold time", "float", (0.1, 3, 0.05, " s")),
    ("cast", "detect_bar", "Aim for PERFECT (rod passives)", "bool", None),
    ("cast", "release_at", "  Let go when the bar is at", "percent", (50, 100, 1, " %")),
    ("cast", "max_hold", "  Let go anyway after", "float", (1, 15, 0.5, " s")),
    ("cast", "settle_seconds", "Wait after casting", "float", (0, 3, 0.1, " s")),
    ("bite", "timeout", "Recast if no bite after", "float", (5, 300, 5, " s")),
    ("shake", "nav_toggle_key", "Toggle key each shake (usually empty)", "key", None),
    ("shake", "confirm_key", "Confirm key", "key", None),
    ("shake", "press_interval", "Time between presses", "float", (0.02, 1, 0.01, " s")),
    ("shake", "timeout", "Longest shake phase", "float", (5, 120, 1, " s")),
    ("reel", "mode", "Reel mode", "choice", ["auto", "manual"]),
    ("reel", "accel", "  Bar acceleration", "float", (100, 4000, 50, " px/s²")),
    ("reel", "delay", "  Reaction delay", "float", (0.02, 0.4, 0.01, " s")),
    ("reel", "learn", "  Re-learn these while reeling", "bool", None),
    ("reel", "brake_margin", "  Brake early (lower = steadier, slower)", "float", (0.3, 1.0, 0.05, "")),
    ("reel", "manual_wait", "Time to reel by hand", "float", (3, 120, 1, " s")),
    ("reel", "timeout", "Longest reel", "float", (10, 300, 5, " s")),
    ("zanshin", "special_key", "Special action key", "key", None),
    ("zanshin", "soul_judgement", "Do Soul Judgement", "bool", None),
]
SECTION_TITLES = {"general": "General", "cast": "Cast", "bite": "Bite",
                  "shake": "Shake (skipped at 100% lure speed)", "reel": "Reel",
                  "zanshin": "Zanshin Zen preset"}


class _MouseBridge(QObject):
    """Carries presses from the mouse listener's thread to the GUI thread."""
    hotkey = Signal()
    captured = Signal(str)


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("ReelTime")
        self.resize(520, 640)
        self.proc: QProcess | None = None   # a one-off process (the mouse test)
        self.job = None                     # what's running: run/snap/record/test
        self.engine: QProcess | None = None  # keeps the screen share open (see serve)
        self.engine_ready = False
        self._pending = None                # a command waiting for the engine
        self._ebuf = ""
        self._closing = False
        self._buf = ""
        self._started_at = None
        self._reels = 0
        self._cycles = 0
        self._last_error = None

        root = QWidget()
        layout = QVBoxLayout(root)
        layout.addWidget(self._build_status())
        tabs = QTabWidget()
        tabs.addTab(self._build_log_tab(), "Log")
        tabs.addTab(self._build_snaps_tab(), "Screenshots")
        tabs.addTab(self._build_presets_tab(), "Presets")
        scroll = QScrollArea(widgetResizable=True, frameShape=QFrame.NoFrame)
        scroll.setWidget(self._build_settings_tab())
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        tabs.addTab(scroll, "Settings")
        layout.addWidget(tabs, 1)
        self.setCentralWidget(root)

        self.hotkey = None
        self._last_hotkey = 0.0
        g = config_mod.load()["general"]
        if g.get("hotkey", True):
            from .hotkey import GlobalHotkey
            self.hotkey = GlobalHotkey(
                on_pressed=lambda: QTimer.singleShot(0, self._hotkey_pressed),
                on_status=lambda text: QTimer.singleShot(0, lambda: self._hotkey_status(text)))
            self.hotkey.start(g.get("hotkey_key", "F8"))
            self._hotkey_status("asking KDE…")
        else:
            self._hotkey_status("off (turn on in Settings)")

        from . import mousekey
        self._mk = mousekey
        self._mouse_bridge = _MouseBridge()
        self._mouse_bridge.hotkey.connect(self._hotkey_pressed)
        self._mouse_bridge.captured.connect(self._mouse_captured)
        self.mouse = mousekey.MouseButtonListener(self._mouse_bridge.hotkey.emit,
                                                  g.get("mouse_button", ""))
        self.mouse.start()
        self._capture_timer = QTimer(self, singleShot=True, interval=10000,
                                     timeout=self._mouse_capture_timeout)
        self._mouse_status()

        self._clock = QTimer(self, interval=1000, timeout=self._tick)
        self._clock.start()
        self.set_phase("idle")
        self._refresh_snap_count()
        self._update_buttons()
        self._tick()
        # Get the screen share ready now, so Start doesn't have to wait for it.
        QTimer.singleShot(0, self._start_engine)

    # ------------------------------------------------------------------ UI
    def _build_status(self):
        box = QFrame()
        box.setFrameShape(QFrame.StyledPanel)
        v = QVBoxLayout(box)
        self.phase_label = QLabel()
        f = self.phase_label.font()
        f.setPointSize(f.pointSize() + 8)
        f.setBold(True)
        self.phase_label.setFont(f)
        self.phase_label.setWordWrap(True)
        self.detail_label = QLabel()
        self.detail_label.setStyleSheet("color: palette(placeholder-text);")

        self.start_btn = QPushButton("Start fishing")
        self.start_btn.setMinimumHeight(44)
        bf = self.start_btn.font()
        bf.setPointSize(bf.pointSize() + 2)
        bf.setBold(True)
        self.start_btn.setFont(bf)
        self.start_btn.clicked.connect(self._toggle_run)

        hk = QHBoxLayout()
        self.hotkey_label = QLabel()
        self.hotkey_label.setStyleSheet("color: palette(placeholder-text);")
        self.hotkey_btn = QPushButton("Change…")
        self.hotkey_btn.setToolTip("Pick the start/stop key in KDE's dialog. For a side mouse "
                                   "button: System Settings → Mouse → map it to this key.")
        self.hotkey_btn.clicked.connect(self._change_hotkey)
        hk.addWidget(self.hotkey_label, 1)
        hk.addWidget(self.hotkey_btn)
        mk = QHBoxLayout()
        self.mouse_label = QLabel()
        self.mouse_label.setStyleSheet("color: palette(placeholder-text);")
        self.mouse_btn = QPushButton("Assign…")
        self.mouse_btn.setToolTip("Click, then press the mouse button (e.g. a side button) "
                                  "that should start/stop fishing.")
        self.mouse_btn.clicked.connect(self._assign_mouse)
        self.mouse_clear = QPushButton("Clear")
        self.mouse_clear.clicked.connect(lambda: self._set_mouse_button(""))
        mk.addWidget(self.mouse_label, 1)
        mk.addWidget(self.mouse_btn)
        mk.addWidget(self.mouse_clear)

        v.addWidget(self.phase_label)
        v.addWidget(self.detail_label)
        v.addWidget(self.start_btn)
        self.preset_label = QLabel()
        self.preset_label.setStyleSheet("color: palette(placeholder-text);")
        v.addWidget(self.preset_label)
        v.addLayout(hk)
        v.addLayout(mk)
        return box

    def _build_presets_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        intro = QLabel("Pick the preset for the rod you're fishing with. <b>Standard</b> "
                       "covers every rod with Fisch's normal reel UI. Rods and skins that "
                       "draw their own reel UI get their own preset, added one at a time.")
        intro.setWordWrap(True)
        self.preset_list = QListWidget()
        for p in presets.PRESETS:
            item = QListWidgetItem()
            item.setData(Qt.UserRole, p.id)
            if not p.ready:
                item.setForeground(self.palette().placeholderText())
            self.preset_list.addItem(item)
        self.preset_info = QLabel()
        self.preset_info.setWordWrap(True)
        self.preset_info.setMinimumHeight(48)
        self.preset_info.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.preset_use = QPushButton("Use this preset")
        self.preset_use.clicked.connect(self._use_preset)
        self.preset_list.currentItemChanged.connect(lambda *_: self._show_preset())
        v.addWidget(intro)
        v.addWidget(self.preset_list, 1)
        v.addWidget(self.preset_info)
        v.addWidget(self.preset_use)

        self.preset_id = presets.active(config_mod.load()).id
        self._refresh_presets()
        for i in range(self.preset_list.count()):
            if self.preset_list.item(i).data(Qt.UserRole) == self.preset_id:
                self.preset_list.setCurrentRow(i)
        return w

    def _refresh_presets(self):
        for i in range(self.preset_list.count()):
            item = self.preset_list.item(i)
            p = presets.BY_ID[item.data(Qt.UserRole)]
            text = p.name if p.ready else f"{p.name}  (not built yet)"
            if p.id == self.preset_id:
                text = f"✓  {text}  (in use)"
            f = item.font()
            f.setBold(p.id == self.preset_id)
            item.setFont(f)
            item.setText(text)
        self.preset_label.setText(f"Preset: <b>{presets.BY_ID[self.preset_id].name}</b>")
        self._show_preset()

    def _show_preset(self):
        item = self.preset_list.currentItem()
        if item is None:
            self.preset_info.clear()
            self.preset_use.setEnabled(False)
            return
        p = presets.BY_ID[item.data(Qt.UserRole)]
        self.preset_info.setText(p.summary)
        self.preset_use.setEnabled(p.ready and p.id != self.preset_id)
        self.preset_use.setText("In use" if p.id == self.preset_id else "Use this preset")

    def _use_preset(self):
        item = self.preset_list.currentItem()
        if item is None:
            return
        p = presets.BY_ID[item.data(Qt.UserRole)]
        if not p.ready:
            return
        config_mod.save_values({"general": {"preset": p.id}})
        self.preset_id = p.id
        self._refresh_presets()
        msg = f"preset: {p.name}"
        if self.job == "run":
            msg += " (takes effect the next time you start)"
        self._append_log(msg)

    # ------------------------------------------------------------- hotkey
    def _hotkey_status(self, text):
        self.hotkey_label.setText(f"Start/stop from anywhere: <b>{text}</b>")
        self.hotkey_btn.setEnabled(self.hotkey is not None)

    def _mouse_status(self, text=None):
        if text is None:
            text = self._mk.nice_name(self.mouse.button)
        self.mouse_label.setText(f"Mouse button: <b>{text}</b>")
        self.mouse_clear.setEnabled(bool(self.mouse.button))

    def _assign_mouse(self):
        if not self._mk.access_ok():
            self._mouse_status("no mouse access yet")
            self._append_log("ReelTime can't read your mouse yet. Install the mouse-only "
                             "access rule once (see tools/70-reeltime-mouse.rules):\n"
                             "  sudo install -m 644 tools/70-reeltime-mouse.rules /etc/udev/rules.d/ "
                             "&& sudo udevadm control --reload "
                             "&& sudo udevadm trigger --subsystem-match=input --action=change")
            return
        self._mouse_status("press a mouse button now…")
        self.mouse_btn.setEnabled(False)
        self.mouse.capture(self._mouse_bridge.captured.emit)
        self._capture_timer.start()

    def _mouse_capture_timeout(self):
        self.mouse.cancel_capture()
        self.mouse_btn.setEnabled(True)
        self._mouse_status()

    def _mouse_captured(self, name):
        self._capture_timer.stop()
        self.mouse_btn.setEnabled(True)
        self._set_mouse_button(name)
        self._last_hotkey = time.monotonic()  # this press was for assigning, not start/stop

    def _set_mouse_button(self, name):
        self.mouse.set_button(name)
        config_mod.save_values({"general": {"mouse_button": name}})
        self._mouse_status()
        self._append_log(f"start/stop mouse button: {self._mk.nice_name(name)}")

    def _change_hotkey(self):
        if self.hotkey is not None and not self.hotkey.configure():
            self._append_log("KDE's shortcut dialog isn't available; you can set it in "
                             "System Settings → Keyboard → Shortcuts → ReelTime")

    def _hotkey_pressed(self):
        now = time.monotonic()
        if now - self._last_hotkey < 0.5:  # ignore key repeat / double triggers
            return
        self._last_hotkey = now
        if self.job is None:
            self._append_log("── hotkey: start ──")
            self._launch("run", now=True)
        elif self.job in ("run", "record"):
            self._append_log("── hotkey: stop ──")
            self._stop()

    def _build_log_tab(self):
        self.log_view = QPlainTextEdit(readOnly=True)
        self.log_view.setMaximumBlockCount(2000)
        self.log_view.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(self.log_view)
        clear = QPushButton("Clear log")
        clear.clicked.connect(self.log_view.clear)
        h = QHBoxLayout()
        h.addStretch()
        h.addWidget(clear)
        v.addLayout(h)
        return w

    def _build_snaps_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)

        form = QFormLayout()
        self.snap_count = QSpinBox(minimum=1, maximum=500, value=40)
        self.snap_every = QDoubleSpinBox(minimum=0.1, maximum=10, singleStep=0.05,
                                         value=0.5, suffix=" s")
        form.addRow("How many", self.snap_count)
        form.addRow("Every", self.snap_every)
        v.addLayout(form)

        presets = QHBoxLayout()
        normal = QPushButton("Normal (40 × 0.5 s)")
        normal.clicked.connect(lambda: (self.snap_count.setValue(40), self.snap_every.setValue(0.5)))
        fast = QPushButton("Fast, for reeling (60 × 0.25 s)")
        fast.clicked.connect(lambda: (self.snap_count.setValue(60), self.snap_every.setValue(0.25)))
        cast = QPushButton("Cast bar (30 × 0.1 s)")
        cast.clicked.connect(lambda: (self.snap_count.setValue(30), self.snap_every.setValue(0.1)))
        presets.addWidget(normal)
        presets.addWidget(fast)
        presets.addWidget(cast)
        v.addLayout(presets)

        self.snap_btn = QPushButton("Take screenshots")
        self.snap_btn.setMinimumHeight(36)
        self.snap_btn.clicked.connect(self._take_snaps)
        v.addWidget(self.snap_btn)

        row = QHBoxLayout()
        self.snap_count_label = QLabel()
        open_btn = QPushButton("Open folder")
        open_btn.clicked.connect(self._open_snaps)
        row.addWidget(self.snap_count_label, 1)
        row.addWidget(open_btn)
        v.addLayout(row)

        v.addWidget(QLabel("<b>Video</b> — every frame the macro sees, for fast things "
                           "like Soul Judgement (stop early with Stop or your hotkey):"))
        rec = QHBoxLayout()
        self.rec_secs = QSpinBox(minimum=5, maximum=900, value=120, suffix=" s")
        self.rec_btn = QPushButton("Record video")
        self.rec_btn.clicked.connect(lambda: self._launch(
            "record", seconds=self.rec_secs.value(), delay=5))
        rec_open = QPushButton("Open folder")
        rec_open.clicked.connect(lambda: (RECORD_DIR.mkdir(exist_ok=True), QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(RECORD_DIR)))))
        rec.addWidget(QLabel("Up to"))
        rec.addWidget(self.rec_secs)
        rec.addWidget(self.rec_btn, 1)
        rec.addWidget(rec_open)
        v.addLayout(rec)

        v.addWidget(QLabel("<b>Checklist</b> — tick things off as you capture them:"))
        self.checklist = QListWidget()
        done = self._load_checklist()
        for title, items in CHECKLIST:
            head = QListWidgetItem(title)
            hf = head.font()
            hf.setBold(True)
            head.setFont(hf)
            head.setFlags(Qt.ItemIsEnabled)
            self.checklist.addItem(head)
            for text in items:
                item = QListWidgetItem(text)
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Checked if text in done else Qt.Unchecked)
                self.checklist.addItem(item)
        self.checklist.itemChanged.connect(self._save_checklist)
        v.addWidget(self.checklist, 1)
        return w

    def _build_settings_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        self.fields = {}
        groups = {}
        for section, key, label, kind, extra in SETTINGS:
            if section not in groups:
                groups[section] = QFormLayout()
                box = QGroupBox(SECTION_TITLES[section])
                box.setLayout(groups[section])
                v.addWidget(box)
            if kind == "float":
                lo, hi, step, suffix = extra
                widget = QDoubleSpinBox(minimum=lo, maximum=hi, singleStep=step, suffix=suffix)
                widget.setDecimals(2)
            elif kind == "percent":
                lo, hi, step, suffix = extra
                widget = QSpinBox(minimum=lo, maximum=hi, singleStep=step, suffix=suffix)
            elif kind == "bool":
                widget = QCheckBox()
            elif kind == "choice":
                widget = QComboBox()
                widget.addItems(extra)
            else:
                widget = QLineEdit()
                widget.setPlaceholderText("none")
            self.fields[(section, key)] = (kind, widget)
            groups[section].addRow(label, widget)

        note = QLabel("Changes apply the next time you press Start.")
        note.setStyleSheet("color: palette(placeholder-text);")
        v.addWidget(note)

        row = QHBoxLayout()
        reload_btn = QPushButton("Undo changes")
        reload_btn.clicked.connect(self._load_settings)
        save_btn = QPushButton("Save settings")
        save_btn.clicked.connect(self._save_settings)
        row.addStretch()
        row.addWidget(reload_btn)
        row.addWidget(save_btn)
        v.addLayout(row)

        tools = QGroupBox("Tools")
        th = QHBoxLayout(tools)
        self.test_btn = QPushButton("Test mouse")
        self.test_btn.setToolTip("The cursor draws a circle. No clicks, no keys.")
        self.test_btn.clicked.connect(lambda: self._launch("test"))
        reset_btn = QPushButton("Change shared screen")
        reset_btn.setToolTip("KDE will ask what to share again next time.")
        reset_btn.clicked.connect(self._reset_share)
        th.addWidget(self.test_btn)
        th.addWidget(reset_btn)
        v.addWidget(tools)
        v.addStretch()

        self._load_settings()
        return w

    # ------------------------------------------------------------ settings
    def _load_settings(self):
        try:
            cfg = config_mod.load()
        except Exception as ex:  # noqa: BLE001
            QMessageBox.warning(self, "ReelTime", f"Couldn't read config.toml:\n{ex}")
            return
        for (section, key), (kind, widget) in self.fields.items():
            value = cfg.get(section, {}).get(key)
            if value is None:
                continue
            if kind == "float":
                widget.setValue(float(value))
            elif kind == "percent":
                widget.setValue(round(float(value) * 100))
            elif kind == "bool":
                widget.setChecked(bool(value))
            elif kind == "choice":
                widget.setCurrentText(str(value))
            else:
                widget.setText(str(value))

    def _save_settings(self):
        changes = {}
        for (section, key), (kind, widget) in self.fields.items():
            if kind == "float":
                value = round(widget.value(), 2)
            elif kind == "percent":
                value = widget.value() / 100
            elif kind == "bool":
                value = widget.isChecked()
            elif kind == "choice":
                value = widget.currentText()
            else:
                value = widget.text().strip().upper()
                if value:
                    try:
                        from evdev import ecodes
                        if not isinstance(getattr(ecodes, "KEY_" + value.removeprefix("KEY_"), None), int):
                            raise ValueError
                    except ValueError:
                        QMessageBox.warning(self, "ReelTime",
                                            f"“{value}” isn't a key name I know. "
                                            "Try names like ENTER, BACKSLASH, E, SPACE.")
                        return
            changes.setdefault(section, {})[key] = value
        try:
            config_mod.save_values(changes)
        except Exception as ex:  # noqa: BLE001
            QMessageBox.warning(self, "ReelTime", f"Couldn't save:\n{ex}")
            return
        self._load_settings()
        self.statusBar().showMessage("Settings saved", 3000)

    # ----------------------------------------------------------- checklist
    def _load_checklist(self) -> set:
        try:
            return set(json.loads(CHECKLIST_FILE.read_text()))
        except (OSError, ValueError):
            return set()

    def _save_checklist(self, *_):
        done = [self.checklist.item(i).text() for i in range(self.checklist.count())
                if self.checklist.item(i).flags() & Qt.ItemIsUserCheckable
                and self.checklist.item(i).checkState() == Qt.Checked]
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        CHECKLIST_FILE.write_text(json.dumps(done, indent=1))

    # --------------------------------------------------------- snapshots
    def _take_snaps(self):
        self._launch("snap", count=self.snap_count.value(),
                     every=round(self.snap_every.value(), 2), delay=3)

    def _open_snaps(self):
        SNAP_DIR.mkdir(exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(SNAP_DIR)))

    def _refresh_snap_count(self):
        n = len(list(SNAP_DIR.glob("*.png"))) if SNAP_DIR.exists() else 0
        self.snap_count_label.setText(f"{n} screenshot{'s' if n != 1 else ''} saved in snaps/")

    def _reset_share(self):
        from .capture import TOKEN_FILE
        TOKEN_FILE.unlink(missing_ok=True)
        self.statusBar().showMessage("KDE will ask what to share next time", 4000)

    # ----------------------------------------------------------- process
    def _toggle_run(self):
        if self.job is not None:
            self._stop()
        else:
            self._launch("run")

    # The engine (python -m reeltime serve) opens the screen share and the virtual
    # mouse/keyboard once, when the app opens, and runs Start / screenshots / video
    # on them. Only the mouse test still runs as a process of its own.
    def _start_engine(self):
        if self.engine is not None:
            return
        self.engine_ready = False
        self._ebuf = ""
        p = QProcess(self)
        p.setWorkingDirectory(str(PROJECT_DIR))
        p.setProcessChannelMode(QProcess.MergedChannels)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONUNBUFFERED", "1")
        p.setProcessEnvironment(env)
        p.readyReadStandardOutput.connect(self._on_engine_output)
        p.finished.connect(self._on_engine_finished)
        p.errorOccurred.connect(self._on_proc_error)
        self.engine = p
        self._append_log("── getting the screen share ready ──")
        p.start(sys.executable, ["-m", "reeltime", "--events", "serve"])
        self._tick()

    def _send(self, cmd: dict):
        self.engine.write((json.dumps(cmd) + "\n").encode())

    def _launch(self, kind, **opts):
        if self.job is not None:
            return
        self._last_error = None
        self.job = kind
        if kind == "run":
            self._started_at = time.monotonic()
            self._reels = self._cycles = 0
        self.set_phase("testing" if kind == "test" else "starting")
        if kind == "test":
            self._launch_process(["test-input"])
            self._update_buttons()
            return
        cmd = {"cmd": kind, **opts}
        self._append_log(f"── {kind} ──")
        if self.engine is not None and self.engine_ready:
            self._send(cmd)
        else:
            self._pending = cmd           # sent as soon as the engine is ready
            self._start_engine()
        self._update_buttons()
        self._tick()

    def _launch_process(self, args):
        self._buf = ""
        p = QProcess(self)
        p.setWorkingDirectory(str(PROJECT_DIR))
        p.setProcessChannelMode(QProcess.MergedChannels)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONUNBUFFERED", "1")
        p.setProcessEnvironment(env)
        p.readyReadStandardOutput.connect(self._on_output)
        p.finished.connect(self._on_finished)
        p.errorOccurred.connect(self._on_proc_error)
        self.proc = p
        self._append_log(f"── {' '.join(args)} ──")
        p.start(sys.executable, ["-m", "reeltime", "--events", *args])

    def _stop(self):
        if self.job is None:
            return
        self._append_log("── stopping ──")
        if self.job == "test":
            p = self.proc
            if p is not None:
                p.terminate()
                QTimer.singleShot(3000, lambda: p.kill() if p.state() != QProcess.NotRunning else None)
            return
        if self._pending is not None:      # never got to the engine
            self._pending = None
            self._job_done(self.job)
            return
        if self.engine is not None:
            self._send({"cmd": "stop"})

    def _read_lines(self, proc, buf_name):
        buf = getattr(self, buf_name) + bytes(proc.readAllStandardOutput()).decode(errors="replace")
        *lines, rest = buf.split("\n")
        setattr(self, buf_name, rest)
        for line in lines:
            if line.startswith(EVENT_PREFIX):
                try:
                    self._on_event(json.loads(line[len(EVENT_PREFIX):]))
                except ValueError:
                    self._append_log(line)
            elif line.strip():
                self._append_log(line)

    def _on_engine_output(self):
        if self.engine is not None:
            self._read_lines(self.engine, "_ebuf")

    def _on_output(self):
        if self.proc is not None:
            self._read_lines(self.proc, "_buf")

    def _on_event(self, ev: dict):
        if ev.get("engine") == "ready":
            self.engine_ready = True
            if self._pending is not None:
                self._send(self._pending)
                self._pending = None
            self._tick()
            return
        if "done" in ev:
            self._job_done(ev["done"])
            return
        if "error" in ev:
            self._last_error = ev["error"]
            self.set_phase("error", msg=ev["error"])
            return
        if "reels" in ev:
            self._reels = ev["reels"]
        if "cycles" in ev:
            self._cycles = ev["cycles"]
        if "recording" in ev:
            self.set_phase("recording", n=ev["recording"], of=ev["of"])
        if "snap" in ev:
            self.set_phase("snapping", n=ev["snap"], of=ev["of"])
            self._refresh_snap_count()
        if "phase" in ev:
            self.set_phase(ev["phase"], n=ev.get("countdown", ""))
        self._tick()

    def _job_done(self, kind):
        self.job = None
        self._started_at = None
        if self._last_error is None:
            self.set_phase("idle")
            if kind == "snap":
                self.statusBar().showMessage("Screenshots saved", 4000)
            if kind == "record":
                self.statusBar().showMessage("Recording saved", 4000)
        self._refresh_snap_count()
        self._update_buttons()
        self._tick()

    def _on_proc_error(self, err):
        if err == QProcess.FailedToStart:
            self._append_log("couldn't start the macro process")

    def _on_engine_finished(self, code, _status):
        if self._ebuf.strip():
            self._append_log(self._ebuf)
        self._ebuf = ""
        self.engine.deleteLater()
        self.engine, self.engine_ready = None, False
        self._pending = None
        if not self._closing:
            self._append_log("── the screen share closed; it opens again when you press Start ──")
        if self.job not in (None, "test"):
            if self._last_error is None:
                self._last_error = "the screen share closed"
                self.set_phase("error", msg="the screen share closed")
            self._job_done(self.job)
        self._tick()

    def _on_finished(self, code, _status):
        if self._buf.strip():
            self._append_log(self._buf)
        self._buf = ""
        self.proc.deleteLater()
        self.proc = None
        if self.job == "test":
            self._job_done("test")

    # ------------------------------------------------------------ helpers
    def set_phase(self, phase, **fmt):
        text, color = PHASES.get(phase, (phase.title(), "#7f8c8d"))
        try:
            text = text.format(**fmt)
        except (KeyError, IndexError):
            pass
        self.phase_label.setText(text)
        self.phase_label.setStyleSheet(f"color: {color};")

    def _tick(self):
        parts = []
        if self._started_at is not None and self.job == "run":
            s = int(time.monotonic() - self._started_at)
            parts.append(f"Running {s // 60:02d}:{s % 60:02d}")
        if self._cycles or self._reels:
            parts.append(f"{self._cycles} casts")
            parts.append(f"{self._reels} reels")
        if not parts and self.engine is not None and not self.engine_ready:
            parts.append("Getting the screen share ready…")
        self.detail_label.setText("  ·  ".join(parts) or "Press Start, then click into Fisch.")

    def _update_buttons(self):
        busy = self.job is not None
        self.start_btn.setText("Stop" if busy else "Start fishing")
        self.start_btn.setEnabled(not busy or self.job in ("run", "snap", "record"))
        self.snap_btn.setEnabled(not busy)
        self.rec_btn.setEnabled(not busy)
        self.test_btn.setEnabled(not busy)

    def _append_log(self, line):
        self.log_view.appendPlainText(line.rstrip())
        self.log_view.moveCursor(QTextCursor.End)

    def closeEvent(self, event):
        self.mouse.stop()
        if self.hotkey is not None:
            self.hotkey.close()
        self._closing = True
        for p in (self.proc, self.engine):
            if p is not None:
                p.terminate()   # the engine releases buttons and closes the share
                if not p.waitForFinished(3000):
                    p.kill()
        super().closeEvent(event)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("ReelTime")
    app.setDesktopFileName("dev.reeltime.ReelTime")
    from . import hotkey
    try:
        hotkey.ensure_desktop_file()   # keeps the app-menu entry and icon up to date
    except OSError:
        pass
    if hotkey.ICON_SRC.exists():
        # Drawn at real sizes: a bare SVG QIcon offers KDE no sizes, so the
        # taskbar ends up with a blank icon.
        svg = QIcon(str(hotkey.ICON_SRC))
        icon = QIcon()
        for size in (16, 22, 24, 32, 48, 64, 128, 256):
            icon.addPixmap(svg.pixmap(size, size))
        if not icon.isNull():
            app.setWindowIcon(icon)
    win = Window()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
