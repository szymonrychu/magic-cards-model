"""Plays PREME Oracle scenarios (see README.md) through the engine's own entry points.

A verdict is `pass`, `fail: <why>` or `skip: <why>`. Whatever this file does not
translate raises `Unsupported`, so it is a skip and never a pass. That includes an
answer the scenario gives and nobody asked for, and a question it does not answer.
"""

import json
import re
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from copy import deepcopy
from functools import cache
from itertools import combinations, product
from math import comb, prod
from pathlib import Path
from typing import Any
from uuid import UUID

import yaml

from magic_cards_model.machines import Step, keywords
from magic_cards_model.machines.abilities import AbilityKind, parse_abilities
from magic_cards_model.machines.casting import Casting, MarkedExile
from magic_cards_model.machines.casting.options import keyword_cast_options, marker_cast_options
from magic_cards_model.machines.casting.permissions import granted_cast_options
from magic_cards_model.machines.combat import has_keyword
from magic_cards_model.machines.cost import additional_cost_phrases
from magic_cards_model.machines.cost.payment import tappable_mana_activations
from magic_cards_model.machines.decisions import Decision, DecisionScript
from magic_cards_model.machines.layers import KNOWN_KEYWORDS
from magic_cards_model.machines.priority import PriorityOutcome
from magic_cards_model.models import Card, CardState, Color, Game, Player, Zone
from magic_cards_model.models.token import is_token
from magic_cards_model.support import NEEDS_NO_CODE, card_support
from tests.cards import pool
from tests.preme import choices
from tests.preme.errors import Mismatch, NotOffered, Unanswered, Unsupported

HERE = Path(__file__).parent
PLAYERS = ("alice", "bob")
ZONES = ("library", "hand", "graveyard", "battlefield", "exile")
PASS_LIMIT = 200
STACK_KINDS = {AbilityKind.ACTIVATED: "ability", AbilityKind.TRIGGERED: "trigger"}
OBJECT_KEYS = (
    "zone power toughness damage tapped name owner mana_value controller face_down counters "
    "types subtypes supertypes colors attached_to has lacks token phased_out lacks_ability"
)
ACTIONS = (
    "pass",
    "pass_until",
    "attack",
    "block",
    "cast",
    "activate",
    "play_land",
    "special",
    "concede",
)
#: Activated keyword abilities the engine builds from the keyword line, not from
#: `Game.activated_abilities`.
KEYWORD_LINE = re.compile(r"^(Equip|Crew|Saddle|Unearth|Cycling|[A-Z][a-z]*cycling)\b")
#: A refusal for want of the objects a cost eats, none of them named.
UNNAMED_COST = re.compile(r"\b(\w+) needs (\d+) card\(s\) chosen, 0 given")
#: The same for crew and saddle.
EMPTY_CREW = re.compile(r"but nothing totals 0\b")
#: A refusal for want of mana.
NO_MANA = re.compile(r"mana sources can pay|\bpool\b.* cannot pay")
#: How many ways of paying such a cost are worth trying.
COST_TRIES = 200
#: A verb in a printed cost, and the engine's argument for what it names.
COST_VERBS = {
    "sacrifice": "sacrificing",
    "discard": "discarding",
    "exile": "exiling",
    "reveal": "revealing",
}
#: Where the objects such a verb names are.
COST_ZONES = {
    "sacrifice": (Zone.BATTLEFIELD,),
    "discard": (Zone.HAND,),
    "exile": (Zone.HAND, Zone.GRAVEYARD, Zone.BATTLEFIELD),
    "reveal": (Zone.HAND,),
}
#: A keyword that casts for a cost naming cards, and the verb of that cost.
KEYWORD_COSTS = {"Jump-Start": "discard", "Retrace": "discard", "Escape": "exile"}
#: A refusal that says the engine found no such ability.
NO_ABILITY = re.compile(r"has no (?:unpaid )?([\w-]+) ability", re.IGNORECASE)


def grant_of(keyword: str) -> re.Pattern[str]:
    """Card text that gives the keyword to something."""
    return re.compile(rf"\b(gains?|has|have|with) [^.\n]*\b{re.escape(keyword)}\b")


def need(condition: object, what: str) -> None:
    if not condition:
        raise Unsupported(what)


def only(given: dict, allowed: str, where: str) -> None:
    extra = sorted(set(given) - set(allowed.split()))
    need(not extra, f"{where}: {', '.join(extra)}")


@cache
def own_cards() -> dict[str, Card]:
    """Printings the scenarios need and the engine's pool does not have."""
    return {
        c["name"]: Card.model_validate(c) for c in json.loads((HERE / "cards.json").read_text())
    }


def card(name: str) -> Card:
    found = pool().get(name) or own_cards().get(name)
    need(found, f"no printing of {name}")
    return found


def printed_abilities(printing: Card) -> list[str]:
    """The lines the engine reads as activated abilities on the printing."""
    return [a.raw for a in parse_abilities(printing) if a.kind is AbilityKind.ACTIVATED]


def in_label_order(rows: list[str], places: list[int]) -> None:
    """Sort the rows at these places of a stack listing among themselves.

    The triggers there read the same and the scenario chose no order for them,
    so which of them is above which is the player's free choice (CR 603.3b).
    """
    slots = [n for n in places if n < len(rows)]
    for slot, row in zip(slots, sorted(rows[n] for n in slots), strict=True):
        rows[slot] = row


class Answers(DecisionScript):
    """Answers the engine's questions from the current step's `choices`."""

    run: Any = None

    def take(self, decision: Decision) -> tuple[bool, object]:
        return True, self.run.answer(decision)


