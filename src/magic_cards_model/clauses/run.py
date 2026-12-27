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
from ..machines.triggers.collect import split_compound_events
from ..machines.turn import Step as TurnStep
from ..models.card import Card, Type
from ..models.card_state import CardState, ExileMarker, TargetRef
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
    #: (name, controller) of each target before any step runs, `None` for a
    #: player: a countered spell is its card again (CR 608.2h).
    last_known: list = field(init=False)

    def __post_init__(self) -> None:
        self.last_known = [
            None if isinstance(t, Player) else (t.name, self.game.controller_of(t))
            for t in self.targets
        ]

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


def events_of(data: ClauseFile) -> list:
    """Every event the clause's condition watches ("enters or leaves" is two)."""
    printed = abilities._parse_line(data.clause, [], "")
    return [a.event for a in split_compound_events(printed, "this permanent", legendary=False)]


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
        if username == "you" and data.kind in ("spell", "triggered") and not data.play.until:
            hand = [name, *hand]
        elif username == "opponent" and data.play.opponent_casts:
            hand = [data.play.opponent_casts, *hand]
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
    for permanent in data.play.tapped:
        _find(game.battlefield, permanent).tapped = True
    game.turn.advance_to(TurnStep.PRECOMBAT_MAIN)
    game.sync_priority_with_step()
    everything = [c for p in game.players for zone in p.zones.values() for c in zone]
    everything += game.battlefield
    for choice in data.play.choices:
        picked = _find(everything, choice)
        game.decisions.add(ScriptedAnswer(kind=DecisionKind.CHOOSE_CARDS, value=(picked.id,)))
    _act(game, data, name)
    for ref in data.play.new_targets:
        answer = (TargetRef.coerce(_target(game, ref)),)
        game.decisions.add(ScriptedAnswer(kind=DecisionKind.CHOOSE_TARGETS, value=answer))
    while not game.stack_is_empty:
        game.resolve_top()
    for key, wanted in data.play.expect.items():
        if (found := _observe(game, key)) != (
            wanted if isinstance(wanted, int) else sorted(wanted)
        ):
            return f"expected {key} = {wanted}, got {found}"
    return None


def _target(game: Game, ref: str) -> str | CardState:
    if ref in ("you", "opponent"):
        return ref
    return _find([*game.battlefield, *game.stack], ref)


def _cast(game: Game, caster: str, name: str, targets: list[str]) -> None:
    spell = _find(game.player(caster).cards_in(Zone.HAND), name)
    casting = Casting(spell=spell, caster=caster, origin_zone=Zone.HAND, game=game)
    if targets or casting.targeting.requirements:
        casting.choose_targets([_target(game, ref) for ref in targets or ["opponent"]])
    payment = casting.begin_paying()
    payment.auto_tap(game.permanents_controlled_by(caster))
    payment.pay()
    game.put_on_stack(casting.cast(), caster)
    game.retain_priority(caster)


def _run_until(game: Game, step: TurnStep) -> None:
    """Passes turns until something triggers in your next `step`."""
    for _ in range(60):
        game.advance(game.turn.active_player)
        if game.turn.step is step and game.turn.active_player == "you":
            game.put_triggers_on_stack()
            return
        while not game.stack_is_empty:
            game.resolve_top()
    raise ValueError(f"no {step.value} step reached")


def _act(game: Game, data: ClauseFile, name: str) -> None:
    """The real thing a player does with the card: cast, play, activate, equip or wait."""
    play = data.play
    mine = game.permanents_controlled_by("you")
    targets = [_target(game, ref) for ref in play.targets]
    if play.targets and data.kind == "triggered":
        game.choose_trigger_targets(name, targets)

    def paid(payment) -> None:
        payment.auto_tap(mine)
        payment.pay()

    if data.kind == "static":
        if play.equip is not None:
            equip = equip_activation(game, _find(mine, name), _find(mine, play.equip), "you")
            paid(equip.begin_paying())
            equip.activate()
    elif play.until:
        _run_until(game, TurnStep(play.until))
    elif data.kind == "activated":
        source = _find(mine, name)
        paid(game.begin_activating(source, 0, "you", targets=targets or None))
        game.activate_ability(source, 0, "you", targets=targets or None)
    elif _printing(name).is_land:
        game.play_land(_find(game.player("you").cards_in(Zone.HAND), name), "you")
        game.put_triggers_on_stack()
    else:
        if play.opponent_casts:
            game.pass_priority("you")
            _cast(game, "opponent", play.opponent_casts, [])
            game.pass_priority("opponent")
            play = play.model_copy(update={"targets": play.targets or [play.opponent_casts]})
        # A trigger's targets are not the spell's (CR 603.3d).
        _cast(game, "you", name, [] if data.kind == "triggered" else play.targets)


def _observe(game: Game, key: str) -> list[str] | int:
    if key == "shuffles":
        return game.shuffles_performed
    if key.endswith(".life"):
        return game.player(key.removesuffix(".life")).life
    what, colon, name = key.partition(":")
    if key == "tapped":
        return sorted(c.name for c in game.battlefield if c.tapped)
    if key == "skips_next_untap":
        return sorted(c.name for c in game.battlefield if c.exerted)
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
    if zone_name == "plotted":
        return sorted(
            c.name
            for c in game.shared_zones[Zone.EXILE]
            if c.owner == username
            and c.exile_annotation is not None
            and c.exile_annotation.marker is ExileMarker.PLOTTED
        )
    zone = Zone(zone_name.removesuffix("_size"))
    if zone is Zone.BATTLEFIELD:
        cards = [c for c in game.permanents_controlled_by(username) if Type.LAND not in c.types]
    elif zone in game.shared_zones:
        cards = [c for c in game.shared_zones[zone] if c.owner == username]
    else:
        cards = game.player(username).cards_in(zone)
    return len(cards) if zone_name.endswith("_size") else sorted(c.name for c in cards)
