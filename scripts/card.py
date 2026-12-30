#!/usr/bin/env python
"""Add and prove cards: at most 20 lines of output, details in a log file.

    card.py check "Card Name" ...   verdict per clause, its abilities, tests (fetches it)
    card.py check                   judge the git diff against origin/main (the PR job)
    card.py new "Card Name" ...     a skeleton clause file per unread clause
    card.py find "words"            ops, readers and clause files matching the words
    card.py set <code|file>         a set code, name list or deck list, grouped by what is missing

`check` without a name exits 1 when it cannot judge: engine core changed (layers, triggers,
cost, casting, stack, models), test machinery or dependencies changed, a changed function
reaches no test, a text lost its reader, or nothing was run. --allow-core (env
CARD_CHECK_ALLOW_CORE=1, the PR label `full-suite`) is for a change whose full suite runs
too. It accepts the first two, replays the abilities and every clause file, compares support
verdicts with the base's support baseline and picks no test files; a changed function or
script no test reaches, nothing run, a time limit and a card that was already unread on the
base are printed as notes. A FAIL, a DIFF, a lost ability or reader, a verdict that got worse,
an unread card the baseline does not know and a refused clause file stay red.

Exit codes: 0 PASS, 1 FAIL, 2 NOT PROVEN (nothing failed, but a search or test hit a time
limit and is named). `check "Card Name"` looks only at the card, not at the branch, and
starts nothing after 40 s; `check` judges everything since --base (--budget, 420 s) and can take
many minutes on a large diff: `--base HEAD~1` judges the last commit only.
CARD_WORKERS sets the number of test processes (default 2).

Known gaps - a PASS does not prove these, the nightly full suite does:
  - callers are followed by name only: a function reached through an attribute, a registry
    value or a closure field can be missed
  - per changed parser at most 8 cards, 40 in all, and 12 test files (all of them for a
    changed module-level regex or table, else "full suite needed")
  - the dispatch fingerprint covers the four effect ladders, not the static, replacement,
    trigger-condition or cost readers
  - a changed table row is proven only if a selected card or test uses that very row; a
    removed row always answers "full suite needed"
  - a reader that reads the same text differently keeps its winner: only goldens and
    scenario tests of the selected cards can show it
  - a timing test (`*within_budget`) that fails is "not proven", never FAIL
  - `set` guesses the missing op from the verb of each sentence
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import importlib
import inspect
import io
import json
import logging
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from multiprocessing import current_process, get_context
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = "src/magic_cards_model/"
PRINTINGS = SRC + "data/printings/"
CLAUSES = SRC + "data/clauses/"
OPS = SRC + "clauses/ops/"
BASELINE = "tests/dispatch_fingerprint_baseline.json"
SUPPORT_BASELINE = "docs/card_coverage/support-baseline.json"
WORKERS = int(os.environ.get("CARD_WORKERS") or max(1, min(2, (os.cpu_count() or 2) // 2)))
MAX_TABLE_FILES, MAX_TABLE_CARDS = 60, 150
#: A broken ability with no golden makes the sweep try every recipe; give up instead.
SEARCH_SECONDS = 60
#: `check "Name"` starts nothing after this long, so it answers within a minute.
NAMED_SECONDS = 40
#: The diff check's default --budget: the PR job has ten minutes.
DIFF_SECONDS = 420

CORE = tuple(
    SRC + p
    for p in (
        "models/",
        "ids.py",
        "snapshot.py",
        "serialization.py",
        *(f"machines/{d}/" for d in ("layers", "triggers", "cost", "casting")),
        *(
            f"machines/{m}.py"
            for m in ("priority", "turn", "combat", "decisions", "delayed", "state_triggers")
        ),
    )
)
TEST_MACHINERY = (
    "pyproject.toml",
    "uv.lock",
    "tests/cards.py",
    "tests/conftest.py",
    "tests/scenarios/conftest.py",
    "tests/scenarios/harness.py",
    "tests/golden/__init__.py",
    "tests/test_behavioural_sweep.py",
)
#: Reaching one of these by name means guards or dispatch order changed, not one parser.
LADDERS = {
    "effect_for",
    "trigger_effect_for",
    "activated_effect_for",
    "_ability_effect_or_notice",
    "_spell_effect_or_notice",
    "_parse_mixed_clauses",
    "_parse_mixed_clause",
}


# ------------------------------------------------------------------ selection --


@dataclass
class Changes:
    functions: set[str] = field(default_factory=set)
    methods: set[str] = field(default_factory=set)
    tables: set[str] = field(default_factory=set)
    rows: dict[str, set[str]] = field(default_factory=dict)  # table -> keys of changed rows
    removed: set[str] = field(default_factory=set)  # "row 'key' of TABLE"
    rungs_touched: set[str] = field(default_factory=set)
    unjudged: list[str] = field(default_factory=list)


def _strip_docstrings(tree: ast.AST) -> ast.AST:
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if (
            isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef)
            and body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
        ):
            del body[0]
    return tree


def _targets(node: ast.stmt) -> list[str]:
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    return [n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)]


def _units(source: str) -> dict[tuple[str, str], list[ast.AST]]:
    """A module cut into what can change on its own: functions, tables, imports."""
    out: dict[tuple[str, str], list[ast.AST]] = defaultdict(list)
    for node in _strip_docstrings(ast.parse(source)).body:
        if isinstance(node, ast.FunctionDef):
            out["def", node.name].append(node)
        elif isinstance(node, ast.ClassDef):
            for child in node.body:
                if isinstance(child, ast.FunctionDef):
                    out["method", child.name].append(child)
            node.body = [c for c in node.body if not isinstance(c, ast.FunctionDef)]
            out["table", node.name].append(node)
        elif isinstance(node, ast.Assign | ast.AnnAssign | ast.AugAssign):
            for name in _targets(node):
                out["table", name].append(node)
        elif isinstance(node, ast.Import | ast.ImportFrom):
            module = getattr(node, "module", None) or ""
            for alias in node.names:
                name = alias.asname or alias.name
                out["import", name].append(ast.Constant(f"{module}:{alias.name}"))
        else:
            out["stmt", ast.dump(node)].append(node)
    return out


def _rows(nodes: list[ast.AST]) -> dict[str, str]:
    """The string-keyed rows of a literal table: key -> the row, dumped."""
    out = {}
    for node in nodes:
        value = getattr(node, "value", None)
        if isinstance(value, ast.Call) and value.args:  # frozenset({...}) and friends
            value = value.args[0]
        if isinstance(value, ast.Dict):
            pairs = zip(value.keys, value.values, strict=True)
        elif isinstance(value, ast.Set | ast.Tuple | ast.List):
            pairs = ((item, item) for item in value.elts)
        else:
            continue
        for key, row in pairs:
            if isinstance(key, ast.Constant) and isinstance(key.value, str) and key.value:
                out[key.value] = ast.dump(row)
    return out


def changed_units(old: str, new: str) -> Changes:
    """What differs between two versions of one module, ignoring comments and docstrings."""
    before, after = _units(old), _units(new)
    result = Changes()
    for key in before.keys() | after.keys():
        a, b = before.get(key, []), after.get(key, [])
        if [ast.dump(n) for n in a] == [ast.dump(n) for n in b]:
            continue
        kind, name = key
        if kind in ("def", "method"):
            (result.functions if kind == "def" else result.methods).add(name)
            if any(
                isinstance(d, ast.Call) and getattr(d.func, "attr", "") == "rung"
                for n in [*a, *b]
                for d in n.decorator_list
            ):
                result.rungs_touched.add(name)
        elif kind == "table":
            result.tables.add(name)
            was, now = _rows(a), _rows(b)
            if keys := {k for k in was.keys() | now.keys() if was.get(k) != now.get(k)}:
                result.rows[name] = keys
                result.removed |= {f"row {k!r} of {name}" for k in was.keys() - now.keys()}
        elif kind == "import":
            if a:  # a new import changes nothing until something uses it
                result.tables.add(name)
        else:
            refs = {n.id for x in [*a, *b] for n in ast.walk(x) if isinstance(n, ast.Name)}
            if refs:
                result.functions |= refs
            else:
                result.unjudged.append("a module-level statement with no name in it")
    return result


class Index:
    """Who uses which name, across the engine sources."""

    def __init__(self, sources: list[str]) -> None:
        self.users: dict[str, set[tuple[str, str]]] = defaultdict(set)
        self.attr_users: dict[str, set[tuple[str, str]]] = defaultdict(set)
        for source in sources:
            for (kind, name), nodes in _units(source).items():
                if kind in ("import", "stmt"):
                    continue
                for node in nodes:
                    for ref in ast.walk(node):
                        if isinstance(ref, ast.Name) and ref.id != name:
                            self.users[ref.id].add((kind, name))
                        elif isinstance(ref, ast.Attribute):
                            self.attr_users[ref.attr].add((kind, name))

    def users_of_table(self, table: str) -> set[str]:
        """The functions that read a table, through any tables built from it."""
        seen, todo, functions = set(), [table], set()
        while todo:
            name = todo.pop()
            if name in seen:
                continue
            seen.add(name)
            for kind, user in self.users[name] | self.attr_users[name]:
                if kind == "table":
                    todo.append(user)
                else:
                    functions.add(user)
        return functions

    def reach(self, name: str, winners: set[str], method: bool = False) -> tuple[set[str], bool]:
        """(the dispatch winners that reach `name`, whether a ladder or a guard does)."""
        seen, todo, hit, ladder = set(), [name], set(), False
        while todo:
            current = todo.pop()
            if current in seen:
                continue
            seen.add(current)
            if current in LADDERS:
                ladder = True
            elif current in winners:
                hit.add(current)  # a rung: its callers are the ladders themselves
            else:
                users = set(self.users[current])
                if method and current == name:
                    users |= self.attr_users[current]
                for kind, user in users:
                    todo += [user] if kind != "table" else self.users_of_table(user)
        return hit, ladder


# ------------------------------------------------------------------- grouping --

_LEAD = re.compile(
    r"^(?:then |and |if you do, |if (?:that player|they) (?:do|does), |you may |"
    r"(?:that|target) (?:player|opponent) (?:may )?|each (?:player|opponent) |you |it )+"
)
_CONDITION = re.compile(r"^(?:when|whenever|at) [^,]+, |^[^:]+: ")


def missing_op(text: str, kind: str, ops: set[str], readable: Callable[[str], bool]) -> str | None:
    """The operation an unread clause lacks, guessed from its verbs; None if a file is enough."""
    lowered = text.lower()
    if kind == "static":
        return None if "layer" in ops else "layer"
    for sentence in re.split(r"(?<=\.)\s+|, then |\. ", _CONDITION.sub("", lowered)):
        sentence = sentence.strip().rstrip(".")
        if not sentence or readable(sentence):
            continue
        rest = _LEAD.sub("", sentence)
        verb = rest.split()[0].strip(",.") if rest.split() else sentence
        stems = {verb, verb.removesuffix("s"), verb.removesuffix("es")}
        for op in ops:
            head, *others = op.split("_")
            if head in stems and all(o in sentence for o in others if o not in ("cards", "at")):
                break
        else:
            return min(stems, key=len)
    return None


def group_cards(cards: list[tuple[str, list[tuple[str, str, str]]]], ops, readable) -> dict:
    """[(name, [(status, kind, text)] )] -> {group: [names]} by what each card lacks."""
    groups: dict[str, list[str]] = defaultdict(list)
    for name, clauses in cards:
        lacking = set()
        for status, kind, text in clauses:
            if status == "handled":
                continue
            if kind == "keyword":
                lacking.add(f"keyword {text}")
            else:
                op = missing_op(text, kind, ops, lambda s, n=name: readable(n, s))
                lacking.add(f"op {op}" if op else "")
        real = sorted(x for x in lacking if x)
        label = "handled" if not lacking else f"needs {real[0]}" if real else "needs a clause file"
        groups[label].append(name)
    return dict(groups)


# --------------------------------------------------------------------- common --


class Report:
    def __init__(self, command: str) -> None:
        self.start = time.time()
        self.log = Path(tempfile.gettempdir()) / f"card-{command}-{os.getpid()}.log"
        self.lines: list[str] = []
        self.details: list[str] = []

    def phase(self, name: str) -> None:
        self.details.append(f"[{time.time() - self.start:.0f}s] {name}")

    def say(self, line: str) -> None:
        self.lines.append(line[:220])
        self.details.append(line)

    def note(self, text: str) -> None:
        self.details.append(text)

    def finish(self, failed: bool, unproven: bool = False) -> int:
        self.log.write_text("\n".join(self.details) + "\n")
        shown = self.lines
        if len(shown) > 18:
            shown = [*shown[:17], f"... {len(shown) - 17} more lines in the log"]
        print("\n".join(shown))
        verdict, code = ("FAIL", 1) if failed else ("NOT PROVEN", 2) if unproven else ("PASS", 0)
        print(f"{verdict} in {time.time() - self.start:.0f}s, log: {self.log}")
        return code


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def scryfall(path: str, payload: dict | None = None) -> dict:
    add_card = importlib.import_module("scripts.add_card")
    request = urllib.request.Request(
        "https://api.scryfall.com" + path,
        data=json.dumps(payload).encode() if payload else None,
        headers={**add_card.HEADERS, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return add_card.strip_dropped(json.load(response))


def _pool():
    return importlib.import_module("tests.cards").pool()


def resolve(name: str, report: Report) -> str:
    """The pool's name for a card, adding the printing first if the pool lacks it."""
    if name in _pool():
        return _pool()[name].name
    add_card = importlib.import_module("scripts.add_card")
    data = add_card.fetch(name)
    path = ROOT / PRINTINGS / f"{add_card.slugify(data['name'])}.json"
    path.write_text(json.dumps(data, indent=2) + "\n")
    importlib.import_module("tests.cards").pool.cache_clear()
    report.say(f"added printing {path.relative_to(ROOT)}")
    return _pool()[data["name"]].name


