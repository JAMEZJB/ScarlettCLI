# SPDX-License-Identifier: GPL-2.0-only
"""Read every setting from the device into one plain dictionary, and print it.

The dictionary is what `show --json` prints and what `save` writes, so it
uses names and units a person can edit: dB for mixer levels ("off" for
silence), names for routing.

The mixer appears twice, because the device holds it twice:

- "mixer" is what the hardware is doing: the level of every mixer input
  into each of the six mono mixes.
- "mixer_view" is what Focusrite Control 2 shows: per stereo mix, each
  channel's fader, pan, mute and solo. The app stores this in the device
  and works the hardware levels out from it; `mixer_from_view` does the
  same sum.
"""

from __future__ import annotations

import copy
import math
import struct

from . import labels as labels_mod
from . import model
from .client import ScarlettClient

STATE_FORMAT = "scarlett-cli-state/1"
OFF = "off"


class UnsupportedMixError(Exception):
    """A mixer setting whose effect on the hardware has not been worked out yet."""


def db_value(raw: int) -> float | str:
    """A raw mixer value as dB rounded to 0.01, or "off"."""
    if raw <= 0:
        return OFF
    return round(model.mix_raw_to_db(raw), 2)


def raw_value(level: float | int | str) -> int:
    """The raw mixer value for a dB number or "off"."""
    if isinstance(level, str):
        if level.strip().lower() in (OFF, "-inf", "mute", "muted"):
            return 0
        level = float(level)
    return model.mix_db_to_raw(float(level))


def same_level(raw_a: int, raw_b: int) -> bool:
    """True when two raw mixer values are the same to within 0.01 dB."""
    if raw_a == raw_b:
        return True
    if raw_a <= 0 or raw_b <= 0:
        return False
    return abs(model.mix_raw_to_db(raw_a) - model.mix_raw_to_db(raw_b)) <= 0.011


def _enum(names: tuple[str, ...], value: int) -> str:
    return names[value] if 0 <= value < len(names) else f"unknown({value})"


def routing_order() -> list[int]:
    """Destination IDs in the order people think of them."""
    ids = [model.PORT_ANALOGUE + i for i in range(model.ANALOGUE_OUTPUTS)]
    ids += [model.PORT_PCM + i for i in range(model.PCM_DESTS)]
    ids += [model.PORT_MIX + i for i in range(model.MIX_DESTS)]
    return ids


# --- the mixer as Focusrite Control 2 shows it -----------------------------


def read_mixer_view(client: ScarlettClient) -> dict:
    """Read the stored fader/pan/mute/solo of every channel in every stereo mix."""
    fields = client.devmap.struct_fields("appSpaceMixerChannelParams")
    member = client.devmap.member(model.SETTING_MIXER_STATE)
    if member.shape != (model.STEREO_MIXES, model.NUM_MIX_INPUTS):
        raise UnsupportedMixError("the device's mixer is not the 3 x 10 shape this tool expects")
    raw = client.get_setting_bytes(model.SETTING_MIXER_STATE)

    def field(base: int, name: str) -> int:
        offset, fmt = fields[name]
        return struct.unpack_from("<" + fmt, raw, base + offset)[0]

    mixes = {}
    for mix in range(model.STEREO_MIXES):
        channels = {}
        for ch in range(model.NUM_MIX_INPUTS):
            base = (mix * model.NUM_MIX_INPUTS + ch) * member.elem_size
            channels[model.MIXER_CHANNEL_NAMES[ch]] = {
                "level": field(base, "levelDb"),
                "pan": field(base, "pan"),
                "mute": bool(field(base, "mute")),
                "solo": bool(field(base, "solo")),
                "effective_mute": bool(field(base, "effectiveMute")),
            }
        mixes[model.STEREO_MIX_NAMES[mix]] = channels

    split = client.get_setting(model.SETTING_MIXER_SPLIT)
    view = {
        "mixes": mixes,
        "split_to_mono": {name: bool(split[i]) for i, name in enumerate(model.MIXER_PAIR_NAMES)},
        "bus_states_raw": list(client.get_setting_bytes(model.SETTING_MIX_BUS_STATES)),
    }
    view["mix_levels"] = view_mix_levels(view)
    return view


_BUS_ENTRY = 5  # bytes per mix bus: level, pan, mute, solo, effective mute


