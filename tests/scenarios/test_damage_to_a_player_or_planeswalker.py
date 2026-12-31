"""CR 603.2: "deals combat damage to a player or planeswalker" is met by
damage to either."""

from magic_cards_model.machines import Step
from magic_cards_model.models import Zone

from .harness import Scenario


def test_psychic_frog_draws_on_combat_damage_to_a_planeswalker():
    scenario = (
        Scenario()
        .player("alice", battlefield=["Psychic Frog"], library=["Island"] * 3)
        .player("bob", battlefield=["Saheeli Rai"])
        .build()
    )
    scenario.start_at(Step.DECLARE_ATTACKERS)
    frog = scenario.creature("Psychic Frog", "alice")
    walker = scenario.find("Saheeli Rai", Zone.BATTLEFIELD)

    scenario.attack_with(frog, defending=walker)
    scenario.no_blocks()
    scenario.combat_damage()
    scenario.pass_until_resolved()

    assert len(scenario.player("alice").hand) == 1
