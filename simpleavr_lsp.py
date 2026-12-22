"""
simpleavr_lsp.py - code intelligence for the editor.

ClangdService   clangd (LLVM's C language server) over the Language Server Protocol:
                completion, hover, signature help, go to definition, references, rename,
                quick fixes, formatting and live diagnostics. clangd gets a
                compile_commands.json made from the project: the AVR target, the include
                folders and the device macros of avr-gcc, the project's -D / -I.
IndexService    without clangd: a symbol index of the project files and of everything
                avr-gcc's preprocessor sees (registers, bits, vectors of the device):
                completion, hover, signature help, go to definition, references and a
                rename by whole words outside comments and strings.

Both share one interface (positions 0-based line / column):
  open(path, text) change(path, text) close(path) save(path)
  completion(path, line, col, cb([CompletionItem]))
  hover(path, line, col, cb(html))
  signature(path, line, col, cb((html, active) or None))
  definition(path, line, col, cb([(path, line, col)]))
  references(path, line, col, cb([(path, line, col, text)]))
  rename(path, line, col, new_name, cb(edits, error=""))
  code_actions(path, (l0, c0, l1, c1), diags, cb([(title, action)])); run_action(action)
  format(path, cb(edits)); shutdown()
Edits are {path: [(l0, c0, l1, c1, text)]} for rename, [(l0, c0, l1, c1, text)] otherwise.
"""

import glob
import hashlib
import html
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys

from PyQt5.QtCore import QObject, QProcess, QTimer, QUrl, pyqtSignal

import simpleavr_project as proj
from simpleavr_editor import CompletionItem, Diag, C_KEYWORDS, call_snippet, color_c

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

FALLBACK_STYLE = ("{BasedOnStyle: LLVM, IndentWidth: 4, ColumnLimit: 100, "
                  "BreakBeforeBraces: Allman, AllowShortFunctionsOnASingleLine: None, "
                  "AllowShortIfStatementsOnASingleLine: Never, SortIncludes: Never}")


def norm(path):
    return os.path.normcase(os.path.abspath(path))


def to_uri(path):
    return QUrl.fromLocalFile(os.path.abspath(path)).toString()


def from_uri(uri):
    return os.path.normpath(QUrl(uri).toLocalFile())


def find_clangd(setting=""):
    """clangd from the settings, the Python environment (pip package "clangd"), PATH or
    an LLVM installation; '' when there is none."""
    if setting and os.path.isfile(setting):
        return setting
    exe = "clangd.exe" if os.name == "nt" else "clangd"
    frozen = os.path.join(getattr(sys, "_MEIPASS", ""), "clangd", "data", "bin", exe)
    if getattr(sys, "_MEIPASS", None) and os.path.isfile(frozen):
        return frozen                               # bundled into the executable
    spec = importlib.util.find_spec("clangd")
    if spec and spec.submodule_search_locations:
        for base in spec.submodule_search_locations:
            p = os.path.join(base, "data", "bin", exe)
            if os.path.isfile(p):
                return p
    for d in (os.path.dirname(sys.executable), os.path.join(os.path.dirname(sys.executable),
                                                             "Scripts")):
        p = os.path.join(d, exe)
        if os.path.isfile(p):
            return p
    p = shutil.which("clangd")
    if p:
        return p
    for p in (r"C:\Program Files\LLVM\bin\clangd.exe",
              r"C:\Program Files (x86)\LLVM\bin\clangd.exe"):
        if os.path.isfile(p):
            return p
    return ""


# ── what avr-gcc knows about the device ─────────────────────────────────────
_GCC_CACHE = {}


def _run(argv, stdin=""):
    try:
        r = subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=60,
                           creationflags=CREATE_NO_WINDOW)
        return r.stdout, r.stderr
    except (OSError, subprocess.SubprocessError):
        return "", ""


def gcc_target_info(tc, dflags):
    """(macros {name: value} predefined for the device, system include folders)."""
    key = (tc, tuple(dflags))
    if key in _GCC_CACHE:
        return _GCC_CACHE[key]
    gcc = proj.tool(tc, "arm-none-eabi-gcc" if "-mthumb" in dflags else "avr-gcc")
    out, _ = _run([gcc] + dflags + ["-dM", "-E", "-x", "c", "-"])
    macros = {}
    for line in out.splitlines():
        m = re.match(r"#define (\w+)(?:\s+(.*))?$", line)
        if m:
            macros[m.group(1)] = m.group(2) or ""
    _, err = _run([gcc] + dflags + ["-E", "-v", "-x", "c", "-"])
    incs = []
    take = False
    for line in err.splitlines():
        if line.startswith("#include <...> search starts here"):
            take = True
            continue
        if line.startswith("End of search list"):
            break
        if take and line.startswith(" "):
            incs.append(os.path.normpath(line.strip()))
    _GCC_CACHE[key] = (macros, incs)
    return macros, incs


# flags of the project that clang understands the same way
_KEEP = re.compile(r"^(-D|-U|-I|-isystem|-std=|-funsigned-char|-fsigned-char|-W|-pedantic|"
                   r"-fshort-enums|-fpack-struct)")


