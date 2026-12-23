"""
simpleavr_dragon.py - debugWIRE debugging with the AVR Dragon (JTAGICE mkII protocol over
USB), served to avr-gdb as a GDB server. No AVaRICE and no Atmel Studio backend needed.

Layers:
  UsbLink         the Dragon on USB (WinUSB driver, pyusb + libusb), bulk EP 0x02 / 0x82
  Jtag2           frames (0x1B, seq, size, 0x0E, body, CRC16), commands, events
  device_descriptor()  the 298-byte mkII device descriptor (AVaRICE tables, or made from
                  the ATDF for other debugWIRE parts)
  DwTarget        connect, program the flash (changed pages only), registers, memory,
                  run control, software breakpoints (sent only before a Go)
  DwGdbServer     the RSP side for avr-gdb (shares the packet code of the simulator's server)
  SimDragonLink   a Dragon made of the simulator, for tests without hardware

The protocol facts come from avrdude (jtagmkII*) and AVaRICE (jtag2*.cc, devdescr.cc).
debugWIRE needs the DWEN fuse programmed and a RESET line without capacitor and without a
strong pull-up; while DWEN is set, ISP does not work (atprogram 'dwdisable' turns it off).
"""

import collections
import os
import struct
import sys
import threading
import time

import simpleavr_gdbserver as gs

VID_ATMEL = 0x03EB
PID_DRAGON = 0x2107
EP_OUT, EP_IN, EP_SIZE = 0x02, 0x82, 64

# commands
CMND_SIGN_OFF, CMND_GET_SIGN_ON, CMND_SET_PARAMETER, CMND_GET_PARAMETER = 0x00, 0x01, 0x02, 0x03
CMND_WRITE_MEMORY, CMND_READ_MEMORY, CMND_WRITE_PC, CMND_READ_PC = 0x04, 0x05, 0x06, 0x07
CMND_GO, CMND_SINGLE_STEP, CMND_FORCED_STOP, CMND_RESET = 0x08, 0x09, 0x0A, 0x0B
CMND_SET_DEVICE_DESCRIPTOR, CMND_GET_SYNC = 0x0C, 0x0F
CMND_SET_BREAK, CMND_CLR_BREAK, CMND_RESTORE_TARGET = 0x11, 0x1A, 0x23
# replies
RSP_OK, RSP_PARAMETER, RSP_MEMORY, RSP_PC, RSP_SIGN_ON = 0x80, 0x81, 0x82, 0x84, 0x86
RSP_ILLEGAL_MCU_STATE, RSP_DEBUGWIRE_SYNC_FAILED = 0xA5, 0xAC
RSP_NAMES = {0xA0: "failed", 0xA1: "illegal parameter", 0xA2: "illegal memory type",
             0xA3: "illegal memory range", 0xA4: "illegal emulator mode",
             0xA5: "illegal MCU state", 0xA6: "illegal value", 0xA7: "set N parameters",
             0xA8: "illegal breakpoint", 0xA9: "illegal JTAG ID", 0xAA: "illegal command",
             0xAB: "no target power", 0xAC: "debugWIRE sync failed",
             0xAD: "illegal power state"}
# events
EVT_BREAK, EVT_RUN = 0xE0, 0xE1
EVT_TARGET_POWER_ON, EVT_TARGET_POWER_OFF, EVT_EXT_RESET = 0xE4, 0xE5, 0xE7
EVT_TARGET_SLEEP, EVT_TARGET_WAKEUP = 0xE8, 0xE9
# parameters
PAR_HW_VERSION, PAR_FW_VERSION, PAR_EMULATOR_MODE = 0x01, 0x02, 0x03
PAR_OCD_VTARGET, PAR_TIMERS_RUNNING, PAR_TARGET_SIGNATURE = 0x06, 0x09, 0x1D
EMULATOR_MODE_DEBUGWIRE, EMULATOR_MODE_SPI = 0x00, 0x03
# memory types
MTYPE_SRAM, MTYPE_EEPROM, MTYPE_FLASH_PAGE = 0x20, 0x22, 0xB0

DATA, EEPROM_SPACE = 0x800000, 0x810000
MAX_CHUNK = 256
BREAK_OPCODE = 0x9598


class DragonError(Exception):
    pass


# ── CRC16 (reflected CCITT, poly 0x8408, init 0xFFFF, no final xor) ─────────
def _crc_table():
    t = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ 0x8408 if c & 1 else c >> 1
        t.append(c)
    return t


_CRC = _crc_table()


def crc16(data):
    c = 0xFFFF
    for b in data:
        c = (c >> 8) ^ _CRC[(c ^ b) & 0xFF]
    return c


def frame(seq, body):
    msg = struct.pack("<BHIB", 0x1B, seq, len(body), 0x0E) + bytes(body)
    return msg + struct.pack("<H", crc16(msg))


# ── USB ─────────────────────────────────────────────────────────────────────
def find_dragons():
    """[(serial, description)] of the AVR Dragons on USB (empty without pyusb)."""
    try:
        usb_core, backend = _usb()
    except DragonError:
        return []
    out = []
    for d in usb_core.find(find_all=True, idVendor=VID_ATMEL, idProduct=PID_DRAGON,
                           backend=backend):
        try:
            sn = (d.serial_number or "").strip("\0 ")
        except (ValueError, Exception):
            sn = ""
        out.append((sn, f"AVR Dragon {sn}".strip()))
    return out


