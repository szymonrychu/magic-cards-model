"""CR 106.6: mana whose restriction sentence also says "and that spell can't
be countered" (Cavern of Souls, Delighted Halfling)."""

import pytest

from magic_cards_model.machines import Step
from magic_cards_model.machines.casting_restrictions import spell_protected_from_countering
from magic_cards_model.models import Zone
from magic_cards_model.models.card_state import Choice, ChoiceKind

from .harness import Scenario


@pytest.mark.parametrize(
    ("source", "spell", "lands"),
    [
        ("Cavern of Souls", "Llanowar Elves", []),
        ("Delighted Halfling", "Thalia, Guardian of Thraben", ["Forest"]),
    ],
)
def test_counterspell_does_not_counter_a_spell_paid_with_this_mana(source, spell, lands):
    scenario = (
        Scenario()
        .player("alice", hand=[spell], battlefield=[source, *lands])
        .player("bob", hand=["Counterspell"], battlefield=["Island", "Island"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    (maker,) = scenario.untapped_sources(source)
    if source == "Cavern of Souls":
        maker.choice = Choice(kind=ChoiceKind.CREATURE_TYPE, value="Elf")
    scenario.cast_onto_stack(spell, username="alice", auto=True)
    assert maker.tapped
    cast = scenario.find(spell, Zone.STACK)

    scenario.pass_priority("alice")
    islands = scenario.untapped_sources("Island", "Island", username="bob")
    scenario.cast_onto_stack("Counterspell", *islands, username="bob", targets=[cast])
    scenario.resolve_top()

    assert cast.zone is Zone.STACK


@pytest.mark.parametrize(
    ("spell", "land", "countered"),
    [("Grizzly Bears", "Forest", True), ("Harnessed Lightning", "Mountain", False)],
)
def test_boseiju_protects_only_an_instant_or_sorcery(spell, land, countered):
    scenario = (
        Scenario()
        .player("alice", hand=[spell], battlefield=["Boseiju, Who Shelters All", land])
        .player(
            "bob",
            hand=["Counterspell"],
            battlefield=["Island", "Island", "Llanowar Elves"],
        )
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    elves = scenario.find("Llanowar Elves", Zone.BATTLEFIELD)
    targets = [elves] if spell == "Harnessed Lightning" else []
    (boseiju,) = scenario.untapped_sources("Boseiju, Who Shelters All")
    scenario.activate(boseiju, username="alice")
    other = scenario.untapped_sources(land)
    scenario.cast_onto_stack(spell, *other, username="alice", targets=targets)
    cast = scenario.find(spell, Zone.STACK)

    scenario.pass_priority("alice")
    islands = scenario.untapped_sources("Island", "Island", username="bob")
    scenario.cast_onto_stack("Counterspell", *islands, username="bob", targets=[cast])
    scenario.resolve_top()

    assert (cast.zone is Zone.GRAVEYARD) is countered


def test_auto_payment_spends_the_mana_that_makes_the_spell_uncounterable():
    scenario = (
        Scenario()
        .player(
            "alice",
            hand=["Grizzly Bears"],
            battlefield=["Forest", "Forest", "Cavern of Souls"],
        )
        .player("bob")
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    (cavern,) = scenario.untapped_sources("Cavern of Souls")
    cavern.choice = Choice(kind=ChoiceKind.CREATURE_TYPE, value="Bear")
    scenario.cast_onto_stack("Grizzly Bears", username="alice", auto=True)

    assert cavern.tapped
    spell = scenario.find("Grizzly Bears", Zone.STACK)
    assert spell_protected_from_countering(scenario.game, spell)


@pytest.mark.parametrize("held", ["Counterspell", "Harnessed Lightning"])
def test_cavern_is_not_saved_for_a_card_that_cannot_spend_its_colours(held):
    scenario = (
        Scenario()
        .player(
            "alice",
            hand=["Grizzly Bears", held],
            battlefield=["Forest", "Forest", "Cavern of Souls"],
        )
        .player("bob")
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    (cavern,) = scenario.untapped_sources("Cavern of Souls")
    cavern.choice = Choice(kind=ChoiceKind.CREATURE_TYPE, value="Bear")
    scenario.cast_onto_stack("Grizzly Bears", username="alice", auto=True)

    assert cavern.tapped
    spell = scenario.find("Grizzly Bears", Zone.STACK)
    assert spell_protected_from_countering(scenario.game, spell)