def clang_args(project, cfg, tc, src):
    dflags = project.device_flags(cfg, tc)
    macros, incs = gcc_target_info(tc, dflags)
    arm = "-mthumb" in dflags
    args = ["clang", "--target=arm-none-eabi" if arm else "--target=avr", "-nostdinc",
            "-x", "c"]
    if arm:
        args += [f for f in dflags if f.startswith(("-mcpu=", "-mthumb", "-D"))]
    for k, v in macros.items():
        if not arm and (k.startswith("__AVR") or k in ("AVR",)):
            args.append(f"-D{k}={v}" if v else f"-D{k}")
    for d in incs:
        args += ["-isystem", d]
    flags = project.compile_flags(cfg)
    i = 0
    while i < len(flags):
        f = flags[i]
        if f in ("-I", "-isystem", "-D") and i + 1 < len(flags):
            args += [f, flags[i + 1]]
            i += 2
            continue
        if _KEEP.match(f) and f not in ("-Werror",):
            args.append(f)
        i += 1
    for i, f in enumerate(dflags[:-1]):
        if f == "-isystem":
            args += ["-isystem", dflags[i + 1]]
    args += ["-Wno-macro-redefined", "-Wno-unknown-attributes", "-Wno-unknown-pragmas",
             "-c", src]
    return args


def cache_dir_for(app_dir, project):
    h = hashlib.sha1(norm(project.path).encode()).hexdigest()[:12]
    d = os.path.join(app_dir, "cache", f"{project.name}-{h}")
    os.makedirs(d, exist_ok=True)
    return d


