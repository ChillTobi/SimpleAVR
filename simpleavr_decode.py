"""
simpleavr_decode.py - protocol decoders for the logic analyzer (no Qt): UART, SPI, I2C and
a parallel bus.

Every decoder takes the sampled logic levels (numpy arrays of 0 / 1, one per signal), the
sample rate and the time of the first sample, and returns a list of Frame: a time span, the
short text drawn on the screen, the text of the table and an error flag. Only what lies in
the samples is decoded; a frame cut at either end is left out.
"""

from dataclasses import dataclass

import numpy as np

MAX_FRAMES = 50_000


@dataclass
class Frame:
    t0: float
    t1: float
    label: str          # on the screen
    kind: str           # table column "Type": Data, Start, Stop, Address, ...
    text: str           # table column "Data"
    error: str = ""     # table column "Note" ('' = fine)


def _rises(x):
    return np.flatnonzero((x[:-1] == 0) & (x[1:] == 1)) + 1


def _falls(x):
    return np.flatnonzero((x[:-1] == 1) & (x[1:] == 0)) + 1


def fmt_byte(v, bits=8):
    w = (bits + 3) // 4
    return f"0x{v:0{w}X}"


def _ascii(v):
    if v == 0x0A:
        return "\\n"
    if v == 0x0D:
        return "\\r"
    if v == 0x09:
        return "\\t"
    return chr(v) if 0x20 <= v < 0x7F else ""


# ── UART ────────────────────────────────────────────────────────────────────
def uart(x, fs, t0, baud, bits=8, parity="N", stop=1, invert=False):
    """Asynchronous serial: idle high, start bit low, LSB first."""
    x = np.asarray(x, np.uint8)
    if invert:
        x = 1 - x
    spb = fs / float(baud)
    if spb < 3:
        raise ValueError(f"{fs / 1e3:g} kS/s is too slow for {baud} baud: at least 3 "
                         "samples per bit are needed (better 8 or more).")
    n = len(x)
    nbits = 1 + bits + (parity != "N") + stop
    out = []
    next_ok = 0
    offs = (np.arange(nbits) + 0.5) * spb
    w = 1 << np.arange(bits)
    for f in _falls(x):
        if f < next_ok:
            continue
        idx = np.round(f - 0.5 + offs).astype(np.int64)
        if idx[-1] >= n:
            break
        v = x[idx]
        if v[0] != 0:                               # a glitch, not a start bit
            continue
        data = int(np.dot(v[1:1 + bits], w))
        err = []
        if parity != "N":
            ones = int(v[1:1 + bits].sum()) + int(v[1 + bits])
            if (parity == "E" and ones % 2) or (parity == "O" and not ones % 2):
                err.append("parity error")
        if (v[-stop:] == 0).any():
            err.append("framing error (no stop bit)")
        ch = _ascii(data)
        out.append(Frame(t0 + (f - 0.5) / fs, t0 + (f - 0.5 + nbits * spb) / fs,
                         fmt_byte(data, bits) + (f" '{ch}'" if ch else ""), "Data",
                         fmt_byte(data, bits) + (f"  '{ch}'" if ch else "") + f"  ({data})",
                         ", ".join(err)))
        next_ok = int(f + (nbits - 0.5) * spb)      # the next start bit after the stop bit
        if len(out) >= MAX_FRAMES:
            break
    return out


