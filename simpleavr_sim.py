"""
simpleavr_sim.py - AVR simulator driven by the device's ATDF data (no Qt).

CPU cores
  AVR8   classic megaAVR / tinyAVR: full instruction set incl. MUL, ELPM (RAMPZ); registers
         mapped into data space, SREG/SP at 0x5F/0x5D, vectors 1 or 2 words
  AVR8X  AVR Dx, tinyAVR 0/1/2, megaAVR 0: AVRxt timing, registers not mapped, SREG/SP at
         0x3F/0x3D, CPUINT level 0 (I stays set, RETI ends the level), flash window in data
         space (NVMCTRL.FLMAP), EEPROM in data space
  Interrupts by vector number; SLEEP (with SE / SLPCTRL.SEN set) jumps to the next
  peripheral event.

Peripherals (found by register and bit names, so they fit every device that has them)
  AVR8   GPIO (all ports, pull-ups, outside inputs, duty per pin), 8-bit timers (TCCRnA/B
         and the old TCCRn style), 16-bit timers (all WGM modes, TEMP register), USARTs (TX
         to a terminal, RX from it), TWI master with I2C slaves (twi.slaves), ADC, SPI
         master, EEPROM, INTn and pin change interrupts
  AVR8X  PORT/VPORT with pin interrupts, TCA in single mode, USARTs
  Not modelled: watchdog, analog comparator, USI, the ATtiny25/45/85 timer1, and on AVR8X
  ADC, TWI, TCB, RTC and the event system. Their registers are plain memory.
"""

import collections
import struct

F_CPU_DEFAULT = 8_000_000


class SimError(Exception):
    """The program did something the simulator cannot run (unknown instruction)."""


# ── ELF loading ─────────────────────────────────────────────────────────────
def load_elf(path):
    """Flash image (bytes from address 0): every PT_LOAD segment with a physical address
    below 0x800000 (.text, .data initialisers, ...)."""
    with open(path, "rb") as f:
        data = f.read()
    if data[:4] != b"\x7fELF" or data[4] != 1:
        raise SimError(f"{path}: not a 32-bit ELF file")
    e_phoff, = struct.unpack_from("<I", data, 28)
    e_phentsize, e_phnum = struct.unpack_from("<HH", data, 42)
    image = bytearray()
    for i in range(e_phnum):
        p_type, p_offset, _, p_paddr, p_filesz, _, _, _ = \
            struct.unpack_from("<8I", data, e_phoff + i * e_phentsize)
        if p_type != 1 or p_filesz == 0 or p_paddr >= 0x800000:
            continue
        end = p_paddr + p_filesz
        if len(image) < end:
            image.extend(b"\xff" * (end - len(image)))
        image[p_paddr:end] = data[p_offset:p_offset + p_filesz]
    return bytes(image)


def _low(mask):
    return (mask & -mask).bit_length() - 1


def _pad(pad):
    """'PD2' -> ('D', 2)."""
    if pad and len(pad) >= 3 and pad[0] == "P" and pad[2:].isdigit():
        return pad[1], int(pad[2:])
    return None


class _Pins:
    """Common part of both GPIO models: outside drive, duty accounting, change events."""

    def _init_pins(self):
        self.names = list(self.ports)
        self.ext = {k: 0 for k in self.ports}        # level driven from outside
        self.ext_mask = {k: 0 for k in self.ports}   # which pins are driven from outside
        self.levels = {k: 0 for k in self.ports}
        self.reset_duty()

    def reset_duty(self):
        self.t0 = self.avr.cycles
        self.high = {k: [0] * 8 for k in self.ports}
        self.since = {k: self.avr.cycles for k in self.ports}

    def _account(self, name):
        now = self.avr.cycles
        dt = now - self.since[name]
        if dt:
            lv = self.output(name)
            if lv:
                h = self.high[name]
                for b in range(8):
                    if lv >> b & 1:
                        h[b] += dt
            self.since[name] = now

    def level(self, name):
        return self.read_pin(name)

    def drive(self, name, bit, level):
        """Drive an input from outside: level None (open), 0 or 1."""
        m = 1 << bit
        if level is None:
            self.ext_mask[name] &= ~m
        else:
            self.ext_mask[name] |= m
            self.ext[name] = (self.ext[name] | m) if level else (self.ext[name] & ~m)
        self._changed(name)

    def duty(self):
        span = max(1, self.avr.cycles - self.t0)
        out = {}
        for name in self.ports:
            self._account(name)
            out[name] = [round(h / span, 4) for h in self.high[name]]
        return out

    def sync_levels(self):
        self.levels = {k: self.read_pin(k) for k in self.ports}


# ── peripherals: classic AVR8 ────────────────────────────────────────────────
class Gpio(_Pins):
    """PORTx/DDRx/PINx of every port (writing 1 to PINx toggles PORTx)."""

    def __init__(self, avr):
        self.avr = avr
        d = avr.dev
        self.ports = {}             # letter -> (pin, ddr, port) addresses
        for c in "ABCDEFGHJKL":
            a = (d.reg(f"PIN{c}"), d.reg(f"DDR{c}"), d.reg(f"PORT{c}"))
            if None not in a:
                self.ports[c] = a
        for name, (pin, ddr, port) in self.ports.items():
            avr.read_hooks[pin] = (lambda n: lambda: self.read_pin(n))(name)
            avr.peek_hooks[pin] = avr.read_hooks[pin]
            avr.write_hooks[pin] = (lambda n: lambda v, m: self.write_pin(n, v, m))(name)
            for a in (port, ddr):
                avr.write_hooks[a] = (lambda n, a: lambda v, m: self.write_reg(n, a, v, m))(
                    name, a)
        self._init_pins()

    def output(self, name):
        _, ddr, port = self.ports[name]
        d = self.avr.data
        return d[port] & d[ddr]

    def read_pin(self, name):
        _, ddr, port = self.ports[name]
        d = self.avr.data
        out = d[port] & d[ddr]
        inputs = ~d[ddr] & 0xFF
        driven = self.ext[name] & self.ext_mask[name]
        pulled = d[port] & ~self.ext_mask[name]       # pull-up on undriven inputs
        return (out | (inputs & (driven | pulled))) & 0xFF

    def _changed(self, name):
        new = self.read_pin(name)
        old = self.levels[name]
        if new != old:
            self.levels[name] = new
            self.avr.pins_changed(name, old ^ new, new)

    def write_reg(self, name, addr, value, mask):
        self._account(name)
        d = self.avr.data
        d[addr] = (d[addr] & ~mask | value & mask) & 0xFF
        self._changed(name)

    def write_pin(self, name, value, mask):
        _, _, port = self.ports[name]
        self._account(name)
        self.avr.data[port] ^= value & mask
        self._changed(name)

    def is_output(self, name, bit):
        return self.avr.data[self.ports[name][1]] >> bit & 1

    def pull_up(self, name, bit):
        return self.avr.data[self.ports[name][2]] >> bit & 1


