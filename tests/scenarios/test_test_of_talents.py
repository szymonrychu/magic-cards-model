"""Test of Talents reads the countered spell as it was on the stack (CR 608.2h)."""

from magic_cards_model.machines import Step
from magic_cards_model.models import Zone
from tests.scenarios.harness import Scenario


def test_countering_stomp_leaves_the_bonecrusher_giants():
    scenario = (
        Scenario()
        .manual_turn_based_actions()
        .player("alice", hand=["Bonecrusher Giant"], battlefield=["Mountain"] * 2)
        .player(
            "bob",
            hand=["Test of Talents"],
            battlefield=["Island"] * 2,
            graveyard=["Bonecrusher Giant"],
        )
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    buried = scenario.find("Bonecrusher Giant", Zone.GRAVEYARD, "bob")
    casting = scenario.cast("Bonecrusher Giant", "alice")
    casting.cast_as_adventure()
    casting.choose_targets(["bob"])
    scenario.pay_with(casting.begin_paying(), *scenario.untapped_sources("Mountain", "Mountain"))
    stomp = scenario.put_on_stack(casting)
    scenario.pass_priority("alice")
    counter = scenario.cast("Test of Talents", "bob", targets=[stomp])
    scenario.pay_with(
        counter.begin_paying(), *scenario.untapped_sources("Island", "Island", username="bob")
    )
    scenario.put_on_stack(counter)

    scenario.resolve_top()

    assert stomp.zone is Zone.GRAVEYARD
    assert buried.zone is Zone.GRAVEYARD
