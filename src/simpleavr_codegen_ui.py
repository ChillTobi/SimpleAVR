"""The code generator's window: a top view of the chip (DIP, TQFP) or the Arduino board
(the Nano and MKR with their side headers; the Uno, Leonardo and Zero in the Uno form)
whose pins get their function from a small drop-down menu, pages with the settings of the peripherals, a preview of the code and
Generate."""

import os

from PyQt5.QtCore import Qt, QRectF, QPointF, QPoint, QTimer, pyqtSignal, QEvent, QSize
from PyQt5.QtGui import (QPainter, QColor, QPen, QFont, QTransform, QPixmap, QIcon,
                         QPolygonF, QFontMetrics)
from PyQt5.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel,
                             QComboBox, QSpinBox, QDoubleSpinBox, QCheckBox, QLineEdit,
                             QListWidget, QListWidgetItem, QStackedWidget, QSplitter, QMenu,
                             QPlainTextEdit, QMessageBox, QToolTip, QScrollArea, QFrame,
                             QSizePolicy, QApplication, QStyle, QStyleOptionComboBox)

import simpleavr_codegen as cg
import simpleavr_codegen_nrf24 as nrf
import simpleavr_codegen_hd44780 as hd
import simpleavr_codegen_timebase as tbm
import simpleavr_codegen_ds18b20 as ds
import simpleavr_codegen_rtc as rtc
import simpleavr_codegen_w25q as w25
import simpleavr_codegen_examples as exm
import simpleavr_codegen_ssd1306 as ssd
import simpleavr_ui as ui

FIELD_CHARS = 42        # every field of a page has this width (dialog style), in 'x'
P = 34                  # pin pitch of the drawing
BW, BH = 220, 24        # function box (the pin drop-down): length, thickness
PL, GAP = 20, 8         # pin length, gap pin - box


_FIELD_MIN = 0          # widened by CodeGenWindow._fit_fields to the widest drop-down entry
_FIELD_SEEN = set()     # every width field_w() gave out: those widgets are the fields


def field_w():
    """The width of the fields and drop-downs in pixels: from the font, so that the texts
    also fit on a screen with a high resolution (where the font has more pixels). Never
    narrower than the widest entry of any drop-down (see _fit_fields)."""
    w = max(_FIELD_MIN, QFontMetrics(QApplication.font()).horizontalAdvance("x") * FIELD_CHARS)
    _FIELD_SEEN.add(w)
    return w


def _lum(c):
    c = QColor(c)
    return 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()


def swatch(color, size=12):
    pm = QPixmap(size, size)
    pm.fill(QColor(color))
    p = QPainter(pm)
    p.setPen(QPen(QColor("#5b6470"), 1))
    p.drawRect(0, 0, size - 1, size - 1)
    p.end()
    return pm


def func_color(fid):
    return cg.KIND_COLORS[cg.FUNCS[fid][2]]


def box_text(cfg, pin):
    pc = cfg["pins"][pin]
    f = pc["func"]
    if f == "gpio_in":
        t = "Input" + (", pull-up" if pc["pull"] else "") + (", PCINT" if pc["pcint"] else "")
    elif f == "gpio_out":
        t = "Output" + (", high" if pc["level"] else "")
    else:
        t = cg.func_text(cfg, f, True)
        per = cg.FUNCS[f][3]
        if per in cg.UARTS and cg.mspim(cfg, per):         # USART as SPI master
            t += " (MISO)" if f.endswith("_rx") else " (MOSI)" if f.endswith("_tx") else \
                " (SCK)"
    lab = pc["label"].strip()
    return f"{lab}: {t}" if lab and f != "unused" else t


