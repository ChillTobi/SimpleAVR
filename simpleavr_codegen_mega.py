"""Code generator for the classic ATmegas: ATmega8(A), ATmega16(A), ATmega32(A), ATmega64(A),
ATmega128(A), ATmega48(A/P/PA), ATmega168(A/P/PA), ATmega324(A/P/PA), ATmega644(A/P/PA),
ATmega1284(P) and ATmega2560 (the ATmega328P/PB stay with simpleavr_codegen).

The target is the project's device and its package (DIP-28 / TQFP-32, DIP-40 / TQFP-44,
TQFP-64, TQFP-100). A pin gets a function: unused, GPIO (pull-up, external interrupt INTn,
pin change interrupt), a signal of a USART, the SPI, the TWI, a timer (compare outputs,
clock input, input capture, the 32.768 kHz crystal of the asynchronous timer), an ADC input,
a comparator input, a JTAG pin, a signal of the external memory interface, the clock
output or the reset pin. The fuses are those of
the device pack (simpleavr_codegen_mega_data): the clock source and start-up time, CKDIV8,
brown-out, boot section, ... ; the system clock follows them (internal RC oscillators,
crystal, external clock) and the clock prescaler (CLKPR) the code sets.

generate() turns the settings into C files for avr-libc: board.h, system.c/h (clock
prescaler, watchdog, JTAG off when its pins are used, sleep mode, power reduction),
xmem.c/h (external memory interface), gpio.c/h, usartN.c/h (asynchronous with receive
buffer and stdio, or SPI master), spi.c/h (master), twi.c/h (I2C master), timer.c/h
(normal, CTC, fast and phase correct PWM with TOP fixed or in OCRnA, input capture, the
asynchronous timer), adc.c/h (single conversions, free running or auto-triggered, the
temperature sensor, VCC through the bandgap), ac.c/h and, when asked for, main.c.

The same interface as simpleavr_codegen (the AVR code generator): the window of
simpleavr_codegen_ui works with this module. Code between /* USER CODE BEGIN x */ and
/* USER CODE END x */ stays when the files are generated again; the settings live in
<project>.codegen.json.
"""

import json
import re
import sys

# shared with the AVR code generator
from simpleavr_codegen import (GEN_MARK, CONFIG_EXT, _ub, _head, _header,  # noqa: F401
                               fmt_hz, merge_user_code, is_generated, plan, write_files,
                               config_path)
from simpleavr_codegen import KIND_COLORS as _KC
import simpleavr_codegen_mega_data as md
import simpleavr_codegen_nrf24 as nrf
import simpleavr_codegen_ssd1306 as ssd

KIND_COLORS = dict(_KC, jtag="#bcaaa4", xmem="#b39ddb")
ARCH = "avr"
DEVICE_NAMES = tuple(d["name"] for d in md.DEVICES.values())


# ── devices ──────────────────────────────────────────────────────────────────
def supported(device):
    return (device or "").lower() in md.DEVICES


def _tg(x):
    return x["target"] if isinstance(x, dict) else x


def device_of(target):
    return _tg(target).split(".")[0]


def _dev(x):
    """The device data of a configuration, a target ('atmega16a.dip40') or a device."""
    return md.DEVICES[device_of(x)]


def device_name(cfg):
    return _dev(cfg)["name"]


def family(x):
    """'m8' (ATmega8), 'mx8' (48 / 168), 'm16' (16 / 32), 'm1284' (324 / 644 / 1284),
    'm64' (64 / 128) or 'm2560'."""
    return _dev(x)["pins"]


def pkg_of(target):
    return _tg(target).split(".")[1]


def targets_for(device):
    """[(target, text)] of the device's packages."""
    d = md.DEVICES.get((device or "").lower())
    if d is None:
        return []
    return [(f"{device.lower()}.{p}", f"{d['name']}, {md.PACKAGES[p][0]}")
            for p in md.FAMILY_PACKAGES[d["pins"]]]


def target_of(device):
    t = targets_for(device)
    return t[0][0] if t else None


def f_max(x):
    return _dev(x)["fmax"]


def device_text(cfg):
    d = _dev(cfg)
    return (f"{d['name']}: flash {d['flash'] // 1024} KB, RAM "
            f"{d['sram'] // 1024 if d['sram'] >= 1024 else d['sram']}"
            f"{' KB' if d['sram'] >= 1024 else ' bytes'}, EEPROM "
            f"{d['eeprom'] // 1024 if d['eeprom'] >= 1024 else d['eeprom']}"
            f"{' KB' if d['eeprom'] >= 1024 else ' bytes'}, up to {fmt_hz(d['fmax'])}")


def package(target):
    return md.PACKAGES[pkg_of(target)][1]


def package_kind(target):
    return "dip" if pkg_of(target).startswith("dip") else "qfp"


def is_board(target):
    return False


BOARDS = {}
UNO_FORM = {}
XTAL_BOARDS = ()


def board_name(target, pin, default=""):
    return default


def is_tiny(cfg):
    return False


def is_u4(cfg):
    return False


def is_pb(cfg):
    return False


def pin_number(target, pin):
    pk = package(target)
    return pk.index(pin) + 1 if pin in pk else None


def insts(x):
    return set(_dev(x)["insts"])


def has_reg(x, reg):
    return reg in _dev(x)["regs"]


# ── register bits ────────────────────────────────────────────────────────────
_BITS = {}


def _bitmap(dev):
    """{bit name: (register, bit)} of a device: the ATDF bit fields, a field of several
    bits as name + index (CS0 0x07: CS00 .. CS02; WGM1 0x18 of TCCR1B: WGM12, WGM13)."""
    if dev in _BITS:
        return _BITS[dev]
    out = {}
    for reg, fields in md.DEVICES[dev]["regs"].items():
        if reg.startswith(("PCMSK", "GPIOR")):
            continue
        for f, mask in fields.items():
            if f == reg or mask > 0xFF:
                continue
            pos = [b for b in range(8) if mask >> b & 1]
            if len(pos) == 1:
                out.setdefault(f, (reg, pos[0]))
                continue
            start = 2 if f.startswith("WGM") and reg.endswith("B") else 0
            for i, b in enumerate(pos):
                out.setdefault(f"{f}{start + i}", (reg, b))
    _BITS[dev] = out
    return out


def bit(x, name):
    """The register of a bit; KeyError when the device has no such bit."""
    return _bitmap(device_of(x))[name][0]


def has_bit(x, name):
    return name in _bitmap(device_of(x))


def _bv(bits):
    return " | ".join(f"_BV({b})" for b in bits) if bits else "0"


def irq(x, name):
    """The vector name of an interrupt ('TIMER1_OVF' -> 'TIMER1_OVF_vect'), None when the
    device has none."""
    return f"{name}_vect" if name in _dev(x)["irqs"] else None


# ── functions of the pins ────────────────────────────────────────────────────
FUNCS = {
    "unused": ("Unused", "Unused", "unused", None),
    "gpio_in": ("GPIO input", "Input", "gpio", "gpio"),
    "gpio_out": ("GPIO output", "Output", "gpio", "gpio"),
    "reset": ("Reset", "RESET", "reset", None),
    "xtal1": ("Crystal / clock XTAL1 (Fuses page)", "XTAL1", "clock", None),
    "xtal2": ("Crystal XTAL2 (Fuses page)", "XTAL2", "clock", None),
    "clko": ("Clock output CLKO (fuse CKOUT)", "CLKO", "clock", None),
    "tosc1": ("32.768 kHz crystal TOSC1 (asynchronous timer)", "TOSC1", "clock", "tosc"),
    "tosc2": ("32.768 kHz crystal TOSC2 (asynchronous timer)", "TOSC2", "clock", "tosc"),
    "sck": ("SPI SCK (clock)", "SPI SCK", "spi", "spi"),
    "mosi": ("SPI MOSI", "SPI MOSI", "spi", "spi"),
    "miso": ("SPI MISO", "SPI MISO", "spi", "spi"),
    "ss": ("SPI SS (chip select, an output)", "SPI SS", "spi", "spi"),
    "sda": ("TWI SDA (I2C data)", "I2C SDA", "i2c", "twi"),
    "scl": ("TWI SCL (I2C clock)", "I2C SCL", "i2c", "twi"),
    "ain0": ("Comparator input AIN0 (+)", "AIN0 (+)", "analog", "ac"),
    "ain1": ("Comparator input AIN1 (-)", "AIN1 (-)", "analog", "ac"),
    "tck": ("JTAG TCK", "JTAG TCK", "jtag", "jtag"),
    "tms": ("JTAG TMS", "JTAG TMS", "jtag", "jtag"),
    "tdo": ("JTAG TDO", "JTAG TDO", "jtag", "jtag"),
    "tdi": ("JTAG TDI", "JTAG TDI", "jtag", "jtag"),
}
for _n in range(4):
    FUNCS[f"rxd{_n}"] = (f"USART{_n} RXD (receive)", f"USART{_n} RXD", "uart", f"usart{_n}")
    FUNCS[f"txd{_n}"] = (f"USART{_n} TXD (transmit)", f"USART{_n} TXD", "uart", f"usart{_n}")
    FUNCS[f"xck{_n}"] = (f"USART{_n} XCK (clock of the SPI master mode)", f"USART{_n} XCK",
                         "uart", f"usart{_n}")
for _n in range(8):
    FUNCS[f"ad{_n}"] = (f"External memory AD{_n} (address / data)", f"XMEM AD{_n}", "xmem",
                        "xmem")
    FUNCS[f"a{8 + _n}"] = (f"External memory A{8 + _n} (high address)", f"XMEM A{8 + _n}",
                           "xmem", "xmem")
for _n, _t in (("wr", "WR (write strobe)"), ("rd", "RD (read strobe)"),
               ("ale", "ALE (address latch enable)")):
    FUNCS[_n] = (f"External memory {_t}", f"XMEM {_n.upper()}", "xmem", "xmem")
for _n in range(8):
    FUNCS[f"int{_n}"] = (f"External interrupt INT{_n} (input)", f"INT{_n}", "int", "exint")
for _n in range(16):
    FUNCS[f"adc{_n}"] = (f"ADC input ADC{_n}", f"ADC{_n}", "analog", "adc")
for _n in range(6):
    for _c in ("", "a", "b", "c"):
        FUNCS[f"oc{_n}{_c}"] = (f"Timer{_n} output OC{_n}{_c.upper()} (PWM, compare)",
                                f"OC{_n}{_c.upper()}", "timer", f"timer{_n}")
    FUNCS[f"t{_n}"] = (f"Timer{_n} clock input T{_n}", f"T{_n}", "timer", f"timer{_n}")
    FUNCS[f"icp{_n}"] = (f"Timer{_n} input capture ICP{_n}", f"ICP{_n}", "timer",
                         f"timer{_n}")
JTAG_FUNCS = ("tck", "tms", "tdo", "tdi")
CLOCK_FUNCS = ("xtal1", "xtal2")


def _port(port, funcs=None, n=8):
    funcs = funcs or {}
    return {f"P{port}{i}": list(funcs.get(i, ())) for i in range(n)}


# the pins of each pin family (datasheets; the ATDF has gaps and errors here)
_MX8 = {**_port("B", {0: ["icp1", "clko"], 1: ["oc1a"], 2: ["ss", "oc1b"], 3: ["mosi", "oc2a"],
                      4: ["miso"], 5: ["sck"], 6: ["tosc1"], 7: ["tosc2"]}),
        **_port("C", {0: ["adc0"], 1: ["adc1"], 2: ["adc2"], 3: ["adc3"],
                      4: ["adc4", "sda"], 5: ["adc5", "scl"], 6: ["reset"]}, 7),
        **_port("D", {0: ["rxd0"], 1: ["txd0"], 2: ["int0"], 3: ["int1", "oc2b"],
                      4: ["t0", "xck0"], 5: ["oc0b", "t1"], 6: ["oc0a", "ain0"],
                      7: ["ain1"]}),
        "ADC6": ["adc6"], "ADC7": ["adc7"]}
_M8 = {**_port("B", {0: ["icp1"], 1: ["oc1a"], 2: ["ss", "oc1b"], 3: ["mosi", "oc2"],
                     4: ["miso"], 5: ["sck"], 6: ["tosc1"], 7: ["tosc2"]}),
       **_port("C", {0: ["adc0"], 1: ["adc1"], 2: ["adc2"], 3: ["adc3"],
                     4: ["adc4", "sda"], 5: ["adc5", "scl"], 6: ["reset"]}, 7),
       **_port("D", {0: ["rxd0"], 1: ["txd0"], 2: ["int0"], 3: ["int1"], 4: ["t0"],
                     5: ["t1"], 6: ["ain0"], 7: ["ain1"]}),
       "ADC6": ["adc6"], "ADC7": ["adc7"]}
_M16 = {**_port("A", {i: [f"adc{i}"] for i in range(8)}),
        **_port("B", {0: ["t0"], 1: ["t1"], 2: ["int2", "ain0"], 3: ["oc0", "ain1"],
                      4: ["ss"], 5: ["mosi"], 6: ["miso"], 7: ["sck"]}),
        **_port("C", {0: ["scl"], 1: ["sda"], 2: ["tck"], 3: ["tms"], 4: ["tdo"], 5: ["tdi"],
                      6: ["tosc1"], 7: ["tosc2"]}),
        **_port("D", {0: ["rxd0"], 1: ["txd0"], 2: ["int0"], 3: ["int1"], 4: ["oc1b"],
                      5: ["oc1a"], 6: ["icp1"], 7: ["oc2"]})}
_M1284 = {**_port("A", {i: [f"adc{i}"] for i in range(8)}),
          **_port("B", {0: ["t0", "xck0"], 1: ["t1", "clko"], 2: ["int2", "ain0"],
                        3: ["oc0a", "ain1"], 4: ["ss", "oc0b"], 5: ["mosi", "icp3"],
                        6: ["miso", "oc3a"], 7: ["sck", "oc3b"]}),
          **_port("C", {0: ["scl"], 1: ["sda"], 2: ["tck"], 3: ["tms"], 4: ["tdo"],
                        5: ["tdi"], 6: ["tosc1"], 7: ["tosc2"]}),
          **_port("D", {0: ["rxd0", "t3"], 1: ["txd0"], 2: ["int0", "rxd1"],
                        3: ["int1", "txd1"], 4: ["oc1b", "xck1"], 5: ["oc1a"],
                        6: ["icp1", "oc2b"],
                        7: ["oc2a"]})}
_XA = {i: [f"ad{i}"] for i in range(8)}
_XC = {i: [f"a{8 + i}"] for i in range(8)}
_M64 = {**_port("A", _XA),
        **_port("B", {0: ["ss"], 1: ["sck"], 2: ["mosi"], 3: ["miso"], 4: ["oc0"],
                      5: ["oc1a"], 6: ["oc1b"], 7: ["oc2", "oc1c"]}),
        **_port("C", _XC),
        **_port("D", {0: ["scl", "int0"], 1: ["sda", "int1"], 2: ["rxd1", "int2"],
                      3: ["txd1", "int3"], 4: ["icp1"], 6: ["t1"], 7: ["t2"]}),
        **_port("E", {0: ["rxd0"], 1: ["txd0"], 2: ["ain0"], 3: ["oc3a", "ain1"],
                      4: ["oc3b", "int4"], 5: ["oc3c", "int5"], 6: ["t3", "int6"],
                      7: ["icp3", "int7"]}),
        **_port("F", {0: ["adc0"], 1: ["adc1"], 2: ["adc2"], 3: ["adc3"],
                      4: ["adc4", "tck"], 5: ["adc5", "tms"], 6: ["adc6", "tdo"],
                      7: ["adc7", "tdi"]}),
        **_port("G", {0: ["wr"], 1: ["rd"], 2: ["ale"], 3: ["tosc2"], 4: ["tosc1"]}, 5)}
_M2560 = {**_port("A", _XA),
          **_port("B", {0: ["ss"], 1: ["sck"], 2: ["mosi"], 3: ["miso"], 4: ["oc2a"],
                        5: ["oc1a"], 6: ["oc1b"], 7: ["oc0a", "oc1c"]}),
          **_port("C", _XC),
          **_port("D", {0: ["scl", "int0"], 1: ["sda", "int1"], 2: ["rxd1", "int2"],
                        3: ["txd1", "int3"], 4: ["icp1"], 5: ["xck1"], 6: ["t1"], 7: ["t0"]}),
          **_port("E", {0: ["rxd0"], 1: ["txd0"], 2: ["ain0", "xck0"], 3: ["oc3a", "ain1"],
                        4: ["oc3b", "int4"], 5: ["oc3c", "int5"], 6: ["t3", "int6"],
                        7: ["icp3", "clko", "int7"]}),
          **_port("F", {0: ["adc0"], 1: ["adc1"], 2: ["adc2"], 3: ["adc3"],
                        4: ["adc4", "tck"], 5: ["adc5", "tms"], 6: ["adc6", "tdo"],
                        7: ["adc7", "tdi"]}),
          **_port("G", {0: ["wr"], 1: ["rd"], 2: ["ale"], 3: ["tosc2"], 4: ["tosc1"],
                        5: ["oc0b"]}, 6),
          **_port("H", {0: ["rxd2"], 1: ["txd2"], 2: ["xck2"], 3: ["oc4a"], 4: ["oc4b"],
                        5: ["oc4c"], 6: ["oc2b"], 7: ["t4"]}),
          **_port("J", {0: ["rxd3"], 1: ["txd3"], 2: ["xck3"]}),
          **_port("K", {i: [f"adc{8 + i}"] for i in range(8)}),
          **_port("L", {0: ["icp4"], 1: ["icp5"], 2: ["t5"], 3: ["oc5a"], 4: ["oc5b"],
                        5: ["oc5c"]})}
