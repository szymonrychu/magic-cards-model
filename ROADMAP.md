# ROADMAP

`magic-cards-model` is a stateless rules library (no image, no chart), consumed by
`magic-cards-model-api` as a dependency. What it owes consumers is in `CLAUDE.md`.

## Now

- New cards go through `docs/adding-cards.md`: readers first, clause files as the fallback.
- Coverage: `docs/card_coverage/plan.md` (written nightly). Rules detail:
  `docs/engine-coverage.md`.

## Next

- Deck refresh: the unread cards of current Modern lists, packed by missing op.
- Review the clause design after that wave: stop if over 30% of ops serve a single file.

## Later

- Draft and audit clause files from a pinned Oracle IR, offline.
- Parametrised clause keys.
- Slim the parser modules; retire `scripts/split` and its tests.
- Test suite diet.