def write_compile_commands(project, cfg, tc, folder):
    entries = []
    files = list(project.sources)
    for f in project.files:                       # headers: as if compiled on their own
        if f not in files and os.path.splitext(f)[1] in proj.HEADER_EXT:
            files.append(f)
    for src in files:
        entries.append({"directory": project.dir, "file": src,
                        "arguments": clang_args(project, cfg, tc, src)})
    path = os.path.join(folder, "compile_commands.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(entries, f, indent=1)
    return path


CODE_FONT = "font-family:Consolas,monospace"
COMMENT_STYLE = "color:#6a9955; font-style:italic"
LABEL_RX = re.compile(r"(Type:|Value =|Offset:|Size:|Parameters:|provided by|→|- `|Passed |"
                      r"Expands to)")


def markdown_html(text):
    """The little Markdown clangd uses -> a compact, coloured popup: no empty lines,
    declarations in C colours, the documentation comment like a comment."""
    def inline(t):
        parts = re.split(r"`([^`]+)`", t)
        return "".join(f"<span style='{CODE_FONT}'>{color_c(p)}</span>" if i % 2
                       else html.escape(p) for i, p in enumerate(parts))
    out, code = [], None
    for line in text.splitlines():
        if line.startswith("```"):
            if code is None:
                code = []
            else:
                body = color_c("\n".join(code).strip("\n"))
                out.append(f"<span style='{CODE_FONT}'>{body}</span>")
                code = None
            continue
        if code is not None:
            if line.strip():
                code.append(line.rstrip())
            continue
        line = line.strip()
        if not line or line == "---":
            continue
        m = re.match(r"#+\s*(.*)", line)
        if m:
            out.append(f"<b>{inline(m.group(1))}</b>")
        elif LABEL_RX.match(line):
            out.append(inline(line))
        else:
            out.append(f"<span style='{COMMENT_STYLE}'>{inline(line)}</span>")
    return "<br>".join(out)


KINDS = {1: "text", 2: "method", 3: "function", 4: "function", 5: "field", 6: "variable",
         7: "struct", 8: "type", 9: "file", 10: "field", 12: "constant", 13: "enum",
         14: "keyword", 15: "text", 17: "file", 19: "folder", 20: "enummember",
         21: "constant", 22: "struct", 25: "type"}


def _range(r):
    s, e = r["start"], r["end"]
    return s["line"], s["character"], e["line"], e["character"]


def _signature_html(sig):
    sigs = sig.get("signatures") or []
    if not sigs:
        return None
    a = sig.get("activeSignature") or 0
    s = sigs[min(a, len(sigs) - 1)]
    label = s.get("label", "")
    act = s.get("activeParameter", sig.get("activeParameter"))
    params = s.get("parameters") or []
    span = None
    if act is not None and 0 <= act < len(params):
        pl = params[act].get("label")
        if isinstance(pl, list):
            span = pl
        elif isinstance(pl, str) and pl in label:
            i = label.index(pl)
            span = [i, i + len(pl)]
    if span:
        text = html.escape(label[:span[0]]) + "<b><u>" + html.escape(label[span[0]:span[1]]) + \
            "</u></b>" + html.escape(label[span[1]:])
    else:
        text = html.escape(label)
    doc = s.get("documentation")
    if isinstance(doc, dict):
        doc = doc.get("value", "")
    if doc:
        text += "<br><span style='color:#aab2bd'>" + html.escape(doc) + "</span>"
    return text, act


# ── clangd ───────────────────────────────────────────────────────────────────
class ClangdService(QObject):
    diagnostics = pyqtSignal(str, list)         # path, [Diag]
    apply_edit = pyqtSignal(dict)               # {path: [(l0, c0, l1, c1, text)]}
    status = pyqtSignal(str)
    failed = pyqtSignal(str)

    name = "clangd"

    def __init__(self, clangd, root, cdb_dir, parent=None):
        super().__init__(parent)
        self.root = root
        self.next_id = 1
        self.callbacks = {}
        self.ready = False
        self.queue = []
        self.versions = {}
        self.texts = {}
        self.buf = b""
        self.dead = False
        self.proc = QProcess(self)
        self.proc.readyReadStandardOutput.connect(self._read)
        self.proc.readyReadStandardError.connect(
            lambda: self.proc.readAllStandardError())          # clangd logs: drop
        self.proc.errorOccurred.connect(self._error)
        self.proc.finished.connect(self._finished)
        args = [f"--compile-commands-dir={cdb_dir}", "--background-index",
                "--header-insertion=never", "--function-arg-placeholders=1",
                "--completion-style=detailed", "--log=error", "--pch-storage=memory",
                "--limit-results=300", f"--fallback-style={FALLBACK_STYLE}"]
        self.proc.start(clangd, args)
        self._request("initialize", {
            "processId": os.getpid(), "rootUri": to_uri(root),
            "workspaceFolders": [{"uri": to_uri(root), "name": os.path.basename(root)}],
            "capabilities": {
                "general": {"positionEncodings": ["utf-16"]},
                "workspace": {"applyEdit": True, "workspaceEdit": {"documentChanges": True},
                              "configuration": False},
                "textDocument": {
                    "synchronization": {"didSave": True},
                    "completion": {"completionItem": {"snippetSupport": True,
                                                      "documentationFormat": ["plaintext"]},
                                   "contextSupport": True},
                    "hover": {"contentFormat": ["markdown", "plaintext"]},
                    "signatureHelp": {"signatureInformation": {
                        "parameterInformation": {"labelOffsetSupport": True},
                        "activeParameterSupport": True}},
                    "definition": {"linkSupport": False},
                    "references": {},
                    "rename": {"prepareSupport": False},
                    "codeAction": {"codeActionLiteralSupport": {"codeActionKind": {
                        "valueSet": ["quickfix", "refactor", "refactor.extract",
                                     "refactor.inline", "refactor.rewrite", "source"]}}},
                    "formatting": {},
                    "publishDiagnostics": {"relatedInformation": False}}},
            "initializationOptions": {"clangdFileStatus": False}}, self._initialized,
            force=True)

    # protocol
    def _send(self, msg):
        if self.dead:
            return
        body = json.dumps(msg).encode("utf-8")
        self.proc.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)

    def _request(self, method, params, cb=None, force=False):
        if not self.ready and not force:
            self.queue.append(("r", method, params, cb))
            return
        mid = self.next_id
        self.next_id += 1
        if cb:
            self.callbacks[mid] = cb
        self._send({"jsonrpc": "2.0", "id": mid, "method": method, "params": params})

    def _notify(self, method, params):
        if not self.ready:
            self.queue.append(("n", method, params, None))
            return
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def _initialized(self, result, error):
        if error:
            self.failed.emit(f"clangd: {error.get('message', error)}")
            return
        self.ready = True
        self._send({"jsonrpc": "2.0", "method": "initialized", "params": {}})
        q, self.queue = self.queue, []
        for kind, method, params, cb in q:
            if kind == "r":
                self._request(method, params, cb)
            else:
                self._notify(method, params)
        self.status.emit("clangd ready")

    def _read(self):
        self.buf += bytes(self.proc.readAllStandardOutput())
        while True:
            head_end = self.buf.find(b"\r\n\r\n")
            if head_end < 0:
                return
            m = re.search(rb"Content-Length:\s*(\d+)", self.buf[:head_end], re.I)
            if not m:
                self.buf = self.buf[head_end + 4:]
                continue
            n = int(m.group(1))
            if len(self.buf) < head_end + 4 + n:
                return
            body = self.buf[head_end + 4:head_end + 4 + n]
            self.buf = self.buf[head_end + 4 + n:]
            try:
                msg = json.loads(body.decode("utf-8"))
            except ValueError:
                continue
            self._dispatch(msg)

    def _dispatch(self, msg):
        if "id" in msg and "method" in msg:                 # request from the server
            method = msg["method"]
            result = None
            if method == "workspace/applyEdit":
                self.apply_edit.emit(self._workspace_edit(msg["params"].get("edit", {})))
                result = {"applied": True}
            elif method == "workspace/configuration":
                result = [None] * len(msg["params"].get("items", []))
            self._send({"jsonrpc": "2.0", "id": msg["id"], "result": result})
            return
        if "id" in msg:
            cb = self.callbacks.pop(msg["id"], None)
            if cb:
                cb(msg.get("result"), msg.get("error"))
            return
        if msg.get("method") == "textDocument/publishDiagnostics":
            p = msg["params"]
            diags = []
            for d in p.get("diagnostics", []):
                l0, c0, l1, c1 = _range(d["range"])
                diags.append(Diag(l0, c0, l1, c1, d.get("severity", 1), d.get("message", ""),
                                  d.get("source", "clangd"), d))
            self.diagnostics.emit(from_uri(p["uri"]), diags)

    def _error(self, err):
        if err == QProcess.FailedToStart:
            self.dead = True
            self.failed.emit("clangd could not be started")

    def _finished(self, *_):
        if not self.dead:
            self.dead = True
            self.failed.emit("clangd stopped")

    # documents
    def _doc(self, path):
        return {"uri": to_uri(path)}

    def open(self, path, text):
        key = norm(path)
        self.versions[key] = 1
        self.texts[key] = text
        self._notify("textDocument/didOpen", {"textDocument": {
            "uri": to_uri(path), "languageId": "c", "version": 1, "text": text}})

    def change(self, path, text):
        key = norm(path)
        if key not in self.versions:
            self.open(path, text)
            return
        self.versions[key] += 1
        self.texts[key] = text
        self._notify("textDocument/didChange", {
            "textDocument": {"uri": to_uri(path), "version": self.versions[key]},
            "contentChanges": [{"text": text}]})

    def close(self, path):
        key = norm(path)
        if self.versions.pop(key, None) is not None:
            self.texts.pop(key, None)
            self._notify("textDocument/didClose", {"textDocument": self._doc(path)})

    def save(self, path):
        if norm(path) in self.versions:
            self._notify("textDocument/didSave", {"textDocument": self._doc(path)})

    def _pos(self, path, line, col):
        return {"textDocument": self._doc(path), "position": {"line": line, "character": col}}

    # features
    def completion(self, path, line, col, cb):
        def done(res, err):
            if err or not res:
                cb([])
                return
            items = res.get("items", []) if isinstance(res, dict) else res
            out = []
            for it in items:
                label = it.get("label", "").strip().lstrip("\u2022").strip()
                te = it.get("textEdit")
                edit = None
                insert = it.get("insertText") or it.get("label", "").strip()
                if te:
                    l0, c0, l1, c1 = _range(te.get("range") or te.get("replace"))
                    edit = (l0, c0, l1, c1, te.get("newText", ""))
                    insert = te.get("newText", insert)
                extra = [(*_range(e["range"]), e.get("newText", ""))
                         for e in it.get("additionalTextEdits") or []]
                doc = it.get("documentation")
                if isinstance(doc, dict):
                    doc = doc.get("value", "")
                out.append(CompletionItem(label, KINDS.get(it.get("kind"), "text"),
                                          it.get("detail", ""), insert,
                                          it.get("filterText"), it.get("sortText"), edit,
                                          extra, doc or "",
                                          snippet=it.get("insertTextFormat") == 2))
            cb(out)
        self._request("textDocument/completion", dict(self._pos(path, line, col),
                                                      context={"triggerKind": 1}), done)

    def hover(self, path, line, col, cb):
        def done(res, err):
            if err or not res:
                return
            c = res.get("contents")
            if isinstance(c, dict):
                text = c.get("value", "")
                cb(markdown_html(text) if c.get("kind") == "markdown" else
                   "<pre>" + html.escape(text) + "</pre>")
            elif isinstance(c, str):
                cb(html.escape(c))
        self._request("textDocument/hover", self._pos(path, line, col), done)

    def signature(self, path, line, col, cb):
        self._request("textDocument/signatureHelp", self._pos(path, line, col),
                      lambda res, err: cb(None if err or not res else _signature_html(res)))

    def _locations(self, res):
        if not res:
            return []
        if isinstance(res, dict):
            res = [res]
        out = []
        for loc in res:
            uri = loc.get("uri") or loc.get("targetUri")
            rng = loc.get("range") or loc.get("targetSelectionRange")
            if uri and rng:
                l0, c0, _, _ = _range(rng)
                out.append((from_uri(uri), l0, c0))
        return out

    def definition(self, path, line, col, cb):
        def done(res, err):
            locs = self._locations(res)
            if locs and all(norm(p) == norm(path) and l == line for p, l, _ in locs):
                # on the definition already: ask for the declaration
                self._request("textDocument/declaration", self._pos(path, line, col),
                              lambda r, e: cb(self._locations(r) or locs))
                return
            cb(locs)
        self._request("textDocument/definition", self._pos(path, line, col), done)

    def references(self, path, line, col, cb):
        def done(res, err):
            out = []
            for p, l, c in self._locations(res):
                out.append((p, l, c, self._line_text(p, l)))
            cb(out)
        self._request("textDocument/references", dict(self._pos(path, line, col),
                                                      context={"includeDeclaration": True}),
                      done)

    def _line_text(self, path, line):
        text = self.texts.get(norm(path))
        if text is None:
            try:
                text = open(path, encoding="utf-8", errors="replace").read()
            except OSError:
                return ""
        lines = text.split("\n")
        return lines[line].rstrip("\r") if 0 <= line < len(lines) else ""

    def _workspace_edit(self, we):
        out = {}
        for uri, edits in (we.get("changes") or {}).items():
            out.setdefault(from_uri(uri), []).extend(
                (*_range(e["range"]), e.get("newText", "")) for e in edits)
        for dc in we.get("documentChanges") or []:
            if "textDocument" in dc:
                out.setdefault(from_uri(dc["textDocument"]["uri"]), []).extend(
                    (*_range(e["range"]), e.get("newText", "")) for e in dc.get("edits", []))
        return out

    def rename(self, path, line, col, new_name, cb):
        def done(res, err):
            if err:
                cb({}, err.get("message", "rename failed"))
            elif not res:
                cb({}, "Nothing to rename here")
            else:
                cb(self._workspace_edit(res))
        self._request("textDocument/rename", dict(self._pos(path, line, col),
                                                  newName=new_name), done)

    def code_actions(self, path, rng, diags, cb):
        def done(res, err):
            out = []
            for a in res or []:
                out.append((a.get("title", "?"), a))
            cb(out)
        l0, c0, l1, c1 = rng
        self._request("textDocument/codeAction", {
            "textDocument": self._doc(path),
            "range": {"start": {"line": l0, "character": c0},
                      "end": {"line": l1, "character": c1}},
            "context": {"diagnostics": [d.raw for d in diags if d.raw]}}, done)

    def run_action(self, action):
        if action.get("edit"):
            self.apply_edit.emit(self._workspace_edit(action["edit"]))
        cmd = action.get("command")
        if isinstance(cmd, dict):
            self._request("workspace/executeCommand", {"command": cmd.get("command"),
                                                       "arguments": cmd.get("arguments", [])})
        elif isinstance(cmd, str):
            self._request("workspace/executeCommand", {"command": cmd,
                                                       "arguments": action.get("arguments",
                                                                               [])})

    def format(self, path, cb):
        def done(res, err):
            cb([(*_range(e["range"]), e.get("newText", "")) for e in res or []])
        self._request("textDocument/formatting", {
            "textDocument": self._doc(path),
            "options": {"tabSize": 4, "insertSpaces": True}}, done)

    def shutdown(self):
        if self.dead:
            return
        self.dead_soon = True
        try:
            if self.ready:
                self._send({"jsonrpc": "2.0", "id": self.next_id, "method": "shutdown"})
                self._send({"jsonrpc": "2.0", "method": "exit"})
        finally:
            self.dead = True
            if not self.proc.waitForFinished(1500):
                self.proc.kill()
                self.proc.waitForFinished(1000)


