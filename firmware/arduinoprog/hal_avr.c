/*
 * hal_avr.c - Arduino Uno / Nano (ATmega328P, the board's USB serial chip at 115200 baud)
 * and Leonardo / Micro (ATmega32U4, native USB through the code generator's usb.c).
 * Timer 1 runs free at the CPU clock and times the bits.
 */
#include <avr/io.h>
#include <avr/interrupt.h>
#include "hal.h"

typedef uint16_t cnt_t;
#define NOW()       TCNT1
#define BEFORE(t)   ((int16_t)(TCNT1 - (t)) < 0)
#define CNT_MASK    0xFFFFUL
#define CYC_US      (F_CPU / 1000000UL)
#define RX_EARLY    16
#define MIN_BIT     100         /* 160000 baud at 16 MHz */
#define IRQ_OFF()   uint8_t sreg_ = SREG; cli()
#define IRQ_ON()    SREG = sreg_

#if defined(__AVR_ATmega328P__)
/* D10 PB2 RESET, D11 PB3 MOSI, D12 PB4 MISO, D13 PB5 SCK, D6 PD6 UPDI */
const uint8_t hal_board = BOARD_UNO;
#define BUF_SIZE 1024
#define RST_PORT PORTB
#define RST_DDR  DDRB
#define RST_BIT  2
#define MOSI_PORT PORTB
#define MOSI_DDR DDRB
#define MOSI_BIT 3
#define MISO_PIN PINB
#define MISO_PORT PORTB
#define MISO_DDR DDRB
#define MISO_BIT 4
#define SCK_PORT PORTB
#define SCK_DDR  DDRB
#define SCK_BIT  5
#define UPDI_PORT PORTD
#define UPDI_DDR DDRD
#define UPDI_PINR PIND
#define UPDI_BIT 6
#elif defined(__AVR_ATmega32U4__)
/* D10 PB6 RESET, D11 PB7 MOSI, D12 PD6 MISO, D13 PC7 SCK, D6 PD7 UPDI */
#include "usb.h"
#include "system.h"
const uint8_t hal_board = BOARD_LEONARDO;
#define BUF_SIZE 1024
#define RST_PORT PORTB
#define RST_DDR  DDRB
#define RST_BIT  6
#define MOSI_PORT PORTB
#define MOSI_DDR DDRB
#define MOSI_BIT 7
#define MISO_PIN PIND
#define MISO_PORT PORTD
#define MISO_DDR DDRD
#define MISO_BIT 6
#define SCK_PORT PORTC
#define SCK_DDR  DDRC
#define SCK_BIT  7
#define UPDI_PORT PORTD
#define UPDI_DDR DDRD
#define UPDI_PINR PIND
#define UPDI_BIT 7
#else
#error "hal_avr.c: ATmega328P or ATmega32U4"
#endif

const uint16_t hal_buf_size = BUF_SIZE;
uint8_t hal_buf[BUF_SIZE];

#define SETB(r, b, x) do { if (x) (r) |= _BV(b); else (r) &= (uint8_t)~_BV(b); } while (0)
#define MOSI_SET(x)   SETB(MOSI_PORT, MOSI_BIT, x)
#define SCK_SET(x)    SETB(SCK_PORT, SCK_BIT, x)
#define MISO_IN()     (MISO_PIN & _BV(MISO_BIT))
#define UPDI_HIGH()   (UPDI_PORT |= _BV(UPDI_BIT))
#define UPDI_LOW()    (UPDI_PORT &= (uint8_t)~_BV(UPDI_BIT))
#define UPDI_DRIVE()  (UPDI_DDR |= _BV(UPDI_BIT))
#define UPDI_LISTEN() do { UPDI_DDR &= (uint8_t)~_BV(UPDI_BIT); UPDI_HIGH(); } while (0)
#define UPDI_IN()     (UPDI_PINR & _BV(UPDI_BIT))

#include "updi_bits.h"

void isp_pins(uint8_t on)
{
    if (on) {
        RST_PORT &= (uint8_t)~_BV(RST_BIT);
        RST_DDR |= _BV(RST_BIT);
        SCK_SET(0);
        MOSI_SET(0);
        SCK_DDR |= _BV(SCK_BIT);
        MOSI_DDR |= _BV(MOSI_BIT);
        MISO_DDR &= (uint8_t)~_BV(MISO_BIT);
        MISO_PORT &= (uint8_t)~_BV(MISO_BIT);
    } else {
        RST_DDR &= (uint8_t)~_BV(RST_BIT);
        SCK_DDR &= (uint8_t)~_BV(SCK_BIT);
        MOSI_DDR &= (uint8_t)~_BV(MOSI_BIT);
        RST_PORT &= (uint8_t)~_BV(RST_BIT);
        SCK_SET(0);
        MOSI_SET(0);
    }
}

void isp_reset(uint8_t level)
{
    SETB(RST_PORT, RST_BIT, level);
}

void updi_release(void)
{
    UPDI_DDR &= (uint8_t)~_BV(UPDI_BIT);
    UPDI_LOW();
}

#if defined(__AVR_ATmega328P__)
void hal_init(void)
{
    UBRR0 = 16;                         /* 115200 baud with U2X (as the Arduino core) */
    UCSR0A = _BV(U2X0);
    UCSR0B = _BV(RXEN0) | _BV(TXEN0);
    UCSR0C = _BV(UCSZ01) | _BV(UCSZ00);
    TCCR1A = 0;
    TCCR1B = _BV(CS10);
    UPDI_LISTEN();
}

uint8_t hal_getc(void)
{
    while (!(UCSR0A & _BV(RXC0)))
        ;
    return UDR0;
}

void hal_write(const uint8_t *data, uint16_t n)
{
    while (n--) {
        while (!(UCSR0A & _BV(UDRE0)))
            ;
        UDR0 = *data++;
    }
}

void hal_flush(void)
{
}
#else
void hal_init(void)
{
    system_init();
    usb_init();
    TCCR1A = 0;
    TCCR1B = _BV(CS10);
    UPDI_LISTEN();
    sei();
}

uint8_t hal_getc(void)
{
    int c;
    hal_flush();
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
    usb_flush();
}
#endif
