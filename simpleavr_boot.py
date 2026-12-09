"""
simpleavr_boot.py - programming through a serial bootloader (Arduino and compatible).

Protocols:
  stk500v1  Optiboot / ATmegaBOOT (Uno, Nano, Pro Mini, MiniCore, MightyCore, ...):
            reset by DTR/RTS, 115200 baud (old Nano / Duemilanove bootloader: 57600,
            Diecimila: 19200)
  stk500v2  the "wiring" bootloader of the Mega 2560 / 1280, 115200 baud
  avr109    Caterina (Leonardo, Micro, Pro Micro: ATmega32U4): open the port at 1200 baud
            and close it -> the bootloader comes up, often on another COM port; 57600 baud
  bossa     SAM-BA / BOSSA bootloader of the SAM boards (Arduino Zero / MKR: SAMD21, the
            program starts at 0x2000 behind the bootloader; Due: SAM3X8E, ROM bootloader):
            1200 baud touch, then Arduino's bossac writes the .bin

BOARDS lists Arduino boards: device, clock, bootloader protocol, baud rate, the address
where the program starts (SAM boards with a bootloader in the flash). BOARD_INFO adds the
Arduino pin names (D13 = PB5 on the Uno, D6 = PA20 on the MKR WiFi 1010), the LED, the
bootloader file of the Arduino installation and the fuses Arduino burns with it (none on
the SAM boards).

Leonardo / Micro (Caterina): only a program with a USB serial port (an Arduino sketch)
has a COM port to reset through. A program built here has none: then the reset button
of the board starts the bootloader, which waits 8 s on its own COM port.

A board on its internal RC oscillator (or a bootloader built for another clock) sends a
few percent off its nominal baud rate: the answers arrive garbled. Then the rates around
it are tried (+-2 % steps up to 10 %) and the one that works is reported.

All three erase each flash page themselves before writing it (as with avrdude -D), so the
bootloader stays and no chip erase is needed. Fuses and lock bits cannot be changed through
a bootloader. A port is anything with write(), read(n), reset_input_buffer(), dtr, rts,
close() (pyserial.Serial; the tests use fakes).
"""

import glob
import os
import re
import subprocess
import time

STK_OK, STK_INSYNC, CRC_EOP = 0x10, 0x14, 0x20
PROTOCOLS = (("auto", "Automatic (from the device)"),
             ("stk500v1", "STK500v1 - Optiboot (Uno, Nano, Pro Mini, ...)"),
             ("stk500v2", "STK500v2 - Mega 2560 / 1280"),
             ("avr109", "AVR109 - Caterina (Leonardo, Micro, ATmega32U4)"),
             ("bossa", "SAM-BA / BOSSA - SAM boards (Zero, MKR, Due)"))
BAUDS = (0, 115200, 57600, 38400, 19200, 9600)


class BootError(Exception):
    pass


def list_ports():
    """[(device, description)] of the serial ports."""
    try:
        from serial.tools import list_ports as lp
    except ImportError:
        return []
    out = []
    for p in sorted(lp.comports(), key=lambda p: (len(p.device), p.device)):
        out.append((p.device, p.description or p.device))
    return out


# name, device, F_CPU, protocol, baud (0: automatic), program start (SAM bootloader)
BOARDS = (
    ("Arduino Nano", "ATmega328P", 16_000_000, "stk500v1", 115200, 0),
    ("Arduino Micro", "ATmega32U4", 16_000_000, "avr109", 57600, 0),
    ("Arduino Uno", "ATmega328P", 16_000_000, "stk500v1", 115200, 0),
    ("Arduino Leonardo", "ATmega32U4", 16_000_000, "avr109", 57600, 0),
    ("Arduino Nano (old bootloader)", "ATmega328P", 16_000_000, "stk500v1", 57600, 0),
    ("Arduino Nano (ATmega168)", "ATmega168", 16_000_000, "stk500v1", 19200, 0),
    ("Arduino Pro Mini 5 V, 16 MHz", "ATmega328P", 16_000_000, "stk500v1", 57600, 0),
    ("Arduino Pro Mini 3.3 V, 8 MHz", "ATmega328P", 8_000_000, "stk500v1", 57600, 0),
    ("Arduino Duemilanove (ATmega328P)", "ATmega328P", 16_000_000, "stk500v1", 57600, 0),
    ("Arduino Mega 2560", "ATmega2560", 16_000_000, "stk500v2", 115200, 0),
    ("Arduino Mega (ATmega1280)", "ATmega1280", 16_000_000, "stk500v1", 57600, 0),
    ("Arduino Zero (native USB port)", "ATSAMD21G18A", 1_000_000, "bossa", 0, 0x2000),
    ("Arduino MKR WiFi 1010", "ATSAMD21G18A", 1_000_000, "bossa", 0, 0x2000),
    ("Arduino MKR boards (SAMD21)", "ATSAMD21G18A", 1_000_000, "bossa", 0, 0x2000),
    ("Arduino Due (programming port)", "ATSAM3X8E", 84_000_000, "bossa", 0, 0),
)


