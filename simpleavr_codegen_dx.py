"""Code generator for the AVR DA, DB, DD, DU and EB families (AVR128DA64 .. AVR16EB14).

The target is the family and the pin derivative (14, 20, 28, 32, 48 or 64 pins; the 20 and
28 pin parts of the DD, DU and EB also as VQFN, whose pins are numbered differently); the
flash size (AVR128 .. AVR16) comes from the project's device. The chip's pins get a
function: unused, GPIO (with pull-up, inverted input, pin interrupt), a signal of a USART,
SPI, TWI, TCA, TCB, TCD, TCE (with the WEX dead time), TCF, an analog comparator, a
zero-cross detector, a CCL look-up table, an event output or an op amp (AVR DB), an ADC
input, the DAC output, VREFA or the reset pin. What a family has (the AVR DU and EB ADC, the
EB's fixed 20 MHz OSCHF, the crystal oscillator, ...) comes from its io header. A peripheral's pins move together: choosing one of its signals at a pin
selects the PORTMUX route that has the signal there. The pin data comes from the device
packs (simpleavr_codegen_dx_data). generate() turns the settings into C files for avr-libc
(<avr/io.h> of the AVR-Dx / AVR-Ex pack): board.h, system.c/h (clock: OSCHF with auto-tune,
the crystal oscillator, external clock, prescaler, the AVR EB's PLL; watchdog), gpio.c/h,
usartN.c/h, spiN.c/h, twiN.c/h, timer.c/h (TCA with split mode, TCB, TCD, TCE / WEX, TCF
with frequency, 8 bit PWM and NCO), adc.c/h, dac.c/h, ac.c/h, zcd.c/h, ccl.c/h, evsys.c/h,
opamp.c/h, rtc.c/h, usb.c/h (the AVR DU's USB as a serial port, CDC ACM) and, when asked
for, main.c.

The same interface as simpleavr_codegen (the AVR code generator): the window of
simpleavr_codegen_ui works with this module. Code between /* USER CODE BEGIN x */ and
/* USER CODE END x */ stays when the files are generated again; the settings live in
<project>.codegen.json.
"""

import json
import re
import sys

# shared with the AVR code generator (the window uses them through this module too)
from simpleavr_codegen import (GEN_MARK, CONFIG_EXT, _ub, _head, _header,  # noqa: F401
                               fmt_hz, merge_user_code, is_generated, plan, write_files,
                               config_path)
from simpleavr_codegen import KIND_COLORS as _KC
import simpleavr_codegen_dx_data as dd
import simpleavr_codegen_nrf24 as nrf
import simpleavr_codegen_ssd1306 as ssd

KIND_COLORS = dict(_KC, logic="#b39ddb", event="#ffab91")

ARCH = "avrdx"
FAMILY_NAME = {"DA": "AVR DA", "DB": "AVR DB", "DD": "AVR DD", "DU": "AVR DU", "EA": "AVR EA",
               "EB": "AVR EB", "LA": "AVR LA", "SD": "AVR SD"}
TARGETS = tuple((tg, f"{FAMILY_NAME[v[0]]}, {v[4]}") for tg, v in dd.PACKAGES.items())
FLASH_SIZES = tuple(sorted({v[0] for v in dd.DEVICES.values()}, reverse=True))   # KB
F_MAX = 24_000_000
_DEV_RE = re.compile(r"^avr(\d+)(da|db|dd|du|ea|eb|la|sd)(\d+)(s?)$")


# ── devices ──────────────────────────────────────────────────────────────────
def parse_device(device):
    """'AVR64DB48' -> (64, 'DB', 48, False), None for other devices."""
    m = _DEV_RE.match((device or "").lower())
    if not m:
        return None
    fl, fam, n, s = int(m.group(1)), m.group(2).upper(), int(m.group(3)), bool(m.group(4))
    if f"avr{fl}{fam.lower()}{n}" not in dd.DEVICES or (s and fam != "DA"):
        return None                             # no such chip; ...S: AVR DA only
    return fl, fam, n, s


def supported(device):
    return parse_device(device) is not None


def target_of(device):
    p = parse_device(device)
    return f"{p[1].lower()}{p[2]}" if p else None


def device_name(cfg):
    """'AVR64DB48': the target's family and pins with the flash of the project."""
    fam, n = dd.PACKAGES[cfg["target"]][:2]
    return f"AVR{cfg.get('flash', 128)}{fam}{n}" + ("S" if cfg.get("s") else "")


def device_of(target, flash=128, s=False):
    fam, n = dd.PACKAGES[target][:2]
    return f"avr{flash}{fam.lower()}{n}" + ("s" if s else "")


def default_flash(target):
    """The largest flash of the target's chips (KB)."""
    fam, n = dd.PACKAGES[target][:2]
    return max(v[0] for d, v in dd.DEVICES.items() if d.endswith(f"{fam.lower()}{n}"))


def targets_for(device):
    """The pin derivatives of the device's family that exist with its flash size."""
    p = parse_device(device)
    if p is None:
        return []
    fl, fam, _, s = p
    return [(tg, t) for tg, t in TARGETS if dd.PACKAGES[tg][0] == fam and
            parse_device(device_of(tg, fl, s)) is not None]


def family(cfg_or_target):
    tg = cfg_or_target if isinstance(cfg_or_target, str) else cfg_or_target["target"]
    return dd.PACKAGES[tg][0]


def is_db(cfg_or_target):
    return family(cfg_or_target) == "DB"


def _tg(cfg_or_target):
    return cfg_or_target if isinstance(cfg_or_target, str) else cfg_or_target["target"]


def feat(cfg_or_target, key):
    """What the target's registers have (simpleavr_codegen_dx_data.FEATURES)."""
    return dd.FEATURES[_tg(cfg_or_target)][key]


def f_max(cfg_or_target):
    return F_MAX if family(cfg_or_target) in ("DA", "DB", "DD", "DU") else 20_000_000


def device_text(cfg):
    dev = device_of(cfg["target"], cfg.get("flash", 128))
    fl, sram, ee = dd.DEVICES.get(dev, (cfg.get("flash", 128), 0, 0))
    return (f"{device_name(cfg)}: AVR, up to {f_max(cfg) // 1_000_000} MHz, flash {fl} KB, "
            f"RAM {sram} KB, EEPROM {ee} bytes")


# ── pins ─────────────────────────────────────────────────────────────────────
def package(target):
    return dd.PACKAGES[target][3]


def package_kind(target):
    return "dip" if dd.PACKAGES[target][2].startswith("DIP") else "qfp"


def family_pack(cfg_or_target):
    """The device pack of the target's family: 'AVR-Dx_DFP' or 'AVR-Ex_DFP'."""
    return dd.FAMILY_PACK[family(cfg_or_target)]


def is_board(target):
    return False


BOARDS = {}


def board_name(target, pin, default=""):
    return default


def pin_number(target, pin):
    pk = package(target)
    return pk.index(pin) + 1 if pin in pk else None


def is_port_pin(pad):
    return len(pad) == 3 and pad[0] == "P" and pad[1] in "ABCDEFG" and pad[2].isdigit()


def io_pins(target):
    """The port pins of the target, PA0 .. PG7."""
    return sorted(p for p in package(target) if is_port_pin(p))


def ports(target):
    return sorted({p[1] for p in io_pins(target)})


def fixed(target, name):
    """The pad of a pin without a route: 'DAC0_OUT', 'VREF_VREFA', 'CLKCTRL_XTAL32K1', ..."""
    return dd.FIXED[target].get(name)


def reset_pad(target):
    return fixed(target, "RSTCTRL_RESET")


def reset_pin(cfg_or_target):
    return None                                 # no RSTDISBL / ISP note: see pin_notes


POWER_KIND = {"VDD": "vcc", "VDD0": "vcc", "VDD1": "vcc", "VDD2": "vcc", "VDDIO2": "vcc",
              "AVDD": "avcc", "VUSB": "vcc", "GND": "gnd", "GND0": "gnd", "GND1": "gnd",
              "GND2": "gnd", "AGND": "gnd", "UPDI": "reset", "DP": "usb", "DM": "usb"}

LEGEND = (("gnd", "GND"), ("vcc", "VDD, VDDIO2, VUSB"), ("avcc", "AVDD"),
          ("reset", "Reset, UPDI"), ("unused", "Unused"), ("gpio", "GPIO"),
          ("analog", "Analog (ADC, DAC, AC, ZCD, OPAMP)"), ("aref", "VREFA"),
          ("uart", "USART"), ("i2c", "TWI (I2C)"), ("spi", "SPI"),
          ("timer", "Timer (TCA, TCB, TCD, TCE, TCF)"), ("logic", "CCL (logic)"),
          ("event", "Event output"), ("clock", "Clock"), ("usb", "USB (AVR DU)"))

# the instances: the code generator's key and its kind
KINDS = {"USART": "uart", "SPI": "spi", "TWI": "i2c", "TCA": "timer", "TCB": "timer",
         "TCD": "timer", "TCE": "timer", "TCF": "timer", "AC": "analog", "ZCD": "analog",
         "LUT": "logic", "EVOUT": "event", "OP": "analog", "HEART": "event"}
SIGNAL_TEXT = {"TXD": "TX", "RXD": "RX"}
# the signals that switching an instance on takes
DEFAULT_SIGNALS = {"USART": ("TXD", "RXD"), "SPI": ("MOSI", "MISO", "SCK"),
                   "TWI": ("SDA", "SCL")}


def _base(inst):
    """'USART0' -> 'USART', 'EVOUTA' -> 'EVOUT'."""
    return "EVOUT" if inst.startswith("EVOUT") else re.sub(r"\d", "", inst)


ALL_INSTANCES = tuple(sorted({i for v in dd.INSTANCES.values() for i in v},
                             key=lambda s: (re.sub(r"\d", "", s), s)))
ROUTED_INSTANCES = tuple(sorted({i for v in dd.ROUTES.values() for i in v}))
EVOUTS = tuple(i.lower() for i in ROUTED_INSTANCES if i.startswith("EVOUT"))
HEARTS = tuple(i.lower() for i in ROUTED_INSTANCES if i == "HEART")   # the AVR SD's heartbeat
TIMERS = tuple(i.lower() for i in ALL_INSTANCES if i.startswith(("TCA", "TCB", "TCE", "TCF")))
USARTS = tuple(i.lower() for i in ALL_INSTANCES if i.startswith("USART"))
SPIS = tuple(i.lower() for i in ALL_INSTANCES if i.startswith("SPI"))
TWIS = tuple(i.lower() for i in ALL_INSTANCES if i.startswith("TWI"))
TCDS = tuple(i.lower() for i in ALL_INSTANCES if i.startswith("TCD"))
TCES = tuple(i.lower() for i in ALL_INSTANCES if i.startswith("TCE"))
TCFS = tuple(i.lower() for i in ALL_INSTANCES if i.startswith("TCF"))
ACS = tuple(i.lower() for i in ALL_INSTANCES if i.startswith("AC"))
ZCDS = tuple(i.lower() for i in ALL_INSTANCES if i.startswith("ZCD"))
LUTS = tuple(i.lower() for i in ALL_INSTANCES if i.startswith("LUT"))
OPS = tuple(i.lower() for i in ALL_INSTANCES if i.startswith("OP"))

# fid: (menu text, short text, colour kind, peripheral)
FUNCS = {
    "unused": ("Unused", "Unused", "unused", None),
    "gpio_in": ("GPIO input", "Input", "gpio", "gpio"),
    "gpio_out": ("GPIO output", "Output", "gpio", "gpio"),
    "reset": ("Reset (RESET)", "RESET", "reset", None),
    "ain": ("ADC input", "ADC", "analog", "adc"),
    "dac": ("DAC output (DAC0 OUT)", "DAC OUT", "analog", "dac"),
    "vrefa": ("External reference (VREFA)", "VREFA", "aref", "adc"),
    "xtal32k1": ("32.768 kHz crystal (XTAL32K1)", "XTAL32K1", "clock", "system"),
    "xtal32k2": ("32.768 kHz crystal (XTAL32K2)", "XTAL32K2", "clock", "system"),
    "xtalhf1": ("Crystal (XTALHF1)", "XTALHF1", "clock", "system"),
    "xtalhf2": ("Crystal (XTALHF2)", "XTALHF2", "clock", "system"),
    "extclk": ("External clock (EXTCLK)", "EXTCLK", "clock", "system"),
    "clkout": ("Clock output (CLKOUT)", "CLKOUT", "clock", "system"),
}
CLOCK_FUNCS = ("xtal32k1", "xtal32k2", "xtalhf1", "xtalhf2", "extclk", "clkout")
for _i in ROUTED_INSTANCES:
    _sigs = sorted({s for tg in dd.ROUTES for r in dd.ROUTES[tg].get(_i, {}).values()
                    for s in r})
    for _s in _sigs:
        _long = {"OUT": f"{_i} output"}.get(_s, f"{_i} {_s}")
        FUNCS[f"{_i.lower()}_{_s.lower()}"] = (_long, f"{_i} {SIGNAL_TEXT.get(_s, _s)}",
                                               KINDS[_base(_i)], _i.lower())
if "heart_out" in FUNCS:
    FUNCS["heart_out"] = ("Heartbeat output (ERRCTRL HEART, open drain)", "HEART", "event", "heart")
ROUTED = {f: (FUNCS[f][3].upper(), f.split("_", 1)[1].upper()) for f in FUNCS
          if FUNCS[f][3] and FUNCS[f][3].upper() in ROUTED_INSTANCES}
# inputs at fixed pins
FUNCS["ac_in"] = ("Analog comparator input", "AC input", "analog", "ac")
for _z in ZCDS:
    FUNCS[f"{_z}_in"] = (f"{_z.upper()} input (ZCIN, through a resistor)", f"{_z.upper()} IN",
                         "analog", _z)
for _o in OPS:
    for _s, _t in (("inp", "positive input"), ("inn", "negative input"), ("out", "output")):
        FUNCS[f"{_o}_{_s}"] = (f"OPAMP {_o.upper()} {_t}", f"{_o.upper()} {_s.upper()}",
                               "analog", _o)
for _l in LUTS:
    for _k in range(3):
        FUNCS[f"{_l}_in{_k}"] = (f"CCL {_l.upper()} input IN{_k}", f"{_l.upper()} IN{_k}",
                                 "logic", _l)
ANALOG_FUNCS = ("ain", "dac", "vrefa", "ac_in") + tuple(f"{z}_in" for z in ZCDS) + \
    tuple(f"{o}_{x}" for o in OPS for x in ("inp", "inn", "out"))
SENSES = (("none", "No interrupt"), ("both", "Both edges"), ("rising", "Rising edge"),
          ("falling", "Falling edge"), ("low", "Low level"))
ISC = {"none": "PORT_ISC_INTDISABLE_gc", "both": "PORT_ISC_BOTHEDGES_gc",
       "rising": "PORT_ISC_RISING_gc", "falling": "PORT_ISC_FALLING_gc",
       "low": "PORT_ISC_LEVEL_gc"}


def instances(target):
    """The generator's peripheral keys of a target: 'usart0', 'spi0', 'tca0', ..."""
    return [i.lower() for i in dd.INSTANCES[target]]


def has(cfg_or_target, per):
    """The target (or the settings' chip) has the instance ('usart0', 'dac', 'wex0', ...)."""
    tg = _tg(cfg_or_target)
    if per in ("dac", "adc", "usb"):
        per += "0"
    if per not in instances(tg):
        return False
    if isinstance(cfg_or_target, dict):         # the chip with the project's flash
        dev = device_of(tg, cfg_or_target.get("flash", 128))
        return per.upper() not in dd.DEVICE_LESS.get(dev, ())
    return True


def route_order(target, inst):
    """The routes of an instance, the default first."""
    rs = list(dd.ROUTES[target].get(inst.upper(), {}))
    return sorted(rs, key=lambda r: (r != "DEFAULT", r))


def route_pins(target, inst, route):
    """{signal: pad} of a route."""
    return dd.ROUTES[target].get(inst.upper(), {}).get(route, {})


def routes_of(target, fid, pin):
    """The routes that have the function at the pin."""
    inst, sig = ROUTED[fid]
    return [r for r in route_order(target, inst) if route_pins(target, inst, r).get(sig) == pin]


def pin_funcs(target):
    """{pin: [functions besides Unused / GPIO]} of the target's port pins."""
    out = {p: [] for p in io_pins(target)}
    rp = reset_pad(target)
    if rp in out:
        out[rp].append("reset")
    for pad, _ in dd.AIN[target].items():
        if pad in out:
            out[pad].append("ain")
    for key, fid in (("DAC0_OUT", "dac"), ("VREF_VREFA", "vrefa")):
        if fixed(target, key) in out:
            out[fixed(target, key)].append(fid)
    for pad in sorted({p for v in dd.AC_IN[target].values() for p in v.values()}):
        if pad in out:
            out[pad].append("ac_in")
    for z, pad in dd.ZCD_IN[target].items():
        if pad in out:
            out[pad].append(f"{z.lower()}_in")
    for o, pins in dd.OPAMP_PINS[target].items():
        for sig, pad in pins.items():
            if pad in out:
                out[pad].append(f"{o.lower()}_{sig.lower()}")
    for lut, pins in dd.LUT_IN[target].items():
        for sig, pad in pins.items():
            if pad in out:
                out[pad].append(f"{lut.lower()}_{sig.lower()}")
    for inst in dd.ROUTES[target]:
        for route in route_order(target, inst):
            for sig, pad in route_pins(target, inst, route).items():
                fid = f"{inst.lower()}_{sig.lower()}"
                if pad in out and fid not in out[pad]:
                    out[pad].append(fid)
    return out


def clock_pins(target):
    """{function: pad} of the clock pins."""
    out = {}
    for key, fid in (("CLKCTRL_XTAL32K1", "xtal32k1"), ("CLKCTRL_XTAL32K2", "xtal32k2"),
                     ("CLKCTRL_XTALHF1", "xtalhf1"), ("CLKCTRL_XTALHF2", "xtalhf2"),
                     ("CLKCTRL_EXTCLK", "extclk"), ("CLKCTRL_CLKOUT", "clkout")):
        pad = fixed(target, key)
        if pad in io_pins(target):
            out[fid] = pad
    return out


def target_pins(target):
    return io_pins(target)


def pin_functions(target, pin):
    """The functions of the pin's menu (the clock pins follow the System page)."""
    if pin == reset_pad(target):                # PF6: input only (fuse RSTPINCFG)
        return ["reset", "gpio_in"]
    return ["unused", "gpio_in", "gpio_out"] + pin_funcs(target)[pin]


def pin_alt(target, pin):
    parts = []
    for fid in pin_funcs(target)[pin]:
        if fid in ROUTED:
            inst, sig = ROUTED[fid]
            rs = routes_of(target, fid, pin)
            parts.append(f"{inst} {sig} ({'/'.join(rs)})")
        elif fid == "ain":
            parts.append(f"AIN{dd.AIN[target][pin]}")
        elif fid == "ac_in":
            parts.append("/".join(f"{a} {k}" for a, v in dd.AC_IN[target].items()
                                  for k, p in v.items() if p == pin))
        else:
            parts.append(FUNCS[fid][1])
    for fid, pad in clock_pins(target).items():
        if pad == pin:
            parts.append(FUNCS[fid][1])
    return ", ".join(parts) or "GPIO only"


def pin_notes(target):
    """{pin: note} of the target."""
    notes = {}
    rp = reset_pad(target)
    if rp:
        notes[rp] = ("RESET; as GPIO an input only, after the fuse SYSCFG0.RSTPINCFG is set "
                     "to GPIO (programming stays possible through UPDI)")
    if feat(target, "mvio"):
        for p in io_pins(target):
            if p[1] == "C":
                notes[p] = "PORTC is powered from VDDIO2 (multi-voltage I/O, MVIO)"
    d = fixed(target, "DAC0_OUT")
    if d:
        notes[d] = "the DAC output (DAC0 OUT)"
    v = fixed(target, "VREF_VREFA")
    if v:
        notes[v] = "VREFA: an external reference for the ADC and the DAC"
    return notes


def board_notes(target):
    return pin_notes(target)


def func_text(cfg, fid, short=False):
    if fid in ROUTED and not short:
        inst, sig = ROUTED[fid]
        r = cfg["routes"].get(inst.lower(), "DEFAULT")
        return f"{FUNCS[fid][0]} (route {r})"
    return FUNCS[fid][1 if short else 0]


def default_name(target, pin):
    return pin


FUNC_NAME = {"dac": "DAC_OUT", "vrefa": "VREFA", "reset": "RESET"}
FUNC_NAME.update({f: f.upper() for f in FUNCS if f.startswith(("zcd", "op")) or
                  re.match(r"lut\d_in", f)})


def pin_name(cfg, pin):
    """The pin's name in board.h: the user's, else the pin (PA3)."""
    lab = cfg["pins"][pin]["label"].strip()
    if lab:
        return lab
    f = cfg["pins"][pin]["func"]
    if f in ROUTED:
        return f.upper() if not FUNCS[f][3].startswith("tc") else f"{f.upper()}_{pin}"
    return FUNC_NAME.get(f, pin)


def box_text(cfg, pin):
    pc = cfg["pins"][pin]
    f = pc["func"]
    if f == "gpio_in":
        t = "Input" + (", pull-up" if pc["pull"] else "") + (", inverted" if pc["invert"]
                                                               else "") + \
            ("" if pc["sense"] == "none" else ", IRQ " + dict(SENSES)[pc["sense"]].lower())
    elif f == "gpio_out":
        t = "Output" + (", high" if pc["level"] else "") + (", inverted" if pc["invert"]
                                                             else "")
    elif f == "ain":
        t = f"ADC AIN{dd.AIN[cfg['target']][pin]}"
    else:
        t = func_text(cfg, f, True)
    lab = pc["label"].strip()
    return f"{lab}: {t}" if lab and f != "unused" else t


# ── settings ─────────────────────────────────────────────────────────────────
OSCHF_FREQS = (1_000_000, 2_000_000, 3_000_000, 4_000_000, 8_000_000, 12_000_000,
               16_000_000, 20_000_000, 24_000_000)


def oschf_freqs(cfg_or_target):
    """The OSCHF frequencies: FRQSEL 1 .. 24 MHz, the AVR EB's OSCHF is 20 MHz."""
    fs = feat(cfg_or_target, "frqsel")         # FRQSEL steps in MHz; none: 20 MHz (EA, EB, LA)
    return tuple(m * 1_000_000 for m in fs) if fs else (20_000_000,)


def clocks(cfg_or_target):
    """[(key, text)] of the main clocks of the target."""
    return [(k, t) for k, t in CLOCKS if k != "xoschf" or feat(cfg_or_target, "xoschf")]


CLOCKS = (("oschf", "Internal high frequency oscillator (OSCHF)"),
          ("xoschf", "Crystal at XTALHF1 / XTALHF2 (XOSCHF)"),
          ("extclk", "External clock at EXTCLK"),
          ("osc32k", "Internal 32.768 kHz oscillator (OSC32K)"),
          ("xosc32k", "32.768 kHz crystal (XOSC32K)"))
PDIVS = (1, 2, 4, 6, 8, 10, 12, 16, 24, 32, 48, 64)
WDT_PERIODS = (("8CLK", "8 ms"), ("16CLK", "16 ms"), ("32CLK", "32 ms"), ("64CLK", "64 ms"),
               ("128CLK", "128 ms"), ("256CLK", "256 ms"), ("512CLK", "512 ms"),
               ("1KCLK", "1 s"), ("2KCLK", "2 s"), ("4KCLK", "4 s"), ("8KCLK", "8 s"))
UNUSED_MODES = (("keep", "Left as they are (inputs)"), ("pullup", "Inputs with pull-up"),
                ("disable", "Input buffer off (lowest power)"))
BAUDS = (1200, 2400, 4800, 9600, 14400, 19200, 38400, 57600, 115200, 230400, 250000, 460800,
         500000, 921600, 1000000)
SPI_DIVS = (2, 4, 8, 16, 32, 64, 128)
TCA_PRESC = (1, 2, 4, 8, 16, 64, 256, 1024)
TCE_PRESC = TCA_PRESC
TCF_PRESC = (1, 2, 4, 8, 16, 32, 64, 128)
TCF_CLOCKS = (("clkper", "System clock (CLK_PER)"), ("oschf", "OSCHF (20 MHz)"),
              ("osc32k", "Internal 32.768 kHz (OSC32K)"), ("pll", "PLL"))
TCF_PULSES = (1, 2, 4, 8, 16, 32, 64, 128)     # WGPULSE: the high time of an NCO pulse
NCO_BITS = 24                                   # the NCO adds CMP to the 24 bit CNT
PLL_MULS = (8, 16)
PLL_SRCDIVS = (1, 2, 4, 6)
PLL_SOURCES = (("oschf", "OSCHF"), ("extclk", "External clock at EXTCLK"))


def tcf_clocks(cfg_or_target):
    have = feat(cfg_or_target, "tcf_clk")
    return [(k, t) for k, t in TCF_CLOCKS if k.upper() in have]


def has_pll(cfg_or_target):
    """The AVR EB's PLL (8x / 16x of the OSCHF or EXTCLK) for TCF0 and the CCL."""
    return "PLL" in feat(cfg_or_target, "tcf_clk")


def pll_users(cfg):
    """The parts that run from the PLL: ['TCF0', 'LUT1', ...]."""
    if not has_pll(cfg):
        return []
    out = [t.upper() for t in TCFS if has(cfg, t) and used(cfg, t) and
           cfg[t]["clock"] == "pll"]
    return out + [lt.upper() for lt in LUTS if has(cfg, lt) and used(cfg, lt) and
                  cfg[lt]["clock"] == "PLL"]


def pll_input_hz(cfg):
    s = cfg["system"]
    k = cfg["pll"]
    src = s["oschf"] if k["src"] == "oschf" else s["extclk_hz"]
    return src / int(k["srcdiv"])


def pll_hz(cfg):
    k = cfg["pll"]
    return pll_input_hz(cfg) * int(k["mul"]) / int(k["div"])
TCB_CLOCKS = (("div1", "Clock / 1", 1), ("div2", "Clock / 2", 2))
TCB_DIV = {k: d for k, _, d in TCB_CLOCKS}
# TCB modes with an event input (input capture, measurement, time-out, single shot)
TCB_EV_MODES = ("capt", "frq", "pw", "frqpw", "timeout", "single")
TCB_MEASURE = ("capt", "frq", "pw", "frqpw")
WDT_WINDOWS = (("OFF", "Off"),) + tuple(
    (k, f"Closed for {t}") for k, t in (("8CLK", "8 ms"), ("16CLK", "16 ms"), ("32CLK", "32 ms"),
                                        ("64CLK", "64 ms"), ("128CLK", "0.128 s"),
                                        ("256CLK", "0.256 s"), ("512CLK", "0.512 s"),
                                        ("1KCLK", "1 s"), ("2KCLK", "2 s"), ("4KCLK", "4 s"),
                                        ("8KCLK", "8 s")))
VLM_LEVELS = (("OFF", "Off"), ("5ABOVE", "5 % above the BOD level"),
              ("15ABOVE", "15 % above the BOD level"), ("25ABOVE", "25 % above the BOD level"))
VLM_EDGES = (("FALLING", "The supply falls below it"), ("RISING", "The supply rises above it"),
             ("BOTH", "Both"))
SLEEP_MODES = (("idle", "Idle"), ("stdby", "Standby (peripherals with RUNSTDBY run)"),
               ("pdown", "Power-down"))
# the event inputs of TCA / TCE: (EVACTA, EVACTB)
EVACT_A = (("off", "Off"), ("CNT_POSEDGE", "Count the rising edges (not the clock)"),
           ("CNT_ANYEDGE", "Count every edge (not the clock)"),
           ("CNT_HIGHLVL", "Count the clock while the event is high"),
           ("UPDOWN", "Count the clock, down while the event is high"))
EVACT_B = (("off", "Off"), ("RESTART_POSEDGE", "Restart at a rising edge"),
           ("RESTART_ANYEDGE", "Restart at every edge"),
           ("RESTART_HIGHLVL", "Restart (hold at 0) while the event is high"),
           ("UPDOWN", "Count down while the event is high"))
ADC_STARTS = (("soft", "adc_read() (software)"), ("event", "An event (event system)"))
ADC_REFS = (("vdd", "VDD"), ("1v024", "Internal 1.024 V"), ("2v048", "Internal 2.048 V"),
            ("2v500", "Internal 2.500 V"), ("4v096", "Internal 4.096 V"),
            ("vrefa", "VREFA pin"))
REF_MV = {"1v024": 1024, "2v048": 2048, "2v500": 2500, "4v096": 4096}
REF_GC = {"vdd": "VDD", "1v024": "1V024", "2v048": "2V048", "2v500": "2V500",
          "4v096": "4V096", "vrefa": "VREFA"}
ADC_DIVS = (2, 4, 8, 12, 16, 20, 24, 28, 32, 48, 64, 96, 128, 256)
ADC_MAX_HZ = 2_000_000
ADC_ACCUM = (1, 2, 4, 8, 16, 32, 64, 128)
ADC_GAINS = (1, 2, 4, 8, 16)                    # the AVR EB's PGA


def adc_bits(cfg_or_target):
    """The resolutions of the ADC, the highest first: (12, 10), DU (10, 8), EB (12, 8)."""
    return tuple(sorted(feat(cfg_or_target, "adc_bits"), reverse=True))


def adc_accums(cfg_or_target):
    return (1,) + tuple(feat(cfg_or_target, "adc_accum"))


def adc_new(cfg_or_target):
    """The ADC of the AVR DU and EB (COMMAND with MODE, RESULT, CTRLE / CTRLF)."""
    return feat(cfg_or_target, "adc") == "ex"


def adc_gain(cfg):
    return int(cfg["adc"].get("gain", 1)) if feat(cfg, "adc_pga") else 1
USB_TEST_VID, USB_TEST_PID = 0x1209, 0x0001   # pid.codes' test IDs: for the desk only
# the AVR SD's error controller: (channel name, text, CRITICAL recommended); ESF bit = index
ERR_CHANNELS = (
    ("VREGFAIL", "Regulator over / under voltage (SLPCTRL)", True),
    ("BUSERR", "Bus error, data bus parity (CPU)", True),
    ("RAM2", "RAM ECC multi-bit / comparator error (RAMCTRL)", True),
    ("FLASH2", "Flash ECC double-bit / comparator error (NVMCTRL)", True),
    ("OPC", "Illegal opcode, instruction bus parity (CPU)", True),
    ("SPLIM", "Stack pointer limit (CPU)", False),
    ("RAM1", "RAM ECC single-bit error, corrected (RAMCTRL)", False),
    ("FLASH1", "Flash ECC single-bit error, corrected (NVMCTRL)", False),
    ("VREGWARN", "Regulator monitor warnings, aborted sleep (SLPCTRL)", False),
    ("CFD0", "Clock failure detection 0 (CLKCTRL)", False),
    ("CFD1", "Clock failure detection 1 (CLKCTRL)", False),
    ("CFM0", "Clock frequency measurement 0 (CLKCTRL)", False),
    ("CFM1", "Clock frequency measurement 1 (CLKCTRL)", False),
    ("SWDT", "Synchronous watchdog (SWDT)", True),
    ("EEPROM", "EEPROM ECC error (NVMCTRL)", False),
    ("EVSYS0", "Event system input 0 (user ERRCTRL0)", False),
    ("EVSYS1", "Event system input 1 (user ERRCTRL1)", False))
