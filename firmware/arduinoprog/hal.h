/*
 * hal.h - what prog.c needs from a board: the link to the PC, the ISP pins (bit-banged
 * SPI) and the UPDI pin (bit-banged half duplex UART, 8E2).
 */
#ifndef HAL_H
#define HAL_H

#include <stdint.h>

/* boards (the 'I' answer) */
#define BOARD_UNO       1       /* Uno, Nano: ATmega328P, the USB serial chip at 115200 */
#define BOARD_LEONARDO  2       /* Leonardo, Micro: ATmega32U4, native USB */
#define BOARD_ZERO      3       /* Zero: ATSAMD21G18A, native USB */

extern const uint8_t hal_board;
extern const uint16_t hal_buf_size;
extern uint8_t hal_buf[];

void hal_init(void);
uint8_t hal_getc(void);                         /* waits for a byte from the PC */
void hal_write(const uint8_t *data, uint16_t n);
void hal_flush(void);

/* ISP: RESET D10, MOSI D11, MISO D12, SCK D13 */
void isp_pins(uint8_t on);                      /* on: RESET low, SCK / MOSI driven */
void isp_reset(uint8_t level);
void isp_set_delay(uint16_t half_us);           /* SCK half period, 0: as fast as it goes */
uint8_t isp_byte(uint8_t out);                  /* SPI mode 0, MSB first */

/* UPDI: D6, idle high (pull-up), a series resistor of about 1 kOhm to the target */
uint8_t updi_set_baud(uint32_t baud);           /* 0: done, 1: out of range */
void updi_release(void);                        /* input, pull-up off */
void updi_break(uint16_t ms);                   /* the line low for ms */
void updi_tx(const uint8_t *data, uint16_t n);
uint16_t updi_rx(uint8_t *data, uint16_t max);  /* the answer, until the line is idle */

#endif
