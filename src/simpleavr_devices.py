"""
simpleavr_devices.py - AVR and SAM device data from Microchip/Atmel device packs (no Qt).

A device pack (.atpack, "DFP") holds per device an ATDF file (memories, registers with
bit fields, interrupts, fuses, programming interfaces), the compiler support files
(gcc/dev/<device>: specs, crt, libdevice) and the headers (include/avr/io*.h).

Packs are looked up in:
  * Atmel Studio 7 / Microchip Studio:  <Studio>/packs/<vendor>/<pack>/<version>
  * MPLAB XC8:                          <xc8>/dfp            (one pack, older)
  * SimpleAVR's own folder:             <app>/packs/<vendor>.<pack>/<version>
Per pack name the newest version wins; for a device found in several packs the pack with
the newest version of that device family wins.

SAM (ARM Cortex-M) packs keep a device's files per series: <pack>/<series>/{atdf, include,
gcc/system_*.c, gcc/gcc/startup_*.c and *_flash.ld}, or without the series folder.
"""

import glob
import io
import json
import os
import re
import urllib.request
import xml.etree.ElementTree as ET
import shutil
import zipfile

STUDIO_PACK_DIRS = [r"C:\Program Files (x86)\Atmel\Studio\7.0\packs",
                    r"C:\Program Files\Atmel\Studio\7.0\packs",
                    r"C:\Program Files (x86)\Microchip\Studio\7.0\packs",
                    r"C:\Program Files\Microchip\Studio\7.0\packs"]
XC8_GLOB = [r"C:\Program Files (x86)\Microchip\xc8\v*\dfp", r"C:\Program Files\Microchip\xc8\v*\dfp"]

PACK_SERVER = "https://packs.download.microchip.com/"
AVR_PACKS = ["ATmega_DFP", "ATtiny_DFP", "AVR-Dx_DFP", "AVR-Ex_DFP", "AVR-Lx_DFP",
             "AVR-Sx_DFP", "ATautomotive_DFP",
             "XMEGAA_DFP", "XMEGAB_DFP", "XMEGAC_DFP", "XMEGAD_DFP", "XMEGAE_DFP"]

# atprogram tool names (-t) and the interfaces they speak
TOOLS = {
    "avrdragon": ("AVR Dragon", {"isp", "jtag", "debugwire", "pdi", "hvpp", "hvsp"}),
    "atmelice": ("Atmel-ICE", {"isp", "jtag", "debugwire", "pdi", "updi", "tpi", "awire",
                               "swd"}),
    "pickit4": ("MPLAB PICkit 4", {"isp", "jtag", "debugwire", "pdi", "updi", "tpi", "swd"}),
    "snap": ("MPLAB Snap", {"isp", "jtag", "debugwire", "pdi", "updi", "tpi", "swd"}),
    "powerdebugger": ("Power Debugger", {"isp", "jtag", "debugwire", "pdi", "updi", "tpi",
                                         "swd"}),
    "jtagice3": ("JTAGICE3", {"isp", "jtag", "debugwire", "pdi", "swd"}),
    "jtagicemkii": ("JTAGICE mkII", {"isp", "jtag", "debugwire", "pdi"}),
    "avrispmk2": ("AVRISP mkII", {"isp", "pdi", "tpi"}),
    "stk500": ("STK500", {"isp", "hvpp", "hvsp"}),
    "stk600": ("STK600", {"isp", "pdi", "tpi", "hvpp", "hvsp", "updi"}),
    "nedbg": ("Curiosity Nano (nEDBG)", {"updi", "isp"}),
    "edbg": ("EDBG (Xplained, Arduino Zero)", {"isp", "jtag", "debugwire", "pdi", "updi",
                                                 "tpi", "swd"}),
    "medbg": ("mEDBG (Xplained Mini)", {"isp", "debugwire", "updi"}),
}
# ATDF interface type -> atprogram interface name
IFACE = {"isp": "isp", "jtag": "jtag", "megajtag": "jtag", "xmegajtag": "jtag", "dw": "debugwire", "pdi": "pdi", "updi": "updi",
         "tpi": "tpi", "hvpp": "hvpp", "hvsp": "hvsp", "awire": "awire", "swd": "swd",
         "samjtag": "jtag"}