# ── built-in index (no clangd) ───────────────────────────────────────────────
class Symbol:
    __slots__ = ("name", "kind", "path", "line", "col", "detail", "is_def")

    def __init__(self, name, kind, path, line, col, detail="", is_def=True):
        self.name, self.kind, self.path, self.line, self.col = name, kind, path, line, col
        self.detail = detail
        self.is_def = is_def


FUNC_RE = re.compile(r"^(?!\s*(?:if|for|while|switch|return|else|do)\b)"
                     r"([A-Za-z_][\w \t\*]*?[\s\*])([A-Za-z_]\w*)\s*\(([^;{}()]*(?:\([^()]*\)"
                     r"[^;{}()]*)*)\)\s*(;|\{|$)", re.M)
DEFINE_RE = re.compile(r"^[ \t]*#[ \t]*define[ \t]+(\w+)(\([^)]*\))?[ \t]*(.*)$", re.M)
TYPEDEF_RE = re.compile(r"\btypedef\b[^;{]*?(?:\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\})?\s*"
                        r"\(?\s*\**\s*(\w+)\s*\)?\s*(?:\([^;]*\))?\s*;", re.S)
TAG_RE = re.compile(r"\b(struct|union|enum)\s+(\w+)\s*\{")
ENUM_BODY_RE = re.compile(r"\benum\b[^{;]*\{([^}]*)\}", re.S)
GLOBAL_RE = re.compile(r"^(?:(?:static|extern|volatile|const|unsigned|signed|register)\s+)*"
                       r"(?:struct\s+|enum\s+|union\s+)?([A-Za-z_]\w*)[\s\*]+"
                       r"([A-Za-z_]\w*)\s*(\[[^\]]*\])?\s*(?:=[^;]*)?;", re.M)
