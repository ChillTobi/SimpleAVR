"""DS18B20 temperature sensor driver (1-Wire, made in software on one pin).

The pin is a GPIO input with a label (DS18B20 by default) and a 4.7 kOhm pull-up to VCC;
the driver pulls it low itself. Several sensors can share the line (search ROM).
Made: ds18b20.c / ds18b20.h, with the 1-Wire functions onewire_*()."""
import simpleavr_codegen_drvlib as lib

KEY, HEADER, INIT, NAME = "ds18b20", "ds18b20.h", "ds18b20_init();", "the temperature sensor"


def defaults():
    return {"on": False, "label": "DS18B20", "res": 12}


def used(cfg):
    return bool(cfg.get(KEY, {}).get("on"))


def check(gen, cfg, f_cpu, ram):
    d = cfg[KEY]
    out = []
    if d["label"] not in lib.labels(gen, cfg, "gpio_in"):
        out.append(("error", f"DS18B20: no GPIO input with the label '{d['label'] or 'DS18B20'}' "
                    "for the 1-Wire line (with a 4.7 kOhm pull-up to VCC)."))
    k = lib.kind(gen)
    if k == "samd" and f_cpu < 48_000_000:
        out.append(("warning", f"DS18B20: the 1-Wire timing is made for 48 MHz; at "
                    f"{f_cpu // 1_000_000} MHz the read slot may come too late."))
    elif k != "samd" and f_cpu < 4_000_000:
        out.append(("warning", f"DS18B20: at {f_cpu / 1e6:g} MHz the 1-Wire timing is tight; "
                    "4 MHz or more is safer."))
    return out


