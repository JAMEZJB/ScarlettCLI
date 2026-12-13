# SPDX-License-Identifier: GPL-2.0-only
"""Single changes typed on the command line, turned into targets.

Each function takes the device's current state and the words typed, and
returns a target of the same kind a preset makes, holding only what should
change. The target then goes through the same plan, backup and undo as
loading a preset, so one-off changes and presets behave alike.
"""

from __future__ import annotations

import copy

from . import model, names, state


class EditError(Exception):
    """What was typed cannot be done; the message says why and what would work."""


def _target(name: str) -> dict:
    return {"name": name, "source": "command", "skipped": []}


def _whole(text: str, what: str) -> int:
    try:
        number = float(text)
    except ValueError:
        raise EditError(f"{what}: expected a number, found {text!r}") from None
    if number != int(number):
        raise EditError(f"{what}: the Scarlett only takes whole numbers of dB")
    return int(number)


# --- inputs -----------------------------------------------------------------

_INPUT_HELP = (
    "Examples: input 1 gain 30 | input 1 48v on | input 2 air presence | input 1 level inst | "
    "input 1 safe on | input 3 boost 6 | input link on | input select 2"
)
_AIR_WORDS = {"off": "off", "presence": "presence", "on": "presence", "drive": "presence+drive",
              "presence+drive": "presence+drive", "harmonic": "presence+drive"}


def input_edit(current: dict, words: list[str]) -> dict:
    """`input 1 gain 30 48v on`, `input link on`, `input select 2`."""
    if not words:
        raise EditError(f"say which input and what to change. {_INPUT_HELP}")
    target = _target("input " + " ".join(words))
    try:
        head = words[0].lower()
        if head == "link":
            if len(words) != 2:
                raise EditError("usage: input link on|off")
            target["input_link"] = names.parse_on_off(words[1], "link")
            target["apply_link"] = True
            return target
        if head == "select":
            if len(words) != 2:
                raise EditError("usage: input select 1|2")
            number = names.parse_input(words[1])
            if number > model.PREAMP_INPUTS:
                raise EditError(f"only inputs 1 to {model.PREAMP_INPUTS} can be selected")
            target["input_select"] = number
            return target

        number = names.parse_input(head)
        settings = words[1:]
        if not settings or len(settings) % 2:
            raise EditError(f"give each setting a value. {_INPUT_HELP}")
        wanted: dict = {}
        preamp = number <= model.PREAMP_INPUTS
        for key, value in zip(settings[0::2], settings[1::2]):
            key = key.lower()
            if key in ("boost", "lineboost", "line-boost"):
                if preamp:
                    raise EditError(f"input {number} has a gain control, not a line boost")
                boost = _whole(value, "line boost")
                if boost not in model.LINE_BOOST_DB:
                    raise EditError("line boost is 0, 6 or 12 dB")
                wanted["line_boost"] = boost
                continue
            if not preamp:
                raise EditError(f"input {number} is a line input; the only setting it has is boost (0, 6 or 12)")
            if key == "gain":
                gain = _whole(value, "gain")
                if not 0 <= gain <= model.GAIN_MAX:
                    raise EditError(f"gain is 0 to {model.GAIN_MAX} dB")
                wanted["gain"] = gain
            elif key in ("48v", "phantom"):
                wanted["phantom"] = names.parse_on_off(value, "48V")
            elif key == "air":
                if value.lower() not in _AIR_WORDS:
                    raise EditError("air is off, presence or drive (presence and drive together)")
                wanted["air"] = _AIR_WORDS[value.lower()]
            elif key in ("level", "mode"):
                if value.lower() not in model.LEVEL_NAMES:
                    raise EditError("level is line or inst")
                wanted["level"] = value.lower()
            elif key == "inst":
                wanted["level"] = "inst" if names.parse_on_off(value, "inst") else "line"
            elif key in ("safe", "clipsafe", "clip-safe"):
                wanted["safe"] = names.parse_on_off(value, "Safe")
            else:
                raise EditError(f"{key!r} is not a setting of input {number}. {_INPUT_HELP}")
        target["inputs"] = {str(number): wanted}
        return target
    except names.UnknownName as exc:
        raise EditError(str(exc)) from exc


