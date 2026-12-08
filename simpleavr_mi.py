"""
simpleavr_mi.py - parser for GDB/MI output lines (no Qt).

parse_line(text) -> (kind, token, cls, value)
  kind  '^' result, '*' exec async, '+' status async, '=' notify async,
        '~' console text, '@' target text, '&' log text, '(gdb)' prompt, '' other text
  token int or None
  cls   'done', 'error', 'running', 'stopped', ... (None for stream records)
  value dict of the results (records) or the decoded string (streams)
"""

import re

_TOKEN = re.compile(r"(\d*)([\^*+=])([\w-]+)")


class _Reader:
    def __init__(self, s, i=0):
        self.s = s
        self.i = i

    def peek(self):
        return self.s[self.i] if self.i < len(self.s) else ""

    def cstring(self):
        s, i = self.s, self.i + 1                     # after the opening quote
        out = []
        while i < len(s):
            ch = s[i]
            if ch == "\\" and i + 1 < len(s):
                n = s[i + 1]
                if n in "01234567":
                    j = i + 1
                    while j < len(s) and j < i + 4 and s[j] in "01234567":
                        j += 1
                    out.append(chr(int(s[i + 1:j], 8)))
                    i = j
                    continue
                out.append({"n": "\n", "t": "\t", "r": "\r", "\"": "\"", "\\": "\\",
                            "e": "\x1b", "a": "\a", "b": "\b", "f": "\f",
                            "v": "\v"}.get(n, n))
                i += 2
                continue
            if ch == "\"":
                self.i = i + 1
                return "".join(out)
            out.append(ch)
            i += 1
        self.i = i
        return "".join(out)

    def value(self):
        c = self.peek()
        if c == "\"":
            return self.cstring()
        if c == "{":
            self.i += 1
            d = {}
            while self.peek() and self.peek() != "}":
                k, v = self.result()
                d[k] = v
                if self.peek() == ",":
                    self.i += 1
            self.i += 1
            return d
        if c == "[":
            self.i += 1
            items = []
            while self.peek() and self.peek() != "]":
                if self.peek() in "\"{[":
                    items.append(self.value())
                else:
                    k, v = self.result()
                    items.append({k: v})
                if self.peek() == ",":
                    self.i += 1
            self.i += 1
            return items
        return ""

    def result(self):
        j = self.s.find("=", self.i)
        if j < 0:
            self.i = len(self.s)
            return "", ""
        key = self.s[self.i:j]
        self.i = j + 1
        return key, self.value()


def parse_results(text):
    r = _Reader(text)
    d = {}
    while r.i < len(text):
        if r.peek() == ",":
            r.i += 1
            continue
        k, v = r.result()
        if not k:
            break
        if k in d:                                    # repeated keys (e.g. frame=...)
            if not isinstance(d[k], list) or not d.get("_multi_" + k):
                d[k] = [d[k]]
                d["_multi_" + k] = True
            d[k].append(v)
        else:
            d[k] = v
    return d


def parse_line(line):
    line = line.rstrip("\r\n")
    if line.strip() == "(gdb)":
        return "(gdb)", None, None, None
    if line[:1] in ("~", "@", "&") and line[1:2] == "\"":
        return line[0], None, None, _Reader(line, 1).cstring()
    m = _TOKEN.match(line)
    if m:
        token = int(m.group(1)) if m.group(1) else None
        rest = line[m.end():]
        if rest.startswith(","):
            rest = rest[1:]
        return m.group(2), token, m.group(3), parse_results(rest)
    return "", None, None, line


def c_quote(text):
    """A string as an MI c-string argument."""
    return "\"" + text.replace("\\", "\\\\").replace("\"", "\\\"") + "\""
