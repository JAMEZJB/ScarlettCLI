# SPDX-License-Identifier: GPL-2.0-only
"""Talk the Scarlett2 protocol to a 4i4 4th Gen over a transport.

The transport (real USB or the test fake) moves bytes; this module knows
what the bytes mean. A client is read-only unless it is created with
allow_writes=True, and it refuses any command outside the two lists in
protocol.py whatever the caller asks for.

Where each setting lives is read from the device itself (devmap.py) every
time, because the layout differs between firmware versions.
"""

from __future__ import annotations

import base64
import binascii
import struct
import time
import zlib
from typing import Protocol

from . import flash, model, protocol
from .devmap import DeviceMap, DeviceMapError, Member

ACK_TIMEOUT_S = 1.0
DEVMAP_BLOCK_SIZE = 1024
DEVMAP_MAX_SIZE = 1 << 20


class Transport(Protocol):
    """What the client needs from USB."""

    def control_in(self, request: int, length: int) -> bytes: ...

    def control_out(self, request: int, data: bytes) -> None: ...

    def read_notification(self, timeout_s: float) -> bytes | None:
        """Return one interrupt packet, or None if none arrived in time."""

    def close(self) -> None: ...


class ReadOnlyError(Exception):
    """A command that changes the device was attempted on a read-only client."""


class DeviceError(Exception):
    """The device did not behave as the protocol expects."""


class NoAckError(DeviceError):
    """The device did not acknowledge a command in time (it went away, or is busy)."""


class UntestedFirmwareError(ReadOnlyError):
    """A change was asked of a firmware version this tool has not been proven on."""


def untested_firmware_message(firmware: int | None) -> str:
    proven = ", ".join(str(v) for v in sorted(model.PROVEN_FIRMWARE))
    return (
        f"this Scarlett runs firmware {firmware}, and this tool has only been tested with firmware {proven}. "
        "Reading works, and so does a dry run (scarlettcli -n ...), but nothing will be changed: a firmware update "
        "can move or change settings. Check a dry run first; to change settings anyway, at your own risk, put "
        "--allow-untested-firmware before the command."
    )