def clause_files() -> dict[str, dict]:
    files = {}
    for path in sorted((ROOT / CLAUSES).glob("*.json")):
        files[str(path.relative_to(ROOT))] = json.loads(path.read_text())
    return files


def op_names() -> dict[str, str]:
    """op -> the fields a step of it takes."""
    ops = {}
    for path in sorted((ROOT / OPS).glob("*.py")):
        if not path.stem.startswith("_"):
            fields = [
                (item.target.id.rstrip("_"))
                for node in ast.parse(path.read_text()).body
                if isinstance(node, ast.ClassDef)
                for item in node.body
                if isinstance(item, ast.AnnAssign)
                and item.target.id != "op"
                and "ClassVar" not in ast.dump(item.annotation)
            ]
            ops[path.stem] = ", ".join(dict.fromkeys(fields))
    return ops


def clause_loader():
    """`clauses/loader.py`: the engine's own key, file name and gate, if this tree has it."""
    if not (ROOT / SRC / "clauses/loader.py").exists():
        return None
    return importlib.import_module("magic_cards_model.clauses.loader")


# ---------------------------------------------------------------------- tests --


class SearchTimeout(BaseException):
    """Not an Exception, so the sweep's own `except` blocks cannot swallow it."""


def _give_up(*_) -> None:
    raise SearchTimeout


