"""
simpleavr_hexview.py - viewer and editor for Intel HEX files (.hex, .eep): address, 16 bytes
and the text of each row, go to an address, search for bytes or text, and (when switched on,
with a warning) change bytes and write the file again with correct checksums.
"""
import os
import re

from PyQt5.QtCore import Qt, QAbstractTableModel, QModelIndex
from PyQt5.QtGui import QColor, QRegExpValidator
from PyQt5.QtCore import QRegExp
from PyQt5.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QTableView, QLabel, QLineEdit,
                             QComboBox, QCheckBox, QMessageBox, QHeaderView, QStyledItemDelegate,
                             QAbstractItemView, QFileDialog, QFrame)

import simpleavr_ui as ui

ROW = 16
WARN_TEXT = ("Editing: this changes the program that is flashed. A wrong byte can crash the "
             "program, not do what the source says, or leave the chip unusable until it is "
             "flashed again. A rebuild writes the file again and "
             "throws these changes away. The source code stays as it is.")


class HexImage:
    """Intel HEX content: byte address -> value, plus the start address records."""

    def __init__(self):
        self.mem = {}
        self.extra = []               # start address records (types 3 and 5), as text lines
        self.bad = 0                  # lines with a wrong checksum or format
        self.eol = "\n"

    @classmethod
    def read(cls, path):
        img = cls()
        with open(path, encoding="latin-1", newline="") as f:
            text = f.read()
        img.eol = "\r\n" if "\r\n" in text else "\n"
        base = 0
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                if not line.startswith(":"):
                    raise ValueError
                rec = bytes.fromhex(line[1:])
                if len(rec) < 5 or len(rec) != rec[0] + 5:
                    raise ValueError
            except ValueError:
                img.bad += 1
                continue
            if sum(rec) & 0xFF:
                img.bad += 1
            addr, typ, data = rec[1] << 8 | rec[2], rec[3], rec[4:4 + rec[0]]
            if typ == 0:
                for i, b in enumerate(data):
                    img.mem[base + addr + i] = b
            elif typ == 1:
                break
            elif typ == 2 and len(data) == 2:
                base = (data[0] << 8 | data[1]) << 4
            elif typ == 4 and len(data) == 2:
                base = (data[0] << 8 | data[1]) << 16
            elif typ in (3, 5):
                img.extra.append(line)
        return img

    @staticmethod
    def _record(addr, typ, data):
        rec = bytes([len(data), addr >> 8 & 0xFF, addr & 0xFF, typ]) + bytes(data)
        return ":" + (rec + bytes([(-sum(rec)) & 0xFF])).hex().upper()

    def text(self):
        out = []
        upper = 0
        keys = sorted(self.mem)
        i = 0
        while i < len(keys):
            j = i                                       # one run of consecutive addresses
            while j + 1 < len(keys) and keys[j + 1] == keys[j] + 1:
                j += 1
            a, end = keys[i], keys[j] + 1
            while a < end:
                if a >> 16 != upper:
                    upper = a >> 16
                    out.append(self._record(0, 4, [upper >> 8 & 0xFF, upper & 0xFF]))
                n = min(ROW, end - a, 0x10000 - (a & 0xFFFF))
                out.append(self._record(a & 0xFFFF, 0, [self.mem[a + k] for k in range(n)]))
                a += n
            i = j + 1
        out += self.extra
        out.append(":00000001FF")
        return self.eol.join(out) + self.eol

    def runs(self):
        """[(first address, bytes)] of the consecutive stretches."""
        res = []
        keys = sorted(self.mem)
        i = 0
        while i < len(keys):
            j = i
            while j + 1 < len(keys) and keys[j + 1] == keys[j] + 1:
                j += 1
            res.append((keys[i], bytes(self.mem[k] for k in range(keys[i], keys[j] + 1))))
            i = j + 1
        return res


