"""Ready-made example programs for the code generators: an OLED clock and a radio ping-pong.

They sit on the drivers (OLED, RTC, nRF24L01, LCD) and are written as example.c / example.h
with example_init() and example_task(); main.c calls them like a driver's. Nothing waits:
they run on the time base. The same code builds for every target.

  clock     digital or analog clock on the OLED. The time comes from the DS3231/DS1307 when
            that driver is on, else a software clock (counted with millis()) that starts at
            the time the project was built.
  pingpong  two boards with an nRF24L01 each: board A sends a counter every interval, board B
            sends it back; A counts the answers and lost packets and measures the round-trip
            time. The results show on the OLED or the LCD (whichever is on) and stay in the
            variables example_sent / example_received / example_lost."""
import math

import simpleavr_codegen_nrf24 as nrf

KEY, HEADER, INIT, NAME = "example", "example.h", "example_init();", "the example"
TASK = "example_task();"
WHICH = (("clock", "OLED clock"), ("pingpong", "Radio ping-pong (nRF24L01)"))
STYLES = (("digital", "Digital"), ("analog", "Analog (hands)"))
ROLES = (("A", "A: sends the pings"), ("B", "B: answers with pongs"))


def defaults():
    return {"on": False, "which": "clock", "style": "digital", "role": "A", "interval": 500}


def used(cfg):
    return bool(cfg.get(KEY, {}).get("on"))


def _size(cfg):
    w, h = cfg["ssd1306"]["size"].split("x")
    return int(w), int(h)


def check(gen, cfg, f_cpu, ram):
    d = cfg[KEY]
    out = []
    if d["which"] == "clock":
        if not cfg["ssd1306"]["on"]:
            out.append(("error", "Example: the OLED clock needs the OLED driver (switch it on "
                        "and give it its I2C or SPI pins)."))
        elif not cfg["ssd1306"]["buffer"]:
            out.append(("error", "Example: the OLED clock draws graphics: switch the OLED "
                        "frame buffer on."))
        if d["style"] not in dict(STYLES):
            out.append(("error", "Example: unknown clock style."))
    else:
        n = cfg["nrf24"]
        if not n["on"]:
            out.append(("error", "Example: the ping-pong needs the nRF24L01 driver (switch it "
                        "on and give it SPI, CE and CSN)."))
        else:
            if not n["dynamic"] and n["payload"] < 4:
                out.append(("error", "Example: the ping-pong packet has 4 bytes; the fixed "
                            "packet length of the radio is smaller."))
            if n["tx_addr"].strip().lower() == n["rx_addr"].strip().lower():
                out.append(("error", "Example: the TX and RX address of the radio must differ "
                            "(board B swaps them)."))
        if d["role"] not in dict(ROLES):
            out.append(("error", "Example: unknown role."))
        if not (20 <= d["interval"] <= 10000):
            out.append(("error", "Example: the ping interval is 20 to 10000 ms."))
        if not cfg["ssd1306"]["on"] and not cfg["hd44780"]["on"]:
            out.append(("warning", "Example: no OLED or LCD is on, the results stay in the "
                        "variables example_sent, example_received and example_lost."))
        elif cfg["hd44780"]["on"] and not cfg["ssd1306"]["on"] and cfg["hd44780"].get("queue", 64) < 24:
            out.append(("warning", "Example: the LCD queue is small; the results are written "
                        "one row at a time, that needs about 24 places."))
    return out


def generate(gen, cfg, f_cpu):
    d = cfg[KEY]
    if d["which"] == "clock":
        return _clock(cfg, d)
    return _pingpong(cfg, d)


