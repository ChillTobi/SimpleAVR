"""Code generator for the ATSAMD21G18A (ARM Cortex-M0+) on the Arduino MKR WiFi 1010 and
the Arduino Zero.

The header pins of the board (D0.., A0.., AREF; the Zero's ICSP and LED pins) get a
function: unused, GPIO, an external interrupt (EIC), the board's serial port Serial1, its
SPI and I2C pins (each on the SERCOM the board wires them to), a PWM output of TCC0 / TCC1
/ TCC2 / TC3 / TC4 / TC5, an ADC input, the DAC output (A0) or the ADC reference (AREF). The peripherals get their settings; generate()
turns that into C files for the CMSIS headers of the SAM D21 device pack ("sam.h"; the
register names of Atmel's packs 1.x and Arduino, or of Microchip's packs 3.x):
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
import sys

# shared with the AVR code generator (the window uses them through this module too)
from simpleavr_codegen import (GEN_MARK, CONFIG_EXT, _ub, _head, _header,  # noqa: F401
                               fmt_hz, merge_user_code, is_generated, plan, write_files,
                               config_path)
from simpleavr_codegen import KIND_COLORS as _KC
import simpleavr_codegen_nrf24 as nrf
import simpleavr_codegen_ssd1306 as ssd

KIND_COLORS = dict(_KC, event="#ffab91", audio="#b39ddb")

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
# more functions of the pins (ATSAMD21G18A, from the device pack's ATDF): the analog
# comparator's inputs (B) and outputs (H), the GCLK outputs GCLK_IO[n] (H), the I2S (G) and
# the crystal oscillator XOSC (XIN / XOUT, no PMUX)
_MORE = {
    "PA04": [("ac_ain0", "B")], "PA05": [("ac_ain1", "B")], "PA06": [("ac_ain2", "B")],
    "PA07": [("ac_ain3", "B"), ("i2s_sd0", "G")],
    "PA12": [("ac_cmp0", "H")], "PA18": [("ac_cmp0", "H")], "PA19": [("ac_cmp1", "H"),
                                                                     ("i2s_sd0", "G")],
    "PB22": [("gclk_io0", "H")], "PA14": [("gclk_io0", "H"), ("xin", "X")],
    "PA27": [("gclk_io0", "H")], "PB23": [("gclk_io1", "H")],
    "PA15": [("gclk_io1", "H"), ("xout", "X")], "PA16": [("gclk_io2", "H")],
    "PA17": [("gclk_io3", "H")], "PA10": [("gclk_io4", "H"), ("i2s_sck", "G")],
    "PA20": [("gclk_io4", "H"), ("i2s_sck", "G")], "PB10": [("gclk_io4", "H")],
    "PA11": [("gclk_io5", "H"), ("i2s_fs", "G")], "PA21": [("gclk_io5", "H"), ("i2s_fs", "G")],
    "PB11": [("gclk_io5", "H")], "PA22": [("gclk_io6", "H")], "PA23": [("gclk_io7", "H")],
    "PA09": [("i2s_mck", "G")], "PA08": [("i2s_sd1", "G")],
}
for _p, _fs in _MORE.items():
    PINS[_p][2].extend(_fs)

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

# every SERCOM pad of the chip (ATSAMD21G18A, from the device pack's ATDF): pin ->
# [(SERCOM number, pad, mux letter)]
SERCOM_PADS = {
    "PA00": [(1, 0, "D")], "PA01": [(1, 1, "D")],
    "PA04": [(0, 0, "D")], "PA05": [(0, 1, "D")], "PA06": [(0, 2, "D")], "PA07": [(0, 3, "D")],
    "PA08": [(0, 0, "C"), (2, 0, "D")], "PA09": [(0, 1, "C"), (2, 1, "D")],
    "PA10": [(0, 2, "C"), (2, 2, "D")], "PA11": [(0, 3, "C"), (2, 3, "D")],
    "PA12": [(2, 0, "C"), (4, 0, "D")], "PA13": [(2, 1, "C"), (4, 1, "D")],
    "PA14": [(2, 2, "C"), (4, 2, "D")], "PA15": [(2, 3, "C"), (4, 3, "D")],
    "PA16": [(1, 0, "C"), (3, 0, "D")], "PA17": [(1, 1, "C"), (3, 1, "D")],
    "PA18": [(1, 2, "C"), (3, 2, "D")], "PA19": [(1, 3, "C"), (3, 3, "D")],
    "PA20": [(5, 2, "C"), (3, 2, "D")], "PA21": [(5, 3, "C"), (3, 3, "D")],
    "PA22": [(3, 0, "C"), (5, 0, "D")], "PA23": [(3, 1, "C"), (5, 1, "D")],
    "PA24": [(3, 2, "C"), (5, 2, "D")], "PA25": [(3, 3, "C"), (5, 3, "D")],
    "PA30": [(1, 2, "D")], "PA31": [(1, 3, "D")],
    "PB02": [(5, 0, "D")], "PB03": [(5, 1, "D")],
    "PB08": [(4, 0, "D")], "PB09": [(4, 1, "D")], "PB10": [(4, 2, "D")], "PB11": [(4, 3, "D")],
    "PB22": [(5, 2, "D")], "PB23": [(5, 3, "D")],
}
# the pins with the I2C pad drivers (SDA / SCL only there)
I2C_PINS = {"PA08", "PA09", "PA12", "PA13", "PA16", "PA17", "PA22", "PA23"}
# the pads a function can be at: UART TX at pad 0 or 2 (TXPO), SPI data out at 0, 2 or 3
# and SCK at 1 or 3 (DOPO), I2C SDA at pad 0 and SCL at pad 1
ROLE_PADS = {"uart_tx": (0, 2), "uart_rx": (0, 1, 2, 3), "uart_rts": (2,), "uart_cts": (3,),
             "spi_mosi": (0, 1, 2, 3), "spi_sck": (1, 3), "spi_miso": (0, 1, 2, 3),
             "spi_ss": (1, 2), "sda": (0,), "scl": (1,)}
DOPO = {(0, 1): 0, (2, 3): 1, (3, 1): 2, (0, 3): 3}       # (data out pad, SCK pad): DOPO
DOPO_SS = {0: 2, 1: 1, 2: 2, 3: 1}                         # DOPO: the SS pad
# what else the boards use a SERCOM for
SERCOM_TAKEN = {"mkrwifi1010": {2: "the NINA-W102 WiFi module's SPI (PA12..PA15)"},
                "zero": {5: "the EDBG's serial port (the programming USB port, PB22 / PB23)"}}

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
# the USB product IDs of the boards' sketches (Arduino's vendor ID 0x2341)
BOARD_USB_PID = {"mkrwifi1010": 0x8054, "zero": 0x804D}
USB_BUFS = (64, 128, 256, 512)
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
          ("unused", "Unused"), ("gpio", "GPIO"), ("analog", "Analog (ADC, DAC, AC)"),
          ("uart", "UART"), ("i2c", "I2C"), ("spi", "SPI"), ("timer", "Timer (PWM)"),
          ("int", "External interrupt"), ("event", "Event input"), ("clock", "Clock"),
          ("audio", "I2S"))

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
    "uart_rx": ("UART RX", "UART RX", "uart", "uart"),
    "uart_tx": ("UART TX", "UART TX", "uart", "uart"),
    "spi_mosi": ("SPI MOSI", "SPI MOSI", "spi", "spi"),
    "spi_sck": ("SPI SCK", "SPI SCK", "spi", "spi"),
    "spi_miso": ("SPI MISO", "SPI MISO", "spi", "spi"),
    "sda": ("I2C SDA", "I2C SDA", "i2c", "i2c"),
    "scl": ("I2C SCL", "I2C SCL", "i2c", "i2c"),
    "uart_rts": ("UART RTS (flow control)", "UART RTS", "uart", "uart"),
    "uart_cts": ("UART CTS (flow control)", "UART CTS", "uart", "uart"),
    "spi_ss": ("SPI SS (slave select)", "SPI SS", "spi", "spi"),
    "uart_de": ("UART RS-485 DE (driver enable, a GPIO)", "RS485 DE", "uart", "rs485"),
    "evin": ("Event input (EIC to the event system, no interrupt)", "EVENT IN", "event", "eic"),
    "ac_cmp0": ("AC comparator 0 output (CMP0)", "AC CMP0", "analog", "ac"),
    "ac_cmp1": ("AC comparator 1 output (CMP1)", "AC CMP1", "analog", "ac"),
    "xin": ("Crystal XIN (XOSC)", "XIN", "clock", "xosc"),
    "xout": ("Crystal XOUT (XOSC)", "XOUT", "clock", "xosc"),
    "i2s_sck": ("I2S SCK (bit clock)", "I2S SCK", "audio", "i2s"),
    "i2s_fs": ("I2S FS (word select)", "I2S FS", "audio", "i2s"),
    "i2s_mck": ("I2S MCK (master clock)", "I2S MCK", "audio", "i2s"),
    "i2s_sd0": ("I2S SD0 (serializer 0 data)", "I2S SD0", "audio", "i2s"),
    "i2s_sd1": ("I2S SD1 (serializer 1 data)", "I2S SD1", "audio", "i2s"),
}
for _n in range(4):
    FUNCS[f"ac_ain{_n}"] = (f"AC comparator input AIN{_n}", f"AC AIN{_n}", "analog", "ac")
for _n in range(8):
    FUNCS[f"gclk_io{_n}"] = (f"Clock output GCLK_IO[{_n}]", f"GCLK_IO{_n}", "clock", "gclk")
for _t in TIMERS:
    for _w in range(8 if _t == "tcc0" else 4 if _t == "tcc1" else 2):
        FUNCS[f"{_t}_wo{_w}"] = (f"{_t.upper()} output WO[{_w}] (PWM)", f"{_t.upper()} WO{_w}",
                                 "timer", _t)
FUNC_NAME = {"uart_rx": "UART_RX", "uart_tx": "UART_TX", "spi_mosi": "SPI_MOSI",
             "spi_sck": "SPI_SCK", "spi_miso": "SPI_MISO", "sda": "I2C_SDA", "scl": "I2C_SCL",
             "dac": "DAC_OUT", "aref": "AREF", "uart_rts": "UART_RTS", "uart_cts": "UART_CTS",
             "spi_ss": "SPI_SS", "uart_de": "RS485_DE", "ac_cmp0": "AC_CMP0",
             "ac_cmp1": "AC_CMP1", "xin": "XIN", "xout": "XOUT", "i2s_sck": "I2S_SCK",
             "i2s_fs": "I2S_FS", "i2s_mck": "I2S_MCK", "i2s_sd0": "I2S_SD0",
             "i2s_sd1": "I2S_SD1"}
FUNC_NAME.update({f"ac_ain{n}": f"AC_AIN{n}" for n in range(4)})
SERCOM_PERIPHS = ("uart", "spi", "i2c")
PERIPH_FUNCS = {"uart": ("uart_rx", "uart_tx"), "spi": ("spi_mosi", "spi_sck", "spi_miso"),
                "i2c": ("sda", "scl"), "dac": ("dac",)}
SPI_SLAVE_FUNCS = ("spi_mosi", "spi_sck", "spi_miso", "spi_ss")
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
    """[(function, SERCOM number, pad, mux letter)] of a pin: every UART / SPI / I2C role
    one of its SERCOM pads can have."""
    out = []
    for fid, pads in ROLE_PADS.items():
        if fid in ("sda", "scl") and pin not in I2C_PINS:
            continue
        for n, pad, m in SERCOM_PADS.get(pin, ()):
            if pad in pads:
                out.append((fid, n, pad, m))
    return out


def _role_order(fid):
    return list(ROLE_PADS).index(fid)


def pin_funcs(target):
    """{pin: [functions besides Unused / GPIO]} of the board's header pins."""
    out = {}
    for pin in io_pins(target):
        ext, ain, fs = PINS[pin]
        lst = []
        if ext is not None:
            lst += ["extint", "evin"]
        if ain is not None:
            lst.append("ain")
        out[pin] = lst + list(dict.fromkeys(f for f, _, _, _ in sercom_funcs(target, pin))) + \
            [f for f, _ in fs] + ["uart_de"]
    return out


def target_pins(target):
    return io_pins(target)


def pin_functions(target, pin):
    return ["unused", "gpio_in", "gpio_out"] + pin_funcs(target)[pin]


def pin_mux(target, pin, fid, n=None):
    """The PMUX letter of a function at a pin (a SERCOM function: on SERCOM n, else the
    first SERCOM that has it there)."""
    if fid in ("extint", "evin"):
        return "A"
    if fid == "ain":
        return "B"
    if fid == "uart_de":
        return None
    for f, sn, _, m in sercom_funcs(target, pin):
        if f == fid and n in (None, sn):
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
    for n, pad, m in SERCOM_PADS.get(pin, ()):
        parts.append(f"SERCOM{n} PAD{pad} ({m})")
    for f, m in fs:
        parts.append(f"{FUNCS[f][1]} ({m})")
    return ", ".join(parts)


def func_text(cfg, fid, short=False, pin=None):
    """The menu text of a function; a SERCOM function at a pin with its SERCOM pads
    ('UART TX (SERCOM0 PAD2 / SERCOM2 PAD2)'), or with the SERCOM the settings use."""
    if short or FUNCS[fid][3] not in SERCOM_PERIPHS:
        return FUNCS[fid][1 if short else 0]
    if pin is None:
        return FUNCS[fid][0]
    sp = sercom_plan(cfg).get(FUNCS[fid][3])
    if sp and sp[1].get(fid, (None,))[0] == pin:
        return f"{FUNCS[fid][0]} (SERCOM{sp[0]} PAD{sp[1][fid][1]})"
    pads = [f"SERCOM{n} PAD{pad}" for f, n, pad, _ in sercom_funcs(cfg["target"], pin)
            if f == fid]
    return f"{FUNCS[fid][0]} ({' / '.join(pads)})"


def sercom_heads(target, per):
    """'D0 and D1': the board's names of the default pins of its UART / SPI / I2C."""
    ns = [board_name(target, p, p) for p, _, _ in sercom(target, per)[1].values()]
    return ", ".join(ns[:-1]) + " and " + ns[-1]


def _pins_text(target, fs):
    out = []
    for f, p in sorted(fs.items(), key=lambda x: _role_order(x[0])):
        role, name = FUNCS[f][1].split()[-1], board_name(target, p, p)
        out.append(f"{role} ({p})" if name == role else f"{role} {name} ({p})")
    return ", ".join(out)


def sercom_pins_text(target, per):
    """'RX D0 (PA11), TX D1 (PA10)': the default pins of the board's UART / SPI / I2C."""
    return _pins_text(target, {f: p for f, (p, _, _) in sercom(target, per)[1].items()})


def pins_text(cfg, per):
    """The pins the settings give a UART / SPI / I2C, as sercom_pins_text()."""
    return _pins_text(cfg["target"], funcs_of(cfg, per))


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
          ("osc1m", "1 MHz: internal OSC8M / 8 (the reset clock)", 1_000_000),
          ("xosc", "External crystal / clock at XIN (XOSC, PA14 / PA15)", None))
CLOCK_HZ = {k: hz for k, _, hz in CLOCKS}
XOSC_MAX = 32_000_000                           # crystal 0.4 .. 32 MHz, external clock <= 32
# the generic clock generators: 0 the CPU, 1..5 what the code generator uses them for,
# 6 and 7 free (clock outputs of your own)
GENS = {0: "the CPU clock", 1: "32.768 kHz (XOSC32K, the DFLL's reference)",
        2: "1.024 kHz (OSCULP32K / 32, the watchdog's clock)", 3: "96 MHz (FDPLL96M)",
        4: "1.024 kHz (XOSC32K / 32, the RTC's clock)", 5: "the I2S clock"}
GEN_SRCS = (("osc8m", "OSC8M (8 MHz)", "OSC8M"), ("dfll", "DFLL48M (48 MHz)", "DFLL48M"),
            ("dpll", "FDPLL96M (96 MHz)", "FDPLL"), ("xosc", "XOSC (the crystal at XIN)", "XOSC"),
            ("xosc32k", "XOSC32K (32.768 kHz crystal)", "XOSC32K"),
            ("osc32k", "OSC32K (internal 32.768 kHz)", "OSC32K"),
            ("osculp32k", "OSCULP32K (internal 32.768 kHz, ultra low power)", "OSCULP32K"))
DPLL_HZ = 96_000_000
SLEEPS = (("idle0", "Idle 0: the CPU stops"), ("idle1", "Idle 1: CPU and AHB clocks stop"),
          ("idle2", "Idle 2: CPU, AHB and APB clocks stop"),
          ("standby", "Standby: all clocks stop but those that run in standby"))
BODS = (("keep", "As the fuses set it"), ("off", "Off"), ("reset", "Reset"),
        ("irq", "Interrupt (SYSCTRL_Handler)"))

# the DMA triggers (TRIGSRC, the device pack's DMAC_ID_*; TC5 MC0 is 31 (the pack says 21,
# TCC2's OVF), I2S from the data sheet's trigger table)
DMA_TRIGS = {"SW": 0x00}
for _n in range(6):
    DMA_TRIGS[f"SERCOM{_n}_RX"] = 1 + 2 * _n
    DMA_TRIGS[f"SERCOM{_n}_TX"] = 2 + 2 * _n
DMA_TRIGS.update({"TCC0_OVF": 13, "TCC0_MC0": 14, "TCC0_MC1": 15, "TCC0_MC2": 16,
                  "TCC0_MC3": 17, "TCC1_OVF": 18, "TCC1_MC0": 19, "TCC1_MC1": 20,
                  "TCC2_OVF": 21, "TCC2_MC0": 22, "TCC2_MC1": 23, "TC3_OVF": 24, "TC3_MC0": 25,
                  "TC3_MC1": 26, "TC4_OVF": 27, "TC4_MC0": 28, "TC4_MC1": 29, "TC5_OVF": 30,
                  "TC5_MC0": 31, "TC5_MC1": 32, "ADC_RESRDY": 39, "DAC_EMPTY": 40,
                  "I2S_RX_0": 41, "I2S_RX_1": 42, "I2S_TX_0": 43, "I2S_TX_1": 44})
DMA_CHANNELS = 12
DMA_ACTS = (("beat", "One beat per trigger"), ("block", "One block per trigger"),
            ("transaction", "The whole transfer per trigger"))
DMA_EVACTS = (("none", "Off"), ("trig", "Start a transfer (TRIG)"),
              ("ctrig", "Conditional transfer (CTRIG)"), ("cblock", "Conditional block (CBLOCK)"),
              ("suspend", "Suspend (SUSPEND)"), ("resume", "Resume (RESUME)"),
              ("sskip", "Skip the next block suspend (SSKIP)"))
# the event generators and users (EVSYS: EVENT_ID_GEN_* / EVENT_ID_USER_* of the pack)
EV_GENS = {f"RTC_CMP_{n}": 1 + n for n in range(2)}
EV_GENS["RTC_OVF"] = 3
EV_GENS.update({f"RTC_PER_{n}": 4 + n for n in range(8)})
EV_GENS.update({f"EIC_EXTINT_{n}": 12 + n for n in range(16)})
EV_GENS.update({f"DMAC_CH_{n}": 30 + n for n in range(4)})
EV_GENS.update({"TCC0_OVF": 34, "TCC0_TRG": 35, "TCC0_CNT": 36, "TCC0_MC_0": 37,
                "TCC0_MC_1": 38, "TCC0_MC_2": 39, "TCC0_MC_3": 40, "TCC1_OVF": 41,
                "TCC1_TRG": 42, "TCC1_CNT": 43, "TCC1_MC_0": 44, "TCC1_MC_1": 45,
                "TCC2_OVF": 46, "TCC2_TRG": 47, "TCC2_CNT": 48, "TCC2_MC_0": 49,
                "TCC2_MC_1": 50, "TC3_OVF": 51, "TC3_MC_0": 52, "TC3_MC_1": 53, "TC4_OVF": 54,
                "TC4_MC_0": 55, "TC4_MC_1": 56, "TC5_OVF": 57, "TC5_MC_0": 58, "TC5_MC_1": 59,
                "ADC_RESRDY": 66, "ADC_WINMON": 67, "AC_COMP_0": 68, "AC_COMP_1": 69,
                "AC_WIN_0": 70, "DAC_EMPTY": 71})
EV_USERS = {f"DMAC_CH_{n}": n for n in range(4)}
EV_USERS.update({"TCC0_EV_0": 4, "TCC0_EV_1": 5, "TCC0_MC_0": 6, "TCC0_MC_1": 7,
                 "TCC0_MC_2": 8, "TCC0_MC_3": 9, "TCC1_EV_0": 10, "TCC1_EV_1": 11,
                 "TCC1_MC_0": 12, "TCC1_MC_1": 13, "TCC2_EV_0": 14, "TCC2_EV_1": 15,
                 "TCC2_MC_0": 16, "TCC2_MC_1": 17, "TC3_EVU": 18, "TC4_EVU": 19, "TC5_EVU": 20,
                 "ADC_START": 23, "ADC_SYNC": 24, "AC_SOC_0": 25, "AC_SOC_1": 26,
                 "DAC_START": 27})
EV_CHANNELS = 12
EV_PATHS = (("async", "Asynchronous", "ASYNCHRONOUS"),
            ("resync", "Resynchronized (GCLK)", "RESYNCHRONIZED"),
            ("sync", "Synchronous (GCLK)", "SYNCHRONOUS"))
EV_EDGES = (("rise", "Rising edge", "RISING_EDGE"), ("fall", "Falling edge", "FALLING_EDGE"),
            ("both", "Both edges", "BOTH_EDGES"))
TC_EVACTS = (("off", "Off"), ("retrigger", "Restart the count (RETRIGGER)"),
             ("count", "Count events (COUNT)"), ("start", "Start (START)"),
             ("ppw", "Capture period and pulse width (PPW)"),
             ("pwp", "Capture pulse width and period (PWP)"))
TCC_EVACT0 = (("off", "Off"), ("retrigger", "Restart the count (RETRIGGER)"),
              ("countev", "Count events (COUNTEV)"), ("start", "Start (START)"),
              ("inc", "Count up (INC)"), ("count", "Count while the event is high (COUNT)"),
              ("fault", "Non-recoverable fault (FAULT)"))
TCC_EVACT1 = (("off", "Off"), ("retrigger", "Restart the count (RETRIGGER)"),
              ("dir", "Direction (DIR)"), ("stop", "Stop (STOP)"), ("dec", "Count down (DEC)"),
              ("ppw", "Capture period and pulse width (PPW)"),
              ("pwp", "Capture pulse width and period (PWP)"),
              ("fault", "Non-recoverable fault (FAULT)"))
TCC_DTI = {"tcc0"}                              # dead time insertion
TCC_PATT = {"tcc0", "tcc1"}                     # pattern generation
TIMER_CLKS = (("cpu", "The CPU clock (GCLK0)"), ("dpll", "96 MHz (FDPLL96M, GCLK3)"))
RTC_PRESC = tuple(1 << n for n in range(11))
RTC_MASKS = (("SS", "Each minute (seconds match)"), ("MMSS", "Each hour (minutes, seconds)"),
             ("HHMMSS", "Each day (hours .. seconds)"), ("DDHHMMSS", "Each month (day ..)"),
             ("MMDDHHMMSS", "Each year (month ..)"), ("YYMMDDHHMMSS", "Once (the full date)"))
AC_NEGS = (("gnd", "GND"), ("vscale", "VDD scaled (VSCALE)"), ("bandgap", "Bandgap (1.1 V)"),
           ("dac", "DAC output"), ("ain0", "AIN0 (PA04)"), ("ain1", "AIN1 (PA05)"),
           ("ain2", "AIN2 (PA06)"), ("ain3", "AIN3 (PA07)"))
AC_POSS = (("ain0", "AIN0 (PA04)"), ("ain1", "AIN1 (PA05)"), ("ain2", "AIN2 (PA06)"),
           ("ain3", "AIN3 (PA07)"), ("vscale", "VDD scaled (VSCALE)"))
AC_IRQS = (("off", "Off"), ("toggle", "Each change"), ("rise", "Rising"), ("fall", "Falling"),
           ("eoc", "End of comparison"))
AC_WINS = (("off", "Off"), ("above", "Above the window"), ("inside", "Inside the window"),
           ("below", "Below the window"), ("outside", "Outside the window"))
ADC_GAINS = (("ref", "As the reference needs"), ("1X", "1x"), ("2X", "2x"), ("4X", "4x"),
             ("8X", "8x"), ("16X", "16x"), ("DIV2", "1/2"))
ADC_AVGS = (1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 1024)
ADC_WINS = (("off", "Off"), ("above", "Result above the lower limit (mode 1)"),
            ("below", "Result below the upper limit (mode 2)"),
            ("inside", "Inside the limits (mode 3)"), ("outside", "Outside the limits (mode 4)"))
I2S_SLOTS = (8, 16, 24, 32)
I2S_DATAS = (8, 16, 18, 20, 24, 32)
I2S_MODES = (("off", "Off"), ("tx", "Transmit"), ("rx", "Receive"),
             ("pdm", "PDM microphones (2 channels, raw bits)"))
I2S_RATES = (8000, 11025, 16000, 22050, 32000, 44100, 48000, 96000)
EEPROM_SIZES = (0, 256, 512, 1024, 2048, 4096, 8192, 16384)
FLASH_SIZE = 0x40000
ROW_SIZE = 256                                  # erase unit; 4 pages of 64 bytes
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
ADC_RES = ((16, "16 bit (oversampling, 256 samples)"), (15, "15 bit (64 samples)"),
           (14, "14 bit (16 samples)"), (13, "13 bit (4 samples)"), (12, "12 bit"),
           (10, "10 bit"), (8, "8 bit"))
ADC_DIVS = (4, 8, 16, 32, 64, 128, 256, 512)
ADC_MAX_HZ = 2_100_000
DAC_REFS = (("avcc", "VDDANA (3.3 V)", "AVCC"), ("int1v", "Internal 1.0 V", "INT1V"),
            ("vrefp", "AREF pin (VREFA)", "VREFP"))


def _timer_defaults(t):
    if t.startswith("tcc"):
        return {"on": False, "mode": "pwm", "presc": 1, "period": 47999, "irq": False,
                "duty": [50] * TCC_CC[t], "clk": "cpu", "oneshot": False, "cap_src": "",
                "ev0": "off", "ev1": "off", "fault": "off", "fault_src": "",
                "fault_inv": False, "fault_level": 0, "dt": [False] * 4, "dtls": 8,
                "dths": 8, "mc_capture": [False] * TCC_CC[t]}
    return {"on": False, "mode": "pwm", "presc": 1, "period": 47999, "irq": False,
            "duty": [0, 50], "clk": "cpu", "oneshot": False, "cap_src": "", "evact": "off"}


def _dma_defaults():
    return {"on": False, "trig": "SW", "act": "transaction", "size": 8, "src_inc": True,
            "dst_inc": True, "circular": False, "irq": True, "prio": 0, "evact": "none",
            "evout": False}


def _ev_defaults():
    return {"gen": "", "path": "async", "edge": "rise", "users": ["", "", ""], "irq": False}


def _ac_defaults():
    return {"on": False, "pos": "ain0", "neg": "vscale", "vscale": 32, "single": False,
            "speed": "high", "hyst": False, "filter": 0, "irq": "toggle"}


def default_config(target="mkrwifi1010"):
    pins = {p: {"func": "unused", "label": "", "pull": "none", "level": 0, "sense": "fall",
                "filter": False, "drive": False} for p in io_pins(target)}
    cfg = {
        "version": 1, "arch": ARCH, "target": target, "pins": pins,
        "system": {"clock": "dfll", "f_cpu": 48_000_000, "systick": True, "wdt": "off",
                   "wdt_period": 9, "main": True, "headers": "auto", "found_headers": None,
                   "xosc_hz": 12_000_000, "xosc_xtal": True, "sleep": "idle0",
                   "bod": "keep", "bod_level": 39, "bod_hyst": True, "power_save": False,
                   "reset_cause": True,
                   "gen6": {"src": "osc8m", "div": 1}, "gen7": {"src": "osculp32k", "div": 1}},
        "uart": {"on": False, "baud": 115200, "bits": 8, "parity": "none", "stop": 1,
                 "rx_irq": True, "rx_buf": 64, "stdio": True, "rx_pull": True,
                 "sercom": None},
        "spi": {"on": False, "mode": 0, "order": "msb", "freq": 4_000_000, "sercom": None,
                "role": "master", "buf": 64},
        "i2c": {"on": False, "freq": 100_000, "timeout": True, "sercom": None,
                "role": "master", "address": 0x08, "regs": 16},
        "adc": {"ref": "vdd2", "res": 12, "samplen": 3, "aref_mv": 3300, "temp": False,
                "neg": "gnd", "gain": "ref", "avg": 1, "win": "off", "winlt": 0,
                "winut": 4095, "freerun": False, "irq": False, "chan": ""},
        "dac": {"ref": "avcc"},
        "dma": {"sel": 0, "ch": [_dma_defaults() for _ in range(DMA_CHANNELS)]},
        "evsys": {"sel": 0, "ch": [_ev_defaults() for _ in range(EV_CHANNELS)]},
        "rtc": {"on": False, "mode": "clock", "presc": 1024, "compare": 1024, "clear": True,
                "irq": True, "ovf_irq": False, "mask": "HHMMSS"},
        "ac": {"cmp": [_ac_defaults(), _ac_defaults()], "window": False, "win_irq": "off"},
        "i2s": {"rate": 48000, "slot": 32, "bits": 16, "format": "i2s", "mono": False,
                "ser": ["tx", "off"]},
        "nvm": {"flash": False, "eeprom": 0, "id": False, "crc": False},
        "usb": {"on": False, "vid": 0x2341, "pid": BOARD_USB_PID.get(target, 0x8054),
                "manufacturer": "Arduino LLC", "product": f"Arduino {BOARDS[target][0]}",
                "serial": True, "stdio": True, "rx_buf": 128, "touch": True,
                "mode": "device", "host_kbd": True, "host_mouse": True, "key_buf": 32},
    }
    for t in TIMERS:
        cfg[t] = _timer_defaults(t)
    if target in BOARD_LED:                      # the LED
        pins[BOARD_LED[target]].update(func="gpio_out", label="LED")
    cfg["ssd1306"] = ssd.defaults()
    cfg["nrf24"] = nrf.defaults()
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
    lists = {}
    for path in (("dma", "ch"), ("evsys", "ch"), ("ac", "cmp")):
        got = data.get(path[0], {}).get(path[1]) if isinstance(data.get(path[0]), dict) else None
        if isinstance(got, list):
            lists[path] = got
            del data[path[0]][path[1]]
    _merge(cfg, {k: v for k, v in data.items() if k != "target"})
    for (a, b), got in lists.items():
        for i, item in enumerate(got[:len(cfg[a][b])]):
            if isinstance(item, dict):
                _merge(cfg[a][b][i], item)
    for p, pc in cfg["pins"].items():           # functions this pin does not have
        if pc["func"] not in pin_functions(cfg["target"], p):
            pc["func"] = "unused"
    for t in TIMERS:
        for k in ("duty", "dt", "mc_capture"):
            if k not in cfg[t]:
                continue
            n = len(_timer_defaults(t)[k])
            d = list(cfg[t][k])[:n]
            cfg[t][k] = d + [_timer_defaults(t)[k][0]] * (n - len(d))
    for ch in cfg["evsys"]["ch"]:
        ch["users"] = (list(ch["users"]) + ["", "", ""])[:3]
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
    old_usb = default_config(cfg["target"])["usb"]
    for k in ("pid", "product"):                # the board's own when not changed
        if cfg["usb"][k] == old_usb[k]:
            new["usb"][k] = default_config(target)["usb"][k]
    for per in SERCOM_PERIPHS:
        new[per] = dict(cfg[per], sercom=None)
        if used(cfg, per):
            switch(new, per, True)
    return new


def save_config(path, cfg):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=1)


