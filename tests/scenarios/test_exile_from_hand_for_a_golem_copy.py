"""Nexus of Becoming: a 3/3 Golem artifact creature copy of a card exiled from hand.

CR 707.9b (the exceptions are part of the copiable values), CR 205.1b ("in addition to
its other types"), CR 707.8a (each face of a double-faced token is modified),
CR 707.9d (an ability that defines the replaced size is not copied).
"""

import pytest

from magic_cards_model.data.printing_pool import resolve_printing
from magic_cards_model.machines import Step
from magic_cards_model.models import Zone
from magic_cards_model.models.card import Type
from tests.scenarios.harness import Scenario

NEXUS = "Nexus of Becoming"


def _combat(hand: list[str], exile: str | None, library=("Island",) * 3):
    scenario = (
        Scenario()
        .player("alice", battlefield=[NEXUS], hand=hand, library=list(library))
        .player("bob", library=["Island"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    alice = scenario.player("alice")
    picked = [card for card in (*alice.hand, *alice.library) if card.name == exile][:1]
    scenario.will_choose_cards(*picked, username="alice", source=NEXUS)
    scenario.advance()
    scenario.game.put_triggers_on_stack()
    while scenario.game.stack:
        scenario.resolve_top()
    return scenario


def _token(scenario):
    (token,) = [card for card in scenario.game.battlefield if card.token]
    return token, scenario.game.characteristics_of(token)


@pytest.mark.parametrize(
    ("name", "subtypes"),
    [
        ("Grizzly Bears", {"Bear", "Golem"}),
        ("Sol Ring", {"Golem"}),
        ("Smuggler's Copter", {"Vehicle", "Golem"}),
        ("Ravenous Demon", {"Demon", "Golem"}),
        ("Bonecrusher Giant", {"Giant", "Golem"}),
        ("Tarmogoyf", {"Lhurgoyf", "Golem"}),
        ("Territorial Kavu", {"Kavu", "Golem"}),
        ("Lumbering Worldwagon", {"Vehicle", "Golem"}),
    ],
)
def test_the_token_is_a_three_three_golem_artifact_creature_too(name, subtypes):
    scenario = _combat([name], name)
    token, has = _token(scenario)
    assert token.name == name and token.controller == "alice"
    assert {Type.ARTIFACT, Type.CREATURE} <= set(has.types)
    assert set(has.subtypes) == subtypes
    assert (has.power, has.toughness) == (3, 3)
    assert [card.name for card in scenario.game.shared_zones[Zone.EXILE]] == [name]


def test_only_the_size_ability_is_left_out_of_the_copy():
    _, has = _token(_combat(["Territorial Kavu"], "Territorial Kavu"))
    printed = resolve_printing("Territorial Kavu").oracle_text.split("\n")
    assert list(has.abilities) == [line for line in printed if not line.startswith("Domain")]


def test_an_adventure_keeps_its_printed_characteristics():
    # CR 716.2: they are those of a spell, not of the permanent the token copies.
    token, _ = _token(_combat(["Bonecrusher Giant"], "Bonecrusher Giant"))
    assert token.card.card_faces[1] == resolve_printing("Bonecrusher Giant").card_faces[1]
    assert token.card.type_line == (
        "Artifact Creature \u2014 Giant Golem // Instant \u2014 Adventure"
    )


def test_both_faces_of_a_double_faced_card_change():
    token, _ = _token(_combat(["Ravenous Demon"], "Ravenous Demon"))
    token.transform()
    assert token.name == "Archdemon of Greed"
    assert (token.power, token.toughness) == (3, 3)
    assert "Golem" in token.subtypes


def test_the_copys_own_enters_ability_triggers():
    scenario = _combat(["Thraben Inspector"], "Thraben Inspector")
    assert "Clue Token" in scenario.battlefield_names()


def test_the_drawn_card_can_be_the_one_exiled():
    scenario = _combat([], "Ornithopter", library=("Ornithopter",))
    assert _token(scenario)[0].name == "Ornithopter"
    assert scenario.player("alice").hand == []


def test_declining_draws_and_makes_no_token():
    scenario = _combat(["Grizzly Bears"], None)
    assert sorted(card.name for card in scenario.player("alice").hand) == [
        "Grizzly Bears",
        "Island",
    ]
    assert scenario.battlefield_names() == [NEXUS]


def test_no_artifact_or_creature_card_asks_nothing():
    scenario = _combat(["Lightning Bolt"], None)
    assert scenario.questions_asked() == []
    assert scenario.game.shared_zones[Zone.EXILE] == []


def test_it_does_not_trigger_in_the_opponents_combat():
    scenario = _combat([], None)
    hand = len(scenario.player("alice").hand)
    while not (scenario.turn.active_player == "bob" and scenario.step is Step.BEGINNING_OF_COMBAT):
        scenario.advance()
    scenario.game.put_triggers_on_stack()
    assert scenario.game.stack == []
    assert len(scenario.player("alice").hand) == hand