class Timer:
    """8-bit and 16-bit timer/counters of the classic AVRs."""

    PRESCALE = (0, 1, 8, 64, 256, 1024, 0, 0)
    PRESCALE_ASYNC = (0, 1, 8, 32, 64, 128, 256, 1024)
    WGM16 = {0: ("normal", "max"), 1: ("pc", 0xFF), 2: ("pc", 0x1FF), 3: ("pc", 0x3FF),
             4: ("ctc", "ocra"), 5: ("fast", 0xFF), 6: ("fast", 0x1FF), 7: ("fast", 0x3FF),
             8: ("pc", "icr"), 9: ("pc", "ocra"), 10: ("pc", "icr"), 11: ("pc", "ocra"),
             12: ("ctc", "icr"), 13: ("normal", "max"), 14: ("fast", "icr"),
             15: ("fast", "ocra")}
    WGM8 = {0: ("normal", "max"), 1: ("pc", 0xFF), 2: ("ctc", "ocra"), 3: ("fast", 0xFF),
            4: ("normal", "max"), 5: ("pc", "ocra"), 6: ("normal", "max"),
            7: ("fast", "ocra")}
    WGM_OLD = {0: ("normal", "max"), 1: ("pc", 0xFF), 2: ("ctc", "ocra"), 3: ("fast", 0xFF)}

    @classmethod
    def create(cls, avr, n):
        d = avr.dev
        wide = d.registers.get(f"TCNT{n}", (0, 1))[1] == 2 or d.reg(f"TCNT{n}L") is not None
        if wide:
            return cls(avr, n, 16) if d.reg(f"TCCR{n}B") is not None else None
        if d.reg(f"TCNT{n}") is None:
            return None
        if n == 1 and d.reg("TCCR1") is not None:
            return None                             # ATtiny25/45/85 timer1: not modelled
        if d.reg(f"TCCR{n}B") is None and d.reg(f"TCCR{n}") is None:
            return None
        return cls(avr, n, 8)

    def __init__(self, avr, n, bits):
        self.avr = avr
        self.n = n
        self.bits = bits
        self.max = 0xFFFF if bits == 16 else 0xFF
        d = avr.dev
        self.old = bits == 8 and d.reg(f"TCCR{n}A") is None     # TCCRn (mega8/16/32/128)
        if self.old:
            self.cr = d.reg(f"TCCR{n}")
            self.has_wgm = d.bit(f"WGM{n}0", f"WGM{n}1") is not None
        else:
            self.cra = d.reg(f"TCCR{n}A")
            self.crb = d.reg(f"TCCR{n}B")
        self.async_ = d.bit(f"AS{n}") is not None
        self.tcnt = d.reg(f"TCNT{n}", f"TCNT{n}L")
        self.ocr = {}               # channel -> address
        for ch in "ABC":
            a = d.reg(f"OCR{n}{ch}", f"OCR{n}{ch}L")
            if a is not None:
                self.ocr[ch] = a
        if not self.ocr and d.reg(f"OCR{n}") is not None:
            self.ocr["A"] = d.reg(f"OCR{n}")      # old style: one compare unit
        self.icr = d.reg(f"ICR{n}", f"ICR{n}L") if bits == 16 else None
        self.active = {ch: 0 for ch in self.ocr}   # compare values in use (double buffer)
        self.cnt = self.pre = self.temp = 0
        self.down = False
        self.flag = {}
        for key, fnames, enames, vnames in (
                ("ovf", [f"TOV{n}"], [f"TOIE{n}"],
                 [f"TIMER{n}_OVF", f"TIM{n}_OVF", f"TIMER{n}_OVF{n}"]),
                ("A", [f"OCF{n}A", f"OCF{n}"], [f"OCIE{n}A", f"OCIE{n}"],
                 [f"TIMER{n}_COMPA", f"TIMER{n}_COMP", f"TIM{n}_COMPA", f"TIMER{n}_COMP_A"]),
                ("B", [f"OCF{n}B"], [f"OCIE{n}B"], [f"TIMER{n}_COMPB", f"TIM{n}_COMPB"]),
                ("C", [f"OCF{n}C"], [f"OCIE{n}C"], [f"TIMER{n}_COMPC"]),
                ("icr", [f"ICF{n}"], [f"ICIE{n}"], [f"TIMER{n}_CAPT", f"TIM{n}_CAPT"])):
            fl = d.bit(*fnames)
            if fl is None:
                continue
            self.flag[key] = fl
            avr.write1clear.add(fl[0])
            en = d.bit(*enames)
            vec = d.vector(*vnames)
            if vec is not None and en is not None:
                avr.irq_sources.append((vec, fl, en, True))
        if bits == 16:
            for a in [self.tcnt, self.icr] + list(self.ocr.values()):
                if a is not None:
                    avr.write_hooks[a] = (lambda a: lambda v, m: self._w16_low(a, v))(a)
                    avr.write_hooks[a + 1] = self._w16_high
            avr.read_hooks[self.tcnt] = self._r_tcnt_low
            avr.read_hooks[self.tcnt + 1] = lambda: self.temp
            avr.peek_hooks[self.tcnt] = lambda: self.cnt & 0xFF
            avr.peek_hooks[self.tcnt + 1] = lambda: self.cnt >> 8
        else:
            avr.write_hooks[self.tcnt] = self._w_tcnt8
            avr.read_hooks[self.tcnt] = lambda: self.cnt
            avr.peek_hooks[self.tcnt] = avr.read_hooks[self.tcnt]
            for ch, a in self.ocr.items():
                avr.write_hooks[a] = (lambda ch, a: lambda v, m: self._w_ocr8(ch, a, v, m))(
                    ch, a)

    def reset(self):
        self.cnt = self.pre = self.temp = 0
        self.down = False
        self.active = {ch: 0 for ch in self.ocr}

    # register access
    def _w_tcnt8(self, v, m):
        self.cnt = (self.cnt & ~m | v & m) & 0xFF

    def _buffered(self):
        return self.mode()[0] not in ("normal", "ctc")

    def _w_ocr8(self, ch, a, v, m):
        d = self.avr.data
        d[a] = (d[a] & ~m | v & m) & 0xFF
        if not self._buffered():
            self.active[ch] = d[a]

    def _w16_high(self, v, m):
        self.temp = v

    def _w16_low(self, a, v):
        if a == self.tcnt:
            self.cnt = v | self.temp << 8
            return
        d = self.avr.data
        d[a], d[a + 1] = v, self.temp
        if not self._buffered():
            for ch, oa in self.ocr.items():
                if oa == a:
                    self.active[ch] = v | self.temp << 8

    def _r_tcnt_low(self):
        self.temp = self.cnt >> 8
        return self.cnt & 0xFF

    def _ocr_value(self, ch):
        a = self.ocr[ch]
        d = self.avr.data
        return d[a] | (d[a + 1] << 8 if self.bits == 16 else 0)

    def mode(self):
        d = self.avr.data
        if self.old:
            if not self.has_wgm:
                return ("normal", "max")
            c = d[self.cr]
            return self.WGM_OLD[(1 if c & 0x40 else 0) | (2 if c & 0x08 else 0)]
        if self.bits == 16:
            return self.WGM16[(d[self.cra] & 3) | ((d[self.crb] >> 1) & 0x0C)]
        return self.WGM8[(d[self.cra] & 3) | ((d[self.crb] >> 1) & 4)]

    def div(self):
        d = self.avr.data
        cs = d[self.cr if self.old else self.crb] & 7
        return (self.PRESCALE_ASYNC if self.async_ else self.PRESCALE)[cs]

    def _top(self, src):
        if src == "max":
            return self.max
        if src == "ocra":
            return self.active.get("A", self.max)
        if src == "icr":
            d = self.avr.data
            return d[self.icr] | d[self.icr + 1] << 8
        return src

    def cycles_to_event(self):
        div = self.div()
        if not div:
            return None
        kind, src = self.mode()
        top = self._top(src)
        t = self.cnt
        if kind == "pc":
            ticks = 1 if t in (0, top) else (t if self.down else top - t)
            for o in self.active.values():
                if not self.down and t < o <= top:
                    ticks = min(ticks, o - t)
                elif self.down and o < t:
                    ticks = min(ticks, t - o)
        else:
            wrap = top if t <= top else self.max
            ticks = wrap - t + 1
            for o in self.active.values():
                if t < o <= wrap:
                    ticks = min(ticks, o - t)
        return max(1, ticks * div - self.pre)

    def advance(self, cycles):
        div = self.div()
        if not div:
            return
        self.pre += cycles
        if self.pre < div:
            return
        ticks, self.pre = divmod(self.pre, div)
        kind, src = self.mode()
        flags = set()
        t = self.cnt
        guard = 0
        while ticks > 0 and guard < 100000:
            guard += 1
            top = self._top(src)
            if kind == "pc":
                if top == 0:
                    t = 0
                    break
                if not self.down:
                    step = top - t if t < top else 0
                    for o in self.active.values():
                        if t < o <= top:
                            step = min(step, o - t)
                    if step == 0:                   # at TOP: count down from here
                        self.down = True
                        for ch in self.ocr:
                            self.active[ch] = self._ocr_value(ch)
                        ticks -= 1
                        t -= 1
                    else:
                        if ticks < step:
                            t += ticks
                            break
                        ticks -= step
                        t += step
                else:
                    step = t
                    for o in self.active.values():
                        if o < t:
                            step = min(step, t - o)
                    if step == 0:                   # at BOTTOM
                        self.down = False
                        ticks -= 1
                        t += 1
                    else:
                        if ticks < step:
                            t -= ticks
                            break
                        ticks -= step
                        t -= step
                        if t == 0:
                            flags.add("ovf")
            else:
                wrap = top if t <= top else self.max
                step = wrap - t + 1
                for o in self.active.values():
                    if t < o <= wrap:
                        step = min(step, o - t)
                if src == "icr" and t < top:
                    step = min(step, top - t)
                if ticks < step:
                    t += ticks
                    break
                ticks -= step
                t += step
                if t > wrap:                        # back to BOTTOM
                    if kind == "fast" or wrap == self.max:
                        flags.add("ovf")
                    t = 0
                    if kind == "fast":
                        for ch in self.ocr:
                            self.active[ch] = self._ocr_value(ch)
                elif src == "icr" and t == top:
                    flags.add("icr")
            for ch, o in self.active.items():
                if t == o:
                    flags.add(ch)
        self.cnt = t & self.max
        d = self.avr.data
        if self.bits == 8:
            d[self.tcnt] = self.cnt
        if flags:
            for f in flags:
                fl = self.flag.get(f)
                if fl:
                    d[fl[0]] |= fl[1]
            self.avr.update_irq()


class Usart:
    """Classic USART ('' or 0, 1, ...): 8 data bits, frame time from UBRR and U2X."""

    @classmethod
    def create(cls, avr, n):
        if avr.dev.reg(f"UDR{n}") is None:
            return None
        return cls(avr, n)

    def __init__(self, avr, n):
        self.avr = avr
        d = avr.dev
        self.udr = d.reg(f"UDR{n}")
        self.ucsra = d.reg(f"UCSR{n}A")
        self.ucsrb = d.reg(f"UCSR{n}B")
        self.ucsrc = d.reg(f"UCSR{n}C")
        self.ubrrl = d.reg(f"UBRR{n}L", f"UBRR{n}")
        self.ubrrh = d.reg(f"UBRR{n}H")
        if self.ubrrh is None and d.registers.get(f"UBRR{n}", (0, 1))[1] == 2:
            self.ubrrh = self.ubrrl + 1
        self.ursel = self.ubrrh is not None and self.ubrrh == self.ucsrc
        self.ubrr_high = 0
        self.label = f"USART{n}"
        self.tx_shift = self.tx_buf = self.tx_until = self.rx_until = None
        self.rx_queue = collections.deque()
        self.rx_data = 0
        avr.read_hooks[self.udr] = self._read_udr
        avr.peek_hooks[self.udr] = lambda: self.rx_data
        avr.write_hooks[self.udr] = self._write_udr
        avr.write_hooks[self.ucsra] = self._write_ucsra
        if self.ursel:
            avr.write_hooks[self.ubrrh] = self._write_ubrrh_ucsrc     # mega8/16/32 URSEL
        first = n in ("", 0)
        rx = d.vector(f"USART{n}_RX", f"USART{n}_RXC", f"UART{n}_RX",
                      *(["USART_RX", "USART_RXC", "UART_RX"] if first else []))
        udre = d.vector(f"USART{n}_UDRE", f"UART{n}_UDRE",
                        *(["USART_UDRE", "UART_UDRE"] if first else []))
        txc = d.vector(f"USART{n}_TX", f"USART{n}_TXC", f"UART{n}_TX",
                       *(["USART_TX", "USART_TXC", "UART_TX"] if first else []))
        a, b = self.ucsra, self.ucsrb
        for vec, fl, en, clr in ((rx, (a, 0x80), (b, 0x80), False),
                                 (udre, (a, 0x20), (b, 0x20), False),
                                 (txc, (a, 0x40), (b, 0x40), True)):
            if vec is not None:
                avr.irq_sources.append((vec, fl, en, clr))

    def reset(self):
        self.avr.data[self.ucsra] = 0x20            # UDRE
        self.tx_shift = self.tx_buf = self.tx_until = self.rx_until = None
        self.rx_queue.clear()
        self.ubrr_high = 0

    def frame_cycles(self):
        d = self.avr.data
        if self.ursel:
            hi = self.ubrr_high
        else:
            hi = d[self.ubrrh] & 0x0F if self.ubrrh is not None else 0
        div = 8 if d[self.ucsra] & 0x02 else 16
        return 10 * div * ((d[self.ubrrl] | hi << 8) + 1)

    def _write_ubrrh_ucsrc(self, v, m):
        if v & 0x80:
            self.avr.data[self.ucsrc] = v
        else:
            self.ubrr_high = v & 0x0F

    def _write_ucsra(self, v, m):
        d = self.avr.data
        old = d[self.ucsra]
        new = (old & ~m | v & m) & 0xFF
        new = (new & ~0xE0) | (old & 0xA0)          # RXC and UDRE are read only
        if not v & m & 0x40:
            new |= old & 0x40                       # TXC: writing 1 clears it
        d[self.ucsra] = new
        self.avr.update_irq()

    def _write_udr(self, v, m):
        d = self.avr.data
        if not d[self.ucsrb] & 0x08:                # TXEN
            return
        if self.tx_shift is None:
            self.tx_shift = v
            self.tx_until = self.avr.cycles + self.frame_cycles()
        else:
            self.tx_buf = v
            d[self.ucsra] &= ~0x20 & 0xFF
        self.avr.update_irq()

    def _read_udr(self):
        d = self.avr.data
        d[self.ucsra] &= ~0x80 & 0xFF
        self.avr.update_irq()
        return self.rx_data

    def receive(self, data):
        """Bytes from the terminal; they arrive one per frame time."""
        self.rx_queue.extend(data)
        if self.rx_until is None:
            self.rx_until = self.avr.cycles + self.frame_cycles()
            self.avr.next_at = self.avr.cycles

    def cycles_to_event(self):
        best = None
        for t in (self.tx_until, self.rx_until):
            if t is not None:
                c = max(1, t - self.avr.cycles)
                best = c if best is None else min(best, c)
        return best

    # flag bits (STATUS on AVR8X, UCSRA on AVR8)
    _RXC, _TXC, _DRE = 0x80, 0x40, 0x20

    def _status(self):
        return self.ucsra

    def _rx_enabled(self):
        return self.avr.data[self.ucsrb] & 0x10

    def advance(self, _):
        d = self.avr.data
        st = self._status()
        now = self.avr.cycles
        changed = False
        if self.tx_until is not None and now >= self.tx_until:
            self.avr.uart_out.append((self.label, self.tx_shift))
            if self.tx_buf is not None:
                self.tx_shift, self.tx_buf = self.tx_buf, None
                self.tx_until = now + self.frame_cycles()
                d[st] |= self._DRE
            else:
                self.tx_shift = self.tx_until = None
                d[st] |= self._TXC
            changed = True
        if self.rx_until is not None and now >= self.rx_until:
            self.rx_until = None
            if self.rx_queue:
                b = self.rx_queue.popleft()
                if self._rx_enabled():
                    self.rx_data = b
                    d[st] |= self._RXC
                    changed = True
                if self.rx_queue:
                    self.rx_until = now + self.frame_cycles()
        if changed:
            self.avr.update_irq()


