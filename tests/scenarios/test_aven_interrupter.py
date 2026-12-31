"""Aven Interrupter: the plotted spell is free, the zone tax is not (CR 118.9d)."""

from magic_cards_model.machines import Step
from magic_cards_model.machines.casting import annotate_exile
from magic_cards_model.machines.cost.text import _unconditional_cost_modifier_effect
from magic_cards_model.models import Zone
from magic_cards_model.models.card_state import ExileMarker
from magic_cards_model.models.mana import ManaCost
from tests.scenarios.harness import Scenario


def test_the_interrupted_spell_is_castable_on_its_owners_very_next_turn():
    """CR 702.170d: a later turn, in the same round; the tax still applies."""
    scenario = (
        Scenario()
        .manual_turn_based_actions()
        .player("alice", battlefield=["Aven Interrupter"])
        .player("bob", hand=["Lightning Bolt"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    scenario.game.exile_permanent(scenario.find("Lightning Bolt", Zone.HAND, "bob"))
    plotted = scenario.find("Lightning Bolt", Zone.EXILE)
    annotate_exile(plotted, ExileMarker.PLOTTED, "bob", scenario.game)
    while not (scenario.turn.active_player == "bob" and scenario.step is Step.PRECOMBAT_MAIN):
        scenario.advance()

    casting = scenario.cast("Lightning Bolt", from_zone=Zone.EXILE, username="bob")
    casting.use_keyword("Plot")

    assert casting.total_cost.mana == ManaCost.parse("{2}")


def test_the_zone_tax_reads_one_zone_or_both():
    effect = _unconditional_cost_modifier_effect(
        "Spells your opponents cast from exile cost {1} more to cast."
    )

    assert effect.from_zones == (Zone.EXILE,)
    assert (
        _unconditional_cost_modifier_effect(
            "Creature spells your opponents cast from exile cost {2} more to cast."
        )
        is None
    )


def test_entering_exiles_the_spell_and_plots_it():
    """CR 702.170c: the exiled spell does nothing and is plotted for its owner."""
    scenario = (
        Scenario()
        .player("alice", hand=["Aven Interrupter"], battlefield=["Plains"] * 3)
        .player("bob", hand=["Lightning Bolt"], battlefield=["Mountain"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    scenario.pass_priority()
    scenario.cast_onto_stack("Lightning Bolt", username="bob", targets=["alice"], auto=True)

    scenario.pass_priority()
    scenario.cast_and_resolve("Aven Interrupter", auto=True)
    scenario.resolve_top()

    bolt = scenario.find("Lightning Bolt", Zone.EXILE)
    assert bolt.exile_annotation.marker is ExileMarker.PLOTTED
    assert scenario.game.stack == []
    assert scenario.player("alice").life == 20
