"""What the adapter raises (see adapter.py)."""


class Unsupported(Exception):
    """The adapter cannot say this to the engine: a skip."""


class Mismatch(Exception):
    """The engine disagrees with the scenario: a failure."""


class Unanswered(Mismatch):
    """The engine asks what the scenario gives this player no answer to at all."""


class NotOffered(ValueError):
    """The engine lists no way to do this at all."""
