"""Code generator for the ATSAMD21G18A (ARM Cortex-M0+) on the Arduino MKR WiFi 1010 and
the Arduino Zero.

The header pins of the board (D0.., A0.., AREF; the Zero's ICSP and LED pins) get a
function: unused, GPIO, an external interrupt (EIC), the board's serial port Serial1, its
SPI and I2C pins (each on the SERCOM the board wires them to), a PWM output of TCC0 / TCC1
/ TCC2 / TC3 / TC4 / TC5, an ADC input, the DAC output (A0) or the ADC reference (AREF). The peripherals get their settings; generate()
turns that into C files for the CMSIS headers of the SAM D21 device pack ("sam.h"):
board.h, system.c/h (clocks: 48 MHz from the board's 32.768 kHz crystal, SysTick, watchdog),
gpio.c/h (with the EIC), uart.c/h, spi.c/h, i2c.c/h, timer.c/h, adc.c/h, dac.c/h and, when
asked for, main.c.

The same interface as simpleavr_codegen (the AVR code generator): the window of
simpleavr_codegen_ui works with either module. Code between /* USER CODE BEGIN x */ and
/* USER CODE END x */ stays when the files are generated again; the settings live in
<project>.codegen.json.
"""

import json
import re

# shared with the AVR code generator (the window uses them through this module too)
from simpleavr_codegen import (GEN_MARK, CONFIG_EXT, KIND_COLORS, _ub, _head, _header,  # noqa: F401
                               fmt_hz, merge_user_code, is_generated, plan, write_files,
                               config_path)

ARCH = "samd21"
TARGETS = (("mkrwifi1010", "Arduino MKR WiFi 1010"), ("zero", "Arduino Zero"))
TARGET_DEVICE = {"mkrwifi1010": "atsamd21g18a", "zero": "atsamd21g18a"}
# device: (name, max. clock, flash, SRAM)
DEVICES = {"atsamd21g18a": ("ATSAMD21G18A", 48_000_000, 262144, 32768)}

# the board's program starts behind the SAM-BA bootloader (8 KB)
FLASH_START = {"mkrwifi1010": 0x2000, "zero": 0x2000}

def device_of(target):
    return TARGET_DEVICE.get(target, "atsamd21g18a")


def family(cfg_or_target):
    return ARCH


def device_name(cfg):
    return DEVICES[device_of(cfg["target"])][0]


def targets_for(device):
    return [(t, x) for t, x in TARGETS if TARGET_DEVICE[t] == device.lower()]


def supported(device):
    return device.lower() in DEVICES


def device_text(device, flash=None, ram=None, eeprom=None):
    name, fmax, fl, ra = DEVICES[device.lower()]
    kb = lambda n: f"{n // 1024} KB" if n >= 1024 and n % 1024 == 0 else f"{n} bytes"
    return (f"{name}: Cortex-M0+, up to {fmax // 1_000_000} MHz, flash {kb(flash or fl)}, "
            f"RAM {kb(ram or ra)}")


# ── pins ─────────────────────────────────────────────────────────────────────
MUX = "ABCDEFGH"                                # PMUX values 0..7

# the chip's pins on the boards: (EXTINT number or None (NMI), AIN number or None,
# [(function, mux letter)]); the SERCOM functions come from the board (SERCOMS)
PINS = {
    "PA03": (3, 1, [("aref", "B")]),
    "PA02": (2, 0, [("dac", "B")]),
    "PB02": (2, 10, []),
    "PB03": (3, 11, []),
    "PB08": (8, 2, [("tc4_wo0", "E")]),
    "PB09": (9, 3, [("tc4_wo1", "E")]),
    "PA12": (12, None, [("tcc2_wo0", "E"), ("tcc0_wo6", "F")]),
    "PA14": (14, None, [("tc3_wo0", "E"), ("tcc0_wo4", "F")]),
    "PA15": (15, None, [("tc3_wo1", "E"), ("tcc0_wo5", "F")]),
    "PA18": (2, None, [("tc3_wo0", "E"), ("tcc0_wo2", "F")]),
    "PA27": (15, None, []),
    "PA04": (4, 4, [("tcc0_wo0", "E")]),
    "PA05": (5, 5, [("tcc0_wo1", "E")]),
    "PA06": (6, 6, [("tcc1_wo0", "E")]),
    "PA07": (7, 7, [("tcc1_wo1", "E")]),
    "PA22": (6, None, [("tc4_wo0", "E"), ("tcc0_wo4", "F")]),
    "PA23": (7, None, [("tc4_wo1", "E"), ("tcc0_wo5", "F")]),
    "PA10": (10, 18, [("tcc1_wo0", "E"), ("tcc0_wo2", "F")]),
    "PA11": (11, 19, [("tcc1_wo1", "E"), ("tcc0_wo3", "F")]),
    "PB10": (10, None, [("tc5_wo0", "E"), ("tcc0_wo4", "F")]),
    "PB11": (11, None, [("tc5_wo1", "E"), ("tcc0_wo5", "F")]),
    "PB22": (6, None, []),
    "PB23": (7, None, []),
    "PA09": (9, 17, [("tcc0_wo1", "E"), ("tcc1_wo3", "F")]),
    "PA08": (None, 16, [("tcc0_wo0", "E"), ("tcc1_wo2", "F")]),
    "PA19": (3, None, [("tc3_wo1", "E"), ("tcc0_wo3", "F")]),
    "PA17": (1, None, [("tcc2_wo1", "E"), ("tcc0_wo7", "F")]),
    "PA16": (0, None, [("tcc2_wo0", "E"), ("tcc0_wo6", "F")]),
    "PA21": (5, None, [("tcc0_wo7", "F")]),
    "PA20": (4, None, [("tcc0_wo6", "F")]),
}

# the boards' Serial1, SPI and I2C: target -> {peripheral: (SERCOM number, {function: (pin,
# pad, mux letter)}, (RXPO, TXPO) of the UART / (DOPO, DIPO) of the SPI)}
SERCOMS = {
    "mkrwifi1010": {
        "uart": (5, {"uart_rx": ("PB23", 3, "D"), "uart_tx": ("PB22", 2, "D")}, (3, 1)),
        "spi": (1, {"spi_mosi": ("PA16", 0, "C"), "spi_sck": ("PA17", 1, "C"),
                    "spi_miso": ("PA19", 3, "C")}, (0, 3)),
        "i2c": (0, {"sda": ("PA08", 0, "C"), "scl": ("PA09", 1, "C")}, None)},
    "zero": {
        "uart": (0, {"uart_rx": ("PA11", 3, "C"), "uart_tx": ("PA10", 2, "C")}, (3, 1)),
        "spi": (4, {"spi_miso": ("PA12", 0, "D"), "spi_mosi": ("PB10", 2, "D"),
                    "spi_sck": ("PB11", 3, "D")}, (1, 0)),
        "i2c": (3, {"sda": ("PA22", 0, "C"), "scl": ("PA23", 1, "C")}, None)},
}

# the board seen from the top, USB connector up: (header label, chip pin)
MKR_LEFT = [("AREF", "PA03"), ("A0", "PA02"), ("A1", "PB02"), ("A2", "PB03"), ("A3", "PA04"),
            ("A4", "PA05"), ("A5", "PA06"), ("A6", "PA07"), ("D0", "PA22"), ("D1", "PA23"),
            ("D2", "PA10"), ("D3", "PA11"), ("D4", "PB10"), ("D5", "PB11")]
MKR_RIGHT = [("5V", "5V"), ("VIN", "VIN"), ("VCC", "3V3"), ("GND", "GND"), ("RESET", "RESET"),
             ("D14", "PB22"), ("D13", "PB23"), ("D12", "PA09"), ("D11", "PA08"),
             ("D10", "PA19"), ("D9", "PA17"), ("D8", "PA16"), ("D7", "PA21"), ("D6", "PA20")]
MKR_NAME = {p: lab for lab, p in MKR_LEFT + MKR_RIGHT if p.startswith("P")}
MKR_NOTES = {
    "PA20": "the MKR's LED (LED_BUILTIN) is on D6",
    "PB22": "D14 is TX of Serial1 (SERCOM5); the USB serial is the native USB",
    "PB23": "D13 is RX of Serial1 (SERCOM5)",
    "PA08": "D11 is SDA of the board's I2C bus: the battery charger (BQ24195L) and the crypto "
            "chip (ECCX08) are on it, with pull-ups",
    "PA09": "D12 is SCL of the board's I2C bus: the battery charger (BQ24195L) and the crypto "
            "chip (ECCX08) are on it, with pull-ups",
    "PA16": "D8 is MOSI of the SPI header pins (SERCOM1); the WiFi module (NINA-W102) has an "
            "SPI of its own",
    "PA17": "D9 is SCK of the SPI (SERCOM1)",
    "PA19": "D10 is MISO of the SPI (SERCOM1)",
    "PA02": "A0 is also the DAC output (DAC0)",
    "PA03": "AREF: the external reference of the ADC (VREFA), else a GPIO",
}
# the Zero in the Uno form, USB and power jack at the left: the digital header at the top,
# power / analog at the bottom, the ICSP pins (the SPI) and the RX / TX LEDs at the right
ZERO_TOP = [("SCL", "PA23"), ("SDA", "PA22"), ("AREF", "PA03"), ("GND", "GND"),
            ("D13", "PA17"), ("D12", "PA19"), ("D11", "PA16"), ("D10", "PA18"), ("D9", "PA07"),
            ("D8", "PA06"), None, ("D7", "PA21"), ("D6", "PA20"), ("D5", "PA15"),
            ("D4", "PA08"), ("D3", "PA09"), ("D2", "PA14"), ("D1", "PA10"), ("D0", "PA11")]
ZERO_BOTTOM = [("NC", "NC"), ("IOREF", "3V3"), ("RESET", "RESET"), ("3V3", "3V3"),
               ("5V", "5V"), ("GND", "GND"), ("GND", "GND"), ("VIN", "VIN"), None,
               ("A0", "PA02"), ("A1", "PB08"), ("A2", "PB09"), ("A3", "PA04"), ("A4", "PA05"),
               ("A5", "PB02")]
ZERO_EDGE = [("MISO", "PA12"), ("SCK", "PB11"), ("MOSI", "PB10"), ("RX LED", "PB03"),
             ("TX LED", "PA27")]
ZERO_NAME = {e[1]: e[0].replace(" ", "_") for e in ZERO_TOP + ZERO_BOTTOM + ZERO_EDGE
             if e and e[1].startswith("P")}
ZERO_NAME.update({"PA12": "ICSP_MISO", "PB11": "ICSP_SCK", "PB10": "ICSP_MOSI"})
ZERO_NOTES = {
    "PA17": "the Zero's LED (L) is on D13",
    "PB03": "the RX LED (on when low)",
    "PA27": "the TX LED (on when low)",
    "PA11": "D0 is RX of Serial1 (SERCOM0); the programming port's serial (EDBG) is "
            "SERCOM5 at PB22 / PB23, not at a header",
    "PA10": "D1 is TX of Serial1 (SERCOM0)",
    "PA12": "ICSP header only: MISO of the SPI (SERCOM4)",
    "PB11": "ICSP header only: SCK of the SPI (SERCOM4)",
    "PB10": "ICSP header only: MOSI of the SPI (SERCOM4); D11..D13 are no SPI pins on the Zero",
    "PA22": "SDA of the I2C (SERCOM3), at the digital header",
    "PA23": "SCL of the I2C (SERCOM3), at the digital header",
    "PA02": "A0 is also the DAC output (DAC0)",
    "PA03": "AREF: the external reference of the ADC (VREFA), else a GPIO",
}
# boards drawn with their headers: target -> (short name, left, right, names, notes); a
# board in the Uno form: left / right are its top / bottom header
BOARDS = {"mkrwifi1010": ("MKR WiFi 1010", MKR_LEFT, MKR_RIGHT, MKR_NAME, MKR_NOTES),
          "zero": ("Zero", ZERO_TOP, ZERO_BOTTOM, ZERO_NAME, ZERO_NOTES)}
