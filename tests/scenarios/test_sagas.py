"""Sagas (CR 715): lore counters, chapter abilities, and the sacrifice that
ends them - History of Benalia is the pool's only one.

Every CR number below was looked up with `knowledge_search(q="...",
type="rules")` in the session that wrote this file:

- **CR 303.5** - "Some enchantments have the subtype 'Saga.'"
- **CR 715.2** - "A chapter symbol is a keyword ability that represents a
  triggered ability referred to as a chapter ability."
- **CR 107.15a** - "'{rN}-[Effect]' means 'When one or more lore counters
  are put onto this Saga, if the number of lore counters on it was less
  than N and became at least N, [effect].'"
- **CR 715.3a** - "Each Saga without read ahead has the intrinsic ability
  'This Saga enters with a lore counter on it.'" (a CR 614.1c replacement
  effect, applied as the Saga arrives).
- **CR 703.4f / 505.4 / 715.3c** - "Immediately after a player's precombat
  main phase begins, that player puts a lore counter on each Saga
  enchantment they control with one or more chapter abilities."
- **CR 715.2d** - "A Saga's final chapter number is the greatest value among
  chapter abilities it has."
- **CR 715.4 / 704.5s** - a Saga at or past its final chapter number, and
  not the source of a chapter ability that has triggered but not yet left
  the stack, is put into its owner's graveyard as a state-based action.
- **CR 122.6** - counters put on as an object enters count as counters
  "being put on" it, for a trigger condition's purposes - what makes CR
  715.3a's own intrinsic lore counter fire chapter I at all.

History of Benalia: "(As this Saga enters and after your draw step, add a
lore counter. Sacrifice after III.) I, II - Create a 2/2 white Knight
creature token with vigilance. III - Knights you control get +2/+1 until
end of turn."
"""

from magic_cards_model.machines import Step
from magic_cards_model.machines.combat import has_keyword
from magic_cards_model.machines.legal_actions import legal_actions
from magic_cards_model.models import Zone
from magic_cards_model.models.card_state import Counter
from magic_cards_model.models.mana import Color
from tests.scenarios.harness import Scenario


