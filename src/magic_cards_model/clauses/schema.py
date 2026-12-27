"""The shape of a clause file."""

from typing import Annotated, ClassVar, Literal

from pydantic import ConfigDict, Field

from ..snapshot import EngineModel

#: "you", or the N-th target of the spell or ability.
PlayerRef = Annotated[str, Field(pattern=r"^(you|target:\d)$")]

#: One thing the text must say, in any of these wordings.
Phrase = tuple[str, ...]


class Model(EngineModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Step(Model):
    """One operation. `text` is the exact words it implements: each of them must
    be claimed by `phrases()` or listed in `optional`."""

    text: str
    as_: str | None = Field(None, alias="as")
    if_: str | None = Field(None, alias="if")
    may: bool = False

    optional: ClassVar[tuple[str, ...]] = ()
    allows_may: ClassVar[bool] = False
    #: The text must be a whole sentence of the clause.
    whole_sentence: ClassVar[bool] = False

    def problem(self, kind: str, clause: str) -> str | None:
        """Why this step cannot stand in this clause, or `None`."""
        return None

    def phrases(self) -> list[Phrase]:
        raise NotImplementedError

    def refs(self) -> list[str]:
        return []


class Side(Model):
    hand: list[str] = []
    battlefield: list[str] = []
    library: list[str] = []
    graveyard: list[str] = []


class Play(Model):
    #: The card played; the file's first card when left out.
    card: str | None = None
    you: Side = Side()
    opponent: Side = Side()
    #: Permanents that are tapped when the example starts.
    tapped: list[str] = []
    #: What the card targets: "you", "opponent", or a permanent's or spell's
    #: name. Left out, the opponent where a target is needed.
    targets: list[str] = []
    #: An instant the opponent casts first, left on the stack to be targeted.
    opponent_casts: str | None = None
    #: A phase trigger: no cast, the turn runs to your next such step
    #: ("upkeep", "beginning_of_combat", "end_step") with the card on your battlefield.
    until: str | None = None
    #: Static clauses: the permanent the card is equipped to.
    equip: str | None = None
    #: Cards picked at each "choose cards" question, in order.
    choices: list[str] = []
    #: The answer to each "choose new targets" question, in order.
    new_targets: list[str] = []
    expect: dict[str, list[str] | int] = Field(min_length=1)


class ClauseFile(Model):
    clause: str
    kind: Literal["spell", "triggered", "activated", "static"]
    when: str = ""
    steps: list[dict] = Field(min_length=1)
    play: Play
    #: Example printings, for the check only; the engine never reads them.
    cards: list[str] = Field(min_length=1)

    @property
    def body(self) -> str:
        """What the engine hands a reader: the clause without its condition or cost."""
        return self.clause[len(self.when) + 2 :] if self.when else self.clause
