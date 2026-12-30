# Card support audit

`mise run card:audit -- "Name" ...` says for each card:

| Class | Meaning |
|---|---|
| A | works, and some scenario test fails when any one of its abilities is disabled; a card with no ability: some scenario test plays with it |
| B | works, but some ability has no such test (named in the report) |
| C | something is wrong or unread: a static clause not handled, a dropped mana sentence, a failing sweep case or scenario test |
| D | no stored printing |

Tested means exactly that a test which plays a game fails once the ability is disabled. A test
plays a game when it changes the game's state after building it: goldens, tests that only read the
text and tests that only build a board and read it do not count. A test that also fails on the
unchanged card under a new id (the control run) does not count either.

A card is disabled one ability at a time: its printed line, bullet or keyword is removed or
replaced with "You gain 0 life." in the printing. A land's intrinsic mana ability (CR 305.6) is
one ability per basic land type, disabled by taking the type off the type line, so a test that
needs the type for something else (a fetch land's search) counts for it too.

A card with no ability (a vanilla creature) is A when a passing test that plays a game loads it.

A is a floor, not a proof that the test asserts the whole effect. Only `tests/scenarios` count, the
first 24 files that quote the card (all of them for a baseline card).

## The committed list

Without names the command audits `docs/card_audit/listed.txt` (a name or deck list).
`docs/card_audit/a-baseline.txt` holds the cards that are A. The command exits 1 when one of them
is not A any more. Cards legal in none of Standard, Pioneer and Modern are only reported.

New A cards are listed in the report; add them with `--write-baseline`. Take a card out of the
baseline only by hand, with the reason in the commit.

About 35 CPU seconds a baseline card; `--shard 0/4` runs a quarter of the list. The nightly's `audit` job runs the four shards.
