#!/usr/bin/env python
"""Which listed cards work, and which of them a game test really depends on (docs/card-audit.md).

    mise run card:audit -- "Lightning Bolt" "Arbor Elf"
    mise run card:audit -- --shard 0/4        # the committed list, docs/card_audit/listed.txt

A: works, and some scenario test fails when any one of its abilities is disabled
   (a card with no ability: some scenario test plays with it).
B: works, but some ability has no such test.
C: something is wrong or unread.
D: no stored printing.

Exits 1 when a card of docs/card_audit/a-baseline.txt is no longer A.
"""

import argparse
import json
import multiprocessing as mp
import os
import re
import signal
import sys
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.card_abilities import REMINDER, copy, faces, mutate, units  # noqa: E402

DOCS = ROOT / "docs/card_audit"
LISTED, BASELINE = DOCS / "listed.txt", DOCS / "a-baseline.txt"
#: Scenario files tried per card, densest first. A baseline card gets all of them, so that new
#: test files cannot push its killing test out of reach.
FILE_CAP = 24
FORK = mp.get_context("fork")


# ------------------------------------------------------------------- child processes --


def patch_pool(data: dict) -> str:
    """Give both pools this printing under its names."""
    from tests.cards import pool

    from magic_cards_model.data.printing_pool import printing_pool
    from magic_cards_model.models import Card

    card = Card.model_validate(data)
    for table in (pool(), printing_pool()):
        table[card.name] = table[card.name.split("//")[0].strip()] = card
    return card.name


def in_child(function, *args, seconds: int):
    """Run in a fork of this clean process, so no cache or module survives."""
    here, there = FORK.Pipe(duplex=False)

    def body() -> None:
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        null = os.open(os.devnull, os.O_WRONLY)
        os.dup2(null, 1), os.dup2(null, 2)
        try:
            there.send(("ok", function(*args)))
        except BaseException as error:  # noqa: BLE001 - reported as data
            there.send(("error", f"{type(error).__name__}: {error}"[:300]))
        there.close()
        os._exit(0)

    process = FORK.Process(target=body)
    process.start()
    there.close()
    answer = ("timeout", None)
    try:
        if here.poll(seconds):
            answer = here.recv()
    except EOFError:
        answer = ("error", "the child died")
    if process.is_alive():
        process.kill()
    process.join()
    return answer


class Watch:
    """A pytest plugin: which tests load the card, and which of them play a game: change its
    state after building it."""

    def __init__(self, names: set[str], only: set[str] | None) -> None:
        self.names, self.only, self.now = names, only, None
        self.touched, self.passed, self.played, self.failed = set(), set(), set(), []

    def pytest_collection_modifyitems(self, items) -> None:
        if self.only is not None:
            items[:] = [i for i in items if i.nodeid in self.only]

    def pytest_configure(self, config) -> None:
        import tests.cards as cards
        from tests.scenarios import harness

        watch = self

        class Watched(dict):
            def __getitem__(self, key):
                if key in watch.names and watch.now:
                    watch.touched.add(watch.now)
                return dict.__getitem__(self, key)

        original, watched = cards.pool, Watched(cards.pool())
        cards.pool = lambda: watched
        cards.pool.cache_clear = original.cache_clear
        end = harness.end_recording

        def ended():
            games, dumps = end()
            if any(g.model_dump(mode="json") != d for g, d in zip(games, dumps, strict=True)):
                watch.played.add(watch.now)
            return games, dumps

        harness.end_recording = ended

    def pytest_runtest_setup(self, item) -> None:
        self.now = item.nodeid

    def pytest_runtest_logreport(self, report) -> None:
        if report.failed:
            self.failed.append(report.nodeid)
        elif report.when == "call" and report.passed and not hasattr(report, "wasxfail"):
            self.passed.add(report.nodeid)


def run_tests(
    data: dict, targets: list[str], only: set[str] | None = None, first: bool = False
) -> dict:
    import pytest

    name = patch_pool(data)
    watch = Watch({name, name.split(" //")[0]}, only)
    args = ["-q", "-p", "no:cacheprovider", "-p", "no:xdist", *targets]
    pytest.main(["-x", *args] if first else args, plugins=[watch])
    return vars(watch) | {"now": None, "names": None}


