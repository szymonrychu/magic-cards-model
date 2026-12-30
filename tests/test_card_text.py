"""The nightly comparison of stored card text with Scryfall (scripts/card_text.py)."""

import json

from scripts.card_text import PRINTINGS, stale

from magic_cards_model.support import card_support  # noqa: F401 - imports the engine in order


def test_only_changed_card_text_makes_a_printing_stale(tmp_path):
    stored = json.loads((PRINTINGS / "lightning_bolt.json").read_text())
    (tmp_path / "lightning_bolt.json").write_text(json.dumps(stored))
    assert stale(tmp_path, [stored | {"set": "another", "rarity": "rare"}]) == []
    [(_, old, new)] = stale(tmp_path, [stored | {"oracle_text": "Reworded.", "set": "another"}])
    assert new == old | {"oracle_text": "Reworded."}
