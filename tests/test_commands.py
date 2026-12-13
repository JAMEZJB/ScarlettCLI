# SPDX-License-Identifier: GPL-2.0-only
"""The single-setting commands, meters, toggle, current, delete and dry run."""

import json
import unittest

from scarlett_cli import cli, model, names, protocol

from . import fc2_fixture
from .test_presets import Sandbox

A, M, P = model.PORT_ANALOGUE, model.PORT_MIX, model.PORT_PCM


class NameTests(unittest.TestCase):
    def test_channels_mixes_and_pairs(self):
        self.assertEqual(names.parse_channels("Playback 1"), [4])
        self.assertEqual(names.parse_channels("pb1-2"), [4, 5])
        self.assertEqual(names.parse_channels("PLAYBACK 5/6"), [8, 9])
        self.assertEqual(names.parse_channels("analogue 3"), [2])
        self.assertEqual(names.parse_channels("an 4"), [3])
        self.assertEqual(names.parse_pair("playback 4"), 3)
        self.assertEqual([names.parse_mix(t) for t in ("A", "mix b", "Mix C", "mixa")], [0, 1, 2, 0])
        self.assertEqual([names.parse_input(t) for t in ("1", "input 2", "Analogue 4")], [1, 2, 4])
        for bad in ("playback 7", "playback 2-3", "playback", "drums 1", "analogue 5"):
            with self.subTest(bad), self.assertRaises(names.UnknownName):
                names.parse_channels(bad)
        for bad in ("D", "mix", "1"):
            with self.subTest(bad), self.assertRaises(names.UnknownName):
                names.parse_mix(bad)
        with self.assertRaises(names.UnknownName):
            names.parse_input("5")

    def test_routing_names(self):
        self.assertEqual(names.parse_destinations("Output 1"), [A])
        self.assertEqual(names.parse_destinations("outputs 3-4"), [A + 2, A + 3])
        self.assertEqual(names.parse_destinations("Headphones"), [A + 4, A + 5])
        self.assertEqual(names.parse_destinations("headphone R"), [A + 5])
        self.assertEqual(names.parse_destinations("hp"), [A + 4, A + 5])
        self.assertEqual(names.parse_destinations("record 2"), [P + 1])
        self.assertEqual(names.parse_destinations("Loopback"), [P + 4, P + 5])
        self.assertEqual(names.parse_destinations("loopback 2"), [P + 5])
        self.assertEqual(names.parse_sources("Mix A"), [M, M + 1])
        self.assertEqual(names.parse_sources("mix c r"), [M + 5])
        self.assertEqual(names.parse_sources("Analogue 1-2"), [A, A + 1])
        self.assertEqual(names.parse_sources("playback 6"), [P + 5])
        self.assertEqual(names.parse_sources("DSP"), [M + 6, M + 7])
        self.assertEqual(names.parse_sources("dsp 2"), [M + 7])
        self.assertEqual(names.parse_sources("Off"), [model.PORT_NONE])
        for bad in ("output 5", "mixer input 3", "DSP Input 1", "speaker", "record 5"):
            with self.subTest(bad), self.assertRaises(names.UnknownName):
                names.parse_destinations(bad)
        for bad in ("mix d", "playback 9", "tape"):
            with self.subTest(bad), self.assertRaises(names.UnknownName):
                names.parse_sources(bad)
        # Every name the tool prints can be typed back in.
        for dest in model.all_dest_ids():
            if dest < M or dest >= P:
                self.assertEqual(names.parse_destinations(model.dest_name(dest)), [dest])
        for source in model.all_source_ids():
            self.assertEqual(names.parse_sources(model.source_name(source)), [source])


