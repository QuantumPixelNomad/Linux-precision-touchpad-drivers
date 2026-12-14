"""Own GNOME settings for the lifetime of a single driver connection."""

import logging
import os
import select
import signal
import socket
import time
from contextlib import contextmanager

from . import REQUEST, TIMEOUT

log = logging.getLogger(__name__)
SOCKET = "/run/winptp/gnome.sock"
PROFILE = "accel-profile"


@contextmanager
def flat_profile(settings, sync):
    """Preserve an unset key and respect edits made while winptp runs."""
    previous = settings.get_user_value(PROFILE)
    try:
        if not settings.set_string(PROFILE, "flat"):
            raise RuntimeError("GNOME trackball settings are locked")
        sync()
        if settings.get_string(PROFILE) != "flat":
            raise RuntimeError("GNOME did not apply flat acceleration")
        yield
    finally:
        if settings.get_string(PROFILE) == "flat":
            if previous is None:
                settings.reset(PROFILE)
            else:
                settings.set_value(PROFILE, previous)
            sync()


def display_scale(monitors):
    """Use the primary logical monitor's scale, including fractional scaling."""
    for _, _, scale, _, primary, *_ in monitors:
        if primary:
            return scale
    raise RuntimeError("No primary display")


class Desktop:
    def __init__(self):
        import pyudev
        from gi.repository import Gio, GLib

        self.devices = pyudev.Context()
        self.monitor = pyudev.Monitor.from_netlink(self.devices)
        self.monitor.filter_by(subsystem="input")
        self.monitor.start()
        self.context = GLib.MainContext.default()
        self.sync = Gio.Settings.sync
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.mouse = Gio.Settings.new("org.gnome.desktop.peripherals.mouse")
        self.pad = Gio.Settings.new("org.gnome.desktop.peripherals.touchpad")
        self.trackball = Gio.Settings.new("org.gnome.desktop.peripherals.trackball")

    def call(self, name, method):
        from gi.repository import Gio

        return self.bus.call_sync(
            name, "/" + name.replace(".", "/"), name, method, None, None,
            Gio.DBusCallFlags.NONE, 1500, None).unpack()

    def enabled(self):
        while self.context.pending():
            self.context.iteration(False)
        # Mutter uses the mouse speed even with a separate trackball profile.
        return (self.pad.get_string("send-events") == "enabled"
                and self.mouse.get_double("speed") == 0
                and not self.call("org.gnome.ScreenSaver", "GetActive")[0])

    def trackball_present(self):
        return any(dev.get("ID_SEAT", "seat0") == "seat0"
                   for dev in self.devices.list_devices(subsystem="input", ID_INPUT_TRACKBALL="1"))

    def trackball_added(self):
        # The virtual pointer itself carries the trackball tag.
        while (dev := self.monitor.poll(timeout=0)) is not None:
            if (dev.action in ("add", "change") and dev.get("ID_SEAT", "seat0") == "seat0"
                    and dev.get("ID_INPUT_TRACKBALL") == "1"
                    and not dev.sys_path.startswith("/sys/devices/virtual/")):
                return True
        return False

    def preferences(self):
        state = self.call("org.gnome.Mutter.DisplayConfig", "GetCurrentState")
        return display_scale(state[2]), self.pad.get_boolean("disable-while-typing")


def connect(desktop, channel):
    """Run one session. Return whether to retry when the channel closes."""
    scale, typing = desktop.preferences()
    channel.settimeout(TIMEOUT + 3)
    channel.sendall(REQUEST.pack(scale, typing))
    if channel.recv(1) != b"R" or not desktop.enabled() or desktop.trackball_added():
        return True
    with flat_profile(desktop.trackball, desktop.sync):
        channel.sendall(b"G")
        while not select.select([channel], [], [], 0.5)[0]:
            enabled = desktop.enabled()
            if desktop.trackball.get_string(PROFILE) != "flat":
                # A retry would immediately overwrite the user's new profile.
                log.info("Trackball profile changed, stopping winptp")
                return False
            if (not enabled or desktop.trackball_added()
                    or desktop.pad.get_boolean("disable-while-typing") != typing):
                return True
            channel.sendall(b".")
    return True


def main():
    from gi.repository import GLib

    def stop(*_):
        raise KeyboardInterrupt

    if "GNOME" not in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":"):
        return
    signal.signal(signal.SIGTERM, stop)
    desktop = Desktop()
    last_error = None
    while True:
        try:
            if desktop.enabled() and not desktop.trackball_present():
                with socket.socket(socket.AF_UNIX) as channel:
                    channel.settimeout(TIMEOUT)
                    channel.connect(SOCKET)
                    if not connect(desktop, channel):
                        return
                    last_error = None
        except (OSError, RuntimeError, GLib.Error) as exc:
            if str(exc) != last_error:
                log.warning("Waiting for GNOME: %s", exc)
                last_error = str(exc)
        time.sleep(2)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
