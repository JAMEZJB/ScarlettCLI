# SPDX-License-Identifier: GPL-2.0-only
"""The device map: the Scarlett's own description of where its settings live.

4th Gen firmware carries a JSON document listing every setting in its data
space (the "APP_SPACE" struct): offset, type, array shape, which message
activates a write, and whether a write goes through the parameter buffer.
The layout changes between firmware versions, so this tool always asks the
device for its map and never uses a fixed table of offsets.
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass

# How big the settings area can be; offsets beyond this are nonsense.
APP_SPACE_LIMIT = 4096

_SCALARS = {
    "uint8": "B",
    "int8": "b",
    "bool": "B",
    "uint16": "H",
    "int16": "h",
    "uint32": "I",
    "int32": "i",
}


class DeviceMapError(Exception):
    """The device map is missing something this tool needs."""


@dataclass(frozen=True)
class Member:
    """One setting in the data space."""

    name: str
    offset: int
    size: int  # total bytes
    count: int  # number of elements
    shape: tuple[int, ...]
    fmt: str | None  # struct format character of one element, None for structs
    struct: str | None  # struct type name when elements are structs
    activate: int | None  # message that makes the device act on a write
    notify_mask: int | None  # notification bit the device raises on change
    pbuf: bool  # written through the parameter buffer

    @property
    def elem_size(self) -> int:
        return self.size // self.count

    def unpack(self, raw: bytes) -> list[int]:
        if self.fmt is None:
            raise DeviceMapError(f"{self.name} is a list of structs, not numbers")
        return list(struct.unpack(f"<{self.count}{self.fmt}", raw))

    def element_offset(self, index: int) -> int:
        if not 0 <= index < self.count:
            raise DeviceMapError(f"{self.name} has no element {index}")
        return self.offset + index * self.elem_size


class DeviceMap:
    def __init__(self, data: dict):
        try:
            self._enums = data["enums"]
            self._structs = data["structs"]
            self._spec = data["device-specification"]
            app = self._structs["APP_SPACE"]
            self._members_raw = app["members"]
            self._pbuf = app.get("parameter-buffer") or {}
        except (KeyError, TypeError) as exc:
            raise DeviceMapError(f"the device map is not in the expected form ({exc})") from exc
        self._members: dict[str, Member] = {}

    @classmethod
    def from_json(cls, text: str) -> "DeviceMap":
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise DeviceMapError(f"the device map is not valid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise DeviceMapError("the device map is not a JSON object")
        return cls(data)

    # -- settings ---------------------------------------------------------

    def has(self, name: str) -> bool:
        return name in self._members_raw

    def member(self, name: str) -> Member:
        if name in self._members:
            return self._members[name]
        try:
            raw = self._members_raw[name]
        except KeyError:
            raise DeviceMapError(f"this firmware has no setting called {name!r}") from None
        try:
            offset = int(raw["offset"])
            size = int(raw["size"])
            shape = tuple(int(n) for n in (raw.get("array-shape") or ()))
            type_name = raw["type"]
        except (KeyError, TypeError, ValueError) as exc:
            raise DeviceMapError(f"setting {name!r} is malformed in the device map ({exc})") from exc

        count = 1
        for n in shape:
            count *= n
        fmt, struct_name = self._resolve_type(type_name)
        if count < 1 or size < 1 or size % count:
            raise DeviceMapError(f"setting {name!r} has an impossible size")
        if fmt is not None and struct.calcsize(fmt) != size // count:
            raise DeviceMapError(f"setting {name!r}: type {type_name} does not fit its size")
        if not 0 <= offset or offset + size > APP_SPACE_LIMIT:
            raise DeviceMapError(f"setting {name!r} lies outside the settings area")

        activate = raw.get("notify-device")
        mask = raw.get("notify-client")
        member = Member(
            name=name,
            offset=offset,
            size=size,
            count=count,
            shape=shape,
            fmt=fmt,
            struct=struct_name,
            activate=int(activate) if activate is not None else None,
            notify_mask=int(mask) if mask is not None else None,
            pbuf=bool(raw.get("set-via-parameter-buffer")),
        )
        self._members[name] = member
        return member

    def _resolve_type(self, type_name: str) -> tuple[str | None, str | None]:
        if type_name in _SCALARS:
            return _SCALARS[type_name], None
        enum = self._enums.get(type_name)
        if isinstance(enum, dict) and enum.get("type") in _SCALARS:
            return _SCALARS[enum["type"]], None
        if type_name in self._structs:
            return None, type_name
        raise DeviceMapError(f"unknown type {type_name!r} in the device map")

    def struct_fields(self, struct_name: str) -> dict[str, tuple[int, str]]:
        """Fields of a struct type: name -> (offset within the struct, format)."""
        try:
            members = self._structs[struct_name]["members"]
        except (KeyError, TypeError):
            raise DeviceMapError(f"the device map has no struct {struct_name!r}") from None
        fields = {}
        for name, raw in members.items():
            fmt, _ = self._resolve_type(raw["type"])
            if fmt is None:
                raise DeviceMapError(f"{struct_name}.{name} is a nested struct")
            fields[name] = (int(raw["offset"]), fmt)
        return fields

    @property
    def parameter_buffer(self) -> tuple[int, int]:
        """Offsets of the parameter buffer: (value, index)."""
        try:
            value = self.member(self._pbuf["value"])
            index = self.member(self._pbuf["index"])
        except KeyError:
            raise DeviceMapError("the device map does not describe a parameter buffer") from None
        if value.size != 1 or index.size != 1:
            raise DeviceMapError("the parameter buffer is not one byte wide")
        return value.offset, index.offset

    def enum(self, name: str) -> dict[str, int]:
        try:
            return dict(self._enums[name]["enumerators"])
        except (KeyError, TypeError):
            raise DeviceMapError(f"the device map has no enum {name!r}") from None

    # -- description of the hardware ---------------------------------------

    @property
    def product_name(self) -> str:
        return str(self._spec.get("product-name", ""))

    def _pins(self, key: str) -> dict[int, str]:
        pins: dict[int, str] = {}
        for entry in self._spec.get(key, []):
            pins[int(entry["router-pin"])] = str(entry["name"])
        return pins

    @property
    def source_pins(self) -> dict[int, str]:
        """Routing sources: hardware ID -> the device's own name for it."""
        return self._pins("sources")

    @property
    def destination_pins(self) -> dict[int, str]:
        return self._pins("destinations")

    @property
    def mix_names(self) -> list[str]:
        return [str(m["name"]) for m in self._spec.get("mixes", [])]
