from typing import Literal

from ...machines.layers import count_card_types
from ..schema import PlayerRef, Step
from ._words import subject

_COUNTS = {1: "a card", 2: "two cards", 3: "three cards"}


class DiscardAtRandom(Step):
    """A random discard (CR 701.9b). With `delirium`, that many instead while the
    graveyard of the spell's controller holds four or more card types."""

    op: Literal["discard_at_random"]
    player: PlayerRef
    count: Literal[1, 2, 3] = 1
    delirium: Literal[1, 2, 3] | None = None

    def phrases(self):
        who = subject(self.player, "discard", "discards")
        said = [tuple(f"{verb} {_COUNTS[self.count]} at random" for verb in who)]
        if self.delirium:
            said += [
                (".",),
                ("delirium if there are four or more card types among cards in your graveyard",),
                (f"that player discards {_COUNTS[self.delirium]} at random instead",),
            ]
        return said

    def run(self, context):
        from ...machines.effects.draw_discard import _discard_at_random

        if not (player := context.player(self.player)):
            return []
        # Counted once, before anything is discarded (CR 608.2h).
        upgraded = self.delirium and count_card_types(context.you.graveyard) >= 4
        count = self.delirium if upgraded else self.count
        return _discard_at_random(context.game, player, count, context.source)
