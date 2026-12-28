"""Which of several legal payments `auto_tap` makes: the one that leaves the
most useful mana untapped (CR 601.2g, CR 118.3c).

No rule says which source to tap, so every case here is about preference: no
mana wasted out of a multi-mana land, then colours the hand still needs, then
lands with other abilities, then as few sources as possible.
"""

import pytest

from magic_cards_model.machines import Step
from tests.scenarios.harness import Scenario

TRON = ["Urza's Mine", "Urza's Power Plant", "Urza's Tower"]


def _tapped_after_casting(spell: str, battlefield: list[str], hand: tuple[str, ...] = ()):
    scenario = Scenario().player("alice", hand=[spell, *hand], battlefield=battlefield).build()
    scenario.start_at(Step.PRECOMBAT_MAIN)

    scenario.cast_onto_stack(spell, username="alice", auto=True)

    return sorted(s.name for s in scenario.game.permanents_controlled_by("alice") if s.tapped)


@pytest.mark.parametrize(
    ("spell", "battlefield", "hand", "tapped"),
    [
        # A generic {1} does not break an assembled Tron piece.
        ("Expedition Map", [*TRON, "Wastes"], (), ["Wastes"]),
        ("Mind Stone", [*TRON, "Wastes", "Wastes"], (), ["Wastes", "Wastes"]),
        # {3} is exactly the Tower: no mana is wasted off Mine plus Power Plant.
        ("Chromatic Lantern", [*TRON], (), ["Urza's Tower"]),
        # {4} takes two Tron pieces and no more.
        ("Solemn Simulacrum", TRON, (), ["Urza's Mine", "Urza's Power Plant"]),
        # A colour the hand still needs stays open.
        ("Expedition Map", ["Mountain", "Wastes"], ("Shock",), ["Wastes"]),
        ("Expedition Map", ["Island", "Mountain"], ("Shock",), ["Island"]),
        ("Expedition Map", ["Island", "Mountain"], ("Opt",), ["Mountain"]),
        ("Mind Stone", ["Island", "Mountain", "Wastes"], ("Shock",), ["Island", "Wastes"]),
        # {C} is a colour to keep open like any other (CR 107.4c).
        ("Expedition Map", ["Wastes", "Mountain"], ("Thought-Knot Seer",), ["Mountain"]),
        # Mana only this Eldrazi spell may use is used (CR 106.6).
        (
            "Matter Reshaper",
            ["Eldrazi Temple", "Wastes", "Wastes"],
            (),
            ["Eldrazi Temple", "Wastes"],
        ),
        # With nothing in hand a colour is still worth more than {C}.
        ("Expedition Map", ["Plains", "Wastes"], (), ["Wastes"]),
        # A land with another ability is spent last.
        ("Expedition Map", ["Ghost Quarter", "Wastes"], (), ["Wastes"]),
        ("Expedition Map", ["Wastes", "Ghost Quarter"], (), ["Wastes"]),
    ],
)
def test_auto_tap_leaves_the_most_useful_mana_open(spell, battlefield, hand, tapped):
    assert _tapped_after_casting(spell, battlefield, hand) == tapped
