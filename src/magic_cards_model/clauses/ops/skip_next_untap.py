from typing import Literal

from ...models.card_state import CardState
from ..schema import Step


class SkipNextUntap(Step):
    """The targeted permanent stays tapped through its controller's next untap
    step, the same one-step flag exerting sets (CR 701.43a-b)."""

    op: Literal["skip_next_untap"]
    target: Literal["creature", "land", "permanent", "artifact"]
    opponents: bool = False

    def phrases(self):
        controller = [("an opponent controls",)] if self.opponents else []
        return [
            (f"target {self.target}",),
            *controller,
            ("doesn't untap during its controller's next untap step",),
        ]

    def run(self, context):
        chosen = [target for target in context.targets if isinstance(target, CardState)]
        for permanent in chosen:
            permanent.exerted = True
        return chosen
