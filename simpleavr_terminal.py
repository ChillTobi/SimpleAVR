"""
simpleavr_terminal.py - serial terminal window for real COM ports (pyserial).

Port (the list is read again when it opens), any baud rate, frame format, DTR / RTS and a
reset pulse (the Arduino auto-reset), received data as text or hex with optional time
stamps, a send line with history, line end and hex input. Programming through a bootloader
on the same port takes the port for that time: release() / resume().
"""

import codecs
import csv
import os
import re
import datetime

from PyQt5.QtCore import QLocale, Qt, QTimer
from PyQt5.QtGui import QColor, QTextCharFormat, QTextCursor, QKeySequence
from PyQt5.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QComboBox, QPlainTextEdit,
                             QLineEdit, QCheckBox, QLabel, QFileDialog, QMessageBox,
                             QShortcut)

import simpleavr_boot as bootmod
from simpleavr_ui import fixed_button, mono_font, icon, COLOR_STEP, COLOR_DIM, COLOR_ERROR

BAUDS = (300, 1200, 2400, 4800, 9600, 14400, 19200, 38400, 57600, 115200, 230400, 250000,
         500000, 1000000)
FORMATS = ("8N1", "8E1", "8O1", "8N2", "7E1", "7O1", "7N2")
EOLS = (("No line end", ""), ("LF", "\n"), ("CR", "\r"), ("CR LF", "\r\n"))
POLL_MS = 15
MAX_BLOCKS = 20000


STAMP_RX = re.compile(r"^\[(\d\d:\d\d:\d\d\.\d{3})\] ?(.*)$")


def write_terminal(path, text):
    """Terminal text as a file: .csv gets the columns line, time, text."""
    if not path.lower().endswith(".csv"):
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return
    lines = text.split("\n")
    if lines and not lines[-1]:
        lines.pop()
    # Excel splits at ";" where the comma is the decimal point
    delimiter = ";" if QLocale.system().decimalPoint() == "," else ","
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=delimiter)
        w.writerow(["line", "time", "text"])
        for n, line in enumerate(lines, 1):
            m = STAMP_RX.match(line)
            w.writerow([n, *m.groups()] if m else [n, "", line])


def save_terminal(parent, text, stem):
    """Asks for a .txt or .csv file and writes the terminal text into it."""
    path, chosen = QFileDialog.getSaveFileName(
        parent, "Save terminal text", f"{stem}_{datetime.datetime.now():%Y%m%d_%H%M%S}.txt",
        "Text (*.txt);;CSV (*.csv)")
    if not path:
        return
    if chosen.startswith("CSV") and not path.lower().endswith(".csv"):
        path = os.path.splitext(path)[0] + ".csv"
    try:
        write_terminal(path, text)
    except OSError as e:
        QMessageBox.warning(parent, "Save terminal text", str(e))


class PortCombo(QComboBox):
    """The serial ports, read again every time the list opens."""

    def __init__(self, current=""):
        super().__init__()
        self.setEditable(True)
        self.setMinimumContentsLength(18)
        self.fill(current)

    def fill(self, current=None):
        cur = self.port() if current is None else current
        self.blockSignals(True)
        self.clear()
        for port, desc in bootmod.list_ports():
            self.addItem(desc if port in desc else f"{port}  {desc}", port)
        i = self.findData(cur)
        if i >= 0:
            self.setCurrentIndex(i)
        else:
            self.setEditText(cur or "")
        self.blockSignals(False)

    def port(self):
        text = self.currentText().strip()
        i = self.findText(text)
        if i >= 0:
            return self.itemData(i)
        return text.split()[0] if text else ""

    def showPopup(self):
        self.fill()
        super().showPopup()


