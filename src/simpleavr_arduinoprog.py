"""
simpleavr_arduinoprog.py - an Arduino Uno, Nano, Leonardo, Micro or Zero as ISP or UPDI
programmer (no Qt).

The board runs SimpleAVR's programmer firmware (firmware/arduinoprog: prog.c and the
prebuilt arduinoprog_*.hex / .bin, put on the board through its own bootloader with
install_firmware()). It talks over the board's serial port (Uno / Nano: 115200 baud through
the USB serial chip; Leonardo / Zero: native USB) with a small command protocol, see
prog.c. Wiring (the same Arduino pins on every board):

    ISP:  D10 -> RESET, D11 -> MOSI, D12 <- MISO, D13 -> SCK, GND, (5 V / 3.3 V)
    UPDI: D6 -> 1 kOhm -> UPDI, GND, (5 V / 3.3 V)

The Zero's pins are 3.3 V and not 5 V tolerant: its targets run at 3.3 V (or a level
shifter goes in between).

ISP reuses the FtdiDebugger's AvrIsp (simpleavr_ftdidbg) over a command queue that sends
many SPI bytes per round trip. UPDI goes through pymcuprog's SerialUPDI stack: its serial
port is replaced by a stand-in that hands each write to the board, which sends it on the
UPDI pin and returns the target's answer (pymcuprog's BREAK, a 0x00 at 300 baud, becomes
the board's 'B' command).

Nothing of this has run on a real board yet: the firmware ran in SimpleAVR's simulator
(Uno build), the PC side against simulated boards.
"""

import os
import time
import types

import simpleavr_boot as bootmod
import simpleavr_ftdidbg as fdbg

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))     # above src/
FIRMWARE_DIR = os.path.join(HERE, "firmware", "arduinoprog")
MAGIC = b"SAVRPROG"
VERSION = 1
BOARD_NAMES = {1: "Uno / Nano", 2: "Leonardo / Micro", 3: "Zero"}
LINK_BAUD = 115200

# the boards the firmware can go on: name -> (device, firmware file, bootloader protocol,
# baud (0: automatic), program start)
BOARDS = (
    ("Arduino Uno", "ATmega328P", "arduinoprog_uno.hex", "stk500v1", 115200, 0),
    ("Arduino Nano", "ATmega328P", "arduinoprog_uno.hex", "stk500v1", 0, 0),
    ("Arduino Leonardo", "ATmega32U4", "arduinoprog_leonardo.hex", "avr109", 57600, 0),
    ("Arduino Micro", "ATmega32U4", "arduinoprog_leonardo.hex", "avr109", 57600, 0),
    ("Arduino Zero (native USB port)", "ATSAMD21G18A", "arduinoprog_zero.bin", "bossa", 0,
     0x2000),
)

WIRING = ("ISP: D10 to the target's RESET, D11 to MOSI, D12 to MISO, D13 to SCK, and GND. "
          "UPDI: D6 through a 1 kOhm resistor to the target's UPDI pin, and GND. The target "
          "needs its own supply or the board's 5 V / 3.3 V pin. The Zero's pins are 3.3 V "
          "and not 5 V tolerant: a 5 V target needs a level shifter. Uno / Nano: the board "
          "resets when the port opens; that is expected (no capacitor on its RESET needed).")


class ProgError(fdbg.FtdiError):
    """A failure of the Arduino programmer (an FtdiError, so the main window's error
    handling of programmer jobs takes it)."""


def board(name):
    for b in BOARDS:
        if b[0] == name:
            return b
    return None


def firmware_path(name):
    b = board(name)
    return os.path.join(FIRMWARE_DIR, b[2]) if b else ""


