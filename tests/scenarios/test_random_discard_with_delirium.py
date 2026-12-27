"""Whispers of Emrakul: one card at random, or two with delirium.

CR 701.9b (a random discard is nobody's choice), CR 207.2c (delirium is an ability
word, so the sentence after it is the whole condition), CR 608.2h (the graveyard is
counted once, as the effect is applied).
"""

import pytest

from magic_cards_model.machines import Step
from magic_cards_model.models import Zone
from tests.scenarios.harness import Scenario

FOUR_TYPES = ["Ornithopter", "Island", "Lightning Bolt"]  # artifact, creature, land, instant


def _cast(graveyard: list[str], hand: list[str], bob_graveyard: tuple[str, ...] = ()):
    scenario = (
        Scenario()
        .player(
            "alice",
            hand=["Whispers of Emrakul"],
            battlefield=["Swamp"] * 2,
            graveyard=graveyard,
        )
        .player("bob", hand=hand, graveyard=list(bob_graveyard))
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    scenario.cast_and_resolve(
        "Whispers of Emrakul", *scenario.untapped_sources("Swamp", "Swamp"), targets=["bob"]
    )
    return scenario


@pytest.mark.parametrize(
    ("graveyard", "discarded"),
    [([], 1), (["Ornithopter", "Island"], 1), (FOUR_TYPES, 2)],
)
def test_four_card_types_in_your_graveyard_make_it_two(graveyard, discarded):
    scenario = _cast(graveyard, ["Forest", "Mountain", "Plains"])
    bob = scenario.player("bob")
    assert len(bob.hand) == 3 - discarded
    assert len(bob.graveyard) == discarded
    assert scenario.questions_asked() == []


def test_the_opponents_graveyard_does_not_count():
    scenario = _cast([], ["Forest", "Mountain", "Plains"], tuple(FOUR_TYPES))
    assert len(scenario.player("bob").hand) == 2


def test_the_sorcery_itself_is_not_in_the_graveyard_yet():
    """CR 608.2n: Whispers goes to the graveyard as the last step of resolving."""
    scenario = _cast(["Ornithopter", "Island"], ["Forest", "Mountain", "Plains"])
    assert len(scenario.player("bob").hand) == 2
    assert scenario.find("Whispers of Emrakul", Zone.GRAVEYARD, "alice")


def test_a_short_hand_is_discarded_whole():
    scenario = _cast(FOUR_TYPES, ["Forest"])
    assert scenario.player("bob").hand == []
