# SPDX-License-Identifier: GPL-2.0-only
import struct
import unittest

from scarlett_cli import model, protocol


class FramingTests(unittest.TestCase):
    def test_request_layout(self):
        packet = protocol.build_request(protocol.GET_DATA, 7, struct.pack("<II", 0x5E, 2))
        self.assertEqual(len(packet), 24)
        cmd, size, seq, error, pad = struct.unpack_from("<IHHII", packet)
        self.assertEqual((cmd, size, seq, error, pad), (0x00800000, 8, 7, 0, 0))
        self.assertEqual(protocol.parse_request(packet), (protocol.GET_DATA, 7, struct.pack("<II", 0x5E, 2)))

    def test_response_round_trip(self):
        raw = protocol.build_response(protocol.GET_SYNC, 9, b"\x01\x00\x00\x00")
        self.assertEqual(protocol.parse_response(raw, protocol.GET_SYNC, 9, 4), b"\x01\x00\x00\x00")

    def test_init_reply_may_carry_seq_zero(self):
        raw = protocol.build_response(protocol.INIT_1, 0)
        self.assertEqual(protocol.parse_response(raw, protocol.INIT_1, 1, 0), b"")

    def test_seq_zero_only_excused_for_seq_one(self):
        raw = protocol.build_response(protocol.GET_SYNC, 0, bytes(4))
        with self.assertRaises(protocol.ProtocolError):
            protocol.parse_response(raw, protocol.GET_SYNC, 5, 4)

    def test_bad_replies_are_rejected(self):
        good = protocol.build_response(protocol.GET_SYNC, 3, bytes(4))
        cases = {
            "wrong command": protocol.build_response(protocol.GET_MUX, 3, bytes(4)),
            "wrong seq": protocol.build_response(protocol.GET_SYNC, 4, bytes(4)),
            "device error": protocol.build_response(protocol.GET_SYNC, 3, bytes(4), error=2),
            "short": good[:-1],
            "long": good + b"\x00",
            "size field": good[:4] + struct.pack("<H", 3) + good[6:],
            "pad set": good[:12] + struct.pack("<I", 1) + good[16:],
        }
        for name, raw in cases.items():
            with self.subTest(name), self.assertRaises(protocol.ProtocolError):
                protocol.parse_response(raw, protocol.GET_SYNC, 3, 4)

    def test_notification_decoding(self):
        self.assertEqual(protocol.decode_notification(struct.pack("<II", 0x80000001, 0)), 0x80000001)
        self.assertIsNone(protocol.decode_notification(b"\x01\x00\x00\x00"))

    def test_flash_commands_are_kept_apart(self):
        # Reboot, erase and write live in their own list, which the client only sends when opened for
        # flash work; reading a segment back is never used.
        self.assertEqual(protocol.FLASH_COMMANDS, {0x00000003, 0x00004002, 0x00004004})
        self.assertNotIn(0x00004005, protocol.ALLOWED_COMMANDS)
        self.assertFalse(protocol.READ_COMMANDS & protocol.WRITE_COMMANDS)
        self.assertFalse(protocol.FLASH_COMMANDS & (protocol.READ_COMMANDS | protocol.WRITE_COMMANDS))


class ModelTests(unittest.TestCase):
    def test_port_names(self):
        self.assertEqual(model.source_name(0x000), "Off")
        self.assertEqual(model.source_name(0x083), "Analogue 4")
        self.assertEqual(model.source_name(0x300), "Mix A L")
        self.assertEqual(model.source_name(0x305), "Mix C R")
        self.assertEqual(model.source_name(0x306), "DSP 1")
        self.assertEqual(model.source_name(0x605), "Playback 6")
        self.assertEqual(model.dest_name(0x080), "Output 1")
        self.assertEqual(model.dest_name(0x084), "Headphone L")
        self.assertEqual(model.dest_name(0x309), "Mixer Input 10")
        self.assertEqual(model.dest_name(0x30B), "DSP Input 2")
        self.assertEqual(model.dest_name(0x603), "Record 4")
        self.assertEqual(model.dest_name(0x604), "Loopback 1")

    def test_names_round_trip(self):
        for port in model.all_source_ids():
            self.assertEqual(model.source_id(model.source_name(port)), port)
        for port in model.all_dest_ids():
            self.assertEqual(model.dest_id(model.dest_name(port)), port)
        self.assertEqual(len(model.all_dest_ids()), model.NUM_MUX_DESTS)
        with self.assertRaises(ValueError):
            model.source_id("Analogue 9")

    def test_mux_entry(self):
        entry = model.encode_mux_entry(0x084, 0x300)
        self.assertEqual(entry, 0x300084)
        self.assertEqual(model.decode_mux_entry(entry), (0x084, 0x300))

    def test_mixer_levels_match_the_driver_table(self):
        # Spot values from scarlett2_mixer_values[] in the Linux driver.
        self.assertEqual(model.mix_db_to_raw(0.0), 8192)
        self.assertEqual(model.mix_db_to_raw(12.0), 32612)
        self.assertEqual(model.mix_db_to_raw(-6.0), 4105)
        self.assertEqual(model.mix_db_to_raw(0.5), 8677)
        self.assertEqual(model.mix_db_to_raw(-128.0), 0)
        self.assertEqual(model.mix_db_to_raw(float("-inf")), 0)
        self.assertAlmostEqual(model.mix_raw_to_db(8192), 0.0)
        self.assertEqual(model.mix_raw_to_db(0), float("-inf"))
        with self.assertRaises(ValueError):
            model.mix_db_to_raw(12.5)

    def test_muteable_decoding(self):
        self.assertEqual([model.decode_muteable(v) for v in (0, 1, 2, 3)], [0, 1, 1, 0])


if __name__ == "__main__":
    unittest.main()