# --- mixer ------------------------------------------------------------------

_MIX_HELP = (
    "Examples: mix A mute 'playback 1-2' | mix A unmute 'playback 1-2' | mix A solo 'analogue 3' | "
    "mix A unsolo 'analogue 3' | mix B level 'analogue 3' -6 | mix C level 'playback 5-6' off | "
    "mix A pan 'analogue 3' L50 | mix B level -6 (the whole mix) | mix B mute (the whole mix) | "
    "mix split 'playback 1-2' on"
)


def _level(text: str) -> int:
    value = text.lower()
    level = model.MIXER_VIEW_OFF if value in ("off", "-inf") else _whole(value, "level")
    if not model.MIXER_VIEW_OFF <= level <= model.MIXER_LEVEL_MAX:
        raise EditError(f"a mixer level is from +{model.MIXER_LEVEL_MAX} dB down, in whole dB, or off")
    return level


def _pan(text: str) -> int:
    """'centre', 'L50', 'R100', '-50', '50', 'left', 'right' -> -100..100."""
    value = text.lower().replace(" ", "")
    if value in ("c", "centre", "center", "0", "mid", "middle"):
        return 0
    if value in ("l", "left"):
        return -100
    if value in ("r", "right"):
        return 100
    sign = 1
    if value[:1] in ("l", "r"):
        sign, value = (-1 if value[0] == "l" else 1), value[1:]
    try:
        percent = sign * int(value)
    except ValueError:
        raise EditError(f"pan {text!r} is not understood; say centre, L1 to L100 or R1 to R100") from None
    if not -100 <= percent <= 100:
        raise EditError("pan goes from L100 through centre to R100")
    return percent



def _refresh_solo(channels: dict) -> None:
    """A channel is silent if it is muted, or if another channel is soloed."""
    any_solo = any(c["solo"] for c in channels.values())
    for c in channels.values():
        c["effective_mute"] = bool(c["mute"] or (any_solo and not c["solo"]))


