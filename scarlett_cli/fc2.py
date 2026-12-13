# SPDX-License-Identifier: GPL-2.0-only
"""Read Focusrite Control 2's own preset files.

A preset is an XML file the app keeps on the computer. This module turns
one into a "target": the same kind of dictionary `state.read_state` makes
from the device, holding only the things the preset sets. Routing and
mixer IDs in the file are the device's hardware IDs, so nothing is guessed.

Parts of a preset this tool does not apply are listed in target["skipped"]
with the reason, never silently dropped.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

from . import model

SUPPORTED_VERSIONS = ("4",)


class PresetError(Exception):
    """A preset file cannot be used; the message says why."""


def _controls(element) -> dict[str, str]:
    child = element.find("Controls")
    return dict(child.attrib) if child is not None else {}


def _flag(value: str | None, what: str) -> bool:
    if value in ("1", "true"):
        return True
    if value in ("0", "false"):
        return False
    raise PresetError(f"{what}: expected 0 or 1, found {value!r}")


def _number(value: str | None, what: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        raise PresetError(f"{what}: expected a number, found {value!r}") from None


def _whole(value: str | None, what: str) -> int:
    number = _number(value, what)
    if abs(number - round(number)) > 0.01:
        raise PresetError(f"{what}: {number} is not a whole number of dB, which the device needs")
    return int(round(number))


def _air(controls: dict[str, str], what: str) -> str:
    if not _flag(controls.get("air"), f"{what} air"):
        return "off"
    mode = (controls.get("airMode") or "").lower()
    if mode == "presence":
        return "presence"
    if "drive" in mode:
        return "presence+drive"
    raise PresetError(f"{what}: unknown Air mode {controls.get('airMode')!r}")


def read_name(path: Path) -> str | None:
    """The preset's name, or None if the file is not a usable preset."""
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return None
    if root.tag != "Preset":
        return None
    device = root.find("Device")
    if device is None or device.get("productId") != str(model.PRODUCT_ID):
        return None
    return root.get("name")


def list_presets(folder: Path | None) -> dict[str, Path]:
    """Presets for this model in Focusrite Control 2's folder: name -> file."""
    found: dict[str, Path] = {}
    if folder is None or not folder.is_dir():
        return found
    for path in sorted(folder.glob("*.xml")):
        name = read_name(path)
        if name:
            found.setdefault(name, path)
    return found


def _mixer_level(text: str | None, what: str) -> int:
    """A fader level from a preset: whole dB up to +6 (written as 5.999999...), -128 or lower = off."""
    level = max(model.MIXER_VIEW_OFF, round(_number(text, what)))
    if level > model.MIXER_LEVEL_MAX:
        raise PresetError(f"{what}: {text} dB is above +{model.MIXER_LEVEL_MAX}")
    return level


