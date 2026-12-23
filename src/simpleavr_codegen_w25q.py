"""W25Qxx SPI NOR flash driver (W25Q16 .. W25Q256 and compatible, e.g. 25LQ, GD25Q) on the SPI
master of the settings. CS is a GPIO output with a label. Made: w25q.c / w25q.h."""
import simpleavr_codegen_drvlib as lib

KEY, HEADER, INIT, NAME = "w25q", "w25q.h", "w25q_init();", "the flash"
TASK = "w25q_task();"
SIZES = (("auto", "Detect with the JEDEC ID"), ("2", "2 MB (W25Q16)"), ("4", "4 MB (W25Q32)"),
         ("8", "8 MB (W25Q64)"), ("16", "16 MB (W25Q128)"), ("32", "32 MB (W25Q256, 4-byte address)"))


def defaults():
    return {"on": False, "bus": "", "cs": "FLASH_CS", "size": "auto", "wp": "", "hold": ""}


def used(cfg):
    return bool(cfg.get(KEY, {}).get("on"))


def check(gen, cfg, f_cpu, ram):
    b = lib.pick(gen, cfg, KEY, ("spi",))
    if b is None:
        return [lib.no_bus(gen, cfg, KEY, "W25Qxx", ("spi",))]
    d = cfg[KEY]
    out = lib.spi_checks(gen, cfg, b[0], "W25Qxx")
    out += lib.label_checks(gen, cfg, "W25Qxx", [(d["cs"], "CS")])
    for key, what in (("wp", "WP"), ("hold", "HOLD / RESET")):
        if d[key]:
            out += lib.label_checks(gen, cfg, "W25Qxx", [(d[key], what)], level="warning")
    return out


