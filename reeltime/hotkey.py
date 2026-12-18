"""Global start/stop hotkey through KDE's shortcut system (the xdg-desktop-portal
GlobalShortcuts portal).

On Wayland an app can't see keys pressed in other windows (Fisch has focus while
you fish), so ReelTime asks KDE for a shortcut instead. KDE shows its own dialog
the first time to pick the key, remembers it, and tells ReelTime whenever it's
pressed, while ReelTime stays in the background.

For a side mouse button: in System Settings -> Mouse, map the extra button to the
same key once.

Everything here is asynchronous (dbus-python on the GLib main loop, which Qt's
event loop runs too), so the ReelTime window never freezes.
"""
import logging
import secrets
import sys
from pathlib import Path

import dbus
from dbus.mainloop.glib import DBusGMainLoop

log = logging.getLogger(__name__)

APP_ID = "dev.reeltime.ReelTime"
SHORTCUT_ID = "toggle-fishing"
DEFAULT_TRIGGER = "F8"

PORTAL_BUS = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
GS = "org.freedesktop.portal.GlobalShortcuts"
REQUEST = "org.freedesktop.portal.Request"
REGISTRY = "org.freedesktop.host.portal.Registry"

PROJECT_DIR = Path(__file__).resolve().parent.parent
DESKTOP_FILE = Path.home() / ".local/share/applications" / f"{APP_ID}.desktop"


ICON_SRC = PROJECT_DIR / "reeltime" / "data" / "icon.svg"
ICON_PNGS = PROJECT_DIR / "reeltime" / "data" / "icons"     # 16.png … 256.png
# A name of its own (not the app id): Plasma remembers names it once failed to
# find, and the menu wants a themed icon name with PNGs, like other apps use.
ICON_NAME = "reeltime-fishhook"
_ICON_DIR = Path.home() / ".local/share/icons/hicolor"


def _write_if_changed(path: Path, data: bytes):
    if not path.exists() or path.read_bytes() != data:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def ensure_desktop_file():
    """KDE identifies apps by a .desktop file; ReelTime isn't installed as a
    package, so write a small one. It also puts ReelTime in the app menu
    (Games, or search "ReelTime" / "Fisch"), where it can be pinned."""
    icon = "applications-games"
    try:
        pngs = sorted(ICON_PNGS.glob("*.png"))
        for png in pngs:
            n = png.stem
            _write_if_changed(_ICON_DIR / f"{n}x{n}" / "apps" / f"{ICON_NAME}.png", png.read_bytes())
        if ICON_SRC.exists():
            _write_if_changed(_ICON_DIR / "scalable" / "apps" / f"{ICON_NAME}.svg", ICON_SRC.read_bytes())
        if pngs:
            icon = ICON_NAME
    except OSError:
        pass
    text = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=ReelTime\n"
        "GenericName=Fisch macro\n"
        "Comment=Fisch macro for Sober\n"
        f"Exec={sys.executable} -m reeltime gui\n"
        f"Path={PROJECT_DIR}\n"
        f"Icon={icon}\n"
        "Terminal=false\n"
        "StartupNotify=true\n"
        "Categories=Game;\n"
        "Keywords=Fisch;Roblox;Sober;fishing;macro;\n"
    )
    _write_if_changed(DESKTOP_FILE, text.encode())


