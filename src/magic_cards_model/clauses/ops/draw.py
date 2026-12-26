from typing import Literal

from ..schema import PlayerRef, Step
from ._words import subject

_COUNTS = {1: "a card", 2: "two cards", 3: "three cards", 4: "four cards", 5: "five cards"}


class DrawCards(Step):
    op: Literal["draw"]
    player: PlayerRef
    count: Literal[1, 2, 3, 4, 5] = 1

    def phrases(self):
        return [subject(self.player, "draw", "draws"), (_COUNTS[self.count],)]

    def run(self, context):
        if player := context.player(self.player):
            return context.game.draw_cards(player, self.count)
        return []
