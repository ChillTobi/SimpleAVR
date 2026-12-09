"""The code generator's window for the AVR DA and AVR DB families (AVR128DA28 ..
AVR32DB48): the chip of the pin derivative chosen in the window (28, 32, 48 or 64 pins)
with the flash size of the project's device, a click on a pin gives it its function; pages
with the settings of the peripherals (clock, USARTs, SPIs, TWIs, TCA / TCB timers, ADC,
DAC, RTC), a preview of the code and Generate. The drawing, the pages and Generate are
those of the AVR window (simpleavr_codegen_ui), driven by simpleavr_codegen_dx."""

import os

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import (QWidget, QVBoxLayout, QGridLayout, QLabel, QComboBox, QLineEdit,
                             QCheckBox, QMenu)

import simpleavr_codegen_dx as dx
from simpleavr_codegen_ui import CodeGenWindow, Page, FIELD_W, swatch

_COL = {"usart": "uart", "spi": "spi", "twi": "i2c", "tca": "timer", "tcb": "timer"}
PAGES = ((("pin", "Pin", None), ("system", "System", "#a0a0a0")) +
         tuple((i, i.upper(), _COL[i.rstrip("0123456789")]) for i in
               dx.USARTS + dx.SPIS + dx.TWIS + dx.TIMERS) +
         (("adc", "ADC", "analog"), ("dac", "DAC", "analog"), ("rtc", "RTC", "clock"),
          ("code", "Code preview", None)))


def func_color(fid):
    return dx.KIND_COLORS[dx.FUNCS[fid][2]]


class _FreqProxy:
    """cfg[t]['freq'] for an editable combo: reading gives the timer's frequency, writing
    fits prescaler and period to it."""

    def __init__(self, win, t):
        self.win, self.t = win, t

    def __getitem__(self, _key):
        return int(round(dx.timer_freq(self.win.cfg, self.t, self.win.f_cpu)))

    def __setitem__(self, _key, hz):
        real = dx.fit_timer(self.win.cfg, self.t, self.win.f_cpu, hz)
        self.win.status.setText(
            f"{self.t.upper()}: {dx.fmt_hz(hz)} cannot be reached" if real is None else
            f"{self.t.upper()}: period {self.win.cfg[self.t]['period']}: {dx.fmt_hz(real)}")


