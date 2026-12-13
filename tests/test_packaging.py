# SPDX-License-Identifier: GPL-2.0-only
"""The standalone downloads: libusb lookup inside a build, and that every file name agrees.

Nothing here builds, downloads, installs or runs anything; it reads the repo's own files.
"""
import re
import tempfile
import unittest
from pathlib import Path

from scarlett_cli import usb_transport

ROOT = Path(__file__).resolve().parent.parent
ASSETS = {
    "scarlettcli-macos-universal2.tar.gz",
    "ScarlettCLI-macOS.pkg",
    "scarlettcli-linux-x86_64.tar.gz",
    "scarlettcli-linux-amd64.deb",
    "scarlettcli-windows-x64.zip",
    "ScarlettCLI-Windows-x64-setup.exe",
}


class BundledLibusbTests(unittest.TestCase):
    def test_finds_the_library_in_the_libusb_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / usb_transport.BUNDLED_LIBUSB_DIR
            folder.mkdir()
            (folder / "libusb-1.0.so.0").write_bytes(b"synthetic placeholder library")
            self.assertEqual(usb_transport.bundled_libusb(tmp), str(folder / "libusb-1.0.so.0"))

    def test_nothing_bundled_means_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(usb_transport.bundled_libusb(tmp))
            (Path(tmp) / usb_transport.BUNDLED_LIBUSB_DIR).mkdir()
            self.assertIsNone(usb_transport.bundled_libusb(tmp))

    def test_running_from_source_never_looks_for_a_bundle(self):
        self.assertIsNone(usb_transport.bundled_libusb())


class AssetNameTests(unittest.TestCase):
    """install.sh and install.ps1 download by exact name from the latest release, so the names must agree."""

    def read(self, name):
        return (ROOT / name).read_text(encoding="utf-8")

    def test_the_release_workflow_publishes_every_download(self):
        workflow = self.read(".github/workflows/release.yml")
        for asset in ASSETS:
            self.assertIn(asset, workflow)

    def test_the_install_scripts_ask_for_published_names(self):
        sh = set(re.findall(r'ASSET="([^"]+)"', self.read("install.sh")))
        ps = set(re.findall(r"\$Asset = '([^']+)'", self.read("install.ps1")))
        self.assertEqual(sh, {"scarlettcli-macos-universal2.tar.gz", "scarlettcli-linux-x86_64.tar.gz"})
        self.assertEqual(ps, {"scarlettcli-windows-x64.zip"})
        self.assertLessEqual(sh | ps, ASSETS)

    def test_the_build_script_makes_those_names(self):
        build = self.read("packaging/build.py")
        for fragment in ('"ScarlettCLI-macOS.pkg"', '-linux-amd64.deb"', "ScarlettCLI-Windows-x64-setup"):
            self.assertIn(fragment, build)
        self.assertIn("OutputBaseFilename=ScarlettCLI-Windows-x64-setup", self.read("packaging/windows/scarlettcli.iss"))

    def test_the_install_scripts_check_the_checksum_before_unpacking(self):
        sh = self.read("install.sh")
        self.assertLess(sh.index("checksum mismatch"), sh.index("tar -xzf"))
        ps = self.read("install.ps1")
        self.assertLess(ps.index("Checksum mismatch"), ps.index("Expand-Archive"))


if __name__ == "__main__":
    unittest.main()
