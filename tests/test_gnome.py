"""GNOME control-flow tests without root, a desktop, or physical input."""
import os
import socket
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from winptp.gnome import REQUEST, client

try:
    from winptp.gnome import driver
except ModuleNotFoundError as exc:
    if exc.name != "evdev":
        raise
    driver = None


def node(number, virtual=False, **properties):
    class Device(dict):
        device_node = f"/dev/input/event{number}"
        sys_name = f"event{number}"
        sys_path = "/sys/devices/virtual/input" if virtual else "/sys/devices/pci"

    return Device(properties)


class Profile:
    def __init__(self, value=None):
        self.value = value

    def get_user_value(self, key):
        return self.value

    def get_string(self, key):
        return self.value or "default"

    def set_string(self, key, value):
        self.value = value
        return True

    def reset(self, key):
        self.value = None

    set_value = set_string


class DesktopTest(unittest.TestCase):
    def test_primary_monitor(self):
        monitors = [(0, 0, 1, 0, False), (100, 0, 1.25, 0, True)]
        self.assertEqual(client.display_scale(monitors), 1.25)
        with self.assertRaises(RuntimeError):
            client.display_scale([])

    def test_profile_after_interruption(self):
        for previous in (None, "adaptive", "flat"):
            settings = Profile(previous)
            with self.assertRaises(InterruptedError), client.flat_profile(settings, Mock()):
                self.assertEqual(settings.value, "flat")
                raise InterruptedError
            self.assertEqual(settings.value, previous)

    def test_preserve_edits(self):
        settings = Profile()
        with client.flat_profile(settings, Mock()):
            settings.set_string(client.PROFILE, "adaptive")
        self.assertEqual(settings.value, "adaptive")

    def test_lock_releases_profile(self):
        desktop = Mock(trackball=Profile())
        desktop.preferences.return_value = (1.25, True)
        desktop.enabled.side_effect = [True, False]
        desktop.trackball_added.return_value = False
        left, right = socket.socketpair()
        with left, right, patch.object(client.select, "select", return_value=([], [], [])):
            right.sendall(b"R")
            client.connect(desktop, left)
            self.assertEqual(right.recv(32), REQUEST.pack(1.25, True) + b"G")
            self.assertIsNone(desktop.trackball.value)

    def test_trackball_hotplug_ignores_virtual_pointer_and_other_seats(self):
        desktop = Mock()
        virtual = node(1, virtual=True, ID_INPUT_TRACKBALL="1")
        other = node(2, ID_SEAT="seat1", ID_INPUT_TRACKBALL="1")
        physical = node(3, ID_INPUT_TRACKBALL="1")
        virtual.action = other.action = physical.action = "add"
        desktop.monitor.poll.side_effect = [virtual, other, None, physical]
        self.assertFalse(client.Desktop.trackball_added(desktop))
        self.assertTrue(client.Desktop.trackball_added(desktop))

    def test_trackball_hotplug_restores_profile(self):
        desktop = Mock(trackball=Profile("adaptive"))
        desktop.preferences.return_value = (1.0, True)
        desktop.trackball_added.side_effect = [False, True]
        left, right = socket.socketpair()
        with left, right, patch.object(client.select, "select", return_value=([], [], [])):
            right.sendall(b"R")
            self.assertTrue(client.connect(desktop, left))
            self.assertEqual(right.recv(32), REQUEST.pack(1.0, True) + b"G")
        self.assertEqual(desktop.trackball.value, "adaptive")

    def test_user_profile_edit_stops_retries(self):
        desktop = Mock(trackball=Profile())
        desktop.preferences.return_value = (1.0, False)
        desktop.trackball_added.return_value = False

        def edit(*args):
            desktop.trackball.set_string(client.PROFILE, "adaptive")
            return [], [], []

        left, right = socket.socketpair()
        with left, right, patch.object(client.select, "select", side_effect=edit):
            right.sendall(b"R")
            self.assertFalse(client.connect(desktop, left))
        self.assertEqual(desktop.trackball.value, "adaptive")

    def test_no_settings_change_if_driver_exits(self):
        desktop = Mock()
        desktop.preferences.return_value = (1.0, False)
        left, right = socket.socketpair()
        with left, right:
            right.shutdown(socket.SHUT_WR)
            client.connect(desktop, left)
        desktop.trackball.set_string.assert_not_called()


