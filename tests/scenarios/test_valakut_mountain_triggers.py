"""Scenario: Valakut, the Molten Pinnacle's entry trigger and its intervening *if*.

One mechanic: a triggered ability whose *condition* names a land **subtype**
and whose intervening *if* **counts** that subtype across the board. Both
halves are questions about the computed board (CR 613.5), which is what makes
this card a combo piece rather than a Mountain: Dryad of the Ilysian Grove
turns every land its controller has into a Mountain, so lands that print no red
mana at all both fire the trigger and count towards it.

Card text, verified with `resolve_cards` in the session that wrote this file:

- **Valakut, the Molten Pinnacle** (Land): "This land enters tapped. /
  Whenever a Mountain you control enters, if you control at least five other
  Mountains, you may have this land deal 3 damage to any target. / {T}: Add
  {R}."
- **Dryad of the Ilysian Grove** (Enchantment Creature - Nymph Dryad): "You may
  play an additional land on each of your turns. / Lands you control are every
  basic land type in addition to their other types."
- **Blood Moon** (Enchantment): "Nonbasic lands are Mountains."

Every CR number below was looked up with `knowledge_search(q="...",
type="rules")` in the session that wrote this file:

- **CR 603.4** - an intervening *if* clause: "When the trigger event occurs,
  the ability checks whether the stated condition is true. The ability triggers
  only if it's true."
- **CR 608.2a** - the same clause is checked **again** as the ability resolves:
  if it is false then, the ability is removed from the stack and does nothing.
  That second check is the one a naive implementation skips, and it has its own
  test below.
- **CR 613.5** - the layer system is "continually and automatically" applied,
  so both the entering permanent's subtypes and the count of Mountains are read
  off the computed board.
- **CR 613.1d** - layer 4, where Dryad's and Blood Moon's type changes live.
- **CR 305.6** - a land with a basic land type has the intrinsic "{T}: Add
  [mana symbol]".
- **CR 305.7** - an effect that *sets* a land's subtype to a basic land type
  takes away its old land types and "all abilities generated from its rules
  text, its old land types, and any..." - **`knowledge_search` truncates this
  rule at "and any" on every phrasing tried in this session**, and nothing here
  relies on the missing tail; the rules-text clause that does come back is what
  the Blood Moon test below rests on.
- **Valakut's ruling of 2009-10-01** (Scryfall) - "five or more Mountains
  other than that new one", both when it triggers and when it resolves; the
  new one leaving in between does not change the count.
- **CR 205.3i** - Mountain is a land type (a subtype), not a card type, which
  is why reading this condition needs the subtype and not the type line.
"""

import pytest

from magic_cards_model.machines import Step
from magic_cards_model.models import Zone
from tests.scenarios.harness import Scenario


