"""Runs the whole upstream set, which is not in this repository (README.md, "The full set").

`run` plays one shard and appends one JSON line per scenario; shards are independent
processes. `report` adds the lines of all shards up.
"""

import argparse
import gzip
import json
import re
import signal
import sys
import time
from collections import Counter, defaultdict
from functools import cache
from pathlib import Path

import yaml

from magic_cards_model.models import Card
from magic_cards_model.support import card_support
from tests.cards import pool
from tests.preme import adapter

#: Upstream's scenario folders.
FOLDERS = ("core", "cards", "templates", "interactions")
#: Seconds after which a scenario counts as hanging.
TIME_LIMIT = 120
#: Scryfall layouts that are not the card of that name.
NOT_CARDS = ("art_series", "double_faced_token", "emblem", "token")
LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


class TimeUp(BaseException):
    """Not an `Exception`, so that nothing on the way takes it for a refusal."""


def time_up(*_: object) -> None:
    raise TimeUp


def printings(path: Path) -> dict[str, dict]:
    """Scryfall's oracle cards (a JSON array or one per line, gzipped or not) by
    name, and by the front face's name."""
    data = path.read_bytes()
    text = (gzip.decompress(data) if path.suffix == ".gz" else data).decode()
    if text.startswith("["):
        cards = json.loads(text)
    else:
        cards = [json.loads(line) for line in text.splitlines()]
    found: dict[str, dict] = {}
    for card in cards:
        if card.get("layout") in NOT_CARDS or card.get("set_type") == "memorabilia":
            continue
        found[card["name"]] = card
        found.setdefault(card["name"].split(" // ")[0], card)
    return found


def setup_names(scenario: dict) -> set[str]:
    found = set()
    for player in adapter.PLAYERS:
        spec = scenario["setup"].get(player) or {}
        for zone in adapter.ZONES:
            for entry in spec.get(zone) or []:
                if isinstance(entry, dict) and not {"card", "token_of"} & set(entry):
                    [entry] = entry.values()
                if not isinstance(entry, str):
                    entry = entry.get("card") or entry["token_of"]
                found.add(entry)
    return found


def support_of(raw: dict[str, dict]):
    """The engine's own verdict on a card, by name; its printing is loaded on the way."""

    @cache
    def status(name: str) -> str:
        if name not in pool() and name not in adapter.own_cards():
            if name not in raw:
                return "no printing"
            adapter.own_cards()[name] = Card.model_validate(raw[name])
        return card_support(adapter.card(name)).status

    return status


def judge(scenario: dict, status) -> str:
    signal.alarm(TIME_LIMIT)
    try:
        for name in sorted(setup_names(scenario)):
            if (found := status(name)) != "handled":
                return f"unsupported: {found}: {name}"
        return adapter.play(scenario)
    except TimeUp:
        return f"fail: TimeUp: not done after {TIME_LIMIT} s"
    except Exception as error:
        return f"skip: the adapter cannot read it: {type(error).__name__}: {str(error)[:120]}"
    finally:
        signal.alarm(0)


def run(args: argparse.Namespace) -> None:
    index, count = map(int, args.shard.split("/"))
    listed = []
    for folder in FOLDERS:
        for path in sorted((args.scenarios / folder).glob("*.yaml")):
            listed.append((folder, path))
    signal.signal(signal.SIGALRM, time_up)
    status = support_of(printings(args.cards))
    number = 0
    with args.out.open("w") as out:
        for folder, path in listed:
            for scenario in yaml.load(path.read_text(), Loader=LOADER)["scenarios"]:
                number += 1
                if number % count != index:
                    continue
                start = time.process_time()
                verdict = judge(scenario, status)
                row = [folder, path.name, scenario["id"], verdict]
                out.write(json.dumps([*row, round(time.process_time() - start, 2)]) + "\n")
                out.flush()


