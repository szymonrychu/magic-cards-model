"""Recruiter of the Guard: the search is bounded by toughness (CR 701.23a)."""

from magic_cards_model.clauses.ops._words import card_matcher
from magic_cards_model.machines import Step
from magic_cards_model.models import Zone
from tests.scenarios.harness import Scenario


def test_only_a_creature_with_toughness_two_or_less_is_offered():
    scenario = (
        Scenario()
        .player(
            "alice",
            hand=["Recruiter of the Guard"],
            battlefield=["Plains"] * 3,
            library=["Hill Giant", "Grizzly Bears"],
        )
        .player("bob")
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    bears = scenario.find("Grizzly Bears", Zone.LIBRARY)

    casting = scenario.cast("Recruiter of the Guard", username="alice")
    payment = casting.begin_paying()
    scenario.pay_with(payment, *scenario.untapped_sources(*["Plains"] * 3))
    scenario.put_on_stack(casting)
    scenario.will_take_the_may(username="alice")
    scenario.will_choose_cards(bears, username="alice")
    scenario.resolve_top()
    scenario.game.put_triggers_on_stack()
    scenario.pass_until_resolved()

    assert bears.zone is Zone.HAND
    assert scenario.find("Hill Giant", Zone.LIBRARY).zone is Zone.LIBRARY


def test_the_search_reads_the_cards_own_toughness():
    """CR 604.3: a characteristic-defining ability works in the library; an
    anthem and the toughness last had on the battlefield do not."""
    scenario = (
        Scenario()
        .player("alice", battlefield=["Glorious Anthem", "Grizzly Bears"], library=["Tarmogoyf"])
        .player("bob")
        .build()
    )
    bears = scenario.find("Grizzly Bears", Zone.BATTLEFIELD)
    scenario.game.put_cards_into_library([bears], to_bottom=True)
    matches = card_matcher("creature card with toughness 2 or less")

    assert matches(bears)
    assert matches(scenario.find("Tarmogoyf", Zone.LIBRARY))
