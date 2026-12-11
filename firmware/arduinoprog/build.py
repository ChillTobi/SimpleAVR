"""
build.py - builds SimpleAVR's programmer firmware for the Arduino boards.

    python build.py --samd-pack <SAMD21_DFP folder> [--cmsis <CMSIS Core/Include>]

Needs avr-gcc and, for the Zero, arm-none-eabi-gcc with a SAMD21 device pack (the folder
that holds samd21a/include). Writes next to this file:
    arduinoprog_uno.hex       Uno, Nano (ATmega328P, 16 MHz)
    arduinoprog_leonardo.hex  Leonardo, Micro (ATmega32U4, 16 MHz)
    arduinoprog_zero.bin      Zero (ATSAMD21G18A, behind the bootloader at 0x2000)
The Leonardo's and the Zero's USB serial port and clock setup come from SimpleAVR's code
generator, so it runs from the SimpleAVR folder's modules.
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))

AVR_FLAGS = ["-Os", "-std=gnu99", "-Wall", "-Wextra", "-Werror", "-ffunction-sections",
             "-fdata-sections", "-Wl,--gc-sections", "-DF_CPU=16000000UL"]
ARM_FLAGS = ["-mcpu=cortex-m0plus", "-mthumb", "-Os", "-std=gnu99", "-Wall", "-Wextra",
             "-Werror", "-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections",
             "-DF_CPU=48000000UL", "-D__SAMD21G18A__", "--specs=nano.specs"]


def run(argv):
    print(" ".join(argv))
    subprocess.run(argv, check=True)


def write_files(files, d):
    for name, text in files.items():
        with open(os.path.join(d, name), "w", newline="\n") as f:
            f.write(text)


def build_uno(tmp):
    elf = os.path.join(tmp, "uno.elf")
    run(["avr-gcc", "-mmcu=atmega328p", *AVR_FLAGS, "-I", HERE,
         os.path.join(HERE, "prog.c"), os.path.join(HERE, "hal_avr.c"), "-o", elf])
    run(["avr-objcopy", "-O", "ihex", "-R", ".eeprom", elf,
         os.path.join(HERE, "arduinoprog_uno.hex")])
    return elf


def build_leonardo(tmp):
    import simpleavr_codegen as cg
    d = os.path.join(tmp, "leonardo")
    os.makedirs(d)
    c = cg.default_config("leonardo")
    c["system"].update(main=False, prr=False)
    c["usb"].update(stdio=False, autoreset=True, product="SimpleAVR programmer")
    write_files(cg.generate(c, 16_000_000), d)
    elf = os.path.join(tmp, "leonardo.elf")
    srcs = [os.path.join(d, f) for f in sorted(os.listdir(d)) if f.endswith(".c")]
    run(["avr-gcc", "-mmcu=atmega32u4", *AVR_FLAGS, "-I", HERE, "-I", d,
         os.path.join(HERE, "prog.c"), os.path.join(HERE, "hal_avr.c"), *srcs, "-o", elf])
    run(["avr-objcopy", "-O", "ihex", "-R", ".eeprom", elf,
         os.path.join(HERE, "arduinoprog_leonardo.hex")])
    return elf


def build_zero(tmp, pack, cmsis):
    import simpleavr_codegen_samd as sg
    d = os.path.join(tmp, "zero")
    os.makedirs(d)
    inc = os.path.join(pack, "samd21a", "include")
    gcc = os.path.join(pack, "samd21a", "gcc")
    style = "dfp3" if os.path.isdir(os.path.join(inc, "component")) and \
        "_REGS" in open(os.path.join(inc, "samd21g18a.h")).read() else "asf"
    c = sg.default_config("zero")
    c["system"].update(main=False, systick=False, headers=style)
    c["usb"].update(on=True, mode="device", stdio=False, touch=True,
                    product="SimpleAVR programmer")
    errs = [m for k, m in sg.check(c) if k == "error"]
    if errs:
        raise SystemExit("Zero: " + "; ".join(errs))
    write_files(sg.generate(c), d)
    # the pack's linker script, the flash behind the bootloader (8 KB)
    ldf = os.path.join(gcc, "gcc", "samd21g18a_flash.ld")
    ld = open(ldf).read()
    if "DEFINED(ROM_ORIGIN)" in ld:             # SAMD21_DFP 3.x
        ld_args = ["-T", ldf, "-Wl,--defsym=ROM_ORIGIN=0x2000",
                   "-Wl,--defsym=ROM_LENGTH=0x3E000"]
    else:                                       # Atmel's 1.x packs
        ld, n = re.subn(r"(rom\s*\([^)]*\)\s*:\s*ORIGIN\s*=\s*)0x0+\s*,\s*LENGTH\s*=\s*"
                        r"0x0*40000", r"\g<1>0x00002000, LENGTH = 0x0003E000", ld)
        if not n:
            raise SystemExit("Zero: the rom line of the pack's linker script was not found")
        ldf = os.path.join(tmp, "zero.ld")
        open(ldf, "w").write(ld)
        ld_args = ["-T", ldf]
    elf = os.path.join(tmp, "zero.elf")
    srcs = [os.path.join(d, f) for f in sorted(os.listdir(d)) if f.endswith(".c")]
    run(["arm-none-eabi-gcc", *ARM_FLAGS, "-I", HERE, "-I", d, "-I", inc,
         *(["-I", cmsis] if cmsis else []),
         os.path.join(HERE, "prog.c"), os.path.join(HERE, "hal_samd.c"), *srcs,
         os.path.join(gcc, "gcc", "startup_samd21g18a.c"),
         os.path.join(gcc, "system_samd21g18a.c"), *ld_args, "-o", elf])
    run(["arm-none-eabi-objcopy", "-O", "binary", elf,
         os.path.join(HERE, "arduinoprog_zero.bin")])
    return elf


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--samd-pack", help="SAMD21_DFP folder (holds samd21a/include)")
    ap.add_argument("--cmsis", help="CMSIS Core/Include folder (when the pack has none)")
    ap.add_argument("--keep", help="keep the build folder here")
    a = ap.parse_args()
    tmp = a.keep or tempfile.mkdtemp(prefix="arduinoprog_")
    os.makedirs(tmp, exist_ok=True)
    try:
        for elf in (build_uno(tmp), build_leonardo(tmp)):
            run(["avr-size", elf])
        if a.samd_pack:
            run(["arm-none-eabi-size", build_zero(tmp, a.samd_pack, a.cmsis)])
        else:
            print("Zero skipped (no --samd-pack)")
    finally:
        if not a.keep:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