# ---------------------------------------------------------------------------------- clock
def _clock(cfg, d):
    w, h = _size(cfg)
    rtc = bool(cfg["rtc_clock"]["on"])
    analog = d["style"] == "analog"
    hh = ["/* example.h: OLED clock. Made by the SimpleAVR code generator. */",
          "#ifndef EXAMPLE_H", "#define EXAMPLE_H", "", "#include <stdint.h>", "",
          "void example_init(void);", "void example_task(void);   /* call in the main loop */", "",
          "#endif", ""]
    cc = ["/* example.c: a clock on the OLED (" + ("analog" if analog else "digital") + "), the time from " +
          ("the real-time clock chip" if rtc else "a software clock that starts at the build time") +
          ".", "   Made by the SimpleAVR code generator. */",
          '#include "example.h"', '#include "ssd1306.h"', '#include "timebase.h"']
    if rtc:
        cc.append('#include "rtc.h"')
    cc += ["", "typedef struct {", "    uint8_t sec, min, hour, day, month;", "    uint16_t year;",
           "} clk_t;", "", "static clk_t now;", "static uint32_t next_tick;   /* millis() of the next second */",
           "static uint8_t changed = 1;", "",
           "/* the build time: __DATE__ is 'Mmm dd yyyy', __TIME__ is 'hh:mm:ss' */",
           "#define DIG(c) ((c) - '0')", "static void from_build(clk_t *t)", "{",
           '    static const char names[] = "JanFebMarAprMayJunJulAugSepOctNovDec";',
           "    const char *dt = __DATE__;", "    const char *tm = __TIME__;", "    uint8_t m;", "",
           "    t->hour = (uint8_t)(DIG(tm[0]) * 10 + DIG(tm[1]));",
           "    t->min = (uint8_t)(DIG(tm[3]) * 10 + DIG(tm[4]));",
           "    t->sec = (uint8_t)(DIG(tm[6]) * 10 + DIG(tm[7]));",
           "    t->day = (uint8_t)((dt[4] == ' ' ? 0 : DIG(dt[4])) * 10 + DIG(dt[5]));",
           "    t->year = (uint16_t)(DIG(dt[7]) * 1000 + DIG(dt[8]) * 100 + DIG(dt[9]) * 10 + DIG(dt[10]));",
           "    t->month = 1;", "    for (m = 0; m < 12; m++) {",
           "        if (dt[0] == names[m * 3] && dt[1] == names[m * 3 + 1] && dt[2] == names[m * 3 + 2])",
           "            t->month = (uint8_t)(m + 1);", "    }", "}", ""]
    if not rtc:
        cc += ["static uint8_t days_in(uint8_t month, uint16_t year)", "{",
               "    static const uint8_t dim[12] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};", "",
               "    if (month == 2 && (year % 4 == 0 && (year % 100 != 0 || year % 400 == 0)))",
               "        return 29;", "    return dim[(month - 1) % 12];", "}", "",
               "static void tick(void)", "{", "    if (++now.sec < 60)", "        return;", "    now.sec = 0;",
               "    if (++now.min < 60)", "        return;", "    now.min = 0;", "    if (++now.hour < 24)",
               "        return;", "    now.hour = 0;", "    if (++now.day <= days_in(now.month, now.year))",
               "        return;", "    now.day = 1;", "    if (++now.month <= 12)", "        return;",
               "    now.month = 1;", "    now.year++;", "}", ""]
    side = analog and w >= 2 * h
    if not analog or side:
        cc += ["static char *put2(char *p, uint8_t v)", "{", "    *p++ = (char)('0' + v / 10);",
               "    *p++ = (char)('0' + v % 10);", "    return p;", "}", ""]
    if analog:
        sin60 = [round(100 * math.sin(2 * math.pi * i / 60)) for i in range(60)]
        r = h // 2 - 1 if side else min(w, h) // 2 - 1
        cx = (w - r - 1) if side else w // 2
        cy = h // 2
        cc += [f"#define EX_CX {cx}", f"#define EX_CY {cy}", f"#define EX_R  {r}", "",
               "static const int8_t sin60[60] = {"]
        for i in range(0, 60, 15):
            cc.append("    " + ", ".join(str(v) for v in sin60[i:i + 15]) + ",")
        cc += ["};", "",
               "/* a line from the center (or from inner) to the length len at the angle a (0..59 = one",
               "   minute step, clockwise from 12 o'clock) */",
               "static void ray(uint8_t a, uint8_t inner, uint8_t len, uint8_t color)", "{",
               "    int16_t s = sin60[a % 60], c = sin60[(a + 15) % 60];", "",
               "    ssd1306_line((int16_t)(EX_CX + inner * s / 100), (int16_t)(EX_CY - inner * c / 100),",
               "                 (int16_t)(EX_CX + len * s / 100), (int16_t)(EX_CY - len * c / 100), color);", "}", "",
               "static void draw(void)", "{", "    uint8_t i;"]
        cc += ["    char s[12];", "    char *p;"] if side else []
        cc += ["", "    ssd1306_fill(SSD1306_BLACK);", "    ssd1306_circle(EX_CX, EX_CY, EX_R, SSD1306_WHITE);",
               "    for (i = 0; i < 60; i += 5)", f"        ray(i, EX_R - {2 if r < 20 else 3}, EX_R - 1, SSD1306_WHITE);",
               "    ray((uint8_t)((now.hour % 12) * 5 + now.min / 12), 0, EX_R * 5 / 9, SSD1306_WHITE);",
               "    ray(now.min, 0, EX_R * 7 / 9, SSD1306_WHITE);",
               "    ray(now.sec, 0, EX_R - 3, SSD1306_WHITE);"]
        if side:
            cc += ["    p = put2(s, now.hour);", "    *p++ = ':';", "    p = put2(p, now.min);", "    *p++ = ':';",
                   "    p = put2(p, now.sec);", "    *p = 0;",
                   f"    ssd1306_text(0, {max(0, h // 2 - 8)}, s, 1, SSD1306_WHITE);",
                   "    p = s;", "    p = put2(p, (uint8_t)(now.year / 100));", "    p = put2(p, (uint8_t)(now.year % 100));",
                   "    *p++ = '-';", "    p = put2(p, now.month);", "    *p++ = '-';", "    p = put2(p, now.day);", "    *p = 0;",
                   f"    ssd1306_text(0, {h // 2 + 4}, s, 1, SSD1306_WHITE);"]
        cc += ["    ssd1306_update();", "}", ""]
    else:
        sc_a, sc_b = w // 30, (h - 16) // 8
        sc = max(1, min(4, sc_a, sc_b))
        x0 = (w - 30 * sc) // 2
        cc += [f"#define EX_SCALE {sc}", "", "static void draw(void)", "{", "    char s[12];", "    char *p;", "",
               "    ssd1306_fill(SSD1306_BLACK);", "    p = put2(s, now.hour);",
               "    *p++ = (now.sec & 1) ? ' ' : ':';             /* the colon blinks */", "    p = put2(p, now.min);",
               "    *p = 0;", f"    ssd1306_text({x0}, 0, s, EX_SCALE, SSD1306_WHITE);",
               "    p = put2(s, now.sec);", "    *p = 0;"]
        if w >= 84:
            cc += [f"    ssd1306_text({w - 12}, {h - 8}, s, 1, SSD1306_WHITE);",
                   "    p = s;", "    p = put2(p, (uint8_t)(now.year / 100));", "    p = put2(p, (uint8_t)(now.year % 100));",
                   "    *p++ = '-';", "    p = put2(p, now.month);", "    *p++ = '-';", "    p = put2(p, now.day);", "    *p = 0;",
                   f"    ssd1306_text(0, {h - 8}, s, 1, SSD1306_WHITE);"]
        else:
            cc += [f"    ssd1306_text({(w - 12) // 2}, {h - 8}, s, 1, SSD1306_WHITE);"]
        cc += ["    ssd1306_update();", "}", ""]
    cc += ["void example_init(void)", "{"]
    if rtc:
        cc += ["    rtc_time_t t;", "",
               "    from_build(&now);", "    if (rtc_lost_power()) {            /* first power-up or empty battery: the build time */",
               "        t.sec = now.sec; t.min = now.min; t.hour = now.hour; t.day = now.day;",
               "        t.month = now.month; t.year = now.year; t.wday = rtc_weekday(now.year, now.month, now.day);",
               "        rtc_set(&t);", "    }"]
    else:
        cc += ["    from_build(&now);"]
    cc += ["    next_tick = millis() + 1000;", "}", "", "void example_task(void)", "{"]
    if rtc:
        cc += ["    if (time_reached(next_tick)) {             /* read the chip once a second */",
               "        rtc_time_t t;", "", "        next_tick += 1000;", "        if (!rtc_get(&t)) {",
               "            now.sec = t.sec; now.min = t.min; now.hour = t.hour;",
               "            now.day = t.day; now.month = t.month; now.year = t.year;", "            changed = 1;",
               "        }", "    }"]
    else:
        cc += ["    while (time_reached(next_tick)) {          /* a second, or more if the loop was late */",
               "        next_tick += 1000;", "        tick();", "        changed = 1;", "    }"]
    cc += ["    if (changed && ssd1306_ready()) {", "        changed = 0;", "        draw();", "    }", "}", ""]
    return {"example.h": "\n".join(hh), "example.c": "\n".join(cc)}