def board(name):
    for b in BOARDS:
        if b[0] == name:
            return b
    return None


# Arduino pin -> (port, bit)
_PINS_328 = dict([(f"D{i}", ("D", i)) for i in range(8)] +
                 [(f"D{i}", ("B", i - 8)) for i in range(8, 14)] +
                 [(f"A{i}", ("C", i)) for i in range(6)])
_PINS_32U4 = {"D0": ("D", 2), "D1": ("D", 3), "D2": ("D", 1), "D3": ("D", 0), "D4": ("D", 4),
              "D5": ("C", 6), "D6": ("D", 7), "D7": ("E", 6), "D8": ("B", 4), "D9": ("B", 5),
              "D10": ("B", 6), "D11": ("B", 7), "D12": ("D", 6), "D13": ("C", 7),
              "D14": ("B", 3), "D15": ("B", 1), "D16": ("B", 2), "D17": ("B", 0),
              "A0": ("F", 7), "A1": ("F", 6), "A2": ("F", 5), "A3": ("F", 4), "A4": ("F", 1),
              "A5": ("F", 0)}
_NOTES_328 = {"D0": "RX", "D1": "TX", "D10": "SS", "D11": "MOSI", "D12": "MISO",
              "D13": "SCK, LED", "A4": "SDA", "A5": "SCL"}
_NOTES_32U4 = {"D0": "RX", "D1": "TX", "D2": "SDA", "D3": "SCL", "D13": "LED",
               "D14": "MISO", "D15": "SCK", "D16": "MOSI", "D17": "SS, RX LED"}
_ADC_328 = {i: f"A{i}" for i in range(8)}                     # A6 / A7: Nano, ADC only
_ADC_32U4 = {7: "A0", 6: "A1", 5: "A2", 4: "A3", 1: "A4", 0: "A5"}
# the MKR header (MKR WiFi 1010, MKR Zero, MKR 1000, ...: the same pins of the ATSAMD21G18A)
_PINS_MKR = {"D0": ("A", 22), "D1": ("A", 23), "D2": ("A", 10), "D3": ("A", 11),
             "D4": ("B", 10), "D5": ("B", 11), "D6": ("A", 20), "D7": ("A", 21),
             "D8": ("A", 16), "D9": ("A", 17), "D10": ("A", 19), "D11": ("A", 8),
             "D12": ("A", 9), "D13": ("B", 23), "D14": ("B", 22), "A0": ("A", 2),
             "A1": ("B", 2), "A2": ("B", 3), "A3": ("A", 4), "A4": ("A", 5), "A5": ("A", 6),
             "A6": ("A", 7), "AREF": ("A", 3)}
_NOTES_MKR = {"D6": "LED", "D8": "MOSI", "D9": "SCK", "D10": "MISO", "D11": "SDA",
              "D12": "SCL", "D13": "RX", "D14": "TX", "A0": "DAC0"}
_ADC_MKR = {0: "A0", 10: "A1", 11: "A2", 4: "A3", 5: "A4", 6: "A5", 7: "A6",
            18: "D2", 19: "D3", 16: "D11", 17: "D12"}               # AIN number -> pin
# the Arduino Zero (Uno form; the SPI only at the ICSP header, SDA / SCL beside AREF)
_PINS_ZERO = {"D0": ("A", 11), "D1": ("A", 10), "D2": ("A", 14), "D3": ("A", 9),
              "D4": ("A", 8), "D5": ("A", 15), "D6": ("A", 20), "D7": ("A", 21),
              "D8": ("A", 6), "D9": ("A", 7), "D10": ("A", 18), "D11": ("A", 16),
              "D12": ("A", 19), "D13": ("A", 17), "A0": ("A", 2), "A1": ("B", 8),
              "A2": ("B", 9), "A3": ("A", 4), "A4": ("A", 5), "A5": ("B", 2), "SDA": ("A", 22),
              "SCL": ("A", 23), "AREF": ("A", 3), "MISO": ("A", 12), "SCK": ("B", 11),
              "MOSI": ("B", 10), "RXLED": ("B", 3), "TXLED": ("A", 27)}
_NOTES_ZERO = {"D0": "RX", "D1": "TX", "D13": "LED", "A0": "DAC0", "MISO": "ICSP",
               "SCK": "ICSP", "MOSI": "ICSP"}
_ADC_ZERO = {0: "A0", 2: "A1", 3: "A2", 4: "A3", 5: "A4", 10: "A5", 6: "D8", 7: "D9",
             16: "D4", 17: "D3", 18: "D1", 19: "D0"}

