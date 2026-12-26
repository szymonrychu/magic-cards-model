"""Commandeer: control of a spell changes (CR 109.4), ownership does not."""

from magic_cards_model.machines import Step
from magic_cards_model.models import Zone
from tests.scenarios.harness import Scenario


def test_taken_permanent_spell_enters_under_the_new_controller():
    scenario = (
        Scenario()
        .player("bob", hand=["Mind Stone"], battlefield=["Island", "Island"])
        .player("alice", hand=["Commandeer", "Opt", "Brainstorm"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    stone = scenario.cast("Mind Stone", username="bob")
    payment = stone.begin_paying()
    payment.auto_tap(scenario.game.permanents_controlled_by("bob"))
    payment.pay()
    stone = scenario.put_on_stack(stone)
    scenario.pass_priority("bob")
    pitched = [scenario.find(name, Zone.HAND, "alice") for name in ("Opt", "Brainstorm")]

    commandeer = scenario.cast("Commandeer", username="alice")
    commandeer.use_pitch_cost(choosing=pitched)
    commandeer.choose_targets([stone])
    commandeer.begin_paying().pay()
    scenario.put_on_stack(commandeer)
    scenario.resolve_top()
    scenario.resolve_top()

    assert [card.zone for card in pitched] == [Zone.EXILE, Zone.EXILE]
    assert (stone.zone, stone.controller, stone.owner) == (Zone.BATTLEFIELD, "alice", "bob")

    scenario.game.put_into_graveyard(stone)

    assert stone in scenario.player("bob").cards_in(Zone.GRAVEYARD)


def test_a_target_illegal_for_the_new_controller_can_be_changed():
    """CR 115.7d: Duress taken by its target is aimed back at its caster."""
    scenario = (
        Scenario()
        .player("bob", hand=["Duress", "Divination"], battlefield=["Swamp"])
        .player("alice", hand=["Commandeer", "Opt", "Brainstorm"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    casting = scenario.cast("Duress", username="bob", targets=["alice"])
    payment = casting.begin_paying()
    payment.auto_tap(scenario.game.permanents_controlled_by("bob"))
    payment.pay()
    duress = scenario.put_on_stack(casting)
    scenario.pass_priority("bob")

    commandeer = scenario.cast("Commandeer", username="alice")
    commandeer.use_pitch_cost(
        choosing=[scenario.find(name, Zone.HAND, "alice") for name in ("Opt", "Brainstorm")]
    )
    commandeer.choose_targets([duress])
    commandeer.begin_paying().pay()
    scenario.put_on_stack(commandeer)
    divination = scenario.find("Divination", Zone.HAND, "bob")
    scenario.will_choose_targets("bob")
    scenario.will_choose_cards(divination)
    scenario.resolve_top()
    scenario.resolve_top()

    assert divination.zone is Zone.GRAVEYARD


def test_a_taken_blasts_reflexive_damage_is_still_the_new_controllers():
    """CR 608.2h: Solphim doubles damage from a spell that has left the stack."""
    scenario = (
        Scenario()
        .player("bob", hand=["Calibrated Blast"], battlefield=["Mountain"] * 3, library=["Forest"])
        .player(
            "alice",
            hand=["Commandeer", "Opt", "Brainstorm"],
            battlefield=["Solphim, Mayhem Dominus"],
            library=["Serra Angel", "Forest"],
        )
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    casting = scenario.cast("Calibrated Blast", username="bob")
    payment = casting.begin_paying()
    payment.auto_tap(scenario.game.permanents_controlled_by("bob"))
    payment.pay()
    blast = scenario.put_on_stack(casting)
    scenario.pass_priority("bob")

    commandeer = scenario.cast("Commandeer", username="alice")
    commandeer.use_pitch_cost(
        choosing=[scenario.find(name, Zone.HAND, "alice") for name in ("Opt", "Brainstorm")]
    )
    commandeer.choose_targets([blast])
    commandeer.begin_paying().pay()
    scenario.put_on_stack(commandeer)
    scenario.choose_trigger_targets("Calibrated Blast", [scenario.player("bob")])
    while scenario.game.stack or scenario.pending_triggers:
        scenario.pass_until_resolved()

    assert blast in scenario.player("bob").cards_in(Zone.GRAVEYARD)
    assert scenario.player("bob").life == 10
