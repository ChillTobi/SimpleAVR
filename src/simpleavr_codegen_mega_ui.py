"""The code generator's window for the classic ATmegas (ATmega8 / 16 / 32 / 64 / 128 /
48 / 168 / 324 / 644 / 1284 / 2560 with their A / P / PA variants): the chip of the
project's device in the package chosen in the window (DIP-28 / TQFP-32, DIP-40 / TQFP-44,
TQFP-64, TQFP-100), a click on a pin gives it its function; pages with the system, the
fuses of the device pack, the USARTs (asynchronous or SPI master), SPI, TWI, the timers,
ADC and analog comparator, the external memory interface, a preview of the code and
Generate. The drawing, the pages and Generate are those of the
AVR window (simpleavr_codegen_ui), driven by simpleavr_codegen_mega."""

import os

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import (QWidget, QVBoxLayout, QGridLayout, QLabel, QComboBox, QLineEdit,
                             QCheckBox, QMenu, QMessageBox)

import simpleavr_codegen_mega as mg
import simpleavr_ui as ui
from simpleavr_codegen_ui import CodeGenWindow, Page, field_w, swatch

PAGES = ((("pin", "Pin", None), ("system", "System", "#a0a0a0"), ("fuses", "Fuses", "clock")) +
         tuple((f"usart{n}", f"USART{n}", "uart") for n in range(4)) +
         (("spi", "SPI", "spi"), ("twi", "TWI (I2C)", "i2c")) +
         tuple((f"timer{n}", f"Timer{n}", "timer") for n in range(6)) +
         (("adc", "ADC", "analog"), ("ac", "Comparator", "analog"),
          ("xmem", "External memory", "xmem"), ("timebase", "Time base", "#90a4ae"), ("ssd1306", "OLED", "#80cbc4"), ("nrf24", "nRF24L01", "#ce93d8"), ("hd44780", "LCD", "#ffcc80"), ("ds18b20", "DS18B20", "#ef9a9a"), ("rtc_clock", "RTC", "#a5d6a7"), ("w25q", "SPI flash", "#b0bec5"), ("example", "Examples", "#fff59d"),
          ("code", "Code preview", None)))

# texts of the one-bit fuses (programmed = checked)
FUSE_CHECKS = (
    ("CKDIV8", "Divide the clock by 8 (CKDIV8)", None),
    ("CKOPT", "Full swing oscillator (CKOPT)", "Needed for crystals above 8 MHz"),
    ("BODEN", "Brown-out detection on (BODEN)", None),
    ("EESAVE", "Keep the EEPROM at a chip erase (EESAVE)", None),
    ("WDTON", "Watchdog always on (WDTON)", None),
    ("BOOTRST", "Start at the boot section (BOOTRST)", None),
    ("SELFPRGEN", "Self-programming (SELFPRGEN)", "SPM from the application section"),
    ("DWEN", "debugWIRE on (DWEN)", "debugWIRE takes the reset pin; ISP works again only "
     "after debugWIRE is switched off"),
    ("OCDEN", "On-chip debugging over JTAG (OCDEN)", None),
    ("M103C", "ATmega103 compatibility (M103C)", "The chip then runs as an ATmega103: code "
     "for this chip does not run in that mode"),
)


def func_color(fid):
    return mg.KIND_COLORS[mg.FUNCS[fid][2]]


class _FreqProxy:
    """cfg[t]['freq'] for an editable combo: reading gives the timer's frequency, writing
    fits prescaler and TOP to it."""

    def __init__(self, win, n):
        self.win, self.n = win, n

    def __getitem__(self, _key):
        return int(round(mg.timer_freq(self.win.cfg, self.n, self.win.f_cpu)))

    def __setitem__(self, _key, hz):
        real = mg.fit_timer(self.win.cfg, self.n, self.win.f_cpu, hz)
        self.win.status.setText(
            f"Timer{self.n}: {mg.fmt_hz(hz)} cannot be reached" if real is None else
            f"Timer{self.n}: clock / {self.win.cfg[f'timer{self.n}']['presc']}, TOP "
            f"{mg.timer_top(self.win.cfg, self.n)}: {real:.6g} Hz")


