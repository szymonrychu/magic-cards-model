"""Tezzeret, Cruel Captain: each ability, and the emblem's own trigger.

CR 608.2c (the second sentence reads the target after the first), CR 205.1b ("becomes
an artifact creature" keeps prior types and replaces creature types), CR 613.4b (the
0/0 is a base size, so counters add to it), CR 114.4 (an emblem's abilities function
in the command zone).
"""

import pytest

from magic_cards_model.machines import Step
from magic_cards_model.models import Zone
from magic_cards_model.models.card import Type
from magic_cards_model.models.card_state import Counter
from tests.scenarios.harness import Scenario

TEZZERET = "Tezzeret, Cruel Captain"


def _board(*others: str, loyalty: int | None = None, **alice):
    scenario = (
        Scenario()
        .player("alice", battlefield=[TEZZERET, *others], **alice)
        .player("bob", library=["Island"] * 3)
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    tezzeret = scenario.find(TEZZERET, Zone.BATTLEFIELD)
    if loyalty is not None:
        tezzeret.add_counters(Counter.LOYALTY, loyalty - tezzeret.counters[Counter.LOYALTY])
    return scenario, tezzeret


def _resolve(scenario) -> None:
    scenario.game.put_triggers_on_stack()
    while scenario.game.stack:
        scenario.resolve_top()


def test_an_artifact_you_control_entering_adds_loyalty():
    scenario, tezzeret = _board(hand=["Ornithopter"])
    before = tezzeret.counters[Counter.LOYALTY]
    scenario.cast_and_resolve("Ornithopter")
    _resolve(scenario)
    assert tezzeret.counters[Counter.LOYALTY] == before + 1


@pytest.mark.parametrize(
    ("name", "counters"), [("Ornithopter", 1), ("Sol Ring", 0), ("Grizzly Bears", 0)]
)
def test_zero_untaps_and_grows_only_an_artifact_creature(name, counters):
    scenario, tezzeret = _board(name)
    target = scenario.find(name, Zone.BATTLEFIELD)
    target.tapped = True
    before = tezzeret.counters[Counter.LOYALTY]
    scenario.activate(tezzeret, index=0, targets=[target])
    _resolve(scenario)
    assert not target.tapped
    assert target.counters[Counter.PLUS_ONE] == counters
    assert tezzeret.counters[Counter.LOYALTY] == before


def test_minus_three_finds_a_cheap_artifact():
    scenario, tezzeret = _board(library=["Island", "Hangarback Walker", "Smuggler's Copter"])
    tezzeret.add_counters(Counter.LOYALTY, 3)
    library = scenario.player("alice").library
    walker = next(card for card in library if card.name == "Hangarback Walker")
    scenario.will_choose_cards(walker)
    scenario.activate(tezzeret, index=1)
    _resolve(scenario)
    # CR 202.3e: X is 0 in the library, so the Walker's mana value is 0.
    assert [card.name for card in scenario.player("alice").hand] == ["Hangarback Walker"]
    assert [set(q.cards) for q in scenario.questions_asked() if q.cards] == [{walker.id}]


def _emblem_combat(name: str):
    scenario, tezzeret = _board(name, loyalty=7)
    scenario.activate(tezzeret, index=2)
    _resolve(scenario)
    assert tezzeret.zone is Zone.GRAVEYARD
    target = scenario.find(name, Zone.BATTLEFIELD)
    (emblem,) = scenario.game.emblems_of("alice")
    scenario.choose_trigger_targets(emblem.name, [target])
    scenario.advance()
    _resolve(scenario)
    return scenario, target, scenario.game.characteristics_of(target)


@pytest.mark.parametrize(
    ("name", "size", "subtypes"),
    [
        ("Sol Ring", (3, 3), {"Robot"}),
        ("Smuggler's Copter", (3, 3), {"Vehicle", "Robot"}),
        ("Ornithopter", (3, 5), {"Thopter"}),
        ("Obsidian Battle-Axe", (3, 3), {"Equipment", "Robot"}),
    ],
)
def test_the_emblem_puts_counters_and_animates_a_noncreature(name, size, subtypes):
    scenario, target, has = _emblem_combat(name)
    assert target.counters[Counter.PLUS_ONE] == 3
    assert {Type.ARTIFACT, Type.CREATURE} <= set(has.types)
    assert (has.power, has.toughness) == size
    assert set(has.subtypes) == subtypes
    assert target.zone is Zone.BATTLEFIELD


def test_the_animation_lasts_and_the_artifact_keeps_its_abilities():
    scenario, target, _ = _emblem_combat("Sol Ring")
    while scenario.turn.active_player == "alice":
        scenario.advance()
    has = scenario.game.characteristics_of(target)
    assert has.is_creature and (has.power, has.toughness) == (3, 3)
    assert any("Add {C}{C}" in str(ability) for ability in has.abilities)