def sweep_cases(data: dict) -> list[str]:
    """The behavioural sweep's verdict on each handled ability of the card: what fails."""
    import scripts.card as tool
    from tests.cards import pool

    from magic_cards_model.support import in_target_formats

    name = patch_pool(data)
    os.environ["MCM_SWEEP_CARDS"] = name
    import tests.test_behavioural_sweep as sweep

    if not in_target_formats(pool()[name]):
        return []
    bad = []
    for family in ("triggered", "activated"):
        for number, text in enumerate(sweep._handled(pool()[name], family)):
            status, _ = tool.run_case((name, family, number))
            if status in ("FAIL", "DIFF", "xfail"):
                bad.append(f"sweep {status}: {text[:80]}")
    return bad


# --------------------------------------------------------------------------- one card --


def stored_printings() -> dict[str, dict]:
    """Every stored printing by name, and a two-faced one by its front name too."""
    out: dict[str, dict] = {}
    for path in sorted((ROOT / "src/magic_cards_model/data/printings").glob("*.json")):
        data = json.loads(path.read_text())
        out[data["name"]] = data
        out.setdefault(data["name"].split(" //")[0], data)
    return out


def scenario_files(name: str) -> list[str]:
    """The scenario files that quote the card: its own first, then densest first."""
    front = name.split(" //")[0]
    quoted = re.compile(rf"[\"']{re.escape(front)}(?: //[^\"']*)?[\"']")
    own = re.sub(r"\W+", "_", front.split(",")[0].lower())
    ranked = []
    for path, text in TEXTS.items():
        if hits := len(quoted.findall(text)):
            ranked.append((own not in path, -hits / (text.count("\ndef test_") + 1), path))
    return [path for *_, path in sorted(ranked)]


def dropped_mana_sentences(card, data: dict) -> list[str]:
    """A sentence after "Add ..." that left no trace in the parsed mana ability: static support
    says "handled" while the sentence is lost (River of Tears)."""
    from magic_cards_model.machines.abilities import parse_mana_abilities

    traces = ("conditional", "devotion", "expression", "among", "rider", "could", "chosen", "spend")
    traces += ("effect",)
    parsed = [a.model_dump() for a in parse_mana_abilities(card)]
    kept = any(v and any(t in k for t in traces) for a in parsed for k, v in a.items())
    lost = []
    for face in faces(data):
        for line in REMINDER.sub("", face.get("oracle_text") or "").split("\n"):
            if '"' in line or not re.search(r": Add \{?.*?\. \S", line):
                continue
            rest = line.split(": Add ", 1)[1].split(". ", 1)[1]
            if re.sub(r"(Activate|Spend) [^.]*\.", "", rest).strip() and not kept:
                lost.append(f"mana sentence not read: {rest}")
    return lost


def audit_card(name: str, data: dict | None, required: bool) -> dict:
    from magic_cards_model.models import Card
    from magic_cards_model.support import card_support, in_target_formats

    if data is None:
        return {"name": name, "class": "D", "formats": True, "why": ["no stored printing"]}
    card = Card.model_validate(data)
    row = {"name": name, "formats": in_target_formats(card)}
    why = [f"unread: {c.text[:80]}" for c in card_support(card).clauses if c.status != "handled"]
    why += dropped_mana_sentences(card, data)
    state, bad = in_child(sweep_cases, data, seconds=300)
    why += bad if state == "ok" else [f"sweep {state}: {bad}"]
    alive = units(card, data)
    used = bool(alive)  # a card with no ability needs a test that plays with it
    files = scenario_files(data["name"])
    files = files if required else files[:FILE_CAP]
    front = data["name"].split(" //")[0].lower()
    for start in range(0, len(files), 8):
        if not alive and used:
            break
        batch = files[start : start + 8]
        state, base = in_child(run_tests, data, batch, seconds=300)
        if state != "ok":
            why.append(f"tests {state}: {batch[0]}")
            continue
        why += [f"test fails: {n}" for n in base["failed"] if n in base["touched"]]
        # A module constant loads the card at import: a test naming it counts too. Only a test
        # that plays a game counts, not one that reads the text.
        usable = {
            n for n in base["passed"] & base["played"] if n in base["touched"] or front in n.lower()
        }
        used = used or bool(usable & base["touched"])
        if not alive or not usable:
            continue
        # The control: a test that fails on the unchanged card under a new id proves nothing.
        state, control = in_child(run_tests, copy(data), batch, usable, seconds=300)
        usable &= control["passed"] if state == "ok" else set()
        for unit in list(alive) if usable else []:
            mutant = mutate(data, unit)
            state, result = in_child(run_tests, mutant, batch, usable, True, seconds=300)
            if state == "ok" and result["failed"]:
                alive.remove(unit)
    if why:
        return row | {"class": "C", "why": why[:5]}
    missing = [f"no test needs: {u['text'][:80]}" for u in alive]
    if not used:
        missing = ["no ability, and no game test plays with it"]
    return row | {"class": "B" if missing else "A", "why": missing}


