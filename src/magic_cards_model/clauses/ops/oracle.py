from typing import Literal

from pydantic import field_validator

from ...machines.effects import dispatch
from ...machines.triggers import AbilityOnStack
from ..schema import Step


def _read(text: str, *, ability: bool):
    read = dispatch._ability_effect_or_notice if ability else dispatch._spell_effect_or_notice
    effect = read(text)
    name = getattr(effect, "__name__", "")
    if effect is None or name.endswith("_notice_only"):
        return None
    return None if getattr(effect, "unparsed_remainder", None) else effect


class OracleSentence(Step):
    """A whole sentence the existing readers already read."""

    op: Literal["oracle"]

    @field_validator("text")
    @classmethod
    def _readable(cls, value: str) -> str:
        if _read(value, ability=False) is None and _read(value, ability=True) is None:
            raise ValueError(f"no reader reads {value!r}")
        return value

    def phrases(self):
        return [(self.text,)]

    def run(self, context):
        ability = isinstance(context.resolving, AbilityOnStack)
        if effect := _read(self.text, ability=ability):
            effect(context.game, context.resolving)
