"""CR 606: loyalty abilities - activating a planeswalker, paying in counters.

Every rule cited here was looked up with `knowledge_search(type="rules")` and
read in full from the checksum-verified 2026-08-19 Comprehensive Rules release
in the session that wrote the file.

- **CR 606.2** - "An activated ability with a loyalty symbol in its cost is a
  loyalty ability. Normally, only planeswalkers have loyalty abilities."
- **CR 606.3** - "A player may activate a loyalty ability of a permanent they
  control any time they have priority and the stack is empty during a main
  phase of their turn, but only if no player has previously activated a
  loyalty ability of that permanent that turn." The once-per-turn rule is per
  *permanent*: activating one of Ugin's loyalty abilities refuses the others
  until the next turn.
- **CR 606.4** - "The cost to activate a loyalty ability of a permanent is to
  put on or remove from that permanent a certain number of loyalty counters,
  as shown by the loyalty symbol in the ability's cost." The counter change is
  the cost, so it is paid on activation, before anything resolves - CR 602.2b.
- **CR 606.6** - "A loyalty ability with a negative loyalty cost, taking into
  account any additional costs, can't be activated unless the permanent has at
  least that many loyalty counters on it."
- **CR 605.1a** - the third of its mana-ability criteria is "it's not a
  loyalty ability", so a loyalty ability goes on the stack like any other
  activated ability (CR 602.2, CR 113.3b). Ugin's `0: Add {C}{C}{C}.` is the
  trap: it reads like a mana ability and is not one.
- **CR 107.7** - `[+N]` means "Put N loyalty counters on this permanent,"
  `[−N]` means "Remove N loyalty counters from this permanent," and `[0]`
  means "Put zero loyalty counters on this permanent."
- **CR 306.5b / 306.5c** - a planeswalker enters with its printed loyalty in
  counters, and its loyalty is the number of counters on it.
- **CR 704.5i** - "If a planeswalker has loyalty 0, it's put into its owner's
  graveyard."
- **CR 608.2n** - an ability is removed from the stack as it finishes
  resolving.

Entering with printed loyalty and the zero-loyalty state-based action are also
covered from the counters' side in `test_counters.py`; here they are reached
through the abilities themselves, which is what was missing.

**The effect half mostly resolves as nothing, on purpose.** These tests assert
the rules about *activating* - legality, the cost landing, the stack - and say
so rather than pretending Ugin gained life. The one exception is Ugin's `0:
Add {C}{C}{C}.`, whose resolution is now read off its own printed text
(CR 106.4, `machines/effects._parse_add_mana_clause`) precisely because this
file's point is that it is *not* a mana ability: an ability asserted not to
take CR 605.3b's shortcut has to be shown arriving the long way instead.
"""

import pytest

from magic_cards_model.machines import Step
from magic_cards_model.machines.triggers import AbilityOnStack
from magic_cards_model.models import Zone
from magic_cards_model.models.card import Color, Type
from magic_cards_model.models.card_state import Counter, TargetRef
from tests.scenarios.harness import Scenario


def _ugin_board() -> Scenario:
    return (
        Scenario()
        .player(
            "alice",
            library=["Mountain"] * 5,
            hand=["Lightning Bolt"],
            battlefield=["Ugin, Eye of the Storms", "Mountain"],
        )
        .player("bob", library=["Mountain"] * 5)
        .build()
    )


def _tamiyo_board(graveyard: list[str] | None = None) -> Scenario:
    """Alice's Tamiyo board. `graveyard` stocks alice's graveyard, which the
    `−X` ability needs something in - it exiles "target nonland permanent card
    with mana value X from your graveyard"."""
    return (
        Scenario()
        .player(
            "alice",
            library=["Island"] * 5,
            battlefield=["Tamiyo, Compleated Sage", "Grizzly Bears"],
            graveyard=list(graveyard or []),
        )
        .player("bob", library=["Island"] * 5)
        .build()
    )


def _alice_next_turn(scenario: Scenario) -> None:
    """Advance past bob's intervening turn, then back to alice's main phase."""
    while scenario.turn.turn_number == 1 or scenario.turn.active_player != "alice":
        scenario.advance()
    scenario.start_at(Step.PRECOMBAT_MAIN)


# -- entering and the positive cost (CR 306.5b, 606.4, 107.7) --------------


