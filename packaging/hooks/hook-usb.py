# SPDX-License-Identifier: GPL-2.0-only
# Replaces PyInstaller's own pyusb hook, which searches the build machine for a libusb (and enumerates its USB
# devices to do so) and bundles whatever it finds. packaging/build.py bundles exactly one libusb itself.
hiddenimports = ["glob"]
