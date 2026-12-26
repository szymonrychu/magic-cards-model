"""CR 109.4 / 400.7: a card that left the battlefield is nobody's but its owner's."""

from magic_cards_model.machines import Step
from magic_cards_model.models import Zone
from tests.scenarios.harness import Scenario


def test_a_borrowed_creature_that_dies_is_its_owners_again():
    scenario = (
        Scenario()
        .player("alice", hand=["Reanimate"], battlefield=["Swamp"])
        .player("bob", graveyard=["Grizzly Bears"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    bears = scenario.find("Grizzly Bears", Zone.GRAVEYARD, "bob")
    scenario.cast_and_resolve("Reanimate", *scenario.untapped_sources("Swamp"), targets=[bears])
    assert bears.controller == "alice"

    scenario.game.destroy(bears)

    assert bears in scenario.player("bob").cards_in(Zone.GRAVEYARD)
    assert bears.controller_or_owner == "bob"
    assert scenario.game.controller_of(bears).username == "bob"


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
