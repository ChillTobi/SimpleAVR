"""The code generator's window for the ATSAMD21G18A on the Arduino MKR WiFi 1010 and the
Arduino Zero: the board with its header pins (a click gives a pin its function), pages with the settings of
the peripherals (clocks, sleep, UART / SPI / I2C, TCC / TC timers, ADC, DAC, comparators,
DMA, events, RTC, I2S, NVM, USB), a preview of the code and Generate. The drawing, the pages and Generate are those of the AVR window
(simpleavr_codegen_ui), driven by simpleavr_codegen_samd."""

import os

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import (QWidget, QVBoxLayout, QGridLayout, QLabel, QComboBox, QLineEdit,
                             QCheckBox, QMenu)

import simpleavr_codegen_samd as sg
from simpleavr_codegen_ui import CodeGenWindow, Page, field_w, swatch

PAGES = (("pin", "Pin", None), ("system", "System", "#a0a0a0"),
         ("uart", "UART", "uart"), ("spi", "SPI", "spi"), ("i2c", "I2C", "i2c"),
         ("tcc0", "TCC0", "timer"), ("tcc1", "TCC1", "timer"), ("tcc2", "TCC2", "timer"),
         ("tc3", "TC3", "timer"), ("tc4", "TC4", "timer"), ("tc5", "TC5", "timer"),
         ("adc", "ADC", "analog"), ("dac", "DAC", "analog"), ("ac", "AC", "analog"),
         ("dma", "DMA", "#ffcc80"), ("evsys", "Events", "event"), ("rtc", "RTC", "clock"),
         ("i2s", "I2S", "audio"), ("nvm", "Memory", "#a0a0a0"), ("usb", "USB", "uart"),
         ("timebase", "Time base", "#90a4ae"), ("ssd1306", "OLED", "#80cbc4"), ("nrf24", "nRF24L01", "#ce93d8"), ("hd44780", "LCD", "#ffcc80"), ("ds18b20", "DS18B20", "#ef9a9a"), ("rtc_clock", "RTC", "#a5d6a7"), ("w25q", "SPI flash", "#b0bec5"), ("example", "Examples", "#fff59d"), ("code", "Code preview", None))


def func_color(fid):
    return sg.KIND_COLORS[sg.FUNCS[fid][2]]


class _FreqProxy:
    """cfg[t]['freq'] for an editable combo: reading gives the timer's frequency, writing
    fits prescaler and period to it."""

    def __init__(self, win, t):
        self.win, self.t = win, t

    def __getitem__(self, _key):
        return int(round(sg.timer_freq(self.win.cfg, self.t, self.win.f_cpu)))

    def __setitem__(self, _key, hz):
        real = sg.fit_timer(self.win.cfg, self.t, self.win.f_cpu, hz)
        self.win.status.setText(
            f"{self.t.upper()}: {sg.fmt_hz(hz)} cannot be reached" if real is None else
            f"{self.t.upper()}: prescaler {self.win.cfg[self.t]['presc']}, period "
            f"{self.win.cfg[self.t]['period']}: {sg.fmt_hz(real)}")


