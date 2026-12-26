from typing import Annotated, Literal

from pydantic import Field

from ..schema import Step
from ._words import possessive


class LookAtHand(Step):
    op: Literal["look_at_hand"]
    player: Annotated[str, Field(pattern=r"^target:\d$")]

    def phrases(self):
        return [("look at",), tuple(f"{p} hand" for p in possessive(self.player))]

    def run(self, context):
        player = context.player(self.player)
        hand = list(player.hand) if player else []
        for card in hand:
            context.game.look(card, context.you.username, source=context.source)
        return hand
