"""
simpleavr_editor.py - the C editor of SimpleAVR.

CodeEditor     editable source with line numbers, breakpoints (click in the margin; they
               move with the text), the debugger's current line, diagnostics (squiggles,
               margin marks, tooltips), auto indent, comment toggle, bracket matching,
               completion list with argument / keyword templates (Tab jumps between the
               fields), { } added on Enter after if / for / while / else / functions,
               hover, signature help, save with the file's line endings
FindBar        find / replace in the current editor (case, whole word, regular expression)
CHighlighter   C syntax colours

The language features come from a language service (simpleavr_lsp): clangd or the
built-in symbol index. The editor asks it through self.lang (None: no features).
"""

import re
import html

from PyQt5.QtWidgets import (QPlainTextEdit, QTextEdit, QWidget, QListWidget, QListWidgetItem,
                             QToolTip, QMenu, QHBoxLayout, QLineEdit, QCheckBox, QLabel,
                             QToolButton, QAbstractItemView, QFrame)
from PyQt5.QtCore import Qt, QPoint, QPointF, QRectF, QRect, QSize, QTimer, pyqtSignal
from PyQt5.QtGui import (QPainter, QPen, QColor, QFont, QPolygonF, QSyntaxHighlighter,
                         QTextCharFormat, QTextCursor, QTextFormat, QKeySequence)

from simpleavr_ui import mono_font, icon, fixed_button, ICON_YELLOW, COLOR_ERROR, \
    COLOR_WARNING, COLOR_NOTE

INDENT = 4
COLOR_SEVERITY = {1: COLOR_ERROR, 2: COLOR_WARNING, 3: COLOR_NOTE, 4: "#6b7380"}

C_KEYWORDS = (
    "auto break case char const continue default do double else enum extern float for goto if "
    "inline int long register restrict return short signed sizeof static struct switch typedef "
    "union unsigned void volatile while bool true false uint8_t uint16_t uint32_t uint64_t "
    "int8_t int16_t int32_t int64_t size_t NULL").split()
# shown bold with the keywords: more types and words of C / C++ / avr-gcc
C_TYPES_RX = (r"u?int(?:_least|_fast)?(?:8|16|32|64)_t|u?intptr_t|u?intmax_t|ssize_t|"
              r"ptrdiff_t|wchar_t|_Bool|__flash|__memx|_Static_assert|__attribute__|asm|"
              r"__asm__|class|namespace|template|typename|public|private|protected|virtual|"
              r"new|delete|this|nullptr|operator|constexpr|static_assert|noexcept|override")


class Diag:
    """A diagnostic: 0-based positions, severity 1 error, 2 warning, 3 information, 4 hint."""
    __slots__ = ("line", "col", "end_line", "end_col", "severity", "message", "source", "raw")

    def __init__(self, line, col, end_line, end_col, severity, message, source="", raw=None):
        self.line, self.col, self.end_line, self.end_col = line, col, end_line, end_col
        self.severity = severity
        self.message = message
        self.source = source
        self.raw = raw


def _fmt(color, bold=False, italic=False):
    f = QTextCharFormat()
    f.setForeground(QColor(color))
    if bold:
        f.setFontWeight(QFont.Bold)
    f.setFontItalic(italic)
    return f


_TOKEN_RX = re.compile(
    r"(?P<comment>//[^\n]*|/\*.*?(?:\*/|$))|(?P<string>\"(?:\\.|[^\"\\\n])*\"|"
    r"'(?:\\.|[^'\\\n])*')|(?P<pre>^[ \t]*#[ \t]*\w+)|"
    r"(?P<number>\b(?:0[xX][0-9A-Fa-f]+|0[bB][01]+|\d+\.?\d*)[uUlLfF]*\b)|"
    r"(?P<keyword>\b(?:" + "|".join(C_KEYWORDS) + "|" + C_TYPES_RX + r")\b)|"
    r"(?P<macro>\b[A-Z_][A-Z0-9_]{2,}\b)|(?P<name>\b[A-Za-z_]\w*\b)", re.M | re.S)
_TOKEN_STYLE = {"comment": "color:#6a9955; font-style:italic", "string": "color:#ce9178",
                "pre": "color:#c586c0; font-weight:bold", "number": "color:#b5cea8",
                "keyword": "color:#6fb3ff; font-weight:bold", "macro": "color:#d7ba7d"}


def color_c(code):
    """C source as coloured HTML (for popups); line ends and indents are kept."""
    def plain(t):
        return html.escape(t).replace("  ", "&nbsp;&nbsp;").replace("\n", "<br>")
    out, pos = [], 0
    for m in _TOKEN_RX.finditer(code):
        out.append(plain(code[pos:m.start()]))
        style = _TOKEN_STYLE.get(m.lastgroup)
        out.append(f"<span style='{style}'>{plain(m.group())}</span>" if style
                   else plain(m.group()))
        pos = m.end()
    out.append(plain(code[pos:]))
    return "".join(out)


def blank_non_code(text):
    """The text with comments and strings replaced by spaces (same length and lines)."""
    return re.sub(r"//[^\n]*|/\*.*?(?:\*/|\Z)|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'",
                  lambda m: re.sub(r"[^\n]", " ", m.group()), text, flags=re.S)


class CHighlighter(QSyntaxHighlighter):
    def __init__(self, doc):
        super().__init__(doc)
        self.rules = [
            (re.compile(r"\b(0[xX][0-9A-Fa-f]+|0[bB][01]+|\d+\.?\d*)[uUlLfF]*\b"),
             _fmt("#b5cea8")),
            (re.compile(r"\b[A-Z_][A-Z0-9_]{2,}\b"), _fmt("#d7ba7d")),
            (re.compile(r"\b(" + "|".join(C_KEYWORDS) + "|" + C_TYPES_RX + r")\b"),
             _fmt("#6fb3ff", bold=True)),
            (re.compile(r"\"(\\.|[^\"\\])*\"|'(\\.|[^'\\])*'"), _fmt("#ce9178")),
        ]
        self.pre = _fmt("#c586c0")
        self.pre_word = _fmt("#c586c0", bold=True)
        self.comment = _fmt("#6a9955", italic=True)

    def highlightBlock(self, text):
        if re.match(r"^\s*#", text):
            self.setFormat(0, len(text), self.pre)
            d = re.match(r"^\s*#\s*\w*", text)
            self.setFormat(0, d.end(), self.pre_word)      # the directive: #define, #if
            m = re.match(r'^\s*#\s*include\s*([<"][^>"]*[>"])', text)
            if m:
                self.setFormat(m.start(1), len(m.group(1)), _fmt("#ce9178"))
        else:
            for rx, f in self.rules:
                for m in rx.finditer(text):
                    self.setFormat(m.start(), m.end() - m.start(), f)
        # comments last (they win over everything else)
        self.setCurrentBlockState(0)
        i = 0
        if self.previousBlockState() == 1:          # inside /* ... */ from the line before
            end = text.find("*/")
            if end < 0:
                self.setFormat(0, len(text), self.comment)
                self.setCurrentBlockState(1)
                return
            self.setFormat(0, end + 2, self.comment)
            i = end + 2
        while True:
            start = next_comment(text, i)
            if start < 0:
                return
            if text.startswith("//", start):
                self.setFormat(start, len(text) - start, self.comment)
                return
            end = text.find("*/", start + 2)
            if end < 0:
                self.setFormat(start, len(text) - start, self.comment)
                self.setCurrentBlockState(1)
                return
            self.setFormat(start, end + 2 - start, self.comment)
            i = end + 2


def next_comment(text, i):
    """Start of the next // or /* outside a string, or -1."""
    in_str = None
    while i < len(text):
        ch = text[i]
        if in_str:
            if ch == "\\":
                i += 2
                continue
            if ch == in_str:
                in_str = None
        elif ch in "\"'":
            in_str = ch
        elif text.startswith("//", i) or text.startswith("/*", i):
            return i
        i += 1
    return -1


