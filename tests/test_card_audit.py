"""The card support audit (scripts/card_audit.py, docs/card-audit.md)."""

import subprocess
import sys

from scripts.card_audit import ROOT, judge

from magic_cards_model.support import card_support  # noqa: F401 - imports the engine in order


def test_a_baseline_card_that_is_no_longer_a_turns_the_report_red():
    rows = [
        {"name": "Fell", "class": "B", "formats": True, "why": ["no test needs: flying"]},
        {"name": "Old", "class": "C", "formats": False, "why": ["unread"]},
        {"name": "New", "class": "A", "formats": True, "why": []},
    ]
    report, red = judge(rows, {"Fell", "Old"})
    assert red
    assert "Fell back from A (1):** Fell" in report
    assert "Now A, not in the baseline (1): New" in report
    assert not judge(rows, {"Old"})[1]  # older formats only: reported, not required


def test_the_command_classifies_listed_cards():
    run = subprocess.run(
        [sys.executable, "scripts/card_audit.py", "Veil of Summer", "Not A Card", "--workers", "1"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert "A Veil of Summer" in run.stdout
    assert "D Not A Card" in run.stdout
