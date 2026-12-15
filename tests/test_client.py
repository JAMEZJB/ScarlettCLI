# SPDX-License-Identifier: GPL-2.0-only
import json
import struct
import unittest

from scarlett_cli import client as client_mod
from scarlett_cli import model, protocol, state
from scarlett_cli.client import DeviceError, ReadOnlyError, ScarlettClient
from scarlett_cli.devmap import DeviceMap, DeviceMapError

from .fake_device import SYNTHETIC_FIRMWARE, FakeScarlett, synthetic_devmap


def started(fake: FakeScarlett, **kwargs) -> ScarlettClient:
    client = ScarlettClient(fake, **kwargs)
    client.start()
    return client


class HandshakeTests(unittest.TestCase):
    def test_start_reads_firmware_and_device_map(self):
        fake = FakeScarlett()
        client = ScarlettClient(fake)
        self.assertEqual(client.start(), SYNTHETIC_FIRMWARE)
        sent = [c for c, _ in fake.commands]
        self.assertEqual(sent[:3], [protocol.INIT_1, protocol.INIT_2, protocol.INFO_DEVMAP])
        self.assertGreater(sent.count(protocol.GET_DEVMAP), 1)  # the map spans several blocks
        self.assertEqual(client.devmap.product_name, model.MODEL_NAME)
        self.assertEqual(fake.violations, [])
        self.assertEqual(fake.write_commands, [])

    def test_sequence_numbers_count_up_after_init(self):
        fake = FakeScarlett()
        client = started(fake)
        client.get_sync()
        client.get_mix(0)
        client.get_mux()
        self.assertEqual(fake.violations, [])

    def test_stale_notifications_are_drained(self):
        fake = FakeScarlett()
        fake.stale_notifications = [struct.pack("<II", 1, 0), struct.pack("<II", 0x80000000, 0)]
        started(fake)
        self.assertEqual(fake.violations, [])

    def test_another_model_is_refused(self):
        fake = FakeScarlett(devmap=synthetic_devmap(product_name="Scarlett 2i2 4th Gen"))
        with self.assertRaises(DeviceError) as caught:
            ScarlettClient(fake).start()
        self.assertIn("2i2", str(caught.exception))

    def test_unexpected_routing_points_are_refused(self):
        data = synthetic_devmap()
        data["device-specification"]["destinations"].pop()
        with self.assertRaises(DeviceError):
            ScarlettClient(FakeScarlett(devmap=data)).start()

    def test_commands_need_start(self):
        with self.assertRaises(DeviceError):
            ScarlettClient(FakeScarlett()).get_sync()


class AckAndReplyTests(unittest.TestCase):
    def setUp(self):
        self._timeout = client_mod.ACK_TIMEOUT_S
        client_mod.ACK_TIMEOUT_S = 0.05

    def tearDown(self):
        client_mod.ACK_TIMEOUT_S = self._timeout

    def test_missing_ack_is_an_error(self):
        fake = FakeScarlett()
        client = started(fake)
        fake.suppress_ack = True
        with self.assertRaises(DeviceError):
            client.get_sync()

    def test_other_notifications_before_and_with_the_ack(self):
        fake = FakeScarlett()
        client = started(fake)
        fake.noise_before_ack = [struct.pack("<II", 0x20000000, 0), b"\x00\x01"]
        fake.ack_extra_bits = 0x80000000
        self.assertTrue(client.get_sync())
        self.assertEqual(client.other_notifications, 0xA0000000)

    def test_bad_replies_become_device_errors(self):
        for flag, value in (("reply_wrong_seq", True), ("reply_short", True), ("reply_error", 5)):
            with self.subTest(flag):
                fake = FakeScarlett()
                client = started(fake)
                setattr(fake, flag, value)
                with self.assertRaises(DeviceError):
                    client.get_sync()


