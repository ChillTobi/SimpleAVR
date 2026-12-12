"""The time base of the device drivers: millis() counts milliseconds. Made: timebase.c /
timebase.h, when a driver is made.

AVR: a free timer in CTC mode (a 16 bit timer or TCB counts exactly 1 ms; Timer0 of the
small chips counts the nearest tick below 1 ms and adds the rest up). ATSAMD21: the
SysTick of system_init() (system_millis()).

The drivers do not wait with delay loops: they note a time and look at millis() in their
xxx_task() function, which main.c calls in its loop."""
import simpleavr_codegen_drvlib as lib

KEY, HEADER, INIT, NAME = "timebase", "timebase.h", "timebase_init();", "the time base"
USERS = ()           # the keys of the drivers that need it (set by simpleavr_codegen_drivers)
PRESCALE8 = ((1, 1), (8, 2), (64, 3), (256, 4), (1024, 5))      # Timer0: (divider, CS02:0)


def defaults():
    return {"timer": "auto"}


def used(cfg):
    return any(cfg.get(k, {}).get("on") for k in USERS)


def candidates(gen, cfg):
    """[{id, bits, n, free, text}] of the timers that can count 1 ms, the best first
    (16 bit before 8 bit, the high numbers first so that Timer1 stays free)."""
    k = lib.kind(gen)
    out = []
    if k == "classic":
        for n in gen.timers(cfg):
            kd = gen.tkind(cfg, n)
            bits = 16 if kd == "t16" else 8 if n == 0 else 0
            if bits:
                out.append((f"timer{n}", bits, n, not gen.used(cfg, f"timer{n}")))
    elif k == "mega":
        dev = gen._dev(cfg)
        for n in gen.timer_numbers(cfg):
            if f"OCR{n}A" in dev["regs"] and f"TIMER{n}_COMPA" in dev["irqs"]:
                bits = 16 if f"ICR{n}" in dev["regs"] else 8 if n == 0 else 0
                if bits:
                    out.append((f"timer{n}", bits, n, not gen.used(cfg, f"timer{n}")))
    elif k == "dx":
        for n in range(5):
            if gen.has(cfg, f"tcb{n}"):
                out.append((f"tcb{n}", 16, n, not gen.used(cfg, f"tcb{n}")))
    out.sort(key=lambda c: (-c[1], -c[2]))
    return [{"id": i, "bits": b, "n": n, "free": f,
             "text": (f"Timer{n}" if i.startswith("timer") else f"TCB{n}") + f" ({b} bit)"}
            for i, b, n, f in out]


def choose(gen, cfg):
    """The timer the time base uses: the chosen one, with 'auto' the best free one; None
    when there is none (or the chosen one is not free)."""
    want = cfg[KEY]["timer"]
    cs = candidates(gen, cfg)
    if want != "auto":
        return next((c for c in cs if c["id"] == want and c["free"]), None)
    return next((c for c in cs if c["free"]), None)


