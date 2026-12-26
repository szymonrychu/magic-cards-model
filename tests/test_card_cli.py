"""`scripts/card.py`: what a change selects, and how unread cards are grouped."""

from scripts.card import Index, changed_units, group_cards

OLD = r'''
_DRAW_RE = re.compile("draw ([0-9]+)")
_BOTH = (_DRAW_RE,)

def _helper(text):
    return _BOTH

def _parse_draw(text):
    """Docstring."""
    return _helper(text)

def effect_for(text):
    return _parse_draw(text)
'''


def test_a_changed_regex_selects_the_parsers_that_read_it_through_other_tables():
    changes = changed_units(OLD, OLD.replace(r"draw ([0-9]+)", r"draws? ([0-9]+)"))
    assert changes.tables == {"_DRAW_RE"} and not changes.functions
    index = Index([OLD])
    assert index.users_of_table("_DRAW_RE") == {"_helper"}
    assert index.reach("_helper", {"_parse_draw"}) == ({"_parse_draw"}, False)
    assert index.reach("_parse_draw", set()) == (set(), True)
    assert index.reach("_orphan", {"_parse_draw"}) == (set(), False)


def test_a_changed_table_names_the_rows_that_changed():
    old = 'T = {"a": 1, "b": 2}\nS = frozenset({"x", "y"})'
    new = 'T = {"a": 1, "b": 3}\nS = frozenset({"x"})'
    changes = changed_units(old, new)
    assert changes.rows == {"T": {"b"}, "S": {"y"}}
    assert changes.removed == {"row 'y' of S"}


def test_comments_and_docstrings_select_nothing_and_a_body_change_its_function():
    same = changed_units(OLD, OLD.replace('"""Docstring."""', '"""Other."""  # note'))
    assert not (same.functions or same.tables or same.unjudged)
    changed = changed_units(OLD, OLD.replace("return _BOTH", "return None"))
    assert changed.functions == {"_helper"}


def test_cards_are_grouped_by_the_operation_they_lack():
    ops = {"search", "draw", "put_onto_battlefield", "layer"}
    cards = [
        ("Read", [("handled", "spell", "Draw a card.")]),
        ("File", [("notice", "triggered", "When it enters, you may draw a card.")]),
        ("Counter", [("silent", "spell", "Search your library. Put a counter on it.")]),
        ("Old", [("silent", "spell", "Exile it. Then that player draws a card.")]),
        ("Kw", [("silent", "keyword", "Warp"), ("silent", "static", "It is a creature.")]),
    ]
    groups = group_cards(cards, ops, lambda name, sentence: False)
    assert groups == {
        "handled": ["Read"],
        "needs a clause file": ["File"],
        "needs op put": ["Counter"],
        "needs op exile": ["Old"],
        "needs keyword Warp": ["Kw"],
    }
