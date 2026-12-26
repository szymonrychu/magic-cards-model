"""One operation per file, found by scanning the package: no shared registry file.

An operation takes typed arguments and calls `Game`; it never reads card text.
"""

from importlib import import_module
from pkgutil import iter_modules
from typing import get_args

from ..schema import Step

for _info in iter_modules(__path__):
    import_module(f".{_info.name}", __name__)

#: Each operation by the one value its `op` field takes.
OPS = {get_args(op.model_fields["op"].annotation)[0]: op for op in Step.__subclasses__()}