# ── the drawing ──────────────────────────────────────────────────────────────
class PinView(QWidget):
    """Top view; a click on a pin's box (the drop-down) opens the pin's menu, a click on the
    pin itself (its pad) only selects it and shows its options."""
    clicked = pyqtSignal(str, QPoint)           # the box: pin, where the menu goes
    selected = pyqtSignal(str)                  # the pad

    def __init__(self, parent=None, mod=None):
        super().__init__(parent)
        self.cg = mod or cg                     # the code generator module of the chip
        self.cfg = None
        self.sel = None
        self.hover = None
        self.items = []
        self.xf = QTransform()
        self.zoom = 1.0                         # mouse wheel; 1 = the whole drawing
        self.pan = QPointF(0, 0)                # in pixels, right button held while zoomed
        self.drag = None
        self.shown = None                       # (target, pin count): a new one resets zoom
        self.setMouseTracking(True)
        self.setMinimumSize(460, 460)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setToolTip("")

    def set_config(self, cfg):
        self.cfg = cfg
        self._layout()
        key = (cfg["target"], len(self.items))
        if key != self.shown:
            self.shown = key
            self.reset_zoom()
        self.update()

    def reset_zoom(self):
        self.zoom = 1.0
        self.pan = QPointF(0, 0)
        self._fit()
        self.update()

    # layout in drawing units: items with pad, box, side
    def _layout(self):
        self.items = []
        tg = self.cfg["target"]
        if self.uno_form():
            self._uno_board()
        elif self.cg.is_board(tg):
            self._board()
        elif self.is_dip():
            self._dip(self.cg.package(tg))
        elif tg in ("tqfp32", "pb32", "u4qfp") or self.package_kind() == "qfp":
            self._qfp(self.cg.package(tg))
        else:
            self._board()
        r = QRectF()
        for it in self.items:
            r = r.united(it["box"]).united(it["pad"])
        self.world = r.united(self.body).adjusted(-12, -12, 12, 12)
        if self.uno_form():                     # the USB and DC jacks stick out
            self.world.adjust(-24, 0, 0, 0)

    def _add(self, pin, num, side, pad, box, head=""):
        self.items.append(dict(pin=pin, num=num, side=side, pad=pad, box=box, head=head))

    def _hpin(self, pin, num, side, cy, x0, x1, head=""):
        """A pin on the left (x0: body edge) or right side."""
        if side == "l":
            pad = QRectF(x0 - PL, cy - 8, PL, 16)
            box = QRectF(x0 - PL - GAP - BW, cy - BH / 2, BW, BH)
        else:
            pad = QRectF(x1, cy - 8, PL, 16)
            box = QRectF(x1 + PL + GAP, cy - BH / 2, BW, BH)
        self._add(pin, num, side, pad, box, head)

    def _vpin(self, pin, num, side, cx, y0, y1):
        if side == "t":
            pad = QRectF(cx - 8, y0 - PL, 16, PL)
            box = QRectF(cx - BH / 2, y0 - PL - GAP - BW, BH, BW)
        else:
            pad = QRectF(cx - 8, y1, 16, PL)
            box = QRectF(cx - BH / 2, y1 + PL + GAP, BH, BW)
        self._add(pin, num, side, pad, box)

    def package_kind(self):
        """'dip' / 'qfp' when the code generator module says so, else None."""
        f = getattr(self.cg, "package_kind", None)
        return f(self.cfg["target"]) if f else None

    def is_dip(self):
        k = self.package_kind()
        if k is not None:
            return k == "dip"
        return self.cfg["target"] == "dip28" or self.cg.is_tiny(self.cfg)

    def _dip(self, pkg):
        n = len(pkg) // 2
        h = n * P + 20
        self.body = QRectF(0, 0, 210, h)
        for i in range(n):
            self._hpin(pkg[i], i + 1, "l", 10 + P / 2 + i * P, 0, 210)
            self._hpin(pkg[2 * n - 1 - i], 2 * n - i, "r", 10 + P / 2 + i * P, 0, 210)

    def _qfp(self, pkg):
        """A square package, n pins a side, pin 1 at the top of the left side."""
        n = len(pkg) // 4
        m = 66                                  # corners: room for the pin names
        s = n * P + 2 * m
        self.body = QRectF(0, 0, s, s)
        for i in range(n):
            c = m + P / 2 + i * P
            self._hpin(pkg[i], i + 1, "l", c, 0, s)
            self._vpin(pkg[n + i], n + 1 + i, "b", c, 0, s)
            self._hpin(pkg[3 * n - 1 - i], 3 * n - i, "r", c, 0, s)
            self._vpin(pkg[4 * n - 1 - i], 4 * n - i, "t", c, 0, s)

    def _board(self):
        """An Arduino board: its header pins at the left and right."""
        _, left, right = self.cg.BOARDS[self.cfg["target"]][:3]
        n = max(len(left), len(right))
        w, h = 230, n * P + 110
        self.body = QRectF(0, 0, w, h)
        for i, (lab, pin) in enumerate(left):
            cy = 80 + i * P
            pad = QRectF(18 - 9, cy - 9, 18, 18)
            box = QRectF(-GAP - BW, cy - BH / 2, BW, BH)
            self._add(pin, len(right) + 1 + i, "l", pad, box, lab)
        for i, (lab, pin) in enumerate(right):
            cy = 80 + i * P
            pad = QRectF(w - 18 - 9, cy - 9, 18, 18)
            box = QRectF(w + GAP, cy - BH / 2, BW, BH)
            self._add(pin, len(right) - i, "r", pad, box, lab)

    def uno_form(self):
        """A board in the Uno form (headers at the top and bottom edge)."""
        return self.cfg["target"] in getattr(self.cg, "UNO_FORM", {})

    def _uno_board(self):
        """A board in the Uno form, USB and power jack at the left: the digital header at
        the top, power and analog at the bottom, ICSP / LEDs at the right edge (2.54 mm =
        one pitch P; the board is 68.6 x 53.3 mm)."""
        tg = self.cfg["target"]
        _, top, bottom = self.cg.BOARDS[tg][:3]
        edge = self.cg.UNO_FORM[tg]
        w, h = 27 * P, 21 * P
        self.body = QRectF(0, 0, w, h)
        n = 0
        for row, x0, gap, y, side in ((top, 7.5 * P, 1.6 * P, 24, "t"),
                                      (bottom, 9.5 * P, 0, h - 24, "b")):
            x = x0
            for e in row:
                if e is None:
                    x += gap
                    continue
                lab, pin = e
                n += 1
                pad = QRectF(x - 9, y - 9, 18, 18)
                if side == "t":
                    box = QRectF(x - BH / 2, -GAP - BW, BH, BW)
                else:
                    box = QRectF(x - BH / 2, h + GAP, BH, BW)
                self._add(pin, n, side, pad, box, lab)
                x += P
        for i, (lab, pin) in enumerate(edge):
            n += 1
            cy = h / 2 - (len(edge) - 1) * P / 2 + i * P
            pad = QRectF(w - 24 - 9, cy - 9, 18, 18)
            box = QRectF(w + GAP, cy - BH / 2, BW, BH)
            self._add(pin, n, "r", pad, box, lab)

    # ── state of a pin ──
    def kind(self, pin):
        if pin in self.cg.POWER_KIND:
            return self.cg.POWER_KIND[pin]
        return self.cg.FUNCS[self.cfg["pins"][pin]["func"]][2]

    def text(self, pin):
        if pin in self.cg.POWER_KIND:
            return {"5V": "5V", "3V3": "3.3V", "VIN": "VIN"}.get(pin, pin)
        return getattr(self.cg, "box_text", box_text)(self.cfg, pin)

    def clickable(self, pin):
        return pin in self.cg.pin_funcs(self.cfg["target"])

    # ── painting ──
    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()

    def _fit(self):
        if self.cfg is None or not hasattr(self, "world"):
            return
        w, h = self.width(), self.height()
        sc = min(w / self.world.width(), h / self.world.height()) * self.zoom
        # the drawing may not leave the view: at most to its edge
        mx = max(0.0, (self.world.width() * sc - w) / 2)
        my = max(0.0, (self.world.height() * sc - h) / 2)
        self.pan = QPointF(min(mx, max(-mx, self.pan.x())), min(my, max(-my, self.pan.y())))
        self.xf = QTransform()
        self.xf.translate(w / 2 + self.pan.x(), h / 2 + self.pan.y())
        self.xf.scale(sc, sc)
        self.xf.translate(-self.world.center().x(), -self.world.center().y())

    ZOOM_MAX = 6.0

    def wheelEvent(self, e):
        """Zoom around the mouse pointer."""
        if self.cfg is None:
            return
        steps = e.angleDelta().y() / 120
        if not steps:
            return
        z = min(self.ZOOM_MAX, max(1.0, self.zoom * 1.2 ** steps))
        if z == self.zoom:
            return
        pos = QPointF(e.pos())
        inv, _ = self.xf.inverted()
        world = inv.map(pos)                    # stays under the pointer
        self.zoom = z
        if z == 1.0:
            self.pan = QPointF(0, 0)
        self._fit()
        now = self.xf.map(world)
        self.pan += pos - now
        self._fit()
        self.update()
        e.accept()

    def paintEvent(self, e):
        if self.cfg is None:
            return
        self._fit()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        p.setTransform(self.xf)
        tg = self.cfg["target"]
        f = QFont(self.font())
        f.setPixelSize(11)
        p.setFont(f)
        if self.uno_form():
            self._paint_uno(p)
        elif self.cg.is_board(tg):
            self._paint_board(p)
        else:
            self._paint_chip(p, tg)
        for it in self.items:
            self._paint_box(p, it)
        if self.zoom > 1.0 or len(self.items) > 40:     # how to zoom, in the corner
            p.resetTransform()
            f.setPixelSize(11)
            p.setFont(f)
            p.setPen(QColor("#858b95"))
            txt = ("Wheel: zoom" if self.zoom == 1.0 else
                   f"Zoom {self.zoom:.1f}x - wheel: zoom, right button held: move, "
                   "right double-click: all")
            p.drawText(QRectF(6, self.height() - 20, self.width() - 12, 16),
                       Qt.AlignRight | Qt.AlignVCenter, txt)

    def _paint_chip(self, p, tg):
        b = self.body
        p.setPen(QPen(QColor("#5b6470"), 1.5))
        for it in self.items:
            p.setBrush(QColor("#c7ccd3"))
            p.drawRect(it["pad"])
        p.setBrush(QColor("#2b2f36"))
        p.drawRoundedRect(b, 4, 4)
        p.setPen(QPen(QColor("#5b6470"), 1.5))
        dip = self.is_dip()
        if dip:
            p.drawArc(QRectF(b.center().x() - 14, -14, 28, 28), 180 * 16, 180 * 16)
            p.setBrush(QColor("#5b6470"))
            p.drawEllipse(QPointF(20, 22), 5, 5)
        else:
            p.setBrush(QColor("#5b6470"))
            p.drawEllipse(QPointF(30, 30), 7, 7)
        small = b.height() < 200                     # DIP-8: the name across the body
        self._chip_label(p, b.center(), self.cg.device_name(self.cfg),
                         0 if small else -90 if dip else 0, 16 if small else 18)
        fs = QFont(p.font())
        for it in self.items:
            pad, side = it["pad"], it["side"]
            name = it["pin"]
            sel = name == self.sel
            for txt, size, color, off in ((str(it["num"]), 9, "#858b95", 6),
                                          (name, 11, "#ffffff" if sel else "#d0d5dc", 24)):
                fs.setPixelSize(size)
                p.setFont(fs)
                p.setPen(QColor(color))
                if side in ("l", "r"):
                    cy = pad.center().y()
                    if side == "l":
                        r = QRectF(b.left() + off, cy - 8, 60, 16)
                        p.drawText(r, Qt.AlignLeft | Qt.AlignVCenter, txt)
                    else:
                        r = QRectF(b.right() - off - 60, cy - 8, 60, 16)
                        p.drawText(r, Qt.AlignRight | Qt.AlignVCenter, txt)
                else:
                    cx = pad.center().x()
                    p.save()
                    p.translate(cx, b.top() + off if side == "t" else b.bottom() - off)
                    p.rotate(-90)
                    if side == "t":
                        p.drawText(QRectF(-60, -8, 60, 16), Qt.AlignRight | Qt.AlignVCenter, txt)
                    else:
                        p.drawText(QRectF(0, -8, 60, 16), Qt.AlignLeft | Qt.AlignVCenter, txt)
                    p.restore()

    def _chip_label(self, p, c, text, angle, size):
        f = QFont(p.font())
        f.setPixelSize(size)
        f.setBold(True)
        p.save()
        p.setFont(f)
        p.setPen(QColor("#8a919b"))
        p.translate(c)
        p.rotate(angle)
        p.drawText(QRectF(-150, -20, 300, 40), Qt.AlignCenter, text)
        p.restore()

    def _paint_board(self, p):
        b = self.body
        tg = self.cfg["target"]
        p.setPen(QPen(QColor("#0d3b66"), 2))
        p.setBrush(QColor("#1b5e9a") if tg == "nano" else QColor("#16707a"))
        p.drawRoundedRect(b, 6, 6)
        p.setPen(QPen(QColor("#6d747d"), 1.5))
        p.setBrush(QColor("#b8bec6"))
        p.drawRoundedRect(QRectF(b.center().x() - 32, -16, 64, 44), 3, 3)    # USB
        f = QFont(p.font())
        f.setPixelSize(10)
        p.setFont(f)
        p.setPen(QColor("#2b2f36"))
        p.drawText(QRectF(b.center().x() - 32, -16, 64, 44), Qt.AlignCenter, "USB")
        # the chip, turned by 45 degrees
        p.save()
        p.translate(b.center().x(), b.center().y() + 20)
        p.rotate(45)
        p.setPen(QPen(QColor("#5b6470"), 1.5))
        p.setBrush(QColor("#2b2f36"))
        p.drawRect(QRectF(-38, -38, 76, 76))
        p.restore()
        f.setPixelSize(10)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor("#a9b0b9"))
        p.drawText(QRectF(b.center().x() - 60, b.center().y() + 10, 120, 20), Qt.AlignCenter,
                   self.cg.device_name(self.cfg))
        p.setPen(QColor("#d6e6f5"))
        f.setPixelSize(13)
        p.setFont(f)
        p.drawText(QRectF(0, b.bottom() - 34, b.width(), 24), Qt.AlignCenter,
                   "Arduino " + self.cg.BOARDS[tg][0])
        # pads and header labels
        f.setPixelSize(11)
        f.setBold(False)
        for it in self.items:
            col = self.cg.KIND_COLORS[self.kind(it["pin"])]
            sel = it["pin"] == self.sel and self.clickable(it["pin"])
            p.setPen(QPen(QColor("#1ec8ff" if sel else "#d9b44a"), 3 if sel else 2))
            p.setBrush(QColor(col))
            p.drawEllipse(it["pad"])
            p.setFont(f)
            p.setPen(QColor("#ffffff"))
            cy = it["pad"].center().y()
            if it["side"] == "l":
                p.drawText(QRectF(34, cy - 8, 60, 16), Qt.AlignLeft | Qt.AlignVCenter, it["head"])
            else:
                p.drawText(QRectF(b.right() - 94, cy - 8, 60, 16), Qt.AlignRight | Qt.AlignVCenter,
                           it["head"])

    def _paint_uno(self, p):
        b = self.body
        tg = self.cfg["target"]
        p.setPen(QPen(QColor("#0d3b66"), 2))
        p.setBrush(QColor("#16707a") if tg == "leonardo" else QColor("#1b5e9a"))
        p.drawRoundedRect(b, 8, 8)
        f = QFont(p.font())
        f.setPixelSize(12)
        p.setFont(f)
        p.setPen(QPen(QColor("#6d747d"), 1.5))
        native = tg != "uno" and self.cg.device_name(self.cfg) != "ATmega328P"
        # the USB jack (a micro USB on the Leonardo / Zero, the Uno's USB-B) and the DC jack
        usb = QRectF(-12, 2.2 * P, 2.0 * P, 1.2 * P) if native else \
            QRectF(-22, 1.2 * P, 3.6 * P, 3.4 * P)
        jack = QRectF(-22, b.bottom() - 6.8 * P, 4.0 * P, 2.6 * P)
        for r, t in ((usb, "USB"), (jack, "DC")):
            p.setPen(QPen(QColor("#6d747d"), 1.5))
            p.setBrush(QColor("#b8bec6") if t == "USB" else QColor("#2b2f36"))
            p.drawRoundedRect(r, 3, 3)
            p.setPen(QColor("#2b2f36") if t == "USB" else QColor("#a9b0b9"))
            p.drawText(r, Qt.AlignCenter, t)
        # the chip: the Uno's DIP-28 lengthwise, else a QFP turned by 45 degrees
        p.setPen(QPen(QColor("#5b6470"), 1.5))
        p.setBrush(QColor("#2b2f36"))
        if tg == "uno":
            chip = QRectF(b.right() - 19.5 * P, b.bottom() - 6.2 * P, 14 * P, 3.0 * P)
            p.drawRect(chip)
            p.drawArc(QRectF(chip.left() - 14, chip.center().y() - 14, 28, 28),
                      -90 * 16, 180 * 16)
        else:
            c = QPointF(b.right() - 8 * P, b.center().y())
            p.save()
            p.translate(c)
            p.rotate(45)
            p.drawRect(QRectF(-1.4 * P, -1.4 * P, 2.8 * P, 2.8 * P))
            p.restore()
            chip = QRectF(c.x() - 3 * P, c.y() - 10, 6 * P, 20)
        f.setPixelSize(11)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor("#a9b0b9"))
        p.drawText(chip, Qt.AlignCenter, self.cg.device_name(self.cfg))
        f.setPixelSize(20)
        p.setFont(f)
        p.setPen(QColor("#d6e6f5"))
        p.drawText(QRectF(4 * P, b.center().y() - 2.2 * P, 12 * P, 34), Qt.AlignCenter,
                   "Arduino " + self.cg.BOARDS[tg][0])
        # pads and header labels (along the pins, towards the middle of the board)
        f.setPixelSize(11)
        f.setBold(False)
        p.setFont(f)
        for it in self.items:
            col = self.cg.KIND_COLORS[self.kind(it["pin"])]
            sel = it["pin"] == self.sel and self.clickable(it["pin"])
            pad = it["pad"]
            p.setPen(QPen(QColor("#1ec8ff" if sel else "#d9b44a"), 3 if sel else 2))
            p.setBrush(QColor(col))
            if it["side"] == "r":
                p.drawEllipse(pad)
            else:
                p.drawRect(pad)
            p.setPen(QColor("#ffffff"))
            c = pad.center()
            if it["side"] == "r":
                p.drawText(QRectF(c.x() - 80, c.y() - 8, 64, 16),
                           Qt.AlignRight | Qt.AlignVCenter, it["head"])
                continue
            p.save()
            p.translate(c)
            p.rotate(-90)
            if it["side"] == "t":
                p.drawText(QRectF(-80, -8, 64, 16), Qt.AlignRight | Qt.AlignVCenter, it["head"])
            else:
                p.drawText(QRectF(16, -8, 64, 16), Qt.AlignLeft | Qt.AlignVCenter, it["head"])
            p.restore()

    def _paint_box(self, p, it):
        pin = it["pin"]
        kind = self.kind(pin)
        col = QColor(self.cg.KIND_COLORS[kind])
        box = it["box"]
        sel = pin == self.sel and self.clickable(pin)
        hov = pin == self.hover and self.clickable(pin)
        if not self.cg.is_board(self.cfg["target"]):     # colour the pin itself too
            p.setPen(QPen(QColor("#5b6470"), 1))
            p.setBrush(col)
            p.drawRect(it["pad"])
        p.setPen(QPen(QColor("#1ec8ff") if sel else QColor("#e2e5e9") if hov
                      else QColor("#5b6470"), 2.5 if sel else 1.5 if hov else 1))
        p.setBrush(col)
        p.drawRoundedRect(box, 4, 4)
        txt_col = QColor("#ffffff") if _lum(col) < 120 else QColor("#111317")
        vertical = it["side"] in ("t", "b")
        p.save()
        p.translate(box.center())
        if vertical:                    # text from the chip outwards, the arrow at the end
            p.rotate(-90 if it["side"] == "t" else 90)
            r = QRectF(-box.height() / 2, -box.width() / 2, box.height(), box.width())
        else:
            r = QRectF(-box.width() / 2, -box.height() / 2, box.width(), box.height())
        f = QFont(p.font())
        f.setPixelSize(11)
        f.setBold(pin in self.cg.POWER_KIND)
        p.setFont(f)
        p.setPen(txt_col)
        clickable = self.clickable(pin)
        tr = r.adjusted(7, 0, -18 if clickable else -7, 0)
        text = QFontMetrics(f).elidedText(self.text(pin), Qt.ElideRight, int(tr.width()))
        p.drawText(tr, Qt.AlignVCenter | (Qt.AlignLeft if clickable else Qt.AlignHCenter), text)
        p.restore()
        if clickable:                                # the drop-down arrow, pointing down
            if vertical:
                x = box.center().x()
                y = box.top() + 11 if it["side"] == "t" else box.bottom() - 11
            else:
                x, y = box.right() - 11, box.center().y()
            p.setPen(Qt.NoPen)
            p.setBrush(txt_col)
            p.drawPolygon(QPolygonF([QPointF(x - 4, y - 2), QPointF(x + 4, y - 2),
                                     QPointF(x, y + 3)]))

    # ── mouse ──
    def item_at(self, pos):
        inv, ok = self.xf.inverted()
        if not ok:
            return None
        pt = inv.map(QPointF(pos))
        for it in self.items:
            if it["box"].contains(pt) or it["pad"].adjusted(-3, -3, 3, 3).contains(pt):
                return it
        return None

    def mouseMoveEvent(self, e):
        if self.drag is not None:
            self.pan += QPointF(e.pos() - self.drag)
            self.drag = e.pos()
            self._fit()
            self.update()
            return
        it = self.item_at(e.pos())
        pin = it["pin"] if it else None
        self.setCursor(Qt.PointingHandCursor if pin and self.clickable(pin) else Qt.ArrowCursor)
        if pin != self.hover:
            self.hover = pin
            self.update()

    def leaveEvent(self, e):
        if self.hover:
            self.hover = None
            self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.RightButton and self.zoom > 1.0:
            self.drag = e.pos()                 # move the zoomed drawing
            self.setCursor(Qt.ClosedHandCursor)
            return
        if e.button() != Qt.LeftButton:
            return
        it = self.item_at(e.pos())
        if it is None or not self.clickable(it["pin"]):
            return
        inv, ok = self.xf.inverted()
        if ok and it["box"].contains(inv.map(QPointF(e.pos()))):
            r = self.xf.mapRect(it["box"])
            self.clicked.emit(it["pin"],
                              self.mapToGlobal(QPoint(int(r.left()), int(r.bottom()) + 1)))
        else:
            self.selected.emit(it["pin"])

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.RightButton and self.drag is not None:
            self.drag = None
            self.setCursor(Qt.ArrowCursor)

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.RightButton:        # back to the whole drawing
            self.reset_zoom()
        else:
            super().mouseDoubleClickEvent(e)

    def event(self, e):
        if e.type() == QEvent.ToolTip and self.cfg is not None:
            it = self.item_at(e.pos())
            if it is None:
                QToolTip.hideText()
                return True
            QToolTip.showText(e.globalPos(), self.tooltip(it), self)
            return True
        return super().event(e)

    def tooltip(self, it):
        pin, tg = it["pin"], self.cfg["target"]
        head = it["head"] + " - " if it["head"] else ""
        if pin in self.cg.POWER_KIND:
            return f"{head}{pin}" + (f" (pin {it['num']})" if not self.cg.is_board(tg) else "")
        lines = [f"{head}{pin}" + (f", pin {it['num']}" if not self.cg.is_board(tg) else "") +
                 f": {self.cg.pin_alt(tg, pin)}",
                 self.cg.func_text(self.cfg, self.cfg['pins'][pin]['func'])]
        if pin in self.cg.board_notes(tg):
            lines.append(self.cg.board_notes(tg)[pin])
        if pin == self.cg.reset_pin(self.cfg):
            lines.append("A GPIO here needs the RSTDISBL fuse; after it is written, ISP "
                         "programming no longer works")
        return "\n".join(lines)


