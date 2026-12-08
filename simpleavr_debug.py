"""
simpleavr_debug.py - a debug session: avr-gdb (MI) on the simulator or on a GDB server.

Simulator: the ELF is loaded into simpleavr_sim.Avr, simpleavr_gdbserver.GdbServer serves
it on a free local port, and avr-gdb connects to it. GDB server: avr-gdb connects to
host:port (avarice, simavr, ...) and loads the program first when asked. AVR Dragon:
simpleavr_dragon.DwGdbServer talks debugWIRE over USB, programs the changed flash pages
itself, and avr-gdb connects to it (through the relay).

avr-gdb on Windows runs the target synchronously: while the target runs it reads no
commands, and -exec-interrupt does not reach a remote target. Pause therefore goes to the
simulator directly; commands sent meanwhile are carried out at the next stop.
"""

import os
import sys

from PyQt5.QtCore import QObject, QProcess, QTimer, pyqtSignal

import simpleavr_sim as sim
from simpleavr_gdbserver import GdbServer
from simpleavr_live import RspProxy
import simpleavr_dragon as dragon
from simpleavr_mi import parse_line, c_quote

TRACE = bool(os.environ.get("SIMPLEAVR_MI_TRACE"))     # print the MI traffic to stderr


class DebugSession(QObject):
    output = pyqtSignal(str, str)       # text, kind: console, target, log, error, cmd
    stopped = pyqtSignal(dict)          # the *stopped record
    running = pyqtSignal()
    ready = pyqtSignal()                # connected, program loaded
    ended = pyqtSignal(str)             # why
    _dw_ready = pyqtSignal(bool, str)   # from the Dragon server's thread

    def __init__(self, gdb, elf, target="sim", f_cpu=8_000_000, remote=("localhost", 4242),
                 load=False, sim_setup=None, parent=None, device=None, dragon_serial="",
                 dragon_link=None, arm=False):
        super().__init__(parent)
        self.arm = arm                  # SAM: arm-none-eabi-gdb, no data offset
        self.device = device            # simpleavr_devices.Device (simulator)
        self.gdb_path = gdb
        self.elf = elf
        self.target = target
        self.f_cpu = f_cpu
        self.remote = remote
        self.load = load
        self.sim_setup = sim_setup
        self.avr = None
        self.server = None
        self.proxy = None               # GDB server: relay for pause and sampling
        self.dragon_serial = dragon_serial
        self.dragon_link = dragon_link  # () -> link (tests: dragon.SimDragonLink)
        self.dw = None                  # dragon.DwGdbServer
        self._capturing = []            # tokens of commands whose console text is kept
        self._captured = {}
        self.proc = None
        self.state = "starting"         # starting, running, stopped, ended
        self.token = 0
        self.callbacks = {}
        self.buf = b""
        self.ignore_stop = 0            # stops caused by a pause for a breakpoint change
        self._ended = False

    # ── start / end ──────────────────────────────────────────────────────
    def start(self):
        if self.target == "sim":
            try:
                self.avr = sim.Avr(self.device, self.f_cpu)
                self.avr.load_image(sim.load_elf(self.elf))
            except (OSError, sim.SimError) as e:
                self._end(f"Simulator: {e}")
                return
            if self.sim_setup:
                self.sim_setup(self.avr)
            self.server = GdbServer(self.avr, log=lambda t: self.output.emit(t, "error"))
            self.server.start()
            where = f"127.0.0.1:{self.server.port}"
        elif self.target == "dragon":
            try:
                image = sim.load_elf(self.elf) if self.load else None
            except (OSError, sim.SimError) as e:
                self._end(f"Program: {e}")
                return
            serial = self.dragon_serial
            self._dw_ready.connect(self._dw_started)
            self.dw = dragon.DwGdbServer(
                self.device, self.dragon_link or (lambda: dragon.UsbLink(serial)), image,
                log=lambda t: self.output.emit(t, "console"), on_ready=self._dw_ready.emit)
            self.output.emit("Connecting to the AVR Dragon (debugWIRE)" +
                             (", programming the changed flash pages" if self.load else ""),
                             "console")
            self.dw.start()
            return
        else:
            # through the relay: it can stop the target (avr-gdb on Windows cannot) and
            # sample values while the program runs
            self.proxy = RspProxy(self.remote[0], int(self.remote[1]),
                                  log=lambda t: self.output.emit(t, "error"),
                                  data_offset=0 if self.arm else 0x800000)
            self.proxy.start()
            where = f"127.0.0.1:{self.proxy.port}"
        self._start_gdb(where)

    def _dw_started(self, ok, text):
        if self._ended:
            return
        if not ok:
            self._end(text)
            return
        self.proxy = RspProxy("127.0.0.1", self.dw.port,
                              log=lambda t: self.output.emit(t, "error"))
        self.proxy.start()
        self._start_gdb(f"127.0.0.1:{self.proxy.port}")

    def _start_gdb(self, where):
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self._read)
        self.proc.finished.connect(lambda *_: self._end("avr-gdb ended"))
        self.proc.errorOccurred.connect(self._proc_error)
        self.proc.start(self.gdb_path, ["-nx", "-q", "-i", "mi2", self.elf])
        self.cmd("-gdb-set confirm off")
        self.cmd("-gdb-set pagination off")
        self.cmd("-gdb-set print elements 64")
        self.cmd(f"-target-select remote {where}", self._connected)

    def _proc_error(self, err):
        if err == QProcess.FailedToStart:
            self._end(f"avr-gdb could not be started: {self.gdb_path}")

    def _connected(self, cls, v):
        if cls != "connected" and cls != "done":
            self.output.emit(f"Connection to the target failed: {v.get('msg', '')}", "error")
            self.quit()
            return
        if self.target == "remote" and self.load:
            if self.arm:                        # OpenOCD & co: stop the core first
                self.console("monitor reset halt")
            self.cmd("-target-download", lambda c, v: self._loaded(c, v))
        else:
            self.state = "stopped"
            self.ready.emit()

    def _loaded(self, cls, v):
        if cls == "error":
            self.output.emit(f"Loading the program failed: {v.get('msg', '')}", "error")
            self.quit()
            return
        self.state = "stopped"
        self.ready.emit()

    def quit(self):
        """End the session (pauses the simulator first, if it runs)."""
        if self._ended:
            return
        if self.server is not None:
            self.server.pause_request = True
        if self.proc is not None and self.proc.state() != QProcess.NotRunning:
            if self.state == "running" and self.target != "sim":
                self.proc.kill()
            else:
                self.cmd("-gdb-exit")
                QTimer.singleShot(3000, self._kill)
        else:
            self._end("Session ended")

    def _kill(self):
        if self.proc is not None and self.proc.state() != QProcess.NotRunning:
            self.proc.kill()

    def _end(self, why):
        if self._ended:
            return
        self._ended = True
        self.state = "ended"
        if self.server is not None:
            self.server.close()
        if self.proxy is not None:
            self.proxy.close()
        if self.dw is not None:
            self.dw.close()
        self.ended.emit(why)

    # ── commands ─────────────────────────────────────────────────────────
    def cmd(self, text, callback=None):
        if self._ended or self.proc is None:
            return
        self.token += 1
        if callback is not None:
            self.callbacks[self.token] = callback
        if TRACE:
            sys.stderr.write(f">> {self.token}{text}\n")
        self.proc.write(f"{self.token}{text}\n".encode("utf-8"))

    def console(self, text, callback=None):
        """A gdb command line command (the output arrives as console text)."""
        self.output.emit(text, "cmd")
        self.cmd("-interpreter-exec console " + c_quote(text), callback)

    def capture(self, text, callback):
        """A console command whose output text goes to callback(cls, text), not to the
        log."""
        self.cmd("-interpreter-exec console " + c_quote(text), None)
        tok = self.token
        self._capturing.append(tok)
        self._captured[tok] = []
        self.callbacks[tok] = lambda cls, v: callback(cls, "".join(self._captured.pop(
            tok, [])) if cls == "done" else v.get("msg", ""))

    def pause(self):
        if self.state != "running":
            return
        if self.server is not None:
            self.server.pause_request = True
        elif self.proxy is not None:
            self.proxy.interrupt()
        else:
            self.cmd("-exec-interrupt")

    def pause_for_change(self):
        """Simulator running: pause so that the following commands are carried out, and
        go on afterwards (the caller sends -exec-continue after its commands)."""
        if self.state == "running" and self.server is not None:
            self.ignore_stop += 1
            self.server.pause_request = True
            return True
        if self.state == "running" and self.proxy is not None:
            self.ignore_stop += 1
            self.proxy.interrupt()
            return True
        return False

    # ── output ───────────────────────────────────────────────────────────
    def _read(self):
        self.buf += bytes(self.proc.readAllStandardOutput())
        *lines, self.buf = self.buf.split(b"\n")
        for raw in lines:
            line = raw.decode("utf-8", errors="replace").rstrip("\r")
            if TRACE:
                sys.stderr.write(f"<< {line[:300]}\n")
            if not line:
                continue
            kind, token, cls, value = parse_line(line)
            if kind == "^":
                if token in self._capturing:
                    self._capturing.remove(token)
                cb = self.callbacks.pop(token, None) if token is not None else None
                if cls == "running":
                    self._set_running()
                if cb is not None:
                    cb(cls, value)
                elif cls == "error":
                    self.output.emit(value.get("msg", "error"), "error")
                elif cls == "exit":
                    pass
            elif kind == "*":
                if cls == "running":
                    self._set_running()
                elif cls == "stopped":
                    self.state = "stopped"
                    reason = value.get("reason", "")
                    if reason.startswith("exited"):
                        self.stopped.emit(value)
                        continue
                    if self.ignore_stop and reason == "signal-received":
                        self.ignore_stop -= 1
                        continue
                    self.stopped.emit(value)
            elif kind == "~" and self._capturing:
                self._captured.setdefault(self._capturing[0], []).append(value)
            elif kind in ("~", "@", "&"):
                text = value.rstrip("\n")
                if text.strip():
                    self.output.emit(text, {"~": "console", "@": "target", "&": "log"}[kind])
            elif kind == "":
                if value.strip():
                    self.output.emit(value, "console")

    def _set_running(self):
        if self.state != "running":
            self.state = "running"
            self.running.emit()

    # ── simulator access ─────────────────────────────────────────────────
    def sim_time(self):
        return self.avr.sim_time() if self.avr is not None else None


def norm_path(p):
    return os.path.normcase(os.path.normpath(os.path.abspath(p)))
