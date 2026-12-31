# Project memory

Short on purpose: one dated line per decision that still matters. Longer notes go in `memory/`.
The log up to 2026-12 is `docs/archive/MEMORY-2026-12.md` (also in any-rag:
`research/magic-systems-migration/magic-cards-model-memory-archive.md`); search it, do not read it.

- 2026-08-28 Rules gaps are fixed in the engine, never papered over in the API or frontend (`memory/engine-fixes-in-engine-only.md`).
- 2026-08-30 Commit early; never discard or overwrite uncommitted work with a checkout or stash (`memory/no-commits-git-checkout-destroys-work.md`).
- 2026-09-07 A change to a persisted shape, or to what stored data does, bumps `Game.CURRENT_SCHEMA_VERSION` (`memory/game-schema-version-fail-closed.md`).
- 2026-09 A lookup that defaults hides defects: fail closed and notice on a miss (`memory/silent-default-dispatch-tables.md`).
- 2026-09 Reproduce a subagent's or reviewer's claim against the engine before acting on it (`memory/verify-agent-findings-against-the-engine.md`).
- 2026-09 After an engine fix, restart the running API server: it caches code at boot (`memory/restart-api-server-after-fixes.md`).
- 2026-10-12 Golden numbers follow the order of a card's handled clauses: reading one more clause can renumber its goldens.
- 2026-10-14 `card_support` on the Scryfall bulk and on the printings pool can disagree on keywords (Beacon Bolt, Whispering Madness): check both.
- 2026-12-26 S-252: an unread clause may be a clause file keyed by its text (`docs/adding-cards.md`).
- 2026-12-26 S-252: PRs run lint plus a selection; full suite, sweep and generated files are nightly. A red nightly is fixed first.
- 2026-12-30 The sweep casts every instant and sorcery, every mode (modes announced together also each alone); a spell it cannot resolve has a row (`reason`, exact `failure`) in `tests/spell_sweep_gaps.json`.
- 2026-12-31 `CardState.model_copy(update={"controller": ...})` does nothing (`controller` is a property): update `stored_controller`.
- 2026-12-30 "target X if <stat> ..." restricts no target: `targeting._IF_STAT_CONDITION` cuts it and the resolving reader checks it; only "with ..." restricts.
- 2026-12-30 Sweep goldens: choices among printings order by `tests/filler_pool.txt` first (`_new_to_pool`; `preferred=` before `support`'s probe caps), so a new card is picked only where the pool has too few matches; the pinned land probe is `_LAND_PROBE`.
- 2026-12-31 A trailing "if its <stat> <bound>" takes any bound `_extract_comparison` counts plus "the revealed card's power" (`targeting.read_stat_condition`); a capitalized "<X>'s power" bound means the source, so "the revealed/sacrificed ..." is excluded there.