class MegaCodeGenWindow(CodeGenWindow):
    cg = mg
    PAGES = PAGES

    @staticmethod
    def page_shown(cfg, key):
        if key.startswith(("usart", "timer")) or key == "xmem":
            return mg.has(cfg, key)
        return True

    def __init__(self, main, settings):
        super().__init__(main, settings)
        self.target.setFixedWidth(field_w())    # 'ATmega1284P, TQFP-44 / QFN-44'

    @property
    def f_cpu(self):
        return mg.clock_hz(self.cfg)

    def lang(self):
        return "c"                              # C only (an assembler project gets C files)

    def ext(self):
        return ".c"

    def changed(self):
        self.cfg["system"]["f_cpu"] = mg.clock_hz(self.cfg)
        self.refresh()

    # ── project ──
    def load_project(self):
        prj = self.main.project if self.main is not None else None
        if prj is None:
            return
        self.save_config()
        self.path = mg.config_path(prj.path)
        dev = prj.device.lower()
        target = mg.target_of(dev)
        fresh = not os.path.exists(self.path)
        cfg = mg.default_config(target) if fresh else mg.load_config(self.path, target)
        if mg.device_of(cfg["target"]) != dev:
            cfg = mg.default_config(target)       # the project's chip was changed
            fresh = True
        cfg["project_device"] = prj.device
        if fresh:
            f = prj.f_cpu(self.main.cfg())        # new: fuses for the project's clock
            if f and f != mg.clock_hz(cfg):
                mg.fit_clock(cfg, f)
        cfg["system"]["f_cpu"] = mg.clock_hz(cfg)
        self.cfg = cfg
        self.sel = None
        self._fill_targets()
        self.refresh()

    def project_changed(self):
        prj = self.main.project
        if prj is None:
            return
        if self.path != mg.config_path(prj.path) or \
                mg.device_of(self.cfg["target"]) != prj.device.lower():
            self.load_project()
        else:
            self._fill_targets()
            self.refresh()
            self._update_preview()

    def _fill_targets(self):
        dev = mg.device_of(self.cfg["target"])
        self.target.blockSignals(True)
        self.target.clear()
        for v, t in mg.targets_for(dev):
            self.target.addItem(t, v)
        self.target.blockSignals(False)
        for i, (key, _, _) in enumerate(self.PAGES):
            self.nav.item(i).setHidden(not self.page_shown(self.cfg, key))
            if key.startswith("usart") and mg.has(self.cfg, key):
                self.nav.item(i).setText(mg.usart_text(self.cfg, key))
        if self.nav.currentItem() is not None and self.nav.currentItem().isHidden():
            self.nav.setCurrentRow(1)
        self.legend.set_entries(mg.LEGEND, mg.KIND_COLORS)
        self.dev_info.setText(mg.device_text(self.cfg))

    def _target_changed(self, _i):
        t = self.target.currentData()
        if t and t != self.cfg["target"]:
            pd = self.cfg.get("project_device", "")
            self.cfg = mg.retarget(self.cfg, t)
            self.cfg["project_device"] = pd
            if self.sel not in mg.target_pins(t):
                self.sel = None
            self._fill_targets()
            self.refresh()

    # ── pins ──
    def _entries(self, tg, pin):
        out = []
        for fid in mg.pin_functions(tg, pin):
            if fid == "gpio_in":
                out += [("gpio_in", False, None, "GPIO input"),
                        ("gpio_in", True, None, "GPIO input, pull-up")]
            elif fid == "gpio_out":
                out += [("gpio_out", None, 0, "GPIO output"),
                        ("gpio_out", None, 1, "GPIO output, starts high")]
            else:
                out.append((fid, None, None, mg.func_text(self.cfg, fid)))
        return out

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
        n = mg.pin_number(tg, pin)
        head = m.addAction(f"{pin}" + (f"  (pin {n})" if n else ""))
        head.setEnabled(False)
        m.addSeparator()
        if cur in mg.CLOCK_FUNCS:
            a = m.addAction(QIcon(swatch(func_color(cur))), mg.FUNCS[cur][0])
            a.setCheckable(True)
            a.setChecked(True)
            a.triggered.connect(lambda _c=False: self._show_page("fuses"))
            m.exec_(pos)
            return
        last_kind = None
        for fid, pull, level, text in self._entries(tg, pin):
            kind = "gpio" if fid.startswith("gpio") else "unused" if fid == "unused" else \
                mg.FUNCS[fid][3]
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

    def _set_pin(self, pin, fid, pull=None, level=None):
        if pin == mg.reset_pin(self.cfg) and fid != "reset" and \
                self.cfg["pins"][pin]["func"] == "reset":
            if QMessageBox.question(
                    self, "Reset pin",
                    f"{pin} as a GPIO needs the fuse RSTDISBL. Once it is written, ISP "
                    "programming stops working; only a high-voltage programmer can undo it."
                    "\n\nUse the pin as a GPIO?", QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No) != QMessageBox.Yes:
                return
        super()._set_pin(pin, fid, pull, level)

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
        self.pin_name.setToolTip("A C name: gpio.h gets NAME_high(), NAME_low(), "
                                 "NAME_toggle(), NAME_read(); board.h NAME_PORT / NAME_DDR / "
                                 "NAME_PINREG / NAME_BIT; ADC inputs ADC_CH_NAME")
        self.pin_name.editingFinished.connect(self._pin_name_changed)
        self.pin_level = QComboBox()
        self.pin_level.addItem("Low", 0)
        self.pin_level.addItem("High", 1)
        self.pin_level.activated.connect(
            lambda _i: self._pin_opt("level", self.pin_level.currentData()))
        self.pin_sense = QComboBox()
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
        self.pin_pcint = QCheckBox("Pin change interrupt (PCINT)")
        self.pin_pcint.toggled.connect(lambda v: self._pin_opt("pcint", bool(v)))
        g.addWidget(self.pin_pull, 4, 0, 1, 2)
        g.addWidget(self.pin_pcint, 5, 0, 1, 2)
        lay.addLayout(g)
        self.pin_note = QLabel()
        self.pin_note.setWordWrap(True)
        self.pin_note.setStyleSheet("color: #8fd3ff; padding-top: 6px;")
        lay.addWidget(self.pin_note)
        lay.addStretch(1)
        return w

    def _pin_page_refresh(self):
        pin = self.sel
        on = pin is not None and pin in mg.target_pins(self.cfg["target"])
        for lb, wid in self.pin_rows:
            lb.setVisible(on)
            wid.setVisible(on)
        self.pin_pull.setVisible(on)
        self.pin_pcint.setVisible(on)
        if not on:
            self.pin_title.setText("Pin")
            self.pin_alt.setText("Click a pin in the drawing: a menu gives its function, this "
                                 "page its name and options.")
            self.pin_note.setText("")
            return
        tg = self.cfg["target"]
        pc = self.cfg["pins"][pin]
        f = pc["func"]
        num = mg.pin_number(tg, pin)
        self.pin_title.setText(f"{pin}" + (f" - pin {num}" if num else ""))
        self.pin_alt.setText(mg.pin_alt(tg, pin))
        self.pin_func.blockSignals(True)
        self.pin_func.clear()
        fids = mg.pin_functions(tg, pin)
        if f in mg.CLOCK_FUNCS:
            fids = [f]
        for fid in fids:
            self.pin_func.addItem(QIcon(swatch(func_color(fid))),
                                  mg.func_text(self.cfg, fid), fid)
        self.pin_func.setCurrentIndex(max(0, self.pin_func.findData(f)))
        self.pin_func.setEnabled(f not in mg.CLOCK_FUNCS)
        self.pin_func.blockSignals(False)
        if not self.pin_name.hasFocus():
            self.pin_name.setText(pc["label"])
        self.pin_name.setEnabled(f not in ("unused", "reset") + mg.CLOCK_FUNCS)
        self.pin_level.setCurrentIndex(int(pc["level"]))
        is_int = f.startswith("int")
        self.pin_sense.blockSignals(True)
        self.pin_sense.clear()
        for v, t in (mg.int_senses(self.cfg, int(f[3:])) if is_int else mg.SENSES):
            self.pin_sense.addItem(t, v)
        self.pin_sense.setCurrentIndex(max(0, self.pin_sense.findData(pc["sense"])))
        self.pin_sense.blockSignals(False)
        for (lb, wid), en in zip(self.pin_rows[2:], (f == "gpio_out", is_int)):
            lb.setEnabled(en)
            wid.setEnabled(en)
        has_pc = pin in mg.PCINT.get(mg.family(self.cfg), {})
        for wid, val, en in ((self.pin_pull, pc["pull"],
                              f in ("gpio_in",) or is_int or f.startswith("rxd")),
                             (self.pin_pcint, pc["pcint"], f == "gpio_in" and has_pc)):
            wid.blockSignals(True)
            wid.setChecked(bool(val))
            wid.setEnabled(en)
            wid.blockSignals(False)
        self.pin_pcint.setVisible(has_pc)
        notes = []
        pn = mg.pin_notes(tg)
        if pin in pn:
            notes.append(pn[pin][0].upper() + pn[pin][1:] + ".")
        nm = mg.pin_name(self.cfg, pin)
        if f in ("gpio_in", "gpio_out"):
            notes.append(f"gpio.h: {nm}_read()" + (f", {nm}_high(), {nm}_low(), "
                                                    f"{nm}_toggle()" if f == "gpio_out" else ""))
            if f == "gpio_in" and pc["pcint"]:
                g_ = mg.PCINT[mg.family(self.cfg)][pin] // 8
                notes.append(f"gpio.c: PCINT{g_}_vect runs the user code pin_{nm.lower()} "
                             "when the level changes.")
        elif is_int:
            notes.append(f"gpio.c: INT{f[3:]}_vect runs the user code int{f[3:]}_"
                         f"{nm.lower()}.")
        elif f.startswith("adc"):
            notes.append(f"adc.h: adc_read(ADC_CH_{nm.upper() if pc['label'].strip() else f.upper()})"
                         f" (channel {f[3:]}).")
        elif f in mg.CLOCK_FUNCS:
            notes.append("A clock pin: the Fuses page (clock source) sets it.")
        elif f in mg.JTAG_FUNCS:
            notes.append("JTAG takes TCK, TMS, TDO and TDI together (fuse JTAGEN).")
        elif mg.FUNCS[f][3] in [k for k, _, _ in self.PAGES]:
            per = mg.FUNCS[f][3]
            notes.append(f"The {self.nav.item([k for k, _, _ in self.PAGES].index(per)).text()}"
                         " page has its settings.")
        self.pin_note.setText("\n".join(notes))

    # ── pages ──
    def _page_system(self):
        p = Page(self, "System", "system.c / system.h: system_init() reads the reset flags, "
                 "sets the watchdog and the clock prescaler, turns JTAG off when its pins "
                 "are used, then starts every part.")
        d = lambda c: c["system"]                       # noqa: E731
        p.section("Clock")
        p.info(lambda c: f"Clock source (Fuses page): {mg._clock_text(mg.clock_source(c))}.")
        ext = lambda c: mg.clock_kind(c)[0] in ("xtal", "ext", "extrc")   # noqa: E731
        p.edit_combo("Crystal / clock frequency", d, "xtal_hz",
                     (1_000_000, 4_000_000, 7_372_800, 8_000_000, 11_059_200, 12_000_000,
                      14_745_600, 16_000_000, 18_432_000, 20_000_000), "", vis=ext)
        p.combo("Clock prescaler (CLKPR)", d, "clkpr",
                lambda c: [("fuse", "As the fuses (CKDIV8: / 8)" if mg.programmed(c, "CKDIV8")
                            else "As the fuses (/ 1)")] +
                [(v, "/ 1" if v == 1 else f"/ {v}") for v in mg.CLKPR_DIVS],
                vis=mg.has_clkpr)

        def hint(c):
            out = [f"System clock {mg.fmt_hz(self.f_cpu)} ({mg.fmt_hz(mg.oscillator_hz(c))} / "
                   f"{mg.clock_div(c)})."]
            pf = self.project_f_cpu()
            if pf is not None and pf != self.f_cpu:
                out.append(f"The project's F_CPU is {mg.fmt_hz(pf)}; Generate sets it to "
                           f"{mg.fmt_hz(self.f_cpu)}.")
            return "<br>".join(out)
        p.info(hint)
        p.spin("Supply voltage (VCC)", d, "vcc_mv", 1800, 5500, " mV")
        p.section("Watchdog")
        p.combo("Watchdog", d, "wdt", [("off", "Off"), ("on", "Reset")])
        p.combo("Time-out", d, "wdt_period", mg.wdt_periods,
                en=lambda c: c["system"]["wdt"] != "off")
        p.section("Sleep and power")
        p.combo("Sleep mode (system_sleep())", d, "sleep", mg.sleep_modes)
        p.check("Brown-out detection off in sleep", d, "sleep_bod",
                vis=lambda c: mg.has_bit(c, "BODS"),
                tip="Saves about 20 uA in power-down; the brown-out detection is on again "
                "when the CPU wakes up")
        p.check("Unused parts off (power reduction)", d, "prr",
                vis=lambda c: bool(mg.prr_regs(c)),
                tip="system_init() sets the PRR bits of the parts the code does not use; "
                "clear a bit before using that part in your own code")
        p.info(lambda c: "Power reduction: " + (", ".join(
            mg._Gen(c).prr_bits(mg.modules(c))) or "every part is used") + "."
            if c["system"]["prr"] and mg.prr_regs(c) else "")
        p.section("Pins and files")
        p.combo("Unused pins", d, "unused", list(mg.UNUSED_MODES))
        p.check("Enable interrupts at the end (sei())", d, "sei")
        p.check("Write main.c (calls system_init(); its user code stays)", d, "main",
                tip="A main.c that was not generated is kept as .bak")
        p.info(lambda c: "Files: board.h, " + ", ".join(
            f"{m}.c/.h" for m in ["system"] + mg.modules(c)) + (
            ", main.c" if c["system"]["main"] else ""))
        return p

    def _page_fuses(self):
        p = Page(self, "Fuses", "The fuse bytes of the device pack. They are written with "
                 "the programmer chosen in 'Program with' (ISP; a bootloader cannot change "
                 "fuses). board.h gets them as BOARD_FUSE_LOW / HIGH / EXTENDED.")
        p.section("Clock")

        def put_src(c, v):
            ch = mg.set_clock_source(c, v)
            if ch:
                self.status.setText("Clock pins: " + ", ".join(sorted(ch)))
        p.combo("Clock source", None, None, mg.clock_options,
                get=mg.clock_source, put=put_src)
        p.combo("Start-up time", None, None, lambda c: mg.sut_options(c),
                get=lambda c: mg.fuse_get(c, "SUT_CKSEL"),
                put=lambda c, v: mg.fuse_set(c, "SUT_CKSEL", v))
        for name, text, tip in FUSE_CHECKS[:2]:
            self._fuse_check(p, name, text, tip)

        def put_ckout(c, on):
            pin = mg.func_pin(c, "clko")
            if pin:
                ch = mg.assign(c, pin, "clko" if on else "unused")
                if ch:
                    self.status.setText(f"{pin}: " + ("CLKO" if on else "unused"))
            else:
                mg.set_programmed(c, "CKOUT", on)
        p.check(lambda c: f"Clock output on {mg.func_pin(c, 'clko')} (CKOUT)", None, None,
                get=lambda c: mg.programmed(c, "CKOUT"), put=put_ckout,
                vis=lambda c: mg.has_fuse(c, "CKOUT"))
        p.section("Brown-out, boot, reset")
        p.combo("Brown-out level", None, None, mg.bod_options,
                get=lambda c: mg.fuse_get(c, "BODLEVEL"),
                put=lambda c, v: mg.fuse_set(c, "BODLEVEL", v))
        p.combo("Boot section", None, None, mg.boot_options,
                get=lambda c: mg.fuse_get(c, "BOOTSZ") if mg.has_fuse(c, "BOOTSZ") else 0,
                put=lambda c, v: mg.fuse_set(c, "BOOTSZ", v),
                vis=lambda c: mg.has_fuse(c, "BOOTSZ"))
        for name, text, tip in FUSE_CHECKS[2:]:
            self._fuse_check(p, name, text, tip)

        def put_jtag(c, on):
            ch = mg._jtag_take(c, False) if not on else set()
            mg.set_programmed(c, "JTAGEN", on)
            if ch:
                self.status.setText("JTAG pins freed: " + ", ".join(sorted(ch)))
        p.check("JTAG on (JTAGEN)", None, None, get=lambda c: mg.programmed(c, "JTAGEN"),
                put=put_jtag, vis=lambda c: mg.has_fuse(c, "JTAGEN"),
                tip="system_init() turns JTAG off (JTD) when its pins have other functions")

        def put_rst(c, on):
            self._set_pin(mg.reset_pin(c), "gpio_in" if on else "reset")
        p.check(lambda c: f"Reset pin off, {mg.reset_pin(c)} is a GPIO (RSTDISBL)", None,
                None, get=lambda c: mg.programmed(c, "RSTDISBL"), put=put_rst,
                vis=lambda c: mg.has_fuse(c, "RSTDISBL"))
        p.check("ISP programming on (SPIEN)", None, None, tip="ISP cannot change it",
                get=lambda c: mg.programmed(c, "SPIEN"), put=lambda c, v: None,
                en=lambda c: False)

        def info(c):
            lo, hi, ex = mg.fuse_bytes(c)
            return (f"<span style='font-size:11pt'><b>LOW 0x{lo:02X} &nbsp; HIGH 0x{hi:02X}" +
                    (f" &nbsp; EXTENDED 0x{ex:02X}" if "EXTENDED" in c["fuses"] else "") +
                    f"</b></span><br>System clock {mg.fmt_hz(mg.clock_hz(c))}")
        p.info(info)
        p.buttons(ui.fixed_button("Read from chip", self._read_fuses, None,
                                  "Read the fuses with the programmer and show them here"),
                  ui.fixed_button("Write to chip", self._write_fuses, None,
                                  "Write these fuse bytes with the programmer"))
        return p

    def _fuse_check(self, p, name, text, tip=None):
        p.check(text, None, None, get=lambda c: mg.programmed(c, name), tip=tip,
                put=lambda c, v: mg.set_programmed(c, name, v),
                vis=lambda c: mg.has_fuse(c, name))

    def _write_fuses(self):
        order = self._fuse_order()
        if order is None:
            return
        byname = dict(self.cfg["fuses"])
        vals = [0xFF] * (max(o for _, o in order) + 1)
        for name, off in order:
            vals[off] = byname.get(name, 0xFF)
        warn = []
        c = self.cfg
        if mg.programmed(c, "RSTDISBL"):
            warn.append("RSTDISBL: the reset pin goes off and ISP programming stops working "
                        "(only high-voltage programming can undo it).")
        if mg.programmed(c, "DWEN"):
            warn.append("DWEN: debugWIRE takes the reset pin; ISP works again only after "
                        "debugWIRE is switched off.")
        if mg.clock_kind(c)[0] in ("xtal", "ext", "extrc", "lfxtal"):
            warn.append("The clock source needs a crystal / clock at XTAL1; without one the "
                        "chip stops answering.")
        if mg.programmed(c, "M103C"):
            warn.append("M103C: the chip runs as an ATmega103.")
        text = "Write the fuses " + ", ".join(f"{n} 0x{v:02X}" for n, v in byname.items()) + \
            " with the programmer of 'Program with'?"
        if warn:
            text += "\n\n" + "\n\n".join(warn)
        if QMessageBox.question(self, "Write fuses", text, QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) != QMessageBox.Yes:
            return
        self.main.write_fuses(vals)
        self.status.setText("Writing the fuses: see the Program output.")

    def _read_fuses(self):
        order = self._fuse_order()
        if order is None:
            return

        def got(vals):
            if not vals:
                self.status.setText("The fuses could not be read: see the Program output.")
                return
            c = self.cfg
            for n, o in order:
                if n in c["fuses"] and o < len(vals):
                    c["fuses"][n] = vals[o] & 0xFF
            if mg.has_clkpr(c):
                c["system"]["clkpr"] = "fuse"
            mg.set_clock(c)
            rp = mg.reset_pin(c)
            if rp:
                want = "gpio_in" if mg.programmed(c, "RSTDISBL") else "reset"
                if (c["pins"][rp]["func"] == "reset") != (want == "reset"):
                    c["pins"][rp]["func"] = want
            ck = mg.func_pin(c, "clko")
            if ck and mg.has_fuse(c, "CKOUT"):
                if mg.programmed(c, "CKOUT"):
                    c["pins"][ck]["func"] = "clko"
                elif c["pins"][ck]["func"] == "clko":
                    c["pins"][ck]["func"] = "unused"
            self.status.setText("Fuses read: " + "  ".join(
                f"{n} 0x{c['fuses'][n]:02X}" for n, _ in order if n in c["fuses"]))
            self.changed()
        self.main.read_fuses(got)

    def _usart_page(self, u):
        n = u[-1]
        p = Page(self, lambda c: mg.usart_text(c, u), lambda c: (
            f"{u}.c / {u}.h: {mg.usart_text(c, u)} as SPI master: SCK (XCK) at "
            f"{mg.func_pin(c, 'xck' + n)}, MOSI (TXD) at {mg.func_pin(c, 'txd' + n)}, MISO "
            f"(RXD) at {mg.func_pin(c, 'rxd' + n)}." if c[u]["mode"] == "mspim" and
            mg.has_mspim(c, u) else
            f"{u}.c / {u}.h: {mg.usart_text(c, u)}, asynchronous: RXD at "
            f"{mg.func_pin(c, 'rxd' + n)}, TXD at {mg.func_pin(c, 'txd' + n)}."))
        d = lambda c: c[u]                              # noqa: E731
        g, s = self._use(u)
        spi = lambda c: c[u]["mode"] == "mspim" and mg.has_mspim(c, u)   # noqa: E731
        asy = lambda c: not spi(c)                      # noqa: E731
        p.check(lambda c: "Use it (takes XCK, TXD and RXD)" if spi(c) else
                "Use it (takes RXD and TXD)", d, None, get=g, put=s)
        on = lambda c: mg.used(c, u)                    # noqa: E731
        rx = lambda c: on(c) and f"rxd{n}" in mg.funcs_of(c, u)    # noqa: E731
        tx = lambda c: on(c) and f"txd{n}" in mg.funcs_of(c, u)    # noqa: E731

        def put_mode(c, v):
            c[u]["mode"] = v
            if not mg.used(c, u):
                return
            if v == "mspim":
                ch, busy = mg.claim(c, f"xck{n}")
                if busy:
                    self.status.setText("Busy: " + ", ".join(busy))
            else:
                mg.release(c, f"xck{n}")
        p.combo("Mode", d, "mode", list(mg.USART_MODES), put=put_mode,
                vis=lambda c: mg.has_mspim(c, u))
        p.edit_combo("Baud rate", d, "baud", mg.BAUDS, "", en=on, vis=asy)
        p.combo("Data bits", d, "bits", [(b, str(b)) for b in (5, 6, 7, 8)], en=on, vis=asy)
        p.combo("Parity", d, "parity", [("none", "None"), ("even", "Even"), ("odd", "Odd")],
                en=on, vis=asy)
        p.combo("Stop bits", d, "stop", [(1, "1"), (2, "2")], en=on, vis=asy)
        p.check(lambda c: "Receive with interrupt into a buffer" if mg.usart_rx_irq(c, u)
                else "Receive with interrupt (the start-up code has no vector: polling)",
                d, "rx_irq", en=lambda c: rx(c) and mg.usart_rx_irq(c, u), vis=asy)
        p.combo("Receive buffer", d, "rx_buf",
                [(k, f"{k} bytes") for k in (16, 32, 64, 128, 256)],
                en=lambda c: rx(c) and c[u]["rx_irq"] and mg.usart_rx_irq(c, u), vis=asy)
        p.check("Pull-up at RXD", d, "rx_pull", en=rx, vis=asy)
        p.check("printf() / scanf() through it (stdio)", d, "stdio", en=tx, vis=asy)
        p.combo("SPI mode", d, "spi_mode", [(0, "0 (CPOL 0, CPHA 0)"), (1, "1 (CPOL 0, CPHA 1)"),
                                            (2, "2 (CPOL 1, CPHA 0)"), (3, "3 (CPOL 1, CPHA 1)")],
                en=on, vis=spi)
        p.combo("Bit order", d, "order", [("msb", "MSB first"), ("lsb", "LSB first")], en=on,
                vis=spi)
        p.edit_combo("SCK", d, "sck_hz", mg.MSPIM_SCK, "", en=on, vis=spi)

        def info(c):
            if not on(c):
                return ""
            if spi(c):
                r = mg.mspim_ubrr(self.f_cpu, int(c[u]["sck_hz"]))
                if r is None:
                    return "This SCK cannot be reached with this clock."
                return (f"UBRR = {r[0]}: SCK {mg.fmt_hz(r[1])} (at most clock / 2). XCK "
                        f"{mg.func_pin(c, 'xck' + n)} is SCK, TXD MOSI, RXD MISO; chip "
                        f"selects are GPIO outputs. {u}_transfer(), {u}_transfer_buf().")
            r = mg.usart_baud(self.f_cpu, int(c[u]["baud"]))
            if r is None:
                return "This baud rate cannot be reached with this clock."
            return (f"UBRR = {r[0]}" + (" (double speed)" if r[1] else "") +
                    f": {r[2]:.0f} baud, error {r[3]:+.2f} %. {u}_putc(), {u}_puts(), "
                    f"{u}_getc(), {u}_available().")
        p.info(info)
        return p

    def _page_spi(self):
        p = Page(self, "SPI", lambda c: (
            f"spi.c / spi.h: SPI master; SCK {mg.func_pin(c, 'sck')}, MOSI "
            f"{mg.func_pin(c, 'mosi')}, MISO {mg.func_pin(c, 'miso')}, SS "
            f"{mg.func_pin(c, 'ss')} (an output: spi_select() / spi_deselect(); more chip "
            "selects: GPIO outputs)." + (f" {mg.ISP_NOTE[mg.family(c)]}."
                                         if mg.family(c) in mg.ISP_NOTE else "")))
        d = lambda c: c["spi"]                          # noqa: E731
        g, s = self._use("spi")
        p.check("Use the SPI (takes SCK, MOSI, MISO and SS)", d, None, get=g, put=s)
        on = lambda c: mg.used(c, "spi")                # noqa: E731
        p.combo("Mode", d, "mode", [(0, "0 (CPOL 0, CPHA 0)"), (1, "1 (CPOL 0, CPHA 1)"),
                                    (2, "2 (CPOL 1, CPHA 0)"), (3, "3 (CPOL 1, CPHA 1)")], en=on)
        p.combo("Bit order", d, "order", [("msb", "MSB first"), ("lsb", "LSB first")], en=on)
        p.combo("SCK", d, "div", lambda c: [(v, f"clock / {v} ({mg.fmt_hz(self.f_cpu / v)})")
                                            for v in mg.SPI_DIVS], en=on)
        p.info(lambda c: "" if not on(c) else "spi_transfer(), spi_transfer_buf().")
        return p

    def _page_twi(self):
        p = Page(self, "TWI (I2C)", lambda c: (
            f"twi.c / twi.h: I2C master; SDA {mg.func_pin(c, 'sda')}, SCL "
            f"{mg.func_pin(c, 'scl')}."))
        d = lambda c: c["twi"]                          # noqa: E731
        g, s = self._use("twi")
        p.check("Use the TWI (takes SDA and SCL)", d, None, get=g, put=s)
        on = lambda c: mg.used(c, "twi")                # noqa: E731
        p.edit_combo("SCL frequency", d, "freq", (10_000, 50_000, 100_000, 400_000), "",
                     en=on)
        p.check("Internal pull-ups at SDA / SCL (weak: external resistors are better)", d,
                "pullup", en=on)
        p.check("Time-out when the bus hangs", d, "timeout", en=on)

        def info(c):
            if not on(c):
                return ""
            r = mg.twi_bitrate(self.f_cpu, int(c["twi"]["freq"]))
            if r is None:
                return "This frequency cannot be reached with this clock."
            return (f"TWBR = {r[0]}, prescaler {r[1]}: SCL {mg.fmt_hz(r[2])}. twi_write(), "
                    "twi_read(), twi_write_read().")
        p.info(info)
        return p

    def _claim_put(self, fid, key, d, on_value=None):
        """put of a setting that needs a pin: takes the pin when it is free."""
        def put(c, v):
            d(c)[key] = v
            want = v if on_value is None else (v == on_value if not callable(on_value)
                                               else on_value(v))
            if want:
                ch, busy = mg.claim(c, fid)
                self.status.setText(
                    (f"{mg.FUNCS[fid][1]}: " + ", ".join(sorted(ch)) if ch else "") +
                    ("; busy: " + ", ".join(busy) if busy else ""))
        return put

    def _timer_page(self, n):
        t = f"timer{n}"
        p = Page(self, f"Timer{n}", lambda c: (
            f"timer.c / timer.h: Timer{n}, {mg.timer_bits(c, n)} bit" + (
                ", compare outputs " + ", ".join(
                    f"OC{n}{R} ({mg.func_pin(c, fid)})" for _, R, fid in mg.timer_chans(c, n))
                if mg.timer_chans(c, n) else ", no compare output") + (
                f", input capture ICP{n} ({mg.func_pin(c, f'icp{n}')})"
                if mg.func_pin(c, f"icp{n}") else "") + ". Give a pin the output function "
            "to drive it."))
        d = lambda c: c[t]                              # noqa: E731
        on = lambda c: mg.used(c, t)                    # noqa: E731
        p.combo("Mode", d, "mode", lambda c: mg.timer_modes(c, n))

        def put_clock(c, v):
            c[t]["presc"] = v
            if v in ("fall", "rise"):
                ch, busy = mg.claim(c, f"t{n}")
                if busy:
                    self.status.setText("Busy: " + ", ".join(busy))
        p.combo("Clock", d, "presc", lambda c: mg.timer_clocks(c, n), put=put_clock, en=on)
        is_async = lambda c: mg.timer_async(c, n)       # noqa: E731

        def put_async(c, v):
            if v:
                ch, busy = mg.claim(c, "tosc1")
                if busy:
                    self.status.setText("Busy: " + ", ".join(busy))
                c[t]["async"] = True
                if c[t]["presc"] in ("fall", "rise"):
                    c[t]["presc"] = 128
            else:
                mg.release(c, "tosc1")
                mg.release(c, "tosc2")
                c[t]["async"] = False
        p.check("Clock from a 32.768 kHz crystal at TOSC1 / TOSC2 (asynchronous)", d,
                "async", put=put_async, en=on, vis=is_async)
        pwm_ = lambda c: c[t]["mode"] in ("fastpwm", "pcpwm")         # noqa: E731
        p.check(f"PWM counts to OCR{n}A (OC{n}A toggles)", d, "top_a",
                tip=f"A free PWM frequency: TOP is OCR{n}A, so OC{n}A only toggles at TOP; "
                f"OC{n}B gives the PWM", en=lambda c: on(c) and pwm_(c),
                vis=lambda c: mg.can_top_a(c, n))
        free_top = lambda c: on(c) and mg.free_top(c, n)   # noqa: E731
        p.edit_combo("Frequency", lambda c: _FreqProxy(self, n), "freq",
                     (1, 10, 50, 100, 1000, 10_000, 20_000, 50_000), "",
                     en=lambda c: on(c) and c[t]["presc"] not in ("fall", "rise"))
        p.spin(lambda c: "TOP (ICR" + str(n) + ")" if mg.timer_bits(c, n) == 16 and
               c[t]["mode"] != "ctc" else "TOP (compare A)", d, "top", 1,
               lambda c: (1 << mg.timer_bits(c, n)) - 1, en=free_top)
        p.check(f"Overflow interrupt (user code timer{n}_ovf)", d, "ovf_irq", en=on)
        for ch in "abc":
            has_ch = lambda c, ch=ch: ch in [k for k, _, _ in mg.timer_chans(c, n)]  # noqa
            R = ch.upper()
            p.section(f"Channel {R}", vis=has_ch)
            k = lambda c, ch=ch: c[t][ch]                # noqa: E731
            pwm = lambda c: c[t]["mode"] in ("fastpwm", "pcpwm")       # noqa: E731
            ctc_a = lambda c, ch=ch: ch == "a" and (c[t]["mode"] == "ctc" or   # noqa: E731
                                                    mg.top_a(c, n))
            pwm_ch = lambda c, ch=ch: pwm(c) and not (ch == "a" and mg.top_a(c, n))  # noqa
            fidof = lambda c, ch=ch: ([f for k_, _, f in mg.timer_chans(c, n) if k_ == ch] +  # noqa
                                     [f"oc{n}{ch}"])[0]

            def put_out(c, v, ch=ch, fidof=fidof):
                fid = fidof(c)
                pin = mg.func_pin(c, fid)
                if v:
                    ch_, busy = mg.claim(c, fid)
                    self.status.setText(("Busy: " + ", ".join(busy)) if busy else
                                        f"{mg.FUNCS[fid][1]} at {pin}")
                else:
                    mg.release(c, fid)
            p.check(lambda c, fidof=fidof: f"Output {mg.FUNCS[fidof(c)][1]} at "
                    f"{mg.func_pin(c, fidof(c))}", None, None,
                    get=lambda c, fidof=fidof: fidof(c) in mg.funcs_of(c, t), put=put_out,
                    en=on, vis=has_ch)
            p.combo("Output", k, "out", list(mg.COMPARE_OUT),
                    en=lambda c, fidof=fidof: on(c) and fidof(c) in mg.funcs_of(c, t),
                    vis=lambda c, has_ch=has_ch: has_ch(c) and not pwm(c))
            p.check("Inverted PWM", k, "inv",
                    en=lambda c, fidof=fidof: on(c) and fidof(c) in mg.funcs_of(c, t),
                    vis=lambda c, has_ch=has_ch, pwm_ch=pwm_ch: has_ch(c) and pwm_ch(c))
            p.spin("Duty cycle", k, "duty", 0, 100, " %", en=on,
                   vis=lambda c, has_ch=has_ch, pwm_ch=pwm_ch: has_ch(c) and pwm_ch(c))
            p.spin("Compare value", k, "ocr", 0, lambda c: mg.timer_top(c, n),
                   en=lambda c, ctc_a=ctc_a: on(c) and not ctc_a(c),
                   vis=lambda c, has_ch=has_ch: has_ch(c) and not pwm(c))
            p.check(f"Compare {R} interrupt (user code timer{n}_comp{ch})", k, "irq",
                    en=on, vis=has_ch)
        has_capt = lambda c: mg.timer_bits(c, n) == 16  # noqa: E731
        p.section("Input capture", vis=has_capt)
        p.check(lambda c: f"Input capture at ICP{n} ({mg.func_pin(c, f'icp{n}')}; "
                f"timer{n}_capture)", d, "capt", put=self._claim_put(f"icp{n}", "capt", d),
                en=lambda c: on(c) and c[t]["mode"] in ("normal", "ctc"), vis=has_capt)
        p.combo("Edge", d, "capt_edge", [("rising", "Rising"), ("falling", "Falling")],
                en=lambda c: on(c) and c[t]["capt"], vis=has_capt)
        p.check("Noise canceler (4 samples)", d, "capt_noise",
                en=lambda c: on(c) and c[t]["capt"], vis=has_capt)

        def info(c):
            if not on(c):
                return "Off."
            clk = mg.timer_clock_hz(c, n, self.f_cpu)
            if clk is None:
                return f"Counts the edges at T{n} ({mg.func_pin(c, f't{n}')})."
            return (f"Counter clock {mg.fmt_hz(clk)}, TOP {mg.timer_top(c, n)}: "
                    f"{mg.timer_freq(c, n, self.f_cpu):.6g} Hz. timer{n}_start(), "
                    f"timer{n}_stop()" + (", timer" + str(n) + "_set_duty_x()" if
                                          c[t]["mode"] in ("fastpwm", "pcpwm") else "") + ".")
        p.info(info)
        return p

    def _page_adc(self):
        p = Page(self, "ADC", lambda c: (
            "adc.c / adc.h: give pins the function 'ADC input'. adc_read(ADC_CH_x), "
            "adc_read_mv(ADC_CH_x)."))
        d = lambda c: c["adc"]                          # noqa: E731
        on = lambda c: mg.used(c, "adc")                # noqa: E731
        p.combo("Reference", d, "ref", mg.adc_refs)
        p.spin("AREF voltage", d, "aref_mv", 1000, 5500, " mV",
               en=lambda c: dict(mg.adc_refs(c)).get(c["adc"]["ref"]) == "AREF pin")
        p.combo("ADC clock", d, "div",
                lambda c: [("auto", "Automatic (up to 200 kHz)")] +
                [(v, f"clock / {v} ({mg.fmt_hz(self.f_cpu / v)})") for v in mg.ADC_DIVS])
        single = lambda c: c["adc"]["trigger"] == "single"     # noqa: E731
        p.combo("Conversions", d, "trigger", mg.adc_triggers,
                tip="Free running and the triggers convert one channel; the interrupt puts "
                "each result in adc_value")
        p.combo("Channel", d, "auto_ch",
                lambda c: [(ch, f"ADC{ch}" + (f" ({nm})" if nm != f"ADC{ch}" else ""))
                           for nm, ch in mg.adc_channels(c)] or [(0, "ADC0 (no pin)")],
                vis=lambda c: not single(c))
        p.check("Temperature sensor (adc_read_temp())", d, "temp", en=single,
                vis=mg.has_temp, tip="Switches to the internal 1.1 V reference for it; typical "
                "values, ADC_TEMP_OFFSET calibrates")
        p.check("VCC through the bandgap (adc_read_vcc_mv())", d, "vcc", en=single,
                tip="Converts the bandgap with AVCC as reference: VCC = bandgap x 1024 / "
                "result")
        p.info(lambda c: "Not used: no pin is an ADC input." if not on(c) else
               f"ADC clock {mg.fmt_hz(self.f_cpu / mg.adc_div(c, self.f_cpu))}. Channels: " +
               (", ".join(f"ADC_CH_{nm} ({ch})" for nm, ch in mg.adc_channels(c)) or "none") +
               f". Reference {mg.adc_ref_mv(c)} mV (AVCC: the supply on the System page)." +
               ("" if single(c) else " The ADC interrupt puts each result in adc_value and "
                "sets adc_new; user code adc runs in it."))
        return p

    def _page_ac(self):
        p = Page(self, "Analog comparator", lambda c: (
            f"ac.c / ac.h: AIN0 ({mg.func_pin(c, 'ain0')}) or the bandgap against AIN1 "
            f"({mg.func_pin(c, 'ain1')}) or an ADC input; ac_read()."))
        d = lambda c: c["ac"]                           # noqa: E731
        g, s = self._use("ac")
        p.check("Use the comparator", d, None, get=g, put=s)
        on = lambda c: mg.used(c, "ac")                 # noqa: E731
        p.combo("Positive input", d, "pos", [("ain0", "AIN0"), ("bandgap", "Bandgap reference")],
                put=self._claim_put("ain0", "pos", d, "ain0"), en=on)

        def negs(c):
            return [("ain1", "AIN1")] + [(f"adc{k}", f"ADC{k} (the ADC is off)")
                                         for k in range(16 if mg.family(c) == "m2560" else 8)
                                         if mg.func_pin(c, f"adc{k}")]
        p.combo("Negative input", d, "neg", negs,
                put=self._claim_put("ain1", "neg", d, "ain1"), en=on)
        p.combo("Interrupt", d, "irq", list(mg.AC_IRQ), en=on)
        return p

    def _page_xmem(self):
        p = Page(self, "External memory", lambda c: (
            "xmem.c / xmem.h: the external SRAM interface; AD0..AD7 at port A (address low "
            "byte through a latch at ALE, and the data), the high address at port C, WR, RD "
            f"and ALE at PG0..PG2. It starts at 0x{mg.xmem_start(c):04X}, after the internal "
            "SRAM; system_init() turns it on first."))
        d = lambda c: c["xmem"]                         # noqa: E731
        g, s = self._use("xmem")
        p.check("Use the external memory (takes its pins)", d, None, get=g, put=s)
        on = lambda c: mg.used(c, "xmem")               # noqa: E731

        def put_xmm(c, v):
            c["xmem"]["xmm"] = v
            if mg.used(c, "xmem"):
                ch, busy = mg.xmem_sync(c)
                if busy:
                    self.status.setText("Busy: " + ", ".join(busy))
        p.combo("High address bits (XMM)", d, "xmm",
                [(0, "8: A8..A15 (64 KB)")] +
                [(k, f"{8 - k}: A8..A{15 - k} ({1 << (6 - k)} KB)") for k in range(1, 7)] +
                [(7, "None (256 bytes)")], put=put_xmm, en=on,
                tip="Fewer high address bits leave the upper pins of port C free")
        p.combo("Wait states", d, "wait", list(mg.XMEM_WAITS), en=on)
        p.check("Bus keeper on AD0..AD7 (XMBK)", d, "keeper", en=on)
        p.check("malloc() takes the external memory (heap)", d, "heap", en=on)
        p.info(lambda c: "" if not on(c) else
               f"Addresses 0x{mg.xmem_start(c):04X} - 0x{mg.xmem_end(c):04X} reach the memory "
               "(XMEM_START, XMEM_END; XMEM[i] is a byte). Pins: " + ", ".join(sorted(
                   mg.pins_of(c, "xmem"))) + ".")
        return p


def _bind(key):
    if key.startswith("usart"):
        return lambda self: self._usart_page(key)
    return lambda self: self._timer_page(int(key[-1]))


for _k in [f"usart{n}" for n in range(4)] + [f"timer{n}" for n in range(6)]:
    setattr(MegaCodeGenWindow, f"_page_{_k}", _bind(_k))