@unittest.skipIf(driver is None, "python3-evdev missing")
class DriverTest(unittest.TestCase):
    def test_internal_device_and_keyboards(self):
        nodes = [
            node(1, ID_INPUT_TOUCHPAD="1", ID_INPUT_TOUCHPAD_INTEGRATION="external"),
            node(2, ID_INPUT_TOUCHPAD="1", ID_INPUT_TOUCHPAD_INTEGRATION="internal"),
            node(3, virtual=True, ID_INPUT_TOUCHPAD="1"),
            node(4, ID_INPUT_KEYBOARD="1"),
            node(5, ID_INPUT_KEYBOARD="1", ID_SEAT="seat1"),
            node(6, virtual=True, ID_INPUT_KEYBOARD="1"),
        ]
        self.assertEqual(driver.devices(nodes), (nodes[1].device_node, [nodes[3].device_node]))

    def test_unknown_ambiguous_and_trackball(self):
        pad = node(1, ID_INPUT_TOUCHPAD="1")
        self.assertEqual(driver.devices([pad]), (pad.device_node, []))
        for nodes in ([], [pad, node(2, ID_INPUT_TOUCHPAD="1")],
                      [pad, node(3, ID_INPUT_TRACKBALL="1")]):
            with self.assertRaises(RuntimeError):
                driver.devices(nodes)

    def test_disconnect_and_timeout(self):
        left, right = socket.socketpair()
        with left, right:
            session = driver.Session(left, os.getuid(), None, [])
            session.deadline = time.monotonic() + 1
            self.assertEqual(session.wait([], 0), [])
            session.deadline = time.monotonic() - 1
            self.assertIsNone(session.wait([], None))
            session.deadline = time.monotonic() + 1
            right.shutdown(socket.SHUT_WR)
            self.assertIsNone(session.wait([], None))

    def test_late_heartbeat_cannot_revive_session(self):
        left, right = socket.socketpair()
        with left, right, patch.object(driver.time, "monotonic", side_effect=[1, 3]):
            session = driver.Session(left, os.getuid(), None, [])
            session.deadline = 2
            right.sendall(b".")
            self.assertIsNone(session.wait([], None))

    def test_session_switch(self):
        left, right = socket.socketpair()
        with left, right, patch.object(driver, "active_session", return_value=False):
            session = driver.Session(left, os.getuid(), None, [])
            session.deadline = time.monotonic() + 1
            right.sendall(b".")
            self.assertIsNone(session.wait([], 1))

    def test_peer_and_request_validation(self):
        left, right = socket.socketpair()
        with left, right, patch.dict(sys.modules, {"pyudev": Mock()}):
            with self.assertRaises(PermissionError):
                driver.serve(left, os.getuid() + 1, None)
            right.sendall(REQUEST.pack(float("nan"), False))
            with self.assertRaises(ValueError):
                driver.serve(left, os.getuid(), None)

    def test_session_switch_while_waiting_for_lift(self):
        udev = Mock()
        udev.Devices.from_device_file.return_value = {"ID_INPUT_TRACKBALL": "1"}
        pad = Mock(fd=12)
        pad.active_keys.side_effect = [[driver.e.BTN_TOUCH], []]
        left, right = socket.socketpair()
        with (left, right, patch.dict(sys.modules, {"pyudev": udev}),
              patch.object(driver, "drop_privileges"),
              patch.object(driver, "active_session", side_effect=[True, False]),
              patch.object(driver.select, "select", return_value=([], [], []))):
            session = driver.Session(left, os.getuid(), pad, [])
            right.sendall(b"G")
            self.assertFalse(session.ready(Mock(), Mock()))
            self.assertEqual(pad.active_keys.call_count, 2)

    def test_session_uses_daemon_and_releases_pad(self):
        # Exercise the real daemon loop and socket protocol with fake devices.
        pad = Mock(fd=12, path="pad", name="pad")
        e = driver.e
        pad.input_props.return_value = []
        pad.active_keys.return_value = []
        pad.capabilities.return_value = {e.EV_ABS: [
            e.ABS_MT_SLOT, e.ABS_MT_TRACKING_ID, e.ABS_MT_POSITION_X, e.ABS_MT_POSITION_Y]}
        pad.absinfo.return_value = SimpleNamespace(min=0, max=1000, resolution=10, value=0)
        udev = Mock()
        udev.Context.return_value.list_devices.return_value = [
            node(1, ID_INPUT_TOUCHPAD="1"), node(2, ID_INPUT_KEYBOARD="1")]
        udev.Devices.from_device_file.return_value = {"ID_INPUT_TRACKBALL": "1"}
        config = Path(__file__).resolve().parents[1] / "packaging/gnome/gnome.toml"
        left, right = socket.socketpair()
        with (left, right, patch.dict(sys.modules, {"pyudev": udev}),
              patch.object(driver, "drop_privileges") as drop,
              patch.object(driver, "active_session", return_value=True),
              patch.object(driver.evdev, "InputDevice", return_value=pad),
              patch.object(driver.daemon, "PinchPad"),
              patch.object(driver.daemon, "Output") as output,
              patch.object(driver.daemon, "find_keyboards", return_value=[]) as kbds,
              patch.object(driver.select, "select", side_effect=[([], [], []), ([left], [], [])])):
            right.sendall(REQUEST.pack(1.25, False) + b"G")
            right.shutdown(socket.SHUT_WR)
            self.assertEqual(driver.serve(left, os.getuid(), config), 0)
            self.assertEqual(right.recv(1), b"R")
        drop.assert_called_once_with()
        kbds.assert_called_once_with([])
        pad.grab.assert_called_once_with()
        pad.ungrab.assert_called_once_with()
        pad.close.assert_called_once_with()
        output.return_value.close.assert_called_once_with()
