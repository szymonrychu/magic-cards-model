"""scripts/card_abilities.py: each printed ability disabled on its own."""

from scripts.card_abilities import mutate, units

from magic_cards_model.support import card_support  # noqa: F401 - imports the engine in order
from tests.cards import pool


def test_every_printed_ability_is_disabled_on_its_own():
    card = pool()["Wrenn and Six"]
    data = card.model_dump(mode="json", by_alias=True)
    found = units(card, data)
    assert [u["kind"] for u in found] == ["activated"] * 3
    mutated = mutate(data, found[0])["oracle_text"].split("\n")
    assert mutated[0] == "+1: You gain 0 life."
    assert mutated[1:] == data["oracle_text"].split("\n")[1:]
