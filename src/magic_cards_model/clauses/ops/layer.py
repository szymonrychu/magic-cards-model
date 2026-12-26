from typing import Annotated, Literal

from pydantic import Field

from ...machines.layers import model
from ..schema import Step


class LayerChange(Step):
    """A layer 4 type change on the permanent the source is attached to."""

    op: Literal["layer"]
    selector: Literal["attached"]
    modification: Annotated[model.AddType | model.RemoveType, Field(discriminator="kind")]

    optional = ("equipped permanent", "equipped creature", "enchanted permanent")

    def phrases(self):
        card_type = self.modification.card_type.value.lower()
        if self.modification.kind == "remove_type":
            return [(f"isn't a {card_type}", f"isn't an {card_type}")]
        return [
            (
                f"is a {card_type} in addition to its other types",
                f"is an {card_type} in addition to its other types",
            )
        ]

    def effects(self, source, timestamp, source_ability):
        if source.attached_to is None:
            return []
        return [
            model.ContinuousEffect(
                description=f"{source.name}: {self.text}",
                layer=model.Layer.TYPE,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=source_ability,
                selector=model._only(source.attached_to),
                modification=self.modification,
            )
        ]
