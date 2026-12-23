"""
SimpleAVR code generator: the assembler version (GNU as with the C preprocessor, .S files
built by avr-gcc). Same settings, same modules and the same function names as the C code;
the functions keep the C calling convention, so C and assembler files can be mixed. The
headers work in both: the C part is hidden from the assembler (__ASSEMBLER__).

Conventions of the generated code:
  arguments r24, r22, r20, r18 (16 bit: r25:r24 ...), results r24 / r25:r24 / r25..r22;
  r18-r27, r30, r31 may change in a function, r2-r17, r28, r29 are kept, r1 is 0;
  in / out / sbi / cbi take _SFR_IO_ADDR(REG), lds / sts take _SFR_MEM_ADDR(REG) (all
  registers here use lds / sts, so the 328PB's registers above 0x5F work the same).
"""

import re
import simpleavr_codegen as cg
from simpleavr_codegen import _ub, _bv, _rename, _uart_rules, _spi_rules, _i2c_rules

ASM_NOTE = ("GNU assembler with the C preprocessor (avr-gcc). C calling convention: "
            "arguments r24, r22, r20,",
            "r18; results r24 (r25:r24, r25..r22); r18-r27, r30, r31 may change, r2-r17, "
            "r28, r29 are kept, r1 is 0.")
ISR_SAVE = ("r24", "r25", "r30", "r31")
IND = "        "


# â”€â”€ helpers â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
def I(op, args="", com=""):
    """One instruction line."""
    s = f"{IND}{op:<8}{args}".rstrip()
    return f"{s:<52}// {com}" if com else s


def M(reg):
    return f"_SFR_MEM_ADDR({reg})"


def ld(r, reg, com=""):
    return [I("lds", f"{r}, {M(reg)}", com)]


def st(reg, val, r="r24", com=""):
    """REG = val (a constant expression)."""
    if str(val) in ("0", "(0)"):
        return [I("sts", f"{M(reg)}, r1", com)]
    return [I("ldi", f"{r}, {val}"), I("sts", f"{M(reg)}, {r}", com)]


def st16(reg, val, com=""):
    """16-bit register = val: the high byte first."""
    if str(val) == "0":
        return [I("sts", f"{M(reg + 'H')}, r1", com), I("sts", f"{M(reg + 'L')}, r1")]
    return [I("ldi", f"r24, hi8({val})"), I("sts", f"{M(reg + 'H')}, r24", com),
            I("ldi", f"r24, lo8({val})"), I("sts", f"{M(reg + 'L')}, r24")]


def set_bits(reg, bits, r="r24", com=""):
    return ld(r, reg) + [I("ori", f"{r}, {bits}"), I("sts", f"{M(reg)}, {r}", com)]


def clr_bits(reg, bits, r="r24", com=""):
    return ld(r, reg) + [I("andi", f"{r}, lo8(~({bits}))"), I("sts", f"{M(reg)}, {r}", com)]


def rmw(reg, clear, bits, r="r24", com=""):
    """The bits of clear set to bits, the others kept (registers shared by parts)."""
    if not bits:
        return clr_bits(reg, _bv(clear), r, com)
    if set(bits) == set(clear):
        return set_bits(reg, _bv(bits), r, com)
    return ld(r, reg) + [I("andi", f"{r}, lo8(~({_bv(clear)}))"), I("ori", f"{r}, {_bv(bits)}"),
                         I("sts", f"{M(reg)}, {r}", com)]


def delay_cycles(n, com=""):
    """About n cycles (r24, r25 change): a 4-cycle loop and single nops."""
    out = []
    loops, rest = divmod(max(0, int(n)), 4)
    if loops > 0xFFFF:
        loops, rest = 0xFFFF, 0
    if loops:
        out += [I("ldi", f"r24, lo8({loops})", com), I("ldi", f"r25, hi8({loops})"),
                f"1:{IND[2:]}sbiw    r24, 1", I("brne", "1b")]
        com = ""
    out += [I("nop", "", com)] * rest
    return out


def wait_set(reg, bit, r="r25", com=""):
    """Waits until the bit is 1."""
    return [f"1:{IND[2:]}lds     {r}, {M(reg)}" + (f"{'':<12}// {com}" if com else ""),
            I("sbrs", f"{r}, {bit}"), I("rjmp", "1b")]


def wait_clear(reg, bit, r="r24"):
    return [f"1:{IND[2:]}lds     {r}, {M(reg)}", I("sbrc", f"{r}, {bit}"), I("rjmp", "1b")]


def z_index(table, idx, shift=0):
    """Z = table + idx (idx a register, 8 bit; shift 1: 16-bit entries)."""
    out = [I("ldi", f"r30, lo8({table})"), I("ldi", f"r31, hi8({table})")]
    out += [I("add", f"r30, {idx}"), I("adc", "r31, r1")] * (1 + shift)
    return out


def A(text):
    """Assembler lines from a block: 'op args // comment', 'label:' or 'n:  op args'; @REG
    becomes _SFR_MEM_ADDR(REG)."""
    out = []
    for line in text.strip("\n").splitlines():
        line = line.strip()
        if not line:
            continue
        line = re.sub(r"@([A-Z][A-Z0-9]*)", lambda m: M(m.group(1)), line)
        com = ""
        if "//" in line:
            line, com = (x.strip() for x in line.split("//", 1))
        lab = re.match(r"^(\.?[A-Za-z_0-9.]+:)\s*(.*)$", line)
        if lab and not lab.group(2):
            out.append(lab.group(1) + (f"{'':<12}// {com}" if com else ""))
            continue
        if lab:                                 # 'n:  op args'
            op, _, args = lab.group(2).partition(" ")
            s_ = f"{lab.group(1):<8}{op:<8}{args.strip()}".rstrip()
            out.append(f"{s_:<52}// {com}" if com else s_)
            continue
        op, _, args = line.partition(" ")
        out.append(I(op, args.strip(), com))
    return out


def fn(name, com=None):
    """Start of a global function."""
    out = [""] + ([f"/* {com} */"] if com else [])
    return out + [f"{IND}.global {name}", f"{IND}.type   {name}, @function", f"{name}:"]


def isr(vect, body, save=ISR_SAVE, com=None, keep=""):
    """An interrupt routine: r0, r1, SREG and the registers in save are kept."""
    regs = sorted(set(save), key=lambda r: int(r[1:]))
    out = [""] + ([f"/* {com} */"] if com else [])
    out += [f"{IND}.global {vect}", f"{vect}:", I("push", "r1"), I("push", "r0"),
            I("in", "r0, _SFR_IO_ADDR(SREG)"), I("push", "r0"), I("clr", "r1")]
    out += [I("push", r) for r in regs]
    out += [f"{IND}/* saved here: {', '.join(regs)}; the user code pushes any other register"
            f" it uses{keep} */"]
    out += body
    out += [I("pop", r) for r in reversed(regs)]
    out += [I("pop", "r0"), I("out", "_SFR_IO_ADDR(SREG), r0"), I("pop", "r0"), I("pop", "r1"),
            I("reti")]
    return out


def ub(name):
    return _ub(name, IND)


# avr-libc's FILE (struct __file in stdio.h of avr-libc 2.0, the same in Atmel Studio's and
# Arduino's toolchain): buf, unget, flags, size, len, put, get, udata
STDIO_FILE_SIZE = 14


def stdio_header(call):
    """printf / scanf from assembler: macros around printf_P / scanf_P (the same block in
    every header that has a stdio stream; the guard keeps one)."""
    def mac(name, func):
        return [f"{IND}.macro  {name} fmt:req, bytes=0",
                f'{IND}.pushsection .progmem.data,"a",@progbits', ".Lstdio_fmt\\@:",
                f'{IND}.asciz  "\\fmt"', f"{IND}.popsection",
                f"{IND}ldi     r24, hi8(.Lstdio_fmt\\@)", f"{IND}push    r24",
                f"{IND}ldi     r24, lo8(.Lstdio_fmt\\@)", f"{IND}push    r24",
                f"{IND}{call:<8}{func}", f"{IND}.rept   \\bytes + 2", f"{IND}pop     r0",
                f"{IND}.endr", f"{IND}.endm"]
    return [
        "#if defined(__ASSEMBLER__) && !defined(STDIO_ASM_MACROS)",
        "#define STDIO_ASM_MACROS",
        "/* printf / scanf from assembler: avr-libc's printf_P / scanf_P, the format in the "
        "flash.",
        "   All their arguments go on the stack: push them the last one first, then PRINTF "
        "with",
        "   the format and the number of bytes pushed; it takes them off the stack again.",
        "       PUSH_W  r17, r16                    (%u, %d, %x: r17:r16, high byte first)",
        "       PUSH_B  r24                         (%c, or %u of a byte: pushed as an int)",
        "       PRINTF  \"n = %u, c = %c\\n\", 4      (4 bytes of arguments)",
        "   PUSH_L r25, r24, r23, r22 for %lu / %ld (usb_baud). %s takes a string in the RAM, "
        "%S",
        "   one in the flash (PUSH_W of the address). SCANF the same way with the addresses "
        "of the",
        "   variables (%hhu for a byte); r25:r24 = the number of values read. The result of "
        "both",
        "   is in r25:r24; they change r0, r18..r23, r26, r27, r30, r31 (C rules), r1 must be "
        "0.",
        "   \\n goes out as \\r\\n. %f needs the linker options -Wl,-u,vfprintf -lprintf_flt "
        "-lm. */",
        f"{IND}.macro  PUSH_W hi, lo", f"{IND}push    \\hi", f"{IND}push    \\lo",
        f"{IND}.endm",
        f"{IND}.macro  PUSH_B reg", f"{IND}push    r1", f"{IND}push    \\reg", f"{IND}.endm",
        f"{IND}.macro  PUSH_L b3, b2, b1, b0"] + \
        [f"{IND}push    \\{b}" for b in ("b3", "b2", "b1", "b0")] + [f"{IND}.endm"] + \
        mac("PRINTF", "printf_P") + mac("SCANF", "scanf_P") + ["#endif"]


def stdio_stream(pre, rx):
    """The FILE of a module (pre: 'uart' or 'usb') and its put / get functions (.S part)."""
    s = ["", f"/* printf / scanf (stdio): avr-libc's FILE ({STDIO_FILE_SIZE} bytes; flags at "
         "3, put at 8, get at 10), set up in",
         f"   {pre}_init(); \\n goes out as \\r\\n */"]
    s += fn(f"{pre}_stdio_put", "r24: the character, r23:r22: the stream; r25:r24 = 0") + [
        I("cpi", "r24, 10"), I("brne", "1f"), I("push", "r24"),
        I("ldi", "r24, 13", "\\n: \\r first"), I("rcall", f"{pre}_putc"), I("pop", "r24"),
        f"1:{IND[2:]}rcall   {pre}_putc", I("ldi", "r24, 0"), I("ldi", "r25, 0"), I("ret")]
    if rx:
        s += fn(f"{pre}_stdio_get", "r25:r24: the stream; r25:r24 = the next character "
                "(waits)") + [I("rcall", f"{pre}_getc"), I("ldi", "r25, 0"), I("ret")]
    return s + bss([(f"{pre}_stream", STDIO_FILE_SIZE, True)])


def stdio_init(pre, rx):
    """stdout, stderr (and stdin) = the module's stream: lines for its init function."""
    fp = [("put", 8, f"{pre}_stdio_put")] + ([("get", 10, f"{pre}_stdio_get")] if rx else [])
    out = [I("ldi", f"r24, {3 if rx else 2}"),
           I("sts", f"{pre}_stream+3, r24", "flags: " + ("read and write (_FDEV_SETUP_RW)"
                                                       if rx else "write (_FDEV_SETUP_WRITE)"))]
    for what, off, f in fp:
        out += [I("ldi", f"r24, lo8(gs({f}))"), I("sts", f"{pre}_stream+{off}, r24", what),
                I("ldi", f"r24, hi8(gs({f}))"), I("sts", f"{pre}_stream+{off + 1}, r24")]
    out += [I("ldi", f"r24, lo8({pre}_stream)"), I("ldi", f"r25, hi8({pre}_stream)")]
    for i, name in ([(0, "stdin")] if rx else []) + [(1, "stdout"), (2, "stderr")]:
        out += [I("sts", f"__iob+{2 * i}, r24", f"{name}: printf() goes to {pre}_putc()"
                  if name == "stdout" else name), I("sts", f"__iob+{2 * i + 1}, r25")]
    return out


def bss(items):
    """[(name, size, global)] in .bss (cleared at the start)."""
    out = ["", f"{IND}.global __do_clear_bss                    // .bss is cleared at the start",
           f"{IND}.section .bss"]
    for name, size, glob in items:
        out += ([f"{IND}.global {name}"] if glob else []) + [f"{name}:", I(".space", str(size))]
    return out + [f"{IND}.section .text"]


def num_define(name, value, com=""):
    """A number both languages can use (the assembler cannot take a UL suffix)."""
    c = f"   /* {com} */" if com else ""
    return [f"#define {name} {value}{c}"]


def header(name, what, asm=(), c=(), c_inc=("<stdint.h>",)):
    g = cg._guard(name)
    lines = cg._head(name, what, ["For C and the assembler: the C part is hidden from the "
                                  "assembler (__ASSEMBLER__)."])
    lines += [f"#ifndef {g}", f"#define {g}", "", "#include <avr/io.h>"]
    if c_inc:
        lines += ["#ifndef __ASSEMBLER__"] + [f"#include {i}" for i in c_inc] + ["#endif"]
    lines += [""] + _ub("includes", "") + [""]
    if asm:
        lines += list(asm) + [""]
    if c:
        lines += ["#ifndef __ASSEMBLER__"] + list(c) + ["#endif /* __ASSEMBLER__ */", ""]
    lines += _ub("declarations", "") + ["", f"#endif /* {g} */", ""]
    return "\n".join(lines)


def source(name, what, includes=()):
    lines = cg._head(name, what, ASM_NOTE)
    lines += ["#include <avr/io.h>"] + [f"#include {i}" for i in includes] + [""]
    lines += _ub("includes", "") + ["", f"{IND}.section .text"]
    return lines


def end(lines):
    return "\n".join(lines + ["", "/* USER CODE BEGIN functions */", "/* USER CODE END functions */",
                              ""])


SLEEP_SM = {"IDLE": 0, "ADC": 1, "PWR_DOWN": 2, "PWR_SAVE": 3, "STANDBY": 6, "EXT_STANDBY": 7}


