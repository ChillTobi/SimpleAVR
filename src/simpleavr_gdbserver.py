"""
simpleavr_gdbserver.py - GDB remote serial protocol server for the simulator (no Qt).

avr-gdb connects with  target remote 127.0.0.1:<port>.  Memory as avr-gdb sees it:
flash from 0, data space (registers, I/O, SRAM) from 0x800000, EEPROM from 0x810000.
Registers: r0..r31, SREG, SP (2 bytes), PC (4 bytes, byte address).

Single steps ('s') take no interrupt before the instruction, so 'next' does not wander
into an interrupt routine. A step over SLEEP runs until the CPU is awake behind it again
(the interrupts in between run; breakpoints in them still stop).
"""

import select
import socket
import threading

import simpleavr_sim as sim

CHUNK = 20000                   # CPU cycles between checks for a pause request


def _hex(data):
    return bytes(data).hex()


class GdbServer(threading.Thread):
    def __init__(self, avr, port=0, log=None):
        super().__init__(daemon=True)
        self.avr = avr
        self.log = log or (lambda text: None)
        self.lock = threading.RLock()       # held while the CPU runs a chunk
        self.breakpoints = set()            # word addresses
        self.running = False
        self.pause_request = False
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.bind(("127.0.0.1", port))
        self.listener.listen(1)
        self.port = self.listener.getsockname()[1]
        self.conn = None
        self.noack = False
        self.buf = b""
        self.closed = False

    # ── socket / packets ─────────────────────────────────────────────────
    def close(self):
        self.closed = True
        self.pause_request = True
        for s in (self.conn, self.listener):
            try:
                if s:
                    s.close()
            except OSError:
                pass

    def _send(self, payload):
        if isinstance(payload, str):
            payload = payload.encode("latin-1")
        out = bytearray()
        for b in payload:
            if b in b"#$}*":
                out += bytes((0x7D, b ^ 0x20))
            else:
                out.append(b)
        ck = sum(out) & 0xFF
        self.conn.sendall(b"$" + bytes(out) + b"#%02x" % ck)

    def _read_packet(self):
        """Next packet payload (bytes), b'\\x03' for a pause request, or None at EOF."""
        while True:
            while self.buf[:1] in (b"+", b"-"):
                self.buf = self.buf[1:]
            if self.buf[:1] == b"\x03":
                self.buf = self.buf[1:]
                return b"\x03"
            if self.buf[:1] == b"$":
                end = self.buf.find(b"#")
                if end >= 0 and len(self.buf) >= end + 3:
                    payload = self.buf[1:end]
                    self.buf = self.buf[end + 3:]
                    if not self.noack:
                        self.conn.sendall(b"+")
                    out = bytearray()
                    esc = False
                    for b in payload:
                        if esc:
                            out.append(b ^ 0x20)
                            esc = False
                        elif b == 0x7D:
                            esc = True
                        else:
                            out.append(b)
                    return bytes(out)
            elif self.buf:
                self.buf = self.buf[1:]             # junk between packets
                continue
            try:
                data = self.conn.recv(4096)
            except OSError:
                return None
            if not data:
                return None
            self.buf += data

    def _poll_pause(self):
        """True when gdb sent a pause (0x03) or the session ends while the CPU runs."""
        if self.pause_request:
            return True
        try:
            r, _, _ = select.select([self.conn], [], [], 0)
        except (OSError, ValueError):
            return True
        if r:
            try:
                data = self.conn.recv(4096)
            except OSError:
                return True
            if not data:
                return True
            self.buf += data
            if b"\x03" in self.buf:
                self.buf = self.buf.replace(b"\x03", b"", 1)
                return True
        return False

    # ── main loop ────────────────────────────────────────────────────────
    def run(self):
        try:
            self.conn, _ = self.listener.accept()
        except OSError:
            return
        self.conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        try:
            while not self.closed:
                pkt = self._read_packet()
                if pkt is None:
                    break
                if pkt == b"\x03":
                    self._send("S02")
                    continue
                text = pkt.decode("latin-1")
                try:
                    reply = self.handle(text)
                except Exception as e:          # keep the session alive, tell gdb
                    self.log(f"gdb server: {e!r}")
                    reply = "E01"
                if reply is None:
                    break
                self._send(reply)
                if text == "QStartNoAckMode":
                    self.noack = True
        except OSError:
            pass
        self.close()

    # ── registers / memory ───────────────────────────────────────────────
    def _regs(self):
        a = self.avr
        return bytes(a.r) + bytes((a.sreg, a.sp & 0xFF, a.sp >> 8)) + \
            (a.pc * 2).to_bytes(4, "little")

    def _set_reg(self, n, raw):
        a = self.avr
        if n < 32:
            a.r[n] = raw[0]
        elif n == 32:
            a.sreg = raw[0]
            a.update_irq()
        elif n == 33:
            a.sp = raw[0] | (raw[1] << 8 if len(raw) > 1 else 0)
        elif n == 34:
            a.pc = (int.from_bytes(raw, "little") >> 1) & a.pc_mask
            a.sleeping = False

    def read_mem(self, addr, length):
        a = self.avr
        out = bytearray()
        for i in range(length):
            x = addr + i
            if x < 0x800000:
                w = a.flash[(x >> 1) & a.pc_mask]
                out.append(w >> 8 if x & 1 else w & 0xFF)
            elif x < 0x810000:
                out.append(a.peek(x - 0x800000))
            elif x < 0x820000:
                x -= 0x810000
                out.append(a.eeprom[x] if x < len(a.eeprom) else 0xFF)
            else:
                out.append(0)
        return out

    def write_mem(self, addr, data):
        a = self.avr
        if addr < 0x800000:
            a.write_flash_bytes(addr, data)
            return
        for i, b in enumerate(data):
            x = addr + i
            if x < 0x810000:
                a.poke(x - 0x800000, b)
            else:
                x -= 0x810000
                if x < len(a.eeprom):
                    a.eeprom[x] = b

    # ── run control ──────────────────────────────────────────────────────
    def _error_reply(self, err):
        self._send("O" + _hex(f"Simulator: {err}\n".encode()))
        return "S04"

    def _continue(self, extra_bp=None):
        """Run until a breakpoint, BREAK, an error or a pause. extra_bp: a temporary
        breakpoint (word address)."""
        a = self.avr
        bps = self.breakpoints if extra_bp is None else self.breakpoints | {extra_bp}
        self.running = True
        try:
            while True:
                with self.lock:
                    try:
                        r = a.run(CHUNK, bps)
                    except sim.SimError as e:
                        return self._error_reply(e)
                if r:
                    return "S05"
                if self._poll_pause():
                    return "S02"
        finally:
            self.running = False
            self.pause_request = False      # a pause that came in late is used up

    def _step(self):
        a = self.avr
        with self.lock:
            try:
                r = a.step(irq=False)
            except sim.SimError as e:
                return self._error_reply(e)
            if r or not a.sleeping:
                return "S05"
            after = a.pc
        return self._continue(extra_bp=after)

    # ── packets ──────────────────────────────────────────────────────────
    def handle(self, p):
        a = self.avr
        c = p[:1]
        if c == "?":
            return "S05"
        if p.startswith("qSupported"):
            return "PacketSize=4000;QStartNoAckMode+"
        if p == "QStartNoAckMode":
            return "OK"
        if p.startswith("qRcmd,"):
            return self._monitor(bytes.fromhex(p[6:]).decode("latin-1").strip())
        if p == "qAttached":
            return "1"
        if p.startswith("qSymbol"):
            return "OK"
        if c in ("H", "T"):
            return "OK"
        if c == "g":
            with self.lock:
                return _hex(self._regs())
        if c == "G":
            raw = bytes.fromhex(p[1:])
            with self.lock:
                for n in range(32):
                    self._set_reg(n, raw[n:n + 1])
                self._set_reg(32, raw[32:33])
                self._set_reg(33, raw[33:35])
                self._set_reg(34, raw[35:39])
            return "OK"
        if c == "p":
            n = int(p[1:], 16)
            regs = self._regs()
            if n < 33:
                return _hex(regs[n:n + 1])
            if n == 33:
                return _hex(regs[33:35])
            if n == 34:
                return _hex(regs[35:39])
            return "E00"
        if c == "P":
            n, v = p[1:].split("=")
            with self.lock:
                self._set_reg(int(n, 16), bytes.fromhex(v))
            return "OK"
        if c == "m":
            addr, length = (int(x, 16) for x in p[1:].split(","))
            with self.lock:
                return _hex(self.read_mem(addr, length))
        if c == "M":
            head, data = p[1:].split(":")
            addr = int(head.split(",")[0], 16)
            with self.lock:
                self.write_mem(addr, bytes.fromhex(data))
            return "OK"
        if c in ("Z", "z"):
            kind, addr = p[1:].split(",")[:2]
            if kind not in ("0", "1"):
                return ""
            w = (int(addr, 16) >> 1) & a.pc_mask
            if c == "Z":
                self.breakpoints.add(w)
            else:
                self.breakpoints.discard(w)
            return "OK"
        if c == "c":
            if len(p) > 1:
                a.pc = (int(p[1:], 16) >> 1) & a.pc_mask
            return self._continue()
        if c == "s":
            return self._step()
        if c == "k":
            return None
        if c == "D":
            self._send("OK")
            return None
        return ""                                   # not supported

    def _monitor(self, cmd):
        a = self.avr
        if cmd == "reset":
            with self.lock:
                a.reset()
            out = "Reset.\n"
        elif cmd == "time":
            out = f"{a.cycles} cycles, {a.sim_time():.6f} s\n"
        else:
            out = "Monitor commands: reset, time\n"
        self._send("O" + _hex(out.encode()))
        return "OK"
