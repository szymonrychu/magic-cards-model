from typing import Literal

from ...models.zone import Zone
from ..schema import Step


class Destroy(Step):
    """Destroy an earlier result all at once (CR 608.2f)."""

    op: Literal["destroy"]
    cards: str

    def refs(self):
        return [self.cards]

    def phrases(self):
        return [("destroy",), ("those lands", "those permanents", "those creatures")]

    def run(self, context):
        with context.game.dying_together():
            for permanent in context.results[self.cards]:
                if permanent.zone is Zone.BATTLEFIELD:
                    context.game.destroy(permanent)
        return []
