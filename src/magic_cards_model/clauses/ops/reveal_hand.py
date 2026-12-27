from typing import Literal

from ..schema import PlayerRef, Step
from ._words import subject


class RevealHand(Step):
    """The whole hand, shown to every player (CR 701.20a)."""

    op: Literal["reveal_hand"]
    player: PlayerRef

    def phrases(self):
        hand = "your hand" if self.player == "you" else "their hand"
        return [tuple(f"{verb} {hand}" for verb in subject(self.player, "reveal", "reveals"))]

    def run(self, context):
        player = context.player(self.player)
        hand = list(player.hand) if player else []
        for card in hand:
            context.game.reveal(card, source=context.source)
        return hand
