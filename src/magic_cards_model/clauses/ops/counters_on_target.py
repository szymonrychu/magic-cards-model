from typing import Literal

from ...models.card import Type
from ...models.card_state import CardState
from ..schema import Step
from ._words import a

_COUNTS = {1: "a {} counter", 2: "two {} counters", 3: "three {} counters"}


class CountersOnTarget(Step):
    """Counters on the target permanent, if it has all these card types now."""

    op: Literal["counters_on_target"]
    if_types: tuple[Literal["artifact", "creature", "enchantment", "land"], ...]
    counter: Literal["+1/+1", "-1/-1"]
    count: Literal[1, 2, 3] = 1

    def phrases(self):
        return [
            tuple(f"if it's {noun}" for noun in a(" ".join(self.if_types))),
            (f"put {_COUNTS[self.count].format(self.counter)} on it",),
        ]

    def run(self, context):
        wanted = {Type(kind) for kind in self.if_types}
        game = context.game
        for target in context.targets:
            if isinstance(target, CardState) and wanted <= {*game.characteristics_of(target).types}:
                game.add_counters(target, self.counter, self.count, putter=context.you.username)
