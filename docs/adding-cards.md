# Adding cards

The only page to read before adding a card. Do not open `MEMORY.md`,
`docs/engine-coverage.md` or a whole parser family file.

## Commands

    uv run python scripts/card.py set <code|file>   # what is missing, grouped
    uv run python scripts/card.py check "Name"      # fetches the card, verdict per clause, its tests
    uv run python scripts/card.py new "Name"        # skeleton clause file per unread clause, op list
    uv run python scripts/card.py find "words"      # ops, readers and clause files matching
    uv run python scripts/card.py check             # judges the whole diff (the PR job)

## Order of choice

1. Already read: `check` says so. Commit the printing only.
2. Unread clause, the ops can express it: a clause file.
3. An op is missing: one new file in `src/magic_cards_model/clauses/ops/`, one played test.
4. Not expressible as steps (new keyword, replacement, cost, new subsystem): a reader, see below.

## Clause file

`src/magic_cards_model/data/clauses/<name given by card.py new>.json`, one per clause.

| Field | Meaning |
|---|---|
| `clause` | the printed clause, lower case, no reminder text, own name as "this permanent" |
| `kind` | `spell`, `triggered`, `activated`, `static` |
| `when` | trigger condition or cost, as printed; an existing reader must read it |
| `steps` | in printed order: `text`, `op`, arguments, optional `as`, `if`, `may` |
| `play` | board, `choices`, `expect`: run through the real engine |
| `cards` | example printings, for the check only |

Rules; a file that breaks one is refused whole and the card stays unsupported:

- Keyed by clause text, never by card: the clause may not name a card in `cards`.
- Every word belongs to a step's `text` (only "then", "and" and periods may be left), and every
  word of a `text` is accounted for by an argument of its op.
- `may` needs "you may"; `if` names the result of the latest `may`, "if you do".
- `as` names a result; a later step may use only the latest one. Targets are `target:0`, `target:1`.
- Readers go first. Once a reader learns the clause, delete the file.
- No `play`, or a `play` that does not end as `expect` says, refuses the file.

Ops: `search`, `put_onto_battlefield`, `shuffle`, `look_at_hand`, `choose_cards`, `exile`,
`draw`, `layer` (static only), `oracle` (a whole sentence the existing readers read).

## Example 1: a spell (Inevitable Betrayal; the same file serves Bribery)

```json
{"clause": "search target opponent's library for a creature card and put that card onto the battlefield under your control. then that player shuffles.",
 "kind": "spell", "cards": ["Inevitable Betrayal", "Bribery"],
 "steps": [
  {"text": "search target opponent's library for a creature card", "op": "search",
   "library_of": "target:0", "searcher": "you", "filter": "creature card", "as": "found"},
  {"text": "put that card onto the battlefield under your control", "op": "put_onto_battlefield",
   "cards": "found", "controller": "you"},
  {"text": "that player shuffles", "op": "shuffle", "player": "target:0"}],
 "play": {"card": "Bribery",
  "you": {"battlefield": ["Island", "Island", "Island", "Island", "Island"]},
  "opponent": {"library": ["Island", "Grizzly Bears"]}, "choices": ["Grizzly Bears"],
  "expect": {"you.battlefield": ["Grizzly Bears"], "opponent.library_size": 1}}}
```

## Example 2: a trigger with "may" and "if you do" (Salt Vampire)

```json
{"clause": "when this creature enters, look at target opponent's hand. you may choose a nonland card from it. if you do, that player exiles that card, then draws a card.",
 "kind": "triggered", "when": "when this creature enters", "cards": ["Salt Vampire"],
 "steps": [
  {"text": "look at target opponent's hand", "op": "look_at_hand", "player": "target:0", "as": "seen"},
  {"text": "you may choose a nonland card from it", "op": "choose_cards", "chooser": "you",
   "from": "seen", "filter": "nonland card", "may": true, "as": "chosen"},
  {"text": "if you do, that player exiles that card", "op": "exile", "if": "chosen",
   "cards": "chosen", "by": "target:0"},
  {"text": "draws a card", "op": "draw", "if": "chosen", "player": "target:0"}],
 "play": {"you": {"battlefield": ["Swamp", "Swamp"]},
  "opponent": {"hand": ["Forest", "Lightning Bolt"], "library": ["Island"]},
  "choices": ["Lightning Bolt"],
  "expect": {"opponent.exile": ["Lightning Bolt"], "opponent.hand": ["Forest", "Island"],
             "you.battlefield": ["Salt Vampire"]}}}
```

The steps say what the words say. A meaning the gate cannot see ("it" bound to the wrong
object) is caught only by `play` and review, so make `expect` show it.

## Pull request

- A card PR holds printings, clause files, new ops and their tests. It may not touch
  `MEMORY.md`, `docs/engine-coverage.md`, `docs/card_coverage/`, golden JSON or the fingerprint
  baseline: the nightly workflow writes the generated ones.
- A change to a reader: see `docs/engine-layout.md`, label the PR `reader`.
- A change to the engine core (layers, triggers, cost, casting, stack, models): label it
  `full-suite` so the 16 shards run.
- Rules and CR numbers are looked up, never recalled (`CLAUDE.md`).
