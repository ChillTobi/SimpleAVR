"""
simpleavr_dialogs.py - SimpleAVR's dialogs: fuses (any device, from the ATDF description),
project properties (written into the .cproj), new project, device packs.
"""

import datetime
import html
import os
import threading

from PyQt5.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QGridLayout,
                             QGroupBox, QLabel, QLineEdit, QComboBox, QCheckBox, QSpinBox,
                             QPlainTextEdit, QScrollArea, QWidget, QTabWidget, QTreeWidget,
                             QTreeWidgetItem, QFileDialog, QMessageBox, QCompleter,
                             QAbstractItemView, QDoubleSpinBox, QStyle, QStyleOptionSpinBox)
from PyQt5.QtCore import Qt, pyqtSignal, QObject, QLocale, QEvent, QSize

import simpleavr_devices as devices
import simpleavr_project as proj
import simpleavr_boot as bootmod
from simpleavr_ui import fixed_button, button_row, mono_font, COLOR_WARNING, COLOR_ERROR


class _SpinFit(QObject):
    """Sets the width when the spin box is first shown: the font and the style sheet (frame,
    padding, arrows) are applied by then, so the widest text really fits."""

    def __init__(self, spin, widest_text):
        super().__init__(spin)
        self.text = widest_text
        spin.installEventFilter(self)

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Show:
            obj.ensurePolished()
            opt = QStyleOptionSpinBox()
            text_w = obj.fontMetrics().horizontalAdvance(self.text)
            w = obj.style().sizeFromContents(
                QStyle.CT_SpinBox, opt, QSize(text_w, obj.fontMetrics().height()), obj).width()
            obj.setFixedWidth(max(w, text_w + 44) + 8)
            obj.removeEventFilter(self)
        return False


def fit_spin(spin, widest_text):
    """A spin box exactly as wide as its widest text plus the arrows."""
    _SpinFit(spin, widest_text)
    return spin


class MHzSpin(QDoubleSpinBox):
    """The clock (F_CPU) in MHz on screen; value() and setValue() work in Hz, as the
    project does. Up to six decimals (1 Hz), shown without trailing zeros: 8.0 MHz,
    7.3728 MHz."""
    WIDEST = "1000.0000 MHz"

    def __init__(self, hz=8000000, parent=None):
        super().__init__(parent)
        self.setLocale(QLocale(QLocale.English))       # "." as the decimal point everywhere
        self.setDecimals(6)
        self.setRange(0.001, 600.0)
        self.setSingleStep(1.0)
        self.setSuffix(" MHz")
        self.setValue(hz)
        fit_spin(self, self.WIDEST)

    def textFromValue(self, v):
        t = f"{v:.6f}".rstrip("0")
        return t + "0" if t.endswith(".") else t

    def value(self):
        return int(round(super().value() * 1e6))

    def setValue(self, hz):
        super().setValue(hz / 1e6)


class CompilerPicker(QWidget):
    """The AVR-GCC to build with: the installations found (Atmel / Microchip Studio,
    Arduino, MPLAB XC8, WinAVR, ...) or another folder. With default_text, the first entry
    means "no choice here" (value '')."""

    OTHER = "\0other"

    def __init__(self, current, default_text="", parent=None, arm=False):
        super().__init__(parent)
        self.prefix = "arm-none-eabi-" if arm else "avr-"
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        self.combo = QComboBox()
        if default_text:
            self.combo.addItem(default_text, "")
        for path, ver, origin in (proj.find_arm_toolchains() if arm else
                                  proj.find_toolchains()):
            self.combo.addItem(f"{self.prefix}gcc {ver}  -  {origin}", path)
            self.combo.setItemData(self.combo.count() - 1, path, Qt.ToolTipRole)
        self.combo.addItem("Other folder", self.OTHER)
        self.folder = QLineEdit()
        self.folder.setMinimumWidth(380)
        self.version = QLabel()
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(self.folder, 1)
        self.browse = fixed_button("Browse", self._browse)
        h.addWidget(self.browse)
        v.addWidget(self.combo)
        v.addWidget(row)
        v.addWidget(self.version)
        i = -1
        for k in range(self.combo.count()):
            d = self.combo.itemData(k)
            if d != self.OTHER and os.path.normcase(os.path.normpath(d or ".")) == \
                    os.path.normcase(os.path.normpath(current or ".")):
                i = k
                break
        if i < 0:
            i = self.combo.count() - 1 if current else 0
            self.folder.setText(current or "")
        self.combo.setCurrentIndex(i)
        self.combo.currentIndexChanged.connect(self._changed)
        self.folder.textChanged.connect(self._changed)
        self._changed()

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, f"{self.prefix}gcc bin folder",
                                             self.folder.text())
        if d:
            self.folder.setText(os.path.normpath(d))

    def _changed(self, *_):
        other = self.combo.currentData() == self.OTHER
        self.folder.setEnabled(other)
        self.browse.setEnabled(other)
        if not other:
            self.folder.blockSignals(True)
            self.folder.setText(self.combo.currentData() or "")
            self.folder.blockSignals(False)
        path = self.value()
        self.version.setVisible(other)
        if not path:
            self.version.setText("")
            return
        ver = proj.gcc_version(path, self.prefix)
        self.version.setText(f"{self.prefix}gcc {ver}" if ver else
                             f"<span style='color:{COLOR_ERROR}'>No {self.prefix}gcc in this "
                             "folder</span>")

    def value(self):
        d = self.combo.currentData()
        return self.folder.text().strip() if d == self.OTHER else (d or "")


def device_combo(db, current="", names=None):
    cb = QComboBox()
    cb.setEditable(True)
    cb.setInsertPolicy(QComboBox.NoInsert)
    cb.setMinimumWidth(200)
    set_device_names(cb, db.names() if db and names is None else (names or []), current)
    return cb


def set_device_names(cb, names, current=""):
    """Fill a device combo (with completion); keeps current when it is in the list."""
    cb.blockSignals(True)
    cb.clear()
    cb.addItems(names)
    comp = QCompleter(names, cb)
    comp.setCaseSensitivity(Qt.CaseInsensitive)
    comp.setFilterMode(Qt.MatchContains)
    cb.setCompleter(comp)
    cb.blockSignals(False)
    if current:
        i = cb.findText(current, Qt.MatchFixedString)
        if i >= 0:
            cb.setCurrentIndex(i)
        else:
            cb.setEditText(current)
    elif names:
        cb.setCurrentIndex(0)