class SafetyTests(unittest.TestCase):
    def test_read_only_client_refuses_every_write(self):
        fake = FakeScarlett()
        client = started(fake)
        for cmd in sorted(protocol.WRITE_COMMANDS):
            with self.subTest(protocol.command_name(cmd)), self.assertRaises(ReadOnlyError):
                client._command(cmd, bytes(8))
        self.assertEqual(fake.write_commands, [])

    def test_flash_and_unknown_commands_are_refused_even_when_writes_are_on(self):
        # Reboot, erase and write need a client opened for flash work; reading a segment back
        # and unknown commands are never sent at all.
        fake = FakeScarlett()
        client = started(fake, allow_writes=True)
        before = len(fake.commands)
        for cmd in (0x00000003, 0x00004002, 0x00004004, 0x00004005, 0x12345678):
            with self.subTest(hex(cmd)), self.assertRaises(ReadOnlyError):
                client._command(cmd)
        self.assertEqual(len(fake.commands), before)

    def test_dangerous_messages_are_not_on_the_safe_list(self):
        # Flash control, factory test, reset, deferred flash control, start auto gain.
        for value in (4, 7, 19, 35, 10):
            self.assertNotIn(value, model.SAFE_ACTIVATE_VALUES)


class DeviceMapTests(unittest.TestCase):
    def test_members_resolve_types_and_shapes(self):
        dm = DeviceMap(synthetic_devmap())
        gain = dm.member("preampInputGain")
        self.assertEqual((gain.count, gain.size, gain.fmt, gain.activate, gain.pbuf), (2, 2, "B", 12, True))
        self.assertEqual(dm.member("outputVol").fmt, "h")
        self.assertEqual(dm.member("brightness").fmt, "B")  # an enum stored as uint8
        mixer = dm.member("mixerState")
        self.assertEqual((mixer.shape, mixer.elem_size, mixer.struct), ((3, 10), 5, "appSpaceMixerChannelParams"))
        self.assertEqual(dm.struct_fields("appSpaceMixerChannelParams")["effectiveMute"], (4, "B"))
        value, index = dm.parameter_buffer
        self.assertEqual(index, value + 1)
        self.assertEqual(gain.element_offset(1), gain.offset + 1)
        with self.assertRaises(DeviceMapError):
            gain.element_offset(2)

    def test_missing_and_malformed_entries(self):
        dm = DeviceMap(synthetic_devmap())
        with self.assertRaises(DeviceMapError):
            dm.member("noSuchSetting")
        data = synthetic_devmap()
        data["structs"]["APP_SPACE"]["members"]["preampInputGain"]["offset"] = 5000
        with self.assertRaises(DeviceMapError):
            DeviceMap(data).member("preampInputGain")
        data = synthetic_devmap()
        data["structs"]["APP_SPACE"]["members"]["preampInputGain"]["type"] = "mystery"
        with self.assertRaises(DeviceMapError):
            DeviceMap(data).member("preampInputGain")
        with self.assertRaises(DeviceMapError):
            DeviceMap.from_json("not json")
        with self.assertRaises(DeviceMapError):
            DeviceMap({"enums": {}})


