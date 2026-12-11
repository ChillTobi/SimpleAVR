"""SSD1306 OLED driver for the code generators.

One driver for every target: it sits on the I2C (TWI, or the USI of an ATtiny) or the SPI
master that the settings already make, so it only needs that bus (and for SPI the D/C pin,
optionally CS and RES, as GPIO outputs with labels). Made: ssd1306.c / ssd1306.h.

The generators call:
    defaults()                      the settings, cfg["ssd1306"]
    used(cfg)                       the driver is made
    buses(gen, cfg)                 [(instance, 'i2c' / 'spi', text)] that can carry it
    check(gen, cfg, f_cpu, ram)     [(level, text)]
    generate(gen, cfg, f_cpu)       {file name: text}
    add_to_main(text)               main.c that includes the driver and calls ssd1306_init()
gen is the generator module (simpleavr_codegen, _mega, _dx or _samd).
"""

SIZES = (("128x64", "128 x 64 (0.96\" and 1.3\" modules)"), ("128x32", "128 x 32 (0.91\")"),
         ("96x16", "96 x 16"), ("72x40", "72 x 40 (0.42\")"), ("64x48", "64 x 48 (0.66\")"),
         ("64x32", "64 x 32 (0.49\")"))
# the column of the panel's first pixel in the 128 columns of the controller
COL_OFFSET = {"128x64": 0, "128x32": 0, "96x16": 0, "72x40": 28, "64x48": 32, "64x32": 32}

FONT = (
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x5F, 0x00, 0x00, 0x00, 0x07, 0x00, 0x07, 0x00,
    0x14, 0x7F, 0x14, 0x7F, 0x14, 0x24, 0x2A, 0x7F, 0x2A, 0x12, 0x23, 0x13, 0x08, 0x64, 0x62,
    0x36, 0x49, 0x55, 0x22, 0x50, 0x00, 0x05, 0x03, 0x00, 0x00, 0x00, 0x1C, 0x22, 0x41, 0x00,
    0x00, 0x41, 0x22, 0x1C, 0x00, 0x14, 0x08, 0x3E, 0x08, 0x14, 0x08, 0x08, 0x3E, 0x08, 0x08,
    0x00, 0x50, 0x30, 0x00, 0x00, 0x08, 0x08, 0x08, 0x08, 0x08, 0x00, 0x60, 0x60, 0x00, 0x00,
    0x20, 0x10, 0x08, 0x04, 0x02, 0x3E, 0x51, 0x49, 0x45, 0x3E, 0x00, 0x42, 0x7F, 0x40, 0x00,
    0x42, 0x61, 0x51, 0x49, 0x46, 0x21, 0x41, 0x45, 0x4B, 0x31, 0x18, 0x14, 0x12, 0x7F, 0x10,
    0x27, 0x45, 0x45, 0x45, 0x39, 0x3C, 0x4A, 0x49, 0x49, 0x30, 0x01, 0x71, 0x09, 0x05, 0x03,
    0x36, 0x49, 0x49, 0x49, 0x36, 0x06, 0x49, 0x49, 0x29, 0x1E, 0x00, 0x36, 0x36, 0x00, 0x00,
    0x00, 0x56, 0x36, 0x00, 0x00, 0x08, 0x14, 0x22, 0x41, 0x00, 0x14, 0x14, 0x14, 0x14, 0x14,
    0x00, 0x41, 0x22, 0x14, 0x08, 0x02, 0x01, 0x51, 0x09, 0x06, 0x32, 0x49, 0x79, 0x41, 0x3E,
    0x7E, 0x11, 0x11, 0x11, 0x7E, 0x7F, 0x49, 0x49, 0x49, 0x36, 0x3E, 0x41, 0x41, 0x41, 0x22,
    0x7F, 0x41, 0x41, 0x22, 0x1C, 0x7F, 0x49, 0x49, 0x49, 0x41, 0x7F, 0x09, 0x09, 0x09, 0x01,
    0x3E, 0x41, 0x49, 0x49, 0x7A, 0x7F, 0x08, 0x08, 0x08, 0x7F, 0x00, 0x41, 0x7F, 0x41, 0x00,
    0x20, 0x40, 0x41, 0x3F, 0x01, 0x7F, 0x08, 0x14, 0x22, 0x41, 0x7F, 0x40, 0x40, 0x40, 0x40,
    0x7F, 0x02, 0x0C, 0x02, 0x7F, 0x7F, 0x04, 0x08, 0x10, 0x7F, 0x3E, 0x41, 0x41, 0x41, 0x3E,
    0x7F, 0x09, 0x09, 0x09, 0x06, 0x3E, 0x41, 0x51, 0x21, 0x5E, 0x7F, 0x09, 0x19, 0x29, 0x46,
    0x46, 0x49, 0x49, 0x49, 0x31, 0x01, 0x01, 0x7F, 0x01, 0x01, 0x3F, 0x40, 0x40, 0x40, 0x3F,
    0x1F, 0x20, 0x40, 0x20, 0x1F, 0x3F, 0x40, 0x38, 0x40, 0x3F, 0x63, 0x14, 0x08, 0x14, 0x63,
    0x07, 0x08, 0x70, 0x08, 0x07, 0x61, 0x51, 0x49, 0x45, 0x43, 0x00, 0x7F, 0x41, 0x41, 0x00,
    0x02, 0x04, 0x08, 0x10, 0x20, 0x00, 0x41, 0x41, 0x7F, 0x00, 0x04, 0x02, 0x01, 0x02, 0x04,
    0x40, 0x40, 0x40, 0x40, 0x40, 0x00, 0x01, 0x02, 0x04, 0x00, 0x20, 0x54, 0x54, 0x54, 0x78,
    0x7F, 0x48, 0x44, 0x44, 0x38, 0x38, 0x44, 0x44, 0x44, 0x20, 0x38, 0x44, 0x44, 0x48, 0x7F,
    0x38, 0x54, 0x54, 0x54, 0x18, 0x08, 0x7E, 0x09, 0x01, 0x02, 0x0C, 0x52, 0x52, 0x52, 0x3E,
    0x7F, 0x08, 0x04, 0x04, 0x78, 0x00, 0x44, 0x7D, 0x40, 0x00, 0x20, 0x40, 0x44, 0x3D, 0x00,
    0x7F, 0x10, 0x28, 0x44, 0x00, 0x00, 0x41, 0x7F, 0x40, 0x00, 0x7C, 0x04, 0x18, 0x04, 0x78,
    0x7C, 0x08, 0x04, 0x04, 0x78, 0x38, 0x44, 0x44, 0x44, 0x38, 0x7C, 0x14, 0x14, 0x14, 0x08,
    0x08, 0x14, 0x14, 0x18, 0x7C, 0x7C, 0x08, 0x04, 0x04, 0x08, 0x48, 0x54, 0x54, 0x54, 0x20,
    0x04, 0x3F, 0x44, 0x40, 0x20, 0x3C, 0x40, 0x40, 0x20, 0x7C, 0x1C, 0x20, 0x40, 0x20, 0x1C,
    0x3C, 0x40, 0x30, 0x40, 0x3C, 0x44, 0x28, 0x10, 0x28, 0x44, 0x0C, 0x50, 0x50, 0x50, 0x3C,
    0x44, 0x64, 0x54, 0x4C, 0x44, 0x00, 0x08, 0x36, 0x41, 0x00, 0x00, 0x00, 0x7F, 0x00, 0x00,
    0x00, 0x41, 0x36, 0x08, 0x00, 0x08, 0x04, 0x08, 0x10, 0x08, 0x00, 0x06, 0x09, 0x09, 0x06)
