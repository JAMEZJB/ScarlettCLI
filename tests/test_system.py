# SPDX-License-Identifier: GPL-2.0-only
"""The parts that differ between macOS, Windows and Linux, tested by faking the system."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scarlett_cli import cli, model, paths, system, usb_transport

from .test_presets import Sandbox


class WhichSystemTests(unittest.TestCase):
    def test_kind(self):
        self.assertEqual([system.kind(n) for n in ("darwin", "win32", "linux", "freebsd14")],
                         ["mac", "windows", "linux", "linux"])
        self.assertIn(system.kind(), ("mac", "windows", "linux"))


class AppRunningTests(unittest.TestCase):
    def test_mac_asks_pgrep(self):
        asked = []

        def run(argv, timeout=5):
            asked.append(argv)
            return 0, ""

        self.assertTrue(system.fc2_is_running("darwin", run))
        self.assertEqual(asked[0][-1], "Focusrite Control 2")
        self.assertFalse(system.fc2_is_running("darwin", lambda argv, timeout=5: (1, "")))
        self.assertFalse(system.fc2_is_running("darwin", lambda argv, timeout=5: None))  # pgrep missing

    def test_windows_reads_the_task_list(self):
        running = '"Focusrite Control 2.exe","4242","Console","1","88,120 K"\r\n'
        nothing = "INFO: No tasks are running which match the specified criteria.\r\n"
        asked = []

        def run(argv, timeout=5):
            asked.append(argv)
            return 0, running

        self.assertTrue(system.fc2_is_running("win32", run))
        self.assertTrue(asked[0][0].lower().endswith("tasklist.exe"))
        self.assertIn("IMAGENAME eq Focusrite Control 2.exe", asked[0])
        self.assertFalse(system.fc2_is_running("win32", lambda argv, timeout=5: (0, nothing)))
        self.assertFalse(system.fc2_is_running("win32", lambda argv, timeout=5: None))

    def test_linux_has_no_app_and_runs_nothing(self):
        def run(argv, timeout=5):
            raise AssertionError("nothing should be run on Linux")

        self.assertFalse(system.fc2_is_running("linux", run))

    def test_the_real_check_on_this_computer_does_not_crash(self):
        self.assertIn(system.fc2_is_running(), (True, False))


class LinuxKernelDriverTests(unittest.TestCase):
    def make_proc(self, cards: dict[int, str], hwdep: str | None) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for number, usbid in cards.items():
            (root / f"card{number}").mkdir()
            (root / f"card{number}" / "usbid").write_text(usbid + "\n", encoding="ascii")
        if hwdep is not None:
            (root / "hwdep").write_text(hwdep, encoding="ascii")
        return root

    def test_driver_active_on_our_card(self):
        root = self.make_proc({0: "8086:0001", 2: "1235:821a"}, "00-00: synthetic other\n02-00: Focusrite Control\n")
        self.assertEqual(system.linux_kernel_mixer_cards(root), [2])

    def test_driver_switched_off_or_on_another_device(self):
        # Our card is there but has no Focusrite hwdep: the driver is off for it (device_setup=4).
        self.assertEqual(system.linux_kernel_mixer_cards(self.make_proc({1: "1235:821a"}, "")), [])
        # A different Focusrite model has the driver; ours is not plugged in.
        root = self.make_proc({1: "1235:8219"}, "01-00: Focusrite Control\n")
        self.assertEqual(system.linux_kernel_mixer_cards(root), [])
        self.assertEqual(system.linux_kernel_mixer_cards(self.make_proc({1: "1235:821a"}, None)), [])
        self.assertEqual(system.linux_kernel_mixer_cards(Path("/nonexistent/synthetic/placeholder")), [])

    def test_only_linux_looks(self):
        self.assertEqual(system.kernel_mixer_cards("darwin"), [])
        self.assertEqual(system.kernel_mixer_cards("win32"), [])

    def test_the_setup_lines_name_this_device(self):
        self.assertIn("vid=0x1235 pid=0x821a device_setup=4", system.LINUX_MODPROBE_LINE)
        self.assertIn('ATTR{idVendor}=="1235", ATTR{idProduct}=="821a", TAG+="uaccess"', system.LINUX_UDEV_RULE)
        packaging = Path(__file__).resolve().parent.parent / "packaging" / "linux"
        self.assertIn(system.LINUX_MODPROBE_LINE, (packaging / "scarlett-cli.conf").read_text(encoding="utf-8"))
        self.assertIn(system.LINUX_UDEV_RULE, (packaging / "60-scarlett-cli.rules").read_text(encoding="utf-8"))


class LinuxGuardTests(Sandbox):
    def test_nothing_is_sent_while_the_kernel_driver_has_the_device(self):
        for argv in (("show",), ("mix", "A", "mute", "playback 1"), ("input", "2", "gain", "20"), ("meters",)):
            with self.subTest(argv):
                code, _, err = self.run_cli(*argv, kernel_cards=[1])
                self.assertEqual(code, 1)
                self.assertIn("Linux's own mixer driver is using the Scarlett", err)
                self.assertIn(system.LINUX_MODPROBE_LINE, err)
        self.assertEqual(self.fake.commands, [])  # not even the opening handshake


class FailureWordsTests(unittest.TestCase):
    def test_each_system_gets_its_own_advice(self):
        text = "synthetic placeholder error"
        self.assertIn("WinUSB", system.open_failure_help(None, text, "win32"))
        self.assertIn("scarlettcli doctor", system.open_failure_help(None, text, "win32"))
        self.assertIn(system.LINUX_UDEV_RULE, system.open_failure_help(13, text, "linux"))
        self.assertIn("another program or driver", system.open_failure_help(16, text, "linux"))
        self.assertIn("scarlettcli doctor", system.open_failure_help(5, text, "linux"))
        self.assertIn("quit Focusrite Control 2", system.open_failure_help(13, text, "darwin"))
        for name in ("darwin", "win32", "linux"):
            self.assertIn(text, system.open_failure_help(13, text, name))
        self.assertIn("brew install libusb", system.libusb_help("darwin"))
        self.assertIn("requirements-windows.txt", system.libusb_help("win32"))
        self.assertIn("apt install libusb-1.0-0", system.libusb_help("linux"))

    def test_libusb_can_be_pointed_at(self):
        with mock.patch.dict(os.environ, {"SCARLETT_CLI_LIBUSB": "/synthetic/placeholder/libusb-1.0.so"}):
            self.assertEqual(usb_transport.find_libusb("usb-1.0"), "/synthetic/placeholder/libusb-1.0.so")

    def test_the_real_usb_layer_stays_shut_in_tests(self):
        with self.assertRaises(usb_transport.UsbError):
            usb_transport.UsbTransport.open()


class WhereFilesLiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.clean = {k: v for k, v in os.environ.items()
                      if k not in ("SCARLETT_CLI_HOME", "SCARLETT_CLI_FC2_PRESETS", "APPDATA", "LOCALAPPDATA",
                                   "PROGRAMDATA", "XDG_DATA_HOME")}

    def on(self, platform_name, **env):
        patches = [mock.patch.object(sys, "platform", platform_name),
                   mock.patch.dict(os.environ, {**self.clean, **{k: str(v) for k, v in env.items()}}, clear=True)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_windows(self):
        roaming, local = self.root / "Roaming", self.root / "Local"
        self.on("win32", APPDATA=roaming, LOCALAPPDATA=local)
        tail = Path("Focusrite") / "Focusrite Control 2" / "Presets" / "0x821A"
        self.assertEqual(paths.data_dir(), roaming / "Scarlett CLI")
        self.assertEqual(paths.fc2_presets_dir(), roaming / tail)  # nothing exists yet: the first place to look
        (local / tail).mkdir(parents=True)
        self.assertEqual(paths.fc2_presets_dir(), local / tail)  # the one that exists wins

    def test_linux(self):
        self.on("linux", XDG_DATA_HOME=self.root / "data")
        self.assertEqual(paths.data_dir(), self.root / "data" / "scarlett-cli")
        self.assertEqual(paths.backups_dir(), self.root / "data" / "scarlett-cli" / "backups")
        self.assertIsNone(paths.fc2_presets_dir())

    def test_linux_default_and_overrides(self):
        self.on("linux")
        self.assertEqual(paths.data_dir(), Path.home() / ".local" / "share" / "scarlett-cli")
        self.on("linux", SCARLETT_CLI_HOME=self.root / "mine", SCARLETT_CLI_FC2_PRESETS=self.root / "theirs")
        self.assertEqual(paths.presets_dir(), self.root / "mine" / "presets")
        self.assertEqual(paths.fc2_presets_dir(), self.root / "theirs")

    def test_mac(self):
        self.on("darwin")
        self.assertEqual(paths.data_dir(), Path.home() / "Library" / "Application Support" / "Scarlett CLI")
        self.assertEqual(paths.fc2_presets_dir().name, f"0x{model.PRODUCT_ID:04X}")


class PresetNameTests(Sandbox):
    def test_names_every_system_accepts(self):
        for bad in ("CON", "nul.txt", "com1", "a<b", "what?", "pipe|d", "star*", 'quo"te', "trailing.", "a/b",
                    "a\\b", "c:d", "  ", ".."):
            with self.subTest(bad):
                code, _, err = self.run_cli("save", bad)
                self.assertEqual(code, 1)
                self.assertIn("not a usable preset name", err)
        self.assertEqual(self.fake.commands, [])
        for good in ("Desk + PC", "synthetic.v2", "console", "Übung 1"):
            with self.subTest(good):
                self.assertEqual(self.run_cli("save", good)[0], 0)
                self.assertTrue((self.home / "presets" / f"{good}.json").is_file())
        self.assertIn("Übung 1", self.run_cli("presets")[1])


class DoctorTests(Sandbox):
    def test_doctor_runs_anywhere_and_sends_nothing(self):
        code, out, err = self.run_cli("doctor")
        self.assertEqual((code, err), (0, ""))
        self.assertIn(f"Scarlett CLI {cli.__version__}", out)
        self.assertIn("USB: switched off", out)
        self.assertIn(str(self.home), out)
        self.assertEqual(self.fake.commands, [])

    def report(self, platform_name, **kwargs):
        return "\n".join(system.doctor_lines(
            "9.9.9", kwargs.pop("presets", None), Path("synthetic-data"), lambda name: None,
            platform_name=platform_name, usb_lines=lambda find: ["USB: synthetic placeholder"], **kwargs))

    def test_linux_report(self):
        text = self.report("linux", kernel_cards=lambda: [2])
        self.assertIn("Kernel mixer driver: ACTIVE on sound card 2", text)
        self.assertIn(system.LINUX_MODPROBE_LINE, text)
        self.assertIn(system.LINUX_UDEV_RULE, text)
        self.assertIn("NOT yet tested on a real Scarlett", text)
        self.assertIn("not active for this device", self.report("linux", kernel_cards=lambda: []))

    def test_windows_report(self):
        text = self.report("win32", fc2_running=lambda: True, presets=Path("synthetic-presets"),
                           windows_drivers=lambda: ["VID_1235&PID_821A&MI_03 | driver: WINUSB | synthetic | OK"])
        self.assertIn("Focusrite Control 2: OPEN", text)
        self.assertIn("synthetic-presets (not found)", text)
        self.assertIn("driver: WINUSB", text)
        self.assertIn("NOT yet tested on a real Scarlett", text)

    def test_mac_report(self):
        text = self.report("darwin", fc2_running=lambda: False)
        self.assertIn("tested on a real Scarlett", text)
        self.assertNotIn("NOT yet tested", text)
        self.assertIn("Focusrite Control 2: not running", text)

    def test_windows_driver_listing_is_read_from_powershell(self):
        asked = []

        def run(argv, timeout=5):
            asked.append(argv)
            return 0, "VID_1235&PID_821A | driver: usbccgp | synthetic | OK\r\n\r\n"

        self.assertEqual(system._windows_driver_lines(run), ["VID_1235&PID_821A | driver: usbccgp | synthetic | OK"])
        self.assertIn("USB\\VID_1235&PID_821A*", asked[0][-1])
        self.assertIn("plugged in", system._windows_driver_lines(lambda argv, timeout=5: (0, ""))[0])
        self.assertIn("could not ask", system._windows_driver_lines(lambda argv, timeout=5: None)[0])


if __name__ == "__main__":
    unittest.main()