class _AsmGen(cg._Gen):
    @property
    def call(self):
        """The tinies have no call / jmp (8 KB flash at the most: rcall reaches it all)."""
        return "rcall" if self.tiny else "call"

    # â”€â”€ system â”€â”€
    def system(self, mods):
        c, f = self.c["system"], self.f
        asm = ["#ifndef F_CPU", f"#define F_CPU {f}UL   /* the project sets it (-DF_CPU); "
               "not usable in assembler expressions */", "#endif", "",
               "/* the watchdog: call it more often than its timeout */"]
        if self.u4 and cg.used(self.c, "usb") and self.c["usb"]["autoreset"] and \
                self.tg == "leonardo":
            asm += ["/* not while usb.S waits for the watchdog reset into the bootloader (a "
                    "plain wdr",
                    "   would keep the program running after the 1200 baud touch); in "
                    "assembler it changes the flags */",
                    "#ifdef __ASSEMBLER__", "#define system_wdt_reset() call usb_wdt_reset",
                    "#else", "extern volatile uint8_t usb_boot_pending;",
                    "#define system_wdt_reset() do { if (!usb_boot_pending) "
                    "__asm__ __volatile__ (\"wdr\"); } while (0)", "#endif"]
        else:
            asm += ["#ifdef __ASSEMBLER__", "#define system_wdt_reset() wdr", "#else",
                    "#define system_wdt_reset() __asm__ __volatile__ (\"wdr\")", "#endif"]
        ch = ["/* MCUSR at the reset (PORF, EXTRF, BORF, WDRF); MCUSR itself is cleared */",
              "extern uint8_t system_reset_flags;", "", "void system_init(void);"]
        if c["wdt"] in ("int", "int_reset"):
            ch += ["void system_wdt_start(void);"]
        if c["sleep"] != "none":
            ch += [f"/* sleeps in {dict(cg.SLEEP_MODES)[c['sleep']].lower()} mode until an "
                   "interrupt wakes the chip (interrupts get switched on) */",
                   "void system_sleep(void);"]
        if c["dwdr"]:
            ch += ["/* debugWIRE data register: bytes for the debugger while debugWIRE is on",
                   "   (DWEN fuse); without a debugger they go nowhere */", "#if defined(DWDR)",
                   "static inline void system_dw_write(uint8_t b) { DWDR = b; }",
                   "void system_dw_puts(const char *s);", "#endif"]
        hdr = header("system.h", "System: clock, watchdog, power reduction, init of all the "
                     "parts", asm, ch)
        pb = cg.is_pb(self.c)
        prr = cg.prr_map(self.c)
        wdt = self.r["wdt"]
        offs = {}
        for reg, per in prr.items():
            offs[reg] = [b for p, b in per.items() if not cg.used(self.c, p)]
            if "PRADC" in offs[reg] and cg.used(self.c, "comparator") and \
                    self.c["comparator"]["neg"] != "ain1":
                offs[reg].remove("PRADC")
        cfd = pb and self.c["fuses"].get("cfd") and \
            self.c["fuses"]["clock"] in cg.CRYSTAL + ("ext",)
        s = source("system.S", "System: clock, watchdog, power reduction, init of all the parts",
                   ['"system.h"'])
        s[s.index(f"{IND}.section .text"):s.index(f"{IND}.section .text")] = [
            f"#if F_CPU != {f}UL", f'#warning "The code was generated for F_CPU = {f} Hz"',
            "#endif", ""]
        s += ["", f"{IND}.section .noinit,\"aw\",@nobits             // not cleared at the start",
              f"{IND}.global system_reset_flags", "system_reset_flags:", I(".space", "1"), "",
              "/* runs before main() and before .bss is cleared: a watchdog that is still on",
              "   after a watchdog reset must go off at once (no ret: .init3 runs on into "
              ".init4) */",
              f"{IND}.section .init3,\"ax\",@progbits", "system_early_init:"]
        s += ld("r24", "MCUSR") + [I("sts", "system_reset_flags, r24")]
        s += st("MCUSR", 0) + [I("wdr")] + st(wdt, "_BV(WDCE) | _BV(WDE)") + \
            [I("sts", f"{M(wdt)}, r1", "watchdog off")]
        s += ["", f"{IND}.section .text"]
        wdp = [x for x, _ in cg.WDT_TIMEOUTS].index(c["wdt_timeout"])
        wdp_bits = [f"WDP{b}" for b in range(3) if wdp & (1 << b)] + \
            (["WDP3"] if wdp & 8 else [])

        def wdt_set(bits):
            return [I("ldi", "r24, _BV(WDCE) | _BV(WDE)"), I("ldi", f"r25, {_bv(bits)}"),
                    I("in", "r18, _SFR_IO_ADDR(SREG)"), I("cli"), I("wdr"),
                    I("sts", f"{M(wdt)}, r24", "timed sequence: 4 cycles"),
                    I("sts", f"{M(wdt)}, r25"), I("out", "_SFR_IO_ADDR(SREG), r18")]
        if c["wdt"] in ("int", "int_reset"):
            bits = ["WDIE"] + (["WDE"] if c["wdt"] == "int_reset" else []) + wdp_bits
            s += fn("system_wdt_start", f"watchdog interrupt every "
                    f"{dict(cg.WDT_TIMEOUTS)[c['wdt_timeout']]}" +
                    (", a reset at the next timeout when the interrupt does not set WDIE "
                     "again" if c["wdt"] == "int_reset" else ""))
            s += wdt_set(bits) + [I("ret")]
            s += isr(self.r["wdt_vect"], ub("wdt_isr"))
        sreg_, sbits = cg.SLEEP_BITS[self.fam]
        allsm = ["SE"] + sorted({b for v in sbits.values() for b in v})
        if c["sleep"] != "none" and self.tiny:      # MCUCR: other bits stay
            s += fn("system_sleep") + [I("cli")]
            s += ld("r24", "MCUCR") + [I("andi", f"r24, lo8(~({_bv(allsm)}))"),
                                       I("ori", f"r24, {_bv(['SE'] + sbits[c['sleep']])}"),
                                       I("sts", f"{M('MCUCR')}, r24",
                                         f"{c['sleep'].lower()}, sleep enabled")]
            if c["bods"]:
                s += ["#if defined(BODS)", I("ori", "r24, _BV(BODS) | _BV(BODSE)",
                                             "the BOD is off while sleeping"),
                      I("mov", "r25, r24"), I("andi", "r25, lo8(~_BV(BODSE))"),
                      I("out", "_SFR_IO_ADDR(MCUCR), r24", "timed sequence"),
                      I("out", "_SFR_IO_ADDR(MCUCR), r25"), "#endif"]
            s += [I("sei", "", "the next instruction still runs"), I("sleep")]
            s += clr_bits("MCUCR", "_BV(SE)", com="sleep disabled") + ub("after_sleep") + \
                [I("ret")]
        elif c["sleep"] != "none":
            sm = SLEEP_SM[c["sleep"]]
            s += fn("system_sleep") + [I("cli")]
            s += st("SMCR", _bv(["SE"] + [f"SM{i}" for i in range(3) if sm >> i & 1]),
                    com=f"{c['sleep'].lower()}, sleep enabled")
            if c["bods"]:
                s += ["#if defined(BODS)", I("in", "r24, _SFR_IO_ADDR(MCUCR)", "the BOD is off "
                                              "while sleeping"),
                      I("ori", "r24, _BV(BODS) | _BV(BODSE)"), I("mov", "r25, r24"),
                      I("andi", "r25, lo8(~_BV(BODSE))"),
                      I("out", "_SFR_IO_ADDR(MCUCR), r24", "timed sequence"),
                      I("out", "_SFR_IO_ADDR(MCUCR), r25"), "#endif"]
            s += [I("sei", "", "the next instruction still runs"), I("sleep")]
            s += st("SMCR", 0, com="sleep disabled") + ub("after_sleep") + [I("ret")]
        if c["dwdr"]:
            s += ["", "#if defined(DWDR)"] + fn("system_dw_puts") + [
                I("movw", "r30, r24"), f"1:{IND[2:]}ld      r24, Z+", I("tst", "r24"),
                I("breq", "2f"), I("sts", f"{M('DWDR')}, r24"), I("rjmp", "1b"),
                f"2:{IND[2:]}ret", "#endif"]
        if cfd:
            s += isr("CFD_vect", ub("cfd_isr"), com="clock failure detection (CFD fuse): the "
                     "crystal / external clock stopped, the chip runs from the internal 8 MHz "
                     "/ 8 now")
        s += fn("system_init")
        if c["clkpr"] != "fuse":
            d = int(c["clkpr"])
            s += [f"{IND}/* clock prescaler (CLKPR): oscillator / {d} = {cg.fmt_hz(f)}; this "
                  "replaces CKDIV8 */",
                  I("ldi", "r24, _BV(CLKPCE)"), I("ldi", f"r25, {d.bit_length() - 1}"),
                  I("in", "r18, _SFR_IO_ADDR(SREG)"), I("cli"),
                  I("sts", f"{M('CLKPR')}, r24", "timed sequence: 4 cycles"),
                  I("sts", f"{M('CLKPR')}, r25"), I("out", "_SFR_IO_ADDR(SREG), r18")]
        if c["osccal"]:
            s += st("OSCCAL", int(c["osccal_val"]), com="internal RC oscillator calibration")
        if self.u4 and self.c["fuses"].get("jtagen") and \
                any(self.func(p) != "unused" for p in ("PF4", "PF5", "PF6", "PF7")):
            s += [f"{IND}/* the JTAGEN fuse is on, but PF4..PF7 are used: JTAG off (JTD, "
                  "written twice within four cycles) */",
                  I("in", "r24, _SFR_IO_ADDR(MCUCR)"), I("ori", "r24, _BV(JTD)"),
                  I("out", "_SFR_IO_ADDR(MCUCR), r24"), I("out", "_SFR_IO_ADDR(MCUCR), r24")]
        if c["pud"]:
            s += set_bits("MCUCR", "_BV(PUD)", com="all pull-ups off")
        if c["prr"] and any(offs.values()):
            s += [f"{IND}/* power reduction: the clocks of the unused parts are off */"]
            for reg, b in offs.items():
                s += st(reg, _bv(b))
        if cfd:
            s += st("XFDCSR", "_BV(XFDIE)", com="interrupt when the clock fails")
        for m in mods:
            s.append(I(self.call, f"{m}_init"))
        if c["wdt"] == "reset":
            s += [f"{IND}/* watchdog: a reset when system_wdt_reset() is not called in time */"]
            s += wdt_set(["WDE"] + wdp_bits)
        elif c["wdt"] in ("int", "int_reset"):
            s.append(I("rcall", "system_wdt_start"))
        s += ub("init")
        if c["sei"]:
            s.append(I("sei", "", "interrupts on"))
        s.append(I("ret"))
        return hdr, end(s)

    # â”€â”€ gpio â”€â”€
    def gpio(self):
        table, init, macros = [], [], []
        for port, n in cg.ports(self.c):
            ddr, prt = [], []
            for b in range(n):
                p = f"P{port}{b}"
                if p not in self.avail:
                    continue
                out, high, text = self.pin_setup(p)
                lab = self.c["pins"][p]["label"].strip()
                no = cg.board_name(self.tg, p) if cg.is_board(self.tg) else \
                    str(cg.pin_number(self.tg, p) or "")
                table.append(f" * {p:<4} {no:<{9 if self.tg == 'leonardo' else 4}} {lab:<14} {text}")
                if out is None:
                    continue
                if out:
                    ddr.append(p)
                if high:
                    prt.append(p)
            init += st(f"PORT{port}", _bv(prt)) + st(f"DDR{port}", _bv(ddr))
        for p in self.avail:
            f = self.func(p)
            if f not in ("gpio_in", "gpio_out"):
                continue
            nm = self.name(p)
            io = f"_SFR_IO_ADDR({nm}_PIN), {nm}_BIT"
            macros += [f"/* {nm}: {self.where(p)}, {'output' if f == 'gpio_out' else 'input'} */",
                       "#ifdef __ASSEMBLER__",
                       f"#define {nm}_skip_if_high() sbis {io}",
                       f"#define {nm}_skip_if_low()  sbic {io}"]
            if f == "gpio_out":
                macros += [f"#define {nm}_high()   sbi _SFR_IO_ADDR({nm}_PORT), {nm}_BIT",
                           f"#define {nm}_low()    cbi _SFR_IO_ADDR({nm}_PORT), {nm}_BIT",
                           f"#define {nm}_toggle() sbi {io}"]
            macros += ["#else", f"#define {nm}_read()   (({nm}_PIN >> {nm}_BIT) & 1u)"]
            if f == "gpio_out":
                macros += [f"#define {nm}_high()   ({nm}_PORT |= {nm}_MASK)",
                           f"#define {nm}_low()    ({nm}_PORT &= (uint8_t)~{nm}_MASK)",
                           f"#define {nm}_toggle() ({nm}_PIN = {nm}_MASK)"]
            macros += ["#endif", ""]
        ints = cg.funcs_of(self.c, "exint")
        isc = {f"int{n}": (f"ISC{n}0", f"ISC{n}1", f"INT{n}") for n in (0, 1, 2, 3, 6)}
        irq = []
        if ints:
            bits, mask = [], []
            for fid in sorted(ints):
                p = ints[fid]
                sense = dict((k, v) for k, _, v in cg.SENSES)[self.c["pins"][p]["sense"]]
                b0, b1, en = isc[fid]
                bits += ([b0] if sense & 1 else []) + ([b1] if sense & 2 else [])
                mask.append(en)
                stext = dict((k, t) for k, t, _ in cg.SENSES)[self.c["pins"][p]["sense"]]
                irq += isr(f"{fid.upper()}_vect", ub(f"{fid}_isr"),
                           com=f"{fid.upper()} at {self.where(p)}: {stext.lower()}")
            if self.tiny:                       # MCUCR / GIMSK hold other bits too
                allb = [x for fid in sorted(ints) for x in isc[fid][:2]]
                init += [f"{IND}/* external interrupts */"] + \
                    rmw(self.r["isc"], allb, bits) + \
                    st(self.r["intf"], _bv(["INTF" + m[-1] for m in mask])) + \
                    set_bits(self.r["inten"], _bv(mask))
            else:                               # INT0..3: EICRA, INT6 (ATmega32U4): EICRB
                hi = [b for b in bits if int(b[3]) >= 4]
                init += [f"{IND}/* external interrupts */"] + \
                    st("EICRA", _bv([b for b in bits if b not in hi])) + \
                    (st("EICRB", _bv(hi)) if hi else []) + \
                    st("EIFR", _bv(["INTF" + m[-1] for m in mask])) + st("EIMSK", _bv(mask))
        pc_groups = self.pc_groups()
        if pc_groups:
            init += [f"{IND}/* pin-change interrupts */"]
            rg = {g: cg.pcint_regs(self.c, g) for g in pc_groups}
            for g, lst in sorted(pc_groups.items()):
                init += st(rg[g][0], _bv([f"PCINT{n}" for _, n in lst]))
            g0 = rg[min(rg)]
            init += st(g0[3], _bv([rg[g][1] for g in sorted(pc_groups)]))
            en = _bv([rg[g][2] for g in sorted(pc_groups)])
            init += set_bits(g0[4], en) if self.tiny else st(g0[4], en)
            for g, lst in sorted(pc_groups.items()):
                irq += isr(rg[g][5], ub(f"pcint{g}_isr"),
                           com=f"pin change at {', '.join(self.name(p) for p, _ in lst)} (read "
                           "the pins to see which one changed)")
        what = "Pins: directions, pull-ups, names, external and pin-change interrupts"
        hdr = header("gpio.h", what, ['#include "board.h"', "",
                                      "/* assembler: NAME_high(), NAME_low(), NAME_toggle() "
                                      "(sbi / cbi), NAME_skip_if_high(),",
                                      "   NAME_skip_if_low() (sbis / sbic: the next "
                                      "instruction is skipped) */", ""] + macros,
                     ["void gpio_init(void);"])
        s = source("gpio.S", what, ['"gpio.h"'])
        s += ["", "/*", " * Pin  " + ("Nano" if self.tg == "nano" else "Uno " if self.tg == "uno" else "Board    " if self.tg == "leonardo"
                                      else "No. ") +
              " Name           Function"] + table + [" */"]
        s += fn("gpio_init") + init + ub("init") + [I("ret")] + irq
        return hdr, end(s)

    # â”€â”€ uart â”€â”€
    def uart(self, per="uart"):
        rules = _uart_rules(0 if per == "uart" else 1, cg.is_pb(self.c) or self.u4)
        if self.tiny:
            rules = cg._uart_tiny_rules()
        h, c = self.uart_spi(per) if cg.mspim(self.c, per) else self.uart_async(per)
        return _rename(h, rules), _rename(c, rules)

    def uart1(self):
        return self.uart("uart1")

    def uart_spi(self, per):
        u = self.c[per]
        rx = f"{per}_rx" in cg.funcs_of(self.c, per)
        mode = int(u["spi_mode"])
        ubrr, real = cg.mspim_divider(self.f, u["spi_freq"])
        lsb = u["spi_order"] == "lsb"
        what = (f"USART0 as SPI master (MSPIM): mode {mode}, {'LSB' if lsb else 'MSB'} first, "
                f"XCK0 = {cg.fmt_hz(real)} (UBRR0 = {ubrr})")
        hdr = header("uart.h", what, (), [
            "void uart_init(void);",
            "/* sends a byte and returns the byte received at the same time" +
            (" (0xFF: RXD is not assigned) */" if not rx else " */"),
            "uint8_t uart_spi_transfer(uint8_t data);",
            "/* tx or rx may be NULL (then 0xFF is sent / nothing stored) */",
            "void uart_spi_transfer_buf(const uint8_t *tx, uint8_t *rx, uint16_t len);",
            "/* chip selects: GPIO outputs with a name (gpio.h) */"])
        c_bits = ["UMSEL01", "UMSEL00"] + (["UDORD0"] if lsb else []) + \
            (["UCPHA0"] if mode & 1 else []) + (["UCPOL0"] if mode & 2 else [])
        s = source("uart.S", what, ['"uart.h"'])
        s[-1:-1] = ["#ifndef UDORD0                      /* the bits have UCSZ names in some "
                    "headers */", "#define UDORD0 UCSZ01", "#endif", "#ifndef UCPHA0",
                    "#define UCPHA0 UCSZ00", "#endif", ""]
        s += fn("uart_init") + [f"{IND}/* the pins are set up in gpio_init(): XCK0 and TXD0 "
                                "outputs */"]
        s += st16("UBRR0", 0) + st("UCSR0C", _bv(c_bits), com=f"SPI master, mode {mode}")
        s += st("UCSR0B", _bv((["RXEN0"] if rx else []) + ["TXEN0"]))
        s += st16("UBRR0", ubrr, "after the transmitter is on (datasheet)") + ub("init") + \
            [I("ret")]
        s += fn("uart_spi_transfer", "r24 out, r24 in; changes only r24, r25")
        if rx:
            s += wait_set("UCSR0A", "UDRE0") + [I("sts", f"{M('UDR0')}, r24")]
            s += wait_set("UCSR0A", "RXC0") + ld("r24", "UDR0") + [I("ret")]
        else:
            s += st("UCSR0A", "_BV(TXC0)", "r25", "flag cleared") + \
                [I("sts", f"{M('UDR0')}, r24")] + wait_set("UCSR0A", "TXC0") + \
                [I("ldi", "r24, 0xFF"), I("ret")]
        s += fn("uart_spi_transfer_buf", "r25:r24 tx (or 0), r23:r22 rx (or 0), r21:r20 "
                "length") + [
            I("movw", "r30, r24", "Z: tx"), I("movw", "r26, r22", "X: rx"),
            f"1:{IND[2:]}cp      r20, r1", I("cpc", "r21, r1"), I("breq", "9f"),
            I("ldi", "r24, 0xFF"), I("mov", "r18, r30"), I("or", "r18, r31"),
            I("breq", "2f"), I("ld", "r24, Z+"),
            f"2:{IND[2:]}rcall   uart_spi_transfer", I("mov", "r18, r26"),
            I("or", "r18, r27"), I("breq", "3f"), I("st", "X+, r24"),
            f"3:{IND[2:]}subi    r20, 1", I("sbci", "r21, 0"), I("rjmp", "1b"),
            f"9:{IND[2:]}ret"]
        return hdr, end(s)

    def uart_async(self, per):
        u = self.c[per]
        uf = cg.funcs_of(self.c, per)
        rx, tx = f"{per}_rx" in uf, f"{per}_tx" in uf
        ubrr, u2x, err = cg.uart_divider(self.f, u["baud"])
        par = {"none": "N", "even": "E", "odd": "O"}[u["parity"]]
        frame = f"{u['bits']}{par}{u['stop']}"
        what = f"UART (USART0): {u['baud']} baud {frame}, UBRR0 = {ubrr}" + \
            (", U2X" if u2x else "") + f", error {err:+.2f} %"
        rx_irq, tx_irq = rx and u["rx_irq"], tx and u["tx_irq"]
        ch = ["void uart_init(void);"]
        if tx:
            ch += ["void uart_putc(char c);", "void uart_puts(const char *s);",
                   "void uart_write(const uint8_t *data, uint16_t len);",
                   "/* 1 while bytes wait to be sent */", "uint8_t uart_busy(void);"]
        if rx:
            ch += ["/* number of received bytes that wait to be read */",
                   "uint8_t uart_available(void);",
                   "/* the next received byte or -1 when there is none */", "int uart_read(void);",
                   "/* waits for the next byte */", "uint8_t uart_getc(void);"]
            if rx_irq:
                ch += ["/* 1 when bytes were lost because the receive buffer was full */",
                       "extern volatile uint8_t uart_overflow;"]
        asm = num_define("UART_BAUD", u["baud"])
        stdio = bool(u["stdio"]) and tx
        if stdio:
            asm += ["", "/* printf / scanf go to this UART after uart_init() */"] + \
                stdio_header(self.call)
        hdr = header("uart.h", what, asm, ch)
        s = source("uart.S", what, ['"uart.h"'])
        data = []
        if rx_irq:
            s[-1:-1] = [f"#define UART_RX_SIZE {u['rx_buf']}            /* a power of 2, 256 "
                        "at most */"]
            data += [("rx_buf", "UART_RX_SIZE", False), ("rx_head", 1, False),
                     ("rx_tail", 1, False), ("uart_overflow", 1, True)]
        if tx_irq:
            s[-1:-1] = [f"#define UART_TX_SIZE {u['tx_buf']}            /* a power of 2, 256 "
                        "at most */"]
            data += [("tx_buf", "UART_TX_SIZE", False), ("tx_head", 1, False),
                     ("tx_tail", 1, False)]
        if data:
            s[-1:-1] = [""]
            s += bss(data)
        b_bits = (["RXEN0"] if rx else []) + (["TXEN0"] if tx else []) + \
            (["RXCIE0"] if rx_irq else [])
        bits = u["bits"] - 5
        c_bits = (["UCSZ00"] if bits & 1 else []) + (["UCSZ01"] if bits & 2 else [])
        c_bits += {"none": [], "even": ["UPM01"], "odd": ["UPM01", "UPM00"]}[u["parity"]]
        c_bits += ["USBS0"] if u["stop"] == 2 else []
        s += fn("uart_init") + st16("UBRR0", ubrr) + st("UCSR0A", "_BV(U2X0)" if u2x else 0)
        s += st("UCSR0C", _bv(c_bits), com=frame) + st("UCSR0B", _bv(b_bits)) + \
            (stdio_init("uart", rx) if stdio else []) + ub("init") + [I("ret")]
        if tx:
            if tx_irq:
                s += fn("uart_putc", "r24: the byte; into the send buffer (waits while it is "
                        "full)") + [
                    I("lds", "r25, tx_head"), I("mov", "r18, r25"), I("inc", "r18"),
                    I("andi", "r18, UART_TX_SIZE - 1", "r18: the next head"),
                    f"1:{IND[2:]}lds     r19, tx_tail", I("cp", "r18, r19"), I("brne", "3f"),
                    f"{IND}/* the buffer is full: with interrupts off a byte is sent from "
                    "here */",
                    I("in", "r20, _SFR_IO_ADDR(SREG)"), I("sbrc", "r20, SREG_I"),
                    I("rjmp", "1b")] + ld("r20", "UCSR0A") + [
                    I("sbrs", "r20, UDRE0"), I("rjmp", "1b")] + z_index("tx_buf", "r19") + [
                    I("ld", "r20, Z"), I("sts", f"{M('UDR0')}, r20"), I("inc", "r19"),
                    I("andi", "r19, UART_TX_SIZE - 1"), I("sts", "tx_tail, r19"),
                    I("rjmp", "1b")]
                s += [f"3:{IND[2:]}ldi     r30, lo8(tx_buf)"] + [
                    I("ldi", "r31, hi8(tx_buf)"), I("add", "r30, r25"), I("adc", "r31, r1"),
                    I("st", "Z, r24"), I("sts", "tx_head, r18")] + \
                    set_bits("UCSR0B", "_BV(UDRIE0)", com="the UDRE interrupt sends it") + \
                    [I("ret")]
                s += fn("uart_busy") + [I("ldi", "r24, 1"), I("lds", "r25, tx_head"),
                                        I("lds", "r18, tx_tail"), I("cpse", "r25, r18"),
                                        I("ret")] + ld("r25", "UCSR0A") + [
                    I("sbrc", "r25, UDRE0"), I("ldi", "r24, 0"), I("ret")]
                s += isr("USART_UDRE_vect", [
                    I("lds", "r24, tx_tail"), I("lds", "r25, tx_head"), I("cp", "r24, r25"),
                    I("breq", "1f")] + z_index("tx_buf", "r24") + [
                    I("ld", "r25, Z"), I("sts", f"{M('UDR0')}, r25"), I("inc", "r24"),
                    I("andi", "r24, UART_TX_SIZE - 1"), I("sts", "tx_tail, r24"),
                    I("rjmp", "2f"),
                    f"1:{IND[2:]}lds     r24, {M('UCSR0B')}",
                    I("andi", "r24, lo8(~_BV(UDRIE0))", "nothing left: interrupt off"),
                    I("sts", f"{M('UCSR0B')}, r24"), "2:"], com="the next byte of the send "
                    "buffer")
            else:
                s += fn("uart_putc", "r24: the byte; waits until the UART takes it") + \
                    wait_set("UCSR0A", "UDRE0") + [I("sts", f"{M('UDR0')}, r24"), I("ret")]
                s += fn("uart_busy") + [I("ldi", "r24, 1")] + ld("r25", "UCSR0A") + [
                    I("sbrc", "r25, UDRE0"), I("ldi", "r24, 0"), I("ret")]
            s += fn("uart_puts", "r25:r24: a string that ends with 0") + [
                I("push", "r28"), I("push", "r29"), I("movw", "r28, r24"),
                f"1:{IND[2:]}ld      r24, Y+", I("tst", "r24"), I("breq", "2f"),
                I("rcall", "uart_putc"), I("rjmp", "1b"),
                f"2:{IND[2:]}pop     r29", I("pop", "r28"), I("ret")]
            s += fn("uart_write", "r25:r24 data, r23:r22 length") + [
                I("push", "r16"), I("push", "r17"), I("push", "r28"), I("push", "r29"),
                I("movw", "r28, r24"), I("movw", "r16, r22"),
                f"1:{IND[2:]}cp      r16, r1", I("cpc", "r17, r1"), I("breq", "2f"),
                I("ld", "r24, Y+"), I("rcall", "uart_putc"), I("subi", "r16, 1"),
                I("sbci", "r17, 0"), I("rjmp", "1b"),
                f"2:{IND[2:]}pop     r29", I("pop", "r28"), I("pop", "r17"), I("pop", "r16"),
                I("ret")]
        if rx:
            if rx_irq:
                s += isr("USART_RX_vect", ld("r25", "UCSR0A", "r25: status (FE0, DOR0, UPE0: "
                                             "framing, overrun, parity errors)") +
                         ld("r24", "UDR0", "r24: the byte") + ub("rx_isr") + [
                    I("lds", "r30, rx_head"), I("mov", "r18, r30"), I("inc", "r18"),
                    I("andi", "r18, UART_RX_SIZE - 1"), I("lds", "r19, rx_tail"),
                    I("cp", "r18, r19"), I("breq", "1f"), I("clr", "r31"),
                    I("subi", "r30, lo8(-(rx_buf))"), I("sbci", "r31, hi8(-(rx_buf))"),
                    I("st", "Z, r24"), I("sts", "rx_head, r18"), I("rjmp", "2f"),
                    f"1:{IND[2:]}ldi     r24, 1", I("sts", "uart_overflow, r24",
                                                    "the buffer is full: the byte is lost"),
                    "2:"], save=ISR_SAVE + ("r18", "r19"),
                    com="a byte came in: into the receive buffer",
                    keep="; r24 = the byte, r25 = the status")
                s += fn("uart_available") + [
                    I("lds", "r24, rx_head"), I("lds", "r25, rx_tail"), I("sub", "r24, r25"),
                    I("andi", "r24, UART_RX_SIZE - 1"), I("ret")]
                s += fn("uart_read", "r25:r24: the next byte or -1") + [
                    I("lds", "r18, rx_tail"), I("lds", "r24, rx_head"), I("cp", "r18, r24"),
                    I("brne", "1f"), I("ldi", "r24, 0xFF"), I("ldi", "r25, 0xFF"), I("ret"),
                    f"1:{IND[2:]}ldi     r30, lo8(rx_buf)", I("ldi", "r31, hi8(rx_buf)"),
                    I("add", "r30, r18"), I("adc", "r31, r1"), I("ld", "r24, Z"),
                    I("inc", "r18"), I("andi", "r18, UART_RX_SIZE - 1"),
                    I("sts", "rx_tail, r18"), I("clr", "r25"), I("ret")]
            else:
                s += fn("uart_available") + [I("ldi", "r24, 0")] + ld("r25", "UCSR0A") + [
                    I("sbrc", "r25, RXC0"), I("ldi", "r24, 1"), I("ret")]
                s += fn("uart_read", "r25:r24: the next byte or -1") + ld("r25", "UCSR0A") + [
                    I("sbrs", "r25, RXC0"), I("rjmp", "1f")] + ld("r24", "UDR0") + [
                    I("clr", "r25"), I("ret"),
                    f"1:{IND[2:]}ldi     r24, 0xFF", I("ldi", "r25, 0xFF"), I("ret")]
            s += fn("uart_getc", "r24: the next byte (waits for it)") + [
                f"1:{IND[2:]}rcall   uart_read", I("tst", "r25"), I("brne", "1b"), I("ret")]
        if stdio:
            s += stdio_stream("uart", rx)
        return hdr, end(s)

    # â”€â”€ spi â”€â”€
    def spi(self, per="spi"):
        if self.tiny:
            return self.spi_usi_asm()
        rules = _spi_rules(0 if per == "spi" else 1, cg.is_pb(self.c))
        h, c = self.spi_code(per)
        return _rename(h, rules), _rename(c, rules)

    def spi_usi_asm(self):
        """SPI on the USI (three-wire mode)."""
        s_ = self.c["spi"]
        master = s_["role"] == "master"
        mode = int(s_["mode"])
        lsb = s_["order"] == "lsb"
        ctl = ["USIWM0", "USICS1"] + (["USICS0"] if (mode >> 1) ^ (mode & 1) else [])
        what = f"SPI {'master' if master else 'slave'} on the USI, mode {mode}, " + \
            ("LSB" if lsb else "MSB") + " first" + \
            (", SCK from a software loop (about F_CPU / 10)" if master else "")
        ch = ["void spi_init(void);"]
        if master:
            ch += ["/* sends a byte and returns the byte received at the same time */",
                   "uint8_t spi_transfer(uint8_t data);",
                   "/* tx or rx may be NULL (then 0xFF is sent / nothing stored) */",
                   "void spi_transfer_buf(const uint8_t *tx, uint8_t *rx, uint16_t len);",
                   "/* chip selects: GPIO outputs with a name (gpio.h) */"]
        else:
            ch += ["/* the byte the slave sends at the next transfer */",
                   "extern volatile uint8_t spi_slave_next;"]
        hdr = header("spi.h", what, (), ch)
        s = source("spi.S", what, ['"spi.h"'])
        rev = [I("rcall", "spi_reverse")] if lsb else []
        if lsb:
            s += ["", "/* r24 with its bits turned around (the USI shifts MSB first); changes "
                  "r25 */", "spi_reverse:"] + \
                [x for _ in range(8) for x in (I("lsr", "r24"), I("rol", "r25"))] + \
                [I("mov", "r24, r25"), I("ret")]
        if not master:
            s += bss([("spi_slave_next", 1, True)])
        s += fn("spi_init") + [f"{IND}/* the pins are set up in gpio_init()" +
                               (" (USCK idles at the mode's level) */" if master else " */")]
        if master:
            s += st("USICR", _bv(ctl)) + st("USISR", "_BV(USIOIF)") + ub("init") + [I("ret")]
            s += fn("spi_transfer", "r24 out, r24 in; changes only r24, r25") + rev + [
                I("sts", f"{M('USIDR')}, r24"), I("ldi", "r25, _BV(USIOIF)"),
                I("sts", f"{M('USISR')}, r25"),
                I("ldi", f"r25, {_bv(ctl + ['USICLK', 'USITC'])}"),
                f"1:{IND[2:]}sts     {M('USICR')}, r25" + f"{'':<14}// 16 clock edges",
                I("lds", f"r24, {M('USISR')}"), I("sbrs", "r24, USIOIF"), I("rjmp", "1b")] + \
                ld("r24", "USIDR") + rev + [I("ret")]
            s += fn("spi_transfer_buf", "r25:r24 tx (or 0), r23:r22 rx (or 0), r21:r20 "
                    "length") + [
                I("movw", "r30, r24", "Z: tx"), I("movw", "r26, r22", "X: rx"),
                f"1:{IND[2:]}cp      r20, r1", I("cpc", "r21, r1"), I("breq", "9f"),
                I("ldi", "r24, 0xFF"), I("mov", "r18, r30"), I("or", "r18, r31"),
                I("breq", "2f"), I("ld", "r24, Z+"),
                f"2:{IND[2:]}rcall   spi_transfer", I("mov", "r18, r26"),
                I("or", "r18, r27"), I("breq", "3f"), I("st", "X+, r24"),
                f"3:{IND[2:]}subi    r20, 1", I("sbci", "r21, 0"), I("rjmp", "1b"),
                f"9:{IND[2:]}ret"]
        else:
            s += [I("ldi", "r24, 0xFF"), I("sts", "spi_slave_next, r24"),
                  I("sts", f"{M('USIDR')}, r24")] + st("USISR", "_BV(USIOIF)") + \
                st("USICR", _bv(ctl + ["USIOIE"])) + ub("init") + [I("ret")]
            s += isr(self.r["usi_vect"], ld("r18", "USIDR", "r18: the byte that came in") + [
                I("lds", "r24, spi_slave_next")] + rev + [
                I("sts", f"{M('USIDR')}, r24", "the next one to send"),
                I("ldi", "r24, _BV(USIOIF)"),
                I("sts", f"{M('USISR')}, r24", "flag and counter cleared"),
                I("mov", "r24, r18")] + rev + ub("spi_isr"), save=ISR_SAVE + ("r18",),
                com="a byte came in; the next one to send goes into USIDR at once",
                keep="; r24 = the byte")
        return hdr, end(s)

    def spi1(self):
        return self.spi("spi1")

    def spi_code(self, per):
        s_ = self.c[per]
        sf = {f.replace(per + "_", "spi_"): p for f, p in cg.funcs_of(self.c, per).items()}
        ss = cg.func_pin(self.c, f"{per}_ss")
        master = s_["role"] == "master"
        spr, x2 = cg.SPI_DIVS[int(s_["div"])]
        mode = int(s_["mode"])
        bits = ["SPE"] + (["MSTR"] if master else []) + \
            (["DORD"] if s_["order"] == "lsb" else [])
        bits += (["CPOL"] if mode & 2 else []) + (["CPHA"] if mode & 1 else [])
        if master:
            bits += (["SPR0"] if spr & 1 else []) + (["SPR1"] if spr & 2 else [])
        irq = s_["irq"] or not master
        if irq:
            bits.append("SPIE")
        what = f"SPI {'master' if master else 'slave'}, mode {mode}, " + \
            ("LSB" if s_["order"] == "lsb" else "MSB") + " first" + \
            (f", SCK = F_CPU / {s_['div']} = {cg.fmt_hz(self.f / int(s_['div']))}"
             if master else "")
        ch, asm = ["void spi_init(void);"], []
        if master:
            ch += ["/* sends a byte and returns the byte received at the same time */",
                   "uint8_t spi_transfer(uint8_t data);",
                   "/* tx or rx may be NULL (then 0xFF is sent / nothing stored) */",
                   "void spi_transfer_buf(const uint8_t *tx, uint8_t *rx, uint16_t len);"]
            if "spi_ss" in sf:
                asm = [f"/* chip select at SS ({ss}) */", "#ifdef __ASSEMBLER__",
                       f"#define spi_select()   cbi _SFR_IO_ADDR(PORT{ss[1]}), {ss}",
                       f"#define spi_deselect() sbi _SFR_IO_ADDR(PORT{ss[1]}), {ss}", "#else",
                       f"#define spi_select()   (PORT{ss[1]} &= (uint8_t)~_BV({ss}))",
                       f"#define spi_deselect() (PORT{ss[1]} |= _BV({ss}))", "#endif"]
        else:
            ch += ["/* the byte the slave sends at the next transfer */",
                   "extern volatile uint8_t spi_slave_next;"]
        hdr = header("spi.h", what, asm, ch)
        s = source("spi.S", what, ['"spi.h"'])
        if not master:
            s += bss([("spi_slave_next", 1, True)])
        s += fn("spi_init") + [f"{IND}/* the pins are set up in gpio_init() */"]
        s += st("SPCR", _bv(bits)) + st("SPSR", "_BV(SPI2X)" if master and x2 else 0)
        s += ld("r24", "SPSR") + ld("r24", "SPDR", "SPIF cleared")
        if not master:
            s += [I("ldi", "r24, 0xFF"), I("sts", "spi_slave_next, r24"),
                  I("sts", f"{M('SPDR')}, r24")]
        s += ub("init") + [I("ret")]
        if master:
            s += fn("spi_transfer", "r24 out, r24 in; changes only r24, r25") + [
                I("sts", f"{M('SPDR')}, r24")] + wait_set("SPSR", "SPIF") + \
                ld("r24", "SPDR") + [I("ret")]
            s += fn("spi_transfer_buf", "r25:r24 tx (or 0), r23:r22 rx (or 0), r21:r20 "
                    "length") + [
                I("movw", "r30, r24", "Z: tx"), I("movw", "r26, r22", "X: rx"),
                f"1:{IND[2:]}cp      r20, r1", I("cpc", "r21, r1"), I("breq", "9f"),
                I("ldi", "r24, 0xFF"), I("mov", "r18, r30"), I("or", "r18, r31"),
                I("breq", "2f"), I("ld", "r24, Z+"),
                f"2:{IND[2:]}rcall   spi_transfer", I("mov", "r18, r26"),
                I("or", "r18, r27"), I("breq", "3f"), I("st", "X+, r24"),
                f"3:{IND[2:]}subi    r20, 1", I("sbci", "r21, 0"), I("rjmp", "1b"),
                f"9:{IND[2:]}ret"]
            if irq:
                s += isr("SPI_STC_vect", ub("spi_isr"), com="a transfer is complete")
        else:
            s += isr("SPI_STC_vect", ld("r24", "SPDR", "r24: the byte that came in") +
                     ub("spi_isr") + [I("lds", "r24, spi_slave_next"),
                                      I("sts", f"{M('SPDR')}, r24")],
                     com="a byte came in; the next one to send goes into SPDR at once",
                     keep="; r24 = the byte")
        return hdr, end(s)

    # â”€â”€ i2c â”€â”€
    def i2c(self, per="i2c"):
        if self.tiny:
            return self.i2c_usi(self.c["i2c"])
        rules = _i2c_rules(0 if per == "i2c" else 1, cg.is_pb(self.c))
        i = self.c[per]
        h, c = self.i2c_slave(i) if i["role"] == "slave" else self.i2c_master(i)
        return _rename(h, rules), _rename(c, rules)

    def i2c1(self):
        return self.i2c("i2c1")

    def i2c_master(self, i):
        twbr, ps, real = cg.twi_divider(self.f, i["freq"]) or (255, 3, 0)
        what = f"I2C (TWI) master, SCL {cg.fmt_hz(real)} (TWBR = {twbr}, prescaler {4 ** ps})"
        asm = ["#define I2C_OK          0", "#define I2C_ERR_START   1   /* no start condition */",
               "#define I2C_ERR_NACK    2   /* the slave did not answer (NACK) */",
               "#define I2C_ERR_TIMEOUT 3   /* the bus hangs */"]
        ch = ["void i2c_init(void);",
              "/* start (or repeated start) and address; read = 1 for reading */",
              "uint8_t i2c_start(uint8_t address, uint8_t read);",
              "uint8_t i2c_write(uint8_t data);",
              "/* ack = 1: more bytes follow, 0: the last byte */",
              "uint8_t i2c_read(uint8_t ack);", "void i2c_stop(void);", "",
              "/* whole transfers (7-bit addresses) */",
              "uint8_t i2c_probe(uint8_t address);",
              "uint8_t i2c_write_to(uint8_t address, const uint8_t *data, uint16_t len);",
              "uint8_t i2c_read_from(uint8_t address, uint8_t *data, uint16_t len);",
              "uint8_t i2c_write_reg(uint8_t address, uint8_t reg, const uint8_t *data, "
              "uint16_t len);",
              "uint8_t i2c_read_reg(uint8_t address, uint8_t reg, uint8_t *data, uint16_t len);"]
        hdr = header("i2c.h", what, asm, ch)
        s = source("i2c.S", what, ["<util/twi.h>", '"i2c.h"'])
        status = [I("lds", f"r24, {M('TWSR')}"), I("andi", "r24, 0xF8", "the status")]
        go = lambda bits: [I("ldi", f"r24, {bits}"), I("sts", f"{M('TWCR')}, r24")]  # noqa: E731
        if i["timeout"]:
            s += ["", "/* waits for TWINT; carry set: timeout (about 10 ms and more). Changes "
                  "r18, r19, r25 */", "i2c_wait:", I("ldi", "r18, lo8(20000)"),
                  I("ldi", "r19, hi8(20000)")]
            s += [f"1:{IND[2:]}lds     r25, {M('TWCR')}", I("sbrc", "r25, TWINT"),
                  I("rjmp", "2f"), I("subi", "r18, 1"), I("sbci", "r19, 0"), I("brne", "1b"),
                  I("sec"), I("ret"), f"2:{IND[2:]}clc", I("ret")]
        else:
            s += ["", "/* waits for TWINT (carry cleared). Changes r25 */", "i2c_wait:"] + \
                wait_set("TWCR", "TWINT") + [I("clc"), I("ret")]
        s += fn("i2c_init") + [f"{IND}/* the pins are set up in gpio_init() */"]
        s += st("TWSR", _bv((["TWPS0"] if ps & 1 else []) + (["TWPS1"] if ps & 2 else [])))
        s += st("TWBR", twbr) + st("TWCR", "_BV(TWEN)") + ub("init") + [I("ret")]
        s += fn("i2c_start", "r24 address, r22 read (0 / 1) -> r24 I2C_OK or an error; "
                "changes r18-r20, r24, r25") + [
            I("lsl", "r24"), I("tst", "r22"), I("breq", "1f"), I("ori", "r24, 1"),
            f"1:{IND[2:]}mov     r20, r24", ] + go("_BV(TWINT) | _BV(TWSTA) | _BV(TWEN)") + [
            I("rcall", "i2c_wait"), I("brcs", "8f")] + status + [
            I("cpi", "r24, TW_START"), I("breq", "2f"), I("cpi", "r24, TW_REP_START"),
            I("breq", "2f"), I("ldi", "r24, I2C_ERR_START"), I("ret"),
            f"2:{IND[2:]}sts     {M('TWDR')}, r20"] + go("_BV(TWINT) | _BV(TWEN)") + [
            I("rcall", "i2c_wait"), I("brcs", "8f")] + status + [
            I("cpi", "r24, TW_MT_SLA_ACK"), I("breq", "3f"), I("cpi", "r24, TW_MR_SLA_ACK"),
            I("breq", "3f"), I("ldi", "r24, I2C_ERR_NACK"), I("ret"),
            f"3:{IND[2:]}ldi     r24, I2C_OK", I("ret"),
            f"8:{IND[2:]}ldi     r24, I2C_ERR_TIMEOUT", I("ret")]
        s += fn("i2c_write", "r24 data -> r24 I2C_OK or an error; changes r18, r19, r24, "
                "r25") + [I("sts", f"{M('TWDR')}, r24")] + go("_BV(TWINT) | _BV(TWEN)") + [
            I("rcall", "i2c_wait"), I("brcs", "8f")] + status + [
            I("cpi", "r24, TW_MT_DATA_ACK"), I("ldi", "r24, I2C_OK"), I("breq", "1f"),
            I("ldi", "r24, I2C_ERR_NACK"), f"1:{IND[2:]}ret",
            f"8:{IND[2:]}ldi     r24, I2C_ERR_TIMEOUT", I("ret")]
        s += fn("i2c_read", "r24 ack (1: more bytes follow) -> r24 the byte; changes r18, r19, "
                "r24, r25") + [
            I("ldi", "r25, _BV(TWINT) | _BV(TWEN)"), I("tst", "r24"), I("breq", "1f"),
            I("ori", "r25, _BV(TWEA)"), f"1:{IND[2:]}sts     {M('TWCR')}, r25",
            I("rcall", "i2c_wait")] + ld("r24", "TWDR") + [I("ret")]
        s += fn("i2c_stop", "changes r18, r19, r24") + \
            go("_BV(TWINT) | _BV(TWSTO) | _BV(TWEN)") + [
            I("ldi", "r18, lo8(20000)"), I("ldi", "r19, hi8(20000)"),
            f"1:{IND[2:]}lds     r24, {M('TWCR')}", I("sbrs", "r24, TWSTO"), I("ret"),
            I("subi", "r18, 1"), I("sbci", "r19, 0"), I("brne", "1b"), I("ret")]
        s += self.i2c_whole()
        return hdr, end(s)

    I2C_ASM = ["#define I2C_OK          0", "#define I2C_ERR_START   1   /* no start condition */",
               "#define I2C_ERR_NACK    2   /* the slave did not answer (NACK) */",
               "#define I2C_ERR_TIMEOUT 3   /* the bus hangs */"]
    I2C_CH = ["void i2c_init(void);",
              "/* start (or repeated start) and address; read = 1 for reading */",
              "uint8_t i2c_start(uint8_t address, uint8_t read);",
              "uint8_t i2c_write(uint8_t data);",
              "/* ack = 1: more bytes follow, 0: the last byte */",
              "uint8_t i2c_read(uint8_t ack);", "void i2c_stop(void);", "",
              "/* whole transfers (7-bit addresses) */",
              "uint8_t i2c_probe(uint8_t address);",
              "uint8_t i2c_write_to(uint8_t address, const uint8_t *data, uint16_t len);",
              "uint8_t i2c_read_from(uint8_t address, uint8_t *data, uint16_t len);",
              "uint8_t i2c_write_reg(uint8_t address, uint8_t reg, const uint8_t *data, "
              "uint16_t len);",
              "uint8_t i2c_read_reg(uint8_t address, uint8_t reg, uint8_t *data, uint16_t len);"]

    def i2c_whole(self):
        """The whole transfers on top of i2c_start / write / read / stop (which keep X, Z,
        r21 and r23)."""
        s = []
        s += ["", "/* the rest of the whole transfers: X = data, Z = length, r24 = the result "
              "so far */", ".Lwrite_loop:",
              f"1:{IND[2:]}cpi     r24, I2C_OK", I("brne", ".Lstop_ret"), I("cp", "r30, r1"),
              I("cpc", "r31, r1"), I("breq", ".Lstop_ret"), I("sbiw", "r30, 1"),
              I("ld", "r24, X+"), I("rcall", "i2c_write"), I("rjmp", "1b"),
              ".Lread_loop:", I("cpi", "r24, I2C_OK"), I("brne", ".Lstop_ret"),
              f"1:{IND[2:]}cp      r30, r1", I("cpc", "r31, r1"), I("breq", "3f"),
              I("sbiw", "r30, 1", "zero: the last byte (NACK)"), I("ldi", "r24, 0"),
              I("breq", "2f"), I("ldi", "r24, 1"), f"2:{IND[2:]}rcall   i2c_read",
              I("st", "X+, r24"), I("rjmp", "1b"), f"3:{IND[2:]}ldi     r24, I2C_OK",
              ".Lstop_ret:", I("push", "r24"), I("rcall", "i2c_stop"), I("pop", "r24"),
              I("ret")]
        s += fn("i2c_probe", "r24 address -> r24 I2C_OK when a slave answers") + [
            I("ldi", "r22, 0"), I("rcall", "i2c_start"), I("rjmp", ".Lstop_ret")]
        s += fn("i2c_write_to", "r24 address, r23:r22 data, r21:r20 length -> r24 result") + [
            I("movw", "r26, r22"), I("movw", "r30, r20"), I("ldi", "r22, 0"),
            I("rcall", "i2c_start"), I("rjmp", ".Lwrite_loop")]
        s += fn("i2c_read_from", "r24 address, r23:r22 data, r21:r20 length -> r24 result") + [
            I("movw", "r26, r22"), I("movw", "r30, r20"), I("ldi", "r22, 1"),
            I("rcall", "i2c_start"), I("rjmp", ".Lread_loop")]
        s += fn("i2c_write_reg", "r24 address, r22 register, r21:r20 data, r19:r18 length -> "
                "r24 result") + [
            I("movw", "r26, r20"), I("movw", "r30, r18"), I("mov", "r23, r22"),
            I("ldi", "r22, 0"), I("rcall", "i2c_start"), I("cpi", "r24, I2C_OK"),
            I("brne", ".Lstop_ret"), I("mov", "r24, r23"), I("rcall", "i2c_write"),
            I("rjmp", ".Lwrite_loop")]
        s += fn("i2c_read_reg", "r24 address, r22 register, r21:r20 data, r19:r18 length -> "
                "r24 result") + [
            I("movw", "r26, r20"), I("movw", "r30, r18"), I("mov", "r21, r24"),
            I("mov", "r23, r22"), I("ldi", "r22, 0"), I("rcall", "i2c_start"),
            I("cpi", "r24, I2C_OK"), I("brne", ".Lstop_ret"), I("mov", "r24, r23"),
            I("rcall", "i2c_write"), I("cpi", "r24, I2C_OK"), I("brne", ".Lstop_ret"),
            I("mov", "r24, r21"), I("ldi", "r22, 1", "repeated start"), I("rcall", "i2c_start"),
            I("rjmp", ".Lread_loop")]
        return s

    def i2c_usi(self, i):
        """I2C master on the USI (two-wire mode, clock from software)."""
        sda, scl = cg.func_pin(self.c, "sda"), cg.func_pin(self.c, "scl")
        lo, hi, real = cg.usi_i2c_delays(self.f, i["freq"])
        what = f"I2C master on the USI, SCL about {cg.fmt_hz(real)} (SDA {sda}, SCL {scl})"
        hdr = header("i2c.h", what, self.I2C_ASM, self.I2C_CH)
        s = source("i2c.S", what, ['"i2c.h"'])
        io = lambda r: f"_SFR_IO_ADDR({r})"         # noqa: E731
        s[-1:-1] = [f"#define I2C_PORT  PORT{sda[1]}", f"#define I2C_DDR   DDR{sda[1]}",
                    f"#define I2C_PIN   PIN{sda[1]}", f"#define I2C_SDA   {sda}",
                    f"#define I2C_SCL   {scl}",
                    "#define I2C_USICR     (_BV(USIWM1) | _BV(USICS1) | _BV(USICLK))",
                    "#define I2C_USISR_8   (_BV(USISIF) | _BV(USIOIF) | _BV(USIPF) | _BV(USIDC))",
                    "#define I2C_USISR_1   (I2C_USISR_8 | (0x0E << USICNT0))",
                    "#define I2C_LOOPS     20000", ""]
        s += bss([("i2c_failed", 1, False)])

        def delay(name, n):
            n = max(0, n - 7)                       # rcall + ret
            out = ["", f"/* about {n + 7} cycles; changes r18, r19 */", f"{name}:"]
            if n < 12:
                return out + [I("ret")]
            outer = -(-n // 768)
            inner = max(1, min(255, round((n / outer - 3) / 3)))
            return out + [I("ldi", f"r18, {outer}"), f"1:{IND[2:]}ldi     r19, {inner}",
                          f"2:{IND[2:]}dec     r19", I("brne", "2b"), I("dec", "r18"),
                          I("brne", "1b"), I("ret")]
        s += delay("i2c_delay_low", lo) + delay("i2c_delay_high", hi)
        s += ["", "/* waits while a slave holds SCL low (clock stretching); changes r18, r19 */",
              "i2c_scl_wait:"]
        if i["timeout"]:
            s += [I("ldi", "r18, lo8(I2C_LOOPS)"), I("ldi", "r19, hi8(I2C_LOOPS)"),
                  f"1:{IND[2:]}sbic    {io('I2C_PIN')}, I2C_SCL", I("ret"),
                  I("subi", "r18, 1"), I("sbci", "r19, 0"), I("brne", "1b"),
                  I("ldi", "r18, 1"), I("sts", "i2c_failed, r18", "the bus hangs"), I("ret")]
        else:
            s += [f"1:{IND[2:]}sbis    {io('I2C_PIN')}, I2C_SCL", I("rjmp", "1b"), I("ret")]
        s += ["", "/* clocks 8 or 1 bits through USIDR: r24 the USISR value -> r24 what came "
              "in; changes r18, r19, r25 */", "i2c_transfer:", I("sts", f"{M('USISR')}, r24"),
              I("ldi", "r25, I2C_USICR | _BV(USITC)"),
              f"5:{IND[2:]}rcall   i2c_delay_low", I("sts", f"{M('USICR')}, r25", "SCL high"),
              I("rcall", "i2c_scl_wait"), I("rcall", "i2c_delay_high"),
              I("sts", f"{M('USICR')}, r25", "SCL low"), I("lds", "r24, i2c_failed"),
              I("tst", "r24"), I("brne", "6f")] + ld("r24", "USISR") + [
              I("sbrs", "r24, USIOIF"), I("rjmp", "5b"),
              f"6:{IND[2:]}rcall   i2c_delay_low"] + ld("r24", "USIDR") + [
              I("ldi", "r25, 0xFF"), I("sts", f"{M('USIDR')}, r25", "SDA released"),
              I("sbi", f"{io('I2C_DDR')}, I2C_SDA"), I("ret")]
        s += fn("i2c_init") + [f"{IND}/* the pins are set up in gpio_init(): outputs, high "
                               "(released) */"]
        s += st("USIDR", "0xFF") + st("USICR", "I2C_USICR") + st("USISR", "I2C_USISR_8") + \
            ub("init") + [I("ret")]
        s += fn("i2c_start", "r24 address, r22 read (0 / 1) -> r24 I2C_OK or an error; "
                "changes r18-r20, r24, r25") + [
            I("sts", "i2c_failed, r1"), I("lsl", "r24"), I("tst", "r22"), I("breq", "1f"),
            I("ori", "r24, 1"), f"1:{IND[2:]}mov     r20, r24",
            I("sbi", f"{io('I2C_PORT')}, I2C_SCL", "SCL released"), I("rcall", "i2c_scl_wait"),
            I("lds", "r24, i2c_failed"), I("tst", "r24"), I("brne", "8f"),
            I("rcall", "i2c_delay_low"), I("sbis", f"{io('I2C_PIN')}, I2C_SDA"),
            I("rjmp", "9f", "SDA held low"),
            I("cbi", f"{io('I2C_PORT')}, I2C_SDA", "start: SDA low while SCL is high"),
            I("rcall", "i2c_delay_high"), I("cbi", f"{io('I2C_PORT')}, I2C_SCL"),
            I("sbi", f"{io('I2C_PORT')}, I2C_SDA"), I("mov", "r24, r20"),
            I("rjmp", "i2c_write"),
            f"8:{IND[2:]}ldi     r24, I2C_ERR_TIMEOUT", I("ret"),
            f"9:{IND[2:]}ldi     r24, I2C_ERR_START", I("ret")]
        s += fn("i2c_write", "r24 data -> r24 I2C_OK or an error; changes r18, r19, r24, "
                "r25") + [
            I("cbi", f"{io('I2C_PORT')}, I2C_SCL"), I("sts", f"{M('USIDR')}, r24"),
            I("ldi", "r24, I2C_USISR_8"), I("rcall", "i2c_transfer"),
            I("cbi", f"{io('I2C_DDR')}, I2C_SDA", "SDA input for the ACK"),
            I("ldi", "r24, I2C_USISR_1"), I("rcall", "i2c_transfer"),
            I("lds", "r25, i2c_failed"), I("tst", "r25"), I("brne", "8f"),
            I("andi", "r24, 0x01", "0: ACK = I2C_OK"), I("breq", "1f"),
            I("ldi", "r24, I2C_ERR_NACK"), f"1:{IND[2:]}ret",
            f"8:{IND[2:]}ldi     r24, I2C_ERR_TIMEOUT", I("ret")]
        s += fn("i2c_read", "r24 ack (1: more bytes follow) -> r24 the byte; changes r18-r20, "
                "r22, r24, r25") + [
            I("mov", "r20, r24"), I("cbi", f"{io('I2C_DDR')}, I2C_SDA", "SDA input"),
            I("ldi", "r24, I2C_USISR_8"), I("rcall", "i2c_transfer"), I("mov", "r22, r24"),
            I("ldi", "r24, 0xFF", "NACK: released"), I("tst", "r20"), I("breq", "1f"),
            I("ldi", "r24, 0x00", "ACK: SDA low"), f"1:{IND[2:]}sts     {M('USIDR')}, r24",
            I("ldi", "r24, I2C_USISR_1"), I("rcall", "i2c_transfer"), I("mov", "r24, r22"),
            I("ret")]
        s += fn("i2c_stop", "changes r18, r19") + [
            I("cbi", f"{io('I2C_PORT')}, I2C_SDA", "SDA low"),
            I("sbi", f"{io('I2C_PORT')}, I2C_SCL", "SCL released"), I("rcall", "i2c_scl_wait"),
            I("rcall", "i2c_delay_high"),
            I("sbi", f"{io('I2C_PORT')}, I2C_SDA", "stop: SDA high while SCL is high"),
            I("rcall", "i2c_delay_low"), I("ret")]
        s += self.i2c_whole()
        return hdr, end(s)

    def i2c_slave(self, i):
        what = f"I2C (TWI) slave at address 0x{int(i['address']):02X}" + \
            (", general call too" if i["gcall"] else "")
        asm = [f"#define I2C_ADDRESS 0x{int(i['address']):02X}",
               f"#define I2C_BUF_SIZE {int(i['buf'])}"]
        ch = ["void i2c_init(void);",
              "/* bytes the master wrote; i2c_rx_count is set at its stop condition */",
              "extern volatile uint8_t i2c_rx[I2C_BUF_SIZE];",
              "extern volatile uint8_t i2c_rx_count;",
              "/* bytes the master reads, from index 0 at each read */",
              "extern volatile uint8_t i2c_tx[I2C_BUF_SIZE];"]
        hdr = header("i2c.h", what, asm, ch)
        s = source("i2c.S", what, ["<util/twi.h>", '"i2c.h"'])
        s[-1:-1] = ["#define TWCR_ACK (_BV(TWINT) | _BV(TWEA) | _BV(TWEN) | _BV(TWIE))", ""]
        s += bss([("i2c_rx", "I2C_BUF_SIZE", True), ("i2c_rx_count", 1, True),
                  ("i2c_tx", "I2C_BUF_SIZE", True), ("rx_n", 1, False), ("tx_n", 1, False)])
        s += fn("i2c_init") + [f"{IND}/* the pins are set up in gpio_init() */"]
        s += st("TWAR", "(I2C_ADDRESS << 1)" + (" | _BV(TWGCE)" if i["gcall"] else ""))
        s += st("TWCR", "TWCR_ACK") + ub("init") + [I("ret")]
        cases = [("TW_SR_SLA_ACK", "4f"), ("TW_SR_GCALL_ACK", "4f"),
                 ("TW_SR_ARB_LOST_SLA_ACK", "4f"), ("TW_SR_ARB_LOST_GCALL_ACK", "4f"),
                 ("TW_SR_DATA_ACK", "5f"), ("TW_SR_GCALL_DATA_ACK", "5f"), ("TW_SR_STOP", "6f"),
                 ("TW_ST_SLA_ACK", "7f"), ("TW_ST_ARB_LOST_SLA_ACK", "7f"),
                 ("TW_ST_DATA_ACK", "8f"), ("TW_BUS_ERROR", "3f")]
        body = [I("lds", f"r24, {M('TWSR')}"), I("andi", "r24, 0xF8", "the status")]
        for k, lab in cases:
            body += [I("cpi", f"r24, {k}"), I("breq", lab)]
        body += [I("rjmp", "1f"),
                 f"3:{IND[2:]}ldi     r24, _BV(TWSTO) | TWCR_ACK", I("sts", f"{M('TWCR')}, r24",
                                                                    "bus error"),
                 I("rjmp", "2f"),
                 f"4:{IND[2:]}sts     rx_n, r1", I("rjmp", "1f", "the master starts writing"),
                 f"5:{IND[2:]}lds     r25, rx_n", I("cpi", "r25, I2C_BUF_SIZE"),
                 I("brsh", "1f")] + z_index("i2c_rx", "r25") + ld("r24", "TWDR") + [
                 I("st", "Z, r24"), I("inc", "r25"), I("sts", "rx_n, r25"), I("rjmp", "1f"),
                 f"6:{IND[2:]}lds     r24, rx_n", I("sts", "i2c_rx_count, r24",
                                                    "stop: the bytes are complete")] + \
            ub("i2c_received") + [I("rjmp", "1f"),
                                  f"7:{IND[2:]}sts     tx_n, r1", "8:"] + ub("i2c_transmit") + [
                 I("lds", "r25, tx_n"), I("ldi", "r24, 0xFF"), I("cpi", "r25, I2C_BUF_SIZE"),
                 I("brsh", "9f")] + z_index("i2c_tx", "r25") + [
                 I("ld", "r24, Z"), f"9:{IND[2:]}sts     {M('TWDR')}, r24", I("inc", "r25"),
                 I("sts", "tx_n, r25"),
                 f"1:{IND[2:]}ldi     r24, TWCR_ACK", I("sts", f"{M('TWCR')}, r24"), "2:"]
        s += isr("TWI_vect", body, com="each step of the bus")
        return hdr, end(s)

    # â”€â”€ timers â”€â”€
    def timer(self):
        ch, asm, fns, isrs, calls, data = [], [], [], [], [], []
        for n in cg.timers(self.c):
            if not cg.used(self.c, f"timer{n}"):
                continue
            calls.append(n)
            a, c_, b, irq, d = self.one_timer(n)
            asm += a
            ch += c_
            fns += b
            isrs += irq
            data += d
        what = "Timers: " + ", ".join(f"Timer{n}" for n in calls)
        hdr = header("timer.h", what, asm, ch + ["void timer_init(void);"])
        s = source("timer.S", what, ['"timer.h"'])
        if data:
            s += bss(data)
        s += fns + isrs + fn("timer_init") + [I("rcall", f"timer{n}_init")
                                              for n in calls] + [I("ret")]
        return hdr, end(s)

    def timsk_asm(self, n, flags, msk, cap):
        if not self.tiny:
            return st(f"TIFR{n}", _bv(flags)) + st(f"TIMSK{n}", _bv(msk))
        allb = [f"TOIE{n}", f"OCIE{n}A", f"OCIE{n}B"] + ([f"ICIE{n}"] if cap else [])
        return st("TIFR", _bv(flags)) + rmw("TIMSK", allb, msk,
                                            com="TIMSK holds both timers' bits")

    def one_timer(self, n):
        if cg.tkind(self.c, n) == "x5t1":
            return self.one_timer_x5_asm(n)
        if cg.tkind(self.c, n) == "u4t4":
            return self.one_timer_u4_asm(n)
        t = self.c[f"timer{n}"]
        chc = "c" in cg.timer_channels(self.c, n)    # ATmega32U4 Timer1: OC1C
        m = cg.timer_mode(self.c, n)
        wgm = m[2]
        top, src = cg.timer_top(self.c, n)
        tf = cg.funcs_of(self.c, f"timer{n}")
        cs = cg.timer_cs(self.c, n)
        r16 = cg.is16(n)
        a_bits = ([f"WGM{n}0"] if wgm & 1 else []) + ([f"WGM{n}1"] if wgm & 2 else [])
        b_bits = ([f"WGM{n}2"] if wgm & 4 else []) + ([f"WGM{n}3"] if r16 and wgm & 8 else [])
        outs = []
        for ch in cg.timer_channels(self.c, n):
            if f"oc{n}{ch}" in tf:
                om = cg.out_mode(self.c, n, ch)
                v = cg.OUT_MODES[om][1]
                C = ch.upper()
                a_bits += ([f"COM{n}{C}0"] if v & 1 else []) + ([f"COM{n}{C}1"] if v & 2 else [])
                outs.append(f"OC{n}{C} at {self.where(tf[f'oc{n}{ch}'])}: "
                            f"{cg.OUT_MODES[om][0]}")
        if r16 and (f"icp{n}" in tf or t["irq_capt"]):
            b_bits += ([f"ICES{n}"] if t["capt_edge"] == "rising" else []) + \
                ([f"ICNC{n}"] if t["capt_noise"] else [])
        cs_bits = [f"CS{n}{i}" for i in range(3) if cs & (1 << i)]
        tick_src = None
        if t["ticks"]:
            tick_src = ("capt" if src == "icr" else "compa") if m[4] == "ctc" else "ovf"
        irq = {"ovf": t["irq_ovf"] or tick_src == "ovf",
               "compa": t["irq_a"] or tick_src == "compa",
               "compb": t["irq_b"],
               "capt": r16 and (tick_src == "capt" or (t["irq_capt"] and src != "icr"))}
        irq_c = chc and t.get("irq_c")
        msk = ([f"TOIE{n}"] if irq["ovf"] else []) + ([f"OCIE{n}A"] if irq["compa"] else []) + \
            ([f"OCIE{n}B"] if irq["compb"] else []) + ([f"OCIE{n}C"] if irq_c else []) + \
            ([f"ICIE{n}"] if irq["capt"] else [])
        info = cg.timer_info(self.c, n, self.f)
        clk_txt = dict((v, x) for v, x, _ in cg.timer_clocks(n, self.c))[t["clock"]]
        if n == 2 and t["async"]:
            clk_txt = "32.768 kHz crystal / " + t["clock"]
        typ = "uint16_t" if r16 else "uint8_t"
        ch = [f"/* Timer{n}: {m[1]}, {clk_txt}", f"   {info} */",
              f"void timer{n}_init(void);", f"void timer{n}_start(void);",
              f"void timer{n}_stop(void);", f"void timer{n}_set_a({typ} v);",
              f"void timer{n}_set_b({typ} v);"] + \
            ([f"void timer{n}_set_c({typ} v);"] if chc else [])
        if r16 and src == "icr":
            ch.append(f"void timer{n}_set_top(uint16_t v);")
        asm, data = [], []
        if tick_src:
            f, _ = cg.timer_period(self.c, n, self.f)
            ch += ["/* counts the timer cycles" + (f": one tick = {cg.fmt_s(1 / f)}" if f else "") +
                   " */", f"uint32_t timer{n}_ticks(void);"]
            if f and abs(f - round(f)) < 1e-9:
                asm += num_define(f"TIMER{n}_TICK_HZ", int(round(f)))
            data.append((f"timer{n}_tick_count", 4, False))
        if r16 and irq["capt"] and tick_src != "capt":
            ch += [f"/* ICR{n} at the last capture */",
                   f"extern volatile uint16_t timer{n}_capture;"]
            data.append((f"timer{n}_capture", 2, True))
        ch.append("")
        flags = [f"TOV{n}", f"OCF{n}A", f"OCF{n}B"] + ([f"OCF{n}C"] if chc else []) + \
            ([f"ICF{n}"] if r16 else [])
        reg = (lambda r, v, com="": st16(r, v, com)) if r16 else \
            (lambda r, v, com="": st(r, v, com=com))
        s = [""] + [f"/* Timer{n}: {m[1]}, {clk_txt}: {info} */"] + [f"/* {o} */" for o in outs]
        s += fn(f"timer{n}_init")[1:] + st(f"TCCR{n}B", 0, com="stopped while it is set up")
        if n == 2 and t["async"]:
            s += st("ASSR", "_BV(AS2)", com="clock: the 32.768 kHz crystal at TOSC1 / TOSC2")
        s += reg(f"TCNT{n}", 0)
        if src == "ocra":
            s += reg(f"OCR{n}A", top, "TOP")
        elif f"oc{n}a" in tf or t["irq_a"]:
            s += reg(f"OCR{n}A", int(t["oca"]))
        if src == "icr":
            s += reg(f"ICR{n}", top, "TOP")
        if f"oc{n}b" in tf or t["irq_b"]:
            s += reg(f"OCR{n}B", int(t["ocb"]))
        if chc and (f"oc{n}c" in tf or irq_c):
            s += reg(f"OCR{n}C", int(t.get("occ", 0)))
        s += st(f"TCCR{n}A", _bv(a_bits))
        if n == 2 and t["async"]:
            s += st("TCCR2B", _bv(b_bits)) + [
                f"1:{IND[2:]}lds     r24, {M('ASSR')}",
                I("andi", "r24, _BV(TCN2UB) | _BV(OCR2AUB) | _BV(OCR2BUB) | _BV(TCR2AUB) | "
                  "_BV(TCR2BUB)"), I("brne", "1b", "the registers reached the async clock")]
        s += self.timsk_asm(n, flags, msk, r16)
        if t["start"]:
            s.append(I("rcall", f"timer{n}_start"))
        s += ub(f"timer{n}_init") + [I("ret")]
        s += fn(f"timer{n}_start") + st(f"TCCR{n}B", _bv(b_bits + cs_bits)) + [I("ret")]
        s += fn(f"timer{n}_stop") + st(f"TCCR{n}B", _bv(b_bits)) + [I("ret")]
        for name, r in (("set_a", f"OCR{n}A"), ("set_b", f"OCR{n}B")) + \
                ((("set_c", f"OCR{n}C"),) if chc else ()) + \
                ((("set_top", f"ICR{n}"),) if r16 and src == "icr" else ()):
            if r16:
                s += fn(f"timer{n}_{name}", "r25:r24") + [
                    I("sts", f"{M(r + 'H')}, r25", "the high byte first"),
                    I("sts", f"{M(r + 'L')}, r24"), I("ret")]
            else:
                s += fn(f"timer{n}_{name}", "r24") + [I("sts", f"{M(r)}, r24"), I("ret")]
        cnt = f"timer{n}_tick_count"
        if tick_src:
            s += fn(f"timer{n}_ticks", "r25..r22") + [
                I("in", "r18, _SFR_IO_ADDR(SREG)"), I("cli"), I("lds", f"r22, {cnt}"),
                I("lds", f"r23, {cnt}+1"), I("lds", f"r24, {cnt}+2"), I("lds", f"r25, {cnt}+3"),
                I("out", "_SFR_IO_ADDR(SREG), r18"), I("ret")]
        tick = [I("lds", f"r24, {cnt}"), I("lds", f"r25, {cnt}+1"), I("lds", f"r30, {cnt}+2"),
                I("lds", f"r31, {cnt}+3"), I("adiw", "r24, 1", "one tick more"),
                I("adc", "r30, r1"), I("adc", "r31, r1"), I("sts", f"{cnt}, r24"),
                I("sts", f"{cnt}+1, r25"), I("sts", f"{cnt}+2, r30"), I("sts", f"{cnt}+3, r31")]
        irqs = []
        if irq["ovf"]:
            irqs += isr(f"TIMER{n}_OVF_vect", (tick if tick_src == "ovf" else []) +
                        ub(f"timer{n}_ovf"))
        if irq["compa"]:
            irqs += isr(f"TIMER{n}_COMPA_vect", (tick if tick_src == "compa" else []) +
                        ub(f"timer{n}_compa"))
        if irq["compb"]:
            irqs += isr(f"TIMER{n}_COMPB_vect", ub(f"timer{n}_compb"))
        if irq_c:
            irqs += isr(f"TIMER{n}_COMPC_vect", ub(f"timer{n}_compc"))
        if irq["capt"]:
            irqs += isr(f"TIMER{n}_CAPT_vect", (tick if tick_src == "capt" else [
                I("lds", f"r24, {M(f'ICR{n}L')}", "the low byte first"),
                I("lds", f"r25, {M(f'ICR{n}H')}"), I("sts", f"timer{n}_capture, r24"),
                I("sts", f"timer{n}_capture+1, r25")]) + ub(f"timer{n}_capt"))
        return asm, ch, s, irqs, data

    def one_timer_u4_asm(self, n=4):
        """Timer4 of the ATmega32U4 (10 bit through TC4H, TOP OCR4C, PLL clock, OC4A / OC4B /
        OC4D with inverted outputs and dead time)."""
        t = self.c[f"timer{n}"]
        p = self.u4t4_plan(n)
        m, top = p["m"], p["top"]
        info = cg.timer_info(self.c, n, self.f)
        clk_txt = p["clk_txt"]
        ch = [f"/* Timer4: {m[1]}, {clk_txt}", f"   {info} */",
              "void timer4_init(void);", "void timer4_start(void);", "void timer4_stop(void);",
              "/* 10 bit values (0 to 1023): TC4H takes the high bits first */",
              "void timer4_set_a(uint16_t v);", "void timer4_set_b(uint16_t v);",
              "void timer4_set_d(uint16_t v);", "void timer4_set_top(uint16_t v);"]
        asm, data = [], []
        cnt = "timer4_tick_count"
        if p["tick"]:
            f, _ = cg.timer_period(self.c, n, self.f)
            ch += ["/* counts the timer cycles" + (f": one tick = {cg.fmt_s(1 / f)}" if f else "") +
                   " */", "uint32_t timer4_ticks(void);"]
            if f and abs(f - round(f)) < 1e-9:
                asm += num_define("TIMER4_TICK_HZ", int(round(f)))
            data.append((cnt, 4, False))
        ch.append("")

        def r10(reg, v, com=""):
            return st("TC4H", v >> 8, com="the high bits first") + st(reg, v & 0xFF, com=com)
        s = [""] + [f"/* Timer4: {m[1]}, {clk_txt}: {info} */"] + [f"/* {o} */" for o in p["outs"]]
        s += fn("timer4_init")[1:] + st("TCCR4B", 0, com="stopped while it is set up")
        if p["pll"]:
            s += st("PLLFRQ", _bv(p["pllfrq"]), com=f"the timer's clock: PLL {p['plltxt']}") + \
                ld("r24", "PLLCSR") + [I("sbrc", "r24, PLOCK", "running (usb_init() starts it "
                                         "too)"), I("rjmp", "2f")] + \
                st("PLLCSR", _bv(p["pllcsr"])) + wait_set("PLLCSR", "PLOCK", com="locked") + \
                ["2:"]
        s += r10("TCNT4", 0) + r10("OCR4C", top, f"TOP = {top}")
        for c_ in ("a", "b", "d"):
            if p["set"][c_]:
                s += r10(f"OCR4{c_.upper()}", p["val"][c_])
        if p["dt"]:
            s += st("DT4", f"0x{p['dt']:02X}", com=f"dead time: {p['dt_n']} timer clocks at "
                    "each edge")
        s += st("TCCR4A", _bv(p["tccra"]))
        s += st("TCCR4C", _bv(p["tccrc"]), com="COM4xnS: copies of COM4A / COM4B" if any(
            b.endswith("S") for b in p["tccrc"]) else "")
        s += st("TCCR4D", _bv(p["tccrd"]))
        s += st("TIFR4", _bv(p["flags"])) + st("TIMSK4", _bv(p["msk"]))
        if t["start"]:
            s.append(I("rcall", "timer4_start"))
        s += ub("timer4_init") + [I("ret")]
        s += fn("timer4_start") + st("TCCR4B", _bv(p["cs"])) + [I("ret")]
        s += fn("timer4_stop") + st("TCCR4B", 0) + [I("ret")]
        for name, r in (("set_a", "OCR4A"), ("set_b", "OCR4B"), ("set_d", "OCR4D"),
                        ("set_top", "OCR4C")):
            s += fn(f"timer4_{name}", "r25:r24 (10 bit)") + [
                I("in", "r18, _SFR_IO_ADDR(SREG)"), I("cli"),
                I("sts", f"{M('TC4H')}, r25", "the high bits first"),
                I("sts", f"{M(r)}, r24"), I("out", "_SFR_IO_ADDR(SREG), r18"), I("ret")]
        if p["tick"]:
            s += fn("timer4_ticks", "r25..r22") + [
                I("in", "r18, _SFR_IO_ADDR(SREG)"), I("cli"), I("lds", f"r22, {cnt}"),
                I("lds", f"r23, {cnt}+1"), I("lds", f"r24, {cnt}+2"), I("lds", f"r25, {cnt}+3"),
                I("out", "_SFR_IO_ADDR(SREG), r18"), I("ret")]
        tick = [I("lds", f"r24, {cnt}"), I("lds", f"r25, {cnt}+1"), I("lds", f"r30, {cnt}+2"),
                I("lds", f"r31, {cnt}+3"), I("adiw", "r24, 1", "one tick more"),
                I("adc", "r30, r1"), I("adc", "r31, r1"), I("sts", f"{cnt}, r24"),
                I("sts", f"{cnt}+1, r25"), I("sts", f"{cnt}+2, r30"), I("sts", f"{cnt}+3, r31")]
        irqs = []
        if p["irq"]["ovf"]:
            irqs += isr("TIMER4_OVF_vect", (tick if p["tick"] else []) + ub("timer4_ovf"))
        for k, v in (("compa", "COMPA"), ("compb", "COMPB"), ("compd", "COMPD")):
            if p["irq"][k]:
                irqs += isr(f"TIMER4_{v}_vect", ub(f"timer4_{k}"))
        return asm, ch, s, irqs, data

    def one_timer_x5_asm(self, n=1):
        """Timer1 of the ATtiny25/45/85 (8 bit, TOP OCR1C, PLL clock)."""
        t = self.c[f"timer{n}"]
        p = self.x5t1_plan(n)
        m, top, src = p["m"], p["top"], p["src"]
        info = cg.timer_info(self.c, n, self.f)
        clk_txt = ("PLL 64 MHz" if p["pll"] else "clk") + f" / {t['clock']}"
        ch = [f"/* Timer1: {m[1]}, {clk_txt}", f"   {info} */",
              "void timer1_init(void);", "void timer1_start(void);", "void timer1_stop(void);",
              "void timer1_set_a(uint8_t v);", "void timer1_set_b(uint8_t v);"]
        if src == "ocrc":
            ch.append("void timer1_set_top(uint8_t v);")
        asm, data = [], []
        cnt = "timer1_tick_count"
        if p["tick"]:
            f, _ = cg.timer_period(self.c, n, self.f)
            ch += ["/* counts the timer cycles" + (f": one tick = {cg.fmt_s(1 / f)}" if f else "") +
                   " */", "uint32_t timer1_ticks(void);"]
            if f and abs(f - round(f)) < 1e-9:
                asm += num_define("TIMER1_TICK_HZ", int(round(f)))
            data.append((cnt, 4, False))
        ch.append("")
        s = [""] + [f"/* Timer1: {m[1]}, {clk_txt}: {info} */"] + [f"/* {o} */" for o in p["outs"]]
        s += fn("timer1_init")[1:] + st("TCCR1", _bv(p["tccr"]), com="stopped while it is set up")
        if p["pll"]:
            s += st("PLLCSR", "_BV(PLLE)", com="the timer's clock: the PLL (64 MHz)") + \
                delay_cycles(p["pll_wait"], "100 us for the PLL") + \
                wait_set("PLLCSR", "PLOCK", com="locked") + \
                st("PLLCSR", "_BV(PLLE) | _BV(PCKE)")
        s += st("TCNT1", 0)
        if src == "ocrc":
            s += st("OCR1C", top, com="TOP")
        if p["set_a"]:
            s += st("OCR1A", p["oca"])
        if p["set_b"]:
            s += st("OCR1B", p["ocb"])
        s += rmw("GTCCR", ["PWM1B", "COM1B1", "COM1B0"], p["gtccr"], com="channel B")
        s += self.timsk_asm(n, ["TOV1", "OCF1A", "OCF1B"], p["msk"], False)
        if t["start"]:
            s.append(I("rcall", "timer1_start"))
        s += ub("timer1_init") + [I("ret")]
        s += fn("timer1_start") + st("TCCR1", _bv(p["tccr"] + p["cs"])) + [I("ret")]
        s += fn("timer1_stop") + st("TCCR1", _bv(p["tccr"])) + [I("ret")]
        for name, r in (("set_a", "OCR1A"), ("set_b", "OCR1B")) + \
                ((("set_top", "OCR1C"),) if src == "ocrc" else ()):
            s += fn(f"timer1_{name}", "r24") + [I("sts", f"{M(r)}, r24"), I("ret")]
        if p["tick"]:
            s += fn("timer1_ticks", "r25..r22") + [
                I("in", "r18, _SFR_IO_ADDR(SREG)"), I("cli"), I("lds", f"r22, {cnt}"),
                I("lds", f"r23, {cnt}+1"), I("lds", f"r24, {cnt}+2"), I("lds", f"r25, {cnt}+3"),
                I("out", "_SFR_IO_ADDR(SREG), r18"), I("ret")]
        tick = [I("lds", f"r24, {cnt}"), I("lds", f"r25, {cnt}+1"), I("lds", f"r30, {cnt}+2"),
                I("lds", f"r31, {cnt}+3"), I("adiw", "r24, 1", "one tick more"),
                I("adc", "r30, r1"), I("adc", "r31, r1"), I("sts", f"{cnt}, r24"),
                I("sts", f"{cnt}+1, r25"), I("sts", f"{cnt}+2, r30"), I("sts", f"{cnt}+3, r31")]
        irqs = []
        if p["irq"]["ovf"]:
            irqs += isr("TIMER1_OVF_vect", (tick if p["tick"] == "ovf" else []) +
                        ub("timer1_ovf"))
        if p["irq"]["compa"]:
            irqs += isr("TIMER1_COMPA_vect", (tick if p["tick"] == "compa" else []) +
                        ub("timer1_compa"))
        if p["irq"]["compb"]:
            irqs += isr("TIMER1_COMPB_vect", ub("timer1_compb"))
        return asm, ch, s, irqs, data

    # â”€â”€ adc â”€â”€
    def adc(self):
        a = self.c["adc"]
        chans = cg.adc_channels(self.c)
        ref = cg.ADC_REF_BITS[self.fam][a["ref"]]
        vref = cg.adc_vref_mv(self.c)
        d = cg.adc_prescaler(self.f, a["prescaler"])
        ps = cg.ADC_DIVS.index(d) + 1
        ps_bits = [f"ADPS{i}" for i in range(3) if ps & (1 << i)]
        left = a["left"]
        typ = "uint8_t" if left else "uint16_t"
        what = f"ADC: reference {dict(cg.adc_refs(self.c))[a['ref']]}, clock F_CPU / {d} = " \
               f"{cg.fmt_hz(self.f / d)}" + (", 8 bit (ADLAR)" if left else "")
        asm = num_define("ADC_VREF_MV", vref) + \
            [f"#define ADC_ADMUX_REF ({_bv(ref + (['ADLAR'] if left else []))})"]
        asm += [f"#define ADC_CH_{nm.upper()} {mux}" for nm, mux in chans]
        ch = ["void adc_init(void);"]
        mode = a["mode"]
        if mode == "single":
            ch += ["/* starts a conversion and waits for it (channel: ADC_CH_x) */",
                   f"{typ} adc_read(uint8_t channel);"]
        elif mode == "scan":
            asm += [f"#define ADC_COUNT {len(chans)}"] + \
                [f"#define ADC_IDX_{nm.upper()} {i}" for i, (nm, _) in enumerate(chans)]
            ch += ["/* the newest result of each channel (index: ADC_IDX_x) */",
                   f"{typ} adc_get(uint8_t index);"]
        else:
            ch += ["/* the newest result and a flag that is set with it */",
                   f"extern volatile {typ} adc_last;", "extern volatile uint8_t adc_new;"]
        full = 256 if left else 1024
        ch += [f"/* raw value -> millivolts (reference {vref} mV) */",
               f"static inline uint16_t adc_millivolts({typ} raw) "
               f"{{ return (uint16_t)(((uint32_t)raw * ADC_VREF_MV) / {full}u); }}"]
        hdr = header("adc.h", what, asm, ch)
        s = source("adc.S", what, ['"adc.h"'])
        size = 1 if left else 2
        if mode == "scan":
            s += ["", f"{IND}.section .progmem.data,\"a\",@progbits   // the channels, in the "
                  "flash", "adc_mux:", I(".byte", ", ".join(str(m) for _, m in chans)),
                  f"{IND}.section .text"]
            s += bss([("adc_value", f"ADC_COUNT * {size}", False), ("adc_index", 1, False)])
        elif mode == "trigger":
            s += bss([("adc_last", size, True), ("adc_new", 1, True)])
        npins = 4 if self.fam == "x5" else 6
        didr = [f"ADC{m}D" for _, m in chans if m < npins] if a["didr"] else []
        didr2 = []
        if self.u4:                             # DIDR0: ADC0..7, DIDR2: ADC8..13
            nums = sorted(int(fid[3:]) for fid in cg.funcs_of(self.c, "adc"))
            didr = [f"ADC{n}D" for n in nums if n < 8] if a["didr"] else []
            didr2 = [f"ADC{n}D" for n in nums if n >= 8] if a["didr"] else []
        first = chans[0][1] if chans else 0
        read = ld("r24", "ADCH") if left else \
            ld("r24", "ADCL", "the low byte first") + ld("r25", "ADCH")
        start = set_bits("ADCSRA", "_BV(ADSC)")
        # ATmega32U4: MUX5 (ADC8..13) of the channel in r24 into ADCSRB (r18 used)
        mux5 = ld("r18", "ADCSRB") + [I("andi", "r18, lo8(~_BV(MUX5))"),
                                      I("sbrc", "r24, 5", "ADC8..13: MUX5"),
                                      I("ori", "r18, _BV(MUX5)"),
                                      I("sts", f"{M('ADCSRB')}, r18"),
                                      I("andi", "r24, 0x1F")] if self.u4 else []
        s += fn("adc_init")
        if didr:
            s += st("DIDR0", _bv(didr), com="no digital input at the analog pins")
        if didr2:
            s += st("DIDR2", _bv(didr2))
        if self.u4:
            s += st("ADMUX", f"ADC_ADMUX_REF | {first & 0x1F}") + \
                st("ADCSRB", "_BV(MUX5)" if first & 0x20 else 0)
        else:
            s += st("ADMUX", f"ADC_ADMUX_REF | {first}")
        if mode == "single":
            s += st("ADCSRA", _bv(["ADEN"] + ps_bits)) + start + wait_clear("ADCSRA", "ADSC")
        elif mode == "scan":
            s += st("ADCSRA", _bv(["ADEN", "ADIE", "ADIF"] + ps_bits)) + start
        else:
            trg = cg.adc_triggers(self.c)
            ts = dict((k, v) for k, _, v in trg)[a["trigger"]]
            s += st("ADCSRB", _bv([f"ADTS{i}" for i in range(3) if ts & (1 << i)] +
                                  (["MUX5"] if self.u4 and first & 0x20 else [])),
                    com="trigger: " + dict((k, x) for k, x, _ in trg)[a["trigger"]])
            s += st("ADCSRA", _bv(["ADEN", "ADATE", "ADIE", "ADIF"] + ps_bits))
            if a["trigger"] == "free":
                s += start
        s += ub("init") + [I("ret")]
        if mode == "single":
            s += fn("adc_read", "r24 channel -> " + ("r24" if left else "r25:r24")) + \
                (mux5 if self.u4 else [I("andi", "r24, 0x0F")]) + [I("ori", "r24, ADC_ADMUX_REF"),
                I("sts", f"{M('ADMUX')}, r24")] + start + wait_clear("ADCSRA", "ADSC") + \
                read + [I("ret")]
        elif mode == "scan":
            store = [I("st", "Z, r24")] if left else [I("st", "Z+, r24"), I("st", "Z, r25")]
            s += isr("ADC_vect", [I("lds", "r18, adc_index")] +
                     z_index("adc_value", "r18", 0 if left else 1) + read + store +
                     ub("adc_isr") + [
                I("inc", "r18"), I("cpi", "r18, ADC_COUNT"), I("brlo", "1f"), I("clr", "r18"),
                f"1:{IND[2:]}sts     adc_index, r18", I("ldi", "r30, lo8(adc_mux)"),
                I("ldi", "r31, hi8(adc_mux)"), I("add", "r30, r18"), I("adc", "r31, r1"),
                I("lpm", "r24, Z", "the next channel")] + mux5 + [I("ori", "r24, ADC_ADMUX_REF"),
                I("sts", f"{M('ADMUX')}, r24")] + start,
                save=ISR_SAVE + ("r18",), com="stores a result, then starts the next channel",
                keep="; r18 = the index, r24" + ("" if left else " / r25") + " = the result")
            s += fn("adc_get", "r24 index -> " + ("r24" if left else "r25:r24")) + \
                [I("mov", "r18, r24")] + z_index("adc_value", "r18", 0 if left else 1)
            if left:
                s += [I("ld", "r24, Z"), I("ret")]
            else:
                s += [I("in", "r18, _SFR_IO_ADDR(SREG)"), I("cli"), I("ld", "r24, Z+"),
                      I("ld", "r25, Z"), I("out", "_SFR_IO_ADDR(SREG), r18"), I("ret")]
        else:
            clear = {"comparator": set_bits("ACSR", "_BV(ACI)"),
                     "int0": st("EIFR", "_BV(INTF0)"), "t0_compa": st("TIFR0", "_BV(OCF0A)"),
                     "t0_ovf": st("TIFR0", "_BV(TOV0)"), "t1_compb": st("TIFR1", "_BV(OCF1B)"),
                     "t1_ovf": st("TIFR1", "_BV(TOV1)"),
                     "t1_capt": st("TIFR1", "_BV(ICF1)")}.get(a["trigger"], [])
            if self.tiny:
                clear = {"comparator": set_bits("ACSR", "_BV(ACI)"),
                         "int0": st("GIFR", "_BV(INTF0)"), "pcint": st("GIFR", "_BV(PCIF)"),
                         "t0_compa": st("TIFR", "_BV(OCF0A)"), "t0_ovf": st("TIFR", "_BV(TOV0)"),
                         "t0_compb": st("TIFR", "_BV(OCF0B)")}.get(a["trigger"], [])
            if clear:
                clear = [f"{IND}/* the next trigger needs a cleared flag */"] + clear
            store = [I("sts", "adc_last, r24")] if left else \
                [I("sts", "adc_last, r24"), I("sts", "adc_last+1, r25")]
            s += isr("ADC_vect", read + store + [I("ldi", "r24, 1"), I("sts", "adc_new, r24")] +
                     clear + ub("adc_isr"), com="a result")
        return hdr, end(s)

    # â”€â”€ comparator â”€â”€
    def comparator(self):
        c = self.c["comparator"]
        cf = cg.funcs_of(self.c, "comparator")
        pos = f"AIN0 ({cg.func_pin(self.c, 'ain0')})" if c["pos"] == "ain0" else \
            "the 1.1 V bandgap"
        neg = f"AIN1 ({cg.func_pin(self.c, 'ain1')})" if c["neg"] == "ain1" else \
            f"ADC{c['neg'][3:]} (ADC multiplexer)"
        what = f"Analog comparator: (+) {pos}, (-) {neg}"
        asm = ["/* assembler: ACO in ACSR is 1 while (+) is above (-) */"]
        ch = ["void comparator_init(void);", "/* 1 while (+) is above (-) */",
              "static inline uint8_t comparator_output(void) "
              "{ return (ACSR & _BV(ACO)) ? 1u : 0u; }"]
        hdr = header("comparator.h", what, asm, ch)
        bits = (["ACBG"] if c["pos"] == "bandgap" else []) + \
            {"off": [], "toggle": [], "falling": ["ACIS1"], "rising": ["ACIS1", "ACIS0"]}[c["irq"]]
        bits += ["ACIC"] if c["capture"] and self.fam != "x5" else []
        didr = [b for f, b in (("ain0", "AIN0D"), ("ain1", "AIN1D")) if f in cf]
        s = source("comparator.S", what, ['"comparator.h"']) + fn("comparator_init")
        if c["neg"] != "ain1" and self.u4:
            mux = cg.adc_mux(self.c, int(c["neg"][3:]))
            s += clr_bits("ADCSRA", "_BV(ADEN)", com="the ADC is off: its multiplexer feeds (-)")
            s += st("ADCSRB", _bv(["ACME"] + (["MUX5"] if mux & 0x20 else [])))
            s += ld("r24", "ADMUX") + [I("andi", "r24, 0xE0"), I("ori", f"r24, {mux & 0x1F}"),
                                       I("sts", f"{M('ADMUX')}, r24")]
        elif c["neg"] != "ain1":
            s += clr_bits("ADCSRA", "_BV(ADEN)", com="the ADC is off: its multiplexer feeds (-)")
            s += set_bits("ADCSRB", "_BV(ACME)")
            s += ld("r24", "ADMUX") + [I("andi", "r24, 0xF0"),
                                       I("ori", f"r24, {int(c['neg'][3:])}"),
                                       I("sts", f"{M('ADMUX')}, r24")]
        if didr and self.fam == "x5":           # DIDR0 holds the ADC pins too
            s += set_bits("DIDR0", _bv(didr))
        elif didr:
            s += st(self.r["didr_ain"], _bv(didr))
        s += st("ACSR", _bv(bits)) + set_bits("ACSR", "_BV(ACI)", com="flag cleared")
        if "aco" in cf:
            s += st("ACSRB", "_BV(ACOE)",
                    com=f"the output at ACO ({cg.func_pin(self.c, 'aco')})")
        if c["irq"] != "off":
            s += set_bits("ACSR", "_BV(ACIE)")
        s += ub("init") + [I("ret")]
        if c["irq"] != "off":
            s += isr(self.r["comp_vect"], ub("comparator_isr"),
                     com=f"the output changed ({c['irq']})")
        return hdr, end(s)

    # ── usb (ATmega32U4) ──
    def usb(self):
        """usb.S / usb.h: the ATmega32U4's USB as a serial port (CDC ACM), the same functions
        as usb.c (C calling convention), the 1200 baud touch into the bootloader."""
        u = self.c["usb"]
        leds = cg.funcs_of(self.c, "usb")
        rx_led, tx_led = leds.get("usb_rxled"), leds.get("usb_txled")
        boot = bool(u["autoreset"]) and self.tg == "leonardo"   # Caterina's 1200 baud reset
        vid, pid = int(u["vid"]), int(u["pid"])
        what = (f"USB serial port (CDC ACM), VID 0x{vid:04X} PID 0x{pid:04X}" +
                (", 1200 baud touch -> bootloader" if boot else ""))
        ch = ["void usb_init(void);",
              "/* 1 when the host has configured the device (enumeration is done) */",
              "uint8_t usb_configured(void);",
              "/* 1 while a terminal has the port open (DTR set by the host) */",
              "uint8_t usb_dtr(void);",
              "/* the baud rate the terminal set (USB itself does not use it) */",
              "uint32_t usb_baud(void);", "",
              "/* bytes that wait to be read (those of the current USB packet) */",
              "uint8_t usb_available(void);",
              "/* the next received byte or -1 when there is none */", "int usb_read(void);",
              "/* waits for the next byte */", "uint8_t usb_getc(void);", "",
              "/* the bytes go out in USB packets: when 64 are together, after a few ms, or at",
              "   usb_flush(); a host that does not read makes them get lost after 50 ms */",
              "void usb_putc(char c);", "void usb_puts(const char *s);",
              "void usb_write(const uint8_t *data, uint16_t len);", "void usb_flush(void);"]
        asm = ["/* assembler: the C calling convention. Arguments in r24 (r25:r24 a pointer, "
               "r23:r22 a length),",
               "   results in r24 (int: r25:r24, uint32_t: r25..r22). The functions change "
               "r18..r27, r30, r31",
               "   (usb_puts / usb_write keep everything else). */"]
        if u["stdio"]:
            asm += ["", "/* printf / scanf go to the USB after usb_init() */"] + \
                stdio_header(self.call)
        s = source("usb.S", what, ['"usb.h"'])
        s[s.index(f"{IND}.section .text")] = ""

        # descriptors in the flash
        def hx(bs):
            return ", ".join(f"0x{b:02X}" for b in bs)

        def string(txt):
            b = [2 + 2 * len(txt), 3]
            for c_ in txt:
                b += [ord(c_), 0]
            return b
        dev = [18, 1, 0x00, 0x02, 0xEF, 0x02, 0x01, 64, vid & 0xFF, vid >> 8, pid & 0xFF,
               pid >> 8, 0x00, 0x01, 1, 2, 0, 1]
        cfgd = [9, 2, 75, 0, 2, 1, 0, 0x80, 250, 8, 11, 0, 2, 2, 2, 1, 0,
                9, 4, 0, 0, 1, 2, 2, 1, 0, 5, 0x24, 0x00, 0x10, 0x01, 5, 0x24, 0x01, 0x01, 1,
                4, 0x24, 0x02, 0x06, 5, 0x24, 0x06, 0, 1, 7, 5, 0x81, 0x03, 16, 0, 64,
                9, 4, 1, 0, 2, 0x0A, 0, 0, 0, 7, 5, 0x02, 0x02, 64, 0, 0,
                7, 5, 0x83, 0x02, 64, 0, 0]
        assert len(cfgd) == 75
        descs = [("usb_dev_desc", 0x0100, dev, "device"),
                 ("usb_cfg_desc", 0x0200, cfgd, "configuration: IAD, CDC ACM, 3 endpoints"),
                 ("usb_str0", 0x0300, [4, 3, 0x09, 0x04], "languages: English (US)"),
                 ("usb_str1", 0x0301, string(str(u["manufacturer"])),
                  f'"{u["manufacturer"]}"'),
                 ("usb_str2", 0x0302, string(str(u["product"])), f'"{u["product"]}"')]
        s += ["", "/* the descriptors (USB CDC ACM with an interface association, so Windows "
              "10 / 11 bind",
              "   their own driver) */", f'{IND}.section .progmem.data,"a",@progbits']
        for name, _, b, com in descs:
            s += [f"/* {com} */", f"{name}:"] + \
                [I(".byte", hx(b[i:i + 12])) for i in range(0, len(b), 12)]
        s += ["/* GET_DESCRIPTOR: wValue (low, high), length, address */", "usb_desc_list:"]
        for name, v, b, _ in descs:
            s += [I(".byte", f"0x{v & 0xFF:02X}, 0x{v >> 8:02X}, {len(b)}"), I(".word", name)]
        s += [f"#define USB_DESC_COUNT {len(descs)}", f"{IND}.section .text", ""]
        s += ["#define TX_EP          3",
              "#define TX_TIMEOUT_MS  50   /* a host that does not read: bytes get lost */",
              "#define TX_FLUSH_MS    3    /* a part-filled packet goes out after this */",
              "/* UEINTX: flags are cleared by writing 0, writing 1 leaves them alone */",
              "#define UEINTX_OUT_DONE 0x6B   /* FIFOCON, NAKOUTI, RXOUTI: the OUT bank was "
              "read */",
              "#define UEINTX_IN_SEND  0x3A   /* FIFOCON, NAKINI, TXINI: the IN bank goes "
              "out */"]
        data = [("usb_config", 1, False), ("usb_line_state", 1, False),
                ("usb_line_coding", 7, False), ("usb_tx_flush", 1, False),
                ("usb_tx_timed_out", 1, False)]
        if rx_led or tx_led:
            data += [("usb_rx_led_ms", 1, False), ("usb_tx_led_ms", 1, False)]
        if boot:
            data += [("usb_boot_key", 2, False), ("usb_boot_saved", 2, False),
                     ("usb_boot_pending", 1, True)]
        s += bss(data)

        def led_on(p, var):
            return [] if not p else [
                I("cbi", f"_SFR_IO_ADDR(PORT{p[1]}), {p[2]}", "LED on (low)"),
                "        ldi     r25, 50", f"        sts     {var}, r25"]
        frq, csr, ptxt = cg.pll_setup(self.c)

        # usb_init
        s += fn("usb_init") + A(f"""
            in      r18, _SFR_IO_ADDR(SREG)
            cli
            sts     @UDIEN, r1
            sts     @UDINT, r1
            sts     @USBCON, r1                 // a clean start (after the bootloader)
            ldi     r24, _BV(UVREGE)
            sts     @UHWCON, r24                // the USB pad regulator on
            ldi     r24, _BV(USBE) | _BV(FRZCLK)
            sts     @USBCON, r24
            ldi     r24, {_bv(frq)}
            sts     @PLLFRQ, r24                // PLL {ptxt}
            ldi     r24, {_bv(csr)}
            sts     @PLLCSR, r24
        """) + wait_set("PLLCSR", "PLOCK", com="locked") + A("""
            ldi     r24, _BV(USBE) | _BV(OTGPADE)
            sts     @USBCON, r24                // clock on, VBUS pad on
            sts     @UDCON, r1                  // attach: full speed
            sts     usb_config, r1
            sts     usb_line_state, r1
            ldi     r24, 0xE1                   // 57600 baud, 1 stop bit, no parity, 8 bits
            sts     usb_line_coding, r1
            sts     usb_line_coding+1, r24
            sts     usb_line_coding+2, r1
            sts     usb_line_coding+3, r1
            sts     usb_line_coding+4, r1
            sts     usb_line_coding+5, r1
            ldi     r24, 8
            sts     usb_line_coding+6, r24
            ldi     r24, _BV(EORSTE) | _BV(SOFE)
            sts     @UDIEN, r24                 // bus reset, start of frame (1 ms)
        """) + (stdio_init("usb", True) if u["stdio"] else []) + ub("init") + [
            I("out", "_SFR_IO_ADDR(SREG), r18"), I("ret")]

        s += fn("usb_configured") + [I("lds", "r24, usb_config"), I("ret")]
        s += fn("usb_dtr") + [I("lds", "r24, usb_line_state"), I("andi", "r24, 0x01"),
                              I("ret")]
        s += fn("usb_baud", "r25..r22") + A("""
            in      r18, _SFR_IO_ADDR(SREG)
            cli
            lds     r22, usb_line_coding
            lds     r23, usb_line_coding+1
            lds     r24, usb_line_coding+2
            lds     r25, usb_line_coding+3
            out     _SFR_IO_ADDR(SREG), r18
            ret
        """)

        # the 1200 baud touch
        if boot:
            wdt = self.c["system"]["wdt"]
            wdp = [x for x, _ in cg.WDT_TIMEOUTS].index(self.c["system"]["wdt_timeout"])
            wdp_bits = [f"WDP{b}" for b in range(3) if wdp & (1 << b)] + \
                (["WDP3"] if wdp & 8 else [])
            restart = []
            if wdt == "reset":
                restart = A(f"""
            ldi     r24, _BV(WDCE) | _BV(WDE)   // the program's watchdog again
            ldi     r25, {_bv(["WDE"] + wdp_bits)}
            wdr
            sts     @WDTCSR, r24
            sts     @WDTCSR, r25
                """)
            elif wdt in ("int", "int_reset"):
                restart = [I("rcall", "system_wdt_start", "the program's watchdog again")]
            s += ["", "/* the bootloader (Caterina) stays after a watchdog reset when it finds",
                  "   0x7777 at its key address: 0x0800, or RAMEND - 1 for the newer ones that",
                  "   end with the signature 0xDCFB. Port opened at 1200 baud and closed "
                  "again",
                  "   (DTR off): into the bootloader. Called with the interrupts off; changes "
                  "r24, r25, r30, r31 */", "usb_boot_check:"] + A("""
            lds     r24, usb_line_coding        // 1200 = 0x000004B0
            cpi     r24, 0xB0
            brne    .Lub_no
            lds     r24, usb_line_coding+1
            cpi     r24, 0x04
            brne    .Lub_no
            lds     r24, usb_line_coding+2
            lds     r25, usb_line_coding+3
            or      r24, r25
            brne    .Lub_no
            lds     r24, usb_line_state
            sbrc    r24, 0                      // DTR on: the port is open
            rjmp    .Lub_no
            lds     r24, usb_boot_pending
            tst     r24
            breq    1f
            rjmp    .Lub_ret                    // already waiting for the reset
        1:  ldi     r30, lo8(FLASHEND - 1)      // the bootloader's last word
            ldi     r31, hi8(FLASHEND - 1)
            lpm     r24, Z+
            lpm     r25, Z
            ldi     r30, 0x00                   // the old key address
            ldi     r31, 0x08
            cpi     r24, 0xFB
            brne    .Lub_key
            cpi     r25, 0xDC
            brne    .Lub_key
            ldi     r30, lo8(RAMEND - 1)        // newer Caterina
            ldi     r31, hi8(RAMEND - 1)
        .Lub_key:
            sts     usb_boot_key, r30
            sts     usb_boot_key+1, r31
            ld      r24, Z
            ldd     r25, Z+1
            sts     usb_boot_saved, r24
            sts     usb_boot_saved+1, r25
            ldi     r24, 0x77
            st      Z, r24
            std     Z+1, r24                    // the key 0x7777
            ldi     r24, 1
            sts     usb_boot_pending, r24
            ldi     r24, _BV(WDCE) | _BV(WDE)   // watchdog reset in 120 ms (after the transfer)
            ldi     r25, _BV(WDE) | _BV(WDP1) | _BV(WDP0)
            wdr
            sts     @WDTCSR, r24
            sts     @WDTCSR, r25
            ret
        .Lub_no:
            lds     r24, usb_boot_pending       // the port came back: no reset
            tst     r24
            breq    .Lub_ret
            ldi     r24, _BV(WDCE) | _BV(WDE)
            wdr
            sts     @WDTCSR, r24
            sts     @WDTCSR, r1                 // watchdog off
            lds     r30, usb_boot_key
            lds     r31, usb_boot_key+1
            lds     r24, usb_boot_saved
            lds     r25, usb_boot_saved+1
            st      Z, r24
            std     Z+1, r25
            sts     usb_boot_pending, r1
        """) + restart + [".Lub_ret:", I("ret")]
            s += fn("usb_wdt_reset", "system_wdt_reset(): wdr, but not while the reset into "
                    "the bootloader is pending (only the flags change)") + A("""
            push    r24
            lds     r24, usb_boot_pending
            tst     r24
            pop     r24                         // the flags stay
            brne    1f
            wdr
        1:  ret
        """)

        # bus reset, start of frame
        sof = A("""
            lds     r25, usb_tx_flush           // a part-filled packet goes out
            tst     r25
            breq    .Lug_led
            dec     r25
            sts     usb_tx_flush, r25
            brne    .Lug_led
            ldi     r25, TX_EP
            sts     @UENUM, r25
            ldi     r25, UEINTX_IN_SEND
            sts     @UEINTX, r25
        .Lug_led:
        """)
        for p_, var, nm in ((rx_led, "usb_rx_led_ms", "rx"), (tx_led, "usb_tx_led_ms", "tx")):
            if p_:
                sof += A(f"""
            lds     r25, {var}
            tst     r25
            breq    .Lug_{nm}
            dec     r25
            sts     {var}, r25
            brne    .Lug_{nm}
            sbi     _SFR_IO_ADDR(PORT{p_[1]}), {p_[2]}   // LED off
        .Lug_{nm}:
                """)
        gen = A("""
            lds     r24, @UDINT
            sts     @UDINT, r1
            sbrs    r24, EORSTI
            rjmp    .Lug_sof
            sts     @UENUM, r1                  // bus reset: endpoint 0 again
            ldi     r25, _BV(EPEN)
            sts     @UECONX, r25
            sts     @UECFG0X, r1                // control
            ldi     r25, _BV(EPSIZE1) | _BV(EPSIZE0) | _BV(ALLOC)
            sts     @UECFG1X, r25               // 64 bytes
            ldi     r25, _BV(RXSTPE)
            sts     @UEIENX, r25
            sts     usb_config, r1
            sts     usb_line_state, r1
        .Lug_sof:
            sbrs    r24, SOFI
            rjmp    .Lug_end
            lds     r25, usb_config
            tst     r25
            breq    .Lug_end
        """) + sof + [".Lug_end:"]
        irqs = isr("USB_GEN_vect", gen + ub("usb_gen"), save=("r24", "r25"),
                   com="bus reset, start of frame (1 ms)")

        # control requests
        def req(rq, typ=None):
            """Jump on to the next request unless this one (r19 request, r18 type)."""
            k = len(req.labels)
            req.labels.append(k)
            out = [I("cpi", f"r19, {rq}"), I("breq", "1f"), I("rjmp", f".Luc_n{k}"), "1:"]
            if typ is not None:
                out += [I("cpi", f"r18, {typ}"), I("breq", "1f"), I("rjmp", f".Luc_n{k}"),
                        "1:"]
            return out
        req.labels = []

        def nxt():
            return [f".Luc_n{req.labels[-1]}:"]
        txini = A("""
        1:  lds     r24, @UEINTX                // the IN bank is free
            sbrs    r24, TXINI
            rjmp    1b
        """)
        send = [I("ldi", "r24, lo8(~_BV(TXINI))"), I("sts", f"{M('UEINTX')}, r24")]
        com = A("""
            sts     @UENUM, r1
            lds     r24, @UEINTX
            sbrc    r24, RXSTPI
            rjmp    .Luc_setup
            rjmp    .Luc_stall
        .Luc_setup:
            lds     r18, @UEDATX                // bmRequestType
            lds     r19, @UEDATX                // bRequest
            lds     r20, @UEDATX                // wValue
            lds     r21, @UEDATX
            lds     r22, @UEDATX                // wIndex
            lds     r23, @UEDATX
            lds     r26, @UEDATX                // wLength
            lds     r27, @UEDATX
            ldi     r24, lo8(~(_BV(RXSTPI) | _BV(RXOUTI) | _BV(TXINI)))
            sts     @UEINTX, r24
        """)
        com += req(6) + A("""
            ldi     r30, lo8(usb_desc_list)     // GET_DESCRIPTOR: look up wValue
            ldi     r31, hi8(usb_desc_list)
            ldi     r19, USB_DESC_COUNT
        .Luc_dl:
            lpm     r24, Z+
            lpm     r25, Z+
            cp      r24, r20
            cpc     r25, r21
            lpm     r24, Z+                     // the length (lpm keeps the flags)
            breq    .Luc_found
            adiw    r30, 2
            dec     r19
            brne    .Luc_dl
            rjmp    .Luc_stall                  // not known
        .Luc_found:
            lpm     r25, Z+
            lpm     r31, Z
            mov     r30, r25                    // Z = the descriptor
            tst     r27                         // no more than wLength
            brne    .Luc_d1
            cp      r26, r24
            brsh    .Luc_d1
            mov     r24, r26
        .Luc_d1:
            lds     r22, @UEINTX                // a free IN bank or the host's status stage
            andi    r22, _BV(TXINI) | _BV(RXOUTI)
            breq    .Luc_d1
            sbrc    r22, RXOUTI
            rjmp    .Luc_done
            mov     r25, r24                    // n = min(len, 64)
            cpi     r25, 64
            brlo    .Luc_d2
            ldi     r25, 64
        .Luc_d2:
            sub     r24, r25
            mov     r23, r25
            tst     r23
            breq    .Luc_d4
        .Luc_d3:
            lpm     r22, Z+
            sts     @UEDATX, r22
            dec     r23
            brne    .Luc_d3
        .Luc_d4:
            ldi     r22, lo8(~_BV(TXINI))
            sts     @UEINTX, r22
            tst     r24
            brne    .Luc_d1
            cpi     r25, 64                     // a full last packet: a zero length one follows
            breq    .Luc_d1
            rjmp    .Luc_done
        """) + nxt()
        com += req(5) + send + txini + A("""
            mov     r24, r20                    // SET_ADDRESS (after the status stage)
            ori     r24, _BV(ADDEN)
            sts     @UDADDR, r24
            rjmp    .Luc_done
        """) + nxt()
        eps = [("1", "_BV(EPTYPE1) | _BV(EPTYPE0) | _BV(EPDIR)", "_BV(EPSIZE0) | _BV(ALLOC)",
                "interrupt IN, 16 bytes"),
               ("2", "_BV(EPTYPE1)", "_BV(EPSIZE1) | _BV(EPSIZE0) | _BV(EPBK0) | _BV(ALLOC)",
                "bulk OUT, 64 bytes, 2 banks"),
               ("3", "_BV(EPTYPE1) | _BV(EPDIR)",
                "_BV(EPSIZE1) | _BV(EPSIZE0) | _BV(EPBK0) | _BV(ALLOC)",
                "bulk IN, 64 bytes, 2 banks")]
        com += req(9, 0) + A("""
            sts     usb_config, r20             // SET_CONFIGURATION
            sts     usb_line_state, r1
            sts     usb_tx_flush, r1
            sts     usb_tx_timed_out, r1
        """) + send
        for n_, c0, c1, txt in eps:
            com += [I("ldi", f"r24, {n_}", f"endpoint {n_}: {txt}"),
                    I("sts", f"{M('UENUM')}, r24"), I("ldi", "r24, _BV(EPEN)"),
                    I("sts", f"{M('UECONX')}, r24"), I("ldi", f"r24, {c0}"),
                    I("sts", f"{M('UECFG0X')}, r24"), I("ldi", f"r24, {c1}"),
                    I("sts", f"{M('UECFG1X')}, r24")]
        com += A("""
            ldi     r24, 0x0E
            sts     @UERST, r24                 // the endpoints 1..3 reset
            sts     @UERST, r1
            rjmp    .Luc_done
        """) + nxt()
        com += req(8, 0x80) + txini + A("""
            lds     r24, usb_config             // GET_CONFIGURATION
            sts     @UEDATX, r24
        """) + send + [I("rjmp", ".Luc_done")] + nxt()
        com += req(0) + A("""
            clr     r25                         // GET_STATUS
            cpi     r18, 0x82                   // an endpoint: halted?
            brne    .Luc_s1
            mov     r24, r22
            andi    r24, 0x07
            sts     @UENUM, r24
            lds     r24, @UECONX
            sbrc    r24, STALLRQ
            ldi     r25, 1
            sts     @UENUM, r1
        .Luc_s1:
        """) + txini + A("""
            sts     @UEDATX, r25
            sts     @UEDATX, r1
        """) + send + [I("rjmp", ".Luc_done")] + nxt()
        # CLEAR_FEATURE / SET_FEATURE: endpoint halt
        k = len(req.labels)
        req.labels.append(k)
        com += A(f"""
            cpi     r19, 1                      // CLEAR_FEATURE / SET_FEATURE
            breq    1f
            cpi     r19, 3
            breq    1f
            rjmp    .Luc_n{k}
        1:  cpi     r18, 0x02                   // an endpoint, ENDPOINT_HALT
            breq    1f
            rjmp    .Luc_n{k}
        1:  mov     r24, r20
            or      r24, r21
            breq    1f
            rjmp    .Luc_n{k}
        1:  mov     r24, r22
            andi    r24, 0x7F
            cpi     r24, 1
            brlo    .Luc_n{k}
            cpi     r24, 4
            brsh    .Luc_n{k}
            ldi     r25, lo8(~_BV(TXINI))
            sts     @UEINTX, r25
            sts     @UENUM, r24
            cpi     r19, 3
            brne    .Luc_f1
            ldi     r25, _BV(STALLRQ) | _BV(EPEN)
            sts     @UECONX, r25
            rjmp    .Luc_done
        .Luc_f1:
            ldi     r25, _BV(STALLRQC) | _BV(RSTDT) | _BV(EPEN)
            sts     @UECONX, r25
            ldi     r25, 1                      // UERST = 1 << endpoint
        .Luc_f2:
            lsl     r25
            dec     r24
            brne    .Luc_f2
            sts     @UERST, r25
            sts     @UERST, r1
            rjmp    .Luc_done
        .Luc_n{k}:
            mov     r24, r22                    // the CDC requests: interface 0
            or      r24, r23
            breq    1f
            rjmp    .Luc_stall
        1:
        """)
        com += req(0x21, 0xA1) + txini + A("""
            ldi     r30, lo8(usb_line_coding)   // GET_LINE_CODING
            ldi     r31, hi8(usb_line_coding)
            ldi     r25, 7
        1:  ld      r24, Z+
            sts     @UEDATX, r24
            dec     r25
            brne    1b
        """) + send + [I("rjmp", ".Luc_done")] + nxt()
        bootc = [I("rcall", "usb_boot_check")] if boot else []
        com += req(0x20, 0x21) + A("""
        1:  lds     r24, @UEINTX                // SET_LINE_CODING: the data stage
            sbrs    r24, RXOUTI
            rjmp    1b
            ldi     r30, lo8(usb_line_coding)
            ldi     r31, hi8(usb_line_coding)
            ldi     r25, 7
        1:  lds     r24, @UEDATX
            st      Z+, r24
            dec     r25
            brne    1b
            ldi     r24, lo8(~_BV(RXOUTI))
            sts     @UEINTX, r24
        """) + send + bootc + [I("rjmp", ".Luc_done")] + nxt()
        com += req(0x22, 0x21) + [I("sts", "usb_line_state, r20",
                                    "SET_CONTROL_LINE_STATE: DTR, RTS")] + send + bootc + \
            [I("rjmp", ".Luc_done")] + nxt()
        com += req(0x23, 0x21) + send + [I("rjmp", ".Luc_done", "SEND_BREAK")] + nxt()
        com += A("""
        .Luc_stall:
            ldi     r24, _BV(STALLRQ) | _BV(EPEN)   // not supported
            sts     @UECONX, r24
        .Luc_done:
        """)
        irqs += isr("USB_COM_vect", com + ub("usb_com"),
                    save=("r18", "r19", "r20", "r21", "r22", "r23", "r24", "r25", "r26",
                          "r27", "r30", "r31"),
                    com="control requests at endpoint 0")

        # reading
        rx_on = led_on(rx_led, "usb_rx_led_ms")
        tx_on = led_on(tx_led, "usb_tx_led_ms")
        s += fn("usb_available", "-> r24") + A("""
            clr     r24
            in      r18, _SFR_IO_ADDR(SREG)
            cli
            lds     r25, usb_config
            tst     r25
            breq    1f
            ldi     r25, 2                      // RX_EP
            sts     @UENUM, r25
            lds     r25, @UEINTX
            sbrc    r25, RWAL
            lds     r24, @UEBCLX
        1:  out     _SFR_IO_ADDR(SREG), r18
            ret
        """)
        s += fn("usb_read", "-> r25:r24, -1 when nothing is there") + A("""
            in      r18, _SFR_IO_ADDR(SREG)
            cli
            lds     r24, usb_config
            tst     r24
            breq    .Lur_none
            ldi     r24, 2                      // RX_EP
            sts     @UENUM, r24
        .Lur_1:
            lds     r24, @UEINTX
            sbrc    r24, RWAL
            rjmp    .Lur_2
            sbrs    r24, RXOUTI
            rjmp    .Lur_none                   // nothing there
            ldi     r24, UEINTX_OUT_DONE        // an empty packet: give the bank back
            sts     @UEINTX, r24
            rjmp    .Lur_1
        .Lur_2:
            lds     r24, @UEDATX
            lds     r25, @UEINTX
            sbrc    r25, RWAL
            rjmp    .Lur_3
            ldi     r25, UEINTX_OUT_DONE        // the packet is read: give the bank back
            sts     @UEINTX, r25
        .Lur_3:
        """) + rx_on + A("""
            clr     r25
            out     _SFR_IO_ADDR(SREG), r18
            ret
        .Lur_none:
            ldi     r24, 0xFF
            ldi     r25, 0xFF
            out     _SFR_IO_ADDR(SREG), r18
            ret
        """)
        s += fn("usb_getc", "-> r24, waits") + A("""
        1:  rcall   usb_read
            sbrc    r25, 7
            rjmp    1b
            ret
        """)

        # writing
        s += fn("usb_putc", "r24") + A("""
            lds     r25, usb_config
            tst     r25
            brne    .Lup_1
            ret
        .Lup_1:
            in      r18, _SFR_IO_ADDR(SREG)
            cli
            ldi     r25, TX_EP
            sts     @UENUM, r25
            lds     r25, usb_tx_timed_out       // the host did not read: only a free bank
            tst     r25
            breq    .Lup_2
            lds     r25, @UEINTX
            sbrc    r25, RWAL
            rjmp    .Lup_free
            out     _SFR_IO_ADDR(SREG), r18
            ret
        .Lup_free:
            sts     usb_tx_timed_out, r1
        .Lup_2:
            lds     r19, @UDFNUML
            subi    r19, lo8(-(TX_TIMEOUT_MS))  // the frame number to give up at
        .Lup_3:
            lds     r25, @UEINTX
            sbrc    r25, RWAL
            rjmp    .Lup_4
            out     _SFR_IO_ADDR(SREG), r18     // both banks full: wait for the host
            lds     r25, @UDFNUML
            cp      r25, r19
            breq    .Lup_to
            lds     r25, usb_config
            tst     r25
            breq    .Lup_to
            cli
            ldi     r25, TX_EP
            sts     @UENUM, r25
            rjmp    .Lup_3
        .Lup_to:
            ldi     r25, 1
            sts     usb_tx_timed_out, r25
            ret
        .Lup_4:
            sts     @UEDATX, r24
            lds     r25, @UEINTX
            sbrc    r25, RWAL
            rjmp    .Lup_5
            ldi     r25, UEINTX_IN_SEND         // 64 bytes: the packet goes out
            sts     @UEINTX, r25
            sts     usb_tx_flush, r1
            rjmp    .Lup_6
        .Lup_5:
            ldi     r25, TX_FLUSH_MS
            sts     usb_tx_flush, r25
        .Lup_6:
        """) + tx_on + [I("out", "_SFR_IO_ADDR(SREG), r18"), I("ret")]
        s += fn("usb_puts", "r25:r24 a string in the RAM") + A("""
            push    r28
            push    r29
            movw    r28, r24
        1:  ld      r24, Y+
            tst     r24
            breq    2f
            rcall   usb_putc
            rjmp    1b
        2:  pop     r29
            pop     r28
            ret
        """)
        s += fn("usb_write", "r25:r24 data, r23:r22 length") + A("""
            push    r16
            push    r17
            push    r28
            push    r29
            movw    r28, r24
            movw    r16, r22
        1:  cp      r16, r1
            cpc     r17, r1
            breq    2f
            ld      r24, Y+
            rcall   usb_putc
            subi    r16, 1
            sbci    r17, 0
            rjmp    1b
        2:  pop     r29
            pop     r28
            pop     r17
            pop     r16
            ret
        """)
        s += fn("usb_flush") + A("""
            in      r18, _SFR_IO_ADDR(SREG)
            cli
            lds     r24, usb_config
            tst     r24
            breq    1f
            lds     r24, usb_tx_flush
            tst     r24
            breq    1f
            ldi     r24, TX_EP
            sts     @UENUM, r24
            ldi     r24, UEINTX_IN_SEND
            sts     @UEINTX, r24
            sts     usb_tx_flush, r1
        1:  out     _SFR_IO_ADDR(SREG), r18
            ret
        """)
        if u["stdio"]:
            s += stdio_stream("usb", True)
        hdr = header("usb.h", what, asm, ch)
        return hdr, end(s + irqs)

    def main(self, mods):
        m = cg._head("main.S", cg.device_name(self.c) + (
            f" (Arduino {cg.BOARDS[self.tg][0]})" if cg.is_board(self.tg) else ""), ASM_NOTE)
        m += ["#include <avr/io.h>", '#include "board.h"', '#include "system.h"'] + \
            [f'#include "{x}.h"' for x in mods] + [""] + _ub("includes", "") + [
            "", f"{IND}.section .text", f"{IND}.global main", "main:",
            I(self.call, "system_init")] + ub("main_init") + ["", "main_loop:"] + \
            ub("main_loop") + [I("rjmp", "main_loop"), "",
                               "/* USER CODE BEGIN functions */",
                               "/* USER CODE END functions */", ""]
        return "\n".join(m)


def generate_asm(cfg, f_cpu):
    """{file name: text (LF)}: .S files, headers for C and the assembler, board.h."""
    g = _AsmGen(cfg, f_cpu)
    mods = cg.modules(cfg, "asm")
    files = {"board.h": g.board()}
    files["system.h"], files["system.S"] = g.system(mods)
    for m in mods:
        files[f"{m}.h"], files[f"{m}.S"] = getattr(g, m)()
    if cfg["system"]["main"]:
        files["main.S"] = g.main(mods)
    return files
