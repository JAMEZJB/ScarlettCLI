# SPDX-License-Identifier: GPL-2.0-only
"""Status, watch, toggles, device switches, direct monitoring, names, --from FILE, firmware, reset, reboot."""

import hashlib
import io
import json
import struct
from unittest import mock

from scarlett_cli import flash, labels, model, protocol, watch
from scarlett_cli.client import ReadOnlyError, ScarlettClient, UntestedFirmwareError

from .fake_device import FakeScarlett
from .test_presets import Sandbox


def started(fake, **kwargs):
    client = ScarlettClient(fake, **kwargs)
    client.start()
    return client


def firmware_bytes(version=9000, pid=model.PRODUCT_ID, image=None, *, break_hash=False):
    """A synthetic firmware file in the published layout (the image is placeholder bytes)."""
    image = image if image is not None else (b"synthetic placeholder firmware " * 120)
    digest = hashlib.sha256(image).digest()
    if break_hash:
        digest = bytes(32)
    return struct.pack(">8sHHII32s", b"SCARLETT", model.VENDOR_ID, pid, version, len(image), digest) + image


class StatusTests(Sandbox):
    def test_show_reports_jacks_switches_and_counters(self):
        code, out, _ = self.run_cli("show")
        self.assertEqual(code, 0)
        self.assertIn("Jack plugged in: input 2", out)
        self.assertIn("Standalone (keeps routing without a computer): on", out)
        self.assertIn("48V remembered at power-on: off", out)
        self.assertIn("Powered on 12 times, about 6 hours", out)
        self.assertIn("Last Auto Gain: input 1 has not run; input 2 cancelled", out)
        code, out, _ = self.run_cli("show", "--json")
        data = json.loads(out)
        self.assertEqual(data["device"], {"standalone": True, "phantom_persist": False})
        self.assertEqual(data["status"]["jack_plugged"], {"1": False, "2": True, "3": False, "4": False})
        self.assertEqual(self.fake.write_commands, [])


class WatchTests(Sandbox):
    def test_watch_prints_each_change_and_sends_nothing(self):
        client = started(self.fake)
        lines, rounds = [], {"n": 0}

        def stop():
            rounds["n"] += 1
            if rounds["n"] == 2:  # between the first and second reading, as if buttons were pressed
                self.fake.poke("enablePhantomPower", [1, 1])
                self.fake.poke("inputTRSPresent", [1, 1, 0, 0])
                self.fake.poke("outputVol", [-30, -30, 0, 0, -35, -35])
            return rounds["n"] > 3

        watch.run(client, lines.append, interval=0, should_stop=stop, clock=lambda: 0)
        text = "\n".join(lines)
        self.assertIn("Input 2 48V: off -> on", text)
        self.assertIn("Jack in input 1: unplugged -> plugged in", text)
        self.assertIn("Output knob (dB): -20 -> -30", text)
        self.assertEqual(len(lines), 3)
        self.assertEqual(self.fake.write_commands, [])

    def test_watch_json(self):
        client = started(self.fake)
        lines, rounds = [], {"n": 0}

        def stop():
            rounds["n"] += 1
            if rounds["n"] == 2:
                self.fake.poke("clipSafe", [1, 1])
            return rounds["n"] > 2

        watch.run(client, lines.append, as_json=True, interval=0, should_stop=stop, clock=lambda: 0)
        self.assertEqual([json.loads(line)["setting"] for line in lines], ["inputs/1/safe"])


class InputToggleTests(Sandbox):
    def test_toggle_flips_what_the_scarlett_has(self):
        code, out, _ = self.run_cli("input", "2", "48v", "toggle", "safe", "toggle", "inst", "toggle")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.fake.peek("enablePhantomPower"), [1, 1])
        self.assertEqual(self.fake.peek("clipSafe"), [0, 0])
        self.assertEqual(self.fake.peek("instInput"), [0, 0])

    def test_air_toggle_goes_off_from_any_mode_and_presence_from_off(self):
        self.run_cli("input", "2", "air", "toggle")  # input 2 starts at presence+drive
        self.assertEqual(self.fake.peek("inputAir"), [0, 0])
        self.run_cli("input", "2", "air", "toggle")
        self.assertEqual(self.fake.peek("inputAir"), [0, 1])

    def test_relative_gain_is_clamped(self):
        self.run_cli("input", "1", "gain", "+3")
        self.assertEqual(self.fake.peek("preampInputGain")[0], 33)
        self.run_cli("input", "1", "gain", "-99")
        self.assertEqual(self.fake.peek("preampInputGain")[0], 0)

    def test_link_toggle(self):
        code, out, _ = self.run_cli("-n", "input", "link", "toggle")
        self.assertIn("Link inputs 1-2: off -> on", out)


