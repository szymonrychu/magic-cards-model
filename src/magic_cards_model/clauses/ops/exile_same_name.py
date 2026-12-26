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
        spell = context.targets[0]
        owner = context.game.controller_of(spell)
        from_hand = []
        for zone in (Zone.GRAVEYARD, Zone.HAND, Zone.LIBRARY):
            matches = [card for card in owner.cards_in(zone) if card.name == spell.name]
            found = context.game.search_library(
                owner,
                lambda card: card.name == spell.name,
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
