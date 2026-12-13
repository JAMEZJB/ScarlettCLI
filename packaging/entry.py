# SPDX-License-Identifier: GPL-2.0-only
"""Entry point for the standalone downloads built by packaging/build.py."""

import sys

from scarlett_cli.cli import main

if __name__ == "__main__":
    sys.exit(main())