def run_case(job: tuple[str, str, int], deadline: float | None = None) -> tuple[str, str]:
    """Replay one ability's golden recipe; search for a recipe when there is none."""
    card, family, number = job
    import tests.test_behavioural_sweep as sweep
    from tests import golden

    text = sweep._handled(sweep.pool()[card], family)[number]
    kind = (
        "activated"
        if family == "activated"
        else sweep._event_kind(sweep._trigger_ability(sweep.pool()[card], text))
    )
    case = sweep.Case(card, text, kind, number)
    label = f"{card} {family}-{number}"
    if case.id in sweep.KNOWN_ENGINE_GAPS or sweep._driver_gap(case):
        return "xfail", label
    if kind in sweep.TRIGGER_KIND_SKIPS:
        return "skipped", label
    run = sweep.run_activation_case if family == "activated" else sweep.run_trigger_case
    path = golden.golden_path(card, family, number)
    old = json.loads(path.read_text()) if path.exists() else None
    seconds = SEARCH_SECONDS
    if deadline:
        seconds = min(seconds, int(deadline - time.time()))
        if seconds < 1:
            return "UNPROVEN", f"search not started, out of time: {label}"
    signal.signal(signal.SIGALRM, _give_up)
    signal.alarm(seconds)
    try:
        out = run(case, only=old["recipe"]) if old else run(case)
    except SearchTimeout:
        return "UNPROVEN", f"search timed out after {seconds}s: {label}"
    finally:
        signal.alarm(0)
    if out.record is None:
        return "FAIL", f"{label}: {out.detail[-300:]}"
    if old is None:
        return "ok", label
    new = json.loads(golden.dumps(out.record))
    if old == new:
        return "ok", label
    return "DIFF", f"{label}:\n" + "\n".join(golden.diff(old, new).splitlines()[:8])