# ── the link to the board ───────────────────────────────────────────────────
class Link:
    """The serial port to the board and the firmware's commands."""

    def __init__(self, port_name, log=print, open_port=bootmod.open_serial, wait=5.0):
        self.port_name, self.log = port_name, log
        self.port = None
        self.open_port, self.wait = open_port, wait
        self.board = 0
        self.buf_size = 256
        self.version = 0

    # the port
    def open(self):
        try:
            self.port = self.open_port(self.port_name, LINK_BAUD)
        except bootmod.BootError as e:
            raise ProgError(str(e))
        # the Uno / Nano reset when the port opens: their bootloader runs first
        end = time.monotonic() + self.wait
        while True:
            if self._hello():
                break
            if time.monotonic() > end:
                self.close()
                raise ProgError(
                    f"No SimpleAVR programmer firmware answers on {self.port_name}. Put it "
                    "on the board first (Program > Arduino as programmer > Install firmware).")
        self.log(f"Arduino programmer ({BOARD_NAMES.get(self.board, 'board ' + str(self.board))}"
                 f", firmware {self.version}) on {self.port_name}")
        return self

    def _hello(self):
        try:
            self.port.reset_input_buffer()
        except Exception:
            pass
        self.port.write(b"I")
        r = self._read(12, 0.4)
        i = r.find(MAGIC)
        if i != 0 or len(r) < 12:
            time.sleep(0.1)
            return False
        self.version, self.board = r[8], r[9]
        self.buf_size = max(16, r[10] | r[11] << 8)
        return True

    def close(self):
        p, self.port = self.port, None
        if p is not None:
            try:
                p.write(b"Z")
                self._read_from(p, 1, 0.3)
            except Exception:
                pass
            try:
                p.close()
            except Exception:
                pass

    def _read_from(self, p, n, timeout):
        out = b""
        end = time.monotonic() + timeout
        while len(out) < n:
            out += p.read(n - len(out))
            if time.monotonic() > end:
                break
        return out

    def _read(self, n, timeout=2.0):
        return self._read_from(self.port, n, timeout)

    def _cmd(self, data, n, timeout=2.0):
        if self.port is None:
            raise ProgError("Arduino programmer: the port is closed")
        self.port.write(bytes(data))
        r = self._read(n, timeout)
        if len(r) != n:
            raise ProgError(f"Arduino programmer: no answer to '{chr(data[0])}' "
                            f"({len(r)} of {n} bytes)")
        return r

    def _ok(self, data, timeout=2.0):
        r = self._cmd(data, 1, timeout)
        if r[0] != 0:
            raise ProgError(f"Arduino programmer: '{chr(data[0])}' failed (0x{r[0]:02X})")

    # ISP
    def isp_pins(self, on):
        self._ok(b"E" + bytes((1 if on else 0,)))

    def isp_reset(self, level):
        self._ok(b"R" + bytes((1 if level else 0,)))

    def isp_half_us(self, half_us):
        self._ok(b"S" + int(half_us).to_bytes(2, "little"))

    def spi(self, data, answer=True):
        """SPI bytes (at most buf_size): MISO bytes, or b'' when answer is False."""
        data = bytes(data)
        n = len(data)
        if answer:
            return self._cmd(b"X" + n.to_bytes(2, "little") + data, n, 2.0 + n / 1000)
        self._ok(b"W" + n.to_bytes(2, "little") + data, 2.0 + n / 1000)
        return b""

    # UPDI
    def updi_baud(self, baud):
        r = self._cmd(b"U" + int(baud).to_bytes(4, "little"), 1)
        if r[0]:
            raise ProgError(f"Arduino programmer: UPDI at {baud} baud is not possible")

    def updi_break(self, ms):
        self._ok(b"B" + int(ms).to_bytes(2, "little"), 2.0 + ms / 1000)

    def updi_transfer(self, data, baud):
        """Sends data on UPDI; returns the target's answer (without the echo)."""
        data = bytes(data)
        t = 2.0 + len(data) * 12 / baud + 0.5
        self.port.write(b"T" + len(data).to_bytes(2, "little") + data)
        hdr = self._read(2, t)
        if len(hdr) != 2:
            raise ProgError("Arduino programmer: no answer to a UPDI transfer")
        m = hdr[0] | hdr[1] << 8
        r = self._read(m, 2.0 + m * 12 / baud)
        if len(r) != m:
            raise ProgError("Arduino programmer: a UPDI answer was cut short")
        return r


