"""Haste: a creature attacks the turn it came under your control (CR 702.10)."""

import pytest

from magic_cards_model.machines import Step
from tests.scenarios.harness import Scenario


@pytest.mark.parametrize("name", ["Monastery Swiftspear", "Slickshot Show-Off"])
def test_every_printed_haste_creature_attacks_the_turn_it_arrives(name: str):
    """CR 702.10b."""
    scenario = Scenario().player("alice", hand=[name, "Grizzly Bears"]).player("bob").build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    hasty = scenario.put_onto_battlefield(name)
    bears = scenario.put_onto_battlefield("Grizzly Bears")
    scenario.advance()
    scenario.advance()

    assert not scenario.can_attack(bears)
    scenario.attack_with(hasty)
    assert scenario.attackers() == [hasty]


def test_monastery_swiftspear_has_prowess():
    """CR 702.108a: a noncreature spell gives +1/+1 until end of turn."""
    scenario = (
        Scenario()
        .player(
            "alice",
            hand=["Lightning Bolt"],
            battlefield=["Monastery Swiftspear", "Mountain"],
        )
        .player("bob")
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    spear = scenario.creature("Monastery Swiftspear")
    scenario.cast_onto_stack("Lightning Bolt", auto=True, targets=["bob"])
    while scenario.stack_names() or scenario.pending_triggers:
        scenario.pass_until_resolved()

    assert (spear.power, spear.toughness) == (2, 3)
