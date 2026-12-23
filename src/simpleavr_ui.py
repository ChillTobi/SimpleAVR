"""
simpleavr_ui.py - SimpleAVR's look (SimpleCAD / SimpleLog style): dark theme, toolbar icons,
fonts, buttons, dock title bars and small widget helpers.
"""

import sys, os, re, ctypes
import platform as sys_platform

from PyQt5.QtWidgets import (QWidget, QScrollArea, QDockWidget, QLabel, QHBoxLayout, QPushButton,
                             QToolButton, QSizePolicy, QStyle, QTreeWidget, QAbstractItemView)
from PyQt5.QtCore import QTimer, QPoint, Qt, QPointF, QRectF, QRect, QObject, QEvent, QDir, QSize
from PyQt5.QtGui import (QFontMetrics, QPainter, QPen, QColor, QFont, QFontDatabase, QPolygonF, QIcon,
                         QPixmap, QPalette)

try:
    import qt_modern_style
except ImportError:
    qt_modern_style = None

if getattr(sys, "frozen", False):
    APP_DIR = os.path.dirname(sys.executable)
    RES_DIR = getattr(sys, "_MEIPASS", APP_DIR)
else:
    # the program is in src/; its data (icons, packs, settings) one folder up
    APP_DIR = RES_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ICON_DIR = os.path.join(RES_DIR, "icons")

COLOR_ERROR = "#ff6b6b"
COLOR_WARNING = "#ffb020"
COLOR_NOTE = "#8fa3b8"
COLOR_STEP = "#1ec8ff"
COLOR_OK = "#3ddc5a"
COLOR_DIM = "#858b95"
COLOR_CHANGED = "#1ec8ff"


# ── theme (as SimpleCAD / SimpleLog) ─────────────────────────────────────────
def scrollbar_width(app):
    """Wide enough to catch with the mouse on any screen: as high as a line of text
    (which grows with the screen's resolution), at least 16 pixels."""
    return max(16, QFontMetrics(app.font()).height())


