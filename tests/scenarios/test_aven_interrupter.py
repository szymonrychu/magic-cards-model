"""Aven Interrupter: the plotted spell is free, the zone tax is not (CR 118.9d)."""

from magic_cards_model.machines import Step
from magic_cards_model.machines.casting import annotate_exile
from magic_cards_model.machines.cost.text import _unconditional_cost_modifier_effect
from magic_cards_model.models import Zone
from magic_cards_model.models.card_state import ExileMarker
from magic_cards_model.models.mana import ManaCost
from tests.scenarios.harness import Scenario


def test_the_interrupted_spell_costs_its_owner_two_to_cast_from_exile():
    scenario = (
        Scenario()
        .manual_turn_based_actions()
        .player("alice", hand=["Lightning Bolt"], battlefield=["Mountain"] * 3)
        .player("bob", battlefield=["Aven Interrupter"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    bolt = scenario.find("Lightning Bolt", Zone.HAND)
    scenario.game.exile_permanent(bolt)
    plotted = scenario.find("Lightning Bolt", Zone.EXILE)
    annotate_exile(plotted, ExileMarker.PLOTTED, "alice", scenario.game)
    for _ in range(60):
        scenario.advance()
        if scenario.turn.active_player == "alice" and scenario.step is Step.PRECOMBAT_MAIN:
            break

    casting = scenario.cast("Lightning Bolt", from_zone=Zone.EXILE)
    casting.use_keyword("Plot")

    assert casting.total_cost.mana == ManaCost.parse("{2}")


def test_the_zone_tax_reads_one_zone_or_both():
    effect = _unconditional_cost_modifier_effect(
        "Spells your opponents cast from exile cost {1} more to cast."
    )

    assert effect.from_zones == (Zone.EXILE,)