def generate(gen, cfg, f_cpu):
    b = lib.pick(gen, cfg, KEY, ("spi",))
    d = cfg[KEY]
    outs = lib.labels(gen, cfg, "gpio_out")
    if b is None or d["cs"] not in outs:
        return {}
    inst = b[0]
    cs = d["cs"]
    fixed = None if d["size"] == "auto" else int(d["size"]) * 1024 * 1024
    hh = [f"/* w25q.h: W25Qxx SPI flash on {inst.upper()}, CS {cs}. Made by the SimpleAVR code "
          "generator. Nothing waits: the work goes on in w25q_task() (main.c calls it) on the", 
          "   time base, timeout and power-up times are looked at with millis(). */",
          "#ifndef W25Q_H", "#define W25Q_H", "", "#include <stdint.h>", "",
          "#define W25Q_PAGE   256UL                /* the most bytes of one program */",
          "#define W25Q_SECTOR 4096UL               /* the smallest erase */",
          "#define W25Q_BLOCK  65536UL", "",
          "#define W25Q_STARTING 0                  /* w25q_state(): powering up */",
          "#define W25Q_READY    1",
          "#define W25Q_NONE     2                  /* no flash answered */", "",
          "/* Call after system_init(): starts the chip (power-up time, wake, ID) and returns. */",
          "void w25q_init(void);",
          "void w25q_task(void);                    /* call in the main loop */",
          "uint8_t w25q_state(void);",
          "uint32_t w25q_capacity(void);            /* bytes (from the ID" +
          (f"; fixed at {fixed} here" if fixed else "") + ") */",
          "uint32_t w25q_id(void);                  /* manufacturer << 16 | type << 8 | capacity code */", "",
          "/* 1: nothing can be started (powering up, asleep, a write / erase going on) */",
          "uint8_t w25q_busy(void);",
          "uint8_t w25q_failed(void);               /* 1: the last write / erase did not finish in time */", "",
          "/* 0 ok; 1 busy; 2 outside the memory */",
          "uint8_t w25q_read(uint32_t addr, void *data, uint32_t len);",
          "/* program erased bytes (0xFF); the pages follow by themselves, data must stay as it",
          "   is until w25q_busy() is 0; 0 started; 1 busy; 2 outside */",
          "uint8_t w25q_write(uint32_t addr, const void *data, uint32_t len);",
          "uint8_t w25q_erase_sector(uint32_t addr);   /* 4 KB, started: 0, 1 busy, 2 outside */",
          "uint8_t w25q_erase_block(uint32_t addr);    /* 64 KB */",
          "uint8_t w25q_erase_chip(void);              /* some seconds to a minute */",
          "uint8_t w25q_sleep(void);                   /* deep power-down (about 1 uA): 0 or 1 busy */",
          "void w25q_wake(void);                       /* busy for 1 ms after it */",
          "uint8_t w25q_unique_id(uint64_t *id);       /* 0 ok, 1 busy */", "", "#endif", ""]

    cc = ["/* w25q.c: W25Qxx SPI flash driver. Made by the SimpleAVR code generator. */",
          '#include "w25q.h"', '#include "system.h"', '#include "gpio.h"', f'#include "{inst}.h"',
          '#include "timebase.h"', ""]
    cc += ["static uint32_t cap, jedec;", "static uint8_t addr4;                 /* 4-byte addresses */",
           "static uint8_t state;                 /* W25Q_STARTING / READY / NONE */",
           "static uint8_t step;                  /* of the start: 0 power-up, 1 wake, 2 done */",
           "static uint8_t asleep, failed, job;   /* job: a write goes on */",
           "static uint32_t at;                   /* millis(): the chip may be used again */",
           "static uint32_t limit;                /* millis(): a write / erase must be finished */",
           "static uint32_t jaddr, jlen;", "static const uint8_t *jp;", "",
           "#define CS_LOW()  " + f"{cs}_low()", "#define CS_HIGH() " + f"{cs}_high()", "",
           f"static uint8_t xfer(uint8_t b) {{ return {inst}_transfer(b); }}", "",
           "static void cmd_addr(uint8_t c, uint32_t a)", "{", "    xfer(c);", "    if (addr4)",
           "        xfer((uint8_t)(a >> 24));", "    xfer((uint8_t)(a >> 16));",
           "    xfer((uint8_t)(a >> 8));", "    xfer((uint8_t)a);", "}", "",
           "static uint8_t status1(void)", "{", "    CS_LOW();", "    xfer(0x05);",
           "    uint8_t s = xfer(0xFF);", "    CS_HIGH();", "    return s;", "}", "",
           "static void command(uint8_t c)", "{", "    CS_LOW();", "    xfer(c);", "    CS_HIGH();", "}", "",
           "/* the chip can take a command */",
           "static uint8_t usable(void)", "{",
           "    return state == W25Q_READY && !asleep && time_reached(at);", "}", "",
           "/* the chip is working on a write or an erase: 1 */",
           "static uint8_t working(void)", "{", "    if (!(status1() & 1))", "        return 0;",
           "    if (time_reached(limit)) {          /* stuck: give up */", "        failed = 1;",
           "        job = 0;", "        return 0;", "    }", "    return 1;", "}", "",
           "uint8_t w25q_busy(void)", "{", "    if (state == W25Q_STARTING || asleep || !time_reached(at))",
           "        return 1;", "    return state == W25Q_READY && (job || working());", "}", "",
           "uint8_t w25q_failed(void) { return failed; }", "",
           "uint8_t w25q_state(void) { return state; }", "",
           "void w25q_wake(void)", "{", "    command(0xAB);", "    asleep = 0;",
           "    at = millis() + 1;                  /* tRES1: 3 us (30 us on some chips) */", "}", "",
           "uint8_t w25q_sleep(void)", "{", "    if (w25q_busy())", "        return 1;",
           "    command(0xB9);", "    asleep = 1;", "    return 0;", "}", "",
           "uint32_t w25q_id(void) { return jedec; }", "",
           "static uint64_t read_unique(void)", "{", "    CS_LOW();", "    xfer(0x4B);",
           "    for (uint8_t i = 0; i < 4; i++)", "        xfer(0xFF);", "    uint64_t id = 0;",
           "    for (uint8_t i = 0; i < 8; i++)", "        id = (id << 8) | xfer(0xFF);", "    CS_HIGH();",
           "    return id;", "}", "",
           "uint8_t w25q_unique_id(uint64_t *id)", "{", "    if (w25q_busy())", "        return 1;",
           "    *id = read_unique();", "    return 0;", "}", "",
           "uint32_t w25q_capacity(void) { return cap; }", "",
           "void w25q_init(void)", "{", f"    {cs}_high();"]
    for key in ("wp", "hold"):
        if d[key] and d[key] in outs:
            cc.append(f"    {d[key]}_high();                   /* not write protected / not on hold */")
    cc += ["    state = W25Q_STARTING;", "    step = 0;", "    asleep = 0;", "    job = 0;", "    failed = 0;",
           "    at = millis() + 10;                 /* power-up: tVSL 10 ms at the first start */", "}", "",
           "/* the end of the start: the ID and the size */",
           "static void identify(void)", "{",
           "    CS_LOW();", "    xfer(0x9F);", "    uint32_t id = xfer(0xFF);",
           "    id = (id << 8) | xfer(0xFF);", "    id = (id << 8) | xfer(0xFF);", "    CS_HIGH();",
           "    jedec = id;",
           "    if (id == 0 || id == 0xFFFFFF || (id >> 16) == 0 || (id >> 16) == 0xFF) {",
           "        state = W25Q_NONE;              /* nothing answers */", "        return;", "    }"]
    if fixed:
        cc += [f"    cap = {fixed}UL;"]
    else:
        cc += ["    uint8_t code = (uint8_t)id;          /* 2^code bytes (0x15: 2 MB ... 0x19: 32 MB) */",
               "    cap = code >= 0x10 && code <= 0x1F ? 1UL << code : 0;", "    if (cap == 0) {",
               "        state = W25Q_NONE;", "        return;", "    }"]
    cc += ["    addr4 = cap > 16UL * 1024 * 1024;", "    if (addr4)                          /* 4-byte address mode */",
           "        command(0xB7);", "    state = W25Q_READY;", "}", "",
           "static void write_enable(void) { command(0x06); }", "",
           "static uint8_t program(uint32_t addr, const uint8_t *p, uint16_t n)", "{",
           "    write_enable();", "    CS_LOW();", "    cmd_addr(0x02, addr);", "    while (n--)",
           "        xfer(*p++);", "    CS_HIGH();", "    limit = millis() + 50;              /* a page: 3 ms at most */",
           "    return 0;", "}", "",
           "void w25q_task(void)", "{",
           "    if (state == W25Q_STARTING) {", "        if (!time_reached(at))", "            return;",
           "        if (step == 0) {", "            command(0xAB);                  /* wake up */",
           "            at = millis() + 1;", "            step = 1;", "        } else {", "            identify();",
           "        }", "        return;", "    }",
           "    if (!job || !usable() || working())", "        return;",
           "    if (jlen == 0) {", "        job = 0;", "        return;", "    }",
           "    uint16_t n = (uint16_t)(W25Q_PAGE - (jaddr & (W25Q_PAGE - 1)));   /* to the page end */",
           "    if (n > jlen)", "        n = (uint16_t)jlen;", "    program(jaddr, jp, n);",
           "    jaddr += n;", "    jp += n;", "    jlen -= n;", "}", "",
           "uint8_t w25q_read(uint32_t addr, void *data, uint32_t len)", "{",
           "    uint8_t *p = (uint8_t *)data;", "    if (w25q_busy())", "        return 1;",
           "    if (addr + len > cap)", "        return 2;", "    CS_LOW();", "    cmd_addr(0x03, addr);",
           "    while (len--)", "        *p++ = xfer(0xFF);", "    CS_HIGH();", "    return 0;", "}", "",
           "uint8_t w25q_write(uint32_t addr, const void *data, uint32_t len)", "{",
           "    if (w25q_busy())", "        return 1;", "    if (addr + len > cap)", "        return 2;",
           "    failed = 0;", "    jaddr = addr;", "    jp = (const uint8_t *)data;", "    jlen = len;",
           "    job = len != 0;", "    return 0;", "}", "",
           "static uint8_t erase(uint8_t c, uint32_t addr, uint32_t ms)", "{", "    if (w25q_busy())",
           "        return 1;", "    if (addr >= cap)", "        return 2;", "    failed = 0;",
           "    write_enable();", "    CS_LOW();", "    cmd_addr(c, addr);", "    CS_HIGH();",
           "    limit = millis() + ms;", "    return 0;", "}", "",
           "uint8_t w25q_erase_sector(uint32_t addr) { return erase(0x20, addr, 500); }",
           "uint8_t w25q_erase_block(uint32_t addr) { return erase(0xD8, addr, 3000); }", "",
           "uint8_t w25q_erase_chip(void)", "{", "    if (w25q_busy())", "        return 1;",
           "    failed = 0;", "    write_enable();", "    command(0xC7);",
           "    limit = millis() + 400000UL;        /* up to 400 s (W25Q256) */", "    return 0;", "}", ""]
    return {"w25q.h": "\n".join(hh), "w25q.c": "\n".join(lib.tidy(cc))}