def tick8(cpm):
    """(divider, CS bits, count) of Timer0: the longest tick not above cpm cycles."""
    best = None
    for p, cs in PRESCALE8:
        n = min(256, cpm // p)
        if n >= 1 and (best is None or (p * n, -p) > (best[0], -best[1])):
            best = (p * n, p, cs, n)
    return best and (best[1], best[2], best[3])


def check(gen, cfg, f_cpu, ram):
    k = lib.kind(gen)
    if k == "samd":
        if not cfg["system"]["systick"]:
            return [("error", "Time base: the drivers count time with the 1 ms SysTick; "
                     "turn it on (System page).")]
        return []
    out = []
    c = choose(gen, cfg)
    if c is None:
        want = cfg[KEY]["timer"]
        cs = candidates(gen, cfg)
        names = ", ".join(x["text"] for x in cs) or "none"
        if want != "auto" and any(x["id"] == want for x in cs):
            out.append(("error", f"Time base: {want.upper()} is used by its own settings; "
                        "choose another timer or turn that one off."))
        else:
            out.append(("error", "Time base: no free timer for the 1 ms tick (timers that can: "
                        f"{names}). Turn one of them off, or leave a timer unused."))
        return out
    cpm = round(f_cpu / 1000)
    if c["bits"] == 8 and tick8(cpm) is None:
        out.append(("error", f"Time base: Timer0 cannot make a 1 ms tick at {f_cpu} Hz."))
    return out


def _timsk(n):
    """C lines: TB_TIMSK, the interrupt mask register of the timer (chips differ)."""
    lines = [f"#if defined(TIMSK{n})", f"#define TB_TIMSK TIMSK{n}"]
    if n >= 3:
        lines += ["#elif defined(ETIMSK)", "#define TB_TIMSK ETIMSK"]
    return lines + ["#else", "#define TB_TIMSK TIMSK", "#endif"]


def _tifr(n):
    """C lines: TB_TIFR, the interrupt flag register of the timer (chips differ)."""
    lines = [f"#if defined(TIFR{n})", f"#define TB_TIFR TIFR{n}"]
    if n >= 3:
        lines += ["#elif defined(ETIFR)", "#define TB_TIFR ETIFR"]
    return lines + ["#else", "#define TB_TIFR TIFR", "#endif"]


def generate(gen, cfg, f_cpu):
    k = lib.kind(gen)
    hdr = ["/* timebase.h: millis() counts milliseconds from timebase_init() on."
           + (" The 1 ms SysTick of system_init(). */" if k == "samd" else
              " A timer counts it in the interrupt. */"),
           "#ifndef TIMEBASE_H", "#define TIMEBASE_H", "", "#include <stdint.h>", "",
           "void timebase_init(void);       /* starts the count and enables the interrupts */",
           "uint32_t millis(void);          /* milliseconds, wraps after 49.7 days */",
           "uint32_t micros(void);          /* microseconds: the timer's count in the millisecond",
           "                                   added; wraps after 71 minutes */", "",
           "/* the drivers' deadlines: set with millis() + ms, ask with time_reached() */",
           "static inline uint8_t time_reached(uint32_t deadline)",
           "{", "    return (int32_t)(millis() - deadline) >= 0;", "}", "",
           "static inline uint32_t time_since(uint32_t t0)", "{",
           "    return millis() - t0;", "}", "",
           "/* the same in microseconds, for the short times (a few ten us) of a driver */",
           "static inline uint8_t time_reached_us(uint32_t deadline)", "{",
           "    return (int32_t)(micros() - deadline) >= 0;", "}", "", "#endif", ""]
    if k == "samd":
        cc = ["/* timebase.c: millis() is the SysTick count of system_init() */",
              '#include "sam.h"', '#include "timebase.h"', '#include "system.h"', "",
              "void timebase_init(void)", "{", "    __enable_irq();", "}", "",
              "uint32_t millis(void)", "{", "    return system_millis();", "}", "",
              "/* the SysTick counts down from LOAD to 0 in a millisecond */",
              "uint32_t micros(void)", "{", "    uint32_t m, m2, v, top;", "    do {",
              "        m = system_millis();", "        v = SysTick->VAL;", "        top = SysTick->LOAD + 1;",
              "        m2 = system_millis();", "    } while (m != m2);",
              "    return m * 1000UL + (top - 1 - v) * 1000UL / top;", "}", ""]
        return {"timebase.h": "\n".join(hdr), "timebase.c": "\n".join(cc)}
    c = choose(gen, cfg)
    if c is None:
        cc = ["/* timebase.c: no free timer, see the messages */", '#include "timebase.h"', "",
              "void timebase_init(void) {}", "uint32_t millis(void) { return 0; }", ""]
        return {"timebase.h": "\n".join(hdr), "timebase.c": "\n".join(cc)}
    cpm = round(f_cpu / 1000)
    n = c["n"]
    cc = [f"/* timebase.c: millis() from {c['text'].split(' (')[0]} (compare interrupt, "
          f"{f_cpu / 1e6:g} MHz) */", "#include <avr/io.h>", "#include <avr/interrupt.h>",
          '#include "timebase.h"', ""]
    exact = c["bits"] == 16 and cpm == f_cpu / 1000
    if k == "dx":
        T = f"TCB{n}"
        cnt_read, pend, top, per = f"{T}.CNT", f"({T}.INTFLAGS & TCB_CAPT_bm)", cpm, 1
        init = [f"    {T}.CCMP = {cpm - 1};                    /* {cpm} counts of CLK_PER = 1 ms */",
                f"    {T}.CTRLB = TCB_CNTMODE_INT_gc;", f"    {T}.INTCTRL = TCB_CAPT_bm;",
                f"    {T}.CTRLA = TCB_CLKSEL_DIV1_gc | TCB_ENABLE_bm;"]
        isr_head = [f"ISR({T}_INT_vect)", "{", f"    {T}.INTFLAGS = TCB_CAPT_bm;"]
        tick = cpm
    elif c["bits"] == 16:
        cc += _timsk(n) + [""]
        cnt_read, pend, top, per = f"TCNT{n}", f"(TB_TIFR & (1 << OCF{n}A))", cpm, 1
        cc += _tifr(n) + [""]
        init = [f"    TCCR{n}A = 0;",
                f"    TCCR{n}B = (1 << WGM{n}2) | (1 << CS{n}0);   /* CTC, clock / 1 */",
                f"    OCR{n}A = {cpm - 1};                         /* {cpm} cycles = 1 ms */",
                f"    TCNT{n} = 0;", f"    TB_TIMSK |= (1 << OCIE{n}A);"]
        isr_head = [f"ISR(TIMER{n}_COMPA_vect)", "{"]
        tick = cpm
    else:
        p, cs, cnt = tick8(cpm)
        cc += _timsk(0) + [""]
        cnt_read, pend, top, per = "TCNT0", "(TB_TIFR & (1 << OCF0A))", cnt, p
        cc += _tifr(0) + [""]
        init = ["    TCCR0A = (1 << WGM01);                       /* CTC */",
                f"    TCCR0B = {cs};                                 /* clock / {p} */",
                f"    OCR0A = {cnt - 1};                             /* {cnt} counts: {p * cnt} cycles */",
                "    TCNT0 = 0;", "    TB_TIMSK |= (1 << OCIE0A);"]
        isr_head = ["ISR(TIMER0_COMPA_vect)", "{"]
        tick = p * cnt
        exact = tick == cpm
    cc += ["static volatile uint32_t tb_ms;"]
    if exact:
        isr = isr_head + ["    tb_ms++;", "}"]
    else:
        cc += ["static uint32_t tb_acc;                /* cycles not yet counted as a millisecond */",
               f"#define TB_CPM  {cpm}UL                 /* cycles in a millisecond */",
               f"#define TB_TICK {tick}UL                 /* cycles between two interrupts */"]
        isr = isr_head + ["    tb_acc += TB_TICK;", "    if (tb_acc >= TB_CPM) {",
                          "        tb_acc -= TB_CPM;", "        tb_ms++;", "    }", "}"]
    cc += ["", "void timebase_init(void)", "{"] + init + ["    sei();", "}", ""] + isr + [
        "", "uint32_t millis(void)", "{", "    uint8_t sreg = SREG;", "    uint32_t t;", "",
        "    cli();", "    t = tb_ms;", "    SREG = sreg;", "    return t;", "}", ""]
    # micros(): the milliseconds plus the count since the last interrupt (the interrupt
    # may be waiting: its tick is added then)
    reg = "uint16_t" if c["bits"] == 16 else "uint8_t"
    cc += ["uint32_t micros(void)", "{", "    uint8_t sreg = SREG;", "    uint32_t m;",
           f"    {reg} t;"] + (["    uint32_t c;"] if not exact else []) + ["", "    cli();",
           "    m = tb_ms;"] + (["    c = tb_acc;"] if not exact else []) + [
           f"    t = {cnt_read};", f"    if ({pend} && t < {top // 2}) {{          /* its interrupt is waiting */"]
    if exact:
        cc += ["        m++;"]
        cc += ["    }", "    SREG = sreg;",
               f"    return m * 1000UL + (uint32_t)t * 1000UL / {top};", "}", ""]
    else:
        cc += ["        c += TB_TICK;", "    }", "    SREG = sreg;",
               f"    c += (uint32_t)t * {per}UL;                /* cycles since the last millisecond */",
               "    return m * 1000UL + c * 1000UL / TB_CPM;", "}", ""]
    return {"timebase.h": "\n".join(hdr), "timebase.c": "\n".join(cc)}
