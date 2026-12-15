# SPDX-License-Identifier: GPL-2.0-only
"""A pretend Scarlett 4i4 4th Gen that speaks the protocol in memory.

Every value in it is synthetic, including its device map: the settings sit
at made-up offsets (not the real firmware's), which proves the tool finds
them through the map and never by a fixed address. It is strict about the
things the real device is strict about (sequence numbers, sizes) and it
records every command so a test can prove a read-only operation sent no
write.
"""

from __future__ import annotations

import base64
import json
import struct
import zlib

from scarlett_cli import model, protocol
from scarlett_cli.devmap import DeviceMap

SYNTHETIC_FIRMWARE = 2452
_SIZES = {"uint8": 1, "int8": 1, "bool": 1, "uint16": 2, "int16": 2, "uint32": 4, "eBrightnessMode": 1}
_CHANNEL_STRUCT = "appSpaceMixerChannelParams"


def synthetic_devmap(product_name: str = model.MODEL_NAME) -> dict:
    """A device map in the real format with an invented layout."""
    members: dict = {}
    cursor = 0x40

    def add(name, type_, shape=None, activate=None, mask=None, pbuf=False, gap=3):
        nonlocal cursor
        count = 1
        for n in shape or []:
            count *= n
        size = (5 if type_ == _CHANNEL_STRUCT else _SIZES[type_]) * count
        members[name] = {
            "type": type_,
            "offset": cursor,
            "size": size,
            "array-shape": shape,
            "notify-device": activate,
            "notify-client": mask,
            "set-via-parameter-buffer": pbuf,
        }
        cursor += size + gap

    add("outputVol", "int16", [6], activate=1, mask=0x80000000)
    add("enableMSD", "uint8")
    add("instInput", "uint8", [2], 13, 0x02000000, True)
    add("inputAir", "uint8", [2], 15, 0x00800000, True)
    add("enablePhantomPower", "uint8", [2], 11, 0x04000000, True)
    add("preampInputGain", "uint8", [2], 12, 0x20000000, True)
    add("parameterValue", "uint8", gap=0)
    add("parameterChannel", "uint8")
    add("meanTargetNegDBFS", "uint8", None, 23, 0x00400000, True)
    add("peakTargetNegDBFS", "uint8", None, 24, 0x00400000, True)
    add("autogainInProgress", "uint8", [2], 10, 0x00400000, True)
    add("autogainExitStatus", "uint8", [2], 10, 0x00400000)
    add("clipSafe", "uint8", [2], 14, 0x00200000, True)
    add("selectedInput", "uint8", None, 16, 0x01000000, True)
    add("inputChannelsLink", "uint8", [2], 17, 0x01000000, True)
    add("usb2Selected", "uint8", None, None, 0x08000000)
    add("lineBoost", "uint8", [2], 39, 0x00100000, True)
    add("inLowVoltageState", "uint8", None, None, 0x40000000)
    add("mixerState", _CHANNEL_STRUCT, [3, 10])
    add("mixBusStates", _CHANNEL_STRUCT, [6])
    add("splitToMono", "bool", [4])
    add("mixerSplitToMono", "bool", [5])
    add("brightness", "eBrightnessMode", None, 36, None, True)
    add("frontPanelSleep", "bool", None, 37, None, True)
    add("frontPanelSleepTime", "uint32", None, 38)
    add("inputTRSPresent", "uint8", [4], None, 0x10000000)
    add("enableStandalone", "uint8")
    add("enablePhantomPersist", "uint8")
    add("powerCycleCounter", "uint32")
    add("totalSecondsCounter", "uint32")

    def field(type_, offset):
        return {"type": type_, "offset": offset, "size": 1, "array-shape": None}

    return {
        "note": "synthetic placeholder device map",
        # Only here to make the map too big for one 1024-byte block.
        "padding": [(i * 2654435761) % 1000003 for i in range(700)],
        "enums": {
            "eBrightnessMode": {
                "enumerators": {"eBrightness_High": 0, "eBrightness_Medium": 1, "eBrightness_Low": 2},
                "type": "uint8",
            },
        },
        "structs": {
            _CHANNEL_STRUCT: {
                "members": {
                    "levelDb": field("int8", 0),
                    "pan": field("int8", 1),
                    "mute": field("bool", 2),
                    "solo": field("bool", 3),
                    "effectiveMute": field("bool", 4),
                },
                "parameter-buffer": None,
            },
            "APP_SPACE": {
                "members": members,
                "parameter-buffer": {"index": "parameterChannel", "value": "parameterValue"},
            },
        },
        "device-specification": {
            "product-name": product_name,
            "sources": [
                {"name": f"synthetic source {i}", "router-pin": pin}
                for i, pin in enumerate(model.all_source_ids())
                if pin != model.PORT_NONE
            ],
            "destinations": [
                {"name": f"synthetic destination {i}", "router-pin": pin}
                for i, pin in enumerate(model.all_dest_ids())
            ],
            "mixes": [{"name": name} for name in model.STEREO_MIX_NAMES],
        },
    }


