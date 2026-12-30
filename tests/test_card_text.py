"""The comparison of stored card text with Scryfall (scripts/card_text.py)."""

import json

import pytest
from scripts.card_text import PRINTINGS, changed_fields, compare, main

from magic_cards_model.support import card_support  # noqa: F401 - imports the engine in order


def printing(slug: str) -> dict:
    return json.loads((PRINTINGS / f"{slug}.json").read_text())


def differences(tmp_path, stored: dict, now: dict) -> tuple[list[str], dict]:
    """The fields reported for one stored printing, and what --write would store."""
    (tmp_path / "card.json").write_text(json.dumps(stored))
    stale, unmatched = compare(tmp_path, [now])
    assert unmatched == []
    if not stale:
        return [], stored
    [(_, old, new)] = stale
    return changed_fields(old, new), new


def test_only_changed_card_text_makes_a_printing_stale(tmp_path):
    stored = printing("lightning_bolt")
    assert differences(tmp_path, stored, stored | {"set": "another", "rarity": "rare"})[0] == []
    changed, new = differences(
        tmp_path, stored, stored | {"oracle_text": "Reworded.", "set": "another"}
    )
    assert changed == ["oracle_text"]
    assert new == stored | {"oracle_text": "Reworded."}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("name", "Lightning Bolts"),
        ("layout", "saga"),
        ("cmc", 2.0),
        ("colors", []),
        ("color_indicator", ["R"]),
        ("keywords", ["Storm"]),
    ],
)
def test_a_field_the_engine_reads_is_compared(tmp_path, field, value):
    stored = printing("lightning_bolt")
    changed, new = differences(tmp_path, stored, stored | {field: value})
    assert changed == [field]
    assert new == stored | {field: value}


def test_the_order_of_keywords_is_no_difference(tmp_path):
    stored = printing("lightning_bolt") | {"keywords": ["Flying", "Haste"]}
    assert differences(tmp_path, stored, stored | {"keywords": ["Haste", "Flying"]})[0] == []


def test_a_field_scryfall_removed_is_reported_and_removed(tmp_path):
    stored = printing("lightning_bolt") | {"power": "1"}
    changed, new = differences(tmp_path, stored, printing("lightning_bolt"))
    assert changed == ["power"]
    assert "power" not in new


def test_a_changed_face_count_takes_scryfalls_faces(tmp_path):
    stored = printing("lightning_bolt")
    faces = [{"name": "Front", "artist": "someone"}, {"name": "Back"}]
    changed, new = differences(tmp_path, stored, stored | {"card_faces": faces})
    assert changed == ["card_faces"]
    assert new["card_faces"] == [{"name": "Front"}, {"name": "Back"}]
    changed, new = differences(tmp_path, new, stored)
    assert changed == ["card_faces"]
    assert "card_faces" not in new


@pytest.mark.parametrize("write", [[], ["--write"]])
def test_a_printing_the_bulk_data_lacks_fails_the_run(tmp_path, capsys, write):
    bulk = tmp_path / "oracle-cards.json"
    bulk.write_text("[]")
    assert main(["--bulk", str(bulk), *write]) == 1
    assert "- Lightning Bolt\n" in capsys.readouterr().out