# fuses: {register name: value} as Arduino burns them with the bootloader
BOARD_INFO = {
    "Arduino Nano": dict(pins=_PINS_328, notes=_NOTES_328, adc=_ADC_328, led=("B", 5),
                         hex="optiboot_atmega328.hex", boot=0x7800,
                         fuses={"LOW": 0xFF, "HIGH": 0xDA, "EXTENDED": 0xFD}),
    "Arduino Uno": dict(pins=_PINS_328, notes=_NOTES_328, adc=_ADC_328, led=("B", 5),
                        hex="optiboot_atmega328.hex", boot=0x7E00,
                        fuses={"LOW": 0xFF, "HIGH": 0xDE, "EXTENDED": 0xFD}),
    "Arduino Leonardo": dict(pins=_PINS_32U4, notes=dict(_NOTES_32U4, TXLED="PD5"),
                             adc=_ADC_32U4, led=("C", 7), hex="Caterina-Leonardo.hex",
                             boot=0x7000,
                             fuses={"LOW": 0xFF, "HIGH": 0xD8, "EXTENDED": 0xCB}),
    "Arduino Micro": dict(pins=_PINS_32U4, notes=dict(_NOTES_32U4, TXLED="PD5"),
                          adc=_ADC_32U4, led=("C", 7), hex="Caterina-Micro.hex",
                          boot=0x7000,
                          fuses={"LOW": 0xFF, "HIGH": 0xD8, "EXTENDED": 0xCB}),
}
# SAM boards: no fuses; the SAM-BA bootloader (8 KB, the program starts at 0x2000) is a .bin
BOARD_INFO["Arduino MKR WiFi 1010"] = dict(pins=_PINS_MKR, notes=_NOTES_MKR, adc=_ADC_MKR,
                                           led=("A", 20),
                                           hex="samd21_sam_ba_arduino_mkrwifi1010.hex",
                                           boot=0x2000, fuses={})
BOARD_INFO["Arduino Zero (native USB port)"] = dict(pins=_PINS_ZERO, notes=_NOTES_ZERO,
                                                    adc=_ADC_ZERO, led=("A", 17),
                                                    hex="samd21_sam_ba.hex", boot=0x2000,
                                                    fuses={})
BOARD_INFO["Arduino Nano (old bootloader)"] = dict(
    BOARD_INFO["Arduino Nano"], hex="ATmegaBOOT_168_atmega328.hex")
for _n in ("Arduino Pro Mini 5 V, 16 MHz", "Arduino Duemilanove (ATmega328P)"):
    BOARD_INFO[_n] = dict(BOARD_INFO["Arduino Nano"], hex="ATmegaBOOT_168_atmega328.hex")
BOARD_INFO["Arduino Pro Mini 3.3 V, 8 MHz"] = dict(
    BOARD_INFO["Arduino Nano"], hex="ATmegaBOOT_168_atmega328_pro_8MHz.hex",
    fuses={"LOW": 0xFF, "HIGH": 0xDA, "EXTENDED": 0xFD})


def board_pin_labels(name):
    """{(port, bit): ('D13', 'SCK, LED')} of an Arduino board, {} for others."""
    info = BOARD_INFO.get(name)
    if not info:
        return {}
    return {pb: (pin, info["notes"].get(pin, "")) for pin, pb in info["pins"].items()}


def board_adc_labels(name):
    info = BOARD_INFO.get(name)
    return dict(info["adc"]) if info else {}


def board_bootloader(name):
    """The board's bootloader .hex of the Arduino installation, or None."""
    info = BOARD_INFO.get(name)
    if not info:
        return None
    for f in find_bootloaders():
        if os.path.basename(f).lower() == info["hex"].lower():
            return f
    return None


def default_protocol(mmcu):
    m = mmcu.lower()
    if m.startswith(("atsam", "sam")):
        return "bossa"
    if m in ("atmega2560", "atmega1280", "atmega2561", "atmega1281"):
        return "stk500v2"
    if m in ("atmega32u4", "atmega16u4"):
        return "avr109"
    return "stk500v1"


def default_bauds(protocol):
    return {"stk500v1": (115200, 57600, 19200), "stk500v2": (115200,),
            "avr109": (57600,), "bossa": (115200,)}[protocol]


# ── BOSSA (SAM boards) ──────────────────────────────────────────────────────
def find_bossac():
    """[(path, version)] of Arduino's bossac programs, newest first."""
    out = []
    local = os.environ.get("LOCALAPPDATA", "")
    pats = [os.path.join(local, "Arduino15", "packages", "arduino", "tools", "bossac", "*",
                         "bossac*.exe" if os.name == "nt" else "bossac")] if local else []
    pats.append(os.path.join(os.path.expanduser("~"), ".arduino15", "packages", "arduino",
                             "tools", "bossac", "*", "bossac"))
    for pat in pats:
        for p in glob.glob(pat):
            out.append((p, os.path.basename(os.path.dirname(p))))
    out.sort(key=lambda x: [int(n) for n in re.findall(r"\d+", x[1])], reverse=True)
    return out


