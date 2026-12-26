from typing import Literal

from pydantic import field_validator

from ...models.zone import Zone
from ..schema import PlayerRef, Step
from ._words import subject


def _matcher(phrase: str):
    from ...machines.effects._common import _parse_mass_type_qualifier

    return _parse_mass_type_qualifier(phrase)


class ReturnToHand(Step):
    op: Literal["return_to_hand"]
    owner: PlayerRef
    filter: str

    @field_validator("filter")
    @classmethod
    def _read_filter(cls, phrase: str) -> str:
        if _matcher(phrase) is None:
            raise ValueError(f"no reader for the permanent filter {phrase!r}")
        return phrase

    def phrases(self):
        hand = "to your hand" if self.owner == "you" else "to their hand"
        return [("return all",), (self.filter,), subject(self.owner, "own", "owns"), (hand,)]

    def run(self, context):
        if not (player := context.player(self.owner)):
            return []
        game, matches = context.game, _matcher(self.filter)
        board = game.computed_board()
        chosen = [
            permanent
            for permanent in game.battlefield
            if permanent.owner == player.username and matches(board.of(permanent))
        ]
        with game.returning_together():
            for permanent in chosen:
                if permanent.zone is Zone.BATTLEFIELD:
                    game.return_to_hand(permanent)
        return chosen
