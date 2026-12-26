"""A clause file answers both halves of an "enters or leaves the battlefield"
condition (CR 603.1b), not only the entering one."""

from magic_cards_model.machines import Step
from magic_cards_model.models import Zone
from tests.scenarios.harness import Scenario


def test_sundering_titan_destroys_lands_as_it_leaves():
    scenario = (
        Scenario()
        .player("alice", battlefield=["Sundering Titan"])
        .player("bob", battlefield=["Forest", "Island"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    lands = [scenario.find(name, Zone.BATTLEFIELD) for name in ("Forest", "Island")]

    scenario.game.destroy(scenario.find("Sundering Titan", Zone.BATTLEFIELD))
    scenario.game.put_triggers_on_stack()
    scenario.pass_until_resolved()

    assert [land.zone for land in lands] == [Zone.GRAVEYARD, Zone.GRAVEYARD]
