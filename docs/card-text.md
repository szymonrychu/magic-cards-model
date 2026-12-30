# Stored card text

`mise run card:text` compares what every stored printing says (name, layout, oracle text,
keywords, type line, mana cost, mana value, colors, color indicator, power, toughness, loyalty, defense, on
every face) with Scryfall's `oracle-cards` bulk data. It exits 1 on any difference and on a
printing the bulk data lacks. It is run by hand; the nightly does not run it yet.

Refresh with `mise run card:text -- --write`, then `mise run card check "Name" ...` for the listed
cards: a reworded card can lose a reader, and its goldens may need regenerating.
