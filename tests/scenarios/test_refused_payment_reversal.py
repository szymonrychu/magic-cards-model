"""Paying a cost with a source the same cost uses up.

CR 601.2h: unpayable costs can't be paid. CR 734.1: an action that can't be
completed is reversed, payments and all, and "no abilities trigger and no
effects apply" from it - a mana ability's damage included (CR 405.6c).
"""

import pytest

from magic_cards_model.machines import Step
from magic_cards_model.machines.legal_actions import legal_actions
from magic_cards_model.models import Color, Zone
from magic_cards_model.models.action import Affordability
from tests.scenarios.harness import Scenario


def _board(*permanents: str):
    """Seven cards in alice's graveyard, so Barbarian Ring has threshold."""
    scenario = (
        Scenario()
        .player("alice", battlefield=list(permanents), graveyard=["Lava Dart"] * 7)
        .player("bob")
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    return scenario


@pytest.mark.parametrize("land", ["Barbarian Ring", "Arena of Glory"])
def test_a_cost_that_taps_its_source_is_not_paid_with_that_source(land):
    scenario = _board(land)
    source = scenario.find(land, Zone.BATTLEFIELD)

    (action,) = [a for a in legal_actions(scenario.game, "alice") if a.ability_index == 1]
    assert action.affordable is Affordability.NO
    assert action.pays_with == ()

    payment = scenario.game.begin_activating(source, 1, "alice")
    with pytest.raises(ValueError, match="no combination"):
        payment.auto_tap([source])


def test_a_refused_activation_takes_back_the_mana_abilitys_damage():
    """CR 734.1: the Ring tapped by hand for its own {R} deals 1 damage, and
    the refusal that follows leaves neither that damage nor its record."""
    scenario = _board("Barbarian Ring")
    ring = scenario.find("Barbarian Ring", Zone.BATTLEFIELD)
    before = scenario.game.model_dump(mode="json", exclude={"objects_created"})
    payment = scenario.game.begin_activating(ring, 1, "alice", targets=["bob"])

    payment.tap_for_mana(ring, [Color.RED])
    assert scenario.player("alice").life == 19
    with pytest.raises(ValueError, match="already tapped"):
        payment.pay()
    payment.rewind()

    assert scenario.game.model_dump(mode="json", exclude={"objects_created"}) == before
