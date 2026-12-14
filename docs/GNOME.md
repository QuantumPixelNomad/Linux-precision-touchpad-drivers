# GNOME Wayland (experimental)

This optional installation runs winptp in Windows mode for one local GNOME
account on the default seat. It uses the same touchpad engine as Plasma.
The Qt settings application and gestures-only mode remain Plasma-specific.

## Requirements

- GNOME Wayland with Mutter's separate trackball acceleration profile.
- systemd, logind, udev, uinput and Python 3.11 or newer.
- A touchpad with multitouch slots. The driver prefers a single internal
  pad. If several candidates remain, it leaves them alone.
- No trackball and the default GNOME **mouse** speed of zero. The touchpad
  must be enabled. Connecting a physical trackball pauses winptp.

On Fedora, install the Python dependencies with:

```sh
sudo dnf install python3-evdev python3-pyudev python3-gobject
```

## Install and run

Run these commands from the repository root as the desktop user. If you
previously installed the Plasma driver, disable both `winptp.service` and
`winptp-resume.service` first. The latter restarts the Plasma driver on
wake. Use only one installer at a time.

```sh
sudo ./packaging/gnome/install.sh
systemctl --user daemon-reload
systemctl --user enable --now winptp-gnome.service
```

The session starts at login. Lift your fingers from the pad to let the
driver take over. To switch back to the native touchpad at any time:

```sh
systemctl --user stop winptp-gnome.service
```

To change settings, edit `/etc/winptp/gnome.toml` and run
`systemctl --user restart winptp-gnome.service`. The primary display
scale determines `screen_dpi` at connection time. Restart after changing
the primary monitor or its scale.

Three fingers up open the overview, and horizontal swipes switch apps.
Four fingers up open the app grid, horizontal swipes change workspace,
and a four-finger tap opens notifications. The defaults assume standard
GNOME keyboard shortcuts.

## How the session works

The client temporarily selects flat acceleration for the trackball
device class. A udev rule tags only winptp's virtual pointer as a
trackball. This keeps Mutter from accelerating winptp's output again
while leaving mouse speed and acceleration settings alone. On normal
shutdown the client restores the previous profile. Changing this profile
manually stops the client until you restart it. After a forced kill,
check the trackball profile if it remains flat.

A systemd socket accepts one connection from the installing user. The
service checks the active seat with logind before opening the input and
virtual devices. The driver drops privileges to a temporary account
before processing input. It checks the seat again before grabbing the
pad and releases it on lock, disconnect or missed heartbeats.
When GNOME's disable-while-typing option is enabled, the existing daemon
reads physical keyboard events on that seat to detect typing. It does
not grab the keyboards or save the events.

For diagnostics, check both sides:

```sh
journalctl --user -u winptp-gnome.service -b
sudo journalctl -u 'winptp-gnome@*' -b
```

## Remove

```sh
systemctl --user disable --now winptp-gnome.service
sudo ./packaging/gnome/install.sh uninstall
systemctl --user daemon-reload
```

Removal preserves `/etc/winptp/gnome.toml`.
