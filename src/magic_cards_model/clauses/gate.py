"""Static checks of a clause file: nothing printed may be dropped, nothing unsaid added."""

import re

from ..machines import abilities
from .ops import OPS
from .schema import ClauseFile, Phrase, Step

_JOINERS = {"then", "and", "."}


class Refused(Exception):
    pass


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9'+/-]+|\.", text.lower())


def _find(haystack: list[str], needle: list[str], start: int = 0) -> int:
    for at in range(start, len(haystack) - len(needle) + 1):
        if haystack[at : at + len(needle)] == needle:
            return at
    return -1


def _claim(left: list[str], phrase: Phrase) -> bool:
    for wording in sorted(phrase, key=len, reverse=True):
        needle = words(wording)
        if (at := _find(left, needle)) >= 0:
            del left[at : at + len(needle)]
            return True
    return False


def _check_step(step: Step, carried: str | None) -> None:
    left = words(step.text)
    required = list(step.phrases())
    if step.may:
        if not step.allows_may:
            raise Refused(f"this op has no may: {step.text!r}")
        required.insert(0, ("you may",))
    if step.if_ and not carried:
        required.insert(0, ("if you do",))
    for phrase in required:
        if not _claim(left, phrase):
            raise Refused(f"{step.text!r} does not say {phrase[0]!r}")
    for wording in step.optional:
        _claim(left, (wording,))
    if left:
        raise Refused(f"{step.text!r} has words no field claims: {' '.join(left)}")


def _check_when(data: ClauseFile) -> None:
    """The condition or cost must be one the line reader already reads."""
    if data.kind not in ("triggered", "activated"):
        if data.when:
            raise Refused(f"a {data.kind} clause has no `when`")
        return
    separator = ", " if data.kind == "triggered" else ": "
    if data.when and data.clause.startswith(data.when + separator):
        for ability in abilities._parse_line(data.clause, [], ""):
            if data.kind == "activated" and getattr(ability, "cost", None) == data.when:
                return
            event = getattr(ability, "event", None)
            if event is not None and data.when.endswith(ability.condition):
                return
    raise Refused(f"`when` is not read: {data.when!r}")


def read_steps(data: ClauseFile) -> list[Step]:
    """The file's steps as operations, or `Refused`."""
    _check_when(data)
    clause, at = words(data.clause), len(words(data.when))
    unclaimed: list[str] = []
    steps: list[Step] = []
    latest, latest_may, condition = None, None, None
    for raw in data.steps:
        if raw.get("op") not in OPS:
            raise Refused(f"unknown op {raw.get('op')!r}")
        step = OPS[raw["op"]].model_validate(raw)
        # "target:N" must be a target the clause actually prints.
        if any(
            isinstance(value, str)
            and value.startswith("target:")
            and int(value.removeprefix("target:")) >= clause.count("target")
            for value in raw.values()
        ):
            raise Refused(f"{step.text!r} names a target the clause does not print")
        if (step.op == "layer") != (data.kind == "static"):
            raise Refused("static clauses take layer steps, and only they do")
        if problem := step.problem(data.kind, data.clause):
            raise Refused(f"{step.text!r}: {problem}")
        needle = words(step.text)
        found = _find(clause, needle, at)
        if found < 0:
            raise Refused(f"step text is not in the clause, in order: {step.text!r}")
        # "if you do, X, then Y": a condition holds to the end of its sentence.
        carried = None if "." in clause[at:found] else condition
        if carried and step.if_ != carried:
            raise Refused(f"{step.text!r} is under the same condition: if {carried!r}")
        _check_step(step, carried)
        condition = step.if_
        # A reference is to the latest result, "if you do" to the latest may.
        if any(ref != latest for ref in step.refs()) or step.if_ not in (None, latest_may):
            raise Refused(f"{step.text!r} names the wrong earlier result")
        if step.as_:
            latest, latest_may = step.as_, step.as_ if step.may else latest_may
        if step.whole_sentence:
            end = found + len(needle)
            starts = found == len(words(data.when)) or clause[found - 1] == "."
            if not starts or clause[end : end + 1] not in ([], ["."]):
                raise Refused(f"{step.text!r} must be a whole sentence of the clause")
        # A reader's sentence could hide that it hangs on an earlier "may".
        if step.whole_sentence and latest_may:
            raise Refused(f"{step.text!r}: a reader's sentence cannot follow a may")
        unclaimed += clause[at:found]
        at = found + len(needle)
        steps.append(step)
    unclaimed += clause[at:]
    if dropped := [word for word in unclaimed if word not in _JOINERS]:
        raise Refused(f"words of the clause no step claims: {' '.join(dropped)}")
    return steps
