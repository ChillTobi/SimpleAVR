"""
simpleavr_ftdidbg.py - the FtdiDebugger (Projekte/FtdiDebugger: FT2232HL, one TXU0101 per
target signal) as programmer, scope and logic analyzer (no Qt).

Channel A (MPSSE):  ISP (classic AVR), TPI (ATtiny4/5/9/10/20/40); SWD / JTAG for SAM
                    through OpenOCD (its `ftdi` driver: channel A on WinUSB, see below)
Channel B:          UPDI (UART through the VCP COM port, pymcuprog), the ADS8661W scope
                    channel (MPSSE, SPI) or the 4-bit logic analyzer (async bitbang),
                    one at a time

The pin map is the one of the schematic (README of the FtdiDebugger):
  ADBUS 0 TCK_O  1 TDI_O  2 TDO_I (in)  3 TMS_O  4 RST_O  5 RST_OE  6 SWDIO_OE  7 VTG_OK (in)
  ACBUS 0 TCK_OE 1 TDI_OE 2 TMS_OE 3 TDO_EN 4 SWDIN_EN 5 TPI_OE 6 VTG_FAULT (in) 7 LED
  BDBUS 0 SCLK/TXD 1 SDI/RXD/LA0 2 SDO/RTS# 3 ADC_CS 4 LA_REQ 5..7 LA1..LA3; BCBUS0 RANGE

Drivers: with FTDI's driver both channels work through D2XX (the ftd2xx package) and
channel B also as a COM port (UPDI). OpenOCD needs channel A on WinUSB (Zadig, interface 0);
then ISP / TPI reach channel A through libusb (pyusb) instead.

Not possible with this hardware: debugging AVRs (no debugWIRE path; the UPDI and megaAVR
JTAG debug protocols are not published), PDI (XMEGA), high-voltage UPDI.

Nothing of this has run on a real FtdiDebugger yet: the board is not built. The tests use
the simulated debugger of simpleavr_ftdisim.
"""

import os
import threading
import time

import numpy as np

VID, PID = 0x0403, 0x6010
FT2232H_ID = (VID << 16) | PID


class FtdiError(Exception):
    pass


# ── ports: D2XX or libusb ───────────────────────────────────────────────────
_ft = None
_FT_ERROR = ""


def _ftd2xx():
    global _ft, _FT_ERROR
    if _ft is None and not _FT_ERROR:
        try:
            import ftd2xx
            _ft = ftd2xx
        except Exception as e:                      # no DLL / no package
            _FT_ERROR = f"FTDI D2XX is not available ({type(e).__name__}: {e})"
    return _ft


class D2xxPort:
    """One channel through FTDI's D2XX driver."""
    kind = "D2XX"

    def __init__(self, serial):
        ft = _ftd2xx()
        if ft is None:
            raise FtdiError(_FT_ERROR)
        try:
            self.dev = ft.openEx(serial.encode())
        except Exception as e:
            raise FtdiError(f"Cannot open {serial} ({e}). Is it in use (a COM port or "
                            "another program)?")
        self.serial = serial
        d = self.dev
        d.resetDevice()
        d.setUSBParameters(65536, 65536)
        d.setTimeouts(1000, 1000)
        d.setLatencyTimer(1)
        d.setFlowControl(0x0100, 0, 0)               # RTS/CTS off
        self.purge()

    def write(self, data):
        if data:
            self.dev.write(bytes(data))

    def read(self, n, timeout=1.0):
        out = b""
        end = time.monotonic() + timeout
        while len(out) < n:
            got = self.dev.read(n - len(out))
            if got:
                out += got
            elif time.monotonic() > end:
                break
        return out

    def available(self):
        return self.dev.getQueueStatus()

    def read_some(self, limit=1 << 20):
        n = min(self.dev.getQueueStatus(), limit)
        return self.dev.read(n) if n else b""

    def set_bitmode(self, mask, mode):
        self.dev.setBitMode(mask, mode)

    def set_baud(self, baud):
        self.dev.setBaudRate(int(baud))

    def set_chars(self, bits=8, parity="N", stop=1):
        self.dev.setDataCharacteristics(bits, 2 if stop == 2 else 0,
                                        {"N": 0, "O": 1, "E": 2}[parity])

    def set_latency(self, ms):
        self.dev.setLatencyTimer(max(1, min(255, int(ms))))

    def purge(self):
        self.dev.purge(1 | 2)

    def close(self):
        try:
            self.dev.setBitMode(0, 0)
        except Exception:
            pass
        try:
            self.dev.close()
        except Exception:
            pass