def run_file(
    path: str, names: tuple[str, ...], deadline: float | None = None
) -> tuple[int, int, list[str], int]:
    """One test file; with `names`, only its tests that name one of those cards (if any do)."""
    import pytest

    class Collect:
        passed, failures, unrun = 0, [], 0

        def pytest_runtest_setup(self, item):
            if deadline and time.time() > deadline:
                self.unrun += 1
                pytest.skip("card.py ran out of time")

        def pytest_collection_modifyitems(self, items):
            fronts = [n.split(" //")[0] for n in names]
            keep = [
                item
                for item in items
                if any(
                    f in inspect.getsource(item.function)
                    or f in str(getattr(getattr(item, "callspec", None), "params", ""))
                    for f in fronts
                )
            ]
            items[:] = keep or items

        def pytest_runtest_logreport(self, report):
            if report.failed:
                message = str(report.longrepr).strip().splitlines()[-1]
                self.failures.append(f"FAILED {report.nodeid}: {message}"[:200])
            elif report.when == "call" and report.passed:
                self.passed += 1

    plugin = Collect()
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = pytest.main(["-q", "-p", "no:cacheprovider", path], plugins=[plugin])
    if code and not plugin.failures:
        plugin.failures.append(f"FAILED {path}: pytest exit {int(code)}")
    return int(code), plugin.passed, plugin.failures, plugin.unrun


def scenario_files(names: list[str]) -> dict[str, int]:
    """Scenario files that quote one of the names -> how many of the names."""
    ranked: dict[str, int] = defaultdict(int)
    texts = {str(p.relative_to(ROOT)): p.read_text() for p in (ROOT / "tests").rglob("test_*.py")}
    for name in names:
        quoted = re.compile(rf"[\"']{re.escape(name.split(' //')[0])}(?: //[^\"']*)?[\"']")
        for path, text in texts.items():
            if path.startswith("tests/scenarios/") and quoted.search(text):
                ranked[path] += 1
    return ranked


def files_naming(identifiers: set[str]) -> dict[str, set[str]]:
    """identifier -> test files that mention it."""
    found: dict[str, set[str]] = defaultdict(set)
    skip = re.compile(r"test_(behavioural_sweep|split_|dispatch_fingerprint|card_cli)")
    for path in (ROOT / "tests").rglob("test_*.py"):
        if not skip.search(path.name):
            for word in identifiers & set(re.findall(r"\w+", path.read_text())):
                found[word].add(str(path.relative_to(ROOT)))
    return found


def _may_have_children() -> None:
    """Pool workers are daemonic, so a test that starts a process would fail only here."""
    current_process().daemon = False


def execute(
    report: Report,
    checked: list[str],
    files: dict[str, bool],
    deadline: float | None = None,
) -> tuple[bool, int, bool]:
    """Run the abilities of `checked` and `files` (path -> filter by card name).

    Returns (failed, how many checks ran, whether something was left unproven)."""
    os.environ["MCM_SWEEP_CARDS"] = "|".join(checked) or "-"
    support = importlib.import_module("magic_cards_model.support")
    golden = importlib.import_module("tests.golden")
    jobs, lost = [], []
    for name in checked:
        card = _pool()[name]
        counts: dict[str, int] = defaultdict(int)
        if support.in_target_formats(card):
            for clause in support.card_support(card).clauses:
                if clause.status == "handled" and clause.kind in ("triggered", "activated"):
                    jobs.append((name, clause.kind, counts[clause.kind]))
                    counts[clause.kind] += 1
        for path in (golden.GOLDEN_DIR / golden.slug(name)).glob("*-*.json"):
            family, number = path.name.split(".")[0].rsplit("-", 1)
            if int(number) >= counts[family]:
                lost.append(f"LOST {name}: {family}-{number} was handled, now is not")

    report.phase(f"{len(jobs)} abilities and {len(files)} files")
    importlib.import_module("pytest")
    if jobs:
        importlib.import_module("tests.test_behavioural_sweep")
    bad: list[str] = []
    unproven: list[str] = []
    tally: dict[str, int] = defaultdict(int)
    passed = 0
    # A fresh fork per ability and per file: one test file may not leak into the next.
    with get_context("fork").Pool(WORKERS, _may_have_children, maxtasksperchild=1) as pool:
        abilities = [pool.apply_async(run_case, (job, deadline)) for job in jobs]
        suites = [
            pool.apply_async(run_file, (path, tuple(checked) if by_name else (), deadline))
            for path, by_name in files.items()
        ]
        for status, detail in (result.get() for result in abilities):
            tally[status] += 1
            report.note(f"ability {status} {detail}")
            if status in ("FAIL", "DIFF"):
                bad.append(f"{status} {detail}")
            elif status == "UNPROVEN":
                unproven.append(f"not proven: {detail}")
        for path, result in zip(files, suites, strict=True):
            _, count, failures, unrun = result.get()
            passed += count
            for failure in failures:
                if "within_budget" in failure:  # a CPU time limit: load decides it
                    unproven.append(f"not proven: timing test failed under load, {failure}")
                else:
                    bad.append(failure)
            if unrun:
                unproven.append(f"not proven: out of time, {unrun} tests not run in {path}")
    report.note("files:\n" + "\n".join(files))
    summary = ", ".join(f"{k} {v}" for k, v in tally.items()) or "none"
    report.say(f"abilities: {summary}; tests: {passed} passed in {len(files)} files")
    for line in [*lost, *bad, *unproven]:
        for part in line.splitlines():
            report.say(part)
    ran = passed + tally["ok"] + tally["DIFF"] + tally["FAIL"]
    return bool(lost or bad), ran, bool(unproven)


# ---------------------------------------------------------------------- check --


