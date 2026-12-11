/*
 * hal_samd.c - Arduino Zero (ATSAMD21G18A at 48 MHz, the native USB port through the code
 * generator's usb.c). 3.3 V pins: a 5 V target needs a level shifter.
 * D10 PA18 RESET, D11 PA16 MOSI, D12 PA19 MISO, D13 PA17 SCK, D6 PA20 UPDI.
 * SysTick runs free at the CPU clock and times the bits.
 */
#include <stdint.h>
#include "hal.h"
#include "system.h"
#include "usb.h"

#define PIN_RST   18
#define PIN_MOSI  16
#define PIN_MISO  19
#define PIN_SCK   17
#define PIN_UPDI  20

#define PORTA_BASE 0x41004400UL
#define R32(o)     (*(volatile uint32_t *)(PORTA_BASE + (o)))
#define DIRCLR     R32(0x04)
#define DIRSET     R32(0x08)
#define OUTCLR     R32(0x14)
#define OUTSET     R32(0x18)
#define IN         R32(0x20)
#define PINCFG(p)  (*(volatile uint8_t *)(PORTA_BASE + 0x40 + (p)))
#define PINCFG_INEN   0x02
#define PINCFG_PULLEN 0x04

#define SYST_CSR   (*(volatile uint32_t *)0xE000E010UL)
#define SYST_RVR   (*(volatile uint32_t *)0xE000E014UL)
#define SYST_CVR   (*(volatile uint32_t *)0xE000E018UL)

typedef uint32_t cnt_t;
#define NOW()       ((0xFFFFFFUL - SYST_CVR) & 0xFFFFFFUL)
#define BEFORE(t)   (((NOW() - (uint32_t)(t)) & 0x800000UL) != 0)
#define CNT_MASK    0xFFFFFFUL
#define CYC_US      (F_CPU / 1000000UL)
#define RX_EARLY    12
#define MIN_BIT     100         /* 480000 baud at 48 MHz */
#define IRQ_OFF()   __asm volatile("cpsid i" ::: "memory")
#define IRQ_ON()    __asm volatile("cpsie i" ::: "memory")

#define BIT(p)        (1UL << (p))
#define MOSI_SET(x)   do { if (x) OUTSET = BIT(PIN_MOSI); else OUTCLR = BIT(PIN_MOSI); } while (0)
#define SCK_SET(x)    do { if (x) OUTSET = BIT(PIN_SCK); else OUTCLR = BIT(PIN_SCK); } while (0)
#define MISO_IN()     (IN & BIT(PIN_MISO))
#define UPDI_HIGH()   (OUTSET = BIT(PIN_UPDI))
#define UPDI_LOW()    (OUTCLR = BIT(PIN_UPDI))
#define UPDI_DRIVE()  (DIRSET = BIT(PIN_UPDI))
#define UPDI_LISTEN() do { DIRCLR = BIT(PIN_UPDI); OUTSET = BIT(PIN_UPDI); \
                           PINCFG(PIN_UPDI) = PINCFG_INEN | PINCFG_PULLEN; } while (0)
#define UPDI_IN()     (IN & BIT(PIN_UPDI))

const uint8_t hal_board = BOARD_ZERO;
#define BUF_SIZE 4096
const uint16_t hal_buf_size = BUF_SIZE;
uint8_t hal_buf[BUF_SIZE];

#include "updi_bits.h"

void isp_pins(uint8_t on)
{
    if (on) {
        OUTCLR = BIT(PIN_RST) | BIT(PIN_SCK) | BIT(PIN_MOSI);
        DIRSET = BIT(PIN_RST) | BIT(PIN_SCK) | BIT(PIN_MOSI);
        DIRCLR = BIT(PIN_MISO);
        PINCFG(PIN_MISO) = PINCFG_INEN;
    } else {
        DIRCLR = BIT(PIN_RST) | BIT(PIN_SCK) | BIT(PIN_MOSI);
        OUTCLR = BIT(PIN_RST) | BIT(PIN_SCK) | BIT(PIN_MOSI);
    }
}

void isp_reset(uint8_t level)
{
    if (level)
        OUTSET = BIT(PIN_RST);
    else
        OUTCLR = BIT(PIN_RST);
}

void updi_release(void)
{
    DIRCLR = BIT(PIN_UPDI);
    PINCFG(PIN_UPDI) = PINCFG_INEN;
}

void hal_init(void)
{
    *(volatile uint32_t *)0xE000ED08UL = 0x2000;    /* VTOR: behind the bootloader */
    system_init();
    SYST_RVR = 0xFFFFFF;
    SYST_CVR = 0;
    SYST_CSR = 5;                       /* CPU clock, on, no interrupt */
    PINCFG(PIN_MISO) = PINCFG_INEN;
    UPDI_LISTEN();
    usb_init();
}

uint8_t hal_getc(void)
{
    int16_t c;
    while ((c = usb_read()) < 0)
        ;
    return (uint8_t)c;
}

void hal_write(const uint8_t *data, uint16_t n)
{
    usb_write(data, n);
}

void hal_flush(void)
{
}