class DeviceSwitchTests(Sandbox):
    def test_standalone_off_writes_the_flag_then_saves_and_undo_puts_it_back(self):
        member = self.fake.map.member("enableStandalone")
        code, out, _ = self.run_cli("device", "standalone", "off")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.fake.peek("enableStandalone"), [0])
        writes = self.fake.write_commands
        self.assertIn((protocol.SET_DATA, struct.pack("<II", member.offset, 1) + b"\x00"), writes)
        self.assertEqual(writes[-1], (protocol.DATA_CMD, struct.pack("<I", 6)))
        self.assertEqual(self.fake.config_saves, 1)
        self.answers = [True]
        code, out, _ = self.run_cli("undo")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.fake.peek("enableStandalone"), [1])

    def test_phantom_persist_on_warns(self):
        code, out, _ = self.run_cli("device", "phantom-persist", "on")
        self.assertEqual(code, 0)
        self.assertIn("CAUTION", out)
        self.assertEqual(self.fake.peek("enablePhantomPersist"), [1])

    def test_listing_and_bad_words(self):
        code, out, _ = self.run_cli("device")
        self.assertIn("standalone: on", out)
        code, _, err = self.run_cli("device", "turbo", "on")
        self.assertEqual(code, 1)
        self.assertIn("not a device switch", err)

    def test_presets_never_carry_the_device_switches(self):
        self.assertEqual(self.run_cli("save", "Synthetic Switches")[0], 0)
        saved = json.loads((self.home / "presets" / "Synthetic Switches.json").read_text())
        self.assertNotIn("device", saved)
        saved["device"] = {"standalone": False, "phantom_persist": True}  # an older or hand-made file
        (self.home / "presets" / "Synthetic Switches.json").write_text(json.dumps(saved))
        self.answers = [True]
        code, out, _ = self.run_cli("load", "Synthetic Switches", "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.fake.peek("enableStandalone"), [1])
        self.assertEqual(self.fake.peek("enablePhantomPersist"), [0])
        self.assertEqual(self.fake.config_saves, 0)

    def test_a_normal_write_session_cannot_reach_other_data(self):
        client = started(self.fake, allow_writes=True)
        with self.assertRaises(ReadOnlyError):
            client.set_device_switch("enableMSD", True)


class MonitorTests(Sandbox):
    def view(self, ch):
        return self.fake.get_view(0, ch)  # Mix A feeds the headphones in the pretend device

    def test_stereo_mono_and_off(self):
        code, out, _ = self.run_cli("monitor")
        self.assertIn("in Mix A (it feeds the headphones): off", out)
        code, out, _ = self.run_cli("monitor", "stereo", "-6")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.view(0)[:2], (-6, model.pan_to_stored(-100)))
        self.assertEqual(self.view(1)[:2], (-6, model.pan_to_stored(100)))
        self.assertIn("stereo", self.run_cli("monitor")[1])
        self.run_cli("monitor", "mono")
        self.assertEqual(self.view(0)[:2], (0, 0))
        self.assertIn("mono", self.run_cli("monitor")[1])
        self.run_cli("monitor", "off")
        self.run_cli("monitor", "stereo")
        self.run_cli("monitor", "off")
        self.assertEqual(self.view(0)[:2], (model.MIXER_VIEW_OFF, 0))
        self.assertEqual(self.view(1)[:2], (model.MIXER_VIEW_OFF, 0))

    def test_another_mix(self):
        self.run_cli("monitor", "mono", "mix", "B")
        self.assertEqual(self.fake.get_view(1, 0)[0], 0)
        self.assertEqual(self.view(0)[0], model.MIXER_VIEW_OFF)

    def test_headphones_not_fed_by_a_mix_needs_a_mix_named(self):
        self.assertEqual(self.run_cli("route", "headphones", "playback 1-2")[0], 0)
        before = len(self.fake.write_commands)
        code, _, err = self.run_cli("monitor", "stereo")
        self.assertEqual(code, 1)
        self.assertIn("not fed by a mix", err)
        self.assertEqual(len(self.fake.write_commands), before)  # nothing guessed, nothing sent
        self.assertIn("not a mix", self.run_cli("monitor")[1])
        self.assertEqual(self.run_cli("monitor", "stereo", "mix", "B")[0], 0)
        self.assertEqual(self.fake.get_view(1, 0)[0], 0)
        self.assertEqual(self.view(0)[0], model.MIXER_VIEW_OFF)


