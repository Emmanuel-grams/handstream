"""Runtime hook of the installed app: stands in for pytun_pmd3, which build.ps1 leaves out.

pytun_pmd3 makes a kernel network adapter with Wintun, whose DLL carries a driver and needs an
administrator. Handstream never uses it: it reaches the phone through pymobiledevice3's userspace
tunnel, which needs neither. pymobiledevice3 still imports the name, so it gets this.
"""

import sys
import types


class TunTapDevice:
    def __init__(self, *args, **kwargs):
        raise OSError("A kernel tunnel adapter is not part of Handstream; it uses a userspace tunnel instead.")


_module = types.ModuleType("pytun_pmd3")
_module.TunTapDevice = TunTapDevice
sys.modules["pytun_pmd3"] = _module
