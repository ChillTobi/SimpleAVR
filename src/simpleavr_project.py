"""
simpleavr_project.py - Atmel Studio 7 project (.cproj / .atsln): read, change, create, and
the commands to build and program it (no Qt).

Builds like Atmel Studio's generated makefile: one object per source in <project>/<Config>,
then <Name>.elf, .hex, .eep, .lss, .map and the size. Rebuilds a source only when it or
one of the headers it includes (from the .d file avr-gcc writes) is newer than its object.
Devices the toolchain does not know (AVR Dx, newer tinyAVR) are built with the device
pack: -B <pack>/gcc/dev/<device> -isystem <pack>/include.

Changes (device, defines, files, ...) are written back into the .cproj; everything else
in the file (comments, tool settings, ASF data) stays as it is.

SAM (ARM Cortex-M) projects: Studio's ToolchainName com.Atmel.ARMGCC.C with armgcc.*
settings (read here under the same avrgcc.* names, written back as armgcc.*), built with
arm-none-eabi-gcc (Studio's ARM toolchain or Arduino's) and the device pack: -mthumb
-mcpu=..., -D__<device>__, the pack's include folder and CMSIS; startup_*.c, system_*.c and
the linker script are copied into <project>/Device_Startup as Studio does.
"""

import glob
import os
import re
import shutil
import subprocess
import uuid
import xml.etree.ElementTree as ET

import simpleavr_devices as devices

NS_URI = "http://schemas.microsoft.com/developer/msbuild/2003"
NS = "{" + NS_URI + "}"
ET.register_namespace("", NS_URI)

STUDIO_DIRS = [r"C:\Program Files (x86)\Atmel\Studio\7.0", r"C:\Program Files\Atmel\Studio\7.0",
               r"C:\Program Files (x86)\Microchip\Studio\7.0",
               r"C:\Program Files\Microchip\Studio\7.0",
               r"C:\Program Files (x86)\Atmel\Atmel Studio 6.2"]
TOOLCHAIN_SUB = r"toolchain\avr8\avr8-gnu-toolchain\bin"
ARM_TOOLCHAIN_SUB = r"toolchain\arm\arm-gnu-toolchain\bin"
ATPROGRAM_SUB = r"atbackend\atprogram.exe"

SOURCE_EXT = (".c", ".s", ".S", ".cpp", ".cc")
HEADER_EXT = (".h", ".hpp", ".inc")

# message lines of gcc / ld: file:line[:col]: error|warning|note: text
MSG_RE = re.compile(r"^(?P<file>(?:[A-Za-z]:)?[^:]+):(?P<line>\d+)(?::(?P<col>\d+))?:\s*"
                    r"(?:(?P<kind>fatal error|error|warning|note)\s*:)?")
LINK_UNDEF_RE = re.compile(r"undefined reference|multiple definition")

# Studio's texts for the option lists (value shown in Studio, flag)
OPT_LEVELS = [("None (-O0)", "-O0"), ("Optimize (-O1)", "-O1"), ("Optimize more (-O2)", "-O2"),
              ("Optimize most (-O3)", "-O3"), ("Optimize for size (-Os)", "-Os"),
              ("Optimize debugging experience (-Og)", "-Og")]
DEBUG_LEVELS = [("None", ""), ("Minimal (-g1)", "-g1"), ("Default (-g2)", "-g2"),
                ("Maximum (-g3)", "-g3")]


def find_toolchain():
    for d in STUDIO_DIRS:
        p = os.path.join(d, TOOLCHAIN_SUB)
        if os.path.exists(os.path.join(p, "avr-gcc.exe")):
            return p
    p = shutil.which("avr-gcc")
    return os.path.dirname(p) if p else ""


def _toolchain_globs():
    pf = [os.environ.get(k) for k in ("ProgramFiles", "ProgramFiles(x86)") if os.environ.get(k)]
    out = [os.path.join(d, TOOLCHAIN_SUB) for d in STUDIO_DIRS]
    for base in pf:
        out += [os.path.join(base, "Arduino", "hardware", "tools", "avr", "bin"),
                os.path.join(base, "Microchip", "xc8", "*", "avr", "bin"),
                os.path.join(base, "avr*", "bin"), os.path.join(base, "WinAVR*", "bin"),
                os.path.join(base, "Atmel", "AVR*Toolchain*", "bin")]
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        out.append(os.path.join(local, "Arduino15", "packages", "arduino", "tools", "avr-gcc",
                                "*", "bin"))
    out += [r"C:\avr*\bin", r"C:\WinAVR*\bin", r"C:\avr*\avr*\bin",
            os.path.join(os.path.expanduser("~"), "avr*", "bin")]
    return out


_VERSIONS = {}


def gcc_version(bin_dir, prefix="avr-"):
    """The version of the avr-gcc (arm-none-eabi-gcc) in a folder ('5.4.0'), '' when there
    is none."""
    key = (prefix, os.path.normcase(os.path.normpath(bin_dir or "")))
    if key in _VERSIONS:
        return _VERSIONS[key]
    gcc = os.path.join(bin_dir or "", prefix + "gcc" + (".exe" if os.name == "nt" else ""))
    ver = ""
    if bin_dir and os.path.isfile(gcc):
        try:
            r = subprocess.run([gcc, "--version"], capture_output=True, text=True, timeout=20,
                               creationflags=0x08000000 if os.name == "nt" else 0)
            m = re.search(r"\)\s*(\d+\.\d+(?:\.\d+)?)", r.stdout.splitlines()[0]) or \
                re.search(r"(\d+\.\d+\.\d+)", r.stdout)
            ver = m.group(1) if m else "?"
        except (OSError, subprocess.SubprocessError, IndexError):
            ver = ""
    _VERSIONS[key] = ver
    return ver


def toolchain_origin(bin_dir):
    """Where a toolchain comes from, for the lists."""
    p = os.path.normcase(bin_dir)
    if "microchip\\studio" in p:
        return "Microchip Studio"
    if "atmel\\studio" in p:
        return "Atmel Studio " + ("7" if "7.0" in p else "")
    if "\\xc8\\" in p:
        m = re.search(r"xc8\\(v[\d.]+)", p)
        return "MPLAB XC8 " + (m.group(1) if m else "")
    if "arduino15" in p:
        return "Arduino (" + os.path.basename(os.path.dirname(bin_dir)) + ")"
    if "arduino" in p:
        return "Arduino IDE"
    if "winavr" in p:
        return "WinAVR"
    return os.path.basename(os.path.dirname(bin_dir)) or bin_dir


def find_toolchains():
    """[(bin folder, version, origin)] of the avr-gcc installations found: the Studio ones,
    Arduino, MPLAB XC8, WinAVR, C:\\avr-gcc-*, and the one on PATH."""
    seen = set()
    out = []
    exe = "avr-gcc" + (".exe" if os.name == "nt" else "")
    cands = []
    for g in _toolchain_globs():
        cands += sorted(glob.glob(g), reverse=True)
    w = shutil.which("avr-gcc")
    if w:
        cands.append(os.path.dirname(w))
    for d in cands:
        d = os.path.normpath(d)
        key = os.path.normcase(d)
        if key in seen or not os.path.isfile(os.path.join(d, exe)):
            continue
        seen.add(key)
        ver = gcc_version(d)
        if ver:
            out.append((d, ver, toolchain_origin(d)))
    return out


def find_arm_toolchains():
    """[(bin folder, version, origin)] of the arm-none-eabi-gcc installations: Studio's ARM
    toolchain, Arduino's (newest first), the one on PATH."""
    cands = [os.path.join(d, ARM_TOOLCHAIN_SUB) for d in STUDIO_DIRS]
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        cands += sorted(glob.glob(os.path.join(local, "Arduino15", "packages", "arduino",
                                               "tools", "arm-none-eabi-gcc", "*", "bin")),
                        reverse=True)
    w = shutil.which("arm-none-eabi-gcc")
    if w:
        cands.append(os.path.dirname(w))
    out, seen = [], set()
    exe = "arm-none-eabi-gcc" + (".exe" if os.name == "nt" else "")
    for d in cands:
        d = os.path.normpath(d)
        if os.path.normcase(d) in seen or not os.path.isfile(os.path.join(d, exe)):
            continue
        seen.add(os.path.normcase(d))
        ver = gcc_version(d, "arm-none-eabi-")
        if ver:
            out.append((d, ver, toolchain_origin(d)))
    return out


def find_arm_toolchain(cpu=""):
    """The first ARM toolchain; for a core an old gcc does not know (Cortex-M23 / M33 need
    gcc 7) the newest one."""
    found = find_arm_toolchains()
    if not found:
        return ""
    if cpu in ("cortex-m23", "cortex-m33"):
        found.sort(key=lambda t: [int(x) for x in re.findall(r"\d+", t[1])], reverse=True)
    return found[0][0]


def cmsis_include():
    """CMSIS core headers (core_cm0plus.h, ...): Studio's newest CMSIS pack, else Arduino's."""
    cands = []
    repo = pack_repo_dir()
    if repo:
        for v in sorted(glob.glob(os.path.join(repo, "arm", "CMSIS", "*")),
                        key=lambda p: devices._version_key(os.path.basename(p)), reverse=True):
            cands += [os.path.join(v, "CMSIS", "Core", "Include"),
                      os.path.join(v, "CMSIS", "Include")]
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        for v in sorted(glob.glob(os.path.join(local, "Arduino15", "packages", "arduino",
                                               "tools", "CMSIS", "*")), reverse=True):
            cands += [os.path.join(v, "CMSIS", "Core", "Include"),
                      os.path.join(v, "CMSIS", "Include")]
    for c in cands:
        if os.path.isfile(os.path.join(c, "core_cm0plus.h")) or \
                os.path.isfile(os.path.join(c, "core_cm3.h")):
            return c
    return ""


