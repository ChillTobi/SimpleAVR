"""Shared parts of the device drivers of the code generators (SSD1306, nRF24L01, DS18B20,
DS3231 / DS1307, W25Qxx, HD44780): the bus masters of the settings, labelled pins, the
C calls of the I2C / SPI functions of each generator, delays and direct pin access."""


def kind(gen):
    """'classic', 'mega', 'dx' or 'samd': which generator module gen is."""
    n = gen.__name__.rsplit(".", 1)[-1]
    return {"simpleavr_codegen": "classic", "simpleavr_codegen_mega": "mega",
            "simpleavr_codegen_dx": "dx", "simpleavr_codegen_samd": "samd"}[n]


def buses(gen, cfg):
    """The bus masters of the settings: [(instance, 'i2c' / 'spi', text)]."""
    k = kind(gen)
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


def pick(gen, cfg, key, kinds=("i2c", "spi")):
    """(instance, kind) the driver cfg[key] uses: its 'bus', or with '' the first master of
    one of the kinds; None when there is none."""
    bs = [b for b in buses(gen, cfg) if b[1] in kinds]
    want = cfg[key].get("bus", "")
    for i, kd, _ in bs:
        if i == want:
            return i, kd
    if not want and bs:
        return bs[0][:2]
    return None


def bus_options(gen, cfg, key, kinds, first):
    """[(value, text)] for the bus combo of a driver page."""
    bs = [b for b in buses(gen, cfg) if b[1] in kinds]
    want = cfg[key].get("bus", "")
    out = [("", first)] + [(i, t) for i, _, t in bs]
    if want and want not in [i for i, _, _ in bs]:
        out.append((want, want.upper() + " (not in use)"))
    return out


def labels(gen, cfg, func="gpio_out"):
    """{label: pin} of the pins with the function (GPIO output / input)."""
    pins = gen.target_pins(cfg["target"])
    return {pc["label"]: p for p, pc in cfg["pins"].items()
            if p in pins and pc["func"] == func and pc.get("label")}


def bus_text(gen, kinds):
    k = kind(gen)
    i2c = {"classic": "the I2C (SDA, SCL)", "mega": "the TWI (SDA, SCL)",
           "dx": "a TWI (SDA, SCL) as host", "samd": "the I2C (SDA, SCL)"}[k]
    spi = {"dx": "an SPI (SCK, MOSI, MISO) as host"}.get(k, "the SPI (SCK, MOSI, MISO)")
    return " or ".join(t for kd, t in (("i2c", i2c), ("spi", spi)) if kd in kinds)


def no_bus(gen, cfg, key, name, kinds):
    """The error when the driver has no bus."""
    want = cfg[key].get("bus", "")
    if want:
        return ("error", f"{name}: {want.upper()} is not in use as master; choose another bus "
                f"on the {name} page or set its pins.")
    return ("error", f"{name}: needs {bus_text(gen, kinds)} as master; give the bus its "
            "pins first.")


def spi_checks(gen, cfg, inst, name, modes=(0, 3), miso=True):
    out = []
    sp = cfg.get(inst, {})
    if sp.get("mode", 0) not in modes:
        out.append(("error", f"{name}: {inst.upper()} mode {sp.get('mode')}; it takes SPI mode "
                    f"{' or '.join(str(m) for m in modes)}."))
    if sp.get("order", "msb") != "msb":
        out.append(("error", f"{name}: {inst.upper()} sends LSB first; it takes MSB first."))
    if miso:
        fid = {"mega": "miso", "samd": "spi_miso"}.get(kind(gen), f"{inst}_miso")
        tg = cfg["target"]
        have = {pc["func"] for p, pc in cfg["pins"].items() if p in gen.target_pins(tg)}
        exists = any(fid in gen.pin_functions(tg, p) for p in gen.target_pins(tg))
        if exists and fid not in have:
            out.append(("error", f"{name}: {inst.upper()} has no MISO pin; the driver reads "
                        "from the chip."))
    return out


def label_checks(gen, cfg, name, want, func="gpio_out", level="error"):
    """want: [(label, what)]; errors (or warnings) for labels without a pin."""
    have = labels(gen, cfg, func)
    kindtext = "GPIO output" if func == "gpio_out" else "GPIO input"
    return [(level, f"{name}: no {kindtext} with the label '{lab}' for {what}.")
            for lab, what in want if lab not in have]


# ── C code ───────────────────────────────────────────────────────────────────
def i2c_c(gen, inst):
    """C lines: static i2c_wr(addr, data, len) and i2c_rd(addr, reg, data, len), 0 when
    they worked, on the I2C functions of the generator."""
    if kind(gen) == "classic":
        return ["static inline uint8_t i2c_wr(uint8_t a, const uint8_t *d, uint8_t n)",
                f"{{ return {inst}_write_to(a, d, n) != 0; }}",
                "static inline uint8_t i2c_rd(uint8_t a, uint8_t reg, uint8_t *d, uint8_t n)",
                f"{{ return {inst}_read_reg(a, reg, d, n) != 0; }}"]
    return ["static inline uint8_t i2c_wr(uint8_t a, const uint8_t *d, uint8_t n)",
            f"{{ return {inst}_write(a, d, n, 1) != 0; }}",
            "static inline uint8_t i2c_rd(uint8_t a, uint8_t reg, uint8_t *d, uint8_t n)",
            f"{{ return {inst}_write_read(a, &reg, 1, d, n) != 0; }}"]


