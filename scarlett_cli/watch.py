# SPDX-License-Identifier: GPL-2.0-only
"""Print what changes on the Scarlett while it is watched: buttons, knobs, plugs, other apps.

The device announces most changes on its interrupt endpoint; this re-reads
everything when it does, and every `interval` seconds anyway (a whole read
takes about 30 ms), then prints the differences in words. It sends only
read commands.
"""

from __future__ import annotations

import json
import time
from typing import Callable

from . import plan, state
from .client import ScarlettClient

# Parts of a state that repeat another part or are not settings.
_SKIP = ("format", "model", "firmware", "mixer/", "status/output_levels_db/", "status/hours_powered")


def flatten(state_dict: dict) -> dict[str, object]:
    """Every value in a state, as path -> value, for comparing two readings."""
    flat: dict[str, object] = {}

    def walk(value, path):
        if isinstance(value, dict):
            for key, child in value.items():
                walk(child, f"{path}/{key}" if path else str(key))
        elif isinstance(value, list):
            for i, child in enumerate(value):
                walk(child, f"{path}/{i + 1}")
        else:
            flat[path] = value

    walk(state_dict, "")
    return {p: v for p, v in flat.items() if not (p in _SKIP or p.startswith(tuple(s for s in _SKIP if s.endswith("/"))))}


_STATUS_WORDS = {
    "status/output_knob_db": "Output knob (dB)",
    "status/headphone_knob_db": "Headphone knob (dB)",
    "status/power": "Power",
    "status/sync": "Clock",
    "status/msd_mode": "Easy Start mode",
    "status/power_cycles": "Times powered on",
    "device/standalone": "Standalone",
    "device/phantom_persist": "48V remembered at power-on",
}


def describe(path: str) -> str:
    if path in _STATUS_WORDS:
        return _STATUS_WORDS[path]
    parts = path.split("/")
    if parts[:2] == ["status", "jack_plugged"]:
        return f"Jack in input {parts[2]}"
    if parts[:2] == ["status", "autogain_status"]:
        return f"Input {parts[2]} last Auto Gain"
    return plan._describe_path(path)


def _show(path: str, value) -> str:
    if path.startswith("status/autogain_status/") and isinstance(value, str):
        return state.describe_autogain_status(value)
    if isinstance(value, bool):
        if path.startswith("status/jack_plugged/"):
            return "plugged in" if value else "unplugged"
        return "on" if value else "off"
    return "?" if value is None else str(value)


def changes(before: dict, after: dict) -> list[tuple[str, object, object]]:
    old, new = flatten(before), flatten(after)
    return [(p, old.get(p), new.get(p)) for p in sorted(set(old) | set(new)) if old.get(p) != new.get(p)]


def run(
    client: ScarlettClient,
    emit: Callable[[str], None],
    *,
    as_json: bool = False,
    interval: float = 0.5,
    should_stop: Callable[[], bool] = lambda: False,
    clock: Callable[[], float] = time.time,
) -> None:
    """Watch until should_stop() is true (or Ctrl-C), printing one line per change."""
    previous = state.read_state(client)
    while not should_stop():
        client.wait_for_change(interval)
        current = state.read_state(client)
        stamp = time.strftime("%H:%M:%S", time.localtime(clock()))
        for path, was, now in changes(previous, current):
            if as_json:
                emit(json.dumps({"time": stamp, "setting": path, "from": was, "to": now}))
            else:
                emit(f"{stamp}  {describe(path)}: {_show(path, was)} -> {_show(path, now)}")
        previous = current
