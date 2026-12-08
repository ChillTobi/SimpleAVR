"""
simpleavr_ftdisim.py - a simulated FtdiDebugger for tests (SIMPLEAVR_FTDISIM=1 or
simpleavr_ftdidbg.SIMULATOR = FtdiSim(...)).

Channel A: an MPSSE interpreter with a classic AVR on ISP (signature, flash pages,
fuses, chip erase) and a TPI target (ATtiny10 like) behind the debugger's pins.
Channel B: the ADS8661 (a 1 kHz sine of the chosen amplitude, 12-bit codes, MSB first)
in MPSSE mode, and in async bitbang mode the four LA inputs (counter patterns).
Timing is not simulated; the stream rate is limited by a sample clock.
"""

import math
import threading
import time

import numpy as np


class IspTarget:
    def __init__(self, signature=(0x1E, 0x95, 0x0F), flash=32768, page=128,
                 fuses=(0xFF, 0xDA, 0xFD), lock=0xFF):
        self.sig = bytes(signature)
        self.flash = bytearray(b"\xFF" * flash)
        self.page = page
        self.buf = bytearray(b"\xFF" * page)
        self.fuses = list(fuses)
        self.lock = lock
        self.prog = False
        self.ext = 0
        self.log = []

    def xfer(self, cmd):
        """4 bytes in, 4 bytes out (the AVR echoes byte 1 in byte 2 ... )."""
        a, b, c, d = cmd
        out = [0, a, b, 0]
        if not self.prog:
            if a == 0xAC and b == 0x53:
                self.prog = True
                out[2] = 0x53
            return bytes(out)
        if a == 0xAC and b == 0x53:
            out[2] = 0x53
        elif a == 0x30:
            out[3] = self.sig[c % 3]
        elif a == 0xAC and b == 0x80:
            self.flash[:] = b"\xFF" * len(self.flash)
            self.log.append("erase")
        elif a == 0xF0:
            out[3] = 0
        elif a == 0x4D:
            self.ext = c
        elif a in (0x40, 0x48):
            w = c & (self.page // 2 - 1)
            self.buf[2 * w + (a == 0x48)] = d
        elif a == 0x4C:
            w = ((self.ext << 16) | (b << 8) | c) & ~(self.page // 2 - 1)
            self.flash[2 * w:2 * w + self.page] = bytes(
                x & y for x, y in zip(self.flash[2 * w:2 * w + self.page], self.buf))
            self.buf[:] = b"\xFF" * self.page
            self.log.append(f"page {2 * w:X}")
        elif a in (0x20, 0x28):
            w = (self.ext << 16) | (b << 8) | c
            out[3] = self.flash[2 * w + (a == 0x28)]
        elif (a, b) == (0x50, 0x00):
            out[3] = self.fuses[0]
        elif (a, b) == (0x58, 0x08):
            out[3] = self.fuses[1]
        elif (a, b) == (0x50, 0x08):
            out[3] = self.fuses[2]
        elif (a, b) == (0x58, 0x00):
            out[3] = self.lock
        elif a == 0xAC and b in (0xA0, 0xA8, 0xA4):
            self.fuses[{0xA0: 0, 0xA8: 1, 0xA4: 2}[b]] = d
            self.log.append(f"fuse {b:X}={d:02X}")
        return bytes(out)


class Adc:
    def __init__(self, volts=5.0, hz=1000.0):
        self.volts, self.hz = volts, hz
        self.t = 0.0
        self.range_reg = None
        self.relay = False

    def code(self, rate):
        ratio = 1.2 / 1.22 if self.relay else 9.92 / 29.92
        v = self.volts * math.sin(2 * math.pi * self.hz * self.t) * ratio
        self.t += 1.0 / rate
        return max(0, min(4095, int(round(v / 0.006)) + 2048))


def _make_pattern():
    """20 ms of the LA inputs at 1 MS/s, repeated:
    1 ms   LA0 UART 115200 8N1 "Hello SimpleAVR"
    6 ms   LA1 / LA2 = SCL / SDA of an I2C write to 0x50 at 100 kHz
    10 ms  SPI mode 0 at 100 kHz: LA1 SCK, LA2 MOSI, LA0 MISO, LA3 CS (JEDEC read ID:
           MOSI 9F 00 00 00, MISO FF EF 40 18)
    14 ms  LA3 a 10 kHz square wave (else high: CS idle)"""
    n = 20_000
    la0 = np.ones(n, np.uint8)
    pos = 1000.0
    spb = 1e6 / 115200
    for ch in b"Hello SimpleAVR\r\n":
        for b in [0] + [(ch >> i) & 1 for i in range(8)] + [1]:
            la0[int(pos):int(pos + spb)] = b
            pos += spb
        pos += 3 * spb
    scl = np.ones(n, np.uint8)
    sda = np.ones(n, np.uint8)
    t = 6000
    q = 2                                           # quarter bit: 2.5 us -> 100 kHz
    def put(c, d, k=q * 1.25):
        nonlocal t
        k = int(round(k))
        scl[t:t + k] = c
        sda[t:t + k] = d
        t += k
    put(1, 1, 20)
    put(1, 0, 5)                                    # start
    put(0, 0)
    for byte, ack in (((0x50 << 1) | 0, 0), (0x00, 0), (0x10, 0), (0x42, 0)):
        for bit in [(byte >> i) & 1 for i in range(7, -1, -1)] + [ack]:
            put(0, bit, 2.5)
            put(1, bit, 5)
            put(0, bit, 2.5)
    put(0, 0, 3)
    put(1, 0, 5)
    put(1, 1, 20)                                   # stop
    la3 = np.ones(n, np.uint8)
    t = 10_000
    def spi_put(k, sck, mosi, miso, cs):
        nonlocal t
        scl[t:t + k], sda[t:t + k], la0[t:t + k], la3[t:t + k] = sck, mosi, miso, cs
        t += k
    scl[9_990:10_400] = 0                           # SCK idles low (CPOL 0)
    sda[9_990:10_400] = 0
    spi_put(10, 0, 0, 1, 0)                         # CS low
    for mo, mi in ((0x9F, 0xFF), (0x00, 0xEF), (0x00, 0x40), (0x00, 0x18)):
        for i in range(7, -1, -1):
            a, b = (mo >> i) & 1, (mi >> i) & 1
            spi_put(5, 0, a, b, 0)                  # data out, then sampled on the rise
            spi_put(5, 1, a, b, 0)
        spi_put(4, 0, 0, 1, 0)                      # a gap between the bytes
    spi_put(6, 0, 0, 1, 1)                          # CS high
    sq = np.arange(14_000, n)
    la3[sq] = (sq // 50) % 2
    return ((la0 << 1) | (scl << 5) | (sda << 6) | (la3 << 7) | 0x10).astype(np.uint8)


_PATTERN = _make_pattern()


def la_pattern(k):
    """BDBUS bytes of the LA inputs at sample indices k (1 MS/s)."""
    return _PATTERN[np.asarray(k, np.int64) % len(_PATTERN)]


class SimChannel:
    kind = "sim"

    def __init__(self, sim, ch):
        self.sim, self.ch = sim, ch
        self.serial = "SIMDBG" + ch
        self.mode = 0
        self.out = bytearray()
        self.lock = threading.Lock()
        self.lo = self.hi = 0
        self.hz = 1e6
        self.baud = 9600
        self.la_t0 = None
        self.la_n = 0
        self.cs = True
        self.adc_bits = []
        self.mix_n = 0

    # port interface
    def set_bitmode(self, mask, mode):
        self.mode = mode
        if mode == 0x01:
            self.la_t0 = time.perf_counter()
            self.la_n = 0

    def set_latency(self, ms):
        pass

    def set_baud(self, baud):
        self.baud = baud

    def purge(self):
        with self.lock:
            self.out.clear()

    def close(self):
        self.mode = 0

    def available(self):
        return len(self.out)

    def read(self, n, timeout=1.0):
        end = time.monotonic() + timeout
        while True:
            with self.lock:
                if len(self.out) >= n or time.monotonic() > end:
                    r = bytes(self.out[:n])
                    del self.out[:n]
                    return r
            if self.mode == 0x01:
                self._la_fill()
            time.sleep(0.0005)

    def read_some(self, limit=1 << 20):
        if self.mode == 0x01:
            self._la_fill()
        with self.lock:
            r = bytes(self.out[:limit])
            del self.out[:limit]
        return r

    def _la_fill(self):
        rate = self.baud * 16
        due = int((time.perf_counter() - self.la_t0) * rate)
        n = min(due - self.la_n, 1 << 18)
        if n <= 0:
            return
        k = np.arange(self.la_n, self.la_n + n)
        self.la_n += n
        with self.lock:
            self.out += la_pattern(k).tobytes()

    def write(self, data):
        if self.mode == 0x01:
            return
        if self.mode != 0x02:
            return
        data = bytes(data)
        if not self._bulk_adc(data):
            self._mpsse(data)
        sim = self.sim
        if self.ch == "B" and sim.adc_n:            # the ADC runs at adc_rate in real time
            if sim.adc_t0 is None:
                sim.adc_t0 = time.perf_counter()
            ahead = sim.adc_n / sim.adc_rate - (time.perf_counter() - sim.adc_t0)
            if ahead > 0:
                time.sleep(ahead)

    def _bulk_adc(self, data):
        """The scope's block (one sample command group repeated): answered at once."""
        if self.ch != "B" or len(data) < 1000 or data[0] != 0x80 or \
                data[3:6] != b"\x20\x01\x00":
            return False
        unit = getattr(self, "_unit", None)
        if unit is None or data[:len(unit)] != unit:
            k = data.find(data[:6], 1)
            if k <= 0:
                return False
            unit = data[:k]
            if unit.count(b"\x20\x01\x00") != 1:
                return False
            self._unit = unit
        n, r = divmod(len(data), len(unit))
        if r or unit * n != data:
            return False
        if self._gpio_in_unit(unit):                # scope + logic: code, code, GPIO byte
            adc = np.frombuffer(self._adc_read(2 * n), np.uint8).reshape(-1, 2)
            k = np.arange(self.mix_n, self.mix_n + n)
            self.mix_n += n
            g = la_pattern(k * max(1, int(16 * self.sim.la_baud_ref / self.sim.adc_rate)))
            self._emit(np.column_stack((adc, g)).tobytes())
            return True
        self._emit(self._adc_read(2 * n))
        return True

    @staticmethod
    def _gpio_in_unit(unit):
        """True when the command group reads the GPIO (0x81) as a command."""
        i, lens = 0, {0x80: 3, 0x82: 3, 0x20: 3, 0x8F: 3, 0x8E: 2, 0x81: 1, 0x83: 1}
        while i < len(unit):
            op = unit[i]
            if op == 0x81:
                return True
            i += lens.get(op, 1)
        return False

    # MPSSE
    def _emit(self, b):
        with self.lock:
            self.out += b

    def _mpsse(self, d):
        i = 0
        sim = self.sim
        while i < len(d):
            op = d[i]
            if op in (0x80, 0x82):
                if op == 0x80:
                    self.lo = d[i + 1]
                    if self.ch == "B":
                        cs = bool(self.lo & 0x08)
                        if cs and not self.cs:
                            self._adc_frame()
                        self.cs = cs
                else:
                    self.hi = d[i + 1]
                    if self.ch == "B":
                        sim.adc.relay = bool(self.hi & 1)
                i += 3
            elif op == 0x81:
                v = self.lo & 0x7B
                v |= 0x80 if sim.vtg else 0
                self._emit(bytes((v,)))
                i += 1
            elif op == 0x83:
                v = (self.hi & 0xBF) | (0x40 if not sim.fault else 0)
                self._emit(bytes((v,)))
                i += 1
            elif op == 0x86:
                div = d[i + 1] | (d[i + 2] << 8)
                self.hz = 30e6 / (div + 1)
                i += 3
            elif op in (0x8A, 0x97, 0x8D, 0x85, 0x87, 0x8B, 0x84):
                i += 1
            elif op == 0x8E:
                i += 2
            elif op == 0x8F:
                i += 3
            elif op in (0x11, 0x31, 0x19, 0x39):
                n = (d[i + 1] | (d[i + 2] << 8)) + 1
                data = d[i + 3:i + 3 + n]
                i += 3 + n
                r = self._clock_bytes(data, msb=op in (0x11, 0x31))
                if op & 0x20:
                    self._emit(r)
            elif op == 0x20:
                n = (d[i + 1] | (d[i + 2] << 8)) + 1
                i += 3
                self._emit(self._adc_read(n))
            elif op in (0x1B, 0x3B):
                nb = d[i + 1] + 1
                v = d[i + 2]
                i += 3
                r = self._clock_bits(v, nb)
                if op & 0x20:
                    self._emit(bytes((r,)))
            elif op in (0xAA, 0xAB):
                self._emit(bytes((0xFA, op)))
                i += 1
            else:
                self._emit(bytes((0xFA, op)))
                i += 1

    def _clock_bytes(self, data, msb):
        if self.ch == "B":
            if not self.cs:
                self.adc_bits.append(bytes(data))
            return b"\x00" * len(data)
        sim = self.sim
        if self.sim.tpi_mode(self):
            return bytes(sim.tpi.clock_byte(b) for b in data)
        out = bytearray()
        for b in data:
            sim.isp_buf.append(b)
            if len(sim.isp_buf) == 4:
                sim.isp_ans = sim.isp.xfer(bytes(sim.isp_buf)) if self.isp_ok() else b"\0" * 4
                sim.isp_buf.clear()
                out += sim.isp_ans
        # bytes come out aligned to the 4-byte frames (callers always send whole frames)
        return bytes(out) if len(out) == len(data) else bytes(out).ljust(len(data), b"\0")

    def _clock_bits(self, v, nb):
        if self.sim.tpi_mode(self):
            return self.sim.tpi.clock_bits(v, nb)
        return 0

    def isp_ok(self):
        # reset asserted (RST_OE, RST low), SCK/MOSI drivers on, MISO receiver on
        return (self.lo & 0x20) and not (self.lo & 0x10) and (self.hi & 0x0B) == 0x0B \
            and self.sim.vtg

    # ADC
    def _adc_frame(self):
        if self.adc_bits:
            raw = b"".join(self.adc_bits)
            if len(raw) == 4:
                w = int.from_bytes(raw, "big")
                if (w >> 25) == 0b1101000 and ((w >> 16) & 0x1FF) == 0x14:
                    self.sim.adc.range_reg = w & 0xFFFF
            self.adc_bits = []

    def _adc_read(self, n):
        k = n // 2
        sim = self.sim
        sim.adc_n += k
        a = sim.adc
        ratio = 1.2 / 1.22 if a.relay else 9.92 / 29.92
        t = a.t + np.arange(k) / sim.adc_rate
        a.t += k / sim.adc_rate
        c = np.clip(np.round(a.volts * np.sin(2 * np.pi * a.hz * t) * ratio / 0.006) + 2048,
                    0, 4095).astype(">u2")
        return (c << 4).astype(">u2").tobytes()


class TpiTarget:
    """Enough of TPI to answer SLDCS/SIN/SLD and accept SST/SOUT/SKEY; frames are
    assembled from the LSB-first bit stream on TPIDATA."""

    def __init__(self, signature=(0x1E, 0x90, 0x03), flash=1024, config=0xFF):
        self.mem = {}
        for i, s in enumerate(signature):
            self.mem[0x3FC0 + i] = s
        self.flash = bytearray(b"\xFF" * flash)
        self.config = [config]
        self.bits = []
        self.pending = []           # bits to answer with
        self.state = []             # collected bytes of the current instruction
        self.ptr = 0
        self.nvmen = False
        self.nvmcmd = 0
        self.pcr = 0

    def clock_byte(self, b):
        out = 0
        for i in range(8):
            out |= self._bit((b >> i) & 1) << i
        return out

    def clock_bits(self, v, nb):
        out = 0
        for i in range(nb):
            out |= self._bit((v >> i) & 1) << i
        return out

    def _bit(self, b):
        if self.pending:
            return self.pending.pop(0)
        self.bits.append(b)
        if self.bits[0] == 1:
            self.bits.pop(0)
        elif len(self.bits) == 12:
            data = sum(self.bits[1 + i] << i for i in range(8))
            self.bits = []
            self._byte(data)
        return 1

    def _answer(self, v):
        par = bin(v).count("1") & 1
        self.pending = [1, 1] + [0] + [(v >> i) & 1 for i in range(8)] + [par, 1, 1]

    def _byte(self, b):
        st = self.state
        st.append(b)
        op = st[0]
        if op == 0xE0:
            if len(st) == 9:
                self.nvmen = True
                st.clear()
        elif op & 0xF0 == 0x80:             # SLDCS
            self._answer(0x02 if self.nvmen and (op & 0x0F) == 0 else
                         (0x80 if (op & 0x0F) == 0x0F else 0))
            st.clear()
        elif op & 0xF0 == 0xC0:             # SSTCS
            if len(st) == 2:
                if op & 0x0F == 0:
                    self.nvmen = bool(st[1] & 2)
                st.clear()
        elif op & 0x90 == 0x90:             # SOUT
            if len(st) == 2:
                a = ((op >> 1) & 0x30) | (op & 0x0F)
                if a == 0x33:
                    self.nvmcmd = st[1]
                st.clear()
        elif op & 0x90 == 0x10:             # SIN
            self._answer(0)                 # NVMCSR: never busy
            st.clear()
        elif op in (0x68, 0x69):            # SSTPR
            if len(st) == 2:
                if op == 0x68:
                    self.ptr = (self.ptr & 0xFF00) | st[1]
                else:
                    self.ptr = (self.ptr & 0xFF) | (st[1] << 8)
                st.clear()
        elif op == 0x24:                    # SLD+
            self._answer(self._rd(self.ptr))
            self.ptr += 1
            st.clear()
        elif op in (0x60, 0x64):            # SST / SST+
            if len(st) == 2:
                self._wr(self.ptr, st[1])
                if op == 0x64:
                    self.ptr += 1
                st.clear()
        else:
            st.clear()

    def _rd(self, a):
        if 0x4000 <= a < 0x4000 + len(self.flash):
            return self.flash[a - 0x4000]
        if a == 0x3F40:
            return self.config[0]
        if a == 0x3F41:
            return 0xFF
        return self.mem.get(a, 0)

    def _wr(self, a, v):
        if self.nvmcmd == 0x10:
            self.flash[:] = b"\xFF" * len(self.flash)
        elif self.nvmcmd == 0x14 and a in (0x3F40, 0x3F41):
            self.config = [0xFF]
        elif self.nvmcmd == 0x1D:
            if 0x4000 <= a < 0x4000 + len(self.flash):
                self.flash[a - 0x4000] &= v
            elif a == 0x3F40:
                self.config[0] &= v


class FtdiSim:
    def __init__(self, isp=None, tpi=None, adc_volts=5.0, adc_hz=1000.0, adc_rate=100_000):
        self.isp = isp or IspTarget()
        self.tpi = tpi or TpiTarget()
        self.adc = Adc(adc_volts, adc_hz)
        self.adc_rate = adc_rate
        self.la_baud_ref = 1_000_000 / 16      # the LA pattern runs as at 1 MS/s
        self.vtg = True
        self.fault = False
        self.adc_n = 0
        self.adc_t0 = None
        self.isp_buf = bytearray()
        self.isp_ans = b""
        self.channels = {}

    def tpi_mode(self, chan):
        return bool(chan.hi & 0x20)

    def __call__(self, serial_base, channel):
        c = SimChannel(self, channel)
        self.channels[channel] = c
        return c


_shared = None


def shared():
    global _shared
    if _shared is None:
        _shared = FtdiSim()
    return _shared
