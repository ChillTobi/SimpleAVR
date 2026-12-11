# Arduino as ISP / UPDI programmer

SimpleAVR's programmer firmware turns an Arduino board into a programmer for AVRs:

- **ISP**: classic ATmega / ATtiny
- **UPDI**: tinyAVR 0/1/2, megaAVR 0, AVR Dx / Ex

| Board | File | Link to the PC |
|---|---|---|
| Uno, Nano (ATmega328P) | `arduinoprog_uno.hex` | the board's USB serial chip, 115200 baud |
| Leonardo, Micro (ATmega32U4) | `arduinoprog_leonardo.hex` | native USB (CDC) |
| Zero (ATSAMD21G18A, native USB port) | `arduinoprog_zero.bin` | native USB (CDC) |

## Use

1. **Program > Arduino as programmer**: choose the board and its serial port, then
   **Install firmware**. The firmware goes on through the board's own bootloader.
   The Zero needs Arduino's `bossac`.
2. Wire the target (the same pins on every board):

   | Arduino | Target |
   |---|---|
   | D10 | RESET (ISP) |
   | D11 | MOSI (ISP) |
   | D12 | MISO (ISP) |
   | D13 | SCK (ISP) |
   | D6, through 1 kOhm | UPDI |
   | GND | GND |

   The target needs a supply: its own, or the board's 5 V / 3.3 V pin. The **Zero's pins
   are 3.3 V and not 5 V tolerant**, so a 5 V target needs a level shifter.
3. Pick **Arduino programmer** in the toolbar's *Program with* list. Program, Erase,
   Fuses and Device info then go through the board. UPDI needs `pymcuprog`
   (`pip install pymcuprog`).

The ISP clock is Settings > Programmer > Clock, or 250 kHz if that is left on "from
project". If the target doesn't answer, SimpleAVR retries at 100, 25 and 8 kHz, so a
target on the 128 kHz oscillator also works. UPDI runs at 115200 baud.

## Building

```
python build.py --samd-pack <SAMD21_DFP folder> [--cmsis <CMSIS Core/Include>]
```

You need avr-gcc, and for the Zero arm-none-eabi-gcc and a SAMD21 device pack. The
Leonardo's and the Zero's USB serial port and clock setup come from SimpleAVR's code
generator.

## Protocol

The commands are listed in `prog.c`. Both ISP and UPDI are bit-banged, timed by Timer 1
(AVR) or SysTick (SAMD21). A UPDI transfer sends the bytes, then returns what the target
answered until the line stays idle; the PC side (`simpleavr_arduinoprog.py`) hands those
transfers to pymcuprog's SerialUPDI stack in place of a serial port.

## Status

None of this has run on a real board yet.

- The Uno firmware ran in SimpleAVR's AVR simulator with simulated ISP and UPDI targets
  on its pins: program, verify, fuses, and UPDI with the target's clock ±3 % off.
- The Leonardo and Zero builds are only compiled.