ERR_LEVELS = (("CRITICAL", "Critical: reset (FAULT)"),
              ("NONCRITICAL", "Noncritical: interrupt (ALARM)"),
              ("NOTIFICATION", "Notification: flag only"))
SWDT_MODES = (("clock", "Counts clock cycles (CLK_PER)"),
              ("instruction", "Counts executed instructions"))
SWDT_MAX = 0xFFFFFF                             # the 24 bit counter
SWDT_WINDOW_MAX = 0xFFFF                        # the 16 bit window
USB_VUSB = (("reg", "USB regulator (VDD 5 V)"), ("vdd", "At VDD (3.3 V)"))
RTC_PERIODS = tuple((n, f"{n} cycles" + (f" ({n * 1000 / 32768:.4g} ms)" if n < 32768 else
                                          " (1 s)")) for n in (4, 8, 16, 32, 64, 128, 256,
                                                              512, 1024, 2048, 4096, 8192,
                                                              16384, 32768))


USART_MODES = (("async", "Asynchronous (UART)"),
               ("rs485", "RS-485: XDIR drives the transceiver"),
               ("onewire", "One-wire / half duplex on TXD (open drain, loop-back)"),
               ("sync", "Synchronous host: clock at XCK"),
               ("mspi", "SPI host (MSPI): SCK at XCK, MOSI at TXD, MISO at RXD"))
AC_WIN_IRQS = (("none", "No interrupt"), ("INSIDE", "Comes inside"),
               ("OUTSIDE", "Goes outside"), ("ABOVE", "Goes above"), ("BELOW", "Goes below"))
RTC_PRESC = (1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 1024, 2048, 4096, 8192, 16384, 32768)
RTC_EVDIVS = (("OFF", "Off"),) + tuple((f"DIV{d}", f"32768 Hz / {d} ({32768 / d:g} Hz)")
                                       for d in (4, 8, 16, 32, 64, 128, 256, 512, 1024, 2048,
                                                 4096, 8192, 16384, 32768))


def _usart_defaults():
    return {"baud": 115200, "bits": 8, "parity": "none", "stop": 1, "clk2x": False,
            "rx_irq": True, "rx_buf": 64, "stdio": False, "rx_pull": True, "mode": "async",
            "spi_mode": 0, "order": "msb"}


def ac_window_partner(cfg, a):
    """The AC above ACn in a window (ACn+1), or None when the chip has no window there."""
    b = f"ac{int(a[2]) + 1}"
    if feat(cfg, "ac_int") != "AC_INTMODE_NORMAL_" or b not in ACS or not has(cfg, b):
        return None
    return b


def ac_window_on(cfg, a):
    b = ac_window_partner(cfg, a)
    return bool(b and cfg[a]["window"] and used(cfg, a) and used(cfg, b))


def rtc_evgen_used(cfg):
    """AVR DU / EB: the PIT event outputs (RTC.PITEVGENCTRLA) that are set."""
    return feat(cfg, "evgen") is not None and any(x != "OFF" for x in cfg["rtc"]["evgen"])


def rtc_pit_events(cfg):
    """An event channel takes a PIT generator (the PIT must run)."""
    return any(g.startswith(("RTC_PIT", "RTC_EVGEN")) for _, g, _ in evsys_used(cfg))


def usart_sync_baud(f, baud):
    """Synchronous / MSPI: (BAUD register, real rate) or None; rate = f / (2 * (BAUD >> 6))."""
    if baud <= 0:
        return None
    n = max(1, round(f / (2 * baud)))
    if n > 1023:
        return None
    return n << 6, f / (2 * n)


def _timer_defaults(t):
    if t.startswith("tca"):
        return {"on": False, "mode": "pwm", "presc": 1, "period": 23999, "hperiod": 255,
                "duty": [50] * 6, "irq": False, "evact_a": "off", "ev_ch_a": 0,
                "evact_b": "off", "ev_ch_b": 1}
    if t.startswith("tcd"):
        return {"on": False, "clock": "clkper", "cntpres": 1, "syncpres": 1, "period": 2399,
                "outputs": "independent", "duty_a": 50, "duty_b": 50, "dead": 0,
                "irq": False}
    if t.startswith("tce"):
        return {"on": False, "mode": "pwm", "presc": 1, "period": 19999, "duty": [50] * 4,
                "irq": False, "dti": False, "dead_ls": 4, "dead_hs": 4, "evact_a": "off",
                "ev_ch_a": 0, "evact_b": "off", "ev_ch_b": 1}
    if t.startswith("tcf"):
        return {"on": False, "mode": "frq", "clock": "clkper", "presc": 1, "period": 9999,
                "irq": False, "duty": [50, 50], "pulse": 1}
    return {"on": False, "mode": "pwm8", "clock": "div2", "period": 255, "duty": 50,
            "irq": False, "ev_ch": 0, "edge": False, "filter": False}


def default_config(target="da28", flash=128, s=False):
    pins = {p: {"func": "unused", "label": "", "pull": False, "invert": False, "level": 0,
                "sense": "none"} for p in io_pins(target)}
    if reset_pad(target) in pins:
        pins[reset_pad(target)]["func"] = "reset"
    cfg = {
        "version": 1, "arch": ARCH, "target": target, "flash": flash, "s": s, "pins": pins,
        "project_device": "",
        "system": {"clock": "oschf", "oschf": 24_000_000, "autotune": False,
                   "xtal_hz": 16_000_000, "extclk_hz": 16_000_000, "pdiv": 1,
                   "f_cpu": 24_000_000, "wdt": "off", "wdt_period": "1KCLK",
                   "clkout": False, "unused": "disable", "sei": True, "main": True,
                   "vdd_mv": 3300, "sleep": "idle", "reset_flags": False,
                   "wdt_window": "OFF", "vlm": "OFF", "vlm_edge": "FALLING", "irq_hi": "",
                   "irq_rr": False, "crc": False, "mvio_irq": False},
        "routes": {i.lower(): route_order(target, i)[0] for i in dd.ROUTES[target]},
        "adc": {"ref": "vdd", "aref_mv": 2500, "res": adc_bits(target)[0], "samplen": 0,
                "accum": 1, "temp": False, "gain": 1, "start": "soft", "ev_ch": 0,
                "ev_in": "", "adc1": False},
        "dac": {"ref": "vdd"},
        "nvm": {"on": False},
        "rtc": {"on": False, "clock": "osc32k", "period": 1024, "irq": True, "pit": True,
                "cnt": False, "presc": 32, "per": 1023, "cmp": 512, "ovf_irq": True,
                "cmp_irq": False, "evgen": ["OFF", "OFF"]},
        "pll": {"src": "oschf", "srcdiv": 1, "mul": 8, "div": 2},   # AVR EB
        "usb": {"on": False, "stdio": False, "vid": USB_TEST_VID, "pid": USB_TEST_PID,
                "manufacturer": "SimpleAVR", "product": "AVR DU serial", "serial": "",
                "power_ma": 100, "sof_tune": True, "vusb": "reg"},   # AVR DU
        "acref": {"ref": "2v048"},              # VREF.ACREF: the DACREF of the comparators
        "ccl": {"seq": ["DISABLE"] * 3},        # the sequencers of LUT0/1, 2/3, 4/5
        "evsys": {"ch": [{"gen": "OFF", "users": ["OFF"] * 3} for _ in range(10)]},
        # AVR SD: the error controller, the synchronous watchdog
        "safety": {"on": True, "timeout": 255, "inttype": "int",
                   "levels": ["CRITICAL" if k else "NONCRITICAL" for _, _, k in ERR_CHANNELS],
                   "float": [bool(k) for _, _, k in ERR_CHANNELS],
                   "swdt": False, "swdt_mode": "clock", "swdt_reset": 200_000,
                   "swdt_window": SWDT_WINDOW_MAX, "swdt_lock": False},
    }
    for i in ALL_INSTANCES_LOWER:              # all: the pages read them on any target
        if i.startswith("usart"):
            cfg[i] = _usart_defaults()
        elif i.startswith("spi"):
            cfg[i] = {"mode": 0, "order": "msb", "div": 4, "role": "host", "reply": 0xFF,
                      "rx_buf": 32}
        elif i.startswith("twi"):
            cfg[i] = {"freq": 100_000, "pullup": False, "timeout": True, "role": "host",
                      "address": 0x40, "regs": 16}
        elif i.startswith("tc"):
            cfg[i] = _timer_defaults(i)
        elif i.startswith("ac"):
            cfg[i] = {"on": False, "pos": "AINP0", "neg": "DACREF", "dacref_mv": 1024,
                      "hyst": "NONE", "invert": False, "irq": "none", "window": False,
                      "win_irq": "none"}
        elif i.startswith("zcd"):
            cfg[i] = {"on": False, "invert": False, "irq": "none"}
        elif i.startswith("lut"):
            cfg[i] = {"on": False, "truth": 0x00, "in": ["MASK"] * 3, "filter": "DISABLE",
                      "edge": False, "clock": "CLKPER", "irq": "none"}
        elif i.startswith("op"):
            cfg[i] = {"on": False, "mode": "follower", "pos": "inp", "gain": 3}
    set_clock(cfg)
    cfg["ssd1306"] = ssd.defaults()
    cfg["nrf24"] = nrf.defaults()
    return cfg


def _merge(base, over):
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        elif k in base:
            base[k] = v


def load_config(path, target="da28", flash=128, s=False):
    cfg = default_config(target, flash, s)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return cfg
    if not isinstance(data, dict) or data.get("arch") != ARCH:
        return cfg                              # the settings of another chip
    if data.get("target") in dd.PACKAGES and data["target"] != target and \
            dd.PACKAGES[data["target"]][0] == dd.PACKAGES[target][0]:
        cfg = default_config(data["target"], flash, s)  # another pin derivative
    for p in cfg["pins"]:
        cfg["pins"][p]["func"] = "unused"
    _merge(cfg, {k: v for k, v in data.items() if k not in ("target", "flash", "s")})
    tg = cfg["target"]
    for i in list(cfg["routes"]):
        if cfg["routes"][i] not in route_order(tg, i):
            cfg["routes"][i] = route_order(tg, i)[0]
    for p, pc in cfg["pins"].items():           # functions this pin does not have
        f = pc["func"]
        if f in CLOCK_FUNCS:
            continue
        if f not in pin_functions(tg, p) or \
                (f in ROUTED and route_pins(tg, ROUTED[f][0], cfg["routes"][ROUTED[f][0].lower()])
                 .get(ROUTED[f][1]) != p):
            pc["func"] = "unused"
    for t in TIMERS:
        n = 6 if t.startswith("tca") else 4 if t.startswith("tce") else 0
        if n and t in cfg:
            d = list(cfg[t]["duty"])[:n]
            cfg[t]["duty"] = d + [50] * (n - len(d))
    ch = list(cfg["evsys"]["ch"])[:10]
    cfg["evsys"]["ch"] = [dict({"gen": "OFF", "users": ["OFF"] * 3}, **x) for x in ch] + \
        [{"gen": "OFF", "users": ["OFF"] * 3} for _ in range(10 - len(ch))]
    for x in cfg["evsys"]["ch"]:
        x["users"] = (list(x["users"]) + ["OFF"] * 3)[:3]
    for lut in LUTS:
        cfg[lut]["in"] = (list(cfg[lut]["in"]) + ["MASK"] * 3)[:3]
    cfg["rtc"]["evgen"] = (list(cfg["rtc"]["evgen"]) + ["OFF"] * 2)[:2]
    set_clock(cfg)
    return cfg


def save_config(path, cfg):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=1)


def retarget(cfg, target):
    """The settings for another pin derivative: the pins both have keep their function
    when the new one has it there (with the same route), the rest of the settings stay."""
    new = default_config(target, cfg.get("flash", 128), cfg.get("s", False))
    for k, v in cfg.items():
        if k in ("pins", "target", "routes", "arch"):
            continue
        new[k] = v
    for i, r in cfg["routes"].items():
        if i in new["routes"] and r in route_order(target, i):
            new["routes"][i] = r
    funcs = pin_funcs(target)
    for p, pc in cfg["pins"].items():
        f = pc["func"]
        if p not in new["pins"] or f == "unused" or f in CLOCK_FUNCS:
            continue
        if f in ("gpio_in", "gpio_out") or (f in funcs[p] and (
                f not in ROUTED or route_pins(target, ROUTED[f][0],
                                              new["routes"][ROUTED[f][0].lower()])
                .get(ROUTED[f][1]) == p)):
            new["pins"][p] = dict(pc)
    set_clock(new)
    return new


ALL_INSTANCES_LOWER = tuple(i.lower() for i in ALL_INSTANCES)


def source_hz(cfg):
    s = cfg["system"]
    return {"oschf": s["oschf"], "xoschf": s["xtal_hz"], "extclk": s["extclk_hz"],
            "osc32k": 32768, "xosc32k": 32768}[s["clock"]]


def uses_xosc32k(cfg):
    s = cfg["system"]
    return s["clock"] == "xosc32k" or (s["clock"] == "oschf" and s["autotune"]) or \
        (cfg["rtc"]["on"] and cfg["rtc"]["clock"] == "xosc32k")


def set_clock(cfg):
    """F_CPU from the clock settings; the clock pins follow them. Returns the changed pins."""
    s = cfg["system"]
    tg = cfg["target"]
    if s["clock"] == "xoschf" and not feat(tg, "xoschf"):
        s["clock"] = "oschf"
    if s["oschf"] not in oschf_freqs(tg):
        s["oschf"] = oschf_freqs(tg)[-1]
    if int(s["pdiv"]) not in PDIVS:
        s["pdiv"] = 1
    a = cfg["adc"]                              # settings of another family's ADC
    if int(a["res"]) not in adc_bits(tg):
        a["res"] = adc_bits(tg)[0]
    if int(a["accum"]) not in adc_accums(tg):
        a["accum"] = 1
    s["f_cpu"] = int(round(source_hz(cfg) / int(s["pdiv"])))
    want = {}
    cp = clock_pins(tg)
    if uses_xosc32k(cfg):
        want.update({f: cp[f] for f in ("xtal32k1", "xtal32k2") if f in cp})
    if s["clock"] == "xoschf":
        want.update({f: cp[f] for f in ("xtalhf1", "xtalhf2") if f in cp})
    if (s["clock"] == "extclk" or pll_extclk(cfg)) and "extclk" in cp:
        want["extclk"] = cp["extclk"]
    if s["clkout"] and "clkout" in cp:
        want["clkout"] = cp["clkout"]
    changed = set()
    for p, pc in cfg["pins"].items():
        if pc["func"] in CLOCK_FUNCS and want.get(pc["func"]) != p:
            pc["func"] = "unused"
            changed.add(p)
    for f, p in want.items():
        if cfg["pins"][p]["func"] != f:
            _release(cfg, p)
            cfg["pins"][p]["func"] = f
            changed.add(p)
    return changed


def pll_extclk(cfg):
    """The PLL runs from EXTCLK (its pin is then taken)."""
    return "pll" in cfg and cfg["pll"]["src"] == "extclk" and bool(pll_users(cfg))


def _release(cfg, pin):
    cfg["pins"][pin]["func"] = "unused"


# ── who uses what ────────────────────────────────────────────────────────────
def modules(cfg, lang="c"):
    out = ["gpio"]
    for i in USARTS + SPIS + TWIS:
        if used(cfg, i):
            out.append(i)
    if any(used(cfg, t) for t in TIMERS + TCDS if has(cfg, t)):
        out.append("timer")
    for m in ("adc", "dac", "rtc", "ac", "zcd", "ccl", "evsys", "opamp", "usb", "nvm", "safety"):
        if used(cfg, m):
            out.append(m)
    return out


MODULES = ("gpio",) + USARTS + SPIS + TWIS + ("timer", "adc", "dac", "rtc", "ac", "zcd", "ccl",
                                              "evsys", "opamp", "usb", "nvm", "safety")
GROUPS = {"ac": ACS, "zcd": ZCDS, "ccl": LUTS, "opamp": OPS}


def func_pins(cfg, fid):
    return [p for p in io_pins(cfg["target"]) if cfg["pins"][p]["func"] == fid]


def func_pin(cfg, fid):
    """The pin of a function: its pin when assigned, else its pin in the current route."""
    ps = func_pins(cfg, fid)
    if ps:
        return ps[0]
    if fid in ROUTED:
        inst, sig = ROUTED[fid]
        return route_pins(cfg["target"], inst, cfg["routes"].get(inst.lower())).get(sig)
    for p, fs in pin_funcs(cfg["target"]).items():
        if fid in fs:
            return p
    return None


def funcs_of(cfg, per):
    """{fid: pin} of the assigned pins of a peripheral."""
    return {cfg["pins"][p]["func"]: p for p in io_pins(cfg["target"])
            if FUNCS[cfg["pins"][p]["func"]][3] == per}


def pins_of(cfg, per):
    return [p for p in io_pins(cfg["target"]) if FUNCS[cfg["pins"][p]["func"]][3] == per]


def ev_implied(cfg):
    """[(channel, user)]: the event inputs set on the pages of the users (TCB capture,
    TCA / TCE event actions, ADC start)."""
    out = []
    for t in TIMERS:
        if not (has(cfg, t) and used(cfg, t)):
            continue
        k = cfg[t]
        if t.startswith("tcb") and k["mode"] in TCB_EV_MODES:
            out.append((int(k["ev_ch"]), f"{t.upper()}CAPT"))
        if t.startswith(("tca", "tce")) and k["mode"] != "split":
            if k["evact_a"] != "off":
                out.append((int(k["ev_ch_a"]), f"{t.upper()}CNTA"))
            if k["evact_b"] != "off":
                out.append((int(k["ev_ch_b"]), f"{t.upper()}CNTB"))
    if used(cfg, "adc") and cfg["adc"]["start"] == "event":
        out.append((int(cfg["adc"]["ev_ch"]), "ADC0START"))
    return out


def evsys_used(cfg):
    """The channels in use: [(n, generator, [users])], with the users the pages of the
    peripherals set (ev_implied)."""
    out = []
    extra = {}
    for n, u in ev_implied(cfg):
        extra.setdefault(n, []).append(u)
    for n, ch in enumerate(cfg["evsys"]["ch"][:ev_channels(cfg)]):
        us = list(dict.fromkeys([u for u in ch["users"] if u != "OFF"] + extra.get(n, [])))
        if ch["gen"] != "OFF" or us:
            out.append((n, ch["gen"], us))
    return out


def ev_channels(cfg_or_target):
    tg = cfg_or_target if isinstance(cfg_or_target, str) else cfg_or_target["target"]
    return len(dd.EV_GENS[tg])


def ev_generators(target, n):
    """[(value, text)] of the generators of channel n: OFF, the peripherals, the pins."""
    out = [("OFF", "Off")] + [(g, g.replace("_", " ")) for g in dd.EV_GENS[target][n]]
    for port in dd.EV_PORTS[target][n]:
        for p in io_pins(target):
            if p[1] == port[4]:
                out.append((f"{port}_PIN{p[2]}", f"Pin {p}"))
    return out


def ev_pin_slots(cfg):
    """AVR DU / EB: {pin generator 'PORTx_PINn': its EVGEN slot 0 / 1 of PORTx} (two per port;
    a third pin of a port gets no slot)."""
    out, per = {}, {}
    for _, gen, _ in evsys_used(cfg):
        if gen.startswith("PORT") and "_PIN" in gen and gen not in out:
            k = per.setdefault(gen[:5], 0)
            per[gen[:5]] = k + 1
            if k < 2:
                out[gen] = k
    return out


def ev_users(target):
    return [("OFF", "-")] + [(u, u) for u in dd.EV_USERS[target]]


def ev_user_channel(cfg, user):
    for n, ch in enumerate(cfg["evsys"]["ch"][:ev_channels(cfg)]):
        if user in ch["users"]:
            return n
    return None


def used(cfg, per):
    if per in ("system", "gpio"):
        return True
    if per in GROUPS:
        return any(used(cfg, i) for i in GROUPS[per] if has(cfg, i))
    if per == "evsys":
        return bool(evsys_used(cfg))
    if per in EVOUTS + HEARTS:
        return bool(pins_of(cfg, per))
    if per == "safety":
        sf = cfg["safety"]
        return bool(feat(cfg, "safety")) and (sf["on"] or sf["swdt"] or used(cfg, "heart"))
    if per in ALL_INSTANCES_LOWER and not has(cfg, per):
        return False
    if per in TIMERS + TCDS + ACS + ZCDS + LUTS + OPS:
        return bool(cfg[per]["on"]) or bool(pins_of(cfg, per))
    if per in ALL_INSTANCES_LOWER:
        return bool(pins_of(cfg, per))
    if per == "adc":
        return bool(func_pins(cfg, "ain")) or cfg["adc"]["temp"]
    if per == "dac":
        return bool(func_pins(cfg, "dac")) or any(
            has(cfg, o) and cfg[o]["on"] and cfg[o]["pos"] == "dac" for o in OPS)
    if per == "rtc":
        return bool(cfg["rtc"]["on"])
    if per == "nvm":
        return bool(cfg["nvm"]["on"])
    if per == "usb":
        return has(cfg, "usb") and bool(cfg["usb"]["on"])
    if per == "ssd1306":
        return ssd.used(cfg)
    if per == "nrf24":
        return nrf.used(cfg)
    return False


def assign(cfg, pin, fid):
    """Give a pin a function. A signal of another route moves the instance's other pins to
    that route (where they are free). Returns the set of pins that changed."""
    tg = cfg["target"]
    pc = cfg["pins"][pin]
    if fid not in pin_functions(tg, pin):
        return set()
    changed = {pin} if pc["func"] != fid else set()
    pc["func"] = fid
    if fid not in ROUTED:
        return changed
    inst, sig = ROUTED[fid]
    key = inst.lower()
    cur = cfg["routes"][key]
    if route_pins(tg, inst, cur).get(sig) == pin:
        return changed
    new = routes_of(tg, fid, pin)[0]
    cfg["routes"][key] = new
    for p in io_pins(tg):
        f = cfg["pins"][p]["func"]
        if p == pin or f not in ROUTED or ROUTED[f][0] != inst:
            continue
        cfg["pins"][p]["func"] = "unused"
        changed.add(p)
        np = route_pins(tg, inst, new).get(ROUTED[f][1])
        if np and np != pin and cfg["pins"][np]["func"] == "unused":
            cfg["pins"][np]["func"] = f
            changed.add(np)
    return changed


def switch(cfg, per, on):
    """Turn a peripheral on (takes its pins of the current route when they are free) or off
    (frees them). Returns (changed pins, ['pin (function)' that were busy])."""
    changed, busy = set(), []
    tg = cfg["target"]
    if per in TIMERS + TCDS + ACS + ZCDS + LUTS + OPS:
        cfg[per]["on"] = on
        if on:
            return claim(cfg, per)
        for p in pins_of(cfg, per):
            changed |= assign(cfg, p, "unused")
        if per in ACS:
            changed |= claim(cfg, per)[0]       # its inputs, unless another AC uses them
        return changed, busy
    if per == "rtc":
        cfg["rtc"]["on"] = on
        return set_clock(cfg), busy
    if per == "nvm":
        cfg["nvm"]["on"] = on
        return set(), busy
    if per == "usb":                            # DP / DM / VUSB are its own pads
        cfg["usb"]["on"] = on
        return set(), busy
    if on:
        if per == "dac":
            sigs = [("dac", fixed(tg, "DAC0_OUT"))]
        else:
            inst = per.upper()
            rp = route_pins(tg, inst, cfg["routes"][per])
            sigs = [(f"{per}_{s.lower()}", rp[s])
                    for s in DEFAULT_SIGNALS.get(_base(inst), ()) if s in rp]
        for fid, p in sigs:
            if p is None or p not in cfg["pins"]:
                continue
            cur = cfg["pins"][p]["func"]
            if cur == fid:
                continue
            if cur == "unused":
                changed |= assign(cfg, p, fid)
            else:
                busy.append(f"{p} ({func_text(cfg, cur, True)})")
    else:
        for p in pins_of(cfg, per):
            changed |= assign(cfg, p, "unused")
    return changed, busy


def needed_pins(cfg, per):
    """{pin: function} that an analog / logic peripheral needs for its settings."""
    tg = cfg["target"]
    k = cfg.get(per, {})
    out = {}
    if per in ACS:
        ins = dd.AC_IN[tg].get(per.upper(), {})
        for key in ("pos", "neg"):
            pad = ins.get(k[key])
            if pad and not cfg["pins"][pad]["func"] in ANALOG_FUNCS:
                out[pad] = "ac_in"
    elif per in ZCDS:
        pad = dd.ZCD_IN[tg].get(per.upper())
        if pad:
            out[pad] = f"{per}_in"
    elif per in OPS:
        pins = dd.OPAMP_PINS[tg].get(per.upper(), {})
        want = ["OUT"] + (["INP"] if k["pos"] == "inp" else []) + \
            (["INN"] if k["mode"] == "external" else [])
        out.update({pins[w]: f"{per}_{w.lower()}" for w in want if w in pins})
    elif per in LUTS:
        pins = dd.LUT_IN[tg].get(per.upper(), {})
        for n, src in enumerate(k["in"]):
            if src == f"IN{n}" and f"IN{n}" in pins:
                out[pins[f"IN{n}"]] = f"{per}_in{n}"
    return out


def claim(cfg, per):
    """Give the pins a peripheral needs their function where they are free. Returns
    (changed pins, ['pin (function)' that were busy])."""
    changed, busy = set(), []
    tg = cfg["target"]
    if per in ACS:                              # inputs no comparator uses any more
        keep = {dd.AC_IN[tg].get(a.upper(), {}).get(cfg[a][k]) for a in ACS
                if has(cfg, a) and cfg[a]["on"] for k in ("pos", "neg")}
        for p in func_pins(cfg, "ac_in"):
            if p not in keep:
                changed |= assign(cfg, p, "unused")
    elif per in OPS + LUTS + ZCDS:
        need = needed_pins(cfg, per)
        for p in pins_of(cfg, per):
            if cfg["pins"][p]["func"] not in ROUTED and need.get(p) != cfg["pins"][p]["func"]:
                changed |= assign(cfg, p, "unused")
    if not cfg[per]["on"]:
        return changed, busy
    for p, fid in needed_pins(cfg, per).items():
        cur = cfg["pins"][p]["func"]
        if cur == fid:
            continue
        if cur == "unused":
            changed |= assign(cfg, p, fid)
        else:
            busy.append(f"{p} ({func_text(cfg, cur, True)})")
    return changed, busy


def ac_input_text(cfg, ac, key):
    """[(value, text)] of an AC's positive (key 'pos') or negative ('neg') inputs."""
    ins = dd.AC_IN[cfg["target"]].get(ac.upper(), {})
    pre = "AINP" if key == "pos" else "AINN"
    out = [(k, f"{k} ({p})") for k, p in sorted(ins.items()) if k.startswith(pre)]
    if key == "neg":
        out.append(("DACREF", "DACREF (internal reference)"))
    return out


def route_text(target, per, route):
    """'ALT1: TX PA4, RX PA5' (the signals the generator uses)."""
    rp = route_pins(target, per.upper(), route)
    order = ("TXD", "RXD", "MOSI", "MISO", "SCK", "SDA", "SCL", "WO", "WO0", "WO1", "WO2",
             "WO3", "WO4", "WO5", "WOA", "WOB", "WOC", "WOD", "OUT")
    return f"{route}: " + ", ".join(
        f"{SIGNAL_TEXT.get(sg, sg)} {p}" for sg, p in
        sorted(rp.items(), key=lambda x: order.index(x[0]) if x[0] in order else 99))


def set_route(cfg, per, route):
    """Move an instance to another route: its assigned signals go to the pins of the new
    route (where they are free). Returns (changed pins, ['pin (function)' that were busy])."""
    tg = cfg["target"]
    inst = per.upper()
    if route not in route_order(tg, inst) or cfg["routes"].get(per) == route:
        return set(), []
    old = {f: p for f, p in funcs_of(cfg, per).items() if f in ROUTED}
    cfg["routes"][per] = route
    changed, busy = set(), []
    for fid, p in old.items():
        cfg["pins"][p]["func"] = "unused"
        changed.add(p)
    for fid in old:
        np = route_pins(tg, inst, route).get(ROUTED[fid][1])
        if not np or np not in cfg["pins"]:
            continue
        cur = cfg["pins"][np]["func"]
        if cur == "unused":
            cfg["pins"][np]["func"] = fid
            changed.add(np)
        else:
            busy.append(f"{np} ({func_text(cfg, cur, True)})")
    return changed, busy


# ── numbers ──────────────────────────────────────────────────────────────────
def usart_baud(f, baud, clk2x=False):
    """(BAUD register, real baud rate, error in %) or None (out of range)."""
    s = 8 if clk2x else 16
    if baud <= 0:
        return None
    reg = round(64 * f / (s * baud))
    if reg < 64 or reg > 65535:
        return None
    real = 64 * f / (s * reg)
    return reg, real, (real - baud) / baud * 100


def spi_div_bits(div):
    """(PRESC macro, CLK2X) of a clock divider."""
    return {2: ("DIV4", True), 4: ("DIV4", False), 8: ("DIV16", True), 16: ("DIV16", False),
            32: ("DIV64", True), 64: ("DIV64", False), 128: ("DIV128", False)}[div]


TWI_RISE_NS = 300


def twi_baud(f, freq):
    """(MBAUD register, real SCL) of fSCL = f / (10 + 2 * BAUD + f * tR), None when out of
    range."""
    reg = round((f / freq - 10 - f * TWI_RISE_NS / 1e9) / 2)
    if reg < 0 or reg > 255:
        return None
    return reg, f / (10 + 2 * reg + f * TWI_RISE_NS / 1e9)


def adc_div(cfg, f):
    divs = feat(cfg, "adc_presc")
    for d in divs:
        if f / d <= ADC_MAX_HZ:
            return d
    return divs[-1]