class GlobalHotkey:
    """Calls on_pressed() when the start/stop shortcut is pressed anywhere.

    on_status(text) gets short human-readable updates ("F8", "not set", errors).
    """

    def __init__(self, on_pressed, on_status=lambda text: None):
        self.on_pressed = on_pressed
        self.on_status = on_status
        self.bus = None
        self.gs = None
        self.session = None
        self.trigger = None

    # --- setup ---------------------------------------------------------------
    def start(self, preferred=DEFAULT_TRIGGER):
        try:
            ensure_desktop_file()
            DBusGMainLoop(set_as_default=True)
            # A private connection: the app id must be registered before any
            # other portal call on it.
            self.bus = dbus.SessionBus(private=True)
            portal = self.bus.get_object(PORTAL_BUS, PORTAL_PATH)
            try:
                dbus.Interface(portal, REGISTRY).Register(APP_ID, dbus.Dictionary({}, signature="sv"))
            except dbus.DBusException as ex:
                log.debug("host app registry not available: %s", ex)
            self.gs = dbus.Interface(portal, GS)
            self.bus.add_signal_receiver(self._on_activated, signal_name="Activated",
                                         dbus_interface=GS, bus_name=PORTAL_BUS,
                                         path=PORTAL_PATH)
            self.bus.add_signal_receiver(self._on_changed, signal_name="ShortcutsChanged",
                                         dbus_interface=GS, bus_name=PORTAL_BUS,
                                         path=PORTAL_PATH)
        except dbus.DBusException as ex:
            self.on_status(f"unavailable ({ex.get_dbus_message() or ex})")
            return
        self._preferred = preferred
        self._request("CreateSession", [], {"session_handle_token": self._token()},
                      self._on_session)

    def _on_session(self, code, results):
        if code != 0:
            self.on_status("unavailable (KDE refused the shortcut session)")
            return
        self.session = str(results["session_handle"])
        shortcuts = dbus.Array([dbus.Struct((SHORTCUT_ID, dbus.Dictionary({
            "description": "Start / stop fishing (ReelTime)",
            "preferred_trigger": self._preferred,
        }, signature="sv")))], signature="(sa{sv})")
        self._request("BindShortcuts", [dbus.ObjectPath(self.session), shortcuts, ""], {},
                      self._on_bound)

    def _on_bound(self, code, results):
        if code == 1:
            self.on_status("not set (dialog cancelled)")
            return
        if code != 0:
            self.on_status("unavailable (KDE couldn't bind it)")
            return
        self._show(results.get("shortcuts", []))

    def configure(self):
        """Open KDE's dialog to change the key."""
        if self.gs is None or self.session is None:
            return False
        try:
            self.gs.ConfigureShortcuts(dbus.ObjectPath(self.session), "",
                                       dbus.Dictionary({}, signature="sv"))
            return True
        except dbus.DBusException as ex:
            log.warning("couldn't open KDE's shortcut settings: %s", ex)
            return False

    def close(self):
        if self.bus is not None and self.session is not None:
            try:
                self.bus.get_object(PORTAL_BUS, self.session).Close(
                    dbus_interface="org.freedesktop.portal.Session")
            except dbus.DBusException:
                pass
        if self.bus is not None:
            self.bus.close()
            self.bus = None

    # --- signals -------------------------------------------------------------
    def _on_activated(self, session, shortcut_id, timestamp, options):
        if str(session) == self.session and str(shortcut_id) == SHORTCUT_ID:
            self.on_pressed()

    def _on_changed(self, session, shortcuts):
        if str(session) == self.session:
            self._show(shortcuts)

    def _show(self, shortcuts):
        for sid, props in shortcuts:
            if str(sid) == SHORTCUT_ID:
                self.trigger = str(props.get("trigger_description", "")) or None
        self.on_status(self.trigger or "not set")

    # --- portal requests -------------------------------------------------------
    @staticmethod
    def _token():
        return "reeltime_" + secrets.token_hex(6)

    def _request(self, method, args, options, callback):
        token = self._token()
        sender = self.bus.get_unique_name()[1:].replace(".", "_")
        path = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"
        match = None

        def on_response(code, results):
            match.remove()
            callback(int(code), results)

        def on_error(ex):
            match.remove()
            log.warning("%s failed: %s", method, ex)
            self.on_status(f"unavailable ({method} failed)")

        match = self.bus.add_signal_receiver(on_response, signal_name="Response",
                                             dbus_interface=REQUEST, bus_name=PORTAL_BUS,
                                             path=path)
        getattr(self.gs, method)(*args, dbus.Dictionary(dict(options, handle_token=token),
                                                        signature="sv"),
                                 reply_handler=lambda *_: None, error_handler=on_error)