def bossac_for(dev):
    """The bossac for a device: 1.7+ (with --offset) for SAMD, 1.6.1-arduino for the Due."""
    found = find_bossac()
    if not found:
        raise BootError("bossac not found (it comes with Arduino's SAMD / SAM board "
                        "packages: Arduino IDE > Boards Manager)")
    if dev.name.upper().startswith("ATSAM3"):
        for p, v in found:
            if v.startswith("1.6"):
                return p
    return found[0][0]


def _run(argv, log, timeout=120):
    log(" ".join(f'"{a}"' if " " in a else a for a in argv))
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                           creationflags=0x08000000 if os.name == "nt" else 0)
    except (OSError, subprocess.SubprocessError) as e:
        raise BootError(f"bossac: {e}")
    for line in (r.stdout + r.stderr).splitlines():
        if line.strip():
            log(line.rstrip())
    if r.returncode != 0:
        raise BootError(f"bossac failed (exit code {r.returncode})")
    return r.stdout


def bossa_upload(port_name, bin_path, dev, offset=0, log=print, touch=True,
                 open_port=None, ports_now=None):
    """Write a .bin through the SAM-BA bootloader with bossac, verify it and start it.
    offset: where the program starts in the flash (0x2000 behind the Arduino SAMD
    bootloader)."""
    if not os.path.isfile(bin_path):
        raise BootError(f"{bin_path} is missing (build the project first)")
    exe = bossac_for(dev)
    if touch:
        port_name = touch_1200(port_name, open_port or open_serial, ports_now or list_ports,
                               log)
        time.sleep(0.5)
    argv = [exe, "-i", "-d", f"--port={port_name}"]
    sam3 = dev.name.upper().startswith("ATSAM3")
    argv += ["-U", "false" if sam3 else "true", "-e", "-w", "-v"]
    if sam3:
        argv.append("-b")                       # boot from flash (GPNVM1)
    elif offset and not re.match(r"1\.[0-7]\.", os.path.basename(os.path.dirname(exe))):
        argv.append(f"--offset=0x{offset:X}")     # bossac 1.8+; 1.7 keeps 8 KB itself
    argv += [bin_path, "-R"]
    _run(argv, log)


def bossa_info(port_name, dev, log=print, touch=True, open_port=None, ports_now=None):
    exe = bossac_for(dev)
    if touch:
        port_name = touch_1200(port_name, open_port or open_serial, ports_now or list_ports,
                               log)
        time.sleep(0.5)
    sam3 = dev.name.upper().startswith("ATSAM3")
    return _run([exe, "-i", f"--port={port_name}", "-U", "false" if sam3 else "true"], log,
                timeout=30)


def open_serial(port, baud):
    try:
        import serial
    except ImportError:
        raise BootError("pyserial is not installed")
    try:
        return serial.Serial(port, baud, timeout=0.2, write_timeout=2)
    except (serial.SerialException, OSError) as e:
        raise BootError(f"{port}: {e}")


def _read(port, n, timeout=1.0):
    out = b""
    end = time.monotonic() + timeout
    while len(out) < n and time.monotonic() < end:
        out += port.read(n - len(out))
    return out


def reset_by_dtr(port):
    """The Arduino auto-reset: DTR/RTS off, then on (the capacitor gives a reset pulse)."""
    port.dtr = False
    port.rts = False
    time.sleep(0.25)
    port.dtr = True
    port.rts = True
    time.sleep(0.05)
    port.reset_input_buffer()


def read_hex(path):
    """Intel HEX -> (first address, bytes from there; gaps 0xFF)."""
    mem = {}
    base = 0
    with open(path, encoding="latin-1") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            if not line.startswith(":"):
                raise BootError(f"{path}:{n}: not Intel HEX")
            rec = bytes.fromhex(line[1:])
            if sum(rec) & 0xFF:
                raise BootError(f"{path}:{n}: checksum error")
            addr, typ, data = rec[1] << 8 | rec[2], rec[3], rec[4:4 + rec[0]]
            if typ == 0:
                for i, b in enumerate(data):
                    mem[base + addr + i] = b
            elif typ == 1:
                break
            elif typ == 2:
                base = (data[0] << 8 | data[1]) << 4
            elif typ == 4:
                base = (data[0] << 8 | data[1]) << 16
    if not mem:
        raise BootError(f"{path}: no data")
    lo, hi = min(mem), max(mem) + 1
    return lo, bytes(mem.get(a, 0xFF) for a in range(lo, hi))


def find_bootloaders():
    """Bootloader .hex files of the Arduino installations: [path]."""
    import glob
    import os
    roots = [os.path.expandvars(r"%LOCALAPPDATA%\Arduino15\packages"),
             r"C:\Program Files (x86)\Arduino\hardware",
             r"C:\Program Files\Arduino\hardware"]
    out = []
    for r in roots:
        out += glob.glob(os.path.join(r, "**", "bootloaders", "**", "*.hex"), recursive=True)
    return sorted(set(out))


