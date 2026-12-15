# SPDX-License-Identifier: GPL-2.0-only
"""Scarlett2 protocol framing, as used by the Scarlett 4th Gen.

Every command is a USB class control request to the vendor-specific
"Focusrite Control" interface:

1. OUT request 2 carries a 16-byte header plus payload.
2. The device signals an ACK (bit 0) on the interface's interrupt endpoint.
3. IN request 3 returns a 16-byte header plus the reply.

Details are ported from the Linux driver sound/usb/mixer_scarlett2.c
(Geoffrey Bennett, GPL-2.0). Nothing here talks to USB; see client.py.
"""

from __future__ import annotations

import struct

# Control request numbers (bRequest).
REQ_INIT = 0
REQ_CMD = 2
REQ_RESP = 3

# bmRequestType: class request to an interface, OUT and IN.
TYPE_OUT = 0x21
TYPE_IN = 0xA1

# Bytes the device returns for the very first (REQ_INIT) read.
INIT_STEP0_SIZE = 24

# Commands this tool may send.
INIT_1 = 0x00000000
INIT_2 = 0x00000002
GET_METER = 0x00001001
GET_MIX = 0x00002001
SET_MIX = 0x00002002
GET_MUX = 0x00003001
SET_MUX = 0x00003002
GET_SYNC = 0x00006004
GET_DATA = 0x00800000
SET_DATA = 0x00800001
DATA_CMD = 0x00800002
INFO_DEVMAP = 0x0080000C
GET_DEVMAP = 0x0080000D
# Firmware and flash (used only by the firmware, reset and reboot commands).
REBOOT = 0x00000003
INFO_FLASH = 0x00004000
INFO_SEGMENT = 0x00004001
ERASE_SEGMENT = 0x00004002
GET_ERASE = 0x00004003
WRITE_SEGMENT = 0x00004004

# Commands that only read. Anything else changes the device.
READ_COMMANDS = frozenset(
    {INIT_1, INIT_2, GET_METER, GET_MIX, GET_MUX, GET_SYNC, GET_DATA, INFO_DEVMAP, GET_DEVMAP,
     INFO_FLASH, INFO_SEGMENT, GET_ERASE}
)

# Commands that change settings (all reversible by writing the old value back).
WRITE_COMMANDS = frozenset({SET_MIX, SET_MUX, SET_DATA, DATA_CMD})

# Commands that restart the device or erase or write its flash. The client sends them only
# when it was opened for flash work (the firmware, reset and reboot commands), and only to
# the two flash segments the Linux driver allows: App_Settings and App_Upgrade. The factory
# image (App_Gold) is never touched. READ_SEGMENT is not used.
FLASH_COMMANDS = frozenset({REBOOT, ERASE_SEGMENT, WRITE_SEGMENT})

# The client refuses any command not in one of these lists.
ALLOWED_COMMANDS = READ_COMMANDS | WRITE_COMMANDS | FLASH_COMMANDS

COMMAND_NAMES = {
    INIT_1: "INIT_1",
    INIT_2: "INIT_2",
    GET_METER: "GET_METER",
    GET_MIX: "GET_MIX",
    SET_MIX: "SET_MIX",
    GET_MUX: "GET_MUX",
    SET_MUX: "SET_MUX",
    GET_SYNC: "GET_SYNC",
    GET_DATA: "GET_DATA",
    SET_DATA: "SET_DATA",
    DATA_CMD: "DATA_CMD",
    INFO_DEVMAP: "INFO_DEVMAP",
    GET_DEVMAP: "GET_DEVMAP",
    REBOOT: "REBOOT",
    INFO_FLASH: "INFO_FLASH",
    INFO_SEGMENT: "INFO_SEGMENT",
    ERASE_SEGMENT: "ERASE_SEGMENT",
    GET_ERASE: "GET_ERASE",
    WRITE_SEGMENT: "WRITE_SEGMENT",
}

_HEADER = struct.Struct("<IHHII")  # cmd, size, seq, error, pad
HEADER_SIZE = _HEADER.size  # 16

# Notification bit that acknowledges a command.
NOTIFY_ACK = 0x00000001


class ProtocolError(Exception):
    """The device replied with something the protocol does not allow."""


def command_name(cmd: int) -> str:
    return COMMAND_NAMES.get(cmd, f"0x{cmd:08x}")


def build_request(cmd: int, seq: int, payload: bytes = b"") -> bytes:
    """Return the bytes of one request packet."""
    if len(payload) > 0xFFFF:
        raise ValueError("payload too large")
    return _HEADER.pack(cmd, len(payload), seq & 0xFFFF, 0, 0) + bytes(payload)


def parse_request(packet: bytes) -> tuple[int, int, bytes]:
    """Split a request packet into (cmd, seq, payload). Used by the fake device."""
    if len(packet) < HEADER_SIZE:
        raise ProtocolError(f"request too short: {len(packet)} bytes")
    cmd, size, seq, error, pad = _HEADER.unpack_from(packet)
    payload = bytes(packet[HEADER_SIZE:])
    if size != len(payload):
        raise ProtocolError(f"request size field {size} != payload {len(payload)}")
    if error or pad:
        raise ProtocolError("request error/pad fields must be zero")
    return cmd, seq, payload


def build_response(cmd: int, seq: int, payload: bytes = b"", error: int = 0) -> bytes:
    """Return the bytes of one response packet. Used by the fake device."""
    return _HEADER.pack(cmd, len(payload), seq & 0xFFFF, error, 0) + bytes(payload)


def parse_response(raw: bytes, cmd: int, seq: int, expected_size: int) -> bytes:
    """Check a response against the request it answers and return its payload.

    Mirrors the kernel's checks: same command, same sequence number (or 0
    when the request used 1, as happens during the init handshake), the
    expected size, and zero error/pad fields.
    """
    raw = bytes(raw)
    if len(raw) != HEADER_SIZE + expected_size:
        raise ProtocolError(
            f"{command_name(cmd)}: reply is {len(raw)} bytes, expected {HEADER_SIZE + expected_size}"
        )
    r_cmd, r_size, r_seq, r_error, r_pad = _HEADER.unpack_from(raw)
    if r_cmd != cmd:
        raise ProtocolError(f"{command_name(cmd)}: reply is for {command_name(r_cmd)}")
    if r_seq != (seq & 0xFFFF) and not ((seq & 0xFFFF) == 1 and r_seq == 0):
        raise ProtocolError(f"{command_name(cmd)}: reply seq {r_seq}, sent {seq}")
    if r_size != expected_size:
        raise ProtocolError(f"{command_name(cmd)}: reply size field {r_size}, expected {expected_size}")
    if r_error:
        raise ProtocolError(f"{command_name(cmd)}: device returned error {r_error}")
    if r_pad:
        raise ProtocolError(f"{command_name(cmd)}: reply pad field is {r_pad}")
    return raw[HEADER_SIZE:]


def decode_notification(data: bytes) -> int | None:
    """Return the 32-bit notification mask, or None if the packet is not 8 bytes."""
    data = bytes(data)
    if len(data) != 8:
        return None
    return struct.unpack_from("<I", data)[0]