def find_tool(toolchain_dir, name):
    """A tool of the toolchain, else of another installed toolchain (an avr-gdb for a
    toolchain without one), else from PATH."""
    exe = name + (".exe" if os.name == "nt" else "")
    if toolchain_dir and os.path.isfile(os.path.join(toolchain_dir, exe)):
        return os.path.join(toolchain_dir, exe)
    for d, _, _ in find_toolchains():
        if os.path.isfile(os.path.join(d, exe)):
            return os.path.join(d, exe)
    return shutil.which(name) or ""


def find_atprogram():
    for d in STUDIO_DIRS:
        p = os.path.join(d, ATPROGRAM_SUB)
        if os.path.exists(p):
            return p
    return shutil.which("atprogram") or ""


def pack_repo_dir():
    """Studio's pack folder: what $(PackRepoDir) stands for."""
    for d in STUDIO_DIRS:
        p = os.path.join(d, "packs")
        if os.path.isdir(p):
            return p
    return ""


def tool(toolchain_dir, name):
    exe = name + (".exe" if os.name == "nt" else "")
    p = os.path.join(toolchain_dir, exe) if toolchain_dir else ""
    return p if p and os.path.exists(p) else (shutil.which(name) or p or name)


def _flag_in_parens(text):
    m = re.search(r"\((-[^)]+)\)", text or "")
    return m.group(1) if m else ""


def _true(v, default=False):
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    return v.strip().lower() == "true"


def _resolve_vars(text, project_dir=""):
    """$(PackRepoDir), $(ProjectDir) and their URL-encoded forms %24(...)."""
    repo = pack_repo_dir()
    text = text.replace("%24(PackRepoDir)", repo).replace("$(PackRepoDir)", repo)
    if project_dir:
        text = text.replace("%24(ProjectDir)", project_dir + os.sep).replace(
            "$(ProjectDir)", project_dir + os.sep)
    return text


class ProjectError(Exception):
    pass


def _parse_xml(path):
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
    return ET.parse(path, parser)


