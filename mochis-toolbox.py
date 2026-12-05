#!/usr/bin/env python3
"""Mochi's Toolbox - a cute Qt front-end for adb, fastboot, heimdall, edl and mtkclient.

Reboot modes, device info, apps, files, logs, flashing and misc tweaks for Android phones.
Use at your own risk: flashing and erasing can brick a device. See README.md / LICENSE.
"""
import json
import math
import random
import re
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import wave
from collections import deque
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import (QObject, QPoint, QPointF, QProcess, QRect, QRectF, QRunnable,
                            QSize, Qt, QThreadPool, QTimer, QUrl, Signal, Slot)
from PySide6.QtGui import (QColor, QDesktopServices, QFont, QIcon, QPainter, QPainterPath,
                           QPen, QPixmap, QPolygonF, QRegion)
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFileDialog,
                               QGridLayout, QHBoxLayout, QInputDialog, QLabel,
                               QLineEdit, QListWidget, QMainWindow, QMenu, QMessageBox,
                               QPlainTextEdit, QPushButton, QScrollArea, QSlider, QSpinBox,
                               QSystemTrayIcon, QTabWidget, QVBoxLayout, QWidget)

try:                                  # optional: used for the meow sound
    from PySide6.QtMultimedia import QSoundEffect
except ImportError:                   # sound then falls back to the system beep
    QSoundEffect = None

CAT_ART = r""" /\_/\      /\_/\      /\_/\
( o.o )    ( ^.^ )    ( -.- )   O HAI. I CAN HAZ FLASHIN?
 > ^ <      > ^ <      > ^ <
"""

CAT_FACES = [("=^.^=", "meow"), ("(=^･ω･^=)", "mrrp"), ("(=^-ω-^=)", "purrrr"),
             ("/ᐠ｡ꞈ｡ᐟ\\", "mew"), ("(=ↀωↀ=)", "nyaa"), ("=^..^=", "prrt")]

def paw_pixmap(size=16, color="#E0668C", angle=0):
    """Draw a little paw print (one pad + four toes), so it never depends on fonts."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    s = size
    p.translate(s / 2, s / 2)
    p.rotate(angle)
    p.translate(-s / 2, -s / 2)
    p.drawEllipse(QRect(round(s * 0.26), round(s * 0.50), round(s * 0.48), round(s * 0.40)))
    for x, y, w, h in ((0.04, 0.36, 0.22, 0.28), (0.26, 0.08, 0.22, 0.30),
                       (0.52, 0.08, 0.22, 0.30), (0.74, 0.36, 0.22, 0.28)):
        p.drawEllipse(QRect(round(s * x), round(s * y), round(s * w), round(s * h)))
    p.end()
    return pm


def paw_trail(count=6, size=16, color="#E0668C"):
    """A row of paw prints that zig-zag like they're walking."""
    row = QHBoxLayout()
    row.setSpacing(6)
    for i in range(count):
        lab = QLabel()
        lab.setPixmap(paw_pixmap(size, color, 25 if i % 2 else -25))
        row.addWidget(lab)
    return row


# Path to your app icon (PNG or SVG). Leave "" for the default icon.
APP_DIR = Path(__file__).resolve().parent
ICON_CANDIDATES = [APP_DIR / "assets" / "icon.png",
                   Path.home() / ".local" / "share" / "icons" / "mochis-toolbox.png"]

SETTINGS_FILE = Path.home() / ".config" / "mochi-toolbox" / "settings.json"


def load_settings():
    try:
        data = json.loads(SETTINGS_FILE.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(data):
    try:
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS_FILE.write_text(json.dumps(data))
    except OSError:
        pass


def write_wav(path, samples, rate=22050):
    """Write float samples (-1..1) as a 16-bit mono WAV (atomically: no half-written files)."""
    tmp = Path(str(path) + ".part")
    with wave.open(str(tmp), "w") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<h", int(max(-1.0, min(1.0, s)) * 32767))
                               for s in samples))
    tmp.replace(path)


def _sweep(dur, freq, env, harm=(0.6, 0.25, 0.1), amp=0.6, rate=22050):
    """A gliding tone: freq(t, x) in Hz, env(t, x) 0..1 (t = seconds, x = 0..1 through it)."""
    n, phase, out = int(rate * dur), 0.0, []
    for i in range(n):
        t, x = i / rate, i / n
        phase += 2 * math.pi * freq(t, x) / rate
        s = sum(a * math.sin((k + 1) * phase) for k, a in enumerate(harm))
        out.append(s * env(t, x) * amp)
    return out


def _silence(dur, rate=22050):
    return [0.0] * int(rate * dur)


def _hump(t, x):                      # fade in and out
    return math.sin(math.pi * x)


def _blip(f, dur=0.06, amp=0.25):
    return _sweep(dur, lambda t, x: f, _hump, (1.0, 0.2, 0.0), amp)


def _bell(f):
    return _sweep(0.16, lambda t, x: f, lambda t, x: math.exp(-4 * x), (1.0, 0.3, 0.1), 0.35)


def _purr():
    """One second of purring; whole cycles only, so it loops without a click."""
    rng, out = random.Random(7), []
    for i in range(22050):
        t = i / 22050
        am = (0.55 + 0.45 * math.sin(2 * math.pi * 25 * t)) ** 2
        out.append((math.sin(2 * math.pi * 55 * t) + 0.5 * math.sin(2 * math.pi * 110 * t)
                    + 0.35 * rng.uniform(-1, 1)) * am * 0.35)
    return out


def _step():
    rng = random.Random(3)
    return [(rng.uniform(-1, 1) * 0.3 + 0.2 * math.sin(2 * math.pi * 90 * (i / 22050)))
            * math.exp(-60 * (i / 22050)) for i in range(int(22050 * 0.06))]


# every sound effect, made from math (no audio files needed)
SYNTH = {
    "meow": lambda: _sweep(0.45, lambda t, x: 500 + 450 * math.sin(math.pi * x) ** 1.5,
                           lambda t, x: math.sin(math.pi * x) ** 0.6),
    "mew": lambda: _sweep(0.28, lambda t, x: 750 + 350 * math.sin(math.pi * x),
                          lambda t, x: math.sin(math.pi * x) ** 0.7, amp=0.5),
    "squeak": lambda: _sweep(0.2, lambda t, x: 800 + 1500 * x,
                             lambda t, x: math.sin(math.pi * x) ** 0.5, (0.7, 0.3, 0.0), 0.5),
    "boing": lambda: _sweep(0.55, lambda t, x: (140 + 500 * math.exp(-4 * x))
                            * (1 + 0.18 * math.sin(2 * math.pi * 13 * t)),
                            lambda t, x: math.exp(-3.5 * x), (0.7, 0.3, 0.15), 0.7),
    "thump": lambda: _sweep(0.18, lambda t, x: 70 + 60 * math.exp(-9 * x),
                            lambda t, x: math.exp(-14 * x), (0.9, 0.2, 0.0), 0.9),
    "chirp": lambda: (_sweep(0.09, lambda t, x: 620 + 250 * x, _hump, (0.7, 0.2, 0.0), 0.45)
                      + _silence(0.03)
                      + _sweep(0.11, lambda t, x: 720 + 300 * x, _hump, (0.7, 0.2, 0.0), 0.45)),
    "purr": _purr,
    "step": _step,
    "pop": lambda: _sweep(0.09, lambda t, x: 350 + 700 * x, lambda t, x: math.exp(-5 * x),
                          (1.0, 0.0, 0.0), 0.5),
    "tab": lambda: _blip(880) + _blip(1175),
    "yawn": lambda: _sweep(0.9, lambda t, x: 640 - 340 * x ** 0.7,
                           lambda t, x: math.sin(math.pi * x) ** 0.8, amp=0.45),
    "snore": lambda: _sweep(0.9, lambda t, x: 170 + 25 * math.sin(math.pi * x),
                            lambda t, x: math.sin(math.pi * x) ** 1.5
                            * (0.75 + 0.25 * math.sin(2 * math.pi * 30 * t)),
                            (0.6, 0.5, 0.25), 0.3),
    "chime": lambda: _bell(1046.5) + _bell(1318.5) + _bell(1568.0),
    "oops": lambda: _sweep(0.3, lambda t, x: 330 - 120 * x,
                           lambda t, x: math.sin(math.pi * x) ** 0.6, (0.7, 0.3, 0.0), 0.4),
}


def make_lullaby(path):
    """Compose a slow music-box lullaby (C - Am - F - G, twice) that loops seamlessly."""
    rate, beat = 12000, 1.15
    bars = [(60, 64, 67), (57, 60, 64), (53, 57, 60), (55, 59, 62)] * 2
    melody = [[(0, 76), (2, 74)], [(0, 72), (2, 76)], [(0, 77), (2, 76)], [(0, 74), (2, 71)],
              [(0, 76), (2, 79)], [(0, 81), (2, 79)], [(0, 77), (2, 72)], [(0, 74), (3, 67)]]
    total = int(len(bars) * 4 * beat * rate)
    notes = {}                                   # one rendered waveform per pitch

    def note(m):
        if m not in notes:
            f = 440 * 2 ** ((m - 69) / 12)
            w = []
            for k in range(int(1.8 * rate)):
                t = k / rate
                env = min(1.0, t / 0.004) * math.exp(-t / 0.5)
                w.append(env * (math.sin(2 * math.pi * f * t)
                                + 0.35 * math.sin(4 * math.pi * f * t) * math.exp(-t / 0.25)
                                + 0.12 * math.sin(6 * math.pi * f * t) * math.exp(-t / 0.15)))
            notes[m] = w
        return notes[m]

    buf = [0.0] * total

    def add(start_beats, m, amp):
        s = int(start_beats * beat * rate)
        for k, v in enumerate(note(m)):
            buf[(s + k) % total] += v * amp      # wrap around, so the loop has no seam

    for bar, chord in enumerate(bars):
        for i, idx in enumerate((0, 1, 2, 1, 2, 1, 2, 1)):
            add(bar * 4 + i * 0.5, chord[idx], 0.5)
        for off, m in melody[bar]:
            add(bar * 4 + off, m, 0.7)
    d = int(0.38 * rate)                         # a soft echo
    out = [buf[i] + 0.3 * buf[i - d] + 0.15 * buf[i - 2 * d] for i in range(total)]
    peak = max(abs(v) for v in out) or 1.0
    write_wav(path, [v / peak * 0.8 for v in out], rate)
    return str(path)


class SoundBank:
    """Makes every sound from math, then plays it with QSoundEffect."""
    VOLUME = {"step": 0.25, "purr": 0.7, "snore": 0.6, "tab": 0.5, "pop": 0.7}   # per-sound level

    def __init__(self, parent):
        self.parent = parent
        self.dir = Path(tempfile.mkdtemp(prefix="mochi-"))
        self.effects, self.enabled = {}, True
        self.sfx_volume, self.music_volume = 0.6, 0.12
        self.music = None

    def prepare_all(self):
        """Render every effect to disk (runs in a background thread at startup)."""
        for name in SYNTH:
            self.wav(name)

    def wav(self, name):
        path = self.dir / f"{name}.wav"
        if not path.exists():
            write_wav(path, SYNTH[name]())
        return path

    def effect(self, name):
        if QSoundEffect is None:
            return None
        fx = self.effects.get(name)
        if fx is None:
            fx = QSoundEffect(self.parent)
            fx.setSource(QUrl.fromLocalFile(str(self.wav(name))))
            self.effects[name] = fx
        fx.setVolume(min(1.0, self.sfx_volume * self.VOLUME.get(name, 1.0)))
        return fx

    def play(self, name):
        if self.enabled:
            fx = self.effect(name)
            if fx is not None:
                fx.play()

    def loop(self, name, on):
        if on and self.enabled:
            fx = self.effect(name)
            if fx is not None:
                fx.setLoopCount(-2)              # QSoundEffect.Infinite
                fx.play()
        elif name in self.effects:
            self.effects[name].stop()

    def set_music_volume(self, v):
        self.music_volume = v
        if self.music is not None:
            self.music.setVolume(v)


# Only letters, digits, '_' and '.' - used to validate package/partition names
# before they are placed into a command line.
SAFE_NAME = re.compile(r"^[A-Za-z0-9_.]+$")

# Arch package that provides each tool (shown when the tool is missing)
PKG_HINT = {"adb": "android-tools", "fastboot": "android-tools", "heimdall": "heimdall",
            "lsusb": "usbutils", "edl": "bkerler's edl tool", "mtk": "mtkclient",
            "spd_dump": "spd_dump (Unisoc)"}

# Exact USB IDs of well-known flash/download modes
USB_MODES = {
    "05c6:9008": "Qualcomm EDL (9008) - use the edl tool",
    "0e8d:0003": "MediaTek BROM - use mtkclient",
    "0e8d:2000": "MediaTek Preloader - use mtkclient / SP Flash Tool",
    "0e8d:2001": "MediaTek Preloader - use mtkclient / SP Flash Tool",
    "1782:4d00": "Unisoc/Spreadtrum download mode - use spd_dump",
    "12d1:3609": "HiSilicon/Kirin USB COM boot mode (likely) - Huawei",
    "04e8:685d": "Samsung Download mode - use heimdall",
    "18d1:4ee0": "Android fastboot - use fastboot",
    "18d1:d001": "Google ADB interface (recovery/sideload, likely) - use adb",
}
# Vendor IDs: if the phone is on the bus in some other state, at least name the brand
USB_VENDORS = {"04e8": "Samsung", "18d1": "Google", "05c6": "Qualcomm", "0e8d": "MediaTek",
               "1782": "Unisoc", "12d1": "Huawei", "2717": "Xiaomi", "22b8": "Motorola",
               "2a70": "OnePlus", "0bb4": "HTC", "1004": "LG", "0fce": "Sony"}