class _Busy:
    """A peripheral that finishes one job at a time after a number of cycles."""
    busy_until = None

    def cycles_to_event(self):
        return None if self.busy_until is None else max(1, self.busy_until - self.avr.cycles)

    def _due(self):
        if self.busy_until is None or self.avr.cycles < self.busy_until:
            return False
        self.busy_until = None
        return True


class Twi(_Busy):
    """TWI master. Every bus step takes the time it needs on the bus, then sets TWINT."""

    @classmethod
    def create(cls, avr):
        d = avr.dev
        if None in (d.reg("TWCR"), d.reg("TWSR"), d.reg("TWDR"), d.reg("TWBR")):
            return None
        return cls(avr)

    def __init__(self, avr):
        self.avr = avr
        d = avr.dev
        self.twcr, self.twsr, self.twdr, self.twbr = (d.reg("TWCR"), d.reg("TWSR"),
                                                      d.reg("TWDR"), d.reg("TWBR"))
        self.slaves = {}
        self.pending = None
        self.owner = False
        self.addr_phase = False
        self.slave = None
        self.reading = False
        avr.write_hooks[self.twcr] = self.write_twcr
        avr.write_hooks[self.twsr] = self.write_twsr
        vec = d.vector("TWI", "TWI0", "TWI_vect")
        if vec is not None:
            avr.irq_sources.append((vec, (self.twcr, 0x80), (self.twcr, 0x01), False))

    def reset(self):
        self.avr.data[self.twsr] = 0xF8
        self.busy_until = None
        self.owner = False
        self.slave = None

    def bit_cycles(self):
        d = self.avr.data
        return 16 + 2 * d[self.twbr] * (4 ** (d[self.twsr] & 3))

    def write_twsr(self, value, mask):
        d = self.avr.data
        d[self.twsr] = (d[self.twsr] & 0xF8) | (value & mask & 3)

    def write_twcr(self, value, mask):
        d = self.avr.data
        old = d[self.twcr]
        new = (old & ~mask | value & mask) & 0xFF
        clear_int = value & mask & 0x80
        new = (new & ~0x88) | (old & 0x08)
        if not clear_int:
            new |= old & 0x80
        d[self.twcr] = new
        if not new & 0x04:                          # TWEN off: reset
            self.busy_until = None
            self.owner = False
            d[self.twcr] &= ~0x80 & 0xFF
            self.avr.update_irq()
            return
        if clear_int:
            self._action(new)
        self.avr.update_irq()

    def _finish_in(self, cycles, status, twdr=None):
        self.busy_until = self.avr.cycles + cycles
        self.pending = (status, twdr)

    def _action(self, cr):
        d = self.avr.data
        bit = self.bit_cycles()
        if cr & 0x20:                               # TWSTA
            status = 0x10 if self.owner else 0x08
            if self.owner and self.slave:
                self.slave.stop()
            self.owner = True
            self.addr_phase = True
            self._finish_in(bit, status)
            return
        if cr & 0x10:                               # TWSTO
            if self.slave:
                self.slave.stop()
            self.slave = None
            self.owner = False
            self._finish_in(bit // 2, "stop")
            return
        if not self.owner:
            return
        if self.addr_phase:
            self.addr_phase = False
            sla = d[self.twdr]
            self.reading = bool(sla & 1)
            self.slave = self.slaves.get(sla >> 1)
            if self.slave:
                self.slave.start(self.reading)
                status = 0x40 if self.reading else 0x18
            else:
                status = 0x48 if self.reading else 0x20
            self._finish_in(9 * bit, status)
            return
        if self.reading:
            if self.slave is None:
                self._finish_in(9 * bit, 0x58, 0xFF)
                return
            byte = self.slave.read()
            self._finish_in(9 * bit, 0x50 if cr & 0x40 else 0x58, byte)
        else:
            ack = self.slave.write(d[self.twdr]) if self.slave else False
            self._finish_in(9 * bit, 0x28 if ack else 0x30)

    def advance(self, _):
        if not self._due():
            return
        status, twdr = self.pending
        d = self.avr.data
        if status == "stop":
            d[self.twcr] &= ~0x10 & 0xFF
            return
        if twdr is not None:
            d[self.twdr] = twdr
        d[self.twsr] = (d[self.twsr] & 3) | status
        d[self.twcr] |= 0x80
        self.avr.update_irq()


class Adc(_Busy):
    """ADC with values from outside (0..1023 per channel)."""

    @classmethod
    def create(cls, avr):
        d = avr.dev
        if d.reg("ADCSRA") is None or d.reg("ADMUX") is None or d.reg("ADCL", "ADC") is None:
            return None
        return cls(avr)

    def __init__(self, avr):
        self.avr = avr
        d = avr.dev
        self.adcsra, self.admux = d.reg("ADCSRA"), d.reg("ADMUX")
        self.adcl = d.reg("ADCL", "ADC")
        pads = d.pads("ADC")
        # at least 4: some ATDFs leave pins out (ATtiny85 has no ADC3 on PB3)
        self.channels = max(max(pads) + 1, 4) if pads else 8
        self.values = [0] * max(8, self.channels)
        self.first = True
        avr.write_hooks[self.adcsra] = self.write_adcsra
        vec = d.vector("ADC")
        if vec is not None:
            avr.irq_sources.append((vec, (self.adcsra, 0x10), (self.adcsra, 0x08), True))

    def reset(self):
        self.busy_until = None
        self.first = True

    def write_adcsra(self, value, mask):
        d = self.avr.data
        old = d[self.adcsra]
        new = (old & ~mask | value & mask) & 0xFF
        new = (new & ~0x10) | (old & 0x10 & ~(value & mask))      # ADIF: writing 1 clears
        d[self.adcsra] = new
        if not new & 0x80:
            self.busy_until = None
            d[self.adcsra] &= ~0x40 & 0xFF
            self.first = True
        elif new & 0x40 and self.busy_until is None:
            div = 1 << max(1, new & 7)
            self.busy_until = self.avr.cycles + (25 if self.first else 13) * div
            self.first = False
        self.avr.update_irq()

    def advance(self, _):
        if not self._due():
            return
        d = self.avr.data
        ch = d[self.admux] & 0x0F
        v = self.values[ch] if ch < len(self.values) else 0
        v = max(0, min(1023, int(v)))
        if d[self.admux] & 0x20:                    # ADLAR
            d[self.adcl], d[self.adcl + 1] = (v << 6) & 0xC0, v >> 2
        else:
            d[self.adcl], d[self.adcl + 1] = v & 0xFF, v >> 8
        d[self.adcsra] = (d[self.adcsra] & ~0x40 | 0x10) & 0xFF
        self.avr.update_irq()


class Spi(_Busy):
    """SPI master: a transfer takes 8 SCK periods; MISO reads as 0xFF."""

    @classmethod
    def create(cls, avr):
        d = avr.dev
        if None in (d.reg("SPCR", "SPCR0"), d.reg("SPSR", "SPSR0"), d.reg("SPDR", "SPDR0")):
            return None
        return cls(avr)

    def __init__(self, avr):
        self.avr = avr
        d = avr.dev
        self.spcr, self.spsr, self.spdr = (d.reg("SPCR", "SPCR0"), d.reg("SPSR", "SPSR0"),
                                           d.reg("SPDR", "SPDR0"))
        self.miso = 0xFF
        avr.write_hooks[self.spdr] = self._write
        avr.read_hooks[self.spdr] = self._read
        avr.peek_hooks[self.spdr] = lambda: self.avr.data[self.spdr]
        vec = d.vector("SPI_STC", "SPI", "SPI0_STC")
        if vec is not None:
            avr.irq_sources.append((vec, (self.spsr, 0x80), (self.spcr, 0x80), True))

    def reset(self):
        self.busy_until = None

    def _write(self, v, m):
        d = self.avr.data
        d[self.spsr] &= 0x7F
        if not d[self.spcr] & 0x40:                 # SPE
            return
        div = (4, 16, 64, 128)[d[self.spcr] & 3] // (2 if d[self.spsr] & 1 else 1)
        self.busy_until = self.avr.cycles + 8 * div
        self.avr.update_irq()

    def _read(self):
        d = self.avr.data
        d[self.spsr] &= 0x7F
        self.avr.update_irq()
        return d[self.spdr]

    def advance(self, _):
        if not self._due():
            return
        d = self.avr.data
        d[self.spdr] = self.miso
        d[self.spsr] |= 0x80
        self.avr.update_irq()


class Eeprom(_Busy):
    """EEPROM: reads at once, a write takes 3.4 ms."""

    WRITE_S = 3.4e-3

    @classmethod
    def create(cls, avr):
        d = avr.dev
        if d.reg("EECR") is None or d.reg("EEDR") is None:
            return None
        return cls(avr)

    def __init__(self, avr):
        self.avr = avr
        d = avr.dev
        self.eecr, self.eedr = d.reg("EECR"), d.reg("EEDR")
        self.eearl = d.reg("EEARL", "EEAR")
        self.eearh = d.reg("EEARH")
        if self.eearh is None and d.registers.get("EEAR", (0, 1))[1] == 2:
            self.eearh = self.eearl + 1
        avr.write_hooks[self.eecr] = self._write
        vec = d.vector("EE_READY", "EE_RDY", "EEPROM_READY", "EE_READY_vect")
        if vec is not None:
            avr.irq_sources.append((vec, ("eeready", self.eecr), (self.eecr, 0x08), False))

    def reset(self):
        self.busy_until = None

    def _addr(self):
        d = self.avr.data
        a = d[self.eearl] | (d[self.eearh] << 8 if self.eearh is not None else 0)
        return a % len(self.avr.eeprom)

    def _write(self, v, m):
        d = self.avr.data
        old = d[self.eecr]
        new = (old & ~m | v & m) & 0xFF
        if new & 0x01:                              # EERE: read
            d[self.eedr] = self.avr.eeprom[self._addr()]
            new &= ~0x01
        if new & 0x02 and not old & 0x02:           # EEPE / EEWE: write
            if old & 0x04:                          # only after EEMPE / EEMWE
                self.avr.eeprom[self._addr()] = d[self.eedr]
                self.busy_until = self.avr.cycles + int(self.WRITE_S * self.avr.f_cpu)
                new &= ~0x04
            else:
                new &= ~0x02
        d[self.eecr] = new
        self.avr.update_irq()

    def advance(self, _):
        if not self._due():
            return
        self.avr.data[self.eecr] &= ~0x02 & 0xFF
        self.avr.update_irq()


class ExtInt:
    """INTn (edges, any change, low level) and pin change interrupts."""

    def __init__(self, avr):
        self.avr = avr
        d = avr.dev
        self.ints = []              # (port, bit, ISC (addr, mask) or None, flag)
        pads = d.pads("INT")
        if not pads and "D" in avr.gpio.ports:      # no signal list (ATtiny2313/4313)
            pads = {0: "PD2", 1: "PD3"}
        for n, pad in sorted(pads.items()):
            pp = _pad(pad)
            flag = self._nbit([f"INTF{n}"], "INTF", n)
            en = self._nbit([f"INT{n}"], "INT", n)
            vec = d.vector(f"INT{n}")
            if pp is None or flag is None or en is None or vec is None:
                continue
            self.ints.append((pp[0], pp[1], d.bit(f"ISC{n}"), flag))
            avr.irq_sources.append((vec, flag, en, True))
            avr.write1clear.add(flag[0])
        self.pcints = {}            # (port, bit) -> (PCMSK addr, bit mask, flag)
        single = d.reg("PCMSK") is not None and d.reg("PCMSK0") is None
        pads = d.pads("PCINT")
        if not pads and single and "B" in avr.gpio.ports:
            pads = {i: f"PB{i}" for i in range(8)}
        for i, pad in pads.items():
            pp = _pad(pad)
            group = 0 if single else i // 8
            msk = d.reg("PCMSK" if single else f"PCMSK{group}")
            flag = d.bit("PCIF") if single else self._nbit([f"PCIF{group}"], "PCIF", group)
            en = d.bit("PCIE") if single else self._nbit([f"PCIE{group}"], "PCIE", group)
            vec = d.vector("PCINT", "PCINT0") if single else d.vector(f"PCINT{group}")
            if None in (pp, msk, flag, en, vec):
                continue
            self.pcints[pp] = (msk, 1 << (i % 8), flag)
            src = (vec, flag, en, True)
            if src not in avr.irq_sources:
                avr.irq_sources.append(src)
                avr.write1clear.add(flag[0])

    def _nbit(self, names, multi, n):
        """A single bit by name, or bit n of a multi-bit field (INTF with mask 0xC0...)."""
        d = self.avr.dev
        b = d.bit(*names)
        if b is not None:
            return b
        m = d.bit(multi)
        if m is None:
            return None
        bit = 1 << (_low(m[1]) + n)
        return (m[0], bit) if m[1] & bit else None

    def changed(self, port, changed_bits, level):
        d = self.avr.data
        hit = False
        for p, bit, ctrl, flag in self.ints:
            if p != port or not changed_bits >> bit & 1:
                continue
            high = level >> bit & 1
            isc = (d[ctrl[0]] & ctrl[1]) >> _low(ctrl[1]) if ctrl else 0
            if isc == 1 or (isc == 2 and not high) or (isc == 3 and high) or \
                    (isc == 0 and not high):
                d[flag[0]] |= flag[1]
                hit = True
        for bit in range(8):
            if changed_bits >> bit & 1:
                pc = self.pcints.get((port, bit))
                if pc and d[pc[0]] & pc[1]:
                    d[pc[2][0]] |= pc[2][1]
                    hit = True
        if hit:
            self.avr.update_irq()


# ── peripherals: AVR8X (AVR Dx, tinyAVR 0/1/2, megaAVR 0) ────────────────────
class PortX(_Pins):
    """PORTx / VPORTx with pin interrupts (PINnCTRL.ISC) and pull-ups."""

    REGS = ("DIR", "DIRSET", "DIRCLR", "DIRTGL", "OUT", "OUTSET", "OUTCLR", "OUTTGL", "IN",
            "INTFLAGS")

    def __init__(self, avr):
        self.avr = avr
        d = avr.dev
        self.ports = {}
        for c in "ABCDEFG":
            base = d.reg(f"PORT{c}.DIR")
            if base is not None:
                self.ports[c] = (base, d.reg(f"VPORT{c}.DIR"))
        self.dir = {c: 0 for c in self.ports}
        self.out = {c: 0 for c in self.ports}
        self.flags = {c: 0 for c in self.ports}
        self.pinctrl = {c: [0] * 8 for c in self.ports}
        hook = avr.hook
        for c, (base, vbase) in self.ports.items():
            for off, name in enumerate(self.REGS):
                hook(base + off, (lambda c, nm: lambda: self._r(c, nm))(c, name),
                     (lambda c, nm: lambda v, m: self._w(c, nm, v & m))(c, name))
            for i in range(8):
                hook(base + 0x10 + i, (lambda c, i: lambda: self.pinctrl[c][i])(c, i),
                     (lambda c, i: lambda v, m: self._pinctrl(c, i, v))(c, i))
            if vbase is not None:
                for off, name in enumerate(("DIR", "OUT", "IN", "INTFLAGS")):
                    hook(vbase + off, (lambda c, nm: lambda: self._r(c, nm))(c, name),
                         (lambda c, nm: lambda v, m: self._vw(c, nm, v, m))(c, name))
            vec = d.vector(f"PORT{c}_PORT")
            if vec is not None:
                avr.irq_sources.append((vec, ("port", c), None, False))
        self._init_pins()

    def reset(self):
        for c in self.ports:
            self.dir[c] = self.out[c] = self.flags[c] = 0
            self.pinctrl[c] = [0] * 8

    def output(self, c):
        return self.out[c] & self.dir[c]

    def read_pin(self, c):
        pull = 0
        for i in range(8):
            if self.pinctrl[c][i] & 0x08:
                pull |= 1 << i
        inputs = ~self.dir[c] & 0xFF
        driven = self.ext[c] & self.ext_mask[c]
        return (self.output(c) | (inputs & (driven | (pull & ~self.ext_mask[c])))) & 0xFF

    def is_output(self, c, bit):
        return self.dir[c] >> bit & 1

    def pull_up(self, c, bit):
        return bool(self.pinctrl[c][bit] & 0x08)

    def _r(self, c, nm):
        if nm.startswith("DIR"):
            return self.dir[c]
        if nm.startswith("OUT"):
            return self.out[c]
        if nm == "IN":
            return self.read_pin(c)
        return self.flags[c]

    def _vw(self, c, nm, v, m):
        """VPORT access: SBI/CBI write single bits of DIR/OUT."""
        if nm in ("DIR", "OUT"):
            v = (self._r(c, nm) & ~m | v & m) & 0xFF
        else:
            v &= m
        self._w(c, nm, v)

    def _w(self, c, nm, v):
        self._account(c)
        if nm == "DIR":
            self.dir[c] = v
        elif nm == "DIRSET":
            self.dir[c] |= v
        elif nm == "DIRCLR":
            self.dir[c] &= ~v & 0xFF
        elif nm == "DIRTGL":
            self.dir[c] ^= v
        elif nm == "OUT":
            self.out[c] = v
        elif nm == "OUTSET":
            self.out[c] |= v
        elif nm == "OUTCLR":
            self.out[c] &= ~v & 0xFF
        elif nm in ("OUTTGL", "IN"):
            self.out[c] ^= v
        elif nm == "INTFLAGS":
            self.flags[c] &= ~v & 0xFF
            self.avr.update_irq()
        self._changed(c)

    def _pinctrl(self, c, i, v):
        self.pinctrl[c][i] = v
        self._changed(c)

    def _changed(self, c):
        new = self.read_pin(c)
        old = self.levels[c]
        if new == old:
            return
        self.levels[c] = new
        ch = old ^ new
        hit = False
        for i in range(8):
            if not ch >> i & 1:
                continue
            isc = self.pinctrl[c][i] & 7
            high = new >> i & 1
            if isc == 1 or (isc == 2 and high) or (isc == 3 and not high) or \
                    (isc == 5 and not high):
                self.flags[c] |= 1 << i
                hit = True
        self.avr.pins_changed(c, ch, new)
        if hit:
            self.avr.update_irq()


class TcaX:
    """TCAn in single mode: normal / frequency / single slope (counts 0..TOP)."""

    DIV = (1, 2, 4, 8, 16, 64, 256, 1024)

    @classmethod
    def create(cls, avr, n):
        if avr.dev.reg(f"TCA{n}.CTRLA") is None:
            return None
        return cls(avr, n)

    def __init__(self, avr, n):
        self.avr = avr
        self.n = n
        d = avr.dev
        r = lambda nm: d.reg(f"TCA{n}.{nm}")
        self.ctrla, self.ctrlb, self.intctrl, self.intflags = (r("CTRLA"), r("CTRLB"),
                                                               r("INTCTRL"), r("INTFLAGS"))
        self.cnt_a, self.per_a = r("CNT"), r("PER")
        self.cmp_a = [a for a in (r("CMP0"), r("CMP1"), r("CMP2")) if a is not None]
        self.buf_a = {}             # buffer register -> register it feeds
        for b, t in ((r("PERBUF"), self.per_a), (r("CMP0BUF"), r("CMP0")),
                     (r("CMP1BUF"), r("CMP1")), (r("CMP2BUF"), r("CMP2"))):
            if b is not None and t is not None:
                self.buf_a[b] = t
        self.cnt = self.pre = self.temp = 0
        # AVR8X 16-bit access: the low byte goes to TEMP, writing the high byte stores both
        for a in [self.cnt_a, self.per_a] + self.cmp_a + list(self.buf_a):
            avr.write_hooks[a] = self._wl
            avr.write_hooks[a + 1] = (lambda a: lambda v, m: self._wh(a, v))(a)
        avr.hook(self.cnt_a, self._rl, self._wl, lambda: self.cnt & 0xFF)
        avr.hook(self.cnt_a + 1, lambda: self.temp, avr.write_hooks[self.cnt_a + 1],
                 lambda: self.cnt >> 8)
        avr.write1clear.add(self.intflags)
        for name, bit in (("OVF", 0x01), ("CMP0", 0x10), ("CMP1", 0x20), ("CMP2", 0x40)):
            vec = d.vector(f"TCA{n}_{name}")
            if vec is not None:
                avr.irq_sources.append((vec, (self.intflags, bit), (self.intctrl, bit),
                                        False))

    def reset(self):
        self.cnt = self.pre = self.temp = 0

    def _wl(self, v, m):
        self.temp = v

    def _wh(self, a, v):
        d = self.avr.data
        if a == self.cnt_a:
            self.cnt = self.temp | v << 8
            return
        d[a], d[a + 1] = self.temp, v
        t = self.buf_a.get(a)
        if t is not None:                           # buffer: taken over at once
            d[t], d[t + 1] = self.temp, v

    def _rl(self):
        self.temp = self.cnt >> 8
        return self.cnt & 0xFF

    def _w16(self, a):
        d = self.avr.data
        return d[a] | d[a + 1] << 8

    def _top(self):
        d = self.avr.data
        return self._w16(self.cmp_a[0]) if d[self.ctrlb] & 7 == 1 else self._w16(self.per_a)

    def _div(self):
        c = self.avr.data[self.ctrla]
        return self.DIV[(c >> 1) & 7] if c & 1 else 0

    def cycles_to_event(self):
        div = self._div()
        if not div:
            return None
        top = self._top()
        t = self.cnt
        wrap = top if t <= top else 0xFFFF
        ticks = wrap - t + 1
        for a in self.cmp_a:
            o = self._w16(a)
            if t < o <= wrap:
                ticks = min(ticks, o - t)
        return max(1, ticks * div - self.pre)

    def advance(self, cycles):
        div = self._div()
        if not div:
            return
        self.pre += cycles
        if self.pre < div:
            return
        ticks, self.pre = divmod(self.pre, div)
        flags = 0
        t = self.cnt
        cmps = [self._w16(a) for a in self.cmp_a]
        top = self._top()
        guard = 0
        while ticks and guard < 100000:
            guard += 1
            wrap = top if t <= top else 0xFFFF
            step = wrap - t + 1
            for o in cmps:
                if t < o <= wrap:
                    step = min(step, o - t)
            if ticks < step:
                t += ticks
                break
            ticks -= step
            t += step
            if t > wrap:
                t = 0
                flags |= 0x01
            for i, o in enumerate(cmps):
                if t == o:
                    flags |= 0x10 << i
        self.cnt = t & 0xFFFF
        if flags:
            self.avr.data[self.intflags] |= flags
            self.avr.update_irq()


class UsartX(Usart):
    """USARTn of the AVR8X devices (async, 8 bit)."""

    @classmethod
    def create(cls, avr, n):
        if avr.dev.reg(f"USART{n}.TXDATAL") is None:
            return None
        return cls(avr, n)

    def __init__(self, avr, n):
        self.avr = avr
        d = avr.dev
        r = lambda nm: d.reg(f"USART{n}.{nm}")
        self.rxl, self.txl, self.st, self.ctrla, self.ctrlb, self.baud = (
            r("RXDATAL"), r("TXDATAL"), r("STATUS"), r("CTRLA"), r("CTRLB"), r("BAUD"))
        self.label = f"USART{n}"
        self.tx_shift = self.tx_buf = self.tx_until = self.rx_until = None
        self.rx_queue = collections.deque()
        self.rx_data = 0
        avr.write_hooks[self.txl] = self._write_tx
        avr.hook(self.rxl, self._read_rx, None, lambda: self.rx_data)
        avr.write_hooks[self.st] = self._write_status
        for name, bit in (("RXC", 0x80), ("DRE", 0x20), ("TXC", 0x40)):
            vec = d.vector(f"USART{n}_{name}")
            if vec is not None:
                avr.irq_sources.append((vec, (self.st, bit), (self.ctrla, bit), False))

    def reset(self):
        self.avr.data[self.st] = 0x20               # DREIF
        self.tx_shift = self.tx_buf = self.tx_until = self.rx_until = None
        self.rx_queue.clear()

    def _status(self):
        return self.st

    def _rx_enabled(self):
        return self.avr.data[self.ctrlb] & 0x80

    def frame_cycles(self):
        d = self.avr.data
        baud = max(64, d[self.baud] | d[self.baud + 1] << 8)
        s = 8 if (d[self.ctrlb] >> 1) & 3 == 1 else 16
        return max(1, 10 * s * baud // 64)

    def _write_status(self, v, m):
        if v & m & 0x40:
            self.avr.data[self.st] &= ~0x40 & 0xFF
            self.avr.update_irq()

    def _write_tx(self, v, m):
        d = self.avr.data
        if not d[self.ctrlb] & 0x40:                # TXEN
            return
        if self.tx_shift is None:
            self.tx_shift = v
            self.tx_until = self.avr.cycles + self.frame_cycles()
        else:
            self.tx_buf = v
            d[self.st] &= ~0x20 & 0xFF
        self.avr.update_irq()

    def _read_rx(self):
        self.avr.data[self.st] &= ~0x80 & 0xFF
        self.avr.update_irq()
        return self.rx_data


# ── CPU ─────────────────────────────────────────────────────────────────────
class Avr:
    def __init__(self, dev, f_cpu=F_CPU_DEFAULT):
        self.dev = dev
        self.f_cpu = f_cpu
        self.xt = dev.arch in ("AVR8X", "AVR8_XMEGA")
        words = max(16, dev.flash_size // 2)
        self.flash_words = 1 << (words - 1).bit_length()
        self.pc_mask = self.flash_words - 1
        self.flash = [0xFFFF] * self.flash_words
        self.decoded = [None] * self.flash_words
        size = max(dev.data_size, dev.sram_start + dev.sram_size, 0x100)
        if self.xt:
            size = max(size, 0x10000)
        self.data = bytearray(size)
        self.ramend = dev.sram_start + dev.sram_size - 1
        self.r = bytearray(32) if self.xt else memoryview(self.data)[0:32]
        self.eeprom = bytearray(b"\xff" * max(dev.eeprom_size, 1))
        self.sreg_a = dev.reg("CPU.SREG", "SREG") or (0x3F if self.xt else 0x5F)
        self.sp_a = dev.reg("CPU.SP", "SPL", "SP") or (0x3D if self.xt else 0x5D)
        self.rampz_a = dev.reg("CPU.RAMPZ", "RAMPZ")
        self.sleep_bit = dev.bit("SLPCTRL.CTRLA.SEN", "SE")
        self.lvl0ex = dev.bit("CPUINT.STATUS.LVL0EX")
        self.mapped = dev.mapped_flash if self.xt else None
        self.flmap = dev.bit("NVMCTRL.CTRLB.FLMAP")
        self.ee_data = (dev.eeprom_data_start, dev.eeprom_size) \
            if self.xt and dev.eeprom_data_start is not None else None
        self.vec_words = dev.vector_words
        self.three_byte_pc = self.flash_words > 0x10000
        self.sreg = 0
        self.sp = self.ramend
        self.cycles = 0
        self.synced = 0             # peripherals are advanced up to this cycle
        self.next_at = 0            # cycle of the next peripheral event
        self.io_end = min(dev.sram_start, len(self.data))
        self.pc = 0
        self.sleeping = False
        self.irq_wait = 0
        self.irq_dirty = True       # flags / enables may have changed: look for an IRQ
        self.in_irq = False         # AVR8X: a level 0 interrupt is running
        self.read_hooks = {}
        self.peek_hooks = {}
        self.write_hooks = {}
        self.write1clear = set()    # flag registers where writing 1 clears the bit
        self.irq_sources = []       # (vector, flag (addr, mask), enable (addr, mask), clear)
        self.uart_out = collections.deque()     # (label, byte) sent by the program
        s, sp = self.sreg_a, self.sp_a
        self.hook(s, lambda: self.sreg, self._write_sreg)
        self.hook(sp, lambda: self.sp & 0xFF,
                  lambda v, m: setattr(self, "sp", (self.sp & 0xFF00) | v))
        self.hook(sp + 1, lambda: self.sp >> 8,
                  lambda v, m: setattr(self, "sp", (self.sp & 0xFF) | v << 8))
        # peripherals
        self.timers, self.usarts = [], []
        self.twi = self.adc = self.spi = self.ee = self.extint = None
        if self.xt:
            self.gpio = PortX(self)
            self.timers = [t for t in (TcaX.create(self, n) for n in range(2)) if t]
            self.usarts = [u for u in (UsartX.create(self, n) for n in range(6)) if u]
        else:
            self.gpio = Gpio(self)
            self.timers = [t for t in (Timer.create(self, n) for n in range(6)) if t]
            self.usarts = [u for u in (Usart.create(self, n) for n in ("", 0, 1, 2, 3)) if u]
            self.twi = Twi.create(self)
            self.adc = Adc.create(self)
            self.spi = Spi.create(self)
            self.ee = Eeprom.create(self)
            self.extint = ExtInt(self)
        self.peripherals = [p for p in self.timers + self.usarts +
                            [self.twi, self.adc, self.spi, self.ee] if p is not None]
        for a in self.write1clear:
            if a not in self.write_hooks:
                self.write_hooks[a] = (lambda a: lambda v, m: self._w1c(a, v, m))(a)
        self.irq_sources.sort(key=lambda s: s[0])
        self.reset()

    def hook(self, addr, read=None, write=None, peek=None):
        """Install read / write / peek (debugger read) functions for a data address."""
        if read is not None:
            self.read_hooks[addr] = read
            self.peek_hooks[addr] = peek or read
        elif peek is not None:
            self.peek_hooks[addr] = peek
        if write is not None:
            self.write_hooks[addr] = write

    def _w1c(self, a, v, m):
        self.data[a] &= ~(v & m) & 0xFF
        self.update_irq()

    def _write_sreg(self, v, m):
        v = (self.sreg & ~m | v & m) & 0xFF
        if v & 0x80 and not self.sreg & 0x80:
            self.irq_wait = 1
        self.sreg = v
        self.update_irq()

    # ── program / reset ──────────────────────────────────────────────────
    def load_image(self, image):
        if len(image) > self.flash_words * 2:
            raise SimError(f"the program ({len(image)} bytes) is larger than the flash")
        for i in range(0, len(image) - 1, 2):
            self.flash[i // 2] = image[i] | image[i + 1] << 8
        if len(image) & 1:
            self.flash[len(image) // 2] = image[-1] | 0xFF00
        self.decoded = [None] * self.flash_words

    def write_flash_bytes(self, addr, data):
        for i, b in enumerate(data):
            a = addr + i
            w = a >> 1
            if w >= self.flash_words:
                break
            if a & 1:
                self.flash[w] = (self.flash[w] & 0x00FF) | b << 8
            else:
                self.flash[w] = (self.flash[w] & 0xFF00) | b
            self.decoded[w] = None
            if w:
                self.decoded[w - 1] = None

    def reset(self):
        """Power-on reset: registers and I/O to their reset values, SP = RAMEND, PC = 0.
        SRAM keeps its contents (like a real reset)."""
        io_end = min(self.dev.sram_start, len(self.data))
        init = self.dev.reg_init
        ee = self.ee_data
        for a in range(io_end):
            if ee and ee[0] <= a < ee[0] + ee[1]:
                continue
            self.data[a] = init.get(a, 0)
        if self.xt:
            self.r[:] = bytes(32)
            if ee:
                self.data[ee[0]:ee[0] + ee[1]] = self.eeprom[:ee[1]]
        self.sreg = 0
        self.sp = self.ramend
        self.pc = 0
        self.sleeping = False
        self.irq_wait = 0
        self.in_irq = False
        for p in self.peripherals:
            p.reset()
        if self.xt:
            self.gpio.reset()
        self.gpio.sync_levels()
        self.gpio.reset_duty()
        self.synced = self.next_at = self.cycles
        self.update_irq()

    # ── memory access ────────────────────────────────────────────────────
    def _in_mapped(self, addr):
        return self.mapped is not None and self.mapped[0] <= addr < self.mapped[0] + self.mapped[1]

    def read(self, addr):
        if addr < self.io_end and self.cycles != self.synced:
            self.catch_up()
        h = self.read_hooks.get(addr)
        if h is not None:
            return h()
        if self._in_mapped(addr):
            return self._mapped_flash(addr)
        return self.data[addr] if addr < len(self.data) else 0

    def peek(self, addr):
        """Data space without side effects (for the debugger)."""
        if self.cycles != self.synced:
            self.catch_up()
        h = self.peek_hooks.get(addr)
        if h is not None:
            return h()
        if self._in_mapped(addr):
            return self._mapped_flash(addr)
        return self.data[addr] if addr < len(self.data) else 0

    def _mapped_flash(self, addr):
        off = addr - self.mapped[0]
        if self.flmap and self.dev.flash_size > self.mapped[1]:
            bank = (self.data[self.flmap[0]] & self.flmap[1]) >> _low(self.flmap[1])
            off += bank * self.mapped[1]
        w = self.flash[(off >> 1) & self.pc_mask]
        return w >> 8 if off & 1 else w & 0xFF

    def write(self, addr, value, mask=0xFF):
        if addr < self.io_end:
            if self.cycles != self.synced:
                self.catch_up()
            self.next_at = self.cycles      # the write may start or change a job
            self.irq_dirty = True           # ... or change an enable bit
        h = self.write_hooks.get(addr)
        if h is not None:
            h(value & 0xFF, mask)
            return
        if addr < len(self.data):
            self.data[addr] = (self.data[addr] & ~mask | value & mask) & 0xFF
            ee = self.ee_data
            if ee and ee[0] <= addr < ee[0] + ee[1]:
                self.eeprom[addr - ee[0]] = self.data[addr]

    def poke(self, addr, value):
        """Debugger write: memory directly, I/O registers with their side effects."""
        if addr in self.write_hooks:
            self.write(addr, value)
        elif addr < len(self.data):
            self.data[addr] = value
            ee = self.ee_data
            if ee and ee[0] <= addr < ee[0] + ee[1]:
                self.eeprom[addr - ee[0]] = value

    def push(self, b):
        sp = self.sp
        if sp < len(self.data):
            self.data[sp] = b & 0xFF
        self.sp = (sp - 1) & 0xFFFF

    def pop(self):
        self.sp = sp = (self.sp + 1) & 0xFFFF
        return self.data[sp] if sp < len(self.data) else 0

    def push_pc(self, pc):
        self.push(pc & 0xFF)
        self.push(pc >> 8)
        if self.three_byte_pc:
            self.push(pc >> 16)

    def pop_pc(self):
        hi = self.pop() << 16 if self.three_byte_pc else 0
        mid = self.pop()
        return (hi | mid << 8 | self.pop()) & self.pc_mask

    # ── pins / interrupts ────────────────────────────────────────────────
    def pins_changed(self, port, changed, level):
        if self.extint is not None:
            self.extint.changed(port, changed, level)

    def _source_active(self, src):
        d = self.data
        fl, en = src[1], src[2]
        if en is not None and not d[en[0]] & en[1]:
            return False
        kind = fl[0]
        if kind == "port":
            return bool(self.gpio.flags[fl[1]])
        if kind == "eeready":
            return not d[fl[1]] & 0x02
        return bool(d[kind] & fl[1])

    def update_irq(self):
        """A flag or enable bit changed: look for a pending interrupt before the next
        instruction."""
        self.irq_dirty = True

    def irq_pending(self):
        return any(self._source_active(src) for src in self.irq_sources)

    def _take_irq(self):
        for src in self.irq_sources:
            if self._source_active(src):
                vec, fl, en, clear = src
                if clear and not self.xt:
                    self.data[fl[0]] &= ~fl[1] & 0xFF
                self.push_pc(self.pc)
                self.pc = vec * self.vec_words
                if self.xt:
                    self.in_irq = True
                    if self.lvl0ex:
                        self.data[self.lvl0ex[0]] |= self.lvl0ex[1]
                    self.cycles += 3
                else:
                    self.sreg &= 0x7F
                    self.cycles += 4
                if self.sleeping:
                    self.sleeping = False
                    self.cycles += 4
                self.update_irq()
                return True
        return False

    # ── peripherals / time ───────────────────────────────────────────────
    def catch_up(self):
        """Advance the peripherals to the current cycle."""
        dc = self.cycles - self.synced
        if dc > 0:
            self.synced = self.cycles
            for p in self.peripherals:
                p.advance(dc)

    def _sync(self):
        """Catch up and find the cycle of the next peripheral event."""
        self.catch_up()
        c = self.next_event()
        self.next_at = self.cycles + c if c is not None else None

    def next_event(self):
        best = None
        for p in self.peripherals:
            c = p.cycles_to_event()
            if c is not None and (best is None or c < best):
                best = c
        return best

    # ── run ──────────────────────────────────────────────────────────────
    def step(self, irq=True):
        """One instruction (or one sleep period, or an interrupt entry). Returns 'break'
        for the BREAK instruction, else None. irq=False: no interrupt is taken before the
        instruction (single stepping in the debugger)."""
        if irq and self.irq_dirty and self.sreg & 0x80 and not self.irq_wait and \
                not self.in_irq:
            if self._take_irq():
                return None
            self.irq_dirty = False
        if self.sleeping:
            self._sync()
            if self.next_at is None:
                raise SimError("SLEEP with no running peripheral: the CPU would sleep "
                               "forever")
            self.cycles = max(self.cycles, self.next_at)
            self._sync()
            return None
        if self.irq_wait:
            self.irq_wait -= 1
        pc = self.pc
        op = self.decoded[pc]
        if op is None:
            op = self.decoded[pc] = self.decode(pc)
        r = op[0](*op[1])
        if self.next_at is not None and self.cycles >= self.next_at:
            self._sync()
        return r

    def run(self, max_cycles, breakpoints=()):
        """Run until a breakpoint (word address; not checked before the first instruction),
        BREAK, or max_cycles. Returns 'breakpoint', 'break' or None."""
        end = self.cycles + max_cycles
        first = True
        step = self.step
        while self.cycles < end:
            if not first and self.pc in breakpoints and not self.sleeping:
                return "breakpoint"
            first = False
            r = step()
            if r:
                return r
        return None

    def sim_time(self):
        return self.cycles / self.f_cpu

    # ── decoding ─────────────────────────────────────────────────────────
    def decode(self, pc):
        w = self.flash[pc]
        nxt = self.flash[(pc + 1) & self.pc_mask]
        d5 = (w >> 4) & 0x1F
        r5 = (w & 0x0F) | ((w >> 5) & 0x10)
        d4 = 16 + ((w >> 4) & 0x0F)
        k8 = (w & 0x0F) | ((w >> 4) & 0xF0)
        hi4 = w >> 12
        if w == 0x0000:
            return self.op_nop, ()
        if hi4 == 0x0:
            sub = (w >> 10) & 3
            if sub == 0:
                top = (w >> 8) & 3
                if top == 1:
                    return self.op_movw, (((w >> 4) & 0xF) * 2, (w & 0xF) * 2)
                if top == 2:
                    return self.op_muls, (d4, 16 + (w & 0xF))
                if top == 3:
                    dd, rr = 16 + ((w >> 4) & 7), 16 + (w & 7)
                    kind = ((w >> 6) & 2) | ((w >> 3) & 1)
                    return (self.op_mulsu, self.op_fmul, self.op_fmuls, self.op_fmulsu)[kind], \
                        (dd, rr)
                return self.op_bad, (w,)
            return (None, self.op_cpc, self.op_sbc, self.op_add)[sub], (d5, r5)
        if hi4 == 0x1:
            return (self.op_cpse, self.op_cp, self.op_sub, self.op_adc)[(w >> 10) & 3], (d5, r5)
        if hi4 == 0x2:
            return (self.op_and, self.op_eor, self.op_or, self.op_mov)[(w >> 10) & 3], (d5, r5)
        if hi4 == 0x3:
            return self.op_cpi, (d4, k8)
        if hi4 == 0x4:
            return self.op_sbci, (d4, k8)
        if hi4 == 0x5:
            return self.op_subi, (d4, k8)
        if hi4 == 0x6:
            return self.op_ori, (d4, k8)
        if hi4 == 0x7:
            return self.op_andi, (d4, k8)
        if hi4 in (0x8, 0xA):
            q = (w & 7) | ((w >> 7) & 0x18) | ((w >> 8) & 0x20)
            base = 28 if w & 8 else 30
            if w & 0x200:
                return self.op_std, (d5, base, q)
            return self.op_ldd, (d5, base, q)
        if hi4 == 0x9:
            return self._decode9(w, nxt, d5, r5)
        if hi4 == 0xB:
            a = (w & 0x0F) | ((w >> 5) & 0x30)
            io = a if self.xt else a + 0x20
            if w & 0x0800:
                return self.op_out, (io, d5)
            return self.op_in, (d5, io)
        if hi4 == 0xC:
            k = w & 0x0FFF
            return self.op_rjmp, (k - 0x1000 if k & 0x800 else k,)
        if hi4 == 0xD:
            k = w & 0x0FFF
            return self.op_rcall, (k - 0x1000 if k & 0x800 else k,)
        if hi4 == 0xE:
            return self.op_ldi, (d4, k8)
        sel = (w >> 9) & 7
        b = w & 7
        if sel < 4:
            k = (w >> 3) & 0x7F
            return (self.op_brbs if sel < 2 else self.op_brbc), (b, k - 0x80 if k & 0x40 else k)
        if w & 8:
            return self.op_bad, (w,)
        return (self.op_bld, self.op_bst, self.op_sbrc, self.op_sbrs)[sel - 4], (d5, b)

    def _decode9(self, w, nxt, d5, r5):
        g = (w >> 9) & 7
        low = w & 0x0F
        ptr = {0x1: (30, 1), 0x2: (30, -1), 0x9: (28, 1), 0xA: (28, -1),
               0xC: (26, 0), 0xD: (26, 1), 0xE: (26, -1)}
        if g == 0:
            if low == 0x0:
                return self.op_lds, (d5, nxt)
            if low in ptr:
                return self.op_ld, (d5,) + ptr[low]
            if low in (0x4, 0x5):
                return self.op_lpm, (d5, low == 0x5)
            if low in (0x6, 0x7):
                return self.op_elpm, (d5, low == 0x7)
            if low == 0xF:
                return self.op_pop, (d5,)
            return self.op_bad, (w,)
        if g == 1:
            if low == 0x0:
                return self.op_sts, (nxt, d5)
            if low in ptr:
                return self.op_st, (d5,) + ptr[low]
            if low == 0xF:
                return self.op_push, (d5,)
            return self.op_bad, (w,)
        if g == 2:
            if (w & 0xFF8F) == 0x9408:             # SEC ... SEI
                return self.op_bset, ((w >> 4) & 7,)
            if (w & 0xFF8F) == 0x9488:             # CLC ... CLI
                return self.op_bclr, ((w >> 4) & 7,)
            simple = {0x9508: self.op_ret, 0x9518: self.op_reti, 0x9588: self.op_sleep,
                      0x9598: self.op_break, 0x95A8: self.op_nop, 0x95E8: self.op_spm,
                      0x95F8: self.op_spm, 0x9409: self.op_ijmp, 0x9509: self.op_icall}
            if w in simple:
                return simple[w], ()
            if w == 0x95C8:
                return self.op_lpm, (0, False)
            if w == 0x95D8:
                return self.op_elpm, (0, False)
            if (w & 0xFE0E) == 0x940C:
                k = ((((w >> 3) & 0x3E) | (w & 1)) << 16) | nxt
                return self.op_jmp, (k,)
            if (w & 0xFE0E) == 0x940E:
                k = ((((w >> 3) & 0x3E) | (w & 1)) << 16) | nxt
                return self.op_call, (k,)
            fn = {0x0: self.op_com, 0x1: self.op_neg, 0x2: self.op_swap, 0x3: self.op_inc,
                  0x5: self.op_asr, 0x6: self.op_lsr, 0x7: self.op_ror,
                  0xA: self.op_dec}.get(low)
            if fn:
                return fn, (d5,)
            return self.op_bad, (w,)
        if g == 3:
            d = 24 + ((w >> 3) & 6)
            k = (w & 0x0F) | ((w >> 2) & 0x30)
            return (self.op_sbiw if w & 0x100 else self.op_adiw), (d, k)
        a = (w >> 3) & 0x1F
        io = a if self.xt else a + 0x20
        if g == 4:
            return (self.op_sbic if w & 0x100 else self.op_cbi), (io, w & 7)
        if g == 5:
            return (self.op_sbis if w & 0x100 else self.op_sbi), (io, w & 7)
        return self.op_mul, (d5, r5)

    def is_two_word(self, pc):
        w = self.flash[pc & self.pc_mask]
        return (w & 0xFE0F) in (0x9000, 0x9200) or (w & 0xFE0C) == 0x940C

    def _skip(self):
        n = 2 if self.is_two_word(self.pc) else 1
        self.pc += n
        self.cycles += n

    # ── flag helpers ─────────────────────────────────────────────────────
    def _nzvs(self, r, v, keep):
        n = r >> 7 & 1
        s = self.sreg & keep
        if r == 0:
            s |= 2
        self.sreg = s | n << 2 | v << 3 | (n ^ v) << 4

    def _add(self, a, b, c):
        r = a + b + c
        res = r & 0xFF
        h = ((a & 0xF) + (b & 0xF) + c) > 0xF
        v = 1 if (a ^ res) & (b ^ res) & 0x80 else 0
        self._nzvs(res, v, 0xC0)
        self.sreg |= (r > 0xFF) | h << 5
        return res

    def _sub(self, a, b, c, keep_z=False):
        r = a - b - c
        res = r & 0xFF
        h = ((a & 0xF) - (b & 0xF) - c) < 0
        v = 1 if (a ^ b) & (a ^ res) & 0x80 else 0
        zold = self.sreg & 2
        self._nzvs(res, v, 0xC0)
        if keep_z and (res != 0 or not zold):
            self.sreg &= ~2 & 0xFF
        self.sreg |= (r < 0) | h << 5
        return res

    # ── instructions ─────────────────────────────────────────────────────
    def op_bad(self, w):
        raise SimError(f"unknown instruction 0x{w:04X} at 0x{self.pc * 2:04X}")

    def op_nop(self):
        self.pc += 1
        self.cycles += 1

    def op_movw(self, d, r):
        R = self.r
        R[d] = R[r]
        R[d + 1] = R[r + 1]
        self.pc += 1
        self.cycles += 1

    @staticmethod
    def _s8(v):
        return v - 256 if v & 0x80 else v

    def _mul_result(self, prod, shift=False):
        prod &= 0xFFFF
        c = prod >> 15 & 1
        if shift:
            prod = (prod << 1) & 0xFFFF
        R = self.r
        R[0], R[1] = prod & 0xFF, prod >> 8
        self.sreg = (self.sreg & ~3 & 0xFF) | c | (2 if prod == 0 else 0)
        self.pc += 1
        self.cycles += 2

    def op_mul(self, d, r):
        self._mul_result(self.r[d] * self.r[r])

    def op_muls(self, d, r):
        self._mul_result(self._s8(self.r[d]) * self._s8(self.r[r]))

    def op_mulsu(self, d, r):
        self._mul_result(self._s8(self.r[d]) * self.r[r])

    def op_fmul(self, d, r):
        self._mul_result(self.r[d] * self.r[r], True)

    def op_fmuls(self, d, r):
        self._mul_result(self._s8(self.r[d]) * self._s8(self.r[r]), True)

    def op_fmulsu(self, d, r):
        self._mul_result(self._s8(self.r[d]) * self.r[r], True)

    def op_add(self, d, r):
        self.r[d] = self._add(self.r[d], self.r[r], 0)
        self.pc += 1
        self.cycles += 1

    def op_adc(self, d, r):
        self.r[d] = self._add(self.r[d], self.r[r], self.sreg & 1)
        self.pc += 1
        self.cycles += 1

    def op_sub(self, d, r):
        self.r[d] = self._sub(self.r[d], self.r[r], 0)
        self.pc += 1
        self.cycles += 1

    def op_sbc(self, d, r):
        self.r[d] = self._sub(self.r[d], self.r[r], self.sreg & 1, True)
        self.pc += 1
        self.cycles += 1

    def op_cp(self, d, r):
        self._sub(self.r[d], self.r[r], 0)
        self.pc += 1
        self.cycles += 1

    def op_cpc(self, d, r):
        self._sub(self.r[d], self.r[r], self.sreg & 1, True)
        self.pc += 1
        self.cycles += 1

    def op_cpi(self, d, k):
        self._sub(self.r[d], k, 0)
        self.pc += 1
        self.cycles += 1

    def op_subi(self, d, k):
        self.r[d] = self._sub(self.r[d], k, 0)
        self.pc += 1
        self.cycles += 1

    def op_sbci(self, d, k):
        self.r[d] = self._sub(self.r[d], k, self.sreg & 1, True)
        self.pc += 1
        self.cycles += 1

    def op_cpse(self, d, r):
        self.pc += 1
        self.cycles += 1
        if self.r[d] == self.r[r]:
            self._skip()

    def _logic(self, d, v):
        self.r[d] = v
        self._nzvs(v, 0, 0xE1)
        self.pc += 1
        self.cycles += 1

    def op_and(self, d, r):
        self._logic(d, self.r[d] & self.r[r])

    def op_or(self, d, r):
        self._logic(d, self.r[d] | self.r[r])

    def op_eor(self, d, r):
        self._logic(d, self.r[d] ^ self.r[r])

    def op_andi(self, d, k):
        self._logic(d, self.r[d] & k)

    def op_ori(self, d, k):
        self._logic(d, self.r[d] | k)

    def op_mov(self, d, r):
        self.r[d] = self.r[r]
        self.pc += 1
        self.cycles += 1

    def op_ldi(self, d, k):
        self.r[d] = k
        self.pc += 1
        self.cycles += 1

    def op_com(self, d):
        v = ~self.r[d] & 0xFF
        self.r[d] = v
        self._nzvs(v, 0, 0xE0)
        self.sreg |= 1
        self.pc += 1
        self.cycles += 1

    def op_neg(self, d):
        self.r[d] = self._sub(0, self.r[d], 0)
        self.pc += 1
        self.cycles += 1

    def op_swap(self, d):
        v = self.r[d]
        self.r[d] = ((v << 4) | (v >> 4)) & 0xFF
        self.pc += 1
        self.cycles += 1

    def op_inc(self, d):
        v = (self.r[d] + 1) & 0xFF
        self.r[d] = v
        self._nzvs(v, 1 if v == 0x80 else 0, 0xE1)
        self.pc += 1
        self.cycles += 1

    def op_dec(self, d):
        v = (self.r[d] - 1) & 0xFF
        self.r[d] = v
        self._nzvs(v, 1 if v == 0x7F else 0, 0xE1)
        self.pc += 1
        self.cycles += 1

    def _shift_flags(self, r, c):
        n = r >> 7 & 1
        v = n ^ c
        self.sreg = (self.sreg & 0xE0) | c | (2 if r == 0 else 0) | n << 2 | v << 3 | \
            (n ^ v) << 4

    def op_lsr(self, d):
        v = self.r[d]
        r = v >> 1
        self.r[d] = r
        self._shift_flags(r, v & 1)
        self.pc += 1
        self.cycles += 1

    def op_ror(self, d):
        v = self.r[d]
        r = (v >> 1) | (self.sreg & 1) << 7
        self.r[d] = r
        self._shift_flags(r, v & 1)
        self.pc += 1
        self.cycles += 1

    def op_asr(self, d):
        v = self.r[d]
        r = (v >> 1) | (v & 0x80)
        self.r[d] = r
        self._shift_flags(r, v & 1)
        self.pc += 1
        self.cycles += 1

    def _word_flags(self, r, v, c):
        r15 = r >> 15
        self.sreg = (self.sreg & 0xE0) | c | (2 if r == 0 else 0) | r15 << 2 | v << 3 | \
            (r15 ^ v) << 4

    def op_adiw(self, d, k):
        R = self.r
        a = R[d] | R[d + 1] << 8
        r = (a + k) & 0xFFFF
        R[d], R[d + 1] = r & 0xFF, r >> 8
        r15, a15 = r >> 15, a >> 15
        self._word_flags(r, 1 if (not a15 and r15) else 0, 1 if (not r15 and a15) else 0)
        self.pc += 1
        self.cycles += 2

    def op_sbiw(self, d, k):
        R = self.r
        a = R[d] | R[d + 1] << 8
        r = (a - k) & 0xFFFF
        R[d], R[d + 1] = r & 0xFF, r >> 8
        r15, a15 = r >> 15, a >> 15
        self._word_flags(r, 1 if (a15 and not r15) else 0, 1 if (r15 and not a15) else 0)
        self.pc += 1
        self.cycles += 2

    def op_bset(self, s):
        self.pc += 1
        self.cycles += 1
        if s == 7 and not self.sreg & 0x80:
            self.irq_wait = 1                       # SEI: the next instruction runs first
        self.sreg |= 1 << s
        if s == 7:
            self.update_irq()

    def op_bclr(self, s):
        self.sreg &= ~(1 << s) & 0xFF
        self.pc += 1
        self.cycles += 1

    def op_bst(self, d, b):
        self.sreg = (self.sreg | 0x40) if self.r[d] >> b & 1 else (self.sreg & 0xBF)
        self.pc += 1
        self.cycles += 1

    def op_bld(self, d, b):
        if self.sreg & 0x40:
            self.r[d] |= 1 << b
        else:
            self.r[d] &= ~(1 << b) & 0xFF
        self.pc += 1
        self.cycles += 1

    def op_sbrc(self, d, b):
        self.pc += 1
        self.cycles += 1
        if not self.r[d] >> b & 1:
            self._skip()

    def op_sbrs(self, d, b):
        self.pc += 1
        self.cycles += 1
        if self.r[d] >> b & 1:
            self._skip()

    def op_sbic(self, a, b):
        self.pc += 1
        self.cycles += 1
        if not self.read(a) >> b & 1:
            self._skip()

    def op_sbis(self, a, b):
        self.pc += 1
        self.cycles += 1
        if self.read(a) >> b & 1:
            self._skip()

    def op_sbi(self, a, b):
        self.write(a, 1 << b, 1 << b)
        self.pc += 1
        self.cycles += 1 if self.xt else 2

    def op_cbi(self, a, b):
        self.write(a, 0, 1 << b)
        self.pc += 1
        self.cycles += 1 if self.xt else 2

    def op_brbs(self, s, k):
        self.pc += 1
        self.cycles += 1
        if self.sreg >> s & 1:
            self.pc += k
            self.cycles += 1

    def op_brbc(self, s, k):
        self.pc += 1
        self.cycles += 1
        if not self.sreg >> s & 1:
            self.pc += k
            self.cycles += 1

    def op_rjmp(self, k):
        self.pc = (self.pc + 1 + k) & self.pc_mask
        self.cycles += 2

    def op_rcall(self, k):
        self.push_pc(self.pc + 1)
        self.pc = (self.pc + 1 + k) & self.pc_mask
        self.cycles += 2 if self.xt else 3

    def op_jmp(self, k):
        self.pc = k & self.pc_mask
        self.cycles += 3

    def op_call(self, k):
        self.push_pc(self.pc + 2)
        self.pc = k & self.pc_mask
        self.cycles += 3 if self.xt else 4

    def op_ijmp(self):
        self.pc = (self.r[30] | self.r[31] << 8) & self.pc_mask
        self.cycles += 2

    def op_icall(self):
        self.push_pc(self.pc + 1)
        self.pc = (self.r[30] | self.r[31] << 8) & self.pc_mask
        self.cycles += 2 if self.xt else 3

    def op_ret(self):
        self.pc = self.pop_pc()
        self.cycles += 4

    def op_reti(self):
        self.pc = self.pop_pc()
        self.cycles += 4
        if self.xt:
            self.in_irq = False
            if self.lvl0ex:
                self.data[self.lvl0ex[0]] &= ~self.lvl0ex[1] & 0xFF
        else:
            self.sreg |= 0x80
        self.irq_wait = 1                           # one instruction before the next IRQ
        self.update_irq()

    def op_sleep(self):
        self.pc += 1
        self.cycles += 1
        sb = self.sleep_bit
        if sb is None or self.data[sb[0]] & sb[1]:
            self.sleeping = True

    def op_break(self):
        self.cycles += 1
        return "break"

    def op_spm(self):
        self.pc += 1
        self.cycles += 1

    def op_in(self, d, a):
        self.r[d] = self.read(a)
        self.pc += 1
        self.cycles += 1

    def op_out(self, a, r):
        self.write(a, self.r[r])
        self.pc += 1
        self.cycles += 1

    def _dread(self, addr):
        if not self.xt and addr < 32:
            return self.r[addr]
        return self.read(addr)

    def _dwrite(self, addr, v):
        if not self.xt and addr < 32:
            self.r[addr] = v
        else:
            self.write(addr, v)

    def op_lds(self, d, k):
        self.r[d] = self._dread(k)
        self.pc += 2
        self.cycles += 3 if self.xt else 2

    def op_sts(self, k, r):
        self._dwrite(k, self.r[r])
        self.pc += 2
        self.cycles += 2

    def _ptr(self, base):
        return self.r[base] | self.r[base + 1] << 8

    def _set_ptr(self, base, v):
        v &= 0xFFFF
        self.r[base], self.r[base + 1] = v & 0xFF, v >> 8

    def op_ld(self, d, base, mode):
        p = self._ptr(base)
        if mode < 0:
            p = (p - 1) & 0xFFFF
            self._set_ptr(base, p)
        self.r[d] = self._dread(p)
        if mode > 0:
            self._set_ptr(base, p + 1)
        self.pc += 1
        self.cycles += 2

    def op_st(self, r, base, mode):
        p = self._ptr(base)
        v = self.r[r]
        if mode < 0:
            p = (p - 1) & 0xFFFF
            self._set_ptr(base, p)
        self._dwrite(p, v)
        if mode > 0:
            self._set_ptr(base, p + 1)
        self.pc += 1
        self.cycles += 1 if self.xt else 2

    def op_ldd(self, d, base, q):
        self.r[d] = self._dread((self._ptr(base) + q) & 0xFFFF)
        self.pc += 1
        self.cycles += 2

    def op_std(self, r, base, q):
        self._dwrite((self._ptr(base) + q) & 0xFFFF, self.r[r])
        self.pc += 1
        self.cycles += 1 if self.xt else 2

    def _flash_byte(self, z):
        w = self.flash[(z >> 1) & self.pc_mask]
        return (w >> 8) if z & 1 else (w & 0xFF)

    def op_lpm(self, d, inc):
        z = self._ptr(30)
        self.r[d] = self._flash_byte(z)
        if inc:
            self._set_ptr(30, z + 1)
        self.pc += 1
        self.cycles += 3

    def op_elpm(self, d, inc):
        rz = self.data[self.rampz_a] if self.rampz_a is not None else 0
        z = rz << 16 | self._ptr(30)
        self.r[d] = self._flash_byte(z)
        if inc:
            z += 1
            self._set_ptr(30, z)
            if self.rampz_a is not None:
                self.data[self.rampz_a] = (z >> 16) & 0xFF
        self.pc += 1
        self.cycles += 3

    def op_push(self, r):
        self.push(self.r[r])
        self.pc += 1
        self.cycles += 1 if self.xt else 2

    def op_pop(self, d):
        self.r[d] = self.pop()
        self.pc += 1
        self.cycles += 2


# ── helpers for the UI ──────────────────────────────────────────────────────
def io_names(dev):
    """{data address: register name} for the I/O view (16-bit registers as NAMEL/NAMEH)."""
    out = {}
    for name, (addr, size) in dev.registers.items():
        if size == 1:
            out.setdefault(addr, name)
        else:
            for i in range(size):
                out.setdefault(addr + i, name + ("L", "H", "2", "3")[i] if size <= 4
                               else f"{name}[{i}]")
    return out
