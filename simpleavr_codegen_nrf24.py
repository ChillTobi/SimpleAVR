"""nRF24L01(+) 2.4 GHz radio driver for the code generators.

One driver for every target: it sits on the SPI master that the settings already make
(the SPI, the USI of an ATtiny, SPI0 / SPI1 of the AVR Dx, the SERCOM SPI of the SAMD21)
and drives CE and CSN through GPIO outputs with labels; IRQ is an optional GPIO input.
Made: nrf24.c / nrf24.h.

The generators call defaults(), used(cfg), check(gen, cfg), generate(gen, cfg, f_cpu)
as for simpleavr_codegen_ssd1306.
"""
import simpleavr_codegen_ssd1306 as ssd

KEY, HEADER, INIT, NAME = "nrf24", "nrf24.h", "nrf24_init();", "the radio"
TASK = "nrf24_task();"

RATES = (("250k", "250 kbit/s (nRF24L01+ only, longest range)"), ("1M", "1 Mbit/s"),
         ("2M", "2 Mbit/s"))
POWERS = ((0, "-18 dBm"), (1, "-12 dBm"), (2, "-6 dBm"), (3, "0 dBm"))
RETRY_DELAYS = tuple(range(250, 4001, 250))


def defaults():
    return {"on": False, "bus": "", "channel": 76, "rate": "1M", "power": 3, "aw": 5,
            "tx_addr": "E7E7E7E7E7", "rx_addr": "C2C2C2C2C2", "dynamic": True,
            "payload": 32, "autoack": True, "retries": 15, "retry_delay": 1500, "crc": 2,
            "ce": "NRF_CE", "csn": "NRF_CSN", "irq": ""}


def used(cfg):
    return bool(cfg.get("nrf24", {}).get("on"))


def buses(gen, cfg):
    """[(instance, 'spi', text)]: the SPI masters of the settings."""
    return [b for b in ssd.buses(gen, cfg) if b[1] == "spi"]


def bus(gen, cfg):
    bs = buses(gen, cfg)
    want = cfg["nrf24"]["bus"]
    for i, _, _ in bs:
        if i == want:
            return i
    if not want and bs:
        return bs[0][0]
    return None


def _labels(gen, cfg, func):
    pins = gen.target_pins(cfg["target"])
    return {pc["label"]: p for p, pc in cfg["pins"].items()
            if p in pins and pc["func"] == func and pc.get("label")}


def parse_addr(text, width):
    """The address bytes (LSB first, as sent) of a hex text 'E7E7E7E7E7' (MSB first),
    or None."""
    t = text.strip().replace(" ", "").replace(":", "")
    if t.lower().startswith("0x"):
        t = t[2:]
    if len(t) != 2 * width:
        return None
    try:
        b = bytes.fromhex(t)
    except ValueError:
        return None
    return list(reversed(b))


