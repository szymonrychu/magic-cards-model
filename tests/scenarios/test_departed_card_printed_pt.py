"""CR 400.7: a card that left the battlefield is a new object with printed stats.

CR 608.2h's last known information is about the permanent it was, and is read
through `last_known_power_toughness`, never as the card's own power/toughness.
"""

import pytest

from magic_cards_model.machines import Step
from magic_cards_model.machines.effects.life import (
    _parse_gain_life_equal_to_additional_cost_card_clause,
)
from magic_cards_model.machines.keywords import station_activation
from magic_cards_model.models import Zone
from magic_cards_model.models.card_state import Counter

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


def _main_phase(*battlefield: str, hand: list[str]):
    scenario = (
        Scenario()
        .player(
            "alice",
            hand=hand,
            library=["Forest", "Forest"],
            battlefield=[*battlefield, "Forest", "Plains", "Swamp", "Swamp", "Swamp", "Swamp"],
        )
        .player("bob")
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    return scenario


def _resolve_spell(scenario, name, target):
    scenario.cast_onto_stack(name, username="alice", targets=[target], auto=True)
    scenario.resolve_top()


@pytest.mark.parametrize(
    "name, spell, triggers",
    [("Grizzly Bears", "Giant Growth", True), ("Quantum Riddler", "Dismember", False)],
)
def test_a_dies_toughness_qualifier_reads_last_known_toughness(name, spell, triggers):
    scenario = _main_phase("Colfenor's Urn", name, hand=[spell])
    creature = scenario.creature(name, "alice")
    _resolve_spell(scenario, spell, creature)
    scenario.game.destroy(creature)
    scenario.game.check_state_based_actions()

    assert bool(scenario.pending_triggers) is triggers  # CR 603.10a


@pytest.mark.parametrize("watcher", ["Pelt Collector", "Evolving Adaptive"])
def test_an_enters_trigger_compares_last_known_stats_once_the_creature_left(watcher):
    scenario = _main_phase(hand=[watcher, "Quantum Riddler", "Dismember"])
    permanent = scenario.put_onto_battlefield(watcher, "alice")
    scenario.game.check_state_based_actions()
    before = permanent.counters.model_dump()
    riddler = scenario.put_onto_battlefield("Quantum Riddler", "alice")
    scenario.game.check_state_based_actions()
    scenario.game.put_triggers_on_stack()
    _resolve_spell(scenario, "Dismember", riddler)
    assert riddler.toughness == 1
    assert any(watcher in name for name in scenario.stack_names())
    scenario.game.return_to_hand(riddler)
    while scenario.game.stack:
        scenario.resolve_top()

    assert permanent.counters.model_dump() == before  # CR 608.2h


def test_life_equal_to_the_sacrificed_creatures_toughness_is_its_last_known_one():
    scenario = (
        Scenario()
        .player(
            "alice",
            hand=["Giant Growth", "Severed Strands"],
            battlefield=["Grizzly Bears", "Forest", "Swamp", "Swamp"],
        )
        .player("bob", battlefield=["Grizzly Bears"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    bears = scenario.creature("Grizzly Bears", "alice")
    _resolve_spell(scenario, "Giant Growth", bears)
    scenario.cast_onto_stack(
        "Severed Strands",
        username="alice",
        targets=[scenario.creature("Grizzly Bears", "bob")],
        sacrificing=[bears],
        auto=True,
    )
    # The card's own resolution takes another reader, so this one is called
    # directly on the spell and its real cast record.
    clause = _parse_gain_life_equal_to_additional_cost_card_clause(
        "you gain life equal to the sacrificed creature's toughness", for_spell=True
    )
    assert clause is not None
    clause(scenario.game, scenario.game.stack[-1])

    assert scenario.player("alice").life == 25  # CR 608.2h


def test_station_counts_the_last_known_power_of_a_tapped_creature_that_left():
    scenario = _main_phase("The Eternity Elevator", "Grizzly Bears", hand=["Giant Growth"])
    station = scenario.find("The Eternity Elevator", Zone.BATTLEFIELD)
    bears = scenario.creature("Grizzly Bears", "alice")
    activation = station_activation(scenario.game, station, bears, "alice")
    activation.begin_paying()
    activation.payment.pay()
    activation.activate()
    _resolve_spell(scenario, "Giant Growth", bears)
    scenario.game.destroy(bears)
    activation.resolve()

    assert station.counters[Counter.CHARGE] == 5  # CR 702.184a, CR 608.2h


def test_station_counts_the_last_known_toughness_of_a_tapped_creature_that_left():
    scenario = _main_phase(
        "The Eternity Elevator", "Tapestry Warden", "Giant Ox", hand=["Giant Growth"]
    )
    station = scenario.find("The Eternity Elevator", Zone.BATTLEFIELD)
    ox = scenario.creature("Giant Ox", "alice")
    activation = station_activation(scenario.game, station, ox, "alice")
    activation.begin_paying()
    activation.payment.pay()
    activation.activate()
    _resolve_spell(scenario, "Giant Growth", ox)
    scenario.game.destroy(ox)
    activation.resolve()

    assert station.counters[Counter.CHARGE] == 9  # CR 702.184a, CR 608.2h