def timer_max(cfg, t):
    if t.startswith("tca"):
        return 255 if cfg[t]["mode"] == "split" else 65535
    if t.startswith("tcd"):
        return 4095
    if t.startswith("tce"):
        return 65535
    if t.startswith("tcf"):
        return 255 if cfg[t]["mode"] == "pwm8" else 0xFFFFFF
    return 255 if cfg[t]["mode"] == "pwm8" else 65535


TCD_CLOCKS = (("clkper", "System clock (CLK_PER)"), ("oschf", "OSCHF (undivided)"),
              ("extclk", "EXTCLK / crystal (XOSCHF)"))
TCD_CNTPRES = (1, 4, 32)
TCD_SYNCPRES = (1, 2, 4, 8)
TCD_PRESC = sorted({(a * b, a, b) for a in TCD_CNTPRES for b in TCD_SYNCPRES})


def tcd_source_hz(cfg, f=None):
    """The clock of TCD0 before its prescalers."""
    s = cfg["system"]
    k = cfg["tcd0"]["clock"]
    if k == "oschf":
        return s["oschf"]
    if k == "extclk":
        return s["xtal_hz"] if s["clock"] == "xoschf" else s["extclk_hz"]
    return f if f is not None else s["f_cpu"]


def tcf_source_hz(cfg, f=None):
    k = cfg["tcf0"]["clock"]
    if k == "pll":
        return pll_hz(cfg)
    return {"oschf": cfg["system"]["oschf"], "osc32k": 32768}.get(
        k, f if f is not None else cfg["system"]["f_cpu"])


def tcf_nco(cfg, t):
    return t.startswith("tcf") and cfg[t]["mode"] in ("ncopf", "ncofdc")


def timer_clock(cfg, t, f):
    c = cfg[t]
    if t.startswith("tcd"):
        return tcd_source_hz(cfg, f) / (c["cntpres"] * c["syncpres"])
    if t.startswith("tcf"):
        return tcf_source_hz(cfg, f) / c["presc"]
    return f / (c["presc"] if t.startswith(("tca", "tce")) else TCB_DIV[c["clock"]])


def timer_freq(cfg, t, f, high=False):
    c = cfg[t]
    clk = timer_clock(cfg, t, f)
    if t.startswith(("tca", "tce")) and c["mode"] == "pwm_dual":
        return clk / (2 * max(1, c["period"]))
    if t.startswith("tcf") and c["mode"] == "frq":   # WO0 toggles at each match
        return clk / (2 * (c["period"] + 1))
    if tcf_nco(cfg, t):                         # CNT += CMP per clock, out at the overflow
        return clk * c["period"] / 2 ** (NCO_BITS + (c["mode"] == "ncofdc"))
    if high:                                    # TCA split mode: the high byte timer
        return clk / (c["hperiod"] + 1)
    return clk / (c["period"] + 1)


def fit_timer(cfg, t, f, hz):
    """Prescaler and period for a frequency (the smallest prescaler that fits: the finest
    duty steps). Returns the real frequency or None."""
    c = cfg[t]
    if t.startswith("tcd"):
        opts = [(n, (a, b)) for n, a, b in TCD_PRESC]
        src = tcd_source_hz(cfg, f)
    elif t.startswith(("tca", "tce")):
        opts = [(n, n) for n in TCA_PRESC]
        src = f
    elif t.startswith("tcf"):
        opts = [(n, n) for n in TCF_PRESC]
        src = tcf_source_hz(cfg, f)
    else:
        opts = [(TCB_DIV[k], k) for k, _, _ in TCB_CLOCKS]
        src = f
    for div, o in opts:
        clk = src / div
        if tcf_nco(cfg, t):                     # the finest steps: the fastest clock
            inc = round(hz * 2 ** (NCO_BITS + (c["mode"] == "ncofdc")) / clk)
            if 1 <= inc <= 0xFFFFFF and hz <= clk / 2:
                c["presc"], c["period"] = o, inc
                return timer_freq(cfg, t, f)
            continue
        if t.startswith(("tca", "tce")) and c["mode"] == "pwm_dual":
            top = round(clk / (2 * hz))
        elif t.startswith("tcf") and c["mode"] == "frq":
            top = round(clk / (2 * hz)) - 1
        else:
            top = round(clk / hz) - 1
        if 1 <= top <= timer_max(cfg, t):
            if t.startswith("tcd"):
                c["cntpres"], c["syncpres"] = o
            elif t.startswith(("tca", "tce", "tcf")):
                c["presc"] = o
            else:
                c["clock"] = o
            c["period"] = top
            return timer_freq(cfg, t, f)
    return None


def tcd_compare(cfg):
    """(CMPASET, CMPACLR, CMPBSET, CMPBCLR) of TCD0 in one ramp mode."""
    k = cfg["tcd0"]
    top = int(k["period"])
    a = round(k["duty_a"] * (top + 1) / 100)
    if k["outputs"] == "complementary":         # A, dead time, B, dead time
        dt = int(k["dead"])
        a = max(dt + 1, min(a, top - dt))
        return dt, a, min(a + dt, top), top
    b = round(k["duty_b"] * (top + 1) / 100)
    return 0, min(a, top), max(0, top - b), top


def timer_modes(t):
    if t.startswith("tce"):
        return (("pwm", "PWM, single slope (TOP = PER)"),
                ("pwm_dual", "PWM, dual slope (TOP = PER)"),
                ("timer", "Timer (normal, TOP = PER)"))
    if t.startswith("tcf"):
        return (("frq", "Frequency: WO0 toggles at CMP (24 bit)"),
                ("pwm8", "8 bit PWM: WO0 and WO1 (period CMP2, duty CMP0 / CMP1)"),
                ("ncopf", "NCO, pulses: WO0 pulses at f x CMP / 2^24"),
                ("ncofdc", "NCO, 50 % duty: WO0 at f x CMP / 2^25"),
                ("timer", "Periodic interrupt (24 bit, TOP = CMP)"))
    if t.startswith("tca"):
        return (("pwm", "PWM, single slope (TOP = PER)"),
                ("pwm_dual", "PWM, dual slope (TOP = PER)"),
                ("split", "Split: two 8 bit PWM timers (WO0..2, WO3..5)"),
                ("timer", "Timer (normal, TOP = PER)"))
    return (("pwm8", "8 bit PWM (period CCMPL, duty CCMPH)"),
            ("timer", "Periodic interrupt (16 bit, TOP = CCMP)"),
            ("capt", "Input capture: the count at each event edge"),
            ("frq", "Frequency measurement: the period between edges"),
            ("pw", "Pulse width measurement"),
            ("frqpw", "Period and pulse width"),
            ("timeout", "Time-out: interrupt when the event is late"),
            ("single", "Single shot: a pulse at WO at each event"))


def adc_channels(cfg):
    """[(name, MUXPOS macro)] of the ADC inputs (with the internal ones)."""
    out = [(pin_name(cfg, p).upper(), f"ADC_MUXPOS_AIN{dd.AIN[cfg['target']][p]}_gc")
           for p in func_pins(cfg, "ain")]
    if cfg["adc"]["temp"]:
        out.append(("TEMP", "ADC_MUXPOS_TEMPSENSE_gc"))
    if "GND" in feat(cfg, "adc_mux"):
        out.append(("GND", "ADC_MUXPOS_GND_gc"))
    for m in ("VDDDIV10", "VDD10", "VDDIO2DIV10"):
        if m in feat(cfg, "adc_mux"):
            out.append(("VDDDIV10" if m == "VDD10" else m, f"ADC_MUXPOS_{m}_gc"))
    if used(cfg, "dac"):
        out.append(("DAC0", "ADC_MUXPOS_DAC0_gc"))
    for o in OPS:                               # the OPAMP outputs are ADC inputs too
        for p in func_pins(cfg, f"{o}_out"):
            if p in dd.AIN[cfg["target"]]:
                out.append((f"{o.upper()}_OUT", f"ADC_MUXPOS_AIN{dd.AIN[cfg['target']][p]}_gc"))
    return out


def adc1_used(cfg):
    return bool(feat(cfg, "adc1_ain")) and bool(cfg["adc"].get("adc1")) and used(cfg, "adc")


def adc1_channels(cfg):
    """[(name, MUXPOS macro)] of the ADC inputs that ADC1 (AVR SD) reaches."""
    a1 = feat(cfg, "adc1_ain") or {}
    return [(pin_name(cfg, p).upper(), f"ADC_MUXPOS_AIN{a1[p]}_gc")
            for p in func_pins(cfg, "ain") if p in a1] + ([("GND", "ADC_MUXPOS_GND_gc")]
                                   if "GND" in feat(cfg, "adc_mux") else [])


def ref_mv(cfg, ref):
    if ref == "vdd":
        return int(cfg["system"]["vdd_mv"])
    if ref == "vrefa":
        return int(cfg["adc"]["aref_mv"])
    return REF_MV[ref]


AC_HYST = (("NONE", "None"), ("SMALL", "Small (10 mV)"), ("MEDIUM", "Medium (25 mV)"),
           ("LARGE", "Large (50 mV)"))
EDGES = (("none", "No interrupt"), ("both", "Both edges"), ("rising", "Rising edge"),
         ("falling", "Falling edge"))


def ac_dacref(cfg, ac):
    """The DACREF register of an AC: VREF.ACREF * DACREF / 256."""
    return round(int(cfg[ac]["dacref_mv"]) * 256 / ref_mv(cfg, cfg["acref"]["ref"]))


# OPAMP: the resistor ladder taps WIP0..7, R2 / R1 and the non-inverting gain 1 + R2 / R1
OP_LADDER = ((15, 1), (14, 2), (12, 4), (8, 8), (6, 10), (4, 12), (2, 14), (1, 15))
OP_GAINS = tuple(1 + r2 / r1 for r1, r2 in OP_LADDER)
OP_MODES = (("follower", "Voltage follower (buffer, gain 1)"),
            ("pga", "Non-inverting amplifier (internal resistors)"),
            ("external", "Open: INN at its pin (external feedback)"))
OP_POS = (("inp", "INP pin"), ("dac", "DAC output"), ("vdddiv2", "VDD / 2"),
          ("gnd", "GND"))

CCL_FILTERS = (("DISABLE", "None"), ("SYNCH", "Synchronizer (2 clocks)"),
               ("FILTER", "Filter (4 clocks)"))
CCL_CLOCKS = (("CLKPER", "System clock"), ("IN2", "Input 2"), ("OSCHF", "OSCHF"),
              ("OSC32K", "32.768 kHz oscillator"), ("OSC1K", "1.024 kHz"), ("PLL", "PLL"))


def ccl_clocks(cfg_or_target):
    return [(k, t) for k, t in CCL_CLOCKS if k in feat(cfg_or_target, "ccl_clk")]


def tcd_clocks(cfg_or_target):
    have = feat(cfg_or_target, "tcd_clk")
    return [(k, t) for k, t in TCD_CLOCKS if k.upper() in have]


CCL_SEQS = (("DISABLE", "Off"), ("DFF", "D flip-flop"), ("JK", "JK flip-flop"),
            ("LATCH", "D latch"), ("RS", "RS latch"))
CCL_SRC_TEXT = {"MASK": "Masked (0)", "FEEDBACK": "Feedback (sequencer / own output)",
                "LINK": "Link (the next LUT's output)", "EVENTA": "Event A",
                "EVENTB": "Event B"}


def ccl_sources(target, n, lut):
    """[(value, text)] of the sources of a LUT's input n."""
    out = []
    pad = dd.LUT_IN[target].get(lut.upper(), {}).get(f"IN{n}")
    for v in dd.CCL_INSEL[target][n]:
        if v == f"IN{n}":
            t = f"Pin IN{n} ({pad})" if pad else f"Pin IN{n} (not on this chip)"
        else:
            t = CCL_SRC_TEXT.get(v, f"{v} output")
        out.append((v, t))
    return out


# ── checks ───────────────────────────────────────────────────────────────────
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _check_usb(cfg):
    out = []
    u = cfg["usb"]
    if u["on"] and not has(cfg, "usb"):
        out.append(("error", f"USB: the {device_name(cfg)} has no USB."))
        return out
    if not used(cfg, "usb"):
        return out
    s = cfg["system"]
    for k in ("manufacturer", "product", "serial"):
        v = str(u[k])
        if (not v and k != "serial") or len(v) > 60 or \
                any(not 32 <= ord(ch) < 127 for ch in v):
            out.append(("error", f"USB: the {k} name must be " +
                        ("0" if k == "serial" else "1") + " to 60 plain characters (ASCII)."))
    if not (0 <= int(u["vid"]) <= 0xFFFF and 0 <= int(u["pid"]) <= 0xFFFF):
        out.append(("error", "USB: vendor and product ID are 16-bit numbers."))
    if not 2 <= int(u["power_ma"]) <= 500:
        out.append(("error", "USB: the current from the bus is 2 .. 500 mA."))
    if u["sof_tune"] and s["autotune"]:
        out.append(("error", "USB: the OSCHF can be tuned to the USB frames or to the 32.768 "
                    "kHz crystal, not both."))
    if not u["sof_tune"] and not s["autotune"]:
        out.append(("warning", "USB: full speed needs a clock within 0.25 %; the untuned "
                    "OSCHF is not that exact. Tune it to the USB frames (SOF)."))
    if u["vusb"] == "vdd" and int(s["vdd_mv"]) > 3600:
        out.append(("error", f"USB: VUSB at VDD ({s['vdd_mv']} mV) is above 3.6 V; with 5 V "
                    "the USB regulator makes VUSB."))
    if u["vusb"] == "reg" and int(s["vdd_mv"]) < 3300:
        out.append(("warning", f"USB: with VDD {s['vdd_mv']} mV the regulator cannot make "
                    "3.3 V at VUSB; connect VUSB to a 3.3 V VDD instead."))
    if (int(u["vid"]), int(u["pid"])) == (USB_TEST_VID, USB_TEST_PID):
        out.append(("warning", "USB: 0x1209 / 0x0001 is a test ID of pid.codes; a product "
                    "needs its own vendor and product ID."))
    if not s["sei"]:
        out.append(("warning", "USB works with interrupts: switch them on (sei()) after "
                    "system_init()."))
    return out


def check(cfg, f_cpu=None):
    """[(level 'error' / 'warning', text)] of the settings."""
    out = []
    tg = cfg["target"]
    s = cfg["system"]
    f = s["f_cpu"]
    pins = cfg["pins"]
    pd = cfg.get("project_device")
    if pd and pd.lower() != device_name(cfg).lower():
        out.append(("warning", f"The project's device is {pd.upper()}; these settings are "
                    f"for the {device_name(cfg)}. Change the device in the project settings "
                    "or choose the project's pins."))
    names = {}
    for p in io_pins(tg):
        pc = pins[p]
        if pc["func"] == "unused":
            continue
        if pc["label"].strip() and not _IDENT.match(pc["label"].strip()):
            out.append(("error", f"{p}: '{pc['label']}' is not a C name."))
        names.setdefault(pin_name(cfg, p).upper(), []).append(p)
    for n, ps in names.items():
        if len(ps) > 1:
            out.append(("error", f"The name {n} is used by {', '.join(ps)}."))
    # clock
    if f > f_max(cfg):
        out.append(("error", f"The system clock is {fmt_hz(f)}: the {device_name(cfg)} "
                    f"runs at {f_max(cfg) // 1_000_000} MHz at the most."))
    if s["clock"] == "xoschf" and not 1_000_000 <= s["xtal_hz"] <= 32_000_000:
        out.append(("error", "XOSCHF: the crystal is 1 .. 32 MHz."))
    if s["clock"] == "extclk" and s["extclk_hz"] > 32_000_000:
        out.append(("error", "EXTCLK: 32 MHz at the most."))
    cp = clock_pins(tg)
    need = []
    if uses_xosc32k(cfg):
        need += ["xtal32k1", "xtal32k2"]
    if s["clock"] == "xoschf":
        need += ["xtalhf1", "xtalhf2"]
    if s["clock"] == "extclk":
        need += ["extclk"]
    for fn in need:
        if fn not in cp:
            out.append(("error", f"The {device_name(cfg)} has no {FUNCS[fn][1]} pin."))
        elif pins[cp[fn]]["func"] != fn:
            out.append(("error", f"{FUNCS[fn][0]} needs {cp[fn]}, which has another "
                        "function."))
    if s["autotune"] and s["clock"] != "oschf":
        out.append(("warning", "Auto-tune works on the OSCHF only."))
    users = pll_users(cfg)
    if users:
        k = cfg["pll"]
        if int(k["mul"]) not in PLL_MULS or int(k["srcdiv"]) not in PLL_SRCDIVS or \
                int(k["div"]) not in (1, 2) or k["src"] not in dict(PLL_SOURCES):
            out.append(("error", "PLL: a setting this chip does not have."))
        if k["src"] == "extclk" and ("extclk" not in cp or pins[cp["extclk"]]["func"] !=
                                     "extclk"):
            out.append(("error", "PLL: its source EXTCLK needs the EXTCLK pin."))
    elif any(has(cfg, lt) and used(cfg, lt) and cfg[lt]["clock"] == "PLL" for lt in LUTS):
        out.append(("error", f"CCL: the {device_name(cfg)} has no PLL."))
    out += _check_usb(cfg)
    rp = reset_pad(tg)
    if rp and pins[rp]["func"] == "gpio_in":
        out.append(("warning", f"{rp} as GPIO needs the fuse SYSCFG0.RSTPINCFG = GPIO; it "
                    "is an input only."))
    for p in io_pins(tg):
        if pins[p]["func"] == "gpio_out" and pins[p]["invert"]:
            out.append(("warning", f"{p}: INVEN inverts the input only, not the output "
                        "level."))
    # USART
    stdio = []
    for u in USARTS:
        if not used(cfg, u):
            continue
        c = cfg[u]
        U = u.upper()
        mode = c.get("mode", "async")
        fs = funcs_of(cfg, u)
        if mode in ("sync", "mspi"):
            rs = usart_sync_baud(f, c["baud"])
            r = None if rs is None else (rs[0], rs[1], (rs[1] - c["baud"]) / c["baud"] * 100)
        else:
            r = usart_baud(f, c["baud"], c["clk2x"])
        need = {"sync": ("xck", "XCK (the clock)"), "mspi": ("xck", "XCK (SCK)"),
                "rs485": ("xdir", "XDIR (the transceiver's direction)"),
                "onewire": ("txd", "TXD (the line)")}.get(mode)
        if need and f"{u}_{need[0]}" not in fs:
            pad = func_pin(cfg, u + "_" + need[0])
            out.append(("error", f"{U}: needs {need[1]} " +
                        (f"at {pad}." if pad else "; this route has none: choose another "
                         "route.")))
        if mode == "onewire" and f"{u}_rxd" in fs:
            out.append(("warning", f"{U}: one-wire uses TXD only; RXD "
                        f"({fs[u + '_rxd']}) is not used."))
        if mode != "mspi" and f"{u}_xck" in fs and mode != "sync":
            out.append(("warning", f"{U}: XCK ({fs[u + '_xck']}) is used in the synchronous "
                        "and SPI modes only."))
        if mode != "rs485" and f"{u}_xdir" in fs:
            out.append(("warning", f"{U}: XDIR ({fs[u + '_xdir']}) is used in RS-485 mode "
                        "only."))
        if mode == "mspi" and c["stdio"]:
            out.append(("warning", f"{U}: printf() is not offered in SPI mode."))
        if r is None and mode in ("sync", "mspi"):
            out.append(("error", f"{U}: {c['baud']} Hz cannot be reached (clock / 2 .. "
                        f"clock / 2046)."))
        elif r is None:
            out.append(("error", f"{U}: {c['baud']} baud cannot be reached with a "
                        f"{fmt_hz(f)} clock."))
        elif abs(r[2]) > 2:
            out.append(("warning", f"{U}: the baud rate is {r[2]:+.1f} % off."))
        fs = funcs_of(cfg, u)
        if c["stdio"]:
            stdio.append(U)
            if f"{u}_txd" not in fs:
                out.append(("warning", f"{U}: printf() needs TX ({func_pin(cfg, u + '_txd')})."))
    if used(cfg, "usb") and cfg["usb"]["stdio"]:
        stdio.append("USB")
    if len(stdio) > 1:
        out.append(("error", f"printf() / scanf(): only one of {', '.join(stdio)}."))
    for sp in SPIS:
        if not used(cfg, sp):
            continue
        fs = funcs_of(cfg, sp)
        S = sp.upper()
        if f"{sp}_sck" not in fs:
            out.append(("error", f"{S}: SCK ({func_pin(cfg, sp + '_sck')}) is needed."))
        if f"{sp}_mosi" not in fs and f"{sp}_miso" not in fs:
            out.append(("error", f"{S}: MOSI or MISO is needed."))
        if cfg[sp]["role"] == "client" and f"{sp}_ss" not in fs:
            out.append(("error", f"{S}: a client needs SS ({func_pin(cfg, sp + '_ss')})."))
        if cfg[sp]["role"] != "client" and f"{sp}_ss" in fs:
            out.append(("error", f"{S}: SS ({fs[sp + '_ss']}) is for the client mode; a host "
                        "selects with a GPIO output."))
    for tw in TWIS:
        if not used(cfg, tw):
            continue
        T = tw.upper()
        if len(funcs_of(cfg, tw)) != 2:
            out.append(("error", f"{T}: SDA ({func_pin(cfg, tw + '_sda')}) and SCL "
                        f"({func_pin(cfg, tw + '_scl')}) are needed together."))
        if cfg[tw]["role"] == "client":
            a = int(cfg[tw]["address"])
            if not 0 <= a <= 0x7F:
                out.append(("error", f"{T}: the address is 7 bit (0x00 .. 0x7F)."))
            elif not 0x08 <= a <= 0x77:
                out.append(("warning", f"{T}: 0x{a:02X} is a reserved I2C address."))
            if not 1 <= int(cfg[tw]["regs"]) <= 256:
                out.append(("error", f"{T}: 1 .. 256 registers."))
        elif twi_baud(f, cfg[tw]["freq"]) is None:
            out.append(("error", f"{T}: {fmt_hz(cfg[tw]['freq'])} cannot be reached with a "
                        f"{fmt_hz(f)} clock."))
        elif cfg[tw]["freq"] > 1_000_000:
            out.append(("error", f"{T}: 1 MHz at the most (Fast mode plus)."))
    for t in TIMERS:
        if not used(cfg, t):
            continue
        c = cfg[t]
        T = t.upper()
        if not 1 <= c["period"] <= timer_max(cfg, t):
            out.append(("error", f"{T}: the period is 1 .. {timer_max(cfg, t)}."))
        if c["mode"] == "timer" and pins_of(cfg, t):
            out.append(("warning", f"{T}: in timer mode the outputs "
                        f"({', '.join(pins_of(cfg, t))}) stay low."))
        if t.startswith("tcb") and c["mode"] in TCB_MEASURE + ("timeout",) and \
                pins_of(cfg, t):
            out.append(("warning", f"{T}: in this mode WO ({', '.join(pins_of(cfg, t))}) "
                        "is not driven (only 8 bit PWM and single shot drive it)."))
        if t.startswith(("tca", "tce")) and c["mode"] == "split" and \
                (c["evact_a"] != "off" or c["evact_b"] != "off"):
            out.append(("error", f"{T}: the event inputs work in the normal (single) mode "
                        "only, not in split mode."))
        if t.startswith(("tca", "tce")) and c["evact_a"] == "UPDOWN" and \
                c["evact_b"] == "UPDOWN":
            out.append(("error", f"{T}: up / down from both event inputs is not "
                        "possible."))
        if t.startswith("tca"):
            hi = [p for f, p in funcs_of(cfg, t).items() if f[-1] in "345"]
            if hi and c["mode"] != "split":
                out.append(("error", f"{T}: WO3..WO5 ({', '.join(hi)}) work in split mode "
                            "only."))
            if c["mode"] == "split" and not 1 <= c["hperiod"] <= 255:
                out.append(("error", f"{T}: the high period is 1 .. 255."))
        if t.startswith("tce"):
            hi = [p for f, p in funcs_of(cfg, t).items() if f[-1] in "4567"]
            if hi and not c["dti"]:
                out.append(("error", f"{T}: WO4..WO7 ({', '.join(hi)}) are driven by the "
                            "WEX dead-time pairs only (turn on the dead time)."))
            if c["dti"] and not has(cfg, "wex0"):
                out.append(("error", f"{T}: the {device_name(cfg)} has no WEX0."))
            if c["dti"] and c["mode"] == "timer":
                out.append(("warning", f"{T}: the dead time needs a PWM mode."))
            for k in ("dead_ls", "dead_hs"):
                if not 0 <= int(c[k]) <= 255:
                    out.append(("error", f"{T}: the dead time is 0 .. 255 clocks."))
        if t.startswith("tcf"):
            fs = funcs_of(cfg, t)
            if f"{t}_wo1" in fs and c["mode"] != "pwm8":
                out.append(("error", f"{T}: WO1 is an output of the 8 bit PWM mode only."))
            if c["mode"] == "timer" and fs:
                out.append(("warning", f"{T}: the periodic interrupt mode drives no "
                            "output pin."))
            if c["clock"] == "pll" and not has_pll(cfg):
                out.append(("error", f"{T}: the {device_name(cfg)} has no PLL."))
            if c["clock"] not in dict(tcf_clocks(cfg)):
                out.append(("error", f"{T}: the {device_name(cfg)}'s TCF has no clock "
                            f"{c['clock']}."))
            if tcf_nco(cfg, t) and not 1 <= int(c["period"]) <= 0xFFFFFF:
                out.append(("error", f"{T}: the NCO increment (CMP) is 1 .. 16777215."))

            if c["clock"] == "oschf" and s["clock"] != "oschf":
                out.append(("warning", f"{T}: the OSCHF runs for {T} at "
                            f"{fmt_hz(s['oschf'])}."))
    for t in TCDS:
        if not used(cfg, t):
            continue
        k = cfg[t]
        T = t.upper()
        if not 1 <= k["period"] <= 4095:
            out.append(("error", f"{T}: the period is 1 .. 4095 (12 bit)."))
        if k["clock"] == "extclk" and s["clock"] not in ("xoschf", "extclk"):
            out.append(("error", f"{T}: EXTCLK as its clock needs the system clock from "
                        "EXTCLK or the crystal."))
        if k["clock"] == "oschf" and s["clock"] != "oschf":
            out.append(("warning", f"{T}: the OSCHF runs for {T} at {fmt_hz(s['oschf'])}."))
        if tcd_source_hz(cfg, f) > 48_000_000:
            out.append(("error", f"{T}: its clock is 48 MHz at the most."))
        if cfg["routes"].get(t) not in (None, "DEFAULT") and pins_of(cfg, t):
            out.append(("warning", f"{T}: on early silicon revisions the other routes do "
                        "not work (errata); DEFAULT (PA4..PA7) always does."))
        if k["outputs"] == "complementary" and 2 * int(k["dead"]) >= k["period"]:
            out.append(("error", f"{T}: the dead time is too long for the period."))
    # analog comparators
    for a in ACS:
        if not (has(cfg, a) and used(cfg, a)):
            continue
        k = cfg[a]
        A = a.upper()
        ins = dd.AC_IN[tg].get(A, {})
        for key in ("pos", "neg"):
            if k[key] == "DACREF":
                continue
            pad = ins.get(k[key])
            if pad is None:
                out.append(("error", f"{A}: the {device_name(cfg)} has no {k[key]}."))
            elif pins[pad]["func"] not in ANALOG_FUNCS:
                out.append(("error", f"{A}: its input {k[key]} needs {pad} as an analog "
                            "input ('Analog comparator input')."))
        if k["neg"] == "DACREF" and ac_dacref(cfg, a) > 255:
            out.append(("error", f"{A}: DACREF {k['dacref_mv']} mV is above the reference."))
    for z in ZCDS:
        if has(cfg, z) and used(cfg, z) and not func_pins(cfg, f"{z}_in"):
            out.append(("error", f"{z.upper()}: its input "
                        f"{dd.ZCD_IN[tg].get(z.upper())} is not set to ZCIN."))
    # CCL
    for lut in LUTS:
        if not (has(cfg, lut) and used(cfg, lut)):
            continue
        k = cfg[lut]
        L = lut.upper()
        for n, src in enumerate(k["in"]):
            if src not in dd.CCL_INSEL[tg][n]:
                out.append(("error", f"{L}: input {n} cannot be {src} on the "
                            f"{device_name(cfg)}."))
            elif src == f"IN{n}":
                pad = dd.LUT_IN[tg].get(L, {}).get(f"IN{n}")
                if pad is None:
                    out.append(("error", f"{L}: the {device_name(cfg)} has no pin IN{n}."))
                elif pins[pad]["func"] != f"{lut}_in{n}":
                    out.append(("error", f"{L}: input IN{n} needs {pad}."))
            elif src in ("EVENTA", "EVENTB") and \
                    ev_user_channel(cfg, f"CCL{L}{src[-1]}") is None:
                out.append(("warning", f"{L}: input {n} is {src}: connect the user "
                            f"CCL{L}{src[-1]} to a channel (Event system page)."))
            elif src == "LINK":
                nxt = f"lut{(int(lut[3]) + 1) % len([x for x in LUTS if has(cfg, x)])}"
                if not used(cfg, nxt):
                    out.append(("warning", f"{L}: input {n} is LINK, the output of "
                                f"{nxt.upper()}, which is off."))
        if k["edge"] and k["filter"] == "DISABLE":
            out.append(("error", f"{L}: the edge detector needs the synchronizer or the "
                        "filter."))
        if k["clock"] == "IN2" and k["in"][2] != "MASK":
            out.append(("warning", f"{L}: with IN2 as its clock, input 2 is masked."))
    # event inputs set on the peripherals' pages
    for n, u in ev_implied(cfg):
        if u not in dd.EV_USERS[tg]:
            out.append(("error", f"The {device_name(cfg)} has no event user {u}."))
        if not 0 <= n < ev_channels(cfg):
            out.append(("error", f"{u}: event channel {n} does not exist (0 .. "
                        f"{ev_channels(cfg) - 1})."))
        elif cfg["evsys"]["ch"][n]["gen"] == "OFF":
            out.append(("warning", f"{u} listens to event channel {n}, which has no "
                        "generator: choose one on the Event system page."))
    a = cfg["adc"]
    if used(cfg, "adc") and a["start"] == "event" and \
            a["ev_in"] not in [n for n, _ in adc_channels(cfg)]:
        out.append(("error", "ADC: the input converted at each event is not one of its "
                    "channels."))
    if s["irq_hi"] and s["irq_hi"] not in dd.VECTORS[tg]:
        out.append(("error", f"Interrupts: the {device_name(cfg)} has no vector {s['irq_hi']}."))
    if s["wdt_window"] != "OFF" and s["wdt"] == "off":
        out.append(("warning", "Watchdog: the window needs the watchdog on."))
    for a in ACS:
        if a in cfg and has(cfg, a) and used(cfg, a) and cfg[a]["window"]:
            b = ac_window_partner(cfg, a)
            if b is None:
                out.append(("error", f"{a.upper()}: no window comparator on this chip."))
            elif not used(cfg, b):
                out.append(("error", f"{a.upper()}: the window needs {b.upper()} (the upper "
                            "limit) on."))
            elif cfg[a]["pos"] != cfg[b]["pos"]:
                out.append(("warning", f"{a.upper()} / {b.upper()}: in a window both compare "
                            "the same signal: give them the same positive input."))
    r = cfg["rtc"]
    if r["on"]:
        if r["cnt"]:
            if int(r["presc"]) not in RTC_PRESC:
                out.append(("error", "RTC: the prescaler is not possible."))
            if not 1 <= int(r["per"]) <= 65535 or not 0 <= int(r["cmp"]) <= 65535:
                out.append(("error", "RTC: period 1 .. 65535, compare 0 .. 65535."))
            elif r["cmp_irq"] and int(r["cmp"]) > int(r["per"]):
                out.append(("warning", "RTC: the compare value is above the period: it is "
                            "never reached."))
        if not r["cnt"] and not r["pit"] and not rtc_evgen_used(cfg):
            out.append(("warning", "RTC: neither the counter nor the PIT is on."))
    for n, gen, _ in evsys_used(cfg):
        if not gen.startswith("RTC_"):
            continue
        if not r["on"]:
            out.append(("error", f"Event channel {n}: {gen} needs the RTC on (RTC page)."))
        elif gen in ("RTC_OVF", "RTC_CMP") and not r["cnt"]:
            out.append(("error", f"Event channel {n}: {gen} needs the RTC counter."))
        elif gen[-1] in "01" and gen.startswith(("RTC_EVGEN", "RTC_PITEV")) and \
                r["evgen"][int(gen[-1])] == "OFF":
            out.append(("error", f"Event channel {n}: {gen}: choose its PIT divider on the "
                        "RTC page."))
    if s["sleep"] not in dict(SLEEP_MODES):
        out.append(("error", "Sleep: the mode is not possible."))
    # event system
    seen = {}
    for n, gen, users in evsys_used(cfg):
        if gen == "OFF" and users:
            out.append(("warning", f"Event channel {n}: users, but no generator."))
        if gen.startswith("PORT") and gen.split("_PIN")[0][4] not in ports(tg):
            out.append(("error", f"Event channel {n}: no {gen} on this chip."))
        elif gen.startswith("PORT") and feat(cfg, "evgen") and gen not in ev_pin_slots(cfg):
            out.append(("error", f"Event channel {n}: {gen.replace('_PIN', ' pin ')}: "
                        f"a port gives events from two pins at most."))
        for u in users:
            seen.setdefault(u, []).append(n)
            if u.startswith("EVSYSEVOUT"):
                eo = "evout" + u[-1].lower()
                if not pins_of(cfg, eo):
                    out.append(("error", f"Event channel {n}: the user EVOUT{u[-1]} needs "
                                f"its pin ({func_pin(cfg, eo + '_out')}) set to "
                                "'EVOUT output'."))
    for u, ns in seen.items():
        if len(ns) > 1:
            out.append(("error", f"The event user {u} is on channels "
                        f"{', '.join(map(str, ns))}: one channel only."))
    for eo in EVOUTS:
        if pins_of(cfg, eo) and ev_user_channel(cfg, f"EVSYS{eo.upper()}") is None:
            out.append(("warning", f"{eo.upper()}: the pin is set, but no event channel "
                        "drives it (user EVSYS" + eo.upper() + ")."))
    # AVR SD: error controller, synchronous watchdog, ADC1
    if feat(cfg, "safety"):
        sf = cfg["safety"]
        if used(cfg, "heart") and not sf["on"]:
            out.append(("error", "Heartbeat: needs the error controller set up (Safety page)."))
        if sf["on"] and int(sf["timeout"]) == 0:
            out.append(("warning", "Error controller: time-out 0: a noncritical error resets at "
                        "once (no ALARM state)."))
        if sf["on"] and "CRITICAL" not in sf["levels"][:5]:
            out.append(("warning", "Error controller: none of the channels 0 .. 4 is critical "
                        "(recommended: VREGFAIL, BUSERR, RAM2, FLASH2, OPC)."))
        if sf["swdt"]:
            n, w = int(sf["swdt_reset"]), int(sf["swdt_window"])
            if not 1 <= n <= SWDT_MAX:
                out.append(("error", f"SWDT: the reset value is 1 .. {SWDT_MAX}."))
            if not 1 <= w <= SWDT_WINDOW_MAX:
                out.append(("error", f"SWDT: the window is 1 .. {SWDT_WINDOW_MAX} (0: CLEAR "
                            "is never accepted)."))
            if sf["on"] and sf["levels"][13] == "NOTIFICATION":
                out.append(("warning", "SWDT: its error channel is only a notification: "
                            "an expired watchdog does nothing."))
        if cfg["adc"].get("adc1") and used(cfg, "adc") and len(adc1_channels(cfg)) < 2:
            out.append(("warning", "ADC1 reaches none of the ADC input pins (it has "
                        f"{', '.join(feat(cfg, 'adc1_ain'))})."))
    # OPAMP
    for o in OPS:
        if not (has(cfg, o) and used(cfg, o)):
            continue
        for p_, fid in needed_pins(cfg, o).items():
            if pins[p_]["func"] != fid:
                out.append(("error", f"{o.upper()}: needs {p_} as {FUNCS[fid][1]}."))
    if used(cfg, "adc"):
        if cfg["adc"]["ref"] == "vrefa" and not func_pins(cfg, "vrefa"):
            out.append(("error", "ADC: the reference VREFA needs its pin "
                        f"({fixed(tg, 'VREF_VREFA')}) set to 'External reference'."))
        if cfg["adc"]["ref"] == "4v096" and int(s["vdd_mv"]) < 4600:
            out.append(("warning", "ADC: the 4.096 V reference needs VDD of 4.6 V or more."))
        if adc_new(cfg) and int(cfg["adc"]["accum"]) > 1 and \
                int(cfg["adc"]["res"]) != adc_bits(cfg)[0]:
            out.append(("warning", f"ADC: accumulating (burst mode) converts with "
                        f"{adc_bits(cfg)[0]} bit."))
        if cfg["adc"]["temp"] and cfg["adc"]["ref"] != "2v048":
            out.append(("warning", "ADC: the temperature sensor is calibrated with the "
                        "2.048 V reference."))
    if used(cfg, "dac") and cfg["dac"]["ref"] == "vrefa" and not func_pins(cfg, "vrefa"):
        out.append(("error", "DAC: the reference VREFA needs its pin set to 'External "
                    "reference'."))
    if func_pins(cfg, "vrefa") and not (used(cfg, "adc") and cfg["adc"]["ref"] == "vrefa") \
            and not (used(cfg, "dac") and cfg["dac"]["ref"] == "vrefa"):
        out.append(("warning", "VREFA is set, but neither the ADC nor the DAC uses it."))
    out += ssd.check(sys.modules[__name__], cfg, f_cpu or cfg["system"]["f_cpu"],
                     dd.DEVICES.get(device_of(cfg["target"], cfg.get("flash", 128)),
                                    (0, 0, 0))[1] * 1024)
    out += nrf.check(sys.modules[__name__], cfg)
    return out