def _usb():
    try:
        import usb.core
    except ImportError:
        raise DragonError("pyusb is not installed (pip install pyusb libusb-package)")
    backend = None
    try:
        import libusb_package
        backend = libusb_package.get_libusb1_backend()
    except ImportError:
        pass
    return usb.core, backend


class UsbLink:
    """The Dragon's bulk endpoints. read() returns what came within the timeout."""

    def __init__(self, serial=None):
        usb_core, backend = _usb()
        import usb.util
        self.util = usb.util
        self.core = usb_core
        devs = list(usb_core.find(find_all=True, idVendor=VID_ATMEL, idProduct=PID_DRAGON,
                                  backend=backend))
        if not devs:
            raise DragonError("No AVR Dragon on USB")
        dev = None
        for d in devs:
            try:
                sn = (d.serial_number or "").strip("\0 ")      # the Dragon sends a NUL
            except Exception:
                sn = ""
            if not serial or sn.lower() == serial.strip().lower():
                dev = d
                break
        if dev is None:
            raise DragonError(f"No AVR Dragon with the serial number {serial}")
        self.dev = dev
        try:
            dev.get_active_configuration()
        except usb_core.USBError:
            dev.set_configuration()
        try:
            usb.util.claim_interface(dev, 0)
        except usb_core.USBError as e:
            raise DragonError(f"The AVR Dragon is in use (Atmel Studio, atprogram?): {e}")

    def write(self, data):
        for i in range(0, len(data), EP_SIZE):
            self.dev.write(EP_OUT, data[i:i + EP_SIZE], timeout=5000)

    def read(self, timeout):
        try:
            return bytes(self.dev.read(EP_IN, EP_SIZE, timeout=max(1, int(timeout * 1000))))
        except self.core.USBTimeoutError:
            return b""
        except self.core.USBError as e:
            if "timeout" in str(e).lower():
                return b""
            raise

    def close(self):
        try:
            self.util.release_interface(self.dev, 0)
        except Exception:
            pass
        self.util.dispose_resources(self.dev)


# ── protocol ────────────────────────────────────────────────────────────────
class Jtag2:
    def __init__(self, link, trace=None):
        self.link = link
        self.seq = 0
        self.rx = b""
        self.events = collections.deque()
        self.trace = trace

    def _frame(self, timeout):
        """(seq, body) of the next good frame, or None after timeout seconds."""
        end = time.monotonic() + timeout
        while True:
            i = self.rx.find(b"\x1b")
            self.rx = self.rx[i:] if i >= 0 else b""
            if len(self.rx) >= 8:
                seq, size = struct.unpack_from("<HI", self.rx, 1)
                if self.rx[7] != 0x0E or size > 100000:
                    self.rx = self.rx[1:]
                    continue
                total = 10 + size
                if len(self.rx) >= total:
                    msg, self.rx = self.rx[:total], self.rx[total:]
                    if crc16(msg[:-2]) != struct.unpack_from("<H", msg, total - 2)[0]:
                        continue
                    if self.trace:
                        self.trace(f"<< {seq:04X} {msg[8:-2][:40].hex()}")
                    return seq, msg[8:-2]
            left = end - time.monotonic()
            if left <= 0:
                return None
            self.rx += self.link.read(min(left, 0.2))

    def cmd(self, body, timeout=5.0, ok=(RSP_OK,)):
        """Send a command, return the reply body (events met on the way are kept)."""
        if self.trace:
            self.trace(f">> {self.seq:04X} {bytes(body)[:40].hex()}")
        self.link.write(frame(self.seq, body))
        end = time.monotonic() + timeout
        while True:
            f = self._frame(max(0.0, end - time.monotonic()))
            if f is None:
                raise DragonError(f"No answer from the AVR Dragon (command 0x{body[0]:02X})")
            seq, rb = f
            if seq == 0xFFFF:
                self.events.append(rb)
                continue
            if seq != self.seq:
                continue                                # a stale answer
            self.seq = (self.seq + 1) % 0xFFFF
            if not rb:
                raise DragonError("Empty answer from the AVR Dragon")
            if rb[0] >= 0xA0:
                e = DragonError(f"AVR Dragon: {RSP_NAMES.get(rb[0], hex(rb[0]))} "
                                f"(command 0x{body[0]:02X})")
                e.code = rb[0]
                raise e
            if ok and rb[0] not in ok:
                raise DragonError(f"AVR Dragon: unexpected answer 0x{rb[0]:02X} "
                                  f"(command 0x{body[0]:02X})")
            return rb

    def event(self, timeout):
        """Body of the next event, or None."""
        if self.events:
            return self.events.popleft()
        end = time.monotonic() + timeout
        while True:
            f = self._frame(max(0.0, end - time.monotonic()))
            if f is None:
                return None
            if f[0] == 0xFFFF:
                return f[1]

    # commands
    def sign_on(self):
        last = None
        for _ in range(3):
            try:
                r = self.cmd(bytes((CMND_GET_SIGN_ON,)), timeout=2.0, ok=(RSP_SIGN_ON,))
                break
            except DragonError as e:
                last = e
                self.rx = b""
        else:
            raise last
        sn = r[10:16].hex().upper() if len(r) >= 16 else ""
        name = r[16:].split(b"\0")[0].decode("latin-1", "replace") if len(r) > 16 else ""
        return {"fw": f"{r[4]:02X}.{r[3]:02X}" if len(r) > 4 else "?",
                "fw_s": f"{r[8]:02X}.{r[7]:02X}" if len(r) > 8 else "?",
                "serial": sn, "name": name}

    def get_param(self, par):
        return self.cmd(bytes((CMND_GET_PARAMETER, par)), ok=(RSP_PARAMETER,))[1:]

    def set_param(self, par, value):
        self.cmd(bytes((CMND_SET_PARAMETER, par)) + bytes(value))

    def read_mem(self, mtype, addr, n):
        r = self.cmd(struct.pack("<BBII", CMND_READ_MEMORY, mtype, n, addr), ok=(RSP_MEMORY,))
        return r[1:1 + n]

    def write_mem(self, mtype, addr, data):
        self.cmd(struct.pack("<BBII", CMND_WRITE_MEMORY, mtype, len(data), addr) + bytes(data),
                 timeout=10.0)

    def read_pc(self):
        return struct.unpack_from("<I", self.cmd(bytes((CMND_READ_PC,)), ok=(RSP_PC,)), 1)[0]

    def write_pc(self, word):
        self.cmd(struct.pack("<BI", CMND_WRITE_PC, word))

    def go(self):
        self.cmd(bytes((CMND_GO,)))

    def step(self):
        for i in range(3):
            try:
                return self.cmd(bytes((CMND_SINGLE_STEP, 0x01, 0x01)))
            except DragonError as e:
                if getattr(e, "code", 0) != RSP_ILLEGAL_MCU_STATE or i == 2:
                    raise

    def stop(self):
        self.cmd(bytes((CMND_FORCED_STOP, 0x01)))

    def set_break(self, word):
        self.cmd(struct.pack("<BBBIB", CMND_SET_BREAK, 0x01, 0x00, word, 0x03))

    def clr_break(self, word):
        self.cmd(struct.pack("<BBI", CMND_CLR_BREAK, 0x00, word))


