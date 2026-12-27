"""Scenario: a spell with granted flashback takes no second alternative cost.

Flashback is itself an alternative cost (CR 702.34a) and only one may apply to
a spell (CR 118.9a), so Snapcaster Mage's grant lets neither overload nor a
pitch cost be chosen.
"""

import pytest

from magic_cards_model.machines import Step
from magic_cards_model.machines.legal_actions import legal_actions
from magic_cards_model.models import Zone
from tests.scenarios.harness import Scenario


def granted_flashback(card_name, *, active, hand=()):
    scenario = Scenario()
    if active == "bob":
        scenario = scenario.player(
            "bob", hand=["Lightning Bolt"], battlefield=["Mountain"], library=["Island"] * 6
        )
    scenario = scenario.player(
        "alice",
        hand=["Snapcaster Mage", *hand],
        graveyard=[card_name],
        battlefield=["Island"] * 10,
        library=["Island"] * 6,
    )
    if active == "alice":
        scenario = scenario.player("bob", battlefield=["Grizzly Bears"], library=["Island"] * 6)
    scenario = scenario.build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    card = scenario.find(card_name, Zone.GRAVEYARD, "alice")
    scenario.choose_trigger_targets("Snapcaster Mage", [card])
    if active == "bob":
        scenario.pass_priority("bob")
    islands = scenario.untapped_sources("Island", "Island", username="alice")
    scenario.cast_and_resolve("Snapcaster Mage", *islands, username="alice")
    scenario.game.put_triggers_on_stack()
    scenario.resolve_top()
    assert scenario.game.play_permission_for(card, "alice").flashback
    return scenario, card


def test_granted_flashback_refuses_overload():
    scenario, rift = granted_flashback("Cyclonic Rift", active="alice")

    actions = [a for a in legal_actions(scenario.game, "alice") if a.card_id == rift.id]
    assert [a.keyword for a in actions] == [None]
    with pytest.raises(ValueError, match="Overload|overload|hand"):
        scenario.game.cast(rift, "alice", keyword="Overload")
    assert rift.zone is Zone.GRAVEYARD


def test_granted_flashback_offers_no_pitch_cost():
    scenario, negation = granted_flashback("Force of Negation", active="bob", hand=["Counterspell"])
    assert scenario.turn.active_player == "bob"

    actions = [a for a in legal_actions(scenario.game, "alice") if a.card_id == negation.id]
    assert [a.alternative_cost for a in actions] == [None]
    pitched = scenario.find("Counterspell", Zone.HAND, "alice")
    bolt = scenario.cast_onto_stack("Lightning Bolt", username="bob", auto=True, targets=["alice"])
    scenario.pass_priority("bob")
    with pytest.raises(ValueError):
        scenario.game.cast(
            negation,
            "alice",
            alternative_cost="Force of Negation",
            choosing=[pitched],
            targets=[bolt],
        )
    assert negation.zone is Zone.GRAVEYARD
    assert pitched.zone is Zone.HAND
