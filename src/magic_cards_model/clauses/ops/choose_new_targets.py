from typing import Literal

from ...machines.targeting import RetargetScope
from ..schema import Step


class ChooseNewTargets(Step):
    """CR 115.7d: each target of an earlier result may be changed or kept."""

    op: Literal["choose_new_targets"]
    spells: str

    def refs(self):
        return [self.spells]

    def phrases(self):
        return [("you may choose new targets for",), ("it",)]

    def run(self, context):
        for spell in context.results[self.spells]:
            context.game.change_targets(
                spell,
                context.you.username,
                scope=RetargetScope.ANY,
                source_name=context.source,
                source_id=context.source_id,
            )