WORD_RE = re.compile(r"[A-Za-z_]\w*")


def code_mask(text):
    """Spans (start, end) of comments and string / char literals."""
    spans = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "/" and text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            spans.append((i, j))
            i = j
        elif ch == "/" and text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            spans.append((i, j))
            i = j
        elif ch in "\"'":
            j = i + 1
            while j < n and text[j] != ch and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            spans.append((i, j + 1))
            i = j + 1
        else:
            i += 1
    return spans


def _in_spans(pos, spans):
    lo, hi = 0, len(spans)
    while lo < hi:
        mid = (lo + hi) // 2
        if spans[mid][1] <= pos:
            lo = mid + 1
        else:
            hi = mid
    return lo < len(spans) and spans[lo][0] <= pos < spans[lo][1]


def _line_col(text, pos, line_starts):
    lo, hi = 0, len(line_starts)
    while lo < hi:
        mid = (lo + hi) // 2
        if line_starts[mid] <= pos:
            lo = mid + 1
        else:
            hi = mid
    line = lo - 1
    return line, pos - line_starts[line]


def _line_starts(text):
    starts = [0]
    for m in re.finditer("\n", text):
        starts.append(m.end())
    return starts


def scan_symbols(path, text):
    """Functions, macros, types, enum constants and file-scope variables of one file."""
    syms = []
    starts = _line_starts(text)
    mask = code_mask(text)
    clean = list(text)
    for a, b in mask:                       # blank out comments (keep strings for #include)
        if text.startswith("/", a):
            for k in range(a, b):
                if clean[k] != "\n":
                    clean[k] = " "
    clean = "".join(clean)

    def add(name, kind, pos, detail="", is_def=True):
        line, col = _line_col(text, pos, starts)
        syms.append(Symbol(name, kind, path, line, col, detail.strip(), is_def))

    for m in DEFINE_RE.finditer(clean):
        add(m.group(1), "macro", m.start(1), "#define " + m.group(1) + (m.group(2) or "") +
            " " + m.group(3)[:80])
    depth_at = _brace_depths(clean)
    for m in FUNC_RE.finditer(clean):
        if depth_at(m.start()) != 0:
            continue
        ret, name, params, end = m.group(1), m.group(2), m.group(3), m.group(4)
        if ret.strip() in ("", "return", "else") or name in C_KEYWORDS:
            continue
        is_def = end == "{" or (end == "" and clean[m.end():].lstrip().startswith("{"))
        sig = re.sub(r"\s+", " ", f"{ret.strip()} {name}({params.strip()})")
        add(name, "function", m.start(2), sig, is_def)
    for m in TYPEDEF_RE.finditer(clean):
        if depth_at(m.start()) == 0:
            add(m.group(1), "type", m.start(1), "typedef " + m.group(1))
    for m in TAG_RE.finditer(clean):
        add(m.group(2), "struct", m.start(2), f"{m.group(1)} {m.group(2)}")
    for m in ENUM_BODY_RE.finditer(clean):
        body_start = m.start(1)
        for em in re.finditer(r"([A-Za-z_]\w*)\s*(=\s*[^,]+)?(,|$)", m.group(1)):
            add(em.group(1), "enummember", body_start + em.start(1),
                em.group(1) + (" " + em.group(2) if em.group(2) else ""))
    for m in GLOBAL_RE.finditer(clean):
        if depth_at(m.start()) != 0 or m.group(1) in ("return", "typedef", "else", "goto"):
            continue
        add(m.group(2), "variable", m.start(2),
            re.sub(r"\s+", " ", m.group(0).split("=")[0].rstrip(";").strip()))
    return syms


