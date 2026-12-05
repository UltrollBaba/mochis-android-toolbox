#!/usr/bin/env bash
# Installs Mochi's Toolbox for the current user (no root needed).
#   ./install.sh              install
#   ./install.sh --uninstall  remove it again (your settings are kept)
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
bin="$HOME/.local/bin/mochis-toolbox"
desktop="$HOME/.local/share/applications/mochis-toolbox.desktop"
icon="$HOME/.local/share/icons/mochis-toolbox.png"

if [[ "${1:-}" == "--uninstall" ]]; then
    rm -f "$bin" "$desktop" "$icon"
    echo "Removed. Settings in ~/.config/mochi-toolbox were left alone."
    exit 0
fi

command -v python3 >/dev/null || { echo "python3 is required" >&2; exit 1; }
python3 -c "import PySide6" 2>/dev/null || {
    echo "PySide6 is missing. Install it with your package manager"
    echo "(Arch: pyside6, Debian/Ubuntu: python3-pyside6.qtwidgets) or: pip install --user PySide6" >&2
    exit 1
}

install -Dm755 "$here/mochis-toolbox.py" "$bin"
if [[ -f "$here/assets/icon.png" ]]; then
    install -Dm644 "$here/assets/icon.png" "$icon"
fi

mkdir -p "$(dirname "$desktop")"
cat > "$desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Mochi's Toolbox
Comment=Reboot modes, flashing and tweaks for Android phones
Exec=python3 $bin
Icon=$icon
Terminal=false
Categories=Utility;
StartupWMClass=mochis-toolbox
EOF

echo "Installed to $bin"
for t in adb fastboot; do
    command -v "$t" >/dev/null || echo "note: '$t' not found - install android-tools / android-platform-tools"
done
echo "Optional tools (only needed for some tabs): heimdall, scrcpy, edl, mtkclient, spd_dump"