def view_mix_levels(view: dict) -> dict:
    """Each stereo mix's own level and mute: {"Mix A": {"level": 0, "mute": False}, ...}.

    The device keeps one entry per mono bus; Focusrite Control 2 writes the
    left and right bus of a mix the same. Files saved by older versions of
    this tool only have the raw bytes, so those are understood too.
    """
    if "mix_levels" in view:
        return {name: dict(view["mix_levels"][name]) for name in model.STEREO_MIX_NAMES}
    raw = bytes(view.get("bus_states_raw") or [0] * (model.NUM_MIXES * _BUS_ENTRY))
    if len(raw) != model.NUM_MIXES * _BUS_ENTRY:
        raise UnsupportedMixError("the stored mix levels are not the shape this tool expects")
    levels = {}
    for m, name in enumerate(model.STEREO_MIX_NAMES):
        left = raw[2 * m * _BUS_ENTRY:(2 * m + 1) * _BUS_ENTRY]
        right = raw[(2 * m + 1) * _BUS_ENTRY:(2 * m + 2) * _BUS_ENTRY]
        if left != right or left[1] or left[3]:
            raise UnsupportedMixError(f"{name}: its own level is stored in a way this tool does not understand")
        levels[name] = {"level": left[0] - 256 if left[0] > 127 else left[0], "mute": bool(left[2] or left[4])}
    return levels