class ReadTests(unittest.TestCase):
    def test_settings_are_found_through_the_map(self):
        fake = FakeScarlett()
        client = started(fake)
        self.assertEqual(client.get_setting("preampInputGain"), [30, 4])
        self.assertEqual(client.get_setting("outputVol"), [-20, -20, 0, 0, -35, -35])
        self.assertEqual(client.get_setting("frontPanelSleepTime"), [600])
        # A phantom switch caught mid-change reads as its target state.
        fake.poke("enablePhantomPower", [0x02, 0x03])
        self.assertEqual(client.get_setting("enablePhantomPower"), [1, 0])
        with self.assertRaises(DeviceError):
            client.get_setting("noSuchSetting")

    def test_mix_and_mux(self):
        fake = FakeScarlett()
        client = started(fake)
        self.assertEqual(client.get_mix(0)[2], 5792)
        self.assertEqual(client.get_mix(5)[5], model.MIX_UNITY)
        with self.assertRaises(ValueError):
            client.get_mix(6)
        mux = client.get_mux()
        self.assertEqual(len(mux), model.NUM_MUX_DESTS)
        self.assertEqual(mux[model.PORT_ANALOGUE + 4], model.PORT_MIX + 0)
        self.assertEqual([model.decode_mux_entry(e)[0] for e in client.get_mux_entries()], model.all_dest_ids())

    def test_read_state_sends_only_reads(self):
        fake = FakeScarlett()
        client = started(fake)
        result = state.read_state(client)
        self.assertEqual(fake.write_commands, [])
        self.assertEqual(fake.violations, [])
        self.assertTrue(all(c in protocol.READ_COMMANDS for c, _ in fake.commands))

        self.assertEqual(result["firmware"], SYNTHETIC_FIRMWARE)
        self.assertEqual(
            result["inputs"]["1"],
            {"level": "line", "air": "off", "phantom": True, "gain": 30, "safe": False, "autogain": False},
        )
        self.assertEqual(result["inputs"]["2"]["level"], "inst")
        self.assertEqual(result["inputs"]["2"]["air"], "presence+drive")
        self.assertEqual(result["inputs"]["3"], {"line_boost": 0})
        self.assertEqual(result["inputs"]["4"], {"line_boost": 6})
        self.assertEqual(result["autogain_target"], {"mean": -18, "peak": -12})
        self.assertEqual(result["input_select"], 2)
        self.assertEqual(result["routing"]["Headphone L"], "Mix A L")
        self.assertEqual(result["routing"]["Mixer Input 5"], "Playback 1")
        self.assertEqual(result["routing"]["DSP Input 1"], "Analogue 1")
        self.assertEqual(result["mixer"]["Mix A L"]["Mixer Input 3"], -3.01)
        self.assertEqual(result["mixer"]["Mix A L"]["Mixer Input 1"], "off")
        self.assertEqual(result["front_panel"], {"brightness": "medium", "sleep_seconds": 600})
        self.assertEqual(result["status"]["power"], "bus")
        self.assertEqual(result["status"]["output_knob_db"], -20)
        self.assertEqual(result["status"]["headphone_knob_db"], -35)
        self.assertEqual(result["status"]["autogain_status"], ["Root", "Cancelled"])
        json.dumps(result)  # must be plain data

        view = result["mixer_view"]
        self.assertEqual(
            view["mixes"]["Mix A"]["Playback 1"],
            {"level": 0, "pan": 0, "mute": True, "solo": False, "effective_mute": True},
        )
        self.assertEqual(view["mixes"]["Mix A"]["Analogue 1"]["level"], -128)
        self.assertEqual(view["split_to_mono"]["Analogue 3-4"], True)
        self.assertEqual(view["split_to_mono"]["Playback 1-2"], False)

        text = state.format_state(result)
        self.assertIn("Scarlett 4i4 4th Gen, firmware 2452", text)
        self.assertIn("Mix A: Analogue 3 0 dB; Analogue 4 0 dB; Playback 1 0 dB, muted; Playback 2 0 dB, muted", text)
        self.assertIn("Mix C: Playback 1 0 dB; Playback 2 0 dB", text)
        self.assertNotIn("Mixer Input 5", text)
        self.assertIn("Mixer Input 5 (Playback 1)", state.format_state(result, hardware=True))


