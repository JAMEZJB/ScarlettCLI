# SPDX-License-Identifier: GPL-2.0-only
"""The real USB transport: libusb through pyusb.

Only the vendor-specific "Focusrite Control" interface is claimed. The
audio and MIDI interfaces stay with the operating system, so sound carries
on. No configuration is set, no driver is detached and the device is never
reset.

Nothing in the tests may import or open this: set SCARLETT_CLI_NO_USB=1 and
open() refuses.
"""

from __future__ import annotations

import ctypes.util
import os
import sys
import time

from . import model, protocol, system

# Where Homebrew puts libusb on macOS, for when the system's own search does not find it.
_LIBUSB_CANDIDATES = (
    "/opt/homebrew/lib/libusb-1.0.dylib",
    "/usr/local/lib/libusb-1.0.dylib",
)
_SEND_RETRIES = 5


class UsbError(Exception):
    """Something went wrong at the USB level, in words a person can act on."""


# In the standalone downloads, libusb ships beside the program in this folder (packaging/build.py), as a separate
# file so it can be replaced (it is LGPL).
BUNDLED_LIBUSB_DIR = "libusb"
_BUNDLED_LIBUSB_NAMES = ("libusb-1.0.dylib", "libusb-1.0.so.0", "libusb-1.0.so", "libusb-1.0.dll")


def bundled_libusb(base: str | None = None) -> str | None:
    """The libusb that came with a standalone download, or None when running from a checkout."""
    if base is None:
        if not getattr(sys, "frozen", False):
            return None
        base = getattr(sys, "_MEIPASS", None) or os.path.dirname(sys.executable)
    for name in _BUNDLED_LIBUSB_NAMES:
        path = os.path.join(base, BUNDLED_LIBUSB_DIR, name)
        if os.path.isfile(path):
            return path
    return None


def find_libusb(name: str) -> str | None:
    override = os.environ.get("SCARLETT_CLI_LIBUSB")
    if override:
        return override
    bundled = bundled_libusb()
    if bundled:
        return bundled
    try:
        # The libusb-package wheel carries libusb itself; it is how Windows gets it (requirements-windows.txt).
        import libusb_package

        bundled = libusb_package.get_library_path()
        if bundled and (bundled.name.startswith(name) or bundled.name.startswith("lib" + name)):
            return str(bundled)
    except Exception:  # not installed, or it could not unpack its library: fall back to the system's
        pass
    found = ctypes.util.find_library(name)
    if found:
        return found
    for path in _LIBUSB_CANDIDATES:
        if os.path.exists(path):
            return path
    return None


class UsbTransport:
    def __init__(self, device, interface_number: int, endpoint_address: int, packet_size: int):
        self._dev = device
        self._intf = interface_number
        self._ep = endpoint_address
        self._packet_size = packet_size
        self._closed = False

    @classmethod
    def open(cls) -> "UsbTransport":
        if os.environ.get("SCARLETT_CLI_NO_USB"):
            raise UsbError("USB access is switched off (SCARLETT_CLI_NO_USB is set)")
        try:
            import usb.backend.libusb1
            import usb.core
            import usb.util
        except ImportError as exc:
            raise UsbError("pyusb is not installed; see README.md") from exc

        backend = usb.backend.libusb1.get_backend(find_library=find_libusb)
        if backend is None:
            raise UsbError(system.libusb_help())

        try:
            device = usb.core.find(idVendor=model.VENDOR_ID, idProduct=model.PRODUCT_ID, backend=backend)
        except usb.core.USBError as exc:
            raise UsbError(system.open_failure_help(exc.errno, str(exc))) from exc
        if device is None:
            raise UsbError(f"no {model.MODEL_NAME} found; is it plugged in?")

        try:
            config = device.get_active_configuration()
        except usb.core.USBError as exc:
            raise UsbError(system.open_failure_help(exc.errno, str(exc))) from exc
        except NotImplementedError as exc:  # Windows: the device is held by a driver libusb cannot use
            raise UsbError(system.open_failure_help(None, str(exc))) from exc

        chosen = None
        for intf in config:
            if intf.bInterfaceClass == 255 and intf.bNumEndpoints >= 1:
                chosen = intf
                break
        if chosen is None:
            raise UsbError("the device has no Focusrite Control interface")
        endpoint = chosen[0]
        if not usb.util.endpoint_direction(endpoint.bEndpointAddress) == usb.util.ENDPOINT_IN:
            raise UsbError("the Focusrite Control interface has no notification endpoint")

        try:
            usb.util.claim_interface(device, chosen.bInterfaceNumber)
        except (usb.core.USBError, NotImplementedError) as exc:
            usb.util.dispose_resources(device)
            raise UsbError(system.open_failure_help(getattr(exc, "errno", None), str(exc))) from exc

        return cls(device, chosen.bInterfaceNumber, endpoint.bEndpointAddress, endpoint.wMaxPacketSize)

    def control_in(self, request: int, length: int) -> bytes:
        import usb.core

        try:
            data = self._dev.ctrl_transfer(protocol.TYPE_IN, request, 0, self._intf, length, timeout=1000)
        except usb.core.USBError as exc:
            raise UsbError(f"USB read failed: {exc}") from exc
        return bytes(data)

    def control_out(self, request: int, data: bytes) -> None:
        import usb.core

        last: Exception | None = None
        for attempt in range(_SEND_RETRIES + 1):
            try:
                written = self._dev.ctrl_transfer(protocol.TYPE_OUT, request, 0, self._intf, data, timeout=1000)
            except usb.core.USBTimeoutError as exc:
                raise UsbError(f"USB write timed out: {exc}") from exc
            except usb.core.USBError as exc:
                last = exc
                time.sleep(0.005 * (1 << attempt))
                continue
            if written != len(data):
                raise UsbError(f"USB write sent {written} of {len(data)} bytes")
            return
        raise UsbError(f"USB write failed: {last}")

    def read_notification(self, timeout_s: float) -> bytes | None:
        import usb.core

        timeout_ms = max(1, int(timeout_s * 1000))
        try:
            data = self._dev.read(self._ep, self._packet_size, timeout=timeout_ms)
        except usb.core.USBTimeoutError:
            return None
        except usb.core.USBError as exc:
            raise UsbError(f"USB notification read failed: {exc}") from exc
        return bytes(data)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        import usb.core
        import usb.util

        try:
            usb.util.release_interface(self._dev, self._intf)
        except usb.core.USBError:
            pass
        usb.util.dispose_resources(self._dev)