# ── device descriptor ───────────────────────────────────────────────────────
# debugWIRE data register (I/O address); not in the ATDF files
DWDR = {"atmega48": 0x31, "atmega88": 0x31, "atmega168": 0x31, "atmega328": 0x31,
        "atmega8u2": 0x31, "atmega16u2": 0x31, "atmega32u2": 0x31, "attiny48": 0x31,
        "attiny88": 0x31, "attiny87": 0x31, "attiny167": 0x31,
        "attiny25": 0x22, "attiny45": 0x22, "attiny85": 0x22,
        "attiny2313": 0x1F, "attiny4313": 0x1F, "attiny13": 0x2E,
        "attiny24": 0x27, "attiny44": 0x27, "attiny84": 0x27,
        "attiny261": 0x20, "attiny461": 0x20, "attiny861": 0x20}


def dwdr_address(mmcu):
    m = mmcu.lower()
    for k in sorted(DWDR, key=len, reverse=True):
        if m.startswith(k):
            return DWDR[k]
    return None


def _b(text):
    return bytes.fromhex(text.replace(",", " ").replace("0x", "").replace("0X", ""))


# AVaRICE devdescr.cc (verbatim values): the fields that differ from the generated ones
_KNOWN = {
    "atmega328p": dict(
        read_io=_b("F8 0F E0 F8 FF 3D B9 E0"), write_io=_b("B0 0D 00 E0 FF 1D B8 E0"),
        read_ext=_b("53 FB 01 DF F7 0F 00 00 00 00 5F 3F 37"),
        write_ext=_b("00 FB 01 D8 F7 0F 00 00 00 00 5F 2F 36"),
        idr=0x31, spmcr=0x57, boot=0x3F00, upper_ext=0xC6, dwbase=0x00),
    "atmega88": dict(
        read_io=_b("F8 0F E0 F8 FF 3D B9 E0"), write_io=_b("B0 0D 00 E0 FF 1D B8 E0"),
        read_ext=_b("53 FB 01 DF F7 0F 00 00 00 00 5F 3F 37"),
        write_ext=_b("10 FB 01 D8 F7 0F 00 00 00 00 5F 2F 36"),
        idr=0x00, spmcr=0x00, boot=0x0F80, upper_ext=0xC6, dwbase=0x10),
    "attiny85": dict(
        read_io=_b("F8 E1 FF F1 FB FF BF EF"), write_io=_b("C8 E1 FF 71 BB 7F AD EB"),
        read_ext=b"", write_ext=b"", idr=0x00, spmcr=0x00, boot=0, upper_ext=0, dwbase=0),
    "attiny2313": dict(
        read_io=_b("0E EF FF 7F 3F FF 7F BF"), write_io=_b("0E A6 BE 7D 39 FF 7D BA"),
        read_ext=b"", write_ext=b"", idr=0x00, spmcr=0x00, boot=0, upper_ext=0, dwbase=0),
}