assert len(FONT) == 96 * 5


def defaults():
    return {"on": False, "bus": "", "address": 0x3C, "size": "128x64", "offset": -1,
            "buffer": True, "vcc": "internal", "flip": False, "contrast": 0x7F,
            "dc": "OLED_DC", "cs": "OLED_CS", "res": "OLED_RES"}


def used(cfg):
    return bool(cfg.get("ssd1306", {}).get("on"))


def size(cfg):
    w, h = cfg["ssd1306"]["size"].split("x")
    return int(w), int(h)


def offset(cfg):
    s = cfg["ssd1306"]
    return COL_OFFSET[s["size"]] if s["offset"] < 0 else s["offset"]


def buffer_bytes(cfg):
    w, h = size(cfg)
    return w * h // 8 if cfg["ssd1306"]["buffer"] else 0


def _kind(gen):
    n = gen.__name__.rsplit(".", 1)[-1]
    return {"simpleavr_codegen": "classic", "simpleavr_codegen_mega": "mega",
            "simpleavr_codegen_dx": "dx", "simpleavr_codegen_samd": "samd"}[n]


def buses(gen, cfg):
    """The bus masters of the settings: [(instance, 'i2c' / 'spi', text)]."""
    k = _kind(gen)
    out = []
    if k == "classic":
        for i in ("i2c", "i2c1"):
            if i in gen.periphs(cfg) and gen.used(cfg, i) and cfg[i]["role"] == "master":
                out.append((i, "i2c", f"{i.upper()} ({'USI' if gen.is_tiny(cfg) else 'TWI'})"))
        for i in ("spi", "spi1"):
            if i in gen.periphs(cfg) and gen.used(cfg, i) and cfg[i]["role"] == "master":
                out.append((i, "spi", f"{i.upper()}" + (" (USI)" if gen.is_tiny(cfg) else "")))
    elif k == "mega":
        if gen.used(cfg, "twi"):
            out.append(("twi", "i2c", "TWI (I2C)"))
        if gen.used(cfg, "spi"):
            out.append(("spi", "spi", "SPI"))
    elif k == "dx":
        for i in gen.TWIS:
            if gen.has(cfg, i) and gen.used(cfg, i) and cfg[i].get("role", "host") == "host":
                out.append((i, "i2c", f"{i.upper()} (I2C)"))
        for i in gen.SPIS:
            if gen.has(cfg, i) and gen.used(cfg, i) and cfg[i].get("role", "host") == "host":
                out.append((i, "spi", i.upper()))
    else:
        if gen.used(cfg, "i2c") and cfg["i2c"].get("role", "master") == "master":
            out.append(("i2c", "i2c", "I2C"))
        if gen.used(cfg, "spi") and cfg["spi"].get("role", "master") == "master":
            out.append(("spi", "spi", "SPI"))
    return out


