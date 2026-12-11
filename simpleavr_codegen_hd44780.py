"""HD44780 character LCD driver (16x2, 20x4, ...): 4-bit parallel on GPIO pins, or through a
PCF8574 I2C backpack. Made: lcd.c / lcd.h.

Timing is made with delays (the busy flag is not read), so R/W is tied to GND."""
import simpleavr_codegen_drvlib as lib

KEY, HEADER, INIT, NAME = "hd44780", "lcd.h", "lcd_init();", "the LCD"
SIZES = (("16x2", "16 x 2"), ("20x4", "20 x 4"), ("16x1", "16 x 1"), ("8x2", "8 x 2"),
         ("16x4", "16 x 4"), ("20x2", "20 x 2"), ("40x2", "40 x 2"))
ROWS = {"16x2": (0x00, 0x40), "20x4": (0x00, 0x40, 0x14, 0x54), "16x1": (0x00,),
        "8x2": (0x00, 0x40), "16x4": (0x00, 0x40, 0x10, 0x50), "20x2": (0x00, 0x40),
        "40x2": (0x00, 0x40)}
PINS = (("rs", "RS", True), ("e", "E", True), ("d4", "D4", True), ("d5", "D5", True),
        ("d6", "D6", True), ("d7", "D7", True), ("bl", "backlight", False))


def defaults():
    return {"on": False, "mode": "i2c", "bus": "", "address": 0x27, "size": "16x2",
            "font": False, "backlight": True, "rs": "LCD_RS", "e": "LCD_E", "d4": "LCD_D4",
            "d5": "LCD_D5", "d6": "LCD_D6", "d7": "LCD_D7", "bl": ""}


def used(cfg):
    return bool(cfg.get(KEY, {}).get("on"))


def cols_rows(cfg):
    c, r = cfg[KEY]["size"].split("x")
    return int(c), int(r)


def check(gen, cfg, f_cpu, ram):
    d = cfg[KEY]
    out = []
    if d["mode"] == "i2c":
        b = lib.pick(gen, cfg, KEY, ("i2c",))
        if b is None:
            return [lib.no_bus(gen, cfg, KEY, "LCD", ("i2c",))]
        if not (0x20 <= d["address"] <= 0x27 or 0x38 <= d["address"] <= 0x3F):
            out.append(("warning", f"LCD: address 0x{d['address']:02X}; the PCF8574 backpacks "
                        "answer at 0x20..0x27 (PCF8574) or 0x38..0x3F (PCF8574A)."))
        fr = cfg.get(b[0], {}).get("freq", 100_000)
        if fr > 100_000:
            out.append(("warning", f"LCD: {b[0].upper()} runs at {fr // 1000} kHz; the PCF8574 "
                        "takes up to 100 kHz."))
    else:
        out += lib.label_checks(gen, cfg, "LCD", [(d[k], what) for k, what, must in PINS if must])
        if d["bl"]:
            out += lib.label_checks(gen, cfg, "LCD", [(d["bl"], "the backlight")],
                                    level="warning")
        labs = [d[k] for k, _, must in PINS if (must or d["bl"]) and d[k]]
        if len(set(labs)) != len(labs):
            out.append(("error", "LCD: two signals have the same label."))
    if lib.kind(gen) == "samd":
        out.append(("warning", "LCD: most HD44780 displays run at 5 V; 3.3 V logic from the "
                    "board may be too low for their inputs (use a 3.3 V display or a level "
                    "shifter)."))
    return out


