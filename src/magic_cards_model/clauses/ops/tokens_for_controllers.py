from typing import Literal

from ...models.card import Color, Type
from ...models.token import TokenDefinition, create_tokens
from ..schema import Step
from ._words import a

_Quality = Literal["artifact", "creature", "enchantment", "land", "planeswalker"]


class TokensForControllers(Step):
    """Each player who controls a permanent of one of these types creates one
    creature token."""

    op: Literal["tokens_for_controllers"]
    controls: tuple[_Quality, ...]
    power: int
    toughness: int
    color: Literal["white", "blue", "black", "red", "green"]
    subtype: str

    def phrases(self):
        kinds = " or ".join(self.controls)
        token = f"{self.power}/{self.toughness} {self.color} {self.subtype.lower()}"
        return [("each player who controls",), a(kinds), (f"creates a {token} creature token",)]

    def run(self, context):
        game = context.game
        kinds = {Type(kind) for kind in self.controls}
        players = [
            player.username
            for player in game.players
            if any(
                kinds & set(game.characteristics_of(card).types)
                for card in game.permanents_controlled_by(player.username)
            )
        ]
        definition = TokenDefinition(
            subtypes=(self.subtype,),
            colors=(Color[self.color.upper()],),
            power=self.power,
            toughness=self.toughness,
        )
        return [
            token
            for username in players
            for token in create_tokens(game, definition, username)
        ]
