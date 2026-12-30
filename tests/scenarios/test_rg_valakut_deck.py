"""The RG Valakut v2 deck's main lines, played out as one game (S-833).

Not a mechanic file: the single cards and their pairwise interactions are
tested in the file of each mechanic (the matrix is at the foot of
`test_valakut_mountain_triggers.py`). This one proves the lines still work when
they follow each other on one board over five turns: Arboreal Grazer ramping, a
fetch land, Sakura-Tribe Elder, Dryad of the Ilysian Grove turning every land
into a Mountain for Valakut, Green Sun's Zenith for Dryad Arbor, and Genesis
Device bringing every land back at once for the kill.
"""

from magic_cards_model.machines import Step
from magic_cards_model.models import Zone
from tests.scenarios.harness import PlayedScenario, Scenario

VALAKUT = "Valakut, the Molten Pinnacle"


def _settle(scenario: PlayedScenario) -> None:
    scenario.game.put_triggers_on_stack()
    while scenario.game.stack and not scenario.game.is_over:
        scenario.pass_until_resolved()
        scenario.game.put_triggers_on_stack()


def _next_turn(scenario: PlayedScenario) -> None:
    """To alice's next first main phase, through bob's turn."""
    turn = scenario.turn.turn_number
    while not (
        scenario.turn.turn_number > turn
        and scenario.turn.active_player == "alice"
        and scenario.step is Step.PRECOMBAT_MAIN
    ):
        scenario.advance()
        if scenario.step is Step.UNTAP:
            scenario.turn_based_actions()


def _lands(scenario: PlayedScenario, *names: str) -> None:
    for name in names:
        scenario.play_land(name)
        _settle(scenario)


def test_the_valakut_decks_main_lines_win_one_game():
    scenario = (
        Scenario()
        .manual_turn_based_actions()  # no draws: every spell starts in hand
        .player(
            "alice",
            hand=[
                "Forest",
                "Arboreal Grazer",
                "Stomping Ground",
                "Wooded Foothills",
                "Sakura-Tribe Elder",
                "Dryad of the Ilysian Grove",
                VALAKUT,
                "Cinder Glade",
                "Green Sun's Zenith",
                "Genesis Device",
            ],
            library=[
                # only searched: the game draws nothing
                "Mountain",
                "Forest",
                "Dryad Arbor",
                "Mountain",
                "Mountain",
                "Mountain",
                "Mountain",
                "Forest",
                "Forest",
                "Forest",
                "Forest",
                "Forest",
            ],
        )
        .player("bob")
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    alice, bob = scenario.player("alice"), scenario.player("bob")
    scenario.will_pay_the_life(True, times=None)
    scenario.will_take_the_may(times=None)
    scenario.will_choose_targets("bob", source=VALAKUT, times=None)

    def in_library(name):
        return next(c for c in alice.library if c.name == name)

    # Turn 1: Grazer puts a second land onto the battlefield.
    _lands(scenario, "Forest")
    scenario.will_choose_cards(
        scenario.find("Stomping Ground", Zone.HAND, "alice"), source="Arboreal Grazer"
    )
    scenario.cast_and_resolve("Arboreal Grazer", auto=True)
    _settle(scenario)
    assert scenario.find("Stomping Ground", Zone.BATTLEFIELD).tapped

    # Turn 2: fetch a Mountain, deploy Sakura-Tribe Elder.
    _next_turn(scenario)
    _lands(scenario, "Wooded Foothills")
    scenario.will_choose_cards(in_library("Mountain"), source="Wooded Foothills")
    scenario.activate(scenario.find("Wooded Foothills", Zone.BATTLEFIELD))
    _settle(scenario)
    scenario.cast_and_resolve("Sakura-Tribe Elder", auto=True)

    # Turn 3: Valakut, then Dryad. Sakura-Tribe Elder's basic Forest is the
    # sixth land, so the first to see five other Mountains.
    _next_turn(scenario)
    _lands(scenario, VALAKUT)
    scenario.cast_and_resolve("Dryad of the Ilysian Grove", auto=True)
    _lands(scenario, "Cinder Glade")
    assert bob.life == 20
    scenario.will_choose_cards(in_library("Forest"), source="Sakura-Tribe Elder")
    scenario.activate(scenario.creature("Sakura-Tribe Elder", "alice"))
    _settle(scenario)
    assert bob.life == 17

    # Turn 4: Green Sun's Zenith for Dryad Arbor, then Genesis Device.
    _next_turn(scenario)
    scenario.will_choose_cards(in_library("Dryad Arbor"), source="Green Sun's Zenith")
    scenario.cast_and_resolve("Green Sun's Zenith", auto=True)
    _settle(scenario)
    assert bob.life == 14
    scenario.will_choose_cards(in_library("Mountain"), source="Genesis Device")
    scenario.cast_and_resolve("Genesis Device", auto=True)
    _settle(scenario)
    assert bob.life == 11

    # Turn 5: Genesis Device sacrifices every land but Valakut and brings as many back,
    # each a Mountain that sees the others.
    _next_turn(scenario)
    lands = [c for c in scenario.game.battlefield if c.name in SACRIFICED]
    found = [c for c in alice.library if c.name in ("Mountain", "Forest")][: len(lands)]
    scenario.will_choose_cards(*lands, source="Genesis Device")
    scenario.will_choose_cards(*found, source="Genesis Device")
    scenario.activate(
        scenario.find("Genesis Device", Zone.BATTLEFIELD),
        auto=True,
    )
    _settle(scenario)

    assert all(c.zone is Zone.BATTLEFIELD for c in found)
    assert bob.life <= 0
    assert scenario.game.is_over


SACRIFICED = ("Forest", "Stomping Ground", "Mountain", "Cinder Glade", "Dryad Arbor")