def delay_c(gen, f_cpu):
    """C lines: static wait_us(uint16_t) (1..20000) and wait_ms(uint16_t). AVR: delay
    loops from F_CPU; SAMD21: the SysTick counter (started here when system_init() has
    not), so the times hold at any clock."""
    if kind(gen) != "samd":
        return ["#include <util/delay.h>", "#include <util/delay_basic.h>",
                "static inline void wait_us(uint16_t us)      /* 4 cycles a loop */", "{",
                "    uint32_t n = ((uint32_t)us * (F_CPU / 100000UL) + 39) / 40;",
                "    while (n > 65535) {", "        _delay_loop_2(65535);", "        n -= 65535;",
                "    }", "    if (n)", "        _delay_loop_2((uint16_t)n);", "}",
                "static inline void wait_ms(uint16_t ms) { while (ms--) wait_us(1000); }"]
    mhz = max(1, f_cpu // 1_000_000)
    return ['#include "sam.h"', f"#define CYCLES_US {mhz}UL                   /* the core clock in MHz */",
            "static inline void wait_us(uint16_t us)      /* counts the SysTick down */", "{",
            "    if (!(SysTick->CTRL & SysTick_CTRL_ENABLE_Msk)) {   /* not started yet */",
            "        SysTick->LOAD = 0xFFFFFFUL;", "        SysTick->VAL = 0;",
            "        SysTick->CTRL = SysTick_CTRL_CLKSOURCE_Msk | SysTick_CTRL_ENABLE_Msk;", "    }",
            "    uint32_t top = SysTick->LOAD + 1, last = SysTick->VAL, n = us * CYCLES_US, t = 0;",
            "    while (t < n) {", "        uint32_t now = SysTick->VAL;",
            "        t += now <= last ? last - now : last + top - now;", "        last = now;",
            "    }", "}", "static inline void wait_ms(uint16_t ms) { while (ms--) wait_us(1000); }"]


def irq_c(gen):
    """(save, restore): C statements that block and restore the interrupts."""
    if kind(gen) == "samd":
        return ("uint32_t pm = __get_PRIMASK(); __disable_irq();", "__set_PRIMASK(pm);")
    return ("uint8_t sreg = SREG; cli();", "SREG = sreg;")


def pin_c(gen, cfg, pin, name):
    """C lines: static inline name_low() (drive low), name_release() (input, the pull-up
    pulls high) and name_read() for an open-drain line on the pin."""
    k = kind(gen)
    pull = cfg["pins"][pin].get("pull") in (True, "up")
    if k in ("classic", "mega"):
        port, bit = pin[1], int(pin[2:])
        rel = f"DDR{port} &= (uint8_t)~_BV({bit});" + (f" PORT{port} |= _BV({bit});" if pull else "")
        return [f"static inline void {name}_low(void) {{ PORT{port} &= (uint8_t)~_BV({bit}); "
                f"DDR{port} |= _BV({bit}); }}",
                f"static inline void {name}_release(void) {{ {rel} }}",
                f"static inline uint8_t {name}_read(void) {{ return (PIN{port} >> {bit}) & 1; }}"]
    if k == "dx":
        port, bit = pin[1], int(pin[2:])
        return [f"static inline void {name}_low(void) {{ VPORT{port}.OUT &= (uint8_t)~PIN{bit}_bm; "
                f"VPORT{port}.DIR |= PIN{bit}_bm; }}",
                f"static inline void {name}_release(void) {{ VPORT{port}.DIR &= (uint8_t)~PIN{bit}_bm; }}",
                f"static inline uint8_t {name}_read(void) {{ return (VPORT{port}.IN >> {bit}) & 1; }}"]
    g, bit = ord(pin[1]) - ord("A"), int(pin[2:])
    if gen.header_style(cfg) == "dfp3":
        r = lambda x: f"PORT_REGS->GROUP[{g}].PORT_{x}"            # noqa: E731
    else:
        r = lambda x: f"PORT->Group[{g}].{x}.reg"                  # noqa: E731
    m = f"(1UL << {bit})"
    rel = f"{r('DIRCLR')} = {m};" + (f" {r('OUTSET')} = {m};" if pull else "")
    return [f"static inline void {name}_low(void) {{ {r('OUTCLR')} = {m}; {r('DIRSET')} = {m}; }}",
            f"static inline void {name}_release(void) {{ {rel} }}",
            f"static inline uint8_t {name}_read(void) {{ return ({r('IN')} >> {bit}) & 1; }}"]


def tidy(lines):
    """Drop the empty lines that optional calls leave inside function bodies."""
    out, depth = [], 0
    for ln in lines:
        if ln == "" and depth > 0:
            continue
        out.append(ln)
        depth += ln.count("{") - ln.count("}")
    return out