class DxCodeGenWindow(CodeGenWindow):
    cg = dx
    PAGES = PAGES

    @staticmethod
    def page_shown(cfg, key):
        if key in dx.ALL_INSTANCES_LOWER:
            return dx.has(cfg, key)
        return True

    def __init__(self, main, settings):
        super().__init__(main, settings)
        self.target.setFixedWidth(FIELD_W + 110)     # 'AVR DB, 64 pins (TQFP / VQFN)'

    def lang(self):
        return "c"                              # C only (an assembler project gets C files)

    def ext(self):
        return ".c"

    # ── project ──
    def _project_device(self):
        prj = self.main.project if self.main is not None else None
        return prj.device if prj is not None else ""

    def load_project(self):
        prj = self.main.project if self.main is not None else None
        if prj is None:
            return
        self.save_config()
        self.path = dx.config_path(prj.path)
        dev = prj.device
        fl, _, _, s = dx.parse_device(dev)
        target = dx.target_of(dev)
        fresh = not os.path.exists(self.path)
        cfg = dx.default_config(target, fl, s) if fresh else \
            dx.load_config(self.path, target, fl, s)
        if cfg.get("project_device", "").lower() not in ("", dev.lower()) and \
                cfg["target"] != target:
            cfg = dx.retarget(cfg, target)        # the project's chip was changed
        cfg["project_device"] = dev.upper()
        if fresh:
            f = prj.f_cpu(self.main.cfg())        # new: the project's clock, if OSCHF has it
            if f in dx.OSCHF_FREQS:
                cfg["system"]["oschf"] = f
                dx.set_clock(cfg)
        self.cfg = cfg
        self.sel = None
        self._fill_targets()
        self.refresh()

    def project_changed(self):
        prj = self.main.project
        if prj is None:
            return
        if self.path != dx.config_path(prj.path) or \
                self.cfg.get("project_device", "").lower() != prj.device.lower():
            self.load_project()
        else:
            self._fill_targets()
            self.refresh()
            self._update_preview()

    def _fill_targets(self):
        dev = self.cfg.get("project_device") or dx.device_name(self.cfg)
        self.target.blockSignals(True)
        self.target.clear()
        for v, t in dx.targets_for(dev):
            self.target.addItem(t, v)
        self.target.blockSignals(False)
        for i, (key, _, _) in enumerate(self.PAGES):
            self.nav.item(i).setHidden(not self.page_shown(self.cfg, key))
        if self.nav.currentItem() is not None and self.nav.currentItem().isHidden():
            self.nav.setCurrentRow(1)
        self.legend.set_entries(dx.LEGEND)
        self.dev_info.setText(dx.device_text(self.cfg))

    def _target_changed(self, _i):
        t = self.target.currentData()
        if t and t != self.cfg["target"]:
            pd = self.cfg.get("project_device", "")
            self.cfg = dx.retarget(self.cfg, t)
            self.cfg["project_device"] = pd
            if self.sel not in dx.target_pins(t):
                self.sel = None
            self._fill_targets()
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
        head = m.addAction(f"{pin}  (pin {dx.pin_number(tg, pin)})")
        head.setEnabled(False)
        m.addSeparator()
        if cur in dx.CLOCK_FUNCS:
            a = m.addAction(QIcon(swatch(func_color(cur))),
                            f"{dx.FUNCS[cur][0]} (System page)")
            a.setCheckable(True)
            a.setChecked(True)
            m.addSeparator()
        entries = []
        for fid in dx.pin_functions(tg, pin):
            if fid == "gpio_in":
                entries += [("gpio_in", False, None, "GPIO input"),
                            ("gpio_in", True, None, "GPIO input, pull-up")]
            elif fid == "gpio_out":
                entries += [("gpio_out", None, 0, "GPIO output"),
                            ("gpio_out", None, 1, "GPIO output, starts high")]
            elif fid == "ain":
                entries.append((fid, None, None, f"ADC input AIN{dx.dd.AIN[tg][pin]}"))
            elif fid in dx.ROUTED:
                inst, sig = dx.ROUTED[fid]
                rs = dx.routes_of(tg, fid, pin)
                entries.append((fid, None, None, f"{inst} {sig} (route {'/'.join(rs)})"))
            else:
                entries.append((fid, None, None, dx.func_text(self.cfg, fid)))
        last_kind = None
        for fid, pull, level, text in entries:
            kind = "gpio" if fid.startswith("gpio") else "unused" if fid == "unused" else \
                dx.FUNCS[fid][3]
            if last_kind is not None and kind != last_kind:
                m.addSeparator()
            last_kind = kind
            a = m.addAction(QIcon(swatch(func_color(fid))), text)
            a.setCheckable(True)
            a.setChecked(fid == cur and (pull is None or bool(pc["pull"]) == pull) and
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
                                 "NAME_read(); board.h NAME_PORT / NAME_PIN / NAME_bm; ADC "
                                 "inputs ADC_CH_NAME")
        self.pin_name.editingFinished.connect(self._pin_name_changed)
        self.pin_level = QComboBox()
        self.pin_level.addItem("Low", 0)
        self.pin_level.addItem("High", 1)
        self.pin_level.activated.connect(
            lambda _i: self._pin_opt("level", self.pin_level.currentData()))
        self.pin_sense = QComboBox()
        for v, t in dx.SENSES:
            self.pin_sense.addItem(t, v)
        self.pin_sense.activated.connect(
            lambda _i: self._pin_opt("sense", self.pin_sense.currentData()))
        self.pin_rows = []
        for r, (lab, wid) in enumerate((("Function", self.pin_func), ("Name", self.pin_name),
                                        ("Output starts", self.pin_level),
                                        ("Interrupt on", self.pin_sense))):
            wid.setFixedWidth(FIELD_W)
            lb = QLabel(lab)
            g.addWidget(lb, r, 0)
            g.addWidget(wid, r, 1, Qt.AlignRight)
            self.pin_rows.append((lb, wid))
        self.pin_pull = QCheckBox("Internal pull-up")
        self.pin_pull.toggled.connect(lambda v: self._pin_opt("pull", bool(v)))
        self.pin_inv = QCheckBox("Inverted input (INVEN)")
        self.pin_inv.toggled.connect(lambda v: self._pin_opt("invert", bool(v)))
        g.addWidget(self.pin_pull, 4, 0, 1, 2)
        g.addWidget(self.pin_inv, 5, 0, 1, 2)
        lay.addLayout(g)
        self.pin_note = QLabel()
        self.pin_note.setWordWrap(True)
        self.pin_note.setStyleSheet("color: #8fd3ff; padding-top: 6px;")
        lay.addWidget(self.pin_note)
        lay.addStretch(1)
        return w

    def _pin_page_refresh(self):
        pin = self.sel
        on = pin is not None and pin in dx.target_pins(self.cfg["target"])
        for lb, wid in self.pin_rows:
            lb.setVisible(on)
            wid.setVisible(on)
        self.pin_pull.setVisible(on)
        self.pin_inv.setVisible(on)
        if not on:
            self.pin_title.setText("Pin")
            self.pin_alt.setText("Click a pin in the drawing: a menu gives its function, this "
                                 "page its name and options.")
            self.pin_note.setText("")
            return
        tg = self.cfg["target"]
        pc = self.cfg["pins"][pin]
        f = pc["func"]
        self.pin_title.setText(f"{pin} - pin {dx.pin_number(tg, pin)}")
        self.pin_alt.setText(dx.pin_alt(tg, pin))
        self.pin_func.blockSignals(True)
        self.pin_func.clear()
        fids = dx.pin_functions(tg, pin)
        if f in dx.CLOCK_FUNCS:
            fids = [f] + fids
        for fid in fids:
            text = (f"ADC input AIN{dx.dd.AIN[tg][pin]}" if fid == "ain" else
                    dx.func_text(self.cfg, fid))
            self.pin_func.addItem(QIcon(swatch(func_color(fid))), text, fid)
        self.pin_func.setCurrentIndex(max(0, self.pin_func.findData(f)))
        self.pin_func.blockSignals(False)
        if not self.pin_name.hasFocus():
            self.pin_name.setText(pc["label"])
        self.pin_name.setEnabled(f not in ("unused", "reset") and f not in dx.CLOCK_FUNCS)
        self.pin_level.setCurrentIndex(int(pc["level"]))
        self.pin_sense.setCurrentIndex(max(0, self.pin_sense.findData(pc["sense"])))
        for (lb, wid), en in zip(self.pin_rows[2:], (f == "gpio_out", f == "gpio_in")):
            lb.setEnabled(en)
            wid.setEnabled(en)
        for wid, val, en in ((self.pin_pull, pc["pull"], f == "gpio_in" or
                              f.endswith(("_rxd", "_miso"))),
                             (self.pin_inv, pc["invert"], f in ("gpio_in", "gpio_out"))):
            wid.blockSignals(True)
            wid.setChecked(bool(val))
            wid.setEnabled(en)
            wid.blockSignals(False)
        notes = []
        if pin in dx.pin_notes(tg):
            notes.append(dx.pin_notes(tg)[pin][0].upper() + dx.pin_notes(tg)[pin][1:] + ".")
        nm = dx.pin_name(self.cfg, pin)
        if f in ("gpio_in", "gpio_out"):
            notes.append(f"gpio.h: {nm}_read()" + (f", {nm}_high(), {nm}_low(), "
                                                    f"{nm}_toggle()" if f == "gpio_out" else ""))
            if f == "gpio_in" and pc["sense"] != "none":
                notes.append(f"gpio.c: PORT{pin[1]}_PORT_vect runs the user code "
                             f"pin_{nm.lower()}.")
        elif f == "ain":
            notes.append(f"adc.h: adc_read(ADC_CH_{nm.upper()}) (AIN{dx.dd.AIN[tg][pin]}).")
        elif f in dx.ROUTED:
            inst = dx.ROUTED[f][0].lower()
            notes.append(f"{inst.upper()} route {self.cfg['routes'][inst]} "
                         f"(PORTMUX). The {inst.upper()} page has its settings.")
        elif f in dx.CLOCK_FUNCS:
            notes.append("A clock pin: the System page sets it.")
        self.pin_note.setText("\n".join(notes))

    # ── helpers of the pages ──
    def _route_combo(self, p, per):
        def opts(c):
            return [(r, dx.route_text(c["target"], per, r))
                    for r in dx.route_order(c["target"], per.upper())]

        def put(c, r):
            changed, busy = dx.set_route(c, per, r)
            self.status.setText(f"{per.upper()} route {r}" + (
                " - pins: " + ", ".join(sorted(changed)) if changed else "") + (
                "; busy, not taken: " + ", ".join(busy) if busy else ""))
        p.combo("Pins (PORTMUX route)", None, None, opts, get=lambda c: c["routes"].get(per),
                put=put, en=lambda c: dx.has(c, per))

    # ── pages ──
    def _page_system(self):
        p = Page(self, "System", "system.c / system.h: system_init() sets up the clock "
                 "(protected writes to CLKCTRL), the watchdog and the unused pins, then every "
                 "part.")
        d = lambda c: c["system"]                       # noqa: E731

        def set_and_clock(key):
            def put(c, v):
                c["system"][key] = v
                ch = dx.set_clock(c)
                if ch:
                    self.status.setText("Clock pins: " + ", ".join(sorted(ch)))
            return put
        p.section("Clock")
        p.combo("Clock source", d, "clock",
                lambda c: [(k, t) for k, t in dx.CLOCKS if k != "xoschf" or dx.is_db(c)],
                put=set_and_clock("clock"))
        p.combo("OSCHF frequency", d, "oschf", [(v, dx.fmt_hz(v)) for v in dx.OSCHF_FREQS],
                put=set_and_clock("oschf"), vis=lambda c: c["system"]["clock"] == "oschf")
        p.check("Auto-tune the OSCHF from the 32.768 kHz crystal", d, "autotune",
                put=set_and_clock("autotune"), vis=lambda c: c["system"]["clock"] == "oschf")
        p.edit_combo("Crystal frequency", d, "xtal_hz", (4_000_000, 8_000_000, 10_000_000,
                                                         12_000_000, 16_000_000, 20_000_000,
                                                         24_000_000), "",
                     vis=lambda c: c["system"]["clock"] == "xoschf")
        p.edit_combo("External clock", d, "extclk_hz", (8_000_000, 10_000_000, 16_000_000,
                                                         20_000_000, 24_000_000), "",
                     vis=lambda c: c["system"]["clock"] == "extclk")
        p.combo("Prescaler (PDIV)", d, "pdiv",
                [(v, "Off (/ 1)" if v == 1 else f"/ {v}") for v in dx.PDIVS],
                put=set_and_clock("pdiv"))
        p.check("Clock output at CLKOUT", d, "clkout", put=set_and_clock("clkout"))

        def clock_hint(c):
            s = c["system"]
            out = [f"System clock {dx.fmt_hz(self.f_cpu)}."]
            cp = dx.clock_pins(c["target"])
            if dx.uses_xosc32k(c) and "xtal32k1" in cp:
                out.append(f"The 32.768 kHz crystal is at {cp['xtal32k1']} / "
                           f"{cp['xtal32k2']}.")
            if s["clock"] == "xoschf" and "xtalhf1" in cp:
                out.append(f"The crystal is at {cp['xtalhf1']} / {cp['xtalhf2']}.")
            pf = self.project_f_cpu()
            if pf is not None and pf != self.f_cpu:
                out.append(f"The project's F_CPU is {dx.fmt_hz(pf)}; Generate sets it to "
                           f"{dx.fmt_hz(self.f_cpu)}.")
            return "<br>".join(out)
        p.info(clock_hint)
        p.spin("Supply voltage (VDD)", d, "vdd_mv", 1800, 5500, " mV")
        p.section("Watchdog")
        p.combo("Watchdog", d, "wdt", [("off", "Off"), ("on", "Reset")])
        p.combo("Time-out", d, "wdt_period", list(dx.WDT_PERIODS),
                en=lambda c: c["system"]["wdt"] != "off")
        p.section("Pins and files")
        p.combo("Unused pins", d, "unused", list(dx.UNUSED_MODES))
        p.check("Enable interrupts at the end (sei())", d, "sei")
        p.check("Write main.c (calls system_init(); its user code stays)", d, "main",
                tip="A main.c that was not generated is kept as .bak")
        p.info(lambda c: "Files: board.h, " + ", ".join(
            f"{m}.c/.h" for m in ["system"] + dx.modules(c)) + (
            ", main.c" if c["system"]["main"] else ""))
        return p

    def _usart_page(self, u):
        U = u.upper()
        p = Page(self, U, lambda c: (
            f"{u}.c / {u}.h: {U}, asynchronous. Its pins follow the route; a pin of another "
            "route in the drawing moves it there."))
        d = lambda c: c[u]                              # noqa: E731
        g, s = self._use(u)
        p.check(f"Use {U} (takes TX and RX of the route)", d, None, get=g, put=s)
        on = lambda c: dx.used(c, u)                    # noqa: E731
        self._route_combo(p, u)
        rx = lambda c: on(c) and f"{u}_rxd" in dx.funcs_of(c, u)   # noqa: E731
        tx = lambda c: on(c) and f"{u}_txd" in dx.funcs_of(c, u)   # noqa: E731
        p.edit_combo("Baud rate", d, "baud", dx.BAUDS, "", en=on)
        p.check("Double speed (CLK2X)", d, "clk2x", en=on)
        p.combo("Data bits", d, "bits", [(b, str(b)) for b in (5, 6, 7, 8)], en=on)
        p.combo("Parity", d, "parity", [("none", "None"), ("even", "Even"), ("odd", "Odd")],
                en=on)
        p.combo("Stop bits", d, "stop", [(1, "1"), (2, "2")], en=on)
        p.check("Receive with interrupt into a buffer", d, "rx_irq", en=rx)
        p.combo("Receive buffer", d, "rx_buf",
                [(n, f"{n} bytes") for n in (16, 32, 64, 128, 256)],
                en=lambda c: rx(c) and c[u]["rx_irq"])
        p.check("Pull-up at RX", d, "rx_pull", en=rx)
        p.check("printf() / scanf() through this USART (stdio)", d, "stdio", en=tx)

        def info(c):
            if not on(c):
                return ""
            r = dx.usart_baud(self.f_cpu, c[u]["baud"], c[u]["clk2x"])
            if r is None:
                return "This baud rate cannot be reached with this clock."
            return (f"BAUD = {r[0]}: {r[1]:.0f} baud, error {r[2]:+.2f} %. "
                    f"{u}_putc(), {u}_puts(), {u}_getc(), {u}_available().")
        p.info(info)
        return p

    def _spi_page(self, sp):
        S = sp.upper()
        p = Page(self, S, f"{sp}.c / {sp}.h: {S} master. Chip selects: GPIO outputs with a "
                 "name.")
        d = lambda c: c[sp]                             # noqa: E731
        g, s = self._use(sp)
        p.check(f"Use {S} (takes MOSI, MISO and SCK of the route)", d, None, get=g, put=s)
        on = lambda c: dx.used(c, sp)                   # noqa: E731
        self._route_combo(p, sp)
        p.combo("Mode", d, "mode", [(0, "0 (CPOL 0, CPHA 0)"), (1, "1 (CPOL 0, CPHA 1)"),
                                    (2, "2 (CPOL 1, CPHA 0)"), (3, "3 (CPOL 1, CPHA 1)")], en=on)
        p.combo("Bit order", d, "order", [("msb", "MSB first"), ("lsb", "LSB first")], en=on)
        p.combo("SCK", d, "div", lambda c: [(v, f"clock / {v} ({dx.fmt_hz(self.f_cpu / v)})")
                                            for v in dx.SPI_DIVS], en=on)
        p.info(lambda c: "" if not on(c) else
               f"{sp}_transfer(), {sp}_transfer_buf().")
        return p

    def _twi_page(self, tw):
        T = tw.upper()
        p = Page(self, T, f"{tw}.c / {tw}.h: {T} (I2C) host.")
        d = lambda c: c[tw]                             # noqa: E731
        g, s = self._use(tw)
        p.check(f"Use {T} (takes SDA and SCL of the route)", d, None, get=g, put=s)
        on = lambda c: dx.used(c, tw)                   # noqa: E731
        self._route_combo(p, tw)
        p.edit_combo("SCL frequency", d, "freq", (10000, 50000, 100000, 400000, 1000000), "",
                     en=on)
        p.check("Internal pull-ups at SDA / SCL (weak: external resistors are better)", d,
                "pullup", en=on)
        p.check("Time-out when the bus hangs", d, "timeout", en=on)

        def info(c):
            if not on(c):
                return ""
            r = dx.twi_baud(self.f_cpu, c[tw]["freq"])
            if r is None:
                return "This frequency cannot be reached with this clock."
            return (f"MBAUD = {r[0]}: SCL about {dx.fmt_hz(r[1])} (rise time "
                    f"{dx.TWI_RISE_NS} ns). {tw}_write(), {tw}_read(), {tw}_write_read().")
        p.info(info)
        return p

    def _timer_page(self, t):
        T = t.upper()
        tca = t.startswith("tca")
        p = Page(self, T, lambda c: (
            f"timer.c / timer.h: {T}, " + ("16 bit, 3 compare channels (WO0 .. WO2). "
                                          if tca else "16 bit, 1 output (WO). ") +
            "Give a pin the output function, or choose the route here."))
        d = lambda c: c[t]                              # noqa: E731
        g, s = self._use(t)
        p.check(f"Use {T}", d, None, get=g, put=s)
        on = lambda c: dx.used(c, t)                    # noqa: E731
        self._route_combo(p, t)
        p.combo("Mode", d, "mode", list(dx.timer_modes(t)), en=on)
        if tca:
            p.combo("Prescaler", d, "presc", [(k, f"clock / {k}") for k in dx.TCA_PRESC],
                    en=on)
        else:
            p.combo("Clock", d, "clock", [(k, txt) for k, txt, _ in dx.TCB_CLOCKS], en=on)
        p.spin("Period (TOP)", d, "period", 1, lambda c: dx.timer_max(c, t), en=on,
               group=True)
        p.edit_combo("Frequency (fits prescaler and period)", lambda c: _FreqProxy(self, t),
                     "freq", (50, 100, 500, 1000, 5000, 10000, 20000, 50000, 100000), " Hz",
                     en=on)
        if tca:
            for ch in range(3):
                def get(c, ch=ch):
                    return c[t]["duty"][ch]

                def put(c, v, ch=ch):
                    c[t]["duty"][ch] = v
                p.spin(f"Duty cycle WO{ch} at the start", d, None, 0, 100, " %", get=get,
                       put=put, en=lambda c: on(c) and c[t]["mode"] != "timer")
        else:
            p.spin("Duty cycle at the start", d, "duty", 0, 100, " %",
                   en=lambda c: on(c) and c[t]["mode"] == "pwm8")
        p.check("Interrupt each period", d, "irq", en=on)

        def info(c):
            if not on(c):
                return ""
            hz = dx.timer_freq(c, t, self.f_cpu)
            outs = ", ".join(f"{dx.FUNCS[f][1].split()[-1]} {p_}"
                             for f, p_ in sorted(dx.funcs_of(c, t).items()))
            return (f"{dx.fmt_hz(hz)}, one step {dx.fmt_hz(dx.timer_clock(c, t, self.f_cpu))}. "
                    + (f"Outputs: {outs}. " if outs else "") +
                    f"{t}_set_duty(), " + (f"{t}_set_period(), " if tca else "") +
                    f"{t}_start() / {t}_stop()" +
                    (f"; the interrupt runs the user code {t}_"
                     f"{'overflow' if tca else 'period'}." if c[t]["irq"] else "."))
        p.info(info)
        return p

    def _page_adc(self):
        p = Page(self, "ADC", lambda c: (
            "adc.c / adc.h: give pins the function 'ADC input' (" + ", ".join(
                f"{p_} AIN{n}" for p_, n in sorted(dx.dd.AIN[c["target"]].items(),
                                                   key=lambda x: x[1])) +
            "). adc_read(ADC_CH_x), adc_read_mv(ADC_CH_x)."))
        d = lambda c: c["adc"]                          # noqa: E731
        on = lambda c: dx.used(c, "adc")                # noqa: E731
        p.combo("Reference", d, "ref", list(dx.ADC_REFS))
        p.spin("VREFA voltage", d, "aref_mv", 1000, 5500, " mV",
               en=lambda c: c["adc"]["ref"] == "vrefa")
        p.combo("Resolution", d, "res", [(12, "12 bit"), (10, "10 bit")])
        p.combo("Accumulate samples", d, "accum",
                [(n, "1 (off)" if n == 1 else str(n)) for n in dx.ADC_ACCUM])
        p.spin("Sample length (SAMPLEN)", d, "samplen", 0, 255, " ADC clocks")
        p.check("Temperature sensor (ADC_CH_TEMP)", d, "temp")
        p.info(lambda c: "Not used: no pin is an ADC input." if not on(c) else
               f"ADC clock {dx.fmt_hz(self.f_cpu / dx.adc_div(self.f_cpu))} (clock / "
               f"{dx.adc_div(self.f_cpu)}). Channels: " +
               ", ".join(f"ADC_CH_{n}" for n, _ in dx.adc_channels(c)))
        return p

    def _page_dac(self):
        p = Page(self, "DAC", lambda c: (
            f"dac.c / dac.h: 10 bit output at {dx.fixed(c['target'], 'DAC0_OUT')}. "
            "dac_write(0 .. 1023)."))
        d = lambda c: c["dac"]                          # noqa: E731
        g, s = self._use("dac")
        p.check(lambda c: f"Use the DAC (takes {dx.fixed(c['target'], 'DAC0_OUT')})", d,
                None, get=g, put=s)
        p.combo("Reference", d, "ref", list(dx.ADC_REFS), en=lambda c: dx.used(c, "dac"))
        return p

    def _page_rtc(self):
        p = Page(self, "RTC", "rtc.c / rtc.h: the periodic interrupt timer (PIT) of the RTC; "
                 "it runs in all sleep modes.")
        d = lambda c: c["rtc"]                          # noqa: E731
        g, s = self._use("rtc")
        p.check("Use the RTC periodic interrupt", d, None, get=g, put=s)
        on = lambda c: dx.used(c, "rtc")                # noqa: E731

        def put_clock(c, v):
            c["rtc"]["clock"] = v
            dx.set_clock(c)
        p.combo("Clock", d, "clock", [("osc32k", "Internal 32.768 kHz (OSC32K)"),
                                      ("xosc32k", "32.768 kHz crystal (XOSC32K)")],
                put=put_clock, en=on)
        p.combo("Period", d, "period", list(dx.RTC_PERIODS), en=on)
        p.check("Interrupt (user code rtc_pit)", d, "irq", en=on)
        return p


def _bind(key):
    if key in dx.USARTS:
        return lambda self: self._usart_page(key)
    if key in dx.SPIS:
        return lambda self: self._spi_page(key)
    if key in dx.TWIS:
        return lambda self: self._twi_page(key)
    return lambda self: self._timer_page(key)


for _k in dx.USARTS + dx.SPIS + dx.TWIS + dx.TIMERS:
    setattr(DxCodeGenWindow, f"_page_{_k}", _bind(_k))
