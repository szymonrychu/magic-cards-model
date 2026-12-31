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
    unread_x = (
        "Destroy target creature if its power is X or less, "
        "where X is the number of times you have sneezed."
    )
    assert activated_effect_for("Probe", 0, unread_x) is None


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


@pytest.mark.parametrize(("name", "exiled"), [("Hill Giant", True), ("Serra Angel", False)])
def test_titans_presence_compares_with_the_revealed_cards_power(name, exiled):
    """Thought-Knot Seer (4/4) is revealed: Hill Giant (3 power) and Serra
    Angel (4 power) are both at most that, so a bigger Angel needs a smaller
    reveal - Eldrazi Mimic (2 power) here."""
    revealed = "Thought-Knot Seer" if exiled else "Eldrazi Mimic"
    scenario = (
        Scenario()
        .player("alice", hand=["Titan's Presence", revealed], battlefield=["Wastes"] * 3)
        .player("bob", battlefield=[name])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    creature = scenario.creature(name, "bob")

    scenario.cast_and_resolve(
        "Titan's Presence",
        *scenario.untapped_sources(*["Wastes"] * 3),
        targets=[creature],
        revealing=[scenario.find(revealed, Zone.HAND, "alice")],
    )

    assert (creature.zone is Zone.EXILE) is exiled


def test_titans_presence_remembers_a_revealed_card_that_left_the_hand():
    """CR 608.2h: the power is the revealed card's as it last was in hand."""
    scenario = (
        Scenario()
        .player("alice", hand=["Titan's Presence", "Thought-Knot Seer"], battlefield=["Wastes"] * 3)
        .player("bob", battlefield=["Hill Giant"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    giant = scenario.creature("Hill Giant", "bob")
    seer = scenario.find("Thought-Knot Seer", Zone.HAND, "alice")
    scenario.cast_onto_stack(
        "Titan's Presence",
        *scenario.untapped_sources(*["Wastes"] * 3),
        targets=[giant],
        revealing=[seer],
    )
    scenario.player("alice").discard(seer)

    scenario.resolve_top()

    assert seer.zone is Zone.GRAVEYARD
    assert giant.zone is Zone.EXILE


@pytest.mark.parametrize(("name", "returned"), [("Hill Giant", True), ("Serra Angel", False)])
def test_sage_eye_avengers_returns_only_a_smaller_creature(name, returned):
    """Sage-Eye Avengers is 4/5: any creature may be targeted (CR 601.2c),
    only one with power under 4 is returned (CR 608.2c)."""
    scenario = (
        Scenario()
        .player("alice", battlefield=["Sage-Eye Avengers"])
        .player("bob", battlefield=[name])
        .build()
    )
    scenario.start_at(Step.DECLARE_ATTACKERS)
    creature = scenario.creature(name, "bob")
    scenario.choose_trigger_targets("Sage-Eye Avengers", [creature])

    scenario.attack_with(scenario.creature("Sage-Eye Avengers", "alice"))
    scenario.pass_until_resolved()

    assert (creature.zone is Zone.HAND) is returned


@pytest.mark.parametrize(("cards", "destroyed"), [(1, False), (2, True)])
def test_ghastly_demise_counts_the_graveyard_as_it_resolves(cards, destroyed):
    """Grizzly Bears has toughness 2; the Demise itself is still on the stack
    while it counts (CR 608.2n)."""
    scenario = (
        Scenario()
        .player(
            "alice", hand=["Ghastly Demise"], battlefield=["Swamp"], graveyard=["Swamp"] * cards
        )
        .player("bob", battlefield=["Grizzly Bears"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    bears = scenario.creature("Grizzly Bears", "bob")

    scenario.cast_and_resolve(
        "Ghastly Demise", *scenario.untapped_sources("Swamp"), targets=[bears]
    )

    assert (bears.zone is Zone.GRAVEYARD) is destroyed
