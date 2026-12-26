from typing import Literal

from ...models.card_state import CardState
from ...models.zone import Zone
from ..schema import Step


class GainControlOfSpell(Step):
    """CR 109.4: the spell's controller changes, its owner does not. "You" in
    its text, and the permanent it becomes (CR 608.3a), follow the controller."""

    op: Literal["gain_control_of_spell"]
    spell: Literal["spell", "noncreature spell"]

    def phrases(self):
        return [("gain control of",), (f"target {self.spell}",)]

    def run(self, context):
        for target in context.targets:
            if isinstance(target, CardState) and target.zone is Zone.STACK:
                target.controller = context.you.username
                return [target]
        return []