class HexModel(QAbstractTableModel):
    """Column 0 the row address, 1..16 the bytes, 17 the text."""

    def __init__(self, img, base=0, size=0, parent=None):
        super().__init__(parent)
        self.img = img
        self.base, self.size = base, size               # the memory of the chip (0: unknown)
        self.editable = False
        self.original = dict(img.mem)
        self.marked = set()                             # addresses of the search result
        self._rows()

    def in_range(self, a):
        return self.base <= a < self.base + self.size

    def has(self, a):
        """True for a programmed byte and for an empty (0xFF) byte inside the chip."""
        return a in self.img.mem or self.in_range(a)

    def value(self, a, mem=None):
        mem = self.img.mem if mem is None else mem
        v = mem.get(a)
        return 0xFF if v is None and self.in_range(a) else v

    def _rows(self):
        self.beginResetModel()
        rows = {a & ~(ROW - 1) for a in self.img.mem}
        if self.size:
            rows.update(range(self.base & ~(ROW - 1), self.base + self.size, ROW))
        self.rows = sorted(rows)
        self.endResetModel()

    def set_image(self, img, base=None, size=None):
        self.img = img
        if size is not None:
            self.base, self.size = base or 0, size
        self.original = dict(img.mem)
        self.marked = set()
        self._rows()

    def changed(self):
        cur, org = self.img.mem, self.original
        return {a for a in set(cur) | set(org) if self.value(a, cur) != self.value(a, org)}

    def runs(self):
        """[(first address, bytes)] to search: the chip with its empty bytes as 0xFF."""
        res = []
        rest = {a: v for a, v in self.img.mem.items() if not self.in_range(a)}
        if rest:
            sub = HexImage()
            sub.mem = rest
            res += sub.runs()
        if self.size:
            buf = bytearray(b"\xff" * self.size)
            for a, v in self.img.mem.items():
                if self.in_range(a):
                    buf[a - self.base] = v
            res.append((self.base, bytes(buf)))
        return res

    def revert(self):
        self.img.mem = dict(self.original)
        self.layoutChanged.emit()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else ROW + 2

    def address_of(self, index):
        return self.rows[index.row()] + index.column() - 1

    def row_of(self, addr):
        """The row of an address, or the first one after it (None at the end)."""
        import bisect
        r = bisect.bisect_right(self.rows, addr) - 1
        if r >= 0 and self.has(addr):
            return r
        return min(bisect.bisect_left(self.rows, addr), len(self.rows) - 1) if self.rows \
            else None

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            if section == 0:
                return "Address"
            return f"{section - 1:02X}" if section <= ROW else "Text"
        return None

    def flags(self, index):
        fl = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        if self.editable and 1 <= index.column() <= ROW and \
                self.has(self.address_of(index)):
            fl |= Qt.ItemIsEditable
        return fl

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        base, col = self.rows[index.row()], index.column()
        if role == Qt.DisplayRole or role == Qt.EditRole:
            if col == 0:
                return f"{base:06X}"
            if 1 <= col <= ROW:
                v = self.value(base + col - 1)
                return "--" if v is None else f"{v:02X}"
            return "".join(" " if v is None else chr(v) if 32 <= v < 127 else "."
                           for v in (self.value(base + k) for k in range(ROW)))
        if role == Qt.TextAlignmentRole and col == 0:
            return int(Qt.AlignRight | Qt.AlignVCenter)
        if role == Qt.BackgroundRole and 1 <= col <= ROW:
            a = base + col - 1
            if self.value(a) is not None and self.value(a) != self.value(a, self.original):
                return QColor(255, 150, 40, 120)
            if a in self.marked:
                return QColor(70, 140, 255, 110)
        if role == Qt.ForegroundRole and col == 0:
            return QColor(130, 150, 190)
        if role == Qt.ForegroundRole and 1 <= col <= ROW and \
                self.img.mem.get(base + col - 1) is None:
            return QColor(120, 120, 120)                # empty: not in the file
        return None

    def setData(self, index, value, role=Qt.EditRole):
        if role != Qt.EditRole or not self.editable or not 1 <= index.column() <= ROW:
            return False
        a = self.address_of(index)
        if not self.has(a):
            return False
        try:
            v = int(str(value).strip(), 16)
        except ValueError:
            return False
        if not 0 <= v <= 255:
            return False
        self.img.mem[a] = v
        if v == 0xFF and a not in self.original and self.in_range(a):
            del self.img.mem[a]                         # empty again, nothing to write
        self.dataChanged.emit(self.index(index.row(), 0), self.index(index.row(), ROW + 1))
        return True