def check_cards(report: Report, names: list[str], cap: int) -> int:
    support = importlib.import_module("magic_cards_model.support")
    names = [resolve(n, report) for n in names]
    files_by_card = clause_files()
    failed, gated = False, set()
    for name in names:
        result = support.card_support(_pool()[name])
        report.say(f"{name}: {result.status}")
        for clause in result.clauses:
            status = clause.status
            failed |= status != "handled"
            mark = "ok" if status == "handled" else status.upper()
            report.say(f"  {mark} {clause.kind} ({clause.source}): {clause.text[:90]!r}")
            if status != "handled":
                report.note(f"    reason: {clause.reason}")
        for path, data in files_by_card.items():
            if name in data.get("cards", []):
                loader = clause_loader()
                refused = loader and loader.check(Path(path).name, data)
                failed |= bool(refused)
                if refused:
                    report.say(f"  REFUSED {path}: {' '.join(refused.split())[:120]}")
                    report.note(refused)
                else:
                    report.say(f"  clause file {path}")
                    if loader:
                        gated.add(name)  # the gate played it
    picked = scenario_files(names)
    chosen = sorted(picked, key=lambda f: (-picked[f], f))
    files = {path: True for path in chosen[:cap]}
    if len(chosen) > cap:
        report.say(f"{len(chosen) - cap} more scenario files left to nightly")
    ran_bad, ran, unproven = execute(report, names, files, report.start + NAMED_SECONDS)
    if not ran and (unplayed := [n for n in names if n not in gated]):
        report.say(
            f"not proven: nothing played {', '.join(unplayed)} "
            "(no ability, scenario test or clause file ran)"
        )
        unproven = True
    return report.finish(failed or ran_bad, unproven)


def diff_files(base: str) -> dict[str, str]:
    """path -> status letter, for everything different from `base`, untracked included."""
    out = {}
    for line in git("diff", "--name-status", "--no-renames", base).splitlines():
        status, path = line.split("\t", 1)
        out[path] = status
    for path in git("ls-files", "--others", "--exclude-standard").splitlines():
        out[path] = "A"
    return out


def old_source(base: str, path: str) -> str:
    done = subprocess.run(["git", "show", f"{base}:{path}"], capture_output=True, text=True)
    return done.stdout if done.returncode == 0 else ""


def moved_texts(base: str) -> tuple[dict[str, str], list[str]]:
    """(texts whose winning parser differs from the base's fingerprint -> the old winner,
    lines for the texts that lost their reader and are not accepted in the tree's baseline)."""
    fingerprint = importlib.import_module("scripts.dispatch_fingerprint")
    live = fingerprint.compute_fingerprint()
    before = json.loads(old_source(base, BASELINE) or "{}")
    accepted = json.loads((ROOT / BASELINE).read_text())
    moved, lost = {}, []
    for entry, chain in before.items():
        for variant, winners in chain["results"].items():
            now = live.get(entry, {}).get("results", {}).get(variant, {})
            tree = accepted.get(entry, {}).get("results", {}).get(variant, {})
            for text, winner in winners.items():
                new = now.get(text)
                if new is None or new == winner:
                    continue
                moved[text] = winner if winner != "<none>" else new
                if new == "<none>" and tree.get(text) != "<none>":
                    lost.append(f"LOST reader: {winner} no longer reads {text[:100]!r}")
    return moved, sorted(set(lost))


def cards_with(texts: list[str], blobs: dict[str, str], per_text: int) -> list[str]:
    found: list[str] = []
    for text in texts:
        needle = text.lower()
        found += [name for name, blob in blobs.items() if needle in blob][:per_text]
    return list(dict.fromkeys(found))


def neighbour_rungs(rungs: set[str]) -> set[str]:
    chains = importlib.import_module("magic_cards_model.machines.effects._chains")
    importlib.import_module("magic_cards_model.machines.effects")
    near: set[str] = set()
    for value in vars(chains).values():
        if isinstance(value, chains.Chain):
            for segment in value.segments:
                order = [fn.__name__ for fn in value.segment_rungs(segment)]
                for i, name in enumerate(order):
                    if name in rungs:
                        near |= set(order[max(0, i - 2) : i + 3])
    return near - rungs


