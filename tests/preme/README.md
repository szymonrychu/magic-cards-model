# PREME Oracle scenarios

Rules scenarios written without sight of this engine, from
[PASDSALT/preme-oracle](https://github.com/PASDSALT/preme-oracle) at commit
`2a89e3a453801dfc11b901c2b2c34076a462cb1c` (MIT, `LICENSE` beside this file).

- `scenarios/`: 60 core and 40 interactions scenarios. The scenarios are unchanged; the file
  headers and the remaining scenarios were dropped. Files in name order, the first scenario of each
  file; interactions has 35 files, so its first five give a second.
- `cards.json`: Scryfall printings those scenarios need and the engine's pool lacks. Kept apart so
  that they do not join the pool's sweep and goldens.
- `adapter.py`: plays a scenario. What it cannot translate is a skip with a reason, never a pass.
  An `illegal` move is tried on a decoded copy, so a refusal that leaves damage behind goes unseen.
- `passes.json`: the scenarios that pass. `tests/test_preme.py` blocks only when one of them stops
  passing. After a fix, add the new passes: `uv run python -m tests.preme.adapter`.

## Failures, classified by hand

| Scenario | Cause | Why |
|---|---|---|
| `joraga-invocation-*` (both) | engine | Joraga Invocation has no effect: no +3/+3, no "must be blocked" |
| `vizier-any-type-does-not-override-*` | engine | Giada, Font of Hope gives a changeling (every type, so an Angel) no counter; an Angel gets one |
| `bolt-bend-on-variable-target-*` | engine | Biogenic Upgrade puts no counters on its targets |