class Project:
    def __init__(self, path):
        self.path = os.path.abspath(path)
        self.dir = os.path.dirname(self.path)
        self.devdb = None           # DeviceDB, set by the application (pack lookup)
        try:
            self.tree = _parse_xml(self.path)
        except (OSError, ET.ParseError) as e:
            raise ProjectError(f"cannot read {path}: {e}") from e
        self.root = self.tree.getroot()
        self.name = os.path.splitext(os.path.basename(self.path))[0]
        self.modified = False
        self._read()

    def _read(self):
        root = self.root
        tc = root.find(f"{NS}PropertyGroup/{NS}ToolchainName")
        self.arm = (tc is not None and "ARMGCC" in (tc.text or "").upper()) or \
            root.find(f".//{NS}ArmGcc") is not None
        self.prefix = "arm-none-eabi-" if self.arm else "avr-"
        self.props = {}
        self.configs = {}               # name -> {setting: value or [values]}
        self.main_group = None
        for pg in root.iter(NS + "PropertyGroup"):
            cond = pg.get("Condition", "")
            m = re.search(r"'\$\(Configuration\)'\s*==\s*'([^']+)'", cond)
            if m:
                settings = {}
                for el in pg.iter():
                    if not isinstance(el.tag, str):
                        continue
                    tag = el.tag.replace(NS, "")
                    if tag.startswith(("armgcc.", "armgcccpp.")):
                        tag = "avr" + tag[3:]               # one set of names for both
                    if not (tag.startswith("avrgcc.") or tag.startswith("avrgcccpp.")):
                        continue
                    values = [v.text or "" for v in el.iter(NS + "Value")]
                    settings[tag] = values if el.find(NS + "ListValues") is not None \
                        else (el.text or "").strip()
                self.configs[m.group(1)] = settings
            else:
                if self.main_group is None and pg.find(NS + "avrdevice") is not None:
                    self.main_group = pg
                for el in pg:
                    if not isinstance(el.tag, str):
                        continue
                    tag = el.tag.replace(NS, "")
                    if len(el) == 0:
                        self.props[tag] = (el.text or "").strip()
                tools = pg.find(".//" + NS + "InterfaceProperties")
                if tools is not None:
                    for el in tools:
                        if isinstance(el.tag, str):
                            self.props.setdefault("tool." + el.tag.replace(NS, ""),
                                                  (el.text or "").strip())
        if self.main_group is None:
            self.main_group = root.find(NS + "PropertyGroup")
        self.output_name = self.props.get("AssemblyName") or self.name
        if "$(" in self.output_name:
            self.output_name = self.name
        self.device = self.props.get("avrdevice", "")
        self.language = self.props.get("Language", "C")
        # SimpleAVR's choice C / assembler (GNU as, .S): new files, main and the code
        # generator follow it (Studio ignores the property)
        self.lang = "asm" if not self.arm and self.props.get(
            "SimpleAvrLanguage", "").lower() in ("asm", "assembler") else "c"
        self.sources = []
        self.files = []
        self.folders = []
        for item in root.iter(NS + "Compile"):
            inc = item.get("Include", "").replace("\\", os.sep)
            full = os.path.normpath(os.path.join(self.dir, inc))
            self.files.append(full)
            if os.path.splitext(inc)[1] in SOURCE_EXT:
                self.sources.append(full)
        for item in root.iter(NS + "None"):             # linker scripts, notes, ...
            inc = item.get("Include", "").replace("\\", os.sep)
            if inc:
                self.files.append(os.path.normpath(os.path.join(self.dir, inc)))
        for item in root.iter(NS + "Folder"):
            self.folders.append(item.get("Include", "").rstrip("\\/"))
        if not self.configs:
            self.configs = {"Debug": {}, "Release": {}}

    # ── settings ─────────────────────────────────────────────────────────
    def config_names(self):
        names = list(self.configs)
        names.sort(key=lambda n: (n != "Debug", n != "Release", n))
        return names

    def mmcu(self, cfg=None):
        if self.arm:
            return self.device.lower()
        dev = self.configs.get(cfg or "Debug", {}).get("avrgcc.common.Device", "")
        m = re.search(r"-mmcu=(\S+)", dev)
        return m.group(1) if m else self.device.lower()

    def device_info(self):
        """The Device of the project (from the packs), or None."""
        return self.devdb.get(self.device) if self.devdb else None

    def setting(self, cfg, key, default=""):
        return self.configs.get(cfg, {}).get(key, default)

    def symbols(self, cfg):
        return list(self.configs.get(cfg, {}).get("avrgcc.compiler.symbols.DefSymbols", []))

    def f_cpu(self, cfg):
        for s in self.symbols(cfg):
            m = re.match(r"F_CPU\s*=\s*(\d+)", s)
            if m:
                return int(m.group(1))
        dev = self.device_info()
        return 4_000_000 if dev is not None and dev.arch in ("AVR8X", "CORTEX-M4") else \
            1_000_000

    def out_dir(self, cfg):
        return os.path.join(self.dir, cfg)

    def output(self, cfg, ext):
        return os.path.join(self.out_dir(cfg), self.output_name + ext)

    def has_debug_info(self, cfg):
        s = self.configs.get(cfg, {})
        return bool(_flag_in_parens(s.get("avrgcc.compiler.optimization.DebugLevel", "")))

    def include_dirs(self, cfg):
        """Include folders of the project (absolute), without the device pack's."""
        out = []
        for inc in self.configs.get(cfg, {}).get("avrgcc.compiler.directories.IncludePaths",
                                                   []):
            if "PackRepoDir)" in inc:
                continue                            # the pack's include: see device_flags
            inc = _resolve_vars(inc, self.dir)
            if "$(" in inc or "%24(" in inc:
                continue
            out.append(os.path.normpath(os.path.join(self.out_dir(cfg), inc)))
        out.append(self.dir)
        return out

    def arm_flags(self, cfg):
        """SAM: core, device macro, the pack's headers and CMSIS."""
        dev = self.device_info()
        f = ["-mthumb", "-mcpu=" + (dev.cpu if dev is not None else "cortex-m0plus")]
        if dev is not None:
            f.append("-D" + dev.define())
        incs = []
        for inc in self.setting(cfg, "avrgcc.compiler.directories.IncludePaths", []):
            if "PackRepoDir)" in inc:
                p = os.path.normpath(_resolve_vars(inc))
                if os.path.isdir(p):
                    incs.append(p)
        have_dev = any(os.path.isfile(os.path.join(p, "sam.h")) for p in incs)
        have_cmsis = any(glob.glob(os.path.join(p, "core_cm*.h")) for p in incs)
        if not have_dev and dev is not None and dev.include_dir():
            incs.append(dev.include_dir())
        if not have_cmsis and cmsis_include():
            incs.append(cmsis_include())
        for p in incs:
            f += ["-isystem", p]
        return f

    def device_flags(self, cfg, toolchain):
        """-mmcu and, for a device the toolchain does not know, the device pack."""
        if self.arm:
            return self.arm_flags(cfg)
        mmcu = self.mmcu(cfg)
        f = ["-mmcu=" + mmcu]
        if devices.toolchain_knows(toolchain, mmcu):
            return f
        dev = self.device_info()
        if dev is not None and dev.gcc_dev_dir():
            f += ["-B", dev.gcc_dev_dir()]
            if dev.include_dir():
                f += ["-isystem", dev.include_dir()]
            return f
        # a -B / include path in the project itself (Studio: %24(PackRepoDir)\...)
        text = _resolve_vars(self.setting(cfg, "avrgcc.common.Device"))
        m = re.search(r'-B\s+"([^"]+)"|-B\s+(\S+)', text)
        if m:
            f += ["-B", m.group(1) or m.group(2)]
        for inc in self.setting(cfg, "avrgcc.compiler.directories.IncludePaths", []):
            if "PackRepoDir)" in inc:
                p = os.path.normpath(_resolve_vars(inc))
                if os.path.isdir(p):
                    f += ["-isystem", p]
        return f

    def compile_flags(self, cfg):
        s = self.configs.get(cfg, {})
        f = []
        if _true(s.get("avrgcc.compiler.general.ChangeDefaultCharTypeUnsigned")):
            f.append("-funsigned-char")
        if _true(s.get("avrgcc.compiler.general.ChangeDefaultBitFieldUnsigned")):
            f.append("-funsigned-bitfields")
        if _true(s.get("avrgcc.compiler.general.SubroutinesFunctionPrologues")):
            f.append("-mcall-prologues")
        f += ["-D" + d for d in self.symbols(cfg)]
        f += ["-I" + p for p in self.include_dirs(cfg)]
        opt = _flag_in_parens(s.get("avrgcc.compiler.optimization.level", "")) or "-O1"
        f.append(opt)
        if _true(s.get("avrgcc.compiler.optimization.PrepareFunctionsForGarbageCollection"), True):
            f += ["-ffunction-sections", "-fdata-sections"]
        if _true(s.get("avrgcc.compiler.optimization.PackStructureMembers")):
            f.append("-fpack-struct")
        if _true(s.get("avrgcc.compiler.optimization.AllocateBytesNeededForEnum")):
            f.append("-fshort-enums")
        dbg = _flag_in_parens(s.get("avrgcc.compiler.optimization.DebugLevel", ""))
        if dbg:
            f.append(dbg)
        if _true(s.get("avrgcc.compiler.warnings.AllWarnings")):
            f.append("-Wall")
        if _true(s.get("avrgcc.compiler.warnings.ExtraWarnings")):
            f.append("-Wextra")
        if _true(s.get("avrgcc.compiler.warnings.Pedantic")):
            f.append("-pedantic")
        if _true(s.get("avrgcc.compiler.warnings.WarningsAsErrors")):
            f.append("-Werror")
        other = s.get("avrgcc.compiler.miscellaneous.OtherFlags", "")
        f += other.split()
        return f

    def link_flags(self, cfg):
        s = self.configs.get(cfg, {})
        f = []
        for d in s.get("avrgcc.linker.libraries.LibrarySearchPaths", []):
            d = _resolve_vars(d, self.dir)
            if "$(" not in d and "%24(" not in d:
                f.append("-L" + os.path.normpath(os.path.join(self.out_dir(cfg), d)))
        libs = s.get("avrgcc.linker.libraries.Libraries", [])
        if libs:
            f.append("-Wl,--start-group")
            for lib in libs:
                name = lib[3:] if lib.startswith("lib") else lib
                f.append("-Wl,-l" + name)
            f.append("-Wl,--end-group")
        if _true(s.get("avrgcc.linker.optimization.GarbageCollectUnusedSections"), True):
            f.append("-Wl,--gc-sections")
        if _true(s.get("avrgcc.linker.optimization.RelaxBranches")):
            f.append("-Wl,--relax")
        other = s.get("avrgcc.linker.miscellaneous.LinkerFlags", "")
        f += other.split()
        return f

    # ── build ────────────────────────────────────────────────────────────
    def object_for(self, cfg, src):
        rel = os.path.relpath(src, self.dir)
        return os.path.join(self.out_dir(cfg), os.path.splitext(rel)[0] + ".o")

    def _deps(self, obj):
        d = os.path.splitext(obj)[0] + ".d"
        try:
            text = open(d, encoding="utf-8", errors="replace").read()
        except OSError:
            return None
        text = text.replace("\\\n", " ")
        first = text.split("\n\n", 1)[0]
        if ": " not in first:                       # "target: deps" (C:\ has no space)
            return []
        body = first.split(": ", 1)[1]
        return [p.replace("\\ ", " ") for p in re.split(r"(?<!\\)\s+", body.strip()) if p]

    def needs_compile(self, cfg, src):
        obj = self.object_for(cfg, src)
        if not os.path.exists(obj):
            return True
        t = os.path.getmtime(obj)
        deps = self._deps(obj)
        if deps is None:
            return True
        for p in [src, self.path] + deps:
            full = p if os.path.isabs(p) else os.path.join(self.out_dir(cfg), p)
            try:
                if os.path.getmtime(full) > t:
                    return True
            except OSError:
                return True
        return False

    def needs_link(self, cfg):
        elf = self.output(cfg, ".elf")
        if not os.path.exists(elf):
            return True
        t = os.path.getmtime(elf)
        return any(not os.path.exists(o) or os.path.getmtime(o) > t
                   for o in (self.object_for(cfg, s) for s in self.sources))

    def is_up_to_date(self, cfg):
        return not self.needs_link(cfg) and not any(self.needs_compile(cfg, s)
                                                    for s in self.sources)

    @staticmethod
    def _lang(src):
        return {".c": "c", ".s": "assembler-with-cpp", ".S": "assembler-with-cpp",
                ".cpp": "c++", ".cc": "c++"}.get(os.path.splitext(src)[1], "c")

    def compile_argv(self, cfg, tc, src, obj=None, dep=None):
        """avr-gcc command line for one source (also used for the code model)."""
        argv = [tool(tc, self.prefix + "gcc"), "-x", self._lang(src)] + self.compile_flags(cfg) + \
            self.device_flags(cfg, tc) + ["-c"]
        if dep:
            argv += ["-MD", "-MP", "-MF", dep, "-MT", obj]
        if obj:
            argv += ["-o", obj]
        return argv + [src]

    def build_steps(self, cfg, tc, rebuild=False):
        """[(label, argv, cwd[, stdout file])] for a build."""
        gcc = tool(tc, self.prefix + "gcc")
        out = self.out_dir(cfg)
        dflags = self.device_flags(cfg, tc)
        steps = []
        for src in self.sources:
            if not rebuild and not self.needs_compile(cfg, src):
                continue
            obj = self.object_for(cfg, src)
            os.makedirs(os.path.dirname(obj), exist_ok=True)
            dep = os.path.splitext(obj)[0] + ".d"
            steps.append((f"Compiling {os.path.relpath(src, self.dir)}",
                          self.compile_argv(cfg, tc, src, obj, dep), out))
        if steps or rebuild or self.needs_link(cfg):
            os.makedirs(out, exist_ok=True)
            objs = [self.object_for(cfg, s) for s in self.sources]
            elf = self.output(cfg, ".elf")
            steps.append((f"Linking {os.path.basename(elf)}",
                          [gcc, "-o", elf] + objs +
                          ["-Wl,-Map=" + self.output(cfg, ".map")] +
                          self.link_flags(cfg) + dflags, out))
            objcopy = tool(tc, self.prefix + "objcopy")
            steps.append(("Writing hex", [objcopy, "-O", "ihex", "-R", ".eeprom", "-R",
                                          ".fuse", "-R", ".lock", "-R", ".signature",
                                          "-R", ".user_signatures", elf,
                                          self.output(cfg, ".hex")], out))
            if self.arm:                            # bossac writes a plain image
                steps.append(("Writing bin", [objcopy, "-O", "binary", elf,
                                              self.output(cfg, ".bin")], out))
            else:
                steps.append(("Writing eep", [objcopy, "-j", ".eeprom",
                                              "--set-section-flags=.eeprom=alloc,load",
                                              "--change-section-lma", ".eeprom=0",
                                              "--no-change-warnings", "-O", "ihex", elf,
                                              self.output(cfg, ".eep")], out))
            steps.append(("Writing lss", [tool(tc, self.prefix + "objdump"), "-h", "-S", elf],
                          out, self.output(cfg, ".lss")))
        steps.append(("Size", self.size_argv(cfg, tc), out))
        return steps

    def size_argv(self, cfg, tc):
        """avr-size -C knows only the classic devices; others get the section list."""
        elf = self.output(cfg, ".elf")
        if self.arm:
            return [tool(tc, "arm-none-eabi-size"), "-A", elf]
        if devices.toolchain_knows(tc, self.mmcu(cfg)):
            return [tool(tc, "avr-size"), "-C", "--mcu=" + self.mmcu(cfg), elf]
        return [tool(tc, "avr-size"), "-A", elf]

    MAKEFILE_MARK = "# Makefile written by SimpleAVR"

    def makefile_path(self, cfg):
        return os.path.join(self.out_dir(cfg), "Makefile")

    def makefile_text(self, cfg, tc):
        """A make file with the commands of a full build of one configuration (what Studio
        keeps in <Config>/Makefile); run it in that folder."""
        out = self.out_dir(cfg)

        def rel(p):
            return os.path.relpath(p, out).replace("\\", "/").replace(" ", "\\ ")

        def cmd(argv):
            return subprocess.list2cmdline(argv)

        objs = [self.object_for(cfg, s) for s in self.sources]
        elf = self.output(cfg, ".elf")
        lines = [self.MAKEFILE_MARK + " (not by Studio); rewritten with every build.",
                 f"# {self.name}  {cfg}  {self.device}", "", ".PHONY: all clean", ""]
        exts = [".elf", ".hex", ".lss"] + ([".bin"] if self.arm else [".eep"])
        lines += ["all: " + " ".join(rel(self.output(cfg, e)) for e in exts), ""]
        for src, obj in zip(self.sources, objs):
            dep = os.path.splitext(obj)[0] + ".d"
            lines += [f"{rel(obj)}: {rel(src)}",
                      "\t" + cmd(self.compile_argv(cfg, tc, src, obj, dep)), ""]
        gcc = tool(tc, self.prefix + "gcc")
        link = [gcc, "-o", elf] + objs + ["-Wl,-Map=" + self.output(cfg, ".map")] + \
            self.link_flags(cfg) + self.device_flags(cfg, tc)
        lines += [f"{rel(elf)}: " + " ".join(rel(o) for o in objs), "\t" + cmd(link), ""]
        objcopy = tool(tc, self.prefix + "objcopy")
        lines += [f"{rel(self.output(cfg, '.hex'))}: {rel(elf)}",
                  "\t" + cmd([objcopy, "-O", "ihex", "-R", ".eeprom", "-R", ".fuse", "-R",
                             ".lock", "-R", ".signature", "-R", ".user_signatures", elf,
                             self.output(cfg, ".hex")]), ""]
        if self.arm:
            lines += [f"{rel(self.output(cfg, '.bin'))}: {rel(elf)}",
                      "\t" + cmd([objcopy, "-O", "binary", elf, self.output(cfg, ".bin")]), ""]
        else:
            lines += [f"{rel(self.output(cfg, '.eep'))}: {rel(elf)}",
                      "\t" + cmd([objcopy, "-j", ".eeprom",
                                 "--set-section-flags=.eeprom=alloc,load",
                                 "--change-section-lma", ".eeprom=0", "--no-change-warnings",
                                 "-O", "ihex", elf, self.output(cfg, ".eep")]), ""]
        lines += [f"{rel(self.output(cfg, '.lss'))}: {rel(elf)}",
                  "\t" + cmd([tool(tc, self.prefix + "objdump"), "-h", "-S", elf]) +
                  " > " + rel(self.output(cfg, ".lss")), ""]
        dead = objs + [os.path.splitext(o)[0] + ".d" for o in objs] + \
            [self.output(cfg, e) for e in (".elf", ".hex", ".eep", ".lss", ".map", ".bin")]
        lines += ["clean:", "\trm -f " + " ".join(rel(f) for f in dead), ""]
        lines += ["-include " + rel(os.path.splitext(o)[0] + ".d") for o in objs]
        return "\n".join(lines) + "\n"

    def write_makefile(self, cfg, tc):
        """Write <Config>/Makefile, but never over a make file that is not ours (Studio's)."""
        path = self.makefile_path(cfg)
        if os.path.exists(path):
            with open(path, encoding="utf-8", errors="replace") as f:
                if not f.read(200).startswith(self.MAKEFILE_MARK):
                    return
        os.makedirs(self.out_dir(cfg), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(self.makefile_text(cfg, tc))

    _LD_CACHE = {}

    def default_linker_script(self, cfg, tc):
        """The linker script avr-ld uses when the project has none ('' if unknown)."""
        if self.arm:
            return ""
        key = (tc, tuple(self.device_flags(cfg, tc)))
        if key not in Project._LD_CACHE:
            found = ""
            try:
                r = subprocess.run([tool(tc, self.prefix + "gcc")] + self.device_flags(cfg, tc) +
                                   ["-Wl,--verbose", "-nostartfiles", "-nostdlib", "-x", "c", "-",
                                    "-o", os.devnull], input="int main(void){return 0;}",
                                   capture_output=True, text=True, timeout=20)
                m = re.search(r"opened script file (.+)", r.stdout + r.stderr)
                if m and os.path.isfile(m.group(1).strip()):
                    found = os.path.normpath(m.group(1).strip())
            except (OSError, subprocess.SubprocessError):
                pass
            Project._LD_CACHE[key] = found
        return Project._LD_CACHE[key]

    def output_files(self, cfg):
        """The results of a build that exist: elf, hex, eep, lss, map, srec, bin."""
        files = [self.output(cfg, e) for e in (".elf", ".hex", ".eep", ".lss", ".map",
                                               ".srec", ".bin")]
        return [f for f in files if os.path.isfile(f)]

    def clean_files(self, cfg):
        files = [self.object_for(cfg, s) for s in self.sources]
        files += [os.path.splitext(o)[0] + ".d" for o in files]
        files += [self.output(cfg, e) for e in (".elf", ".hex", ".eep", ".lss", ".map",
                                                 ".srec", ".bin")]
        return [f for f in files if os.path.exists(f)]

    # ── programmer (atprogram) ───────────────────────────────────────────
    def tool_name(self):
        t = self.props.get("avrtool", "")
        return t.rsplit(".", 1)[-1] if t else ""

    def tool_serial(self):
        return self.props.get("avrtoolserialnumber", "")

    def tool_interface(self):
        return (self.props.get("avrtoolinterface", "") or "").lower()

    def tool_clock(self):
        c = self.props.get("avrtoolinterfaceclock") or self.props.get("tool.IspClock") or ""
        try:
            return int(c)
        except ValueError:
            return 0

    # ── changing the project ─────────────────────────────────────────────
    def _el(self, parent, tag):
        e = parent.find(NS + tag)
        if e is None:
            e = ET.SubElement(parent, NS + tag)
        return e

    def set_prop(self, name, value):
        e = self._el(self.main_group, name)
        e.text = str(value)
        self.props[name] = str(value)
        self.modified = True

    def set_lang(self, lang):
        """'c' or 'asm' (AVR only)."""
        self.set_prop("SimpleAvrLanguage", "Assembler" if lang == "asm" else "C")
        self.lang = "asm" if lang == "asm" and not self.arm else "c"

    def _config_group(self, cfg):
        for pg in self.root.iter(NS + "PropertyGroup"):
            m = re.search(r"'\$\(Configuration\)'\s*==\s*'([^']+)'", pg.get("Condition", ""))
            if m and m.group(1) == cfg:
                return pg
        pg = ET.SubElement(self.root, NS + "PropertyGroup",
                           {"Condition": f" '$(Configuration)' == '{cfg}' "})
        return pg

    def set_setting(self, cfg, key, value):
        """A compiler / linker setting of a configuration: text, bool, or a list (Studio
        ListValues). None removes it."""
        gcc = self._el(self._el(self._config_group(cfg), "ToolchainSettings"),
                       "ArmGcc" if self.arm else "AvrGcc")
        name = ("arm" + key[3:]) if self.arm and key.startswith("avrgcc") else key
        e = gcc.find(NS + name)
        if value is None:
            if e is not None:
                gcc.remove(e)
            self.configs.setdefault(cfg, {}).pop(key, None)
            self.modified = True
            return
        if e is None:
            e = ET.SubElement(gcc, NS + name)
        for c in list(e):
            e.remove(c)
        if isinstance(value, (list, tuple)):
            e.text = None
            lv = ET.SubElement(e, NS + "ListValues")
            for v in value:
                ET.SubElement(lv, NS + "Value").text = str(v)
            self.configs.setdefault(cfg, {})[key] = [str(v) for v in value]
        else:
            if isinstance(value, bool):
                value = "True" if value else "False"
            e.text = str(value)
            self.configs.setdefault(cfg, {})[key] = str(value)
        self.modified = True

    def set_device(self, dev):
        """Change the device (a simpleavr_devices.Device)."""
        if self.arm:
            return self._set_arm_device(dev)
        self.set_prop("avrdevice", dev.name)
        if dev.signature:
            self.set_prop("avrdeviceexpectedsignature", signature_text(dev))
        for cfg in self.config_names():
            self.set_setting(cfg, "avrgcc.common.Device", f"-mmcu={dev.mmcu}")
            incs = [i for i in self.setting(cfg, "avrgcc.compiler.directories.IncludePaths",
                                            []) if "PackRepoDir)" not in i]
            self.set_setting(cfg, "avrgcc.compiler.directories.IncludePaths", incs or None)
        self.device = dev.name

    def _set_arm_device(self, dev):
        """SAM: the pack include, the startup files and the linker script of the new
        device (the old ones stay in Device_Startup, out of the build)."""
        old = self.device_info()
        self.set_prop("avrdevice", dev.name)
        self.device = dev.name
        startup_dir = os.path.join(self.dir, "Device_Startup")
        # a program behind a bootloader stays there (rom ORIGIN of the old script)
        start = None
        m = re.search(r"-T\s*(\S+)", self.setting(self.config_names()[0],
                                                  "avrgcc.linker.miscellaneous.LinkerFlags"))
        if m and old is not None:
            try:
                text = open(os.path.join(startup_dir, m.group(1)), encoding="utf-8",
                            errors="replace").read()
                r = re.search(r"rom\s*\([^)]*\)\s*:\s*ORIGIN\s*=\s*(0x[0-9A-Fa-f]+)", text)
                if r and int(r.group(1), 16) != old.flash_start:
                    start = dev.flash_start + int(r.group(1), 16) - old.flash_start
            except OSError:
                pass
        copied = copy_arm_startup(dev, startup_dir, start)
        old_files = set()
        if old is not None:
            old_files = {os.path.basename(p).lower() for p in old.arm_files() if p}
        new_files = {os.path.basename(p).lower() for p in copied}
        for ig in self.root.iter(NS + "ItemGroup"):
            for item in list(ig):
                if not isinstance(item.tag, str):
                    continue
                base = os.path.basename(item.get("Include", "").replace("\\", "/")).lower()
                if base in old_files and base not in new_files:
                    ig.remove(item)
        for p in copied:
            rel = os.path.relpath(p, self.dir)
            if p.endswith(".ld"):
                self._add_none(rel)
            else:
                self.add_file(p)
        ld = [os.path.basename(p) for p in copied if p.endswith(".ld")]
        for cfg in self.config_names():
            incs = [i for i in self.setting(cfg, "avrgcc.compiler.directories.IncludePaths",
                                            []) if "PackRepoDir)" not in i]
            self.set_setting(cfg, "avrgcc.compiler.directories.IncludePaths",
                             arm_pack_includes(dev) + incs)
            flags = re.sub(r"-T\s*\S+", "", self.setting(cfg, "avrgcc.linker.miscellaneous."
                                                             "LinkerFlags")).strip()
            if ld:
                flags = (f"-T{ld[0]} " + flags).strip()
            self.set_setting(cfg, "avrgcc.linker.miscellaneous.LinkerFlags", flags or None)
        self.modified = True
        self._read()

    def _add_none(self, rel):
        rel = rel.replace("/", "\\")
        for item in self.root.iter(NS + "None"):
            if os.path.normcase(item.get("Include", "")) == os.path.normcase(rel):
                return
        ET.SubElement(self._item_group("None"), NS + "None", {"Include": rel})
        self.modified = True

    def set_tool(self, name, serial, interface, clock_hz):
        self.set_prop("avrtool", f"com.atmel.avrdbg.tool.{name}" if name else "")
        self.set_prop("avrtoolserialnumber", serial)
        self.set_prop("avrtoolinterface", interface.upper() if interface in ("isp", "jtag",
                                                                              "pdi", "tpi",
                                                                              "swd")
                      else {"updi": "UPDI", "debugwire": "debugWIRE"}.get(interface,
                                                                          interface))
        self.set_prop("avrtoolinterfaceclock", str(clock_hz))

    def _item_group(self, tag):
        for ig in self.root.iter(NS + "ItemGroup"):
            if ig.find(NS + tag) is not None:
                return ig
        return ET.SubElement(self.root, NS + "ItemGroup")

    def add_file(self, path):
        """Add a file (absolute path) to the project; returns False if it is there."""
        rel = os.path.relpath(path, self.dir).replace("/", "\\")
        for item in self.root.iter(NS + "Compile"):
            if os.path.normcase(item.get("Include", "")) == os.path.normcase(rel):
                return False
        ig = self._item_group("Compile")
        item = ET.SubElement(ig, NS + "Compile", {"Include": rel})
        ET.SubElement(item, NS + "SubType").text = "compile"
        folder = os.path.dirname(rel.replace("\\", "/"))
        have = {f.replace("\\", "/").lower() for f in self.folders}
        levels = []
        while folder and not folder.startswith(".."):
            levels.append(folder)
            folder = os.path.dirname(folder)
        for f in reversed(levels):
            if f.lower() not in have:
                ET.SubElement(self._item_group("Folder"), NS + "Folder",
                              {"Include": f.replace("/", "\\")})
        self.modified = True
        self._read()
        return True

    def remove_file(self, path):
        rel = os.path.normcase(os.path.relpath(path, self.dir).replace("/", "\\"))
        for ig in self.root.iter(NS + "ItemGroup"):
            for item in list(ig.findall(NS + "Compile")):
                if os.path.normcase(item.get("Include", "")) == rel:
                    ig.remove(item)
                    self.modified = True
        self._read()

    def rename_file(self, old, new):
        rel_old = os.path.normcase(os.path.relpath(old, self.dir).replace("/", "\\"))
        rel_new = os.path.relpath(new, self.dir).replace("/", "\\")
        for item in self.root.iter(NS + "Compile"):
            if os.path.normcase(item.get("Include", "")) == rel_old:
                item.set("Include", rel_new)
                self.modified = True
        self._read()

    def save(self):
        ET.indent(self.tree, space="  ")
        data = ET.tostring(self.root, encoding="unicode")
        with open(self.path, "w", encoding="utf-8", newline="\r\n") as f:
            f.write('<?xml version="1.0" encoding="utf-8"?>\n' + data + "\n")
        self.modified = False


# ── new project ──────────────────────────────────────────────────────────────
CPROJ_TEMPLATE = """<?xml version="1.0" encoding="utf-8"?>
<Project DefaultTargets="Build" xmlns="http://schemas.microsoft.com/developer/msbuild/2003" ToolsVersion="14.0">
  <PropertyGroup>
    <SchemaVersion>2.0</SchemaVersion>
    <ProjectVersion>7.0</ProjectVersion>
    <ToolchainName>com.Atmel.AVRGCC8.C</ToolchainName>
    <ProjectGuid>{{{guid}}}</ProjectGuid>
    <avrdevice>{device}</avrdevice>
    <avrdeviceseries>none</avrdeviceseries>
    <OutputType>Executable</OutputType>
    <Language>C</Language>
    <OutputFileName>$(MSBuildProjectName)</OutputFileName>
    <OutputFileExtension>.elf</OutputFileExtension>
    <OutputDirectory>$(MSBuildProjectDirectory)\\$(Configuration)</OutputDirectory>
    <AssemblyName>{name}</AssemblyName>
    <Name>{name}</Name>
    <RootNamespace>{name}</RootNamespace>
    <ToolchainFlavour>Native</ToolchainFlavour>
    <KeepTimersRunning>true</KeepTimersRunning>
    <OverrideVtor>false</OverrideVtor>
    <CacheFlash>true</CacheFlash>
    <ProgFlashFromRam>true</ProgFlashFromRam>
    <RamSnippetAddress>0x20000000</RamSnippetAddress>
    <UncachedRange />
    <preserveEEPROM>true</preserveEEPROM>
    <OverrideVtorValue>exception_table</OverrideVtorValue>
    <BootSegment>2</BootSegment>
    <ResetRule>0</ResetRule>
    <eraseonlaunchrule>0</eraseonlaunchrule>
    <EraseKey />
    <avrtool>{tool}</avrtool>
    <avrtoolserialnumber>{serial}</avrtoolserialnumber>
    <avrdeviceexpectedsignature>{signature}</avrdeviceexpectedsignature>
    <avrtoolinterface>{interface}</avrtoolinterface>
    <avrtoolinterfaceclock>{clock}</avrtoolinterfaceclock>
  </PropertyGroup>
{configs}
  <ItemGroup>
    <Compile Include="main.c">
      <SubType>compile</SubType>
    </Compile>
  </ItemGroup>
  <Import Project="$(AVRSTUDIO_EXE_PATH)\\\\Vs\\\\Compiler.targets" />
</Project>
"""

CONFIG_TEMPLATE = """  <PropertyGroup Condition=" '$(Configuration)' == '{cfg}' ">
    <ToolchainSettings>
      <AvrGcc>
        <avrgcc.common.Device>-mmcu={mmcu}</avrgcc.common.Device>
        <avrgcc.common.outputfiles.hex>True</avrgcc.common.outputfiles.hex>
        <avrgcc.common.outputfiles.lss>True</avrgcc.common.outputfiles.lss>
        <avrgcc.common.outputfiles.eep>True</avrgcc.common.outputfiles.eep>
        <avrgcc.common.outputfiles.srec>True</avrgcc.common.outputfiles.srec>
        <avrgcc.common.outputfiles.usersignatures>False</avrgcc.common.outputfiles.usersignatures>
        <avrgcc.compiler.general.ChangeDefaultCharTypeUnsigned>True</avrgcc.compiler.general.ChangeDefaultCharTypeUnsigned>
        <avrgcc.compiler.general.ChangeDefaultBitFieldUnsigned>True</avrgcc.compiler.general.ChangeDefaultBitFieldUnsigned>
        <avrgcc.compiler.symbols.DefSymbols>
          <ListValues>
            <Value>{define}</Value>
            <Value>F_CPU={f_cpu}UL</Value>
          </ListValues>
        </avrgcc.compiler.symbols.DefSymbols>
        <avrgcc.compiler.optimization.level>{opt}</avrgcc.compiler.optimization.level>
        <avrgcc.compiler.optimization.PackStructureMembers>True</avrgcc.compiler.optimization.PackStructureMembers>
        <avrgcc.compiler.optimization.AllocateBytesNeededForEnum>True</avrgcc.compiler.optimization.AllocateBytesNeededForEnum>
{debug}        <avrgcc.compiler.warnings.AllWarnings>True</avrgcc.compiler.warnings.AllWarnings>
        <avrgcc.compiler.miscellaneous.OtherFlags>-std=gnu99</avrgcc.compiler.miscellaneous.OtherFlags>
        <avrgcc.linker.libraries.Libraries>
          <ListValues>
            <Value>libm</Value>
          </ListValues>
        </avrgcc.linker.libraries.Libraries>
      </AvrGcc>
    </ToolchainSettings>
  </PropertyGroup>"""

ATSLN_TEMPLATE = """
Microsoft Visual Studio Solution File, Format Version 12.00
# Atmel Studio Solution File, Format Version 11.00
VisualStudioVersion = 14.0.23107.0
MinimumVisualStudioVersion = 10.0.40219.1
Project("{{54F91283-7BC4-4236-8FF9-10F437C3AD48}}") = "{name}", "{name}\\{name}.cproj", "{{{guid}}}"
EndProject
Global
\tGlobalSection(SolutionConfigurationPlatforms) = preSolution
\t\tDebug|AVR = Debug|AVR
\t\tRelease|AVR = Release|AVR
\tEndGlobalSection
\tGlobalSection(ProjectConfigurationPlatforms) = postSolution
\t\t{{{GUID}}}.Debug|AVR.ActiveCfg = Debug|AVR
\t\t{{{GUID}}}.Debug|AVR.Build.0 = Debug|AVR
\t\t{{{GUID}}}.Release|AVR.ActiveCfg = Release|AVR
\t\t{{{GUID}}}.Release|AVR.Build.0 = Release|AVR
\tEndGlobalSection
\tGlobalSection(SolutionProperties) = preSolution
\t\tHideSolutionNode = FALSE
\tEndGlobalSection
EndGlobal
"""

MAIN_TEMPLATE = """/*
 * {name}.c
 *
 * Created: {date}
 * Device:  {device}
 */

#include <avr/io.h>

int main(void)
{{
    for (;;)
    {{
    }}
}}
"""

# an Arduino board: blink its LED
MAIN_BOARD_TEMPLATE = """/*
 * {name}.c
 *
 * Created: {date}
 * Device:  {device}
 * Board:   {board} (LED: D13 = P{port}{bit})
 */

#include <avr/io.h>
#include <util/delay.h>

int main(void)
{{
{usb}    DDR{port} |= _BV(DD{port}{bit});              // the LED pin is an output

    for (;;)
    {{
        PORT{port} ^= _BV(PORT{port}{bit});       // LED on / off
        _delay_ms(500);
    }}
}}
"""
def main_asm_text(name, date, device, f_cpu, board="", led=None, usb=False):
    """main.S of a new assembler project (an Arduino board: blinks its LED)."""
    head = (f"/*\n * {name}.S\n *\n * Created: {date}\n * Device:  {device}\n" +
            (f" * Board:   {board} (LED: D13 = P{led[0]}{led[1]})\n" if board and led else "") +
            " *\n * GNU assembler with the C preprocessor (avr-gcc): the register names come "
            "from\n * <avr/io.h>. in / out / sbi / cbi take _SFR_IO_ADDR(REG), lds / sts "
            "take\n * _SFR_MEM_ADDR(REG). Functions called from C keep r2-r17, r28, r29 and "
            "r1 = 0.\n */\n\n#include <avr/io.h>\n\n        .section .text\n"
            "        .global main\nmain:\n")
    if not (board and led):
        return head + "loop:\n        rjmp    loop\n"
    port, bit = led
    loops = max(1, f_cpu // 2 // 5)           # 500 ms, 5 cycles a loop
    return head + (("        sts     _SFR_MEM_ADDR(USBCON), r1       // USB controller off "
                    "(left on by the bootloader)\n") if usb else "") + (
        f"        sbi     _SFR_IO_ADDR(DDR{port}), {bit}        // the LED pin is an output\n"
        "loop:\n"
        f"        sbi     _SFR_IO_ADDR(PIN{port}), {bit}        // LED on / off (writing PINx "
        "toggles)\n"
        "        rcall   delay_500ms\n"
        "        rjmp    loop\n\n"
        f"/* about 500 ms at {f_cpu} Hz: {loops} loops of 5 cycles */\n"
        "delay_500ms:\n"
        f"        ldi     r18, lo8({loops})\n"
        f"        ldi     r19, hi8({loops})\n"
        f"        ldi     r20, hlo8({loops})\n"
        "1:      subi    r18, 1\n"
        "        sbci    r19, 0\n"
        "        sbci    r20, 0\n"
        "        brne    1b\n"
        "        ret\n")



# ATmega32U4 boards: the bootloader leaves the USB controller running; its interrupt has
# no handler in a program without USB
MAIN_USB_OFF = """    USBCON = 0;                         // USB controller off (left on by the bootloader)

"""


ARM_CONFIG_TEMPLATE = """  <PropertyGroup Condition=" '$(Configuration)' == '{cfg}' ">
    <ToolchainSettings>
      <ArmGcc>
        <armgcc.common.outputfiles.hex>True</armgcc.common.outputfiles.hex>
        <armgcc.common.outputfiles.lss>True</armgcc.common.outputfiles.lss>
        <armgcc.common.outputfiles.eep>True</armgcc.common.outputfiles.eep>
        <armgcc.common.outputfiles.bin>True</armgcc.common.outputfiles.bin>
        <armgcc.common.outputfiles.srec>True</armgcc.common.outputfiles.srec>
        <armgcc.compiler.symbols.DefSymbols>
          <ListValues>
            <Value>{define}</Value>
            <Value>F_CPU={f_cpu}UL</Value>
          </ListValues>
        </armgcc.compiler.symbols.DefSymbols>
        <armgcc.compiler.directories.IncludePaths>
          <ListValues>
{includes}          </ListValues>
        </armgcc.compiler.directories.IncludePaths>
        <armgcc.compiler.optimization.level>{opt}</armgcc.compiler.optimization.level>
        <armgcc.compiler.optimization.PrepareFunctionsForGarbageCollection>True</armgcc.compiler.optimization.PrepareFunctionsForGarbageCollection>
{debug}        <armgcc.compiler.warnings.AllWarnings>True</armgcc.compiler.warnings.AllWarnings>
        <armgcc.compiler.miscellaneous.OtherFlags>-std=gnu99</armgcc.compiler.miscellaneous.OtherFlags>
        <armgcc.linker.libraries.Libraries>
          <ListValues>
            <Value>libm</Value>
          </ListValues>
        </armgcc.linker.libraries.Libraries>
        <armgcc.linker.libraries.LibrarySearchPaths>
          <ListValues>
            <Value>%24(ProjectDir)\\Device_Startup</Value>
          </ListValues>
        </armgcc.linker.libraries.LibrarySearchPaths>
        <armgcc.linker.optimization.GarbageCollectUnusedSections>True</armgcc.linker.optimization.GarbageCollectUnusedSections>
        <armgcc.linker.miscellaneous.LinkerFlags>-T{ld} -Wl,--entry=Reset_Handler</armgcc.linker.miscellaneous.LinkerFlags>
      </ArmGcc>
    </ToolchainSettings>
  </PropertyGroup>"""

MAIN_ARM_TEMPLATE = """/*
 * {name}.c
 *
 * Created: {date}
 * Device:  {device}
 *{note}
 */

#include "sam.h"

int main(void)
{{
    SystemInit();

    for (;;)
    {{
    }}
}}
"""


def arm_pack_includes(dev):
    """Studio-style include entries for a SAM device: the pack's include folder and CMSIS,
    as %24(PackRepoDir)\\... when they are in Studio's pack folder."""
    out = []
    repo = pack_repo_dir()
    for p in (cmsis_include(), dev.include_dir()):
        if not p:
            continue
        if repo and os.path.normcase(p).startswith(os.path.normcase(repo) + os.sep):
            p = "%24(PackRepoDir)" + p[len(repo):]
        out.append(p)
    return out


def copy_arm_startup(dev, folder, flash_start=None):
    """Copy startup_*.c, system_*.c and the flash linker script of a SAM device into
    folder (files that are there already stay). flash_start moves the program behind a
    bootloader (the rom region of the linker script). Returns the paths."""
    os.makedirs(folder, exist_ok=True)
    out = []
    todo = [s for s in dev.arm_files() if s]
    while todo:
        src = todo.pop(0)
        dst = os.path.join(folder, os.path.basename(src))
        text = open(src, encoding="utf-8", errors="replace").read()
        if not os.path.exists(dst):
            if dst.endswith(".ld") and flash_start:
                text = _move_rom(text, flash_start)
            with open(dst, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
        out.append(dst)
        if src.endswith(".ld"):                     # SAM3 / SAM4: INCLUDE sam3xa_flash.ld
            for inc in re.findall(r"^\s*INCLUDE\s+(\S+)", text, re.MULTILINE):
                p = os.path.join(os.path.dirname(src), inc)
                if os.path.isfile(p) and os.path.join(folder, inc) not in out:
                    todo.append(p)
    return out


def _move_rom(text, start):
    """rom ORIGIN = 0x0, LENGTH = n  ->  ORIGIN = start, LENGTH = n - (start - origin)."""
    def fix(m):
        origin, length = int(m.group(2), 16), int(m.group(4), 16)
        new_len = length - (start - origin)
        return f"{m.group(1)}0x{start:08X}{m.group(3)}0x{new_len:08X}"
    return re.sub(r"(rom\s*\([^)]*\)\s*:\s*ORIGIN\s*=\s*)(0x[0-9A-Fa-f]+)"
                  r"(\s*,\s*LENGTH\s*=\s*)(0x[0-9A-Fa-f]+)", fix, text, count=1)


def _arm_clock_note(dev, f_cpu):
    return (f" Clock:   F_CPU = {f_cpu} Hz is what the startup code leaves; set up the "
            "clocks (GCLK / PMC) for more.")


def signature_text(dev):
    return "0x" + "".join(f"{b:02X}" for b in dev.signature) if dev.signature else ""


def new_project(folder, name, dev, f_cpu, tool_name="", serial="", interface="",
                clock_hz=0, date="", flash_start=0, board="", led=None, lang="c"):
    """Create <folder>/<name>.atsln and <folder>/<name>/<name>.cproj with main.c (for an
    Arduino board (board, led=(port, bit)) one that blinks the LED).
    Returns the path of the .cproj."""
    pdir = os.path.join(folder, name)
    cproj = os.path.join(pdir, name + ".cproj")
    if os.path.exists(cproj):
        raise ProjectError(f"{cproj} exists already")
    if dev.is_arm:
        return _new_arm_project(folder, name, dev, f_cpu, tool_name, serial, interface,
                                clock_hz, date, flash_start)
    os.makedirs(pdir, exist_ok=True)
    guid = str(uuid.uuid4())
    configs = []
    for cfg, define, opt, debug in (
            ("Release", "NDEBUG", "Optimize for size (-Os)", ""),
            ("Debug", "DEBUG", "Optimize debugging experience (-Og)",
             "        <avrgcc.compiler.optimization.DebugLevel>Maximum (-g3)"
             "</avrgcc.compiler.optimization.DebugLevel>\n")):
        configs.append(CONFIG_TEMPLATE.format(cfg=cfg, mmcu=dev.mmcu, define=define,
                                              f_cpu=int(f_cpu), opt=opt, debug=debug))
    iface = {"updi": "UPDI", "debugwire": "debugWIRE"}.get(interface, interface.upper())
    text = CPROJ_TEMPLATE.format(
        guid=guid, device=dev.name, name=name,
        tool=f"com.atmel.avrdbg.tool.{tool_name}" if tool_name else "",
        serial=serial, signature=signature_text(dev),
        interface=iface, clock=int(clock_hz), configs="\n".join(configs))
    asm = lang == "asm"
    if asm:
        text = text.replace('<Compile Include="main.c">', '<Compile Include="main.S">')
        text = text.replace("    <Language>C</Language>\n",
                            "    <Language>C</Language>\n"
                            "    <SimpleAvrLanguage>Assembler</SimpleAvrLanguage>\n")
    with open(cproj, "w", encoding="utf-8", newline="\r\n") as f:
        f.write(text)
    sln = os.path.join(folder, name + ".atsln")
    if not os.path.exists(sln):
        with open(sln, "w", encoding="utf-8-sig", newline="\r\n") as f:
            f.write(ATSLN_TEMPLATE.format(name=name, guid=guid, GUID=guid.upper()))
    if asm:
        main = os.path.join(pdir, "main.S")
        if not os.path.exists(main):
            with open(main, "w", encoding="utf-8", newline="\n") as f:
                f.write(main_asm_text(name, date, dev.name, int(f_cpu), board, led,
                                      dev.name.upper().endswith("U4")))
        return cproj
    main = os.path.join(pdir, "main.c")
    if not os.path.exists(main):
        with open(main, "w", encoding="utf-8", newline="\n") as f:
            if board and led:
                f.write(MAIN_BOARD_TEMPLATE.format(
                    name=name, date=date, device=dev.name, board=board, port=led[0],
                    bit=led[1], usb=MAIN_USB_OFF if dev.name.upper().endswith("U4") else ""))
            else:
                f.write(MAIN_TEMPLATE.format(name=name, date=date, device=dev.name))
    return cproj


def _new_arm_project(folder, name, dev, f_cpu, tool_name, serial, interface, clock_hz,
                     date, flash_start):
    pdir = os.path.join(folder, name)
    cproj = os.path.join(pdir, name + ".cproj")
    os.makedirs(pdir, exist_ok=True)
    startup = os.path.join(pdir, "Device_Startup")
    files = copy_arm_startup(dev, startup, flash_start)
    if not any(f.endswith(".ld") for f in files) or not any("startup_" in f for f in files):
        raise ProjectError(f"The pack of the {dev.name} has no startup file or linker "
                           "script for gcc.")
    ld = [os.path.basename(f) for f in files if f.endswith(".ld")][0]
    incs = "".join(f"            <Value>{p}</Value>\n" for p in arm_pack_includes(dev))
    guid = str(uuid.uuid4())
    configs = []
    for cfg, define, opt, debug in (
            ("Release", "NDEBUG", "Optimize for size (-Os)", ""),
            ("Debug", "DEBUG", "Optimize debugging experience (-Og)",
             "        <armgcc.compiler.optimization.DebugLevel>Maximum (-g3)"
             "</armgcc.compiler.optimization.DebugLevel>\n")):
        configs.append(ARM_CONFIG_TEMPLATE.format(cfg=cfg, define=define, f_cpu=int(f_cpu),
                                                  includes=incs, opt=opt, debug=debug, ld=ld))
    text = CPROJ_TEMPLATE.format(
        guid=guid, device=dev.name, name=name,
        tool=f"com.atmel.avrdbg.tool.{tool_name}" if tool_name else "",
        serial=serial, signature="", interface=(interface or "").upper(),
        clock=int(clock_hz), configs="\n".join(configs))
    text = text.replace("<ToolchainName>com.Atmel.AVRGCC8.C</ToolchainName>",
                        "<ToolchainName>com.Atmel.ARMGCC.C</ToolchainName>")
    items = "".join(f'    <Compile Include="Device_Startup\\{os.path.basename(f)}">\n'
                    "      <SubType>compile</SubType>\n    </Compile>\n"
                    for f in files if f.endswith(".c"))
    items += "".join(f'    <None Include="Device_Startup\\{os.path.basename(f)}" />\n'
                     for f in files if f.endswith(".ld"))
    text = text.replace('    <Compile Include="main.c">', items + '    <Compile Include="main.c">')
    text = text.replace("  <ItemGroup>\n    <Compile", '  <ItemGroup>\n    <Folder Include="Device_Startup" />\n  </ItemGroup>\n  <ItemGroup>\n    <Compile', 1)
    with open(cproj, "w", encoding="utf-8", newline="\r\n") as f:
        f.write(text)
    sln = os.path.join(folder, name + ".atsln")
    if not os.path.exists(sln):
        with open(sln, "w", encoding="utf-8-sig", newline="\r\n") as f:
            f.write(ATSLN_TEMPLATE.format(name=name, guid=guid, GUID=guid.upper())
                    .replace("|AVR", "|ARM"))
    main = os.path.join(pdir, "main.c")
    if not os.path.exists(main):
        note = _arm_clock_note(dev, int(f_cpu))
        if flash_start:
            note += f"\n *          The program starts at 0x{flash_start:X}, behind the bootloader."
        with open(main, "w", encoding="utf-8", newline="\n") as f:
            f.write(MAIN_ARM_TEMPLATE.format(name=name, date=date, device=dev.name, note=note))
    return cproj


def solution_projects(path):
    """The .cproj files named in an .atsln file (those that exist), in its order."""
    try:
        text = open(path, encoding="utf-8-sig", errors="replace").read()
    except OSError:
        return []
    out = []
    for m in re.finditer(r'Project\("[^"]*"\)\s*=\s*"[^"]*",\s*"([^"]+\.cproj)"', text):
        p = os.path.normpath(os.path.join(os.path.dirname(path), m.group(1)))
        if os.path.exists(p) and p not in out:
            out.append(p)
    return out


_MAIN_C = re.compile(r"\bint\s+main\s*\(\s*(void)?\s*\)")
_MAIN_ASM = re.compile(r"^\s*\.glob(a)?l\s+main\b", re.M)


def defines_main(path):
    """The source defines main() (C) or a global main label (assembler)."""
    try:
        text = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        return False
    if os.path.splitext(path)[1] in (".S", ".s"):
        return bool(_MAIN_ASM.search(text))
    return bool(_MAIN_C.search(text))


def switch_main(prj, lang, date=""):
    """After a change of the language: the sources of the other language that define main
    leave the build (they stay on the disk), main.S / main.c comes in (an existing one is
    taken, else a new one is written). Returns (added, removed) paths; save the project."""
    asm = lang == "asm"
    new_main = os.path.join(prj.dir, "main.S" if asm else "main.c")
    removed = [p for p in prj.sources
               if (os.path.splitext(p)[1] in (".S", ".s")) != asm and defines_main(p)]
    for p in removed:
        prj.remove_file(p)
    added = []
    if not any(defines_main(p) for p in prj.sources):
        if not os.path.exists(new_main):
            with open(new_main, "w", encoding="utf-8", newline="\n") as f:
                if asm:
                    f.write(main_asm_text(prj.name, date, prj.device))
                else:
                    f.write(MAIN_TEMPLATE.format(name=prj.name, date=date,
                                                 device=prj.device))
        if prj.add_file(new_main):
            added.append(new_main)
    return added, removed


PROJECT_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\- ]*$")


def rename_project(prj, new_name, solution=None):
    """Renames a project: <new>.cproj in the same folder, its Name / AssemblyName /
    RootNamespace (the output files), its entry in the solution and SimpleAVR's file
    <name>.codegen.json. The folder and the solution keep their names. Returns the new
    path; raises ProjectError."""
    new_name = new_name.strip()
    if not PROJECT_NAME_RE.match(new_name) or new_name.endswith((".", " ")):
        raise ProjectError(f"'{new_name}' is no valid project name (letters, digits, _ - . "
                           "and spaces).")
    old_name, old_path = prj.name, prj.path
    new_path = os.path.join(prj.dir, new_name + ".cproj")
    same_file = os.path.normcase(new_path) == os.path.normcase(old_path)
    if not same_file and os.path.exists(new_path):
        raise ProjectError(f"{new_path} exists already.")
    for tag in ("AssemblyName", "Name", "RootNamespace"):
        if prj.props.get(tag) == old_name:
            prj.set_prop(tag, new_name)
    try:
        if same_file:                               # only the case changes
            os.replace(old_path, new_path)
        prj.path, prj.name = new_path, new_name
        prj.save()
        if not same_file:
            os.remove(old_path)
    except OSError as e:
        prj.path, prj.name = old_path, old_name
        raise ProjectError(f"cannot rename the project: {e}") from e
    prj.output_name = prj.props.get("AssemblyName") or new_name
    if "$(" in prj.output_name:
        prj.output_name = new_name
    old_cg = os.path.splitext(old_path)[0] + ".codegen.json"
    new_cg = os.path.splitext(new_path)[0] + ".codegen.json"
    if os.path.exists(old_cg) and not os.path.exists(new_cg):
        os.replace(old_cg, new_cg)
    if solution:
        _rename_in_solution(solution, old_path, new_path, new_name)
    return new_path


def _rename_in_solution(sln, old_path, new_path, new_name):
    """The project's line in the .atsln: its display name and its .cproj path."""
    try:
        raw = open(sln, "rb").read()
    except OSError:
        return
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig", errors="replace")
    base = os.path.dirname(sln)
    want = os.path.normcase(os.path.normpath(old_path))

    def fix(m):
        p = os.path.normcase(os.path.normpath(os.path.join(base, m.group(3))))
        if p != want:
            return m.group(0)
        rel = os.path.join(os.path.dirname(m.group(3)), new_name + ".cproj")
        return f'{m.group(1)}"{new_name}", "{rel}"'
    new = re.sub(r'(Project\("[^"]*"\)\s*=\s*)"([^"]*)",\s*"([^"]+\.cproj)"', fix, text)
    if new != text:
        with open(sln, "wb") as f:
            f.write((b"\xef\xbb\xbf" if bom else b"") + new.encode("utf-8"))


def remove_from_solution(sln, cproj):
    """Takes the project's entry (and its GUID's lines) out of the .atsln; returns the
    projects that are left in it."""
    try:
        raw = open(sln, "rb").read()
    except OSError:
        return solution_projects(sln)
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig", errors="replace")
    base = os.path.dirname(sln)
    want = os.path.normcase(os.path.normpath(cproj))
    block = re.compile(r'Project\("[^"]*"\)\s*=\s*"[^"]*",\s*"([^"]+\.cproj)",\s*"(\{[^}]+\})"'
                       r'.*?\r?\nEndProject[^\n]*\n', re.S)
    guids = []

    def drop(m):
        p = os.path.normcase(os.path.normpath(os.path.join(base, m.group(1))))
        if p != want:
            return m.group(0)
        guids.append(m.group(2))
        return ""
    new = block.sub(drop, text)
    for g in guids:
        new = "".join(ln for ln in new.splitlines(True) if g not in ln)
    if new != text:
        with open(sln, "wb") as f:
            f.write((b"\xef\xbb\xbf" if bom else b"") + new.encode("utf-8"))
    return [p for p in solution_projects(sln)
            if os.path.normcase(os.path.normpath(p)) != want]


def project_from_solution(path):
    """The first .cproj named in an .atsln file."""
    projects = solution_projects(path)
    return projects[0] if projects else None


def find_solution(cproj):
    """The .atsln next to the project or one folder up that names it, or None."""
    want = os.path.normcase(os.path.normpath(cproj))
    d = os.path.dirname(os.path.normpath(cproj))
    for folder in (d, os.path.dirname(d)):
        for sln in sorted(glob.glob(os.path.join(folder, "*.atsln"))):
            if want in (os.path.normcase(p) for p in solution_projects(sln)):
                return sln
    return None


# ── atprogram ────────────────────────────────────────────────────────────────
def atprogram_base(atprogram, tool_name, serial, interface, device, clock_hz):
    argv = [atprogram, "-t", tool_name]
    if serial:
        argv += ["-s", serial]
    argv += ["-i", interface, "-d", device]
    if clock_hz:
        argv += ["-cl", f"{clock_hz // 1000}khz" if clock_hz % 1000 == 0 else str(clock_hz)]
    return argv


def parse_message(line):
    """(file, line, col, kind) of a gcc/ld message line, or None."""
    m = MSG_RE.match(line.strip())
    if not m:
        return None
    kind = m.group("kind") or ("error" if LINK_UNDEF_RE.search(line) else "")
    if not kind:
        return None
    return m.group("file"), int(m.group("line")), int(m.group("col") or 0), kind


def parse_size(text, dev=None):
    """{'Program': (bytes, percent), 'Data': ..., 'EEPROM': ...} from avr-size -C, or from
    avr-size -A (section list) with the memory sizes of the device."""
    pct = lambda n, size: round(100.0 * n / size, 1) if size else 0.0
    sizes = {"Program": dev.flash_size, "Data": dev.sram_size,
             "EEPROM": dev.eeprom_size} if dev is not None else {}
    out = {}
    # avr-size -C; "Device: Unknown" (a toolchain without the device table) has no percent
    for m in re.finditer(r"^(Program|Data|EEPROM):\s+(\d+) bytes(?:\s*\(([\d.]+)% Full\))?",
                         text, re.MULTILINE):
        n = int(m.group(2))
        out[m.group(1)] = (n, float(m.group(3)) if m.group(3) else
                           pct(n, sizes.get(m.group(1), 0)))
    if out or dev is None:
        return out
    # avr-size -A: sum the sections by address (some linkers keep .text.* apart)
    prog = data = ee = 0
    found = False
    if getattr(dev, "is_arm", False):               # arm-none-eabi-size -A
        f0, f1 = dev.flash_start, dev.flash_start + dev.flash_size
        r0, r1 = dev.sram_start, dev.sram_start + dev.sram_size
        for m in re.finditer(r"^(\.\S+)\s+(\d+)\s+(\d+)\s*$", text, re.MULTILINE):
            name, size, addr = m.group(1), int(m.group(2)), int(m.group(3))
            if name.startswith((".comment", ".note", ".debug", ".stab", ".gnu", ".ARM.attr")):
                continue
            found = True
            if f0 <= addr < f1:
                prog += size
            elif r0 <= addr < r1:
                data += size
                if not name.startswith((".bss", ".noinit", ".stack", ".heap")):
                    prog += size                # initial values are in the flash
        if found:
            out["Program"] = (prog, pct(prog, dev.flash_size))
            out["Data"] = (data, pct(data, dev.sram_size))
        return out
    for m in re.finditer(r"^(\.\S+)\s+(\d+)\s+(\d+)\s*$", text, re.MULTILINE):
        name, size, addr = m.group(1), int(m.group(2)), int(m.group(3))
        if name.startswith((".comment", ".note", ".debug", ".stab", ".gnu", ".ARM")):
            continue
        found = True
        if addr < 0x800000:
            prog += size
        elif addr < 0x810000:
            data += size
            if not name.startswith((".bss", ".noinit")):
                prog += size                    # initial values are in the flash
        elif addr < 0x820000:
            ee += size
    if not found:
        return out
    out["Program"] = (prog, pct(prog, dev.flash_size))
    out["Data"] = (data, pct(data, dev.sram_size))
    if ee or dev.eeprom_size:
        out["EEPROM"] = (ee, pct(ee, dev.eeprom_size))
    return out


# ── fuses (any device, from the ATDF fuse description) ───────────────────────
def _field_value(dev, values, name):
    """(register, field, raw value in the field) of a fuse field by name."""
    for reg in dev.fuses:
        for f in reg.fields:
            if f.name == name and reg.offset < len(values):
                return reg, f, values[reg.offset] & f.mask
    return None, None, None


def fuse_warnings(dev, values):
    """Settings that can lock out the programmer or need outside parts, as text."""
    w = []
    if dev is None:
        return w
    classic = dev.arch != "AVR8X"
    _, f, v = _field_value(dev, values, "RSTDISBL")
    if f is not None and classic and v == 0:
        w.append("RSTDISBL is programmed: the RESET pin becomes an I/O pin and ISP no longer "
                 "works (only high-voltage programming can undo it).")
    _, f, v = _field_value(dev, values, "SPIEN")
    if f is not None and v != 0:
        w.append("SPIEN is unprogrammed: serial (ISP) programming is switched off.")
    _, f, v = _field_value(dev, values, "DWEN")
    if f is not None and v == 0:
        w.append("DWEN is programmed: debugWIRE takes over the RESET pin; ISP works only after "
                 "debugWIRE is switched off again with a debugWIRE tool.")
    _, f, v = _field_value(dev, values, "JTAGEN")
    if f is not None and v == 0 and classic:
        w.append("JTAGEN is programmed: the JTAG pins cannot be used as I/O.")
    # clock source: the caption of the selected SUT_CKSEL / CKSEL value
    for name in ("SUT_CKSEL", "CKSEL_SUT", "CKSEL"):
        _, f, v = _field_value(dev, values, name)
        if f is None:
            continue
        cap = next((c for c, val in f.values if val == v), "")
        low = cap.lower()
        if "ext. clock" in low or "external clock" in low or low.startswith("ext clock"):
            w.append(f"Clock source \"{cap}\": the chip runs only with a clock signal on "
                     "XTAL1/CLKI.")
        elif "crystal" in low or "resonator" in low or "xtal" in low:
            w.append(f"Clock source \"{cap}\": the chip runs only with a crystal or "
                     "resonator on XTAL1/XTAL2.")
        break
    _, f, v = _field_value(dev, values, "UPDIPINCFG")
    if f is not None:
        cap = next((c for c, val in f.values if val == v), "")
        if "updi" not in cap.lower():
            w.append(f"UPDIPINCFG = {cap}: the UPDI pin is no longer UPDI; programming needs "
                     "a high-voltage UPDI tool.")
    return w


def fuse_summary(dev, values):
    """One line per fuse register with the captions of its fields."""
    lines = []
    if dev is None:
        return lines
    for reg in dev.fuses:
        if reg.offset >= len(values):
            continue
        parts = []
        for f in reg.fields:
            v = values[reg.offset] & f.mask
            if f.values:
                cap = next((c for c, val in f.values if val == v), f"0x{v:X}")
                parts.append(f"{f.name} = {cap}")
            elif f.mask & (f.mask - 1) == 0:
                if dev.arch == "AVR8X":             # AVR8X fuses: 1 = on
                    parts.append(f"{f.name} {'on' if v else 'off'}")
                else:                               # classic: 0 = programmed
                    parts.append(f"{f.name} {'unprogrammed' if v else 'programmed'}")
        lines.append(f"{reg.name} 0x{values[reg.offset]:02X}: " + ", ".join(parts))
    return lines
