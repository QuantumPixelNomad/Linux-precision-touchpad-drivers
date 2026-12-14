"""Run the existing daemon for one active, local GNOME session.

The systemd socket is private to the installing user. The client can supply
only the display scale and typing preference, never paths or input events.
"""

import math
import os
import pwd
import select
import socket
import struct
import sys
import time
from contextlib import closing

import evdev
from evdev import ecodes as e

from .. import daemon
from . import REQUEST, TIMEOUT


def devices(nodes):
    """Select a unique internal pad and physical keyboards on the default seat."""
    pads, internal, keyboards = [], [], []
    for node in nodes:
        if (not node.device_node or not node.sys_name.startswith("event")
                or node.get("ID_SEAT", "seat0") != "seat0"):
            continue
        if node.get("ID_INPUT_TRACKBALL") == "1":
            raise RuntimeError("GNOME's trackball profile is already in use")
        if node.sys_path.startswith("/sys/devices/virtual/"):
            continue
        if node.get("ID_INPUT_TOUCHPAD") == "1":
            pads.append(node.device_node)
            if node.get("ID_INPUT_TOUCHPAD_INTEGRATION") == "internal":
                internal.append(node.device_node)
        elif node.get("ID_INPUT_KEYBOARD") == "1":
            keyboards.append(node.device_node)
    candidates = internal or pads
    if len(candidates) != 1:
        raise RuntimeError("Expected one unambiguous touchpad on seat0")
    return candidates[0], keyboards


def active_session(uid):
    """Check logind independently of the desktop client's lock notification."""
    from gi.repository import Gio, GLib

    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM)

    def properties(path, interface):
        return bus.call_sync(
            "org.freedesktop.login1", path, "org.freedesktop.DBus.Properties",
            "GetAll", GLib.Variant("(s)", ("org.freedesktop.login1." + interface,)),
            None, Gio.DBusCallFlags.NONE, 1000, None).unpack()[0]

    _, path = properties("/org/freedesktop/login1/seat/seat0", "Seat")["ActiveSession"]
    if path == "/":
        return False
    session = properties(path, "Session")
    return (session["User"][0] == uid and session["Type"] == "wayland"
            and session["Active"] and session["Class"] == "user"
            and not session["LockedHint"] and not session["Remote"])


def drop_privileges():
    """systemd allocates the user. Open evdev and uinput before switching."""
    account = pwd.getpwnam("winptp-session")
    if not account.pw_uid or not account.pw_gid:
        raise PermissionError("Expected a dedicated unprivileged account")
    os.setgroups([])
    os.setresgid(account.pw_gid, account.pw_gid, account.pw_gid)
    os.setresuid(account.pw_uid, account.pw_uid, account.pw_uid)


class Session:
    def __init__(self, channel, uid, pad, keyboard_paths):
        self.channel = channel
        self.uid = uid
        self.pad = pad
        self.keyboard_paths = keyboard_paths
        self.deadline = 0

    def ready(self, pointer, reader):
        """Only take over once udev has tagged the pointer and fingers are up."""
        drop_privileges()
        if not active_session(self.uid):
            return False
        if pointer.device is None:
            raise RuntimeError("Cannot identify the virtual pointer")
        import pyudev

        context = pyudev.Context()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            node = pyudev.Devices.from_device_file(context, pointer.device.path)
            if node.get("ID_INPUT_TRACKBALL") == "1":
                break
            time.sleep(0.05)
        else:
            raise RuntimeError("Missing winptp GNOME udev rule")

        # Do not carry touches made during setup into a new gesture.
        self.channel.sendall(b"R")
        if self.channel.recv(1) != b"G":
            return False
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if select.select([self.pad.fd], [], [], 0.08)[0]:
                list(self.pad.read())
            elif not {e.BTN_TOUCH, e.BTN_LEFT}.intersection(self.pad.active_keys()):
                # The seat may have changed while waiting for fingers to lift.
                if not active_session(self.uid):
                    return False
                reader.slot = self.pad.absinfo(e.ABS_MT_SLOT).value
                self.deadline = time.monotonic() + TIMEOUT
                return True
        return False

    def wait(self, fds, timeout):
        """Keep the engine's timer deadline. None ends the input loop."""
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            return None
        delay = remaining if timeout is None else min(remaining, timeout)
        ready, _, _ = select.select([self.channel, *fds], [], [], delay)
        if time.monotonic() >= self.deadline:
            return None
        if self.channel in ready:
            ready.remove(self.channel)
            if self.channel.recv(1) != b"." or not active_session(self.uid):
                return None
            self.deadline = time.monotonic() + TIMEOUT
        return ready


def serve(channel, uid, config_path):
    import pyudev

    creds = channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
    if struct.unpack("3i", creds)[1] != uid:
        raise PermissionError("Unexpected socket peer")
    channel.settimeout(TIMEOUT)
    request = bytearray()
    while len(request) < REQUEST.size:
        part = channel.recv(REQUEST.size - len(request))
        if not part:
            return 0
        request.extend(part)
    scale, typing = REQUEST.unpack(request)
    if not math.isfinite(scale) or not 1 <= scale <= 4:
        raise ValueError("Invalid display scale")
    cfg = daemon.load_config(config_path)
    if cfg.mode != "windows":
        raise ValueError("The GNOME session supports Windows mode only")
    cfg.screen_dpi = 96 * scale
    path, keyboards = devices(pyudev.Context().list_devices(subsystem="input"))
    with closing(evdev.InputDevice(path)) as pad:
        axes = pad.capabilities(absinfo=False).get(e.EV_ABS, ())
        required = {e.ABS_MT_SLOT, e.ABS_MT_TRACKING_ID, e.ABS_MT_POSITION_X, e.ABS_MT_POSITION_Y}
        if not required.issubset(axes) or e.INPUT_PROP_DIRECT in pad.input_props():
            raise RuntimeError("Expected an indirect multitouch device")
        session = Session(channel, uid, pad, keyboards if typing else [])
        return daemon.run(cfg, session=session)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--check-session"]:
        sys.exit(0 if active_session(int(sys.argv[2])) else 1)
    with socket.socket(fileno=0) as connection:
        try:
            sys.exit(serve(connection, int(sys.argv[1]), "/etc/winptp/gnome.toml"))
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