PIN_TABLE = {"m8": _M8, "mx8": _MX8, "m16": _M16, "m1284": _M1284, "m64": _M64,
             "m2560": _M2560}

# pin change interrupts: {pin: PCINT number}; PCMSK(n // 8), bit n % 8, vector PCINT(n // 8)
PCINT = {
    "mx8": {**{f"PB{i}": i for i in range(8)}, **{f"PC{i}": 8 + i for i in range(7)},
            **{f"PD{i}": 16 + i for i in range(8)}},
    "m1284": {f"P{p}{i}": 8 * k + i for k, p in enumerate("ABCD") for i in range(8)},
    "m2560": {**{f"PB{i}": i for i in range(8)}, "PE0": 8,
              **{f"PJ{i}": 9 + i for i in range(7)}, **{f"PK{i}": 16 + i for i in range(8)}},
}

# timers: {number: (bits, compare channels)}: '' none, '1' one (OCn), 'ab' / 'abc' (OCnA ..)
TIMER_DEF = {
    "m8": {0: (8, ""), 1: (16, "ab"), 2: (8, "1")},
    "mx8": {0: (8, "ab"), 1: (16, "ab"), 2: (8, "ab")},
    "m16": {0: (8, "1"), 1: (16, "ab"), 2: (8, "1")},
    "m1284": {0: (8, "ab"), 1: (16, "ab"), 2: (8, "ab"), 3: (16, "ab")},
    "m64": {0: (8, "1"), 1: (16, "abc"), 2: (8, "1"), 3: (16, "abc")},
    "m2560": {0: (8, "ab"), 1: (16, "abc"), 2: (8, "ab"), 3: (16, "abc"), 4: (16, "abc"),
              5: (16, "abc")},
}
ASYNC_TIMER = {"m64": 0}                        # the timer with TOSC (else Timer2)
ISP_NOTE = {"m64": "ISP uses PE0 (PDI) / PE1 (PDO) and PB1 (SCK), not MOSI / MISO"}
POWER_KIND = {"VCC": "vcc", "GND": "gnd", "AVCC": "avcc", "AREF": "aref", "RESET": "reset",
              "XTAL1": "clock", "XTAL2": "clock", "PEN": "reset"}
LEGEND = (("gnd", "GND"), ("vcc", "VCC"), ("avcc", "AVCC"), ("aref", "AREF"),
          ("reset", "Reset"), ("unused", "Unused"), ("gpio", "GPIO"),
          ("analog", "Analog (ADC, comparator)"), ("uart", "USART"), ("i2c", "TWI (I2C)"),
          ("spi", "SPI"), ("timer", "Timer"), ("int", "External interrupt"),
          ("clock", "Clock (crystal)"), ("jtag", "JTAG"), ("xmem", "External memory"))
LEGEND_USB = LEGEND


def timer_numbers(x):
    ins = insts(x)
    return [n for n in TIMER_DEF[family(x)] if f"TC{n}" in ins]


# parts the chip has that the avr-libc header and start-up code of the device do not know
# (iom644a.h is iom644.h, its vector table has 28 entries: no USART1); the code defines
# their registers itself and uses no interrupt of them
NO_HEADER = {"atmega644a": {"USART1": {"UCSR1A": 0xC8, "UCSR1B": 0xC9, "UCSR1C": 0xCA,
                                       "UBRR1L": 0xCC, "UBRR1H": 0xCD, "UDR1": 0xCE}}}


def no_header(x, inst):
    """{register: data address} the code defines itself, {} when the header has them."""
    return NO_HEADER.get(device_of(x), {}).get(inst, {})


def usart_numbers(x):
    ins = insts(x)
    if "USART" in ins:
        return [0]
    return [n for n in range(4) if f"USART{n}" in ins]


def usart_sfx(x, u):
    """'' (USART of the ATmega8 / 16 / 32: UCSRA, UDR) or the number (UCSR0A, UDR0)."""
    return "" if "USART" in insts(x) else str(int(u[-1]))


def usart_text(x, u):
    return "USART" if "USART" in insts(x) else u.upper()


def usart_rx_irq(x, u):
    """The USART's receive interrupt is in the device's vector table."""
    return not no_header(x, u.upper())


def has_mspim(x, u):
    """The USART has the SPI master mode (UMSELn of two bits)."""
    x_ = usart_sfx(x, u)
    return _dev(x)["regs"].get(f"UCSR{x_}C", {}).get(f"UMSEL{x_}", 0) == 0xC0


def has_xmem(x):
    return has_reg(x, "XMCRA")


def xmem_start(x):
    """The first address of the external memory (after the internal SRAM)."""
    return 0x2200 if family(x) == "m2560" else 0x1100


def has_jtag(x):
    return family(x) in ("m16", "m1284", "m64", "m2560")


def async_timer(x):
    return ASYNC_TIMER.get(family(x), 2)


def _wanted(x, fid):
    """The device has the part of the function."""
    per = FUNCS[fid][3]
    if per and per.startswith("usart"):
        return int(per[-1]) in usart_numbers(x) and (
            not fid.startswith("xck") or has_mspim(x, per))
    if per == "xmem":
        return has_xmem(x)
    if per and per.startswith("timer"):
        return int(per[-1]) in timer_numbers(x)
    if per == "jtag":
        return has_jtag(x)
    if fid == "clko":
        return has_fuse(x, "CKOUT")
    if per == "tosc":
        return async_timer(x) in timer_numbers(x)
    return True


def pin_funcs(target):
    """{pin: [functions besides Unused / GPIO]} of the target's pins."""
    tab = PIN_TABLE[family(target)]
    pk = package(target)
    return {p: [f for f in fs if _wanted(target, f)] for p, fs in tab.items() if p in pk}


def target_pins(target):
    return list(pin_funcs(target))


def io_pins(target):
    return [p for p in target_pins(target) if re.match(r"^P[A-L][0-7]$", p)]


def ports(target):
    return sorted({p[1] for p in io_pins(target)})


def reset_pin(cfg_or_target):
    """The port pin of the reset (PC6 of the 28 / 32 pin parts), else None."""
    return "PC6" if family(cfg_or_target) in ("m8", "mx8") else None


def xtal_pins(cfg_or_target):
    return ("PB6", "PB7") if family(cfg_or_target) in ("m8", "mx8") else None


def func_pin(cfg, fid):
    """The pin that has the function in the table (None if the target has none)."""
    for p, fs in pin_funcs(_tg(cfg)).items():
        if fid in fs:
            return p
    return None


def pin_functions(target, pin):
    """The functions of the pin's menu."""
    fs = pin_funcs(target)[pin]
    if pin.startswith("ADC"):
        return ["unused"] + fs
    if pin == reset_pin(target):
        return ["reset", "gpio_in", "gpio_out", "unused"] + [f for f in fs if f != "reset"]
    return ["unused", "gpio_in", "gpio_out"] + fs


def pin_alt(target, pin):
    parts = [FUNCS[f][1] for f in pin_funcs(target)[pin] if f != "reset"]
    pc = PCINT.get(family(target), {}).get(pin)
    if pc is not None:
        parts.append(f"PCINT{pc}")
    if pin in (xtal_pins(target) or ()):
        parts.append("XTAL1" if pin.endswith("6") else "XTAL2")
    return ", ".join(parts) or "GPIO only"


def pin_notes(target):
    notes = {}
    rp = reset_pin(target)
    if rp:
        notes[rp] = ("RESET; as a GPIO it needs the fuse RSTDISBL, then ISP programming stops "
                     "working (only high-voltage programming can undo it)")
    for p in ("ADC6", "ADC7"):
        notes[p] = "an analog input only (no port pin)"
    if family(target) == "m64":
        notes["PE0"] = "PDI: also the ISP data input (MOSI of the programmer)"
        notes["PE1"] = "PDO: also the ISP data output (MISO of the programmer)"
    if has_jtag(target):
        for f in JTAG_FUNCS:
            p = func_pin(target, f)
            if p:
                notes[p] = ("a JTAG pin while the fuse JTAGEN is programmed; system_init() "
                            "turns JTAG off (JTD) when a JTAG pin has another function")
    return notes


def board_notes(target):
    return pin_notes(target)


def func_text(cfg, fid, short=False):
    t = FUNCS[fid][1 if short else 0]
    per = FUNCS[fid][3]
    if per and per.startswith("usart") and "USART" in insts(cfg):
        t = t.replace("USART0", "USART")
    return t


def default_name(target, pin):
    return pin


FUNC_NAME = {"reset": "RESET", "clko": "CLKO", "sck": "SPI_SCK", "mosi": "SPI_MOSI",
             "miso": "SPI_MISO", "ss": "SPI_SS", "sda": "TWI_SDA", "scl": "TWI_SCL",
             "ain0": "AIN0", "ain1": "AIN1", "tosc1": "TOSC1", "tosc2": "TOSC2"}


def pin_name(cfg, pin):
    """The pin's name in board.h: the user's, else the pin (PB3) or the function."""
    lab = cfg["pins"][pin]["label"].strip()
    if lab:
        return lab
    f = cfg["pins"][pin]["func"]
    if f.startswith(("rxd", "txd", "xck")):
        return f"{usart_text(cfg, FUNCS[f][3])}_{f[:3].upper()}"
    if f.startswith(("oc", "icp")) or re.match(r"^t\d$", f):
        return f.upper()
    return FUNC_NAME.get(f, pin)


def box_text(cfg, pin):
    pc = cfg["pins"][pin]
    f = pc["func"]
    if f == "gpio_in":
        t = "Input" + (", pull-up" if pc["pull"] else "") + (", PCINT" if pc["pcint"] else "")
    elif f == "gpio_out":
        t = "Output" + (", high" if pc["level"] else "")
    elif f.startswith("int"):
        t = f"{FUNCS[f][1]}, {dict(SENSES)[pc['sense']].lower()}"
    else:
        t = func_text(cfg, f, True)
    lab = pc["label"].strip()
    return f"{lab}: {t}" if lab and f != "unused" else t


# ── fuses and clock ──────────────────────────────────────────────────────────
def fuse_regs(x):
    """[(register, offset, factory value, [(field, mask, caption, values)])]."""
    return md.FUSE_SETS[_dev(x)["fuses"]]


def _field(x, name):
    for reg, _, _, fields in fuse_regs(x):
        for f, mask, cap, vals in fields:
            if f == name:
                return reg, mask, cap, vals
    return None


def has_fuse(x, name):
    return _field(x, name) is not None


def fuse_get(cfg, name):
    reg, mask, _, _ = _field(cfg, name)
    sh = (mask & -mask).bit_length() - 1
    return (cfg["fuses"][reg] & mask) >> sh


def fuse_set(cfg, name, v):
    reg, mask, _, _ = _field(cfg, name)
    sh = (mask & -mask).bit_length() - 1
    cfg["fuses"][reg] = (cfg["fuses"][reg] & ~mask & 0xFF) | ((int(v) << sh) & mask)


def programmed(cfg, name):
    """A one-bit fuse is programmed (0)."""
    return has_fuse(cfg, name) and fuse_get(cfg, name) == 0


def set_programmed(cfg, name, on):
    if has_fuse(cfg, name):
        fuse_set(cfg, name, 0 if on else 1)


def fuse_values(x, name):
    f = _field(x, name)
    return f[3] or [] if f else []


def default_fuses(target):
    f = {reg: iv for reg, _, iv, _ in fuse_regs(target)}
    cfg = {"target": target, "fuses": f}
    if has_fuse(cfg, "M103C"):
        set_programmed(cfg, "M103C", False)     # the factory sets the ATmega103 mode
    return f


def fuse_bytes(cfg):
    """(LOW, HIGH, EXTENDED); 0xFF for a byte the device does not have."""
    f = cfg["fuses"]
    return f.get("LOW", 0xFF), f.get("HIGH", 0xFF), f.get("EXTENDED", 0xFF)


def _sut_caption(cfg):
    v = fuse_get(cfg, "SUT_CKSEL")
    for val, cap in fuse_values(cfg, "SUT_CKSEL"):
        if val == v:
            return cap
    return ""


def clock_options(x):
    """[(source, text)]: the clock sources of SUT_CKSEL (caption up to ';')."""
    out = []
    for _, cap in fuse_values(x, "SUT_CKSEL"):
        p = cap.split(";")[0].strip()
        if p not in [o for o, _ in out]:
            out.append((p, _clock_text(p)))
    return out


def _mhz(lo, hi):
    f = lambda v: f"{v / 1e6:g}"                    # noqa: E731
    return f"{f(lo)} - {f(hi)} MHz" if lo >= 100_000 else f"up to {f(hi)} MHz"


def _clock_text(prefix):
    k, hz, rng = _classify(prefix)
    if k == "rc":
        return f"Internal RC {fmt_hz(hz)}"
    if k == "ext":
        return "External clock (XTAL1)"
    if k == "extrc":
        return f"External RC {_mhz(*rng)}"
    if k == "lfxtal":
        return "32.768 kHz crystal"
    if "full" in prefix.lower():
        return "Crystal, full swing"
    return f"Crystal {_mhz(*rng)}"


def _classify(prefix):
    """(kind, frequency, (low, high)) of a clock source caption: kind 'rc' (internal RC),
    'ext' (external clock), 'extrc', 'lfxtal' (32.768 kHz) or 'xtal'."""
    p = prefix.lower()
    if "ext. clock" in p:
        return "ext", None, (0, 20_000_000)
    if "128" in p and "rc" in p:
        return "rc", 128_000, (128_000, 128_000)
    if "int. rc" in p:
        m = re.search(r"([\d.]+)\s*mhz", p)
        hz = int(float(m.group(1)) * 1e6) if m else 8_000_000
        return "rc", hz, (hz, hz)
    m = re.search(r"(\d[\d.]*)?\s*(?:mhz)?\s*-\s*(\d[\d.]*)?\s*mhz", p)
    rng = (int(float(m.group(1)) * 1e6) if m.group(1) else 100_000,
           int(float(m.group(2)) * 1e6) if m.group(2) else 20_000_000) if m else None
    if "ext. rc" in p:
        return "extrc", None, rng or (100_000, 12_000_000)
    if "low-freq. crystal" in p or "low frequency crystal" in p:
        return "lfxtal", 32_768, (32_768, 32_768)
    if rng is None:
        rng = ((400_000, 900_000) if "low freq" in p else (900_000, 3_000_000)
               if "medium" in p else (3_000_000, 16_000_000) if "high freq" in p else
               (400_000, 20_000_000))
    return "xtal", None, rng


def clock_source(cfg):
    return _sut_caption(cfg).split(";")[0].strip()


def clock_kind(cfg):
    return _classify(clock_source(cfg))


def sut_options(cfg, source=None):
    """[(SUT_CKSEL value, start-up text)] of a clock source."""
    source = source or clock_source(cfg)
    out = []
    for val, cap in fuse_values(cfg, "SUT_CKSEL"):
        if cap.split(";")[0].strip() == source:
            t = cap.split(";", 1)[1].strip() if ";" in cap else cap
            t = re.sub(r"^Start-up time( PWRDWN/RESET)?:\s*", "", t)
            out.append((val, t))
    return out


def set_clock_source(cfg, source):
    """Another clock source: its slowest start-up (safe for every supply); the crystal
    pins follow. Returns the pins that changed."""
    opts = sut_options(cfg, source)
    if opts:
        best = [v for v, t in opts if "default" in t.lower()] or [opts[-1][0]]
        fuse_set(cfg, "SUT_CKSEL", best[0])
    return set_clock(cfg)


def has_clkpr(x):
    return has_reg(x, "CLKPR")


def oscillator_hz(cfg):
    k, hz, _ = clock_kind(cfg)
    return hz if k in ("rc", "lfxtal") else int(cfg["system"]["xtal_hz"])


def clock_div(cfg):
    if has_clkpr(cfg) and cfg["system"]["clkpr"] != "fuse":
        return int(cfg["system"]["clkpr"])
    return 8 if programmed(cfg, "CKDIV8") else 1


