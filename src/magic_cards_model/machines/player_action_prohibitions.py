"""Static "players can't ..." prohibitions on player actions (CR 101.2: a
prohibition beats the permission or instruction it forbids), read live off the
computed ability lines of every permanent on the battlefield (CR 613.5):

- "Players can't pay life or sacrifice creatures to cast spells or activate
  abilities." (Angel of Jubilation) and "Players can't pay life to cast spells
  or to activate abilities that aren't mana abilities." (Karn's Sylex): a cost
  that pays life or sacrifices such a permanent is refused (`payment_refusal`,
  asked by `CostComponent.why_not`, so a Phyrexian symbol's life is covered).
- "Players can't search libraries." (Mindlock Orb) and its variant "Any player
  may pay {2} for that player to ignore this effect until end of turn."
  (Leonin Arbiter): `library_search_blocked`, asked by `Game.search_library`.
- "Spells and abilities your opponents control can't cause you to sacrifice
  permanents." (Sigarda, Host of Herons; Tajuru Preserver) and "... can't
  cause you to discard cards or sacrifice permanents." (Tamiyo, Collector of
  Tales): `sacrifice_caused_by_opponent`, asked by `Game.sacrifice`, and
  `discard_caused_by_opponent`, asked by `Game.discard_cards`, while a stack
  object of an opponent resolves. A cleanup-step discard is the game's, not a
  spell's or ability's, and is never stopped.
- "Players can't pay life or sacrifice nonland permanents to cast spells or
  activate abilities." (Yasharn, Implacable Earth): "nonland permanents" is
  every permanent but a land (CR 205.2a).
- "Each opponent can't venture into the dungeon more than once each turn."
  (Keen-Eared Sentry): `venture_refused`.
- "You can't sacrifice Treasure tokens." (Quark, Humble Proprietor):
  `token_sacrifice_banned`, asked by `attacking_statics.cant_be_sacrificed`,
  the one gate every sacrifice and sacrifice cost already passes (CR 701.21a).
"""

import re
from functools import cache
from typing import TYPE_CHECKING, NamedTuple

from magic_cards_model.text_norm import collapsed

from ..models.card import Type
from ..models.card_state import CardState
from ..models.mana import ManaCost

if TYPE_CHECKING:
    from ..models.game import Game

_PAYMENT_RE = re.compile(
    r"^players can't (?P<acts>.+?) to cast spells(?: or to activate abilities| or activate "
    r"abilities)(?P<nonmana> that aren't mana abilities)?\.?$",
    re.IGNORECASE,
)
_SEARCH_RE = re.compile(
    r"^players can't search libraries\.?(?P<pay> any player may pay (?P<cost>\{\d+\}) for that "
    r"player to ignore this effect until end of turn\.?)?$",
    re.IGNORECASE,
)
_CAUSE_SACRIFICE_RE = re.compile(
    r"^spells and abilities your opponents control can't cause you to "
    r"(?P<acts>sacrifice permanents|discard cards|discard cards or sacrifice permanents)\.?$",
    re.IGNORECASE,
)
_YOU_CANT_SACRIFICE_TOKENS_RE = re.compile(
    r"^you can't sacrifice (?P<subtype>[a-z]+) tokens\.?$", re.IGNORECASE
)
_VENTURE_RE = re.compile(
    r"^each opponent can't venture into the dungeon more than once each turn\.?$", re.IGNORECASE
)
_TYPES = {t.value.lower(): t for t in Type}

IGNORES_SEARCH_PROHIBITION = "ignores_search_prohibition"
VENTURED = "ventured_into_the_dungeon"


class PaymentBan(NamedTuple):
    pay_life: bool
    sacrifice: frozenset[str]
    nonmana_only: bool


@cache
def _payment_ban(line: str) -> PaymentBan | None:
    match = _PAYMENT_RE.match(line)
    if match is None:
        return None
    pay_life, sacrifice = False, set()
    for act in re.split(r"\s+or\s+", match["acts"].lower()):
        if act == "pay life":
            pay_life = True
        elif act.startswith("sacrifice "):
            noun = act.removeprefix("sacrifice ").strip()
            singular = noun[:-1] if noun.endswith("s") else noun
            if noun == "permanents":
                sacrifice.add("permanent")
            elif noun == "nonland permanents":
                sacrifice.add("nonland permanent")
            elif singular in _TYPES:
                sacrifice.add(singular)
            else:
                return None
        else:
            return None
    return PaymentBan(pay_life, frozenset(sacrifice), match["nonmana"] is not None)


def reads_player_action_prohibition_line(text: str) -> bool:
    """Whether `text` is a prohibition this module enforces."""
    line = collapsed(text)
    lowered = line.lower()
    if "can't" not in lowered:
        return False
    return (
        _payment_ban(line) is not None
        or _SEARCH_RE.match(line) is not None
        or _CAUSE_SACRIFICE_RE.match(line) is not None
        or _YOU_CANT_SACRIFICE_TOKENS_RE.match(line) is not None
        or _VENTURE_RE.match(line) is not None
    )