def generate(gen, cfg, f_cpu):
    d = cfg[KEY]
    cols, rows = cols_rows(cfg)
    rowaddr = ROWS[d["size"]]
    i2c = d["mode"] == "i2c"
    inst = None
    if i2c:
        b = lib.pick(gen, cfg, KEY, ("i2c",))
        if b is None:
            return {}
        inst = b[0]
    else:
        have = lib.labels(gen, cfg, "gpio_out")
        if any(d[k] not in have for k, _, must in PINS if must):
            return {}
    bl = bool(d["bl"]) and d["bl"] in lib.labels(gen, cfg, "gpio_out") and not i2c
    func = 0x20 | (0x08 if rows > 1 else 0) | (0x04 if d["font"] and rows == 1 else 0)

    hh = ["/* lcd.h: HD44780 character LCD, " + f"{cols} x {rows}, " +
          (f"through a PCF8574 on {inst.upper()}" if i2c else "4-bit parallel") +
          ". Made by the SimpleAVR code generator. */", "#ifndef LCD_H", "#define LCD_H", "",
          "#include <stdint.h>", "", f"#define LCD_COLS {cols}", f"#define LCD_ROWS {rows}", "",
          "/* Call after system_init(): sets the display up, clears it and switches it on. */",
          "void lcd_init(void);", "void lcd_clear(void);", "void lcd_home(void);",
          "void lcd_goto(uint8_t col, uint8_t row);     /* col 0.., row 0.. */",
          "void lcd_putc(char c);                       /* '\\n' next row, '\\r' start of the row */",
          "void lcd_puts(const char *s);", "#ifdef __AVR__",
          "void lcd_puts_P(const char *s);              /* text in flash: PSTR(\"...\") */", "#endif",
          "void lcd_print_int(int32_t v);", "void lcd_print_hex(uint32_t v, uint8_t digits);",
          "/* pad with spaces: n digits of a number right-aligned (for a value that changes) */",
          "void lcd_print_int_w(int32_t v, uint8_t width);", "",
          "void lcd_display(uint8_t on);                /* the text on / off (it stays in the RAM) */",
          "void lcd_cursor(uint8_t on);                 /* underline cursor */",
          "void lcd_blink(uint8_t on);                  /* blinking block */",
          "void lcd_scroll(int8_t dir);                 /* shift the whole display left (-1) / right (1) */",
          "void lcd_backlight(uint8_t on);",
          "/* own character 0..7: 8 rows of 5 bits; show it with lcd_putc(n) */",
          "void lcd_create_char(uint8_t n, const uint8_t *rows8);",
          "void lcd_command(uint8_t c);", "void lcd_data(uint8_t c);", "", "#endif", ""]

    cc = ["/* lcd.c: HD44780 LCD driver. Made by the SimpleAVR code generator. */",
          '#include "lcd.h"', '#include "system.h"', '#include "gpio.h"']
    if i2c:
        cc.append(f'#include "{inst}.h"')
    cc += ["#ifdef __AVR__", "#include <avr/pgmspace.h>", "#endif"]
    cc += lib.delay_c(gen, f_cpu) + [""]
    cc += [f"static const uint8_t row_addr[{rows}] = {{" + ", ".join(f"0x{a:02X}" for a in rowaddr) +
           "};", "static uint8_t cur_col, cur_row;", ""]
    if i2c:
        cc += lib.i2c_c(gen, inst) + [""]
        cc += [f"#define LCD_ADDRESS 0x{d['address']:02X}",
               "#define RS 0x01", "#define EN 0x04", "#define BL 0x08",
               "static uint8_t backlight = " + ("BL" if d["backlight"] else "0") + ";",
               "/* PCF8574: P0 RS, P1 RW (low), P2 E, P3 backlight, P4..P7 D4..D7 */", "",
               "static void write_byte(uint8_t v, uint8_t rs)", "{",
               "    uint8_t hi = (uint8_t)((v & 0xF0) | backlight | (rs ? RS : 0));",
               "    uint8_t lo = (uint8_t)(((v << 4) & 0xF0) | backlight | (rs ? RS : 0));",
               "    uint8_t b[4] = {(uint8_t)(hi | EN), hi, (uint8_t)(lo | EN), lo};",
               "    i2c_wr(LCD_ADDRESS, b, 4);", "}", "",
               "static void write_nibble(uint8_t n)", "{",
               "    uint8_t hi = (uint8_t)((n << 4) | backlight);",
               "    uint8_t b[2] = {(uint8_t)(hi | EN), hi};", "    i2c_wr(LCD_ADDRESS, b, 2);", "}", "",
               "void lcd_backlight(uint8_t on)", "{", "    backlight = on ? BL : 0;",
               "    i2c_wr(LCD_ADDRESS, &backlight, 1);", "}", ""]
    else:
        def bit(sig, n):
            lab = d[sig]
            return f"    if (n & {1 << n}) {lab}_high(); else {lab}_low();"
        cc += ["static void pulse(void)", "{", f"    {d['e']}_high();", "    wait_us(1);",
               f"    {d['e']}_low();", "    wait_us(1);", "}", "",
               "static void write_nibble(uint8_t n)", "{", bit("d4", 0), bit("d5", 1), bit("d6", 2),
               bit("d7", 3), "    pulse();", "}", "",
               "static void write_byte(uint8_t v, uint8_t rs)", "{",
               f"    if (rs) {d['rs']}_high(); else {d['rs']}_low();",
               "    write_nibble((uint8_t)(v >> 4));", "    write_nibble(v);", "}", "",
               "void lcd_backlight(uint8_t on)", "{"]
        cc += ([f"    if (on) {d['bl']}_high(); else {d['bl']}_low();"] if bl else ["    (void)on;"])
        cc += ["}", ""]
    cc += ["void lcd_command(uint8_t c)", "{", "    write_byte(c, 0);",
           "    if (c <= 3)", "        wait_us(2000);                  /* clear, home: 1.5 ms */", "    else",
           "        wait_us(50);                    /* the rest: 37 us */", "}", "",
           "void lcd_data(uint8_t c)", "{", "    write_byte(c, 1);", "    wait_us(50);", "}", "",
           "static uint8_t mode = 0x0C;          /* display on, no cursor, no blink */",
           "static uint8_t shift_dir;", "",
           "void lcd_init(void)", "{"]
    if not i2c:
        for sig in ("rs", "e"):
            cc.append(f"    {d[sig]}_low();")
        if bl:
            cc.append(f"    {d['bl']}_" + ("high" if d["backlight"] else "low") + "();")
    cc += ["    wait_ms(50);                        /* power-up: 40 ms after 2.7 V (4.5 V) */"]
    if i2c:
        cc.append("    i2c_wr(LCD_ADDRESS, &backlight, 1);")
    cc += ["    write_nibble(0x3);                  /* 8-bit mode, three times, then 4-bit */",
           "    wait_ms(5);", "    write_nibble(0x3);", "    wait_us(200);", "    write_nibble(0x3);",
           "    wait_us(200);", "    write_nibble(0x2);", "    wait_us(200);",
           f"    lcd_command(0x{func:02X});               /* 4 bit, " +
           f"{'2 lines' if rows > 1 else '1 line'}, 5x{'10' if func & 4 else '8'} */",
           "    lcd_command(0x08);                  /* display off */", "    lcd_command(0x01);                  /* clear */",
           "    lcd_command(0x06);                  /* cursor moves right, no shift */",
           "    lcd_command(mode);", "    cur_col = cur_row = 0;", "}", "",
           "void lcd_clear(void) { lcd_command(0x01); cur_col = cur_row = 0; }",
           "void lcd_home(void) { lcd_command(0x02); cur_col = cur_row = 0; }", "",
           "void lcd_goto(uint8_t col, uint8_t row)", "{", "    if (row >= LCD_ROWS)",
           "        row = LCD_ROWS - 1;", "    if (col >= LCD_COLS)", "        col = LCD_COLS - 1;",
           "    cur_col = col;", "    cur_row = row;",
           "    lcd_command((uint8_t)(0x80 | (row_addr[row] + col)));", "}", "",
           "void lcd_putc(char c)", "{", "    if (c == '\\r') {", "        lcd_goto(0, cur_row);",
           "        return;", "    }", "    if (c == '\\n' || cur_col >= LCD_COLS) {",
           "        lcd_goto(0, (uint8_t)((cur_row + 1) % LCD_ROWS));", "        if (c == '\\n')",
           "            return;", "    }", "    lcd_data((uint8_t)c);", "    cur_col++;", "}", "",
           "void lcd_puts(const char *s)", "{", "    while (*s)", "        lcd_putc(*s++);", "}", "",
           "#ifdef __AVR__", "void lcd_puts_P(const char *s)", "{", "    char c;",
           "    while ((c = (char)pgm_read_byte(s++)) != 0)", "        lcd_putc(c);", "}", "#endif", "",
           "void lcd_print_int_w(int32_t v, uint8_t width)", "{", "    char t[12];", "    uint8_t i = 0, n;",
           "    uint32_t u = v < 0 ? (uint32_t)0 - (uint32_t)v : (uint32_t)v;", "    do {",
           "        t[i++] = (char)('0' + u % 10);", "        u /= 10;", "    } while (u);",
           "    n = (uint8_t)(i + (v < 0));", "    while (n++ < width)", "        lcd_putc(' ');",
           "    if (v < 0)", "        lcd_putc('-');", "    while (i)", "        lcd_putc(t[--i]);", "}", "",
           "void lcd_print_int(int32_t v) { lcd_print_int_w(v, 0); }", "",
           "void lcd_print_hex(uint32_t v, uint8_t digits)", "{", "    if (digits == 0 || digits > 8)",
           "        digits = 8;", "    while (digits--) {", "        uint8_t n = (uint8_t)((v >> (4 * digits)) & 15);",
           "        lcd_putc((char)(n < 10 ? '0' + n : 'A' - 10 + n));", "    }", "}", "",
           "void lcd_display(uint8_t on) { mode = (uint8_t)(on ? mode | 0x04 : mode & ~0x04); lcd_command(mode); }",
           "void lcd_cursor(uint8_t on) { mode = (uint8_t)(on ? mode | 0x02 : mode & ~0x02); lcd_command(mode); }",
           "void lcd_blink(uint8_t on) { mode = (uint8_t)(on ? mode | 0x01 : mode & ~0x01); lcd_command(mode); }", "",
           "void lcd_scroll(int8_t dir)", "{", "    lcd_command((uint8_t)(dir > 0 ? 0x1C : 0x18));",
           "    shift_dir = (uint8_t)(shift_dir + dir);", "}", "",
           "void lcd_create_char(uint8_t n, const uint8_t *rows8)", "{",
           "    lcd_command((uint8_t)(0x40 | ((n & 7) << 3)));", "    for (uint8_t i = 0; i < 8; i++)",
           "        lcd_data((uint8_t)(rows8[i] & 0x1F));", "    lcd_goto(cur_col, cur_row);       /* back to the text */", "}", ""]
    return {"lcd.h": "\n".join(hh), "lcd.c": "\n".join(lib.tidy(cc))}