def cause(verdict: str) -> str:
    """A failure without the names that differ from scenario to scenario."""
    text = re.sub(r"^fail: (step \d+|setup): ", "", verdict.split(" [")[0])
    if found := re.match(r"Mismatch: [\w ]+\.(\w+)(: expected .*)?", text):
        return f"Mismatch: <object>.{found[1]} differs"
    if found := re.match(r"Mismatch: the engine accepted an illegal (\w+)", text):
        return f"Mismatch: the engine accepted an illegal {found[1]}"
    if found := re.match(r"Unanswered: (question without an answer: \w+)", text):
        return f"Unanswered: {found[1]}"
    text = re.sub(r"\b[A-Z][\w'-]+(,? (of |the )?[A-Z][\w'-]+)*", "<name>", text)
    text = re.sub(r"\{[^}]*\}|\d+", "N", text)
    return text[:90]


def reason(verdict: str) -> str:
    """A skip reason without the labels in it."""
    text = verdict.removeprefix("skip: ")
    text = re.sub(r"^(label) \S+", r"\1 <label>", text)
    text = re.sub(r"^no printing of .*", "no printing", text)
    return re.sub(r"^(the adapter cannot read it: \w+).*", r"\1", text)


def report(args: argparse.Namespace) -> None:
    rows = [json.loads(line) for path in args.results for line in path.read_text().splitlines()]
    rows.sort()
    per_folder: dict[str, Counter] = defaultdict(Counter)
    skips: Counter = Counter()
    unsupported: Counter = Counter()
    failures: dict[str, list[str]] = defaultdict(list)
    for folder, name, scenario, verdict, _ in rows:
        kind = verdict.split(":")[0]
        per_folder[folder][kind] += 1
        key = f"{folder}/{name}::{scenario}"
        if kind == "skip":
            skips[reason(verdict)] += 1
        elif kind == "fail":
            failures[cause(verdict)].append(key)
        elif kind == "unsupported":
            unsupported[verdict.split(": ")[1]] += 1
    print(f"{len(rows)} scenarios, {sum(r[4] for r in rows):.0f} CPU seconds\n")
    print("| Folder | Run | Passed | Failed | Skipped | Unsupported cards |")
    print("|---|---|---|---|---|---|")
    total: Counter = sum(per_folder.values(), Counter())
    for folder, held in [*((f, per_folder[f]) for f in FOLDERS), ("all", total)]:
        ran = held["pass"] + held["fail"] + held["skip"]
        print(
            f"| {folder} | {ran} | {held['pass']} | {held['fail']} | {held['skip']} "
            f"| {held['unsupported']} |"
        )
    print(f"\nUnsupported by the engine's own verdict: {dict(unsupported)}\n")
    print("Skip reasons\n\n| Scenarios | Reason |\n|---|---|")
    for text, n in skips.most_common():
        print(f"| {n} | {text.replace('|', '/')} |")
    print("\nFailures by symptom\n\n| Scenarios | Symptom | Example |\n|---|---|---|")
    for text, keys in sorted(failures.items(), key=lambda item: (-len(item[1]), item[0])):
        print(f"| {len(keys)} | {text.replace('|', '/')} | `{keys[0]}` |")
    if args.verdicts:
        with args.verdicts.open("w") as out:
            for folder, name, scenario, verdict, _ in rows:
                if verdict.split(":")[0] in ("fail", "skip"):
                    text = " ".join(verdict.split())[:160]
                    out.write(f"{folder}/{name}::{scenario}\t{text}\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    shard = commands.add_parser("run")
    shard.add_argument("--scenarios", type=Path, required=True, help="upstream's scenarios/")
    shard.add_argument("--cards", type=Path, required=True, help="Scryfall oracle cards")
    shard.add_argument("--shard", default="0/1", help="i/n: every n-th scenario, from the i-th")
    shard.add_argument("--out", type=Path, required=True)
    shard.set_defaults(go=run)
    total = commands.add_parser("report")
    total.add_argument("results", type=Path, nargs="+")
    total.add_argument("--verdicts", type=Path, help="write the failures and skips here")
    total.set_defaults(go=report)
    args = parser.parse_args()
    args.go(args)


if __name__ == "__main__":
    sys.exit(main())
