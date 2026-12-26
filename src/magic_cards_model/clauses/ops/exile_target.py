from typing import Literal

from ...models.card_state import CardState
from ...models.zone import Zone
from ..schema import Step


class ExileTarget(Step):
    op: Literal["exile_target"]
    target: Literal["spell"]

    def phrases(self):
        return [("exile",), (f"target {self.target}",)]

    def run(self, context):
        exiled = [
            context.game.exile_permanent(target)
            for target in context.targets
            if isinstance(target, CardState)
        ]
        return [card for card in exiled if card.zone is Zone.EXILE]