# the boards in the Uno form: target -> the pins at the right edge
UNO_FORM = {"zero": ZERO_EDGE}
# the LED (LED_BUILTIN) of a board
BOARD_LED = {"mkrwifi1010": "PA20", "zero": "PA17"}
POWER_KIND = {"5V": "vcc", "VIN": "vcc", "3V3": "vcc", "GND": "gnd", "RESET": "reset",
              "NC": "unused"}
POWER_TEXT = {"5V": "5V", "VIN": "VIN", "3V3": "3.3V", "GND": "GND", "RESET": "RESET",
              "NC": "NC"}


def io_pins(target):
    """The board's I/O pins (in the order of the drawing)."""
    b = BOARDS[target]
    out = []
    for e in b[1] + b[2] + UNO_FORM.get(target, []):
        if e and e[1] in PINS and e[1] not in out:
            out.append(e[1])
    return out

LEGEND = (("gnd", "GND"), ("vcc", "Power"), ("reset", "Reset"), ("aref", "AREF"),
          ("unused", "Unused"), ("gpio", "GPIO"), ("analog", "Analog (ADC, DAC)"),
          ("uart", "UART"), ("i2c", "I2C"), ("spi", "SPI"), ("timer", "Timer (PWM)"),
          ("int", "External interrupt"))

TIMERS = ("tcc0", "tcc1", "tcc2", "tc3", "tc4", "tc5")
TCC_CC = {"tcc0": 4, "tcc1": 2, "tcc2": 2}       # compare channels
TIMER_BITS = {"tcc0": 24, "tcc1": 24, "tcc2": 16, "tc3": 16, "tc4": 16, "tc5": 16}

# fid: (menu text, short text, colour kind, peripheral)
FUNCS = {
    "unused": ("Unused", "Unused", "unused", None),
    "gpio_in": ("GPIO input", "Input", "gpio", "gpio"),
    "gpio_out": ("GPIO output", "Output", "gpio", "gpio"),
    "extint": ("External interrupt (EIC)", "EXTINT", "int", "eic"),
    "ain": ("ADC input", "ADC", "analog", "adc"),
    "dac": ("DAC output (VOUT)", "DAC", "analog", "dac"),
    "aref": ("ADC reference input (VREFA)", "AREF", "aref", "adc"),
    "uart_rx": ("Serial1 RX", "UART RX", "uart", "uart"),
    "uart_tx": ("Serial1 TX", "UART TX", "uart", "uart"),
    "spi_mosi": ("SPI MOSI", "SPI MOSI", "spi", "spi"),
    "spi_sck": ("SPI SCK", "SPI SCK", "spi", "spi"),
    "spi_miso": ("SPI MISO", "SPI MISO", "spi", "spi"),
    "sda": ("I2C SDA", "I2C SDA", "i2c", "i2c"),
    "scl": ("I2C SCL", "I2C SCL", "i2c", "i2c"),
}
for _t in TIMERS:
    for _w in range(8 if _t == "tcc0" else 4 if _t == "tcc1" else 2):
        FUNCS[f"{_t}_wo{_w}"] = (f"{_t.upper()} output WO[{_w}] (PWM)", f"{_t.upper()} WO{_w}",
                                 "timer", _t)
FUNC_NAME = {"uart_rx": "UART_RX", "uart_tx": "UART_TX", "spi_mosi": "SPI_MOSI",
             "spi_sck": "SPI_SCK", "spi_miso": "SPI_MISO", "sda": "I2C_SDA", "scl": "I2C_SCL",
             "dac": "DAC_OUT", "aref": "AREF"}
SERCOM_PERIPHS = ("uart", "spi", "i2c")
PERIPH_FUNCS = {"uart": ("uart_rx", "uart_tx"), "spi": ("spi_mosi", "spi_sck", "spi_miso"),
                "i2c": ("sda", "scl"), "dac": ("dac",)}
SENSES = (("rise", "Rising edge", 1), ("fall", "Falling edge", 2), ("both", "Both edges", 3),
          ("high", "High level", 4), ("low", "Low level", 5))
PULLS = (("none", "None"), ("up", "Pull-up"), ("down", "Pull-down"))


def is_board(target):
    return target in BOARDS


def board_name(target, pin, default=""):
    b = BOARDS.get(target)
    return b[3].get(pin, default) if b else default


def board_notes(target):
    b = BOARDS.get(target)
    return b[4] if b else {}


def reset_pin(cfg_or_target):
    return None


def sercom(target, per):
    """(SERCOM number, {function: (pin, pad, mux)}, pad options) of the board's UART / SPI /
    I2C."""
    return SERCOMS[target][per]


def sercom_funcs(target, pin):
    """[(function, SERCOM number, pad, mux letter)] of a pin on the board."""
    return [(fid, n, pad, m) for n, fs, _ in SERCOMS[target].values()
            for fid, (p, pad, m) in fs.items() if p == pin]


def pin_funcs(target):
    """{pin: [functions besides Unused / GPIO]} of the board's header pins."""
    out = {}
    for pin in io_pins(target):
        ext, ain, fs = PINS[pin]
        lst = []
        if ext is not None:
            lst.append("extint")
        if ain is not None:
            lst.append("ain")
        out[pin] = lst + [f for f, _, _, _ in sercom_funcs(target, pin)] + [f for f, _ in fs]
    return out


def target_pins(target):
    return io_pins(target)


def pin_functions(target, pin):
    return ["unused", "gpio_in", "gpio_out"] + pin_funcs(target)[pin]


def pin_mux(target, pin, fid):
    """The PMUX letter of a function at a pin."""
    if fid == "extint":
        return "A"
    if fid == "ain":
        return "B"
    for f, _, _, m in sercom_funcs(target, pin):
        if f == fid:
            return m
    return dict(PINS[pin][2])[fid]


def port_bit(pin):
    """'PA20' -> (0, 20): PORT group and bit."""
    return "AB".index(pin[1]), int(pin[2:])


def pin_alt(target, pin):
    ext, ain, fs = PINS[pin]
    parts = [f"EXTINT{ext}" if ext is not None else "NMI"]
    if ain is not None:
        parts.append(f"AIN{ain}")
    for f, n, pad, m in sercom_funcs(target, pin):
        parts.append(f"SERCOM{n} PAD{pad} {FUNCS[f][1]} ({m})")
    for f, m in fs:
        parts.append(f"{FUNCS[f][1]} ({m})")
    return ", ".join(parts)


def func_text(cfg, fid, short=False):
    if short or FUNCS[fid][3] not in SERCOM_PERIPHS:
        return FUNCS[fid][1 if short else 0]
    n, fs, _ = sercom(cfg["target"], FUNCS[fid][3])
    return f"{FUNCS[fid][0]} (SERCOM{n} PAD{fs[fid][1]})"


def sercom_heads(target, per):
    """'D0 and D1': the board's names of the pins of its UART / SPI / I2C."""
    ns = [board_name(target, p, p) for p, _, _ in sercom(target, per)[1].values()]
    return ", ".join(ns[:-1]) + " and " + ns[-1]


def sercom_pins_text(target, per):
    """'RX D0 (PA11), TX D1 (PA10)': the pins of the board's UART / SPI / I2C."""
    _, fs, _ = sercom(target, per)
    out = []
    for f, (p, _, _) in fs.items():
        role, name = FUNCS[f][1].split()[-1], board_name(target, p, p)
        out.append(f"{role} ({p})" if name == role else f"{role} {name} ({p})")
    return ", ".join(out)


def default_name(target, pin):
    return board_name(target, pin, pin)


def pin_name(cfg, pin):
    """The pin's name in board.h: the user's, else its function, else the board's (D6)."""
    pc = cfg["pins"][pin]
    lab = pc["label"].strip()
    if lab:
        return lab
    f = pc["func"]
    if f in FUNC_NAME:
        return FUNC_NAME[f]
    if "_wo" in f:                              # the same output can be at two pins
        return f"PWM_{default_name(cfg['target'], pin)}"
    return default_name(cfg["target"], pin)


def box_text(cfg, pin):
    pc = cfg["pins"][pin]
    f = pc["func"]
    ext, ain, _ = PINS[pin]
    if f == "gpio_in":
        t = "Input" + {"up": ", pull-up", "down": ", pull-down"}.get(pc["pull"], "")
    elif f == "gpio_out":
        t = "Output" + (", high" if pc["level"] else "")
    elif f == "extint":
        t = f"EXTINT{ext}, " + dict((v, x) for v, x, _ in SENSES)[pc["sense"]].lower()
    elif f == "ain":
        t = f"ADC AIN{ain}"
    else:
        t = func_text(cfg, f, True)
    lab = pc["label"].strip()
    return f"{lab}: {t}" if lab and f != "unused" else t


# ── settings ─────────────────────────────────────────────────────────────────
CLOCKS = (("dfll", "48 MHz: DFLL48M locked to the 32.768 kHz crystal", 48_000_000),
          ("osc8m", "8 MHz: internal OSC8M", 8_000_000),
          ("osc1m", "1 MHz: internal OSC8M / 8 (the reset clock)", 1_000_000))
CLOCK_HZ = {k: hz for k, _, hz in CLOCKS}
BAUDS = (1200, 2400, 4800, 9600, 14400, 19200, 38400, 57600, 115200, 230400, 250000, 460800,
         500000, 921600, 1000000)
TCC_PRESC = (1, 2, 4, 8, 16, 64, 256, 1024)
TC_PRESC = TCC_PRESC
WDT_PERIODS = tuple((n, f"{(8 << n) * 1000 // 1024} ms" if (8 << n) < 1024 else
                     f"{(8 << n) // 1024} s") for n in range(12))
ADC_REFS = (("vdd2", "VDDANA / 2, gain 1/2 (0 .. 3.3 V)", "INTVCC1", "DIV2"),
            ("vdd148", "VDDANA / 1.48 (0 .. 2.23 V)", "INTVCC0", "1X"),
            ("int1v", "Internal 1.0 V", "INT1V", "1X"),
            ("arefa", "AREF pin (VREFA)", "AREFA", "1X"))
ADC_RES = ((12, "12 bit"), (10, "10 bit"), (8, "8 bit"))
ADC_DIVS = (4, 8, 16, 32, 64, 128, 256, 512)
ADC_MAX_HZ = 2_100_000
DAC_REFS = (("avcc", "VDDANA (3.3 V)", "AVCC"), ("int1v", "Internal 1.0 V", "INT1V"),
            ("vrefp", "AREF pin (VREFA)", "VREFP"))


def _timer_defaults(t):
    if t.startswith("tcc"):
        return {"on": False, "mode": "pwm", "presc": 1, "period": 47999, "irq": False,
                "duty": [50] * TCC_CC[t]}
    return {"on": False, "mode": "pwm", "presc": 1, "period": 47999, "irq": False,
            "duty": [0, 50]}


def default_config(target="mkrwifi1010"):
    pins = {p: {"func": "unused", "label": "", "pull": "none", "level": 0, "sense": "fall",
                "filter": False, "drive": False} for p in io_pins(target)}
    cfg = {
        "version": 1, "arch": ARCH, "target": target, "pins": pins,
        "system": {"clock": "dfll", "f_cpu": 48_000_000, "systick": True, "wdt": "off",
                   "wdt_period": 9, "main": True},
        "uart": {"on": False, "baud": 115200, "bits": 8, "parity": "none", "stop": 1,
                 "rx_irq": True, "rx_buf": 64, "stdio": True, "rx_pull": True},
        "spi": {"on": False, "mode": 0, "order": "msb", "freq": 4_000_000},
        "i2c": {"on": False, "freq": 100_000, "timeout": True},
        "adc": {"ref": "vdd2", "res": 12, "samplen": 3, "aref_mv": 3300, "temp": False},
        "dac": {"ref": "avcc"},
    }
    for t in TIMERS:
        cfg[t] = _timer_defaults(t)
    if target in BOARD_LED:                      # the LED
        pins[BOARD_LED[target]].update(func="gpio_out", label="LED")
    return cfg