# adb states we let you select (the rest can't be talked to at all), and what each means
USABLE_STATES = ("device", "recovery", "sideload", "rescue")
STATE_HINTS = {
    "recovery": "Recovery mode - shell and files work, some commands may not.",
    "sideload": "Sideload mode - usually only 'adb sideload' works here; some recoveries allow more.",
    "rescue": "Rescue mode - only limited adb commands work.",
    "unauthorized": "Unauthorized - accept the USB debugging prompt on the phone.",
    "offline": "Offline - unplug and replug the cable, or run 'adb kill-server'.",
    "no permissions": "No USB permission - check the udev rules / replug the phone.",
    "bootloader": "In bootloader - use the Flash tab (fastboot), not adb.",
}

# Tools the "custom command" box may run
CUSTOM_TOOLS = ["adb", "fastboot", "heimdall", "edl", "mtk", "spd_dump"]

QUICK_COMMANDS = [
    "getprop", "dumpsys battery", "dumpsys meminfo | head -40", "df -h",
    "cat /proc/cpuinfo", "pm list features", "settings list global",
    "wm size; wm density", "ps -A | head -40", "dmesg | tail -50",
    "dumpsys activity activities | grep mResumedActivity",
    "cat /proc/cmdline", "ls -la /dev/block/by-name",
]


# ---------- tool helpers (these run in worker threads, never in the UI) ----------

def need(tool):
    if not shutil.which(tool):
        raise FileNotFoundError(f"{tool} not found - install {PKG_HINT[tool]}")


def need_adb():
    need("adb")


def run(tool, *args, timeout=15):
    """Run adb/fastboot/heimdall and return (returncode, combined output)."""
    need(tool)
    p = subprocess.run([tool, *args], capture_output=True, text=True, timeout=timeout)
    return p.returncode, (p.stdout + p.stderr).strip()


def adb(*args, timeout=15):
    return run("adb", *args, timeout=timeout)


def adb_long(*args):
    """Same as adb() but with a long timeout (installs, pushes, shell commands)."""
    return adb(*args, timeout=300)


def fastboot(*args):
    return run("fastboot", *args, timeout=600)


def heimdall(*args):
    return run("heimdall", *args, timeout=900)


def run_long(tool, *args):
    """Run any supported tool with a long timeout (EDL/BROM tools wait for the device)."""
    return run(tool, *args, timeout=900)


def detect_usb():
    """Read 'lsusb' and name any phone / flash mode on the bus."""
    code, out = run("lsusb")
    found = []
    for m in re.finditer(r"ID ([0-9a-f]{4}):([0-9a-f]{4})", out):
        vid, pid = m.group(1), m.group(2)
        if f"{vid}:{pid}" in USB_MODES:
            found.append(f"{vid}:{pid}  {USB_MODES[f'{vid}:{pid}']}")
        elif vid in USB_VENDORS:
            found.append(f"{vid}:{pid}  {USB_VENDORS[vid]} device (normal/other mode)")
    return code, "\n".join(found) or "No known phone or flash mode found on USB."


def backup_folder():
    folder = Path.home() / "odin-backups"
    folder.mkdir(exist_ok=True)
    return folder


def log_folder():
    folder = Path.home() / "odin-logs"
    folder.mkdir(exist_ok=True)
    return folder


def save_logcat(serial):
    """Dump the whole logcat buffer to ~/odin-logs/logcat-<time>.txt."""
    code, out = adb_long("-s", serial, "logcat", "-d", "-v", "threadtime")
    path = log_folder() / f"logcat-{datetime.now():%Y%m%d-%H%M%S}.txt"
    path.write_text(out)
    return code, f"Saved {path} ({len(out.splitlines())} lines)"


def save_bugreport(serial):
    """Pull a full bugreport zip to ~/odin-logs (can take a few minutes)."""
    path = log_folder() / f"bugreport-{datetime.now():%Y%m%d-%H%M%S}.zip"
    code, out = adb("-s", serial, "bugreport", str(path), timeout=900)
    return code, out or f"Saved {path}"


def list_devices():
    """Return [(serial, state), ...] parsed from 'adb devices'."""
    _, out = adb("devices")
    found = []
    for line in out.splitlines():
        line = line.strip()
        if not line or line.startswith(("*", "List of devices", "adb server")):
            continue
        serial, _, rest = line.partition("\t")
        state = rest.split("(")[0].strip()           # "no permissions (...)" -> "no permissions"
        if serial and state:
            found.append((serial, state))
    return found


# One remote shell call collects everything for the info panel (read-only commands).
INFO_SCRIPT = (
    'for p in ro.product.manufacturer ro.product.model ro.build.version.release '
    'ro.build.version.security_patch ro.boot.flash.locked ro.boot.verifiedbootstate '
    'ro.boot.warranty_bit; do echo "$p=$(getprop $p)"; done; '
    'b=$(dumpsys battery 2>/dev/null | grep -m1 level | tr -dc 0-9); '
    '[ -z "$b" ] && b=$(cat /sys/class/power_supply/battery/capacity 2>/dev/null); '
    'echo "battery=$b"; '
    'echo "su=$(which su)"'
)


def get_info(serial):
    """Return (serial, header line, detail text) for a device."""
    code, out = adb("-s", serial, "shell", INFO_SCRIPT)
    if code != 0 and "ro.product" not in out:        # sideload/rescue: no shell available
        return serial, f"{serial} · limited adb mode", (
            f"Serial:  {serial}\n\nadb can see this phone but its shell is not available "
            f"in this mode.\n({out or 'no output'})")
    d = {}
    for line in out.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            d[k.strip()] = v.strip()

    locked = d.get("ro.boot.flash.locked")
    bootloader = {"1": "Locked", "0": "Unlocked"}.get(
        locked, d.get("ro.boot.verifiedbootstate") or "unknown")
    knox = {"0": "intact (0x0)", "1": "TRIPPED (0x1)"}.get(d.get("ro.boot.warranty_bit"), "n/a")
    battery = f"{d['battery']}%" if d.get("battery") else "n/a"
    root = "su binary found" if d.get("su") else "not detected"
    maker, model = d.get("ro.product.manufacturer", ""), d.get("ro.product.model", "")
    ver = d.get("ro.build.version.release", "?")

    header = f"{maker} {model} · Android {ver}".strip()
    text = "\n".join([
        f"Model:           {maker} {model}",
        f"Android:         {ver}",
        f"Security patch:  {d.get('ro.build.version.security_patch') or 'n/a'}",
        f"Battery:         {battery}",
        f"Bootloader:      {bootloader}",
        f"Knox warranty:   {knox}",
        f"Root:            {root}",
        f"Serial:          {serial}",
    ])
    return serial, header, text


def reboot(serial, args):
    """args is the adb argument list, e.g. ['reboot', 'download']."""
    code, out = adb("-s", serial, *args)
    return code, out, args


def screenshot(serial):
    """Capture the screen and save a PNG to ~/Pictures. Returns (code, message)."""
    need_adb()
    p = subprocess.run(["adb", "-s", serial, "exec-out", "screencap", "-p"],
                       capture_output=True, timeout=30)
    if p.returncode != 0 or not p.stdout.startswith(b"\x89PNG"):
        return 1, "Screenshot failed: " + p.stderr.decode(errors="replace").strip()
    folder = Path.home() / "Pictures"
    folder.mkdir(exist_ok=True)
    path = folder / f"odin-screenshot-{datetime.now():%Y%m%d-%H%M%S}.png"
    path.write_bytes(p.stdout)
    return 0, f"Screenshot saved: {path}"


def poll_probe():
    """Auto-detect probe: (adb devices or None, USB mode text, fastboot serials or None)."""
    try:
        devs = list_devices()
    except Exception:
        devs = None
    try:
        usb = detect_usb()[1]
    except Exception:
        usb = ""
    try:
        _, out = run("fastboot", "devices")
        fb = [line.split()[0] for line in out.splitlines() if "\t" in line]
    except Exception:
        fb = None
    return devs, usb, fb


def pull_apk(serial, pkg, dest):
    """Copy an installed app's APK file(s) from the phone into dest/<package>/."""
    code, out = adb("-s", serial, "shell", f"pm path {pkg}")
    paths = [l[8:].strip() for l in out.splitlines() if l.startswith("package:")]
    paths = [p for p in paths if p.startswith("/") and p.endswith(".apk")]
    if code != 0 or not paths:
        return 1, f"No APK path found for {pkg}"
    folder = Path(dest) / pkg
    folder.mkdir(exist_ok=True)
    for p in paths:
        code, out = adb_long("-s", serial, "pull", p, str(folder))
        if code != 0:
            return code, out
    return 0, f"Saved {len(paths)} APK file(s) to {folder}"


def record_screen(serial, seconds):
    """Record the phone screen for `seconds`, then pull the video to ~/Videos."""
    remote = f"/sdcard/mochi-rec-{datetime.now():%Y%m%d-%H%M%S}.mp4"
    code, out = adb("-s", serial, "shell", f"screenrecord --time-limit {int(seconds)} {remote}",
                    timeout=int(seconds) + 30)
    if code != 0:
        return code, out or "screenrecord failed"
    folder = Path.home() / "Videos"
    folder.mkdir(exist_ok=True)
    dest = folder / Path(remote).name
    code, out = adb_long("-s", serial, "pull", remote, str(dest))
    adb("-s", serial, "shell", f"rm {remote}")
    return (0, f"Saved {dest}") if code == 0 else (code, out)


# ---------- background-thread plumbing ----------

class Signals(QObject):
    done = Signal(object)    # result of the function, or the Exception it raised


class Task(QRunnable):
    """Run fn(*args) on the thread pool and emit the result via a signal."""
    def __init__(self, fn, *args):
        super().__init__()
        self.fn, self.args, self.signals = fn, args, Signals()

    @Slot()
    def run(self):
        try:
            result = self.fn(*self.args)
        except Exception as e:           # includes missing adb / timeouts
            result = e
        self.signals.done.emit(result)


