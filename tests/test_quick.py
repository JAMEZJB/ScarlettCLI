# SPDX-License-Identifier: GPL-2.0-only
"""`scarlettcli quick`: the command launchers such as Vorssaint run."""

import os
import unittest
from pathlib import Path

from scarlett_cli import cli

from . import fc2_fixture
from .test_presets import Sandbox

SCRIPTS = Path(__file__).resolve().parent.parent / "integrations" / "vorssaint"


class QuickChoiceTests(unittest.TestCase):
    def test_half_typed_choices_choose_nothing(self):
        names = ["Synthetic", "Synthetic + PC"]
        self.assertEqual(cli._quick_choice("2", names), "Synthetic + PC")
        self.assertEqual(cli._quick_choice("synthetic + pc", names), "Synthetic + PC")
        # "Synthetic" is also how "Synthetic + PC" starts: it could be half typed.
        for choice in ("Synthetic", "Synth", "Synthetic +", "3", "0", "02", "-1", "x"):
            with self.subTest(choice):
                self.assertIsNone(cli._quick_choice(choice, names))

    def test_numbers_that_could_grow_choose_nothing(self):
        names = [f"synthetic {n:02d}" for n in range(1, 13)]  # 12 presets
        self.assertIsNone(cli._quick_choice("1", names))  # could be the start of 10, 11 or 12
        self.assertEqual(cli._quick_choice("2", names), "synthetic 02")
        self.assertEqual(cli._quick_choice("12", names), "synthetic 12")


class QuickCommandTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.write_preset("Synthetic")
        view = fc2_fixture.default_view()
        view[(0, 4)] = (0, False)
        view[(0, 5)] = (0, False)
        self.write_preset("Synthetic + PC", view=view)
        self.assertEqual(self.run_cli("load", "Synthetic", "--yes")[0], 0)
        self.before = len(self.fake.write_commands)

    def writes(self):
        return len(self.fake.write_commands) - self.before

    def test_list_marks_the_one_that_is_on_and_changes_nothing(self):
        for argv in (("quick",), ("quick", "list"), ("quick", ""), ("quick", "Synthetic"), ("quick", "Synth")):
            with self.subTest(argv):
                code, out, err = self.run_cli(*argv)
                self.assertEqual((code, err), (0, ""))
                self.assertIn("1  Synthetic   <- on now", out)
                self.assertIn("2  Synthetic + PC\n", out)
        self.assertIn("Nothing changed: 'Synth' is not one preset for certain", self.run_cli("quick", "Synth")[1])
        self.assertEqual(self.writes(), 0)
        self.assertEqual(self.questions, [])

    def test_a_number_loads_without_asking(self):
        code, out, err = self.run_cli("quick", "2")
        self.assertEqual((code, err), (0, ""))
        self.assertTrue(out.startswith("Switched to Synthetic + PC\n"), out)
        self.assertEqual(self.fake.mix[0][4], 8192)
        self.assertEqual(self.questions, [])  # louder, but choosing it was the yes
        self.assertEqual(self.run_cli("quick", "2")[1], "Already on Synthetic + PC\n")
        self.assertIn("2  Synthetic + PC   <- on now", self.run_cli("quick")[1])
        self.assertEqual(self.run_cli("undo", "--yes")[0], 0)
        self.assertEqual(self.fake.mix[0][4], 0)

    def test_two_names_switch_between_them(self):
        self.assertEqual(self.run_cli("quick", "Synthetic", "Synthetic + PC")[1].splitlines()[0],
                         "Switched to Synthetic + PC")
        self.assertEqual(self.fake.mix[0][4], 8192)
        self.assertEqual(self.run_cli("quick", "Synthetic", "Synthetic + PC")[1].splitlines()[0],
                         "Switched to Synthetic")
        self.assertEqual(self.fake.mix[0][4], 0)
        self.assertEqual(self.questions, [])

    def test_trouble_is_said_and_nothing_sent(self):
        code, out, err = self.run_cli("quick", "2", fc2_running=True)
        self.assertEqual(code, 1)
        self.assertIn("Focusrite Control 2 is open", err)
        self.assertEqual(self.run_cli("quick", "Synthetic", "Nope")[0], 1)
        self.assertEqual(self.run_cli("quick", "a", "b", "c")[0], 1)
        self.assertEqual(self.writes(), 0)

    def test_dry_run_says_what_it_would_do(self):
        code, out, _ = self.run_cli("--dry-run", "quick", "2")
        self.assertEqual(code, 0)
        self.assertIn("Dry run: nothing was changed.", out)
        self.assertEqual(self.writes(), 0)


class VorssaintScriptTests(unittest.TestCase):
    """The script is only read here: tests never start the tool or post a notification."""

    def test_script_switches_on_its_own_and_only_lists_otherwise(self):
        self.assertEqual(sorted(p.name for p in SCRIPTS.iterdir() if not p.name.startswith(".")), ["scarlett"])
        path = SCRIPTS / "scarlett"
        if os.name != "nt":  # Windows file systems have no executable bit; git keeps it for the others
            self.assertTrue(path.stat().st_mode & 0o111)
        text = path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("#!/bin/sh\n"))
        # Typed text after the name runs while typing pauses, so it must reach only the read-only list.
        typed = text.index('if [ -n "${1:-}" ]')
        self.assertLess(typed, text.index('quick list'))
        self.assertLess(text.index("exit 0", typed), text.index('quick "$FIRST" "$SECOND"'))


if __name__ == "__main__":
    unittest.main()
