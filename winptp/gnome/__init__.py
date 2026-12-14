"""Optional GNOME Wayland integration. Plasma does not import this package."""

import struct

REQUEST = struct.Struct("!d?")  # display scale and disable-while-typing
TIMEOUT = 3.0
