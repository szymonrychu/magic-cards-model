from typing import Literal

from ..schema import PlayerRef, Step
from ._words import subject


class ExileCards(Step):
    op: Literal["exile"]
    cards: str
    by: PlayerRef

    def refs(self):
        return [self.cards]

    def phrases(self):
        return [
            subject(self.by, "exile", "exiles"),
            ("that card", "those cards", "the chosen cards"),
        ]

    def run(self, context):
        return context.game.exile_cards(context.results[self.cards])
