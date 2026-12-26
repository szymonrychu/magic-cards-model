from typing import Literal

from ..schema import Step


class ShuffleThenDrawPer(Step):
    """The target spell's controller shuffles, then draws one card per card in `cards`."""

    op: Literal["shuffle_then_draw_per"]
    spell: Literal["target:0"]
    cards: str

    optional = ("then",)

    def refs(self):
        return [self.cards]

    def phrases(self):
        return [
            ("that player shuffles",),
            ("draws a card for each card exiled from their hand this way",),
        ]

    def run(self, context):
        if not context.targets:
            return
        player = context.game.controller_of(context.targets[0])
        context.game.shuffle_library(player)
        if count := len(context.results[self.cards]):
            context.game.draw_cards(player, count)
