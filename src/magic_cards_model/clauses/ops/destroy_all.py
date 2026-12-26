from typing import Literal

from ...models.card import Type
from ..schema import Step


class DestroyAll(Step):
    """Destroy every permanent of any of these types at once (CR 608.2f)."""

    op: Literal["destroy_all"]
    types: tuple[Literal["artifact", "creature", "enchantment", "land", "planeswalker"], ...]

    def phrases(self):
        plurals = [f"{kind}s" for kind in self.types]
        return [("destroy all",), (" and ".join(plurals),)]

    def run(self, context):
        game = context.game
        kinds = {Type(kind) for kind in self.types}
        doomed = [c for c in game.battlefield if kinds & set(game.characteristics_of(c).types)]
        with game.dying_together():
            for permanent in doomed:
                game.destroy(permanent)
        return []
