"""
simpleavr_openocd.py - OpenOCD as the GDB server for SAM (ARM Cortex-M) devices (no Qt).

The probe is a CMSIS-DAP one: Atmel-ICE, Power Debugger, the EDBG of the Xplained boards
and of the Arduino Zero (programming port), MPLAB PICkit 4 / Snap in CMSIS-DAP mode.
OpenOCD comes with Arduino's SAMD board package (Arduino15/packages/arduino/tools/openocd)
or from PATH. arm-none-eabi-gdb connects to its gdb port (through SimpleAVR's relay).
"""

import glob
import os
import re
import shutil
import socket

# device (without AT) -> OpenOCD target script
_TARGETS = [
    (r"SAM(D0|D1|D2|DA1|C2|L2|R2|HA1)", "at91samdXX.cfg"),
    (r"SAM(D5|E5)", "atsame5x.cfg"),
    (r"SAM3[AX]", "at91sam3ax_8x.cfg"),
    (r"SAM3N", "at91sam3nXX.cfg"),
    (r"SAM3S", "at91sam3sXX.cfg"),
    (r"SAM3U", "at91sam3uxx.cfg"),
    (r"SAM4S", "at91sam4sXX.cfg"),
    (r"SAM4L", "at91sam4lXX.cfg"),
    (r"SAM4C", "at91sam4cXXX.cfg"),
    (r"SAM4[EN]", "at91sam4XXX.cfg"),
    (r"SAMG5", "at91samg5x.cfg"),
    (r"SAM[ESV]7", "atsamv.cfg"),
    (r"SAML1", "atsaml1x.cfg"),
]


def find_openocd():
    """(openocd executable, its scripts folder), or ("", "")."""
    cands = []
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        cands += sorted(glob.glob(os.path.join(local, "Arduino15", "packages", "arduino",
                                               "tools", "openocd", "*", "bin",
                                               "openocd.exe")), reverse=True)
    w = shutil.which("openocd")
    if w:
        cands.append(w)
    for exe in cands:
        root = os.path.dirname(os.path.dirname(exe))
        for sc in (os.path.join(root, "share", "openocd", "scripts"),
                   os.path.join(root, "scripts")):
            if os.path.isdir(sc):
                return exe, sc
    return "", ""


def _chip(dev):
    n = dev.name.lower()
    return n[2:] if n.startswith("at") else n


def target_config(dev):
    """The target script for a device ('at91samdXX.cfg'), '' when none fits."""
    n = _chip(dev).upper()
    for rx, cfg in _TARGETS:
        if re.match(rx, n):
            return cfg
    return ""


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _probe(scripts, serial, probe):
    if probe == "ftdidbg":                      # the FtdiDebugger (FT2232H channel A)
        import simpleavr_ftdidbg as fdbg
        a = []
        for c in fdbg.openocd_interface(serial):
            a += ["-c", c]
        return a
    a = ["-f", "interface/cmsis-dap.cfg"]
    if serial:
        a += ["-c", f"cmsis_dap_serial {serial}"]
    return a


def argv(dev, exe, scripts, port, serial="", probe="cmsis"):
    """The command line: the probe (CMSIS-DAP or the FtdiDebugger), the device's target
    script, gdb on port."""
    a = [exe, "-s", scripts] + _probe(scripts, serial, probe)
    a += ["-c", f"set CHIPNAME {_chip(dev)}", "-f", f"target/{target_config(dev)}",
          "-c", f"gdb_port {port}", "-c", "telnet_port disabled", "-c", "tcl_port disabled"]
    return a


def program_argv(dev, exe, scripts, image, serial="", probe="cmsis"):
    """Program, verify and reset (OpenOCD's program command), then exit."""
    img = image.replace("\\", "/")
    return ([exe, "-s", scripts] + _probe(scripts, serial, probe) +
            ["-c", f"set CHIPNAME {_chip(dev)}", "-f", f"target/{target_config(dev)}",
             "-c", "gdb_port disabled", "-c", "telnet_port disabled", "-c",
             "tcl_port disabled", "-c", f"program {{{img}}} verify reset exit"])


def check(dev):
    """'' when OpenOCD can debug the device here, else why not."""
    exe, scripts = find_openocd()
    if not exe:
        return ("OpenOCD was not found. It comes with Arduino's SAMD board package "
                "(Arduino IDE > Boards Manager > Arduino SAMD Boards), or put openocd on "
                "the PATH.")
    cfg = target_config(dev)
    if not cfg or not os.path.isfile(os.path.join(scripts, "target", cfg)):
        return (f"This OpenOCD ({exe}) has no target script for the {dev.name}"
                + (f" ({cfg})" if cfg else "") + ". Use a newer OpenOCD or another GDB "
                "server (target 'GDB server').")
    return ""
