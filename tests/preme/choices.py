"""Says a scenario's `choices` to the engine when it asks (see adapter.py).

An answer comes from the step's `choices`, or is the only legal one there is.
Anything else is `Unsupported`. A key is removed once it has answered, so what is
left over at the end of a step was never asked.
"""

import re
from typing import Any

from magic_cards_model.machines.decisions import CardSplit, Decision, DecisionKind, legal_options
from tests.preme.errors import Unanswered, Unsupported

NONE = object()
COLORS = {"white": "W", "blue": "U", "black": "B", "red": "R", "green": "G"}
YES_NO = (DecisionKind.MAY, DecisionKind.PAY_MANA, DecisionKind.PAY_LIFE, DecisionKind.PAY_ENERGY)
AMOUNTS = (
    DecisionKind.CHOOSE_AN_AMOUNT,
    DecisionKind.PAY_LIFE_AMOUNT,
    DecisionKind.PAY_ENERGY_AMOUNT,
)
#: `choices` keys that name the cards of a `CHOOSE_CARDS` question.
PICKS = ("discard", "sacrifice", "return", "search", "choose")


def answer(run: Any, decision: Decision) -> object:
    given = run.choices.get(decision.player, {})
    found = scripted(run, decision, given)
    if found is NONE:
        found = only_answer(decision)
        if found is NONE and decision.kind is DecisionKind.CHOOSE_CARDS:
            found = any_order(decision, given)
        if found is not NONE and decision.kind is DecisionKind.ORDER_TRIGGERS:
            sources = {a.source_id for a in decision.abilities}
            run.interchangeable.append(
                {label for label, held in run.ids.items() if str(held) in sources}
            )
    if found is NONE:
        what = f"question without an answer: {decision.kind.value}"
        if decision.player not in run.answering:
            raise Unanswered(f"{what} ({decision.player}: {decision.prompt[:80]})")
        raise Unsupported(what)
    return found


def only_answer(decision: Decision) -> object:
    """The answer when the rules leave nothing to choose."""
    kind = decision.kind
    if kind in YES_NO and True not in legal_options(decision):
        return False
    if kind is DecisionKind.CHOOSE_TARGETS and len(decision.targets) == 1:
        return decision.targets if decision.target_minimum == 1 else NONE
    if kind is DecisionKind.CHOOSE_CARDS and decision.exact:
        return decision.cards if len(decision.cards) == decision.amount else NONE
    if (
        kind is DecisionKind.ORDER_TRIGGERS
        and len({(a.text, a.controller) for a in decision.abilities}) == 1
    ):
        # CR 603.3b: abilities that read the same are interchangeable.
        return tuple(a.id for a in decision.abilities)
    return NONE


def any_order(decision: Decision, given: dict) -> object:
    """CR 401.4: an order the scenario does not name is the owner's to pick."""
    if decision.prompt.startswith("order") and not {"library_order", "graveyard_order"} & set(
        given
    ):
        return decision.cards
    return NONE


def take(given: dict, key: str) -> Any:
    """The next entry of a list answer."""
    entry = given[key].pop(0)
    if not given[key]:
        del given[key]
    return entry


def scripted(run: Any, decision: Decision, given: dict) -> object:
    kind = decision.kind
    if kind is DecisionKind.DECLARE_ATTACKERS:
        pairs, run.attack = run.attack or [], None
        return tuple(pairs)
    if kind is DecisionKind.DECLARE_BLOCKERS:
        pairs, run.block = run.block or [], None
        return tuple(pairs)
    if kind is DecisionKind.ASSIGN_COMBAT_DAMAGE:
        return damage(run, decision, given)
    if kind is DecisionKind.CHOOSE_TARGETS:
        return targets(run, decision, given)
    if kind is DecisionKind.CHOOSE_CARDS:
        return cards(run, decision, given)
    if kind is DecisionKind.CHOOSE_PLAYERS and isinstance(given.get("choose"), list):
        return tuple(given.pop("choose"))
    if kind is DecisionKind.ORDER_TRIGGERS and "trigger_order" in given:
        return order(run, decision, given.pop("trigger_order"))
    if kind in YES_NO:
        return yes_no(run, decision, given)
    if kind in AMOUNTS and type(given.get("pay_cost")) is int:
        return given.pop("pay_cost")
    if kind is DecisionKind.CHOOSE_A_QUALITY:
        return quality(decision, given)
    if kind is DecisionKind.CHOOSE_A_MODE:
        if "(CR 616.1)" in decision.prompt and "replacement_order" in given:
            return replacement(run, decision, given["replacement_order"])
        return mode(run, decision, given)
    if kind in (DecisionKind.SCRY, DecisionKind.SURVEIL):
        return split(run, kind, given)
    if kind is DecisionKind.PUT_ON_TOP_OR_BOTTOM and given.get("option") in ("top", "bottom"):
        return given.pop("option") == "top"
    return NONE