# ── SPI ─────────────────────────────────────────────────────────────────────
def spi(sck, mosi, miso, cs, fs, t0, cpol=0, cpha=0, bits=8, msb_first=True):
    """SPI words: sampled on the leading edge (CPHA 0) or the trailing edge (CPHA 1) of
    SCK; with CS (active low) a word starts at every CS falling edge. mosi / miso / cs may be
    None."""
    sck = np.asarray(sck, np.uint8)
    sample_rising = (cpol == cpha)
    edges = _rises(sck) if sample_rising else _falls(sck)
    n = len(sck)
    segs = []
    if cs is not None:
        cs = np.asarray(cs, np.uint8)
        starts = list(_falls(cs))
        ends = list(_rises(cs))
        if cs[0] == 0:
            starts = [0] + starts               # a transfer that began before the samples:
            first_cut = True                    # its first word may be cut, left out below
        else:
            first_cut = False
        for i, s in enumerate(starts):
            e = next((e for e in ends if e > s), n)
            segs.append((s, e, i == 0 and first_cut))
    else:
        segs.append((0, n, True))
    weights = (1 << np.arange(bits)[::-1]) if msb_first else (1 << np.arange(bits))
    out = []
    for s, e, cut in segs:
        a, b = np.searchsorted(edges, s), np.searchsorted(edges, e)
        ed = edges[a:b]
        if cut and cs is not None:
            continue                            # unknown word alignment
        total = len(ed)
        k = total // bits
        if not k:
            continue
        ed = ed[:k * bits].reshape(k, bits)
        lines = []
        for name, sig in (("MOSI", mosi), ("MISO", miso)):
            if sig is not None:
                vals = np.asarray(sig, np.uint8)[ed] @ weights
                lines.append((name, vals))
        for j in range(k):
            # the span: from the first clock edge of the word to its last (+ half a bit)
            i0, i1 = int(ed[j, 0]), int(ed[j, -1])
            half = max(1, (i1 - i0) // max(1, 2 * (bits - 1)))
            parts = [(nm, int(v[j])) for nm, v in lines]
            label = " / ".join(fmt_byte(v, bits) for _, v in parts) or "word"
            text = "   ".join(f"{nm} {fmt_byte(v, bits)}" for nm, v in parts)
            out.append(Frame(t0 + (i0 - half) / fs, t0 + (i1 + half) / fs, label, "Data",
                             text))
        if total != k * bits and cs is not None:
            out.append(Frame(t0 + edges[a + k * bits] / fs, t0 + e / fs, "?", "Data",
                             f"{total - k * bits} clocks left over", "incomplete word"))
        if len(out) >= MAX_FRAMES:
            break
    return out


# ── I2C ─────────────────────────────────────────────────────────────────────
def i2c(scl, sda, fs, t0):
    """I2C: start / repeated start, address with R/W, data bytes with ACK / NACK, stop."""
    scl = np.asarray(scl, np.uint8)
    sda = np.asarray(sda, np.uint8)
    n = len(scl)
    sf, sr = _falls(sda), _rises(sda)
    # start: SDA falls while SCL is high; stop: SDA rises while SCL is high
    starts = sf[(scl[sf] == 1) & (scl[sf - 1] == 1)]
    stops = sr[(scl[sr] == 1) & (scl[sr - 1] == 1)]
    clk = _rises(scl)
    ev = sorted([(int(i), "S") for i in starts] + [(int(i), "P") for i in stops])
    out = []
    for k, (i, kind) in enumerate(ev):
        t = t0 + i / fs
        if kind == "P":
            out.append(Frame(t, t, "P", "Stop", "Stop"))
            continue
        out.append(Frame(t, t, "S", "Start", "Start" if not out or out[-1].kind == "Stop"
                         else "Repeated start"))
        end = ev[k + 1][0] if k + 1 < len(ev) else n
        ed = clk[(clk > i) & (clk < end)]
        nbyte = len(ed) // 9
        bits = sda[ed[:nbyte * 9]].reshape(nbyte, 9) if nbyte else np.zeros((0, 9), int)
        for j in range(nbyte):
            v = int(bits[j, :8] @ (1 << np.arange(7, -1, -1)))
            ack = "ACK" if bits[j, 8] == 0 else "NACK"
            e0, e8 = int(ed[j * 9]), int(ed[j * 9 + 8])
            half = max(1, (e8 - e0) // 16)
            ta, tb = t0 + (e0 - half) / fs, t0 + (e8 + half) / fs
            if j == 0:
                addr, rw = v >> 1, "R" if v & 1 else "W"
                out.append(Frame(ta, tb, f"{fmt_byte(addr)[2:]}h {rw} {ack[0]}", "Address",
                                 f"0x{addr:02X} {'read' if rw == 'R' else 'write'}  {ack}",
                                 "" if ack == "ACK" else "no device answered"))
            else:
                out.append(Frame(ta, tb, f"{fmt_byte(v)} {ack[0]}", "Data",
                                 f"{fmt_byte(v)}  ({v})  {ack}"))
        if len(out) >= MAX_FRAMES:
            break
    return out


# ── parallel bus ────────────────────────────────────────────────────────────
def bus(lines, fs, t0, clock=None, rising=True):
    """The value of several lines (lines[0] = bit 0). With a clock line it is sampled on
    its edges, else every change of the value is one frame."""
    lines = [np.asarray(x, np.uint8) for x in lines]
    v = np.zeros(len(lines[0]), np.int64)
    for b, x in enumerate(lines):
        v |= x.astype(np.int64) << b
    nb = len(lines)
    out = []
    if clock is not None:
        clock = np.asarray(clock, np.uint8)
        ed = _rises(clock) if rising else _falls(clock)
        for j, i in enumerate(ed[:MAX_FRAMES]):
            nxt = ed[j + 1] if j + 1 < len(ed) else len(v)
            val = int(v[i])
            out.append(Frame(t0 + i / fs, t0 + nxt / fs, fmt_byte(val, nb), "Data",
                             f"{fmt_byte(val, nb)}  ({val})  {val:0{nb}b}b"))
        return out
    ch = np.flatnonzero(np.diff(v)) + 1
    bounds = np.r_[0, ch, len(v)]
    for j in range(min(len(bounds) - 1, MAX_FRAMES)):
        i, nxt = int(bounds[j]), int(bounds[j + 1])
        val = int(v[i])
        out.append(Frame(t0 + i / fs, t0 + nxt / fs, fmt_byte(val, nb), "Data",
                         f"{fmt_byte(val, nb)}  ({val})  {val:0{nb}b}b"))
    return out


PROTOCOLS = ("off", "uart", "spi", "i2c", "bus")
LABELS = {"off": "Decode off", "uart": "UART", "spi": "SPI", "i2c": "I2C", "bus": "Bus"}
# the signals of every protocol: (key, label, optional)
SIGNALS = {
    "uart": [("rx", "Data", False)],
    "spi": [("sck", "SCK", False), ("mosi", "MOSI", True), ("miso", "MISO", True),
            ("cs", "CS", True)],
    "i2c": [("scl", "SCL", False), ("sda", "SDA", False)],
    "bus": [("clk", "Clock", True)],
}


def decode(proto, la, fs, t0, opt):
    """la: (n, 4) logic levels of LA0..LA3; opt: the settings of the protocol (signal keys
    -> LA index or -1, and the protocol's options)."""
    def sig(key):
        i = int(opt.get(key, -1))
        return la[:, i] if 0 <= i < la.shape[1] else None
    if proto == "uart":
        x = sig("rx")
        if x is None:
            raise ValueError("Choose the data line.")
        return uart(x, fs, t0, int(opt.get("baud", 9600)), int(opt.get("bits", 8)),
                    opt.get("parity", "N"), int(opt.get("stop", 1)),
                    bool(opt.get("invert", False)))
    if proto == "spi":
        if sig("sck") is None:
            raise ValueError("Choose the SCK line.")
        mode = int(opt.get("mode", 0))
        return spi(sig("sck"), sig("mosi"), sig("miso"), sig("cs"), fs, t0, mode >> 1,
                   mode & 1, int(opt.get("bits", 8)), bool(opt.get("msb", True)))
    if proto == "i2c":
        if sig("scl") is None or sig("sda") is None:
            raise ValueError("Choose the SCL and SDA lines.")
        return i2c(sig("scl"), sig("sda"), fs, t0)
    if proto == "bus":
        mask = int(opt.get("mask", 0xF))
        clk = int(opt.get("clk", -1))
        lines = [la[:, i] for i in range(la.shape[1]) if mask >> i & 1 and i != clk]
        if not lines:
            raise ValueError("Choose the bus lines.")
        return bus(lines, fs, t0, sig("clk"), bool(opt.get("rising", True)))
    return []


# ── protocol trigger ────────────────────────────────────────────────────────
PROTO_TRIGGER = ("uart", "i2c", "spi", "bus")


def _hex_tokens(tokens):
    out = []
    for t in tokens:
        t = t.lower().removeprefix("0x")
        if not t or len(t) > 2 or any(c not in "0123456789abcdef" for c in t):
            return None
        out.append(int(t, 16))
    return out


def parse_match(proto, text):
    """The trigger pattern of a match text.
    Bus: values in hex or binary with x for any bit ('A', '3 4', '0b1x01'): the bus takes
    these values one after the other (one per change, or per clock edge); empty: any value.
    SPI: MOSI or MISO (default MOSI), then words in hex ('9F', 'MISO EF 40 18'); empty: any
    word.
    UART: hex bytes ('48 65', '0x0D 0x0A') or text ('Hello', '"OK\\r\\n"'); empty: any byte.
    I2C: address in hex, then optionally R or W, then data bytes in hex ('50', '50 W 00 10');
    empty: any address. Raises ValueError."""
    text = text.strip()
    if proto == "uart":
        if not text:
            return {"bytes": []}
        hx = _hex_tokens(text.replace(",", " ").split())
        if hx is not None and not (text.startswith('"') or text.startswith("'")):
            return {"bytes": hx}
        if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
            text = text[1:-1]
        raw = text.encode("latin-1", "replace").decode("unicode_escape").encode("latin-1")
        return {"bytes": list(raw)}
    if proto == "i2c":
        tok = text.replace(",", " ").split()
        if not tok:
            return {"addr": None, "rw": None, "data": []}
        addr = _hex_tokens(tok[:1])
        if addr is None or addr[0] > 0x7F:
            raise ValueError(f"'{tok[0]}' is no 7-bit address in hex (e.g. 50)")
        rest, rw = tok[1:], None
        if rest and rest[0].upper() in ("R", "W"):
            rw, rest = rest[0].upper(), rest[1:]
        data = _hex_tokens(rest)
        if data is None:
            raise ValueError("the data bytes must be hex (e.g. 50 W 00 10)")
        return {"addr": addr[0], "rw": rw, "data": data}
    if proto == "spi":
        tok = text.replace(",", " ").split()
        line = "MOSI"
        if tok and tok[0].upper() in ("MOSI", "MISO"):
            line, tok = tok[0].upper(), tok[1:]
        words = []
        for t in tok:
            t2 = t.lower().removeprefix("0x")
            if not t2 or len(t2) > 4 or any(c not in "0123456789abcdef" for c in t2):
                raise ValueError(f"'{t}' is no word in hex (e.g. MOSI 9F 00)")
            words.append(int(t2, 16))
        return {"line": line, "words": words}
    if proto == "bus":
        vals = []
        for t in text.replace(",", " ").split():
            low = t.lower()
            if low.startswith("0b"):                  # binary needs the prefix (1b is hex)
                bits = low[2:]
                if not bits or set(bits) - set("01x"):
                    raise ValueError(f"'{t}' is no binary value (e.g. 0b1x01)")
                v = int(bits.replace("x", "0"), 2)
                care = int("".join("0" if c == "x" else "1" for c in bits), 2)
                vals.append((v, care))
            else:
                h = _hex_tokens([t])
                if h is None:
                    raise ValueError(f"'{t}' is no value in hex or binary (e.g. A, 0b1x01)")
                vals.append((h[0], -1))
        return {"values": vals}
    raise ValueError("A protocol trigger works with UART, I2C, SPI and the bus.")


def _frame_value(f):
    """The byte of a UART / I2C data frame."""
    try:
        return int(f.label.split()[0], 16)
    except (ValueError, IndexError):
        return None


def find_matches(proto, frames, pat, state):
    """Times where the pattern starts, in frames that follow the frames seen before.
    state (a dict, kept by the caller) carries the bytes of a UART sequence and the
    I2C transaction across calls."""
    hits = []
    if proto == "uart":
        want = pat["bytes"]
        hist = state.setdefault("hist", [])         # [(t0, byte)]
        for f in frames:
            v = _frame_value(f)
            if v is None or f.error:
                hist.clear()
                continue
            if not want:
                hits.append(f.t0)
                continue
            hist.append((f.t0, v))
            del hist[:-len(want)]
            if len(hist) == len(want) and [b for _, b in hist] == want:
                hits.append(hist[0][0])
                hist.clear()
        return hits
    if proto == "i2c":
        tr = state.setdefault("tr", None)
        for f in frames:
            if f.kind == "Start":
                tr = {"t": f.t0, "n": -1, "ok": True, "hit": False}
            elif tr is None:
                continue
            elif f.kind == "Stop":
                tr = None
            elif f.kind == "Address":
                a = int(f.text.split()[0], 16)
                rw = "R" if " read" in f.text else "W"
                tr["n"] = 0
                tr["ok"] = (pat["addr"] is None or a == pat["addr"]) and \
                    (pat["rw"] is None or rw == pat["rw"])
            elif f.kind == "Data" and tr["n"] >= 0:
                if tr["ok"] and tr["n"] < len(pat["data"]):
                    tr["ok"] = _frame_value(f) == pat["data"][tr["n"]]
                tr["n"] += 1
            if tr is not None and tr["ok"] and not tr["hit"] and tr["n"] >= len(pat["data"]):
                hits.append(tr["t"])
                tr["hit"] = True
        state["tr"] = tr
        return hits
    if proto == "bus":
        want = pat["values"]
        hist = state.setdefault("hist", [])         # [(t0, value)]
        for f in frames:
            try:
                v = int(f.label, 16)
            except ValueError:
                hist.clear()
                continue
            if not want:
                hits.append(f.t0)
                continue
            hist.append((f.t0, v))
            del hist[:-len(want)]
            if len(hist) == len(want) and all((x & c) == (w & c)
                                              for (_, x), (w, c) in zip(hist, want)):
                hits.append(hist[0][0])
                hist.clear()
        return hits
    if proto == "spi":
        want, line = pat["words"], pat["line"]
        hist = state.setdefault("hist", [])         # [(t0, word)]
        for f in frames:
            v = None
            parts = f.text.split()
            if line in parts and not f.error:
                try:
                    v = int(parts[parts.index(line) + 1], 16)
                except (ValueError, IndexError):
                    v = None
            if v is None:
                hist.clear()
                continue
            if not want:
                hits.append(f.t0)
                continue
            hist.append((f.t0, v))
            del hist[:-len(want)]
            if len(hist) == len(want) and [w for _, w in hist] == want:
                hits.append(hist[0][0])
                hist.clear()
        return hits
    return hits
