# SPDX-License-Identifier: GPL-2.0-only
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from scarlett_cli import cli, fc2, model, plan, protocol, state
from scarlett_cli.client import ScarlettClient

from . import fc2_fixture
from .fake_device import FakeScarlett


class Sandbox(unittest.TestCase):
    """Temporary folders for presets and backups; removed after each test."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.fc2_dir = root / "fc2"
        self.fc2_dir.mkdir()
        self.home = root / "home"
        saved = {k: os.environ.get(k) for k in ("SCARLETT_CLI_HOME", "SCARLETT_CLI_FC2_PRESETS")}
        os.environ["SCARLETT_CLI_HOME"] = str(self.home)
        os.environ["SCARLETT_CLI_FC2_PRESETS"] = str(self.fc2_dir)
        self.addCleanup(lambda: [os.environ.pop(k) if v is None else os.environ.__setitem__(k, v) for k, v in saved.items()])
        self.fake = FakeScarlett()
        self.answers: list[bool] = []
        self.questions: list[str] = []
        self.sleeps_before_interrupt = 10**6  # a test of `meters --watch` lowers this

    def write_preset(self, name="Synthetic Preset", filename=None, **kwargs) -> Path:
        path = self.fc2_dir / (filename or f"{name}.xml")
        path.write_text(fc2_fixture.preset_xml(name, **kwargs), encoding="utf-8")
        return path

    def _ask(self, question: str) -> bool:
        self.questions.append(question)
        return self.answers.pop(0)

    def _sleep(self, seconds: float) -> None:
        """Stands in for time.sleep: no waiting, and 'Ctrl-C' after a few calls."""
        if self.sleeps_before_interrupt <= 0:
            raise KeyboardInterrupt
        self.sleeps_before_interrupt -= 1

    def run_cli(self, *argv, fc2_running=False, kernel_cards=()):
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(list(argv), out=out, err=err, connect=lambda: self.fake,
                        fc2_running=lambda: fc2_running, ask=self._ask, sleep=self._sleep,
                        kernel_cards=lambda: list(kernel_cards))
        return code, out.getvalue(), err.getvalue()


class Fc2ParsingTests(Sandbox):
    def test_preset_becomes_a_target(self):
        target = fc2.load_preset(self.write_preset())
        self.assertEqual(target["name"], "Synthetic Preset")
        self.assertEqual(target["inputs"]["1"], {"level": "line", "air": "off", "phantom": True, "gain": 30, "safe": False})
        self.assertEqual(target["inputs"]["2"]["air"], "presence+drive")
        self.assertEqual(target["inputs"]["4"], {"line_boost": 6})
        self.assertEqual(target["input_link"], False)
        # Recorded in the file, but the app itself does not load these three, so they are kept apart.
        self.assertEqual(target["app_only"], {"autogain_target": {"mean": -18, "peak": -12},
                                              "front_panel": {"brightness": "medium", "sleep_enabled": True}})
        self.assertNotIn("autogain_target", target)
        self.assertNotIn("front_panel", target)
        self.assertEqual(target["output_split"], {"Output 1-2": False, "Output 3-4": False, "Headphones": False,
                                                  "Loopback": False})
        self.assertEqual(target["mixer_view"]["mix_levels"]["Mix B"], {"level": 0, "mute": False})
        self.assertEqual(target["routing"]["Headphone R"], "Mix A R")
        self.assertEqual(target["routing"]["Loopback 1"], "Mix C L")
        self.assertEqual(len(target["routing"]), 8)
        view = target["mixer_view"]
        self.assertEqual(view["mixes"]["Mix A"]["Playback 2"],
                         {"level": 0, "pan": 0, "mute": True, "solo": False, "effective_mute": True})
        self.assertEqual(view["mixes"]["Mix B"]["Analogue 1"]["level"], -128)
        self.assertEqual(view["split_to_mono"], {"Analogue 1-2": True, "Analogue 3-4": True, "Playback 1-2": False,
                                                 "Playback 3-4": False, "Playback 5-6": False})
        self.assertEqual(target["skipped"], [])

    def test_pan_mix_level_and_fader_top_are_read_the_way_the_app_writes_them(self):
        view = fc2_fixture.default_view()
        view[(2, 2)] = (5.999999046325684, False)
        target = fc2.load_preset(self.write_preset(
            view=view, mix_levels={2: "5.999999046325684", 1: "-128.0"}, mix_mute="muted",
            pans={(2, 0): "0.5", (2, 1): "-1.0", (2, 4): "0.1099999994039536", (2, 6): "-0.3600000143051147"},
            output_splits=["0", "1", "0", "1"], sleep="0"))
        mixes = target["mixer_view"]["mixes"]["Mix C"]
        self.assertEqual([mixes[n]["pan"] for n in ("Analogue 1", "Analogue 2", "Playback 1", "Playback 3")],
                         [63, -128, 14, -46])
        self.assertEqual(mixes["Analogue 3"]["level"], 6)
        self.assertEqual(target["mixer_view"]["mix_levels"]["Mix C"], {"level": 6, "mute": True})
        self.assertEqual(target["mixer_view"]["mix_levels"]["Mix B"], {"level": -128, "mute": True})
        self.assertEqual(target["output_split"]["Output 3-4"], True)
        self.assertEqual(target["output_split"]["Loopback"], True)
        self.assertEqual(target["app_only"]["front_panel"]["sleep_enabled"], False)

    def test_unusable_presets_say_why(self):
        cases = {
            "another device": dict(product=33305),
            "format version": dict(version="9"),
            "outside -1 to 1": dict(pan="1.5"),
            "above +6": dict(mix_level="9.0"),
            "Air mode": dict(inputs={1: dict(phantomPower="0", air="1", airMode="sparkle", clipSafe="0",
                                              mode="line", preampGain="1.0", linked="0")}),
            "above +6": dict(view={(0, 2): (7, False)}),
        }
        for expected, kwargs in cases.items():
            with self.subTest(expected):
                with self.assertRaises(fc2.PresetError) as caught:
                    fc2.load_preset(self.write_preset(**kwargs))
                self.assertIn(expected, str(caught.exception))
        broken = self.fc2_dir / "broken.xml"
        broken.write_text("<Preset", encoding="utf-8")
        with self.assertRaises(fc2.PresetError):
            fc2.load_preset(broken)

    def test_listing_keeps_only_this_model(self):
        self.write_preset("Synthetic One", filename="aaaa.xml")
        self.write_preset("Synthetic Other Device", filename="bbbb.xml", product=33300)
        (self.fc2_dir / "cccc.xml").write_text("not xml", encoding="utf-8")
        self.assertEqual(list(fc2.list_presets(self.fc2_dir)), ["Synthetic One"])
        self.assertEqual(fc2.list_presets(self.fc2_dir / "missing"), {})


class ReadOnlyCommandTests(Sandbox):
    def test_reading_commands_send_no_writes(self):
        self.write_preset()
        for argv in (["show"], ["show", "--json"], ["show", "--hardware"], ["presets"], ["diff", "Synthetic Preset"],
                     ["save", "synthetic snapshot"], ["devmap"]):
            with self.subTest(argv):
                code, out, err = self.run_cli(*argv)
                self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.fake.write_commands, [])
        self.assertEqual(self.fake.violations, [])

    def test_diff_of_a_matching_preset(self):
        self.write_preset()
        code, out, _ = self.run_cli("diff", "synthetic preset")  # name matching ignores case
        self.assertEqual(code, 0)
        self.assertIn("already matches", out)
        self.assertNotIn("Not applied", out)

    def test_diff_lists_changes_and_cautions(self):
        view = fc2_fixture.default_view()
        view[(0, 4)] = (0, False)
        view[(0, 5)] = (0, False)
        self.write_preset("Synthetic With PC", view=view)
        code, out, _ = self.run_cli("diff", "Synthetic With PC")
        self.assertEqual(code, 0)
        self.assertIn("Mix A: Playback 1 0 dB, muted -> 0 dB", out)
        self.assertIn("CAUTION: Mix A L gets louder: Playback 1", out)
        self.assertIn("CAUTION: Mix A R gets louder: Playback 2", out)
        self.assertEqual(self.fake.write_commands, [])

    def test_refuses_while_focusrite_control_is_open(self):
        code, _, err = self.run_cli("show", fc2_running=True)
        self.assertEqual(code, 1)
        self.assertIn("Focusrite Control 2 is open", err)
        self.assertEqual(self.fake.commands, [])

    def test_unknown_preset_lists_the_known_ones(self):
        self.write_preset()
        code, _, err = self.run_cli("diff", "Nope")
        self.assertEqual(code, 1)
        self.assertIn("Known presets: Synthetic Preset", err)

    def test_save_writes_a_loadable_file_and_will_not_overwrite(self):
        self.assertEqual(self.run_cli("save", "synthetic snapshot")[0], 0)
        path = self.home / "presets" / "synthetic snapshot.json"
        saved = json.loads(path.read_text())
        self.assertEqual(saved["format"], state.STATE_FORMAT)
        self.assertEqual(self.run_cli("save", "synthetic snapshot")[0], 1)
        self.assertEqual(self.run_cli("save", "synthetic snapshot", "--force")[0], 0)
        self.assertEqual(self.run_cli("save", "../escape")[0], 1)
        code, out, _ = self.run_cli("diff", "synthetic snapshot")
        self.assertIn("already matches", out)
        self.assertIn("synthetic snapshot", self.run_cli("presets")[1])


class LoadTests(Sandbox):
    def with_pc(self):
        view = fc2_fixture.default_view()
        view[(0, 4)] = (0, False)
        view[(0, 5)] = (0, False)
        self.write_preset("Synthetic With PC", view=view)

    def test_unmuting_asks_first_and_no_means_no(self):
        self.with_pc()
        self.answers = [False]
        code, out, _ = self.run_cli("load", "Synthetic With PC")
        self.assertEqual(code, 1)
        self.assertEqual(self.questions, ["Go ahead? [y/N] "])
        self.assertIn("Nothing was changed", out)
        self.assertEqual(self.fake.write_commands, [])
        self.assertFalse((self.home / "backups").exists())

    def test_load_then_undo(self):
        self.with_pc()
        self.answers = [True]
        code, out, err = self.run_cli("load", "Synthetic With PC")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Done.", out)
        self.assertEqual(self.fake.violations, [])
        # Hardware: Playback 1 to the left of Mix A, Playback 2 to the right.
        self.assertEqual((self.fake.mix[0][4], self.fake.mix[1][4]), (8192, 0))
        self.assertEqual((self.fake.mix[0][5], self.fake.mix[1][5]), (0, 8192))
        self.assertEqual(self.fake.mix[0][2], 5792)  # untouched channel kept
        # The stored mixer view Focusrite Control 2 reads back.
        self.assertEqual(self.fake.get_view(0, 4), (0, 0, 0, 0, 0))
        kinds = [c for c, _ in self.fake.write_commands]
        self.assertEqual(kinds.count(protocol.SET_MIX), 2)
        self.assertEqual(kinds.count(protocol.SET_DATA), 2)
        self.assertNotIn(protocol.SET_MUX, kinds)
        self.assertNotIn(protocol.DATA_CMD, kinds)
        self.assertEqual(len(list((self.home / "backups").glob("*.json"))), 1)

        # A second load finds nothing to do and sends nothing.
        before = len(self.fake.write_commands)
        code, out, _ = self.run_cli("load", "Synthetic With PC")
        self.assertIn("already matches", out)
        self.assertEqual(len(self.fake.write_commands), before)

        code, out, err = self.run_cli("undo", "--yes")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual((self.fake.mix[0][4], self.fake.mix[1][5]), (0, 0))
        self.assertEqual(self.fake.get_view(0, 4), (0, 0, 1, 0, 1))
        self.assertEqual(self.fake.violations, [])

    def test_undo_with_nothing_to_undo(self):
        code, _, err = self.run_cli("undo")
        self.assertEqual(code, 1)
        self.assertIn("nothing to undo", err)

    def test_input_settings_are_written_through_the_parameter_buffer(self):
        inputs = fc2_fixture.default_inputs()
        inputs[1].update(phantomPower="0", preampGain="12.0", air="1", airMode="presence", mode="inst", clipSafe="1")
        inputs[2].update(phantomPower="1", preampGain="9.0")
        inputs[3].update(lineBoost="12.0")
        self.write_preset("Synthetic Inputs", inputs=inputs, brightness="low", target="-20.0")
        code, out, err = self.run_cli("load", "Synthetic Inputs", "--yes")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("CAUTION: 48V phantom power on input 2 will switch ON", out)
        self.assertIn("CAUTION: input 2 gain goes UP by 5 dB", out)
        self.assertEqual(self.questions, [])
        f = self.fake
        self.assertEqual(f.peek("enablePhantomPower"), [0, 1])
        self.assertEqual(f.peek("preampInputGain"), [12, 9])
        self.assertEqual(f.peek("inputAir"), [1, 2])
        self.assertEqual(f.peek("instInput"), [1, 1])
        self.assertEqual(f.peek("clipSafe"), [1, 1])
        self.assertEqual(f.peek("lineBoost"), [2, 1])
        # Like the app, a load leaves brightness, LED sleep and the Auto Gain target alone, and says so.
        self.assertEqual(f.peek("brightness"), [1])
        self.assertEqual(f.peek("meanTargetNegDBFS"), [18])
        self.assertIn("Not applied: LED brightness low", out)
        self.assertIn("Not applied: Auto Gain target -20 dBFS", out)
        self.assertEqual(f.violations, [])
        # Every activation message used is on the safe list.
        activations = {int.from_bytes(p, "little") for c, p in f.write_commands if c == protocol.DATA_CMD}
        self.assertTrue(activations <= model.SAFE_ACTIVATE_VALUES)
        self.assertEqual(activations, {11, 12, 13, 14, 15, 39})

    def test_routing_change_rewrites_all_three_tables(self):
        routing = fc2_fixture.default_routing()
        routing[4] = (768, 130)  # Output 3 from Mix A L instead of Mix B L
        self.write_preset("Synthetic Routing", routing=routing)
        self.answers = [True]
        code, out, err = self.run_cli("load", "Synthetic Routing")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Routing: Output 3 <- Mix A L (was Mix B L)", out)
        self.assertIn("CAUTION: Output 3 will carry a different signal", out)
        self.assertEqual(self.fake.mux[model.PORT_ANALOGUE + 2], model.PORT_MIX)
        self.assertEqual(self.fake.mux[model.PORT_MIX + 4], model.PORT_PCM)  # the rest is kept
        self.assertEqual([c for c, _ in self.fake.write_commands].count(protocol.SET_MUX), 3)
        self.assertEqual(self.fake.violations, [])

    def test_unsupported_parts_are_reported_not_applied(self):
        inputs = fc2_fixture.default_inputs()
        inputs[1]["linked"] = "1"
        self.write_preset("Synthetic Linked", inputs=inputs, sleep="0")
        code, out, _ = self.run_cli("load", "Synthetic Linked", "--yes")
        self.assertEqual(code, 0)
        self.assertIn("Not applied: Link inputs 1-2 off -> on", out)
        self.assertIn("Not applied: LED sleep off (the Scarlett has it on; use: scarlettcli sleep off)", out)
        self.assertEqual(self.fake.write_commands, [])

    def test_a_preset_with_pan_mix_levels_and_split_outputs_loads(self):
        view = fc2_fixture.default_view()
        view[(2, 2)] = (0, False)
        self.write_preset("Synthetic Panned", view=view, mix_levels={2: "-6.0"}, pans={(2, 2): "-1.0"},
                          output_splits=["0", "1", "0", "0"])
        code, out, err = self.run_cli("load", "Synthetic Panned", "--yes")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Mix C: its own level 0 dB -> -6 dB", out)
        self.assertIn("Output 3-4: shown as two mono outputs", out)
        f = self.fake
        self.assertEqual(f.get_view(2, 2)[:2], (0, -128))
        self.assertEqual((f.mix[4][2], f.mix[5][2]), (4105, 0))  # hard left, 6 dB down
        self.assertEqual((f.mix[4][4], f.mix[5][5]), (4105, 4105))  # the rest of the mix follows its level
        self.assertEqual(f.peek("splitToMono"), [0, 1, 0, 0])
        self.assertEqual(f.violations, [])
        self.assertIn("Synthetic Panned", self.run_cli("current")[1])
        self.assertEqual(self.run_cli("undo", "--yes")[0], 0)
        self.assertEqual((f.mix[4][2], f.mix[5][2], f.mix[4][4]), (0, 0, 8192))
        self.assertEqual(f.peek("splitToMono"), [0, 0, 0, 0])

    def test_mixer_is_refused_when_the_mixer_inputs_are_fed_differently(self):
        self.fake.mux[model.PORT_MIX + 4] = model.PORT_ANALOGUE  # Mixer Input 5 from Analogue 1
        self.with_pc()
        code, _, err = self.run_cli("load", "Synthetic With PC", "--yes")
        self.assertEqual(code, 1)
        self.assertIn("Mixer Input 5 is not fed by Playback 1", err)
        self.assertEqual(self.fake.write_commands, [])

    def test_hand_edited_file_and_its_checks(self):
        self.run_cli("save", "synthetic base")
        path = self.home / "presets" / "synthetic base.json"
        data = json.loads(path.read_text())
        data["inputs"]["1"]["gain"] = 20
        data["mixer_view"]["mixes"]["Mix A"]["Analogue 3"]["level"] = -6
        path.write_text(json.dumps(data))
        code, out, err = self.run_cli("load", "--file", str(path), "--yes")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.fake.peek("preampInputGain"), [20, 4])
        self.assertEqual(self.fake.mix[0][2], int(4105.7 / 2 ** 0.5))

        for key, value, expected in (("gain", 99, "gain must be"), ("level", "loud", "not one of"), ("air", "fizzy", "not one of")):
            data["inputs"]["1"][key] = value
            path.write_text(json.dumps(data))
            code, _, err = self.run_cli("diff", "--file", str(path))
            self.assertEqual(code, 1, key)
            self.assertIn(expected, err)
            data["inputs"]["1"] = {"gain": 20}
        path.write_text(json.dumps({"format": "something else"}))
        self.assertEqual(self.run_cli("diff", "--file", str(path))[0], 1)

    def test_writes_stay_inside_the_allowed_areas(self):
        client = ScarlettClient(self.fake, allow_writes=True)
        client.start()
        gain = client.devmap.member("preampInputGain")
        from scarlett_cli.client import ReadOnlyError
        with self.assertRaises(ReadOnlyError):
            client._set_data(gain.offset, b"\x05")  # a setting must go through the parameter buffer
        with self.assertRaises(ReadOnlyError):
            client._set_data(0, b"\x00")
        with self.assertRaises(ReadOnlyError):
            client.set_setting("autogainInProgress", 0, 1)  # starting auto gain is not allowed
        with self.assertRaises(ReadOnlyError):
            client.set_setting("enableMSD", 0, 1)
        with self.assertRaises(ValueError):
            client.set_mix(0, [40000] + [0] * 9)
        with self.assertRaises(ValueError):
            client.set_mux({model.PORT_ANALOGUE: model.PORT_MIX})
        self.assertEqual(self.fake.write_commands, [])


if __name__ == "__main__":
    unittest.main()
