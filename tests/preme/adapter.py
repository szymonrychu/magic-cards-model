"""Plays PREME Oracle scenarios (see README.md) through the engine's own entry points.

A verdict is `pass`, `fail: <why>` or `skip: <why>`. Whatever this file does not
translate raises `Unsupported`, so it is a skip and never a pass. That includes an
answer the scenario gives and nobody asked for, and a question it does not answer.
"""

import json
import re
from functools import cache
from pathlib import Path
from typing import Any

import yaml

from magic_cards_model.machines import Step
from magic_cards_model.machines.abilities import AbilityKind
from magic_cards_model.machines.combat import has_keyword
from magic_cards_model.machines.decisions import Decision, DecisionKind, DecisionScript
from magic_cards_model.machines.keywords import executes
from magic_cards_model.machines.layers import KNOWN_KEYWORDS
from magic_cards_model.machines.priority import PriorityOutcome
from magic_cards_model.models import Card, CardState, Color, Game, Player, Zone
from magic_cards_model.support import NEEDS_NO_CODE
from tests.cards import pool

HERE = Path(__file__).parent
PLAYERS = ("alice", "bob")
ZONES = ("library", "hand", "graveyard", "battlefield", "exile")
PASS_LIMIT = 200
STACK_KINDS = {AbilityKind.ACTIVATED: "ability", AbilityKind.TRIGGERED: "trigger"}
OBJECT_KEYS = (
    "zone power toughness damage tapped name owner mana_value controller face_down counters "
    "types subtypes supertypes colors attached_to has lacks"
)


class Unsupported(Exception):
    """The adapter cannot say this to the engine: a skip."""