def damage(run: Any, decision: Decision, given: dict) -> object:
    for label in given.get("damage", {}):
        if decision.cards[0] == run.ids.get(label):  # the creature assigning
            shares = given["damage"].pop(label)
            if not given["damage"]:
                del given["damage"]
            refs = [r for r, _ in decision.default_damage or ()] + list(decision.targets)
            return tuple((run.ref(refs, k), n) for k, n in shares.items())
    return NONE


def entry_for(run: Any, decision: Decision, entries: list) -> dict | None:
    """The `trigger_targets` or `casts` entry about the object that asks."""
    for entry in entries:
        label = entry.get("trigger") or entry.get("card")
        if label in run.ids and str(run.ids[label]) == decision.source_id:
            return entry
    return None


def only_line(entry: dict, entries: list) -> set[str]:
    """`line` picks between two triggers of one source; with one entry for the
    source there is nothing to pick."""
    same = [e for e in entries if e.get("trigger") == entry.get("trigger")]
    return {"line"} if len(same) == 1 else set()


def targets(run: Any, decision: Decision, given: dict) -> object:
    def refs(labels: list) -> tuple:
        if labels and isinstance(labels[0], list):
            labels = [label for group in labels for label in group]
        if not all(isinstance(label, str) for label in labels):
            raise Unsupported("targets: an ability on the stack")
        return tuple(run.ref(decision.targets, label) for label in labels)

    for key in ("trigger_targets", "casts"):
        entry = entry_for(run, decision, given.get(key) or [])
        if entry is None or "targets" not in entry:
            continue
        allowed = {"trigger", "card", "targets", "mode"} | only_line(entry, given[key])
        if extra := sorted(set(entry) - allowed):
            raise Unsupported(f"{key}: {', '.join(extra)}")
        if "mode" in entry:
            raise Unsupported(f"{key}: a mode that was never asked")
        given[key].remove(entry)
        if not given[key]:
            del given[key]
        return refs(entry["targets"])
    if decision.prompt.startswith("choose new targets") and isinstance(
        given.get("new_targets"), list
    ):
        return refs(given.pop("new_targets"))
    if isinstance(given.get("choose"), list):
        return refs(given.pop("choose"))
    return NONE


def cards(run: Any, decision: Decision, given: dict) -> object:
    def ids(labels: list) -> tuple:
        need_labels = all(isinstance(label, str) for label in labels)
        if not need_labels:
            raise Unsupported("choose: a matcher")
        return tuple(run.obj(label).id for label in labels)

    prompt = decision.prompt.lower()
    if prompt.startswith("order"):
        for key in ("library_order", "graveyard_order"):
            if key.split("_")[0] in prompt and isinstance(given.get(key), list):
                return ids(given.pop(key))
        return NONE
    if isinstance(given.get("keep"), dict) and decision.amount == 1:
        for kind, label in given["keep"].items():
            if run.ids.get(label) in decision.cards:
                del given["keep"][kind]
                if not given["keep"]:
                    del given["keep"]
                return (run.ids[label],)
    present = [key for key in PICKS if isinstance(given.get(key), list)]
    named = [key for key in present if key in prompt]
    if len(named) == 1 or len(present) == 1:
        return ids(given.pop((named or present)[0]))
    return NONE


def order(run: Any, decision: Decision, listed: list) -> tuple:
    """`trigger_order` lists the stack top first; the engine wants it bottom first."""
    if len(listed) != len(decision.abilities):
        raise Unanswered(
            f"trigger_order lists {len(listed)} triggers, the engine has "
            f"{len(decision.abilities)}: {', '.join(a.source_name for a in decision.abilities)}"
        )
    left = list(decision.abilities)
    chosen = []
    for entry in listed:
        entry = {"trigger": entry} if isinstance(entry, str) else entry
        if extra := sorted(set(entry) - {"trigger", "line"}):
            raise Unsupported(f"trigger_order: {', '.join(extra)}")
        source = str(run.ids.get(entry["trigger"]))
        found = [a for a in left if a.source_id == source]
        if "line" in entry and len({a.text for a in found}) > 1:
            # One trigger of this source needs no line to name it; a keyword's
            # trigger does not even read like its line.
            row = run.line_of(run.obj(entry["trigger"]), entry["line"])
            found = [a for a in found if a.text == row or a.text in row]
        if not found:
            raise ValueError(f"trigger_order: {entry} is not offered")
        if len({a.text for a in found}) > 1:
            raise Unsupported("trigger_order: two triggers of one source")
        left.remove(found[0])
        chosen.append(found[0].id)
    return tuple(reversed(chosen))


