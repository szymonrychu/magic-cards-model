"""Scenario: fewer legal targets than a requirement takes is no legal choice.

CR 603.3d: "If a choice is required when the triggered ability goes on the
stack but no legal choices can be made for it, ... the ability is simply
removed from the stack." CR 601.2c asks for "an appropriate object or player
for each target the spell requires", and CR 115.6 lets "up to" take none.

Off-set proof: Ulamog, the Ceaseless Hunger, cast for nothing with
Omniscience, so that one permanent can be the whole board. Rules read with
`mise run rules:find` (601.2c, 603.3d, 115.6).
"""

from magic_cards_model.machines import Step
from magic_cards_model.machines.decisions import DecisionKind
from magic_cards_model.models import Zone
from tests.scenarios.harness import Scenario

ULAMOG = "Ulamog, the Ceaseless Hunger"


def _cast_ulamog(bob_battlefield):
    scenario = (
        Scenario()
        .player("alice", hand=[ULAMOG], battlefield=["Omniscience"])
        .player("bob", battlefield=bob_battlefield)
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    casting = scenario.cast(ULAMOG)
    casting.use_alternative_cost()
    casting.begin_paying().pay()
    scenario.put_on_stack(casting)
    scenario.pass_until_resolved()
    return scenario


def _target_questions(scenario):
    return [d for d in scenario.questions_asked() if d.kind is DecisionKind.CHOOSE_TARGETS]


def test_two_target_trigger_with_one_permanent_is_removed():
    scenario = _cast_ulamog([])

    assert not _target_questions(scenario)
    assert scenario.find("Omniscience", Zone.BATTLEFIELD, "alice")


def test_two_target_trigger_with_two_permanents_takes_both():
    scenario = _cast_ulamog(["Grizzly Bears"])

    (question,) = _target_questions(scenario)
    assert question.target_minimum == 2
    assert scenario.find("Grizzly Bears", Zone.EXILE, "bob")