def clock_hz(cfg):
    """The system clock of the fuses and the prescaler."""
    return max(1, oscillator_hz(cfg) // clock_div(cfg))


def set_clock(cfg):
    """XTAL1 / XTAL2 at PB6 / PB7 (ATmega8, 48, 168) as the clock source needs them.
    Returns the pins that changed."""
    xp = xtal_pins(cfg)
    if not xp:
        return set()
    k = clock_kind(cfg)[0]
    need = {xp[0]: "xtal1", xp[1]: "xtal2"} if k in ("xtal", "lfxtal") else \
        {xp[0]: "xtal1"} if k in ("ext", "extrc") else {}
    changed = set()
    t = f"timer{async_timer(cfg)}"
    for p in xp:
        cur = cfg["pins"][p]["func"]
        if p in need and cur != need[p]:
            if cur in ("tosc1", "tosc2") and t in cfg:
                cfg[t]["async"] = False
            cfg["pins"][p]["func"] = need[p]
            changed.add(p)
        elif p not in need and cur in CLOCK_FUNCS:
            cfg["pins"][p]["func"] = "unused"
            changed.add(p)
    return changed


def fit_clock(cfg, hz):
    """Fuses (and CLKPR) for a system clock: an internal RC oscillator that gives it, else
    a crystal of that frequency."""
    hz = int(hz)
    rcs = [(s, _classify(s)[1]) for s, _ in clock_options(cfg) if _classify(s)[0] == "rc"]
    for s, f0 in sorted(rcs, key=lambda x: -x[1]):
        for div in ((1, 8) if not has_clkpr(cfg) else (1, 2, 4, 8, 16, 32, 64, 128, 256)):
            if f0 // div == hz and f0 % div == 0:
                set_clock_source(cfg, s)
                if has_clkpr(cfg):
                    cfg["system"]["clkpr"] = div
                else:
                    set_programmed(cfg, "CKDIV8", div == 8)
                return set_clock(cfg)
    xt = [(s, _classify(s)[2]) for s, _ in clock_options(cfg)
          if _classify(s)[0] == "xtal" and "full" not in s.lower()]
    inr = [s for s, (lo, hi) in xt if lo <= hz <= hi]
    best = inr[-1] if inr else min(xt, key=lambda x: min(abs(x[1][0] - hz),
                                                          abs(x[1][1] - hz)))[0] if xt else None
    cfg["system"]["xtal_hz"] = hz
    if has_fuse(cfg, "CKOPT"):
        set_programmed(cfg, "CKOPT", hz > 8_000_000)
    set_programmed(cfg, "CKDIV8", False)
    if has_clkpr(cfg):
        cfg["system"]["clkpr"] = "fuse"
    return set_clock_source(cfg, best) if best else set()


def bod_options(cfg):
    out = []
    for v, cap in fuse_values(cfg, "BODLEVEL"):
        m = re.search(r"([\d.]+)\s*V", cap)
        out.append((v, f"{m.group(1)} V" if m else "Off"))
    return out


def boot_options(cfg):
    out = []
    for v, cap in fuse_values(cfg, "BOOTSZ"):
        m = re.search(r"size=(\d+) words.*\$([0-9A-Fa-f]+)", cap)
        out.append((v, f"{m.group(1)} words, 0x{m.group(2)}" if m else cap))
    return out


# ── settings ─────────────────────────────────────────────────────────────────
SENSES = (("low", "Low level"), ("change", "Any change"), ("falling", "Falling edge"),
          ("rising", "Rising edge"))
ISC = {"low": 0, "change": 1, "falling": 2, "rising": 3}
BAUDS = (1200, 2400, 4800, 9600, 14400, 19200, 28800, 38400, 57600, 76800, 115200, 230400,
         250000, 500000, 1000000)
SPI_DIVS = (2, 4, 8, 16, 32, 64, 128)
SPI_BITS = {2: (0, 1), 4: (0, 0), 8: (1, 1), 16: (1, 0), 32: (2, 1), 64: (2, 0), 128: (3, 0)}
TWI_PRESC = (1, 4, 16, 64)
WDT_PERIODS = (("15MS", "15 ms"), ("30MS", "30 ms"), ("60MS", "60 ms"), ("120MS", "120 ms"),
               ("250MS", "250 ms"), ("500MS", "500 ms"), ("1S", "1 s"), ("2S", "2 s"),
               ("4S", "4 s"), ("8S", "8 s"))
CLKPR_DIVS = (1, 2, 4, 8, 16, 32, 64, 128, 256)
UNUSED_MODES = (("keep", "Left as they are (inputs)"), ("pullup", "Inputs with pull-up"))
SYNC_PRESC = (1, 8, 64, 256, 1024)
ASYNC_PRESC = (1, 8, 32, 64, 128, 256, 1024)
ADC_DIVS = (2, 4, 8, 16, 32, 64, 128)
AC_IRQ = (("none", "No interrupt"), ("toggle", "Output toggle"), ("falling", "Falling edge"),
          ("rising", "Rising edge"))
TIMER_MODES = (("off", "Off"), ("normal", "Normal (overflow)"),
               ("ctc", "CTC (period: compare A / OCRn)"), ("fastpwm", "Fast PWM"),
               ("pcpwm", "Phase correct PWM"))
COMPARE_OUT = (("toggle", "Toggle on compare match"), ("clear", "Clear on compare match"),
               ("set", "Set on compare match"))
COM = {"toggle": 1, "clear": 2, "set": 3}
USART_MODES = (("async", "Asynchronous (UART)"), ("mspim", "SPI master (MSPIM)"))
MSPIM_SCK = (100_000, 250_000, 500_000, 1_000_000, 2_000_000, 4_000_000, 8_000_000)
# sleep modes: (key, SM2..0, text)
SLEEP_MODES = (("idle", 0, "Idle"), ("adc", 1, "ADC noise reduction"),
               ("pwr_down", 2, "Power-down"), ("pwr_save", 3, "Power-save"),
               ("standby", 6, "Standby"), ("ext_standby", 7, "Extended standby"))
# ADC: the trigger of the conversions (key, ADTS, text, flag of the source)
ADC_TRIGGERS = (("single", None, "Single conversions (adc_read)", None),
                ("free", 0, "Free running", None),
                ("ac", 1, "Analog comparator", "ACI"),
                ("int0", 2, "External interrupt INT0", "INTF0"),
                ("t0comp", 3, "Timer0 compare (A)", "OCF0"),
                ("t0ovf", 4, "Timer0 overflow", "TOV0"),
                ("t1compb", 5, "Timer1 compare B", "OCF1B"),
                ("t1ovf", 6, "Timer1 overflow", "TOV1"),
                ("t1capt", 7, "Timer1 input capture", "ICF1"))
# the bandgap reference at the ADC multiplexer: (MUX, mV); the temperature sensor at 8
ADC_BANDGAP = {"m8": (14, 1300), "mx8": (14, 1100), "m16": (30, 1220), "m64": (30, 1220),
               "m1284": (30, 1100), "m2560": (30, 1100)}
# the temperature sensor (ATmega48A / 88A / 168A / 328 with P / PA; typical values of the
# datasheet: 314 mV at 25 degrees C, about 1 mV per degree C)
ADC_TEMP_CH = 8
ADC_TEMP_MV_25C = 314
# external memory: wait states (SRWn1:SRWn0) and the high address bits (XMM)
XMEM_WAITS = ((0, "None"), (1, "1 cycle (read / write strobe)"),
              (2, "2 cycles (read / write strobe)"),
              (3, "2 cycles and 1 before the new address"))


def sleep_modes(x):
    """[(key, text)] of the device's sleep modes."""
    return [(k, t) for k, v, t in SLEEP_MODES if k != "ext_standby" or family(x) != "m8"]


def prr_regs(x):
    return [r for r in ("PRR", "PRR0", "PRR1") if has_reg(x, r)]


def adc_triggers(cfg):
    """[(key, text)]: auto trigger (ADATE / ADTS) or only free running (ADFR)."""
    if has_bit(cfg, "ADATE"):
        return [(k, t) for k, _, t, _ in ADC_TRIGGERS]
    return [(k, t) for k, _, t, _ in ADC_TRIGGERS[:2]]


def has_temp(x):
    return device_of(x) in ("atmega48a", "atmega48p", "atmega48pa", "atmega168a",
                            "atmega168p", "atmega168pa")


def adc_bandgap(x):
    return ADC_BANDGAP[family(x)]


def adc_ref_1v1(cfg):
    """The REFS value of the internal 1.1 V reference (the temperature sensor's)."""
    for v, t in adc_refs(cfg):
        if t == "Internal 1.1 V":
            return v
    return None


def adc_ref_avcc(cfg):
    for v, t in adc_refs(cfg):
        if t == "AVCC":
            return v
    return None


def xmem_high_bits(cfg):
    """The number of high address bits at port C (XMM 0: 8 .. XMM 7: none)."""
    xmm = int(cfg["xmem"]["xmm"])
    return 0 if xmm == 7 else 8 - xmm


def xmem_end(cfg):
    """The last address of the external memory the address pins reach."""
    size = 1 << (8 + xmem_high_bits(cfg))
    start = xmem_start(cfg)
    if size >= 0x10000:
        return 0xFFFF
    return size - 1 if size - 1 > start else start + size - 1


def xmem_fids(cfg):
    """The functions the external memory needs with its settings."""
    return [f"ad{i}" for i in range(8)] + ["wr", "rd", "ale"] + \
        [f"a{8 + i}" for i in range(xmem_high_bits(cfg))]


def wdt_periods(x):
    return [p for p in WDT_PERIODS if p[0] not in ("4S", "8S") or
            family(x) in ("mx8", "m1284", "m2560")]


def _timer_defaults():
    return {"mode": "off", "presc": 64, "top": 249, "top_a": False, "async": False,
            "ovf_irq": False,
            "capt": False, "capt_edge": "rising", "capt_noise": False,
            **{ch: {"out": "toggle", "inv": False, "duty": 50, "ocr": 0, "irq": False}
               for ch in "abc"}}


def _usart_defaults():
    return {"mode": "async", "baud": 9600, "bits": 8, "parity": "none", "stop": 1,
            "rx_irq": True, "rx_buf": 64, "stdio": False, "rx_pull": False,
            "spi_mode": 0, "order": "msb", "sck_hz": 1_000_000}


def _pin_defaults():
    return {"func": "unused", "label": "", "pull": False, "level": 0, "sense": "falling",
            "pcint": False}


def default_config(target="atmega1284p.dip40"):
    cfg = {"version": 1, "target": target, "project_device": "",
           "system": {"xtal_hz": 16_000_000, "clkpr": "fuse", "wdt": "off",
                      "wdt_period": "1S", "unused": "keep", "sei": True, "main": True,
                      "vcc_mv": 5000, "f_cpu": None, "sleep": "idle", "sleep_bod": False,
                      "prr": False},
           "fuses": default_fuses(target),
           "pins": {p: _pin_defaults() for p in target_pins(target)},
           "spi": {"mode": 0, "order": "msb", "div": 16},
           "twi": {"freq": 100_000, "pullup": False, "timeout": True},
           "adc": {"ref": 1, "aref_mv": 5000, "div": "auto", "trigger": "single",
                   "auto_ch": 0, "temp": False, "vcc": False},
           "ac": {"on": False, "pos": "ain0", "neg": "ain1", "irq": "none"},
           "xmem": {"on": False, "wait": 0, "xmm": 0, "keeper": False, "heap": False}}
    for n in range(4):
        cfg[f"usart{n}"] = _usart_defaults()
    for n in range(6):
        cfg[f"timer{n}"] = _timer_defaults()
    rp = reset_pin(target)
    if rp:
        cfg["pins"][rp]["func"] = "reset"
    set_clock(cfg)
    cfg["system"]["f_cpu"] = clock_hz(cfg)
    cfg["ssd1306"] = ssd.defaults()
    cfg["nrf24"] = nrf.defaults()
    return cfg


def _merge(base, over):
    for k, v in over.items():
        if k in base and isinstance(base[k], dict) and isinstance(v, dict):
            _merge(base[k], v)
        elif k in base:
            base[k] = v


def load_config(path, target="atmega1284p.dip40"):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return default_config(target)
    t = data.get("target", target)
    if not isinstance(t, str) or t not in dict(targets_for(t.split(".")[0])):
        return default_config(target)
    cfg = default_config(t)
    pins = data.pop("pins", {})
    fuses = data.pop("fuses", {})
    _merge(cfg, data)
    for p, v in pins.items():
        if p in cfg["pins"] and isinstance(v, dict):
            _merge(cfg["pins"][p], v)
    for r, v in fuses.items():
        if r in cfg["fuses"] and isinstance(v, int):
            cfg["fuses"][r] = v & 0xFF
    for p, pc in cfg["pins"].items():
        if pc["func"] not in pin_functions(t, p) and not (pc["func"] in CLOCK_FUNCS):
            pc["func"] = "unused"
    set_clock(cfg)
    cfg["system"]["f_cpu"] = clock_hz(cfg)
    return cfg


def save_config(path, cfg):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=1)


def retarget(cfg, target):
    """The settings for another package of the device (pins of both keep their
    function), or a fresh start for another device."""
    new = default_config(target)
    if device_of(target) != device_of(cfg["target"]):
        return new
    for k, v in cfg.items():
        if k not in ("target", "pins"):
            new[k] = json.loads(json.dumps(v))
    for p, pc in cfg["pins"].items():
        if p in new["pins"] and pc["func"] in pin_functions(target, p) + list(CLOCK_FUNCS):
            new["pins"][p] = dict(pc)
    set_clock(new)
    return new


# ── pins of the parts ────────────────────────────────────────────────────────
MODULES = ("xmem", "gpio", "usart0", "usart1", "usart2", "usart3", "spi", "twi", "timer",
           "adc", "ac")


def func_pins(cfg, fid):
    return [p for p, pc in cfg["pins"].items() if pc["func"] == fid]


def funcs_of(cfg, per):
    """{function: pin} of a part."""
    return {pc["func"]: p for p, pc in cfg["pins"].items() if FUNCS[pc["func"]][3] == per}


def pins_of(cfg, per):
    return [p for p, pc in cfg["pins"].items() if FUNCS[pc["func"]][3] == per]


def has(cfg, per):
    """The device has the part (page)."""
    if re.match(r"^usart\d$", per):
        return int(per[-1]) in usart_numbers(cfg)
    if re.match(r"^timer\d$", per):
        return int(per[-1]) in timer_numbers(cfg)
    if per == "xmem":
        return has_xmem(cfg)
    return True


def used(cfg, per):
    if per in ("system", "gpio", "fuses"):
        return True
    if not has(cfg, per):
        return False
    if per == "timer":
        return any(used(cfg, f"timer{n}") for n in timer_numbers(cfg))
    if per.startswith("usart"):
        n = per[-1]
        return bool({f"rxd{n}", f"txd{n}"} & set(funcs_of(cfg, per)))
    if per == "spi":
        return bool({"sck", "mosi", "miso"} & set(funcs_of(cfg, per)))
    if per in ("twi", "jtag", "exint"):
        return bool(pins_of(cfg, per))
    if per.startswith("timer"):
        return cfg[per]["mode"] != "off"
    if per == "adc":
        return bool(pins_of(cfg, "adc")) or bool(cfg["adc"]["temp"] and has_temp(cfg)) or \
            bool(cfg["adc"]["vcc"])
    if per == "xmem":
        return bool(cfg["xmem"]["on"])
    if per == "ac":
        return bool(cfg["ac"]["on"])
    if per == "ssd1306":
        return ssd.used(cfg)
    if per == "nrf24":
        return nrf.used(cfg)
    return False


def modules(cfg, lang="c"):
    out = ["xmem"] if used(cfg, "xmem") else []
    out += ["gpio"] + [f"usart{n}" for n in usart_numbers(cfg) if used(cfg, f"usart{n}")]
    out += [m for m in ("spi", "twi") if used(cfg, m)]
    if used(cfg, "timer"):
        out.append("timer")
    out += [m for m in ("adc", "ac") if used(cfg, m)]
    return out


def _jtag_take(cfg, on):
    """JTAG takes its four pins (fuse JTAGEN programmed) or gives them up."""
    changed = set()
    for f in JTAG_FUNCS:
        p = func_pin(cfg, f)
        if p is None:
            continue
        cur = cfg["pins"][p]["func"]
        if on and cur != f:
            cfg["pins"][p]["func"] = f
            changed.add(p)
        elif not on and cur == f:
            cfg["pins"][p]["func"] = "unused"
            changed.add(p)
    if on:
        set_programmed(cfg, "JTAGEN", True)
    return changed


def assign(cfg, pin, fid):
    """Give a pin a function; the fuses and the parts that go with it follow (reset pin,
    CKOUT, JTAG, the 32.768 kHz crystal). Returns the set of pins that changed."""
    tg = cfg["target"]
    pc = cfg["pins"][pin]
    if fid not in pin_functions(tg, pin):
        return set()
    old = pc["func"]
    changed = {pin} if old != fid else set()
    pc["func"] = fid
    if pin == reset_pin(tg):
        set_programmed(cfg, "RSTDISBL", fid != "reset")
    if old == "clko" or fid == "clko":
        set_programmed(cfg, "CKOUT", fid == "clko")
    if old in JTAG_FUNCS and fid not in JTAG_FUNCS:
        changed |= _jtag_take(cfg, False)
    elif fid in JTAG_FUNCS:
        changed |= _jtag_take(cfg, True)
    t = f"timer{async_timer(cfg)}"
    if fid in ("tosc1", "tosc2") and old not in ("tosc1", "tosc2"):
        cfg[t]["async"] = True
        other = func_pin(cfg, "tosc2" if fid == "tosc1" else "tosc1")
        if other and cfg["pins"][other]["func"] not in ("tosc1", "tosc2"):
            cfg["pins"][other]["func"] = "tosc2" if fid == "tosc1" else "tosc1"
            changed.add(other)
    elif old in ("tosc1", "tosc2") and fid not in ("tosc1", "tosc2"):
        cfg[t]["async"] = False
        for f in ("tosc1", "tosc2"):
            for p in func_pins(cfg, f):
                cfg["pins"][p]["func"] = "unused"
                changed.add(p)
    m = re.match(r"^oc(\d)([abc]?)$", fid)
    if m and cfg[f"timer{m.group(1)}"]["mode"] == "off":
        cfg[f"timer{m.group(1)}"]["mode"] = "fastpwm" if TIMER_DEF[family(cfg)][
            int(m.group(1))][1] else "normal"
    m = re.match(r"^t(\d)$", fid)
    if m and cfg[f"timer{m.group(1)}"]["presc"] not in ("fall", "rise"):
        cfg[f"timer{m.group(1)}"]["presc"] = "rise"
    m = re.match(r"^t(\d)$", old)
    if m and fid != old and cfg[f"timer{m.group(1)}"]["presc"] in ("fall", "rise"):
        cfg[f"timer{m.group(1)}"]["presc"] = 64
    m = re.match(r"^icp(\d)$", fid)
    if m:
        cfg[f"timer{m.group(1)}"]["capt"] = True
    m = re.match(r"^icp(\d)$", old)
    if m and fid != old:
        cfg[f"timer{m.group(1)}"]["capt"] = False
    if fid in ("ain0", "ain1"):
        cfg["ac"]["on"] = True
        cfg["ac"]["pos" if fid == "ain0" else "neg"] = fid
    return changed