def _merge(base, over):
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        elif k in base:
            base[k] = v


def load_config(path, target="mkrwifi1010"):
    cfg = default_config(target)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return cfg
    if not isinstance(data, dict) or data.get("arch") != ARCH:
        return cfg                              # the settings of an AVR project
    if data.get("target") in TARGET_DEVICE and data["target"] != target:
        cfg = default_config(data["target"])    # the other board of the chip
    for p in cfg["pins"]:
        cfg["pins"][p]["func"] = "unused"
        cfg["pins"][p]["label"] = ""
    _merge(cfg, {k: v for k, v in data.items() if k != "target"})
    for p, pc in cfg["pins"].items():           # functions this pin does not have
        if pc["func"] not in pin_functions(cfg["target"], p):
            pc["func"] = "unused"
    for t in TIMERS:
        n = len(_timer_defaults(t)["duty"])
        d = list(cfg[t]["duty"])[:n]
        cfg[t]["duty"] = d + [50] * (n - len(d))
    set_clock(cfg, cfg["system"]["clock"])
    return cfg


def retarget(cfg, target):
    """The settings for another board of the chip: the pins both boards have keep their
    function when the new board has it there; Serial1, SPI and I2C move to the new board's
    pins; the LED moves to the new board's; the rest of the settings stay."""
    new = default_config(target)
    for k, v in cfg.items():
        if k not in ("pins", "target", "arch"):
            new[k] = v
    funcs = pin_funcs(target)
    led = BOARD_LED.get(cfg["target"])
    for p, pc in cfg["pins"].items():
        f = pc["func"]
        if f == "unused" or p not in new["pins"] or FUNCS[f][3] in SERCOM_PERIPHS:
            continue
        if p == led and f == "gpio_out" and pc["label"] == "LED":
            continue
        if f in ("gpio_in", "gpio_out") or f in funcs[p]:
            new["pins"][p] = dict(pc)
    for per in SERCOM_PERIPHS:
        if used(cfg, per):
            switch(new, per, True)
    return new


def save_config(path, cfg):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=1)


def set_clock(cfg, clock):
    if clock not in CLOCK_HZ:
        clock = "dfll"
    cfg["system"]["clock"] = clock
    cfg["system"]["f_cpu"] = CLOCK_HZ[clock]


# ── who uses what ────────────────────────────────────────────────────────────
MODULES = ("gpio", "uart", "spi", "i2c", "timer", "adc", "dac")


def func_pins(cfg, fid):
    return [p for p in io_pins(cfg["target"]) if cfg["pins"][p]["func"] == fid]


def func_pin(cfg, fid):
    """The pin a function is at: its pin when assigned, else the only one that has it."""
    ps = func_pins(cfg, fid)
    if ps:
        return ps[0]
    pf = pin_funcs(cfg["target"])
    for p in io_pins(cfg["target"]):
        if fid in pf[p]:
            return p
    return None


def funcs_of(cfg, per):
    """{fid: pin} of the assigned pins of a peripheral."""
    return {cfg["pins"][p]["func"]: p for p in io_pins(cfg["target"])
            if FUNCS[cfg["pins"][p]["func"]][3] == per}


def pins_of(cfg, per):
    return [p for p in io_pins(cfg["target"]) if FUNCS[cfg["pins"][p]["func"]][3] == per]


def used(cfg, per):
    if per in ("system", "fuses"):
        return True
    if per in SERCOM_PERIPHS:
        return bool(pins_of(cfg, per))
    if per in TIMERS:
        return bool(cfg[per]["on"]) or bool(pins_of(cfg, per))
    if per == "adc":
        return bool(func_pins(cfg, "ain")) or cfg["adc"]["temp"]
    if per == "dac":
        return bool(pins_of(cfg, "dac"))
    if per == "eic":
        return bool(pins_of(cfg, "eic"))
    if per == "gpio":
        return True
    return False


def assign(cfg, pin, fid):
    """Give a pin a function. Returns the set of pins that changed."""
    pc = cfg["pins"][pin]
    if fid not in pin_functions(cfg["target"], pin):
        return set()
    changed = {pin} if pc["func"] != fid else set()
    pc["func"] = fid
    return changed


def switch(cfg, per, on):
    """Turn a peripheral on (takes its default pins when they are free) or off (frees
    them). Returns (changed pins, ['pin (function)' that were busy])."""
    changed, busy = set(), []
    if per in TIMERS:
        cfg[per]["on"] = on
        if not on:
            for p in pins_of(cfg, per):
                changed |= assign(cfg, p, "unused")
        return changed, busy
    if on:
        for fid in PERIPH_FUNCS[per]:
            p = func_pin(cfg, fid)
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


# ── numbers ──────────────────────────────────────────────────────────────────
def uart_baud(f, baud):
    """(BAUD register, real baud rate, error in %) of the arithmetic baud generator (16x
    oversampling), or None when the rate is above f / 16."""
    if baud <= 0 or 16 * baud > f:
        return None
    reg = round(65536 * (1 - 16 * baud / f))
    reg = max(0, min(65535, reg))
    real = f * (65536 - reg) / (16 * 65536)
    return reg, real, (real - baud) / baud * 100


def spi_baud(f, freq):
    """(BAUD register, real SCK): f / (2 * (BAUD + 1)), the next one not above freq."""
    reg = 0
    while reg < 255 and f / (2 * (reg + 1)) > freq:
        reg += 1
    return reg, f / (2 * (reg + 1))


I2C_RISE_NS = 125


def i2c_baud(f, freq):
    """(BAUD register, real SCL) as Arduino's Wire computes it, None when out of range."""
    reg = round(f / (2 * freq) - 5 - (f / 1_000_000 * I2C_RISE_NS) / 2000)
    if reg < 0 or reg > 255:
        return None
    real = f / (2 * (reg + 5) + f * I2C_RISE_NS / 1e9)
    return reg, real


def adc_div(f):
    for d in ADC_DIVS:
        if f / d <= ADC_MAX_HZ:
            return d
    return ADC_DIVS[-1]


def timer_max(t):
    return (1 << TIMER_BITS[t]) - 1


def timer_freq(cfg, t, f):
    """The PWM / overflow frequency of a timer."""
    c = cfg[t]
    clk = f / c["presc"]
    top = c["period"]
    if t.startswith("tcc") and c["mode"] == "pwm_dual":
        return clk / (2 * max(1, top))
    if not t.startswith("tcc") and c["mode"] == "frq":
        return clk / (2 * (top + 1))
    return clk / (top + 1)


def fit_timer(cfg, t, f, hz):
    """Prescaler and period for a frequency (the smallest prescaler that fits: the finest
    duty steps). Returns the real frequency or None."""
    c = cfg[t]
    dual = t.startswith("tcc") and c["mode"] == "pwm_dual"
    frq = not t.startswith("tcc") and c["mode"] == "frq"
    for ps in (TCC_PRESC if t.startswith("tcc") else TC_PRESC):
        clk = f / ps
        if dual:
            top = round(clk / (2 * hz))
        elif frq:
            top = round(clk / (2 * hz)) - 1
        else:
            top = round(clk / hz) - 1
        if 1 <= top <= timer_max(t):
            c["presc"], c["period"] = ps, top
            return timer_freq(cfg, t, f)
    return None


def timer_modes(t):
    if t.startswith("tcc"):
        return (("pwm", "PWM, single slope (NPWM, TOP = PER)"),
                ("pwm_dual", "PWM, dual slope (DSBOTTOM, TOP = PER)"),
                ("timer", "Timer (NFRQ, TOP = PER)"))
    return (("pwm", "PWM (MPWM: TOP = CC0, PWM at WO[1])"),
            ("frq", "Frequency (MFRQ: WO[0] toggles at CC0)"),
            ("timer", "Timer (MFRQ, TOP = CC0)"))


def timer_channel(t, fid):
    """The compare channel of an output WO[n]."""
    w = int(fid.rsplit("wo", 1)[1])
    return w % TCC_CC[t] if t.startswith("tcc") else w


def timer_duty_channels(cfg, t):
    """The channels that drive a pin: [(channel, [pins])]."""
    out = {}
    for p in pins_of(cfg, t):
        out.setdefault(timer_channel(t, cfg["pins"][p]["func"]), []).append(p)
    return sorted(out.items())


def adc_channels(cfg):
    """[(name, AIN number)] of the ADC inputs (with the temperature sensor)."""
    out = []
    for p in func_pins(cfg, "ain"):
        out.append((pin_name(cfg, p).upper(), PINS[p][1]))
    if cfg["adc"]["temp"]:
        out.append(("TEMP", 0x18))
    out.append(("BANDGAP", 0x19))
    out.append(("SCALEDCOREVCC", 0x1A))
    out.append(("SCALEDIOVCC", 0x1B))
    return out


def adc_vref_mv(cfg):
    r = cfg["adc"]["ref"]
    return {"vdd2": 3300, "vdd148": 2230, "int1v": 1000}.get(r, cfg["adc"]["aref_mv"])


# ── checks ───────────────────────────────────────────────────────────────────
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def check(cfg, f_cpu=None):
    """[(level 'error' / 'warning', text)] of the settings."""
    f = CLOCK_HZ[cfg["system"]["clock"]]
    out = []
    pins = cfg["pins"]
    names = {}
    tg = cfg["target"]
    def pn(f):                                  # 'PA22, SDA': the pin of a SERCOM function
        p = sercom(tg, FUNCS[f][3])[1][f][0]
        return f"{p}, {board_name(tg, p, p)}"
    for p in io_pins(tg):
        pc = pins[p]
        if pc["func"] == "unused":
            continue
        n = pin_name(cfg, p)
        if pc["label"].strip() and not _IDENT.match(pc["label"].strip()):
            out.append(("error", f"{p}: '{pc['label']}' is not a C name."))
        names.setdefault(n.upper(), []).append(p)
    for n, ps in names.items():
        if len(ps) > 1:
            out.append(("error", f"The name {n} is used by {', '.join(ps)}."))
    # EXTINT lines are shared by two or three pins
    ext = {}
    for p in func_pins(cfg, "extint"):
        ext.setdefault(PINS[p][0], []).append(p)
    for n, ps in sorted(ext.items()):
        if len(ps) > 1:
            out.append(("error", f"{', '.join(ps)} share EXTINT{n}: only one of them can have "
                                 "the interrupt."))
    # UART
    if used(cfg, "uart"):
        r = uart_baud(f, cfg["uart"]["baud"])
        if r is None:
            out.append(("error", f"UART: {cfg['uart']['baud']} baud is above the clock / 16."))
        elif abs(r[2]) > 2:
            out.append(("warning", f"UART: the baud rate is {r[2]:+.1f} % off."))
        if cfg["uart"]["stdio"] and "uart_tx" not in funcs_of(cfg, "uart"):
            out.append(("warning", f"UART: printf() needs TX ({pn('uart_tx')})."))
    if used(cfg, "spi"):
        fs = funcs_of(cfg, "spi")
        if "spi_sck" not in fs:
            out.append(("error", f"SPI: SCK ({pn('spi_sck')}) is needed."))
        if "spi_mosi" not in fs and "spi_miso" not in fs:
            out.append(("error", f"SPI: MOSI ({pn('spi_mosi')}) or MISO ({pn('spi_miso')}) "
                                 "is needed."))
        if cfg["spi"]["freq"] > f / 2:
            out.append(("warning", f"SPI: SCK is at most {fmt_hz(f / 2)} (the clock / 2)."))
    if used(cfg, "i2c"):
        fs = funcs_of(cfg, "i2c")
        if len(fs) != 2:
            out.append(("error", f"I2C: SDA ({pn('sda')}) and SCL ({pn('scl')}) are needed "
                                 "together."))
        if i2c_baud(f, cfg["i2c"]["freq"]) is None:
            out.append(("error", f"I2C: {fmt_hz(cfg['i2c']['freq'])} cannot be reached with "
                                 f"a {fmt_hz(f)} clock."))
    for t in TIMERS:
        if not used(cfg, t):
            continue
        c = cfg[t]
        if not 1 <= c["period"] <= timer_max(t):
            out.append(("error", f"{t.upper()}: the period is 1 .. {timer_max(t)}."))
        if c["mode"] == "timer" and pins_of(cfg, t):
            out.append(("warning", f"{t.upper()}: in timer mode the outputs "
                                   f"({', '.join(pins_of(cfg, t))}) stay low."))
        if not t.startswith("tcc"):
            fs = funcs_of(cfg, t)
            if c["mode"] == "pwm" and f"{t}_wo0" in fs:
                out.append(("error", f"{t.upper()}: in PWM mode CC0 is the period; WO[0] "
                                     f"({fs[t + '_wo0']}) has no PWM. Use WO[1] or the "
                                     "frequency mode."))
            if c["mode"] == "frq" and f"{t}_wo1" in fs:
                out.append(("warning", f"{t.upper()}: in frequency mode only WO[0] "
                                       "toggles."))
    if used(cfg, "adc"):
        if cfg["adc"]["ref"] == "arefa" and not func_pins(cfg, "aref"):
            out.append(("error", "ADC: the reference AREF needs the AREF pin set to "
                                 "'ADC reference input'."))
    if func_pins(cfg, "aref") and cfg["adc"]["ref"] != "arefa" and \
            not (used(cfg, "dac") and cfg["dac"]["ref"] == "vrefp"):
        out.append(("warning", "AREF is an input of the reference, but neither the ADC nor "
                               "the DAC uses it."))
    if used(cfg, "dac") and cfg["dac"]["ref"] == "vrefp" and not func_pins(cfg, "aref"):
        out.append(("error", "DAC: the reference AREF needs the AREF pin set to "
                             "'ADC reference input'."))
    if cfg["uart"]["stdio"] and used(cfg, "uart") and f < 8_000_000:
        out.append(("warning", "printf() at 1 MHz is slow."))
    if cfg["system"]["clock"] != "dfll" and used(cfg, "uart") and cfg["uart"]["baud"] > 115200:
        out.append(("warning", "The internal OSC8M is about +-2 % off at room temperature; "
                               "high baud rates may fail."))
    return out


