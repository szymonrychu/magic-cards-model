"""PREME Oracle scenarios, one report per folder (tests/preme/README.md).

Only a former pass that stops passing blocks. A failure or a skip is reported.
"""

import json
import os
from collections import Counter

import pytest

from tests.preme import full
from tests.preme.adapter import HERE, play, verdicts

PASSES = json.loads((HERE / "passes.json").read_text())


@pytest.mark.parametrize("folder", sorted(PASSES))
def test_a_former_pass_still_passes(folder):
    found = verdicts(folder)
    counts = Counter(verdict.split(":")[0] for verdict in found.values())
    lines = [f"### PREME {folder}: " + ", ".join(f"{n} {k}" for k, n in sorted(counts.items()))]
    lines += ["", *(f"- `{k}`: {v}" for k, v in found.items() if v != "pass"), ""]
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a") as out:
            out.write("\n".join(lines) + "\n")

    lost = {name: found.get(name, "gone") for name in PASSES[folder] if found.get(name) != "pass"}
    assert not lost, "\n".join(f"{name}: {verdict}" for name, verdict in lost.items())


CUB = {"alice": {"battlefield": [{"cub": "Bear Cub"}]}}
POOL = {"alice": {"hand": [{"pool": "Breeding Pool"}]}}
PAY = {"alice": {"pay_cost": True}}
BOB = {"battlefield": [{"bear": "Grizzly Bears"}]}
SPLINTERS = {"hand": [{"splinters": "Bone Splinters"}]}
#: Bone Splinters eats a creature: the step names none.
CAST = {"illegal": {"cast": {"card": "splinters", "targets": ["bear"]}}}
FED = {
    "alice": SPLINTERS | {"battlefield": [{"cub": "Bear Cub"}, {"swamp": "Swamp"}]},
    "bob": BOB,
}
UNFED = {"alice": SPLINTERS | {"battlefield": [{"swamp": "Swamp"}]}, "bob": BOB}
#: Dal R'El eats a land, and there are exactly enough of them to pay its {3} too.
DAL = {
    "alice": {"battlefield": [{"dal": "Dal R'El, Augment Orphan"}, {"card": "Forest", "count": 3}]}
}
#: The creature that could pay has no label.
NAMELESS = {
    "alice": SPLINTERS | {"battlefield": ["Bear Cub", {"swamp": "Swamp"}]},
    "bob": BOB,
}
#: Grab the Prize eats a card in hand.
PRIZE = {
    "alice": {
        "hand": [{"prize": "Grab the Prize"}, {"plains": "Plains"}],
        "battlefield": [{"card": "Mountain", "count": 2}],
    }
}
COPTER = {"alice": {"battlefield": [{"copter": "Smuggler's Copter"}, {"cub": "Bear Cub"}]}}


@pytest.mark.parametrize(
    "setup, step, verdict",
    [
        (CUB, {"expect": {"cub": {"power": 2}}}, "pass"),
        (CUB, {"expect": {"cub": {"power": 3}}}, "fail: step 1: Mismatch: cub.power"),
        (CUB, {"expect": {"cub": {"subtypes": {"includes": ["Elf"]}}}}, "fail: step 1: Mismatch"),
        (CUB, {"expect": {"winner": "draw"}}, "fail: step 1: Mismatch: winner"),
        (CUB, {"illegal": {"pass": "alice"}}, "fail: step 1: Mismatch: the engine accepted"),
        (FED, CAST, "fail: step 1: Mismatch: the engine accepted an illegal cast"),
        (UNFED, CAST, "pass"),
        (NAMELESS, CAST, "fail: step 1: Mismatch: the engine accepted an illegal cast"),
        (
            PRIZE,
            {"illegal": {"cast": {"card": "prize"}}},
            "fail: step 1: Mismatch: the engine accepted an illegal cast",
        ),
        (
            DAL,
            {"illegal": {"activate": {"card": "dal", "line": 2}}},
            "fail: step 1: Mismatch: the engine accepted an illegal activate",
        ),
        (
            COPTER,
            {"illegal": {"activate": {"card": "copter", "line": 3}}},
            "skip: illegal: a cost the adapter cannot name",
        ),
        (CUB, {"expect": {"cub": {"visible_to": []}}}, "skip: expect.object: visible_to"),
        (CUB, {"pass": "alice", "choices": {"alice": {"may": True}}}, "skip: answer to a question"),
        (POOL, {"play_land": "pool", "choices": PAY}, "pass"),
        (POOL, {"play_land": "pool"}, "fail: step 1: Unanswered"),
        (
            POOL,
            {"play_land": "pool", "choices": {"alice": PAY["alice"] | {"illegal": {"may": True}}}},
            "skip: illegal choice: may never asked",
        ),
        (
            POOL,
            {
                "play_land": "pool",
                "choices": {"alice": PAY["alice"] | {"illegal": {"pay_cost": False}}},
            },
            "fail: step 1: Mismatch: the engine accepted an illegal choice",
        ),
    ],
)
def test_the_adapter_never_passes_what_it_did_not_check(setup, step, verdict):
    assert play({"setup": setup, "steps": [step]}).startswith(verdict)


def test_a_card_the_engine_does_not_know_is_left_out():
    scenario = {"setup": {"alice": {"hand": ["No Such Card"]}}, "steps": []}
    assert full.judge(scenario, full.support_of({})) == "unsupported: no printing: No Such Card"
