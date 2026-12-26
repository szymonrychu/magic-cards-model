"""Clause files: every one loads, the gate refuses a changed reading, the pilot cards play."""

import json
from pathlib import Path

import pytest

from magic_cards_model.clauses import gate, loader, run
from magic_cards_model.clauses.schema import ClauseFile
from magic_cards_model.machines import Step
from magic_cards_model.machines.casting import MarkedExile
from magic_cards_model.machines.effects.dispatch import _ability_effect_or_notice
from magic_cards_model.machines.keywords import equip_activation
from magic_cards_model.models import Zone
from magic_cards_model.models.card_state import Counter
from magic_cards_model.support import card_support
from tests.cards import pool
from tests.scenarios.harness import Scenario

FILES = sorted(path.name for path in loader.DIRECTORY.glob("*.json"))


def _file(start: str) -> tuple[str, dict]:
    (name,) = [name for name in FILES if name.startswith(start)]
    return name, json.loads((loader.DIRECTORY / name).read_text())


@pytest.mark.parametrize("name", FILES)
def test_every_clause_file_is_accepted_and_its_readers_still_refuse(name):
    data = json.loads((loader.DIRECTORY / name).read_text())
    assert loader.check(name, data) is None
    if data["kind"] == "spell":
        read = _ability_effect_or_notice(data["clause"])
        assert read is None or read.__name__.endswith("_notice_only"), (
            "a reader reads this clause now: delete the file"
        )


@pytest.mark.parametrize("card", ["Inevitable Betrayal", "Luxior, Giada's Gift"])
def test_pilot_card_is_handled_by_its_clause_file(card):
    support = card_support(pool()[card])
    assert support.status == "handled"
    assert any(clause.source.startswith("clause:") for clause in support.clauses)


def _without_step(data: dict) -> None:
    del data["steps"][-1]


def _other_number(data: dict) -> None:
    data["play"]["expect"] = {"opponent.library_size": 7}


def _play_that_shows_nothing(data: dict) -> None:
    data["play"].update(choices=[], expect={"shuffles": 1})


def _set(step: int, field: str, value: object):
    def change(data: dict) -> None:
        data["steps"][step][field] = value

    return change


@pytest.mark.parametrize(
    ("start", "change"),
    [
        ("search", _without_step),
        ("search", _other_number),
        ("search", _set(0, "filter", "card")),
        ("search", _set(2, "player", "you")),
        ("search", _set(2, "player", "target:1")),
        ("search", _play_that_shows_nothing),
        ("equipped", _without_step),
        ("equipped", _set(0, "modification", {"kind": "remove_type", "card_type": "artifact"})),
    ],
)
def test_the_gate_refuses_a_changed_file(start, change):
    name, data = _file(start)
    change(data)
    assert loader.check(name, data) is not None


#: A triggered clause with a "may", an "if" and named results, which no file
#: on disk has: for the checks that need no play.
CONDITIONAL = {
    "clause": "when this creature enters, look at target opponent's hand. you may choose a "
    "nonland card from it. if you do, that player exiles that card, then draws a card.",
    "kind": "triggered",
    "when": "when this creature enters",
    "steps": [
        {
            "text": "look at target opponent's hand",
            "op": "look_at_hand",
            "player": "target:0",
            "as": "seen",
        },
        {
            "text": "you may choose a nonland card from it",
            "op": "choose_cards",
            "chooser": "you",
            "from": "seen",
            "filter": "nonland card",
            "may": True,
            "as": "chosen",
        },
        {
            "text": "if you do, that player exiles that card",
            "op": "exile",
            "if": "chosen",
            "cards": "chosen",
            "by": "target:0",
        },
        {"text": "draws a card", "op": "draw", "if": "chosen", "player": "target:0"},
    ],
    "play": {"expect": {"shuffles": 0}},
    "cards": ["Salt Vampire"],
}


@pytest.mark.parametrize(
    "change",
    [
        _without_step,
        _set(3, "count", 2),
        _set(1, "may", False),
        _set(3, "if", None),
        _set(2, "cards", "seen"),
    ],
)
def test_the_gate_refuses_a_changed_condition_or_result(change):
    data = json.loads(json.dumps(CONDITIONAL))
    gate.read_steps(ClauseFile.model_validate(data))
    change(data)
    with pytest.raises(gate.Refused):
        gate.read_steps(ClauseFile.model_validate(data))


def _resolve_all(scenario) -> None:
    while not scenario.game.stack_is_empty:
        scenario.resolve_top()