# ── STK500v1 (Optiboot) ─────────────────────────────────────────────────────
class Stk500v1:
    name = "STK500v1"

    def __init__(self, port):
        self.port = port
        self.heard = False              # something came back (maybe garbled)

    def _cmd(self, body, n_data=0, timeout=1.0):
        self.port.write(bytes(body) + bytes((CRC_EOP,)))
        r = _read(self.port, 2 + n_data, timeout)
        if len(r) < 2 + n_data or r[0] != STK_INSYNC or r[-1] != STK_OK:
            raise BootError(f"STK500v1: no valid answer to 0x{body[0]:02X} "
                            f"({r.hex(' ') or 'nothing'})")
        return r[1:-1]

    def sync(self, tries=10):
        for _ in range(tries):
            self.port.write(b"\x30\x20")
            r = _read(self.port, 2, 0.25)
            if r and r != b"\0\0":
                self.heard = True
            if r == b"\x14\x10":
                self.port.reset_input_buffer()
                return True
        return False

    def start(self):
        self._cmd((0x50,))                          # enter programming mode

    def signature(self):
        return bytes(self._cmd((0x75,), 3))

    def _address(self, byte_addr):
        w = byte_addr >> 1
        self._cmd((0x55, w & 0xFF, (w >> 8) & 0xFF))

    def write_page(self, addr, data):
        self._address(addr)
        self._cmd(bytes((0x64, len(data) >> 8, len(data) & 0xFF, ord("F"))) + bytes(data),
                  timeout=2.0)

    def read_page(self, addr, n):
        self._address(addr)
        return bytes(self._cmd((0x74, n >> 8, n & 0xFF, ord("F")), n, timeout=2.0))

    def finish(self):
        try:
            self._cmd((0x51,))                      # leave: the bootloader starts the program
        except BootError:
            pass


# ── STK500v2 (wiring bootloader) ────────────────────────────────────────────
class Stk500v2:
    name = "STK500v2"

    def __init__(self, port, big=False):
        self.port = port
        self.seq = 1
        self.big = big                  # > 64 K words: bit 31 of the address

    def _cmd(self, body, timeout=1.0):
        msg = bytes((0x1B, self.seq, len(body) >> 8, len(body) & 0xFF, 0x0E)) + bytes(body)
        ck = 0
        for b in msg:
            ck ^= b
        self.port.write(msg + bytes((ck,)))
        end = time.monotonic() + timeout
        buf = b""
        while time.monotonic() < end:
            buf += self.port.read(1 if len(buf) < 5 else max(1, 6 + _size(buf) - len(buf)))
            i = buf.find(b"\x1b")
            if i < 0:
                buf = b""
                continue
            buf = buf[i:]
            if len(buf) >= 5 and buf[4] != 0x0E:
                buf = buf[1:]
                continue
            if len(buf) >= 6 and len(buf) >= 6 + _size(buf):
                n = _size(buf)
                ck = 0
                for b in buf[:5 + n + 1]:
                    ck ^= b
                if ck != 0 or buf[1] != self.seq:
                    raise BootError("STK500v2: bad answer")
                self.seq = (self.seq + 1) & 0xFF
                r = buf[5:5 + n]
                if len(r) < 2 or r[0] != body[0] or r[1] != 0x00:
                    raise BootError(f"STK500v2: command 0x{body[0]:02X} failed "
                                    f"({r.hex(' ')})")
                return r
        raise BootError(f"STK500v2: no answer to 0x{body[0]:02X}")

    def sync(self, tries=5):
        for _ in range(tries):
            try:
                r = self._cmd((0x01,), timeout=0.4)
                return r[3:3 + r[2]] if len(r) > 3 else True
            except BootError:
                self.port.reset_input_buffer()
        return False

    def start(self):
        self._cmd((0x10, 200, 100, 25, 32, 0, 0x53, 3, 0xAC, 0x53, 0x00, 0x00))

    def signature(self):
        return bytes(self._cmd((0x1B, 4, 0x30, 0x00, i, 0x00))[2] for i in range(3))

    def _address(self, byte_addr):
        w = byte_addr >> 1
        if self.big:
            w |= 0x80000000
        self._cmd((0x06, w >> 24 & 0xFF, w >> 16 & 0xFF, w >> 8 & 0xFF, w & 0xFF))

    def write_page(self, addr, data):
        self._address(addr)
        n = len(data)
        self._cmd(bytes((0x13, n >> 8, n & 0xFF, 0xC1, 10, 0x40, 0x4C, 0x20, 0, 0)) +
                  bytes(data), timeout=2.0)

    def read_page(self, addr, n):
        self._address(addr)
        r = self._cmd((0x14, n >> 8, n & 0xFF, 0x20), timeout=2.0)
        return bytes(r[2:2 + n])

    def finish(self):
        try:
            self._cmd((0x11, 1, 1))
        except BootError:
            pass


def _size(buf):
    return buf[2] << 8 | buf[3]


