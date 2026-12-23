"""DS3231 / DS1307 real-time clock driver on the I2C master of the settings.
Made: rtc.c / rtc.h."""
import simpleavr_codegen_drvlib as lib

KEY, HEADER, INIT, NAME = "rtc_clock", "rtc.h", "rtc_init();", "the real-time clock"
CHIPS = (("ds3231", "DS3231 (temperature compensated, alarms)"), ("ds1307", "DS1307 (56 bytes RAM)"))
SQW = (("off", "Off"), ("1hz", "1 Hz"), ("1k", "1.024 kHz (DS3231) / 4.096 kHz (DS1307)"),
       ("4k", "4.096 kHz (DS3231) / 8.192 kHz (DS1307)"), ("8k", "8.192 kHz (DS3231) / 32.768 kHz (DS1307)"))


def defaults():
    return {"on": False, "bus": "", "chip": "ds3231", "sqw": "off", "h24": True}


def used(cfg):
    return bool(cfg.get(KEY, {}).get("on"))


def check(gen, cfg, f_cpu, ram):
    b = lib.pick(gen, cfg, KEY, ("i2c",))
    if b is None:
        return [lib.no_bus(gen, cfg, KEY, "RTC", ("i2c",))]
    out = []
    fr = cfg.get(b[0], {}).get("freq", 100_000)
    if cfg[KEY]["chip"] == "ds1307" and fr > 100_000:
        out.append(("warning", f"RTC: the DS1307 takes SCL up to 100 kHz, {b[0].upper()} runs "
                    f"at {fr // 1000} kHz."))
    elif fr > 400_000:
        out.append(("warning", f"RTC: the DS3231 takes SCL up to 400 kHz, {b[0].upper()} runs "
                    f"at {fr // 1000} kHz."))
    return out