def generate(gen, cfg, f_cpu):
    d = cfg[KEY]
    ins = lib.labels(gen, cfg, "gpio_in")
    if d["label"] not in ins:
        return {}
    pin = ins[d["label"]]
    k = lib.kind(gen)
    res = max(9, min(12, d["res"]))
    save, restore = lib.irq_c(gen)
    if k == "samd":
        us = lambda n: f"wait_us({n});"                                    # noqa: E731
        slot = (2, 8, 55)
    else:
        us = lambda n: f"_delay_us({n});"                                  # noqa: E731
        slot = (3, 9, 53)

    hh = [f"/* ds18b20.h: DS18B20 temperature sensors, 1-Wire on {pin} ({d['label']}). Made by "
          "the SimpleAVR code generator. */", "#ifndef DS18B20_H", "#define DS18B20_H", "",
          "#include <stdint.h>", "",
          f"#define DS18B20_RESOLUTION {res}      /* bits: 9 (0.5 C, 94 ms) .. 12 (0.0625 C, 750 ms) */",
          "/* the temperature in 1/16 C (t16) as 1/10 C or 1/100 C */",
          "#define DS18B20_C10(t16)   ((int16_t)(((int32_t)(t16) * 10) / 16))",
          "#define DS18B20_C100(t16)  ((int16_t)(((int32_t)(t16) * 100) / 16))", "",
          "/* Call after system_init(): 0 when a sensor answers, 1 none; sets the resolution",
          "   of all sensors. */", "uint8_t ds18b20_init(void);",
          "/* one sensor on the line, without waiting: call it again and again (main loop); the",
          "   first call starts the conversion, it answers DS18B20_BUSY until the time of the",
          "   resolution has passed (millis()), then reads: 0 ok, 1 no sensor, 2 CRC error */",
          "#define DS18B20_BUSY 3", "uint8_t ds18b20_measure(int16_t *t16);", "",
          "/* rom: the 8-byte address of a sensor, or 0 for all (start) / the only one (read) */",
          "uint8_t ds18b20_start(const uint8_t *rom);   /* start a conversion: 0 ok, 1 no sensor */",
          "uint8_t ds18b20_done(void);                  /* 1: the conversion time has passed */",
          "uint8_t ds18b20_read(const uint8_t *rom, int16_t *t16);   /* 0 ok, 1 none, 2 CRC */",
          "uint8_t ds18b20_resolution(const uint8_t *rom, uint8_t bits);   /* 9..12 */",
          "/* the addresses of up to max sensors on the line: their number */",
          "uint8_t ds18b20_search(uint8_t rom[][8], uint8_t max);", "",
          "/* 1-Wire */", "uint8_t onewire_reset(void);          /* 1: a device answered */",
          "void onewire_write(uint8_t b);", "uint8_t onewire_read(void);",
          "uint8_t onewire_crc8(const uint8_t *d, uint8_t n);", "", "#endif", ""]

    cc = ["/* ds18b20.c: DS18B20 / 1-Wire driver. Made by the SimpleAVR code generator. */",
          '#include "ds18b20.h"', '#include "system.h"', '#include "timebase.h"']
    cc += ['#include "sam.h"'] if k == "samd" else ["#include <avr/io.h>", "#include <avr/interrupt.h>"]
    cc += lib.delay_c(gen, f_cpu) + [""]
    cc += lib.pin_c(gen, cfg, pin, "ow") + [""]
    cc += ["/* the conversion times of 9..12 bit, the maximum of the data sheet and 1 ms */",
           "static const uint16_t conv_ms[4] = {95, 189, 376, 751};",
           f"static uint8_t res_bits = {res};          /* of the sensors, set by ds18b20_resolution() */",
           "static uint32_t conv_end;                /* millis() when the conversion is finished */",
           "static uint8_t measuring;", "", "#define SKIP_ROM 0xCC", "#define MATCH_ROM 0x55", "#define SEARCH_ROM 0xF0",
           "#define CONVERT_T 0x44", "#define READ_SCRATCHPAD 0xBE", "#define WRITE_SCRATCHPAD 0x4E",
           "", "uint8_t onewire_reset(void)", "{", "    uint8_t present;", f"    {save}",
           "    ow_low();", "    " + us(480), "    ow_release();", "    " + us(70),
           "    present = !ow_read();", f"    {restore}", "    " + us(410), "    return present;",
           "}", "", "static void write_bit(uint8_t b)", "{", f"    {save}", "    ow_low();",
           "    if (b) {", "        " + us(6), "        ow_release();", "        " + us(64),
           "    } else {", "        " + us(60), "        ow_release();", "        " + us(10), "    }",
           f"    {restore}", "}", "", "static uint8_t read_bit(void)", "{", "    uint8_t b;",
           f"    {save}", "    ow_low();", "    " + us(slot[0]), "    ow_release();",
           "    " + us(slot[1]), "    b = ow_read();", f"    {restore}", "    " + us(slot[2]),
           "    return b;", "}", "",
           "void onewire_write(uint8_t b)", "{", "    for (uint8_t i = 0; i < 8; i++, b >>= 1)",
           "        write_bit(b & 1);", "}", "",
           "uint8_t onewire_read(void)", "{", "    uint8_t b = 0;",
           "    for (uint8_t i = 0; i < 8; i++)", "        b |= (uint8_t)(read_bit() << i);",
           "    return b;", "}", "",
           "uint8_t onewire_crc8(const uint8_t *d, uint8_t n)", "{", "    uint8_t crc = 0;",
           "    while (n--) {", "        uint8_t b = *d++;", "        for (uint8_t i = 0; i < 8; i++) {",
           "            uint8_t mix = (crc ^ b) & 1;", "            crc >>= 1;", "            if (mix)",
           "                crc ^= 0x8C;", "            b >>= 1;", "        }", "    }", "    return crc;",
           "}", "", "/* reset and address one sensor (rom) or all (0) */",
           "static uint8_t select(const uint8_t *rom)", "{", "    if (!onewire_reset())",
           "        return 1;", "    if (rom) {", "        onewire_write(MATCH_ROM);",
           "        for (uint8_t i = 0; i < 8; i++)", "            onewire_write(rom[i]);",
           "    } else {", "        onewire_write(SKIP_ROM);", "    }", "    return 0;", "}", "",
           "uint8_t ds18b20_start(const uint8_t *rom)", "{", "    if (select(rom))",
           "        return 1;", "    onewire_write(CONVERT_T);",
           "    conv_end = millis() + conv_ms[res_bits - 9];", "    return 0;", "}", "",
           "uint8_t ds18b20_done(void) { return time_reached(conv_end); }", "",
           "uint8_t ds18b20_read(const uint8_t *rom, int16_t *t16)", "{", "    uint8_t s[9];",
           "    if (select(rom))", "        return 1;", "    onewire_write(READ_SCRATCHPAD);",
           "    for (uint8_t i = 0; i < 9; i++)", "        s[i] = onewire_read();",
           "    if (onewire_crc8(s, 8) != s[8])", "        return 2;",
           "    int16_t t = (int16_t)((uint16_t)s[1] << 8 | s[0]);",
           "    uint8_t bits = (uint8_t)(9 + ((s[4] >> 5) & 3));",
           "    t &= (int16_t)~((1 << (12 - bits)) - 1);   /* the undefined low bits */",
           "    *t16 = t;", "    return 0;", "}", "",
           "uint8_t ds18b20_resolution(const uint8_t *rom, uint8_t bits)", "{",
           "    if (bits < 9)", "        bits = 9;", "    if (bits > 12)", "        bits = 12;",
           "    if (select(rom))", "        return 1;", "    onewire_write(WRITE_SCRATCHPAD);",
           "    onewire_write(0x4B);                /* TH, TL: the default alarm limits */",
           "    onewire_write(0x46);", "    onewire_write((uint8_t)(((bits - 9) << 5) | 0x1F));",
           "    res_bits = bits;", "    return 0;", "}", "",
           "uint8_t ds18b20_measure(int16_t *t16)", "{", "    if (!measuring) {",
           "        if (ds18b20_start(0))", "            return 1;", "        measuring = 1;",
           "        return DS18B20_BUSY;", "    }", "    if (!ds18b20_done())",
           "        return DS18B20_BUSY;", "    measuring = 0;", "    return ds18b20_read(0, t16);", "}", "",
           "uint8_t ds18b20_init(void)", "{", "    ow_release();",
           "    if (!onewire_reset())", "        return 1;",
           "    return ds18b20_resolution(0, DS18B20_RESOLUTION);", "}", "",
           "/* the search ROM of Maxim's application note 187 */",
           "uint8_t ds18b20_search(uint8_t rom[][8], uint8_t max)", "{",
           "    uint8_t id[8] = {0}, last = 0, n = 0, done = 0;",
           "    while (!done && n < max) {", "        uint8_t fork = 0;",
           "        if (!onewire_reset())", "            break;", "        onewire_write(SEARCH_ROM);",
           "        for (uint8_t bit = 1; bit <= 64; bit++) {",
           "            uint8_t a = read_bit(), b = read_bit(), dir;",
           "            uint8_t *byte = &id[(bit - 1) >> 3], m = (uint8_t)(1u << ((bit - 1) & 7));",
           "            if (a && b)", "                return n;            /* nobody answers */",
           "            if (a != b) {", "                dir = a;", "            } else {",
           "                dir = bit < last ? (*byte & m) != 0 : bit == last;",
           "                if (!dir)", "                    fork = bit;", "            }",
           "            if (dir)", "                *byte |= m;", "            else",
           "                *byte &= (uint8_t)~m;", "            write_bit(dir);", "        }",
           "        last = fork;", "        if (last == 0)", "            done = 1;",
           "        if (onewire_crc8(id, 7) == id[7]) {", "            for (uint8_t i = 0; i < 8; i++)",
           "                rom[n][i] = id[i];", "            n++;", "        }", "    }",
           "    return n;", "}", ""]
    return {"ds18b20.h": "\n".join(hh), "ds18b20.c": "\n".join(cc)}