# ── AVR109 (Caterina) ───────────────────────────────────────────────────────
class Avr109:
    name = "AVR109"

    def __init__(self, port):
        self.port = port

    def _ack(self, body, timeout=1.0):
        self.port.write(bytes(body))
        if _read(self.port, 1, timeout) != b"\r":
            raise BootError(f"AVR109: no acknowledge for '{chr(body[0])}'")

    def sync(self, tries=5):
        for _ in range(tries):
            self.port.write(b"S")
            r = _read(self.port, 7, 0.5)
            if len(r) == 7:
                return r.decode("latin-1")
            self.port.reset_input_buffer()
        return False

    def start(self):
        self.port.write(b"b")
        r = _read(self.port, 3)
        self.block = (r[1] << 8 | r[2]) if len(r) == 3 and r[:1] == b"Y" else 128
        self._ack(b"P")

    def signature(self):
        self.port.write(b"s")
        r = _read(self.port, 3)
        if len(r) != 3:
            raise BootError("AVR109: no signature")
        return r[::-1]

    def _address(self, byte_addr):
        w = byte_addr >> 1
        self._ack((ord("A"), w >> 8 & 0xFF, w & 0xFF))

    def write_page(self, addr, data):
        self._address(addr)
        n = len(data)
        self._ack(bytes((ord("B"), n >> 8, n & 0xFF, ord("F"))) + bytes(data), timeout=2.0)

    def read_page(self, addr, n):
        self._address(addr)
        self.port.write(bytes((ord("g"), n >> 8, n & 0xFF, ord("F"))))
        r = _read(self.port, n, 2.0)
        if len(r) != n:
            raise BootError("AVR109: read failed")
        return r

    def finish(self):
        try:
            self._ack(b"L")
            self._ack(b"E")                         # exit: the program starts
        except BootError:
            pass


# USB product IDs of the Caterina bootloaders (vendor 0x2341 / 0x2A03 Arduino, 0x1B4F
# SparkFun): the port is the bootloader already
CATERINA_PIDS = {(0x2341, 0x0036), (0x2341, 0x0037), (0x2A03, 0x0036), (0x2A03, 0x0037),
                 (0x2341, 0x003C), (0x1B4F, 0x9205), (0x1B4F, 0x9207)}


def port_usb_ids(port_name):
    """(vid, pid) of a USB serial port, or None."""
    try:
        from serial.tools import list_ports as lp
        for p in lp.comports():
            if p.device == port_name and p.vid is not None:
                return p.vid, p.pid
    except ImportError:
        pass
    return None


def touch_1200(port_name, open_port, ports_now, log, wait=10.0, usb_ids=port_usb_ids):
    """Caterina (Leonardo, Micro): start the bootloader and return the port it is on.

    A sketch with USB serial resets into the bootloader when its port is opened at 1200
    baud and closed; the bootloader then comes up on another port, or on the same one
    after it has gone for a moment. A program without USB has no port: then the board's
    reset button starts the bootloader. Waits up to `wait` s for its port."""
    def names():
        return {p for p, _ in ports_now()}
    before = names()
    if port_name in before and usb_ids(port_name) in CATERINA_PIDS:
        log(f"{port_name} is the bootloader already")
        return port_name
    touched = False
    if port_name in before:
        try:
            p = open_port(port_name, 1200)
            p.dtr = False
            p.close()
            touched = True
            log(f"1200 baud reset on {port_name}")
        except BootError as e:
            log(f"1200 baud reset: {e}")
    if not touched:
        log(f"Press the reset button of the board now (no port {port_name} to reset "
            "through: a program without USB serial).")
    gone = False
    t0 = time.monotonic()
    while time.monotonic() - t0 < wait:
        time.sleep(0.1)
        now = names()
        if port_name in before and port_name not in now:
            before.discard(port_name)           # back with the same name = the bootloader
            gone = True
        new = now - before
        if new:
            port = sorted(new)[0]
            log(f"Bootloader on {port}")
            time.sleep(0.3)                     # let the driver open the port
            return port
        if touched and not gone and time.monotonic() - t0 > 2.0:
            # it did not go away: no sketch with USB serial on it (maybe the bootloader)
            log(f"{port_name} did not reset; trying it as it is")
            return port_name
    raise BootError("The bootloader did not show up. Press the reset button of the board "
                    "and program again at once (Caterina waits 8 s).")


