"""Abilities and spells that destroy a chosen permanent, on real printings.

Rules, read with `mise run rules:find` in the session that wrote this file:

- **CR 701.8a** - destroy moves a permanent from the battlefield to its
  owner's graveyard.
- **CR 115.1** - targets are chosen as the spell or ability is put on the
  stack.
- **CR 700.2** - modal spells and abilities: the mode is chosen as it is put
  on the stack.
- **CR 603.5** - an optional ("you may") ability goes on the stack anyway; the
  choice is made as it resolves.
- **CR 602.1a** - the activation cost, sacrifice included, is paid to
  activate.
"""

import pytest

from magic_cards_model.machines import Step
from magic_cards_model.machines.decisions import DecisionKind
from magic_cards_model.models import Zone
from magic_cards_model.models.card_state import Counter, TargetRef
from magic_cards_model.models.game import DayNight
from tests.scenarios.harness import Scenario


def board(*alice: str, hand=(), bob=()):
    scenario = (
        Scenario()
        .player("alice", hand=list(hand), battlefield=list(alice), library=["Forest"] * 6)
        .player("bob", battlefield=list(bob), library=["Forest"] * 6)
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    return scenario


def resolve_all(scenario):
    scenario.game.put_triggers_on_stack()
    while scenario.stack_names():
        scenario.pass_until_resolved()
        scenario.game.put_triggers_on_stack()
    scenario.state_based_actions()


def on(scenario, name, username="bob"):
    return scenario.find(name, Zone.BATTLEFIELD, username)


# -- enters the battlefield ----------------------------------------------------


def test_reclamation_sage_may_destroy_an_enchantment_when_it_enters():
    scenario = board(
        "Forest", "Forest", "Forest", hand=["Reclamation Sage"], bob=["Glorious Anthem"]
    )
    anthem = on(scenario, "Glorious Anthem")
    scenario.will_choose_targets(anthem, username="alice")
    scenario.will_take_the_may(username="alice")
    scenario.cast_and_resolve("Reclamation Sage", *scenario.untapped_sources(*["Forest"] * 3))
    resolve_all(scenario)
    assert anthem.zone is Zone.GRAVEYARD


def test_reclamation_sage_may_destroy_an_artifact_when_it_enters():
    scenario = board("Forest", "Forest", "Forest", hand=["Reclamation Sage"], bob=["Mind Stone"])
    stone = on(scenario, "Mind Stone")
    scenario.will_choose_targets(stone, username="alice")
    scenario.will_take_the_may(username="alice")
    scenario.cast_and_resolve("Reclamation Sage", *scenario.untapped_sources(*["Forest"] * 3))
    resolve_all(scenario)
    assert stone.zone is Zone.GRAVEYARD


def test_reclamation_sage_may_be_declined():
    scenario = board("Forest", "Forest", "Forest", hand=["Reclamation Sage"], bob=["Mind Stone"])
    stone = on(scenario, "Mind Stone")
    scenario.will_choose_targets(stone, username="alice")
    scenario.will_take_the_may(False, username="alice")
    scenario.cast_and_resolve("Reclamation Sage", *scenario.untapped_sources(*["Forest"] * 3))
    resolve_all(scenario)
    assert stone.zone is Zone.BATTLEFIELD


# -- sacrifice to destroy ------------------------------------------------------


def _sacrifice(scenario, source_name: str, target, *lands: str, index: int = 0):
    source = scenario.creature(source_name, "alice")
    scenario.activate(source, *scenario.untapped_sources(*lands), index=index, targets=[target])
    resolve_all(scenario)
    return source


def test_thrashing_brontodon_is_sacrificed_to_destroy_an_artifact():
    scenario = board("Forest", "Thrashing Brontodon", bob=["Mind Stone"])
    stone = on(scenario, "Mind Stone")
    dino = _sacrifice(scenario, "Thrashing Brontodon", stone, "Forest")
    assert (dino.zone, stone.zone) == (Zone.GRAVEYARD, Zone.GRAVEYARD)


def test_thrashing_brontodon_is_sacrificed_to_destroy_an_enchantment():
    scenario = board("Forest", "Thrashing Brontodon", bob=["Glorious Anthem"])
    anthem = on(scenario, "Glorious Anthem")
    dino = _sacrifice(scenario, "Thrashing Brontodon", anthem, "Forest")
    assert (dino.zone, anthem.zone) == (Zone.GRAVEYARD, Zone.GRAVEYARD)


def test_outland_liberator_is_sacrificed_to_destroy_an_enchantment():
    scenario = board("Forest", "Outland Liberator", bob=["Glorious Anthem"])
    anthem = on(scenario, "Glorious Anthem")
    liberator = _sacrifice(scenario, "Outland Liberator", anthem, "Forest")
    assert (liberator.zone, anthem.zone) == (Zone.GRAVEYARD, Zone.GRAVEYARD)


def test_fulminator_mage_destroys_a_nonbasic_land_only():
    scenario = board("Fulminator Mage", bob=["Stomping Ground", "Forest"])
    mage = scenario.creature("Fulminator Mage", "alice")
    ground, forest = on(scenario, "Stomping Ground"), on(scenario, "Forest")
    (legal,) = scenario.game.legal_targets(mage, "alice", ability_index=0)
    assert list(legal) == [ground]
    scenario.activate(mage, targets=[ground])
    resolve_all(scenario)
    assert (mage.zone, ground.zone, forest.zone) == (
        Zone.GRAVEYARD,
        Zone.GRAVEYARD,
        Zone.BATTLEFIELD,
    )


# -- Cankerbloom's three modes -------------------------------------------------


def _bloom(mode: str, *target_names: str, alice=()):
    scenario = board("Forest", "Cankerbloom", *alice, bob=target_names)
    scenario.will_choose_mode(mode, username="alice")
    return scenario


def test_cankerbloom_can_destroy_an_artifact():
    scenario = _bloom("Destroy target artifact.", "Mind Stone")
    stone = on(scenario, "Mind Stone")
    _sacrifice(scenario, "Cankerbloom", stone, "Forest")
    assert stone.zone is Zone.GRAVEYARD


def test_cankerbloom_can_destroy_an_enchantment():
    scenario = _bloom("Destroy target enchantment.", "Glorious Anthem")
    anthem = on(scenario, "Glorious Anthem")
    _sacrifice(scenario, "Cankerbloom", anthem, "Forest")
    assert anthem.zone is Zone.GRAVEYARD


def test_cankerbloom_can_proliferate():
    scenario = board("Forest", "Cankerbloom", "Grizzly Bears")
    bears = scenario.creature("Grizzly Bears", "alice")
    scenario.game.add_counters(bears, Counter.PLUS_ONE, 1)
    scenario.will_choose_mode("Proliferate.", username="alice")
    scenario.will_choose_cards(bears, username="alice")
    bloom = scenario.creature("Cankerbloom", "alice")
    scenario.activate(bloom, *scenario.untapped_sources("Forest"))
    resolve_all(scenario)
    assert bears.counters.counts[Counter.PLUS_ONE] == 2


# -- Knight of Autumn's three modes --------------------------------------------


def _knight(mode: str, *bob: str):
    scenario = board("Forest", "Forest", "Plains", hand=["Knight of Autumn"], bob=bob)
    scenario.will_choose_mode(mode, username="alice")
    return scenario


def _cast_knight(scenario):
    scenario.cast_and_resolve(
        "Knight of Autumn", *scenario.untapped_sources("Forest", "Forest", "Plains")
    )
    resolve_all(scenario)
    return scenario.creature("Knight of Autumn", "alice")


def test_knight_of_autumn_can_take_two_counters():
    knight = _cast_knight(_knight("Put two +1/+1 counters on this creature."))
    assert knight.counters.counts[Counter.PLUS_ONE] == 2


def test_knight_of_autumn_can_destroy_an_artifact():
    scenario = _knight("Destroy target artifact or enchantment.", "Mind Stone")
    stone = on(scenario, "Mind Stone")
    scenario.will_choose_targets(stone, username="alice")
    _cast_knight(scenario)
    assert stone.zone is Zone.GRAVEYARD


def test_knight_of_autumn_can_gain_four_life():
    scenario = _knight("You gain 4 life.")
    _cast_knight(scenario)
    assert scenario.player("alice").life == 24


# -- Frenzied Trapbreaker, the night face --------------------------------------


def test_frenzied_trapbreaker_is_sacrificed_to_destroy_an_artifact():
    scenario = board("Forest", bob=["Mind Stone"], hand=["Outland Liberator"])
    scenario.game.become_night()
    liberator = scenario.player("alice").hand[0]
    scenario.game.put_onto_battlefield(liberator, "alice")
    stone = on(scenario, "Mind Stone")
    wolf = scenario.creature("Frenzied Trapbreaker", "alice")
    stacked = scenario.activate(wolf, *scenario.untapped_sources("Forest"), targets=[stone])
    # CR 602.2a: the ability announced is the back face's, though paying the
    # sacrifice has already turned the card front face up.
    assert stacked.ability.face == "Frenzied Trapbreaker"
    resolve_all(scenario)
    assert (wolf.zone, stone.zone) == (Zone.GRAVEYARD, Zone.GRAVEYARD)


def test_frenzied_trapbreaker_attacking_destroys_the_defenders_enchantment():
    scenario = board(hand=["Outland Liberator"], bob=["Glorious Anthem"])
    scenario.game.become_night()
    liberator = scenario.player("alice").hand[0]
    scenario.game.put_onto_battlefield(liberator, "alice")
    wolf = scenario.creature("Frenzied Trapbreaker", "alice")
    anthem = on(scenario, "Glorious Anthem")
    wolf.summoning_sick = False
    scenario.will_choose_targets(anthem, username="alice")
    scenario.start_at(Step.DECLARE_ATTACKERS)
    scenario.attack_with(wolf)
    resolve_all(scenario)
    assert anthem.zone is Zone.GRAVEYARD


def test_frenzied_trapbreaker_attacking_cannot_destroy_its_controllers_permanent():
    scenario = board("Mind Stone", hand=["Outland Liberator"])
    scenario.game.become_night()
    liberator = scenario.player("alice").hand[0]
    scenario.game.put_onto_battlefield(liberator, "alice")
    wolf = scenario.creature("Frenzied Trapbreaker", "alice")
    stone = on(scenario, "Mind Stone", "alice")
    wolf.summoning_sick = False
    scenario.start_at(Step.DECLARE_ATTACKERS)
    scenario.attack_with(wolf)
    resolve_all(scenario)
    assert stone.zone is Zone.BATTLEFIELD


def test_outland_liberator_becomes_the_trapbreaker_at_night_and_back():
    scenario = board("Outland Liberator")
    liberator = scenario.creature("Outland Liberator", "alice")
    scenario.state_based_actions()
    assert scenario.game.day_night is DayNight.DAY
    scenario.game.become_night()
    assert liberator.name == "Frenzied Trapbreaker"
    scenario.game.become_day()
    assert liberator.name == "Outland Liberator"


# -- spells --------------------------------------------------------------------


def test_battle_display_destroys_an_artifact_and_the_knight_is_cast_later():
    scenario = board(
        "Mountain", "Mountain", "Mountain", hand=["Embereth Shieldbreaker"], bob=["Mind Stone"]
    )
    stone = on(scenario, "Mind Stone")
    first, second, third = scenario.untapped_sources(*["Mountain"] * 3)
    casting = scenario.cast("Embereth Shieldbreaker")
    casting.cast_as_adventure()
    casting.choose_targets([stone])
    scenario.pay_with(casting.begin_paying(), first)
    scenario.put_on_stack(casting)
    resolve_all(scenario)
    assert stone.zone is Zone.GRAVEYARD

    knight = scenario.cast("Embereth Shieldbreaker", from_zone=Zone.EXILE)
    knight.use_keyword("Adventure")
    scenario.pay_with(knight.begin_paying(), second, third)
    scenario.put_on_stack(knight)
    resolve_all(scenario)
    assert scenario.creature("Embereth Shieldbreaker", "alice").zone is Zone.BATTLEFIELD


def test_feed_the_swarm_destroys_and_costs_life_equal_to_mana_value():
    scenario = board("Swamp", "Swamp", hand=["Feed the Swarm"], bob=["Glorious Anthem"])
    anthem = on(scenario, "Glorious Anthem")
    scenario.cast_and_resolve(
        "Feed the Swarm", *scenario.untapped_sources("Swamp", "Swamp"), targets=[anthem]
    )
    scenario.state_based_actions()
    assert anthem.zone is Zone.GRAVEYARD
    assert scenario.player("alice").life == 17


def test_feed_the_swarm_destroys_an_opponents_creature():
    scenario = board("Swamp", "Swamp", hand=["Feed the Swarm"], bob=["Grizzly Bears"])
    bears = on(scenario, "Grizzly Bears")
    scenario.cast_and_resolve(
        "Feed the Swarm", *scenario.untapped_sources("Swamp", "Swamp"), targets=[bears]
    )
    scenario.state_based_actions()
    assert bears.zone is Zone.GRAVEYARD
    assert scenario.player("alice").life == 18


@pytest.mark.parametrize("own", ["Grizzly Bears", "Glorious Anthem"])
def test_feed_the_swarm_cannot_target_your_own_permanent(own):
    scenario = board("Swamp", "Swamp", own, hand=["Feed the Swarm"], bob=["Grizzly Bears"])
    mine = on(scenario, own, "alice")
    with pytest.raises(ValueError):
        scenario.cast_and_resolve(
            "Feed the Swarm", *scenario.untapped_sources("Swamp", "Swamp"), targets=[mine]
        )
    assert mine.zone is Zone.BATTLEFIELD


# -- Heritage Reclamation: three modes ----------------------------------------


def _reclamation(mode: int, pick):
    scenario = (
        Scenario()
        .player(
            "alice",
            hand=["Heritage Reclamation"],
            battlefield=["Forest", "Forest"],
            library=["Island"] * 3,
        )
        .player("bob", battlefield=["Sol Ring", "Leyline Binding"], graveyard=["Opt", "Island"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    target = pick(scenario)
    casting = scenario.cast("Heritage Reclamation")
    casting.choose_modes([mode])
    casting.choose_targets(target)
    scenario.pay_with(casting.begin_paying(), *scenario.untapped_sources("Forest", "Forest"))
    scenario.put_on_stack(casting)
    scenario.resolve_top()
    return scenario, target


@pytest.mark.parametrize(("mode", "name"), [(1, "Sol Ring"), (2, "Leyline Binding")])
def test_heritage_reclamation_destroys_the_artifact_or_enchantment(mode: int, name: str):
    scenario, (target,) = _reclamation(mode, lambda s: [s.find(name, Zone.BATTLEFIELD, "bob")])

    assert target.zone is Zone.GRAVEYARD
    assert scenario.player("alice").hand == []


def test_heritage_reclamation_exiles_a_graveyard_card_and_draws():
    scenario, (target,) = _reclamation(3, lambda s: [s.find("Opt", Zone.GRAVEYARD, "bob")])

    assert target.zone is Zone.EXILE
    assert [c.name for c in scenario.player("alice").hand] == ["Island"]


def test_heritage_reclamation_third_mode_draws_with_no_target():
    """ "Exile up to one target card": zero targets is legal and still draws."""
    scenario, _ = _reclamation(3, lambda s: [])

    assert [c.name for c in scenario.player("alice").hand] == ["Island"]


def test_obsidian_charmaw_targets_only_nonbasic_lands_of_an_opponent():
    scenario = (
        Scenario()
        .player(
            "alice", hand=["Obsidian Charmaw"], battlefield=["Mountain"] * 5 + ["Underground Sea"]
        )
        .player("bob", battlefield=["Underground Sea", "Abandoned Air Temple", "Island"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)

    sea = scenario.find("Underground Sea", Zone.BATTLEFIELD, "bob")
    temple = scenario.find("Abandoned Air Temple", Zone.BATTLEFIELD, "bob")
    scenario.cast_and_resolve("Obsidian Charmaw", *scenario.untapped_sources(*["Mountain"] * 5))
    scenario.pass_until_resolved()

    (asked,) = [d for d in scenario.game.decisions.asked if d.kind is DecisionKind.CHOOSE_TARGETS]
    assert set(asked.targets) == {TargetRef.to_card(sea), TargetRef.to_card(temple)}
    assert [land.zone for land in (sea, temple)].count(Zone.GRAVEYARD) == 1