def test_a_planeswalker_enters_with_its_printed_loyalty():
    """CR 306.5b: "This permanent enters with a number of loyalty counters on
    it equal to its printed loyalty number." Ugin prints 7."""
    scenario = _ugin_board()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    ugin = scenario.find("Ugin, Eye of the Storms", Zone.BATTLEFIELD)

    assert ugin.loyalty == 7
    assert ugin.counter_count(Counter.LOYALTY) == 7
    assert scenario.why_cannot_activate(ugin) is None, "a fresh walker may activate"


def test_a_positive_loyalty_cost_puts_counters_on_when_paid():
    """Ugin's `+2: You gain 3 life and draw a card.`

    CR 606.4 makes the counter change the cost, so the two loyalty counters
    are already on the walker while the ability waits on the stack - the same
    place in time a sacrifice is already gone in `test_activated_abilities.py`.
    The effect half resolves as nothing (no registry entry): this test is
    about the cost, and it says so.
    """
    scenario = _ugin_board()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    ugin = scenario.find("Ugin, Eye of the Storms", Zone.BATTLEFIELD)

    ability = scenario.activate(ugin)

    assert isinstance(ability, AbilityOnStack)
    assert ugin.loyalty == 9, "CR 606.4: the +2 cost is paid on activation"
    assert ugin.counter_count(Counter.LOYALTY) == 9

    scenario.pass_until_resolved()
    assert scenario.game.stack_is_empty, "CR 608.2n: the ability is removed as it resolves"
    assert ugin.loyalty == 9, "the counters stay; the effect half did nothing (no registry entry)"


# -- the zero cost and the stack (CR 605.1a, 606.2, 107.7) -----------------


def test_a_zero_loyalty_cost_is_not_a_mana_ability():
    """Ugin's `0: Add {C}{C}{C}.` looks like Llanowar Elves and is not one.

    CR 605.1a's third criterion is "it's not a loyalty ability", so CR 605.3b's
    "doesn't go on the stack" is false of it: CR 606.2 makes it a loyalty
    ability, and CR 602.2 puts it on the stack. `[0]` (CR 107.7) puts zero
    loyalty counters on, so the cost itself is no event at all - but it is
    still a cost, and it is still paid.
    """
    scenario = _ugin_board()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    ugin = scenario.find("Ugin, Eye of the Storms", Zone.BATTLEFIELD)

    ability = scenario.activate(ugin, index=1)

    assert isinstance(ability, AbilityOnStack), "a loyalty ability uses the stack (CR 605.1a)"
    assert ugin.loyalty == 7, "CR 107.7: [0] puts zero loyalty counters on"
    assert not scenario.player("alice").mana_pool.floating, (
        "the mana arrives when it resolves, not on activation"
    )

    scenario.pass_until_resolved()
    assert scenario.game.stack_is_empty
    assert scenario.player("alice").mana_pool.floating == {Color.COLORLESS: 3}, (
        "CR 106.4: the mana goes into the pool when the ability resolves - one "
        "whole round of priority later than a mana ability's would have"
    )


# -- once per permanent per turn (CR 606.3) --------------------------------


def test_a_second_loyalty_ability_of_the_same_walker_is_refused():
    """Ugin's +2, then his `0` - a different ability, the same walker.

    CR 606.3: "but only if no player has previously activated a loyalty
    ability of that permanent that turn." The rule is per permanent, so the
    second activation is refused however the first was paid. CR 602.5's "a
    player can't begin to activate" means the refusal comes before any cost:
    the counters the first activation paid stay exactly as they were.
    """
    scenario = _ugin_board()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    ugin = scenario.find("Ugin, Eye of the Storms", Zone.BATTLEFIELD)

    scenario.activate(ugin)
    assert ugin.loyalty == 9
    scenario.pass_until_resolved()

    reason = scenario.why_cannot_activate(ugin, index=1)
    assert reason == (
        "Ugin, Eye of the Storms's loyalty abilities have already been "
        "activated this turn (CR 606.3)"
    )
    with pytest.raises(ValueError, match="CR 606.3"):
        scenario.activate(ugin, index=1)
    assert ugin.loyalty == 9, "nothing was spent on the refused activation"