# device categories (the order of the lists)
CATEGORIES = ["megaAVR (ATmega)", "tinyAVR (ATtiny)", "AVR Dx", "AVR Ex", "XMEGA", "AT90",
              "Automotive AVR (ATA)", "SAM D", "SAM C", "SAM L", "SAM E", "SAM S / V", "SAM G",
              "SAM R", "SAM 3", "SAM 4", "SAM other"]


def category(name):
    """The category of a device name, e.g. 'tinyAVR (ATtiny)' or 'SAM D'."""
    n = name.upper()
    if n.startswith("ATMEGA"):
        return "megaAVR (ATmega)"
    if n.startswith("ATTINY"):
        return "tinyAVR (ATtiny)"
    if n.startswith("ATXMEGA"):
        return "XMEGA"
    m = re.match(r"AVR\d+([A-Z])", n)
    if m:
        return "AVR Ex" if m.group(1) == "E" else "AVR Dx"
    if n.startswith("AT90"):
        return "AT90"
    m = re.match(r"(?:AT)?SAM([A-Z0-9])", n)
    if m:
        c = m.group(1)
        return {"D": "SAM D", "C": "SAM C", "L": "SAM L", "E": "SAM E", "S": "SAM S / V",
                "V": "SAM S / V", "G": "SAM G", "R": "SAM R", "3": "SAM 3",
                "4": "SAM 4"}.get(c, "SAM other")
    if n.startswith("ATA"):
        return "Automotive AVR (ATA)"
    return "SAM other" if "SAM" in n or n.startswith("ATBTLC") else "AT90"


def is_sam(name):
    return category(name).startswith("SAM")


def _int(v, default=0):
    try:
        return int(v, 0)
    except (TypeError, ValueError):
        return default


def _version_key(v):
    return tuple(int(x) if x.isdigit() else 0 for x in re.split(r"[.\-]", v))


class Pack:
    def __init__(self, name, version, path, source):
        self.name = name            # e.g. ATmega_DFP
        self.version = version
        self.path = path            # folder with atdf/, gcc/, include/
        self.source = source        # "studio", "xc8", "simpleavr"

    def atdf_files(self):
        return glob.glob(os.path.join(self.path, "atdf", "*.atdf")) + \
            glob.glob(os.path.join(self.path, "*", "atdf", "*.atdf"))     # SAM: per series

    def __repr__(self):
        return f"Pack({self.name} {self.version} {self.source})"


class FuseField:
    def __init__(self, name, caption, mask, values):
        self.name = name
        self.caption = caption
        self.mask = mask
        self.values = values        # [(caption, value)] (value already shifted into mask)


class FuseReg:
    def __init__(self, name, offset, initval, fields):
        self.name = name
        self.offset = offset
        self.initval = initval
        self.fields = fields


