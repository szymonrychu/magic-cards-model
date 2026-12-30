"""A refused activation is reversed (CR 734.1), so it uses up no "choose one
that hasn't been chosen this turn" mode (Kargan Intimidator)."""

from __future__ import annotations

import pytest

from magic_cards_model.machines import Step
from tests.scenarios.harness import Scenario

PUMP = "This creature gets +1/+1 until end of turn."
COWARD = "Target creature becomes a Coward until end of turn."


def _kargan_board() -> Scenario:
    scenario = (
        Scenario()
        .player("alice", battlefield=["Kargan Intimidator", "Mountain"])
        .player("bob")
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    return scenario


def test_an_unpaid_activation_uses_up_no_mode() -> None:
    scenario = _kargan_board()
    kargan = scenario.creature("Kargan Intimidator", "alice")
    scenario.will_choose_mode(PUMP, times=None)
    with pytest.raises((ValueError, AssertionError)):
        scenario.activate(kargan)
    assert kargan.chosen_modal_options_this_turn == ()

    scenario.activate(kargan, *scenario.untapped_sources("Mountain"))

    assert kargan.chosen_modal_options_this_turn == (PUMP,)
    scenario.resolve_top()
    assert scenario.game.power_of(kargan) == 4


def test_a_bad_target_uses_up_no_mode() -> None:
    scenario = _kargan_board()
    kargan = scenario.creature("Kargan Intimidator", "alice")
    scenario.will_choose_mode(COWARD)
    (mountain,) = scenario.untapped_sources("Mountain")
    with pytest.raises(ValueError):
        scenario.activate(kargan, mountain, targets=["bob"])

    assert kargan.chosen_modal_options_this_turn == ()
