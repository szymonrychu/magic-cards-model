"""The wordings several operations share."""

from ..schema import Phrase


def possessive(player: str) -> Phrase:
    return ("your",) if player == "you" else ("target opponent's", "target player's")


def subject(player: str, you: str, other: str) -> Phrase:
    """The verb with its subject: "draw" is yours, "draws" is another player's."""
    if player == "you":
        return (f"you {you}", you)
    return (f"that player {other}", f"target opponent {other}", f"target player {other}", other)


def a(noun: str) -> Phrase:
    return (f"a {noun}", f"an {noun}")


def card_matcher(phrase: str):
    """The search reader's own predicate for "creature card", or `ValueError`."""
    from ...machines.effects.search import _SEARCH_DESCRIPTION_RE, _search_descriptions

    match = _SEARCH_DESCRIPTION_RE.fullmatch(phrase)
    found = match and _search_descriptions(match)
    if not found:
        raise ValueError(f"no reader for the card filter {phrase!r}")
    return found[0]
