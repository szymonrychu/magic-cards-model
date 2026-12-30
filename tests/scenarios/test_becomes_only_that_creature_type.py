"""CR 205.1a: "has base power and toughness N/N, gains <keyword>, and is a
<creature type>" sets the creature types, so the old ones are gone.

Werewolf Pack Leader (Human Werewolf) is the one printing of the replacing
form; Mirror Entity's additive sentence shares the reader
(`test_different_names_win.py`).
"""

from magic_cards_model.machines import Step
from magic_cards_model.machines.combat import Keyword, has_keyword
from tests.scenarios.harness import Scenario


def test_pack_leader_is_a_werewolf_and_no_longer_a_human_until_end_of_turn():
    scenario = (
        Scenario()
        .player("alice", battlefield=["Werewolf Pack Leader", *["Forest"] * 4])
        .player("bob")
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    leader = scenario.creature("Werewolf Pack Leader", "alice")

    forests = scenario.creatures(*["Forest"] * 4, username="alice")
    scenario.activate(leader, *forests, auto=True)
    scenario.resolve_top()

    after = scenario.game.characteristics_of(leader)
    assert after.numeric_power_toughness == (5, 3)
    assert has_keyword(leader, Keyword.TRAMPLE, scenario.game)
    assert set(after.subtypes) == {"Werewolf"}

    while scenario.step is not Step.UPKEEP:
        scenario.advance()
    later = scenario.game.characteristics_of(leader)
    assert later.numeric_power_toughness == (3, 3)
    assert set(later.subtypes) == {"Human", "Werewolf"}
