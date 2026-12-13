# SPDX-License-Identifier: GPL-2.0-only
"""What differs between macOS, Windows and Linux.

Only macOS has been run against a real Scarlett. The Windows and Linux
parts are written from each system's documented behaviour and are checked
by tests that fake the system; `scarlettcli doctor` prints what the tool finds
so the first real run on either system shows what is true.

Windows: the control interface must have the WinUSB driver for libusb to
reach it. Focusrite's own driver normally holds the whole device.

Linux: the kernel has its own mixer driver for this device (scarlett2 in
snd-usb-audio). It sends the same kind of messages and listens for the same
acknowledgements, so the two cannot share the device. The tool refuses to
start while that driver is active and says how to switch it off for this
one device. Sound is not affected: only the kernel's mixer controls go.
"""

from __future__ import annotations

import os
import platform
import re
import subprocess
import sys
from pathlib import Path

from . import model

FC2_PROCESS_MAC = "Focusrite Control 2"
FC2_PROCESS_WINDOWS = "Focusrite Control 2.exe"  # the usual name; not checked on a real install yet
KERNEL_HWDEP_NAME = "focusrite control"  # what the kernel's scarlett2 (and fcp) driver calls its hwdep device

USB_ID = f"{model.VENDOR_ID:04x}:{model.PRODUCT_ID:04x}"

LINUX_UDEV_FILE = "/etc/udev/rules.d/60-scarlett-cli.rules"
LINUX_UDEV_RULE = (
    f'SUBSYSTEM=="usb", ATTR{{idVendor}}=="{model.VENDOR_ID:04x}", '
    f'ATTR{{idProduct}}=="{model.PRODUCT_ID:04x}", TAG+="uaccess"'
)
LINUX_MODPROBE_FILE = "/etc/modprobe.d/scarlett-cli.conf"
LINUX_MODPROBE_LINE = (
    f"options snd_usb_audio vid=0x{model.VENDOR_ID:04x} pid=0x{model.PRODUCT_ID:04x} device_setup=4"
)


def kind(platform_name: str | None = None) -> str:
    """'mac', 'windows' or 'linux' (anything else is treated as Linux-like)."""
    name = sys.platform if platform_name is None else platform_name
    if name == "darwin":
        return "mac"
    if name in ("win32", "cygwin"):
        return "windows"
    return "linux"


# --- Focusrite Control 2 -------------------------------------------------------


def _run(argv: list[str], timeout: float = 5) -> tuple[int, str] | None:
    """Run a small system tool quietly; None if it could not be run."""
    try:
        result = subprocess.run(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),  # no console window flashing on Windows
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return result.returncode, result.stdout.decode("utf-8", "replace")


def fc2_is_running(platform_name: str | None = None, run=_run) -> bool:
    """True if Focusrite Control 2 is open. There is no Focusrite Control 2 for Linux."""
    system = kind(platform_name)
    if system == "mac":
        result = run(["/usr/bin/pgrep", "-x", FC2_PROCESS_MAC])
        return bool(result) and result[0] == 0
    if system == "windows":
        tasklist = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "tasklist.exe")
        result = run([tasklist, "/FI", f"IMAGENAME eq {FC2_PROCESS_WINDOWS}", "/FO", "CSV", "/NH"])
        return bool(result) and FC2_PROCESS_WINDOWS.lower() in result[1].lower()
    return False


# --- Linux: the kernel's own mixer driver -----------------------------------------


def linux_kernel_mixer_cards(proc_asound: Path | None = None) -> list[int]:
    """Sound card numbers where the kernel's Focusrite mixer driver is running this device.

    Read from /proc/asound: the card whose USB id is ours, and a hwdep device
    named "Focusrite Control" on that card, which only that driver creates.
    """
    root = Path("/proc/asound") if proc_asound is None else proc_asound
    ours: set[int] = set()
    try:
        for usbid in root.glob("card*/usbid"):
            try:
                if usbid.read_text(encoding="ascii", errors="replace").strip().lower() == USB_ID:
                    ours.add(int(usbid.parent.name[4:]))
            except (OSError, ValueError):
                continue
        listing = (root / "hwdep").read_text(encoding="ascii", errors="replace")
    except OSError:
        return []
    active = []
    for line in listing.splitlines():
        match = re.match(r"\s*(\d+)-(\d+):\s*(.*)", line)
        if match and int(match.group(1)) in ours and KERNEL_HWDEP_NAME in match.group(3).lower():
            active.append(int(match.group(1)))
    return sorted(set(active))


