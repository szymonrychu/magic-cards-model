"""The card support audit (scripts/card_audit.py, docs/card-audit.md)."""

import subprocess
import sys

from scripts.card import deck_names
from scripts.card_audit import BASELINE, LISTED, ROOT, in_child, judge, run_tests

from magic_cards_model.support import card_support  # noqa: F401 - imports the engine in order
from tests.cards import pool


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


def test_every_baseline_card_is_listed():
    assert set(deck_names(BASELINE.read_text())) <= set(deck_names(LISTED.read_text()))


def test_a_test_that_only_reads_a_built_board_plays_no_game():
    data = pool()["Witch Enchanter"].model_dump(mode="json", by_alias=True)
    path = "tests/scenarios/test_mdfc_mana_source_face.py"
    state, result = in_child(run_tests, data, [path], seconds=300)
    assert state == "ok"
    parses = f"{path}::test_witch_enchanters_creature_face_parses_no_mana_ability"
    taps = f"{path}::test_witch_blessed_meadow_the_land_face_auto_taps_for_white"
    assert parses in result["passed"] - result["played"]
    assert taps in result["passed"] & result["played"]
