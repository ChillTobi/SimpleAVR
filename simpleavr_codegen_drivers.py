"""The device drivers of the code generators, in the order main.c starts them.

Each driver module has KEY (its settings, cfg[KEY]), HEADER, INIT (the call in main.c),
defaults(), used(cfg), check(gen, cfg, f_cpu, ram) and generate(gen, cfg, f_cpu).
The generators call the functions here."""
import simpleavr_codegen_timebase as timebase
import simpleavr_codegen_ssd1306 as ssd1306
import simpleavr_codegen_hd44780 as hd44780
import simpleavr_codegen_nrf24 as nrf24
import simpleavr_codegen_ds18b20 as ds18b20
import simpleavr_codegen_rtc as rtc
import simpleavr_codegen_w25q as w25q
import simpleavr_codegen_examples as examples

DRIVERS = (timebase, ssd1306, hd44780, nrf24, ds18b20, rtc, w25q, examples)
KEYS = tuple(d.KEY for d in DRIVERS)
# the drivers that count time with it (the real-time clock does not: it reads its chip)
timebase.USERS = tuple(d.KEY for d in DRIVERS if d not in (timebase, rtc))


def add_defaults(cfg):
    for d in DRIVERS:
        cfg[d.KEY] = d.defaults()


def used(cfg, key):
    return next(d for d in DRIVERS if d.KEY == key).used(cfg)


def check(gen, cfg, f_cpu, ram):
    out = []
    for d in DRIVERS:
        if d.used(cfg):
            out += d.check(gen, cfg, f_cpu, ram)
    return out


def generate(gen, cfg, f_cpu):
    files = {}
    for d in DRIVERS:
        if d.used(cfg):
            files.update(d.generate(gen, cfg, f_cpu))
    return files


def add_to_main(text, files):
    """main.c with the headers and the init calls of the drivers that were made."""
    made = [d for d in DRIVERS if d.HEADER in files]
    if not made:
        return text
    lines = text.split("\n")
    last = max((i for i, ln in enumerate(lines) if ln.startswith('#include "')), default=-1)
    for d in reversed(made):
        if f'#include "{d.HEADER}"' not in lines:
            lines.insert(last + 1, f'#include "{d.HEADER}"')
    i = lines.index("    system_init();") + 1
    for d in made:
        call = d.INIT.split("(")[0] + "("
        if not any(ln.strip().startswith(call) for ln in lines):
            lines.insert(i, f"    {d.INIT:<34}/* {d.NAME} ({d.HEADER}) */")
        i += 1
    # the tasks of the drivers: they go on in the main loop, in the time of the time base
    tasks = [d for d in made if getattr(d, "TASK", "")]
    loop = next((j for j, ln in enumerate(lines) if ln.strip() in ("while (1) {", "for (;;) {")),
                None)
    if loop is not None:
        j = loop + 1
        for d in tasks:
            call = d.TASK.split("(")[0] + "("
            if not any(ln.strip().startswith(call) for ln in lines):
                lines.insert(j, f"        {d.TASK:<30}/* {d.NAME} */")
            j += 1
    return "\n".join(lines)