def kernel_mixer_cards(platform_name: str | None = None) -> list[int]:
    return linux_kernel_mixer_cards() if kind(platform_name) == "linux" else []


def linux_kernel_driver_help() -> str:
    return (
        "Linux's own mixer driver is using the Scarlett, and it and this tool cannot both talk to it. "
        "To hand the Scarlett's settings to this tool (sound carries on as before; the kernel's mixer "
        "controls for it, and programs that use them such as alsa-scarlett-gui, stop working):\n"
        f"  1. as root, put this line in {LINUX_MODPROBE_FILE}:\n"
        f"       {LINUX_MODPROBE_LINE}\n"
        "  2. restart the computer (or unplug the Scarlett, reload snd_usb_audio and plug it back in)\n"
        "To go back, delete that file and restart."
    )


def linux_permission_help() -> str:
    return (
        "this user may not use the Scarlett over USB. As root, put this line in "
        f"{LINUX_UDEV_FILE}:\n"
        f"  {LINUX_UDEV_RULE}\n"
        "then run 'sudo udevadm control --reload' and unplug and replug the Scarlett."
    )


def windows_driver_help() -> str:
    return (
        "Windows has not let this tool reach the Scarlett's control interface. On Windows that interface "
        "needs the WinUSB driver, and Focusrite's own driver normally holds the whole device. "
        "Run 'scarlettcli doctor' to see which driver has it; README.md, 'Windows', says what the choices are."
    )


# --- explaining a failed USB open ------------------------------------------------


def libusb_help(platform_name: str | None = None) -> str:
    system = kind(platform_name)
    if system == "mac":
        return "libusb was not found; install it with: brew install libusb"
    if system == "windows":
        return (
            "libusb was not found; install it into this tool's Python environment with: "
            r".venv\Scripts\python -m pip install --require-hashes -r requirements-windows.txt"
        )
    return "libusb was not found; install it (Debian/Ubuntu: sudo apt install libusb-1.0-0; Fedora: sudo dnf install libusb1)"


def open_failure_help(errno_value: int | None, text: str, platform_name: str | None = None) -> str:
    """Words for a failure to open or claim the control interface."""
    system = kind(platform_name)
    if system == "windows":
        return f"{windows_driver_help()} ({text})"
    if system == "linux":
        if errno_value == 13:  # EACCES
            return f"{linux_permission_help()} ({text})"
        if errno_value == 16:  # EBUSY
            return (
                "another program or driver is using the Scarlett's control interface; "
                f"'scarlettcli doctor' shows what this tool can see. ({text})"
            )
        return f"could not open the Scarlett's control interface: {text}. 'scarlettcli doctor' shows what this tool can see."
    return (
        "could not open the Focusrite Control interface. Another program is probably "
        f"using it: quit Focusrite Control 2 and try again. ({text})"
    )


# --- the terminal ------------------------------------------------------------------


def terminal_can_redraw(platform_name: str | None = None) -> bool:
    """True if the terminal understands the escape code `meters --watch` uses to redraw in place."""
    if kind(platform_name) != "windows":
        return True
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.GetStdHandle(-11)  # standard output
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))  # virtual terminal processing
    except Exception:
        return False


# --- doctor ------------------------------------------------------------------------


def _windows_driver_lines(run=_run) -> list[str]:
    """Which Windows driver has each part of the Scarlett, from the system's own device list."""
    powershell = str(
        Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    )
    pattern = f"USB\\VID_{model.VENDOR_ID:04X}&PID_{model.PRODUCT_ID:04X}*"
    script = (
        "$ProgressPreference='SilentlyContinue'; "
        f"Get-PnpDevice -PresentOnly | Where-Object {{ $_.InstanceId -like '{pattern}' }} | "
        "ForEach-Object { '{0} | driver: {1} | {2} | {3}' -f $_.InstanceId.Split('\\')[1], $_.Service, "
        "$_.FriendlyName, $_.Status }"
    )
    result = run([powershell, "-NoProfile", "-NonInteractive", "-Command", script], 20)
    if result is None:
        return ["could not ask Windows which drivers are in use"]
    lines = [line.strip() for line in result[1].splitlines() if line.strip()]
    return lines or ["Windows lists no Scarlett 4i4 4th Gen: is it plugged in?"]


