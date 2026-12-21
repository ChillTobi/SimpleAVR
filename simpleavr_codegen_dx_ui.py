"""The code generator's window for the AVR DA, DB, DD, DU and EB families: the chip of the
pin derivative chosen in the window (14 .. 64 pins, SOIC / DIP or VQFN pin numbers) with the
flash size of the project's device, a click on a pin gives it its function; pages with the
settings of the peripherals (clock, USARTs, SPIs, TWIs, TCA / TCB / TCD / TCE / TCF timers,
ADC, DAC, AC, ZCD, CCL, events, OPAMP, RTC, the
AVR DU's USB), a preview of the code and Generate. The drawing, the pages and Generate are
those of the AVR window (simpleavr_codegen_ui), driven by simpleavr_codegen_dx."""

import os

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import (QWidget, QVBoxLayout, QGridLayout, QLabel, QComboBox, QLineEdit,
                             QCheckBox, QMenu)

import simpleavr_codegen_dx as dx
from simpleavr_codegen_ui import CodeGenWindow, Page, field_w, swatch

_COL = {"usart": "uart", "spi": "spi", "twi": "i2c", "tca": "timer", "tcb": "timer",
        "tcd": "timer", "tce": "timer", "tcf": "timer", "ac": "analog", "zcd": "analog", "op": "analog", "lut": "logic"}
PAGES = ((("pin", "Pin", None), ("system", "System", "#a0a0a0")) +
         tuple((i, i.upper(), _COL[i.rstrip("0123456789")]) for i in
               dx.USARTS + dx.SPIS + dx.TWIS + dx.TIMERS + dx.TCDS) +
         (("adc", "ADC", "analog"), ("dac", "DAC", "analog")) +
         tuple((i, i.upper(), _COL[i.rstrip("0123456789")]) for i in dx.ACS + dx.ZCDS) +
         tuple((i, i.upper(), "analog") for i in dx.OPS) +
         tuple((i, i.upper(), "logic") for i in dx.LUTS) +
         (("evsys", "Events", "event"), ("rtc", "RTC", "clock"), ("usb", "USB", "usb"),
          ("nvm", "EEPROM", "#a0a0a0"), ("safety", "Safety", "#a0a0a0"),
          ("timebase", "Time base", "#90a4ae"), ("ssd1306", "OLED", "#80cbc4"), ("nrf24", "nRF24L01", "#ce93d8"), ("hd44780", "LCD", "#ffcc80"), ("ds18b20", "DS18B20", "#ef9a9a"), ("rtc_clock", "RTC", "#a5d6a7"), ("w25q", "SPI flash", "#b0bec5"), ("example", "Examples", "#fff59d"), ("code", "Code preview", None)))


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
            f"{self.t.upper()}: " + ("increment" if dx.tcf_nco(self.win.cfg, self.t) else
                                     "period") +
            f" {self.win.cfg[self.t]['period']}: {dx.fmt_hz(real)}")