# ------------------------------------------------------------------------------ ping-pong
def _pingpong(cfg, d):
    n = cfg["nrf24"]
    aw = n["aw"]
    a = nrf.parse_addr(n["tx_addr"], aw) or [0xE7] * aw
    b = nrf.parse_addr(n["rx_addr"], aw) or [0xC2] * aw
    role_a = d["role"] == "A"
    oled = bool(cfg["ssd1306"]["on"])
    lcd = bool(cfg["hd44780"]["on"]) and not oled
    hx = lambda v: ", ".join(f"0x{x:02X}" for x in v)       # noqa: E731
    hh = ["/* example.h: radio ping-pong, board " + d["role"] + ". Made by the SimpleAVR code generator. */",
          "#ifndef EXAMPLE_H", "#define EXAMPLE_H", "", "#include <stdint.h>", "",
          "void example_init(void);", "void example_task(void);   /* call in the main loop */", "",
          "/* board A: pings sent, pongs received, pings lost (no acknowledge or no pong);",
          "   board B: example_sent = pongs sent, example_received = pings received */",
          "extern uint32_t example_sent, example_received, example_lost;",
          "extern uint16_t example_rtt_ms;     /* board A: the last round trip */", "", "#endif", ""]
    cc = ["/* example.c: radio ping-pong, board " + d["role"] + (" (sends the pings)" if role_a else " (answers with pongs)") +
          ".", "   Made by the SimpleAVR code generator. */",
          '#include "example.h"', '#include "nrf24.h"', '#include "timebase.h"']
    if oled:
        cc.append('#include "ssd1306.h"')
    if lcd:
        cc.append('#include "lcd.h"')
    cc += ["", f"#define PING_MS    {d['interval']}      /* time between two pings */", "#define PONG_WAIT  250      /* ms to wait for the answer */", "",
           "/* the packet: 'P', 'I' (ping) or 'O' (pong), the counter (low byte, high byte) */",
           "#define PKT_LEN 4", "",
           "uint32_t example_sent, example_received, example_lost;", "uint16_t example_rtt_ms;",
           "static uint8_t started;", "static uint8_t rx[NRF24_PAYLOAD];", ""]
    if not role_a:
        cc += ["/* board B listens where A sends and answers where A listens: the addresses swapped */",
               f"static const uint8_t b_tx[{aw}] = {{{hx(b)}}};", f"static const uint8_t b_rx[{aw}] = {{{hx(a)}}};", ""]
    disp = oled or lcd
    if disp:
        cc += ["static char *put_u(char *p, uint32_t v)", "{", "    char t[10];", "    uint8_t i = 0;", "", "    do {",
           "        t[i++] = (char)('0' + v % 10);", "        v /= 10;", "    } while (v);", "    while (i)",
           "        *p++ = t[--i];", "    return p;", "}", "", "static char *put_s(char *p, const char *s)", "{",
           "    while (*s)", "        *p++ = *s++;", "    return p;", "}", ""]
    if role_a:
        cc += ["static uint16_t seq;", "static uint8_t waiting, sending;", "static uint32_t t_send, next_ping, noack;", ""]
    else:
        cc += ["static uint8_t pending;", "static uint8_t reply[PKT_LEN];", "static uint16_t last_seq;", ""]
    # the text lines (only with a display)
    main_cc, cc = cc, []
    cc += ["/* the four text lines of the display */", "static void line_text(uint8_t row, char *s)", "{"]
    if role_a:
        cc += ["    char *p = s;", "",
               "    switch (row) {", "    case 0:", '        p = put_s(p, "Ping A tx");', "        p = put_u(p, example_sent);",
               '        p = put_s(p, " rx");', "        p = put_u(p, example_received);", "        break;", "    case 1:",
               '        p = put_s(p, "lost ");', "        p = put_u(p, example_lost);", '        p = put_s(p, " rtt ");',
               "        p = put_u(p, example_rtt_ms);", '        p = put_s(p, " ms");', "        break;", "    case 2:",
               '        p = put_s(p, "no-ack ");', "        p = put_u(p, noack);", "        break;", "    default:",
               '        p = put_s(p, "seq ");', "        p = put_u(p, seq);", "        break;", "    }", "    *p = 0;"]
    else:
        cc += ["    char *p = s;", "",
               "    switch (row) {", "    case 0:", '        p = put_s(p, "Pong B rx");', "        p = put_u(p, example_received);",
               '        p = put_s(p, " tx");', "        p = put_u(p, example_sent);", "        break;", "    case 1:",
               '        p = put_s(p, "last seq ");', "        p = put_u(p, last_seq);", "        break;", "    default:",
               "        break;", "    }", "    *p = 0;"]
    cc += ["}", ""]
    cc += ["static void status_line(uint8_t row, char *s)    /* the radio is not ready: say so */", "{",
           "    char *p = s;", "", "    if (row == 0)", '        p = put_s(p, "Ping-pong ' + d["role"] + '");',
           "    else if (row == 1)", '        p = put_s(p, nrf24_state() == NRF24_NONE ? "no radio!" : "starting...");',
           "    *p = 0;", "}", ""]
    cc += ["static uint32_t next_show;", "static uint8_t show_row;", ""]
    if oled or lcd:
        cols, rows = ("SSD1306_COLS", "SSD1306_ROWS") if oled else ("LCD_COLS", "LCD_ROWS")
        cc += ["static void show(void)", "{", "    char s[48];                         /* longer than any line */", "    uint8_t i;", ""]
        if oled:
            cc += ["    if (!ssd1306_ready())", "        return;"]
        else:
            cc += ["    if (!lcd_ready() || lcd_free() < LCD_COLS + 1)", "        return;"]
        cc += ["    if (nrf24_state() == NRF24_READY)", "        line_text(show_row, s);", "    else",
               "        status_line(show_row, s);", f"    for (i = 0; s[i] && i < {cols}; i++)", "        ;",
               f"    while (i < {cols})", "        s[i++] = ' ';           /* clears what was there */", "    s[i] = 0;"]
        if oled:
            cc += ["    ssd1306_goto(0, show_row);", "    ssd1306_puts(s);"]
        else:
            cc += ["    lcd_goto(0, show_row);", "    lcd_puts(s);"]
        cc += [f"    if (++show_row >= (uint8_t)({rows} < 4 ? {rows} : 4)) {{", "        show_row = 0;"]
        if oled:
            cc += ["#if SSD1306_BUFFER", "        ssd1306_update();", "#endif"]
        cc += ["    }", "}", ""]
    if disp:
        main_cc += cc
    cc = main_cc
    cc += ["void example_init(void)", "{", "    started = 0;"] + (["    next_show = millis() + 200;"] if disp else []) + ["}", "",
           "static uint16_t rd16(const uint8_t *b) { return (uint16_t)(b[2] | (b[3] << 8)); }", "",
           "void example_task(void)", "{", "    uint8_t n;", ""]
    cc += ["    if (nrf24_state() == NRF24_READY && !started) {", "        started = 1;"]
    if not role_a:
        cc += ["        nrf24_set_tx_address(b_tx);", "        nrf24_set_rx_address(b_rx);"]
    cc += ["        nrf24_listen();", "    }", "    if (started) {", "        n = nrf24_available() ? nrf24_read(rx, sizeof rx) : 0;"]
    if role_a:
        cc += ["        if (n >= PKT_LEN && rx[0] == 'P' && rx[1] == 'O' && waiting && rd16(rx) == seq) {",
               "            example_rtt_ms = (uint16_t)(millis() - t_send);", "            example_received++;",
               "            waiting = 0;", "        }",
               "        if (sending && !nrf24_busy()) {              /* the ping is out */",
               "            sending = 0;", "            if (nrf24_sent() != 1) {                 /* nobody acknowledged */",
               "                noack++;", "                example_lost++;", "                waiting = 0;", "            }", "        }",
               "        if (waiting && !sending && time_reached(t_send + PONG_WAIT)) {",
               "            example_lost++;                          /* the pong did not come */", "            waiting = 0;", "        }",
               "        if (!waiting && !sending && !nrf24_busy() && time_reached(next_ping)) {",
               "            uint8_t b[PKT_LEN];", "", "            seq++;", "            b[0] = 'P';", "            b[1] = 'I';",
               "            b[2] = (uint8_t)seq;", "            b[3] = (uint8_t)(seq >> 8);",
               "            if (nrf24_send(b, PKT_LEN) == 0) {", "                example_sent++;", "                sending = 1;",
               "                waiting = 1;", "                t_send = millis();", "                next_ping = t_send + PING_MS;", "            }",
               "        }"]
    else:
        cc += ["        if (n >= PKT_LEN && rx[0] == 'P' && rx[1] == 'I') {", "            reply[0] = 'P';", "            reply[1] = 'O';",
               "            reply[2] = rx[2];", "            reply[3] = rx[3];", "            last_seq = rd16(rx);",
               "            example_received++;", "            pending = 1;", "        }",
               "        if (pending && !nrf24_busy() && nrf24_send(reply, PKT_LEN) == 0) {", "            example_sent++;",
               "            pending = 0;", "        }"]
    cc += ["    }"]
    if disp:
        cc += ["    if (time_reached(next_show)) {", "        next_show += 80;", "        show();", "    }"]
    cc += ["}", ""]
    return {"example.h": "\n".join(hh), "example.c": "\n".join(cc)}