def test_inevitable_betrayal_from_suspend_takes_a_creature_from_the_opponent():
    scenario = (
        Scenario()
        .manual_turn_based_actions()
        .player("alice", hand=["Inevitable Betrayal"], battlefield=["Island"] * 3)
        .player("bob", library=["Island", "Grizzly Bears"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    action = MarkedExile.suspend(
        scenario.game, scenario.find("Inevitable Betrayal", Zone.HAND), "alice"
    )
    payment = action.begin_paying()
    scenario.auto_pay(payment, username="alice")
    action.take()
    card = scenario.find("Inevitable Betrayal", Zone.EXILE)
    bears = scenario.find("Grizzly Bears", Zone.LIBRARY, "bob")
    scenario.will_choose_cards(bears)
    while card.zone is Zone.EXILE:
        scenario.advance()
        _resolve_all(scenario)

    assert card.counter_count(Counter.TIME) == 0
    assert card.zone is Zone.GRAVEYARD
    assert (bears.zone, bears.controller, bears.owner) == (Zone.BATTLEFIELD, "alice", "bob")


def test_luxior_equips_a_planeswalker_into_a_creature():
    scenario = (
        Scenario()
        .player(
            "alice",
            battlefield=["Luxior, Giada's Gift", "Karn, Scion of Urza", "Island"],
        )
        .player("bob")
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    karn = scenario.find("Karn, Scion of Urza", Zone.BATTLEFIELD)
    luxior = scenario.find("Luxior, Giada's Gift", Zone.BATTLEFIELD)
    activation = equip_activation(scenario.game, luxior, karn, "alice")
    payment = activation.begin_paying()
    scenario.auto_pay(payment, username="alice")
    activation.activate()
    _resolve_all(scenario)

    computed = scenario.game.characteristics_of(karn)
    assert [card_type.value for card_type in computed.types] == ["creature"]
    loyalty = karn.counters.as_dict()["loyalty"]
    assert (computed.power, computed.toughness) == (loyalty, loyalty)


def _step(text: str, op: str = "oracle") -> dict:
    return {"text": text, "op": op}


@pytest.mark.parametrize(
    ("clause", "steps", "reason"),
    [
        (
            "draw a card. that player discards a card.",
            [_step("draw a card"), _step("that player discards a card")],
            "point back",
        ),
        (
            "each opponent discards a card and loses 2 life.",
            [_step("each opponent discards a card"), _step("loses 2 life")],
            "whole sentence",
        ),
        (
            "draw a card. you gain 3 life.",
            [_step("draw a card. you gain 3 life")],
            "one sentence",
        ),
        (
            "draw a card. if you do, this creature deals 3 damage to each opponent.",
            [
                _step("draw a card"),
                _step("if you do, this creature deals 3 damage to each opponent"),
            ],
            "condition",
        ),
        (
            "target player loses 2 life. target player draws a card.",
            [_step("target player loses 2 life"), _step("target player draws a card")],
            "another target",
        ),
        (
            "look at target opponent's hand. you may choose a nonland card from it. draw a card.",
            [
                {
                    **_step("look at target opponent's hand", "look_at_hand"),
                    "player": "target:0",
                    "as": "seen",
                },
                {
                    **_step("you may choose a nonland card from it", "choose_cards"),
                    "chooser": "you",
                    "from": "seen",
                    "filter": "nonland card",
                    "may": True,
                    "as": "chosen",
                },
                _step("draw a card"),
            ],
            "follow a may",
        ),
    ],
)
def test_an_oracle_step_keeps_its_sentence_and_its_subject(clause, steps, reason):
    data = {"clause": clause, "kind": "spell", "steps": steps, "cards": ["Bribery"]}
    with pytest.raises(gate.Refused, match=reason):
        gate.read_steps(ClauseFile.model_validate({**data, "play": {"expect": {"shuffles": 0}}}))


PLAYS = {
    "spell on the stack": (
        "spell",
        "Counterspell",
        {
            "you": {"battlefield": ["Island"] * 2},
            "opponent": {"battlefield": ["Mountain"]},
            "opponent_casts": "Lightning Bolt",
            "expect": {"opponent.graveyard": ["Lightning Bolt"], "you.life": 20},
        },
    ),
    "creature target": (
        "spell",
        "Fatal Push",
        {
            "you": {"battlefield": ["Swamp"]},
            "opponent": {"battlefield": ["Grizzly Bears"]},
            "targets": ["Grizzly Bears"],
            "expect": {"opponent.graveyard": ["Grizzly Bears"]},
        },
    ),
    "land": ("triggered", "Bojuka Bog", {"expect": {"you.battlefield": []}}),
    "upkeep": (
        "triggered",
        "Dark Confidant",
        {
            "you": {"battlefield": ["Dark Confidant"], "library": ["Grizzly Bears"]},
            "until": "upkeep",
            "expect": {"you.life": 18, "you.hand": ["Grizzly Bears"]},
        },
    ),
}


@pytest.mark.parametrize("name", PLAYS)
def test_the_play_block_drives(name):
    kind, card, play = PLAYS[name]
    text = pool()[card].front_oracle_text
    lines = [text] if kind == "spell" else text.split("\n")
    clause = max((loader.normalize(card, line) for line in lines), key=len)
    data = {"clause": clause, "kind": kind, "steps": [{}], "play": play, "cards": [card]}
    assert run.play(ClauseFile.model_validate(data)) is None


def test_no_operation_reads_text():
    for path in (Path(loader.__file__).parent / "ops").glob("*.py"):
        assert "import re\n" not in path.read_text(), path.name
