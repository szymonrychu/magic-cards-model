#!/usr/bin/env python
"""Regenerate the dispatch fingerprint, failing if anything but an addition changed."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.dispatch_fingerprint import BASELINE_PATH, main  # noqa: E402
from tests.test_dispatch_fingerprint import _diff  # noqa: E402

before = json.loads(BASELINE_PATH.read_text())
main(["--write"])
changed = [
    line
    for line in _diff(before, json.loads(BASELINE_PATH.read_text()))
    if "'<missing from baseline>' -> " not in line
]
if changed:
    print("\n".join(changed))
    raise SystemExit(1)
