from typing import Literal

from ...machines.effects import dispatch
from ..schema import Step

#: Words that point outside the sentence: the reader would lose what they name.
_BACKWARD = {"it", "its", "that", "they", "them", "their", "those", "otherwise", "instead"}


def _read(text: str, kind: str):
    """The reader of this kind's own ladder, or `None` when it does not read it."""
    spell = kind == "spell"
    read = dispatch._spell_effect_or_notice if spell else dispatch._ability_effect_or_notice
    effect = read(text)
    if effect is None or getattr(effect, "__name__", "").endswith("_notice_only"):
        return None
    return None if getattr(effect, "unparsed_remainder", None) else effect


class OracleSentence(Step):
    """A whole sentence the existing readers already read, on its own."""

    op: Literal["oracle"]

    whole_sentence = True

    def problem(self, kind: str) -> str | None:
        if "." in self.text.rstrip("."):
            return "one sentence per oracle step"
        said = set(self.text.lower().replace(",", " ").rstrip(".").split())
        if back := said & _BACKWARD:
            return f"an oracle step cannot point back with {sorted(back)[0]!r}"
        return None if _read(self.text, kind) else f"no {kind} reader reads it"

    def phrases(self):
        return [(self.text,)]

    def run(self, context):
        effect = _read(self.text, context.kind)
        if effect is None:
            raise ValueError(f"no {context.kind} reader reads {self.text!r}")
        effect(context.game, context.resolving)