class Device:
    """Everything SimpleAVR needs from an ATDF file."""

    def __init__(self, atdf, pack):
        self.atdf = atdf
        self.pack = pack
        root = ET.parse(atdf).getroot()
        dev = root.find("devices/device")
        self.name = dev.get("name")
        self.mmcu = self.name.lower()
        self.arch = dev.get("architecture", "AVR8")         # AVR8, AVR8X, AVR8L, AVR8_XMEGA,
        self.family = dev.get("family", "")                 # CORTEX-M0PLUS, CORTEX-M4, ...
        self.series = dev.get("series", "")
        self.is_arm = self.arch.upper().startswith(("CORTEX", "ARM"))
        self.base_dir = os.path.dirname(os.path.dirname(atdf))     # atdf/.. (SAM: series)
        self.flash_size = 0
        self.flash_page = 0
        self.eeprom_size = 0
        self.data_size = 0
        self.sram_start = 0
        self.sram_size = 0
        self.io_size = 0
        self.mapped_flash = None    # (data start, size) of the program memory window
        self.eeprom_data_start = None
        self.fuse_count = 0
        self.lock_count = 0
        self.flash_start = 0
        for sp in dev.iter("address-space"):
            sid = sp.get("id") or sp.get("name")
            size = _int(sp.get("size"))
            if sid == "base" and self.is_arm:               # one address space on ARM
                for seg in sp.iter("memory-segment"):
                    t, st, sz = seg.get("type"), _int(seg.get("start")), _int(seg.get("size"))
                    if t == "flash" and not self.flash_size:
                        self.flash_start, self.flash_size = st, sz
                        self.flash_page = _int(seg.get("pagesize"))
                    elif t == "ram" and sz > self.sram_size:
                        self.sram_start, self.sram_size = st, sz
                self.data_size = self.sram_start + self.sram_size
            elif sid == "prog":
                self.flash_size = size
                for seg in sp.iter("memory-segment"):
                    if seg.get("type") == "flash" and not self.flash_page:
                        self.flash_page = _int(seg.get("pagesize"))
            elif sid == "data":
                self.data_size = _int(sp.get("start")) + size
                for seg in sp.iter("memory-segment"):
                    t, st, sz = seg.get("type"), _int(seg.get("start")), _int(seg.get("size"))
                    nm = seg.get("name", "")
                    if t == "ram" and not seg.get("external") == "true" and \
                            nm in ("IRAM", "INTERNAL_SRAM", "SRAM") or \
                            (t == "ram" and not self.sram_size):
                        self.sram_start, self.sram_size = st, sz
                    elif t == "io":
                        self.io_size = max(self.io_size, st + sz)
                    elif t == "eeprom":
                        self.eeprom_data_start = st         # AVR8X: EEPROM in data space
                    elif nm == "MAPPED_PROGMEM" or t == "flash":
                        self.mapped_flash = (st, sz)
                self.data_size = max(self.data_size, self.sram_start + self.sram_size)
            elif sid == "eeprom":
                self.eeprom_size = size
            elif sid == "fuses":
                self.fuse_count = size
            elif sid == "lockbits":
                self.lock_count = size
        if self.arch == "AVR8X" and not self.eeprom_size:
            for seg in dev.iter("memory-segment"):
                if seg.get("type") == "eeprom":
                    self.eeprom_size = _int(seg.get("size"))
        # interfaces
        self.interfaces = [IFACE.get(i.get("type", "").lower(), i.get("type", "").lower())
                           for i in dev.iter("interface")]
        # signature
        self.signature = []
        for pg in dev.iter("property-group"):
            if pg.get("name") == "SIGNATURES":
                for p in pg:
                    m = re.match(r"SIGNATURE(\d)", p.get("name", ""))
                    if m:
                        self.signature.append((int(m.group(1)), _int(p.get("value"))))
        self.signature = [v for _, v in sorted(self.signature)]
        # modules: register groups by name, value groups
        modules = {}
        for mod in root.iter("module"):
            if mod.find("register-group") is not None and mod.get("caption") is not None \
                    or mod.find("register-group/register") is not None:
                modules[mod.get("name")] = mod
        # instances -> registers with absolute addresses
        self.registers = {}         # name -> (address, size)
        self.reg_caption = {}
        self.bitfields = {}         # name -> (address, mask)   (first wins)
        self.peripherals = []       # instance names
        self.reg_init = {}          # address -> reset value (byte)
        self.reg_rw = {}            # address -> 'R', 'W' or 'RW' (ATDF)
        self.signals = []           # (instance, group, index, pad), e.g. ("EXINT", "INT", 0, "PD2")
        self.fuses = []
        self.lockbits = []
        for mod in dev.iter("module"):
            mname = mod.get("name")
            for inst in mod.findall("instance"):
                iname = inst.get("name")
                self.peripherals.append(iname)
                for sig in inst.iter("signal"):
                    idx = sig.get("index")
                    self.signals.append((iname, sig.get("group", ""),
                                         int(idx) if idx and idx.isdigit() else None,
                                         sig.get("pad", "")))
                for rg in inst.findall("register-group"):
                    space = rg.get("address-space", "data")
                    base = _int(rg.get("offset"))
                    group_name = rg.get("name-in-module") or rg.get("name")
                    mdef = modules.get(mname)
                    if mdef is None:
                        continue
                    group = None
                    for g in mdef.findall("register-group"):
                        if g.get("name") == group_name:
                            group = g
                            break
                    if group is None:
                        continue
                    if space == "fuses" or (space == "data" and mname == "FUSE"):
                        self.fuses = self._fuse_regs(group, mdef)   # AVR8X: data space
                        continue
                    if space == "lockbits" or (space == "data" and mname == "LOCKBIT"):
                        self.lockbits = self._fuse_regs(group, mdef)
                        continue
                    if self.is_arm and space == "base":
                        space = "data"
                    if space != "data":
                        continue
                    xmega = self.arch in ("AVR8X", "AVR8_XMEGA") or self.is_arm
                    if self.is_arm:
                        self._arm_group(mdef, group, base, iname)
                        continue
                    for reg in group.iter("register"):
                        rname = reg.get("name")
                        addr = base + _int(reg.get("offset"))
                        size = _int(reg.get("size"), 1)
                        if reg.get("modes") and "SINGLE" not in reg.get("modes") and \
                                "TWOWIRE" not in reg.get("modes") and \
                                reg.get("modes") not in ("DEFAULT",):
                            key = None                  # other modes: not mapped
                        else:
                            key = f"{iname}.{rname}" if xmega else rname
                        if key is None:
                            continue
                        self.registers.setdefault(key, (addr, size))
                        for i in range(size):
                            self.reg_rw.setdefault(addr + i, reg.get("rw", "RW"))
                        if reg.get("initval") is not None:
                            iv = _int(reg.get("initval"))
                            for i in range(size):
                                self.reg_init.setdefault(addr + i, (iv >> (8 * i)) & 0xFF)
                        self.reg_caption.setdefault(key, reg.get("caption", ""))
                        for bf in reg.findall("bitfield"):
                            bname = f"{key}.{bf.get('name')}" if xmega else bf.get("name")
                            self.bitfields.setdefault(bname, (addr, _int(bf.get("mask"))))
        # interrupts
        self.interrupts = []        # (index, name)
        for it in dev.iter("interrupt"):
            idx = _int(it.get("index"))
            name = it.get("name", "")
            inst = it.get("module-instance")
            if inst:
                name = f"{inst}_{name}"
            self.interrupts.append((idx, name))
        self.vector_words = 2 if self.flash_size > 8192 else 1
        if self.arch == "AVR8X":
            self.vector_words = 2 if self.flash_size > 8192 else 1

    def _arm_group(self, mdef, group, base, prefix, depth=0):
        """Registers of an ARM peripheral (32-bit words; nested groups such as PORT.GROUP[0]
        are expanded)."""
        for el in group:
            if el.tag == "register":
                count = _int(el.get("count"), 1) if el.get("count") else 1
                size = _int(el.get("size"), 4)
                for i in range(min(count, 64)):
                    addr = base + _int(el.get("offset")) + i * size
                    key = f"{prefix}.{el.get('name')}" + (f"[{i}]" if count > 1 else "")
                    if key in self.registers:
                        continue
                    self.registers[key] = (addr, size)
                    self.reg_caption[key] = el.get("caption", "")
                    for j in range(size):
                        self.reg_rw.setdefault(addr + j, el.get("rw", "RW"))
                    if el.get("initval") is not None:
                        iv = _int(el.get("initval"))
                        for j in range(size):
                            self.reg_init.setdefault(addr + j, (iv >> (8 * j)) & 0xFF)
                    for bf in el.findall("bitfield"):
                        self.bitfields.setdefault(f"{key}.{bf.get('name')}",
                                                  (addr, _int(bf.get("mask"))))
            elif el.tag == "register-group" and depth < 3:
                sub = None
                for g in mdef.findall("register-group"):
                    if g.get("name") == (el.get("name-in-module") or el.get("name")):
                        sub = g
                        break
                if sub is None:
                    continue
                count = _int(el.get("count"), 1) if el.get("count") else 1
                step = _int(el.get("size"), 0)
                for i in range(min(count, 16)):
                    self._arm_group(mdef, sub, base + _int(el.get("offset")) + i * step,
                                    f"{prefix}.{el.get('name')}" + (f"[{i}]" if count > 1
                                                                    else ""), depth + 1)

    def _fuse_regs(self, group, mdef):
        vgroups = {vg.get("name"): vg for vg in mdef.findall("value-group")}
        regs = []
        for reg in group.findall("register"):
            fields = []
            for bf in reg.findall("bitfield"):
                mask = _int(bf.get("mask"))
                shift = (mask & -mask).bit_length() - 1
                vals = []
                vg = vgroups.get(bf.get("values"))
                if vg is not None:
                    for v in vg.findall("value"):
                        vals.append((v.get("caption") or v.get("name"),
                                     (_int(v.get("value")) << shift) & mask))
                fields.append(FuseField(bf.get("name"), bf.get("caption", ""), mask, vals))
            regs.append(FuseReg(reg.get("name"), _int(reg.get("offset")),
                                _int(reg.get("initval"), 0xFF), fields))
        regs.sort(key=lambda r: r.offset)
        return regs

    # ── queries ──────────────────────────────────────────────────────────
    def reg(self, *names):
        """Data address of the first register of these names that exists, or None."""
        for n in names:
            r = self.registers.get(n)
            if r is not None:
                return r[0]
        return None

    def bit(self, *names):
        """(address, mask) of the first bit field of these names that exists, or None."""
        for n in names:
            b = self.bitfields.get(n)
            if b is not None:
                return b
        return None

    def vector(self, *names):
        """Vector number of the first interrupt of these names, or None."""
        table = {n: i for i, n in self.interrupts}
        for n in names:
            if n in table:
                return table[n]
        return None

    def pads(self, group):
        """{index: pad} of a signal group over all instances, e.g. pads("PCINT")."""
        return {i: p for _, g, i, p in self.signals if g == group and i is not None}

    @property
    def xmega(self):
        return self.arch in ("AVR8X", "AVR8_XMEGA")

    @property
    def cpu(self):
        """gcc's -mcpu for an ARM device: CORTEX-M0PLUS -> cortex-m0plus."""
        return self.arch.lower() if self.is_arm else ""

    @property
    def category(self):
        return category(self.name)

    def gcc_dev_dir(self):
        if self.is_arm:
            return ""
        p = os.path.join(self.pack.path, "gcc", "dev", self.mmcu)
        if os.path.isdir(p):
            return p
        return xc8_gcc_dev(self)        # a pack with XC8's files only (AVR-Sx)

    def include_dir(self):
        p = os.path.join(self.base_dir if self.is_arm else self.pack.path, "include")
        return p if os.path.isdir(p) else ""

    def define(self):
        """The device macro of the SAM headers: ATSAMD21G18A -> __SAMD21G18A__."""
        n = self.name.upper()
        return "__" + (n[2:] if n.startswith("AT") else n) + "__"

    def _best(self, files):
        """Of the pack's per-device or per-series files, the one that fits the device."""
        if not files:
            return ""
        key = self.name.lower()
        key = key[2:] if key.startswith("at") else key

        def score(p):
            b = os.path.basename(p).lower()
            b = re.sub(r"^(startup_|system_)", "", os.path.splitext(b)[0]).replace("_flash", "")
            return (key.startswith(b), len(os.path.commonprefix([key, b])), -len(b))
        return max(files, key=score)

    def arm_files(self):
        """(startup .c, system .c, flash linker script) of a SAM device from its pack."""
        g = os.path.join(self.base_dir, "gcc")
        startup = self._best(glob.glob(os.path.join(g, "gcc", "startup_*.c")) +
                             glob.glob(os.path.join(g, "startup_*.c")))
        system = self._best(glob.glob(os.path.join(g, "system_*.c")))
        key = self.name.lower()[2:] if self.name.lower().startswith("at") else self.name.lower()
        ld = os.path.join(g, "gcc", key + "_flash.ld")
        if not os.path.isfile(ld):
            ld = self._best(glob.glob(os.path.join(g, "gcc", "*_flash.ld")))
        return startup, system, ld

    def summary(self):
        kb = lambda n: f"{n // 1024} KB" if n >= 1024 and n % 1024 == 0 else f"{n} B"
        if self.is_arm:
            core = self.arch.replace("CORTEX-", "Cortex-").replace("PLUS", "+")
            return (f"{self.name}: {core}, flash {kb(self.flash_size)}, SRAM "
                    f"{kb(self.sram_size)}, {', '.join(dict.fromkeys(self.interfaces)).upper()}")
        return (f"{self.name}: flash {kb(self.flash_size)}, SRAM {kb(self.sram_size)}, "
                f"EEPROM {kb(self.eeprom_size)}, {', '.join(self.interfaces).upper()}")