class Legend(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.g = QGridLayout(self)
        self.g.setContentsMargins(8, 2, 8, 4)
        self.g.setHorizontalSpacing(6)
        self.g.setVerticalSpacing(2)
        self.shown = None
        self.set_entries(cg.LEGEND)

    def set_entries(self, entries, colors=None):
        """The colours to explain (cg.LEGEND, or cg.LEGEND_USB on the 32U4); colors: the
        code generator's KIND_COLORS when it has colours of its own."""
        colors = colors or cg.KIND_COLORS
        if entries == self.shown:
            return
        self.shown = entries
        g = self.g
        while g.count():
            w = g.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        cols = 5
        for i, (kind, text) in enumerate(entries):
            r, c = divmod(i, cols)
            sw = QLabel()
            sw.setPixmap(swatch(colors[kind], 12))
            g.addWidget(sw, r, 2 * c)
            lab = QLabel(text)
            lab.setStyleSheet("color: #aab2bd;")
            g.addWidget(lab, r, 2 * c + 1)
        for c in range(cols):
            g.setColumnStretch(2 * c + 1, 1)


# ── settings pages ───────────────────────────────────────────────────────────
class Page(QWidget):
    """A settings page: a label column that takes the spare width and fields of one
    fixed width at the right; every field reads and writes the configuration through
    getters, so refresh() shows the current state."""

    def __init__(self, win, title, intro=""):
        super().__init__()
        self.win = win
        self.upd = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        t = QLabel(title if isinstance(title, str) else "")
        f = t.font()
        f.setBold(True)
        f.setPointSize(f.pointSize() + 1)
        t.setFont(f)
        lay.addWidget(t)
        if callable(title):                     # texts that depend on the chip
            t.setText("")
            self.upd.append(lambda: t.setText(title(self.cfg)))
        if intro:
            i = QLabel(intro if isinstance(intro, str) else "")
            i.setWordWrap(True)
            i.setStyleSheet("color: #aab2bd;")
            lay.addWidget(i)
            if callable(intro):
                self.upd.append(lambda: i.setText(intro(self.cfg)))
        self.grid = QGridLayout()
        self.grid.setColumnStretch(0, 1)
        self.grid.setHorizontalSpacing(10)
        self.grid.setVerticalSpacing(5)
        lay.addLayout(self.grid)
        lay.addStretch(1)
        self.row = 0

    @property
    def cfg(self):
        return self.win.cfg

    def _row(self, label, w, en=None, vis=None):
        lab = QLabel(label if isinstance(label, str) else "")
        self.grid.addWidget(lab, self.row, 0)
        self.grid.addWidget(w, self.row, 1, Qt.AlignRight)
        self.row += 1
        if callable(label):
            self.upd.append(lambda: lab.setText(label(self.cfg)))
        if en is not None:
            self.upd.append(lambda: (w.setEnabled(bool(en(self.cfg))),
                                     lab.setEnabled(bool(en(self.cfg)))))
        if vis is not None:
            self.upd.append(lambda: (w.setVisible(bool(vis(self.cfg))),
                                     lab.setVisible(bool(vis(self.cfg)))))
        return lab

    def combo(self, label, d, key, opts, en=None, get=None, conv=None, tip=None, put=None,
              vis=None):
        """opts: [(value, text)] or cfg -> [(value, text)]; d: cfg -> dict."""
        w = QComboBox()
        w.setFixedWidth(field_w())
        if tip:
            w.setToolTip(tip)
        state = {"opts": None}

        def fill():
            o = opts(self.cfg) if callable(opts) else opts
            if o != state["opts"]:
                w.blockSignals(True)
                w.clear()
                for v, t in o:
                    w.addItem(t, v)
                w.blockSignals(False)
                state["opts"] = o
            v = get(self.cfg) if get else d(self.cfg)[key]
            i = w.findData(v)
            w.blockSignals(True)
            w.setCurrentIndex(max(0, i))
            w.blockSignals(False)

        def changed(_i):
            v = w.currentData()
            if put:
                put(self.cfg, v)
            else:
                d(self.cfg)[key] = conv(v) if conv else v
            self.win.changed()
        w.currentIndexChanged.connect(changed)
        self.upd.append(fill)
        self._row(label, w, en, vis)
        return w

    def edit_combo(self, label, d, key, values, suffix, en=None, vis=None):
        """An editable combo for a number (baud rates, frequencies)."""
        w = QComboBox()
        w.setEditable(True)
        w.setFixedWidth(field_w())
        w.setInsertPolicy(QComboBox.NoInsert)
        for v in values:
            w.addItem(f"{v}{suffix}", v)

        def fill():
            v = d(self.cfg)[key]
            w.blockSignals(True)
            i = w.findData(v)
            if i >= 0:
                w.setCurrentIndex(i)
            else:
                w.setEditText(f"{v}{suffix}")
            w.blockSignals(False)

        def done():
            t = w.currentText().replace(suffix.strip(), "").replace(" ", "").replace("_", "")
            try:
                v = int(float(t.lower().replace("k", "e3").replace("m", "e6")))
            except ValueError:
                fill()
                return
            if v > 0 and v != d(self.cfg)[key]:
                d(self.cfg)[key] = v
                self.win.changed()
            else:
                fill()
        w.activated.connect(lambda _i: done())
        w.lineEdit().editingFinished.connect(done)
        self.upd.append(fill)
        self._row(label, w, en, vis)
        return w

    def text(self, label, d, key, en=None, vis=None, maxlen=None):
        """A line of text (USB strings)."""
        w = QLineEdit()
        w.setFixedWidth(field_w())
        if maxlen:
            w.setMaxLength(maxlen)

        def fill():
            if not w.hasFocus():
                w.setText(d(self.cfg)[key])

        def done():
            v = w.text().strip()
            if v != d(self.cfg)[key]:
                d(self.cfg)[key] = v
                self.win.changed()
        w.editingFinished.connect(done)
        self.upd.append(fill)
        self._row(label, w, en, vis)
        return w

    def spin(self, label, d, key, lo, hi, suffix="", en=None, get=None, put=None, hexa=False,
             group=False, vis=None):
        w = QSpinBox()
        w.setFixedWidth(field_w())
        w.setRange(lo, 65535 if callable(hi) else hi)
        w.setKeyboardTracking(False)           # a value when typing is done, not per digit
        w.setGroupSeparatorShown(group)
        if suffix:
            w.setSuffix(suffix)
        if hexa:
            w.setDisplayIntegerBase(16)
            w.setPrefix("0x")

        def fill():
            w.blockSignals(True)
            w.setMaximum(hi(self.cfg) if callable(hi) else hi)
            w.setValue(int(get(self.cfg) if get else d(self.cfg)[key]))
            w.blockSignals(False)

        def changed(v):
            if put:
                put(self.cfg, v)
            else:
                d(self.cfg)[key] = v
            self.win.changed()
        w.valueChanged.connect(changed)
        self.upd.append(fill)
        self._row(label, w, en, vis)
        return w

    def check(self, text, d, key, en=None, get=None, put=None, tip=None, vis=None):
        w = QCheckBox(text if isinstance(text, str) else "")
        if callable(text):
            self.upd.append(lambda: w.setText(text(self.cfg)))
        if vis is not None:
            self.upd.append(lambda: w.setVisible(bool(vis(self.cfg))))
        if tip:
            w.setToolTip(tip)

        def fill():
            w.blockSignals(True)
            w.setChecked(bool(get(self.cfg) if get else d(self.cfg)[key]))
            w.blockSignals(False)

        def changed(v):
            if put:
                put(self.cfg, bool(v))
            else:
                d(self.cfg)[key] = bool(v)
            self.win.changed()
        w.toggled.connect(changed)
        self.upd.append(fill)
        self.grid.addWidget(w, self.row, 0, 1, 2)
        self.row += 1
        if en is not None:
            self.upd.append(lambda: w.setEnabled(bool(en(self.cfg))))
        return w

    def info(self, fn):
        lab = QLabel()
        lab.setWordWrap(True)
        lab.setTextFormat(Qt.RichText)
        lab.setStyleSheet("color: #8fd3ff; padding-top: 4px;")
        self.grid.addWidget(lab, self.row, 0, 1, 2)
        self.row += 1
        self.upd.append(lambda: lab.setText(fn(self.cfg)))
        return lab

    def buttons(self, *btns):
        self.grid.addLayout(ui.button_row(*btns), self.row, 0, 1, 2)
        self.row += 1

    def section(self, text, vis=None):
        lab = QLabel(text)
        lab.setStyleSheet("color: #aab2bd; padding-top: 6px; font-weight: bold;")
        self.grid.addWidget(lab, self.row, 0, 1, 2)
        self.row += 1
        if vis is not None:
            self.upd.append(lambda: lab.setVisible(bool(vis(self.cfg))))

    def refresh(self):
        for u in self.upd:
            u()


def _wrap(page):
    sa = QScrollArea()
    sa.setWidget(page)
    sa.setWidgetResizable(True)
    sa.setFrameShape(QFrame.NoFrame)
    return sa


# ── the window ───────────────────────────────────────────────────────────────
PAGES = (("pin", "Pin", None), ("system", "System", "#a0a0a0"), ("fuses", "Fuses", "clock"),
         ("uart", "UART", "uart"), ("uart1", "UART1", "uart"),
         ("spi", "SPI", "spi"), ("spi1", "SPI1", "spi"), ("i2c", "I2C", "i2c"),
         ("i2c1", "I2C1", "i2c"), ("timer0", "Timer0", "timer"),
         ("timer1", "Timer1", "timer"), ("timer2", "Timer2", "timer"),
         ("timer3", "Timer3", "timer"), ("timer4", "Timer4", "timer"),
         ("adc", "ADC", "analog"), ("comparator", "Comparator", "analog"),
         ("usb", "USB", "usb"), ("timebase", "Time base", "#90a4ae"), ("ssd1306", "OLED", "#80cbc4"), ("nrf24", "nRF24L01", "#ce93d8"), ("hd44780", "LCD", "#ffcc80"), ("ds18b20", "DS18B20", "#ef9a9a"), ("rtc_clock", "RTC", "#a5d6a7"), ("w25q", "SPI flash", "#b0bec5"), ("example", "Examples", "#fff59d"),
         ("code", "Code preview", None))
PB_PAGES = ("uart1", "spi1", "i2c1", "timer3", "timer4")      # only on the ATmega328PB


def page_shown(cfg, key):
    """The chip has the part of the page."""
    fam = cg.family(cfg)
    if fam == "u4" and key in ("uart1", "timer3", "timer4"):
        return True                             # the 32U4: USART1 only, Timer3 and Timer4
    if key in PB_PAGES:
        return cg.is_pb(cfg)
    if key == "uart":
        return fam not in ("x5", "u4")
    if key == "usb":
        return fam == "u4"
    if key == "timer2":
        return fam == "m328"
    if key == "adc":
        return cg.has_adc(cfg)
    return True


class CodeGenWindow(QWidget):
    cg = cg                                     # the code generator module
    PAGES = PAGES

    @staticmethod
    def page_shown(cfg, key):
        return page_shown(cfg, key)

    def __init__(self, main, settings):
        super().__init__(None, Qt.Window)
        self.main = main
        self.s = settings
        self.cfg = self.cg.default_config()
        self.path = None
        self.sel = None
        self.setWindowTitle("SimpleAVR - Code Generator")
        if main is not None:
            self.setWindowIcon(main.windowIcon())
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        top = QHBoxLayout()
        top.addWidget(QLabel("Target"))
        self.target = QComboBox()
        self.target.setFixedWidth(field_w())
        self.target.currentIndexChanged.connect(self._target_changed)
        top.addWidget(self.target)
        top.addSpacing(16)
        self.dev_info = QLabel()
        top.addWidget(self.dev_info)
        top.addSpacing(16)
        self.clock = QLabel()
        self.clock.setStyleSheet("color: #aab2bd;")
        top.addWidget(self.clock)
        top.addStretch(1)
        lay.addLayout(top)

        split = QSplitter(Qt.Horizontal)
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        self.view = PinView(mod=self.cg)
        self.view.clicked.connect(self._pin_menu)
        self.view.selected.connect(self._pin_select)
        ll.addWidget(self.view, 1)
        self.legend = Legend()
        ll.addWidget(self.legend)
        split.addWidget(left)

        right = QWidget()
        rl = QHBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        self.nav = QListWidget()          # width: _fit_nav()
        self.stack = QStackedWidget()
        self.pages = {}
        for key, text, _ in self.PAGES:
            QListWidgetItem(text, self.nav)
        self._build_pages()
        self.nav.currentRowChanged.connect(self._nav_changed)
        rl.addWidget(self.nav)
        rl.addWidget(self.stack, 1)
        split.addWidget(right)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        self.split = split
        lay.addWidget(split, 1)

        self.msgs = QLabel()
        self.msgs.setWordWrap(True)
        self.msgs.setTextFormat(Qt.RichText)
        lay.addWidget(self.msgs)
        bottom = QHBoxLayout()
        self.status = QLabel()
        self.status.setStyleSheet("color: #aab2bd;")
        bottom.addWidget(self.status, 1)
        self.b_gen = ui.fixed_button("Generate", self.generate_code, None,
                                     "Write the C files into the project folder and add them "
                                     "to the project")
        self.b_close = ui.fixed_button("Close", self.close)
        bottom.addWidget(self.b_gen)
        bottom.addWidget(self.b_close)
        lay.addLayout(bottom)

        self.preview_timer = QTimer(self)
        self.preview_timer.setSingleShot(True)
        self.preview_timer.setInterval(200)
        self.preview_timer.timeout.connect(self._update_preview)
        g = settings.get("codegen_geometry")
        ok = False
        if g:
            try:
                ok = self.restoreGeometry(bytes.fromhex(g))
            except ValueError:
                ok = False
        if not ok:
            self.resize(1360, 820)
        self.nav.setCurrentRow(1)
        self._fill_targets()
        self._sized = False                     # _make_room() at the first show
        self._save_timer = QTimer(self)         # every change is saved, soon after it
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(300)
        self._save_timer.timeout.connect(self.save_config)

    @property
    def f_cpu(self):
        return int(self.cfg["system"]["f_cpu"] or 16_000_000)

    def project_f_cpu(self):
        prj = self.main.project if self.main is not None else None
        return prj.f_cpu(self.main.cfg()) if prj is not None else None

    # ── project ──
    def load_project(self):
        """Settings of the main window's project (saved ones or defaults)."""
        prj = self.main.project if self.main is not None else None
        if prj is None:
            return
        self.save_config()
        self.path = self.cg.config_path(prj.path)
        board = (self.main._pstate().get("boot") or {}).get("board", "")
        device = prj.device.lower()
        if device == "atmega328p":
            target = "nano" if "Nano" in board else "uno" if "Uno" in board else "dip28"
        elif device == "atmega32u4":
            target = "leonardo" if "Leonardo" in board or "Micro" in board else "u4qfp"
        else:
            target = (self.cg.targets_for(device) or [("dip28", "")])[0][0]
        fresh = not os.path.exists(self.path)
        self.cfg = self.cg.default_config(target) if fresh else self.cg.load_config(self.path, target)
        if self.cg.device_of(self.cfg["target"]) != self.cg.device_of(target):
            self.cfg = self.cg.default_config(target)    # the project's chip was changed
            fresh = True
        if fresh or self.cfg["system"]["f_cpu"] is None:
            f = prj.f_cpu(self.main.cfg())          # new: the project's clock
            self.cfg["system"]["f_cpu"] = f
            self.cfg["fuses"] = self.cg.fuse_defaults(self.cfg["target"], f)
            self.cg.set_clock_source(self.cfg, self.cfg["fuses"]["clock"])
        self.sel = None
        self.setWindowTitle("SimpleAVR - Code Generator")
        self._fill_targets()
        self.refresh()

    def _fill_targets(self):
        """The target list and the pages of the configuration's chip."""
        dev = self.cg.device_of(self.cfg["target"])
        self.target.blockSignals(True)
        self.target.clear()
        for v, t in self.cg.targets_for(dev):
            self.target.addItem(t, v)
        self.target.blockSignals(False)
        for i, (key, _, _) in enumerate(self.PAGES):
            self.nav.item(i).setHidden(not self.page_shown(self.cfg, key))
        self.legend.set_entries(self.cg.LEGEND_USB if self.cg.is_u4(self.cfg) else self.cg.LEGEND)
        if self.nav.currentItem() is not None and self.nav.currentItem().isHidden():
            self.nav.setCurrentRow(1)
        d = self.main.device() if hasattr(self.main, "device") else None
        ok = d is not None and d.name.lower() == dev
        self.dev_info.setText(self.cg.device_text(dev, d.flash_size if ok else None,
                                             d.sram_size if ok else None,
                                             d.eeprom_size if ok else None) +
                              ("    Assembler project: .S files" if self.lang() == "asm"
                               else ""))

    def project_changed(self):
        """The main window opened another project or reloaded this one."""
        prj = self.main.project
        if prj is None:
            return
        if self.path != self.cg.config_path(prj.path) or \
                self.cg.device_of(self.cfg["target"]) != prj.device.lower():
            self.load_project()
        else:
            self._fill_targets()                    # the language may have changed
            self.refresh()
            self._update_preview()

    def lang(self):
        """'asm' in an assembler project (.S files), else 'c'."""
        prj = self.main.project if self.main is not None else None
        return getattr(prj, "lang", "c") if prj is not None else "c"

    def ext(self):
        return ".S" if self.lang() == "asm" else ".c"

    def save_config(self):
        if self.path:
            try:
                self.cg.save_config(self.path, self.cfg)
            except OSError as e:
                self.status.setText(f"Cannot save the settings: {e}")

    def closeEvent(self, e):
        self._save_timer.stop()
        self.s["codegen_geometry"] = bytes(self.saveGeometry()).hex()
        self.save_config()
        super().closeEvent(e)

    def shutdown(self):
        self.s["codegen_geometry"] = bytes(self.saveGeometry()).hex()
        self.save_config()
        self.close()

    def _fit_nav(self):
        """The page list as wide as its longest name (bold ones included), with room
        for the vertical scroll bar of a low window."""
        self.nav.ensurePolished()
        self.nav.setFixedWidth(self.nav.sizeHintForColumn(0) + 2 * self.nav.frameWidth()
                               + self.nav.verticalScrollBar().sizeHint().width() + 4)

    def _fit_fields(self):
        """All fields and drop-downs of the pages get one width, the widest entry of any
        drop-down (the font, the arrow and the padding are known once the window is
        shown), so that every selected text is fully visible and the fields stay equal."""
        global _FIELD_MIN
        fields = [w for w in self.findChildren(QWidget)
                  if w.minimumWidth() == w.maximumWidth() and w.minimumWidth() in _FIELD_SEEN]
        if not fields:
            return
        need = 0
        for w in fields:
            if isinstance(w, QComboBox):
                w.ensurePolished()
                fm = w.fontMetrics()
                widest = max([fm.horizontalAdvance(w.itemText(i)) for i in range(w.count())]
                             or [0])
                need = max(need, w.style().sizeFromContents(
                    QStyle.CT_ComboBox, QStyleOptionComboBox(),
                    QSize(widest, fm.height()), w).width() + 4)
        if need > max(_FIELD_SEEN):
            _FIELD_MIN = need
            new = field_w()
            for w in fields:
                w.setFixedWidth(new)
            _FIELD_SEEN.intersection_update({new})
            _FIELD_SEEN.add(new)

    def showEvent(self, e):
        super().showEvent(e)
        if not self._sized:                     # now the layouts know their sizes
            self._sized = True
            self.ensurePolished()
            self._fit_fields()
            self._make_room()

    def _make_room(self):
        """The right side wide enough for the page list and a page with its fields (they
        grow with the font); the window too, as far as the screen allows."""
        self._fit_nav()
        pages = [self.stack.widget(i) for i in range(self.stack.count())]
        page = max(p.widget().minimumSizeHint().width() for p in pages
                   if isinstance(p, QScrollArea) and p.widget() is not None)
        page += self.stack.style().pixelMetric(QStyle.PM_ScrollBarExtent) + 8
        right = self.nav.width() + page + self.split.handleWidth()
        left = max(self.split.widget(0).minimumSizeHint().width(), 700)
        screen = QApplication.primaryScreen().availableGeometry().width()
        width = min(left + right + 40, screen - 20)
        if self.width() < width:
            self.resize(width, self.height())
        self.split.setSizes([max(left, self.width() - right), right])

    # ── state ──
    def changed(self):
        self.refresh()

    def refresh(self):
        self._save_timer.start()                # restarts: one write after a burst of changes
        self.target.blockSignals(True)
        self.target.setCurrentIndex(self.target.findData(self.cfg["target"]))
        self.target.blockSignals(False)
        pf = self.project_f_cpu()
        self.clock.setText(f"System clock {self.cg.fmt_hz(self.f_cpu)}" + (
            f"  (the project's F_CPU is {self.cg.fmt_hz(pf)}: Generate sets it)"
            if pf is not None and pf != self.f_cpu else ""))
        self.view.sel = self.sel
        self.view.set_config(self.cfg)
        for p in self.pages.values():
            if isinstance(p, Page):
                p.refresh()
        self._pin_page_refresh()
        for i, (key, text, col) in enumerate(self.PAGES):
            it = self.nav.item(i)
            if col is None:
                it.setIcon(QIcon())
                continue
            on = key in ("system", "fuses") or self.cg.used(self.cfg, key)
            c = self.cg.KIND_COLORS.get(col, col)
            it.setIcon(QIcon(swatch(c if on else "#2b3038", 10)))
            f = it.font()
            f.setBold(on and key not in ("system", "fuses"))
            it.setFont(f)
        self._fit_nav()
        if self._sized:
            self._fit_fields()                  # drop-downs may have got longer entries
        issues = self.cg.check(self.cfg, self.f_cpu)
        html = []
        for lv, t in issues:
            col = ui.COLOR_ERROR if lv == "error" else ui.COLOR_WARNING
            html.append(f"<span style='color:{col}'>{'Error' if lv == 'error' else 'Note'}: "
                        f"{t}</span>")
        self.msgs.setText("<br>".join(html))
        self.msgs.setVisible(bool(html))
        self.b_gen.setEnabled(self.path is not None and
                              not any(lv == "error" for lv, _ in issues))
        if self.stack.currentWidget() is self.pages["code"]:
            self.preview_timer.start()

    def _target_changed(self, _i):
        t = self.target.currentData()
        if t == self.cfg["target"]:
            return
        self.cfg["target"] = t
        pins = self.cfg["pins"]
        if t in self.cg.XTAL_BOARDS:
            pins["PB6"]["func"], pins["PB7"]["func"] = "xtal1", "xtal2"
            self.cfg["timer2"]["async"] = False
        if self.sel and self.sel not in self.cg.target_pins(t):
            self.sel = None
        self.refresh()

    def _nav_changed(self, row):
        self.stack.setCurrentIndex(row)
        if self.PAGES[row][0] == "code":
            self._update_preview()

    # ── pins ──
    def _pin_select(self, pin):
        """A click on the pin itself: it is selected and the Pin page shows its options."""
        if pin != self.sel:
            self._pin_name_changed()
            self.pin_name.clearFocus()
        self.sel = pin
        self.view.sel = pin
        self.view.update()
        self._pin_page_refresh()
        self._show_page("pin")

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
        head = m.addAction(f"{pin}" + (f"  ({self.cg.board_name(tg, pin)})" if self.cg.is_board(tg) else
                                       f"  (pin {self.cg.pin_number(tg, pin)})"))
        head.setEnabled(False)
        m.addSeparator()
        entries = []
        for fid in self.cg.pin_functions(tg, pin):
            if fid == "gpio_in":
                entries += [("gpio_in", False, None, "GPIO input"),
                            ("gpio_in", True, None, "GPIO input, pull-up")]
            elif fid == "gpio_out":
                entries += [("gpio_out", None, 0, "GPIO output"),
                            ("gpio_out", None, 1, "GPIO output, starts high")]
            else:
                entries.append((fid, None, None, self.cg.func_text(self.cfg, fid)))
        last_kind = None
        for fid, pull, level, text in entries:
            kind = "gpio" if fid.startswith("gpio") else "unused" if fid == "unused" else "per"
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
        changed = self.cg.assign(self.cfg, pin, fid)
        if pull is not None:
            self.cfg["pins"][pin]["pull"] = pull
        if level is not None:
            self.cfg["pins"][pin]["level"] = level
        others = sorted(changed - {pin})
        self.status.setText(f"{pin}: {self.cg.func_text(self.cfg, fid)}" +
                            (f"; also changed: {', '.join(others)}" if others else ""))
        self.refresh()

    def _show_page(self, key):
        self.nav.setCurrentRow([k for k, _, _ in self.PAGES].index(key))

    # ── pages ──
    def _build_pages(self):
        for key, text, _ in self.PAGES:
            w = getattr(self, f"_page_{key}")()
            self.pages[key] = w
            self.stack.addWidget(_wrap(w) if isinstance(w, Page) or key == "pin" else w)

    def _page_timebase(self):
        """The time base of the drivers (millis()): the same page for every target."""
        cgm = self.cg
        samd = ssd.drvlib.kind(cgm) == "samd"
        intro = ("timebase.c / timebase.h: millis() counts milliseconds. The drivers (LCD, "
                 "OLED, radio, sensors, flash) never wait with delay loops: they note a time "
                 "and look at millis() in their xxx_task() function, which main.c calls in "
                 "its loop. Made as soon as a driver is on; main.c calls timebase_init() "
                 "(it enables the interrupts).")
        p = Page(self, "Time base (millis)", intro)
        d = lambda c: c["timebase"]                                         # noqa: E731
        if not samd:
            def opts(c):
                cs = tbm.candidates(cgm, c)
                return [("auto", "Automatic: the best free timer")] + \
                    [(x["id"], x["text"] + ("" if x["free"] else ", in use")) for x in cs]
            p.combo("Timer", d, "timer", opts)

        def info(c):
            if samd:
                return ("The 1 ms SysTick of system_init() (System page) counts the time; "
                        "millis() is system_millis().")
            u = tbm.choose(cgm, c)
            return ("1 ms from the compare interrupt of " + (u["text"] if u else "no timer: none is free") +
                    ". A 16 bit timer (or TCB) counts exactly 1 ms; the 8 bit Timer0 of the small chips "
                    "counts the nearest tick below it and adds the rest up. Do not use that timer "
                    "elsewhere.")
        p.info(info)
        return p

    def _bus_combo(self, p, d, key, kinds, on):
        """The bus choice of a driver page: the first master of the kind, or a named one."""
        cgm = self.cg
        want = lambda c: [(i, t) for i, k, t in ssd.buses(cgm, c) if k in kinds]   # noqa: E731
        p.combo("Bus", d, "bus", lambda c: [("", "The first " + "/".join(k.upper() for k in kinds) + " master")] +
                want(c) + ([(c[key]["bus"], c[key]["bus"].upper() + " (not in use)")]
                           if c[key]["bus"] and c[key]["bus"] not in [i for i, _ in want(c)] else []), en=on)

    def _page_hd44780(self):
        """The HD44780 character LCD driver: the same page for every target."""
        intro = ("lcd.c / lcd.h: a driver for HD44780 character displays, either through a "
                 "PCF8574 I2C backpack or on 4 data pins. For the parallel mode give pins the "
                 "function 'GPIO output' with the labels below (R/W to GND). main.c calls "
                 "lcd_init() after system_init() and lcd_task() in the main loop; the text goes into a "
                 "queue and the time base times the display's pauses, nothing waits.")
        p = Page(self, "HD44780 character LCD", intro)
        d = lambda c: c["hd44780"]                                          # noqa: E731
        on = lambda c: c["hd44780"]["on"]                                   # noqa: E731
        i2c = lambda c: on(c) and c["hd44780"]["mode"] == "i2c"             # noqa: E731
        par = lambda c: on(c) and c["hd44780"]["mode"] == "parallel"        # noqa: E731
        p.check("Make the LCD driver", d, "on")
        p.combo("Connection", d, "mode", [("i2c", "I2C (PCF8574 backpack)"),
                                          ("parallel", "4 bit, on GPIO pins")], en=on)
        self._bus_combo(p, d, "hd44780", ("i2c",), i2c)
        p.combo("Address (I2C)", d, "address", [(a, f"0x{a:02X}") for a in
                                                list(range(0x20, 0x28)) + list(range(0x38, 0x40))], en=i2c)
        p.combo("Size", d, "size", list(hd.SIZES), en=on)
        p.check("5x10 dot font (16 x 1 displays)", d, "font", en=on)
        p.check("Backlight on after init", d, "backlight", en=on)
        p.spin("Queue (characters waiting)", d, "queue", 8, 255, en=on)
        for key, name, must in hd.PINS:
            p.text("Label of " + name + ("" if must else " (empty: none)"), d, key, en=par, maxlen=24)

        def info(c):
            if not on(c):
                return ""
            t = ("lcd_puts() / lcd_putc() write text ('\\n' next line, '\\r' line start), "
                 "lcd_goto(col, row) moves, lcd_print_int(), lcd_create_char() makes 8 own "
                 "characters. ")
            t += ("The PCF8574 pins: P0 RS, P1 RW, P2 E, P3 backlight, P4..P7 D4..D7." if c["hd44780"]["mode"] == "i2c"
                  else "The display is not read, so R/W must be tied to GND.")
            if c["system"]["f_cpu"] and getattr(self.cg, "__name__", "").endswith("samd"):
                t += " The 3.3 V pins need a 3.3 V display or a level shifter."
            return t
        p.info(info)
        return p

    def _page_ds18b20(self):
        """The DS18B20 1-Wire temperature sensor driver: the same page for every target."""
        intro = ("ds18b20.c / ds18b20.h: a driver for DS18B20 sensors on a 1-Wire line made by "
                 "software on one pin. Give the pin the function 'GPIO input' with the label "
                 "below (4.7 kOhm pull-up to VCC). main.c calls ds18b20_init() after system_init().")
        p = Page(self, "DS18B20 temperature sensor", intro)
        d = lambda c: c["ds18b20"]                                          # noqa: E731
        on = lambda c: c["ds18b20"]["on"]                                   # noqa: E731
        p.check("Make the DS18B20 driver", d, "on")
        p.text("Label of the 1-Wire pin", d, "label", en=on, maxlen=24)
        p.combo("Resolution", d, "res", [(9, "9 bit (0.5 C, 94 ms)"), (10, "10 bit (0.25 C, 188 ms)"),
                                         (11, "11 bit (0.125 C, 375 ms)"), (12, "12 bit (0.0625 C, 750 ms)")], en=on)
        p.info(lambda c: "" if not on(c) else
               "ds18b20_measure(&t) starts, waits and reads one sensor (skip ROM); the value is "
               "in 1/16 C, DS18B20_C10(t) gives 0.1 C and DS18B20_C100(t) 0.01 C. With several "
               "sensors on the line ds18b20_search() lists the ROM codes, ds18b20_start(NULL), "
               "ds18b20_done() and ds18b20_read(rom, &t) read each one. Interrupts are off for "
               "each bit (about 70 us).")
        return p

    def _page_rtc_clock(self):
        """The DS3231 / DS1307 real-time clock driver: the same page for every target."""
        intro = ("rtc.c / rtc.h: a driver for the DS3231 and DS1307 real-time clocks on an I2C "
                 "master of these settings (address 0x68). main.c calls rtc_init() after "
                 "system_init().")
        p = Page(self, "DS3231 / DS1307 real-time clock", intro)
        d = lambda c: c["rtc_clock"]                                        # noqa: E731
        on = lambda c: c["rtc_clock"]["on"]                                 # noqa: E731
        p.check("Make the RTC driver", d, "on")
        self._bus_combo(p, d, "rtc_clock", ("i2c",), on)
        p.combo("Chip", d, "chip", list(rtc.CHIPS), en=on)
        p.combo("Square wave output", d, "sqw", list(rtc.SQW), en=on)
        p.check("24 hour mode", d, "h24", en=on)
        p.info(lambda c: "" if not on(c) else
               "rtc_get(&t) / rtc_set(&t) use struct rtc_time (year, month, day, hour, minute, "
               "second); rtc_lost_power() tells that the time is not valid (oscillator stopped), "
               "rtc_weekday() gives 0..6. " +
               ("DS3231: rtc_temperature(), two daily alarms and the aging offset." if c["rtc_clock"]["chip"] == "ds3231"
                else "DS1307: rtc_ram_read() / rtc_ram_write() for its 56 bytes of RAM (battery backed)."))
        return p

    def _page_example(self):
        """The example programs (OLED clock, radio ping-pong): the same page for every target."""
        intro = ("example.c / example.h: a ready-made program on top of the drivers. The OLED "
                 "clock needs the OLED driver (and shows the time of the RTC driver, if it is "
                 "on, else a software clock from the build time). The ping-pong needs the "
                 "nRF24L01 driver on two boards: generate board A and board B. main.c calls "
                 "example_init() and example_task().")
        p = Page(self, "Examples", intro)
        d = lambda c: c["example"]                                          # noqa: E731
        on = lambda c: c["example"]["on"]                                   # noqa: E731
        clock = lambda c: on(c) and c["example"]["which"] == "clock"        # noqa: E731
        pong = lambda c: on(c) and c["example"]["which"] == "pingpong"      # noqa: E731
        p.check("Make the example", d, "on")
        p.combo("Example", d, "which", list(exm.WHICH), en=on)
        p.combo("Clock style", d, "style", list(exm.STYLES), en=clock)
        p.combo("Board", d, "role", list(exm.ROLES), en=pong)
        p.spin("Ping interval (ms)", d, "interval", 20, 10000, en=pong)

        def info(c):
            if not on(c):
                return ""
            if c["example"]["which"] == "clock":
                return ("Needs the OLED driver with the frame buffer. With the RTC driver on the "
                        "time comes from the chip (and is set to the build time when the chip "
                        "lost its power), else it is counted with millis() from the build time.")
            return ("Board A sends a counter every interval and counts the answers, lost "
                    "packets and the round-trip time; board B sends it back (it uses the TX and "
                    "RX address of the radio page swapped). Generate once with each board "
                    "setting. The results show on the OLED or LCD, and are in example_sent, "
                    "example_received and example_lost.")
        p.info(info)
        return p

    def _page_w25q(self):
        """The W25Qxx SPI flash driver: the same page for every target."""
        intro = ("w25q.c / w25q.h: a driver for W25Qxx serial flash memories on an SPI master "
                 "of these settings (SCK, MOSI, MISO). Give a pin the function 'GPIO output' "
                 "with the label of CS. main.c calls w25q_init() after system_init().")
        p = Page(self, "W25Qxx SPI flash", intro)
        d = lambda c: c["w25q"]                                             # noqa: E731
        on = lambda c: c["w25q"]["on"]                                      # noqa: E731
        p.check("Make the W25Qxx driver", d, "on")
        self._bus_combo(p, d, "w25q", ("spi",), on)
        p.combo("Size", d, "size", list(w25.SIZES), en=on)
        p.text("Label of CS", d, "cs", en=on, maxlen=24)
        p.text("Label of WP (output, empty: not wired)", d, "wp", en=on, maxlen=24)
        p.text("Label of HOLD / RESET (output, empty: not wired)", d, "hold", en=on, maxlen=24)
        p.info(lambda c: "" if not on(c) else
               "w25q_read() reads any length; w25q_write() programs across 256 byte pages "
               "(the cells must be erased: bits only go from 1 to 0); w25q_erase_sector() "
               "(4 KB), w25q_erase_block() (64 KB) and w25q_erase_chip() erase and wait. "
               "w25q_sleep() / w25q_wake() save power; w25q_unique_id() reads the 64 bit ID. "
               "Chips above 16 MB are put in the 4-byte address mode.")
        return p

    def _page_nrf24(self):
        """The nRF24L01 radio driver: the same page for every target."""
        cgm = self.cg
        intro = ("nrf24.c / nrf24.h: a driver for the nRF24L01 / nRF24L01+ 2.4 GHz radio on "
                 "an SPI master of these settings (SCK, MOSI, MISO). Give two pins the "
                 "function 'GPIO output' with the labels of CE and CSN; IRQ (a 'GPIO input') "
                 "is optional. main.c calls nrf24_init() after system_init().")
        p = Page(self, "nRF24L01 radio", intro)
        d = lambda c: c["nrf24"]                                            # noqa: E731
        on = lambda c: c["nrf24"]["on"]                                     # noqa: E731
        ack = lambda c: on(c) and c["nrf24"]["autoack"]                     # noqa: E731
        fixed = lambda c: on(c) and not c["nrf24"]["dynamic"]               # noqa: E731
        p.check("Make the nRF24L01 driver", d, "on")
        p.combo("SPI", d, "bus", lambda c: [("", "The first SPI master")] +
                [(i, t) for i, _, t in nrf.buses(cgm, c)] +
                ([(c["nrf24"]["bus"], c["nrf24"]["bus"].upper() + " (not in use)")]
                 if c["nrf24"]["bus"] and c["nrf24"]["bus"] not in
                 [i for i, _, _ in nrf.buses(cgm, c)] else []), en=on)
        p.spin("Channel (2400 + channel MHz)", d, "channel", 0, 125, en=on)
        p.combo("Data rate", d, "rate", list(nrf.RATES), en=on)
        p.combo("Output power", d, "power", list(nrf.POWERS), en=on)
        p.combo("Address width", d, "aw", [(3, "3 bytes"), (4, "4 bytes"), (5, "5 bytes")],
                en=on)
        p.text("TX address (hex, as written)", d, "tx_addr", en=on, maxlen=12)
        p.text("RX address, pipe 1 (hex)", d, "rx_addr", en=on, maxlen=12)
        p.check("Auto acknowledge and retries", d, "autoack", en=on)
        p.spin("Retries", d, "retries", 0, 15, en=ack)
        p.combo("Retry delay", d, "retry_delay", [(v, f"{v} us") for v in nrf.RETRY_DELAYS],
                en=ack)
        p.combo("CRC", d, "crc", [(1, "1 byte"), (2, "2 bytes")], en=on)
        p.check("Dynamic packet length (1..32 bytes)", d, "dynamic", en=on)
        p.spin("Packet length (fixed)", d, "payload", 1, 32, en=fixed)
        p.text("Label of CE", d, "ce", en=on, maxlen=24)
        p.text("Label of CSN", d, "csn", en=on, maxlen=24)
        p.text("Label of IRQ (input, empty: none)", d, "irq", en=on, maxlen=24)

        def info(c):
            if not on(c):
                return ""
            b = nrf.bus(cgm, c)
            t = ("No SPI master yet: give the SPI its pins." if b is None else
                 f"On {b.upper()}.") + " nrf24_send() sends one packet to the TX address and " \
                "waits for the acknowledge; nrf24_listen() receives on the RX address (pipe " \
                "1) and the TX address (pipe 0); nrf24_available() / nrf24_read() take the " \
                "packets. The other radio needs the same channel, rate, CRC, address width " \
                "and length mode, its TX and RX addresses the other way round."
            if getattr(self, "lang", None) and self.lang() == "asm":
                t += " Assembler projects do not get the driver (C only)."
            return t
        p.info(info)
        return p

    def _page_ssd1306(self):
        """The SSD1306 OLED driver: the same page for every target."""
        cgm = self.cg

        def intro(c):
            return ("ssd1306.c / ssd1306.h: a driver for SSD1306 OLED displays on " +
                    ssd._bus_text(cgm) + " that these settings already make. For SPI give a "
                    "pin the function 'GPIO output' with the label of D/C (and CS, RES if the "
                    "display has them). main.c calls ssd1306_init() after system_init().")
        p = Page(self, "SSD1306 OLED display", intro)
        d = lambda c: c["ssd1306"]                                          # noqa: E731
        on = lambda c: c["ssd1306"]["on"]                                   # noqa: E731
        spi = lambda c: on(c) and (ssd.bus(cgm, c) or ("", ""))[1] == "spi"  # noqa: E731
        i2c = lambda c: on(c) and (ssd.bus(cgm, c) or ("", "i2c"))[1] == "i2c"  # noqa: E731
        p.check("Make the SSD1306 driver", d, "on")
        p.combo("Bus", d, "bus", lambda c: [("", "The first I2C / SPI master")] +
                [(i, t) for i, _, t in ssd.buses(cgm, c)] +
                ([(c["ssd1306"]["bus"], c["ssd1306"]["bus"].upper() + " (not in use)")]
                 if c["ssd1306"]["bus"] and c["ssd1306"]["bus"] not in
                 [i for i, _, _ in ssd.buses(cgm, c)] else []), en=on)
        p.combo("Address (I2C)", d, "address", [(0x3C, "0x3C (8 bit 0x78)"),
                                                (0x3D, "0x3D (8 bit 0x7A)")], en=i2c)
        p.combo("Size", d, "size", list(ssd.SIZES), en=on)
        p.spin("Column offset (-1: as the size)", d, "offset", -1, 127, en=on)
        p.check("Frame buffer in RAM (graphics; width x height / 8 bytes)", d, "buffer", en=on)
        p.combo("Supply of the panel", d, "vcc", [("internal", "Internal charge pump"),
                                                  ("external", "External VCC (7..15 V)")],
                en=on)
        p.spin("Contrast", d, "contrast", 0, 255, en=on)
        p.check("Turned by 180 degrees", d, "flip", en=on)
        p.text("Label of D/C (SPI)", d, "dc", en=spi, maxlen=24)
        p.text("Label of CS (SPI, empty: none)", d, "cs", en=spi, maxlen=24)
        p.text("Label of RES (empty: none)", d, "res", en=on, maxlen=24)

        def info(c):
            if not on(c):
                return ""
            t = []
            b = ssd.bus(cgm, c)
            if b is None:
                t.append("No bus yet: give the I2C or SPI its pins.")
            else:
                t.append(f"On {b[0].upper()} ({'I2C' if b[1] == 'i2c' else 'SPI'}).")
            w, h = ssd.size(c)
            nb = ssd.buffer_bytes(c)
            t.append(f"{w} x {h} pixels, text {w // 6} x {h // 8} characters" +
                     (f", buffer {nb} bytes of RAM: draw, then ssd1306_update()." if nb else
                      ": text goes straight to the display, no graphics."))
            if getattr(self, "lang", None) and self.lang() == "asm":
                t.append("Assembler projects do not get the driver (C only).")
            return " ".join(t)
        p.info(info)
        return p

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
        self.pin_func.setFixedWidth(field_w())
        self.pin_func.activated.connect(lambda _i: self._pin_func_changed())
        self.pin_name = QLineEdit()
        self.pin_name.setFixedWidth(field_w())
        self.pin_name.setPlaceholderText("e.g. LED")
        self.pin_name.setToolTip("A C name: gpio.h gets NAME_high(), NAME_low(), NAME_toggle(), "
                                 "NAME_read(); ADC channels ADC_CH_NAME")
        self.pin_name.editingFinished.connect(self._pin_name_changed)
        self.pin_level = QComboBox()
        self.pin_level.setFixedWidth(field_w())
        self.pin_level.addItem("Low", 0)
        self.pin_level.addItem("High", 1)
        self.pin_level.activated.connect(lambda _i: self._pin_opt("level",
                                                                   self.pin_level.currentData()))
        self.pin_sense = QComboBox()
        self.pin_sense.setFixedWidth(field_w())
        for v, t, _ in self.cg.SENSES:
            self.pin_sense.addItem(t, v)
        self.pin_sense.activated.connect(lambda _i: self._pin_opt("sense",
                                                                   self.pin_sense.currentData()))
        self.pin_pull = QCheckBox("Internal pull-up")
        self.pin_pull.toggled.connect(lambda v: self._pin_opt("pull", bool(v)))
        self.pin_pcint = QCheckBox("Pin-change interrupt (PCINT)")
        self.pin_pcint.toggled.connect(lambda v: self._pin_opt("pcint", bool(v)))
        self.pin_rows = []
        for r, (lab, wid) in enumerate((("Function", self.pin_func), ("Name", self.pin_name),
                                        ("Output starts", self.pin_level),
                                        ("Interrupt on", self.pin_sense))):
            l = QLabel(lab)
            g.addWidget(l, r, 0)
            g.addWidget(wid, r, 1, Qt.AlignRight)
            self.pin_rows.append((l, wid))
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
        on = pin is not None and pin in self.cg.target_pins(self.cfg["target"])
        for l, wid in self.pin_rows:
            l.setVisible(on)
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
        self.pin_title.setText(f"{pin}" + (f" - {self.cg.BOARDS[tg][0]} {self.cg.board_name(tg, pin, '?')}"
                                           if self.cg.is_board(tg) else
                                           f" - pin {self.cg.pin_number(tg, pin)}"))
        self.pin_alt.setText(self.cg.pin_alt(tg, pin))
        self.pin_func.blockSignals(True)
        self.pin_func.clear()
        for fid in self.cg.pin_functions(tg, pin):
            self.pin_func.addItem(QIcon(swatch(func_color(fid))), self.cg.func_text(self.cfg, fid),
                                  fid)
        self.pin_func.setCurrentIndex(max(0, self.pin_func.findData(f)))
        self.pin_func.setEnabled(True)
        self.pin_func.blockSignals(False)
        if not self.pin_name.hasFocus():
            self.pin_name.setText(pc["label"])
        name_ok = f not in ("unused", "reset", "xtal1", "xtal2", "extclk", "tosc1", "tosc2")
        self.pin_name.setEnabled(name_ok)
        self.pin_level.setCurrentIndex(int(pc["level"]))
        self.pin_sense.setCurrentIndex(max(0, self.pin_sense.findData(pc["sense"])))
        per = self.cg.FUNCS[f][3]
        tiny = self.cg.is_tiny(self.cfg)
        pull_ok = f in ("gpio_in", "int0", "int1", "int2", "int3", "int6", "t0", "t1", "t3",
                        "t4", "icp1", "icp3",
                        "icp4", "uart_rx", "uart1_rx") or \
            (f.endswith("_miso") and (tiny or self.cfg[per]["role"] == "master"))
        pc_ok = f == "gpio_in" and self.cg.pcint_info(self.cfg, pin) is not None
        for wid, val, vis in ((self.pin_pull, pc["pull"], pull_ok),
                              (self.pin_pcint, pc["pcint"], pc_ok)):
            wid.blockSignals(True)
            wid.setChecked(bool(val))
            wid.setEnabled(vis)
            wid.blockSignals(False)
        self.pin_rows[2][0].setEnabled(f == "gpio_out")
        self.pin_level.setEnabled(f == "gpio_out")
        exint = f in ("int0", "int1", "int2", "int3", "int6")
        self.pin_rows[3][0].setEnabled(exint)
        self.pin_sense.setEnabled(exint)
        notes = []
        if pin in self.cg.board_notes(tg):
            notes.append(f"{self.cg.BOARDS[tg][0]}: {self.cg.board_notes(tg)[pin]}.")
        if f in ("gpio_in", "gpio_out"):
            nm = pc["label"].strip() or self.cg.default_name(tg, pin)
            notes.append(f"gpio.h: {nm}_read()" + (f", {nm}_high(), {nm}_low(), "
                                                    f"{nm}_toggle()" if f == "gpio_out" else ""))
        if f.startswith("adc"):
            notes.append(f"adc.h: ADC_CH_{(pc['label'].strip() or f).upper()}")
        if f == "gpio_in" and self.cg.pcint_info(self.cfg, pin) is None:
            notes.append(f"No pin-change interrupt at {pin} on the {self.cg.device_name(self.cfg)}.")
        if pin == self.cg.reset_pin(self.cfg):
            notes.append("A GPIO here sets the RSTDISBL fuse (Fuses tab). Once it is written, "
                         "the chip can no longer be programmed by ISP (only high-voltage "
                         "programming) and has no reset pin.")
        self.pin_note.setText("\n".join(notes))

    def _pin_func_changed(self):
        if self.sel:
            self._set_pin(self.sel, self.pin_func.currentData())

    def _pin_name_changed(self):
        if self.sel and self.cfg["pins"][self.sel]["label"] != self.pin_name.text().strip():
            self.cfg["pins"][self.sel]["label"] = self.pin_name.text().strip()
            self.refresh()

    def _pin_opt(self, key, value):
        if self.sel:
            self.cfg["pins"][self.sel][key] = value
            self.refresh()

    def _use(self, per):
        """get / put of a page's 'Use' check box."""
        def get(c):
            return self.cg.used(c, per)

        def put(c, on):
            changed, busy = self.cg.switch(c, per, on)
            msg = []
            if changed:
                msg.append("pins: " + ", ".join(sorted(changed)))
            if busy:
                msg.append("busy, not taken: " + ", ".join(busy))
            self.status.setText(f"{per.upper() if len(per) < 6 else per.capitalize()} "
                                f"{'on' if on else 'off'}" + (" - " + "; ".join(msg) if msg else ""))
        return get, put

    def _page_system(self):
        p = Page(self, "System", "system.c / system.h: system_init() sets up every part; clock, "
                 "brown-out, sleep, watchdog and the system control registers.")
        d = lambda c: c["system"]
        p.section("Clock")
        def put_clock(c, v):
            c["system"]["f_cpu"] = v
            if c["fuses"]["clock"] in self.cg.CRYSTAL + ("ext",):
                self.cg._no_ckdiv8(c)
        p.spin("System clock (F_CPU)", d, "f_cpu", 1000, 32_000_000, " Hz", group=True,
               put=put_clock)

        def clock_hint(c):
            f = c["system"]["f_cpu"]
            want, txt = self.cg.fuse_clock(c)
            src = dict(self.cg.clock_sources(c)).get(c["fuses"]["clock"], "")
            out = []
            if f > 8_000_000:
                bad = c["fuses"]["clock"] in ("rc8", "rc4", "rc128")
                x5 = self.cg.family(c) == "x5"
                out.append((f"<span style='color:{ui.COLOR_WARNING}'>" if bad else "<span>") +
                           "Above 8 MHz only " + ("the PLL (16 MHz), " if x5 else "") +
                           "an external crystal or an external clock can be used (the "
                           "internal oscillator gives 8 MHz).</span>")
            out.append(f"Clock source (Fuses): {src}; oscillator "
                       f"{self.cg.fmt_hz(self.cg.oscillator(c))}" +
                       (f", the fuses give {self.cg.fmt_hz(want)}" if want is not None else "") + ".")
            pf = self.project_f_cpu()
            if pf is not None and pf != f:
                out.append(f"The project's F_CPU is {self.cg.fmt_hz(pf)}; Generate sets it to "
                           f"{self.cg.fmt_hz(f)}.")
            return "<br>".join(out)
        p.info(clock_hint)
        p.combo("Clock prescaler (CLKPR)", d, "clkpr",
                lambda c: [("fuse", "As the fuses set it (CKDIV8)")] +
                [(str(k), f"Oscillator / {k}" + (f" = {self.cg.fmt_hz(self.cg.oscillator(c) / k)}"
                                                 if c["system"]["clkpr"] != "fuse" else ""))
                 for k in self.cg.CLKPR_DIVS],
                tip="system_init() writes CLKPR; the system clock above is the divided clock")
        rc = lambda c: c["fuses"]["clock"] in ("rc8", "rc4", "pll")      # noqa: E731
        p.check("Calibrate the internal oscillator (OSCCAL)", d, "osccal", en=rc)
        p.spin("OSCCAL value", d, "osccal_val", 0, 255,
               en=lambda c: c["system"]["osccal"] and rc(c))
        p.section("Brown-out and sleep")
        p.combo("Brown-out level (fuse)", lambda c: c["fuses"], "bod",
                lambda c: list(self.cg.bod_levels(c)))
        p.combo("Sleep function", d, "sleep", self.cg.sleep_modes,
                tip="system_sleep() sleeps in this mode until an interrupt wakes the chip")
        p.check("Brown-out detection off while sleeping (BODS)", d, "bods",
                en=lambda c: c["system"]["sleep"] != "none",
                vis=lambda c: self.cg.family(c) not in ("2313", "u4"))
        p.section("Watchdog")
        p.combo("Watchdog", d, "wdt", [("off", "Off"), ("reset", "Reset"),
                                       ("int", "Interrupt"),
                                       ("int_reset", "Interrupt, then reset")])
        p.combo("Watchdog timeout", d, "wdt_timeout", list(self.cg.WDT_TIMEOUTS),
                en=lambda c: c["system"]["wdt"] != "off")
        p.section("Control")
        p.check("Switch off the clocks of unused parts (PRR)", d, "prr",
                vis=lambda c: bool(self.cg.prr_map(c)))
        p.check("Pull-ups on the unused pins", d, "unused_pullup",
                tip="Unused pins should not float; the internal pull-up gives them a level")
        p.check("All pull-ups off (PUD in MCUCR)", d, "pud")
        p.check("debugWIRE data register: send bytes to the debugger (DWDR)", d, "dwdr",
                tip="system_dw_write() / system_dw_puts(); only while debugWIRE is on",
                vis=lambda c: self.cg.family(c) not in ("2313", "u4"))
        p.check("Interrupts on at the end of system_init() (sei)", d, "sei")
        p.check("Write main.c / main.S (calls system_init(); its user code stays)", d, "main",
                tip="main.S in an assembler project. A main file that was not generated is "
                "kept as .bak")
        p.info(lambda c: "Files: board.h, " + ", ".join(
            f"{m}{self.ext()}/.h" for m in ["system"] + self.cg.modules(c, self.lang())) + (
            f", main{self.ext()}" if c["system"]["main"] else ""))
        return p

    def _page_fuses(self):
        p = Page(self, "Fuses", "LOW, HIGH and EXTENDED fuse bytes. They are written with the "
                 "programmer chosen in 'Program with' (ISP; a bootloader cannot change "
                 "fuses). board.h gets them as BOARD_FUSE_LOW / HIGH / EXTENDED.")
        d = lambda c: c["fuses"]

        def put_clock(c, v):
            ch = self.cg.set_clock_source(c, v)
            if ch:
                self.status.setText(f"Clock source: {dict(self.cg.clock_sources(c)).get(v, v)}; pins: "
                                    f"{', '.join(sorted(ch))}")
        p.section("Clock")
        p.combo("Clock source", d, "clock", self.cg.clock_sources, put=put_clock,
                en=lambda c: c["target"] not in self.cg.XTAL_BOARDS,
                tip="ATmega328P: low power crystal up to 16 MHz, full swing up to 20 MHz "
                    "(above 10 MHz the chip needs more than 2.7 V, 20 MHz a 5 V supply); "
                    "ATmega328PB and the ATtinies: one crystal oscillator up to 20 MHz. A "
                    "crystal takes XTAL1 / XTAL2, an external clock XTAL1. ATtiny25/45/85: "
                    "the PLL gives 16 MHz from the internal RC.")
        p.combo("Start-up time", d, "sut", list(self.cg.SUTS))
        p.check("Divide the clock by 8 (CKDIV8)", d, "ckdiv8")
        p.check(lambda c: f"Clock output on {self.cg.CKOUT_PIN[self.cg.family(c)]} (CKOUT)", d, "ckout")
        p.check("Clock failure detection: internal 1 MHz when the crystal stops (CFD)", d,
                "cfd", en=lambda c: c["fuses"]["clock"] in self.cg.CRYSTAL + ("ext",),
                tip="ATmega328PB; system.c gets the CFD interrupt", vis=self.cg.is_pb)
        mega = lambda c: not self.cg.is_tiny(c)                  # noqa: E731
        p.section("Brown-out, boot, reset")
        p.combo("Brown-out level", d, "bod", lambda c: list(self.cg.bod_levels(c)))
        p.combo("Boot section", d, "bootsz", list(self.cg.BOOTSZ), vis=mega)
        p.check("Start at the boot section (BOOTRST)", d, "bootrst", vis=mega)
        p.check("Self-programming (SELFPRGEN: SPM from the application)", d, "selfprgen",
                vis=self.cg.is_tiny)
        p.check("Keep the EEPROM at a chip erase (EESAVE)", d, "eesave")
        p.check("Watchdog always on (WDTON)", d, "wdton")
        has_rst = lambda c: self.cg.reset_pin(c) is not None     # noqa: E731  (not the 32U4)
        p.check("debugWIRE on (DWEN)", d, "dwen", vis=has_rst)
        u4 = self.cg.is_u4
        p.check("JTAG on (JTAGEN; takes PF4..PF7 until system_init() sets JTD)", d, "jtagen",
                vis=u4)
        p.check("On-chip debugging over JTAG (OCDEN)", d, "ocden", vis=u4,
                en=lambda c: c["fuses"]["jtagen"])
        p.check("Start at the boot section when HWB (PE2) is low at reset (HWBE)", d, "hwbe",
                vis=u4)

        def put_rst(c, on):
            self.cg.assign(c, self.cg.reset_pin(c), "gpio_in" if on else "reset")
        p.check(lambda c: f"Reset pin off, {self.cg.reset_pin(c)} is a GPIO (RSTDISBL)", d, None,
                get=lambda c: has_rst(c) and c["pins"][self.cg.reset_pin(c)]["func"] != "reset",
                put=put_rst,
                vis=has_rst)
        p.check("ISP programming on (SPIEN; ISP cannot change it)", d, None,
                get=lambda c: True, put=lambda c, v: None, en=lambda c: False)

        def info(c):
            lo, hi, ex = self.cg.fuse_bytes(c)
            want, txt = self.cg.fuse_clock(c)
            return (f"<span style='font-size:11pt'><b>LOW 0x{lo:02X} &nbsp; HIGH 0x{hi:02X} "
                    f"&nbsp; EXTENDED 0x{ex:02X}</b></span><br>Clock: {txt}" +
                    (f" = {self.cg.fmt_hz(want)}" if want is not None else
                     f", oscillator {self.cg.fmt_hz(self.cg.oscillator(c))}"))
        p.info(info)
        p.buttons(ui.fixed_button("Read from chip", self._read_fuses, None,
                                  "Read the fuses with the programmer and show them here"),
                  ui.fixed_button("Write to chip", self._write_fuses, None,
                                  "Write these fuse bytes with the programmer"))
        return p

    def _fuse_order(self):
        """The device's fuse registers: [(name, offset)] or None."""
        dev = self.main.device() if self.main is not None else None
        if dev is None or not dev.fuses:
            QMessageBox.information(self, "Fuses", "No fuse description for this device "
                                    "(install its device pack).")
            return None
        if ((self.main._pstate().get("boot") or {}).get("kind")) == "bootloader":
            QMessageBox.information(self, "Fuses", "A bootloader cannot read or write fuses. "
                                    "Choose a programmer (ISP) in 'Program with' on the "
                                    "toolbar.")
            return None
        return [(r.name.upper(), r.offset) for r in dev.fuses]

    def _write_fuses(self):
        order = self._fuse_order()
        if order is None:
            return
        lo, hi, ex = self.cg.fuse_bytes(self.cfg)
        byname = {"LOW": lo, "HIGH": hi, "EXTENDED": ex}
        vals = [0xFF] * (max(o for _, o in order) + 1)
        for name, off in order:
            vals[off] = byname.get(name, 0xFF)
        warn = []
        rp = self.cg.reset_pin(self.cfg)
        if rp is not None and self.cfg["pins"][rp]["func"] != "reset":
            warn.append("RSTDISBL: the reset pin goes off and ISP programming stops working "
                        "(only high-voltage programming can undo it).")
        if self.cfg["fuses"]["dwen"]:
            warn.append("DWEN: debugWIRE takes the reset pin; ISP works again only after "
                        "debugWIRE is switched off.")
        if self.cfg["fuses"]["clock"] in self.cg.CRYSTAL + ("ext",):
            warn.append("The clock source needs a crystal / clock at XTAL1; without one the "
                        "chip stops answering.")
        text = (f"Write the fuses LOW 0x{lo:02X}, HIGH 0x{hi:02X}, EXTENDED 0x{ex:02X} with "
                "the programmer of 'Program with'?")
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
            byname = {n: vals[o] for n, o in order if o < len(vals)}
            f, rstdisbl, note = self.cg.fuses_from_bytes(byname.get("LOW", 0xFF),
                                                    byname.get("HIGH", 0xFF),
                                                    byname.get("EXTENDED", 0xFF),
                                                    self.cg.is_pb(self.cfg), self.cg.family(self.cfg))
            self.cfg["fuses"].update(f)
            self.cfg["system"]["clkpr"] = "fuse"
            self.cg.set_clock_source(self.cfg, f["clock"])
            rp = self.cg.reset_pin(self.cfg)
            cur = self.cfg["pins"][rp]["func"] if rp is not None else "reset"
            if rstdisbl and cur == "reset" and rp is not None:
                self.cg.assign(self.cfg, rp, "gpio_in")
            elif not rstdisbl and cur != "reset":
                self.cg.assign(self.cfg, rp, "reset")
            want, _ = self.cg.fuse_clock(self.cfg)
            if want is not None:
                self.cfg["system"]["f_cpu"] = want
            self.status.setText("Fuses read: " + "  ".join(f"{n} 0x{v:02X}"
                                                           for n, v in byname.items()) +
                                (f". {note}" if note else ""))
            self.refresh()
        self.main.read_fuses(got)

    def _uart_page(self, per):
        k = "0" if per == "uart" else "1"
        pre = per
        xck = "xck" if per == "uart" else "xck1"
        nm = "UART" if per == "uart" else "UART1"

        def intro(c):
            fp = lambda f: self.cg.func_pin(c, f)            # noqa: E731
            usart = "USART" if self.cg.is_tiny(c) else f"USART{k}"
            t = (f"{per}.c / {per}.h ({usart}): RXD at {fp(pre + '_rx')}, TXD at "
                 f"{fp(pre + '_tx')}" +
                 (f" (on the {self.cg.BOARDS[c['target']][0]} also the USB serial)"
                  if c["target"] in self.cg.XTAL_BOARDS else
                  " (Leonardo D0, D1: Serial1; the USB serial is on the USB page)"
                  if c["target"] == "leonardo" else ""))
            if self.cg.has_func(c, xck):
                t += f". As SPI master: XCK at {fp(xck)} is SCK, TXD MOSI, RXD MISO."
            else:
                t += ". This USART has no SPI master mode."
            return t
        p = Page(self, nm, intro)
        d = lambda c: c[per]
        g, s = self._use(per)
        p.check(f"Use the {nm} (takes its pins)", d, None, get=g, put=s)
        on = lambda c: self.cg.used(c, per)
        asy = lambda c: on(c) and not self.cg.mspim(c, per)
        spi = lambda c: on(c) and self.cg.mspim(c, per)
        has_spi = lambda c: self.cg.has_func(c, xck)
        p.combo("Mode", d, "mode", [("async", "Asynchronous (UART)"),
                                    ("mspim", "SPI master (MSPIM)")], en=on, vis=has_spi,
                put=lambda c, v: self._report(f"{nm} mode", *self.cg.set_uart_mode(c, per, v)))
        p.section("Asynchronous")
        p.edit_combo("Baud rate", d, "baud", self.cg.BAUDS, "", en=asy)
        p.combo("Data bits", d, "bits", [(b, str(b)) for b in (5, 6, 7, 8)], en=asy)
        p.combo("Parity", d, "parity", [("none", "None"), ("even", "Even"), ("odd", "Odd")],
                en=asy)
        p.combo("Stop bits", d, "stop", [(1, "1"), (2, "2")], en=asy)
        sizes = [(n, f"{n} bytes") for n in (8, 16, 32, 64, 128, 256)]
        rx = lambda c: asy(c) and f"{pre}_rx" in self.cg.funcs_of(c, per)
        tx = lambda c: asy(c) and f"{pre}_tx" in self.cg.funcs_of(c, per)
        p.check("Receive with interrupt into a buffer", d, "rx_irq", en=rx)
        p.combo("Receive buffer", d, "rx_buf", sizes, en=lambda c: rx(c) and c[per]["rx_irq"])
        p.check("Send from a buffer with interrupt", d, "tx_irq", en=tx)
        p.combo("Send buffer", d, "tx_buf", sizes, en=lambda c: tx(c) and c[per]["tx_irq"])
        p.check("printf() / scanf() through this UART (stdio)", d, "stdio", en=tx)
        p.section("SPI master (MSPIM)", vis=has_spi)
        p.combo("SPI mode", d, "spi_mode", [(0, "0 (CPOL 0, CPHA 0)"), (1, "1 (CPOL 0, CPHA 1)"),
                                            (2, "2 (CPOL 1, CPHA 0)"), (3, "3 (CPOL 1, CPHA 1)")],
                en=spi, vis=has_spi)
        p.combo("Bit order", d, "spi_order", [("msb", "MSB first"), ("lsb", "LSB first")],
                en=spi, vis=has_spi)
        p.edit_combo("SCK frequency", d, "spi_freq",
                     (100000, 250000, 500000, 1000000, 2000000, 4000000, 8000000), "", en=spi,
                     vis=has_spi)

        def info(c):
            if not on(c):
                return ""
            ub = "UBRR" if self.cg.is_tiny(c) else f"UBRR{k}"
            if self.cg.mspim(c, per):
                ubrr, real = self.cg.mspim_divider(self.f_cpu, c[per]["spi_freq"])
                return (f"{ub} = {ubrr}: SCK {self.cg.fmt_hz(real)}. {per}_spi_transfer(), "
                        f"{per}_spi_transfer_buf(); chip selects are GPIO outputs.")
            ubrr, u2x, err = self.cg.uart_divider(self.f_cpu, c[per]["baud"])
            return (f"{ub} = {ubrr}{', U2X' if u2x else ''}: "
                    f"{self.f_cpu / ((8 if u2x else 16) * (ubrr + 1)):.0f} baud, "
                    f"error {err:+.2f} %")
        p.info(info)
        return p

    def _page_uart(self):
        return self._uart_page("uart")

    def _page_uart1(self):
        return self._uart_page("uart1")

    def _spi_page(self, per):
        nm = per.upper()

        def intro(c):
            fp = lambda x: self.cg.func_pin(c, f"{per}_{x}")     # noqa: E731
            if self.cg.is_tiny(c):
                return (f"{per}.c / {per}.h on the USI (three-wire mode): USCK {fp('sck')}, "
                        f"DO {fp('mosi')} (MOSI as master), DI {fp('miso')} (MISO as master). "
                        "No SS: chip selects are GPIO outputs with a name; the master's clock "
                        "comes from a software loop. The USI does SPI or I2C, not both.")
            return (f"{per}.c / {per}.h: SCK {fp('sck')}, MOSI {fp('mosi')}, MISO "
                    f"{fp('miso')}, SS {fp('ss')}. More chip selects: GPIO outputs with a name.")
        p = Page(self, lambda c: "SPI (USI)" if self.cg.is_tiny(c) else nm, intro)
        d = lambda c: c[per]
        g, s = self._use(per)
        p.check(lambda c: f"Use the {nm} (takes USCK, DO, DI)" if self.cg.is_tiny(c) else
                f"Use the {nm} (takes SCK, MOSI, MISO, SS)", d, None, get=g, put=s)
        on = lambda c: self.cg.used(c, per)
        mega = lambda c: not self.cg.is_tiny(c)
        p.combo("Role", d, "role", [("master", "Master"), ("slave", "Slave")], en=on)
        p.combo("Mode", d, "mode", [(0, "0 (CPOL 0, CPHA 0)"), (1, "1 (CPOL 0, CPHA 1)"),
                                    (2, "2 (CPOL 1, CPHA 0)"), (3, "3 (CPOL 1, CPHA 1)")], en=on)
        p.combo("Bit order", d, "order", [("msb", "MSB first"), ("lsb", "LSB first")], en=on,
                tip="The USI shifts MSB first; LSB first turns the bytes around in software")
        p.combo("Clock", d, "div",
                lambda c: [(k, f"{self.cg.fmt_hz(self.f_cpu / k)} (clock / {k})")
                           for k in sorted(self.cg.SPI_DIVS)],
                en=lambda c: on(c) and c[per]["role"] == "master", vis=mega)
        p.check("Interrupt when a transfer is complete", d, "irq",
                en=lambda c: on(c) and c[per]["role"] == "master", vis=mega)
        p.info(lambda c: "" if not on(c) else
               (f"Master: {per}_transfer(), {per}_transfer_buf()" +
                ("." if self.cg.is_tiny(c) else f", {per}_select() / {per}_deselect() when SS is "
                 "assigned.") if c[per]["role"] == "master" else
                f"Slave: the interrupt gets each byte; {per}_slave_next is the next one to "
                "send."))
        return p

    def _page_spi(self):
        return self._spi_page("spi")

    def _page_spi1(self):
        return self._spi_page("spi1")

    def _i2c_page(self, per):
        nm = per.upper()
        k = per[3:]

        def intro(c):
            sda, scl = self.cg.func_pin(c, "sda" + k), self.cg.func_pin(c, "scl" + k)
            if self.cg.is_tiny(c):
                return (f"{per}.c / {per}.h on the USI (two-wire mode): SDA {sda}, SCL {scl}. "
                        "Master only, the clock comes from software; external pull-ups are "
                        "needed. The USI does SPI or I2C, not both.")
            return f"{per}.c / {per}.h: SDA {sda}, SCL {scl}" + \
                (" (Nano A4, A5)." if c["target"] == "nano" else
                 " (Uno A4, A5 and SDA, SCL at the digital header)." if c["target"] == "uno"
                 else
                 " (Leonardo D2, D3 and SDA, SCL at the digital header)."
                 if c["target"] == "leonardo" else ".")
        p = Page(self, lambda c: "I2C (USI)" if self.cg.is_tiny(c) else f"{nm} (TWI{k})", intro)
        d = lambda c: c[per]
        g, s = self._use(per)
        p.check(f"Use the {nm} (takes SDA and SCL)", d, None, get=g, put=s)
        on = lambda c: self.cg.used(c, per)
        master = lambda c: on(c) and c[per]["role"] == "master"
        slave = lambda c: on(c) and c[per]["role"] == "slave"
        mega = lambda c: not self.cg.is_tiny(c)
        p.combo("Role", d, "role", lambda c: [("master", "Master")] +
                ([] if self.cg.is_tiny(c) else [("slave", "Slave")]), en=on)
        p.edit_combo("SCL frequency", d, "freq", (10000, 50000, 100000, 400000), "",
                     en=master)
        p.check("Time-out when the bus hangs", d, "timeout", en=master)
        p.check("Internal pull-ups (weak; 4.7 kOhm outside is better)", d, "pullups", en=on,
                vis=mega)
        p.spin("Own address", d, "address", 1, 0x77, en=slave, hexa=True, vis=mega)
        p.check("Answer the general call (address 0)", d, "gcall", en=slave, vis=mega)
        p.combo("Buffer", d, "buf", [(n, f"{n} bytes") for n in (8, 16, 32, 64)], en=slave,
                vis=mega)

        def info(c):
            if not master(c):
                return "" if not on(c) else f"Slave: {per}_rx[] / {per}_rx_count after a " \
                                            f"write, {per}_tx[] for reads."
            if self.cg.is_tiny(c):
                lo, hi, real = self.cg.usi_i2c_delays(self.f_cpu, c[per]["freq"])
                return (f"SCL about {self.cg.fmt_hz(real)} (delays {lo} / {hi} cycles); "
                        "i2c_start(), i2c_write(), i2c_read(), i2c_stop() and the whole "
                        "transfers as on the TWI.")
            r = self.cg.twi_divider(self.f_cpu, c[per]["freq"])
            if r is None:
                return "This frequency cannot be reached."
            return f"TWBR{k} = {r[0]}, prescaler {4 ** r[1]}: SCL {self.cg.fmt_hz(r[2])}"
        p.info(info)
        return p

    def _page_i2c(self):
        return self._i2c_page("i2c")

    def _page_i2c1(self):
        return self._i2c_page("i2c1")

    def _timer_page(self, n):
        desc = {0: "8 bit. OC0A PD6, OC0B PD5, clock input T0 PD4.",
                1: "16 bit. OC1A PB1, OC1B PB2, input capture ICP1 PB0, clock input T1 PD5.",
                2: "8 bit, can run from a 32.768 kHz crystal at TOSC1 / TOSC2. OC2A PB3, "
                   "OC2B PD3.",
                3: "16 bit (ATmega328PB). OC3A PD0, OC3B PD2, input capture ICP3 PE2, clock "
                   "input T3 PE3.",
                4: "16 bit (ATmega328PB). OC4A PD1, OC4B PD2, input capture ICP4 PE0, clock "
                   "input T4 PE1."}[n]

        def intro(c):
            fp = lambda f: self.cg.func_pin(c, f)                # noqa: E731
            kind = self.cg.tkind(c, n)
            if kind == "u4t4":
                return ("timer.c / timer.h. 10 bit (0 to 1023), TOP in OCR4C, prescaler 1 to "
                        "16384, clock from the system or the PLL (48 / 64 MHz). OC4A PC7 "
                        "(/OC4A PC6), OC4B PB6 (/OC4B PB5), OC4D PD7 (/OC4D PD6); the inverted "
                        "outputs only in PWM with 'OC4x and /OC4x', optionally with dead time. "
                        "Not made: the PWM6 modes and the fault protection.")
            if self.cg.is_u4(c):
                return (f"timer.c / timer.h. {'8' if n == 0 else '16'} bit. " +
                        ", ".join(f"{f.upper()} {fp(f)}" for f in
                                  (f"oc{n}a", f"oc{n}b", f"oc{n}c", f"icp{n}", f"t{n}")
                                  if self.cg.has_func(c, f)) + "." +
                        (" Timer3 has only the OC3A pin; OCR3B / OCR3C give interrupts."
                         if n == 3 else ""))
            if not self.cg.is_tiny(c):
                return f"timer.c / timer.h. {desc}"
            if kind == "x5t1":
                return ("timer.c / timer.h. 8 bit, TOP in OCR1C, prescaler 1 to 16384, clock "
                        "from the system or the 64 MHz PLL. OC1A PB1 (/OC1A PB0), OC1B PB4 "
                        "(/OC1B PB3); the inverted outputs only in PWM mode.")
            if kind == "t16":
                return (f"timer.c / timer.h. 16 bit. OC1A {fp('oc1a')}, OC1B {fp('oc1b')}, "
                        f"input capture ICP1 {fp('icp1')}, clock input T1 {fp('t1')}.")
            return (f"timer.c / timer.h. 8 bit. OC0A {fp('oc0a')}, OC0B {fp('oc0b')}, clock "
                    f"input T0 {fp('t0')}.")
        p = Page(self, f"Timer{n}", intro)
        key = f"timer{n}"
        d = lambda c: c[key]
        g, s = self._use(key)
        p.check(f"Use Timer{n}", d, None, get=g, put=s)
        on = lambda c: self.cg.used(c, key)
        cap = lambda c: self.cg.has_capture(c, n)
        x5 = lambda c: self.cg.tkind(c, n) == "x5t1"
        u4t4 = lambda c: self.cg.tkind(c, n) == "u4t4"           # noqa: E731
        has = lambda ch: lambda c: ch in self.cg.timer_channels(c, n)   # noqa: E731
        p.combo("Mode", d, "mode", lambda c: self.cg.timer_modes(n, c), en=on)
        if n == 2:
            p.combo("Clock source", d, "async", [(False, "System clock"),
                                                 (True, "32.768 kHz crystal (TOSC)")],
                    en=lambda c: on(c) and c["target"] not in self.cg.XTAL_BOARDS)
        if n == 1:
            p.combo("Clock source", d, "pll", [(False, "System clock"),
                                               (True, "PLL, 64 MHz (PCK)")],
                    en=on, vis=x5, get=lambda c: bool(c[key].get("pll")))
        if n == 4:
            p.combo("Clock source", d, "pll", list(self.cg.T4U4_PLL), en=on, vis=u4t4,
                    get=lambda c: c[key].get("pll") if c[key].get("pll") in (48, 64) else 0,
                    tip="The PLL is shared with the USB; 64 MHz runs it at 96 MHz and the "
                        "USB divides by 2")
        p.combo("Prescaler", d, "clock",
                lambda c: [(v, t) for v, t, _ in self.cg.timer_clocks(n, c)], en=on,
                put=lambda c, v: self._report(f"Timer{n}", *self.cg.set_timer_clock(c, n, v)))
        if self.cg.is16(n):
            p.combo("Input capture", d, None,
                    lambda c: [("off", "Off"), (f"icp{n}", f"Pin ICP{n} "
                                                         f"({self.cg.func_pin(c, f'icp{n}')})")] +
                    ([("comparator", "Analog comparator")] if n == 1 else []),
                    get=lambda c: self.cg.capture_source(c, n), en=on, vis=cap,
                    put=lambda c, v: self._report("Input capture",
                                                  *self.cg.set_capture_source(c, v, n)))

        def top_label(c):
            src = self.cg.timer_top(c, n)[1]
            return {"ocra": f"TOP (OCR{n}A)", "icr": f"TOP (ICR{n})",
                    "ocrc": f"TOP (OCR{n}C)"}.get(src, "TOP (fixed)")

        def put_top(c, v):
            c[key]["top"] = v
        mx = lambda c: self.cg.timer_max(n, c)                   # noqa: E731
        p.spin(top_label, d, "top", 1, mx, get=lambda c: self.cg.timer_top(c, n)[0], put=put_top,
               en=lambda c: on(c) and self.cg.timer_top(c, n)[1] != "fixed")
        p.spin(f"Compare A (OCR{n}A)", d, "oca", 0, mx,
               en=lambda c: on(c) and self.cg.timer_top(c, n)[1] != "ocra")
        p.spin(f"Compare B (OCR{n}B)", d, "ocb", 0, mx, en=on)
        if n == 1:
            p.spin("Compare C (OCR1C)", d, "occ", 0, mx, en=on, vis=has("c"))
        if n == 4:
            p.spin("Compare D (OCR4D)", d, "ocd", 0, mx, en=on, vis=has("d"))

        def out_label(ch):
            def f(c):
                pins = [self.cg.func_pin(c, f"oc{n}{ch}")] + \
                    ([f"/OC{n}{ch.upper()} {self.cg.func_pin(c, f'oc{n}{ch}_n')}"]
                     if self.cg.has_func(c, f"oc{n}{ch}_n") else [])
                return f"Output OC{n}{ch.upper()} ({', '.join(pins)})"
            return f
        for ch in ("a", "b", "c", "d"):
            if (ch == "c" and n != 1) or (ch == "d" and n != 4):
                continue
            pin_assigned = (lambda ch: lambda c: on(c) and self.cg.timer_out_used(c, n, ch))(ch)
            p.combo(out_label(ch), d, f"out_{ch}",
                    (lambda ch: lambda c: [(v, self.cg.OUT_MODES[v][0].replace(
                        "OC1x and the inverted /OC1x", f"OC{n}x and /OC{n}x"))
                                           for v in self.cg.out_options(c, n, ch)])(ch),
                    get=(lambda ch: lambda c: self.cg.out_mode(c, n, ch))(ch), en=pin_assigned,
                    tip="Assign the pin in the drawing to use the output",
                    vis=None if ch in ("a", "b") else has(ch))
        if n == 4:
            p.spin("Dead time (OC4x and /OC4x)", d, "dt", 0, 15, " clocks", vis=u4t4,
                   en=lambda c: on(c) and any(
                       self.cg.timer_out_used(c, n, ch) and self.cg.out_mode(c, n, ch) == "comp"
                       for ch in ("a", "b", "d")))
        p.section("Interrupts")
        p.check("Overflow", d, "irq_ovf", en=on)
        p.check("Compare match A", d, "irq_a", en=on)
        p.check("Compare match B", d, "irq_b", en=on)
        if n == 1:
            p.check("Compare match C", d, "irq_c", en=on, vis=has("c"),
                    get=lambda c: bool(c[key].get("irq_c")))
        if n == 4:
            p.check("Compare match D", d, "irq_d", en=on, vis=has("d"),
                    get=lambda c: bool(c[key].get("irq_d")))
        if self.cg.is16(n):
            p.check(f"Input capture (ICP{n}" + (" or the comparator)" if n == 1 else ")"), d,
                    "irq_capt", en=lambda c: on(c) and self.cg.timer_top(c, n)[1] != "icr", vis=cap)
            p.combo("Capture edge", d, "capt_edge", [("rising", "Rising"),
                                                     ("falling", "Falling")], en=on, vis=cap)
            p.check("Capture noise canceler (4 samples)", d, "capt_noise", en=on, vis=cap)
        p.check(f"Tick counter: timer{n}_ticks() counts the cycles", d, "ticks", en=on)
        p.check(f"Start in timer{n}_init()", d, "start", en=on)
        # wanted frequency -> prescaler and TOP
        fit = QWidget()
        fl = QHBoxLayout(fit)
        fl.setContentsMargins(0, 0, 0, 0)
        fl.setSpacing(4)
        hz = QDoubleSpinBox()
        hz.setDecimals(3)
        hz.setRange(0.001, 10_000_000)
        hz.setValue(1000)
        hz.setSuffix(" Hz")
        b = ui.fixed_button("Fit", lambda: self._fit_timer(n, hz.value()))
        b.setFixedWidth(max(54, b.sizeHint().width()))
        fl.addWidget(hz, 1)                     # fills the field next to the button
        fl.addWidget(b)
        fit.setFixedWidth(field_w())
        p._row("Wanted cycle frequency", fit, en=on)
        p.info(lambda c: self.cg.timer_info(c, n, self.f_cpu) if on(c) else "")
        return p

    def _report(self, what, changed, busy):
        msg = []
        if changed:
            msg.append("pins: " + ", ".join(sorted(changed)))
        if busy:
            msg.append("not taken: " + busy)
        self.status.setText(what + (" - " + "; ".join(msg) if msg else ""))

    def _fit_timer(self, n, hz):
        r = self.cg.fit_timer(self.cfg, n, self.f_cpu, hz)
        if r is None:
            self.status.setText(f"Timer{n}: {hz:g} Hz cannot be reached in this mode.")
            return
        self.cfg[f"timer{n}"]["clock"], top = r
        if self.cg.timer_top(self.cfg, n)[1] != "fixed":
            self.cfg[f"timer{n}"]["top"] = top
        f, _ = self.cg.timer_period(self.cfg, n, self.f_cpu)
        self.status.setText(f"Timer{n}: prescaler {r[0]}, TOP {top}: {self.cg.fmt_hz(f)}")
        self.refresh()

    def _page_timer0(self):
        return self._timer_page(0)

    def _page_timer1(self):
        return self._timer_page(1)

    def _page_timer2(self):
        return self._timer_page(2)

    def _page_timer3(self):
        return self._timer_page(3)

    def _page_timer4(self):
        return self._timer_page(4)

    def _page_adc(self):
        def intro(c):
            if self.cg.family(c) == "x5":
                return ("adc.c / adc.h: 10 bit. The channels are the pins set to ADCn in the "
                        "drawing: ADC0 PB5 (RESET), ADC1 PB2, ADC2 PB4, ADC3 PB3. AREF is PB0.")
            if self.cg.is_u4(c):
                leo = c["target"] == "leonardo"
                return ("adc.c / adc.h: 10 bit. The channels are the pins set to ADCn in the "
                        "drawing: ADC0, 1, 4..7 on port F" + (" (Leonardo A5..A0)" if leo
                                                              else "") +
                        ", ADC8..13 at PD4, PD6, PD7, PB4, PB5, PB6" +
                        (" (Leonardo D4, D12, D6, D8, D9, D10)" if leo else "") +
                        "; ADC8..13 need MUX5 in ADCSRB, adc_read() sets it.")
            return ("adc.c / adc.h: 10 bit. The channels are the pins set to ADCn in the "
                    "drawing (ADC6 / ADC7: TQFP and Nano; on the ATmega328PB at PE2 / PE3).")
        p = Page(self, "ADC", intro)
        d = lambda c: c["adc"]
        g, s = self._use("adc")
        p.check("Use the ADC", d, None, get=g, put=s)
        on = lambda c: self.cg.used(c, "adc")
        p.combo("Reference", d, "ref", lambda c: list(self.cg.adc_refs(c)), en=on)
        p.spin("Reference voltage", d, "vref_mv", 1000, 5500, " mV",
               en=lambda c: on(c) and c["adc"]["ref"] in ("avcc", "vcc", "aref"))
        p.combo("ADC clock", d, "prescaler",
                lambda c: [("auto", "Auto: " + self.cg.fmt_hz(
                    self.f_cpu / self.cg.adc_prescaler(self.f_cpu, 'auto')) +
                    f" (clock / {self.cg.adc_prescaler(self.f_cpu, 'auto')})")] +
                [(str(k), f"{self.cg.fmt_hz(self.f_cpu / k)} (clock / {k})") for k in self.cg.ADC_DIVS],
                en=on)
        p.combo("Mode", d, "mode", [("single", "Single conversion on request"),
                                    ("scan", "Scan all channels (interrupt)"),
                                    ("trigger", "Auto trigger (interrupt)")], en=on)
        p.combo("Trigger", d, "trigger", lambda c: [(v, t) for v, t, _ in self.cg.adc_triggers(c)],
                en=lambda c: on(c) and c["adc"]["mode"] == "trigger")
        p.check("8 bit results (ADLAR, ADCH only)", d, "left", en=on)
        p.check(lambda c: "Digital inputs off at the ADC pins (DIDR0" +
                (", DIDR2)" if self.cg.is_u4(c) else ")"), d, "didr", en=on)
        p.check("Temperature sensor channel", d, "temp", en=on)
        p.check("1.1 V bandgap channel", d, "bandgap", en=on)

        def info(c):
            if not on(c):
                return ""
            k = self.cg.adc_prescaler(self.f_cpu, c["adc"]["prescaler"])
            fa = self.f_cpu / k
            ch = self.cg.adc_channels(c)
            return (f"ADC clock {self.cg.fmt_hz(fa)}, a conversion {self.cg.fmt_s(13 / fa)}. Channels: " +
                    (", ".join(f"{nm} ({m})" for nm, m in ch) if ch else "none"))
        p.info(info)
        return p

    def _page_comparator(self):
        def intro(c):
            a0, a1 = self.cg.func_pin(c, "ain0"), self.cg.func_pin(c, "ain1")
            if self.cg.is_u4(c):
                return (f"comparator.c / comparator.h: AIN0 {a0} (+" +
                        (", Leonardo D7" if c["target"] == "leonardo" else "") + "); the "
                        "ATmega32U4 has no AIN1, (-) comes from the ADC multiplexer.")
            t = f"comparator.c / comparator.h: AIN0 {a0} (+), AIN1 {a1} (-)"
            if self.cg.is_pb(c):
                t += "; the output can go to ACO (PE0, set the pin in the drawing)"
            if self.cg.family(c) == "2313":
                t += "; no ADC, so (-) is always AIN1"
            return t + "."
        p = Page(self, "Analog comparator", intro)
        d = lambda c: c["comparator"]
        g, s = self._use("comparator")
        p.check("Use the comparator", d, None, get=g, put=s)
        on = lambda c: self.cg.used(c, "comparator")
        p.combo("(+) input", d, "pos",
                lambda c: [("ain0", f"AIN0 ({self.cg.func_pin(c, 'ain0')})"),
                           ("bandgap", "1.1 V bandgap")], en=on)

        def negs(c):
            if self.cg.is_u4(c):
                return [(f"adc{i}", f"ADC{i} (multiplexer)") for i in self.cg.ADC_CHANNELS_U4]
            out = [("ain1", f"AIN1 ({self.cg.func_pin(c, 'ain1')})")]
            if not self.cg.has_adc(c):
                return out
            n = 4 if self.cg.family(c) == "x5" else 6 if c["target"] in ("dip28", "uno") else 8
            return out + [(f"adc{i}", f"ADC{i} (multiplexer)") for i in range(n)]
        p.combo("(-) input", d, "neg", negs, en=on)
        p.combo("Interrupt", d, "irq", [("off", "Off"), ("toggle", "Output toggles"),
                                        ("falling", "Falling output"),
                                        ("rising", "Rising output")], en=on)
        p.check("Trigger the Timer1 input capture", d, "capture", en=on,
                vis=lambda c: self.cg.family(c) != "x5")
        p.info(lambda c: "comparator_output() is 1 while (+) is above (-)." if on(c) else "")
        return p


    def _page_usb(self):
        p = Page(self, "USB serial",
                 lambda c: f"usb{self.ext()} / usb.h: the native USB of the ATmega32U4 as a "
                 "serial port (CDC ACM). The PC shows a COM port; usb_putc(), usb_puts(), "
                 "usb_write(), usb_getc(), usb_read(), usb_available()." +
                 (" Assembler: the same functions with the C calling convention; printf and "
                  "scanf through the macros PRINTF / SCANF in usb.h."
                  if self.lang() == "asm" else ""))
        d = lambda c: c["usb"]
        g, s = self._use("usb")
        p.check("Use the USB serial", d, None, get=g, put=s)
        on = lambda c: self.cg.used(c, "usb")            # noqa: E731
        p.check("printf() / scanf() through the USB serial (stdio)", d, "stdio", en=on)
        p.check("Upload without reset button: 1200 baud jumps into the bootloader", d,
                "autoreset", en=on, vis=lambda c: c["target"] == "leonardo",
                tip="The Arduino IDE and avrdude open the port at 1200 baud and close it; "
                    "usb.c then starts the Caterina bootloader through the watchdog")

        def leds_get(c):
            return all(f in self.cg.funcs_of(c, "usb") for f in ("usb_rxled", "usb_txled"))

        def leds_put(c, v):
            ch, busy = set(), []
            for f in ("usb_rxled", "usb_txled"):
                if v:
                    a, b = self.cg.take(c, f)
                    ch |= a
                    if b:
                        busy.append(b)
                else:
                    ch |= self.cg.release(c, f)
            self._report("USB LEDs " + ("on" if v else "off"), ch, "; ".join(busy))
        p.check("Blink the RX / TX LEDs (PB0, PD5) at USB traffic", d, None,
                get=leds_get, put=leds_put, en=on)
        p.section("Device")
        p.spin("Vendor ID (VID)", d, "vid", 0, 0xFFFF, hexa=True, en=on)
        p.spin("Product ID (PID)", d, "pid", 0, 0xFFFF, hexa=True, en=on)
        p.text("Manufacturer", d, "manufacturer", en=on, maxlen=60)
        p.text("Product", d, "product", en=on, maxlen=60)
        p.info(lambda c: "" if not on(c) else
               ("VID 0x2341 / PID 0x8036 is Arduino's Leonardo: the Arduino driver and IDE "
                "know the port. A product of your own needs your own VID / PID."
                if c["target"] == "leonardo" else
                "VID 0x1209 / PID 0x0001 is the pid.codes test ID: for development only; a "
                "product needs its own VID / PID. The USB needs an 8 or 16 MHz crystal "
                "(Fuses page).") +
               ("<br>The bootloader (Caterina, 4 KB boot section) and the fuses stay as they "
                "are; uploads go through 'Program with: Bootloader'."
                if c["target"] == "leonardo" else ""))
        return p

    def _page_code(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 6, 10, 6)
        row = QHBoxLayout()
        row.addWidget(QLabel("File"))
        self.code_file = QComboBox()
        self.code_file.setFixedWidth(field_w())
        self.code_file.currentIndexChanged.connect(lambda _i: self._show_code())
        row.addWidget(self.code_file)
        row.addStretch(1)
        lay.addLayout(row)
        self.code = QPlainTextEdit()
        self.code.setReadOnly(True)
        self.code.setStyleSheet("QPlainTextEdit { font-family: Consolas, 'Cascadia Mono', "
                                "'DejaVu Sans Mono', monospace; font-size: 9pt; }")
        self.code.setLineWrapMode(QPlainTextEdit.NoWrap)
        lay.addWidget(self.code, 1)
        self.files = {}
        return w

    def _update_preview(self):
        try:
            self.files = self.cg.generate(self.cfg, self.f_cpu, self.lang())
        except Exception as e:                          # shown, not raised
            self.files = {"error": f"{type(e).__name__}: {e}"}
        cur = self.code_file.currentText()
        self.code_file.blockSignals(True)
        self.code_file.clear()
        self.code_file.addItems(list(self.files))
        i = self.code_file.findText(cur)
        self.code_file.setCurrentIndex(max(0, i))
        self.code_file.blockSignals(False)
        self._show_code()

    def _show_code(self):
        t = self.files.get(self.code_file.currentText(), "")
        if t != self.code.toPlainText():
            sb = self.code.verticalScrollBar().value()
            self.code.setPlainText(t)
            self.code.verticalScrollBar().setValue(sb)

    # ── generate ──
    def generate_code(self):
        if self.path is None or self.main is None or self.main.project is None:
            return
        issues = self.cg.check(self.cfg, self.f_cpu)
        errs = [t for lv, t in issues if lv == "error"]
        if errs:
            QMessageBox.warning(self, "Code generator", "\n".join(errs))
            return
        prj = self.main.project
        fnote = ""
        if prj.f_cpu(self.main.cfg()) != self.f_cpu:
            for c in prj.config_names():
                syms = [x for x in prj.symbols(c) if not x.startswith("F_CPU")]
                prj.set_setting(c, "avrgcc.compiler.symbols.DefSymbols",
                                syms + [f"F_CPU={self.f_cpu}UL"])
            if self.main._save_cproj():
                self.main._reload_project()
                fnote = f". F_CPU of the project set to {self.f_cpu}"
        folder = self.main.project.dir
        ext = self.ext()
        files = self.cg.generate(self.cfg, self.f_cpu, self.lang())
        plan = self.cg.plan(folder, files)
        foreign = [n for n, _, st in plan if st == "foreign"]
        if foreign:
            if QMessageBox.question(
                    self, "Code generator",
                    "These files exist and were not made by the code generator:\n\n" +
                    "\n".join(foreign) + "\n\nThey are kept as .bak and written new. "
                    "Go on?", QMessageBox.Yes | QMessageBox.No) != QMessageBox.Yes:
                return
        for v in self.main.views.values():              # unsaved edits of generated files
            if v.is_modified() and os.path.basename(v.path) in files and \
                    os.path.normcase(os.path.dirname(v.path)) == os.path.normcase(folder):
                v.save()
        try:
            res = self.cg.write_files(folder, files)
        except OSError as e:
            QMessageBox.warning(self, "Code generator", f"Cannot write the files: {e}")
            return
        self.save_config()
        # generated files of the other language leave the build (they stay on the disk); so
        # does any other main() when the main file is generated
        from simpleavr_project import defines_main
        other = ".c" if ext == ".S" else ".S"
        names = {"system", "main"} | set(self.cg.MODULES)
        here = os.path.normcase(folder)
        gone = [p for p in self.main.project.sources
                if os.path.splitext(p)[1] in ((other, ".s") if other == ".S" else (other,)) and
                os.path.normcase(os.path.dirname(p)) == here and
                ((self.cg.is_generated(p) and os.path.splitext(os.path.basename(p))[0] in names) or
                 (f"main{ext}" in files and defines_main(p)))]
        for p in gone:
            self.main.project.remove_file(p)
        if gone and self.main._save_cproj():
            self.main._fill_files()
        known = {os.path.normcase(f) for f in self.main.project.files}
        new = [p for p, st in res if os.path.normcase(p) not in known]
        if new:
            self.main._add_to_project(new)
        cnt = {}
        for _, st in res:
            cnt[st] = cnt.get(st, 0) + 1
        txt = ", ".join(f"{n} {w}" for w, n in (("new", cnt.get("new", 0)),
                                                ("updated", cnt.get("update", 0)),
                                                ("unchanged", cnt.get("same", 0)),
                                                ("replaced (.bak)", cnt.get("foreign", 0))) if n)
        old = [m for m in self.cg.MODULES if m not in self.cg.modules(self.cfg, self.lang()) and
               os.path.exists(os.path.join(folder, f"{m}{ext}")) and
               self.cg.is_generated(os.path.join(folder, f"{m}{ext}"))]
        extra = f". Not used any more (still in the project): " \
                f"{', '.join(m + ext + '/.h' for m in old)}" if old else ""
        if gone:
            extra += ". Out of the build (still on the disk): " + \
                ", ".join(os.path.basename(p) for p in gone)
        self.status.setText(f"Generated into {folder}: {txt}{extra}{fnote}")
        self.main.statusBar().showMessage(f"Code generator: {txt}", 6000)
        if not self.cfg["system"]["main"]:
            self.status.setText(self.status.text() + ". main() calls system_init() first.")