def yes_no(run: Any, decision: Decision, given: dict) -> object:
    if isinstance(given.get("pay_cost"), bool):
        return given.pop("pay_cost")
    may = given.get("may")
    if isinstance(may, bool):
        return given.pop("may")
    if isinstance(may, list):
        return take(given, "may")
    if "casts" in given:
        if not given["casts"]:
            del given["casts"]
            return False
        entry = given["casts"][0]
        if extra := sorted(set(entry) - {"card", "targets"}):
            raise Unsupported(f"casts: {', '.join(extra)}")
        run.claimed.append(entry["card"])
        if "targets" not in entry:
            take(given, "casts")
        return True
    new = given.get("new_targets")
    if new == "keep":
        del given["new_targets"]
        return False
    if isinstance(new, list):
        return True
    for key in (*PICKS, "trigger_targets"):
        if key in given:
            if given[key] == []:
                del given[key]
                return False
            return True
    return NONE


def quality(decision: Decision, given: dict) -> object:
    asked = (decision.quality or "").lower()
    for key, words in (
        ("creature_type", ("creature type", "creature_type")),
        ("card_name", ("card name", "card_name")),
        ("land_type", ("land type", "land_type")),
        ("color", ("color",)),
    ):
        if key in given and any(word in asked for word in words):
            return option_named(decision, given.pop(key))
    if "mana" in given and "color" in asked and isinstance(given["mana"], str):
        return option_named(decision, given.pop("mana"))
    return NONE


def option_named(decision: Decision, name: str) -> str:
    """The option that says `name`; the scenario's own word when none are listed."""
    wanted = {name.lower(), COLORS.get(name, name).lower()}
    for option in decision.options:
        if str(option).lower() in wanted:
            return option
    if decision.options:
        raise ValueError(f"{name} is not offered")
    return COLORS.get(name, name)


def replacement(run: Any, decision: Decision, listed: list) -> object:
    """CR 616.1: the first listed source that the engine offers applies next.

    The list answers every such question of the step, so it stays.
    """
    if not all(isinstance(label, str) for label in listed):
        raise Unsupported("replacement_order: an entry that is not a label")
    names = [run.obj(label).card.name for label in listed]
    if len(set(names)) != len(names):
        raise Unsupported("replacement_order: two sources of one name")
    for name in names:
        if name in decision.options:
            run.used.add((decision.player, "replacement_order"))
            return name
    if "the game" in decision.options:
        raise Unsupported("replacement_order: a source the engine does not name")
    return NONE


def mode(run: Any, decision: Decision, given: dict) -> object:
    """A mode by the number of its printed bullet (CR 700.2)."""
    entry = entry_for(run, decision, given.get("trigger_targets") or [])
    if entry is not None and "mode" in entry:
        number = entry.pop("mode")
        if set(entry) <= {"trigger"} | only_line(entry, given["trigger_targets"]):
            given["trigger_targets"].remove(entry)
            if not given["trigger_targets"]:
                del given["trigger_targets"]
    elif type(given.get("mode")) is int:
        number = given.pop("mode")
    else:
        return NONE
    if type(number) is not int:
        raise Unsupported("mode: several modes")
    source = next((s for s in run.game.battlefield if str(s.id) == decision.source_id), None)
    if source is None:
        raise Unsupported("mode: the source left the battlefield")
    bullets = [re.sub(r"^• *", "", row) for row in run.lines(source) if row.startswith("•")]
    if not 1 <= number <= len(bullets):
        raise Unsupported("mode: no such printed bullet")
    printed = bare(bullets[number - 1])
    found = [option for option in decision.options if bare(str(option)) == printed]
    if len(found) != 1:
        raise Unsupported("mode: the engine's options do not read like the card")
    return found[0]


def bare(text: str) -> str:
    """Rules text without reminder text, for comparing."""
    return re.sub(r"\s*\([^)]*\)", "", text).strip().rstrip(".").lower()


def split(run: Any, kind: DecisionKind, given: dict) -> object:
    key, away = ("scry", "bottom") if kind is DecisionKind.SCRY else ("surveil", "graveyard")
    if key not in given:
        return NONE
    spec = given[key]
    if set(spec) == {"each"}:  # one answer per question, in the order asked
        spec = take(spec, "each")
        if not given[key]:
            del given[key]
    else:
        del given[key]
    if extra := sorted(set(spec) - {away, "top"}):
        raise Unsupported(f"{key}: {', '.join(extra)}")
    return CardSplit(
        moved=tuple(run.obj(label).id for label in spec.get(away) or []),
        top_order=tuple(run.obj(label).id for label in spec.get("top") or []),
    )