def check(gen, cfg, f_cpu=None, ram=None):
    if not used(cfg):
        return []
    n = cfg["nrf24"]
    out = []
    b = bus(gen, cfg)
    if b is None:
        if n["bus"]:
            out.append(("error", f"nRF24L01: {n['bus'].upper()} is not in use as SPI master; "
                        "choose another bus on the nRF24L01 page or set its pins."))
        else:
            out.append(("error", "nRF24L01: the radio needs an SPI master (SCK, MOSI, MISO); "
                        "give the SPI its pins first."))
        return out
    outs = _labels(gen, cfg, "gpio_out")
    for key, what in (("ce", "CE"), ("csn", "CSN")):
        if not n[key] or n[key] not in outs:
            out.append(("error", f"nRF24L01: no GPIO output with the label "
                        f"'{n[key] or 'NRF_' + what}' for {what}."))
    if n["irq"] and n["irq"] not in _labels(gen, cfg, "gpio_in"):
        out.append(("warning", f"nRF24L01: no GPIO input with the label '{n['irq']}': "
                    "nrf24_irq() is not made; the driver polls the STATUS register."))
    sp = cfg.get(b, {})
    if sp.get("mode", 0) != 0:
        out.append(("error", f"nRF24L01: {b.upper()} mode {sp.get('mode')}; the radio takes "
                    "SPI mode 0."))
    if sp.get("order", "msb") != "msb":
        out.append(("error", f"nRF24L01: {b.upper()} sends LSB first; the radio takes MSB "
                    "first."))
    miso = {"mega": "miso", "samd": "spi_miso"}.get(ssd._kind(gen), f"{b}_miso")
    allf = {pc["func"] for p, pc in cfg["pins"].items()
            if p in gen.target_pins(cfg["target"])}
    if miso in [f for p in gen.target_pins(cfg["target"])
                for f in gen.pin_functions(cfg["target"], p)] and miso not in allf:
        out.append(("error", f"nRF24L01: {b.upper()} has no MISO pin; the driver reads the "
                    "radio's registers and payloads."))
    for key, what in (("tx_addr", "TX address"), ("rx_addr", "RX address")):
        if parse_addr(n[key], n["aw"]) is None:
            out.append(("error", f"nRF24L01: the {what} '{n[key]}' is not {n['aw']} bytes in "
                        "hex (for example E7E7E7E7E7)."))
    if not 0 <= n["channel"] <= 125:
        out.append(("error", "nRF24L01: the channel is 0 to 125 (2400 + channel MHz)."))
    if ssd.used(cfg) and ssd.bus(gen, cfg) == (b, "spi") and \
            cfg["ssd1306"]["cs"] not in outs:
        out.append(("error", f"nRF24L01 and the SSD1306 share {b.upper()}: the display needs "
                    "its own CS pin (a GPIO output with the CS label of the SSD1306 page)."))
    if n["rate"] == "250k":
        out.append(("warning", "nRF24L01: 250 kbit/s works only with the nRF24L01+ (not the "
                    "first nRF24L01)."))
    if n["dynamic"] and not n["autoack"]:
        out.append(("error", "nRF24L01: the dynamic length needs auto acknowledge (DYNPD "
                    "works only on pipes with EN_AA)."))
    return out