def _usb_lines(find_libusb) -> list[str]:
    """What libusb can see, without claiming anything or sending the device a command."""
    if os.environ.get("SCARLETT_CLI_NO_USB"):
        return ["USB: switched off (SCARLETT_CLI_NO_USB is set)"]
    try:
        import usb
        import usb.backend.libusb1
        import usb.core
    except ImportError:
        return ["pyusb: NOT installed (see README.md, 'Set up')"]
    lines = [f"pyusb: {getattr(usb, '__version__', 'installed')}"]
    library = find_libusb("usb-1.0") or find_libusb("libusb-1.0")
    lines.append(f"libusb: {library or 'NOT FOUND - ' + libusb_help()}")
    backend = usb.backend.libusb1.get_backend(find_library=find_libusb)
    if backend is None:
        return lines
    try:
        device = usb.core.find(idVendor=model.VENDOR_ID, idProduct=model.PRODUCT_ID, backend=backend)
    except Exception as exc:  # whatever libusb raises on this system is worth showing as it is
        return lines + [f"looking for the Scarlett failed: {exc}"]
    if device is None:
        return lines + [f"Scarlett: NOT FOUND over USB ({USB_ID}); is it plugged in?"]
    lines.append(f"Scarlett: found over USB ({USB_ID})")
    try:
        for intf in device.get_active_configuration():
            if intf.bAlternateSetting == 0:
                what = "the control interface this tool uses" if intf.bInterfaceClass == 255 else ""
                lines.append(
                    f"  interface {intf.bInterfaceNumber}: class {intf.bInterfaceClass}, "
                    f"{intf.bNumEndpoints} endpoint(s) {what}".rstrip()
                )
    except Exception as exc:
        lines.append(f"  its interfaces could not be read: {exc}")
    return lines


def doctor_lines(
    version: str,
    fc2_presets: Path | None,
    data: Path,
    find_libusb,
    *,
    platform_name: str | None = None,
    fc2_running=None,
    kernel_cards=None,
    windows_drivers=None,
    usb_lines=None,
) -> list[str]:
    """A plain report of what this tool can see on this computer. Changes nothing anywhere."""
    system = kind(platform_name)
    tested = "tested on a real Scarlett" if system == "mac" else "NOT yet tested on a real Scarlett"
    lines = [
        f"Scarlett CLI {version}",
        f"System: {platform.system()} {platform.release()} ({platform.machine()}), Python {platform.python_version()}",
        f"This system's support: {tested}",
    ]
    lines += (usb_lines or _usb_lines)(find_libusb)

    if system == "linux":
        cards = (kernel_cards or linux_kernel_mixer_cards)()
        if cards:
            lines.append(f"Kernel mixer driver: ACTIVE on sound card {', '.join(map(str, cards))}")
            lines += ["  " + line for line in linux_kernel_driver_help().splitlines()]
        else:
            lines.append("Kernel mixer driver: not active for this device (good)")
        lines.append(f"If USB access is refused: {linux_permission_help()}")
        lines.append("Focusrite Control 2: does not exist for Linux; its preset files can still be loaded with --file")
    else:
        running = (fc2_running or fc2_is_running)()
        lines.append(f"Focusrite Control 2: {'OPEN - quit it before using this tool' if running else 'not running'}")
        if fc2_presets is None:
            lines.append("Focusrite Control 2 presets: no known folder on this system")
        else:
            found = "found" if fc2_presets.is_dir() else "not found"
            lines.append(f"Focusrite Control 2 presets: {fc2_presets} ({found})")
    if system == "windows":
        lines.append("Windows drivers for the Scarlett (the control interface needs 'WinUSB'):")
        lines += ["  " + line for line in (windows_drivers or _windows_driver_lines)()]
    lines.append(f"This tool's presets and backups: {data}")
    return lines