class SerialTerminal(QWidget):
    def __init__(self, settings, parent=None, default_port=""):
        super().__init__(parent, Qt.Window)
        self.s = settings.setdefault("serial_terminal", {})
        self.setWindowTitle("Serial terminal")
        self.setWindowIcon(icon("terminal"))
        self.ser = None
        self.released = None            # port given away for programming
        self.rx = self.tx = 0
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.at_line_start = True
        self.last_cr = False
        self.hex_col = 0
        self.history = list(self.s.get("history", []))
        self.hist_pos = len(self.history)

        v = QVBoxLayout(self)
        v.setContentsMargins(6, 6, 6, 6)
        v.setSpacing(4)

        top = QHBoxLayout()
        self.port = PortCombo(self.s.get("port") or default_port)
        self.baud = QComboBox()
        self.baud.setEditable(True)
        for b in BAUDS:
            self.baud.addItem(f"{b} baud", b)
        self._set_baud(int(self.s.get("baud", 9600)))
        self.fmt = QComboBox()
        self.fmt.addItems(FORMATS)
        self.fmt.setCurrentText(self.s.get("format", "8N1"))
        self.dtr = QCheckBox("DTR")
        self.dtr.setChecked(self.s.get("dtr", True))
        self.dtr.setToolTip("DTR on (an Arduino resets when the port opens with DTR on)")
        self.rts = QCheckBox("RTS")
        self.rts.setChecked(self.s.get("rts", True))
        self.dtr.toggled.connect(self._lines_changed)
        self.rts.toggled.connect(self._lines_changed)
        self.connect_btn = fixed_button("Connect", self.toggle_connection)
        self.reset_btn = fixed_button("Reset board", self.reset_board,
                                      tip="DTR / RTS pulse: the Arduino auto-reset")
        top.addWidget(QLabel("Port"))
        top.addWidget(self.port, 2)
        top.addWidget(self.baud, 1)
        top.addWidget(self.fmt)
        top.addWidget(self.dtr)
        top.addWidget(self.rts)
        top.addStretch(0)
        top.addWidget(self.reset_btn)
        top.addWidget(self.connect_btn)
        v.addLayout(top)

        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setFont(mono_font(10))
        self.view.setMaximumBlockCount(MAX_BLOCKS)
        self.view.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        v.addWidget(self.view, 1)

        opts = QHBoxLayout()
        self.mode = QComboBox()
        self.mode.addItem("Text", "text")
        self.mode.addItem("Hex", "hex")
        self.mode.setCurrentIndex(max(0, self.mode.findData(self.s.get("mode", "text"))))
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.stamps = QCheckBox("Time stamps")
        self.stamps.setChecked(self.s.get("stamps", False))
        self.echo = QCheckBox("Show what is sent")
        self.echo.setChecked(self.s.get("echo", True))
        self.status = QLabel()
        opts.addWidget(self.mode)
        opts.addWidget(self.stamps)
        opts.addWidget(self.echo)
        opts.addStretch(1)
        opts.addWidget(self.status)
        opts.addWidget(fixed_button("Save", self.save))
        opts.addWidget(fixed_button("Clear", self.clear))
        v.addLayout(opts)

        send = QHBoxLayout()
        self.input = QLineEdit()
        self.input.setFont(mono_font(10))
        self.input.setPlaceholderText("Text to send (Up / Down: history)")
        self.input.returnPressed.connect(self.send)
        self.input.installEventFilter(self)
        self.eol = QComboBox()
        for text, eol in EOLS:
            self.eol.addItem(text, eol)
        self.eol.setCurrentIndex(max(0, self.eol.findData(self.s.get("eol", "\n"))))
        self.hex_in = QCheckBox("Hex")
        self.hex_in.setToolTip("Send bytes written as hex: 1E 95 0F")
        self.hex_in.setChecked(self.s.get("hex_in", False))
        self.send_btn = fixed_button("Send", self.send)
        send.addWidget(self.input, 1)
        send.addWidget(self.hex_in)
        send.addWidget(self.eol)
        send.addWidget(self.send_btn)
        v.addLayout(send)

        QShortcut(QKeySequence("Ctrl+L"), self, self.clear)
        self.timer = QTimer(self)
        self.timer.setInterval(POLL_MS)
        self.timer.timeout.connect(self._poll)
        geo = self.s.get("geometry")
        if geo:
            self.setGeometry(*geo)
        else:
            self.resize(860, 520)
        self._update_state()

    # ── settings ─────────────────────────────────────────────────────────
    def _set_baud(self, b):
        i = self.baud.findData(b)
        if i >= 0:
            self.baud.setCurrentIndex(i)
        else:
            self.baud.setEditText(f"{b} baud")

    def baud_value(self):
        text = self.baud.currentText()
        i = self.baud.findText(text)
        if i >= 0:
            return self.baud.itemData(i)
        digits = "".join(c for c in text if c.isdigit())
        return int(digits) if digits else 0

    def _save_settings(self):
        g = self.geometry()
        self.s.update(port=self.port.port(), baud=self.baud_value(),
                      format=self.fmt.currentText(), dtr=self.dtr.isChecked(),
                      rts=self.rts.isChecked(), mode=self.mode.currentData(),
                      stamps=self.stamps.isChecked(), echo=self.echo.isChecked(),
                      eol=self.eol.currentData(), hex_in=self.hex_in.isChecked(),
                      history=self.history[-50:], geometry=[g.x(), g.y(), g.width(),
                                                            g.height()])

    # ── connection ───────────────────────────────────────────────────────
    def is_open(self):
        return self.ser is not None

    def current_port(self):
        return self.ser.port if self.ser is not None else ""

    def toggle_connection(self):
        if self.ser is not None:
            self.disconnect_port()
        else:
            self.connect_port()

    def connect_port(self, port=None, quiet=False):
        try:
            import serial
        except ImportError:
            QMessageBox.warning(self, "Serial terminal", "pyserial is not installed.")
            return False
        port = port or self.port.port()
        baud = self.baud_value()
        if not port or baud <= 0:
            return False
        f = self.fmt.currentText()
        ser = serial.Serial()
        ser.port = port
        ser.baudrate = baud
        ser.bytesize = int(f[0])
        ser.parity = {"N": serial.PARITY_NONE, "E": serial.PARITY_EVEN,
                      "O": serial.PARITY_ODD}[f[1]]
        ser.stopbits = int(f[2])
        ser.timeout = 0
        ser.write_timeout = 1
        ser.dtr = self.dtr.isChecked()
        ser.rts = self.rts.isChecked()
        try:
            ser.open()
        except (serial.SerialException, OSError, ValueError) as e:
            if not quiet:
                self._info(f"{port}: {e}", COLOR_ERROR)
            return False
        self.ser = ser
        self.decoder.reset()
        self._info(f"Connected to {port}, {baud} baud {f}")
        self.timer.start()
        self._update_state()
        self._save_settings()
        return True

    def disconnect_port(self, why=""):
        if self.ser is None:
            return
        port = self.ser.port
        self.timer.stop()
        try:
            self.ser.close()
        except Exception:
            pass
        self.ser = None
        self._info(f"Disconnected from {port}" + (f": {why}" if why else ""),
                   COLOR_ERROR if why else COLOR_DIM)
        self._update_state()

    def release(self, port):
        """Programming needs the port: close it if it is this one. True if it was."""
        if self.ser is None or self.ser.port.lower() != (port or "").lower():
            return False
        self.disconnect_port()
        self.released = port
        self._info(f"{port} is used for programming")
        return True

    def resume(self):
        """Connect again after programming."""
        port, self.released = self.released, None
        if port:
            # the board needs a moment after programming (its port may come back)
            QTimer.singleShot(300, lambda: self.connect_port(port, quiet=False))

    def _lines_changed(self):
        if self.ser is not None:
            try:
                self.ser.dtr = self.dtr.isChecked()
                self.ser.rts = self.rts.isChecked()
            except Exception as e:
                self.disconnect_port(str(e))

    def reset_board(self):
        if self.ser is None:
            return
        try:
            self.ser.dtr = False
            self.ser.rts = False
            QTimer.singleShot(100, self._reset_end)
        except Exception as e:
            self.disconnect_port(str(e))

    def _reset_end(self):
        if self.ser is not None:
            self._lines_changed()
            self._info("Reset")

    def _update_state(self):
        on = self.ser is not None
        self.connect_btn.setText("Disconnect" if on else "Connect")
        for w in (self.port, self.baud, self.fmt):
            w.setEnabled(not on)
        for w in (self.reset_btn, self.send_btn, self.input):
            w.setEnabled(on)
        self._show_status()

    def _show_status(self):
        if self.ser is None:
            self.status.setText(f"RX {self.rx}  TX {self.tx}")
        else:
            self.status.setText(f"{self.ser.port}  {self.ser.baudrate} baud  "
                                f"{self.fmt.currentText()}   RX {self.rx}  TX {self.tx}")

    # ── receive ──────────────────────────────────────────────────────────
    def _poll(self):
        if self.ser is None:
            return
        try:
            n = self.ser.in_waiting
            data = self.ser.read(n) if n else b""
        except Exception as e:                      # unplugged
            self.disconnect_port(str(e) or "the port is gone")
            return
        if data:
            self.rx += len(data)
            self.show_data(data)
            self._show_status()

    def show_data(self, data, color=None):
        """Received (or sent, with color) bytes into the view."""
        sb = self.view.verticalScrollBar()
        at_end = sb.value() >= sb.maximum() - 2
        cur = self.view.textCursor()
        cur.movePosition(QTextCursor.End)
        fmt = QTextCharFormat()
        if color:
            fmt.setForeground(QColor(color))
        stamp_fmt = QTextCharFormat()
        stamp_fmt.setForeground(QColor(COLOR_DIM))
        stamp = f"[{datetime.datetime.now():%H:%M:%S.%f}"[:-3] + "] " \
            if self.stamps.isChecked() else ""
        if self.mode.currentData() == "hex":
            for b in data:
                if self.hex_col == 0 and stamp:
                    cur.insertText(stamp, stamp_fmt)
                cur.insertText(f"{b:02X} ", fmt)
                self.hex_col += 1
                if self.hex_col == 16:
                    cur.insertText("\n")
                    self.hex_col = 0
        else:
            text = self.decoder.decode(data)
            out = []
            for ch in text:
                if ch == "\n" and self.last_cr:
                    self.last_cr = False
                    continue                        # CR LF: one line end
                self.last_cr = ch == "\r"
                if self.at_line_start and stamp:
                    if out:
                        cur.insertText("".join(out), fmt)
                        out = []
                    cur.insertText(stamp, stamp_fmt)
                self.at_line_start = False
                if ch in "\r\n":
                    out.append("\n")
                    self.at_line_start = True
                elif ch == "\t" or ch >= " " or ch == "\x1b":
                    out.append(ch if ch != "\x1b" else "␛")
                else:
                    out.append(chr(0x2400 + ord(ch)))      # visible control picture
            if out:
                cur.insertText("".join(out), fmt)
        if at_end:
            sb.setValue(sb.maximum())

    def _info(self, text, color=COLOR_DIM):
        cur = self.view.textCursor()
        cur.movePosition(QTextCursor.End)
        f = QTextCharFormat()
        f.setForeground(QColor(color))
        lead = "" if self.view.document().isEmpty() or self._at_new_line() else "\n"
        cur.insertText(f"{lead}-- {text} --\n", f)
        self.at_line_start = True
        self.hex_col = 0
        sb = self.view.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _at_new_line(self):
        return self.view.toPlainText().endswith("\n")

    def _mode_changed(self):
        if not self._at_new_line() and not self.view.document().isEmpty():
            self.view.appendPlainText("")
        self.hex_col = 0
        self.at_line_start = True

    # ── send ─────────────────────────────────────────────────────────────
    def payload(self, text):
        """The bytes for a send line (hex input or text plus the line end)."""
        if self.hex_in.isChecked():
            clean = text.replace(",", " ").replace("0x", " ").replace("0X", " ")
            parts = clean.split()
            if len(parts) == 1 and len(parts[0]) > 2:
                p = parts[0]
                parts = [p[i:i + 2] for i in range(0, len(p), 2)]
            return bytes(int(x, 16) for x in parts)
        return (text + (self.eol.currentData() or "")).encode("utf-8")

    def send(self):
        if self.ser is None:
            return
        text = self.input.text()
        try:
            data = self.payload(text)
        except ValueError:
            self._info("Not hex: " + text, COLOR_ERROR)
            return
        if not data:
            return
        try:
            self.ser.write(data)
        except Exception as e:
            self.disconnect_port(str(e))
            return
        self.tx += len(data)
        if self.echo.isChecked():
            self.show_data(data, COLOR_STEP)
        if text and (not self.history or self.history[-1] != text):
            self.history.append(text)
        self.hist_pos = len(self.history)
        self.input.clear()
        self._show_status()

    def eventFilter(self, obj, ev):
        if obj is self.input and ev.type() == ev.KeyPress and self.history:
            if ev.key() == Qt.Key_Up:
                self.hist_pos = max(0, self.hist_pos - 1)
                self.input.setText(self.history[self.hist_pos])
                return True
            if ev.key() == Qt.Key_Down:
                self.hist_pos = min(len(self.history), self.hist_pos + 1)
                self.input.setText(self.history[self.hist_pos]
                                   if self.hist_pos < len(self.history) else "")
                return True
        return super().eventFilter(obj, ev)

    # ── misc ─────────────────────────────────────────────────────────────
    def clear(self):
        self.view.clear()
        self.rx = self.tx = 0
        self.at_line_start = True
        self.hex_col = 0
        self._show_status()

    def save(self):
        save_terminal(self, self.view.toPlainText(), "terminal")

    def closeEvent(self, ev):
        self._save_settings()
        self.disconnect_port()
        super().closeEvent(ev)
