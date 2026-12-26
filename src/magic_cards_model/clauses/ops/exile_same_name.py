from typing import Literal

from ...models.zone import Zone
from ..schema import Step


class ExileSameName(Step):
    """Every card sharing the target spell's name, out of its controller's three
    zones; the result is those that left the hand."""

    op: Literal["exile_same_name"]
    spell: Literal["target:0"]

    def phrases(self):
        return [
            ("search its controller's graveyard, hand, and library",),
            ("for any number of cards with the same name as that spell",),
            ("and exile them",),
        ]

    def run(self, context):
        if not context.targets:
            return []
        name, owner = context.last_known[0]
        names = set(name.split(" // "))  # a split card has two (CR 709.4a)

        def matching(card):
            return bool(names & set(card.name.split(" // ")))

        from_hand = []
        for zone in (Zone.GRAVEYARD, Zone.HAND, Zone.LIBRARY):
            matches = [card for card in owner.cards_in(zone) if matching(card)]
            found = context.game.search_library(
                owner,
                matching,
                count=len(matches),
                optional=True,
                shuffle=False,
                zone=zone,
                searcher=context.you.username,
                source=context.source,
                source_id=context.source_id,
            )
            context.game.exile_cards(found)
            if zone is Zone.HAND:
                from_hand = found
        return from_hand