class DeviceDB:
    """All devices of all installed packs (the ATDF files are parsed when asked for)."""

    def __init__(self, app_pack_dir, extra_dirs=()):
        self.app_pack_dir = app_pack_dir
        self.extra_dirs = list(extra_dirs)
        self.refresh()

    def refresh(self):
        self.packs = self._find_packs()
        self.index = {}             # lower name -> (display name, Pack, atdf path)
        # weaker sources first so that better ones overwrite: XC8's bundle, Studio, own
        rank = {"xc8": 0, "studio": 1, "simpleavr": 2}
        for pack in sorted(self.packs, key=lambda p: (rank.get(p.source, 1),
                                                       _version_key(p.version))):
            for f in pack.atdf_files():
                name = os.path.splitext(os.path.basename(f))[0]
                self.index[name.lower()] = (name, pack, f)
        self._cache = {}

    def _find_packs(self):
        found = {}

        def add(name, version, path, source):
            if not name.upper().startswith(("AT", "AVR", "XMEGA", "XC8", "SAM")):
                return                              # UC3 (AVR32): no compiler here
            if not os.path.isdir(os.path.join(path, "atdf")) and \
                    not glob.glob(os.path.join(path, "*", "atdf")):
                return
            key = (name, source)
            old = found.get(key)
            if old is None or _version_key(version) > _version_key(old.version):
                found[key] = Pack(name, version, path, source)

        for base in STUDIO_PACK_DIRS + self.extra_dirs:
            for vend in glob.glob(os.path.join(base, "*")):
                for pdir in glob.glob(os.path.join(vend, "*")):
                    for vdir in glob.glob(os.path.join(pdir, "*")):
                        add(os.path.basename(pdir), os.path.basename(vdir), vdir, "studio")
        for pat in XC8_GLOB:
            for d in glob.glob(pat):
                m = re.search(r"v(\d+\.\d+)", d)
                add("XC8_DFP", m.group(1) if m else "0", d, "xc8")
        if self.app_pack_dir and os.path.isdir(self.app_pack_dir):
            for pdir in glob.glob(os.path.join(self.app_pack_dir, "*")):
                for vdir in glob.glob(os.path.join(pdir, "*")):
                    name = os.path.basename(pdir).split(".", 1)[-1]
                    add(name, os.path.basename(vdir), vdir, "simpleavr")
        # per pack name keep the newest version over all sources
        best = {}
        for p in found.values():
            o = best.get(p.name)
            if o is None or _version_key(p.version) > _version_key(o.version):
                best[p.name] = p
        return list(best.values())

    def names(self, category_name=None):
        names = sorted((v[0] for v in self.index.values()), key=lambda n: n.lower())
        if category_name:
            names = [n for n in names if category(n) == category_name]
        return names

    def categories(self):
        """[(category, number of devices)] of the installed devices, in CATEGORIES order."""
        count = {}
        for v in self.index.values():
            c = category(v[0])
            count[c] = count.get(c, 0) + 1
        return [(c, count[c]) for c in CATEGORIES if c in count]

    def get(self, name):
        if not name:
            return None
        key = name.lower()
        if key in self._cache:
            return self._cache[key]
        entry = self.index.get(key)
        if entry is None:
            return None
        try:
            dev = Device(entry[2], entry[1])
        except (OSError, ET.ParseError, AttributeError):
            dev = None
        self._cache[key] = dev
        return dev