# ── code ─────────────────────────────────────────────────────────────────────
def _bm(pins):
    return " | ".join(f"PIN{p[2]}_bm" for p in pins) or "0"


def _route_lines(cfg, inst, ind="    "):
    """The PORTMUX line of an instance's route."""
    key = inst.lower()
    if key not in cfg["routes"]:
        return []                               # no pins on this chip
    route = cfg["routes"][key]
    reg = dd.ROUTE_REG[cfg["target"]][inst]
    if reg is None:
        return []                               # its pins are fixed
    if inst.startswith("TCB"):
        op = f"|= PORTMUX_{inst}_bm" if route == "ALT1" else f"&= (uint8_t)~PORTMUX_{inst}_bm"
        return [f"{ind}PORTMUX.{reg} {op};   /* {inst}: route {route} */"]
    return [f"{ind}PORTMUX.{reg} = (PORTMUX.{reg} & (uint8_t)~PORTMUX_{inst}_"
            f"{dd.ROUTE_MASK[cfg['target']][inst]}) | PORTMUX_{inst}_{route}_gc;"]


def has_route(cfg, per):
    return per in cfg["routes"]


def _usart_flags(cfg):
    """The 'data register empty' and 'receive complete' tests: STATUS, or INTFLAGS (AVR LA)."""
    if feat(cfg, "usart2"):
        return "INTFLAGS & USART_DRE_bm", "INTFLAGS & USART_RXC_bm"
    return "STATUS & USART_DREIF_bm", "STATUS & USART_RXCIF_bm"


def _dirset(pins, ind="    "):
    """PORTx.DIRSET for output pins, grouped by port."""
    out = []
    for port in sorted({p[1] for p in pins}):
        ps = sorted(p for p in pins if p[1] == port)
        out.append(f"{ind}PORT{port}.DIRSET = {_bm(ps)};   /* {', '.join(ps)}: outputs */")
    return out