def generate(gen, cfg, f_cpu):
    """{'nrf24.h', 'nrf24.c'} or {} when the driver is off or has no bus."""
    if not used(cfg):
        return {}
    inst = bus(gen, cfg)
    if inst is None:
        return {}
    n = cfg["nrf24"]
    outs = _labels(gen, cfg, "gpio_out")
    ce = n["ce"] if n["ce"] in outs else None
    csn = n["csn"] if n["csn"] in outs else None
    irq = n["irq"] if n["irq"] and n["irq"] in _labels(gen, cfg, "gpio_in") else None
    aw = n["aw"]
    tx = parse_addr(n["tx_addr"], aw) or [0xE7] * aw
    rx = parse_addr(n["rx_addr"], aw) or [0xC2] * aw
    rf = {"250k": 0x20, "1M": 0x00, "2M": 0x08}[n["rate"]] | (n["power"] & 3) << 1
    crc = 0x08 | (0x04 if n["crc"] == 2 else 0)
    if n["autoack"] and n["crc"] == 0:
        crc = 0x08                              # auto acknowledge needs CRC
    retr = ((max(250, min(4000, n["retry_delay"])) // 250 - 1) << 4) | (n["retries"] & 15) \
        if n["autoack"] else 0
    dyn = bool(n["dynamic"])
    pl = max(1, min(32, n["payload"]))
    hx = lambda v: ", ".join(f"0x{x:02X}" for x in v)       # noqa: E731

    hh = [f"/* nrf24.h: nRF24L01(+) radio on {inst.upper()}. Made by the SimpleAVR code "
          "generator. */", "#ifndef NRF24_H", "#define NRF24_H", "", "#include <stdint.h>", "",
          f"#define NRF24_CHANNEL      {n['channel']}        /* 2400 + channel MHz */",
          f"#define NRF24_ADDR_WIDTH   {aw}",
          f"#define NRF24_PAYLOAD      {pl}        /* " +
          ("the most bytes of a packet (dynamic length) */" if dyn else
           "bytes in every packet (fixed length) */"),
          f"#define NRF24_DYNAMIC      {1 if dyn else 0}",
          f"#define NRF24_AUTOACK      {1 if n['autoack'] else 0}", "",
          "/* Nothing waits: the work goes on in nrf24_task() (main.c calls it) on the time base. */",
          "#define NRF24_STARTING 0                 /* nrf24_state(): powering up (100 ms + 5 ms) */",
          "#define NRF24_READY    1",
          "#define NRF24_NONE     2                 /* no radio answered on the SPI */", "",
          "/* Call after system_init(): starts the radio (standby, not listening) and returns. */",
          "void nrf24_init(void);",
          "void nrf24_task(void);              /* call in the main loop */",
          "uint8_t nrf24_state(void);", "",
          "/* send one packet (len 1..NRF24_PAYLOAD; with a fixed length the rest is filled",
          "   with 0) to the TX address: the packet is copied, 0 queued, 1 the last one is still",
          "   going out. nrf24_busy() is 1 until it is out; then nrf24_sent() tells: 1 sent (and",
          "   acknowledged with auto acknowledge), 2 no acknowledge after the retries, 3 time-out",
          "   (0: nothing yet). The radio goes back to listening if it was. */",
          "uint8_t nrf24_send(const void *data, uint8_t len);",
          "uint8_t nrf24_busy(void);", "uint8_t nrf24_sent(void);",
          "void nrf24_listen(void);            /* receive mode (CE high), when the radio is ready */",
          "void nrf24_standby(void);           /* stop listening (standby-I) */",
          "void nrf24_power_down(void);        /* about 1 uA; nrf24_listen() or nrf24_send()",
          "                                       powers it up again (5 ms) */",
          "/* a packet is waiting: its pipe + 1 (1: pipe 0 = TX address, 2: pipe 1 = RX",
          "   address), 0: none */",
          "uint8_t nrf24_available(void);",
          "/* the waiting packet into buf (up to max bytes): its length, 0: none */",
          "uint8_t nrf24_read(void *buf, uint8_t max);", "",
          "void nrf24_set_channel(uint8_t ch);",
          "void nrf24_set_tx_address(const uint8_t *addr);   /* NRF24_ADDR_WIDTH bytes, LSB first */",
          "void nrf24_set_rx_address(const uint8_t *addr);   /* pipe 1 */",
          "uint8_t nrf24_carrier(void);        /* 1: more than -64 dBm on the channel (RPD, nRF24L01+) */",
          "uint8_t nrf24_lost(void);           /* packets lost (PLOS_CNT, reset by nrf24_set_channel) */",
          "uint8_t nrf24_status(void);",
          "uint8_t nrf24_read_reg(uint8_t reg);",
          "void nrf24_write_reg(uint8_t reg, uint8_t value);",
          "void nrf24_flush_rx(void);", "void nrf24_flush_tx(void);"]
    if irq:
        hh += ['#include "gpio.h"',
               f"#define nrf24_irq()  ({irq}_read() == 0)   /* IRQ low: something happened */"]
    hh += ["", "#endif", ""]

    cc = ["/* nrf24.c: nRF24L01(+) radio driver. Made by the SimpleAVR code generator. */",
          '#include "nrf24.h"', '#include "system.h"', '#include "gpio.h"',
          f'#include "{inst}.h"', '#include "timebase.h"', "",
          "/* the radio's times: power-on reset, crystal start-up, a packet with its retries */",
          "#define POWER_ON_MS 100", "#define CRYSTAL_MS  5", "#define TX_LIMIT_MS 100", "",
          "/* registers and commands */",
          "#define CONFIG 0x00", "#define EN_AA 0x01", "#define EN_RXADDR 0x02",
          "#define SETUP_AW 0x03", "#define SETUP_RETR 0x04", "#define RF_CH 0x05",
          "#define RF_SETUP 0x06", "#define STATUS 0x07", "#define OBSERVE_TX 0x08",
          "#define RPD 0x09", "#define RX_ADDR_P0 0x0A", "#define RX_ADDR_P1 0x0B",
          "#define TX_ADDR 0x10", "#define RX_PW_P0 0x11", "#define RX_PW_P1 0x12",
          "#define FIFO_STATUS 0x17", "#define DYNPD 0x1C", "#define FEATURE 0x1D",
          "#define R_RX_PAYLOAD 0x61", "#define R_RX_PL_WID 0x60", "#define W_TX_PAYLOAD 0xA0",
          "#define W_TX_PAYLOAD_NOACK 0xB0", "#define FLUSH_TX 0xE1", "#define FLUSH_RX 0xE2",
          "#define NOP 0xFF", "#define RX_DR 0x40", "#define TX_DS 0x20", "#define MAX_RT 0x10",
          "", f"#define CONFIG_BASE 0x{crc:02X}    /* CRC {'on, ' + str(2 if crc & 4 else 1) + ' byte(s)'} */",
          "#define PWR_UP 0x02", "#define PRIM_RX 0x01", "",
          f"static const uint8_t tx_addr[{aw}] = {{{hx(tx)}}};",
          f"static const uint8_t rx_addr[{aw}] = {{{hx(rx)}}};",
          "static uint8_t listening;", ""]
    cc += ["static uint8_t xfer(uint8_t b) { return " + f"{inst}_transfer(b); }}", "",
           "/* one command with len bytes out of tx (or 0xFF) into rx (if not 0) */",
           "static uint8_t cmd(uint8_t c, const uint8_t *tx, uint8_t *rx, uint8_t len)", "{",
           f"    {csn}_low();" if csn else "", "    uint8_t st = xfer(c);",
           "    for (uint8_t i = 0; i < len; i++) {",
           "        uint8_t v = xfer(tx ? tx[i] : 0xFF);", "        if (rx)", "            rx[i] = v;",
           "    }", f"    {csn}_high();" if csn else "", "    return st;", "}", "",
           "uint8_t nrf24_read_reg(uint8_t reg)", "{", "    uint8_t v;",
           "    cmd((uint8_t)(reg & 0x1F), 0, &v, 1);", "    return v;", "}", "",
           "void nrf24_write_reg(uint8_t reg, uint8_t value)", "{",
           "    cmd((uint8_t)(0x20 | (reg & 0x1F)), &value, 0, 1);", "}", "",
           "static void write_addr(uint8_t reg, const uint8_t *a)", "{",
           "    cmd((uint8_t)(0x20 | reg), a, 0, NRF24_ADDR_WIDTH);", "}", "",
           "uint8_t nrf24_status(void) { return cmd(NOP, 0, 0, 0); }",
           "void nrf24_flush_rx(void) { cmd(FLUSH_RX, 0, 0, 0); }",
           "void nrf24_flush_tx(void) { cmd(FLUSH_TX, 0, 0, 0); }",
           "uint8_t nrf24_carrier(void) { return nrf24_read_reg(RPD) & 1; }",
           "uint8_t nrf24_lost(void) { return nrf24_read_reg(OBSERVE_TX) >> 4; }", "",
           "void nrf24_set_channel(uint8_t ch) { nrf24_write_reg(RF_CH, ch & 0x7F); }",
           "void nrf24_set_rx_address(const uint8_t *addr) { write_addr(RX_ADDR_P1, addr); }", "",
           "/* pipe 0 takes the acknowledge: it has the TX address too */",
           "void nrf24_set_tx_address(const uint8_t *addr)", "{",
           "    write_addr(TX_ADDR, addr);", "    write_addr(RX_ADDR_P0, addr);", "}", "",
           "static void configure(void)", "{"]
    cc += ["    nrf24_write_reg(SETUP_AW, " + str(aw - 2) + ");",
           "    nrf24_write_reg(CONFIG, CONFIG_BASE);",
           f"    nrf24_write_reg(EN_AA, 0x{0x03 if n['autoack'] else 0:02X});",
           "    nrf24_write_reg(EN_RXADDR, 0x03);   /* pipes 0 and 1 */",
           f"    nrf24_write_reg(SETUP_RETR, 0x{retr:02X});   /* " +
           (f"{n['retries']} retries, {n['retry_delay']} us apart" if n["autoack"] else
            "no retries") + " */",
           "    nrf24_write_reg(RF_CH, NRF24_CHANNEL);",
           f"    nrf24_write_reg(RF_SETUP, 0x{rf:02X});   /* {n['rate']}bit/s, "
           f"{dict(POWERS)[n['power']]} */"]
    if dyn:
        cc += ["    nrf24_write_reg(FEATURE, 0x05);     /* dynamic length, send without acknowledge */",
               "    nrf24_write_reg(DYNPD, 0x03);"]
    else:
        cc += ["    nrf24_write_reg(FEATURE, 0x01);     /* send without acknowledge */",
               "    nrf24_write_reg(DYNPD, 0x00);",
               "    nrf24_write_reg(RX_PW_P0, NRF24_PAYLOAD);", "    nrf24_write_reg(RX_PW_P1, NRF24_PAYLOAD);"]
    cc += ["    nrf24_set_tx_address(tx_addr);", "    nrf24_set_rx_address(rx_addr);",
           "    nrf24_flush_rx();", "    nrf24_flush_tx();",
           "    nrf24_write_reg(STATUS, RX_DR | TX_DS | MAX_RT);", "}", "",
           "static uint8_t state;                  /* NRF24_STARTING / READY / NONE */",
           "static uint8_t step;                   /* of the start: 0 power-on reset, 1 crystal */",
           "static uint8_t powered, want_rx, listening;",
           "static uint8_t tx_state;               /* 0 idle, 1 queued, 2 on the air */",
           "static uint8_t tx_result, tx_len;", "static uint8_t txbuf[NRF24_PAYLOAD];",
           "static uint32_t at, tx_limit;          /* millis(): ready again / give up */", "",
           "uint8_t nrf24_state(void) { return state; }",
           "uint8_t nrf24_busy(void) { return tx_state != 0; }",
           "uint8_t nrf24_sent(void) { return tx_state ? 0 : tx_result; }", "",
           "void nrf24_init(void)", "{"]
    if ce:
        cc.append(f"    {ce}_low();")
    if csn:
        cc.append(f"    {csn}_high();")
    cc += ["    state = NRF24_STARTING;", "    step = 0;", "    powered = 0;", "    listening = 0;",
           "    tx_state = 0;", "    tx_result = 0;", "    at = millis() + POWER_ON_MS;", "}", "",
           "static void power_up(void)", "{", "    nrf24_write_reg(CONFIG, CONFIG_BASE | PWR_UP);",
           "    powered = 1;", "    at = millis() + CRYSTAL_MS;         /* start-up of the crystal: 1.5 ms (5 ms) */", "}", "",
           "static void start_rx(void)", "{",
           "    nrf24_write_reg(CONFIG, CONFIG_BASE | PWR_UP | PRIM_RX);",
           "    nrf24_write_reg(STATUS, RX_DR | TX_DS | MAX_RT);"]
    cc += [f"    {ce}_high();" if ce else "", "    listening = 1;", "}", "",
           "void nrf24_listen(void) { want_rx = 1; }", "",
           "void nrf24_standby(void)", "{", "    want_rx = 0;", "    if (tx_state == 2)",
           "        return;                         /* after the packet */",
           f"    {ce}_low();" if ce else "",
           "    if (powered)", "        nrf24_write_reg(CONFIG, CONFIG_BASE | PWR_UP);", "    listening = 0;", "}", "",
           "void nrf24_power_down(void)", "{", "    want_rx = 0;", f"    {ce}_low();" if ce else "",
           "    nrf24_write_reg(CONFIG, CONFIG_BASE);", "    powered = 0;", "    listening = 0;",
           "    if (tx_state == 2) {", "        tx_state = 0;", "        tx_result = 3;", "    }", "}", "",
           "uint8_t nrf24_send(const void *data, uint8_t len)", "{",
           "    const uint8_t *p = (const uint8_t *)data;", "    if (tx_state)", "        return 1;",
           "    if (len > NRF24_PAYLOAD)", "        len = NRF24_PAYLOAD;",
           "    for (uint8_t i = 0; i < len; i++)", "        txbuf[i] = p[i];", "    tx_len = len;",
           "    tx_result = 0;", "    tx_state = 1;", "    return 0;", "}", "",
           "/* the packet goes to the TX FIFO, CE high sends it */",
           "static void start_tx(void)", "{"]
    if ce:
        cc.append(f"    {ce}_low();")
    cc += ["    listening = 0;", "    nrf24_write_reg(CONFIG, CONFIG_BASE | PWR_UP);   /* TX */",
           "    nrf24_flush_tx();", "    nrf24_write_reg(STATUS, TX_DS | MAX_RT);"]
    cc += [f"    {csn}_low();" if csn else "",
           f"    xfer({'W_TX_PAYLOAD' if n['autoack'] else 'W_TX_PAYLOAD_NOACK'});",
           "    for (uint8_t i = 0; i < tx_len; i++)", "        xfer(txbuf[i]);"]
    if not dyn:
        cc += ["    for (uint8_t i = tx_len; i < NRF24_PAYLOAD; i++)", "        xfer(0);"]
    cc += [f"    {csn}_high();" if csn else "",
           f"    {ce}_high();" if ce else "",
           "    tx_limit = millis() + TX_LIMIT_MS;  /* the longest: 16 tries of 4 ms */",
           "    tx_state = 2;", "}", "",
           "void nrf24_task(void)", "{", "    if (state == NRF24_STARTING) {", "        if (!time_reached(at))",
           "            return;", "        if (step == 0) {", "            configure();",
           f"            if (nrf24_read_reg(SETUP_AW) != {aw - 2}) {{",
           "                state = NRF24_NONE;     /* no radio */", "                return;", "            }",
           "            power_up();", "            step = 1;", "        } else {",
           "            state = NRF24_READY;", "        }", "        return;", "    }",
           "    if (state != NRF24_READY || !time_reached(at))", "        return;",
           "    if (tx_state == 2) {", "        uint8_t st = nrf24_status();", "        uint8_t r = 0;",
           "        if (st & TX_DS)", "            r = 1;", "        else if (st & MAX_RT)", "            r = 2;",
           "        else if (time_reached(tx_limit))", "            r = 3;", "        if (r) {"]
    cc += [f"            {ce}_low();" if ce else "",
           "            nrf24_write_reg(STATUS, TX_DS | MAX_RT);", "            if (r != 1)",
           "                nrf24_flush_tx();", "            tx_result = r;", "            tx_state = 0;", "        }",
           "        return;", "    }",
           "    if ((tx_state || want_rx) && !powered) {          /* wake it from power-down */",
           "        power_up();", "        return;", "    }",
           "    if (tx_state == 1)", "        start_tx();", "    else if (want_rx && !listening)", "        start_rx();", "}", "",
           "uint8_t nrf24_available(void)", "{",
           "    if (nrf24_read_reg(FIFO_STATUS) & 0x01)   /* RX_EMPTY */", "        return 0;",
           "    uint8_t pipe = (nrf24_status() >> 1) & 7;",
           "    return pipe < 6 ? (uint8_t)(pipe + 1) : 0;", "}", "",
           "uint8_t nrf24_read(void *buf, uint8_t max)", "{",
           "    uint8_t *b = (uint8_t *)buf;", "    if (!nrf24_available())", "        return 0;"]
    if dyn:
        cc += ["    uint8_t len;", "    cmd(R_RX_PL_WID, 0, &len, 1);",
               "    if (len == 0 || len > 32) {             /* broken: the datasheet says flush */",
               "        nrf24_flush_rx();", "        nrf24_write_reg(STATUS, RX_DR);",
               "        return 0;", "    }"]
    else:
        cc += ["    uint8_t len = NRF24_PAYLOAD;"]
    cc += [f"    {csn}_low();" if csn else "", "    xfer(R_RX_PAYLOAD);",
           "    for (uint8_t i = 0; i < len; i++) {", "        uint8_t v = xfer(0xFF);",
           "        if (i < max)", "            b[i] = v;", "    }",
           f"    {csn}_high();" if csn else "", "    nrf24_write_reg(STATUS, RX_DR);",
           "    return len < max ? len : max;", "}", ""]
    return {"nrf24.h": "\n".join(hh), "nrf24.c": "\n".join(ssd.drvlib.tidy(cc))}

