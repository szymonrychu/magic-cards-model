from typing import Literal

from pydantic import Field, field_validator

from ..schema import Step
from ._words import a, card_matcher, choose_one


class ChooseCards(Step):
    """Choose one card among an earlier result (CR 608.2d); "may" allows none."""

    op: Literal["choose_cards"]
    chooser: Literal["you"]
    from_: str = Field(alias="from")
    filter: str

    optional = ("you",)
    allows_may = True

    @field_validator("filter")
    @classmethod
    def _readable(cls, value: str) -> str:
        card_matcher(value)
        return value

    def refs(self):
        return [self.from_]

    def phrases(self):
        return [("choose",), a(self.filter), ("from it", "from among them")]

    def run(self, context):
        cards = context.results[self.from_]
        return choose_one(context, cards, self.filter, optional=self.may)
