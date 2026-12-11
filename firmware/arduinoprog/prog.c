/*
 * prog.c - SimpleAVR's programmer firmware for Arduino boards (ISP and UPDI).
 *
 * The PC sends a command byte and its arguments (16 / 32 bit values little endian),
 * the board answers each command:
 *
 *   'I'                 -> "SAVRPROG", version, board, buffer size (16 bit)
 *   'S' half_us(16)     -> 0      ISP: SCK half period in microseconds (0: fastest)
 *   'E' on(8)           -> 0      ISP: pins on (RESET low, SCK low) or released
 *   'R' level(8)        -> 0      ISP: RESET level
 *   'X' n(16) data[n]   -> n bytes: what MISO returned for each byte
 *   'W' n(16) data[n]   -> 0      as 'X' without the answer bytes
 *   'U' baud(32)        -> 0 / 1  UPDI: bit rate (1: out of range)
 *   'B' ms(16)          -> 0      UPDI: the line low for ms (a BREAK)
 *   'T' n(16) data[n]   -> m(16) m bytes: sends data, then returns what the target
 *                                answered until the line stayed idle (echo not included)
 *   'Z'                 -> 0      every pin released
 *   anything else       -> 0xFF
 *
 * n is at most the buffer size; more bytes are read and dropped (MISO answers 0xFF).
 */
#include "hal.h"

#define PROG_VERSION 1

static uint16_t get16(void)
{
    uint16_t v = hal_getc();
    return (uint16_t)(v | ((uint16_t)hal_getc() << 8));
}

static void reply(uint8_t b)
{
    hal_write(&b, 1);
}

static uint16_t get_data(uint16_t n)
{
    uint16_t i;
    for (i = 0; i < n; i++) {
        uint8_t b = hal_getc();
        if (i < hal_buf_size)
            hal_buf[i] = b;
    }
    return n < hal_buf_size ? n : hal_buf_size;
}

int main(void)
{
    hal_init();
    for (;;) {
        uint8_t c = hal_getc();
        switch (c) {
        case 'I': {
            static const uint8_t id[12] = {'S', 'A', 'V', 'R', 'P', 'R', 'O', 'G', PROG_VERSION,
                                           0, 0, 0};
            uint8_t v[12];
            uint8_t i;
            for (i = 0; i < 12; i++)
                v[i] = id[i];
            v[9] = hal_board;
            v[10] = (uint8_t)hal_buf_size;
            v[11] = (uint8_t)(hal_buf_size >> 8);
            hal_write(v, 12);
            break;
        }
        case 'S':
            isp_set_delay(get16());
            reply(0);
            break;
        case 'E':
            isp_pins(hal_getc());
            reply(0);
            break;
        case 'R':
            isp_reset(hal_getc());
            reply(0);
            break;
        case 'X':
        case 'W': {
            uint16_t n = get16(), k = get_data(n), i;
            for (i = 0; i < k; i++)
                hal_buf[i] = isp_byte(hal_buf[i]);
            if (c == 'X') {
                hal_write(hal_buf, k);
                for (i = k; i < n; i++)
                    reply(0xFF);
            } else {
                reply(0);
            }
            break;
        }
        case 'U': {
            uint32_t b = get16();
            b |= (uint32_t)get16() << 16;
            reply(updi_set_baud(b));
            break;
        }
        case 'B':
            updi_break(get16());
            reply(0);
            break;
        case 'T': {
            uint16_t k = get_data(get16()), m;
            uint8_t hdr[2];
            updi_tx(hal_buf, k);
            m = updi_rx(hal_buf, hal_buf_size);
            hdr[0] = (uint8_t)m;
            hdr[1] = (uint8_t)(m >> 8);
            hal_write(hdr, 2);
            hal_write(hal_buf, m);
            break;
        }
        case 'Z':
            isp_pins(0);
            updi_release();
            reply(0);
            break;
        default:
            reply(0xFF);
            break;
        }
        hal_flush();
    }
}