class UsbPort:
    """One channel through libusb (the interface is on WinUSB, e.g. for OpenOCD)."""
    kind = "libusb"
    PACKET = 512

    def __init__(self, serial_base, channel):
        try:
            import usb.core
            import usb.util
            import libusb_package
        except ImportError as e:
            raise FtdiError(f"pyusb / libusb is missing ({e})")
        self.usb = usb
        dev = None
        for d in libusb_package.find(idVendor=VID, idProduct=PID, find_all=True):
            try:
                sn = usb.util.get_string(d, d.iSerialNumber) or ""
            except Exception:
                continue
            if not serial_base or sn == serial_base:
                dev = d
                break
        if dev is None:
            raise FtdiError("No FT2232H on libusb (WinUSB) found.")
        self.dev = dev
        self.intf = 0 if channel == "A" else 1
        self.index = self.intf + 1
        self.ep_out, self.ep_in = (0x02, 0x81) if channel == "A" else (0x04, 0x83)
        try:
            usb.util.claim_interface(dev, self.intf)
        except Exception as e:
            raise FtdiError(f"Cannot claim channel {channel} through libusb ({e}). Is the "
                            "interface on WinUSB (Zadig)?")
        self.serial = (serial_base or "") + channel
        self._buf = b""
        self._ctrl(0, 0)                            # reset
        self.set_latency(1)
        self.purge()

    def _ctrl(self, req, value):
        self.dev.ctrl_transfer(0x40, req, value, self.index, None, 1000)

    def write(self, data):
        if data:
            self.dev.write(self.ep_out, bytes(data), 2000)

    def _fill(self, timeout_ms):
        try:
            raw = bytes(self.dev.read(self.ep_in, 16 * self.PACKET, timeout_ms))
        except self.usb.core.USBTimeoutError:
            return
        for i in range(0, len(raw), self.PACKET):   # every packet starts with 2 status bytes
            self._buf += raw[i + 2:i + self.PACKET]

    def read(self, n, timeout=1.0):
        end = time.monotonic() + timeout
        while len(self._buf) < n and time.monotonic() < end:
            self._fill(50)
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def available(self):
        self._fill(1)
        return len(self._buf)

    def read_some(self, limit=1 << 20):
        self._fill(5)
        out, self._buf = self._buf[:limit], self._buf[limit:]
        return out

    def set_bitmode(self, mask, mode):
        self._ctrl(0x0B, (mode << 8) | mask)

    def set_baud(self, baud):
        raise FtdiError("Baud rates through libusb are not supported here; keep channel B on "
                        "FTDI's driver.")

    def set_chars(self, bits=8, parity="N", stop=1):
        raise FtdiError("UART through libusb is not supported here.")

    def set_latency(self, ms):
        self._ctrl(0x09, max(1, min(255, int(ms))))

    def purge(self):
        self._ctrl(0, 1)
        self._ctrl(0, 2)
        self._buf = b""

    def close(self):
        try:
            self.set_bitmode(0, 0)
            self.usb.util.release_interface(self.dev, self.intf)
            self.usb.util.dispose_resources(self.dev)
        except Exception:
            pass


# tests: a function (serial_base, channel) -> port object of the simulated debugger
SIMULATOR = None


def list_debuggers():
    """[(serial_base, description, channels)] of the FT2232H devices on D2XX (channels:
    'AB', 'B' when channel A is on WinUSB)."""
    if SIMULATOR is not None or os.environ.get("SIMPLEAVR_FTDISIM") == "1":
        return [("SIMDBG", "FtdiDebugger (simulated)", "AB")]
    ft = _ftd2xx()
    out = {}
    if ft is not None:
        try:
            n = ft.createDeviceInfoList()
        except Exception:
            n = 0
        for i in range(n):
            try:
                d = ft.getDeviceInfoDetail(i)
            except Exception:
                continue
            if d.get("id") != FT2232H_ID:
                continue
            sn = (d.get("serial") or b"").decode(errors="replace")
            desc = (d.get("description") or b"").decode(errors="replace")
            if sn[-1:] in ("A", "B"):
                base, ch = sn[:-1], sn[-1]
                e = out.setdefault(base, [desc.rstrip(" AB"), ""])
                e[1] += ch
    return [(b, d, "".join(sorted(c))) for b, (d, c) in sorted(out.items())]


def choose_debugger(serial_base=""):
    """The serial base of the debugger to use: the given one; else the FT2232H named
    'FtdiDebugger' (FT_PROG); else the only FT2232H. Other boards with an FT2232H (a
    SimpleLog source, a JTAG adapter) must not get the debugger's pin settings, so with
    several and none named it raises."""
    if serial_base:
        return serial_base
    devs = list_debuggers()
    named = [d for d in devs if "ftdidebugger" in d[1].lower().replace(" ", "")]
    if len(named) == 1:
        return named[0][0]
    if len(devs) == 1 and not named:
        return devs[0][0]
    if not devs:
        return ""
    raise FtdiError("Several FT2232H are connected (" + ", ".join(
        f"{d[0]} '{d[1]}'" for d in devs) + "). Choose the FtdiDebugger in Settings > "
        "Programmer > FtdiDebugger, or name it 'FtdiDebugger' with FT_PROG.")


def open_channel(serial_base, channel):
    """A port on channel 'A' or 'B' of the debugger: D2XX, else libusb."""
    if SIMULATOR is not None:
        return SIMULATOR(serial_base, channel)
    if os.environ.get("SIMPLEAVR_FTDISIM") == "1":
        import simpleavr_ftdisim
        return simpleavr_ftdisim.shared()(serial_base, channel)
    serial_base = choose_debugger(serial_base)
    err = None
    if serial_base:
        try:
            return D2xxPort(serial_base + channel)
        except FtdiError as e:
            err = e
    try:
        return UsbPort(serial_base, channel)
    except FtdiError as e:
        raise FtdiError(f"FtdiDebugger channel {channel}: {err or e}" +
                        ("" if serial_base else " (no FT2232H found)"))


def com_port_of_b(serial_base):
    """The COM port of channel B (FTDI's VCP driver), '' when there is none."""
    try:
        from serial.tools import list_ports
    except ImportError:
        return ""
    best = ""
    for p in list_ports.comports():
        if p.vid != VID or p.pid != PID:
            continue
        sn = p.serial_number or ""
        if serial_base and sn in (serial_base + "B", serial_base):
            if sn.endswith("B") or "B" in (p.location or "")[-2:]:
                return p.device
            best = best or p.device
        elif not serial_base and sn.endswith("B"):
            best = best or p.device
    return best


