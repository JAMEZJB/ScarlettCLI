# SPDX-License-Identifier: GPL-2.0-only
"""Work out what loading a preset would change, and make those changes.

build_plan compares the device's current state with a target (from a
Focusrite Control 2 preset or one of this tool's own saved files) and
returns a Plan: a list of changes in words, the ones worth a warning, and
the exact writes. Building a plan sends nothing to the device.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import model, state
from .client import ScarlettClient


class PlanError(Exception):
    """The target cannot be applied; the message says why."""


@dataclass
class Plan:
    lines: list[str] = field(default_factory=list)  # every change, in words
    cautions: list[str] = field(default_factory=list)  # changes that can be loud or power a mic
    skipped: list[str] = field(default_factory=list)  # in the preset but not applied
    settings: list[tuple[str, int, int]] = field(default_factory=list)  # (setting, index, value)
    routing: dict[int, int] | None = None  # whole new table, when routing changes
    view: list[tuple[int, int, dict]] = field(default_factory=list)  # (mix, channel, values)
    split: list[tuple[int, bool]] = field(default_factory=list)  # (pair, split to mono)
    mixes: dict[int, list[int]] = field(default_factory=dict)  # mono mix -> raw levels
    bus: list[tuple[int, dict]] = field(default_factory=list)  # (mono bus, a mix's own level and mute)
    output_split: list[tuple[int, bool]] = field(default_factory=list)  # (output pair, shown as two mono)
    sleep_seconds: int | None = None  # new front panel sleep time, when it changes
    device: list[tuple[str, bool]] = field(default_factory=list)  # (device switch, on)

    @property
    def empty(self) -> bool:
        return not (
            self.settings or self.routing or self.view or self.split or self.mixes or self.bus
            or self.output_split or self.sleep_seconds is not None or self.device
        )


def _index(names: tuple, value, what: str) -> int:
    try:
        return names.index(value)
    except ValueError:
        raise PlanError(f"{what}: {value!r} is not one of {', '.join(str(n) for n in names)}") from None


def _onoff(flag: bool) -> str:
    return "on" if flag else "off"


def target_from_state(saved: dict, *, device: bool = False) -> dict:
    """Turn a file written by `save` (or edited by hand) into a target.

    The device-wide switches (standalone, 48V persistence) are not part of a preset: they are taken from the
    file only for `undo` (device=True), so loading a preset never changes them.
    """
    if not isinstance(saved, dict) or saved.get("format") != state.STATE_FORMAT:
        raise PlanError("this is not a preset saved by this tool")
    if saved.get("model") not in (None, model.MODEL_NAME):
        raise PlanError(f"this preset is for a {saved.get('model')}, not the {model.MODEL_NAME}")
    target: dict = {"name": saved.get("name", "saved preset"), "source": "saved", "skipped": [], "apply_link": True}
    for key in ("inputs", "input_link", "input_select", "autogain_target", "routing", "mixer_view", "output_split"):
        if key in saved:
            target[key] = saved[key]
    if device and "device" in saved:
        target["device"] = saved["device"]
    panel = {k: saved["front_panel"][k] for k in ("brightness", "sleep_seconds") if k in saved.get("front_panel", {})}
    if panel:
        target["front_panel"] = panel
    return target


def _app_only_notes(current: dict, wanted: dict) -> list[str]:
    """Device settings a Focusrite Control 2 preset records but the app never loads."""
    notes = []
    target_level = wanted.get("autogain_target", {})
    now_level = current.get("autogain_target", {})
    if "mean" in target_level and target_level["mean"] != now_level.get("mean"):
        notes.append(
            f"Auto Gain target {target_level['mean']} dBFS (the Scarlett has {now_level.get('mean')}; "
            f"use: scarlettcli autogain-target --mean {target_level['mean']} --peak {target_level.get('peak')})"
        )
    panel, now_panel = wanted.get("front_panel", {}), current.get("front_panel", {})
    if "brightness" in panel and panel["brightness"] != now_panel.get("brightness"):
        notes.append(
            f"LED brightness {panel['brightness']} (the Scarlett has {now_panel.get('brightness')}; "
            f"use: scarlettcli brightness {panel['brightness']})"
        )
    if "sleep_enabled" in panel and "sleep_seconds" in now_panel:
        if bool(panel["sleep_enabled"]) != bool(now_panel["sleep_seconds"]):
            word = "on" if panel["sleep_enabled"] else "off"
            notes.append(f"LED sleep {word} (the Scarlett has it {_onoff(now_panel['sleep_seconds'])}; use: scarlettcli sleep {word})")
    return [f"{note} - Focusrite Control 2 does not load this from a preset either" for note in notes]


def build_plan(current: dict, target: dict) -> Plan:
    plan = Plan(skipped=list(target.get("skipped", [])))
    plan.skipped += _app_only_notes(current, target.get("app_only", {}))

    # -- inputs --
    for number, wanted in target.get("inputs", {}).items():
        now = current["inputs"].get(number)
        if now is None:
            raise PlanError(f"the device has no input {number}")
        i = int(number) - 1
        if "level" in wanted and wanted["level"] != now["level"]:
            plan.settings.append((model.SETTING_LEVEL, i, _index(model.LEVEL_NAMES, wanted["level"], f"input {number} level")))
            plan.lines.append(f"Input {number}: {now['level']} -> {wanted['level']}")
        if "air" in wanted and wanted["air"] != now["air"]:
            plan.settings.append((model.SETTING_AIR, i, _index(model.AIR_NAMES, wanted["air"], f"input {number} air")))
            plan.lines.append(f"Input {number}: Air {now['air']} -> {wanted['air']}")
        if "phantom" in wanted and bool(wanted["phantom"]) != now["phantom"]:
            plan.settings.append((model.SETTING_PHANTOM, i, int(bool(wanted["phantom"]))))
            plan.lines.append(f"Input {number}: 48V {_onoff(now['phantom'])} -> {_onoff(wanted['phantom'])}")
            if wanted["phantom"]:
                plan.cautions.append(f"48V phantom power on input {number} will switch ON")
        # Safe goes before gain: switching it makes the Scarlett move the gain by 6 dB itself.
        safe_changes = "safe" in wanted and bool(wanted["safe"]) != now["safe"]
        if safe_changes:
            plan.settings.append((model.SETTING_SAFE, i, int(bool(wanted["safe"]))))
            plan.lines.append(f"Input {number}: Safe {_onoff(now['safe'])} -> {_onoff(wanted['safe'])}")
        if "gain" in wanted and (wanted["gain"] != now["gain"] or safe_changes):
            gain = wanted["gain"]
            if not isinstance(gain, int) or not 0 <= gain <= model.GAIN_MAX:
                raise PlanError(f"input {number}: gain must be a whole number from 0 to {model.GAIN_MAX}")
            plan.settings.append((model.SETTING_GAIN, i, gain))
            if gain != now["gain"]:
                plan.lines.append(f"Input {number}: gain {now['gain']} dB -> {gain} dB")
            else:
                plan.lines.append(f"Input {number}: gain kept at {gain} dB (switching Safe would move it)")
            if gain > now["gain"]:
                plan.cautions.append(f"input {number} gain goes UP by {gain - now['gain']} dB")
        if "line_boost" in wanted and wanted["line_boost"] != now.get("line_boost"):
            value = _index(model.LINE_BOOST_DB, wanted["line_boost"], f"input {number} line boost")
            plan.settings.append((model.SETTING_LINE_BOOST, i - model.PREAMP_INPUTS, value))
            plan.lines.append(f"Input {number}: line boost {now.get('line_boost')} dB -> {wanted['line_boost']} dB")
            if (now.get("line_boost") or 0) < wanted["line_boost"]:
                plan.cautions.append(f"input {number} line boost goes UP")

    if "input_link" in target and bool(target["input_link"]) != current["input_link"]:
        if target.get("apply_link"):
            change = (model.SETTING_LINK, 0, int(bool(target["input_link"])))
            plan.lines.append(f"Link inputs 1-2: {_onoff(current['input_link'])} -> {_onoff(target['input_link'])}")
            if target["input_link"]:
                # Link last, so the inputs are set individually first.
                plan.settings.append(change)
                plan.cautions.append(
                    "linking makes inputs 1 and 2 share settings: both take the lower gain, "
                    "48V switches off on both, and Air, Safe and Inst are made the same"
                )
            else:
                # Unlink first, so the inputs can then be set individually.
                plan.settings.insert(0, change)
        else:
            # A Focusrite Control 2 preset: what linking does to the other settings is not confirmed.
            plan.skipped.append(
                f"Link inputs 1-2 {_onoff(current['input_link'])} -> {_onoff(target['input_link'])} "
                "(use: scarlettcli input link on|off)"
            )

    if "input_select" in target and target["input_select"] != current.get("input_select"):
        number = target["input_select"]
        if not isinstance(number, int) or not 1 <= number <= model.PREAMP_INPUTS:
            raise PlanError(f"the selected input must be 1 to {model.PREAMP_INPUTS}")
        plan.settings.append((model.SETTING_SELECT, 0, number - 1))
        plan.lines.append(f"Selected input: {current.get('input_select')} -> {number}")

    for which, setting in (("mean", model.SETTING_AG_MEAN), ("peak", model.SETTING_AG_PEAK)):
        wanted = target.get("autogain_target", {}).get(which)
        now = current["autogain_target"][which]
        if wanted is not None and wanted != now:
            if not isinstance(wanted, int) or not -127 <= wanted <= 0:
                raise PlanError(f"auto gain {which} target must be a whole number of dBFS, 0 or below")
            plan.settings.append((setting, 0, -wanted))
            plan.lines.append(f"Auto gain {which} target: {now} dBFS -> {wanted} dBFS")

    wanted = target.get("front_panel", {}).get("brightness")
    if wanted is not None and wanted != current.get("front_panel", {}).get("brightness"):
        plan.settings.append((model.SETTING_BRIGHTNESS, 0, _index(model.BRIGHTNESS_NAMES, wanted, "brightness")))
        plan.lines.append(f"Front panel brightness: {current.get('front_panel', {}).get('brightness')} -> {wanted}")

    panel = target.get("front_panel", {})
    now_sleep = current.get("front_panel", {}).get("sleep_seconds")
    if now_sleep is not None and ("sleep_seconds" in panel or "sleep_enabled" in panel):
        if "sleep_seconds" in panel:
            wanted = panel["sleep_seconds"]
        else:
            # Focusrite Control 2 only knows on (ten minutes) or off; keep another time if one is set.
            wanted = (now_sleep or model.SLEEP_DEFAULT_S) if panel["sleep_enabled"] else 0
        if not isinstance(wanted, int) or isinstance(wanted, bool) or not 0 <= wanted <= model.SLEEP_TIME_MAX_S:
            raise PlanError("the front panel sleep time must be 0 (stay on) to 86400 seconds")
        if wanted != now_sleep:
            plan.sleep_seconds = wanted
            plan.lines.append(
                f"Front panel: {state.describe_sleep(now_sleep)} -> {state.describe_sleep(wanted)}"
            )

    _DEVICE_WORDS = {"standalone": "Standalone (routing kept without a computer)",
                     "phantom_persist": "48V remembered at power-on"}
    for key, wanted in target.get("device", {}).items():
        if key not in model.DEVICE_SWITCHES:
            raise PlanError(f"{key!r} is not a device switch")
        now = current.get("device", {}).get(key)
        if now is None:
            raise PlanError(f"this Scarlett does not report {_DEVICE_WORDS[key].lower()}")
        if bool(wanted) != now:
            plan.device.append((key, bool(wanted)))
            plan.lines.append(f"{_DEVICE_WORDS[key]}: {_onoff(now)} -> {_onoff(wanted)}")
            if key == "phantom_persist" and wanted:
                plan.cautions.append("48V that is on when the Scarlett powers off will come back on at power-on")

    # -- routing --
    try:
        table = {model.dest_id(d): model.source_id(s) for d, s in current["routing"].items()}
    except ValueError as exc:
        raise PlanError(f"the device's routing could not be understood: {exc}") from exc
    changed = False
    for dest_name, source_name in target.get("routing", {}).items():
        try:
            dest, source = model.dest_id(dest_name), model.source_id(source_name)
        except ValueError as exc:
            raise PlanError(str(exc)) from exc
        if table.get(dest) != source:
            was = model.source_name(table[dest]) if dest in table else "?"
            plan.lines.append(f"Routing: {model.dest_name(dest)} <- {model.source_name(source)} (was {was})")
            if dest < model.PORT_MIX:
                plan.cautions.append(f"{model.dest_name(dest)} will carry a different signal")
            table[dest] = source
            changed = True
    if changed:
        plan.routing = table

    now_split = current.get("output_split", {})
    for pair_name, wanted in target.get("output_split", {}).items():
        if pair_name not in model.OUTPUT_PAIR_NAMES or pair_name not in now_split:
            raise PlanError(f"{pair_name!r} is not an output pair of this device")
        if bool(wanted) != now_split[pair_name]:
            plan.output_split.append((model.OUTPUT_PAIR_NAMES.index(pair_name), bool(wanted)))
            plan.lines.append(
                f"{pair_name}: shown as {'two mono outputs' if wanted else 'a stereo pair'} in Focusrite Control 2"
            )

    # -- mixer --
    view = target.get("mixer_view")
    if view is not None:
        for ch, source in enumerate(model.MIXER_CHANNEL_SOURCES):
            if table.get(model.PORT_MIX + ch) != source:
                raise PlanError(
                    f"Mixer Input {ch + 1} is not fed by {model.MIXER_CHANNEL_NAMES[ch]} on this device, "
                    "so the preset's mixer cannot be applied safely"
                )
        now_view = current["mixer_view"]
        try:
            for m, mix_name in enumerate(model.STEREO_MIX_NAMES):
                for ch, ch_name in enumerate(model.MIXER_CHANNEL_NAMES):
                    want_c, now_c = view["mixes"][mix_name][ch_name], now_view["mixes"][mix_name][ch_name]
                    want_c = {k: want_c[k] for k in ("level", "pan", "mute", "solo", "effective_mute")}
                    if not isinstance(want_c["level"], int) or not (
                        model.MIXER_VIEW_OFF <= want_c["level"] <= model.MIXER_LEVEL_MAX
                    ):
                        raise PlanError(
                            f"{mix_name} / {ch_name}: level must be a whole number from -128 (off) "
                            f"to {model.MIXER_LEVEL_MAX}"
                        )
                    if not isinstance(want_c["pan"], int) or not -128 <= want_c["pan"] <= 127:
                        raise PlanError(f"{mix_name} / {ch_name}: pan is not a value this tool understands")
                    if want_c != now_c:
                        plan.view.append((m, ch, want_c))
                        was, will = state.describe_channel(now_c), state.describe_channel(want_c)
                        if was != will:  # a channel that is off anyway is written, but not worth a line
                            plan.lines.append(f"{mix_name}: {ch_name} {was} -> {will}")
            for p, pair_name in enumerate(model.MIXER_PAIR_NAMES):
                want_s = bool(view["split_to_mono"][pair_name])
                if want_s != now_view["split_to_mono"][pair_name]:
                    plan.split.append((p, want_s))
                    plan.lines.append(f"{pair_name}: {'split to mono' if want_s else 'joined as a stereo pair'}")
            want_bus, now_bus = state.view_mix_levels(view), state.view_mix_levels(now_view)
            for m, mix_name in enumerate(model.STEREO_MIX_NAMES):
                want_b, now_b = want_bus[mix_name], now_bus[mix_name]
                level, mute = want_b["level"], bool(want_b["mute"])
                if not isinstance(level, int) or not model.MIXER_VIEW_OFF <= level <= model.MIXER_LEVEL_MAX:
                    raise PlanError(
                        f"{mix_name}: its level must be a whole number from -128 (off) to {model.MIXER_LEVEL_MAX}"
                    )
                if level == now_b["level"] and mute == bool(now_b["mute"]):
                    continue
                values = {"level": level, "pan": 0, "mute": mute, "solo": False, "effective_mute": mute}
                plan.bus += [(2 * m, values), (2 * m + 1, values)]
                if level != now_b["level"]:
                    plan.lines.append(
                        f"{mix_name}: its own level {state.describe_level(now_b['level'])} -> "
                        f"{state.describe_level(level)}"
                    )
                if mute != bool(now_b["mute"]):
                    plan.lines.append(f"{mix_name}: whole mix {'muted' if mute else 'unmuted'}")
            new_mixes = state.mixer_from_view(view)
        except KeyError as exc:
            raise PlanError(f"the preset's mixer section is missing {exc}") from exc
        except state.UnsupportedMixError as exc:
            raise PlanError(str(exc)) from exc
        now_mixes = state.hardware_mixes(current)
        for m in range(model.NUM_MIXES):
            if all(state.same_level(a, b) for a, b in zip(new_mixes[m], now_mixes[m])):
                continue
            plan.mixes[m] = new_mixes[m]
            louder = [
                model.MIXER_CHANNEL_NAMES[ch]
                for ch in range(model.NUM_MIX_INPUTS)
                if new_mixes[m][ch] > now_mixes[m][ch] and not state.same_level(new_mixes[m][ch], now_mixes[m][ch])
            ]
            if louder:
                plan.cautions.append(f"{model.mix_name(m)} gets louder: {', '.join(louder)}")
        if plan.mixes and not (plan.view or plan.split or plan.bus):
            plan.lines.append("Mixer levels on the device do not match its stored mixer settings; they will be re-sent")
    return plan


def apply_plan(client: ScarlettClient, plan: Plan) -> None:
    """Send the plan's writes. The client must have been opened for writing."""
    for name, index, value in plan.settings:
        client.set_setting(name, index, value)
    if plan.sleep_seconds is not None:
        client.set_sleep_time(plan.sleep_seconds)
    for key, on in plan.device:
        client.set_device_switch(key, on)
    if plan.routing is not None:
        client.set_mux(plan.routing)
    for pair, split in plan.output_split:
        client.set_output_split(pair, split)
    for bus, values in plan.bus:
        client.set_mix_bus(bus, values)
    for mix, channel, values in plan.view:
        client.set_mixer_view_channel(mix, channel, values)
    for pair, split in plan.split:
        client.set_mixer_split(pair, split)
    for mix_num, levels in sorted(plan.mixes.items()):
        client.set_mix(mix_num, levels)


