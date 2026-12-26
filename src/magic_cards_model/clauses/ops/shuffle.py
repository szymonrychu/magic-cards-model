from typing import Literal

from ..schema import PlayerRef, Step
from ._words import subject


class ShuffleLibrary(Step):
    op: Literal["shuffle"]
    player: PlayerRef

    def phrases(self):
        return [subject(self.player, "shuffle", "shuffles")]

    def run(self, context):
        if player := context.player(self.player):
            context.game.shuffle_library(player)