class DxCodeGenWindow(CodeGenWindow):
    cg = dx
    PAGES = PAGES

    @staticmethod
    def page_shown(cfg, key):
        if key in dx.ALL_INSTANCES_LOWER or key in ("dac", "usb"):
            return dx.has(cfg, key)
        if key == "safety":
            return bool(dx.feat(cfg, "safety"))
        return True

    def __init__(self, main, settings):
        super().__init__(main, settings)
        self.target.setFixedWidth(field_w())     # 'AVR DB, 64 pins (TQFP / VQFN)'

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
            if f in dx.oschf_freqs(cfg):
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
        self.legend.set_entries(dx.LEGEND, dx.KIND_COLORS)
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
            wid.setFixedWidth(field_w())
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
        elif f == "ac_in":
            notes.append("An analog comparator input: the AC pages choose it.")
        elif dx.FUNCS[f][3] in dict((k, 1) for k, _, _ in self.PAGES):
            notes.append(f"The {dx.FUNCS[f][3].upper()} page has its settings.")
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
        p.combo("Pins (PORTMUX route)" if not per.startswith("evout") else "Route", None,
                None, opts, get=lambda c: c["routes"].get(per), put=put,
                en=lambda c: per in c["routes"], vis=lambda c: per in c["routes"])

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
                lambda c: dx.clocks(c),
                put=set_and_clock("clock"))
        p.combo("OSCHF frequency", d, "oschf",
                lambda c: [(v, dx.fmt_hz(v)) for v in dx.oschf_freqs(c)],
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
        pll = lambda c: c["pll"]                        # noqa: E731
        has_pll = dx.has_pll                            # noqa: E731

        def put_pll(key):
            def put(c, v):
                c["pll"][key] = v
                dx.set_clock(c)
            return put
        p.section("PLL (for TCF0 and the CCL)", vis=has_pll)
        p.combo("Source", pll, "src", list(dx.PLL_SOURCES), put=put_pll("src"), vis=has_pll)
        p.combo("Source divider", pll, "srcdiv",
                [(v, "Off (/ 1)" if v == 1 else f"/ {v}") for v in dx.PLL_SRCDIVS],
                put=put_pll("srcdiv"), vis=has_pll)
        p.combo("Multiplier", pll, "mul", [(v, f"x {v}") for v in dx.PLL_MULS],
                put=put_pll("mul"), vis=has_pll)
        p.combo("Output divider", pll, "div", [(1, "Off (/ 1)"), (2, "/ 2")],
                put=put_pll("div"), vis=has_pll)

        def pll_hint(c):
            if not has_pll(c):
                return ""
            u = dx.pll_users(c)
            return (f"PLL {dx.fmt_hz(dx.pll_hz(c))} (input {dx.fmt_hz(dx.pll_input_hz(c))}). "
                    + (f"Used by {', '.join(u)}; system_init() starts it." if u else
                       "It runs when TCF0 or a LUT takes the clock 'PLL'."))
        p.info(pll_hint)
        p.section("Watchdog")
        p.combo("Watchdog", d, "wdt", [("off", "Off"), ("on", "Reset")])
        p.combo("Time-out", d, "wdt_period", list(dx.WDT_PERIODS),
                en=lambda c: c["system"]["wdt"] != "off")
        p.combo("Window (no reset within it)", d, "wdt_window", list(dx.WDT_WINDOWS),
                en=lambda c: c["system"]["wdt"] != "off",
                tip="A wdr in the closed window resets the chip too")
        p.section("Reset and supply")
        p.check("Keep the reset cause (system_reset_flags)", d, "reset_flags")
        p.combo("Voltage level monitor (VLM)", d, "vlm", list(dx.VLM_LEVELS))
        p.combo("VLM interrupt when", d, "vlm_edge", list(dx.VLM_EDGES),
                en=lambda c: c["system"]["vlm"] != "OFF")
        p.check("Interrupt when VDDIO2 comes or goes (MVIO)", d, "mvio_irq",
                vis=lambda c: dx.feat(c, "mvio"))
        p.check("Check the CRC of the flash at the start (CRCSCAN)", d, "crc",
                tip="Needs the CRC-16 of the flash in its last two bytes, written by a "
                    "post-build step; system_flash_ok() gives the result")
        p.info(lambda c: "system_reset(): a software reset." +
               (" The VLM works while the brown-out detector is on (fuse BODCFG); its level "
                "is relative to the BOD level. The interrupt runs the user code vlm."
                if c["system"]["vlm"] != "OFF" else "") +
               (" system_vddio2_ok() reads the VDDIO2 status." if dx.feat(c, "mvio") else "") +
               (" The CRC covers the whole flash: the last two bytes must hold the CRC-16 "
                "(CCITT) of everything before them, otherwise system_flash_ok() returns 0."
                if c["system"]["crc"] else ""))
        p.section("Interrupts")
        p.combo("High priority interrupt (level 1)", d, "irq_hi",
                lambda c: [("", "None")] + [(v, v.replace("_", " ")) for v in dx.dd.VECTORS[
                    c["target"]]])
        p.check("Round robin for the normal interrupts", d, "irq_rr")
        p.section("Sleep")
        p.combo("Sleep mode", d, "sleep", list(dx.SLEEP_MODES))
        p.info(lambda c: "system_sleep() sleeps in this mode until an interrupt (it "
               "enables interrupts). In standby only the parts with RUNSTDBY run; in "
               "power-down the pin interrupts (both edges / level), the RTC/PIT, the "
               "watchdog and TWI address match wake it.")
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
            f"{u}.c / {u}.h: {U}. Its pins follow the route; a pin of another route in the "
            "drawing moves it there. XCK and XDIR: give their pins the function for the "
            "synchronous, SPI and RS-485 modes."))
        d = lambda c: c[u]                              # noqa: E731
        g, s = self._use(u)
        p.check(f"Use {U} (takes TX and RX of the route)", d, None, get=g, put=s)
        on = lambda c: dx.used(c, u)                    # noqa: E731
        self._route_combo(p, u)
        rx = lambda c: on(c) and f"{u}_rxd" in dx.funcs_of(c, u)   # noqa: E731
        tx = lambda c: on(c) and f"{u}_txd" in dx.funcs_of(c, u)   # noqa: E731
        def put_mode(c, v):
            c[u]["mode"] = v
            sig = {"sync": "XCK", "mspi": "XCK", "rs485": "XDIR"}.get(v)
            if sig and on(c):                   # its pin, when free
                pad = dx.route_pins(c["target"], U, c["routes"][u]).get(sig)
                if pad and pad in c["pins"] and c["pins"][pad]["func"] == "unused":
                    dx.assign(c, pad, f"{u}_{sig.lower()}")
        p.combo("Mode", d, "mode", list(dx.USART_MODES), en=on, put=put_mode)
        mspi = lambda c: c[u]["mode"] == "mspi"            # noqa: E731
        uart = lambda c: on(c) and not mspi(c)             # noqa: E731
        asy = lambda c: uart(c) and c[u]["mode"] != "sync"  # noqa: E731
        p.edit_combo(lambda c: "SCK frequency" if mspi(c) else "Clock (XCK)"
                     if c[u]["mode"] == "sync" else "Baud rate", d, "baud", dx.BAUDS, "", en=on)
        p.combo("SPI mode", d, "spi_mode", [(0, "0 (CPOL 0, CPHA 0)"), (1, "1 (CPOL 0, CPHA 1)"),
                                            (2, "2 (CPOL 1, CPHA 0)"), (3, "3 (CPOL 1, CPHA 1)")],
                en=on, vis=mspi)
        p.combo("Bit order", d, "order", [("msb", "MSB first"), ("lsb", "LSB first")], en=on,
                vis=mspi)
        p.check("Double speed (CLK2X)", d, "clk2x", en=asy, vis=lambda c: not mspi(c))
        p.combo("Data bits", d, "bits", [(b, str(b)) for b in (5, 6, 7, 8)], en=uart,
                vis=lambda c: not mspi(c))
        p.combo("Parity", d, "parity", [("none", "None"), ("even", "Even"), ("odd", "Odd")],
                en=uart, vis=lambda c: not mspi(c))
        p.combo("Stop bits", d, "stop", [(1, "1"), (2, "2")], en=uart, vis=lambda c: not mspi(c))
        rx1 = lambda c: (rx(c) or (on(c) and c[u]["mode"] == "onewire")) and not mspi(c)  # noqa
        p.check("Receive with interrupt into a buffer", d, "rx_irq", en=rx1,
                vis=lambda c: not mspi(c))
        p.combo("Receive buffer", d, "rx_buf",
                [(n, f"{n} bytes") for n in (16, 32, 64, 128, 256)],
                en=lambda c: rx1(c) and c[u]["rx_irq"], vis=lambda c: not mspi(c))
        p.check("Pull-up at RX", d, "rx_pull", en=lambda c: rx(c) and c[u]["mode"] != "onewire",
                vis=lambda c: not mspi(c))
        p.check("printf() / scanf() through this USART (stdio)", d, "stdio",
                en=lambda c: tx(c) and not mspi(c), vis=lambda c: not mspi(c))

        def info(c):
            if not on(c):
                return ""
            m = c[u]["mode"]
            if m in ("sync", "mspi"):
                r = dx.usart_sync_baud(self.f_cpu, c[u]["baud"])
                if r is None:
                    return "This clock cannot be reached (clock / 2 .. clock / 2046)."
                if m == "mspi":
                    return (f"SCK {dx.fmt_hz(r[1])}. {u}_transfer(), {u}_transfer_buf(); chip "
                            "selects: GPIO outputs.")
                return (f"XCK {dx.fmt_hz(r[1])} (this chip is the clock host). "
                        f"{u}_putc(), {u}_getc().")
            r = dx.usart_baud(self.f_cpu, c[u]["baud"], c[u]["clk2x"])
            if r is None:
                return "This baud rate cannot be reached with this clock."
            return (f"BAUD = {r[0]}: {r[1]:.0f} baud, error {r[2]:+.2f} %. "
                    f"{u}_putc(), {u}_puts(), {u}_getc(), {u}_available()." +
                    {"rs485": " XDIR is high while sending (the transceiver's DE / /RE).",
                     "onewire": " TXD is the open-drain line with a pull-up; every byte "
                     "sent is also received (read it back to check for collisions)."}.get(m, ""))
        p.info(info)
        return p

    def _spi_page(self, sp):
        S = sp.upper()
        p = Page(self, S, f"{sp}.c / {sp}.h: {S} as host (chip selects: GPIO outputs with a "
                 "name) or as client (the host selects it at SS).")
        d = lambda c: c[sp]                             # noqa: E731
        g, s = self._use(sp)
        p.check(f"Use {S} (takes MOSI, MISO and SCK of the route)", d, None, get=g, put=s)
        on = lambda c: dx.used(c, sp)                   # noqa: E731
        self._route_combo(p, sp)
        cl = lambda c: c[sp]["role"] == "client"       # noqa: E731

        def put_role(c, v):
            c[sp]["role"] = v
            pad = dx.route_pins(c["target"], S, c["routes"][sp]).get("SS")
            if pad and pad in c["pins"]:
                if v == "client" and on(c) and c["pins"][pad]["func"] == "unused":
                    dx.assign(c, pad, f"{sp}_ss")
                elif v != "client" and c["pins"][pad]["func"] == f"{sp}_ss":
                    dx.assign(c, pad, "unused")
        p.combo("Role", d, "role", [("host", "Host (master)"), ("client", "Client (slave)")],
                en=on, put=put_role)
        p.combo("Mode", d, "mode", [(0, "0 (CPOL 0, CPHA 0)"), (1, "1 (CPOL 0, CPHA 1)"),
                                    (2, "2 (CPOL 1, CPHA 0)"), (3, "3 (CPOL 1, CPHA 1)")], en=on)
        p.combo("Bit order", d, "order", [("msb", "MSB first"), ("lsb", "LSB first")], en=on)
        p.combo("SCK", d, "div", lambda c: [(v, f"clock / {v} ({dx.fmt_hz(self.f_cpu / v)})")
                                            for v in dx.SPI_DIVS], en=on,
                vis=lambda c: not cl(c))
        p.spin("First reply byte", d, "reply", 0, 255, en=on, vis=cl, hexa=True)
        p.combo("Receive buffer", d, "rx_buf", [(n, f"{n} bytes") for n in (16, 32, 64, 128)],
                en=on, vis=cl)
        p.info(lambda c: "" if not on(c) else
               (f"The interrupt stores each byte from the host and runs the user code "
                f"{sp}_rx; {sp}_read(), {sp}_available(), {sp}_set_reply() (the byte the host "
                "gets next). SCK, MOSI and SS come from the host." if cl(c) else
                f"{sp}_transfer(), {sp}_transfer_buf()."))
        return p

    def _twi_page(self, tw):
        T = tw.upper()
        p = Page(self, T, f"{tw}.c / {tw}.h: {T} (I2C) as host, or as client with a set of "
                 "registers.")
        d = lambda c: c[tw]                             # noqa: E731
        g, s = self._use(tw)
        p.check(f"Use {T} (takes SDA and SCL of the route)", d, None, get=g, put=s)
        on = lambda c: dx.used(c, tw)                   # noqa: E731
        self._route_combo(p, tw)
        cl = lambda c: c[tw]["role"] == "client"       # noqa: E731
        p.combo("Role", d, "role", [("host", "Host (master)"), ("client", "Client (slave)")],
                en=on)
        p.edit_combo("SCL frequency", d, "freq", (10000, 50000, 100000, 400000, 1000000), "",
                     en=on, vis=lambda c: not cl(c))
        p.spin("Address (7 bit)", d, "address", 0, 127, en=on, vis=cl, hexa=True)
        p.spin("Registers", d, "regs", 1, 256, en=on, vis=cl)
        p.check("Internal pull-ups at SDA / SCL (weak: external resistors are better)", d,
                "pullup", en=on)
        p.check("Time-out when the bus hangs", d, "timeout", en=on, vis=lambda c: not cl(c))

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
        tce = t.startswith("tce")
        tcf = t.startswith("tcf")
        what = ("16 bit, 3 compare channels (WO0 .. WO2). " if tca else
                "16 bit, 4 compare channels (WO0 .. WO3; with the WEX dead time channel n "
                "drives WO2n and WO2n+1). " if tce else
                "24 bit: a frequency at WO0, 8 bit PWM at WO0 / WO1, a numerically "
                "controlled oscillator (NCO) at WO0 or a periodic interrupt. " if tcf else
                "16 bit, 1 output (WO). ")
        p = Page(self, T, lambda c: (
            f"timer.c / timer.h: {T}, " + what +
            "Give a pin the output function, or choose the route here."))
        d = lambda c: c[t]                              # noqa: E731
        g, s = self._use(t)
        p.check(f"Use {T}", d, None, get=g, put=s)
        on = lambda c: dx.used(c, t)                    # noqa: E731
        self._route_combo(p, t)
        def put_mode(c, v):
            c[t]["mode"] = v
            if c[t]["period"] > dx.timer_max(c, t):
                c[t]["period"] = dx.timer_max(c, t)
        p.combo("Mode", d, "mode", list(dx.timer_modes(t)), en=on, put=put_mode)
        if tca or tce:
            p.combo("Prescaler", d, "presc", [(k, f"clock / {k}") for k in dx.TCA_PRESC],
                    en=on)
        elif tcf:
            def put_tcf_clock(c, v):
                c[t]["clock"] = v
                dx.set_clock(c)                 # the PLL from EXTCLK takes its pin
            p.combo("Clock", d, "clock", lambda c: dx.tcf_clocks(c), en=on, put=put_tcf_clock)
            p.combo("Prescaler", d, "presc", [(k, f"clock / {k}") for k in dx.TCF_PRESC],
                    en=on)
        else:
            p.combo("Clock", d, "clock", [(k, txt) for k, txt, _ in dx.TCB_CLOCKS], en=on)
        split = lambda c: tca and c[t]["mode"] == "split"     # noqa: E731
        meas = lambda c: c[t]["mode"] in dx.TCB_MEASURE and t.startswith("tcb")  # noqa: E731
        p.spin(lambda c: "Period of WO0..2 (LPER)" if split(c) else
               "NCO increment (CMP)" if dx.tcf_nco(c, t) else
               "Period (CMP2)" if tcf and c[t]["mode"] == "pwm8" else
               "Time-out (CCMP)" if c[t]["mode"] == "timeout" else
               "Pulse length (CCMP)" if c[t]["mode"] == "single" else "Period (TOP)", d,
               "period", 1, lambda c: dx.timer_max(c, t), en=lambda c: on(c) and not meas(c),
               group=True)
        if tca:
            p.spin("Period of WO3..5 (HPER)", d, "hperiod", 1, 255, en=on, vis=split)
        p.edit_combo("Frequency (sets the period)", lambda c: _FreqProxy(self, t),
                     "freq", (50, 100, 500, 1000, 5000, 10000, 20000, 50000, 100000), " Hz",
                     en=lambda c: on(c) and not meas(c))
        if tca or tce:
            for ch in range(6 if tca else 4):
                def get(c, ch=ch):
                    return c[t]["duty"][ch]

                def put(c, v, ch=ch):
                    c[t]["duty"][ch] = v
                lab = f"Duty cycle WO{ch} at the start" if tca else \
                    (lambda c, ch=ch: f"Duty cycle CMP{ch} (WO{2 * ch} / WO{2 * ch + 1})"
                     if c[t]["dti"] else f"Duty cycle WO{ch} at the start")
                p.spin(lab, d, None, 0, 100, " %", get=get,
                       put=put, en=lambda c: on(c) and c[t]["mode"] != "timer",
                       vis=None if ch < 3 or tce else split)
            if tce:
                p.check("Dead time with WEX0 (complementary pairs WO2n / WO2n+1)", d, "dti",
                        en=lambda c: on(c) and dx.has(c, "wex0"))
                dt = lambda c: on(c) and c[t]["dti"]    # noqa: E731
                p.spin("Dead time, low side (DTLS)", d, "dead_ls", 0, 255, " clocks", en=dt)
                p.spin("Dead time, high side (DTHS)", d, "dead_hs", 0, 255, " clocks", en=dt)
        elif tcf:
            pwm8 = lambda c: on(c) and c[t]["mode"] == "pwm8"   # noqa: E731
            for ch in range(2):
                def get(c, ch=ch):
                    return c[t]["duty"][ch]

                def put(c, v, ch=ch):
                    c[t]["duty"][ch] = v
                p.spin(f"Duty cycle WO{ch} (CMP{ch})", d, None, 0, 100, " %", get=get,
                       put=put, en=pwm8)
            p.combo("Pulse length (WGPULSE)", d, "pulse",
                    [(n, f"{n} clock{'s' if n > 1 else ''}") for n in dx.TCF_PULSES],
                    en=lambda c: on(c) and c[t]["mode"] == "ncopf")
        else:
            p.spin("Duty cycle at the start", d, "duty", 0, 100, " %",
                   en=lambda c: on(c) and c[t]["mode"] == "pwm8")
        if tca or tce:
            evs = lambda c: on(c) and not split(c) and dx.ev_channels(c) > 0  # noqa: E731
            p.section("Event inputs", vis=lambda c: dx.ev_channels(c) > 0)
            p.combo("Event input A", d, "evact_a", list(dx.EVACT_A), en=evs)
            p.combo("A reads", d, "ev_ch_a", self._ev_ch_opts,
                    en=lambda c: evs(c) and c[t]["evact_a"] != "off")
            p.combo("Event input B", d, "evact_b", list(dx.EVACT_B), en=evs)
            p.combo("B reads", d, "ev_ch_b", self._ev_ch_opts,
                    en=lambda c: evs(c) and c[t]["evact_b"] != "off")
        elif not tcf:
            evm = lambda c: on(c) and c[t]["mode"] in dx.TCB_EV_MODES   # noqa: E731
            p.combo("Event input", d, "ev_ch", self._ev_ch_opts, en=evm,
                    tip="The event system channel whose edges the TCB measures")
            p.combo("Edge", d, "edge", [(False, "Rising (or: high pulse)"),
                                        (True, "Falling (or: low pulse)")], en=evm)
            p.check("Noise filter (4 equal samples)", d, "filter", en=evm)
        p.check(lambda c: "Interrupt at each measurement" if not (tca or tce or tcf) and
                c[t]["mode"] in dx.TCB_MEASURE else
                "Interrupt each period", d, "irq",
                en=lambda c: on(c) and not (not (tca or tce or tcf) and
                                            c[t]["mode"] in dx.TCB_MEASURE))

        def info(c):
            if not on(c):
                return ""
            if not (tca or tce or tcf) and c[t]["mode"] in dx.TCB_EV_MODES:
                m = c[t]["mode"]
                ch = c[t]["ev_ch"]
                gen = c["evsys"]["ch"][ch]["gen"] if ch < dx.ev_channels(c) else "OFF"
                src = (f"Channel {ch} ({gen.replace('_', ' ')})" if gen != "OFF" else
                       f"Channel {ch} has no generator yet (Events page)")
                step = dx.fmt_hz(dx.timer_clock(c, t, self.f_cpu))
                return (src + f"; one count {step}. " + {
                    "capt": f"{t}_capture: the count at the edge; {t}_new is set.",
                    "frq": f"{t}_capture: counts between two edges (period); {t}_new is set.",
                    "pw": f"{t}_capture: counts of the pulse; {t}_new is set.",
                    "frqpw": f"{t}_period and {t}_capture (pulse width) in counts; {t}_new "
                             "is set.",
                    "timeout": f"The edge restarts the count; at the compare value the "
                               f"interrupt runs the user code {t}_timeout.",
                    "single": f"Each edge gives one pulse at WO as long as the compare value; "
                              f"{t}_set_compare()."}[m] + " The interrupt runs in the user "
                    "code " + {"timeout": f"{t}_timeout", "single": f"{t}_pulse"}.get(
                        m, f"{t}_capture") + ".")
            hz = dx.timer_freq(c, t, self.f_cpu)
            outs = ", ".join(f"{dx.FUNCS[f][1].split()[-1]} {p_}"
                             for f, p_ in sorted(dx.funcs_of(c, t).items()))
            if split(c):
                return (f"Low {dx.fmt_hz(hz)}, high "
                        f"{dx.fmt_hz(dx.timer_freq(c, t, self.f_cpu, True))}. " +
                        (f"Outputs: {outs}. " if outs else "") +
                        f"{t}_set_duty(0 .. 5, %), {t}_start() / {t}_stop()" +
                        (f"; the interrupt runs the user code {t}_underflow."
                         if c[t]["irq"] else "."))
            return (f"{dx.fmt_hz(hz)}, one step {dx.fmt_hz(dx.timer_clock(c, t, self.f_cpu))}. "
                    + (f"Outputs: {outs}. " if outs else "") +
                    (f"{t}_set_compare(), " if tcf and c[t]["mode"] != "pwm8" else
                     f"{t}_set_duty(), ") +
                    ("The NCO's frequency steps are f x 1 / 2^24; its output jitters by one "
                     "clock. " if dx.tcf_nco(c, t) else "") +
                    (f"{t}_set_period(), " if tca or tce else "") +
                    f"{t}_start() / {t}_stop()" +
                    (f"; the interrupt runs the user code {t}_"
                     f"{'overflow' if tca or tce else 'period'}." if c[t]["irq"] else "."))
        p.info(info)
        return p

    @staticmethod
    def _ev_ch_opts(c):
        return [(n, f"Channel {n}" + (f" ({c['evsys']['ch'][n]['gen'].replace('_', ' ')})"
                                       if c["evsys"]["ch"][n]["gen"] != "OFF" else
                                       " (no generator yet)"))
                for n in range(dx.ev_channels(c))]

    def _claim_put(self, per, key):
        """put of a setting that changes the pins a peripheral needs."""
        def put(c, v):
            c[per][key] = v
            if c[per]["on"]:
                changed, busy = dx.claim(c, per)
                self.status.setText(f"{per.upper()}" + (
                    " - pins: " + ", ".join(sorted(changed)) if changed else "") + (
                    "; busy, not taken: " + ", ".join(busy) if busy else ""))
        return put

    def _tcd_page(self, t):
        T = t.upper()
        p = Page(self, T, f"timer.c / timer.h: {T}, 12 bit PWM in one ramp mode: WOA and "
                 "WOB (WOC follows WOA, WOD follows WOB). Give the pins the output function "
                 "or choose the route here.")
        d = lambda c: c[t]                              # noqa: E731
        g, s = self._use(t)
        p.check(f"Use {T}", d, None, get=g, put=s)
        on = lambda c: dx.used(c, t)                    # noqa: E731
        self._route_combo(p, t)
        p.combo("Clock", d, "clock", lambda c: dx.tcd_clocks(c), en=on)

        def get_presc(c):
            return f"{c[t]['cntpres']}x{c[t]['syncpres']}"

        def put_presc(c, v):
            a, b = v.split("x")
            c[t]["cntpres"], c[t]["syncpres"] = int(a), int(b)
        p.combo("Prescaler", d, None, [(f"{a}x{b}", f"/ {n} (counter {a}, sync {b})")
                                       for n, a, b in dx.TCD_PRESC],
                get=get_presc, put=put_presc, en=on)
        p.spin("Period (CMPBCLR)", d, "period", 1, 4095, en=on, group=True)
        p.edit_combo("Frequency (sets the period)", lambda c: _FreqProxy(self, t),
                     "freq", (1000, 10000, 20000, 50000, 100000, 200000, 500000), " Hz", en=on)
        p.combo("Outputs", d, "outputs",
                [("independent", "Independent"),
                 ("complementary", "Complementary, dead time")], en=on,
                tip="Independent: WOA high from the start of the period, WOB high at its "
                    "end. Complementary: WOA, dead time, WOB, dead time.")
        p.spin("Duty cycle WOA", d, "duty_a", 0, 100, " %", en=on)
        p.spin("Duty cycle WOB", d, "duty_b", 0, 100, " %", en=on,
               vis=lambda c: c[t]["outputs"] == "independent")
        p.spin("Dead time", d, "dead", 0, 255, " counts", en=on,
               vis=lambda c: c[t]["outputs"] == "complementary")
        p.check("Interrupt each period (overflow)", d, "irq", en=on)

        def info(c):
            if not on(c):
                return ""
            hz = dx.timer_freq(c, t, self.f_cpu)
            step = dx.timer_clock(c, t, self.f_cpu)
            a, b, cc, dd_ = dx.tcd_compare(c)
            return (f"{dx.fmt_hz(hz)}, one step {dx.fmt_hz(step)} ({1e9 / step:.4g} ns). "
                    f"CMPASET {a}, CMPACLR {b}, CMPBSET {cc}, CMPBCLR {dd_}. "
                    f"{t}_set_duty(a, b), {t}_set_compare(), {t}_start() / {t}_stop().")
        p.info(info)
        return p

    def _ac_page(self, a):
        A = a.upper()
        p = Page(self, A, lambda c: (
            f"ac.c / ac.h: analog comparator {A}; {a}_state() is 1 when the positive input "
            "is above the negative one. Inputs: " + ", ".join(
                f"{k} {pad}" for k, pad in sorted(dx.dd.AC_IN[c['target']].get(A, {}).items()))
            + "."))
        d = lambda c: c[a]                              # noqa: E731
        g, s = self._use(a)
        p.check(f"Use {A} (takes the pins of its inputs)", d, None, get=g, put=s)
        on = lambda c: dx.used(c, a)                    # noqa: E731
        p.combo("Positive input", d, "pos", lambda c: dx.ac_input_text(c, a, "pos"),
                put=self._claim_put(a, "pos"), en=on)
        p.combo("Negative input", d, "neg", lambda c: dx.ac_input_text(c, a, "neg"),
                put=self._claim_put(a, "neg"), en=on)
        dac = lambda c: on(c) and c[a]["neg"] == "DACREF"     # noqa: E731
        p.spin("DACREF voltage", d, "dacref_mv", 0, 4096, " mV", en=dac)
        p.combo("DACREF reference", lambda c: c["acref"], "ref",
                [x for x in dx.ADC_REFS if x[0] != "vrefa"], en=dac,
                tip="VREF.ACREF: the same for all comparators")
        p.combo("Hysteresis", d, "hyst", list(dx.AC_HYST), en=on)
        p.check("Inverted output", d, "invert", en=on)
        p.combo("Interrupt", d, "irq", list(dx.EDGES),
                en=lambda c: on(c) and not dx.ac_window_on(c, a))
        win = lambda c: dx.ac_window_partner(c, a) is not None   # noqa: E731
        p.check(lambda c: f"Window: {A} is the lower limit, "
                f"{(dx.ac_window_partner(c, a) or 'ac?').upper()} the upper one", d, "window",
                en=on, vis=win)
        p.combo("Window interrupt", d, "win_irq", list(dx.AC_WIN_IRQS),
                en=lambda c: on(c) and c[a]["window"], vis=win)
        self._route_combo(p, a)

        def info(c):
            if not on(c):
                return ""
            out = []
            if c[a]["neg"] == "DACREF":
                n = dx.ac_dacref(c, a)
                out.append(f"DACREF = {min(n, 255)}: {dx.ref_mv(c, c['acref']['ref']) * min(n, 255) / 256:.0f} mV.")
            ps = [p_ for p_ in dx.pins_of(c, a)]
            out.append(f"Output at {', '.join(ps)}." if ps else
                       "No output pin (give the AC's output pin the function 'output').")
            if dx.ac_window_on(c, a):
                out.append(f"{a}_window(): 0 above, 1 inside, 2 below. Give both comparators "
                           "the same positive input (the signal); the negative inputs are the "
                           "limits." + (f" The interrupt runs the user code {a}_window."
                                        if c[a]["win_irq"] != "none" else ""))
            elif c[a]["irq"] != "none":
                out.append(f"The interrupt runs the user code {a}.")
            return " ".join(out)
        p.info(info)
        return p

    def _zcd_page(self, z):
        Z = z.upper()
        p = Page(self, Z, lambda c: (
            f"zcd.c / zcd.h: zero-cross detector {Z}, input ZCIN at "
            f"{dx.dd.ZCD_IN[c['target']].get(Z, '-')}. The AC voltage goes to ZCIN through a "
            "series resistor that limits the current (see the data sheet); "
            f"{z}_state() gives the side of zero."))
        d = lambda c: c[z]                              # noqa: E731
        g, s = self._use(z)
        p.check(f"Use {Z} (takes ZCIN)", d, None, get=g, put=s)
        on = lambda c: dx.used(c, z)                    # noqa: E731
        p.check("Inverted output", d, "invert", en=on)
        p.combo("Interrupt", d, "irq", list(dx.EDGES), en=on)
        self._route_combo(p, z)
        return p

    def _op_page(self, o):
        O = o.upper()
        p = Page(self, f"OPAMP {O}", lambda c: (
            f"opamp.c / opamp.h: op amp {O} of the AVR DB, pins " + ", ".join(
                f"{k} {pad}" for k, pad in sorted(dx.dd.OPAMP_PINS[c['target']].get(O, {})
                                                  .items())) +
            ". The output is an ADC input too (ADC_CH_" + O + "_OUT)."))
        d = lambda c: c[o]                              # noqa: E731
        g, s = self._use(o)
        p.check(f"Use {O} (takes its pins)", d, None, get=g, put=s)
        on = lambda c: dx.used(c, o)                    # noqa: E731
        p.combo("Circuit", d, "mode", list(dx.OP_MODES), put=self._claim_put(o, "mode"),
                en=on)
        p.combo("Positive input", d, "pos", list(dx.OP_POS), put=self._claim_put(o, "pos"),
                en=on)
        p.combo("Gain", d, "gain", [(i, f"{g_:.3g} (R2/R1 = {r2}/{r1})") for i, (g_, (r1, r2))
                                    in enumerate(zip(dx.OP_GAINS, dx.OP_LADDER))],
                en=on, vis=lambda c: c[o]["mode"] == "pga")
        p.info(lambda c: "" if not on(c) else
               "Needs: " + ", ".join(f"{p_} ({dx.FUNCS[f][1]})" for p_, f in
                                     sorted(dx.needed_pins(c, o).items())) + "." +
               (" The DAC is switched on as the input." if c[o]["pos"] == "dac" else ""))
        return p

    TRUTH_PRESETS = (("and", "AND"), ("or", "OR"), ("xor", "XOR"), ("nand", "NAND"),
                     ("nor", "NOR"), ("xnor", "XNOR"), ("buf0", "IN0"), ("not0", "NOT IN0"),
                     ("mux", "IN2 ? IN1 : IN0"))

    @staticmethod
    def truth_of(preset, ins):
        """The TRUTH byte of a preset; masked inputs do not count."""
        act = [n for n in range(3) if ins[n] != "MASK"] or [0]
        t = 0
        for i in range(8):
            b = [(i >> n) & 1 for n in range(3)]
            v = [b[n] for n in act]
            r = {"and": all(v), "or": any(v), "xor": sum(v) % 2 == 1,
                 "nand": not all(v), "nor": not any(v), "xnor": sum(v) % 2 == 0,
                 "buf0": b[0], "not0": not b[0], "mux": b[1] if b[2] else b[0]}[preset]
            t |= int(bool(r)) << i
        return t

    def _lut_page(self, x):
        X = x.upper()
        n = int(x[3])
        p = Page(self, f"CCL {X}", lambda c: (
            f"ccl.c / ccl.h: look-up table {X}: three inputs, TRUTH gives the output for "
            "each of the 8 combinations (bit = IN2 IN1 IN0). Pins: " + ", ".join(
                f"{k} {pad}" for k, pad in sorted(dx.dd.LUT_IN[c['target']].get(X, {}).items()))
            + "."))
        d = lambda c: c[x]                              # noqa: E731
        g, s = self._use(x)
        p.check(f"Use {X}", d, None, get=g, put=s)
        on = lambda c: dx.used(c, x)                    # noqa: E731
        for k in range(3):
            def get_in(c, k=k):
                return c[x]["in"][k]

            def put_in(c, v, k=k):
                c[x]["in"][k] = v
                if c[x]["on"]:
                    dx.claim(c, x)
            p.combo(f"Input {k}", d, None, lambda c, k=k: dx.ccl_sources(c["target"], k, x),
                    get=get_in, put=put_in, en=on)

        def put_preset(c, v):
            if v:
                c[x]["truth"] = self.truth_of(v, c[x]["in"])
        p.combo("Function (sets TRUTH)", d, None, [("", "-")] + list(self.TRUTH_PRESETS),
                get=lambda c: "", put=put_preset, en=on)
        p.spin("TRUTH", d, "truth", 0, 255, en=on, hexa=True)
        p.combo("Filter", d, "filter", list(dx.CCL_FILTERS), en=on)
        p.check("Edge detector (needs a filter)", d, "edge", en=on,
                tip="A pulse of one clock at each rising edge of the output")
        def put_clock(c, v):
            c[x]["clock"] = v
            dx.set_clock(c)                     # the PLL from EXTCLK takes its pin
        p.combo("Clock", d, "clock", lambda c: dx.ccl_clocks(c), en=on, put=put_clock,
                tip="The clock of the filter, the edge detector and the sequencer (PLL: "
                    "see the System page)")
        p.combo("Interrupt", d, "irq", list(dx.EDGES), en=on)
        if n % 2 == 0:
            def get_seq(c):
                return c["ccl"]["seq"][n // 2]

            def put_seq(c, v):
                c["ccl"]["seq"][n // 2] = v
            p.combo(f"Sequencer LUT{n}/{n + 1}", d, None, list(dx.CCL_SEQS),
                    get=get_seq, put=put_seq, en=on)
        self._route_combo(p, x)

        def info(c):
            if not on(c):
                return ""
            t = int(c[x]["truth"])
            rows = ", ".join(f"{i:03b} → {(t >> i) & 1}" for i in range(8))
            return (f"TRUTH 0x{t:02X} (IN2 IN1 IN0 → out): {rows}." +
                    (f" The interrupt runs the user code {x}." if c[x]["irq"] != "none"
                     else ""))
        p.info(info)
        return p

    def _page_evsys(self):
        p = Page(self, "Event system", lambda c: (
            f"evsys.c / evsys.h: {dx.ev_channels(c)} channels. A channel takes one "
            "generator; users read a channel (a user on one channel only). An event "
            "output EVOUTx needs its pin (route). The TCA / TCE event inputs, the TCB "
            "measurements and the ADC start on an event are set on their own pages and "
            "listed here: " + (", ".join(f"{u} on channel {n}" for n, u in dx.ev_implied(c))
                               or "none") + ". evsys_trigger(ch): a software event." +
            (" A port gives events from two of its pins at most." if dx.feat(c, "evgen")
             else "")))
        for n in range(10):
            vis = lambda c, n=n: n < dx.ev_channels(c)  # noqa: E731
            p.section(f"Channel {n}", vis=vis)

            def get_gen(c, n=n):
                return c["evsys"]["ch"][n]["gen"]

            def put_gen(c, v, n=n):
                c["evsys"]["ch"][n]["gen"] = v
            p.combo("Generator", None, None,
                    lambda c, n=n: dx.ev_generators(c["target"], n) if n < dx.ev_channels(c)
                    else [("OFF", "Off")], get=get_gen, put=put_gen, vis=vis)
            for k in range(3):
                def get_u(c, n=n, k=k):
                    return c["evsys"]["ch"][n]["users"][k]

                def put_u(c, v, n=n, k=k):
                    c["evsys"]["ch"][n]["users"][k] = v
                    if v.startswith("EVSYSEVOUT"):          # its pin
                        eo = "evout" + v[-1].lower()
                        if eo in c["routes"] and not dx.pins_of(c, eo):
                            pad = dx.route_pins(c["target"], eo.upper(),
                                                c["routes"][eo]).get("OUT")
                            if pad and c["pins"][pad]["func"] == "unused":
                                dx.assign(c, pad, f"{eo}_out")
                p.combo(f"User {k + 1}", None, None, lambda c: dx.ev_users(c["target"]),
                        get=get_u, put=put_u, vis=vis)
        for eo in dx.EVOUTS:
            p.section(f"{eo.upper()} pin", vis=lambda c, eo=eo: eo in c["routes"])
            self._route_combo(p, eo)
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
        p.combo("Resolution", d, "res", lambda c: [(b, f"{b} bit") for b in dx.adc_bits(c)])
        p.combo("Accumulate samples", d, "accum",
                lambda c: [(n, "1 (off)" if n == 1 else str(n)) for n in dx.adc_accums(c)])
        p.combo("Gain (PGA)", d, "gain",
                [(g, "1 (no PGA)" if g == 1 else f"{g}x") for g in dx.ADC_GAINS],
                vis=lambda c: dx.feat(c, "adc_pga"))
        p.spin(lambda c: "Sample duration (SAMPDUR)" if dx.adc_new(c) else
               "Sample length (SAMPLEN)", d, "samplen", 0, 255, " ADC clocks")
        p.check("Temperature sensor (ADC_CH_TEMP)", d, "temp")
        p.check("ADC1 too: adc1_read(ADC1_CH_x), same settings", d, "adc1",
                vis=lambda c: bool(dx.feat(c, "adc1_ain")),
                tip="The AVR SD's second ADC, e.g. to check ADC0 at the same input. It reaches "
                    "fewer pins (AIN4..7, AIN24..27)")
        def put_start(c, v):
            c["adc"]["start"] = v
            chs = [n for n, *_ in dx.adc_channels(c)]
            if v == "event" and c["adc"]["ev_in"] not in chs and chs:
                c["adc"]["ev_in"] = chs[0]
        p.combo("Start", d, "start", list(dx.ADC_STARTS), put=put_start,
                en=lambda c: dx.ev_channels(c) > 0)
        ev = lambda c: c["adc"]["start"] == "event"     # noqa: E731
        p.combo("Event channel", d, "ev_ch", self._ev_ch_opts, vis=ev)
        p.combo("Input converted at each event", d, "ev_in",
                lambda c: [(n, f"ADC_CH_{n}") for n, *_ in dx.adc_channels(c)] or
                [("", "(no ADC input yet)")], vis=ev)
        p.info(lambda c: "" if not ev(c) else
               "Each event starts one conversion of this input; the interrupt stores it in "
               "adc_value, sets adc_new and runs the user code adc_result. adc_read() is not "
               "generated in this mode.")
        p.info(lambda c: "Not used: no pin is an ADC input." if not on(c) else
               f"ADC clock {dx.fmt_hz(self.f_cpu / dx.adc_div(c, self.f_cpu))} (clock / "
               f"{dx.adc_div(c, self.f_cpu)}). Channels: " +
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
        p = Page(self, "RTC", "rtc.c / rtc.h: the RTC counter (overflow and compare) and its "
                 "periodic interrupt timer (PIT); both run in standby, the PIT in power-down "
                 "too.")
        d = lambda c: c["rtc"]                          # noqa: E731
        g, s = self._use("rtc")
        p.check("Use the RTC", d, None, get=g, put=s)
        on = lambda c: dx.used(c, "rtc")                # noqa: E731

        def put_clock(c, v):
            c["rtc"]["clock"] = v
            dx.set_clock(c)
        p.combo("Clock", d, "clock", [("osc32k", "Internal 32.768 kHz (OSC32K)"),
                                      ("xosc32k", "32.768 kHz crystal (XOSC32K)")],
                put=put_clock, en=on)
        p.section("Periodic interrupt timer (PIT)")
        p.check("PIT on", d, "pit", en=on)
        pt = lambda c: on(c) and c["rtc"]["pit"]        # noqa: E731
        p.combo("Period", d, "period", list(dx.RTC_PERIODS), en=pt)
        p.check("Interrupt (user code rtc_pit)", d, "irq", en=pt)
        for k in (0, 1):
            def get_ev(c, k=k):
                return c["rtc"]["evgen"][k]

            def put_ev(c, v, k=k):
                c["rtc"]["evgen"][k] = v
            p.combo(f"Event output {k} (RTC PIT event {k})", None, None, list(dx.RTC_EVDIVS),
                    get=get_ev, put=put_ev, en=on, vis=lambda c: dx.feat(c, "evgen") is not None)
        p.section("Counter")
        p.check("Counter on", d, "cnt", en=on)
        ct = lambda c: on(c) and c["rtc"]["cnt"]        # noqa: E731
        p.combo("Prescaler", d, "presc", [(v, f"/ {v} ({32768 / v:g} Hz)") for v in dx.RTC_PRESC],
                en=ct)
        p.spin("Period (PER, counts - 1)", d, "per", 1, 65535, en=ct)
        p.spin("Compare (CMP)", d, "cmp", 0, 65535, en=ct)
        p.check("Overflow interrupt (user code rtc_overflow)", d, "ovf_irq", en=ct)
        p.check("Compare interrupt (user code rtc_compare)", d, "cmp_irq", en=ct)
        p.info(lambda c: "" if not ct(c) else
               f"Overflow every {(c['rtc']['per'] + 1) * c['rtc']['presc'] / 32768:.4g} s. "
               "rtc_count(), rtc_set_compare(). The events RTC OVF / RTC CMP come from the "
               "counter.")
        return p


def _page_nvm(self):
    p = Page(self, "EEPROM, serial number", "nvm.c / nvm.h: nvm_eeprom_read(), "
             "nvm_eeprom_write() (only when the byte differs), the block versions, "
             "nvm_userrow_read(), nvm_serial() (16 bytes, unique per chip), nvm_device_id().")
    g, s = self._use("nvm")
    p.check("Use the EEPROM / signature functions", lambda c: c["nvm"], None, get=g, put=s)
    p.info(lambda c: f"{dx.device_name(c)}: EEPROM "
           f"{dx.dd.DEVICES.get(dx.device_name(c).rstrip('S').lower(), (0, 0, '?'))[2]} bytes. A write erases and writes one byte (some ms) with the interrupts off "
           "for the start of it; EEPROM lasts about 100 000 writes per byte. The user row "
           "is read only here (the programmer writes it). " +
           ("The AVR EB writes through the EEPROM page buffer (cleared, one byte loaded, "
            "then erase + write)." if dx.family(c) in ("EA", "EB", "LA") else ""))
    return p


def _page_usb(self):
    p = Page(self, "USB serial", "usb.c / usb.h: the USB of the AVR DU as a serial port (CDC "
             "ACM) at DP / DM. The PC shows a COM port; usb_putc(), usb_puts(), usb_write(), "
             "usb_getc(), usb_read(), usb_available(), usb_flush().")
    d = lambda c: c["usb"]                              # noqa: E731
    g, s = self._use("usb")
    p.check("Use the USB serial", d, None, get=g, put=s)
    on = lambda c: dx.used(c, "usb")                    # noqa: E731
    p.check("printf() / scanf() through the USB serial (stdio)", d, "stdio", en=on)
    p.section("Clock and supply")
    p.check("Tune the OSCHF to the USB frames (SOF)", d, "sof_tune", en=on,
            tip="USB full speed needs a clock within 0.25 %: the OSCHF follows the host's "
                "1 ms frames, no crystal is needed")
    p.combo("VUSB", d, "vusb", list(dx.USB_VUSB), en=on)
    p.info(lambda c: "" if not on(c) else
           f"VDD is {c['system']['vdd_mv']} mV (System page). " +
           ("The USB regulator makes the 3.3 V at VUSB: a capacitor at VUSB. "
            if c["usb"]["vusb"] == "reg" else
            "VUSB is connected to the 3.3 V VDD, the regulator is off. ") +
           "DP / DM go straight to the connector.")
    p.section("Device")
    p.spin("Vendor ID (VID)", d, "vid", 0, 0xFFFF, hexa=True, en=on)
    p.spin("Product ID (PID)", d, "pid", 0, 0xFFFF, hexa=True, en=on)
    p.text("Manufacturer", d, "manufacturer", en=on, maxlen=60)
    p.text("Product", d, "product", en=on, maxlen=60)
    p.text("Serial number (empty: none)", d, "serial", en=on, maxlen=60)
    p.spin("Current from the bus", d, "power_ma", 2, 500, " mA", en=on)
    p.info(lambda c: "" if not on(c) else
           "VID 0x1209 / PID 0x0001 is a test ID of pid.codes, for development only. "
           "Windows 10 / 11, Linux and macOS take the device without a driver (CDC ACM with "
           "an interface association).")
    return p


def _page_safety(self):
    p = Page(self, "Safety (AVR SD)", "safety.c / safety.h: the error controller (ERRCTRL) "
             "with the severity of each error channel, the synchronous watchdog (SWDT), the "
             "heartbeat output. safety_init() runs first in system_init(): after a reset the "
             "error controller turns an unhandled error into a reset after 1020 clocks.")
    d = lambda c: c["safety"]                           # noqa: E731
    p.check("Set up the error controller", d, "on")
    on = lambda c: c["safety"]["on"]                    # noqa: E731
    p.combo("Noncritical errors raise", d, "inttype",
            [("int", "Interrupt ERRCTRL_INT"), ("nmi", "Non-maskable interrupt (NMI)")], en=on)
    p.spin("Time-out (ALARM -> FAULT)", d, "timeout", 0, 255, " x 4 clocks", en=on)
    p.info(lambda c: "" if not on(c) else
           f"{int(c['safety']['timeout']) * 4} clocks = "
           f"{int(c['safety']['timeout']) * 4 / self.f_cpu * 1e6:.4g} us to clear a noncritical "
           "error (its source, then ERRCTRL.ESF) in the interrupt; else FAULT: a reset with all "
           "I/O pins floating. The interrupt clears SWDT and RAM ECC errors; the others in the "
           "user code errctrl.")
    p.section("Error channels")
    for k, (nm, txt, crit) in enumerate(dx.ERR_CHANNELS):
        p.combo(f"{k} {nm}" + (" *" if crit else ""), lambda c: c["safety"]["levels"],
                k, list(dx.ERR_LEVELS), en=on, tip=txt)
        p.check(f"{nm}: float the I/O pins", lambda c: c["safety"]["float"], k, en=on,
                tip=f"{txt}: all I/O pins float (tri-state) at this error")
    p.info(lambda c: "* critical recommended. 0 VREGFAIL: regulator voltage, 1 BUSERR: bus "
           "error, 2 RAM2 / 3 FLASH2: ECC multi-bit, 4 OPC: illegal opcode, 5 SPLIM: stack "
           "limit, 6 RAM1 / 7 FLASH1: ECC single-bit (corrected), 8 VREGWARN, 9-12 clock "
           "failure / frequency, 13 SWDT, 14 EEPROM ECC, 15-16 event inputs. "
           "Critical: the chip resets (FAULT), the cause "
           "stays in safety_reset_cause(). A heartbeat pin is set on the Pin page "
           "('Heartbeat output').")
    p.section("Synchronous watchdog (SWDT)")
    p.check("Use the SWDT (only a reset stops it)", d, "swdt")
    sw = lambda c: c["safety"]["swdt"]                  # noqa: E731
    p.combo("Counts", d, "swdt_mode", list(dx.SWDT_MODES), en=sw)
    p.spin("Reset value", d, "swdt_reset", 1, dx.SWDT_MAX, en=sw, group=True)
    p.spin("Window (CLEAR when the counter is below)", d, "swdt_window", 0, dx.SWDT_WINDOW_MAX,
           en=sw, group=True)
    p.check("Lock the SWDT settings (LOCK)", d, "swdt_lock", en=sw)
    def swinfo(c):
        sf = c["safety"]
        if not sf["swdt"]:
            return ""
        if sf["swdt_mode"] == "instruction":
            return ("Counts executed instructions (not in sleep). swdt_preclear(), then "
                    "swdt_clear() when the counter is below the window.")
        return (f"At {dx.fmt_hz(self.f_cpu)}: {sf['swdt_reset'] / self.f_cpu * 1e3:.4g} ms, the "
                f"last {min(sf['swdt_window'], sf['swdt_reset']) / self.f_cpu * 1e3:.4g} ms are "
                "the window. swdt_preclear() first, then swdt_clear() in the window; a wrong "
                "order, an early CLEAR or 0 is an SWDT error (channel 13).")
    p.info(swinfo)
    return p


DxCodeGenWindow._page_safety = _page_safety
DxCodeGenWindow._page_usb = _page_usb
DxCodeGenWindow._page_nvm = _page_nvm


def _bind(key):
    if key in dx.USARTS:
        return lambda self: self._usart_page(key)
    if key in dx.SPIS:
        return lambda self: self._spi_page(key)
    if key in dx.TWIS:
        return lambda self: self._twi_page(key)
    if key in dx.TCDS:
        return lambda self: self._tcd_page(key)
    if key in dx.ACS:
        return lambda self: self._ac_page(key)
    if key in dx.ZCDS:
        return lambda self: self._zcd_page(key)
    if key in dx.OPS:
        return lambda self: self._op_page(key)
    if key in dx.LUTS:
        return lambda self: self._lut_page(key)
    return lambda self: self._timer_page(key)


for _k in dx.USARTS + dx.SPIS + dx.TWIS + dx.TIMERS + dx.TCDS + dx.ACS + dx.ZCDS + dx.OPS + \
        dx.LUTS:
    setattr(DxCodeGenWindow, f"_page_{_k}", _bind(_k))
