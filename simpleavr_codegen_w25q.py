"""W25Qxx SPI NOR flash driver (W25Q16 .. W25Q256 and compatible, e.g. 25LQ, GD25Q) on the SPI
master of the settings. CS is a GPIO output with a label. Made: w25q.c / w25q.h."""
import simpleavr_codegen_drvlib as lib

KEY, HEADER, INIT, NAME = "w25q", "w25q.h", "w25q_init();", "the flash"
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
          "generator. */", "#ifndef W25Q_H", "#define W25Q_H", "", "#include <stdint.h>", "",
          "#define W25Q_PAGE   256UL                /* the most bytes of one write */",
          "#define W25Q_SECTOR 4096UL               /* the smallest erase */",
          "#define W25Q_BLOCK  65536UL", "",
          "/* Call after system_init(): wakes the chip and reads its ID; 0 ok, 1 no flash. */",
          "uint8_t w25q_init(void);",
          "uint32_t w25q_capacity(void);            /* bytes (from the ID" +
          (f"; fixed at {fixed} here" if fixed else "") + ") */",
          "uint32_t w25q_id(void);                  /* manufacturer << 16 | type << 8 | capacity code */",
          "void w25q_read(uint32_t addr, void *data, uint32_t len);",
          "/* write to erased bytes (0xFF); crosses pages by itself; 0 ok, 1 time-out */",
          "uint8_t w25q_write(uint32_t addr, const void *data, uint32_t len);",
          "uint8_t w25q_erase_sector(uint32_t addr);   /* 4 KB */",
          "uint8_t w25q_erase_block(uint32_t addr);    /* 64 KB */",
          "uint8_t w25q_erase_chip(void);              /* some seconds to a minute */",
          "uint8_t w25q_busy(void);",
          "uint8_t w25q_wait(uint32_t ms);             /* until ready: 0, 1 after ms */",
          "void w25q_sleep(void);                      /* deep power-down (about 1 uA) */",
          "void w25q_wake(void);",
          "uint64_t w25q_unique_id(void);", "", "#endif", ""]

    cc = ["/* w25q.c: W25Qxx SPI flash driver. Made by the SimpleAVR code generator. */",
          '#include "w25q.h"', '#include "system.h"', '#include "gpio.h"', f'#include "{inst}.h"']
    cc += lib.delay_c(gen, f_cpu) + [""]
    cc += ["static uint32_t cap;", "static uint8_t addr4;                 /* 4-byte addresses */", "",
           "#define CS_LOW()  " + f"{cs}_low()", "#define CS_HIGH() " + f"{cs}_high()", "",
           f"static uint8_t xfer(uint8_t b) {{ return {inst}_transfer(b); }}", "",
           "static void cmd_addr(uint8_t c, uint32_t a)", "{", "    xfer(c);", "    if (addr4)",
           "        xfer((uint8_t)(a >> 24));", "    xfer((uint8_t)(a >> 16));",
           "    xfer((uint8_t)(a >> 8));", "    xfer((uint8_t)a);", "}", "",
           "static uint8_t status1(void)", "{", "    CS_LOW();", "    xfer(0x05);",
           "    uint8_t s = xfer(0xFF);", "    CS_HIGH();", "    return s;", "}", "",
           "uint8_t w25q_busy(void) { return status1() & 1; }", "",
           "uint8_t w25q_wait(uint32_t ms)", "{", "    while (w25q_busy()) {", "        if (ms-- == 0)",
           "            return 1;", "        wait_us(1000);", "    }", "    return 0;", "}", "",
           "static void write_enable(void)", "{", "    CS_LOW();", "    xfer(0x06);", "    CS_HIGH();", "}", "",
           "void w25q_wake(void)", "{", "    CS_LOW();", "    xfer(0xAB);", "    CS_HIGH();",
           "    wait_us(50);                        /* tRES1: 3 us (30 us on some chips) */", "}", "",
           "void w25q_sleep(void)", "{", "    CS_LOW();", "    xfer(0xB9);", "    CS_HIGH();",
           "    wait_us(5);", "}", "",
           "uint32_t w25q_id(void)", "{", "    CS_LOW();", "    xfer(0x9F);", "    uint32_t id = xfer(0xFF);",
           "    id = (id << 8) | xfer(0xFF);", "    id = (id << 8) | xfer(0xFF);", "    CS_HIGH();",
           "    return id;", "}", "",
           "uint64_t w25q_unique_id(void)", "{", "    CS_LOW();", "    xfer(0x4B);",
           "    for (uint8_t i = 0; i < 4; i++)", "        xfer(0xFF);", "    uint64_t id = 0;",
           "    for (uint8_t i = 0; i < 8; i++)", "        id = (id << 8) | xfer(0xFF);", "    CS_HIGH();",
           "    return id;", "}", "", "uint32_t w25q_capacity(void) { return cap; }", "",
           "uint8_t w25q_init(void)", "{", f"    {cs}_high();"]
    for key in ("wp", "hold"):
        if d[key] and d[key] in outs:
            cc.append(f"    {d[key]}_high();                   /* not write protected / not on hold */")
    cc += ["    wait_us(5000);                      /* power-up: tVSL 10 ms at the first start */",
           "    w25q_wake();", "    uint32_t id = w25q_id();",
           "    if (id == 0 || id == 0xFFFFFF || (id >> 16) == 0 || (id >> 16) == 0xFF)",
           "        return 1;                       /* nothing answers */"]
    if fixed:
        cc += [f"    cap = {fixed}UL;"]
    else:
        cc += ["    uint8_t code = (uint8_t)id;          /* 2^code bytes (0x15: 2 MB ... 0x19: 32 MB) */",
               "    cap = code >= 0x10 && code <= 0x1F ? 1UL << code : 0;", "    if (cap == 0)",
               "        return 1;"]
    cc += ["    addr4 = cap > 16UL * 1024 * 1024;", "    if (addr4) {               /* enter 4-byte address mode */",
           "        CS_LOW();", "        xfer(0xB7);", "        CS_HIGH();", "    }",
           "    return 0;", "}", "",
           "void w25q_read(uint32_t addr, void *data, uint32_t len)", "{",
           "    uint8_t *p = (uint8_t *)data;", "    CS_LOW();", "    cmd_addr(0x03, addr);",
           "    while (len--)", "        *p++ = xfer(0xFF);", "    CS_HIGH();", "}", "",
           "static uint8_t program(uint32_t addr, const uint8_t *p, uint16_t n)", "{",
           "    write_enable();", "    CS_LOW();", "    cmd_addr(0x02, addr);", "    while (n--)",
           "        xfer(*p++);", "    CS_HIGH();", "    return w25q_wait(50);                /* a page: 3 ms at most */", "}", "",
           "uint8_t w25q_write(uint32_t addr, const void *data, uint32_t len)", "{",
           "    const uint8_t *p = (const uint8_t *)data;", "    while (len) {",
           "        uint16_t n = (uint16_t)(W25Q_PAGE - (addr & (W25Q_PAGE - 1)));   /* to the page end */",
           "        if (n > len)", "            n = (uint16_t)len;", "        if (program(addr, p, n))",
           "            return 1;", "        addr += n;", "        p += n;", "        len -= n;", "    }",
           "    return 0;", "}", "",
           "static uint8_t erase(uint8_t c, uint32_t addr, uint32_t ms)", "{", "    write_enable();",
           "    CS_LOW();", "    cmd_addr(c, addr);", "    CS_HIGH();", "    return w25q_wait(ms);", "}", "",
           "uint8_t w25q_erase_sector(uint32_t addr) { return erase(0x20, addr, 500); }",
           "uint8_t w25q_erase_block(uint32_t addr) { return erase(0xD8, addr, 3000); }", "",
           "uint8_t w25q_erase_chip(void)", "{", "    write_enable();", "    CS_LOW();", "    xfer(0xC7);",
           "    CS_HIGH();", "    return w25q_wait(400000UL);          /* up to 400 s (W25Q256) */", "}", ""]
    return {"w25q.h": "\n".join(hh), "w25q.c": "\n".join(lib.tidy(cc))}
