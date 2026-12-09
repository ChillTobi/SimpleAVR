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
the crystal oscillator, external clock, prescaler; watchdog), gpio.c/h, usartN.c/h,
spiN.c/h, twiN.c/h, timer.c/h (TCA with split mode, TCB, TCD, TCE / WEX, TCF), adc.c/h,
dac.c/h, ac.c/h, zcd.c/h, ccl.c/h, evsys.c/h, opamp.c/h, rtc.c/h and, when asked for,
main.c. The USB of the AVR DU is not generated (its pins stay USB).

The same interface as simpleavr_codegen (the AVR code generator): the window of
simpleavr_codegen_ui works with this module. Code between /* USER CODE BEGIN x */ and
/* USER CODE END x */ stays when the files are generated again; the settings live in
<project>.codegen.json.
"""

import json
import re

# shared with the AVR code generator (the window uses them through this module too)
from simpleavr_codegen import (GEN_MARK, CONFIG_EXT, _ub, _head, _header,  # noqa: F401
                               fmt_hz, merge_user_code, is_generated, plan, write_files,
                               config_path)
from simpleavr_codegen import KIND_COLORS as _KC
import simpleavr_codegen_dx_data as dd

KIND_COLORS = dict(_KC, logic="#b39ddb", event="#ffab91")

ARCH = "avrdx"
FAMILY_NAME = {"DA": "AVR DA", "DB": "AVR DB", "DD": "AVR DD", "DU": "AVR DU", "EB": "AVR EB"}
TARGETS = tuple((tg, f"{FAMILY_NAME[v[0]]}, {v[4]}") for tg, v in dd.PACKAGES.items())
FLASH_SIZES = tuple(sorted({v[0] for v in dd.DEVICES.values()}, reverse=True))   # KB
F_MAX = 24_000_000
_DEV_RE = re.compile(r"^avr(\d+)(da|db|dd|du|eb)(\d+)(s?)$")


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
    return 20_000_000 if family(cfg_or_target) == "EB" else F_MAX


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
         "LUT": "logic", "EVOUT": "event", "OP": "analog"}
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
    if per in ("dac", "adc"):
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
    return OSCHF_FREQS if feat(cfg_or_target, "frqsel") else (20_000_000,)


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
              ("osc32k", "Internal 32.768 kHz (OSC32K)"))
TCB_CLOCKS = (("div1", "Clock / 1", 1), ("div2", "Clock / 2", 2))
TCB_DIV = {k: d for k, _, d in TCB_CLOCKS}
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
RTC_PERIODS = tuple((n, f"{n} cycles" + (f" ({n * 1000 / 32768:.4g} ms)" if n < 32768 else
                                          " (1 s)")) for n in (4, 8, 16, 32, 64, 128, 256,
                                                              512, 1024, 2048, 4096, 8192,
                                                              16384, 32768))


def _usart_defaults():
    return {"baud": 115200, "bits": 8, "parity": "none", "stop": 1, "clk2x": False,
            "rx_irq": True, "rx_buf": 64, "stdio": False, "rx_pull": True}


def _timer_defaults(t):
    if t.startswith("tca"):
        return {"on": False, "mode": "pwm", "presc": 1, "period": 23999, "hperiod": 255,
                "duty": [50] * 6, "irq": False}
    if t.startswith("tcd"):
        return {"on": False, "clock": "clkper", "cntpres": 1, "syncpres": 1, "period": 2399,
                "outputs": "independent", "duty_a": 50, "duty_b": 50, "dead": 0,
                "irq": False}
    if t.startswith("tce"):
        return {"on": False, "mode": "pwm", "presc": 1, "period": 19999, "duty": [50] * 4,
                "irq": False, "dti": False, "dead_ls": 4, "dead_hs": 4}
    if t.startswith("tcf"):
        return {"on": False, "mode": "frq", "clock": "clkper", "presc": 1, "period": 9999,
                "irq": False}
    return {"on": False, "mode": "pwm8", "clock": "div2", "period": 255, "duty": 50,
            "irq": False}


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
                   "vdd_mv": 3300},
        "routes": {i.lower(): route_order(target, i)[0] for i in dd.ROUTES[target]},
        "adc": {"ref": "vdd", "aref_mv": 2500, "res": adc_bits(target)[0], "samplen": 0,
                "accum": 1, "temp": False, "gain": 1},
        "dac": {"ref": "vdd"},
        "rtc": {"on": False, "clock": "osc32k", "period": 1024, "irq": True},
        "acref": {"ref": "2v048"},              # VREF.ACREF: the DACREF of the comparators
        "ccl": {"seq": ["DISABLE"] * 3},        # the sequencers of LUT0/1, 2/3, 4/5
        "evsys": {"ch": [{"gen": "OFF", "users": ["OFF"] * 3} for _ in range(10)]},
    }
    for i in ALL_INSTANCES_LOWER:              # all: the pages read them on any target
        if i.startswith("usart"):
            cfg[i] = _usart_defaults()
        elif i.startswith("spi"):
            cfg[i] = {"mode": 0, "order": "msb", "div": 4}
        elif i.startswith("twi"):
            cfg[i] = {"freq": 100_000, "pullup": False, "timeout": True}
        elif i.startswith("tc"):
            cfg[i] = _timer_defaults(i)
        elif i.startswith("ac"):
            cfg[i] = {"on": False, "pos": "AINP0", "neg": "DACREF", "dacref_mv": 1024,
                      "hyst": "NONE", "invert": False, "irq": "none"}
        elif i.startswith("zcd"):
            cfg[i] = {"on": False, "invert": False, "irq": "none"}
        elif i.startswith("lut"):
            cfg[i] = {"on": False, "truth": 0x00, "in": ["MASK"] * 3, "filter": "DISABLE",
                      "edge": False, "clock": "CLKPER", "irq": "none"}
        elif i.startswith("op"):
            cfg[i] = {"on": False, "mode": "follower", "pos": "inp", "gain": 3}
    set_clock(cfg)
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
    if s["clock"] == "extclk" and "extclk" in cp:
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
    for m in ("adc", "dac", "rtc", "ac", "zcd", "ccl", "evsys", "opamp"):
        if used(cfg, m):
            out.append(m)
    return out


MODULES = ("gpio",) + USARTS + SPIS + TWIS + ("timer", "adc", "dac", "rtc", "ac", "zcd", "ccl",
                                              "evsys", "opamp")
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


def evsys_used(cfg):
    """The channels in use: [(n, generator, [users])]."""
    out = []
    for n, ch in enumerate(cfg["evsys"]["ch"][:ev_channels(cfg)]):
        us = list(dict.fromkeys(u for u in ch["users"] if u != "OFF"))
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
    if per in EVOUTS:
        return bool(pins_of(cfg, per))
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
        return 0xFFFFFF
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
    return {"oschf": cfg["system"]["oschf"], "osc32k": 32768}.get(
        k, f if f is not None else cfg["system"]["f_cpu"])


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
                ("timer", "Periodic interrupt (24 bit, TOP = CMP)"))
    if t.startswith("tca"):
        return (("pwm", "PWM, single slope (TOP = PER)"),
                ("pwm_dual", "PWM, dual slope (TOP = PER)"),
                ("split", "Split: two 8 bit PWM timers (WO0..2, WO3..5)"),
                ("timer", "Timer (normal, TOP = PER)"))
    return (("pwm8", "8 bit PWM (period CCMPL, duty CCMPH)"),
            ("timer", "Periodic interrupt (16 bit, TOP = CCMP)"))


def adc_channels(cfg):
    """[(name, MUXPOS macro)] of the ADC inputs (with the internal ones)."""
    out = [(pin_name(cfg, p).upper(), f"ADC_MUXPOS_AIN{dd.AIN[cfg['target']][p]}_gc")
           for p in func_pins(cfg, "ain")]
    if cfg["adc"]["temp"]:
        out.append(("TEMP", "ADC_MUXPOS_TEMPSENSE_gc"))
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
              ("OSC32K", "32.768 kHz oscillator"), ("OSC1K", "1.024 kHz"))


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
        r = usart_baud(f, c["baud"], c["clk2x"])
        U = u.upper()
        if r is None:
            out.append(("error", f"{U}: {c['baud']} baud cannot be reached with a "
                        f"{fmt_hz(f)} clock."))
        elif abs(r[2]) > 2:
            out.append(("warning", f"{U}: the baud rate is {r[2]:+.1f} % off."))
        fs = funcs_of(cfg, u)
        if c["stdio"]:
            stdio.append(U)
            if f"{u}_txd" not in fs:
                out.append(("warning", f"{U}: printf() needs TX ({func_pin(cfg, u + '_txd')})."))
    if len(stdio) > 1:
        out.append(("error", f"printf() / scanf(): only one USART ({', '.join(stdio)})."))
    for sp in SPIS:
        if not used(cfg, sp):
            continue
        fs = funcs_of(cfg, sp)
        S = sp.upper()
        if f"{sp}_sck" not in fs:
            out.append(("error", f"{S}: SCK ({func_pin(cfg, sp + '_sck')}) is needed."))
        if f"{sp}_mosi" not in fs and f"{sp}_miso" not in fs:
            out.append(("error", f"{S}: MOSI or MISO is needed."))
    for tw in TWIS:
        if not used(cfg, tw):
            continue
        T = tw.upper()
        if len(funcs_of(cfg, tw)) != 2:
            out.append(("error", f"{T}: SDA ({func_pin(cfg, tw + '_sda')}) and SCL "
                        f"({func_pin(cfg, tw + '_scl')}) are needed together."))
        if twi_baud(f, cfg[tw]["freq"]) is None:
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
            if f"{t}_wo1" in funcs_of(cfg, t):
                out.append(("error", f"{T}: WO1 (the NCO and 8 bit PWM modes) is not "
                            "generated; use WO0."))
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
    # event system
    seen = {}
    for n, gen, users in evsys_used(cfg):
        if gen == "OFF" and users:
            out.append(("warning", f"Event channel {n}: users, but no generator."))
        if gen.startswith("PORT") and gen.split("_PIN")[0][4] not in ports(tg):
            out.append(("error", f"Event channel {n}: no {gen} on this chip."))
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
             "void system_init(void);"]
        if s["wdt"] != "off":
            h += ["/* the watchdog: call it more often than its time-out */",
                  "static inline void system_wdt_reset(void)",
                  "{", "    __asm__ __volatile__(\"wdr\");", "}"]
        hdr = _header("system.h", "System: clocks, watchdog, the start of the code", h,
                      includes=("<stdint.h>",))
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
        if (src == "oschf" or tcd_oschf) and (feat(c, "frqsel") or s["autotune"]):
            fr = s["oschf"] // 1_000_000
            at = {"bm": "CLKCTRL_AUTOTUNE_bm", "32K": "CLKCTRL_AUTOTUNE_32K_gc",
                  "XOSC32K": "CLKCTRL_AUTOTUNE_XOSC32K_gc"}.get(feat(c, "autotune"))
            bits = ([f"CLKCTRL_FRQSEL_{fr}M_gc"] if feat(c, "frqsel") else []) + \
                ([at] if s["autotune"] and at else [])
            cc += [f"    /* OSCHF at {fr} MHz" + (", tuned to the 32.768 kHz crystal"
                                                   if s["autotune"] else "") + " */",
                   f"    _PROTECTED_WRITE(CLKCTRL.OSCHFCTRLA, {' | '.join(bits)});"]
        if src == "xoschf":
            hz = s["xtal_hz"]
            rng = "8M" if hz <= 8_000_000 else "16M" if hz <= 16_000_000 else \
                "24M" if hz <= 24_000_000 else "32M"
            cc += [f"    /* the crystal ({fmt_hz(hz)}) at XTALHF1 / XTALHF2 */",
                   f"    _PROTECTED_WRITE(CLKCTRL.XOSCHFCTRLA, CLKCTRL_FRQRANGE_{rng}_gc | "
                   "CLKCTRL_CSUTHF_4K_gc | CLKCTRL_ENABLE_bm);"]
        elif src == "extclk" and feat(c, "xoschf"):
            cc += [f"    /* an external clock ({fmt_hz(s['extclk_hz'])}) at EXTCLK */",
                   "    _PROTECTED_WRITE(CLKCTRL.XOSCHFCTRLA, CLKCTRL_SELHF_bm | "
                   "CLKCTRL_ENABLE_bm);"]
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
        cc += ["}", "", "void system_init(void)", "{", "    clock_init();"]
        if s["wdt"] != "off":
            cc.append(f"    _PROTECTED_WRITE(WDT.CTRLA, WDT_PERIOD_{s['wdt_period']}_gc);"
                      f"   /* {dict(WDT_PERIODS)[s['wdt_period']]} */")
        cc += [f"    {m}_init();" for m in mods]
        cc += _ub("init")
        if s["sei"]:
            cc.append("    sei();")
        cc += ["}", ""] + _ub("functions", "") + [""]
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
        rx, tx = f"{u}_rxd" in fs, f"{u}_txd" in fs
        reg, real, err = usart_baud(self.f, s["baud"], s["clk2x"]) or (64, 0, 0)
        irq = s["rx_irq"] and rx
        stdio = s["stdio"] and tx
        h = [f"void {u}_init(void);"]
        if tx:
            h += [f"void {u}_putc(char c);", f"void {u}_puts(const char *s);",
                  f"void {u}_write(const uint8_t *data, uint16_t len);"]
        if rx:
            h += ["/* the next byte (waits for it) */", f"uint8_t {u}_getc(void);",
                  "/* the number of bytes that wait */", f"uint16_t {u}_available(void);",
                  "/* the next byte or -1 when none waits */", f"int16_t {u}_read(void);"]
        where = ", ".join(f"{FUNCS[x][1].split()[-1]} {p}" for x, p in sorted(fs.items()))
        hdr = _header(f"{u}.h", f"{U} ({where}), {s['baud']} baud", h)
        cc = _head(f"{u}.c", f"{U}: asynchronous, {s['baud']} baud, route "
                   f"{c['routes'][u]}") + \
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
        ctrlc = ["USART_CMODE_ASYNCHRONOUS_gc",
                 {"none": "USART_PMODE_DISABLED_gc", "even": "USART_PMODE_EVEN_gc",
                  "odd": "USART_PMODE_ODD_gc"}[s["parity"]],
                 f"USART_SBMODE_{s['stop']}BIT_gc", f"USART_CHSIZE_{s['bits']}BIT_gc"]
        ctrlb = (["USART_RXEN_bm"] if rx else []) + (["USART_TXEN_bm"] if tx else []) + \
            ["USART_RXMODE_CLK2X_gc" if s["clk2x"] else "USART_RXMODE_NORMAL_gc"]
        cc += [f"void {u}_init(void)", "{"] + _route_lines(c, U)
        if tx:
            cc += _dirset([fs[f"{u}_txd"]])
        if rx and s["rx_pull"]:
            p = fs[f"{u}_rxd"]
            cc.append(f"    PORT{p[1]}.PIN{p[2]}CTRL |= PORT_PULLUPEN_bm;   /* RX {p}: pull-up */")
        cc += [f"    {U}.BAUD = {reg};   /* 64 * {self.f} / ({8 if s['clk2x'] else 16} * "
               f"{s['baud']}): {real:.0f} baud, {err:+.2f} % */",
               f"    {U}.CTRLC = {' | '.join(ctrlc)};"]
        if irq:
            cc.append(f"    {U}.CTRLA = USART_RXCIE_bm;")
        cc.append(f"    {U}.CTRLB = {' | '.join(ctrlb)};")
        if stdio:
            cc.append(f"    stdout = &{u}_stream;")
            if rx:
                cc.append(f"    stdin = &{u}_stream;")
        cc += _ub("init") + ["}", ""]
        if tx:
            cc += [f"void {u}_putc(char c)", "{",
                   f"    while (!({U}.STATUS & USART_DREIF_bm))", "        ;",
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
                   f"    return ({U}.STATUS & USART_RXCIF_bm) ? 1 : 0;", "}", "",
                   f"int16_t {u}_read(void)", "{",
                   f"    if (!({U}.STATUS & USART_RXCIF_bm))", "        return -1;",
                   f"    return {U}.RXDATAL;", "}", "", f"uint8_t {u}_getc(void)", "{",
                   f"    while (!({U}.STATUS & USART_RXCIF_bm))", "        ;",
                   f"    return {U}.RXDATAL;", "}", ""]
        cc += _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── SPI ──
    def spi(self, sp):
        c = self.c
        s = c[sp]
        S = sp.upper()
        fs = funcs_of(c, sp)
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

    # ── TWI ──
    def twi(self, tw):
        c = self.c
        s = c[tw]
        T = tw.upper()
        fs = funcs_of(c, tw)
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
                h += [f"void {t}_init(void);",
                      "/* the compare value (24 bit): " + (
                          "WO0 toggles at it" if k["mode"] == "frq" else "the period") + " */",
                      f"void {t}_set_compare(uint32_t value);",
                      f"void {t}_start(void);", f"void {t}_stop(void);", ""]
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
            cc += [f"ISR({T}_LUNF_vect)", "{",
                   f"    {T}.SPLIT.INTFLAGS = TCA_SPLIT_LUNF_bm;"] + \
                _ub(f"{t}_underflow") + ["}", ""]
        return cc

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
        cc += [f"    {T}.CTRLA = TCE_CLKSEL_DIV{k['presc']}_gc | TCE_ENABLE_bm;"] + \
            _ub(f"{t}_init") + ["}", "",
               f"void {t}_set_compare(uint8_t ch, uint16_t value)", "{",
               "    switch (ch) {",
               f"    case 0: {T}.CMP0BUF = value; break;",
               f"    case 1: {T}.CMP1BUF = value; break;",
               f"    case 2: {T}.CMP2BUF = value; break;",
               f"    case 3: {T}.CMP3BUF = value; break;",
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
        c = self.c
        T = t.upper()
        fs = funcs_of(c, t)
        wo0 = f"{t}_wo0" in fs and k["mode"] == "frq"
        hz = timer_freq(c, t, self.f)
        clk = {"clkper": "CLKPER", "oschf": "OSCHF", "osc32k": "OSC32K"}[k["clock"]]
        cc = [f"void {t}_init(void)", "{"] + _route_lines(c, T) + \
            (_dirset([fs[f"{t}_wo0"]]) if wo0 else []) + \
            [f"    {T}.CTRLB = TCF_WGMODE_FRQ_gc | TCF_CLKSEL_{clk}_gc;",
             f"    {T}.CMP = {int(k['period'])}UL;   /* " +
             (f"WO0 {fmt_hz(hz)}" if k["mode"] == "frq" else fmt_hz(hz)) + " */"]
        if wo0:
            cc.append(f"    {T}.CTRLC = TCF_WO0EN_bm;")
        if k["irq"]:
            cc.append(f"    {T}.INTCTRL = TCF_CMP0_bm;")
        cc += [f"    while ({T}.STATUS & TCF_CTRLABUSY_bm)   /* its own clock domain */",
               "        ;",
               f"    {T}.CTRLA = TCF_PRESC_DIV{k['presc']}_gc | TCF_ENABLE_bm;"] + \
            _ub(f"{t}_init") + ["}", "",
               f"void {t}_set_compare(uint32_t value)", "{",
               f"    while ({T}.STATUS & TCF_CMP0BUSY_bm)", "        ;",
               f"    {T}.CMP = value;", "}", "",
               f"void {t}_start(void)", "{", f"    while ({T}.STATUS & TCF_CTRLABUSY_bm)",
               "        ;", f"    {T}.CTRLA |= TCF_ENABLE_bm;", "}", "",
               f"void {t}_stop(void)", "{", f"    while ({T}.STATUS & TCF_CTRLABUSY_bm)",
               "        ;", f"    {T}.CTRLA &= (uint8_t)~TCF_ENABLE_bm;", "}", ""]
        if k["irq"]:
            cc += [f"ISR({T}_INT_vect)", "{", f"    {T}.INTFLAGS = TCF_CMP0_bm;"] + \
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
        if k["mode"] == "pwm8":
            if fs:
                cc += _dirset(sorted(fs.values()))
            duty = round(k["duty"] * (k["period"] + 1) / 100)
            cc += [f"    {T}.CCMPL = {k['period']};   /* period: {fmt_hz(hz)} */",
                   f"    {T}.CCMPH = {min(duty, 255)};   /* {k['duty']} % */",
                   f"    {T}.CTRLB = TCB_CNTMODE_PWM8_gc" + (" | TCB_CCMPEN_bm;" if fs
                                                              else ";")]
        else:
            cc += [f"    {T}.CCMP = {k['period']};   /* {fmt_hz(hz)} */",
                   f"    {T}.CTRLB = TCB_CNTMODE_INT_gc;"]
        if k["irq"]:
            cc.append(f"    {T}.INTCTRL = TCB_CAPT_bm;")
        cc += [f"    {T}.CTRLA = TCB_CLKSEL_{k['clock'].upper()}_gc | TCB_ENABLE_bm;"] + \
            _ub(f"{t}_init") + ["}", ""]
        if k["mode"] == "pwm8":
            cc += [f"void {t}_set_duty(uint8_t percent)", "{",
                   f"    {T}.CCMPH = (uint8_t)(((uint16_t){T}.CCMPL + 1) * percent / 100);",
                   "}", ""]
        if k["irq"]:
            cc += [f"ISR({T}_INT_vect)", "{", f"    {T}.INTFLAGS = TCB_CAPT_bm;"] + \
                _ub(f"{t}_period") + ["}", ""]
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
        hdr = _header("adc.h", f"ADC0: {bits} bit, reference "
                      f"{dict(ADC_REFS)[a['ref']]}", h)
        cc = _head("adc.c", f"ADC0: {bits} bit, single ended") + \
            ["#include <avr/io.h>", '#include "adc.h"', ""] + _ub("includes", "") + [""]
        cc += ["void adc_init(void)", "{",
               f"    VREF.ADC0REF = VREF_REFSEL_{REF_GC[a['ref']]}_gc;",
               f"    ADC0.CTRLC = ADC_PRESC_DIV{div}_gc;   /* ADC clock "
               f"{fmt_hz(self.f / div)} */",
               f"    ADC0.SAMPCTRL = {int(a['samplen'])};",
               "    ADC0.CTRLB = " + (f"ADC_SAMPNUM_ACC{acc}_gc;" if acc > 1 else
                                     "ADC_SAMPNUM_NONE_gc;"),
               f"    ADC0.CTRLA = ADC_RESSEL_{bits}BIT_gc | ADC_ENABLE_bm;"] + _ub("init") + \
            ["}", "", "uint16_t adc_read(uint8_t ch)", "{", "    ADC0.MUXPOS = ch;",
             "    ADC0.COMMAND = ADC_STCONV_bm;", "    while (!(ADC0.INTFLAGS & ADC_RESRDY_bm))",
             "        ;", "    return (uint16_t)(ADC0.RES" +
             (f" / {acc}" if acc > 1 else "") + ");   /* reading RES clears the flag */",
             "}", "", "uint16_t adc_read_mv(uint8_t ch)", "{",
             f"    return (uint16_t)((uint32_t)adc_read(ch) * ADC_VREF_MV >> {bits});", "}", ""] + \
            _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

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
        hdr = _header("adc.h", f"ADC0: {bits} bit, reference "
                      f"{dict(ADC_REFS)[a['ref']]}", h)
        cc = _head("adc.c", f"ADC0: {bits} bit, single ended" +
                   (f", PGA gain {gain}" if gain > 1 else "")) + \
            ["#include <avr/io.h>", '#include "adc.h"', ""] + _ub("includes", "") + [""]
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
        cc += ["    ADC0.CTRLA = ADC_ENABLE_bm;"] + _ub("init") + \
            ["}", "", "uint16_t adc_read(uint8_t ch)", "{",
             f"    ADC0.MUXPOS = ch{via};",
             "    ADC0.INTFLAGS = ADC_RESRDY_bm;",
             f"    ADC0.COMMAND = ADC_MODE_{mode}_gc | ADC_START_IMMEDIATE_gc;",
             "    while (!(ADC0.INTFLAGS & ADC_RESRDY_bm))", "        ;",
             "    return (uint16_t)(ADC0.RESULT" + (f" / {acc}" if acc > 1 else "") + ");",
             "}", "", "uint16_t adc_read_mv(uint8_t ch)", "{",
             "    return (uint16_t)((uint32_t)adc_read(ch) * ADC_VREF_MV" +
             (" / ADC_GAIN" if gain > 1 else "") + f" >> {bits});", "}", ""] + \
            _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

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
        r = self.c["rtc"]
        clk = feat(self.c, "rtc_xosc") if r["clock"] == "xosc32k" else "OSC32K"
        n = int(r["period"])
        h = ["void rtc_init(void);"]
        hdr = _header("rtc.h", f"RTC: periodic interrupt (PIT) every {n} cycles of the "
                      f"{clk}", h)
        cc = _head("rtc.c", f"RTC: periodic interrupt every {n} / 32768 s") + \
            ["#include <avr/io.h>", "#include <avr/interrupt.h>", '#include "rtc.h"', ""] + \
            _ub("includes", "") + [""] + \
            ["void rtc_init(void)", "{", "    while (RTC.STATUS)", "        ;",
             f"    RTC.CLKSEL = RTC_CLKSEL_{clk}_gc;", "    while (RTC.PITSTATUS)", "        ;"] + \
            (["    RTC.PITINTCTRL = RTC_PI_bm;"] if r["irq"] else []) + \
            [f"    RTC.PITCTRLA = RTC_PERIOD_CYC{n}_gc | RTC_PITEN_bm;"] + _ub("init") + \
            ["}", ""]
        if r["irq"]:
            cc += ["ISR(RTC_PIT_vect)", "{", "    RTC.PITINTFLAGS = RTC_PI_bm;"] + \
                _ub("rtc_pit") + ["}", ""]
        cc += _ub("functions", "") + [""]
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
                  "AC_CMPSTATE_bm) != 0; }"]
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
            mux = (["AC_INVERT_bm"] if k["invert"] else []) + \
                [f"AC_MUXPOS_{k['pos']}_gc", f"AC_MUXNEG_{k['neg']}_gc"]
            cc += [f"    /* {A}: {k['pos']} - {k['neg']} */"]
            if outs:
                cc += _route_lines(c, A) + _dirset(outs)
            cc.append(f"    {A}.MUXCTRL = {' | '.join(mux)};")
            if k["neg"] == "DACREF":
                cc.append(f"    {A}.DACREF = {min(255, ac_dacref(c, a))};   /* "
                          f"{k['dacref_mv']} mV */")
            if k["irq"] != "none":
                cc.append(f"    {A}.INTCTRL = {feat(c, 'ac_int')}{mode[k['irq']]}_gc | "
                          "AC_CMP_bm;")
                isr += [f"ISR({A}_AC_vect)", "{", f"    {A}.STATUS = AC_CMPIF_bm;"] + \
                    _ub(a) + ["}", ""]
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
                (["CCL_EDGEDET_EN_gc"] if k["edge"] else []) + \
                (["CCL_OUTEN_bm"] if outs else []) + ["CCL_ENABLE_bm"]
            cc.append(f"    CCL.LUT{n}CTRLA = {' | '.join(a)};")
        cc += ["    CCL.CTRLA = CCL_ENABLE_bm;"] + _ub("init") + ["}", ""]
        if ints:
            cc += ["ISR(CCL_CCL_vect)", "{", "    uint8_t flags = CCL.INTFLAGS;",
                   "    CCL.INTFLAGS = flags;"]
            for n in sorted(ints):
                cc += [f"    if (flags & CCL_INT_{n}_bm) {{"] + _ub(f"lut{n}", "        ") + \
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
        for n, gen, users in chans:
            if gen != "OFF":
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

    # ── main.c ──
    def main(self, mods):
        m = _head("main.c", f"{self.dev}") + ["#include <avr/io.h>"] + \
            (["#include <stdio.h>"] if any(self.c[u]["stdio"] for u in USARTS
                                           if u in mods) else []) + \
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
        elif m.startswith("spi"):
            files[f"{m}.h"], files[f"{m}.c"] = g.spi(m)
        elif m.startswith("twi"):
            files[f"{m}.h"], files[f"{m}.c"] = g.twi(m)
        else:
            files[f"{m}.h"], files[f"{m}.c"] = getattr(g, m)()
    if cfg["system"]["main"]:
        files["main.c"] = g.main(mods)
    return files
