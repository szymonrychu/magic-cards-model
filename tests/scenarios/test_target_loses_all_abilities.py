"""A targeted "loses all abilities" with base power and toughness.

- Azure Beastbinder: "Whenever this creature attacks, up to one target
  artifact, creature, or planeswalker an opponent controls loses all abilities
  until your next turn. If it's a creature, it also has base power and
  toughness 2/2 until your next turn."
- Ovinize: "Until end of turn, target creature loses all abilities and has
  base power and toughness 0/1."
"""

from magic_cards_model.machines import Step
from magic_cards_model.models import Zone

from .harness import Scenario


def _chars(scenario, permanent):
    return scenario.game.computed_board().of(permanent)


def test_beastbinder_strips_the_target_until_its_controllers_next_turn():
    scenario = (
        Scenario()
        .manual_turn_based_actions()
        .player("alice", battlefield=["Azure Beastbinder"], library=["Forest"] * 5)
        .player("bob", battlefield=["Serra Angel"], library=["Forest"] * 5)
        .build()
    )
    scenario.start_at(Step.DECLARE_ATTACKERS)
    angel = scenario.creature("Serra Angel", "bob")
    scenario.choose_trigger_targets("Azure Beastbinder", [angel])
    scenario.attack_with(scenario.creature("Azure Beastbinder", "alice"))
    scenario.game.put_triggers_on_stack()
    scenario.resolve_top()

    stripped = _chars(scenario, angel)
    assert (stripped.power, stripped.toughness, list(stripped.abilities)) == (2, 2, [])


def test_ovinize_strips_the_target_until_end_of_turn():
    scenario = (
        Scenario()
        .player("alice", hand=["Ovinize"], battlefield=["Island", "Island"])
        .player("bob", battlefield=["Serra Angel"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    angel = scenario.find("Serra Angel", Zone.BATTLEFIELD, "bob")

    scenario.cast_and_resolve(
        "Ovinize", *scenario.untapped_sources("Island", "Island"), targets=[angel]
    )

    stripped = _chars(scenario, angel)
    assert (stripped.power, stripped.toughness, list(stripped.abilities)) == (0, 1, [])
