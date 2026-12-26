from typing import Literal

from ...machines.casting import annotate_exile
from ...models.card_state import ExileMarker
from ..schema import Step


class BecomePlotted(Step):
    """CR 702.170c: a card in exile becomes plotted."""

    op: Literal["become_plotted"]
    cards: str

    def refs(self):
        return [self.cards]

    def phrases(self):
        return [("it becomes plotted", "they become plotted")]

    def run(self, context):
        cards = context.results[self.cards]
        for card in cards:
            annotate_exile(card, ExileMarker.PLOTTED, card.owner, context.game)
        return cards
