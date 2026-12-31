"""A trailing "if its <stat> ..." / "if it has <stat> ..." after an instruction
that targets an object is about that target, checked as the spell or ability
resolves (CR 608.2c), and restricts no target (CR 115.1, CR 601.2c).

Few real printings word it on every verb, so the wording is put to the public
parsers and the resulting effect is run on real cards' objects.
"""

import pytest

from magic_cards_model.machines import Step
from magic_cards_model.machines.effects import (
    activated_effect_for,
    effect_for,
    trigger_effect_for,
)
from magic_cards_model.machines.effects.removal import (
    _parse_destroy_or_exile_if_mana_value_clause,
)
from magic_cards_model.models import Zone
from tests.scenarios.harness import Scenario


@pytest.mark.parametrize("verb", ["Destroy", "Exile", "Tap"])
@pytest.mark.parametrize(
    "condition",
    [
        "its toughness is 2 or less",
        "its power is 4 or greater",
        "it has mana value 2 or less",
        "its mana value is X or less",
    ],
)
@pytest.mark.parametrize("tail", ["", " Draw a card."])
def test_every_parser_reads_the_wording(verb, condition, tail):
    text = f"{verb} target creature if {condition}.{tail}"
    assert effect_for("Probe", text) is not None
    assert activated_effect_for("Probe", 0, text) is not None
    assert trigger_effect_for("Probe", None, text) is not None


def test_an_unread_comparison_is_not_gated_on_the_source():
    text = "Destroy target creature if its power is greater than your life total."
    assert activated_effect_for("Probe", 0, text) is None


@pytest.mark.parametrize(
    ("condition", "destroyed"),
    [
        ("its toughness is 2 or less", True),
        ("its toughness is 3 or greater", False),
        ("it has mana value 1", True),
    ],
)
def test_the_target_is_judged_not_the_source(condition, destroyed):
    """Elvish Mystic (1/1, mana value 1) is the target; the spell that carries
    the instruction (Fatal Push's card) has no toughness at all."""
    scenario = (
        Scenario()
        .player("alice", hand=["Fatal Push"], battlefield=["Swamp"])
        .player("bob", battlefield=["Elvish Mystic"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    mystic = scenario.creature("Elvish Mystic", "bob")
    (swamp,) = scenario.untapped_sources("Swamp")
    scenario.cast_onto_stack("Fatal Push", swamp, targets=[mystic])

    effect = effect_for("Probe", f"Destroy target creature if {condition}.")
    assert effect is not None
    effect(scenario.game, scenario.game.stack[-1])

    assert (mystic.zone is Zone.GRAVEYARD) is destroyed


def test_x_is_the_announced_one():
    """X is the announced one (CR 107.3a): with none announced it is 0, and a
    mana value 1 creature is spared."""
    scenario = (
        Scenario()
        .player("alice", hand=["Fatal Push"], battlefield=["Swamp"])
        .player("bob", battlefield=["Elvish Mystic"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    mystic = scenario.creature("Elvish Mystic", "bob")
    (swamp,) = scenario.untapped_sources("Swamp")
    scenario.cast_onto_stack("Fatal Push", swamp, targets=[mystic])

    effect = effect_for("Probe", "Destroy target creature if it has mana value X or less.")
    assert effect is not None
    effect(scenario.game, scenario.game.stack[-1])

    assert mystic.zone is Zone.BATTLEFIELD


@pytest.mark.parametrize(
    "text",
    [
        "Destroy target creature. You gain 3 life if it has mana value 3 or less.",
        "Destroy target creature. Its controller loses 2 life if it has mana value 3 or less.",
        "Exile target artifact.\nDraw two cards if it has mana value 1 or less.",
        "Destroy target creature and draw a card if it has mana value 3 or less.",
    ],
)
def test_a_later_instruction_is_not_swallowed_by_the_revolt_reader(text):
    """The "if" belongs to the second instruction: the whole-text reader for
    Fatal Push's shape must not claim these and drop it."""
    assert _parse_destroy_or_exile_if_mana_value_clause(text) is None
