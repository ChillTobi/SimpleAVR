"""Claude tab: sends the project to the Claude CLI and tests what comes back.

The CLI runs non-interactively in the project folder.  It may only read (and, when
allowed, edit) files there - no shell commands, no web.  The panel keeps a copy of the
project's files before every run, so the changes can be undone, and builds afterwards.
"""

import glob
import html
import json
import math
import os
import re
import shutil
import subprocess
import time
import uuid

from PyQt5.QtCore import QProcess, QProcessEnvironment, Qt, QTimer
from PyQt5.QtGui import (QBrush, QColor, QFont, QIcon, QPainter, QPen, QPixmap,
                         QTextBlockFormat, QTextCharFormat, QTextCursor, QTextDocument,
                         QTextDocumentFragment, QTextFrameFormat, QTextTable)
from PyQt5.QtWidgets import (QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QLabel, QMenu,
                             QMessageBox,
                             QPlainTextEdit, QPushButton, QSizePolicy, QTextEdit,
                             QVBoxLayout, QWidget)

from simpleavr_editor import color_c
from simpleavr_ui import button_row, fixed_button, mono_font

# (name in the menu, model ID for --model); "" leaves the CLI's own choice
MODELS = (("Default", ""), ("Fable 5.2", "claude-fable-5-2"),
          ("Opus 5.6", "claude-opus-5-6"), ("Sonnet 5.6", "claude-sonnet-5-6"),
          ("Haiku 5.5", "claude-haiku-5-5"))
LEGACY_MODELS = (("Fable 5.1", "claude-fable-5-1"), ("Fable 5", "claude-fable-5"),
                 ("Opus 5.5", "claude-opus-5-5"), ("Opus 5", "claude-opus-5"),
                 ("Opus 4.8", "claude-opus-4-8"), ("Opus 4.7", "claude-opus-4-7"),
                 ("Opus 4.6", "claude-opus-4-6"), ("Sonnet 5.5", "claude-sonnet-5-5"),
                 ("Sonnet 5", "claude-sonnet-5"), ("Sonnet 4.6", "claude-sonnet-4-6"),
                 ("Haiku 4.5", "claude-haiku-4-5"))
AUTH_ERRORS = ("/login", "authentication", "not logged in", "invalid api key",
               "oauth token")
EFFORTS = (("Default", ""), ("Low", "low"), ("Medium", "medium"), ("High", "high"),
           ("Extra high", "xhigh"), ("Maximum", "max"))
SKIP_DIRS = {".git", ".vs", "__pycache__", "debug", "release"}
MAX_FILE = 1024 * 1024
MAX_FILES = 3000
NEW_SOURCES = (".c", ".h", ".s", ".cpp", ".hpp", ".cc", ".inc")
HISTORY_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "simpleavr_claude_history.json")
MAX_CHATS = 30                          # per project
MAX_LINES = 1000                        # per chat


ORANGE = "#D97757"                      # Claude's orange
STARTERS = ("Explain what the open file does",
            "Find bugs in the open file",
            "Add comments to the functions of the open file")
NEXT_RX = re.compile(r"^\s*(?:[-*]\s*)?\**NEXT:\**\s*(.+?)\s*$", re.M)


def split_suggestions(text):
    """(answer without the NEXT: lines, the suggested prompts)."""
    found = [s.replace("**", "").replace("`", "") for s in NEXT_RX.findall(text)]
    return NEXT_RX.sub("", text).rstrip(), found


def find_cli(configured=""):
    """The claude executable: the configured one, PATH, the native installer's folder or
    the newest one that the VS Code extension ships; '' when there is none."""
    if configured and os.path.isfile(configured):
        return configured
    hit = shutil.which("claude")
    if hit:
        return hit
    home = os.path.expanduser("~")
    exe = "claude.exe" if os.name == "nt" else "claude"
    local = os.path.join(home, ".local", "bin", exe)
    if os.path.isfile(local):
        return local

    def version(p):
        m = re.search(r"claude-code-(\d+)\.(\d+)\.(\d+)", p)
        return tuple(map(int, m.groups())) if m else (0, 0, 0)

    found = glob.glob(os.path.join(home, ".vscode", "extensions", "anthropic.claude-code-*",
                                   "resources", "native-binary", exe))
    return max(found, key=version) if found else ""


def claude_icon(size=64):
    """The Claude mark: an orange burst of rays."""
    icon = QIcon()
    for sz in (16, 24, 32, 48, size, 128):
        pm = QPixmap(sz, sz)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor("#D97757"), sz * 0.085, Qt.SolidLine, Qt.RoundCap))
        c = sz / 2
        for i, r in enumerate((0.47, 0.36, 0.44, 0.38, 0.47, 0.35, 0.45, 0.39, 0.46,
                               0.36, 0.43)):
            a = 2 * math.pi * i / 11 - 1.45
            p.drawLine(int(c + math.cos(a) * sz * 0.08), int(c + math.sin(a) * sz * 0.08),
                       int(c + math.cos(a) * sz * r), int(c + math.sin(a) * sz * r))
        p.end()
        icon.addPixmap(pm)
    return icon