# ── code ─────────────────────────────────────────────────────────────────────
def _mux_lines(cfg, items, ind="    "):
    """PINCFG / PMUX for [(pin, fid, extra PINCFG bits)] (the peripheral functions)."""
    out = []
    pmux = {}
    for pin, fid, extra in items:
        g, b = port_bit(pin)
        m = pin_mux(cfg["target"], pin, fid)
        bits = ["PORT_PINCFG_PMUXEN"] + list(extra)
        out.append(f"{ind}PORT->Group[{g}].PINCFG[{b}].reg = {' | '.join(bits)};"
                   f"   /* {pin} {board_name(cfg['target'], pin)}: "
                   f"{FUNCS[fid][1]} ({m}) */")
        pmux.setdefault((g, b >> 1), {})["O" if b & 1 else "E"] = MUX.index(m)
    for (g, k), halves in sorted(pmux.items()):
        reg = f"PORT->Group[{g}].PMUX[{k}].reg"
        if len(halves) == 2:
            out.append(f"{ind}{reg} = PORT_PMUX_PMUXE({halves['E']}) | "
                       f"PORT_PMUX_PMUXO({halves['O']});")
        else:
            (h, v), = halves.items()
            out.append(f"{ind}{reg} = ({reg} & ~PORT_PMUX_PMUX{h}_Msk) | PORT_PMUX_PMUX{h}({v});")
    return out


def _clock_lines(gclk_id, apb=None, ind="    "):
    out = []
    if apb:
        out.append(f"{ind}PM->{apb[0]}.reg |= {apb[1]};")
    out += [f"{ind}GCLK->CLKCTRL.reg = GCLK_CLKCTRL_ID_{gclk_id} | GCLK_CLKCTRL_GEN_GCLK0 | "
            "GCLK_CLKCTRL_CLKEN;",
            f"{ind}while (GCLK->STATUS.reg & GCLK_STATUS_SYNCBUSY)", f"{ind}    ;"]
    return out


INCLUDES = ('"sam.h"',)