class NameTests(Sandbox):
    def test_names_are_kept_on_this_computer_and_shown(self):
        self.assertEqual(self.run_cli("name", "output 3", "Synthetic", "Stage")[0], 0)
        self.assertEqual(self.run_cli("name", "input 1", "Placeholder mic")[0], 0)
        self.assertEqual(self.run_cli("name", "mix b", "Feed")[0], 0)
        self.assertEqual(labels.load(), {"Output 3": "Synthetic Stage", "Analogue 1": "Placeholder mic",
                                         "Mix B": "Feed"})
        code, out, _ = self.run_cli("show")
        self.assertIn('Output 3 "Synthetic Stage" <- Mix B L "Feed"', out)
        self.assertIn('"Placeholder mic"', out)
        self.run_cli("name", "output 3")
        self.assertNotIn("Output 3", labels.load())
        self.assertEqual(self.fake.write_commands, [])

    def test_unknown_things_and_long_names_are_refused(self):
        code, _, err = self.run_cli("name", "output 99", "x")
        self.assertEqual(code, 1)
        self.assertIn("can be named", err)
        code, _, err = self.run_cli("name", "output 1", "x" * 41)
        self.assertEqual(code, 1)


class FromFileTests(Sandbox):
    def snapshot(self):
        code, out, _ = self.run_cli("show", "--json")
        path = self.home / "synthetic-state.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(out, encoding="utf-8")
        return path

    def run_offline(self, *argv):
        out, err = io.StringIO(), io.StringIO()

        def no_device():
            raise AssertionError("--from must not open the device")

        from scarlett_cli import cli
        code = cli.main(list(argv), out=out, err=err, connect=no_device, fc2_running=lambda: False,
                        ask=self._ask, sleep=self._sleep, kernel_cards=lambda: [])
        return code, out.getvalue(), err.getvalue()

    def test_reading_and_changes_work_without_a_device(self):
        path = str(self.snapshot())
        code, out, _ = self.run_offline("--from", path, "show")
        self.assertEqual(code, 0)
        self.assertIn("Scarlett 4i4 4th Gen", out)
        code, out, _ = self.run_offline("--from", path, "input", "2", "48v", "on")
        self.assertEqual(code, 0)
        self.assertIn("Input 2: 48V off -> on", out)
        self.assertIn("nothing was sent to any Scarlett", out)

    def test_commands_that_need_the_device_say_so(self):
        path = str(self.snapshot())
        for argv in (("watch",), ("meters",), ("firmware",)):
            code, _, err = self.run_offline("--from", path, *argv)
            self.assertEqual(code, 1, argv)
            self.assertIn("real Scarlett", err)

    def test_a_file_that_is_not_a_state_is_refused(self):
        path = self.home / "synthetic-other.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"format": "something else"}', encoding="utf-8")
        code, _, err = self.run_offline("--from", str(path), "show")
        self.assertEqual(code, 1)
        self.assertIn("not a state saved by this tool", err)