# ── upload ──────────────────────────────────────────────────────────────────
def connect(port_name, dev, protocol="auto", baud=0, log=print, open_port=open_serial,
            ports_now=list_ports):
    """Open the port, start the bootloader and check the signature: (proto, port)."""
    if protocol == "auto":
        protocol = default_protocol(dev.mmcu)
    bauds = [baud] if baud else list(default_bauds(protocol))
    if protocol == "avr109":
        port_name = touch_1200(port_name, open_port, ports_now, log)
    nominal = {}                        # baud tried -> the nominal rate it was found from
    i = 0
    while i < len(bauds):
        b = bauds[i]
        i += 1
        port = open_port(port_name, b)
        try:
            if protocol != "avr109":
                reset_by_dtr(port)
            proto = {"stk500v1": Stk500v1, "stk500v2": lambda p: Stk500v2(
                p, dev.flash_size > 0x20000), "avr109": Avr109}[protocol](port)
            hello = proto.sync(4 if b in nominal else 10)
            if not hello:
                if b not in nominal:
                    log(f"{port_name} at {b} baud: no {protocol} bootloader answers" +
                        (" (garbled answers: searching the rates around it)"
                         if getattr(proto, "heard", False) else ""))
                if getattr(proto, "heard", False) and b not in nominal:
                    # its clock is off: the rates around it, nearest first
                    near = []
                    for k in (2, 4, 6, 8, 10):
                        near += [round(b * (1 + k / 100)), round(b * (1 - k / 100))]
                    for x in near:
                        nominal[x] = b
                    bauds[i:i] = near
                port.close()
                continue
            log(f"{proto.name} bootloader on {port_name} at {b} baud"
                + (f" ({hello})" if isinstance(hello, (str, bytes)) else ""))
            if b in nominal:
                log(f"Its baud rate is {b} instead of {nominal[b]} "
                    f"({(b / nominal[b] - 1) * 100:+.0f} %: the board's clock is off, e.g. the "
                    "internal RC oscillator). Enter it in Project > Properties > Baud rate "
                    "to skip the search.")
            proto.start()
            sig = proto.signature()
            want = bytes(dev.signature[:3])
            if sig != want:
                proto.finish()
                port.close()
                raise BootError(f"Signature {sig.hex(' ').upper()}: that is no {dev.name} "
                                f"({want.hex(' ').upper()})")
            return proto, port
        except BootError:
            try:
                port.close()
            except Exception:
                pass
            raise
    tried = [b for b in bauds if b not in nominal]
    raise BootError(f"No bootloader answered on {port_name} ("
                    + ", ".join(str(b) for b in tried) + " baud"
                    + (", and the rates around them" if nominal else "") +
                    "). Is the board on that port, does it have a bootloader, and is its "
                    "TX line connected (only 0x00 bytes mean the line is held low)?")


def upload(port_name, image, dev, protocol="auto", baud=0, verify=True, log=print,
           progress=None, open_port=open_serial, ports_now=list_ports, boot_start=None):
    """Write image (bytes from 0) through the bootloader, verify it, start the program."""
    ps = dev.flash_page or 128
    if boot_start is not None and len(image) > boot_start:
        raise BootError(f"The program ({len(image)} bytes) reaches into the bootloader "
                        f"(from 0x{boot_start:X})")
    proto, port = connect(port_name, dev, protocol, baud, log, open_port, ports_now)
    try:
        pages = [(a, bytes(image[a:a + ps]).ljust(ps, b"\xff"))
                 for a in range(0, len(image), ps)]
        t0 = time.monotonic()
        total = len(pages) * (2 if verify else 1)
        for i, (a, data) in enumerate(pages):
            proto.write_page(a, data)
            if progress:
                progress(i + 1, total)
        log(f"Written {len(image)} bytes ({len(pages)} pages) in "
            f"{time.monotonic() - t0:.1f} s")
        if verify:
            for i, (a, data) in enumerate(pages):
                got = proto.read_page(a, ps)
                if got != data:
                    k = next(j for j in range(ps) if got[j:j + 1] != data[j:j + 1])
                    raise BootError(f"Verify failed at 0x{a + k:04X}: "
                                    f"read {got[k]:02X}, expected {data[k]:02X}")
                if progress:
                    progress(len(pages) + i + 1, total)
            log("Verified")
        proto.finish()
    finally:
        port.close()


def read_signature(port_name, dev, protocol="auto", baud=0, log=print, open_port=open_serial,
                   ports_now=list_ports):
    proto, port = connect(port_name, dev, protocol, baud, log, open_port, ports_now)
    try:
        sig = proto.signature()
        proto.finish()
        return sig
    finally:
        port.close()


