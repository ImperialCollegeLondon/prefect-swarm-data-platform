"""The deploy tests' fixtures, from harness.py (where a site repository's conftest.py gets them
too: see docs/testing.md)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness import *  # noqa: E402,F403
