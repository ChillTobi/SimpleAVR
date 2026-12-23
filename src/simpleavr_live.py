"""
simpleavr_live.py - values while the program runs.

Simulator: the simulator's memory is read directly (between two run chunks, under the
GDB server's lock): a real live view, the program is not disturbed.

GDB server (a real chip, e.g. AVaRICE with an AVR Dragon / JTAGICE, or any other server):
the debug hardware of the AVRs (debugWIRE, JTAG OCD) can only read memory while the CPU
is stopped. RspProxy sits between avr-gdb and the server; for every sample it stops the
target (0x03), reads the registers and memory, and lets it run again (c) - gdb does not
notice. This is no live view: the CPU stands still for every sample.

WatchSpec: what a watch expression is (data address, size, kind), found by gdb while the
program is stopped, so that the bytes read while it runs can be shown as values.
"""

import re
import select
import socket
import struct
import threading
import time

DATA = 0x800000                         # avr-gdb's offset of the data space

MIN_PERIOD = 0.001                      # 1 ms: the shortest sampling time
SAMPLE_TIMEOUT = 2.0                    # the server does not answer: stop sampling


# ── watch expressions ───────────────────────────────────────────────────────
class WatchSpec:
    """Where a watched value is and how to show it. kind: 'u', 's', 'f', 'p', 'b'
    (unsigned, signed, float, pointer, bytes)."""

    def __init__(self, addr, size, kind):
        self.addr = addr                # data address (0x800000 already removed)
        self.size = size
        self.kind = kind

    def format(self, data):
        if data is None or len(data) < min(self.size, 64):
            return None
        n = self.size
        if self.kind == "f" and n == 4:
            return f"{struct.unpack('<f', data[:4])[0]:g}"
        if self.kind == "f" and n == 8:
            return f"{struct.unpack('<d', data[:8])[0]:g}"
        if self.kind in "usp" and n in (1, 2, 3, 4, 8):
            v = int.from_bytes(data[:n], "little", signed=self.kind == "s")
            return f"0x{v:0{n * 2}X}" if self.kind == "p" else str(v)
        shown = data[:min(n, 16)]
        return "{" + " ".join(f"{b:02X}" for b in shown) + (" ..." if n > 16 else "") + "}"


def type_kind(ptype_text, unsigned_char=True):
    """kind of a type from gdb's 'ptype' output ('type = volatile unsigned char')."""
    t = ptype_text.strip()
    t = t[len("type = "):] if t.startswith("type = ") else t
    t = re.sub(r"\b(volatile|const|register|static)\b", "", t).strip()
    if "(" in t or "{" in t or "[" in t:
        return "b"                      # function, struct / union body, array
    if t.endswith("*"):
        return "p"
    if t.startswith(("struct", "union")):
        return "b"
    if "float" in t or "double" in t:
        return "f"
    if "unsigned" in t or t in ("_Bool", "bool") or t.startswith("enum"):
        return "u"
    if t == "char":
        return "u" if unsigned_char else "s"
    return "s"


def parse_address(value, arm=False):
    """Data address from gdb's value of &(expr) ('(uint8_t *) 0x800104 <x>'), or None for
    something not in the data space (flash, a register). ARM: one address space."""
    m = re.search(r"0x([0-9a-fA-F]+)", value or "")
    if not m:
        return None
    a = int(m.group(1), 16)
    if arm:
        return a
    if DATA <= a < DATA + 0x10000:
        return a - DATA
    return None


# ── RSP relay with stop - read - continue sampling ──────────────────────────
def _checksum(payload):
    return b"%02x" % (sum(payload) & 0xFF)


def _packet(payload):
    if isinstance(payload, str):
        payload = payload.encode("latin-1")
    return b"$" + payload + b"#" + _checksum(payload)


def _decode(payload):
    """RLE and escapes of a received packet."""
    out = bytearray()
    i = 0
    esc = False
    while i < len(payload):
        b = payload[i]
        if esc:
            out.append(b ^ 0x20)
            esc = False
        elif b == 0x7D:
            esc = True
        elif b == 0x2A and out:                         # '*': run length
            i += 1
            out += bytes((out[-1],)) * (payload[i] - 29)
        else:
            out.append(b)
        i += 1
    return bytes(out)


