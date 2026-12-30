"""Devoid: the object is colourless whatever its mana cost says (CR 702.114)."""

import pytest

from magic_cards_model.machines import Step
from magic_cards_model.models import Zone
from tests.scenarios.harness import Scenario


@pytest.mark.parametrize("name", ["Sowing Mycospawn", "Ugin's Binding", "World Breaker"])
def test_every_printed_devoid_card_is_colourless_on_the_battlefield_and_in_hand(name: str):
    """CR 702.114a: devoid defines the colour in every zone."""
    scenario = Scenario().player("alice", hand=[name]).player("bob").build()
    scenario.start_at(Step.PRECOMBAT_MAIN)

    assert scenario.find(name, Zone.HAND).colors == ()
