from typing import Literal

from pydantic import field_validator

from ..schema import PlayerRef, Step
from ._words import a, card_matcher, possessive


class SearchLibrary(Step):
    """Search a library for one card (CR 701.23); the shuffle is its own step."""

    op: Literal["search"]
    library_of: PlayerRef
    searcher: Literal["you"]
    filter: str

    @field_validator("filter")
    @classmethod
    def _readable(cls, value: str) -> str:
        card_matcher(value)
        return value

    def phrases(self):
        wordings = tuple(f"search {p} library for" for p in possessive(self.library_of))
        return [wordings, a(self.filter)]

    def run(self, context):
        owner = context.player(self.library_of)
        if owner is None:
            return []
        return context.game.search_library(
            owner,
            card_matcher(self.filter),
            searcher=context.you.username,
            optional=self.filter != "card",
            shuffle=False,
            source=context.source,
            source_id=context.source_id,
        )