class MixerViewTests(unittest.TestCase):
    def read(self, fake):
        return state.read_state(started(fake))

    def test_view_explains_the_hardware_levels(self):
        result = self.read(FakeScarlett())
        self.assertTrue(state.mixes_match(state.mixer_from_view(result["mixer_view"]), state.hardware_mixes(result)))

    def test_unmuting_a_stereo_pair_feeds_left_and_right(self):
        fake = FakeScarlett()
        fake.set_view(0, 4, level=0)
        fake.set_view(0, 5, level=-6)
        mixes = state.mixer_from_view(self.read(fake)["mixer_view"])
        self.assertEqual((mixes[0][4], mixes[1][4]), (8192, 0))
        self.assertEqual((mixes[0][5], mixes[1][5]), (0, 4105))

    def test_mono_channel_feeds_both_sides_three_db_down(self):
        fake = FakeScarlett()
        fake.set_view(1, 2, level=-10)
        mixes = state.mixer_from_view(self.read(fake)["mixer_view"])
        self.assertEqual(mixes[2][2], mixes[3][2])
        self.assertAlmostEqual(model.mix_raw_to_db(mixes[2][2]), -13.01, places=1)

    def test_solo_silences_the_others(self):
        fake = FakeScarlett()
        fake.set_view(0, 2, level=0, solo=True)
        fake.set_view(0, 3, level=0, effective_mute=True)
        mixes = state.mixer_from_view(self.read(fake)["mixer_view"])
        self.assertEqual(mixes[0][2], 5792)
        self.assertEqual((mixes[0][3], mixes[1][3]), (0, 0))

    def set_bus(self, fake, mix, *, level=0, mute=False):
        base = fake.map.member("mixBusStates").offset + 2 * mix * 5
        fake.memory[base : base + 10] = struct.pack("<bbBBB", level, 0, int(mute), 0, int(mute)) * 2

    def test_pan_fader_and_mix_level_follow_the_apps_arithmetic(self):
        """Levels Focusrite Control 2 itself wrote to a 4i4 for this mixer screen (the stored view
        was read back with them): Mix C's own fader at +6 dB, Analogue 1-4 mono, playback in pairs."""
        fake = FakeScarlett()
        self.set_bus(fake, 2, level=6)
        screen = {  # channel: (fader, stored pan, left, right)
            0: (0, 63, 6255, 15100),  # R50
            1: (0, -128, 16345, 0),  # hard left
            2: (6, 0, 23060, 23060),  # centre, fader at the top
            3: (0, 31, 9080, 13590),  # R25
            4: (0, 14, 10517, 0),  # Playback 1-2 balance R11: the left member drops
            5: (0, 14, 0, 16345),
            6: (-10, -46, 5168, 0),  # Playback 3-4 balance L36: the right member drops
            7: (-10, -46, 0, 2490),
            8: (0, 87, 3940, 0),  # Playback 5-6 balance R69
            9: (0, 87, 0, 16345),
        }
        for ch, (level, pan, _, _) in screen.items():
            fake.set_view(2, ch, level=level, pan=pan)
        mixes = state.mixer_from_view(self.read(fake)["mixer_view"])
        for ch, (_, _, left, right) in screen.items():
            with self.subTest(channel=ch):
                self.assertEqual((mixes[4][ch], mixes[5][ch]), (left, right))

    def test_a_muted_mix_is_silent_and_its_level_is_read(self):
        fake = FakeScarlett()
        self.set_bus(fake, 1, level=-6, mute=True)
        view = self.read(fake)["mixer_view"]
        self.assertEqual(view["mix_levels"]["Mix B"], {"level": -6, "mute": True})
        self.assertEqual(view["mix_levels"]["Mix A"], {"level": 0, "mute": False})
        mixes = state.mixer_from_view(view)
        self.assertEqual((mixes[2][6], mixes[3][7]), (0, 0))
        self.set_bus(fake, 1, level=-6)
        mixes = state.mixer_from_view(self.read(fake)["mixer_view"])
        self.assertEqual((mixes[2][6], mixes[3][7]), (4105, 4105))

    def test_pan_words_round_trip(self):
        for percent in range(-100, 101):
            self.assertEqual(model.stored_to_pan(model.pan_to_stored(percent)), percent)
        self.assertEqual([model.pan_to_stored(p) for p in (-100, -36, 11, 25, 50, 69, 100)],
                         [-128, -46, 14, 31, 63, 87, 127])  # what the app stored for these positions
        self.assertEqual([state.describe_pan(s) for s in (0, 63, -128, 127)], ["centre", "R50", "L100", "R100"])

    def test_what_is_not_understood_is_refused_not_guessed(self):
        fake = FakeScarlett()
        fake.set_view(0, 2, level=7)  # above the top of the fader
        with self.assertRaises(state.UnsupportedMixError):
            state.mixer_from_view(self.read(fake)["mixer_view"])
        fake = FakeScarlett()
        fake.memory[fake.map.member("mixBusStates").offset] = 0xFA  # left bus -6, right bus 0
        with self.assertRaises(state.UnsupportedMixError):
            state.mixer_from_view(self.read(fake)["mixer_view"])

    def test_snapshots_from_before_mix_levels_still_work(self):
        view = self.read(FakeScarlett())["mixer_view"]
        del view["mix_levels"]  # version 0.2.0 saved only the raw bytes
        self.assertEqual(state.view_mix_levels(view)["Mix C"], {"level": 0, "mute": False})

    def test_level_helpers(self):
        self.assertEqual(state.db_value(0), "off")
        self.assertEqual(state.db_value(8192), 0.0)
        self.assertEqual(state.raw_value("off"), 0)
        self.assertEqual(state.raw_value(0), 8192)
        self.assertEqual(state.raw_value("-6"), 4105)
        self.assertTrue(state.same_level(8192, state.raw_value(state.db_value(8195))))
        self.assertTrue(state.same_level(5792, 5793))
        self.assertFalse(state.same_level(8192, 0))
        self.assertFalse(state.same_level(8192, 8677))


if __name__ == "__main__":
    unittest.main()
