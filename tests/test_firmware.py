# SPDX-License-Identifier: GPL-2.0-only
"""A firmware version the tool has not been tested with: reading works, changes need an explicit override."""

import struct
import unittest

from scarlett_cli import model, protocol
from scarlett_cli.client import ScarlettClient, UntestedFirmwareError

from .fake_device import FakeScarlett
from .test_presets import Sandbox

UNTESTED = 9999  # synthetic: not a real firmware version


class UntestedFirmwareTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.assertNotIn(UNTESTED, model.PROVEN_FIRMWARE)
        self.fake.firmware = UNTESTED

    def test_reading_works_and_says_so(self):
        code, out, err = self.run_cli("show")
        self.assertEqual(code, 0)
        self.assertIn("firmware 9999 has not been tested", err)
        self.assertIn("--allow-untested-firmware", err)
        self.assertEqual(self.fake.write_commands, [])

    def test_a_change_is_refused_and_says_why(self):
        for argv in (("input", "2", "gain", "20"), ("route", "loopback", "off"), ("brightness", "low"), ("mix", "A", "mute", "playback 1-2")):
            with self.subTest(argv):
                code, _, err = self.run_cli(*argv)
                self.assertEqual(code, 1)
                self.assertIn("firmware 9999", err)
                self.assertIn("only been tested with firmware 2452", err)
                self.assertIn("--allow-untested-firmware", err)
        self.assertEqual(self.fake.write_commands, [])

    def test_a_dry_run_still_shows_the_change(self):
        before = self.fake.peek(model.SETTING_GAIN)
        code, out, err = self.run_cli("-n", "input", "2", "gain", "20")
        self.assertEqual(code, 0)
        self.assertIn(f"Input 2: gain {before[1]} dB -> 20 dB", out)
        self.assertIn("Dry run: nothing was changed.", out)
        self.assertIn("firmware 9999 has not been tested", err)
        self.assertEqual(self.fake.write_commands, [])
        self.assertEqual(self.fake.peek(model.SETTING_GAIN), before)

    def test_the_override_allows_changes(self):
        code, _, err = self.run_cli("--allow-untested-firmware", "input", "2", "gain", "20")
        self.assertEqual(code, 0, err)
        self.assertIn("allowed because of --allow-untested-firmware", err)
        self.assertNotEqual(self.fake.write_commands, [])


class ClientTests(unittest.TestCase):
    def test_a_writable_client_refuses_to_start_on_untested_firmware(self):
        fake = FakeScarlett(firmware=UNTESTED)
        with self.assertRaises(UntestedFirmwareError):
            ScarlettClient(fake, allow_writes=True).start()
        self.assertEqual(fake.write_commands, [])

    def test_a_read_only_client_starts(self):
        fake = FakeScarlett(firmware=UNTESTED)
        client = ScarlettClient(fake)
        self.assertEqual(client.start(), UNTESTED)
        self.assertFalse(client.firmware_proven)

    def test_the_write_gate_itself_refuses_untested_firmware(self):
        # Starts on the proven firmware, then the version changes under it: only _command's own check is left.
        fake = FakeScarlett()
        client = ScarlettClient(fake, allow_writes=True)
        client.start()
        client.firmware = UNTESTED
        sent = len(client.sent)
        with self.assertRaises(UntestedFirmwareError):
            client.set_setting(model.SETTING_GAIN, 1, 20)
        self.assertEqual(fake.write_commands, [])
        self.assertEqual(len(client.sent), sent)

    def test_the_gate_also_covers_flash_and_restart(self):
        # Same as above, for the commands that erase, write flash or restart.
        fake = FakeScarlett()
        client = ScarlettClient(fake, allow_writes=True, allow_flash=True)
        client.start()
        client.firmware = UNTESTED
        for call in (lambda: client.erase_segment("App_Settings", sleep=lambda s: None),
                     lambda: client.write_firmware(b"synthetic placeholder"),
                     client.reboot):
            with self.assertRaises(UntestedFirmwareError):
                call()
        self.assertEqual(fake.write_commands, [])
        self.assertEqual((fake.erased, fake.rebooted), ([], False))

    def test_no_write_before_start(self):
        for firmware in (UNTESTED, min(model.PROVEN_FIRMWARE)):
            with self.subTest(firmware=firmware):
                fake = FakeScarlett(firmware=firmware)
                client = ScarlettClient(fake, allow_writes=True)
                with self.assertRaises(UntestedFirmwareError):
                    client._command(protocol.DATA_CMD, struct.pack("<I", 12))
                self.assertEqual(fake.write_commands, [])
                self.assertEqual(client.sent, [])

    def test_no_write_after_a_refused_start(self):
        fake = FakeScarlett(firmware=UNTESTED)
        client = ScarlettClient(fake, allow_writes=True)
        with self.assertRaises(UntestedFirmwareError):
            client.start()
        with self.assertRaises(UntestedFirmwareError):
            client._command(protocol.DATA_CMD, struct.pack("<I", 12))
        self.assertEqual(fake.write_commands, [])

    def test_the_proven_firmware_needs_no_override(self):
        fake = FakeScarlett()
        client = ScarlettClient(fake, allow_writes=True)
        self.assertIn(client.start(), model.PROVEN_FIRMWARE)
        self.assertTrue(client.firmware_proven)


if __name__ == "__main__":
    unittest.main()