def check_diff(report: Report, base_ref: str, cap: int, allow_core: bool, budget: int) -> int:
    base = git("merge-base", base_ref, "HEAD").strip()
    diff = diff_files(base)
    engine = [p for p in diff if p.startswith(SRC) and p.endswith(".py")]
    if engine or len(diff) > 20:
        ahead = git("rev-list", "--count", f"{base}..HEAD").strip()
        print(
            f"large change: {len(diff)} files ({len(engine)} engine sources), {ahead} commits "
            f"since {base_ref}; expect {'5 to 25' if engine else '2 to 5'} min. For your last "
            'commit only use --base HEAD~1; for one card use check "Name".',
            flush=True,
        )
    cards: list[str] = []
    lost: list[str] = []
    changes = Changes()
    needs_full: list[str] = []
    cannot: list[str] = []
    notes: list[str] = []
    unreached = notes if allow_core else cannot  # the full suite answers these
    files: dict[str, bool] = {}
    identifiers: list[tuple[str, str]] = []  # (changed name, where)
    used_ops: set[str] = set()
    reader_names: set[str] = set()  # changed outside the core: only these can move a reading
    code_changed = False

    for path, status in diff.items():
        exists = (ROOT / path).exists()
        if path.endswith(".md") or path.startswith(("docs/", ".github/", ".claude/", "memory/")):
            continue
        if path in ("mise.toml", ".gitignore", "tests/ci_weights.json", BASELINE):
            continue
        code_changed = True
        if path in TEST_MACHINERY or path.startswith("tests/fixtures/"):
            needs_full.append(path)
        elif path.startswith(PRINTINGS):
            if exists:
                cards.append(json.loads((ROOT / path).read_text())["name"])
            else:
                cannot.append(f"printing removed: {path}")
        elif path.startswith(CLAUSES):
            files["tests/test_clauses.py"] = False
            if exists:
                cards += json.loads((ROOT / path).read_text()).get("cards", [])
        elif path.startswith("tests/golden/"):
            slug = path.split("/")[2]
            golden = importlib.import_module("tests.golden")
            cards += [n for n in _pool() if golden.slug(n) == slug][:1]
        elif path.startswith("tests/"):
            if exists and Path(path).name.startswith("test_") and path.endswith(".py"):
                files[path] = False
            else:
                needs_full.append(path)
        elif path.startswith("scripts/"):
            stem = Path(path).stem
            test = f"tests/test_{'card_cli' if stem == 'card' else stem}.py"
            if (ROOT / test).exists():
                files[test] = False
            else:
                unreached.append(f"no test for {path}")
        elif path.startswith(SRC) and path.endswith(".py"):
            if path.startswith(OPS):
                used_ops.add(Path(path).stem)
                files["tests/test_clauses.py"] = False
                continue
            if path.startswith(CORE):
                needs_full.append(path)
            if path.startswith(SRC + "clauses/"):
                files["tests/test_clauses.py"] = False
                continue
            new = (ROOT / path).read_text() if exists else ""
            one = changed_units(old_source(base, path), new)
            changes.functions |= one.functions
            changes.methods |= one.methods
            changes.tables |= one.tables
            changes.rows |= one.rows
            needs_full += [f"removed {row} ({path})" for row in sorted(one.removed)]
            changes.rungs_touched |= one.rungs_touched
            unreached += [f"{why} in {path}" for why in one.unjudged]
            if not path.startswith(CORE):
                reader_names |= one.functions | one.methods | one.tables | one.rungs_touched
            if Path(path).name in ("_chains.py", "dispatch.py"):
                changes.rungs_touched.add(Path(path).name)
            for name in one.functions | one.methods | one.tables:
                identifiers.append((name, path))
            if status == "D":
                needs_full.append(f"{path} (deleted)")
        else:
            unreached.append(f"do not know how to test {path}")

    if "tests/test_clauses.py" in files and not (ROOT / "tests/test_clauses.py").exists():
        del files["tests/test_clauses.py"]
        cannot.append("clause files or ops changed but tests/test_clauses.py is missing")
    for data in clause_files().values():
        if used_ops & {step.get("op") for step in data.get("steps", [])}:
            cards += data.get("cards", [])

    named = []
    for name in dict.fromkeys(cards):
        if name in _pool():
            named.append(_pool()[name].name)
        else:
            cannot.append(f"no printing for {name}: card.py check {name!r} adds it")

    # Changed code -> dispatch winners -> corpus texts -> cards and tests.
    rungs: set[str] = set()
    reached_cards: list[str] = []
    all_reached: set[str] = set()  # before the caps
    wide = bool(changes.tables)
    parsers_of: dict[str, set[str]] = {}  # changed name -> the dispatch winners it reaches
    parser_change = bool(changes.rungs_touched)
    if identifiers or changes.rungs_touched:
        index = Index([p.read_text() for p in (ROOT / SRC).rglob("*.py")])
        baseline = json.loads(old_source(base, BASELINE) or "{}")
        texts_of: dict[str, set[str]] = defaultdict(set)
        for chain in baseline.values():
            for variant in chain["results"].values():
                for text, winner in variant.items():
                    texts_of[winner].add(text)
        winners = set(texts_of) - {"<none>"} - LADDERS | changes.rungs_touched
        seeds: dict[str, set[str]] = {
            n: {n} for n in changes.functions | changes.methods | changes.rungs_touched
        }
        for table in changes.tables:
            seeds[table] = index.users_of_table(table)
        by_name = files_naming(
            {n for s in seeds.values() for n in s} | set(seeds) - {"_chains.py", "dispatch.py"}
        )
        for seed, functions in sorted(seeds.items()):
            found: set[str] = set()
            ladder = False
            for function in functions:
                hit, through_ladder = index.reach(function, winners, function in changes.methods)
                found |= hit
                ladder |= through_ladder
            direct = set().union(*(by_name.get(n, set()) for n in functions | {seed}))
            rungs |= found
            parsers_of[seed] = found
            if seed in reader_names:
                parser_change |= bool(found) or ladder
            for path in sorted(direct):
                files.setdefault(path, False)
            if not (found or ladder or direct or seed.endswith(".py")):
                unreached.append(f"nothing reached: no parser or test uses {seed}")
            report.note(f"{seed}: parsers {sorted(found)}, tests {sorted(direct)}")

        oracle = importlib.import_module("magic_cards_model.support")._oracle_texts
        blobs = {c.name: "\n".join(oracle(c)).lower() for c in _pool().values()}
        for rung in sorted(rungs):
            texts = sorted(texts_of[rung])
            found_cards = cards_with(texts, blobs, MAX_TABLE_CARDS if wide else len(blobs))
            all_reached |= set(found_cards)
            reached_cards += found_cards if wide else found_cards[:8]
        for table, keys in sorted(changes.rows.items()):
            texts = sorted(set().union(*(texts_of[r] for r in parsers_of.get(table, ()))))
            for key in sorted(keys):
                word = re.compile(rf"\b{re.escape(key)}", re.IGNORECASE)
                using = [t for t in texts or blobs.values() if word.search(t)]
                if not using:
                    needs_full.append(f"no card text uses row {key!r} of {table}")
                elif texts:  # these first, so the cap below cannot drop them
                    reached_cards = cards_with(using, blobs, 2)[:8] + reached_cards
        if parser_change:
            report.phase("fingerprint")
            moved, lost = moved_texts(base)
            cannot += lost
            moved_cards = cards_with(sorted(moved), blobs, 2)
            report.say(f"fingerprint: {len(moved)} texts changed parser")
            report.note("\n".join(f"moved: {t!r}" for t in sorted(moved)))
            reached_cards = moved_cards + reached_cards
            if changes.rungs_touched:
                files["tests/test_dispatch_order.py"] = False
                for rung in sorted(neighbour_rungs(rungs)):
                    reached_cards += cards_with(sorted(texts_of[rung])[:2], blobs, 1)
            elif (ROOT / "tests/test_dispatch_order.py").exists():
                files["tests/test_dispatch_order.py"] = False

    reached_cards = [n for n in dict.fromkeys(reached_cards) if n not in named]
    if wide and len(reached_cards) > MAX_TABLE_CARDS:
        needs_full.append(f"a table reaches {len(reached_cards)} cards")
        reached_cards = reached_cards[:40]
    elif not wide:
        reached_cards = reached_cards[:40]
    checked = list(dict.fromkeys(named + reached_cards))
    cut = all_reached - set(checked)

    ranked: dict[str, int] = defaultdict(int)
    for weight, names in ((100, named), (1, reached_cards)):
        for path, hits in scenario_files(names).items():
            ranked[path] += weight * hits
    picked = [f for f in sorted(ranked, key=lambda f: (-ranked[f], f)) if f not in files]
    limit = MAX_TABLE_FILES if wide else cap
    skipped = max(0, len(picked) - limit)
    if skipped and wide:
        needs_full.append(f"a table selects {len(picked)} test files")
        limit = cap
    for path in picked[:limit]:
        files[path] = not wide

    support = importlib.import_module("magic_cards_model.support")
    unread = [
        f"UNREAD {name}: {c.status}: {c.text[:80]!r}"
        for name in named
        for c in support.card_support(_pool()[name]).clauses
        if c.status != "handled"
    ]
    report.say(
        f"diff: {len(diff)} files, {len(named)} cards, {len(changes.functions | changes.methods)} "
        f"functions, {len(changes.tables)} tables, {len(rungs)} parsers, "
        f"{len(reached_cards)} reached cards, {skipped} test files left out"
    )
    for line in [] if allow_core else unread:
        report.say(line)
    if cut:
        report.say(
            f"cut: {len(cut)} of {len(all_reached)} cards of the changed parsers not checked "
            "(at most 8 per parser, 40 in all); the nightly covers them"
        )
    if changes.tables:
        report.say("table rows are only partly checked here: the nightly full suite covers them")
    refused = []
    if allow_core:
        files = {}
        before = {
            row["name"]: row["status"]
            for row in json.loads(old_source(base, SUPPORT_BASELINE) or "[]")
        }
        unread = []
        for name in checked:
            now = support.card_support(_pool()[name]).status
            was = before.get(name)
            if now == "handled":
                continue
            if was == "handled" or (was is None and name in named):
                unread.append(f"UNREAD {name}: {was or 'not in the baseline'} -> {now}")
                report.say(unread[-1])
            else:
                notes.append(f"{name}: {now}, on the base {was or 'not in the baseline'}")
        if loader := clause_loader():
            refused = [
                f"REFUSED {path}: {' '.join(why.split())[:120]}"
                for path, data in clause_files().items()
                if (why := loader.check(Path(path).name, data))
            ]
        for line in refused:
            report.say(line)
    if lost:  # already red: do not spend minutes replaying abilities nothing reads
        report.say(f"{len(lost)} texts lost their reader, so no ability or test was run")
        failed, ran, unproven = True, 1, False
    else:
        failed, ran, unproven = execute(report, checked, files, report.start + budget)

    if needs_full:
        verdict = "full suite run accepted" if allow_core else "full suite needed"
        report.lines.insert(1, f"{verdict}: {', '.join(sorted(set(needs_full)))}"[:220])
        report.note(f"{verdict}: {needs_full}")
        failed |= not allow_core
    for i, line in enumerate(sorted(set(cannot))):
        report.lines.insert(1 + i, f"CANNOT PASS {line}"[:220])
        report.note(line)
    failed |= bool(cannot or unread or refused)
    printings_only = named and all(
        p.startswith(PRINTINGS) or p.endswith(".md") or p.startswith("docs/") for p in diff
    )
    if printings_only and not ran and not failed:
        report.say(
            "printings only, every clause already read: passes with nothing to run "
            '(check "Name" says whether anything played it)'
        )
    elif code_changed and not ran and not unproven:
        if allow_core:
            notes.append("nothing reached: no ability ran")
        else:
            report.lines.insert(1, "CANNOT PASS nothing reached: no ability or test ran")
            failed = True
    if not code_changed:
        report.say("no engine change: nothing was tested")
        failed |= not diff
    for line in sorted(set(notes)):
        report.say(f"note: {line}")
    return report.finish(failed, unproven and not allow_core)