def clean_environment():
    env = dict(os.environ)
    env.pop("CLAUDECODE", None)         # SimpleAVR may itself run under Claude Code
    return env


def parse_auth(output):
    """`claude auth status` -> (signed in, text for the panel, account); signed in is
    None when the answer cannot be read."""
    try:
        d = json.loads(output)
        ok = bool(d["loggedIn"])
    except (ValueError, KeyError, TypeError):
        return None, "Account unknown", ""
    if not ok:
        return False, "Not signed in", ""
    plan = d.get("subscriptionType") or d.get("authMethod") or ""
    return True, "Signed in" + (f" ({plan.capitalize()})" if plan else ""), \
        d.get("email") or ""


def activity_of(name, what=""):
    """What a tool call is doing, for the status line."""
    verb = {"Read": "Reading", "Edit": "Editing", "Write": "Writing", "Glob": "Searching",
            "Grep": "Searching"}.get(name, f"Using {name}")
    what = os.path.basename(str(what)) or str(what)
    return f"{verb} {what}".strip()


def cli_args(model, effort, edit, session=""):
    """Arguments of one non-interactive run; the prompt goes to stdin."""
    tools = "Read,Glob,Grep" + (",Edit,Write" if edit else "")
    args = ["-p", "--output-format", "stream-json", "--verbose",
            "--include-partial-messages",       # tells when reasoning or writing starts
            "--restricted",                     # only the project folder, no settings files
            "--strict-mcp-config",              # and no MCP servers
            "--tools", tools,
            "--permission-mode", "acceptEdits" if edit else "manual",
            "--permission-prompts", "none"]     # anything else is refused
    if model:
        args += ["--model", model]
    if effort:
        args += ["--effort", effort]
    if session:
        args += ["--resume", session]
    return args


def snapshot(folder):
    """{path: contents} of the project's own files (no build output)."""
    files = {}
    for root, dirs, names in os.walk(folder):
        dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS]
        for n in names:
            p = os.path.join(root, n)
            try:
                if os.path.getsize(p) > MAX_FILE:
                    continue
                with open(p, "rb") as f:
                    files[p] = f.read()
            except OSError:
                continue
            if len(files) >= MAX_FILES:
                return files
    return files


def differences(before, after):
    """{path: (before, after)}; None stands for 'no such file'."""
    return {p: (before.get(p), after.get(p)) for p in set(before) | set(after)
            if before.get(p) != after.get(p)}


