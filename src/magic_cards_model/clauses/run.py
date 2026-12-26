"""Runs clause steps: in a live game, and in a file's own `play` block."""

import functools
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ..machines import abilities
from ..machines.casting import Casting
from ..machines.decisions import DecisionKind, ScriptedAnswer, source_id_of
from ..machines.keywords import equip_activation
from ..machines.triggers import AbilityOnStack
from ..machines.turn import Step as TurnStep
from ..models.card import Card, Type
from ..models.card_state import CardState
from ..models.game import Game
from ..models.player import Player
from ..models.zone import Zone
from .schema import ClauseFile, Step

PRINTINGS = Path(__file__).parent.parent / "data" / "printings"


@dataclass
class Context:
    """One resolution: the game, what is resolving, and the named results so far."""

    game: Game
    resolving: object
    targets: list
    results: dict = field(default_factory=dict)

    @property
    def kind(self) -> str:
        """Which reader ladder an oracle step uses."""
        return "triggered" if isinstance(self.resolving, AbilityOnStack) else "spell"

    @property
    def source(self) -> str:
        item = self.resolving
        return item.source_name if isinstance(item, AbilityOnStack) else item.name

    @property
    def source_id(self) -> str | None:
        return source_id_of(self.resolving)

    @property
    def you(self) -> Player:
        return self.game.controller_of(self.resolving)

    def player(self, ref: str) -> Player | None:
        """`None` for a target that is gone (CR 608.2b)."""
        if ref == "you":
            return self.you
        players = [target for target in self.targets if isinstance(target, Player)]
        index = int(ref.removeprefix("target:"))
        return players[index] if index < len(players) else None


def effect(steps: Sequence[Step]) -> Callable:
    def from_clause_file(game: Game, resolving: object) -> None:
        targets = game.resolve_targets(resolving) if resolving.targets else []
        context = Context(game, resolving, targets)
        for step in steps:
            if step.if_ and not context.results.get(step.if_):
                continue
            result = step.run(context)
            if step.as_:
                context.results[step.as_] = result

    return from_clause_file


def builder(steps: Sequence[Step], line: str, source_line: Callable) -> Callable:
    def build(source: CardState, timestamp: int, targets, context) -> list:
        return [
            effect
            for step in steps
            for effect in step.effects(source, timestamp, source_line(source, line))
        ]

    return build


def event_of(data: ClauseFile) -> object:
    return abilities._parse_line(data.clause, [], "")[0].event


@functools.cache
def _printing(name: str) -> Card:
    slug = re.sub(r"[^a-z0-9]", "_", name.split("//")[0].strip().lower()).strip("_")
    return Card.model_validate(json.loads((PRINTINGS / f"{slug}.json").read_text()))


def _find(cards: Sequence[CardState], name: str) -> CardState:
    return next(card for card in cards if card.name == name)


class Skipped:
    """A step left out of a replay: it does nothing and names an empty result."""

    def __init__(self, step: Step) -> None:
        self.as_, self.if_ = step.as_, step.if_

    def run(self, context: Context) -> list:
        return []

    def effects(self, source, timestamp, source_ability) -> list:
        return []


def play(data: ClauseFile) -> str | None:
    """Plays the example through the engine; why it failed, or `None`."""
    from .loader import normalize

    name = data.play.card or data.cards[0]
    text = _printing(name).front_oracle_text
    if data.clause not in {normalize(name, part) for part in (text, *text.split("\n"))}:
        return f"{name} does not print this clause"
    sides = {"you": data.play.you, "opponent": data.play.opponent}
    players = []
    for username, side in sides.items():
        player = Player(username=username, life=20)
        hand = side.hand
        if username == "you" and data.kind in ("spell", "triggered"):
            hand = [name, *hand]
        for zone, names in (
            (Zone.HAND, hand),
            (Zone.LIBRARY, side.library),
            (Zone.GRAVEYARD, side.graveyard),
        ):
            for card in names:
                player.add(CardState(card=_printing(card), zone=zone), zone)
        players.append(player)
    game = Game(
        players=players,
        automatic_turn_based_actions=False,
        schema_version=Game.CURRENT_SCHEMA_VERSION,
    )
    for username, side in sides.items():
        for card in side.battlefield:
            state = CardState(
                card=_printing(card), zone=Zone.BATTLEFIELD, controller=username, owner=username
            )
            state.bind_to_game(game)
            game.battlefield.append(state)
    game.untap_step()
    game.turn.advance_to(TurnStep.PRECOMBAT_MAIN)
    game.sync_priority_with_step()
    everything = [c for p in game.players for zone in p.zones.values() for c in zone]
    for choice in data.play.choices:
        picked = _find(everything, choice)
        game.decisions.add(ScriptedAnswer(kind=DecisionKind.CHOOSE_CARDS, value=(picked.id,)))
    _act(game, data, name)
    while not game.stack_is_empty:
        game.resolve_top()
    for key, wanted in data.play.expect.items():
        if (found := _observe(game, key)) != (
            wanted if isinstance(wanted, int) else sorted(wanted)
        ):
            return f"expected {key} = {wanted}, got {found}"
    return None


def _act(game: Game, data: ClauseFile, name: str) -> None:
    """The real thing a player does with the card: cast, activate or equip."""
    mine = game.permanents_controlled_by("you")

    def paid(payment) -> None:
        payment.auto_tap(mine)
        payment.pay()

    if data.kind == "static":
        if data.play.equip is not None:
            source, target = _find(mine, name), _find(mine, data.play.equip)
            equip = equip_activation(game, source, target, "you")
            paid(equip.begin_paying())
            equip.activate()
    elif data.kind == "activated":
        source = _find(mine, name)
        paid(game.begin_activating(source, 0, "you"))
        game.activate_ability(source, 0, "you")
    else:
        spell = _find(game.player("you").cards_in(Zone.HAND), name)
        casting = Casting(spell=spell, caster="you", origin_zone=Zone.HAND, game=game)
        if casting.targeting.requirements:
            casting.choose_targets(["opponent"])
        paid(casting.begin_paying())
        game.put_on_stack(casting.cast(), "you")
        game.retain_priority("you")


def _observe(game: Game, key: str) -> list[str] | int:
    if key == "shuffles":
        return game.shuffles_performed
    if key.endswith(".life"):
        return game.player(key.removesuffix(".life")).life
    what, colon, name = key.partition(":")
    if colon:
        if what == "counters":
            kind, _, name = name.partition(":")
            return _find(game.battlefield, name).counters.as_dict().get(kind, 0)
        if what in ("power", "toughness"):
            return getattr(game.characteristics_of(_find(game.battlefield, name)), what)
        raise ValueError(f"unknown expect key {key!r}")
    if key.startswith("is_"):
        kind = Type(key.removeprefix("is_"))
        board = game.battlefield
        return sorted(c.name for c in board if kind in game.characteristics_of(c).types)
    username, _, zone_name = key.partition(".")
    zone = Zone(zone_name.removesuffix("_size"))
    if zone is Zone.BATTLEFIELD:
        cards = [c for c in game.permanents_controlled_by(username) if Type.LAND not in c.types]
    elif zone in game.shared_zones:
        cards = [c for c in game.shared_zones[zone] if c.owner == username]
    else:
        cards = game.player(username).cards_in(zone)
    return len(cards) if zone_name.endswith("_size") else sorted(c.name for c in cards)