def test_the_once_per_turn_rule_lifts_on_the_next_turn():
    """CR 606.3's restriction is "that turn", so a new turn allows it again."""
    scenario = _ugin_board()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    ugin = scenario.find("Ugin, Eye of the Storms", Zone.BATTLEFIELD)

    scenario.activate(ugin)
    scenario.pass_until_resolved()
    _alice_next_turn(scenario)

    assert scenario.why_cannot_activate(ugin) is None


# -- the timing half of CR 606.3 -------------------------------------------


def test_a_loyalty_ability_needs_a_main_phase():
    """CR 606.3: "any time they have priority and the stack is empty during a
    main phase of their turn". The beginning of combat is not one."""
    scenario = _ugin_board()
    scenario.start_at(Step.BEGINNING_OF_COMBAT)
    ugin = scenario.find("Ugin, Eye of the Storms", Zone.BATTLEFIELD)

    assert scenario.why_cannot_activate(ugin) == (
        "Ugin, Eye of the Storms's loyalty ability can only be activated "
        "during alice's main phase, with the stack empty (CR 606.3)"
    )


def test_a_loyalty_ability_needs_the_activators_own_turn():
    """CR 606.3: "during a main phase of their turn". Bob's turn is not."""
    scenario = _ugin_board()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    ugin = scenario.find("Ugin, Eye of the Storms", Zone.BATTLEFIELD)

    while scenario.turn.active_player != "bob":
        scenario.advance()

    reason = scenario.why_cannot_activate(ugin)
    assert reason == (
        "Ugin, Eye of the Storms's loyalty ability can only be activated "
        "during alice's main phase, with the stack empty (CR 606.3)"
    )


def test_a_loyalty_ability_needs_an_empty_stack():
    """CR 606.3: "the stack is empty". A spell waiting above the walker's
    would-be ability keeps it where it is."""
    scenario = _ugin_board()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    ugin = scenario.find("Ugin, Eye of the Storms", Zone.BATTLEFIELD)

    (mountain,) = scenario.untapped_sources("Mountain")
    scenario.cast_onto_stack("Lightning Bolt", mountain, targets=["bob"])
    assert not scenario.game.stack_is_empty

    assert "CR 606.3" in scenario.why_cannot_activate(ugin)


# -- the negative cost (CR 606.6, 606.4) -----------------------------------


def test_a_negative_cost_beyond_the_loyalty_is_refused():
    """Ugin at 7 loyalty cannot pay `−11` (CR 606.6).

    The gate reads the counters that are there right now (CR 306.5c), so a
    walker at 9 - after one +2 - refuses for a different number.
    """
    scenario = _ugin_board()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    ugin = scenario.find("Ugin, Eye of the Storms", Zone.BATTLEFIELD)

    assert scenario.why_cannot_activate(ugin, index=2) == (
        "Ugin, Eye of the Storms has 7 loyalty, not the 11 its −11 cost removes (CR 606.6)"
    )

    scenario.activate(ugin)  # +2, to 9
    scenario.pass_until_resolved()
    _alice_next_turn(scenario)

    assert scenario.why_cannot_activate(ugin, index=2) == (
        "Ugin, Eye of the Storms has 9 loyalty, not the 11 its −11 cost removes (CR 606.6)"
    )