class _Gen:
    def __init__(self, cfg):
        self.c = cfg
        self.tg = cfg["target"]
        self.f = cfg["system"]["f_cpu"]
        self.dev = device_name(cfg)

    def where(self, p):
        n = pin_number(self.tg, p)
        return f"{p}, pin {n}" if n else p

    # ── board.h ──
    def board(self):
        c = self.c
        lines = _head("board.h", f"Pins and clock of the {self.dev}")
        g = "BOARD_H_"
        lines += [f"#ifndef {g}", f"#define {g}", "", "#include <avr/io.h>", "",
                  f"#define SYSTEM_CLOCK_HZ {self.f}UL",
                  "#if defined(F_CPU) && F_CPU != SYSTEM_CLOCK_HZ",
                  f"#warning \"F_CPU of the project is not {self.f} (the code generator's "
                  "clock)\"", "#endif", "",
                  "/* the pins: NAME_PORT (PORTA), NAME_VPORT (VPORTA), NAME_PIN (0..7), "
                  "NAME_bm */"]
        for p in io_pins(self.tg):
            pc = c["pins"][p]
            if pc["func"] in ("unused", "reset"):
                continue
            n = pin_name(c, p).upper()
            lines += [f"/* {self.where(p)}: {func_text(c, pc['func'])} */",
                      f"#define {n}_PORT PORT{p[1]}", f"#define {n}_VPORT VPORT{p[1]}",
                      f"#define {n}_PIN {p[2]}", f"#define {n}_bm PIN{p[2]}_bm"]
        lines += ["", f"#endif /* {g} */", ""]
        return "\n".join(lines)

    # ── system ──
    def system(self, mods):
        c, s = self.c, self.c["system"]
        h = ["#include <avr/io.h>", '#include "board.h"', "",
             "#ifndef F_CPU", f"#define F_CPU {self.f}UL            /* the project sets it "
             "(-DF_CPU) */", "#endif", "",
             "/* clocks, then the pins and the peripherals; interrupts on */",
             "void system_init(void);",
             f"/* sleeps ({dict(SLEEP_MODES).get(s['sleep'], '').split(' (')[0]}) until "
             "an interrupt wakes the CPU; turns the interrupts on */",
             "void system_sleep(void);", "",
             "/* a software reset (RSTCTRL.SWRR) */",
             "static inline void system_reset(void)", "{",
             f"    _PROTECTED_WRITE(RSTCTRL.SWRR, RSTCTRL_{feat(c, 'swrst')}_bm);", "}"]
        if s["reset_flags"]:
            h += ["", "/* the reset causes of this start (RSTCTRL.RSTFR): RSTCTRL_PORF_bm "
                  "(power-on), _BORF_bm (brown-out), _EXTRF_bm (reset pin), _WDRF_bm "
                  "(watchdog), _SWRF_bm (software), _UPDIRF_bm (UPDI) */",
                  "extern uint8_t system_reset_flags;"]
        if s["crc"]:
            h += ["", "/* 1: the CRC of the flash at the start was right (CRCSCAN) */",
                  "uint8_t system_flash_ok(void);"]
        if feat(c, "mvio"):
            h += ["", "/* 1: VDDIO2 (the MVIO pins' supply) is there */",
                  "static inline uint8_t system_vddio2_ok(void)", "{",
                  "    return (MVIO.STATUS & MVIO_VDDIO2S_bm) != 0;", "}"]
        if s["wdt"] != "off":
            h += ["/* the watchdog: call it more often than its time-out */",
                  "static inline void system_wdt_reset(void)",
                  "{", "    __asm__ __volatile__(\"wdr\");", "}"]
        hdr = _header("system.h", "System: clocks, watchdog, the start of the code", h,
                      includes=("<stdint.h>", "<avr/xmega.h>"))
        cc = _head("system.c", f"System of the {self.dev}: clocks, watchdog") + \
            ["#include <avr/io.h>", "#include <avr/interrupt.h>", "#include <avr/xmega.h>",
             '#include "system.h"'] + [f'#include "{m}.h"' for m in mods] + [""] + \
            _ub("includes", "") + ["", "static void clock_init(void)", "{"]
        src = s["clock"]
        if uses_xosc32k(c):
            cc += ["    /* the 32.768 kHz crystal at XTAL32K1 / XTAL32K2 */",
                   "    _PROTECTED_WRITE(CLKCTRL.XOSC32KCTRLA, CLKCTRL_CSUT_1K_gc | "
                   "CLKCTRL_ENABLE_bm);"]
        tcd_oschf = any(has(c, t) and used(c, t) and c[t]["clock"] == "oschf" for t in TCDS)
        sof = used(c, "usb") and c["usb"]["sof_tune"]
        if (src == "oschf" or tcd_oschf or used(c, "usb")) and \
                (feat(c, "frqsel") or s["autotune"]):
            fr = s["oschf"] // 1_000_000
            at = {"bm": "CLKCTRL_AUTOTUNE_bm", "32K": "CLKCTRL_AUTOTUNE_32K_gc",
                  "XOSC32K": "CLKCTRL_AUTOTUNE_XOSC32K_gc"}.get(feat(c, "autotune"))
            if sof:
                at = "CLKCTRL_AUTOTUNE_SOF_gc"
            bits = ([f"CLKCTRL_FRQSEL_{fr}M_gc"] if feat(c, "frqsel") else []) + \
                ([at] if (s["autotune"] or sof) and at else [])
            cc += [f"    /* OSCHF at {fr} MHz" + (
                ", tuned to the USB frames (SOF, 1 kHz from the host)" if sof else
                ", tuned to the 32.768 kHz crystal" if s["autotune"] else "") + " */",
                   f"    _PROTECTED_WRITE(CLKCTRL.OSCHFCTRLA, {' | '.join(bits)});"]
        if src == "xoschf":
            hz = s["xtal_hz"]
            rng = "8M" if hz <= 8_000_000 else "16M" if hz <= 16_000_000 else \
                "24M" if hz <= 24_000_000 else "32M"
            fr = f"CLKCTRL_FRQRANGE_{rng}_gc | " if feat(c, "xfrqrange") else ""
            cc += [f"    /* the crystal ({fmt_hz(hz)}) at XTALHF1 / XTALHF2 */",
                   f"    _PROTECTED_WRITE(CLKCTRL.XOSCHFCTRLA, {fr}"
                   f"{feat(c, 'csut4k')} | CLKCTRL_ENABLE_bm);"]
        elif src == "extclk" and feat(c, "xoschf"):
            cc += [f"    /* an external clock ({fmt_hz(s['extclk_hz'])}) at EXTCLK */",
                   "    _PROTECTED_WRITE(CLKCTRL.XOSCHFCTRLA, CLKCTRL_SELHF_bm | "
                   "CLKCTRL_ENABLE_bm);"]
        if pll_users(c):
            k = c["pll"]
            mul, div, sd = int(k["mul"]), int(k["div"]), int(k["srcdiv"])
            cc += [f"    /* the PLL for {', '.join(pll_users(c))}: {k['src'].upper()}" +
                   (f" / {sd}" if sd > 1 else "") + f" x {mul}" +
                   (f" / {div}" if div > 1 else "") + f" = {fmt_hz(pll_hz(c))} */",
                   "    _PROTECTED_WRITE(CLKCTRL.PLLCTRLB, " +
                   ("CLKCTRL_CLKDIV_DIV2_gc" if div == 2 else "CLKCTRL_CLKDIV_NONE_gc") + ");",
                   f"    _PROTECTED_WRITE(CLKCTRL.PLLCTRLA, CLKCTRL_MULFAC_{mul}X_gc | "
                   f"CLKCTRL_SOURCEDIV_DIV{sd}_gc | CLKCTRL_SOURCE_{k['src'].upper()}_gc);"]
        sel = {"oschf": "OSCHF", "xoschf": "EXTCLK", "extclk": "EXTCLK", "osc32k": "OSC32K",
               "xosc32k": "XOSC32K"}[src]
        a = [f"CLKCTRL_CLKSEL_{sel}_gc"] + (["CLKCTRL_CLKOUT_bm"] if s["clkout"] else [])
        cc += [f"    _PROTECTED_WRITE(CLKCTRL.MCLKCTRLA, {' | '.join(a)});",
               "    while (CLKCTRL.MCLKSTATUS & CLKCTRL_SOSC_bm)   /* the switch is done */",
               "        ;"]
        pdiv = int(s["pdiv"])
        pd = f"CLKCTRL_PDIV_{pdiv}X_gc" if feat(c, "pdiv_style") == "X" else \
            f"CLKCTRL_PDIV_DIV{pdiv}_gc"
        cc.append("    _PROTECTED_WRITE(CLKCTRL.MCLKCTRLB, " +
                  (f"{pd} | CLKCTRL_PEN_bm);   /* clock / {pdiv} */"
                   if pdiv > 1 else "0);                 /* no prescaler */"))
        cc += ["}", ""]
        isr = []
        if s["reset_flags"]:
            cc[cc.index("static void clock_init(void)"):cc.index("static void clock_init(void)")] \
                = ["uint8_t system_reset_flags;", ""]
        if s["crc"]:
            cc += ["static uint8_t flash_ok;", "", "uint8_t system_flash_ok(void)", "{",
                   "    return flash_ok;", "}", ""]
        cc += ["void system_init(void)", "{"]
        if s["reset_flags"]:
            cc += ["    system_reset_flags = RSTCTRL.RSTFR;",
                   "    RSTCTRL.RSTFR = system_reset_flags;   /* clear them for the next start */"]
        if "safety" in mods:
            cc.append("    safety_init();   /* first: the error controller (AVR SD) */")
        cc.append("    clock_init();")
        if s["wdt"] != "off":
            win = s["wdt_window"] if s["wdt_window"] in dict(WDT_WINDOWS) else "OFF"
            cc.append("    _PROTECTED_WRITE(WDT.CTRLA, " +
                      (f"WDT_WINDOW_{win}_gc | " if win != "OFF" else "") +
                      f"WDT_PERIOD_{s['wdt_period']}_gc);"
                      f"   /* {dict(WDT_PERIODS)[s['wdt_period']]}" +
                      (f"; no wdr in the first {dict(WDT_WINDOWS)[win][11:]}"
                       if win != "OFF" else "") + " */")
        if s["crc"] and feat(c, "crcscan2"):     # AVR LA / SD: scans in idle sleep only
            cc += ["    /* the CRC of the flash (CRC-16-CCITT, BOOT section: the whole flash when "
                   "fuse BOOTSIZE = 0; its value", "       in the last two bytes, written by a "
                   "post-build step). The scan runs in idle sleep. */",
                   "    CRCSCAN.INTCTRL = CRCSCAN_DONE_bm;",
                   "    CRCSCAN.CTRLA = CRCSCAN_SRC_BOOT_gc | CRCSCAN_CRCSEL_CRC16_gc | "
                   "CRCSCAN_ENABLE_bm;",
                   "    SLPCTRL.CTRLA = SLPCTRL_SMODE_IDLE_gc | SLPCTRL_SEN_bm;",
                   "    while (CRCSCAN.STATUSA & CRCSCAN_BUSY_bm) {",
                   "        sei();                      /* the next instruction still runs */",
                   "        __asm__ __volatile__(\"sleep\");", "        cli();", "    }",
                   "    SLPCTRL.CTRLA = 0;", "    CRCSCAN.INTCTRL = 0;",
                   "    flash_ok = (CRCSCAN.STATUSA & CRCSCAN_OK_bm) != 0;"]
            isr += ["ISR(CRCSCAN_INT_vect)", "{",
                    "    CRCSCAN.INTFLAGS = CRCSCAN_DONE_bm | CRCSCAN_PERIOD_bm;   /* the scan is "
                    "done: wakes up */", "}", ""]
        elif s["crc"]:
            cc += ["    /* the CRC of the flash (CRC-16-CCITT; its value is in the last two bytes, "
                   "written by a post-build step) */",
                   "    CRCSCAN.CTRLB = CRCSCAN_SRC_FLASH_gc;",
                   "    _PROTECTED_WRITE(CRCSCAN.CTRLA, CRCSCAN_ENABLE_bm);",
                   "    while (CRCSCAN.STATUS & CRCSCAN_BUSY_bm)", "        ;",
                   "    flash_ok = (CRCSCAN.STATUS & CRCSCAN_OK_bm) != 0;"]
        if s["vlm"] != "OFF":
            cc += [f"    BOD.VLMCTRLA = BOD_VLMLVL_{s['vlm']}_gc;   /* the voltage level monitor "
                   "(needs the BOD on: fuse BODCFG) */",
                   f"    BOD.INTCTRL = BOD_VLMCFG_{s['vlm_edge']}_gc | BOD_VLMIE_bm;"]
            isr += ["ISR(BOD_VLM_vect)", "{", "    BOD.INTFLAGS = BOD_VLMIF_bm;"] + \
                _ub("vlm") + ["}", ""]
        if s["mvio_irq"] and feat(c, "mvio"):
            cc.append("    MVIO.INTCTRL = MVIO_VDDIO2IE_bm;   /* an interrupt when VDDIO2 comes or "
                      "goes */")
            isr += ["ISR(MVIO_MVIO_vect)", "{", "    MVIO.INTFLAGS = MVIO_VDDIO2IF_bm;"] + \
                _ub("vddio2", "    ") + ["}", ""]
        if s["irq_hi"]:
            cc.append(f"    CPUINT.LVL1VEC = {s['irq_hi']}_vect_num;   /* high priority (level 1) */")
        if s["irq_rr"]:
            cc.append("    _PROTECTED_WRITE(CPUINT.CTRLA, CPUINT_LVL0RR_bm);   /* round robin */")
        cc += [f"    {m}_init();" for m in mods if m != "safety"]
        cc += _ub("init")
        if s["sei"]:
            cc.append("    sei();")
        sm = s["sleep"].upper() if s["sleep"] in dict(SLEEP_MODES) else "IDLE"
        cc += ["}", "", "void system_sleep(void)", "{",
               f"    SLPCTRL.CTRLA = SLPCTRL_SMODE_{sm}_gc | SLPCTRL_SEN_bm;",
               "    sei();                          /* the next instruction still runs */",
               "    __asm__ __volatile__(\"sleep\");",
               f"    SLPCTRL.CTRLA = SLPCTRL_SMODE_{sm}_gc;   /* sleep off again */", "}",
               ""] + isr + _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── gpio ──
    def gpio(self):
        c = self.c
        tg = self.tg
        mode = c["system"]["unused"]
        h = ["#include <avr/io.h>", '#include "board.h"', ""]
        for p in io_pins(tg):
            pc = c["pins"][p]
            n = pin_name(c, p).upper()
            vp, bm = f"VPORT{p[1]}", f"PIN{p[2]}_bm"
            if pc["func"] == "gpio_out":
                h += [f"#define {n}_high() ({vp}.OUT |= {bm})",
                      f"#define {n}_low() ({vp}.OUT &= (uint8_t)~{bm})",
                      f"#define {n}_toggle() ({vp}.IN = {bm})   /* writing IN toggles OUT */"]
            if pc["func"] in ("gpio_in", "gpio_out"):
                h.append(f"#define {n}_read() (({vp}.IN & {bm}) != 0)")
        h += ["", "void gpio_init(void);"]
        hdr = _header("gpio.h", "Pins: directions, pull-ups, pin interrupts", h,
                      includes=("<stdint.h>",))
        cc = _head("gpio.c", "Pins: directions, pull-ups, pin interrupts") + \
            ["#include <avr/io.h>", "#include <avr/interrupt.h>", '#include "gpio.h"', ""] + \
            _ub("includes", "") + ["", "/*", " * Pin   No. Name           Function"]
        for p in io_pins(tg):
            pc = c["pins"][p]
            cc.append(f" * {p:<5} {pin_number(tg, p) or '':<3} {pc['label'].strip():<14} "
                      f"{box_text(c, p) if pc['func'] != 'unused' else 'unused'}")
        cc += [" */", "", "void gpio_init(void)", "{"]
        irq = []
        for port in ports(tg):
            pp = [p for p in io_pins(tg) if p[1] == port]
            outs = [p for p in pp if c["pins"][p]["func"] == "gpio_out"]
            highs = [p for p in outs if c["pins"][p]["level"]]
            cc += [f"    PORT{port}.OUT = {_bm(highs)};", f"    PORT{port}.DIR = {_bm(outs)};"]
            for p in pp:
                pc = c["pins"][p]
                f = pc["func"]
                bits = []
                if f in ("gpio_in", "gpio_out"):
                    if pc["pull"] and f == "gpio_in":
                        bits.append("PORT_PULLUPEN_bm")
                    if pc["invert"]:
                        bits.append("PORT_INVEN_bm")
                    if f == "gpio_in" and pc["sense"] != "none":
                        bits.append(ISC[pc["sense"]])
                elif f in ANALOG_FUNCS + ("xtal32k1", "xtal32k2", "xtalhf1", "xtalhf2"):
                    bits.append("PORT_ISC_INPUT_DISABLE_gc")   # analog: no digital input
                elif f == "unused":
                    if mode == "pullup":
                        bits.append("PORT_PULLUPEN_bm")
                    elif mode == "disable":
                        bits.append("PORT_ISC_INPUT_DISABLE_gc")
                if bits:
                    cc.append(f"    PORT{port}.PIN{p[2]}CTRL = {' | '.join(bits)};   /* {p} */")
            ints = [p for p in pp if c["pins"][p]["func"] == "gpio_in" and
                    c["pins"][p]["sense"] != "none"]
            if ints:
                irq += [f"ISR(PORT{port}_PORT_vect)", "{",
                        f"    uint8_t flags = PORT{port}.INTFLAGS;",
                        f"    PORT{port}.INTFLAGS = flags;      /* clear them */"]
                for p in ints:
                    n = pin_name(c, p).lower()
                    irq += [f"    if (flags & PIN{p[2]}_bm) {{   /* {p} */"] + \
                        _ub(f"pin_{n}", "        ") + ["    }"]
                irq += ["}", ""]
        cc += _ub("init") + ["}", ""] + irq + _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── USART ──
    def usart(self, u):
        c = self.c
        s = c[u]
        U = u.upper()
        fs = funcs_of(c, u)
        mode = s.get("mode", "async")
        rx, tx = f"{u}_rxd" in fs, f"{u}_txd" in fs
        if mode == "onewire":
            rx = tx                             # the receiver reads the line (loop-back)
        sync = mode in ("sync", "mspi")
        if sync:
            reg, real = usart_sync_baud(self.f, s["baud"]) or (64, 0)
            err = (real - s["baud"]) / s["baud"] * 100 if real else 0
        else:
            reg, real, err = usart_baud(self.f, s["baud"], s["clk2x"]) or (64, 0, 0)
        if mode == "mspi":
            return self._usart_mspi(u, fs, reg, real)
        irq = s["rx_irq"] and rx
        stdio = s["stdio"] and tx
        dre, rxc = _usart_flags(c)
        h = [f"void {u}_init(void);"]
        if mode == "onewire":
            h.append("/* one-wire: every byte sent comes back in the receiver too */")
        if tx:
            h += [f"void {u}_putc(char c);", f"void {u}_puts(const char *s);",
                  f"void {u}_write(const uint8_t *data, uint16_t len);"]
        if rx:
            h += ["/* the next byte (waits for it) */", f"uint8_t {u}_getc(void);",
                  "/* the number of bytes that wait */", f"uint16_t {u}_available(void);",
                  "/* the next byte or -1 when none waits */", f"int16_t {u}_read(void);"]
        where = ", ".join(f"{FUNCS[x][1].split()[-1]} {p}" for x, p in sorted(fs.items()))
        hdr = _header(f"{u}.h", f"{U} ({where}), {s['baud']} baud", h)
        cc = _head(f"{u}.c", f"{U}: {dict(USART_MODES)[mode].split(':')[0].split(' (')[0]}, "
                   f"{s['baud']} baud, route {c['routes'][u]}") + \
            ["#include <avr/io.h>", "#include <avr/interrupt.h>"] + \
            (["#include <stdio.h>"] if stdio else []) + [f'#include "{u}.h"', ""] + \
            _ub("includes", "") + [""]
        if irq:
            n = s["rx_buf"]
            cc += [f"#define {U}_RX_SIZE {n}", f"static volatile uint8_t rx_buf[{U}_RX_SIZE];",
                   "static volatile uint16_t rx_head, rx_tail;", "",
                   f"ISR({U}_RXC_vect)", "{", f"    uint8_t b = {U}.RXDATAL;",
                   f"    uint16_t next = (uint16_t)((rx_head + 1) % {U}_RX_SIZE);",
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
        ctrlc = ["USART_CMODE_SYNCHRONOUS_gc" if sync else "USART_CMODE_ASYNCHRONOUS_gc",
                 {"none": "USART_PMODE_DISABLED_gc", "even": "USART_PMODE_EVEN_gc",
                  "odd": "USART_PMODE_ODD_gc"}[s["parity"]],
                 f"USART_SBMODE_{s['stop']}BIT_gc", f"USART_CHSIZE_{s['bits']}BIT_gc"]
        ctrlb = (["USART_RXEN_bm"] if rx else []) + (["USART_TXEN_bm"] if tx else []) + \
            ["USART_RXMODE_CLK2X_gc" if s["clk2x"] and not sync else "USART_RXMODE_NORMAL_gc"] + \
            (["USART_ODME_bm"] if mode == "onewire" else [])
        cc += [f"void {u}_init(void)", "{"] + _route_lines(c, U)
        if tx:
            cc += _dirset([fs[f"{u}_txd"]])
        if mode == "onewire" and tx:
            p = fs[f"{u}_txd"]
            cc.append(f"    PORT{p[1]}.PIN{p[2]}CTRL |= PORT_PULLUPEN_bm;   /* the line {p}: "
                      "pull-up (an external one is better) */")
        if mode == "sync" and f"{u}_xck" in fs:
            cc += _dirset([fs[f"{u}_xck"]])
        if mode == "rs485" and f"{u}_xdir" in fs:
            cc += _dirset([fs[f"{u}_xdir"]])
        if rx and s["rx_pull"] and f"{u}_rxd" in fs and mode != "onewire":
            p = fs[f"{u}_rxd"]
            cc.append(f"    PORT{p[1]}.PIN{p[2]}CTRL |= PORT_PULLUPEN_bm;   /* RX {p}: pull-up */")
        if sync:
            cc.append(f"    {U}.BAUD = {reg};   /* ({self.f} / (2 * {s['baud']})) << 6: "
                      f"{real:.0f} Hz at XCK, {err:+.2f} % */")
        else:
            cc.append(f"    {U}.BAUD = {reg};   /* 64 * {self.f} / ({8 if s['clk2x'] else 16} * "
                      f"{s['baud']}): {real:.0f} baud, {err:+.2f} % */")
        if feat(c, "usart2"):                   # AVR LA: mode in CTRLA, ENABLE last
            a2 = ["USART_CMODE_SYNCHOST_gc" if sync else "USART_CMODE_ASYNCHRONOUS_gc",
                  "USART_CSIG_RS485_gc" if mode == "rs485" else "USART_CSIG_NORMAL_gc"]
            d2 = [ctrlc[1], ctrlc[2], ctrlc[3]]
            cc += [f"    {U}.CTRLA = {' | '.join(a2)};",
                   f"    {U}.CTRLB = {' | '.join(ctrlb[:-1] if mode != 'onewire' else ctrlb[:-2])};",
                   f"    {U}.CTRLC = USART_FORM_NORMAL_gc | " +
                   ("USART_SAMPR_8X_gc;" if s["clk2x"] and not sync else "USART_SAMPR_16X_gc;"),
                   f"    {U}.CTRLD = {' | '.join(d2)};"]
            if mode == "onewire":
                cc.append(f"    {U}.CTRLE = USART_LBME_bm | USART_ODME_bm;   /* one-wire */")
            if irq:
                cc.append(f"    {U}.INTCTRL = USART_RXC_bm;")
            cc.append(f"    {U}.CTRLA |= USART_ENABLE_bm;")
        else:
            cc.append(f"    {U}.CTRLC = {' | '.join(ctrlc)};")
            ctrla = (["USART_RXCIE_bm"] if irq else []) + \
                (["USART_RS485_ENABLE_gc"] if mode == "rs485" else []) + \
                (["USART_LBME_bm"] if mode == "onewire" else [])
            if ctrla:
                cc.append(f"    {U}.CTRLA = {' | '.join(ctrla)};")
            cc.append(f"    {U}.CTRLB = {' | '.join(ctrlb)};")
        if stdio:
            cc.append(f"    stdout = &{u}_stream;")
            if rx:
                cc.append(f"    stdin = &{u}_stream;")
        cc += _ub("init") + ["}", ""]
        if tx:
            cc += [f"void {u}_putc(char c)", "{",
                   f"    while (!({U}.{dre}))", "        ;",
                   f"    {U}.TXDATAL = (uint8_t)c;", "}", "",
                   f"void {u}_puts(const char *s)", "{", "    while (*s)",
                   f"        {u}_putc(*s++);", "}", "",
                   f"void {u}_write(const uint8_t *data, uint16_t len)", "{",
                   "    while (len--)", f"        {u}_putc((char)*data++);", "}", ""]
        if rx and irq:
            cc += [f"uint16_t {u}_available(void)", "{", "    uint8_t s = SREG;", "    cli();",
                   f"    uint16_t n = (uint16_t)((rx_head + {U}_RX_SIZE - rx_tail) % "
                   f"{U}_RX_SIZE);", "    SREG = s;", "    return n;", "}", "",
                   f"int16_t {u}_read(void)", "{", "    if (rx_head == rx_tail)",
                   "        return -1;", "    uint8_t b = rx_buf[rx_tail];",
                   f"    rx_tail = (uint16_t)((rx_tail + 1) % {U}_RX_SIZE);", "    return b;",
                   "}", "", f"uint8_t {u}_getc(void)", "{", "    int16_t b;",
                   f"    while ((b = {u}_read()) < 0)", "        ;", "    return (uint8_t)b;",
                   "}", ""]
        elif rx:
            cc += [f"uint16_t {u}_available(void)", "{",
                   f"    return ({U}.{rxc}) ? 1 : 0;", "}", "",
                   f"int16_t {u}_read(void)", "{",
                   f"    if (!({U}.{rxc}))", "        return -1;",
                   f"    return {U}.RXDATAL;", "}", "", f"uint8_t {u}_getc(void)", "{",
                   f"    while (!({U}.{rxc}))", "        ;",
                   f"    return {U}.RXDATAL;", "}", ""]
        cc += _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    def _usart_mspi(self, u, fs, reg, real):
        """USART as an SPI host (MSPI): XCK = SCK, TXD = MOSI, RXD = MISO."""
        c = self.c
        s = c[u]
        U = u.upper()
        m = int(s["spi_mode"])
        h = [f"void {u}_init(void);", "/* sends a byte and returns the one received */",
             f"uint8_t {u}_transfer(uint8_t b);",
             "/* len bytes: tx (NULL: 0xFF) out, rx (NULL: dropped) in */",
             f"void {u}_transfer_buf(const uint8_t *tx, uint8_t *rx, uint16_t len);"]
        where = ", ".join(f"{FUNCS[x][1].split()[-1]} {p}" for x, p in sorted(fs.items()))
        hdr = _header(f"{u}.h", f"{U} as SPI host ({where}), mode {m}", h)
        cc = _head(f"{u}.c", f"{U}: SPI host (MSPI), {fmt_hz(real)}, route {c['routes'][u]}",
                   ("Chip selects: GPIO outputs with a name (gpio.h), low while selected.",)) + \
            ["#include <avr/io.h>", f'#include "{u}.h"', ""] + _ub("includes", "") + [""] + \
            [f"void {u}_init(void)", "{"] + _route_lines(c, U)
        outs = [fs[x] for x in (f"{u}_txd", f"{u}_xck") if x in fs]
        cc += _dirset(outs)
        if m >= 2 and f"{u}_xck" in fs:
            p = fs[f"{u}_xck"]
            cc.append(f"    PORT{p[1]}.PIN{p[2]}CTRL |= PORT_INVEN_bm;   /* CPOL 1: XCK idles "
                      "high */")
        dre, rxc = _usart_flags(c)
        if feat(c, "usart2"):                   # AVR LA
            cc += [f"    {U}.BAUD = {reg};   /* SCK {fmt_hz(real)} */",
                   f"    {U}.CTRLA = USART_CMODE_SPIHOST_gc;",
                   f"    {U}.CTRLB = USART_RXEN_bm | USART_TXEN_bm;",
                   f"    {U}.CTRLC = " + ("USART_DORD_LSB_gc" if s["order"] == "lsb" else
                                         "USART_DORD_MSB_gc") +
                   (" | USART_CPHA_TRAILEDGE_gc;" if m & 1 else " | USART_CPHA_LEADEDGE_gc;"),
                   f"    {U}.CTRLA |= USART_ENABLE_bm;"]
        else:
            ctrlc = ["USART_CMODE_MSPI_gc"] + (["USART_UDORD_bm"] if s["order"] == "lsb" else []) + \
                (["USART_UCPHA_bm"] if m & 1 else [])
            cc += [f"    {U}.BAUD = {reg};   /* SCK {fmt_hz(real)} */",
                   f"    {U}.CTRLC = {' | '.join(ctrlc)};",
                   f"    {U}.CTRLB = USART_RXEN_bm | USART_TXEN_bm;"]
        cc += _ub("init") + ["}", "",
               f"uint8_t {u}_transfer(uint8_t b)", "{",
               f"    while (!({U}.{dre}))", "        ;",
               f"    {U}.TXDATAL = b;", f"    while (!({U}.{rxc}))", "        ;",
               f"    return {U}.RXDATAL;", "}", "",
               f"void {u}_transfer_buf(const uint8_t *tx, uint8_t *rx, uint16_t len)", "{",
               "    for (uint16_t i = 0; i < len; i++) {",
               f"        uint8_t b = {u}_transfer(tx ? tx[i] : 0xFF);",
               "        if (rx)", "            rx[i] = b;", "    }", "}", ""] + \
            _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── SPI ──
    def spi(self, sp):
        c = self.c
        s = c[sp]
        S = sp.upper()
        fs = funcs_of(c, sp)
        if s.get("role") == "client":
            return self._spi_client(sp, fs)
        presc, x2 = spi_div_bits(int(s["div"]))
        h = [f"void {sp}_init(void);", "/* sends a byte and returns the one received */",
             f"uint8_t {sp}_transfer(uint8_t b);",
             "/* len bytes: tx (NULL: 0xFF) out, rx (NULL: dropped) in */",
             f"void {sp}_transfer_buf(const uint8_t *tx, uint8_t *rx, uint16_t len);"]
        where = ", ".join(f"{FUNCS[x][1].split()[-1]} {p}" for x, p in sorted(fs.items()))
        hdr = _header(f"{sp}.h", f"{S} master ({where}), mode {s['mode']}", h)
        a = ["SPI_MASTER_bm", f"SPI_PRESC_{presc}_gc"] + (["SPI_CLK2X_bm"] if x2 else []) + \
            (["SPI_DORD_bm"] if s["order"] == "lsb" else []) + ["SPI_ENABLE_bm"]
        outs = [fs[x] for x in (f"{sp}_mosi", f"{sp}_sck") if x in fs]
        cc = _head(f"{sp}.c", f"{S} master, route {c['routes'][sp]}",
                   ("Chip selects: GPIO outputs with a name (gpio.h), low while selected.",)) + \
            ["#include <avr/io.h>", f'#include "{sp}.h"', ""] + _ub("includes", "") + [""]
        cc += [f"void {sp}_init(void)", "{"] + _route_lines(c, S) + _dirset(outs) + \
            [f"    {S}.CTRLB = SPI_SSD_bm | SPI_MODE_{s['mode']}_gc;   /* no SS: a GPIO "
             "selects */",
             f"    {S}.CTRLA = {' | '.join(a)};   /* SCK = clock / {s['div']} */"] + \
            _ub("init") + ["}", "",
                           f"uint8_t {sp}_transfer(uint8_t b)", "{", f"    {S}.DATA = b;",
                           f"    while (!({S}.INTFLAGS & SPI_IF_bm))", "        ;",
                           f"    return {S}.DATA;", "}", "",
                           f"void {sp}_transfer_buf(const uint8_t *tx, uint8_t *rx, "
                           "uint16_t len)", "{",
                           "    for (uint16_t i = 0; i < len; i++) {",
                           f"        uint8_t b = {sp}_transfer(tx ? tx[i] : 0xFF);",
                           "        if (rx)", "            rx[i] = b;", "    }", "}", ""] + \
            _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    def _spi_client(self, sp, fs):
        c = self.c
        s = c[sp]
        S = sp.upper()
        n = int(s["rx_buf"])
        h = [f"void {sp}_init(void);",
             "/* the bytes the host sent: the number waiting, the next one or -1 */",
             f"uint16_t {sp}_available(void);", f"int16_t {sp}_read(void);",
             "/* the byte the host gets at its next transfer */",
             f"void {sp}_set_reply(uint8_t b);"]
        where = ", ".join(f"{FUNCS[x][1].split()[-1]} {p}" for x, p in sorted(fs.items()))
        hdr = _header(f"{sp}.h", f"{S} client ({where}), mode {s['mode']}", h)
        a = (["SPI_DORD_bm"] if s["order"] == "lsb" else []) + ["SPI_ENABLE_bm"]
        miso = [fs[f"{sp}_miso"]] if f"{sp}_miso" in fs else []
        cc = _head(f"{sp}.c", f"{S} client: the host selects it with SS, route "
                   f"{c['routes'][sp]}") + \
            ["#include <avr/io.h>", "#include <avr/interrupt.h>", f'#include "{sp}.h"', ""] + \
            _ub("includes", "") + ["",
             f"#define {S}_RX_SIZE {n}", f"static volatile uint8_t rx_buf[{S}_RX_SIZE];",
             "static volatile uint16_t rx_head, rx_tail;",
             f"static volatile uint8_t reply = 0x{int(s['reply']) & 0xFF:02X};", "",
             f"ISR({S}_INT_vect)", "{", f"    uint8_t b = {S}.DATA;   /* clears the flag */",
             f"    {S}.DATA = reply;   /* for the next byte */",
             f"    uint16_t next = (uint16_t)((rx_head + 1) % {S}_RX_SIZE);",
             "    if (next != rx_tail) {", "        rx_buf[rx_head] = b;", "        rx_head = next;",
             "    }"] + _ub(f"{sp}_rx") + ["}", "",
             f"void {sp}_init(void)", "{"] + _route_lines(c, S) + _dirset(miso) + \
            [f"    {S}.CTRLB = SPI_MODE_{s['mode']}_gc;",
             f"    {S}.DATA = reply;", f"    {S}.INTCTRL = SPI_IE_bm;",
             f"    {S}.CTRLA = {' | '.join(a)};   /* client: SCK and SS from the host */"] + \
            _ub("init") + ["}", "",
             f"uint16_t {sp}_available(void)", "{", "    uint8_t s = SREG;", "    cli();",
             f"    uint16_t k = (uint16_t)((rx_head + {S}_RX_SIZE - rx_tail) % {S}_RX_SIZE);",
             "    SREG = s;", "    return k;", "}", "",
             f"int16_t {sp}_read(void)", "{", "    if (rx_head == rx_tail)", "        return -1;",
             "    uint8_t b = rx_buf[rx_tail];",
             f"    rx_tail = (uint16_t)((rx_tail + 1) % {S}_RX_SIZE);", "    return b;", "}", "",
             f"void {sp}_set_reply(uint8_t b)", "{", "    reply = b;", "}", ""] + \
            _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    def _twi_client(self, tw, fs):
        c = self.c
        s = c[tw]
        T = tw.upper()
        n = int(s["regs"])
        adr = int(s["address"]) & 0x7F
        h = [f"void {tw}_init(void);",
             "/* the client's registers: the host writes the register number, then data; "
             "a read returns the data from that number on */",
             f"#define {T}_REGS {n}", f"extern volatile uint8_t {tw}_regs[{T}_REGS];"]
        where = ", ".join(f"{FUNCS[x][1].split()[-1]} {p}" for x, p in sorted(fs.items()))
        hdr = _header(f"{tw}.h", f"{T} client (I2C target) at 0x{adr:02X} ({where})", h)
        cc = _head(f"{tw}.c", f"{T} client at address 0x{adr:02X}, route {c['routes'][tw]}") + \
            ["#include <avr/io.h>", "#include <avr/interrupt.h>", f'#include "{tw}.h"', ""] + \
            _ub("includes", "") + ["",
             f"volatile uint8_t {tw}_regs[{T}_REGS];",
             "static uint8_t reg;          /* the register of the next byte */",
             "static uint8_t first;        /* the next byte written is the register number */",
             "static uint8_t sent;         /* bytes sent in this read */",
             "",
             f"ISR({T}_TWIS_vect)", "{", f"    uint8_t st = {T}.SSTATUS;",
             "    if (st & (TWI_COLL_bm | TWI_BUSERR_bm)) {",
             f"        {T}.SSTATUS = TWI_COLL_bm | TWI_BUSERR_bm;",
             f"        {T}.SCTRLB = TWI_SCMD_COMPTRANS_gc;", "        return;", "    }",
             "    if (st & TWI_APIF_bm) {",
             "        if (st & TWI_AP_bm) {           /* its address */",
             "            first = !(st & TWI_DIR_bm);",
             "            sent = 0;",
             f"            {T}.SCTRLB = TWI_SCMD_RESPONSE_gc;   /* ACK */",
             "        } else {                        /* stop */",
             f"            {T}.SSTATUS = TWI_APIF_bm;"] + _ub(f"{tw}_stop", "            ") + [
             f"            {T}.SCTRLB = TWI_SCMD_COMPTRANS_gc;", "        }",
             "    } else if (st & TWI_DIF_bm) {",
             "        if (st & TWI_DIR_bm) {          /* the host reads */",
             "            if (sent && (st & TWI_RXACK_bm)) {   /* the host is done (NACK) */",
             f"                {T}.SCTRLB = TWI_SCMD_COMPTRANS_gc;", "                return;",
             "            }", "            sent++;",
             f"            {T}.SDATA = {tw}_regs[reg % {T}_REGS];", "            reg++;",
             f"            {T}.SCTRLB = TWI_SCMD_RESPONSE_gc;",
             "        } else {                        /* the host writes */",
             f"            uint8_t b = {T}.SDATA;", "            if (first) {",
             "                reg = b;", "                first = 0;", "            } else {",
             f"                {tw}_regs[reg % {T}_REGS] = b;"] + _ub(f"{tw}_written", "                ") + [
             "                reg++;", "            }",
             f"            {T}.SCTRLB = TWI_SCMD_RESPONSE_gc;   /* ACK */", "        }", "    }",
             "}", "",
             f"void {tw}_init(void)", "{"] + _route_lines(c, T)
        if s["pullup"]:
            for p in sorted(fs.values()):
                cc.append(f"    PORT{p[1]}.PIN{p[2]}CTRL |= PORT_PULLUPEN_bm;   /* {p}: "
                          "the internal pull-up (weak) */")
        cc += [f"    {T}.SADDR = 0x{adr << 1:02X};   /* 0x{adr:02X} << 1 */",
               f"    {T}.SCTRLA = TWI_DIEN_bm | TWI_APIEN_bm | TWI_PIEN_bm | TWI_ENABLE_bm;"] + \
            _ub("init") + ["}", ""] + _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── TWI ──
    def twi(self, tw):
        c = self.c
        s = c[tw]
        T = tw.upper()
        fs = funcs_of(c, tw)
        if s.get("role") == "client":
            return self._twi_client(tw, fs)
        reg, real = twi_baud(self.f, s["freq"]) or (0, 0)
        h = [f"void {tw}_init(void);",
             "/* address: 7 bit; the functions return 0, or -1 on a NACK / bus error"
             + (" / time-out" if s["timeout"] else "") + " */",
             f"int {tw}_write(uint8_t address, const uint8_t *data, uint16_t len, "
             "uint8_t stop);",
             f"int {tw}_read(uint8_t address, uint8_t *data, uint16_t len);",
             "/* writes wlen bytes (a register number), then reads rlen bytes (repeated "
             "start) */",
             f"int {tw}_write_read(uint8_t address, const uint8_t *wdata, uint16_t wlen, "
             "uint8_t *rdata, uint16_t rlen);",
             f"void {tw}_stop(void);"]
        where = ", ".join(f"{FUNCS[x][1].split()[-1]} {p}" for x, p in sorted(fs.items()))
        hdr = _header(f"{tw}.h", f"{T} host (I2C master; {where}), {fmt_hz(s['freq'])}", h)
        cc = _head(f"{tw}.c", f"{T} host (I2C master), route {c['routes'][tw]}") + \
            ["#include <avr/io.h>", f'#include "{tw}.h"', ""] + _ub("includes", "") + [""]
        if s["timeout"]:
            cc += [f"#define {T}_TIMEOUT 50000UL          /* loops of the wait */", ""]
        cc += [f"static int {tw}_wait(void)", "{"]
        if s["timeout"]:
            cc += [f"    uint32_t n = {T}_TIMEOUT;",
                   f"    while (!({T}.MSTATUS & (TWI_WIF_bm | TWI_RIF_bm)))",
                   "        if (--n == 0)", "            return -1;"]
        else:
            cc += [f"    while (!({T}.MSTATUS & (TWI_WIF_bm | TWI_RIF_bm)))", "        ;"]
        cc += [f"    if ({T}.MSTATUS & (TWI_BUSERR_bm | TWI_ARBLOST_bm))", "        return -1;",
               "    return 0;", "}", "",
               f"void {tw}_stop(void)", "{", f"    {T}.MCTRLB = TWI_MCMD_STOP_gc;", "}", "",
               f"void {tw}_init(void)", "{"] + _route_lines(c, T)
        if s["pullup"]:
            for p in sorted(fs.values()):
                cc.append(f"    PORT{p[1]}.PIN{p[2]}CTRL |= PORT_PULLUPEN_bm;   /* {p}: "
                          "the internal pull-up (weak) */")
        if s["freq"] > 400_000:
            cc.append(f"    {T}.CTRLA = TWI_FMPEN_bm;   /* Fast mode plus */")
        cc += [f"    {T}.MBAUD = {reg};   /* SCL {fmt_hz(real)} (rise time {TWI_RISE_NS} ns) */",
               f"    {T}.MCTRLA = TWI_ENABLE_bm;",
               f"    {T}.MSTATUS = TWI_BUSSTATE_IDLE_gc;"] + _ub("init") + ["}", "",
               f"int {tw}_write(uint8_t address, const uint8_t *data, uint16_t len, "
               "uint8_t stop)", "{",
               f"    {T}.MADDR = (uint8_t)(address << 1);",
               f"    if ({tw}_wait() || ({T}.MSTATUS & TWI_RXACK_bm)) {{",
               f"        {tw}_stop();", "        return -1;", "    }",
               "    for (uint16_t i = 0; i < len; i++) {", f"        {T}.MDATA = data[i];",
               f"        if ({tw}_wait() || ({T}.MSTATUS & TWI_RXACK_bm)) {{",
               f"            {tw}_stop();", "            return -1;", "        }", "    }",
               "    if (stop)", f"        {tw}_stop();", "    return 0;", "}", "",
               f"int {tw}_read(uint8_t address, uint8_t *data, uint16_t len)", "{",
               "    if (len == 0)", "        return 0;",
               f"    {T}.MADDR = (uint8_t)((address << 1) | 1);",
               "    for (uint16_t i = 0; i < len; i++) {",
               f"        if ({tw}_wait() || !({T}.MSTATUS & TWI_RIF_bm)) {{   /* NACK of "
               "the address */",
               f"            {tw}_stop();", "            return -1;", "        }",
               f"        data[i] = {T}.MDATA;",
               "        if (i + 1 < len)",
               f"            {T}.MCTRLB = TWI_ACKACT_ACK_gc | TWI_MCMD_RECVTRANS_gc;", "    }",
               f"    {T}.MCTRLB = TWI_ACKACT_NACK_gc | TWI_MCMD_STOP_gc;", "    return 0;",
               "}", "",
               f"int {tw}_write_read(uint8_t address, const uint8_t *wdata, uint16_t wlen, "
               "uint8_t *rdata, uint16_t rlen)", "{",
               f"    if ({tw}_write(address, wdata, wlen, 0))", "        return -1;",
               f"    return {tw}_read(address, rdata, rlen);   /* repeated start */", "}", ""] + \
            _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── timers ──
    def timer(self):
        c = self.c
        ts = [t for t in TIMERS + TCDS if has(c, t) and used(c, t)]
        h, cc = [], []
        for t in ts:
            T = t.upper()
            k = c[t]
            if t.startswith("tcd"):
                h += [f"void {t}_init(void);",
                      "/* the compare values (0 .. TOP); taken at the end of the cycle */",
                      f"void {t}_set_compare(uint16_t aset, uint16_t aclr, uint16_t bset, "
                      "uint16_t bclr);",
                      "/* duty cycle of WOA (and WOB) in percent, as on the TCD0 page */",
                      f"void {t}_set_duty(uint8_t a, uint8_t b);",
                      f"void {t}_start(void);", f"void {t}_stop(void);", ""]
                cc += self._tcd(t, k)
            elif t.startswith("tce"):
                h += [f"void {t}_init(void);",
                      "/* compare channel 0..3 in steps (0 .. PER) or percent */",
                      f"void {t}_set_compare(uint8_t ch, uint16_t value);",
                      f"void {t}_set_duty(uint8_t ch, uint8_t percent);",
                      f"void {t}_set_period(uint16_t per);",
                      f"static inline void {t}_start(void) {{ {T}.CTRLA |= TCE_ENABLE_bm; }}",
                      f"static inline void {t}_stop(void) {{ {T}.CTRLA &= "
                      "(uint8_t)~TCE_ENABLE_bm; }", ""]
                cc += self._tce(t, k)
            elif t.startswith("tcf"):
                h += [f"void {t}_init(void);"]
                if k["mode"] == "pwm8":
                    h += ["/* WO0 (ch 0) or WO1 (ch 1): compare 0 .. period (CMP2) or "
                          "percent */",
                          f"void {t}_set_compare(uint8_t ch, uint8_t value);",
                          f"void {t}_set_duty(uint8_t ch, uint8_t percent);"]
                else:
                    h += ["/* the compare value (24 bit): " + {
                        "frq": "WO0 toggles at it", "timer": "the period",
                        "ncopf": "the NCO increment", "ncofdc": "the NCO increment"}[
                            k["mode"]] + " */",
                        f"void {t}_set_compare(uint32_t value);"]
                h += [f"void {t}_start(void);", f"void {t}_stop(void);", ""]
                cc += self._tcf(t, k)
            elif t.startswith("tca") and k["mode"] == "split":
                h += [f"void {t}_init(void);",
                      "/* split mode: channel 0..2 (low byte timer) and 3..5 (high byte "
                      "timer), 0 .. 255 */",
                      f"void {t}_set_compare(uint8_t ch, uint8_t value);",
                      f"void {t}_set_duty(uint8_t ch, uint8_t percent);",
                      f"static inline void {t}_start(void) {{ {T}.SPLIT.CTRLA |= "
                      "TCA_SPLIT_ENABLE_bm; }",
                      f"static inline void {t}_stop(void) {{ {T}.SPLIT.CTRLA &= "
                      "(uint8_t)~TCA_SPLIT_ENABLE_bm; }", ""]
                cc += self._tca_split(t, k)
            elif t.startswith("tca"):
                h += [f"void {t}_init(void);",
                      "/* compare channel 0..2 in steps (0 .. PER) or percent */",
                      f"void {t}_set_compare(uint8_t ch, uint16_t value);",
                      f"void {t}_set_duty(uint8_t ch, uint8_t percent);",
                      f"void {t}_set_period(uint16_t per);",
                      f"static inline void {t}_start(void) {{ {T}.SINGLE.CTRLA |= "
                      "TCA_SINGLE_ENABLE_bm; }",
                      f"static inline void {t}_stop(void) {{ {T}.SINGLE.CTRLA &= "
                      "(uint8_t)~TCA_SINGLE_ENABLE_bm; }", ""]
                cc += self._tca(t, k)
            else:
                h += [f"void {t}_init(void);"]
                if k["mode"] == "pwm8":
                    h += [f"void {t}_set_duty(uint8_t percent);",
                          f"static inline void {t}_set_compare(uint8_t value) {{ "
                          f"{T}.CCMPH = value; }}"]
                if k["mode"] in TCB_MEASURE:
                    clk = timer_clock(self.c, t, self.f)
                    h += [f"#define {T}_CLOCK_HZ {int(clk)}UL   /* counts per second */",
                          "/* the last result (" + {
                              "capt": "the count at the event edge",
                              "frq": "the period: frequency = " + T + "_CLOCK_HZ / it",
                              "pw": "the pulse width in counts",
                              "frqpw": "the pulse width; " + t + "_period the period"}[
                              k["mode"]] + "); the interrupt sets " + t + "_new */",
                          f"extern volatile uint16_t {t}_capture;"] + \
                        ([f"extern volatile uint16_t {t}_period;"]
                         if k["mode"] == "frqpw" else []) + \
                        [f"extern volatile uint8_t {t}_new;"]
                if k["mode"] in ("single", "timeout"):
                    h.append(f"static inline void {t}_set_compare(uint16_t value) {{ "
                             f"{T}.CCMP = value; }}")
                h += [f"static inline void {t}_start(void) {{ {T}.CTRLA |= TCB_ENABLE_bm; }}",
                      f"static inline void {t}_stop(void) {{ {T}.CTRLA &= "
                      "(uint8_t)~TCB_ENABLE_bm; }", ""]
                cc += self._tcb(t, k)
        h.append("void timer_init(void);")
        hdr = _header("timer.h", "Timers: " + ", ".join(t.upper() for t in ts),
                      ["#include <avr/io.h>", ""] + h)
        out = _head("timer.c", "Timers (TCA / TCE: PWM / timer, TCB: 8 bit PWM / periodic "
                    "interrupt, TCD: PWM, TCF: frequency / timer)") + \
            ["#include <avr/io.h>", "#include <avr/interrupt.h>", "#include <avr/xmega.h>",
             '#include "timer.h"', ""] + _ub("includes", "") + [""]
        out += cc + ["void timer_init(void)", "{"] + [f"    {t}_init();" for t in ts] + \
            ["}", ""] + _ub("functions", "") + [""]
        return hdr, "\n".join(out)

    def _tca(self, t, k):
        c = self.c
        T = t.upper()
        fs = {f: p for f, p in funcs_of(c, t).items() if f[-1] in "012"}  # WO3..5: split
        chans = sorted(int(f[-1]) for f in fs)
        per = k["period"]
        wg = {"pwm": "SINGLESLOPE", "pwm_dual": "DSBOTTOM", "timer": "NORMAL"}[k["mode"]]
        b = [f"TCA_SINGLE_WGMODE_{wg}_gc"] + ([f"TCA_SINGLE_CMP{n}EN_bm" for n in chans]
                                             if k["mode"] != "timer" else [])
        hz = timer_freq(c, t, self.f)
        cc = [f"void {t}_init(void)", "{"] + _route_lines(c, T) + \
            (_dirset(sorted(fs.values())) if k["mode"] != "timer" else []) + \
            [f"    {T}.SINGLE.PER = {per};   /* {fmt_hz(hz)} */"]
        for n in range(3):
            v = round(k["duty"][n] * per / 100)
            if n in chans:
                cc.append(f"    {T}.SINGLE.CMP{n} = {v};   /* {k['duty'][n]} % at WO{n} "
                          f"({fs[f'{t}_wo{n}']}) */")
        cc.append(f"    {T}.SINGLE.CTRLB = {' | '.join(b)};")
        if k["irq"]:
            cc.append(f"    {T}.SINGLE.INTCTRL = TCA_SINGLE_OVF_bm;")
        cc += self._evact(t, k, f"{T}.SINGLE.EVCTRL", "TCA_SINGLE")
        cc += [f"    {T}.SINGLE.CTRLA = TCA_SINGLE_CLKSEL_DIV{k['presc']}_gc | "
               "TCA_SINGLE_ENABLE_bm;"] + _ub(f"{t}_init") + ["}", "",
               f"void {t}_set_compare(uint8_t ch, uint16_t value)", "{",
               "    if (ch == 0)", f"        {T}.SINGLE.CMP0BUF = value;",
               "    else if (ch == 1)", f"        {T}.SINGLE.CMP1BUF = value;",
               "    else if (ch == 2)", f"        {T}.SINGLE.CMP2BUF = value;", "}", "",
               f"void {t}_set_duty(uint8_t ch, uint8_t percent)", "{",
               f"    {t}_set_compare(ch, (uint16_t)((uint32_t){T}.SINGLE.PER * percent / "
               "100));", "}", "",
               f"void {t}_set_period(uint16_t per)", "{", f"    {T}.SINGLE.PERBUF = per;",
               "}", ""]
        if k["irq"]:
            cc += [f"ISR({T}_OVF_vect)", "{",
                   f"    {T}.SINGLE.INTFLAGS = TCA_SINGLE_OVF_bm;"] + \
                _ub(f"{t}_overflow") + ["}", ""]
        return cc

    def _tca_split(self, t, k):
        c = self.c
        T = t.upper()
        fs = funcs_of(c, t)
        chans = sorted(int(f[-1]) for f in fs)
        b = [f"TCA_SPLIT_{'L' if n < 3 else 'H'}CMP{n % 3}EN_bm" for n in chans]
        cc = [f"void {t}_init(void)", "{"] + _route_lines(c, T) + _dirset(sorted(fs.values())) + \
            [f"    {T}.SPLIT.CTRLD = TCA_SPLIT_SPLITM_bm;   /* two 8 bit timers */",
             f"    {T}.SPLIT.LPER = {k['period']};   /* low: {fmt_hz(timer_freq(c, t, self.f))} */",
             f"    {T}.SPLIT.HPER = {k['hperiod']};   /* high: "
             f"{fmt_hz(timer_freq(c, t, self.f, True))} */"]
        for n in chans:
            per = k["period"] if n < 3 else k["hperiod"]
            v = round(k["duty"][n] * per / 100)
            cc.append(f"    {T}.SPLIT.{'L' if n < 3 else 'H'}CMP{n % 3} = {v};   /* "
                      f"{k['duty'][n]} % at WO{n} ({fs[f'{t}_wo{n}']}) */")
        cc.append(f"    {T}.SPLIT.CTRLB = {' | '.join(b) if b else '0'};")
        if k["irq"]:
            cc.append(f"    {T}.SPLIT.INTCTRL = TCA_SPLIT_LUNF_bm;")
        cc += [f"    {T}.SPLIT.CTRLA = TCA_SPLIT_CLKSEL_DIV{k['presc']}_gc | "
               "TCA_SPLIT_ENABLE_bm;"] + _ub(f"{t}_init") + ["}", "",
               f"void {t}_set_compare(uint8_t ch, uint8_t value)", "{",
               "    switch (ch) {",
               f"    case 0: {T}.SPLIT.LCMP0 = value; break;",
               f"    case 1: {T}.SPLIT.LCMP1 = value; break;",
               f"    case 2: {T}.SPLIT.LCMP2 = value; break;",
               f"    case 3: {T}.SPLIT.HCMP0 = value; break;",
               f"    case 4: {T}.SPLIT.HCMP1 = value; break;",
               f"    case 5: {T}.SPLIT.HCMP2 = value; break;",
               "    default: break;", "    }", "}", "",
               f"void {t}_set_duty(uint8_t ch, uint8_t percent)", "{",
               f"    uint8_t per = ch < 3 ? {T}.SPLIT.LPER : {T}.SPLIT.HPER;",
               f"    {t}_set_compare(ch, (uint8_t)((uint16_t)per * percent / 100));", "}", ""]
        if k["irq"]:
            cc += [f"ISR({T}_OVF_vect)   /* LUNF: the low byte's underflow (the OVF vector) */", "{",
                   f"    {T}.SPLIT.INTFLAGS = TCA_SPLIT_LUNF_bm;"] + \
                _ub(f"{t}_underflow") + ["}", ""]
        return cc

    def _evact(self, t, k, reg, pre):
        """The event inputs A / B of a TCA (single mode) or TCE."""
        bits, txt = [], []
        for x, opts in (("a", EVACT_A), ("b", EVACT_B)):
            act = k[f"evact_{x}"]
            if act == "off":
                continue
            X = x.upper()
            bits += [f"{pre}_CNT{X}EI_bm", f"{pre}_EVACT{X}_{act}_gc"]
            txt.append(f"{X}: channel {k[f'ev_ch_{x}']}, {dict(opts)[act].lower()}")
        if not bits:
            return []
        return [f"    {reg} = {' | '.join(bits)};   /* events {'; '.join(txt)} */"]

    def _tce(self, t, k):
        c = self.c
        T = t.upper()
        fs = funcs_of(c, t)
        dti = k["dti"] and has(c, "wex0") and k["mode"] != "timer"
        if dti:                                 # channel n: WO(2n) low side, WO(2n+1) high
            chans = sorted({int(f[-1]) // 2 for f in fs})
        else:
            chans = sorted(int(f[-1]) for f in fs if f[-1] in "0123")
        outs = sorted(p for f, p in fs.items() if dti or f[-1] in "0123")
        per = k["period"]
        wg = {"pwm": "SINGLESLOPE", "pwm_dual": "DSBOTTOM", "timer": "NORMAL"}[k["mode"]]
        b = [f"TCE_WGMODE_{wg}_gc"] + ([f"TCE_CMP{n}EN_bm" for n in chans]
                                      if k["mode"] != "timer" else [])
        hz = timer_freq(c, t, self.f)
        cc = [f"void {t}_init(void)", "{"] + _route_lines(c, T) + \
            (_dirset(outs) if k["mode"] != "timer" else []) + \
            [f"    {T}.PER = {per};   /* {fmt_hz(hz)} */"]
        for n in chans:
            v = round(k["duty"][n] * per / 100)
            ws = [f"WO{x}" for x in ((2 * n, 2 * n + 1) if dti else (n,))]
            cc.append(f"    {T}.CMP{n} = {v};   /* {k['duty'][n]} % at {' / '.join(ws)} */")
        cc.append(f"    {T}.CTRLB = {' | '.join(b)};")
        if dti:
            ov = [f"WEX_OUTOVEN{f[-1]}_bm" for f in sorted(fs)]
            cc += ["    /* WEX0: dead time, CMPn drives WO(2n) (low side) and WO(2n+1) "
                   "(high side) */",
                   f"    WEX0.DTLS = {int(k['dead_ls'])};   /* low side: clocks of CLK_PER */",
                   f"    WEX0.DTHS = {int(k['dead_hs'])};   /* high side */",
                   f"    WEX0.OUTOVEN = {' | '.join(ov) if ov else '0'};",
                   "    WEX0.CTRLA = WEX_INMX_DIRECT_gc | " +
                   " | ".join(f"WEX_DTI{n}EN_bm" for n in chans) + ";"
                   if chans else "    WEX0.CTRLA = WEX_INMX_DIRECT_gc;"]
        if k["irq"]:
            cc.append(f"    {T}.INTCTRL = TCE_OVF_bm;")
        cc += self._evact(t, k, f"{T}.EVCTRL", "TCE")
        cc += [f"    {T}.CTRLA = TCE_CLKSEL_DIV{k['presc']}_gc | TCE_ENABLE_bm;"] + \
            _ub(f"{t}_init") + ["}", "",
               f"void {t}_set_compare(uint8_t ch, uint16_t value)", "{",
               "    switch (ch) {",
               ] + [f"    case {n}: {T}.CMP{n}BUF = value; break;"
                    for n in range(feat(c, "tce_ch") or 4)] + [
               "    default: break;", "    }", "}", "",
               f"void {t}_set_duty(uint8_t ch, uint8_t percent)", "{",
               f"    {t}_set_compare(ch, (uint16_t)((uint32_t){T}.PER * percent / 100));",
               "}", "",
               f"void {t}_set_period(uint16_t per)", "{", f"    {T}.PERBUF = per;", "}", ""]
        if k["irq"]:
            cc += [f"ISR({T}_OVF_vect)", "{", f"    {T}.INTFLAGS = TCE_OVF_bm;"] + \
                _ub(f"{t}_overflow") + ["}", ""]
        return cc

    def _tcf(self, t, k):
        """TCF0 of the AVR EB. Frequency and timer from CMP (24 bit); 8 bit PWM: duty of WO0
        in CMP0, of WO1 in CMP1, the period in CMP2; NCO: CNT += CMP each clock, WO0 at the
        overflow of the 24 bit CNT (a pulse of WGPULSE clocks or a 50 % square)."""
        c = self.c
        T = t.upper()
        fs = funcs_of(c, t)
        mode = k["mode"]
        outs = [f for f in (f"{t}_wo0", f"{t}_wo1") if f in fs and mode != "timer" and
                (mode == "pwm8" or f.endswith("wo0"))]
        hz = timer_freq(c, t, self.f)
        clk = k["clock"].upper()
        wg = {"frq": "FRQ", "timer": "FRQ", "pwm8": "PWM8", "ncopf": "NCOPF",
              "ncofdc": "NCOFDC"}[mode]
        cc = [f"void {t}_init(void)", "{"] + _route_lines(c, T) + \
            _dirset([fs[f] for f in outs]) + \
            [f"    {T}.CTRLB = TCF_WGMODE_{wg}_gc | TCF_CLKSEL_{clk}_gc;"]
        top = int(k["period"])
        if mode == "pwm8":
            d = [min(top + 1, round(int(x) * (top + 1) / 100)) for x in k["duty"]]
            d = [min(255, x) for x in d]
            cc.append(f"    {T}.CMP = ((uint32_t){top} << 16) | ((uint32_t){d[1]} << 8) | "
                      f"{d[0]};   /* period {top + 1} steps: {fmt_hz(hz)}, WO0 "
                      f"{k['duty'][0]} %, WO1 {k['duty'][1]} % */")
        elif mode in ("ncopf", "ncofdc"):
            cc.append(f"    {T}.CMP = {top}UL;   /* NCO increment: WO0 {fmt_hz(hz)} */")
        else:
            cc.append(f"    {T}.CMP = {top}UL;   /* " +
                      (f"WO0 {fmt_hz(hz)}" if mode == "frq" else fmt_hz(hz)) + " */")
        en = [f"TCF_WO{f[-1]}EN_bm" for f in outs]
        if mode == "ncopf" and outs:
            en.append(f"TCF_WGPULSE_CLK{int(k['pulse'])}_gc")
        if en:
            cc.append(f"    {T}.CTRLC = {' | '.join(en)};")
        flag = "TCF_CMP0_bm" if mode in ("frq", "timer") else "TCF_OVF_bm"
        if k["irq"]:
            cc.append(f"    {T}.INTCTRL = {flag};")
        cc += [f"    while ({T}.STATUS & TCF_CTRLABUSY_bm)   /* its own clock domain */",
               "        ;",
               f"    {T}.CTRLA = TCF_PRESC_DIV{k['presc']}_gc | TCF_ENABLE_bm;"] + \
            _ub(f"{t}_init") + ["}", ""]
        if mode == "pwm8":
            cc += [f"void {t}_set_compare(uint8_t ch, uint8_t value)", "{",
                   "    if (ch == 0) {", f"        while ({T}.STATUS & TCF_CMP0BUSY_bm)",
                   "            ;", f"        {T}.CMP0 = value;", "    } else {",
                   f"        while ({T}.STATUS & TCF_CMP1BUSY_bm)", "            ;",
                   f"        {T}.CMP1 = value;", "    }", "}", "",
                   f"void {t}_set_duty(uint8_t ch, uint8_t percent)", "{",
                   "    uint16_t v;", "    if (percent > 100)", "        percent = 100;",
                   f"    v = (uint16_t)(((uint32_t)percent * {top + 1}U + 50) / 100);",
                   f"    {t}_set_compare(ch, v > 255 ? 255 : (uint8_t)v);", "}", ""]
        else:
            cc += [f"void {t}_set_compare(uint32_t value)", "{",
                   f"    while ({T}.STATUS & TCF_CMP0BUSY_bm)", "        ;",
                   f"    {T}.CMP = value;", "}", ""]
        cc += [f"void {t}_start(void)", "{", f"    while ({T}.STATUS & TCF_CTRLABUSY_bm)",
               "        ;", f"    {T}.CTRLA |= TCF_ENABLE_bm;", "}", "",
               f"void {t}_stop(void)", "{", f"    while ({T}.STATUS & TCF_CTRLABUSY_bm)",
               "        ;", f"    {T}.CTRLA &= (uint8_t)~TCF_ENABLE_bm;", "}", ""]
        if k["irq"]:
            cc += [f"ISR({T}_INT_vect)", "{", f"    {T}.INTFLAGS = {flag};"] + \
                _ub(f"{t}_period") + ["}", ""]
        return cc

    def _tcd(self, t, k):
        c = self.c
        T = t.upper()
        fs = funcs_of(c, t)
        aset, aclr, bset, bclr = tcd_compare(c)
        en = [f"TCD_CMP{f[-1].upper()}EN_bm" for f in sorted(fs)]
        hz = timer_freq(c, t, self.f)
        clk = {"clkper": "CLKPER", "oschf": "OSCHF", "extclk": "EXTCLK"}[k["clock"]]
        comp = k["outputs"] == "complementary"
        cc = [f"void {t}_init(void)", "{"] + _route_lines(c, T) + \
            _dirset(sorted(fs.values())) + \
            [f"    {T}.CTRLB = TCD_WGMODE_ONERAMP_gc;   /* one ramp: 0 .. CMPBCLR */",
             f"    {T}.CTRLC = TCD_CMPDSEL_PWMB_gc | TCD_CMPCSEL_PWMA_gc;   /* WOC = WOA, "
             "WOD = WOB */",
             f"    {T}.CMPASET = {aset};", f"    {T}.CMPACLR = {aclr};   /* WOA: "
             f"{k['duty_a']} % */",
             f"    {T}.CMPBSET = {bset};" + (f"   /* WOB: the rest, dead time {k['dead']} */"
                                             if comp else f"   /* WOB: {k['duty_b']} % */"),
             f"    {T}.CMPBCLR = {bclr};   /* TOP: {fmt_hz(hz)} */",
             f"    _PROTECTED_WRITE({T}.FAULTCTRL, {' | '.join(en) if en else '0'});   "
             "/* the outputs */"]
        if k["irq"]:
            cc.append(f"    {T}.INTCTRL = TCD_OVF_bm;")
        cc += [f"    while (!({T}.STATUS & TCD_ENRDY_bm))", "        ;",
               f"    {T}.CTRLA = TCD_CLKSEL_{clk}_gc | TCD_CNTPRES_DIV{k['cntpres']}_gc | "
               f"TCD_SYNCPRES_DIV{k['syncpres']}_gc | TCD_ENABLE_bm;"] + \
            _ub(f"{t}_init") + ["}", "",
               f"void {t}_set_compare(uint16_t aset, uint16_t aclr, uint16_t bset, "
               "uint16_t bclr)", "{",
               f"    {T}.CMPASET = aset;", f"    {T}.CMPACLR = aclr;",
               f"    {T}.CMPBSET = bset;", f"    {T}.CMPBCLR = bclr;",
               f"    while (!({T}.STATUS & TCD_CMDRDY_bm))", "        ;",
               f"    {T}.CTRLE = TCD_SYNCEOC_bm;   /* the new values at the end of the "
               "cycle */", "}", "",
               f"void {t}_set_duty(uint8_t a, uint8_t b)", "{",
               f"    uint16_t top = {T}.CMPBCLR;",
               "    uint16_t na = (uint16_t)(((uint32_t)top + 1) * a / 100);"]
        if comp:
            dt = int(k["dead"])
            cc += ["    (void)b;                         /* WOB: the rest of the period */",
                   f"    if (na < {dt + 1})", f"        na = {dt + 1};",
                   f"    if (na > top - {dt})", f"        na = top - {dt};",
                   f"    {t}_set_compare({dt}, na, na + {dt}, top);", "}", ""]
        else:
            cc += ["    uint16_t nb = (uint16_t)(((uint32_t)top + 1) * b / 100);",
                   "    if (na > top)", "        na = top;",
                   "    if (nb > top)", "        nb = top;",
                   f"    {t}_set_compare(0, na, top - nb, top);", "}", ""]
        cc += [f"void {t}_start(void)", "{", f"    while (!({T}.STATUS & TCD_ENRDY_bm))",
               "        ;", f"    {T}.CTRLA |= TCD_ENABLE_bm;", "}", "",
               f"void {t}_stop(void)", "{", f"    {T}.CTRLA &= (uint8_t)~TCD_ENABLE_bm;", "}",
               ""]
        if k["irq"]:
            cc += [f"ISR({T}_OVF_vect)", "{", f"    {T}.INTFLAGS = TCD_OVF_bm;"] + \
                _ub(f"{t}_overflow") + ["}", ""]
        return cc

    def _tcb(self, t, k):
        c = self.c
        T = t.upper()
        fs = funcs_of(c, t)
        hz = timer_freq(c, t, self.f)
        cc = [f"void {t}_init(void)", "{"] + _route_lines(c, T)
        mode = k["mode"]
        measure = mode in TCB_MEASURE
        if mode == "pwm8":
            if fs:
                cc += _dirset(sorted(fs.values()))
            duty = round(k["duty"] * (k["period"] + 1) / 100)
            cc += [f"    {T}.CCMPL = {k['period']};   /* period: {fmt_hz(hz)} */",
                   f"    {T}.CCMPH = {min(duty, 255)};   /* {k['duty']} % */",
                   f"    {T}.CTRLB = TCB_CNTMODE_PWM8_gc" + (" | TCB_CCMPEN_bm;" if fs
                                                              else ";")]
        elif mode in TCB_EV_MODES:
            clk = timer_clock(c, t, self.f)
            if mode == "single" and fs:
                cc += _dirset(sorted(fs.values()))
            if mode in ("single", "timeout"):
                cc.append(f"    {T}.CCMP = {k['period']};   /* " + (
                    "the pulse" if mode == "single" else "the time-out") +
                    f": {k['period'] / clk * 1e6:.6g} us */")
            edge = "falling" if k["edge"] else "rising"
            ev = ["TCB_CAPTEI_bm"] + (["TCB_EDGE_bm"] if k["edge"] else []) + \
                (["TCB_FILTER_bm"] if k["filter"] else [])
            cc += [f"    {T}.EVCTRL = {' | '.join(ev)};   /* event channel {k['ev_ch']}, "
                   f"{edge} edge" + (", noise filter" if k["filter"] else "") + " */",
                   f"    {T}.CTRLB = TCB_CNTMODE_{mode.upper()}_gc" +
                   (" | TCB_CCMPEN_bm;" if mode == "single" and fs else ";")]
        else:
            cc += [f"    {T}.CCMP = {k['period']};   /* {fmt_hz(hz)} */",
                   f"    {T}.CTRLB = TCB_CNTMODE_INT_gc;"]
        if k["irq"] or measure:
            cc.append(f"    {T}.INTCTRL = TCB_CAPT_bm;")
        cc += [f"    {T}.CTRLA = TCB_CLKSEL_{k['clock'].upper()}_gc | TCB_ENABLE_bm;"] + \
            _ub(f"{t}_init") + ["}", ""]
        if k["mode"] == "pwm8":
            cc += [f"void {t}_set_duty(uint8_t percent)", "{",
                   f"    {T}.CCMPH = (uint8_t)(((uint16_t){T}.CCMPL + 1) * percent / 100);",
                   "}", ""]
        if measure:
            res = {"capt": [f"    {t}_capture = {T}.CCMP;   /* the count at the edge */"],
                   "frq": [f"    {t}_capture = {T}.CCMP;   /* the period in counts */"],
                   "pw": [f"    {t}_capture = {T}.CCMP;   /* the pulse width in counts */"],
                   "frqpw": [f"    {t}_period = {T}.CNT;   /* the period in counts */",
                             f"    {t}_capture = {T}.CCMP;   /* the pulse width in counts */"]
                   }[mode]
            cc = [f"volatile uint16_t {t}_capture;"] + \
                ([f"volatile uint16_t {t}_period;"] if mode == "frqpw" else []) + \
                [f"volatile uint8_t {t}_new;", ""] + cc
            cc += [f"ISR({T}_INT_vect)", "{"] + res + [f"    {T}.INTFLAGS = TCB_CAPT_bm;",
                                                    f"    {t}_new = 1;"] + \
                _ub(f"{t}_capture") + ["}", ""]
        elif k["irq"]:
            cc += [f"ISR({T}_INT_vect)", "{", f"    {T}.INTFLAGS = TCB_CAPT_bm;"] + \
                _ub(f"{t}_timeout" if mode == "timeout" else f"{t}_pulse" if mode == "single"
                    else f"{t}_period") + ["}", ""]
        return cc

    # ── ADC ──
    def adc(self):
        if adc_new(self.c):
            return self._adc_new()
        c = self.c
        a = c["adc"]
        div = adc_div(c, self.f)
        chans = adc_channels(c)
        mv = ref_mv(c, a["ref"])
        acc = int(a["accum"])
        bits = int(a["res"])
        h = [f"#define ADC_CH_{n} {m}" for n, m in chans] + \
            ["", f"#define ADC_VREF_MV {mv}UL", f"#define ADC_BITS {bits}", "",
             "void adc_init(void);",
             "/* a conversion of a channel (ADC_CH_x): 0 .. " + f"{(1 << bits) - 1}" +
             (f" (the mean of {acc} samples)" if acc > 1 else "") + " */",
             "uint16_t adc_read(uint8_t ch);", "/* the same in mV */",
             "uint16_t adc_read_mv(uint8_t ch);"]
        ev = a["start"] == "event"
        if ev:
            h = h[:-5] + self._adc_ev_h(bits, acc)
        hdr = _header("adc.h", f"ADC0: {bits} bit, reference "
                      f"{dict(ADC_REFS)[a['ref']]}", h)
        cc = _head("adc.c", f"ADC0: {bits} bit, single ended" + (
            f", started by event channel {a['ev_ch']}" if ev else "")) + \
            ["#include <avr/io.h>"] + (["#include <avr/interrupt.h>"] if ev else []) + \
            ['#include "adc.h"', ""] + _ub("includes", "") + [""]
        if ev:
            cc += ["volatile uint16_t adc_value;", "volatile uint8_t adc_new;", ""]
        cc += ["void adc_init(void)", "{",
               f"    VREF.ADC0REF = VREF_REFSEL_{REF_GC[a['ref']]}_gc;",
               f"    ADC0.CTRLC = ADC_PRESC_DIV{div}_gc;   /* ADC clock "
               f"{fmt_hz(self.f / div)} */",
               f"    ADC0.SAMPCTRL = {int(a['samplen'])};",
               "    ADC0.CTRLB = " + (f"ADC_SAMPNUM_ACC{acc}_gc;" if acc > 1 else
                                     "ADC_SAMPNUM_NONE_gc;"),
               f"    ADC0.CTRLA = ADC_RESSEL_{bits}BIT_gc | ADC_ENABLE_bm;"]
        if ev:
            cc += [f"    ADC0.MUXPOS = ADC_CH_{a['ev_in']};",
                   "    ADC0.INTCTRL = ADC_RESRDY_bm;",
                   f"    ADC0.EVCTRL = ADC_STARTEI_bm;   /* a conversion at each event of "
                   f"channel {a['ev_ch']} */"] + _ub("init") + \
                ["}", "", "ISR(ADC0_RESRDY_vect)", "{",
                 "    adc_value = (uint16_t)(ADC0.RES" + (f" / {acc}" if acc > 1 else "") +
                 ");   /* reading RES clears the flag */", "    adc_new = 1;"] + \
                _ub("adc_result") + ["}", ""] + _ub("functions", "") + [""]
            return hdr, "\n".join(cc)
        cc += _ub("init") + \
            ["}", "", "uint16_t adc_read(uint8_t ch)", "{", "    ADC0.MUXPOS = ch;",
             "    ADC0.COMMAND = ADC_STCONV_bm;", "    while (!(ADC0.INTFLAGS & ADC_RESRDY_bm))",
             "        ;", "    return (uint16_t)(ADC0.RES" +
             (f" / {acc}" if acc > 1 else "") + ");   /* reading RES clears the flag */",
             "}", "", "uint16_t adc_read_mv(uint8_t ch)", "{",
             f"    return (uint16_t)((uint32_t)adc_read(ch) * ADC_VREF_MV >> {bits});", "}", ""] + \
            _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    def _adc_ev_h(self, bits, acc, gain=1):
        a = self.c["adc"]
        return ["void adc_init(void);",
                f"/* the last result of ADC_CH_{a['ev_in']} (0 .. {(1 << bits) - 1}" +
                (f", the mean of {acc} samples" if acc > 1 else "") +
                f"); an event of channel {a['ev_ch']} starts each conversion, the interrupt "
                "sets adc_new */",
                "extern volatile uint16_t adc_value;", "extern volatile uint8_t adc_new;",
                "/* adc_value in mV" + (" (at the input)" if gain > 1 else "") + " */",
                "static inline uint16_t adc_value_mv(void)", "{",
                "    return (uint16_t)((uint32_t)adc_value * ADC_VREF_MV" +
                (" / ADC_GAIN" if gain > 1 else "") + f" >> {bits});", "}"]

    def _adc_new(self):
        """The ADC of the AVR DU / EB: COMMAND starts a conversion in a MODE, RESULT."""
        c = self.c
        a = c["adc"]
        div = adc_div(c, self.f)
        chans = adc_channels(c)
        mv = ref_mv(c, a["ref"])
        acc = int(a["accum"])
        bits = adc_bits(c)[0] if acc > 1 else int(a["res"])
        gain = adc_gain(c)
        mode = "BURST" if acc > 1 else f"SINGLE_{bits}BIT"
        via = " | ADC_VIA_PGA_gc" if gain > 1 else ""
        h = [f"#define ADC_CH_{n} {m}" for n, m in chans] + \
            ["", f"#define ADC_VREF_MV {mv}UL", f"#define ADC_BITS {bits}"] + \
            ([f"#define ADC_GAIN {gain}"] if gain > 1 else []) + \
            ["", "void adc_init(void);",
             "/* a conversion of a channel (ADC_CH_x): 0 .. " + f"{(1 << bits) - 1}" +
             (f" (the mean of {acc} samples)" if acc > 1 else "") +
             (f", gain {gain}" if gain > 1 else "") + " */",
             "uint16_t adc_read(uint8_t ch);", "/* the same in mV (at the input) */",
             "uint16_t adc_read_mv(uint8_t ch);"]
        ev = a["start"] == "event"
        if ev:
            h = h[:-5] + self._adc_ev_h(bits, acc, gain)
        a1h, a1i, a1f = self._adc1(bits, acc, mode, div)
        h += a1h
        hdr = _header("adc.h", f"ADC0: {bits} bit, reference "
                      f"{dict(ADC_REFS)[a['ref']]}", h)
        cc = _head("adc.c", f"ADC0: {bits} bit, single ended" +
                   (f", PGA gain {gain}" if gain > 1 else "") +
                   (f", started by event channel {a['ev_ch']}" if ev else "")) + \
            ["#include <avr/io.h>"] + (["#include <avr/interrupt.h>"] if ev else []) + \
            ['#include "adc.h"', ""] + _ub("includes", "") + [""]
        if ev:
            cc += ["volatile uint16_t adc_value;", "volatile uint8_t adc_new;", ""]
        cc += ["void adc_init(void)", "{"]
        if feat(c, "vref_adc"):
            cc.append(f"    VREF.ADC0REF = VREF_REFSEL_{REF_GC[a['ref']]}_gc;")
        else:
            cc.append(f"    ADC0.CTRLC = ADC_REFSEL_{REF_GC[a['ref']]}_gc;")
        cc += [f"    ADC0.CTRLB = ADC_PRESC_DIV{div}_gc;   /* ADC clock "
               f"{fmt_hz(self.f / div)} */",
               f"    ADC0.CTRLE = {int(a['samplen'])};   /* sample duration (SAMPDUR) */",
               "    ADC0.CTRLF = " + (f"ADC_SAMPNUM_ACC{acc}_gc;" if acc > 1 else
                                     "ADC_SAMPNUM_NONE_gc;")]
        if gain > 1:
            cc.append(f"    ADC0.PGACTRL = ADC_GAIN_{gain}X_gc | ADC_PGABIASSEL_100PCT_gc | "
                      "ADC_PGAEN_bm;")
        cc += ["    ADC0.CTRLA = ADC_ENABLE_bm;"] + a1i
        if ev:
            cc += [f"    ADC0.MUXPOS = ADC_CH_{a['ev_in']}{via};",
                   "    ADC0.INTCTRL = ADC_RESRDY_bm;",
                   f"    ADC0.COMMAND = ADC_MODE_{mode}_gc | {feat(c, 'adc_evstart')};   /* a "
                   f"conversion at each event of channel {a['ev_ch']} */"] + _ub("init") + \
                ["}", "", "ISR(ADC0_RESRDY_vect)", "{",
                 "    adc_value = (uint16_t)(ADC0.RESULT" + (f" / {acc}" if acc > 1 else "") +
                 ");", "    ADC0.INTFLAGS = ADC_RESRDY_bm;", "    adc_new = 1;"] + \
                _ub("adc_result") + ["}", ""] + a1f + _ub("functions", "") + [""]
            return hdr, "\n".join(cc)
        cc += _ub("init") + \
            ["}", "", "uint16_t adc_read(uint8_t ch)", "{",
             f"    ADC0.MUXPOS = ch{via};",
             "    ADC0.INTFLAGS = ADC_RESRDY_bm;",
             f"    ADC0.COMMAND = ADC_MODE_{mode}_gc | ADC_START_IMMEDIATE_gc;",
             "    while (!(ADC0.INTFLAGS & ADC_RESRDY_bm))", "        ;",
             "    return (uint16_t)(ADC0.RESULT" + (f" / {acc}" if acc > 1 else "") + ");",
             "}", "", "uint16_t adc_read_mv(uint8_t ch)", "{",
             "    return (uint16_t)((uint32_t)adc_read(ch) * ADC_VREF_MV" +
             (" / ADC_GAIN" if gain > 1 else "") + f" >> {bits});", "}", ""] + a1f + \
            _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    def _adc1(self, bits, acc, mode, div):
        """The AVR SD's ADC1 (a second ADC to check ADC0): the same settings, its own inputs."""
        c = self.c
        if not adc1_used(c):
            return [], [], []
        h = ["", "/* ADC1: a second ADC with the same settings, e.g. to check ADC0 at the same "
             "input */"] + [f"#define ADC1_CH_{n} {m}" for n, m in adc1_channels(c)] + \
            ["uint16_t adc1_read(uint8_t ch);", "uint16_t adc1_read_mv(uint8_t ch);"]
        a = c["adc"]
        i = ["    ADC1.CTRLC = ADC_REFSEL_" + REF_GC[a["ref"]] + "_gc;",
             f"    ADC1.CTRLB = ADC_PRESC_DIV{div}_gc;", f"    ADC1.CTRLE = {int(a['samplen'])};",
             "    ADC1.CTRLF = " + (f"ADC_SAMPNUM_ACC{acc}_gc;" if acc > 1 else
                                    "ADC_SAMPNUM_NONE_gc;"),
             "    ADC1.CTRLA = ADC_ENABLE_bm;"]
        f = ["uint16_t adc1_read(uint8_t ch)", "{", "    ADC1.MUXPOS = ch;",
             "    ADC1.INTFLAGS = ADC_RESRDY_bm;",
             f"    ADC1.COMMAND = ADC_MODE_{mode}_gc | ADC_START_IMMEDIATE_gc;",
             "    while (!(ADC1.INTFLAGS & ADC_RESRDY_bm))", "        ;",
             "    return (uint16_t)(ADC1.RESULT" + (f" / {acc}" if acc > 1 else "") + ");",
             "}", "", "uint16_t adc1_read_mv(uint8_t ch)", "{",
             f"    return (uint16_t)((uint32_t)adc1_read(ch) * ADC_VREF_MV >> {bits});", "}", ""]
        return h, i, f

    # ── DAC ──
    def dac(self):
        c = self.c
        p = fixed(self.tg, "DAC0_OUT")
        h = ["void dac_init(void);", "/* 0 .. 1023 */", "void dac_write(uint16_t value);"]
        hdr = _header("dac.h", f"DAC0: 10 bit at {p}, reference "
                      f"{dict(ADC_REFS)[c['dac']['ref']]}", h)
        cc = _head("dac.c", f"DAC0: 10 bit output at {p}") + \
            ["#include <avr/io.h>", '#include "dac.h"', ""] + _ub("includes", "") + [""] + \
            ["void dac_init(void)", "{",
             f"    VREF.DAC0REF = VREF_REFSEL_{REF_GC[c['dac']['ref']]}_gc;",
             "    DAC0.DATA = 0;",
             "    DAC0.CTRLA = " + ("DAC_OUTEN_bm | " if func_pins(c, "dac") else "") +
             "DAC_ENABLE_bm;"] + _ub("init") + \
            ["}", "", "void dac_write(uint16_t value)", "{",
             "    DAC0.DATA = (uint16_t)((value & 0x3FF) << 6);   /* left adjusted */", "}", ""] + \
            _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── RTC ──
    def rtc(self):
        c = self.c
        r = c["rtc"]
        clk = feat(c, "rtc_xosc") if r["clock"] == "xosc32k" else "OSC32K"
        n = int(r["period"])
        evg = rtc_evgen_used(c)
        pit = r["pit"] or bool(evg) or rtc_pit_events(c)
        cnt = r["cnt"]
        h = ["void rtc_init(void);"]
        if cnt:
            pr = int(r["presc"])
            h += [f"#define RTC_COUNT_HZ {32768 // pr}UL   /* one count */",
                  "static inline uint16_t rtc_count(void) { return RTC.CNT; }",
                  "/* the compare value (RTC.CMP) */",
                  "static inline void rtc_set_compare(uint16_t v)", "{",
                  "    while (RTC.STATUS & RTC_CMPBUSY_bm)", "        ;", "    RTC.CMP = v;", "}"]
        what = ", ".join(x for x in (
            f"periodic interrupt (PIT) every {n} cycles" if pit and r["pit"] else
            "PIT for events" if pit else "",
            f"counter (32768 / {r['presc']} Hz, period {int(r['per']) + 1})" if cnt else "")
            if x)
        hdr = _header("rtc.h", f"RTC: {what} from the {clk}", h)
        cc = _head("rtc.c", f"RTC: {what}") + \
            ["#include <avr/io.h>", "#include <avr/interrupt.h>", '#include "rtc.h"', ""] + \
            _ub("includes", "") + [""] + \
            ["void rtc_init(void)", "{", "    while (RTC.STATUS)", "        ;",
             f"    RTC.CLKSEL = RTC_CLKSEL_{clk}_gc;"]
        isr = []
        if cnt:
            ints = (["RTC_OVF_bm"] if r["ovf_irq"] else []) + \
                (["RTC_CMP_bm"] if r["cmp_irq"] else [])
            cc += [f"    RTC.PER = {int(r['per'])};   /* overflow after {int(r['per']) + 1} counts: "
                   f"{(int(r['per']) + 1) * int(r['presc']) / 32768:.4g} s */",
                   f"    RTC.CMP = {int(r['cmp'])};"] + \
                ([f"    RTC.INTCTRL = {' | '.join(ints)};"] if ints else []) + \
                ["    while (RTC.STATUS)", "        ;",
                 f"    RTC.CTRLA = RTC_PRESCALER_DIV{int(r['presc'])}_gc | RTC_RUNSTDBY_bm | "
                 "RTC_RTCEN_bm;"]
            if ints:
                isr += ["ISR(RTC_CNT_vect)", "{", "    uint8_t f = RTC.INTFLAGS;",
                        "    RTC.INTFLAGS = f;"]
                if r["ovf_irq"]:
                    isr += ["    if (f & RTC_OVF_bm) {"] + _ub("rtc_overflow", "        ") + ["    }"]
                if r["cmp_irq"]:
                    isr += ["    if (f & RTC_CMP_bm) {"] + _ub("rtc_compare", "        ") + ["    }"]
                isr += ["}", ""]
        if pit:
            cc += ["    while (RTC.PITSTATUS)", "        ;"]
            if evg:
                cc.append("    RTC.PITEVGENCTRLA = " + " | ".join(
                    f"RTC_EVGEN{k}SEL_{r['evgen'][k]}_gc" for k in (0, 1)
                    if r["evgen"][k] != "OFF") + ";   /* PIT events */")
            if r["pit"] and r["irq"]:
                cc.append("    RTC.PITINTCTRL = RTC_PI_bm;")
                isr += ["ISR(RTC_PIT_vect)", "{", "    RTC.PITINTFLAGS = RTC_PI_bm;"] + \
                    _ub("rtc_pit") + ["}", ""]
            cc.append(f"    RTC.PITCTRLA = RTC_PERIOD_CYC{n}_gc | RTC_PITEN_bm;")
        cc += _ub("init") + ["}", ""] + isr + _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── AVR SD: error controller, synchronous watchdog, RAM ECC, heartbeat ──
    def safety(self):
        c = self.c
        sf = c["safety"]
        heart = used(c, "heart")
        h = ["/* first in system_init(): the error controller times out 1020 clocks after the start */",
             "void safety_init(void);", "",
             "/* the error channels flagged at the start, before safety_init() "
             "(ERRCTRL.ESF: ERRCTRL_ESFn_bm, n = channel) */",
             "extern uint32_t safety_start_errors;",
             "/* the noncritical errors the interrupt has seen since the start */",
             "extern volatile uint32_t safety_errors;", "",
             "/* the cause of the last error reset (ERRCTRL_CAUSE_xxx_gc); only a power-on "
             "clears it */",
             "static inline uint8_t safety_reset_cause(void)", "{",
             "    return ERRCTRL.CAUSE & ERRCTRL_CAUSE_gm;", "}",
             "/* the state: ERRCTRL_STATE_NORMAL_gc, _ALARM_gc (a noncritical error is open) */",
             "static inline uint8_t safety_state(void)", "{",
             "    return ERRCTRL.CTRLA & ERRCTRL_STATE_gm;", "}"]
        if sf["swdt"]:
            h += ["", "/* the synchronous watchdog: swdt_preclear() first (e.g. at the start of "
                  "the main loop),", " * then swdt_clear() while the window is open (counter < "
                  f"{int(sf['swdt_window'])}), e.g. at its end */",
                  "static inline void swdt_preclear(void)", "{",
                  "    _PROTECTED_WRITE(SWDT.COMMAND, SWDT_COMMAND_PRECLEAR_gc);", "}",
                  "static inline void swdt_clear(void)", "{",
                  "    _PROTECTED_WRITE(SWDT.COMMAND, SWDT_COMMAND_CLEAR_gc);", "}",
                  "/* the counter (counts down to 0: an SWDT error) */",
                  "static inline uint32_t swdt_count(void)", "{", "    return SWDT.CNT;", "}"]
        hdr = _header("safety.h", "AVR SD: error controller (ERRCTRL)" +
                      (", synchronous watchdog (SWDT)" if sf["swdt"] else "") +
                      (", heartbeat" if heart else ""), h,
                      includes=("<stdint.h>", "<avr/io.h>", "<avr/xmega.h>"))
        cc = _head("safety.c", "AVR SD: error controller (ERRCTRL), synchronous watchdog (SWDT), "
                   "RAM ECC errors (RAMCTRL)") + \
            ["#include <avr/io.h>", "#include <avr/interrupt.h>", "#include <avr/xmega.h>",
             '#include "safety.h"', ""] + _ub("includes", "") + ["",
             "uint32_t safety_start_errors;", "volatile uint32_t safety_errors;", "",
             "void safety_init(void)", "{",
             "    safety_start_errors = ERRCTRL.ESF;",
             "    ERRCTRL.ESF = safety_start_errors;   /* clear (stays set while its source has "
             "the error) */"]
        nmi = sf["inttype"] == "nmi"
        if sf["on"]:
            to = int(sf["timeout"])
            cc += ["    while ((ERRCTRL.CTRLA & ERRCTRL_STATE_gm) != ERRCTRL_STATE_NORMAL_gc)",
                   "        ;                           /* an open start error: NORMAL, or the "
                   "time-out resets */",
                   "    _PROTECTED_WRITE(ERRCTRL.CTRLA, ERRCTRL_STATE_CONFIG_gc);"]
            for k, (nm, txt, _) in enumerate(ERR_CHANNELS):
                lv = sf["levels"][k] if sf["levels"][k] in dict(ERR_LEVELS) else "NONCRITICAL"
                cc.append(f"    ERRCTRL.ESC{nm} = ERRCTRL_ERRLVL_{lv}_gc" +
                          (" | ERRCTRL_FLOAT_bm" if sf["float"][k] else "") +
                          f";   /* {k}: {txt} */")
            cc.append(f"    ERRCTRL.TIMEOUT = {to};   /* " + (
                f"ALARM -> FAULT after {to * 4} clocks ({to * 4 / self.f * 1e6:.4g} us) */"
                if to else "0: a noncritical error goes straight to FAULT */"))
        if heart:
            cc += _route_lines(c, "HEART") + \
                [f"    /* the heartbeat at {', '.join(pins_of(c, 'heart'))}: 1 kHz, open drain "
                 "(a pull-up at the pin) */"]
        if sf["on"] or heart:
            bits = ["ERRCTRL_STATE_NORMAL_gc", f"ERRCTRL_INTTYPE_{'NMI' if nmi else 'INT'}_gc"] + \
                (["ERRCTRL_HEART_bm"] if heart else [])
            cc.append(f"    _PROTECTED_WRITE(ERRCTRL.CTRLA, {' | '.join(bits)});")
        if sf["swdt"]:
            n, w = int(sf["swdt_reset"]), int(sf["swdt_window"])
            ins = sf["swdt_mode"] == "instruction"
            unit = "instructions" if ins else \
                f"clocks, {n / self.f * 1e3:.4g} ms; window {w / self.f * 1e3:.4g} ms"
            cc += ["    /* the synchronous watchdog: an error at 0, cleared by PRECLEAR + CLEAR "
                   "(window: counter < WINDOW) */",
                   f"    SWDT.RESET = {n}UL;   /* {unit} */",
                   f"    SWDT.WINDOW = {w};",
                   "    SWDT.CTRLA = " + ("SWDT_MODE_bm | " if ins else "") +
                   ("SWDT_LOCK_bm | " if sf["swdt_lock"] else "") +
                   "SWDT_ENABLE_bm;   /* only a reset stops it */"]
        cc += _ub("init") + ["}", ""]
        if sf["on"]:
            cc += [f"ISR({'NMI' if nmi else 'ERRCTRL_INT'}_vect)", "{",
                   "    /* a noncritical error (ALARM): handle it before the time-out, clear its "
                   "source, then ESF */",
                   "    uint32_t esf = ERRCTRL.ESF;", "    safety_errors |= esf;",
                   "    if (esf & ERRCTRL_ESF13_bm)       /* SWDT: clears its flags, restarts it */",
                   "        _PROTECTED_WRITE(SWDT.INTFLAGS, SWDT_ERROR_bm);",
                   "    if (esf & (ERRCTRL_ESF2_bm | ERRCTRL_ESF6_bm)) {   /* RAM ECC */",
                   "        uint8_t f = RAMCTRL.INTFLAGS;", "        _PROTECTED_WRITE(RAMCTRL.INTFLAGS, f);",
                   "    }",
                   "    /* the other sources: their INTFLAGS (CPU, NVMCTRL.INTFLAGSB, SLPCTRL, "
                   "CLKCTRL) */"] + _ub("errctrl") + \
                ["    ERRCTRL.ESF = esf;", "}", ""]
        cc += _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── EEPROM, signature row, user row ──
    def nvm(self):
        eb = family(self.c) in ("EA", "EB", "LA")     # EEPROM through the page buffer
        none = "NVMCTRL_CMD_NOCMD_gc" if family(self.c) == "SD" else "NVMCTRL_CMD_NONE_gc"
        h = ["void nvm_init(void);   /* nothing to set up; for the user code */", "",
             "#define NVM_EEPROM_SIZE EEPROM_SIZE", "#define NVM_USERROW_SIZE USER_SIGNATURES_SIZE",
             "", "/* EEPROM: addresses 0 .. NVM_EEPROM_SIZE - 1 */",
             "static inline uint8_t nvm_eeprom_read(uint16_t addr)", "{",
             "    return *(const volatile uint8_t *)(MAPPED_EEPROM_START + addr);", "}",
             "/* writes when the byte differs (erase + write: some ms) */",
             "void nvm_eeprom_write(uint16_t addr, uint8_t value);",
             "void nvm_eeprom_read_block(uint16_t addr, void *dst, uint16_t len);",
             "void nvm_eeprom_write_block(uint16_t addr, const void *src, uint16_t len);", "",
             "/* the user row (USERROW; written with the programmer), 0 .. NVM_USERROW_SIZE - 1 */",
             "static inline uint8_t nvm_userrow_read(uint16_t addr)", "{",
             "    return *(const volatile uint8_t *)(USER_SIGNATURES_START + addr);", "}", "",
             "/* the 16 byte serial number of this chip (SIGROW.SERNUM0..15) */",
             "void nvm_serial(uint8_t sn[16]);",
             "/* the device ID: 0x1E, then two bytes (SIGROW.DEVICEID0..2) */",
             "uint32_t nvm_device_id(void);"]
        hdr = _header("nvm.h", "EEPROM, serial number, user row", h,
                      includes=("<stdint.h>", "<avr/io.h>"))
        wait = ["    while (NVMCTRL.STATUS & NVMCTRL_EEBUSY_bm)", "        ;"]
        if eb:                                  # AVR EA / EB / LA: page buffer, then erase + write
            nocmd = "NVMCTRL_CMD_NOCMD_gc"
            wr = wait + ["    _PROTECTED_WRITE_SPM(NVMCTRL.CTRLA, NVMCTRL_CMD_EEPBCLR_gc);"] + \
                wait + [f"    _PROTECTED_WRITE_SPM(NVMCTRL.CTRLA, {nocmd});",
                        "    *(volatile uint8_t *)(MAPPED_EEPROM_START + addr) = value;   /* the "
                        "page buffer */",
                        "    _PROTECTED_WRITE_SPM(NVMCTRL.CTRLA, NVMCTRL_CMD_EEPERW_gc);"] + \
                wait + [f"    _PROTECTED_WRITE_SPM(NVMCTRL.CTRLA, {nocmd});"]
        else:                                   # AVR DA / DB / DD / DU / SD: byte erase + write
            wr = wait + ["    _PROTECTED_WRITE_SPM(NVMCTRL.CTRLA, NVMCTRL_CMD_EEERWR_gc);",
                         "    *(volatile uint8_t *)(MAPPED_EEPROM_START + addr) = value;"] + \
                wait + [f"    _PROTECTED_WRITE_SPM(NVMCTRL.CTRLA, {none});"]
        cc = _head("nvm.c", "EEPROM (NVMCTRL), serial number (SIGROW), user row") + \
            ["#include <avr/io.h>", "#include <avr/xmega.h>", '#include "nvm.h"', ""] + \
            _ub("includes", "") + ["", "void nvm_init(void)", "{"] + _ub("init") + ["}", "",
             "void nvm_eeprom_write(uint16_t addr, uint8_t value)", "{",
             "    if (addr >= NVM_EEPROM_SIZE || nvm_eeprom_read(addr) == value)", "        return;",
             "    uint8_t sreg = SREG;", "    __asm__ __volatile__(\"cli\" ::: \"memory\");"] + \
            wr + ["    SREG = sreg;", "}", "",
                  "void nvm_eeprom_read_block(uint16_t addr, void *dst, uint16_t len)", "{",
                  "    uint8_t *d = (uint8_t *)dst;", "    while (len--)",
                  "        *d++ = nvm_eeprom_read(addr++);", "}", "",
                  "void nvm_eeprom_write_block(uint16_t addr, const void *src, uint16_t len)",
                  "{", "    const uint8_t *s = (const uint8_t *)src;", "    while (len--)",
                  "        nvm_eeprom_write(addr++, *s++);", "}", "",
                  "void nvm_serial(uint8_t sn[16])", "{",
                  "    const volatile uint8_t *p = &SIGROW.SERNUM0;",
                  "    for (uint8_t i = 0; i < 16; i++)", "        sn[i] = p[i];", "}", "",
                  "uint32_t nvm_device_id(void)", "{",
                  "    return ((uint32_t)SIGROW.DEVICEID0 << 16) | ((uint16_t)SIGROW.DEVICEID1 << 8)"
                  " | SIGROW.DEVICEID2;", "}", ""] + _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── analog comparators ──
    def ac(self):
        c = self.c
        acs = [a for a in ACS if has(c, a) and used(c, a)]
        mode = {"both": "BOTHEDGE", "rising": "POSEDGE", "falling": "NEGEDGE"}
        h = ["void ac_init(void);"]
        for a in acs:
            A = a.upper()
            h += [f"/* {A}: 1 when the positive input is above the negative one */",
                  f"static inline uint8_t {a}_state(void) {{ return ({A}.STATUS & "
                  f"{feat(c, 'ac_state')}) != 0; }}"]
            if ac_window_on(c, a):
                h += [f"/* the window {A} (lower limit) .. {ac_window_partner(c, a).upper()} "
                      "(upper limit): 0 above, 1 inside, 2 below */",
                      f"static inline uint8_t {a}_window(void) {{ return ({A}.STATUS & "
                      "AC_WINSTATE_gm) >> AC_WINSTATE_gp; }"]
        hdr = _header("ac.h", "Analog comparators: " + ", ".join(a.upper() for a in acs), h)
        cc = _head("ac.c", "Analog comparators") + \
            ["#include <avr/io.h>", "#include <avr/interrupt.h>", '#include "ac.h"', ""] + \
            _ub("includes", "") + ["", "void ac_init(void)", "{"]
        if any(c[a]["neg"] == "DACREF" for a in acs):
            cc.append(f"    VREF.ACREF = VREF_REFSEL_{REF_GC[c['acref']['ref']]}_gc;   /* the "
                      "reference of DACREF */")
        isr = []
        for a in acs:
            k = c[a]
            A = a.upper()
            outs = pins_of(c, a)
            ac2 = feat(c, "ac2")                # AVR LA: REFSCALE, INVERT / OUTEN in CTRLB
            neg = "REFSCALE" if ac2 and k["neg"] == "DACREF" else k["neg"]
            mux = (["AC_INVERT_bm"] if k["invert"] and not ac2 else []) + \
                [f"AC_MUXPOS_{k['pos']}_gc", f"AC_MUXNEG_{neg}_gc"]
            cc += [f"    /* {A}: {k['pos']} - {k['neg']} */"]
            if outs:
                cc += _route_lines(c, A) + _dirset(outs)
            cc.append(f"    {A}.MUXCTRL = {' | '.join(mux)};")
            if k["neg"] == "DACREF":
                cc.append(f"    {A}.{'REFSCALE' if ac2 else 'DACREF'} = "
                          f"{min(255, ac_dacref(c, a))};   /* "
                          f"{k['dacref_mv']} mV */")
            if ac_window_on(c, a):
                cc.append(f"    {A}.CTRLB = AC_WINSEL_UPSEL1_gc;   /* window: "
                          f"{ac_window_partner(c, a).upper()} is the upper limit */")
            if ac_window_on(c, a) and k["win_irq"] != "none":
                cc.append(f"    {A}.INTCTRL = AC_INTMODE_WINDOW_{k['win_irq']}_gc | AC_CMP_bm;")
                isr += [f"ISR({A}_AC_vect)", "{", f"    {A}.{feat(c, 'ac_flag')};"] + \
                    _ub(f"{a}_window") + ["}", ""]
            elif k["irq"] != "none":
                cc.append(f"    {A}.INTCTRL = {feat(c, 'ac_int')}{mode[k['irq']]}_gc | "
                          "AC_CMP_bm;")
                isr += [f"ISR({A}_{'INT' if ac2 else 'AC'}_vect)", "{",
                        f"    {A}.{feat(c, 'ac_flag')};"] + _ub(a) + ["}", ""]
            if ac2:
                b2 = (["AC_INVERT_bm"] if k["invert"] else []) + (["AC_OUTEN_bm"] if outs else [])
                if b2:
                    cc.append(f"    {A}.CTRLB = {' | '.join(b2)};")
                cc.append(f"    {A}.CTRLA = AC_HYSMODE_{k['hyst']}_gc | AC_ENABLE_bm;")
            else:
                cc.append(f"    {A}.CTRLA = AC_HYSMODE_{k['hyst']}_gc" +
                          (" | AC_OUTEN_bm" if outs else "") + " | AC_ENABLE_bm;")
        cc += _ub("init") + ["}", ""] + isr + _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── zero-cross detectors ──
    def zcd(self):
        c = self.c
        zs = [z for z in ZCDS if has(c, z) and used(c, z)]
        h = ["void zcd_init(void);"]
        for z in zs:
            h.append(f"static inline uint8_t {z}_state(void) {{ return ({z.upper()}.STATUS & "
                     "ZCD_STATE_bm) != 0; }")
        hdr = _header("zcd.h", "Zero-cross detectors: " + ", ".join(z.upper() for z in zs), h)
        cc = _head("zcd.c", "Zero-cross detectors (the input through a resistor, see the "
                   "data sheet)") + \
            ["#include <avr/io.h>", "#include <avr/interrupt.h>", '#include "zcd.h"', ""] + \
            _ub("includes", "") + ["", "void zcd_init(void)", "{"]
        isr = []
        for z in zs:
            k = c[z]
            Z = z.upper()
            outs = pins_of(c, z)
            outs = [p for p in outs if c["pins"][p]["func"] == f"{z}_out"]
            if outs:
                cc += _route_lines(c, Z) + _dirset(outs)
            if k["irq"] != "none":
                cc.append(f"    {Z}.INTCTRL = ZCD_INTMODE_{k['irq'].upper()}_gc;")
                isr += [f"ISR({Z}_ZCD_vect)", "{", f"    {Z}.STATUS = ZCD_CROSSIF_bm;"] + \
                    _ub(z) + ["}", ""]
            cc.append(f"    {Z}.CTRLA = " + " | ".join(
                (["ZCD_OUTEN_bm"] if outs else []) + (["ZCD_INVERT_bm"] if k["invert"]
                                                       else []) + ["ZCD_ENABLE_bm"]) + ";")
        cc += _ub("init") + ["}", ""] + isr + _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── configurable custom logic ──
    def ccl(self):
        c = self.c
        luts = [x for x in LUTS if has(c, x) and used(c, x)]
        n_lut = len([x for x in LUTS if has(c, x)])
        h = ["void ccl_init(void);",
             "static inline void ccl_enable(void) { CCL.CTRLA |= CCL_ENABLE_bm; }",
             "static inline void ccl_disable(void) { CCL.CTRLA &= (uint8_t)~CCL_ENABLE_bm; }"]
        hdr = _header("ccl.h", "Custom logic: " + ", ".join(x.upper() for x in luts), h)
        cc = _head("ccl.c", "Configurable custom logic (CCL)") + \
            ["#include <avr/io.h>", "#include <avr/interrupt.h>", '#include "ccl.h"', ""] + \
            _ub("includes", "") + ["", "void ccl_init(void)", "{",
                                   "    CCL.CTRLA = 0;                   /* configured "
                                   "while off */"]
        ints = {}
        for x in luts:
            k = c[x]
            n = int(x[3])
            outs = [p for p in pins_of(c, x) if c["pins"][p]["func"] == f"{x}_out"]
            if outs:
                cc += _route_lines(c, x.upper()) + _dirset(outs)
            cc += [f"    /* {x.upper()}: " + ", ".join(f"in{i} {v}" for i, v in
                                                       enumerate(k["in"])) + " */",
                   f"    CCL.LUT{n}CTRLB = CCL_INSEL0_{k['in'][0]}_gc | "
                   f"CCL_INSEL1_{k['in'][1]}_gc;",
                   f"    CCL.LUT{n}CTRLC = CCL_INSEL2_{k['in'][2]}_gc;",
                   f"    CCL.TRUTH{n} = 0x{int(k['truth']) & 0xFF:02X};"]
            if k["irq"] != "none":
                ints[n] = k["irq"].upper()
        for i in range(n_lut // 2):
            seq = c["ccl"]["seq"][i]
            if seq != "DISABLE" and any(f"lut{2 * i + j}" in luts for j in (0, 1)):
                cc.append(f"    CCL.SEQCTRL{i} = CCL_SEQSEL_{seq}_gc;   /* LUT{2 * i} / "
                          f"LUT{2 * i + 1} */")
        for reg, rng in (("INTCTRL0", range(0, 4)), ("INTCTRL1", range(4, 6))):
            b = [f"CCL_INTMODE{n}_{ints[n]}_gc" for n in rng if n in ints]
            if b:
                cc.append(f"    CCL.{reg} = {' | '.join(b)};")
        for x in luts:
            k = c[x]
            n = int(x[3])
            outs = [p for p in pins_of(c, x) if c["pins"][p]["func"] == f"{x}_out"]
            a = [f"CCL_CLKSRC_{k['clock']}_gc", f"CCL_FILTSEL_{k['filter']}_gc"] + \
                ([feat(c, "ccl_edge")] if k["edge"] else []) + \
                (["CCL_OUTEN_bm"] if outs else []) + ["CCL_ENABLE_bm"]
            cc.append(f"    CCL.LUT{n}CTRLA = {' | '.join(a)};")
        cc += ["    CCL.CTRLA = CCL_ENABLE_bm;"] + _ub("init") + ["}", ""]
        if ints:
            cc += ["ISR(CCL_CCL_vect)", "{", "    uint8_t flags = CCL.INTFLAGS;",
                   "    CCL.INTFLAGS = flags;"]
            for n in sorted(ints):
                cc += [f"    if (flags & CCL_INT{n}_bm) {{"] + _ub(f"lut{n}", "        ") + \
                    ["    }"]
            cc += ["}", ""]
        cc += _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── event system ──
    def evsys(self):
        c = self.c
        chans = evsys_used(c)
        nch = ev_channels(c)
        h = ["void evsys_init(void);",
             "/* a software event on channel ch (0 .. " + f"{nch - 1}) */",
             "static inline void evsys_trigger(uint8_t ch)", "{"]
        if nch > 8:
            h += ["    if (ch < 8)", "        EVSYS.SWEVENTA = (uint8_t)(1 << ch);", "    else",
                  "        EVSYS.SWEVENTB = (uint8_t)(1 << (ch - 8));", "}"]
        else:
            h += ["    EVSYS.SWEVENTA = (uint8_t)(1 << ch);", "}"]
        hdr = _header("evsys.h", "Event system: " + ", ".join(
            f"channel {n}" for n, _, _ in chans), h)
        cc = _head("evsys.c", "Event system: generators, users, event outputs",
                   ("The users' own settings (e.g. TCA0.EVCTRL, ADC0.EVCTRL) are set in "
                    "their user code.",)) + \
            ["#include <avr/io.h>", '#include "evsys.h"', ""] + _ub("includes", "") + \
            ["", "void evsys_init(void)", "{"]
        for eo in EVOUTS:
            ps = pins_of(c, eo)
            if ps and has_route(c, eo):
                cc += _route_lines(c, eo.upper()) + _dirset(ps)
        ev = feat(c, "evgen")
        if ev:                                  # AVR DU / EB: the pins through PORTx.EVGENCTRLA
            sel = {}
            for gen, k in ev_pin_slots(c).items():
                sel.setdefault(gen[:5], []).append(f"PORT_EVGEN{k}SEL_PIN{gen[-1]}_gc")
            for port, v in sel.items():
                cc.append(f"    {port}.EVGENCTRLA = {' | '.join(v)};")
        for n, gen, users in chans:
            if gen != "OFF" and ev:
                if gen.startswith("PORT") and "_PIN" in gen:
                    gen = f"{gen[:5]}_{ev}{ev_pin_slots(c).get(gen, 0)}"
                cc.append(f"    EVSYS.CHANNEL{n} = EVSYS_CHANNEL_{gen}_gc;")
            elif gen != "OFF":
                cc.append(f"    EVSYS.CHANNEL{n} = EVSYS_CHANNEL{n}_{gen}_gc;")
            for u in users:
                cc.append(f"    EVSYS.USER{u} = EVSYS_USER_CHANNEL{n}_gc;")
        cc += _ub("init") + ["}", ""] + _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── OPAMP (AVR DB) ──
    def opamp(self):
        c = self.c
        ops = [o for o in OPS if has(c, o) and used(c, o)]
        h = ["void opamp_init(void);"]
        hdr = _header("opamp.h", "Op amps: " + ", ".join(o.upper() for o in ops), h)
        tb = min(127, max(0, -(-self.f // 1_000_000) - 1))
        cc = _head("opamp.c", "Op amps (OPAMP)") + \
            ["#include <avr/io.h>", '#include "opamp.h"', ""] + _ub("includes", "") + \
            ["", "void opamp_init(void)", "{",
             f"    OPAMP.TIMEBASE = {tb};   /* clock cycles in 1 us, minus 1 */"]
        for o in ops:
            k = c[o]
            n = int(o[2])
            P = f"OPAMP_OP{n}"
            pos = {"inp": "INP", "dac": "DAC", "vdddiv2": "VDDDIV2", "gnd": "GND"}[k["pos"]]
            if k["mode"] == "pga":
                neg = "WIP"
                res = [f"{P}RESMUX_MUXBOT_GND_gc", f"{P}RESMUX_MUXWIP_WIP{int(k['gain'])}_gc",
                       f"{P}RESMUX_MUXTOP_OUT_gc"]
                what = f"non-inverting, gain {OP_GAINS[int(k['gain'])]:.3g}"
            else:
                neg = "OUT" if k["mode"] == "follower" else "INN"
                res = [f"{P}RESMUX_MUXBOT_OFF_gc", f"{P}RESMUX_MUXTOP_OFF_gc"]
                what = "follower" if k["mode"] == "follower" else "external feedback"
            cc += [f"    /* OP{n}: {what}, + from {dict(OP_POS)[k['pos']]} */",
                   f"    OPAMP.OP{n}INMUX = {P}INMUX_MUXPOS_{pos}_gc | {P}INMUX_MUXNEG_{neg}_gc;",
                   f"    OPAMP.OP{n}RESMUX = {' | '.join(res)};",
                   f"    OPAMP.OP{n}SETTLE = 0x7F;            /* up to 127 us to settle */",
                   f"    OPAMP.OP{n}CTRLA = {P}CTRLA_OUTMODE_NORMAL_gc | OPAMP_ALWAYSON_bm;"]
        cc.append("    OPAMP.CTRLA = OPAMP_ENABLE_bm;")
        for o in ops:
            cc += [f"    while (!(OPAMP.OP{o[2]}STATUS & OPAMP_SETTLED_bm))", "        ;"]
        cc += _ub("init") + ["}", ""] + _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── USB (AVR DU): a serial port, CDC ACM ──
    def _usb_descriptors(self):
        u = self.c["usb"]
        vid, pid = int(u["vid"]), int(u["pid"])
        ser = str(u["serial"])

        def hx(bs):
            return ", ".join(f"0x{b:02X}" for b in bs)

        def string(txt):
            b = [2 + 2 * len(txt), 3]
            for ch in txt:
                b += [ord(ch), 0]
            return b

        def rows(name, bs, note):
            return [f"/* {note} */", f"static const uint8_t {name}[{len(bs)}] = {{"] + \
                [f"    {hx(bs[i:i + 12])}," for i in range(0, len(bs), 12)] + ["};"]
        dev = [18, 1, 0x00, 0x02, 0xEF, 0x02, 0x01, 64, vid & 0xFF, vid >> 8, pid & 0xFF,
               pid >> 8, 0x00, 0x01, 1, 2, 3 if ser else 0, 1]
        ma = max(2, min(500, int(u["power_ma"])))
        cfg = [9, 2, 75, 0, 2, 1, 0, 0x80, ma // 2,             # 2 interfaces, bus powered
               8, 11, 0, 2, 2, 2, 1, 0,                         # interface association
               9, 4, 0, 0, 1, 2, 2, 1, 0,                       # 0: communication (ACM)
               5, 0x24, 0x00, 0x10, 0x01,                       # header, CDC 1.10
               5, 0x24, 0x01, 0x01, 1,                          # call management
               4, 0x24, 0x02, 0x06,                             # ACM: line coding, break
               5, 0x24, 0x06, 0, 1,                             # union: 0 controls 1
               7, 5, 0x81, 0x03, 16, 0, 64,                     # EP1 IN interrupt
               9, 4, 1, 0, 2, 0x0A, 0, 0, 0,                    # 1: data
               7, 5, 0x02, 0x02, 64, 0, 0,                      # EP2 OUT bulk
               7, 5, 0x83, 0x02, 64, 0, 0]                      # EP3 IN bulk
        assert len(cfg) == 75
        out = [f"#define USB_VID 0x{vid:04X}", f"#define USB_PID 0x{pid:04X}", ""] + \
            rows("usb_dev_desc", dev, "device: USB 2.0, interface association, 64 byte EP0") + \
            [""] + rows("usb_cfg_desc", cfg, f"configuration: CDC ACM, {ma} mA") + [""] + \
            rows("usb_str0", [4, 3, 0x09, 0x04], "languages: English (US)") + \
            rows("usb_str1", string(str(u["manufacturer"])), f'"{u["manufacturer"]}"') + \
            rows("usb_str2", string(str(u["product"])), f'"{u["product"]}"')
        if ser:
            out += rows("usb_str3", string(ser), f'serial number "{ser}"')
        out += ["", "/* GET_DESCRIPTOR: wValue (type << 8 | index) -> the bytes */",
                "static const struct {", "    uint16_t value;", "    const uint8_t *addr;",
                "    uint8_t length;", "} usb_desc_list[] = {",
                "    { 0x0100, usb_dev_desc, sizeof(usb_dev_desc) },",
                "    { 0x0200, usb_cfg_desc, sizeof(usb_cfg_desc) },",
                "    { 0x0300, usb_str0, sizeof(usb_str0) },",
                "    { 0x0301, usb_str1, sizeof(usb_str1) },",
                "    { 0x0302, usb_str2, sizeof(usb_str2) },"] + \
            (["    { 0x0303, usb_str3, sizeof(usb_str3) },"] if ser else []) + \
            ["};", "#define USB_DESC_COUNT (sizeof(usb_desc_list) / sizeof(usb_desc_list[0]))",
             ""]
        return out

    def usb(self):
        """usb.c / usb.h: the AVR DU's USB device as a serial port (CDC ACM): endpoint 0
        control, 1 interrupt IN, 2 bulk OUT, 3 bulk IN. The endpoint table lives in RAM
        (USB0.EPPTR); a buffer belongs to the USB while its BUSNAK is clear, the CPU sets
        and clears the status bits through USB0.STATUS[n] (the USB's own read-modify-write).
        The SOF interrupt (1 ms) sends a part-filled packet and times out a host that does
        not read."""
        c = self.c
        u = c["usb"]
        stdio = bool(u["stdio"])
        what = (f"USB serial port (CDC ACM), VID 0x{int(u['vid']):04X} PID "
                f"0x{int(u['pid']):04X}")
        h = ["void usb_init(void);",
             "/* 1 when the host has configured the device (enumeration is done) */",
             "uint8_t usb_configured(void);",
             "/* 1 while a terminal has the port open (DTR set by the host) */",
             "uint8_t usb_dtr(void);",
             "/* the baud rate the terminal set (USB itself does not use it) */",
             "uint32_t usb_baud(void);", "",
             "/* bytes that wait to be read (those of the current USB packet) */",
             "uint8_t usb_available(void);",
             "/* the next received byte or -1 when there is none */", "int usb_read(void);",
             "/* waits for the next byte */", "uint8_t usb_getc(void);", "",
             "/* the bytes go out in USB packets: when 64 are together, 3 ms after the last",
             "   one, or at usb_flush(); a host that does not read makes them get lost after",
             "   50 ms (with interrupts on) */",
             "void usb_putc(char c);", "void usb_puts(const char *s);",
             "void usb_write(const uint8_t *data, uint16_t len);", "void usb_flush(void);"]
        hdr = _header("usb.h", what, h)
        reg = u["vusb"] == "reg"
        cc = _head("usb.c", what, ["Endpoints: 0 control, 1 interrupt IN (notifications), "
                                   "2 bulk OUT, 3 bulk IN.",
                                   "VUSB: " + ("the USB regulator (VDD 5 V)." if reg else
                                               "connected to the 3.3 V VDD.")]) + \
            ["#include <avr/io.h>", "#include <avr/interrupt.h>", "#include <string.h>"] + \
            (["#include <stdio.h>"] if stdio else []) + ['#include "usb.h"', ""] + \
            _ub("includes", "") + [""] + self._usb_descriptors()
        body = USB_C.replace("$VREG", "    SYSCFG.VUSBCTRL = SYSCFG_USBVREG_ENABLE_gc;   /* VDD "
                             "5 V: the regulator makes the 3.3 V at VUSB */" if reg else
                             "    SYSCFG.VUSBCTRL = SYSCFG_USBVREG_DISABLE_gc;  /* VUSB is "
                             "connected to the 3.3 V VDD */")
        body = body.replace("$STDIO\n", "    stdout = stdin = &usb_stream;\n" if stdio else "")
        lines = body.split("\n")
        if stdio:
            at = lines.index("void usb_init(void)")
            lines[at:at] = ["static int usb_stdio_put(char ch, FILE *stream)", "{",
                            "    (void)stream;", "    if (ch == '\\n')",
                            "        usb_putc('\\r');", "    usb_putc(ch);", "    return 0;",
                            "}", "", "static int usb_stdio_get(FILE *stream)", "{",
                            "    (void)stream;", "    return usb_getc();", "}", "",
                            "static FILE usb_stream = FDEV_SETUP_STREAM(usb_stdio_put, "
                            "usb_stdio_get, _FDEV_SETUP_RW);", ""]
        out = []
        for ln in lines:                       # the user code sections
            m = re.fullmatch(r"( *)\$UB\((\w+)\)", ln)
            out += _ub(m.group(2), m.group(1)) if m else [ln]
        cc += out + _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── main.c ──
    def main(self, mods):
        m = _head("main.c", f"{self.dev}") + ["#include <avr/io.h>"] + \
            (["#include <stdio.h>"] if any(self.c[u]["stdio"] for u in USARTS
                                           if u in mods) or
             ("usb" in mods and self.c["usb"]["stdio"]) else []) + \
            ['#include "system.h"'] + [f'#include "{x}.h"' for x in mods] + [""] + \
            _ub("includes", "") + ["", "int main(void)", "{", "    system_init();"] + \
            _ub("init") + ["", "    for (;;) {"] + _ub("loop", "        ") + ["    }", "}", ""]
        return "\n".join(m)


USB_C = r"""#define EP0_SIZE      64
#define ACM_EP        1
#define RX_EP         2
#define TX_EP         3
#define DATA_SIZE     64
#define TX_TIMEOUT_MS 50   /* a host that does not read: bytes get lost */
#define TX_FLUSH_MS   3    /* a part-filled packet goes out after this */

/* standard and CDC requests */
#define GET_STATUS                 0
#define CLEAR_FEATURE              1
#define SET_FEATURE                3
#define SET_ADDRESS                5
#define GET_DESCRIPTOR             6
#define GET_CONFIGURATION          8
#define SET_CONFIGURATION          9
#define GET_INTERFACE              10
#define SET_INTERFACE              11
#define CDC_SET_LINE_CODING        0x20
#define CDC_GET_LINE_CODING        0x21
#define CDC_SET_CONTROL_LINE_STATE 0x22
#define CDC_SEND_BREAK             0x23

#define EP_CONTROL (USB_TYPE_CONTROL_gc | USB_BUFSIZE_DEFAULT_BUF64_gc)

/* the endpoint table: OUT and IN of the endpoints 0 .. 3 (USB0.EPPTR points to it) */
static USB_EP_PAIR_t usb_ep[TX_EP + 1] __attribute__((aligned(2)));
static uint8_t usb_ep0_out[EP0_SIZE], usb_ep0_in[EP0_SIZE];
static uint8_t usb_acm_buf[16];             /* the notification endpoint: never sends */
static uint8_t usb_rx_buf[DATA_SIZE];
static uint8_t usb_tx_buf[2][DATA_SIZE];    /* one is filled while the other goes out */

static volatile uint8_t usb_config, usb_line_state;
static volatile uint8_t usb_ms;             /* counts the 1 ms frames (SOF) */
static uint8_t usb_line_coding[7] = { 0x00, 0xC2, 0x01, 0x00, 0, 0, 8 };   /* 115200 8N1 */
static volatile uint8_t usb_rx_len, usb_rx_pos, usb_rx_armed;
static volatile uint8_t usb_tx_bank, usb_tx_len, usb_tx_last, usb_tx_flush, usb_tx_timed_out;

/* control transfers on endpoint 0 */
enum { EP0_IDLE, EP0_DATA_IN, EP0_STATUS_IN, EP0_ADDRESS, EP0_LINE_CODING };
static const uint8_t *usb_ep0_ptr;
static uint8_t usb_ep0_left, usb_ep0_zlp, usb_ep0_state, usb_new_addr;

/* the status bits in the table: set and cleared by the USB module itself */
static void ep_out_clr(uint8_t ep, uint8_t bits)
{
    while (USB0.INTFLAGSB & USB_RMWBUSY_bm)
        ;
    USB0.STATUS[ep].OUTCLR = bits;
    while (USB0.INTFLAGSB & USB_RMWBUSY_bm)
        ;
}

static void ep_out_set(uint8_t ep, uint8_t bits)
{
    while (USB0.INTFLAGSB & USB_RMWBUSY_bm)
        ;
    USB0.STATUS[ep].OUTSET = bits;
    while (USB0.INTFLAGSB & USB_RMWBUSY_bm)
        ;
}

static void ep_in_clr(uint8_t ep, uint8_t bits)
{
    while (USB0.INTFLAGSB & USB_RMWBUSY_bm)
        ;
    USB0.STATUS[ep].INCLR = bits;
    while (USB0.INTFLAGSB & USB_RMWBUSY_bm)
        ;
}

static void ep_in_set(uint8_t ep, uint8_t bits)
{
    while (USB0.INTFLAGSB & USB_RMWBUSY_bm)
        ;
    USB0.STATUS[ep].INSET = bits;
    while (USB0.INTFLAGSB & USB_RMWBUSY_bm)
        ;
}

/* endpoint 0 */
static void usb_ep0_send(uint8_t n)
{
    usb_ep[0].IN.CNT = n;
    ep_in_clr(0, USB_TRNCOMPL_bm | USB_BUSNAK_bm);   /* the packet belongs to the USB */
}

static void usb_ep0_arm_out(void)
{
    usb_ep[0].OUT.CNT = 0;
    ep_out_clr(0, USB_TRNCOMPL_bm | USB_BUSNAK_bm);  /* ready for the next OUT */
}

static void usb_ep0_next(void)              /* the next packet of the data stage */
{
    uint8_t n = usb_ep0_left > EP0_SIZE ? EP0_SIZE : usb_ep0_left;
    if (usb_ep0_ptr != usb_ep0_in)          /* a descriptor; small replies are there */
        memcpy(usb_ep0_in, usb_ep0_ptr, n);
    usb_ep0_ptr += n;
    usb_ep0_left -= n;
    if (n < EP0_SIZE)
        usb_ep0_zlp = 0;                    /* a short packet ends the data stage */
    usb_ep0_send(n);
}

static void usb_ep0_reply(const uint8_t *data, uint16_t n, uint16_t length)
{
    if (n > length)
        n = length;
    usb_ep0_ptr = data;
    usb_ep0_left = (uint8_t)n;
    usb_ep0_zlp = n < length && (n % EP0_SIZE) == 0;
    usb_ep0_state = EP0_DATA_IN;
    usb_ep0_next();
}

static void usb_ep0_status(uint8_t state)   /* no data stage: a zero length packet */
{
    usb_ep0_state = state;
    usb_ep0_send(0);
}

/* the data endpoints, after SET_CONFIGURATION */
static void usb_rx_arm(void)
{
    usb_rx_len = usb_rx_pos = 0;
    usb_ep[RX_EP].OUT.CNT = 0;
    usb_rx_armed = 1;
    ep_out_clr(RX_EP, USB_TRNCOMPL_bm | USB_BUSNAK_bm);
}

static void usb_endpoints(void)
{
    usb_ep[ACM_EP].IN.STATUS = USB_BUSNAK_bm;
    usb_ep[ACM_EP].IN.CNT = 0;
    usb_ep[ACM_EP].IN.DATAPTR = (uint16_t)usb_acm_buf;
    usb_ep[ACM_EP].IN.CTRL = USB_TYPE_BULKINT_gc | USB_BUFSIZE_DEFAULT_BUF16_gc;
    usb_ep[RX_EP].OUT.STATUS = USB_BUSNAK_bm;
    usb_ep[RX_EP].OUT.DATAPTR = (uint16_t)usb_rx_buf;
    usb_ep[RX_EP].OUT.CTRL = USB_TYPE_BULKINT_gc | USB_BUFSIZE_DEFAULT_BUF64_gc;
    usb_ep[TX_EP].IN.STATUS = USB_BUSNAK_bm;
    usb_ep[TX_EP].IN.CNT = 0;
    usb_ep[TX_EP].IN.DATAPTR = (uint16_t)usb_tx_buf[0];
    usb_ep[TX_EP].IN.CTRL = USB_TYPE_BULKINT_gc | USB_BUFSIZE_DEFAULT_BUF64_gc;
    usb_tx_bank = usb_tx_len = usb_tx_last = usb_tx_flush = usb_tx_timed_out = 0;
    usb_rx_arm();
}

static void usb_reset(void)                 /* at the start and at a bus reset */
{
    uint8_t i;
    USB0.ADDR = 0;
    usb_config = usb_line_state = 0;
    usb_rx_len = usb_rx_pos = usb_rx_armed = 0;
    usb_tx_len = usb_tx_last = usb_tx_flush = 0;
    usb_ep0_state = EP0_IDLE;
    for (i = 1; i <= TX_EP; i++) {
        usb_ep[i].OUT.CTRL = USB_TYPE_DISABLE_gc;
        usb_ep[i].IN.CTRL = USB_TYPE_DISABLE_gc;
    }
    usb_ep[0].OUT.STATUS = 0;               /* ready for the first SETUP */
    usb_ep[0].OUT.CNT = 0;
    usb_ep[0].OUT.DATAPTR = (uint16_t)usb_ep0_out;
    usb_ep[0].OUT.CTRL = EP_CONTROL;
    usb_ep[0].IN.STATUS = USB_BUSNAK_bm;    /* nothing to send */
    usb_ep[0].IN.CNT = 0;
    usb_ep[0].IN.DATAPTR = (uint16_t)usb_ep0_in;
    usb_ep[0].IN.CTRL = EP_CONTROL;
}

static void usb_setup(void)
{
    uint8_t type = usb_ep0_out[0], request = usb_ep0_out[1], i;
    uint16_t value = usb_ep0_out[2] | (uint16_t)usb_ep0_out[3] << 8;
    uint16_t index = usb_ep0_out[4] | (uint16_t)usb_ep0_out[5] << 8;
    uint16_t length = usb_ep0_out[6] | (uint16_t)usb_ep0_out[7] << 8;

    /* a new control transfer: no stall, nothing pending; data and status start with DATA1 */
    usb_ep[0].OUT.CTRL = EP_CONTROL;
    usb_ep[0].IN.CTRL = EP_CONTROL;
    ep_out_clr(0, USB_EPSETUP_bm | USB_TRNCOMPL_bm);
    ep_out_set(0, USB_TOGGLE_bm);
    ep_in_clr(0, USB_TRNCOMPL_bm);
    ep_in_set(0, USB_BUSNAK_bm | USB_TOGGLE_bm);
    usb_ep0_state = EP0_IDLE;
    usb_ep0_arm_out();                      /* the status stage, a SET_LINE_CODING's data */

    if (request == GET_DESCRIPTOR && type == 0x80) {
        for (i = 0; i < USB_DESC_COUNT; i++) {
            if (usb_desc_list[i].value == value) {
                usb_ep0_reply(usb_desc_list[i].addr, usb_desc_list[i].length, length);
                return;
            }
        }
    } else if (request == SET_ADDRESS && type == 0x00) {
        usb_new_addr = (uint8_t)(value & 0x7F); /* valid after the status stage */
        usb_ep0_status(EP0_ADDRESS);
        return;
    } else if (request == SET_CONFIGURATION && type == 0x00) {
        usb_config = (uint8_t)value;
        if (usb_config)
            usb_endpoints();
        usb_ep0_status(EP0_STATUS_IN);
        return;
    } else if (request == GET_CONFIGURATION && type == 0x80) {
        usb_ep0_in[0] = usb_config;
        usb_ep0_reply(usb_ep0_in, 1, length);
        return;
    } else if (request == GET_STATUS && (type & 0x80)) {
        usb_ep0_in[0] = usb_ep0_in[1] = 0;
        usb_ep0_reply(usb_ep0_in, 2, length);
        return;
    } else if ((request == CLEAR_FEATURE || request == SET_FEATURE) && type == 0x02 &&
               value == 0) {                /* endpoint halt */
        i = (uint8_t)(index & 0x7F);
        if (i >= 1 && i <= TX_EP) {
            USB_EP_t *ep = (index & 0x80) ? &usb_ep[i].IN : &usb_ep[i].OUT;
            if (request == SET_FEATURE) {
                ep->CTRL |= USB_DOSTALL_bm;
            } else {
                ep->CTRL &= (uint8_t)~USB_DOSTALL_bm;
                if (index & 0x80)
                    ep_in_clr(i, USB_TOGGLE_bm);    /* DATA0 again */
                else
                    ep_out_clr(i, USB_TOGGLE_bm);
            }
            usb_ep0_status(EP0_STATUS_IN);
            return;
        }
    } else if (request == SET_INTERFACE && type == 0x01) {
        usb_ep0_status(EP0_STATUS_IN);
        return;
    } else if (request == GET_INTERFACE && type == 0x81) {
        usb_ep0_in[0] = 0;
        usb_ep0_reply(usb_ep0_in, 1, length);
        return;
    } else if (index == 0) {                /* the CDC interface */
        if (request == CDC_GET_LINE_CODING && type == 0xA1) {
            usb_ep0_reply(usb_line_coding, 7, length);
            return;
        }
        if (request == CDC_SET_LINE_CODING && type == 0x21) {
            usb_ep0_state = EP0_LINE_CODING;    /* the 7 bytes come with the next OUT */
            return;
        }
        if (request == CDC_SET_CONTROL_LINE_STATE && type == 0x21) {
            usb_line_state = (uint8_t)value;
            usb_ep0_status(EP0_STATUS_IN);
            return;
        }
        if (request == CDC_SEND_BREAK && type == 0x21) {
            usb_ep0_status(EP0_STATUS_IN);
            return;
        }
    }
    usb_ep[0].OUT.CTRL = EP_CONTROL | USB_DOSTALL_bm;   /* not supported: stall */
    usb_ep[0].IN.CTRL = EP_CONTROL | USB_DOSTALL_bm;
}

/* bulk IN: a packet of the bank goes out, the other bank is filled */
static uint8_t usb_tx_free(void)
{
    return (usb_ep[TX_EP].IN.STATUS & USB_BUSNAK_bm) != 0;
}

static void usb_tx_send(void)               /* interrupts off, the endpoint free */
{
    usb_ep[TX_EP].IN.DATAPTR = (uint16_t)usb_tx_buf[usb_tx_bank];
    usb_ep[TX_EP].IN.CNT = usb_tx_len;
    usb_tx_last = usb_tx_len;
    usb_tx_bank ^= 1;
    usb_tx_len = 0;
    /* after a full packet a zero length one ends the transfer, unless more follows */
    usb_tx_flush = usb_tx_last == DATA_SIZE ? TX_FLUSH_MS : 0;
    ep_in_clr(TX_EP, USB_TRNCOMPL_bm | USB_BUSNAK_bm);
}

/* bulk OUT: a received packet is read from the buffer, then the endpoint is armed again */
static uint8_t usb_rx_check(void)           /* interrupts off */
{
    if (usb_rx_pos < usb_rx_len)
        return 1;
    if (!usb_rx_armed || !(usb_ep[RX_EP].OUT.STATUS & USB_BUSNAK_bm))
        return 0;                           /* nothing came */
    usb_rx_armed = 0;
    usb_rx_len = (uint8_t)usb_ep[RX_EP].OUT.CNT;
    usb_rx_pos = 0;
    if (usb_rx_len == 0) {                  /* an empty packet */
        usb_rx_arm();
        return 0;
    }
    return 1;
}

ISR(USB0_BUSEVENT_vect)
{
    uint8_t f = USB0.INTFLAGSA;
    USB0.INTFLAGSA = f;
    if (f & USB_RESET_bm) {
        usb_reset();
        $UB(usb_reset)
    }
    if (f & USB_SOF_bm) {
        usb_ms++;
        if (usb_config && usb_tx_flush && --usb_tx_flush == 0) {
            if (!usb_tx_free())
                usb_tx_flush = 1;           /* at the next frame */
            else if (usb_tx_len || usb_tx_last == DATA_SIZE)
                usb_tx_send();
        }
    }
    if (f & USB_SUSPEND_bm) {
        $UB(usb_suspend)
    }
    if (f & USB_RESUME_bm) {
        $UB(usb_resume)
    }
}

ISR(USB0_TRNCOMPL_vect)
{
    USB0.INTFLAGSB = USB_SETUP_bm | USB_TRNCOMPL_bm;
    if (usb_ep[0].OUT.STATUS & USB_EPSETUP_bm) {
        usb_setup();
        return;
    }
    if (usb_ep[0].IN.STATUS & USB_TRNCOMPL_bm) {
        ep_in_clr(0, USB_TRNCOMPL_bm);
        if (usb_ep0_state == EP0_ADDRESS) {
            USB0.ADDR = usb_new_addr;
            usb_ep0_state = EP0_IDLE;
        } else if (usb_ep0_state == EP0_DATA_IN && (usb_ep0_left || usb_ep0_zlp)) {
            usb_ep0_next();
        } else {
            usb_ep0_state = EP0_IDLE;
        }
    }
    if (usb_ep[0].OUT.STATUS & USB_TRNCOMPL_bm) {
        if (usb_ep0_state == EP0_LINE_CODING) {
            memcpy(usb_line_coding, usb_ep0_out, 7);
            usb_ep0_arm_out();
            usb_ep0_status(EP0_STATUS_IN);
        } else {                            /* a status stage */
            usb_ep0_state = EP0_IDLE;
            usb_ep0_arm_out();
        }
    }
}

void usb_init(void)
{
    uint16_t n = 0;
$VREG
    usb_reset();
    USB0.EPPTR = (uint16_t)usb_ep;
    USB0.INTCTRLA = USB_RESET_bm | USB_SOF_bm | USB_SUSPEND_bm | USB_RESUME_bm;
    USB0.INTCTRLB = USB_SETUP_bm | USB_TRNCOMPL_bm;
    USB0.CTRLA = USB_ENABLE_bm | TX_EP;     /* MAXEP: endpoints 0 .. 3 */
    while (!(CLKCTRL.USBPLLSTATUS & CLKCTRL_PLLS_bm) && --n)
        ;                                   /* the 48 MHz of the USB */
    USB0.CTRLB = USB_ATTACH_bm;             /* the pull-up at DP: the host sees us */
$STDIO
    $UB(init)
}

uint8_t usb_configured(void)
{
    return usb_config;
}

uint8_t usb_dtr(void)
{
    return usb_config && (usb_line_state & 0x01);
}

uint32_t usb_baud(void)
{
    uint32_t b;
    uint8_t sreg = SREG;
    cli();
    memcpy(&b, usb_line_coding, 4);         /* little endian, as the AVR */
    SREG = sreg;
    return b;
}

uint8_t usb_available(void)
{
    uint8_t n = 0, sreg = SREG;
    cli();
    if (usb_config && usb_rx_check())
        n = (uint8_t)(usb_rx_len - usb_rx_pos);
    SREG = sreg;
    return n;
}

int usb_read(void)
{
    uint8_t c, sreg = SREG;
    cli();
    if (!usb_config || !usb_rx_check()) {
        SREG = sreg;
        return -1;
    }
    c = usb_rx_buf[usb_rx_pos++];
    if (usb_rx_pos >= usb_rx_len)
        usb_rx_arm();                       /* the packet is read: the next one */
    SREG = sreg;
    return c;
}

uint8_t usb_getc(void)
{
    int c;
    while ((c = usb_read()) < 0)
        ;
    return (uint8_t)c;
}

void usb_putc(char c)
{
    uint8_t sreg = SREG, t;
    if (!usb_config)
        return;
    cli();
    if (usb_tx_len == DATA_SIZE) {          /* a full packet waits for the endpoint */
        if (usb_tx_timed_out && !usb_tx_free()) {
            SREG = sreg;                    /* the host still does not read */
            return;
        }
        t = usb_ms;
        while (!usb_tx_free()) {
            SREG = sreg;
            if ((uint8_t)(usb_ms - t) >= TX_TIMEOUT_MS || !usb_config) {
                usb_tx_timed_out = 1;
                return;
            }
            cli();
        }
        usb_tx_timed_out = 0;
        usb_tx_send();
    }
    usb_tx_buf[usb_tx_bank][usb_tx_len++] = (uint8_t)c;
    if (usb_tx_len == DATA_SIZE && usb_tx_free())
        usb_tx_send();
    else
        usb_tx_flush = usb_tx_len == DATA_SIZE ? 1 : TX_FLUSH_MS;
    SREG = sreg;
}

void usb_puts(const char *s)
{
    while (*s)
        usb_putc(*s++);
}

void usb_write(const uint8_t *data, uint16_t len)
{
    while (len--)
        usb_putc((char)*data++);
}

void usb_flush(void)
{
    uint8_t sreg = SREG;
    cli();
    if (usb_config && usb_tx_len) {
        if (usb_tx_free())
            usb_tx_send();
        else
            usb_tx_flush = 1;
    }
    SREG = sreg;
}
"""


def generate(cfg, f_cpu=None, lang="c"):
    """{file name: text (LF)} of the code for the settings (C only)."""
    g = _Gen(cfg)
    mods = modules(cfg)
    files = {"board.h": g.board()}
    files["system.h"], files["system.c"] = g.system(mods)
    for m in mods:
        if m.startswith("usart"):
            files[f"{m}.h"], files[f"{m}.c"] = g.usart(m)
        elif m.startswith("spi"):
            files[f"{m}.h"], files[f"{m}.c"] = g.spi(m)
        elif m.startswith("twi"):
            files[f"{m}.h"], files[f"{m}.c"] = g.twi(m)
        else:
            files[f"{m}.h"], files[f"{m}.c"] = getattr(g, m)()
    files.update(ssd.generate(sys.modules[__name__], cfg, f_cpu or cfg["system"]["f_cpu"]))
    files.update(nrf.generate(sys.modules[__name__], cfg, f_cpu or cfg["system"]["f_cpu"]))
    if cfg["system"]["main"]:
        files["main.c"] = g.main(mods)
        if "ssd1306.c" in files:
            files["main.c"] = ssd.add_to_main(files["main.c"])
        if "nrf24.c" in files:
            files["main.c"] = nrf.add_to_main(files["main.c"])
    return files
