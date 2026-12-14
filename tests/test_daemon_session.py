"""Device ownership and shutdown without a compositor or a real evdev node."""
import unittest
from unittest.mock import Mock, patch

from winptp.engine import Config

try:
    from winptp import daemon
except ModuleNotFoundError as exc:
    if exc.name != "evdev":
        raise
    daemon = None


@unittest.skipIf(daemon is None, "python3-evdev missing")
class SessionTest(unittest.TestCase):
    def setUp(self):
        self.session = Mock(keyboard_paths=[])
        self.session.pad.fd = 10
        self.session.wait.return_value = None
        self.out = Mock()

    def run_session(self):
        with (patch.object(daemon, "TouchpadReader") as reader,
              patch.object(daemon, "Output", return_value=self.out),
              patch.object(daemon.evdev, "list_devices", side_effect=AssertionError)):
            reader.return_value.width_mm = 100
            reader.return_value.height_mm = 60
            return daemon.run(Config(pinch_native=False), session=self.session)

    def test_decline_before_grab(self):
        self.session.ready.return_value = False
        self.assertEqual(self.run_session(), 0)
        self.session.pad.grab.assert_not_called()
        self.session.pad.ungrab.assert_not_called()
        self.out.close.assert_called_once_with()

    def test_failed_grab_closes_output(self):
        self.session.pad.grab.side_effect = OSError("busy")
        with self.assertRaises(OSError):
            self.run_session()
        self.session.pad.ungrab.assert_not_called()
        self.out.close.assert_called_once_with()

    def test_keyboard_setup_failure_closes_output(self):
        with (patch.object(daemon, "find_keyboards", side_effect=OSError("device gone")),
              self.assertRaises(OSError)):
            self.run_session()
        self.session.pad.grab.assert_not_called()
        self.out.close.assert_called_once_with()

    def test_wait_failure_releases_devices(self):
        keyboard = Mock(fd=11)
        self.session.wait.side_effect = OSError("disconnected")
        with (patch.object(daemon, "find_keyboards", return_value=[keyboard]),
              self.assertRaises(OSError)):
            self.run_session()
        self.session.pad.ungrab.assert_called_once_with()
        keyboard.close.assert_called_once_with()
        self.out.close.assert_called_once_with()

    def test_disconnect_releases_grab(self):
        self.assertEqual(self.run_session(), 0)
        self.session.pad.grab.assert_called_once_with()
        self.session.pad.ungrab.assert_called_once_with()
        self.out.close.assert_called_once_with()