class Run:
    def __init__(self, scenario: dict) -> None:
        self.ids: dict[str, Any] = {}
        self.choices: dict[str, dict] = {}
        self.attack: list | None = None
        self.block: list | None = None
        self.claimed: list[str] = []
        self.asked: list[str] = []
        #: Ids of the triggers whose order was left open, one set per question.
        self.interchangeable: list[set[UUID]] = []
        #: Why the scenario is a skip even if every expectation holds.
        self.unchecked: list[str] = []
        self.used: set[tuple[str, str]] = set()
        #: The players the current step gives any answer for.
        self.answering: set[str] = set()
        self.questions = 0
        self.probe: tuple[str, str, Any] | None = None
        self.probed_at: int | None = None
        self.setup(scenario["setup"])

    # -- setup ---------------------------------------------------------------

    def setup(self, setup: dict) -> None:
        only(setup, "alice bob turn", "setup")
        turn = setup.get("turn") or {}
        only(turn, "active step", "setup.turn")
        order = PLAYERS if turn.get("active", "alice") == "alice" else PLAYERS[::-1]
        players = {name: Player(username=name, life=20) for name in PLAYERS}
        self.game = Game(
            players=[players[name] for name in order],
            automatic_turn_based_actions=True,
            schema_version=Game.CURRENT_SCHEMA_VERSION,
        )
        attached = []
        for name in PLAYERS:
            spec = setup.get(name) or {}
            only(spec, "life filler " + " ".join(ZONES), "setup.player")
            players[name].life = spec.get("life", 20)
            for zone in ZONES:
                for label, entry in self.entries(spec.get(zone)):
                    state = self.place(name, Zone(zone), entry)
                    if label:
                        self.ids[label] = state.id
                    if "attached_to" in entry:
                        attached.append((state, entry["attached_to"]))
            for _ in range(spec.get("filler", 20)):
                self.place(name, Zone.LIBRARY, {"card": "Plains"})
        for state, host in attached:
            state.attach_to(self.obj(host))
        step = self.step_named(turn.get("step", "precombat_main"))
        if step in (Step.UNTAP, Step.UPKEEP, Step.DRAW):
            # A board in mid game: this draw is not the game's first (CR 103.8a).
            self.game.turn.turns_taken = 2
        self.game.turn.advance_to(step)
        self.game.sync_priority_with_step()
        script = Answers()
        script.run = self
        self.game.decisions = script

    @staticmethod
    def entries(listed: list | None) -> list[tuple[str | None, dict]]:
        found: list[tuple[str | None, dict]] = []
        for item in listed or []:
            label = None
            if isinstance(item, dict) and "card" not in item and "token_of" not in item:
                need(len(item) == 1, "setup entry shape")
                [(label, item)] = item.items()
            entry = {"card": item} if isinstance(item, str) else item
            only(entry, "card count tapped sick counters attached_to", "setup entry")
            found += [(label, entry)] * entry.get("count", 1)
        return found

    def place(self, player: str, zone: Zone, entry: dict) -> CardState:
        state = CardState(card=card(entry["card"]), zone=zone, owner=player)
        state.bind_to_game(self.game)
        if zone is Zone.BATTLEFIELD:
            state.stored_controller = player
            state.tapped = entry.get("tapped", False)
            state.summoning_sick = entry.get("sick", False)
            self.game.battlefield.append(state)
        elif zone is Zone.EXILE:
            self.game.exile.append(state)
        else:
            self.game.player(player).add(state, zone)
        # The number listed is the number there, not one on top of what is printed.
        for kind, amount in (entry.get("counters") or {}).items():
            need(zone in (Zone.BATTLEFIELD, Zone.EXILE), f"setup: counters in {zone.value}")
            extra = amount - state.counters[kind]
            if extra > 0:
                state.add_counters(kind, extra)
            elif extra < 0:
                state.counters.remove(kind, -extra)
        return state

    @staticmethod
    def step_named(name: str) -> Step:
        need(name == "end" or name in [step.value for step in Step], f"step named {name}")
        return END if name == "end" else Step(name)

    # -- names ---------------------------------------------------------------

    def obj(self, label: str) -> CardState:
        need(label in self.ids, f"label {label} names no card of the setup")
        wanted = self.ids[label]
        found = self.game.find_by_id(wanted) or next(
            (state for state in self.game.phased_out if state.id == wanted), None
        )
        if found is None:
            raise Mismatch(f"{label} no longer exists")
        return found

    def target(self, label: Any) -> Any:
        if isinstance(label, dict):
            return self.stack_target(label)
        return self.game.player(label) if label in PLAYERS else self.obj(label)

    def stack_target(self, wanted: dict) -> Any:
        """`{trigger|ability: label, line, from}`: an ability on the stack."""
        need(
            set(wanted) <= {"trigger", "ability", "line", "from"}, "target: an unknown stack shape"
        )
        kind = "trigger" if "trigger" in wanted else "ability"
        found = [
            item
            for item in self.game.stack
            if getattr(item, "ability", None)
            and STACK_KINDS[item.kind] == kind
            and item.source_id == self.ids.get(wanted[kind])
            and ("line" not in wanted or wanted["line"] in self.lines_of(wanted, item))
        ]
        need(len(found) < 2, "target: two abilities on the stack look alike")
        if not found:
            raise ValueError(f"no such ability is on the stack: {wanted}")
        return found[0]

    def ref(self, candidates: Any, label: str) -> Any:
        """The candidate TargetRef a label means."""
        for ref in candidates:
            if label == ref.username or (label in self.ids and self.ids[label] == ref.card_id):
                return ref
        raise ValueError(f"{label} is not offered")

    @staticmethod
    def lines(source: CardState) -> list[str]:
        faces = source.card.card_faces or [source.card]
        return "\n".join(face.oracle_text or "" for face in faces).split("\n")

    def line_of(self, source: CardState, line: int) -> str:
        text = self.lines(source)
        need(line <= len(text), "a line the card does not print")
        return text[line - 1]

    def answer(self, decision: Decision) -> object:
        self.questions += 1
        if decision.player not in self.asked:
            self.asked.append(decision.player)
        found = choices.answer(self, decision)
        if self.probe and self.probed_at is None:
            player, key, value = self.probe
            now = self.choices.get(player, {}).get(key)
            used = any(k not in (now or {}) for k in value) if key == "damage" else now != value
            if used:
                self.probed_at = self.questions
        return found

    # -- actions -------------------------------------------------------------

    def act(self, action: str, spec: Any) -> None:
        need(action in ACTIONS, f"step: {action}")
        getattr(self, f"do_{action}")(spec)

    def do_pass(self, player: str) -> None:
        self.game.pass_priority(player)
        # Cleanup and untap give nobody priority, so the game goes on by itself (CR 502.4, 514.3).
        for _ in range(2):
            if self.game.priority_holder is None and not self.game.is_over:
                self.game.advance()
                self.new_step = True

    def pass_until(self, done: Any) -> None:
        self.new_step = False
        for _ in range(PASS_LIMIT):
            if self.game.priority_holder is None:
                self.game.advance()  # untap and cleanup: nobody holds priority (CR 502.4, 514.3)
                self.new_step = True
            elif self.game.pass_priority(self.game.priority_holder) is PriorityOutcome.END_STEP:
                self.new_step = True
            if self.game.is_over or done():
                return
        raise Mismatch("the awaited step never came")

    def do_pass_until(self, name: str) -> None:
        if name == "stack_empty":
            if self.game.stack:
                self.pass_until(lambda: not self.game.stack)
            return
        wanted = self.step_named(name)
        self.pass_until(lambda: self.new_step and self.game.turn.step is wanted)

    def do_attack(self, spec: Any) -> None:
        active = self.game.active_player.username
        foe = next(p for p in PLAYERS if p != active)
        pairs = spec if isinstance(spec, dict) else dict.fromkeys(spec, foe)
        self.attack = [(self.obj(a), self.target(d)) for a, d in pairs.items()]
        need(
            not any("choose" in given for given in self.choices.values())
            or not any("Enlist" in attacker.card.keywords for attacker, _ in self.attack),
            "attack: enlist",
        )
        self.do_pass_until("declare_attackers")
        if self.attack is not None:
            raise Mismatch("nobody was asked to attack")

    def do_block(self, spec: dict) -> None:
        self.block = [
            (self.obj(blocker), self.obj(attacker))
            for blocker, blocked in spec.items()
            for attacker in (blocked if isinstance(blocked, list) else [blocked])
        ]
        self.do_pass_until("declare_blockers")
        if self.block is not None:
            raise Mismatch("nobody was asked to block")

    def do_play_land(self, spec: Any) -> None:
        spec = {"card": spec} if isinstance(spec, str) else spec
        only(spec, "card face", "play_land")
        land = self.obj(spec["card"])
        face = None
        if "face" in spec:
            faces = land.card.card_faces or []
            need(spec["face"] <= len(faces), "play_land: face")
            face = faces[spec["face"] - 1].name
        # Who plays is who holds priority, as for a spell: the card may be another's.
        self.game.play_land(land, self.game.priority_holder, face=face)

    def do_concede(self, player: str) -> None:
        self.game.concede(player)

    def sources(self, player: str, spec: dict) -> list[CardState]:
        if "pay" in spec:
            need(isinstance(spec["pay"], list), "pay shape")
            need(all(isinstance(label, str) for label in spec["pay"]), "pay shape")
            return [self.obj(label) for label in spec["pay"]]
        lands = self.game.permanents_controlled_by(player)
        return [s for s in lands if s.card.is_land and s.untapped]

    def pay(self, payment: Any, player: str, spec: dict, source: CardState | None = None) -> None:
        if payment.shortfall:
            payment.auto_tap([s for s in self.sources(player, spec) if s is not source])
        payment.pay()

    def do_cast(self, spec: dict) -> None:
        only(
            spec, "card face targets pay x divide mode kicked using delve improvise convoke", "cast"
        )
        spell, player = self.obj(spec["card"]), self.game.priority_holder
        using = self.cast_using(spell, player, spec)
        face = self.cast_face(spell, spec["face"]) if "face" in spec else None
        if verb := KEYWORD_COSTS.get(using.get("keyword", "")):
            for named in self.cost_objects(player, verb).values():
                using["choosing"] = named
        labels, shares = self.announced(spec)
        mode = spec.get("mode")
        how: dict = {
            "targets": self.listed_targets(spec, labels),
            "division": shares,
            "modes": None if mode is None else (mode if isinstance(mode, list) else [mode]),
            "x_value": spec.get("x"),
            "kicker": int(spec.get("kicked", False)),
            "delve": [self.obj(label) for label in spec.get("delve", [])] or None,
            "improvise": [self.obj(label) for label in spec.get("improvise", [])] or None,
            "mana_sources": self.sources(player, spec),
            **using,
        }
        costs = self.cost_objects(player, " ".join(additional_cost_phrases(spell.card)))
        if face or costs:
            need("convoke" not in spec, "cast: convoke with a face or a printed cost")
            return self.cast_by_hand(spell, player, how, face, costs)
        if "convoke" in spec:
            how["convoke"] = self.convoke(spell, player, spec["convoke"], how)
        self.game.cast(spell, player, **how)

    def cast_face(self, spell: CardState, number: int) -> str | None:
        """The face to announce by name; None for the plain cast of the front."""
        layout, faces = spell.card.layout.value, spell.card.card_faces or []
        need(layout in ("adventure", "split", "modal_dfc"), f"cast: face of {layout}")
        need(number in (1, 2) and len(faces) == 2, "cast: face")
        return None if number == 1 and layout != "split" else faces[number - 1].name

    def cost_objects(self, player: str, cost: str) -> dict[str, list[CardState]]:
        """The `choices` that name what a printed cost eats.

        An answer goes to the engine only when the cost says the verb, so that
        the answer to a later question is never taken for a payment.
        """
        given = self.choices.get(player, {})
        verbs = [verb for verb in COST_VERBS if re.search(verb, cost, re.IGNORECASE)]
        found = {}
        for verb in verbs:
            key, field = verb, COST_VERBS[verb]
            if not isinstance(given.get(key), list) and len(verbs) == 1:
                key = "choose"
            if isinstance(given.get(key), list):
                found[field] = [self.obj(label) for label in given[key]]
                self.used.add((player, key))
                if self.probe and self.probe[:2] == (player, key):
                    self.probed_at = self.questions
        return found

    def cast_by_hand(
        self, spell: CardState, player: str, how: dict, face: str | None, costs: dict
    ) -> None:
        """`Game.cast` takes no face, sacrifice or discard; `Casting` itself does."""
        plain = {"targets", "x_value", "mana_sources", "division", "modes", "keyword", "choosing"}
        need(
            not any(value for key, value in how.items() if key not in plain),
            "cast: a face or a printed cost with other announcements",
        )
        casting = Casting(
            spell=spell, caster=player, origin_zone=spell.zone, game=self.game, **costs
        )
        if how.get("keyword"):
            casting.use_keyword(how["keyword"], choosing=how.get("choosing"))
        if face:
            adventure = spell.card.layout.value == "adventure"
            casting.cast_as_adventure() if adventure else casting.cast_as_split_half(face)
        if how["modes"]:
            casting.choose_modes(how["modes"], x_value=how["x_value"])
        elif how["x_value"] is not None:
            casting.x_value = how["x_value"]
        if how["targets"] is not None:
            casting.choose_targets(how["targets"])
        payment = casting.determine_cost(x_value=how["x_value"])
        if how["division"]:
            casting.announce_division(how["division"])
        if payment.shortfall:
            payment.auto_tap(how["mana_sources"])
        payment.pay()
        self.game.put_on_stack(casting.cast(), player)
        self.game.retain_priority(player)

    def convoke(self, spell: CardState, player: str, labels: list, how: dict) -> list:
        """Which mana each convoking creature pays is not in the scenario: the
        first assignment the engine accepts, tried on copies."""
        creatures = [self.obj(label) for label in labels]
        choices_of = [[*self.seen(c).colors, None] for c in creatures]
        need(prod(len(c) for c in choices_of) <= 64, "convoke: too many assignments")
        refusal: ValueError | None = None
        for colors in product(*choices_of):
            picked = list(zip((c.id for c in creatures), colors, strict=True))
            with self.on_a_copy():
                try:
                    self.game.cast(
                        self.game.find_by_id(spell.id),
                        player,
                        **self.on_this_game(how),
                        convoke=[(self.game.find_by_id(i), color) for i, color in picked],
                    )
                except ValueError as error:
                    refusal = error
                    continue
            return [(self.game.find_by_id(i), color) for i, color in picked]
        raise refusal

    def on_this_game(self, how: dict) -> dict:
        """Cast arguments with their objects looked up again, for a copy."""
        need(not (how["delve"] or how["improvise"]), "convoke with delve or improvise")
        found = dict(how)
        found["mana_sources"] = [self.game.find_by_id(s.id) for s in how["mana_sources"]]
        return found

    def cast_using(self, spell: CardState, player: str, spec: dict) -> dict:
        using = spec.get("using")
        if using is None:
            return self.implied_keyword(spell, player)
        need(using != "alternative", "cast using alternative")
        if using == "flashback" and "Flashback" not in spell.card.keywords:
            # A granted flashback is a permission to cast, not a keyword to use.
            permission = self.game.play_permission_for(spell, player)
            if permission and permission.flashback:
                return {}
        if using != "without_paying":
            return {"keyword": using.replace("_", "-").title()}
        if spell.zone is not Zone.HAND and self.game.play_permission_for(spell, player):
            return {}
        free = [
            option
            for option in self.game.alternative_costs_for(spell, player)
            if option.source.value not in ("printed", "keyword")
            and (option.cost is None or not (option.cost.mana or option.cost.components))
        ]
        if not free:
            raise NotOffered("the engine lists no way to cast this without paying")
        need(len(free) == 1, "cast without paying: several permissions")
        return {"alternative_cost": free[0].source_name}

    def implied_keyword(self, spell: CardState, player: str) -> dict:
        """A cast from elsewhere than the hand names no keyword in a scenario
        when only one could apply (an adventurer in exile, CR 716.3d). Without
        it the engine would refuse every such cast, the legal ones too.
        """
        zone = spell.zone
        if zone in (Zone.HAND, Zone.COMMAND) or self.game.play_permission_for(spell, player):
            return {}
        options = keyword_cast_options(spell.card) + marker_cast_options(spell)
        options += [g.option for g in granted_cast_options(self.game, spell, player, zone)]
        found = {
            option.keyword
            for option in options
            if option.zone is zone or option.reaches_permitted_cast(spell, player, zone, self.game)
        }
        need(len(found) < 2, "cast: several keywords could apply")
        return {"keyword": found.pop()} if found else {}

    @staticmethod
    def announced(spec: dict) -> tuple[list, list[int] | None]:
        """The targets as one list, and the shares of those a division is among."""
        targets = spec.get("targets") or list(spec.get("divide") or {})
        grouped = bool(targets) and isinstance(targets[0], list)
        groups = targets if grouped else [targets]
        labels = [label for group in groups for label in group]
        if "divide" not in spec:
            return labels, None
        among = sorted(spec["divide"])
        shared = next((group for group in groups if sorted(map(str, group)) == among), None)
        need(shared is not None, "divide: which targets it is among")
        return labels, [spec["divide"][label] for label in shared]

    def listed_targets(self, spec: dict, labels: list) -> list | None:
        """`targets: []` announces none, which is not the same as not saying."""
        if not labels and "targets" not in spec and "divide" not in spec:
            return None
        return [self.target(label) for label in labels]

    def ability_index(self, source: CardState, spec: dict) -> int:
        """Which entry of `Game.activated_abilities` the scenario's line is."""
        giver = self.obj(spec["from"]) if "from" in spec else source
        row = self.line_of(giver, spec["line"])
        abilities = self.game.activated_abilities(source)
        if "from" in spec:
            # The engine may say "this permanent" where the grant names its
            # source; which object the words mean is for the expectations.
            def unnamed(text: str) -> str:
                return re.sub(rf"{re.escape(giver.card.name)}|[Tt]his \w+", "~", text)

            quoted = [unnamed(q) for q in re.findall(r'["\u201c]([^"\u201d]+)["\u201d]', row)]
            found = [n for n, a in enumerate(abilities) if unnamed(a.raw) in quoted]
        else:
            found = [n for n, a in enumerate(abilities) if a.raw == row]
        if not found and source.card.is_land and len(abilities) == 1 and spec["line"] == 1:
            return 0
        nth = spec.get("ability", 1)
        if len(found) >= nth and (len(found) == 1 or "ability" in spec):
            return found[nth - 1]
        # Gone from the object, though the engine reads it on the printed card:
        # that is a refusal. A line the engine reads nowhere proves nothing.
        printed = printed_abilities(giver.card)
        if not found and "from" not in spec and row in printed:
            raise ValueError(f"{source.name} does not have this ability now")
        raise Unsupported("activate: the engine reads no one ability on that line")

    def do_activate(self, spec: dict) -> None:
        only(spec, "card line targets pay mana divide tap sacrifice x ability from", "activate")
        source, player = self.obj(spec["card"]), self.game.priority_holder
        # With `from`, the line is the giver's, not the source's.
        keyword = "from" not in spec and KEYWORD_LINE.match(self.line_of(source, spec["line"]))
        if keyword:
            return self.do_keyword(source, player, keyword[1], spec)
        index = self.ability_index(source, spec)
        labels, shares = self.announced(spec)
        targets = self.listed_targets(spec, labels)
        cost = self.game.activated_abilities(source)[index].raw.split(":")[0]
        costs: dict = self.cost_objects(player, cost) | {
            key: [self.obj(label) for label in spec[name]]
            for key, name in (("tapping", "tap"), ("sacrificing", "sacrifice"))
            if name in spec
        }
        x = spec.get("x", 0)
        payment = self.game.begin_activating(
            source, index, player, targets=targets, division=shares, x_value=x, **costs
        )
        self.pay(payment, player, spec, source)
        mana = spec.get("mana")
        color = [Color(c) for c in mana] if isinstance(mana, list) else mana and Color(mana)
        self.game.activate_ability(
            source,
            index,
            player,
            targets=targets,
            color=color,
            division=shares,
            x_value=x,
            sacrificed_for_cost=costs.get("sacrificing"),
        )
        self.game.retain_priority(player)

    def do_keyword(self, source: CardState, player: str, keyword: str, spec: dict) -> None:
        """An activated keyword ability, through the engine's own builder for it."""
        only(spec, "card line targets pay tap x", f"activate {keyword}")
        labels = spec.get("targets") or []
        crew = [self.obj(label) for label in spec.get("tap", [])]
        if keyword == "Crew":
            activation = keywords.crew_activation(self.game, source, crew, player)
        elif keyword == "Saddle":
            activation = keywords.saddle_activation(self.game, source, crew, player)
        elif keyword == "Equip":
            need(len(labels) == 1, "equip: targets")
            activation = keywords.equip_activation(self.game, source, self.obj(labels[0]), player)
        elif keyword == "Unearth":
            activation = keywords.unearth_activation(self.game, source, player)
        else:
            activation = keywords.cycling_activation(
                self.game, source, player, x_value=spec.get("x", 0)
            )
        need(keyword == "Equip" or not labels, f"activate {keyword}: targets")
        need(keyword in ("Crew", "Saddle") or not crew, f"activate {keyword}: tap")
        self.pay(activation.begin_paying(), player, spec, source)
        activation.activate()
        self.game.retain_priority(player)

    def do_special(self, spec: dict) -> None:
        only(spec, "card action pay using", "special")
        card_state, player = self.obj(spec["card"]), self.game.priority_holder
        action = spec["action"]
        if action == "turn_face_up":
            using = spec.get("using")
            procedure = None if using is None else "manifest" if using == "mana_cost" else "morph"
            payment = self.game.begin_turning_face_up(card_state, player, procedure=procedure)
            self.pay(payment, player, spec, card_state)
            self.game.turn_face_up(card_state, player, procedure=procedure)
            self.game.retain_priority(player)
            return
        need(action in ("foretell", "plot", "suspend") and "using" not in spec, "special action")
        marked = getattr(MarkedExile, action)(self.game, card_state, player)
        self.pay(marked.begin_paying(), player, spec)
        marked.take()

    # -- expectations --------------------------------------------------------

    def same(self, where: str, wanted: Any, got: Any) -> None:
        if wanted != got:
            raise Mismatch(f"{where}: expected {wanted}, engine has {got}")

    def expect(self, spec: dict) -> None:
        for key in ("bind", "bind_any"):
            self.bind(key, spec.get(key) or {})
        for label, wanted in spec.items():
            if label in ("bind", "bind_any"):
                continue
            if label == "priority":
                self.same(label, wanted, self.game.priority_holder)
            elif label == "winner":
                # `null` is a game still running, which a drawn one is not.
                self.same(label, wanted, "draw" if self.game.drawn else self.game.winner)
            elif label == "stack":
                self.expect_stack(wanted)
            elif label in PLAYERS:
                for key, value in wanted.items():
                    self.expect_player(label, key, value)
            else:
                only(wanted, OBJECT_KEYS, "expect.object")
                state = self.obj(label)
                for key, value in wanted.items():
                    self.expect_object(label, state, key, value)

    def everything(self) -> list[CardState]:
        game = self.game
        found = [*game.battlefield, *game.exile, *game.spells_on_stack]
        for player in game.players:
            for zone in (Zone.HAND, Zone.LIBRARY, Zone.GRAVEYARD):
                found += player.cards_in(zone)
        return found

    def bind(self, how: str, wanted: dict) -> None:
        """Give a label to an object the steps made (a token, a copy)."""
        taken = set(self.ids.values())
        for label, matcher in wanted.items():
            only(matcher, OBJECT_KEYS + " token", how)
            need("lacks_ability" not in matcher, f"{how}: lacks_ability")
            found = [s for s in self.everything() if self.matches(s, matcher)]
            if how == "bind":
                if len(found) > 1:  # the new one among those that have a label
                    found = [s for s in found if s.id not in taken]
                self.same(f"{how} {label}: objects like it", 1, len(found))
            else:
                found = [s for s in found if s.id not in taken]
                if not found:
                    raise Mismatch(f"{how} {label}: no such object")
            self.ids[label] = found[0].id
            taken.add(found[0].id)

    def matches(self, state: CardState, matcher: dict) -> bool:
        try:
            for key, value in matcher.items():
                self.expect_object("?", state, key, value)
        except Mismatch:
            return False
        return True

    def expect_stack(self, wanted: list) -> None:
        got = list(reversed(self.game.stack))
        names = {card_id: label for label, card_id in self.ids.items()}
        expected, held = [], []
        for entry in wanted:
            only(entry, "spell ability trigger line from", "expect.stack")
            [(kind, label)] = [(k, v) for k, v in entry.items() if k not in ("line", "from")]
            expected.append(f"{kind} {label}")
        for item in got:
            ability = getattr(item, "ability", None)
            kind = STACK_KINDS[item.kind] if ability else "spell"
            source = item.source_id if ability else item.id
            held.append(f"{kind} {names.get(source, '?')}")
        for open_order in self.interchangeable:
            places = [n for n, item in enumerate(got) if item.id in open_order]
            in_label_order(expected, places)
            in_label_order(held, places)
        self.same("stack", expected, held)
        for entry, item in zip(wanted, got, strict=True):
            if "line" in entry or "from" in entry:
                self.expect_line(entry, item)

    def lines_of(self, entry: dict, item: Any) -> list[int]:
        """The printed lines of `from`, or of the source, the ability on the stack is."""
        ability = item.ability
        giver = self.obj(entry.get("from") or entry.get("ability") or entry["trigger"])
        quote = r'["\u201c]([^"\u201d]+)["\u201d]'
        found = [
            n
            for n, row in enumerate(self.lines(giver), 1)
            if (ability.raw in re.findall(quote, row) if "from" in entry else row == ability.raw)
        ]
        need(found, "expect.stack: the ability is no printed line of its source")
        return found

    def expect_line(self, entry: dict, item: Any) -> None:
        need(getattr(item, "ability", None), "expect.stack: the line of a spell")
        need("line" in entry, "expect.stack: from without a line")
        found = self.lines_of(entry, item)
        if entry["line"] not in found:
            self.same("stack line", entry["line"], found[0])

    def held(self, player: str, zone: str) -> list[CardState]:
        if zone == "battlefield":
            return list(self.game.permanents_controlled_by(player))
        if zone == "exile":
            return [s for s in self.game.exile if s.owner == player]
        return list(self.game.player(player).cards_in(Zone(zone)))

    def expect_player(self, player: str, key: str, wanted: Any) -> None:
        where, state = f"{player}.{key}", self.game.player(player)
        if key == "life":
            self.same(where, wanted, state.life)
        elif key == "mana_pool":
            floating = state.mana_pool.floating
            self.same(where, wanted, {c.value: n for c, n in floating.items() if n})
        elif key == "counters":
            self.same(where, wanted, {k: n for k, n in state.counters.counts.items() if n})
        elif key in ("hand", "library", "graveyard", "exile", "battlefield"):
            only(wanted, "count includes excludes top bottom tokens", f"expect.{key}")
            cards = self.held(player, key)
            held = [s.id for s in cards]
            if "count" in wanted:
                self.same(f"{where}.count", wanted["count"], len(held))
            for label in wanted.get("includes", []):
                self.same(f"{where} has {label}", True, self.obj(label).id in held)
            for label in wanted.get("excludes", []):
                self.same(f"{where} has {label}", False, self.obj(label).id in held)
            top = [self.obj(label).id for label in wanted.get("top", [])]
            self.same(f"{where}.top", top, held[: len(top)])
            bottom = [self.obj(label).id for label in wanted.get("bottom", [])]
            self.same(f"{where}.bottom", bottom, held[len(held) - len(bottom) :])
            if "tokens" in wanted:
                self.expect_tokens(where, wanted["tokens"], cards)
        else:
            raise Unsupported(f"expect.player: {key}")

    def expect_tokens(self, where: str, wanted: list, cards: list[CardState]) -> None:
        """The zone's tokens, all of them, counted by name."""
        for entry in wanted:
            only(entry, "name count", "expect.tokens")
            need("name" in entry, "expect.tokens: no name")
        expected = Counter()
        for entry in wanted:
            expected[entry["name"]] += entry.get("count", 1)
        names = Counter(self.seen(s).name for s in cards if is_token(s))
        self.same(f"{where}.tokens", dict(expected), dict(names))

    def seen(self, state: CardState) -> Any:
        """The object's characteristics as the game computes them."""
        if state.zone is Zone.BATTLEFIELD:
            return self.game.characteristics_of(state)
        return state

    def expect_object(self, label: str, state: CardState, key: str, wanted: Any) -> None:
        got: Any = None
        seen = self.seen(state)
        need(not (key == "name" and isinstance(wanted, list)), "expect.object: two names")
        if key == "zone":
            got = state.zone.value
        elif key in ("power", "toughness"):
            got = getattr(self.game, f"{key}_of")(state)
        elif key == "mana_value":
            got = seen.mana_value  # a copy has the value of what it copies (CR 707.2)
        elif key in ("damage", "tapped", "owner"):
            got = getattr(state, key)
        elif key == "name":
            got = seen.name if wanted is not None else seen.name or None
        elif key == "controller":
            got = state.controller_or_owner
        elif key == "face_down":
            got = not state.face_up
        elif key == "token":
            got = is_token(state)
        elif key == "phased_out":
            got = any(s.id == state.id for s in self.game.phased_out)
        elif key == "counters":
            got = {kind: n for kind, n in state.counters.counts.items() if n}
        elif key in ("types", "subtypes", "supertypes"):
            held = sorted(str(t).lower() for t in getattr(seen, key, getattr(state, key)))
            if key == "subtypes" and isinstance(wanted, dict):
                # A partial check: a changeling has too many types to list.
                only(wanted, "includes excludes", "expect.object.subtypes")
                for word in ("includes", "excludes"):
                    for subtype in wanted.get(word, []):
                        has = subtype.lower() in held
                        self.same(f"{label} is {subtype}", word == "includes", has)
                return
            need(isinstance(wanted, list), f"expect.object: {key} shape")
            wanted, got = sorted(t.lower() for t in wanted), held
        elif key == "colors":
            wanted, got = sorted(wanted), sorted(c.name.lower() for c in seen.colors)
        elif key == "attached_to":
            wanted, got = wanted and self.obj(wanted).id, state.attached_to
        elif key in ("has", "lacks"):
            unknown = [
                k
                for k in wanted
                if k not in KNOWN_KEYWORDS | NEEDS_NO_CODE and not keywords.executes(k)
            ]
            need(not unknown, f"expect.object: keyword {', '.join(unknown)}")
            held = {k: has_keyword(state, k, self.game) for k in wanted}
            if state.zone is not Zone.BATTLEFIELD:
                # The engine reads printed keywords there, not always given ones.
                given = [k for k, has in held.items() if not has and self.granted(state, k)]
                need(not given, "expect.object: a keyword given off the battlefield")
            got = [k for k in wanted if held[k] == (key == "has")]
        elif key == "lacks_ability":
            return self.lacks_ability(label, state, wanted)
        self.same(f"{label}.{key}", wanted, got)

    def granted(self, state: CardState, keyword: str) -> bool:
        """Does some card here give this keyword to others?"""
        grants = grant_of(keyword)
        return any(
            grants.search("\n".join(self.lines(other)).lower())
            for other in self.everything()
            if other.id != state.id
        )

    def lacks_ability(self, label: str, state: CardState, wanted: list) -> None:
        need(state.zone is Zone.BATTLEFIELD, "lacks_ability: off the battlefield")
        for entry in wanted:
            only(entry, "line", "lacks_ability")
            row = self.line_of(state, entry["line"])
            printed = printed_abilities(state.card)
            need(row in printed, "lacks_ability: the engine reads no ability on that line")
            has = [a.raw for a in self.game.activated_abilities(state)]
            self.same(f"{label} has line {entry['line']}", False, row in has)

    # -- the steps -----------------------------------------------------------

    @contextmanager
    def on_a_copy(self) -> Iterator[None]:
        """Try something on a decoded copy, so the game goes on untouched."""
        real = self.game, self.game.decisions
        kept = self.attack, self.block, dict(self.ids), list(self.claimed), list(self.asked)
        left_open = list(self.interchangeable)
        given = deepcopy(self.choices)
        self.game = Game.model_validate_json(real[0].model_dump_json(exclude={"decisions"}))
        self.game.decisions = Answers()
        self.game.decisions.run = self
        try:
            yield
        finally:
            self.game, self.game.decisions = real
            self.attack, self.block, self.ids, self.claimed, self.asked = kept
            self.choices, self.interchangeable = given, left_open

    def unread(self, message: str) -> bool:
        """Is a "has no X ability" refusal about an ability the engine never read?

        It is when the card prints X, or when some card here gives X to others.
        """
        missing = NO_ABILITY.search(message)
        if not missing:
            return "nothing offers" in message
        keyword = missing[1].lower()
        acting = message[: missing.start()].strip()
        grants = grant_of(keyword)
        for card_id in self.ids.values():
            state = self.game.find_by_id(card_id)
            if state is None:
                continue
            text = "\n".join(self.lines(state)).lower()
            if state.card.name == acting and re.search(rf"\b{keyword}\b", text):
                return True
            if grants.search(text):
                return True
        return False

    def refuse(self, action: str, spec: Any) -> None:
        """The engine must refuse the action."""
        message = self.refusal(action, spec)
        if wanted := UNNAMED_COST.search(message):
            # Refused for a cost nobody named: it stands only if no naming of it works.
            need(wanted[1] in COST_VERBS, "illegal: a cost the adapter cannot name")
            self.refusal_of_every_cost(action, spec, wanted[1], int(wanted[2]))
        elif EMPTY_CREW.search(message):
            need("tap" in spec, "illegal: a cost the adapter cannot name")

    def refusal_of_every_cost(self, action: str, spec: Any, verb: str, count: int) -> None:
        """Try the refused action with every choice of the objects its cost asks for."""
        player = self.game.priority_holder
        need(not self.choices.get(player), "illegal: refused for a cost nobody named")
        # A spell pays none of its own cost; the source of an ability may.
        spell = self.ids.get(spec["card"]) if action == "cast" else None
        payable = [
            state.id
            for state in self.everything()
            if state.zone in COST_ZONES[verb]
            and state.controller_or_owner == player
            and state.id != spell
        ]
        need(comb(len(payable), count) <= COST_TRIES, "illegal: too many ways to pay to try")
        used = set(self.used)
        # Objects with no label (a bare card name, a token) get one while they are tried.
        passing = {f"#{n}": card_id for n, card_id in enumerate(payable)}
        self.ids |= passing
        try:
            for named in combinations(passing, count):
                self.choices[player] = {verb: list(named)}
                sources = [passing[n] for n in named if self.taps_for_mana(passing[n])]
                try:
                    message = self.refusal(action, spec, naming=player, tapping=sources)
                finally:
                    del self.choices[player]
                    self.used = set(used)
                need(not UNNAMED_COST.search(message), "illegal: a cost the adapter cannot name")
                unpaid = sources and NO_MANA.search(message)
                need(not unpaid, "illegal: no mana left once the cost is named")
        finally:
            for label in passing:
                del self.ids[label]

    def taps_for_mana(self, card_id: UUID) -> bool:
        state = self.game.find_by_id(card_id)
        if state.zone is not Zone.BATTLEFIELD or state.tapped:
            return False
        return bool(tappable_mana_activations(state, self.game))

    def refusal(
        self, action: str, spec: Any, naming: str | None = None, tapping: tuple | list = ()
    ) -> str:
        """What the engine says against the action; `Mismatch` when it takes it.

        `naming` is the player whose only choice the adapter itself put in, `tapping`
        what that choice eats and the player taps for mana first: the engine leaves
        it out of its automatic payment (CR 601.2g).
        """
        acting = spec.get("card") if isinstance(spec, dict) else None
        if acting in self.ids:
            name = self.obj(acting).card.name
            need(card_support(card(name)).status != "silent", "illegal: an unread card")
        mana = spec.get("mana") if isinstance(spec, dict) else None
        one_colour = isinstance(mana, list) and len(mana) == 1
        with self.on_a_copy():
            for state in map(self.game.find_by_id, tapping):
                index, _ = tappable_mana_activations(state, self.game)[0]
                # One that asks for a colour stays untapped: then a mana refusal is a skip.
                with suppress(ValueError):
                    self.game.activate_ability(state, index, naming)
            try:
                self.act(action, spec)
            except Unanswered:
                raise Unsupported("illegal: a question before the refusal") from None
            except NotOffered as error:
                raise Unsupported(f"illegal: {error}") from None
            except ValueError as error:
                need(not self.unread(str(error)), "illegal: the engine reads no ability")
                unmet = any(given for player, given in self.choices.items() if player != naming)
                need(not unmet, "illegal: refused before its choices")
                return str(error)
            unmet = any(given for player, given in self.choices.items() if player != naming)
            need(not unmet, "illegal: a choice nobody asked for")
            need(not one_colour, "illegal: the engine reads one colour as every one")
            if action in ("cast", "activate") and self.game.stack:
                announced = getattr(self.game.stack[-1], "targets", None) or []
                slots = [ref.slot for ref in announced if ref.slot is not None]
                need(slots == sorted(slots), "illegal: the engine takes targets in any order")
        raise Mismatch(f"the engine accepted an illegal {action}: {spec}")

    def refuse_choice(self, step: dict, player: str, key: str, value: Any) -> None:
        """The engine must refuse this answer to the step's question.

        The step is played on a copy with the one answer swapped: the refusal
        counts only if it comes before anything else is asked.
        """
        with self.on_a_copy():
            given = self.choices.setdefault(player, {})
            if key == "damage":
                value = {**given.get(key, {}), **value}
            given[key] = deepcopy(value)
            self.probe, self.probed_at = (player, key, value), None
            try:
                self.run_actions(step)
            except Unanswered:
                self.unchecked.append(f"illegal choice: {key} leads to another question")
                return
            except ValueError:
                if self.probed_at != self.questions:
                    self.unchecked.append(f"illegal choice: {key} never judged")
                return
            finally:
                self.probe = None
            if self.probed_at is None:
                self.unchecked.append(f"illegal choice: {key} never asked")
                return
        raise Mismatch(f"the engine accepted an illegal choice of {player}: {key} {value}")

    def run_actions(self, step: dict) -> None:
        for action, spec in step.items():
            if action == "illegal":
                [(tried, tried_spec)] = spec.items()
                self.refuse(tried, tried_spec)
            elif action not in ("choices", "expect", "asked"):
                self.act(action, spec)

    def step(self, step: dict) -> None:
        only(step, " ".join(ACTIONS) + " expect choices illegal asked", "step")
        self.choices = deepcopy(step.get("choices") or {})
        self.claimed, self.asked, self.used = [], [], set()
        refused = [
            (player, key, value)
            for player, given in self.choices.items()
            for key, value in given.pop("illegal", {}).items()
        ]
        self.answering = {player for player, given in self.choices.items() if given}
        for player, key, value in refused:
            self.refuse_choice(step, player, key, value)
        if "expect" in step:
            self.expect(step["expect"])
        self.run_actions(step)
        left = sorted(
            key
            for player, given in self.choices.items()
            for key in given
            if (player, key) not in self.used
        )
        if left:
            # The game goes on: if the engine skipped a choice the rules give,
            # the expectations that follow say so.
            self.unchecked.append(f"answer to a question never asked: {', '.join(left)}")
        for label in self.claimed:
            state = self.obj(label)
            need(state.zone not in (Zone.HAND, Zone.LIBRARY, Zone.EXILE), "casts: not cast")
        if "asked" in step:
            self.same("asked", step["asked"], self.asked)