def cpu_hz(cfg):
    """The CPU clock (GCLK0) of the settings."""
    s = cfg["system"]
    return s["xosc_hz"] if s["clock"] == "xosc" else CLOCK_HZ[s["clock"]]


def set_clock(cfg, clock):
    """The CPU clock; the external crystal takes PA14 / PA15 (XIN / XOUT) on the boards that
    have them at a header (the Zero's D2 / D5)."""
    if clock not in CLOCK_HZ or (clock == "xosc" and "PA14" not in cfg["pins"]):
        clock = "dfll"
    cfg["system"]["clock"] = clock
    cfg["system"]["f_cpu"] = cpu_hz(cfg)
    for pin, fid in (("PA14", "xin"), ("PA15", "xout")):
        if pin not in cfg["pins"]:
            continue
        pc = cfg["pins"][pin]
        want = clock == "xosc" and (fid == "xin" or cfg["system"]["xosc_xtal"])
        if want:
            pc["func"] = fid
        elif pc["func"] == fid:
            pc["func"] = "unused"


# ── who uses what ────────────────────────────────────────────────────────────
MODULES = ("gpio", "evsys", "dma", "uart", "spi", "i2c", "timer", "rtc", "adc", "ac", "dac",
           "i2s", "usb", "nvm")


def func_pins(cfg, fid):
    return [p for p in io_pins(cfg["target"]) if cfg["pins"][p]["func"] == fid]


def func_pin(cfg, fid):
    """The pin a function is at: its pin when assigned, else the only one that has it."""
    ps = func_pins(cfg, fid)
    if ps:
        return ps[0]
    per = FUNCS[fid][3]
    if per in SERCOM_PERIPHS:                   # the board's pin of it
        return sercom(cfg["target"], per)[1][fid][0]
    pf = pin_funcs(cfg["target"])
    for p in io_pins(cfg["target"]):
        if fid in pf[p]:
            return p
    return None


def funcs_of(cfg, per):
    """{fid: pin} of the assigned pins of a peripheral."""
    return {cfg["pins"][p]["func"]: p for p in io_pins(cfg["target"])
            if FUNCS[cfg["pins"][p]["func"]][3] == per}


def spi_slave(cfg):
    return cfg["spi"].get("role") == "slave"


def i2c_slave(cfg):
    return cfg["i2c"].get("role") == "slave"


def _pad_options(per, m, slave=False):
    """The pad settings of a SERCOM for {fid: (pin, pad, mux)}: (RXPO, TXPO) of a UART,
    (DOPO, DIPO) of a SPI (master: MOSI is data out; slave: MISO is data out and SS is at
    the pad DOPO gives), () of an I2C; None when the pads do not go together."""
    pad = {f: v[1] for f, v in m.items()}
    if per == "uart":
        if "uart_rts" in pad or "uart_cts" in pad:   # TXPO 2: TX pad 0, RTS pad 2, CTS pad 3
            if pad.get("uart_tx", 0) != 0 or pad.get("uart_rx", 1) != 1:
                return None
            return 1, 2
        if "uart_tx" in pad:
            txpo = 0 if pad["uart_tx"] == 0 else 1
        else:
            txpo = 1 if pad.get("uart_rx") == 0 else 0
        tx_pad = 0 if txpo == 0 else 2
        rxpo = pad.get("uart_rx", 3 if tx_pad != 3 else 1)
        return None if rxpo == tx_pad and "uart_rx" in pad else (rxpo, txpo)
    if per == "spi":
        dout, din = ("spi_miso", "spi_mosi") if slave else ("spi_mosi", "spi_miso")
        for (do, sck), dopo in DOPO.items():
            if pad.get(dout, do) != do or pad.get("spi_sck", sck) != sck:
                continue
            ss = DOPO_SS[dopo]
            if "spi_ss" in pad and pad["spi_ss"] != ss:
                continue
            taken = (do, sck) + ((ss,) if slave or "spi_ss" in pad else ())
            if pad.get(din) in taken:
                continue
            dipo = pad.get(din, next(x for x in (3, 2, 1, 0) if x not in taken))
            return dopo, dipo
        return None
    return () if per == "i2c" else None


def sercom_choices(cfg, per, taken=()):
    """[(SERCOM number, {fid: (pin, pad, mux)}, pad settings)] of the SERCOMs that have
    all the assigned pins of a UART / SPI / I2C at pads that go together."""
    fs = funcs_of(cfg, per)
    if not fs:
        return []
    out = []
    for n in range(6):
        if n in taken:
            continue
        m = {}
        for fid, pin in fs.items():
            o = [(pad, mx) for f, sn, pad, mx in sercom_funcs(cfg["target"], pin)
                 if f == fid and sn == n]
            if not o:
                break
            m[fid] = (pin,) + o[0]
        else:
            pads = [v[1] for v in m.values()]
            po = _pad_options(per, m, per == "spi" and spi_slave(cfg)) \
                if len(set(pads)) == len(pads) else None
            if po is not None:
                out.append((n, m, po))
    return out


def sercom_plan(cfg):
    """{peripheral: (SERCOM number, {fid: (pin, pad, mux)}, pad settings)} of the used
    UART / SPI / I2C: each on its own SERCOM, the one the settings ask for when it fits,
    else the board's, else the lowest. A peripheral that fits none is left out."""
    pers = [p for p in SERCOM_PERIPHS if used(cfg, p)]
    tg = cfg["target"]

    def ordered(per, taken):
        want = cfg[per].get("sercom")
        board = SERCOMS.get(tg, {}).get(per, (None,))[0]
        return sorted(sercom_choices(cfg, per, taken),
                      key=lambda ch: (ch[0] != want, ch[0] in SERCOM_TAKEN.get(tg, {}),
                                      ch[0] != board, ch[0]))

    def search(i, taken):
        if i == len(pers):
            return {}
        for ch in ordered(pers[i], taken):
            rest = search(i + 1, taken | {ch[0]})
            if rest is not None:
                return {pers[i]: ch, **rest}
        return None
    sp = search(0, frozenset())
    if sp is None:                            # not all fit: the ones that do
        sp, taken = {}, set()
        for per in pers:
            ch = ordered(per, taken)
            if ch:
                sp[per] = ch[0]
                taken.add(ch[0][0])
    return sp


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
    if per == "usb":
        return bool(cfg["usb"]["on"])
    if per == "ssd1306":
        return ssd.used(cfg)
    if per == "nrf24":
        return nrf.used(cfg)
    if per == "dma":
        return any(ch["on"] for ch in cfg["dma"]["ch"])
    if per == "evsys":
        return bool(ev_plan(cfg))
    if per == "rtc":
        return bool(cfg["rtc"]["on"])
    if per == "ac":
        return any(cm["on"] for cm in cfg["ac"]["cmp"])
    if per == "i2s":
        return bool(pins_of(cfg, "i2s"))
    if per == "nvm":
        n = cfg["nvm"]
        return bool(n["flash"] or n["eeprom"] or n["id"] or n["crc"])
    if per == "dpll":
        return any(used(cfg, t) and cfg[t].get("clk") == "dpll" for t in TIMERS) or \
            any(cfg["system"][f"gen{g}"]["src"] == "dpll" and gclk_out(cfg, g)
                for g in (6, 7))
    return False


def gclk_out(cfg, gen):
    """The pins that output generator gen (GCLK_IO[gen])."""
    return func_pins(cfg, f"gclk_io{gen}")


def assign(cfg, pin, fid):
    """Give a pin a function. Returns the set of pins that changed."""
    pc = cfg["pins"][pin]
    if fid not in pin_functions(cfg["target"], pin):
        return set()
    changed = {pin} if pc["func"] != fid else set()
    pc["func"] = fid
    if FUNCS[fid][3] in SERCOM_PERIPHS:         # a UART / SPI / I2C function is at one pin
        for p in func_pins(cfg, fid):
            if p != pin:
                cfg["pins"][p]["func"] = "unused"
                changed.add(p)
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
            if p is None:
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


def timer_clock(cfg, t, f=None):
    """The clock of a timer: the CPU clock or the FDPLL96M (96 MHz)."""
    if cfg[t].get("clk") == "dpll":
        return DPLL_HZ
    return cpu_hz(cfg) if f is None else f


def timer_freq(cfg, t, f):
    """The PWM / overflow frequency of a timer."""
    f = timer_clock(cfg, t, f)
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
    f = timer_clock(cfg, t, f)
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
                ("timer", "Timer (NFRQ, TOP = PER)"),
                ("capture", "Capture period and pulse width of an event (PPW)"))
    return (("pwm", "PWM (MPWM: TOP = CC0, PWM at WO[1])"),
            ("frq", "Frequency (MFRQ: WO[0] toggles at CC0)"),
            ("timer", "Timer (MFRQ, TOP = CC0)"),
            ("capture", "Capture period and pulse width of an event (PPW)"))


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
    """The input voltage of the ADC's full scale: the reference / the gain."""
    r = cfg["adc"]["ref"]
    ref = {"vdd2": 1650, "vdd148": 2230, "int1v": 1000}.get(r, cfg["adc"]["aref_mv"])
    return round(ref / adc_gain_factor(cfg))


def adc_gain(cfg):
    """The ADC's GAIN: the reference's (1/2 for VDDANA / 2) or the settings'."""
    a = cfg["adc"]
    if a.get("gain", "ref") == "ref":
        return {k: g for k, _, _, g in ADC_REFS}[a["ref"]]
    return a["gain"]


def adc_gain_factor(cfg):
    g = adc_gain(cfg)
    return 0.5 if g == "DIV2" else int(g[:-1])


def adc_res_bits(cfg):
    """The result's bits: 8 / 10 / 12, 13 .. 16 by oversampling."""
    return cfg["adc"]["res"]


def adc_sampling(cfg):
    """(RESSEL, SAMPLENUM (samples), ADJRES) of the resolution and averaging."""
    a = cfg["adc"]
    r = a["res"]
    if r > 12:                                  # oversampling: 4^(bits - 12) samples
        n = 4 ** (r - 12)
        return "16BIT", n, {13: 1, 14: 2, 15: 1, 16: 0}[r]
    if a.get("avg", 1) > 1 and r == 12:
        n = a["avg"]
        return "16BIT", n, min(n.bit_length() - 1, 4)
    return {12: "12BIT", 10: "10BIT", 8: "8BIT"}[r], 1, 0


def adc_diff(cfg):
    """The pin of the negative input of a differential ADC, None for single-ended."""
    n = cfg["adc"].get("neg", "gnd")
    return n if n in PINS else None


# ── the event system ──
def ev_gen_text(key):
    k = key.replace("_", " ")
    for a, b in (("EIC EXTINT ", "EXTINT"), ("CMP ", "CMP"), ("MC ", "MC"), ("PER ", "PER"),
                 ("COMP ", "COMP"), ("WIN ", "WIN"), ("CH ", "channel ")):
        k = k.replace(a, b)
    return k


def ev_generators(cfg):
    """[(key, text)] of the event generators (with the pins of the EXTINT lines)."""
    out = [("", "Off")]
    lines = {}
    for p in io_pins(cfg["target"]):
        if cfg["pins"][p]["func"] in ("extint", "evin"):
            lines.setdefault(PINS[p][0], p)
    for k in EV_GENS:
        if k.startswith("EIC_EXTINT_"):
            n = int(k.rsplit("_", 1)[1])
            if n in lines:
                out.append((k, f"EXTINT{n}: {lines[n]} {board_name(cfg['target'], lines[n])}"))
            continue
        out.append((k, ev_gen_text(k)))
    return out


def ev_users():
    return [("", "-")] + [(k, k.replace("_", " ").replace("EV ", "EV").replace("MC ", "MC")
                              .replace("CH ", "channel ").replace("SOC ", "SOC"))
                         for k in EV_USERS]


def ev_sources(cfg):
    """[(key, text)] of the generators a capture / fault input can take: the EXTINT lines
    of event-input / interrupt pins and the comparators."""
    return [(k, t) for k, t in ev_generators(cfg)
            if k == "" or k.startswith("EIC_") or k.startswith("AC_COMP")]


def ev_plan(cfg):
    """[{n, gen, path, edge, users, irq, auto}] of the event channels: the Events page's,
    then a channel each for the capture and fault inputs of the timers (the highest free
    numbers)."""
    out = []
    for n, ch in enumerate(cfg["evsys"]["ch"]):
        if ch["gen"]:
            out.append({"n": n, "gen": ch["gen"], "path": ch["path"], "edge": ch["edge"],
                        "users": [u for u in ch["users"] if u], "irq": ch["irq"],
                        "auto": None})
    free = [n for n in range(EV_CHANNELS - 1, -1, -1)
            if not cfg["evsys"]["ch"][n]["gen"]]
    for t in TIMERS:
        tc = cfg[t]
        if not (tc["on"] or pins_of(cfg, t)):
            continue
        T = t.upper()
        autos = []
        if tc["mode"] == "capture" and tc.get("cap_src"):
            autos.append((tc["cap_src"], f"{T}_EV_1" if t.startswith("tcc") else f"{T}_EVU",
                          f"{T} capture"))
        if t.startswith("tcc") and tc.get("fault", "off") != "off" and tc.get("fault_src"):
            autos.append((tc["fault_src"], f"{T}_EV_0" if tc["fault"] == "nonrec" else
                          f"{T}_MC_0", f"{T} fault"))
        for gen, user, why in autos:
            if not free:
                break
            out.append({"n": free.pop(0), "gen": gen, "path": "async", "edge": "rise",
                        "users": [user], "irq": False, "auto": why})
    return sorted(out, key=lambda c: c["n"])


def ev_user_channel(cfg, user, plan=None):
    """The channel a user reads, None when on none."""
    for ch in plan if plan is not None else ev_plan(cfg):
        if user in ch["users"]:
            return ch["n"]
    return None


def ev_gen_used(cfg, gen, plan=None):
    return any(ch["gen"] == gen for ch in (plan if plan is not None else ev_plan(cfg)))


def ev_gen_owner(key):
    """The part of a generator / user key: 'tcc0', 'eic', 'rtc', 'dma', ..."""
    head = key.split("_")[0]
    return {"EIC": "eic", "DMAC": "dma"}.get(head, head.lower())


def tc_evact(cfg, t, plan=None):
    """The event action of a TC (its user TCx_EVU)."""
    if cfg[t]["mode"] == "capture":
        return "pwp" if cfg[t].get("evact") == "pwp" else "ppw"
    return cfg[t].get("evact", "off")


def tcc_evacts(cfg, t):
    """(EVACT0, EVACT1) of a TCC: capture takes input 1, a non-recoverable fault input 0."""
    tc = cfg[t]
    a0, a1 = tc.get("ev0", "off"), tc.get("ev1", "off")
    if tc["mode"] == "capture":
        a1 = "pwp" if a1 == "pwp" else "ppw"
    if tc.get("fault") == "nonrec":
        a0 = "fault"
    return a0, a1


# ── the generic clock generators ──
def gen_plan(cfg):
    """{generator: (source, divider, why)} of the generators 1..7 the settings need."""
    s = cfg["system"]
    out = {}
    if s["clock"] == "dfll" or gclk_out(cfg, 1) or used(cfg, "dpll"):
        out[1] = ("xosc32k", 1, GENS[1])
    if s["wdt"] != "off" or gclk_out(cfg, 2):
        out[2] = ("osculp32k", 32, GENS[2])
    if used(cfg, "dpll") or gclk_out(cfg, 3):
        out[3] = ("dpll", 1, GENS[3])
    if used(cfg, "rtc") or gclk_out(cfg, 4):
        out[4] = ("xosc32k", 32, GENS[4])
    if used(cfg, "i2s") or gclk_out(cfg, 5):
        src, div = i2s_clock(cfg)[:2]
        out[5] = (src, div, GENS[5])
    for g in (6, 7):
        if gclk_out(cfg, g):
            out[g] = (s[f"gen{g}"]["src"], s[f"gen{g}"]["div"], "a clock output")
    if any(v[0] == "dpll" for v in out.values()):
        out.setdefault(1, ("xosc32k", 1, GENS[1]))
        out.setdefault(3, ("dpll", 1, GENS[3]))
    return out


def gen_src_hz(cfg, src):
    return {"osc8m": 8_000_000, "dfll": 48_000_000, "dpll": DPLL_HZ,
            "xosc": cfg["system"]["xosc_hz"], "xosc32k": 32768, "osc32k": 32768,
            "osculp32k": 32768}[src]


def gen_hz(cfg, g):
    if g == 0:
        return cpu_hz(cfg)
    src, div, _ = gen_plan(cfg).get(g, ("osc8m", 1, ""))
    return gen_src_hz(cfg, src) / div