# --- what the device changed by itself --------------------------------------

_SETTING_PATHS = {
    model.SETTING_LEVEL: "inputs/{n}/level",
    model.SETTING_AIR: "inputs/{n}/air",
    model.SETTING_PHANTOM: "inputs/{n}/phantom",
    model.SETTING_GAIN: "inputs/{n}/gain",
    model.SETTING_SAFE: "inputs/{n}/safe",
    model.SETTING_LINE_BOOST: "inputs/{b}/line_boost",
    model.SETTING_LINK: "input_link",
    model.SETTING_SELECT: "input_select",
    model.SETTING_AG_MEAN: "autogain_target/mean",
    model.SETTING_AG_PEAK: "autogain_target/peak",
    model.SETTING_BRIGHTNESS: "front_panel/brightness",
}
_INPUT_LABELS = {"level": "level", "air": "Air", "phantom": "48V", "gain": "gain", "safe": "Safe",
                 "line_boost": "line boost"}


def _settable(state_dict: dict) -> dict:
    """The parts of a state that this tool can set, flattened to path -> value."""
    flat: dict[str, object] = {}

    def walk(value, path):
        if isinstance(value, dict):
            for key, child in value.items():
                walk(child, f"{path}/{key}" if path else str(key))
        else:
            flat[path] = value

    for key in ("inputs", "input_link", "input_select", "autogain_target", "routing", "mixer", "output_split",
                "device"):
        if key in state_dict:
            walk(state_dict[key], key)
    view = state_dict.get("mixer_view", {})
    walk(view.get("mixes", {}), "mixer_view/mixes")
    walk(view.get("split_to_mono", {}), "mixer_view/split_to_mono")
    walk(view.get("mix_levels", {}), "mixer_view/mix_levels")
    for key in ("brightness", "sleep_seconds"):
        if key in state_dict.get("front_panel", {}):
            flat[f"front_panel/{key}"] = state_dict["front_panel"][key]
    # "auto gain running" is something the device reports, not a setting.
    return {path: value for path, value in flat.items() if not path.endswith("/autogain")}


