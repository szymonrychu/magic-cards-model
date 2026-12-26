"""One operation per file, found by scanning the package: no shared registry file.

An operation takes typed arguments and calls `Game`; it never reads card text.

The `Step` contract, for a new file `ops/<name>.py` with one `Step` subclass:
- `op: Literal["<name>"]` and typed arguments; a player is `PlayerRef`.
- `phrases()`: what its text must say, one tuple of wordings per argument value.
- `optional`: other words it may hold; never a number or scope word.
- `refs()`: the earlier results it uses; only the latest one is accepted.
- `run(context)`: call `Game`; return the result `as` names (a list; empty = nothing).
- `allows_may`, `whole_sentence`, `problem(kind, clause)`: override only if needed.
- A static op has `effects(source, timestamp, source_ability)` instead of `run`.
The play must show every step: the check replays it with each one left out.
"""

from importlib import import_module
from pkgutil import iter_modules
from typing import get_args

from ..schema import Step

for _info in iter_modules(__path__):
    import_module(f".{_info.name}", __name__)

#: Each operation by the one value its `op` field takes.
OPS = {get_args(op.model_fields["op"].annotation)[0]: op for op in Step.__subclasses__()}