class InputCommandTests(Sandbox):
    def test_each_setting(self):
        cases = [
            (["input", "2", "gain", "20"], "preampInputGain", [30, 20]),
            (["input", "2", "48v", "on"], "enablePhantomPower", [1, 1]),
            (["input", "1", "48v", "off"], "enablePhantomPower", [0, 1]),
            (["input", "1", "air", "drive"], "inputAir", [2, 2]),
            (["input", "2", "air", "off"], "inputAir", [2, 0]),
            (["input", "1", "level", "inst"], "instInput", [1, 1]),
            (["input", "2", "inst", "off"], "instInput", [1, 0]),
            (["input", "1", "safe", "on"], "clipSafe", [1, 1]),
            (["input", "3", "boost", "12"], "lineBoost", [2, 1]),
            (["input", "4", "boost", "0"], "lineBoost", [2, 0]),
            (["input", "select", "1"], "selectedInput", [0]),
        ]
        for argv, setting, expected in cases:
            with self.subTest(argv):
                code, out, err = self.run_cli(*argv)
                self.assertEqual((code, err), (0, ""), out)
                self.assertEqual(self.fake.peek(setting), expected)
                self.assertIn("Done.", out)
        self.assertEqual(self.fake.violations, [])
        self.assertEqual(self.questions, [])  # a typed command is not questioned
        self.assertNotIn(protocol.SET_MIX, [c for c, _ in self.fake.write_commands])
        activations = {int.from_bytes(p, "little") for c, p in self.fake.write_commands if c == protocol.DATA_CMD}
        self.assertTrue(activations <= model.SAFE_ACTIVATE_VALUES)

    def test_several_settings_at_once_and_cautions_are_shown(self):
        code, out, _ = self.run_cli("input", "2", "gain", "20", "48v", "on", "safe", "off")
        self.assertEqual(code, 0)
        self.assertIn("Input 2: gain 4 dB -> 20 dB", out)
        self.assertIn("CAUTION: input 2 gain goes UP by 16 dB", out)
        self.assertIn("CAUTION: 48V phantom power on input 2 will switch ON", out)
        self.assertNotIn("Preset", out)
        self.assertEqual(self.fake.peek("preampInputGain"), [30, 20])
        self.assertEqual(self.fake.peek("clipSafe"), [0, 0])

    def test_what_the_device_changes_by_itself_is_reported(self):
        # Input 2 starts with Safe on and 4 dB; switching Safe off makes the device add 6 dB.
        code, out, err = self.run_cli("input", "2", "safe", "off")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("The Scarlett also changed these by itself:", out)
        self.assertIn("  Input 2 gain: 4 -> 10", out)
        self.assertEqual(self.fake.peek("preampInputGain"), [30, 10])
        # A change with no side effect says nothing extra.
        code, out, _ = self.run_cli("input", "2", "air", "off")
        self.assertNotIn("also changed", out)

    def test_safe_is_switched_before_gain_so_the_gain_asked_for_is_what_you_get(self):
        code, out, err = self.run_cli("input", "1", "gain", "30", "safe", "on")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Input 1: gain kept at 30 dB", out)
        self.assertEqual(self.fake.peek("preampInputGain")[0], 30)
        self.assertEqual(self.fake.peek("clipSafe")[0], 1)
        self.assertNotIn("also changed", out)
        code, out, err = self.run_cli("input", "1", "safe", "off", "gain", "12")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.fake.peek("preampInputGain")[0], 12)

    def test_a_setting_the_device_pulls_back_is_sent_once_more(self):
        # Input 2 has Safe on: the device pulls a raised gain 6 dB down, and the tool sends it again.
        code, out, err = self.run_cli("input", "2", "gain", "20")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.fake.peek("preampInputGain"), [30, 20])
        gain_messages = [p for c, p in self.fake.write_commands if c == protocol.DATA_CMD and p[0] == 12]
        self.assertEqual(len(gain_messages), 2)

    def test_a_change_that_will_not_stick_is_reported_as_a_failure(self):
        self.fake.poke("preampInputGain", [30, 4])
        real = self.fake._activate

        def stubborn(activate):
            real(activate)
            if activate == 12:
                self.fake.poke("preampInputGain", [30, 14])  # the device insists on 14 dB

        self.fake._activate = stubborn
        code, out, err = self.run_cli("input", "2", "gain", "20")
        self.assertEqual(code, 1)
        self.assertIn("did not take every change", err)
        self.assertIn("Input 2: gain 14 dB -> 20 dB", err)
        self.assertIn("With Safe on, the Scarlett moves the gain by itself", err)

    def test_nothing_to_change(self):
        code, out, _ = self.run_cli("input", "1", "gain", "30")
        self.assertEqual(code, 0)
        self.assertIn("Already set", out)
        self.assertEqual(self.fake.write_commands, [])

    def test_link_and_its_undo(self):
        code, out, _ = self.run_cli("input", "link", "on")
        self.assertEqual(code, 0)
        self.assertIn("Link inputs 1-2: off -> on", out)
        self.assertEqual(self.fake.peek("inputChannelsLink")[0], 1)
        code, out, _ = self.run_cli("undo")
        self.assertEqual(code, 0)
        self.assertEqual(self.fake.peek("inputChannelsLink")[0], 0)

    def test_mistakes_are_explained_and_send_nothing(self):
        cases = {
            ("input", "1", "gain", "99"): "gain is 0 to 70",
            ("input", "1", "gain", "12.5"): "whole numbers",
            ("input", "1", "boost", "6"): "has a gain control",
            ("input", "3", "gain", "10"): "line input",
            ("input", "3", "boost", "9"): "0, 6 or 12",
            ("input", "1", "gain"): "give each setting a value",
            ("input", "1", "reverb", "on"): "not a setting",
            ("input", "5", "gain", "1"): "not an input",
            ("input", "1", "air", "fizzy"): "air is off, presence or drive",
            ("input", "1", "48v", "maybe"): "expected on or off",
            ("input", "select", "3"): "only inputs 1 to 2",
        }
        for argv, expected in cases.items():
            with self.subTest(argv):
                code, _, err = self.run_cli(*argv)
                self.assertEqual(code, 1)
                self.assertIn(expected, err)
        self.assertEqual(self.fake.write_commands, [])

    def test_input_alone_prints_the_inputs(self):
        code, out, _ = self.run_cli("input")
        self.assertEqual(code, 0)
        self.assertIn("1: line  gain 30 dB", out)
        self.assertEqual(self.fake.write_commands, [])


