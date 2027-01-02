# PREME Oracle scenarios

Rules scenarios written without sight of this engine, from
[PASDSALT/preme-oracle](https://github.com/PASDSALT/preme-oracle) at commit
`2a89e3a453801dfc11b901c2b2c34076a462cb1c` (MIT, `LICENSE` beside this file).

- `scenarios/`: 60 core and 40 interactions scenarios, the set CI plays. The scenarios are
  unchanged; the file headers and the remaining scenarios were dropped. Files in name order, the
  first scenario of each file; interactions has 35 files, so its first five give a second.
- `cards.json`: Scryfall printings those scenarios need and the engine's pool lacks. Kept apart so
  that they do not join the pool's sweep and goldens.
- `adapter.py`, `choices.py`, `errors.py`: play a scenario. What they cannot translate is a skip
  with a reason, never a pass. An answer nobody asked for and a question nobody answered are not a
  pass either. An `illegal` move is tried on a decoded copy, so a refusal that leaves damage behind
  goes unseen.
- `passes.json`: the scenarios that pass. `tests/test_preme.py` blocks only when one of them stops
  passing, and holds the cases the adapter must not pass. After a fix, add the new passes:
  `uv run python -m tests.preme.adapter`.
- `full.py`: runs the whole upstream set (below).
- `full-run.md`, `full-run-failures.tsv`: the result of the last such run, causes assigned by hand,
  mostly by symptom.

## Failures of the 100, classified by hand

| The first 100 | Passed | Failed | Skipped |
|---|---|---|---|
| Before the adapter was widened (T-3031) | 37 | 4 | 59 |
| Now | 63 | 24 | 13 |

All 24 failures are engine bugs; none of the 100 scenarios was found to be wrong.

| Scenario | What the engine does | CR |
|---|---|---|
| `off-stack-characteristics-*` | Micromancer searches for nothing | 608.2c |
| `put-into-hand-from-library-*` | Squad Rallier puts no card into the hand | 608.2c |
| `permanent-cards-include-*` | Genesis Wave puts nothing onto the battlefield | 608.2c |
| `changeling-has-every-creature-type-*` | Death Baron gives a changeling nothing | 702.73a |
| `choice-made-on-resolution-*` | Fleetfoot Panther returns nothing | 608.2c |
| `dash-pays-dash-cost-*` | cannot build the cost `Tap this permanent` | 602.1a |
| `damage-vs-direct-life-loss-*` | Bloodthirsty Conqueror gains no life | 608.2c |
| `undying-malice-*` | the trigger Undying Malice grants never fires | 611.2a |
| `bolt-bend-on-variable-target-*` | Biogenic Upgrade puts no counters | 608.2c |
| `biogenic-upgrade-doubling-season-*` | Biogenic Upgrade does not distribute or double | 608.2c |
| `vorinclex-doubles-*` | lets Doubling Season apply to a loyalty cost | 614.16, 606.4 |
| `foretell-special-action-*` | foretells a card in the graveyard | 702.143a |
| `witness-protection-keeps-crewed-vehicle-*` | the Vehicle loses what its attachments grant | 613.7 |
| `angelic-destiny-and-leyline-axe-*` | no priority after state-based actions in cleanup | 514.3a |
| `giant-cindermaw-*` | a life-gain trigger fires although the gain cannot happen | 119.7, 119.9 |
| `joraga-invocation-*` (two) | no +3/+3, no "must be blocked" | 608.2c, 509.1c |
| `overrun-locks-in-*` | Heroic Reinforcements' second sentence is lost | 608.2c, 611.2c |
| `time-stop-during-end-step-*` | Charming Prince's third mode exiles nothing | 608.2c |
| `stop-cold-*` | turns face up a creature that lost all abilities | 702.37e |
| `vizier-any-type-does-not-override-*` | Giada gives a changeling (so an Angel) no counter | 702.73a, 614.12 |
| `changeling-cross-zone-*` | Wildborn Preserver triggers for a changeling (so a Human) | 702.73a |
| `bolt-bend-redirecting-*` | ward does not trigger for the new target | 702.21a, 115.7 |
| `aurelia-reanimated-*` | the reanimated, new object does not trigger | 400.7 |

## The full set

Upstream holds 16,733 scenarios and is not copied here. Fetch it at the commit above and Scryfall's
"Oracle Cards" bulk file, then run shards side by side, no more than there are free cores:

```sh
for i in 0 1 2 3; do
  uv run python -m tests.preme.full run --scenarios preme-oracle/scenarios \
    --cards oracle-cards.json.gz --shard $i/4 --out full-$i.jsonl &
done; wait
uv run python -m tests.preme.full report full-*.jsonl --verdicts failures.tsv
```

A scenario with a card the engine does not fully support (`card_support`) is left out and counted.
The run is not part of the test suite: it needs about 6,700 CPU seconds.