def generate(gen, cfg, f_cpu):
    b = lib.pick(gen, cfg, KEY, ("i2c",))
    if b is None:
        return {}
    inst = b[0]
    r = cfg[KEY]
    ds31 = r["chip"] == "ds3231"
    chip = "DS3231" if ds31 else "DS1307"
    if ds31:
        ctrl = {"off": 0x1C, "1hz": 0x00, "1k": 0x08, "4k": 0x10, "8k": 0x18}[r["sqw"]]
    else:
        ctrl = {"off": 0x00, "1hz": 0x10, "1k": 0x11, "4k": 0x12, "8k": 0x13}[r["sqw"]]
    hh = [f"/* rtc.h: {chip} real-time clock on {inst.upper()}. Made by the SimpleAVR code "
          "generator. */", "#ifndef RTC_H", "#define RTC_H", "", "#include <stdint.h>", "",
          "#define RTC_ADDRESS 0x68", f"#define RTC_{chip} 1", "",
          "typedef struct {", "    uint8_t sec, min, hour;     /* 0..59, 0..59, 0..23 */",
          "    uint8_t wday;               /* 1..7, the day of the week (1 = Monday, as you like) */",
          "    uint8_t day, month;         /* 1..31, 1..12 */", "    uint16_t year;              /* 2000..2099 */",
          "} rtc_time_t;", "",
          "/* Call after system_init(): starts the oscillator; 0 ok, 1 the clock does not answer */",
          "uint8_t rtc_init(void);", "uint8_t rtc_get(rtc_time_t *t);         /* 0 ok, 1 error */",
          "uint8_t rtc_set(const rtc_time_t *t);   /* 0 ok, 1 error; clears the power-lost flag */",
          "/* 1: the time stopped (first power-up or the battery ran out) and needs rtc_set() */",
          "uint8_t rtc_lost_power(void);",
          "/* the day of the week from the date: 1 Monday .. 7 Sunday */",
          "uint8_t rtc_weekday(uint16_t year, uint8_t month, uint8_t day);",
          "uint8_t rtc_read(uint8_t reg, uint8_t *d, uint8_t n);       /* registers */",
          "uint8_t rtc_write(uint8_t reg, const uint8_t *d, uint8_t n);"]
    if ds31:
        hh += ["", "/* the temperature of the chip in 1/4 C (updated every 64 s) */",
               "int16_t rtc_temperature(void);",
               "/* alarm 1 every day at hour:min:sec; the INT/SQW pin goes low (with the square",
               "   wave off) */",
               "uint8_t rtc_alarm_daily(uint8_t hour, uint8_t min, uint8_t sec);",
               "uint8_t rtc_alarm_fired(void);   /* 1 once after the alarm, clears it */",
               "void rtc_alarm_off(void);",
               "int8_t rtc_aging(int8_t offset);   /* the crystal trim (-128..127, +-0.1 ppm a step) */"]
    else:
        hh += ["", "/* the 56 bytes of battery-backed RAM (address 0..55) */",
               "uint8_t rtc_ram_read(uint8_t addr, uint8_t *d, uint8_t n);",
               "uint8_t rtc_ram_write(uint8_t addr, const uint8_t *d, uint8_t n);"]
    hh += ["", "#endif", ""]

    cc = ["/* rtc.c: real-time clock driver. Made by the SimpleAVR code generator. */",
          '#include "rtc.h"', '#include "system.h"', f'#include "{inst}.h"', ""]
    cc += lib.i2c_c(gen, inst) + [""]
    cc += ["static uint8_t bcd(uint8_t v) { return (uint8_t)(((v / 10) << 4) | (v % 10)); }",
           "static uint8_t dec(uint8_t v) { return (uint8_t)((v >> 4) * 10 + (v & 15)); }", "",
           "uint8_t rtc_read(uint8_t reg, uint8_t *d, uint8_t n) { return i2c_rd(RTC_ADDRESS, reg, d, n); }",
           "", "uint8_t rtc_write(uint8_t reg, const uint8_t *d, uint8_t n)", "{",
           "    uint8_t b[1 + 16];", "    if (n > 16)", "        return 1;", "    b[0] = reg;",
           "    for (uint8_t i = 0; i < n; i++)", "        b[1 + i] = d[i];",
           "    return i2c_wr(RTC_ADDRESS, b, (uint8_t)(n + 1));", "}", "",
           "static uint8_t put(uint8_t reg, uint8_t v) { return rtc_write(reg, &v, 1); }", "",
           "uint8_t rtc_weekday(uint16_t y, uint8_t m, uint8_t d)", "{",
           "    static const uint8_t t[12] = {0, 3, 2, 5, 0, 3, 5, 1, 4, 6, 2, 4};",
           "    if (m < 3)", "        y--;",
           "    uint8_t w = (uint8_t)((y + y / 4 - y / 100 + y / 400 + t[m - 1] + d) % 7);   /* 0 Sunday */",
           "    return w ? w : 7;", "}", "",
           "uint8_t rtc_get(rtc_time_t *t)", "{", "    uint8_t b[7];", "    if (rtc_read(0x00, b, 7))",
           "        return 1;", "    t->sec = dec(b[0] & 0x7F);", "    t->min = dec(b[1] & 0x7F);",
           "    if (b[2] & 0x40) {                  /* 12 h mode: to 24 h */",
           "        uint8_t h = dec(b[2] & 0x1F) % 12;", "        t->hour = (uint8_t)(h + ((b[2] & 0x20) ? 12 : 0));",
           "    } else {", "        t->hour = dec(b[2] & 0x3F);", "    }", "    t->wday = b[3] & 7;",
           "    t->day = dec(b[4] & 0x3F);", "    t->month = dec(b[5] & 0x1F);",
           "    t->year = (uint16_t)(2000 + dec(b[6]));", "    return 0;", "}", "",
           "uint8_t rtc_set(const rtc_time_t *t)", "{", "    uint8_t b[7];",
           "    b[0] = bcd(t->sec % 60);   /* DS1307: CH = 0 starts the clock */",
           "    b[1] = bcd(t->min % 60);", "    b[2] = bcd(t->hour % 24);      /* 24 h mode */",
           "    b[3] = t->wday >= 1 && t->wday <= 7 ? t->wday : rtc_weekday(t->year, t->month, t->day);",
           "    b[4] = bcd(t->day);", "    b[5] = bcd(t->month);",
           "    b[6] = bcd((uint8_t)(t->year >= 2000 ? (t->year - 2000) % 100 : t->year % 100));",
           "    if (rtc_write(0x00, b, 7))", "        return 1;"]
    if ds31:
        cc += ["    uint8_t s;", "    if (rtc_read(0x0F, &s, 1))", "        return 1;",
               "    return put(0x0F, s & (uint8_t)~0x80);   /* clear OSF */", "}", "",
               "uint8_t rtc_lost_power(void)", "{", "    uint8_t s = 0x80;", "    rtc_read(0x0F, &s, 1);",
               "    return (s & 0x80) != 0;            /* OSF: the oscillator stopped */", "}", "",
               "uint8_t rtc_init(void)", "{", "    uint8_t c;", "    if (rtc_read(0x0E, &c, 1))",
               "        return 1;",
               f"    return put(0x0E, 0x{ctrl:02X});         /* EOSC on; " +
               ("INT/SQW for the alarms" if r["sqw"] == "off" else f"square wave {r['sqw']}") + " */",
               "}", "",
               "int16_t rtc_temperature(void)", "{", "    uint8_t b[2] = {0, 0};", "    rtc_read(0x11, b, 2);",
               "    return (int16_t)((int16_t)(int8_t)b[0] * 4 + (b[1] >> 6));", "}", "",
               "uint8_t rtc_alarm_daily(uint8_t hour, uint8_t min, uint8_t sec)", "{",
               "    uint8_t a[4] = {bcd(sec), bcd(min), bcd(hour), 0x80};   /* A1M4: hours, minutes, seconds match */",
               "    uint8_t c;", "    if (rtc_write(0x07, a, 4) || rtc_read(0x0E, &c, 1))", "        return 1;",
               "    put(0x0F, 0x00);                     /* clear the flags */",
               "    return put(0x0E, (uint8_t)(c | 0x05));   /* INTCN, A1IE */", "}", "",
               "uint8_t rtc_alarm_fired(void)", "{", "    uint8_t s = 0;", "    if (rtc_read(0x0F, &s, 1) || !(s & 1))",
               "        return 0;", "    put(0x0F, s & (uint8_t)~0x03);", "    return 1;", "}", "",
               "void rtc_alarm_off(void)", "{", "    uint8_t c;", "    if (!rtc_read(0x0E, &c, 1))",
               "        put(0x0E, c & (uint8_t)~0x03);", "    put(0x0F, 0x00);", "}", "",
               "int8_t rtc_aging(int8_t offset)", "{", "    put(0x10, (uint8_t)offset);",
               "    uint8_t c;", "    if (!rtc_read(0x0E, &c, 1))",
               "        put(0x0E, (uint8_t)(c | 0x20));      /* CONV: use it now */",
               "    return offset;", "}", ""]
    else:
        cc += ["    return 0;", "}", "",
               "uint8_t rtc_lost_power(void)", "{", "    uint8_t s = 0x80;", "    rtc_read(0x00, &s, 1);",
               "    return (s & 0x80) != 0;            /* CH: the clock is halted */", "}", "",
               "uint8_t rtc_init(void)", "{", "    uint8_t s, h;",
               "    if (rtc_read(0x00, &s, 1) || rtc_read(0x02, &h, 1))", "        return 1;",
               "    if (h & 0x40) {                     /* 12 h mode: to 24 h */",
               "        uint8_t v = (uint8_t)(((h >> 4) & 1) * 10 + (h & 15)) % 12;",
               "        put(0x02, bcd((uint8_t)(v + ((h & 0x20) ? 12 : 0))));", "    }",
               f"    return put(0x07, 0x{ctrl:02X});         /* SQW/OUT: " +
               ("off" if r["sqw"] == "off" else r["sqw"]) + " */", "}", "",
               "uint8_t rtc_ram_read(uint8_t addr, uint8_t *d, uint8_t n)", "{",
               "    if (addr + n > 56)", "        return 1;", "    return rtc_read((uint8_t)(0x08 + addr), d, n);", "}", "",
               "uint8_t rtc_ram_write(uint8_t addr, const uint8_t *d, uint8_t n)", "{",
               "    while (n) {", "        uint8_t k = n > 16 ? 16 : n;", "        if (addr + k > 56 || rtc_write((uint8_t)(0x08 + addr), d, k))",
               "            return 1;", "        addr = (uint8_t)(addr + k);", "        d += k;", "        n = (uint8_t)(n - k);",
               "    }", "    return 0;", "}", ""]
    return {"rtc.h": "\n".join(hh), "rtc.c": "\n".join(cc)}