def _read(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def restore(changes):
    """Undoes changes; files that were edited again since are left alone.
    Returns (restored paths, skipped paths)."""
    done, skipped = [], []
    for path, (old, new) in changes.items():
        if _read(path) != new:
            skipped.append(path)
            continue
        try:
            if old is None:
                os.remove(path)
            else:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as f:
                    f.write(old)
            done.append(path)
        except OSError:
            skipped.append(path)
    return done, skipped


def load_history():
    """{project folder: [chats, newest first]}."""
    try:
        with open(HISTORY_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_history(data):
    try:
        with open(HISTORY_PATH + ".tmp", "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        os.replace(HISTORY_PATH + ".tmp", HISTORY_PATH)
    except OSError:
        pass


# ── the CLI's own records ────────────────────────────────────────────────────
CONTEXT_START = "You are working in the firmware project"


def cli_session_dir(folder):
    """Where the CLI keeps the sessions it ran in a folder."""
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"),
                                                               ".claude")
    return os.path.join(base, "projects", re.sub(r"[^A-Za-z0-9]", "-", folder))


def request_of(prompt):
    """The user's words in a prompt this panel sent (without the context before them)."""
    if "\nSelected text:\n" in prompt and "\n```\n\n" in prompt:
        return prompt.split("\n```\n\n", 1)[1].strip()
    return prompt.split("\n\n", 1)[-1].strip()


FENCE_RX = re.compile(r"^[ \t]*```[^\n]*\n(.*?)(?:^[ \t]*```[ \t]*$|\Z)", re.M | re.S)
CODE_COLOR = "#e8c49a"                  # `inline code`
CODE_BACK = "#232932"                   # behind a code block


def _markdown_part(cur, text, font):
    """Headings, bold, italic, lists, tables and `inline code` at the cursor."""
    doc = QTextDocument()
    doc.setDefaultFont(font)
    doc.setMarkdown(text, QTextDocument.MarkdownDialectGitHub)
    for frame in doc.rootFrame().childFrames():
        if isinstance(frame, QTextTable):
            f = frame.format()
            f.setBorder(1)
            f.setBorderStyle(QTextFrameFormat.BorderStyle_Solid)
            f.setBorderBrush(QBrush(QColor("#56606d")))
            f.setCellSpacing(0)
            f.setCellPadding(4)
            frame.setFormat(f)
    spans = []
    block = doc.begin()
    while block.isValid():
        it = block.begin()
        while not it.atEnd():
            frag = it.fragment()
            if frag.charFormat().fontFamily():     # only code has its own
                spans.append((frag.position(), frag.length()))
            it += 1
        block = block.next()
    code = QTextCharFormat()
    code.setFontFamily(mono_font().family())
    code.setFontPointSize(font.pointSizeF() if font.pointSizeF() > 0 else 9)
    code.setForeground(QColor(CODE_COLOR))
    mark = QTextCursor(doc)
    for start, length in spans:
        mark.setPosition(start)
        mark.setPosition(start + length, QTextCursor.KeepAnchor)
        mark.mergeCharFormat(code)
    cur.insertFragment(QTextDocumentFragment(doc))


def insert_markdown(cur, text, font):
    """A README-style answer; fenced code gets its own box with C colours."""
    family = mono_font().family()
    for i, part in enumerate(FENCE_RX.split(text)):
        if not part.strip():
            continue
        cur.movePosition(QTextCursor.End)
        if cur.position():
            cur.insertBlock(QTextBlockFormat(), QTextCharFormat())
        if i % 2:
            cur.insertHtml(
                f"<table width='100%' cellpadding='6' cellspacing='0' bgcolor='{CODE_BACK}'>"
                f"<tr><td style=\"white-space:pre-wrap; font-family:'{family}'\">"
                f"{color_c(part.rstrip())}</td></tr></table>")
        else:
            _markdown_part(cur, part.strip("\n"), font)
    cur.movePosition(QTextCursor.End)


def read_cli_session(path):
    """(lines, suggestions, first request) of a session this panel started, else None."""
    lines, found, title = [], [], ""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for raw in f:
                e = json.loads(raw)
                if e.get("type") not in ("user", "assistant") or e.get("isMeta") \
                        or e.get("isSidechain"):
                    continue
                content = e.get("message", {}).get("content")
                if isinstance(content, str):
                    content = [{"type": "text", "text": content}]
                for b in content or []:
                    if b.get("type") == "tool_use":
                        what = b.get("input", {})
                        what = what.get("file_path") or what.get("pattern") or ""
                        lines.append([f"  - {b.get('name')} {os.path.basename(what) or what}",
                                      False])
                    elif b.get("type") != "text":
                        continue
                    elif e["type"] == "assistant":
                        answer, more = split_suggestions(b.get("text", ""))
                        found = more or found
                        if answer:
                            lines.append([answer, False, True])
                    elif b.get("text", "").startswith(CONTEXT_START):
                        request = request_of(b["text"])
                        title = title or request
                        lines.append([f"\n> {request}", True])
    except (OSError, ValueError, AttributeError):
        return None
    return (lines[-MAX_LINES:], found, title) if title else None


def cli_chats(folder, known=(), after=0.0):
    """Sessions of this panel that the CLI has and the history does not."""
    out = []
    paths = glob.glob(os.path.join(glob.escape(cli_session_dir(folder)), "*.jsonl"))
    for path in sorted(paths, key=os.path.getmtime, reverse=True)[:MAX_CHATS]:
        ident, changed = os.path.splitext(os.path.basename(path))[0], os.path.getmtime(path)
        if ident in known or changed <= after:
            continue
        got = read_cli_session(path)
        if got:
            out.append({"key": ident, "session": ident, "dir": folder, "lines": got[0],
                        "suggestions": got[1], "title": got[2],
                        "time": time.strftime("%Y-%m-%d %H:%M", time.localtime(changed))})
    return out


class ClaudePanel(QWidget):
    """The tab; `win` is the main window."""

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.proc = None
        self.queue = []                 # prompts waiting for the running one
        self.building = False           # the build after a run is still going
        self.session = ""               # CLI session, for follow-up questions
        self.session_dir = ""           # the project folder it belongs to
        self.before = {}                # snapshot of the running request
        self.changes = {}               # what the last run changed (for Undo)
        self.chat = None                # the chat being recorded (for History)
        self.errors = []                # error lines of the last build
        self._buffer = b""
        self._stderr = b""
        self._got_result = False
        self._grown = False
        self.signed_in = None           # unknown until the CLI was asked
        self.auth_proc = None
        self.login_proc = None          # `claude auth login` in its own console
        self.login_timer = QTimer(self)
        self.login_timer.setInterval(1000)
        self.login_timer.timeout.connect(self._login_tick)

        v = QVBoxLayout(self)
        v.setContentsMargins(4, 4, 4, 4)
        v.setSpacing(4)

        top = QHBoxLayout()
        self.model = self._model_button()
        self.effort = self._combo(EFFORTS, "claude_effort",
                                  tip="Reasoning effort: higher thinks longer")
        self.edit = self._check("Change files", "claude_edit",
                                "Let Claude edit the project's files (Undo restores them)")
        self.autobuild = self._check("Build after changes", "claude_build",
                                     "Build the project when Claude changed files")
        self.autosim = self._check("Then simulate", "claude_sim",
                                   "Start debugging after a successful build "
                                   "(tool: Simulator)")
        self.with_file = self._check("Send current file", "claude_file",
                                     "Point Claude to the open file and the selected lines")
        for label, w in (("Model", self.model), ("Reasoning", self.effort)):
            top.addWidget(QLabel(label))
            top.addWidget(w)
        top.addStretch(1)
        v.addLayout(top)
        options = QGridLayout()
        for i, w in enumerate((self.edit, self.autobuild, self.with_file, self.autosim)):
            options.addWidget(w, i // 2, i % 2)
        options.setColumnStretch(2, 1)
        v.addLayout(options)

        self.log = QTextEdit()
        self.log.setReadOnly(True)
        self.log.document().setMaximumBlockCount(5000)
        v.addWidget(self.log, 3)

        # what Claude is doing right now; hidden while idle
        self.status = QLabel()
        self.status.setStyleSheet(f"color: {ORANGE}; font-style: italic;")
        self.status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.status.hide()
        v.addWidget(self.status)
        self.activity, self._since, self._ticks = "", 0.0, 0
        self.status_timer = QTimer(self)
        self.status_timer.setInterval(400)
        self.status_timer.timeout.connect(self._tick)

        self.suggest_box = QVBoxLayout()
        self.suggest_box.setSpacing(0)
        v.addLayout(self.suggest_box)
        self.suggestions = []
        self.show_suggestions(STARTERS)

        self.queue_box = QVBoxLayout()
        self.queue_box.setSpacing(0)
        v.addLayout(self.queue_box)

        self.prompt = QPlainTextEdit()
        self.prompt.setFont(mono_font(9))
        self.prompt.setPlaceholderText("Ask about the code or say what to change "
                                       "(Ctrl+Enter sends)")
        self.prompt.setTabChangesFocus(True)
        self.prompt.installEventFilter(self)
        v.addWidget(self.prompt, 1)

        self.b_send = fixed_button("Send", self.send)
        self.b_stop = fixed_button("Stop", self.stop)
        self.b_fix = fixed_button("Fix errors", self.fix_errors,
                                  tip="Send the errors of the last build")
        self.b_undo = fixed_button("Undo changes", self.undo,
                                   tip="Restore the files as before the last run")
        self.b_new = fixed_button("New chat", self.new_chat)
        self.b_history = fixed_button("History", lambda: None,
                                      tip="Earlier chats of this project")
        self.history_menu = QMenu(self.b_history)
        self.history_menu.aboutToShow.connect(self._fill_history)
        self.b_history.setMenu(self.history_menu)
        self.account = QLabel("Account not checked")
        self.b_login = fixed_button("Log in", self.login,
                                    tip="Sign in with `claude auth login`")
        self.b_login.hide()
        row = button_row(self.b_history, self.b_new, self.b_undo, self.b_fix, self.b_stop,
                         self.b_send)
        v.addLayout(row)
        account = QHBoxLayout()
        account.addWidget(self.account)
        account.addWidget(self.b_login)
        account.addStretch(1)
        v.addLayout(account)
        self._buttons()

    # ── controls ─────────────────────────────────────────────────────────────
    def _model_button(self):
        """Model chooser: the latest models, the older ones in a submenu."""
        b = QPushButton()
        b.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        b.setToolTip("Model")
        menu = QMenu(b)
        for name, ident in MODELS:
            menu.addAction(name, lambda i=ident: self.set_model(i))
        menu.addSeparator()
        self.legacy_menu = menu.addMenu("Legacy models")
        for name, ident in LEGACY_MODELS:
            self.legacy_menu.addAction(name, lambda i=ident: self.set_model(i))
        b.setMenu(menu)
        names = [n for n, _i in MODELS + LEGACY_MODELS]
        b.ensurePolished()
        widest = max(b.fontMetrics().horizontalAdvance(n) for n in names)
        b.setMinimumWidth(widest + 4 * b.fontMetrics().horizontalAdvance("M"))
        ident = self.win.s.get("claude_model", "")
        b.setText(self.model_name(ident))
        return b

    @staticmethod
    def model_name(ident):
        return next((n for n, i in MODELS + LEGACY_MODELS if i == ident), ident)

    def set_model(self, ident):
        self.win.s["claude_model"] = ident
        self.model.setText(self.model_name(ident))

    def _combo(self, items, key, tip=""):
        c = QComboBox()
        for text, value in items:
            c.addItem(text, value)
        c.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        c.setToolTip(tip)
        c.setCurrentIndex(max(0, c.findData(self.win.s.get(key, ""))))
        c.currentIndexChanged.connect(
            lambda _i: self.win.s.__setitem__(key, c.currentData()))
        return c

    def _check(self, text, key, tip):
        c = QCheckBox(text)
        c.setToolTip(tip)
        c.setChecked(bool(self.win.s.get(key, key != "claude_sim")))
        self.win.s.setdefault(key, c.isChecked())
        c.toggled.connect(lambda on: self.win.s.__setitem__(key, on))
        return c

    def showEvent(self, ev):
        super().showEvent(ev)
        if self.signed_in is not True:
            self.check_account()
        if not self._grown:
            self._grown = True
            QTimer.singleShot(0, self._grow)

    def _grow(self):
        """First opening: an output panel that shows more than two lines of answer."""
        want = self.win.height() * 2 // 5
        dock = self.win.out_tabs.dock(self)
        if not dock.isFloating() and dock.height() < want:
            self.win.resizeDocks([dock], [want], Qt.Vertical)

    def eventFilter(self, obj, ev):
        if obj is self.prompt and ev.type() == ev.KeyPress and \
                ev.key() in (Qt.Key_Return, Qt.Key_Enter) and ev.modifiers() & Qt.ControlModifier:
            self.send()
            return True
        return super().eventFilter(obj, ev)

    def _buttons(self):
        busy = self.busy()
        self.b_send.setText("Queue" if busy else "Send")
        self.b_send.setToolTip("Send after the running request" if busy else "")
        self.b_stop.setEnabled(self.proc is not None)
        self.b_fix.setEnabled(not busy and bool(self.errors))
        self.b_undo.setEnabled(not busy and bool(self.changes))
        self.b_new.setEnabled(not busy)
        self.b_history.setEnabled(not busy)

    def add(self, text, prompt=False, answer=False):
        """A line in the log; the user's prompts are orange and bold, Claude's answers
        are shown as Markdown."""
        style = QTextCharFormat()
        if prompt:
            style.setForeground(QColor(ORANGE))
            style.setFontWeight(QFont.Bold)
        cur = QTextCursor(self.log.document())
        cur.movePosition(QTextCursor.End)
        if answer:
            insert_markdown(cur, text, self.log.font())
        else:
            if not self.log.document().isEmpty():
                cur.insertBlock(QTextBlockFormat(), QTextCharFormat())
            cur.insertText(text, style)
        self.log.moveCursor(QTextCursor.End)
        if self.chat is not None:
            self.chat["lines"] = (self.chat["lines"] + [[text, prompt, answer]])[-MAX_LINES:]

    def set_activity(self, text):
        """The running step under the log with its time; "" hides the line."""
        if text == self.activity:
            return
        self.activity, self._since = text, time.monotonic()
        if text:
            self._tick()
            self.status.show()
            self.status_timer.start()
        else:
            self.status_timer.stop()
            self.status.hide()

    def _tick(self):
        self._ticks += 1
        seconds = int(time.monotonic() - self._since)
        dots = "." * (self._ticks % 3 + 1)
        self.status.setText(f"{self.activity} {dots:<3}  {seconds} s")

    @staticmethod
    def _clear(box):
        while box.count():
            w = box.takeAt(0).widget()
            w.hide()
            w.deleteLater()

    @staticmethod
    def _link(box, text, tip, clicked):
        """A clickable line in Claude's orange that wraps when the panel is narrow."""
        short = text if len(text) <= 200 else text[:197] + "..."
        w = QLabel(f"<a href='#' style='color:{ORANGE}; text-decoration:none'>"
                   f"{html.escape(short)}</a>")
        w.setWordWrap(True)
        w.setToolTip(tip)
        w.setContentsMargins(8, 1, 4, 1)
        w.setStyleSheet("font-weight: bold;")
        w.linkActivated.connect(lambda _href: clicked())
        box.addWidget(w)

    def show_suggestions(self, texts, none_note=False):
        """Suggested prompts above the input; a click takes one into the input."""
        self._clear(self.suggest_box)
        self.suggestions = list(texts)[:3]
        if self.suggestions or none_note:
            head = QLabel("Claude suggests (click to use):" if self.suggestions
                          else "Claude made no suggestions this time.")
            head.setWordWrap(True)
            head.setStyleSheet("color: #8b949e;")
            self.suggest_box.addWidget(head)
        for text in self.suggestions:
            self._link(self.suggest_box, text, text,
                       lambda t=text: self.use_suggestion(t))

    # ── queue ────────────────────────────────────────────────────────────────
    def busy(self):
        return self.proc is not None or self.building

    def _show_queue(self):
        self._clear(self.queue_box)
        for i, text in enumerate(self.queue):
            self._link(self.queue_box, "Queued: " + " ".join(text.split()),
                       "Click to take it out of the queue and back into the input",
                       lambda i=i: self.unqueue(i))

    def unqueue(self, index=None):
        """Takes one queued prompt (or all) back into the input."""
        if index is None:
            back, self.queue = self.queue, []
        else:
            back = [self.queue.pop(index)] if index < len(self.queue) else []
        if back:
            typed = self.prompt.toPlainText().strip()
            self.use_suggestion("\n\n".join(back + ([typed] if typed else [])))
        self._show_queue()

    def _next(self):
        """Sends the oldest queued prompt once nothing is running."""
        if self.busy() or not self.queue:
            return
        text = self.queue.pop(0)
        self._show_queue()
        if not self.run(text):
            self.queue.insert(0, text)
            self.unqueue()

    def _drop_queue(self):
        self.queue = []
        self._show_queue()

    def use_suggestion(self, text):
        self.prompt.setPlainText(text)
        self.prompt.moveCursor(QTextCursor.End)
        self.prompt.setFocus()

    # ── history ──────────────────────────────────────────────────────────────
    def _remember(self):
        """Writes the current chat to the history, newest first."""
        c = self.chat
        if c is None:
            return
        c["session"] = self.session
        c["suggestions"] = self.suggestions
        data = load_history()
        others = [x for x in data.get(c["dir"], []) if x.get("key") != c["key"]]
        data[c["dir"]] = ([c] + others)[:MAX_CHATS]
        save_history(data)

    def chats(self):
        """This project's chats, newest first: the recorded ones and what only the CLI has."""
        folder = self.win.project.dir if self.win.project else ""
        if not folder:
            return []
        data = load_history()
        own = data.get(folder, [])
        known = {c.get("session") for c in own}
        deleted = data.get("_deleted", {}).get(folder, 0.0)
        return sorted(own + cli_chats(folder, known, deleted),
                      key=lambda c: c.get("time", ""), reverse=True)[:MAX_CHATS]

    def _fill_history(self):
        m = self.history_menu
        m.clear()
        chats = self.chats()
        for c in chats:
            title = " ".join(c.get("title", "").split())
            if len(title) > 60:
                title = title[:57] + "..."
            a = m.addAction(f"{c.get('time', '')}   {title}".replace("&", "&&"),
                            lambda k=c.get("key"): self.open_chat(k))
            a.setCheckable(True)
            a.setChecked(self.chat is not None and c.get("key") == self.chat["key"])
        if not chats:
            m.addAction("No earlier chats").setEnabled(False)
            return
        m.addSeparator()
        m.addAction("Delete history", self.delete_history)

    def open_chat(self, key):
        """Shows an earlier chat again; the next prompt continues it."""
        c = next((x for x in self.chats() if x.get("key") == key), None)
        if c is None or self.proc is not None:
            return
        self.project_changed()
        self.chat = None                    # not recorded while it is shown again
        self._drop_queue()
        self.log.clear()
        for text, prompt, *flag in c.get("lines", []):
            # chats saved before answers were marked: tell them by their Markdown
            answer = flag[0] if flag else (not prompt and not text.startswith("  ")
                                           and ("\n" in text or "**" in text or "`" in text))
            self.add(text, prompt, answer)
        self.chat = c
        self.session = c.get("session", "")
        self.changes, self.errors = {}, []
        self.show_suggestions(c.get("suggestions", []))
        self._buttons()

    def delete_history(self):
        if QMessageBox.question(self, "Claude", "Delete all earlier chats of this project?",
                                QMessageBox.Yes | QMessageBox.Cancel,
                                QMessageBox.Cancel) != QMessageBox.Yes:
            return
        data = load_history()
        data.pop(self.win.project.dir, None)
        # the CLI keeps its own records: those up to now are not listed any more
        data.setdefault("_deleted", {})[self.win.project.dir] = time.time()
        save_history(data)
        self.new_chat()

    def new_chat(self):
        self._drop_queue()
        self.chat = None
        self.session = ""
        self.log.clear()
        self.show_suggestions(STARTERS)

    def project_changed(self):
        """Another project (or none): nothing of the old one carries over."""
        folder = self.win.project.dir if self.win.project else ""
        if folder == self.session_dir:
            return
        self._drop_queue()
        self.stop()
        self.building = False
        self.chat = None
        self.session, self.session_dir = "", folder
        self.changes, self.errors = {}, []
        self.log.clear()
        self.show_suggestions(STARTERS)
        self._buttons()

    # ── account ──────────────────────────────────────────────────────────────
    def check_account(self):
        """Asks the CLI (in the background) whether someone is signed in."""
        if self.auth_proc is not None:
            return
        program = find_cli(self.win.s.get("claude_path", ""))
        if not program:
            self._set_account(None, "Claude CLI not found", "")
            return
        p = QProcess(self)
        env = QProcessEnvironment.systemEnvironment()
        env.remove("CLAUDECODE")
        p.setProcessEnvironment(env)
        p.finished.connect(self._account_answer)
        self.auth_proc = p
        self.account.setText("Checking account")
        p.start(program, ["auth", "status", "--json"])

    def _account_answer(self, *_):
        p, self.auth_proc = self.auth_proc, None
        self._set_account(*parse_auth(bytes(p.readAllStandardOutput())
                                      .decode("utf-8", "replace")))
        p.deleteLater()

    def _set_account(self, signed_in, text, account):
        self.signed_in = signed_in
        self.account.setText(text)
        self.account.setToolTip(account)
        self.b_login.setVisible(signed_in is False)

    def login(self):
        """The CLI's own browser sign-in, in a console of its own."""
        program = find_cli(self.win.s.get("claude_path", ""))
        if not program or self.login_proc is not None:
            return
        try:
            self.login_proc = subprocess.Popen(
                [program, "auth", "login"], env=clean_environment(),
                creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
        except OSError as e:
            self.add(f"Cannot start the sign-in: {e}")
            return
        self.add("Sign in in the browser window that opens.")
        self.login_timer.start()

    def _login_tick(self):
        if self.login_proc is not None and self.login_proc.poll() is None:
            return
        self.login_proc = None
        self.login_timer.stop()
        self.check_account()

    # ── a run ────────────────────────────────────────────────────────────────
    def command(self):
        """(program, arguments) of the next run; program '' when the CLI is missing."""
        args = cli_args(self.win.s.get("claude_model", ""), self.effort.currentData(),
                        self.edit.isChecked(), self.session)
        return find_cli(self.win.s.get("claude_path", "")), args

    def _context(self):
        p = self.win.project
        lines = [f"You are working in the firmware project '{p.name}' for the {p.device} "
                 "(the current folder). You cannot run commands: the IDE builds and tests "
                 "after you are done. Add new source files inside this folder; "
                 "the IDE adds them to the .cproj itself.",
                 "End your answer with up to three short follow-up prompts the user "
                 "might send next, each on a line of its own starting with NEXT: "]
        ed = self.win.current_view()
        if self.with_file.isChecked() and ed is not None:
            try:
                rel = os.path.relpath(ed.path, p.dir)
            except ValueError:                  # another drive
                rel = ed.path
            lines.append(f"Open file: {rel} (cursor in line {ed.cursor_line()})")
            sel = ed.textCursor().selectedText().replace("\u2029", "\n")
            if sel:
                lines.append(f"Selected text:\n```\n{sel}\n```")
        return "\n".join(lines)

    def send(self):
        text = self.prompt.toPlainText().strip()
        if text and self.busy():
            self.queue.append(text)
            self.prompt.clear()
            self._show_queue()
        elif text and self.run(text):
            self.prompt.clear()

    def fix_errors(self):
        if self.errors:
            self.run("The build failed. Fix these errors:\n" + "\n".join(self.errors[:40]))

    def run(self, request):
        if self.busy():
            return False
        if self.win.project is None:
            self.add("Open a project first.")
            return False
        self.project_changed()
        program, args = self.command()
        if not program:
            self.add("The Claude CLI was not found. Install Claude Code or set "
                     "\"claude_path\" in simpleavr_settings.json.")
            return False
        if self.signed_in is False:
            self.add("Not signed in to Claude: press \"Log in\" first.")
            self.check_account()
            return False
        if not self.win.save_all():
            return False
        self.before = snapshot(self.win.project.dir)
        self.changes = {}
        self._buffer = self._stderr = b""
        self._got_result = False
        model = self.model.text()
        if self.chat is None:
            self.chat = {"key": uuid.uuid4().hex, "dir": self.session_dir, "title": request,
                         "lines": []}
        self.chat["time"] = time.strftime("%Y-%m-%d %H:%M")
        self.add(f"\n> {request}", prompt=True)
        self.show_suggestions(())
        self.add(f"[{model}, reasoning {self.effort.currentText().lower()}, "
                 f"{'may change files' if self.edit.isChecked() else 'read only'}]")
        p = QProcess(self)
        env = QProcessEnvironment.systemEnvironment()
        env.remove("CLAUDECODE")                # SimpleAVR may itself run under Claude Code
        p.setProcessEnvironment(env)
        p.setWorkingDirectory(self.win.project.dir)
        p.readyReadStandardOutput.connect(self._read_output)
        p.readyReadStandardError.connect(self._read_error)
        p.finished.connect(self._finished)
        p.errorOccurred.connect(self._failed)
        self.proc = p
        self._buttons()
        self.set_activity("Starting Claude")
        p.start(program, args)
        p.write((self._context() + "\n\n" + request + "\n").encode("utf-8"))
        p.closeWriteChannel()
        return True

    def stop(self):
        if self.proc is not None:
            self.unqueue()
            self.add("Stopped.")
            self.proc.kill()
            self.proc.waitForFinished(3000)

    def shutdown(self):
        """The window closes: end the CLI without applying or building."""
        self.login_timer.stop()
        if self.auth_proc is not None:
            self.auth_proc.finished.disconnect()
            self.auth_proc.kill()
            self.auth_proc.waitForFinished(1000)
            self.auth_proc = None
        if self.proc is not None:
            self.proc.finished.disconnect()
            self.proc.kill()
            self.proc.waitForFinished(3000)
            self.proc = None

    def _read_output(self):
        if self.proc is None:
            return
        self._buffer += bytes(self.proc.readAllStandardOutput())
        *lines, self._buffer = self._buffer.split(b"\n")
        for line in lines:
            self._event(line)

    def _read_error(self):
        if self.proc is not None:
            self._stderr += bytes(self.proc.readAllStandardError())

    def _event(self, line):
        """One line of the stream-json output."""
        line = line.decode("utf-8", "replace").strip()
        if not line:
            return
        try:
            ev = json.loads(line)
            kind = ev.get("type")
        except (ValueError, AttributeError):
            self.add(line)
            return
        if ev.get("session_id"):
            self.session = ev["session_id"]
        if kind == "system" and ev.get("subtype") == "init":
            self.add(f"Model: {ev.get('model', '?')}")
            self.set_activity("Waiting for Claude")
        elif kind == "stream_event":
            part = ev.get("event", {})
            if part.get("type") == "content_block_start":
                block = part.get("content_block", {})
                what = block.get("type")
                if what in ("thinking", "redacted_thinking"):
                    self.set_activity("Reasoning")
                elif what == "text":
                    self.set_activity("Writing the answer")
                elif what == "tool_use":
                    self.set_activity(activity_of(block.get("name", "")))
        elif kind == "user":                    # a tool's result went back to Claude
            self.set_activity("Waiting for Claude")
        elif kind == "assistant":
            for block in ev.get("message", {}).get("content", []):
                if block.get("type") == "text":
                    answer, found = split_suggestions(block.get("text", ""))
                    if answer:
                        self.add(answer, answer=True)
                    if found:
                        self.show_suggestions(found)
                elif block.get("type") == "tool_use":
                    what = block.get("input", {})
                    what = what.get("file_path") or what.get("pattern") or ""
                    self.add(f"  - {block.get('name')} {os.path.basename(what) or what}")
                    self.set_activity(activity_of(block.get("name", ""), what))
        elif kind == "result":
            self._got_result = True
            self.set_activity("")
            if ev.get("is_error"):
                message = str(ev.get("result") or ev.get("subtype"))
                self.add(f"Error: {message}")
                self.unqueue()
                if any(w in message.lower() for w in AUTH_ERRORS):
                    self._set_account(False, "Sign-in not valid", "")
            else:
                self.add(f"Done in {ev.get('duration_ms', 0) / 1000:.0f} s")

    def _failed(self, err):
        if err == QProcess.FailedToStart and self.proc is not None:
            self.add(f"The Claude CLI did not start: {self.proc.errorString()}")
            self.proc = None
            self.set_activity("")
            self.unqueue()
            self._buttons()

    def _finished(self, code, _status):
        if self.proc is None:
            return
        self._read_output()
        self._read_error()
        if self._buffer:
            self._event(self._buffer)
            self._buffer = b""
        if code and not self._got_result:
            self.unqueue()
            if self._stderr:
                self.add(self._stderr.decode("utf-8", "replace").strip())
        self.proc.deleteLater()
        self.proc = None
        self.set_activity("")
        self._apply()
        if not self.suggestions and self._got_result:
            self.show_suggestions((), none_note=True)
        self._remember()
        self._buttons()
        QTimer.singleShot(0, self._next)

    # ── after a run ──────────────────────────────────────────────────────────
    def _apply(self):
        """Shows what changed, takes it into the IDE and tests it."""
        folder = self.session_dir
        changes = differences(self.before, snapshot(folder))
        if not changes:
            return
        if self.win.project is None or self.win.project.dir != folder:
            return
        cproj = self.win.project.path
        if cproj in changes:
            self.win._reload_project()
        added = [p for p, (old, _new) in changes.items()
                 if old is None and p.lower().endswith(NEW_SOURCES)]
        if any([self.win.project.add_file(p) for p in added]):
            self.win.project.save()
        self.changes = differences(self.before, snapshot(folder))
        for p, (old, new) in sorted(self.changes.items()):
            state = "new" if old is None else "removed" if new is None else "changed"
            self.add(f"  {state}: {os.path.relpath(p, folder)}")
        self.win.take_external_changes(self.changes)
        if self.autobuild.isChecked():
            self.test()

    def test(self):
        """Build, and on success optionally start the simulator."""
        if self.win.runner.busy():
            self.add("Not built: something else is running.")
            return
        self.win.build_hook = self._built
        self.building = True
        self.set_activity("Building")
        self.win.build()
        if self.win.build_hook is not None and not self.win.runner.busy():
            self.win.build_hook = None
            self.building = False
            self.set_activity("")
            self.add("The build did not start (see the Build tab).")
        self.win.out_tabs.setCurrentWidget(self)

    def _built(self, ok, output):
        self.building = False
        self.set_activity("")
        QTimer.singleShot(0, self._next)
        self.errors = [] if ok else [ln for ln in output.splitlines() if "error" in ln.lower()]
        self.add("Build succeeded." if ok else
                 "Build failed:\n" + "\n".join(self.errors[:10]) +
                 "\n\"Fix errors\" sends them to Claude.")
        self._remember()
        self._buttons()
        if ok and self.autosim.isChecked():
            if self.win.session is None and self.win._debug_target()[0] == "sim":
                self.win.debug_start_or_continue()
                self.add("Simulator started.")
            else:
                self.add("Not simulated: choose the Simulator as tool and stop the "
                         "running debug session.")

    def undo(self):
        done, skipped = restore(self.changes)
        folder = self.session_dir
        for p in done:
            self.add(f"  restored: {os.path.relpath(p, folder)}")
        for p in skipped:
            self.add(f"  left alone (changed since): {os.path.relpath(p, folder)}")
        if self.win.project is not None:
            if self.win.project.path in done:
                self.win._reload_project()
            self.win.take_external_changes({p: self.changes[p] for p in done})
        self.changes, self.errors = {}, []
        self._remember()
        self._buttons()