class MixCommandTests(Sandbox):
    def test_unmute_and_mute_a_stereo_pair_by_either_name(self):
        code, out, err = self.run_cli("mix", "A", "unmute", "playback 1")  # the pair moves together
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Mix A: Playback 1 0 dB, muted -> 0 dB", out)
        self.assertIn("Mix A: Playback 2 0 dB, muted -> 0 dB", out)
        self.assertEqual((self.fake.mix[0][4], self.fake.mix[1][5]), (8192, 8192))
        self.assertEqual(self.fake.get_view(0, 5), (0, 0, 0, 0, 0))
        self.assertEqual(self.questions, [])

        code, out, _ = self.run_cli("mix", "a", "mute", "pb1-2")
        self.assertEqual(code, 0)
        self.assertEqual((self.fake.mix[0][4], self.fake.mix[1][5]), (0, 0))
        self.assertEqual(self.fake.get_view(0, 4), (0, 0, 1, 0, 1))
        self.assertEqual(self.fake.violations, [])

    def bus(self, mix):
        base = self.fake.map.member("mixBusStates").offset + 2 * mix * 5
        return bytes(self.fake.memory[base : base + 10]).hex()

    def test_pan_on_a_mono_channel_and_balance_on_a_pair(self):
        code, out, err = self.run_cli("mix", "A", "pan", "analogue 3", "R50")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Mix A: Analogue 3 0 dB -> 0 dB, pan R50", out)
        self.assertEqual(self.fake.get_view(0, 2)[:2], (0, 63))
        self.assertEqual((self.fake.mix[0][2], self.fake.mix[1][2]), (3134, 7568))
        self.assertEqual((self.fake.mix[0][3], self.fake.mix[1][3]), (5792, 5792))  # Analogue 4 untouched

        self.assertEqual(self.run_cli("mix", "B", "pan", "playback 3-4", "L36")[0], 0)
        self.assertEqual((self.fake.get_view(1, 6)[1], self.fake.get_view(1, 7)[1]), (-46, -46))
        self.assertEqual((self.fake.mix[2][6], self.fake.mix[3][7]), (8192, 3946))  # the right member drops

        self.assertEqual(self.run_cli("mix", "A", "pan", "analogue 3", "centre")[0], 0)
        self.assertEqual((self.fake.mix[0][2], self.fake.mix[1][2]), (5792, 5792))
        self.assertEqual(self.fake.violations, [])

    def test_a_fader_can_go_up_to_plus_six(self):
        code, out, _ = self.run_cli("mix", "B", "level", "playback 3-4", "6")
        self.assertEqual(code, 0)
        self.assertIn("Playback 3 0 dB -> +6 dB", out)
        self.assertIn("CAUTION: Mix B L gets louder", out)
        self.assertEqual((self.fake.mix[2][6], self.fake.mix[3][7]), (16345, 16345))

    def test_a_whole_mix_has_its_own_level_and_mute(self):
        code, out, err = self.run_cli("mix", "B", "level", "-6")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Mix B: its own level 0 dB -> -6 dB", out)
        self.assertEqual(self.bus(1), "fa00000000" * 2)
        self.assertEqual((self.fake.mix[2][6], self.fake.mix[3][7]), (4105, 4105))
        self.assertEqual(self.fake.get_view(1, 6), (0, 0, 0, 0, 0))  # the channel's own fader is untouched

        code, out, _ = self.run_cli("mix", "b", "mute")
        self.assertEqual(code, 0)
        self.assertIn("Mix B: whole mix muted", out)
        self.assertEqual(self.bus(1), "fa00010001" * 2)
        self.assertEqual((self.fake.mix[2][6], self.fake.mix[3][7]), (0, 0))

        code, out, _ = self.run_cli("mix", "B", "unmute")
        self.assertEqual(code, 0)
        self.assertIn("CAUTION: Mix B L gets louder", out)
        self.assertEqual((self.fake.mix[2][6], self.fake.mix[3][7]), (4105, 4105))
        self.assertEqual(self.run_cli("mix", "B", "level", "off")[0], 0)
        self.assertEqual(self.bus(1), "8000000000" * 2)
        self.assertEqual((self.fake.mix[2][6], self.fake.mix[3][7]), (0, 0))
        self.assertEqual(self.bus(0), "00" * 10)  # Mix A never touched
        self.assertIn("Mix B (level off)", self.run_cli("mix")[1])
        self.assertEqual(self.fake.violations, [])

    def test_undo_puts_pan_and_a_mix_level_back(self):
        self.run_cli("mix", "C", "level", "3")
        self.run_cli("mix", "C", "pan", "playback 1-2", "R20")
        self.assertEqual(self.run_cli("undo", "--yes")[0], 0)
        self.assertEqual(self.fake.get_view(2, 4)[1], 0)
        self.assertEqual(self.bus(2), "0300000000" * 2)
        self.assertEqual((self.fake.mix[4][4], self.fake.mix[5][5]), (11571, 11571))

    def test_level_on_a_mono_channel_touches_only_that_channel(self):
        code, out, _ = self.run_cli("mix", "A", "level", "analogue 3", "-6")
        self.assertEqual(code, 0)
        self.assertIn("Mix A: Analogue 3 0 dB -> -6 dB", out)
        self.assertEqual((self.fake.mix[0][2], self.fake.mix[1][2]), (2903, 2903))
        self.assertEqual((self.fake.mix[0][3], self.fake.mix[1][3]), (5792, 5792))  # Analogue 4 untouched
        self.assertEqual(self.fake.get_view(0, 2)[0], -6)

    def test_level_off_and_bringing_a_channel_into_a_mix(self):
        self.assertEqual(self.run_cli("mix", "B", "level", "playback 3-4", "off")[0], 0)
        self.assertEqual((self.fake.mix[2][6], self.fake.mix[3][7]), (0, 0))
        code, out, _ = self.run_cli("mix", "C", "level", "playback 5-6", "0")
        self.assertEqual(code, 0)
        self.assertIn("Mix C: Playback 5 off -> 0 dB", out)
        self.assertIn("CAUTION: Mix C L gets louder: Playback 5", out)
        self.assertEqual((self.fake.mix[4][8], self.fake.mix[5][9]), (8192, 8192))

    def test_split_to_mono_sends_both_channels_to_both_sides(self):
        code, out, _ = self.run_cli("mix", "split", "playback 3-4", "on")
        self.assertEqual(code, 0)
        self.assertIn("Playback 3-4: split to mono", out)
        self.assertEqual([self.fake.mix[m][ch] for m in (2, 3) for ch in (6, 7)], [5792] * 4)
        self.assertEqual(self.fake.peek("mixerSplitToMono"), [1, 1, 0, 1, 0])
        self.assertEqual(self.run_cli("mix", "split", "pb3", "off")[0], 0)
        self.assertEqual([self.fake.mix[m][ch] for m in (2, 3) for ch in (6, 7)], [8192, 0, 0, 8192])

    def test_solo_elsewhere_keeps_an_unmuted_channel_silent(self):
        self.fake.set_view(0, 2, level=0, solo=True)
        self.fake.set_view(0, 3, level=0, effective_mute=True)
        self.assertEqual(self.run_cli("mix", "A", "unmute", "playback 1-2")[0], 0)
        self.assertEqual(self.fake.get_view(0, 4), (0, 0, 0, 0, 1))  # unmuted, but still silenced by the solo
        self.assertEqual(self.fake.mix[0][4], 0)

    def test_solo_silences_the_rest_of_that_mix_only(self):
        code, out, err = self.run_cli("mix", "A", "solo", "analogue 3")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Mix A: Analogue 3 0 dB -> 0 dB, solo", out)
        self.assertIn("Mix A: Analogue 4 0 dB -> 0 dB, silenced by another channel's solo", out)
        self.assertEqual((self.fake.mix[0][2], self.fake.mix[0][3]), (5792, 0))
        self.assertEqual(self.fake.mix[2][6], 8192)  # Mix B is untouched
        self.assertEqual(self.fake.get_view(0, 2), (0, 0, 0, 1, 0))
        self.assertEqual(self.fake.get_view(0, 3), (0, 0, 0, 0, 1))
        # A second solo is heard as well; muting a soloed channel takes its solo away.
        self.assertEqual(self.run_cli("mix", "A", "solo", "analogue 4")[0], 0)
        self.assertEqual((self.fake.mix[0][2], self.fake.mix[0][3]), (5792, 5792))
        self.assertEqual(self.run_cli("mix", "A", "mute", "analogue 4")[0], 0)
        self.assertEqual(self.fake.get_view(0, 3), (0, 0, 1, 0, 1))
        self.assertEqual(self.run_cli("mix", "A", "unsolo", "analogue 3")[0], 0)
        self.assertEqual(self.run_cli("mix", "A", "unmute", "analogue 4")[0], 0)
        self.assertEqual((self.fake.mix[0][2], self.fake.mix[0][3]), (5792, 5792))
        self.assertEqual(self.fake.get_view(0, 2), (0, 0, 0, 0, 0))
        self.assertEqual(self.fake.violations, [])

    def test_mistakes(self):
        cases = {
            ("mix", "D", "mute", "playback 1"): "not a mix",
            ("mix", "A", "mute", "tape 1"): "not a mixer channel",
            ("mix", "A", "level", "playback 1", "7"): "from +6 dB down",
            ("mix", "A", "level", "playback 1"): "usage: mix A level",
            ("mix", "A", "level", "9"): "from +6 dB down",
            ("mix", "A", "pan", "playback 1", "R101"): "from L100 through centre to R100",
            ("mix", "A", "pan", "playback 1", "sideways"): "not understood",
            ("mix", "A", "pan", "playback 1"): "usage: mix A pan",
            ("mix", "A", "reverb", "playback 1"): "not something a mix channel can do",
            ("mix", "split", "playback 1-2"): "usage: mix split",
            ("mix", "A"): "say which mix and what to change",
        }
        for argv, expected in cases.items():
            with self.subTest(argv):
                code, _, err = self.run_cli(*argv)
                self.assertEqual(code, 1)
                self.assertIn(expected, err)
        self.assertEqual(self.fake.write_commands, [])

    def test_mix_alone_prints_the_mixer(self):
        code, out, _ = self.run_cli("mix")
        self.assertEqual(code, 0)
        self.assertIn("Mix A: Analogue 3 0 dB", out)
        self.assertEqual(self.fake.write_commands, [])


