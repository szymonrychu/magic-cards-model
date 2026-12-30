# Stored card text

`mise run card:text` compares every stored printing's text (oracle text, type line, mana cost,
power, toughness, loyalty, defense, on every face) with Scryfall's `oracle-cards` bulk data and
exits 1 on any difference. The nightly runs it.

Refresh with `mise run card:text -- --write`, then `mise run card check "Name" ...` for the listed
cards: a reworded card can lose a reader, and its goldens may need regenerating.