# ── I2S ──
def i2s_clock(cfg):
    """(GCLK5 source, divider, MCKDIV, real sample rate) of the I2S: SCK = 2 slots x slot
    bits x rate; with an MCK pin GCLK5 is MCK (256 x rate) and SCK = MCK / (MCKDIV + 1)."""
    i = cfg["i2s"]
    src = "dfll" if cfg["system"]["clock"] == "dfll" else "osc8m"
    f = gen_src_hz(cfg, src)
    sck = 2 * i["slot"] * i["rate"]
    if func_pins(cfg, "i2s_mck"):
        mckdiv = max(1, 256 // (2 * i["slot"])) - 1
        target = sck * (mckdiv + 1)
    else:
        mckdiv, target = 0, sck
    div = max(1, min(255, round(f / target)))
    real = f / div / (mckdiv + 1) / (2 * i["slot"])
    return src, div, mckdiv, real


# ── RTC ──
def rtc_hz(cfg):
    """The RTC's count rate: 1024 Hz (GCLK4) / prescaler; the calendar counts seconds."""
    return 1024 / (1024 if cfg["rtc"]["mode"] == "clock" else cfg["rtc"]["presc"])


# ── NVM ──
def eeprom_start(cfg):
    return FLASH_SIZE - cfg["nvm"]["eeprom"]


# ── checks ───────────────────────────────────────────────────────────────────
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def check(cfg, f_cpu=None):
    """[(level 'error' / 'warning', text)] of the settings."""
    f = cpu_hz(cfg)
    out = []
    pins = cfg["pins"]
    names = {}
    tg = cfg["target"]
    def pn(f):                                  # 'PA22, SDA': the board's pin of a function
        p = sercom(tg, FUNCS[f][3])[1][f][0]
        return f"for example {p}, {board_name(tg, p, p)}"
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
    # UART / SPI / I2C: a SERCOM each
    sp = sercom_plan(cfg)
    for per in SERCOM_PERIPHS:
        if not used(cfg, per):
            continue
        P = {"uart": "UART", "spi": "SPI", "i2c": "I2C"}[per]
        if per not in sp:
            fit = sercom_choices(cfg, per)
            if fit:
                others = ", ".join(f"{q.upper()}: SERCOM{sp[q][0]}" for q in sp)
                out.append(("error", f"{P}: SERCOM{'/'.join(str(f[0]) for f in fit)} would "
                                     f"fit its pins, but is taken ({others})."))
            else:
                out.append(("error", f"{P}: no SERCOM has all of {pins_text(cfg, per)} at "
                                     "pads that go together. " + {
                                         "uart": "TX must be at pad 0 or 2, RX at another "
                                                 "pad of the same SERCOM.",
                                         "spi": "MOSI / SCK must be at pads 0 / 1, 2 / 3, "
                                                "3 / 1 or 0 / 3, MISO at another pad of the "
                                                "same SERCOM.",
                                         "i2c": "SDA must be at pad 0 and SCL at pad 1 of "
                                                "the same SERCOM."}[per]))
            continue
        n = sp[per][0]
        want = cfg[per].get("sercom")
        if want is not None and want != n:
            out.append(("warning", f"{P}: SERCOM{want} does not fit, SERCOM{n} is used."))
        if n in SERCOM_TAKEN.get(tg, {}):
            out.append(("warning", f"{P}: on this board SERCOM{n} is also "
                                   f"{SERCOM_TAKEN[tg][n]}."))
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
    if used(cfg, "usb") and cfg["usb"].get("mode") == "host":
        u = cfg["usb"]
        if cfg["system"]["clock"] != "dfll":
            out.append(("error", "USB host: needs the 48 MHz clock (DFLL48M locked to the "
                                 "crystal) on the System page."))
        if not cfg["system"]["systick"]:
            out.append(("error", "USB host: needs the 1 ms SysTick (System page) for its "
                                 "timing."))
        if not (u["host_kbd"] or u["host_mouse"]):
            out.append(("error", "USB host: take a keyboard, a mouse or both."))
        if not 2 <= u["key_buf"] <= 255:
            out.append(("error", "USB host: the key buffer is 2 .. 255 keys."))
        if not cfg["system"]["main"]:
            out.append(("warning", "USB host: call usb_host_task() in your main loop."))
        out.append(("warning", "USB host: the keyboard / mouse needs 5 V on the USB port's "
                               "VBUS. Check on the board's schematic whether the port puts "
                               "out 5 V; if not, feed VBUS from outside (an OTG adapter "
                               "with power)."))
    elif used(cfg, "usb"):
        u = cfg["usb"]
        if cfg["system"]["clock"] != "dfll":
            out.append(("error", "USB: needs the 48 MHz clock (DFLL48M locked to the "
                                 "crystal) on the System page."))
        if u["stdio"] and cfg["uart"]["stdio"] and used(cfg, "uart") and \
                "uart_tx" in funcs_of(cfg, "uart"):
            out.append(("error", "printf() goes through the UART and the USB: turn it off on "
                                 "one of the two pages."))
        for k in ("manufacturer", "product"):
            t = u[k]
            if not t or len(t) > 40 or any(ord(ch) < 32 or ord(ch) > 126 or ch in '"\\'
                                           for ch in t):
                out.append(("error", f"USB: the {k} name is 1 .. 40 plain ASCII characters "
                                     "without quotes or backslashes."))
        if not (0 <= u["vid"] <= 0xFFFF and 0 <= u["pid"] <= 0xFFFF):
            out.append(("error", "USB: vendor and product ID are 16 bit."))
        if not u["touch"]:
            out.append(("warning", "USB: without the 1200 baud reset the board must be put "
                                   "into its bootloader by a double press on RESET to be "
                                   "programmed over USB."))
    if cfg["uart"]["stdio"] and used(cfg, "uart") and f < 8_000_000:
        out.append(("warning", "printf() at 1 MHz is slow."))
    if cfg["system"]["clock"] != "dfll" and used(cfg, "uart") and cfg["uart"]["baud"] > 115200:
        out.append(("warning", "The internal OSC8M is about +-2 % off at room temperature; "
                               "high baud rates may fail."))
    out += _check_more(cfg, f)
    out += ssd.check(sys.modules[__name__], cfg, f, DEVICES[device_of(cfg["target"])][3])
    out += nrf.check(sys.modules[__name__], cfg)
    return out


_TIMER_PAIRS = (("tcc0", "tcc1"), ("tcc2", "tc3"), ("tc4", "tc5"))


def _check_more(cfg, f):
    """The checks of the clocks, events, DMA, RTC, AC, I2S, NVM and the client modes."""
    out = []
    s = cfg["system"]
    tg = cfg["target"]
    plan = ev_plan(cfg)
    # UART flow control / RS-485
    if used(cfg, "uart"):
        fs = funcs_of(cfg, "uart")
        if ("uart_rts" in fs or "uart_cts" in fs) and "uart_tx" not in fs:
            out.append(("error", "UART: RTS / CTS need TX at pad 0 of the same SERCOM."))
        de = func_pins(cfg, "uart_de")
        if de and "uart_tx" not in fs:
            out.append(("error", "UART: the RS-485 driver enable needs TX."))
    if len(func_pins(cfg, "uart_de")) > 1:
        out.append(("error", "UART: only one pin can be the RS-485 driver enable."))
    if func_pins(cfg, "uart_de") and not used(cfg, "uart"):
        out.append(("warning", "The RS-485 driver enable pin has no UART."))
    # SPI client
    if used(cfg, "spi"):
        fs = funcs_of(cfg, "spi")
        if spi_slave(cfg):
            if "spi_ss" not in fs:
                out.append(("error", "SPI client: SS is needed (pad 1 or 2 of the SERCOM, as "
                                     "the pads give)."))
            if not 1 <= cfg["spi"]["buf"] <= 1024:
                out.append(("error", "SPI client: the buffer is 1 .. 1024 bytes."))
    # I2C client
    if used(cfg, "i2c") and i2c_slave(cfg):
        a = cfg["i2c"]["address"]
        if not 0x08 <= a <= 0x77:
            out.append(("error", "I2C client: the address is 0x08 .. 0x77."))
        if not 1 <= cfg["i2c"]["regs"] <= 256:
            out.append(("error", "I2C client: 1 .. 256 registers."))
    # clocks
    if s["clock"] == "xosc":
        if "PA14" not in io_pins(tg):
            out.append(("error", "The crystal at XIN / XOUT (PA14 / PA15) is not on this "
                                 "board's pins."))
        if not 400_000 <= s["xosc_hz"] <= 32_000_000:
            out.append(("error", "XOSC: the crystal / clock is 0.4 .. 32 MHz."))
    for g in (6, 7):
        if gclk_out(cfg, g):
            d = s[f"gen{g}"]["div"]
            if not 1 <= d <= 255:
                out.append(("error", f"GCLK{g}: the divider is 1 .. 255."))
            if s[f"gen{g}"]["src"] == "xosc" and s["clock"] != "xosc":
                out.append(("error", f"GCLK{g}: XOSC runs only when it is the CPU clock "
                                     "(System page)."))
            if s[f"gen{g}"]["src"] == "dfll" and s["clock"] != "dfll":
                out.append(("error", f"GCLK{g}: the DFLL48M runs only when it is the CPU "
                                     "clock."))
    for g in range(8):
        if len(gclk_out(cfg, g)) > 1:
            out.append(("warning", f"GCLK_IO[{g}] is put out at "
                                   f"{', '.join(gclk_out(cfg, g))}."))
        if g in (1, 2, 3, 4, 5) and gclk_out(cfg, g) and g not in gen_plan(cfg):
            pass
    for a, b in _TIMER_PAIRS:
        if used(cfg, a) and used(cfg, b) and cfg[a].get("clk") != cfg[b].get("clk"):
            out.append(("error", f"{a.upper()} and {b.upper()} share one clock: set the same "
                                 "clock on both."))
    for t in TIMERS:
        if used(cfg, t) and cfg[t].get("clk") == "dpll" and s["clock"] != "dfll":
            out.append(("warning", f"{t.upper()}: the 96 MHz FDPLL96M is locked to the "
                                   "32.768 kHz crystal; the board must have it."))
    # timers: capture, faults, dead time
    for t in TIMERS:
        if not used(cfg, t):
            continue
        T = t.upper()
        tc = cfg[t]
        if tc["mode"] == "capture":
            if not tc.get("cap_src"):
                out.append(("error", f"{T}: capture needs an event source."))
            elif tc["cap_src"].startswith("EIC_EXTINT_"):
                n = int(tc["cap_src"].rsplit("_", 1)[1])
                ps = [p for p in func_pins(cfg, "evin") + func_pins(cfg, "extint")
                      if PINS[p][0] == n]
                if not ps:
                    out.append(("error", f"{T}: the capture input EXTINT{n} has no pin "
                                         "(an 'Event input' pin)."))
                elif any(cfg["pins"][p]["sense"] not in ("high", "low") for p in ps):
                    out.append(("warning", f"{T}: capture of a pin's period and pulse width "
                                           f"needs its sense set to 'High' or 'Low' "
                                           f"({', '.join(ps)})."))
            if pins_of(cfg, t):
                out.append(("warning", f"{T}: in capture mode the outputs stay low."))
        if t.startswith("tcc") and tc.get("fault", "off") != "off" and not tc.get("fault_src"):
            out.append(("error", f"{T}: the fault needs an event source."))
        if t in TCC_DTI and any(tc.get("dt", [])):
            if tc["mode"] not in ("pwm", "pwm_dual"):
                out.append(("warning", f"{T}: dead time is for the PWM modes."))
            for k in range(4):
                if tc["dt"][k] and not (0 <= tc["dtls"] <= 255 and 0 <= tc["dths"] <= 255):
                    out.append(("error", f"{T}: the dead times are 0 .. 255 clocks."))
                    break
        if not t.startswith("tcc") and tc_evact(cfg, t) in ("ppw", "pwp") and \
                tc["mode"] != "capture":
            out.append(("error", f"{T}: the capture event actions need the capture mode."))
    # the event system
    seen = {}
    for ch in plan:
        for u in ch["users"]:
            if u in seen and seen[u] != ch["n"]:
                out.append(("error", f"Events: {u.replace('_', ' ')} is the user of channel "
                                     f"{seen[u]} and {ch['n']}; a user reads one channel."))
            seen[u] = ch["n"]
        own = ev_gen_owner(ch["gen"])
        if own in TIMERS + ("adc", "dac", "rtc", "ac", "dma") and not used(cfg, own):
            out.append(("warning", f"Events: channel {ch['n']}: the generator "
                                   f"{ev_gen_text(ch['gen'])} is not used."))
        if ch["gen"].startswith("EIC_EXTINT_"):
            n = int(ch["gen"].rsplit("_", 1)[1])
            if not any(PINS[p][0] == n for p in func_pins(cfg, "evin") +
                       func_pins(cfg, "extint")):
                out.append(("error", f"Events: channel {ch['n']}: EXTINT{n} has no pin."))
        if ch["irq"] and ch["path"] == "async":
            out.append(("error", f"Events: channel {ch['n']}: the interrupt needs the "
                                 "resynchronized or synchronous path."))
        if ch["path"] != "async" and not ch["users"]:
            pass
        for u in ch["users"]:
            uo = ev_gen_owner(u)
            if uo in TIMERS + ("adc", "dac", "ac") and not used(cfg, uo):
                out.append(("warning", f"Events: channel {ch['n']}: the user "
                                       f"{u.replace('_', ' ')} is not used."))
    if sum(1 for ch in plan if ch["auto"]) < sum(
            1 for t in TIMERS if used(cfg, t) and (
                (cfg[t]["mode"] == "capture" and cfg[t].get("cap_src")) or
                (t.startswith("tcc") and cfg[t].get("fault", "off") != "off" and
                 cfg[t].get("fault_src")))):
        out.append(("error", "Events: no channel is free for a timer's capture / fault."))
    for p in func_pins(cfg, "evin"):
        n = PINS[p][0]
        if not any(ch["gen"] == f"EIC_EXTINT_{n}" for ch in plan):
            out.append(("warning", f"{p}: the event input EXTINT{n} goes to no event "
                                   "channel."))
    # DMA
    for n, ch in enumerate(cfg["dma"]["ch"]):
        if not ch["on"]:
            continue
        tr = ch["trig"]
        own = tr.split("_")[0].lower()
        if own.startswith("sercom"):
            k = int(own[6:])
            if k not in [v[0] for v in sercom_plan(cfg).values()]:
                out.append(("warning", f"DMA channel {n}: SERCOM{k} is not used."))
        elif own in TIMERS + ("adc", "dac", "i2s") and not used(cfg, own):
            out.append(("warning", f"DMA channel {n}: the trigger {tr} is not used."))
        if ch["size"] < 1 or ch["size"] > 65535:
            out.append(("error", f"DMA channel {n}: 1 .. 65535 beats."))
        if n >= 4 and (ch["evact"] != "none" or ch["evout"]):
            out.append(("error", f"DMA channel {n}: only channels 0 .. 3 have events."))
    # RTC
    if used(cfg, "rtc"):
        r = cfg["rtc"]
        if r["mode"] != "clock" and not 0 <= r["compare"] <= 0xFFFFFFFF:
            out.append(("error", "RTC: the compare value is 32 bit."))
        if s["clock"] != "dfll":
            out.append(("warning", "RTC: it counts the 32.768 kHz crystal; the board must "
                                   "have it."))
    # AC
    cmps = cfg["ac"]["cmp"]
    for n, cm in enumerate(cmps):
        if not cm["on"]:
            continue
        for k in (cm["pos"], cm["neg"]):
            if k.startswith("ain") and not any(
                    cfg["pins"][p]["func"] == f"ac_{k}" for p in io_pins(tg)):
                out.append(("error", f"AC{n}: the input {k.upper()} needs its pin "
                                     f"(set to 'AC {k.upper()}')."))
        if cm["pos"] == cm["neg"]:
            out.append(("error", f"AC{n}: the two inputs are the same."))
        if cm["neg"] == "dac" and not used(cfg, "dac"):
            out.append(("warning", f"AC{n}: the DAC as input, but the DAC is off."))
        if cm["filter"] not in (0, 3, 5):
            out.append(("error", f"AC{n}: the filter is off, 3 or 5 samples."))
        if not 0 <= cm["vscale"] <= 63:
            out.append(("error", f"AC{n}: VSCALE is 0 .. 63."))
    if cfg["ac"]["window"] and not (cmps[0]["on"] and cmps[1]["on"]):
        out.append(("error", "AC: the window needs both comparators."))
    for n in (0, 1):
        if func_pins(cfg, f"ac_cmp{n}") and not cmps[n]["on"]:
            out.append(("warning", f"AC{n}'s output pin, but AC{n} is off."))
    # I2S
    if used(cfg, "i2s"):
        i = cfg["i2s"]
        fs = funcs_of(cfg, "i2s")
        if "i2s_sck" not in fs:
            out.append(("error", "I2S: SCK is needed."))
        if i["ser"][0] != "pdm" and "i2s_fs" not in fs:
            out.append(("error", "I2S: FS (the word select) is needed."))
        for k in (0, 1):
            if i["ser"][k] != "off" and f"i2s_sd{k}" not in fs:
                out.append(("error", f"I2S: serializer {k} needs SD{k}."))
        if i["ser"] == ["off", "off"]:
            out.append(("warning", "I2S: both serializers are off."))
        if i["bits"] > i["slot"]:
            out.append(("error", "I2S: the data bits are more than the slot bits."))
        if "i2s_mck" in fs and i["slot"] == 24:
            out.append(("warning", "I2S: MCK = 256 x the sample rate does not divide into "
                                   "24-bit slots evenly."))
        real = i2s_clock(cfg)[3]
        if abs(real - i["rate"]) / i["rate"] > 0.01:
            out.append(("warning", f"I2S: the sample rate is {real:.0f} Hz "
                                   f"({(real / i['rate'] - 1) * 100:+.1f} %)."))
    # NVM
    nv = cfg["nvm"]
    if nv["eeprom"]:
        out.append(("warning", f"EEPROM emulation: the last {nv['eeprom']} bytes of the flash "
                               f"(0x{eeprom_start(cfg):05X} ..) must stay free of the program; "
                               "set the EEPROM fuse (NVMCTRL EEPROM size) to protect them or "
                               "keep the program smaller."))
    # sleep / power
    if s["sleep"] == "standby" and used(cfg, "usb"):
        out.append(("warning", "Standby stops the USB clock: the computer sees the port "
                               "disconnect."))
    if s["power_save"] and used(cfg, "usb"):
        out.append(("warning", "Power save keeps the USB's clocks on."))
    if s["bod"] != "keep" and not 0 <= s["bod_level"] <= 63:
        out.append(("error", "BOD33: the level is 0 .. 63."))
    return out


# ── code ─────────────────────────────────────────────────────────────────────
def _mux_lines(cfg, items, ind="    "):
    """PINCFG / PMUX for [(pin, fid, extra PINCFG bits)] (the peripheral functions)."""
    out = []
    pmux = {}
    for it in items:
        pin, fid, extra = it[:3]
        g, b = port_bit(pin)
        m = it[3] if len(it) > 3 else pin_mux(cfg["target"], pin, fid)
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


def _clock_lines(gclk_id, apb=None, ind="    ", gen=0):
    out = []
    if apb:
        out.append(f"{ind}PM->{apb[0]}.reg |= {apb[1]};")
    out += [f"{ind}GCLK->CLKCTRL.reg = GCLK_CLKCTRL_ID_{gclk_id} | GCLK_CLKCTRL_GEN_GCLK{gen} | "
            "GCLK_CLKCTRL_CLKEN;",
            f"{ind}while (GCLK->STATUS.reg & GCLK_STATUS_SYNCBUSY)", f"{ind}    ;"]
    return out


INCLUDES = ('"sam.h"',)

# ── the two header styles of the SAM D21 device packs ──
# "asf": Atmel's (Studio 7's SAMD21_DFP 1.x, Arduino's CMSIS-Atmel): PORT->Group[0].OUT.reg,
#        SERCOM0->USART.CTRLA.bit.ENABLE, bit names as values (SERCOM_USART_CTRLA_ENABLE)
# "dfp3": Microchip's (SAMD21_DFP 3.x, MPLAB X): PORT_REGS->GROUP[0].PORT_OUT,
#        SERCOM0_REGS->USART.SERCOM_CTRLA, bit names as masks (SERCOM_USART_CTRLA_ENABLE_Msk)
# The generator writes "asf"; to_dfp3() turns that into "dfp3".
HEADER_STYLES = (("auto", "Automatic"), ("asf", "Atmel (pack 1.x, Arduino)"),
                 ("dfp3", "Microchip (pack 3.x)"))
_INST = (r"(PORT|GCLK|PM|SYSCTRL|NVMCTRL|WDT|EIC|ADC|DAC|TCC[0-2]|TC[3-5]|SERCOM[0-5]|RTC|DMAC|"
         r"EVSYS|I2S|AC|DSU|PAC[0-2])")
_ACCESS = re.compile(r"\b" + _INST + r"->(?:Group\[([^\]]+)\]\.)?"
                     r"(?:(USART|SPI|I2CM|I2CS|COUNT16|MODE0|MODE2)\.)?"
                     r"([A-Z][A-Z0-9]*)(\[[^\]]+\])?\.(?:reg\b|bit\.([A-Z][A-Z0-9_]*))")
# the bit names that are single-bit fields in the "dfp3" headers (there: a macro with a
# value; the bit itself is NAME_Msk); taken from SAMD21_DFP 3.9 for the names this
# generator writes (made from the generated code of many random settings: a name added to
# the generator needs this list made again)
DFP3_FIELDS = frozenset("""
AC_COMPCTRL_ENABLE AC_COMPCTRL_HYST AC_COMPCTRL_SINGLE AC_CTRLA_ENABLE AC_CTRLA_SWRST
AC_CTRLB_START0 AC_EVCTRL_COMPEI0 AC_EVCTRL_COMPEI1 AC_EVCTRL_COMPEO0 AC_EVCTRL_COMPEO1
AC_EVCTRL_WINEO0 AC_INTENSET_COMP0 AC_INTENSET_COMP1 AC_INTENSET_WIN0 AC_INTFLAG_COMP0
AC_INTFLAG_COMP1 AC_INTFLAG_WIN0 AC_STATUSA_STATE0 AC_STATUSB_READY0 AC_STATUSB_READY1
AC_WINCTRL_WEN0 ADC_CTRLA_ENABLE ADC_CTRLB_DIFFMODE ADC_CTRLB_FREERUN ADC_EVCTRL_RESRDYEO
ADC_EVCTRL_STARTEI ADC_EVCTRL_SYNCEI ADC_EVCTRL_WINMONEO ADC_INTENCLR_RESRDY
ADC_INTENSET_RESRDY ADC_INTENSET_WINMON ADC_INTFLAG_OVERRUN ADC_INTFLAG_RESRDY
ADC_INTFLAG_SYNCRDY ADC_INTFLAG_WINMON ADC_SWTRIG_START DAC_CTRLA_ENABLE DAC_CTRLB_EOEN
DAC_EVCTRL_EMPTYEO DAC_EVCTRL_STARTEI DMAC_CHCTRLA_ENABLE DMAC_CHCTRLA_SWRST
DMAC_CHCTRLB_EVIE DMAC_CHCTRLB_EVOE DMAC_CHINTENSET_TCMPL DMAC_CHINTENSET_TERR
DMAC_CHINTFLAG_SUSP DMAC_CHINTFLAG_TCMPL DMAC_CHINTFLAG_TERR DMAC_CTRL_DMAENABLE
DMAC_CTRL_LVLEN0 DMAC_CTRL_LVLEN1 DMAC_CTRL_LVLEN2 DMAC_CTRL_LVLEN3 DMAC_CTRL_SWRST
DSU_CTRL_CRC DSU_STATUSA_BERR DSU_STATUSA_DONE EIC_CTRL_ENABLE EVSYS_CHANNEL_SWEVT
EVSYS_CTRL_SWRST GCLK_CLKCTRL_CLKEN GCLK_CTRL_SWRST GCLK_GENCTRL_DIVSEL GCLK_GENCTRL_GENEN
GCLK_GENCTRL_IDC GCLK_GENCTRL_OE GCLK_GENCTRL_RUNSTDBY GCLK_STATUS_SYNCBUSY
I2S_CLKCTRL_MCKEN I2S_CTRLA_CKEN0 I2S_CTRLA_ENABLE I2S_CTRLA_SEREN0 I2S_CTRLA_SEREN1
I2S_CTRLA_SWRST I2S_INTFLAG_RXRDY0 I2S_INTFLAG_RXRDY1 I2S_INTFLAG_TXRDY0 I2S_INTFLAG_TXRDY1
I2S_SERCTRL_MONO I2S_SYNCBUSY_DATA0 I2S_SYNCBUSY_DATA1 I2S_SYNCBUSY_SWRST
NVMCTRL_INTFLAG_READY NVMCTRL_STATUS_LOCKE NVMCTRL_STATUS_NVME NVMCTRL_STATUS_PROGE
PM_AHBMASK_DMAC PM_AHBMASK_USB PM_APBAMASK_EIC PM_APBAMASK_RTC PM_APBAMASK_WDT
PM_APBBMASK_DMAC PM_APBBMASK_USB PM_APBCMASK_AC PM_APBCMASK_ADC PM_APBCMASK_DAC
PM_APBCMASK_EVSYS PM_APBCMASK_I2S PM_APBCMASK_SERCOM0 PM_APBCMASK_SERCOM1
PM_APBCMASK_SERCOM2 PM_APBCMASK_SERCOM3 PM_APBCMASK_SERCOM4 PM_APBCMASK_SERCOM5
PM_APBCMASK_TC3 PM_APBCMASK_TC4 PM_APBCMASK_TC5 PM_APBCMASK_TCC0 PM_APBCMASK_TCC1
PM_APBCMASK_TCC2 PORT_PINCFG_DRVSTR PORT_PINCFG_INEN PORT_PINCFG_PMUXEN PORT_PINCFG_PULLEN
RTC_MODE0_CTRL_ENABLE RTC_MODE0_CTRL_MATCHCLR RTC_MODE0_CTRL_SWRST RTC_MODE0_EVCTRL_CMPEO0
RTC_MODE0_EVCTRL_OVFEO RTC_MODE0_EVCTRL_PEREO0 RTC_MODE0_EVCTRL_PEREO1
RTC_MODE0_EVCTRL_PEREO2 RTC_MODE0_EVCTRL_PEREO3 RTC_MODE0_EVCTRL_PEREO4
RTC_MODE0_EVCTRL_PEREO5 RTC_MODE0_EVCTRL_PEREO6 RTC_MODE0_EVCTRL_PEREO7
RTC_MODE0_INTENSET_CMP0 RTC_MODE0_INTENSET_OVF RTC_MODE0_INTFLAG_CMP0 RTC_MODE0_INTFLAG_OVF
RTC_MODE2_CTRL_ENABLE RTC_MODE2_CTRL_SWRST RTC_MODE2_EVCTRL_ALARMEO0 RTC_MODE2_EVCTRL_OVFEO
RTC_MODE2_EVCTRL_PEREO0 RTC_MODE2_EVCTRL_PEREO1 RTC_MODE2_EVCTRL_PEREO2
RTC_MODE2_EVCTRL_PEREO3 RTC_MODE2_EVCTRL_PEREO4 RTC_MODE2_EVCTRL_PEREO5
RTC_MODE2_EVCTRL_PEREO6 RTC_MODE2_EVCTRL_PEREO7 RTC_MODE2_INTENSET_ALARM0
RTC_MODE2_INTENSET_OVF RTC_MODE2_INTFLAG_ALARM0 RTC_MODE2_INTFLAG_OVF RTC_READREQ_RREQ
SERCOM_I2CM_CTRLA_ENABLE SERCOM_I2CM_CTRLA_SWRST SERCOM_I2CM_CTRLB_ACKACT
SERCOM_I2CM_INTFLAG_MB SERCOM_I2CM_INTFLAG_SB SERCOM_I2CM_STATUS_ARBLOST
SERCOM_I2CM_STATUS_BUSERR SERCOM_I2CM_STATUS_RXNACK SERCOM_I2CS_CTRLA_ENABLE
SERCOM_I2CS_CTRLA_SWRST SERCOM_I2CS_CTRLB_SMEN SERCOM_I2CS_INTENSET_AMATCH
SERCOM_I2CS_INTENSET_DRDY SERCOM_I2CS_INTENSET_ERROR SERCOM_I2CS_INTENSET_PREC
SERCOM_I2CS_INTFLAG_AMATCH SERCOM_I2CS_INTFLAG_DRDY SERCOM_I2CS_INTFLAG_ERROR
SERCOM_I2CS_INTFLAG_PREC SERCOM_I2CS_STATUS_DIR SERCOM_SPI_CTRLA_CPHA SERCOM_SPI_CTRLA_CPOL
SERCOM_SPI_CTRLA_DORD SERCOM_SPI_CTRLA_ENABLE SERCOM_SPI_CTRLA_SWRST SERCOM_SPI_CTRLB_MSSEN
SERCOM_SPI_CTRLB_PLOADEN SERCOM_SPI_CTRLB_RXEN SERCOM_SPI_INTENSET_ERROR
SERCOM_SPI_INTENSET_RXC SERCOM_SPI_INTENSET_TXC SERCOM_SPI_INTFLAG_DRE
SERCOM_SPI_INTFLAG_ERROR SERCOM_SPI_INTFLAG_RXC SERCOM_SPI_INTFLAG_TXC
SERCOM_USART_CTRLA_DORD SERCOM_USART_CTRLA_ENABLE SERCOM_USART_CTRLA_SWRST
SERCOM_USART_CTRLB_PMODE SERCOM_USART_CTRLB_RXEN SERCOM_USART_CTRLB_SBMODE
SERCOM_USART_CTRLB_TXEN SERCOM_USART_INTENCLR_TXC SERCOM_USART_INTENSET_DRE
SERCOM_USART_INTENSET_ERROR SERCOM_USART_INTENSET_RXC SERCOM_USART_INTENSET_TXC
SERCOM_USART_INTFLAG_DRE SERCOM_USART_INTFLAG_ERROR SERCOM_USART_INTFLAG_RXC
SERCOM_USART_INTFLAG_TXC SYSCTRL_BOD33_ENABLE SYSCTRL_BOD33_HYST SYSCTRL_DFLLCTRL_ENABLE
SYSCTRL_DFLLCTRL_MODE SYSCTRL_DFLLCTRL_QLDIS SYSCTRL_DFLLCTRL_WAITLOCK
SYSCTRL_DPLLCTRLA_ENABLE SYSCTRL_DPLLSTATUS_CLKRDY SYSCTRL_INTENSET_BOD33DET
SYSCTRL_INTFLAG_BOD33DET SYSCTRL_OSC32K_EN32K SYSCTRL_OSC32K_ENABLE SYSCTRL_PCLKSR_B33SRDY
SYSCTRL_PCLKSR_DFLLLCKC SYSCTRL_PCLKSR_DFLLLCKF SYSCTRL_PCLKSR_DFLLRDY
SYSCTRL_PCLKSR_OSC32KRDY SYSCTRL_PCLKSR_XOSC32KRDY SYSCTRL_PCLKSR_XOSCRDY
SYSCTRL_VREF_BGOUTEN SYSCTRL_VREF_TSEN SYSCTRL_XOSC32K_EN32K SYSCTRL_XOSC32K_RUNSTDBY
SYSCTRL_XOSC32K_XTALEN SYSCTRL_XOSC_ENABLE SYSCTRL_XOSC_XTALEN TCC_CTRLA_CPTEN0
TCC_CTRLA_CPTEN1 TCC_CTRLA_CPTEN2 TCC_CTRLA_CPTEN3 TCC_CTRLA_ENABLE TCC_CTRLA_SWRST
TCC_CTRLBSET_ONESHOT TCC_EVCTRL_CNTEO TCC_EVCTRL_MCEI0 TCC_EVCTRL_MCEI1 TCC_EVCTRL_MCEI2
TCC_EVCTRL_MCEI3 TCC_EVCTRL_MCEO0 TCC_EVCTRL_MCEO1 TCC_EVCTRL_MCEO2 TCC_EVCTRL_MCEO3
TCC_EVCTRL_OVFEO TCC_EVCTRL_TCEI0 TCC_EVCTRL_TCEI1 TCC_EVCTRL_TRGEO TCC_FCTRLA_RESTART
TCC_INTENCLR_MC0 TCC_INTENCLR_MC1 TCC_INTENCLR_MC2 TCC_INTENCLR_MC3 TCC_INTENCLR_OVF
TCC_INTENSET_FAULT0 TCC_INTENSET_FAULTA TCC_INTENSET_MC0 TCC_INTENSET_MC1 TCC_INTENSET_MC2
TCC_INTENSET_MC3 TCC_INTENSET_OVF TCC_INTFLAG_CNT TCC_INTFLAG_DFS TCC_INTFLAG_ERR
TCC_INTFLAG_FAULT0 TCC_INTFLAG_FAULT1 TCC_INTFLAG_FAULTA TCC_INTFLAG_FAULTB TCC_INTFLAG_MC0
TCC_INTFLAG_MC1 TCC_INTFLAG_MC2 TCC_INTFLAG_MC3 TCC_INTFLAG_OVF TCC_INTFLAG_TRG
TCC_STATUS_FAULT0 TCC_STATUS_FAULT1 TCC_STATUS_FAULTA TCC_STATUS_FAULTB TCC_SYNCBUSY_CC0
TCC_SYNCBUSY_CC1 TCC_SYNCBUSY_CC2 TCC_SYNCBUSY_CC3 TCC_SYNCBUSY_CCB0 TCC_SYNCBUSY_CCB1
TCC_SYNCBUSY_CCB2 TCC_SYNCBUSY_CCB3 TCC_WEXCTRL_DTIEN0 TCC_WEXCTRL_DTIEN1 TCC_WEXCTRL_DTIEN2
TCC_WEXCTRL_DTIEN3 TC_CTRLA_ENABLE TC_CTRLA_RUNSTDBY TC_CTRLA_SWRST TC_CTRLBSET_ONESHOT
TC_CTRLC_CPTEN0 TC_CTRLC_CPTEN1 TC_EVCTRL_MCEO0 TC_EVCTRL_MCEO1 TC_EVCTRL_OVFEO
TC_EVCTRL_TCEI TC_INTENCLR_MC0 TC_INTENCLR_MC1 TC_INTENCLR_OVF TC_INTENSET_MC0
TC_INTENSET_MC1 TC_INTENSET_OVF TC_INTFLAG_ERR TC_INTFLAG_MC0 TC_INTFLAG_MC1 TC_INTFLAG_OVF
TC_INTFLAG_SYNCRDY WDT_CTRL_ENABLE
""".split())


def header_style(cfg):
    """'asf' or 'dfp3': the settings' style, for 'auto' the one found in the device pack."""
    st = cfg["system"].get("headers", "auto")
    if st == "auto":
        st = cfg["system"].get("found_headers") or "asf"
    return st if st in ("asf", "dfp3") else "asf"


def detect_header_style(include_dir):
    """'asf' / 'dfp3' of a device pack's include folder (None when it is not known)."""
    import os
    f = os.path.join(include_dir or "", "component", "port.h")
    try:
        with open(f, encoding="utf-8", errors="replace") as fh:
            t = fh.read()
    except OSError:
        return None
    if "port_registers_t" in t:
        return "dfp3"
    if "PortGroup" in t:
        return "asf"
    return None


def to_dfp3(text):
    """C code for the "asf" headers in the style of the "dfp3" headers."""
    text = text.replace(".Mode2Alarm[0].", ".")     # the RTC alarm: no sub-struct there
    text = text.replace("MODE0.COMP[0].", "MODE0.COMP.")   # one 32-bit compare: no array
    def base(m):
        inst, group, mode, reg, idx = m.group(1), m.group(2), m.group(3), m.group(4), m.group(5)
        mod = "I2S" if inst == "I2S" else re.sub(r"\d", "", inst)
        out = f"{inst}_REGS->"
        if group is not None:
            out += f"GROUP[{group}]."
        if mode:
            out += f"{mode}."
        out += f"{mod}_{reg}{idx or ''}"
        mp = f"SERCOM_{mode}" if mod == "SERCOM" else mod
        return out, f"{mp}_{reg}_{m.group(6)}" if m.group(6) else None
    # writes of a bit field: X.bit.F = v;
    wr = re.compile(_ACCESS.pattern + r"\s*=\s*([^;]+);")

    def write(m):
        b, f = base(m)
        if f is None:
            return m.group(0)
        v = m.group(7).strip()
        return f"{b} = ({b} & ~{f}_Msk) | {f}({v});"
    text = wr.sub(write, text)

    def access(m):
        b, f = base(m)
        return b if f is None else f"(({b} & {f}_Msk) >> {f}_Pos)"
    text = _ACCESS.sub(access, text)
    # the single-bit names used as values
    return re.sub(r"\b([A-Z][A-Z0-9_]+)\b(?!\s*\(|_)",
                  lambda m: m.group(1) + "_Msk" if m.group(1) in DFP3_FIELDS else m.group(1),
                  text)


def _newlib_lines(putc, getc, rx):
    """_write() / _read() through putc / getc and the rest of what newlib's printf()
    needs (weak: a syscalls.c of your own wins)."""
    cc = ["/* newlib: printf() / puts() write through _write(), scanf() reads through "
          "_read() */",
          "int _write(int fd, const char *buf, int len)", "{", "    (void)fd;",
          "    for (int i = 0; i < len; i++) {", "        if (buf[i] == '\\n')",
          f"            {putc}('\\r');", f"        {putc}(buf[i]);", "    }",
          "    return len;", "}", ""]
    if rx:
        cc += ["int _read(int fd, char *buf, int len)", "{", "    (void)fd;",
               "    if (len <= 0)", "        return 0;",
               f"    buf[0] = (char){getc}();", "    return 1;", "}", ""]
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
    return cc


USB_HOST_C = r"""/* ── the USB registers in host mode (data sheet offsets) ── */
typedef struct {
    volatile uint8_t PCFG;
    uint8_t reserved0[2];
    volatile uint8_t BINTERVAL;
    volatile uint8_t PSTATUSCLR;
    volatile uint8_t PSTATUSSET;
    volatile const uint8_t PSTATUS;
    volatile uint8_t PINTFLAG;
    volatile uint8_t PINTENCLR;
    volatile uint8_t PINTENSET;
    uint8_t reserved1[0x16];
} usb_pipe_regs_t;

typedef struct {
    volatile uint8_t CTRLA;
    uint8_t reserved0;
    volatile const uint8_t SYNCBUSY;
    volatile uint8_t QOSCTRL;
    uint8_t reserved1[4];
    volatile uint16_t CTRLB;
    volatile uint8_t HSOFC;
    uint8_t reserved2;
    volatile uint8_t STATUS;
    volatile const uint8_t FSMSTATUS;
    uint8_t reserved3[2];
    volatile uint16_t FNUM;
    volatile const uint8_t FLENHIGH;
    uint8_t reserved4;
    volatile uint16_t INTENCLR;
    uint8_t reserved5[2];
    volatile uint16_t INTENSET;
    uint8_t reserved6[2];
    volatile uint16_t INTFLAG;
    uint8_t reserved7[2];
    volatile const uint16_t PINTSMRY;
    uint8_t reserved8[2];
    volatile uint32_t DESCADD;
    volatile uint16_t PADCAL;
    uint8_t reserved9[0xD6];
    usb_pipe_regs_t PIPE[8];
} usb_host_regs_t;

/* a pipe bank in RAM */
typedef struct {
    volatile uint32_t ADDR;
    volatile uint32_t PCKSIZE;
    volatile uint16_t EXTREG;
    volatile uint8_t STATUS_BK;
    uint8_t reserved;
    volatile uint16_t CTRL_PIPE;
    volatile uint16_t STATUS_PIPE;
} usb_pipe_bank_t;

_Static_assert(offsetof(usb_host_regs_t, INTFLAG) == 0x1C, "USB register layout");
_Static_assert(offsetof(usb_host_regs_t, PADCAL) == 0x28, "USB register layout");
_Static_assert(offsetof(usb_host_regs_t, PIPE) == 0x100, "USB register layout");
_Static_assert(sizeof(usb_pipe_regs_t) == 0x20, "USB register layout");
_Static_assert(sizeof(usb_pipe_bank_t) == 0x10, "USB register layout");

#define USBR ((usb_host_regs_t *)0x41005000UL)
#define CTRLA_SWRST 0x01
#define CTRLA_ENABLE 0x02
#define CTRLA_MODE_HOST 0x80
#define CTRLB_SOFE 0x0100
#define CTRLB_BUSRESET 0x0200
#define CTRLB_VBUSOK 0x0400
#define STATUS_SPEED_MASK 0x0C
#define STATUS_SPEED_LS 0x08
#define INT_HSOF 0x0004
#define INT_RST 0x0008
#define INT_DCONN 0x0100
#define INT_DDISC 0x0200
#define PCFG_TOKEN_SETUP 0x00
#define PCFG_TOKEN_IN 0x01
#define PCFG_TOKEN_OUT 0x02
#define PCFG_TYPE_CONTROL (1u << 3)
#define PCFG_TYPE_INTERRUPT (4u << 3)
#define PS_DTGL 0x01
#define PS_PFREEZE 0x10
#define PS_BK0RDY 0x40
#define PI_TRCPT0 0x01
#define PI_TRFAIL 0x04
#define PI_PERR 0x08
#define PI_TXSTP 0x10
#define PI_STALL 0x20
#define PI_ERRORS (PI_TRFAIL | PI_PERR | PI_STALL)
#define PCK_COUNT_MASK 0x3FFFUL
#define PCK_SIZE(code) ((uint32_t)(code) << 28)
#define PIPE_CTRL(addr, ep) ((uint16_t)((addr) | ((ep) << 8) | (3u << 12)))   /* 3 errors */

#define DEV_ADDR 1
#define CTRL_TIMEOUT_MS 500

/* ── state ── */
static usb_pipe_bank_t pipe_desc[2][2] __attribute__((aligned(4)));
static uint8_t ctrl_buf[64] __attribute__((aligned(4)));
static uint8_t report_buf[64] __attribute__((aligned(4)));
static uint8_t cfg_buf[256];
static uint8_t state, ep0_size, ep0_code, dev_kind, prev_keys[8], caps;
static uint32_t t0;
static uint16_t vid, pid;
static uint8_t last_report[8];

static volatile uint16_t key_q[USB_KEY_QUEUE];
static volatile uint8_t key_head, key_tail;
static volatile int16_t mouse_dx, mouse_dy;
static volatile int8_t mouse_wheel;
static volatile uint8_t mouse_buttons, mouse_moved;

enum { ST_OFF, ST_IDLE, ST_DEBOUNCE, ST_RESET, ST_RESET_WAIT, ST_RUN, ST_STOPPED };

static uint8_t size_code(uint16_t n)
{
    return n <= 8 ? 0 : n <= 16 ? 1 : n <= 32 ? 2 : 3;
}

static void pipe_freeze(uint8_t p)
{
    USBR->PIPE[p].PSTATUSSET = PS_PFREEZE;
}

/* waits for a pipe flag; 0, or -1 on an error, a stall, a time-out or a disconnect */
static int8_t pipe_wait(uint8_t p, uint8_t flag)
{
    uint32_t start = system_millis();
    for (;;) {
        uint8_t f = USBR->PIPE[p].PINTFLAG;
        if (f & flag) {
            USBR->PIPE[p].PINTFLAG = flag;
            return 0;
        }
        if ((f & PI_ERRORS) || (USBR->INTFLAG & INT_DDISC) ||
                system_millis() - start > CTRL_TIMEOUT_MS) {
            USBR->PIPE[p].PINTFLAG = f & PI_ERRORS;
            pipe_freeze(p);
            return -1;
        }
    }
}

/* one packet on pipe 0; returns the bytes received (IN) or 0, -1 on an error */
static int16_t ctrl_packet(uint8_t token, uint8_t *buf, uint16_t len)
{
    usb_pipe_regs_t *pr = &USBR->PIPE[0];
    usb_pipe_bank_t *bk = &pipe_desc[0][0];
    pipe_freeze(0);
    pr->PCFG = PCFG_TYPE_CONTROL | token;
    bk->ADDR = (uint32_t)ctrl_buf;
    if (token == PCFG_TOKEN_IN) {
        bk->PCKSIZE = PCK_SIZE(ep0_code);
        pr->PSTATUSCLR = PS_BK0RDY;            /* the bank can take the data */
    } else {
        if (len)
            memcpy(ctrl_buf, buf, len);
        bk->PCKSIZE = PCK_SIZE(ep0_code) | len;
        pr->PSTATUSSET = PS_BK0RDY;            /* the bank holds the data to send */
    }
    pr->PINTFLAG = 0xFF;
    pr->PSTATUSCLR = PS_PFREEZE;
    if (pipe_wait(0, token == PCFG_TOKEN_SETUP ? PI_TXSTP : PI_TRCPT0))
        return -1;
    pipe_freeze(0);
    if (token != PCFG_TOKEN_IN)
        return 0;
    uint16_t n = (uint16_t)(bk->PCKSIZE & PCK_COUNT_MASK);
    if (n > len)
        n = len;
    if (n)
        memcpy(buf, ctrl_buf, n);
    return (int16_t)n;
}

/* a control transfer to the device at addr; returns the bytes of the data stage, -1 on an
   error */
static int16_t ctrl_xfer(uint8_t addr, uint8_t type, uint8_t req, uint16_t value,
                         uint16_t index, uint8_t *data, uint16_t len)
{
    uint8_t setup[8] = {type, req, (uint8_t)value, (uint8_t)(value >> 8), (uint8_t)index,
                        (uint8_t)(index >> 8), (uint8_t)len, (uint8_t)(len >> 8)};
    uint8_t in = type & 0x80;
    pipe_desc[0][0].CTRL_PIPE = PIPE_CTRL(addr, 0);
    USBR->PIPE[0].PSTATUSCLR = PS_DTGL;        /* SETUP: DATA0 */
    if (ctrl_packet(PCFG_TOKEN_SETUP, setup, 8) < 0)
        return -1;
    uint16_t done = 0;
    USBR->PIPE[0].PSTATUSSET = PS_DTGL;        /* the data stage starts with DATA1 */
    while (done < len) {
        uint16_t n = (uint16_t)(len - done) < ep0_size ? (uint16_t)(len - done) : ep0_size;
        int16_t r = ctrl_packet(in ? PCFG_TOKEN_IN : PCFG_TOKEN_OUT, data + done, n);
        if (r < 0)
            return -1;
        done = (uint16_t)(done + (in ? (uint16_t)r : n));
        if (in && r < ep0_size)
            break;                              /* a short packet ends the data */
    }
    USBR->PIPE[0].PSTATUSSET = PS_DTGL;        /* the status stage: DATA1, no data */
    if (ctrl_packet(in && len ? PCFG_TOKEN_OUT : PCFG_TOKEN_IN, ctrl_buf, 0) < 0)
        return -1;
    return (int16_t)done;
}

static void wait_ms(uint32_t ms)
{
    uint32_t start = system_millis();
    while (system_millis() - start < ms)
        ;
}

/* reads the descriptors, picks a boot keyboard / mouse interface and starts its pipe */
static uint8_t enumerate(void)
{
    uint8_t d[18];
    ep0_size = 8;
    ep0_code = 0;
    if (ctrl_xfer(0, 0x80, 6, 0x0100, 0, d, 8) < 8)          /* GET_DESCRIPTOR device */
        return USB_HOST_ERROR;
    if (d[7] == 8 || d[7] == 16 || d[7] == 32 || d[7] == 64) {
        ep0_size = d[7];
        ep0_code = size_code(ep0_size);
    }
    if (ctrl_xfer(0, 0x00, 5, DEV_ADDR, 0, NULL, 0) < 0)     /* SET_ADDRESS */
        return USB_HOST_ERROR;
    wait_ms(10);
    if (ctrl_xfer(DEV_ADDR, 0x80, 6, 0x0100, 0, d, 18) < 18)
        return USB_HOST_ERROR;
    vid = (uint16_t)(d[8] | (d[9] << 8));
    pid = (uint16_t)(d[10] | (d[11] << 8));
    if (ctrl_xfer(DEV_ADDR, 0x80, 6, 0x0200, 0, cfg_buf, 9) < 9)   /* configuration */
        return USB_HOST_ERROR;
    uint16_t total = (uint16_t)(cfg_buf[2] | (cfg_buf[3] << 8));
    if (total > sizeof(cfg_buf))
        total = sizeof(cfg_buf);
    int16_t got = ctrl_xfer(DEV_ADDR, 0x80, 6, 0x0200, 0, cfg_buf, total);
    if (got < 9)
        return USB_HOST_ERROR;
    /* the first boot interface wanted (class 3, subclass 1) and its interrupt IN endpoint */
    uint8_t kind = 0, iface = 0, ep = 0, mps = 0, interval = 10, cur = 0;
    for (uint16_t i = 0; i + 2 <= (uint16_t)got && cfg_buf[i] >= 2; i = (uint16_t)(i + cfg_buf[i])) {
        const uint8_t *x = &cfg_buf[i];
        if (x[1] == 4 && x[0] >= 9) {                         /* interface */
            cur = 0;
            if (!kind && x[3] == 0 && x[5] == 3 && x[6] == 1) {
                if (x[7] == 1 && USB_HOST_KEYBOARD_ON)
                    cur = USB_HOST_KEYBOARD;
                else if (x[7] == 2 && USB_HOST_MOUSE_ON)
                    cur = USB_HOST_MOUSE;
                iface = x[2];
            }
        } else if (x[1] == 5 && x[0] >= 7 && cur && !kind) {  /* endpoint */
            if ((x[2] & 0x80) && (x[3] & 3) == 3) {
                kind = cur;
                ep = x[2] & 0x0F;
                mps = x[4] > 64 ? 64 : x[4];
                interval = x[6] ? x[6] : 10;
            }
        }
    }
    if (ctrl_xfer(DEV_ADDR, 0x00, 9, cfg_buf[5], 0, NULL, 0) < 0)   /* SET_CONFIGURATION */
        return USB_HOST_ERROR;
    if (!kind)
        return USB_HOST_UNSUPPORTED;
    (void)ctrl_xfer(DEV_ADDR, 0x21, 0x0B, 0, iface, NULL, 0);  /* SET_PROTOCOL: boot */
    if (kind == USB_HOST_KEYBOARD)
        (void)ctrl_xfer(DEV_ADDR, 0x21, 0x0A, 0, iface, NULL, 0);   /* SET_IDLE: 0 */
    /* pipe 1: interrupt IN from the endpoint, polled every interval ms by the hardware */
    usb_pipe_regs_t *pr = &USBR->PIPE[1];
    usb_pipe_bank_t *bk = &pipe_desc[1][0];
    pipe_freeze(1);
    pr->PCFG = PCFG_TYPE_INTERRUPT | PCFG_TOKEN_IN;
    pr->BINTERVAL = interval;
    bk->ADDR = (uint32_t)report_buf;
    bk->PCKSIZE = PCK_SIZE(size_code(mps ? mps : 8));
    bk->CTRL_PIPE = PIPE_CTRL(DEV_ADDR, ep);
    pr->PSTATUSCLR = PS_DTGL;
    pr->PSTATUSCLR = PS_BK0RDY;
    pr->PINTFLAG = 0xFF;
    pr->PSTATUSCLR = PS_PFREEZE;
    return kind;
}

/* US layout: the character of a key (usage 4 .. 0x63), 0 when it has none */
static char key_char(uint8_t usage, uint8_t mods)
{
    static const char plain[] = "abcdefghijklmnopqrstuvwxyz1234567890\n\033\b\t -=[]\\#;'`,./";
    static const char shift[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZ!@#$%^&*()\n\033\b\t _+{}|~:\"~<>?";
    static const char pad[] = "/*-+\n1234567890.";
    uint8_t sh = (mods & 0x22) != 0;
    uint8_t ctrl = (mods & 0x11) != 0;
    if (usage >= 4 && usage <= 0x38) {
        char ch = (sh ? shift : plain)[usage - 4];
        if (usage <= 0x1D) {                    /* letters: caps lock and Ctrl */
            if (caps)
                ch = sh ? plain[usage - 4] : shift[usage - 4];
            if (ctrl)
                ch = (char)(usage - 3);         /* Ctrl+A = 1 .. Ctrl+Z = 26 */
        }
        return ch;
    }
    if (usage >= 0x54 && usage <= 0x63)
        return pad[usage - 0x54];
    return 0;
}

static void key_push(uint16_t k)
{
    uint8_t next = (uint8_t)((key_head + 1) % USB_KEY_QUEUE);
    if (next != key_tail) {
        key_q[key_head] = k;
        key_head = next;
    }
}

static void keyboard_report(const uint8_t *r, uint16_t n)
{
    if (n < 8 || r[2] == 1)                     /* too many keys at once (rollover) */
        return;
    memcpy(last_report, r, 8);
    for (uint8_t i = 2; i < 8; i++) {
        uint8_t k = r[i];
        if (k < 4 || memchr(&prev_keys[2], k, 6))
            continue;                           /* no key, or held from before */
        if (k == 0x39)
            caps ^= 1;
        uint16_t key = (uint16_t)((r[0] << 8) | k);
        key_push(key);
        USER_CODE_KEY
    }
    memcpy(prev_keys, r, 8);
}

static void mouse_report(const uint8_t *r, uint16_t n)
{
    if (n < 3)
        return;
    mouse_buttons = r[0];
    mouse_dx = (int16_t)(mouse_dx + (int8_t)r[1]);
    mouse_dy = (int16_t)(mouse_dy + (int8_t)r[2]);
    if (n >= 4)
        mouse_wheel = (int8_t)(mouse_wheel + (int8_t)r[3]);
    mouse_moved = 1;
    USER_CODE_MOUSE
}

static void host_stop(void)
{
    pipe_freeze(0);
    pipe_freeze(1);
    USBR->PIPE[1].PCFG = 0;
    USBR->CTRLB &= (uint16_t)~CTRLB_SOFE;
    dev_kind = USB_HOST_NONE;
    memset(prev_keys, 0, sizeof(prev_keys));
    memset(last_report, 0, sizeof(last_report));
}

void usb_host_task(void)
{
    uint16_t f = USBR->INTFLAG;
    if (f & INT_DDISC) {
        USBR->INTFLAG = INT_DDISC | INT_DCONN;
        uint8_t was = dev_kind;
        host_stop();
        state = ST_IDLE;
        if (was != USB_HOST_NONE) {
            USER_CODE_DISCONNECTED
        }
        return;
    }
    switch (state) {
    case ST_IDLE:
        if (f & INT_DCONN) {
            USBR->INTFLAG = INT_DCONN;
            t0 = system_millis();
            state = ST_DEBOUNCE;
        }
        break;
    case ST_DEBOUNCE:                           /* 100 ms for the power to settle */
        if (system_millis() - t0 >= 100) {
            USBR->INTFLAG = INT_RST;
            USBR->CTRLB |= CTRLB_BUSRESET;
            t0 = system_millis();
            state = ST_RESET;
        }
        break;
    case ST_RESET:
        if (USBR->INTFLAG & INT_RST) {
            USBR->INTFLAG = INT_RST;
            USBR->CTRLB |= CTRLB_SOFE;          /* frames (or keep-alives) from here */
            t0 = system_millis();
            state = ST_RESET_WAIT;
        } else if (system_millis() - t0 > 500) {
            dev_kind = USB_HOST_ERROR;
            state = ST_STOPPED;
        }
        break;
    case ST_RESET_WAIT:                         /* 20 ms of recovery after the reset */
        if (system_millis() - t0 >= 20) {
            dev_kind = enumerate();
            state = dev_kind == USB_HOST_KEYBOARD || dev_kind == USB_HOST_MOUSE ? ST_RUN
                                                                               : ST_STOPPED;
            USER_CODE_CONNECTED
        }
        break;
    case ST_RUN: {
        usb_pipe_regs_t *pr = &USBR->PIPE[1];
        uint8_t pf = pr->PINTFLAG;
        if (pf & PI_TRCPT0) {
            uint16_t n = (uint16_t)(pipe_desc[1][0].PCKSIZE & PCK_COUNT_MASK);
            pr->PINTFLAG = PI_TRCPT0;
            if (dev_kind == USB_HOST_KEYBOARD)
                keyboard_report(report_buf, n);
            else
                mouse_report(report_buf, n);
            pr->PSTATUSCLR = PS_BK0RDY;        /* ready for the next report */
            pr->PSTATUSCLR = PS_PFREEZE;
        } else if (pf & PI_ERRORS) {
            pr->PINTFLAG = pf & PI_ERRORS;      /* a lost report: poll on */
            pr->PSTATUSCLR = PS_BK0RDY;
            pr->PSTATUSCLR = PS_PFREEZE;
        }
        break;
    }
    default:                                    /* stopped: waits for a disconnect */
        break;
    }
}

uint8_t usb_host_device(void)
{
    return dev_kind;
}

uint16_t usb_host_vid(void)
{
    return vid;
}

uint16_t usb_host_pid(void)
{
    return pid;
}

uint8_t usb_host_low_speed(void)
{
    return (USBR->STATUS & STATUS_SPEED_MASK) == STATUS_SPEED_LS;
}

uint16_t usb_kbd_available(void)
{
    return (uint16_t)((key_head + USB_KEY_QUEUE - key_tail) % USB_KEY_QUEUE);
}

int32_t usb_kbd_read_key(void)
{
    if (key_head == key_tail)
        return -1;
    uint16_t k = key_q[key_tail];
    key_tail = (uint8_t)((key_tail + 1) % USB_KEY_QUEUE);
    return k;
}

int16_t usb_kbd_read(void)
{
    int32_t k;
    while ((k = usb_kbd_read_key()) >= 0) {
        char ch = key_char((uint8_t)k, (uint8_t)(k >> 8));
        if (ch)
            return (uint8_t)ch;
    }
    return -1;
}

const uint8_t *usb_kbd_report(void)
{
    return last_report;
}

uint8_t usb_mouse_read(int16_t *dx, int16_t *dy, int8_t *wheel, uint8_t *buttons)
{
    uint32_t pm = __get_PRIMASK();
    __disable_irq();
    uint8_t moved = mouse_moved;
    if (dx)
        *dx = mouse_dx;
    if (dy)
        *dy = mouse_dy;
    if (wheel)
        *wheel = mouse_wheel;
    if (buttons)
        *buttons = mouse_buttons;
    mouse_dx = mouse_dy = 0;
    mouse_wheel = 0;
    mouse_moved = 0;
    __set_PRIMASK(pm);
    return moved;
}

void usb_init(void)
{
    PM->AHBMASK.reg |= PM_AHBMASK_USB;
CLOCK_LINES
    /* PA24 D-, PA25 D+: function G (USB) */
    PORT->Group[0].PINCFG[24].reg = PORT_PINCFG_PMUXEN;
    PORT->Group[0].PINCFG[25].reg = PORT_PINCFG_PMUXEN;
    PORT->Group[0].PMUX[12].reg = PORT_PMUX_PMUXE(6) | PORT_PMUX_PMUXO(6);
    USBR->CTRLA = CTRLA_SWRST;
    while (USBR->SYNCBUSY & CTRLA_SWRST)
        ;
    /* the pads' factory calibration (NVM software calibration row) */
    uint32_t cal = *(const volatile uint32_t *)0x00806024UL;
    uint32_t transn = (cal >> 13) & 0x1F, transp = (cal >> 18) & 0x1F, trim = (cal >> 23) & 0x07;
    if (transn == 0x1F)
        transn = 5;
    if (transp == 0x1F)
        transp = 29;
    if (trim == 0x07)
        trim = 3;
    USBR->PADCAL = (uint16_t)(transp | (transn << 6) | (trim << 12));
    memset(pipe_desc, 0, sizeof(pipe_desc));
    USBR->DESCADD = (uint32_t)pipe_desc;
    USBR->CTRLA = CTRLA_MODE_HOST;
    USBR->CTRLA = CTRLA_MODE_HOST | CTRLA_ENABLE;
    while (USBR->SYNCBUSY & CTRLA_ENABLE)
        ;
    USBR->CTRLB = CTRLB_VBUSOK;                 /* 5 V on VBUS comes from outside */
    USBR->INTFLAG = 0xFFFF;
    dev_kind = USB_HOST_NONE;
    state = ST_IDLE;"""


class _Gen:
    def __init__(self, cfg, f_cpu=None):
        self.c = cfg
        self.tg = cfg["target"]
        self.f = cpu_hz(cfg)
        self.io = io_pins(self.tg)
        self.sp = sercom_plan(cfg)

    def _sercom(self, per, *texts):
        """The texts with SERCOM@ as the board's SERCOM of the peripheral."""
        n = self.sp[per][0]
        return tuple(t.replace("SERCOM@", f"SERCOM{n}") for t in texts)

    def mux(self, per, items):
        """_mux_lines() with the pins' mux letters of the peripheral's SERCOM."""
        m = self.sp[per][1]
        return _mux_lines(self.c, [(p, f, x, m[f][2]) for p, f, x in items])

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
    def _gen_lines(self, g, src, div, oe=False, standby=False, why=""):
        """GENDIV / GENCTRL of a clock generator."""
        srcname = {k: n for k, _, n in GEN_SRCS}[src]
        # the FDPLL96M: 8 (named FDPLL in Atmel's headers, DPLL96M in Microchip's)
        srcbits = "GCLK_GENCTRL_SRC(8)" if srcname == "FDPLL" else f"GCLK_GENCTRL_SRC_{srcname}"
        bits = [f"GCLK_GENCTRL_ID({g})", srcbits, "GCLK_GENCTRL_GENEN"]
        if div > 1 and div & (div - 1) == 0 and (g == 2 or div > 255):
            gdiv = div.bit_length() - 2             # 2 ^ (DIV + 1)
            bits.append("GCLK_GENCTRL_DIVSEL")
        else:
            gdiv = div if div > 1 else 0
            if div > 1 and div % 2:
                bits.append("GCLK_GENCTRL_IDC")     # 50 % duty with an odd divider
        if oe:
            bits.append("GCLK_GENCTRL_OE")
        if standby:
            bits.append("GCLK_GENCTRL_RUNSTDBY")
        hz = gen_src_hz(self.c, src) / div
        return [f"    /* GCLK{g} = {srcname} / {div} = {fmt_hz(hz)}"
                f"{': ' + why if why else ''} */",
                f"    GCLK->GENDIV.reg = GCLK_GENDIV_ID({g}) | GCLK_GENDIV_DIV({gdiv});",
                "    while (GCLK->STATUS.reg & GCLK_STATUS_SYNCBUSY)", "        ;",
                "    GCLK->GENCTRL.reg = " + " | ".join(bits) + ";",
                "    while (GCLK->STATUS.reg & GCLK_STATUS_SYNCBUSY)", "        ;"]

    def system(self, mods):
        c = self.c
        s = c["system"]
        clk = s["clock"]
        gp = gen_plan(c)
        xosc32k = clk == "dfll" or any(v[0] in ("xosc32k", "dpll") for v in gp.values())
        rtc_on = used(c, "rtc")
        h = ["void system_init(void);"]
        if s["systick"]:
            h += ["", "/* milliseconds since system_init() (SysTick) */",
                  "extern volatile uint32_t system_ms;", "uint32_t system_millis(void);",
                  "void system_delay_ms(uint32_t ms);"]
        if s["wdt"] != "off":
            h += ["", "/* the watchdog resets the chip unless this is called in time */",
                  "void system_wdt_reset(void);"]
        if s.get("reset_cause", True):
            h += ["", "/* the cause of the last reset (PM RCAUSE): SYSTEM_RESET_x bits */",
                  "extern uint8_t system_reset_flags;",
                  "#define SYSTEM_RESET_POWER_ON  0x01", "#define SYSTEM_RESET_BOD12     0x02",
                  "#define SYSTEM_RESET_BOD33     0x04", "#define SYSTEM_RESET_EXTERNAL  0x10",
                  "#define SYSTEM_RESET_WATCHDOG  0x20", "#define SYSTEM_RESET_SOFTWARE  0x40"]
        sl = dict(SLEEPS)[s.get("sleep", "idle0")]
        h += ["", "void system_reset(void);",
              f"/* sleeps until an interrupt: {sl} */", "void system_sleep(void);"]
        hdr = _header("system.h", "Clocks, SysTick, watchdog, sleep, brown-out", h)
        cc = _head("system.c", "Clocks, SysTick, watchdog, sleep, brown-out") + \
            ["#include " + INCLUDES[0], '#include "board.h"', '#include "system.h"'] + \
            [f'#include "{m}.h"' for m in mods] + [""] + _ub("includes", "") + [""]
        if s["systick"]:
            cc += ["volatile uint32_t system_ms;", ""]
        if s.get("reset_cause", True):
            cc += ["uint8_t system_reset_flags;", ""]
        cc += ["static void clock_init(void)", "{",
               "    /* GCLK back to its reset state: GCLK0 runs from OSC8M (the bootloader "
               "left", "       the DFLL running) */",
               "    GCLK->CTRL.reg = GCLK_CTRL_SWRST;",
               "    while ((GCLK->CTRL.reg & GCLK_CTRL_SWRST) && (GCLK->STATUS.reg & "
               "GCLK_STATUS_SYNCBUSY))", "        ;"]
        if xosc32k:
            cc += ["", "    /* the 32.768 kHz crystal (XOSC32K)" +
                   (", running in standby for the RTC" if rtc_on else "") + " */",
                   "    SYSCTRL->XOSC32K.reg = SYSCTRL_XOSC32K_STARTUP(6) | "
                   "SYSCTRL_XOSC32K_XTALEN | SYSCTRL_XOSC32K_EN32K" +
                   (" | SYSCTRL_XOSC32K_RUNSTDBY" if rtc_on else "") + ";",
                   "    SYSCTRL->XOSC32K.bit.ENABLE = 1;            /* a write of its own "
                   "(errata) */",
                   "    while (!(SYSCTRL->PCLKSR.reg & SYSCTRL_PCLKSR_XOSC32KRDY))", "        ;"]
        if 1 in gp:
            cc += [""] + self._gen_lines(1, "xosc32k", 1, bool(gclk_out(c, 1)), rtc_on,
                                         gp[1][2])
        if clk == "dfll":
            cc += ["    NVMCTRL->CTRLB.bit.RWS = 1;                 /* one flash wait state "
                   "at 48 MHz */",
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
                   "GCLK_GENCTRL_IDC | GCLK_GENCTRL_GENEN" +
                   (" | GCLK_GENCTRL_OE" if gclk_out(c, 0) else "") + ";",
                   "    while (GCLK->STATUS.reg & GCLK_STATUS_SYNCBUSY)", "        ;"]
        elif clk == "xosc":
            hz = s["xosc_hz"]
            gain = next((g for g, lim in enumerate((2e6, 4e6, 8e6, 16e6)) if hz <= lim), 4)
            xt = s["xosc_xtal"]
            cc += ["", f"    /* XOSC: {'a crystal at XIN / XOUT' if xt else 'a clock at XIN'}, "
                   f"{fmt_hz(hz)} */",
                   f"    NVMCTRL->CTRLB.bit.RWS = {1 if hz > 24_000_000 else 0};",
                   "    SYSCTRL->XOSC.reg = SYSCTRL_XOSC_STARTUP(6)" +
                   (f" | SYSCTRL_XOSC_GAIN({gain}) | SYSCTRL_XOSC_XTALEN" if xt else "") + ";",
                   "    SYSCTRL->XOSC.reg |= SYSCTRL_XOSC_ENABLE;",
                   "    while (!(SYSCTRL->PCLKSR.reg & SYSCTRL_PCLKSR_XOSCRDY))", "        ;",
                   "    GCLK->GENDIV.reg = GCLK_GENDIV_ID(0);",
                   "    while (GCLK->STATUS.reg & GCLK_STATUS_SYNCBUSY)", "        ;",
                   "    GCLK->GENCTRL.reg = GCLK_GENCTRL_ID(0) | GCLK_GENCTRL_SRC_XOSC | "
                   "GCLK_GENCTRL_GENEN" + (" | GCLK_GENCTRL_OE" if gclk_out(c, 0) else "") + ";",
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
                   "GCLK_GENCTRL_GENEN" + (" | GCLK_GENCTRL_OE" if gclk_out(c, 0) else "") + ";",
                   "    while (GCLK->STATUS.reg & GCLK_STATUS_SYNCBUSY)", "        ;"]
        cc += ["", "    /* CPU and bus clocks undivided */",
               "    PM->CPUSEL.reg = PM_CPUSEL_CPUDIV_DIV1;",
               "    PM->APBASEL.reg = PM_APBASEL_APBADIV_DIV1;",
               "    PM->APBBSEL.reg = PM_APBBSEL_APBBDIV_DIV1;",
               "    PM->APBCSEL.reg = PM_APBCSEL_APBCDIV_DIV1;",
               f"    SystemCoreClock = {self.f}UL;", "}", ""]
        more = sorted(g for g in gp if g != 1)
        outs = [(p, f"gclk_io{g}", []) for g in range(8) for p in gclk_out(c, g)]
        if more or outs:
            cc += ["/* the other clock generators" + (" and their outputs" if outs else "") +
                   " */", "static void gclk_init(void)", "{"]
            for g in more:
                src, div, why = gp[g]
                if src == "dpll":
                    cc += ["    /* FDPLL96M: XOSC32K x (2928 + 1 + 11 / 16) = 96 MHz; GCLK1 "
                           "clocks its lock timer */",
                           "    GCLK->CLKCTRL.reg = GCLK_CLKCTRL_ID_FDPLL32K | "
                           "GCLK_CLKCTRL_GEN_GCLK1 | GCLK_CLKCTRL_CLKEN;",
                           "    while (GCLK->STATUS.reg & GCLK_STATUS_SYNCBUSY)", "        ;",
                           "    SYSCTRL->DPLLCTRLB.reg = SYSCTRL_DPLLCTRLB_REFCLK_REF0;   "
                           "/* REF0: XOSC32K */",
                           "    SYSCTRL->DPLLRATIO.reg = SYSCTRL_DPLLRATIO_LDRFRAC(11) | "
                           "SYSCTRL_DPLLRATIO_LDR(2928);",
                           "    SYSCTRL->DPLLCTRLA.reg = SYSCTRL_DPLLCTRLA_ENABLE;",
                           "    for (uint32_t n = 1000000UL; n && !(SYSCTRL->DPLLSTATUS.reg & "
                           "SYSCTRL_DPLLSTATUS_CLKRDY); n--)",
                           "        ;                               /* locks in a few ms */"]
                if src == "xosc" and clk != "xosc":
                    cc += ["    SYSCTRL->XOSC.reg = SYSCTRL_XOSC_STARTUP(6)" +
                           (" | SYSCTRL_XOSC_XTALEN" if s["xosc_xtal"] else "") + ";",
                           "    SYSCTRL->XOSC.reg |= SYSCTRL_XOSC_ENABLE;",
                           "    while (!(SYSCTRL->PCLKSR.reg & SYSCTRL_PCLKSR_XOSCRDY))",
                           "        ;"]
                if src == "osc32k":
                    cc += ["    /* OSC32K with its factory calibration (NVM row 0x806024, "
                           "bits 38..44) */",
                           "    SYSCTRL->OSC32K.reg = SYSCTRL_OSC32K_CALIB(((*(const volatile "
                           "uint32_t *)0x00806024UL) >> 6) & 0x7F) |",
                           "                          SYSCTRL_OSC32K_STARTUP(6) | "
                           "SYSCTRL_OSC32K_EN32K | SYSCTRL_OSC32K_ENABLE;",
                           "    while (!(SYSCTRL->PCLKSR.reg & SYSCTRL_PCLKSR_OSC32KRDY))",
                           "        ;"]
                cc += self._gen_lines(g, src, div, bool(gclk_out(c, g)), g == 4 and rtc_on,
                                      why)
            if outs:
                cc += ["    /* the clock outputs GCLK_IO[n] (pin function H) */"] + \
                    _mux_lines(c, outs)
            cc += ["}", ""]
        if s["wdt"] != "off":
            per = s["wdt_period"]
            cc += ["static void wdt_init(void)", "{",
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
        bod = s.get("bod", "keep")
        if bod != "keep":
            cc += ["/* BOD33, the brown-out detector of VDDANA (the fuses' setting is replaced) "
                   "*/", "static void bod_init(void)", "{",
                   "    SYSCTRL->BOD33.reg = 0;                     /* off while it changes */",
                   "    while (!(SYSCTRL->PCLKSR.reg & SYSCTRL_PCLKSR_B33SRDY))", "        ;"]
            if bod != "off":
                bits = [f"SYSCTRL_BOD33_LEVEL({s['bod_level']})",
                        "SYSCTRL_BOD33_ACTION_RESET" if bod == "reset" else
                        "SYSCTRL_BOD33_ACTION_INTERRUPT"]
                if s.get("bod_hyst"):
                    bits.append("SYSCTRL_BOD33_HYST")
                cc += [f"    SYSCTRL->BOD33.reg = {' | '.join(bits)};",
                       "    while (!(SYSCTRL->PCLKSR.reg & SYSCTRL_PCLKSR_B33SRDY))", "        ;",
                       "    SYSCTRL->BOD33.reg |= SYSCTRL_BOD33_ENABLE;",
                       "    while (!(SYSCTRL->PCLKSR.reg & SYSCTRL_PCLKSR_B33SRDY))", "        ;"]
                if bod == "irq":
                    cc += ["    SYSCTRL->INTFLAG.reg = SYSCTRL_INTFLAG_BOD33DET;",
                           "    SYSCTRL->INTENSET.reg = SYSCTRL_INTENSET_BOD33DET;",
                           "    NVIC_EnableIRQ(SYSCTRL_IRQn);"]
            cc += ["}", ""]
            if bod == "irq":
                cc += ["void SYSCTRL_Handler(void)", "{",
                       "    if (SYSCTRL->INTFLAG.reg & SYSCTRL_INTFLAG_BOD33DET) {",
                       "        SYSCTRL->INTFLAG.reg = SYSCTRL_INTFLAG_BOD33DET;"] + \
                    _ub("brown_out", "        ") + ["    }", "}", ""]
        if s["systick"]:
            cc += ["void SysTick_Handler(void)", "{", "    system_ms++;"] + \
                _ub("systick") + ["}", "",
                                  "uint32_t system_millis(void)", "{", "    return system_ms;",
                                  "}", "",
                                  "void system_delay_ms(uint32_t ms)", "{",
                                  "    uint32_t start = system_ms;",
                                  "    while ((uint32_t)(system_ms - start) < ms)", "        ;",
                                  "}", ""]
        sleep = s.get("sleep", "idle0")
        cc += ["void system_reset(void)", "{", "    NVIC_SystemReset();", "}", "",
               "void system_sleep(void)", "{"]
        if sleep == "standby":
            cc += ["    /* the flash stays powered in sleep (errata: a wake-up from standby "
                   "can fail otherwise) */",
                   "    NVMCTRL->CTRLB.bit.SLEEPPRM = NVMCTRL_CTRLB_SLEEPPRM_DISABLED_Val;",
                   "    SCB->SCR |= SCB_SCR_SLEEPDEEP_Msk;"]
        else:
            cc += [f"    PM->SLEEP.reg = PM_SLEEP_IDLE({sleep[-1]});",
                   "    SCB->SCR &= ~SCB_SCR_SLEEPDEEP_Msk;"]
        cc += ["    __DSB();", "    __WFI();", "}", ""]
        cc += ["void system_init(void)", "{"]
        if s.get("reset_cause", True):
            cc.append("    system_reset_flags = (uint8_t)PM->RCAUSE.reg;")
        cc.append("    clock_init();")
        if more or outs:
            cc.append("    gclk_init();")
        if s["wdt"] != "off":
            cc.append("    wdt_init();")
        if bod != "keep":
            cc.append("    bod_init();")
        if s["systick"]:
            cc.append("    SysTick_Config(SYSTEM_CLOCK_HZ / 1000);    /* 1 ms */")
        cc += [f"    {m}_init();" for m in mods]
        if s.get("power_save"):
            cc += self._power_lines(mods)
        cc += _ub("system_init") + ["}", ""]
        return hdr, "\n".join(cc)

    def _power_lines(self, mods):
        """The bus clocks of the parts that are not used off."""
        c = self.c
        apbc = []
        if "evsys" in mods:
            apbc.append("PM_APBCMASK_EVSYS")
        apbc += [f"PM_APBCMASK_SERCOM{v[0]}" for v in self.sp.values()]
        apbc += [f"PM_APBCMASK_{t.upper()}" for t in TIMERS if used(c, t)]
        for m, b in (("adc", "ADC"), ("ac", "AC"), ("dac", "DAC"), ("i2s", "I2S")):
            if m in mods:
                apbc.append(f"PM_APBCMASK_{b}")
        out = ["", "    /* power: the bus clocks of the parts that are not used off */",
               "    PM->APBCMASK.reg = " + (" | ".join(apbc) if apbc else "0") + ";"]
        offb = [b for m, b in (("dma", "DMAC"), ("usb", "USB")) if m not in mods]
        if offb:
            out += ["    PM->APBBMASK.reg &= ~(" + " | ".join(f"PM_APBBMASK_{b}" for b in offb)
                    + ");",
                    "    PM->AHBMASK.reg &= ~(" + " | ".join(f"PM_AHBMASK_{b}" for b in offb)
                    + ");"]
        offa = []
        if not (func_pins(c, "extint") or func_pins(c, "evin")):
            offa.append("PM_APBAMASK_EIC")
        if not used(c, "rtc"):
            offa.append("PM_APBAMASK_RTC")
        if c["system"]["wdt"] == "off":
            offa.append("PM_APBAMASK_WDT")
        if offa:
            out.append("    PM->APBAMASK.reg &= ~(" + " | ".join(offa) + ");")
        return out

    # ── gpio and EIC ──
    def gpio(self):
        c = self.c
        ins = func_pins(c, "gpio_in")
        outs = func_pins(c, "gpio_out")
        exts = func_pins(c, "extint")
        evs = func_pins(c, "evin")
        plan = ev_plan(c)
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
        for p in exts + evs:
            n = pin_name(c, p)
            h += [f"/* {self.where(p)}: EXTINT{PINS[p][0]}" +
                  (" (an event input)" if p in evs else "") + " */",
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
        if exts or evs:
            cc += ["", "    /* external interrupts and event inputs (EIC, pin function A) */"]
            cc += _clock_lines("EIC")
            for p in exts + evs:
                pull = c["pins"][p]["pull"]
                if pull != "none":
                    g, _ = port_bit(p)
                    cc.append(f"    PORT->Group[{g}].{'OUTSET' if pull == 'up' else 'OUTCLR'}"
                              f".reg = {pin_name(c, p).upper()}_MASK;   /* pull-{pull} */")
            cc += _mux_lines(c, [(p, c["pins"][p]["func"], ["PORT_PINCFG_INEN"] +
                                  (["PORT_PINCFG_PULLEN"] if c["pins"][p]["pull"] != "none"
                                   else [])) for p in exts + evs])
            conf = {0: 0, 1: 0}
            mask = 0
            for p in exts + evs:
                e = PINS[p][0]
                sense = dict((v, n) for v, _, n in SENSES)[c["pins"][p]["sense"]]
                nib = sense | (8 if c["pins"][p]["filter"] else 0)
                conf[e // 8] |= nib << (4 * (e % 8))
                if p in exts:
                    mask |= 1 << e
            for k in (0, 1):
                if conf[k]:
                    desc = ", ".join(
                        f"EXTINT{PINS[p][0]} {c['pins'][p]['sense']}" +
                        (" filtered" if c["pins"][p]["filter"] else "")
                        for p in exts + evs if PINS[p][0] // 8 == k)
                    cc.append(f"    EIC->CONFIG[{k}].reg = 0x{conf[k]:08X}UL;   /* {desc} */")
            eo = sorted({PINS[p][0] for p in exts + evs
                         if ev_gen_used(c, f"EIC_EXTINT_{PINS[p][0]}", plan)})
            if eo:
                cc.append(f"    EIC->EVCTRL.reg = 0x{sum(1 << e for e in eo):05X}UL;   /* event "
                          "outputs: " + ", ".join(f"EXTINT{e}" for e in eo) + " */")
            if mask:
                cc += [f"    EIC->INTFLAG.reg = 0x{mask:04X}UL;",
                       f"    EIC->INTENSET.reg = 0x{mask:04X}UL;",
                       "    NVIC_EnableIRQ(EIC_IRQn);"]
            cc += ["    EIC->CTRL.reg = EIC_CTRL_ENABLE;",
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
        de = func_pins(c, "uart_de")
        de = de[0] if de and tx else None
        flow = "uart_rts" in fs or "uart_cts" in fs
        h = ["void uart_init(void);"]
        if tx:
            h += ["void uart_putc(char c);", "void uart_puts(const char *s);",
                  "void uart_write(const uint8_t *data, uint16_t len);"]
        if rx:
            h += ["/* the next byte (waits for it) */", "uint8_t uart_getc(void);",
                  "/* the number of bytes that wait */", "uint16_t uart_available(void);",
                  "/* the next byte or -1 when none waits */", "int16_t uart_read(void);"]
        hdr = _header("uart.h", f"UART on SERCOM@ ({pins_text(c, 'uart')}), "
                                f"{u['baud']} baud" + (", RTS / CTS flow control" if flow else "")
                      + (f", RS-485 (DE {de})" if de else ""), h)
        cc = _head("uart.c", "UART on SERCOM@") + \
            ["#include " + INCLUDES[0]] + (["#include <stdio.h>", "#include <sys/stat.h>"]
                                           if stdio else []) + \
            ['#include "uart.h"', ""] + _ub("includes", "") + [""]
        if de:
            dg, db = port_bit(de)
            cc += [f"/* RS-485: the driver enable {de} ({pin_name(c, de)}) is high while the "
                   "UART sends */", f"#define DE_HIGH() (PORT->Group[{dg}].OUTSET.reg = 1UL << "
                   f"{db})", f"#define DE_LOW() (PORT->Group[{dg}].OUTCLR.reg = 1UL << {db})", ""]
        txc = ["    if ((SERCOM@->USART.INTENSET.reg & SERCOM_USART_INTENSET_TXC) &&",
               "            (SERCOM@->USART.INTFLAG.reg & SERCOM_USART_INTFLAG_TXC)) {",
               "        SERCOM@->USART.INTENCLR.reg = SERCOM_USART_INTENCLR_TXC;",
               "        DE_LOW();                   /* the last byte is out */",
               "    }"] if de else []
        if de and not irq:
            cc += ["void SERCOM@_Handler(void)", "{"] + txc + ["}", ""]
        if irq:
            n = u["rx_buf"]
            cc += [f"#define UART_RX_SIZE {n}", "static volatile uint8_t rx_buf[UART_RX_SIZE];",
                   "static volatile uint16_t rx_head, rx_tail;", "",
                   "void SERCOM@_Handler(void)", "{"] + txc
            cc += ["    if (SERCOM@->USART.INTFLAG.reg & SERCOM_USART_INTFLAG_RXC) {",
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
                 "SERCOM_USART_CTRLA_RXPO({})".format(self.sp["uart"][2][0]),
                 "SERCOM_USART_CTRLA_TXPO({})".format(self.sp["uart"][2][1])]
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
        for f in ("uart_rts", "uart_cts"):
            if f in fs:
                items.append((fs[f], f, ["PORT_PINCFG_INEN"] if f == "uart_cts" else []))
        if rx:
            items.append((fs["uart_rx"], "uart_rx", ["PORT_PINCFG_PULLEN"] if u["rx_pull"]
                          else []))
        cc += ["void uart_init(void)", "{"] + \
            _clock_lines("SERCOM@_CORE", ("APBCMASK", "PM_APBCMASK_SERCOM@"))
        if rx and u["rx_pull"]:
            g, _ = port_bit(fs["uart_rx"])
            cc.append(f"    PORT->Group[{g}].OUTSET.reg = 1UL << {port_bit(fs['uart_rx'])[1]};"
                      "   /* RX: pull-up while nothing drives it */")
        cc += self.mux("uart", items)
        if de:
            dg, db = port_bit(de)
            cc += ["    DE_LOW();", f"    PORT->Group[{dg}].DIRSET.reg = 1UL << {db};   /* {de}: "
                   "RS-485 DE */"]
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
                   "SERCOM_USART_INTENSET_ERROR;"]
        if irq or de:
            cc += ["    NVIC_EnableIRQ(SERCOM@_IRQn);"]
        cc += ["    SERCOM@->USART.CTRLA.reg |= SERCOM_USART_CTRLA_ENABLE;",
               "    while (SERCOM@->USART.SYNCBUSY.bit.ENABLE)", "        ;"]
        if stdio:
            cc += ["    setvbuf(stdout, NULL, _IONBF, 0);     /* printf() sends at once */"]
        cc += _ub("uart_init") + ["}", ""]
        if tx:
            cc += ["void uart_putc(char c)", "{"] + (["    DE_HIGH();"] if de else []) + \
                  ["    while (!(SERCOM@->USART.INTFLAG.reg & SERCOM_USART_INTFLAG_DRE))",
                   "        ;", "    SERCOM@->USART.DATA.reg = (uint8_t)c;"] + \
                  (["    SERCOM@->USART.INTFLAG.reg = SERCOM_USART_INTFLAG_TXC;   /* the "
                    "previous byte's */",
                    "    SERCOM@->USART.INTENSET.reg = SERCOM_USART_INTENSET_TXC;"] if de else []) + \
                  ["}", "",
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
            cc += _newlib_lines("uart_putc", "uart_getc", rx)
        cc += _ub("functions", "") + [""]
        return self._sercom("uart", hdr, "\n".join(cc))

    # ── SPI (the board's SPI) ──
    def spi(self):
        if spi_slave(self.c):
            return self.spi_client()
        c = self.c
        s = c["spi"]
        fs = funcs_of(c, "spi")
        reg, real = spi_baud(self.f, s["freq"])
        h = ["void spi_init(void);", "/* sends a byte and returns the one received */",
             "uint8_t spi_transfer(uint8_t b);",
             "/* len bytes: tx (NULL: 0xFF) out, rx (NULL: dropped) in */",
             "void spi_transfer_buf(const uint8_t *tx, uint8_t *rx, uint16_t len);"]
        hdr = _header("spi.h", f"SPI master on SERCOM@ ({pins_text(c, 'spi')}), "
                               f"mode {s['mode']}", h)
        dopo, dipo = self.sp["spi"][2]
        ctrla = ["SERCOM_SPI_CTRLA_MODE_SPI_MASTER", f"SERCOM_SPI_CTRLA_DOPO({dopo})",
                 f"SERCOM_SPI_CTRLA_DIPO({dipo})"]
        if s["mode"] in (2, 3):
            ctrla.append("SERCOM_SPI_CTRLA_CPOL")
        if s["mode"] in (1, 3):
            ctrla.append("SERCOM_SPI_CTRLA_CPHA")
        if s["order"] == "lsb":
            ctrla.append("SERCOM_SPI_CTRLA_DORD")
        items = [(fs[f], f, ["PORT_PINCFG_INEN"] if f == "spi_miso" else [])
                 for f in ("spi_mosi", "spi_sck", "spi_miso", "spi_ss") if f in fs]
        ctrlb = "SERCOM_SPI_CTRLB_CHSIZE(0) | SERCOM_SPI_CTRLB_RXEN" + (
            " | SERCOM_SPI_CTRLB_MSSEN" if "spi_ss" in fs else "")
        cc = _head("spi.c", "SPI master on SERCOM@",
                   ("Chip selects: GPIO outputs with a name (gpio.h), low while selected.",)) + \
            ["#include " + INCLUDES[0], '#include "spi.h"', ""] + _ub("includes", "") + [""]
        cc += ["void spi_init(void)", "{"] + \
            _clock_lines("SERCOM@_CORE", ("APBCMASK", "PM_APBCMASK_SERCOM@")) + \
            self.mux("spi", items) + \
            ["    SERCOM@->SPI.CTRLA.reg = SERCOM_SPI_CTRLA_SWRST;",
             "    while (SERCOM@->SPI.SYNCBUSY.bit.SWRST)", "        ;",
             "    SERCOM@->SPI.CTRLA.reg = " + " | ".join(ctrla) + ";",
             f"    SERCOM@->SPI.CTRLB.reg = {ctrlb};" + (
                 "   /* SS: low during each byte (hardware) */" if "spi_ss" in fs else ""),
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
        if i2c_slave(self.c):
            return self.i2c_client()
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
        hdr = _header("i2c.h", f"I2C master on SERCOM@ ({pins_text(c, 'i2c')}), "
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
            self.mux("i2c", items) + \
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

    def _spi_ctrla(self, s, mode):
        dopo, dipo = self.sp["spi"][2]
        ctrla = [mode, f"SERCOM_SPI_CTRLA_DOPO({dopo})", f"SERCOM_SPI_CTRLA_DIPO({dipo})"]
        if s["mode"] in (2, 3):
            ctrla.append("SERCOM_SPI_CTRLA_CPOL")
        if s["mode"] in (1, 3):
            ctrla.append("SERCOM_SPI_CTRLA_CPHA")
        if s["order"] == "lsb":
            ctrla.append("SERCOM_SPI_CTRLA_DORD")
        return ctrla

    def spi_client(self):
        """SPI client (slave): the host's bytes go into a buffer, the reply is sent back."""
        c = self.c
        s = c["spi"]
        fs = funcs_of(c, "spi")
        n = s["buf"]
        h = ["void spi_init(void);",
             "/* the reply of the next transfers (copied; the rest is sent as 0xFF) */",
             "void spi_set_reply(const uint8_t *data, uint16_t len);",
             "/* the number of bytes of the last transfer (0: none since the last read) */",
             "uint16_t spi_available(void);",
             "/* copies the last transfer's bytes (at most max), returns their number */",
             "uint16_t spi_read(uint8_t *data, uint16_t max);"]
        hdr = _header("spi.h", f"SPI client on SERCOM@ ({pins_text(c, 'spi')}), "
                               f"mode {s['mode']}", h)
        items = [(fs[f], f, ["PORT_PINCFG_INEN"] if f != "spi_miso" else [])
                 for f in ("spi_mosi", "spi_sck", "spi_miso", "spi_ss") if f in fs]
        ctrla = self._spi_ctrla(s, "SERCOM_SPI_CTRLA_MODE_SPI_SLAVE")
        cc = _head("spi.c", "SPI client on SERCOM@",
                   ("A transfer lasts while SS is low; when SS goes high the received bytes "
                    "can be read.",)) + \
            ["#include " + INCLUDES[0], "#include <string.h>", '#include "spi.h"', ""] + \
            _ub("includes", "") + [""]
        cc += [f"#define SPI_BUF_SIZE {n}",
               "static uint8_t rx_buf[SPI_BUF_SIZE], done_buf[SPI_BUF_SIZE];",
               "static uint8_t tx_buf[SPI_BUF_SIZE];",
               "static volatile uint16_t rx_pos, tx_pos, tx_len, done_len;", "",
               "static void spi_next_tx(void)", "{",
               "    SERCOM@->SPI.DATA.reg = tx_pos < tx_len ? tx_buf[tx_pos] : 0xFF;",
               "    tx_pos++;", "}", "",
               "void SERCOM@_Handler(void)", "{",
               "    uint8_t flags = SERCOM@->SPI.INTFLAG.reg;",
               "    if (flags & SERCOM_SPI_INTFLAG_RXC) {",
               "        uint8_t b = (uint8_t)SERCOM@->SPI.DATA.reg;",
               "        if (rx_pos < SPI_BUF_SIZE)", "            rx_buf[rx_pos++] = b;",
               "        spi_next_tx();", "    }",
               "    if (flags & SERCOM_SPI_INTFLAG_TXC) {     /* SS went high: the end */",
               "        SERCOM@->SPI.INTFLAG.reg = SERCOM_SPI_INTFLAG_TXC;",
               "        memcpy(done_buf, rx_buf, rx_pos);", "        done_len = rx_pos;",
               "        rx_pos = 0;", "        tx_pos = 0;",
               "        spi_next_tx();                  /* preloaded for the next transfer */"] + \
            _ub("spi_done", "        ") + \
            ["    }",
             "    if (flags & SERCOM_SPI_INTFLAG_ERROR) {",
             "        SERCOM@->SPI.INTFLAG.reg = SERCOM_SPI_INTFLAG_ERROR;",
             "        SERCOM@->SPI.STATUS.reg = SERCOM@->SPI.STATUS.reg;   /* overflow */",
             "    }", "}", ""]
        cc += ["void spi_init(void)", "{"] + \
            _clock_lines("SERCOM@_CORE", ("APBCMASK", "PM_APBCMASK_SERCOM@")) + \
            self.mux("spi", items) + \
            ["    SERCOM@->SPI.CTRLA.reg = SERCOM_SPI_CTRLA_SWRST;",
             "    while (SERCOM@->SPI.SYNCBUSY.bit.SWRST)", "        ;",
             "    SERCOM@->SPI.CTRLA.reg = " + " | ".join(ctrla) + ";",
             "    SERCOM@->SPI.CTRLB.reg = SERCOM_SPI_CTRLB_CHSIZE(0) | SERCOM_SPI_CTRLB_RXEN |",
             "                             SERCOM_SPI_CTRLB_PLOADEN;",
             "    while (SERCOM@->SPI.SYNCBUSY.bit.CTRLB)", "        ;",
             "    SERCOM@->SPI.INTENSET.reg = SERCOM_SPI_INTENSET_RXC | SERCOM_SPI_INTENSET_TXC |",
             "                                SERCOM_SPI_INTENSET_ERROR;",
             "    NVIC_EnableIRQ(SERCOM@_IRQn);",
             "    SERCOM@->SPI.CTRLA.reg |= SERCOM_SPI_CTRLA_ENABLE;",
             "    while (SERCOM@->SPI.SYNCBUSY.bit.ENABLE)", "        ;",
             "    spi_next_tx();"] + _ub("spi_init") + ["}", ""]
        cc += ["void spi_set_reply(const uint8_t *data, uint16_t len)", "{",
               "    if (len > SPI_BUF_SIZE)", "        len = SPI_BUF_SIZE;",
               "    NVIC_DisableIRQ(SERCOM@_IRQn);", "    memcpy(tx_buf, data, len);",
               "    tx_len = len;", "    NVIC_EnableIRQ(SERCOM@_IRQn);", "}", "",
               "uint16_t spi_available(void)", "{", "    return done_len;", "}", "",
               "uint16_t spi_read(uint8_t *data, uint16_t max)", "{",
               "    NVIC_DisableIRQ(SERCOM@_IRQn);",
               "    uint16_t n = done_len < max ? done_len : max;",
               "    memcpy(data, done_buf, n);", "    done_len = 0;",
               "    NVIC_EnableIRQ(SERCOM@_IRQn);", "    return n;", "}", ""] + \
            _ub("functions", "") + [""]
        return self._sercom("spi", hdr, "\n".join(cc))

    def i2c_client(self):
        """I2C client (slave) at an address with a file of registers: a write sets the
        register number, then data; a read goes on from that register."""
        c = self.c
        s = c["i2c"]
        fs = funcs_of(c, "i2c")
        n = s["regs"]
        h = [f"#define I2C_ADDRESS 0x{s['address']:02X}",
             f"#define I2C_REG_COUNT {n}",
             "/* the register file the host reads and writes */",
             "extern volatile uint8_t i2c_regs[I2C_REG_COUNT];",
             "/* set when the host wrote a register (clear it yourself) */",
             "extern volatile uint8_t i2c_written;",
             "void i2c_init(void);"]
        hdr = _header("i2c.h", f"I2C client on SERCOM@ ({pins_text(c, 'i2c')}), address "
                               f"0x{s['address']:02X}", h)
        cc = _head("i2c.c", "I2C client on SERCOM@",
                   ("The host writes the register number first, then data; a read starts at "
                    "that register.",)) + \
            ["#include " + INCLUDES[0], '#include "i2c.h"', ""] + _ub("includes", "") + [""]
        cc += ["volatile uint8_t i2c_regs[I2C_REG_COUNT];", "volatile uint8_t i2c_written;",
               "static uint8_t reg_ptr, first;", "",
               "void SERCOM@_Handler(void)", "{",
               "    uint8_t flags = SERCOM@->I2CS.INTFLAG.reg;",
               "    if (flags & SERCOM_I2CS_INTFLAG_AMATCH) {     /* our address */",
               "        first = 1;",
               "        SERCOM@->I2CS.INTFLAG.reg = SERCOM_I2CS_INTFLAG_AMATCH;   /* ACK */",
               "    }",
               "    if (flags & SERCOM_I2CS_INTFLAG_DRDY) {",
               "        if (SERCOM@->I2CS.STATUS.reg & SERCOM_I2CS_STATUS_DIR) {   /* host reads */",
               "            SERCOM@->I2CS.DATA.reg = i2c_regs[reg_ptr % I2C_REG_COUNT];",
               "            reg_ptr++;",
               "        } else {",
               "            uint8_t b = (uint8_t)SERCOM@->I2CS.DATA.reg;",
               "            if (first) {", "                reg_ptr = b;",
               "                first = 0;", "            } else {",
               "                i2c_regs[reg_ptr % I2C_REG_COUNT] = b;",
               "                reg_ptr++;", "                i2c_written = 1;",
               "            }",
               "            SERCOM@->I2CS.CTRLB.reg = SERCOM_I2CS_CTRLB_SMEN | "
               "SERCOM_I2CS_CTRLB_CMD(3);   /* ACK */",
               "        }",
               "    }",
               "    if (flags & SERCOM_I2CS_INTFLAG_PREC) {       /* stop */",
               "        SERCOM@->I2CS.INTFLAG.reg = SERCOM_I2CS_INTFLAG_PREC;"] + \
            _ub("i2c_stop", "        ") + \
            ["    }",
             "    if (flags & SERCOM_I2CS_INTFLAG_ERROR)",
             "        SERCOM@->I2CS.INTFLAG.reg = SERCOM_I2CS_INTFLAG_ERROR;", "}", ""]
        items = [(fs[f], f, []) for f in ("sda", "scl") if f in fs]
        cc += ["void i2c_init(void)", "{"] + \
            _clock_lines("SERCOM@_CORE", ("APBCMASK", "PM_APBCMASK_SERCOM@")) + \
            self.mux("i2c", items) + \
            ["    SERCOM@->I2CS.CTRLA.reg = SERCOM_I2CS_CTRLA_SWRST;",
             "    while (SERCOM@->I2CS.SYNCBUSY.bit.SWRST)", "        ;",
             "    SERCOM@->I2CS.CTRLA.reg = SERCOM_I2CS_CTRLA_MODE_I2C_SLAVE;",
             "    SERCOM@->I2CS.CTRLB.reg = SERCOM_I2CS_CTRLB_SMEN;   /* ACK by itself */",
             "    SERCOM@->I2CS.ADDR.reg = SERCOM_I2CS_ADDR_ADDR(I2C_ADDRESS);",
             "    SERCOM@->I2CS.INTENSET.reg = SERCOM_I2CS_INTENSET_AMATCH | "
             "SERCOM_I2CS_INTENSET_DRDY |",
             "                                 SERCOM_I2CS_INTENSET_PREC | "
             "SERCOM_I2CS_INTENSET_ERROR;",
             "    NVIC_EnableIRQ(SERCOM@_IRQn);",
             "    SERCOM@->I2CS.CTRLA.reg |= SERCOM_I2CS_CTRLA_ENABLE;",
             "    while (SERCOM@->I2CS.SYNCBUSY.bit.ENABLE)", "        ;"] + \
            _ub("i2c_init") + ["}", ""] + _ub("functions", "") + [""]
        return self._sercom("i2c", hdr, "\n".join(cc))

    # ── timers ──
    def _apb_gclk(self, t):
        gid = {"tcc0": "TCC0_TCC1", "tcc1": "TCC0_TCC1", "tcc2": "TCC2_TC3", "tc3": "TCC2_TC3",
               "tc4": "TC4_TC5", "tc5": "TC4_TC5"}[t]
        return gid, ("APBCMASK", f"PM_APBCMASK_{t.upper()}")

    def timer(self):
        c = self.c
        ts = [t for t in TIMERS if used(c, t)]
        plan = ev_plan(c)
        h = ["void timer_init(void);", ""]
        cc = _head("timer.c", "TCC and TC timers") + \
            ["#include " + INCLUDES[0], '#include "timer.h"', ""] + _ub("includes", "") + [""]
        init = ["void timer_init(void)", "{"]
        for t in ts:
            T = t.upper()
            tc = c[t]
            tcc = t.startswith("tcc")
            fclk = timer_clock(c, t, self.f)
            hz = timer_freq(c, t, self.f)
            cap = tc["mode"] == "capture"
            chans = [] if cap else timer_duty_channels(c, t)
            mode_text = dict(timer_modes(t))[tc["mode"]]
            h += [f"/* {T}: {mode_text}, {fclk} / {tc['presc']}"
                  + ("" if cap else f", period {tc['period']}: {fmt_hz(hz)}") + " */",
                  f"#define {T}_PERIOD {tc['period']}UL", f"#define {T}_CLOCK_HZ {fclk}UL"]
            for ch, ps in chans:
                h.append(f"/* {T} channel {ch}: " + ", ".join(self.where(p) for p in ps) + " */")
            h += [f"void {t}_init(void);", f"void {t}_start(void);", f"void {t}_stop(void);"]
            if tcc:
                h += ["/* the compare value of a channel (0 .. PER: the duty cycle), taken at "
                      "the next period */",
                      f"void {t}_set_duty(uint8_t channel, uint32_t value);",
                      f"void {t}_set_period(uint32_t period);"]
            else:
                h += ["/* PWM: CC1 (0 .. CC0, the duty cycle); CC0 is the period */",
                      f"void {t}_set_duty(uint16_t value);",
                      f"void {t}_set_period(uint16_t period);"]
            if tc.get("oneshot"):
                h += ["/* one-shot: the timer stops at the end of each period; this starts "
                      "the next one */", f"void {t}_retrigger(void);"]
            if cap:
                h += [f"/* capture ({tc_evact(c, t) if not tcc else tcc_evacts(c, t)[1]}): the "
                      f"last period and pulse width in {T} clocks ({T}_CLOCK_HZ / "
                      f"{tc['presc']}) */",
                      f"extern volatile uint32_t {t}_cap_period, {t}_cap_width;",
                      "/* set at each new pair (clear it yourself) */",
                      f"extern volatile uint8_t {t}_cap_new;"]
            fault = tcc and tc.get("fault", "off") != "off"
            if fault:
                h += [f"/* the fault ({'non-recoverable' if tc['fault'] == 'nonrec' else 'recoverable'}"
                      "): set when it happened; clear it with the function */",
                      f"extern volatile uint8_t {t}_faulted;", f"void {t}_fault_clear(void);"]
            if tcc and t in TCC_PATT:
                h += ["/* pattern generation: the outputs with a bit in enable take the bit "
                      "of value (from the next period) */",
                      f"void {t}_pattern(uint8_t enable, uint8_t value);"]
            h.append("")
            init.append(f"    {t}_init();")
            items = [(p, c["pins"][p]["func"], []) for p in pins_of(c, t)]
            gid, apb = self._apb_gclk(t)
            gen = 3 if tc.get("clk") == "dpll" else 0
            presc = f"PRESCALER_DIV{tc['presc']}"
            evc = []                  # EVCTRL bits
            if cap:
                cc += [f"volatile uint32_t {t}_cap_period, {t}_cap_width;",
                       f"volatile uint8_t {t}_cap_new;", ""]
            if fault:
                cc += [f"volatile uint8_t {t}_faulted;", ""]
            if tcc:
                wave = {"pwm": "NPWM", "pwm_dual": "DSBOTTOM", "timer": "NFRQ",
                        "capture": "NFRQ"}[tc["mode"]]
                a0, a1 = tcc_evacts(c, t)
                ev0_on = ev_user_channel(c, f"{T}_EV_0", plan) is not None
                ev1_on = ev_user_channel(c, f"{T}_EV_1", plan) is not None
                if a0 != "off":
                    evc.append(f"TCC_EVCTRL_EVACT0_{a0.upper()}")
                    if ev0_on:
                        evc.append("TCC_EVCTRL_TCEI0")
                if a1 != "off":
                    evc.append(f"TCC_EVCTRL_EVACT1_{a1.upper()}")
                    if ev1_on:
                        evc.append("TCC_EVCTRL_TCEI1")
                for k, bit in (("OVF", "OVFEO"), ("TRG", "TRGEO"), ("CNT", "CNTEO")):
                    if ev_gen_used(c, f"{T}_{k}", plan):
                        evc.append(f"TCC_EVCTRL_{bit}")
                cpten = []
                if cap:
                    cpten += [0, 1]
                for k in range(TCC_CC[t]):
                    if ev_gen_used(c, f"{T}_MC_{k}", plan):
                        evc.append(f"TCC_EVCTRL_MCEO{k}")
                    mcei = ev_user_channel(c, f"{T}_MC_{k}", plan) is not None
                    if mcei:
                        evc.append(f"TCC_EVCTRL_MCEI{k}")
                        if tc["mc_capture"][k] and not (k == 0 and tc.get("fault") == "rec"):
                            cpten.append(k)
                cpten = sorted(set(cpten))
                ints = []
                if tc["irq"]:
                    ints.append(("OVF", [f"        {T}->INTFLAG.reg = TCC_INTFLAG_OVF;"] +
                                 _ub(f"{t}_overflow", "        ")))
                if cap:
                    p_, w_ = (0, 1) if a1 == "ppw" else (1, 0)
                    ints.append(("MC1", [f"        {t}_cap_period = {T}->CC[{p_}].reg;   "
                                         "/* reading clears the flags */",
                                         f"        {t}_cap_width = {T}->CC[{w_}].reg;",
                                         f"        {t}_cap_new = 1;"] +
                                 _ub(f"{t}_capture", "        ")))
                if fault:
                    fl = "FAULT0" if tc["fault"] == "nonrec" else "FAULTA"
                    ints.append((fl, [f"        {T}->INTFLAG.reg = TCC_INTFLAG_{fl};",
                                      f"        {t}_faulted = 1;"] +
                                 _ub(f"{t}_fault", "        ")))
                if ints:
                    cc += [f"void {T}_Handler(void)", "{"]
                    for flag, body in ints:
                        cc += [f"    if ({T}->INTFLAG.reg & TCC_INTFLAG_{flag}) {{"] + body + \
                              ["    }"]
                    cc += ["}", ""]
                ctrla = [f"TCC_CTRLA_{presc}", "TCC_CTRLA_PRESCSYNC_PRESC"] + \
                    [f"TCC_CTRLA_CPTEN{k}" for k in cpten]
                cc += [f"void {t}_init(void)", "{"] + _clock_lines(gid, apb, gen=gen) + \
                    _mux_lines(c, items) + \
                    [f"    {T}->CTRLA.reg = TCC_CTRLA_SWRST;",
                     f"    while ({T}->SYNCBUSY.bit.SWRST)", "        ;",
                     f"    {T}->CTRLA.reg = " + " | ".join(ctrla) + ";",
                     f"    {T}->WAVE.reg = TCC_WAVE_WAVEGEN_{wave};",
                     f"    while ({T}->SYNCBUSY.bit.WAVE)", "        ;",
                     f"    {T}->PER.reg = {T}_PERIOD;",
                     f"    while ({T}->SYNCBUSY.bit.PER)", "        ;"]
                for ch in range(TCC_CC[t]):
                    if tc["mode"] in ("timer", "capture") or ch not in dict(chans):
                        continue
                    v = round(tc["period"] * tc["duty"][ch] / 100)
                    cc += [f"    {T}->CC[{ch}].reg = {v}UL;   /* {tc['duty'][ch]} % */",
                           f"    while ({T}->SYNCBUSY.reg & TCC_SYNCBUSY_CC{ch})", "        ;"]
                if t in TCC_DTI and any(tc["dt"]):
                    bits = [f"TCC_WEXCTRL_DTIEN{k}" for k in range(4) if tc["dt"][k]]
                    cc += ["    /* dead time: channel k drives WO[k] (low side) and WO[k+4] "
                           "(high side) */",
                           f"    {T}->WEXCTRL.reg = TCC_WEXCTRL_OTMX(0) | " + " | ".join(bits) +
                           f" |\n                     TCC_WEXCTRL_DTLS({tc['dtls']}) | "
                           f"TCC_WEXCTRL_DTHS({tc['dths']});   /* "
                           f"{tc['dtls']} / {tc['dths']} clocks */"]
                if fault and tc["fault"] == "nonrec":
                    lv = 0xFF if tc["fault_level"] else 0
                    cc += ["    /* non-recoverable fault (event input 0): all outputs go to the "
                           f"{'high' if lv else 'low'} level */",
                           f"    {T}->DRVCTRL.reg = 0x000000FFUL | (0x{lv:02X}UL << 8);   "
                           "/* NRE0..7, NRV0..7 */"]
                elif fault:
                    cc += ["    /* recoverable fault A (event input MC0): the timer halts while "
                           "it is active */",
                           f"    {T}->FCTRLA.reg = TCC_FCTRLA_SRC_"
                           f"{'INVERT' if tc['fault_inv'] else 'ENABLE'} | TCC_FCTRLA_HALT_HW |"
                           " TCC_FCTRLA_RESTART;"]
                if evc:
                    cc += [f"    {T}->EVCTRL.reg = " + " |\n                    ".join(evc) +
                           ";"]
                if tc.get("oneshot"):
                    cc += [f"    {T}->CTRLBSET.reg = TCC_CTRLBSET_ONESHOT;",
                           f"    while ({T}->SYNCBUSY.bit.CTRLB)", "        ;"]
                if ints:
                    cc += [f"    {T}->INTENSET.reg = " +
                           " | ".join(f"TCC_INTENSET_{f}" for f, _ in ints) + ";",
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
                if tc.get("oneshot"):
                    cc += [f"void {t}_retrigger(void)", "{",
                           f"    {T}->CTRLBSET.reg = TCC_CTRLBSET_CMD_RETRIGGER;",
                           f"    while ({T}->SYNCBUSY.bit.CTRLB)", "        ;", "}", ""]
                if fault:
                    cc += [f"void {t}_fault_clear(void)", "{",
                           f"    {T}->STATUS.reg = TCC_STATUS_FAULT0 | TCC_STATUS_FAULT1 | "
                           "TCC_STATUS_FAULTA |",
                           "                     TCC_STATUS_FAULTB;   /* when the input is no "
                           "longer active */",
                           f"    {t}_faulted = 0;", "}", ""]
                if t in TCC_PATT:
                    cc += [f"void {t}_pattern(uint8_t enable, uint8_t value)", "{",
                           f"    while ({T}->SYNCBUSY.bit.PATTB)", "        ;",
                           f"    {T}->PATTB.reg = (uint16_t)(enable | ((uint16_t)value << 8));"
                           "   /* PGEB0..7, PGVB0..7 */", "}", ""]
            else:
                wave = {"pwm": "MPWM", "frq": "MFRQ", "timer": "MFRQ",
                        "capture": "NFRQ"}[tc["mode"]]
                r = f"{T}->COUNT16"
                act = tc_evact(c, t, plan)
                if act != "off":
                    evc.append(f"TC_EVCTRL_EVACT_{act.upper()}")
                    if ev_user_channel(c, f"{T}_EVU", plan) is not None:
                        evc.append("TC_EVCTRL_TCEI")
                if ev_gen_used(c, f"{T}_OVF", plan):
                    evc.append("TC_EVCTRL_OVFEO")
                for k in range(2):
                    if ev_gen_used(c, f"{T}_MC_{k}", plan):
                        evc.append(f"TC_EVCTRL_MCEO{k}")
                ints = []
                if tc["irq"] and not cap:
                    ints.append(("MC0", [f"        {r}.INTFLAG.reg = TC_INTFLAG_MC0;"] +
                                 _ub(f"{t}_period", "        ")))
                if cap:
                    p_, w_ = (0, 1) if act == "ppw" else (1, 0)
                    ints.append(("MC1", [f"        {t}_cap_period = {r}.CC[{p_}].reg;   "
                                         "/* reading clears the flags */",
                                         f"        {t}_cap_width = {r}.CC[{w_}].reg;",
                                         f"        {t}_cap_new = 1;"] +
                                 _ub(f"{t}_capture", "        ")))
                if ints:
                    cc += [f"void {T}_Handler(void)", "{"]
                    for flag, body in ints:
                        cc += [f"    if ({r}.INTFLAG.reg & TC_INTFLAG_{flag}) {{"] + body + \
                              ["    }"]
                    cc += ["}", ""]
                duty = round((tc["period"] + 1) * tc["duty"][1] / 100)
                cc += [f"void {t}_init(void)", "{"] + _clock_lines(gid, apb, gen=gen) + \
                    _mux_lines(c, items) + \
                    [f"    {r}.CTRLA.reg = TC_CTRLA_SWRST;",
                     f"    while ({r}.CTRLA.bit.SWRST)", "        ;",
                     f"    {r}.CTRLA.reg = TC_CTRLA_MODE_COUNT16 | TC_CTRLA_WAVEGEN_{wave} |",
                     f"                    TC_CTRLA_{presc} | TC_CTRLA_PRESCSYNC_PRESC;",
                     f"    while ({r}.STATUS.bit.SYNCBUSY)", "        ;"]
                if not cap:
                    cc += [f"    {r}.CC[0].reg = {T}_PERIOD;",
                           f"    while ({r}.STATUS.bit.SYNCBUSY)", "        ;"]
                if tc["mode"] == "pwm":
                    cc += [f"    {r}.CC[1].reg = {duty};   /* {tc['duty'][1]} % */",
                           f"    while ({r}.STATUS.bit.SYNCBUSY)", "        ;"]
                if cap:
                    cc += [f"    {r}.CTRLC.reg = TC_CTRLC_CPTEN0 | TC_CTRLC_CPTEN1;",
                           f"    while ({r}.STATUS.bit.SYNCBUSY)", "        ;"]
                if evc:
                    cc += [f"    {r}.EVCTRL.reg = " + " | ".join(evc) + ";"]
                if tc.get("oneshot"):
                    cc += [f"    {r}.CTRLBSET.reg = TC_CTRLBSET_ONESHOT;",
                           f"    while ({r}.STATUS.bit.SYNCBUSY)", "        ;"]
                if ints:
                    cc += [f"    {r}.INTENSET.reg = " +
                           " | ".join(f"TC_INTENSET_{f}" for f, _ in ints) + ";",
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
                if tc.get("oneshot"):
                    cc += [f"void {t}_retrigger(void)", "{",
                           f"    {r}.CTRLBSET.reg = TC_CTRLBSET_CMD_RETRIGGER;",
                           f"    while ({r}.STATUS.bit.SYNCBUSY)", "        ;", "}", ""]
        init += _ub("timer_init") + ["}", ""]
        cc += init + _ub("functions", "") + [""]
        hdr = _header("timer.h", "TCC and TC timers", h)
        return hdr, "\n".join(cc)

    # ── ADC ──
    def adc(self):
        c = self.c
        a = c["adc"]
        plan = ev_plan(c)
        refsel = {k: r for k, _, r, _ in ADC_REFS}[a["ref"]]
        gain = adc_gain(c)
        div = adc_div(self.f)
        chans = adc_channels(c)
        pins = func_pins(c, "ain")
        neg = adc_diff(c)
        ressel, nsamp, adj = adc_sampling(c)
        bits = a["res"]
        full = adc_vref_mv(c)
        first = next((ch for n, ch in chans if n == a.get("chan")), chans[0][1] if pins else 0x19)
        start_ev = ev_user_channel(c, "ADC_START", plan) is not None
        sync_ev = ev_user_channel(c, "ADC_SYNC", plan) is not None
        auto = a.get("freerun") or start_ev
        irq = a.get("irq") or auto
        win = a.get("win", "off")
        winmode = {"off": 0, "above": 1, "below": 2, "inside": 3, "outside": 4}[win]
        h = ["/* the ADC inputs (adc_read(ADC_CH_x)) */"]
        h += [f"#define ADC_CH_{n} 0x{ch:02X}" for n, ch in chans]
        h += ["", f"#define ADC_BITS {bits}",
              f"/* the input voltage of the full scale (the reference / gain {gain}) */",
              f"#define ADC_VREF_MV {full}"]
        if neg:
            h += [f"/* differential: the inputs minus {self.where(neg)} (AIN{PINS[neg][1]}); "
                  "the result is signed */", "#define ADC_DIFFERENTIAL 1"]
        h += ["", "void adc_init(void);"]
        rtype = "int16_t" if neg else "uint16_t"
        mvtype = "int32_t" if neg else "uint32_t"
        h += ["/* one conversion of a channel (waits for it) */",
              f"{rtype} adc_read(uint8_t channel);",
              "/* the result in millivolts */", f"{mvtype} adc_read_mv(uint8_t channel);"]
        if irq:
            h += [f"/* the last result of the {'free-running / event' if auto else 'interrupt'} "
                  "conversions and a flag set with each (clear it yourself) */",
                  f"extern volatile {rtype} adc_value;", "extern volatile uint8_t adc_new;",
                  "/* starts a conversion of the selected input (the result: adc_value) */",
                  "void adc_start(void);"]
        if win != "off":
            h += [f"#define ADC_WIN_LOWER {a['winlt']}", f"#define ADC_WIN_UPPER {a['winut']}",
                  "/* set when a result met the window (clear it yourself) */",
                  "extern volatile uint8_t adc_window;"]
        mode = "" if nsamp == 1 else (f", {nsamp} samples" + (" (oversampled)" if bits > 12
                                                              else " averaged"))
        hdr = _header("adc.h", f"ADC, {bits} bit{mode}, reference "
                               f"{dict((k, t) for k, t, _, _ in ADC_REFS)[a['ref']]}", h)
        items = [(p, "ain", []) for p in pins] + [(p, "aref", []) for p in func_pins(c, "aref")
                                                  if a["ref"] == "arefa"]
        cc = _head("adc.c", "ADC") + ["#include " + INCLUDES[0], '#include "adc.h"', ""] + \
            _ub("includes", "") + [""]
        if irq:
            cc += [f"volatile {rtype} adc_value;", "volatile uint8_t adc_new;"]
        if win != "off":
            cc += ["volatile uint8_t adc_window;"]
        cc += ["", "static void adc_sync(void)", "{", "    while (ADC->STATUS.bit.SYNCBUSY)",
               "        ;", "}", ""]
        ints = []
        if irq:
            ints.append(("RESRDY", [f"        adc_value = ({rtype})ADC->RESULT.reg;   /* "
                                    "clears the flag */", "        adc_new = 1;"] +
                         _ub("adc_result", "        ")))
        if win != "off":
            ints.append(("WINMON", ["        ADC->INTFLAG.reg = ADC_INTFLAG_WINMON;",
                                    "        adc_window = 1;"] + _ub("adc_window", "        ")))
        if ints:
            cc += ["void ADC_Handler(void)", "{"]
            for f, body in ints:
                cc += [f"    if (ADC->INTFLAG.reg & ADC_INTFLAG_{f}) {{"] + body + ["    }"]
            cc += ["}", ""]
        ctrlb = [f"ADC_CTRLB_PRESCALER_DIV{div}", f"ADC_CTRLB_RESSEL_{ressel}"]
        if neg:
            ctrlb.append("ADC_CTRLB_DIFFMODE")
        if a.get("freerun"):
            ctrlb.append("ADC_CTRLB_FREERUN")
        muxneg = f"ADC_INPUTCTRL_MUXNEG({PINS[neg][1]})" if neg else "ADC_INPUTCTRL_MUXNEG_GND"
        evc = []
        if start_ev:
            evc.append("ADC_EVCTRL_STARTEI")
        if sync_ev:
            evc.append("ADC_EVCTRL_SYNCEI")
        if ev_gen_used(c, "ADC_RESRDY", plan):
            evc.append("ADC_EVCTRL_RESRDYEO")
        if ev_gen_used(c, "ADC_WINMON", plan):
            evc.append("ADC_EVCTRL_WINMONEO")
        cc += ["void adc_init(void)", "{"] + _clock_lines("ADC", ("APBCMASK", "PM_APBCMASK_ADC")) + \
            _mux_lines(c, items) + \
            ["    /* the factory calibration (NVM software calibration row: OTP4 at "
             "0x806020) */",
             "    uint32_t otp0 = *(const volatile uint32_t *)0x00806020UL;",
             "    uint32_t otp1 = *(const volatile uint32_t *)0x00806024UL;",
             "    uint32_t bias = (otp1 >> 3) & 0x07;           /* ADC_BIASCAL */",
             "    uint32_t lin = ((otp0 >> 27) & 0x1F) | ((otp1 & 0x07) << 5);   /* "
             "ADC_LINEARITY */",
             "    ADC->CALIB.reg = ADC_CALIB_BIAS_CAL(bias) | ADC_CALIB_LINEARITY_CAL(lin);",
             "",
             "    ADC->CTRLB.reg = " + " | ".join(ctrlb) + f";   /* {fmt_hz(self.f / div)} */",
             "    adc_sync();",
             f"    ADC->SAMPCTRL.reg = ADC_SAMPCTRL_SAMPLEN({a['samplen']});"]
        if nsamp > 1:
            cc += [f"    ADC->AVGCTRL.reg = ADC_AVGCTRL_SAMPLENUM({nsamp.bit_length() - 1}) | "
                   f"ADC_AVGCTRL_ADJRES({adj});   /* {nsamp} samples */"]
        cc += [f"    ADC->INPUTCTRL.reg = {muxneg} | ADC_INPUTCTRL_GAIN_{gain} |",
               f"                         ADC_INPUTCTRL_MUXPOS({first});",
               "    adc_sync();",
               f"    ADC->REFCTRL.reg = ADC_REFCTRL_REFSEL_{refsel};"]
        if win != "off":
            cc += [f"    ADC->WINLT.reg = {a['winlt']};", "    adc_sync();",
                   f"    ADC->WINUT.reg = {a['winut']};", "    adc_sync();",
                   f"    ADC->WINCTRL.reg = ADC_WINCTRL_WINMODE({winmode});", "    adc_sync();"]
        if evc:
            cc.append("    ADC->EVCTRL.reg = " + " | ".join(evc) + ";")
        if a["temp"]:
            cc.append("    SYSCTRL->VREF.reg |= SYSCTRL_VREF_TSEN;     /* temperature sensor */")
        cc += ["    SYSCTRL->VREF.reg |= SYSCTRL_VREF_BGOUTEN;      /* the bandgap as input */",
               "    ADC->CTRLA.reg = ADC_CTRLA_ENABLE;", "    adc_sync();"]
        if not a.get("freerun"):
            cc += ["    (void)adc_read(ADC->INPUTCTRL.bit.MUXPOS);   /* the first result after "
                   "the reference is set is not valid */"]
        if ints:
            cc += ["    ADC->INTFLAG.reg = ADC_INTFLAG_RESRDY | ADC_INTFLAG_WINMON;",
                   "    ADC->INTENSET.reg = " +
                   " | ".join(f"ADC_INTENSET_{f}" for f, _ in ints) + ";",
                   "    NVIC_EnableIRQ(ADC_IRQn);"]
        if a.get("freerun"):
            cc += ["    ADC->SWTRIG.reg = ADC_SWTRIG_START;   /* free running from here */",
                   "    adc_sync();"]
        cc += _ub("adc_init") + ["}", ""]
        cc += [f"{rtype} adc_read(uint8_t channel)", "{"]
        if ints:
            cc += ["    ADC->INTENCLR.reg = ADC_INTENCLR_RESRDY;   /* this one waits itself */"]
        if a.get("freerun"):
            cc += ["    ADC->INPUTCTRL.bit.MUXPOS = channel;   /* free running: the next "
                   "results */", "    adc_sync();",
                   "    ADC->INTFLAG.reg = ADC_INTFLAG_RESRDY;",
                   "    while (!(ADC->INTFLAG.reg & ADC_INTFLAG_RESRDY))", "        ;",
                   "    (void)ADC->RESULT.reg;        /* the one started before the change */",
                   "    while (!(ADC->INTFLAG.reg & ADC_INTFLAG_RESRDY))", "        ;"]
        else:
            cc += ["    ADC->INPUTCTRL.bit.MUXPOS = channel;", "    adc_sync();",
                   "    ADC->INTFLAG.reg = ADC_INTFLAG_RESRDY;",
                   "    ADC->SWTRIG.reg = ADC_SWTRIG_START;", "    adc_sync();",
                   "    while (!(ADC->INTFLAG.reg & ADC_INTFLAG_RESRDY))", "        ;"]
        cc += [f"    {rtype} r = ({rtype})ADC->RESULT.reg;"]
        if ints:
            cc += ["    ADC->INTENSET.reg = ADC_INTENSET_RESRDY;"]
        cc += ["    return r;", "}", ""]
        if neg:
            cc += [f"int32_t adc_read_mv(uint8_t channel)", "{",
                   "    return (int32_t)adc_read(channel) * ADC_VREF_MV / "
                   "((1L << (ADC_BITS - 1)) - 1);", "}", ""]
        else:
            cc += ["uint32_t adc_read_mv(uint8_t channel)", "{",
                   "    return (uint32_t)adc_read(channel) * ADC_VREF_MV / "
                   "((1UL << ADC_BITS) - 1);", "}", ""]
        if irq:
            cc += ["void adc_start(void)", "{", "    ADC->SWTRIG.reg = ADC_SWTRIG_START;",
                   "    adc_sync();", "}", ""]
        cc += _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── DAC ──
    def dac(self):
        c = self.c
        d = c["dac"]
        ref = {k: r for k, _, r in DAC_REFS}[d["ref"]]
        p = func_pins(c, "dac")[0]
        plan = ev_plan(c)
        start = ev_user_channel(c, "DAC_START", plan) is not None
        evc = (["DAC_EVCTRL_STARTEI"] if start else []) + \
            (["DAC_EVCTRL_EMPTYEO"] if ev_gen_used(c, "DAC_EMPTY", plan) else [])
        h = ["void dac_init(void);", "/* the output: 0 .. 1023 of the reference */",
             "void dac_write(uint16_t value);"]
        if start:
            h += ["/* the value the next start event puts out (event DAC_START) */",
                  "void dac_write_next(uint16_t value);"]
        hdr = _header("dac.h", f"DAC (10 bit) at {self.where(p)}", h)
        items = [(p, "dac", [])] + [(q, "aref", []) for q in func_pins(c, "aref")
                                    if d["ref"] == "vrefp" and c["adc"]["ref"] != "arefa"]
        cc = _head("dac.c", "DAC") + ["#include " + INCLUDES[0], '#include "dac.h"', ""] + \
            _ub("includes", "") + [""]
        cc += ["void dac_init(void)", "{"] + _clock_lines("DAC", ("APBCMASK", "PM_APBCMASK_DAC")) + \
            _mux_lines(c, items) + \
            [f"    DAC->CTRLB.reg = DAC_CTRLB_EOEN | DAC_CTRLB_REFSEL_{ref};",
             "    while (DAC->STATUS.bit.SYNCBUSY)", "        ;"] + \
            ([f"    DAC->EVCTRL.reg = " + " | ".join(evc) + ";"] if evc else []) + \
            ["    DAC->CTRLA.reg = DAC_CTRLA_ENABLE;",
             "    while (DAC->STATUS.bit.SYNCBUSY)", "        ;"] + _ub("dac_init") + \
            ["}", "", "void dac_write(uint16_t value)", "{",
             "    DAC->DATA.reg = value & 0x3FF;",
             "    while (DAC->STATUS.bit.SYNCBUSY)", "        ;", "}", ""] + \
            (["void dac_write_next(uint16_t value)", "{",
              "    DAC->DATABUF.reg = value & 0x3FF;   /* taken at the next start event */",
              "}", ""] if start else []) + \
            _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── event system ──
    def evsys(self):
        c = self.c
        plan = ev_plan(c)
        words = {}
        for ch in plan:
            path = {k: n for k, _, n in EV_PATHS}[ch["path"]]
            edge = "NO_EVT_OUTPUT" if ch["path"] == "async" else \
                {k: n for k, _, n in EV_EDGES}[ch["edge"]]
            words[ch["n"]] = (f"EVSYS_CHANNEL_CHANNEL({ch['n']}) | EVSYS_CHANNEL_EVGEN("
                              f"{EV_GENS[ch['gen']]}) | EVSYS_CHANNEL_PATH_{path} | "
                              f"EVSYS_CHANNEL_EDGSEL_{edge}")
        h = ["void evsys_init(void);",
             "/* a software event on a channel (one of the channels below) */",
             "void evsys_trigger(uint8_t channel);", "", "/* the channels */"]
        named = set()
        for ch in plan:
            if ch["auto"]:
                h.append(f"/* channel {ch['n']}: {ch['auto']} */")
            elif ch["gen"] in named:
                h.append(f"#define EVSYS_CH_{ch['gen']}_{ch['n']} {ch['n']}   /* the same "
                         "generator again */")
            else:
                named.add(ch["gen"])
                h.append(f"#define EVSYS_CH_{ch['gen']} {ch['n']}")
            h.append(f"/* channel {ch['n']}: {ev_gen_text(ch['gen'])} -> " +
                     ", ".join(ev_gen_text(u) for u in ch["users"]) + f" ({ch['path']}) */")
        hdr = _header("evsys.h", "Event system (EVSYS)", h)
        irqs = [ch for ch in plan if ch["irq"] and ch["path"] != "async"]
        cc = _head("evsys.c", "Event system (EVSYS)",
                   ("A user reads one channel; the generators' and users' own event "
                    "settings are written by their init functions.",)) + \
            ["#include " + INCLUDES[0], '#include "evsys.h"', ""] + _ub("includes", "") + [""]
        cc += [f"static const uint32_t evsys_channel[{EV_CHANNELS}] = {{"]
        for n in range(EV_CHANNELS):
            cc.append(f"    {words.get(n, '0')},")
        cc += ["};", ""]

        def bit(n, evd):
            return (1 << (8 + n) if n < 8 else 1 << (24 + n - 8)) if evd else 0
        if irqs:
            cc += ["void EVSYS_Handler(void)", "{",
                   "    uint32_t flags = EVSYS->INTFLAG.reg;",
                   "    EVSYS->INTFLAG.reg = flags;"]
            for ch in irqs:
                cc += [f"    if (flags & 0x{bit(ch['n'], True):08X}UL) {{   /* EVD{ch['n']}: "
                       f"{ev_gen_text(ch['gen'])} */"] + \
                    _ub(f"evsys_ch{ch['n']}", "        ") + ["    }"]
            cc += ["}", ""]
        cc += ["void evsys_trigger(uint8_t channel)", "{",
               f"    if (channel < {EV_CHANNELS} && evsys_channel[channel])",
               "        EVSYS->CHANNEL.reg = evsys_channel[channel] | EVSYS_CHANNEL_SWEVT;", "}",
               "", "void evsys_init(void)", "{",
               "    PM->APBCMASK.reg |= PM_APBCMASK_EVSYS;",
               "    EVSYS->CTRL.reg = EVSYS_CTRL_SWRST;"]
        for ch in plan:
            n = ch["n"]
            cc.append(f"    /* channel {n}: {ev_gen_text(ch['gen'])}" +
                      (f" ({ch['auto']})" if ch["auto"] else "") + " */")
            if ch["path"] != "async":
                cc += [f"    GCLK->CLKCTRL.reg = GCLK_CLKCTRL_ID_EVSYS_{n} | "
                       "GCLK_CLKCTRL_GEN_GCLK0 | GCLK_CLKCTRL_CLKEN;",
                       "    while (GCLK->STATUS.reg & GCLK_STATUS_SYNCBUSY)", "        ;"]
            for u in ch["users"]:
                cc.append(f"    EVSYS->USER.reg = EVSYS_USER_USER({EV_USERS[u]}) | "
                          f"EVSYS_USER_CHANNEL({n + 1});   /* {ev_gen_text(u)} */")
            cc.append(f"    EVSYS->CHANNEL.reg = evsys_channel[{n}];")
        if irqs:
            m = sum(bit(ch["n"], True) for ch in irqs)
            cc += [f"    EVSYS->INTENSET.reg = 0x{m:08X}UL;   /* event detected */",
                   "    NVIC_EnableIRQ(EVSYS_IRQn);"]
        cc += _ub("evsys_init") + ["}", ""] + _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── DMA ──
    def _dma_addr(self, trig):
        """(macro name, the address) of a trigger's data register."""
        if trig.startswith("SERCOM"):
            n = trig[6]
            return f"DMA_SERCOM{n}_DATA", f"&SERCOM{n}->USART.DATA.reg"
        if trig == "ADC_RESRDY":
            return "DMA_ADC_RESULT", "&ADC->RESULT.reg"
        if trig == "DAC_EMPTY":
            return "DMA_DAC_DATABUF", "&DAC->DATABUF.reg"
        if trig.startswith("I2S"):
            k = trig[-1]
            return f"DMA_I2S_DATA{k}", f"&I2S->DATA[{k}].reg"
        t, ev = trig.split("_")
        if t.startswith("TCC"):
            if ev == "OVF":
                return f"DMA_{t}_PERB", f"&{t}->PERB.reg"
            return f"DMA_{t}_CCB{ev[-1]}", f"&{t}->CCB[{ev[-1]}].reg"
        k = 0 if ev == "OVF" else ev[-1]
        return f"DMA_{t}_CC{k}", f"&{t}->COUNT16.CC[{k}].reg"

    def dma(self):
        c = self.c
        plan = ev_plan(c)
        chans = [(n, ch) for n, ch in enumerate(c["dma"]["ch"]) if ch["on"]]
        nd = max(n for n, _ in chans) + 1
        h = ["void dma_init(void);", "",
             "/* the data registers of the triggers (dma_chN_start(src, dst, count)) */"]
        seen = set()
        for _, ch in chans:
            if ch["trig"] != "SW":
                m, a = self._dma_addr(ch["trig"])
                if m not in seen:
                    seen.add(m)
                    h.append(f"#define {m} ((volatile void *){a})")
        h.append("")
        for n, ch in chans:
            h += [f"/* channel {n}: trigger {ch['trig']}, {ch['size']} bit beats, "
                  f"{dict(DMA_ACTS)[ch['act']].lower()}" +
                  (", circular" if ch["circular"] else "") + " */",
                  f"/* count beats from src{' (incremented)' if ch['src_inc'] else ''} to dst"
                  f"{' (incremented)' if ch['dst_inc'] else ''} */",
                  f"void dma_ch{n}_start(const volatile void *src, volatile void *dst, "
                  "uint16_t count);",
                  f"void dma_ch{n}_stop(void);",
                  f"uint8_t dma_ch{n}_busy(void);"]
            if ch["trig"] == "SW":
                h.append(f"void dma_ch{n}_trigger(void);    /* a software trigger */")
            h.append("")
        hdr = _header("dma.h", "DMA controller (DMAC)", h,
                      includes=("<stdint.h>", '"sam.h"'))
        cc = _head("dma.c", "DMA controller (DMAC)",
                   ("One descriptor per channel; the descriptors and their write-back copies "
                    "are 128-bit aligned arrays.",)) + \
            ["#include " + INCLUDES[0], '#include "dma.h"', ""] + _ub("includes", "") + [""]
        cc += ["/* the transfer descriptor (the data sheet's layout) */", "typedef struct {",
               "    uint16_t btctrl;", "    uint16_t btcnt;", "    uint32_t srcaddr;",
               "    uint32_t dstaddr;", "    uint32_t descaddr;", "} dma_desc_t;", "",
               "/* BTCTRL (defined here: the device packs name them differently) */",
               "#define DMA_BT_VALID          (1u << 0)",
               "#define DMA_BT_EVOSEL_BLOCK   (1u << 1)",
               "#define DMA_BT_BLOCKACT_INT   (1u << 3)",
               "#define DMA_BT_BEATSIZE(n)    ((uint16_t)(n) << 8)   /* 0 byte, 1 half word, "
               "2 word */",
               "#define DMA_BT_SRCINC         (1u << 10)",
               "#define DMA_BT_DSTINC         (1u << 11)", "",
               f"static volatile dma_desc_t dma_desc[{nd}] __attribute__((aligned(16)));",
               f"static volatile dma_desc_t dma_wb[{nd}] __attribute__((aligned(16)));", ""]
        irqs = [(n, ch) for n, ch in chans if ch["irq"]]
        if irqs:
            cc += ["void DMAC_Handler(void)", "{",
                   "    uint32_t pend = DMAC->INTSTATUS.reg;"]
            for n, ch in irqs:
                cc += [f"    if (pend & (1UL << {n})) {{",
                       f"        DMAC->CHID.reg = {n};",
                       "        uint8_t flags = (uint8_t)DMAC->CHINTFLAG.reg;",
                       "        DMAC->CHINTFLAG.reg = flags;",
                       "        if (flags & DMAC_CHINTFLAG_TCMPL) {"] + \
                    _ub(f"dma_ch{n}_done", "            ") + \
                    ["        }", "        if (flags & DMAC_CHINTFLAG_TERR) {"] + \
                    _ub(f"dma_ch{n}_error", "            ") + ["        }", "    }"]
            cc += ["}", ""]
        sz = {8: 0, 16: 1, 32: 2}
        for n, ch in chans:
            bt = [f"DMA_BT_BEATSIZE({sz[ch['size']]})"]
            if ch["src_inc"]:
                bt.append("DMA_BT_SRCINC")
            if ch["dst_inc"]:
                bt.append("DMA_BT_DSTINC")
            if ch["irq"]:
                bt.append("DMA_BT_BLOCKACT_INT")
            if ev_gen_used(c, f"DMAC_CH_{n}", plan):
                bt.append("DMA_BT_EVOSEL_BLOCK")
            b = ch["size"] // 8
            cc += [f"void dma_ch{n}_start(const volatile void *src, volatile void *dst, "
                   "uint16_t count)", "{",
                   "    uint32_t pm = __get_PRIMASK();",
                   "    __disable_irq();",
                   f"    DMAC->CHID.reg = {n};",
                   "    DMAC->CHCTRLA.reg &= ~DMAC_CHCTRLA_ENABLE;",
                   f"    dma_desc[{n}].btcnt = count;",
                   f"    /* a source / destination that increments: the address behind the "
                   "last beat */",
                   f"    dma_desc[{n}].srcaddr = (uint32_t)src" +
                   (f" + (uint32_t)count * {b}u" if ch["src_inc"] else "") + ";",
                   f"    dma_desc[{n}].dstaddr = (uint32_t)dst" +
                   (f" + (uint32_t)count * {b}u" if ch["dst_inc"] else "") + ";",
                   f"    dma_desc[{n}].descaddr = " +
                   (f"(uint32_t)&dma_desc[{n}];   /* circular */" if ch["circular"] else "0;"),
                   f"    dma_desc[{n}].btctrl = " + " | ".join(bt) + " | DMA_BT_VALID;",
                   "    DMAC->CHINTFLAG.reg = DMAC_CHINTFLAG_TCMPL | DMAC_CHINTFLAG_TERR | "
                   "DMAC_CHINTFLAG_SUSP;",
                   "    DMAC->CHCTRLA.reg |= DMAC_CHCTRLA_ENABLE;",
                   "    __set_PRIMASK(pm);", "}", "",
                   f"void dma_ch{n}_stop(void)", "{",
                   "    uint32_t pm = __get_PRIMASK();", "    __disable_irq();",
                   f"    DMAC->CHID.reg = {n};",
                   "    DMAC->CHCTRLA.reg &= ~DMAC_CHCTRLA_ENABLE;",
                   "    while (DMAC->CHCTRLA.reg & DMAC_CHCTRLA_ENABLE)", "        ;",
                   "    __set_PRIMASK(pm);", "}", "",
                   f"uint8_t dma_ch{n}_busy(void)", "{",
                   "    uint32_t pm = __get_PRIMASK();", "    __disable_irq();",
                   f"    DMAC->CHID.reg = {n};",
                   "    uint8_t on = (DMAC->CHCTRLA.reg & DMAC_CHCTRLA_ENABLE) != 0;",
                   "    __set_PRIMASK(pm);",
                   "    return on;", "}", ""]
            if ch["trig"] == "SW":
                cc += [f"void dma_ch{n}_trigger(void)", "{",
                       f"    DMAC->SWTRIGCTRL.reg |= 1UL << {n};", "}", ""]
        cc += ["void dma_init(void)", "{",
               "    PM->AHBMASK.reg |= PM_AHBMASK_DMAC;",
               "    PM->APBBMASK.reg |= PM_APBBMASK_DMAC;",
               "    DMAC->CTRL.reg &= ~DMAC_CTRL_DMAENABLE;",
               "    DMAC->CTRL.reg = DMAC_CTRL_SWRST;",
               "    while (DMAC->CTRL.reg & DMAC_CTRL_SWRST)", "        ;",
               "    DMAC->BASEADDR.reg = (uint32_t)dma_desc;",
               "    DMAC->WRBADDR.reg = (uint32_t)dma_wb;"]
        ev = {k: n_ for k, _, n_ in ((a, b, a.upper()) for a, b in DMA_EVACTS)}
        for n, ch in chans:
            bits = [f"DMAC_CHCTRLB_LVL({ch['prio']})",
                    f"DMAC_CHCTRLB_TRIGSRC({DMA_TRIGS[ch['trig']]})",
                    f"DMAC_CHCTRLB_TRIGACT_{ch['act'].upper()}"]
            if n < 4 and ev_user_channel(c, f"DMAC_CH_{n}", plan) is not None and \
                    ch["evact"] != "none":
                bits += ["DMAC_CHCTRLB_EVIE", f"DMAC_CHCTRLB_EVACT_{ev[ch['evact']]}"]
            if n < 4 and ev_gen_used(c, f"DMAC_CH_{n}", plan):
                bits.append("DMAC_CHCTRLB_EVOE")
            cc += [f"    /* channel {n}: {ch['trig']} */", f"    DMAC->CHID.reg = {n};",
                   "    DMAC->CHCTRLA.reg = DMAC_CHCTRLA_SWRST;",
                   "    while (DMAC->CHCTRLA.reg & DMAC_CHCTRLA_SWRST)", "        ;",
                   "    DMAC->CHCTRLB.reg = " + " |\n                        ".join(bits) + ";"]
            if ch["irq"]:
                cc.append("    DMAC->CHINTENSET.reg = DMAC_CHINTENSET_TCMPL | "
                          "DMAC_CHINTENSET_TERR;")
        if irqs:
            cc.append("    NVIC_EnableIRQ(DMAC_IRQn);")
        cc += ["    DMAC->CTRL.reg = DMAC_CTRL_DMAENABLE | DMAC_CTRL_LVLEN0 | DMAC_CTRL_LVLEN1 |\n"
                  "                     DMAC_CTRL_LVLEN2 | DMAC_CTRL_LVLEN3;"] + \
            _ub("dma_init") + ["}", ""] + _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── RTC ──
    def rtc(self):
        c = self.c
        r = c["rtc"]
        plan = ev_plan(c)
        clock = r["mode"] == "clock"
        M = "RTC->MODE2" if clock else "RTC->MODE0"
        sync = [f"    while ({M}.STATUS.bit.SYNCBUSY)", "        ;"]
        if clock:
            h = ["/* the date and time (year 2000 .. 2063) */", "typedef struct {",
                 "    uint16_t year;", "    uint8_t month, day, hour, minute, second;",
                 "} rtc_time_t;", "", "void rtc_init(void);",
                 "void rtc_set_time(const rtc_time_t *t);", "void rtc_get_time(rtc_time_t *t);",
                 f"/* the alarm: {dict(RTC_MASKS)[r['mask']].lower()} at the fields of t */",
                 "void rtc_set_alarm(const rtc_time_t *t);"]
        else:
            h = [f"/* a 32 bit counter at {fmt_hz(rtc_hz(c))} */", "void rtc_init(void);",
                 "uint32_t rtc_count(void);", "void rtc_set_count(uint32_t count);",
                 "void rtc_set_compare(uint32_t value);"]
        hdr = _header("rtc.h", "Real-time counter (RTC)" + (", calendar" if clock else ""), h)
        cc = _head("rtc.c", "Real-time counter (RTC)",
                   ("GCLK4 = the 32.768 kHz crystal / 32 = 1024 Hz; runs in standby.",)) + \
            ["#include " + INCLUDES[0], '#include "rtc.h"', ""] + _ub("includes", "") + [""]
        ints = []
        if r["irq"]:
            ints.append("RTC_MODE2_INTENSET_ALARM0" if clock else "RTC_MODE0_INTENSET_CMP0")
        if r["ovf_irq"]:
            ints.append("RTC_MODE2_INTENSET_OVF" if clock else "RTC_MODE0_INTENSET_OVF")
        if ints:
            fl = ("RTC_MODE2_INTFLAG_" if clock else "RTC_MODE0_INTFLAG_")
            cc += ["void RTC_Handler(void)", "{", f"    uint8_t flags = {M}.INTFLAG.reg;",
                   f"    {M}.INTFLAG.reg = flags;"]
            if r["irq"]:
                cc += [f"    if (flags & {fl}{'ALARM0' if clock else 'CMP0'}) {{"] + \
                    _ub("rtc_alarm" if clock else "rtc_compare", "        ") + ["    }"]
            if r["ovf_irq"]:
                cc += [f"    if (flags & {fl}OVF) {{"] + _ub("rtc_overflow", "        ") + \
                    ["    }"]
            cc += ["}", ""]
        eo = []
        if ev_gen_used(c, "RTC_CMP_0", plan):
            eo.append("RTC_MODE2_EVCTRL_ALARMEO0" if clock else "RTC_MODE0_EVCTRL_CMPEO0")
        if ev_gen_used(c, "RTC_OVF", plan):
            eo.append("RTC_MODE2_EVCTRL_OVFEO" if clock else "RTC_MODE0_EVCTRL_OVFEO")
        for k in range(8):
            if ev_gen_used(c, f"RTC_PER_{k}", plan):
                eo.append(f"RTC_MODE{'2' if clock else '0'}_EVCTRL_PEREO{k}")
        if clock:
            ctrl = "RTC_MODE2_CTRL_MODE_CLOCK | RTC_MODE2_CTRL_PRESCALER_DIV1024"
        else:
            ctrl = f"RTC_MODE0_CTRL_MODE_COUNT32 | RTC_MODE0_CTRL_PRESCALER_DIV{r['presc']}" + \
                (" | RTC_MODE0_CTRL_MATCHCLR" if r["clear"] else "")
        cc += ["void rtc_init(void)", "{",
               "    PM->APBAMASK.reg |= PM_APBAMASK_RTC;",
               "    GCLK->CLKCTRL.reg = GCLK_CLKCTRL_ID_RTC | GCLK_CLKCTRL_GEN_GCLK4 | "
               "GCLK_CLKCTRL_CLKEN;",
               "    while (GCLK->STATUS.reg & GCLK_STATUS_SYNCBUSY)", "        ;",
               f"    {M}.CTRL.reg &= ~{'RTC_MODE2_CTRL_ENABLE' if clock else 'RTC_MODE0_CTRL_ENABLE'};"
               ] + sync + [
               f"    {M}.CTRL.reg = {'RTC_MODE2_CTRL_SWRST' if clock else 'RTC_MODE0_CTRL_SWRST'};",
               f"    while ({M}.CTRL.reg & "
               f"{'RTC_MODE2_CTRL_SWRST' if clock else 'RTC_MODE0_CTRL_SWRST'})", "        ;",
               f"    {M}.CTRL.reg = {ctrl};"] + sync
        if eo:
            cc += [f"    {M}.EVCTRL.reg = " + " | ".join(eo) + ";"]
        if clock:
            cc += [f"    {M}.Mode2Alarm[0].MASK.reg = RTC_MODE2_MASK_SEL_{r['mask']};"] + sync
        else:
            cc += [f"    {M}.COMP[0].reg = {r['compare']}UL;"] + sync
        if ints:
            cc += [f"    {M}.INTENSET.reg = " + " | ".join(ints) + ";",
                   "    NVIC_EnableIRQ(RTC_IRQn);"]
        cc += [f"    {M}.CTRL.reg |= {'RTC_MODE2_CTRL_ENABLE' if clock else 'RTC_MODE0_CTRL_ENABLE'};"
               ] + sync + _ub("rtc_init") + ["}", ""]
        if clock:
            def pack(v):
                return ["    uint32_t v = RTC_MODE2_CLOCK_SECOND(t->second) | "
                        "RTC_MODE2_CLOCK_MINUTE(t->minute) |",
                        "                 RTC_MODE2_CLOCK_HOUR(t->hour) | "
                        "RTC_MODE2_CLOCK_DAY(t->day) |",
                        "                 RTC_MODE2_CLOCK_MONTH(t->month) | "
                        "RTC_MODE2_CLOCK_YEAR(t->year - 2000u);",
                        f"    {v} = v;"] + sync
            cc += ["void rtc_set_time(const rtc_time_t *t)", "{"] + \
                pack(f"{M}.CLOCK.reg") + ["}", "",
                                          "void rtc_get_time(rtc_time_t *t)", "{",
                                          f"    {M}.READREQ.reg = RTC_READREQ_RREQ;"] + sync + [
                f"    uint32_t v = {M}.CLOCK.reg;",
                "    t->second = (uint8_t)((v & RTC_MODE2_CLOCK_SECOND_Msk) >> "
                "RTC_MODE2_CLOCK_SECOND_Pos);",
                "    t->minute = (uint8_t)((v & RTC_MODE2_CLOCK_MINUTE_Msk) >> "
                "RTC_MODE2_CLOCK_MINUTE_Pos);",
                "    t->hour = (uint8_t)((v & RTC_MODE2_CLOCK_HOUR_Msk) >> "
                "RTC_MODE2_CLOCK_HOUR_Pos);",
                "    t->day = (uint8_t)((v & RTC_MODE2_CLOCK_DAY_Msk) >> "
                "RTC_MODE2_CLOCK_DAY_Pos);",
                "    t->month = (uint8_t)((v & RTC_MODE2_CLOCK_MONTH_Msk) >> "
                "RTC_MODE2_CLOCK_MONTH_Pos);",
                "    t->year = (uint16_t)(2000u + ((v & RTC_MODE2_CLOCK_YEAR_Msk) >> "
                "RTC_MODE2_CLOCK_YEAR_Pos));", "}", "",
                "void rtc_set_alarm(const rtc_time_t *t)", "{"] + \
                pack(f"{M}.Mode2Alarm[0].ALARM.reg") + ["}", ""]
        else:
            cc += ["uint32_t rtc_count(void)", "{", f"    {M}.READREQ.reg = RTC_READREQ_RREQ;"] + \
                sync + [f"    return {M}.COUNT.reg;", "}", "",
                        "void rtc_set_count(uint32_t count)", "{",
                        f"    {M}.COUNT.reg = count;"] + sync + \
                ["}", "", "void rtc_set_compare(uint32_t value)", "{",
                 f"    {M}.COMP[0].reg = value;"] + sync + ["}", ""]
        cc += _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── analog comparator ──
    def ac(self):
        c = self.c
        a = c["ac"]
        plan = ev_plan(c)
        cmps = [(n, cm) for n, cm in enumerate(a["cmp"]) if cm["on"]]
        h = ["void ac_init(void);",
             "/* the state of comparator n: 1 when the positive input is above the negative */",
             "uint8_t ac_read(uint8_t n);"]
        if any(cm["single"] for _, cm in cmps):
            h += ["/* starts a single comparison (single-shot comparators) */",
                  "void ac_start(uint8_t n);"]
        win = a["window"] and len(cmps) == 2
        if win:
            h += ["/* the window state: 0 above, 1 inside, 2 below */",
                  "uint8_t ac_window(void);"]
        for n, cm in cmps:
            h.append(f"/* comparator {n}: {dict(AC_POSS)[cm['pos']]} against "
                     f"{dict(AC_NEGS)[cm['neg']]}" +
                     (f", VSCALE = VDD x {cm['vscale'] + 1} / 64" if "vscale" in
                      (cm["pos"], cm["neg"]) else "") + " */")
        hdr = _header("ac.h", "Analog comparators (AC)", h)
        cc = _head("ac.c", "Analog comparators (AC)") + \
            ["#include " + INCLUDES[0], '#include "ac.h"', ""] + _ub("includes", "") + [""]
        ints = [n for n, cm in cmps if cm["irq"] != "off"]
        wint = win and a["win_irq"] != "off"
        if ints or wint:
            cc += ["void AC_Handler(void)", "{", "    uint8_t flags = AC->INTFLAG.reg;",
                   "    AC->INTFLAG.reg = flags;"]
            for n in ints:
                cc += [f"    if (flags & AC_INTFLAG_COMP{n}) {{"] + \
                    _ub(f"ac_comp{n}", "        ") + ["    }"]
            if wint:
                cc += ["    if (flags & AC_INTFLAG_WIN0) {"] + _ub("ac_window", "        ") + \
                    ["    }"]
            cc += ["}", ""]
        items = [(p, f, []) for p in pins_of(c, "ac") for f in (c["pins"][p]["func"],)]
        cc += ["void ac_init(void)", "{"] + \
            _clock_lines("AC_DIG", ("APBCMASK", "PM_APBCMASK_AC")) + _clock_lines("AC_ANA") + \
            _mux_lines(c, items) + \
            ["    AC->CTRLA.reg = AC_CTRLA_SWRST;",
             "    while (AC->STATUSB.bit.SYNCBUSY)", "        ;"]
        flen = {0: "OFF", 3: "MAJ3", 5: "MAJ5"}
        intsel = {"off": "TOGGLE", "toggle": "TOGGLE", "rise": "RISING", "fall": "FALLING",
                  "eoc": "EOC"}
        for n, cm in cmps:
            if "vscale" in (cm["pos"], cm["neg"]):
                cc.append(f"    AC->SCALER[{n}].reg = AC_SCALER_VALUE({cm['vscale']});   "
                          f"/* VDD x {cm['vscale'] + 1} / 64 */")
            pos = "VSCALE" if cm["pos"] == "vscale" else f"PIN{cm['pos'][-1]}"
            neg = {"gnd": "GND", "vscale": "VSCALE", "bandgap": "BANDGAP", "dac": "DAC"}.get(
                cm["neg"], f"PIN{cm['neg'][-1]}")
            bits = [f"AC_COMPCTRL_MUXPOS_{pos}", f"AC_COMPCTRL_MUXNEG_{neg}",
                    f"AC_COMPCTRL_SPEED_{cm['speed'].upper()}",
                    f"AC_COMPCTRL_FLEN_{flen[cm['filter']]}",
                    f"AC_COMPCTRL_INTSEL_{intsel[cm['irq']]}"]
            if cm["hyst"]:
                bits.append("AC_COMPCTRL_HYST")
            if func_pins(c, f"ac_cmp{n}"):
                bits.append("AC_COMPCTRL_OUT_ASYNC")
            if cm["single"]:
                bits.append("AC_COMPCTRL_SINGLE")
            cc += [f"    AC->COMPCTRL[{n}].reg = " + " |\n                            ".join(bits)
                   + ";", "    while (AC->STATUSB.bit.SYNCBUSY)", "        ;"]
        if win:
            cc += [f"    AC->WINCTRL.reg = AC_WINCTRL_WEN0 | AC_WINCTRL_WINTSEL0_"
                   f"{'ABOVE' if a['win_irq'] == 'off' else a['win_irq'].upper()};",
                   "    while (AC->STATUSB.bit.SYNCBUSY)", "        ;"]
        ev = []
        for n, _ in cmps:
            if ev_gen_used(c, f"AC_COMP_{n}", plan):
                ev.append(f"AC_EVCTRL_COMPEO{n}")
            if ev_user_channel(c, f"AC_SOC_{n}", plan) is not None:
                ev.append(f"AC_EVCTRL_COMPEI{n}")
        if win and ev_gen_used(c, "AC_WIN_0", plan):
            ev.append("AC_EVCTRL_WINEO0")
        if ev:
            cc.append("    AC->EVCTRL.reg = " + " | ".join(ev) + ";")
        ie = [f"AC_INTENSET_COMP{n}" for n in ints] + (["AC_INTENSET_WIN0"] if wint else [])
        if ie:
            cc += ["    AC->INTENSET.reg = " + " | ".join(ie) + ";", "    NVIC_EnableIRQ(AC_IRQn);"]
        cc += ["    AC->CTRLA.reg = AC_CTRLA_ENABLE;", "    while (AC->STATUSB.bit.SYNCBUSY)",
               "        ;"]
        for n, cm in cmps:
            cc += [f"    AC->COMPCTRL[{n}].reg |= AC_COMPCTRL_ENABLE;",
                   "    while (AC->STATUSB.bit.SYNCBUSY)", "        ;",
                   f"    for (uint32_t i = 100000UL; i && !(AC->STATUSB.reg & "
                   f"AC_STATUSB_READY{n}); i--)", "        ;                               "
                   "/* the start-up time */"]
        cc += _ub("ac_init") + ["}", "",
                                "uint8_t ac_read(uint8_t n)", "{",
                                "    return (AC->STATUSA.reg & (AC_STATUSA_STATE0 << n)) != 0;",
                                "}", ""]
        if any(cm["single"] for _, cm in cmps):
            cc += ["void ac_start(uint8_t n)", "{",
                   "    AC->CTRLB.reg = (uint8_t)(AC_CTRLB_START0 << n);", "}", ""]
        if win:
            cc += ["uint8_t ac_window(void)", "{",
                   "    return (uint8_t)((AC->STATUSA.reg & AC_STATUSA_WSTATE0_Msk) >> "
                   "AC_STATUSA_WSTATE0_Pos);", "}", ""]
        cc += _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── I2S ──
    def i2s(self):
        c = self.c
        i = c["i2s"]
        src, div, mckdiv, real = i2s_clock(c)
        sers = [(n, i["ser"][n]) for n in (0, 1)
                if i["ser"][n] != "off" and func_pins(c, f"i2s_sd{n}")]
        mck = bool(func_pins(c, "i2s_mck"))
        h = ["void i2s_init(void);"]
        for n, m in sers:
            if m == "tx":
                h.append(f"/* serializer {n}: one frame (left, right; {i['bits']} bit "
                         "samples), waits while the data register is full */")
                h.append(f"void i2s_write{n}(int32_t left, int32_t right);")
            elif m == "rx":
                h.append(f"/* serializer {n}: one frame, waits for it */")
                h.append(f"void i2s_read{n}(int32_t *left, int32_t *right);")
            else:
                h.append(f"/* serializer {n}: 32 raw PDM bits (two microphones, left on the "
                         "rising, right on the falling edge of SCK); a filter of your own "
                         "makes samples of them */")
                h.append(f"uint32_t i2s_read_pdm{n}(void);")
        h += ["", f"#define I2S_SAMPLE_RATE {real:.0f}UL   /* asked for {i['rate']} */"]
        hdr = _header("i2s.h", f"I2S, {i['slot']} bit slots, {fmt_hz(real)} frames", h)
        cc = _head("i2s.c", "I2S (clock unit 0)",
                   (f"GCLK5 = {fmt_hz(gen_src_hz(c, src))} / {div}" +
                    (f" = MCK; SCK = MCK / {mckdiv + 1}" if mck else " = SCK") + ".",)) + \
            ["#include " + INCLUDES[0], '#include "i2s.h"', ""] + _ub("includes", "") + [""]
        items = [(p, c["pins"][p]["func"], []) for p in pins_of(c, "i2s")]
        clk = [f"I2S_CLKCTRL_SLOTSIZE_{i['slot']}", "I2S_CLKCTRL_NBSLOTS(1)",
               "I2S_CLKCTRL_FSWIDTH_HALF",
               "I2S_CLKCTRL_BITDELAY_I2S" if i["format"] == "i2s" else "I2S_CLKCTRL_BITDELAY_LJ",
               "I2S_CLKCTRL_FSSEL_SCKDIV", "I2S_CLKCTRL_SCKSEL_MCKDIV",
               "I2S_CLKCTRL_MCKSEL_GCLK", f"I2S_CLKCTRL_MCKDIV({mckdiv})"]
        if mck:
            clk.append("I2S_CLKCTRL_MCKEN")
        cc += ["void i2s_init(void)", "{"] + \
            [x.replace("GCLK_CLKCTRL_GEN_GCLK0", "GCLK_CLKCTRL_GEN_GCLK5")
             for x in _clock_lines("I2S_0", ("APBCMASK", "PM_APBCMASK_I2S"))] + \
            _mux_lines(c, items) + \
            ["    I2S->CTRLA.reg = I2S_CTRLA_SWRST;",
             "    while (I2S->SYNCBUSY.reg & I2S_SYNCBUSY_SWRST)", "        ;",
             "    I2S->CLKCTRL[0].reg = " + " |\n                          ".join(clk) + ";"]
        en = ["I2S_CTRLA_ENABLE", "I2S_CTRLA_CKEN0"]
        for n, m in sers:
            ds = {8: "8", 16: "16", 18: "18", 20: "20", 24: "24", 32: "32"}[i["bits"]]
            bits = [f"I2S_SERCTRL_SERMODE_{'PDM2' if m == 'pdm' else m.upper()}",
                    "I2S_SERCTRL_CLKSEL_CLK0"]
            if m != "pdm":
                bits += [f"I2S_SERCTRL_DATASIZE_{ds}", "I2S_SERCTRL_SLOTADJ_LEFT"]
            else:
                bits.append("I2S_SERCTRL_DATASIZE_32")
            if i["mono"] and m == "tx":
                bits.append("I2S_SERCTRL_MONO")
            cc.append(f"    I2S->SERCTRL[{n}].reg = " + " | ".join(bits) + ";")
            en.append(f"I2S_CTRLA_SEREN{n}")
        cc += ["    I2S->CTRLA.reg = " + " | ".join(en) + ";",
               "    while (I2S->SYNCBUSY.reg)", "        ;"] + _ub("i2s_init") + ["}", ""]
        for n, m in sers:
            if m == "tx":
                cc += [f"void i2s_write{n}(int32_t left, int32_t right)", "{",
                       f"    while (!(I2S->INTFLAG.reg & I2S_INTFLAG_TXRDY{n}))", "        ;",
                       f"    I2S->DATA[{n}].reg = (uint32_t)left;",
                       f"    while (I2S->SYNCBUSY.reg & I2S_SYNCBUSY_DATA{n})", "        ;",
                       f"    while (!(I2S->INTFLAG.reg & I2S_INTFLAG_TXRDY{n}))", "        ;",
                       f"    I2S->DATA[{n}].reg = (uint32_t)right;",
                       f"    while (I2S->SYNCBUSY.reg & I2S_SYNCBUSY_DATA{n})", "        ;",
                       "}", ""]
            elif m == "rx":
                cc += [f"void i2s_read{n}(int32_t *left, int32_t *right)", "{",
                       f"    while (!(I2S->INTFLAG.reg & I2S_INTFLAG_RXRDY{n}))", "        ;",
                       f"    while (I2S->SYNCBUSY.reg & I2S_SYNCBUSY_DATA{n})", "        ;",
                       f"    *left = (int32_t)I2S->DATA[{n}].reg;",
                       f"    while (!(I2S->INTFLAG.reg & I2S_INTFLAG_RXRDY{n}))", "        ;",
                       f"    while (I2S->SYNCBUSY.reg & I2S_SYNCBUSY_DATA{n})", "        ;",
                       f"    *right = (int32_t)I2S->DATA[{n}].reg;", "}", ""]
            else:
                cc += [f"uint32_t i2s_read_pdm{n}(void)", "{",
                       f"    while (!(I2S->INTFLAG.reg & I2S_INTFLAG_RXRDY{n}))", "        ;",
                       f"    while (I2S->SYNCBUSY.reg & I2S_SYNCBUSY_DATA{n})", "        ;",
                       f"    return I2S->DATA[{n}].reg;", "}", ""]
        cc += _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── flash, EEPROM emulation, chip ID, CRC ──
    def nvm(self):
        c = self.c
        n = c["nvm"]
        ee = n["eeprom"]
        h = ["void nvm_init(void);"]
        if n["flash"] or ee:
            h += ["", "#define NVM_PAGE_SIZE 64u", "#define NVM_ROW_SIZE 256u"]
        if n["flash"]:
            h += ["/* erases the row (256 bytes) at addr (row aligned); 0 or -1 */",
                  "int nvm_erase_row(uint32_t addr);",
                  "/* writes a page (64 bytes, an erased one) at addr (page aligned) */",
                  "int nvm_write_page(uint32_t addr, const uint32_t data[16]);"]
        if ee:
            h += ["", f"/* EEPROM emulation: {ee} bytes in the last flash rows (0x"
                      f"{eeprom_start(c):05X} ..); a write erases and writes the rows it "
                      "touches (about 25000 times a row) */",
                  f"#define EEPROM_SIZE {ee}u", f"#define EEPROM_START 0x{eeprom_start(c):05X}UL",
                  "uint8_t eeprom_read(uint16_t addr);",
                  "void eeprom_read_buf(uint16_t addr, void *buf, uint16_t len);",
                  "int eeprom_write(uint16_t addr, const void *data, uint16_t len);"]
        if n["id"]:
            h += ["", "/* the chip's 128 bit serial number */",
                  "void nvm_serial_number(uint32_t id[4]);",
                  "/* the device ID (DSU DID: processor, family, series, die, revision) */",
                  "uint32_t nvm_device_id(void);"]
        if n["crc"]:
            h += ["", "/* the CRC-32 (IEEE 802.3) of len bytes (a multiple of 4) at addr (word "
                      "aligned, flash or RAM) by the DSU; 0 on a bus error */",
                  "uint32_t nvm_crc32(const void *addr, uint32_t len);"]
        hdr = _header("nvm.h", "Flash, EEPROM emulation, chip ID, CRC", h)
        cc = _head("nvm.c", "Flash (NVMCTRL), EEPROM emulation, chip ID, CRC (DSU)") + \
            ["#include " + INCLUDES[0]] + (["#include <string.h>"] if ee else []) + \
            ['#include "nvm.h"', ""] + _ub("includes", "") + [""]
        st = "" if n["flash"] else "static "
        if n["flash"] or ee:
            cc += ["static int nvm_wait(void)", "{",
                   "    while (!(NVMCTRL->INTFLAG.reg & NVMCTRL_INTFLAG_READY))", "        ;",
                   "    return (NVMCTRL->STATUS.reg & (NVMCTRL_STATUS_PROGE | NVMCTRL_STATUS_LOCKE "
                   "| NVMCTRL_STATUS_NVME)) ? -1 : 0;", "}", "",
                   f"{st}int nvm_erase_row(uint32_t addr)", "{",
                   "    NVMCTRL->STATUS.reg = NVMCTRL_STATUS_PROGE | NVMCTRL_STATUS_LOCKE | "
                   "NVMCTRL_STATUS_NVME;   /* the error flags */",
                   "    NVMCTRL->ADDR.reg = addr / 2;               /* in 16 bit words */",
                   "    NVMCTRL->CTRLA.reg = NVMCTRL_CTRLA_CMDEX_KEY | NVMCTRL_CTRLA_CMD_ER;",
                   "    return nvm_wait();", "}", "",
                   f"{st}int nvm_write_page(uint32_t addr, const uint32_t data[16])", "{",
                   "    NVMCTRL->CTRLB.bit.MANW = 1;               /* a write command writes */",
                   "    NVMCTRL->STATUS.reg = NVMCTRL_STATUS_PROGE | NVMCTRL_STATUS_LOCKE | "
                   "NVMCTRL_STATUS_NVME;",
                   "    NVMCTRL->CTRLA.reg = NVMCTRL_CTRLA_CMDEX_KEY | NVMCTRL_CTRLA_CMD_PBC;",
                   "    if (nvm_wait())", "        return -1;",
                   "    volatile uint32_t *dst = (volatile uint32_t *)addr;",
                   "    for (uint32_t i = 0; i < 16; i++)   /* into the page buffer */",
                   "        dst[i] = data[i];",
                   "    NVMCTRL->ADDR.reg = addr / 2;",
                   "    NVMCTRL->CTRLA.reg = NVMCTRL_CTRLA_CMDEX_KEY | NVMCTRL_CTRLA_CMD_WP;",
                   "    return nvm_wait();", "}", ""]
        if ee:
            cc += ["static uint32_t ee_row[NVM_ROW_SIZE / 4];", "",
                   "uint8_t eeprom_read(uint16_t addr)", "{",
                   "    if (addr >= EEPROM_SIZE)", "        return 0xFF;",
                   "    return *(const volatile uint8_t *)(EEPROM_START + addr);", "}", "",
                   "void eeprom_read_buf(uint16_t addr, void *buf, uint16_t len)", "{",
                   "    uint8_t *b = (uint8_t *)buf;",
                   "    while (len--)", "        *b++ = eeprom_read(addr++);", "}", "",
                   "int eeprom_write(uint16_t addr, const void *data, uint16_t len)", "{",
                   "    const uint8_t *d = (const uint8_t *)data;",
                   "    if ((uint32_t)addr + len > EEPROM_SIZE)", "        return -1;",
                   "    while (len) {",
                   "        uint32_t a = EEPROM_START + addr;",
                   "        uint32_t row = a & ~(NVM_ROW_SIZE - 1u);",
                   "        uint32_t off = a - row;",
                   "        uint32_t n = NVM_ROW_SIZE - off;",
                   "        if (n > len)", "            n = len;",
                   "        memcpy(ee_row, (const void *)row, NVM_ROW_SIZE);",
                   "        if (memcmp((uint8_t *)ee_row + off, d, n) != 0) {   /* a change */",
                   "            memcpy((uint8_t *)ee_row + off, d, n);",
                   "            if (nvm_erase_row(row))", "                return -1;",
                   "            for (uint32_t p = 0; p < NVM_ROW_SIZE / NVM_PAGE_SIZE; p++)",
                   "                if (nvm_write_page(row + p * NVM_PAGE_SIZE, ee_row + p * 16))",
                   "                    return -1;", "        }",
                   "        addr = (uint16_t)(addr + n);", "        d += n;",
                   "        len = (uint16_t)(len - n);", "    }", "    return 0;", "}", ""]
        if n["id"]:
            cc += ["void nvm_serial_number(uint32_t id[4])", "{",
                   "    id[0] = *(const volatile uint32_t *)0x0080A00CUL;",
                   "    id[1] = *(const volatile uint32_t *)0x0080A040UL;",
                   "    id[2] = *(const volatile uint32_t *)0x0080A044UL;",
                   "    id[3] = *(const volatile uint32_t *)0x0080A048UL;", "}", "",
                   "uint32_t nvm_device_id(void)", "{", "    return DSU->DID.reg;", "}", ""]
        if n["crc"]:
            cc += ["uint32_t nvm_crc32(const void *addr, uint32_t len)", "{",
                   "    PAC1->WPCLR.reg = 1UL << 1;                /* the DSU writable */",
                   "    DSU->ADDR.reg = (uint32_t)addr;",
                   "    DSU->LENGTH.reg = len & ~3UL;",
                   "    DSU->DATA.reg = 0xFFFFFFFFUL;",
                   "    DSU->STATUSA.reg = DSU_STATUSA_DONE | DSU_STATUSA_BERR;",
                   "    DSU->CTRL.reg = DSU_CTRL_CRC;",
                   "    while (!(DSU->STATUSA.reg & DSU_STATUSA_DONE))", "        ;",
                   "    if (DSU->STATUSA.reg & DSU_STATUSA_BERR)", "        return 0;",
                   "    return ~DSU->DATA.reg;                      /* the final XOR */", "}", ""]
        cc += ["void nvm_init(void)", "{"]
        if n["flash"] or ee:
            cc.append("    NVMCTRL->CTRLB.bit.MANW = 1;")
        cc += _ub("nvm_init") + ["}", ""] + _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    # ── native USB: CDC ACM serial port ──
    # ── USB host (one HID boot keyboard / mouse) ──
    def usb_host(self):
        c = self.c
        u = c["usb"]
        kinds = [k for k, on in (("keyboard", u["host_kbd"]), ("mouse", u["host_mouse"])) if on]
        h = ["/* usb_host_device(): what is plugged in */",
             "#define USB_HOST_NONE 0", "#define USB_HOST_KEYBOARD 1", "#define USB_HOST_MOUSE 2",
             "#define USB_HOST_UNSUPPORTED 3      /* no boot keyboard / mouse interface */",
             "#define USB_HOST_ERROR 4            /* the device did not answer */", "",
             "/* the modifier bits of usb_kbd_read_key() >> 8 */",
             "#define USB_KEY_LCTRL 0x01", "#define USB_KEY_LSHIFT 0x02", "#define USB_KEY_LALT 0x04",
             "#define USB_KEY_LGUI 0x08", "#define USB_KEY_RCTRL 0x10", "#define USB_KEY_RSHIFT 0x20",
             "#define USB_KEY_RALT 0x40", "#define USB_KEY_RGUI 0x80", "",
             "void usb_init(void);",
             "/* call often (the main loop): connection, enumeration, reports */",
             "void usb_host_task(void);",
             "uint8_t usb_host_device(void);",
             "uint16_t usb_host_vid(void);", "uint16_t usb_host_pid(void);",
             "/* 1 for a low-speed device (1.5 Mbit/s: most keyboards and mice) */",
             "uint8_t usb_host_low_speed(void);", "",
             "/* keyboard: the keys pressed, in order */",
             "uint16_t usb_kbd_available(void);",
             "/* the next key as (modifiers << 8) | HID usage, -1 when none waits */",
             "int32_t usb_kbd_read_key(void);",
             "/* the next key with a character (US layout), -1 when none waits; keys "
             "without one are skipped */",
             "int16_t usb_kbd_read(void);",
             "/* the last report: modifiers, 0, up to six keys held */",
             "const uint8_t *usb_kbd_report(void);", "",
             "/* mouse: the movement since the last call; returns 1 when a report came */",
             "uint8_t usb_mouse_read(int16_t *dx, int16_t *dy, int8_t *wheel, uint8_t *buttons);"]
        hdr = _header("usb.h", "USB host for one keyboard or mouse (HID boot protocol)", h)
        cc = _head("usb.c", "USB host on the native USB (PA24 D-, PA25 D+): one "
                   + " or ".join(kinds) + " (HID boot protocol)",
                   ("usb_host_task() does the work (no interrupt): connection, reset, "
                    "enumeration, then the",
                    "reports of the interrupt pipe. Enumeration waits for the device's "
                    "answers (up to a few hundred ms).",
                    "One device straight at the port: no hub. The device's 5 V (VBUS) "
                    "must come from outside.",
                    "The USB registers are defined here (data sheet offsets), so the file "
                    "works with",
                    "the old and the new header style of the SAM D21 device packs.")) + \
            ["#include " + INCLUDES[0], "#include <stddef.h>", "#include <string.h>",
             '#include "system.h"', '#include "usb.h"', ""] + _ub("includes", "") + [""]
        cc += [f"#define USB_KEY_QUEUE {u['key_buf']}",
               f"#define USB_HOST_KEYBOARD_ON {1 if u['host_kbd'] else 0}",
               f"#define USB_HOST_MOUSE_ON {1 if u['host_mouse'] else 0}", ""]
        text = USB_HOST_C
        subs = {"USER_CODE_KEY": _ub("usb_key", "        "),
                "USER_CODE_MOUSE": _ub("usb_mouse", "    "),
                "USER_CODE_DISCONNECTED": _ub("usb_disconnected", "            "),
                "USER_CODE_CONNECTED": _ub("usb_connected", "            "),
                "CLOCK_LINES": _clock_lines("USB", ("APBBMASK", "PM_APBBMASK_USB"))}
        lines = []
        for ln in text.split("\n"):
            key = ln.strip()
            if key in subs:
                lines += subs[key]
            else:
                lines.append(ln)
        cc += lines + _ub("usb_init") + ["}", ""] + _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    def usb(self):
        if self.c["usb"].get("mode") == "host":
            return self.usb_host()
        c = self.c
        u = c["usb"]
        stdio = u["stdio"]
        n = u["rx_buf"]
        h = ["void usb_init(void);",
             "/* 1 while a terminal has the port open (DTR set) */",
             "uint8_t usb_connected(void);",
             "/* the baud rate the terminal set (only information: USB runs at its own "
             "speed) */",
             "uint32_t usb_baud(void);", "",
             "/* the number of bytes that wait */", "uint16_t usb_available(void);",
             "/* the next byte or -1 when none waits */", "int16_t usb_read(void);",
             "/* the next byte (waits for it) */", "uint8_t usb_getc(void);", "",
             "/* sends at once; drops the data while no terminal has the port open */",
             "void usb_write(const uint8_t *data, uint16_t len);",
             "void usb_putc(char c);", "void usb_puts(const char *s);"]
        hdr = _header("usb.h", "USB serial port (CDC ACM) on the native USB", h)
        man, prod = u["manufacturer"], u["product"]
        cc = _head("usb.c", "USB serial port (CDC ACM) on the native USB (PA24 D-, PA25 D+)",
                   ("Endpoints: 0 control, 1 interrupt IN (notifications), 2 bulk OUT, "
                    "3 bulk IN.",
                    "The USB registers are defined here (datasheet offsets), so the file "
                    "works with",
                    "the old and the new header style of the SAM D21 device packs.")) + \
            ["#include " + INCLUDES[0], "#include <stddef.h>", "#include <string.h>"] + \
            (["#include <stdio.h>", "#include <sys/stat.h>"] if stdio else []) + \
            ['#include "usb.h"', ""] + _ub("includes", "") + [""]
        cc += [f"#define USB_VID 0x{u['vid']:04X}", f"#define USB_PID 0x{u['pid']:04X}",
               f'#define USB_MANUFACTURER "{man}"', f'#define USB_PRODUCT "{prod}"',
               f"#define USB_RX_SIZE {n}                /* receive buffer (bytes) */",
               "#define USB_TX_TIMEOUT 400000UL       /* loops a full IN bank may wait "
               "(about 30 ms) */", "",
               "/* ── the USB registers ── */",
               "typedef struct {",
               "    volatile uint8_t EPCFG;",
               "    uint8_t reserved0[3];",
               "    volatile uint8_t EPSTATUSCLR;",
               "    volatile uint8_t EPSTATUSSET;",
               "    volatile const uint8_t EPSTATUS;",
               "    volatile uint8_t EPINTFLAG;",
               "    volatile uint8_t EPINTENCLR;",
               "    volatile uint8_t EPINTENSET;",
               "    uint8_t reserved1[0x16];",
               "} usb_ep_regs_t;", "",
               "typedef struct {",
               "    volatile uint8_t CTRLA;",
               "    uint8_t reserved0;",
               "    volatile const uint8_t SYNCBUSY;",
               "    volatile uint8_t QOSCTRL;",
               "    uint8_t reserved1[4];",
               "    volatile uint16_t CTRLB;",
               "    volatile uint8_t DADD;",
               "    uint8_t reserved2;",
               "    volatile const uint8_t STATUS;",
               "    volatile const uint8_t FSMSTATUS;",
               "    uint8_t reserved3[2];",
               "    volatile const uint16_t FNUM;",
               "    uint8_t reserved4[2];",
               "    volatile uint16_t INTENCLR;",
               "    uint8_t reserved5[2];",
               "    volatile uint16_t INTENSET;",
               "    uint8_t reserved6[2];",
               "    volatile uint16_t INTFLAG;",
               "    uint8_t reserved7[2];",
               "    volatile const uint16_t EPINTSMRY;",
               "    uint8_t reserved8[2];",
               "    volatile uint32_t DESCADD;",
               "    volatile uint16_t PADCAL;",
               "    uint8_t reserved9[0xD6];",
               "    usb_ep_regs_t EP[8];",
               "} usb_regs_t;", "",
               "/* an endpoint bank in RAM (bank 0: OUT, bank 1: IN) */",
               "typedef struct {",
               "    volatile uint32_t ADDR;",
               "    volatile uint32_t PCKSIZE;",
               "    volatile uint16_t EXTREG;",
               "    volatile uint8_t STATUS_BK;",
               "    uint8_t reserved[5];",
               "} usb_bank_t;", "",
               "_Static_assert(offsetof(usb_regs_t, PADCAL) == 0x28, \"USB register "
               "layout\");",
               "_Static_assert(offsetof(usb_regs_t, EP) == 0x100, \"USB register layout\");",
               "_Static_assert(sizeof(usb_ep_regs_t) == 0x20, \"USB register layout\");",
               "_Static_assert(sizeof(usb_bank_t) == 0x10, \"USB register layout\");", "",
               "#define USBR ((usb_regs_t *)0x41005000UL)",
               "#define CTRLA_SWRST 0x01",
               "#define CTRLA_ENABLE 0x02",
               "#define CTRLB_DETACH 0x0001",
               "#define DADD_ADDEN 0x80",
               "#define INT_SOF 0x0004",
               "#define INT_EORST 0x0008",
               "#define EP_DTGLOUT 0x01",
               "#define EP_DTGLIN 0x02",
               "#define EP_STALLRQ0 0x10",
               "#define EP_STALLRQ1 0x20",
               "#define EP_BK0RDY 0x40",
               "#define EP_BK1RDY 0x80",
               "#define EP_TRCPT0 0x01",
               "#define EP_TRCPT1 0x02",
               "#define EP_RXSTP 0x10",
               "#define PCK_SIZE64 (3UL << 28)",
               "#define PCK_SIZE8 (0UL << 28)",
               "#define PCK_MULTI(n) ((uint32_t)(n) << 14)",
               "#define PCK_COUNT_MASK 0x3FFFUL", "",
               "/* ── descriptors ── */",
               "static const uint8_t dev_desc[18] = {",
               "    18, 1, 0x00, 0x02,          /* USB 2.0 */",
               "    0xEF, 0x02, 0x01,           /* composite with an interface association "
               "*/",
               "    64,                         /* endpoint 0 size */",
               "    USB_VID & 0xFF, USB_VID >> 8, USB_PID & 0xFF, USB_PID >> 8,",
               "    0x00, 0x01,                 /* device release 1.00 */",
               "    1, 2, " + ("3" if u["serial"] else "0") +
               ",                    /* manufacturer, product, serial number strings */",
               "    1                           /* one configuration */",
               "};", "",
               "static const uint8_t cfg_desc[75] = {",
               "    9, 2, 75, 0, 2, 1, 0, 0x80, 250,        /* 2 interfaces, bus "
               "powered, 500 mA */",
               "    8, 11, 0, 2, 0x02, 0x02, 0x01, 0,       /* interface association: "
               "CDC ACM */",
               "    9, 4, 0, 0, 1, 0x02, 0x02, 0x01, 0,     /* interface 0: "
               "communication */",
               "    5, 0x24, 0x00, 0x10, 0x01,              /* CDC header 1.10 */",
               "    5, 0x24, 0x01, 0x00, 1,                 /* call management: data "
               "interface 1 */",
               "    4, 0x24, 0x02, 0x02,                    /* ACM: line coding, "
               "control line state */",
               "    5, 0x24, 0x06, 0, 1,                    /* union: 0 controls 1 */",
               "    7, 5, 0x81, 0x03, 8, 0, 16,             /* EP1 IN interrupt, 8 "
               "bytes */",
               "    9, 4, 1, 0, 2, 0x0A, 0x00, 0x00, 0,     /* interface 1: data */",
               "    7, 5, 0x02, 0x02, 64, 0, 0,             /* EP2 OUT bulk, 64 bytes "
               "*/",
               "    7, 5, 0x83, 0x02, 64, 0, 0              /* EP3 IN bulk, 64 bytes */",
               "};", "",
               "/* ── state ── */",
               "static usb_bank_t ep_desc[4][2] __attribute__((aligned(4)));",
               "static uint8_t ep0_out_buf[64] __attribute__((aligned(4)));",
               "static uint8_t ep0_in_buf[64] __attribute__((aligned(4)));",
               "static uint8_t acm_buf[8] __attribute__((aligned(4)));",
               "static uint8_t out_buf[64] __attribute__((aligned(4)));",
               "static uint8_t in_buf[64] __attribute__((aligned(4)));",
               "static uint8_t str_buf[2 + 2 * 40];", "",
               "static volatile uint8_t usb_config;          /* the configuration the "
               "host set (0: none) */",
               "static volatile uint8_t usb_line_state;      /* bit 0 DTR, bit 1 RTS */",
               "static uint8_t line_coding[7] = {0x00, 0xC2, 0x01, 0x00, 0, 0, 8};   /* "
               "115200 8N1 */",
               "static uint8_t new_address;                  /* SET_ADDRESS: 0x80 | "
               "address until the status stage */",
               "static uint8_t ep0_out_request;              /* a request whose data comes "
               "in the OUT stage */",
               "static const uint8_t *ep0_data;              /* what endpoint 0 still has "
               "to send */",
               "static uint16_t ep0_left;",
               "static uint8_t ep0_active, ep0_zlp;",
               "static volatile uint8_t rx_buf[USB_RX_SIZE];",
               "static volatile uint16_t rx_head, rx_tail;",
               "static volatile uint8_t out_held;            /* a packet waits for room in "
               "rx_buf */",
               "static uint8_t tx_stalled;                   /* the host did not take the "
               "last packet */"]
        if u["touch"]:
            cc += ["static volatile uint16_t reset_ms;         /* 1200 baud reset: ms to "
                   "the reset */"]
        cc += [""]
        # endpoint 0
        cc += ["static void ep0_arm_out(void)", "{",
               "    ep_desc[0][0].PCKSIZE = PCK_SIZE64 | PCK_MULTI(64);",
               "    USBR->EP[0].EPSTATUSCLR = EP_BK0RDY;", "}", "",
               "static void ep0_chunk(void)", "{",
               "    uint16_t n = ep0_left > 64 ? 64 : ep0_left;",
               "    if (n)", "        memcpy(ep0_in_buf, ep0_data, n);",
               "    ep0_data += n;", "    ep0_left = (uint16_t)(ep0_left - n);",
               "    if (n < 64)", "        ep0_zlp = 0;                /* a short packet "
               "ends it */",
               "    ep_desc[0][1].PCKSIZE = PCK_SIZE64 | n;",
               "    USBR->EP[0].EPSTATUSSET = EP_BK1RDY;", "}", "",
               "/* sends at most wlen bytes in the IN data stage of a control request */",
               "static void ep0_send(const void *data, uint16_t len, uint16_t wlen)", "{",
               "    if (len > wlen)", "        len = wlen;",
               "    ep0_data = (const uint8_t *)data;", "    ep0_left = len;",
               "    ep0_zlp = (uint8_t)(len < wlen && len % 64 == 0 && len);",
               "    ep0_active = 1;", "    ep0_chunk();", "}", "",
               "static void ep0_status(void)", "{", "    ep0_send(NULL, 0, 0);", "}", "",
               "static void ep0_stall(void)", "{",
               "    USBR->EP[0].EPSTATUSSET = EP_STALLRQ0 | EP_STALLRQ1;", "}", "",
               "/* a string descriptor of an ASCII text */",
               "static uint16_t string_desc(const char *s)", "{", "    uint16_t n = 0;",
               "    while (s[n] && n < 40) {",
               "        str_buf[2 + 2 * n] = (uint8_t)s[n];",
               "        str_buf[3 + 2 * n] = 0;", "        n++;", "    }",
               "    str_buf[0] = (uint8_t)(2 + 2 * n);", "    str_buf[1] = 3;",
               "    return str_buf[0];", "}", ""]
        if u["serial"]:
            cc += ["/* the serial number: the chip's 128 bit unique ID in hex */",
                   "static uint16_t serial_desc(void)", "{",
                   "    static const uint32_t addr[4] = {0x0080A00CUL, 0x0080A040UL, "
                   "0x0080A044UL, 0x0080A048UL};",
                   "    char s[33];", "    for (int w = 0; w < 4; w++) {",
                   "        uint32_t v = *(const volatile uint32_t *)addr[w];",
                   "        for (int i = 0; i < 8; i++) {",
                   "            uint8_t d = (uint8_t)((v >> (28 - 4 * i)) & 0xF);",
                   "            s[w * 8 + i] = (char)(d < 10 ? '0' + d : 'A' + d - 10);",
                   "        }", "    }", "    s[32] = 0;", "    return string_desc(s);",
                   "}", ""]
        cc += ["/* the endpoints of the configuration */",
               "static void configure(void)", "{",
               "    USBR->EP[1].EPCFG = 0x40;                   /* bank 1: interrupt IN */",
               "    ep_desc[1][1].ADDR = (uint32_t)acm_buf;",
               "    ep_desc[1][1].PCKSIZE = PCK_SIZE8;",
               "    USBR->EP[1].EPSTATUSCLR = EP_BK1RDY | EP_DTGLIN;",
               "    USBR->EP[2].EPCFG = 0x03;                   /* bank 0: bulk OUT */",
               "    ep_desc[2][0].ADDR = (uint32_t)out_buf;",
               "    ep_desc[2][0].PCKSIZE = PCK_SIZE64 | PCK_MULTI(64);",
               "    USBR->EP[2].EPINTENSET = EP_TRCPT0;",
               "    USBR->EP[2].EPSTATUSCLR = EP_BK0RDY | EP_DTGLOUT;   /* ready to "
               "receive */",
               "    USBR->EP[3].EPCFG = 0x30;                   /* bank 1: bulk IN */",
               "    ep_desc[3][1].ADDR = (uint32_t)in_buf;",
               "    ep_desc[3][1].PCKSIZE = PCK_SIZE64;",
               "    USBR->EP[3].EPSTATUSCLR = EP_BK1RDY | EP_DTGLIN;",
               "    out_held = 0;", "    tx_stalled = 0;", "}", ""]
        if u["touch"]:
            cc += ["/* the line state or baud rate changed: 1200 baud with DTR dropped "
                   "resets into the",
                   "   bootloader (how the Arduino tools and SimpleAVR start an upload) */",
                   "static void check_touch(void)", "{",
                   "    uint32_t baud = (uint32_t)line_coding[0] | ((uint32_t)line_coding[1] "
                   "<< 8) |",
                   "                    ((uint32_t)line_coding[2] << 16) | "
                   "((uint32_t)line_coding[3] << 24);",
                   "    if (baud == 1200 && !(usb_line_state & 1)) {",
                   "        reset_ms = 250;                     /* time for the status "
                   "stage */",
                   "        USBR->INTENSET = INT_SOF;           /* counted in the 1 ms "
                   "start of frames */",
                   "    } else if (reset_ms) {", "        reset_ms = 0;",
                   "        USBR->INTENCLR = INT_SOF;", "    }", "}", ""]
        touch = "            check_touch();" if u["touch"] else None
        cc += ["static void setup(const uint8_t *s)", "{",
               "    uint8_t type = s[0], req = s[1];",
               "    uint16_t value = (uint16_t)(s[2] | (s[3] << 8));",
               "    uint16_t index = (uint16_t)(s[4] | (s[5] << 8));",
               "    uint16_t len = (uint16_t)(s[6] | (s[7] << 8));",
               "    static uint8_t reply[2];",
               "    if ((type & 0x60) == 0x00) {                /* standard */",
               "        switch (req) {",
               "        case 6:                                 /* GET_DESCRIPTOR */",
               "            switch (value >> 8) {",
               "            case 1:", "                ep0_send(dev_desc, sizeof dev_desc, "
               "len);", "                return;",
               "            case 2:", "                ep0_send(cfg_desc, sizeof cfg_desc, "
               "len);", "                return;",
               "            case 3:", "                switch (value & 0xFF) {",
               "                case 0:", "                    str_buf[0] = 4;",
               "                    str_buf[1] = 3;",
               "                    str_buf[2] = 0x09;          /* English (US) */",
               "                    str_buf[3] = 0x04;",
               "                    ep0_send(str_buf, 4, len);", "                    return;",
               "                case 1:",
               "                    ep0_send(str_buf, string_desc(USB_MANUFACTURER), len);",
               "                    return;", "                case 2:",
               "                    ep0_send(str_buf, string_desc(USB_PRODUCT), len);",
               "                    return;"]
        if u["serial"]:
            cc += ["                case 3:",
                   "                    ep0_send(str_buf, serial_desc(), len);",
                   "                    return;"]
        cc += ["                }", "                break;", "            }",
               "            break;                              /* a full speed device "
               "has no qualifier */",
               "        case 5:                                 /* SET_ADDRESS: after the "
               "status stage */",
               "            new_address = (uint8_t)(0x80 | (value & 0x7F));",
               "            ep0_status();", "            return;",
               "        case 9:                                 /* SET_CONFIGURATION */",
               "            usb_config = (uint8_t)value;", "            if (usb_config)",
               "                configure();", "            ep0_status();",
               "            return;",
               "        case 8:                                 /* GET_CONFIGURATION */",
               "            reply[0] = usb_config;", "            ep0_send(reply, 1, len);",
               "            return;",
               "        case 0:                                 /* GET_STATUS */",
               "            reply[0] = reply[1] = 0;", "            if ((type & 0x1F) == 2 && "
               "(index & 0x0F) < 4)",
               "                reply[0] = (USBR->EP[index & 0x0F].EPSTATUS & ((index & 0x80) "
               "? EP_STALLRQ1 : EP_STALLRQ0)) ? 1 : 0;",
               "            ep0_send(reply, 2, len);", "            return;",
               "        case 1:                                 /* CLEAR_FEATURE */",
               "        case 3:                                 /* SET_FEATURE */",
               "            if ((type & 0x1F) == 2 && value == 0 && (index & 0x0F) && "
               "(index & 0x0F) < 4) {",
               "                uint8_t ep = index & 0x0F;      /* ENDPOINT_HALT */",
               "                uint8_t bits = (index & 0x80) ? EP_STALLRQ1 : EP_STALLRQ0;",
               "                if (req == 3)", "                    USBR->EP[ep].EPSTATUSSET = "
               "bits;",
               "                else", "                    USBR->EP[ep].EPSTATUSCLR = "
               "(uint8_t)(bits | ((index & 0x80) ? EP_DTGLIN : EP_DTGLOUT));",
               "            }", "            ep0_status();", "            return;",
               "        case 10:                                /* GET_INTERFACE */",
               "            reply[0] = 0;", "            ep0_send(reply, 1, len);",
               "            return;",
               "        case 11:                                /* SET_INTERFACE */",
               "            ep0_status();", "            return;", "        }",
               "    } else if ((type & 0x60) == 0x20) {         /* CDC class */",
               "        switch (req) {",
               "        case 0x20:                              /* SET_LINE_CODING: data "
               "follows */",
               "            ep0_out_request = req;", "            return;",
               "        case 0x21:                              /* GET_LINE_CODING */",
               "            ep0_send(line_coding, 7, len);", "            return;",
               "        case 0x22:                              /* SET_CONTROL_LINE_STATE "
               "*/",
               "            usb_line_state = (uint8_t)value;"] + \
            ([touch] if touch else []) + \
            ["            ep0_status();", "            return;",
             "        case 0x23:                              /* SEND_BREAK */",
             "            ep0_status();", "            return;", "        }", "    }",
             "    ep0_stall();", "}", ""]
        # OUT data into the ring buffer
        cc += ["/* a received packet into rx_buf; 0 when there is no room yet */",
               "static uint8_t take_out(void)", "{",
               "    uint16_t n = (uint16_t)(ep_desc[2][0].PCKSIZE & PCK_COUNT_MASK);",
               "    uint16_t used = (uint16_t)((rx_head + USB_RX_SIZE - rx_tail) % "
               "USB_RX_SIZE);",
               "    if (n > USB_RX_SIZE - 1 - used)", "        return 0;",
               "    for (uint16_t i = 0; i < n; i++) {", "        rx_buf[rx_head] = out_buf[i];",
               "        rx_head = (uint16_t)((rx_head + 1) % USB_RX_SIZE);", "    }"] + \
            _ub("usb_rx") + \
            ["    ep_desc[2][0].PCKSIZE = PCK_SIZE64 | PCK_MULTI(64);",
             "    USBR->EP[2].EPSTATUSCLR = EP_BK0RDY;          /* ready for the next */",
             "    return 1;", "}", "",
             "static void bus_reset(void)", "{", "    USBR->DADD = 0;", "    usb_config = 0;",
             "    usb_line_state = 0;", "    ep0_active = 0;", "    ep0_out_request = 0;",
             "    new_address = 0;", "    for (int i = 1; i < 8; i++)",
             "        USBR->EP[i].EPCFG = 0;",
             "    USBR->EP[0].EPCFG = 0x11;                   /* control, both banks */",
             "    ep_desc[0][0].ADDR = (uint32_t)ep0_out_buf;",
             "    ep_desc[0][1].ADDR = (uint32_t)ep0_in_buf;",
             "    ep_desc[0][1].PCKSIZE = PCK_SIZE64;",
             "    USBR->EP[0].EPINTENSET = EP_RXSTP | EP_TRCPT0 | EP_TRCPT1;",
             "    ep0_arm_out();", "}", "",
             "void USB_Handler(void)", "{", "    uint16_t f = USBR->INTFLAG;",
             "    if (f & INT_EORST) {", "        USBR->INTFLAG = INT_EORST;",
             "        bus_reset();", "    }"]
        if u["touch"]:
            cc += ["    if (f & INT_SOF) {", "        USBR->INTFLAG = INT_SOF;",
                   "        if (reset_ms && --reset_ms == 0) {",
                   "            /* the Arduino SAMD bootloader stays in the bootloader on "
                   "this word at the",
                   "               end of the RAM (as after a double press on RESET) */",
                   "            *(volatile uint32_t *)(0x20000000UL + 0x8000UL - 4) = "
                   "0x07738135UL;",
                   "            NVIC_SystemReset();", "        }", "    }"]
        cc += ["    uint8_t e0 = USBR->EP[0].EPINTFLAG;",
               "    if (e0 & EP_RXSTP) {                        /* SETUP */",
               "        uint8_t s[8];", "        memcpy(s, ep0_out_buf, 8);",
               "        USBR->EP[0].EPINTFLAG = EP_RXSTP | EP_TRCPT0 | EP_TRCPT1;",
               "        USBR->EP[0].EPSTATUSCLR = EP_BK1RDY;    /* drop what was not sent */",
               "        ep0_active = 0;", "        ep0_out_request = 0;",
               "        setup(s);", "        ep0_arm_out();", "    } else {",
               "        if (e0 & EP_TRCPT0) {                   /* OUT: data or status */",
               "            USBR->EP[0].EPINTFLAG = EP_TRCPT0;",
               "            if (ep0_out_request == 0x20) {      /* the line coding */",
               "                memcpy(line_coding, ep0_out_buf, 7);",
               "                ep0_out_request = 0;"] + \
            (["    " + touch] if touch else []) + \
            ["                ep0_status();", "            }", "            ep0_arm_out();",
             "        }",
             "        if (e0 & EP_TRCPT1) {                   /* IN sent */",
             "            USBR->EP[0].EPINTFLAG = EP_TRCPT1;",
             "            if (new_address) {",
             "                USBR->DADD = (uint8_t)(DADD_ADDEN | (new_address & 0x7F));",
             "                new_address = 0;", "            }",
             "            if (ep0_active) {",
             "                if (ep0_left || ep0_zlp) {",
             "                    if (!ep0_left)", "                        ep0_zlp = 0;",
             "                    ep0_chunk();", "                } else {",
             "                    ep0_active = 0;", "                }", "            }",
             "        }", "    }",
             "    if (USBR->EP[2].EPINTFLAG & EP_TRCPT0) {    /* bulk OUT: data from the "
             "host */",
             "        USBR->EP[2].EPINTFLAG = EP_TRCPT0;", "        if (!take_out())",
             "            out_held = 1;                       /* NAK until usb_read() made "
             "room */",
             "    }", "}", ""]
        # init and API
        cc += ["void usb_init(void)", "{",
               "    PM->AHBMASK.reg |= PM_AHBMASK_USB;"] + \
            _clock_lines("USB", ("APBBMASK", "PM_APBBMASK_USB")) + \
            ["    /* PA24 D-, PA25 D+: function G (USB) */",
             "    PORT->Group[0].PINCFG[24].reg = PORT_PINCFG_PMUXEN;",
             "    PORT->Group[0].PINCFG[25].reg = PORT_PINCFG_PMUXEN;",
             "    PORT->Group[0].PMUX[12].reg = PORT_PMUX_PMUXE(6) | PORT_PMUX_PMUXO(6);",
             "    USBR->CTRLA = CTRLA_SWRST;", "    while (USBR->SYNCBUSY & CTRLA_SWRST)",
             "        ;",
             "    /* the pads' factory calibration (NVM software calibration row) */",
             "    uint32_t cal = *(const volatile uint32_t *)0x00806024UL;",
             "    uint32_t transn = (cal >> 13) & 0x1F, transp = (cal >> 18) & 0x1F, "
             "trim = (cal >> 23) & 0x07;",
             "    if (transn == 0x1F)", "        transn = 5;", "    if (transp == 0x1F)",
             "        transp = 29;", "    if (trim == 0x07)", "        trim = 3;",
             "    USBR->PADCAL = (uint16_t)(transp | (transn << 6) | (trim << 12));",
             "    USBR->DESCADD = (uint32_t)ep_desc;",
             "    USBR->CTRLA = CTRLA_ENABLE;                 /* device mode */",
             "    while (USBR->SYNCBUSY & CTRLA_ENABLE)", "        ;",
             "    USBR->INTENSET = INT_EORST;", "    NVIC_EnableIRQ(USB_IRQn);",
             "    USBR->CTRLB = 0;                            /* full speed, attach */"]
        if stdio:
            cc += ["    setvbuf(stdout, NULL, _IONBF, 0);     /* printf() sends at once */"]
        cc += _ub("usb_init") + ["}", "",
                                 "uint8_t usb_connected(void)", "{",
                                 "    return usb_config && (usb_line_state & 1);", "}", "",
                                 "uint32_t usb_baud(void)", "{",
                                 "    return (uint32_t)line_coding[0] | "
                                 "((uint32_t)line_coding[1] << 8) |",
                                 "           ((uint32_t)line_coding[2] << 16) | "
                                 "((uint32_t)line_coding[3] << 24);", "}", "",
                                 "uint16_t usb_available(void)", "{",
                                 "    return (uint16_t)((rx_head + USB_RX_SIZE - rx_tail) % "
                                 "USB_RX_SIZE);", "}", "",
                                 "int16_t usb_read(void)", "{",
                                 "    if (rx_head == rx_tail)", "        return -1;",
                                 "    uint8_t b = rx_buf[rx_tail];",
                                 "    rx_tail = (uint16_t)((rx_tail + 1) % USB_RX_SIZE);",
                                 "    if (out_held) {                 /* room for the "
                                 "packet that waits? */",
                                 "        NVIC_DisableIRQ(USB_IRQn);",
                                 "        if (out_held && take_out())",
                                 "            out_held = 0;",
                                 "        NVIC_EnableIRQ(USB_IRQn);", "    }",
                                 "    return b;", "}", "",
                                 "uint8_t usb_getc(void)", "{", "    int16_t b;",
                                 "    while ((b = usb_read()) < 0)", "        ;",
                                 "    return (uint8_t)b;", "}", "",
                                 "/* waits until the IN bank is free; 0 when the host does "
                                 "not take it */",
                                 "static uint8_t in_wait(void)", "{",
                                 "    uint32_t t = tx_stalled ? 1 : USB_TX_TIMEOUT;",
                                 "    while (USBR->EP[3].EPSTATUS & EP_BK1RDY) {",
                                 "        if (!usb_config || --t == 0) {",
                                 "            tx_stalled = 1;", "            return 0;",
                                 "        }", "    }", "    tx_stalled = 0;",
                                 "    return 1;", "}", "",
                                 "static void in_send(const uint8_t *data, uint16_t n)",
                                 "{", "    if (n)", "        memcpy(in_buf, data, n);",
                                 "    ep_desc[3][1].PCKSIZE = PCK_SIZE64 | n;",
                                 "    USBR->EP[3].EPSTATUSSET = EP_BK1RDY;", "}", "",
                                 "void usb_write(const uint8_t *data, uint16_t len)", "{",
                                 "    if (!usb_connected())", "        return;",
                                 "    while (len) {",
                                 "        uint16_t n = len > 64 ? 64 : len;",
                                 "        if (!in_wait())", "            return;",
                                 "        in_send(data, n);", "        data += n;",
                                 "        len = (uint16_t)(len - n);",
                                 "        if (!len && n == 64 && in_wait())",
                                 "            in_send(NULL, 0);       /* a full packet "
                                 "ends with an empty one */",
                                 "    }", "}", "",
                                 "void usb_putc(char c)", "{",
                                 "    usb_write((const uint8_t *)&c, 1);", "}", "",
                                 "void usb_puts(const char *s)", "{",
                                 "    usb_write((const uint8_t *)s, (uint16_t)strlen(s));",
                                 "}", ""]
        if stdio:
            cc += _newlib_lines("usb_putc", "usb_getc", True)
        cc += _ub("functions", "") + [""]
        return hdr, "\n".join(cc)

    def main(self, mods):
        m = _head("main.c", f"{device_name(self.c)} (Arduino {BOARDS[self.tg][0]})")
        m += ["#include " + INCLUDES[0], '#include "board.h"', '#include "system.h"'] + \
            [f'#include "{x}.h"' for x in mods] + [""] + _ub("includes", "") + ["",
              "int main(void)", "{", "    system_init();"] + _ub("main_init") + [
              "", "    while (1) {"] + (
                  ["        usb_host_task();              /* the USB host's work */"]
                  if "usb" in mods and self.c["usb"].get("mode") == "host" else []) + \
            _ub("main_loop", "        ") + ["    }", "}", ""]
        return "\n".join(m)


def modules(cfg, lang="c"):
    out = ["gpio"]
    for m in ("evsys", "dma"):
        if used(cfg, m):
            out.append(m)
    sp = sercom_plan(cfg)
    for m in ("uart", "spi", "i2c"):
        if used(cfg, m) and m in sp:
            out.append(m)
    if any(used(cfg, t) for t in TIMERS):
        out.append("timer")
    for m in ("rtc", "adc", "ac", "dac", "i2s", "usb", "nvm"):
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
    if header_style(cfg) == "dfp3":
        files = {n: to_dfp3(t) for n, t in files.items()}
    files.update(ssd.generate(sys.modules[__name__], cfg, cpu_hz(cfg)))   # no registers
    files.update(nrf.generate(sys.modules[__name__], cfg, cpu_hz(cfg)))
    if "main.c" in files and "ssd1306.c" in files:
        files["main.c"] = ssd.add_to_main(files["main.c"])
    if "main.c" in files and "nrf24.c" in files:
        files["main.c"] = nrf.add_to_main(files["main.c"])
    return files
