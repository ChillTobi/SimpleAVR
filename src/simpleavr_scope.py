"""
simpleavr_scope.py - the scope / logic analyzer of the FtdiDebugger as a panel of SimpleAVR.

The screen is SimpleLog's ScopeView (../SimpleLog/SimpleLog.py) with its sample memory;
this module is the host it draws for (the role of SimpleLog's main window): channel
settings, the trigger (scanned here), cursors. The data come from simpleavr_ftdidbg's
AdcStream (one channel, ADS8661W) or LaStream (four digital channels).
"""

import os
import sys
import time

import numpy as np
from PyQt5.QtCore import QRectF, Qt, QTimer
from PyQt5.QtGui import QColor, QFont, QPainter, QPen
from PyQt5.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox,
                             QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton,
                             QSplitter, QStackedWidget, QTreeWidget, QTreeWidgetItem,
                             QVBoxLayout, QWidget)

import simpleavr_decode as dec
import simpleavr_ftdidbg as fdbg

_SL = None
_SL_ERROR = ""


def simplelog():
    """The SimpleLog module (its ScopeView), or None (see SL_ERROR)."""
    global _SL, _SL_ERROR
    if _SL is None and not _SL_ERROR:
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # above src/
        for d in (os.path.join(here, "..", "SimpleLog"), os.path.join(here, "SimpleLog")):
            d = os.path.normpath(d)
            if os.path.isfile(os.path.join(d, "SimpleLog.py")) and d not in sys.path:
                sys.path.append(d)
        try:
            from PyQt5.QtCore import QLocale
            loc = QLocale()
            import SimpleLog as sl
            QLocale.setDefault(loc)                 # SimpleLog sets the C locale for itself
            _SL = sl
        except Exception as e:
            _SL_ERROR = f"SimpleLog could not be loaded ({type(e).__name__}: {e})"
    return _SL


LA_NAMES = ["LA0", "LA1", "LA2", "LA3"]
PROTO_SRC = -2                      # trigger source: the protocol decoder
DECODE_LIMIT = 2_000_000            # samples decoded at most (the visible part)
ANALOG_KEYS = ("pkpk", "min", "max", "mean", "rms", "freq", "period", "duty")
LOGIC_KEYS = ("freq", "period", "duty")
BAUDS = (300, 1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200, 230400, 250000, 460800,
         500000, 921600, 1000000)


def make_view_class(sl):
    """SimpleLog's ScopeView with a lane of decoded frames at the bottom of the screen."""

    class DecodeView(sl.ScopeView):
        LANE = 20

        def __init__(self, main):
            super().__init__(main)
            self.frames = []
            self.lane_name = ""
            self.font_lane = QFont("Consolas", 8)

        def paintEvent(self, e):
            super().paintEvent(e)
            if not self.frames:
                return
            g = self.grid_rect()
            t_l, span = self.t_left, self.span()
            if span <= 0:
                return
            sx = g.width() / span
            y0 = g.bottom() - self.LANE - 2
            p = QPainter(self)
            p.setRenderHint(QPainter.Antialiasing, False)
            p.setClipRect(g)
            p.setFont(self.font_lane)
            fm = p.fontMetrics()
            p.fillRect(QRectF(g.left(), y0 - 2, g.width(), self.LANE + 4),
                       QColor(20, 22, 26, 200))
            fill, edge = QColor("#1f3b57"), QColor("#4f9fe0")
            bad_fill, bad_edge = QColor("#5a2323"), QColor("#e05a5a")
            t_r = t_l + span
            last_x = -1e9
            for f in self.frames:
                if f.t1 < t_l or f.t0 > t_r:
                    continue
                x0 = g.left() + (f.t0 - t_l) * sx
                x1 = g.left() + (f.t1 - t_l) * sx
                bad = bool(f.error)
                if x1 - x0 < 3:                         # a point event (start, stop) or tiny
                    if x0 - last_x < 2:
                        continue
                    last_x = x0
                    p.setPen(QPen(bad_edge if bad else QColor("#f0c040"), 1))
                    p.drawLine(int(x0), int(y0), int(x0), int(y0 + self.LANE))
                    if f.label and fm.horizontalAdvance(f.label) < 30:
                        p.drawText(QRectF(x0 + 2, y0, 30, self.LANE),
                                   Qt.AlignVCenter | Qt.AlignLeft, f.label)
                    continue
                r = QRectF(x0, y0 + 1, x1 - x0, self.LANE - 2)
                p.setPen(QPen(bad_edge if bad else edge, 1))
                p.setBrush(bad_fill if bad else fill)
                p.drawRoundedRect(r, 3, 3)
                text = fm.elidedText(f.label, Qt.ElideRight, int(r.width()) - 4)
                if text and text != "…":
                    p.setPen(QColor("#e8edf3"))
                    p.drawText(r, Qt.AlignCenter, text)
            p.setPen(QColor("#9aa4b1"))
            p.drawText(QRectF(g.left() + 4, y0 - 16, 200, 14), Qt.AlignLeft, self.lane_name)
            p.end()
    return DecodeView