def guarded(job: tuple) -> dict:
    try:
        return audit_card(*job)
    except Exception:  # noqa: BLE001 - one card must not end the run
        return {
            "name": job[0],
            "class": "C",
            "formats": True,
            "why": [traceback.format_exc()[-600:]],
        }


def judge(rows: list[dict], baseline: set[str]) -> tuple[str, bool]:
    """The markdown report, and whether a baseline card fell back. A card legal in no target
    format is reported only."""
    required = [r for r in rows if r["formats"]]
    fallen = [r["name"] for r in required if r["name"] in baseline and r["class"] != "A"]
    gained = [r["name"] for r in required if r["name"] not in baseline and r["class"] == "A"]
    counts = {c: sum(r["class"] == c for r in rows) for c in "ABCD"}
    out = [
        f"### Card audit: {len(rows)} cards, " + ", ".join(f"{c} {n}" for c, n in counts.items())
    ]
    if fallen:
        out.append(f"**Fell back from A ({len(fallen)}):** " + "; ".join(sorted(fallen)))
    if gained:
        out.append(f"Now A, not in the baseline ({len(gained)}): " + "; ".join(sorted(gained)))
    for row in sorted(rows, key=lambda r: (r["class"], r["name"])):
        if row["class"] != "A":
            note = "" if row["formats"] else " (older formats only)"
            out.append(f"- {row['class']} {row['name']}{note}: " + " / ".join(row["why"])[:300])
    return "\n".join(out) + "\n", bool(fallen)


def main(argv: list[str] | None = None) -> int:
    global TEXTS
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("names", nargs="*", help="card names; the committed list when none")
    parser.add_argument("--list", type=Path, default=LISTED, help="a name list or deck list")
    parser.add_argument("--baseline", type=Path, default=BASELINE)
    parser.add_argument("--shard", default="0/1", help="INDEX/COUNT, INDEX from 0")
    parser.add_argument("--workers", type=int, default=min(4, os.cpu_count() or 1))
    parser.add_argument("--summary", type=Path, help="append the report to this file too")
    parser.add_argument("--write-baseline", action="store_true", help="add the A cards to it")
    args = parser.parse_args(argv)

    os.environ.setdefault("MTG_SCENARIO_REPLAY", "0")  # the replay half proves nothing here
    os.environ.setdefault("MCM_SWEEP_CARDS", "-")
    os.chdir(ROOT)
    from scripts.card import deck_names

    index, count = map(int, args.shard.split("/"))
    names = (args.names or deck_names(args.list.read_text()))[index::count]
    baseline = set(deck_names(args.baseline.read_text())) if args.baseline.exists() else set()
    stored = stored_printings()
    TEXTS = {
        str(p.relative_to(ROOT)): p.read_text()
        for p in (ROOT / "tests/scenarios").rglob("test_*.py")
    }
    import pytest  # noqa: F401
    from tests.cards import pool

    import magic_cards_model.support  # noqa: F401 - warm before the forks, and first
    from magic_cards_model.data.printing_pool import printing_pool

    pool(), printing_pool()
    jobs = [(n, stored.get(n) or stored.get(n.split(" //")[0]), n in baseline) for n in names]
    rows = []
    with ProcessPoolExecutor(args.workers, mp_context=FORK) as executor:
        for future in as_completed([executor.submit(guarded, job) for job in jobs]):
            rows.append(future.result())
            print(f"{len(rows)}/{len(jobs)} {rows[-1]['class']} {rows[-1]['name']}", flush=True)
    report, red = judge(rows, baseline)
    print(report)
    if args.summary:
        with args.summary.open("a") as sink:
            sink.write(report)
    if args.write_baseline:
        gained = {r["name"] for r in rows if r["class"] == "A" and r["formats"]}
        args.baseline.write_text("".join(f"{n}\n" for n in sorted(baseline | gained)))
    return int(red)


if __name__ == "__main__":
    sys.exit(main())