class RouteCommandTests(Sandbox):
    def test_pair_single_and_off(self):
        code, out, err = self.run_cli("route", "output 3-4", "mix a")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Routing: Output 3 <- Mix A L (was Mix B L)", out)
        self.assertIn("CAUTION: Output 4 will carry a different signal", out)
        self.assertEqual((self.fake.mux[A + 2], self.fake.mux[A + 3]), (M, M + 1))
        self.assertEqual(self.run_cli("route", "record 1", "analogue 3")[0], 0)
        self.assertEqual(self.fake.mux[P], A + 2)
        self.assertEqual(self.run_cli("route", "loopback", "off")[0], 0)
        self.assertEqual((self.fake.mux[P + 4], self.fake.mux[P + 5]), (0, 0))
        self.assertEqual(self.fake.mux[M + 4], P)  # the fixed mixer feeds are never moved
        self.assertEqual([c for c, _ in self.fake.write_commands].count(protocol.SET_MUX), 9)
        self.assertEqual(self.fake.violations, [])
        self.assertEqual(self.questions, [])

    def test_mistakes(self):
        cases = {
            ("route", "output 1", "mix a"): "one channel",
            ("route", "output 1-2", "mix a l"): "one channel",
            ("route", "mixer input 5", "analogue 1"): "fixed inside the Scarlett",
            ("route", "output 1"): "usage: route",
            ("route", "output 9", "off"): "there are only 4",
            ("route", "output 1", "tape"): "not a source",
        }
        for argv, expected in cases.items():
            with self.subTest(argv):
                code, _, err = self.run_cli(*argv)
                self.assertEqual(code, 1)
                self.assertIn(expected, err)
        self.assertEqual(self.fake.write_commands, [])

    def test_route_alone_prints_the_routing(self):
        code, out, _ = self.run_cli("route")
        self.assertEqual(code, 0)
        self.assertIn("Headphone L     <- Mix A L", out)
        self.assertNotIn("Mixer Input", out)