def _scenario(*, hand, battlefield, opponent=()):
    scenario = (
        Scenario()
        .player("alice", life=20, hand=list(hand), battlefield=list(battlefield))
        .player("bob", life=20, battlefield=list(opponent))
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    return scenario


def _valakut(scenario):
    return scenario.find("Valakut, the Molten Pinnacle", Zone.BATTLEFIELD)


def _mountains(scenario, username="alice"):
    """Every permanent that permanent-counts as a Mountain right now (CR 613.5)."""
    return [
        state
        for state in scenario.game.battlefield
        if state.controller == username
        and "Mountain" in scenario.game.characteristics_of(state).subtypes
    ]


# --------------------------------------------------------------------------
# The plain card: six Mountains, no help
# --------------------------------------------------------------------------


def test_a_sixth_mountain_entering_triggers_valakut():
    """Five Mountains *other* than the one entering (CR 603.4, Valakut's ruling
    of 2009-10-01) are already there, so the sixth triggers it."""
    scenario = _scenario(
        hand=["Mountain"],
        battlefield=[
            "Valakut, the Molten Pinnacle",
            "Mountain",
            "Mountain",
            "Mountain",
            "Mountain",
            "Mountain",
        ],
    )
    scenario.play_land("Mountain")
    scenario.game.put_triggers_on_stack()

    assert scenario.stack_names() == ["Valakut, the Molten Pinnacle's triggered ability"]


def test_one_mountain_short_does_not_trigger_it():
    """Four Mountains besides the entering one: the fifth does not trigger it
    (CR 603.4). Valakut prints no Mountain subtype, so it is not counted."""
    scenario = _scenario(
        hand=["Mountain"],
        battlefield=[
            "Valakut, the Molten Pinnacle",
            "Mountain",
            "Mountain",
            "Mountain",
            "Mountain",
        ],
    )
    assert len(_mountains(scenario)) == 4, "Valakut is a plain Land, not a Mountain"

    scenario.play_land("Mountain")
    scenario.game.put_triggers_on_stack()

    assert scenario.stack_names() == []


def test_a_nonmountain_land_entering_does_not_trigger_it():
    """The condition names a *subtype* (CR 205.3i). A Forest entering with six
    Mountains already out is not "a Mountain you control enters", so nothing
    triggers however true the intervening *if* would have been."""
    scenario = _scenario(
        hand=["Forest"],
        battlefield=[
            "Valakut, the Molten Pinnacle",
            "Mountain",
            "Mountain",
            "Mountain",
            "Mountain",
            "Mountain",
        ],
    )
    assert len(_mountains(scenario)) == 5, "the five printed Mountains; Valakut is not one"

    scenario.play_land("Forest")
    scenario.game.put_triggers_on_stack()

    assert scenario.stack_names() == []


def test_an_opponents_mountain_entering_does_not_trigger_it():
    """ "a Mountain **you control**" - Bob's land is not Alice's business, even
    though Alice's own five Mountains would satisfy the intervening *if*."""
    scenario = (
        Scenario()
        .player(
            "alice",
            life=20,
            battlefield=[
                "Valakut, the Molten Pinnacle",
                "Mountain",
                "Mountain",
                "Mountain",
                "Mountain",
                "Mountain",
            ],
        )
        .player("bob", life=20, hand=["Mountain"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    assert len(_mountains(scenario)) == 5

    scenario.put_onto_battlefield("Mountain", "bob")
    scenario.game.put_triggers_on_stack()

    assert scenario.stack_names() == []


def test_the_trigger_deals_three_to_a_chosen_target():
    """The payload, once the trigger is on the stack: "you may have this land
    deal 3 damage to any target" - a real target chosen as the ability goes on
    the stack, not a default."""
    scenario = _scenario(
        hand=["Mountain"],
        battlefield=[
            "Valakut, the Molten Pinnacle",
            "Mountain",
            "Mountain",
            "Mountain",
            "Mountain",
            "Mountain",
        ],
    )
    scenario.will_choose_targets("bob", source="Valakut, the Molten Pinnacle")
    scenario.play_land("Mountain")
    scenario.game.put_triggers_on_stack()
    scenario.resolve_top()

    assert scenario.player("bob").life == 17


# --------------------------------------------------------------------------
# Dryad of the Ilysian Grove: the whole point of the card
# --------------------------------------------------------------------------


def test_dryad_makes_every_land_you_control_count_as_a_mountain():
    """Layer 4 (CR 613.1d): "Lands you control are every basic land type in
    addition to their other types", so an Island, a Swamp and a Wastes are all
    Mountains for CR 613.5's purposes - and each carries the {R} that comes
    with the type (CR 305.6)."""
    scenario = _scenario(
        hand=[],
        battlefield=[
            "Dryad of the Ilysian Grove",
            "Valakut, the Molten Pinnacle",
            "Island",
            "Swamp",
            "Plains",
            "Wastes",
        ],
    )

    assert len(_mountains(scenario)) == 5
    assert (
        "Mountain"
        in scenario.game.characteristics_of(scenario.find("Island", Zone.BATTLEFIELD)).subtypes
    )


def test_a_forest_entering_under_dryad_fires_the_trigger():
    """The combo, end to end: the land that enters is a Forest on the card and
    a Mountain on the board, so the *condition* is met by a land that prints no
    red mana - and the five other lands already out meet the intervening *if*
    the same way, Valakut among them: it is a
    Mountain other than the one that entered."""
    scenario = _scenario(
        hand=["Forest"],
        battlefield=[
            "Dryad of the Ilysian Grove",
            "Valakut, the Molten Pinnacle",
            "Island",
            "Swamp",
            "Plains",
            "Wastes",
        ],
    )
    assert len(_mountains(scenario)) == 5, "Valakut plus four, all other than the Forest to come"

    scenario.will_choose_targets("bob", source="Valakut, the Molten Pinnacle")
    scenario.play_land("Forest")
    scenario.game.put_triggers_on_stack()

    assert scenario.stack_names() == ["Valakut, the Molten Pinnacle's triggered ability"]

    scenario.resolve_top()
    assert scenario.player("bob").life == 17


def test_under_dryad_one_land_short_still_does_not_trigger():
    """The count is real, not a shortcut that fires whenever Dryad is out. One
    fewer land and the intervening *if* is false, so CR 603.4 refuses to let
    the ability trigger at all."""
    scenario = _scenario(
        hand=["Forest"],
        battlefield=[
            "Dryad of the Ilysian Grove",
            "Valakut, the Molten Pinnacle",
            "Island",
            "Swamp",
            "Plains",
        ],
    )

    scenario.play_land("Forest")
    scenario.game.put_triggers_on_stack()

    assert scenario.stack_names() == []


def test_dryad_does_not_make_itself_a_mountain():
    """Dryad is an Enchantment Creature, not a land, so "lands you control"
    passes it by and it is not one of the Mountains being counted."""
    scenario = _scenario(
        hand=[],
        battlefield=["Dryad of the Ilysian Grove", "Valakut, the Molten Pinnacle", "Island"],
    )

    dryad = scenario.find("Dryad of the Ilysian Grove", Zone.BATTLEFIELD)
    assert "Mountain" not in scenario.game.characteristics_of(dryad).subtypes
    assert dryad not in _mountains(scenario)


# --------------------------------------------------------------------------
# CR 608.2a: the intervening *if* checked again on resolution
# --------------------------------------------------------------------------


def test_the_intervening_if_going_false_before_resolution_does_nothing():
    """The case a naive implementation gets wrong.

    CR 603.4 checks the clause when the trigger event occurs, and the ability
    goes on the stack. CR 608.2a then checks it **again** as the ability
    resolves - "if it isn't [true], the ability is removed from the stack and
    does nothing". Here the board shrinks below five other Mountains in
    between, so no damage is dealt even though the trigger was perfectly legal
    when it fired.

    Written against Dryad rather than six real Mountains on purpose: removing
    Dryad takes four Mountains away at once, in one legal game action, without
    needing anything that destroys lands.
    """
    scenario = _scenario(
        hand=["Forest"],
        battlefield=[
            "Dryad of the Ilysian Grove",
            "Valakut, the Molten Pinnacle",
            "Island",
            "Swamp",
            "Plains",
            "Wastes",
        ],
    )
    scenario.will_choose_targets("bob", source="Valakut, the Molten Pinnacle")
    scenario.play_land("Forest")
    scenario.game.put_triggers_on_stack()
    assert scenario.stack_names() == ["Valakut, the Molten Pinnacle's triggered ability"], (
        "it did trigger"
    )

    # Dryad leaves; CR 604.2 ends its continuous effect with it, so every land
    # stops being a Mountain - Valakut prints no Mountain subtype of its own.
    dryad = scenario.find("Dryad of the Ilysian Grove", Zone.BATTLEFIELD)
    scenario.game.put_into_graveyard(dryad)
    assert _mountains(scenario) == [], "nothing is a Mountain any more"

    scenario.resolve_top()

    assert scenario.player("bob").life == 20, "CR 608.2a removed it from the stack"
    assert scenario.game.stack == []


def test_the_intervening_if_still_true_on_resolution_deals_the_damage():
    """The control for the test above: the same sequence with the board left
    alone does deal the 3, so the previous test is measuring CR 608.2a and not
    a trigger that never worked."""
    scenario = _scenario(
        hand=["Forest"],
        battlefield=[
            "Dryad of the Ilysian Grove",
            "Valakut, the Molten Pinnacle",
            "Island",
            "Swamp",
            "Plains",
            "Wastes",
        ],
    )
    scenario.will_choose_targets("bob", source="Valakut, the Molten Pinnacle")
    scenario.play_land("Forest")
    scenario.game.put_triggers_on_stack()

    scenario.resolve_top()

    assert scenario.player("bob").life == 17


# --------------------------------------------------------------------------
# Valakut under Blood Moon
# --------------------------------------------------------------------------


def test_blood_moon_takes_valakuts_trigger_away_entirely():
    """Valakut is a nonbasic land, so Blood Moon's layer 4 setting effect
    (CR 613.1d) applies CR 305.7 to it: its subtype becomes Mountain and it
    loses every ability its rules text generated - the entry trigger among
    them. All that is left is the Mountain's intrinsic "{T}: Add {R}"
    (CR 305.6), which it happened to print anyway.

    So the card that wants a board full of Mountains is switched off by the
    card that makes a board full of Mountains, which is the joke worth pinning.
    """
    scenario = _scenario(
        hand=["Mountain"],
        battlefield=[
            "Blood Moon",
            "Valakut, the Molten Pinnacle",
            "Ancient Tomb",
            "Ancient Tomb",
            "Ancient Tomb",
            "Ancient Tomb",
            "Ancient Tomb",
        ],
    )
    valakut = _valakut(scenario)
    characteristics = scenario.game.characteristics_of(valakut)
    assert set(characteristics.subtypes) == {"Mountain"}
    assert set(characteristics.abilities) == {"{T}: Add {R}."}
    assert len(_mountains(scenario)) == 6, "every nonbasic land is one, the count is met"

    scenario.play_land("Mountain")
    scenario.game.put_triggers_on_stack()

    assert scenario.stack_names() == [], "the trigger is not there to fire"


# --------------------------------------------------------------------------
# Which Mountain "other" leaves out
# --------------------------------------------------------------------------


@pytest.mark.parametrize(("leaver", "life"), [("entering", 17), ("another", 20)])
def test_only_a_mountain_that_did_not_trigger_it_leaving_lowers_the_count(leaver, life):
    """The 2009-10-01 ruling's two cases, checked as it resolves (CR 603.4)."""
    scenario = _scenario(
        hand=["Mountain"], battlefield=["Valakut, the Molten Pinnacle"] + ["Mountain"] * 5
    )
    old = {state.id for state in _mountains(scenario)}
    scenario.will_choose_targets("bob", source="Valakut, the Molten Pinnacle")
    scenario.play_land("Mountain")
    scenario.game.put_triggers_on_stack()

    leaving = next(m for m in _mountains(scenario) if (m.id in old) == (leaver == "another"))
    scenario.game.put_into_graveyard(leaving)
    scenario.resolve_top()

    assert scenario.player("bob").life == life


# -- the Valakut deck's own cards ----------------------------------------------
#
# Which cards of the RG Valakut deck interact, by rules. Each row is tested in
# the file of the mechanic it uses.
#
# - Dryad makes every land a Mountain: Valakut (any land entering, fetches and
#   Dryad Arbor included), Mine Collapse's sacrifice, mana of any colour. It
#   grants types, not "basic": Cinder Glade and basic searches are unaffected.
# - Several lands at once (Genesis Device, Hexhaven Invigorator): Valakut.
# - Land entering: Mole Man, Icetill Explorer, Valakut.
# - Searches: fetches, Farseek, Sakura-Tribe Elder, Genesis Device, Green Sun's
#   Zenith (Dryad Arbor at X=0), Boseiju's "may search".
# - Lands onto the battlefield from hand: Arboreal Grazer, Insidious Fungus.
# - Graveyard: Icetill and Mole Man play lands from it, Wrenn and Six returns
#   them and grants retrace; surveil and mill feed it; Endurance, Scavenging
#   Ooze and Test of Courage empty it; Soulless Jailer shuts it.
# - Removal against the deck's own permanents: Lightning Bolt, Wrenn's -1,
#   Brotherhood's End, Engineered Explosives, Test of Courage, Fungus,
#   Boseiju and Mine Collapse.
# - Taxes and bans: Damping Sphere (second spell, X spells, evoke, alternative
#   costs; no land here taps for two), Collector Ouphe (Explosives, Genesis
#   Device's activation but not its entry trigger).
# - No interaction: Veil of Summer (the deck has no blue or black card).


def _deck_board(*, hand=(), battlefield=(), library=(), graveyard=()):
    scenario = (
        Scenario()
        .player(
            "alice",
            hand=list(hand),
            battlefield=list(battlefield),
            library=list(library),
            graveyard=list(graveyard),
        )
        .player("bob")
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    return scenario


def _ping_bob(scenario, times=None):
    scenario.will_take_the_may(source="Valakut, the Molten Pinnacle", times=times)
    scenario.will_choose_targets("bob", source="Valakut, the Molten Pinnacle", times=times)


def _resolve_stack(scenario):
    scenario.game.put_triggers_on_stack()
    while scenario.game.stack:
        scenario.pass_until_resolved()


_FIVE_WITH_DRYAD = [
    "Valakut, the Molten Pinnacle",
    "Dryad of the Ilysian Grove",
    "Forest",
    "Forest",
    "Forest",
    "Forest",
    "Forest",
]


def test_dryad_arbor_found_by_green_suns_zenith_enters_as_a_mountain_under_dryad():
    """CR 305.6/613.1d: Dryad's grant reaches a land creature put onto the
    battlefield by a search, not only a land played."""
    scenario = _deck_board(
        hand=["Green Sun's Zenith"], battlefield=_FIVE_WITH_DRYAD, library=["Dryad Arbor"]
    )
    _ping_bob(scenario)
    arbor = scenario.find("Dryad Arbor", Zone.LIBRARY, "alice")
    scenario.will_choose_cards(arbor)

    scenario.cast_and_resolve("Green Sun's Zenith", scenario.untapped_sources("Forest")[0])
    _resolve_stack(scenario)

    assert arbor.zone is Zone.BATTLEFIELD
    assert scenario.player("bob").life == 17


def test_a_fetch_land_entering_under_dryad_triggers_valakut_before_it_is_cracked():
    scenario = _deck_board(hand=["Wooded Foothills"], battlefield=_FIVE_WITH_DRYAD)
    _ping_bob(scenario)

    scenario.play_land("Wooded Foothills")
    _resolve_stack(scenario)

    assert scenario.player("bob").life == 17


def test_destroying_dryad_in_response_leaves_the_trigger_with_nothing_to_do():
    """CR 603.4: the five other Mountains are counted again on resolution."""
    scenario = _deck_board(
        hand=["Forest", "Test of Courage"],
        battlefield=_FIVE_WITH_DRYAD,
    )
    _ping_bob(scenario)
    dryad = scenario.find("Dryad of the Ilysian Grove", Zone.BATTLEFIELD)
    green = scenario.untapped_sources("Forest")[0]

    scenario.play_land("Forest")
    scenario.game.put_triggers_on_stack()
    casting = scenario.cast("Test of Courage")
    casting.choose_modes([2])
    casting.choose_targets([dryad])
    scenario.pay_with(casting.begin_paying(), green)
    scenario.put_on_stack(casting)
    _resolve_stack(scenario)

    assert dryad.zone is Zone.GRAVEYARD
    assert scenario.player("bob").life == 20


def test_genesis_device_brings_back_six_mountains_that_each_see_the_other_five():
    """CR 603.6a: lands that enter at once are all on the battlefield when
    each one's entry is looked at, so six Mountains are six triggers."""
    lands = ["Mountain"] * 6 + ["Valakut, the Molten Pinnacle"]
    scenario = _deck_board(
        battlefield=["Genesis Device", *lands, *["Sol Ring"] * 2, *["Llanowar Elves"] * 2],
        library=list(lands),
    )
    device = scenario.find("Genesis Device", Zone.BATTLEFIELD)
    in_play = [c for c in scenario.game.battlefield if c.name in lands]
    found = list(scenario.player("alice").library)
    scenario.will_choose_cards(*in_play, source="Genesis Device")
    scenario.will_choose_cards(*found, source="Genesis Device")
    _ping_bob(scenario)

    scenario.activate(
        device,
        *scenario.untapped_sources("Sol Ring", "Sol Ring", "Llanowar Elves", "Llanowar Elves"),
    )
    _resolve_stack(scenario)

    assert all(c.zone is Zone.BATTLEFIELD for c in found)
    assert scenario.player("bob").life == 20 - 6 * 3


def test_hexhaven_invigorator_damage_brings_in_lands_that_trigger_valakut():
    scenario = _deck_board(
        hand=["Lightning Bolt"],
        battlefield=[
            "Valakut, the Molten Pinnacle",
            "Hexhaven Invigorator",
            "Mountain",
            "Mountain",
            "Mountain",
            "Mountain",
        ],
        library=["Mountain", "Mountain", "Mountain"],
    )
    found = list(scenario.player("alice").library)
    invigorator = scenario.creature("Hexhaven Invigorator", "alice")
    scenario.will_take_the_may(source="Hexhaven Invigorator")
    scenario.will_choose_cards(*found, source="Hexhaven Invigorator")
    _ping_bob(scenario)

    scenario.cast_and_resolve(
        "Lightning Bolt", scenario.untapped_sources("Mountain")[0], targets=[invigorator]
    )
    _resolve_stack(scenario)

    assert all(c.zone is Zone.BATTLEFIELD and c.tapped for c in found)
    assert scenario.player("bob").life == 20 - 3 * 3


def test_valakut_and_mole_man_both_answer_one_land():
    scenario = _deck_board(
        hand=["Forest"], battlefield=[*_FIVE_WITH_DRYAD, "Mole Man, Moloid Master"]
    )
    _ping_bob(scenario)

    scenario.play_land("Forest")
    _resolve_stack(scenario)

    assert scenario.player("bob").life == 17
    assert "Moloid" in scenario.battlefield_names()


def test_dryad_grants_land_types_but_not_the_basic_supertype_cinder_glade_counts():
    """CR 305.8: a land with a basic land type is not thereby a basic land."""
    scenario = _deck_board(
        hand=["Cinder Glade"],
        battlefield=["Dryad of the Ilysian Grove", "Stomping Ground", "Stomping Ground"],
    )

    glade = scenario.play_land("Cinder Glade")

    assert glade.tapped
