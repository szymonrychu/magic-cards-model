from typing import Literal

from pydantic import Field, field_validator

from ...machines.decisions import Decision, DecisionKind
from ..schema import Step
from ._words import a, card_matcher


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
        matches = card_matcher(self.filter)
        cards = {card.id: card for card in context.results[self.from_] if matches(card)}
        if not cards:
            return []
        chosen = context.game.ask(
            Decision(
                kind=DecisionKind.CHOOSE_CARDS,
                player=context.you.username,
                prompt=f"choose a {self.filter}",
                source=context.source,
                source_id=context.source_id,
                amount=1,
                exact=not self.may,
                cards=tuple(cards),
            )
        )
        return [cards[card_id] for card_id in chosen]