def _lines(game: "Game") -> list[tuple[CardState, str]]:
    from .triggers.collect import _computed_ability_lines

    return [
        (permanent, collapsed(line))
        for permanent in game.battlefield
        for line in _computed_ability_lines(game, permanent)
        if "can't" in line.lower()
    ]


def payment_refusal(
    game: "Game", *, life: bool, mana_ability: bool, sacrificed: tuple[CardState, ...] = ()
) -> str | None:
    """Why a cost that pays life (`life`) or sacrifices `sacrificed` cannot be
    paid, or None."""
    for permanent, line in _lines(game):
        ban = _payment_ban(line)
        # "... abilities that aren't mana abilities" (CR 605.1a).
        if ban is None or (mana_ability and ban.nonmana_only):
            continue
        if life and ban.pay_life:
            return (
                f"{permanent.name}: players can't pay life to cast spells or activate "
                "abilities (CR 101.2)"
            )
        for victim in sacrificed:
            try:
                words = {t.value.lower() for t in game.characteristics_of(victim).types}
            except KeyError:
                words = {t.value.lower() for t in victim.types}
            nonland = "nonland permanent" in ban.sacrifice and "land" not in words
            if "permanent" in ban.sacrifice or nonland or ban.sacrifice & words:
                return (
                    f"{permanent.name}: players can't sacrifice {victim.name} to cast spells "
                    "or activate abilities (CR 101.2)"
                )
    return None


def library_search_blocked(game: "Game", player: str) -> CardState | None:
    """The permanent whose "players can't search libraries" stops `player`'s
    search now (CR 101.2), after any "pay {2}" release (Leonin Arbiter) is
    offered; None when the search may go ahead."""
    for permanent, line in _lines(game):
        match = _SEARCH_RE.match(line)
        if match is None:
            continue
        if player in game.turn_facts.get(IGNORES_SEARCH_PROHIBITION, ()):
            continue
        if match["pay"]:
            cost = ManaCost.parse(match["cost"])
            order = [player, *(p.username for p in game.players if p.username != player)]
            for payer in order:
                if game.may_pay_mana_cost(
                    game.player(payer),
                    cost,
                    source=permanent.name,
                    source_id=str(permanent.id),
                    prompt=f"pay {match['cost']} so {player} ignores {permanent.name} this turn",
                ):
                    game.record_turn_fact(IGNORES_SEARCH_PROHIBITION, player)
                    break
            else:
                return permanent
            continue
        return permanent
    return None


def token_sacrifice_banned(game: "Game", permanent: CardState) -> CardState | None:
    """The permanent whose "You can't sacrifice <subtype> tokens." (CR 101.2)
    stops its controller sacrificing `permanent`, or None. "You" is the
    holder's controller (CR 109.5), so only that player's own tokens of the
    named subtype are protected."""
    for holder, line in _lines(game):
        match = _YOU_CANT_SACRIFICE_TOKENS_RE.match(line)
        if match is None or holder.controller != permanent.controller:
            continue
        chars = game.characteristics_of(permanent)
        if chars.is_token and match["subtype"].lower() in {s.lower() for s in chars.subtypes}:
            return holder
    return None


def sacrifice_caused_by_opponent(game: "Game", permanent: CardState) -> bool:
    """Whether `permanent`'s controller is protected from the sacrifice the
    resolving spell or ability of an opponent would cause (CR 101.2)."""
    resolving = game.resolving
    cause = getattr(resolving, "controller", None) if resolving is not None else None
    owner = permanent.controller
    if cause is None or owner is None or cause == owner:
        return False
    return _caused_by_opponent_banned(game, owner, cause, "sacrifice")


def discard_caused_by_opponent(game: "Game", player: str | None) -> bool:
    """Whether `player` is protected from the discard the resolving spell or
    ability of an opponent would cause (CR 101.2)."""
    resolving = game.resolving
    cause = getattr(resolving, "controller", None) if resolving is not None else None
    if cause is None or player is None or cause == player:
        return False
    return _caused_by_opponent_banned(game, player, cause, "discard")


def _caused_by_opponent_banned(game: "Game", protected: str, cause: str, act: str) -> bool:
    for holder, line in _lines(game):
        match = _CAUSE_SACRIFICE_RE.match(line)
        if holder.controller == protected and match and act in match["acts"].lower():
            return True
    return False


def venture_refused(game: "Game", player: str) -> bool:
    """Whether `player` may not venture now: an opponent's "can't venture more
    than once each turn" and they already did this turn."""
    if player not in game.turn_facts.get(VENTURED, ()):
        return False
    return any(
        holder.controller != player and _VENTURE_RE.match(line) for holder, line in _lines(game)
    )
