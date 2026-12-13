# SPDX-License-Identifier: GPL-2.0-only
"""Tests for Scarlett CLI. Headless: no USB, no device, no window, no sound."""

import os

# Belt and braces: the real USB transport refuses to open while this is set.
os.environ["SCARLETT_CLI_NO_USB"] = "1"
