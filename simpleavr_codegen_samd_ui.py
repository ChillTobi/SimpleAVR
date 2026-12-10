"""The code generator's window for the ATSAMD21G18A on the Arduino MKR WiFi 1010 and the
Arduino Zero: the board with its header pins (a click gives a pin its function), pages with the settings of
the peripherals (clocks, Serial1, SPI, I2C, TCC / TC timers, ADC, DAC), a preview of the
code and Generate. The drawing, the pages and Generate are those of the AVR window
(simpleavr_codegen_ui), driven by simpleavr_codegen_samd."""

import os

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import (QWidget, QVBoxLayout, QGridLayout, QLabel, QComboBox, QLineEdit,
                             QCheckBox, QMenu)

import simpleavr_codegen_samd as sg
from simpleavr_codegen_ui import CodeGenWindow, Page, FIELD_W, swatch

PAGES = (("pin", "Pin", None), ("system", "System", "#a0a0a0"),
         ("uart", "UART", "uart"), ("spi", "SPI", "spi"), ("i2c", "I2C", "i2c"),
         ("tcc0", "TCC0", "timer"), ("tcc1", "TCC1", "timer"), ("tcc2", "TCC2", "timer"),
         ("tc3", "TC3", "timer"), ("tc4", "TC4", "timer"), ("tc5", "TC5", "timer"),
         ("adc", "ADC", "analog"), ("dac", "DAC", "analog"), ("usb", "USB", "uart"),
         ("code", "Code preview", None))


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
        self.legend.set_entries(sg.LEGEND)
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
            wid.setFixedWidth(FIELD_W)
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
        for (lb, wid), en in zip(self.pin_rows[2:], (f == "gpio_out",
                                                     f in ("gpio_in", "extint"),
                                                     f == "extint")):
            lb.setEnabled(en)
            wid.setEnabled(en)
        for wid, val, en in ((self.pin_filter, pc["filter"], f == "extint"),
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
        p.check("SysTick every 1 ms (system_millis(), system_delay_ms())", d, "systick")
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
            return f"BAUD = {r[0]}: {r[1]:.0f} baud, error {r[2]:+.2f} %"
        p.info(info)
        return p

    def _page_spi(self):
        p = Page(self, "SPI", lambda c: (
            f"spi.c / spi.h: master {self._sercom_text(c, 'spi')}. " +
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
        p.combo("Mode", d, "mode", [(0, "0 (CPOL 0, CPHA 0)"), (1, "1 (CPOL 0, CPHA 1)"),
                                    (2, "2 (CPOL 1, CPHA 0)"), (3, "3 (CPOL 1, CPHA 1)")], en=on)
        p.combo("Bit order", d, "order", [("msb", "MSB first"), ("lsb", "LSB first")], en=on)
        p.edit_combo("SCK frequency", d, "freq", (250000, 500000, 1000000, 2000000, 4000000,
                                                   8000000, 12000000), "", en=on)
        p.info(lambda c: "" if not on(c) else
               "BAUD = {}: SCK {}. spi_transfer(), spi_transfer_buf().".format(
                   *(lambda r: (r[0], sg.fmt_hz(r[1])))(sg.spi_baud(self.f_cpu,
                                                                     c["spi"]["freq"]))))
        return p

    def _page_i2c(self):
        p = Page(self, "I2C", lambda c: (
            f"i2c.c / i2c.h: master {self._sercom_text(c, 'i2c')}. SDA / SCL only at "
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
        p.edit_combo("SCL frequency", d, "freq", (10000, 50000, 100000, 400000, 1000000), "",
                     en=on)
        p.check("Time-out when the bus hangs", d, "timeout", en=on)

        def info(c):
            if not on(c):
                return ""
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
                en=on)

        def info(c):
            if not on(c):
                return ""
            hz = sg.timer_freq(c, t, self.f_cpu)
            ch = sg.timer_duty_channels(c, t)
            return (f"{sg.fmt_hz(hz)}, one step {sg.fmt_hz(self.f_cpu / c[t]['presc'])}. "
                    + ("Channels: " + ", ".join(
                        f"CC{n} " + " / ".join(sg.board_name(c['target'], x) for x in ps)
                        for n, ps in ch) + ". " if ch else "") +
                    f"{t}_set_duty(), {t}_set_period(), {t}_start() / {t}_stop()" +
                    (f"; the interrupt runs the user code {t}_"
                     f"{'overflow' if tcc else 'period'}." if c[t]["irq"] else "."))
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
        p.combo("Resolution", d, "res", list(sg.ADC_RES))
        p.spin("Sample time (SAMPLEN)", d, "samplen", 0, 63, " half clocks + 1")
        p.check("Temperature sensor (ADC_CH_TEMP)", d, "temp")
        p.info(lambda c: "Not used: no pin is an ADC input." if not on(c) else
               f"ADC clock {sg.fmt_hz(self.f_cpu / sg.adc_div(self.f_cpu))} (clock / "
               f"{sg.adc_div(self.f_cpu)}). Channels: " +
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

    def _page_usb(self):
        p = Page(self, "USB serial port", lambda c: (
            "usb.c / usb.h: a serial port (CDC ACM) on the chip's native USB "
            f"({'the native USB port' if c['target'] == 'zero' else 'the USB connector'}, "
            "PA24 / PA25). usb_write(), usb_read(), usb_connected(); the computer sees a COM "
            "port, the baud rate does not matter. Needs the 48 MHz clock."))
        d = lambda c: c["usb"]                              # noqa: E731
        p.check("Use the native USB as a serial port", d, "on")
        on = lambda c: c["usb"]["on"]                       # noqa: E731
        p.spin("Vendor ID", d, "vid", 0, 0xFFFF, hexa=True, en=on)
        p.spin("Product ID", d, "pid", 0, 0xFFFF, hexa=True, en=on)
        p.text("Manufacturer", d, "manufacturer", en=on, maxlen=40)
        p.text("Product", d, "product", en=on, maxlen=40)
        p.check("Serial number: the chip's ID", d, "serial", en=on,
                tip="The chip's 128 bit unique ID in hex as the USB serial number")
        p.combo("Receive buffer", d, "rx_buf", [(n, f"{n} bytes") for n in sg.USB_BUFS], en=on)
        p.check("printf() / scanf() through USB", d, "stdio", en=on)
        p.check("1200 baud: reset to the bootloader", d, "touch", en=on,
                tip="As the Arduino core: opening the port at 1200 baud and closing it starts "
                    "the bootloader, so an upload needs no press on RESET")
        p.info(lambda c: "" if not on(c) else (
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