# ── avr-gcc device files for packs that carry only XC8's ─────────────────────
_XC8_SPECS = """\
# made by SimpleAVR from the XC8 files of {pack} (the pack has no gcc/dev)

*avrlibc_startfile:
	crt{mmcu}.o%s

*avrlibc_devicelib:
	%{{!nodevicelib:-l{mmcu}}}

*cc1_n_flash:
	%{{!mn-flash=*:-mn-flash={nflash}}}

*cc1_rmw:
	%{{mrmw}}

*cc1_errata_skip:
	%{{!mskip-bug: -mno-skip-bug}}

*cc1_absdata:
	%{{mabsdata}}

*asm_arch:
	-mmcu={arch}

*asm_relax:
	%{{mrelax:--mlink-relax}}

*asm_rmw:
	%{{mrmw}}

*asm_gccisr:
	%{{!mno-gas-isr-prologues: -mgcc-isr}}

*asm_errata_skip:
	%{{!mskip-bug: -mno-skip-bug}}

*link_pmem_wrap:
	{wrap}

*link_relax:
	%{{mrelax:--relax}}

*link_arch:
	%{{mmcu=*:-m%*}}

*link_data_start:
	%{{!Tdata:-Tdata 0x{data:X}}}

*link_text_start:


*self_spec:
	%<mmcu=* -mmcu={arch} %<mshort-calls %<msp8

*cpp:
	-D__AVR_{upper}__ -D__AVR_DEVICE_NAME__={mmcu} -D__AVR_DEV_LIB_NAME__={mmcu}
{rodata}"""


