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
