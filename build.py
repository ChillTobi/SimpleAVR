#!/usr/bin/env python3
"""
build.py — Build SimpleAVR for Windows or Linux (same flags as SimpleCAD's build.py).

Usage:
    python build.py [--venv] [--exe] [--shortcut] [--platform windows|linux]

Flags:
    --venv        Create/recreate the .venv and install dependencies
    --exe         Run PyInstaller to produce a single-file executable
    --shortcut    Create a desktop shortcut/launcher with icon
    (no flags)    Creates .venv only

The AVR toolchain (avr-gcc, avr-gdb) and atprogram come with Atmel Studio 7 / Microchip
Studio and are not bundled; SimpleAVR finds them in the Studio folder or takes the paths
from its settings.
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parent
VENV = ROOT / ".venv"
ICONS = ROOT / "icons"
ENTRY = ROOT / "src" / "SimpleAVR.py"

# pip requirement -> (import name, what it is used for)
PACKAGES = {
    "pyinstaller>=6.22": ("PyInstaller", "building the executable"),
    "PyQt5>=5.15.11": ("PyQt5", "user interface"),
    "qt-modern-style>=2.0.1": ("qt_modern_style", "styling"),
    "clangd>=18": ("clangd", "code intelligence in the editor (else a built-in symbol index)"),
    "pyserial>=3.5": ("serial", "programming through an Arduino bootloader"),
    "pyusb>=1.2": ("usb", "debugWIRE with the AVR Dragon"),
    "libusb-package>=1.0": ("libusb_package", "the libusb DLL for pyusb"),
    "numpy>=1.26": ("numpy", "FtdiDebugger scope / logic analyzer"),
    "scipy>=1.11": ("scipy", "SimpleLog's scope screen (its filters)"),
    "ftd2xx>=1.3": ("ftd2xx", "FtdiDebugger through FTDI's D2XX driver"),
    "pymcuprog>=3.17": ("pymcuprog", "UPDI programming with the FtdiDebugger or an Arduino"),
}
OPTIONAL = {"clangd", "ftd2xx"}
REQUIREMENTS = list(PACKAGES)
# the scope screen comes from SimpleLog (a sibling folder); modules imported on demand
SIMPLELOG = ROOT.parent / "SimpleLog"
HIDDEN = ["simpleavr_scope", "simpleavr_ftdisim", "simpleavr_codegen_ui", "simpleavr_codegen",
          "simpleavr_codegen_samd", "simpleavr_codegen_samd_ui", "simpleavr_codegen_ssd1306",
          "simpleavr_codegen_nrf24", "simpleavr_codegen_drvlib", "simpleavr_codegen_drivers",
    "simpleavr_codegen_timebase", "simpleavr_codegen_hd44780", "simpleavr_codegen_ds18b20", "simpleavr_codegen_rtc", "simpleavr_codegen_w25q", "simpleavr_codegen_examples",
          "simpleavr_codegen_dx",
          "simpleavr_codegen_dx_data", "simpleavr_codegen_dx_ui", "simpleavr_codegen_mega",
          "simpleavr_codegen_mega_data", "simpleavr_codegen_mega_ui", "simpleavr_arduinoprog",
          "SimpleLog", "ftd2xx", "pymcuprog"]
COPY_METADATA = ["qt-modern-style"]


def detect_platform(override):
    if override:
        return override.lower()
    return "windows" if os.name == "nt" else "linux"


def venv_python(os_name):
    return VENV / ("Scripts/python.exe" if os_name == "windows" else "bin/python")


def run(*args, **kwargs):
    subprocess.run(args, check=True, **kwargs)


def create_venv(os_name):
    print(f"[venv] Creating .venv for {os_name}...")
    run(sys.executable, "-m", "venv", str(VENV))
    py = venv_python(os_name)
    run(str(py), "-m", "pip", "install", "--upgrade", "pip")
    run(str(py), "-m", "pip", "install", *REQUIREMENTS)
    check_requirements(os_name)
    print("[venv] Done.")


def check_requirements(os_name):
    py = venv_python(os_name)
    code = (
        "import importlib, importlib.metadata as md, sys\n"
        "bad = 0\n"
        "for spec, mod, why, optional in %r:\n"
        "    pkg = spec.split('>')[0].split('=')[0].split('<')[0]\n"
        "    try:\n"
        "        importlib.import_module(mod)\n"
        "        print(f'  ok   {pkg:<18} {md.version(pkg):<10} {why}')\n"
        "    except Exception as ex:\n"
        "        if optional:\n"
        "            print(f'  warn {pkg:<18} {type(ex).__name__}: {ex}')\n"
        "        else:\n"
        "            bad += 1; print(f'  FAIL {pkg:<18} {type(ex).__name__}: {ex}')\n"
        "sys.exit(1 if bad else 0)\n"
    ) % ([(spec, mod, why, mod in OPTIONAL) for spec, (mod, why) in PACKAGES.items()],)
    print("[venv] Checking the installed packages...")
    if subprocess.run([str(py), "-c", code]).returncode:
        sys.exit("[venv] A required package is missing or cannot be imported (see above).")


def build_exe(os_name):
    py = venv_python(os_name)
    sep = ";" if os_name == "windows" else ":"
    qms = next(VENV.glob("Lib/site-packages/qt_modern_style" if os_name == "windows"
                         else "lib/python*/site-packages/qt_modern_style"), None)
    cmd = [str(py), "-m", "PyInstaller", "--onefile", "--noconsole", "--name", "SimpleAVR",
           "--add-data", f"{ICONS}{sep}icons", "--icon", str(ICONS / "simpleavr.ico"), str(ENTRY)]
    check_requirements(os_name)
    for fw in sorted((ROOT / "firmware" / "arduinoprog").glob("arduinoprog_*.*")):
        cmd[-1:-1] = ["--add-data", f"{fw}{sep}firmware/arduinoprog"]
    if SIMPLELOG.is_dir():
        cmd += ["--paths", str(SIMPLELOG)]
    else:
        print(f"[exe] WARNING: {SIMPLELOG} not found: no scope screen in the executable")
    for m in HIDDEN:
        cmd += ["--hidden-import", m]
    for m in COPY_METADATA:
        cmd += ["--copy-metadata", m]
    if subprocess.run([str(py), "-c", "import clangd"]).returncode == 0:
        cmd += ["--collect-all", "clangd"]          # the clangd executable comes along
    if subprocess.run([str(py), "-c", "import libusb_package"]).returncode == 0:
        cmd += ["--collect-all", "libusb_package"]  # libusb-1.0.dll comes along
    if qms and qms.exists():
        cmd += ["--add-data", f"{qms}{sep}qt_modern_style"]
    else:
        print("[exe] WARNING: qt_modern_style not found, styles.qss may be missing")
    print(f"[exe] Building executable for {os_name}...")
    run(*cmd, cwd=str(ROOT))
    print(f"[exe] Output: {ROOT / 'dist' / 'SimpleAVR'}")


def create_shortcut_windows():
    """SimpleAVR on the Desktop and in the Start menu."""
    exe = ROOT / "dist" / "SimpleAVR.exe"
    pythonw = VENV / "Scripts" / "pythonw.exe"
    if exe.exists():
        target, args = exe, ""
    elif pythonw.exists():                  # no console window behind the program
        target, args = pythonw, f'"{ENTRY}"'
    else:
        target, args = ROOT / "run.bat", ""

    def q(text):                            # a PowerShell string without $ expansion
        return "'" + str(text).replace("'", "''") + "'"
    ps1 = ROOT / "_make_shortcut.ps1"
    ps1.write_text(
        "$ErrorActionPreference = 'Stop'\n"
        "$ws = New-Object -ComObject WScript.Shell\n"
        "foreach ($folder in 'Desktop', 'Programs') {\n"
        "  $link = Join-Path $ws.SpecialFolders.Item($folder) 'SimpleAVR.lnk'\n"
        "  $s = $ws.CreateShortcut($link)\n"
        f"  $s.TargetPath = {q(target)}\n"
        f"  $s.Arguments = {q(args)}\n"
        f"  $s.IconLocation = {q(ICONS / 'simpleavr.ico')}\n"
        f"  $s.WorkingDirectory = {q(ROOT)}\n"
        "  $s.Save()\n"
        '  Write-Output "[shortcut] Created: $link"\n'
        "}\n", encoding="utf-8-sig")       # PowerShell 5 needs the BOM for umlauts
    try:
        run("powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1))
    finally:
        ps1.unlink()


def create_shortcut_linux():
    """SimpleAVR in the application menu and, if there is one, on the Desktop."""
    entry = (
        "[Desktop Entry]\nName=SimpleAVR\nComment=IDE for AVR microcontrollers\n"
        f'Exec=bash "{ROOT / "run.sh"}" %f\nIcon={ICONS / "simpleavr.png"}\n'
        "Terminal=false\nType=Application\nCategories=Development;Electronics;\n")
    folders = [Path(os.path.expanduser("~/.local/share/applications"))]
    try:
        desktop = Path(subprocess.run(["xdg-user-dir", "DESKTOP"], capture_output=True,
                                      text=True, check=True).stdout.strip())
    except (OSError, subprocess.CalledProcessError):
        desktop = Path(os.path.expanduser("~/Desktop"))
    if desktop.is_dir() and desktop != Path.home():
        folders.append(desktop)
    for folder in folders:
        folder.mkdir(parents=True, exist_ok=True)
        link = folder / "SimpleAVR.desktop"
        link.write_text(entry)
        link.chmod(0o755)
        print(f"[shortcut] Created: {link}")


def main():
    parser = argparse.ArgumentParser(description="Build SimpleAVR")
    parser.add_argument("--venv", action="store_true", help="Create .venv and install deps")
    parser.add_argument("--exe", action="store_true", help="Build executable with PyInstaller")
    parser.add_argument("--shortcut", action="store_true", help="Create desktop and menu shortcuts")
    parser.add_argument("--platform", dest="os_name", choices=["windows", "linux"])
    args = parser.parse_args()
    os_name = detect_platform(args.os_name)
    if args.venv or not (args.venv or args.exe or args.shortcut):
        create_venv(os_name)
    if args.exe:
        build_exe(os_name)
    if args.shortcut:
        create_shortcut_windows() if os_name == "windows" else create_shortcut_linux()


if __name__ == "__main__":
    main()
