"""Screen capture on Wayland.

Uses the xdg-desktop-portal ScreenCast API (KDE shows its "share your screen"
dialog the first time), then reads the PipeWire stream through GStreamer.
The portal hands back a restore token, so after the first approval it
reconnects without asking again.
"""
import logging
import os
import secrets
import time
from pathlib import Path

import dbus
import numpy as np
from dbus.mainloop.glib import DBusGMainLoop

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")
from gi.repository import GLib, Gst, GstVideo  # noqa: E402

log = logging.getLogger(__name__)

PORTAL_BUS = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
SCREENCAST = "org.freedesktop.portal.ScreenCast"
REQUEST = "org.freedesktop.portal.Request"

SOURCE_MONITOR, SOURCE_WINDOW = 1, 2
CURSOR_HIDDEN = 1
PERSIST_UNTIL_REVOKED = 2

_config_home = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
APP_ID = "dev.reeltime.ReelTime"
TOKEN_FILE = _config_home / "reeltime" / "restore_token"


class CaptureError(RuntimeError):
    pass


class _Portal:
    """Talks to the ScreenCast portal and returns a PipeWire fd + node id."""

    def __init__(self):
        DBusGMainLoop(set_as_default=True)
        # A private connection that says it is ReelTime before any other portal
        # call, so KDE remembers the shared screen for ReelTime however it was
        # opened (app menu or a terminal).
        self.bus = dbus.SessionBus(private=True)
        obj = self.bus.get_object(PORTAL_BUS, PORTAL_PATH)
        try:
            dbus.Interface(obj, "org.freedesktop.host.portal.Registry").Register(
                APP_ID, dbus.Dictionary({}, signature="sv"))
        except dbus.DBusException:
            pass   # older portal, or already known: KDE works it out itself
        self.sc = dbus.Interface(obj, SCREENCAST)
        self.props = dbus.Interface(obj, "org.freedesktop.DBus.Properties")
        self.sender = self.bus.get_unique_name()[1:].replace(".", "_")
        self.session = None

    @staticmethod
    def _token():
        return "reeltime_" + secrets.token_hex(4)

    def _request(self, method: str, *args, options: dict, timeout_s: int = 180):
        """Call a portal method and wait for its Response signal."""
        token = self._token()
        options = dict(options, handle_token=token)
        path = f"/org/freedesktop/portal/desktop/request/{self.sender}/{token}"
        loop = GLib.MainLoop()
        result = {}

        def on_response(code, results):
            result["code"], result["results"] = int(code), results
            loop.quit()

        def on_timeout():
            result["timed_out"] = True
            loop.quit()
            return False

        match = self.bus.add_signal_receiver(
            on_response, signal_name="Response", dbus_interface=REQUEST,
            bus_name=PORTAL_BUS, path=path)
        timer = GLib.timeout_add_seconds(timeout_s, on_timeout)
        try:
            getattr(self.sc, method)(*args, dbus.Dictionary(options, signature="sv"))
            loop.run()
        finally:
            match.remove()
            if not result.get("timed_out"):
                GLib.source_remove(timer)
        code = result.get("code")
        if code is None:
            raise CaptureError(f"{method}: no answer from the portal (timed out)")
        if code == 1:
            raise CaptureError(f"{method}: you cancelled the screen-share dialog")
        if code != 0:
            raise CaptureError(f"{method}: portal error (code {code})")
        return result["results"]

    def open(self):
        available = int(self.props.Get(SCREENCAST, "AvailableSourceTypes"))
        cursors = int(self.props.Get(SCREENCAST, "AvailableCursorModes"))

        res = self._request("CreateSession", options={"session_handle_token": self._token()})
        self.session = dbus.ObjectPath(res["session_handle"])

        opts = {
            "types": dbus.UInt32((SOURCE_MONITOR | SOURCE_WINDOW) & available or SOURCE_MONITOR),
            "multiple": dbus.Boolean(False),
            "persist_mode": dbus.UInt32(PERSIST_UNTIL_REVOKED),
        }
        if cursors & CURSOR_HIDDEN:
            opts["cursor_mode"] = dbus.UInt32(CURSOR_HIDDEN)
        if TOKEN_FILE.exists():
            opts["restore_token"] = TOKEN_FILE.read_text().strip()
        self._request("SelectSources", self.session, options=opts)

        res = self._request("Start", self.session, "", options={})
        if "restore_token" in res:
            TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
            TOKEN_FILE.write_text(str(res["restore_token"]))
        streams = res.get("streams") or []
        if not streams:
            raise CaptureError("the portal returned no video stream")
        node_id, props = streams[0]
        size = tuple(int(v) for v in props.get("size", (0, 0)))

        fd = self.sc.OpenPipeWireRemote(self.session, dbus.Dictionary({}, signature="sv"))
        return fd.take(), int(node_id), size

    def close(self):
        if self.session is None:
            return
        try:
            obj = self.bus.get_object(PORTAL_BUS, self.session)
            dbus.Interface(obj, "org.freedesktop.portal.Session").Close()
        except dbus.DBusException:
            pass
        self.session = None


