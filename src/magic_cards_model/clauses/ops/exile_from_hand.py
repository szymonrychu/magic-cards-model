from typing import Literal

from pydantic import field_validator

from ..schema import Step
from ._words import a, card_matcher, choose_one


class ExileFromHand(Step):
    """Exile one card of your choice from your hand; "may" allows none."""

    op: Literal["exile_from_hand"]
    filter: str

    allows_may = True

    @field_validator("filter")
    @classmethod
    def _readable(cls, value: str) -> str:
        card_matcher(value)
        return value

    def phrases(self):
        return [("exile",), a(self.filter), ("from your hand",)]

    def run(self, context):
        chosen = choose_one(context, context.you.hand, self.filter, "exile", optional=self.may)
        return context.game.exile_cards(chosen)
