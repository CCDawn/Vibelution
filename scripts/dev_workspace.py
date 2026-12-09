#!/usr/bin/env python3
"""Portable entry for the two-machine development documents workspace."""

import sys
from pathlib import Path

# The portable installation also carries the existing windowless Git helper.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from development_workspace.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