class OtherCommandTests(Sandbox):
    def with_two_presets(self):
        self.write_preset("Synthetic Preset")
        view = fc2_fixture.default_view()
        view[(0, 4)] = (0, False)
        view[(0, 5)] = (0, False)
        self.write_preset("Synthetic With PC", view=view)

    def test_brightness_and_autogain_target(self):
        self.assertEqual(self.run_cli("brightness", "low")[0], 0)
        self.assertEqual(self.fake.peek("brightness"), [2])
        self.assertEqual(self.run_cli("brightness", "blinding")[0], 1)
        self.assertEqual(self.run_cli("autogain-target", "--mean", "-20", "--peak", "-10")[0], 0)
        self.assertEqual((self.fake.peek("meanTargetNegDBFS"), self.fake.peek("peakTargetNegDBFS")), ([20], [10]))
        self.assertEqual(self.run_cli("autogain-target")[0], 1)
        self.assertEqual(self.run_cli("autogain-target", "--mean", "5")[0], 1)
        self.assertEqual(self.fake.violations, [])

    def test_sleep(self):
        cases = {"off": 0, "on": 600, "30m": 1800, "90s": 90, "2h": 7200, "5": 300}
        for text, seconds in cases.items():
            with self.subTest(text):
                self.assertEqual(self.run_cli("sleep", text)[0], 0)
                self.assertEqual(self.fake.peek("frontPanelSleepTime"), [seconds])
        self.assertIn("lights off after 5 min", self.run_cli("show")[1])
        code, out, _ = self.run_cli("sleep", "off")
        self.assertIn("Front panel: lights off after 5 min -> lights stay on", out)
        for bad in ("25h", "soon", "-1"):
            with self.subTest(bad):
                self.assertEqual(self.run_cli("sleep", bad)[0], 1)
        self.assertEqual(self.fake.peek("frontPanelSleep"), [1])  # the momentary flag is never written
        self.assertEqual(self.fake.violations, [])

    def test_output_pair_split_to_mono(self):
        code, out, err = self.run_cli("route", "split", "output 3-4", "on")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Output 3-4: shown as two mono outputs", out)
        self.assertEqual(self.fake.peek("splitToMono"), [0, 1, 0, 0])
        self.assertEqual(self.run_cli("route", "split", "loopback", "on")[0], 0)
        self.assertEqual(self.run_cli("route", "split", "outputs 3-4", "off")[0], 0)
        self.assertEqual(self.fake.peek("splitToMono"), [0, 0, 0, 1])
        self.assertIn("two mono outputs in Focusrite Control 2: Loopback", self.run_cli("route")[1])
        before = dict(self.fake.mux)
        for argv, expected in {("route", "split", "output 1", "on"): "not an output pair",
                               ("route", "split", "record 1-2", "on"): "not an output pair",
                               ("route", "split", "headphones"): "usage: route split"}.items():
            with self.subTest(argv):
                code, _, err = self.run_cli(*argv)
                self.assertEqual(code, 1)
                self.assertIn(expected, err)
        self.assertEqual(self.fake.mux, before)  # a split never re-routes anything
        self.assertEqual(self.fake.violations, [])

    def test_autogain_sets_the_gain_and_undo_puts_it_back(self):
        code, out, err = self.run_cli("autogain", "2")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Input 2: gain 4 dB -> 17 dB", out)
        self.assertEqual(self.fake.peek("preampInputGain"), [30, 17])
        self.assertEqual(self.fake.peek("autogainInProgress"), [0, 0])
        activations = [int.from_bytes(p, "little") for c, p in self.fake.write_commands if c == protocol.DATA_CMD]
        self.assertEqual(activations, [model.AUTOGAIN_ACTIVATE])  # started once, never on input 1
        self.assertEqual(self.questions, [])
        self.assertEqual(self.run_cli("undo", "--yes")[0], 0)
        self.assertEqual(self.fake.peek("preampInputGain"), [30, 4])
        self.assertEqual(self.fake.violations, [])

    def test_autogain_both_inputs_and_a_failure(self):
        self.fake.autogain_outcome[1] = (3, 99)  # too quiet
        code, out, _ = self.run_cli("autogain", "both")
        self.assertEqual(code, 1)
        self.assertIn("Input 1: gain 30 dB -> 41 dB", out)
        self.assertIn("Input 2: Auto Gain did not set the gain", out)
        self.assertEqual(self.fake.peek("preampInputGain"), [41, 4])

    def test_autogain_dry_run_cancel_and_never_left_listening(self):
        code, out, _ = self.run_cli("-n", "autogain", "1")
        self.assertEqual(code, 0)
        self.assertIn("Dry run", out)
        self.assertEqual(self.fake.write_commands, [])
        self.assertIn("not running", self.run_cli("autogain", "cancel")[1])
        self.assertEqual(self.run_cli("autogain", "3")[0], 1)
        self.assertEqual(self.fake.write_commands, [])

        self.fake.autogain_reads = 10**6  # never finishes by itself
        code, _, err = self.run_cli("autogain", "2")
        self.assertEqual(code, 1)
        self.assertIn("did not finish, so it was cancelled", err)
        self.assertEqual(self.fake.peek("autogainInProgress"), [0, 0])
        self.assertEqual(self.fake.peek("preampInputGain"), [30, 4])

        self.sleeps_before_interrupt = 2  # Ctrl-C while it listens
        code, out, _ = self.run_cli("autogain", "2")
        self.assertEqual(code, 1)
        self.assertIn("Auto Gain cancelled", out)
        self.assertEqual(self.fake.peek("autogainInProgress"), [0, 0])

        self.fake.poke("autogainInProgress", [0, 1])  # someone else started it
        self.assertIn("already running", self.run_cli("autogain", "2")[2])
        self.assertEqual(self.run_cli("autogain", "cancel")[0], 0)
        self.assertEqual(self.fake.peek("autogainInProgress"), [0, 0])
        self.assertEqual(self.fake.violations, [])

    def test_meters(self):
        order = model.all_dest_ids()
        self.fake.meters[order.index(M + 10)] = 4095  # DSP Input 1 carries Analogue 1
        self.fake.meters[order.index(M + 4)] = 410  # Mixer Input 5 carries Playback 1
        code, out, err = self.run_cli("meters")
        self.assertEqual((code, err), (0, ""))
        self.assertRegex(out, r"Analogue 1\s+0\.0 dBFS\s+#{30}")
        self.assertRegex(out, r"Playback 1\s+-20\.0 dBFS\s+#{20}\s")
        self.assertRegex(out, r"Analogue 2\s+silent")
        code, out, _ = self.run_cli("meters", "--json")
        readings = json.loads(out)
        self.assertEqual((readings["Analogue 1"], readings["Playback 1"], readings["Mix A L"]), (0.0, -20.0, None))
        self.assertNotIn("Off", readings)

        self.sleeps_before_interrupt = 2
        code, out, _ = self.run_cli("meters", "--watch")
        self.assertEqual(code, 0)
        self.assertEqual(out.count("Levels (dBFS"), 3)  # three readings, then "Ctrl-C"
        self.assertEqual(self.fake.write_commands, [])
        self.assertEqual(self.fake.violations, [])

    def test_toggle_switches_between_two_presets(self):
        self.with_two_presets()
        self.answers = [True]
        code, out, _ = self.run_cli("toggle", "Synthetic Preset", "Synthetic With PC")
        self.assertEqual(code, 0)
        self.assertIn("Preset 'Synthetic With PC'", out)
        self.assertEqual(self.fake.mix[0][4], 8192)
        code, out, _ = self.run_cli("toggle", "Synthetic Preset", "Synthetic With PC", "--yes")
        self.assertEqual(code, 0)
        self.assertIn("Preset 'Synthetic Preset'", out)
        self.assertEqual(self.fake.mix[0][4], 0)
        self.assertEqual(self.questions, ["Go ahead? [y/N] "])  # asked once, for the louder direction
        self.assertEqual(self.run_cli("toggle", "Synthetic Preset", "Nope")[0], 1)

    def test_current(self):
        self.with_two_presets()
        self.run_cli("save", "synthetic snapshot")
        code, out, _ = self.run_cli("current")
        self.assertEqual(code, 0)
        self.assertIn("The Scarlett matches: synthetic snapshot, Synthetic Preset", out)
        self.run_cli("load", "Synthetic With PC", "--yes")
        self.assertIn("matches: Synthetic With PC", self.run_cli("current")[1])
        self.run_cli("input", "1", "gain", "7")
        code, out, _ = self.run_cli("current")
        self.assertEqual(code, 1)
        self.assertIn("matches none", out)
        self.assertIn("'Synthetic With PC' differs in 1 setting:", out)
        self.assertIn("    Input 1: gain 7 dB -> 30 dB", out)

    def test_a_reading_that_changes_under_us_is_never_written_back(self):
        # The routing reads differently the second time, as if something else were adjusting the device.
        real_control_out = self.fake.control_out
        seen = {"mux_reads": 0}

        def control_out(request, data):
            cmd, _seq, _payload = protocol.parse_request(data)
            if cmd == protocol.GET_MUX:
                seen["mux_reads"] += 1
                if seen["mux_reads"] == 2:
                    self.fake.mux[A + 4] = P  # Headphone L now from Playback 1
            real_control_out(request, data)

        self.fake.control_out = control_out
        code, out, err = self.run_cli("route", "output 3-4", "mix a")
        self.assertEqual(code, 1)
        self.assertIn("changed while they were being read", err)
        self.assertEqual(self.fake.write_commands, [])
        self.assertFalse((self.home / "backups").exists())

    def test_delete_only_touches_this_tools_presets(self):
        self.with_two_presets()
        self.run_cli("save", "synthetic snapshot")
        self.assertEqual(self.run_cli("delete", "synthetic snapshot")[0], 0)
        self.assertFalse((self.home / "presets" / "synthetic snapshot.json").exists())
        code, _, err = self.run_cli("delete", "Synthetic Preset")
        self.assertEqual(code, 1)
        self.assertIn("never deleted", err)
        self.assertTrue((self.fc2_dir / "Synthetic Preset.xml").exists())

    def test_dry_run_changes_nothing(self):
        self.with_two_presets()
        for argv in (["-n", "load", "Synthetic With PC"], ["--dry-run", "mix", "A", "unmute", "pb1"],
                     ["-n", "input", "2", "48v", "on"], ["-n", "route", "hp", "mix b"]):
            with self.subTest(argv):
                code, out, err = self.run_cli(*argv)
                self.assertEqual((code, err), (0, ""))
                self.assertIn("Dry run: nothing was changed.", out)
        self.assertEqual(self.fake.write_commands, [])
        self.assertEqual(self.questions, [])
        self.assertFalse((self.home / "backups").exists())

    def test_every_change_can_be_undone_and_old_backups_are_pruned(self):
        kept = cli.BACKUPS_KEPT
        cli.BACKUPS_KEPT = 2
        self.addCleanup(setattr, cli, "BACKUPS_KEPT", kept)
        self.run_cli("input", "1", "gain", "10")
        self.run_cli("route", "output 3-4", "mix a")
        self.run_cli("mix", "A", "mute", "analogue 3")
        self.assertEqual(len(list((self.home / "backups").glob("*.json"))), 2)
        code, out, _ = self.run_cli("undo", "--yes")
        self.assertEqual(code, 0)
        self.assertIn("Mix A: Analogue 3 0 dB, muted -> 0 dB", out)
        self.assertEqual(self.fake.mix[0][2], 5792)
        self.assertEqual(self.fake.peek("preampInputGain"), [10, 4])  # undo goes back one step only

    def test_help_lists_every_command(self):
        code, out, _ = self.run_cli()
        self.assertEqual(code, 2)
        for name in ("show", "presets", "diff", "load", "undo", "toggle", "current", "save", "delete", "input",
                     "mix", "route", "brightness", "autogain-target", "meters", "devmap"):
            self.assertIn(name, out)


if __name__ == "__main__":
    unittest.main()
