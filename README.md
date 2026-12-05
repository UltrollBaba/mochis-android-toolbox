# Mochi's ToolBox -The Ultimate ToolBox For Linux- (Beta 0.7)

This project was built on an Arch ThinkCentre E93z, But it's mostly a script with a cute GUI and a pet cat so It'll work on most Linux distros i hope-  

A kawaii and dummy desktop GUI for the stuff you do to Android phones all the time: reboot into
Download / EDL / Recovery / Bootloader, read device info, manage apps and files, grab logs,
flash images, and poke Qualcomm / MediaTek / Huawei devices that don't even boot Android because EDL is a pain in the a*s...

AND YES THIS IS VIBECODED DONT HATE ON THE PROJECT AND DONT BULLY ME.

It is a front-end: it runs the real tools (`adb`, `fastboot`, `heimdall`, `edl`, `mtk`, …)
for you and shows their output. **Nothing is bundled** - you install the tools you need.

![Rebootz tab, pink theme](screenshots/pink.png)
![Miscz tab, dark theme](screenshots/dark.png)

> ##  Use at your own risk
> Flashing, erasing, unlocking bootloaders and writing partitions can **brick your phone!!!** I AM NOT RESPONSIBLE AT ANY SORT OF DEAD SD CARDS AND DEAD PHONES.
> wipe your data, and may void your warranty (Samsung Knox is permanent as you know, so i am not responsible for your 10 YEAR OLD J3 THAT SOMEHOW STILL HAS A WARRANTY.). Back up first (responsible,high five!),
> keep the battery charged(because mid flash kaboom: emergency software so.. charge.), and double-check every confirmation. Erase, unlock and
> partition-write ask you to type a confirmation word, and everything else asks yes/no -
> read what you are confirming. This software comes
> with no warranty (see [LICENSE](LICENSE)). Not affiliated with Samsung, Google, Qualcomm,
> MediaTek, Huawei or the authors of the tools it drives- (it would be horrible if they did it anyways)

## What's inside
Tools!!!11!1!!! (no shit sherlock)
| Tab | What it does |
|---|---|
| **Rebootz** | Reboot to Download (Samsung), EDL (Qualcomm), Recovery, Bootloader, Sideload, Fastbootd, normal, or power off | (edl works as i remember)
| **Info?** | Model, Android version, security patch, battery, bootloader lock state, Knox warranty bit, root check |
| **Toolz** | Install APKs (or drag & drop one in), screenshots, screen mirroring via scrcpy, screen recording, wireless ADB (tcpip + Android 11+ pairing) |
| **Shellz>** | Run `adb shell` commands with history, optional `su -c`, quick-command presets |
| **Pkgz** | List user/system apps, filter, uninstall (user 0) / disable / enable / clear data / force stop, pull APKs |
| **Filez** | Browse, push and pull files on the phone |
| **Logz** | Last 300 log lines, save full logcat, clear it, save a bugreport, live logcat with a text filter |
| **Flashh!** | `fastboot` flash / boot / erase / unlock / slot switching / `getvar all`, and `heimdall` flash / PIT |
| **Chipsetz** | Detect what's on USB (Qualcomm EDL, MediaTek BROM/Preloader, Unisoc, Samsung Download, fastboot); `edl` and `mtk` printgpt / read / write / reset; Huawei/Kirin helpers; a custom-command box |
| **Miscz** | Hardware keys, type text / open a URL / launch an app on the phone, density, resolution and animation speed, dev toggles (show touches, pointer location, stay awake), battery report, quick links to your backup/log folders |

Also: auto-detects phones every few seconds (adb states `device`, `recovery`, `sideload` and
`rescue`, plus fastboot and USB flash modes), pink and dark themes, optional tray mode, and a
cat that wanders around the window. All sounds and music are synthesized in code - there are
no audio files.

## Install

You need Python 3 and PySide6. Developed and tested on Linux with Python 3.14 and PySide6 6.12;
other versions are untested.

```bash
git clone https://github.com/UltrollBaba/mochis-android-toolbox
cd mochis-android-toolbox
pip install --user -r requirements.txt     # or your distro's pyside6 package
./install.sh                               # adds a launcher; no root needed
```

Or just run it in place: `python3 mochis-toolbox.py`.
Remove it again with `./install.sh --uninstall`.

### Tools it can drive

| Tool | Needed for | Arch package |
|---|---|---|
| `adb`, `fastboot` | most tabs | `android-tools` |
| `scrcpy` | screen mirroring | `scrcpy` |
| `heimdall` | Samsung Download mode flashing | `heimdall` |
| `edl` ([bkerler](https://github.com/bkerler/edl)) | Qualcomm EDL | AUR / pip |
| `mtk` ([mtkclient](https://github.com/bkerler/mtkclient)) | MediaTek BROM | AUR / pip |
| `spd_dump` | Unisoc | build from source |
| `lsusb` | USB mode detection | `usbutils` |

Missing tools only disable the feature that needs them; the app tells you what to install.

### USB permissions (Linux)

If a phone shows up as *no permissions* or fastboot/EDL tools can't open the device, you need
udev rules. For adb/fastboot see
[android-udev-rules](https://github.com/M0Rf30/android-udev-rules); for EDL and MediaTek see
the `edl` and `mtkclient` docs. Reload with `sudo udevadm control --reload-rules && sudo udevadm trigger`
and replug the phone.

## Where it saves things

| What | Where |
|---|---|
| Settings | `~/.config/mochi-toolbox/settings.json` |
| Partition backups (`edl` / `mtk` read) | `~/odin-backups/` |
| Logcat / bugreport | `~/odin-logs/` |
| Screenshots | `~/Pictures/` |
| Screen recordings | `~/Videos/` |

## Notes and limits

- Typing to the phone (Miscz) is ASCII only - that's an Android `input text` limitation.
- Recoveries differ a lot: many have no `logcat` or `dumpsys`, and sideload mode may allow
  little more than `adb sideload`. The app shows what the phone actually answered.
- Live logcat on a serial that doesn't exist waits forever; that's how `adb` behaves.
- Partition and package names are validated before they reach a command line.
  IT HAS A DAMN CAT KITTY CAT CAT CAT CAT CAT CAT CAT CAT CAT CAT
## Contributing

Issues and pull requests are welcome. Please include your phone model, chipset, the tool
versions you used, and the console output when reporting a bug.

## Credits

Made by Claude & Ultroll. Licensed under the [MIT License](LICENSE).
