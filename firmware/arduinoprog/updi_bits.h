/*
 * updi_bits.h - the bit timing of the bit-banged ISP and UPDI, shared by the boards.
 * The board defines before including it:
 *   cnt_t          the counter's type
 *   NOW()          a free running cycle counter (CPU clock)
 *   BEFORE(t)      NOW() has not reached t yet (wrap around taken care of)
 *   CNT_MASK       the counter's largest value
 *   CYC_US         CPU cycles per microsecond
 *   UPDI_HIGH() / UPDI_LOW() / UPDI_DRIVE() / UPDI_LISTEN() / UPDI_IN()
 *   MOSI_SET(x) / SCK_SET(x) / MISO_IN()
 *   IRQ_OFF() / IRQ_ON()
 *   RX_EARLY       cycles to sample earlier: what the start bit search and the wait
 *                  loops lag behind (measured in the simulator for the AVR)
 *   MIN_BIT        the shortest bit in cycles the loops keep up with
 * Deadlines are kept in 1/16 cycles so that the bit time of any baud rate averages out.
 */
static uint32_t bit16;          /* one UPDI bit in 1/16 cycles */
static uint32_t t_acc;          /* the next deadline in 1/16 cycles */
static uint16_t isp_half;

static void wait_until(cnt_t t)
{
    while (BEFORE(t))
        ;
}

static void tick(void)
{
    t_acc += bit16;
    wait_until((cnt_t)(t_acc >> 4));
}

static void delay_us(uint16_t us)
{
    cnt_t t = NOW();
    while (us--) {
        t = (cnt_t)(t + CYC_US);
        wait_until(t);
    }
}

void isp_set_delay(uint16_t half_us)
{
    isp_half = half_us;
}

uint8_t isp_byte(uint8_t out)
{
    uint8_t i, r = 0;
    for (i = 0; i < 8; i++) {
        MOSI_SET(out & 0x80);
        out <<= 1;
        if (isp_half)
            delay_us(isp_half);
        SCK_SET(1);
        if (isp_half)
            delay_us(isp_half);
        r = (uint8_t)(r << 1);
        if (MISO_IN())
            r |= 1;
        SCK_SET(0);
    }
    return r;
}

uint8_t updi_set_baud(uint32_t baud)
{
    uint32_t b;
    if (baud == 0)
        return 1;
    b = (uint32_t)((F_CPU * 16ULL) / baud);
    if (b < MIN_BIT * 16UL || (b >> 4) > (CNT_MASK >> 2))   /* too fast / too slow */
        return 1;
    bit16 = b;
    return 0;
}

void updi_break(uint16_t ms)
{
    UPDI_LOW();
    UPDI_DRIVE();
    while (ms--)
        delay_us(1000);
    UPDI_HIGH();
    delay_us(100);
    UPDI_LISTEN();
}

static void tx_byte(uint8_t b)
{
    uint8_t i, par = 0;
    UPDI_LOW();                         /* start bit */
    tick();
    for (i = 0; i < 8; i++) {
        if (b & 1) {
            UPDI_HIGH();
            par ^= 1;
        } else {
            UPDI_LOW();
        }
        b >>= 1;
        tick();
    }
    if (par)                            /* even parity */
        UPDI_HIGH();
    else
        UPDI_LOW();
    tick();
    UPDI_HIGH();                        /* two stop bits */
    tick();
    tick();
}

void updi_tx(const uint8_t *data, uint16_t n)
{
    if (!bit16)
        updi_set_baud(115200);
    IRQ_OFF();
    UPDI_HIGH();
    UPDI_DRIVE();
    t_acc = (uint32_t)NOW() << 4;
    tick();
    while (n--)
        tx_byte(*data++);
    UPDI_LISTEN();
    IRQ_ON();
}

/* waits up to `bits` bit times for a start bit: 1 when one came; t_acc is then set to
   the middle of the start bit. The loop only reads the counter and the pin, so the edge
   is known to a few cycles. */
static uint8_t wait_start(uint16_t bits)
{
    cnt_t bitc = (cnt_t)(bit16 >> 4), end = (cnt_t)(NOW() + bitc), now;
    while (bits) {
        now = NOW();
        if (!UPDI_IN()) {
            t_acc = ((uint32_t)now << 4) + (bit16 >> 1) - (RX_EARLY << 4);
            return 1;
        }
        if (!BEFORE(end)) {
            end = (cnt_t)(end + bitc);
            bits--;
        }
    }
    return 0;
}

uint16_t updi_rx(uint8_t *data, uint16_t max)
{
    uint16_t n = 0, idle = 400;         /* the target's guard time: up to 128 bits */
    uint8_t i, b;
    IRQ_OFF();
    while (wait_start(idle)) {
        b = 0;
        for (i = 0; i < 8; i++) {
            tick();
            b >>= 1;
            if (UPDI_IN())
                b |= 0x80;
        }
        tick();                         /* parity */
        tick();                         /* the first stop bit */
        if (n < max)
            data[n++] = b;
        idle = 40;
    }
    IRQ_ON();
    return n;
}