class FirmwareFileTests(Sandbox):
    def write(self, name, data):
        folder = self.home / "firmware"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(data)
        return folder / name

    def test_a_good_file_is_read(self):
        fw = flash.read_firmware_file(self.write("synthetic-9000.bin", firmware_bytes(9000)))
        self.assertEqual((fw.version, fw.for_this_model), (9000, True))

    def test_damaged_files_are_refused(self):
        cases = {
            "hash": firmware_bytes(break_hash=True),
            "short": firmware_bytes()[:-1],
            "magic": b"NOTSCARL" + firmware_bytes()[8:],
            "tiny": b"SCARLETT",
        }
        for name, data in cases.items():
            with self.subTest(name), self.assertRaises(flash.FirmwareFileError):
                flash.read_firmware_file(self.write(f"synthetic-{name}.bin", data))

    def test_find_keeps_this_model_newest_first(self):
        self.write("a.bin", firmware_bytes(9000))
        self.write("b.bin", firmware_bytes(9100))
        self.write("c.bin", firmware_bytes(9200, pid=0x8219))  # another model
        self.write("d.bin", firmware_bytes(break_hash=True))
        self.write("notes.txt", b"synthetic placeholder")
        found, problems = flash.find_firmware([self.home / "firmware"])
        self.assertEqual([fw.version for fw in found], [9100, 9000])
        self.assertEqual(len(problems), 1)


class FlashCommandTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.typed: list[str] = []

    def run_cli(self, *argv, **kwargs):
        out, err = io.StringIO(), io.StringIO()
        from scarlett_cli import cli
        code = cli.main(list(argv), out=out, err=err, connect=lambda: self.fake, fc2_running=lambda: False,
                        ask=self._ask, sleep=self._sleep, kernel_cards=lambda: [],
                        ask_text=lambda q: self.typed.pop(0))
        return code, out.getvalue(), err.getvalue()

    def flash_writes(self):
        return [c for c, _ in self.fake.commands if c in protocol.FLASH_COMMANDS]

    def write_file(self, data):
        folder = self.home / "firmware"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "synthetic.bin"
        path.write_bytes(data)
        return path

    def test_info_lists_segments_and_files_and_changes_nothing(self):
        self.write_file(firmware_bytes(9000))
        code, out, _ = self.run_cli("firmware")
        self.assertEqual(code, 0)
        self.assertIn("runs firmware 2452", out)
        self.assertIn("App_Gold", out)
        self.assertIn("9000 (newer)", out)
        self.assertEqual(self.fake.write_commands, [])

    def test_update_erases_writes_and_restarts_in_order(self):
        data = firmware_bytes(9000)
        self.write_file(data)
        self.fake.firmware_after_reboot = 9000
        self.typed = ["UPDATE"]
        code, out, err = self.run_cli("firmware", "update")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.fake.erased, ["App_Settings", "App_Upgrade"])
        self.assertEqual(bytes(self.fake.flash[1]), data[52:])
        self.assertTrue(self.fake.rebooted)
        self.assertEqual(self.fake.violations, [])
        self.assertEqual(self.fake.flash[0], bytearray(b"\x5a" * 64))  # the factory image is untouched
        self.assertTrue(any(p.name.endswith("before firmware 9000.json") for p in (self.home / "backups").iterdir()))
        self.assertIn("is back, running firmware 9000", out)

    def test_an_update_that_comes_back_on_another_version_fails(self):
        self.write_file(firmware_bytes(9000))  # the fake comes back on 2452: the update did not take
        self.typed = ["UPDATE"]
        code, out, _ = self.run_cli("firmware", "update")
        self.assertEqual(code, 1)
        self.assertIn("running firmware 2452, not 9000", out)
        self.assertIn("did not take", out)

    def test_update_needs_the_typed_word(self):
        self.write_file(firmware_bytes(9000))
        self.typed = ["yes"]
        code, out, _ = self.run_cli("firmware", "update")
        self.assertEqual(code, 1)
        self.assertIn("Stopped", out)
        self.assertEqual(self.flash_writes(), [])

    def test_older_and_other_model_firmware_is_refused(self):
        path = self.write_file(firmware_bytes(2000))
        code, _, err = self.run_cli("firmware", "update")
        self.assertEqual(code, 1)
        self.assertIn("--allow-older", err)
        path.write_bytes(firmware_bytes(9000, pid=0x8219))
        code, _, err = self.run_cli("firmware", "update", str(path))
        self.assertEqual(code, 1)
        self.assertIn("not the Scarlett 4i4 4th Gen", err)
        self.assertEqual(self.flash_writes(), [])

    def test_older_is_allowed_when_asked(self):
        self.write_file(firmware_bytes(2000))
        self.fake.firmware_after_reboot = 2000
        self.typed = ["UPDATE"]
        code, out, err = self.run_cli("firmware", "update", "--allow-older")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.fake.erased, ["App_Settings", "App_Upgrade"])

    def test_dry_run_sends_no_flash_command(self):
        self.write_file(firmware_bytes(9000))
        code, out, _ = self.run_cli("-n", "firmware", "update")
        self.assertEqual(code, 0)
        self.assertIn("Would erase App_Settings", out)
        self.assertEqual(self.fake.write_commands, [])

    def test_erase_firmware_erases_both_and_writes_nothing(self):
        self.typed = ["ERASE"]
        code, out, _ = self.run_cli("firmware", "erase")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.fake.erased, ["App_Settings", "App_Upgrade"])
        self.assertNotIn(protocol.WRITE_SEGMENT, self.flash_writes())

    def test_reset_erases_only_the_settings(self):
        self.typed = ["RESET"]
        code, out, _ = self.run_cli("reset")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.fake.erased, ["App_Settings"])
        self.assertTrue(self.fake.rebooted)

    # -- refusals: each must stop before the first erase ---------------------

    def test_confirm_word_for_scripts_and_yes_is_not_enough(self):
        path = self.write_file(firmware_bytes(9000))
        self.fake.firmware_after_reboot = 9000
        with self.assertRaises(SystemExit):  # --yes is not an option of update, erase or reset
            self.run_cli("reset", "--yes")
        code, _, err = self.run_cli("firmware", "update", "--confirm", "UPDATE")
        self.assertEqual(code, 1)
        self.assertIn("name the firmware file", err)  # never pick a file by itself without a person there
        code, _, err = self.run_cli("firmware", "update", str(path), "--confirm", "RESET")
        self.assertEqual(code, 1)
        self.assertIn("needs --confirm UPDATE", err)
        self.assertEqual(self.flash_writes(), [])
        code, out, err = self.run_cli("firmware", "update", str(path), "--confirm", "UPDATE")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.typed, [])  # nothing was asked

    def test_no_terminal_and_no_confirm_word_is_refused(self):
        from scarlett_cli import cli
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdin", io.StringIO("")):
            code = cli.main(["reset"], out=out, err=err, connect=lambda: self.fake, fc2_running=lambda: False,
                            sleep=self._sleep, kernel_cards=lambda: [])
        self.assertEqual(code, 1)
        self.assertIn("no terminal", err.getvalue())
        self.assertNotIn("--yes", err.getvalue())
        self.assertEqual(self.flash_writes(), [])

    def test_oversized_and_empty_images_are_refused_before_any_erase(self):
        self.fake.segments[1] = ("App_Upgrade", 1024)  # smaller than the synthetic image
        path = self.write_file(firmware_bytes(9000))
        self.typed = ["UPDATE"]
        code, _, err = self.run_cli("firmware", "update", str(path))
        self.assertEqual(code, 1)
        self.assertIn("holds only 1024", err)
        self.assertEqual(self.typed, ["UPDATE"])  # refused before even asking
        path.write_bytes(firmware_bytes(9000, image=b""))
        code, _, err = self.run_cli("firmware", "update", str(path))
        self.assertEqual(code, 1)
        self.assertIn("holds no firmware", err)
        self.assertEqual((self.fake.erased, self.flash_writes()), ([], []))

    def test_odd_flash_layouts_are_refused_before_any_erase(self):
        layouts = {
            "listed at 0": [("App_Upgrade", 0x40000), ("App_Gold", 0x40000), ("App_Disk", 0x30000),
                            ("App_Env", 0x10000), ("App_Settings", 0x40000)],
            "no size": [("App_Gold", 0x40000), ("App_Upgrade", 0x40000), ("App_Disk", 0x30000),
                        ("App_Env", 0x10000), ("App_Settings", 0)],
            "missing": [("App_Gold", 0x40000), ("App_Disk", 0x30000), ("App_Env", 0x10000),
                        ("App_Settings", 0x40000)],
        }
        for case, segments in layouts.items():
            with self.subTest(case):
                self.fake = FakeScarlett()
                self.fake.segments = segments
                self.typed = ["ERASE"]
                code, _, err = self.run_cli("firmware", "erase")
                self.assertEqual(code, 1)
                self.assertIn("Nothing was changed", err)
                self.assertEqual((self.fake.erased, self.flash_writes(), self.fake.violations), ([], [], []))

    def test_a_failed_backup_stops_before_any_erase(self):
        self.typed = ["RESET"]
        with mock.patch("scarlett_cli.cli._backup", side_effect=OSError("synthetic disk full")):
            code, _, err = self.run_cli("reset")
        self.assertEqual(code, 1)
        self.assertIn("could not save the settings first", err)
        self.assertEqual(self.flash_writes(), [])

    def test_untested_firmware_refuses_flash_and_restart(self):
        self.fake = FakeScarlett(firmware=2417)
        for argv, typed in ((["reset"], ["RESET"]), (["firmware", "erase"], ["ERASE"]), (["reboot", "--yes"], [])):
            with self.subTest(argv[0]):
                self.typed = list(typed)
                code, _, err = self.run_cli(*argv)
                self.assertEqual(code, 1)
                self.assertIn("2417", err)
        self.assertEqual((self.fake.erased, self.fake.rebooted), ([], False))
        with self.assertRaises(UntestedFirmwareError):
            started(self.fake, allow_writes=True, allow_flash=True)
        self.typed = ["RESET"]
        self.assertEqual(self.run_cli("--allow-untested-firmware", "reset")[0], 0)
        self.assertEqual(self.fake.erased, ["App_Settings"])

    def test_a_write_refused_part_way_gives_recovery_advice_and_no_restart(self):
        path = self.write_file(firmware_bytes(9000))
        self.fake.refuse_commands = {protocol.WRITE_SEGMENT: 2}
        self.typed = ["UPDATE"]
        code, out, err = self.run_cli("firmware", "update", str(path))
        self.assertEqual(code, 1)
        self.assertIn("left part way through", out)
        self.assertIn("Do not unplug", out)
        self.assertIn("Finished: App_Settings erased, App_Upgrade erased", out)
        self.assertIn("firmware update", out)
        self.assertIn("firmware erase", out)
        self.assertIn("stopped while writing", err)
        self.assertFalse(self.fake.rebooted)

    def test_reboot_failures_are_not_hidden(self):
        self.fake.refuse_commands = {protocol.REBOOT: 0}
        code, _, err = self.run_cli("reboot", "--yes")
        self.assertEqual(code, 1)
        self.assertFalse(self.fake.rebooted)
        self.fake = FakeScarlett()
        self.fake.firmware_after_reboot = 2453
        code, out, _ = self.run_cli("reboot", "--yes")
        self.assertEqual(code, 1)
        self.assertIn("not 2452", out)

    def test_reboot_that_drops_off_usb_counts_as_restarted(self):
        self.fake.disconnect_on_reboot = True
        with mock.patch("scarlett_cli.client.ACK_TIMEOUT_S", 0.01):
            code, out, err = self.run_cli("reboot", "--yes")
        self.assertEqual(code, 0, out + err)
        self.assertTrue(self.fake.rebooted)

    def test_reset_checks_it_comes_back_on_the_same_firmware(self):
        self.typed = ["RESET"]
        code, out, _ = self.run_cli("reset")
        self.assertEqual(code, 0)
        self.assertIn("running firmware 2452", out)

    def test_reboot_asks_first(self):
        self.answers = [False]
        self.assertEqual(self.run_cli("reboot")[0], 1)
        self.assertFalse(self.fake.rebooted)
        self.answers = [True]
        self.assertEqual(self.run_cli("reboot")[0], 0)
        self.assertTrue(self.fake.rebooted)

    def test_client_never_erases_other_segments_or_without_the_flash_lock(self):
        client = started(self.fake, allow_writes=True, allow_flash=True)
        for name in ("App_Gold", "App_Disk", "App_Env"):
            with self.subTest(name), self.assertRaises(ReadOnlyError):
                client.erase_segment(name, sleep=lambda s: None)
        plain = started(FakeScarlett(), allow_writes=True)
        with self.assertRaises(ReadOnlyError):
            plain.erase_segment("App_Settings", sleep=lambda s: None)
        with self.assertRaises(ReadOnlyError):
            plain.reboot()
        self.assertEqual(self.fake.erased, [])