def _describe_path(path: str) -> str:
    parts = path.split("/")
    if parts[0] == "inputs":
        return f"Input {parts[1]} {_INPUT_LABELS.get(parts[2], parts[2])}"
    if parts[0] == "routing":
        return f"Routing of {parts[1]}"
    if parts[0] == "mixer":
        return f"Hardware level of {parts[2]} in {parts[1]}"
    if parts[:2] == ["mixer_view", "mixes"]:
        return f"{parts[2]}: {parts[3]} {parts[4].replace('_', ' ')}"
    if parts[:2] == ["mixer_view", "split_to_mono"]:
        return f"{parts[2]} split to mono"
    if parts[:2] == ["mixer_view", "mix_levels"]:
        return f"{parts[2]}'s own {parts[3]}"
    if parts[0] == "output_split":
        return f"{parts[1]} shown as two mono outputs"
    return {"input_link": "Link inputs 1-2", "input_select": "Selected input",
            "autogain_target/mean": "Auto gain mean target", "autogain_target/peak": "Auto gain peak target",
            "front_panel/brightness": "Front panel brightness",
            "front_panel/sleep_seconds": "Front panel sleep time (seconds)",
            "device/standalone": "Standalone", "device/phantom_persist": "48V remembered at power-on"}.get(path, path)


