# Scarlett CLI

Control a Focusrite Scarlett 4i4 4th Gen from the command line: load the presets Focusrite Control 2 has saved,
switch between two of them with one command, change single settings (gain, 48V, Air, mixer, routing, direct
monitoring), watch the front panel live, and update the firmware or reset the Scarlett, without opening the app.
An unofficial tool, not made or supported by Focusrite.

- **Proven on:** a Scarlett 4i4 4th Gen with firmware 2452, on macOS. Every command has been run against that
  real device, except the firmware update, firmware erase and factory reset (tested only against a pretend
  device); Auto Gain only as far as a "too quiet" result and a cancel, not a successful run.
- **Windows and Linux:** the tool installs and its tests pass, but it has **never talked to a real Scarlett** on
  either. See "Run from the source" for what is expected to stand in the way on each.
- **Other models are refused.** On a firmware version other than 2452 the tool reads but refuses to change
  anything unless you put `--allow-untested-firmware` before the command (see "Only tested on").
- **Focusrite Control 2 must be closed** while it runs: the two cannot share the device, and the tool refuses to
  start if the app is open.
- **Every change can be undone.** Each change is worked out and shown first (`-n` shows it without making it),
  the settings from before it are saved to a backup, and `undo` puts them back.

It talks to the Scarlett directly over USB, through the same control interface Focusrite Control 2 uses. It loads
the presets Focusrite Control 2 has already saved on the computer, and its own saved snapshots.

## Install

One line in a terminal, or one file to double-click. Either way you get the `scarlettcli` command, with Python
and libusb built in, so nothing else needs installing first.

**macOS or Linux**, in Terminal:

```bash
curl -fsSL https://raw.githubusercontent.com/JAMEZJB/ScarlettCLI/main/install.sh | sh
```

**Windows**, in PowerShell:

```text
irm https://raw.githubusercontent.com/JAMEZJB/ScarlettCLI/main/install.ps1 | iex
```