def _out(a, r):
    return 0xB800 | ((a & 0x30) << 5) | (r << 4) | (a & 0x0F)


def _in(d, a):
    return 0xB000 | ((a & 0x30) << 5) | (d << 4) | (a & 0x0F)


def _io(dev, *names):
    for n in names:
        r = dev.registers.get(n)
        if r is not None:
            return r[0] - 0x20
    return None


# the same register layout as a part with an AVaRICE table: use its I/O masks
_MASK_FAMILY = ((r"atmega(48|88|168|328)(a|p|pa)?", "atmega328p"),
                (r"attiny(25|45|85)", "attiny85"), (r"attiny(2313|4313)a?", "attiny2313"))
# reading changes them (data registers of the serial interfaces) / not for the debugger
_NO_READ = ("UDR", "SPDR", "DWDR", "SPMCSR", "SPMCR", "OCDR")
_NO_WRITE = ("PIN", "DWDR", "SPMCSR", "SPMCR", "OCDR")


def _masks(dev, lo, hi):
    """read and write bit masks of the data addresses lo..hi-1 (bit 0 = address lo)."""
    names = {}
    for name, (addr, size) in dev.registers.items():
        for i in range(size):
            names.setdefault(addr + i, name)
    n = (hi - lo + 7) // 8
    rd, wr = bytearray(n), bytearray(n)
    for a in range(lo, hi):
        rw = dev.reg_rw.get(a)
        if rw is None:
            continue
        name = names.get(a, "")
        i = a - lo
        if "R" in rw and not name.startswith(_NO_READ):
            rd[i >> 3] |= 1 << (i & 7)
        if "W" in rw and not name.startswith(_NO_WRITE):
            wr[i >> 3] |= 1 << (i & 7)
    return bytes(rd), bytes(wr)


def _boot_start(dev):
    """Word address of the smallest boot section (from the BOOTSZ captions), or 0."""
    import re
    best = 0
    for reg in dev.fuses:
        for f in reg.fields:
            if f.name == "BOOTSZ":
                for cap, _ in f.values:
                    m = re.search(r"start address=\$([0-9A-Fa-f]+)", cap)
                    if m:
                        best = max(best, int(m.group(1), 16))
    return best


