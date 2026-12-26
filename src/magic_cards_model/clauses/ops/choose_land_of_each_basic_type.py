from typing import Literal

from ...machines.decisions import Decision, DecisionKind
from ...machines.layers import BASIC_LAND_TYPES
from ...models.card import Type
from ..schema import Step


class ChooseLandOfEachBasicType(Step):
    """For each basic land type any land has, one such land; one land may be
    chosen for several types."""

    op: Literal["choose_land_of_each_basic_type"]
    chooser: Literal["you"]

    optional = ("you",)

    def phrases(self):
        return [("choose a land of each basic land type",)]

    def run(self, context):
        game = context.game
        boards = [(card, game.characteristics_of(card)) for card in game.battlefield]
        chosen = {}
        for land_type in BASIC_LAND_TYPES:
            lands = {
                card.id: card
                for card, has in boards
                if Type.LAND in has.types and land_type in has.subtypes
            }
            if not lands:
                continue
            picked = tuple(lands)
            if len(picked) > 1:
                picked = game.ask(
                    Decision(
                        kind=DecisionKind.CHOOSE_CARDS,
                        player=context.you.username,
                        prompt=f"choose a {land_type}",
                        source=context.source,
                        source_id=context.source_id,
                        amount=1,
                        exact=True,
                        cards=picked,
                    )
                )
            chosen |= {card_id: lands[card_id] for card_id in picked}
        return list(chosen.values())
