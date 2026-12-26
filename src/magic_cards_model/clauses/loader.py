"""Finds the clause file for a clause the readers refuse, and refuses bad files.

A lookup runs the static checks only, so a bad or missing file leaves the card
as unsupported as without it. Each file's own play is proven by `check`, which
the tests run for every file on every PR.
"""

import contextvars
import functools
import hashlib
import json
import logging
import re
from collections.abc import Callable
from pathlib import Path

from .schema import ClauseFile

# The engine imports this module, so everything that needs it is imported where used.

DIRECTORY = Path(__file__).parent.parent / "data" / "clauses"

_log = logging.getLogger(__name__)
#: The file under check, the only one visible while its own play runs, and the
#: step this replay leaves out.
_candidate: contextvars.ContextVar[tuple[str, ClauseFile, int | None] | None] = (
    contextvars.ContextVar("clause_candidate", default=None)
)
_verdicts: dict[str, str | None] = {}


@functools.lru_cache(maxsize=16384)
def normalize(card_name: str, text: str) -> str:
    """The key of a clause: lower case, no reminder text, no keyword lines (they
    have no full stop, CR 702) and no alternative cost line (CR 118.9, casting
    reads it), the card's own name as "this permanent"."""
    from ..machines.abilities import self_reference_names
    from ..machines.cost import alternative_cost_phrase_of_line

    text = re.sub(r"\([^)]*\)", "", text)
    text = " ".join(
        line.strip()
        for line in text.split("\n")
        if "." in line and alternative_cost_phrase_of_line(line) is None
    )
    for name in self_reference_names(card_name, legendary=False):
        text = re.sub(rf"\b{re.escape(name)}\b", "this permanent", text)
    return " ".join(text.lower().split())


@functools.lru_cache(maxsize=4096)
def _needle(body: str) -> str:
    """The longest stretch of a clause that its printed text holds verbatim."""
    return max(re.split(r"this permanent|\.", body), key=len).strip()


def _possible(text: str) -> bool:
    """Whether any file could read something in `text`. Asked before a key is
    built: almost every refusal and permanent has no file."""
    candidate = _candidate.get()
    lowered = text.lower()
    for data in (candidate[1],) if candidate else files().values():
        if _needle(data.body) in lowered:
            return True
    return False


def file_name(clause: str) -> str:
    head = "-".join(re.findall(r"[a-z0-9]+", clause)[:5])
    return f"{head}-{hashlib.sha1(clause.encode()).hexdigest()[:8]}.json"


@functools.cache
def files() -> dict[str, ClauseFile]:
    """Every file that has the right shape, by file name; the rest are refused."""
    found = {}
    for path in sorted(DIRECTORY.glob("*.json")):
        try:
            found[path.name] = ClauseFile.model_validate(json.loads(path.read_text()))
        except ValueError as error:
            _log.warning("clause file %s refused: %s", path.name, error)
    return found


def check(name: str, data: dict) -> str | None:
    """Why the file `name` holding `data` is refused, its play included, or
    `None` if it is not. For `scripts/card.py` and the tests, never for a lookup."""
    try:
        parsed = ClauseFile.model_validate(data)
    except ValueError as error:
        return str(error)
    return contextvars.Context().run(_replay, name, parsed)


def _refusal(name: str, data: ClauseFile) -> str | None:
    """The static checks, cheap enough to run at load."""
    from . import gate

    try:
        if name != file_name(data.clause):
            return f"the file must be named {file_name(data.clause)}"
        for card in data.cards:
            if card.split("//")[0].split(",")[0].strip().lower() in data.clause:
                return f"the clause names the card {card}"
        gate.read_steps(data)
    except Exception as error:  # fail closed
        return f"{type(error).__name__}: {error}"
    return None


def _replay(name: str, data: ClauseFile) -> str | None:
    """Run in a fresh context, so the play never touches a live game's ids."""
    from . import run

    _candidate.set((name, data, None))
    try:
        if refusal := _refusal(name, data):
            return refusal
        if problem := run.play(data):
            return problem
        for index in range(len(data.steps)):
            _candidate.set((name, data, index))
            if run.play(data) is None:
                return f"step {index + 1} is not shown by the example"
        return None
    except Exception as error:  # fail closed
        return f"{type(error).__name__}: {error}"


def _accepted(name: str, data: ClauseFile) -> bool:
    if name not in _verdicts:
        _verdicts[name] = contextvars.Context().run(_refusal, name, data)
        if _verdicts[name] is not None:
            _log.warning("clause file %s refused: %s", name, _verdicts[name])
    return _verdicts[name] is None


def _lookup(kind: str, body: str, event: object = None) -> tuple[str, ClauseFile] | None:
    from . import run

    if candidate := _candidate.get():
        found = [candidate[:2]]
        accepted = lambda name, data: True  # noqa: E731
    else:
        found, accepted = files().items(), _accepted
    for name, data in found:
        if data.kind != kind or data.body != body or not accepted(name, data):
            continue
        if event is None or event in run.events_of(data):
            return name, data
    return None


def _steps(data: ClauseFile) -> list:
    from . import gate, run

    steps = gate.read_steps(data)
    candidate = _candidate.get()
    if candidate and candidate[2] is not None:
        steps[candidate[2]] = run.Skipped(steps[candidate[2]])
    return steps


def source_of(card_name: str, text: str) -> str | None:
    """The `clause:<file>` label of a clause read from a file, else `None`."""
    if not _possible(text):
        return None
    key = normalize(card_name, text)
    for name, data in files().items():
        if data.clause == key and _accepted(name, data):
            return f"clause:{name}"
    return None


def _refused(effect: object) -> bool:
    return (
        effect is None
        or getattr(effect, "__name__", "").endswith("_notice_only")
        or getattr(effect, "unparsed_remainder", None) is not None
    )


def with_fallback(kind: str, text_at: int) -> Callable:
    """Wraps one `*_effect_for` exit: what its readers refuse, a file may read."""

    def wrap(read: Callable) -> Callable:
        @functools.wraps(read)
        def reader(*args, **kwargs):
            found = read(*args, **kwargs)
            text = args[text_at] if len(args) > text_at else kwargs.get("effect_text")
            if text is None or not _refused(found) or not _possible(text):
                return found
            event = args[1] if kind == "triggered" else None
            if (hit := _lookup(kind, normalize(args[0], text), event)) is None:
                return found
            from . import run

            return run.effect(_steps(hit[1]))

        return reader

    return wrap


def static_builders(
    oracle_text: str, card_name: str, reads: Callable[[str], bool], source_line: Callable
) -> list[Callable]:
    """Layer builders for the lines of `oracle_text` the readers refuse."""
    if not _possible(oracle_text):
        return []
    from . import run

    builders = []
    for line in oracle_text.split("\n"):
        hit = _lookup("static", normalize(card_name, line))
        if hit and not reads(line):
            builders.append(run.builder(_steps(hit[1]), line, source_line))
    return builders