class ScreenCapture:
    """Live frames of the shared screen/window as RGB numpy arrays (H, W, 3)."""

    def __init__(self):
        self._portal = None
        self._pipeline = None
        self._sink = None
        self._gate = None
        self._dead = False
        self.last = None
        self._new_at = time.monotonic()   # when the last new picture came
        self._stuck_warned = False
        self.last_bgrx = None
        self.size = (0, 0)  # (width, height) of the latest frame

    def start(self, first_frame_timeout: float = 5.0):
        Gst.init(None)
        self._dead = False
        self._portal = _Portal()
        fd, node_id, size = self._portal.open()
        log.info("screen share started: PipeWire node %s, %sx%s", node_id, *size)
        self._pipeline = Gst.parse_launch(
            f"pipewiresrc name=src fd={fd} path={node_id} do-timestamp=true "
            f"keepalive-time=500 always-copy=true "
            f"! videoconvert ! video/x-raw,format=BGRx "
            f"! appsink name=sink max-buffers=1 drop=true sync=false")
        self._sink = self._pipeline.get_by_name("sink")
        # The app's engine keeps the share open while idle and drops frames
        # straight out of PipeWire meanwhile. A probe that drops only the frames
        # (not a valve element: with a valve, PipeWire stopped sending frames
        # once it had been closed, so a run saw one frozen picture).
        self._dropping = False
        self._gate = self._pipeline.get_by_name("src").get_static_pad("src")
        self._gate.add_probe(
            Gst.PadProbeType.BUFFER,
            lambda _pad, _info: Gst.PadProbeReturn.DROP if self._dropping else Gst.PadProbeReturn.OK)
        if self._pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            raise CaptureError("GStreamer could not start the PipeWire stream")
        if self.grab(timeout=first_frame_timeout) is None:
            raise CaptureError("no frames arrived from the screen share")
        return self

    def grab(self, timeout: float = 0.05):
        """Newest frame, or the previous one if nothing changed on screen."""
        sample = self._sink.emit("try-pull-sample", int(timeout * Gst.SECOND))
        if sample is None:
            if (self.last is not None and not self._stuck_warned
                    and time.monotonic() - self._new_at > 5.0):
                self._stuck_warned = True
                log.warning("the screen share has sent no new picture for 5s: the macro "
                            "is looking at a frozen screen (is Sober minimised?)")
            return self.last
        self._new_at = time.monotonic()
        if self._stuck_warned:
            self._stuck_warned = False
            log.info("the screen share is sending pictures again")
        info = GstVideo.VideoInfo.new_from_caps(sample.get_caps())
        w, h, stride = info.width, info.height, info.stride[0]
        buf = sample.get_buffer()
        ok, mapped = buf.map(Gst.MapFlags.READ)
        if not ok:
            return self.last
        try:
            raw = np.frombuffer(mapped.data, dtype=np.uint8, count=stride * h).copy()
            bgrx = raw.reshape(h, stride)[:, : w * 4].reshape(h, w, 4)
            # An RGB *view* (channels reversed, no copy): converting the whole
            # frame took ~19 ms per frame; this way only the pixels actually
            # looked at get converted, as they're read.
            self.last = bgrx[..., 2::-1]
            self.last_bgrx = bgrx  # same pixels, as captured (for the recorder)
        finally:
            buf.unmap(mapped)
        self.size = (w, h)
        return self.last

    def set_active(self, on: bool, first_frame_timeout: float = 3.0) -> bool:
        """Let frames through (on) or drop them cheaply (off). Turning it on waits
        for a fresh frame; False if none came (nothing moving on screen, or the
        stream died: see healthy())."""
        if self._gate is None:
            return False
        self._dropping = not on
        self._new_at, self._stuck_warned = time.monotonic(), False
        if not on:
            return True
        # Throw away the frame left waiting from before going idle.
        while self._sink.emit("try-pull-sample", 0) is not None:
            pass
        self.last = self.last_bgrx = None
        deadline = time.monotonic() + first_frame_timeout
        while time.monotonic() < deadline:
            if self.grab(timeout=0.1) is not None:
                return True
            if not self.healthy():
                return False
        return False

    def healthy(self) -> bool:
        """False once the stream reported an error or ended (e.g. the shared
        window was closed)."""
        if self._pipeline is None:
            return False
        if self._dead:
            return False
        bus = self._pipeline.get_bus()
        while (msg := bus.pop_filtered(Gst.MessageType.ERROR | Gst.MessageType.EOS)) is not None:
            if msg.type == Gst.MessageType.ERROR:
                err, _dbg = msg.parse_error()
                log.warning("screen share stream error: %s", err.message)
            else:
                log.warning("the screen share ended")
            self._dead = True
        return not self._dead

    def stop(self):
        if self._pipeline is not None:
            self._pipeline.set_state(Gst.State.NULL)
            self._pipeline = None
        if self._portal is not None:
            self._portal.close()
            self._portal = None

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()


def forget_saved_share():
    """Make the next start show the screen-share picker again."""
    TOKEN_FILE.unlink(missing_ok=True)