def xc8_gcc_dev(dev):
    """A gcc/dev/<device> folder (specs, crt, device library) made from a pack's XC8 files
    (xc8/avr/lib/<arch>/), for packs without gcc/dev such as AVR-Sx_DFP. Kept in the pack
    when it is writable, else in the user's cache. '' when the pack has no XC8 files."""
    m = dev.mmcu
    hits = glob.glob(os.path.join(dev.pack.path, "xc8", "avr", "lib", "*", f"crt{m}.o"))
    if not hits:
        return ""
    src = os.path.dirname(hits[0])
    arch = os.path.basename(src)
    roots = [os.path.join(dev.pack.path, "gcc", "dev"),
             os.path.join(os.environ.get("LOCALAPPDATA") or
                          os.path.join(os.path.expanduser("~"), ".cache"),
                          "SimpleAVR", "gcc_dev", f"{dev.pack.name}.{dev.pack.version}")]
    mapped = dev.mapped_flash[0] if dev.mapped_flash else 0
    text = _XC8_SPECS.format(
        pack=f"{dev.pack.name} {dev.pack.version}", mmcu=m, upper=dev.name.upper(), arch=arch,
        nflash=max(1, -(-dev.flash_size // 65536)), data=0x800000 + dev.sram_start,
        wrap=(f"%{{mpmem-wrap-around: --pmem-wrap-around={dev.flash_size // 1024}k}}"
              if dev.flash_size in (8192, 16384, 32768, 65536) else ""),
        rodata=("\n%rename link old_link\n\n*link:\n\t%(old_link)--defsym="
                f"__RODATA_PM_OFFSET__=0x{mapped:X}\n" if arch == "avrxmega3" and mapped else ""))
    for root in roots:
        d = os.path.join(root, m)
        try:
            os.makedirs(os.path.join(d, "device-specs"), exist_ok=True)
            os.makedirs(os.path.join(d, arch), exist_ok=True)
            spec = os.path.join(d, "device-specs", f"specs-{m}")
            if not os.path.exists(spec) or open(spec).read() != text:
                with open(spec, "w", newline="\n") as f:
                    f.write(text)
            for name in (f"crt{m}.o", f"lib{m}.a"):
                a, b = os.path.join(src, name), os.path.join(d, arch, name)
                if os.path.exists(a) and (not os.path.exists(b) or
                                          os.path.getsize(a) != os.path.getsize(b)):
                    shutil.copyfile(a, b)
            return d
        except OSError:
            continue
    return ""


# ── pack download / install ──────────────────────────────────────────────────
def read_pdsc(data):
    """(vendor, name, latest version) from a .pdsc text."""
    root = ET.fromstring(data)
    vendor = (root.findtext("vendor") or "Microchip").strip()
    name = (root.findtext("name") or "").strip()
    versions = [r.get("version") for r in root.iter("release") if r.get("version")]
    versions.sort(key=_version_key)
    return vendor, name, versions[-1] if versions else ""


def install_atpack(path_or_bytes, app_pack_dir):
    """Unpack an .atpack (zip) into <app_pack_dir>/<vendor>.<name>/<version>. Returns the
    folder."""
    data = path_or_bytes if isinstance(path_or_bytes, bytes) else open(path_or_bytes,
                                                                       "rb").read()
    zf = zipfile.ZipFile(io.BytesIO(data))
    pdsc = [n for n in zf.namelist() if n.lower().endswith(".pdsc") and "/" not in n]
    if not pdsc:
        raise ValueError("not a device pack (no .pdsc file)")
    vendor, name, version = read_pdsc(zf.read(pdsc[0]))
    if not name or not version:
        raise ValueError("the pack description has no name or version")
    dest = os.path.join(app_pack_dir, f"{vendor}.{name}", version)
    os.makedirs(dest, exist_ok=True)
    root = os.path.realpath(dest)
    for member in zf.infolist():
        target = os.path.realpath(os.path.join(dest, member.filename))
        if not target.startswith(root + os.sep) and target != root:
            raise ValueError(f"unsafe path in pack: {member.filename}")
    zf.extractall(dest)
    return dest


def latest_pack_version(name, timeout=30):
    """Newest version of a Microchip pack (reads its .pdsc from the pack server)."""
    url = f"{PACK_SERVER}Microchip.{name}.pdsc"
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return read_pdsc(r.read())[2]


def download_pack(name, version, timeout=300):
    url = f"{PACK_SERVER}Microchip.{name}.{version}.atpack"
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read()


# ── compiler support for a device ────────────────────────────────────────────
def toolchain_knows(toolchain_dir, mmcu):
    """True when avr-gcc has built-in support (a specs file) for the device."""
    if not toolchain_dir:
        return False
    base = os.path.dirname(toolchain_dir)       # .../avr8-gnu-toolchain
    return bool(glob.glob(os.path.join(base, "lib", "gcc", "avr", "*", "device-specs",
                                       f"specs-{mmcu}")))


def device_json(dev):
    """A short description (tests, debugging)."""
    return json.dumps({"name": dev.name, "arch": dev.arch, "flash": dev.flash_size,
                       "sram": [dev.sram_start, dev.sram_size], "eeprom": dev.eeprom_size,
                       "interfaces": dev.interfaces, "fuses": [f.name for f in dev.fuses],
                       "vectors": len(dev.interrupts), "pack": dev.pack.name + " " +
                       dev.pack.version})