**Or download one file and double-click it**, from [the latest release](https://github.com/JAMEZJB/ScarlettCLI/releases/latest):

| System | File |
| --- | --- |
| macOS 11 or later, Apple Silicon and Intel | `ScarlettCLI-macOS.pkg` |
| Windows 10 or 11, 64-bit Intel/AMD | `ScarlettCLI-Windows-x64-setup.exe` |
| Linux, 64-bit Intel/AMD (Ubuntu 22.04, Debian 12 or later) | `scarlettcli-linux-amd64.deb` |

Then open a new terminal and run `scarlettcli doctor`. It prints what the tool can see (USB, drivers, the app)
and changes nothing.

- **The one-line commands** download the latest release for your computer and check it against the release's
  `SHA256SUMS` before installing. On macOS and Linux they install to `/usr/local/lib/scarlettcli`, with the command
  in `/usr/local/bin`, and ask for your password only if that folder needs it. On Windows they install for you
  alone, to `%LOCALAPPDATA%\Programs\scarlettcli`, and add that folder to your PATH; no administrator rights.
- **The double-click installers are not signed**, so the system warns the first time:
  - On a Mac, "cannot be opened because it is from an unidentified developer": right-click the file and choose
    Open, or allow it in System Settings, Privacy & Security.
  - On Windows, "Windows protected your PC": click More info, then Run anyway.
  - The `.pkg` installs to the same places as the one-line command. The `setup.exe` installs for you alone, like
    its one-line command. The `.deb` installs to `/usr/lib/scarlettcli` and also sets up USB access (step 1
    under Linux below).
- **Windows and Linux** still have the caveats below: the tool installs and runs there, but it has never talked to
  a real Scarlett on either.
- **To uninstall:**
  - macOS or Linux, installed by the one-line command or the `.pkg`:
    `curl -fsSL https://raw.githubusercontent.com/JAMEZJB/ScarlettCLI/main/install.sh | sh -s -- --uninstall`.
  - Linux `.deb`: `sudo apt remove scarlettcli`.
  - Windows: Settings, Apps, Scarlett CLI. Or, if you used the one-line command:
    `& ([scriptblock]::Create((irm https://raw.githubusercontent.com/JAMEZJB/ScarlettCLI/main/install.ps1))) -Uninstall`.
  - None of these touch your saved presets or backups (see "Where files live").

## Run from the source

Instead of installing, you can run it from a copy of this repository. This needs Python 3.10 or later. The notes
for Windows and Linux below apply however you installed it.

### macOS

```bash
brew install libusb
```

```bash
python3 -m venv .venv
```

```bash
.venv/bin/pip install --require-hashes -r requirements.txt
```

### Windows

64-bit Intel/AMD Windows 10 or 11. In PowerShell, from this folder:

```text
py -3 -m venv .venv
```

```text
.venv\Scripts\python -m pip install --require-hashes -r requirements.txt -r requirements-windows.txt
```

```text
bin\scarlettcli doctor
```

The second file brings libusb itself, which Windows does not have. The tool installs, starts and passes its tests
on Windows 11, but it has not been tried there with a Scarlett plugged in, and one thing may stop it:

- libusb can only reach the Scarlett's control interface if Windows has given that interface the **WinUSB**
  driver. `scarlettcli doctor` lists which driver has each part of the Scarlett.
- With **Focusrite's own driver installed** (it comes with Focusrite Control 2), that driver is expected to hold
  the whole device, and this tool will say it cannot get in. There is no known way round that yet: it would mean
  working out how Focusrite's driver is spoken to, on a Windows computer with the Scarlett attached.
- **Without Focusrite's driver**, Windows uses its own USB audio driver for sound and leaves the control
  interface (interface 3) with no driver. Giving that one interface WinUSB, for example with
  [Zadig](https://zadig.akeo.ie/), should let this tool in. Only that interface: changing the driver of the
  whole device or of an audio interface stops the sound.

Where Focusrite Control 2 keeps its presets on Windows is also unconfirmed; the tool looks under `%APPDATA%`,
`%LOCALAPPDATA%` and `%PROGRAMDATA%` for `Focusrite\Focusrite Control 2\Presets\0x821A`, and `--file` loads a
preset from anywhere.

### Linux

```bash
sudo apt install libusb-1.0-0
```

On Fedora that is `sudo dnf install libusb1`. Then:

```bash
python3 -m venv .venv
```

```bash
.venv/bin/pip install --require-hashes -r requirements.txt
```

```bash
bin/scarlettcli doctor
```

Two one-off steps, both as root; `scarlettcli doctor` and the files in `packaging/linux/` spell them out:

1. **Let your user reach the Scarlett over USB:** copy `packaging/linux/60-scarlett-cli.rules` to
   `/etc/udev/rules.d/`, run `sudo udevadm control --reload`, then unplug and replug the Scarlett.
2. **Hand the Scarlett's settings to this tool:** Linux has its own mixer driver for the Scarlett, and it and this
   tool cannot both talk to the device. Copy `packaging/linux/scarlett-cli.conf` to `/etc/modprobe.d/` and
   restart. Sound carries on as before; the kernel's mixer controls for the Scarlett, and programs that use them
   such as alsa-scarlett-gui, stop working until the file is removed. While the kernel driver is active the tool
   refuses to start and prints these steps.

There is no Focusrite Control 2 for Linux, so there are no presets of its own to find; `save`, `load` and every
single-setting command work the same, and a preset file exported from Focusrite Control 2 on another computer
loads with `--file`. Not tried on a real Linux computer yet.

## Use

```bash
scarlettcli show
```

Run from the source, the command is `bin/scarlettcli` (on Windows, `bin\scarlettcli`).

### Looking (never changes the Scarlett)

| Command | What it does |
| --- | --- |
| `show` | Prints every setting. `--json` for JSON, `--hardware` adds the internal routing and raw mixer levels. |
| `input`, `mix`, `route` | With nothing after them: print just the inputs, the mixer or the routing. |
| `meters` | Signal levels in dBFS. `--watch` keeps updating until Ctrl-C, `--json` for one reading as JSON. |
| `presets` | Lists Focusrite Control 2's presets and the ones saved by this tool. |
| `current` | Says which presets the Scarlett matches right now (exit status 1 if none). |
| `quick` | For launchers: `quick` lists the presets numbered and marks the one that is on; `quick 2` loads number 2; `quick A B` switches between A and B. Short output and no questions (choosing the preset is the yes). |
| `diff <name>` | Shows what loading a preset would change. |
| `save <name>` | Saves the current settings as a preset (a JSON file you can edit). |
| `delete <name>` | Deletes a preset saved by this tool. Focusrite Control 2's presets are never deleted. |
| `watch` | Prints each change as it happens (a button or knob on the Scarlett, a jack plugged in, another app) until Ctrl-C. `--json` prints one JSON object per change. |
| `monitor`, `device` | With nothing after them: whether inputs 1 and 2 are heard directly, and the two device switches. |
| `name` | Lists your own names for inputs, outputs and mixes (see "Names"). |
| `firmware` | The firmware the Scarlett runs, its flash segments, and the firmware files found (see "Firmware"). |
| `devmap` | Prints the Scarlett's own description of itself. |
| `doctor` | Says what the tool can see on this computer: libusb, the Scarlett, drivers, the app. Sends the Scarlett nothing. |

### Presets

| Command | What it does |
| --- | --- |
| `load <name>` | Loads a preset. Shows the changes first. |
| `toggle <first> <second>` | If the Scarlett matches the first preset, loads the second; otherwise loads the first. One button for two presets. |
| `undo` | Puts back the settings from before the last change, whether it was a load or a single setting. |

`diff` and `load` also take `--file` with a path to a Focusrite Control 2 `.xml` preset or a `.json` saved by this
tool.

`load`, `toggle` and `undo` print each change. If a change could be loud or power a microphone (48V switching on,
gain going up, a mix getting louder, an output carrying a different signal) it is marked `CAUTION` and the tool asks
before going ahead. `--yes` skips the question, for use from scripts and buttons.

### Single settings

These do exactly what is typed, so they print the change (and any `CAUTION`) but do not ask.

```text
scarlettcli input 1 gain 30              gain, 0 to 70 dB
scarlettcli input 1 48v on               phantom power
scarlettcli input 2 air presence         off, presence, or drive (presence and drive)
scarlettcli input 1 level inst           line or inst
scarlettcli input 1 safe on              Clip Safe
scarlettcli input 1 gain 24 48v on       several settings of one input at once
scarlettcli input 2 48v toggle           toggle flips 48v, safe, inst, air or level (also: input link toggle)
scarlettcli input 1 gain +3              a gain starting with + or - moves it from where it is
scarlettcli input 3 boost 6              line boost on inputs 3 and 4: 0, 6 or 12 dB
scarlettcli input link on                link inputs 1 and 2
scarlettcli input select 2               which input the front panel controls

scarlettcli mix A mute "playback 1-2"    mute a channel in a mix
scarlettcli mix A unmute "playback 1-2"
scarlettcli mix A solo "analogue 3"      hear only the soloed channels of that mix
scarlettcli mix A unsolo "analogue 3"
scarlettcli mix B level "analogue 3" -6  fader level in whole dB, up to +6, or off
scarlettcli mix A pan "analogue 3" L50   pan: centre, L1 to L100, R1 to R100
scarlettcli mix B level -6               the whole mix's own level (no channel named)
scarlettcli mix B mute                   mute the whole mix; unmute to bring it back
scarlettcli mix split "playback 1-2" on  split a stereo pair into mono (all mixes)

scarlettcli route "output 3-4" "mix a"   send a source to an output
scarlettcli route headphones "mix b"
scarlettcli route loopback off
scarlettcli route split "output 3-4" on  show the pair as mono outputs in the app

scarlettcli monitor stereo               hear inputs 1 and 2 with no delay, 1 left and 2 right
scarlettcli monitor mono -6              both in the middle, at -6 dB
scarlettcli monitor off                  stop; add "mix B" to use another mix

scarlettcli device standalone off        stop routing and mixing when no computer is connected
scarlettcli device phantom-persist on    48V that was on comes back on at power-on

scarlettcli brightness low               front panel: high, medium, low
scarlettcli sleep on                     front panel lights go out after 10 minutes
scarlettcli sleep 30m                    or after 90s, 30m or 2h; off keeps them lit
scarlettcli autogain 2                   Auto Gain on input 1, 2 or both (or cancel)
scarlettcli autogain-target --mean -18 --peak -12
```

Pan on a channel that is split to mono places it between left and right, 3 dB down on both sides at the centre.
Pan on a stereo pair is balance: the side it moves towards stays at full level and the other side drops. A pair
loses 3 dB on the far side as soon as it leaves the exact centre, which is how Focusrite Control 2 does it.

`autogain` starts the Scarlett's own Auto Gain: it listens for about ten seconds and then sets the gain itself.
The tool waits, prints the old and new gain, and `undo` puts the old gain back. If the signal is too quiet or
clips, the Scarlett keeps the old gain and the tool says why. Ctrl-C cancels it.

The 4i4 has no Direct Monitor button: `monitor` puts Analogue 1 and 2 into the mix that feeds the headphones,
as Focusrite's user guide describes. If the headphones play something other than a mix, the tool does not guess
one: name it (`monitor stereo mix B`), and mind where else that mix goes, since a live mic in a mix that also feeds
the speakers can feed back. Mind that mix's own level too: if it is above 0 dB the inputs come in that much louder,
and the change is marked `CAUTION`. `monitor off` takes them out again and centres their pan.

`device` switches have no message of their own on this model: the tool writes the flag and then asks the Scarlett
to save its settings. That is how the Linux driver stores these switches on 3rd Gen models; it offers no such
switches on 4th Gen and never sends the save message there, so on 4th Gen this step is this tool's own. It has been
checked on firmware 2452 only, and not yet across a power cycle. The switches are not part of a preset: `save` leaves
them out and loading a preset never changes them; `undo` does put them back.

Names are forgiving: case does not matter, `pb` is Playback, `an` is Analogue, `hp` is Headphones, and a pair is
`1-2`. A stereo pair that is not split to mono moves together, as it does in Focusrite Control 2, so
`mix A mute "playback 1"` mutes Playback 1 and 2.

Mixes are A, B and C. Channels are Analogue 1 to 4 and Playback 1 to 6. Destinations are Output 1 to 4, Headphones,
Record 1 to 4 and Loopback. Sources are Analogue 1 to 4, Playback 1 to 6, Mix A to C, DSP 1 and 2 (inputs 1 and 2
after Air and Safe) and Off.

### For every command

- `--dry-run` (or `-n`) before the command shows what it would change and changes nothing:
  `scarlettcli -n route headphones "mix b"`.
- `--trace` before the command prints every message sent to the Scarlett.
- `--from FILE` before the command uses a saved state instead of a Scarlett: `show --json` output, a preset saved by
  `save`, or a backup. Reading commands print what the file holds, and changes are worked out against it and shown,
  but nothing is sent anywhere. Handy to try commands with no Scarlett plugged in. `watch`, `meters` and the
  firmware commands need the real thing.
- `--allow-untested-firmware` before the command allows changes on a firmware version the tool has not been tested
  with. Without it, such a Scarlett can be read but not changed. Use it at your own risk, after a dry run.
- Before any change the current settings are saved to a backup, which is what `undo` loads. The newest 50 are kept.
- Before any change the Scarlett is read twice. If the two readings disagree the tool stops and changes nothing,
  so a misread is never written back.
- Exit status: 0 done, 1 refused or failed, 2 wrong usage.

### Things the Scarlett does by itself

The Scarlett adjusts some settings on its own, and the tool tells you when it has
("The Scarlett also changed these by itself: ..."):

- **Safe and gain.** Switching Safe off adds 6 dB of gain; switching it on at higher gains takes 6 dB off; and with
  Safe on, a gain you raise is pulled 6 dB back down a moment later. The tool sets Safe before gain, waits a quarter
  of a second, and sends once more anything that did not stick, so `input 2 safe on gain 20` ends at 20 dB.
- **Link.** Linking inputs 1 and 2 makes them match. Focusrite's user guide says both take the lower gain, 48V
  switches off on both, and Air, Safe and Inst are copied from the selected input; in testing both took the lower
  gain with 48V and Air off. While linked, a change to either input applies to both. Unlinking keeps the values
  and selects input 1.

From Focusrite's user guide, not yet seen in testing: with Inst on and a jack plugged in, the lowest gain is 7 dB;
plugging a jack into input 1 or 2 switches that input's 48V off; Safe and Air's drive are not available above
96 kHz. Muting a soloed channel takes its solo away and the other way round (the last one chosen wins), which is
how `mix ... mute` and `mix ... solo` behave here.

### What a Focusrite Control 2 preset does not load

A preset file records LED brightness, LED sleep and the Auto Gain target, but Focusrite Control 2 itself leaves
those three alone when it loads a preset (checked on the real device), so this tool does too. When one differs
from the Scarlett, `diff` and `load` list it as `Not applied` with the command that would set it. Linking inputs
1-2 from a Focusrite Control 2 preset is also listed as `Not applied`; use `input link on`. A preset saved by this
tool with `save` does load brightness, sleep and the Auto Gain target.

### Names

```text
scarlettcli name "output 3" Stage left      give an output, input, playback channel or mix your own name
scarlettcli name "input 1" Vocal mic
scarlettcli name "output 3"                  remove it
scarlettcli name                             list them
```

`show` and the other listings then print `Output 3 "Stage left"`. Names are kept on this computer in
`labels.json` in the data folder; the Scarlett is not told, and commands still take the usual names.

### Firmware, factory reset and restart

```text
scarlettcli firmware                 what runs, the flash segments, the firmware files found (changes nothing)
scarlettcli firmware update          update to the newest firmware file found
scarlettcli firmware update FILE     update from a particular file
scarlettcli firmware erase           go back to the firmware the Scarlett left the factory with
scarlettcli reset                    every setting back to factory defaults; the firmware stays
scarlettcli reboot                   restart the Scarlett; settings and firmware stay
```

Firmware files are the `.bin` files Focusrite's firmware is published in for Linux, collected at
[scarlett2-firmware](https://github.com/geoffreybennett/scarlett2-firmware). Put one in the `firmware` folder in the
data folder (on Linux `/usr/lib/firmware/scarlett2` is looked in too), or give its path. Before anything is
written the file's header, length and SHA-256 are checked and its USB product ID must be the 4i4 4th Gen's. An
older or the same version is refused unless `--allow-older` is added.

An update erases the Scarlett's settings (they go back to factory defaults), writes the new firmware and restarts
the Scarlett; audio stops until it is back. **Do not unplug it while an update runs.** `update`, `erase` and `reset`
ask you to type a word to go ahead (UPDATE, ERASE or RESET); `--yes` does not skip it. From a script, add
`--confirm` and the word instead, and give `update` the firmware file by name. `reboot` asks yes or no (`--yes`
skips that). Before any of them the current settings are saved to a backup, so `load --file <backup>` can put them
back afterwards. `-n` shows what would be erased and written without doing it.

Everything that can be checked is checked before the first erase: the file, the Scarlett's flash layout, that the
image fits, and that the backup was written. On a firmware this tool has not been proven on, these commands are
refused like every other change unless `--allow-untested-firmware` is put before the command. After the restart the
tool checks the version it comes back with: an update that comes back on another version, or a reset or restart
that comes back on a different one, is reported as a failure. If an erase or the write stops part way, the Scarlett
is not restarted, and the tool says what was finished and how to carry on.

Only two parts of the flash are ever erased: the settings and the updated firmware. The factory firmware is never
touched, so `firmware erase` always has something to go back to.

### Other things to know

Focusrite Control 2 shows the loaded mutes and levels correctly when it is next opened, but the preset name it
displays does not change: the app keeps the name of its active preset in its own settings file on the computer, not
on the Scarlett, and this tool leaves the app's files alone.

## Vorssaint

[Vorssaint](https://github.com/vorssaint/vorssaint-utils) has no extensions, but its Command Bar runs scripts.
`integrations/vorssaint/scarlett` switches between two presets, "Desk" and "Desk + PC" unless you change them.
Either edit the two names at the top of the script, or put your two preset names, one per line, in
`~/Library/Application Support/Scarlett CLI/vorssaint-presets.txt`, which keeps them out of this folder. In
Vorssaint's Settings, with the Command Bar on, add it under saved links as a **Script** named
"Scarlett", choosing the file where it is in this folder (it finds the tool from its own location), and turn on
"Also run when its name is typed on its own". Typing `Scarlett` in the Command Bar then switches presets.

For a key combination too, turn on "Run from its global shortcut without opening the bar" and set one on the
Scarlett row. Either way a notification says which preset is now on; the first one may ask whether notifications
are allowed.

The Command Bar runs a script whenever typing pauses, not when Return is pressed, so anything typed after the
name never changes anything: it only shows the presets, numbered, with the one that is on now marked. It switches
once each time the bar is opened. Vorssaint stops a script after 5 seconds; a switch takes well under a second.
Focusrite Control 2 must be closed, as for every command.

## Where files live

| | Saved presets and backups | Focusrite Control 2's presets (read only) |
| --- | --- | --- |
| macOS | `~/Library/Application Support/Scarlett CLI/` | `~/Library/Application Support/Focusrite/Focusrite Control 2/Presets/0x821A/` |
| Windows | `%APPDATA%\Scarlett CLI\` | `%APPDATA%\Focusrite\Focusrite Control 2\Presets\0x821A\` (unconfirmed) |
| Linux | `~/.local/share/scarlett-cli/` (or `$XDG_DATA_HOME`) | none |

Presets are in `presets/` and the backups from before each change in `backups/`. `SCARLETT_CLI_HOME` and
`SCARLETT_CLI_FC2_PRESETS` move either folder; `SCARLETT_CLI_LIBUSB` points at a particular libusb library.
Preset names avoid the characters and names Windows does not allow in file names, so presets can be copied
between computers.

## How it works

The Scarlett has a vendor USB interface that Focusrite Control 2 uses. The protocol is the one the Linux kernel's
`mixer_scarlett2.c` driver documents. The tool does not use that driver's fixed table of setting addresses: it asks
the Scarlett for its own device map and finds every setting through it, because the addresses move between firmware
versions (the driver's table is 8 bytes out for firmware 2452).

Focusrite Control 2 keeps its mixer screen (faders, pan, mutes, solo, each mix's own fader and mute) in the
Scarlett's memory and works out the hardware mix levels from it. This tool writes both, so the app shows the right
picture next time it is opened. The arithmetic was taken from the app itself: controls were moved in Focusrite
Control 2, and the screen and the levels it wrote were read back from the Scarlett. A channel's hardware level is
its fader plus the mix's own fader, times what its pan does, rounded down.

## Tests

```bash
.venv/bin/python -m unittest discover -s tests -t .
```

The tests need no Scarlett: they run against an in-memory fake with a made-up device map, and USB is switched off
while they run. The Windows and Linux behaviour is tested by faking the system. The whole suite has been run on
macOS and on Windows 11; it has not been run on Linux.

## Building the downloads

`packaging/build.py` builds the standalone program for the computer it runs on (PyInstaller), with libusb as a
separate file inside it, then the archive and the double-click installer. The release workflow,
`.github/workflows/release.yml`, does this on macOS, Linux and Windows for every `v*` tag and attaches the
files, with `SHA256SUMS`, to the release. Every download it uses is pinned by checksum, and every Python package
by hash (`requirements-build.lock`).

## Only tested on

A Scarlett 4i4 4th Gen, firmware 2452, on macOS, where every command has been run against the real device, except as listed here. Auto
Gain has only been run as far as a "too quiet" result and a cancel, on an input with nothing plugged in; a
successful Auto Gain run has only been tested against the pretend device the tests use. `reboot` has been
run on the real Scarlett: it was back in under 4 seconds with its settings kept, apart from the selected input,
which goes back to input 1. `firmware update`, `firmware erase` and `reset` have only been tested against the
pretend device; on the real Scarlett only `firmware` (reading the flash layout) and their dry runs have been run.
On Windows and Linux the tool has never talked to a real Scarlett: see "Run from the source" for what is expected
to stand in the way on each. Whether settings survive unplugging the Scarlett has not been tested.

- **Other models** are refused, with no override: the routing, mixer and input tables in the code are the
  4i4 4th Gen's alone.
- **Other firmware versions** of the 4i4 4th Gen: `show`, `diff`, `meters`, `devmap` and dry runs work, with a note
  that the firmware is untested. Any change is refused with an explanation unless `--allow-untested-firmware` is
  put before the command. Settings are found through the device's own map, so a new firmware may well work, but
  nobody has checked.
- **Fixed lists of commands.** The tool refuses any command outside a fixed list of reads and setting changes.
  Restarting the Scarlett and erasing or writing its flash are in a separate list that only `firmware update`,
  `firmware erase`, `reset` and `reboot` can use, and only for the settings and updated-firmware segments.

## Reporting a problem

Please open an issue on GitHub. Include what you ran, what happened, and the output of:

```bash
scarlettcli doctor
```

Read that output before posting it and remove anything you would rather keep private: its file paths include your
computer's user name, and on Windows it lists drivers. `show` and `devmap` output can help too; `show` includes
your settings.

Pull requests for other models are welcome, but each model needs its own device map and tables, checked against
that model's real hardware; a model cannot be added from the 4i4's.

## Credits and licence

Copyright (C) 2026 James Breedon.

Scarlett CLI is free software under the GNU General Public License, version 2 only (GPL-2.0-only); see
[LICENSE](LICENSE). It comes with **no warranty**. It changes the state of your audio interface (levels, routing,
phantom power), and you run it at your own risk.

Not affiliated with or endorsed by Focusrite. Focusrite, Scarlett and Focusrite Control are Focusrite's
trademarks; they are used here only to say which device and app this tool works with.

- **Protocol knowledge:** the Linux kernel's Scarlett2 driver, `sound/usb/mixer_scarlett2.c`, by Geoffrey D.
  Bennett and contributors (GPL-2.0). The USB message format, command numbers, routing IDs and mixer scale used
  here come from it.
- **Read for reference, no code taken:** [alsa-scarlett-gui](https://github.com/geoffreybennett/alsa-scarlett-gui)
  and [scarlett2](https://github.com/geoffreybennett/scarlett2) (Geoffrey D. Bennett, GPL-3.0-or-later; the firmware file
  layout and the order of the firmware steps were learned from them),
  [Scarlett-Control](https://github.com/Kelvao/Scarlett-Control) (MIT) and
  [scarlett-mixcontrol-1stgen](https://github.com/MarecekW/scarlett-mixcontrol-1stgen) (MIT).
- **Dependencies** (not included in this repository; installed by pip or your package manager, and built into
  the downloads, whose extra contents and licences are listed in [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)):

| Package | Used for | Licence |
| --- | --- | --- |
| [pyusb](https://github.com/pyusb/pyusb) | USB access from Python | BSD-3-Clause |
| [libusb](https://libusb.info/) | USB access, the library pyusb calls | LGPL-2.1-or-later |
| [libusb-package](https://github.com/pyocd/libusb-package) (Windows only) | ships a libusb library for Windows | Apache-2.0 (the libusb library inside it: LGPL-2.1-or-later) |
| [importlib-resources](https://github.com/python/importlib_resources) (Windows only) | needed by libusb-package | Apache-2.0 |
