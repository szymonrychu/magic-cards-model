"""CR 400.7: a card that left the battlefield is a new object with printed stats.

CR 608.2h's last known information is about the permanent it was, and is read
through `last_known_power_toughness`, never as the card's own power/toughness.
"""

import pytest

from magic_cards_model.machines import Step
from magic_cards_model.models import Zone

from .harness import Scenario


@pytest.mark.parametrize("how", ["destroy", "exile_permanent", "return_to_hand"])
def test_a_departed_card_drops_the_until_end_of_turn_modifier(how):
    scenario = (
        Scenario()
        .player(
            "alice",
            hand=["Dismember"],
            battlefield=["Quantum Riddler", "Swamp", "Swamp", "Swamp"],
        )
        .player("bob")
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    riddler = scenario.creature("Quantum Riddler", "alice")
    scenario.cast_onto_stack("Dismember", username="alice", targets=[riddler], auto=True)
    scenario.resolve_top()
    assert (riddler.power, riddler.toughness) == (-1, 1)
    getattr(scenario.game, how)(riddler)
    scenario.game.check_state_based_actions()

    assert riddler.zone is not Zone.BATTLEFIELD
    assert (riddler.power, riddler.toughness) == (4, 6)
    assert riddler.last_known_power_toughness() == (-1, 1)  # CR 608.2h