class _Gen:
    def __init__(self, cfg, f_cpu=None):
        self.c = cfg
        self.tg = cfg["target"]
        self.f = CLOCK_HZ[cfg["system"]["clock"]]
        self.io = io_pins(self.tg)

    def _sercom(self, per, *texts):
        """The texts with SERCOM@ as the board's SERCOM of the peripheral."""
        n = sercom(self.tg, per)[0]
        return tuple(t.replace("SERCOM@", f"SERCOM{n}") for t in texts)

    def where(self, p):
        return f"{p} ({board_name(self.tg, p)})" if is_board(self.tg) else p

    def board(self):
        c = self.c
        lines = _head("board.h", f"Pins of the {device_name(c)} on the Arduino "
                                 f"{BOARDS[self.tg][0]}")
        g = "BOARD_H_"
        lines += [f"#ifndef {g}", f"#define {g}", "", "#include <stdint.h>", "",
                  f"#define BOARD_{BOARDS[self.tg][0].upper().replace(' ', '_')} 1",
                  f"#define SYSTEM_CLOCK_HZ {self.f}UL",
                  "#if defined(F_CPU) && F_CPU != SYSTEM_CLOCK_HZ",
                  f"#warning \"F_CPU of the project is not {self.f} (the code generator's "
                  "clock)\"", "#endif",
                  f"#define BOARD_FLASH_START 0x{FLASH_START.get(self.tg, 0):X}UL   "
                  "/* behind the SAM-BA bootloader */", ""]
        lines.append("/* the pins: NAME_GROUP (0 = PORTA, 1 = PORTB), NAME_PIN, NAME_MASK */")
        for p in self.io:
            pc = c["pins"][p]
            if pc["func"] == "unused":
                continue
            n = pin_name(c, p).upper()
            g_, b = port_bit(p)
            lines += [f"/* {self.where(p)}: {func_text(c, pc['func'])} */",
                      f"#define {n}_GROUP {g_}", f"#define {n}_PIN {b}",
                      f"#define {n}_MASK (1UL << {b})"]
        lines += [""] + _ub("defines", "") + ["", f"#endif /* {g} */", ""]
        return "\n".join(lines)

    # ── system ──
    def system(self, mods):
        c = self.c
        s = c["system"]
        clk = s["clock"]
        h = ["void system_init(void);"]
        if s["systick"]:
            h += ["", "/* milliseconds since system_init() (SysTick) */",
                  "extern volatile uint32_t system_ms;", "uint32_t system_millis(void);",
                  "void system_delay_ms(uint32_t ms);"]
        if s["wdt"] != "off":
            h += ["", "/* the watchdog resets the chip unless this is called in time */",
                  "void system_wdt_reset(void);"]
        h += ["", "void system_reset(void);"]
        hdr = _header("system.h", "Clocks, SysTick, watchdog", h)
        cc = _head("system.c", "Clocks, SysTick, watchdog") + \
            ["#include " + INCLUDES[0], '#include "board.h"', '#include "system.h"'] + \
            [f'#include "{m}.h"' for m in mods] + [""] + _ub("includes", "") + [""]
        if s["systick"]:
            cc += ["volatile uint32_t system_ms;", ""]
        cc += ["static void clock_init(void)", "{",
               "    /* GCLK back to its reset state: GCLK0 runs from OSC8M (the bootloader "
               "left", "       the DFLL running) */",
               "    GCLK->CTRL.reg = GCLK_CTRL_SWRST;",
               "    while ((GCLK->CTRL.reg & GCLK_CTRL_SWRST) && (GCLK->STATUS.reg & "
               "GCLK_STATUS_SYNCBUSY))", "        ;"]
        if clk == "dfll":
            cc += ["    NVMCTRL->CTRLB.bit.RWS = 1;                 /* one flash wait state "
                   "at 48 MHz */", "",
                   "    /* the 32.768 kHz crystal (XOSC32K) */",
                   "    SYSCTRL->XOSC32K.reg = SYSCTRL_XOSC32K_STARTUP(6) | "
                   "SYSCTRL_XOSC32K_XTALEN | SYSCTRL_XOSC32K_EN32K;",
                   "    SYSCTRL->XOSC32K.bit.ENABLE = 1;            /* a write of its own "
                   "(errata) */",
                   "    while (!(SYSCTRL->PCLKSR.reg & SYSCTRL_PCLKSR_XOSC32KRDY))", "        ;",
                   "", "    /* GCLK1 = XOSC32K, the reference of the DFLL */",
                   "    GCLK->GENDIV.reg = GCLK_GENDIV_ID(1);",
                   "    while (GCLK->STATUS.reg & GCLK_STATUS_SYNCBUSY)", "        ;",
                   "    GCLK->GENCTRL.reg = GCLK_GENCTRL_ID(1) | GCLK_GENCTRL_SRC_XOSC32K | "
                   "GCLK_GENCTRL_GENEN;",
                   "    while (GCLK->STATUS.reg & GCLK_STATUS_SYNCBUSY)", "        ;",
                   "    GCLK->CLKCTRL.reg = GCLK_CLKCTRL_ID_DFLL48 | GCLK_CLKCTRL_GEN_GCLK1 | "
                   "GCLK_CLKCTRL_CLKEN;",
                   "    while (GCLK->STATUS.reg & GCLK_STATUS_SYNCBUSY)", "        ;", "",
                   "    /* DFLL48M in closed loop: 1465 x 32768 Hz = 48.005 MHz */",
                   "    SYSCTRL->DFLLCTRL.reg = SYSCTRL_DFLLCTRL_ENABLE;   /* ONDEMAND off "
                   "first (errata) */",
                   "    while (!(SYSCTRL->PCLKSR.reg & SYSCTRL_PCLKSR_DFLLRDY))", "        ;",
                   "    SYSCTRL->DFLLMUL.reg = SYSCTRL_DFLLMUL_CSTEP(31) | "
                   "SYSCTRL_DFLLMUL_FSTEP(511) |",
                   "                           SYSCTRL_DFLLMUL_MUL((48000000UL + 32768UL / 2) "
                   "/ 32768UL);",
                   "    while (!(SYSCTRL->PCLKSR.reg & SYSCTRL_PCLKSR_DFLLRDY))", "        ;",
                   "    SYSCTRL->DFLLCTRL.reg |= SYSCTRL_DFLLCTRL_MODE | "
                   "SYSCTRL_DFLLCTRL_WAITLOCK | SYSCTRL_DFLLCTRL_QLDIS;",
                   "    while (!(SYSCTRL->PCLKSR.reg & SYSCTRL_PCLKSR_DFLLRDY))", "        ;",
                   "    SYSCTRL->DFLLCTRL.reg |= SYSCTRL_DFLLCTRL_ENABLE;",
                   "    while (!(SYSCTRL->PCLKSR.reg & SYSCTRL_PCLKSR_DFLLLCKC) ||",
                   "           !(SYSCTRL->PCLKSR.reg & SYSCTRL_PCLKSR_DFLLLCKF))", "        ;",
                   "    while (!(SYSCTRL->PCLKSR.reg & SYSCTRL_PCLKSR_DFLLRDY))", "        ;",
                   "", "    /* GCLK0 (CPU and the peripherals) = DFLL48M */",
                   "    GCLK->GENDIV.reg = GCLK_GENDIV_ID(0);",
                   "    while (GCLK->STATUS.reg & GCLK_STATUS_SYNCBUSY)", "        ;",
                   "    GCLK->GENCTRL.reg = GCLK_GENCTRL_ID(0) | GCLK_GENCTRL_SRC_DFLL48M | "
                   "GCLK_GENCTRL_IDC | GCLK_GENCTRL_GENEN;",
                   "    while (GCLK->STATUS.reg & GCLK_STATUS_SYNCBUSY)", "        ;"]
        else:
            presc = 0 if clk == "osc8m" else 3
            cc += [f"    /* OSC8M / {1 << presc} = {fmt_hz(CLOCK_HZ[clk])} */",
                   "    NVMCTRL->CTRLB.bit.RWS = 0;",
                   f"    SYSCTRL->OSC8M.bit.PRESC = {presc};",
                   "    SYSCTRL->OSC8M.bit.ONDEMAND = 0;",
                   "    GCLK->GENDIV.reg = GCLK_GENDIV_ID(0);",
                   "    while (GCLK->STATUS.reg & GCLK_STATUS_SYNCBUSY)", "        ;",
                   "    GCLK->GENCTRL.reg = GCLK_GENCTRL_ID(0) | GCLK_GENCTRL_SRC_OSC8M | "
                   "GCLK_GENCTRL_GENEN;",
                   "    while (GCLK->STATUS.reg & GCLK_STATUS_SYNCBUSY)", "        ;"]
        cc += ["", "    /* CPU and bus clocks undivided */",
               "    PM->CPUSEL.reg = PM_CPUSEL_CPUDIV_DIV1;",
               "    PM->APBASEL.reg = PM_APBASEL_APBADIV_DIV1;",
               "    PM->APBBSEL.reg = PM_APBBSEL_APBBDIV_DIV1;",
               "    PM->APBCSEL.reg = PM_APBCSEL_APBCDIV_DIV1;",
               f"    SystemCoreClock = {self.f}UL;", "}", ""]
        if s["wdt"] != "off":
            per = s["wdt_period"]
            cc += ["static void wdt_init(void)", "{",
                   "    /* GCLK2 = OSCULP32K / 32 = 1.024 kHz for the watchdog */",
                   "    GCLK->GENDIV.reg = GCLK_GENDIV_ID(2) | GCLK_GENDIV_DIV(4);",
                   "    while (GCLK->STATUS.reg & GCLK_STATUS_SYNCBUSY)", "        ;",
                   "    GCLK->GENCTRL.reg = GCLK_GENCTRL_ID(2) | GCLK_GENCTRL_SRC_OSCULP32K | "
                   "GCLK_GENCTRL_DIVSEL | GCLK_GENCTRL_GENEN;",
                   "    while (GCLK->STATUS.reg & GCLK_STATUS_SYNCBUSY)", "        ;",
                   "    GCLK->CLKCTRL.reg = GCLK_CLKCTRL_ID_WDT | GCLK_CLKCTRL_GEN_GCLK2 | "
                   "GCLK_CLKCTRL_CLKEN;",
                   "    while (GCLK->STATUS.reg & GCLK_STATUS_SYNCBUSY)", "        ;",
                   f"    WDT->CONFIG.reg = WDT_CONFIG_PER({per});    /* {8 << per} cycles: "
                   f"{dict(WDT_PERIODS)[per]} */",
                   "    while (WDT->STATUS.bit.SYNCBUSY)", "        ;",
                   "    WDT->CTRL.reg = WDT_CTRL_ENABLE;",
                   "    while (WDT->STATUS.bit.SYNCBUSY)", "        ;", "}", "",
                   "void system_wdt_reset(void)", "{",
                   "    if (!WDT->STATUS.bit.SYNCBUSY)",
                   "        WDT->CLEAR.reg = WDT_CLEAR_CLEAR_KEY;", "}", ""]
        if s["systick"]:
            cc += ["void SysTick_Handler(void)", "{", "    system_ms++;"] + \
                _ub("systick") + ["}", "",
                                  "uint32_t system_millis(void)", "{", "    return system_ms;",
                                  "}", "",
                                  "void system_delay_ms(uint32_t ms)", "{",
                                  "    uint32_t start = system_ms;",
                                  "    while ((uint32_t)(system_ms - start) < ms)", "        ;",
                                  "}", ""]
        cc += ["void system_reset(void)", "{", "    NVIC_SystemReset();", "}", "",
               "void system_init(void)", "{", "    clock_init();"]
        if s["wdt"] != "off":
            cc.append("    wdt_init();")
        if s["systick"]:
            cc.append("    SysTick_Config(SYSTEM_CLOCK_HZ / 1000);    /* 1 ms */")
        cc += [f"    {m}_init();" for m in mods]
        cc += _ub("system_init") + ["}", ""]
        return hdr, "\n".join(cc)

    # ── gpio and EIC ──
    def gpio(self):
        c = self.c
        ins = func_pins(c, "gpio_in")
        outs = func_pins(c, "gpio_out")
        exts = func_pins(c, "extint")
        h = ["void gpio_init(void);", ""]
        for p in outs + ins:
            n = pin_name(c, p)
            N = n.upper()
            grp = f"PORT->Group[{N}_GROUP]"
            h.append(f"/* {self.where(p)} */")
            if p in outs:
                h += [f"static inline void {n}_high(void) {{ {grp}.OUTSET.reg = {N}_MASK; }}",
                      f"static inline void {n}_low(void) {{ {grp}.OUTCLR.reg = {N}_MASK; }}",
                      f"static inline void {n}_toggle(void) {{ {grp}.OUTTGL.reg = {N}_MASK; }}"]
            h.append(f"static inline uint8_t {n}_read(void) {{ return ({grp}.IN.reg & {N}_MASK) "
                     "!= 0; }")
            h.append("")
        for p in exts:
            n = pin_name(c, p)
            h += [f"/* {self.where(p)}: EXTINT{PINS[p][0]} */",
                  f"static inline uint8_t {n}_read(void) {{ return (PORT->Group[{n.upper()}"
                  f"_GROUP].IN.reg & {n.upper()}_MASK) != 0; }}", ""]
        if exts:
            h += ["/* the interrupts of the EIC pins on (1) or off (0) */",
                  "void gpio_extint_enable(uint8_t extint, uint8_t on);", ""]
        hdr = _header("gpio.h", "GPIO pins and external interrupts (EIC)", h,
                      includes=("<stdint.h>", '"sam.h"', '"board.h"'))
        cc = _head("gpio.c", "GPIO pins and external interrupts (EIC)") + \
            ["#include " + INCLUDES[0], '#include "gpio.h"', ""] + _ub("includes", "") + [""]
        if exts:
            cc += ["void EIC_Handler(void)", "{",
                   "    uint32_t flags = EIC->INTFLAG.reg & EIC->INTENSET.reg;",
                   "    EIC->INTFLAG.reg = flags;"]
            for p in exts:
                n = pin_name(c, p)
                e = PINS[p][0]
                cc += [f"    if (flags & (1UL << {e})) {{     /* {n}, {self.where(p)} */"] + \
                    _ub(f"extint_{n}", "        ") + ["    }"]
            cc += ["}", "", "void gpio_extint_enable(uint8_t extint, uint8_t on)", "{",
                   "    if (on)", "        EIC->INTENSET.reg = 1UL << extint;", "    else",
                   "        EIC->INTENCLR.reg = 1UL << extint;", "}", ""]
        cc += ["void gpio_init(void)", "{"]
        for g in (0, 1):
            o = [p for p in outs if port_bit(p)[0] == g]
            hi = [p for p in o if c["pins"][p]["level"]]
            if hi:
                cc.append(f"    PORT->Group[{g}].OUTSET.reg = " + " | ".join(
                    f"{pin_name(c, p).upper()}_MASK" for p in hi) + ";")
            if o:
                cc.append(f"    PORT->Group[{g}].DIRSET.reg = " + " | ".join(
                    f"{pin_name(c, p).upper()}_MASK" for p in o) + ";")
        for p in outs:                          # INEN: NAME_read() sees the pin
            g, b = port_bit(p)
            drv = c["pins"][p]["drive"]
            cc.append(f"    PORT->Group[{g}].PINCFG[{b}].reg = PORT_PINCFG_INEN" +
                      (" | PORT_PINCFG_DRVSTR" if drv else "") +
                      f";   /* {self.where(p)}{', strong drive' if drv else ''} */")
        for p in ins:
            g, b = port_bit(p)
            pull = c["pins"][p]["pull"]
            n = pin_name(c, p).upper()
            bits = "PORT_PINCFG_INEN" + (" | PORT_PINCFG_PULLEN" if pull != "none" else "")
            if pull != "none":
                cc.append(f"    PORT->Group[{g}].{'OUTSET' if pull == 'up' else 'OUTCLR'}.reg"
                          f" = {n}_MASK;   /* pull-{pull} */")
            cc.append(f"    PORT->Group[{g}].PINCFG[{b}].reg = {bits};   /* {self.where(p)} */")
        if exts:
            cc += ["", "    /* external interrupts (EIC, pin function A) */"]
            cc += _clock_lines("EIC")
            for p in exts:
                pull = c["pins"][p]["pull"]
                if pull != "none":
                    g, _ = port_bit(p)
                    cc.append(f"    PORT->Group[{g}].{'OUTSET' if pull == 'up' else 'OUTCLR'}"
                              f".reg = {pin_name(c, p).upper()}_MASK;   /* pull-{pull} */")
            cc += _mux_lines(c, [(p, "extint", ["PORT_PINCFG_INEN"] +
                                  (["PORT_PINCFG_PULLEN"] if c["pins"][p]["pull"] != "none"
                                   else [])) for p in exts])
            conf = {0: 0, 1: 0}
            mask = 0
            for p in exts:
                e = PINS[p][0]
                sense = dict((v, n) for v, _, n in SENSES)[c["pins"][p]["sense"]]
                nib = sense | (8 if c["pins"][p]["filter"] else 0)
                conf[e // 8] |= nib << (4 * (e % 8))
                mask |= 1 << e
            for k in (0, 1):
                if conf[k]:
                    desc = ", ".join(
                        f"EXTINT{PINS[p][0]} {c['pins'][p]['sense']}" +
                        (" filtered" if c["pins"][p]["filter"] else "")
                        for p in exts if PINS[p][0] // 8 == k)
                    cc.append(f"    EIC->CONFIG[{k}].reg = 0x{conf[k]:08X}UL;   /* {desc} */")
            cc += [f"    EIC->INTFLAG.reg = 0x{mask:04X}UL;",
                   f"    EIC->INTENSET.reg = 0x{mask:04X}UL;",
                   "    NVIC_EnableIRQ(EIC_IRQn);",
                   "    EIC->CTRL.reg = EIC_CTRL_ENABLE;",
                   "    while (EIC->STATUS.bit.SYNCBUSY)", "        ;"]
        cc += _ub("gpio_init") + ["}", ""]
        return hdr, "\n".join(cc)

    # ── UART (the board's Serial1) ──
    def uart(self):
        c = self.c
        u = c["uart"]
        fs = funcs_of(c, "uart")
        rx, tx = "uart_rx" in fs, "uart_tx" in fs
        reg, real, err = uart_baud(self.f, u["baud"]) or (0, 0, 0)
        stdio = u["stdio"] and tx
        irq = u["rx_irq"] and rx
        h = ["void uart_init(void);"]
        if tx:
            h += ["void uart_putc(char c);", "void uart_puts(const char *s);",
                  "void uart_write(const uint8_t *data, uint16_t len);"]
        if rx:
            h += ["/* the next byte (waits for it) */", "uint8_t uart_getc(void);",
                  "/* the number of bytes that wait */", "uint16_t uart_available(void);",
                  "/* the next byte or -1 when none waits */", "int16_t uart_read(void);"]
        hdr = _header("uart.h", f"UART on SERCOM@ (Serial1: "
                                f"{sercom_pins_text(self.tg, 'uart')}), {u['baud']} baud", h)
        cc = _head("uart.c", "UART on SERCOM@ (Serial1)") + \
            ["#include " + INCLUDES[0]] + (["#include <stdio.h>", "#include <sys/stat.h>"]
                                           if stdio else []) + \
            ['#include "uart.h"', ""] + _ub("includes", "") + [""]
        if irq:
            n = u["rx_buf"]
            cc += [f"#define UART_RX_SIZE {n}", "static volatile uint8_t rx_buf[UART_RX_SIZE];",
                   "static volatile uint16_t rx_head, rx_tail;", "",
                   "void SERCOM@_Handler(void)", "{",
                   "    if (SERCOM@->USART.INTFLAG.reg & SERCOM_USART_INTFLAG_RXC) {",
                   "        uint8_t b = (uint8_t)SERCOM@->USART.DATA.reg;",
                   "        uint16_t next = (uint16_t)((rx_head + 1) % UART_RX_SIZE);",
                   "        if (next != rx_tail) {", "            rx_buf[rx_head] = b;",
                   "            rx_head = next;", "        }"] + \
                _ub("uart_rx", "        ") + ["    }",
                                               "    if (SERCOM@->USART.INTFLAG.reg & "
                                               "SERCOM_USART_INTFLAG_ERROR) {",
                                               "        SERCOM@->USART.INTFLAG.reg = "
                                               "SERCOM_USART_INTFLAG_ERROR;",
                                               "        SERCOM@->USART.STATUS.reg = "
                                               "SERCOM@->USART.STATUS.reg;   /* clear the "
                                               "error flags */",
                                               "    }", "}", ""]
        ctrla = ["SERCOM_USART_CTRLA_MODE_USART_INT_CLK", "SERCOM_USART_CTRLA_DORD",
                 "SERCOM_USART_CTRLA_RXPO({})".format(sercom(self.tg, "uart")[2][0]),
                 "SERCOM_USART_CTRLA_TXPO({})".format(sercom(self.tg, "uart")[2][1])]
        if u["parity"] != "none":
            ctrla.append("SERCOM_USART_CTRLA_FORM(1)")
        ctrlb = [f"SERCOM_USART_CTRLB_CHSIZE({0 if u['bits'] == 8 else u['bits']})"]
        if rx:
            ctrlb.append("SERCOM_USART_CTRLB_RXEN")
        if tx:
            ctrlb.append("SERCOM_USART_CTRLB_TXEN")
        if u["parity"] == "odd":
            ctrlb.append("SERCOM_USART_CTRLB_PMODE")
        if u["stop"] == 2:
            ctrlb.append("SERCOM_USART_CTRLB_SBMODE")
        items = []
        if tx:
            items.append((fs["uart_tx"], "uart_tx", []))
        if rx:
            items.append((fs["uart_rx"], "uart_rx", ["PORT_PINCFG_PULLEN"] if u["rx_pull"]
                          else []))
        cc += ["void uart_init(void)", "{"] + \
            _clock_lines("SERCOM@_CORE", ("APBCMASK", "PM_APBCMASK_SERCOM@"))
        if rx and u["rx_pull"]:
            g, _ = port_bit(fs["uart_rx"])
            cc.append(f"    PORT->Group[{g}].OUTSET.reg = 1UL << {port_bit(fs['uart_rx'])[1]};"
                      "   /* RX: pull-up while nothing drives it */")
        cc += _mux_lines(c, items)
        cc += ["    SERCOM@->USART.CTRLA.reg = SERCOM_USART_CTRLA_SWRST;",
               "    while (SERCOM@->USART.SYNCBUSY.bit.SWRST)", "        ;",
               "    SERCOM@->USART.CTRLA.reg = " + " |\n                               ".join(
                   ctrla) + ";",
               f"    SERCOM@->USART.BAUD.reg = {reg};   /* 65536 * (1 - 16 * {u['baud']} / "
               f"{self.f}): {real:.0f} baud, {err:+.2f} % */",
               "    SERCOM@->USART.CTRLB.reg = " + " | ".join(ctrlb) + ";",
               "    while (SERCOM@->USART.SYNCBUSY.bit.CTRLB)", "        ;"]
        if irq:
            cc += ["    SERCOM@->USART.INTENSET.reg = SERCOM_USART_INTENSET_RXC | "
                   "SERCOM_USART_INTENSET_ERROR;",
                   "    NVIC_EnableIRQ(SERCOM@_IRQn);"]
        cc += ["    SERCOM@->USART.CTRLA.reg |= SERCOM_USART_CTRLA_ENABLE;",
               "    while (SERCOM@->USART.SYNCBUSY.bit.ENABLE)", "        ;"]
        if stdio:
            cc += ["    setvbuf(stdout, NULL, _IONBF, 0);     /* printf() sends at once */"]
        cc += _ub("uart_init") + ["}", ""]
        if tx:
            cc += ["void uart_putc(char c)", "{",
                   "    while (!(SERCOM@->USART.INTFLAG.reg & SERCOM_USART_INTFLAG_DRE))",
                   "        ;", "    SERCOM@->USART.DATA.reg = (uint8_t)c;", "}", "",
                   "void uart_puts(const char *s)", "{", "    while (*s)",
                   "        uart_putc(*s++);", "}", "",
                   "void uart_write(const uint8_t *data, uint16_t len)", "{",
                   "    while (len--)", "        uart_putc((char)*data++);", "}", ""]
        if rx and irq:
            cc += ["uint16_t uart_available(void)", "{",
                   "    return (uint16_t)((rx_head + UART_RX_SIZE - rx_tail) % UART_RX_SIZE);",
                   "}", "", "int16_t uart_read(void)", "{", "    if (rx_head == rx_tail)",
                   "        return -1;", "    uint8_t b = rx_buf[rx_tail];",
                   "    rx_tail = (uint16_t)((rx_tail + 1) % UART_RX_SIZE);", "    return b;",
                   "}", "", "uint8_t uart_getc(void)", "{", "    int16_t b;",
                   "    while ((b = uart_read()) < 0)", "        ;", "    return (uint8_t)b;",
                   "}", ""]
        elif rx:
            cc += ["uint16_t uart_available(void)", "{",
                   "    return (SERCOM@->USART.INTFLAG.reg & SERCOM_USART_INTFLAG_RXC) ? 1 : 0;",
                   "}", "", "int16_t uart_read(void)", "{",
                   "    if (!(SERCOM@->USART.INTFLAG.reg & SERCOM_USART_INTFLAG_RXC))",
                   "        return -1;", "    return (uint8_t)SERCOM@->USART.DATA.reg;", "}", "",
                   "uint8_t uart_getc(void)", "{",
                   "    while (!(SERCOM@->USART.INTFLAG.reg & SERCOM_USART_INTFLAG_RXC))",
                   "        ;", "    return (uint8_t)SERCOM@->USART.DATA.reg;", "}", ""]
        if stdio:
            cc += ["/* newlib: printf() / puts() write through _write(), scanf() reads through "
                   "_read() */",
                   "int _write(int fd, const char *buf, int len)", "{", "    (void)fd;",
                   "    for (int i = 0; i < len; i++) {", "        if (buf[i] == '\\n')",
                   "            uart_putc('\\r');", "        uart_putc(buf[i]);", "    }",
                   "    return len;", "}", ""]
            if rx:
                cc += ["int _read(int fd, char *buf, int len)", "{", "    (void)fd;",
                       "    if (len <= 0)", "        return 0;",
                       "    buf[0] = (char)uart_getc();", "    return 1;", "}", ""]
            else:
                cc += ["int _read(int fd, char *buf, int len)", "{", "    (void)fd;",
                       "    (void)buf;", "    (void)len;", "    return 0;", "}", ""]
            cc += ["/* the rest of what newlib needs (weak: a syscalls.c of your own wins) */",
                   "__attribute__((weak)) int _close(int fd) { (void)fd; return -1; }",
                   "__attribute__((weak)) int _fstat(int fd, struct stat *st)",
                   "{", "    (void)fd;", "    st->st_mode = S_IFCHR;", "    return 0;", "}",
                   "__attribute__((weak)) int _isatty(int fd) { (void)fd; return 1; }",
                   "__attribute__((weak)) int _getpid(void) { return 1; }",
                   "__attribute__((weak)) int _kill(int pid, int sig)",
                   "{", "    (void)pid;", "    (void)sig;", "    return -1;", "}",
                   "__attribute__((weak)) void _exit(int status)",
                   "{", "    (void)status;", "    for (;;)", "        ;", "}",
                   "__attribute__((weak)) int _lseek(int fd, int off, int dir)",
                   "{", "    (void)fd;", "    (void)off;", "    (void)dir;", "    return 0;",
                   "}",
                   "__attribute__((weak)) void *_sbrk(int incr)", "{",
                   "    extern char _end;               /* behind .bss and the stack "
                   "(linker script) */",
                   "    static char *heap = &_end;",
                   "    char *prev = heap;",
                   "    char *limit = (char *)(HMCRAMC0_ADDR + HMCRAMC0_SIZE);",
                   "    char *sp;",
                   "    __asm volatile (\"mov %0, sp\" : \"=r\" (sp));",
                   "    if (sp > heap && sp < limit)    /* a stack above the heap */",
                   "        limit = sp;",
                   "    if (heap + incr > limit)",
                   "        return (void *)-1;",
                   "    heap += incr;", "    return prev;", "}", ""]
        cc += _ub("functions", "") + [""]
        return self._sercom("uart", hdr, "\n".join(cc))

    # ── SPI (the board's SPI) ──
    def spi(self):
        c = self.c
        s = c["spi"]
        fs = funcs_of(c, "spi")
        reg, real = spi_baud(self.f, s["freq"])
        h = ["void spi_init(void);", "/* sends a byte and returns the one received */",
             "uint8_t spi_transfer(uint8_t b);",
             "/* len bytes: tx (NULL: 0xFF) out, rx (NULL: dropped) in */",
             "void spi_transfer_buf(const uint8_t *tx, uint8_t *rx, uint16_t len);"]
        hdr = _header("spi.h", f"SPI master on SERCOM@ ({sercom_pins_text(self.tg, 'spi')}), "
                               f"mode {s['mode']}", h)
        dopo, dipo = sercom(self.tg, "spi")[2]
        ctrla = ["SERCOM_SPI_CTRLA_MODE_SPI_MASTER", f"SERCOM_SPI_CTRLA_DOPO({dopo})",
                 f"SERCOM_SPI_CTRLA_DIPO({dipo})"]
        if s["mode"] in (2, 3):
            ctrla.append("SERCOM_SPI_CTRLA_CPOL")
        if s["mode"] in (1, 3):
            ctrla.append("SERCOM_SPI_CTRLA_CPHA")
        if s["order"] == "lsb":
            ctrla.append("SERCOM_SPI_CTRLA_DORD")
        items = [(fs[f], f, ["PORT_PINCFG_INEN"] if f == "spi_miso" else [])
                 for f in ("spi_mosi", "spi_sck", "spi_miso") if f in fs]
        cc = _head("spi.c", "SPI master on SERCOM@",
                   ("Chip selects: GPIO outputs with a name (gpio.h), low while selected.",)) + \
            ["#include " + INCLUDES[0], '#include "spi.h"', ""] + _ub("includes", "") + [""]
        cc += ["void spi_init(void)", "{"] + \
            _clock_lines("SERCOM@_CORE", ("APBCMASK", "PM_APBCMASK_SERCOM@")) + \
            _mux_lines(c, items) + \
            ["    SERCOM@->SPI.CTRLA.reg = SERCOM_SPI_CTRLA_SWRST;",
             "    while (SERCOM@->SPI.SYNCBUSY.bit.SWRST)", "        ;",
             "    SERCOM@->SPI.CTRLA.reg = " + " | ".join(ctrla) + ";",
             "    SERCOM@->SPI.CTRLB.reg = SERCOM_SPI_CTRLB_CHSIZE(0) | SERCOM_SPI_CTRLB_RXEN;",
             "    while (SERCOM@->SPI.SYNCBUSY.bit.CTRLB)", "        ;",
             f"    SERCOM@->SPI.BAUD.reg = {reg};   /* {self.f} / (2 * ({reg} + 1)) = "
             f"{fmt_hz(real)} */",
             "    SERCOM@->SPI.CTRLA.reg |= SERCOM_SPI_CTRLA_ENABLE;",
             "    while (SERCOM@->SPI.SYNCBUSY.bit.ENABLE)", "        ;"] + \
            _ub("spi_init") + ["}", "",
                               "uint8_t spi_transfer(uint8_t b)", "{",
                               "    while (!(SERCOM@->SPI.INTFLAG.reg & "
                               "SERCOM_SPI_INTFLAG_DRE))", "        ;",
                               "    SERCOM@->SPI.DATA.reg = b;",
                               "    while (!(SERCOM@->SPI.INTFLAG.reg & "
                               "SERCOM_SPI_INTFLAG_RXC))", "        ;",
                               "    return (uint8_t)SERCOM@->SPI.DATA.reg;", "}", "",
                               "void spi_transfer_buf(const uint8_t *tx, uint8_t *rx, "
                               "uint16_t len)", "{",
                               "    for (uint16_t i = 0; i < len; i++) {",
                               "        uint8_t b = spi_transfer(tx ? tx[i] : 0xFF);",
                               "        if (rx)", "            rx[i] = b;", "    }", "}", ""] + \
            _ub("functions", "") + [""]
        return self._sercom("spi", hdr, "\n".join(cc))

    # ── I2C (the board's I2C) ──
    def i2c(self):
        c = self.c
        s = c["i2c"]
        fs = funcs_of(c, "i2c")
        reg, real = i2c_baud(self.f, s["freq"]) or (0, 0)
        h = ["void i2c_init(void);",
             "/* address: 7 bit; the functions return 0, or -1 on a NACK / bus error"
             + (" / time-out" if s["timeout"] else "") + " */",
             "int i2c_write(uint8_t address, const uint8_t *data, uint16_t len, uint8_t stop);",
             "int i2c_read(uint8_t address, uint8_t *data, uint16_t len);",
             "/* writes wlen bytes (a register number), then reads rlen bytes (repeated "
             "start) */",
             "int i2c_write_read(uint8_t address, const uint8_t *wdata, uint16_t wlen, "
             "uint8_t *rdata, uint16_t rlen);",
             "void i2c_stop(void);"]
        hdr = _header("i2c.h", f"I2C master on SERCOM@ ({sercom_pins_text(self.tg, 'i2c')}), "
                               f"{fmt_hz(s['freq'])}", h)
        cc = _head("i2c.c", "I2C master on SERCOM@") + \
            ["#include " + INCLUDES[0], '#include "i2c.h"', ""] + _ub("includes", "") + [""]
        if s["timeout"]:
            cc += ["#define I2C_TIMEOUT 100000UL           /* loops (about 10 ms at 48 MHz) "
                   "*/", ""]
        wait = ["static int i2c_wait(uint8_t flags)", "{"]
        if s["timeout"]:
            wait += ["    uint32_t n = I2C_TIMEOUT;",
                     "    while (!(SERCOM@->I2CM.INTFLAG.reg & flags))",
                     "        if (--n == 0)", "            return -1;"]
        else:
            wait += ["    while (!(SERCOM@->I2CM.INTFLAG.reg & flags))", "        ;"]
        wait += ["    return 0;", "}", ""]
        cc += wait
        cc += ["static void i2c_cmd(uint32_t ctrlb)", "{",
               "    SERCOM@->I2CM.CTRLB.reg = ctrlb;",
               "    while (SERCOM@->I2CM.SYNCBUSY.bit.SYSOP)", "        ;", "}", "",
               "void i2c_stop(void)", "{",
               "    i2c_cmd(SERCOM_I2CM_CTRLB_ACKACT | SERCOM_I2CM_CTRLB_CMD(3));", "}", "",
               "static int i2c_bad(void)", "{",
               "    return (SERCOM@->I2CM.STATUS.reg & (SERCOM_I2CM_STATUS_RXNACK | "
               "SERCOM_I2CM_STATUS_ARBLOST |",
               "                                        SERCOM_I2CM_STATUS_BUSERR)) != 0;",
               "}", ""]
        items = [(fs[f], f, []) for f in ("sda", "scl") if f in fs]
        cc += ["void i2c_init(void)", "{"] + \
            _clock_lines("SERCOM@_CORE", ("APBCMASK", "PM_APBCMASK_SERCOM@")) + \
            _mux_lines(c, items) + \
            ["    SERCOM@->I2CM.CTRLA.reg = SERCOM_I2CM_CTRLA_SWRST;",
             "    while (SERCOM@->I2CM.SYNCBUSY.bit.SWRST)", "        ;",
             "    SERCOM@->I2CM.CTRLA.reg = SERCOM_I2CM_CTRLA_MODE_I2C_MASTER;",
             f"    SERCOM@->I2CM.BAUD.reg = SERCOM_I2CM_BAUD_BAUD({reg});   /* SCL "
             f"{fmt_hz(real)} with {I2C_RISE_NS} ns rise time */",
             "    SERCOM@->I2CM.CTRLA.reg |= SERCOM_I2CM_CTRLA_ENABLE;",
             "    while (SERCOM@->I2CM.SYNCBUSY.bit.ENABLE)", "        ;",
             "    SERCOM@->I2CM.STATUS.reg = SERCOM_I2CM_STATUS_BUSSTATE(1);   /* bus idle */",
             "    while (SERCOM@->I2CM.SYNCBUSY.bit.SYSOP)", "        ;"] + \
            _ub("i2c_init") + ["}", ""]
        cc += ["int i2c_write(uint8_t address, const uint8_t *data, uint16_t len, uint8_t stop)",
               "{", "    SERCOM@->I2CM.ADDR.reg = SERCOM_I2CM_ADDR_ADDR((uint32_t)address << 1);",
               "    if (i2c_wait(SERCOM_I2CM_INTFLAG_MB) || i2c_bad()) {",
               "        i2c_stop();", "        return -1;", "    }",
               "    for (uint16_t i = 0; i < len; i++) {",
               "        SERCOM@->I2CM.DATA.reg = data[i];",
               "        if (i2c_wait(SERCOM_I2CM_INTFLAG_MB) || i2c_bad()) {",
               "            i2c_stop();", "            return -1;", "        }", "    }",
               "    if (stop)", "        i2c_stop();", "    return 0;", "}", "",
               "int i2c_read(uint8_t address, uint8_t *data, uint16_t len)", "{",
               "    if (len == 0)", "        return 0;",
               "    SERCOM@->I2CM.ADDR.reg = SERCOM_I2CM_ADDR_ADDR(((uint32_t)address << 1) | "
               "1);",
               "    if (i2c_wait(SERCOM_I2CM_INTFLAG_SB | SERCOM_I2CM_INTFLAG_MB) ||",
               "            (SERCOM@->I2CM.INTFLAG.reg & SERCOM_I2CM_INTFLAG_MB)) {",
               "        i2c_stop();                 /* no answer */", "        return -1;",
               "    }",
               "    data[0] = (uint8_t)SERCOM@->I2CM.DATA.reg;",
               "    for (uint16_t i = 1; i < len; i++) {",
               "        i2c_cmd(SERCOM_I2CM_CTRLB_CMD(2));      /* ACK, the next byte */",
               "        if (i2c_wait(SERCOM_I2CM_INTFLAG_SB)) {", "            i2c_stop();",
               "            return -1;", "        }",
               "        data[i] = (uint8_t)SERCOM@->I2CM.DATA.reg;", "    }",
               "    i2c_stop();                     /* NACK the last byte, stop */",
               "    return 0;", "}", "",
               "int i2c_write_read(uint8_t address, const uint8_t *wdata, uint16_t wlen, "
               "uint8_t *rdata, uint16_t rlen)",
               "{", "    if (i2c_write(address, wdata, wlen, 0))", "        return -1;",
               "    return i2c_read(address, rdata, rlen);", "}", ""] + \
            _ub("functions", "") + [""]
        return self._sercom("i2c", hdr, "\n".join(cc))

    # ── timers ──
    def _apb_gclk(self, t):
        gid = {"tcc0": "TCC0_TCC1", "tcc1": "TCC0_TCC1", "tcc2": "TCC2_TC3", "tc3": "TCC2_TC3",
               "tc4": "TC4_TC5", "tc5": "TC4_TC5"}[t]
        return gid, ("APBCMASK", f"PM_APBCMASK_{t.upper()}")

    def timer(self):
        c = self.c
        ts = [t for t in TIMERS if used(c, t)]
        h = ["void timer_init(void);", ""]
        cc = _head("timer.c", "TCC and TC timers (PWM)") + \
            ["#include " + INCLUDES[0], '#include "timer.h"', ""] + _ub("includes", "") + [""]
        init = ["void timer_init(void)", "{"]
        for t in ts:
            T = t.upper()
            tc = c[t]
            hz = timer_freq(c, t, self.f)
            chans = timer_duty_channels(c, t)
            h += [f"/* {T}: {dict(timer_modes(t))[tc['mode']]}, {self.f} / {tc['presc']}, "
                  f"period {tc['period']}: {fmt_hz(hz)} */",
                  f"#define {T}_PERIOD {tc['period']}UL"]
            for ch, ps in chans:
                h.append(f"/* {T} channel {ch}: " + ", ".join(self.where(p) for p in ps) + " */")
            h += [f"void {t}_init(void);", f"void {t}_start(void);", f"void {t}_stop(void);"]
            if t.startswith("tcc"):
                h += ["/* the compare value of a channel (0 .. PER: the duty cycle), taken at "
                      "the next period */",
                      f"void {t}_set_duty(uint8_t channel, uint32_t value);",
                      f"void {t}_set_period(uint32_t period);", ""]
            else:
                h += ["/* PWM: CC1 (0 .. CC0, the duty cycle); CC0 is the period */",
                      f"void {t}_set_duty(uint16_t value);",
                      f"void {t}_set_period(uint16_t period);", ""]
            init.append(f"    {t}_init();")
            items = [(p, c["pins"][p]["func"], []) for p in pins_of(c, t)]
            gid, apb = self._apb_gclk(t)
            presc = f"PRESCALER_DIV{tc['presc']}"
            if t.startswith("tcc"):
                wave = {"pwm": "NPWM", "pwm_dual": "DSBOTTOM", "timer": "NFRQ"}[tc["mode"]]
                if tc["irq"]:
                    cc += [f"void {T}_Handler(void)", "{",
                           f"    if ({T}->INTFLAG.reg & TCC_INTFLAG_OVF) {{",
                           f"        {T}->INTFLAG.reg = TCC_INTFLAG_OVF;"] + \
                        _ub(f"{t}_overflow", "        ") + ["    }", "}", ""]
                cc += [f"void {t}_init(void)", "{"] + _clock_lines(gid, apb) + \
                    _mux_lines(c, items) + \
                    [f"    {T}->CTRLA.reg = TCC_CTRLA_SWRST;",
                     f"    while ({T}->SYNCBUSY.bit.SWRST)", "        ;",
                     f"    {T}->CTRLA.reg = TCC_CTRLA_{presc} | TCC_CTRLA_PRESCSYNC_PRESC;",
                     f"    {T}->WAVE.reg = TCC_WAVE_WAVEGEN_{wave};",
                     f"    while ({T}->SYNCBUSY.bit.WAVE)", "        ;",
                     f"    {T}->PER.reg = {T}_PERIOD;",
                     f"    while ({T}->SYNCBUSY.bit.PER)", "        ;"]
                for ch in range(TCC_CC[t]):
                    if tc["mode"] == "timer" or ch not in dict(chans):
                        continue
                    v = round(tc["period"] * tc["duty"][ch] / 100)
                    cc += [f"    {T}->CC[{ch}].reg = {v}UL;   /* {tc['duty'][ch]} % */",
                           f"    while ({T}->SYNCBUSY.reg & TCC_SYNCBUSY_CC{ch})", "        ;"]
                if tc["irq"]:
                    cc += [f"    {T}->INTENSET.reg = TCC_INTENSET_OVF;",
                           f"    NVIC_EnableIRQ({T}_IRQn);"]
                cc += _ub(f"{t}_init") + [f"    {t}_start();", "}", "",
                                          f"void {t}_start(void)", "{",
                                          f"    {T}->CTRLA.reg |= TCC_CTRLA_ENABLE;",
                                          f"    while ({T}->SYNCBUSY.bit.ENABLE)", "        ;",
                                          "}", "",
                                          f"void {t}_stop(void)", "{",
                                          f"    {T}->CTRLA.reg &= ~TCC_CTRLA_ENABLE;",
                                          f"    while ({T}->SYNCBUSY.bit.ENABLE)", "        ;",
                                          "}", "",
                                          f"void {t}_set_duty(uint8_t channel, uint32_t value)",
                                          "{",
                                          f"    if (channel >= {TCC_CC[t]})", "        return;",
                                          f"    while ({T}->SYNCBUSY.reg & (TCC_SYNCBUSY_CCB0 "
                                          "<< channel))", "        ;",
                                          f"    {T}->CCB[channel].reg = value;", "}", "",
                                          f"void {t}_set_period(uint32_t period)", "{",
                                          f"    while ({T}->SYNCBUSY.bit.PERB)", "        ;",
                                          f"    {T}->PERB.reg = period;", "}", ""]
            else:
                wave = {"pwm": "MPWM", "frq": "MFRQ", "timer": "MFRQ"}[tc["mode"]]
                r = f"{T}->COUNT16"
                if tc["irq"]:
                    cc += [f"void {T}_Handler(void)", "{",
                           f"    if ({r}.INTFLAG.reg & TC_INTFLAG_MC0) {{   /* each period */",
                           f"        {r}.INTFLAG.reg = TC_INTFLAG_MC0;"] + \
                        _ub(f"{t}_period", "        ") + ["    }", "}", ""]
                duty = round((tc["period"] + 1) * tc["duty"][1] / 100)
                cc += [f"void {t}_init(void)", "{"] + _clock_lines(gid, apb) + \
                    _mux_lines(c, items) + \
                    [f"    {r}.CTRLA.reg = TC_CTRLA_SWRST;",
                     f"    while ({r}.CTRLA.bit.SWRST)", "        ;",
                     f"    {r}.CTRLA.reg = TC_CTRLA_MODE_COUNT16 | TC_CTRLA_WAVEGEN_{wave} |",
                     f"                    TC_CTRLA_{presc} | TC_CTRLA_PRESCSYNC_PRESC;",
                     f"    while ({r}.STATUS.bit.SYNCBUSY)", "        ;",
                     f"    {r}.CC[0].reg = {T}_PERIOD;",
                     f"    while ({r}.STATUS.bit.SYNCBUSY)", "        ;"]
                if tc["mode"] == "pwm":
                    cc += [f"    {r}.CC[1].reg = {duty};   /* {tc['duty'][1]} % */",
                           f"    while ({r}.STATUS.bit.SYNCBUSY)", "        ;"]
                if tc["irq"]:
                    cc += [f"    {r}.INTENSET.reg = TC_INTENSET_MC0;",
                           f"    NVIC_EnableIRQ({T}_IRQn);"]
                cc += _ub(f"{t}_init") + [f"    {t}_start();", "}", "",
                                          f"void {t}_start(void)", "{",
                                          f"    {r}.CTRLA.reg |= TC_CTRLA_ENABLE;",
                                          f"    while ({r}.STATUS.bit.SYNCBUSY)", "        ;",
                                          "}", "",
                                          f"void {t}_stop(void)", "{",
                                          f"    {r}.CTRLA.reg &= ~TC_CTRLA_ENABLE;",
                                          f"    while ({r}.STATUS.bit.SYNCBUSY)", "        ;",
                                          "}", "",
                                          f"void {t}_set_duty(uint16_t value)", "{",
                                          f"    {r}.CC[1].reg = value;",
                                          f"    while ({r}.STATUS.bit.SYNCBUSY)", "        ;",
                                          "}", "",
                                          f"void {t}_set_period(uint16_t period)", "{",
                                          f"    {r}.CC[0].reg = period;",
                                          f"    while ({r}.STATUS.bit.SYNCBUSY)", "        ;",
                                          "}", ""]
        init += _ub("timer_init") + ["}", ""]
        cc += init + _ub("functions", "") + [""]
        hdr = _header("timer.h", "TCC and TC timers (PWM)", h)
        return hdr, "\n".join(cc)

    # ── ADC ──
    def adc(self):
        c = self.c
        a = c["adc"]
        ref = {k: (r, g) for k, _, r, g in ADC_REFS}[a["ref"]]
        div = adc_div(self.f)
        chans = adc_channels(c)
        pins = func_pins(c, "ain")
        h = ["/* the ADC inputs (adc_read(ADC_CH_x)) */"]
        h += [f"#define ADC_CH_{n} 0x{ch:02X}" for n, ch in chans]
        h += ["", f"#define ADC_BITS {a['res']}", f"#define ADC_VREF_MV {adc_vref_mv(c)}",
              "", "void adc_init(void);", "/* one conversion of a channel (waits for it) */",
              "uint16_t adc_read(uint8_t channel);",
              "/* the result in millivolts */", "uint32_t adc_read_mv(uint8_t channel);"]
        hdr = _header("adc.h", f"ADC, {a['res']} bit, reference "
                               f"{dict((k, t) for k, t, _, _ in ADC_REFS)[a['ref']]}", h)
        res = {12: "12BIT", 10: "10BIT", 8: "8BIT"}[a["res"]]
        items = [(p, "ain", []) for p in pins] + [(p, "aref", []) for p in func_pins(c, "aref")
                                                  if a["ref"] == "arefa"]
        cc = _head("adc.c", "ADC") + ["#include " + INCLUDES[0], '#include "adc.h"', ""] + \
            _ub("includes", "") + [""]
        cc += ["static void adc_sync(void)", "{", "    while (ADC->STATUS.bit.SYNCBUSY)",
               "        ;", "}", "",
               "void adc_init(void)", "{"] + _clock_lines("ADC", ("APBCMASK", "PM_APBCMASK_ADC")) + \
            _mux_lines(c, items) + \
            ["    /* the factory calibration */",
             "    uint32_t bias = (*((uint32_t *)ADC_FUSES_BIASCAL_ADDR) & "
             "ADC_FUSES_BIASCAL_Msk) >> ADC_FUSES_BIASCAL_Pos;",
             "    uint32_t lin = (*((uint32_t *)ADC_FUSES_LINEARITY_0_ADDR) & "
             "ADC_FUSES_LINEARITY_0_Msk) >> ADC_FUSES_LINEARITY_0_Pos;",
             "    lin |= ((*((uint32_t *)ADC_FUSES_LINEARITY_1_ADDR) & "
             "ADC_FUSES_LINEARITY_1_Msk) >> ADC_FUSES_LINEARITY_1_Pos) << 5;",
             "    ADC->CALIB.reg = ADC_CALIB_BIAS_CAL(bias) | ADC_CALIB_LINEARITY_CAL(lin);",
             "",
             f"    ADC->CTRLB.reg = ADC_CTRLB_PRESCALER_DIV{div} | ADC_CTRLB_RESSEL_{res};   "
             f"/* {fmt_hz(self.f / div)} */",
             "    adc_sync();",
             f"    ADC->SAMPCTRL.reg = ADC_SAMPCTRL_SAMPLEN({a['samplen']});",
             f"    ADC->INPUTCTRL.reg = ADC_INPUTCTRL_MUXNEG_GND | ADC_INPUTCTRL_GAIN_{ref[1]} |"
             f" ADC_INPUTCTRL_MUXPOS({chans[0][1] if pins else 0x19});",
             "    adc_sync();",
             f"    ADC->REFCTRL.reg = ADC_REFCTRL_REFSEL_{ref[0]};"]
        if a["temp"]:
            cc.append("    SYSCTRL->VREF.reg |= SYSCTRL_VREF_TSEN;     /* temperature sensor */")
        cc += ["    SYSCTRL->VREF.reg |= SYSCTRL_VREF_BGOUTEN;      /* the bandgap as input */",
               "    ADC->CTRLA.reg = ADC_CTRLA_ENABLE;", "    adc_sync();",
               "    (void)adc_read(ADC->INPUTCTRL.bit.MUXPOS);   /* the first result after the "
               "reference is set is not valid */"] + _ub("adc_init") + ["}", "",
               "uint16_t adc_read(uint8_t channel)", "{",
               "    ADC->INPUTCTRL.bit.MUXPOS = channel;", "    adc_sync();",
               "    ADC->INTFLAG.reg = ADC_INTFLAG_RESRDY;",
               "    ADC->SWTRIG.reg = ADC_SWTRIG_START;", "    adc_sync();",
               "    while (!(ADC->INTFLAG.reg & ADC_INTFLAG_RESRDY))", "        ;",
               "    return (uint16_t)ADC->RESULT.reg;", "}", "",
               "uint32_t adc_read_mv(uint8_t channel)", "{",
               "    return (uint32_t)adc_read(channel) * ADC_VREF_MV / ((1UL << ADC_BITS) - 1);",
               "}", ""] + _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── DAC ──
    def dac(self):
        c = self.c
        d = c["dac"]
        ref = {k: r for k, _, r in DAC_REFS}[d["ref"]]
        p = func_pins(c, "dac")[0]
        h = ["void dac_init(void);", "/* the output: 0 .. 1023 of the reference */",
             "void dac_write(uint16_t value);"]
        hdr = _header("dac.h", f"DAC (10 bit) at {self.where(p)}", h)
        items = [(p, "dac", [])] + [(q, "aref", []) for q in func_pins(c, "aref")
                                    if d["ref"] == "vrefp" and c["adc"]["ref"] != "arefa"]
        cc = _head("dac.c", "DAC") + ["#include " + INCLUDES[0], '#include "dac.h"', ""] + \
            _ub("includes", "") + [""]
        cc += ["void dac_init(void)", "{"] + _clock_lines("DAC", ("APBCMASK", "PM_APBCMASK_DAC")) + \
            _mux_lines(c, items) + \
            [f"    DAC->CTRLB.reg = DAC_CTRLB_EOEN | DAC_CTRLB_REFSEL_{ref};",
             "    while (DAC->STATUS.bit.SYNCBUSY)", "        ;",
             "    DAC->CTRLA.reg = DAC_CTRLA_ENABLE;",
             "    while (DAC->STATUS.bit.SYNCBUSY)", "        ;"] + _ub("dac_init") + \
            ["}", "", "void dac_write(uint16_t value)", "{",
             "    DAC->DATA.reg = value & 0x3FF;",
             "    while (DAC->STATUS.bit.SYNCBUSY)", "        ;", "}", ""] + \
            _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    def main(self, mods):
        m = _head("main.c", f"{device_name(self.c)} (Arduino {BOARDS[self.tg][0]})")
        m += ["#include " + INCLUDES[0], '#include "board.h"', '#include "system.h"'] + \
            [f'#include "{x}.h"' for x in mods] + [""] + _ub("includes", "") + ["",
              "int main(void)", "{", "    system_init();"] + _ub("main_init") + [
              "", "    while (1) {"] + _ub("main_loop", "        ") + ["    }", "}", ""]
        return "\n".join(m)


def modules(cfg, lang="c"):
    out = ["gpio"]
    for m in ("uart", "spi", "i2c"):
        if used(cfg, m):
            out.append(m)
    if any(used(cfg, t) for t in TIMERS):
        out.append("timer")
    for m in ("adc", "dac"):
        if used(cfg, m):
            out.append(m)
    return out


def generate(cfg, f_cpu=None, lang="c"):
    """{file name: text (LF)} of the code for the settings (C only)."""
    g = _Gen(cfg, f_cpu)
    mods = modules(cfg)
    files = {"board.h": g.board()}
    files["system.h"], files["system.c"] = g.system(mods)
    for m in mods:
        files[f"{m}.h"], files[f"{m}.c"] = getattr(g, m)()
    if cfg["system"]["main"]:
        files["main.c"] = g.main(mods)
    return files
