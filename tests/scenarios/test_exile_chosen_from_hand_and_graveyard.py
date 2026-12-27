"""Dreams of Steel and Oil: a card from the revealed hand and one from the graveyard.

CR 701.20a (the whole hand is shown), CR 608.2c (instructions in the order written)
and the card's own rulings: each choice is made if it can be, whatever the other finds.
"""

import pytest

from magic_cards_model.machines import Step
from magic_cards_model.models import Zone
from tests.scenarios.harness import Scenario

DREAMS = "Dreams of Steel and Oil"


def _cast(hand: list[str], graveyard: list[str], choices=()):
    scenario = (
        Scenario()
        .player("alice", hand=[DREAMS], battlefield=["Swamp"], graveyard=["Memnite"])
        .player("bob", hand=hand, graveyard=graveyard)
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    for name, zone in choices:
        scenario.will_choose_cards(scenario.find(name, zone, "bob"), username="alice")
    scenario.cast_and_resolve(DREAMS, *scenario.untapped_sources("Swamp"), targets=["bob"])
    return scenario


def _exiled(scenario) -> list[str]:
    return sorted(card.name for card in scenario.game.shared_zones[Zone.EXILE])


def test_alice_picks_one_card_in_each_zone():
    scenario = _cast(
        ["Forest", "Grizzly Bears", "Sol Ring"],
        ["Ornithopter", "Giant Spider", "Lightning Bolt"],
        [("Sol Ring", Zone.HAND), ("Giant Spider", Zone.GRAVEYARD)],
    )
    bob = scenario.player("bob")
    assert _exiled(scenario) == ["Giant Spider", "Sol Ring"]
    assert sorted(card.name for card in bob.hand) == ["Forest", "Grizzly Bears"]
    assert sorted(card.name for card in bob.graveyard) == ["Lightning Bolt", "Ornithopter"]
    assert {shown.card_name for shown in scenario.game.reveals} == {
        "Forest",
        "Grizzly Bears",
        "Sol Ring",
    }


@pytest.mark.parametrize(
    ("hand", "graveyard", "exiled"),
    [
        (["Forest"], ["Ornithopter"], ["Ornithopter"]),
        (["Grizzly Bears"], ["Lightning Bolt"], ["Grizzly Bears"]),
        (["Forest"], ["Lightning Bolt"], []),
        ([], ["Ornithopter"], ["Ornithopter"]),
    ],
)
def test_an_empty_zone_does_not_stop_the_other_choice(hand, graveyard, exiled):
    assert _exiled(_cast(hand, graveyard)) == exiled


def test_the_choice_cannot_be_declined():
    scenario = _cast(["Grizzly Bears"], ["Ornithopter"])
    assert all(question.exact for question in scenario.questions_asked())
    assert _exiled(scenario) == ["Grizzly Bears", "Ornithopter"]