# ── margin ───────────────────────────────────────────────────────────────────
class _Gutter(QWidget):
    def __init__(self, view):
        super().__init__(view)
        self.view = view
        self.setCursor(Qt.PointingHandCursor)
        self.setMouseTracking(True)

    def sizeHint(self):
        return QSize(self.view.gutter_width(), 0)

    def paintEvent(self, event):
        self.view.paint_gutter(self, event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            block = self.view.cursorForPosition(QPoint(0, event.pos().y())).block()
            self.view.breakpoint_clicked.emit(self.view.path, block.blockNumber() + 1)

    def mouseMoveEvent(self, event):
        block = self.view.cursorForPosition(QPoint(0, event.pos().y())).block()
        msgs = [d.message for d in self.view.diagnostics if d.line == block.blockNumber()]
        if msgs:
            QToolTip.showText(event.globalPos(), html.escape("\n".join(msgs)), self)
        else:
            QToolTip.hideText()


# ── completion list ──────────────────────────────────────────────────────────
KIND_GLYPH = {"function": ("f", "#dcdcaa"), "method": ("f", "#dcdcaa"),
              "variable": ("v", "#9cdcfe"), "field": ("m", "#9cdcfe"),
              "macro": ("#", "#c586c0"), "constant": ("c", "#4fc1ff"),
              "enum": ("e", "#4fc1ff"), "enummember": ("e", "#4fc1ff"),
              "struct": ("s", "#4ec9b0"), "type": ("t", "#4ec9b0"),
              "keyword": ("k", "#6fb3ff"), "file": ("h", "#ce9178"),
              "folder": ("d", "#ce9178"), "text": (" ", "#858b95")}


# templates for the statements; Enter at the end of the line adds the { } block
KEYWORD_SNIPPETS = {
    "for": "for (${1:int i = 0}; ${2:i < n}; ${3:i++})$0",
    "if": "if (${1:condition})$0",
    "while": "while (${1:condition})$0",
    "switch": "switch (${1:expression})$0",
}
_SNIP_TAB = re.compile(r"\$(\d+)|\$\{(\d+)(:|\||\})")


def snippet_escape(text):
    return text.replace("\\", "\\\\").replace("$", "\\$").replace("}", "\\}")


def split_params(params):
    """'int a, void (*f)(int, int)' -> ['int a', 'void (*f)(int, int)']"""
    out, depth, cur = [], 0, ""
    for ch in params:
        if ch in "([{<":
            depth += 1
        elif ch in ")]}>":
            depth -= 1
        if ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


def call_snippet(name, params):
    """A call template with one field per argument: name(${1:int a}, ${2:int b})$0"""
    params = (params or "").strip()
    if not params or params == "void":
        return name + "()$0"
    args = ", ".join(f"${{{i}:{snippet_escape(p)}}}"
                     for i, p in enumerate(split_params(params), 1))
    return f"{name}({args})$0"


def parse_snippet(text):
    """An LSP snippet -> (plain text, [[index, start, end], ...] in Tab order, $0 last).
    Nested placeholders keep only the outer field; choices take their first entry."""
    out = []
    n_out = 0
    fields = {}
    stack = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n and text[i + 1] in "$}\\,|":
            out.append(text[i + 1])
            n_out += 1
            i += 2
            continue
        if ch == "$":
            m = _SNIP_TAB.match(text, i)
            if m:
                if m.group(1) is not None or m.group(3) == "}":
                    idx = int(m.group(1) if m.group(1) is not None else m.group(2))
                    if not stack:
                        fields.setdefault(idx, [idx, n_out, n_out])
                    i = m.end()
                    continue
                idx = int(m.group(2))
                if m.group(3) == "|":
                    end = text.find("|}", m.end())
                    if end < 0:
                        end = n
                    first = text[m.end():end].split(",")[0]
                    if not stack:
                        fields.setdefault(idx, [idx, n_out, n_out + len(first)])
                    out.append(first)
                    n_out += len(first)
                    i = end + 2
                    continue
                stack.append((idx, n_out))
                i = m.end()
                continue
        if ch == "}" and stack:
            idx, start = stack.pop()
            if not stack:
                fields.setdefault(idx, [idx, start, n_out])
            i += 1
            continue
        out.append(ch)
        n_out += 1
        i += 1
    order = [fields[k] for k in sorted(k for k in fields if k)]
    order.append(fields.get(0, [0, n_out, n_out]))
    return "".join(out), order


class CompletionItem:
    __slots__ = ("label", "kind", "detail", "insert", "filter", "sort", "edit", "extra",
                 "doc", "snippet")

    def __init__(self, label, kind="text", detail="", insert=None, filter_text=None,
                 sort=None, edit=None, extra=None, doc="", snippet=False):
        self.label = label
        self.kind = kind
        self.detail = detail
        self.insert = insert if insert is not None else label
        self.filter = filter_text or label
        self.sort = sort or label.lower()
        self.edit = edit            # (line0, col0, line1, col1, text) replacing the word
        self.extra = extra or []    # more edits [(l0, c0, l1, c1, text)] (e.g. #include)
        self.doc = doc
        self.snippet = snippet      # insert / edit text is an LSP snippet ($1, ${2:arg}, $0)


class CompletionPopup(QListWidget):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor
        self.setWindowFlags(Qt.ToolTip | Qt.FramelessWindowHint)
        self.setFocusPolicy(Qt.NoFocus)
        self.setFont(mono_font(9))
        self.setUniformItemSizes(True)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setStyleSheet("QListWidget { background: #252930; border: 1px solid #596473; }"
                           "QListWidget::item:selected { background: #315f94; }")
        self.items = []
        self.itemClicked.connect(lambda _: self.editor.accept_completion())

    def show_items(self, items, prefix):
        self.items = items
        self.refilter(prefix)

    def refilter(self, prefix):
        self.clear()
        p = prefix.lower()
        ranked = []
        for it in self.items:
            f = it.filter.lower()
            if not p:
                score = 0
            elif f.startswith(p):
                score = 0 if it.filter.startswith(prefix) else 1
            elif p in f:
                score = 2
            elif _subsequence(p, f):
                score = 3
            else:
                continue
            ranked.append((score, it.sort, it))
        ranked.sort(key=lambda r: (r[0], r[1]))
        for _, _, it in ranked[:300]:
            glyph, color = KIND_GLYPH.get(it.kind, (" ", "#858b95"))
            text = f"{glyph} {it.label}"
            if it.detail:
                text += f"   {it.detail}"
            li = QListWidgetItem(text)
            li.setData(Qt.UserRole, it)
            li.setForeground(QColor("#e2e5e9"))
            li.setToolTip(it.doc or it.detail)
            self.addItem(li)
        if self.count() == 0:
            self.hide()
            return False
        self.setCurrentRow(0)
        fm = self.fontMetrics()
        w = min(560, max(240, max(fm.horizontalAdvance(self.item(i).text())
                                  for i in range(min(self.count(), 50))) + 30))
        h = min(12, self.count()) * (fm.height() + 2) + 6
        rect = self.editor.cursorRect()
        pos = self.editor.viewport().mapToGlobal(QPoint(rect.left(), rect.bottom() + 2))
        self.setGeometry(pos.x(), pos.y(), w, h)
        self.show()
        return True

    def current(self):
        li = self.currentItem()
        return li.data(Qt.UserRole) if li is not None else None

    def move(self, delta):
        r = max(0, min(self.count() - 1, self.currentRow() + delta))
        self.setCurrentRow(r)


def _subsequence(p, s):
    i = 0
    for ch in s:
        if i < len(p) and ch == p[i]:
            i += 1
    return i == len(p)


# ── editor ───────────────────────────────────────────────────────────────────
class CodeEditor(QPlainTextEdit):
    """Source editor. Line numbers in the API are 1-based (like gcc / gdb)."""

    breakpoint_clicked = pyqtSignal(str, int)           # path, line
    run_to_line = pyqtSignal(str, int)
    breakpoints_moved = pyqtSignal(str, dict)           # path, {old line: new line}
    modified_changed = pyqtSignal(object, bool)         # editor, modified
    text_edited = pyqtSignal(object)                    # editor (for the language service)
    go_to = pyqtSignal(str, int, int)                   # path, line, col (1-based line)
    references_found = pyqtSignal(str, list)            # title, [(path, line, col, text)]
    edits_requested = pyqtSignal(dict)                  # {path: [(l0, c0, l1, c1, text)]}
    status = pyqtSignal(str)

    def __init__(self, path, parent=None):
        super().__init__(parent)
        self.path = path
        self.lang = None
        self.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.setFont(mono_font(10))
        self.setTabStopDistance(INDENT * self.fontMetrics().horizontalAdvance(" "))
        self.breakpoints = set()
        self.current = None             # line of the PC (top frame)
        self.frame_line = None          # line of a selected outer frame
        self.diagnostics = []
        self.find_hits = []             # (start, end) of the find matches
        self.use_tabs = False
        self.crlf = False
        self.encoding = "utf-8"
        self.gutter = _Gutter(self)
        self.highlighter = CHighlighter(self.document())
        self.popup = CompletionPopup(self)
        self.popup.hide()
        self._completion_start = None   # document position where the completed word starts
        self._snip = None               # active template: {"fields": [[i, s, e]], "cur",
        #                                 "span": [s, e]} (positions follow the edits)
        self._sig_shown = False
        self._block_count = 1
        self._loading = False
        self.blockCountChanged.connect(lambda _: self._update_margin())
        self.updateRequest.connect(self._update_gutter)
        self.cursorPositionChanged.connect(self._cursor_moved)
        self.selectionChanged.connect(self._refresh_selections)
        self.document().contentsChange.connect(self._contents_change)
        self.document().modificationChanged.connect(
            lambda m: self.modified_changed.emit(self, m))
        self.textChanged.connect(self._text_changed)
        self.complete_timer = QTimer(self)
        self.complete_timer.setSingleShot(True)
        self.complete_timer.setInterval(180)
        self.complete_timer.timeout.connect(lambda: self.complete(auto=True))
        self.hover_timer = QTimer(self)
        self.hover_timer.setSingleShot(True)
        self.hover_timer.setInterval(600)
        self.hover_timer.timeout.connect(self._hover)
        self._hover_pos = None
        self.viewport().setMouseTracking(True)
        self.load()
        self._update_margin()

    # ── file ─────────────────────────────────────────────────────────────
    def load(self):
        try:
            with open(self.path, "rb") as f:
                raw = f.read()
        except OSError as e:
            raw = f"/* cannot read {self.path}: {e} */".encode()
        try:
            text = raw.decode("utf-8")
            self.encoding = "utf-8"
        except UnicodeDecodeError:
            text = raw.decode("latin-1")
            self.encoding = "latin-1"
        if text.startswith("\ufeff"):
            text = text[1:]
            self.encoding = "utf-8-sig"
        self.crlf = "\r\n" in text
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        lines = text.split("\n")
        tabs = sum(1 for l in lines if l.startswith("\t"))
        spaces = sum(1 for l in lines if l.startswith("    "))
        self.use_tabs = tabs > spaces
        v = self.verticalScrollBar().value()
        pos = self.textCursor().position()
        self.find_hits = []             # they belong to the old text
        self._completion_start = None
        self._snip = None
        self._loading = True
        self.setPlainText(text)
        self._loading = False
        self._block_count = self.blockCount()
        cur = self.textCursor()
        cur.setPosition(min(pos, len(text)))
        self.setTextCursor(cur)
        self.verticalScrollBar().setValue(v)
        self.document().setModified(False)
        self._refresh_selections()

    reload = load

    def text_for_save(self):
        text = self.toPlainText()
        if self.crlf:
            text = text.replace("\n", "\r\n")
        return text

    def save(self):
        """Write the file. Returns an error text or ''."""
        try:
            with open(self.path, "w", encoding=self.encoding, newline="") as f:
                f.write(self.text_for_save())
        except (OSError, UnicodeEncodeError) as e:
            return str(e)
        self.document().setModified(False)
        return ""

    def is_modified(self):
        return self.document().isModified()

    # ── margin ───────────────────────────────────────────────────────────
    def gutter_width(self):
        digits = max(3, len(str(self.blockCount())))
        return 26 + self.fontMetrics().horizontalAdvance("9") * digits + 12

    def _update_margin(self):
        self.setViewportMargins(self.gutter_width(), 0, 0, 0)

    def _update_gutter(self, rect, dy):
        if dy:
            self.gutter.scroll(0, dy)
        else:
            self.gutter.update(0, rect.y(), self.gutter.width(), rect.height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        cr = self.contentsRect()
        self.gutter.setGeometry(QRect(cr.left(), cr.top(), self.gutter_width(), cr.height()))

    def paint_gutter(self, w, event):
        p = QPainter(w)
        p.fillRect(event.rect(), QColor("#1c2026"))
        p.setRenderHint(QPainter.Antialiasing)
        block = self.firstVisibleBlock()
        top = self.blockBoundingGeometry(block).translated(self.contentOffset()).top()
        fh = self.fontMetrics().height()
        p.setFont(self.font())
        cur_line = self.textCursor().blockNumber() + 1
        sev = {}
        for d in self.diagnostics:
            sev[d.line + 1] = min(sev.get(d.line + 1, 9), d.severity)
        while block.isValid() and top <= event.rect().bottom():
            n = block.blockNumber() + 1
            if block.isVisible():
                cy = top + fh / 2
                bp = n in self.breakpoints
                if bp:
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor("#e0393e"))
                    p.drawEllipse(QPointF(11, cy), 7, 7)
                if n == self.current or n == self.frame_line:
                    k = 0.6 if bp else 1.0
                    p.setPen(QPen(QColor("#202329"), 1))
                    p.setBrush(QColor(ICON_YELLOW if n == self.current else "#7fb2e5"))
                    p.drawPolygon(QPolygonF([QPointF(11 + dx * k, cy + dy * k) for dx, dy in
                                             ((-7, -5), (1, -5), (7, 0), (1, 5), (-7, 5))]))
                p.setPen(QColor("#e2e5e9" if n in (self.current, cur_line) else "#6b7380"))
                p.drawText(QRectF(22, top, w.width() - 34, fh), Qt.AlignRight, str(n))
                if n in sev:
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor(COLOR_SEVERITY.get(sev[n], COLOR_NOTE)))
                    p.drawRoundedRect(QRectF(w.width() - 8, top + 2, 4, fh - 4), 1.5, 1.5)
            block = block.next()
            top += self.blockBoundingRect(block).height() if block.isValid() else fh

    # ── markers ──────────────────────────────────────────────────────────
    def set_breakpoints(self, lines):
        self.breakpoints = set(lines)
        self.gutter.update()

    def set_current(self, line, frame_line=None):
        self.current = line
        self.frame_line = frame_line
        self._refresh_selections()
        target = line or frame_line
        if target:
            self.goto(target)

    def _update_lines(self):
        self._refresh_selections()

    def set_diagnostics(self, diags):
        self.diagnostics = list(diags)
        self._refresh_selections()

    def goto(self, line, col=0, select_word=False):
        block = self.document().findBlockByNumber(max(0, line - 1))
        if not block.isValid():
            return
        cur = QTextCursor(block)
        cur.setPosition(block.position() + min(col, max(0, block.length() - 1)))
        if select_word:
            cur.select(QTextCursor.WordUnderCursor)
        self.setTextCursor(cur)
        self.centerCursor()

    def cursor_line(self):
        return self.textCursor().blockNumber() + 1

    def cursor_pos(self, cursor=None):
        """(line, col) 0-based of the cursor (the language service's positions)."""
        c = cursor or self.textCursor()
        return c.blockNumber(), c.positionInBlock()

    def doc_pos(self, line, col):
        block = self.document().findBlockByNumber(line)
        if not block.isValid():
            return self.document().characterCount() - 1
        return block.position() + min(col, block.length() - 1)

    def _sel(self, start, end, bg=None, underline=None, full=False):
        s = QTextEdit.ExtraSelection()
        if bg:
            s.format.setBackground(QColor(bg))
        if underline:
            s.format.setUnderlineStyle(QTextCharFormat.WaveUnderline)
            s.format.setUnderlineColor(QColor(underline))
        if full:
            s.format.setProperty(QTextFormat.FullWidthSelection, True)
        last = max(0, self.document().characterCount() - 1)
        c = QTextCursor(self.document())
        c.setPosition(max(0, min(start, last)))
        c.setPosition(max(0, min(end, last)), QTextCursor.KeepAnchor)
        s.cursor = c
        return s

    def _refresh_selections(self):
        sels = []
        doc = self.document()
        cur = self.textCursor()
        if not cur.hasSelection():
            sels.append(self._sel(cur.block().position(), cur.block().position(),
                                  "#1f242c", full=True))
        for line, color in ((self.frame_line, "#23344a"), (self.current, "#45421f")):
            if not line:
                continue
            block = doc.findBlockByNumber(line - 1)
            if block.isValid():
                sels.append(self._sel(block.position(), block.position(), color, full=True))
        for a, b in self._occurrences():
            sels.append(self._sel(a, b, "#3d5170"))
        for a, b in self.find_hits[:2000]:
            sels.append(self._sel(a, b, "#4a3f1a"))
        if self._snip is not None:
            for idx, a, b in self._snip["fields"]:
                if idx and b > a:
                    sels.append(self._sel(a, b, "#2b3d55"))
        for d in self.diagnostics:
            a = self.doc_pos(d.line, d.col)
            b = self.doc_pos(d.end_line, d.end_col)
            if b <= a:                              # mark the word at the position
                c = QTextCursor(doc)
                c.setPosition(a)
                c.movePosition(QTextCursor.EndOfWord, QTextCursor.KeepAnchor)
                b = max(c.position(), a + 1)
            sels.append(self._sel(a, b, underline=COLOR_SEVERITY.get(d.severity, COLOR_NOTE)))
        sels += self._bracket_match()
        self.setExtraSelections(sels)
        self.gutter.update()

    def marked_name(self):
        """The identifier that is selected, or that the cursor is in."""
        cur = self.textCursor()
        if cur.hasSelection():
            word = cur.selectedText()
        else:
            text, col = cur.block().text(), cur.positionInBlock()
            word = next((m.group() for m in re.finditer(r"\w+", text)
                         if m.start() <= col <= m.end()), "")
        if not re.fullmatch(r"[A-Za-z_]\w*", word) or word in C_KEYWORDS:
            return ""
        return word

    def _occurrences(self):
        """(start, end) of every use of the marked name in this file."""
        word = self.marked_name()
        if not word:
            return []
        rev = self.document().revision()
        if getattr(self, "_code_rev", None) != rev:
            self._code_rev, self._code = rev, blank_non_code(self.toPlainText())
        rx = re.compile(r"\b" + re.escape(word) + r"\b")
        return [m.span() for m in rx.finditer(self._code)][:2000]

    # ── brackets ─────────────────────────────────────────────────────────
    PAIRS = {"(": ")", "[": "]", "{": "}"}
    CLOSERS = {")": "(", "]": "[", "}": "{"}

    def _bracket_match(self):
        doc = self.document()
        pos = self.textCursor().position()
        for p in (pos, pos - 1):
            if p < 0:
                continue
            ch = doc.characterAt(p)
            if ch in self.PAIRS or ch in self.CLOSERS:
                other = self._find_match(p, ch)
                color = "#3b4d63" if other is not None else "#6b2a2a"
                out = [self._sel(p, p + 1, color)]
                if other is not None:
                    out.append(self._sel(other, other + 1, color))
                return out
        return []

    def _find_match(self, p, ch):
        text = self.toPlainText()
        if ch in self.PAIRS:
            want, step = self.PAIRS[ch], 1
        else:
            want, step = self.CLOSERS[ch], -1
        depth = 0
        i = p
        n = len(text)
        limit = 200000
        while 0 <= i < n and limit:
            limit -= 1
            c = text[i]
            if c == ch:
                depth += 1
            elif c == want:
                depth -= 1
                if depth == 0:
                    return i
            i += step
        return None

    # ── edits ────────────────────────────────────────────────────────────
    def _contents_change(self, pos, removed, added):
        if self._snip is not None:
            self._snip_adjust(pos, removed, added)
        n = self.blockCount()
        delta = n - self._block_count
        self._block_count = n
        if self._loading or not delta or not self.breakpoints:
            return
        block = self.document().findBlock(pos)
        line = block.blockNumber() + 1
        at_start = pos == block.position()
        moved = {}
        for l in self.breakpoints:
            if l > line or (l == line and at_start and delta > 0):
                new = l + delta
                if delta < 0 and new < line:
                    new = line
                moved[l] = new
        if moved:
            self.breakpoints = {moved.get(l, l) for l in self.breakpoints}
            self.breakpoints_moved.emit(self.path, moved)
            self.gutter.update()

    def _text_changed(self):
        if not self._loading:
            self.find_hits = []
            self.text_edited.emit(self)

    def _cursor_moved(self):
        if self._snip is not None:
            p = self.textCursor().position()
            s, e = self._snip["span"]
            if not s <= p <= e:
                self._snip = None
        self._refresh_selections()
        if self.popup.isVisible() and self._completion_start is not None:
            pos = self.textCursor().position()
            if pos < self._completion_start:
                self.popup.hide()

    def indent_text(self, level_cols):
        if self.use_tabs:
            return "\t" * (level_cols // INDENT) + " " * (level_cols % INDENT)
        return " " * level_cols

    @staticmethod
    def _indent_cols(text):
        cols = 0
        for ch in text:
            if ch == " ":
                cols += 1
            elif ch == "\t":
                cols = (cols // INDENT + 1) * INDENT
            else:
                break
        return cols

    def _lead(self, text):
        return len(text) - len(text.lstrip(" \t"))

    def _selected_blocks(self):
        c = self.textCursor()
        doc = self.document()
        a = doc.findBlock(c.selectionStart())
        b = doc.findBlock(c.selectionEnd())
        if c.hasSelection() and b.position() == c.selectionEnd() and b != a:
            b = b.previous()
        return a, b

    def _shift_lines(self, out=False):
        a, b = self._selected_blocks()
        c = QTextCursor(self.document())
        c.beginEditBlock()
        block = a
        while True:
            t = block.text()
            if t.strip() or not out:
                cols = self._indent_cols(t)
                new = max(0, (cols - 1) // INDENT * INDENT) if out else \
                    (cols // INDENT + 1) * INDENT
                if t.strip():
                    c.setPosition(block.position())
                    c.setPosition(block.position() + self._lead(t), QTextCursor.KeepAnchor)
                    c.insertText(self.indent_text(new))
            if block == b:
                break
            block = block.next()
        c.endEditBlock()
        sel = QTextCursor(self.document())
        sel.setPosition(a.position())
        sel.setPosition(b.position() + b.length() - 1, QTextCursor.KeepAnchor)
        self.setTextCursor(sel)

    def toggle_comment(self):
        a, b = self._selected_blocks()
        blocks = []
        block = a
        while True:
            blocks.append(block)
            if block == b:
                break
            block = block.next()
        texts = [bl.text() for bl in blocks if bl.text().strip()]
        if not texts:
            return
        uncomment = all(t.lstrip().startswith("//") for t in texts)
        col = min(self._lead(t) for t in texts)
        c = QTextCursor(self.document())
        c.beginEditBlock()
        for bl in blocks:
            t = bl.text()
            if not t.strip():
                continue
            if uncomment:
                i = t.index("//")
                n = 3 if t[i:i + 3] == "// " else 2
                c.setPosition(bl.position() + i)
                c.setPosition(bl.position() + i + n, QTextCursor.KeepAnchor)
                c.removeSelectedText()
            else:
                c.setPosition(bl.position() + col)
                c.insertText("// ")
        c.endEditBlock()

    def duplicate_line(self):
        c = self.textCursor()
        if c.hasSelection():
            text = c.selectedText()
            c.setPosition(c.selectionEnd())
            c.insertText(text)
            return
        block = c.block()
        c2 = QTextCursor(block)
        c2.movePosition(QTextCursor.EndOfBlock)
        c2.insertText("\n" + block.text())

    def move_lines(self, down):
        a, b = self._selected_blocks()
        if (down and not b.next().isValid()) or (not down and not a.previous().isValid()):
            return
        c = QTextCursor(self.document())
        c.beginEditBlock()
        c.setPosition(a.position())
        c.setPosition(b.position() + b.length() - 1, QTextCursor.KeepAnchor)
        text = c.selectedText().replace("\u2029", "\n")
        if down:
            nxt = b.next()
            c.setPosition(a.position())
            c.setPosition(nxt.position() + nxt.length() - 1, QTextCursor.KeepAnchor)
            c.insertText(nxt.text() + "\n" + text)
            start = a.position() + len(nxt.text()) + 1
        else:
            prv = a.previous()
            c.setPosition(prv.position())
            c.setPosition(b.position() + b.length() - 1, QTextCursor.KeepAnchor)
            c.insertText(text + "\n" + prv.text())
            start = prv.position()
        c.endEditBlock()
        sel = QTextCursor(self.document())
        sel.setPosition(start)
        sel.setPosition(start + len(text), QTextCursor.KeepAnchor)
        self.setTextCursor(sel)

    def apply_edits(self, edits):
        """[(line0, col0, line1, col1, text)] as one undo step; positions are those of
        the text before the edits."""
        if not edits:
            return
        spans = []
        for l0, c0, l1, c1, text in edits:
            spans.append((self.doc_pos(l0, c0), self.doc_pos(l1, c1), text))
        spans.sort(key=lambda s: (s[0], s[1]), reverse=True)
        c = QTextCursor(self.document())
        c.beginEditBlock()
        for a, b, text in spans:
            c.setPosition(a)
            c.setPosition(b, QTextCursor.KeepAnchor)
            c.insertText(text)
        c.endEditBlock()

    # ── keys ─────────────────────────────────────────────────────────────
    def keyPressEvent(self, e):
        key, mods = e.key(), e.modifiers()
        ctrl = bool(mods & Qt.ControlModifier)
        shift = bool(mods & Qt.ShiftModifier)
        alt = bool(mods & Qt.AltModifier)
        if self.popup.isVisible():
            if key in (Qt.Key_Up, Qt.Key_Down):
                self.popup.move(-1 if key == Qt.Key_Up else 1)
                return
            if key in (Qt.Key_PageUp, Qt.Key_PageDown):
                self.popup.move(-10 if key == Qt.Key_PageUp else 10)
                return
            if key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Tab):
                self.accept_completion()
                return
            if key == Qt.Key_Escape:
                self.popup.hide()
                return
        if key == Qt.Key_Escape and self._snip is not None:
            self.end_snippet()
            return
        if key == Qt.Key_Escape and self._sig_shown:
            QToolTip.hideText()
            self._sig_shown = False
            return
        if self._snip is not None and not ctrl:
            if key == Qt.Key_Tab:
                self._snip_goto(self._snip["cur"] + 1)
                return
            if key == Qt.Key_Backtab:
                self._snip_goto(max(0, self._snip["cur"] - 1))
                return
            if key in (Qt.Key_Return, Qt.Key_Enter):
                # finish the template: to its end ($0); a new line only when nothing follows
                fin = self._snip["fields"][-1]
                self.end_snippet()
                c = self.textCursor()
                c.setPosition(fin[1])
                self.setTextCursor(c)
                if c.block().text()[c.positionInBlock():].strip():
                    return
                self._newline()
                return
            t = e.text()
            if t in (")", "]", ";", ",") and self._skip_closer(t):
                return
        if ctrl and key == Qt.Key_Space:
            if shift:
                self.signature_help()
            else:
                self.complete(auto=False)
            return
        if ctrl and key in (Qt.Key_Slash, Qt.Key_NumberSign):
            self.toggle_comment()
            return
        if ctrl and not shift and key == Qt.Key_D:
            self.duplicate_line()
            return
        if alt and key in (Qt.Key_Up, Qt.Key_Down):
            self.move_lines(key == Qt.Key_Down)
            return
        if key == Qt.Key_Tab and not ctrl:
            if self.textCursor().hasSelection() and "\u2029" in \
                    self.textCursor().selectedText():
                self._shift_lines(False)
            else:
                c = self.textCursor()
                if self.use_tabs:
                    c.insertText("\t")
                else:
                    c.insertText(" " * (INDENT - c.positionInBlock() % INDENT))
            return
        if key == Qt.Key_Backtab:
            self._shift_lines(True)
            return
        if key in (Qt.Key_Return, Qt.Key_Enter) and not ctrl:
            self._newline()
            return
        if key == Qt.Key_Home and not ctrl:
            c = self.textCursor()
            lead = self._lead(c.block().text())
            target = c.block().position() + (lead if c.positionInBlock() != lead else 0)
            c.setPosition(target, QTextCursor.KeepAnchor if shift else QTextCursor.MoveAnchor)
            self.setTextCursor(c)
            return
        if key == Qt.Key_Backspace and not self.use_tabs and not self.textCursor().hasSelection():
            c = self.textCursor()
            before = c.block().text()[:c.positionInBlock()]
            if before and not before.strip(" ") and len(before) >= 1:
                n = (len(before) - 1) % INDENT + 1
                c.movePosition(QTextCursor.Left, QTextCursor.KeepAnchor, n)
                c.removeSelectedText()
                self._after_key(e.text(), deleted=True)
                return
        if not ctrl and not (alt and not e.text()) and self._pair_key(key, e.text()):
            return
        if e.text() == "}":
            c = self.textCursor()
            t = c.block().text()
            if not t[:c.positionInBlock()].strip():
                open_pos = self._open_brace_before(c.position())
                c.beginEditBlock()
                if open_pos is not None:
                    ob = self.document().findBlock(open_pos)
                    cols = self._indent_cols(ob.text())
                else:
                    cols = max(0, self._indent_cols(t) - INDENT)
                c.setPosition(c.block().position())
                c.setPosition(c.block().position() + self._lead(t), QTextCursor.KeepAnchor)
                c.insertText(self.indent_text(cols))
                c.insertText("}")
                c.endEditBlock()
                self.setTextCursor(c)
                return
        super().keyPressEvent(e)
        self._after_key(e.text())

    def _in_text(self):
        """True when the cursor is inside a string, a character or a comment."""
        before = self._line_before_cursor()
        before = re.sub(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'", "", before)
        before = re.sub(r"/\*.*?\*/", "", before)
        if "//" in before or "/*" in before or '"' in before or "'" in before:
            return True
        head = self.toPlainText()[:self.textCursor().block().position()]
        return head.rfind("/*") > head.rfind("*/")

    def _pair_key(self, key, t):
        """( [ { bring their closer and the cursor stays in between; typing a closer that
        is there already only steps over it; Backspace removes an empty pair."""
        c = self.textCursor()
        nxt = self.document().characterAt(c.position())
        if key == Qt.Key_Backspace:
            if c.hasSelection() or c.position() == 0:
                return False
            prev = self.document().characterAt(c.position() - 1)
            if self.PAIRS.get(prev) != nxt or self._in_text():
                return False
            c.beginEditBlock()
            c.deleteChar()
            c.deletePreviousChar()
            c.endEditBlock()
            self.setTextCursor(c)
            self._after_key("", deleted=True)
            return True
        if t in self.PAIRS:
            if self._in_text():
                return False
            if c.hasSelection():                        # put the pair around it
                text = c.selectedText()
                start = c.selectionStart()
                c.insertText(t + text + self.PAIRS[t])
                c.setPosition(start + 1)
                c.setPosition(start + 1 + len(text), QTextCursor.KeepAnchor)
                self.setTextCursor(c)
                return True
            if nxt not in ("", "\u2029", " ", "\t", ")", "]", "}", ";", ",", ":"):
                return False                            # in front of a word: only the opener
            c.insertText(t + self.PAIRS[t])
            c.movePosition(QTextCursor.Left)
            self.setTextCursor(c)
            self._after_key(t)
            return True
        if t in self.CLOSERS and nxt == t and not c.hasSelection() and not self._in_text():
            opener = self.CLOSERS[t]
            if t == "}":
                missing = self._unclosed_brace()
            else:
                line = self._code_part(c.block().text())
                missing = line.count(opener) > line.count(t)
            if missing:
                return False
            c.movePosition(QTextCursor.Right)
            self.setTextCursor(c)
            self._after_key(t)
            return True
        if t == "}" and not c.hasSelection() and not c.block().text().strip() \
                and not self._unclosed_brace():
            # the automatic } is below the empty line: go to it, drop the empty line
            nb = c.block().next()
            while nb.isValid() and not nb.text().strip():
                nb = nb.next()
            if nb.isValid() and nb.text().lstrip().startswith("}"):
                c.beginEditBlock()
                c.setPosition(c.block().position())
                c.setPosition(nb.position(), QTextCursor.KeepAnchor)
                c.removeSelectedText()
                c.setPosition(c.block().position() + self._lead(c.block().text()) + 1)
                c.endEditBlock()
                self.setTextCursor(c)
                return True
        return False

    def _open_brace_before(self, pos):
        text = self.toPlainText()
        depth = 0
        i = pos - 1
        while i >= 0:
            ch = text[i]
            if ch == "}":
                depth += 1
            elif ch == "{":
                if depth == 0:
                    return i
                depth -= 1
            i -= 1
        return None

    def _newline(self):
        c = self.textCursor()
        block_text = c.block().text()
        before = block_text[:c.positionInBlock()]
        after = block_text[c.positionInBlock():]
        if not c.hasSelection() and after.strip() == ")" and \
                self._brace_block(block_text.rstrip(), c.block()) is not None:
            c.movePosition(QTextCursor.EndOfBlock)
            before, after = block_text, ""
        cols = self._indent_cols(block_text) if block_text.strip() else \
            self._indent_cols(before)
        stripped = before.rstrip()
        extra = stripped.endswith("{") or (stripped.endswith(":") and
                                           re.match(r"\s*(case\b|default\b)", before))
        brace = None
        if not c.hasSelection() and not after.strip() and not extra:
            brace = self._brace_block(before, c.block())
            if brace is None and self._control_header(self._code_part(before)):
                cols += INDENT              # if (...) without braces: its one statement
        c.beginEditBlock()
        c.removeSelectedText()
        if brace and after:                 # blanks after the cursor
            c.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
            c.removeSelectedText()
        # drop trailing blanks of the line we leave
        if before != before.rstrip() and not after.strip():
            c.movePosition(QTextCursor.Left, QTextCursor.KeepAnchor,
                           len(before) - len(before.rstrip()))
            c.removeSelectedText()
        if brace:
            # Allman: the { under the statement, the cursor in the body, the } below
            c.insertText("\n" + self.indent_text(cols) + "{\n" +
                         self.indent_text(cols + INDENT))
            keep = c.position()
            c.insertText("\n" + self.indent_text(cols) + brace)
            c.setPosition(keep)
        elif extra:
            c.insertText("\n" + self.indent_text(cols + INDENT))
            if stripped.endswith("{") and not after.strip() and self._unclosed_brace():
                # a typed { gets its }
                keep = c.position()
                semi = re.search(r"=\s*\{$", stripped) or \
                    self._is_type_body(self._code_part(stripped)[:-1])
                c.insertText("\n" + self.indent_text(cols) + ("};" if semi else "}"))
                c.setPosition(keep)
            elif after.lstrip().startswith("}"):
                keep = c.position()
                if stripped.endswith("{") and after.strip() == "}" and (
                        re.search(r"=\s*\{$", stripped) or
                        self._is_type_body(self._code_part(stripped)[:-1])):
                    c.movePosition(QTextCursor.EndOfBlock)
                    c.insertText(";")
                    c.setPosition(keep)
                c.insertText("\n" + self.indent_text(cols))
                c.setPosition(keep)
                # remove the blanks that were before the }
                c2 = QTextCursor(c)
                c2.movePosition(QTextCursor.NextBlock)
                t = c2.block().text()
                lead = self._lead(t) - len(self.indent_text(cols))
                if lead > 0:
                    c2.setPosition(c2.block().position() + len(self.indent_text(cols)))
                    c2.setPosition(c2.position() + lead, QTextCursor.KeepAnchor)
                    c2.removeSelectedText()
        else:
            c.insertText("\n" + self.indent_text(cols))
            # the blanks that followed the cursor would double the indent
            lead = len(after) - len(after.lstrip(" \t"))
            if lead:
                c2 = QTextCursor(c)
                c2.setPosition(c.position() + lead, QTextCursor.KeepAnchor)
                c2.removeSelectedText()
        c.endEditBlock()
        self.setTextCursor(c)
        self.popup.hide()

    @staticmethod
    def _code_part(text):
        """The line without its comments, stripped."""
        text = re.sub(r"/\*.*?\*/", " ", text)
        text = re.sub(r"//.*$", "", text)
        return text.strip()

    @staticmethod
    def _paren_close(text, i):
        """Index of the ) that closes the ( at i, -1 if it does not close."""
        depth = 0
        for k in range(i, len(text)):
            if text[k] == "(":
                depth += 1
            elif text[k] == ")":
                depth -= 1
                if depth == 0:
                    return k
        return -1

    @staticmethod
    def _is_type_body(code):
        return bool(re.match(r"(typedef\s+)?(struct|union|enum)\b[\w\s]*$", code.strip()))

    def _brace_block(self, before, block):
        """The closing text ('}' or '};') when Enter after this line should open a { }
        block, else None."""
        code = self._code_part(before)
        if not code or code.startswith("#") or code.endswith((";", "{", "}", ",")):
            return None
        nxt = block.next()
        nt = nxt.text() if nxt.isValid() else ""
        if nt.strip().startswith("{"):
            return None                     # it has its block already
        if nt.strip() and self._indent_cols(nt) > self._indent_cols(block.text()):
            return None                     # the next line is its body (no braces)
        m = re.match(r"(\}\s*)?(else\s+if|if|for|while|switch)\s*\(", code)
        if m or re.fullmatch(r"(\}\s*)?(else|do)", code):
            return "}" if self._control_header(code) else None
        if self._is_type_body(code):
            return "};"
        # a function header (also ISR(...)) outside of all braces
        i = code.find("(")
        if i > 0 and code.endswith(")") and self._paren_close(code, i) == len(code) - 1 and \
                re.search(r"[A-Za-z_]\w*\s*$", code[:i]) and "=" not in code[:i] and \
                not re.match(r"(return|case|goto|sizeof)\b", code) and \
                self._open_brace_before(block.position()) is None:
            return "}"
        return None

    def _control_header(self, code):
        """if (...) / for (...) / while (...) / switch (...) / else / do, complete."""
        if re.fullmatch(r"(\}\s*)?(else|do)", code):
            return True
        m = re.match(r"(\}\s*)?(else\s+if|if|for|while|switch)\s*\(", code)
        if not m or (m.group(1) and m.group(2) == "while"):   # } while (...) of a do
            return False
        return self._paren_close(code, m.end() - 1) == len(code) - 1

    def _unclosed_brace(self):
        text = re.sub(r"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'", "",
                      self.toPlainText(), flags=re.S)
        return text.count("{") > text.count("}")

    # ── templates (snippets) ─────────────────────────────────────────────
    def insert_snippet(self, cursor, text):
        """Replace the cursor's selection by a snippet. Returns the template state to set
        as self._snip once the edit block has ended (None: no fields to fill)."""
        lead = re.match(r"[ \t]*", cursor.document().findBlock(
            cursor.selectionStart()).text()).group(0)
        unit = "\t" if self.use_tabs else " " * INDENT
        plain, fields = parse_snippet(text.replace("\n", "\n" + lead).replace("\t", unit))
        start = cursor.selectionStart()
        cursor.insertText(plain)
        for f in fields:
            f[1] += start
            f[2] += start
        if len(fields) == 1:                # only $0: no fields to fill
            cursor.setPosition(fields[0][1])
            return None
        return {"fields": fields, "cur": 0, "span": [start, start + len(plain)]}

    def end_snippet(self):
        if self._snip is not None:
            self._snip = None
            self._refresh_selections()

    def _snip_goto(self, k):
        sn = self._snip
        k = min(k, len(sn["fields"]) - 1)
        sn["cur"] = k
        idx, s, e = sn["fields"][k]
        c = self.textCursor()
        c.setPosition(e if idx == 0 else s)
        c.setPosition(e, QTextCursor.KeepAnchor)
        if idx == 0:
            self._snip = None
        self.setTextCursor(c)
        self._refresh_selections()
        if self._snip is not None:
            self.signature_help()

    def _snip_adjust(self, pos, removed, added):
        delta = added - removed
        end = pos + removed

        def adj(f):
            s, e = f[-2], f[-1]
            if s <= pos and end <= e:       # inside: the field grows / shrinks
                f[-1] = e + delta
            elif end <= s:                  # before: it moves
                f[-2], f[-1] = s + delta, e + delta
            elif pos < e:                   # across its border: the template ends
                return False
            return True
        sn = self._snip
        if not adj(sn["span"]) or not all(adj(f) for f in sn["fields"]):
            self._snip = None

    def _skip_closer(self, ch):
        """Typing ) ] ; , over the same character right after the current field."""
        c = self.textCursor()
        if c.hasSelection() or self.document().characterAt(c.position()) != ch:
            return False
        cur = self._snip["fields"][self._snip["cur"]]
        if c.position() != cur[2]:
            return False
        c.movePosition(QTextCursor.Right)
        if c.position() >= self._snip["fields"][-1][1]:
            self._snip = None               # past the last field: the template is done
        self.setTextCursor(c)
        return True

    def _after_key(self, text, deleted=False):
        if self.lang is None:
            return
        if self.popup.isVisible():
            prefix = self._word_before_cursor()
            if (text and not (text.isalnum() or text == "_")) and not deleted:
                self.popup.hide()
            elif not self.popup.refilter(prefix):
                self.popup.hide()
        if text and (text.isalnum() or text == "_"):
            if not self.popup.isVisible() and len(self._word_before_cursor()) >= 2:
                self.complete_timer.start()
        elif text == "." or (text == ">" and self._char_before(2) == "-"):
            self.complete_timer.start()
        elif text == "#" and not self.textCursor().block().text().strip("# \t"):
            pass
        elif text in ("<", '"') and re.match(r"\s*#\s*include\s*[<\"]$",
                                             self._line_before_cursor()):
            self.complete_timer.start()
        if text in ("(", ","):
            self.signature_help()
        elif text == ")" and self._sig_shown:
            QToolTip.hideText()
            self._sig_shown = False

    def _char_before(self, n=1):
        c = self.textCursor()
        p = c.position() - n
        return self.document().characterAt(p) if p >= 0 else ""

    def _line_before_cursor(self):
        c = self.textCursor()
        return c.block().text()[:c.positionInBlock()]

    def _word_before_cursor(self):
        m = re.search(r"[A-Za-z_0-9]*$", self._line_before_cursor())
        return m.group(0) if m else ""

    # ── language features ────────────────────────────────────────────────
    def complete(self, auto=False):
        if self.lang is None:
            return
        line, col = self.cursor_pos()
        word = self._word_before_cursor()
        self._completion_start = self.textCursor().position() - len(word)

        def show(items):
            if self.textCursor().position() < self._completion_start or \
                    self.textCursor().blockNumber() != line:
                return
            if not items:
                if not auto:
                    self.status.emit("No completions")
                return
            self.popup.show_items(items, self._word_before_cursor())
        self.lang.completion(self.path, line, col, show)

    def accept_completion(self):
        it = self.popup.current()
        self.popup.hide()
        if it is None:
            return
        self._snip = None
        c = self.textCursor()
        text = it.edit[4] if it.edit is not None else it.insert
        snippet = it.snippet
        kw = re.match(r"(for|if|while|switch)\b", it.label)
        if kw and it.kind in ("keyword", "text") and \
                (it.label == kw.group(1) or "(" in it.label) and \
                not self._line_before_cursor().lstrip().startswith("#"):
            text, snippet = KEYWORD_SNIPPETS[kw.group(1)], True
        last = self.document().characterCount() - 1
        c.beginEditBlock()
        if it.edit is not None:
            l0, c0, l1, c1, _ = it.edit
            a = self.doc_pos(l0, c0)
            b = max(self.doc_pos(l1, c1), c.position())
            c.setPosition(a)
            c.setPosition(b, QTextCursor.KeepAnchor)
        else:
            start = self._completion_start if self._completion_start is not None else \
                c.position() - len(self._word_before_cursor())
            c.setPosition(max(0, min(start, c.position(), last)))
            # replace the whole word under the cursor (also the part after it)
            end = self.textCursor().position()
            rest = re.match(r"[A-Za-z_0-9]*", self.textCursor().block().text()[
                self.textCursor().positionInBlock():])
            end += len(rest.group(0)) if rest else 0
            c.setPosition(min(end, last), QTextCursor.KeepAnchor)
        snip = self.insert_snippet(c, text) if snippet else c.insertText(text)
        c.endEditBlock()                    # the document reports the change here
        self._snip = snip
        if it.extra:
            self.apply_edits(it.extra)      # the template fields follow these edits
        self.setTextCursor(c)
        if snippet:
            if snip:
                self._snip_goto(0)
            return
        if text.endswith("("):
            self.signature_help()
        elif text.endswith("()") and it.kind in ("function", "method"):
            # place the cursor between the parentheses when the function takes arguments
            if it.detail and "(void)" not in it.detail and "()" not in it.detail:
                c.movePosition(QTextCursor.Left)
                self.setTextCursor(c)
                self.signature_help()

    def signature_help(self):
        if self.lang is None:
            return
        line, col = self.cursor_pos()

        def show(sig):
            if not sig:
                if self._sig_shown:
                    QToolTip.hideText()
                    self._sig_shown = False
                return
            label, active = sig
            rect = self.cursorRect()
            pos = self.viewport().mapToGlobal(QPoint(rect.left(), rect.top() - 4 -
                                                     self.fontMetrics().height() * 2))
            QToolTip.showText(pos, label, self)
            self._sig_shown = True
        self.lang.signature(self.path, line, col, show)

    def mouseMoveEvent(self, e):
        super().mouseMoveEvent(e)
        self._hover_pos = e.pos()
        self.hover_timer.start()

    def _hover(self):
        if self._hover_pos is None or not self.underMouse():
            return
        c = self.cursorForPosition(self._hover_pos)
        line, col = c.blockNumber(), c.positionInBlock()
        # diagnostics at this place first
        msgs = [d for d in self.diagnostics
                if (d.line, d.col) <= (line, col) <= (d.end_line, max(d.end_col, d.col + 1))]
        gpos = self.viewport().mapToGlobal(self._hover_pos)
        if msgs:
            QToolTip.showText(gpos, "<br>".join(
                f"<span style='color:{COLOR_SEVERITY.get(d.severity)}'>"
                f"{html.escape(d.message)}</span>" for d in msgs), self)
            return
        if self.lang is None:
            return
        text = c.block().text()
        if col >= len(text) or not (text[col].isalnum() or text[col] == "_"):
            return

        def show(info):
            if info and self._hover_pos is not None:
                QToolTip.showText(gpos, info, self)
        self.lang.hover(self.path, line, col, show)

    def go_to_definition(self, cursor=None):
        if self.lang is None:
            return
        line, col = self.cursor_pos(cursor)

        def done(locs):
            if not locs:
                self.status.emit("No definition found")
                return
            path, l, c = locs[0]
            self.go_to.emit(path, l + 1, c)
        self.lang.definition(self.path, line, col, done)

    def find_references(self):
        if self.lang is None:
            return
        line, col = self.cursor_pos()
        c = self.textCursor()
        c.select(QTextCursor.WordUnderCursor)
        word = c.selectedText()

        def done(refs):
            self.references_found.emit(f"References to {word}", refs)
        self.lang.references(self.path, line, col, done)

    def rename_symbol(self, new_name):
        if self.lang is None:
            return
        line, col = self.cursor_pos()

        def done(edits, error=""):
            if error:
                self.status.emit(error)
                return
            self.edits_requested.emit(edits)
        self.lang.rename(self.path, line, col, new_name, done)

    def format_document(self):
        if self.lang is None:
            return
        self.lang.format(self.path, lambda edits: self.apply_edits(edits) if edits else
                         self.status.emit("Nothing to format"))

    def code_actions(self, global_pos):
        if self.lang is None:
            return
        c = self.textCursor()
        doc = self.document()
        a, b = c.selectionStart(), c.selectionEnd()
        ba, bb = doc.findBlock(a), doc.findBlock(b)
        rng = (ba.blockNumber(), a - ba.position(), bb.blockNumber(), b - bb.position())
        diags = [d for d in self.diagnostics if d.line <= rng[2] and d.end_line >= rng[0]]

        def show(actions):
            if not actions:
                self.status.emit("No quick fixes here")
                return
            m = QMenu(self)
            for title, act in actions:
                m.addAction(title, lambda act=act: self.lang.run_action(act))
            m.exec_(global_pos)
        self.lang.code_actions(self.path, rng, diags, show)

    # ── context menu ─────────────────────────────────────────────────────
    def contextMenuEvent(self, event):
        c = self.cursorForPosition(event.pos())
        if not self.textCursor().hasSelection():
            self.setTextCursor(c)
        line = c.blockNumber() + 1
        m = QMenu(self)
        has_lang = self.lang is not None
        for text, slot, key, ok in (
                ("Go to definition", self.go_to_definition, "F12", has_lang),
                ("Find references", self.find_references, "Shift+F12", has_lang),
                ("Rename symbol", lambda: self.window().rename_symbol(), "F2", has_lang),
                ("Quick fix", lambda: self.code_actions(event.globalPos()), "Ctrl+.",
                 has_lang),
                ("Format document", self.format_document, "Alt+Shift+F", has_lang)):
            a = m.addAction(text, slot)
            a.setShortcut(QKeySequence(key))
            a.setEnabled(ok)
        m.addSeparator()
        m.addAction(icon("breakpoint"), "Toggle breakpoint",
                    lambda: self.breakpoint_clicked.emit(self.path, line))
        m.addAction(icon("run_cursor"), "Run to this line",
                    lambda: self.run_to_line.emit(self.path, line))
        m.addSeparator()
        a = m.addAction("Toggle comment", self.toggle_comment)
        a.setShortcut(QKeySequence("Ctrl+/"))
        m.addSeparator()
        for text, slot, key in (("Undo", self.undo, QKeySequence.Undo),
                                ("Redo", self.redo, QKeySequence.Redo),
                                ("Cut", self.cut, QKeySequence.Cut),
                                ("Copy", self.copy, QKeySequence.Copy),
                                ("Paste", self.paste, QKeySequence.Paste)):
            a = m.addAction(text, slot)
            a.setShortcut(QKeySequence(key))
        m.exec_(event.globalPos())

    def mousePressEvent(self, e):
        self.popup.hide()
        if e.button() == Qt.LeftButton and e.modifiers() & Qt.ControlModifier:
            c = self.cursorForPosition(e.pos())
            self.setTextCursor(c)
            self.go_to_definition(c)
            return
        super().mousePressEvent(e)

    def focusOutEvent(self, e):
        self.popup.hide()
        super().focusOutEvent(e)

    # ── find ─────────────────────────────────────────────────────────────
    def find_all(self, pattern, case, word, regex):
        """Mark every match; returns the number of matches."""
        self.find_hits = []
        if pattern:
            rx = make_regex(pattern, case, word, regex)
            if rx is not None:
                for m in rx.finditer(self.toPlainText()):
                    if m.end() > m.start():
                        self.find_hits.append((m.start(), m.end()))
        self._refresh_selections()
        return len(self.find_hits)

    def find_next(self, pattern, case, word, regex, back=False):
        rx = make_regex(pattern, case, word, regex)
        if rx is None or not pattern:
            return False
        text = self.toPlainText()
        c = self.textCursor()
        spans = [(m.start(), m.end()) for m in rx.finditer(text) if m.end() > m.start()]
        if not spans:
            return False
        if back:
            pos = c.selectionStart()
            cand = [s for s in spans if s[0] < pos] or spans
            a, b = cand[-1]
        else:
            pos = c.selectionEnd()
            cand = [s for s in spans if s[0] >= pos and (s[0], s[1]) != (c.selectionStart(),
                                                                       c.selectionEnd())]
            cand = cand or spans
            a, b = cand[0]
        c.setPosition(a)
        c.setPosition(b, QTextCursor.KeepAnchor)
        self.setTextCursor(c)
        self.centerCursor()
        return True

    def replace_current(self, pattern, repl, case, word, regex):
        rx = make_regex(pattern, case, word, regex)
        c = self.textCursor()
        if rx is None or not c.hasSelection():
            return False
        sel = c.selectedText()
        m = rx.fullmatch(sel)
        if not m:
            return False
        c.insertText(m.expand(repl) if regex else repl)
        return True

    def replace_all(self, pattern, repl, case, word, regex):
        rx = make_regex(pattern, case, word, regex)
        if rx is None or not pattern:
            return 0
        text = self.toPlainText()
        spans = [(m.start(), m.end(), m.expand(repl) if regex else repl)
                 for m in rx.finditer(text) if m.end() > m.start()]
        c = QTextCursor(self.document())
        c.beginEditBlock()
        for a, b, t in reversed(spans):
            c.setPosition(a)
            c.setPosition(b, QTextCursor.KeepAnchor)
            c.insertText(t)
        c.endEditBlock()
        return len(spans)


def make_regex(pattern, case, word, regex):
    try:
        p = pattern if regex else re.escape(pattern)
        if word:
            p = r"\b" + p + r"\b"
        return re.compile(p, 0 if case else re.IGNORECASE)
    except re.error:
        return None


# ── find bar ─────────────────────────────────────────────────────────────────
class FindBar(QFrame):
    """Find / replace for the current editor. Find in files sends find_in_files."""

    find_in_files = pyqtSignal(str, bool, bool, bool)

    def __init__(self, editor_fn, parent=None):
        super().__init__(parent)
        self.editor_fn = editor_fn
        self.setObjectName("findBar")
        self.setStyleSheet("QFrame#findBar { background: #252930; border-top: 1px solid #3b424d; }")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(6)
        self.find = QLineEdit()
        self.find.setPlaceholderText("Find")
        self.find.setMinimumWidth(220)
        self.repl = QLineEdit()
        self.repl.setPlaceholderText("Replace with")
        self.repl.setMinimumWidth(180)
        self.case = QCheckBox("Match case")
        self.word = QCheckBox("Whole word")
        self.regex = QCheckBox("Regular expression")
        self.count = QLabel()
        self.count.setMinimumWidth(80)
        lay.addWidget(self.find)
        lay.addWidget(fixed_button("Previous", lambda: self.next(True)))
        lay.addWidget(fixed_button("Next", lambda: self.next(False)))
        lay.addWidget(self.repl)
        lay.addWidget(fixed_button("Replace", self.replace))
        lay.addWidget(fixed_button("Replace all", self.replace_all))
        lay.addWidget(self.case)
        lay.addWidget(self.word)
        lay.addWidget(self.regex)
        lay.addWidget(fixed_button("In files", self._in_files))
        lay.addWidget(self.count)
        lay.addStretch(1)
        close = QToolButton()
        close.setText("x")
        close.setAutoRaise(True)
        close.setToolTip("Close (Esc)")
        close.clicked.connect(self.close_bar)
        lay.addWidget(close)
        self.find.textChanged.connect(self.update_hits)
        for cb in (self.case, self.word, self.regex):
            cb.toggled.connect(self.update_hits)
        self.find.returnPressed.connect(lambda: self.next(False))
        self.repl.returnPressed.connect(self.replace)

    def opts(self):
        return self.case.isChecked(), self.word.isChecked(), self.regex.isChecked()

    def open_bar(self, replace=False):
        ed = self.editor_fn()
        if ed is not None:
            sel = ed.textCursor().selectedText()
            if sel and "\u2029" not in sel:
                self.find.setText(sel)
        self.show()
        (self.repl if replace and self.find.text() else self.find).setFocus()
        self.find.selectAll()
        self.update_hits()

    def close_bar(self):
        ed = self.editor_fn()
        if ed is not None:
            ed.find_all("", False, False, False)
            ed.setFocus()
        self.hide()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.close_bar()
            return
        super().keyPressEvent(e)

    def update_hits(self):
        ed = self.editor_fn()
        if ed is None or not self.isVisible():
            return
        n = ed.find_all(self.find.text(), *self.opts())
        bad = self.find.text() and make_regex(self.find.text(), *self.opts()) is None
        self.count.setText("bad pattern" if bad else
                           (f"{n} match" + ("" if n == 1 else "es")) if self.find.text() else "")

    def next(self, back=False):
        ed = self.editor_fn()
        if ed is not None:
            if not ed.find_next(self.find.text(), *self.opts(), back=back):
                self.count.setText("not found")

    def replace(self):
        ed = self.editor_fn()
        if ed is None:
            return
        ed.replace_current(self.find.text(), self.repl.text(), *self.opts())
        ed.find_next(self.find.text(), *self.opts())
        self.update_hits()

    def replace_all(self):
        ed = self.editor_fn()
        if ed is None:
            return
        n = ed.replace_all(self.find.text(), self.repl.text(), *self.opts())
        self.update_hits()
        self.count.setText(f"{n} replaced")

    def _in_files(self):
        if self.find.text():
            self.find_in_files.emit(self.find.text(), *self.opts())