class Mismatch(Exception):
    """The engine disagrees with the scenario: a failure."""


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
        self.game.turn.advance_to(self.step_named(turn.get("step", "precombat_main")))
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
        if zone is Zone.BATTLEFIELD:
            state.stored_controller = player
            state.bind_to_game(self.game)
            state.tapped = entry.get("tapped", False)
            state.summoning_sick = entry.get("sick", False)
            for kind, amount in (entry.get("counters") or {}).items():
                state.add_counters(kind, amount)
            self.game.battlefield.append(state)
        elif zone is Zone.EXILE:
            self.game.exile.append(state)
        else:
            self.game.player(player).add(state, zone)
        return state

    @staticmethod
    def step_named(name: str) -> Step:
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
        need(isinstance(label, str), "target: an object on the stack")
        return self.game.player(label) if label in PLAYERS else self.obj(label)

    def ref(self, candidates: Any, label: str) -> Any:
        """The candidate TargetRef a label means."""
        for ref in candidates:
            if label == ref.username or (label in self.ids and ref.card_id == self.ids[label]):
                return ref
        raise ValueError(f"{label} is not offered")

    # -- decisions -----------------------------------------------------------

    def answer(self, decision: Decision) -> object:
        kind, given = decision.kind, self.choices.get(decision.player, {})
        if kind is DecisionKind.DECLARE_ATTACKERS:
            pairs, self.attack = self.attack or [], None
            return tuple(pairs)
        if kind is DecisionKind.DECLARE_BLOCKERS:
            pairs, self.block = self.block or [], None
            return tuple(pairs)
        if kind is DecisionKind.ASSIGN_COMBAT_DAMAGE:
            for label in given.get("damage", {}):
                if decision.source_id == str(self.ids.get(label)):
                    shares = given["damage"].pop(label)
                    refs = [r for r, _ in decision.default_damage or ()] + list(decision.targets)
                    return tuple((self.ref(refs, k), n) for k, n in shares.items())
        elif kind is DecisionKind.CHOOSE_TARGETS and given.get("trigger_targets"):
            entry = given["trigger_targets"].pop(0)
            return tuple(self.ref(decision.targets, label) for label in entry["targets"])
        elif kind is DecisionKind.CHOOSE_CARDS:
            for key in ("discard", "sacrifice", "return", "search", "choose"):
                if isinstance(given.get(key), list):
                    return tuple(self.obj(label).id for label in given.pop(key))
        elif kind in (DecisionKind.MAY, DecisionKind.PAY_MANA, DecisionKind.PAY_LIFE):
            for key in ("pay_cost", "may"):
                if isinstance(given.get(key), bool):
                    return given.pop(key)
            if given.get("search") == []:
                given.pop("search")
                return False
            if given.get("search") or given.get("choose") or given.get("trigger_targets"):
                return True
        raise Unsupported(f"question without an answer: {kind.value}")

    # -- actions -------------------------------------------------------------

    def act(self, action: str, spec: Any) -> None:
        if action not in ("pass", "pass_until", "attack", "block", "cast", "activate", "play_land"):
            raise Unsupported(f"step: {action}")
        getattr(self, f"do_{action}")(spec)

    def do_pass(self, player: str) -> None:
        self.game.pass_priority(player)

    def pass_until(self, done: Any) -> None:
        self.new_step = False
        for _ in range(PASS_LIMIT):
            if self.game.priority_holder is None:
                self.game.advance()  # untap and cleanup: nobody holds priority (CR 117.3a)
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
        self.do_pass_until("declare_attackers")
        if self.attack is not None:
            raise Mismatch("nobody was asked to attack")

    def do_block(self, spec: dict) -> None:
        self.block = [(self.obj(b), self.obj(a)) for b, a in spec.items()]
        self.do_pass_until("declare_blockers")
        if self.block is not None:
            raise Mismatch("nobody was asked to block")

    def do_play_land(self, label: str) -> None:
        land = self.obj(label)
        self.game.play_land(land, land.owner)

    def sources(self, player: str, spec: dict) -> list[CardState]:
        if "pay" in spec:
            need(isinstance(spec["pay"], list), "pay shape")
            return [self.obj(label) for label in spec["pay"]]
        lands = self.game.permanents_controlled_by(player)
        return [s for s in lands if s.card.is_land and s.untapped]

    def do_cast(self, spec: dict) -> None:
        only(spec, "card targets pay x divide mode kicked using delve improvise", "cast")
        spell, player = self.obj(spec["card"]), self.game.priority_holder
        using = {}
        if "using" in spec:
            need(spec["using"] in ("flashback", "dash"), f"cast using {spec['using']}")
            using["keyword"] = spec["using"].title()
        costs = {"sacrifice", "discard", "return"} & set(self.choices.get(player, {}))
        need(not costs, "cast: an object chosen for its cost")
        labels = spec.get("targets") or list(spec.get("divide") or {})
        self.game.cast(
            spell,
            player,
            targets=[self.target(label) for label in labels] or None,
            division=[spec["divide"][label] for label in labels] if "divide" in spec else None,
            modes=[spec["mode"]] if "mode" in spec else None,
            x_value=spec.get("x"),
            kicker=int(spec.get("kicked", False)),
            delve=[self.obj(label) for label in spec.get("delve", [])] or None,
            improvise=[self.obj(label) for label in spec.get("improvise", [])] or None,
            mana_sources=self.sources(player, spec),
            **using,
        )

    def ability_index(self, source: CardState, line: int) -> int:
        """Which entry of `Game.activated_abilities` the card's printed line is."""
        faces = source.card.card_faces or [source.card]
        text = "\n".join(face.oracle_text or "" for face in faces).split("\n")
        abilities = self.game.activated_abilities(source)
        if source.card.is_land and len(abilities) == 1 and line == 1:
            return 0
        need(line <= len(text), "ability not printed on the card")
        printed = [n for n, row in enumerate(text, 1) if re.match(r"[^\"(]*?: ", row)]
        need(line in printed and len(printed) == len(abilities), "activate: a keyword ability")
        return printed.index(line)

    def do_activate(self, spec: dict) -> None:
        only(spec, "card line targets pay mana divide", "activate")
        source, player = self.obj(spec["card"]), self.game.priority_holder
        index = self.ability_index(source, spec["line"])
        labels = spec.get("targets") or list(spec.get("divide") or {})
        targets = [self.target(label) for label in labels] or None
        shares = [spec["divide"][label] for label in labels] if "divide" in spec else None
        payment = self.game.begin_activating(
            source, index, player, targets=targets, division=shares
        )
        if payment.shortfall:
            payment.auto_tap([s for s in self.sources(player, spec) if s is not source])
        payment.pay()
        color = Color(spec["mana"]) if "mana" in spec else None
        self.game.activate_ability(
            source, index, player, targets=targets, color=color, division=shares
        )
        self.game.retain_priority(player)

    # -- expectations --------------------------------------------------------

    def same(self, where: str, wanted: Any, got: Any) -> None:
        if wanted != got:
            raise Mismatch(f"{where}: expected {wanted}, engine has {got}")

    def expect(self, spec: dict) -> None:
        for label, wanted in spec.items():
            if label == "priority":
                self.same(label, wanted, self.game.priority_holder)
            elif label == "winner":
                self.same(label, wanted, self.game.winner)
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

    def expect_stack(self, wanted: list) -> None:
        got = list(reversed(self.game.stack))
        names = {card_id: label for label, card_id in self.ids.items()}
        expected, held = [], []
        for entry in wanted:
            only(entry, "spell ability trigger line", "expect.stack")
            [(kind, label)] = [(k, v) for k, v in entry.items() if k != "line"]
            expected.append(f"{kind} {label}")
        for item in got:
            ability = getattr(item, "ability", None)
            kind = STACK_KINDS[item.kind] if ability else "spell"
            source = item.source_id if ability else item.id
            held.append(f"{kind} {names.get(source, '?')}")
        self.same("stack", expected, held)
        for entry, item in zip(wanted, got, strict=True):
            if "line" in entry:
                self.expect_line(entry, item)

    def expect_line(self, entry: dict, item: Any) -> None:
        """Which printed line of its source the ability on the stack is."""
        ability = getattr(item, "ability", None)
        need(ability, "expect.stack: the line of a spell")
        source = self.obj(entry.get("ability") or entry["trigger"])
        faces = source.card.card_faces or [source.card]
        text = "\n".join(face.oracle_text or "" for face in faces).split("\n")
        found = [n for n, row in enumerate(text, 1) if row == ability.raw]
        need(found, "expect.stack: the ability is no printed line of its source")
        if entry["line"] not in found:
            self.same("stack line", entry["line"], found[0])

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
            only(wanted, "count includes excludes top", f"expect.{key}")
            zone = Zone(key)
            if key == "battlefield":
                held = [s.id for s in self.game.permanents_controlled_by(player)]
            elif key == "exile":
                held = [s.id for s in self.game.exile if s.owner == player]
            else:
                held = [s.id for s in state.cards_in(zone)]
            if "count" in wanted:
                self.same(f"{where}.count", wanted["count"], len(held))
            for label in wanted.get("includes", []):
                self.same(f"{where} has {label}", True, self.obj(label).id in held)
            for label in wanted.get("excludes", []):
                self.same(f"{where} has {label}", False, self.obj(label).id in held)
            top = [self.obj(label).id for label in wanted.get("top", [])]
            self.same(f"{where}.top", top, held[: len(top)])
        else:
            raise Unsupported(f"expect.player: {key}")

    def expect_object(self, label: str, state: CardState, key: str, wanted: Any) -> None:
        got: Any = None
        seen: Any = state
        if state.zone is Zone.BATTLEFIELD:
            seen = self.game.characteristics_of(state)
        need(not (key == "name" and isinstance(wanted, list)), "expect.object: two names")
        if key == "zone":
            got = state.zone.value
        elif key in ("power", "toughness"):
            got = getattr(self.game, f"{key}_of")(state)
        elif key in ("damage", "tapped", "owner", "mana_value"):
            got = getattr(state, key)
        elif key == "name":
            got = seen.name
        elif key == "controller":
            got = state.controller_or_owner
        elif key == "face_down":
            got = not state.face_up
        elif key == "counters":
            got = {kind: n for kind, n in state.counters.counts.items() if n}
        elif key in ("types", "subtypes", "supertypes"):
            wanted = sorted(t.lower() for t in wanted)
            got = sorted(str(t).lower() for t in getattr(seen, key, getattr(state, key)))
        elif key == "colors":
            wanted, got = sorted(wanted), sorted(c.name.lower() for c in seen.colors)
        elif key == "attached_to":
            wanted, got = wanted and self.obj(wanted).id, state.attached_to
        elif key in ("has", "lacks"):
            unknown = [
                k for k in wanted if k not in KNOWN_KEYWORDS | NEEDS_NO_CODE and not executes(k)
            ]
            need(not unknown, f"expect.object: keyword {', '.join(unknown)}")
            got = [k for k in wanted if has_keyword(state, k, self.game) == (key == "has")]
        self.same(f"{label}.{key}", wanted, got)

    # -- the steps -----------------------------------------------------------

    def refuse(self, action: str, spec: Any) -> None:
        """The engine must refuse, tried on a decoded copy so the game goes on untouched."""
        real, script, ids = self.game, self.game.decisions, (self.attack, self.block)
        self.game = Game.model_validate_json(real.model_dump_json(exclude={"decisions"}))
        self.game.decisions = Answers()
        self.game.decisions.run = self
        try:
            self.act(action, spec)
        except ValueError:
            need(not any(self.choices.values()), "illegal: refused before its choices were asked")
            return
        finally:
            self.game, self.game.decisions = real, script
            self.attack, self.block = ids
        need(not any(self.choices.values()), "illegal: a choice nobody asked for")
        raise Mismatch(f"the engine accepted an illegal {action}: {spec}")

    def step(self, step: dict) -> None:
        only(step, "expect pass pass_until cast choices illegal attack activate block play_land",
             "step")  # fmt: skip
        self.choices = json.loads(json.dumps(step.get("choices") or {}))
        for given in self.choices.values():
            need("illegal" not in given, "choices: illegal")
        for action, spec in step.items():
            if action == "expect":
                self.expect(spec)
            elif action == "illegal":
                [(tried, tried_spec)] = spec.items()
                self.refuse(tried, tried_spec)
            elif action != "choices":
                self.act(action, spec)
        left = sorted(k for given in self.choices.values() for k, v in given.items() if v != {})
        need(not left, f"answer to a question never asked: {', '.join(left)}")


END = next(step for step in Step if step.value in ("end", "end_step"))


def play(scenario: dict) -> str:
    where = "setup"
    try:
        run = Run(scenario)
        for number, step in enumerate(scenario["steps"], 1):
            where = f"step {number}"
            run.step(step)
    except Unsupported as reason:
        return f"skip: {reason}"
    except Exception as error:
        return f"fail: {where}: {type(error).__name__}: {str(error)[:200]}"
    return "pass"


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