def tool_widgets(dev, tool="", interface="", serial="", clock_hz=0):
    """Programmer, interface (only those of the device and the tool), serial, clock."""
    tool_cb = QComboBox()
    tool_cb.addItem("None", "")
    for key, (label, _) in devices.TOOLS.items():
        tool_cb.addItem(label, key)
    i = tool_cb.findData(tool)
    tool_cb.setCurrentIndex(max(0, i))
    iface_cb = QComboBox()
    ser = QLineEdit(serial)
    clock = QSpinBox()
    clock.setRange(0, 32000)
    clock.setSuffix(" kHz")
    clock.setSpecialValueText("default")
    clock.setValue(clock_hz // 1000)
    fit_spin(clock, "32000 kHz")
    state = {"dev": dev}

    def fill():
        d = state["dev"]
        cur = iface_cb.currentData() or interface
        iface_cb.clear()
        dev_if = [devices.IFACE.get(i, i) for i in (d.interfaces if d else [])]
        tool_if = devices.TOOLS.get(tool_cb.currentData(), ("", set()))[1]
        for name in dict.fromkeys(dev_if):
            if not tool_if or name in tool_if:
                iface_cb.addItem({"isp": "ISP", "jtag": "JTAG", "debugwire": "debugWIRE",
                                  "pdi": "PDI", "updi": "UPDI", "tpi": "TPI",
                                  "hvpp": "HVPP", "hvsp": "HVSP"}.get(name, name), name)
        j = iface_cb.findData(cur)
        iface_cb.setCurrentIndex(max(0, j))
    tool_cb.currentIndexChanged.connect(lambda _: fill())
    fill()

    def set_device(d):
        state["dev"] = d
        fill()
    return tool_cb, iface_cb, ser, clock, set_device


# ── fuses ────────────────────────────────────────────────────────────────────
class FuseDialog(QDialog):
    """Fuse bytes of any device as fields (from the ATDF), with the hex values and the
    settings that can lock the programmer out."""

    def __init__(self, main, dev, values, parent=None):
        super().__init__(parent)
        self.main = main
        self.dev = dev
        self.setWindowTitle(f"Fuses - {dev.name}")
        self.count = max((r.offset for r in dev.fuses), default=-1) + 1
        self.values = list(values) if values and len(values) == self.count else \
            [0xFF] * self.count
        if not values:
            for r in dev.fuses:
                self.values[r.offset] = r.initval
        self.known = bool(values)
        self.classic = dev.arch != "AVR8X"
        self.widgets = []                   # (reg, field, widget)
        self.hex_edits = {}
        self._busy = False
        lay = QVBoxLayout(self)
        area = QScrollArea()
        area.setWidgetResizable(True)
        inner = QWidget()
        v = QVBoxLayout(inner)
        for reg in dev.fuses:
            box = QGroupBox(reg.name)
            g = QGridLayout(box)
            g.setColumnStretch(1, 1)
            e = QLineEdit()
            e.setInputMask(">HH;_")
            e.setFixedWidth(e.fontMetrics().horizontalAdvance("WWW") + 20)
            e.textEdited.connect(lambda _, r=reg: self._hex_changed(r))
            self.hex_edits[reg.offset] = e
            g.addWidget(QLabel("Value"), 0, 0)
            g.addWidget(e, 0, 1, Qt.AlignLeft)
            row = 1
            for f in reg.fields:
                single = f.mask & (f.mask - 1) == 0 and not f.values
                if single:
                    w = QCheckBox(f"{f.name}  {f.caption}")
                    w.toggled.connect(lambda _, r=reg: self._fields_changed(r))
                    g.addWidget(w, row, 0, 1, 2)
                else:
                    w = QComboBox()
                    w.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
                    w.setMinimumContentsLength(30)
                    for cap, val in f.values:
                        w.addItem(cap, val)
                    w.currentIndexChanged.connect(lambda _, r=reg: self._fields_changed(r))
                    lab = QLabel(f.name)
                    lab.setToolTip(f.caption)
                    g.addWidget(lab, row, 0)
                    g.addWidget(w, row, 1)
                self.widgets.append((reg, f, w))
                row += 1
            v.addWidget(box)
        v.addStretch(1)
        area.setWidget(inner)
        area.setMinimumSize(560, 420)
        lay.addWidget(area, 1)
        self.info = QLabel()
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        self.read_btn = fixed_button("Read", self._read)
        self.write_btn = fixed_button("Write", self._write)
        lay.addLayout(button_row(self.read_btn, self.write_btn, fixed_button("Close",
                                                                             self.reject)))
        self._show()

    def _show(self):
        self._busy = True
        for reg, f, w in self.widgets:
            v = self.values[reg.offset] & f.mask
            if isinstance(w, QCheckBox):
                w.setChecked(bool(v) if not self.classic else not v)
            else:
                i = w.findData(v)
                if i < 0:
                    w.addItem(f"other: 0x{v >> _low(f.mask):X}", v)
                    i = w.count() - 1
                w.setCurrentIndex(i)
        for off, e in self.hex_edits.items():
            e.setText(f"{self.values[off]:02X}")
        self._busy = False
        self._update()

    def _fields_changed(self, reg):
        if self._busy:
            return
        val = self.values[reg.offset]
        for r, f, w in self.widgets:
            if r is not reg:
                continue
            if isinstance(w, QCheckBox):
                on = w.isChecked()
                bit = f.mask if (on if not self.classic else not on) else 0
                val = (val & ~f.mask) | bit
            elif w.currentData() is not None:
                val = (val & ~f.mask) | (w.currentData() & f.mask)
        self.values[reg.offset] = val & 0xFF
        self._busy = True
        self.hex_edits[reg.offset].setText(f"{self.values[reg.offset]:02X}")
        self._busy = False
        self._update()

    def _hex_changed(self, reg):
        t = self.hex_edits[reg.offset].text().strip()
        if len(t) == 2:
            self.values[reg.offset] = int(t, 16)
            self._show()

    def _update(self):
        warn = proj.fuse_warnings(self.dev, self.values)
        text = "" if self.known else \
            "<span style='color:#aab2bd'>Values not read from the chip yet (defaults shown)." \
            "</span>"
        if warn:
            text += ("<br>" if text else "") + "<br>".join(
                f"<span style='color:{COLOR_WARNING}'>{html.escape(w)}</span>" for w in warn)
        self.info.setText(text)

    def set_values(self, vals):
        if vals and len(vals) >= self.count:
            self.values = list(vals[:self.count])
            self.known = True
            self._show()

    def _read(self):
        self.main.read_fuses(self.set_values)

    def _write(self):
        v = self.values
        text = " ".join(f"{x:02X}" for x in v)
        warn = proj.fuse_warnings(self.dev, v)
        msg = f"Write the fuses {text} to the {self.dev.name}?"
        if not self.known:
            msg += "\n\nThe values were not read from the chip first."
        if warn:
            msg += "\n\n" + "\n\n".join(warn)
        if QMessageBox.question(self, "Write fuses", msg, QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) != QMessageBox.Yes:
            return
        self.main.write_fuses(v)


def _low(mask):
    return (mask & -mask).bit_length() - 1


# ── project properties ───────────────────────────────────────────────────────
LANGUAGES = (("c", "C"), ("asm", "Assembler (GNU as, .S files)"))


def language_combo(current="c", arm=False):
    """C or assembler; new files, main and the code generator follow it."""
    cb = QComboBox()
    for v, t in LANGUAGES:
        cb.addItem(t, v)
    cb.setCurrentIndex(max(0, cb.findData(current)))
    cb.setToolTip("Assembler: main.S, new files .S, the code generator writes .S files; "
                  "built by avr-gcc like C (C and .S can be mixed)")
    if arm:
        cb.setCurrentIndex(0)
        cb.setEnabled(False)
    return cb


class ProjectDialog(QDialog):
    """Device, clock, compiler and linker settings, programmer: written into the .cproj."""

    def __init__(self, project, db, cfg, parent=None, compiler="", boot=None):
        super().__init__(parent)
        self.p = project
        self.db = db
        self.setWindowTitle(f"Project properties - {project.name}")
        lay = QVBoxLayout(self)
        tabs = QTabWidget()
        lay.addWidget(tabs, 1)

        # name / device / clock / programmer
        w = QWidget()
        f = QFormLayout(w)
        self.name = QLineEdit(project.name)
        self.name.setToolTip("Renames the .cproj and the output files (.elf, .hex); the folder "
                             "and the solution keep their names")
        f.addRow("Name", self.name)
        arm = project.arm
        self.lang = language_combo(project.lang, arm)
        f.addRow("Language", self.lang)
        names = [n for n in (db.names() if db else []) if devices.is_sam(n) == arm]
        self.device = device_combo(db, project.device, names)
        self.board = QComboBox()                    # an Arduino board: device, clock, boot
        self.board.addItem("None", "")
        for bd in bootmod.BOARDS:
            if devices.is_sam(bd[1]) == arm and (db is None or db.get(bd[1]) is not None):
                self.board.addItem(bd[0], bd[0])
        self.board.setCurrentIndex(max(0, self.board.findData((boot or {}).get("board", ""))))
        self.dev_info = QLabel()
        self.dev_info.setWordWrap(True)
        self.f_cpu = MHzSpin(project.f_cpu(cfg))
        dev = db.get(project.device) if db else None
        (self.tool, self.iface, self.serial, self.clock, self._set_tool_dev) = tool_widgets(
            dev, project.tool_name(), project.tool_interface(), project.tool_serial(),
            project.tool_clock())
        f.addRow("Board", self.board)
        f.addRow("Device", self.device)
        f.addRow("", self.dev_info)
        f.addRow("Clock (F_CPU)", self.f_cpu)
        # the compiler is SimpleAVR's choice for this project (not in the .cproj: Studio's
        # toolchain flavours are names in Studio's own settings)
        self.compiler = CompilerPicker(compiler, "Default (from the settings)", arm=arm)
        f.addRow("Compiler", self.compiler)
        # programming through a bootloader: SimpleAVR's choice too (not in the .cproj)
        boot = boot or {}
        self.prog_with = QComboBox()
        self.prog_with.addItem("Programmer (atprogram)", "tool")
        self.prog_with.addItem("Bootloader on a serial port (Arduino)", "bootloader")
        self.prog_with.setCurrentIndex(1 if boot.get("kind") == "bootloader" else 0)
        self.boot_offset = boot.get("offset", 0)       # SAM: where the program starts
        self.boot_port = QComboBox()
        self.boot_port.setEditable(True)
        for port, desc in bootmod.list_ports():
            self.boot_port.addItem(desc if port in desc else f"{port}  {desc}", port)
        i = self.boot_port.findData(boot.get("port", ""))
        if i >= 0:
            self.boot_port.setCurrentIndex(i)
        elif boot.get("port"):
            self.boot_port.setEditText(boot["port"])
        self.boot_proto = QComboBox()
        for key, text in bootmod.PROTOCOLS:
            self.boot_proto.addItem(text, key)
        self.boot_proto.setCurrentIndex(max(0, self.boot_proto.findData(
            boot.get("protocol", "auto"))))
        self.boot_baud = QComboBox()
        for b in bootmod.BAUDS:
            self.boot_baud.addItem("Automatic" if b == 0 else f"{b} baud", b)
        self.boot_baud.setEditable(True)           # any rate (a board with an RC clock)
        bi = self.boot_baud.findData(boot.get("baud", 0))
        if bi >= 0:
            self.boot_baud.setCurrentIndex(bi)
        else:
            self.boot_baud.setEditText(f"{boot.get('baud')} baud")
        f.addRow("Program with", self.prog_with)
        f.addRow("Programmer", self.tool)
        f.addRow("Interface", self.iface)
        f.addRow("Serial number", self.serial)
        f.addRow("Programming clock", self.clock)
        f.addRow("Serial port", self.boot_port)
        f.addRow("Bootloader", self.boot_proto)
        f.addRow("Baud rate", self.boot_baud)
        self.prog_with.currentIndexChanged.connect(lambda _: self._prog_with_changed())
        self._prog_with_changed()
        self.board.currentIndexChanged.connect(lambda _: self._board_changed())
        tabs.addTab(w, "Device")
        self.device.currentTextChanged.connect(self._device_changed)
        self._device_changed(self.device.currentText())

        # compiler / linker, per configuration
        w = QWidget()
        v = QVBoxLayout(w)
        h = QHBoxLayout()
        h.addWidget(QLabel("Configuration"))
        self.cfg = QComboBox()
        self.cfg.addItems(project.config_names())
        self.cfg.setCurrentText(cfg)
        h.addWidget(self.cfg)
        h.addStretch(1)
        v.addLayout(h)
        g = QGridLayout()
        self.defines = QPlainTextEdit()
        self.defines.setFont(mono_font(9))
        self.includes = QPlainTextEdit()
        self.includes.setFont(mono_font(9))
        g.addWidget(QLabel("Defines (one per line)"), 0, 0)
        g.addWidget(QLabel("Include folders (one per line)"), 0, 1)
        g.addWidget(self.defines, 1, 0)
        g.addWidget(self.includes, 1, 1)
        v.addLayout(g, 1)
        f = QFormLayout()
        self.opt = QComboBox()
        for text, _ in proj.OPT_LEVELS:
            self.opt.addItem(text)
        self.dbg = QComboBox()
        for text, _ in proj.DEBUG_LEVELS:
            self.dbg.addItem(text)
        self.other = QLineEdit()
        self.libs = QLineEdit()
        self.ldflags = QLineEdit()
        f.addRow("Optimization", self.opt)
        f.addRow("Debug information", self.dbg)
        f.addRow("Other compiler flags", self.other)
        f.addRow("Libraries", self.libs)
        f.addRow("Other linker flags", self.ldflags)
        v.addLayout(f)
        grid = QGridLayout()
        self.checks = {}
        for i, (key, text) in enumerate((
                ("avrgcc.compiler.warnings.AllWarnings", "All warnings (-Wall)"),
                ("avrgcc.compiler.warnings.ExtraWarnings", "Extra warnings (-Wextra)"),
                ("avrgcc.compiler.warnings.Pedantic", "Pedantic (-pedantic)"),
                ("avrgcc.compiler.warnings.WarningsAsErrors", "Warnings as errors (-Werror)"),
                ("avrgcc.compiler.general.ChangeDefaultCharTypeUnsigned",
                 "char is unsigned (-funsigned-char)"),
                ("avrgcc.compiler.general.ChangeDefaultBitFieldUnsigned",
                 "Bit fields are unsigned (-funsigned-bitfields)"),
                ("avrgcc.compiler.optimization.PackStructureMembers",
                 "Pack structures (-fpack-struct)"),
                ("avrgcc.compiler.optimization.AllocateBytesNeededForEnum",
                 "Short enums (-fshort-enums)"),
                ("avrgcc.compiler.optimization.PrepareFunctionsForGarbageCollection",
                 "Sections per function (-ffunction-sections)"),
                ("avrgcc.linker.optimization.GarbageCollectUnusedSections",
                 "Remove unused sections (--gc-sections)"),
                ("avrgcc.compiler.general.SubroutinesFunctionPrologues",
                 "Call prologues (-mcall-prologues)"),
                ("avrgcc.linker.optimization.RelaxBranches", "Relax branches (--relax)"))):
            cb = QCheckBox(text)
            self.checks[key] = cb
            if project.arm and key.endswith(("SubroutinesFunctionPrologues", "RelaxBranches")):
                continue                            # AVR only
            grid.addWidget(cb, i // 2, i % 2)
        v.addLayout(grid)
        tabs.addTab(w, "Compiler and linker")
        self.loaded_cfg = None
        self.cfg.currentTextChanged.connect(self._load_cfg)
        self._load_cfg(cfg)
        self.edited = {}            # cfg -> settings dict

        ok = fixed_button("OK", self.accept)
        ok.setDefault(True)
        lay.addLayout(button_row(ok, fixed_button("Cancel", self.reject)))
        self.resize(760, 560)

    def new_name(self):
        """The new project name, or None when it stays."""
        n = self.name.text().strip()
        return n if n and n != self.p.name else None

    def accept(self):
        n = self.new_name()
        if n is not None:
            path = os.path.join(self.p.dir, n + ".cproj")
            if not proj.PROJECT_NAME_RE.match(n) or n.endswith((".", " ")):
                QMessageBox.warning(self, "Project properties", f"'{n}' is no valid project "
                                    "name (letters, digits, _ - . and spaces).")
                return
            if os.path.normcase(path) != os.path.normcase(self.p.path) and \
                    os.path.exists(path):
                QMessageBox.warning(self, "Project properties", f"{path} exists already.")
                return
        super().accept()

    def _board_changed(self):
        """A board sets the device, the clock and its bootloader."""
        bd = bootmod.board(self.board.currentData() or "")
        if bd is None:
            return
        i = self.device.findText(bd[1], Qt.MatchFixedString)
        if i >= 0:
            self.device.setCurrentIndex(i)
        else:
            self.device.setCurrentText(bd[1])
        self.f_cpu.setValue(bd[2])
        self.prog_with.setCurrentIndex(1)
        self.boot_proto.setCurrentIndex(max(0, self.boot_proto.findData(bd[3])))
        bi = self.boot_baud.findData(bd[4])
        if bi >= 0:
            self.boot_baud.setCurrentIndex(bi)

    def _prog_with_changed(self):
        boot = self.prog_with.currentData() == "bootloader"
        for w in (self.tool, self.iface, self.serial, self.clock):
            w.setEnabled(not boot)
        for w in (self.boot_port, self.boot_proto, self.boot_baud):
            w.setEnabled(boot)

    def boot_value(self):
        """SimpleAVR's per-project choice: {'kind', 'port', 'protocol', 'baud', 'offset',
        'board'}."""
        text = self.boot_port.currentText().strip()
        i = self.boot_port.findText(text)
        port = self.boot_port.itemData(i) if i >= 0 else (text.split()[0] if text else "")
        return {"kind": self.prog_with.currentData(), "port": port,
                "protocol": self.boot_proto.currentData(),
                "baud": self._baud_value(), "offset": self.boot_offset,
                "board": self.board.currentData() or ""}

    def _baud_value(self):
        text = self.boot_baud.currentText()
        i = self.boot_baud.findText(text)
        if i >= 0:
            return self.boot_baud.itemData(i)
        digits = "".join(c for c in text if c.isdigit())
        return int(digits) if digits else 0

    def _device_changed(self, name):
        dev = self.db.get(name) if self.db else None
        self.dev_info.setText(dev.summary() + f"  ({dev.pack.name} {dev.pack.version})"
                              if dev else
                              f"<span style='color:{COLOR_ERROR}'>Unknown device</span>")
        self._set_tool_dev(dev)

    def _collect(self, cfg):
        return {
            "defines": [l.strip() for l in self.defines.toPlainText().splitlines()
                        if l.strip()],
            "includes": [l.strip() for l in self.includes.toPlainText().splitlines()
                         if l.strip()],
            "opt": self.opt.currentText(), "dbg": self.dbg.currentText(),
            "other": self.other.text().strip(),
            "libs": [x for x in self.libs.text().replace(",", " ").split() if x],
            "ldflags": self.ldflags.text().strip(),
            "checks": {k: cb.isChecked() for k, cb in self.checks.items()}}

    def _load_cfg(self, cfg):
        if self.loaded_cfg:
            self.edited[self.loaded_cfg] = self._collect(self.loaded_cfg)
        self.loaded_cfg = cfg
        if cfg in getattr(self, "edited", {}):
            d = self.edited[cfg]
        else:
            p = self.p
            s = lambda k, dflt="": p.setting(cfg, k, dflt)
            d = {"defines": [x for x in p.symbols(cfg) if not x.startswith("F_CPU")],
                 "includes": list(s("avrgcc.compiler.directories.IncludePaths", [])),
                 "opt": s("avrgcc.compiler.optimization.level"),
                 "dbg": s("avrgcc.compiler.optimization.DebugLevel"),
                 "other": s("avrgcc.compiler.miscellaneous.OtherFlags"),
                 "libs": list(s("avrgcc.linker.libraries.Libraries", [])),
                 "ldflags": s("avrgcc.linker.miscellaneous.LinkerFlags"),
                 "checks": {k: proj._true(s(k, None), k.endswith(("GarbageCollection",
                                                                  "UnusedSections")))
                            for k in self.checks}}
        self.defines.setPlainText("\n".join(d["defines"]))
        self.includes.setPlainText("\n".join(d["includes"]))
        i = self.opt.findText(d["opt"])
        self.opt.setCurrentIndex(i if i >= 0 else 1)
        i = self.dbg.findText(d["dbg"])
        self.dbg.setCurrentIndex(i if i >= 0 else 0)
        self.other.setText(d["other"])
        self.libs.setText(" ".join(d["libs"]))
        self.ldflags.setText(d["ldflags"])
        for k, cb in self.checks.items():
            cb.setChecked(d["checks"].get(k, False))

    def apply(self):
        """Write the settings into the project (and save the .cproj)."""
        p = self.p
        self.edited[self.cfg.currentText()] = self._collect(self.cfg.currentText())
        dev = self.db.get(self.device.currentText()) if self.db else None
        f_cpu = self.f_cpu.value()
        avr_only = ("SubroutinesFunctionPrologues", "RelaxBranches")
        for cfg in p.config_names():
            d = self.edited.get(cfg)
            if d is None:                           # not shown: only the clock changes
                syms = [x for x in p.symbols(cfg) if not x.startswith("F_CPU")]
                p.set_setting(cfg, "avrgcc.compiler.symbols.DefSymbols",
                              syms + [f"F_CPU={f_cpu}UL"])
                continue
            p.set_setting(cfg, "avrgcc.compiler.symbols.DefSymbols",
                          d["defines"] + [f"F_CPU={f_cpu}UL"])
            p.set_setting(cfg, "avrgcc.compiler.directories.IncludePaths",
                          d["includes"] or None)
            p.set_setting(cfg, "avrgcc.compiler.optimization.level", d["opt"])
            p.set_setting(cfg, "avrgcc.compiler.optimization.DebugLevel",
                          d["dbg"] if d["dbg"] != "None" else None)
            p.set_setting(cfg, "avrgcc.compiler.miscellaneous.OtherFlags", d["other"] or None)
            p.set_setting(cfg, "avrgcc.linker.libraries.Libraries", d["libs"] or None)
            p.set_setting(cfg, "avrgcc.linker.miscellaneous.LinkerFlags", d["ldflags"] or None)
            for k, on in d["checks"].items():
                if not (p.arm and k.endswith(avr_only)):
                    p.set_setting(cfg, k, on)
        if dev is not None and dev.name != p.device:
            p.set_device(dev)           # after the settings: it fixes includes / linker script
        p.set_tool(self.tool.currentData() or "", self.serial.text().strip(),
                   self.iface.currentData() or "", self.clock.value() * 1000)
        if not p.arm and (self.lang.currentData() != p.lang or
                          "SimpleAvrLanguage" in p.props):
            p.set_lang(self.lang.currentData())
        p.save()


# ── new project ──────────────────────────────────────────────────────────────
class NewProjectDialog(QDialog):
    """Name, folder, an Arduino board (sets device, clock and the bootloader) or a device
    of a category (megaAVR, tinyAVR, AVR Dx, SAM D, ...), clock, how it is programmed."""

    def __init__(self, db, folder, settings, parent=None):
        super().__init__(parent)
        self.db = db
        self.settings = settings
        self.setWindowTitle("New project")
        self.path = None
        self.boot = None
        lay = QVBoxLayout(self)
        f = QFormLayout()
        self.name = QLineEdit("NewProject")
        self.folder = QLineEdit(folder)
        self.folder.setMinimumWidth(360)
        fw = QWidget()
        h = QHBoxLayout(fw)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(self.folder, 1)
        h.addWidget(fixed_button("Browse", self._browse))
        self.board = QComboBox()
        self.board.addItem("None (choose the device)", "")
        for bd in bootmod.BOARDS:
            if db.get(bd[1]) is not None:
                self.board.addItem(bd[0], bd[0])
        self.category = QComboBox()
        self.category.addItem(f"All devices ({len(db.names())})", "")
        for c, n in db.categories():
            self.category.addItem(f"{c} ({n})", c)
        last = settings.get("new_device") or "ATmega328P"
        self.device = device_combo(db, last)
        self.dev_info = QLabel()
        self.f_cpu = MHzSpin(int(settings.get("new_f_cpu") or 8000000))
        dev = db.get(last)
        (self.tool, self.iface, self.serial, self.clock, self._set_tool_dev) = tool_widgets(
            dev, settings.get("new_tool") or "avrdragon", settings.get("new_iface", ""),
            settings.get("serial", ""), int(settings.get("new_clock") or 0))
        self.prog_with = QComboBox()
        self.prog_with.addItem("Programmer (atprogram)", "tool")
        self.prog_with.addItem("Bootloader on a serial port (Arduino)", "bootloader")
        self.boot_port = QComboBox()
        self.boot_port.setEditable(True)
        for port, desc in bootmod.list_ports():
            self.boot_port.addItem(desc if port in desc else f"{port}  {desc}", port)
        port = settings.get("new_port", "")
        if port and self.boot_port.findData(port) >= 0:
            self.boot_port.setCurrentIndex(self.boot_port.findData(port))
        self.lang = language_combo(settings.get("new_lang", "c"))
        f.addRow("Name", self.name)
        f.addRow("Language", self.lang)
        f.addRow("Location", fw)
        f.addRow("Board", self.board)
        f.addRow("Category", self.category)
        f.addRow("Device", self.device)
        f.addRow("", self.dev_info)
        f.addRow("Clock (F_CPU)", self.f_cpu)
        f.addRow("Program with", self.prog_with)
        f.addRow("Programmer", self.tool)
        f.addRow("Interface", self.iface)
        f.addRow("Serial port", self.boot_port)
        lay.addLayout(f)
        self.device.currentTextChanged.connect(self._device_changed)
        self.category.currentIndexChanged.connect(lambda _: self._category_changed())
        self.board.currentIndexChanged.connect(lambda _: self._board_changed())
        self.prog_with.currentIndexChanged.connect(lambda _: self._prog_with_changed())
        cat = devices.category(last) if dev is not None else ""
        self.category.setCurrentIndex(max(0, self.category.findData(cat)))
        self._category_changed()
        self._device_changed(self.device.currentText())
        self.prog_with.setCurrentIndex(max(0, self.prog_with.findData(
            settings.get("new_prog_with", "tool"))))
        bi = self.board.findData(settings.get("new_board", ""))
        self.board.setCurrentIndex(max(0, bi))
        self._board_changed()
        self._prog_with_changed()
        ok = fixed_button("Create", self._create)
        ok.setDefault(True)
        lay.addLayout(button_row(ok, fixed_button("Cancel", self.reject)))

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Location", self.folder.text())
        if d:
            self.folder.setText(os.path.normpath(d))

    def _category_changed(self):
        set_device_names(self.device, self.db.names(self.category.currentData() or None),
                         self.device.currentText())
        names = self.db.names(self.category.currentData() or None)
        if names and self.device.currentText() not in names:
            self.device.setCurrentIndex(0)
        self._device_changed(self.device.currentText())

    def _board_changed(self):
        bd = bootmod.board(self.board.currentData() or "")
        for w in (self.category, self.device):
            w.setEnabled(bd is None)
        if bd is None:
            return
        name, devname, f_cpu, protocol, baud, start = bd
        self.category.setCurrentIndex(max(0, self.category.findData(
            devices.category(devname))))
        i = self.device.findText(devname, Qt.MatchFixedString)
        if i >= 0:
            self.device.setCurrentIndex(i)
        self._device_changed(self.device.currentText())
        self.f_cpu.setValue(f_cpu)
        self.prog_with.setCurrentIndex(1)

    def _prog_with_changed(self):
        boot = self.prog_with.currentData() == "bootloader"
        for w in (self.tool, self.iface):
            w.setEnabled(not boot)
        self.boot_port.setEnabled(boot)

    def _device_changed(self, name):
        dev = self.db.get(name)
        self.dev_info.setText(dev.summary() if dev else
                              f"<span style='color:{COLOR_ERROR}'>Unknown device</span>")
        if dev is not None and dev.is_arm and self.tool.currentData() in ("avrdragon", "",
                                                                           "avrispmk2",
                                                                           "stk500"):
            self.tool.setCurrentIndex(max(0, self.tool.findData("atmelice")))
        self._set_tool_dev(dev)
        self.lang.setEnabled(dev is None or not dev.is_arm)
        if self.board.currentData():
            return
        if dev is not None and dev.arch == "AVR8X" and self.f_cpu.value() == 8000000:
            self.f_cpu.setValue(4000000)
        elif dev is not None and dev.is_arm and self.f_cpu.value() in (8000000, 4000000,
                                                                        16000000):
            self.f_cpu.setValue(1000000 if dev.arch == "CORTEX-M0PLUS" else 4000000)

    def _port(self):
        text = self.boot_port.currentText().strip()
        i = self.boot_port.findText(text)
        return self.boot_port.itemData(i) if i >= 0 else (text.split()[0] if text else "")

    def _create(self):
        name = self.name.text().strip()
        dev = self.db.get(self.device.currentText())
        if not name or not name.replace("_", "").replace("-", "").isalnum():
            QMessageBox.warning(self, "New project", "Use letters, digits, - and _ for the "
                                "name.")
            return
        if dev is None:
            QMessageBox.warning(self, "New project", "Choose a device of the list.")
            return
        bd = bootmod.board(self.board.currentData() or "")
        start = bd[5] if bd else 0
        info = bootmod.BOARD_INFO.get(bd[0]) if bd else None
        try:
            self.path = proj.new_project(self.folder.text().strip(), name, dev,
                                         self.f_cpu.value(), self.tool.currentData() or "",
                                         "", self.iface.currentData() or "",
                                         self.clock.value() * 1000,
                                         f"{datetime.date.today():%d.%m.%Y}",
                                         flash_start=start, board=bd[0] if bd else "",
                                         led=info["led"] if info and
                                         dev.name == bd[1] else None,
                                         lang="c" if dev.is_arm else self.lang.currentData())
        except (OSError, proj.ProjectError) as e:
            QMessageBox.warning(self, "New project", str(e))
            return
        self.boot = {"kind": self.prog_with.currentData(), "port": self._port(),
                     "protocol": bd[3] if bd else "auto", "baud": bd[4] if bd else 0,
                     "offset": start, "board": bd[0] if bd else ""}
        self.settings["new_device"] = dev.name
        self.settings["new_lang"] = self.lang.currentData()
        self.settings["new_f_cpu"] = self.f_cpu.value()
        self.settings["new_tool"] = self.tool.currentData() or ""
        self.settings["new_board"] = self.board.currentData() or ""
        self.settings["new_iface"] = self.iface.currentData() or ""
        self.settings["new_clock"] = self.clock.value() * 1000
        self.settings["new_prog_with"] = self.prog_with.currentData()
        self.settings["new_port"] = self._port()
        self.accept()


# ── device packs ─────────────────────────────────────────────────────────────
class _Worker(QObject):
    done = pyqtSignal(object, object)               # result, error


def run_in_thread(fn, cb):
    """Run fn() in a thread; cb(result, error) in the GUI thread."""
    w = _Worker()
    w.done.connect(lambda r, e: (cb(r, e), w.deleteLater()))

    def go():
        try:
            w.done.emit(fn(), None)
        except Exception as e:                      # network, zip, disk
            w.done.emit(None, e)
    threading.Thread(target=go, daemon=True).start()
    return w


class PackDialog(QDialog):
    """Installed device packs; newest Microchip packs from the pack server; install from
    a file."""

    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.db = db
        self.changed = False
        self.setWindowTitle("Device packs")
        lay = QVBoxLayout(self)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Pack", "Installed", "Newest", "Source", "Devices"])
        self.tree.setRootIsDecorated(False)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        for i, w in enumerate((170, 90, 90, 90)):
            self.tree.setColumnWidth(i, w)
        lay.addWidget(self.tree, 1)
        self.status = QLabel()
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.check_btn = fixed_button("Check for updates", self._check)
        self.get_btn = fixed_button("Download selected", self._download)
        lay.addLayout(button_row(self.check_btn, self.get_btn,
                                 fixed_button("Install from file", self._from_file),
                                 fixed_button("Close", self.accept)))
        self.latest = {}
        self.workers = []
        self._fill()
        self.resize(720, 420)

    def _fill(self):
        self.tree.clear()
        installed = {p.name: p for p in self.db.packs}
        counts = {}
        for _, pack, _ in self.db.index.values():
            counts[pack.name] = counts.get(pack.name, 0) + 1
        for name in list(devices.AVR_PACKS) + sorted(n for n in installed
                                                     if n not in devices.AVR_PACKS):
            p = installed.get(name)
            it = QTreeWidgetItem([name, p.version if p else "-", self.latest.get(name, ""),
                                  {"studio": "Studio", "xc8": "XC8", "simpleavr": "SimpleAVR"}
                                  .get(p.source, p.source) if p else "",
                                  str(counts.get(name, 0)) if p else ""])
            it.setData(0, Qt.UserRole, name)
            if p:
                it.setToolTip(0, p.path)
            new = self.latest.get(name)
            if new and (not p or devices._version_key(new) > devices._version_key(p.version)):
                for c in range(5):
                    it.setForeground(c, Qt.cyan)
            self.tree.addTopLevelItem(it)

    def _check(self):
        self.status.setText("Asking the Microchip pack server")
        self.check_btn.setEnabled(False)

        def fetch():
            out = {}
            for name in devices.AVR_PACKS:
                try:
                    out[name] = devices.latest_pack_version(name)
                except Exception:
                    pass
            return out

        def done(res, err):
            self.check_btn.setEnabled(True)
            if err or not res:
                self.status.setText(f"No answer from the pack server: {err or 'no data'}")
                return
            self.latest = res
            self._fill()
            self.status.setText("Packs with a newer version are shown in cyan.")
        self.workers.append(run_in_thread(fetch, done))

    def _download(self):
        names = [it.data(0, Qt.UserRole) for it in self.tree.selectedItems()]
        if not names:
            self.status.setText("Select the packs to download.")
            return
        self.get_btn.setEnabled(False)
        self.status.setText(f"Downloading {', '.join(names)}")

        def fetch():
            done_names = []
            for name in names:
                ver = self.latest.get(name) or devices.latest_pack_version(name)
                data = devices.download_pack(name, ver)
                devices.install_atpack(data, self.db.app_pack_dir)
                done_names.append(f"{name} {ver}")
            return done_names

        def done(res, err):
            self.get_btn.setEnabled(True)
            if err:
                self.status.setText(f"Download failed: {err}")
                return
            self.db.refresh()
            self.changed = True
            self._fill()
            self.status.setText("Installed: " + ", ".join(res))
        self.workers.append(run_in_thread(fetch, done))

    def _from_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Install device pack", "",
                                              "Device packs (*.atpack);;All files (*)")
        if not path:
            return
        try:
            dest = devices.install_atpack(path, self.db.app_pack_dir)
        except (OSError, ValueError, Exception) as e:
            self.status.setText(f"Cannot install {os.path.basename(path)}: {e}")
            return
        self.db.refresh()
        self.changed = True
        self._fill()
        self.status.setText(f"Installed into {dest}")


class ArduinoProgDialog(QDialog):
    """An Arduino board as ISP / UPDI programmer: its port, its type, the wiring, and
    putting SimpleAVR's programmer firmware on it. install(board, port) and
    test(port) are the main window's jobs (they run in a thread and log)."""

    def __init__(self, settings, install, test, parent=None):
        import simpleavr_arduinoprog as apg
        from PyQt5.QtWidgets import QPushButton
        super().__init__(parent)
        self.setWindowTitle("Arduino as programmer")
        self.s = settings
        v = QVBoxLayout(self)
        intro = QLabel("An Arduino Uno, Nano, Leonardo, Micro or Zero with SimpleAVR's "
                       "programmer firmware programs AVRs through ISP (classic ATmega / "
                       "ATtiny) or UPDI (tinyAVR 0/1/2, megaAVR 0, AVR Dx / Ex). Choose it "
                       "with 'Arduino programmer' in the toolbar's Program with list.")
        intro.setWordWrap(True)
        v.addWidget(intro)
        f = QFormLayout()
        self.board = QComboBox()
        for b in apg.BOARDS:
            self.board.addItem(b[0], b[0])
        i = self.board.findData(settings.get("arduinoprog_board", ""))
        self.board.setCurrentIndex(max(0, i))
        self.port = QComboBox()
        self.port.setEditable(True)
        for dev, desc in bootmod.list_ports():
            self.port.addItem(dev, dev)
            self.port.setItemData(self.port.count() - 1, desc, Qt.ToolTipRole)
        self.port.setEditText(settings.get("arduinoprog_port", ""))
        self.port.lineEdit().setPlaceholderText("COM3, /dev/ttyACM0, ...")
        f.addRow("Board", self.board)
        f.addRow("Serial port", self.port)
        v.addLayout(f)
        wiring = QLabel(apg.WIRING)
        wiring.setWordWrap(True)
        v.addWidget(wiring)
        note = QLabel("Install firmware writes the programmer through the board's own "
                      "bootloader (the Zero: its native USB port and Arduino's bossac). The "
                      "Leonardo / Micro: if the upload does not find the bootloader, press "
                      "RESET on the board and try again.")
        note.setWordWrap(True)
        v.addWidget(note)
        self.b_install = QPushButton("Install firmware")
        self.b_test = QPushButton("Test connection")
        close = QPushButton("Close")
        self.b_install.clicked.connect(lambda: (self._save(),
                                                install(self.board.currentData(),
                                                        self._port())))
        self.b_test.clicked.connect(lambda: (self._save(), test(self._port())))
        close.clicked.connect(self.accept)
        v.addLayout(button_row(self.b_install, self.b_test, close))
        self.resize(560, self.sizeHint().height())

    def _port(self):
        return self.port.currentText().strip()

    def _save(self):
        self.s["arduinoprog_port"] = self._port()
        self.s["arduinoprog_board"] = self.board.currentData()

    def accept(self):
        self._save()
        super().accept()


# ── new source / header file ─────────────────────────────────────────────
class NewFileDialog(QDialog):
    """Name and folder of a new file in the project, or of a .c / .h module (two files)."""

    def __init__(self, project_dir, folders, start, asm=False, parent=None):
        super().__init__(parent)
        self.project_dir = os.path.normpath(project_dir)
        self.src_ext = ".S" if asm else ".c"
        self.setWindowTitle("Add new file")
        form = QFormLayout(self)
        self.name = QLineEdit()
        form.addRow("File name", self.name)
        self.folder = QComboBox()
        self.folder.setEditable(True)
        self.folder.addItem("")
        for f in sorted(folders, key=str.lower):
            self.folder.addItem(f.replace("\\", "/"))
        try:
            rel = os.path.relpath(start or self.project_dir, self.project_dir)
        except ValueError:
            rel = "."
        self.folder.setEditText("" if rel in (".", "") or rel.startswith("..")
                                else rel.replace("\\", "/"))
        self.folder.lineEdit().setPlaceholderText("project folder; type a new subfolder "
                                                  "like drivers/uart")
        row = QHBoxLayout()
        row.addWidget(self.folder, 1)
        row.addWidget(fixed_button("Browse", self._browse))
        form.addRow("Location", row)
        self.module = QCheckBox(f"Create {self.src_ext}/.h module (two files)")
        form.addRow("", self.module)
        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        form.addRow("Creates", self.preview)
        self.ok = fixed_button("Create", self.accept)
        self.ok.setDefault(True)
        form.addRow(button_row(self.ok, fixed_button("Cancel", self.reject)))
        self.name.textChanged.connect(self._update)
        self.folder.editTextChanged.connect(self._update)
        self.module.toggled.connect(self._toggled)
        self.setMinimumWidth(self.fontMetrics().horizontalAdvance("x") * 70)
        self._toggled(False)
        self.name.setFocus()

    def showEvent(self, e):
        # two lines from the start (a module makes two files): the dialog does not have to
        # grow after it opened, which Windows answers with a setGeometry warning
        self.preview.ensurePolished()
        self.preview.setFixedHeight(2 * self.preview.fontMetrics().lineSpacing() + 4)
        super().showEvent(e)

    def _toggled(self, on):
        self.name.setPlaceholderText("module name without extension, like uart" if on else
                                     f"like uart{self.src_ext} or uart.h")
        self._update()

    def _browse(self):
        start = os.path.join(self.project_dir, self.folder.currentText().strip())
        while not os.path.isdir(start):
            start = os.path.dirname(start)
        d = QFileDialog.getExistingDirectory(self, "Location", start)
        if not d:
            return
        try:
            rel = os.path.relpath(os.path.normpath(d), self.project_dir)
        except ValueError:
            rel = ".."
        if rel.startswith(".."):
            QMessageBox.warning(self, "Add new file", "New files go into the project folder.")
            return
        self.folder.setEditText("" if rel == "." else rel.replace("\\", "/"))

    def paths(self):
        """The files to create (absolute), or raise ValueError with the reason."""
        name = self.name.text().strip()
        if not name:
            raise ValueError("Enter a file name.")
        if any(c in name for c in '\\/:*?"<>|') or name in (".", ".."):
            raise ValueError("The file name must not contain \\ / : * ? \" < > | "
                             "\n(put subfolders into Location).")
        sub = self.folder.currentText().strip().replace("\\", "/").strip("/")
        if os.path.isabs(sub) or ":" in sub or any(c in sub for c in '*?"<>|') or \
                ".." in sub.split("/"):
            raise ValueError("Location is a folder inside the project.")
        where = os.path.normpath(os.path.join(self.project_dir, sub))
        stem, ext = os.path.splitext(name)
        if self.module.isChecked():
            if ext.lower() in (".c", ".h", ".s", ".cpp", ".hpp"):
                name = stem                                 # the extensions are added
            if not name:
                raise ValueError("Enter a module name.")
            return [os.path.join(where, name + self.src_ext), os.path.join(where, name + ".h")]
        if not ext:
            name += self.src_ext
        return [os.path.join(where, name)]

    def _update(self, *_):
        try:
            text = []
            for p in self.paths():
                rel = os.path.relpath(p, self.project_dir).replace("\\", "/")
                text.append(rel + ("  (exists: added, not overwritten)"
                                   if os.path.exists(p) else ""))
            self.preview.setText("\n".join(text))
            self.ok.setEnabled(True)
        except ValueError as e:
            self.preview.setText(str(e))
            self.ok.setEnabled(False)