class _ByteDelegate(QStyledItemDelegate):
    def createEditor(self, parent, option, index):
        e = QLineEdit(parent)
        e.setMaxLength(2)
        e.setValidator(QRegExpValidator(QRegExp("[0-9A-Fa-f]{1,2}"), e))
        return e


def parse_address(text, word=False):
    t = text.strip().lower().replace("_", "")
    if t.startswith("0x"):
        t = t[2:]
    elif t.endswith("h"):
        t = t[:-1]
    v = int(t, 16)
    return v * 2 if word else v


class HexWindow(QDialog):
    """One hex file: view, search, and (switched on, with a warning) editing."""

    def __init__(self, path, parent=None, base=0, size=0, what=""):
        super().__init__(parent)
        self.path = path
        self.mem_base, self.mem_size, self.mem_what = base, size, what
        self.setWindowFlags(self.windowFlags() | Qt.WindowMinimizeButtonHint
                            | Qt.WindowMaximizeButtonHint)
        self.setAttribute(Qt.WA_DeleteOnClose, False)
        self.matches = []
        self.model = HexModel(HexImage(), base, size)
        lay = QVBoxLayout(self)

        top = QHBoxLayout()
        top.addWidget(QLabel("Go to"))
        self.addr = QLineEdit()
        self.addr.setPlaceholderText("address in hex, e.g. 1F00")
        self.addr.returnPressed.connect(self.go)
        top.addWidget(self.addr, 1)
        self.addr_kind = QComboBox()
        self.addr_kind.addItems(["Byte address", "Word address"])
        self.addr_kind.setToolTip("Intel HEX files and the .lss list use byte addresses; "
                                  "AVR code addresses in the data sheet are word addresses.")
        top.addWidget(self.addr_kind)
        top.addWidget(ui.fixed_button("Go", self.go))
        top.addSpacing(14)
        top.addWidget(QLabel("Search"))
        self.find = QLineEdit()
        self.find.setPlaceholderText("bytes like 0C 94 or text")
        self.find.returnPressed.connect(lambda: self.search(1))
        top.addWidget(self.find, 1)
        self.find_kind = QComboBox()
        self.find_kind.addItems(["Bytes (hex)", "Text"])
        top.addWidget(self.find_kind)
        b_prev = ui.fixed_button("Previous", lambda: self.search(-1))
        b_next = ui.fixed_button("Next", lambda: self.search(1))
        ui._WidthSync([b_prev, b_next])
        top.addWidget(b_prev)
        top.addWidget(b_next)
        lay.addLayout(top)

        self.banner = QLabel(WARN_TEXT)
        self.banner.setWordWrap(True)
        self.banner.setFrameShape(QFrame.Box)
        self.banner.setStyleSheet("QLabel { background: #5a4310; color: #ffe9b0; "
                                  "border: 1px solid #c89b2a; padding: 5px; }")
        self.banner.hide()
        lay.addWidget(self.banner)

        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setFont(ui.mono_font(10))
        self.table.setItemDelegate(_ByteDelegate(self.table))
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed
                                   | QAbstractItemView.AnyKeyPressed)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Fixed)
        hh.setStretchLastSection(True)
        lay.addWidget(self.table, 1)
        self.table.selectionModel().currentChanged.connect(self._cursor)

        bot = QHBoxLayout()
        self.allow = QCheckBox("Allow editing")
        self.allow.setToolTip("Off: the file can only be read. On: double-click a byte to "
                              "change it (hex, two digits).")
        self.allow.clicked.connect(self._allow_clicked)
        bot.addWidget(self.allow)
        self.info = QLabel("")
        bot.addWidget(self.info, 1)
        self.b_revert = ui.fixed_button("Revert", self.revert)
        self.b_reload = ui.fixed_button("Reload", self.reload)
        self.b_save = ui.fixed_button("Save", self.save)
        self.b_saveas = ui.fixed_button("Save as", self.save_as)
        self.b_close = ui.fixed_button("Close", self.close)
        for b in (self.b_revert, self.b_reload, self.b_save, self.b_saveas):
            bot.addWidget(b)
        bot.addWidget(self.b_close)
        ui._WidthSync([self.b_revert, self.b_reload, self.b_save, self.b_saveas, self.b_close])
        lay.addLayout(bot)
        self.setWindowTitle(os.path.basename(path))
        self.reload(first=True)
        fm = self.table.fontMetrics()
        w = fm.horizontalAdvance("0") * 1
        self.table.setColumnWidth(0, w * 10)
        for c in range(1, ROW + 1):
            self.table.setColumnWidth(c, w * 5)
        self.table.setColumnWidth(ROW + 1, w * (ROW + 2))
        self.resize(w * (10 + 5 * ROW + ROW + 8) + 40, max(420, fm.height() * 30))
        self._update()

    # ── reading and writing ──────────────────────────────────────────────
    def reload(self, first=False):
        if not first and self.model.changed():
            if QMessageBox.question(self, "Hex file", "Throw away the changes and read the "
                                    "file again?", QMessageBox.Yes | QMessageBox.Cancel,
                                    QMessageBox.Cancel) != QMessageBox.Yes:
                return
        try:
            img = HexImage.read(self.path)
        except OSError as e:
            QMessageBox.warning(self, "Hex file", str(e))
            return
        self.model.set_image(img, self.mem_base, self.mem_size)
        self.matches = []
        self._update()

    def revert(self):
        if self.model.changed():
            self.model.revert()
            self._update()

    def _write(self, path):
        try:
            with open(path, "w", encoding="latin-1", newline="") as f:
                f.write(self.model.img.text())
        except OSError as e:
            QMessageBox.warning(self, "Hex file", str(e))
            return False
        return True

    def save(self):
        n = len(self.model.changed())
        box = QMessageBox(QMessageBox.Warning, "Save hex file",
                          f"{os.path.basename(self.path)} is written with {n} changed "
                          f"byte{'' if n == 1 else 's'} (all checksums are recalculated).\n\n"
                          "The next build writes this file again from the source code and "
                          "removes the changes.", QMessageBox.NoButton, self)
        ok = box.addButton("Save", QMessageBox.AcceptRole)
        box.addButton("Cancel", QMessageBox.RejectRole)
        box.setDefaultButton(box.buttons()[1])
        box.exec_()
        if box.clickedButton() is ok and self._write(self.path):
            self.model.original = dict(self.model.img.mem)
            self.model.layoutChanged.emit()
            self._update()

    def save_as(self):
        p, _ = QFileDialog.getSaveFileName(self, "Save hex file as", self.path,
                                           "Intel HEX (*.hex *.eep);;All files (*)")
        if p and self._write(p):
            self.path = p
            self.model.original = dict(self.model.img.mem)
            self.setWindowTitle(os.path.basename(p))
            self.model.layoutChanged.emit()
            self._update()

    def closeEvent(self, e):
        if self.model.changed():
            r = QMessageBox.question(self, "Hex file", "There are changed bytes that are not "
                                     "saved. Close anyway?", QMessageBox.Yes | QMessageBox.Cancel,
                                     QMessageBox.Cancel)
            if r != QMessageBox.Yes:
                e.ignore()
                return
        super().closeEvent(e)

    # ── editing switch ───────────────────────────────────────────────────
    def _allow_clicked(self, on):
        if on:
            box = QMessageBox(QMessageBox.Warning, "Edit the hex file", WARN_TEXT +
                              "\n\nEdit anyway?", QMessageBox.NoButton, self)
            yes = box.addButton("Allow editing", QMessageBox.AcceptRole)
            box.addButton("Cancel", QMessageBox.RejectRole)
            box.setDefaultButton(box.buttons()[1])
            box.exec_()
            if box.clickedButton() is not yes:
                self.allow.setChecked(False)
                return
        self.model.editable = on
        self.banner.setVisible(on)
        self.model.layoutChanged.emit()
        self._update()

    def _update(self):
        img = self.model.img
        n = len(self.model.changed())
        if img.mem:
            lo, hi = min(img.mem), max(img.mem)
            txt = (f"{len(img.mem)} bytes, {lo:06X} to {hi:06X}  "
                   f"(words {lo // 2:05X} to {hi // 2:05X})")
        else:
            txt = "no data in the file"
        if self.mem_size:
            txt += (f"   {self.mem_what} {self.mem_size} bytes; the gray FF bytes are empty "
                    "(not in the file)")
        if img.bad:
            txt += f"   {img.bad} line{'' if img.bad == 1 else 's'} with a wrong checksum or format"
        if n:
            txt += f"   {n} byte{'' if n == 1 else 's'} changed"
        self.info.setText(txt)
        self.b_save.setEnabled(bool(n))
        self.b_revert.setEnabled(bool(n))
        self.setWindowTitle(os.path.basename(self.path) + (" *" if n else ""))

    def _cursor(self, cur, _prev):
        if cur.isValid() and 1 <= cur.column() <= ROW:
            a = self.model.address_of(cur)
            v = self.model.value(a)
            self.info.setToolTip(f"byte {a:06X}  word {a // 2:05X}" +
                                 ("" if v is None else f"  value {v:02X} = {v}"))
            self.setWindowTitle(f"{os.path.basename(self.path)}  {a:06X}"
                                + (" *" if self.model.changed() else ""))

    # ── go to and search ─────────────────────────────────────────────────
    def _show(self, addr, length=1):
        r = self.model.row_of(addr)
        if r is None:
            return False
        col = addr - self.model.rows[r] + 1 if addr in self.model.img.mem else 1
        idx = self.model.index(r, col)
        self.table.setCurrentIndex(idx)
        self.table.scrollTo(idx, QAbstractItemView.PositionAtCenter)
        return self.model.has(addr)

    def go(self):
        try:
            a = parse_address(self.addr.text(), self.addr_kind.currentIndex() == 1)
        except ValueError:
            self.info.setText("Enter the address in hex, for example 1F00 or 0x1F00.")
            return
        self.model.marked = set()
        if self._show(a):
            self.table.setFocus()
        else:
            self.info.setText(f"No data at {a:06X}; showing the next address with data.")

    def _pattern(self):
        t = self.find.text()
        if not t:
            return b""
        if self.find_kind.currentIndex() == 1:
            return t.encode("latin-1", "replace")
        h = re.sub(r"0x|[\s,;:-]", "", t, flags=re.I)
        if len(h) % 2 or not re.fullmatch(r"[0-9a-fA-F]+", h):
            raise ValueError
        return bytes.fromhex(h)

    def search(self, step):
        try:
            pat = self._pattern()
        except ValueError:
            self.info.setText("Bytes: pairs of hex digits, for example 0C 94 00 00.")
            return
        if not pat:
            return
        found = []
        for start, data in self.model.runs():
            i = data.find(pat)
            while i >= 0:
                found.append(start + i)
                i = data.find(pat, i + 1)
        if not found:
            self.info.setText("Not found.")
            self.model.marked = set()
            self.model.layoutChanged.emit()
            return
        cur = self.table.currentIndex()
        here = self.model.address_of(cur) if cur.isValid() and 1 <= cur.column() <= ROW \
            else (found[0] - 1 if step > 0 else found[-1] + 1)
        if step > 0:
            nxt = next((a for a in found if a > here), None)
        else:
            nxt = next((a for a in reversed(found) if a < here), None)
        wrapped = nxt is None
        if wrapped:
            nxt = found[0] if step > 0 else found[-1]
        self.model.marked = set(range(nxt, nxt + len(pat)))
        self.model.layoutChanged.emit()
        self._show(nxt)
        k = found.index(nxt) + 1
        self.info.setText(f"Match {k} of {len(found)} at {nxt:06X} (word {nxt // 2:05X})"
                          + ("   (started again from the other end)" if wrapped else ""))
