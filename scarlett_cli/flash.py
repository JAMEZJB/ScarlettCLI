# SPDX-License-Identifier: GPL-2.0-only
"""Firmware files and the Scarlett's flash layout.

What is known about the flash comes from the Linux driver
(sound/usb/mixer_scarlett2.c, GPL-2.0): the device lists up to five
segments; "App_Gold" (number 0) is the factory image and is never touched;
"App_Settings" holds the settings and may be erased (a factory reset);
"App_Upgrade" holds updated firmware and may be erased and written. Erasing
App_Upgrade makes the device start the factory firmware again.

The firmware file layout is the one Focusrite's firmware is published in for
Linux (a 52-byte header, then the image). It was learned from scarlett2
(scarlett2-firmware.h, Geoffrey D. Bennett, GPL-3.0-or-later; read, no code
taken), as was the order of the update steps:

    offset  size  field (big-endian)
         0     8  "SCARLETT"
         8     2  USB vendor ID
        10     2  USB product ID
        12     4  firmware version
        16     4  image length in bytes
        20    32  SHA-256 of the image
        52     -  the image
"""

from __future__ import annotations

import hashlib
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

from . import model, paths

SETTINGS_SEGMENT = "App_Settings"
FIRMWARE_SEGMENT = "App_Upgrade"
FACTORY_SEGMENT = "App_Gold"
ERASABLE = frozenset({SETTINGS_SEGMENT, FIRMWARE_SEGMENT})
SEGMENT_MIN, SEGMENT_MAX = 1, 4  # the factory image is segment 0, and never in range
MAX_SEGMENTS = 5
BLOCK_SIZE = 4096
ERASE_DONE = 0xFF
ERASE_POLLS = 100
ERASE_POLL_S = 0.1
WRITE_CHUNK = 1024 - 12  # a write request is at most 1024 bytes, 12 of them its own header

MAGIC = b"SCARLETT"
_HEADER = struct.Struct(">8sHHII32s")
HEADER_SIZE = _HEADER.size  # 52
MAX_FILE_SIZE = 16 << 20


@dataclass(frozen=True)
class Segment:
    number: int
    name: str
    size: int
    flags: int

    @property
    def blocks(self) -> int:
        return self.size // BLOCK_SIZE


class FirmwareFileError(Exception):
    """The file is not a usable Scarlett firmware file; the message says why."""


@dataclass(frozen=True)
class FirmwareFile:
    path: Path
    vendor_id: int
    product_id: int
    version: int
    image: bytes

    @property
    def for_this_model(self) -> bool:
        return (self.vendor_id, self.product_id) == (model.VENDOR_ID, model.PRODUCT_ID)


def read_firmware_file(path: Path) -> FirmwareFile:
    """Read and check a firmware file: its header, its length and its SHA-256."""
    try:
        size = path.stat().st_size
        if size > MAX_FILE_SIZE:
            raise FirmwareFileError(f"{path} is {size} bytes, too big to be Scarlett firmware")
        data = path.read_bytes()
    except OSError as exc:
        raise FirmwareFileError(f"could not read {path}: {exc}") from exc
    if len(data) < HEADER_SIZE:
        raise FirmwareFileError(f"{path} is too short to be Scarlett firmware")
    magic, vid, pid, version, length, digest = _HEADER.unpack_from(data)
    if magic != MAGIC:
        raise FirmwareFileError(f"{path} is not a Scarlett firmware file (it does not start with SCARLETT)")
    image = data[HEADER_SIZE:]
    if length == 0:
        raise FirmwareFileError(f"{path} holds no firmware (its header says 0 bytes)")
    if len(image) != length:
        raise FirmwareFileError(f"{path} should hold {length} bytes of firmware but holds {len(image)}")
    if hashlib.sha256(image).digest() != digest:
        raise FirmwareFileError(f"{path} is damaged: its SHA-256 does not match the one in its header")
    return FirmwareFile(path, vid, pid, version, image)


def firmware_dirs() -> list[Path]:
    """Where firmware files are looked for: this tool's own folder, and on Linux the system one."""
    dirs = [paths.data_dir() / "firmware"]
    if sys.platform.startswith("linux"):
        dirs.append(Path("/usr/lib/firmware/scarlett2"))
    return dirs


def find_firmware(dirs: list[Path] | None = None) -> tuple[list[FirmwareFile], list[str]]:
    """Firmware files for this model, newest first, and a note for each file that could not be used."""
    found: dict[int, FirmwareFile] = {}
    problems: list[str] = []
    for folder in dirs if dirs is not None else firmware_dirs():
        if not folder.is_dir():
            continue
        for path in sorted(folder.iterdir()):
            if not path.is_file() or ".bin" not in path.name:
                continue
            try:
                fw = read_firmware_file(path)
            except FirmwareFileError as exc:
                problems.append(str(exc))
                continue
            if fw.for_this_model:
                found.setdefault(fw.version, fw)
    return sorted(found.values(), key=lambda fw: fw.version, reverse=True), problems