class ScopePanel(QWidget):
    """Scope / logic analyzer panel: a control row and SimpleLog's scope screen."""

    def __init__(self, settings, parent=None, log=None):
        super().__init__(parent)
        self.s = settings
        self.log = log or (lambda text, kind="": None)
        sl = simplelog()
        self.sl = sl
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(4)
        if sl is None:
            lay.addWidget(QLabel(_SL_ERROR + ". The scope screen comes from SimpleLog; it "
                                 "must be next to SimpleAVR (Projekte/Python/SimpleLog)."))
            self.scope = None
            return
        cs = self.s.setdefault("ftdi_scope", {})

        # state the scope screen reads (SimpleLog's main window has these)
        self.store = sl.SampleStore(1)
        self.cfg = sl.SignalConfig()
        self.cfg.channels = []
        self.cfg.math = sl.MathConfig()
        self.running = False
        self.cursors = sl.Cursors()
        self.trig = sl.TriggerSettings(mode=cs.get("trig_mode", "auto"),
                                       rising=cs.get("trig_rising", True),
                                       level=float(cs.get("trig_level", 0.0)), pre=50.0)
        self.refs, self.markers, self.alarms, self.warnings = [], [], [], []
        self.xy_hover_t = None
        self.limits = []
        self.alarm_sel, self.alarm_total, self.recorder = None, 0, None
        self.trig_state = ""                # wait | trig | auto | done (badge on the screen)
        self._trig_level_time = 0.0
        self._alarm_t = None
        self._tr = {}
        self.views = []
        self.stream = None

        # controls
        row = QHBoxLayout()
        row.setSpacing(6)
        self.mode = QComboBox()
        self.mode.addItem("Scope (ADS8661W)", "scope")
        self.mode.addItem("Logic analyzer (4 ch)", "la")
        self.mode.addItem("Scope + logic (1 + 4 ch)", "mix")
        self.mode.setToolTip("Scope + logic: the four logic inputs are read after every ADC "
                             "sample, so both run at the scope's rate (at most about "
                             "500 kS/s). The logic analyzer alone samples faster.")
        self.mode.setCurrentIndex(max(0, self.mode.findData(cs.get("mode", "scope"))))
        self.rate = QComboBox()
        self.range = QComboBox()
        for k, (label, _) in fdbg.RANGES.items():
            self.range.addItem(label, k)
        self.range.setCurrentIndex(max(0, self.range.findData(cs.get("range", "37"))))
        self.range.setToolTip("Input range: the relay K1 switches the divider (1:1 for "
                              "±12.5 V, 1:3 for ±37 V)")
        self.run = QPushButton("Run")
        self.run.setCheckable(True)
        self.run.setFixedWidth(70)
        self.trig_mode = QComboBox()
        for k, label in (("off", "Trigger off"), ("auto", "Auto"), ("normal", "Normal"),
                         ("single", "Single")):
            self.trig_mode.addItem(label, k)
        self.trig_mode.setCurrentIndex(max(0, self.trig_mode.findData(self.trig.mode)))
        self.trig_src = QComboBox()
        self.trig_edge = QComboBox()
        self.trig_edge.addItems(["Rising", "Falling"])
        self.trig_edge.setCurrentIndex(0 if self.trig.rising else 1)
        self.trig_level = QDoubleSpinBox()
        self.trig_level.setRange(-40, 40)
        self.trig_level.setDecimals(3)
        self.trig_level.setSingleStep(0.1)
        self.trig_level.setSuffix(" V")
        self.trig_level.setValue(self.trig.level)
        self.trig_match = QLineEdit(cs.get("trig_match", ""))
        self.trig_match.setPlaceholderText("match")
        self.trig_match.setFixedWidth(150)
        self.trig_match.setToolTip(
            "Protocol trigger (uses the decoder's settings)\n"
            "UART: bytes in hex (48 65) or text (Hello, \"OK\\r\\n\"); empty = any byte\n"
            "I2C: address in hex, optionally R / W, then data bytes in hex (50, 50 W 00 10); "
            "empty = any address\n"
            "SPI: MOSI or MISO (default MOSI), then words in hex (9F, MISO EF 40 18); "
            "empty = any word\n"
            "Bus: values in hex or binary with x for any bit (A, 3 4, 0b1x01), one per change "
            "of the bus (or per clock edge); empty = any value\nThe trigger point is the start of the match (I2C: its "
            "start condition).")
        self.cur_t = QCheckBox("Time cursors")
        self.cur_v = QCheckBox("Level cursors")
        self.status = QLabel("")
        self.status.setStyleSheet("color:#9aa4b1;")
        for w in (QLabel("Mode"), self.mode, QLabel("Rate"), self.rate, self.range, self.run,
                  QLabel("Trigger"), self.trig_mode, self.trig_src, self.trig_edge,
                  self.trig_level, self.trig_match, self.cur_t, self.cur_v):
            row.addWidget(w)
        row.addWidget(self.status, 1)
        lay.addLayout(row)

        # analog channel: volts / division and position
        row2 = QHBoxLayout()
        row2.setSpacing(6)
        self.vdiv = QComboBox()
        for v in sl.VDIV_STEPS:
            if 0.001 <= v <= 20:
                self.vdiv.addItem(sl.si(v, "V") + "/div", v)
        self.vdiv.setToolTip("Volts per division of the analog channel (also: the mouse wheel "
                             "on its badge below the screen)")
        self.vpos = QDoubleSpinBox()
        self.vpos.setRange(-8, 8)
        self.vpos.setDecimals(1)
        self.vpos.setSingleStep(0.1)
        self.vpos.setSuffix(" div")
        self.vpos.setToolTip("Position of the analog zero line above the centre (also: drag "
                             "its marker at the left edge)")
        self.vpos.setFixedWidth(self.vpos.fontMetrics().horizontalAdvance("-8.0 div") + 40)
        self.analog_box = QWidget()
        ab = QHBoxLayout(self.analog_box)
        ab.setContentsMargins(0, 0, 0, 0)
        ab.setSpacing(6)
        for w in (QLabel("Analog"), self.vdiv, QLabel("Position"), self.vpos):
            ab.addWidget(w)
        row2.addWidget(self.analog_box)
        row2.addSpacing(16)
        self.proto = QComboBox()
        for k in dec.PROTOCOLS:
            self.proto.addItem(dec.LABELS[k], k)
        self.proto.setToolTip("Protocol decoder on the logic inputs (the part of the record "
                              "on the screen is decoded)")
        row2.addWidget(QLabel("Decode"))
        row2.addWidget(self.proto)
        self.dec_stack = QStackedWidget()
        self.dec_widgets = {}
        for k in dec.PROTOCOLS:
            self.dec_stack.addWidget(self._decoder_page(k))
        row2.addWidget(self.dec_stack)
        row2.addStretch(1)
        lay.addLayout(row2)

        self.scope = make_view_class(sl)(self)
        self.scope.setMinimumSize(320, 160)
        self.table = QTreeWidget()
        self.table.setHeaderLabels(["Time", "Type", "Data", "Note"])
        self.table.setRootIsDecorated(False)
        self.table.setUniformRowHeights(True)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.header().setSectionResizeMode(QHeaderView.Interactive)
        self.table.setColumnWidth(0, 95)
        self.table.setColumnWidth(1, 60)
        self.table.setColumnWidth(2, 170)
        self.table.itemClicked.connect(self._frame_clicked)
        self.split = QSplitter(Qt.Horizontal)
        self.split.addWidget(self.scope)
        self.split.addWidget(self.table)
        self.split.setStretchFactor(0, 1)
        self.split.setSizes([900, 380])
        lay.addWidget(self.split, 1)
        self.meas = QLabel("")
        self.meas.setTextFormat(Qt.RichText)
        self.meas.setStyleSheet("QLabel{background:#1b1e23;border:1px solid #2c323b;"
                                "padding:3px 6px;}")
        lay.addWidget(self.meas)
        self.frames = []
        self._dec_key = None
        self._meas_key = None

        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.run.toggled.connect(self._run_toggled)
        self.rate.currentIndexChanged.connect(self._save)
        self.range.currentIndexChanged.connect(self._range_changed)
        self.trig_mode.currentIndexChanged.connect(self._trig_changed)
        self.trig_src.currentIndexChanged.connect(self._trig_changed)
        self.trig_edge.currentIndexChanged.connect(self._trig_changed)
        self.trig_level.valueChanged.connect(self._trig_changed)
        self.trig_match.editingFinished.connect(self._trig_changed)
        self.cur_t.toggled.connect(lambda on: self._cursors("t", on))
        self.cur_v.toggled.connect(lambda on: self._cursors("v", on))
        self.vdiv.currentIndexChanged.connect(self._vdiv_changed)
        self.vpos.valueChanged.connect(self._vpos_changed)
        self.proto.currentIndexChanged.connect(self._proto_changed)
        self.timer = QTimer(self)
        self.timer.setInterval(40)
        self.timer.timeout.connect(self._tick)
        self.slow = QTimer(self)                    # measurements and decoding
        self.slow.setInterval(250)
        self.slow.timeout.connect(self._analyse)
        self.slow.start()
        self.scope.viewChanged.connect(lambda: self.slow.start(60))
        dc = cs.get("decode", {})
        self.proto.setCurrentIndex(max(0, self.proto.findData(dc.get("proto", "off"))))
        self._mode_changed()
        self._proto_changed()

    # ── settings ─────────────────────────────────────────────────────────
    def kind(self):
        return self.mode.currentData()

    def _save(self, *_):
        cs = self.s.setdefault("ftdi_scope", {})
        cs["mode"] = self.kind()
        cs[f"rate_{self.kind()}"] = self.rate.currentData()
        cs["range"] = self.range.currentData()
        cs["trig_mode"], cs["trig_rising"] = self.trig.mode, self.trig.rising
        if self.trig.source != PROTO_SRC and not self._digital(self.trig.source):
            cs["trig_level"] = self.trig.level

    def _mode_changed(self, *_):
        sl = self.sl
        if self.running:
            self.stop()
        la = self.kind() == "la"
        mix = self.kind() == "mix"
        cs = self.s.get("ftdi_scope", {})
        self.rate.blockSignals(True)
        self.rate.clear()
        for r in (fdbg.LA_RATES if la else fdbg.ADC_RATES):
            self.rate.addItem(f"{r / 1e6:g} MS/s" if r >= 1e6 else f"{r / 1e3:g} kS/s", r)
        want = cs.get(f"rate_{self.kind()}", 1_000_000 if la else 100_000)
        self.rate.setCurrentIndex(max(0, self.rate.findData(want)))
        self.rate.blockSignals(False)
        self.range.setVisible(not la)
        if la:
            chans = [sl.ChannelConfig(True, LA_NAMES[i], "", "uint", 1, 1.0, 0.0)
                     for i in range(4)]
            self.views = [sl.ChannelView(True, 1.0, 3.0 - 1.9 * i, True) for i in range(4)]
        elif mix:
            # the analog trace in the upper half, the logic traces below it
            chans = [self._adc_channel()] + [
                sl.ChannelConfig(True, LA_NAMES[i], "", "uint", 1, 1.0, 0.0) for i in range(4)]
            self.views = [sl.ChannelView(True, 10.0 if self.range.currentData() == "37"
                                         else 5.0, 2.0, False)] + [
                sl.ChannelView(True, 1.4, -0.6 - 0.8 * i, True) for i in range(4)]
        else:
            chans = [self._adc_channel()]
            self.views = [sl.ChannelView(True, 5.0 if self.range.currentData() == "37" else 2.0,
                                         0.0, False)]
        self.cfg.channels = chans
        self.analog_box.setVisible(not la)
        self._sync_analog()
        self.limits = [sl.ChannelLimits() for _ in chans]
        self.cfg.sample_rate = float(self.rate.currentData())
        self.store.reset(len(chans), self.cfg.sample_rate, list(range(len(chans))))
        self.trig_src.blockSignals(True)
        self.trig_src.clear()
        for i, c in enumerate(chans):
            self.trig_src.addItem(c.name, i)
        if la or mix:
            self.trig_src.addItem("Protocol", PROTO_SRC)
        self.trig_src.setVisible(la or mix)
        self.trig_src.setCurrentIndex(0)
        self.trig_src.blockSignals(False)
        self._trig_changed()
        self._save()
        self.scope.update()

    def _adc_channel(self):
        ratio = fdbg.RANGES[self.range.currentData()][1]
        gain = fdbg.ADC_LSB / ratio
        return self.sl.ChannelConfig(True, "CH1", "V", "uint", 12, gain, -2048 * gain)

    def _digital(self, ch):
        """Channel ch is a logic input."""
        return self.kind() == "la" or (self.kind() == "mix" and ch > 0)

    def _range_changed(self, *_):
        if self.kind() == "la":
            return
        restart = self.running
        if restart:
            self.stop()
        self.cfg.channels[0] = self._adc_channel()
        big = self.range.currentData() == "37"
        self.views[0].scale = (10.0 if big else 5.0) if self.kind() == "mix" else \
            (5.0 if big else 2.0)
        self._sync_analog()
        self._save()
        self.scope.update()
        if restart:
            self.start()

    def _trig_changed(self, *_):
        sl = self.sl
        src = self.trig_src.currentData()
        src = 0 if src is None else src
        proto = src == PROTO_SRC
        dig = proto or self._digital(src)
        self.trig_level.setVisible(not dig)
        self.trig_edge.setVisible(not proto)
        self.trig_match.setVisible(proto)
        self._pat, self._pat_err = None, ""
        if proto:
            p = self.proto.currentData()
            try:
                self._pat = dec.parse_match(p, self.trig_match.text())
                self.trig_match.setStyleSheet("")
            except ValueError as e:
                self._pat_err = str(e)
                self.trig_match.setStyleSheet("QLineEdit{border:1px solid #e05a5a;}")
            self.s.setdefault("ftdi_scope", {})["trig_match"] = self.trig_match.text()
        self.trig = sl.TriggerSettings(
            mode=self.trig_mode.currentData(), source=src,
            rising=self.trig_edge.currentIndex() == 0,
            level=0.5 if dig else float(self.trig_level.value()), pre=50.0)
        self._trig_level_time = time.perf_counter()
        self._trigger_reset()
        if self.trig.mode == "off" and self.running:
            self.scope.set_follow(True)
        self._save()
        self.scope.update()

    def _cursors(self, kind, on):
        c = self.cursors
        sc = self.scope
        if kind == "t":
            c.t_on = on
            if on:
                c.t = [sc.t_left + sc.span() * 0.3, sc.t_left + sc.span() * 0.7]
        else:
            c.v_on = on
            if on:
                v = self.views[self.cursor_source() or 0]
                c.v = [v.scale * (1.5 - v.pos), v.scale * (-1.5 - v.pos)]
        self.update_measure()
        sc.update()

    # ── acquisition ──────────────────────────────────────────────────────
    def start(self, serial=None):
        if self.running:
            return
        serial = self.s.get("ftdi_serial", "") if serial is None else serial
        rate = float(self.rate.currentData())
        k = self.kind()
        if k == "la":
            st = fdbg.LaStream(self._sink, rate, serial)
        else:
            st = fdbg.AdcStream(self._sink, rate, self.range.currentData(), serial,
                                la=k == "mix")
        n = len(self.cfg.channels)
        self.store.reset(n, rate, list(range(n)),
                         ["u1" if self._digital(c) else "<u2" for c in range(n)],
                         capacity=int(min(64e6, max(1e6, rate * 20))))
        self.stream = st
        self.running = True
        self._rate_set = False
        self._trigger_reset()
        st.start()
        self.run.blockSignals(True)
        self.run.setChecked(True)
        self.run.setText("Stop")
        self.run.blockSignals(False)
        self.status.setText("Measuring the sample rate")
        self.scope.set_follow(True)
        self.timer.start()

    def stop(self):
        st, self.stream = self.stream, None
        if st is not None:
            st.stop()
            st.join(2.0)
        self.running = False
        self.timer.stop()
        self.run.blockSignals(True)
        self.run.setChecked(False)
        self.run.setText("Run")
        self.run.blockSignals(False)
        if st is not None and st.error:
            self.status.setText(st.error)
            self.log(f"FtdiDebugger {self.mode.currentText()}: {st.error}", "error")
        self.scope.update()

    def _run_toggled(self, on):
        if on:
            self.start()
        else:
            self.stop()

    def _sink(self, rows):
        """Called by the stream thread with (n, channels) raw values."""
        self.store.append(rows)

    def _tick(self):
        st = self.stream
        if st is None:
            return
        if st.error or not st.is_alive():
            self.stop()
            return
        if st.rate and not self._rate_set:
            self._rate_set = True
            self.store.rate = st.rate               # samples only come after the timing
            self.status.setText(f"{st.rate / 1e3:.1f} kS/s measured "
                                f"(asked {self.rate.currentData() / 1e3:g} kS/s)")
        if self.trig.mode != "off":
            self._trigger_scan()
        else:
            self.scope.update_follow()
        self.scope.update()

    # ── trigger ──────────────────────────────────────────────────────────
    def _trigger_reset(self):
        self._tr = {"ptr": self.store.count, "state": -1, "shown": None,
                    "last": time.perf_counter(), "done": False, "pend": [], "dec": {},
                    "last_hit": -1.0}
        self.trig_state = "wait" if self.trig.mode != "off" else ""

    def _trigger_scan(self):
        """Find level crossings (with a little hysteresis) in the new samples and show the
        newest one that has a whole screen of samples after it (Single: the first)."""
        tr, store, sc = self._tr, self.store, self.scope
        if tr.get("done"):
            return
        if self.trig.source == PROTO_SRC:
            self._proto_trigger_scan()
            return
        n = store.count
        src = self.trigger_source()
        if src is None or n <= tr["ptr"]:
            return
        a = max(tr["ptr"], store.first)
        if n - a > 4_000_000:                       # far behind: only the newest part
            a, tr["state"] = n - 4_000_000, -1
        v = self.channel_cfg(src).scale(store.read(a, n)[:, src])
        lvl = self.trig.level
        hyst = 0.02 * self.views[src].scale
        if self.trig.rising:
            below, above = v < lvl - hyst, v >= lvl
        else:
            below, above = v > lvl + hyst, v <= lvl
        st = np.full(len(v), -1, np.int8)
        st[below] = 0
        st[above] = 1
        idx = np.where(st >= 0, np.arange(len(st)), -1)
        np.maximum.accumulate(idx, out=idx)
        filled = np.where(idx >= 0, st[np.maximum(idx, 0)], tr["state"])
        prev = np.concatenate(([tr["state"]], filled[:-1]))
        hits = np.flatnonzero((filled == 1) & (prev == 0)) + a
        rate = store.rate
        span = sc.span()
        need_after = (1.0 - self.trig.pre / 100.0) * span
        last_ok = int((store.duration() - need_after) * rate)    # newest index with a screen
        ok = hits[hits <= last_ok]
        if len(hits) > len(ok):
            # a crossing still waits for the rest of its screen: scan again from there
            tr["ptr"], tr["state"] = int(hits[len(ok)]) - 1, 0
        else:
            tr["ptr"], tr["state"] = n, int(filled[-1]) if len(filled) else tr["state"]
        if len(ok):
            hit = int(ok[0] if self.trig.mode == "single" else ok[-1])
            t_hit = hit / rate
            tr["shown"] = t_hit
            tr["last"] = time.perf_counter()
            sc.follow = False
            sc.t_left = t_hit - self.trig.pre / 100.0 * span
            self.trig_state = "trig"
            if self.trig.mode == "single":
                tr["done"] = True
                self.trig_state = "done"
                QTimer.singleShot(0, self.stop)
            return
        if self.trig.mode == "auto" and time.perf_counter() - tr["last"] > 0.3:
            self.trig_state = "auto"
            sc.follow = True
            sc.update_follow()

    def _proto_trigger_scan(self):
        """Decode the new samples with the decoder's settings and trigger where the match
        text is found (UART / I2C)."""
        tr, store, sc = self._tr, self.store, self.scope
        p = self.proto.currentData()
        if p not in dec.PROTO_TRIGGER or self._pat is None:
            self.status.setText(self._pat_err or "Protocol trigger: set Decode to UART, I2C, "
                                "SPI or Bus.")
            return
        n = store.count
        rate = store.rate
        a = max(tr["ptr"], store.first)
        if n - a > 4_000_000:                       # far behind: only the newest part
            a, tr["dec"] = n - 4_000_000, {}
        # samples near the end may hold a frame that is not complete yet: decode them again
        # next time (UART: 2 frames, I2C: from the last start without a stop)
        opt = self._dec_options(p)
        guard = int(rate * 24 / max(1, opt.get("baud", 1))) if p == "uart" else int(rate * 2e-3)
        if n - a <= guard + 2:
            return
        cols = [self._la_col(i) for i in range(4)]
        la = store.read(a, n)[:, cols].astype(np.uint8)
        try:
            frames = dec.decode(p, la, rate, a / rate, opt)
        except ValueError as e:
            self.status.setText(f"Protocol trigger: {e}")
            tr["ptr"] = n
            return
        t_safe = (n - guard) / rate
        done = [f for f in frames if f.t1 <= t_safe and f.t0 > tr["last_hit"] - 1e-12]
        if p == "i2c":
            # resume at the last start that has no stop after it in the safe part
            open_start = None
            for f in done:
                if f.kind == "Start":
                    open_start = f
                elif f.kind == "Stop":
                    open_start = None
            if open_start is not None:
                done = done[:done.index(open_start)]
                resume = int(open_start.t0 * rate) - 2
            else:
                resume = int(done[-1].t1 * rate) + 1 if done else n - guard
            tr["dec"] = {}
        elif p == "spi" and 0 <= int(opt.get("cs", -1)) < 4:
            # with CS: resume where the last finished transfer ended (CS rising), so a
            # transfer is always decoded from its start
            cs = la[:, int(opt["cs"])]
            rises = np.flatnonzero((cs[:-1] == 0) & (cs[1:] == 1)) + 1
            rises = rises[rises <= n - guard - a]
            if len(rises):
                resume = a + int(rises[-1])
                done = [f for f in done if f.t1 <= resume / rate]
            elif cs[-1] == 1 and not frames:
                resume = n - guard                  # idle
            else:
                resume, done = a, []                # a transfer is still going on
        elif p == "bus":
            # a frame lasts until the next change (clock edge); the last one is still open.
            # Without a clock the first frame of a decode starts where the decode starts,
            # not at a change of the bus: it only gives the value before the first change.
            first_fake = int(opt.get("clk", -1)) < 0
            if first_fake and frames and abs(frames[0].t0 - a / rate) < 0.5 / rate:
                done = [f for f in done if f is not frames[0]]
            open_f = next((f for f in frames if f.t1 > t_safe), None)
            if open_f is not None:
                resume = int(round(open_f.t0 * rate)) - 1
            else:
                resume = n - guard
        else:
            resume = int(done[-1].t1 * rate) + 1 if done else n - guard
        hits = [t for t in dec.find_matches(p, done, self._pat, tr["dec"])
                if t > tr["last_hit"] + 1e-12]
        tr["ptr"] = max(a, min(resume, n - guard))
        if hits:
            tr["last_hit"] = hits[-1]
        tr["pend"] += [int(round(t * rate)) for t in hits]
        span = sc.span()
        need_after = (1.0 - self.trig.pre / 100.0) * span
        last_ok = int((store.duration() - need_after) * rate)
        ok = [h for h in tr["pend"] if h <= last_ok]
        tr["pend"] = [h for h in tr["pend"] if h > last_ok]
        if ok:
            hit = ok[0] if self.trig.mode == "single" else ok[-1]
            t_hit = hit / rate
            tr["shown"] = t_hit
            tr["last"] = time.perf_counter()
            sc.follow = False
            sc.t_left = t_hit - self.trig.pre / 100.0 * span
            self.trig_state = "trig"
            if self.trig.mode == "single":
                tr["done"] = True
                self.trig_state = "done"
                QTimer.singleShot(0, self.stop)
            return
        if self.trig.mode == "auto" and time.perf_counter() - tr["last"] > 0.3:
            self.trig_state = "auto"
            sc.follow = True
            sc.update_follow()

    # ── the host interface of ScopeView ─────────────────────────────────
    def display_channels(self):
        return list(range(len(self.cfg.channels)))

    def channel_cfg(self, ch):
        return self.cfg.channels[ch]

    def channel_label(self, ch):
        if self.kind() == "la":
            return str(ch)
        return "A" if ch == 0 else str(ch - 1)

    def channel_title(self, ch):
        return self.cfg.channels[ch].name

    def channel_name(self, ch):
        return self.cfg.channels[ch].name

    def channel_source(self, ch):
        st = self.store
        return (st, ch) if st.count and ch < st.nch else (None, -1)

    def value_at(self, ch, idx):
        store, k = self.channel_source(ch)
        if store is None or not store.first <= idx < store.count:
            return float("nan")
        row = store.read(idx, idx + 1)
        return float(self.channel_cfg(ch).scale(row[0, k])) if len(row) else float("nan")

    def cursor_source(self):
        chans = [c for c in self.display_channels() if self.views[c].show]
        if self.cursors.source in chans:
            return self.cursors.source
        return chans[0] if chans else None

    def update_measure(self):
        c = self.cursors
        parts = []
        if c.t_on:
            dt = abs(c.t[1] - c.t[0])
            parts.append(f"Δt {dt * 1e3:.6g} ms" + (f"  1/Δt {1 / dt:.6g} Hz" if dt else ""))
        if c.v_on:
            parts.append(f"ΔV {abs(c.v[1] - c.v[0]):.4g} V")
        if parts and self.stream is None:
            self.status.setText("   ".join(parts))

    def trigger_source(self):
        if self.trig.source == PROTO_SRC:
            return None                             # no level marker
        chans = self.display_channels()
        return self.trig.source if self.trig.source in chans else (chans[0] if chans else None)

    def trig_point(self):
        return self._tr.get("shown") if self.trig.mode != "off" else None

    def step_channel_scale(self, ch, steps):
        sl = self.sl
        v = self.views[ch].scale
        if steps > 0:
            i = int(np.searchsorted(sl.VDIV_STEPS, v * 1.0001)) + steps - 1
        else:
            i = int(np.searchsorted(sl.VDIV_STEPS, v * 0.9999)) + steps
        self.views[ch].scale = sl.VDIV_STEPS[max(0, min(len(sl.VDIV_STEPS) - 1, i))]
        if ch == 0 and not self._digital(0):
            self._sync_analog()
        self.scope.update()

    def set_trigger_level(self, level):
        if self.trig.source != PROTO_SRC and not self._digital(self.trig.source):
            self.trig_level.setValue(float(f"{level:.4g}"))

    def set_channel_pos(self, ch, pos):
        self.views[ch].pos = pos
        if ch == 0 and not self._digital(0):
            self._sync_analog()
        self.scope.update()

    def ref_offset(self, r):
        return 0.0

    def edit_marker(self, i):
        pass

    def alarm_times(self):
        return np.zeros(0)

    def alarm_text(self, a, short=False):
        return ""

    # ── analog volts / division ──────────────────────────────────────────
    def _sync_analog(self):
        if self._digital(0) or not self.views:
            return
        v = self.views[0]
        self.vdiv.blockSignals(True)
        i = int(np.argmin([abs(np.log(self.vdiv.itemData(k) / v.scale))
                           for k in range(self.vdiv.count())]))
        self.vdiv.setCurrentIndex(i)
        self.vdiv.blockSignals(False)
        self.vpos.blockSignals(True)
        self.vpos.setValue(v.pos)
        self.vpos.blockSignals(False)

    def _vdiv_changed(self, *_):
        if self._digital(0) or not self.views:
            return
        self.views[0].scale = float(self.vdiv.currentData())
        self.scope.update()

    def _vpos_changed(self, *_):
        if self._digital(0) or not self.views:
            return
        self.views[0].pos = float(self.vpos.value())
        self.scope.update()

    # ── decoders ─────────────────────────────────────────────────────────
    def _la_col(self, i):
        """Store column of logic input LAi, or None (scope mode)."""
        k = self.kind()
        return i if k == "la" else (i + 1 if k == "mix" else None)

    def _decoder_page(self, proto):
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)
        opt = self.s.setdefault("ftdi_scope", {}).setdefault("decode", {}).get(proto, {})
        ws = {}

        def line(key, label, optional, default):
            c = QComboBox()
            if optional:
                c.addItem("none", -1)
            for i, n in enumerate(LA_NAMES):
                c.addItem(n, i)
            c.setCurrentIndex(max(0, c.findData(opt.get(key, default))))
            c.currentIndexChanged.connect(self._dec_settings_changed)
            h.addWidget(QLabel(label))
            h.addWidget(c)
            ws[key] = c

        def combo(key, label, items, default):
            c = QComboBox()
            for text, val in items:
                c.addItem(text, val)
            c.setCurrentIndex(max(0, c.findData(opt.get(key, default))))
            c.currentIndexChanged.connect(self._dec_settings_changed)
            if label:
                h.addWidget(QLabel(label))
            h.addWidget(c)
            ws[key] = c

        def check(key, label, default):
            c = QCheckBox(label)
            c.setChecked(bool(opt.get(key, default)))
            c.toggled.connect(self._dec_settings_changed)
            h.addWidget(c)
            ws[key] = c

        if proto == "uart":
            line("rx", "Data", False, 0)
            c = QComboBox()
            c.setEditable(True)
            for b in BAUDS:
                c.addItem(str(b), b)
            c.setEditText(str(opt.get("baud", 115200)))
            c.setFixedWidth(c.fontMetrics().horizontalAdvance("1000000") + 44)
            c.editTextChanged.connect(self._dec_settings_changed)
            h.addWidget(QLabel("Baud"))
            h.addWidget(c)
            ws["baud"] = c
            combo("bits", "Bits", [(str(b), b) for b in (5, 6, 7, 8, 9)], 8)
            combo("parity", "Parity", [("None", "N"), ("Even", "E"), ("Odd", "O")], "N")
            combo("stop", "Stop", [("1", 1), ("2", 2)], 1)
            check("invert", "Inverted", False)
        elif proto == "spi":
            line("sck", "SCK", False, 0)
            line("mosi", "MOSI", True, 1)
            line("miso", "MISO", True, 2)
            line("cs", "CS", True, 3)
            combo("mode", "Mode", [(f"{m} (CPOL {m >> 1}, CPHA {m & 1})", m)
                                   for m in range(4)], 0)
            combo("bits", "Bits", [(str(b), b) for b in (8, 16)], 8)
            check("msb", "MSB first", True)
        elif proto == "i2c":
            line("scl", "SCL", False, 0)
            line("sda", "SDA", False, 1)
        elif proto == "bus":
            h.addWidget(QLabel("Lines"))
            for i, n in enumerate(LA_NAMES):
                c = QCheckBox(n)
                c.setChecked(bool(int(opt.get("mask", 0xF)) >> i & 1))
                c.toggled.connect(self._dec_settings_changed)
                h.addWidget(c)
                ws[f"bit{i}"] = c
            line("clk", "Clock", True, -1)
            combo("rising", "", [("Rising edge", True), ("Falling edge", False)], True)
        h.addStretch(1)
        self.dec_widgets[proto] = ws
        return w

    def _dec_options(self, proto):
        ws = self.dec_widgets.get(proto, {})
        opt = {}
        for k, c in ws.items():
            if isinstance(c, QCheckBox):
                opt[k] = c.isChecked()
            elif k == "baud":
                try:
                    opt[k] = max(1, int(float(c.currentText())))
                except ValueError:
                    opt[k] = 9600
            else:
                opt[k] = c.currentData()
        if proto == "bus":
            opt["mask"] = sum(1 << i for i in range(4) if opt.pop(f"bit{i}", False))
        return opt

    def _proto_changed(self, *_):
        p = self.proto.currentData()
        self.dec_stack.setCurrentIndex(self.proto.currentIndex())
        self.dec_stack.setVisible(p != "off")
        self.table.setVisible(p != "off")
        self._dec_settings_changed()

    def _dec_settings_changed(self, *_):
        p = self.proto.currentData()
        dc = self.s.setdefault("ftdi_scope", {}).setdefault("decode", {})
        dc["proto"] = p
        if p != "off":
            dc[p] = self._dec_options(p)
        if self.trig.source == PROTO_SRC:
            self._trig_changed()
        self._dec_key = None
        self.slow.start(60)

    def _frame_clicked(self, item, _col):
        i = item.data(0, Qt.UserRole)
        if i is None or not 0 <= i < len(self.frames):
            return
        f = self.frames[i]
        sc = self.scope
        sc.follow = False
        sc.t_left = (f.t0 + f.t1) / 2 - sc.span() / 2
        sc.viewChanged.emit()
        sc.update()

    # ── measurements and decoding of what is on the screen ───────────────
    def _screen_range(self):
        sc, st = self.scope, self.store
        if not st.count:
            return None
        t0 = max(sc.t_left, sc.t_min())
        t1 = min(sc.t_left + sc.span(), st.duration())
        return (t0, t1) if t1 > t0 else None

    def _analyse(self):
        self.slow.setInterval(250)
        if self.scope is None or not self.isVisible():
            return
        rng = self._screen_range()
        key = (self.store.count if self.running else self.store.version, rng,
               self.kind(), self.cfg.channels[0].gain if self.cfg.channels else 0)
        if key != self._meas_key:
            self._meas_key = key
            self._measure(rng)
        dkey = key + (self.proto.currentData(),)
        if dkey != self._dec_key:
            self._dec_key = dkey
            self._decode(rng)

    def _measure(self, rng):
        sl = self.sl
        if rng is None:
            self.meas.setText("<span style='color:#7d8590'>Measurements of the screen: no "
                              "data</span>")
            return
        from simplelog_measure import gather, compute
        segs, approx = gather(self.store, rng[0], rng[1])
        pad = "&nbsp;&nbsp;&nbsp;"
        rows = []
        for ch in self.display_channels():
            c = self.channel_cfg(ch)
            res = compute([(t, c.scale(raw[:, ch])) for t, raw in segs], False)
            keys = LOGIC_KEYS if self._digital(ch) else ANALOG_KEYS
            color = sl.ALL_COLORS[ch % len(sl.ALL_COLORS)]
            cells = "".join(
                f"<td style='color:#8a929d'>{pad}{sl.QUANTITY_LABELS[k]}</td>"
                f"<td align='right' style='color:{color}'>&nbsp;"
                f"{'≈' if approx else ''}{sl.fmt_quantity(k, res[k], c.unit)}</td>"
                for k in keys)
            rows.append(f"<tr><td style='color:{color}'><b>{c.name}</b></td>{cells}</tr>")
        self.meas.setText("<table cellspacing='0' cellpadding='0'>" + "".join(rows) +
                          "</table>")

    def _decode(self, rng):
        p = self.proto.currentData()
        sc = self.scope
        frames, err = [], ""
        if p != "off":
            if self.kind() == "scope":
                err = "Decoding needs the logic inputs: mode 'Logic analyzer' or 'Scope + logic'."
            elif rng is not None:
                st = self.store
                a, b = st.index_range(*rng)
                a, b = max(a, st.first), min(b, st.count)
                if b - a > DECODE_LIMIT:
                    err = (f"{b - a:,} samples on the screen: zoom in to "
                           f"{DECODE_LIMIT:,} or fewer to decode.")
                elif b - a > 2:
                    cols = [self._la_col(i) for i in range(4)]
                    la = st.read(a, b)[:, cols].astype(np.uint8)
                    try:
                        frames = dec.decode(p, la, st.rate, a / st.rate, self._dec_options(p))
                    except ValueError as e:
                        err = str(e)
        self.frames = frames
        sc.frames = frames
        sc.lane_name = dec.LABELS[p] if p != "off" else ""
        self._fill_table(err)
        sc.update()

    def _fill_table(self, err):
        t = self.table
        if not t.isVisible():
            return
        t.setUpdatesEnabled(False)
        t.clear()
        if err:
            it = QTreeWidgetItem(["", "", err, ""])
            it.setForeground(2, QColor("#d89a2a"))
            t.addTopLevelItem(it)
        items = []
        for i, f in enumerate(self.frames[:5000]):
            it = QTreeWidgetItem([self.sl.si(f.t0, "s", 7), f.kind, f.text, f.error])
            it.setData(0, Qt.UserRole, i)
            if f.error:
                it.setForeground(3, QColor("#e05a5a"))
            items.append(it)
        t.addTopLevelItems(items)
        if len(self.frames) > 5000:
            t.addTopLevelItem(QTreeWidgetItem(["", "", f"... {len(self.frames) - 5000:,} more",
                                               ""]))
        t.setUpdatesEnabled(True)

    def close_panel(self):
        self.slow.stop()
        self.stop()
        try:
            self.store.close()
        except Exception:
            pass


class ScopeWindow(QWidget):
    """The scope panel in a window of its own (closing it stops the acquisition)."""

    def __init__(self, settings, main=None, log=None):
        super().__init__(None, Qt.Window)
        self.s = settings
        self.setWindowTitle("SimpleAVR - FtdiDebugger scope / logic analyzer")
        if main is not None:
            self.setWindowIcon(main.windowIcon())
            self.setStyleSheet(main.styleSheet())
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.panel = ScopePanel(settings, self, log)
        lay.addWidget(self.panel)
        g = settings.get("scope_geometry")
        restored = False
        if g:
            try:
                restored = self.restoreGeometry(bytes.fromhex(g))
            except ValueError:
                restored = False
        if not restored:
            self.resize(1280, 640)

    def closeEvent(self, e):
        self.s["scope_geometry"] = bytes(self.saveGeometry()).hex()
        if getattr(self.panel, "scope", None) is not None:
            self.panel.stop()
        super().closeEvent(e)

    def shutdown(self):
        """The application ends."""
        self.s["scope_geometry"] = bytes(self.saveGeometry()).hex()
        if getattr(self.panel, "scope", None) is not None:
            self.panel.close_panel()
        self.close()