DEFAULT_PINS = {"spi": ("sck", "mosi", "miso"), "twi": ("sda", "scl")}


def claim(cfg, fid):
    """Give the function's pin the function when it is free: (changed, busy)."""
    p = func_pin(cfg, fid)
    if p is None:
        return set(), [FUNCS[fid][1] + " (no pin)"]
    cur = cfg["pins"][p]["func"]
    if cur == fid:
        return set(), []
    if cur in ("unused",):
        return assign(cfg, p, fid), []
    return set(), [f"{p} ({func_text(cfg, cur, True)})"]


def release(cfg, fid):
    out = set()
    for p in func_pins(cfg, fid):
        out |= assign(cfg, p, "unused")
    return out


def switch(cfg, per, on):
    """Turn a part on (takes its pins when they are free) or off (frees them). Returns
    (changed pins, ['pin (function)' that were busy])."""
    changed, busy = set(), []
    if per.startswith("timer"):
        cfg[per]["mode"] = ("ctc" if TIMER_DEF[family(cfg)][int(per[-1])][1] else
                            "normal") if on else "off"
        if not on:
            for p in pins_of(cfg, per):
                changed |= assign(cfg, p, "unused")
            if cfg[per]["async"]:
                changed |= release(cfg, "tosc1")
        return changed, busy
    if per == "ac":
        cfg["ac"]["on"] = on
        if on:
            for k in ("pos", "neg"):
                if cfg["ac"][k] in ("ain0", "ain1"):
                    ch, b = claim(cfg, cfg["ac"][k])
                    changed |= ch
                    busy += b
        else:
            changed |= release(cfg, "ain0") | release(cfg, "ain1")
        return changed, busy
    if per == "xmem":
        cfg["xmem"]["on"] = on
        return xmem_sync(cfg) if on else (release_xmem(cfg), [])
    if per.startswith("usart"):
        n = per[-1]
        fids = (f"rxd{n}", f"txd{n}") + ((f"xck{n}",) if cfg[per]["mode"] == "mspim" and
                                         has_mspim(cfg, per) else ())
    else:
        fids = DEFAULT_PINS.get(per, ())
    for fid in fids:
        if on:
            ch, b = claim(cfg, fid)
            changed |= ch
            busy += b
        else:
            changed |= release(cfg, fid)
    if per == "spi":
        if on:
            ss = func_pin(cfg, "ss")
            if ss and cfg["pins"][ss]["func"] == "unused":
                changed |= assign(cfg, ss, "ss")
        else:
            changed |= release(cfg, "ss")
    return changed, busy


def release_xmem(cfg):
    out = set()
    for p in pins_of(cfg, "xmem"):
        out |= assign(cfg, p, "unused")
    return out


def xmem_sync(cfg):
    """The external memory takes the pins its settings need (when free) and gives up the
    high address pins it no longer needs: (changed, busy)."""
    changed, busy = set(), []
    want = xmem_fids(cfg)
    for p in pins_of(cfg, "xmem"):
        if cfg["pins"][p]["func"] not in want:
            changed |= assign(cfg, p, "unused")
    for fid in want:
        ch, b = claim(cfg, fid)
        changed |= ch
        busy += b
    return changed, busy