class CatPet(QWidget):
    """A little cat that wanders over the window, nuzzles window edges and buttons, can be
    petted (click) and picked up (drag), and makes sounds while it does."""
    W = H = 120                       # widget size; the cat is drawn in an 84 px box inside
    CENTER = QPointF(60, 76)          # where the cat's middle sits inside the widget
    HALF_W = 32
    BLACK, WHITE, PINK = QColor("#2B2B33"), QColor("#FFFFFF"), QColor("#F4A6C6")

    def __init__(self, parent, win):
        super().__init__(parent)
        self.win = win
        self.setFixedSize(self.W, self.H)
        self.setMask(QRegion(QRect(26, 38, 68, 76), QRegion.RegionType.Ellipse))  # click-through elsewhere
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.state, self.left = "sit", 1.0
        self.facing, self.phase = 1, 0.0
        self.pos_f = QPointF(300, 300)
        self.vel = QPointF(0, 0)
        self.target, self.after = QPointF(0, 0), ("sit",)
        self.bounced = self.dragging = False
        self.press_global, self.press_local = QPoint(), QPoint()
        self.particles = []           # hearts and z's: [x, y, age, kind]
        self.step_t = self.snore_t = self.heart_t = 0.0
        self.last_t = time.monotonic()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.step)
        self.timer.start(33)

    # ---- geometry (all positions are the cat's middle, in the parent's coordinates)
    def bounds(self):
        r = self.parentWidget().rect()
        return QRectF(self.HALF_W, 44, max(1, r.width() - 2 * self.HALF_W),
                      max(1, r.height() - 44 - 40))

    def center(self):
        return self.pos_f + self.CENTER

    def set_center(self, c):
        b = self.bounds()
        c = QPointF(min(max(c.x(), b.left()), b.right()), min(max(c.y(), b.top()), b.bottom()))
        self.pos_f = c - self.CENTER
        self.move(round(self.pos_f.x()), round(self.pos_f.y()))

    # ---- state machine
    def set_state(self, state, dur=0.0):
        if self.state == "pet" and state != "pet":
            self.win.sfx.loop("purr", False)
        self.state, self.left, self.step_t = state, dur, 0.0
        if state == "pet":
            self.win.sfx.loop("purr", True)

    def go(self, target, after):
        b = self.bounds()                              # a target outside the allowed area could
        self.target = QPointF(min(max(target.x(), b.left()), b.right()),   # never be reached
                              min(max(target.y(), b.top()), b.bottom()))
        self.after = after
        self.set_state("walk")

    def choose_next(self):
        r = random.random()
        if r < 0.30:
            self.go_wander()
        elif r < 0.72 and self.go_button():
            pass
        elif r < 0.88:
            self.go_edge()
        else:
            self.set_state("sleep", random.uniform(7, 11))
            self.win.sfx.play("yawn")

    def go_wander(self):
        b, c = self.bounds(), self.center()          # a short stroll, not across the whole window
        self.go(QPointF(min(max(c.x() + random.uniform(-300, 300), b.left()), b.right()),
                        min(max(c.y() + random.uniform(-200, 200), b.top()), b.bottom())),
                ("sit",))

    def go_edge(self):
        b, left = self.bounds(), random.random() < 0.5
        self.go(QPointF(b.left() if left else b.right(), random.uniform(b.top(), b.bottom())),
                ("nuzzle", -1 if left else 1))       # faces the wall it rubs against

    def go_button(self):
        parent, rects = self.parentWidget(), []
        for b in parent.findChildren(QPushButton):
            if not b.isVisible() or b.width() < 40:
                continue
            vr = b.visibleRegion().boundingRect()      # only the part you can actually see
            if vr.width() < 40 or vr.height() < 14:
                continue
            tl = b.mapTo(parent, vr.topLeft())
            rects.append(QRectF(tl.x(), tl.y(), vr.width(), vr.height()))
        if not rects:
            return False
        r, bd = random.choice(rects), self.bounds()
        if random.random() < 0.7:                      # try the button's side first
            side = random.choice((-1, 1))              # -1: stand on its left side
            for _ in range(2):
                x = r.left() - self.HALF_W + 6 if side < 0 else r.right() + self.HALF_W - 6
                if bd.left() - 6 <= x <= bd.right() + 6:
                    self.go(QPointF(x, r.center().y()), ("nuzzle", -side))   # face the button
                    return True
                side = -side
        # no room beside it (wide buttons): stand on top of it and rub against it there
        x = random.uniform(r.left() + 20, max(r.left() + 21, r.right() - 20))
        after = ("nuzzle", random.choice((-1, 1))) if random.random() < 0.8 else ("sit",)
        self.go(QPointF(x, r.top() - 32), after)
        return True

    def come_to(self, widget):
        """Called when you click the cat button: the cat trots over to it."""
        if self.dragging or not self.isVisible():
            return
        tl = widget.mapTo(self.parentWidget(), QPoint(0, 0))
        self.go(QPointF(tl.x() - self.HALF_W + 6, tl.y() + widget.height() / 2), ("nuzzle", 1))

    def spawn(self, kind):
        self.particles.append([random.uniform(46, 76), 44.0, 0.0, kind])

    def step(self):
        now = time.monotonic()
        dt, self.last_t = min(now - self.last_t, 0.1), now
        if not self.isVisible():
            return
        self.phase += dt * 6
        for p in self.particles:
            p[2] += dt
        self.particles = [p for p in self.particles if p[2] < 1.6]
        getattr(self, "do_" + self.state)(dt)
        if not self.dragging and self.state != "fall":
            self.set_center(self.center())             # stay inside if the window shrank
        self.update()

    def do_sit(self, dt):
        self.left -= dt
        if self.left <= 0:
            self.choose_next()

    def do_walk(self, dt):
        c = self.center()
        dx, dy = self.target.x() - c.x(), self.target.y() - c.y()
        dist, stride = math.hypot(dx, dy), 110 * dt
        if abs(dx) > 2:
            self.facing = 1 if dx > 0 else -1
        self.step_t += dt
        if self.step_t > 0.4:
            self.step_t = 0.0
            self.win.sfx.play("step")
        if dist > stride:
            self.set_center(QPointF(c.x() + dx / dist * stride, c.y() + dy / dist * stride))
            return
        self.set_center(self.target)                   # arrived
        if self.after[0] == "nuzzle":
            self.facing = self.after[1]
            self.set_state("nuzzle", 2.6)
            self.win.sfx.play("chirp")
        else:
            self.set_state("sit", random.uniform(2, 4))

    def do_nuzzle(self, dt):
        self.left -= dt
        self.heart_t += dt
        if self.heart_t > 0.7:
            self.heart_t = 0.0
            self.spawn("heart")
        if self.left <= 0:
            self.set_state("sit", random.uniform(1.5, 3))

    def do_sleep(self, dt):
        self.left -= dt
        self.snore_t += dt
        if self.snore_t > 3.4:
            self.snore_t = 0.0
            self.spawn("z")
            self.win.sfx.play("snore")
        if self.left <= 0:
            self.win.sfx.play("yawn")
            self.set_state("sit", 2.0)

    def do_pet(self, dt):
        self.left -= dt
        self.heart_t += dt
        if self.heart_t > 0.22:
            self.heart_t = 0.0
            self.spawn("heart")
        if self.left <= 0:
            self.set_state("sit", 2.5)

    def do_held(self, dt):
        pass                                           # follows the mouse

    def do_fall(self, dt):
        self.vel.setY(self.vel.y() + 1500 * dt)
        c, floor = self.center(), self.bounds().bottom()
        ny = c.y() + self.vel.y() * dt
        if ny >= floor:
            ny = floor
            self.win.sfx.play("thump")
            if not self.bounced and self.vel.y() > 260:        # one little bounce
                self.vel.setY(-self.vel.y() * 0.32)
                self.bounced = True
                self.win.sfx.play("boing")
            else:
                self.set_center(QPointF(c.x(), ny))
                self.set_state("sit", 2.0)
                if random.random() < 0.5:
                    self.win.sfx.play("mew")
                return
        self.set_center(QPointF(c.x(), ny))

    # ---- mouse: click = pet, drag = pick up, double click = jump
    def mousePressEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        self.press_global = e.globalPosition().toPoint()
        self.press_local = e.position().toPoint()
        self.dragging = False
        self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, e):
        if not (e.buttons() & Qt.MouseButton.LeftButton):
            return
        gp = e.globalPosition().toPoint()
        if not self.dragging and (gp - self.press_global).manhattanLength() > 8:
            self.dragging = True                       # picked up!
            self.set_state("held")
            self.win.sfx.play("squeak")
        if self.dragging:
            pp = self.parentWidget().mapFromGlobal(gp)
            self.set_center(QPointF(pp.x() - self.press_local.x(), pp.y() - self.press_local.y())
                            + self.CENTER)

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        if self.dragging:                              # let go: drop to the floor
            self.dragging, self.bounced, self.vel = False, False, QPointF(0, 0)
            self.set_state("fall")
        else:
            self.set_state("pet", 2.8)                 # a pat
            self.win.sfx.play("mew")
            for _ in range(3):
                self.spawn("heart")
            self.win.status("purrrr...")

    def mouseDoubleClickEvent(self, e):
        self.win.sfx.play("meow")
        self.vel, self.bounced = QPointF(0, -520), True      # a happy hop
        self.set_state("fall")

    # ---- drawing (all vector, so no image files)
    def heart(self, p, x, y, size, alpha):
        path = QPainterPath(QPointF(x, y + size * 0.35))
        path.cubicTo(QPointF(x - size, y - size * 0.6), QPointF(x - size * 0.15, y - size),
                     QPointF(x, y - size * 0.25))
        path.cubicTo(QPointF(x + size * 0.15, y - size), QPointF(x + size, y - size * 0.6),
                     QPointF(x, y + size * 0.35))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(240, 98, 146, int(alpha * 255)))
        p.drawPath(path)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        for x, y, age, kind in self.particles:          # floating hearts and z's
            alpha = max(0.0, 1.0 - age / 1.6)
            px, py = x + math.sin(age * 4 + x) * 5, y - age * 26
            if kind == "heart":
                self.heart(p, px, py, 6 + age * 3, alpha)
            else:
                f = QFont("Roboto", 10 + int(age * 4))
                f.setBold(True)
                p.setFont(f)
                p.setPen(QColor(140, 140, 190, int(alpha * 255)))
                p.drawText(QPointF(px, py), "z")
        p.translate(18, 30)                             # the cat itself: an 84 x 84 box
        if self.state == "sleep":
            self.draw_sleeping(p)
        else:
            self.draw_cat(p)
        p.end()

    def draw_cat(self, p):
        st, ph, face = self.state, self.phase, self.facing
        bob = lean = head_dx = tilt = 0.0
        closed, legs = False, "stand"
        if st == "walk":
            bob, lean, legs = -abs(math.sin(ph * 2)) * 3, face * 3, "walk"
        elif st == "nuzzle":
            head_dx = face * (4 + 4 * math.sin(ph * 3))
            tilt = face * (8 + 6 * math.sin(ph * 3))
            lean, closed = face * 2, True
        elif st == "pet":
            tilt, bob, closed = math.sin(ph * 1.5) * 4, math.sin(ph * 9) * 0.7, True
        elif st in ("held", "fall"):
            bob, legs = -6, "dangle"
        else:
            closed = math.sin(ph * 0.37) > 0.985         # now and then a blink
        tail, sx = math.sin(ph * 0.9) * 16, -face        # tail goes away from where we look
        black, white, pink = self.BLACK, self.WHITE, self.PINK
        nopen, nobrush = Qt.PenStyle.NoPen, Qt.BrushStyle.NoBrush

        shrink = 0.6 if legs == "dangle" else 1.0        # soft shadow
        p.setPen(nopen)
        p.setBrush(QColor(0, 0, 0, 38))
        p.drawEllipse(QRectF(42 + lean - 22 * shrink, 76, 44 * shrink, 7))

        tail_path = QPainterPath(QPointF(42 + sx * 16, 70 + bob))
        tail_path.cubicTo(QPointF(42 + sx * 40, 72 + bob), QPointF(42 + sx * 42, 56 + bob),
                          QPointF(42 + sx * 34 + tail * 0.5, 46 + bob + tail * 0.1))
        p.setBrush(nobrush)
        p.setPen(QPen(black, 7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawPath(tail_path)

        p.setPen(nopen)                                  # body and belly
        p.setBrush(black)
        p.drawEllipse(QRectF(23 + lean, 38 + bob, 38, 40))
        p.setBrush(white)
        p.drawEllipse(QRectF(33 + lean, 48 + bob, 18, 24))

        if legs == "walk":                               # paws
            a = math.sin(ph * 2) * 3
            paws = [(32 + lean, 76 - max(0, a)), (52 + lean, 76 - max(0, -a))]
        elif legs == "dangle":
            sw = math.sin(ph * 4) * 3
            p.setBrush(black)
            for x, k in ((34, 1), (50, -1)):
                p.drawEllipse(QRectF(x - 3 + lean + sw * k, 70 + bob, 6, 14))
            paws = [(34 + lean + sw, 84 + bob), (50 + lean - sw, 84 + bob)]
        else:
            paws = [(32 + lean, 76), (52 + lean, 76)]
        p.setBrush(white)
        for x, y in paws:
            p.drawEllipse(QRectF(x - 6, y - 4, 12, 8))

        p.save()                                         # head
        p.translate(42 + lean + head_dx, 30 + bob)
        p.rotate(tilt)
        for s in (-1, 1):
            p.setBrush(black)
            p.drawPolygon(QPolygonF([QPointF(s * 18, -8), QPointF(s * 17, -25), QPointF(s * 5, -14)]))
            p.setBrush(pink)
            p.drawPolygon(QPolygonF([QPointF(s * 15, -10), QPointF(s * 15, -20), QPointF(s * 8, -13)]))
        p.setBrush(black)
        p.drawEllipse(QRectF(-21, -16, 42, 32))
        if closed:                                       # happy ^ ^ eyes and blush
            p.setBrush(nobrush)
            p.setPen(QPen(white, 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            for ex in (-9, 9):
                eye = QPainterPath(QPointF(ex - 4, -1))
                eye.quadTo(QPointF(ex, -7), QPointF(ex + 4, -1))
                p.drawPath(eye)
            p.setPen(nopen)
            p.setBrush(QColor(244, 166, 198, 150))
            for ex in (-15, 15):
                p.drawEllipse(QPointF(ex, 5), 4, 2.5)
        else:
            p.setBrush(white)
            for ex in (-9, 9):
                p.drawEllipse(QPointF(ex, -3), 4.3, 4.3)
            p.setBrush(black)
            for ex in (-9, 9):
                p.drawEllipse(QPointF(ex + face * 1.2, -3), 2, 2)
        p.setPen(nopen)                                  # nose, mouth, whiskers
        p.setBrush(pink)
        p.drawPolygon(QPolygonF([QPointF(-2.5, 3), QPointF(2.5, 3), QPointF(0, 6)]))
        p.setBrush(nobrush)
        p.setPen(QPen(white, 1.2))
        mouth = QPainterPath(QPointF(-4, 9))
        mouth.quadTo(QPointF(-2, 11), QPointF(0, 7))
        mouth.quadTo(QPointF(2, 11), QPointF(4, 9))
        p.drawPath(mouth)
        p.setPen(QPen(QColor(220, 220, 230, 200), 1))
        for s in (-1, 1):
            p.drawLine(QPointF(s * 12, 6), QPointF(s * 25, 3))
            p.drawLine(QPointF(s * 12, 8), QPointF(s * 25, 9))
        p.restore()

    def draw_sleeping(self, p):
        breath = 1 + 0.03 * math.sin(self.phase * 0.8)
        black, white, pink = self.BLACK, self.WHITE, self.PINK
        nopen, nobrush = Qt.PenStyle.NoPen, Qt.BrushStyle.NoBrush
        p.setPen(nopen)
        p.setBrush(QColor(0, 0, 0, 38))
        p.drawEllipse(QRectF(6, 76, 72, 7))
        tail = QPainterPath(QPointF(74, 66))             # tail curled round the front
        tail.cubicTo(QPointF(88, 74), QPointF(70, 84), QPointF(48, 78))
        p.setBrush(nobrush)
        p.setPen(QPen(black, 7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawPath(tail)
        p.setPen(nopen)
        p.setBrush(black)
        p.drawEllipse(QRectF(8, 78 - 30 * breath, 68, 30 * breath))     # loaf body
        p.setBrush(white)
        p.drawEllipse(QRectF(46, 71, 22, 8))
        p.setBrush(black)                                # head resting on its paws
        p.drawPolygon(QPolygonF([QPointF(12, 52), QPointF(14, 38), QPointF(24, 47)]))
        p.drawPolygon(QPolygonF([QPointF(30, 47), QPointF(40, 38), QPointF(42, 52)]))
        p.drawEllipse(QRectF(10, 46, 34, 28))
        p.setBrush(nobrush)
        p.setPen(QPen(white, 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for ex in (20, 34):                              # sleepy closed eyes
            eye = QPainterPath(QPointF(ex - 4, 58))
            eye.quadTo(QPointF(ex, 62), QPointF(ex + 4, 58))
            p.drawPath(eye)
        p.setPen(nopen)
        p.setBrush(pink)
        p.drawPolygon(QPolygonF([QPointF(24.5, 64), QPointF(29.5, 64), QPointF(27, 67)]))
        p.setBrush(white)
        p.drawEllipse(QRectF(14, 70, 12, 7))
        p.drawEllipse(QRectF(30, 70, 12, 7))


class HistoryLineEdit(QLineEdit):
    """A QLineEdit that remembers what was run; Up/Down walk through the history."""
    def __init__(self):
        super().__init__()
        self.history, self.hpos = [], 0

    def remember(self, text):
        if text and (not self.history or self.history[-1] != text):
            self.history.append(text)
        self.hpos = len(self.history)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Up and self.history:
            self.hpos = max(0, self.hpos - 1)
            self.setText(self.history[self.hpos])
        elif event.key() == Qt.Key.Key_Down and self.history:
            self.hpos = min(len(self.history), self.hpos + 1)
            self.setText(self.history[self.hpos] if self.hpos < len(self.history) else "")
        else:
            super().keyPressEvent(event)


# ---------- UI ----------

class Window(QMainWindow):
    # button label -> (adb args, accent color). Edit this to add/rename buttons.
    ACTIONS = {"↓ Download mode (Samsung/Odin), I CAN HAZ?": (["reboot", "download"], "#e5484d"),
               "↯ EDL mode (Qualcomm), PLZ KTHX":       (["reboot", "edl"], "#d97706"),
               "⟲ Recovery, O HAI DOKTOR":             (["reboot", "recovery"], "#f5a524"),
               "▣ Bootloader, DOOR IZ OPEN?":           (["reboot", "bootloader"], "#8e4ec6"),
               "↻ Reboot, NAP TIEM":        (["reboot"], "#30a46c"),
               "⇩ Sideload, NOM NOM NOM":             (["reboot", "sideload"], "#3b82f6"),
               "◈ Fastbootd, ZOOMIEZ":            (["reboot", "fastboot"], "#06b6d4"),
               "⏻ Power off, KTHXBAI":             (["reboot", "-p"], "#6e7681")}

    STYLE = """
    * { font-family: "Roboto", "Noto Sans", sans-serif; font-size: 14px; }
    QMainWindow, QWidget { background: #FFF0F5; color: #5A3A47; }
    QComboBox, QLineEdit, QSpinBox { background: #FFF8FB; border: 1px solid #F3C6D8;
                           border-radius: 14px; padding: 8px 10px; }
    QComboBox:focus, QLineEdit:focus { border: 1px solid #E0668C; }
    QComboBox QAbstractItemView { background: #FFF8FB; selection-background-color: #F8BBD3;
                                  selection-color: #5A3A47; }
    QPushButton { background: #FBD3E2; border: none; border-radius: 22px;
                  padding: 8px 8px; min-height: 36px; }
    QPushButton:hover { background: #F8BBD3; }
    QPushButton:pressed { background: #F4A6C6; }
    QPushButton:disabled { background: #F7E4EC; color: #C9A9B8; }
    QPushButton:checked { background: #F48FB1; color: #4A1B2F; }
    QPushButton#primary { background: #F48FB1; color: #4A1B2F; }
    QPushButton#primary:hover { background: #F27AA3; }
    QPushButton#primary:disabled { background: #F7E4EC; color: #C9A9B8; }
    QPushButton#danger { background: #F6C1C1; color: #5A1F1F; }
    QPushButton#danger:hover { background: #F2AAAA; }
    QTabWidget::pane { border: none; border-top: 1px solid #F3C6D8; }
    QTabBar::tab { background: transparent; color: #9C6F83; padding: 10px 14px;
                   border-bottom: 2px solid transparent; }
    QTabBar::tab:selected { color: #D6477A; border-bottom: 2px solid #E0668C; }
    QTabBar::tab:hover { color: #5A3A47; }
    QLabel#model { font-size: 16px; font-weight: 500; padding: 6px 2px; }
    QLabel#info { font-family: "Roboto Mono", monospace; padding: 8px; }
    QLabel#hint { color: #9C6F83; font-size: 12px; }
    QLabel#credit { color: #D6618A; font-size: 12px; padding: 0 2px 2px 2px; }
    QLabel#cat { color: #D6618A; font-size: 13px; padding: 6px; }
    QLabel#walker { color: #D6618A; font-family: "Roboto Mono", monospace; }
    QSlider::groove:horizontal { height: 6px; background: #F3C6D8; border-radius: 3px; }
    QSlider::handle:horizontal { background: #E0668C; width: 14px; margin: -5px 0; border-radius: 7px; }
    QStatusBar { background: #FBDCE7; color: #8B5A6E; }
    QPlainTextEdit { background: #FFF8FB; border: 1px solid #F3C6D8; border-radius: 14px;
                     font-family: "Roboto Mono", monospace; font-size: 12px; }
    QListWidget { background: #FFF8FB; border: 1px solid #F3C6D8; border-radius: 14px; }
    QListWidget::item:selected { background: #F8BBD3; color: #5A3A47; }
    QCheckBox::indicator { width: 18px; height: 18px; }
    """

    STYLE_DARK = """
    * { font-family: "Roboto", "Noto Sans", sans-serif; font-size: 14px; }
    QMainWindow, QWidget { background: #17161A; color: #E3E3E0; }
    QComboBox, QLineEdit, QSpinBox { background: #222126; border: 1px solid #3A3940;
                                     border-radius: 14px; padding: 8px 10px; }
    QComboBox:focus, QLineEdit:focus { border: 1px solid #F2B8C6; }
    QComboBox QAbstractItemView { background: #222126; selection-background-color: #4A3A42; }
    QPushButton { background: #2B2A31; border: none; border-radius: 22px;
                  padding: 8px 8px; min-height: 36px; }
    QPushButton:hover { background: #35343C; }
    QPushButton:pressed { background: #3E3D46; }
    QPushButton:disabled { background: #1D1C21; color: #5A5D5A; }
    QPushButton:checked { background: #1E4B31; color: #C0F0D0; }
    QPushButton#primary { background: #1E4B31; color: #C0F0D0; }
    QPushButton#primary:hover { background: #26593C; }
    QPushButton#primary:disabled { background: #1D1C21; color: #5A5D5A; }
    QPushButton#danger { background: #4A2523; color: #F9DEDC; }
    QPushButton#danger:hover { background: #583030; }
    QTabWidget::pane { border: none; border-top: 1px solid #2E2D33; }
    QTabBar::tab { background: transparent; color: #A9ABA6; padding: 10px 14px;
                   border-bottom: 2px solid transparent; }
    QTabBar::tab:selected { color: #F2B8C6; border-bottom: 2px solid #F2B8C6; }
    QTabBar::tab:hover { color: #E3E3E0; }
    QLabel#model { font-size: 16px; font-weight: 500; padding: 6px 2px; }
    QLabel#info { font-family: "Roboto Mono", monospace; padding: 8px; }
    QLabel#hint { color: #A9ABA6; font-size: 12px; }
    QLabel#credit { color: #F2B8C6; font-size: 12px; padding: 0 2px 2px 2px; }
    QLabel#cat { color: #F2B8C6; font-size: 13px; padding: 6px; }
    QLabel#walker { color: #F2B8C6; font-family: "Roboto Mono", monospace; }
    QSlider::groove:horizontal { height: 6px; background: #3A3940; border-radius: 3px; }
    QSlider::handle:horizontal { background: #F2B8C6; width: 14px; margin: -5px 0; border-radius: 7px; }
    QStatusBar { background: #131216; color: #A9ABA6; }
    QPlainTextEdit { background: #131216; border: 1px solid #2E2D33; border-radius: 14px;
                     font-family: "Roboto Mono", monospace; font-size: 12px; }
    QListWidget { background: #222126; border: 1px solid #3A3940; border-radius: 14px; }
    QListWidget::item:selected { background: #4A3A42; color: #E3E3E0; }
    QCheckBox::indicator { width: 16px; height: 16px; border: 1px solid #7A7880; border-radius: 5px; }
    QCheckBox::indicator:checked { background: #F2B8C6; }
    """

    THEMES = {
        "pink": {"style": STYLE, "paw": "#E0668C", "primary": "#4A1B2F", "danger": "#5A1F1F"},
        "dark": {"style": STYLE_DARK, "paw": "#F2B8C6", "primary": "#C0F0D0", "danger": "#F9DEDC"},
    }

    @staticmethod
    def scrolled(page):
        """Put a tab page in a scroll area so crowded tabs scroll instead of overlapping."""
        box = QWidget()                      # page + a little cat footer
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.addWidget(page, 1)
        cats = QLabel("    ".join(face for face, _ in random.sample(CAT_FACES, 3)))
        cats.setObjectName("cat")
        cats.setAlignment(Qt.AlignmentFlag.AlignCenter)
        v.addWidget(cats)
        trail = paw_trail(count=8)           # paw prints walking across the bottom
        trail.insertStretch(0, 1)
        trail.addStretch(1)
        v.addLayout(trail)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QScrollArea.Shape.NoFrame)
        area.setWidget(box)
        return area

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Mochi's Toolbox")
        self.setMinimumWidth(940)
        self.resize(960, 860)
        self.settings = load_settings()
        self.theme = self.settings.get("theme") if self.settings.get("theme") in self.THEMES else "pink"
        self.setStyleSheet(self.THEMES[self.theme]["style"])
        self.setAcceptDrops(True)        # drop an .apk to install it, or an image to flash
        self.pool = QThreadPool.globalInstance()
        self._tasks = set()              # keep tasks referenced until they finish
        self.keep_status = False         # if True, next device refresh won't overwrite status
        self.device_widgets = []         # widgets that need a ready device
        self.busy = 0                    # running foreground tasks (drives the walking cat)
        self.poll_busy = False
        self.last_snapshot = None        # last adb device list seen (for auto-detect)
        self.last_fb = None              # last fastboot device list seen
        self.hold_until = 0.0            # auto-detect stays quiet until then (after a reboot)
        self.live_proc = None            # live logcat process
        self.live_lines = deque(maxlen=20000)
        self.live_buf = ""
        self.sfx = SoundBank(self)       # all sounds are synthesized, no audio files

        # --- header: device dropdown + refresh + model ---
        self.combo = QComboBox()
        self.refresh_btn = QPushButton("Refresh, SNIFF SNIFF")
        self.model_label = QLabel("Model: -")
        self.model_label.setObjectName("model")
        row = QHBoxLayout()
        row.addWidget(self.combo, 1)
        row.addWidget(self.refresh_btn)
        self.cat_btn = QPushButton("=^.^=")          # click to pet the cat
        self.cat_btn.clicked.connect(self.pet_cat)
        row.addWidget(self.cat_btn)

        # --- options row: auto-detect, sound, tray, theme, USB mode ---
        s = self.settings
        self.auto_box = QCheckBox("Auto-detect, SNIFFIN")
        self.auto_box.setChecked(s.get("auto", True))
        self.sound_box = QCheckBox("Sound, MEOW")
        self.sound_box.setChecked(s.get("sound", True))
        self.tray_box = QCheckBox("Keep in tray, HIDE")
        self.tray_box.setChecked(s.get("tray", False))
        self.theme_btn = QPushButton("Theme, SWITCH")
        self.theme_btn.clicked.connect(self.toggle_theme)
        self.usb_label = QLabel("")
        self.usb_label.setObjectName("hint")
        row2 = QHBoxLayout()
        for w in (self.auto_box, self.sound_box, self.tray_box, self.theme_btn):
            row2.addWidget(w)
        row2.addWidget(self.usb_label, 1)
        for box in (self.auto_box, self.sound_box, self.tray_box):
            box.toggled.connect(self.save_prefs)

        # --- cat / music / volume row ---
        self.cat_box = QCheckBox("Cat, PET ME")
        self.cat_box.setChecked(s.get("cat", True))
        self.music_box = QCheckBox("Music, SOFT")
        self.music_box.setChecked(s.get("music", True))
        self.music_slider = QSlider(Qt.Orientation.Horizontal)
        self.music_slider.setRange(0, 100)
        self.music_slider.setValue(s.get("music_vol", 30))
        self.music_slider.setFixedWidth(100)
        self.sfx_slider = QSlider(Qt.Orientation.Horizontal)
        self.sfx_slider.setRange(0, 100)
        self.sfx_slider.setValue(s.get("sfx_vol", 60))
        self.sfx_slider.setFixedWidth(100)
        row3 = QHBoxLayout()
        for w in (self.cat_box, self.music_box, QLabel("music"), self.music_slider,
                  QLabel("sfx"), self.sfx_slider):
            row3.addWidget(w)
        row3.addStretch(1)
        self.sfx.enabled = self.sound_box.isChecked()
        self.sfx.sfx_volume = self.sfx_slider.value() / 100
        self.sfx.music_volume = self.music_slider.value() / 100 * 0.4
        self.cat_box.toggled.connect(self.on_cat_toggle)
        self.music_box.toggled.connect(self.on_music_toggle)
        self.sound_box.toggled.connect(self.on_sound_toggle)
        self.music_slider.valueChanged.connect(lambda v: self.sfx.set_music_volume(v / 100 * 0.4))
        self.sfx_slider.valueChanged.connect(lambda v: setattr(self.sfx, "sfx_volume", v / 100))
        for box in (self.cat_box, self.music_box):
            box.toggled.connect(self.save_prefs)
        self.music_slider.sliderReleased.connect(self.save_prefs)
        self.sfx_slider.sliderReleased.connect(self.save_prefs)

        # --- tabs ---
        tabs = QTabWidget()
        tabs.addTab(self.scrolled(self.build_reboot_tab()), "Rebootz")
        tabs.addTab(self.scrolled(self.build_info_tab()), "Info?")
        tabs.addTab(self.scrolled(self.build_tools_tab()), "Toolz")
        tabs.addTab(self.scrolled(self.build_shell_tab()), "Shellz>")
        tabs.addTab(self.scrolled(self.build_pkg_tab()), "Pkgz")
        tabs.addTab(self.scrolled(self.build_files_tab()), "Filez")
        tabs.addTab(self.scrolled(self.build_logs_tab()), "Logz")
        tabs.addTab(self.scrolled(self.build_flash_tab()), "Flashh!")
        tabs.addTab(self.scrolled(self.build_chipset_tab()), "Chipsetz")
        tabs.addTab(self.scrolled(self.build_misc_tab()), "Miscz")

        # shared console: full output of every command lands here
        self.console = QPlainTextEdit()
        self.console.setReadOnly(True)
        self.console.setMaximumBlockCount(5000)
        self.console.setFixedHeight(160)
        self.console.setPlaceholderText("Command output appears here, KTHX")
        self.console.setPlainText(CAT_ART)

        layout = QVBoxLayout()
        layout.setSpacing(10)
        self.walker = QLabel("")             # a little cat walks here while commands run
        self.walker.setObjectName("walker")
        self.walker.setFixedHeight(22)
        layout.addLayout(row)
        layout.addLayout(row2)
        layout.addLayout(row3)
        layout.addWidget(self.model_label)
        layout.addWidget(tabs)
        layout.addWidget(self.walker)
        layout.addWidget(self.console)
        credit = QLabel("=^.^=  maded by Claude & Ultroll  (=^･ω･^=)  =^..^=")   # bottom left
        credit.setObjectName("credit")
        credit_row = paw_trail(count=2, size=14)
        credit_row.addWidget(credit)
        credit_row.addStretch(1)
        save_c = QPushButton("Save console, KEEP IT")
        save_c.clicked.connect(self.save_console)
        clear_c = QPushButton("Clear console, CLEEN")
        clear_c.clicked.connect(lambda _=False: self.console.clear())
        credit_row.addWidget(save_c)
        credit_row.addWidget(clear_c)
        layout.addLayout(credit_row)
        central = QWidget()
        central.setLayout(layout)
        self.setCentralWidget(central)
        self.cat = CatPet(central, self)         # the pet, floating above everything
        self.cat.set_center(QPointF(780, 560))
        self.cat.setVisible(self.cat_box.isChecked())

        # every button gets a little cat in front of its label
        marks = ["=^.^=", "=^..^=", "=^o.o^=", "=^-.-^="]
        for i, b in enumerate(self.findChildren(QPushButton)):
            if b is not self.cat_btn:
                b.setText(f"{marks[i % len(marks)]} {b.text()}")
        self.paint_paws()                # and a paw print icon on every button
        for b in self.findChildren(QPushButton):     # little sounds for clicks and tabs
            if b is not self.cat_btn:
                b.pressed.connect(lambda: self.sfx.play("pop"))
        for box in (self.auto_box, self.sound_box, self.tray_box, self.cat_box, self.music_box):
            box.toggled.connect(lambda _: self.sfx.play("pop"))
        tabs.currentChanged.connect(lambda _: self.sfx.play("tab"))

        self.refresh_btn.clicked.connect(self.refresh)
        self.combo.currentIndexChanged.connect(self.update_info)
        self.set_buttons(False)
        self.setup_tray()
        self.walk_pos = 0
        self.walk_timer = QTimer(self)       # the walking cat
        self.walk_timer.timeout.connect(self.walk_step)
        self.walk_timer.start(130)
        self.poll_timer = QTimer(self)       # auto-detect: look for phones every 3 seconds
        self.poll_timer.timeout.connect(self.poll)
        self.poll_timer.start(3000)
        self.run_quiet(self.sfx.prepare_all, lambda r: None)    # render the sounds in the background
        if self.music_box.isChecked():
            QTimer.singleShot(800, self.start_music)
        self.refresh()

    def pet_cat(self):
        """Show a random cat face + sound in the status bar."""
        face, sound = random.choice(CAT_FACES)
        self.status(f"{face}  {sound}")
        self.log(" ".join(random.choice(CAT_FACES)[0] for _ in range(5)))   # a little cat parade
        self.play_meow()
        self.cat.come_to(self.cat_btn)           # the cat trots over to say hi

    # -- tab builders --
    def device_button(self, text):
        """A button that is only enabled while a device is ready."""
        btn = QPushButton(text)
        self.device_widgets.append(btn)
        return btn

    def build_reboot_tab(self):
        grid = QGridLayout()
        grid.setSpacing(10)
        for i, (label, (args, color)) in enumerate(self.ACTIONS.items()):
            btn = self.device_button(label)
            btn.clicked.connect(lambda _=False, l=label, a=args: self.confirm_reboot(l, a))
            if i == 0:                                   # big Odin button on top
                btn.setObjectName("primary")
                btn.setMinimumHeight(56)
                grid.addWidget(btn, 0, 0, 1, 2)
            else:
                grid.addWidget(btn, 1 + (i - 1) // 2, (i - 1) % 2)
        page = QWidget()
        page.setLayout(grid)
        return page

    def build_info_tab(self):
        self.info_label = QLabel("No device.")
        self.info_label.setObjectName("info")
        self.info_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        btn = self.device_button("Refresh info, O RLY?")
        btn.clicked.connect(self.update_info)
        v = QVBoxLayout()
        v.addWidget(self.info_label)
        v.addStretch(1)
        v.addWidget(btn)
        page = QWidget()
        page.setLayout(v)
        return page

    def build_tools_tab(self):
        apk = self.device_button("⇩ Install an APK, I CAN HAZ APP?")
        apk.clicked.connect(lambda _=False: self.install_apk())
        shot = self.device_button("▢ Screenshot, SAY CHEEZBURGER (saved to ~/Pictures)")
        shot.clicked.connect(self.take_screenshot)

        # Wireless ADB: enable TCP/IP over USB, then connect by IP
        hint = QLabel("Wireless ADB: plug in via USB, enable Wi-Fi mode, "
                      "then connect to the phone's IP.")
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        wifi = self.device_button("≋ Enable Wi-Fi mode, INTERWEBZ (over USB)")
        wifi.clicked.connect(self.wifi_enable)
        self.ip_edit = QLineEdit()
        self.ip_edit.setPlaceholderText("192.168.1.50  (port 5555 by default)")
        connect = QPushButton("Connect, KTHX")
        connect.clicked.connect(self.wifi_connect)
        disconnect = QPushButton("Disconnect, KTHXBAI")
        disconnect.clicked.connect(self.wifi_disconnect)
        ip_row = QHBoxLayout()
        ip_row.addWidget(self.ip_edit, 1)
        ip_row.addWidget(connect)
        ip_row.addWidget(disconnect)

        # screen mirroring (scrcpy) and recording
        mirror = self.device_button("▭ Mirror screen (scrcpy), SHOW OFF")
        mirror.clicked.connect(self.launch_scrcpy)
        self.rec_secs = QSpinBox()
        self.rec_secs.setRange(5, 180)
        self.rec_secs.setValue(30)
        self.rec_secs.setSuffix(" s")
        rec = self.device_button("● Record screen, ACTION")
        rec.clicked.connect(self.record_clicked)
        rec_row = QHBoxLayout()
        rec_row.addWidget(self.rec_secs)
        rec_row.addWidget(rec, 1)

        # Android 11+ wireless pairing (adb pair)
        pair_hint = QLabel("Android 11+: Developer options → Wireless debugging → "
                           "Pair device with code, then enter the address and code here.")
        pair_hint.setObjectName("hint")
        pair_hint.setWordWrap(True)
        self.pair_addr = QLineEdit()
        self.pair_addr.setPlaceholderText("pairing address, e.g. 192.168.1.50:37123")
        self.pair_code = QLineEdit()
        self.pair_code.setPlaceholderText("6-digit code")
        pair = QPushButton("Pair, HOLD PAWZ")
        pair.clicked.connect(self.pair_device)
        pair_row = QHBoxLayout()
        pair_row.addWidget(self.pair_addr, 1)
        pair_row.addWidget(self.pair_code)
        pair_row.addWidget(pair)

        v = QVBoxLayout()
        v.setSpacing(10)
        v.addWidget(apk)
        v.addWidget(shot)
        v.addWidget(mirror)
        v.addLayout(rec_row)
        v.addWidget(hint)
        v.addWidget(wifi)
        v.addLayout(ip_row)
        v.addWidget(pair_hint)
        v.addLayout(pair_row)
        v.addStretch(1)
        page = QWidget()
        page.setLayout(v)
        return page

    # ===== advanced tabs: shell, packages, files, logs, flash =====
    def log(self, text):
        self.console.appendPlainText(text)

    def cmd(self, desc, fn, *args):
        """Log a command, run fn(*args) in the background, send output to the console."""
        self.log(f"› {desc}")
        self.set_buttons(False)
        self.status(f"{desc} ...")
        self.run_task(fn, self.on_cmd, *args)

    def confirm(self, title, text):
        return QMessageBox.question(self, title, text) == QMessageBox.StandardButton.Yes

    def typed_confirm(self, title, text, word):
        """Dangerous actions: the user must type a word to proceed."""
        value, ok = QInputDialog.getText(self, title, f"{text}\n\nType {word} to continue:")
        return ok and value.strip() == word

    # -- shell tab --
    def build_shell_tab(self):
        self.cmd_edit = HistoryLineEdit()
        self.cmd_edit.setPlaceholderText("adb shell command, e.g. getprop ro.build.fingerprint")
        self.cmd_edit.returnPressed.connect(self.run_shell)
        run_btn = self.device_button("Run, DO IT")
        run_btn.clicked.connect(self.run_shell)
        self.root_box = QCheckBox("Run as root (su -c), SRS BIZNESS")
        quick = QComboBox()
        quick.addItem("Quick commands, SHORTCUTZ...")
        quick.addItems(QUICK_COMMANDS)
        quick.activated.connect(lambda i: i and self.cmd_edit.setText(quick.itemText(i)))

        row = QHBoxLayout()
        row.addWidget(self.cmd_edit, 1)
        row.addWidget(run_btn)
        v = QVBoxLayout()
        v.addLayout(row)
        v.addWidget(quick)
        v.addWidget(self.root_box)
        v.addStretch(1)
        page = QWidget()
        page.setLayout(v)
        return page

    def run_shell(self):
        serial, text = self.serial(), self.cmd_edit.text().strip()
        if not serial or not text:
            return
        self.cmd_edit.remember(text)
        remote = "su -c " + shlex.quote(text) if self.root_box.isChecked() else text
        self.cmd(f"$ {text}", adb_long, "-s", serial, "shell", remote)

    # -- packages tab (debloat) --
    PKG_ACTIONS = [("✕ Uninstall (user 0), KTHXBAI APP", "pm uninstall -k --user 0 {}", True),
                   ("❚❚ Disable, SHHH", "pm disable-user --user 0 {}", True),
                   ("► Enable, WAKE UP", "pm enable {}", False),
                   ("⌫ Clear data, CLEEN CLEEN", "pm clear {}", True),
                   ("■ Force stop, NO MOAR", "am force-stop {}", False)]

    def build_pkg_tab(self):
        self.all_pkgs = []
        self.pkg_kind = QComboBox()
        self.pkg_kind.addItems(["User apps", "System apps", "All"])
        load = self.device_button("Load, FETCH PLZ")
        load.clicked.connect(self.load_packages)
        self.pkg_search = QLineEdit()
        self.pkg_search.setPlaceholderText("filter...")
        self.pkg_search.textChanged.connect(self.apply_pkg_filter)
        self.pkg_list = QListWidget()
        self.pkg_list.setMinimumHeight(120)

        top = QHBoxLayout()
        top.addWidget(self.pkg_kind)
        top.addWidget(load)
        grid = QGridLayout()
        for i, (label, tmpl, ask) in enumerate(self.PKG_ACTIONS):
            b = self.device_button(label)
            b.clicked.connect(lambda _=False, l=label, t=tmpl, a=ask: self.pkg_action(l, t, a))
            grid.addWidget(b, i // 2, i % 2)
        pull = self.device_button("⇩ Pull APK, GIMME APP")
        pull.clicked.connect(self.pull_apk_clicked)
        n = len(self.PKG_ACTIONS)
        grid.addWidget(pull, n // 2, n % 2)
        v = QVBoxLayout()
        v.addLayout(top)
        v.addWidget(self.pkg_search)
        v.addWidget(self.pkg_list, 1)
        v.addLayout(grid)
        page = QWidget()
        page.setLayout(v)
        return page

    def load_packages(self):
        serial = self.serial()
        flag = {"User apps": "-3", "System apps": "-s", "All": ""}[self.pkg_kind.currentText()]
        if serial:
            self.set_buttons(False)
            self.status("Loading packages...")
            self.run_task(adb, self.on_packages, "-s", serial, "shell", f"pm list packages {flag}")

    def on_packages(self, result):
        self.set_buttons(bool(self.serial()))
        if isinstance(result, Exception) or result[0] != 0:
            self.on_cmd(result)
            return
        self.all_pkgs = sorted(l[8:].strip() for l in result[1].splitlines()
                               if l.startswith("package:"))
        self.apply_pkg_filter()
        self.status(f"{len(self.all_pkgs)} packages.")

    def apply_pkg_filter(self):
        needle = self.pkg_search.text().strip().lower()
        self.pkg_list.clear()
        self.pkg_list.addItems([p for p in self.all_pkgs if needle in p.lower()])

    def pkg_action(self, label, tmpl, ask):
        serial, item = self.serial(), self.pkg_list.currentItem()
        if not serial or not item:
            self.status("Select a package first, PLZ.")
            return
        pkg = item.text()
        if not SAFE_NAME.match(pkg):
            self.status("Refusing odd package name.")
            return
        if ask and not self.confirm(label, f"{label.split(' ', 1)[1].split(',')[0]}: {pkg}?"):
            return
        self.cmd(f"{label}: {pkg}", adb, "-s", serial, "shell", tmpl.format(pkg))

    # -- files tab --
    def build_files_tab(self):
        self.remote_edit = QLineEdit("/sdcard/")
        self.remote_edit.setPlaceholderText("remote path, e.g. /sdcard/Download/")
        ls = self.device_button("☰ List, WATZ IN HERE?")
        ls.clicked.connect(self.list_remote)
        push = self.device_button("↑ Push file, YEET")
        push.clicked.connect(self.push_file)
        pull = self.device_button("↓ Pull to folder, GIMME")
        pull.clicked.connect(self.pull_file)
        row = QHBoxLayout()
        row.addWidget(ls)
        row.addWidget(push)
        row.addWidget(pull)
        v = QVBoxLayout()
        v.addWidget(QLabel("Remote path (file or folder), WERE IZ IT?:"))
        v.addWidget(self.remote_edit)
        v.addLayout(row)
        v.addStretch(1)
        page = QWidget()
        page.setLayout(v)
        return page

    def remote_path(self):
        """Validated absolute remote path or None."""
        p = self.remote_edit.text().strip()
        if not self.serial() or not p.startswith("/"):
            self.status("Enter an absolute remote path starting with /")
            return None
        return p

    def list_remote(self):
        p = self.remote_path()
        if p:
            self.cmd(f"ls {p}", adb, "-s", self.serial(), "shell", f"ls -la {shlex.quote(p)}")

    def push_file(self):
        p = self.remote_path()
        local, _ = QFileDialog.getOpenFileName(self, "File to push", str(Path.home()))
        if p and local:
            self.cmd(f"push {Path(local).name} -> {p}", adb_long, "-s", self.serial(),
                     "push", local, p)

    def pull_file(self):
        p = self.remote_path()
        dest = QFileDialog.getExistingDirectory(self, "Save into folder", str(Path.home()))
        if p and dest:
            self.cmd(f"pull {p} -> {dest}", adb_long, "-s", self.serial(), "pull", p, dest)

    # -- logs tab --
    def build_logs_tab(self):
        v = QVBoxLayout()
        v.setSpacing(10)
        for label, fn in [("☰ Last 300 log lines → console, I CAN HAZ LOGZ", self.log_tail),
                          ("⇩ Save full logcat to ~/odin-logs, KEEP FOREVR", self.log_save),
                          ("✕ Clear logcat buffer, CLEEN", self.log_clear),
                          ("▤ Save bugreport (slow), SO PATIENCE, to ~/odin-logs", self.log_bugreport)]:
            b = self.device_button(label)
            b.clicked.connect(fn)
            v.addWidget(b)

        # live logcat: streams while the toggle is on, filter matches any text
        hint = QLabel("Live logcat: streams while the button is on. The filter matches any text.")
        hint.setObjectName("hint")
        self.live_filter = QLineEdit()
        self.live_filter.setPlaceholderText("filter, e.g. ActivityManager or error")
        self.live_filter.textChanged.connect(self.refilter_live)
        self.live_btn = QPushButton("Live logcat, STREEM IT")
        self.live_btn.setCheckable(True)
        self.live_btn.toggled.connect(self.toggle_live)
        live_save = QPushButton("Save live log, KEEP IT")
        live_save.clicked.connect(self.save_live)
        live_row = QHBoxLayout()
        live_row.addWidget(self.live_filter, 1)
        live_row.addWidget(self.live_btn)
        live_row.addWidget(live_save)
        self.live_view = QPlainTextEdit()
        self.live_view.setReadOnly(True)
        self.live_view.setMaximumBlockCount(20000)
        self.live_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.live_view.setMinimumHeight(220)
        v.addWidget(hint)
        v.addLayout(live_row)
        v.addWidget(self.live_view, 1)
        page = QWidget()
        page.setLayout(v)
        return page

    def log_tail(self):
        if self.serial():
            self.cmd("logcat -d -t 300", adb_long, "-s", self.serial(),
                     "logcat", "-d", "-v", "threadtime", "-t", "300")

    def log_save(self):
        if self.serial():
            self.cmd("save logcat", save_logcat, self.serial())

    def log_clear(self):
        if self.serial():
            self.cmd("logcat -c", adb, "-s", self.serial(), "logcat", "-c")

    def log_bugreport(self):
        if self.serial():
            self.cmd("bugreport (this can take minutes)", save_bugreport, self.serial())

    # -- flash tab: fastboot + heimdall (works with the phone in bootloader/Download mode) --
    def build_flash_tab(self):
        self.fb_combo = QComboBox()
        self.img_path = ""
        self.img_label = QLabel("No image chosen yet, ITZ EMPTEE")
        self.img_label.setObjectName("hint")
        self.part_edit = QLineEdit()
        self.part_edit.setPlaceholderText("partition: boot, recovery, vbmeta (heimdall: BOOT, RECOVERY)")

        def btn(text, fn):
            b = QPushButton(text)
            b.clicked.connect(fn)
            return b

        detect = QHBoxLayout()
        detect.addWidget(self.fb_combo, 1)
        detect.addWidget(btn("Detect fastboot, WERE U?", self.fb_detect))
        detect.addWidget(btn("Detect heimdall, WERE U?", lambda: self.cmd("heimdall detect", heimdall, "detect")))

        info = QHBoxLayout()
        info.addWidget(btn("getvar all, TELL ME UR SECRETZ", lambda: self.fb("getvar all, TELL ME UR SECRETZ", "getvar", "all")))
        info.addWidget(btn("Print PIT (heimdall), SHOW ME",
                           lambda: self.cmd("heimdall print-pit", heimdall, "print-pit", "--no-reboot")))
        info.addWidget(btn("fastboot reboot, NAP TIEM", lambda: self.fb("fastboot reboot, NAP TIEM", "reboot")))

        flash = QHBoxLayout()
        flash.addWidget(btn("Flash (fastboot), ZOOM ZOOM", self.fb_flash))
        flash.addWidget(btn("Boot only (no flash), JUST PEEKIN", self.fb_boot))
        flash.addWidget(btn("Flash (heimdall), ZOOM ZOOM", self.hd_flash))

        slots = QHBoxLayout()
        slots.addWidget(btn("Show slot, WHICH ONE?",
                            lambda: self.fb("fastboot getvar current-slot", "getvar", "current-slot")))
        slots.addWidget(btn("Slot A, PIK A", lambda: self.set_slot("a")))
        slots.addWidget(btn("Slot B, PIK B", lambda: self.set_slot("b")))

        danger = QHBoxLayout()
        erase = btn("! Erase partition, NOOO DONT", self.fb_erase)
        unlock = btn("! Unlock bootloader, SRSLY??", self.fb_unlock)
        for b in (erase, unlock):
            b.setObjectName("danger")
            danger.addWidget(b)

        v = QVBoxLayout()
        v.setSpacing(8)
        v.addLayout(detect)
        v.addLayout(info)
        v.addWidget(self.part_edit)
        v.addWidget(btn("Choose image, PIK ONE", self.choose_image))
        v.addWidget(self.img_label)
        v.addLayout(flash)
        v.addLayout(slots)
        v.addLayout(danger)
        v.addStretch(1)
        page = QWidget()
        page.setLayout(v)
        return page

    def fb(self, desc, *args):
        """Run a fastboot command, targeting the selected fastboot device if any."""
        s = self.fb_combo.currentText()
        self.cmd(desc, fastboot, *(["-s", s] if s else []), *args)

    def fb_detect(self):
        self.log("› fastboot devices")
        self.run_task(fastboot, self.on_fb_devices, "devices")

    def on_fb_devices(self, result):
        if isinstance(result, Exception):
            self.status(f"Error: {result}")
            return
        serials = [l.split()[0] for l in result[1].splitlines() if l.strip() and "\t" in l]
        self.fb_combo.clear()
        self.fb_combo.addItems(serials)
        self.log(result[1] or "(no fastboot devices)")
        self.status(f"{len(serials)} fastboot device(s).")

    def choose_image(self):
        path, _ = QFileDialog.getOpenFileName(self, "Choose an image", str(Path.home()),
                                              "Images (*.img *.bin *.tar *.md5 *.lz4);;All files (*)")
        if path:
            self.img_path = path
            self.img_label.setText(Path(path).name)

    def part_and_image(self, need_image=True):
        """Validated (partition, image path) or None."""
        part = self.part_edit.text().strip()
        if not SAFE_NAME.match(part):
            self.status("Enter a valid partition name (letters, digits, _ . only).")
            return None
        if need_image and not (self.img_path and Path(self.img_path).is_file()):
            self.status("Choose an image file first.")
            return None
        return part, self.img_path

    def fb_flash(self):
        pi = self.part_and_image()
        if pi and self.confirm("Flash", f"fastboot flash {pi[0]} with {Path(pi[1]).name}?"):
            self.fb(f"fastboot flash {pi[0]}", "flash", pi[0], pi[1])

    def fb_boot(self):
        if not (self.img_path and Path(self.img_path).is_file()):
            self.status("Choose an image file first.")
        elif self.confirm("Boot", f"Boot {Path(self.img_path).name} without flashing?"):
            self.fb("fastboot boot", "boot", self.img_path)

    def hd_flash(self):
        pi = self.part_and_image()
        if pi and self.confirm("Flash", f"heimdall flash {pi[0]} with {Path(pi[1]).name}?"):
            self.cmd(f"heimdall flash {pi[0]}", heimdall, "flash", f"--{pi[0]}", pi[1])

    def fb_erase(self):
        pi = self.part_and_image(need_image=False)
        if pi and self.typed_confirm("Erase partition", f"This ERASES partition '{pi[0]}'.", pi[0]):
            self.fb(f"fastboot erase {pi[0]}", "erase", pi[0])

    def fb_unlock(self):
        if self.typed_confirm("Unlock bootloader",
                              "This WIPES all data and may void your warranty. "
                              "(Samsung phones use the OEM unlock toggle instead.)", "UNLOCK"):
            self.fb("fastboot flashing unlock", "flashing", "unlock")

    # -- chipset tab: Qualcomm EDL, MediaTek BROM, Unisoc, plus a custom command box --
    def build_chipset_tab(self):
        def btn(text, fn):
            b = QPushButton(text)
            b.clicked.connect(fn)
            return b

        hint = QLabel("These modes need no USB debugging. Put the phone in the mode first "
                      "(model-specific key combo or test point). Raw USB access usually "
                      "needs udev rules - see each tool's docs.")
        hint.setObjectName("hint")
        hint.setWordWrap(True)

        # edl (Qualcomm) and mtk (mtkclient) share the same r/w/printgpt/reset syntax
        self.chip_part = QLineEdit()
        self.chip_part.setPlaceholderText("partition, e.g. boot  (image comes from the Flash tab)")
        v = QVBoxLayout()
        v.setSpacing(8)
        v.addWidget(hint)
        v.addWidget(btn("⌕ Detect USB mode (lsusb), WATZ PLUGGD IN?",
                        lambda: self.cmd("lsusb", detect_usb)))
        v.addWidget(btn("Fastboot → EDL (fastboot oem edl), PLZ",
                        lambda: self.fb("fastboot oem edl", "oem", "edl")))
        v.addWidget(self.chip_part)
        for tool, name in (("edl", "Qualcomm EDL"), ("mtk", "MediaTek")):
            row = QHBoxLayout()
            row.addWidget(QLabel(name))
            row.addWidget(btn("printgpt, SHOW TABLE", lambda _=False, t=tool: self.cmd(f"{t} printgpt", run_long, t, "printgpt")))
            row.addWidget(btn("Read, COPY IT", lambda _=False, t=tool: self.chip_read(t)))
            w = btn("Write, DANGR", lambda _=False, t=tool: self.chip_write(t))
            w.setObjectName("danger")
            row.addWidget(w)
            row.addWidget(btn("Reset, BOOP", lambda _=False, t=tool: self.cmd(f"{t} reset", run_long, t, "reset")))
            v.addLayout(row)

        # Huawei / Kirin: key combos + fastboot OEM queries + unlock with a code you own
        hw = QLabel("Huawei / Kirin: eRecovery = Vol Up + Power · dload (SD card "
                    "dload/UPDATE.APP) = Vol Up + Vol Down + Power · fastboot = Vol Down + USB")
        hw.setObjectName("hint")
        hw.setWordWrap(True)
        v.addWidget(hw)
        hrow = QHBoxLayout()
        for text, a in (("bootinfo", ["oem", "get-bootinfo"]),
                        ("model", ["oem", "get-product-model"]),
                        ("build", ["oem", "get-build-number"])):
            hrow.addWidget(btn(f"Huawei {text}, O RLY",
                               lambda _=False, a=a: self.fb("fastboot " + " ".join(a), *a)))
        v.addLayout(hrow)
        self.unlock_code = QLineEdit()
        self.unlock_code.setPlaceholderText("16-digit Huawei unlock code")
        unlock = btn("! Unlock, SRSLY??", self.hw_unlock)
        unlock.setObjectName("danger")
        urow = QHBoxLayout()
        urow.addWidget(self.unlock_code, 1)
        urow.addWidget(unlock)
        v.addLayout(urow)

        # custom command: any supported tool, arguments split like a shell would
        self.tool_combo = QComboBox()
        self.tool_combo.addItems(CUSTOM_TOOLS)
        self.tool_args = HistoryLineEdit()
        self.tool_args.setPlaceholderText("arguments, e.g. --loader=prog.mbn printgpt")
        self.tool_args.returnPressed.connect(self.run_custom)
        crow = QHBoxLayout()
        crow.addWidget(self.tool_combo)
        crow.addWidget(self.tool_args, 1)
        crow.addWidget(btn("Run, DO IT", self.run_custom))
        v.addWidget(QLabel("Custom command, DO WAT U WANT:"))
        v.addLayout(crow)
        v.addStretch(1)
        page = QWidget()
        page.setLayout(v)
        return page

    def hw_unlock(self):
        code = self.unlock_code.text().strip()
        if not re.fullmatch(r"\d{16}", code):
            self.status("Huawei unlock codes are exactly 16 digits.")
        elif self.typed_confirm("Huawei unlock", "This WIPES all data and may void your "
                                "warranty.", "UNLOCK"):
            self.fb("fastboot oem unlock ****************", "oem", "unlock", code)

    def chip_part_name(self):
        part = self.chip_part.text().strip()
        if not SAFE_NAME.match(part):
            self.status("Enter a valid partition name (letters, digits, _ . only).")
            return None
        return part

    def chip_read(self, tool):
        """Back up a partition to ~/odin-backups (safe: read only)."""
        part = self.chip_part_name()
        if part:
            out = backup_folder() / f"{part}-{datetime.now():%Y%m%d-%H%M%S}.img"
            self.cmd(f"{tool} read {part} -> {out}", run_long, tool, "r", part, str(out))

    def chip_write(self, tool):
        part = self.chip_part_name()
        if not part:
            return
        if not (self.img_path and Path(self.img_path).is_file()):
            self.status("Choose an image on the Flash tab first.")
        elif self.typed_confirm(f"{tool} write", f"This OVERWRITES '{part}' with "
                                f"{Path(self.img_path).name}. Back it up first.", part):
            self.cmd(f"{tool} write {part}", run_long, tool, "w", part, self.img_path)

    def run_custom(self):
        tool = self.tool_combo.currentText()
        try:
            parts = shlex.split(self.tool_args.text())
        except ValueError as e:
            self.status(f"Bad arguments: {e}")
            return
        self.tool_args.remember(self.tool_args.text().strip())
        self.cmd(f"{tool} {' '.join(shlex.quote(p) for p in parts)}", run_long, tool, *parts)

    # -- misc tab: remote control, display tweaks, dev toggles, host shortcuts --
    KEYS = [("Home", 3), ("Back", 4), ("Recents", 187), ("Power", 26),
            ("Vol +", 24), ("Vol -", 25), ("Wake", 224), ("Sleep", 223)]
    TOGGLES = [("Show touches", "settings put system show_touches {}", "1", "0"),
               ("Pointer location", "settings put system pointer_location {}", "1", "0"),
               ("Stay awake while charging", "settings put global stay_on_while_plugged_in {}",
                "7", "0")]
    ANIM_KEYS = ("window_animation_scale", "transition_animation_scale",
                 "animator_duration_scale")

    def build_misc_tab(self):
        def title(text):
            lbl = QLabel(text)
            f = lbl.font()
            f.setBold(True)
            lbl.setFont(f)
            return lbl

        def hint(text):
            lbl = QLabel(text)
            lbl.setObjectName("hint")
            lbl.setWordWrap(True)
            return lbl

        v = QVBoxLayout()
        v.setSpacing(8)

        # remote control: hardware keys, typing, URLs, launching apps
        v.addWidget(title("Remote control, PUPPET MODE"))
        keys = QGridLayout()
        for i, (label, code) in enumerate(self.KEYS):
            b = self.device_button(label)
            b.clicked.connect(lambda _=False, l=label, c=code:
                              self.shell_cmd(f"key {l}", f"input keyevent {c}"))
            keys.addWidget(b, i // 4, i % 4)
        v.addLayout(keys)

        self.misc_text = QLineEdit()
        self.misc_text.setPlaceholderText("text to type on the phone (ASCII only)")
        self.misc_text.returnPressed.connect(self.misc_send_text)
        send = self.device_button("Type it, TIPPY TAP")
        send.clicked.connect(self.misc_send_text)
        self.misc_url = QLineEdit()
        self.misc_url.setPlaceholderText("https://example.com")
        self.misc_url.returnPressed.connect(self.misc_open_url)
        openb = self.device_button("Open URL, GO GO")
        openb.clicked.connect(self.misc_open_url)
        self.misc_pkg = QLineEdit()
        self.misc_pkg.setPlaceholderText("package to launch, e.g. com.android.settings")
        self.misc_pkg.returnPressed.connect(self.misc_launch_app)
        launch = self.device_button("Launch app, ZOOM")
        launch.clicked.connect(self.misc_launch_app)
        for edit, button in ((self.misc_text, send), (self.misc_url, openb),
                             (self.misc_pkg, launch)):
            row = QHBoxLayout()
            row.addWidget(edit, 1)
            row.addWidget(button)
            v.addLayout(row)

        # display: density, resolution, animation speed
        v.addWidget(title("Display, SQUISH & STRETCH"))
        v.addWidget(hint("Changes stay until you reset them - the Reset buttons put the "
                         "phone back to its real values."))
        self.misc_dpi = QSpinBox()
        self.misc_dpi.setRange(72, 800)
        self.misc_dpi.setValue(420)
        self.misc_dpi.setSuffix(" dpi")
        dpi_set = self.device_button("Set density, SET")
        dpi_set.clicked.connect(lambda _=False: self.misc_density(False))
        dpi_reset = self.device_button("Reset, UNDO")
        dpi_reset.clicked.connect(lambda _=False: self.misc_density(True))
        self.misc_size = QLineEdit()
        self.misc_size.setPlaceholderText("resolution, e.g. 1080x2400")
        size_set = self.device_button("Set size, SET")
        size_set.clicked.connect(lambda _=False: self.misc_resolution(False))
        size_reset = self.device_button("Reset, UNDO")
        size_reset.clicked.connect(lambda _=False: self.misc_resolution(True))
        show = self.device_button("Show current, O RLY")
        show.clicked.connect(lambda _=False: self.shell_cmd("wm size; wm density",
                                                            "wm size; wm density"))
        row = QHBoxLayout()
        for w in (self.misc_dpi, dpi_set, dpi_reset):
            row.addWidget(w)
        row.addStretch(1)
        v.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(self.misc_size, 1)
        row.addWidget(size_set)
        row.addWidget(size_reset)
        v.addLayout(row)
        v.addWidget(show)
        self.misc_anim = QComboBox()
        for label, val in (("Off (fastest)", "0"), ("0.5x", "0.5"), ("1x (normal)", "1"),
                           ("2x", "2"), ("5x (slow-mo)", "5")):
            self.misc_anim.addItem(label, val)
        self.misc_anim.setCurrentIndex(2)
        anim = self.device_button("Apply animation speed, WHEEE")
        anim.clicked.connect(self.misc_animation)
        row = QHBoxLayout()
        row.addWidget(QLabel("Animations"))
        row.addWidget(self.misc_anim, 1)
        row.addWidget(anim)
        v.addLayout(row)

        # developer toggles
        v.addWidget(title("Dev toggles, SWITCHEROO"))
        for label, tmpl, on, off in self.TOGGLES:
            row = QHBoxLayout()
            row.addWidget(QLabel(label), 1)
            for text, val in (("On", on), ("Off", off)):
                b = self.device_button(text)
                b.clicked.connect(lambda _=False, l=label, t=tmpl, x=val, s=text:
                                  self.shell_cmd(f"{l}: {s}", t.format(x)))
                row.addWidget(b)
            v.addLayout(row)

        # battery
        v.addWidget(title("Battery, JUICE"))
        row = QHBoxLayout()
        report = self.device_button("Battery report, HOW LOW?")
        report.clicked.connect(lambda _=False: self.shell_cmd("dumpsys battery",
                                                              "dumpsys battery"))
        reset = self.device_button("Reset battery overrides, UNPLUG")
        reset.clicked.connect(lambda _=False: self.shell_cmd("dumpsys battery reset",
                                                             "dumpsys battery reset"))
        row.addWidget(report)
        row.addWidget(reset)
        v.addLayout(row)

        # host shortcuts (no phone needed)
        v.addWidget(title("This computer, HOOMAN STUFF"))
        copy = QPushButton("Copy device info, CTRL+C")
        copy.clicked.connect(self.misc_copy_info)
        v.addWidget(copy)
        row = QHBoxLayout()
        for label, folder in (("Backups", backup_folder), ("Logs", log_folder),
                              ("Pictures", lambda: Path.home() / "Pictures"),
                              ("Videos", lambda: Path.home() / "Videos")):
            b = QPushButton(f"Open {label}, PEEK")
            b.clicked.connect(lambda _=False, f=folder: self.misc_open_folder(f()))
            row.addWidget(b)
        v.addLayout(row)
        v.addStretch(1)
        page = QWidget()
        page.setLayout(v)
        return page

    def shell_cmd(self, desc, remote):
        """Run one shell command string on the selected phone."""
        serial = self.serial()
        if serial:
            self.cmd(desc, adb_long, "-s", serial, "shell", remote)

    def misc_send_text(self):
        text = self.misc_text.text()
        if not text:
            return
        if not text.isascii():
            self.status("'input text' only handles plain ASCII, SORRY.")
            return
        self.shell_cmd("type text", "input text " + shlex.quote(text.replace(" ", "%s")))
        self.misc_text.clear()

    def misc_open_url(self):
        url = self.misc_url.text().strip()
        if not url:
            return
        if not re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", url):
            url = "https://" + url
        self.shell_cmd(f"open {url}", "am start -a android.intent.action.VIEW -d "
                       + shlex.quote(url))

    def misc_launch_app(self):
        pkg = self.misc_pkg.text().strip()
        if not SAFE_NAME.match(pkg):
            self.status("Enter a valid package name (letters, digits, _ . only).")
            return
        self.shell_cmd(f"launch {pkg}",
                       f"monkey -p {pkg} -c android.intent.category.LAUNCHER 1")

    def misc_density(self, reset):
        if reset:
            self.shell_cmd("wm density reset", "wm density reset")
        else:
            dpi = self.misc_dpi.value()
            if self.confirm("Change density", f"Set screen density to {dpi} dpi?"):
                self.shell_cmd(f"wm density {dpi}", f"wm density {dpi}")

    def misc_resolution(self, reset):
        if reset:
            self.shell_cmd("wm size reset", "wm size reset")
            return
        size = self.misc_size.text().strip()
        if not re.fullmatch(r"\d{3,4}x\d{3,4}", size):
            self.status("Resolution looks like 1080x2400.")
        elif self.confirm("Change resolution", f"Set screen size to {size}?"):
            self.shell_cmd(f"wm size {size}", f"wm size {size}")

    def misc_animation(self):
        val = self.misc_anim.currentData()
        self.shell_cmd(f"animation scale {val}x",
                       "; ".join(f"settings put global {k} {val}" for k in self.ANIM_KEYS))

    def misc_copy_info(self):
        QApplication.clipboard().setText(self.info_label.text())
        self.status("Device info copied, KTHX")

    def misc_open_folder(self, folder):
        folder.mkdir(exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    # -- helpers --
    def run_task(self, fn, slot, *args):
        """Start fn in the background; call slot(result) on the UI thread when done."""
        self.launch(fn, slot, args, busy=True)

    def run_quiet(self, fn, slot, *args):
        """Same, but without the walking cat (used by auto-detect)."""
        self.launch(fn, slot, args, busy=False)

    def launch(self, fn, slot, args, busy):
        task = Task(fn, *args)
        self._tasks.add(task)
        if busy:
            self.busy += 1

        def finished(result):
            self._tasks.discard(task)
            if busy:
                self.busy -= 1
            slot(result)

        task.signals.done.connect(finished)
        self.pool.start(task)

    def set_buttons(self, enabled):
        for w in self.device_widgets:
            w.setEnabled(enabled)

    def status(self, msg):
        self.statusBar().showMessage(f"{msg}  =^.^=")

    def serial(self):
        return self.combo.currentData() or ""

    def on_cmd(self, result):
        """Generic handler for (code, output) results: show last line, re-enable buttons."""
        if isinstance(result, Exception):
            self.status(f"Error: {result}")
            self.sfx.play("oops")
        else:
            code, out = result[0], result[1]
            if out:
                self.log(out)
            last = out.splitlines()[-1] if out else "Done."
            self.status(last if code == 0 else f"Failed: {last}")
            self.play_meow() if code == 0 else self.sfx.play("oops")
        self.set_buttons(bool(self.serial()))

    # -- device list --
    def refresh(self):
        if not self.keep_status:
            self.status("Sniffin for devicez...")
        self.refresh_btn.setEnabled(False)
        self.run_task(list_devices, self.on_devices)

    def clear_device(self):
        self.combo.blockSignals(True)
        self.combo.clear()
        self.combo.blockSignals(False)
        self.model_label.setText("Model: -")
        self.info_label.setText("No device.")
        self.set_buttons(False)

    def on_devices(self, result):
        keep, self.keep_status = self.keep_status, False
        self.last_snapshot = None if isinstance(result, Exception) else tuple(result)
        previous = self.serial()
        self.refresh_btn.setEnabled(True)
        self.clear_device()

        if isinstance(result, Exception):
            self.status(f"Error: {result}")
            return
        usable = [(s, st) for s, st in result if st in USABLE_STATES]
        if usable:
            self.combo.blockSignals(True)
            for serial, state in usable:
                self.combo.addItem(serial if state == "device" else f"{serial}  [{state}]", serial)
            idx = self.combo.findData(previous)      # keep the phone you had selected
            self.combo.setCurrentIndex(max(idx, 0))
            self.combo.blockSignals(False)
            self.update_info()
            self.sfx.play("chime")
            odd = next(((s, st) for s, st in usable if st != "device"), None)
            if odd and len(usable) == 1:
                self.status(STATE_HINTS[odd[1]])
            elif not keep:
                self.status(f"{len(usable)} device(s) ready, I CAN HAZ")
        elif result:                                 # adb sees something we can't use
            serial, state = result[0]
            self.status(f"{serial}: {STATE_HINTS.get(state, 'state ' + state + ' - not usable by adb')}")
        elif not keep:
            self.status("No device found, NOOO... enable USB debugging and plug it in, PLZ.")

    # -- device info (also fills the header) --
    def update_info(self):
        serial = self.serial()
        if not serial:
            return
        self.model_label.setText("Model: ...")
        self.run_task(get_info, self.on_info, serial)

    def on_info(self, result):
        if isinstance(result, Exception):
            self.status(f"Error: {result}")
            self.model_label.setText("Model: ?")
            self.set_buttons(bool(self.serial()))
            return
        serial, header, text = result
        if serial == self.serial():              # ignore stale answers
            self.model_label.setText(f"Model: {header}")
            self.info_label.setText(text)
            self.set_buttons(True)

    # -- reboot --
    def confirm_reboot(self, label, args):
        serial = self.serial()
        if not serial:
            self.status("No device selected, WERE IZ PHONE?")
            return
        ok = QMessageBox.question(
            self, "U SURE? =^.^=",
            f"{label.split(' ', 1)[1].split(',')[0]} on {self.model_label.text().removeprefix('Model: ')} "
            f"({serial})?")
        if ok != QMessageBox.StandardButton.Yes:
            return
        self.set_buttons(False)
        self.status(f"{label} ...")
        self.run_task(reboot, self.on_reboot, serial, args)

    def on_reboot(self, result):
        if isinstance(result, Exception) or result[0] != 0:
            self.on_cmd(result)                  # show the error, keep the device
            return
        args = result[2]
        msg = "Command sent, KTHXBAI."
        if "download" in args:
            msg += " On the warning screen, press Volume Up, KTHXBAI!"
        self.clear_device()                      # device is going away
        self.last_snapshot = ()                  # auto-detect picks it up again when it returns
        self.hold_until = time.monotonic() + 10  # ...but stays quiet while it reboots
        self.status(msg)
        self.play_meow()

    # -- tools --
    def install_apk(self, path=None):
        serial = self.serial()
        if serial and not path:
            path, _ = QFileDialog.getOpenFileName(self, "Choose an APK", str(Path.home()),
                                                  "APK files (*.apk)")
        if not serial or not path:
            if not serial:
                self.status("No device selected, WERE IZ PHONE?")
            return
        ok = QMessageBox.question(self, "Install APK", f"Install {Path(path).name} on {serial}?")
        if ok != QMessageBox.StandardButton.Yes:
            return
        self.set_buttons(False)
        self.status("Installing... (can take a while)")
        self.run_task(adb_long, self.on_cmd, "-s", serial, "install", "-r", path)

    def take_screenshot(self):
        serial = self.serial()
        if serial:
            self.set_buttons(False)
            self.status("Taking screenshot...")
            self.run_task(screenshot, self.on_cmd, serial)

    # ===== extras: auto-detect, live logcat, mirror/record/pair, theme, tray, sound =====
    def poll(self):
        """Auto-detect tick (every 3 s): look for phones without disturbing running commands."""
        if self.poll_busy or self.busy or not self.auto_box.isChecked():
            return
        self.poll_busy = True
        self.run_quiet(poll_probe, self.on_poll)

    def on_poll(self, result):
        self.poll_busy = False
        if isinstance(result, Exception):
            return
        devs, usb, fb = result
        label = "" if usb.startswith("No known") else "USB: " + " | ".join(usb.splitlines())
        self.usb_label.setText(label[:140])
        if time.monotonic() < self.hold_until:           # just rebooted a phone: stay quiet
            return
        if fb is not None and fb != self.last_fb:        # fastboot devices changed
            self.last_fb = fb
            current = self.fb_combo.currentText()
            self.fb_combo.clear()
            self.fb_combo.addItems(fb)
            if current in fb:
                self.fb_combo.setCurrentText(current)
            if fb:
                self.status(f"{len(fb)} fastboot device(s) found, I CAN HAZ")
        if devs is not None and tuple(devs) != self.last_snapshot:
            self.on_devices(devs)

    # -- live logcat --
    def set_live_button(self, on):
        self.live_btn.blockSignals(True)
        self.live_btn.setChecked(on)
        self.live_btn.blockSignals(False)

    def toggle_live(self, on):
        if not on:
            self.stop_live()
            return
        serial = self.serial()
        if not serial:
            self.status("No device selected, WERE IZ PHONE?")
            self.set_live_button(False)
            return
        self.live_buf = ""
        proc = QProcess(self)
        proc.setProgram("adb")
        proc.setArguments(["-s", serial, "logcat", "-v", "threadtime"])
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.readyReadStandardOutput.connect(self.on_live_data)
        proc.finished.connect(self.on_live_done)
        proc.errorOccurred.connect(self.on_live_error)
        self.live_proc = proc
        proc.start()
        self.status("Live logcat running, STREEM")

    def on_live_data(self):
        proc = self.live_proc
        if proc is None:
            return
        text = bytes(proc.readAllStandardOutput()).decode("utf-8", "replace")
        parts = (self.live_buf + text).split("\n")
        self.live_buf = parts.pop()
        needle = self.live_filter.text().strip().lower()
        shown = []
        for line in parts:
            line = line.rstrip("\r")
            self.live_lines.append(line)
            if not needle or needle in line.lower():
                shown.append(line)
        if shown:
            self.live_view.appendPlainText("\n".join(shown))

    def refilter_live(self):
        needle = self.live_filter.text().strip().lower()
        self.live_view.setPlainText(
            "\n".join(l for l in self.live_lines if not needle or needle in l.lower()))

    def stop_live(self):
        proc, self.live_proc = self.live_proc, None
        if proc is not None:
            proc.terminate()
            if not proc.waitForFinished(800):
                proc.kill()
                proc.waitForFinished(500)
            proc.deleteLater()
            self.status("Live logcat stopped, KTHXBAI")
        self.set_live_button(False)

    def on_live_done(self, *_):
        if self.live_proc is None:          # we stopped it ourselves
            return
        self.on_live_data()                 # drain whatever adb printed last
        tail, self.live_buf = self.live_buf.strip(), ""
        if tail:
            self.live_lines.append(tail)
            self.live_view.appendPlainText(tail)
        last = self.live_lines[-1] if self.live_lines else ""
        self.live_proc = None               # adb ended on its own
        self.set_live_button(False)
        self.status(f"Live logcat ended: {last[:100]}" if last
                    else "Live logcat ended - phone gone?")

    def on_live_error(self, err):
        if self.live_proc is None:
            return
        self.live_proc = None
        self.set_live_button(False)
        if err == QProcess.ProcessError.FailedToStart:
            self.status("adb not found - install android-tools")
        else:
            self.status(f"Live logcat error: {err}")

    def save_live(self):
        if not self.live_lines:
            self.status("Nothing captured yet, ITZ EMPTEE")
            return
        path = log_folder() / f"live-logcat-{datetime.now():%Y%m%d-%H%M%S}.txt"
        path.write_text("\n".join(self.live_lines))
        self.status(f"Saved {path}")

    # -- mirror / record / pair / pull / slots --
    def launch_scrcpy(self):
        serial = self.serial()
        if not serial:
            return
        if not shutil.which("scrcpy"):
            self.status("scrcpy not found - install scrcpy")
            return
        QProcess.startDetached("scrcpy", ["-s", serial])
        self.status("scrcpy started, SHOW OFF")

    def record_clicked(self):
        serial = self.serial()
        if serial:
            secs = self.rec_secs.value()
            self.cmd(f"record screen for {secs}s (keep it plugged in)", record_screen, serial, secs)

    def pair_device(self):
        addr, code = self.pair_addr.text().strip(), self.pair_code.text().strip()
        if not addr or addr.startswith("-") or ":" not in addr:
            self.status("Enter the pairing address as IP:port.")
            return
        if not re.fullmatch(r"\d{6}", code):
            self.status("The pairing code is 6 digits.")
            return
        self.cmd(f"adb pair {addr} ******", adb, "pair", addr, code)

    def pull_apk_clicked(self):
        serial, item = self.serial(), self.pkg_list.currentItem()
        if not serial or not item:
            self.status("Select a package first, PLZ.")
            return
        pkg = item.text()
        if not SAFE_NAME.match(pkg):
            self.status("Refusing odd package name.")
            return
        dest = QFileDialog.getExistingDirectory(self, "Save APK into folder", str(Path.home()))
        if dest:
            self.cmd(f"pull APK {pkg}", pull_apk, serial, pkg, dest)

    def set_slot(self, slot):
        if self.confirm("Set active slot", f"Make slot {slot.upper()} the active slot?"):
            self.fb(f"fastboot set_active {slot}", "set_active", slot)

    # -- console export, drag and drop --
    def save_console(self):
        default = str(log_folder() / f"console-{datetime.now():%Y%m%d-%H%M%S}.txt")
        path, _ = QFileDialog.getSaveFileName(self, "Save console", default, "Text files (*.txt)")
        if path:
            Path(path).write_text(self.console.toPlainText())
            self.status(f"Saved {path}")

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        for url in event.mimeData().urls():
            path = url.toLocalFile()
            suffix = Path(path).suffix.lower()
            if suffix == ".apk":
                self.install_apk(path)
                return
            if suffix in (".img", ".bin", ".tar", ".md5", ".lz4"):
                self.img_path = path
                self.img_label.setText(Path(path).name)
                self.status(f"Image chosen: {Path(path).name} - set a partition on the Flash tab")
                return
        self.status("Drop an .apk to install or an .img/.bin to flash, PLZ.")

    # -- looks: theme, paws, walking cat, sound --
    def paint_paws(self):
        t = self.THEMES[self.theme]
        for i, b in enumerate(self.findChildren(QPushButton)):
            color = {"primary": t["primary"], "danger": t["danger"]}.get(b.objectName(), t["paw"])
            b.setIcon(QIcon(paw_pixmap(16, color, 20 if i % 2 else -20)))
            b.setIconSize(QSize(16, 16))

    def toggle_theme(self):
        self.theme = "dark" if self.theme == "pink" else "pink"
        self.setStyleSheet(self.THEMES[self.theme]["style"])
        self.paint_paws()
        self.save_prefs()

    def save_prefs(self, *_):
        save_settings({"theme": self.theme, "auto": self.auto_box.isChecked(),
                       "sound": self.sound_box.isChecked(), "tray": self.tray_box.isChecked(),
                       "cat": self.cat_box.isChecked(), "music": self.music_box.isChecked(),
                       "music_vol": self.music_slider.value(), "sfx_vol": self.sfx_slider.value()})

    def play_meow(self):
        self.sfx.play("meow")

    def on_cat_toggle(self, on):
        self.cat.setVisible(on)
        if on:
            self.cat.raise_()

    def on_sound_toggle(self, on):
        self.sfx.enabled = on
        if not on:
            for fx in self.sfx.effects.values():
                fx.stop()

    def on_music_toggle(self, on):
        if on:
            self.start_music()
        elif self.sfx.music is not None:
            self.sfx.music.stop()

    def start_music(self):
        """Play the soft lullaby (it is composed on first use, in the background)."""
        if QSoundEffect is None:
            return
        if self.sfx.music is not None:
            self.sfx.music.play()
        else:
            self.run_quiet(make_lullaby, self.on_music_ready, str(self.sfx.dir / "lullaby.wav"))

    def on_music_ready(self, result):
        if isinstance(result, Exception) or QSoundEffect is None:
            return
        if self.sfx.music is None:
            fx = QSoundEffect(self)
            fx.setSource(QUrl.fromLocalFile(result))
            fx.setLoopCount(-2)                  # loop forever
            fx.setVolume(self.sfx.music_volume)
            self.sfx.music = fx
        if self.music_box.isChecked():
            self.sfx.music.play()

    def walk_step(self):
        if self.busy > 0:
            self.walk_pos = (self.walk_pos + 1) % 70
            face = "=^.^=/" if self.walk_pos % 2 else "=^.^=\\"
            self.walker.setText(" " * self.walk_pos + face + "  ~")
        elif self.walker.text():
            self.walker.setText("")

    # -- tray icon --
    def setup_tray(self):
        self.tray = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(QApplication.windowIcon(), self)
        menu = QMenu()
        menu.addAction("Show / hide, PEEKABOO", self.toggle_visible)
        menu.addAction("Quit, KTHXBAI", self.quit_app)
        self.tray_menu = menu                # keep a reference
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self.on_tray)
        self.tray.show()

    def on_tray(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.toggle_visible()

    def toggle_visible(self):
        if self.isVisible():
            self.hide()
        else:
            self.show()
            self.raise_()
            self.activateWindow()

    def quit_app(self):
        self.stop_live()
        QApplication.quit()

    def closeEvent(self, event):
        if self.tray_box.isChecked() and self.tray is not None and self.tray.isVisible():
            event.ignore()                   # keep running in the tray
            self.hide()
            return
        self.stop_live()
        event.accept()
        QApplication.quit()

    # -- wireless adb --
    def wifi_enable(self):
        serial = self.serial()
        if serial:
            self.set_buttons(False)
            self.status("Enabling Wi-Fi mode...")
            self.run_task(adb, self.on_cmd, "-s", serial, "tcpip", "5555")

    def target_ip(self):
        """Validated host[:port] from the input box, or None."""
        t = self.ip_edit.text().strip()
        if not t or t.startswith("-"):           # never let input look like an adb option
            self.status("Enter the phone's IP address first.")
            return None
        return t if ":" in t else t + ":5555"

    def wifi_connect(self):
        target = self.target_ip()
        if target:
            self.status(f"Connecting to {target}...")
            self.run_task(adb, self.after_wifi, "connect", target)

    def wifi_disconnect(self):
        target = self.target_ip()
        if target:
            self.run_task(adb, self.after_wifi, "disconnect", target)

    def after_wifi(self, result):
        self.on_cmd(result)
        self.keep_status = True                  # keep the connect/disconnect message
        self.refresh()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)  # the window decides (tray mode keeps running)
    app.setDesktopFileName("mochis-toolbox")   # lets KDE/Wayland match the window to the .desktop file
    icon = next((p for p in ICON_CANDIDATES if p.is_file()), None)
    if icon:
        app.setWindowIcon(QIcon(str(icon)))
    win = Window()
    win.show()
    sys.exit(app.exec())
