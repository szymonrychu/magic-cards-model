from typing import Literal

from ..schema import Step


class PutOntoBattlefield(Step):
    op: Literal["put_onto_battlefield"]
    cards: str
    controller: Literal["you"]

    optional = ("under your control",)

    def refs(self):
        return [self.cards]

    def phrases(self):
        return [("put that card", "put it", "put those cards"), ("onto the battlefield",)]

    def run(self, context):
        with context.game.entering_together():  # CR 603.6a: one arrival, together
            for card in context.results[self.cards]:
                context.game.put_onto_battlefield(card, context.you.username)
