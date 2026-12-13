# SPDX-License-Identifier: GPL-2.0-only
"""Builds synthetic Focusrite Control 2 preset files for the tests.

The structure follows the app's version 4 preset format; every value is
made up. The defaults describe the same settings FakeScarlett starts with.
"""

from __future__ import annotations

from xml.sax.saxutils import quoteattr

from scarlett_cli import model

OFF = -128


def default_view() -> dict:
    """(mix, channel) -> (level, muted). Anything missing is off."""
    return {(0, 2): (0, False), (0, 3): (0, False), (0, 4): (0, True), (0, 5): (0, True),
            (1, 6): (0, False), (1, 7): (0, False), (2, 4): (0, False), (2, 5): (0, False)}


def default_inputs() -> dict:
    return {
        1: dict(phantomPower="1", air="0", airMode="presence", clipSafe="0", mode="line", preampGain="30.0", linked="0"),
        2: dict(phantomPower="0", air="1", airMode="presenceAndDrive", clipSafe="1", mode="inst", preampGain="4.0", linked="0"),
        3: dict(mode="line", lineBoost="0.0"),
        4: dict(mode="line", lineBoost="5.999999046325684"),
    }


def default_routing() -> list[tuple[int, int]]:
    return [(768, 128), (768, 132), (769, 129), (769, 133), (770, 130), (771, 131), (772, 1540), (773, 1541)]


def preset_xml(name="Synthetic Preset", *, product=model.PRODUCT_ID, version="4", view=None, inputs=None,
               routing=None, split=(1, 1, 0, 0, 0), pan="0.0", mix_level="0.0", brightness="medium",
               target="-18.0", output_split="0", sleep="1", mix_mute="unmuted", mix_levels=None, pans=None,
               output_splits=None) -> str:
    """`mix_levels` is {mix: level}; `pans` is {(mix, channel): pan text}; `output_splits` is one flag
    per output pair (Output 1-2, Output 3-4, Headphones, Loopback)."""
    mix_levels = mix_levels or {}
    pans = pans or {}
    output_splits = output_splits or [output_split] * len(model.OUTPUT_PAIR_NAMES)
    view = default_view() if view is None else view
    inputs = default_inputs() if inputs is None else inputs
    routing = default_routing() if routing is None else routing

    def attrs(d):
        return " ".join(f"{k}={quoteattr(str(v))}" for k, v in d.items())

    lines = ['<?xml version="1.0" encoding="UTF-8"?>', "",
             f'<Preset name={quoteattr(name)} version="{version}">',
             f'  <Device productId="{product}" ledBrightness="{brightness}" ledSleepEnabled="{sleep}" '
             f'autoGainTargetLevel="{target}">',
             "    <Inputs>", '      <InputGroup groupName="Analogue">']
    for number, controls in inputs.items():
        lines.append(f'        <Input inputId="{model.PORT_ANALOGUE + number - 1}" channelName="Analogue {number}">')
        lines.append(f"          <Controls {attrs(controls)}/>")
        lines.append('          <availableInputMode mode="line"/>')
        lines.append("        </Input>")
    lines += ["      </InputGroup>", "    </Inputs>", "    <Outputs>", '      <OutputGroup groupName="Analogue outputs">']
    for pair, dests in enumerate(model.OUTPUT_PAIR_DESTS):
        if pair == 3:
            lines += ["      </OutputGroup>", '      <OutputGroup groupName="Digital outputs">']
        lines.append(f'        <StereoOutput channelName="synthetic pair {pair}">')
        for dest in dests:
            lines.append(f'          <MonoOutput outputId="{dest}"><Controls/></MonoOutput>')
        lines.append(f'          <Controls isSplitToMono="{output_splits[pair]}"/>')
        lines.append("        </StereoOutput>")
    lines += ["      </OutputGroup>", "    </Outputs>", "    <Routings>"]
    for source, dest in routing:
        lines.append(f'      <Routing inputId="{source}" outputId="{dest}"/>')
    lines += ["    </Routings>", '    <Mixer isAvailable="0">']
    for mix in range(model.STEREO_MIXES):
        lines.append(f'      <Mix mixId="{model.PORT_MIX + 2 * mix}" mixName="{model.STEREO_MIX_NAMES[mix]}">')
        lines.append(f'        <Controls mixLevel="{mix_levels.get(mix, mix_level)}" mixMute="{mix_mute}"/>')
        lines.append('        <MixerChannelGroup groupName="synthetic">')
        for pair in range(5):
            lines.append(f'          <StereoMixerChannel channelName="{model.MIXER_PAIR_NAMES[pair]}">')
            for ch in (2 * pair, 2 * pair + 1):
                level, muted = view.get((mix, ch), (OFF, False))
                word = "muted" if muted else "unmuted"
                lines.append(f'            <MonoMixerChannel inputId="{model.MIXER_CHANNEL_SOURCES[ch]}">')
                lines.append(f'              <Controls hidden="0" level="{float(level)}" mute="{word}" solo="unsoloed" '
                             f'effectiveMute="{word}" pan="{pans.get((mix, ch), pan)}"/>')
                lines.append("            </MonoMixerChannel>")
            lines.append(f'            <Controls isSplitToMono="{split[pair]}"/>')
            lines.append("          </StereoMixerChannel>")
        lines += ["        </MixerChannelGroup>", "      </Mix>"]
    lines += ["    </Mixer>", "  </Device>", "</Preset>", ""]
    return "\n".join(lines)