def load_preset(path: Path) -> dict:
    """Parse a preset file into a target dictionary."""
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as exc:
        raise PresetError(f"{path.name} is not valid XML: {exc}") from exc
    except OSError as exc:
        raise PresetError(f"could not read {path}: {exc}") from exc
    if root.tag != "Preset":
        raise PresetError(f"{path.name} is not a Focusrite Control 2 preset")
    version = root.get("version")
    if version not in SUPPORTED_VERSIONS:
        raise PresetError(f"preset format version {version!r} is not one this tool knows")
    device = root.find("Device")
    if device is None:
        raise PresetError("the preset has no Device section")
    if device.get("productId") != str(model.PRODUCT_ID):
        raise PresetError(
            f"the preset is for another device (product {device.get('productId')}), not the {model.MODEL_NAME}"
        )

    target: dict = {"name": root.get("name") or path.stem, "source": "Focusrite Control 2", "skipped": []}
    skipped: list[str] = target["skipped"]

    # -- inputs --
    inputs: dict = {}
    link = None
    for element in device.iterfind("Inputs/InputGroup/Input"):
        pin = int(element.get("inputId", "-1"))
        number = pin - model.PORT_ANALOGUE + 1
        if not 1 <= number <= model.ANALOGUE_INPUTS:
            raise PresetError(f"the preset names an input this device does not have (ID {pin})")
        controls = _controls(element)
        what = f"input {number}"
        if number <= model.PREAMP_INPUTS:
            mode = controls.get("mode")
            if mode not in model.LEVEL_NAMES:
                raise PresetError(f"{what}: unknown mode {mode!r}")
            gain = _whole(controls.get("preampGain"), f"{what} gain")
            if not 0 <= gain <= model.GAIN_MAX:
                raise PresetError(f"{what}: gain {gain} dB is outside 0 to {model.GAIN_MAX}")
            inputs[str(number)] = {
                "level": mode,
                "air": _air(controls, what),
                "phantom": _flag(controls.get("phantomPower"), f"{what} 48V"),
                "gain": gain,
                "safe": _flag(controls.get("clipSafe"), f"{what} Safe"),
            }
            linked = _flag(controls.get("linked"), f"{what} link")
            link = linked if link is None else (link or linked)
        elif "lineBoost" in controls:
            boost = round(_number(controls["lineBoost"], f"{what} line boost"))
            if boost not in model.LINE_BOOST_DB:
                raise PresetError(f"{what}: line boost {controls['lineBoost']} dB is not 0, 6 or 12")
            inputs[str(number)] = {"line_boost": boost}
    if inputs:
        target["inputs"] = inputs
    if link is not None:
        target["input_link"] = link

    # -- device-wide --
    # A preset file records these three, but Focusrite Control 2 does not change them when it
    # loads a preset (checked on a real device), so neither does this tool: they are kept apart
    # and only mentioned when they differ from the Scarlett.
    app_only: dict = {}
    if device.get("autoGainTargetLevel") is not None:
        # The app has one "Auto Gain Target"; on the device that is the mean target, with the
        # peak target 6 dB above it (read back from a real device at -18 and at -12).
        mean = _whole(device.get("autoGainTargetLevel"), "auto gain target")
        app_only["autogain_target"] = {"mean": mean, "peak": min(0, mean + model.AUTOGAIN_PEAK_ABOVE_MEAN)}
    brightness = device.get("ledBrightness")
    if brightness is not None:
        if brightness not in model.BRIGHTNESS_NAMES:
            raise PresetError(f"unknown LED brightness {brightness!r}")
        app_only["front_panel"] = {"brightness": brightness}
    if device.get("ledSleepEnabled") is not None:
        app_only.setdefault("front_panel", {})["sleep_enabled"] = _flag(device.get("ledSleepEnabled"), "LED sleep")
    if app_only:
        target["app_only"] = app_only

    # -- outputs --
    output_split: dict[str, bool] = {}
    for pair in device.iterfind("Outputs/OutputGroup/StereoOutput"):
        dests = tuple(int(mono.get("outputId", "-1")) for mono in pair.iterfind("MonoOutput"))
        if dests not in model.OUTPUT_PAIR_DESTS:
            raise PresetError(f"the preset has an output pair this device does not have ({pair.get('channelName')})")
        name = model.OUTPUT_PAIR_NAMES[model.OUTPUT_PAIR_DESTS.index(dests)]
        output_split[name] = _flag(_controls(pair).get("isSplitToMono", "0"), f"{name} split to mono")
    if output_split:
        target["output_split"] = output_split

    # -- routing --
    routing: dict[str, str] = {}
    for element in device.iterfind("Routings/Routing"):
        source = int(element.get("inputId", "-1"))
        dest = int(element.get("outputId", "-1"))
        if not model.is_valid_source(source) or not model.is_valid_dest(dest):
            raise PresetError(f"the preset routes {source} to {dest}, which this device does not have")
        routing[model.dest_name(dest)] = model.source_name(source)
    if routing:
        target["routing"] = routing

    # -- mixer --
    mixes: dict = {}
    split: dict[str, bool] = {}
    mix_levels: dict[str, dict] = {}
    for mix in device.iterfind("Mixer/Mix"):
        index = int(mix.get("mixId", "-1")) - model.PORT_MIX
        if index % 2 or not 0 <= index // 2 < model.STEREO_MIXES:
            raise PresetError(f"the preset has a mix this device does not have (ID {mix.get('mixId')})")
        mix_name = model.STEREO_MIX_NAMES[index // 2]
        bus = _controls(mix)
        mix_levels[mix_name] = {
            "level": _mixer_level(bus.get("mixLevel", "0"), f"{mix_name} level"),
            "mute": bus.get("mixMute", "unmuted") == "muted",
        }
        channels: dict = {}
        for pair in mix.iterfind("MixerChannelGroup/StereoMixerChannel"):
            members = []
            for channel in pair.iterfind("MonoMixerChannel"):
                pin = int(channel.get("inputId", "-1"))
                if pin not in model.MIXER_CHANNEL_SOURCES:
                    raise PresetError(f"{mix_name}: unknown mixer channel ID {pin}")
                ch = model.MIXER_CHANNEL_SOURCES.index(pin)
                members.append(ch)
                c = _controls(channel)
                ch_name = model.MIXER_CHANNEL_NAMES[ch]
                what = f"{mix_name} / {ch_name}"
                level = _mixer_level(c.get("level"), f"{what} level")
                # The app writes pan as -1.0 (left) to 1.0 (right), in steps of 0.01.
                pan = _number(c.get("pan", "0"), f"{what} pan")
                if not -1.0 <= pan <= 1.0:
                    raise PresetError(f"{what}: pan {pan} is outside -1 to 1")
                mute = c.get("mute") == "muted"
                channels[ch_name] = {
                    "level": level,
                    "pan": model.pan_to_stored(round(pan * 100)),
                    "mute": mute,
                    "solo": c.get("solo") == "soloed",
                    "effective_mute": c.get("effectiveMute", c.get("mute")) == "muted",
                }
            if members:
                pair_name = model.MIXER_PAIR_NAMES[members[0] // 2]
                flag = _flag(_controls(pair).get("isSplitToMono", "0"), f"{pair_name} split to mono")
                if split.setdefault(pair_name, flag) != flag:
                    raise PresetError(f"{pair_name}: split to mono differs between mixes")
        if len(channels) != model.NUM_MIX_INPUTS:
            raise PresetError(f"{mix_name}: expected {model.NUM_MIX_INPUTS} channels, found {len(channels)}")
        mixes[mix_name] = {name: channels[name] for name in model.MIXER_CHANNEL_NAMES}
    if mixes:
        if len(mixes) != model.STEREO_MIXES or len(split) != len(model.MIXER_PAIR_NAMES):
            raise PresetError("the preset's mixer section is incomplete")
        target["mixer_view"] = {
            "mixes": {name: mixes[name] for name in model.STEREO_MIX_NAMES},
            "split_to_mono": {name: split[name] for name in model.MIXER_PAIR_NAMES},
            "mix_levels": {name: mix_levels[name] for name in model.STEREO_MIX_NAMES},
        }
    return target
