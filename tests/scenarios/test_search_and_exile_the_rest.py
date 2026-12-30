"""Doomsday: "Search your library and graveyard for five cards and exile the
rest. Put the chosen cards on top of your library in any order. You lose half
your life, rounded up."

CR 701.23a/d (one search, a quantity that must be found), CR 401.4 (their
owner arranges them), CR 101.2 (a library that can't be searched).
"""

from magic_cards_model.machines import Step
from magic_cards_model.models import Zone
from tests.scenarios.harness import Scenario

LIBRARY = ["Forest", "Mountain", "Island", "Swamp", "Plains"]


def _cast_doomsday(*, library, graveyard, life=20, bob=(), choices=()):
    scenario = (
        Scenario()
        .player(
            "alice",
            hand=["Doomsday"],
            battlefield=["Swamp", "Swamp", "Swamp"],
            library=library,
            graveyard=graveyard,
            life=life,
        )
        .player("bob", battlefield=list(bob))
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    cards = {
        c.name: c for c in (*scenario.player("alice").library, *scenario.player("alice").graveyard)
    }
    for names in choices:
        scenario.will_choose_cards(*[cards[name] for name in names])
    casting = scenario.cast("Doomsday")
    casting.determine_cost()
    swamps = [c for c in scenario.game.battlefield if c.name == "Swamp"]
    scenario.pay_with(casting.begin_paying(), *swamps)
    scenario.put_on_stack(casting)
    scenario.resolve_top()
    return scenario


def _names(cards):
    return [c.name for c in cards]


def test_five_chosen_from_both_zones_are_the_library_in_the_chosen_order():
    order = ["Lightning Bolt", "Forest", "Grizzly Bears", "Island", "Swamp"]
    scenario = _cast_doomsday(
        library=["Forest", "Mountain", "Island", "Swamp"],
        graveyard=["Lightning Bolt", "Grizzly Bears", "Plains"],
        life=19,
        choices=[order, order],
    )
    alice = scenario.player("alice")

    assert _names(alice.library) == order
    assert _names(alice.graveyard) == ["Doomsday"], "the spell goes there after it resolves"
    assert sorted(_names(scenario.game.exile)) == ["Mountain", "Plains"]
    assert alice.life == 9, "half of 19, rounded up, is 10"


def test_fewer_than_five_cards_are_all_found():
    scenario = _cast_doomsday(library=["Forest"], graveyard=["Mountain"])

    assert sorted(_names(scenario.player("alice").library)) == ["Forest", "Mountain"]
    assert scenario.player("alice").life == 10


def test_a_library_that_cant_be_searched_is_still_exiled():
    """Leonin Arbiter: the graveyard is searched alone (CR 101.2, 609.3), and the
    library is part of "the rest"."""
    scenario = _cast_doomsday(library=LIBRARY, graveyard=["Grizzly Bears"], bob=["Leonin Arbiter"])

    assert _names(scenario.player("alice").library) == ["Grizzly Bears"]
    assert sorted(_names(scenario.game.exile)) == sorted(LIBRARY)
    assert scenario.find("Grizzly Bears", Zone.LIBRARY)


def test_the_opponent_does_not_learn_where_the_graveyard_card_went():
    """CR 401.4: five cards go into a specific position at once, so their order
    is not revealed, though the one from the graveyard was public."""
    scenario = _cast_doomsday(library=LIBRARY[:4], graveyard=["Grizzly Bears"])

    assert len(scenario.player("alice").library) == 5
    assert not [c for c in scenario.game.known_to("bob") if c.zone is Zone.LIBRARY]
