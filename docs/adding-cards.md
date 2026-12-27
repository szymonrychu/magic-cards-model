# Adding cards

The only page to read. Skip `MEMORY.md`, `docs/engine-coverage.md` and parser files.

## Commands

Setup once: `uv sync --all-extras --python 3.13`.

    uv run python scripts/card.py set <code|file>   # what is missing, grouped
    uv run python scripts/card.py check "Name"      # fetches the card, verdict per clause, its tests
    uv run python scripts/card.py new "Name"        # skeleton clause file per unread clause, op list
    uv run python scripts/card.py find "words"      # ops, readers and clause files matching
    uv run python scripts/card.py check             # judges the diff against origin/main (the PR job)

On a branch stacked on another, pass `check --base HEAD~1` (your first commit's parent), or it
judges the parent branch's files too.

## Order of choice

1. Already read: `check` says so. Commit the printing only.
2. Unread clause, the ops can express it: a clause file.
3. An op is missing: add one (below).
4. Not expressible as steps (new keyword, replacement, cost, new subsystem): a reader, see
   `docs/engine-layout.md`.

## Clause file

`src/magic_cards_model/data/clauses/<name given by card.py new>.json`, one per clause.

| Field | Meaning |
|---|---|
| `clause` | the printed clause, lower case, no reminder text or alternative cost line, own name as "this permanent" |
| `kind` | `spell`, `triggered`, `activated`, `static` |
| `when` | trigger condition or cost, as printed; an existing reader must read it |
| `steps` | in printed order: `text`, `op`, arguments, optional `as`, `if`, `may` |
| `play` | the example, below |
| `cards` | example printings |

Rules; a file that breaks one is refused whole (`check "Name"` prints `REFUSED` and why):

- Keyed by clause text, never by card: the clause may not name a card in `cards`.
- Every word belongs to a step's `text` (only "then", "and" and periods may be left), and every
  word of a `text` is accounted for by an argument of its op.
- `may` (only `choose_cards` and `exile_from_hand`) needs "you may"; `if` names the result of the latest `may` ("if you
  do") and holds to the end of its sentence.
- `as` names a result; a later step may use only the latest one.
- `target:N` is the N-th **player** target, from 0; other targets do not count. In "destroy target
  creature. target opponent draws a card." the opponent is `target:0`.
- Readers go first. Once a reader learns the clause, delete the file.
- The `play` must end as `expect` says, and every step must show: it is replayed with each step
  left out, and one of the `expect` values must then differ.

## Ops

| `op` | Arguments | Text says |
|---|---|---|
| `search` | `library_of`, `searcher: "you"`, `filter` | "search your / target opponent's library for a <filter>" |
| `put_onto_battlefield` | `cards` (result), `controller: "you"` | "put that card onto the battlefield ..." |
| `shuffle` | `player` | "shuffle" / "that player shuffles" |
| `look_at_hand` | `player: "target:N"` | "look at target opponent's hand" |
| `reveal_hand` | `player` | "target opponent reveals their hand" |
| `choose_from_graveyard` | `chooser: "you"`, `graveyard_of`, `filter`, `with` (result; both are the new result) | "choose a <filter> from their graveyard" |
| `exile_from_hand` | `filter` | "[you may] exile a <filter> from your hand" |
| `discard_at_random` | `player`, `count` 1-3 (default 1), `delirium` 1-3 (the count with delirium) | "target opponent discards a card at random" |
| `copy_token` | `cards` (result), `power`, `toughness`, `subtype` | "create a token that's a copy of the exiled card, except it's a 3/3 golem artifact creature in addition to its other types" |
| `counters_on_target` | `if_types`, `counter`, `count` 1-3 (default 1) | "if it's an artifact creature, put a +1/+1 counter on it" (also in Shields Up! and Angelic Intervention) |
| `gain_control_of_spell` | `spell` (`spell`, `noncreature spell`, ...) | "gain control of target <spell>" |
| `choose_new_targets` | `spells` (result) | "you may choose new targets for it" |
| `choose_cards` | `chooser: "you"`, `from` (result), `filter` | "choose a <filter> from it" |
| `exile` | `cards` (result), `by` | "that player exiles that card" / "exile the chosen cards" |
| `draw` | `player`, `count` 1-5 (default 1) | "draw a card" / "draws two cards" |
| `exile_target` | `target: "spell"` | "exile target spell" |
| `become_plotted` | `cards` (result) | "it becomes plotted" |
| `layer` (static) | `selector: "attached"`, `modification` `{kind: add_type or remove_type, card_type}` | "is a X in addition to its other types" / "isn't a X" |
| `skip_next_untap` | `target: creature/land/permanent/artifact`, `opponents` | "target creature [an opponent controls] doesn't untap during its controller's next untap step" |
| `choose_land_of_each_basic_type` | `chooser: "you"` | "choose a land of each basic land type" |
| `destroy` | `cards` (result) | "destroy those lands" |
| `tokens_for_controllers` | `controls` (types), `power`, `toughness`, `color`, `subtype` | "each player who controls an artifact or enchantment creates a 2/2 green bear creature token" |
| `destroy_all` | `types` | "destroy all artifacts and enchantments" |
| `oracle` | none | one whole sentence a reader reads alone, see known limits |

`player`, `library_of`, `by`: `you` or `target:N`. No ref names "that player" meaning a spell's
or permanent's controller: that takes a new op. `filter`: what a search reader reads
(`card`, `creature card`, `nonland card`).

## The `play` block

```
"play": {"card": "<printing to play; default cards[0]>",
         "you": {"hand": [], "battlefield": [], "library": [], "graveyard": []},
         "opponent": {same}, "targets": ["opponent"], "opponent_casts": "<instant>",
         "until": "upkeep", "equip": "<name>", "choices": ["<card picked>"], "expect": {}}
```

Every card named needs a printing (`uv run python scripts/add_card.py "Name"`). It is your main
phase, both at 20 life. Costs are paid from your untapped lands, so put enough in
`you.battlefield`. `choices` answers the "choose cards" questions (searches too) in order. What
the example can do, by `kind`:

- `spell`, `triggered`: `card` is added to your hand, cast (a land is played) and the stack
  resolves. So triggers that this causes, such as "when this enters".
- Phase triggers: `until` (`upkeep`, `beginning_of_combat`, `end_step`). No cast: turns pass to your next such step, so put
  `card` in `you.battlefield`, and library cards on both sides for the draws.
- `activated`: `card` is on `you.battlefield`; its first activated ability is used.
- `static`: put `card` and the `equip` permanent on `you.battlefield`; it is equipped.
- `tapped`: names of permanents that start tapped.
- `targets`: what the card or ability targets, in order: `you`, `opponent`, or the name of a
  permanent or spell. Left out: the opponent where a cast needs a target.
- `opponent_casts`: an instant the opponent casts first (give them its lands), left on the stack
  for `card` to target.
- `new_targets`: answers to "choose new targets", in order (`you`, `opponent` or a name).
- No other opponent actions, no modes, no attacks.

`expect` keys (card lists in any order):

| Key | Value |
|---|---|
| `you.hand`, `opponent.exile`, also `.library`, `.graveyard`, `.battlefield` | every card name there (`battlefield`: no lands) |
| the same with `_size` | count |
| `you.life`, `opponent.life` | number |
| `you.plotted`, `opponent.plotted` | names of their plotted cards in exile |
| `shuffles` | shuffles in the game |
| `tapped` | names of all tapped permanents |
| `skips_next_untap` | names of permanents that stay tapped at their next untap step |
| `power:<Name>`, `toughness:<Name>` | number, on the battlefield |
| `counters:<kind>:<Name>`, such as `counters:+1/+1:Grizzly Bears` | number |
| `is_creature`, `is_planeswalker`, `is_<type>` | names of all permanents of that type |

## Known limits

- With two player targets, make them different (`"targets": ["you", "opponent"]`), or a wrong
  `target:N` passes.
- "That player" in "each player's upkeep" is not proven by the `until` step alone: the opponent's
  upkeep fires too on the way, so an "each upkeep" trigger triggers twice in an example.
- An `oracle` sentence may not use "it", "that", "they", "instead" or the like, hang on a
  condition ("if", "when", "unless", "if you do"), follow a `may`, or say "target" when the
  clause has another target.

## A new op

One file `src/magic_cards_model/clauses/ops/<name>.py` with one `Step` subclass (found by
scanning; copy `draw.py`):

- `op: Literal["<name>"]` and typed arguments (`PlayerRef` for a player; validate phrases such as
  a filter with an existing reader). It calls `Game` and never reads card text.
- `phrases()`: what `text` must say, a tuple of wordings per argument value.
- `optional`: other words it may hold (a "then" inside the step's text too), never a number or
  scope word. `refs()`: results it uses.
- `run(context)`: `context.player(ref)` is `None` for a gone target; return the list `as` names.
- `allows_may`, `whole_sentence`, `problem(kind, clause)` only if needed; a static op has
  `effects(source, timestamp, source_ability)` instead of `run`.

`Game` calls (`context.game`), in `models/game/_zones.py`:

- `search_library(player, matches, searcher=, optional=, shuffle=)`: **shuffles by default**;
  `optional=True` when a filtered search may fail to find.
- `put_onto_battlefield(card, controller, tapped=)`; `return_to_hand(card)`; `destroy(permanent)`.
- `draw_cards(player, n)` returns the cards; `exile_cards([...])` and
  `discard_cards(username, [...])` take lists.
- `ask(Decision(...))` for a choice (see `choose_cards.py`); `gain_life(player, n)`.

Its test is a clause file that uses it. Name a second card that needs it, or say in the PR why it
is general.

## Example 1: a spell (also serves Inevitable Betrayal)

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
  "expect": {"you.battlefield": ["Grizzly Bears"], "opponent.library_size": 1, "shuffles": 1}}}
```

## Example 2: a trigger with "may" and "if you do"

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

A meaning the gate cannot see ("it" bound to the wrong object) is caught only by `play` and
review, so make `expect` show it.

## Pull request

- A card PR holds printings, clause files, new ops and their tests. It may not touch
  `MEMORY.md`, `docs/engine-coverage.md`, `docs/card_coverage/`, golden JSON or the fingerprint
  baseline: the nightly workflow writes the generated ones.
- A change to a reader: see `docs/engine-layout.md`, label the PR `reader`.
- A change to the engine core (layers, triggers, cost, casting, stack, models): label it
  `full-suite` so the 16 shards run.
- Look rules up, never recall them (`CLAUDE.md`).
