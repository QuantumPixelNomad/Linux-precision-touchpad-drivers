#!/bin/sh
# Run from the target user's session with sudo. Keep the Plasma install separate.
set -eu
umask 022
cd "$(dirname "$0")"
prefix=/opt/winptp-gnome
system=/etc/systemd/system
user=/etc/systemd/user
rules=/etc/udev/rules.d/89-winptp-gnome.rules
modules=/etc/modules-load.d/winptp-gnome.conf
uid=${SUDO_UID:?Run with sudo from your GNOME account}
test "$(id -u)" -eq 0
test "$uid" -gt 0
if [ ! -f "$prefix/.installed" ]; then
    for target in "$prefix" "$rules" "$modules" "$system/winptp-gnome.socket" \
        "$system/winptp-gnome@.service" "$user/winptp-gnome.service"; do
        if [ -e "$target" ] || [ -L "$target" ]; then
            echo "Refusing to replace an existing file: $target" >&2
            exit 1
        fi
    done
fi

case "${1:-install}" in
    uninstall)
        test -f "$prefix/.installed"
        systemctl disable --now winptp-gnome.socket
        rm -f "$system/winptp-gnome.socket" "$system/winptp-gnome@.service" \
            "$user/winptp-gnome.service" "$rules" "$modules"
        rm -rf "$prefix"
        systemctl daemon-reload
        udevadm control --reload
        exit 0
        ;;
    install) ;;
    *) echo "Usage: $0 [install|uninstall]" >&2; exit 2 ;;
esac

for unit in winptp.service winptp-resume.service; do
    if systemctl is-active --quiet "$unit" || systemctl is-enabled --quiet "$unit" 2>/dev/null; then
        echo "Disable $unit before installing GNOME support." >&2
        exit 1
    fi
done
/usr/bin/python3 -I -c 'import evdev, pyudev, tomllib; from gi.repository import Gio'
modprobe uinput
install -d "$prefix/winptp/gnome" /etc/winptp "$user" /etc/udev/rules.d /etc/modules-load.d
touch "$prefix/.installed"
install -m 644 ../../winptp/__init__.py ../../winptp/daemon.py ../../winptp/engine.py "$prefix/winptp/"
install -m 644 ../../winptp/gnome/*.py "$prefix/winptp/gnome/"
if [ ! -e /etc/winptp/gnome.toml ]; then
    install -m 644 gnome.toml /etc/winptp/
fi
for file in "$system/winptp-gnome.socket" "$system/winptp-gnome@.service" "$user/winptp-gnome.service"; do
    sed "s/@UID@/$uid/g" "${file##*/}" > "$file"
done
install -m 644 89-winptp-gnome.rules "$rules"
echo uinput > "$modules"
udevadm control --reload
systemctl daemon-reload
systemctl enable winptp-gnome.socket
systemctl restart winptp-gnome.socket
