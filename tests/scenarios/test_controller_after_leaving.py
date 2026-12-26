"""CR 109.4 / 400.7: a spell that left the stack is nobody's but its owner's."""

from magic_cards_model.machines import Step
from magic_cards_model.models import Zone
from tests.scenarios.harness import Scenario


def test_a_spell_another_player_controls_resolves_into_its_owners_graveyard():
    scenario = (
        Scenario()
        .player("bob", hand=["Lightning Bolt"], battlefield=["Mountain"])
        .player("alice")
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    casting = scenario.cast("Lightning Bolt", username="bob", targets=["alice"])
    payment = casting.begin_paying()
    payment.auto_tap(scenario.game.permanents_controlled_by("bob"))
    payment.pay()
    bolt = scenario.put_on_stack(casting)
    bolt.controller = "alice"

    scenario.resolve_top()

    assert bolt in scenario.player("bob").cards_in(Zone.GRAVEYARD)
    assert bolt.controller_or_owner == "bob"