# ── MPSSE ───────────────────────────────────────────────────────────────────
class Mpsse:
    """The MPSSE engine of one channel: GPIO, clocked data, buffered commands."""
    BASE_CLOCK = 30_000_000             # 60 MHz / 2, divide-by-5 off

    def __init__(self, port, hz=1_000_000):
        self.port = port
        p = port
        p.set_bitmode(0, 0)
        time.sleep(0.01)
        p.set_bitmode(0, 0x02)                      # MPSSE
        p.set_latency(1)
        time.sleep(0.02)
        p.purge()
        for bad in (0xAA, 0xAB):                    # synchronise: echo of a bad command
            p.write(bytes((bad,)))
            r = p.read(2, 0.5)
            if r != bytes((0xFA, bad)):
                raise FtdiError(f"MPSSE does not answer on {getattr(p, 'serial', '?')} "
                                f"({r.hex(' ') or 'nothing'})")
        p.write(bytes((0x8A, 0x97, 0x8D, 0x85)))   # /5 off, adaptive off, 3-phase off, no loop
        self.hz = self.set_clock(hz)
        self.q = bytearray()

    def set_clock(self, hz):
        div = max(0, min(0xFFFF, int(round(self.BASE_CLOCK / max(1, hz))) - 1))
        self.port.write(bytes((0x86, div & 0xFF, div >> 8)))
        self.hz = self.BASE_CLOCK / (div + 1)
        return self.hz

    def flush(self, nread=0, timeout=2.0):
        """Send the queued commands; read nread answer bytes."""
        q = self.q
        if nread:
            q.append(0x87)                          # send the answers now
        self.q = bytearray()
        self.port.write(q)
        if not nread:
            return b""
        r = self.port.read(nread, timeout)
        if len(r) != nread:
            raise FtdiError(f"MPSSE: {len(r)} of {nread} bytes came back")
        return r

    # queue helpers
    def gpio_low(self, value, direction):
        self.q += bytes((0x80, value & 0xFF, direction & 0xFF))

    def gpio_high(self, value, direction):
        self.q += bytes((0x82, value & 0xFF, direction & 0xFF))

    def read_gpio(self):
        self.q += b"\x81\x83"

    def spi(self, data, read=True):
        """Mode 0, MSB first: out on the falling, in on the rising edge."""
        n = len(data) - 1
        self.q += bytes((0x31 if read else 0x11, n & 0xFF, n >> 8)) + bytes(data)

    def bytes_lsb(self, data, read=False):
        """LSB first, out on the falling, in on the rising edge (TPI)."""
        n = len(data) - 1
        self.q += bytes((0x39 if read else 0x19, n & 0xFF, n >> 8)) + bytes(data)

    def bits_lsb(self, value, nbits, read=False):
        self.q += bytes((0x3B if read else 0x1B, nbits - 1, value & 0xFF))

    def clocks(self, n):
        """n clock pulses without data (n multiple of 8 above 8)."""
        while n > 0:
            if n >= 8 and n % 8 == 0:
                k = min(n // 8, 0x10000)
                self.q += bytes((0x8F, (k - 1) & 0xFF, (k - 1) >> 8))
                n -= k * 8
            else:
                k = min(n, 8)
                self.q += bytes((0x8E, k - 1))
                n -= k


# ── channel A: pins of the debugger ─────────────────────────────────────────
L_TCK, L_TDI, L_TDO, L_TMS, L_RST, L_RST_OE, L_SWDIO_OE, L_VTG = (1 << i for i in range(8))
H_TCK_OE, H_TDI_OE, H_TMS_OE, H_TDO_EN, H_SWDIN_EN, H_TPI_OE, H_FAULT, H_LED = \
    (1 << i for i in range(8))
DIR_L, DIR_H = 0x7B, 0xBF


class ChannelA:
    """Channel A with the debugger's drivers. All drivers are off (high-Z) until a protocol
    enables its own; reset is driven only while asserted (open drain)."""

    def __init__(self, serial_base="", hz=1_000_000, port=None):
        self.port = port or open_channel(serial_base, "A")
        try:
            self.m = Mpsse(self.port, hz)
        except Exception:
            self.port.close()
            raise
        self.lo, self.hi = 0, 0
        self.apply()

    def apply(self):
        self.m.gpio_low(self.lo, DIR_L)
        self.m.gpio_high(self.hi, DIR_H)

    def pins(self):
        """(low byte, high byte) as read."""
        self.m.read_gpio()
        r = self.m.flush(2)
        return r[0], r[1]

    def target_power(self):
        """(VTG present, supply fuse tripped)."""
        lo, hi = self.pins()
        return bool(lo & L_VTG), not hi & H_FAULT

    def check_vtg(self):
        ok, fault = self.target_power()
        if fault:
            raise FtdiError("The target supply fuse of the FtdiDebugger is off (overload).")
        if not ok:
            raise FtdiError("No target voltage (VTG). Power the target, or fit JP1 for the "
                            "debugger's 3.3 V / 5 V.")

    def reset(self, asserted):
        if asserted:
            self.lo = (self.lo & ~L_RST) | L_RST_OE
        else:
            self.lo &= ~L_RST_OE
        self.apply()

    def drivers_off(self):
        self.lo &= ~(L_RST_OE | L_SWDIO_OE)
        self.hi = 0
        self.apply()
        self.m.flush()

    def close(self):
        try:
            self.drivers_off()
        except Exception:
            pass
        self.port.close()


# ── ISP (SPI serial programming of classic AVRs) ────────────────────────────
class AvrIsp:
    """AVR serial programming over MOSI / MISO / SCK with RESET held low."""

    def __init__(self, a: ChannelA, dev, log=print, hz=None):
        self.a, self.dev, self.log = a, dev, log
        self.hz = hz or 250_000

    def enter(self):
        a = self.a
        a.check_vtg()
        a.m.set_clock(self.hz)
        a.lo = (a.lo & ~(L_TCK | L_TDI)) | L_RST_OE     # SCK low, reset asserted
        a.lo &= ~L_RST
        a.hi = H_TCK_OE | H_TDI_OE | H_TDO_EN | H_LED
        a.apply()
        a.m.flush()
        time.sleep(0.03)
        for attempt in range(8):
            r = self.xfer(b"\xAC\x53\x00\x00")
            if r[2] == 0x53:
                return True
            # a positive pulse on RESET, then try again (datasheet: serial programming)
            a.reset(False)
            a.m.flush()
            time.sleep(0.001)
            a.reset(True)
            a.m.flush()
            time.sleep(0.025)
            if attempt == 3 and self.hz > 100_000:
                self.hz = a.m.set_clock(100_000)
                self.log("ISP: no answer, slower clock (100 kHz)")
        raise FtdiError("ISP: the target does not enter programming mode (Programming "
                        "Enable not echoed). Check the cable, VTG and the clock fuses; an "
                        "SCK below a quarter of the target clock is needed.")

    def leave(self):
        self.a.reset(False)
        self.a.drivers_off()

    def xfer(self, data):
        self.a.m.spi(data)
        return self.a.m.flush(len(data))

    def cmd(self, b0, b1=0, b2=0, b3=0):
        return self.xfer(bytes((b0, b1 & 0xFF, b2 & 0xFF, b3 & 0xFF)))[3]

    def wait_ready(self, timeout=0.1):
        end = time.monotonic() + timeout
        while True:
            if not self.cmd(0xF0) & 1:
                return
            if time.monotonic() > end:
                raise FtdiError("ISP: the target stays busy")
            time.sleep(0.001)

    def signature(self):
        return bytes(self.cmd(0x30, 0, i) for i in range(3))

    def chip_erase(self):
        self.xfer(b"\xAC\x80\x00\x00")
        time.sleep(0.01)
        self.wait_ready(0.5)

    def _ext(self, waddr):
        if self.dev.flash_size > 0x20000:
            self.xfer(bytes((0x4D, 0, (waddr >> 16) & 0xFF, 0)))

    def write_flash(self, image, progress=None):
        ps = self.dev.flash_page or 128
        pages = [a for a in range(0, len(image), ps) if any(b != 0xFF for b in image[a:a + ps])]
        for n, addr in enumerate(pages):
            page = bytes(image[addr:addr + ps]).ljust(ps, b"\xFF")
            m = self.a.m
            w0 = addr // 2
            self._ext(w0)
            for i in range(0, ps, 2):
                w = (w0 + i // 2) & 0xFFFF
                m.spi(bytes((0x40, w >> 8, w & 0xFF, page[i])), read=False)
                m.spi(bytes((0x48, w >> 8, w & 0xFF, page[i + 1])), read=False)
            w = w0 & 0xFFFF
            m.spi(bytes((0x4C, w >> 8, w & 0xFF, 0)), read=False)
            m.flush()
            time.sleep(0.003)
            self.wait_ready(0.05)
            if progress:
                progress(n + 1, len(pages))
        return len(pages)

    def read_flash(self, start, n):
        out = bytearray()
        m = self.a.m
        chunk = 256
        for a in range(start, start + n, chunk):
            k = min(chunk, start + n - a)
            self._ext(a // 2)
            for i in range(a, a + k):
                w = (i // 2) & 0xFFFF
                m.spi(bytes((0x28 if i & 1 else 0x20, w >> 8, w & 0xFF, 0)))
            r = m.flush(4 * k)
            out += r[3::4]
        return bytes(out)

    def verify_flash(self, image):
        ps = self.dev.flash_page or 128
        for addr in range(0, len(image), ps):
            want = bytes(image[addr:addr + ps])
            if all(b == 0xFF for b in want):
                continue
            got = self.read_flash(addr, len(want))
            if got != want:
                i = next(k for k in range(len(want)) if got[k] != want[k])
                raise FtdiError(f"Verify failed at 0x{addr + i:X}: read 0x{got[i]:02X}, "
                                f"expected 0x{want[i]:02X}")

    # fuses: (read command, write command) by register name
    _FUSE = {"LOW": ((0x50, 0x00), 0xA0), "HIGH": ((0x58, 0x08), 0xA8),
             "EXTENDED": ((0x50, 0x08), 0xA4)}

    def read_fuses(self):
        """Fuse bytes in the order of their offsets (as atprogram reads them)."""
        out = []
        for r in sorted(self.dev.fuses, key=lambda r: r.offset):
            rc = self._FUSE.get(r.name.upper())
            if rc is None:
                raise FtdiError(f"ISP: unknown fuse register {r.name}")
            out.append(self.cmd(rc[0][0], rc[0][1], 0))
        return out

    def write_fuses(self, vals):
        old = self.read_fuses()
        for r in sorted(self.dev.fuses, key=lambda r: r.offset):
            v = vals[r.offset]
            if v == old[r.offset]:
                continue
            self.xfer(bytes((0xAC, self._FUSE[r.name.upper()][1], 0, v)))
            time.sleep(0.005)
            self.wait_ready(0.05)
        if self.read_fuses() != list(vals):
            raise FtdiError("ISP: the fuses did not verify")

    def read_lock(self):
        return self.cmd(0x58, 0, 0)


# ── TPI (ATtiny4/5/9/10/20/40) ──────────────────────────────────────────────
TPI_NVM_KEY = bytes((0xFF, 0x88, 0xD8, 0xCD, 0x45, 0xAB, 0x89, 0x12))   # 0x1289AB45CDD888FF
TPISR, TPIPCR = 0x00, 0x02
NVMCMD_CHIP_ERASE, NVMCMD_SECTION_ERASE, NVMCMD_WORD_WRITE = 0x10, 0x14, 0x1D
TPI_FLASH, TPI_CONFIG, TPI_SIGNATURE, TPI_LOCK = 0x4000, 0x3F40, 0x3FC0, 0x3F00


def tpi_frame(byte):
    """12 bit TPI frame + 4 idle bits, LSB first: start 0, data, even parity, 2 stop."""
    par = bin(byte).count("1") & 1
    v = (byte << 1) | (par << 9) | (0b11 << 10) | (0xF << 12)
    return bytes((v & 0xFF, v >> 8))


def tpi_parse(raw):
    """The data byte of the first frame in raw (LSB first bit stream), or None."""
    bits = [(b >> i) & 1 for b in raw for i in range(8)]
    try:
        s = bits.index(0)
    except ValueError:
        return None
    if s + 12 > len(bits):
        return None
    data = sum(bits[s + 1 + i] << i for i in range(8))
    if bits[s + 9] != (bin(data).count("1") & 1) or bits[s + 10] != 1 or bits[s + 11] != 1:
        return None
    return data


class AvrTpi:
    """TPI programming: clock on TCK, data on the MISO / TPIDATA pin (driven through 1k by
    U12, read back over U13), RESET low."""

    def __init__(self, a: ChannelA, dev, log=print, hz=250_000):
        self.a, self.dev, self.log = a, dev, log
        self.hz = hz
        self.guard_bits = 128 + 2
        io = {}
        for name in ("NVMCSR", "NVMCMD"):
            addr = dev.reg(name) if hasattr(dev, "reg") else None
            io[name] = addr if addr is not None and addr < 0x40 else None
        self.nvmcsr = io["NVMCSR"] if io["NVMCSR"] is not None else 0x32
        self.nvmcmd = io["NVMCMD"] if io["NVMCMD"] is not None else 0x33

    def _send(self, *bytes_):
        for b in bytes_:
            fr = tpi_frame(b)
            self.a.m.bytes_lsb(fr[:1])
            self.a.m.bits_lsb(fr[1], 4)               # the frame only: the answer may follow
        self.a.m.flush()

    def _recv(self):
        n = (self.guard_bits + 12 + 16 + 7) // 8
        self.a.m.bytes_lsb(b"\xFF" * n, read=True)
        r = self.a.m.flush(n)
        v = tpi_parse(r)
        if v is None:
            raise FtdiError(f"TPI: no valid answer ({r.hex(' ')})")
        return v

    def _idle(self, n=16):
        self.a.m.bytes_lsb(b"\xFF" * ((n + 7) // 8))
        self.a.m.flush()

    def sldcs(self, a):
        self._send(0x80 | a)
        return self._recv()

    def sstcs(self, a, v):
        self._send(0xC0 | a, v)

    def sout(self, a, v):
        self._send(0x90 | ((a & 0x30) << 1) | (a & 0x0F), v)

    def sin(self, a):
        self._send(0x10 | ((a & 0x30) << 1) | (a & 0x0F))
        return self._recv()

    def set_ptr(self, addr):
        self._send(0x68, addr & 0xFF, 0x69, addr >> 8)

    def sld_inc(self):
        self._send(0x24)
        return self._recv()

    def sst_inc(self, v):
        self._send(0x64, v)

    def enter(self):
        a = self.a
        a.check_vtg()
        a.m.set_clock(self.hz)
        a.lo = (a.lo & ~(L_TCK | L_RST)) | L_TDI | L_RST_OE     # data idle high, reset low
        a.hi = H_TCK_OE | H_TPI_OE | H_TDO_EN | H_LED
        a.apply()
        a.m.flush()
        time.sleep(0.03)
        self._idle(32)                              # at least 16 idle bits: TPI on
        self.sstcs(TPIPCR, 0x07)                    # guard time: the 2 idle bits only
        self.guard_bits = 2
        self._send(0xE0, *TPI_NVM_KEY)              # SKEY
        for _ in range(50):
            if self.sldcs(TPISR) & 0x02:            # NVMEN
                return True
            time.sleep(0.002)
        raise FtdiError("TPI: the NVM programming interface does not come on")

    def leave(self):
        try:
            self.sstcs(TPISR, 0x00)
        except FtdiError:
            pass
        self.a.reset(False)
        self.a.drivers_off()

    def wait_nvm(self, timeout=0.2):
        end = time.monotonic() + timeout
        while self.sin(self.nvmcsr) & 0x80:         # NVMBSY
            if time.monotonic() > end:
                raise FtdiError("TPI: the NVM stays busy")

    def read(self, addr, n):
        self.set_ptr(addr)
        return bytes(self.sld_inc() for _ in range(n))

    def signature(self):
        return self.read(TPI_SIGNATURE, 3)

    def chip_erase(self):
        self.sout(self.nvmcmd, NVMCMD_CHIP_ERASE)
        self.set_ptr(TPI_FLASH + 1)
        self._send(0x60, 0xFF)                      # SST: a dummy write starts the erase
        self.wait_nvm(0.5)

    def write_flash(self, image, progress=None):
        words = [i for i in range(0, len(image), 2) if image[i:i + 2] != b"\xFF\xFF"]
        self.sout(self.nvmcmd, NVMCMD_WORD_WRITE)
        for n, i in enumerate(words):
            self.set_ptr(TPI_FLASH + i)
            w = bytes(image[i:i + 2]).ljust(2, b"\xFF")
            self.sst_inc(w[0])
            self.sst_inc(w[1])
            self.wait_nvm()
            if progress and n % 32 == 0:
                progress(n + 1, len(words))
        return len(words)

    def verify_flash(self, image):
        got = self.read(TPI_FLASH, len(image))
        for i, (g, w) in enumerate(zip(got, image)):
            if g != w:
                raise FtdiError(f"Verify failed at 0x{i:X}: read 0x{g:02X}, expected 0x{w:02X}")

    def read_fuses(self):
        n = max([r.offset for r in self.dev.fuses] + [0]) + 1
        return list(self.read(TPI_CONFIG, n))

    def write_fuses(self, vals):
        self.sout(self.nvmcmd, NVMCMD_SECTION_ERASE)
        self.set_ptr(TPI_CONFIG + 1)
        self._send(0x60, 0xFF)
        self.wait_nvm()
        self.sout(self.nvmcmd, NVMCMD_WORD_WRITE)
        for i in range(0, len(vals), 2):
            self.set_ptr(TPI_CONFIG + i)
            self.sst_inc(vals[i])
            self.sst_inc(vals[i + 1] if i + 1 < len(vals) else 0xFF)
            self.wait_nvm()
        if self.read_fuses() != list(vals):
            raise FtdiError("TPI: the configuration byte did not verify")


# ── the protocol for a device ───────────────────────────────────────────────
def interface_for(dev):
    """'isp', 'tpi', 'updi', 'swd' (SAM) or '' when the FtdiDebugger cannot program it."""
    if dev is None:
        return ""
    if getattr(dev, "is_arm", False):
        return "swd"
    ifs = {i.lower() for i in getattr(dev, "interfaces", [])}
    for i in ("updi", "isp", "tpi"):
        if i in ifs:
            return i
    return ""


def unsupported_text(dev):
    ifs = ", ".join(getattr(dev, "interfaces", []) or ["none"])
    return (f"The FtdiDebugger cannot program the {dev.name} (its interfaces: {ifs}). It "
            "does ISP, TPI and UPDI for AVRs and SWD / JTAG for SAM; PDI (XMEGA) and "
            "high-voltage modes are not in its hardware.")


class Session:
    """Programming session for one AVR device: ISP or TPI on channel A, UPDI on B."""

    def __init__(self, dev, serial_base="", log=print, hz=None):
        self.dev, self.log = dev, log
        self.kind = interface_for(dev)
        self.serial = serial_base
        self.hz = hz
        self.a = self.p = None
        self.updi = None

    def __enter__(self):
        k = self.kind
        if k in ("isp", "tpi"):
            self.a = ChannelA(self.serial)
            try:
                self.p = (AvrIsp if k == "isp" else AvrTpi)(self.a, self.dev, self.log,
                                                            self.hz or 250_000)
                self.p.enter()
            except Exception:
                self.a.close()
                raise
            self.log(f"FtdiDebugger {k.upper()} at {self.a.m.hz / 1000:.0f} kHz "
                     f"({self.a.port.kind})")
        elif k == "updi":
            self.updi = Updi(self.dev, self.serial, self.log)
            self.updi.open()
        else:
            raise FtdiError(unsupported_text(self.dev))
        return self

    def __exit__(self, *exc):
        if self.p is not None:
            try:
                self.p.leave()
            finally:
                self.a.close()
        if self.updi is not None:
            self.updi.close()

    # operations
    def signature(self):
        return self.updi.signature() if self.updi else self.p.signature()

    def check_signature(self):
        sig = self.signature()
        want = bytes(self.dev.signature or b"")
        if want and sig != want:
            raise FtdiError(f"Signature {sig.hex(' ').upper()} is not the {self.dev.name}'s "
                            f"({want.hex(' ').upper()})")
        return sig

    def program(self, image, hexfile, progress=None):
        if self.updi:
            self.updi.program(hexfile)
            return
        self.check_signature()
        self.log("Chip erase")
        self.p.chip_erase()
        if isinstance(self.p, AvrIsp):
            self.p.enter()                          # some parts leave programming mode
        n = self.p.write_flash(image, progress)
        self.log(f"Written {len(image)} bytes ({n} {'pages' if self.kind == 'isp' else 'words'})")
        self.p.verify_flash(image)
        self.log("Verified")

    def erase(self):
        if self.updi:
            self.updi.erase()
        else:
            self.p.chip_erase()

    def read_fuses(self):
        return self.updi.read_fuses() if self.updi else self.p.read_fuses()

    def write_fuses(self, vals):
        if self.updi:
            self.updi.write_fuses(vals)
        else:
            self.p.write_fuses(vals)


# ── UPDI through channel B's COM port (pymcuprog) ───────────────────────────
class Updi:
    def __init__(self, dev, serial_base="", log=print, port=""):
        self.dev, self.log = dev, log
        self.port = port or com_port_of_b(choose_debugger(serial_base))
        self.backend = None

    def open(self):
        if not self.port:
            raise FtdiError("UPDI: channel B of the FtdiDebugger has no COM port (FTDI's VCP "
                            "driver must be on for interface B).")
        try:
            from pymcuprog.backend import Backend, SessionConfig
            from pymcuprog.toolconnection import ToolSerialConnection
        except ImportError as e:
            raise FtdiError(f"UPDI needs pymcuprog (pip install pymcuprog): {e}")
        b = Backend()
        try:
            b.connect_to_tool(ToolSerialConnection(serialport=self.port, baudrate=115200))
            b.start_session(SessionConfig(self.dev.name.lower()))
        except Exception as e:
            try:
                b.disconnect_from_tool()
            except Exception:
                pass
            raise FtdiError(f"UPDI on {self.port}: {type(e).__name__}: {e}")
        self.backend = b
        self.log(f"FtdiDebugger UPDI on {self.port} (115200 baud)")

    def close(self):
        b, self.backend = self.backend, None
        if b is not None:
            for f in (b.end_session, b.disconnect_from_tool):
                try:
                    f()
                except Exception:
                    pass

    def signature(self):
        # pymcuprog returns the signature little endian (also checks it against the device)
        return bytes(self.backend.read_device_id())[::-1][:3]

    def program(self, hexfile):
        b = self.backend
        self.log("Chip erase")
        b.erase()
        self.log(f"Write {os.path.basename(hexfile)}")
        b.write_hex_to_target(hexfile)
        if not b.verify_hex(hexfile):
            raise FtdiError("UPDI: verify failed")
        self.log("Verified")

    def erase(self):
        self.backend.erase()

    def read_fuses(self):
        n = max([r.offset for r in self.dev.fuses] + [0]) + 1
        res = self.backend.read_memory("fuses", 0, n)
        return list(res[0].data[:n])

    def write_fuses(self, vals):
        self.backend.write_memory(bytes(vals), "fuses", 0)


# ── OpenOCD (SAM: SWD / JTAG on channel A) ──────────────────────────────────
def openocd_interface(serial_base="", transport="swd", khz=1000):
    """OpenOCD commands for the debugger (OpenOCD 0.10 syntax: interface ftdi, ftdi_*)."""
    c = ["interface ftdi", f"ftdi_vid_pid 0x{VID:04x} 0x{PID:04x}", "ftdi_channel 0"]
    if serial_base:
        c.append(f"ftdi_serial {serial_base}")
    if transport == "jtag":
        c.append("ftdi_layout_init 0x0F18 0xBF7B")      # TCK/TDI/TMS drivers, TDO receiver
    else:
        c.append("ftdi_layout_init 0x1110 0xBF7B")      # TCK driver, SWDIO receiver
        c.append("ftdi_layout_signal SWDIO_OE -data 0x0040")
    c += ["ftdi_layout_signal nSRST -data 0x0010 -oe 0x0020",
          "ftdi_layout_signal LED -data 0x8000",
          f"transport select {transport}", f"adapter_khz {int(khz)}",
          "reset_config srst_only srst_open_drain"]
    return c


# ── channel B: scope (ADS8661W) and logic analyzer ──────────────────────────
ADC_BITS = 12
ADC_FSR = 2 * 12.288                    # ±3 × 4.096 V at the ADC pins
ADC_LSB = ADC_FSR / (1 << ADC_BITS)     # 6 mV
# input divider (README): 1:3 = 9.92k / 29.92k, 1:1 = 1.2M / 1.22M (the ADC's input)
RANGES = {"37": ("±37 V (1:3)", 9.92 / 29.92), "12": ("±12.5 V (1:1)", 1.2 / 1.22)}
ADC_RATES = (10_000, 20_000, 50_000, 100_000, 200_000, 500_000)
LA_RATES = (10_000, 50_000, 100_000, 200_000, 500_000, 1_000_000, 2_000_000)
B_DIR_ADC = 0x1B                        # SCLK, SDI (MOSI), CS, LA_REQ out; SDO in
B_CS, B_LA_REQ = 0x08, 0x10
# scope + logic: BD1 is an input (LA0 through RN2; the ADC ignores SDI in 16-clock frames),
# LA_REQ high, BD5..7 inputs; one GPIO read after every ADC frame samples LA0..LA3
B_DIR_MIX = 0x19
RANGE_SEL_REG = 0x14


def adc_command(op7, addr, data):
    """32-bit command word (B31..25 opcode, B24..16 9-bit address, B15..0 data)."""
    return ((op7 & 0x7F) << 25) | ((addr & 0x1FF) << 16) | (data & 0xFFFF)


WRITE_HWORD = 0b1101000


class _Stream(threading.Thread):
    """Reads channel B in a thread and hands blocks of samples (numpy rows) to sink(rows);
    rate is the measured sample rate once known."""

    def __init__(self, sink, serial_base=""):
        super().__init__(daemon=True)
        self.sink = sink
        self.serial = serial_base
        self.port = None
        self._stop = threading.Event()
        self.error = None
        self.rate = 0.0
        self.samples = 0
        self.ready = threading.Event()

    def stop(self):
        self._stop.set()

    def run(self):
        try:
            self.port = open_channel(self.serial, "B")
            self.setup()
            self.loop()
        except Exception as e:
            self.error = f"{type(e).__name__}: {e}"
        finally:
            self.ready.set()
            try:
                self.teardown()
            except Exception:
                pass
            if self.port is not None:
                self.port.close()

    def teardown(self):
        pass


LA_BITS = (1, 5, 6, 7)                  # LA0..LA3 on BDBUS
_LA_LUT = np.array([[(v >> b) & 1 for b in LA_BITS] for v in range(256)], np.uint8)


class AdcStream(_Stream):
    """ADS8661W through MPSSE: every sample is one 16-clock frame (12 data bits, the
    result of the conversion started by the frame before), CS high for at least the
    conversion time, padded to the wanted rate. The commands of a block are always the
    same, so one bytes object is sent again and again; the true rate is measured.

    la=True: scope and logic analyzer together. After each frame the GPIO byte of BDBUS
    is read too, so LA0..LA3 are sampled at the ADC's rate (rows: code, LA0..LA3)."""
    BLOCK = 4096

    def __init__(self, sink, rate=100_000, rng="37", serial_base="", la=False):
        super().__init__(sink, serial_base)
        self.want = rate
        self.rng = rng
        self.la = la
        self.calib_s = 0.25

    def setup(self):
        p = self.port
        m = self.m = Mpsse(p, 30_000_000)
        m.gpio_low(B_CS, B_DIR_ADC)                 # CS high, LA_REQ low
        m.gpio_high(0x01 if self.rng == "12" else 0x00, 0x01)    # BC0: relay (1:1 when on)
        # SPI-00 is the power-up protocol: write RANGE_SEL_REG = ±3 × VREF, external ref
        w = adc_command(WRITE_HWORD, RANGE_SEL_REG, 0x0040)
        m.gpio_low(0, B_DIR_ADC)
        m.spi(w.to_bytes(4, "big"), read=False)
        m.gpio_low(B_CS, B_DIR_ADC)
        m.clocks(32)
        m.flush()
        time.sleep(0.02)                            # relay (G6K: 3 ms) and reference
        clocks = int(round(m.hz / self.want))
        pad = max(24, clocks - 16 - 6)              # ≥ 550 ns conversion: 17 clocks at 30 MHz
        pad = (pad + 7) // 8 * 8 if pad > 8 else pad
        one = bytearray()
        if self.la:
            lo, d = B_LA_REQ, B_DIR_MIX             # the LA translator on, BD1 an input
            m.gpio_low(B_CS | lo, d)
            m.flush()
        else:
            lo, d = 0, B_DIR_ADC
        one += bytes((0x80, lo, d))                 # CS low
        one += bytes((0x20, 0x01, 0x00))            # read 2 bytes (in on the rising edge)
        one += bytes((0x80, B_CS | lo, d))          # CS high: conversion starts
        if self.la:
            one += b"\x81"                          # the LA inputs
        k = pad // 8
        one += bytes((0x8F, (k - 1) & 0xFF, (k - 1) >> 8)) if pad >= 8 else bytes((0x8E, pad - 1))
        self.block = bytes(one) * self.BLOCK
        self.nominal = m.hz / (16 + pad)

    def loop(self):
        p = self.port
        bps = 3 if self.la else 2                   # bytes per sample
        nb = bps * self.BLOCK
        inflight = 0
        t0 = None
        first = 0
        calibrating = True
        while not self._stop.is_set():
            while inflight < 4:
                p.write(self.block)
                inflight += 1
            data = p.read(nb, 1.0)
            if len(data) < nb:
                raise FtdiError("ADC: the data stopped")
            inflight -= 1
            raw = np.frombuffer(data, np.uint8).reshape(-1, bps)
            codes = ((raw[:, 0].astype(np.uint16) << 4) | (raw[:, 1] >> 4)).astype(np.uint16)
            now = time.perf_counter()
            self.samples += len(codes)
            if t0 is None:                          # time from the end of the first block
                t0, first = now, self.samples
                continue
            if calibrating:
                if now - t0 >= self.calib_s:
                    self.rate = (self.samples - first) / (now - t0)
                    calibrating = False
                    self.ready.set()
                continue                            # the first samples only time the rate
            if self.la:
                self.sink(np.column_stack((codes, _LA_LUT[raw[:, 2]])))
            else:
                self.sink(codes.reshape(-1, 1))

    def teardown(self):
        try:
            self.m.gpio_high(0x00, 0x01)            # relay off: the safe 1:3 range
            self.m.gpio_low(B_CS, B_DIR_ADC)
            self.m.flush()
        except Exception:
            pass


class LaStream(_Stream):
    """Async bitbang: BD4 (LA_REQ) the only output, high = the LA translator on; every
    byte read is one sample of BDBUS. The rate comes from the baud rate and is measured."""

    def __init__(self, sink, rate=1_000_000, serial_base=""):
        super().__init__(sink, serial_base)
        self.want = rate
        self.calib_s = 0.5

    def setup(self):
        p = self.port
        p.set_bitmode(0, 0)
        time.sleep(0.01)
        p.set_baud(max(300, int(self.want // 16)))  # bitbang clock = 16 × baud (measured)
        p.set_bitmode(B_LA_REQ, 0x01)               # async bitbang, BD4 output
        p.write(bytes((B_LA_REQ,)))                 # LA_REQ high
        p.set_latency(2)
        p.purge()
        self.nominal = self.want

    WARMUP_S = 0.15                     # the first data are not timed (start-up stalls)
    MAX_CALIB_S = 2.0

    def loop(self):
        """The bitbang clock is fixed, so the rate is timed from the samples that arrive.
        A stall of this thread (the GUI starting up) makes the samples arrive late, in one
        lump: the timing skips a warm-up and keeps going while the result is far from the
        asked rate, up to MAX_CALIB_S."""
        p = self.port
        t_start = None
        t0 = None
        calibrating = True
        small = max(64, int(self.want * 0.01))      # 10 ms of samples: the reader caught up
        while not self._stop.is_set():
            before = time.perf_counter()
            data = p.read_some()
            if not data:
                time.sleep(0.001)
                continue
            now = time.perf_counter()
            self.samples += len(data)
            if t_start is None:
                t_start = now
            if calibrating:
                # timed between two reads that found the buffer nearly empty and took no
                # time (no stall of this thread in between): there the samples received
                # are (almost) all the chip has taken
                caught_up = len(data) <= small and now - before < 0.005
                if t0 is None:
                    if now - t_start >= self.WARMUP_S and caught_up:
                        t0, n0 = now, self.samples
                    continue
                dt = now - t0
                if (dt >= self.calib_s and caught_up) or dt >= self.MAX_CALIB_S:
                    self.rate = (self.samples - n0) / dt
                    calibrating = False
                    self.ready.set()
                continue
            self.sink(_LA_LUT[np.frombuffer(data, np.uint8)])

    def teardown(self):
        try:
            self.port.write(b"\x00")                # LA_REQ low: translator off
            self.port.set_bitmode(0, 0)
        except Exception:
            pass