class ScarlettClient:
    def __init__(
        self,
        transport: Transport,
        *,
        allow_writes: bool = False,
        allow_untested_firmware: bool = False,
        allow_flash: bool = False,
    ):
        self._transport = transport
        self._allow_writes = allow_writes
        self._allow_flash = allow_flash and allow_writes
        self._allow_untested_firmware = allow_untested_firmware
        self._seq = 0
        self._started = False
        self.firmware: int | None = None
        self.devmap: DeviceMap | None = None
        # Notification bits seen besides ACK (front-panel changes and so on).
        self.other_notifications = 0
        # Every command sent, in order: (cmd, payload).
        self.sent: list[tuple[int, bytes]] = []
        # Set to a function taking one line of text to trace the conversation.
        self.trace = None

    # -- lifecycle --------------------------------------------------------

    def start(self) -> int:
        """Run the init handshake, read the device map, return the firmware version.

        This is the handshake the Linux driver performs each time the device
        is plugged in. It changes no setting.
        """
        self._transport.control_in(protocol.REQ_INIT, protocol.INIT_STEP0_SIZE)
        self._drain_notifications()
        self._seq = 1
        self._command(protocol.INIT_1)
        self._seq = 1
        reply = self._command(protocol.INIT_2, resp_size=84)
        self.firmware = struct.unpack_from("<I", reply, 8)[0]
        self._started = True

        try:
            self.devmap = DeviceMap.from_json(self.get_devmap_json())
            self._check_devmap(self.devmap)
        except DeviceMapError as exc:
            self._started = False
            raise DeviceError(str(exc)) from exc
        if self._allow_writes and not self.firmware_proven and not self._allow_untested_firmware:
            self._started = False
            raise UntestedFirmwareError(untested_firmware_message(self.firmware))
        return self.firmware

    @property
    def firmware_proven(self) -> bool:
        return self.firmware in model.PROVEN_FIRMWARE

    @staticmethod
    def _check_devmap(devmap: DeviceMap) -> None:
        """Refuse to go on unless the device is the one this tool knows."""
        if devmap.product_name != model.MODEL_NAME:
            raise DeviceMapError(
                f"this is a {devmap.product_name or 'device of unknown type'}; "
                f"only the {model.MODEL_NAME} is supported so far"
            )
        if set(devmap.source_pins) | {model.PORT_NONE} != set(model.all_source_ids()):
            raise DeviceMapError("the device's routing sources are not the ones this tool expects")
        if set(devmap.destination_pins) != set(model.all_dest_ids()):
            raise DeviceMapError("the device's routing destinations are not the ones this tool expects")
        devmap.parameter_buffer  # raises if absent

    def close(self) -> None:
        self._transport.close()

    def __enter__(self) -> "ScarlettClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- plumbing ---------------------------------------------------------

    def _drain_notifications(self) -> None:
        """Discard notifications left over from before we connected."""
        for _ in range(16):
            if self._transport.read_notification(0.02) is None:
                return

    def wait_for_change(self, timeout_s: float) -> int:
        """Wait up to timeout_s for the device to announce a change; return its notification bits (0 if none)."""
        deadline = time.monotonic() + timeout_s
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return 0
            packet = self._transport.read_notification(remaining)
            if packet is None:
                return 0
            mask = (protocol.decode_notification(packet) or 0) & ~protocol.NOTIFY_ACK
            if mask:
                return mask

    def _wait_ack(self, cmd: int) -> None:
        deadline = time.monotonic() + ACK_TIMEOUT_S
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise NoAckError(f"{protocol.command_name(cmd)}: no acknowledgement from the device")
            packet = self._transport.read_notification(remaining)
            if packet is None:
                continue
            mask = protocol.decode_notification(packet)
            if mask is None:
                continue
            self.other_notifications |= mask & ~protocol.NOTIFY_ACK
            if mask & protocol.NOTIFY_ACK:
                return

    def _command(self, cmd: int, payload: bytes = b"", resp_size: int = 0) -> bytes:
        if cmd not in protocol.ALLOWED_COMMANDS:
            raise ReadOnlyError(f"command 0x{cmd:08x} is not one this tool ever sends")
        if cmd in protocol.FLASH_COMMANDS and not self._allow_flash:
            raise ReadOnlyError(
                f"{protocol.command_name(cmd)} restarts the device or changes its flash, and this session was not "
                "opened for that"
            )
        # A write, a flash command or a restart needs a started client on a proven firmware, or the explicit override.
        changes = cmd in protocol.WRITE_COMMANDS or cmd in protocol.FLASH_COMMANDS
        if changes and not (self._started and self.firmware_proven) and not self._allow_untested_firmware:
            raise UntestedFirmwareError(untested_firmware_message(self.firmware))
        if cmd in protocol.WRITE_COMMANDS and not self._allow_writes:
            raise ReadOnlyError(
                f"{protocol.command_name(cmd)} changes the device and this session is read-only"
            )
        seq = self._seq
        self._seq = (self._seq + 1) & 0xFFFF
        self.sent.append((cmd, bytes(payload)))
        if self.trace:
            self.trace(f"-> {protocol.command_name(cmd)} seq={seq} payload={bytes(payload).hex()}")
        self._transport.control_out(protocol.REQ_CMD, protocol.build_request(cmd, seq, payload))
        self._wait_ack(cmd)
        raw = self._transport.control_in(protocol.REQ_RESP, protocol.HEADER_SIZE + resp_size)
        if self.trace:
            self.trace(f"<- {len(raw)} bytes: {bytes(raw).hex()}")
        try:
            return protocol.parse_response(raw, cmd, seq, resp_size)
        except protocol.ProtocolError as exc:
            raise DeviceError(str(exc)) from exc

    def _require_started(self) -> None:
        if not self._started:
            raise DeviceError("start() has not been called")

    def _member(self, name: str) -> Member:
        self._require_started()
        if self.devmap is None:
            raise DeviceError("the device map has not been read")
        try:
            return self.devmap.member(name)
        except DeviceMapError as exc:
            raise DeviceError(str(exc)) from exc

    # -- reads ------------------------------------------------------------

    def get_data(self, offset: int, size: int) -> bytes:
        """Read `size` bytes of the device's data space at `offset`."""
        self._require_started()
        return self._command(protocol.GET_DATA, struct.pack("<II", offset, size), resp_size=size)

    def has_setting(self, name: str) -> bool:
        return self.devmap is not None and self.devmap.has(name)

    def get_setting(self, name: str) -> list[int]:
        """Read one named setting; returns its values (one per input or so)."""
        member = self._member(name)
        values = member.unpack(self.get_data(member.offset, member.size))
        if name in model.MUTEABLE_SETTINGS:
            values = [model.decode_muteable(v) for v in values]
        return values

    def get_setting_bytes(self, name: str) -> bytes:
        """Read one named setting as raw bytes (for lists of structs)."""
        member = self._member(name)
        return self.get_data(member.offset, member.size)

    def get_mix(self, mix_num: int) -> list[int]:
        """Read the raw level of every mixer input into mono mix `mix_num`."""
        self._require_started()
        if not 0 <= mix_num < model.NUM_MIXES:
            raise ValueError(f"mix number {mix_num} out of range")
        count = model.NUM_MIX_INPUTS
        raw = self._command(protocol.GET_MIX, struct.pack("<HH", mix_num, count), resp_size=count * 2)
        return list(struct.unpack(f"<{count}H", raw))

    def get_mux_entries(self) -> list[int]:
        """Read the routing table exactly as the device lists it."""
        self._require_started()
        count = model.NUM_MUX_DESTS
        raw = self._command(protocol.GET_MUX, struct.pack("<HH", 0, count), resp_size=count * 4)
        return list(struct.unpack(f"<{count}I", raw))

    def get_mux(self) -> dict[int, int]:
        """Read the routing table: destination ID -> source ID."""
        routing: dict[int, int] = {}
        for entry in self.get_mux_entries():
            dest, source = model.decode_mux_entry(entry)
            if model.is_valid_dest(dest):
                routing[dest] = source
        return routing

    def get_meters(self) -> list[int]:
        """Read the level meters: one value from 0 to 4095 per routing destination,
        in the same order as the routing table. Read-only."""
        self._require_started()
        count = model.NUM_MUX_DESTS
        raw = self._command(protocol.GET_METER, struct.pack("<HHI", 0, count, 1), resp_size=count * 4)
        return list(struct.unpack(f"<{count}I", raw))

    def get_sync(self) -> bool:
        self._require_started()
        raw = self._command(protocol.GET_SYNC, resp_size=4)
        return struct.unpack("<I", raw)[0] != 0

    def get_devmap_raw(self) -> bytes:
        """Read the device's own description of itself, as stored (base64 text)."""
        self._require_started()
        info = self._command(protocol.INFO_DEVMAP, resp_size=4)
        length = struct.unpack("<HH", info)[1]
        if not 0 < length <= DEVMAP_MAX_SIZE:
            raise DeviceError(f"device map length {length} is not plausible")
        blob = bytearray()
        block = 0
        while len(blob) < length:
            want = min(DEVMAP_BLOCK_SIZE, length - len(blob))
            blob += self._command(protocol.GET_DEVMAP, struct.pack("<I", block), resp_size=want)
            block += 1
        return bytes(blob)

    def get_devmap_json(self) -> str:
        """Read the device map and return it as JSON text."""
        raw = self.get_devmap_raw()
        try:
            return zlib.decompress(base64.b64decode(raw, validate=False)).decode("utf-8")
        except (binascii.Error, zlib.error, UnicodeDecodeError) as exc:
            raise DeviceError(f"could not decode the device map: {exc}") from exc

    # -- flash and reboot (only with allow_flash=True) ---------------------

    def flash_segments(self) -> list["flash.Segment"]:
        """The device's flash segments: number, name, size. Read-only."""
        self._require_started()
        info = self._command(protocol.INFO_FLASH, resp_size=16)
        _size, count = struct.unpack_from("<II", info)
        if not 1 <= count <= flash.MAX_SEGMENTS:
            raise DeviceError(f"the device reports {count} flash segments, which this tool does not expect")
        segments = []
        for number in range(count):
            raw = self._command(protocol.INFO_SEGMENT, struct.pack("<I", number), resp_size=24)
            size, flags = struct.unpack_from("<II", raw)
            name = raw[8:24].split(b"\0", 1)[0].decode("ascii", "replace")
            segments.append(flash.Segment(number, name, size, flags))
        return segments

    def _flash_segment(self, name: str) -> "flash.Segment":
        if name not in flash.ERASABLE:
            raise ReadOnlyError(f"the {name} flash segment is never erased or written by this tool")
        for segment in self.flash_segments():
            if segment.name == name:
                if not flash.SEGMENT_MIN <= segment.number <= flash.SEGMENT_MAX:
                    raise DeviceError(f"the {name} segment is at an unexpected place ({segment.number})")
                return segment
        raise DeviceError(f"the device has no {name} flash segment")

    def erase_segment(self, name: str, *, progress=None, sleep=time.sleep) -> None:
        """Erase App_Settings or App_Upgrade and wait for it to finish (usually under 3 s)."""
        segment = self._flash_segment(name)
        request = struct.pack("<II", segment.number, 0)
        self._command(protocol.ERASE_SEGMENT, request)
        last = 0
        for _ in range(flash.ERASE_POLLS):
            sleep(flash.ERASE_POLL_S)
            (done,) = self._command(protocol.GET_ERASE, request, resp_size=1)
            if done == flash.ERASE_DONE:
                if progress:
                    progress(segment.blocks, segment.blocks)
                return
            if done < last:
                raise DeviceError(f"erasing {name} went backwards ({last} -> {done}); stopped")
            last = done
            if progress:
                progress(max(done - 1, 0), segment.blocks)
        raise DeviceError(f"erasing {name} did not finish in {flash.ERASE_POLLS * flash.ERASE_POLL_S:.0f} s")

    def write_firmware(self, data: bytes, *, progress=None) -> None:
        """Write a firmware image into App_Upgrade, which must have just been erased."""
        segment = self._flash_segment(flash.FIRMWARE_SEGMENT)
        if not data or len(data) > segment.size:
            raise DeviceError(f"the firmware is {len(data)} bytes; the {segment.name} segment holds {segment.size}")
        for offset in range(0, len(data), flash.WRITE_CHUNK):
            chunk = data[offset : offset + flash.WRITE_CHUNK]
            self._command(protocol.WRITE_SEGMENT, struct.pack("<III", segment.number, offset, 0) + chunk)
            if progress:
                progress(offset + len(chunk), len(data))

    def reboot(self) -> None:
        """Restart the device. It leaves USB at once, so no proper reply is expected."""
        self._require_started()
        try:
            self._command(protocol.REBOOT)
        except NoAckError:  # it restarted before acknowledging
            pass
        except Exception as exc:  # the USB link dropped mid-reply, which is what a restart does
            if type(exc).__name__ != "UsbError" and not isinstance(exc, OSError):
                raise  # a refused command, or one this session may not send, is a real failure
        self._started = False

    # -- writes (only with allow_writes=True) -------------------------------

    # Settings stored as plain data that this tool may write directly.
    _DIRECT_WRITE_SETTINGS = (
        model.SETTING_MIXER_STATE,
        model.SETTING_MIXER_SPLIT,
        model.SETTING_MIX_BUS_STATES,
        model.SETTING_OUTPUT_SPLIT,
        model.SETTING_FP_SLEEP_TIME,
    )

    def _set_data(self, offset: int, data: bytes, extra: tuple[int, int] | None = None) -> None:
        """Write bytes into the data space, but only where this tool is meant to."""
        value_offset, index_offset = self.devmap.parameter_buffer
        allowed = [(value_offset, value_offset + 1), (index_offset, index_offset + 1)]
        if extra:
            allowed.append(extra)
        for name in self._DIRECT_WRITE_SETTINGS:
            member = self._member(name)
            allowed.append((member.offset, member.offset + member.size))
        end = offset + len(data)
        if not data or not any(start <= offset and end <= stop for start, stop in allowed):
            raise ReadOnlyError(f"refusing to write {len(data)} bytes at offset 0x{offset:x}")
        self._command(protocol.SET_DATA, struct.pack("<II", offset, len(data)) + bytes(data))

    def set_setting(self, name: str, index: int, value: int) -> None:
        """Change one switch or level through the parameter buffer."""
        member = self._member(name)
        if not member.pbuf or member.activate not in model.SAFE_ACTIVATE_VALUES or member.elem_size != 1:
            raise ReadOnlyError(f"{name} is not a setting this tool changes")
        if not 0 <= index < member.count or not 0 <= value <= 0xFF:
            raise ValueError(f"{name}[{index}] = {value} is out of range")
        if name in model.MUTEABLE_SETTINGS:
            # The device mutes itself during the change: 0x02 asks for on, 0x03 for off.
            value = (0 if value else 1) | 0x02
        value_offset, index_offset = self.devmap.parameter_buffer
        self._set_data(index_offset, bytes([index]))
        self._set_data(value_offset, bytes([value]))
        self._command(protocol.DATA_CMD, struct.pack("<I", member.activate))

    def set_sleep_time(self, seconds: int) -> None:
        """How long the front panel stays lit when nothing happens, in seconds."""
        member = self._member(model.SETTING_FP_SLEEP_TIME)
        if member.pbuf or member.activate not in model.SAFE_ACTIVATE_VALUES or member.fmt != "I" or member.count != 1:
            raise ReadOnlyError("the front panel sleep time is not stored the way this tool expects")
        if not 0 <= seconds <= model.SLEEP_TIME_MAX_S:
            raise ValueError("sleep time out of range")
        self._set_data(member.offset, struct.pack("<I", seconds))
        self._command(protocol.DATA_CMD, struct.pack("<I", member.activate))

    def set_autogain(self, index: int, run: bool) -> None:
        """Start (or cancel) Auto Gain on one input. The Scarlett then listens and sets the gain itself."""
        member = self._member(model.SETTING_AUTOGAIN)
        if not member.pbuf or member.activate != model.AUTOGAIN_ACTIVATE or member.elem_size != 1:
            raise ReadOnlyError("auto gain is not stored the way this tool expects")
        if not 0 <= index < member.count:
            raise ValueError("auto gain input out of range")
        value_offset, index_offset = self.devmap.parameter_buffer
        self._set_data(index_offset, bytes([index]))
        self._set_data(value_offset, bytes([1 if run else 0]))
        self._command(protocol.DATA_CMD, struct.pack("<I", member.activate))

    def set_device_switch(self, key: str, on: bool) -> None:
        """Standalone mode or 48V persistence: write the flag, then ask the device to save its settings.

        DATA_CMD 6 (save settings) is how the Linux driver stores these switches on 3rd Gen models. It offers no
        such switches on 4th Gen and never sends 6 there: on 4th Gen this step is this tool's own, proven only on
        firmware 2452, and not yet checked across a power cycle.
        """
        name = model.DEVICE_SWITCHES.get(key)
        if name is None:
            raise ReadOnlyError(f"{key} is not a device switch this tool changes")
        member = self._member(name)
        if member.pbuf or member.activate is not None or member.elem_size != 1 or member.count != 1:
            raise ReadOnlyError(f"{name} is not stored the way this tool expects")
        self._set_data(member.offset, bytes([1 if on else 0]), extra=(member.offset, member.offset + 1))
        self._command(protocol.DATA_CMD, struct.pack("<I", model.CONFIG_SAVE_ACTIVATE))

    def set_output_split(self, pair: int, split: bool) -> None:
        """Whether Focusrite Control 2 shows an output pair as two mono outputs."""
        member = self._member(model.SETTING_OUTPUT_SPLIT)
        if not 0 <= pair < member.count:
            raise ValueError("output pair out of range")
        self._set_data(member.element_offset(pair), bytes([1 if split else 0]))

    def _pack_view(self, member, values: dict) -> bytes:
        fields = self.devmap.struct_fields(member.struct)
        data = bytearray(member.elem_size)
        for field, key in (("levelDb", "level"), ("pan", "pan"), ("mute", "mute"), ("solo", "solo"),
                           ("effectiveMute", "effective_mute")):
            offset, fmt = fields[field]
            struct.pack_into("<" + fmt, data, offset, int(values.get(key, 0)))
        return bytes(data)

    def set_mix_bus(self, bus: int, values: dict) -> None:
        """Store one mix's own level and mute as Focusrite Control 2 keeps it."""
        member = self._member(model.SETTING_MIX_BUS_STATES)
        if not 0 <= bus < member.count:
            raise ValueError("mix bus out of range")
        self._set_data(member.element_offset(bus), self._pack_view(member, values))

    def set_mixer_view_channel(self, mix: int, channel: int, values: dict) -> None:
        """Store one channel's fader/pan/mute/solo as Focusrite Control 2 keeps it."""
        member = self._member(model.SETTING_MIXER_STATE)
        if not (0 <= mix < model.STEREO_MIXES and 0 <= channel < model.NUM_MIX_INPUTS):
            raise ValueError("mixer channel out of range")
        self._set_data(
            member.offset + (mix * model.NUM_MIX_INPUTS + channel) * member.elem_size, self._pack_view(member, values)
        )

    def set_mixer_split(self, pair: int, split: bool) -> None:
        member = self._member(model.SETTING_MIXER_SPLIT)
        self._set_data(member.element_offset(pair), bytes([1 if split else 0]))

    def set_mix(self, mix_num: int, levels: list[int]) -> None:
        """Set the raw level of every mixer input into mono mix `mix_num`."""
        self._require_started()
        if not 0 <= mix_num < model.NUM_MIXES or len(levels) != model.NUM_MIX_INPUTS:
            raise ValueError("mix out of range")
        if any(not 0 <= v <= model.MIX_RAW_MAX for v in levels):
            raise ValueError("mixer level out of range")
        self._command(protocol.SET_MIX, struct.pack(f"<H{len(levels)}H", mix_num, *levels))

    def set_mux(self, routing: dict[int, int]) -> None:
        """Replace the whole routing table (destination ID -> source ID)."""
        self._require_started()
        dests = model.all_dest_ids()
        if set(routing) != set(dests) or not all(model.is_valid_source(s) for s in routing.values()):
            raise ValueError("routing table is incomplete or names an unknown source")
        entries = [model.encode_mux_entry(d, routing[d]) for d in dests]
        for table in range(model.MUX_TABLES):
            self._command(protocol.SET_MUX, struct.pack(f"<HH{len(entries)}I", 0, table, *entries))