def _ack(extra_bits: int = 0) -> bytes:
    return struct.pack("<II", protocol.NOTIFY_ACK | extra_bits, 0)


class FakeScarlett:
    def __init__(self, firmware: int = SYNTHETIC_FIRMWARE, devmap: dict | None = None):
        self.firmware = firmware
        self.devmap_data = devmap if devmap is not None else synthetic_devmap()
        self.map = DeviceMap(self.devmap_data)
        self.memory = bytearray(0x400)
        self.mix = [[0] * model.NUM_MIX_INPUTS for _ in range(model.NUM_MIXES)]
        self.mux: dict[int, int] = {}
        self._safe_pulled: set[int] = set()
        # Auto Gain: how many reads of the "in progress" flag it stays busy for, and how it ends
        # (exit status, gain it settles on) per input.
        self.autogain_reads = 2
        self.autogain_outcome = {0: (0, 41), 1: (0, 17)}
        self._autogain_left: dict[int, int] = {}
        self._autogain_before: dict[int, int] = {}
        self.meters = [0] * model.NUM_MUX_DESTS  # one per routing destination, device order
        self.devmap_blob = base64.b64encode(zlib.compress(json.dumps(self.devmap_data).encode()))
        self.closed = False

        # Flash: (name, size) per segment, as the real 4i4 lists them; contents start as 0x5a filler.
        self.segments = [("App_Gold", 0x40000), ("App_Upgrade", 0x40000), ("App_Disk", 0x30000),
                         ("App_Env", 0x10000), ("App_Settings", 0x40000)]
        self.flash = {i: bytearray(b"\x5a" * 64) for i in range(len(self.segments))}
        self.erased: list[str] = []  # segment names, in the order they were erased
        self._erasing: dict[int, int] = {}  # segment -> GET_ERASE polls left before it reports done
        self.erase_polls = 3
        self.rebooted = False
        self.firmware_after_reboot: int | None = None  # what it comes back running (None: the same)
        self.config_saves = 0

        # What the client did.
        self.commands: list[tuple[int, bytes]] = []
        self.violations: list[str] = []

        # Fault injection.
        self.stale_notifications: list[bytes] = []
        self.suppress_ack = False
        self.ack_extra_bits = 0
        self.noise_before_ack: list[bytes] = []
        self.reply_error = 0
        self.refuse_commands: dict[int, int] = {}  # command -> how many of it succeed before each is refused
        self.disconnect_on_reboot = False  # REBOOT: no acknowledgement, as when the real device leaves USB at once
        self.reply_wrong_seq = False
        self.reply_short = False

        self._expected_seq: int | None = None
        self._pending: bytes | None = None
        self._notifications: list[bytes] = []
        if self.map.has("mixerState"):
            self._load_defaults()

    # -- synthetic contents ---------------------------------------------

    def _load_defaults(self) -> None:
        self.poke("instInput", [0, 1])
        self.poke("inputAir", [0, 2])
        self.poke("enablePhantomPower", [1, 0])
        self.poke("preampInputGain", [30, 4])
        self.poke("clipSafe", [0, 1])
        self.poke("autogainInProgress", [0, 0])
        self.poke("autogainExitStatus", [7, 6])
        self.poke("meanTargetNegDBFS", [18])
        self.poke("peakTargetNegDBFS", [12])
        self.poke("selectedInput", [1])
        self.poke("inputChannelsLink", [0, 0])
        self.poke("lineBoost", [0, 1])
        self.poke("outputVol", [-20, -20, 0, 0, -35, -35])
        self.poke("usb2Selected", [0])
        self.poke("inLowVoltageState", [0])
        self.poke("enableMSD", [0])
        self.poke("brightness", [1])
        self.poke("frontPanelSleep", [1])
        self.poke("frontPanelSleepTime", [600])
        self.poke("mixerSplitToMono", [1, 1, 0, 0, 0])
        self.poke("inputTRSPresent", [0, 1, 0, 0])
        self.poke("enableStandalone", [1])
        self.poke("enablePhantomPersist", [0])
        self.poke("powerCycleCounter", [12])
        self.poke("totalSecondsCounter", [7200 * 3])

        a, m, p = model.PORT_ANALOGUE, model.PORT_MIX, model.PORT_PCM
        # Outputs 1-2 and headphones from Mix A, 3-4 from Mix B, loopback from Mix C.
        self.mux = {
            a + 0: m + 0, a + 1: m + 1, a + 2: m + 2, a + 3: m + 3, a + 4: m + 0, a + 5: m + 1,
            p + 0: m + 6, p + 1: m + 7, p + 2: a + 2, p + 3: a + 3, p + 4: m + 4, p + 5: m + 5,
            m + 10: a + 0, m + 11: a + 1,
        }
        for i, source in enumerate(model.MIXER_CHANNEL_SOURCES):
            self.mux[m + i] = source

        # Mixer view: every channel off, then a few faders up.
        for mix in range(model.STEREO_MIXES):
            for ch in range(model.NUM_MIX_INPUTS):
                self.set_view(mix, ch, level=model.MIXER_VIEW_OFF)
        self.set_view(0, 2, level=0)  # Analogue 3 in Mix A (mono, centre)
        self.set_view(0, 3, level=0)  # Analogue 4 in Mix A
        self.set_view(0, 4, level=0, mute=True)  # Playback 1 in Mix A, muted
        self.set_view(0, 5, level=0, mute=True)  # Playback 2 in Mix A, muted
        self.set_view(1, 6, level=0)  # Playback 3-4 in Mix B
        self.set_view(1, 7, level=0)
        self.set_view(2, 4, level=0)  # Playback 1-2 in Mix C
        self.set_view(2, 5, level=0)

        unity, centre = model.MIX_UNITY, 5792
        self.mix[0][2] = self.mix[1][2] = centre
        self.mix[0][3] = self.mix[1][3] = centre
        self.mix[2][6] = unity
        self.mix[3][7] = unity
        self.mix[4][4] = unity
        self.mix[5][5] = unity

    def poke(self, name: str, values: list[int]) -> None:
        """Set a named setting in the pretend device's memory."""
        member = self.map.member(name)
        struct.pack_into(f"<{len(values)}{member.fmt}", self.memory, member.offset, *values)

    def peek(self, name: str) -> list[int]:
        member = self.map.member(name)
        return member.unpack(bytes(self.memory[member.offset : member.offset + member.size]))

    def set_view(self, mix: int, ch: int, *, level: int, pan: int = 0, mute: bool = False, solo: bool = False,
                 effective_mute: bool | None = None) -> None:
        member = self.map.member("mixerState")
        base = member.offset + (mix * model.NUM_MIX_INPUTS + ch) * 5
        eff = mute if effective_mute is None else effective_mute
        struct.pack_into("<bbBBB", self.memory, base, level, pan, int(mute), int(solo), int(eff))

    def get_view(self, mix: int, ch: int) -> tuple[int, int, int, int, int]:
        member = self.map.member("mixerState")
        base = member.offset + (mix * model.NUM_MIX_INPUTS + ch) * 5
        return struct.unpack_from("<bbBBB", self.memory, base)

    @property
    def write_commands(self) -> list[tuple[int, bytes]]:
        return [(c, p) for c, p in self.commands if c not in protocol.READ_COMMANDS]

    # -- Transport interface -------------------------------------------

    def control_in(self, request: int, length: int) -> bytes:
        if request == protocol.REQ_INIT:
            self._notifications = list(self.stale_notifications)
            return bytes(length)
        if request != protocol.REQ_RESP:
            self.violations.append(f"unexpected IN request {request}")
            return b""
        if self._pending is None:
            self.violations.append("response read with nothing pending")
            return b""
        reply, self._pending = self._pending, None
        if self.reply_short:
            reply = reply[:-1]
        return reply[:length]

    def control_out(self, request: int, data: bytes) -> None:
        if request != protocol.REQ_CMD:
            self.violations.append(f"unexpected OUT request {request}")
            return
        cmd, seq, payload = protocol.parse_request(data)
        self.commands.append((cmd, payload))

        is_init = cmd in (protocol.INIT_1, protocol.INIT_2) and seq == 1
        if is_init:
            self._expected_seq = 2
        else:
            if self._expected_seq is None:
                self.violations.append("command before init")
            elif seq != self._expected_seq:
                self.violations.append(f"seq {seq}, expected {self._expected_seq}")
            self._expected_seq = (seq + 1) & 0xFFFF

        refused = cmd in self.refuse_commands and self.refuse_commands[cmd] <= 0
        if cmd in self.refuse_commands:
            self.refuse_commands[cmd] -= 1
        error = 1 if refused else self.reply_error
        body = b"" if refused else self._handle(cmd, payload)  # a refused command changes nothing
        reply_seq = 0 if is_init else seq
        if self.reply_wrong_seq:
            reply_seq = (seq + 7) & 0xFFFF
        self._pending = protocol.build_response(cmd, reply_seq, body, error=error)
        self._notifications.extend(self.noise_before_ack)
        if cmd == protocol.REBOOT and self.disconnect_on_reboot:
            return
        if not self.suppress_ack:
            self._notifications.append(_ack(self.ack_extra_bits))

    def read_notification(self, timeout_s: float) -> bytes | None:
        if self._notifications:
            return self._notifications.pop(0)
        return None

    def close(self) -> None:
        self.closed = True

    # -- command handling ----------------------------------------------

    def _handle(self, cmd: int, payload: bytes) -> bytes:
        if cmd == protocol.INIT_1:
            return b""
        if cmd == protocol.INIT_2:
            body = bytearray(84)
            struct.pack_into("<I", body, 8, self.firmware)
            return bytes(body)
        if cmd == protocol.GET_DATA:
            offset, size = struct.unpack("<II", payload)
            if self._autogain_left and offset == self.map.member("autogainInProgress").offset:
                self._autogain_tick()
            return bytes(self.memory[offset : offset + size])
        if cmd == protocol.GET_MIX:
            mix_num, count = struct.unpack("<HH", payload)
            return struct.pack(f"<{count}H", *self.mix[mix_num][:count])
        if cmd == protocol.GET_MUX:
            _num, count = struct.unpack("<HH", payload)
            entries = [model.encode_mux_entry(d, self.mux.get(d, 0)) for d in model.all_dest_ids()]
            return struct.pack(f"<{count}I", *entries[:count])
        if cmd == protocol.GET_SYNC:
            return struct.pack("<I", 1)
        if cmd == protocol.GET_METER:
            _pad, count, magic = struct.unpack("<HHI", payload)
            if magic != 1:
                self.violations.append("GET_METER without its magic number")
            return struct.pack(f"<{count}I", *self.meters[:count])
        if cmd == protocol.INFO_DEVMAP:
            return struct.pack("<HH", 0, len(self.devmap_blob))
        if cmd == protocol.GET_DEVMAP:
            (block,) = struct.unpack("<I", payload)
            return self.devmap_blob[block * 1024 : (block + 1) * 1024]
        if cmd == protocol.SET_DATA:
            offset, size = struct.unpack_from("<II", payload)
            if len(payload) != 8 + size:
                self.violations.append("SET_DATA size does not match its data")
            self.memory[offset : offset + size] = payload[8 : 8 + size]
            return b""
        if cmd == protocol.DATA_CMD:
            (activate,) = struct.unpack("<I", payload)
            self._activate(activate)
            return b""
        if cmd == protocol.SET_MIX:
            count = (len(payload) - 2) // 2
            mix_num, *values = struct.unpack(f"<H{count}H", payload)
            if count != model.NUM_MIX_INPUTS:
                self.violations.append(f"SET_MIX with {count} values")
            self.mix[mix_num][:count] = values
            return b""
        if cmd == protocol.SET_MUX:
            count = (len(payload) - 4) // 4
            _pad, _table, *entries = struct.unpack(f"<HH{count}I", payload)
            if [model.decode_mux_entry(e)[0] for e in entries] != model.all_dest_ids():
                self.violations.append("SET_MUX destinations are not in the device's order")
            for entry in entries:
                dest, source = model.decode_mux_entry(entry)
                self.mux[dest] = source
            return b""
        if cmd == protocol.INFO_FLASH:
            return struct.pack("<II8x", sum(size for _n, size in self.segments), len(self.segments))
        if cmd == protocol.INFO_SEGMENT:
            (number,) = struct.unpack("<I", payload)
            name, size = self.segments[number]
            return struct.pack("<II16s", size, 0, name.encode())
        if cmd == protocol.ERASE_SEGMENT:
            number, pad = struct.unpack("<II", payload)
            if pad or not 1 <= number <= 4:
                self.violations.append(f"ERASE_SEGMENT of segment {number}")
                return b""
            self.erased.append(self.segments[number][0])
            self.flash[number] = bytearray()
            self._erasing[number] = self.erase_polls
            return b""
        if cmd == protocol.GET_ERASE:
            number, _pad = struct.unpack("<II", payload)
            left = self._erasing.get(number, 0)
            if left <= 0:
                return bytes([0xFF])
            self._erasing[number] = left - 1
            return bytes([self.erase_polls - left + 1])
        if cmd == protocol.WRITE_SEGMENT:
            number, offset, pad = struct.unpack_from("<III", payload)
            data = payload[12:]
            if self._erasing.get(number, 0) > 0:
                self.violations.append("WRITE_SEGMENT before the erase finished")
            if self.segments[number][0] != "App_Upgrade" or pad or len(payload) > 1024:
                self.violations.append(f"bad WRITE_SEGMENT to segment {number}")
            if offset != len(self.flash[number]):
                self.violations.append(f"WRITE_SEGMENT at {offset}, expected {len(self.flash[number])}")
            self.flash[number][offset : offset + len(data)] = data
            return b""
        if cmd == protocol.REBOOT:
            self.rebooted = True
            if self.firmware_after_reboot is not None:
                self.firmware = self.firmware_after_reboot
            return b""
        self.violations.append(f"unknown command 0x{cmd:08x}")
        return b""

    def _autogain_tick(self) -> None:
        """One read of the 'in progress' flag: Auto Gain gets a step nearer to finishing."""
        busy = self.map.member("autogainInProgress").offset
        status = self.map.member("autogainExitStatus").offset
        gain = self.map.member("preampInputGain").offset
        for index in list(self._autogain_left):
            self._autogain_left[index] -= 1
            if self._autogain_left[index] > 0:
                continue
            del self._autogain_left[index]
            code, new_gain = self.autogain_outcome[index]
            self.memory[busy + index] = 0
            self.memory[status + index] = code
            # Only a success keeps the new gain; the real device puts the old one back otherwise.
            ok = model.AUTOGAIN_RESULTS[code][0] == "ok"
            self.memory[gain + index] = new_gain if ok else self._autogain_before.pop(index)

    def _activate(self, activate: int) -> None:
        """Act on a DATA_CMD message the way the device does."""
        value_offset, index_offset = self.map.parameter_buffer
        value = self.memory[value_offset]
        index = self.memory[index_offset]
        for name in self.devmap_data["structs"]["APP_SPACE"]["members"]:
            member = self.map.member(name)
            if member.activate != activate:
                continue
            if member.pbuf:
                if name in model.MUTEABLE_SETTINGS:
                    # 0x02 means "going on", 0x03 "going off"; settle at once.
                    value = {0x02: 0x01, 0x03: 0x00}.get(value, value)
                if index >= member.count:
                    self.violations.append(f"{name}: index {index} out of range")
                    return
                before = self.memory[member.offset + index]
                self.memory[member.offset + index] = value
                if name == "autogainInProgress":
                    gain = self.memory[self.map.member("preampInputGain").offset + index]
                    if value and not before:
                        self._autogain_left[index] = self.autogain_reads
                        self._autogain_before[index] = gain
                    elif before and not value:  # cancelled: old gain back, status "cancelled"
                        self._autogain_left.pop(index, None)
                        self.memory[self.map.member("preampInputGain").offset + index] = self._autogain_before.pop(index, gain)
                        self.memory[self.map.member("autogainExitStatus").offset + index] = 6
                if name == "preampInputGain":
                    # As seen on a real 4i4: with Safe on, a raised gain is pulled 6 dB down
                    # a moment later; sending the same gain again then sticks.
                    safe_on = self.memory[self.map.member("clipSafe").offset + index]
                    if safe_on and value > before and value >= 6 and index not in self._safe_pulled:
                        self.memory[member.offset + index] = value - 6
                        self._safe_pulled.add(index)
                    else:
                        self._safe_pulled.discard(index)
                if name == "clipSafe" and bool(before) != bool(value):
                    # As seen on a real 4i4: Safe on takes 6 dB off the gain, Safe off puts 6 dB on.
                    gain = self.map.member("preampInputGain").offset + index
                    if value and self.memory[gain] >= 6:
                        self.memory[gain] -= 6
                    elif not value:
                        self.memory[gain] = min(model.GAIN_MAX, self.memory[gain] + 6)
            return
        if activate == model.CONFIG_SAVE_ACTIVATE:
            self.config_saves += 1
            return
        self.violations.append(f"unknown activate value {activate}")
