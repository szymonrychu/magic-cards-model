# Card support audit

`mise run card:audit -- "Name" ...` says for each card:

| Class | Meaning |
|---|---|
| A | works, and some scenario test fails when any one of its abilities is disabled |
| B | works, but some ability has no such test (named in the report) |
| C | something is wrong or unread: a static clause not handled, a dropped mana sentence, a failing sweep case or scenario test |
| D | no stored printing |

Tested means exactly that a test which plays a game fails once the ability is disabled. Goldens
and tests that only read the text do not count. A card is disabled one printed ability at a time:
its line, bullet or keyword is removed or replaced with "You gain 0 life." in the printing.

A is a floor, not a proof that the test asserts the whole effect. Only `tests/scenarios` count, the
first 24 files that quote the card (all of them for a baseline card).

## The committed list

Without names the command audits `docs/card_audit/listed.txt` (a name or deck list).
`docs/card_audit/a-baseline.txt` holds the cards that are A. The command exits 1 when one of them
is not A any more. Cards legal in none of Standard, Pioneer and Modern are only reported.

New A cards are listed in the report; add them with `--write-baseline`. Take a card out of the
baseline only by hand, with the reason in the commit.

The nightly runs it in shards (`--shard 0/4`); about 13 CPU seconds a card.
