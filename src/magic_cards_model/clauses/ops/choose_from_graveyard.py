from typing import Literal

from pydantic import Field, field_validator

from ..schema import PlayerRef, Step
from ._words import a, card_matcher, choose_one


class ChooseFromGraveyard(Step):
    """Choose one card in a graveyard, without targeting it. The result is that
    card together with the cards of the earlier result `with`."""

    op: Literal["choose_from_graveyard"]
    chooser: Literal["you"]
    graveyard_of: PlayerRef
    filter: str
    with_: str = Field(alias="with")

    optional = ("you",)

    @field_validator("filter")
    @classmethod
    def _readable(cls, value: str) -> str:
        card_matcher(value)
        return value

    def refs(self):
        return [self.with_]

    def phrases(self):
        whose = "your" if self.graveyard_of == "you" else "their"
        return [("choose",), a(self.filter), (f"from {whose} graveyard",)]

    def run(self, context):
        player = context.player(self.graveyard_of)
        cards = player.graveyard if player else []
        return [*context.results[self.with_], *choose_one(context, cards, self.filter)]
