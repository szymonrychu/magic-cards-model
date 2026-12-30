"""scripts/card_abilities.py: each printed ability disabled on its own."""

import pytest
from scripts.card_abilities import copy, mutate, units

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


def disabled(name):
    """The printing's data, and its units by kind and text."""
    card = pool()[name]
    data = card.model_dump(mode="json", by_alias=True)
    return data, {(u["kind"], u["text"]): u for u in units(card, data)}


def test_a_keyword_is_taken_off_the_text_and_the_keyword_list():
    data, found = disabled("Serra Angel")
    mutant = mutate(data, found["keyword", "Flying"])
    assert mutant["oracle_text"].startswith("Vigilance (")
    assert mutant["keywords"] == ["Vigilance"]


def test_a_static_line_is_dropped():
    data, found = disabled("Blood Moon")
    [unit] = found.values()
    assert unit["kind"] == "static"
    assert mutate(data, unit)["oracle_text"] == ""


def test_a_mode_is_replaced_and_the_others_stay():
    data, found = disabled("Thraben Charm")
    assert [kind for kind, _ in found] == ["mode"] * 3
    mutated = mutate(data, next(iter(found.values())))["oracle_text"].split("\n")
    assert mutated[1] == "• You gain 0 life."
    assert mutated[2:] == data["oracle_text"].split("\n")[2:]


def test_a_vanilla_creature_has_no_unit():
    data, found = disabled("Grizzly Bears")
    assert not found
    unchanged = copy(data)
    assert unchanged.pop("id") != data.pop("id")
    assert unchanged == data


@pytest.mark.parametrize(
    ("name", "types", "left"),
    [
        ("Forest", ["Forest"], "Basic Land"),
        ("Steam Vents", ["Island", "Mountain"], "Land — Mountain"),
        ("Dryad Arbor", ["Forest"], "Land Creature — Dryad"),
    ],
)
def test_each_basic_land_type_is_an_ability(name, types, left):
    data, found = disabled(name)
    intrinsic = [u for (kind, _), u in found.items() if kind == "intrinsic"]
    assert [u["subtype"] for u in intrinsic] == types
    assert mutate(data, intrinsic[0])["type_line"] == left