def bus(gen, cfg):
    """(instance, kind) the driver uses, or None: the chosen one, else the first master."""
    bs = buses(gen, cfg)
    want = cfg["ssd1306"]["bus"]
    for i, kd, _ in bs:
        if i == want:
            return i, kd
    if not want and bs:
        return bs[0][:2]
    return None


def _labels(gen, cfg):
    """{label: pin} of the GPIO outputs."""
    pins = gen.target_pins(cfg["target"])
    return {pc["label"]: p for p, pc in cfg["pins"].items()
            if p in pins and pc["func"] == "gpio_out" and pc.get("label")}


def _bus_text(gen):
    return {"classic": "the I2C (SDA, SCL) or the SPI (SCK, MOSI)",
            "mega": "the TWI (SDA, SCL) or the SPI (SCK, MOSI)",
            "dx": "a TWI (SDA, SCL) or an SPI (SCK, MOSI) as host",
            "samd": "the I2C (SDA, SCL) or the SPI (SCK, MOSI)"}[_kind(gen)]


def check(gen, cfg, f_cpu, ram):
    """[(level, text)]; ram: the bytes of SRAM of the chip."""
    if not used(cfg):
        return []
    s = cfg["ssd1306"]
    out = []
    b = bus(gen, cfg)
    if b is None:
        if s["bus"]:
            out.append(("error", f"SSD1306: {s['bus'].upper()} is not in use as master; choose "
                        "another bus on the SSD1306 page or set its pins."))
        else:
            out.append(("error", f"SSD1306: the display needs {_bus_text(gen)} as master; give "
                        "the bus its pins first."))
        return out
    inst, kd = b
    lab = _labels(gen, cfg)
    if kd == "spi":
        if not s["dc"] or s["dc"] not in lab:
            out.append(("error", f"SSD1306 on SPI: no GPIO output with the label "
                        f"'{s['dc'] or 'OLED_DC'}' for D/C (data / command)."))
        for key, what in (("cs", "CS"), ("res", "RES")):
            if s[key] and s[key] not in lab:
                out.append(("warning", f"SSD1306: no GPIO output with the label '{s[key]}': the "
                            f"driver does not drive {what}" +
                            (" (tie CS of the display to GND)." if key == "cs" else ".")))
        sp = cfg.get(inst, {})
        if sp.get("mode", 0) not in (0, 3):
            out.append(("error", f"SSD1306: {inst.upper()} mode {sp.get('mode')}; the display "
                        "takes SPI mode 0 or 3."))
        if sp.get("order", "msb") != "msb":
            out.append(("error", f"SSD1306: {inst.upper()} sends LSB first; the display takes "
                        "MSB first."))
    else:
        if s["address"] not in (0x3C, 0x3D):
            out.append(("warning", f"SSD1306: address 0x{s['address']:02X}; the displays answer "
                        "at 0x3C or 0x3D (the 8-bit 0x78 / 0x7A is 0x3C / 0x3D)."))
        fr = cfg.get(inst, {}).get("freq", 100_000)
        if fr > 400_000:
            out.append(("warning", f"SSD1306: SCL {fr // 1000} kHz; the SSD1306 is made for up "
                        "to 400 kHz."))
    nb = buffer_bytes(cfg)
    if nb and ram and nb >= ram - 64:
        out.append(("error", f"SSD1306: the frame buffer takes {nb} bytes, the chip has {ram} "
                    "bytes of SRAM; switch the buffer off (text without graphics) or take a "
                    "smaller display."))
    elif nb and ram and nb > ram // 2:
        out.append(("warning", f"SSD1306: the frame buffer takes {nb} of {ram} bytes of SRAM."))
    return out


# ── code ─────────────────────────────────────────────────────────────────────
def _write_call(gen, inst):
    """C expression that sends buf[0..n-1] to SSD1306_ADDRESS, 0 when it worked."""
    if _kind(gen) == "classic":
        return f"{inst}_write_to(SSD1306_ADDRESS, buf, n)"
    return f"{inst}_write(SSD1306_ADDRESS, buf, n, 1)"


def _font_c():
    rows = []
    for ch in range(96):
        g = FONT[ch * 5:ch * 5 + 5]
        c = chr(32 + ch)
        name = {"\\": "backslash", "\x7f": "degree"}.get(c, c)
        rows.append("    " + ", ".join(f"0x{v:02X}" for v in g) + f",   /* {name} */")
    rows[-1] = rows[-1].replace(",   /*", "    /*")
    return rows