def _show(value) -> str:
    return _onoff(value) if isinstance(value, bool) else str(value)


def side_effects(before: dict, after: dict, plan: Plan) -> list[str]:
    """Settings that are different after a change although the plan did not touch them.

    The Scarlett adjusts some settings by itself (switching Safe moves the
    gain, for one). This lists them in words so they are never silent.
    """
    intended: set[str] = set()
    for name, index, _value in plan.settings:
        template = _SETTING_PATHS.get(name)
        if template:
            intended.add(template.format(n=index + 1, b=index + model.PREAMP_INPUTS + 1))
    prefixes: list[str] = []
    if plan.routing is not None:
        prefixes.append("routing/")
    if plan.view or plan.split or plan.mixes or plan.bus:
        prefixes += ["mixer/", "mixer_view/"]
    if plan.output_split:
        prefixes.append("output_split/")
    if plan.sleep_seconds is not None:
        intended.add("front_panel/sleep_seconds")
    intended.update(f"device/{key}" for key, _on in plan.device)
    old, new = _settable(before), _settable(after)
    lines = []
    for path in sorted(set(old) | set(new)):
        if old.get(path) == new.get(path) or path in intended or path.startswith(tuple(prefixes) or ("\0",)):
            continue
        lines.append(f"{_describe_path(path)}: {_show(old.get(path))} -> {_show(new.get(path))}")
    return lines
