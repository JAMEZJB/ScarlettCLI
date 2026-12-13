# SPDX-License-Identifier: GPL-2.0-only
"""Where files live. Nothing is ever written next to the program itself."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from . import model


def data_dir() -> Path:
    """This tool's own folder for saved presets and automatic backups."""
    override = os.environ.get("SCARLETT_CLI_HOME")
    if override:
        return Path(override)
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Scarlett CLI"
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", str(Path.home()))) / "Scarlett CLI"
    return Path(os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")) / "scarlett-cli"


def presets_dir() -> Path:
    return data_dir() / "presets"


def backups_dir() -> Path:
    return data_dir() / "backups"


def fc2_presets_dir() -> Path | None:
    """Focusrite Control 2's preset folder for this model, if we know where it is."""
    override = os.environ.get("SCARLETT_CLI_FC2_PRESETS")
    if override:
        return Path(override)
    product = f"0x{model.PRODUCT_ID:04X}"
    tail = Path("Focusrite") / "Focusrite Control 2" / "Presets" / product
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / tail
    if sys.platform == "win32":
        # Not checked on a real Windows install yet: the same layout as on macOS, under each of the
        # places Windows programs keep their data. The first one that exists is used.
        candidates = [
            Path(os.environ[name]) / tail for name in ("APPDATA", "LOCALAPPDATA", "PROGRAMDATA") if os.environ.get(name)
        ] or [Path.home() / "AppData" / "Roaming" / tail]
        for folder in candidates:
            if folder.is_dir():
                return folder
        return candidates[0]
    return None  # there is no Focusrite Control 2 for Linux