def _cast_history_of_benalia() -> Scenario:
    scenario = (
        Scenario()
        .player("alice", hand=["History of Benalia"], battlefield=["Plains"] * 3)
        .player("bob")
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    sources = scenario.untapped_sources("Plains", "Plains", "Plains")
    scenario.cast_and_resolve("History of Benalia", *sources)
    scenario.game.put_triggers_on_stack()
    while scenario.game.stack:
        scenario.resolve_top()
    return scenario


def test_entering_puts_on_the_first_lore_counter_and_triggers_chapter_one():
    """CR 715.3a's intrinsic lore counter, and CR 107.15a's chapter I
    reading it as "one or more lore counters ... put onto this Saga"
    (CR 122.6) the instant it arrives - a 2/2 vigilant Knight, with no
    turn-based action needed at all."""
    scenario = _cast_history_of_benalia()
    saga = scenario.find("History of Benalia", Zone.BATTLEFIELD)

    assert saga.counters[Counter.LORE] == 1
    knights = [p for p in scenario.game.battlefield if p.name == "Knight Token"]
    assert len(knights) == 1
    characteristics = scenario.game.characteristics_of(knights[0])
    assert (characteristics.power, characteristics.toughness) == (2, 2)
    assert "Vigilance" in characteristics.abilities


def test_precombat_main_is_wired_to_add_a_lore_counter():
    """CR 703.4f's own turn-based action, run through the harness's
    single-step helper (`Game.turn_based_actions`, the same dispatcher a
    real `Game.advance` calls for whatever step it just entered) rather than
    `game.saga_lore_step()` directly, so it is the `Step.PRECOMBAT_MAIN`
    wiring itself under test, not just the underlying method.

    The Saga starts already on the battlefield (CR 715.3a's own intrinsic
    lore counter fires as part of `Scenario.player`'s own build, the same
    replacement `_cast_history_of_benalia`'s ETB path exercises above) so
    this one call's effect - one more counter, nothing else - is isolated
    from the cast and its own trigger.
    """
    scenario = Scenario().player("alice", battlefield=["History of Benalia"]).player("bob").build()
    saga = scenario.find("History of Benalia", Zone.BATTLEFIELD)
    assert saga.counters[Counter.LORE] == 1

    scenario.start_at(Step.PRECOMBAT_MAIN)
    scenario.turn_based_actions()

    assert saga.counters[Counter.LORE] == 2


def test_chapter_three_pumps_the_knights_then_the_saga_is_put_into_the_graveyard():
    """The third lore counter crosses chapter III's own threshold - "Knights
    you control get +2/+1 until end of turn" - and CR 715.4/704.5s then
    finds the Saga at its final chapter number with nothing left owed to
    it, so it goes to its owner's graveyard as a state-based action, not a
    sacrifice a player chose (CR 704.5s never uses that word).

    `Game.saga_lore_step` is called directly here, in place of driving two
    full opposing turns through `Game.advance` (which the wiring test above
    already covers on its own) - CR 703.4f is turn-agnostic once it fires,
    reading only "the active player" and "a Saga they control", so calling
    it twice more is the identical production behaviour two more of alice's
    precombat mains would produce.
    """
    scenario = _cast_history_of_benalia()
    saga = scenario.find("History of Benalia", Zone.BATTLEFIELD)

    for _ in range(2):
        scenario.game.saga_lore_step()
        scenario.game.put_triggers_on_stack()
        while scenario.game.stack:
            scenario.resolve_top()

    assert saga.zone is Zone.GRAVEYARD
    knights = [p for p in scenario.game.battlefield if p.name == "Knight Token"]
    assert len(knights) == 2
    for knight in knights:
        characteristics = scenario.game.characteristics_of(knight)
        assert (characteristics.power, characteristics.toughness) == (4, 3)


def test_a_saga_below_its_final_chapter_number_is_never_swept_up():
    """CR 715.4's own floor: one lore counter (chapter I only) is nowhere
    near History of Benalia's final chapter number of 3, so the ordinary
    state-based action sweep leaves it alone."""
    scenario = _cast_history_of_benalia()
    saga = scenario.find("History of Benalia", Zone.BATTLEFIELD)

    gone = scenario.state_based_actions()

    assert saga not in gone
    assert saga.zone is Zone.BATTLEFIELD


def test_the_legend_of_roku_runs_its_chapters_and_transforms_into_avatar_roku():
    """CR 715: exile three to play, add a mana, come back as the Avatar."""
    scenario = (
        Scenario()
        .player(
            "alice",
            hand=["The Legend of Roku"],
            battlefield=["Mountain"] * 8,
            library=["Forest", "Grizzly Bears", "Lightning Bolt", "Island", "Island", "Island"],
        )
        .player("bob", library=["Island"] * 6)
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)

    def settle() -> None:
        while scenario.game.stack or scenario.pending_triggers:
            scenario.pass_until_resolved()

    def next_main() -> None:
        scenario.advance()
        while not (scenario.turn.active_player == "alice" and scenario.step is Step.PRECOMBAT_MAIN):
            scenario.advance()

    def offered_from_exile() -> set:
        return {
            action.card_id
            for action in legal_actions(scenario.game, "alice")
            if action.from_zone is Zone.EXILE
        }

    scenario.cast_and_resolve("The Legend of Roku", auto=True)
    settle()
    exiled = [c for c in scenario.all_card_states() if c.zone is Zone.EXILE]
    assert len(exiled) == 3
    scenario.will_choose("G")
    next_main()
    settle()
    assert scenario.player("alice").mana_pool.floating.get(Color.GREEN) == 1
    # Still playable on your next turn: "until the end of your next turn".
    bears = scenario.find("Grizzly Bears", Zone.EXILE)
    assert bears.id in offered_from_exile()
    bolt = scenario.find("Lightning Bolt", Zone.EXILE)
    casting = scenario.cast("Lightning Bolt", from_zone=Zone.EXILE, targets=["bob"])
    scenario.auto_pay(casting.begin_paying())
    scenario.put_on_stack(casting)
    settle()
    assert bolt.zone is Zone.GRAVEYARD
    next_main()
    settle()
    roku = scenario.creature("Avatar Roku", "alice")
    # ...and no longer playable the turn after that.
    assert bears.id not in offered_from_exile()

    while scenario.step is not Step.DECLARE_ATTACKERS:
        scenario.advance()
    roku.summoning_sick = False
    scenario.attack_with(roku)
    settle()
    assert scenario.player("alice").mana_pool.floating.get(Color.RED) == 4

    next_main()
    scenario.activate(roku, auto=True)
    settle()
    (dragon,) = [c for c in scenario.all_card_states() if "Dragon" in c.name]
    characteristics = scenario.game.characteristics_of(dragon)
    assert (dragon.name, characteristics.power, characteristics.toughness) == ("Dragon Token", 4, 4)
    assert has_keyword(dragon, "Flying", scenario.game)

    while scenario.step is not Step.DECLARE_ATTACKERS:
        scenario.advance()
    dragon.summoning_sick = False
    scenario.attack_with(dragon)
    settle()
    assert scenario.player("alice").mana_pool.floating.get(Color.RED) == 4
