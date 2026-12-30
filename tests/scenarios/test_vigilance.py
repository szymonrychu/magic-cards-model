"""Vigilance: attacking does not tap the creature (CR 702.20)."""

import pytest

from magic_cards_model.machines import Step
from tests.scenarios.harness import Scenario


@pytest.mark.parametrize(
    "name",
    [
        "Boromir, Warden of the Tower",
        "Elesh Norn, Mother of Machines",
        "Hexhaven Invigorator",
        "Sire of Seven Deaths",
    ],
)
def test_every_printed_vigilant_creature_attacks_without_tapping(name: str):
    """CR 702.20b."""
    scenario = Scenario().player("alice", battlefield=[name]).player("bob").build()
    scenario.start_at(Step.DECLARE_ATTACKERS)
    attacker = scenario.creature(name)
    scenario.attack_with(attacker)

    assert not attacker.tapped
