"""Untimely Malfunction: "one or two target creatures can't block this turn"."""

import pytest

from magic_cards_model.machines import Step
from magic_cards_model.models import Zone
from tests.scenarios.harness import Scenario


@pytest.mark.parametrize("count", [1, 2])
def test_one_or_two_target_creatures_cannot_block(count):
    scenario = (
        Scenario()
        .player(
            "alice", hand=["Untimely Malfunction"], battlefield=["Mountain"] * 2 + ["Ornithopter"]
        )
        .player("bob", battlefield=["Giant Spider", "Wind Drake"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    attacker = scenario.find("Ornithopter", Zone.BATTLEFIELD)
    creatures = [
        scenario.find("Giant Spider", Zone.BATTLEFIELD),
        scenario.find("Wind Drake", Zone.BATTLEFIELD),
    ]

    casting = scenario.cast("Untimely Malfunction", username="alice")
    casting.choose_modes([3])
    casting.choose_targets(creatures[:count])
    scenario.pay_with(casting.begin_paying(), *scenario.untapped_sources(*["Mountain"] * 2))
    scenario.put_on_stack(casting)
    scenario.resolve_top()

    while scenario.step is not Step.DECLARE_ATTACKERS:
        scenario.advance()
    scenario.attack_with(attacker)
    scenario.advance("alice")
    blocks = [scenario.game.can_block(c, attacker) for c in creatures]
    assert blocks == [False, count == 1]