def apply_dark_theme(app):
    bar = scrollbar_width(app)
    stylesheet = ""
    if qt_modern_style is not None:
        stylesheet = qt_modern_style.get_stylesheet()
        stylesheet = re.sub(r"(?<![\w-])((?:selection-)?color\s*:\s*)#ffffff\b",
                            r"\g<1>#f2f4f7", stylesheet, flags=re.IGNORECASE)
        dark_colors = {
            "#ffffff": "#202329", "#f3f6fa": "#292e36", "#eaf0f7": "#363d47",
            "#f6f8fb": "#252930", "#dcebff": "#315f94", "#c9d3df": "#3b424d",
            "#aebbcd": "#596473", "#d7dee8": "#343a43", "#d3d9e2": "#3b424d",
            "#2b3442": "#e2e5e9", "#3a4758": "#aab2bd", "#16202f": "#f2f4f7",
            "#1f2a3a": "#e2e5e9", "#98a6b8": "#858b95", "#90ddd8": "#315f94",
        }
        stylesheet = re.sub(r"#[0-9a-fA-F]{6}\b",
                            lambda m: dark_colors.get(m.group().lower(), m.group()), stylesheet)
        for prefix, category in ((":/BASE/base/", "base"), (":/ASSETS/assets/", "assets")):
            icon_dir = os.path.join(qt_modern_style.get_package_dir(), "icons", category)
            stylesheet = stylesheet.replace(prefix, QDir.fromNativeSeparators(icon_dir) + "/")
    palette = QPalette()
    for role, color in ((QPalette.Window, "#202329"), (QPalette.WindowText, "#e2e5e9"),
                        (QPalette.Base, "#171a1f"), (QPalette.AlternateBase, "#252a31"),
                        (QPalette.ToolTipBase, "#303640"), (QPalette.ToolTipText, "#f2f4f7"),
                        (QPalette.Text, "#e2e5e9"), (QPalette.Button, "#2b3038"),
                        (QPalette.ButtonText, "#e2e5e9"), (QPalette.BrightText, "#ffffff"),
                        (QPalette.Link, "#80b7ff"), (QPalette.Highlight, "#315f94"),
                        (QPalette.HighlightedText, "#ffffff")):
        palette.setColor(role, QColor(color))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        palette.setColor(QPalette.Disabled, role, QColor("#858b95"))
    app.setPalette(palette)
    app.setStyleSheet(stylesheet + """
        QWidget { color: #e2e5e9; }
        QMainWindow, QDialog, QMenuBar, QMenu, QToolBar, QDockWidget,
        QStatusBar, QFrame, QScrollArea, QGroupBox { background-color: #202329; }
        QMenuBar::item { padding: 4px 8px; background: transparent; }
        QMenuBar::item:selected, QMenu::item:selected { background-color: #35485f; }
        QMenu { border: 1px solid #3b424d; }
        QMenu::item { padding: 5px 24px 5px 8px; }
        QMenu::separator { height: 1px; background: #3b424d; margin: 4px 6px; }
        QToolBar { spacing: 4px; border: 0; }
        QToolBar::separator { background: #3b424d; width: 1px; margin: 4px; }
        QGroupBox { border: 1px solid #3b424d; border-radius: 4px; margin-top: 14px;
                    padding: 6px 4px 4px 4px; }
        QGroupBox::title { subcontrol-origin: margin; left: 8px; padding: 0 4px;
                           color: #aab2bd; }
        QLineEdit, QPlainTextEdit, QTextEdit, QAbstractSpinBox, QComboBox {
            background-color: #171a1f; border: 1px solid #3b424d;
            border-radius: 3px; selection-background-color: #315f94; selection-color: #ffffff;
        }
        QLineEdit:focus, QAbstractSpinBox:focus, QComboBox:focus { border-color: #548ac2; }
        QLineEdit:disabled, QAbstractSpinBox:disabled, QComboBox:disabled {
            color: #858b95; background-color: #1c1f24; border-color: #30353d;
        }
        QAbstractSpinBox { padding: 2px 2px 2px 5px; min-height: 22px; }
        QLineEdit { padding: 2px 5px; min-height: 22px; }
        QAbstractSpinBox QLineEdit, QComboBox QLineEdit {
            padding: 0; min-height: 0; border: 0; background: transparent;
        }
        QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {
            subcontrol-origin: border; width: 16px;
            background-color: #2b3038; border-left: 1px solid #3b424d;
        }
        QAbstractSpinBox::up-button { subcontrol-position: top right; }
        QAbstractSpinBox::down-button { subcontrol-position: bottom right; }
        QAbstractSpinBox::up-arrow { image: url(@ICONS@/arrow_up.png); width: 9px; height: 6px; }
        QAbstractSpinBox::down-arrow { image: url(@ICONS@/arrow_down.png); width: 9px; height: 6px; }
        QComboBox { padding: 2px 6px; min-height: 22px; }
        QComboBox::drop-down { border: 0; padding-right: 4px; }
        QComboBox QAbstractItemView {
            background-color: #202329; border: 1px solid #3b424d;
            selection-background-color: #315f94;
        }
        QPushButton, QToolButton {
            background-color: #2b3038; border: 1px solid #424a56;
            border-radius: 3px; padding: 4px 7px;
        }
        QPushButton:hover, QToolButton:hover { background-color: #363d47; }
        QPushButton:pressed, QToolButton:pressed { background-color: #252a31; }
        QPushButton:checked, QToolButton:checked {
            background-color: #315f94; border-color: #548ac2;
        }
        QPushButton:disabled, QToolButton:disabled {
            color: #858b95; background-color: #252930; border-color: #343a43;
        }
        QCheckBox::indicator, QCheckBox::indicator:unchecked, QCheckBox::indicator:hover {
            width: 15px; height: 15px; border: 2px solid rgb(28, 198, 251);
            border-radius: 3px; background-color: #171a1f; image: none;
        }
        QCheckBox::indicator:checked { background-color: rgb(28, 198, 251); image: none; }
        QCheckBox::indicator:unchecked:hover { background-color: #263744; }
        QCheckBox::indicator:disabled, QCheckBox::indicator:unchecked:disabled {
            border-color: #3b5866; background-color: #1c1f24; image: none;
        }
        QCheckBox::indicator:checked:disabled { background-color: #3b5866; image: none; }
        QScrollBar:vertical { background: #202329; width: @BAR@px; margin: 0; }
        QScrollBar:horizontal { background: #202329; height: @BAR@px; margin: 0; }
        QScrollBar::handle { background: #56606d; border-radius: @ROUND@px; margin: 2px; }
        QScrollBar::handle:vertical { min-height: @GRIP@px; }
        QScrollBar::handle:horizontal { min-width: @GRIP@px; }
        QScrollBar::handle:hover { background: #6d7989; }
        QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
        QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
        QToolTip {
            color: #f2f4f7; background-color: #303640; border: 1px solid #596473; padding: 2px;
        }
        QTabWidget::pane { border: 1px solid #3b424d; top: -1px; }
        QTabBar::tab { background: #252930; border: 1px solid #3b424d; padding: 4px 10px;
                       margin-right: 1px; }
        QTabBar::tab:selected { background: #315f94; border-color: #548ac2; }
        QTabBar::tab:hover:!selected { background: #363d47; }
        QTreeWidget { background-color: #171a1f; border: 1px solid #3b424d;
                      alternate-background-color: #1c2026; }
        QHeaderView::section { background-color: #292e36; border: 0;
                               border-right: 1px solid #3b424d; padding: 3px 6px; }
    """.replace("@ICONS@", QDir.fromNativeSeparators(ICON_DIR))
                      .replace("@BAR@", str(bar)).replace("@GRIP@", str(bar * 2))
                      .replace("@ROUND@", str((bar - 4) // 2)))


def _set_dark_title_bar(window):
    if sys_platform.system() != "Windows":
        return
    try:
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        set_attribute = dwmapi.DwmSetWindowAttribute
        set_attribute.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
        set_attribute.restype = ctypes.c_long
        enabled = ctypes.c_int(1)
        hwnd = ctypes.c_void_p(int(window.winId()))
        for attribute in (20, 19):
            if set_attribute(hwnd, attribute, ctypes.byref(enabled), ctypes.sizeof(enabled)) == 0:
                break
    except (OSError, AttributeError):
        pass


class _DarkTitleBarFilter(QObject):
    """Every window and dialog gets the dark Windows title bar (before it appears)."""

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Show and isinstance(obj, QWidget) and obj.isWindow() \
                and obj.windowType() in (Qt.Window, Qt.Dialog):
            _set_dark_title_bar(obj)
        return False


# ── icons ────────────────────────────────────────────────────────────────────
ICON_BG, ICON_LINE, ICON_FILL, ICON_ACCENT = "#1e2430", "#dbe6f0", "#2a3a50", "#1ec8ff"
ICON_GREEN, ICON_RED, ICON_YELLOW = "#3ddc5a", "#ff4d4d", "#ffd23f"


def _chip(p, x, y, w, h, pins=4):
    """A DIP chip outline with pins left and right."""
    p.setPen(QPen(QColor(ICON_LINE), 3)); p.setBrush(QColor(ICON_FILL))
    p.drawRoundedRect(QRectF(x, y, w, h), 3, 3)
    step = h / (pins + 1)
    for i in range(1, pins + 1):
        yy = y + i * step
        p.drawLine(QPointF(x - 6, yy), QPointF(x, yy))
        p.drawLine(QPointF(x + w, yy), QPointF(x + w + 6, yy))


def draw_icon(name, s=64):
    """Toolbar icons in SimpleCAD's style (dark square, light outline, cyan accent)."""
    pm = QPixmap(s, s)
    pm.fill(QColor(ICON_BG))
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(s / 64.0, s / 64.0)
    line = QPen(QColor(ICON_LINE), 4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    accent = QPen(QColor(ICON_ACCENT), 5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)

    def arrow_head(x, y, dx, dy, size=8):
        """Filled arrow head at (x, y) pointing in (dx, dy)."""
        nx, ny = -dy, dx
        p.setPen(Qt.NoPen); p.setBrush(QColor(ICON_ACCENT))
        p.drawPolygon(QPolygonF([QPointF(x + dx * size, y + dy * size),
                                 QPointF(x + nx * size * 0.8, y + ny * size * 0.8),
                                 QPointF(x - nx * size * 0.8, y - ny * size * 0.8)]))

    if name in ("build", "rebuild"):                    # hammer
        p.setPen(QPen(QColor(ICON_LINE), 7, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(18, 50), QPointF(38, 28))
        p.setPen(line); p.setBrush(QColor(ICON_ACCENT))
        p.save(); p.translate(40, 24); p.rotate(42)     # head across the handle
        p.drawRoundedRect(QRectF(-17, -7, 34, 14), 2, 2)
        p.restore()
        if name == "rebuild":
            p.setPen(QPen(QColor(ICON_GREEN), 4, Qt.SolidLine, Qt.RoundCap))
            p.setBrush(Qt.NoBrush)
            p.drawArc(QRectF(36, 36, 20, 20), 90 * 16, 270 * 16)
            p.setPen(Qt.NoPen); p.setBrush(QColor(ICON_GREEN))
            p.drawPolygon(QPolygonF([QPointF(46, 30), QPointF(53, 36), QPointF(46, 42)]))
    elif name == "clean":                               # trash can
        p.setPen(line); p.setBrush(QColor(ICON_FILL))
        p.drawRoundedRect(QRectF(18, 20, 28, 34), 3, 3)
        p.drawLine(QPointF(12, 20), QPointF(52, 20))
        p.drawLine(QPointF(26, 12), QPointF(38, 12))
        p.setPen(accent)
        for x in (26, 32, 38):
            p.drawLine(QPointF(x, 28), QPointF(x, 46))
    elif name in ("program", "erase", "fuses", "info"):
        _chip(p, 18, 8, 28, 40, 4)
        if name == "program":
            p.setPen(accent)
            p.drawLine(QPointF(32, 16), QPointF(32, 46))
            arrow_head(32, 48, 0, 1, 8)
        elif name == "erase":
            p.setPen(QPen(QColor(ICON_RED), 5, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(24, 18), QPointF(40, 38))
            p.drawLine(QPointF(40, 18), QPointF(24, 38))
        elif name == "fuses":
            p.setPen(QPen(QColor(ICON_ACCENT), 3))
            for i, on in enumerate((1, 0, 1)):
                yy = 18 + i * 10
                p.setBrush(QColor(ICON_ACCENT) if on else Qt.NoBrush)
                p.drawRoundedRect(QRectF(24 if on else 30, yy - 3, 10, 6), 2, 2)
        else:
            p.setPen(Qt.NoPen); p.setBrush(QColor(ICON_ACCENT))
            p.drawEllipse(QPointF(32, 17), 3.5, 3.5)
            p.drawRoundedRect(QRectF(29, 24, 6, 18), 2, 2)
        if name != "info":
            p.setPen(line)
            p.drawLine(QPointF(10, 58), QPointF(54, 58))
    elif name == "debug":                               # bug
        p.setPen(line)
        for yy in (28, 38, 48):
            p.drawLine(QPointF(10, yy - 4), QPointF(20, yy))
            p.drawLine(QPointF(54, yy - 4), QPointF(44, yy))
        p.drawLine(QPointF(26, 14), QPointF(22, 7)); p.drawLine(QPointF(38, 14), QPointF(42, 7))
        p.setBrush(QColor(ICON_GREEN))
        p.drawEllipse(QRectF(19, 20, 26, 36))
        p.setBrush(QColor(ICON_FILL))
        p.drawEllipse(QRectF(24, 11, 16, 12))
        p.drawLine(QPointF(32, 24), QPointF(32, 54))
    elif name == "continue":
        p.setPen(line); p.setBrush(QColor(ICON_GREEN))
        p.drawPolygon(QPolygonF([QPointF(20, 12), QPointF(52, 32), QPointF(20, 52)]))
    elif name == "pause":
        p.setPen(line); p.setBrush(QColor(ICON_ACCENT))
        p.drawRoundedRect(QRectF(16, 13, 11, 38), 2, 2)
        p.drawRoundedRect(QRectF(37, 13, 11, 38), 2, 2)
    elif name == "stop":
        p.setPen(line); p.setBrush(QColor(ICON_RED))
        p.drawRoundedRect(QRectF(15, 15, 34, 34), 4, 4)
    elif name == "restart":
        p.setPen(QPen(QColor(ICON_ACCENT), 5, Qt.SolidLine, Qt.RoundCap)); p.setBrush(Qt.NoBrush)
        p.drawArc(QRectF(14, 14, 36, 36), 60 * 16, 280 * 16)
        p.setPen(Qt.NoPen); p.setBrush(QColor(ICON_ACCENT))
        p.drawPolygon(QPolygonF([QPointF(30, 8), QPointF(44, 13), QPointF(32, 22)]))
        p.setPen(line); p.setBrush(QColor(ICON_GREEN))
        p.drawPolygon(QPolygonF([QPointF(28, 24), QPointF(41, 32), QPointF(28, 40)]))
    elif name in ("step_over", "step_into", "step_out", "step_instr", "run_cursor"):
        # source lines as bars, the step as a cyan arrow
        p.setPen(QPen(QColor(ICON_LINE), 4, Qt.SolidLine, Qt.RoundCap))
        for yy in (40, 48, 56):
            p.drawLine(QPointF(30, yy), QPointF(54, yy))
        p.setPen(accent); p.setBrush(Qt.NoBrush)
        if name == "step_over":
            p.drawArc(QRectF(12, 10, 36, 30), 180 * 16, -180 * 16)
            arrow_head(48, 30, 0, 1, 8)
        elif name == "step_into":
            p.drawLine(QPointF(18, 8), QPointF(18, 40))
            arrow_head(18, 42, 0, 1, 8)
            p.drawEllipse(QPointF(18, 52), 3, 3)
        elif name == "step_out":
            p.drawLine(QPointF(18, 50), QPointF(18, 16))
            arrow_head(18, 12, 0, -1, 8)
        elif name == "step_instr":
            p.setPen(QPen(QColor(ICON_ACCENT), 3))
            p.setFont(QFont("Consolas", 13, QFont.Bold))
            p.drawText(QRectF(4, 4, 56, 28), Qt.AlignCenter, "ASM")
            p.setPen(accent)
            p.drawLine(QPointF(14, 36), QPointF(14, 48))
            arrow_head(14, 50, 0, 1, 7)
        else:
            p.drawLine(QPointF(10, 20), QPointF(40, 20))
            arrow_head(42, 20, 1, 0, 8)
            p.setPen(QPen(QColor(ICON_YELLOW), 4))
            p.drawLine(QPointF(54, 10), QPointF(54, 30))
    elif name == "breakpoint":
        p.setPen(line); p.setBrush(QColor("#e0393e"))
        p.drawEllipse(QPointF(32, 32), 18, 18)
    elif name == "clear_bps":
        p.setPen(line); p.setBrush(QColor("#e0393e"))
        p.drawEllipse(QPointF(28, 32), 16, 16)
        p.setPen(QPen(QColor(ICON_LINE), 5, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(40, 40), QPointF(56, 56)); p.drawLine(QPointF(56, 40), QPointF(40, 56))
    elif name in ("new", "add_file"):                  # page with a plus
        p.setPen(line); p.setBrush(QColor(ICON_FILL))
        p.drawPolygon(QPolygonF([QPointF(14, 8), QPointF(38, 8), QPointF(50, 20),
                                 QPointF(50, 56), QPointF(14, 56)]))
        p.drawLine(QPointF(38, 8), QPointF(38, 20)); p.drawLine(QPointF(38, 20), QPointF(50, 20))
        p.setPen(QPen(QColor(ICON_GREEN if name == "new" else ICON_ACCENT), 5,
                      Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(32, 28), QPointF(32, 48)); p.drawLine(QPointF(22, 38), QPointF(42, 38))
    elif name in ("save", "save_all"):                 # floppy disk
        off = 5 if name == "save_all" else 0
        if off:
            p.setPen(QPen(QColor(ICON_LINE), 3)); p.setBrush(QColor(ICON_FILL))
            p.drawRoundedRect(QRectF(16, 6, 40, 40), 3, 3)
        p.setPen(line); p.setBrush(QColor(ICON_FILL))
        p.drawRoundedRect(QRectF(10 - off + 2, 14 - off + 4, 40, 40), 3, 3)
        p.setBrush(QColor(ICON_ACCENT)); p.setPen(Qt.NoPen)
        p.drawRect(QRectF(20 - off + 2, 18 - off + 4, 20, 10))
        p.setBrush(QColor(ICON_LINE))
        p.drawRoundedRect(QRectF(18 - off + 2, 36 - off + 4, 24, 14), 2, 2)
    elif name == "properties":                         # sliders
        p.setPen(line)
        for i, x in enumerate((20, 34, 26)):
            yy = 16 + i * 16
            p.drawLine(QPointF(10, yy), QPointF(54, yy))
            p.setBrush(QColor(ICON_ACCENT))
            p.drawEllipse(QPointF(x, yy), 5, 5)
    elif name == "packs":                              # box
        p.setPen(line); p.setBrush(QColor(ICON_FILL))
        p.drawPolygon(QPolygonF([QPointF(32, 8), QPointF(54, 18), QPointF(54, 44),
                                 QPointF(32, 56), QPointF(10, 44), QPointF(10, 18)]))
        p.drawLine(QPointF(10, 18), QPointF(32, 28)); p.drawLine(QPointF(54, 18), QPointF(32, 28))
        p.drawLine(QPointF(32, 28), QPointF(32, 56))
        p.setPen(accent)
        p.drawLine(QPointF(21, 13), QPointF(43, 23))
    elif name == "find":                               # magnifier
        p.setPen(QPen(QColor(ICON_LINE), 5)); p.setBrush(QColor(ICON_FILL))
        p.drawEllipse(QPointF(27, 27), 15, 15)
        p.setPen(QPen(QColor(ICON_ACCENT), 7, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(38, 38), QPointF(54, 54))
    elif name == "terminal":
        p.setPen(line); p.setBrush(QColor(ICON_FILL))
        p.drawRoundedRect(QRectF(8, 12, 48, 40), 4, 4)
        p.setPen(accent)
        p.drawPolyline(QPolygonF([QPointF(16, 24), QPointF(24, 32), QPointF(16, 40)]))
        p.drawLine(QPointF(28, 42), QPointF(44, 42))
    elif name == "codegen":                            # chip -> code
        _chip(p, 10, 14, 22, 36, 3)
        p.setPen(QPen(QColor(ICON_ACCENT), 5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawPolyline(QPolygonF([QPointF(46, 20), QPointF(39, 32), QPointF(46, 44)]))
        p.drawPolyline(QPolygonF([QPointF(52, 20), QPointF(59, 32), QPointF(52, 44)]))
    elif name == "app":
        _chip(p, 14, 10, 36, 44, 5)
        p.setPen(Qt.NoPen); p.setBrush(QColor(ICON_ACCENT))
        p.drawPolygon(QPolygonF([QPointF(26, 20), QPointF(42, 32), QPointF(26, 44)]))
    p.end()
    return pm


_ICONS = {}


def icon(name):
    """PNG from icons/ when it exists (SimpleCAD's file icons), else a drawn one."""
    if name not in _ICONS:
        path = os.path.join(ICON_DIR, name + ".png")
        if os.path.exists(path):
            _ICONS[name] = QIcon(path)
        else:
            ic = QIcon()
            for sz in (16, 24, 32, 48, 64, 128):
                ic.addPixmap(draw_icon(name, sz))
            _ICONS[name] = ic
    return _ICONS[name]


def mono_font(size=10):
    f = QFontDatabase.systemFont(QFontDatabase.FixedFont)
    for fam in ("Consolas", "Cascadia Mono", "DejaVu Sans Mono"):
        if fam in QFontDatabase().families():
            f = QFont(fam)
            break
    f.setPointSize(size)
    f.setStyleHint(QFont.Monospace)
    return f


def _n(count, word):
    return f"{count} {word}" + ("" if count == 1 else "s")


class _WidthSync(QObject):
    """Sizes buttons once they are shown (stylesheet and font are applied by then):
    every button of the group gets the width of the widest one, at least the minimum."""

    def __init__(self, buttons, minimum=78):
        super().__init__(buttons[0])
        self.buttons = list(buttons)
        self.minimum = minimum
        for b in self.buttons:
            b._width_sync = self
            b.installEventFilter(self)

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Show and obj._width_sync is self:
            for b in self.buttons:
                b.ensurePolished()
            w = max([self.minimum] + [b.sizeHint().width() + 6 for b in self.buttons])
            for b in self.buttons:
                b.setFixedWidth(w)
                b.removeEventFilter(self)
        return False


def fixed_button(text, slot, parent=None, tip=None):
    b = QPushButton(text, parent)
    b.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
    _WidthSync([b])
    b.clicked.connect(slot)
    if tip:
        b.setToolTip(tip)
    return b


def button_row(*buttons):
    lay = QHBoxLayout()
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(6)
    lay.addStretch(1)
    if len(buttons) > 1:
        _WidthSync(buttons)          # replaces the single-button syncs: all the same width
    for b in buttons:
        lay.addWidget(b)
    return lay


# ── docks ────────────────────────────────────────────────────────────────────
def _close_icon():
    """A light cross for the dark panel title bars."""
    if "_panel_close" not in _ICONS:
        ic = QIcon()
        for sz in (12, 24):
            pm = QPixmap(sz, sz)
            pm.fill(Qt.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(QColor("#c9ced6"), sz / 8.0, Qt.SolidLine, Qt.RoundCap))
            m = sz * 0.22
            p.drawLine(QPointF(m, m), QPointF(sz - m, sz - m))
            p.drawLine(QPointF(sz - m, m), QPointF(m, sz - m))
            p.end()
            ic.addPixmap(pm)
        _ICONS["_panel_close"] = ic
    return _ICONS["_panel_close"]


def install_dock_title(dock, closable=True):
    """Title bar with a collapse arrow and a close button (as in SimpleCAD): a panel can be
    moved to another side by its title bar, resized, collapsed to its title bar and closed
    (View menu / Panels button bring it back)."""
    content = dock.widget()
    feats = QDockWidget.DockWidgetMovable | QDockWidget.DockWidgetFloatable
    if closable:
        feats |= QDockWidget.DockWidgetClosable
    dock.setFeatures(feats)
    bar = QWidget(dock)
    bar.setObjectName("dockTitleBar")
    bar.setStyleSheet(
        "QWidget#dockTitleBar { background: #292e36; border-bottom: 1px solid #3b424d; }"
        "QLabel { color: #e2e5e9; background: transparent; }"
        "QToolButton { padding: 0; margin: 0; border: 0; background: transparent; }"
        "QToolButton:hover { background: #363d47; }")
    lay = QHBoxLayout(bar)
    lay.setContentsMargins(6, 3, 4, 3)
    lay.setSpacing(4)
    title = QLabel(dock.windowTitle(), bar)
    title.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
    lay.addWidget(title)
    dock.windowTitleChanged.connect(title.setText)
    btn = QToolButton(bar)
    btn.setFixedSize(18, 18)
    btn.setAutoRaise(True)
    btn.setArrowType(Qt.DownArrow)
    btn.setToolTip("Collapse panel")
    lay.addWidget(btn)
    detach = QToolButton(bar)
    detach.setFixedSize(18, 18)
    detach.setAutoRaise(True)
    detach.setText("\u2750")
    detach.setStyleSheet("color: #e2e5e9;")
    detach.setToolTip("Detach panel / dock it again")
    def detach_or_dock():
        dock.setFloating(not dock.isFloating())
        main = dock.parentWidget()
        if dock.isFloating() and main is not None:     # a window of a handy size
            w, h = main.width() // 2, main.height() // 2
            dock.resize(w, h)
            dock.move(main.frameGeometry().center() - QPoint(w // 2, h // 2))
    detach.clicked.connect(detach_or_dock)
    lay.addWidget(detach)
    if closable:
        close = QToolButton(bar)
        close.setFixedSize(18, 18)
        close.setIconSize(QSize(12, 12))
        close.setAutoRaise(True)
        close.setIcon(_close_icon())
        close.setToolTip("Close panel")
        close.clicked.connect(dock.close)
        lay.addWidget(close)
    dock.setTitleBarWidget(bar)
    state = {"collapsed": False, "min": 0, "own": 0, "column": []}

    def fold(folded):
        # The content stays visible with no height: a hidden one would take its width
        # limits with it, and the whole side could not be made wider any more.
        if folded == state["collapsed"]:
            return
        state["collapsed"] = folded
        if folded:
            state["min"] = content.minimumHeight()
            content.setFixedHeight(0)
        else:
            content.setMinimumHeight(state["min"])
            content.setMaximumHeight(16777215)
        btn.setArrowType(Qt.RightArrow if folded else Qt.DownArrow)
        btn.setToolTip("Expand panel" if folded else "Collapse panel")

    def restore_heights():
        """The panels of this side as high as before the collapse."""
        main = dock.parentWidget()
        if dock.isFloating():
            dock.resize(dock.width(), state["own"])
            return
        saved = [(d, h) for d, h in state["column"]
                 if d.isVisible() and not d.isFloating() and not d.folded()]
        if main is None or not saved:
            return
        # resizeDocks only comes close: hold the panels at their height for a moment (all
        # but one of a column; a single one has the editor to give the room)
        held = saved[:-1] or saved
        for d, h in held:
            d.setFixedHeight(h)

        def release():
            for d, _ in held:
                d.setMinimumHeight(0)
                d.setMaximumHeight(16777215)
        QTimer.singleShot(80, release)

    def toggle():
        folded = not state["collapsed"]
        main = dock.parentWidget()
        tabbed = [] if main is None or dock.isFloating() else main.tabifiedDockWidgets(dock)
        if folded:
            state["own"] = dock.height()
            area = main.dockWidgetArea(dock) if main is not None else None
            state["column"] = [] if main is None else [
                (d, d.height()) for d in main.findChildren(QDockWidget)
                if main.dockWidgetArea(d) == area and d.isVisible() and not d.isFloating()
                and not d.visibleRegion().isEmpty()]       # not behind another tab
        for d in [dock] + tabbed:          # panels stacked as tabs share one height
            d.fold(folded)
        if folded and dock.isFloating():
            dock.resize(dock.width(), bar.sizeHint().height())
        elif not folded:
            QTimer.singleShot(0, restore_heights)
    dock.fold = fold
    dock.folded = lambda: state["collapsed"]
    btn.clicked.connect(toggle)
    return state


class DockTabs:
    """Panels that start as tabs of one another, used like a QTabWidget; each one can
    be closed, detached or moved to another side on its own."""

    def __init__(self, win, make_dock, area):
        self.win, self.make_dock, self.area = win, make_dock, area
        self.widgets, self.docks = [], []

    def addTab(self, widget, title, icon=None, scroll=False):
        content = widget
        if scroll:          # its minimum size must not fix that of the whole side
            content = QScrollArea()
            content.setWidgetResizable(True)
            content.setFrameShape(QScrollArea.NoFrame)
            content.setWidget(widget)
        d = self.make_dock(title, content, self.area)
        if icon is not None:
            mark = QLabel()
            mark.setPixmap(icon.pixmap(16, 16))
            d.titleBarWidget().layout().insertWidget(0, mark)
        if self.docks:
            self.win.tabifyDockWidget(self.docks[-1], d)
        self.widgets.append(widget)
        self.docks.append(d)
        return d

    def dock(self, widget):
        return self.docks[self.widgets.index(widget)]

    def indexOf(self, widget):
        return self.widgets.index(widget) if widget in self.widgets else -1

    def setTabText(self, index, text):
        self.docks[index].setWindowTitle(text)

    def setCurrentWidget(self, widget):
        """To the front; a closed panel stays closed."""
        self.dock(widget).raise_()

    def setCurrentIndex(self, index):
        self.docks[index].raise_()

    def show(self, widget):
        d = self.dock(widget)
        d.show()
        d.raise_()


class ExplorerTree(QTreeWidget):
    """A tree as in SimpleCAD's explorers: the dark theme's expand / collapse markers are
    invisible, so items with children get a bold cyan "+" (collapsed) or "-" (expanded);
    clicking it toggles the item as usual."""
    MARKER_COLOR = QColor(0, 220, 255)

    def drawBranches(self, painter, rect, index):
        super().drawBranches(painter, rect, index)
        if not self.model().hasChildren(index):
            return
        size = self.indentation()
        box = QRect(rect.right() - size + 1, rect.top(), size, rect.height())
        painter.save()
        font = QFont(self.font())
        font.setBold(True)
        font.setPointSizeF(max(font.pointSizeF(), 9.0) + 2.0)
        painter.setFont(font)
        painter.setPen(self.MARKER_COLOR)
        painter.drawText(box, Qt.AlignCenter, "\u2212" if self.isExpanded(index) else "+")
        painter.restore()


def value_tree(columns, widths=()):
    t = ExplorerTree()
    t.setColumnCount(len(columns))
    t.setHeaderLabels(columns)
    t.setRootIsDecorated(False)
    t.setUniformRowHeights(True)
    t.setAlternatingRowColors(True)
    t.setFont(mono_font(9))
    t.setSelectionMode(QAbstractItemView.SingleSelection)
    for i, w in enumerate(widths):
        if w:
            t.setColumnWidth(i, w)
    t.header().setStretchLastSection(True)
    return t