def _brace_depths(text):
    """A function pos -> brace depth (code outside of all { } has depth 0)."""
    marks = []
    d = 0
    for m in re.finditer(r"[{}]", text):
        d += 1 if m.group() == "{" else -1
        marks.append((m.start(), d))
    poss = [p for p, _ in marks]

    def at(pos):
        lo, hi = 0, len(poss)
        while lo < hi:
            mid = (lo + hi) // 2
            if poss[mid] < pos:
                lo = mid + 1
            else:
                hi = mid
        return marks[lo - 1][1] if lo else 0
    return at


class IndexService(QObject):
    diagnostics = pyqtSignal(str, list)
    apply_edit = pyqtSignal(dict)
    status = pyqtSignal(str)
    failed = pyqtSignal(str)

    name = "index"

    def __init__(self, project, cfg, tc, parent=None):
        super().__init__(parent)
        self.project = project
        self.texts = {}                 # norm path -> text of open editors
        self.file_syms = {}             # norm path -> [Symbol]
        self.macros = {}                # name -> (value, path, line)
        self._scan_all()
        self._read_preprocessor(cfg, tc)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(400)
        self.timer.timeout.connect(self._rescan_dirty)
        self.dirty = set()

    # data
    def _files(self):
        return [f for f in self.project.files if os.path.splitext(f)[1] in
                proj.SOURCE_EXT + proj.HEADER_EXT]

    def _text(self, path):
        t = self.texts.get(norm(path))
        if t is not None:
            return t
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError:
            return ""

    def _scan_all(self):
        for f in self._files():
            self.file_syms[norm(f)] = scan_symbols(f, self._text(f))

    def _rescan_dirty(self):
        for key in self.dirty:
            path = next((f for f in self._files() if norm(f) == key), key)
            self.file_syms[key] = scan_symbols(path, self._text(path))
        self.dirty.clear()

    def _read_preprocessor(self, cfg, tc):
        """Every macro the sources can see (with the device's io header) and where it is
        defined, from avr-gcc -E -dD."""
        p = self.project
        try:
            argv = [proj.tool(tc, p.prefix + "gcc")] + p.compile_flags(cfg) + \
                p.device_flags(cfg, tc) + ["-E", "-dD", "-x", "c", "-"]
        except Exception:
            return
        argv = [a for a in argv if not a.startswith(("-g", "-O", "-W"))]
        src = "#include <avr/io.h>\n#include <avr/interrupt.h>\n#include <avr/pgmspace.h>\n" \
              "#include <avr/eeprom.h>\n#include <avr/sleep.h>\n#include <avr/wdt.h>\n" \
              "#include <util/delay.h>\n#include <stdint.h>\n#include <stdbool.h>\n" \
              "#include <stdlib.h>\n#include <string.h>\n#include <stdio.h>\n"
        if p.arm:
            src = "#include \"sam.h\"\n#include <stdint.h>\n#include <stdbool.h>\n" \
                  "#include <stdlib.h>\n#include <string.h>\n#include <stdio.h>\n"
        out, _ = _run(argv, src)
        cur, line = "", 0
        for raw in out.splitlines():
            m = re.match(r'# (\d+) "([^"]*)"', raw)
            if m:
                cur, line = m.group(2), int(m.group(1))
                continue
            m = re.match(r"#define (\w+)(\([^)]*\))?\s?(.*)", raw)
            if m and not cur.startswith("<"):
                self.macros[m.group(1)] = (m.group(1) + (m.group(2) or "") + " " + m.group(3),
                                           os.path.normpath(cur), line - 1)
            line += 1
        self.status.emit(f"Symbol index: {len(self.macros)} macros")

    def _all_symbols(self):
        for syms in self.file_syms.values():
            yield from syms

    def _lookup(self, name):
        return [s for s in self._all_symbols() if s.name == name]

    def _word_at(self, path, line, col):
        lines = self._text(path).split("\n")
        if not 0 <= line < len(lines):
            return ""
        t = lines[line]
        for m in WORD_RE.finditer(t):
            if m.start() <= col <= m.end():
                return m.group(0)
        return ""

    # documents
    def open(self, path, text):
        self.texts[norm(path)] = text

    def change(self, path, text):
        self.texts[norm(path)] = text
        self.dirty.add(norm(path))
        self.timer.start()

    def close(self, path):
        self.texts.pop(norm(path), None)
        self.dirty.add(norm(path))
        self.timer.start()

    def save(self, path):
        pass

    # features
    def completion(self, path, line, col, cb):
        self._rescan_dirty()
        seen = set()
        out = []

        def add(item):
            if item.label not in seen:
                seen.add(item.label)
                out.append(item)
        text = self._text(path)
        lines = text.split("\n")
        before = lines[line][:col] if 0 <= line < len(lines) else ""
        m = re.search(r'#\s*include\s*([<"])([^>"]*)$', before)
        if m:
            for item in self._include_items(path, m.group(1), m.group(2)):
                add(item)
            cb(out)
            return
        for s in self._all_symbols():
            if s.kind == "function":
                m = re.search(re.escape(s.name) + r"\s*\((.*)\)\s*$", s.detail)
                add(CompletionItem(s.name, s.kind, s.detail,
                                   call_snippet(s.name, m.group(1) if m else ""),
                                   s.name, "0" + s.name, snippet=True))
            else:
                add(CompletionItem(s.name, s.kind, s.detail, sort="0" + s.name))
        for name, (val, _, _) in self.macros.items():
            if not name.startswith("_"):
                head = val.split(" ", 1)[0]
                if head.startswith(name + "(") and head.endswith(")"):
                    add(CompletionItem(name, "macro", val[len(name):].strip()[:60],
                                       call_snippet(name, head[len(name) + 1:-1]),
                                       name, "1" + name, snippet=True))
                else:
                    add(CompletionItem(name, "macro", val[len(name):].strip()[:60],
                                       sort="1" + name))
        for kw in C_KEYWORDS:
            add(CompletionItem(kw, "keyword", sort="2" + kw))
        for w in set(WORD_RE.findall(text)):
            if len(w) > 2:
                add(CompletionItem(w, "text", sort="3" + w))
        cb(out)

    def _include_items(self, path, kind, typed):
        dirs = [os.path.dirname(path)] if kind == '"' else []
        dirs += self.project.include_dirs(self.project.config_names()[0])
        for d in set(os.path.dirname(v[1]) for v in self.macros.values() if v[1]):
            base = d
            while os.path.basename(base) in ("avr", "util", "compat", "sys"):
                base = os.path.dirname(base)
            dirs.append(base)
        sub = os.path.dirname(typed)
        items = []
        for d in dict.fromkeys(dirs):
            for f in glob.glob(os.path.join(d, sub, "*")):
                name = os.path.basename(f)
                if os.path.isdir(f):
                    items.append(CompletionItem(name + "/", "folder", "",
                                                os.path.join(sub, name).replace("\\", "/") + "/"))
                elif name.endswith(".h"):
                    items.append(CompletionItem(name, "file", "",
                                                os.path.join(sub, name).replace("\\", "/")))
        return items

    def hover(self, path, line, col, cb):
        word = self._word_at(path, line, col)
        if not word:
            return
        self._rescan_dirty()
        syms = self._lookup(word)
        if syms:
            s = next((x for x in syms if x.is_def), syms[0])
            cb(f"<span style='{CODE_FONT}'>{color_c(s.detail or s.name)}</span><br>"
               f"<span style='color:#aab2bd'>{html.escape(os.path.basename(s.path))}:"
               f"{s.line + 1}</span>")
            return
        if word in self.macros:
            val, p, l = self.macros[word]
            exp = self._expand(word)
            extra = f"= {color_c(exp)}<br>" if exp and exp != val.split(" ", 1)[-1] else ""
            define = color_c("#define " + val)
            cb(f"<span style='{CODE_FONT}'>{define}</span><br>{extra}"
               f"<span style='color:#aab2bd'>{html.escape(os.path.basename(p))}:{l + 1}</span>")

    def _expand(self, name, depth=0):
        """Value of a simple macro with the macros inside it replaced (for registers:
        _SFR_IO8(0x05) style shown as it is)."""
        if depth > 6 or name not in self.macros:
            return ""
        val = self.macros[name][0]
        if "(" in val.split(" ", 1)[0]:
            return ""
        body = val.split(" ", 1)[1] if " " in val else ""
        inner = WORD_RE.fullmatch(body.strip())
        if inner and inner.group(0) in self.macros:
            return self._expand(inner.group(0), depth + 1) or body
        return body.strip()

    def signature(self, path, line, col, cb):
        lines = self._text(path).split("\n")
        if not 0 <= line < len(lines):
            cb(None)
            return
        text = "\n".join(lines[max(0, line - 5):line]) + "\n" + lines[line][:col]
        depth, commas, i = 0, 0, len(text) - 1
        while i >= 0:
            ch = text[i]
            if ch == ")":
                depth += 1
            elif ch == "(":
                if depth == 0:
                    break
                depth -= 1
            elif ch == "," and depth == 0:
                commas += 1
            elif ch in ";{}":
                cb(None)
                return
            i -= 1
        if i < 0:
            cb(None)
            return
        m = re.search(r"([A-Za-z_]\w*)\s*$", text[:i])
        if not m:
            cb(None)
            return
        name = m.group(1)
        syms = [s for s in self._lookup(name) if s.kind == "function"]
        if syms:
            sig = syms[0].detail
        elif name in self.macros and "(" in self.macros[name][0].split(" ", 1)[0]:
            sig = self.macros[name][0].split(" ", 1)[0]
        else:
            cb(None)
            return
        m2 = re.search(r"\((.*)\)", sig)
        params = [p.strip() for p in m2.group(1).split(",")] if m2 else []
        if 0 <= commas < len(params):
            act = params[commas]
            pre = sig[:m2.start(1)]
            parts = [html.escape(p) for p in params]
            parts[commas] = f"<b><u>{html.escape(act)}</u></b>"
            cb((html.escape(pre) + ", ".join(parts) + ")", commas))
        else:
            cb((html.escape(sig), None))

    def definition(self, path, line, col, cb):
        word = self._word_at(path, line, col)
        self._rescan_dirty()
        syms = self._lookup(word)
        if syms:
            here = [s for s in syms if norm(s.path) == norm(path) and s.line == line]
            defs = [s for s in syms if s.is_def] or syms
            if here and here[0] in defs:
                defs = [s for s in syms if not s.is_def] or defs
            cb([(s.path, s.line, s.col) for s in defs])
            return
        if word in self.macros:
            _, p, l = self.macros[word]
            if p and os.path.exists(p):
                cb([(p, l, 0)])
                return
        cb([])

    def _word_hits(self, word):
        out = []
        rx = re.compile(r"\b" + re.escape(word) + r"\b")
        for f in self._files():
            text = self._text(f)
            if word not in text:
                continue
            mask = code_mask(text)
            starts = _line_starts(text)
            for m in rx.finditer(text):
                if _in_spans(m.start(), mask):
                    continue
                line, col = _line_col(text, m.start(), starts)
                out.append((f, line, col))
        return out

    def references(self, path, line, col, cb):
        word = self._word_at(path, line, col)
        if not word:
            cb([])
            return
        out = []
        cache = {}
        for f, l, c in self._word_hits(word):
            lines = cache.setdefault(f, self._text(f).split("\n"))
            out.append((f, l, c, lines[l] if l < len(lines) else ""))
        cb(out)

    def rename(self, path, line, col, new_name, cb):
        word = self._word_at(path, line, col)
        if not word:
            cb({}, "No symbol at the cursor")
            return
        if word in C_KEYWORDS or (word in self.macros and not self._lookup(word)):
            cb({}, f"{word} is not defined in the project")
            return
        if not re.fullmatch(r"[A-Za-z_]\w*", new_name):
            cb({}, f"{new_name} is not a C name")
            return
        edits = {}
        for f, l, c in self._word_hits(word):
            edits.setdefault(f, []).append((l, c, l, c + len(word), new_name))
        cb(edits)

    def code_actions(self, path, rng, diags, cb):
        cb([])

    def run_action(self, action):
        pass

    def format(self, path, cb):
        self.status.emit("Formatting needs clangd")
        cb([])

    def shutdown(self):
        pass