def device_descriptor(dev):
    """The 298-byte descriptor for CMND_SET_DEVICE_DESCRIPTOR (without the command byte)."""
    dw = dwdr_address(dev.mmcu)
    if dw is None:
        raise DragonError(f"debugWIRE data register of the {dev.name} unknown: "
                          "not supported for debugWIRE here")
    import re
    known = _KNOWN.get(dev.mmcu)
    read_io, write_io = _masks(dev, 0x20, 0x60)
    read_ext, write_ext = _masks(dev, 0x60, 0x200)
    for pattern, ref in _MASK_FAMILY:
        if re.fullmatch(pattern, dev.mmcu) and ref in _KNOWN:
            k = _KNOWN[ref]
            read_io, write_io = k["read_io"], k["write_io"]
            read_ext, write_ext = k["read_ext"], k["write_ext"]
    boot = _boot_start(dev)
    ext_regs = [a for a in dev.reg_rw if 0x60 <= a < max(0x60, dev.sram_start)]
    upper_ext = max(ext_regs) if ext_regs else 0
    spmcsr = dev.registers.get("SPMCSR") or dev.registers.get("SPMCR")
    spmcr = spmcsr[0] if spmcsr and boot else 0
    idr, dwbase = (dw if boot else 0), 0
    if known:
        read_io, write_io = known["read_io"], known["write_io"]
        read_ext, write_ext = known["read_ext"], known["write_ext"]
        idr, spmcr, boot = known["idr"], known["spmcr"], known["boot"]
        upper_ext, dwbase = known["upper_ext"], known["dwbase"]
    eearh = _io(dev, "EEARH")
    eearl = _io(dev, "EEARL", "EEAR")
    if eearh is None and eearl is not None and dev.registers.get("EEAR", (0, 1))[1] == 2:
        eearh = eearl + 1
    eecr = _io(dev, "EECR")
    eedr = _io(dev, "EEDR")
    if eearh is None:
        eearh = eearl
    if None in (eearl, eecr, eedr):
        eeinst = bytes(20)
        eecr = eecr or 0
    else:
        words = (_out(eearh, 31), _out(eearl, 30), _out(eecr, 28), _in(0, eedr), _out(dw, 0),
                 _in(0, dw), _out(eedr, 0), _out(eecr, 27), 0x9900 | (eecr << 3) | 1,
                 _out(eecr, 26))
        eeinst = b"".join(struct.pack(">H", w) for w in words)
    flashinst = bytes((0xB0 | ((dw >> 4) & 3) << 1, dw & 0x0F, 0x10 | (dw & 0x0F)))
    page = dev.flash_page or 64
    sph, spl = _io(dev, "SPH"), _io(dev, "SPL", "SP")
    pad = lambda b, n: bytes(b)[:n].ljust(n, b"\0")
    d = b"".join((
        pad(read_io, 8), bytes(8), pad(write_io, 8), bytes(8),
        pad(read_ext, 52), bytes(52), pad(write_ext, 52), bytes(52),
        bytes((idr, spmcr, 0)),
        struct.pack("<HB", page, 4), struct.pack("<I", boot), struct.pack("<H", upper_ext),
        struct.pack("<I", dev.flash_size), eeinst, flashinst,
        bytes((sph or 0, spl or 0x3D)), struct.pack("<H", dev.flash_size // page),
        bytes((dw, dwbase, 0)), struct.pack("<H", boot),
        bytes((1, 0)), struct.pack("<H", dev.sram_start), bytes((0, 0, 0, 0)),
        struct.pack("<H", eecr)))
    assert len(d) == 298, len(d)
    return d


# ── target ──────────────────────────────────────────────────────────────────
class DwTarget:
    """A chip on debugWIRE behind the Dragon. All calls from one thread."""

    def __init__(self, link, dev, log=None):
        self.link = link
        self.jt = Jtag2(link)
        if os.environ.get("SIMPLEAVR_DW_TRACE"):
            self.jt.trace = lambda t: sys.stderr.write(t + "\n")
        self.dev = dev
        self.log = log or (lambda t: None)
        self.page = dev.flash_page or 64
        self.flash = {}                 # page address -> bytes (what the flash holds)
        self.want_bps = set()           # word addresses gdb wants
        self.bps = set()                # word addresses set in the Dragon
        self.running = False
        self.pc = 0                     # word address, at the last stop
        self.pc_dirty = False           # changed by gdb: write it before going on

    def connect(self):
        jt = self.jt
        info = jt.sign_on()
        self.log(f"AVR Dragon {info['serial']} firmware {info['fw']}")
        try:
            jt.set_param(PAR_EMULATOR_MODE, (EMULATOR_MODE_DEBUGWIRE,))
        except DragonError as e:
            if getattr(e, "code", 0) == RSP_DEBUGWIRE_SYNC_FAILED:
                raise DragonError(
                    "debugWIRE: no connection to the target. Either the DWEN fuse is not "
                    "programmed (Program > Enable debugWIRE, then switch the target's "
                    "power off and on), or the RESET line has a capacitor or a strong "
                    "pull-up (debugWIRE needs >= 10 kOhm and no capacitor), or the target "
                    "has no power.")
            raise
        try:
            v = jt.get_param(PAR_OCD_VTARGET)
            self.log(f"Target voltage {struct.unpack_from('<H', v)[0] / 1000:.2f} V")
        except DragonError:
            pass
        sig = jt.get_param(PAR_TARGET_SIGNATURE)
        want = self.dev.signature
        if len(sig) >= 2 and len(want) >= 3 and (sig[1], sig[0]) != (want[1], want[2]):
            raise DragonError(f"The target is no {self.dev.name}: signature 1E {sig[1]:02X} "
                              f"{sig[0]:02X}, expected "
                              + " ".join(f"{x:02X}" for x in want))
        jt.cmd(bytes((CMND_SET_DEVICE_DESCRIPTOR,)) + device_descriptor(self.dev))
        try:
            jt.set_param(PAR_TIMERS_RUNNING, (0,))
        except DragonError:
            pass
        self.halt()
        return info

    def halt(self, timeout=2.0):
        """Stop the CPU (it may stand already); the PC afterwards (word address)."""
        try:
            self.jt.stop()
        except DragonError as e:
            if getattr(e, "code", 0) != RSP_ILLEGAL_MCU_STATE:
                raise
        ev = self.wait_break(timeout)
        self.running = False
        self.pc = ev if ev is not None else self.jt.read_pc()
        return self.pc

    def wait_break(self, timeout):
        """Word PC of the next break event, or None after timeout."""
        end = time.monotonic() + timeout
        while True:
            ev = self.jt.event(max(0.0, end - time.monotonic()))
            if ev is None:
                return None
            if ev[0] == EVT_BREAK and len(ev) >= 5:
                return struct.unpack_from("<I", ev, 1)[0]
            if ev[0] == EVT_TARGET_POWER_OFF:
                raise DragonError("The target lost its power")
            if ev[0] == EVT_EXT_RESET:
                self.log("The target was reset from outside")

    def reset(self):
        """Reset the target. CMND_RESET first (AVaRICE says the Dragon does not answer it
        properly in debugWIRE, so a missing answer is accepted); if the CPU is not at 0
        afterwards, SREG is cleared (no interrupt before the startup code has set the
        stack) and the PC set to 0 - then the I/O registers keep their values."""
        self.real_reset = False
        try:
            self.jt.cmd(bytes((CMND_RESET, 0x01)), timeout=1.0)
            self.real_reset = True
        except DragonError:
            self.jt.rx = b""
        pc = self.halt(timeout=1.0)
        if pc != 0 or not self.real_reset:
            self.real_reset = False
            self.write_data(0x5F, b"\0")
            self.jt.write_pc(0)
        self.pc, self.pc_dirty = 0, False
        return self.real_reset

    # flash
    def _page(self, a):
        p = self.flash.get(a)
        if p is None:
            p = bytes(self.jt.read_mem(MTYPE_FLASH_PAGE, a, self.page))
            self.flash[a] = p
        return p

    def program(self, image, progress=None):
        """Write the pages of image that differ from the flash; returns (written, pages)."""
        ps = self.page
        n = (len(image) + ps - 1) // ps
        written = 0
        for i in range(n):
            a = i * ps
            want = bytes(image[a:a + ps]).ljust(ps, b"\xff")
            if self._page(a) != want:
                self.jt.write_mem(MTYPE_FLASH_PAGE, a, want)
                self.flash.pop(a, None)
                if self._page(a) != want:
                    raise DragonError(f"Flash verify failed at 0x{a:04X}")
                written += 1
            if progress:
                progress(i + 1, n)
        return written, n

    def read_flash(self, addr, n):
        out = bytearray()
        while n > 0:
            a = addr - addr % self.page
            p = self._page(a)
            k = min(n, a + self.page - addr)
            out += p[addr - a:addr - a + k]
            addr += k
            n -= k
        return bytes(out)

    def write_flash(self, addr, data):
        data = bytes(data)
        while data:
            a = addr - addr % self.page
            p = bytearray(self._page(a))
            k = min(len(data), a + self.page - addr)
            p[addr - a:addr - a + k] = data[:k]
            if bytes(p) != self._page(a):
                self.jt.write_mem(MTYPE_FLASH_PAGE, a, bytes(p))
                self.flash[a] = bytes(p)
            addr += k
            data = data[k:]

    # data / eeprom
    def read_data(self, addr, n):
        out = bytearray()
        while n > 0:
            k = min(n, MAX_CHUNK)
            out += self.jt.read_mem(MTYPE_SRAM, addr, k)
            addr += k
            n -= k
        return bytes(out)

    def write_data(self, addr, data):
        for i in range(0, len(data), MAX_CHUNK):
            self.jt.write_mem(MTYPE_SRAM, addr + i, data[i:i + MAX_CHUNK])

    def read_eeprom(self, addr, n):
        n = max(0, min(n, self.dev.eeprom_size - addr))
        return self.jt.read_mem(MTYPE_EEPROM, addr, n) if n else b""

    def write_eeprom(self, addr, data):
        for i, b in enumerate(data):
            if addr + i < self.dev.eeprom_size:
                self.jt.write_mem(MTYPE_EEPROM, addr + i, bytes((b,)))

    def regs(self):
        """r0..r31, SREG, SPL, SPH, PC (4 bytes, byte address): the gdb 'g' layout."""
        r = self.read_data(0, 32)
        st = self.read_data(0x5D, 3)                # SPL, SPH, SREG
        return bytes(r) + bytes((st[2], st[0], st[1])) + (self.pc * 2).to_bytes(4, "little")

    # run control
    def commit_breakpoints(self):
        for w in sorted(self.bps - self.want_bps):
            self.jt.clr_break(w)
            self.bps.discard(w)
        for w in sorted(self.want_bps - self.bps):
            self.jt.set_break(w)
            self.bps.add(w)

    def go(self):
        self.commit_breakpoints()
        self._sync_pc()
        self.jt.go()
        self.running = True

    def _sync_pc(self):
        if self.pc_dirty:
            self.jt.write_pc(self.pc)
            self.pc_dirty = False

    def set_pc(self, word):
        self.pc = word
        self.pc_dirty = True

    def step(self, timeout=2.0):
        self._sync_pc()
        self.jt.step()
        pc = self.wait_break(timeout)
        if pc is None:                              # e.g. SLEEP: stop it
            pc = self.halt()
        self.pc = pc
        return pc

    def close(self, run=True):
        """Remove the breakpoints, let the program run on, leave the Dragon."""
        jt = self.jt
        try:
            if self.running:
                self.halt()
            self.want_bps.clear()
            self.commit_breakpoints()
            if run:
                self._sync_pc()
                jt.go()
        except DragonError as e:
            self.log(f"AVR Dragon: {e}")
        for body in (bytes((CMND_RESTORE_TARGET,)), bytes((CMND_SIGN_OFF,))):
            try:
                jt.cmd(body, timeout=1.0)
            except DragonError:
                pass
        try:
            self.link.close()
        except Exception:
            pass


# ── GDB server ──────────────────────────────────────────────────────────────
class DwGdbServer(gs.GdbServer):
    """avr-gdb <-> this server <-> DwTarget. open_link() gives the link (UsbLink); image:
    flash image to program first (None: keep the flash). on_ready(ok, text) is called
    from the server thread when the target is ready or failed."""

    def __init__(self, dev, open_link, image=None, port=0, log=None, on_ready=None):
        super().__init__(None, port=port, log=log)
        self.dev = dev
        self.open_link = open_link
        self.image = image
        self.on_ready = on_ready or (lambda ok, text: None)
        self.target = None
        self.failed = ""

    def run(self):
        try:
            link = self.open_link()
            self.target = DwTarget(link, self.dev, log=self.log)
        except Exception as e:
            self.failed = str(e)
            self.on_ready(False, self.failed)
            self.close()
            return
        t = self.target
        try:
            t.connect()
            if self.image is not None:
                t0 = time.monotonic()
                w, n = t.program(self.image)
                self.log(f"Flash: {w} of {n} pages written ({time.monotonic() - t0:.1f} s)"
                         if w else f"Flash: unchanged ({n} pages compared)")
            if not t.reset():
                self.log("Reset: the Dragon did not reset the chip; the program counter "
                         "was set to 0 (the I/O registers keep their values)")
        except Exception as e:
            self.failed = str(e)
            self.on_ready(False, self.failed)
            t.close(run=False)
            self.close()
            return
        self.on_ready(True, "")
        try:
            super().run()
        finally:
            t.close()

    def read_mem(self, addr, length):
        t = self.target
        if addr < DATA:
            return t.read_flash(addr, length)
        if addr < EEPROM_SPACE:
            return t.read_data(addr - DATA, length)
        if addr < EEPROM_SPACE + 0x10000:
            return t.read_eeprom(addr - EEPROM_SPACE, length).ljust(length, b"\xff")
        return bytes(length)

    def write_mem(self, addr, data):
        t = self.target
        if addr < DATA:
            t.write_flash(addr, data)
        elif addr < EEPROM_SPACE:
            t.write_data(addr - DATA, data)
        else:
            t.write_eeprom(addr - EEPROM_SPACE, data)

    def _error_reply(self, err):
        self._send("O" + gs._hex(f"AVR Dragon: {err}\n".encode()))
        return "S04"

    def _continue(self, extra_bp=None):
        t = self.target
        self.running = True
        try:
            try:
                t.go()
            except DragonError as e:
                return self._error_reply(e)
            while True:
                try:
                    pc = t.wait_break(0.02)
                except DragonError as e:
                    return self._error_reply(e)
                if pc is not None:
                    t.running = False
                    t.pc = pc
                    return "S05"
                if self._poll_pause():
                    try:
                        t.halt()
                    except DragonError as e:
                        return self._error_reply(e)
                    return "S02"
        finally:
            self.running = False
            self.pause_request = False

    def _step(self):
        try:
            self.target.step()
        except DragonError as e:
            return self._error_reply(e)
        return "S05"

    def handle(self, p):
        t = self.target
        c = p[:1]
        if c == "g":
            return gs._hex(t.regs())
        if c == "G":
            raw = bytes.fromhex(p[1:])
            t.write_data(0, raw[:32])
            t.write_data(0x5D, bytes((raw[33], raw[34], raw[32])))
            t.set_pc(int.from_bytes(raw[35:39], "little") >> 1)
            return "OK"
        if c == "p":
            n = int(p[1:], 16)
            regs = t.regs()
            if n < 33:
                return gs._hex(regs[n:n + 1])
            if n == 33:
                return gs._hex(regs[33:35])
            if n == 34:
                return gs._hex(regs[35:39])
            return "E00"
        if c == "P":
            n, v = p[1:].split("=")
            n, raw = int(n, 16), bytes.fromhex(v)
            if n < 32:
                t.write_data(n, raw[:1])
            elif n == 32:
                t.write_data(0x5F, raw[:1])
            elif n == 33:
                t.write_data(0x5D, raw[:2])
            elif n == 34:
                t.set_pc(int.from_bytes(raw, "little") >> 1)
            return "OK"
        if c in ("Z", "z"):
            kind, addr = p[1:].split(",")[:2]
            if kind not in ("0", "1"):
                return ""
            w = int(addr, 16) >> 1
            (t.want_bps.add if c == "Z" else t.want_bps.discard)(w)
            return "OK"
        if c == "c":
            if len(p) > 1:
                t.set_pc(int(p[1:], 16) >> 1)
            return self._continue()
        if c == "s":
            return self._step()
        if c in ("m", "M", "?", "q", "Q", "H", "T", "k", "D"):
            return super().handle(p)
        return ""

    def _monitor(self, cmd):
        if cmd == "reset":
            out = "Reset.\n" if self.target.reset() else \
                "Reset: program counter to 0 (the I/O registers keep their values).\n"
        else:
            out = "Monitor commands: reset\n"
        self._send("O" + gs._hex(out.encode()))
        return "OK"


# ── a Dragon made of the simulator (tests) ──────────────────────────────────
class SimDragonLink:
    """Answers the Dragon's frames with the simulator: the whole stack above the USB can
    be tested without hardware. sync_ok=False acts like a chip without DWEN."""

    def __init__(self, avr, sync_ok=True, chunk=2000):
        self.avr = avr
        self.sync_ok = sync_ok
        self.chunk = chunk
        self.out = bytearray()
        self.cv = threading.Condition()
        self.rx = b""
        self.dw = False
        self.descriptor = None
        self.bps = set()
        self.run_thread = None
        self.stop_flag = False
        self.closed = False
        self.flash_writes = 0

    def _reply(self, seq, body):
        with self.cv:
            self.out += frame(seq, body)
            self.cv.notify_all()

    def _event(self, body):
        self._reply(0xFFFF, body)

    def write(self, data):
        self.rx += bytes(data)
        while len(self.rx) >= 10:
            seq, size = struct.unpack_from("<HI", self.rx, 1)
            total = 10 + size
            if len(self.rx) < total:
                return
            msg, self.rx = self.rx[:total], self.rx[total:]
            assert crc16(msg[:-2]) == struct.unpack_from("<H", msg, total - 2)[0]
            self._reply(seq, self._handle(msg[8:-2]))

    def read(self, timeout):
        with self.cv:
            if not self.out:
                self.cv.wait(timeout)
            data = bytes(self.out[:EP_SIZE])
            del self.out[:EP_SIZE]
            return data

    def close(self):
        # a real chip runs on; the fake records that and stops its thread (the next link
        # drives the same simulator)
        self.left_running = self.run_thread is not None
        self._halt()
        self.closed = True

    def _run(self):
        a = self.avr
        while not self.stop_flag:
            if a.run(self.chunk, self.bps):
                self.run_thread = None
                self._event(struct.pack("<BIB", EVT_BREAK, a.pc, 1))
                return
        self.run_thread = None
        self._event(struct.pack("<BIB", EVT_BREAK, a.pc, 0))

    def _halt(self):
        th = self.run_thread
        if th is not None:
            self.stop_flag = True
            th.join()
            self.stop_flag = False

    def _handle(self, b):
        a = self.avr
        c = b[0]
        if c == CMND_GET_SIGN_ON:
            return bytes((RSP_SIGN_ON, 1, 0, 0x27, 0x07, 2, 0, 0x27, 0x07, 2)) + \
                bytes.fromhex("466301a20000") + b"AVRDRAGON\0"
        if c == CMND_SIGN_OFF or c == CMND_RESTORE_TARGET:
            return bytes((RSP_OK,))
        if c == CMND_SET_PARAMETER:
            if b[1] == PAR_EMULATOR_MODE and b[2] == EMULATOR_MODE_DEBUGWIRE:
                if not self.sync_ok:
                    return bytes((RSP_DEBUGWIRE_SYNC_FAILED,))
                self.dw = True
            return bytes((RSP_OK,))
        if c == CMND_GET_PARAMETER:
            if b[1] == PAR_OCD_VTARGET:
                return bytes((RSP_PARAMETER,)) + struct.pack("<H", 5000)
            if b[1] == PAR_TARGET_SIGNATURE:
                s = a.dev.signature
                return bytes((RSP_PARAMETER, s[2], s[1]))
            return bytes((RSP_PARAMETER, 0))
        if not self.dw:
            return bytes((0xA4,))
        if c == CMND_SET_DEVICE_DESCRIPTOR:
            if len(b) != 299:
                return bytes((0xA1,))
            self.descriptor = bytes(b[1:])
            return bytes((RSP_OK,))
        if c == CMND_RESET:
            self._halt()
            a.reset()
            return bytes((RSP_OK,))
        if c == CMND_FORCED_STOP:
            if self.run_thread is None:
                self._event(struct.pack("<BIB", EVT_BREAK, a.pc, 0))
            else:
                self._halt()
            return bytes((RSP_OK,))
        if self.run_thread is not None and c != CMND_GO:
            return bytes((RSP_ILLEGAL_MCU_STATE,))
        if c == CMND_READ_PC:
            return struct.pack("<BI", RSP_PC, a.pc)
        if c == CMND_WRITE_PC:
            a.pc = struct.unpack_from("<I", b, 1)[0] & a.pc_mask
            a.sleeping = False
            return bytes((RSP_OK,))
        if c == CMND_GO:
            if self.run_thread is None:
                self.run_thread = threading.Thread(target=self._run, daemon=True)
                self.run_thread.start()
            return bytes((RSP_OK,))
        if c == CMND_SINGLE_STEP:
            a.step(irq=False)
            self._event(struct.pack("<BIB", EVT_BREAK, a.pc, 1))
            return bytes((RSP_OK,))
        if c == CMND_SET_BREAK:
            self.bps.add(struct.unpack_from("<I", b, 3)[0])
            self.flash_writes += 1
            return bytes((RSP_OK,))
        if c == CMND_CLR_BREAK:
            self.bps.discard(struct.unpack_from("<I", b, 2)[0])
            self.flash_writes += 1
            return bytes((RSP_OK,))
        if c in (CMND_READ_MEMORY, CMND_WRITE_MEMORY):
            mt, n, addr = struct.unpack_from("<BII", b, 1)
            data = b[10:]
            if mt == MTYPE_SRAM:
                if c == CMND_READ_MEMORY:
                    return bytes((RSP_MEMORY,)) + bytes(a.peek(addr + i) & 0xFF
                                                        for i in range(n))
                for i, v in enumerate(data):
                    a.poke(addr + i, v)
                return bytes((RSP_OK,))
            if mt == MTYPE_FLASH_PAGE:
                ps = self.descriptor[243] | self.descriptor[244] << 8
                if addr % ps or n != ps:
                    return bytes((0xA3,))
                if c == CMND_READ_MEMORY:
                    out = bytearray()
                    for i in range(n):
                        w = a.flash[(addr + i) >> 1]
                        out.append(w >> 8 if (addr + i) & 1 else w & 0xFF)
                    return bytes((RSP_MEMORY,)) + bytes(out)
                a.write_flash_bytes(addr, data)
                self.flash_writes += 1
                return bytes((RSP_OK,))
            if mt == MTYPE_EEPROM:
                if c == CMND_READ_MEMORY:
                    return bytes((RSP_MEMORY,)) + bytes(a.eeprom[addr:addr + n])
                a.eeprom[addr:addr + len(data)] = data
                return bytes((RSP_OK,))
            return bytes((0xA2,))
        return bytes((0xAA,))
