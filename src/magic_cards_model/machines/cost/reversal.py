"""CR 734.1's reversal of a payment.

Paying a cost does more than tap and move things: a painland's damage (CR
405.6c), the triggers a sacrifice queues, what this turn counts as tapped or
lost. "No abilities trigger and no effects apply as a result of an undone
action", so a payment keeps what the game held before its first step and a
rewind puts exactly that back, on the same objects.
"""

from typing import Any

from pydantic import BaseModel

from ...snapshot import announce_mutation, mutation_landed

#: Never walked: payments themselves, and the record of questions asked (a
#: replay tape, not game state).
_SKIPPED_MODELS = frozenset({"CostPayment", "CostComponent", "DecisionScript"})
#: Id allocation only moves forward, or a later object would reuse an id.
_SKIPPED_FIELDS = frozenset({"objects_created"})


def _same(now: Any, before: Any) -> bool:
    if now is before:
        return True
    if isinstance(now, BaseModel | list | dict | set) or type(now) is not type(before):
        return False
    return now == before


class GameState:
    """Every mutable model and container reachable from a game, as it stood."""

    def __init__(self, game: BaseModel) -> None:
        self._models: list[tuple[BaseModel, dict[str, Any]]] = []
        self._containers: list[tuple[Any, Any]] = []
        seen: set[int] = set()
        stack: list[Any] = [game]
        while stack:
            item = stack.pop()
            if isinstance(item, BaseModel):
                if id(item) in seen:
                    continue
                seen.add(id(item))
                if type(item).__name__ in _SKIPPED_MODELS or item.model_config.get("frozen"):
                    continue
                fields = item.__dict__.copy()
                self._models.append((item, fields))
                stack.extend(fields.values())
            elif isinstance(item, list | dict | set):
                if id(item) in seen:
                    continue
                seen.add(id(item))
                self._containers.append((item, item.copy()))
                if isinstance(item, dict):
                    stack.extend(item.values())
                elif isinstance(item, list):
                    stack.extend(item)

    def restore(self) -> None:
        announce_mutation(None)
        for container, before in self._containers:
            if isinstance(container, list):
                container[:] = before
            else:
                container.clear()
                container.update(before)
        mutation_landed(None)
        for model, fields in self._models:
            for name, value in fields.items():
                if name not in _SKIPPED_FIELDS and not _same(model.__dict__.get(name), value):
                    setattr(model, name, value)
