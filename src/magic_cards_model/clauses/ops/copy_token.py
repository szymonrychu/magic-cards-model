from typing import Literal

from ...models.token import token_copy_of
from ..schema import Step
from ._words import a


class CopyToken(Step):
    """A token that copies an earlier result, except for its size and one creature
    type, as an artifact creature "in addition to its other types" (CR 707.9b)."""

    op: Literal["copy_token"]
    cards: str
    power: int
    toughness: int
    subtype: str

    def refs(self):
        return [self.cards]

    def phrases(self):
        size = f"{self.power}/{self.toughness} {self.subtype.lower()} artifact creature"
        return [
            ("create a token that's a copy of",),
            ("the exiled card", "that card"),
            tuple(f"except it's {size}" for size in a(size)),
            ("in addition to its other types",),
        ]

    def run(self, context):
        return [
            token
            for card in context.results[self.cards]
            for token in token_copy_of(
                context.game,
                card,
                context.you.username,
                power=self.power,
                toughness=self.toughness,
                added_creature_type=self.subtype,
                added_card_type="Artifact",
            )
        ]