def mix_edit(current: dict, words: list[str]) -> dict:
    """Every `mix ...` command: mute, unmute, solo, unsolo, level and pan of a channel; level and
    mute of a whole mix; split a channel pair to mono."""
    if len(words) < 2:
        raise EditError(f"say which mix and what to change. {_MIX_HELP}")
    view = copy.deepcopy(current["mixer_view"])
    target = _target("mix " + " ".join(words))
    target["mixer_view"] = view
    try:
        if words[0].lower() == "split":
            if len(words) != 3:
                raise EditError("usage: mix split <pair> on|off, for example: mix split 'playback 1-2' on")
            pair = model.MIXER_PAIR_NAMES[names.parse_pair(words[1])]
            view["split_to_mono"][pair] = names.parse_on_off(words[2], "split")
            return target

        mix_name = model.STEREO_MIX_NAMES[names.parse_mix(words[0])]
        action = words[1].lower()
        if action not in ("mute", "unmute", "solo", "unsolo", "level", "pan"):
            raise EditError(f"{words[1]!r} is not something a mix channel can do. {_MIX_HELP}")

        # Without a channel, level and mute are the whole mix's own.
        whole_mix = (action in ("mute", "unmute") and len(words) == 2) or (action == "level" and len(words) == 3)
        if whole_mix:
            levels = state.view_mix_levels(view)
            if action == "level":
                try:
                    names.parse_channels(words[2])
                except names.UnknownName:
                    levels[mix_name]["level"] = _level(words[2])
                else:
                    raise EditError(
                        f"usage: mix {words[0]} level <channel> <dB or off>, "
                        f"or mix {words[0]} level <dB or off> for the whole mix"
                    )
            else:
                levels[mix_name]["mute"] = action == "mute"
            view["mix_levels"] = levels
            return target

        if len(words) != (4 if action in ("level", "pan") else 3):
            extra = {"level": " <dB or off>", "pan": " <centre, L1-L100 or R1-R100>"}.get(action, "")
            raise EditError(f"usage: mix {words[0]} {action} <channel>{extra}")

        picked = names.parse_channels(words[2])
        # A stereo pair that is not split moves together, as it does in Focusrite Control 2.
        channels = set(picked)
        for ch in picked:
            if not view["split_to_mono"][model.MIXER_PAIR_NAMES[ch // 2]]:
                channels.update((ch - ch % 2, ch - ch % 2 + 1))
        mix = view["mixes"][mix_name]
        for ch in sorted(channels):
            c = mix[model.MIXER_CHANNEL_NAMES[ch]]
            if action == "level":
                c["level"] = _level(words[3])
            elif action == "pan":
                c["pan"] = model.pan_to_stored(_pan(words[3]))
            elif action == "mute":
                # Mute and solo on one channel: the last one chosen wins (Focusrite's user guide).
                c["mute"], c["solo"] = True, False
            elif action == "unmute":
                c["mute"] = False
            elif action == "solo":
                c["solo"], c["mute"] = True, False
            else:
                c["solo"] = False
        _refresh_solo(mix)
        return target
    except names.UnknownName as exc:
        raise EditError(str(exc)) from exc


# --- routing ----------------------------------------------------------------


def route_edit(current: dict, dest_text: str, source_text: str) -> dict:
    """`route 'output 3-4' 'mix a'`, `route 'loopback' off`."""
    try:
        dests = names.parse_destinations(dest_text)
        sources = names.parse_sources(source_text)
    except names.UnknownName as exc:
        raise EditError(str(exc)) from exc
    if sources == [model.PORT_NONE]:
        sources = sources * len(dests)
    if len(dests) != len(sources):
        one, two = (dest_text, source_text) if len(dests) == 1 else (source_text, dest_text)
        raise EditError(f"{one!r} is one channel and {two!r} is a pair; route one to one, or a pair to a pair")
    target = _target(f"route {dest_text} {source_text}")
    target["routing"] = {model.dest_name(d): model.source_name(s) for d, s in zip(dests, sources)}
    return target


def output_split_edit(pair_text: str, flag_text: str) -> dict:
    """`route split 'output 3-4' on`: show a pair as two mono outputs in Focusrite Control 2."""
    try:
        dests = tuple(names.parse_destinations(pair_text))
        flag = names.parse_on_off(flag_text, "split")
    except names.UnknownName as exc:
        raise EditError(str(exc)) from exc
    if dests not in model.OUTPUT_PAIR_DESTS:
        raise EditError(
            f"{pair_text!r} is not an output pair; the pairs are {', '.join(model.OUTPUT_PAIR_NAMES)}"
        )
    target = _target(f"route split {pair_text} {flag_text}")
    target["output_split"] = {model.OUTPUT_PAIR_NAMES[model.OUTPUT_PAIR_DESTS.index(dests)]: flag}
    return target


# --- other single settings --------------------------------------------------


def sleep_edit(value: str) -> dict:
    """`sleep off`, `sleep on` (ten minutes), `sleep 30m`, `sleep 90s`, `sleep 2h`."""
    text = value.lower().strip()
    units = {"s": 1, "m": 60, "h": 3600}
    if text in ("off", "never", "0"):
        seconds = 0
    elif text == "on":
        seconds = model.SLEEP_DEFAULT_S
    elif text[-1:] in units and text[:-1].isdigit():
        seconds = int(text[:-1]) * units[text[-1]]
    elif text.isdigit():
        seconds = int(text) * 60  # a bare number is minutes
    else:
        raise EditError("sleep is off, on (10 minutes), or a time such as 30m, 90s or 2h")
    if not 0 <= seconds <= model.SLEEP_TIME_MAX_S:
        raise EditError("the longest sleep time is 24 hours")
    target = _target(f"sleep {value}")
    target["front_panel"] = {"sleep_seconds": seconds}
    return target


def brightness_edit(value: str) -> dict:
    if value.lower() not in model.BRIGHTNESS_NAMES:
        raise EditError(f"brightness is {', '.join(model.BRIGHTNESS_NAMES)}")
    target = _target(f"brightness {value}")
    target["front_panel"] = {"brightness": value.lower()}
    return target


def autogain_target_edit(mean: int | None, peak: int | None) -> dict:
    if mean is None and peak is None:
        raise EditError("give --mean and/or --peak in dBFS, for example: autogain-target --mean -18")
    target = _target("autogain-target")
    target["autogain_target"] = {k: v for k, v in (("mean", mean), ("peak", peak)) if v is not None}
    return target
