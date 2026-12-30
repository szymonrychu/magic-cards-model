"""CR 106.6: mana whose restriction sentence also says "and that spell can't
be countered" (Cavern of Souls, Delighted Halfling)."""

import pytest

from magic_cards_model.machines import Step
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
