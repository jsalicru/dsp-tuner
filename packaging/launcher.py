import os
import sys

if getattr(sys, "frozen", False) and sys.platform.startswith("linux"):
    # The Linux build ships its own PortAudio. sounddevice looks it up with
    # ctypes.util.find_library, which doesn't search the app's folder.
    import ctypes.util

    _bundled = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(sys.executable)), "libportaudio.so.2")
    _orig = ctypes.util.find_library

    def _find_library(name):
        if name == "portaudio" and os.path.exists(_bundled):
            return _bundled
        return _orig(name)

    ctypes.util.find_library = _find_library

from dsptuner.gui.app import main

sys.exit(main())
