# magic-cards-model

A **full Magic: the Gathering rules engine** on pydantic. The target is an engine that plays the
game correctly, corner cases included: a mechanic is done when its interactions are covered.

Pointers:

- Adding a card: `docs/adding-cards.md`.
- Changing the engine or a parser: `docs/engine-layout.md`; `docs/engine-coverage.md` (huge,
  search it) says what is modelled.
- Tests: `docs/scenario-tests.md`. MCP tools and their traps: `docs/mcp-tools.md`.
- Automation: `docs/automation/user-decisions.md` (read first), skills in `.claude/skills/`.
- Decisions: `MEMORY.md` and `memory/`.

## Development subagent models (owner, 2026-12-30)

Sonnet does most of the work: implementation, tests, audits, research, planning and
review. Name the model on every subagent and workflow agent (`model: "sonnet"`); an unnamed one inherits the
session's. Opus only where it clearly pays off. This replaces any role default that says Opus.

## Never state a rule from memory

Your training data is wrong about the Comprehensive Rules: numbers get reassigned every set.
Every rule you rely on and every CR number you write is verified in this session with
`knowledge_search(q="...", type="rules")`. It truncates long rules; then, or for exact wording,
use `mise run rules:pull` (once per clone) and `mise run rules:find 305.7`. If neither confirms
a rule, say so and mark the code `unparsed` or the test `xfail`. Card text the same:
`resolve_cards`, never memory (the database has holes; check Scryfall). Do not use
`reveries_search`.

## Target the mechanic, never the card

**Every ability is read from oracle text.** The one exception: a **clause file**
(`src/magic_cards_model/data/clauses/`), typed steps keyed by the clause text, consulted only
after the readers refuse (`docs/adding-cards.md`).

Banned: rows keyed by card name in `EFFECTS` / `TRIGGER_EFFECTS` / `ACTIVATED_EFFECTS`; any
`if card.name == ...` or name-set test that gates behaviour; a regex or clause file fitted to one
card. Prove generality for a reader on a second, differently worded real card.

A card that truly resists templating (Emrakul, the Promised End) is a documented special case
with a row in `docs/engine-coverage.md`. A notice plus a row is better than a hardcode.

**Parsed is not played.** "Handled" is a static verdict; the behavioural sweep and goldens are
what show the ability works.

## No mocks. Ever.

No mocks, stubs, fakes or hand-written card data. Tests play real Scryfall printings
(`uv run python scripts/add_card.py "Name"`). A deck in a test is a real tournament list
(`statistics_decks`, `include_cards="full"`) with pilot and date, never assembled from
`statistics_archetypes` core cards, and checked with `resolve_cards(..., fields="legality")`.

A scenario that cannot replay is an engine defect; a missing rule is an `xfail` with a reason,
never a bent scenario.

## What consumers are owed

A stateless library: **decode any game state** (no callables on persisted models;
pydantic unions on `kind`; `Game.schema_version` fails closed; ids are deterministic, `ids.py`)
and **enumerate every legal action** (`machines/legal_actions.py`, ids only, never gated on
affordability). The scenario harness proves round trip and replay.

## Conventions and merge gate

- Python 3.13, ruff, pytest. `mise run lint`, `fmt`, `test`, `test:behaviour`, `test:full`.
- PR gate (CI): lint, `scripts/card.py check`, a smoke set, dispatch order, clause files, changed
  tests. Label `full-suite` (engine core) adds the 16 shards.
- Nightly, and by hand before a release (`gh workflow run nightly.yml`): all shards, the sweep
  with goldens, the card status ratchet and the generated files. **A red nightly is fixed
  before new cards.**
- A change to the public surface or persisted shapes also needs `lint`, `test` and `test:pg`
  green in `../magic-cards-model-api`.
- `Card` is the immutable printing; mutable state goes on `CardState` or above. Legality is
  standard, pioneer and modern only.