def test_paying_a_negative_cost_to_zero_triggers_the_state_based_action():
    """Nahiri, the Harbinger: loyalty 4, `−2: Exile target enchantment, tapped
    artifact, or tapped creature.` - twice, on consecutive turns.

    CR 606.4 makes the counter change the cost, so each activation removes two
    loyalty counters; CR 306.5c makes what remains her loyalty; CR 704.5i puts
    her into her owner's graveyard when it reaches 0. That check now runs as
    soon as the cost is paid: `Game.retain_priority` checks state-based actions
    (CR 704.3) because CR 117.3c hands priority straight back to the activator,
    which counts as "a player would receive priority" - so Nahiri is already
    gone before her own ability resolves. CR 113.7a is what lets the ability
    resolve anyway, reading the target off the stack rather than off a source
    that no longer exists. Two Blood Moons (not legendary, so both are legal
    permanents at once) are the enchantments her -2 points at, one per
    activation: `machines/effects.py`'s targeted-effect parser now reads this
    ability's own printed text and actually exiles its target (see
    `tests/scenarios/test_targeted_effect_parser.py`), so the first Blood
    Moon is gone by the second activation and cannot be re-targeted.
    """
    scenario = (
        Scenario()
        .player(
            "alice",
            library=["Mountain"] * 5,
            battlefield=["Nahiri, the Harbinger", "Blood Moon", "Blood Moon"],
        )
        .player("bob", library=["Mountain"] * 5)
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    nahiri = scenario.find("Nahiri, the Harbinger", Zone.BATTLEFIELD)
    moons = [state for state in scenario.game.battlefield if state.name == "Blood Moon"]
    assert len(moons) == 2
    first_moon, second_moon = moons

    scenario.activate(nahiri, index=1, targets=[first_moon])
    assert nahiri.loyalty == 2, "CR 606.4: the −2 cost removed two loyalty counters"
    scenario.pass_until_resolved()
    assert first_moon.zone is Zone.EXILE, "the exile half of the ability now actually runs"

    _alice_next_turn(scenario)

    scenario.activate(nahiri, index=1, targets=[second_moon])
    assert nahiri.zone is Zone.GRAVEYARD, (
        "CR 704.5i: 0 loyalty is checked as soon as retain_priority hands "
        "priority back (CR 117.3c, 704.3), before her ability resolves"
    )
    assert nahiri in scenario.player("alice").cards_in(Zone.GRAVEYARD)

    scenario.pass_until_resolved()
    assert second_moon.zone is Zone.EXILE, (
        "CR 113.7a: the ability resolves on its own even though its source is gone"
    )


# -- targets on a loyalty ability (CR 602.2b) ------------------------------


def test_a_targeted_loyalty_ability_announces_its_target():
    """Tamiyo, Compleated Sage's `+1: Tap up to one target artifact or
    creature. It doesn't untap during its controller's next untap step.`

    CR 602.2: "the remainder of the process for activating an ability is
    identical to the process for casting a spell", so the target is announced
    and checked like any activated ability's. The tap and the "doesn't untap"
    half are read together off the ability's own printed text by
    `machines/effects.py`'s `_parse_tap_target_then_no_untap_clause` (added
    alongside this test's own fix) - see `tests/scenarios/
    test_tamiyo_compleated_sage.py` for the mechanic's own coverage; this
    file is still about the announcement and the cost, so it only checks that
    the tap actually happened, not the exert-like follow-up.
    """
    scenario = _tamiyo_board()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    tamiyo = scenario.find("Tamiyo, Compleated Sage", Zone.BATTLEFIELD)
    bears = scenario.creature("Grizzly Bears", "alice")

    ability = scenario.activate(tamiyo, targets=[bears])

    assert isinstance(ability, AbilityOnStack)
    assert ability.targets == [TargetRef.to_card(bears)]
    assert tamiyo.loyalty == 6, "CR 606.4: the +1 cost put a loyalty counter on"

    scenario.pass_until_resolved()
    assert scenario.game.stack_is_empty
    assert bears.tapped, "the effect half now resolves for real (CR 701.26a)"


def test_a_variable_loyalty_cost_is_refused_when_x_exceeds_the_loyalty():
    """Tamiyo's `−X: Exile target nonland permanent card with mana value X
    from your graveyard. Create a token that's a copy of that card.`

    CR 606.6: "A loyalty ability with a negative loyalty cost, taking into
    account any additional costs, can't be activated unless the permanent has
    at least that many loyalty counters on it." Tamiyo has five, so an
    announced X of six is not a cost that can be paid - and the refusal leaves
    the walker alone rather than taking off as many as it can.

    The X itself is not the obstacle any more: CR 107.7 makes it part of the
    symbol and CR 602.2b announces it as the activation begins, which is what
    `x_value` carries. What is being refused here is the *amount*, not the
    engine's ability to read it.
    """
    scenario = _tamiyo_board(graveyard=["Grizzly Bears"])
    scenario.start_at(Step.PRECOMBAT_MAIN)
    tamiyo = scenario.find("Tamiyo, Compleated Sage", Zone.BATTLEFIELD)

    with pytest.raises(ValueError):
        scenario.activate(tamiyo, index=1, x_value=6)

    assert tamiyo.loyalty == 5, "the refusal left the walker alone"


def test_activating_tamiyos_minus_x_pays_the_chosen_amount():
    """The whole path with X chosen: activate with X = 2, and two of Tamiyo's
    five loyalty counters come off as the cost (CR 606.4, CR 606.6).

    CR 107.7 makes the X part of the symbol, and CR 602.2b announces it as the
    activation begins - the same moment a spell's X is fixed - so `x_value` is
    the decision point, threaded from `Scenario.activate` through
    `begin_activating` into `activation_cost`. Nothing new was needed for it;
    the LOYALTY branch was simply ignoring the value already in its hand."""
    scenario = _tamiyo_board(graveyard=["Grizzly Bears"])
    scenario.start_at(Step.PRECOMBAT_MAIN)
    tamiyo = scenario.find("Tamiyo, Compleated Sage", Zone.BATTLEFIELD)
    binned = scenario.find("Grizzly Bears", Zone.GRAVEYARD, "alice")

    scenario.activate(tamiyo, index=1, x_value=2, targets=[binned])
    assert tamiyo.loyalty == 3


def _wrenn_board() -> Scenario:
    scenario = (
        Scenario()
        .player("alice", battlefield=["Wrenn and Six"], graveyard=["Forest"])
        .player("bob")
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    return scenario


def test_wrenn_and_six_plus_one_returns_a_land_card():
    scenario = _wrenn_board()
    wrenn = scenario.find("Wrenn and Six", Zone.BATTLEFIELD)
    forest = scenario.find("Forest", Zone.GRAVEYARD, "alice")

    scenario.activate(wrenn, index=0, targets=[forest])
    scenario.resolve_top()

    assert forest.zone is Zone.HAND


def test_wrenn_and_six_minus_one_deals_one_damage():
    scenario = _wrenn_board()
    wrenn = scenario.find("Wrenn and Six", Zone.BATTLEFIELD)

    scenario.activate(wrenn, index=1, targets=["bob"])
    scenario.resolve_top()

    assert scenario.player("bob").life == 19


# -- Nissa, Worldwaker ------------------------------------------------------


def _nissa_board(**alice):
    return Scenario().player("alice", **alice).player("bob", battlefield=["Forest"]).build()


def test_nissas_plus_one_untaps_forests_that_are_not_creatures():
    """CR 305.6: "Forests" names a land type, so the targets need not be
    creatures (they used to have to be)."""
    scenario = _nissa_board(battlefield=["Nissa, Worldwaker", "Forest", "Forest", "Mountain"])
    scenario.start_at(Step.PRECOMBAT_MAIN)
    nissa = scenario.find("Nissa, Worldwaker", Zone.BATTLEFIELD)
    forests = [
        c for c in scenario.game.battlefield if c.name == "Forest" and c.controller == "alice"
    ]
    mountain = scenario.creature("Mountain", "alice")
    for land in (*forests, mountain):
        land.tapped = True

    with pytest.raises(ValueError):
        scenario.activate(nissa, index=1, targets=[mountain])
    scenario.activate(nissa, index=1, targets=forests)
    scenario.pass_until_resolved()

    assert not any(forest.tapped for forest in forests)
    assert mountain.tapped


def test_nissas_ultimate_puts_the_basic_lands_in_as_4_4_tramplers_that_are_still_lands():
    scenario = _nissa_board(
        battlefield=["Nissa, Worldwaker"], library=["Forest", "Mountain", "Grizzly Bears"]
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    nissa = scenario.find("Nissa, Worldwaker", Zone.BATTLEFIELD)
    scenario.game.add_counters(nissa, Counter.LOYALTY, 7)

    scenario.activate(nissa, index=2)
    scenario.pass_until_resolved()

    lands = [scenario.creature(name, "alice") for name in ("Forest", "Mountain")]
    for land in lands:
        assert land.zone is Zone.BATTLEFIELD
        computed = scenario.game.computed_board().of(land)
        assert (computed.power, computed.toughness) == (4, 4)
        assert {Type.LAND, Type.CREATURE} <= set(computed.types)
        assert "elemental" in [subtype.lower() for subtype in computed.subtypes]
        assert any(line.lower() == "trample" for line in computed.abilities)
    assert [c.name for c in scenario.player("alice").library] == ["Grizzly Bears"]


def test_nissas_first_ability_makes_a_land_a_4_4_tramples_that_stays_a_land():
    scenario = _nissa_board(battlefield=["Nissa, Worldwaker", "Mountain"])
    scenario.start_at(Step.PRECOMBAT_MAIN)
    nissa = scenario.find("Nissa, Worldwaker", Zone.BATTLEFIELD)
    mountain = scenario.creature("Mountain", "alice")

    scenario.activate(nissa, index=0, targets=[mountain])
    scenario.pass_until_resolved()

    computed = scenario.game.computed_board().of(mountain)
    assert (computed.power, computed.toughness) == (4, 4)
    assert {Type.LAND, Type.CREATURE} <= set(computed.types)


# -- Wrenn and Six with the Valakut deck's own cards ---------------------------


def _wrenn_with(*, hand=(), battlefield=(), graveyard=(), loyalty=0):
    scenario = (
        Scenario()
        .player(
            "alice",
            hand=list(hand),
            battlefield=["Wrenn and Six", *battlefield],
            graveyard=list(graveyard),
            library=["Grizzly Bears"],
        )
        .player("bob", battlefield=["Endurance"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    wrenn = scenario.find("Wrenn and Six", Zone.BATTLEFIELD)
    if loyalty:
        wrenn.add_counters("loyalty", loyalty)
    return scenario, wrenn


@pytest.mark.parametrize("creature", ["Dryad Arbor", "Sakura-Tribe Elder"])
def test_wrenn_and_six_minus_one_kills_the_decks_one_toughness_creatures(creature):
    scenario, wrenn = _wrenn_with(battlefield=[creature])
    target = scenario.find(creature, Zone.BATTLEFIELD)

    scenario.activate(wrenn, index=1, targets=[target])
    scenario.resolve_top()

    assert target.zone is Zone.GRAVEYARD


def test_wrenn_and_six_emblem_lets_bolt_be_recast_by_discarding_a_land():
    """CR 702.81a."""
    scenario, wrenn = _wrenn_with(
        hand=["Forest"], battlefield=["Mountain"], graveyard=["Lightning Bolt"], loyalty=4
    )
    scenario.activate(wrenn, index=2)
    scenario.resolve_top()
    forest = scenario.find("Forest", Zone.HAND, "alice")

    casting = scenario.cast("Lightning Bolt", from_zone=Zone.GRAVEYARD)
    casting.use_keyword("Retrace", choosing=[forest])
    casting.choose_targets(["bob"])
    scenario.pay_with(casting.begin_paying(), *scenario.untapped_sources("Mountain"))
    scenario.put_on_stack(casting)
    scenario.resolve_top()

    assert scenario.player("bob").life == 17
    assert forest.zone is Zone.GRAVEYARD


def test_soulless_jailer_shuts_the_emblems_retrace():
    scenario, wrenn = _wrenn_with(
        hand=["Forest"],
        battlefield=["Mountain", "Soulless Jailer"],
        graveyard=["Lightning Bolt"],
        loyalty=4,
    )
    scenario.activate(wrenn, index=2)
    scenario.resolve_top()

    with pytest.raises(ValueError, match="Soulless Jailer"):
        casting = scenario.cast("Lightning Bolt", from_zone=Zone.GRAVEYARD)
        casting.use_keyword("Retrace", choosing=[scenario.find("Forest", Zone.HAND, "alice")])
        casting.choose_targets(["bob"])
        scenario.pay_with(casting.begin_paying(), *scenario.untapped_sources("Mountain"))
        scenario.put_on_stack(casting)


def test_soulless_jailer_leaves_wrenns_plus_one_working():
    """The card goes to the hand, not onto the battlefield."""
    scenario, wrenn = _wrenn_with(battlefield=["Soulless Jailer"], graveyard=["Wooded Foothills"])
    fetch = scenario.find("Wooded Foothills", Zone.GRAVEYARD, "alice")

    scenario.activate(wrenn, index=0, targets=[fetch])
    scenario.resolve_top()

    assert fetch.zone is Zone.HAND


@pytest.mark.parametrize("empties", ["Scavenging Ooze", "Endurance"])
def test_wrenns_plus_one_loses_its_target_to_the_decks_graveyard_hate(empties):
    """CR 608.2b: the land card left the graveyard before the ability resolved."""
    scenario, wrenn = _wrenn_with(
        hand=["Endurance"],
        battlefield=["Scavenging Ooze", "Forest", "Forest", "Forest"],
        graveyard=["Forest"],
    )
    land = scenario.find("Forest", Zone.GRAVEYARD, "alice")
    scenario.activate(wrenn, index=0, targets=[land])

    if empties == "Scavenging Ooze":
        ooze = scenario.creature("Scavenging Ooze", "alice")
        scenario.activate(ooze, *scenario.untapped_sources("Forest"), targets=[land])
        scenario.resolve_top()
    else:
        scenario.will_choose_targets("alice", source="Endurance")
        scenario.cast_and_resolve("Endurance", *scenario.untapped_sources(*["Forest"] * 3))
        scenario.pass_until_resolved()
    scenario.resolve_top()

    assert land.zone is not Zone.HAND


def test_scavenging_ooze_grows_on_a_dryad_arbor_in_the_graveyard():
    """CR 205.2b: a land creature card is a creature card."""
    scenario, _ = _wrenn_with(battlefield=["Scavenging Ooze", "Forest"], graveyard=["Dryad Arbor"])
    ooze = scenario.creature("Scavenging Ooze", "alice")
    arbor = scenario.find("Dryad Arbor", Zone.GRAVEYARD, "alice")

    scenario.activate(ooze, *scenario.untapped_sources("Forest"), targets=[arbor])
    scenario.resolve_top()

    assert arbor.zone is Zone.EXILE
    assert ooze.counters["+1/+1"] == 1
    assert scenario.player("alice").life == 21


def test_veil_of_summer_does_not_stop_the_decks_red_and_green():
    """Hexproof from blue and from black only (CR 702.11d): the opponent's Veil
    stops alice's black spell and leaves Wrenn and Six free to target them."""
    scenario = (
        Scenario()
        .player(
            "alice",
            hand=["Thoughtseize"],
            battlefield=["Wrenn and Six", "Swamp"],
            library=["Grizzly Bears"],
        )
        .player("bob", hand=["Veil of Summer"], battlefield=["Forest"], library=["Forest"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    scenario.pass_priority()
    scenario.cast_and_resolve(
        "Veil of Summer",
        *scenario.untapped_sources("Forest", username="bob"),
        username="bob",
    )
    with pytest.raises(ValueError):
        scenario.cast("Thoughtseize", targets=["bob"])

    scenario.activate(scenario.find("Wrenn and Six", Zone.BATTLEFIELD), index=1, targets=["bob"])
    scenario.resolve_top()

    assert scenario.player("bob").life == 19


def _walker_board(walker: str, *, manual: bool = True, **alice) -> Scenario:
    alice["battlefield"] = [walker, *alice.get("battlefield", [])]
    alice.setdefault("library", ["Island"] * 3)
    scenario = Scenario().manual_turn_based_actions() if manual else Scenario()
    return scenario.player("alice", **alice).player("bob", library=["Island"] * 3)


def test_garruks_plus_one_untaps_two_lands():
    """CR 606.4: +1 is paid, then both targeted lands untap."""
    scenario = _walker_board("Garruk Wildspeaker", battlefield=["Forest", "Island"]).build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    garruk = scenario.find("Garruk Wildspeaker", Zone.BATTLEFIELD)
    forest = scenario.find("Forest", Zone.BATTLEFIELD)
    island = scenario.find("Island", Zone.BATTLEFIELD)
    forest.tap()
    island.tap()

    scenario.activate(garruk, targets=[forest, island])
    scenario.pass_until_resolved()

    assert forest.untapped and island.untapped
    assert garruk.loyalty == 4


def test_garruks_minus_one_makes_a_three_three_beast():
    scenario = _walker_board("Garruk Wildspeaker").build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    garruk = scenario.find("Garruk Wildspeaker", Zone.BATTLEFIELD)

    scenario.activate(garruk, index=1)
    scenario.pass_until_resolved()

    beast = scenario.creature("Beast Token")
    assert (beast.power, beast.toughness) == (3, 3)
    assert garruk.loyalty == 2


def test_garruks_minus_four_is_refused_below_four_and_then_pumps_the_team():
    """CR 606.6, and "+3/+3 and gain trample until end of turn"."""
    scenario = _walker_board(
        "Garruk Wildspeaker", manual=False, battlefield=["Grizzly Bears"]
    ).build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    garruk = scenario.find("Garruk Wildspeaker", Zone.BATTLEFIELD)
    bears = scenario.creature("Grizzly Bears")
    assert scenario.why_cannot_activate(garruk, index=2) is not None
    garruk.add_counters(Counter.LOYALTY, 1)

    scenario.activate(garruk, index=2)
    scenario.pass_until_resolved()

    assert (bears.power, bears.toughness) == (5, 5)
    assert "trample" in " ".join(scenario.game.characteristics_of(bears).abilities).lower()
    turn = scenario.game.turn.turns_taken
    while scenario.game.turn.turns_taken == turn:
        scenario.advance()
    assert (bears.power, bears.toughness) == (2, 2)
    assert "trample" not in " ".join(scenario.game.characteristics_of(bears).abilities).lower()


def test_saheelis_plus_one_scries_and_damages_each_opponent():
    scenario = _walker_board("Saheeli Rai", library=["Mountain", "Forest"]).build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    saheeli = scenario.find("Saheeli Rai", Zone.BATTLEFIELD)
    (mountain,) = scenario.top_of_library(1)
    scenario.scry_bottoming(mountain)

    scenario.activate(saheeli)
    scenario.pass_until_resolved()

    assert scenario.player("bob").life == 19
    assert scenario.player("alice").life == 20
    assert scenario.player("alice").library[0].name == "Forest"
    assert saheeli.loyalty == 4


def test_saheelis_minus_two_copies_a_creature_as_a_hasty_artifact():
    """The token is an artifact too, has haste and is exiled at the next end step."""
    scenario = _walker_board("Saheeli Rai", battlefield=["Grizzly Bears"]).build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    saheeli = scenario.find("Saheeli Rai", Zone.BATTLEFIELD)
    original = scenario.creature("Grizzly Bears")

    scenario.activate(saheeli, index=1, targets=[original])
    scenario.pass_until_resolved()

    (token,) = [p for p in scenario.game.battlefield if p.token]
    assert saheeli.loyalty == 1
    assert (token.name, token.power, token.toughness) == (original.name, 2, 2)
    assert Type.CREATURE in token.types
    assert Type.ARTIFACT in token.types
    assert "haste" in " ".join(scenario.game.characteristics_of(token).abilities).lower()
    while scenario.step is not Step.END_STEP:
        scenario.advance()
    scenario.game.put_triggers_on_stack()
    scenario.pass_until_resolved()
    assert [p for p in scenario.game.battlefield if p.token] == []


def test_saheelis_minus_seven_puts_three_differently_named_artifacts_into_play():
    scenario = _walker_board(
        "Saheeli Rai", library=["Sol Ring", "Ornithopter", "Sol Ring", "Mind Stone", "Island"]
    ).build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    saheeli = scenario.find("Saheeli Rai", Zone.BATTLEFIELD)
    saheeli.add_counters(Counter.LOYALTY, 4)
    wanted = [
        next(c for c in scenario.player("alice").library if c.name == name)
        for name in ("Sol Ring", "Ornithopter", "Mind Stone")
    ]
    for card_state in wanted:
        scenario.will_choose_cards(card_state, username="alice")

    scenario.activate(saheeli, index=2)
    scenario.pass_until_resolved()

    assert all(card_state.zone is Zone.BATTLEFIELD for card_state in wanted)
    assert len(scenario.player("alice").library) == 2


def test_saheelis_minus_seven_refuses_a_second_card_of_the_same_name():
    scenario = _walker_board("Saheeli Rai", library=["Sol Ring", "Sol Ring", "Mind Stone"]).build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    saheeli = scenario.find("Saheeli Rai", Zone.BATTLEFIELD)
    saheeli.add_counters(Counter.LOYALTY, 4)
    first, second = [c for c in scenario.player("alice").library if c.name == "Sol Ring"]
    scenario.will_choose_cards(first, username="alice")
    scenario.will_choose_cards(second, username="alice")

    scenario.activate(saheeli, index=2)
    with pytest.raises((AssertionError, ValueError)):
        scenario.pass_until_resolved()

    assert second.zone is Zone.LIBRARY


def test_teferi_time_raveler_bounces_a_permanent_and_draws():
    scenario = (
        Scenario()
        .player("alice", battlefield=["Teferi, Time Raveler"], library=["Island"])
        .player("bob", battlefield=["Grizzly Bears"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    teferi = scenario.find("Teferi, Time Raveler", Zone.BATTLEFIELD, "alice")
    bears = scenario.creature("Grizzly Bears", "bob")

    scenario.activate(teferi, index=1, targets=[bears])
    scenario.resolve_top()

    assert scenario.find("Grizzly Bears", Zone.HAND, "bob")
    assert [c.name for c in scenario.player("alice").hand] == ["Island"]