# ------------------------------------------------------------- new, find, set --


def cmd_new(report: Report, names: list[str]) -> int:
    loader = clause_loader()
    if not loader:
        report.say("this tree has no clause files (src/magic_cards_model/clauses/)")
        return report.finish(True)
    support = importlib.import_module("magic_cards_model.support")
    failed = False
    for name in names:
        name = resolve(name, report)
        unread = [c for c in support.card_support(_pool()[name]).clauses if c.status != "handled"]
        if not unread:
            report.say(f"{name}: every clause is read, no file needed")
        for clause in unread:
            if clause.kind == "keyword":
                report.say(f"{name}: keyword {clause.text} is engine work, not a clause file")
                failed = True
                continue
            key = loader.normalize(name, clause.text)
            path = ROOT / CLAUSES / loader.file_name(key)
            data = {"clause": key, "kind": clause.kind}
            if clause.kind in ("triggered", "activated"):
                data["when"] = re.split(": " if clause.kind == "activated" else ", ", key)[0]
            data |= {"steps": [{"text": "", "op": ""}], "play": {"expect": {}}, "cards": [name]}
            if path.exists():
                report.say(f"{name}: exists {path.relative_to(ROOT)}")
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, indent=2) + "\n")
            report.say(f"{name}: wrote {path.relative_to(ROOT)}")
    ops = op_names()
    for op, fields in ops.items():
        report.say(f"op {op}: {fields}")
    return report.finish(failed)