# ── fake boards (tests) ─────────────────────────────────────────────────────
class FakeBoard:
    """A board with a bootloader behind a 'serial port' (tests without hardware)."""

    def __init__(self, protocol, signature, flash_size, page, baud=115200, boot_size=512):
        self.protocol = protocol
        self.sig = bytes(signature)
        self.flash = bytearray(b"\xff" * flash_size)
        self.flash[flash_size - boot_size:] = b"\x55" * boot_size      # the bootloader
        self.boot = flash_size - boot_size
        self.page = page
        self.baud = baud
        self.inbuf = b""
        self.out = b""
        self.addr = 0
        self.dtr = self.rts = True
        self.resets = 0
        self.started = False
        self.page_writes = 0

    def port(self, name, baud):
        board = self

        class Port:
            def __init__(self):
                self.baud = baud
                self._dtr = True
                self.rts = True

            @property
            def dtr(self):
                return self._dtr

            @dtr.setter
            def dtr(self, v):
                if self._dtr and not v and self.baud == 1200:
                    board.resets += 1
                if not self._dtr and v:
                    board.resets += 1
                self._dtr = v

            def write(self, data):
                err = abs(self.baud / board.baud - 1)
                if err < 0.025:
                    board.feed(bytes(data))
                elif err < 0.07:
                    board.out += bytes(x | 0x80 for x in b"\x14\x10")   # garbled
                return len(data)

            def read(self, n):
                if not board.out:
                    time.sleep(0.01)
                r, board.out = board.out[:n], board.out[n:]
                return r

            def reset_input_buffer(self):
                board.out = b""

            def close(self):
                pass
        return Port()

    def _write_flash(self, a, data):
        if a + len(data) > self.boot:
            return False
        self.flash[a:a + len(data)] = data
        self.page_writes += 1
        return True

    def feed(self, data):
        self.inbuf += data
        getattr(self, "_" + self.protocol)()

    def _stk500v1(self):
        b = self.inbuf
        while b:
            c = b[0]
            need = {0x30: 2, 0x50: 2, 0x51: 2, 0x75: 2, 0x55: 4}.get(c)
            if c in (0x64, 0x74):
                if len(b) < 4:
                    break
                n = b[1] << 8 | b[2]
                need = 5 + (n if c == 0x64 else 0)
            if need is None:
                b = b[1:]
                continue
            if len(b) < need:
                break
            cmd, b = b[:need], b[need:]
            if cmd[-1] != CRC_EOP:
                self.out += b"\x15"
                continue
            if c == 0x75:
                self.out += b"\x14" + self.sig + b"\x10"
            elif c == 0x55:
                self.addr = (cmd[1] | cmd[2] << 8) * 2
                self.out += b"\x14\x10"
            elif c == 0x64:
                n = cmd[1] << 8 | cmd[2]
                self._write_flash(self.addr, cmd[4:4 + n])
                self.out += b"\x14\x10"
            elif c == 0x74:
                n = cmd[1] << 8 | cmd[2]
                self.out += b"\x14" + bytes(self.flash[self.addr:self.addr + n]) + b"\x10"
            else:
                if c == 0x51:
                    self.started = True
                self.out += b"\x14\x10"
        self.inbuf = b

    def _stk500v2(self):
        b = self.inbuf
        while len(b) >= 6:
            if b[0] != 0x1B:
                b = b[1:]
                continue
            n = b[2] << 8 | b[3]
            if len(b) < 6 + n:
                break
            msg, b = b[:6 + n], b[6 + n:]
            seq, body = msg[1], msg[5:5 + n]
            c = body[0]
            if c == 0x01:
                r = bytes((1, 0, 8)) + b"AVRISP_2"
            elif c == 0x06:
                w = int.from_bytes(body[1:5], "big") & 0x7FFFFFFF
                self.addr = w * 2
                r = bytes((6, 0))
            elif c == 0x13:
                k = body[1] << 8 | body[2]
                self._write_flash(self.addr, body[10:10 + k])
                self.addr += k
                r = bytes((0x13, 0))
            elif c == 0x14:
                k = body[1] << 8 | body[2]
                r = bytes((0x14, 0)) + bytes(self.flash[self.addr:self.addr + k]) + b"\0"
                self.addr += k
            elif c == 0x1B:
                r = bytes((0x1B, 0, self.sig[body[4]], 0))
            else:
                if c == 0x11:
                    self.started = True
                r = bytes((c, 0))
            m = bytes((0x1B, seq, len(r) >> 8, len(r) & 0xFF, 0x0E)) + r
            ck = 0
            for x in m:
                ck ^= x
            self.out += m + bytes((ck,))
        self.inbuf = b

    def _avr109(self):
        b = self.inbuf
        while b:
            c = chr(b[0])
            if c in "SspPLE":
                b = b[1:]
                self.out += {"S": b"CATERIN", "s": self.sig[::-1], "p": b"S"}.get(c, b"\r")
                if c == "E":
                    self.started = True
            elif c == "b":
                b = b[1:]
                self.out += b"Y\x00\x80"
            elif c == "A":
                if len(b) < 3:
                    break
                self.addr = (b[1] << 8 | b[2]) * 2
                b = b[3:]
                self.out += b"\r"
            elif c in "Bg":
                if len(b) < 4:
                    break
                n = b[1] << 8 | b[2]
                if c == "B":
                    if len(b) < 4 + n:
                        break
                    self._write_flash(self.addr, b[4:4 + n])
                    self.addr += n
                    b = b[4 + n:]
                    self.out += b"\r"
                else:
                    self.out += bytes(self.flash[self.addr:self.addr + n])
                    self.addr += n
                    b = b[4:]
            else:
                b = b[1:]
                self.out += b"?"
        self.inbuf = b