def generate(gen, cfg, f_cpu):
    """{'ssd1306.h', 'ssd1306.c'} for the settings (C), or {} when the driver is off or has
    no bus."""
    if not used(cfg):
        return {}
    b = bus(gen, cfg)
    if b is None:
        return {}
    s = cfg["ssd1306"]
    inst, kd = b
    w, h = size(cfg)
    off = offset(cfg)
    buf = bool(s["buffer"])
    lab = _labels(gen, cfg)
    dc = s["dc"] if kd == "spi" and s["dc"] in lab else None
    cs = s["cs"] if kd == "spi" and s["cs"] in lab else None
    res = s["res"] if s["res"] in lab else None
    kind = _kind(gen)
    chunk = 16 if (kind == "classic" and gen.is_tiny(cfg)) else 32
    com = 0x02 if (w, h) in ((128, 32), (96, 16)) else 0x12
    ext = s["vcc"] == "external"

    hh = ["/* ssd1306.h: SSD1306 OLED, " + f"{w} x {h}, on {inst.upper()} " +
          ("(I2C)" if kd == "i2c" else "(SPI)") + ". Made by the SimpleAVR code generator. */",
          "#ifndef SSD1306_H", "#define SSD1306_H", "", "#include <stdint.h>", "",
          f"#define SSD1306_WIDTH    {w}",
          f"#define SSD1306_HEIGHT   {h}",
          "#define SSD1306_PAGES    (SSD1306_HEIGHT / 8)",
          "#define SSD1306_COLS     (SSD1306_WIDTH / 6)     /* text: 6 x 8 pixels a character */",
          "#define SSD1306_ROWS     SSD1306_PAGES"]
    if kd == "i2c":
        hh.append(f"#define SSD1306_ADDRESS  0x{s['address']:02X}")
    hh += [f"#define SSD1306_BUFFER   {1 if buf else 0}       /* 1: frame buffer and graphics */",
           "", "#define SSD1306_BLACK    0", "#define SSD1306_WHITE    1",
           "#define SSD1306_INVERSE  2", "",
           "/* Call after system_init(): sets the display up, clears it and switches it on.",
           "   Returns 0, or 1 when the display does not answer (I2C). */",
           "uint8_t ssd1306_init(void);",
           "uint8_t ssd1306_error(void);           /* 1: a transfer failed since the init */",
           "void ssd1306_command(uint8_t c);",
           "void ssd1306_commands(const uint8_t *c, uint8_t n);",
           "void ssd1306_data(const uint8_t *d, uint16_t n);",
           "void ssd1306_on(uint8_t on);",
           "void ssd1306_contrast(uint8_t c);",
           "void ssd1306_invert(uint8_t on);       /* the whole display (no RAM change) */",
           "void ssd1306_flip(uint8_t on);         /* turned by 180 degrees */",
           "/* the display's own scrolling of the whole picture: dir 1 right, -1 left, 0 stop;",
           "   interval 0..7 (0: 5 frames, 1: 64, 2: 128, 3: 256, 4: 3, 5: 4, 6: 25, 7: 2) */",
           "void ssd1306_scroll(int8_t dir, uint8_t interval);", "",
           "/* text, 5 x 7 font in cells of 6 x 8 pixels; col 0..SSD1306_COLS-1, row 0..SSD1306_ROWS-1"]
    if buf:
        hh += ["   (with the buffer: written to the buffer, ssd1306_update() shows it) */"]
    else:
        hh += ["   (straight to the display) */"]
    hh += ["void ssd1306_clear(void);", "void ssd1306_goto(uint8_t col, uint8_t row);",
           "void ssd1306_putc(char c);              /* '\\n': next row, '\\r': row start */",
           "void ssd1306_puts(const char *s);", "#ifdef __AVR__",
           "void ssd1306_puts_P(const char *s);     /* text in flash: PSTR(\"...\") */",
           "#endif", "void ssd1306_print_int(int32_t v);",
           "void ssd1306_print_hex(uint32_t v, uint8_t digits);"]
    if buf:
        hh += ["", "/* graphics in the frame buffer; ssd1306_update() sends it to the display;",
               "   color SSD1306_BLACK, _WHITE or _INVERSE; parts off the display are cut */",
               "extern uint8_t ssd1306_buffer[SSD1306_WIDTH * SSD1306_PAGES];",
               "void ssd1306_update(void);",
               "void ssd1306_fill(uint8_t color);",
               "void ssd1306_pixel(int16_t x, int16_t y, uint8_t color);",
               "uint8_t ssd1306_get_pixel(int16_t x, int16_t y);",
               "void ssd1306_hline(int16_t x, int16_t y, int16_t w, uint8_t color);",
               "void ssd1306_vline(int16_t x, int16_t y, int16_t h, uint8_t color);",
               "void ssd1306_line(int16_t x0, int16_t y0, int16_t x1, int16_t y1, uint8_t color);",
               "void ssd1306_rect(int16_t x, int16_t y, int16_t w, int16_t h, uint8_t color);",
               "void ssd1306_fill_rect(int16_t x, int16_t y, int16_t w, int16_t h, uint8_t color);",
               "void ssd1306_circle(int16_t x0, int16_t y0, int16_t r, uint8_t color);",
               "void ssd1306_fill_circle(int16_t x0, int16_t y0, int16_t r, uint8_t color);",
               "/* bitmap: rows of (w + 7) / 8 bytes, MSB first (the left pixel); set bits are",
               "   drawn in color, clear bits are left */",
               "void ssd1306_bitmap(int16_t x, int16_t y, const uint8_t *bmp, uint8_t w, uint8_t h,",
               "                    uint8_t color);", "#ifdef __AVR__",
               "void ssd1306_bitmap_P(int16_t x, int16_t y, const uint8_t *bmp, uint8_t w, uint8_t h,",
               "                      uint8_t color);      /* bitmap in flash (PROGMEM) */",
               "#endif",
               "/* text at any pixel position, scale 1.. (1: 5 x 7), background left */",
               "void ssd1306_text(int16_t x, int16_t y, const char *s, uint8_t scale, uint8_t color);"]
    hh += ["", "#endif", ""]

    # ── ssd1306.c ──
    cc = ["/* ssd1306.c: SSD1306 OLED driver. Made by the SimpleAVR code generator. */",
          '#include "ssd1306.h"', '#include "system.h"', '#include "gpio.h"',
          f'#include "{inst}.h"', "#include <string.h>", "", "#ifdef __AVR__",
          "#include <avr/pgmspace.h>", "#include <util/delay.h>",
          "#define SSD1306_FLASH            PROGMEM",
          "#define SSD1306_READ(p)          pgm_read_byte(p)",
          "static void wait_ms(uint16_t ms) { while (ms--) _delay_ms(1); }", "#else",
          "#define SSD1306_FLASH",
          "#define SSD1306_READ(p)          (*(const uint8_t *)(p))",
          f"static void wait_ms(uint16_t ms)    /* at least ms milliseconds ({f_cpu // 1000000} MHz) */",
          "{", "    while (ms--)",
          f"        for (volatile uint32_t i = 0; i < {max(1, f_cpu // 3000)}UL; i++) {{ }}",
          "}", "#endif", "",
          f"#define COL_OFFSET {off}             /* the panel's first column in the controller */",
          "", "static uint8_t err;", "static uint8_t cur_col, cur_row;"]
    if buf:
        cc += ["uint8_t ssd1306_buffer[SSD1306_WIDTH * SSD1306_PAGES];"]
    cc += ["", "static const uint8_t font[96 * 5] SSD1306_FLASH = {"] + _font_c() + ["};", ""]
    init = [0xAE, 0xD5, 0x80, 0xA8, h - 1, 0xD3, 0x00, 0x40, 0x8D, 0x10 if ext else 0x14,
            0x20, 0x00, 0xA0 if s["flip"] else 0xA1, 0xC0 if s["flip"] else 0xC8, 0xDA, com,
            0x81, s["contrast"] & 0xFF, 0xD9, 0x22 if ext else 0xF1, 0xDB, 0x40, 0x2E, 0xA4,
            0xA6]
    if (w, h) == (72, 40):
        init += [0xAD, 0x30]                    # internal current reference (72 x 40 panels)
    cc += ["/* off, clock, multiplex, offset, start line, charge pump, horizontal addressing,",
           "   segment and COM direction, COM pins, contrast, pre-charge, VCOMH, no scroll,",
           "   RAM content, normal */",
           f"static const uint8_t init_seq[{len(init)}] SSD1306_FLASH = {{"]
    for i in range(0, len(init), 12):
        cc.append("    " + ", ".join(f"0x{v:02X}" for v in init[i:i + 12]) +
                  ("," if i + 12 < len(init) else ""))
    cc += ["};", ""]
    # transfer: how 0 RAM, 1 flash, 2 n times the byte fill
    if kd == "i2c":
        cc += ["/* control byte 0x00: commands follow, 0x40: data follows */",
               "static void xfer(uint8_t ctrl, const uint8_t *p, uint16_t len, uint8_t how, uint8_t fill)",
               "{", f"    uint8_t buf[1 + {chunk}];", "    buf[0] = ctrl;", "    while (len) {",
               f"        uint8_t n = len > {chunk} ? {chunk} : (uint8_t)len;",
               "        for (uint8_t i = 0; i < n; i++)",
               "            buf[1 + i] = how == 2 ? fill : how == 1 ? SSD1306_READ(p + i) : p[i];",
               "        if (how != 2)", "            p += n;", "        len -= n;", "        n++;",
               f"        if ({_write_call(gen, inst)} != 0) {{",
               "            err = 1;", "            return;", "        }", "    }", "}"]
    else:
        cc += ["/* D/C low: commands, high: data */",
               "static void xfer(uint8_t ctrl, const uint8_t *p, uint16_t len, uint8_t how, uint8_t fill)",
               "{", f"    if (ctrl) {dc}_high(); else {dc}_low();" if dc else "    (void)ctrl;"]
        if cs:
            cc.append(f"    {cs}_low();")
        cc += ["    while (len--) {",
               f"        {inst}_transfer(how == 2 ? fill : how == 1 ? SSD1306_READ(p) : *p);",
               "        if (how != 2)", "            p++;", "    }"]
        if cs:
            cc.append(f"    {cs}_high();")
        cc += ["}"]
    cc += ["",
           "void ssd1306_command(uint8_t c) { xfer(0x00, &c, 1, 0, 0); }",
           "void ssd1306_commands(const uint8_t *c, uint8_t n) { xfer(0x00, c, n, 0, 0); }",
           "void ssd1306_data(const uint8_t *d, uint16_t n) { xfer(0x40, d, n, 0, 0); }",
           "uint8_t ssd1306_error(void) { return err; }", "",
           "/* the window from column col (0..) and page row to the end of the display */",
           "static void window(uint8_t col, uint8_t row)", "{",
           "    uint8_t c[6] = {0x21, (uint8_t)(COL_OFFSET + col),",
           "                    (uint8_t)(COL_OFFSET + SSD1306_WIDTH - 1),",
           "                    0x22, row, SSD1306_PAGES - 1};", "    ssd1306_commands(c, 6);",
           "}", "", "uint8_t ssd1306_init(void)", "{", "    err = 0;"]
    if cs:
        cc.append(f"    {cs}_high();")
    if res:
        cc += [f"    {res}_high();", "    wait_ms(1);", f"    {res}_low();", "    wait_ms(10);",
               f"    {res}_high();", "    wait_ms(10);"]
    else:
        cc += ["    wait_ms(50);                       /* the display's supply comes up */"]
    cc += ["    xfer(0x00, init_seq, sizeof init_seq, 1, 0);", "    if (err)", "        return 1;",
           "    ssd1306_clear();"]
    if buf:
        cc.append("    ssd1306_update();")
    cc += ["    ssd1306_command(0xAF);                 /* on */", "    return err;", "}", "",
           "void ssd1306_on(uint8_t on) { ssd1306_command(on ? 0xAF : 0xAE); }",
           "void ssd1306_invert(uint8_t on) { ssd1306_command(on ? 0xA7 : 0xA6); }", "",
           "void ssd1306_contrast(uint8_t c)", "{", "    uint8_t b[2] = {0x81, c};",
           "    ssd1306_commands(b, 2);", "}", "", "void ssd1306_flip(uint8_t on)", "{",
           "    uint8_t b[2] = {(uint8_t)(on ? 0xA0 : 0xA1), (uint8_t)(on ? 0xC0 : 0xC8)};",
           "    ssd1306_commands(b, 2);", "}", "",
           "void ssd1306_scroll(int8_t dir, uint8_t interval)", "{",
           "    ssd1306_command(0x2E);", "    if (dir == 0)", "        return;",
           "    uint8_t b[8] = {(uint8_t)(dir > 0 ? 0x26 : 0x27), 0x00, 0x00, (uint8_t)(interval & 7),",
           "                    SSD1306_PAGES - 1, 0x00, 0xFF, 0x2F};",
           "    ssd1306_commands(b, 8);", "}", ""]
    # text
    if buf:
        cc += ["void ssd1306_clear(void)", "{", "    memset(ssd1306_buffer, 0, sizeof ssd1306_buffer);",
               "    cur_col = cur_row = 0;", "}", "",
               "void ssd1306_update(void)", "{", "    window(0, 0);",
               "    xfer(0x40, ssd1306_buffer, sizeof ssd1306_buffer, 0, 0);", "}", "",
               "static void glyph(uint8_t col, uint8_t row, char c)", "{",
               "    if ((uint8_t)c < 32 || (uint8_t)c > 127)", "        c = '?';",
               "    const uint8_t *f = font + ((uint8_t)c - 32) * 5;",
               "    uint8_t *b = ssd1306_buffer + row * SSD1306_WIDTH + col * 6;",
               "    for (uint8_t i = 0; i < 5; i++)", "        b[i] = SSD1306_READ(f + i);",
               "    b[5] = 0;", "}"]
    else:
        cc += ["void ssd1306_clear(void)", "{", "    window(0, 0);",
               "    xfer(0x40, 0, SSD1306_WIDTH * SSD1306_PAGES, 2, 0);",
               "    cur_col = cur_row = 0;", "}", "",
               "static void glyph(uint8_t col, uint8_t row, char c)", "{",
               "    uint8_t b[6];", "    if ((uint8_t)c < 32 || (uint8_t)c > 127)", "        c = '?';",
               "    const uint8_t *f = font + ((uint8_t)c - 32) * 5;",
               "    for (uint8_t i = 0; i < 5; i++)", "        b[i] = SSD1306_READ(f + i);",
               "    b[5] = 0;", "    window(col * 6, row);", "    xfer(0x40, b, 6, 0, 0);", "}"]
    cc += ["",
           "void ssd1306_goto(uint8_t col, uint8_t row)", "{",
           "    cur_col = col < SSD1306_COLS ? col : SSD1306_COLS - 1;",
           "    cur_row = row < SSD1306_ROWS ? row : SSD1306_ROWS - 1;", "}", "",
           "void ssd1306_putc(char c)", "{", "    if (c == '\\r') {", "        cur_col = 0;",
           "        return;", "    }", "    if (c == '\\n' || cur_col >= SSD1306_COLS) {",
           "        cur_col = 0;", "        cur_row = (uint8_t)((cur_row + 1) % SSD1306_ROWS);",
           "        if (c == '\\n')", "            return;", "    }",
           "    glyph(cur_col++, cur_row, c);", "}", "",
           "void ssd1306_puts(const char *s)", "{", "    while (*s)", "        ssd1306_putc(*s++);",
           "}", "", "#ifdef __AVR__", "void ssd1306_puts_P(const char *s)", "{", "    char c;",
           "    while ((c = (char)pgm_read_byte(s++)) != 0)", "        ssd1306_putc(c);", "}",
           "#endif", "",
           "void ssd1306_print_int(int32_t v)", "{", "    char t[12];", "    uint8_t i = 0;",
           "    uint32_t u = v < 0 ? (uint32_t)0 - (uint32_t)v : (uint32_t)v;", "    do {",
           "        t[i++] = (char)('0' + u % 10);", "        u /= 10;", "    } while (u);",
           "    if (v < 0)", "        ssd1306_putc('-');", "    while (i)",
           "        ssd1306_putc(t[--i]);", "}", "",
           "void ssd1306_print_hex(uint32_t v, uint8_t digits)", "{",
           "    if (digits == 0 || digits > 8)", "        digits = 8;", "    while (digits--) {",
           "        uint8_t d = (uint8_t)((v >> (4 * digits)) & 15);",
           "        ssd1306_putc((char)(d < 10 ? '0' + d : 'A' - 10 + d));", "    }", "}"]
    if buf:
        cc += ["", "void ssd1306_fill(uint8_t color)", "{",
               "    if (color == SSD1306_INVERSE) {",
               "        for (uint16_t i = 0; i < sizeof ssd1306_buffer; i++)",
               "            ssd1306_buffer[i] ^= 0xFF;", "    } else {",
               "        memset(ssd1306_buffer, color ? 0xFF : 0, sizeof ssd1306_buffer);", "    }",
               "}", "",
               "void ssd1306_pixel(int16_t x, int16_t y, uint8_t color)", "{",
               "    if (x < 0 || y < 0 || x >= SSD1306_WIDTH || y >= SSD1306_HEIGHT)",
               "        return;",
               "    uint8_t *b = ssd1306_buffer + (uint16_t)(y >> 3) * SSD1306_WIDTH + x;",
               "    uint8_t m = (uint8_t)(1u << (y & 7));",
               "    if (color == SSD1306_WHITE)", "        *b |= m;",
               "    else if (color == SSD1306_BLACK)", "        *b &= (uint8_t)~m;", "    else",
               "        *b ^= m;", "}", "",
               "uint8_t ssd1306_get_pixel(int16_t x, int16_t y)", "{",
               "    if (x < 0 || y < 0 || x >= SSD1306_WIDTH || y >= SSD1306_HEIGHT)",
               "        return 0;",
               "    return (ssd1306_buffer[(uint16_t)(y >> 3) * SSD1306_WIDTH + x] >> (y & 7)) & 1;",
               "}", "",
               "void ssd1306_hline(int16_t x, int16_t y, int16_t w, uint8_t color)", "{",
               "    while (w-- > 0)", "        ssd1306_pixel(x++, y, color);", "}", "",
               "void ssd1306_vline(int16_t x, int16_t y, int16_t h, uint8_t color)", "{",
               "    while (h-- > 0)", "        ssd1306_pixel(x, y++, color);", "}", "",
               "void ssd1306_line(int16_t x0, int16_t y0, int16_t x1, int16_t y1, uint8_t color)",
               "{", "    int16_t dx = x1 > x0 ? x1 - x0 : x0 - x1;",
               "    int16_t dy = y1 > y0 ? y0 - y1 : y1 - y0;",
               "    int8_t sx = x0 < x1 ? 1 : -1, sy = y0 < y1 ? 1 : -1;",
               "    int16_t e = dx + dy;", "    for (;;) {", "        ssd1306_pixel(x0, y0, color);",
               "        if (x0 == x1 && y0 == y1)", "            break;",
               "        int16_t e2 = (int16_t)(2 * e);", "        if (e2 >= dy) {",
               "            e += dy;", "            x0 += sx;", "        }", "        if (e2 <= dx) {",
               "            e += dx;", "            y0 += sy;", "        }", "    }", "}", "",
               "void ssd1306_rect(int16_t x, int16_t y, int16_t w, int16_t h, uint8_t color)", "{",
               "    if (w <= 0 || h <= 0)", "        return;",
               "    ssd1306_hline(x, y, w, color);",
               "    if (h > 1)", "        ssd1306_hline(x, y + h - 1, w, color);",
               "    if (h > 2) {", "        ssd1306_vline(x, y + 1, h - 2, color);",
               "        if (w > 1)", "            ssd1306_vline(x + w - 1, y + 1, h - 2, color);",
               "    }", "}", "",
               "void ssd1306_fill_rect(int16_t x, int16_t y, int16_t w, int16_t h, uint8_t color)",
               "{", "    while (h-- > 0)", "        ssd1306_hline(x, y++, w, color);", "}", "",
               "/* the 8 points of (x, y) around (x0, y0); for INVERSE each point once */",
               "void ssd1306_circle(int16_t x0, int16_t y0, int16_t r, uint8_t color)", "{",
               "    int16_t x = r, y = 0, e = (int16_t)(1 - r);", "    if (r < 0)", "        return;",
               "    while (x >= y) {", "        ssd1306_pixel(x0 + x, y0 + y, color);",
               "        ssd1306_pixel(x0 - x, y0 - y, color);", "        if (y) {",
               "            ssd1306_pixel(x0 - x, y0 + y, color);",
               "            ssd1306_pixel(x0 + x, y0 - y, color);", "        }",
               "        if (x != y) {", "            ssd1306_pixel(x0 + y, y0 + x, color);",
               "            ssd1306_pixel(x0 - y, y0 - x, color);", "            if (y) {",
               "                ssd1306_pixel(x0 - y, y0 + x, color);",
               "                ssd1306_pixel(x0 + y, y0 - x, color);", "            }", "        }",
               "        y++;", "        if (e < 0) {", "            e += (int16_t)(2 * y + 1);",
               "        } else {", "            x--;", "            e += (int16_t)(2 * (y - x) + 1);",
               "        }", "    }", "}", "",
               "void ssd1306_fill_circle(int16_t x0, int16_t y0, int16_t r, uint8_t color)", "{",
               "    for (int16_t dy = -r; dy <= r; dy++) {",
               "        int16_t dx = 0;", "        while ((int32_t)(dx + 1) * (dx + 1) + (int32_t)dy * dy <= (int32_t)r * r)",
               "            dx++;", "        ssd1306_hline(x0 - dx, y0 + dy, (int16_t)(2 * dx + 1), color);",
               "    }", "}", "",
               "static void bitmap(int16_t x, int16_t y, const uint8_t *bmp, uint8_t w, uint8_t h,",
               "                   uint8_t color, uint8_t flash)", "{",
               "    uint8_t bpr = (uint8_t)((w + 7) / 8);",
               "    for (uint8_t j = 0; j < h; j++)", "        for (uint8_t i = 0; i < w; i++) {",
               "            const uint8_t *p = bmp + (uint16_t)j * bpr + i / 8;",
               "            uint8_t v = flash ? SSD1306_READ(p) : *p;",
               "            if (v & (0x80 >> (i & 7)))",
               "                ssd1306_pixel(x + i, y + j, color);", "        }", "}", "",
               "void ssd1306_bitmap(int16_t x, int16_t y, const uint8_t *bmp, uint8_t w, uint8_t h,",
               "                    uint8_t color)", "{", "    bitmap(x, y, bmp, w, h, color, 0);", "}",
               "", "#ifdef __AVR__",
               "void ssd1306_bitmap_P(int16_t x, int16_t y, const uint8_t *bmp, uint8_t w, uint8_t h,",
               "                      uint8_t color)", "{", "    bitmap(x, y, bmp, w, h, color, 1);",
               "}", "#endif", "",
               "void ssd1306_text(int16_t x, int16_t y, const char *s, uint8_t scale, uint8_t color)",
               "{", "    if (scale == 0)", "        scale = 1;", "    for (; *s; s++) {",
               "        uint8_t c = (uint8_t)*s;", "        if (c < 32 || c > 127)", "            c = '?';",
               "        const uint8_t *f = font + (c - 32) * 5;",
               "        for (uint8_t i = 0; i < 5; i++) {", "            uint8_t col = SSD1306_READ(f + i);",
               "            for (uint8_t j = 0; j < 7; j++)", "                if (col & (1u << j)) {",
               "                    if (scale == 1)",
               "                        ssd1306_pixel(x + i, y + j, color);", "                    else",
               "                        ssd1306_fill_rect(x + i * scale, y + j * scale, scale, scale, color);",
               "                }", "        }", "        x += 6 * scale;", "    }", "}"]
    cc.append("")
    return {"ssd1306.h": "\n".join(hh), "ssd1306.c": "\n".join(cc)}


def add_to_main(text):
    """main.c that includes ssd1306.h and calls ssd1306_init() after system_init()."""
    lines = text.split("\n")
    last = max((i for i, ln in enumerate(lines) if ln.startswith('#include "')), default=-1)
    if '#include "ssd1306.h"' not in lines:
        lines.insert(last + 1, '#include "ssd1306.h"')
    i = lines.index("    system_init();")
    if not lines[i + 1].strip().startswith("ssd1306_init();"):
        lines.insert(i + 1, "    ssd1306_init();                   /* the OLED (ssd1306.h) */")
    return "\n".join(lines)
