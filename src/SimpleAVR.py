#!/usr/bin/env python3
"""
SimpleAVR - an IDE for Atmel Studio 7 / Microchip Studio AVR and SAM projects (SimpleCAD
look).

  Projects   open .cproj / .atsln, new projects for any AVR or SAM (ARM Cortex-M) of the
             installed device packs, by category (megaAVR, tinyAVR, AVR Dx, SAM D, ...) or
             for an Arduino board (Uno, Nano, Pro Mini, Mega, Leonardo, Zero, MKR, Due:
             device, clock and bootloader set), add / remove files, project properties
             (device, clock, defines, include folders, optimisation, programmer) written
             back into the .cproj; device packs from Microchip's pack server
  Editor     C editor with completion, hover, signature help, go to definition, find
             references, rename, quick fixes, formatting and live diagnostics (clangd, or
             a built-in symbol index without it), find / replace, find in files
  Build      any AVR-GCC (Atmel / Microchip Studio, Arduino, MPLAB XC8, WinAVR, own folder;
             per project or for all), settings from the .cproj (Debug / Release),
             incremental; device packs for devices the compiler does not know; SAM with
             arm-none-eabi-gcc (Studio's or Arduino's), the pack's startup files and CMSIS
  Program    atprogram (AVR Dragon, Atmel-ICE, PICkit 4, ...): flash with verify, chip
             erase, fuses of any device (fields from the ATDF, lock-out check), device info;
             or through an Arduino bootloader on a serial port (Optiboot / STK500v1,
             STK500v2, Caterina / AVR109; finds the real baud rate of RC-clocked boards);
             burn a bootloader, enable / disable debugWIRE; SAM: atprogram over SWD, or
             bossac (SAM-BA bootloader of the Arduino Zero / MKR / Due)
  Debug      avr-gdb on the built-in simulator (classic AVR and AVR Dx cores, timers,
             USART with a terminal, TWI, ADC, SPI, EEPROM, external and pin change
             interrupts, ports, SLEEP), on the AVR Dragon over debugWIRE (own USB
             connection, no AVaRICE) or on a GDB server: breakpoints, run, pause,
             step over / into / out, step instruction, run to cursor, locals, watches,
             call stack, registers, I/O registers of the device, disassembly, pins;
             values while running (simulator: live; hardware: sampled, stop-read-go);
             SAM: arm-none-eabi-gdb on OpenOCD (Atmel-ICE, EDBG) or another GDB server
  Window     project explorer (all projects of the solution and their files); panels can
             be moved, resized, collapsed and closed (View menu, Panels button)
  Tools      serial terminal for real ports (text / hex, time stamps, DTR / RTS, board
             reset, history); it gives its port to bootloader programming and takes it back

Usage:  python SimpleAVR.py [project.cproj | solution.atsln]
"""

import sys, os, json, re, glob, datetime, traceback, ctypes, shlex, shutil, time, threading
import platform as sys_platform

from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QToolBar, QAction, QLabel, QComboBox,
    QPlainTextEdit, QTextEdit, QTabWidget, QTreeWidgetItem, QHBoxLayout,
    QVBoxLayout, QFormLayout, QGridLayout, QLineEdit, QSpinBox, QCheckBox, QFileDialog,
    QMessageBox, QDialog, QMenu, QAbstractItemView, QGroupBox, QInputDialog, QDockWidget,
    QScrollArea, QFrame, QToolButton)
from PyQt5.QtCore import (Qt, QPointF, QRectF, QSize, QTimer, QObject, QEvent, QProcess,
                          QLocale, QFileSystemWatcher, pyqtSignal, QPoint)
from PyQt5.QtGui import (QPainter, QPen, QColor, QTextCharFormat, QTextCursor, QTextFormat,
                         QKeySequence, QIcon, QPixmap)

import simpleavr_project as proj
import simpleavr_devices as devices
import simpleavr_ui as ui
from simpleavr_ui import DockTabs
from simpleavr_ui import (ICON_ACCENT, ICON_GREEN, COLOR_ERROR, COLOR_WARNING, COLOR_NOTE,
                          COLOR_STEP, COLOR_OK, COLOR_DIM, COLOR_CHANGED, apply_dark_theme,
                          _DarkTitleBarFilter, icon, mono_font, _n, fixed_button,
                          button_row, install_dock_title, value_tree, ExplorerTree)
import simpleavr_sim as sim
import simpleavr_lsp as lsp
import simpleavr_dialogs as dialogs
import simpleavr_hexview as hexview
import simpleavr_claude as claude
from simpleavr_editor import CodeEditor, FindBar, Diag
from simpleavr_debug import DebugSession, norm_path
from simpleavr_mi import c_quote
import simpleavr_live as live
import simpleavr_boot as bootmod
import simpleavr_dragon as dragon
import simpleavr_openocd as ocd
import simpleavr_ftdidbg as fdbg
import simpleavr_arduinoprog as apg
from simpleavr_terminal import SerialTerminal, save_terminal

APP_NAME = "SimpleAVR"
APP_VERSION = "2.10"

QLocale.setDefault(QLocale.c())

APP_DIR, RES_DIR = ui.APP_DIR, ui.RES_DIR
SETTINGS_PATH = os.path.join(APP_DIR, "simpleavr_settings.json")
ERROR_LOG = os.path.join(APP_DIR, "simpleavr_error.txt")
PACK_DIR = os.path.join(APP_DIR, "packs")

LEFT_WIDTH = 260
RIGHT_WIDTH = 330
DOCK_STATE_VERSION = 3                      # bump when the panel layout changes
SIM_REFRESH_MS = 250
LIVE_REFRESH_MS = 100           # the panels show the values while running this often
LANG_DELAY_MS = 350             # editor changes reach the language service after this


def _excepthook(etype, value, tb):
    text = "".join(traceback.format_exception(etype, value, tb))
    try:
        with open(ERROR_LOG, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {APP_NAME} {APP_VERSION}\n"
                    f"{text.rstrip()}\n")
    except OSError:
        pass
    if sys.__stderr__ is not None:
        sys.__stderr__.write(text)


# ── settings ─────────────────────────────────────────────────────────────────
DEFAULTS = {
    "toolchain": "", "atprogram": "", "programmer": "", "serial": "", "interface": "",
    "isp_khz": 0, "ftdi_serial": "", "arduinoprog_port": "",
    "arduinoprog_board": "Arduino Uno", "target": "sim", "remote_host": "localhost", "remote_port": 4242,
    "remote_load": True, "stop_at_main": True, "editor": "code -g {file}:{line}",
    "recent": [], "last_project": "", "geometry": "", "state": "", "projects": {},
    "sim_adc": [0] * 16,
    "code_model": "clangd", "clangd": "", "font_size": 10, "terminal_eol": "\n",
    "new_device": "", "new_f_cpu": 8000000, "new_tool": "avrdragon", "new_folder": "",
    "live_view": True, "live_sample_ms": 100, "live_io": False,
    "claude_path": "", "claude_model": "", "claude_effort": "", "claude_edit": True,
    "claude_build": True, "claude_sim": False, "claude_file": True,
}


def load_settings():
    s = dict(DEFAULTS)
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            s.update(json.load(f))
    except (OSError, ValueError):
        pass
    if not s["toolchain"]:
        s["toolchain"] = proj.find_toolchain()
    if not s["atprogram"]:
        s["atprogram"] = proj.find_atprogram()
    return s


def save_settings(s):
    try:
        with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
            json.dump(s, f, indent=1)
    except OSError:
        pass


# ── output log ───────────────────────────────────────────────────────────────
LOCATION_RE = re.compile(r"((?:[A-Za-z]:)?[^\s:\"']+\.(?:c|h|cpp|hpp|s|S|cc)):(\d+)")


class LogView(QPlainTextEdit):
    """Output text with coloured messages. Double-click on a line with file:line opens it."""

    open_location = pyqtSignal(str, int)

    def __init__(self, base_dir_fn, parent=None):
        super().__init__(parent)
        self.base_dir_fn = base_dir_fn
        self.setReadOnly(True)
        self.setFont(mono_font(9))
        self.setMaximumBlockCount(20000)
        self.setLineWrapMode(QPlainTextEdit.NoWrap)

    def add(self, text, kind=""):
        color = {"error": COLOR_ERROR, "warning": COLOR_WARNING, "note": COLOR_NOTE,
                 "step": COLOR_STEP, "ok": COLOR_OK, "dim": COLOR_DIM, "log": COLOR_DIM,
                 "cmd": COLOR_STEP, "target": "#c9a8ff"}.get(kind, "")
        for line in text.splitlines() or [""]:
            k = color
            if not kind:
                m = proj.parse_message(line)
                if m:
                    k = {"error": COLOR_ERROR, "fatal error": COLOR_ERROR,
                         "warning": COLOR_WARNING}.get(m[3], COLOR_NOTE)
            cur = self.textCursor()
            cur.movePosition(QTextCursor.End)
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(k or "#d4d8de"))
            if self.document().characterCount() > 1:
                cur.insertBlock()
            cur.insertText(line, fmt)
        self.verticalScrollBar().setValue(self.verticalScrollBar().maximum())

    def mouseDoubleClickEvent(self, event):
        text = self.cursorForPosition(event.pos()).block().text()
        m = LOCATION_RE.search(text)
        if m:
            path = m.group(1)
            if not os.path.isabs(path):
                path = os.path.join(self.base_dir_fn() or "", path)
            self.open_location.emit(os.path.normpath(path), int(m.group(2)))
            return
        super().mouseDoubleClickEvent(event)


# ── process runner ───────────────────────────────────────────────────────────
class _Job(QObject):
    """Signals of a Python job running in a thread (bootloader programming)."""
    line = pyqtSignal(str, str)
    done = pyqtSignal(bool, str)


class Runner(QObject):
    """Runs (label, argv, cwd[, stdout_file]) steps one after the other."""

    line = pyqtSignal(str, str)             # text, kind
    done = pyqtSignal(bool, str)            # ok, all output

    def __init__(self, parent=None):
        super().__init__(parent)
        self.proc = None
        self.steps = []
        self.output = []
        self.current = None

    def busy(self):
        return self.proc is not None

    def start(self, steps):
        self.steps = list(steps)
        self.output = []
        self._next()

    def cancel(self):
        self.steps = []
        if self.proc is not None:
            self.proc.kill()

    def _next(self):
        if not self.steps:
            self.proc = None
            self.done.emit(True, "\n".join(self.output))
            return
        step = self.steps.pop(0)
        self.current = step
        label, argv, cwd = step[:3]
        self.line.emit(label, "step")
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        if os.path.isdir(cwd):
            self.proc.setWorkingDirectory(cwd)
        self.buf = b""
        self.proc.readyReadStandardOutput.connect(self._read)
        self.proc.finished.connect(self._finished)
        self.proc.errorOccurred.connect(self._error)
        self.proc.start(argv[0], argv[1:])

    def _read(self):
        data = bytes(self.proc.readAllStandardOutput())
        if len(self.current) > 3:
            self.buf += data
            return
        self.buf += data
        *lines, self.buf = self.buf.split(b"\n")
        for raw in lines:
            t = raw.decode("utf-8", errors="replace").rstrip("\r")
            self.output.append(t)
            self.line.emit(t, "")

    def _error(self, err):
        if err == QProcess.FailedToStart:
            self.line.emit(f"cannot start {self.current[1][0]}", "error")
            self.proc = None
            self.steps = []
            self.done.emit(False, "\n".join(self.output))

    def _finished(self, code, status):
        if self.proc is None:
            return
        self._read()
        if len(self.current) > 3:
            try:
                with open(self.current[3], "wb") as f:
                    f.write(self.buf)
            except OSError as e:
                self.line.emit(str(e), "error")
        elif self.buf.strip():
            t = self.buf.decode("utf-8", errors="replace").rstrip()
            self.output.append(t)
            self.line.emit(t, "")
        self.buf = b""
        if code != 0 or status != QProcess.NormalExit:
            self.proc = None
            self.steps = []
            self.done.emit(False, "\n".join(self.output))
            return
        self._next()