def mixer_from_view(view: dict) -> list[list[int]]:
    """Work out the six hardware mixes (raw levels) from the stored mixer view.

    This is Focusrite Control 2's own arithmetic, checked against 23 levels the
    app wrote to a real device: a channel's level, plus its mix's own level,
    times what its pan does (see model.pan_gains), rounded down. A muted
    channel, a channel silenced by another's solo, and every channel of a
    muted mix are off.
    """
    buses = view_mix_levels(view)
    mixes = [[0] * model.NUM_MIX_INPUTS for _ in range(model.NUM_MIXES)]
    for m, mix_name in enumerate(model.STEREO_MIX_NAMES):
        bus = buses[mix_name]
        if bus["level"] > model.MIXER_LEVEL_MAX:
            raise UnsupportedMixError(f"{mix_name}: a level above +{model.MIXER_LEVEL_MAX} dB is not possible")
        if bus["mute"] or bus["level"] <= model.MIXER_VIEW_OFF:
            continue
        channels = view["mixes"][mix_name]
        for ch, ch_name in enumerate(model.MIXER_CHANNEL_NAMES):
            c = channels[ch_name]
            if c["level"] <= model.MIXER_VIEW_OFF or c["effective_mute"]:
                continue
            if c["level"] > model.MIXER_LEVEL_MAX:
                raise UnsupportedMixError(
                    f"{mix_name} / {ch_name}: a fader above +{model.MIXER_LEVEL_MAX} dB is not possible"
                )
            try:
                pan = model.stored_to_pan(c["pan"])
            except (TypeError, ValueError):
                raise UnsupportedMixError(f"{mix_name} / {ch_name}: pan {c['pan']!r} is not understood") from None
            gain = model.MIX_UNITY * math.pow(10.0, (c["level"] + bus["level"]) / 20.0)
            if view["split_to_mono"][model.MIXER_PAIR_NAMES[ch // 2]]:
                left, right = model.pan_gains(pan, mono=True)
                mixes[2 * m][ch] = int(gain * left)
                mixes[2 * m + 1][ch] = int(gain * right)
            else:
                side = ch % 2
                mixes[2 * m + side][ch] = int(gain * model.pan_gains(pan, mono=False)[side])
    return mixes


def hardware_mixes(state: dict) -> list[list[int]]:
    """The six hardware mixes of a state dictionary, as raw levels."""
    return [
        [raw_value(state["mixer"][model.mix_name(m)][f"Mixer Input {i + 1}"]) for i in range(model.NUM_MIX_INPUTS)]
        for m in range(model.NUM_MIXES)
    ]


def mixes_match(a: list[list[int]], b: list[list[int]]) -> bool:
    return all(same_level(x, y) for row_a, row_b in zip(a, b) for x, y in zip(row_a, row_b))


# --- reading everything -----------------------------------------------------


def read_state(client: ScarlettClient) -> dict:
    """Read all settings. Sends only read commands."""
    simulated = getattr(client, "simulated_state", None)
    if simulated is not None:  # --from FILE: a saved state stands in for the device
        return copy.deepcopy(simulated)
    get = client.get_setting

    level = get(model.SETTING_LEVEL)
    air = get(model.SETTING_AIR)
    phantom = get(model.SETTING_PHANTOM)
    gain = get(model.SETTING_GAIN)
    autogain = get(model.SETTING_AUTOGAIN)
    autogain_status = get(model.SETTING_AUTOGAIN_STATUS)
    safe = get(model.SETTING_SAFE)
    link = get(model.SETTING_LINK)
    boost = get(model.SETTING_LINE_BOOST) if client.has_setting(model.SETTING_LINE_BOOST) else None

    inputs: dict = {}
    for i in range(model.PREAMP_INPUTS):
        inputs[str(i + 1)] = {
            "level": _enum(model.LEVEL_NAMES, level[i]),
            "air": _enum(model.AIR_NAMES, air[i]),
            "phantom": bool(phantom[i]),
            "gain": gain[i],
            "safe": bool(safe[i]),
            "autogain": bool(autogain[i]),
        }
    if boost is not None:
        for i, value in enumerate(boost):
            db = model.LINE_BOOST_DB[value] if 0 <= value < len(model.LINE_BOOST_DB) else None
            inputs[str(model.PREAMP_INPUTS + i + 1)] = {"line_boost": db}

    mux = client.get_mux()
    routing = {}
    for dest in routing_order():
        if dest in mux:
            routing[model.dest_name(dest)] = model.source_name(mux[dest])

    mixer = {}
    for mix in range(model.NUM_MIXES):
        levels = client.get_mix(mix)
        mixer[model.mix_name(mix)] = {
            f"Mixer Input {i + 1}": db_value(raw) for i, raw in enumerate(levels)
        }

    power_low = get(model.SETTING_POWER_LOW)[0]
    power_ext = get(model.SETTING_POWER_EXT)[0]
    volumes = get(model.SETTING_OUTPUT_VOL)

    state: dict = {
        "format": STATE_FORMAT,
        "model": model.MODEL_NAME,
        "firmware": client.firmware,
        "inputs": inputs,
        "input_link": bool(link[0]),
        "input_select": get(model.SETTING_SELECT)[0] + 1,
        "autogain_target": {
            "mean": -get(model.SETTING_AG_MEAN)[0],
            "peak": -get(model.SETTING_AG_PEAK)[0],
        },
        "routing": routing,
        "mixer": mixer,
        "mixer_view": read_mixer_view(client),
    }
    if client.has_setting(model.SETTING_OUTPUT_SPLIT):
        flags = get(model.SETTING_OUTPUT_SPLIT)
        state["output_split"] = {name: bool(flags[i]) for i, name in enumerate(model.OUTPUT_PAIR_NAMES)}
    if client.has_setting(model.SETTING_BRIGHTNESS):
        state["front_panel"] = {
            "brightness": _enum(model.BRIGHTNESS_NAMES, get(model.SETTING_BRIGHTNESS)[0]),
            # Seconds of nothing happening before the lights go out; 0 = they stay on.
            "sleep_seconds": get(model.SETTING_FP_SLEEP_TIME)[0],
        }
    # Things the device reports but this tool does not set.
    state["status"] = {
        "output_knob_db": volumes[0],
        "headphone_knob_db": volumes[4] if len(volumes) > 4 else None,
        "output_levels_db": volumes,
        "power": "low voltage" if power_low else ("second USB port" if power_ext else "bus"),
        "sync": "locked" if client.get_sync() else "unlocked",
        "msd_mode": bool(get(model.SETTING_MSD)[0]),
        "autogain_status": [
            model.autogain_status_name(autogain[i], autogain_status[i])
            for i in range(model.PREAMP_INPUTS)
        ],
    }
    status = state["status"]
    if client.has_setting(model.SETTING_JACKS):
        # A jack (TRS/TS) plug in each input socket; an XLR plug does not count.
        status["jack_plugged"] = {str(i + 1): bool(v) for i, v in enumerate(get(model.SETTING_JACKS))}
    if client.has_setting(model.SETTING_POWER_CYCLES):
        status["power_cycles"] = get(model.SETTING_POWER_CYCLES)[0]
    if client.has_setting(model.SETTING_SECONDS_ON):
        status["hours_powered"] = get(model.SETTING_SECONDS_ON)[0] // 3600
    # Device-wide switches, kept apart from presets: Focusrite Control 2 presets do not hold them.
    device = {}
    if client.has_setting(model.SETTING_STANDALONE):
        device["standalone"] = bool(get(model.SETTING_STANDALONE)[0])
    if client.has_setting(model.SETTING_PHANTOM_PERSIST):
        device["phantom_persist"] = bool(get(model.SETTING_PHANTOM_PERSIST)[0])
    if device:
        state["device"] = device
    return state


# --- printing ---------------------------------------------------------------


def _fmt_level(level: float | str) -> str:
    if isinstance(level, str):
        return level
    return f"{level:+.1f}" if abs(level * 10 - round(level * 10)) < 0.05 else f"{level:+.2f}"


def describe_level(level: int) -> str:
    if level <= model.MIXER_VIEW_OFF:
        return "off"
    return f"+{level} dB" if level > 0 else f"{level} dB"


def describe_pan(stored: int) -> str:
    """The device's pan byte in words: 'centre', 'L36', 'R50'."""
    try:
        percent = model.stored_to_pan(stored)
    except (TypeError, ValueError):
        return f"unknown({stored})"
    return "centre" if percent == 0 else (f"R{percent}" if percent > 0 else f"L{-percent}")


def describe_sleep(seconds: int) -> str:
    if not seconds:
        return "lights stay on"
    if seconds % 60 == 0:
        return f"lights off after {seconds // 60} min"
    return f"lights off after {seconds} s"


def describe_channel(c: dict) -> str:
    """One mixer-view channel in a few words, e.g. '0 dB, muted'."""
    if c["level"] <= model.MIXER_VIEW_OFF:
        return "off" + (", muted" if c["mute"] else "") + (", solo" if c["solo"] else "")
    parts = [describe_level(c["level"])]
    if c["pan"]:
        parts.append(f"pan {describe_pan(c['pan'])}")
    if c["mute"]:
        parts.append("muted")
    elif c["effective_mute"]:
        parts.append("silenced by another channel's solo")
    if c["solo"]:
        parts.append("solo")
    return ", ".join(parts)


def format_inputs(state: dict) -> list[str]:
    out = ["Inputs"]
    names = state.get("labels")
    for number, inp in state.get("inputs", {}).items():
        label = f'  "{names[f"Analogue {number}"]}"' if names and f"Analogue {number}" in names else ""
        if "gain" in inp:
            out.append(
                f"  {number}: {inp['level']:<4}  gain {inp['gain']:>2} dB  "
                f"48V {'on ' if inp['phantom'] else 'off'}  air {inp['air']:<14}  "
                f"safe {'on ' if inp['safe'] else 'off'}  autogain {'on' if inp['autogain'] else 'off'}{label}"
            )
        else:
            out.append(f"  {number}: line  boost {inp.get('line_boost')} dB{label}")
    target = state.get("autogain_target", {})
    out.append(
        f"  Link 1-2: {'on' if state.get('input_link') else 'off'}   "
        f"Selected input: {state.get('input_select')}   "
        f"Auto gain target: mean {target.get('mean')} dBFS, peak {target.get('peak')} dBFS"
    )
    panel = state.get("front_panel")
    if panel:
        out.append(f"  Front panel: brightness {panel['brightness']}, {describe_sleep(panel.get('sleep_seconds', 0))}")
    return out


def format_routing(state: dict, *, hardware: bool = False) -> list[str]:
    out = ["Routing (destination <- source)"]
    names = state.get("labels")
    width = max([15] + [len(labels_mod.tag(d, names)) for d in state.get("routing", {})])
    for dest, source in state.get("routing", {}).items():
        if hardware or not dest.startswith(("Mixer Input", "DSP Input")):
            out.append(f"  {labels_mod.tag(dest, names):<{width}} <- {labels_mod.tag_mix_source(source, names)}")
    mono = [name for name, on in state.get("output_split", {}).items() if on]
    if mono:
        out.append(f"  Shown as two mono outputs in Focusrite Control 2: {', '.join(mono)}")
    return out


def format_mixer(state: dict, *, hardware: bool = False) -> list[str]:
    out: list[str] = []
    view = state.get("mixer_view")
    if view:
        out.append("Mixer (as Focusrite Control 2 shows it; channels that are off are left out)")
        names = state.get("labels")
        for mix_name, channels in view["mixes"].items():
            live = [
                f"{labels_mod.tag(name, names)} {describe_channel(c)}"
                for name, c in channels.items() if c["level"] > model.MIXER_VIEW_OFF
            ]
            try:
                bus = view_mix_levels(view)[mix_name]
                own = [] if bus["level"] == 0 else [f"level {describe_level(bus['level'])}"]
                own += ["muted"] if bus["mute"] else []
            except UnsupportedMixError:
                own = ["own level not understood"]
            shown = labels_mod.tag(mix_name, names)
            label = f"{shown} ({', '.join(own)})" if own else shown
            out.append(f"  {label}: " + ("; ".join(live) if live else "nothing"))
        mono = [name for name, on in view["split_to_mono"].items() if on]
        out.append(f"  Split to mono: {', '.join(mono) if mono else 'none'}")

    mixer = state.get("mixer", {})
    routing = state.get("routing", {})
    if mixer and hardware:
        if out:
            out.append("")
        out.append("Hardware mixer levels in dB (rows: mixer inputs and what feeds them)")
        mixes = list(mixer.keys())
        out.append("  " + " " * 30 + "".join(f"{name:>9}" for name in mixes))
        for channel in next(iter(mixer.values())).keys():
            label = f"{channel} ({routing.get(channel, '?')})"
            row = "".join(f"{_fmt_level(mixer[name].get(channel, OFF)):>9}" for name in mixes)
            out.append(f"  {label:<30}{row}")
    return out


def describe_autogain_status(name: str) -> str:
    """The device's name for an Auto Gain result, in words."""
    if name == "Running":
        return "running now"
    raw = model.AUTOGAIN_STATUS_NAMES.index(name) - 1 if name in model.AUTOGAIN_STATUS_NAMES else None
    return model.AUTOGAIN_RESULTS.get(raw, (None, name))[1]


def format_state(state: dict, *, hardware: bool = False) -> str:
    """Human-readable summary of a state dictionary."""
    out: list[str] = []
    out.append(f"{state.get('model', '?')}, firmware {state.get('firmware', '?')}")
    status = state.get("status", {})
    if status:
        out.append(
            f"Power: {status.get('power')}   Sync: {status.get('sync')}   "
            f"Output knob: {status.get('output_knob_db')} dB   "
            f"Headphone knob: {status.get('headphone_knob_db')} dB"
        )
        if status.get("msd_mode"):
            out.append("The device is in Easy Start (mass-storage) mode: other settings are not active.")
        jacks = [n for n, plugged in status.get("jack_plugged", {}).items() if plugged]
        if "jack_plugged" in status:
            out.append(f"Jack plugged in: {', '.join('input ' + n for n in jacks) if jacks else 'none'} (XLR plugs are not detected)")
        if status.get("autogain_status"):
            out.append("Last Auto Gain: " + "; ".join(
                f"input {i + 1} {describe_autogain_status(s)}" for i, s in enumerate(status["autogain_status"])))
    device = state.get("device", {})
    if device:
        words = []
        if "standalone" in device:
            words.append(f"Standalone (keeps routing without a computer): {'on' if device['standalone'] else 'off'}")
        if "phantom_persist" in device:
            words.append(f"48V remembered at power-on: {'on' if device['phantom_persist'] else 'off'}")
        out.append("   ".join(words))
    if "power_cycles" in status or "hours_powered" in status:
        out.append(f"Powered on {status.get('power_cycles', '?')} times, about {status.get('hours_powered', '?')} hours in all")
    for section in (format_inputs(state), format_routing(state, hardware=hardware), format_mixer(state, hardware=hardware)):
        if section:
            out.append("")
            out.extend(section)
    return "\n".join(out)


# --- level meters -----------------------------------------------------------

METER_FULL_SCALE = 4095
METER_FLOOR_DB = -60.0


def read_meters(client: ScarlettClient) -> dict[str, float | None]:
    """The level of every signal that is routed somewhere, in dBFS (None = silent).

    The device reports one meter per routing destination, showing the level
    of whatever feeds it. This turns that into one reading per source.
    Sends only read commands.
    """
    mux = client.get_mux()
    values = client.get_meters()
    by_source: dict[int, int] = {}
    for dest, value in zip(model.all_dest_ids(), values):
        source = mux.get(dest, model.PORT_NONE)
        if source != model.PORT_NONE:
            by_source.setdefault(source, value)
    readings: dict[str, float | None] = {}
    for source in model.all_source_ids():
        if source in by_source:
            value = min(by_source[source], METER_FULL_SCALE)
            readings[model.source_name(source)] = (
                round(20.0 * math.log10(value / METER_FULL_SCALE), 1) if value > 0 else None
            )
    return readings


def format_meters(readings: dict[str, float | None], *, width: int = 30) -> list[str]:
    out = []
    for name, db in readings.items():
        if db is None:
            out.append(f"  {name:<11} {'silent':>7}       {'':<{width}}")
            continue
        filled = int(round(width * max(0.0, 1.0 - db / METER_FLOOR_DB)))
        out.append(f"  {name:<11} {db:>7.1f} dBFS  {'#' * filled:<{width}}")
    return out