END = next(step for step in Step if step.value in ("end", "end_step"))


def play(scenario: dict) -> str:
    where, run = "setup", None
    try:
        run = Run(scenario)
        for number, step in enumerate(scenario["steps"], 1):
            where = f"step {number}"
            run.step(step)
    except Unsupported as reason:
        return f"skip: {run.unchecked[0] if run and run.unchecked else reason}"
    except Exception as error:
        note = f" [{'; '.join(run.unchecked)}]" if run and run.unchecked else ""
        return f"fail: {where}: {type(error).__name__}: {str(error)[:200]}{note}"
    return f"skip: {run.unchecked[0]}" if run.unchecked else "pass"


def verdicts(folder: str) -> dict[str, str]:
    found = {}
    for path in sorted((HERE / "scenarios" / folder).glob("*.yaml")):
        for scenario in yaml.safe_load(path.read_text())["scenarios"]:
            found[f"{path.name}::{scenario['id']}"] = play(scenario)
    return found


def main() -> None:
    """Print the passes, for `passes.json`."""
    found = {folder: verdicts(folder) for folder in ("core", "interactions")}
    passes = {f: [k for k, v in all_.items() if v == "pass"] for f, all_ in found.items()}
    print(json.dumps(passes, indent=2))


if __name__ == "__main__":
    main()
