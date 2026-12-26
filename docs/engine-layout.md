# Engine layout and where a parser goes

The seven big modules are packages since the 2026-10 module split
(`docs/engine-module-split-design.md`); each old import path still works
through the package `__init__`, but new code goes in the family file.

**Register in your family, never edit `dispatch.py` unless adding a guard.**
An effect parser lives in the family module owning the first mechanic word of
its name and joins a dispatch ladder with `@ABILITY_TEXT.rung("<segment>")`
(or `SPELL_TEXT`, `MIXED_CLAUSE`, `MIXED_CLAUSES`; `machines/effects/_chains.py`).
Order inside a segment is family order, then source order, then explicit
`before=`/`after=` edges; `tests/test_dispatch_order.py` fails on two rungs
that both match a corpus text with no edge ordering them, so add the edge in
your `rung(...)` call. `dispatch.py` holds the ladders, the generic clause
readers and the `_unreadable_*` refusal guards - only a new guard goes there.

| Mechanic (first word of the parser's name) | Module |
|---|---|
| exile, destroy, sacrifice, regenerate, counter target spell | `machines/effects/removal.py` |
| return, reanimate, blink/flicker | `machines/effects/returns.py` |
| look, reveal, mill, surveil, scry, explore, manifest, shuffle, cascade, impulse | `machines/effects/library.py` |
| gain/lose (abilities), becomes, gets, tap/untap, attach, goad, grant, transform, protection, phase, monarch | `machines/effects/continuous.py` |
| +1/+1 and other counters, proliferate, adapt, bolster, loyalty | `machines/effects/counters.py` |
| token, create, amass, investigate, populate, incubate | `machines/effects/tokens.py` |
| damage, deals, prevent, fight | `machines/effects/damage.py` |
| draw, discard, loot, wheel (and the weak word "hand") | `machines/effects/draw_discard.py` |
| search, tutor, "outside the game" | `machines/effects/search.py` |
| gain/lose life, drain | `machines/effects/life.py` |
| copy, exchange, gain control | `machines/effects/control_copy.py` |
| choose, mode, vote, gift, may/unless/if/instead/delayed/reflexive branches | `machines/effects/modal.py` |
| add mana | `machines/effects/mana.py` |
| counts: X, equal to, for each, devotion, converge, half, total | `machines/effects/amounts.py` |
| splitters, normalisers, referents/antecedents | `machines/effects/text.py` |
| `_merge_*` two-clause pair parsers | `machines/effects/merges.py` |
| helpers used by 4+ families, the notice classes | `machines/effects/_common.py` |
| `EFFECTS`/`TRIGGER_EFFECTS`/`ACTIVATED_EFFECTS`, `effect_for` and friends | `machines/effects/registries.py` |

The exact word lists are the `[[rules]]` of
`scripts/split/manifest/effects.toml`. The other packages:

| Package | Module: what goes there |
|---|---|
| `machines/layers/` | `model.py`: persisted classes and the Count/Selector/Modification/Condition unions with their constructors; `parse.py`: static-ability readers; `apply.py`: layer application (`compute_board`); `registry.py`: `LAYER_EFFECTS`, `static_effects`, `effects_for` |
| `machines/replacement/` | `model.py`: replacement data and its application; `parse.py`: replacement readers; `enters.py`: "enters the battlefield" replacements |
| `machines/triggers/` | `events.py`: `GameEvent`, `AbilityOnStack`, event records; `conditions.py`: trigger-condition matching and intervening-if; `collect.py`: which abilities trigger, are granted or activated |
| `machines/casting/` | `casting.py`: the `Casting` machine and casting-time refusals; `permissions.py`: where else a card may be cast or played from; `options.py`: optional, alternative and keyword costs |
| `machines/cost/` | `components.py`: the cost model; `payment.py`: `CostPayment`, mana sources, spend restrictions, auto-tap; `text.py`: reading cost phrases |
| `models/game/` | `class Game` and every field stay in `__init__.py` (a new field goes there); methods live in mixins `_zones`, `_activation`, `_stack_priority`, `_costs_mana`, `_casting`, `_turn_sba`, `_continuous`, `_conditions`, `_damage_life`, `_combat`, `_triggers_decisions`; other module-level classes in `records.py` |

A name from a sibling module is imported at the bottom of the importing
module, after every definition, as the generated files do: an import at the
top can close an import-time cycle between siblings.

## Changing a reader

The PR is labelled `reader` and carries what the change moves: the rung's ordering edges,
`mise run dispatch:fingerprint`, `mise run golden:update` (review the diff, never hand-edit),
a row in `docs/engine-coverage.md`, and a `Game.CURRENT_SCHEMA_VERSION` bump when a persisted
shape or stored behaviour changes. Failing closed with a notice beats a hardcode.
