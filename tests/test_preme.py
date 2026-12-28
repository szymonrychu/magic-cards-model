"""PREME Oracle scenarios, one report per folder (tests/preme/README.md).

Only a former pass that stops passing blocks. A failure or a skip is reported.
"""

import json
import os
from collections import Counter

import pytest

from tests.preme.adapter import HERE, play, verdicts

PASSES = json.loads((HERE / "passes.json").read_text())


@pytest.mark.parametrize("folder", sorted(PASSES))
def test_a_former_pass_still_passes(folder):
    found = verdicts(folder)
    counts = Counter(verdict.split(":")[0] for verdict in found.values())
    lines = [f"### PREME {folder}: " + ", ".join(f"{n} {k}" for k, n in sorted(counts.items()))]
    lines += ["", *(f"- `{k}`: {v}" for k, v in found.items() if v != "pass"), ""]
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a") as out:
            out.write("\n".join(lines) + "\n")

    lost = {name: found.get(name, "gone") for name in PASSES[folder] if found.get(name) != "pass"}
    assert not lost, "\n".join(f"{name}: {verdict}" for name, verdict in lost.items())


@pytest.mark.parametrize(
    "step, verdict",
    [
        ({"special": {"card": "cub", "action": "plot"}}, "skip: step: special"),
        ({"expect": {"cub": {"visible_to": []}}}, "skip: expect.object: visible_to"),
        ({"pass": "alice", "choices": {"alice": {"may": True}}}, "skip: answer to a question"),
        ({"expect": {"cub": {"power": 3}}}, "fail: step 1: Mismatch: cub.power"),
    ],
)
def test_what_is_not_translated_is_skipped_and_never_a_pass(step, verdict):
    setup = {"alice": {"battlefield": [{"cub": "Bear Cub"}]}}
    assert play({"setup": setup, "steps": [step]}).startswith(verdict)