# ── ISP: the FtdiDebugger's AvrIsp over the link ────────────────────────────
class _SpiQueue:
    """What AvrIsp wants of an MPSSE: spi() queues bytes, flush(n) sends them and returns
    the bytes of the reading calls."""

    def __init__(self, link):
        self.link = link
        self.hz = 0
        self.tx = bytearray()
        self.want = bytearray()

    def set_clock(self, hz):
        hz = max(1000, int(hz))
        half = 0 if hz >= 1_000_000 else -(-500_000 // hz)
        self.link.isp_half_us(half)
        self.hz = hz if half == 0 else 500_000 // half
        return self.hz

    def spi(self, data, read=True):
        self.tx += bytes(data)
        self.want += bytes((1 if read else 0,)) * len(data)

    def flush(self, nread=0, timeout=2.0):
        out = bytearray()
        tx, want = bytes(self.tx), bytes(self.want)
        self.tx, self.want = bytearray(), bytearray()
        step = self.link.buf_size
        for i in range(0, len(tx), step):
            chunk, w = tx[i:i + step], want[i:i + step]
            if any(w):
                r = self.link.spi(chunk, True)
                out += bytes(b for b, k in zip(r, w) if k)
            else:
                self.link.spi(chunk, False)
        if nread and len(out) != nread:
            raise ProgError(f"ISP: {len(out)} bytes read, {nread} expected")
        return bytes(out)


class _Pins:
    """Stands in for the FtdiDebugger's channel A where AvrIsp reaches for it."""

    def __init__(self, link):
        self.link = link
        self.m = _SpiQueue(link)

    def check_vtg(self):
        pass

    def reset(self, asserted):
        self.m.flush()
        self.link.isp_reset(0 if asserted else 1)

    def drivers_off(self):
        self.m.flush()
        self.link.isp_pins(False)

    def target_power(self):
        return True, False

    def close(self):
        pass


class ArduinoIsp(fdbg.AvrIsp):
    def __init__(self, link, dev, log=print, hz=None):
        super().__init__(_Pins(link), dev, log, hz or 250_000)

    def enter(self):
        a = self.a
        a.m.set_clock(self.hz)
        a.link.isp_pins(True)                   # RESET low, SCK low
        time.sleep(0.03)
        slower = [100_000, 25_000, 8_000]       # 8 kHz: a target on the 128 kHz oscillator
        for attempt in range(10):
            r = self.xfer(b"\xAC\x53\x00\x00")
            if r[2] == 0x53:
                return True
            a.reset(False)                      # a positive pulse on RESET, then again
            time.sleep(0.001)
            a.reset(True)
            time.sleep(0.025)
            if attempt in (2, 5, 8) and slower:
                hz = slower.pop(0)
                if hz < self.hz:
                    self.hz = a.m.set_clock(hz)
                    self.log(f"ISP: no answer, slower clock ({self.hz / 1000:g} kHz)")
        raise ProgError("ISP: the target does not enter programming mode (Programming "
                        "Enable not echoed). Check the wiring (D10 RESET, D11 MOSI, D12 MISO, "
                        "D13 SCK, GND), the target's supply and its clock fuses.")

    def leave(self):
        self.a.drivers_off()


# ── UPDI: pymcuprog's SerialUPDI with the board in place of a serial port ───
class UpdiSerial:
    """The part of pyserial's Serial that pymcuprog's UpdiPhysical uses."""

    def __init__(self, link, port=None, baudrate=115200, timeout=1.0, **_):
        self.link, self.port = link, port
        self.baudrate = baudrate
        self.timeout = timeout
        self.buf = bytearray()
        self.is_open = True
        self._baud_set = None

    def write(self, data):
        data = bytes(data)
        if self.baudrate <= 2400:               # pymcuprog's BREAK: 0x00 at 300 baud
            for b in data:
                low = 10 if b == 0 else 1       # start bit, 8 zeros, parity 0
                self.link.updi_break(max(1, -(-low * 1000 // self.baudrate)))
                self.buf.append(b)              # the echo
            return len(data)
        if self._baud_set != self.baudrate:
            self.link.updi_baud(self.baudrate)
            self._baud_set = self.baudrate
        step = self.link.buf_size
        for i in range(0, len(data), step):
            chunk = data[i:i + step]
            self.buf += chunk                   # the echo of the shared line
            self.buf += self.link.updi_transfer(chunk, self.baudrate)
        return len(data)

    def read(self, size=1):
        out = bytes(self.buf[:size])
        del self.buf[:size]
        return out

    def readline(self, size=-1):
        i = self.buf.find(b"\n")
        n = len(self.buf) if i < 0 else i + 1
        if size is not None and size >= 0:
            n = min(n, size)
        return self.read(n)

    @property
    def in_waiting(self):
        return len(self.buf)

    def reset_input_buffer(self):
        self.buf.clear()

    def flush(self):
        pass

    def close(self):
        self.is_open = False


def serial_module(link):
    """A stand-in for the pyserial module inside pymcuprog.serialupdi.physical."""
    import serial as real

    def factory(port=None, baudrate=115200, *args, **kw):
        if args:
            kw.setdefault("bytesize", args[0])
        return UpdiSerial(link, port, baudrate, **kw)
    m = types.SimpleNamespace(**{k: getattr(real, k) for k in dir(real) if k.isupper()})
    m.Serial = factory
    m.SerialException = real.SerialException
    return m


class ArduinoUpdi(fdbg.Updi):
    def __init__(self, dev, link, log=print):
        super().__init__(dev, "", log, port=link.port_name)
        self.link = link
        self._phy = self._saved = None

    def open(self):
        try:
            import pymcuprog.serialupdi.physical as phy
            from pymcuprog.backend import Backend, SessionConfig
            from pymcuprog.toolconnection import ToolSerialConnection
        except ImportError as e:
            raise ProgError(f"UPDI needs pymcuprog (pip install pymcuprog): {e}")
        self._phy, self._saved = phy, phy.serial
        phy.serial = serial_module(self.link)
        b = Backend()
        try:
            b.connect_to_tool(ToolSerialConnection(serialport=self.port, baudrate=115200))
            b.start_session(SessionConfig(self.dev.name.lower()))
        except Exception as e:
            try:
                b.disconnect_from_tool()
            except Exception:
                pass
            self._restore()
            raise ProgError(f"UPDI through the Arduino on {self.port}: "
                            f"{type(e).__name__}: {e}. Check the wiring (D6 through 1 kOhm "
                            "to UPDI, GND) and the target's supply.")
        self.backend = b
        self.log("UPDI at 115200 baud")

    def _restore(self):
        if self._phy is not None:
            self._phy.serial = self._saved
            self._phy = None

    def close(self):
        try:
            super().close()
        finally:
            self._restore()


# ── a programming session ───────────────────────────────────────────────────
def interface_for(dev):
    """'isp' or 'updi' when the Arduino programmer can program the device, else ''."""
    k = fdbg.interface_for(dev)
    return k if k in ("isp", "updi") else ""


def unsupported_text(dev):
    ifs = ", ".join(getattr(dev, "interfaces", []) or ["none"])
    return (f"The Arduino programmer cannot program the {dev.name} (its interfaces: {ifs}). "
            "It does ISP (classic AVRs) and UPDI (tinyAVR 0/1/2, megaAVR 0, AVR Dx / Ex).")


class Session(fdbg.Session):
    """fdbg.Session's operations (signature, program, erase, fuses) through the Arduino."""

    def __init__(self, dev, port_name, log=print, hz=None, open_port=bootmod.open_serial):
        super().__init__(dev, "", log, hz)
        self.kind = interface_for(dev)
        self.port_name, self.open_port = port_name, open_port
        self.link = None

    def __enter__(self):
        if not self.kind:
            raise ProgError(unsupported_text(self.dev))
        if not self.port_name:
            raise ProgError("Choose the Arduino programmer's serial port in Settings > "
                            "Programmer.")
        self.link = Link(self.port_name, self.log, self.open_port).open()
        try:
            if self.kind == "isp":
                self.p = ArduinoIsp(self.link, self.dev, self.log, self.hz)
                self.p.enter()
                self.log(f"ISP at about {self.p.a.m.hz / 1000:g} kHz")
            else:
                self.updi = ArduinoUpdi(self.dev, self.link, self.log)
                self.updi.open()
        except Exception:
            self.link.close()
            raise
        return self

    def __exit__(self, *exc):
        try:
            if self.p is not None:
                self.p.leave()
            if self.updi is not None:
                self.updi.close()
        finally:
            self.link.close()


# ── putting the firmware on the board ───────────────────────────────────────
def install_firmware(board_name, port_name, dev, log=print, **kw):
    """Writes the programmer firmware through the board's own bootloader. dev: the
    board's device (ATmega328P, ATmega32U4, ATSAMD21G18A) from the device packs."""
    b = board(board_name)
    if b is None:
        raise ProgError(f"No programmer firmware for the {board_name}")
    path = firmware_path(board_name)
    if not os.path.isfile(path):
        raise ProgError(f"{path} is missing (python firmware/arduinoprog/build.py)")
    if dev is None or dev.name.upper() != b[1].upper():
        raise ProgError(f"The {board_name} needs the {b[1]} device pack")
    log(f"Firmware {os.path.basename(path)} onto the {board_name} on {port_name}")
    if b[3] == "bossa":
        bootmod.bossa_upload(port_name, path, dev, b[5], log)
        return
    lo, data = bootmod.read_hex(path)
    bootmod.upload(port_name, b"\xff" * lo + bytes(data), dev, b[3], b[4], True, log, **kw)