class SamdCodeGenWindow(CodeGenWindow):
    cg = sg
    PAGES = PAGES

    @staticmethod
    def page_shown(cfg, key):
        return True

    # ── project ──
    def load_project(self):
        prj = self.main.project if self.main is not None else None
        if prj is None:
            return
        self.save_config()
        self.path = sg.config_path(prj.path)
        board = (self.main._pstate().get("boot") or {}).get("board", "")
        target = (sg.targets_for(prj.device) or [("mkrwifi1010", "")])[0][0]
        if "Zero" in board:
            target = "zero"
        fresh = not os.path.exists(self.path)
        self.cfg = sg.default_config(target) if fresh else sg.load_config(self.path, target)
        self.cfg["system"]["found_headers"] = self._pack_style(prj)
        self.sel = None
        self._fill_targets()
        self.refresh()

    def _pack_style(self, prj):
        """The header style ('asf' / 'dfp3') of the device pack the project builds with."""
        try:
            flags = prj.arm_flags(self.main.cfg())
        except Exception:                       # noqa: BLE001 (no project / device)
            flags = []
        dirs = [flags[i + 1] for i, f in enumerate(flags[:-1]) if f == "-isystem"]
        for p in dirs:
            if os.path.isfile(os.path.join(p, "sam.h")):
                return sg.detect_header_style(p)
        return None

    def _fill_targets(self):
        dev = sg.device_of(self.cfg["target"])
        self.target.blockSignals(True)
        self.target.clear()
        for v, t in sg.targets_for(dev):
            self.target.addItem(t, v)
        self.target.blockSignals(False)
        self.legend.set_entries(sg.LEGEND, sg.KIND_COLORS)
        d = self.main.device() if hasattr(self.main, "device") else None
        ok = d is not None and d.name.lower() == dev
        self.dev_info.setText(sg.device_text(dev, d.flash_size if ok else None,
                                             d.sram_size if ok else None))

    def _target_changed(self, _i):
        t = self.target.currentData()
        if t and t != self.cfg["target"]:
            self.cfg = sg.retarget(self.cfg, t)
            if self.sel not in sg.target_pins(t):
                self.sel = None
            self.refresh()

    # ── pins ──
    def _pin_menu(self, pin, pos):
        if pin != self.sel:
            self._pin_name_changed()            # a typed name goes to the pin it was typed for
            self.pin_name.clearFocus()          # else the page keeps showing that text
        self.sel = pin
        self.view.sel = pin
        self.view.update()
        self._pin_page_refresh()
        m = QMenu(self)
        pc = self.cfg["pins"][pin]
        cur = pc["func"]
        tg = self.cfg["target"]
        head = m.addAction(f"{pin}  ({sg.board_name(tg, pin)})")
        head.setEnabled(False)
        m.addSeparator()
        entries = []
        ext, ain, _ = sg.PINS[pin]
        for fid in sg.pin_functions(tg, pin):
            if fid == "gpio_in":
                entries += [("gpio_in", "none", None, "GPIO input"),
                            ("gpio_in", "up", None, "GPIO input, pull-up"),
                            ("gpio_in", "down", None, "GPIO input, pull-down")]
            elif fid == "gpio_out":
                entries += [("gpio_out", None, 0, "GPIO output"),
                            ("gpio_out", None, 1, "GPIO output, starts high")]
            elif fid == "extint":
                entries.append((fid, None, None, f"External interrupt EXTINT{ext}"))
            elif fid == "ain":
                entries.append((fid, None, None, f"ADC input AIN{ain}"))
            else:
                entries.append((fid, None, None, sg.func_text(self.cfg, fid, pin=pin)))
        last_kind = None
        for fid, pull, level, text in entries:
            kind = "gpio" if fid.startswith("gpio") else "unused" if fid == "unused" else "per"
            if last_kind is not None and kind != last_kind:
                m.addSeparator()
            last_kind = kind
            a = m.addAction(QIcon(swatch(func_color(fid))), text)
            a.setCheckable(True)
            a.setChecked(fid == cur and (pull is None or pc["pull"] == pull) and
                         (level is None or int(pc["level"]) == level))
            a.triggered.connect(lambda _c=False, f=fid, pu=pull, lv=level:
                                self._set_pin(pin, f, pu, lv))
        m.addSeparator()
        m.addAction("Name and options", lambda: self._show_page("pin"))
        m.exec_(pos)

    def _page_pin(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 6, 10, 6)
        self.pin_title = QLabel()
        f = self.pin_title.font()
        f.setBold(True)
        f.setPointSize(f.pointSize() + 1)
        self.pin_title.setFont(f)
        lay.addWidget(self.pin_title)
        self.pin_alt = QLabel()
        self.pin_alt.setStyleSheet("color: #aab2bd;")
        self.pin_alt.setWordWrap(True)
        lay.addWidget(self.pin_alt)
        g = QGridLayout()
        g.setColumnStretch(0, 1)
        g.setVerticalSpacing(5)
        self.pin_func = QComboBox()
        self.pin_func.activated.connect(lambda _i: self._pin_func_changed())
        self.pin_name = QLineEdit()
        self.pin_name.setPlaceholderText("e.g. LED")
        self.pin_name.setToolTip("A C name: gpio.h gets NAME_high(), NAME_low(), NAME_toggle(), "
                                 "NAME_read(); board.h NAME_GROUP / NAME_PIN / NAME_MASK; ADC "
                                 "inputs ADC_CH_NAME")
        self.pin_name.editingFinished.connect(self._pin_name_changed)
        self.pin_level = QComboBox()
        self.pin_level.addItem("Low", 0)
        self.pin_level.addItem("High", 1)
        self.pin_level.activated.connect(
            lambda _i: self._pin_opt("level", self.pin_level.currentData()))
        self.pin_pullc = QComboBox()
        for v, t in sg.PULLS:
            self.pin_pullc.addItem(t, v)
        self.pin_pullc.activated.connect(
            lambda _i: self._pin_opt("pull", self.pin_pullc.currentData()))
        self.pin_sense = QComboBox()
        for v, t, _ in sg.SENSES:
            self.pin_sense.addItem(t, v)
        self.pin_sense.activated.connect(
            lambda _i: self._pin_opt("sense", self.pin_sense.currentData()))
        self.pin_rows = []
        for r, (lab, wid) in enumerate((("Function", self.pin_func), ("Name", self.pin_name),
                                        ("Output starts", self.pin_level),
                                        ("Pull resistor", self.pin_pullc),
                                        ("Interrupt on", self.pin_sense))):
            wid.setFixedWidth(field_w())
            lb = QLabel(lab)
            g.addWidget(lb, r, 0)
            g.addWidget(wid, r, 1, Qt.AlignRight)
            self.pin_rows.append((lb, wid))
        self.pin_filter = QCheckBox("Filter (majority of 3 samples)")
        self.pin_filter.toggled.connect(lambda v: self._pin_opt("filter", bool(v)))
        self.pin_drive = QCheckBox("Strong drive (DRVSTR)")
        self.pin_drive.toggled.connect(lambda v: self._pin_opt("drive", bool(v)))
        g.addWidget(self.pin_filter, 5, 0, 1, 2)
        g.addWidget(self.pin_drive, 6, 0, 1, 2)
        lay.addLayout(g)
        self.pin_note = QLabel()
        self.pin_note.setWordWrap(True)
        self.pin_note.setStyleSheet("color: #8fd3ff; padding-top: 6px;")
        lay.addWidget(self.pin_note)
        lay.addStretch(1)
        return w

    def _pin_page_refresh(self):
        pin = self.sel
        on = pin is not None and pin in sg.target_pins(self.cfg["target"])
        for lb, wid in self.pin_rows:
            lb.setVisible(on)
            wid.setVisible(on)
        self.pin_filter.setVisible(on)
        self.pin_drive.setVisible(on)
        if not on:
            self.pin_title.setText("Pin")
            self.pin_alt.setText("Click a pin in the drawing: a menu gives its function, this "
                                 "page its name and options.")
            self.pin_note.setText("")
            return
        tg = self.cfg["target"]
        pc = self.cfg["pins"][pin]
        f = pc["func"]
        ext, ain, _ = sg.PINS[pin]
        self.pin_title.setText(f"{pin} - {sg.BOARDS[tg][0]} {sg.board_name(tg, pin, '?')}")
        self.pin_alt.setText(sg.pin_alt(tg, pin))
        self.pin_func.blockSignals(True)
        self.pin_func.clear()
        for fid in sg.pin_functions(tg, pin):
            text = (f"External interrupt EXTINT{ext}" if fid == "extint" else
                    f"ADC input AIN{ain}" if fid == "ain" else sg.func_text(self.cfg, fid))
            self.pin_func.addItem(QIcon(swatch(func_color(fid))), text, fid)
        self.pin_func.setCurrentIndex(max(0, self.pin_func.findData(f)))
        self.pin_func.blockSignals(False)
        if not self.pin_name.hasFocus():
            self.pin_name.setText(pc["label"])
        self.pin_name.setEnabled(f != "unused")
        self.pin_level.setCurrentIndex(int(pc["level"]))
        self.pin_pullc.setCurrentIndex(max(0, self.pin_pullc.findData(pc["pull"])))
        self.pin_sense.setCurrentIndex(max(0, self.pin_sense.findData(pc["sense"])))
        for (lb, wid), en in zip(self.pin_rows[2:], (f in ("gpio_out", "uart_de"),
                                                     f in ("gpio_in", "extint", "evin"),
                                                     f in ("extint", "evin"))):
            lb.setEnabled(en)
            wid.setEnabled(en)
        for wid, val, en in ((self.pin_filter, pc["filter"], f in ("extint", "evin")),
                             (self.pin_drive, pc["drive"], f == "gpio_out")):
            wid.blockSignals(True)
            wid.setChecked(bool(val))
            wid.setEnabled(en)
            wid.blockSignals(False)
        notes = []
        if pin in sg.board_notes(tg):
            notes.append(f"{sg.BOARDS[tg][0]}: {sg.board_notes(tg)[pin]}.")
        nm = sg.pin_name(self.cfg, pin)
        if f in ("gpio_in", "gpio_out"):
            notes.append(f"gpio.h: {nm}_read()" + (f", {nm}_high(), {nm}_low(), "
                                                    f"{nm}_toggle()" if f == "gpio_out" else ""))
        elif f == "extint":
            notes.append(f"gpio.c: EIC_Handler() runs the user code extint_{nm}; "
                         f"gpio_extint_enable({ext}, 0 / 1).")
            others = [p for p in sg.target_pins(tg) if p != pin and sg.PINS[p][0] == ext]
            if others:
                notes.append(f"EXTINT{ext} is also at {', '.join(others)}: one pin at a time.")
        elif f == "ain":
            notes.append(f"adc.h: adc_read(ADC_CH_{nm.upper()}) (AIN{ain}).")
        elif "_wo" in f:
            t = sg.FUNCS[f][3]
            notes.append(f"{t.upper()} channel {sg.timer_channel(t, f)}: {t}_set_duty().")
        elif f == "evin":
            notes.append(f"EXTINT{ext} as an event generator (no interrupt): pick it on the "
                         "Events page or as a timer's capture / fault source. A capture of "
                         "period and pulse width needs the sense 'High level' or 'Low level'.")
        elif f == "uart_de":
            notes.append("RS-485 driver enable: high while the UART sends, low after the "
                         "last stop bit (UART page).")
        elif f.startswith("gclk_io"):
            g_ = int(f[-1])
            notes.append(f"Puts out generator {g_}" + (
                f": {sg.GENS[g_]}." if g_ in sg.GENS else
                " (its source and divider: System page)."))
        elif f.startswith("ac_ain"):
            notes.append(f"Comparator input {f[3:].upper()} (AC page).")
        elif f.startswith("ac_cmp"):
            notes.append(f"The output of comparator AC{f[-1]} (AC page).")
        elif f.startswith("i2s_"):
            notes.append("I2S (I2S page).")
        self.pin_note.setText("\n".join(notes))

    # ── pages ──
    def _page_system(self):
        p = Page(self, "System", "system.c / system.h: system_init() sets up the clocks, then "
                 "every part. The SAM-BA bootloader stays at 0x0000; the program starts at "
                 "0x2000.")
        d = lambda c: c["system"]                       # noqa: E731
        p.section("Clock")
        p.combo("System clock (GCLK0)", d, "clock", [(k, t) for k, t, _ in sg.CLOCKS],
                put=lambda c, v: sg.set_clock(c, v))

        def clock_hint(c):
            out = []
            if c["system"]["clock"] == "dfll":
                out.append("The DFLL48M follows the board's 32.768 kHz crystal (as the "
                           "Arduino core does); one flash wait state.")
            pf = self.project_f_cpu()
            if pf is not None and pf != self.f_cpu:
                out.append(f"The project's F_CPU is {sg.fmt_hz(pf)}; Generate sets it to "
                           f"{sg.fmt_hz(self.f_cpu)}.")
            return "<br>".join(out)
        p.info(clock_hint)
        p.edit_combo("XOSC frequency", d, "xosc_hz", (8_000_000, 12_000_000, 16_000_000,
                                                      24_000_000, 32_000_000), "",
                     vis=lambda c: c["system"]["clock"] == "xosc")
        p.check("XOSC: a crystal at XIN / XOUT (off: a clock at XIN)", d, "xosc_xtal",
                vis=lambda c: c["system"]["clock"] == "xosc",
                put=lambda c, v: (c["system"].__setitem__("xosc_xtal", v),
                                  sg.set_clock(c, c["system"]["clock"])))
        p.check("SysTick every 1 ms (system_millis(), system_delay_ms()); off: not started", d,
                "systick")
        p.section("Clock generators and outputs")
        srcs = [(k, t) for k, t, _ in sg.GEN_SRCS]
        for g_ in (6, 7):
            p.combo(f"GCLK{g_} source", lambda c, g_=g_: c["system"][f"gen{g_}"], "src", srcs,
                    en=lambda c, g_=g_: bool(sg.gclk_out(c, g_)))
            p.spin(f"GCLK{g_} divider", lambda c, g_=g_: c["system"][f"gen{g_}"], "div", 1, 255,
                   en=lambda c, g_=g_: bool(sg.gclk_out(c, g_)))

        def gens(c):
            plan = sg.gen_plan(c)
            rows = [f"GCLK0: the CPU clock, {sg.fmt_hz(sg.cpu_hz(c))}"]
            for g_, (src, div, why) in sorted(plan.items()):
                rows.append(f"GCLK{g_}: {src.upper()} / {div} = "
                            f"{sg.fmt_hz(sg.gen_src_hz(c, src) / div)} ({why})" +
                            (f", out at {', '.join(sg.gclk_out(c, g_))}" if sg.gclk_out(c, g_)
                             else ""))
            return ("<br>".join(rows) + "<br>A pin puts out a generator with the function "
                    "'GCLK_IO[n]' (pin menu).")
        p.info(gens)
        p.section("Sleep and power")
        p.combo("Sleep mode (system_sleep())", d, "sleep", list(sg.SLEEPS))
        p.combo("Brown-out (BOD33)", d, "bod", list(sg.BODS))
        p.spin("BOD33 level", d, "bod_level", 0, 63, en=lambda c: c["system"]["bod"] != "keep")
        p.check("BOD33 hysteresis", d, "bod_hyst", en=lambda c: c["system"]["bod"] != "keep")
        p.check("Turn off the clocks of the parts not used (PM masks)", d, "power_save")
        p.check("Keep the reset cause (system_reset_flags())", d, "reset_cause")
        p.info(lambda c: "The voltage of a BOD33 level: the data sheet's BOD33 table "
               "(a higher level is a higher voltage)." if c["system"]["bod"] != "keep" else "")
        p.section("Watchdog")
        p.combo("Watchdog", d, "wdt", [("off", "Off"), ("on", "Reset")])
        p.combo("Time-out", d, "wdt_period", list(sg.WDT_PERIODS),
                en=lambda c: c["system"]["wdt"] != "off")
        p.section("Files")
        p.check("Write main.c (calls system_init(); its user code stays)", d, "main",
                tip="A main.c that was not generated is kept as .bak")
        names = {"asf": "Atmel", "dfp3": "Microchip"}

        def styles(c):
            found = c["system"].get("found_headers")
            return [("auto", f"Automatic: {names[found or 'asf']}")] + \
                list(sg.HEADER_STYLES[1:])
        p.combo("Device headers", d, "headers", styles,
                tip="The register names of the SAM D21 device pack the project builds with: "
                    "Atmel's (SAMD21_DFP 1.x, Arduino) or Microchip's (SAMD21_DFP 3.x)")
        p.info(lambda c: "Register names of " + (
            "SAMD21_DFP 3.x: PORT_REGS->GROUP[0].PORT_OUT" if sg.header_style(c) == "dfp3"
            else "SAMD21_DFP 1.x / Arduino: PORT->Group[0].OUT.reg") + (
            "" if c["system"].get("found_headers") else
            "<br>The project's device pack was not found; Atmel names are used."))
        p.info(lambda c: "Files: board.h, " + ", ".join(
            f"{m}.c/.h" for m in ["system"] + sg.modules(c)) + (
            ", main.c" if c["system"]["main"] else ""))
        return p

    def _sercom_text(self, c, per):
        """'on SERCOM0: RX D0 (PA11), TX D1 (PA10)' of the settings, else of the board."""
        plan = sg.sercom_plan(c).get(per)
        if plan:
            return f"on SERCOM{plan[0]}: {sg.pins_text(c, per)}"
        if sg.used(c, per):
            return "on no SERCOM yet (see the checks)"
        n = sg.sercom(c["target"], per)[0]
        return (f"on SERCOM{n} at the board's pins ({sg.sercom_pins_text(c['target'], per)}); "
                "any other pins with a SERCOM pad can be chosen in the pin menus")

    def _sercom_combo(self, p, per):
        def opts(c):
            fit = [ch[0] for ch in sg.sercom_choices(c, per)]
            want = c[per].get("sercom")
            if want is not None and want not in fit:
                fit.append(want)
            return [(-1, "Automatic")] + [(n, f"SERCOM{n}") for n in sorted(fit)]

        def put(c, v):
            c[per]["sercom"] = None if v is None or v < 0 else v
        p.combo("SERCOM", lambda c: c[per], "sercom", opts,
                get=lambda c: -1 if c[per].get("sercom") is None else c[per]["sercom"],
                put=put, en=lambda c: sg.used(c, per),
                tip="The SERCOMs that have all the chosen pins; Automatic takes the board's "
                    "when it fits")

    def _page_uart(self):
        def intro(c):
            tg = c["target"]
            return (f"uart.c / uart.h {self._sercom_text(c, 'uart')}. " +
                    ("The Zero's USB ports are the EDBG (programming port, SERCOM5) and the "
                     "native USB (USB page)." if tg == "zero" else
                     "The board's USB serial is the chip's native USB (USB page)."))
        p = Page(self, "UART (Serial1)", intro)
        d = lambda c: c["uart"]                         # noqa: E731
        g, s = self._use("uart")
        p.check(lambda c: "Use the UART" + ("" if sg.used(c, "uart") else
                                           f" (takes {sg.sercom_heads(c['target'], 'uart')})"), d,
                None, get=g, put=s)
        on = lambda c: sg.used(c, "uart")               # noqa: E731
        self._sercom_combo(p, "uart")
        rx = lambda c: on(c) and "uart_rx" in sg.funcs_of(c, "uart")   # noqa: E731
        tx = lambda c: on(c) and "uart_tx" in sg.funcs_of(c, "uart")   # noqa: E731
        p.edit_combo("Baud rate", d, "baud", sg.BAUDS, "", en=on)
        p.combo("Data bits", d, "bits", [(b, str(b)) for b in (5, 6, 7, 8)], en=on)
        p.combo("Parity", d, "parity", [("none", "None"), ("even", "Even"), ("odd", "Odd")],
                en=on)
        p.combo("Stop bits", d, "stop", [(1, "1"), (2, "2")], en=on)
        p.check("Receive with interrupt into a buffer", d, "rx_irq", en=rx)
        p.combo("Receive buffer", d, "rx_buf",
                [(n, f"{n} bytes") for n in (16, 32, 64, 128, 256)],
                en=lambda c: rx(c) and c["uart"]["rx_irq"])
        p.check("Pull-up at RX", d, "rx_pull", en=rx)
        p.check("printf() / scanf() through this UART (stdio)", d, "stdio", en=tx)

        def info(c):
            if not on(c):
                return ""
            r = sg.uart_baud(self.f_cpu, c["uart"]["baud"])
            if r is None:
                return "This baud rate is above the clock / 16."
            fs = sg.funcs_of(c, "uart")
            extra = []
            if "uart_rts" in fs or "uart_cts" in fs:
                extra.append("RTS / CTS flow control (TX pad 0, RX pad 1, RTS pad 2, CTS pad 3)")
            de = sg.func_pins(c, "uart_de")
            if de:
                extra.append(f"RS-485: {de[0]} is high while sending")
            return (f"BAUD = {r[0]}: {r[1]:.0f} baud, error {r[2]:+.2f} %" +
                    ("<br>" + "; ".join(extra) + "." if extra else
                     "<br>Flow control: give pins the functions RTS / CTS of the same SERCOM; "
                     "RS-485: any pin as 'RS-485 driver enable' (pin menus)."))
        p.info(info)
        return p

    def _page_spi(self):
        p = Page(self, "SPI", lambda c: (
            f"spi.c / spi.h: {'client' if sg.spi_slave(c) else 'master'} "
            f"{self._sercom_text(c, 'spi')}. " +
            ("The Zero's SPI is at the ICSP pins (D11..D13 have no SPI pads). "
             if c["target"] == "zero" else "") +
            "Chip selects: GPIO outputs with a name."))
        d = lambda c: c["spi"]                          # noqa: E731
        g, s = self._use("spi")
        p.check(lambda c: "Use the SPI" + ("" if sg.used(c, "spi") else
                                           f" (takes {sg.sercom_heads(c['target'], 'spi')})"), d,
                None, get=g, put=s)
        on = lambda c: sg.used(c, "spi")                # noqa: E731
        self._sercom_combo(p, "spi")
        p.combo("Role", d, "role", [("master", "Master (host)"),
                                    ("slave", "Client: the host clocks, SS selects")], en=on)
        p.spin("Client buffer", d, "buf", 1, 1024, " bytes",
               en=lambda c: on(c) and sg.spi_slave(c))
        p.combo("Mode", d, "mode", [(0, "0 (CPOL 0, CPHA 0)"), (1, "1 (CPOL 0, CPHA 1)"),
                                    (2, "2 (CPOL 1, CPHA 0)"), (3, "3 (CPOL 1, CPHA 1)")], en=on)
        p.combo("Bit order", d, "order", [("msb", "MSB first"), ("lsb", "LSB first")], en=on)
        p.edit_combo("SCK frequency", d, "freq", (250000, 500000, 1000000, 2000000, 4000000,
                                                   8000000, 12000000), "",
                     en=lambda c: on(c) and not sg.spi_slave(c))
        p.info(lambda c: "" if not on(c) else
               "spi_set_reply(), spi_available(), spi_read(): the bytes of a transfer (SS low "
               ".. high). SS is the pin with the function SS." if sg.spi_slave(c) else
               "BAUD = {}: SCK {}. spi_transfer(), spi_transfer_buf(). A pin with the "
               "function SS is driven by the hardware (MSSEN).".format(
                   *(lambda r: (r[0], sg.fmt_hz(r[1])))(sg.spi_baud(self.f_cpu,
                                                                     c["spi"]["freq"]))))
        return p

    def _page_i2c(self):
        p = Page(self, "I2C", lambda c: (
            f"i2c.c / i2c.h: {'client' if sg.i2c_slave(c) else 'master'} "
            f"{self._sercom_text(c, 'i2c')}. SDA / SCL only at "
            "PA08 / PA09, PA16 / PA17 or PA22 / PA23 (the I2C pads). " +
            ("On the MKR WiFi 1010 the battery charger (BQ24195L, 0x6B) and the crypto chip "
             "(ECCX08, 0x60) are on SDA / SCL (PA08 / PA09), with pull-ups."
             if c["target"] == "mkrwifi1010" else "")))
        d = lambda c: c["i2c"]                          # noqa: E731
        g, s = self._use("i2c")
        p.check(lambda c: "Use the I2C" + ("" if sg.used(c, "i2c") else
                                           f" (takes {sg.sercom_heads(c['target'], 'i2c')})"), d,
                None, get=g, put=s)
        on = lambda c: sg.used(c, "i2c")                # noqa: E731
        self._sercom_combo(p, "i2c")
        p.combo("Role", d, "role", [("master", "Master (host)"),
                                    ("slave", "Client at an address, with registers")], en=on)
        cl = lambda c: on(c) and sg.i2c_slave(c)        # noqa: E731
        ma = lambda c: on(c) and not sg.i2c_slave(c)    # noqa: E731
        p.spin("Client address", d, "address", 0x08, 0x77, hexa=True, en=cl)
        p.spin("Client registers", d, "regs", 1, 256, en=cl)
        p.edit_combo("SCL frequency", d, "freq", (10000, 50000, 100000, 400000, 1000000), "",
                     en=ma)
        p.check("Time-out when the bus hangs", d, "timeout", en=ma)

        def info(c):
            if not on(c):
                return ""
            if sg.i2c_slave(c):
                return ("i2c_regs[]: the host writes a register number, then data; a read "
                        "goes on from that register. i2c_written is set by a write.")
            r = sg.i2c_baud(self.f_cpu, c["i2c"]["freq"])
            if r is None:
                return "This frequency cannot be reached."
            return (f"BAUD = {r[0]}: SCL about {sg.fmt_hz(r[1])}. i2c_write(), i2c_read(), "
                    "i2c_write_read().")
        p.info(info)
        return p

    def _timer_page(self, t):
        T = t.upper()
        tcc = t.startswith("tcc")

        def intro(c):
            outs = {}
            for p_, fs in sg.pin_funcs(c["target"]).items():
                for f in fs:
                    if f.startswith(t + "_wo"):
                        outs.setdefault(f, []).append(f"{sg.board_name(c['target'], p_)}")
            o = "; ".join(f"WO[{f.rsplit('wo', 1)[1]}] " + " / ".join(ps)
                          for f, ps in sorted(outs.items()))
            kind = (f"{sg.TIMER_BITS[t]} bit, {sg.TCC_CC[t]} compare channels" if tcc else
                    "16 bit, 2 channels")
            return (f"timer.c / timer.h: {T}, {kind}. Outputs (give a pin the function): "
                    f"{o or 'none at the header'}.")
        p = Page(self, T, intro)
        d = lambda c: c[t]                              # noqa: E731
        g, s = self._use(t)
        p.check(f"Use {T}", d, None, get=g, put=s)
        on = lambda c: sg.used(c, t)                    # noqa: E731
        p.combo("Mode", d, "mode", list(sg.timer_modes(t)), en=on)
        p.combo("Prescaler", d, "presc",
                [(k, f"clock / {k}") for k in (sg.TCC_PRESC if tcc else sg.TC_PRESC)], en=on)
        p.spin("Period (TOP)", d, "period", 1, sg.timer_max(t), en=on, group=True)
        p.edit_combo("Frequency (fits prescaler and period)", lambda c: _FreqProxy(self, t),
                     "freq", (50, 100, 500, 1000, 5000, 10000, 20000, 50000, 100000), " Hz",
                     en=on)
        for ch in range(sg.TCC_CC[t] if tcc else 2):
            if not tcc and ch == 0:
                continue

            def get(c, ch=ch):
                return c[t]["duty"][ch]

            def put(c, v, ch=ch):
                c[t]["duty"][ch] = v
            p.spin(f"Duty cycle CC{ch} at the start" if tcc else
                   "Duty cycle CC1 at the start", d, None, 0, 100, " %", get=get, put=put,
                   en=lambda c, ch=ch: on(c) and c[t]["mode"] != "timer" and
                   (not tcc or ch in dict(sg.timer_duty_channels(c, t))))
        p.check("Interrupt each period" + (" (overflow)" if tcc else " (CC0 match)"), d, "irq",
                en=lambda c: on(c) and c[t]["mode"] != "capture")
        p.combo("Clock", d, "clk", list(sg.TIMER_CLKS), en=on,
                tip={"tcc0": "TCC0 and TCC1", "tcc1": "TCC0 and TCC1", "tcc2": "TCC2 and TC3",
                     "tc3": "TCC2 and TC3", "tc4": "TC4 and TC5", "tc5": "TC4 and TC5"}[t] +
                " share one clock")
        p.check("One-shot: stop at the end of each period (retrigger to run again)", d,
                "oneshot", en=on)
        cap = lambda c: on(c) and c[t]["mode"] == "capture"     # noqa: E731
        p.section("Capture and events")
        p.combo("Capture input (event)", d, "cap_src", lambda c: sg.ev_sources(c),
                vis=lambda c: c[t]["mode"] == "capture", en=cap,
                tip="An EXTINT line of a pin with 'Event input' / 'External interrupt', or a "
                    "comparator; it gets an event channel of its own")
        if tcc:
            p.combo("Capture order", d, "ev1", [("ppw", "Period in CC0, pulse width in CC1"),
                                                ("pwp", "Pulse width in CC0, period in CC1")],
                    vis=lambda c: c[t]["mode"] == "capture", en=cap)
            p.combo("Event input 0", d, "ev0", list(sg.TCC_EVACT0[:-1]),
                    en=lambda c: on(c) and c[t].get("fault") != "nonrec",
                    tip="Takes the event of a channel whose user is " + t.upper() + " EV0 "
                        "(Events page)")
            p.combo("Event input 1", d, "ev1", list(sg.TCC_EVACT1[:5]),
                    vis=lambda c: c[t]["mode"] != "capture", en=on,
                    tip="Takes the event of a channel whose user is " + t.upper() + " EV1")
            for ch in range(sg.TCC_CC[t]):
                p.check(f"CC{ch} captures at event MC{ch}", d, None,
                        get=lambda c, ch=ch: c[t]["mc_capture"][ch],
                        put=lambda c, v, ch=ch: c[t]["mc_capture"].__setitem__(ch, v),
                        en=on, tip=f"Needs a channel whose user is {t.upper()} MC{ch}")
            p.section("Fault")
            p.combo("Fault", d, "fault", [("off", "Off"),
                                          ("nonrec", "Non-recoverable: outputs to a level"),
                                          ("rec", "Recoverable: halt while active")], en=on)
            fon = lambda c: on(c) and c[t].get("fault", "off") != "off"   # noqa: E731
            p.combo("Fault input (event)", d, "fault_src", lambda c: sg.ev_sources(c), en=fon)
            p.combo("Outputs at a fault", d, "fault_level", [(0, "Low"), (1, "High")],
                    en=lambda c: fon(c) and c[t]["fault"] == "nonrec")
            p.check("Fault when the input is low (invert)", d, "fault_inv",
                    en=lambda c: fon(c) and c[t]["fault"] == "rec")
            if t in sg.TCC_DTI:
                p.section("Dead time (half bridges)")
                for ch in range(4):
                    p.check(f"Channel {ch}: WO[{ch}] low side, WO[{ch + 4}] high side", d, None,
                            get=lambda c, ch=ch: c[t]["dt"][ch],
                            put=lambda c, v, ch=ch: c[t]["dt"].__setitem__(ch, v), en=on)
                dton = lambda c: on(c) and any(c[t]["dt"])      # noqa: E731
                p.spin("Low side dead time", d, "dtls", 0, 255, " clocks", en=dton)
                p.spin("High side dead time", d, "dths", 0, 255, " clocks", en=dton)
        else:
            p.combo("Capture order", d, "evact", [("ppw", "Period in CC0, pulse width in CC1"),
                                                  ("pwp", "Pulse width in CC0, period in CC1")],
                    vis=lambda c: c[t]["mode"] == "capture", en=cap,
                    get=lambda c: "pwp" if c[t].get("evact") == "pwp" else "ppw")
            p.combo("Event input", d, "evact", list(sg.TC_EVACTS[:4]),
                    vis=lambda c: c[t]["mode"] != "capture", en=on,
                    tip="Takes the event of a channel whose user is " + t.upper() + " EVU")

        def info(c):
            if not on(c):
                return ""
            if c[t]["mode"] == "capture":
                return (f"{t}_cap_period, {t}_cap_width (in clocks of "
                        f"{sg.fmt_hz(sg.timer_clock(c, t, self.f_cpu) / c[t]['presc'])}) and "
                        f"{t}_cap_new; the interrupt runs the user code {t}_capture.")
            hz = sg.timer_freq(c, t, self.f_cpu)
            ch = sg.timer_duty_channels(c, t)
            return (f"{sg.fmt_hz(hz)}, one step "
                    f"{sg.fmt_hz(sg.timer_clock(c, t, self.f_cpu) / c[t]['presc'])}. "
                    + ("Channels: " + ", ".join(
                        f"CC{n} " + " / ".join(sg.board_name(c['target'], x) for x in ps)
                        for n, ps in ch) + ". " if ch else "") +
                    f"{t}_set_duty(), {t}_set_period(), {t}_start() / {t}_stop()" +
                    (f"; the interrupt runs the user code {t}_"
                     f"{'overflow' if tcc else 'period'}." if c[t]["irq"] else ".") +
                    (f" {t}_pattern() sets output levels by pattern."
                     if t in sg.TCC_PATT else "") +
                    (f" {t}_retrigger() starts the next shot." if c[t].get("oneshot") else ""))
        p.info(info)
        return p

    def _page_tcc0(self):
        return self._timer_page("tcc0")

    def _page_tcc1(self):
        return self._timer_page("tcc1")

    def _page_tcc2(self):
        return self._timer_page("tcc2")

    def _page_tc3(self):
        return self._timer_page("tc3")

    def _page_tc4(self):
        return self._timer_page("tc4")

    def _page_tc5(self):
        return self._timer_page("tc5")

    def _page_adc(self):
        p = Page(self, "ADC", lambda c: (
            "adc.c / adc.h: give pins the function 'ADC input' (" + ", ".join(
                sg.board_name(c["target"], p_, p_) for p_, fs in
                sg.pin_funcs(c["target"]).items() if "ain" in fs) +
            "). adc_read(ADC_CH_x), adc_read_mv(ADC_CH_x)."))
        d = lambda c: c["adc"]                          # noqa: E731
        on = lambda c: sg.used(c, "adc")                # noqa: E731
        p.combo("Reference", d, "ref", [(k, t) for k, t, _, _ in sg.ADC_REFS])
        p.spin("AREF voltage", d, "aref_mv", 1000, 3300, " mV",
               en=lambda c: c["adc"]["ref"] == "arefa")
        p.combo("Gain", d, "gain", list(sg.ADC_GAINS))
        p.combo("Resolution", d, "res", list(sg.ADC_RES))
        p.combo("Averaging (12 bit)", d, "avg", [(n, "Off" if n == 1 else f"{n} samples")
                                                 for n in sg.ADC_AVGS],
                en=lambda c: c["adc"]["res"] == 12)
        p.spin("Sample time (SAMPLEN)", d, "samplen", 0, 63, " half clocks + 1")
        p.check("Temperature sensor (ADC_CH_TEMP)", d, "temp")

        def negs(c):
            return [("gnd", "GND (single-ended)")] + [
                (q, f"{q} {sg.board_name(c['target'], q, '')} (AIN{sg.PINS[q][1]}): "
                    "differential")
                for q in sg.func_pins(c, "ain") if sg.PINS[q][1] < 8]
        p.combo("Negative input", d, "neg", negs, en=on,
                tip="Differential: an ADC input pin AIN0 .. AIN7; the results are signed")
        p.section("Conversions by themselves")
        p.combo("Input of the started conversions", d, "chan",
                lambda c: [("", "The first input")] + [(n, f"ADC_CH_{n}")
                                                       for n, _ in sg.adc_channels(c)], en=on)
        p.check("Free running", d, "freerun", en=on)
        p.check("Interrupt with each result (adc_value, adc_new)", d, "irq", en=on)
        p.section("Window")
        p.combo("Window", d, "win", list(sg.ADC_WINS), en=on)
        won = lambda c: on(c) and c["adc"]["win"] != "off"    # noqa: E731
        p.spin("Lower limit", d, "winlt", 0, 65535, en=won)
        p.spin("Upper limit", d, "winut", 0, 65535, en=won)
        p.info(lambda c: "Not used: no pin is an ADC input." if not on(c) else
               f"ADC clock {sg.fmt_hz(self.f_cpu / sg.adc_div(self.f_cpu))} (clock / "
               f"{sg.adc_div(self.f_cpu)}), full scale {sg.adc_vref_mv(c)} mV. "
               "A conversion starts also with an event to ADC START (Events page). Channels: " +
               ", ".join(f"ADC_CH_{n} (0x{x:02X})" for n, x in sg.adc_channels(c)))
        return p

    def _page_dac(self):
        p = Page(self, "DAC", "dac.c / dac.h: 10 bit output at A0 (PA02). dac_write(0 .. "
                 "1023).")
        d = lambda c: c["dac"]                          # noqa: E731
        g, s = self._use("dac")
        p.check("Use the DAC (takes A0)", d, None, get=g, put=s)
        p.combo("Reference", d, "ref", [(k, t) for k, t, _ in sg.DAC_REFS],
                en=lambda c: sg.used(c, "dac"))
        return p

    # ── comparators ──
    def _page_ac(self):
        p = Page(self, "Analog comparators (AC)", "ac.c / ac.h: two comparators; inputs "
                 "AIN0 .. AIN3 are the pins with the function 'AC AINn' (PA04 .. PA07), the "
                 "outputs CMP0 / CMP1 can go to pins. ac_read(n) gives the state.")
        for n in range(2):
            d = lambda c, n=n: c["ac"]["cmp"][n]        # noqa: E731
            on = lambda c, n=n: c["ac"]["cmp"][n]["on"]  # noqa: E731
            p.section(f"AC{n}")
            p.check(f"Use comparator {n}", d, "on")
            p.combo("Positive input", d, "pos", list(sg.AC_POSS), en=on)
            p.combo("Negative input", d, "neg", list(sg.AC_NEGS), en=on)
            p.spin("VSCALE (VDD x (n + 1) / 64)", d, "vscale", 0, 63, en=on)
            p.combo("Speed", d, "speed", [("high", "High"), ("low", "Low power")], en=on)
            p.check("Hysteresis", d, "hyst", en=on)
            p.check("Single shot (ac_start())", d, "single", en=on)
            p.combo("Filter", d, "filter", [(0, "Off"), (3, "Majority of 3"),
                                            (5, "Majority of 5")], en=on)
            p.combo("Interrupt", d, "irq", list(sg.AC_IRQS), en=on)
        p.section("Window")
        d = lambda c: c["ac"]                           # noqa: E731
        both = lambda c: all(x["on"] for x in c["ac"]["cmp"])   # noqa: E731
        p.check("Window: AC0 upper, AC1 lower limit", d, "window", en=both)
        p.combo("Window interrupt", d, "win_irq", list(sg.AC_WINS),
                en=lambda c: both(c) and c["ac"]["window"])
        p.info(lambda c: "Events: AC COMP0 / COMP1 / WIN0 as generators, AC SOC0 / SOC1 "
               "(start) as users (Events page).")
        return p

    # ── DMA ──
    def _page_dma(self):
        p = Page(self, "DMA controller (DMAC)", "dma.c / dma.h: dma_chN_start(src, dst, "
                 "count) per channel; a trigger (a peripheral or software) moves a beat, a "
                 "block or the whole transfer.")
        top = lambda c: c["dma"]                        # noqa: E731
        p.combo("Channel", top, "sel",
                lambda c: [(n, f"Channel {n}" + (" (on)" if ch["on"] else ""))
                           for n, ch in enumerate(c["dma"]["ch"])])
        d = lambda c: c["dma"]["ch"][c["dma"]["sel"]]   # noqa: E731
        on = lambda c: d(c)["on"]                       # noqa: E731
        p.check("Use this channel", d, "on")
        p.combo("Trigger", d, "trig", [(k, "Software" if k == "SW" else k.replace("_", " "))
                                       for k in sg.DMA_TRIGS], en=on)
        p.combo("Per trigger", d, "act", list(sg.DMA_ACTS), en=on)
        p.combo("Beat size", d, "size", [(8, "8 bit"), (16, "16 bit"), (32, "32 bit")], en=on)
        p.check("Source address increments", d, "src_inc", en=on)
        p.check("Destination address increments", d, "dst_inc", en=on)
        p.check("Circular (starts again by itself)", d, "circular", en=on)
        p.check("Interrupt when done (user code dma_chN_done)", d, "irq", en=on)
        p.combo("Priority", d, "prio", [(n, str(n)) for n in range(4)], en=on)
        ev = lambda c: on(c) and c["dma"]["sel"] < 4    # noqa: E731
        p.combo("Event input (channels 0 .. 3)", d, "evact", list(sg.DMA_EVACTS), en=ev)
        p.check("Event output at each block (channels 0 .. 3)", d, "evout", en=ev)
        p.info(lambda c: "On: " + (", ".join(str(n) for n, ch in enumerate(c["dma"]["ch"])
                                             if ch["on"]) or "none") +
               ". The event input needs a channel whose user is DMAC CH n (Events page).")
        return p

    # ── events ──
    def _page_evsys(self):
        p = Page(self, "Event system (EVSYS)", "evsys.c / evsys.h: a channel takes the event "
                 "of a generator to up to three users, without the CPU. The generators' and "
                 "users' own event bits are set by their init functions.")
        top = lambda c: c["evsys"]                      # noqa: E731
        p.combo("Channel", top, "sel",
                lambda c: [(n, f"Channel {n}" + (f": {sg.ev_gen_text(ch['gen'])}"
                                                 if ch["gen"] else ""))
                           for n, ch in enumerate(c["evsys"]["ch"])])
        d = lambda c: c["evsys"]["ch"][c["evsys"]["sel"]]   # noqa: E731
        on = lambda c: bool(d(c)["gen"])                # noqa: E731
        p.combo("Generator", d, "gen", lambda c: sg.ev_generators(c))
        p.combo("Path", d, "path", [(k, t) for k, t, _ in sg.EV_PATHS], en=on)
        p.combo("Edge", d, "edge", [(k, t) for k, t, _ in sg.EV_EDGES],
                en=lambda c: on(c) and d(c)["path"] != "async")
        for k in range(3):
            p.combo(f"User {k + 1}", d, None, sg.ev_users(),
                    get=lambda c, k=k: d(c)["users"][k],
                    put=lambda c, v, k=k: d(c)["users"].__setitem__(k, v), en=on)
        p.check("Interrupt at each event (not asynchronous)", d, "irq",
                en=lambda c: on(c) and d(c)["path"] != "async")

        def info(c):
            rows = []
            for ch in sg.ev_plan(c):
                rows.append(f"{ch['n']}: {sg.ev_gen_text(ch['gen'])} &rarr; " +
                            (", ".join(sg.ev_gen_text(u) for u in ch["users"]) or "-") +
                            (f" ({ch['auto']})" if ch["auto"] else ""))
            return ("Channels in use:<br>" + "<br>".join(rows)) if rows else \
                "No channel in use. EXTINT lines are generators when their pin is an " \
                "'Event input' or 'External interrupt'."
        p.info(info)
        return p

    # ── RTC ──
    def _page_rtc(self):
        p = Page(self, "Real-time counter (RTC)", "rtc.c / rtc.h: counts the 32.768 kHz "
                 "crystal (GCLK4, 1.024 kHz); runs in standby.")
        d = lambda c: c["rtc"]                          # noqa: E731
        on = lambda c: c["rtc"]["on"]                   # noqa: E731
        p.check("Use the RTC", d, "on")
        p.combo("Mode", d, "mode", [("clock", "Calendar (date and time, alarm)"),
                                    ("count", "32-bit counter with compare")], en=on)
        cnt = lambda c: on(c) and c["rtc"]["mode"] == "count"   # noqa: E731
        p.combo("Prescaler", d, "presc", [(n, f"1.024 kHz / {n}") for n in sg.RTC_PRESC],
                en=cnt)
        p.spin("Compare value", d, "compare", 0, 2_000_000_000, en=cnt, group=True)
        p.check("Clear the counter at the compare match", d, "clear", en=cnt)
        p.combo("Alarm repeats", d, "mask", list(sg.RTC_MASKS),
                en=lambda c: on(c) and c["rtc"]["mode"] == "clock")
        p.check("Interrupt at the compare / alarm", d, "irq", en=on)
        p.check("Interrupt at the overflow", d, "ovf_irq", en=on)
        p.info(lambda c: "" if not on(c) else (
            "rtc_set_time(), rtc_get_time(), rtc_set_alarm()." if c["rtc"]["mode"] == "clock"
            else f"{sg.rtc_hz(c):g} counts per second; rtc_count(), rtc_set_compare().") +
            " Events: RTC CMP / OVF / PER (Events page).")
        return p

    # ── I2S ──
    def _page_i2s(self):
        p = Page(self, "I2S", "i2s.c / i2s.h: give pins the I2S functions (SCK, FS, SD0 / "
                 "SD1, MCK) in the pin menus. Two slots per frame (left / right).")
        d = lambda c: c["i2s"]                          # noqa: E731
        on = lambda c: sg.used(c, "i2s")                # noqa: E731
        p.edit_combo("Sample rate", d, "rate", (8000, 16000, 22050, 32000, 44100, 48000),
                     " Hz", en=on)
        p.combo("Slot size", d, "slot", [(n, f"{n} bit") for n in sg.I2S_SLOTS], en=on)
        p.combo("Data bits", d, "bits", [(n, f"{n} bit") for n in sg.I2S_DATAS], en=on)
        p.combo("Format", d, "format", [("i2s", "I2S (one bit delay)"),
                                        ("lj", "Left justified")], en=on)
        p.check("Mono (the left slot is sent on both)", d, "mono", en=on)
        for k in range(2):
            p.combo(f"Serializer {k} (SD{k})", d, None, list(sg.I2S_MODES),
                    get=lambda c, k=k: c["i2s"]["ser"][k],
                    put=lambda c, v, k=k: c["i2s"]["ser"].__setitem__(k, v), en=on)

        def info(c):
            if not on(c):
                return "Not used: no pin has an I2S function."
            src, div, mckdiv, real = sg.i2s_clock(c)
            return (f"GCLK5: {src.upper()} / {div}" +
                    (f", SCK = MCK / {mckdiv + 1}" if mckdiv else "") +
                    f": {real:.0f} Hz. i2s_writeN() / i2s_readN() per serializer N; DMA triggers I2S TX / RX.")
        p.info(info)
        return p

    # ── NVM ──
    def _page_nvm(self):
        p = Page(self, "Memory (NVM)", "nvm.c / nvm.h: flash writes from the program, an "
                 "EEPROM in the last rows of the flash, the chip's IDs and a CRC32.")
        d = lambda c: c["nvm"]                          # noqa: E731
        p.check("Flash: erase and write rows (nvm_erase_row(), nvm_write_page())", d, "flash")
        p.combo("EEPROM emulation", d, "eeprom",
                [(n, "Off" if n == 0 else f"{n} bytes") for n in sg.EEPROM_SIZES])
        p.check("Chip IDs (nvm_serial_number(), nvm_device_id())", d, "id")
        p.check("CRC32 of memory by the DSU (nvm_crc32())", d, "crc")
        p.info(lambda c: "" if not c["nvm"]["eeprom"] else
               f"EEPROM at 0x{sg.eeprom_start(c):05X}: eeprom_read(), eeprom_write(); a row "
               "is erased before it is written (256 bytes).")
        return p

    def _page_usb(self):
        p = Page(self, "USB", lambda c: (
            "usb.c / usb.h on the chip's native USB "
            f"({'the native USB port' if c['target'] == 'zero' else 'the USB connector'}, "
            "PA24 / PA25). As a device: a serial port (CDC ACM), usb_write(), usb_read(), "
            "usb_connected(). As a host: one keyboard or mouse plugged in directly. "
            "Needs the 48 MHz clock."))
        d = lambda c: c["usb"]                              # noqa: E731
        p.check("Use the native USB", d, "on")
        on = lambda c: c["usb"]["on"]                       # noqa: E731
        p.combo("Mode", d, "mode", [("device", "Device: serial port (CDC)"),
                                    ("host", "Host: one keyboard or mouse (HID boot)")], en=on)
        dev = lambda c: on(c) and c["usb"].get("mode") != "host"   # noqa: E731
        host = lambda c: on(c) and c["usb"].get("mode") == "host"  # noqa: E731
        p.spin("Vendor ID", d, "vid", 0, 0xFFFF, hexa=True, en=dev)
        p.spin("Product ID", d, "pid", 0, 0xFFFF, hexa=True, en=dev)
        p.text("Manufacturer", d, "manufacturer", en=dev, maxlen=40)
        p.text("Product", d, "product", en=dev, maxlen=40)
        p.check("Serial number: the chip's ID", d, "serial", en=dev,
                tip="The chip's 128 bit unique ID in hex as the USB serial number")
        p.combo("Receive buffer", d, "rx_buf", [(n, f"{n} bytes") for n in sg.USB_BUFS], en=dev)
        p.check("printf() / scanf() through USB", d, "stdio", en=dev)
        p.check("1200 baud: reset to the bootloader", d, "touch", en=dev,
                tip="As the Arduino core: opening the port at 1200 baud and closing it starts "
                    "the bootloader, so an upload needs no press on RESET")
        p.check("Host: keyboards", d, "host_kbd", en=host)
        p.check("Host: mice", d, "host_mouse", en=host)
        p.spin("Host: key presses kept", d, "key_buf", 2, 255, en=host)
        p.info(lambda c: "" if not on(c) else (
            "Call usb_host_task() in the main loop (the generated main() does). "
            "usb_host_device() says what is plugged in; usb_kbd_read() gives ASCII "
            "(US layout), usb_kbd_read_key() modifiers and HID usage; usb_mouse_read() the "
            "movement since the last call. Boot protocol only, no hub. The port has to put "
            "out 5 V on VBUS for the device." if c["usb"].get("mode") == "host" else
            "0x2341 is Arduino's vendor ID with the board's product ID: the computer and the "
            "upload find the board as with an Arduino sketch. A product of your own needs IDs "
            "of its own." if c["usb"]["vid"] == 0x2341 else
            "Your own vendor and product ID."))
        return p


def window_class(device):
    """The code generator's window for a device, None when there is no code generator."""
    import simpleavr_codegen as cg
    from simpleavr_codegen_ui import CodeGenWindow as AvrWindow
    if sg.supported(device):
        return SamdCodeGenWindow
    if cg.supported(device):
        return AvrWindow
    return None
