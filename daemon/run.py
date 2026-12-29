#!/usr/bin/env python3
"""Entry point for running the EcoSync Linux Mint daemon."""

import sys
from pathlib import Path

DAEMON_DIR = Path(__file__).resolve().parent
if str(DAEMON_DIR) not in sys.path:
    sys.path.insert(0, str(DAEMON_DIR))

from ecosync.app import main

if __name__ == "__main__":
    main()
