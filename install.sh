#!/usr/bin/env bash
# Installs SimpleAVR: Python environment (.venv), packages, menu and Desktop entry.
#   ./install.sh [--no-shortcut]
set -e
cd "$(dirname "$0")"

shortcut=1
for arg in "$@"; do
    case "$arg" in
        --no-shortcut) shortcut= ;;
        *) echo "usage: ./install.sh [--no-shortcut]"; exit 2 ;;
    esac
done

if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; then
    echo "[error] Python 3.9 or newer (python3) was not found."
    echo "        Debian/Ubuntu: sudo apt install python3"
    exit 1
fi
if ! python3 -c 'import venv, ensurepip' 2>/dev/null; then
    echo "[error] Python's venv module is missing."
    echo "        Debian/Ubuntu: sudo apt install python3-venv"
    exit 1
fi

python3 -u build.py --venv
chmod +x run.sh
if [ -n "$shortcut" ]; then
    python3 -u build.py --shortcut
fi

if ! command -v avr-gcc >/dev/null 2>&1; then
    echo "[note] No avr-gcc found. To build programs:"
    echo "       Debian/Ubuntu: sudo apt install gcc-avr avr-libc binutils-avr gdb-avr"
    echo "       Fedora:        sudo dnf install avr-gcc avr-libc avr-binutils avr-gdb"
fi
if ! id -nG | grep -qwE 'dialout|uucp'; then
    echo "[note] For serial ports: sudo usermod -aG dialout \"\$USER\"  (then log in again)"
fi
echo
echo "SimpleAVR is installed. Start it from the application menu or with ./run.sh"