def cmd_find(report: Report, words: str) -> int:
    wanted = words.lower().split()
    phrase = " ".join(wanted)
    hits: list[str] = []
    for op, fields in op_names().items():
        if any(w in op.split("_") for w in wanted):
            hits.append(f"op {OPS}{op}.py:1 ({fields})")
    for path, data in clause_files().items():
        if phrase in data.get("clause", ""):
            hits.append(f"clause file {path}:1")
    defs: dict[str, str] = {}
    for path in (ROOT / SRC / "machines").rglob("*.py"):
        for node in ast.parse(path.read_text()).body:
            if isinstance(node, ast.FunctionDef):
                where = f"{path.relative_to(ROOT)}:{node.lineno}"
                defs[node.name] = where
                summary = (ast.get_docstring(node) or "").split("\n\n")[0]
                haystack = set(re.findall(r"[a-z]+", f"{node.name} {summary}".lower()))
                if haystack.issuperset(wanted):
                    hits.append(f"def {node.name} {where}")
    readers: dict[str, list[str]] = defaultdict(list)
    for chain in json.loads((ROOT / BASELINE).read_text()).values():
        for variant in chain["results"].values():
            for text, winner in variant.items():
                if phrase in text.lower() and winner in defs:
                    readers[winner].append(text)
    read = [
        f"reader {name} {defs[name]} reads {min(texts, key=len)[:70]!r}"
        for name, texts in sorted(readers.items(), key=lambda r: min(map(len, r[1])))
    ]
    defs_hits = [h for h in hits if h.startswith("def ")]
    ordered = [h for h in hits if not h.startswith("def ")] + read[:8] + defs_hits
    for line in ordered[:15]:
        report.say(line)
    report.note("\n".join(["all:", *hits, *read]))
    if not ordered:
        report.say(f"nothing matches {words!r}")
    return report.finish(not ordered)


def deck_names(text: str) -> list[str]:
    """Card names of a name list or a deck list ("4 Name", "Sideboard", comments)."""
    names = []
    for line in text.splitlines():
        line = re.sub(r"^(SB:\s*)?\d+x?\s+", "", line.split("#")[0].strip())
        line = re.sub(r"\s+\([A-Z0-9]+\)\s+\S+$", "", line)
        if line and line.lower().rstrip(":") not in ("sideboard", "deck", "mainboard", "companion"):
            names.append(line)
    return list(dict.fromkeys(names))


def load_cards(source: str, report: Report) -> list:
    """Cards of a list file or a set code; missing ones are fetched, not added to the pool."""
    model = importlib.import_module("magic_cards_model.models").Card
    if Path(source).is_file():
        names = deck_names(Path(source).read_text())
        cards = [_pool()[n] for n in names if n in _pool()]
        missing = [n for n in names if n not in _pool()]
        for start in range(0, len(missing), 75):
            batch = [{"name": n.split(" //")[0]} for n in missing[start : start + 75]]
            found = scryfall("/cards/collection", {"identifiers": batch})
            cards += [model.model_validate(d) for d in found["data"]]
            for unknown in found.get("not_found", []):
                report.say(f"unknown card: {unknown.get('name')}")
        return cards
    query = urllib.parse.quote(f"set:{source} -type:basic")
    path, cards = f"/cards/search?q={query}", []
    while path:
        page = scryfall(path)
        cards += [model.model_validate(d) for d in page["data"]]
        path = page.get("next_page", "").removeprefix("https://api.scryfall.com")
    return cards


def judge(card) -> tuple[str, list[tuple[str, str, str]]]:
    from magic_cards_model.support import card_support

    try:
        clauses = card_support(card).clauses
    except Exception as error:  # one broken card must not lose the whole set
        return card.name, [("error", "keyword", f"crash: {type(error).__name__}")]
    return card.name, [(c.status, c.kind, c.text) for c in clauses]


def cmd_set(report: Report, source: str) -> int:
    support = importlib.import_module("magic_cards_model.support")
    registries = importlib.import_module("magic_cards_model.machines.effects.registries")
    cards = load_cards(source, report)
    with ProcessPoolExecutor(WORKERS, mp_context=get_context("fork")) as executor:
        judged = list(executor.map(judge, cards, chunksize=4))

    def readable(name: str, sentence: str) -> bool:
        effect = registries.effect_for(name, sentence.capitalize() + ".")
        return effect is not None and not support._is_sentinel_effect(effect)

    groups = group_cards(judged, set(op_names()), readable)
    order = sorted(groups, key=lambda g: (g != "handled", -len(groups[g]), g))
    report.say(f"{len(judged)} cards: {len(groups.get('handled', []))} handled")
    for label in order:
        names = sorted(groups[label])
        report.note(f"{label}: {'; '.join(names)}")
        if label != "handled":
            more = f" (+{len(names) - 4})" if len(names) > 4 else ""
            report.lines.append(f"{label} ({len(names)}): {'; '.join(names[:4])}{more}")
    return report.finish(False)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="card.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="command", required=True)
    check = sub.add_parser(
        "check", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    check.add_argument("cards", nargs="*")
    check.add_argument("--base", default="origin/main")
    check.add_argument("--cap", type=int, default=12, help="scenario files (default 12)")
    check.add_argument("--allow-core", action="store_true")
    check.add_argument(
        "--budget",
        type=int,
        default=DIFF_SECONDS,
        help=f"diff check: seconds after which nothing more is started (default {DIFF_SECONDS})",
    )
    sub.add_parser("new").add_argument("cards", nargs="+")
    sub.add_parser("find").add_argument("words")
    sub.add_parser("set").add_argument("source", help="set code, name list or deck list")
    args = ap.parse_args(argv)
    if args.command == "set" and Path(args.source).is_file():
        args.source = str(Path(args.source).resolve())
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    report = Report(args.command)
    # A refused clause file is reported on its card's own line, not as a warning.
    logging.getLogger("magic_cards_model.clauses").setLevel(logging.ERROR)
    try:
        if args.command == "new":
            return cmd_new(report, args.cards)
        if args.command == "find":
            return cmd_find(report, args.words)
        if args.command == "set":
            return cmd_set(report, args.source)
        if args.cards:
            return check_cards(report, args.cards, args.cap)
        allow = args.allow_core or os.environ.get("CARD_CHECK_ALLOW_CORE") == "1"
        return check_diff(report, args.base, args.cap, allow, args.budget)
    except Exception as error:
        report.note(importlib.import_module("traceback").format_exc())
        report.say(f"card.py could not finish: {type(error).__name__}: {error}")
        return report.finish(True)


if __name__ == "__main__":
    raise SystemExit(main())