# ── calculations ─────────────────────────────────────────────────────────────
def mspim_ubrr(f, hz):
    """(UBRR, real SCK) of the USART's SPI master mode, None if out of range."""
    if hz <= 0:
        return None
    ubrr = max(0, int(-(-f // (2 * hz))) - 1)     # SCK not above the wanted one
    if ubrr > 4095:
        return None
    return ubrr, f / (2 * (ubrr + 1))


def usart_baud(f, baud):
    """(UBRR, U2X, real baud, error %) with the smaller error, None if out of range."""
    best = None
    for u2x in (False, True):
        div = 8 if u2x else 16
        ubrr = int(round(f / (div * baud))) - 1
        if not 0 <= ubrr <= 4095:
            continue
        real = f / (div * (ubrr + 1))
        err = (real - baud) / baud * 100
        if best is None or abs(err) < abs(best[3]) - 0.01:
            best = (ubrr, u2x, real, err)
    return best


def twi_bitrate(f, freq):
    """(TWBR, prescaler, real SCL) or None."""
    for pre in TWI_PRESC:
        twbr = int(round((f / freq - 16) / (2 * pre)))
        if 0 <= twbr <= 255:
            return twbr, pre, f / (16 + 2 * twbr * pre)
    return None


def adc_div(cfg, f):
    d = cfg["adc"]["div"]
    if d != "auto":
        return int(d)
    for d in ADC_DIVS:
        if f / d <= 200_000:
            return d
    return 128


def adc_refs(cfg):
    """[(REFS value, text)] of the device."""
    out = []
    for v, cap in _dev(cfg)["vgs"].get("ADMUX.REFS", []):
        c = cap.lower()
        if "reserved" in c:
            continue
        if "aref" in c and "off" in c:
            out.append((v, "AREF pin"))
        elif "avcc" in c:
            out.append((v, "AVCC"))
        else:
            m = re.search(r"([\d.]+)\s*v", c)
            out.append((v, f"Internal {m.group(1)} V" if m else cap))
    return out or [(1, "AVCC")]


def adc_ref_mv(cfg):
    t = dict(adc_refs(cfg)).get(cfg["adc"]["ref"], "AVCC")
    if t == "AVCC":
        return int(cfg["system"]["vcc_mv"])
    if t == "AREF pin":
        return int(cfg["adc"]["aref_mv"])
    m = re.search(r"([\d.]+)", t)
    return int(float(m.group(1)) * 1000) if m else 5000


def adc_channels(cfg):
    """[(name, channel)] of the ADC inputs."""
    out = []
    for p in target_pins(cfg["target"]):
        f = cfg["pins"][p]["func"]
        if f.startswith("adc"):
            out.append((pin_name(cfg, p).upper() if cfg["pins"][p]["label"].strip() else
                        f.upper(), int(f[3:])))
    return out


def timer_def(cfg, n):
    """(bits, channels); (8, '') for a timer the device does not have (a hidden page)."""
    return TIMER_DEF[family(cfg)].get(n, (8, ""))


def timer_old(cfg, n):
    """An 8 bit timer with one control register TCCRn (ATmega8 / 16 / 32 / 64 / 128)."""
    return has_reg(cfg, f"TCCR{n}")


def timer_async(cfg, n):
    return n == async_timer(cfg)


def timer_presc(cfg, n):
    """The prescaler steps of the timer."""
    caps = " ".join(c for _, c in _dev(cfg)["vgs"].get(
        f"TCCR{n}B.CS{n}" if has_reg(cfg, f"TCCR{n}B") else f"TCCR{n}.CS{n}", []))
    return ASYNC_PRESC if "CLK/32" in caps else SYNC_PRESC


def timer_clocks(cfg, n):
    """[(value, text)] of the timer's clock."""
    out = [(p, f"clock / {p}") for p in timer_presc(cfg, n)]
    if func_pin(cfg, f"t{n}"):
        out += [("fall", f"T{n} pin, falling edge"), ("rise", f"T{n} pin, rising edge")]
    return out


def timer_cs(cfg, n):
    pr = cfg[f"timer{n}"]["presc"]
    if pr == "fall":
        return 6
    if pr == "rise":
        return 7
    steps = timer_presc(cfg, n)
    return steps.index(int(pr)) + 1 if int(pr) in steps else 3


def timer_modes(cfg, n):
    bits, ch = timer_def(cfg, n)
    if not ch:
        return [m for m in TIMER_MODES if m[0] in ("off", "normal")]
    return list(TIMER_MODES)


def timer_bits(cfg, n):
    return timer_def(cfg, n)[0]


def timer_chans(cfg, n):
    """[(key 'a'.., register suffix 'A' or '', function)] of the compare channels."""
    ch = timer_def(cfg, n)[1]
    if ch == "1":
        return [("a", "", f"oc{n}")]
    return [(c, c.upper(), f"oc{n}{c}") for c in ch]


def can_top_a(cfg, n):
    """An 8 bit timer whose PWM can count to OCRnA (WGMn2: fast PWM 7, phase correct 5)."""
    return timer_def(cfg, n) == (8, "ab") and has_bit(cfg, f"WGM{n}2")


def top_a(cfg, n):
    """The 8 bit PWM counts to OCRnA (channel A gives the TOP, its output toggles)."""
    t = cfg[f"timer{n}"]
    return bool(t["top_a"]) and t["mode"] in ("fastpwm", "pcpwm") and can_top_a(cfg, n)


def free_top(cfg, n):
    """TOP is a setting (OCRnA / ICRn), not the maximum."""
    t = cfg[f"timer{n}"]
    return t["mode"] == "ctc" or top_a(cfg, n) or (
        timer_bits(cfg, n) == 16 and t["mode"] in ("fastpwm", "pcpwm"))


def timer_top(cfg, n):
    """TOP of the mode: OCRnA / ICRn (the setting 'top') or the maximum."""
    t = cfg[f"timer{n}"]
    mx = (1 << timer_bits(cfg, n)) - 1
    if free_top(cfg, n):
        return max(1, min(int(t["top"]), mx))
    return mx


def timer_clock_hz(cfg, n, f):
    t = cfg[f"timer{n}"]
    if t["presc"] in ("fall", "rise"):
        return None
    src = 32_768 if timer_async(cfg, n) and t["async"] else f
    return src / int(t["presc"])


def timer_freq(cfg, n, f):
    """The period's frequency (overflow / compare A / PWM)."""
    clk = timer_clock_hz(cfg, n, f)
    if clk is None:
        return 0.0
    t = cfg[f"timer{n}"]
    top = timer_top(cfg, n)
    if t["mode"] == "pcpwm":
        return clk / (2 * top)
    return clk / (top + 1)


def fit_timer(cfg, n, f, hz):
    """Prescaler and TOP for a frequency; returns the real one or None."""
    t = cfg[f"timer{n}"]
    if hz <= 0 or t["presc"] in ("fall", "rise"):
        return None
    bits = timer_bits(cfg, n)
    mx = (1 << bits) - 1
    src = 32_768 if timer_async(cfg, n) and t["async"] else f
    free = free_top(cfg, n)
    best = None
    for p in timer_presc(cfg, n):
        clk = src / p
        if free:
            top = int(round(clk / (2 * hz))) if t["mode"] == "pcpwm" else \
                int(round(clk / hz)) - 1
            if not 1 <= top <= mx:
                continue
            real = clk / (2 * top) if t["mode"] == "pcpwm" else clk / (top + 1)
            t["presc"], t["top"] = p, top
            return real
        real = clk / (2 * mx) if t["mode"] == "pcpwm" else clk / (mx + 1)
        if best is None or abs(real - hz) < abs(best[1] - hz):
            best = (p, real)
    if best:
        t["presc"] = best[0]
        return best[1]
    return None


def ocr_of(cfg, n, ch):
    """The compare value of a channel: from the duty cycle in the PWM modes."""
    t = cfg[f"timer{n}"]
    c = t[ch]
    top = timer_top(cfg, n)
    if (t["mode"] == "ctc" or top_a(cfg, n)) and ch == "a":
        return top
    if t["mode"] in ("fastpwm", "pcpwm"):
        return max(0, min(top, int(round(top * int(c["duty"]) / 100))))
    return max(0, min(top, int(c["ocr"])))


def int_senses(cfg, n):
    """The senses an INTn can have."""
    if not has_bit(cfg, f"ISC{n}1"):            # ATmega16 / 32 INT2: edges only
        return [s for s in SENSES if s[0] in ("falling", "rising")]
    if family(cfg) == "m64" and n < 4:          # ATmega64 / 128 INT0..3: no 'any change'
        return [s for s in SENSES if s[0] != "change"]
    return list(SENSES)


_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


# ── checks ───────────────────────────────────────────────────────────────────
def check(cfg, f_cpu=None):
    """[(level 'error' / 'warning', text)] of the settings."""
    out = []
    err = lambda t: out.append(("error", t))                # noqa: E731
    warn = lambda t: out.append(("warning", t))             # noqa: E731
    f = clock_hz(cfg)
    tg = cfg["target"]
    dev = device_name(cfg)
    k, _, rng = clock_kind(cfg)
    if f > f_max(cfg):
        warn(f"The {dev} runs at {fmt_hz(f_max(cfg))} at most (system clock {fmt_hz(f)}).")
    if k in ("xtal", "ext", "extrc"):
        x = int(cfg["system"]["xtal_hz"])
        if k == "xtal" and not rng[0] <= x <= rng[1]:
            warn(f"Fuses: the crystal oscillator setting is for {fmt_hz(rng[0])} - "
                 f"{fmt_hz(rng[1])}, the crystal has {fmt_hz(x)}.")
        if k == "xtal" and has_fuse(cfg, "CKOPT") and x > 8_000_000 and \
                not programmed(cfg, "CKOPT"):
            warn("Fuses: a crystal above 8 MHz needs CKOPT programmed (full swing).")
    if has_fuse(cfg, "M103C") and programmed(cfg, "M103C"):
        err("Fuses: M103C (ATmega103 compatibility) is programmed; code for the "
            f"{dev} does not run in that mode.")
    if not programmed(cfg, "SPIEN") and has_fuse(cfg, "SPIEN"):
        warn("Fuses: SPIEN is not programmed: ISP programming would stop working.")
    rp = reset_pin(tg)
    if rp and cfg["pins"][rp]["func"] != "reset":
        warn(f"{rp} is not the reset pin (RSTDISBL): after writing the fuses only "
             "high-voltage programming reaches the chip.")
    if programmed(cfg, "DWEN"):
        warn("Fuses: DWEN (debugWIRE) takes the reset pin; ISP works again only after "
             "debugWIRE is switched off.")
    # pins
    names = {}
    for p, pc in cfg["pins"].items():
        lab = pc["label"].strip()
        if lab:
            if not _IDENT.match(lab):
                err(f"{p}: '{lab}' is not a C name.")
            elif lab.upper() in names:
                err(f"{p} and {names[lab.upper()]} have the same name '{lab}'.")
            names[lab.upper()] = p
        fid = pc["func"]
        m = re.match(r"^int(\d)$", fid)
        if m and pc["sense"] not in dict(int_senses(cfg, int(m.group(1)))):
            err(f"{p}: INT{m.group(1)} cannot react to '{dict(SENSES)[pc['sense']]}'.")
        if fid == "gpio_in" and pc["pcint"] and p not in PCINT.get(family(cfg), {}):
            err(f"{p}: the {dev} has no pin change interrupt at this pin.")
    if has_jtag(cfg):
        jt = [p for f_ in JTAG_FUNCS for p in func_pins(cfg, f_)]
        if jt and not programmed(cfg, "JTAGEN"):
            err("JTAG pins are chosen but the fuse JTAGEN is not programmed.")
        if jt and len(jt) < 4:
            err("JTAG needs all four pins (TCK, TMS, TDO, TDI).")
        other = [func_pin(cfg, f_) for f_ in JTAG_FUNCS]
        other = [p for p in other if p and cfg["pins"][p]["func"] not in
                 JTAG_FUNCS + ("unused",)]
        if other and programmed(cfg, "JTAGEN"):
            warn(f"{', '.join(other)}: JTAG pins until system_init() turns JTAG off (JTD); "
                 "unprogram JTAGEN to have them from the reset on.")
    if func_pins(cfg, "clko") and not programmed(cfg, "CKOUT"):
        err("The clock output needs the fuse CKOUT.")
    # USARTs
    for n in usart_numbers(cfg):
        u = f"usart{n}"
        if not used(cfg, u):
            continue
        s = cfg[u]
        U = usart_text(cfg, u)
        if s["mode"] == "mspim":
            if not has_mspim(cfg, u):
                err(f"{U} has no SPI master mode.")
                continue
            fs = funcs_of(cfg, u)
            if f"xck{n}" not in fs:
                err(f"{U} SPI master: the clock XCK{n} ({func_pin(cfg, f'xck{n}')}) has no "
                    "pin.")
            if f"txd{n}" not in fs:
                err(f"{U} SPI master: TXD (MOSI, {func_pin(cfg, f'txd{n}')}) has no pin; the "
                    "transmitter makes the clock, so it takes TXD.")
            if mspim_ubrr(f, int(s["sck_hz"])) is None:
                err(f"{U} SPI master: SCK {fmt_hz(s['sck_hz'])} cannot be reached with "
                    f"{fmt_hz(f)}.")
            continue
        if func_pins(cfg, f"xck{n}"):
            warn(f"{U}: XCK{n} is used only by the SPI master mode.")
        if s["rx_irq"] and f"rxd{n}" in funcs_of(cfg, u) and not usart_rx_irq(cfg, u):
            warn(f"{U}: the avr-libc start-up code of the {dev} has no interrupt vector of "
                 f"{U}; it receives without interrupt (polling).")
        r = usart_baud(f, int(s["baud"]))
        if r is None:
            err(f"{U}: {s['baud']} baud cannot be reached with {fmt_hz(f)}.")
        elif abs(r[3]) > 2:
            warn(f"{U}: {s['baud']} baud is {r[3]:+.1f} % off with {fmt_hz(f)} (more than "
                 "2 % may fail).")
        if s["stdio"] and f"txd{n}" not in funcs_of(cfg, u):
            warn(f"{U}: stdio needs TXD.")
    stdio = [u for u in (f"usart{n}" for n in usart_numbers(cfg))
             if used(cfg, u) and cfg[u]["stdio"] and cfg[u]["mode"] != "mspim"]
    if len(stdio) > 1:
        err(f"stdio can go through one USART only ({', '.join(stdio)}).")
    if used(cfg, "spi"):
        ss = func_pin(cfg, "ss")
        if ss and cfg["pins"][ss]["func"] == "gpio_in":
            warn(f"SPI master: SS ({ss}) is an input; a low level there turns the SPI into a "
                 "slave. Make it an output.")
        if ss and cfg["pins"][ss]["func"] == "unused":
            warn(f"SPI master: SS ({ss}) is unused (an input); give it the function SPI SS "
                 "or make it an output.")
        miss = [x.upper() for x in ("sck", "mosi") if x not in funcs_of(cfg, "spi")]
        if miss:
            err(f"SPI master: {', '.join(miss)} has no pin.")
    if used(cfg, "twi"):
        if len(pins_of(cfg, "twi")) < 2:
            err("TWI: SDA and SCL are both needed.")
        if twi_bitrate(f, int(cfg["twi"]["freq"])) is None:
            err(f"TWI: {fmt_hz(cfg['twi']['freq'])} cannot be reached with {fmt_hz(f)}.")
        elif f < 16 * int(cfg["twi"]["freq"]):
            err(f"TWI: the system clock must be at least 16 x SCL ({fmt_hz(f)}).")
    # timers
    for n in timer_numbers(cfg):
        T = f"timer{n}"
        t = cfg[T]
        if t["mode"] == "off":
            if pins_of(cfg, T):
                warn(f"Timer{n} is off; its pins {', '.join(pins_of(cfg, T))} do nothing.")
            continue
        if t["mode"] not in dict(timer_modes(cfg, n)):
            err(f"Timer{n}: the mode is not possible.")
        if t["presc"] in ("fall", "rise") and f"t{n}" not in funcs_of(cfg, T):
            err(f"Timer{n}: the clock is the T{n} pin; give {func_pin(cfg, f't{n}')} the "
                f"function T{n}.")
        if t["async"]:
            if not timer_async(cfg, n):
                err(f"Timer{n} has no asynchronous mode.")
            elif len(func_pins(cfg, "tosc1") + func_pins(cfg, "tosc2")) < 2:
                err(f"Timer{n}: the 32.768 kHz crystal needs TOSC1 and TOSC2.")
            if t["presc"] in ("fall", "rise"):
                err(f"Timer{n}: the asynchronous mode runs from the crystal, not a T pin.")
        if t["capt"]:
            if timer_bits(cfg, n) != 16:
                err(f"Timer{n} has no input capture.")
            elif f"icp{n}" not in funcs_of(cfg, T):
                err(f"Timer{n}: input capture needs the pin ICP{n} "
                    f"({func_pin(cfg, f'icp{n}')}).")
            elif t["mode"] in ("fastpwm", "pcpwm"):
                err(f"Timer{n}: in the PWM modes ICR{n} is TOP; input capture is not "
                    "possible.")
        for ch, R, fid in timer_chans(cfg, n):
            if fid in funcs_of(cfg, T) and t["mode"] == "ctc" and ch == "a" and \
                    t["a"]["out"] != "toggle":
                warn(f"Timer{n}: in CTC mode compare A is TOP; OC{n}{R} toggles best.")
            if fid in funcs_of(cfg, T) and t["mode"] == "normal" and not timer_def(cfg, n)[1]:
                err(f"Timer{n} has no compare output.")
        if t["presc"] not in ("fall", "rise") and int(t["presc"]) not in timer_presc(cfg, n):
            err(f"Timer{n}: clock / {t['presc']} is not possible.")
    at = async_timer(cfg)
    if f"timer{at}" in cfg and cfg[f"timer{at}"]["async"] and xtal_pins(cfg) and \
            clock_kind(cfg)[0] not in ("rc",):
        err(f"Timer{at}: the 32.768 kHz crystal is at PB6 / PB7, the pins of the system "
            "crystal; it needs the internal RC oscillator.")
    for n in timer_numbers(cfg):
        if top_a(cfg, n) and cfg[f"timer{n}"]["a"]["inv"] and \
                f"oc{n}a" in funcs_of(cfg, f"timer{n}"):
            warn(f"Timer{n}: with TOP in OCR{n}A, OC{n}A only toggles (50 %); 'inverted' "
                 "does nothing there.")
    # ADC, AC
    a = cfg["adc"]
    trig = a["trigger"]
    if trig not in dict(adc_triggers(cfg)):
        err("ADC: the trigger is not possible.")
    if a["temp"] and not has_temp(cfg):
        err(f"ADC: the {dev} has no temperature sensor.")
    if a["temp"] and adc_ref_1v1(cfg) is None:
        err("ADC: the temperature sensor needs the internal 1.1 V reference.")
    if a["vcc"] and adc_ref_avcc(cfg) is None:
        err("ADC: measuring VCC needs AVCC as reference.")
    if trig != "single" and used(cfg, "adc"):
        if (a["temp"] and has_temp(cfg)) or a["vcc"]:
            err("ADC: the temperature and VCC measurements need single conversions "
                "(trigger 'Single conversions').")
        if int(a["auto_ch"]) not in [ch for _, ch in adc_channels(cfg)]:
            err(f"ADC: the channel ADC{a['auto_ch']} of the {dict(adc_triggers(cfg))[trig]}"
                " conversions has no pin.")
        tn = {"t0comp": 0, "t0ovf": 0, "t1compb": 1, "t1ovf": 1, "t1capt": 1}.get(trig)
        if tn is not None and (tn not in timer_numbers(cfg) or
                               cfg[f"timer{tn}"]["mode"] == "off"):
            err(f"ADC: the trigger is Timer{tn}, which is off.")
        if trig == "t1compb" and "b" not in [k for k, _, _ in timer_chans(cfg, 1)]:
            err("ADC: Timer1 has no compare B.")
        if trig == "t1capt" and not cfg["timer1"]["capt"]:
            warn("ADC: the trigger is the input capture of Timer1, which is off.")
        if trig == "ac" and not used(cfg, "ac"):
            err("ADC: the trigger is the analog comparator, which is not used.")
        if trig == "int0" and not func_pins(cfg, "int0"):
            err("ADC: the trigger is INT0; give its pin the function INT0.")
    # sleep, power reduction
    s = cfg["system"]
    if s["sleep"] not in dict(sleep_modes(cfg)):
        err("Sleep: the mode is not possible.")
    elif s["sleep"] in ("standby", "ext_standby") and \
            clock_kind(cfg)[0] not in ("xtal", "lfxtal"):
        warn(f"Sleep: {dict(sleep_modes(cfg))[s['sleep']]} needs a crystal or resonator as "
             "clock source (Fuses page).")
    if s["sleep_bod"] and not has_bit(cfg, "BODS"):
        err(f"Sleep: the {dev} cannot turn the brown-out detection off in sleep (BODS).")
    if s["prr"] and not prr_regs(cfg):
        err(f"The {dev} has no power reduction register (PRR).")
    # external memory
    if used(cfg, "xmem"):
        miss = [f for f in xmem_fids(cfg) if not func_pins(cfg, f)]
        if miss:
            err("External memory: " + ", ".join(
                f"{FUNCS[f][1].split()[-1]} ({func_pin(cfg, f)}: "
                f"{func_text(cfg, cfg['pins'][func_pin(cfg, f)]['func'], True)})"
                for f in miss) + " are used otherwise.")
        extra = [p for p in pins_of(cfg, "xmem") if cfg["pins"][p]["func"]
                 not in xmem_fids(cfg)]
        if extra:
            err(f"External memory: {', '.join(extra)} are high address pins the setting "
                "'high address bits' releases.")
    elif pins_of(cfg, "xmem"):
        warn(f"The external memory is off; {', '.join(pins_of(cfg, 'xmem'))} do nothing.")
    if used(cfg, "adc"):
        d = adc_div(cfg, f)
        if f / d > 1_000_000 or f / d < 50_000:
            warn(f"ADC: the ADC clock {fmt_hz(f / d)} is outside 50 kHz - 200 kHz "
                 "(full resolution) / 1 MHz.")
        if cfg["adc"]["ref"] not in dict(adc_refs(cfg)):
            err("ADC: the reference is not possible.")
    if used(cfg, "ac"):
        a = cfg["ac"]
        if a["pos"] == "ain0" and not func_pins(cfg, "ain0"):
            err("Comparator: the positive input AIN0 has no pin.")
        if a["neg"] == "ain1" and not func_pins(cfg, "ain1"):
            err("Comparator: the negative input AIN1 has no pin.")
        if a["neg"].startswith("adc"):
            if used(cfg, "adc"):
                err("Comparator: an ADC input as negative input needs the ADC off; "
                    "the ADC is used.")
            if not func_pins(cfg, a["neg"]):
                warn(f"Comparator: give the pin of {a['neg'].upper()} the function "
                     f"{a['neg'].upper()} (or leave it unused as an input).")
    if cfg["system"]["wdt"] != "off" and cfg["system"]["wdt_period"] not in \
            dict(wdt_periods(cfg)):
        err("Watchdog: the time-out is not possible.")
    out += ssd.check(sys.modules[__name__], cfg, f_cpu or clock_hz(cfg), _dev(cfg)["sram"])
    out += nrf.check(sys.modules[__name__], cfg)
    return out


# ── code ─────────────────────────────────────────────────────────────────────
def _pbits(pins):
    return " | ".join(f"_BV(P{p[1]}{p[2]})" for p in pins) if pins else "0"


class _Gen:
    def __init__(self, cfg):
        self.c = cfg
        self.tg = cfg["target"]
        self.f = clock_hz(cfg)
        self.dev = device_name(cfg)

    def b(self, *names):
        """_BV(..) of bits the device has (KeyError for a wrong name)."""
        for n in names:
            bit(self.c, n)
        return _bv(list(names))

    def where(self, p):
        n = pin_number(self.tg, p)
        return f"{p}, pin {n}" if n else p

    def ddr_lines(self, pins, comment, high=()):
        out = []
        for port in sorted({p[1] for p in pins}):
            pp = [p for p in pins if p[1] == port]
            hi = [p for p in pp if p in high]
            if hi:
                out.append(f"    PORT{port} |= {_pbits(hi)};")
            out.append(f"    DDR{port} |= {_pbits(pp)};   /* {comment}: "
                       f"{', '.join(pp)} */")
        return out

    # ── board.h ──
    def board(self):
        c = self.c
        lines = _head("board.h", f"Pins and clock of the {self.dev}")
        g = "BOARD_H_"
        lo, hi, ex = fuse_bytes(c)
        lines += [f"#ifndef {g}", f"#define {g}", "", "#include <avr/io.h>", "",
                  f"#define SYSTEM_CLOCK_HZ {self.f}UL",
                  "#if defined(F_CPU) && F_CPU != SYSTEM_CLOCK_HZ",
                  f"#warning \"F_CPU of the project is not {self.f} (the code generator's "
                  "clock)\"", "#endif", "",
                  "/* the fuses of the code generator (Fuses page) */",
                  f"#define BOARD_FUSE_LOW 0x{lo:02X}", f"#define BOARD_FUSE_HIGH 0x{hi:02X}"]
        if "EXTENDED" in c["fuses"]:
            lines.append(f"#define BOARD_FUSE_EXTENDED 0x{ex:02X}")
        lines += ["", "/* the pins: NAME_PORT (PORTB), NAME_DDR, NAME_PINREG (PINB), "
                  "NAME_BIT (0..7) */"]
        for p in io_pins(self.tg):
            pc = c["pins"][p]
            if pc["func"] in ("unused", "reset", "xtal1", "xtal2") or \
                    FUNCS[pc["func"]][2] == "xmem":
                continue
            n = pin_name(c, p).upper()
            lines += [f"/* {self.where(p)}: {func_text(c, pc['func'])} */",
                      f"#define {n}_PORT PORT{p[1]}", f"#define {n}_DDR DDR{p[1]}",
                      f"#define {n}_PINREG PIN{p[1]}", f"#define {n}_BIT {p[2]}"]
        lines += ["", f"#endif /* {g} */", ""]
        return "\n".join(lines)

    # ── system ──
    def system(self, mods):
        c, s = self.c, self.c["system"]
        bod = s["sleep_bod"] and has_bit(c, "BODS")
        h = ["#include <avr/io.h>", '#include "board.h"', "",
             "#ifndef F_CPU", f"#define F_CPU {self.f}UL            /* the project sets it "
             "(-DF_CPU) */", "#endif", "",
             "/* the reset flags (MCUSR) of the last reset */",
             "extern uint8_t system_reset_flags;", "",
             "/* clock prescaler, watchdog, then every part; interrupts on */",
             "void system_init(void);", "",
             f"/* sleeps ({dict(sleep_modes(c)).get(s['sleep'], '')}) until an interrupt "
             "wakes the CPU; turns the interrupts on */",
             "void system_sleep(void);"]
        if s["wdt"] != "off":
            h += ["/* the watchdog: call it more often than its time-out */",
                  "static inline void system_wdt_reset(void)",
                  "{", "    __asm__ __volatile__(\"wdr\");", "}"]
        hdr = _header("system.h", "System: clock prescaler, watchdog, the start of the code",
                      h, includes=("<stdint.h>",))
        src = clock_source(c)
        cc = _head("system.c", f"System of the {self.dev}",
                   (f"Clock: {_clock_text(src)}" + (
                       f" ({fmt_hz(oscillator_hz(c))})" if clock_kind(c)[0] not in ("rc",)
                       else "") + f", system clock {fmt_hz(self.f)} (fuses LOW 0x"
                    f"{fuse_bytes(c)[0]:02X}).",)) + \
            ["#include <avr/io.h>", "#include <avr/interrupt.h>", "#include <avr/wdt.h>"] + \
            (["#include <avr/sleep.h>"] if bod else []) + \
            ['#include "system.h"'] + [f'#include "{m}.h"' for m in mods] + [""] + \
            _ub("includes", "") + ["", "uint8_t system_reset_flags;", "",
                                   "void system_init(void)", "{"]
        rr = "MCUSR" if has_reg(c, "MCUSR") else "MCUCSR"
        fl = [f for f in ("PORF", "EXTRF", "BORF", "WDRF", "JTRF") if f in _dev(c)["regs"][rr]]
        cc += [f"    system_reset_flags = (uint8_t)({rr} & ({self.b(*fl)}));",
               f"    {rr} &= (uint8_t)~({self.b(*fl)});   /* (WDRF clear: the watchdog can "
               "stop) */"]
        if s["wdt"] == "off":
            cc.append("    wdt_disable();")
        else:
            cc.append(f"    wdt_enable(WDTO_{s['wdt_period']});   /* "
                      f"{dict(WDT_PERIODS)[s['wdt_period']]} */")
        if has_clkpr(c) and s["clkpr"] != "fuse":
            d = int(s["clkpr"])
            cc += [f"    /* clock prescaler: {fmt_hz(oscillator_hz(c))} / {d} = "
                   f"{fmt_hz(self.f)} */",
                   "    uint8_t sreg = SREG;", "    cli();",
                   f"    CLKPR = {self.b('CLKPCE')};",
                   f"    CLKPR = {d.bit_length() - 1};", "    SREG = sreg;"]
        if has_jtag(c) and programmed(c, "JTAGEN"):
            pins = [func_pin(c, f) for f in JTAG_FUNCS]
            if any(p and c["pins"][p]["func"] not in JTAG_FUNCS + ("unused",) for p in pins):
                r = bit(c, "JTD")
                cc += [f"    /* JTAG off: {', '.join(p for p in pins if p)} are pins (JTD "
                       "twice within four cycles) */",
                       f"    uint8_t m = (uint8_t)({r} | {self.b('JTD')});",
                       f"    {r} = m;", f"    {r} = m;"]
        if s["unused"] == "pullup":
            for port in ports(self.tg):
                pp = [p for p in io_pins(self.tg) if p[1] == port and
                      c["pins"][p]["func"] == "unused"]
                if pp:
                    cc.append(f"    PORT{port} |= {_pbits(pp)};   /* unused: pull-up */")
        cc += [f"    {m}_init();" for m in mods]
        if s["prr"] and prr_regs(c):
            off = self.prr_bits(mods)
            regs = {}
            for b_ in off:
                regs.setdefault(bit(c, b_), []).append(b_)
            for r, bb in sorted(regs.items()):
                cc.append(f"    {r} |= {self.b(*bb)};   /* power reduction: the unused "
                          "parts are off */")
        cc += _ub("init")
        if s["sei"]:
            cc.append("    sei();")
        cc += ["}", ""]
        # sleep
        v = dict((k_, v_) for k_, v_, _ in SLEEP_MODES).get(s["sleep"], 0)
        se = bit(c, "SE")
        sm = [f"SM{i}" for i in range(3) if has_bit(c, f"SM{i}")]
        on = [f"SM{i}" for i in range(3) if v >> i & 1]
        cc += ["void system_sleep(void)", "{", "    cli();",
               f"    {se} = (uint8_t)(({se} & (uint8_t)~({self.b(*sm)})) | "
               f"{self.b(*on) if on else '0'});   /* "
               f"{dict(sleep_modes(c)).get(s['sleep'], '')} */",
               f"    {se} |= {self.b('SE')};"] + \
            (["    sleep_bod_disable();   /* the brown-out detection is off in sleep */"]
             if bod else []) + \
            ["    sei();                          /* the next instruction still runs */",
             "    __asm__ __volatile__(\"sleep\");",
             f"    {se} &= (uint8_t)~{self.b('SE')};", "}", ""]
        cc += _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    def prr_bits(self, mods):
        """The power reduction bits of the parts the code does not use."""
        c = self.c
        off = []
        nope = {f"PRUSART{k[-1]}" for k in NO_HEADER.get(device_of(c), {})}
        adc_on = "adc" in mods or (used(c, "ac") and c["ac"]["neg"].startswith("adc"))
        cand = [("PRADC", adc_on), ("PRSPI", "spi" in mods), ("PRTWI", "twi" in mods)]
        cand += [(f"PRUSART{n}", f"usart{n}" in mods) for n in range(4)]
        cand += [(f"PRTIM{n}", n in timer_numbers(c) and used(c, f"timer{n}"))
                 for n in range(6)]
        for b_, need in cand:
            if not need and has_bit(c, b_) and b_ not in nope:
                off.append(b_)
        return off

    # ── gpio ──
    def gpio(self):
        c = self.c
        tg = self.tg
        fam = family(c)
        h = ["#include <avr/io.h>", '#include "board.h"', ""]
        for p in io_pins(tg):
            pc = c["pins"][p]
            n = pin_name(c, p).upper()
            P, b = p[1], f"_BV({p[2]})"
            if pc["func"] == "gpio_out":
                h += [f"#define {n}_high() (PORT{P} |= {b})",
                      f"#define {n}_low() (PORT{P} &= (uint8_t)~{b})",
                      f"#define {n}_toggle() (PORT{P} ^= {b})"]
            if pc["func"] in ("gpio_in", "gpio_out") or pc["func"].startswith("int"):
                h.append(f"#define {n}_read() ((PIN{P} & {b}) != 0)")
        h += ["", "void gpio_init(void);"]
        hdr = _header("gpio.h", "Pins: directions, pull-ups, external and pin change "
                      "interrupts", h, includes=("<stdint.h>",))
        cc = _head("gpio.c", "Pins: directions, pull-ups, interrupts") + \
            ["#include <avr/io.h>", "#include <avr/interrupt.h>", '#include "gpio.h"', ""] + \
            _ub("includes", "") + ["", "/*", " * Pin   No. Name           Function"]
        for p in target_pins(tg):
            pc = c["pins"][p]
            cc.append(f" * {p:<5} {pin_number(tg, p) or '':<3} {pc['label'].strip():<14} "
                      f"{box_text(c, p) if pc['func'] != 'unused' else 'unused'}")
        cc += [" */", ""]
        pcs = [p for p in io_pins(tg) if c["pins"][p]["func"] == "gpio_in" and
               c["pins"][p]["pcint"] and p in PCINT.get(fam, {})]
        for p in pcs:
            cc.append(f"static volatile uint8_t last_{p.lower()};   /* the level of {p} */")
        if pcs:
            cc.append("")
        cc += ["void gpio_init(void)", "{"]
        for port in ports(tg):
            pp = [p for p in io_pins(tg) if p[1] == port]
            outs = [p for p in pp if c["pins"][p]["func"] == "gpio_out"]
            highs = [p for p in outs if c["pins"][p]["level"]]
            pulls = [p for p in pp if (c["pins"][p]["func"] == "gpio_in" or
                                       c["pins"][p]["func"].startswith("int")) and
                     c["pins"][p]["pull"]]
            if highs or pulls:
                cc.append(f"    PORT{port} |= {_pbits(sorted(highs + pulls))};"
                          f"   /* high outputs, pull-ups */")
            if outs:
                cc.append(f"    DDR{port} |= {_pbits(outs)};   /* outputs */")
        didr = {}
        for p in target_pins(tg):
            f = c["pins"][p]["func"]
            if f.startswith("adc"):
                ch = int(f[3:])
                reg, nm = ("DIDR2", f"ADC{ch}D") if ch >= 8 else ("DIDR0", f"ADC{ch}D")
                if has_bit(c, nm):
                    didr.setdefault(reg, []).append(nm)
            elif f in ("ain0", "ain1") and has_bit(c, f"{f.upper()}D"):
                didr.setdefault(bit(c, f"{f.upper()}D"), []).append(f"{f.upper()}D")
        for reg, bits in sorted(didr.items()):
            cc.append(f"    {reg} |= {_bv(bits)};   /* analog inputs: no digital input */")
        irq = []
        # external interrupts
        for p in io_pins(tg):
            pc = c["pins"][p]
            m = re.match(r"^int(\d)$", pc["func"])
            if not m:
                continue
            n = int(m.group(1))
            sense = ISC[pc["sense"]]
            if has_bit(c, f"ISC{n}1"):
                r = bit(c, f"ISC{n}0")
                bits = [f"ISC{n}{i}" for i in (0, 1) if sense >> i & 1]
                cc.append(f"    {r} = (uint8_t)(({r} & (uint8_t)~({self.b(f'ISC{n}0', f'ISC{n}1')})"
                          f") | {_bv(bits)});   /* INT{n}: {dict(SENSES)[pc['sense']].lower()} */")
            else:                               # one ISC bit: 0 falling, 1 rising
                r = bit(c, f"ISC{n}")
                if sense == 3:
                    cc.append(f"    {r} |= {self.b(f'ISC{n}')};   /* INT{n}: rising edge */")
                else:
                    cc.append(f"    {r} &= (uint8_t)~{self.b(f'ISC{n}')};   /* INT{n}: falling "
                              "edge */")
            fl = f"INTF{n}" if has_bit(c, f"INTF{n}") else None
            if fl:
                cc.append(f"    {bit(c, fl)} = {self.b(fl)};   /* clear the flag */")
            cc.append(f"    {bit(c, f'INT{n}')} |= {self.b(f'INT{n}')};")
            nm = pin_name(c, p).lower()
            irq += [f"ISR(INT{n}_vect)   /* {p} */", "{"] + _ub(f"int{n}_{nm}") + ["}", ""]
        # pin change interrupts
        groups = {}
        for p in pcs:
            k = PCINT[fam][p]
            groups.setdefault(k // 8, []).append(p)
        for g, pp in sorted(groups.items()):
            mask = sum(1 << (PCINT[fam][p] % 8) for p in pp)
            cc += [f"    PCMSK{g} |= 0x{mask:02X};   /* PCINT of "
                   f"{', '.join(pp)} */"]
            for p in pp:
                cc.append(f"    last_{p.lower()} = (PIN{p[1]} >> {p[2]}) & 1;")
            cc += [f"    PCIFR = {self.b(f'PCIF{g}')};",
                   f"    PCICR |= {self.b(f'PCIE{g}')};"]
            irq += [f"ISR(PCINT{g}_vect)", "{"]
            for p in pp:
                nm = pin_name(c, p).lower()
                irq += [f"    uint8_t now_{p.lower()} = (PIN{p[1]} >> {p[2]}) & 1;",
                        f"    if (now_{p.lower()} != last_{p.lower()}) {{   /* {p} changed "
                        f"(now_{p.lower()}: the new level) */",
                        f"        last_{p.lower()} = now_{p.lower()};"] + \
                    _ub(f"pin_{nm}", "        ") + ["    }"]
            irq += ["}", ""]
        cc += _ub("init") + ["}", ""] + irq + _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── USART ──
    def compat(self, inst):
        """#defines of the registers and bits of a part the device's header lacks."""
        regs = no_header(self.c, inst)
        if not regs:
            return []
        out = [f"/* the avr-libc header of the {self.dev} has no {inst}: its registers and "
               "bits */", f"#ifndef {sorted(regs)[-1]}"]
        out += [f"#define {r} _SFR_MEM8(0x{a:02X})" for r, a in sorted(regs.items(),
                                                                      key=lambda x: x[1])]
        for name, (r, pos) in sorted(_bitmap(device_of(self.c)).items(),
                                     key=lambda x: (x[1][0], x[1][1])):
            if r in regs:
                out.append(f"#define {name} {pos}")
        return out + ["#endif", ""]

    def usart(self, u):
        c = self.c
        if c[u]["mode"] == "mspim" and has_mspim(c, u):
            return self.mspim(u)
        s = c[u]
        n = u[-1]
        x = usart_sfx(c, u)
        U = usart_text(c, u)
        fs = funcs_of(c, u)
        rx, tx = f"rxd{n}" in fs, f"txd{n}" in fs
        ubrr, u2x, real, err = usart_baud(self.f, int(s["baud"])) or (51, False, 0, 0)
        irq_ = s["rx_irq"] and rx and usart_rx_irq(c, u)
        stdio = s["stdio"] and tx
        h = [f"void {u}_init(void);"]
        if tx:
            h += [f"void {u}_putc(char c);", f"void {u}_puts(const char *s);",
                  f"void {u}_write(const uint8_t *data, uint16_t len);"]
        if rx:
            h += ["/* the next byte (waits for it) */", f"uint8_t {u}_getc(void);",
                  "/* the number of bytes that wait */", f"uint16_t {u}_available(void);",
                  "/* the next byte or -1 when none waits */", f"int16_t {u}_read(void);"]
        where = ", ".join(f"{FUNCS[f][1].split()[-1]} {p}" for f, p in sorted(fs.items()))
        hdr = _header(f"{u}.h", f"{U} ({where}), {s['baud']} baud", h)
        A, B, C_, D = f"UCSR{x}A", f"UCSR{x}B", f"UCSR{x}C", f"UDR{x}"
        vec = next((i for i in _dev(c)["irqs"] if re.match(
            rf"^USART{x}?_RXC?$" if x else r"^USART_RXC?$", i)), None)
        cc = _head(f"{u}.c", f"{U}: asynchronous, {s['baud']} baud") + \
            ["#include <avr/io.h>", "#include <avr/interrupt.h>"] + \
            (["#include <stdio.h>"] if stdio else []) + [f'#include "{u}.h"', ""] + \
            _ub("includes", "") + [""] + self.compat(u.upper())
        if irq_:
            N = s["rx_buf"]
            cc += [f"#define RX_SIZE {N}", "static volatile uint8_t rx_buf[RX_SIZE];",
                   "static volatile uint16_t rx_head, rx_tail;", "",
                   f"ISR({vec}_vect)", "{", f"    uint8_t b = {D};",
                   "    uint16_t next = (uint16_t)((rx_head + 1) % RX_SIZE);",
                   "    if (next != rx_tail) {", "        rx_buf[rx_head] = b;",
                   "        rx_head = next;", "    }"] + _ub(f"{u}_rx") + ["}", ""]
        if stdio:
            cc += [f"static int {u}_stdio_put(char c, FILE *stream)", "{", "    (void)stream;",
                   "    if (c == '\\n')", f"        {u}_putc('\\r');", f"    {u}_putc(c);",
                   "    return 0;", "}", ""]
            if rx:
                cc += [f"static int {u}_stdio_get(FILE *stream)", "{", "    (void)stream;",
                       f"    return {u}_getc();", "}", "",
                       f"static FILE {u}_stream = FDEV_SETUP_STREAM({u}_stdio_put, "
                       f"{u}_stdio_get, _FDEV_SETUP_RW);", ""]
            else:
                cc += [f"static FILE {u}_stream = FDEV_SETUP_STREAM({u}_stdio_put, NULL, "
                       "_FDEV_SETUP_WRITE);", ""]
        bits = int(s["bits"])
        cbits = [f"UCSZ{x}0"] * ((bits - 5) & 1) + [f"UCSZ{x}1"] * ((bits - 5) >> 1 & 1)
        if s["parity"] != "none":
            cbits.append(f"UPM{x}1")
            if s["parity"] == "odd":
                cbits.append(f"UPM{x}0")
        if int(s["stop"]) == 2:
            cbits.append(f"USBS{x}")
        if "URSEL" in _dev(c)["regs"].get(C_, {}):
            cbits = ["URSEL"] + cbits           # UCSRC shares the address with UBRRH
        bbits = ([f"RXEN{x}"] if rx else []) + ([f"TXEN{x}"] if tx else []) + \
            ([f"RXCIE{x}"] if irq_ else [])
        cc += [f"void {u}_init(void)", "{"]
        if rx and s["rx_pull"]:
            p = fs[f"rxd{n}"]
            cc.append(f"    PORT{p[1]} |= _BV({p[2]});   /* RXD {p}: pull-up */")
        cc += [f"    UBRR{x}H = {ubrr >> 8};",
               f"    UBRR{x}L = {ubrr & 0xFF};   /* {fmt_hz(self.f)} / ({8 if u2x else 16} x "
               f"({ubrr} + 1)) = {real:.0f} baud, {err:+.2f} % */",
               f"    {A} = {self.b(f'U2X{x}') if u2x else '0'};" + (
                   "   /* double speed */" if u2x else ""),
               f"    {C_} = {self.b(*cbits) if cbits else '0'};   /* {bits} bits, parity "
               f"{s['parity']}, {s['stop']} stop bit{'s' if int(s['stop']) == 2 else ''} */",
               f"    {B} = {self.b(*bbits) if bbits else '0'};"]
        if stdio:
            cc.append(f"    stdout = &{u}_stream;")
            if rx:
                cc.append(f"    stdin = &{u}_stream;")
        cc += _ub("init") + ["}", ""]
        if tx:
            cc += [f"void {u}_putc(char c)", "{",
                   f"    while (!({A} & {self.b(f'UDRE{x}')}))", "        ;",
                   f"    {D} = (uint8_t)c;", "}", "",
                   f"void {u}_puts(const char *s)", "{", "    while (*s)",
                   f"        {u}_putc(*s++);", "}", "",
                   f"void {u}_write(const uint8_t *data, uint16_t len)", "{",
                   "    while (len--)", f"        {u}_putc((char)*data++);", "}", ""]
        if rx and irq_:
            cc += [f"uint16_t {u}_available(void)", "{", "    uint8_t s = SREG;", "    cli();",
                   "    uint16_t n = (uint16_t)((rx_head + RX_SIZE - rx_tail) % RX_SIZE);",
                   "    SREG = s;", "    return n;", "}", "",
                   f"int16_t {u}_read(void)", "{", "    if (rx_head == rx_tail)",
                   "        return -1;", "    uint8_t b = rx_buf[rx_tail];",
                   "    rx_tail = (uint16_t)((rx_tail + 1) % RX_SIZE);", "    return b;",
                   "}", "", f"uint8_t {u}_getc(void)", "{", "    int16_t b;",
                   f"    while ((b = {u}_read()) < 0)", "        ;", "    return (uint8_t)b;",
                   "}", ""]
        elif rx:
            rxc = self.b(f"RXC{x}")
            cc += [f"uint16_t {u}_available(void)", "{",
                   f"    return ({A} & {rxc}) ? 1 : 0;", "}", "",
                   f"int16_t {u}_read(void)", "{",
                   f"    if (!({A} & {rxc}))", "        return -1;",
                   f"    return {D};", "}", "", f"uint8_t {u}_getc(void)", "{",
                   f"    while (!({A} & {rxc}))", "        ;",
                   f"    return {D};", "}", ""]
        cc += _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    def mspim(self, u):
        """The USART as SPI master (MSPIM): XCK the clock, TXD MOSI, RXD MISO."""
        c = self.c
        s = c[u]
        n = u[-1]
        x = usart_sfx(c, u)
        U = usart_text(c, u)
        fs = funcs_of(c, u)
        rx, tx = f"rxd{n}" in fs, f"txd{n}" in fs
        ubrr, real = mspim_ubrr(self.f, int(s["sck_hz"])) or (0, self.f / 2)
        mode = int(s["spi_mode"])
        A, B, C_, D = f"UCSR{x}A", f"UCSR{x}B", f"UCSR{x}C", f"UDR{x}"
        where = ", ".join(f"{t} {fs[f]}" for f, t in ((f"xck{n}", "SCK"), (f"txd{n}", "MOSI"),
                                                     (f"rxd{n}", "MISO")) if f in fs)
        h = [f"void {u}_init(void);", "/* sends a byte and returns the one received" +
             ("" if rx else " (0: no MISO)") + " */", f"uint8_t {u}_transfer(uint8_t b);",
             "/* sends len bytes of buf and puts the received ones in their place */",
             f"void {u}_transfer_buf(uint8_t *buf, uint16_t len);"]
        hdr = _header(f"{u}.h", f"{U} as SPI master ({where}), mode {mode}, "
                      f"SCK {fmt_hz(real)}", h)
        cbits = [f"UMSEL{x}1", f"UMSEL{x}0"]
        if s["order"] == "lsb":
            cbits.append(f"UCSZ{x}1")
        if mode & 1:
            cbits.append(f"UCSZ{x}0")
        if mode & 2:
            cbits.append(f"UCPOL{x}")
        bbits = ([f"RXEN{x}"] if rx else []) + ([f"TXEN{x}"] if tx else [])
        xck = fs.get(f"xck{n}")
        cc = _head(f"{u}.c", f"{U} as SPI master, mode {mode}, "
                   f"{'LSB' if s['order'] == 'lsb' else 'MSB'} first, SCK {fmt_hz(real)}") + \
            ["#include <avr/io.h>", f'#include "{u}.h"', ""] + _ub("includes", "") + [""] + \
            self.compat(u.upper()) + [f"void {u}_init(void)", "{", f"    UBRR{x}H = 0;",
                                      f"    UBRR{x}L = 0;"]
        if xck:
            cc += self.ddr_lines([xck], "XCK: the clock, an output")
        cc += [f"    {C_} = {self.b(*cbits)};   /* SPI master, mode {mode} (UCSZ{x}0: UCPHA, "
               f"UCSZ{x}1: UDORD in this mode) */",
               f"    {B} = {self.b(*bbits) if bbits else '0'};",
               f"    UBRR{x}H = {ubrr >> 8};",
               f"    UBRR{x}L = {ubrr & 0xFF};   /* SCK {fmt_hz(self.f)} / (2 x ({ubrr} + 1)) = "
               f"{fmt_hz(real)} */"] + _ub("init") + ["}", "",
                                                    f"uint8_t {u}_transfer(uint8_t b)", "{"]
        if rx:
            cc += [f"    while (!({A} & {self.b(f'UDRE{x}')}))", "        ;",
                   f"    {D} = b;", f"    while (!({A} & {self.b(f'RXC{x}')}))", "        ;",
                   f"    return {D};", "}", ""]
        else:
            cc += [f"    {A} = {self.b(f'TXC{x}')};   /* clears TXC */", f"    {D} = b;",
                   f"    while (!({A} & {self.b(f'TXC{x}')}))", "        ;",
                   "    return 0;", "}", ""]
        cc += [f"void {u}_transfer_buf(uint8_t *buf, uint16_t len)", "{", "    while (len--) {",
               f"        *buf = {u}_transfer(*buf);", "        buf++;", "    }", "}", ""] + \
            _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── SPI ──
    def spi(self):
        c = self.c
        s = c["spi"]
        fs = funcs_of(c, "spi")
        spr, x2 = SPI_BITS[int(s["div"])]
        h = ["void spi_init(void);", "/* sends a byte and returns the one received */",
             "uint8_t spi_transfer(uint8_t b);",
             "/* len bytes: tx (NULL: 0xFF) out, rx (NULL: dropped) in */",
             "void spi_transfer_buf(const uint8_t *tx, uint8_t *rx, uint16_t len);"]
        ss = fs.get("ss")
        if ss:
            h += [f"/* SS ({ss}): low while a device is selected */",
                  f"#define spi_select() (PORT{ss[1]} &= (uint8_t)~_BV({ss[2]}))",
                  f"#define spi_deselect() (PORT{ss[1]} |= _BV({ss[2]}))"]
        where = ", ".join(f"{FUNCS[f][1].split()[-1]} {p}" for f, p in sorted(fs.items()))
        hdr = _header("spi.h", f"SPI master ({where}), mode {s['mode']}", h)
        a = ["SPE", "MSTR"] + (["DORD"] if s["order"] == "lsb" else []) + \
            (["CPOL"] if int(s["mode"]) & 2 else []) + (["CPHA"] if int(s["mode"]) & 1 else []) + \
            (["SPR0"] if spr & 1 else []) + (["SPR1"] if spr & 2 else [])
        outs = [fs[f] for f in ("mosi", "sck") if f in fs]
        cc = _head("spi.c", "SPI master", ("Chip selects: SS or GPIO outputs with a name "
                                           "(gpio.h), low while selected.",)) + \
            ["#include <avr/io.h>", '#include "spi.h"', ""] + _ub("includes", "") + [""]
        cc += ["void spi_init(void)", "{"]
        if ss:
            cc += self.ddr_lines([ss], "SS: an output, high (no device selected)", high=[ss])
        cc += self.ddr_lines(outs, "MOSI, SCK") + \
            [f"    SPCR = {self.b(*a)};   /* SCK = clock / {s['div']} */"]
        if x2:
            cc.append(f"    SPSR = {self.b('SPI2X')};")
        else:
            cc.append(f"    SPSR &= (uint8_t)~{self.b('SPI2X')};")
        cc += _ub("init") + ["}", "",
                             "uint8_t spi_transfer(uint8_t b)", "{", "    SPDR = b;",
                             f"    while (!(SPSR & {self.b('SPIF')}))", "        ;",
                             "    return SPDR;", "}", "",
                             "void spi_transfer_buf(const uint8_t *tx, uint8_t *rx, "
                             "uint16_t len)", "{",
                             "    for (uint16_t i = 0; i < len; i++) {",
                             "        uint8_t b = spi_transfer(tx ? tx[i] : 0xFF);",
                             "        if (rx)", "            rx[i] = b;", "    }", "}", ""] + \
            _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── TWI ──
    def twi(self):
        c = self.c
        s = c["twi"]
        fs = funcs_of(c, "twi")
        twbr, pre, real = twi_bitrate(self.f, int(s["freq"])) or (32, 1, 0)
        h = ["void twi_init(void);",
             "/* address: 7 bit; the functions return 0, or -1 on a NACK / bus error"
             + (" / time-out" if s["timeout"] else "") + " */",
             "int twi_write(uint8_t address, const uint8_t *data, uint16_t len, "
             "uint8_t stop);",
             "int twi_read(uint8_t address, uint8_t *data, uint16_t len);",
             "/* writes wlen bytes (a register number), then reads rlen bytes (repeated "
             "start) */",
             "int twi_write_read(uint8_t address, const uint8_t *wdata, uint16_t wlen, "
             "uint8_t *rdata, uint16_t rlen);",
             "void twi_stop(void);"]
        where = ", ".join(f"{FUNCS[f][1].split()[-1]} {p}" for f, p in sorted(fs.items()))
        hdr = _header("twi.h", f"TWI (I2C master; {where}), {fmt_hz(s['freq'])}", h)
        cc = _head("twi.c", "TWI (I2C master)") + \
            ["#include <avr/io.h>", "#include <util/twi.h>", '#include "twi.h"', ""] + \
            _ub("includes", "") + [""]
        go = self.b("TWINT", "TWEN")
        if s["timeout"]:
            cc += ["#define TWI_TIMEOUT 50000UL          /* loops of the wait */", ""]
        cc += ["static int twi_wait(void)", "{"]
        if s["timeout"]:
            cc += ["    uint32_t n = TWI_TIMEOUT;",
                   f"    while (!(TWCR & {self.b('TWINT')}))", "        if (--n == 0)",
                   "            return -1;"]
        else:
            cc += [f"    while (!(TWCR & {self.b('TWINT')}))", "        ;"]
        cc += ["    return 0;", "}", "",
               "void twi_stop(void)", "{", f"    TWCR = {self.b('TWINT', 'TWSTO', 'TWEN')};",
               f"    while (TWCR & {self.b('TWSTO')})", "        ;", "}", "",
               "static int twi_start(uint8_t sla)", "{",
               f"    TWCR = {self.b('TWINT', 'TWSTA', 'TWEN')};",
               "    if (twi_wait() || (TW_STATUS != TW_START && TW_STATUS != TW_REP_START))",
               "        return -1;", "    TWDR = sla;", f"    TWCR = {go};",
               "    if (twi_wait() || (TW_STATUS != TW_MT_SLA_ACK && "
               "TW_STATUS != TW_MR_SLA_ACK))", "        return -1;", "    return 0;", "}", "",
               "void twi_init(void)", "{"]
        if s["pullup"]:
            for p in sorted(fs.values()):
                cc.append(f"    PORT{p[1]} |= _BV({p[2]});   /* {p}: the internal pull-up "
                          "(weak) */")
        ps = TWI_PRESC.index(pre)
        cc += [f"    TWSR = {ps};   /* prescaler {pre} */",
               f"    TWBR = {twbr};   /* SCL = {fmt_hz(self.f)} / (16 + 2 x {twbr} x {pre}) "
               f"= {fmt_hz(real)} */",
               f"    TWCR = {self.b('TWEN')};"] + _ub("init") + ["}", "",
               "int twi_write(uint8_t address, const uint8_t *data, uint16_t len, "
               "uint8_t stop)", "{",
               "    if (twi_start((uint8_t)(address << 1))) {", "        twi_stop();",
               "        return -1;", "    }",
               "    for (uint16_t i = 0; i < len; i++) {", "        TWDR = data[i];",
               f"        TWCR = {go};",
               "        if (twi_wait() || TW_STATUS != TW_MT_DATA_ACK) {",
               "            twi_stop();", "            return -1;", "        }", "    }",
               "    if (stop)", "        twi_stop();", "    return 0;", "}", "",
               "int twi_read(uint8_t address, uint8_t *data, uint16_t len)", "{",
               "    if (len == 0)", "        return 0;",
               "    if (twi_start((uint8_t)((address << 1) | 1))) {", "        twi_stop();",
               "        return -1;", "    }",
               "    for (uint16_t i = 0; i < len; i++) {",
               f"        TWCR = (uint8_t)({go} | (i + 1 < len ? {self.b('TWEA')} : 0));",
               "        if (twi_wait()) {", "            twi_stop();", "            return -1;",
               "        }", "        data[i] = TWDR;", "    }", "    twi_stop();",
               "    return 0;", "}", "",
               "int twi_write_read(uint8_t address, const uint8_t *wdata, uint16_t wlen, "
               "uint8_t *rdata, uint16_t rlen)", "{",
               "    if (twi_write(address, wdata, wlen, 0))", "        return -1;",
               "    return twi_read(address, rdata, rlen);   /* repeated start */", "}", ""] + \
            _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── timers ──
    def timer(self):
        c = self.c
        ns = [n for n in timer_numbers(c) if used(c, f"timer{n}")]
        h, cc, isr = [], [], []
        for n in ns:
            hh, cl, il = self.one_timer(n)
            h += hh
            cc += cl
            isr += il
        h += ["/* every timer above */", "void timer_init(void);"]
        hdr = _header("timer.h", "Timers: " + ", ".join(f"Timer{n}" for n in ns), h)
        out = _head("timer.c", "Timers: " + ", ".join(
            f"Timer{n} {dict(TIMER_MODES)[c[f'timer{n}']['mode']].split(' (')[0].lower()}"
            for n in ns)) + ["#include <avr/io.h>", "#include <avr/interrupt.h>",
                             '#include "timer.h"', ""] + _ub("includes", "") + [""]
        out += cc + ["void timer_init(void)", "{"] + [f"    timer{n}_init();" for n in ns] + \
            ["}", ""] + isr + _ub("functions", "") + [""]
        return hdr, "\n".join(out)

    def one_timer(self, n):
        c = self.c
        t = c[f"timer{n}"]
        T = f"timer{n}"
        bits, chs = timer_def(c, n)
        mode = t["mode"]
        old = timer_old(c, n)
        top = timer_top(c, n)
        fs = funcs_of(c, T)
        cs = timer_cs(c, n)
        ta = top_a(c, n)
        wgm = ({"normal": 0, "pcpwm": 5 if ta else 1, "ctc": 2, "fastpwm": 7 if ta else 3}
               if bits == 8 else {"normal": 0, "ctc": 4, "pcpwm": 10, "fastpwm": 14})[mode]
        pwm = mode in ("fastpwm", "pcpwm")
        chans = timer_chans(c, n)
        com = {}
        for ch, R, fid in chans:
            if fid not in fs:
                continue
            k = t[ch]
            com[ch] = 1 if ta and ch == "a" else (3 if k["inv"] else 2) if pwm else \
                COM[k["out"]]
        # register bits
        wa, wb = [], []                         # WGM bits in A (or TCCRn) / B
        for i in range(4 if bits == 16 else 3):
            if wgm >> i & 1:
                (wb if i >= 2 else wa).append(f"WGM{n}{i}")
        csb = [f"CS{n}{i}" for i in range(3) if cs >> i & 1]
        comb = []
        for ch, R, _ in chans:
            v = com.get(ch, 0)
            comb += [f"COM{n}{R}{i}" for i in range(2) if v >> i & 1]
        hz = timer_freq(c, n, self.f)
        clk = timer_clock_hz(c, n, self.f)
        ctext = (f"T{n} pin, {'rising' if t['presc'] == 'rise' else 'falling'} edge"
                 if clk is None else ("32.768 kHz crystal" if t["async"] else
                                      fmt_hz(self.f)) + f" / {t['presc']}")
        h = [f"/* Timer{n}: {dict(TIMER_MODES)[mode]}, clock {ctext}" +
             (f", {hz:.6g} Hz" if clk else "") + " */",
             f"#define TIMER{n}_TOP {top}U", f"void timer{n}_init(void);"]
        cs_all = self.b(*[f"CS{n}{i}" for i in range(3)])
        creg = f"TCCR{n}" if old else f"TCCR{n}B"
        h += [f"static inline void timer{n}_start(void) {{ {creg} |= {_bv(csb) or '0'}; }}",
              f"static inline void timer{n}_stop(void) {{ {creg} &= (uint8_t)~({cs_all}); }}"]
        ty = "uint16_t" if bits == 16 else "uint8_t"
        if ta:
            h.append(f"/* TOP is OCR{n}A (the PWM frequency); OC{n}A toggles at TOP */")
            h.append(f"static inline void timer{n}_set_top(uint8_t v) {{ OCR{n}A = v; }}")
        for ch, R, fid in chans:
            if ch == "a" and (mode == "ctc" or ta):
                continue
            h.append(f"static inline void timer{n}_set{('_' + ch) if R else ''}({ty} v) "
                     f"{{ OCR{n}{R} = v; }}")
            if pwm:
                h.append(f"static inline void timer{n}_set_duty{('_' + ch) if R else ''}"
                         f"(uint8_t percent) {{ OCR{n}{R} = ({ty})((uint32_t)TIMER{n}_TOP * "
                         "percent / 100U); }")
        if bits == 16 and t["capt"]:
            h.append(f"/* the last captured count (ICR{n}) */")
            h.append(f"extern volatile uint16_t timer{n}_capture;")
        h.append("")
        cc = []
        if bits == 16 and t["capt"]:
            cc += [f"volatile uint16_t timer{n}_capture;", ""]
        cc += [f"void timer{n}_init(void)", "{"]
        if t["async"] and timer_async(c, n):
            cc.append(f"    ASSR = {self.b(f'AS{n}')};   /* the 32.768 kHz crystal at TOSC1 / "
                      "TOSC2 */")
        outs = [fs[fid] for ch, R, fid in chans if fid in fs]
        cc += self.ddr_lines(outs, "compare outputs") if outs else []
        for ch, R, fid in chans:
            if ch == "a" and (mode == "ctc" or ta):
                continue
            if fid in fs or t[ch]["irq"]:
                v = ocr_of(c, n, ch)
                cc.append(f"    OCR{n}{R} = {v};" + (
                    f"   /* {int(t[ch]['duty'])} % */" if pwm else ""))
        if mode == "ctc" or ta:
            cc.append(f"    OCR{n}{'A' if chans[0][1] else ''} = {top};   /* TOP: {hz:.6g} Hz */"
                      if clk else f"    OCR{n}{'A' if chans[0][1] else ''} = {top};   /* TOP */")
        if bits == 16 and pwm:
            cc.append(f"    ICR{n} = {top};   /* TOP" + (f": {hz:.6g} Hz */" if clk else " */"))
        if old:
            reg_bits = wa + comb + csb
            cc.append(f"    TCCR{n} = {self.b(*reg_bits) if reg_bits else '0'};")
        else:
            cc.append(f"    TCCR{n}A = {self.b(*(comb + wa)) if comb + wa else '0'};")
        # interrupts
        mbits = []
        if t["ovf_irq"]:
            mbits.append(f"TOIE{n}")
        for ch, R, fid in chans:
            if t[ch]["irq"]:
                mbits.append(f"OCIE{n}{R}")
        if bits == 16 and t["capt"]:
            mbits.append(f"ICIE{n}" if has_bit(c, f"ICIE{n}") else f"TICIE{n}")
        bybreg = {}
        for mb in mbits:
            bybreg.setdefault(bit(c, mb), []).append(mb)
        if not old:
            bb = wb + csb
            if bits == 16 and t["capt"]:
                bb = ([f"ICES{n}"] if t["capt_edge"] == "rising" else []) + \
                    ([f"ICNC{n}"] if t["capt_noise"] else []) + bb
            cc.append(f"    TCCR{n}B = {self.b(*bb) if bb else '0'};   /* clock {ctext} */")
        for reg, mb in sorted(bybreg.items()):
            cc.append(f"    {reg} |= {self.b(*mb)};")
        if t["async"] and timer_async(c, n):
            ub = [b_ for b_ in _dev(c)["regs"]["ASSR"] if b_.endswith("UB")]
            cc += [f"    while (ASSR & ({self.b(*ub)}))   /* the registers reach the "
                   "asynchronous timer */", "        ;"]
        cc += _ub(f"timer{n}_init") + ["}", ""]
        isr = []
        if t["ovf_irq"]:
            isr += [f"ISR(TIMER{n}_OVF_vect)", "{"] + _ub(f"timer{n}_ovf") + ["}", ""]
        for ch, R, fid in chans:
            if t[ch]["irq"]:
                v = irq(c, f"TIMER{n}_COMP{R}")
                isr += [f"ISR({v})", "{"] + _ub(f"timer{n}_comp{ch if R else ''}") + ["}", ""]
        if bits == 16 and t["capt"]:
            isr += [f"ISR(TIMER{n}_CAPT_vect)", "{", f"    timer{n}_capture = ICR{n};"] + \
                _ub(f"timer{n}_capt") + ["}", ""]
        return h, cc, isr

    # ── ADC ──
    def adc(self):
        c = self.c
        a = c["adc"]
        d = adc_div(c, self.f)
        chans = adc_channels(c)
        ref = int(a["ref"])
        mv = adc_ref_mv(c)
        trig = a["trigger"] if a["trigger"] in dict(adc_triggers(c)) else "single"
        auto = trig != "single"
        temp = a["temp"] and has_temp(c) and not auto
        vcc = a["vcc"] and not auto
        mux = _dev(c)["regs"]["ADMUX"].get("MUX", 0x0F)
        m5 = has_bit(c, "MUX5")
        rb = [f"REFS{i}" for i in range(2) if ref >> i & 1]
        ps = [f"ADPS{i}" for i in range(3) if ADC_DIVS.index(d) + 1 >> i & 1]
        h = [f"#define ADC_CH_{nm} {ch}" for nm, ch in chans] + [
            f"#define ADC_REF_MV {mv}UL   /* {dict(adc_refs(c)).get(ref, '')} */"]
        if temp:
            h += ["#define ADC_CH_TEMP 8   /* the temperature sensor (internal 1.1 V "
                  "reference) */",
                  f"#define ADC_TEMP_MV_25C {ADC_TEMP_MV_25C}   /* typical: about 1 mV per "
                  "degree C */",
                  "#ifndef ADC_TEMP_OFFSET",
                  "#define ADC_TEMP_OFFSET 0   /* calibration: the chips differ by about "
                  "+-10 degrees C */", "#endif"]
        if vcc:
            bg, bmv = adc_bandgap(c)
            h += [f"#define ADC_CH_BANDGAP {bg}", f"#define ADC_BANDGAP_MV {bmv}UL   /* "
                  "typical; measure it once for a better VCC */"]
        h += ["", "void adc_init(void);"]
        if auto:
            ch = int(a["auto_ch"])
            h += [f"/* the last result of ADC{ch} ({dict(adc_triggers(c))[trig].lower()}); "
                  "adc_new is 1 after each conversion (clear it) */",
                  "extern volatile uint16_t adc_value;", "extern volatile uint8_t adc_new;"]
        else:
            h += ["/* one conversion of a channel (0 .. 1023) */",
                  "uint16_t adc_read(uint8_t ch);", "/* the same in mV of the reference */",
                  "uint16_t adc_read_mv(uint8_t ch);"]
            if temp:
                h += ["/* the chip's temperature in degrees C (typical values; "
                      "ADC_TEMP_OFFSET calibrates) */", "int16_t adc_read_temp(void);"]
            if vcc:
                h += ["/* the supply VCC in mV, measured through the bandgap */",
                      "uint16_t adc_read_vcc_mv(void);"]
        what = [f"{nm} (ADC{ch_})" for nm, ch_ in chans] + (["temperature"] if temp else []) \
            + (["VCC"] if vcc else [])
        hdr = _header("adc.h", "ADC: " + ", ".join(what), h)
        cc = _head("adc.c", f"ADC, clock {fmt_hz(self.f / d)} (clock / {d})" + (
            f", {dict(adc_triggers(c))[trig].lower()}" if auto else "")) + \
            ["#include <avr/io.h>"] + (["#include <avr/interrupt.h>"] if auto else []) + \
            ['#include "adc.h"', ""] + _ub("includes", "") + [""]
        if auto:
            ch = int(a["auto_ch"])
            cc += ["volatile uint16_t adc_value;", "volatile uint8_t adc_new;", "",
                   "void adc_init(void)", "{",
                   f"    ADMUX = (uint8_t)({self.b(*rb) if rb else '0'} | "
                   f"{ch & (0x07 if m5 else mux)});   /* reference: "
                   f"{dict(adc_refs(c)).get(ref, '')}, ADC{ch} */"]
            if m5:
                cc.append(f"    ADCSRB {'|= ' if ch >= 8 else '&= (uint8_t)~'}"
                          f"{self.b('MUX5')};")
            if has_bit(c, "ADATE"):
                ts = dict((k_, v_) for k_, v_, _, _ in ADC_TRIGGERS)[trig]
                tb = [f"ADTS{i}" for i in range(3) if ts >> i & 1]
                r = bit(c, "ADTS0")
                cc.append(f"    {r} = (uint8_t)(({r} & (uint8_t)~({self.b('ADTS0', 'ADTS1', 'ADTS2')}"
                          f")) | {self.b(*tb) if tb else '0'});   /* trigger: "
                          f"{dict(adc_triggers(c))[trig].lower()} */")
                go = ["ADEN", "ADATE", "ADIE"] + (["ADSC"] if trig == "free" else []) + ps
            else:
                go = ["ADEN", "ADFR", "ADIE", "ADSC"] + ps
            cc += [f"    ADCSRA = {self.b(*go)};   /* on, clock / {d}, interrupt" +
                   (", the first conversion" if "ADSC" in go else "") + " */"] + \
                _ub("init") + ["}", "", f"ISR({irq(c, 'ADC')})", "{", "    adc_value = ADCW;",
                               "    adc_new = 1;"]
            flag = dict((k_, f_) for k_, _, _, f_ in ADC_TRIGGERS)[trig]
            if flag == "OCF0" and has_bit(c, "OCF0A"):
                flag = "OCF0A"
            own = {"ac": used(c, "ac") and c["ac"]["irq"] != "none",
                   "int0": bool(func_pins(c, "int0")),
                   "t0comp": c["timer0"]["a"]["irq"], "t0ovf": c["timer0"]["ovf_irq"],
                   "t1compb": c["timer1"]["b"]["irq"], "t1ovf": c["timer1"]["ovf_irq"],
                   "t1capt": c["timer1"]["capt"]}.get(trig, True)
            if flag and not own and has_bit(c, flag):
                r = bit(c, flag)
                op = "|=" if r == "ACSR" else "="
                cc.append(f"    {r} {op} {self.b(flag)};   /* clears the trigger's flag: the "
                          "next one starts a conversion */")
            cc += _ub("adc") + ["}", ""]
        else:
            cc += ["void adc_init(void)", "{",
                   f"    ADMUX = {self.b(*rb) if rb else '0'};   /* reference: "
                   f"{dict(adc_refs(c)).get(ref, '')} */",
                   f"    ADCSRA = {self.b('ADEN', *ps)};   /* on, clock / {d} */"] + \
                _ub("init") + ["}", "", "static uint16_t adc_convert(void)", "{",
                               f"    ADCSRA |= {self.b('ADSC')};",
                               f"    while (ADCSRA & {self.b('ADSC')})", "        ;",
                               "    return ADCW;", "}", "",
                               "uint16_t adc_read(uint8_t ch)", "{",
                               f"    ADMUX = (uint8_t)((ADMUX & (uint8_t)~0x{mux:02X}) | "
                               f"(ch & 0x{mux & 0x07 if m5 else mux:02X}));"]
            if m5:
                cc += ["    if (ch & 0x08)",
                       f"        ADCSRB |= {self.b('MUX5')};   /* ADC8 .. ADC15 */", "    else",
                       f"        ADCSRB &= (uint8_t)~{self.b('MUX5')};"]
            cc += ["    return adc_convert();", "}", "",
                   "uint16_t adc_read_mv(uint8_t ch)", "{",
                   "    return (uint16_t)((uint32_t)adc_read(ch) * ADC_REF_MV / 1024UL);", "}",
                   ""]
            if temp:
                r1 = adc_ref_1v1(c)
                tb = [f"REFS{i}" for i in range(2) if r1 >> i & 1]
                cc += ["int16_t adc_read_temp(void)", "{", "    uint8_t admux = ADMUX;",
                       f"    ADMUX = (uint8_t)({self.b(*tb)} | ADC_CH_TEMP);   /* 1.1 V, the "
                       "sensor */",
                       "    adc_convert();                   /* the reference settles */",
                       "    adc_convert();", "    uint16_t raw = adc_convert();",
                       "    ADMUX = admux;",
                       "    int32_t mv = (int32_t)raw * 1100L / 1024L;",
                       "    return (int16_t)(mv - ADC_TEMP_MV_25C + 25 + ADC_TEMP_OFFSET);",
                       "}", ""]
            if vcc:
                ra = adc_ref_avcc(c)
                tb = [f"REFS{i}" for i in range(2) if ra >> i & 1]
                cc += ["uint16_t adc_read_vcc_mv(void)", "{", "    uint8_t admux = ADMUX;"]
                if m5:
                    cc.append(f"    ADCSRB &= (uint8_t)~{self.b('MUX5')};")
                cc += [f"    ADMUX = (uint8_t)({self.b(*tb)} | ADC_CH_BANDGAP);   /* AVCC "
                       "against the bandgap */",
                       "    adc_convert();                   /* the bandgap settles */",
                       "    adc_convert();", "    uint16_t raw = adc_convert();",
                       "    ADMUX = admux;", "    if (raw == 0)", "        return 0;",
                       "    return (uint16_t)(ADC_BANDGAP_MV * 1024UL / raw);", "}", ""]
        cc += _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── external memory ──
    def xmem(self):
        c = self.c
        x = c["xmem"]
        start, end = xmem_start(c), xmem_end(c)
        hb = xmem_high_bits(c)
        h = [f"#define XMEM_START 0x{start:04X}U   /* after the internal SRAM */",
             f"#define XMEM_END 0x{end:04X}U", "#define XMEM_SIZE (XMEM_END - XMEM_START + 1UL)",
             "/* the external memory as bytes: XMEM[0] is at XMEM_START */",
             "#define XMEM ((volatile uint8_t *)XMEM_START)", "",
             "/* the interface on (system_init() calls it first) */", "void xmem_init(void);"]
        hdr = _header("xmem.h", f"External memory 0x{start:04X} - 0x{end:04X} ({hb} high "
                      "address bits)", h, includes=("<stdint.h>",))
        w = int(x["wait"])
        bits = [f"SRW1{i}" for i in range(2) if w >> i & 1]
        bits += [f"XMM{i}" for i in range(3) if int(x["xmm"]) >> i & 1]
        if x["keeper"]:
            bits.append("XMBK")
        regs = {}
        for b_ in bits:
            regs.setdefault(bit(c, b_), []).append(b_)
        cc = _head("xmem.c", f"External memory: AD0..AD7 (port A), A8..A{7 + hb} (port C), "
                   "WR, RD, ALE (port G)" if hb else "External memory: AD0..AD7 (port A), WR, "
                   "RD, ALE (port G)") + \
            ["#include <avr/io.h>"] + (["#include <stdlib.h>"] if x["heap"] else []) + \
            ['#include "xmem.h"', ""] + _ub("includes", "") + ["", "void xmem_init(void)", "{"]
        xb = regs.get("XMCRB", [])
        wt = dict(XMEM_WAITS)[w].lower()
        cc.append(f"    XMCRB = {self.b(*xb) if xb else '0'};   /* XMM {x['xmm']}: {hb} high "
                  "address bits" + (", bus keeper" if x["keeper"] else "") + " */")
        sre = bit(c, "SRE")
        if sre == "XMCRA":
            cc.append(f"    XMCRA = {self.b('SRE', *regs.get('XMCRA', []))};   /* on, wait "
                      f"states: {wt} */")
        else:
            xa = regs.get("XMCRA", [])
            cc += [f"    XMCRA = {self.b(*xa) if xa else '0'};",
                   f"    {sre} |= {self.b('SRE', *regs.get(sre, []))};   /* on, wait states: "
                   f"{wt} */"]
        if x["heap"]:
            cc += ["    __malloc_heap_start = (char *)XMEM_START;   /* malloc() takes the "
                   "external memory */", "    __malloc_heap_end = (char *)XMEM_END;"]
        cc += _ub("init") + ["}", ""] + _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── analog comparator ──
    def ac(self):
        c = self.c
        a = c["ac"]
        bits = []
        if a["pos"] == "bandgap":
            bits.append("ACBG")
        if a["irq"] != "none":
            bits += ["ACIE"] + {"toggle": [], "falling": ["ACIS1"],
                                "rising": ["ACIS1", "ACIS0"]}[a["irq"]]
        h = ["void ac_init(void);", "/* 1: the positive input is above the negative one */",
             f"static inline uint8_t ac_read(void) {{ return (ACSR & {self.b('ACO')}) ? 1 : 0; }}"]
        pos = "the internal bandgap" if a["pos"] == "bandgap" else "AIN0"
        neg = a["neg"].upper()
        hdr = _header("ac.h", f"Analog comparator: {pos} (+) against {neg} (-)", h)
        cc = _head("ac.c", f"Analog comparator: {pos} (+) against {neg} (-)") + \
            ["#include <avr/io.h>", "#include <avr/interrupt.h>", '#include "ac.h"', ""] + \
            _ub("includes", "") + ["", "void ac_init(void)", "{"]
        acme = bit(c, "ACME")
        if a["neg"].startswith("adc"):
            ch = int(a["neg"][3:])
            mux = _dev(c)["regs"]["ADMUX"].get("MUX", 0x0F)
            cc += [f"    ADCSRA &= (uint8_t)~{self.b('ADEN')};   /* the ADC is off: its "
                   "multiplexer gives the negative input */",
                   f"    ADMUX = (uint8_t)((ADMUX & (uint8_t)~0x{mux:02X}) | {ch & 7});"]
            if has_bit(c, "MUX5"):
                cc.append("    ADCSRB " + ("|= " if ch >= 8 else "&= (uint8_t)~") +
                          f"{self.b('MUX5')};")
            cc.append(f"    {acme} |= {self.b('ACME')};")
        else:
            cc.append(f"    {acme} &= (uint8_t)~{self.b('ACME')};   /* AIN1 is the negative "
                      "input */")
        cc += [f"    ACSR = {self.b(*bits) if bits else '0'};"] + _ub("init") + ["}", ""]
        if a["irq"] != "none":
            v = irq(c, "ANA_COMP") or irq(c, "ANALOG_COMP")
            cc += [f"ISR({v})", "{"] + _ub("ac") + ["}", ""]
        cc += _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    def main(self, mods):
        m = _head("main.c", f"{self.dev}") + ["#include <avr/io.h>"] + \
            (["#include <stdio.h>"] if any(self.c[f"usart{n}"]["stdio"]
                                           for n in usart_numbers(self.c)
                                           if f"usart{n}" in mods) else []) + \
            ['#include "system.h"'] + [f'#include "{x}.h"' for x in mods] + [""] + \
            _ub("includes", "") + ["", "int main(void)", "{", "    system_init();"] + \
            _ub("init") + ["", "    for (;;) {"] + _ub("loop", "        ") + ["    }", "}", ""]
        return "\n".join(m)


def generate(cfg, f_cpu=None, lang="c"):
    """{file name: text (LF)} of the code for the settings (C only)."""
    g = _Gen(cfg)
    mods = modules(cfg)
    files = {"board.h": g.board()}
    files["system.h"], files["system.c"] = g.system(mods)
    for m in mods:
        if m.startswith("usart"):
            files[f"{m}.h"], files[f"{m}.c"] = g.usart(m)
        else:
            files[f"{m}.h"], files[f"{m}.c"] = getattr(g, m)()
    files.update(ssd.generate(sys.modules[__name__], cfg, f_cpu or clock_hz(cfg)))
    files.update(nrf.generate(sys.modules[__name__], cfg, f_cpu or clock_hz(cfg)))
    if cfg["system"]["main"]:
        files["main.c"] = g.main(mods)
        if "ssd1306.c" in files:
            files["main.c"] = ssd.add_to_main(files["main.c"])
        if "nrf24.c" in files:
            files["main.c"] = nrf.add_to_main(files["main.c"])
    return files