class _Stream:
    """Splits one direction of the RSP byte stream into units: b'+', b'-', b'\\x03' or a
    whole packet b'$...#xx' (bytes as received)."""

    def __init__(self, sock):
        self.sock = sock
        self.buf = b""

    def units(self):
        out = []
        while self.buf:
            c = self.buf[:1]
            if c in (b"+", b"-", b"\x03"):
                out.append(c)
                self.buf = self.buf[1:]
            elif c in (b"$", b"%"):
                end = self.buf.find(b"#")
                if end < 0 or len(self.buf) < end + 3:
                    break
                out.append(self.buf[:end + 3])
                self.buf = self.buf[end + 3:]
            else:
                self.buf = self.buf[1:]             # junk between packets
        return out

    def feed(self):
        data = self.sock.recv(65536)
        if not data:
            raise ConnectionError("closed")
        self.buf += data


def _payload(unit):
    return _decode(unit[1:-3]) if unit[:1] in (b"$", b"%") else None


class RspProxy(threading.Thread):
    """gdb  <->  proxy (127.0.0.1:port)  <->  GDB server at host:port.

    set_reads([(data addr, length)], regs=True) says what to read per sample;
    period (s) or None switches sampling; latest() is the last sample:
    {'t': time, 'regs': bytes or None, 'mem': {addr: bytes}}; stats() = (samples per
    second, fraction of the time the target stood still)."""

    def __init__(self, host, port, log=None, data_offset=DATA):
        super().__init__(daemon=True)
        self.target = (host, port)
        self.data_offset = data_offset      # 0 on ARM (one address space)
        self.log = log or (lambda text: None)
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(1)
        self.port = self.listener.getsockname()[1]
        self.lock = threading.Lock()
        self.period = None
        self.reads = []
        self.read_regs = True
        self._latest = None
        self._hist = []                     # (time, stopped seconds) of recent samples
        self.noack = False
        self._noack_asked = False
        self.running = False                # the target runs after a continue from gdb
        self.cont = False                   # ... and it was a continue (not a step)
        self.interrupt_request = False
        self.closed = False
        self.failed = ""
        self.gdb = self.server = None

    # settings from the GUI
    def set_period(self, seconds):
        with self.lock:
            self.period = max(MIN_PERIOD, seconds) if seconds else None

    def set_reads(self, ranges, regs=True):
        with self.lock:
            self.reads = [(a, n) for a, n in ranges if n > 0]
            self.read_regs = regs

    def latest(self):
        with self.lock:
            return self._latest

    def stats(self):
        with self.lock:
            now = time.perf_counter()
            h = [x for x in self._hist if now - x[0] <= 1.0]
            self._hist = h
        if not h:
            return 0.0, 0.0
        span = max(1e-3, now - h[0][0]) if len(h) > 1 else 1.0
        return len(h) / span if len(h) > 1 else float(len(h)), \
            min(1.0, sum(x[1] for x in h) / span)

    def interrupt(self):
        """Pause from the GUI (avr-gdb on Windows cannot interrupt a remote target)."""
        self.interrupt_request = True

    def close(self):
        self.closed = True
        for s in (self.gdb, self.server, self.listener):
            try:
                if s:
                    s.close()
            except OSError:
                pass

    # relay
    def run(self):
        try:
            self.gdb, _ = self.listener.accept()
            self.server = socket.create_connection(self.target, timeout=10)
            self.server.settimeout(None)
        except OSError as e:
            self.failed = f"GDB server {self.target[0]}:{self.target[1]}: {e}"
            self.log(self.failed)
            self.close()
            return
        for s in (self.gdb, self.server):
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        g, sv = _Stream(self.gdb), _Stream(self.server)
        next_at = time.perf_counter()
        try:
            while not self.closed:
                timeout = 0.05
                with self.lock:
                    period = self.period
                if self.running and self.cont and period:
                    timeout = max(0.0, next_at - time.perf_counter())
                r, _, _ = select.select([self.gdb, self.server], [], [], timeout)
                if self.gdb in r:
                    g.feed()
                    for u in g.units():
                        self._from_gdb(u)
                if self.server in r:
                    sv.feed()
                    for u in sv.units():
                        self._from_server(u)
                if self.interrupt_request:
                    self.interrupt_request = False
                    if self.running:
                        # no more samples: the stop reply to this belongs to gdb
                        self.cont = False
                        self.server.sendall(b"\x03")
                if self.running and self.cont and period and \
                        time.perf_counter() >= next_at:
                    self._sample(sv)
                    next_at = max(next_at + period, time.perf_counter() + period * 0.2) \
                        if period >= 0.002 else time.perf_counter() + period
        except (OSError, ConnectionError, ValueError):
            pass
        self.close()

    def _from_gdb(self, u):
        p = _payload(u)
        if p is not None:
            if p == b"QStartNoAckMode":
                self._noack_asked = True
            if p[:1] in (b"c", b"C") or p.startswith((b"vCont;c", b"vCont;C")):
                self.running, self.cont = True, True
            elif p[:1] in (b"s", b"S") or p.startswith(b"vCont;"):
                self.running, self.cont = True, False
        self.server.sendall(u)

    def _from_server(self, u):
        p = _payload(u)
        if p is not None:
            if self._noack_asked and p == b"OK":
                self._noack_asked = False
                self.noack = True
            if self.running and p[:1] in (b"T", b"S", b"W", b"X"):
                self.running = self.cont = False
        self.gdb.sendall(u)

    # sampling
    def _wait_packet(self, sv, forward_other=True):
        """Next packet from the server (payload, raw unit); acks are used up here."""
        end = time.perf_counter() + SAMPLE_TIMEOUT
        pending = []
        while True:
            units = sv.units()
            pending += units
            while pending:
                u = pending.pop(0)
                if u in (b"+", b"-", b"\x03"):
                    continue
                p = _payload(u)
                if p is not None and p[:1] == b"O" and p != b"OK" and forward_other:
                    self.gdb.sendall(u)              # console output of the target
                    continue
                if pending:                          # keep the rest for later
                    sv.buf = b"".join(pending) + sv.buf
                return p, u
            left = end - time.perf_counter()
            if left <= 0:
                raise TimeoutError
            r, _, _ = select.select([self.server], [], [], left)
            if r:
                sv.feed()

    def _ask(self, sv, payload):
        self.server.sendall(_packet(payload))
        p, u = self._wait_packet(sv)
        if not self.noack:
            self.server.sendall(b"+")
        return p

    def _sample(self, sv):
        t0 = time.perf_counter()
        try:
            self.server.sendall(b"\x03")
            p, u = self._wait_packet(sv)
            sig = int(p[1:3], 16) if p[:1] in (b"T", b"S") and len(p) >= 3 else -1
            if sig != 2:
                # a real stop (breakpoint, exit) came first: it is gdb's
                self.running = self.cont = False
                self.gdb.sendall(u)
                return
            if not self.noack:
                self.server.sendall(b"+")
            with self.lock:
                reads = list(self.reads)
                want_regs = self.read_regs
            regs = None
            if want_regs:
                r = self._ask(sv, "g")
                if r and not r.startswith(b"E"):
                    regs = bytes.fromhex(r.decode("latin-1"))
            mem = {}
            for a, n in reads:
                r = self._ask(sv, f"m{self.data_offset + a:x},{n:x}")
                if r and not r.startswith(b"E"):
                    try:
                        mem[a] = bytes.fromhex(r.decode("latin-1"))
                    except ValueError:
                        pass
            self.server.sendall(_packet("c"))
            t1 = time.perf_counter()
            with self.lock:
                self._latest = {"t": time.time(), "regs": regs, "mem": mem}
                self._hist.append((t1, t1 - t0))
                if len(self._hist) > 5000:
                    self._hist = self._hist[-5000:]
        except (TimeoutError, ValueError, OSError) as e:
            if self.closed:
                return                          # the session ends
            self.log(f"Sampling stopped: the GDB server does not answer ({e!r})")
            with self.lock:
                self.period = None