class PinView(QWidget):
    """The ports of the simulated device: outputs show how long they were high
    (brightness), inputs their level. Click an input to drive it: open, low, high.
    With an Arduino board the pins carry its numbers (13 = D13, A0)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.avr = None
        self.duty = None
        self.ports = []
        self.labels = {}                    # (port, bit) -> ("D13", "SCK, LED")
        self.cell = 26
        self.setMouseTracking(True)
        self._resize()

    def _resize(self):
        n = max(1, len(self.ports))
        self.setFixedHeight(22 + n * self.cell + 4)
        self.setMinimumWidth(30 + 8 * self.cell)

    def set_ports(self, names):
        self.ports = list(names)
        self._resize()
        self.update()

    def set_labels(self, labels):
        self.labels = dict(labels or {})
        self.update()

    def _pin_name(self, name, bit):
        lab = self.labels.get((name, bit))
        if not lab:
            return f"P{name}{bit}"
        return f"P{name}{bit} = {lab[0]}" + (f" ({lab[1]})" if lab[1] else "")

    def _draw_label(self, p, r, name, bit, dark):
        lab = self.labels.get((name, bit))
        if not lab:
            return
        text = lab[0][1:] if lab[0].startswith("D") else lab[0]
        p.setPen(QColor("#10141a" if dark else "#c8ced6"))
        p.drawText(r, Qt.AlignCenter, text)

    def set_avr(self, avr):
        self.avr = avr
        self.duty = None
        if avr is not None:
            self.ports = list(avr.gpio.names)
            self._resize()
        self.update()

    def _geom(self, row, bit):
        x = 30 + (7 - bit) * self.cell
        y = 18 + row * self.cell
        return QRectF(x + 3, y + 3, self.cell - 6, self.cell - 6)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setFont(mono_font(8))
        p.setPen(QColor("#858b95"))
        for bit in range(8):
            r = self._geom(0, bit)
            p.drawText(QRectF(r.x() - 3, 0, self.cell, 16), Qt.AlignCenter, str(bit))
        small = mono_font(7)
        small.setPointSizeF(6.5)
        for i, name in enumerate(self.ports):
            r = self._geom(i, 7)
            p.setFont(mono_font(8))
            p.setPen(QColor("#aab2bd"))
            p.drawText(QRectF(0, r.y(), 26, r.height()), Qt.AlignVCenter | Qt.AlignLeft,
                       "P" + name)
            p.setFont(small)
            for bit in range(8):
                r = self._geom(i, bit)
                g = self.avr.gpio if self.avr is not None else None
                if g is None or name not in g.ports:
                    p.setPen(QPen(QColor("#3b424d"), 1.5))
                    p.setBrush(Qt.NoBrush)
                    p.drawEllipse(r)
                    self._draw_label(p, r, name, bit, False)
                    continue
                if g.is_output(name, bit):
                    duty = self.duty[name][bit] if self.duty and name in self.duty else \
                        (g.output(name) >> bit & 1)
                    c = QColor(ICON_ACCENT)
                    c.setAlphaF(0.12 + 0.88 * duty)
                    p.setPen(QPen(QColor(ICON_ACCENT), 1.5))
                    p.setBrush(c)
                    p.drawRoundedRect(r, 3, 3)
                    self._draw_label(p, r, name, bit, duty > 0.5)
                else:
                    level = g.read_pin(name) >> bit & 1
                    driven = g.ext_mask[name] >> bit & 1
                    p.setPen(QPen(QColor(ICON_GREEN if driven else "#858b95"), 1.5))
                    p.setBrush(QColor(ICON_GREEN) if level else Qt.NoBrush)
                    p.drawEllipse(r.adjusted(2, 2, -2, -2))
                    self._draw_label(p, r, name, bit, bool(level))

    def _hit(self, pos):
        for i, name in enumerate(self.ports):
            for bit in range(8):
                if self._geom(i, bit).contains(QPointF(pos)):
                    return name, bit
        return None

    def mouseMoveEvent(self, event):
        hit = self._hit(event.pos())
        if hit is None or self.avr is None or hit[0] not in self.avr.gpio.ports:
            self.setToolTip("")
            return
        name, bit = hit
        g = self.avr.gpio
        if g.is_output(name, bit):
            duty = self.duty[name][bit] if self.duty and name in self.duty else \
                (g.output(name) >> bit & 1)
            tip = f"{self._pin_name(name, bit)} output, high {duty * 100:.1f} %"
        else:
            src = ("driven " + ("high" if g.ext[name] >> bit & 1 else "low")) \
                if g.ext_mask[name] >> bit & 1 else \
                ("pull-up" if g.pull_up(name, bit) else "open")
            tip = f"{self._pin_name(name, bit)} input, {src}"
        self.setToolTip(tip)

    def mousePressEvent(self, event):
        hit = self._hit(event.pos())
        if hit is None or self.avr is None or hit[0] not in self.avr.gpio.ports:
            return
        name, bit = hit
        g = self.avr.gpio
        m = 1 << bit
        if not g.ext_mask[name] & m:
            g.drive(name, bit, 0)
        elif not g.ext[name] & m:
            g.drive(name, bit, 1)
        else:
            g.drive(name, bit, None)
        self.update()
        self.mouseMoveEvent(event)


# ── dialogs ──────────────────────────────────────────────────────────────────
class SettingsDialog(QDialog):
    def __init__(self, settings, project, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.s = settings
        lay = QVBoxLayout(self)
        cols = QHBoxLayout()                    # two columns: the dialog fits the screen
        cols.setSpacing(10)
        left, right = QVBoxLayout(), QVBoxLayout()
        cols.addLayout(left, 1)
        cols.addLayout(right, 1)
        lay.addLayout(cols)

        comp = QGroupBox("Compiler")
        f = QFormLayout(comp)
        self.compiler = dialogs.CompilerPicker(settings["toolchain"])
        f.addRow("AVR-GCC", self.compiler)
        left.addWidget(comp)

        tools = QGroupBox("Tools")
        f = QFormLayout(tools)
        self.atprogram = QLineEdit(settings["atprogram"])
        self.editor = QLineEdit(settings["editor"])
        for w in (self.atprogram, self.editor):
            w.setMinimumWidth(260)
        f.addRow("atprogram", self._browse(self.atprogram))
        f.addRow("External editor", self.editor)
        left.addWidget(tools)

        code = QGroupBox("Editor")
        f = QFormLayout(code)
        self.model = QComboBox()
        self.model.addItem("clangd (when installed)", "clangd")
        self.model.addItem("Built-in symbol index", "index")
        self.model.setCurrentIndex(max(0, self.model.findData(settings.get("code_model"))))
        self.clangd = QLineEdit(settings.get("clangd", ""))
        self.clangd.setPlaceholderText(lsp.find_clangd() or "not found")
        self.font_size = QSpinBox()
        self.font_size.setRange(6, 24)
        self.font_size.setSuffix(" pt")
        self.font_size.setValue(int(settings.get("font_size", 10)))
        self.font_size.setFixedWidth(self.font_size.fontMetrics().horizontalAdvance("24 pt")
                                     + 44)
        f.addRow("Code intelligence", self.model)
        f.addRow("clangd", self._browse(self.clangd))
        f.addRow("Font size", self.font_size)
        left.addWidget(code)

        prog = QGroupBox("Programmer (overrides the project)")
        f = QFormLayout(prog)
        self.programmer = QLineEdit(settings["programmer"])
        self.programmer.setPlaceholderText(project.tool_name() if project else "avrdragon")
        self.serial = QLineEdit(settings["serial"])
        self.serial.setPlaceholderText(project.tool_serial() if project else "")
        self.interface = QLineEdit(settings["interface"])
        self.interface.setPlaceholderText(project.tool_interface() if project else "isp")
        self.isp = QSpinBox()
        self.isp.setRange(0, 16000)
        self.isp.setSuffix(" kHz")
        self.isp.setSpecialValueText("from project")
        self.isp.setValue(int(settings["isp_khz"]))
        fm = self.isp.fontMetrics()
        self.isp.setFixedWidth(max(fm.horizontalAdvance("from project"),
                                   fm.horizontalAdvance("16000 kHz")) + 48)
        f.addRow("Tool", self.programmer)
        f.addRow("Serial number", self.serial)
        f.addRow("Interface", self.interface)
        f.addRow("Clock", self.isp)
        self.ftdi = QComboBox()
        self.ftdi.setEditable(True)
        self.ftdi.setToolTip("Serial number of the FtdiDebugger (without A / B). Empty: the "
                             "FT2232H named 'FtdiDebugger', or the only one connected.")
        self.ftdi.addItem("", "")
        try:
            for sn, desc, ch in fdbg.list_debuggers():
                self.ftdi.addItem(f"{sn}", sn)
                self.ftdi.setItemData(self.ftdi.count() - 1, f"{desc} (channels {ch})",
                                      Qt.ToolTipRole)
        except Exception:
            pass
        self.ftdi.setEditText(settings.get("ftdi_serial", ""))
        self.ftdi.lineEdit().setPlaceholderText("automatic")
        f.addRow("FtdiDebugger", self.ftdi)
        right.addWidget(prog)

        dbg = QGroupBox("Debugging")
        f = QFormLayout(dbg)
        self.host = QLineEdit(settings["remote_host"])
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(int(settings["remote_port"]))
        self.port.setFixedWidth(self.port.fontMetrics().horizontalAdvance("65535") + 40)
        self.load = QCheckBox("Load the program into the target")
        self.load.setChecked(bool(settings["remote_load"]))
        self.main = QCheckBox("Stop at main")
        self.main.setChecked(bool(settings["stop_at_main"]))
        f.addRow("GDB server host", self.host)
        f.addRow("GDB server port", self.port)
        f.addRow("", self.load)
        f.addRow("", self.main)
        left.addWidget(dbg)
        left.addStretch(1)

        live = QGroupBox("Values while the program runs")
        f = QFormLayout(live)
        self.live = QCheckBox("Update watches and registers while running")
        self.live.setChecked(bool(settings.get("live_view", True)))
        self.sample = QSpinBox()
        self.sample.setRange(1, 60000)
        self.sample.setSuffix(" ms")
        self.sample.setValue(max(1, int(settings.get("live_sample_ms", 100))))
        self.sample.setFixedWidth(self.sample.fontMetrics().horizontalAdvance("60000 ms") + 44)
        self.live_io = QCheckBox("Sample the I/O registers too")
        self.live_io.setChecked(bool(settings.get("live_io", False)))
        note = QLabel("debugWIRE / JTAG: each sample stops the chip briefly.")
        note.setStyleSheet(f"color: {COLOR_WARNING};")
        note.setToolTip(
            "Simulator: a real live view, the program is not disturbed.\n"
            "GDB server (a real chip): debugWIRE and JTAG can only read while the CPU stands, "
            "so for every sample the\ntarget is stopped, read and started again. Time-critical "
            "code is disturbed; the shorter the sampling\ntime, the more the target stands "
            "still (the status bar shows how much). Reading I/O registers can\nchange the chip "
            "(e.g. UDR, flags that clear on read).")
        f.addRow("", self.live)
        f.addRow("Sampling time (GDB server)", self.sample)
        f.addRow("", self.live_io)
        f.addRow("", note)
        right.addWidget(live)
        right.addStretch(1)

        ok = fixed_button("OK", self.accept)
        ok.setDefault(True)
        lay.addLayout(button_row(ok, fixed_button("Cancel", self.reject)))

    def _browse(self, edit):
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(edit, 1)

        def pick():
            p, _ = QFileDialog.getOpenFileName(self, "Program", edit.text(),
                                               "Programs (*.exe);;All files (*)")
            if p:
                edit.setText(os.path.normpath(p))
        h.addWidget(fixed_button("Browse", pick))
        return w

    def apply(self):
        s = self.s
        s["toolchain"] = self.compiler.value() or s["toolchain"]
        s["atprogram"] = self.atprogram.text().strip()
        s["editor"] = self.editor.text().strip()
        s["code_model"] = self.model.currentData()
        s["clangd"] = self.clangd.text().strip()
        s["font_size"] = self.font_size.value()
        s["programmer"] = self.programmer.text().strip()
        s["serial"] = self.serial.text().strip()
        s["interface"] = self.interface.text().strip()
        s["isp_khz"] = self.isp.value()
        s["ftdi_serial"] = self.ftdi.currentText().strip()
        s["remote_host"] = self.host.text().strip() or "localhost"
        s["remote_port"] = self.port.value()
        s["remote_load"] = self.load.isChecked()
        s["stop_at_main"] = self.main.isChecked()
        s["live_view"] = self.live.isChecked()
        s["live_sample_ms"] = max(1, self.sample.value())
        s["live_io"] = self.live_io.isChecked()


# ── main window ──────────────────────────────────────────────────────────────
LANG_REQUESTS = ("completion", "hover", "signature", "definition", "references", "rename",
                 "code_actions", "format")
SEVERITY_KIND = {1: "error", 2: "warning", 3: "note", 4: "note"}


class LangProxy:
    """What the editors call: the language service of the window, with the pending editor
    changes sent before every request (completion must see the last key)."""

    def __init__(self, main):
        self.main = main

    def __getattr__(self, name):
        svc = self.main.lang
        if svc is None:
            raise AttributeError(name)
        if name in LANG_REQUESTS:
            self.main._flush_lang()
        return getattr(svc, name)


def _msg_text(line):
    m = proj.MSG_RE.match(line.strip())
    return line.strip()[m.end():].strip() if m else line.strip()


def _more_icon():
    """A light double arrow for a toolbar that is too long for the window."""
    pm = QPixmap(48, 48)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor("#e6e6e6"), 5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    for x in (10, 26):
        p.drawPolyline(QPoint(x, 12), QPoint(x + 12, 24), QPoint(x, 36))
    p.end()
    return QIcon(pm)


class MainWindow(QMainWindow):
    def __init__(self, settings, project_path=None):
        super().__init__()
        self.s = settings
        self.project = None
        self.solution = None                # .atsln of the project, or None
        self.session = None
        self.devdb = devices.DeviceDB(PACK_DIR)
        self.lang = None
        self.lang_proxy = LangProxy(self)
        self.lang_dirty = set()             # editors with changes not sent yet
        self.lang_diags = {}                # norm path -> [Diag] of the language service
        self.build_diags = {}               # norm path -> [Diag] of the last build
        self.views = {}                     # norm path -> CodeEditor
        self.hex_windows = {}               # norm path -> HexWindow
        self.own_saves = {}                 # norm path -> time of our own save
        self.bps = {}                       # (norm path, line) -> gdb number or None
        self.bp_paths = {}                  # norm path -> path as written
        self.watches = []
        self.reg_names = []
        self.prev_regs = {}
        self.prev_io = {}
        self.io_items = {}                  # address -> QTreeWidgetItem
        self.pc_location = None             # (norm path, line) of the PC
        self._pc_addr = None
        self.after_build = None
        self.build_hook = None              # told how the next build ends
        self.probe = None                   # a simulator of the project's device (panel)
        self.last_sim = (0, 0.0)            # cycles, wall time (speed display)
        self.runner = Runner(self)
        self.runner.done.connect(self._runner_done)
        self.watcher = QFileSystemWatcher(self)
        self.watcher.fileChanged.connect(self._file_changed)
        self.lang_timer = QTimer(self)
        self.lang_timer.setSingleShot(True)
        self.lang_timer.setInterval(LANG_DELAY_MS)
        self.lang_timer.timeout.connect(self._flush_lang)
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(icon("app"))
        self.setDockNestingEnabled(True)
        self._build_ui()
        self._build_actions()
        self.sim_timer = QTimer(self)
        self.sim_timer.setInterval(SIM_REFRESH_MS)
        self.sim_timer.timeout.connect(self._sim_tick)
        self.watch_specs = {}               # watch expression -> live.WatchSpec or None
        self.live_timer = QTimer(self)
        self.live_timer.setInterval(LIVE_REFRESH_MS)
        self.live_timer.timeout.connect(self._live_tick)
        self.resize(1500, 950)
        if self.s.get("geometry"):
            try:
                self.restoreGeometry(bytes.fromhex(self.s["geometry"]))
            except ValueError:
                pass
        self._build_sim_panel()
        restored = False
        if self.s.get("dock_state"):
            try:
                restored = self.restoreState(bytes.fromhex(self.s["dock_state"]),
                                             DOCK_STATE_VERSION)
            except ValueError:
                pass
        self._sync_panels_action()
        path = project_path or self.s.get("last_project")
        if path and os.path.exists(path):
            self.open_project(path)
        self._update_actions()
        if not restored:
            QTimer.singleShot(0, self._initial_dock_sizes)

    def _initial_dock_sizes(self):
        self.resizeDocks([self.dock_project, self.dock_vars], [LEFT_WIDTH, RIGHT_WIDTH],
                         Qt.Horizontal)
        self.resizeDocks([self.dock_vars, self.dock_regs, self.dock_stack], [300, 330, 260],
                         Qt.Vertical)
        self.resizeDocks([self.dock_out], [240], Qt.Vertical)

    # ── UI ───────────────────────────────────────────────────────────────
    def _build_ui(self):
        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.setDocumentMode(True)
        self.tabs.setMovable(True)
        self.tabs.tabCloseRequested.connect(self._close_tab)
        self.tabs.currentChanged.connect(self._tab_changed)
        self.findbar = FindBar(self.current_view)
        self.findbar.find_in_files.connect(self.find_in_files)
        self.findbar.hide()
        central = QWidget()
        cv = QVBoxLayout(central)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.setSpacing(0)
        cv.addWidget(self.tabs, 1)
        cv.addWidget(self.findbar)
        self.setCentralWidget(central)

        # left: project explorer
        self.files = ExplorerTree()
        self.files.setHeaderHidden(True)
        self.files.itemActivated.connect(self._file_item_activated)
        self.files.setContextMenuPolicy(Qt.CustomContextMenu)
        self.files.customContextMenuRequested.connect(self._files_menu)
        self.size_label = QLabel()
        self.size_label.setFont(mono_font(9))
        self.size_label.setWordWrap(True)       # a long text must not widen the panel
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(4, 4, 4, 4)
        v.addWidget(self.files, 1)
        v.addWidget(self.size_label)
        self.dock_project = self._dock("Project explorer", w, Qt.LeftDockWidgetArea)

        # right: variables, registers, call stack | simulator
        self.vars = value_tree(["Name", "Value"], (130,))
        self.vars.setRootIsDecorated(True)
        self.vars.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.vars.itemDoubleClicked.connect(self._edit_var)
        self.vars.itemChanged.connect(self._var_changed)
        self.vars.setContextMenuPolicy(Qt.CustomContextMenu)
        self.vars.customContextMenuRequested.connect(self._vars_menu)
        self.vars.installEventFilter(self)
        self.locals_item = QTreeWidgetItem(["Locals", ""])
        self.watch_item = QTreeWidgetItem(["Watch", ""])
        for it in (self.locals_item, self.watch_item):
            it.setFlags(Qt.ItemIsEnabled)
            f = it.font(0)
            f.setBold(True)
            it.setFont(0, f)
            self.vars.addTopLevelItem(it)
            it.setExpanded(True)
        self.watch_edit = QLineEdit()
        self.watch_edit.setPlaceholderText("Expression")
        self.watch_edit.returnPressed.connect(self._add_watch)
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(4, 4, 4, 4)
        v.addWidget(self.vars, 1)
        h = QHBoxLayout()
        h.addWidget(self.watch_edit, 1)
        h.addWidget(fixed_button("Add", self._add_watch))
        v.addLayout(h)
        self.dock_vars = self._dock("Variables", w, Qt.RightDockWidgetArea)

        self.regs = value_tree(["Register", "Value"], (90,))
        self.dock_regs = self._dock("Registers", self.regs, Qt.RightDockWidgetArea)

        self.stack = value_tree(["#", "Function", "Location"], (28, 110))
        self.stack.setMinimumHeight(60)
        self.stack.itemActivated.connect(self._select_frame)
        self.dock_stack = self._dock("Call stack", self.stack, Qt.RightDockWidgetArea)

        self.sim_outer = QWidget()
        self.sim_layout = QVBoxLayout(self.sim_outer)
        self.sim_layout.setContentsMargins(0, 0, 0, 0)
        self.sim_inner = None
        self.pins = PinView()
        self.adc_spins = []
        # in a scroll area: the pins and ADC rows must not set the minimum width of the
        # whole right column (it could not be made narrower or moved then)
        sim_scroll = QScrollArea()
        sim_scroll.setWidgetResizable(True)
        sim_scroll.setFrameShape(QFrame.NoFrame)
        sim_scroll.setWidget(self.sim_outer)
        self.dock_sim = self._dock("Simulator", sim_scroll, Qt.RightDockWidgetArea)
        self.tabifyDockWidget(self.dock_stack, self.dock_sim)
        self.dock_stack.raise_()

        # bottom: output tabs
        self.out_tabs = DockTabs(self, self._dock, Qt.BottomDockWidgetArea)
        self.setTabPosition(Qt.BottomDockWidgetArea, QTabWidget.North)
        base = lambda: self.project.dir if self.project else ""
        self.log_build = LogView(lambda: self.project.out_dir(self.cfg()) if self.project else "")
        self.log_prog = LogView(base)
        self.log_dbg = LogView(base)
        for lv in (self.log_build, self.log_prog, self.log_dbg):
            lv.open_location.connect(self.open_file)
        self.problems = value_tree(["Message", "File", "Line"], (620, 160))
        self.problems.itemActivated.connect(self._result_activated)
        self.results = value_tree(["Location", "Text"], (260,))
        self.results.setRootIsDecorated(True)
        self.results.itemActivated.connect(self._result_activated)
        dbgw = QWidget()
        dv = QVBoxLayout(dbgw)
        dv.setContentsMargins(0, 0, 0, 0)
        dv.setSpacing(2)
        dv.addWidget(self.log_dbg, 1)
        self.gdb_cmd = QLineEdit()
        self.gdb_cmd.setFont(mono_font(9))
        self.gdb_cmd.setPlaceholderText("gdb command")
        self.gdb_cmd.returnPressed.connect(self._gdb_command)
        dv.addWidget(self.gdb_cmd)
        self.disasm = QPlainTextEdit()
        self.disasm.setReadOnly(True)
        self.disasm.setFont(mono_font(9))
        self.disasm.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.io = value_tree(["Register", "Address", "Value", "Bits"], (130, 70, 60))
        self.io.setRootIsDecorated(True)
        self.io.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.io.itemDoubleClicked.connect(self._edit_io)
        self.io.itemChanged.connect(self._io_changed)
        self.io.itemExpanded.connect(lambda _it: self._read_io()
                                     if self.session is not None and
                                     self.session.state == "stopped" else None)
        self.io_sizes = {}
        self.out_tabs.addTab(self.log_build, "Build")
        self.out_tabs.addTab(self.problems, "Problems")
        self.out_tabs.addTab(self.results, "Find results")
        self.out_tabs.addTab(self.log_prog, "Programmer")
        self.out_tabs.addTab(dbgw, "Debugger")
        self.out_tabs.addTab(self._build_terminal(), "Terminal")
        self.out_tabs.addTab(self.disasm, "Disassembly")
        self.out_tabs.addTab(self.io, "I/O registers")
        self.claude = claude.ClaudePanel(self)
        self.out_tabs.addTab(self.claude, "Claude", claude.claude_icon(), scroll=True)
        self.dock_out = self.out_tabs.docks[0]
        self.dock_out.raise_()
        self.resizeDocks([self.dock_out], [260], Qt.Vertical)
        self.panel_docks = (self.dock_project, self.dock_vars, self.dock_regs, self.dock_stack,
                            self.dock_sim, *self.out_tabs.docks)
        for d in self.panel_docks:
            d.toggleViewAction().toggled.connect(lambda _v: self._sync_panels_action())

        # status bar
        self.pos_label = QLabel()
        self.lang_label = QLabel()
        self.state_label = QLabel()
        self.target_info = QLabel()
        self.compiler_label = QLabel()
        self.live_label = QLabel()
        for w in (self.live_label, self.pos_label, self.lang_label, self.compiler_label,
                  self.target_info, self.state_label):
            self.statusBar().addPermanentWidget(w)

    def _build_terminal(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(2)
        self.term = QPlainTextEdit()
        self.term.setReadOnly(True)
        self.term.setFont(mono_font(9))
        self.term.setMaximumBlockCount(5000)
        v.addWidget(self.term, 1)
        h = QHBoxLayout()
        h.setContentsMargins(2, 0, 2, 2)
        self.term_usart = QComboBox()
        self.term_usart.setToolTip("Receiving USART")
        self.term_in = QLineEdit()
        self.term_in.setFont(mono_font(9))
        self.term_in.setPlaceholderText("Text to send")
        self.term_in.returnPressed.connect(self._term_send)
        self.term_eol = QComboBox()
        for text, eol in (("No line end", ""), ("LF", "\n"), ("CR", "\r"), ("CR LF", "\r\n")):
            self.term_eol.addItem(text, eol)
        self.term_eol.setCurrentIndex(max(0, self.term_eol.findData(
            self.s.get("terminal_eol", "\n"))))
        self.term_eol.currentIndexChanged.connect(
            lambda _: self.s.__setitem__("terminal_eol", self.term_eol.currentData()))
        h.addWidget(self.term_usart)
        h.addWidget(self.term_in, 1)
        h.addWidget(self.term_eol)
        h.addWidget(fixed_button("Send", self._term_send))
        h.addWidget(fixed_button("Save", self._term_save,
                                 tip="Save the terminal text as .txt or .csv"))
        h.addWidget(fixed_button("Clear", self.term.clear))
        v.addLayout(h)
        return w

    def _dock(self, title, widget, area):
        d = QDockWidget(title, self)
        d.setObjectName("dock_" + title.replace(" ", "_"))
        d.setWidget(widget)
        d.setMinimumWidth(150)
        self.addDockWidget(area, d)
        install_dock_title(d)
        return d

    def _toggle_panels(self):
        """Panels button: show all panels when none is open, otherwise close them all."""
        show = not any(d.toggleViewAction().isChecked() for d in self.panel_docks)
        for d in self.panel_docks:
            d.setVisible(show)
        if show:
            self.dock_stack.raise_()
        self._sync_panels_action()

    def _sync_panels_action(self):
        if hasattr(self, "a_panels"):
            self.a_panels.setChecked(
                any(d.toggleViewAction().isChecked() for d in self.panel_docks))

    def _act(self, text, slot, shortcut=None, ic=None, tip=None):
        a = QAction(text, self)
        if ic:
            a.setIcon(icon(ic))
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
            a.setShortcutContext(Qt.ApplicationShortcut)
        a.setToolTip(f"{tip or text} ({shortcut})" if shortcut else (tip or text))
        a.triggered.connect(slot)
        self.addAction(a)
        return a

    def _edit_act(self, menu, text, method, key):
        """Menu entry for a key the editor handles itself (shown, not a window shortcut)."""
        a = menu.addAction(text, lambda: getattr(self.current_view(), method)()
                           if self.current_view() is not None else None)
        a.setShortcut(QKeySequence(key))
        a.setShortcutContext(Qt.WidgetShortcut)
        return a

    def _build_actions(self):
        A = self._act
        self.a_new = A("New project", self.new_project, "Ctrl+Shift+N", "new")
        self.a_open = A("Open project", self.choose_project, "Ctrl+O", "open")
        self.a_close_project = A("Close project", self.close_project)
        self.a_delete_project = A("Delete project", self.delete_project)
        self.a_save = A("Save", self.save_current, "Ctrl+S", "save")
        self.a_save_all = A("Save all", self.save_all, "Ctrl+Shift+S", "save_all")
        self.a_undo = A("Undo", lambda: self._view_call("undo"), None, "undo",
                        "Undo (Ctrl+Z)")
        self.a_redo = A("Redo", lambda: self._view_call("redo"), None, "redo",
                        "Redo (Ctrl+Y)")
        self.a_add_new = A("Add new file", self.add_new_file, "Ctrl+N", "add_file")
        self.a_add_existing = A("Add existing file", self.add_existing_file, "Shift+Alt+A")
        self.a_properties = A("Project properties", self.project_properties, "Alt+F7",
                              "properties")
        self.a_packs = A("Device packs", self.packs_dialog, None, "packs")
        self.a_external = A("Open in external editor", self.open_external, None)
        self.a_exit = A("Exit", self.close, None, "exit")
        self.a_find = A("Find", lambda: self.findbar.open_bar(False), "Ctrl+F", "find")
        self.a_replace = A("Replace", lambda: self.findbar.open_bar(True), "Ctrl+H")
        self.a_find_files = A("Find in files", self.find_in_files_dialog, "Ctrl+Shift+F")
        self.a_goto_line = A("Go to line", self.go_to_line, "Ctrl+G")
        self.a_def = A("Go to definition", lambda: self._ed_call("go_to_definition"), "F12")
        self.a_refs = A("Find references", lambda: self._ed_call("find_references"),
                        "Shift+F12")
        self.a_rename = A("Rename symbol", self.rename_symbol, "F2")
        self.a_fix = A("Quick fix", self.quick_fix, "Ctrl+.")
        self.a_format = A("Format document", lambda: self._ed_call("format_document"),
                          "Alt+Shift+F")
        self.a_build = A("Build", lambda: self.build(), "F7", "build")
        self.a_rebuild = A("Rebuild", lambda: self.build(rebuild=True), "Ctrl+Alt+F7", "rebuild")
        self.a_clean = A("Clean", self.clean, None, "clean")
        self.a_program = A("Program flash", self.program, "Ctrl+Alt+F5", "program",
                           "Build if needed, erase the chip, program and verify the flash")
        self.a_erase = A("Erase chip", self.erase, None, "erase")
        self.a_fuses = A("Fuses", self.fuses_dialog, None, "fuses")
        self.a_read_eeprom = A("Read EEPROM", self.read_eeprom, None, "fuses")
        self.a_info = A("Device info", self.device_info, None, "info")
        self.a_burn_boot = A("Burn bootloader", self.burn_bootloader, None, None,
                             "Write a bootloader (.hex) with the programmer and set the "
                             "boot fuses")
        self.a_arduinoprog = A("Arduino as programmer", self.arduinoprog_dialog, None, None,
                               "An Arduino Uno / Nano / Leonardo / Micro / Zero as ISP or UPDI "
                               "programmer: wiring, port, install its firmware")
        self.a_dw_on = A("Enable debugWIRE", self.debugwire_enable, None, None,
                         "Program the DWEN fuse (ISP) for debugging with the AVR Dragon")
        self.a_dw_off = A("Disable debugWIRE", self.debugwire_disable, None, None,
                          "Back to ISP: turn debugWIRE off and clear the DWEN fuse")
        self.a_debug = A("Start debugging", self.debug_start_or_continue, "F5", "debug")
        self.a_pause = A("Pause", self.debug_pause, "Ctrl+Alt+Pause", "pause")
        self.a_stop = A("Stop debugging", self.debug_stop, "Shift+F5", "stop")
        self.a_restart = A("Restart", self.debug_restart, "Ctrl+Shift+F5", "restart")
        self.a_over = A("Step over", lambda: self._exec("-exec-next"), "F10", "step_over")
        self.a_into = A("Step into", lambda: self._exec("-exec-step"), "F11", "step_into")
        self.a_out = A("Step out", lambda: self._exec("-exec-finish"), "Shift+F11", "step_out")
        self.a_instr = A("Step instruction", lambda: self._exec("-exec-step-instruction"),
                         "Ctrl+F11", "step_instr")
        self.a_cursor = A("Run to cursor", self.run_to_cursor, "Ctrl+F10", "run_cursor")
        self.a_toggle_bp = A("Toggle breakpoint", self.toggle_bp_at_cursor, "F9", "breakpoint")
        self.a_clear_bps = A("Delete all breakpoints", self.clear_breakpoints,
                             "Ctrl+Shift+F9", "clear_bps")
        self.a_terminal = A("Serial terminal", self.serial_terminal, "Ctrl+Alt+T", "terminal",
                            "Terminal for a serial port (a board's USB serial, ...)")
        self.a_scope = A("Scope / logic analyzer", self.scope_panel, None, "oscilloscope",
                         "Scope (ADS8661W) and 4-channel logic analyzer of the FtdiDebugger")
        self.a_codegen = A("Code generator", self.codegen_panel, None, "codegen",
                           "ATmega328P/PB, Arduino Nano, ATmega32U4 / Leonardo, ATtiny25/45/85, "
                           "ATtiny2313/4313: "
                           "pins and peripherals -> gpio.c/h, uart.c/h, timer.c/h, ...")
        self.a_settings = A("Settings", self.settings_dialog, None, "settings")
        self.a_panels = A("Panels", self._toggle_panels, None, "show_all_objects",
                          "Show / hide the panels (project explorer, variables, registers, "
                          "call stack, simulator, output)")
        self.a_panels.setCheckable(True)
        self.a_about = A("About", self.about, None, "about")

        self.prog_combo = QComboBox()       # the tool for Program, Fuses, Device info, Debug
        self.prog_combo.setToolTip("Tool: it programs the chip and debugs it. The simulator "
                                   "needs none; a bootloader programs only.")
        self.prog_combo.activated.connect(lambda _: self._prog_combo_changed())
        self.cfg_combo = QComboBox()
        self.cfg_combo.setToolTip("Configuration")
        self.cfg_combo.currentTextChanged.connect(self._cfg_changed)
        self.scope_win = None               # the scope window, made when first opened
        self.scope_w = None                 # its panel
        self.codegen_win = None             # the code generator's window
        self.dragon_link = None             # tests: () -> dragon.SimDragonLink
        self.openocd = None                 # QProcess of OpenOCD (SAM debugging)
        self.job = None                     # a Python job (bootloader) is running

        # one action per AI CLI: View menu and a toolbar section of their own
        self.a_claude = QAction(claude.claude_icon(), "Claude", self)
        self.a_claude.setShortcut("Ctrl+Shift+C")
        self.a_claude.setToolTip("Claude (Ctrl+Shift+C)")
        self.a_claude.triggered.connect(self.show_claude)
        self.ai_actions = [self.a_claude]

        def menu(title, items):
            m = self.menuBar().addMenu(title)
            for a in items:
                m.addSeparator() if a is None else m.addAction(a)
            return m
        m = menu("File", [self.a_new, self.a_open])
        self.recent_menu = m.addMenu("Recent projects")
        self.recent_menu.aboutToShow.connect(self._fill_recent)
        m.addAction(self.a_close_project)
        m.addAction(self.a_delete_project)
        for a in (None, self.a_save, self.a_save_all, None, self.a_external, None,
                  self.a_settings, None, self.a_exit):
            m.addSeparator() if a is None else m.addAction(a)
        m = self.menuBar().addMenu("Edit")
        self._edit_act(m, "Undo", "undo", QKeySequence.Undo)
        self._edit_act(m, "Redo", "redo", QKeySequence.Redo)
        m.addSeparator()
        self._edit_act(m, "Cut", "cut", QKeySequence.Cut)
        self._edit_act(m, "Copy", "copy", QKeySequence.Copy)
        self._edit_act(m, "Paste", "paste", QKeySequence.Paste)
        self._edit_act(m, "Select all", "selectAll", QKeySequence.SelectAll)
        m.addSeparator()
        self._edit_act(m, "Toggle comment", "toggle_comment", "Ctrl+/")
        self._edit_act(m, "Duplicate line", "duplicate_line", "Ctrl+D")
        self._edit_act(m, "Complete word", "complete", "Ctrl+Space")
        self._edit_act(m, "Parameter info", "signature_help", "Ctrl+Shift+Space")
        for a in (None, self.a_find, self.a_replace, self.a_find_files, self.a_goto_line):
            m.addSeparator() if a is None else m.addAction(a)
        m = self.view_menu = self.menuBar().addMenu("View")
        for d in self.panel_docks:
            m.addAction(d.toggleViewAction())
        m.addSeparator()
        m.addAction(self.a_panels)
        for a in self.ai_actions:
            m.addAction(a)
        menu("Code", [self.a_def, self.a_refs, None, self.a_rename, self.a_fix,
                      self.a_format])
        menu("Project", [self.a_add_new, self.a_add_existing, None, self.a_properties,
                         self.a_packs])
        menu("Build", [self.a_build, self.a_rebuild, self.a_clean])
        menu("Program", [self.a_program, self.a_erase, self.a_fuses, self.a_read_eeprom,
                         self.a_info, None,
                         self.a_burn_boot, None, self.a_arduinoprog, None, self.a_dw_on,
                         self.a_dw_off])
        menu("Debug", [self.a_debug, self.a_pause, self.a_stop, self.a_restart, None,
                       self.a_over, self.a_into, self.a_out, self.a_instr, self.a_cursor, None,
                       self.a_toggle_bp, self.a_clear_bps])
        menu("Tools", [self.a_codegen, None, self.a_terminal, self.a_scope])
        menu("Help", [self.a_about])

        self._build_toolbars()

    def _build_toolbars(self):
        """One bar per group: each can be dragged by its handle to another place, row or
        side of the window, or out of it.  saveState() keeps the places with the panels'."""
        step = (self.a_over, self.a_into, self.a_out, self.a_instr, self.a_cursor)
        groups = (
            ("file", "File", (self.a_new, self.a_open, self.a_save, self.a_save_all)),
            ("edit", "Undo and redo", (self.a_undo, self.a_redo)),
            ("build", "Build", (self.a_build, self.a_rebuild, self.a_clean)),
            ("tool", "Tool", (self.prog_combo, self.a_program, self.a_erase, self.a_fuses,
                              self.a_read_eeprom, self.a_info, self.a_terminal,
                              self.a_scope, self.a_codegen)),
            ("debug", "Debug", (self.cfg_combo, self.a_debug, self.a_pause, self.a_stop,
                                self.a_restart)),
            ("step", "Stepping", step),
            ("breakpoints", "Breakpoints", (self.a_toggle_bp, self.a_clear_bps)),
            ("view", "Find and panels", (self.a_find, self.a_panels)),
            ("ai", "AI", tuple(self.ai_actions)),       # the AI command line tools
        )
        grip = max(10, self.fontMetrics().height() // 2)     # easy to catch at any DPI
        self.toolbars = []
        for key, title, items in groups:
            tb = QToolBar(title)
            tb.setObjectName("toolbar_" + key)
            tb.setIconSize(QSize(24, 24))
            tb.setStyleSheet(
                "QToolBar { padding: 3px 4px 5px 2px; border-bottom: 1px solid #2c323b; }"
                f"QToolBar::handle:horizontal {{ width: {grip}px; margin: 4px 2px; "
                "background: #343b46; border-radius: 3px; }"
                f"QToolBar::handle:vertical {{ height: {grip}px; margin: 2px 4px; "
                "background: #343b46; border-radius: 3px; }"
                "QToolBar::handle:hover { background: #56606d; }")
            for item in items:
                if isinstance(item, QComboBox):
                    tb.addWidget(item)
                    # a list box does not fit into an upright bar
                    tb.setAllowedAreas(Qt.TopToolBarArea | Qt.BottomToolBarArea)
                else:
                    tb.addAction(item)
            # the button for what does not fit: its own arrow is dark on dark
            more = tb.findChild(QToolButton, "qt_toolbar_ext_button")
            if more is not None:
                more.setIcon(_more_icon())
                more.setToolTip("More buttons")
            self.addToolBar(tb)
            self.toolbars.append(tb)

        self.view_menu.addSeparator()
        m = self.view_menu.addMenu("Toolbars")
        for tb in self.toolbars:
            m.addAction(tb.toggleViewAction())
        m.addSeparator()
        m.addAction("Reset toolbars", self.reset_toolbars)

    def reset_toolbars(self):
        """All bars back into the top row, in their first order; the panels stay."""
        for tb in self.toolbars:
            self.removeToolBar(tb)
        for tb in self.toolbars:
            self.addToolBar(Qt.TopToolBarArea, tb)
            tb.show()

    def _fill_recent(self):
        self.recent_menu.clear()
        for p in self.s.get("recent", []):
            self.recent_menu.addAction(p, lambda p=p: self.open_project(p))
        self.recent_menu.setEnabled(bool(self.s.get("recent")))

    def _update_actions(self):
        has = self.project is not None
        busy = self.runner.busy() or self.job is not None
        sess = self.session
        stopped = sess is not None and sess.state == "stopped"
        running = sess is not None and sess.state == "running"
        ed = self.current_view()
        for a in (self.a_build, self.a_rebuild, self.a_clean):
            a.setEnabled(has and not busy)
        # the Dragon belongs to the debug session while it runs
        usb_free = sess is None or sess.target != "dragon"
        for a in (self.a_program, self.a_erase, self.a_fuses, self.a_read_eeprom, self.a_info,
                  self.a_burn_boot,
                  self.a_dw_on, self.a_dw_off):
            a.setEnabled(has and not busy and usb_free)
        if has and self.project.arm:                # AVR fuses, AVR bootloaders, debugWIRE
            for a in (self.a_fuses, self.a_burn_boot, self.a_dw_on, self.a_dw_off):
                a.setEnabled(False)
        for a in (self.a_add_new, self.a_add_existing, self.a_close_project):
            a.setEnabled(has)
        self.a_delete_project.setEnabled(has and not busy)
        self.a_codegen.setEnabled(has and self._codegen_knows(self.project.device))
        self.a_properties.setEnabled(has and not busy and sess is None)
        self.prog_combo.setEnabled(has and not busy and sess is None)
        self.a_save.setEnabled(ed is not None and ed.is_modified())
        self.a_undo.setEnabled(ed is not None and ed.document().isUndoAvailable())
        self.a_redo.setEnabled(ed is not None and ed.document().isRedoAvailable())
        self.a_save_all.setEnabled(any(v.is_modified() for v in self.views.values()))
        for a in (self.a_find, self.a_replace, self.a_goto_line, self.a_external):
            a.setEnabled(ed is not None)
        self.a_find_files.setEnabled(has)
        for a in (self.a_def, self.a_refs, self.a_rename, self.a_fix, self.a_format):
            a.setEnabled(ed is not None and self.lang is not None)
        self.a_fix.setEnabled(ed is not None and self.lang is not None and
                              self.lang.name == "clangd")
        self.a_format.setEnabled(self.a_fix.isEnabled())
        self.a_debug.setEnabled(has and not busy and (sess is None or stopped))
        if sess is None:
            self.a_debug.setText("Start debugging")
            self.a_debug.setIcon(icon("debug"))
        else:
            self.a_debug.setText("Continue")
            self.a_debug.setIcon(icon("continue"))
        self.a_debug.setToolTip(self.a_debug.text() + " (F5)")
        self.a_pause.setEnabled(running)
        self.a_stop.setEnabled(sess is not None)
        self.a_restart.setEnabled(stopped)
        for a in (self.a_over, self.a_into, self.a_out, self.a_instr):
            a.setEnabled(stopped)
        self.a_cursor.setEnabled(has and not busy and (sess is None or stopped))
        self.cfg_combo.setEnabled(not busy and sess is None)
        if sess is None:
            st = "Building" if busy else ""
        else:
            st = {"starting": "Starting", "running": "Running", "stopped": "Stopped"}.get(
                sess.state, "")
        self.state_label.setText(f"  {st}  " if st else "")
        self.gdb_cmd.setEnabled(stopped)
        sim_on = sess is not None and sess.avr is not None
        for w in (self.term_in, self.term_usart):
            w.setEnabled(sim_on)

    # ── project ──────────────────────────────────────────────────────────
    def cfg(self):
        return self.cfg_combo.currentText() or "Debug"

    def _pkey(self):
        return norm_path(self.project.path) if self.project else ""

    def _pstate(self):
        return self.s.setdefault("projects", {}).setdefault(self._pkey(), {})

    def device(self):
        return self.project.device_info() if self.project else None

    def toolchain(self):
        """The compiler's bin folder: the project's choice, else the one of the settings
        (SAM projects: an ARM toolchain, Studio's or Arduino's)."""
        if self.project is not None and self.project.arm:
            t = self._pstate().get("toolchain")
            if t and proj.gcc_version(t, "arm-none-eabi-"):
                return t
            dev = self.device()
            return proj.find_arm_toolchain(dev.cpu if dev is not None else "")
        if self.project is not None:
            t = self._pstate().get("toolchain")
            if t and proj.gcc_version(t):
                return t
        return self.s["toolchain"]

    def compiler_text(self):
        tc = self.toolchain()
        pre = self.project.prefix if self.project is not None else "avr-"
        ver = proj.gcc_version(tc, pre)
        return f"{pre}gcc {ver} - {proj.toolchain_origin(tc)}" if ver else f"no {pre}gcc"

    def choose_project(self):
        start = os.path.dirname(self.project.path) if self.project else \
            os.path.dirname(self.s.get("last_project") or "")
        path, _ = QFileDialog.getOpenFileName(
            self, "Open project", start,
            "Atmel Studio projects (*.cproj *.atsln);;All files (*)")
        if path:
            self.open_project(path)

    def new_project(self):
        folder = self.s.get("new_folder") or (os.path.dirname(self.project.dir)
                                              if self.project else os.path.expanduser("~"))
        d = dialogs.NewProjectDialog(self.devdb, folder, self.s, self)
        if d.exec_() == QDialog.Accepted and d.path:
            self.s["new_folder"] = os.path.dirname(os.path.dirname(d.path))
            self.open_project(d.path)
            if self.project is not None and d.boot is not None:
                self._pstate()["boot"] = d.boot
                save_settings(self.s)
                self._fill_prog_combo()
                self._build_sim_panel()             # the board's pin names
                self._update_actions()

    def open_project(self, path):
        sln = None
        if path.lower().endswith(".atsln"):
            p = proj.project_from_solution(path)
            if not p:
                QMessageBox.warning(self, APP_NAME, f"No C project found in {path}.")
                return
            sln, path = path, p
        if self.session is not None:
            self.debug_stop()
        try:
            prj = proj.Project(path)
        except proj.ProjectError as e:
            QMessageBox.warning(self, APP_NAME, str(e))
            return
        if not self._maybe_save_all():
            return
        self._save_project_state()
        for i in reversed(range(self.tabs.count())):
            self._close_tab(i, ask=False)
        self.bps.clear()
        self.bp_paths.clear()
        self.lang_diags.clear()
        self.build_diags.clear()
        prj.devdb = self.devdb
        self.project = prj
        self.solution = sln or proj.find_solution(prj.path)
        rec = [p for p in self.s.get("recent", []) if norm_path(p) != norm_path(prj.path)]
        self.s["recent"] = [prj.path] + rec[:9]
        self.s["last_project"] = prj.path
        st = self._pstate()
        self.cfg_combo.blockSignals(True)
        self.cfg_combo.clear()
        self.cfg_combo.addItems(prj.config_names())
        if st.get("config") in prj.config_names():
            self.cfg_combo.setCurrentText(st["config"])
        self.cfg_combo.blockSignals(False)
        for p, line in st.get("breakpoints", []):
            self.bps[(norm_path(p), int(line))] = None
            self.bp_paths[norm_path(p)] = p
        self.watches = list(st.get("watches", []))
        self._fill_watches()
        self.log_build.clear()
        if self.device() is None:
            self.log_build.add(f"The device {prj.device} is in none of the installed device "
                               "packs: Project > Device packs.", "warning")
        self._project_changed()
        opened = st.get("open_files") or [f for f in prj.sources
                                          if os.path.basename(f) == "main.c"]
        for f in opened:
            if os.path.exists(f):
                self.open_file(f)
        save_settings(self.s)

    def close_project(self):
        """Leaves the project (and its solution) without opening another one."""
        if self.project is None:
            return False
        if self.session is not None:
            self.debug_stop()
        if not self._maybe_save_all():
            return False
        self._save_project_state()
        self._clear_project()
        self.s["last_project"] = ""
        save_settings(self.s)
        return True

    def _clear_project(self):
        """No project loaded: the windows, panels and actions as at the start."""
        for i in reversed(range(self.tabs.count())):
            self._close_tab(i, ask=False)
        self.bps.clear()
        self.bp_paths.clear()
        self.lang_diags.clear()
        self.build_diags.clear()
        self.project = None
        self.solution = None
        self.claude.project_changed()
        self.watches = []
        self._fill_watches()
        self.cfg_combo.blockSignals(True)
        self.cfg_combo.clear()
        self.cfg_combo.blockSignals(False)
        self.files.clear()
        self.log_build.clear()
        if self.codegen_win is not None:
            self.codegen_win.shutdown()
            self.codegen_win = None
        self.setWindowTitle(APP_NAME)
        self._start_lang()                  # stops the language server
        self._fill_prog_combo()
        self._build_sim_panel()
        self._build_io_tree()
        self._update_target_info()
        self._show_size()
        self._update_actions()

    def delete_project(self, path=None):
        """Deletes the project's folder from the disk (after asking), and its entry from the
        solution; the solution too when it has no other project."""
        if path is not None and (self.project is None
                                 or norm_path(path) != norm_path(self.project.path)):
            self._activate_project(path)
        if self.project is None or (path is not None and
                                    norm_path(path) != norm_path(self.project.path)):
            return
        prj = self.project
        folder = os.path.normpath(prj.dir)
        sln = self.solution
        drive_root = os.path.splitdrive(folder)[1] in ("", "\\", "/")
        if drive_root or os.path.normcase(folder) == os.path.normcase(
                os.path.normpath(os.path.expanduser("~"))):
            QMessageBox.warning(self, APP_NAME, f"Not deleting {folder}: it is not a project "
                                "folder of its own.")
            return
        box = QMessageBox(QMessageBox.Warning, "Delete project",
                          f"Delete the project {prj.name} from the disk?\n\n"
                          f"The folder {folder} and everything in it is deleted. This cannot "
                          "be undone.", QMessageBox.NoButton, self)
        yes = box.addButton("Delete", QMessageBox.DestructiveRole)
        no = box.addButton("Cancel", QMessageBox.RejectRole)
        box.setDefaultButton(no)
        box.exec_()
        if box.clickedButton() is not yes:
            return
        old_path = prj.path
        if not self.close_project():
            return
        errors = []
        shutil.rmtree(folder, onerror=lambda f, p, e: errors.append(p))
        if os.path.exists(folder):
            QMessageBox.warning(self, APP_NAME, f"Could not delete everything in {folder} "
                                f"(in use?): {errors[0] if errors else ''}")
        if sln and os.path.exists(sln):
            left = proj.remove_from_solution(sln, old_path)
            if not left:
                try:
                    os.remove(sln)
                    sln_dir = os.path.dirname(sln)
                    if not os.listdir(sln_dir):
                        os.rmdir(sln_dir)
                except OSError:
                    pass
        key = norm_path(old_path)
        self.s.get("projects", {}).pop(key, None)
        self.s["recent"] = [p for p in self.s.get("recent", []) if norm_path(p) != key]
        save_settings(self.s)

    def _project_changed(self):
        """After the project was opened or its .cproj changed."""
        prj = self.project
        self.claude.project_changed()
        self.setWindowTitle(f"{prj.name} - {APP_NAME}")
        self._fill_files()
        self._fill_prog_combo()
        self._start_lang()
        self._build_sim_panel()
        self._build_io_tree()
        self._update_target_info()
        self._show_size()
        self._update_actions()
        if self.codegen_win is not None:
            if type(self.codegen_win) is not self._codegen_class(prj.device):
                self.codegen_win.shutdown()         # AVR <-> SAM: the other window
                self.codegen_win = None
            else:
                self.codegen_win.project_changed()

    def _reload_project(self):
        try:
            prj = proj.Project(self.project.path)
        except proj.ProjectError as e:
            QMessageBox.warning(self, APP_NAME, str(e))
            return
        prj.devdb = self.devdb
        self.project = prj
        cur = self.cfg()
        self.cfg_combo.blockSignals(True)
        self.cfg_combo.clear()
        self.cfg_combo.addItems(prj.config_names())
        if cur in prj.config_names():
            self.cfg_combo.setCurrentText(cur)
        self.cfg_combo.blockSignals(False)
        self._project_changed()

    def _fill_files(self):
        """Project explorer: the solution with all its projects and their files; the active
        project (the one that is built and debugged) is bold."""
        prj = self.project
        expanded = {it.data(0, Qt.UserRole) for it in self._tree_items(self.files)
                    if it.data(0, Qt.UserRole + 1) == "project" and it.isExpanded()}
        first = self.files.topLevelItemCount() == 0
        self.files.clear()
        paths = proj.solution_projects(self.solution) if self.solution else []
        if not any(norm_path(p) == norm_path(prj.path) for p in paths):
            paths.append(prj.path)
        top = None
        if self.solution:
            name = os.path.splitext(os.path.basename(self.solution))[0]
            n = len(paths)
            top = QTreeWidgetItem([f"Solution '{name}' ({n} project{'s' if n != 1 else ''})"])
            top.setData(0, Qt.UserRole, self.solution)
            top.setData(0, Qt.UserRole + 1, "solution")
            top.setToolTip(0, self.solution)
            self.files.addTopLevelItem(top)
            top.setExpanded(True)
        for p in paths:
            active = norm_path(p) == norm_path(prj.path)
            other = prj if active else None
            if other is None:
                try:
                    other = proj.Project(p)
                except proj.ProjectError as e:
                    it = QTreeWidgetItem([os.path.splitext(os.path.basename(p))[0]])
                    it.setForeground(0, QColor(COLOR_ERROR))
                    it.setToolTip(0, str(e))
                    it.setData(0, Qt.UserRole, p)
                    it.setData(0, Qt.UserRole + 1, "project")
                    it.setData(0, Qt.UserRole + 2, p)
                    (top.addChild if top else self.files.addTopLevelItem)(it)
                    continue
            root = self._project_item(other, active)
            (top.addChild if top else self.files.addTopLevelItem)(root)
            for it in self._tree_items_of(root):       # folders open (once in the tree)
                if it.data(0, Qt.UserRole + 1) in ("folder", "group"):
                    it.setExpanded(True)
            root.setExpanded(active if first else (active or norm_path(p) in
                                                   {norm_path(x) for x in expanded}))

    @staticmethod
    def _tree_items_of(item):
        stack = [item]
        while stack:
            it = stack.pop()
            yield it
            stack.extend(it.child(i) for i in range(it.childCount()))

    @staticmethod
    def _tree_items(tree):
        stack = [tree.topLevelItem(i) for i in range(tree.topLevelItemCount())]
        while stack:
            it = stack.pop()
            yield it
            stack.extend(it.child(i) for i in range(it.childCount()))

    def _project_item(self, prj, active):
        root = QTreeWidgetItem([f"{prj.name}  ({prj.device})"])
        root.setIcon(0, icon("app"))
        root.setData(0, Qt.UserRole, prj.path)
        root.setData(0, Qt.UserRole + 1, "project")
        root.setData(0, Qt.UserRole + 2, prj.path)
        root.setToolTip(0, prj.path + ("\nActive project" if active else
                                       "\nRight click: Set as active project"))
        if active:
            f = root.font(0)
            f.setBold(True)
            root.setFont(0, f)
        # the files sit in three groups (source, header, other); a group keeps the real
        # sub folders of its files, folders without any file stay directly under the project
        folders = {}
        groups = {}

        def group(kind):
            if kind not in groups:
                it = QTreeWidgetItem([{"src": "Source files", "hdr": "Header files",
                                       "bld": "Build files",
                                       "oth": "Other files"}[kind]])
                it.setIcon(0, icon("open"))
                it.setData(0, Qt.UserRole, prj.dir)
                it.setData(0, Qt.UserRole + 1, "group")
                it.setData(0, Qt.UserRole + 2, prj.path)
                groups[kind] = it
                folders[(kind, "")] = it
            return groups[kind]

        def folder(kind, rel):
            key = (kind, rel)
            if key in folders:
                return folders[key]
            parent = folder(kind, os.path.dirname(rel)) if os.path.dirname(rel) \
                else (group(kind) if kind else root)
            it = QTreeWidgetItem([os.path.basename(rel)])
            it.setIcon(0, icon("open"))
            it.setData(0, Qt.UserRole + 1, "folder")
            it.setData(0, Qt.UserRole, os.path.join(prj.dir, rel))
            it.setData(0, Qt.UserRole + 2, prj.path)
            parent.addChild(it)
            it.setExpanded(True)
            folders[key] = it
            return it

        def kind_of(f):
            ext = os.path.splitext(f)[1]
            base = os.path.basename(f).lower()
            if ext.lower() in (".ld", ".mk", ".xn") or base.startswith("makefile"):
                return "bld"                           # linker script, make file
            return "hdr" if ext in proj.HEADER_EXT else \
                "src" if ext in proj.SOURCE_EXT else "oth"

        # the make files of the configurations and the linker script of the linker flags
        # are shown as well, even when the project file does not list them
        files = list(prj.files)
        have = {norm_path(f) for f in files}
        extra = [os.path.join(prj.dir, "Makefile")]
        extra += [os.path.join(prj.dir, c, "Makefile") for c in prj.config_names()]
        for c in prj.config_names():
            try:
                flags = prj.setting(c, "avrgcc.linker.miscellaneous.LinkerFlags") or \
                    prj.setting(c, "armgcc.linker.miscellaneous.LinkerFlags") or ""
            except Exception:
                flags = ""
            for t in re.findall(r"(?:^|[\s,])-T\s*([^\s,]+)", flags):
                extra.append(os.path.normpath(os.path.join(prj.dir, t.strip('"'))))
        extra += sorted(glob.glob(os.path.join(prj.dir, "eeprom_read_*.eep")))
        for f in extra:
            if os.path.isfile(f) and norm_path(f) not in have:
                have.add(norm_path(f))
                files.append(f)
        cfg = self.cfg() if active else (prj.config_names() or ["Debug"])[0]
        if active and not any(f.lower().endswith(".ld") for f in files):
            dflt = prj.default_linker_script(cfg, self.toolchain())
            if dflt and norm_path(dflt) not in have:    # the script the linker uses itself
                have.add(norm_path(dflt))
                files.append(dflt)

        used = set()                                   # folders that hold a file
        rels = {}
        for f in files:
            try:
                rel = os.path.relpath(f, prj.dir)
            except ValueError:                          # on another drive
                rel = os.path.join("..", os.path.basename(f))
            rels[f] = rel
            d = os.path.dirname(rel)
            while d and not d.startswith(".."):
                used.add(d)
                d = os.path.dirname(d)
        for f in prj.folders:
            f = f.replace("\\", os.sep)
            if f and not f.startswith("..") and f not in used:
                folder("", f)
        for f in sorted(files, key=lambda p: (os.path.dirname(p).lower(),
                                              os.path.basename(p).lower())):
            rel = rels[f]
            d = os.path.dirname(rel)
            k = kind_of(f)
            parent = folder(k, d) if d and not d.startswith("..") else group(k)
            name = os.path.basename(f) if parent is not group(k) or not d \
                or rel.startswith("..") else rel
            if k == "bld" and rel.startswith(".."):     # the linker's own script
                name += "  (default of the linker)"
            it = QTreeWidgetItem([name])
            it.setData(0, Qt.UserRole, f)
            it.setData(0, Qt.UserRole + 1, "file")
            it.setData(0, Qt.UserRole + 2, prj.path)
            it.setToolTip(0, f)
            if not os.path.exists(f):
                it.setForeground(0, QColor(COLOR_ERROR))
            parent.addChild(it)
        for k in ("src", "hdr", "bld", "oth"):          # groups after the empty folders
            if k in groups:
                root.addChild(groups[k])
                groups[k].setExpanded(True)
        outs = prj.output_files(cfg)                    # the results of the build
        if outs:
            og = QTreeWidgetItem([f"Output ({cfg})"])
            og.setIcon(0, icon("open"))
            og.setData(0, Qt.UserRole, prj.out_dir(cfg))
            og.setData(0, Qt.UserRole + 1, "group")
            og.setData(0, Qt.UserRole + 2, prj.path)
            for f in outs:
                it = QTreeWidgetItem([os.path.basename(f)])
                it.setData(0, Qt.UserRole, f)
                text = os.path.splitext(f)[1] in (".hex", ".eep", ".lss", ".map", ".srec")
                it.setData(0, Qt.UserRole + 1, "file" if text else "outfile")
                it.setData(0, Qt.UserRole + 2, prj.path)
                it.setToolTip(0, f)
                og.addChild(it)
            root.addChild(og)
            og.setExpanded(True)
        return root

    def _file_item_activated(self, it, _col=0):
        if it.data(0, Qt.UserRole + 1) == "file":
            self.open_file(it.data(0, Qt.UserRole))

    def _files_menu(self, pos):
        if self.project is None:
            return
        it = self.files.itemAt(pos)
        kind = it.data(0, Qt.UserRole + 1) if it is not None else "project"
        owner = it.data(0, Qt.UserRole + 2) if it is not None else self.project.path
        active = owner is not None and norm_path(owner) == norm_path(self.project.path)
        m = QMenu(self)
        props = lambda: m.addAction(icon("properties"), "Project properties",
                                    self.project_properties)
        if kind == "solution":
            m.addAction("Show in Explorer", lambda: self._explore(self.solution))
            m.addSeparator()
            m.addAction("Close project", self.close_project)
            m.addAction("Delete project", self.delete_project)
            m.addSeparator()
            props()
        elif kind == "outfile":
            path = it.data(0, Qt.UserRole)
            m.addAction("Show in Explorer", lambda: self._explore(path))
        elif kind == "file":
            path = it.data(0, Qt.UserRole)
            if os.path.splitext(path)[1].lower() in (".hex", ".eep"):
                m.addAction("Open in hex viewer", lambda: self.open_hex(path))
                m.addAction("Open as text", lambda: self.open_file(path, as_text=True))
            else:
                m.addAction("Open", lambda: self.open_file(path))
            if active and norm_path(path) in {norm_path(f) for f in self.project.files}:
                m.addAction("Rename", lambda: self.rename_file(path))
                m.addAction("Remove from project", lambda: self.remove_file(path))
            m.addSeparator()
            m.addAction("Show in Explorer", lambda: self._explore(path))
            if active:
                m.addSeparator()
                m.addAction("Close project", self.close_project)
                m.addAction("Delete project", self.delete_project)
                m.addSeparator()
                props()
        elif not active:
            m.addAction("Set as active project", lambda: self._activate_project(owner))
            m.addSeparator()
            m.addAction("Show in Explorer", lambda: self._explore(owner))
            m.addSeparator()
            m.addAction("Delete project", lambda: self.delete_project(owner))
            m.addSeparator()
            m.addAction(icon("properties"), "Project properties",
                        lambda: (self._activate_project(owner),
                                 self.project is not None and norm_path(self.project.path)
                                 == norm_path(owner) and self.project_properties()))
        else:
            where = it.data(0, Qt.UserRole) if kind == "folder" else self.project.dir
            m.addAction(icon("add_file"), "Add new file", lambda: self.add_new_file(where))
            m.addAction("Add existing file", lambda: self.add_existing_file(where))
            m.addSeparator()
            m.addAction("Close project", self.close_project)
            m.addAction("Delete project", self.delete_project)
            m.addSeparator()
            props()
        m.exec_(self.files.viewport().mapToGlobal(pos))

    def _activate_project(self, path):
        """Another project of the solution becomes the one that is built and debugged."""
        sln = self.solution
        self.open_project(path)
        if self.project is not None and norm_path(self.project.path) == norm_path(path) \
                and sln and not self.solution:
            self.solution = sln
            self._fill_files()

    def _explore(self, path):
        if os.name == "nt":
            QProcess.startDetached("explorer", ["/select,", os.path.normpath(path)])

    def _save_project_state(self):
        if self.project is None:
            return
        st = self._pstate()
        st["config"] = self.cfg()
        st["breakpoints"] = [[self.bp_paths.get(k[0], k[0]), k[1]] for k in sorted(self.bps)]
        st["watches"] = list(self.watches)
        st["open_files"] = [self.tabs.widget(i).path for i in range(self.tabs.count())]

    def _cfg_changed(self, _):
        self._fill_files()
        self._show_size()
        self._update_target_info()
        self._start_lang()

    def _debug_target(self):
        """(target, reason): what Debug uses, from the tool - 'sim', 'remote' (GDB server),
        'dragon', 'openocd' or 'ftdiocd'; target is '' with the reason when the tool cannot
        debug this device."""
        if self.project is None:
            return "sim", ""
        kind = self._prog_kind()
        arm = self.project.arm
        if kind == "gdb":
            return "remote", ""
        if kind == "sim" or (kind in ("", "tool") and not self._tool_name()):
            if arm:
                return "", ("SAM devices have no simulator. Debug on the board: choose a "
                            "tool in the toolbar (Atmel-ICE, an Xplained board's EDBG, the "
                            "FtdiDebugger) or a GDB server.")
            return "sim", ""
        if kind == "ftdidbg":
            if arm:
                return "ftdiocd", ""
            return "", ("The FtdiDebugger cannot debug AVRs: its hardware has no debugWIRE "
                        "path, and the debug protocols of UPDI and the megaAVR JTAG are not "
                        "published. It programs them (ISP, TPI, UPDI). Debug in the "
                        "simulator (choose 'Simulator' as the tool) or with the AVR Dragon "
                        "(debugWIRE).")
        if kind in ("bootloader", "arduinoprog"):
            return "", ("A bootloader and the Arduino programmer only program the chip. "
                        "Choose 'Simulator' in the toolbar to debug without hardware, or "
                        "the AVR Dragon (debugWIRE).")
        tool = self._tool_name()                        # an atprogram tool
        if arm:
            return "openocd", ""
        if tool == "avrdragon":
            return "dragon", ""
        return "", (f"SimpleAVR debugs AVRs on the AVR Dragon (debugWIRE) or in the "
                    f"simulator; it has no debugger for the {devices.TOOLS.get(tool, (tool,))[0]}"
                    ". Choose the Dragon or 'Simulator' as the tool.")

    def _tool_name(self):
        """The atprogram tool of the project ('' when none is chosen)."""
        return (self.s.get("programmer") or self.project.tool_name()) if self.project else ""

    def _update_target_info(self):
        if self.project is None:
            self.target_info.setText("")
            self.compiler_label.setText(f"  {self.compiler_text()}  ")
            return
        self.target_info.setText(f"  {self.project.device}  {self.cfg()}  "
                                 f"{self.project.f_cpu(self.cfg()) / 1e6:g} MHz  ")
        self.target_info.setToolTip(self.toolchain())
        self.compiler_label.setText(f"  {self.compiler_text()}  ")
        self.dock_sim.setEnabled(self._debug_target()[0] == "sim")

    def _show_size(self):
        if self.project is None:
            self.size_label.setText("")
            return
        elf = self.project.output(self.cfg(), ".elf")
        if not os.path.exists(elf):
            self.size_label.setText("Not built")
            return
        argv = self.project.size_argv(self.cfg(), self.toolchain())
        p = QProcess()
        p.start(argv[0], argv[1:])
        p.waitForFinished(5000)
        sizes = proj.parse_size(bytes(p.readAllStandardOutput()).decode(errors="replace"),
                                self.device())
        lines = [f"{k:<8}{v[0]:>7} B {v[1]:>5.1f} %" for k, v in sizes.items()]
        self.size_label.setText("\n".join(lines))

    def project_properties(self):
        if self.project is None or self.session is not None:
            return
        d = dialogs.ProjectDialog(self.project, self.devdb, self.cfg(), self,
                                  compiler=self._pstate().get("toolchain", ""),
                                  boot=self._pstate().get("boot"))
        if d.exec_() != QDialog.Accepted:
            return
        old_lang = self.project.lang
        new_name = d.new_name()
        try:
            d.apply()
        except OSError as e:
            QMessageBox.warning(self, APP_NAME, f"Cannot save the project: {e}")
            return
        notes = []
        if self.project.lang != old_lang:           # main.c <-> main.S
            try:
                added, removed = proj.switch_main(self.project, self.project.lang,
                                                  f"{datetime.date.today():%d.%m.%Y}")
                self.project.save()
            except OSError as e:
                QMessageBox.warning(self, APP_NAME, f"Cannot switch the main file: {e}")
                added, removed = [], []
            lang = "assembler" if self.project.lang == "asm" else "C"
            notes.append(f"Language: {lang}" + "".join(
                f"; {os.path.basename(p)} added" for p in added) + "".join(
                f"; {os.path.basename(p)} out of the build (still on the disk)"
                for p in removed))
        if new_name:
            if not self._rename_project(new_name):
                return
            notes.append(f"renamed to {new_name}")
        if d.compiler.value():
            self._pstate()["toolchain"] = d.compiler.value()
        else:
            self._pstate().pop("toolchain", None)
        self._pstate()["boot"] = d.boot_value()
        save_settings(self.s)
        self._reload_project()
        self.statusBar().showMessage("Project saved" + (": " + ", ".join(notes) if notes
                                                        else ""), 8000)

    def _rename_project(self, new_name):
        """The active project gets a new name (.cproj, output files, solution entry); the
        settings SimpleAVR keeps for it move along."""
        old_key = self._pkey()
        try:
            path = proj.rename_project(self.project, new_name, self.solution)
        except proj.ProjectError as e:
            QMessageBox.warning(self, APP_NAME, str(e))
            return False
        projects = self.s.setdefault("projects", {})
        projects[norm_path(path)] = projects.pop(old_key, {})
        self.s["recent"] = [path if norm_path(p) == old_key else p
                            for p in self.s.get("recent", [])]
        if norm_path(self.s.get("last_project") or "") == old_key:
            self.s["last_project"] = path
        if self.codegen_win is not None:            # its settings file was renamed too
            self.codegen_win.path = os.path.splitext(path)[0] + ".codegen.json"
        save_settings(self.s)
        return True

    def packs_dialog(self):
        d = dialogs.PackDialog(self.devdb, self)
        d.exec_()
        if d.changed:
            self.devdb.refresh()
            if self.project is not None:
                self._reload_project()

    # ── project files ────────────────────────────────────────────────────
    NEW_C = "/*\n * {name}\n */\n\n#include <avr/io.h>\n\n"
    NEW_H = "/*\n * {name}\n */\n\n#ifndef {guard}\n#define {guard}\n\n\n\n#endif /* {guard} */\n"
    NEW_S = ("/*\n * {name}\n */\n\n#include <avr/io.h>\n\n        .section .text\n\n")

    def _save_cproj(self):
        try:
            self.project.save()
        except OSError as e:
            QMessageBox.warning(self, APP_NAME, f"Cannot save the project: {e}")
            return False
        self.own_saves[norm_path(self.project.path)] = time.time()
        return True

    def add_new_file(self, folder=None):
        if self.project is None:
            return
        pdir = self.project.dir
        start = folder if isinstance(folder, str) and folder else pdir
        folders = {f for f in self.project.folders if f and not f.startswith("..")}
        folders |= {os.path.relpath(os.path.dirname(f), pdir) for f in self.project.files
                    if os.path.normcase(os.path.dirname(f)).startswith(
                        os.path.normcase(pdir) + os.sep)}
        dlg = dialogs.NewFileDialog(pdir, folders, start, self.project.lang == "asm", self)
        if dlg.exec_() != QDialog.Accepted:
            return
        paths = dlg.paths()
        module = len(paths) == 2
        for path in paths:
            if os.path.exists(path):
                continue
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8", newline="\r\n") as f:
                    f.write(self._new_file_text(path, paths[1] if module else ""))
            except OSError as e:
                QMessageBox.warning(self, APP_NAME, str(e))
                return
        self._add_to_project(paths)
        self.open_file(paths[0])

    def _new_file_text(self, path, header=""):
        """The start of a new file; a module's source file includes its header."""
        name = os.path.basename(path)
        ext = os.path.splitext(name)[1]
        if ext in proj.HEADER_EXT:
            return self.NEW_H.format(name=name,
                                     guard=re.sub(r"\W", "_", name.upper()) + "_")
        if ext in (".c", ".cpp", ".cc"):
            text = self.NEW_C.format(name=name)
        elif ext in (".S", ".s"):
            text = self.NEW_S.format(name=name)
        else:
            return ""
        if self.project.arm:
            text = text.replace("<avr/io.h>", "<sam.h>")
        if header:
            inc = "<sam.h>" if self.project.arm else "<avr/io.h>"
            text = text.replace(f"#include {inc}\n",
                                f"#include {inc}\n#include \"{os.path.basename(header)}\"\n")
        return text

    def add_existing_file(self, folder=None):
        if self.project is None:
            return
        folder = folder if isinstance(folder, str) and folder else self.project.dir
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Add existing file", folder,
            "C files (*.c *.h *.S *.s *.cpp *.hpp *.inc);;All files (*)")
        if not paths:
            return
        out = []
        pdir = os.path.normcase(self.project.dir) + os.sep
        for p in paths:
            p = os.path.normpath(p)
            if not os.path.normcase(p).startswith(pdir):
                dest = os.path.join(folder, os.path.basename(p))
                if QMessageBox.question(
                        self, APP_NAME, f"{p} is outside the project folder. Copy it to "
                        f"{dest}?", QMessageBox.Yes | QMessageBox.No) != QMessageBox.Yes:
                    continue
                if os.path.exists(dest):
                    QMessageBox.warning(self, APP_NAME, f"{dest} exists already.")
                    continue
                try:
                    shutil.copy2(p, dest)
                except OSError as e:
                    QMessageBox.warning(self, APP_NAME, str(e))
                    continue
                p = dest
            out.append(p)
        self._add_to_project(out)

    def _add_to_project(self, paths):
        added = [p for p in paths if self.project.add_file(p)]
        if added and self._save_cproj():
            self._fill_files()
            self._start_lang()
            self.statusBar().showMessage(f"{_n(len(added), 'file')} added", 4000)

    def remove_file(self, path):
        if QMessageBox.question(self, "Remove from project",
                                f"Remove {os.path.basename(path)} from the project? The file "
                                "stays on the disk.", QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) != QMessageBox.Yes:
            return
        self.project.remove_file(path)
        if self._save_cproj():
            self._fill_files()
            self._start_lang()

    def rename_file(self, path):
        old = os.path.basename(path)
        name, ok = QInputDialog.getText(self, "Rename", "New name", text=old)
        name = name.strip()
        if not ok or not name or name == old:
            return
        if any(c in name for c in '\\/:*?"<>|'):
            QMessageBox.warning(self, APP_NAME, "A file name, without a folder.")
            return
        new = os.path.join(os.path.dirname(path), name)
        ed = self.views.get(norm_path(path))
        if ed is not None and ed.is_modified() and ed.save():
            return
        try:
            os.rename(path, new)
        except OSError as e:
            QMessageBox.warning(self, APP_NAME, str(e))
            return
        self.project.rename_file(path, new)
        self._save_cproj()
        if ed is not None:
            self.watcher.removePath(path)
            if self.lang is not None:
                self.lang.close(path)
            del self.views[norm_path(path)]
            ed.path = new
            self.views[norm_path(new)] = ed
            self.watcher.addPath(new)
            i = self.tabs.indexOf(ed)
            self.tabs.setTabText(i, name)
            self.tabs.setTabToolTip(i, new)
        for k in [k for k in self.bps if k[0] == norm_path(path)]:
            self.bps[(norm_path(new), k[1])] = self.bps.pop(k)
        self.bp_paths[norm_path(new)] = new
        self._fill_files()
        self._start_lang()

    # ── language service ─────────────────────────────────────────────────
    def _start_lang(self):
        self._stop_lang()
        prj = self.project
        if prj is None:
            return
        tc = self.toolchain()
        cfg = self.cfg()
        svc = None
        if self.s.get("code_model", "clangd") == "clangd":
            exe = lsp.find_clangd(self.s.get("clangd", ""))
            if exe:
                try:
                    folder = lsp.cache_dir_for(APP_DIR, prj)
                    lsp.write_compile_commands(prj, cfg, tc, folder)
                    svc = lsp.ClangdService(exe, prj.dir, folder, self)
                except OSError as e:
                    self.log_build.add(f"clangd: {e}", "warning")
                    svc = None
        if svc is None:
            svc = lsp.IndexService(prj, cfg, tc, self)
        self._use_lang(svc)

    def _use_lang(self, svc):
        self.lang = svc
        svc.diagnostics.connect(self._lang_diagnostics)
        svc.apply_edit.connect(self.apply_workspace_edit)
        svc.status.connect(lambda t: self.statusBar().showMessage(t, 4000))
        svc.failed.connect(self._lang_failed)
        self.lang_label.setText("  clangd  " if svc.name == "clangd" else "  Symbol index  ")
        for ed in self.views.values():
            ed.lang = self.lang_proxy
            svc.open(ed.path, ed.toPlainText())
        self._update_actions()

    def _stop_lang(self):
        svc, self.lang = self.lang, None
        self.lang_dirty.clear()
        if svc is not None:
            for sig in (svc.diagnostics, svc.apply_edit, svc.status, svc.failed):
                try:
                    sig.disconnect()
                except TypeError:
                    pass
            svc.shutdown()
            svc.deleteLater()
        self.lang_diags.clear()
        for ed in self.views.values():
            ed.lang = None
            self._show_diags(norm_path(ed.path))
        self.lang_label.setText("")

    def _lang_failed(self, why):
        if self.lang is None or self.lang.name != "clangd" or self.project is None:
            return
        self.log_build.add(f"{why}; the built-in symbol index is used.", "warning")
        self._stop_lang()
        self._use_lang(lsp.IndexService(self.project, self.cfg(), self.toolchain(), self))

    def _flush_lang(self):
        self.lang_timer.stop()
        dirty, self.lang_dirty = self.lang_dirty, set()
        if self.lang is None:
            return
        for ed in dirty:
            if norm_path(ed.path) in self.views:
                self.lang.change(ed.path, ed.toPlainText())

    def _text_edited(self, ed):
        if self.lang is not None:
            self.lang_dirty.add(ed)
            self.lang_timer.start()

    def _lang_diagnostics(self, path, diags):
        key = norm_path(path)
        self.lang_diags[key] = diags
        self._show_diags(key)
        self._fill_problems()

    def _diags_for(self, key):
        return self.lang_diags[key] if key in self.lang_diags else self.build_diags.get(key, [])

    def _show_diags(self, key):
        ed = self.views.get(key)
        if ed is not None:
            ed.set_diagnostics(self._diags_for(key))

    def _fill_problems(self):
        self.problems.clear()
        n = {1: 0, 2: 0}
        for key in sorted(set(self.lang_diags) | set(self.build_diags)):
            for d in self._diags_for(key):
                if d.severity > 3:
                    continue
                path = next((f for f in (self.project.files if self.project else [])
                             if norm_path(f) == key), key)
                it = QTreeWidgetItem([d.message, os.path.basename(path), str(d.line + 1)])
                it.setForeground(0, QColor({1: COLOR_ERROR, 2: COLOR_WARNING}.get(
                    d.severity, COLOR_NOTE)))
                it.setToolTip(0, d.message)
                it.setToolTip(1, path)
                it.setData(0, Qt.UserRole, (path, d.line, d.col))
                self.problems.addTopLevelItem(it)
                n[d.severity] = n.get(d.severity, 0) + 1
        i = self.out_tabs.indexOf(self.problems)
        self.out_tabs.setTabText(i, f"Problems ({n[1]}, {n[2]})" if n[1] or n[2] else
                                 "Problems")

    def _result_activated(self, it, _col=0):
        data = it.data(0, Qt.UserRole)
        if data:
            path, line, col = data
            self.open_file(path, line + 1, col)

    def _show_results(self, title, refs):
        self.results.clear()
        top = QTreeWidgetItem([f"{title}: {_n(len(refs), 'place')}", ""])
        f = top.font(0)
        f.setBold(True)
        top.setFont(0, f)
        self.results.addTopLevelItem(top)
        by_file = {}
        for path, line, col, text in refs:
            by_file.setdefault(path, []).append((line, col, text))
        for path in sorted(by_file, key=str.lower):
            fi = QTreeWidgetItem([os.path.relpath(path, self.project.dir)
                                  if self.project else path, ""])
            fi.setToolTip(0, path)
            top.addChild(fi)
            for line, col, text in sorted(by_file[path]):
                it = QTreeWidgetItem([f"{line + 1}:{col + 1}", text.strip()])
                it.setData(0, Qt.UserRole, (path, line, col))
                it.setFont(1, mono_font(9))
                fi.addChild(it)
            fi.setExpanded(True)
        top.setExpanded(True)
        self.out_tabs.show(self.results)
        if len(refs) == 1:
            self.open_file(refs[0][0], refs[0][1] + 1, refs[0][2])

    def _view_call(self, method):
        ed = self.current_view()
        if ed is not None:
            getattr(ed, method)()

    def _ed_call(self, method):
        ed = self.current_view()
        if ed is not None and self.lang is not None:
            getattr(ed, method)()

    def rename_symbol(self):
        ed = self.current_view()
        if ed is None or self.lang is None:
            return
        c = ed.textCursor()
        c.select(QTextCursor.WordUnderCursor)
        word = c.selectedText()
        if not re.match(r"[A-Za-z_]\w*$", word or ""):
            self.statusBar().showMessage("Place the cursor on a name", 4000)
            return
        name, ok = QInputDialog.getText(self, "Rename symbol", f"New name for {word}",
                                        text=word)
        name = name.strip()
        if not ok or name == word:
            return
        if not re.match(r"[A-Za-z_]\w*$", name):
            QMessageBox.warning(self, "Rename symbol", f"{name} is not a C name.")
            return
        ed.rename_symbol(name)

    def quick_fix(self):
        ed = self.current_view()
        if ed is None:
            return
        r = ed.cursorRect()
        ed.code_actions(ed.viewport().mapToGlobal(r.bottomLeft()))

    def apply_workspace_edit(self, edits):
        """{path: [(l0, c0, l1, c1, text)]}: into the editors (files are opened, not
        saved, so the change can be checked and undone)."""
        if not edits:
            self.statusBar().showMessage("Nothing to change", 4000)
            return
        cur = self.current_view()
        n = 0
        for path, lst in edits.items():
            ed = self.views.get(norm_path(path)) or self.open_file(path)
            if ed is None:
                continue
            ed.apply_edits(lst)
            n += len(lst)
        if cur is not None and norm_path(cur.path) in self.views:
            self.tabs.setCurrentWidget(cur)
        self.statusBar().showMessage(f"{_n(n, 'change')} in {_n(len(edits), 'file')} "
                                     "(not saved yet)", 8000)

    # ── find ─────────────────────────────────────────────────────────────
    def find_in_files_dialog(self):
        if self.project is None:
            return
        ed = self.current_view()
        word = ""
        if ed is not None:
            c = ed.textCursor()
            if not c.hasSelection():
                c.select(QTextCursor.WordUnderCursor)
            word = c.selectedText() if "" not in c.selectedText() else ""
        text, ok = QInputDialog.getText(self, "Find in files", "Find in the project files",
                                        text=word or self.findbar.find.text())
        if ok and text:
            self.find_in_files(text, *self.findbar.opts())

    def find_in_files(self, pattern, case, word, regex):
        if self.project is None:
            return
        from simpleavr_editor import make_regex
        rx = make_regex(pattern, case, word, regex)
        if rx is None:
            self.statusBar().showMessage("Bad pattern", 4000)
            return
        refs = []
        for f in self.project.files:
            ed = self.views.get(norm_path(f))
            if ed is not None:
                text = ed.toPlainText()
            else:
                try:
                    with open(f, encoding="utf-8", errors="replace") as fh:
                        text = fh.read().replace("\r\n", "\n")
                except OSError:
                    continue
            for i, line in enumerate(text.split("\n")):
                for m in rx.finditer(line):
                    if m.end() > m.start():
                        refs.append((f, i, m.start(), line))
                        if len(refs) >= 5000:
                            break
        self._show_results(f"“{pattern}”", refs)

    def go_to_line(self):
        ed = self.current_view()
        if ed is None:
            return
        n, ok = QInputDialog.getInt(self, "Go to line", f"Line (1 - {ed.blockCount()})",
                                    ed.cursor_line(), 1, ed.blockCount())
        if ok:
            ed.goto(n)
            ed.setFocus()

    # ── source files ─────────────────────────────────────────────────────
    def _apply_font(self, ed):
        ed.setFont(mono_font(int(self.s.get("font_size", 10))))
        ed.setTabStopDistance(4 * ed.fontMetrics().horizontalAdvance(" "))
        ed._update_margin()

    def open_hex(self, path):
        """A .hex / .eep file in the hex viewer (its own window, one per file)."""
        if not os.path.isfile(path):
            self.statusBar().showMessage(f"File not found: {path}", 5000)
            return None
        key = norm_path(path)
        win = self.hex_windows.get(key)
        if win is None:
            base = size = 0
            what = ""
            dev = self.device()
            if dev is not None and self.project is not None and \
                    norm_path(path).startswith(norm_path(self.project.dir)):
                if path.lower().endswith(".eep"):
                    size, what = dev.eeprom_size, f"EEPROM of the {dev.name}:"
                else:
                    size, what = dev.flash_size, f"Flash of the {dev.name}:"
                    base = dev.flash_start if self.project.arm else 0
            win = hexview.HexWindow(path, self, base, size or 0, what)
            win.finished.connect(lambda _r, k=key: self.hex_windows.pop(k, None))
            self.hex_windows[key] = win
        win.show()
        win.raise_()
        win.activateWindow()
        return win

    def open_file(self, path, line=None, col=0, as_text=False):
        if not path:
            return None
        if not as_text and os.path.splitext(path)[1].lower() in (".hex", ".eep"):
            return self.open_hex(path)
        key = norm_path(path)
        view = self.views.get(key)
        if view is None:
            if not os.path.isfile(path):
                self.statusBar().showMessage(f"File not found: {path}", 5000)
                return None
            view = CodeEditor(path)
            self._apply_font(view)
            view.breakpoint_clicked.connect(self.toggle_breakpoint)
            view.run_to_line.connect(self.run_to_line)
            view.breakpoints_moved.connect(self._bps_moved)
            view.modified_changed.connect(self._modified_changed)
            view.text_edited.connect(self._text_edited)
            view.go_to.connect(lambda p, l, c: self.open_file(p, l, c))
            view.references_found.connect(self._show_results)
            view.edits_requested.connect(self.apply_workspace_edit)
            view.status.connect(lambda t: self.statusBar().showMessage(t, 5000))
            view.cursorPositionChanged.connect(self._cursor_info)
            view.undoAvailable.connect(lambda _on, v=view: self._undo_state(v))
            view.redoAvailable.connect(lambda _on, v=view: self._undo_state(v))
            self.views[key] = view
            idx = self.tabs.addTab(view, os.path.basename(path))
            self.tabs.setTabToolTip(idx, path)
            self.watcher.addPath(path)
            view.set_breakpoints(l for (k, l) in self.bps if k == key)
            if self.pc_location and self.pc_location[0] == key:
                view.set_current(self.pc_location[1])
            if self.lang is not None:
                view.lang = self.lang_proxy
                self.lang.open(path, view.toPlainText())
            self._show_diags(key)
        self.tabs.setCurrentWidget(view)
        if line:
            view.goto(line, col)
        view.setFocus()
        return view

    def _undo_state(self, view):
        if view is self.current_view():
            self.a_undo.setEnabled(view.document().isUndoAvailable())
            self.a_redo.setEnabled(view.document().isRedoAvailable())

    def _tab_changed(self, _):
        self._cursor_info()
        self._update_actions()
        if self.findbar.isVisible():
            self.findbar.update_hits()

    def _cursor_info(self):
        ed = self.current_view()
        if ed is None:
            self.pos_label.setText("")
            return
        c = ed.textCursor()
        self.pos_label.setText(f"  Ln {c.blockNumber() + 1}, Col {c.positionInBlock() + 1}  ")

    def _modified_changed(self, ed, modified):
        i = self.tabs.indexOf(ed)
        if i >= 0:
            self.tabs.setTabText(i, os.path.basename(ed.path) + (" *" if modified else ""))
        self._update_actions()

    def _save_editor(self, ed):
        key = norm_path(ed.path)
        self.own_saves[key] = time.time()
        err = ed.save()
        if err:
            QMessageBox.warning(self, APP_NAME, f"Cannot save {ed.path}: {err}")
            return False
        if ed.path not in self.watcher.files():
            self.watcher.addPath(ed.path)
        if self.lang is not None:
            self._flush_lang()
            self.lang.save(ed.path)
        return True

    def save_current(self):
        ed = self.current_view()
        if ed is not None and ed.is_modified():
            if self._save_editor(ed):
                self.statusBar().showMessage(f"Saved {os.path.basename(ed.path)}", 3000)

    def save_all(self):
        ok = True
        for ed in list(self.views.values()):
            if ed.is_modified():
                ok = self._save_editor(ed) and ok
        return ok

    def _maybe_save(self, eds):
        """Ask about unsaved editors; False when the user cancels."""
        mod = [e for e in eds if e.is_modified()]
        if not mod:
            return True
        names = "\n".join(os.path.basename(e.path) for e in mod)
        r = QMessageBox.question(self, APP_NAME, f"Save the changes?\n\n{names}",
                                 QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
                                 QMessageBox.Save)
        if r == QMessageBox.Cancel:
            return False
        if r == QMessageBox.Save:
            return all(self._save_editor(e) for e in mod)
        return True

    def _maybe_save_all(self):
        return self._maybe_save(list(self.views.values()))

    def _close_tab(self, i, ask=True):
        w = self.tabs.widget(i)
        if w is None:
            return True
        if ask and not self._maybe_save([w]):
            return False
        self.tabs.removeTab(i)
        self.views.pop(norm_path(w.path), None)
        self.lang_dirty.discard(w)
        self.watcher.removePath(w.path)
        if self.lang is not None:
            self.lang.close(w.path)
        w.deleteLater()
        self._update_actions()
        return True

    def _file_changed(self, path):
        key = norm_path(path)
        if key == self._pkey():
            return
        if time.time() - self.own_saves.get(key, 0) < 2.0:
            if path not in self.watcher.files() and os.path.exists(path):
                self.watcher.addPath(path)
            return
        v = self.views.get(key)
        if v is None:
            return
        if path not in self.watcher.files():
            QTimer.singleShot(400, lambda: os.path.exists(path) and self.watcher.addPath(path))
        if not os.path.exists(path):
            return
        if v.is_modified():
            if QMessageBox.question(self, APP_NAME, f"{os.path.basename(path)} was changed "
                                    "outside. Reload it and lose your changes?",
                                    QMessageBox.Yes | QMessageBox.No,
                                    QMessageBox.No) != QMessageBox.Yes:
                return

        def reload():
            v.reload()
            if self.lang is not None:
                self.lang.change(v.path, v.toPlainText())
        QTimer.singleShot(200, reload)

    def show_claude(self):
        self.out_tabs.show(self.claude)
        self.claude.prompt.setFocus()

    def take_external_changes(self, paths):
        """Files the Claude tab changed: reload their editors, refresh the tree."""
        for path in paths:
            key = norm_path(path)
            self.own_saves[key] = time.time()           # no "changed outside" question
            v = self.views.get(key)
            if v is None:
                continue
            if not os.path.exists(path):
                self._close_tab(self.tabs.indexOf(v), ask=False)
            elif v.is_modified():
                self.claude.add(f"  {os.path.basename(path)} has unsaved edits: not "
                                "reloaded")
            else:
                v.reload()
                if self.lang is not None:
                    self.lang.change(v.path, v.toPlainText())
        self._fill_files()

    def open_external(self):
        v = self.current_view()
        if v is not None:
            self.open_in_editor(v.path, v.cursor_line())

    def open_in_editor(self, path, line):
        cmd = self.s.get("editor", "").strip()
        if not cmd:
            os.startfile(path) if hasattr(os, "startfile") else None
            return
        parts = [a.replace("{file}", path).replace("{line}", str(line))
                 for a in shlex.split(cmd, posix=False)]
        exe = parts[0]
        if os.name == "nt" and not os.path.splitext(exe)[1]:
            # code / subl are .cmd files: start them through cmd.exe
            parts = ["cmd", "/c"] + parts
        if not QProcess.startDetached(parts[0], parts[1:]):
            self.statusBar().showMessage(f"Cannot start the editor: {cmd}", 6000)

    def current_view(self):
        w = self.tabs.currentWidget()
        return w if isinstance(w, CodeEditor) else None

    # ── breakpoints ──────────────────────────────────────────────────────
    def toggle_bp_at_cursor(self):
        v = self.current_view()
        if v is not None:
            self.toggle_breakpoint(v.path, v.cursor_line())

    def _bps_moved(self, path, moved):
        """Lines were inserted or deleted above breakpoints: they move with their code."""
        key = norm_path(path)
        old = {k: self.bps.pop(k) for k in list(self.bps) if k[0] == key and k[1] in moved}
        for (k, line), num in old.items():
            self.bps[(k, moved[line])] = num

    def toggle_breakpoint(self, path, line):
        key = (norm_path(path), line)
        self.bp_paths[key[0]] = path
        sess = self.session
        resume = False
        if key in self.bps:
            num = self.bps.pop(key)
            if sess is not None and num:
                resume = sess.pause_for_change()
                sess.cmd(f"-break-delete {num}")
        else:
            self.bps[key] = None
            if sess is not None:
                resume = sess.pause_for_change()
                self._insert_bp(key)
        if resume:
            sess.cmd("-exec-continue")
        self._show_bps(key[0])

    def _insert_bp(self, key):
        path = self.bp_paths.get(key[0], key[0]).replace("\\", "/")
        self.session.cmd(f"-break-insert {c_quote(f'{path}:{key[1]}')}",
                         lambda cls, v, key=key: self._bp_inserted(key, cls, v))

    def _bp_inserted(self, key, cls, v):
        if key not in self.bps:
            return                              # removed meanwhile a
        if cls == "error":
            self.bps.pop(key, None)
            self.log_dbg.add(f"No breakpoint at {os.path.basename(key[0])}:{key[1]}: "
                             f"{v.get('msg', '')}", "error")
            self._show_bps(key[0])
            return
        bk = v.get("bkpt", {})
        num = bk.get("number")
        self.bps[key] = num
        addr = bk.get("addr", "")
        if addr.startswith("0x") and self.session is not None:
            # gdb reports the line asked for; the line of the address is where it stops
            cast = f"(void(*)()){addr}"
            self.session.cmd(f'-data-disassemble -s "{cast}" -e "{cast}+2" -- 1',
                             lambda c, v, key=key, num=num: self._bp_line(key, num, c, v))
        self._show_bps(key[0])

    def _bp_line(self, key, num, cls, v):
        """Move the marker to the line the breakpoint really is on (the next line with
        code, when the line asked for has none)."""
        if cls != "done" or self.bps.get(key) != num:
            return
        try:
            src = v["asm_insns"][0]["src_and_asm_line"]
            line = int(src["line"])
            path = norm_path(src.get("fullname") or src.get("file"))
        except (KeyError, IndexError, TypeError, ValueError):
            return
        if line == key[1] or path != key[0]:
            return
        del self.bps[key]
        new = (key[0], line)
        if new in self.bps:                     # there is one on that line already
            self.session.cmd(f"-break-delete {num}")
        else:
            self.bps[new] = num
        self._show_bps(key[0])

    def _show_bps(self, nkey):
        v = self.views.get(nkey)
        if v is not None:
            v.set_breakpoints(l for (k, l) in self.bps if k == nkey)

    def clear_breakpoints(self):
        sess = self.session
        if sess is not None:
            nums = [n for n in self.bps.values() if n]
            if nums:
                resume = sess.pause_for_change()
                sess.cmd("-break-delete " + " ".join(nums))
                if resume:
                    sess.cmd("-exec-continue")
        keys = {k for k, _ in self.bps}
        self.bps.clear()
        for k in keys:
            self._show_bps(k)

    # ── build ────────────────────────────────────────────────────────────
    def build(self, rebuild=False, then=None):
        if self.project is None or self.runner.busy():
            return
        tc = self.toolchain()
        gcc = self.project.prefix + "gcc"
        if not os.path.exists(proj.tool(tc, gcc)):
            QMessageBox.warning(self, APP_NAME, f"{gcc} was not found. " + (
                "SAM projects need Studio's ARM toolchain or Arduino's (SAMD board "
                "package)." if self.project.arm else
                "Set the toolchain folder in the settings."))
            return
        if not self.save_all():
            return
        self._save_project_state()
        self.out_tabs.setCurrentWidget(self.log_build)
        self.log_build.clear()
        cfg = self.cfg()
        built = self._pstate().setdefault("built_with", {})
        if os.path.normcase(built.get(cfg) or "") != os.path.normcase(tc) and not rebuild:
            rebuild = True
            self.log_build.add("Built with another compiler before (or not known): "
                               "everything is compiled again.", "note")
        built[cfg] = tc
        self.log_build.add(f"{'Rebuild' if rebuild else 'Build'} {self.project.name} "
                           f"({cfg}, {self.project.device}) with {self.compiler_text()} - "
                           f"{datetime.datetime.now():%H:%M:%S}", "step")
        try:
            steps = self.project.build_steps(cfg, tc, rebuild)
            self.project.write_makefile(cfg, tc)
        except (OSError, proj.ProjectError) as e:
            self.log_build.add(str(e), "error")
            return
        self.after_build = then
        self.run_kind = "build"
        self.t_start = time.time()
        try:
            self.runner.line.disconnect()
        except TypeError:
            pass
        self.runner.line.connect(self.log_build.add)
        self.runner.start(steps)
        self._update_actions()

    def clean(self):
        if self.project is None:
            return
        self.out_tabs.setCurrentWidget(self.log_build)
        self.log_build.clear()
        n = 0
        for f in self.project.clean_files(self.cfg()):
            try:
                os.remove(f)
                n += 1
            except OSError as e:
                self.log_build.add(str(e), "error")
        self.log_build.add(f"Clean {self.cfg()}: {n} files deleted", "ok")
        self._show_size()

    def _build_messages(self, output):
        """gcc / ld messages of the build output as Diags per file; (errors, warnings)."""
        self.build_diags = {}
        base = self.project.out_dir(self.cfg())
        errors = warnings = 0
        for line in output.splitlines():
            m = proj.parse_message(line)
            if not m:
                continue
            path, ln, col, kind = m
            sev = 1 if kind in ("error", "fatal error") else 2 if kind == "warning" else 3
            errors += sev == 1
            warnings += sev == 2
            if not os.path.isabs(path):
                path = os.path.normpath(os.path.join(base, path))
            if not os.path.isfile(path):
                continue
            c = max(0, col - 1)
            self.build_diags.setdefault(norm_path(path), []).append(
                Diag(max(0, ln - 1), c, max(0, ln - 1), c, sev, _msg_text(line), "gcc", None))
        for key in self.views:
            self._show_diags(key)
        self._fill_problems()
        return errors, warnings

    def _runner_done(self, ok, output):
        kind = getattr(self, "run_kind", "")
        if kind == "build":
            errors, warnings = self._build_messages(output)
            dt = time.time() - self.t_start
            if ok:
                self.log_build.add(f"Build succeeded: {_n(warnings, 'warning')} ({dt:.1f} s)", "ok")
            else:
                self.log_build.add(f"Build failed: {_n(errors, 'error')}, "
                                   f"{_n(warnings, 'warning')}", "error")
            self._show_size()
            self._fill_files()                          # the new results and make file
            then, self.after_build = self.after_build, None
            self._update_actions()
            hook, self.build_hook = self.build_hook, None
            if hook:
                hook(ok, output)
            if ok and then:
                then()
            return
        cb, self.prog_done = getattr(self, "prog_done", None), None
        self.log_prog.add("Done" if ok else "Failed", "ok" if ok else "error")
        self._update_actions()
        if cb:
            cb(ok, output)

    def _ensure_built(self, then):
        built = self._pstate().get("built_with", {}).get(self.cfg()) or ""
        if self.project.is_up_to_date(self.cfg()) and \
                os.path.normcase(built) == os.path.normcase(self.toolchain()):
            then()
        else:
            self.build(then=then)

    def _atprogram(self, args, label, done=None, interface=None):
        if self.project is None or self.runner.busy() or self.job is not None:
            return
        at = self.s["atprogram"]
        if not at or not os.path.exists(at):
            QMessageBox.warning(self, APP_NAME, "atprogram was not found. Set it in the "
                                "settings.")
            return
        p = self.project
        khz = int(self.s.get("isp_khz") or 0)
        tool_name = self.s.get("programmer") or p.tool_name()
        if self._prog_kind() in ("sim", "gdb"):
            tool_name = ""
        if not tool_name:
            QMessageBox.information(self, APP_NAME, "The project names no programmer. Choose "
                                    "one as the tool on the toolbar (or the Arduino "
                                    "bootloader).")
            self.prog_combo.showPopup()
            return
        iface = interface or self.s.get("interface") or p.tool_interface()
        if not iface:
            iface = self._default_interface(tool_name, iface)
        if p.arm:
            iface = interface or p.tool_interface() or "swd"
            if iface not in ("swd", "jtag"):
                iface = "swd"
        base = proj.atprogram_base(at, tool_name, self.s.get("serial") or p.tool_serial(),
                                   iface, p.device.lower(),
                                   khz * 1000 if khz else p.tool_clock())
        self.out_tabs.setCurrentWidget(self.log_prog)
        self.log_prog.add(f"{label} - {datetime.datetime.now():%H:%M:%S}", "step")
        self.log_prog.add(" ".join(base[1:] + args), "dim")
        self.run_kind = "prog"
        self.prog_done = done
        try:
            self.runner.line.disconnect()
        except TypeError:
            pass
        self.runner.line.connect(lambda t, k: self.log_prog.add(t, k) if k != "step" else None)
        self.runner.start([(label, base + args, p.dir)])
        self._update_actions()

    # ── program with: bootloader or programmer ──────────────────────────
    def _fill_prog_combo(self):
        c = self.prog_combo
        c.blockSignals(True)
        c.clear()
        if self.project is None:
            c.blockSignals(False)
            return
        b = self._pstate().get("boot") or {}
        port = b.get("port", "")
        if not self.project.arm:
            c.addItem("Simulator (no tool)", "sim")
        c.addItem("Bootloader" + (f" ({port})" if port else " (serial port)"), "boot")
        dev = self.device()
        dev_if = {devices.IFACE.get(i, i) for i in (dev.interfaces if dev else [])}
        for key, (label, ifs) in devices.TOOLS.items():
            if not dev_if or dev_if & ifs:
                c.addItem(label, key)
        fk = fdbg.interface_for(dev) if dev is not None else ""
        if fk or b.get("kind") == "ftdidbg":
            c.addItem(f"FtdiDebugger ({(fk or 'not for this device').upper()})", "ftdidbg")
        ak = apg.interface_for(dev) if dev is not None else ""
        if ak or b.get("kind") == "arduinoprog":
            ap_port = self.s.get("arduinoprog_port", "")
            c.addItem(f"Arduino programmer ({(ak or 'not for this device').upper()}"
                      + (f", {ap_port}" if ap_port else "") + ")", "arduinoprog")
        c.addItem(f"GDB server ({self.s['remote_host']}:{self.s['remote_port']})", "gdb")
        kind = b.get("kind")
        if kind == "bootloader":
            c.setCurrentIndex(c.findData("boot"))
        elif kind in ("ftdidbg", "arduinoprog", "sim", "gdb"):
            c.setCurrentIndex(max(0, c.findData(kind)))
        else:
            tool = self.s.get("programmer") or self.project.tool_name()
            i = c.findData(tool) if tool else c.findData("sim")
            if i < 0:
                c.insertItem(0, "Choose a tool", "")
                i = 0
            c.setCurrentIndex(i)
        c.setMinimumContentsLength(min(28, max(len(c.itemText(k)) for k in range(c.count()))))
        c.blockSignals(False)

    def _prog_combo_changed(self):
        key = self.prog_combo.currentData()
        if self.project is None or key is None or key == "":
            return
        st = self._pstate()
        b = dict(st.get("boot") or {})
        if key == "boot":
            b["kind"] = "bootloader"
            st["boot"] = b
            save_settings(self.s)
            if not b.get("port") or not b.get("protocol"):
                self.project_properties()           # board, port, bootloader, baud
            self._fill_prog_combo()
            self._update_target_info()
            self._update_actions()
            return
        if key in ("sim", "gdb"):                   # no tool: the simulator / a GDB server
            b["kind"] = key
            st["boot"] = b
            save_settings(self.s)
            self.statusBar().showMessage("Debug in the simulator; Program needs a tool"
                                         if key == "sim" else
                                         "Debug through the GDB server of the settings; "
                                         "Program needs a tool", 5000)
            self._fill_prog_combo()
            self._update_target_info()
            self._update_actions()
            return
        if key in ("ftdidbg", "arduinoprog"):       # SimpleAVR's own code, not atprogram
            b["kind"] = key
            st["boot"] = b
            save_settings(self.s)
            if key == "arduinoprog" and not self.s.get("arduinoprog_port"):
                self.arduinoprog_dialog()
            self.statusBar().showMessage(f"Tool: {self.prog_combo.currentText()}", 5000)
            self._fill_prog_combo()
            self._update_target_info()
            self._update_actions()
            return
        b["kind"] = "tool"
        st["boot"] = b
        save_settings(self.s)
        if self.s.get("programmer") and self.s["programmer"] != key:
            self.log_prog.add(f"Settings > Programmer ({self.s['programmer']}) overrides the "
                              "project's programmer for every project; it is cleared.",
                              "warning")
            self.s["programmer"] = ""
            save_settings(self.s)
        p = self.project
        iface = self._default_interface(key, p.tool_interface())
        try:
            p.set_tool(key, p.tool_serial(), iface, p.tool_clock())
            self.own_saves[norm_path(p.path)] = time.time()
            p.save()
        except OSError as e:
            QMessageBox.warning(self, APP_NAME, f"Cannot save the project: {e}")
        self.statusBar().showMessage(f"Tool: {self.prog_combo.currentText()} "
                                     f"({iface or 'default interface'})", 5000)
        self._fill_prog_combo()
        self._update_target_info()
        self._update_actions()

    def _default_interface(self, tool, current=""):
        """The project's interface when the tool and the device have it, else the first
        programming interface they share (ISP, UPDI, PDI, TPI, JTAG, SWD)."""
        dev = self.device()
        dev_if = [devices.IFACE.get(i, i) for i in (dev.interfaces if dev else [])]
        tool_if = devices.TOOLS.get(tool, ("", set()))[1]
        ok = [i for i in dev_if if not tool_if or i in tool_if]
        if current and current in ok and current != "debugwire":
            return current
        for i in ("isp", "updi", "pdi", "tpi", "jtag", "swd"):
            if i in ok:
                return i
        return current

    def _board(self):
        """The project's Arduino board when it fits the device: (name, BOARD_INFO entry)
        or ("", None)."""
        if self.project is None:
            return "", None
        name = (self._pstate().get("boot") or {}).get("board", "")
        bd = bootmod.board(name)
        if bd is None or bd[1].lower() != self.project.device.lower():
            return "", None
        return name, bootmod.BOARD_INFO.get(name)

    def _boot(self):
        """The project's bootloader settings when it is programmed through one, else
        None."""
        b = self._pstate().get("boot") or {}
        return b if b.get("kind") == "bootloader" else None

    # ── the FtdiDebugger as programmer ───────────────────────────────────
    def _ftdi(self):
        """True when the project is programmed with SimpleAVR's own programmer code: the
        FtdiDebugger or an Arduino with the programmer firmware (see _prog_kind)."""
        return self._prog_kind() in ("ftdidbg", "arduinoprog")

    def _prog_kind(self):
        if self.project is None:
            return ""
        return (self._pstate().get("boot") or {}).get("kind", "")

    def _prog_name(self):
        return "Arduino programmer" if self._prog_kind() == "arduinoprog" else "FtdiDebugger"

    def _ftdi_device(self):
        """(device, interface) when the FtdiDebugger can program the device, else None
        (after a message)."""
        dev = self.device()
        if dev is None:
            QMessageBox.warning(self, APP_NAME, f"The device {self.project.device} is in no "
                                "installed device pack.")
            return None
        arduino = self._prog_kind() == "arduinoprog"
        kind = (apg if arduino else fdbg).interface_for(dev)
        if not kind:
            QMessageBox.information(self, APP_NAME,
                                    (apg if arduino else fdbg).unsupported_text(dev))
            return None
        if arduino and not self.s.get("arduinoprog_port"):
            self.arduinoprog_dialog()
            if not self.s.get("arduinoprog_port"):
                return None
        if not arduino and kind == "updi" and self.scope_w is not None and \
                self.scope_w.running:
            self.scope_w.stop()                     # UPDI needs channel B
            self.log_prog.add("Scope stopped: UPDI uses channel B of the FtdiDebugger",
                              "warning")
        return dev, kind

    def _ftdi_job(self, label, work, done=None):
        """work(session, log) in a thread with an open FtdiDebugger session."""
        r = self._ftdi_device()
        if r is None:
            return
        dev, kind = r
        serial = self.s.get("ftdi_serial", "")
        if self._prog_kind() == "arduinoprog":
            port = self.s.get("arduinoprog_port", "")
            hz = int(self.s.get("isp_khz") or 0) * 1000 or None

            def fn(log):
                with apg.Session(dev, port, log, hz) as s:
                    work(s, log)
            self._term_release(port)
            self._run_job(f"{label} (Arduino programmer on {port}, {kind.upper()})", fn,
                          lambda ok: (self._term_resume(), done(ok) if done else None))
            return

        def fn(log):
            with fdbg.Session(dev, serial, log) as s:
                work(s, log)
        self._run_job(f"{label} (FtdiDebugger, {kind.upper()})", fn, done)

    def _ftdi_program(self, path=None, then=None):
        r = self._ftdi_device()
        if r is None:
            return
        dev, kind = r
        cfg = self.cfg()
        if kind == "swd":
            self._ftdi_openocd_program(dev, then)
            return
        hexf = path or self.project.output(cfg, ".hex")
        try:
            lo, data = bootmod.read_hex(hexf)
        except (bootmod.BootError, OSError) as e:
            QMessageBox.warning(self, APP_NAME, str(e))
            return
        image = b"\xFF" * lo + bytes(data)
        if len(image) > dev.flash_size:
            QMessageBox.warning(self, APP_NAME, f"{os.path.basename(hexf)} does not fit the "
                                f"flash of the {dev.name}.")
            return
        self._ftdi_job(f"Program {os.path.basename(hexf)}" + ("" if path else f" ({cfg})"),
                       lambda s, log: s.program(image, hexf),
                       (lambda ok: then() if ok else None) if then else None)

    def _ftdi_openocd_program(self, dev, then=None):
        why = ocd.check(dev)
        if why:
            QMessageBox.warning(self, APP_NAME, why)
            return
        exe, scripts = ocd.find_openocd()
        elf = self.project.output(self.cfg(), ".elf")
        argv = ocd.program_argv(dev, exe, scripts, elf, self.s.get("ftdi_serial", ""),
                                "ftdidbg")

        def fn(log):
            import subprocess
            log(" ".join(f'"{a}"' if " " in a else a for a in argv))
            p = subprocess.run(argv, capture_output=True, text=True, timeout=120,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            for line in (p.stdout + p.stderr).splitlines():
                if line.strip():
                    log("OpenOCD: " + line.rstrip())
            if p.returncode:
                raise fdbg.FtdiError(f"OpenOCD ended with {p.returncode}. Channel A of the "
                                     "FtdiDebugger must be on WinUSB (Zadig, interface 0) for "
                                     "OpenOCD.")
        self._run_job(f"Program {os.path.basename(elf)} ({self.cfg()}) with OpenOCD "
                      "(FtdiDebugger, SWD)", fn,
                      (lambda ok: then() if ok else None) if then else None)

    def scope_panel(self):
        """The FtdiDebugger's scope / logic analyzer in a window of its own."""
        if self.scope_win is None:
            import simpleavr_scope
            self.scope_win = simpleavr_scope.ScopeWindow(self.s, self, log=self.log_prog.add)
            self.scope_w = self.scope_win.panel
        w = self.scope_win
        w.show()
        if w.isMinimized():
            w.showNormal()
        w.raise_()
        w.activateWindow()

    @staticmethod
    def _codegen_class(device):
        """The code generator's window class for a device (AVR, classic ATmega, AVR DA / DB /
        DD / DU / EB or SAMD21), or None."""
        import simpleavr_codegen
        import simpleavr_codegen_samd
        import simpleavr_codegen_dx
        import simpleavr_codegen_mega
        if simpleavr_codegen_dx.supported(device):
            import simpleavr_codegen_dx_ui
            return simpleavr_codegen_dx_ui.DxCodeGenWindow
        if simpleavr_codegen_mega.supported(device):
            import simpleavr_codegen_mega_ui
            return simpleavr_codegen_mega_ui.MegaCodeGenWindow
        if not (simpleavr_codegen.supported(device) or simpleavr_codegen_samd.supported(device)):
            return None
        import simpleavr_codegen_samd_ui
        return simpleavr_codegen_samd_ui.window_class(device)

    @staticmethod
    def _codegen_knows(device):
        import simpleavr_codegen
        import simpleavr_codegen_samd
        import simpleavr_codegen_dx
        import simpleavr_codegen_mega
        return simpleavr_codegen.supported(device) or simpleavr_codegen_samd.supported(device) \
            or simpleavr_codegen_dx.supported(device) or simpleavr_codegen_mega.supported(device)

    def codegen_panel(self):
        """The code generator (ATmega328P/PB, Arduino Nano, ATmega32U4 / Leonardo,
        ATtiny25/45/85, ATtiny2313/2313A/4313; ATmega8 / 16 / 32 / 64 / 128 / 48 / 168 / 324 /
        644 / 1284 / 2560; AVR DA / DB / DD / DU / EB; ATSAMD21G18A /
        Arduino MKR WiFi 1010, Arduino Zero) in a window of its own."""
        if self.project is None or not self._codegen_knows(self.project.device):
            QMessageBox.information(self, APP_NAME, "The code generator knows the ATmega328P "
                                    "(plain or on an Arduino Nano), the ATmega328PB, the "
                                    "ATmega32U4 (Arduino Leonardo), the ATtiny25/45/85, "
                                    "the ATtiny2313/2313A/4313, the ATmega8, 16, 32, 64, "
                                    "128, 48, 168, 324, 644, 1284 and 2560, the AVR DA, DB, "
                                    "DD, DU and "
                                    "EB families and the ATSAMD21G18A (Arduino MKR WiFi 1010, "
                                    "Arduino Zero) so far.")
            return
        cls = self._codegen_class(self.project.device)
        if self.codegen_win is not None and type(self.codegen_win) is not cls:
            self.codegen_win.shutdown()
            self.codegen_win = None
        if self.codegen_win is None:
            self.codegen_win = cls(self, self.s)
            self.codegen_win.load_project()
        w = self.codegen_win
        w.show()
        if w.isMinimized():
            w.showNormal()
        w.raise_()
        w.activateWindow()

    def _run_job(self, label, fn, done=None):
        """fn(log) in a thread (bootloader work); its lines go to the Program log."""
        if self.job is not None or self.runner.busy():
            return
        self.out_tabs.setCurrentWidget(self.log_prog)
        self.log_prog.add(f"{label} - {datetime.datetime.now():%H:%M:%S}", "step")
        job = _Job(self)
        job.line.connect(self.log_prog.add)

        def finished(ok, text):
            self.job = None
            if text:
                self.log_prog.add(text, "ok" if ok else "error")
            self.log_prog.add("Done" if ok else "Failed", "ok" if ok else "error")
            self._update_actions()
            if done:
                done(ok)
        job.done.connect(finished)
        self.job = job
        self._update_actions()

        def work():
            try:
                fn(lambda t: job.line.emit(t, "console"))
                job.done.emit(True, "")
            except (bootmod.BootError, dragon.DragonError, OSError, sim.SimError,
                    fdbg.FtdiError) as e:
                job.done.emit(False, str(e))
            except Exception as e:                      # keep the GUI alive
                job.done.emit(False, f"{type(e).__name__}: {e}")
        threading.Thread(target=work, daemon=True).start()

    # ── an Arduino as programmer ─────────────────────────────────────────
    def arduinoprog_dialog(self):
        d = dialogs.ArduinoProgDialog(self.s, self._arduinoprog_install,
                                      self._arduinoprog_test, self)
        d.exec_()
        save_settings(self.s)
        self._fill_prog_combo()
        self._update_actions()

    def _arduinoprog_install(self, board, port):
        if not port:
            QMessageBox.information(self, APP_NAME, "Choose the board's serial port.")
            return
        b = apg.board(board)
        dev = self.devdb.get(b[1]) if b else None
        if dev is None:
            QMessageBox.warning(self, APP_NAME, f"The firmware upload needs the {b[1]} from "
                                "its device pack (Project > Device packs).")
            return
        self._term_release(port)
        self._run_job(f"Install the programmer firmware on the {board} ({port})",
                      lambda log: apg.install_firmware(board, port, dev, log),
                      lambda ok: self._term_resume())

    def _arduinoprog_test(self, port):
        if not port:
            QMessageBox.information(self, APP_NAME, "Choose the board's serial port.")
            return

        def fn(log):
            link = apg.Link(port, log).open()
            link.close()
        self._term_release(port)
        self._run_job(f"Arduino programmer on {port}", fn, lambda ok: self._term_resume())

    # ── serial terminal ──────────────────────────────────────────────────
    def serial_terminal(self):
        if getattr(self, "serial_term", None) is None:
            b = self._pstate().get("boot") or {} if self.project is not None else {}
            self.serial_term = SerialTerminal(self.s, self, default_port=b.get("port", ""))
        t = self.serial_term
        t.show()
        t.raise_()
        t.activateWindow()

    def _term_release(self, port):
        """The bootloader needs the port the terminal may hold."""
        t = getattr(self, "serial_term", None)
        if t is not None and t.release(port):
            self.log_prog.add(f"Serial terminal: {port} released for programming", "dim")

    def _term_resume(self):
        t = getattr(self, "serial_term", None)
        if t is not None:
            t.resume()

    def _boot_limit(self, dev):
        """Byte address where the bootloader starts (the smallest boot section), or
        None."""
        w = dragon._boot_start(dev) if dev is not None else 0
        return w * 2 if w else None

    def program(self):
        if self.project is None:
            return
        cfg = self.cfg()
        b = self._boot()
        if b is not None:
            dev = self.device()
            if dev is None:
                QMessageBox.warning(self, APP_NAME, f"The device {self.project.device} is in "
                                    "no installed device pack.")
                return
            if not b.get("port"):
                QMessageBox.information(self, APP_NAME, "Choose the serial port of the "
                                        "board in Project > Properties.")
                return

            if self._bossa(b, dev):
                def go_bossa():
                    binf = self.project.output(cfg, ".bin")
                    self._term_release(b["port"])
                    self._run_job(
                        f"Program {os.path.basename(binf)} ({cfg}) through the SAM-BA "
                        f"bootloader on {b['port']}",
                        lambda log: bootmod.bossa_upload(b["port"], binf, dev,
                                                         int(b.get("offset") or 0), log),
                        lambda ok: self._term_resume())
                self._ensure_built(go_bossa)
                return

            def go_boot():
                elf = self.project.output(cfg, ".elf")
                _, info = self._board()
                limit = info["boot"] if info and info.get("boot") else self._boot_limit(dev)
                self._term_release(b["port"])
                self._run_job(
                    f"Program {os.path.basename(elf)} ({cfg}) through the bootloader on "
                    f"{b['port']}",
                    lambda log: bootmod.upload(b["port"], sim.load_elf(elf), dev,
                                               b.get("protocol", "auto"), b.get("baud", 0),
                                               True, log, boot_start=limit),
                    lambda ok: self._term_resume())
            self._ensure_built(go_boot)
            return

        if self._ftdi():
            self._ensure_built(self._ftdi_program)
            return

        def go():
            hexf = self.project.output(cfg, ".hex")
            self._atprogram(["program", "-c", "-fl", "-f", hexf, "--format", "hex", "--verify"],
                            f"Program {os.path.basename(hexf)} ({cfg})")
        self._ensure_built(go)

    def _bossa(self, b, dev):
        """True when the bootloader is a SAM-BA one (bossac)."""
        return b.get("protocol") == "bossa" or (b.get("protocol", "auto") == "auto" and
                                                 dev is not None and dev.is_arm)

    def erase(self):
        if self.project is None:
            return
        if self._boot() is not None:
            QMessageBox.information(self, "Erase chip", "A bootloader cannot erase the chip "
                                    "(it rewrites every page it programs). Use a programmer "
                                    "for that (Project > Properties > Program with).")
            return
        if QMessageBox.question(self, "Erase chip", f"Erase the flash and EEPROM of the "
                                f"{self.project.device}?", QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) != QMessageBox.Yes:
            return
        if self._ftdi():
            if self.project.arm and self._prog_kind() == "ftdidbg":
                QMessageBox.information(self, "Erase chip", "SAM: Program erases what it "
                                        "writes; a chip erase through OpenOCD is not offered "
                                        "here.")
                return
            self._ftdi_job("Erase chip", lambda s, log: s.erase())
            return
        self._atprogram(["chiperase"], "Erase chip")

    def device_info(self):
        b = self._boot()
        dev = self.device()
        if b is not None and dev is not None and self._bossa(b, dev):
            self._term_release(b["port"])
            self._run_job(f"Device info through the SAM-BA bootloader on {b['port']}",
                          lambda log: bootmod.bossa_info(b["port"], dev, log),
                          lambda ok: self._term_resume())
            return
        if b is not None and dev is not None:
            def read(log):
                sig = bootmod.read_signature(b["port"], dev, b.get("protocol", "auto"),
                                             b.get("baud", 0), log)
                log(f"Signature {sig.hex(' ').upper()} ({dev.name})")
            self._term_release(b["port"])
            self._run_job(f"Device info through the bootloader on {b['port']}", read,
                          lambda ok: self._term_resume())
            return
        if self._ftdi():
            if dev is not None and dev.is_arm and self._prog_kind() == "ftdidbg":
                QMessageBox.information(self, APP_NAME, "SAM through the FtdiDebugger: "
                                        "OpenOCD reports the device when you program or "
                                        "debug.")
                return

            def info(s, log):
                a = s.a
                if a is not None:
                    vtg, fault = a.target_power()
                    log(f"Target voltage: {'present' if vtg else 'none'}" +
                        (", supply fuse tripped" if fault else ""))
                log(f"Signature {s.check_signature().hex(' ').upper()} ({dev.name})")
            self._ftdi_job("Device info", info)
            return
        self._atprogram(["info"], "Device info")

    # ── bootloader / debugWIRE through the programmer ────────────────────
    def _fuse_field(self, dev, name):
        for r in dev.fuses:
            for f in r.fields:
                if f.name == name:
                    return r, f
        return None, None

    def burn_bootloader(self):
        if self.project is None:
            return
        dev = self.device()
        reg, bootsz = self._fuse_field(dev, "BOOTSZ") if dev else (None, None)
        rreg, bootrst = self._fuse_field(dev, "BOOTRST") if dev else (None, None)
        if bootsz is None or bootrst is None:
            QMessageBox.information(self, "Burn bootloader", f"The {self.project.device} "
                                    "has no boot section (no BOOTSZ / BOOTRST fuses).")
            return
        board, info = self._board()
        start_dir = bootmod.board_bootloader(board) if info else None
        if not start_dir:
            start_dir = ""
            for f in bootmod.find_bootloaders():
                if ("caterina" if dev.name.upper().endswith("U4") else "optiboot") in f.lower():
                    start_dir = os.path.dirname(f)
                    break
        path, _ = QFileDialog.getOpenFileName(self, f"Bootloader for the {board or dev.name}",
                                              start_dir, "Intel HEX (*.hex);;All files (*)")
        if not path:
            return
        try:
            lo, data = bootmod.read_hex(path)
        except (bootmod.BootError, OSError) as e:
            QMessageBox.warning(self, "Burn bootloader", str(e))
            return
        # the boot section: where the file's data in the boot area starts (Arduino's
        # Caterina files hold a program at 0x0 as well)
        starts = sorted((int(m.group(1), 16) * 2, cap, val) for cap, val in bootsz.values
                        if (m := re.search(r"start address=\$([0-9A-Fa-f]+)", cap)))
        boot_lo = None
        if starts:
            boot_lo = next((lo + i for i, x in enumerate(data)
                            if x != 0xFF and lo + i >= starts[0][0]), None)
        sz = None
        for s, cap, val in starts:
            if boot_lo is not None and s <= boot_lo:
                sz = (cap, val)
        if sz is None:
            QMessageBox.warning(self, "Burn bootloader", f"{os.path.basename(path)} has no "
                                f"data in a boot section of the {dev.name} (from "
                                f"0x{starts[0][0] if starts else 0:X}). Is it made for this "
                                "device?")
            return
        if lo + len(data) > dev.flash_size:
            QMessageBox.warning(self, "Burn bootloader", "The file does not fit the flash.")
            return
        box = QMessageBox(
            QMessageBox.Question, "Burn bootloader",
            f"Write {os.path.basename(path)} (bootloader from 0x{boot_lo:X}" +
            (f", a program from 0x{lo:X} too" if lo < boot_lo else "") +
            f") into the {dev.name} with the programmer?\n\n"
            "- The chip is erased first (flash; the EEPROM too unless EESAVE is set).\n"
            f"- Fuses: BOOTSZ = {sz[0]}, BOOTRST = start at the bootloader; the other "
            "fuses stay unless the board's fuses are set below.\n"
            "- The bootloader must be made for the clock of the board (F_CPU) and its baud "
            "rate." + ("\n- Leonardo / Micro: afterwards the reset button starts the "
                       "bootloader on its own COM port for 8 s."
                       if dev.name.upper().endswith("U4") else ""),
            QMessageBox.Yes | QMessageBox.No, self)
        box.setDefaultButton(QMessageBox.No)
        board_cb = None
        if info and info.get("fuses") and all(
                any(r.name.upper() == k for r in dev.fuses) for k in info["fuses"]):
            board_cb = QCheckBox(f"Set the {board} fuses too (" + ", ".join(
                f"{k.lower()} {v:02X}" for k, v in info["fuses"].items()) + ")")
            board_cb.setChecked(True)
            box.setCheckBox(board_cb)
        if box.exec_() != QMessageBox.Yes:
            return
        board_fuses = info["fuses"] if board_cb is not None and board_cb.isChecked() else {}

        def fuses_read(vals):
            if not vals:
                self.log_prog.add("Burn bootloader: the fuses could not be read.", "error")
                return
            new = list(vals)
            for r in dev.fuses:                             # the board's values first
                if r.name.upper() in board_fuses:
                    new[r.offset] = board_fuses[r.name.upper()]
            new[reg.offset] = (new[reg.offset] & ~bootsz.mask) | sz[1]
            new[rreg.offset] &= ~bootrst.mask               # programmed = 0
            if self._ftdi():
                self._ftdi_program(path, lambda: self.write_fuses(new))
                return
            self._atprogram(["program", "-c", "-fl", "-f", path, "--format", "hex",
                             "--verify"], f"Burn bootloader {os.path.basename(path)}",
                            lambda ok, out: self.write_fuses(new) if ok else None)
        self.read_fuses(fuses_read)

    def debugwire_enable(self):
        if self.project is None:
            return
        dev = self.device()
        reg, dwen = self._fuse_field(dev, "DWEN") if dev else (None, None)
        if dwen is None:
            QMessageBox.information(self, "Enable debugWIRE", f"The {self.project.device} "
                                    "has no debugWIRE.")
            return
        if QMessageBox.question(
                self, "Enable debugWIRE",
                f"Program the DWEN fuse of the {dev.name} through ISP?\n\n"
                "- The RESET pin then is the debugWIRE line: no capacitor on RESET, a pull-up "
                "of 10 kOhm or more, nothing else driving it.\n"
                "- ISP no longer works until debugWIRE is disabled again "
                "(Program > Disable debugWIRE).\n"
                "- Switch the target's power off and on afterwards.",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return

        def fuses_read(vals):
            if not vals:
                self.log_prog.add("Enable debugWIRE: the fuses could not be read.", "error")
                return
            new = list(vals)
            new[reg.offset] &= ~dwen.mask                    # programmed = 0
            if new == list(vals):
                self.log_prog.add("DWEN is programmed already.", "ok")
                return
            self.write_fuses(new)
            self.log_prog.add("Now switch the target's power off and on; then debug with "
                              "the target 'AVR Dragon (debugWIRE)'.", "warning")
        self.read_fuses(fuses_read)

    def debugwire_disable(self):
        if self.project is None:
            return
        dev = self.device()
        reg, dwen = self._fuse_field(dev, "DWEN") if dev else (None, None)
        if dwen is None:
            QMessageBox.information(self, "Disable debugWIRE", f"The {self.project.device} "
                                    "has no debugWIRE.")
            return

        def fuses_read(vals):
            if not vals:
                self.log_prog.add("Disable debugWIRE: the fuses could not be read through "
                                  "ISP.", "error")
                return
            new = list(vals)
            new[reg.offset] |= dwen.mask                     # unprogrammed = 1
            if new == list(vals):
                self.log_prog.add("DWEN is not programmed: ISP works.", "ok")
                return
            self.write_fuses(new)

        def disabled(ok, out):
            # the target now answers ISP until its power is switched off
            if ok:
                self.read_fuses(fuses_read)
        self._atprogram(["dwdisable"], "Disable debugWIRE (until the next power cycle)",
                        disabled, interface="debugwire")

    # ── fuses ────────────────────────────────────────────────────────────
    def _fuse_count(self):
        dev = self.device()
        return max((r.offset for r in dev.fuses), default=-1) + 1 if dev else 0

    def read_fuses(self, callback=None):
        n = self._fuse_count()
        if self._ftdi():
            got = []

            def done_ftdi(ok):
                vals = got[0] if ok and got else None
                if vals:
                    self.log_prog.add("Fuses: " + "  ".join(
                        f"{r.name} {vals[r.offset]:02X}" for r in self.device().fuses), "ok")
                    self._pstate()["fuses"] = vals
                if callback:
                    callback(vals)
            self._ftdi_job("Read fuses", lambda s, log: got.append(list(s.read_fuses())),
                           done_ftdi)
            return

        def done(ok, out):
            vals = None
            if ok and n:
                # atprogram prints the fuse bytes as one hex string
                for m in re.finditer(r"\b(?:0x)?([0-9A-Fa-f]+)\b", out):
                    h = m.group(1)
                    if len(h) == 2 * n:
                        vals = [int(h[i:i + 2], 16) for i in range(0, 2 * n, 2)]
                if vals:
                    self.log_prog.add("Fuses: " + "  ".join(
                        f"{r.name} {vals[r.offset]:02X}" for r in self.device().fuses), "ok")
                    self._pstate()["fuses"] = vals
                else:
                    self.log_prog.add(f"No {n} fuse bytes found in the output.", "warning")
            if callback:
                callback(vals)
        self._atprogram(["read", "-fs", "--format", "hex"], "Read fuses", done)

    def read_eeprom(self):
        """Read the EEPROM of the chip into <project>/eeprom_read_NN.eep and show it in the
        hex viewer (a new number each time, nothing is overwritten)."""
        if self.project is None:
            return
        dev = self.device()
        if dev is not None and not dev.eeprom_size:
            QMessageBox.information(self, "Read EEPROM", f"The {self.project.device} has no "
                                    "EEPROM.")
            return
        if self._boot() is not None or self._ftdi():
            QMessageBox.information(self, "Read EEPROM", "Reading the EEPROM needs a "
                                    "programmer of Atmel (Atmel-ICE, Dragon, ...) through "
                                    "atprogram. A bootloader and the FtdiDebugger cannot do "
                                    "it yet.")
            return
        n = 1
        while os.path.exists(os.path.join(self.project.dir, f"eeprom_read_{n:02d}.eep")):
            n += 1
        path = os.path.join(self.project.dir, f"eeprom_read_{n:02d}.eep")

        def done(ok, out):
            if ok and os.path.isfile(path):
                self.log_prog.add(f"EEPROM saved as {os.path.basename(path)}", "ok")
                self._fill_files()
                self.open_hex(path)
        self._atprogram(["read", "-ee", "-f", path, "--format", "hex"], "Read EEPROM", done)

    def write_fuses(self, vals):
        v = "".join(f"{x:02X}" for x in vals)
        if self._ftdi():
            def done_ftdi(ok):
                if ok:
                    self._pstate()["fuses"] = list(vals)
            self._ftdi_job(f"Write fuses {v}", lambda s, log: s.write_fuses(list(vals)),
                           done_ftdi)
            return

        def done(ok, out):
            if ok:
                self._pstate()["fuses"] = list(vals)
        self._atprogram(["write", "-fs", "--values", v, "--verify"], f"Write fuses {v}", done)

    def fuses_dialog(self):
        if self.project is None:
            return
        dev = self.device()
        if dev is None or not dev.fuses:
            QMessageBox.information(self, APP_NAME, f"No fuse description for "
                                    f"{self.project.device} (install its device pack).")
            return
        vals = self._pstate().get("fuses")
        if not vals or len(vals) != self._fuse_count():
            vals = None
        dialogs.FuseDialog(self, dev, vals, self).exec_()

    def debug_start_or_continue(self):
        if self.session is None:
            self.debug_start()
        elif self.session.state == "stopped":
            self._exec("-exec-continue")

    def debug_start(self, run_to=None):
        if self.project is None or self.runner.busy() or self.session is not None:
            return
        cfg = self.cfg()
        if not self.project.has_debug_info(cfg):
            self.log_dbg.add(f"The {cfg} configuration has no debug information (-g): "
                             "no source lines, no variables.", "warning")
        self._ensure_built(lambda: self._start_session(run_to))

    def _start_session(self, run_to=None):
        cfg = self.cfg()
        target, why = self._debug_target()
        if not target:
            QMessageBox.information(self, APP_NAME, why)
            return
        dev = self.device()
        arm = self.project.arm
        if arm:
            gdb = proj.tool(self.toolchain(), "arm-none-eabi-gdb")
            if not os.path.isfile(gdb):
                gdb = next((proj.tool(d, "arm-none-eabi-gdb")
                            for d, _, _ in proj.find_arm_toolchains()
                            if os.path.isfile(proj.tool(d, "arm-none-eabi-gdb"))), "")
        else:
            gdb = proj.find_tool(self.toolchain(), "avr-gdb")
        if not gdb:
            QMessageBox.warning(self, APP_NAME, "No arm-none-eabi-gdb was found." if arm else
                                "No avr-gdb was found (none in the compiler's folder nor in "
                                "another AVR toolchain).")
            return
        if target in ("openocd", "ftdiocd"):
            why = ocd.check(dev) if dev is not None else "The device is in no installed pack."
            if why:
                QMessageBox.warning(self, APP_NAME, why)
                return
            self._start_openocd(dev, gdb, run_to,
                                "ftdidbg" if target == "ftdiocd" else "cmsis")
            return
        if target == "dragon":
            if dev is None or dragon.dwdr_address(dev.mmcu) is None or \
                    "debugwire" not in dev.interfaces:
                QMessageBox.warning(self, APP_NAME, f"The {self.project.device} cannot be "
                                    "debugged over debugWIRE (here).")
                return
        if target == "sim" and self.probe is None:
            QMessageBox.warning(self, APP_NAME, f"The simulator cannot run the "
                                f"{self.project.device}." if dev else
                                f"The device {self.project.device} is in no installed device "
                                "pack.")
            return
        self.log_dbg.clear()
        self.term.clear()
        self.out_tabs.setCurrentIndex(self.out_tabs.indexOf(self.log_dbg.parentWidget()))
        where = {"sim": "simulator", "dragon": "AVR Dragon (debugWIRE)"}.get(
            target, f"GDB server {self.s['remote_host']}:{self.s['remote_port']}")
        self.log_dbg.add(f"Debug {self.project.name} ({cfg}, {self.project.device}) on the "
                         f"{where}", "step")
        self._open_session(gdb, target, (self.s["remote_host"], int(self.s["remote_port"])),
                           bool(self.s["remote_load"]), run_to)

    def _start_openocd(self, dev, gdb, run_to, probe="cmsis"):
        """Start OpenOCD for the probe and the device; the session starts when it listens
        for gdb."""
        exe, scripts = ocd.find_openocd()
        port = ocd.free_port()
        serial = self.s.get("ftdi_serial", "") if probe == "ftdidbg" else \
            self.project.tool_serial()
        argv = ocd.argv(dev, exe, scripts, port, serial, probe)
        self.log_dbg.clear()
        self.term.clear()
        self.out_tabs.setCurrentIndex(self.out_tabs.indexOf(self.log_dbg.parentWidget()))
        self.log_dbg.add(f"Debug {self.project.name} ({self.cfg()}, {self.project.device}) "
                         "with OpenOCD" + (" on the FtdiDebugger (channel A on WinUSB)"
                                           if probe == "ftdidbg" else ""), "step")
        self.log_dbg.add(" ".join(f'"{a}"' if " " in a else a for a in argv), "dim")
        p = QProcess(self)
        p.setProcessChannelMode(QProcess.MergedChannels)
        state = {"up": False}

        def out():
            text = bytes(p.readAllStandardOutput()).decode("utf-8", "replace")
            for line in text.splitlines():
                if line.strip():
                    self.log_dbg.add("OpenOCD: " + line.rstrip(),
                                     "error" if line.startswith("Error") else "dim")
            if not state["up"] and "for gdb connections" in text:
                state["up"] = True
                self._open_session(gdb, "remote", ("127.0.0.1", port), True, run_to)

        def ended(*_):
            if self.openocd is p:
                self.openocd = None
            if not state["up"]:
                self.log_dbg.add("OpenOCD ended before the target was found (probe "
                                 "connected? board powered? device right?)", "error")
            self._update_actions()
        p.readyReadStandardOutput.connect(out)
        p.finished.connect(ended)
        self.openocd = p
        p.start(argv[0], argv[1:])
        self._update_actions()

    def _stop_openocd(self):
        p, self.openocd = self.openocd, None
        if p is not None and p.state() != QProcess.NotRunning:
            p.kill()
            p.waitForFinished(2000)

    def _open_session(self, gdb, target, remote, load, run_to):
        cfg = self.cfg()
        dev = self.device()
        s = DebugSession(gdb, self.project.output(cfg, ".elf"), target,
                         self.project.f_cpu(cfg), remote, load, self._sim_setup, self,
                         device=dev,
                         dragon_serial=self.s.get("serial") or self.project.tool_serial(),
                         dragon_link=self.dragon_link, arm=self.project.arm)
        if target == "dragon":
            self.log_dbg.add("debugWIRE breakpoints are BREAK instructions in the flash: "
                             "each breakpoint set or removed rewrites a flash page "
                             "(about 10000 erase cycles per page).", "warning")
        self.session = s
        s.output.connect(self._gdb_output)
        s.stopped.connect(self._stopped)
        s.running.connect(self._running)
        s.ready.connect(lambda: self._session_ready(run_to))
        s.ended.connect(self._session_ended)
        self.prev_regs = {}
        self.prev_io = {}
        s.start()
        self._update_actions()

    def _sim_setup(self, avr):
        if avr.adc is not None:
            for i, sp in enumerate(self.adc_spins):
                if i < len(avr.adc.values):
                    avr.adc.values[i] = sp.value()
        self.pins.set_avr(avr)
        self.term_usart.clear()
        for u in avr.usarts:
            self.term_usart.addItem(u.label, u)
        self.last_sim = (0, time.time())

    def _session_ready(self, run_to=None):
        s = self.session
        if s is None:
            return
        s.cmd("-data-list-register-names", self._reg_names)
        for key in list(self.bps):
            self.bps[key] = None
            self._insert_bp(key)
        if run_to:
            path, line = run_to
            s.cmd(f"-break-insert -t {c_quote(path.replace(chr(92), '/') + ':' + str(line))}")
            self._exec("-exec-continue")
        elif self.s.get("stop_at_main", True):
            s.cmd("-break-insert -t main")
            self._exec("-exec-continue")
        else:
            self._exec("-exec-continue")
        if s.avr is not None:
            self.sim_timer.start()
        self._apply_live_settings()
        if s.proxy is not None and self.s.get("live_view", True):
            self.log_dbg.add(
                f"Values while running: sampled every {self._sample_ms()} ms. Not a live view: "
                "for every sample the target is stopped, read and started again; "
                "time-critical code is disturbed and changes between samples are not "
                "seen.", "warning")
        self.live_timer.start()

    def _sample_ms(self):
        return max(1, int(self.s.get("live_sample_ms", 100)))

    def _apply_live_settings(self):
        """The sampling of a GDB server session: period and what to read."""
        s = self.session
        if s is None or s.proxy is None:
            return
        on = bool(self.s.get("live_view", True))
        s.proxy.set_period(self._sample_ms() / 1000.0 if on else None)
        ranges = [(sp.addr, min(sp.size, 64)) for sp in self.watch_specs.values() if sp]
        if self.s.get("live_io", False):
            ranges += [tuple((a, b - a)) for a, b in self._io_ranges()]
        s.proxy.set_reads(ranges, regs=not self.project.arm)

    def _reg_names(self, cls, v):
        if cls == "done":
            self.reg_names = v.get("register-names", [])

    def _exec(self, command):
        s = self.session
        if s is None or s.state != "stopped":
            return
        s.cmd(command, self._exec_result)

    def _exec_result(self, cls, v):
        if cls == "error":
            self.log_dbg.add(v.get("msg", "error"), "error")
            self.statusBar().showMessage(v.get("msg", ""), 6000)

    def _running(self):
        self._set_pc(None)
        self.statusBar().showMessage("Running")
        self._update_actions()

    def debug_pause(self):
        if self.session is not None:
            self.session.pause()

    def debug_stop(self):
        if self.session is not None:
            self.session.quit()

    def debug_restart(self):
        s = self.session
        if s is None or s.state != "stopped":
            return
        s.console("monitor reset")
        s.console("flushregs")
        self.prev_regs = {}
        self.prev_io = {}
        if self.s.get("stop_at_main", True):
            s.cmd("-break-insert -t main")
            self._exec("-exec-continue")
        else:
            s.cmd("-stack-info-frame", lambda c, v: self._stopped(
                {"reason": "restart", "frame": v.get("frame", {})}) if c == "done" else None)

    def run_to_cursor(self):
        v = self.current_view()
        if v is not None:
            self.run_to_line(v.path, v.cursor_line())

    def run_to_line(self, path, line):
        s = self.session
        if s is None:
            self.debug_start(run_to=(path, line))
            return
        if s.state != "stopped":
            return
        s.cmd(f"-break-insert -t {c_quote(path.replace(chr(92), '/') + ':' + str(line))}",
              self._exec_result)
        self._exec("-exec-continue")

    def _session_ended(self, why):
        self._stop_openocd()
        self.sim_timer.stop()
        self.live_timer.stop()
        self.live_label.setText("")
        self.watch_specs.clear()
        self._sim_tick()
        self.log_dbg.add(why, "dim")
        self.session = None
        self.pins.set_avr(None)
        self.term_usart.clear()
        self._set_pc(None)
        for k in self.bps:
            self.bps[k] = None
        self.stack.clear()
        self._clear_children(self.locals_item)
        self.statusBar().showMessage("Debugging ended", 4000)
        self._update_actions()

    def _gdb_output(self, text, kind):
        if kind == "log":
            if text.startswith("warning") or "rror" in text:
                self.log_dbg.add(text, "warning")
            return
        self.log_dbg.add(text, {"console": "", "target": "target", "error": "error",
                                "cmd": "cmd"}.get(kind, ""))

    def _gdb_command(self):
        text = self.gdb_cmd.text().strip()
        if not text or self.session is None:
            return
        self.gdb_cmd.clear()
        if text.startswith("-"):
            self.log_dbg.add(text, "cmd")
            self.session.cmd(text, lambda c, v: self.log_dbg.add(f"^{c} {v}", "dim"))
        else:
            self.session.console(text, lambda c, v: self.log_dbg.add(v.get("msg", ""), "error")
                                 if c == "error" else self._refresh())

    STOP_TEXT = {"breakpoint-hit": "Breakpoint", "end-stepping-range": "Step",
                 "function-finished": "Step out", "location-reached": "Location reached",
                 "restart": "Reset"}

    def _stopped(self, rec):
        self._update_actions()
        reason = rec.get("reason", "")
        if reason.startswith("exited"):
            self.statusBar().showMessage("The program exited")
            self.log_dbg.add("The program exited", "warning")
            return
        frame = rec.get("frame", {})
        if reason == "signal-received":
            sig = rec.get("signal-name", "")
            text = {"SIGINT": "Paused", "SIGTRAP": "BREAK instruction",
                    "SIGILL": "Simulator stopped: instruction it cannot run"}.get(sig, sig)
        else:
            text = self.STOP_TEXT.get(reason, reason or "Stopped")
        where = self._show_frame(frame, top=True)
        t = self.session.sim_time() if self.session else None
        tt = f"   t = {t:.6f} s" if t is not None else ""
        self.statusBar().showMessage(f"{text}: {where}{tt}")
        if reason == "signal-received" and rec.get("signal-name") == "SIGILL":
            self.log_dbg.add(text, "error")
        self._refresh(frame)

    def _show_frame(self, frame, top=True):
        func = frame.get("func", "??")
        addr = frame.get("addr", "")
        full = frame.get("fullname") or frame.get("file")
        line = int(frame.get("line", 0) or 0)
        if full and line and os.path.exists(full):
            key = norm_path(full)
            if top:
                self._set_pc((key, line))
            view = self.open_file(full)
            if view is not None:
                if top:
                    view.set_current(line)
                else:
                    view.set_current(self.pc_location[1] if self.pc_location and
                                     self.pc_location[0] == key else None, line)
            return f"{func}  {os.path.basename(full)}:{line}"
        if top:
            self._set_pc(None)
            self.out_tabs.setCurrentWidget(self.disasm)
        return f"{func} at {addr} (no source)"

    def _set_pc(self, loc):
        """Remember the PC location; other files lose their markers."""
        self.pc_location = loc
        for key, v in self.views.items():
            if (loc is None or key != loc[0]) and (v.current or v.frame_line):
                v.current = v.frame_line = None
                v._update_lines()

    def _refresh(self, frame=None):
        s = self.session
        if s is None or s.state != "stopped":
            return
        s.cmd("-stack-list-frames", self._fill_stack)
        s.cmd("-stack-list-variables --all-values", self._fill_locals)
        self._eval_watches()
        s.cmd("-data-list-register-values x", self._fill_regs)
        self._read_io()
        s.cmd('-data-disassemble -s $pc -e "$pc+2" -- 0', self._disasm_start)

    def _fill_stack(self, cls, v):
        self.stack.clear()
        if cls != "done":
            return
        frames = v.get("stack", [])
        for item in frames:
            f = item.get("frame", item)
            loc = f"{os.path.basename(f['file'])}:{f.get('line', '')}" if f.get("file") \
                else f.get("addr", "")
            it = QTreeWidgetItem([f.get("level", ""), f.get("func", "??"), loc])
            it.setData(0, Qt.UserRole, f)
            self.stack.addTopLevelItem(it)

    def _select_frame(self, item, _col=0):
        s = self.session
        if s is None or s.state != "stopped":
            return
        f = item.data(0, Qt.UserRole) or {}
        level = f.get("level", "0")
        s.cmd(f"-stack-select-frame {level}")
        s.cmd(f"-stack-list-variables --thread 1 --frame {level} --all-values",
              self._fill_locals)
        self._show_frame(f, top=(level == "0"))

    @staticmethod
    def _clear_children(item):
        for i in reversed(range(item.childCount())):
            item.removeChild(item.child(i))

    def _fill_locals(self, cls, v):
        self.vars.blockSignals(True)
        old = {self.locals_item.child(i).text(0): self.locals_item.child(i).text(1)
               for i in range(self.locals_item.childCount())}
        self._clear_children(self.locals_item)
        if cls == "done":
            for var in v.get("variables", []):
                name = var.get("name", "")
                val = var.get("value", "")
                it = QTreeWidgetItem([name, val])
                it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsEditable)
                it.setData(0, Qt.UserRole, ("local", name))
                it.setToolTip(1, val)
                if name in old and old[name] != val:
                    it.setForeground(1, QColor(COLOR_CHANGED))
                self.locals_item.addChild(it)
        self.locals_item.setExpanded(True)
        self.vars.blockSignals(False)

    def _fill_watches(self):
        self.vars.blockSignals(True)
        self._clear_children(self.watch_item)
        for w in self.watches:
            it = QTreeWidgetItem([w, ""])
            it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsEditable)
            it.setData(0, Qt.UserRole, ("watch", w))
            self.watch_item.addChild(it)
        self.watch_item.setExpanded(True)
        self.vars.blockSignals(False)

    def _eval_watches(self):
        s = self.session
        for i in range(self.watch_item.childCount()):
            it = self.watch_item.child(i)
            if s is None:
                continue
            s.cmd(f"-data-evaluate-expression {c_quote(it.text(0))}",
                  lambda cls, v, it=it: self._watch_value(it, cls, v))
            self._resolve_watch(it.text(0))

    def _resolve_watch(self, expr):
        """Address, size and type of a watch (gdb, program stopped) for the values while
        it runs. Not possible for values in registers or flash, or for expressions."""
        s = self.session
        if s is None or not self.s.get("live_view", True):
            return
        unsigned_char = self.project is not None and \
            "-funsigned-char" in self.project.compile_flags(self.cfg())

        def got_addr(cls, v):
            addr = live.parse_address(v.get("value"), self.project.arm) \
                if cls == "done" else None
            if addr is None:
                self._set_spec(expr, None)
                return
            s.cmd(f"-data-evaluate-expression {c_quote(f'sizeof({expr})')}",
                  lambda c, v2: got_size(addr, c, v2))

        def got_size(addr, cls, v):
            try:
                size = int(v.get("value", "0"), 0) if cls == "done" else 0
            except ValueError:
                size = 0
            if size <= 0:
                self._set_spec(expr, None)
                return
            s.capture(f"ptype {expr}", lambda c, text: self._set_spec(
                expr, live.WatchSpec(addr, size, live.type_kind(
                    text.splitlines()[0] if text else "", unsigned_char))
                if c == "done" else None))
        s.cmd(f"-data-evaluate-expression {c_quote(f'&({expr})')}", got_addr)

    def _set_spec(self, expr, spec):
        self.watch_specs[expr] = spec
        self._apply_live_settings()

    def _watch_value(self, it, cls, v):
        try:
            self.vars.blockSignals(True)
            val = v.get("value", "") if cls == "done" else v.get("msg", "")
            old = it.text(1)
            it.setText(1, val)
            it.setToolTip(1, val)
            it.setForeground(1, QColor(COLOR_ERROR if cls != "done" else
                                       COLOR_CHANGED if old and old != val else "#e2e5e9"))
        except RuntimeError:
            pass                                    # item was removed
        finally:
            self.vars.blockSignals(False)

    def _add_watch(self):
        text = self.watch_edit.text().strip()
        if not text:
            return
        self.watch_edit.clear()
        self.watches.append(text)
        self._fill_watches()
        if self.session is not None and self.session.state == "stopped":
            self._eval_watches()

    def _remove_watch(self, item):
        data = item.data(0, Qt.UserRole)
        if data and data[0] == "watch":
            idx = self.watch_item.indexOfChild(item)
            if 0 <= idx < len(self.watches):
                del self.watches[idx]
            self._fill_watches()
            if self.session is not None and self.session.state == "stopped":
                self._eval_watches()

    def _vars_menu(self, pos):
        it = self.vars.itemAt(pos)
        m = QMenu(self)
        if it is not None and it.data(0, Qt.UserRole):
            kind, name = it.data(0, Qt.UserRole)
            if kind == "local":
                m.addAction("Watch", lambda: (self.watches.append(name), self._fill_watches(),
                                              self._eval_watches()))
            m.addAction("Change value", lambda: self._edit_var(it, 1))
            if kind == "watch":
                m.addAction("Remove", lambda: self._remove_watch(it))
        if m.actions():
            m.exec_(self.vars.viewport().mapToGlobal(pos))

    def eventFilter(self, obj, event):
        if obj is self.vars and event.type() == QEvent.KeyPress and \
                event.key() == Qt.Key_Delete:
            it = self.vars.currentItem()
            if it is not None:
                self._remove_watch(it)
                return True
        return super().eventFilter(obj, event)

    def _edit_var(self, item, col):
        if not item.data(0, Qt.UserRole) or self.session is None or \
                self.session.state != "stopped":
            return
        self.vars.editItem(item, 1)

    def _var_changed(self, item, col):
        if col != 1 or not item.data(0, Qt.UserRole) or self.session is None:
            return
        _, name = item.data(0, Qt.UserRole)
        expr = f"{name}={item.text(1)}"
        self.session.cmd(f"-data-evaluate-expression {c_quote(expr)}",
                         lambda c, v: (self._exec_result(c, v), self._refresh()))

    def _fill_regs(self, cls, v):
        if cls != "done":
            return
        vals = {}
        for r in v.get("register-values", []):
            n = int(r.get("number", -1))
            if 0 <= n < len(self.reg_names):
                try:
                    vals[self.reg_names[n]] = int(r.get("value", "0"), 16)
                except ValueError:
                    pass
        self._show_regs(vals)

    def _show_regs(self, vals):
        """vals: {'r0'..'r31', 'SREG', 'SP', 'pc'} -> the Registers panel (rows kept, so
        the view does not jump while the values change)."""
        rows = []
        if self.project is not None and self.project.arm:
            rows = self._arm_reg_rows(vals)
            vals = {}
        pc = vals.get("pc", vals.get("PC2", 0))
        if not rows:
            rows.append(("PC", f"0x{pc:04X}"))
        if vals:
            rows.append(("SP", f"0x{vals.get('SP', 0) & 0xFFFF:04X}"))  # gdb adds 0x800000
            sreg = vals.get("SREG", 0)
            flags = "".join(c if sreg >> (7 - i) & 1 else "-"
                            for i, c in enumerate("ITHSVNZC"))
            rows.append(("SREG", f"0x{sreg:02X}  {flags}"))
            for name, lo in (("X", 26), ("Y", 28), ("Z", 30)):
                rows.append((name, f"0x{vals.get(f'r{lo + 1}', 0) << 8 | vals.get(f'r{lo}', 0):04X}"))
            for i in range(32):
                x = vals.get(f"r{i}", 0)
                rows.append((f"r{i}", f"0x{x:02X}  {x:3d}"))
        if self.session and self.session.avr is not None:
            a = self.session.avr
            rows.append(("Cycles", f"{a.cycles}"))
            rows.append(("Time", f"{a.sim_time() * 1e3:.4f} ms"))
        same = self.regs.topLevelItemCount() == len(rows)
        if not same:
            self.regs.clear()
        for i, (name, text) in enumerate(rows):
            it = self.regs.topLevelItem(i) if same else QTreeWidgetItem([name, text])
            it.setText(0, name)
            it.setText(1, text)
            changed = self.prev_regs and self.prev_regs.get(name) not in (None, text) and \
                name not in ("Cycles", "Time")
            it.setForeground(1, QColor(COLOR_CHANGED if changed else "#e2e5e9"))
            if not same:
                self.regs.addTopLevelItem(it)
        self.prev_regs = dict(rows)

    @staticmethod
    def _arm_reg_rows(vals):
        """Cortex-M: pc, sp, lr, xPSR with its flags, r0 - r12."""
        low = {k.lower(): v for k, v in vals.items()}
        rows = [("PC", f"0x{low.get('pc', 0):08X}"), ("SP", f"0x{low.get('sp', 0):08X}"),
                ("LR", f"0x{low.get('lr', 0):08X}")]
        psr = low.get("xpsr", low.get("cpsr", 0))
        flags = "".join(c if psr >> (31 - i) & 1 else "-" for i, c in enumerate("NZCVQ"))
        rows.append(("xPSR", f"0x{psr:08X}  {flags}  exc {psr & 0x1FF}"))
        for i in range(13):
            x = low.get(f"r{i}", 0)
            rows.append((f"r{i}", f"0x{x:08X}  {x if x < 0x80000000 else x - (1 << 32)}"))
        return rows

    # ── values while running ─────────────────────────────────────────────
    def _live_tick(self):
        s = self.session
        if s is None or s.state != "running" or not self.s.get("live_view", True):
            self.live_label.setText("")
            return
        if s.avr is not None:
            self._live_sim(s)
        elif s.proxy is not None:
            self._live_sampled(s)

    def _live_sim(self, s):
        """Simulator: read it between two run chunks - a real live view."""
        a = s.avr
        lock = s.server.lock if s.server is not None else None
        if lock is None or not lock.acquire(timeout=0.05):
            return
        try:
            vals = {f"r{i}": a.r[i] for i in range(32)}
            vals.update(SREG=a.sreg, SP=a.sp, pc=a.pc * 2)
            mem = {}
            for expr, sp in self.watch_specs.items():
                if sp is not None:
                    mem[expr] = bytes(a.peek(sp.addr + i) & 0xFF
                                      for i in range(min(sp.size, 64)))
            io = {addr: a.peek(addr) & 0xFF for addr in self.io_items}
        finally:
            lock.release()
        self._show_regs(vals)
        self._show_live_watches(mem)
        self._show_io(io)
        self.live_label.setText("  Live  ")

    def _live_sampled(self, s):
        """GDB server: the last sample of the relay (the target was stopped for it)."""
        rate, stood = s.proxy.stats()
        self.live_label.setText(f"  Sampled {rate:.0f}/s, target stopped {stood * 100:.0f} %  "
                                if rate else "  Sampling  ")
        self.live_label.setToolTip(
            "Not a live view: for every sample the target is stopped, read and started "
            "again. Time-critical code is disturbed; changes between samples are not seen.")
        d = s.proxy.latest()
        if not d or d.get("t") == getattr(self, "_last_sample_t", None):
            return
        self._last_sample_t = d["t"]
        regs = d.get("regs")
        if regs and len(regs) >= 35:
            vals = {f"r{i}": regs[i] for i in range(32)}
            vals.update(SREG=regs[32], SP=regs[33] | regs[34] << 8,
                        pc=int.from_bytes(regs[35:39], "little") if len(regs) >= 39 else 0)
            self._show_regs(vals)
        mem = d.get("mem", {})

        def read(addr, n):
            for a0, data in mem.items():
                if a0 <= addr and addr + n <= a0 + len(data):
                    return data[addr - a0:addr - a0 + n]
            return None
        self._show_live_watches({e: read(sp.addr, min(sp.size, 64))
                                 for e, sp in self.watch_specs.items() if sp})
        if self.s.get("live_io", False):
            io = {}
            for addr in self.io_items:
                b = read(addr, 1)
                if b:
                    io[addr] = b[0]
            if io:
                self._show_io(io)

    def _show_live_watches(self, mem):
        self.vars.blockSignals(True)
        try:
            for i in range(self.watch_item.childCount()):
                it = self.watch_item.child(i)
                sp = self.watch_specs.get(it.text(0))
                if sp is None or it.text(0) not in mem:
                    continue
                text = sp.format(mem[it.text(0)])
                if text is None:
                    continue
                old = it.text(1)
                if old != text:
                    it.setText(1, text)
                    it.setToolTip(1, text)
                    it.setForeground(1, QColor(COLOR_CHANGED if old else "#e2e5e9"))
        finally:
            self.vars.blockSignals(False)

    # ── I/O registers ────────────────────────────────────────────────────
    def _build_io_tree(self):
        """The registers of the device; AVR Dx grouped by peripheral."""
        self.io.blockSignals(True)
        self.io.clear()
        self.io_items = {}
        self.io_sizes = {}
        self.prev_io = {}
        dev = self.device()
        if dev is not None and dev.is_arm:
            groups = {}
            for name, (addr, size) in sorted(dev.registers.items(), key=lambda kv: kv[1][0]):
                if addr in self.io_items:
                    continue
                mod, _, rest = name.partition(".")
                parent = groups.get(mod)
                if parent is None:
                    parent = groups[mod] = QTreeWidgetItem([mod, f"0x{addr:08X}", "", ""])
                    parent.setFlags(Qt.ItemIsEnabled)
                    self.io.addTopLevelItem(parent)
                it = QTreeWidgetItem([rest or name, f"0x{addr:08X}", "", ""])
                it.setData(0, Qt.UserRole, addr)
                it.setToolTip(0, dev.reg_caption.get(name, ""))
                it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsEditable)
                parent.addChild(it)
                self.io_items[addr] = it
                self.io_sizes[addr] = size
            self.io.sortItems(0, Qt.AscendingOrder)
        elif dev is not None:
            names = sim.io_names(dev)
            groups = {}
            for addr in sorted(names):
                name = names[addr]
                parent = None
                if "." in name:
                    mod, name = name.split(".", 1)
                    parent = groups.get(mod)
                    if parent is None:
                        parent = groups[mod] = QTreeWidgetItem([mod, f"0x{addr:04X}", "", ""])
                        parent.setFlags(Qt.ItemIsEnabled)
                        self.io.addTopLevelItem(parent)
                it = QTreeWidgetItem([name, f"0x{addr:02X}" if addr < 0x100 else
                                      f"0x{addr:04X}", "", ""])
                it.setData(0, Qt.UserRole, addr)
                it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsEditable)
                if parent is None:
                    self.io.addTopLevelItem(it)
                else:
                    parent.addChild(it)
                self.io_items[addr] = it
        self.io.blockSignals(False)

    def _io_ranges(self):
        """Address ranges to read: registers closer than 16 bytes go into one read. ARM:
        only the peripherals that are open in the tree (reading a peripheral can change it,
        and there are hundreds)."""
        out = []
        arm = self.project is not None and self.project.arm
        for a in sorted(self.io_items):
            n = self.io_sizes.get(a, 1) if arm else 1
            if arm:
                par = self.io_items[a].parent()
                if par is None or not par.isExpanded():
                    continue
            if out and a - out[-1][1] <= 16:
                out[-1][1] = max(out[-1][1], a + n)
            else:
                out.append([a, a + n])
        return out

    def _read_io(self):
        s = self.session
        if s is None or not self.io_items:
            return
        if s.avr is not None:                       # simulator: read it directly
            a = s.avr
            self._show_io({addr: a.peek(addr) & 0xFF for addr in self.io_items})
            return
        vals = {}
        ranges = self._io_ranges()
        off = 0 if self.project.arm else 0x800000

        def got(cls, v, start, last):
            if cls == "done":
                for m in v.get("memory", []):
                    data = bytes.fromhex(m.get("contents", ""))
                    base = int(m.get("begin", hex(off + start)), 16) - off
                    for i, b in enumerate(data):
                        vals[base + i] = b
            if last:
                self._show_io(vals)
        for i, (a, b) in enumerate(ranges):
            s.cmd(f"-data-read-memory-bytes 0x{off + a:X} {b - a}",
                  lambda c, v, a=a, last=(i == len(ranges) - 1): got(c, v, a, last))

    def _show_io(self, vals):
        self.io.blockSignals(True)
        arm = self.project is not None and self.project.arm
        for addr, it in self.io_items.items():
            b = vals.get(addr)
            if b is None:
                continue
            if arm:                                 # little-endian words / half words
                n = self.io_sizes.get(addr, 4)
                parts = [vals.get(addr + i) for i in range(n)]
                if None in parts:
                    continue
                b = int.from_bytes(bytes(parts), "little")
                it.setText(2, f"0x{b:0{2 * n}X}")
                bits = f"{b:0{8 * n}b}"
                it.setText(3, " ".join(bits[i:i + 8] for i in range(0, len(bits), 8)))
            else:
                it.setText(2, f"0x{b:02X}")
                it.setText(3, f"{b:08b}")
            old = self.prev_io.get(addr)
            c = QColor(COLOR_CHANGED if old is not None and old != b else "#e2e5e9")
            it.setForeground(2, c)
            it.setForeground(3, c)
        self.prev_io = dict(vals)
        self.io.blockSignals(False)

    def _edit_io(self, item, col):
        if self.session is None or self.session.state != "stopped" or \
                item.data(0, Qt.UserRole) is None:
            return
        self.io.editItem(item, 2)

    def _io_changed(self, item, col):
        if col != 2 or self.session is None or item.data(0, Qt.UserRole) is None:
            return
        arm = self.project.arm
        n = self.io_sizes.get(item.data(0, Qt.UserRole), 4) if arm else 1
        try:
            val = int(item.text(2), 0) & ((1 << (8 * n)) - 1)
        except ValueError:
            self._refresh()
            return
        addr = (0 if arm else 0x800000) + item.data(0, Qt.UserRole)
        data = val.to_bytes(n, "little").hex().upper()
        self.session.cmd(f"-data-write-memory-bytes 0x{addr:X} {data}",
                         lambda c, v: (self._exec_result(c, v), self._refresh()))

    def _disasm_start(self, cls, v):
        if cls != "done" or not v.get("asm_insns"):
            self.disasm.setPlainText("")
            return
        ins = v["asm_insns"][0]
        pc = int(ins["address"], 16)
        off = int(ins.get("offset", 0) or 0)
        back = off if off <= 512 else 0
        self._pc_addr = pc
        # $pc-relative: avr-gdb reads a plain number as a data address (0x800000 + n)
        self.session.cmd(f'-data-disassemble -s "$pc-{back}" -e "$pc+96" -- 0',
                         self._fill_disasm)

    def _fill_disasm(self, cls, v):
        if cls != "done":
            return
        lines = []
        cur = -1
        for i, ins in enumerate(v.get("asm_insns", [])):
            a = int(ins["address"], 16)
            mark = "=>" if a == self._pc_addr else "  "
            if a == self._pc_addr:
                cur = i
            func = f"<{ins.get('func-name', '')}+{ins.get('offset', '')}>"
            inst = ins.get("inst", "").replace("\t", " ")
            lines.append(f"{mark} 0x{a:04X} {func:<26} {inst}")
        self.disasm.setPlainText("\n".join(lines))
        if cur >= 0:
            block = self.disasm.document().findBlockByNumber(cur)
            sel = QTextEdit.ExtraSelection()
            sel.format.setBackground(QColor("#45421f"))
            sel.format.setProperty(QTextFormat.FullWidthSelection, True)
            sel.cursor = QTextCursor(block)
            self.disasm.setExtraSelections([sel])
            self.disasm.setTextCursor(QTextCursor(block))
            self.disasm.centerCursor()

    # ── simulator panel ──────────────────────────────────────────────────
    def _build_sim_panel(self):
        """Pins and ADC inputs of the project's device."""
        if self.sim_inner is not None:
            self.sim_layout.removeWidget(self.sim_inner)
            self.pins.setParent(None)
            self.sim_inner.deleteLater()
        self.probe = None
        dev = self.device()
        if dev is not None and not dev.is_arm:
            try:
                self.probe = sim.Avr(dev, self.project.f_cpu(self.cfg()))
            except Exception as e:                  # a device the simulator cannot model
                self.probe = None
                self.log_build.add(f"Simulator: {dev.name}: {e}", "warning")
        w = QWidget()
        sv = QVBoxLayout(w)
        sv.setContentsMargins(6, 6, 6, 6)
        self.adc_spins = []
        self.sim_time_label = QLabel("-")
        self.sim_time_label.setFont(mono_font(9))
        a = self.probe
        if a is None:
            self.pins.set_ports([])
            msg = QLabel("No project" if self.project is None else
                         "SAM (ARM) devices have no simulator: debug on the board with "
                         "OpenOCD or a GDB server." if dev is not None and dev.is_arm else
                         "No simulator for this device")
            msg.setWordWrap(True)
            sv.addWidget(msg)
        else:
            board, info = self._board()
            self.pins.set_avr(None)
            self.pins.set_ports(a.gpio.names)
            self.pins.set_labels(bootmod.board_pin_labels(board))
            if board:
                bl = QLabel(f"{board}: the numbers are its pins (13 = D13)")
                bl.setStyleSheet(f"color: {COLOR_DIM};")
                bl.setWordWrap(True)
                sv.addWidget(bl)
            sv.addWidget(self.pins)
            sv.addWidget(self.sim_time_label)
            if a.adc is not None:
                saved = list(self.s.get("sim_adc") or [])
                grid = QGridLayout()
                grid.setHorizontalSpacing(8)
                for i in range(a.adc.channels):
                    sp = QSpinBox()
                    sp.setRange(0, 1023)
                    sp.setValue(int(saved[i]) if i < len(saved) else 0)
                    dialogs.fit_spin(sp, "1023")
                    sp.valueChanged.connect(lambda val, ch=i: self._adc_changed(ch, val))
                    adc_name = (info or {}).get("adc", {}).get(i)
                    grid.addWidget(QLabel(f"ADC{i}" + (f" ({adc_name})" if adc_name else "")),
                                   i // 2, (i % 2) * 2)
                    grid.addWidget(sp, i // 2, (i % 2) * 2 + 1)
                    self.adc_spins.append(sp)
                grid.setColumnStretch(4, 1)
                sv.addLayout(grid)
        sv.addStretch(1)
        self.sim_inner = w
        self.sim_layout.addWidget(w)

    def _sim_tick(self):
        s = self.session
        if s is None or s.avr is None:
            return
        a = s.avr
        now = time.time()
        cyc0, t0 = self.last_sim
        if a.cycles != cyc0:
            self.pins.duty = a.gpio.duty()
            a.gpio.reset_duty()
        speed = (a.cycles - cyc0) / a.f_cpu / max(1e-6, now - t0)
        self.last_sim = (a.cycles, now)
        self.pins.update()
        run = s.state == "running"
        self.sim_time_label.setText(f"t = {a.sim_time():.6f} s" +
                                    (f"   {speed * 100:.1f} % of real time" if run else ""))
        out = bytearray()
        while a.uart_out:
            out.append(a.uart_out.popleft()[1])
        if out:
            text = out.decode("latin-1").replace("\r\n", "\n").replace("\r", "\n")
            c = self.term.textCursor()
            c.movePosition(QTextCursor.End)
            c.insertText(text)
            self.term.setTextCursor(c)
            self.term.ensureCursorVisible()

    def _term_save(self):
        save_terminal(self, self.term.toPlainText(), "simulator_terminal")

    def _term_send(self):
        s = self.session
        u = self.term_usart.currentData()
        if s is None or s.avr is None or u is None:
            return
        data = (self.term_in.text() + (self.term_eol.currentData() or "")).encode(
            "latin-1", errors="replace")
        if data:
            u.receive(data)
        self.term_in.clear()

    def _adc_changed(self, ch, val):
        adc = list(self.s.get("sim_adc") or [])
        adc += [0] * (ch + 1 - len(adc))
        adc[ch] = val
        self.s["sim_adc"] = adc
        s = self.session
        if s is not None and s.avr is not None and s.avr.adc is not None and \
                ch < len(s.avr.adc.values):
            s.avr.adc.values[ch] = val

    # ── dialogs / window ─────────────────────────────────────────────────
    def settings_dialog(self):
        old = (self.s.get("code_model"), self.s.get("clangd"), self.toolchain())
        d = SettingsDialog(self.s, self.project, self)
        if d.exec_() != QDialog.Accepted:
            return
        d.apply()
        save_settings(self.s)
        self._apply_live_settings()
        for ed in self.views.values():
            self._apply_font(ed)
        if self.project is not None and \
                old != (self.s.get("code_model"), self.s.get("clangd"), self.toolchain()):
            self._start_lang()
        self._update_target_info()
        self._show_size()

    def about(self):
        QMessageBox.about(self, f"About {APP_NAME}",
                          f"<b>{APP_NAME} {APP_VERSION}</b><br><br>"
                          "An IDE for Atmel Studio / Microchip Studio AVR and SAM projects: edit with "
                          "code completion and refactoring, build, program, debug.<br><br>"
                          "Simulator: classic megaAVR / tinyAVR and AVR Dx cores with timers, "
                          "USART, TWI, ADC, SPI, EEPROM, external and pin change "
                          "interrupts and ports, from the device packs.<br>"
                          f"Code intelligence: {self.lang.name if self.lang else '-'}")

    def closeEvent(self, event):
        if not self._maybe_save_all():
            event.ignore()
            return
        if self.session is not None:
            self.session.quit()
        self.claude.shutdown()
        self.runner.cancel()
        self._stop_lang()
        self._stop_openocd()
        if self.scope_win is not None:
            self.scope_win.shutdown()
        if self.codegen_win is not None:
            self.codegen_win.shutdown()
        if getattr(self, "serial_term", None) is not None:
            self.serial_term.close()            # its settings go into self.s
        self._save_project_state()
        self.s["geometry"] = bytes(self.saveGeometry()).hex()
        self.s["dock_state"] = bytes(self.saveState(DOCK_STATE_VERSION)).hex()
        save_settings(self.s)
        super().closeEvent(event)


def main():
    sys.excepthook = _excepthook
    if sys_platform.system() == "Windows":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SimpleAVR.App")
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setApplicationName(APP_NAME)
    apply_dark_theme(app)
    if sys_platform.system() == "Windows":
        app._dark_title_bar_filter = _DarkTitleBarFilter(app)
        app.installEventFilter(app._dark_title_bar_filter)
    app.setWindowIcon(icon("app"))
    args = [a for a in sys.argv[1:] if a.lower().endswith((".cproj", ".atsln"))]
    win = MainWindow(load_settings(), args[0] if args else None)
    win.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
