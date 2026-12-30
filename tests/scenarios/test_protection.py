"""Scenario: protection (CR 702.16), through Emrakul's "protection from instants".

CR 702.16a: "Protection is a static ability, written 'Protection from
[quality].'" What it actually does is six separate things, and this file is
organised around which of them this engine can express:

- **CR 702.16b**, can't be *targeted* by spells with the quality or by
  abilities from a source with it - enforced at **announcement** (CR 601.2c:
  "the player announces their choice of an appropriate object or player for
  each target the spell requires"), so the cast is refused outright rather than
  proposed and then fizzled. `machines/targeting.py`'s `TargetingProfile.check`
  asks `Game.protection_refusal` the same question `Game.legal_target` asks on
  resolution, so the two can never disagree; the CR 608.2b recheck is still
  there as the backstop for protection *gained* after the spell is already on
  the stack, which is the only way a legally announced target can become a
  protected one.
- **CR 702.16c**, can't be *enchanted* by Auras with the quality - not
  expressible: `CardState` has no attachments.
- **CR 702.16d**, can't be *equipped* by Equipment with the quality - the same.
- **CR 702.16e**, *damage* from sources with the quality is prevented -
  enforced end to end: `Game.deal_damage` carries a source, and both combat
  (`machines/combat._deal_combat_damage`) and spell damage
  (`machines/effects.py`) name theirs, and the untargeted case below names
  alice's own Lightning Bolt as the source rather than dealing the damage
  anonymously - an anonymous source carries no quality for protection to check,
  so a `deal_damage` call without `source=` was never CR 702.16e's subject at
  all. See `scenarios/test_prevention_effects.py` and
  `scenarios/test_protection_grants.py` for the cast and combat routes.
- **CR 702.16f**, an attacking creature with it can't be *blocked* by creatures
  with the quality - vacuous for "from instants", and unenforced in general.
- **CR 702.16m**, multiple instances of one quality are redundant - Emrakul's
  own printed protection can never have two instances of the same quality on
  itself, and nothing in the pool grants Emrakul *more* protection from
  instants specifically, so this file still cannot exercise the redundancy.
  Protection can be granted now (Akroma's Memorial - CR 613.1f, see
  `scenarios/test_protection_grants.py`), so "nothing grants protection" is no
  longer true in general, just for this file's own board.

CR 702.16a also carries the rule that makes "protection from instants" work at
all: "If the quality is a card type, subtype, or supertype, the ability applies
to sources that are permanents with that card type ... and to any sources not on
the battlefield that are of that card type, subtype, or supertype. This is an
exception to rule 109.2." An instant is never a permanent, so it is always the
second half that bites.

The quality is read off the oracle text, not off Scryfall's `keywords`, which
says only "Protection" and never from what.
"""

import pytest

from magic_cards_model.machines import Step
from magic_cards_model.machines.legal_actions import legal_actions
from magic_cards_model.models import Zone
from magic_cards_model.models.action import ActionKind
from magic_cards_model.models.card_state import CardState, on_battlefield
from magic_cards_model.models.game import protection_qualities
from tests.cards import card

from .harness import Scenario


def emrakul_on_bobs_board() -> Scenario:
    """Bob resolved Emrakul; alice has a Plains and a Mountain and some removal."""
    return (
        Scenario()
        .manual_turn_based_actions()
        .player(
            "alice",
            hand=["Lightning Bolt", "Swords to Plowshares"],
            battlefield=["Mountain", "Plains"],
        )
        .player(
            "bob",
            library=["Island"],
            battlefield=["Emrakul, the Promised End", "Grizzly Bears"],
        )
    )


# -- reading the quality (CR 702.16a) --------------------------------------


def test_the_quality_is_read_off_the_oracle_text():
    assert protection_qualities(card("Emrakul, the Promised End")) == ["instants"]


def test_scryfall_says_only_that_there_is_protection_never_from_what():
    """Which is why the parser reads the text: the keyword list is not enough."""
    keywords = [keyword.lower() for keyword in card("Emrakul, the Promised End").keywords]
    assert "protection" in keywords
    assert not any("instant" in keyword for keyword in keywords)


def test_a_card_without_protection_has_no_qualities():
    assert protection_qualities(card("Grizzly Bears")) == []


# -- CR 702.16b: targeting -------------------------------------------------


def test_an_instant_that_targets_it_is_not_a_legal_target():
    """CR 601.2c: an inappropriate target is not announced, so the cast stops."""
    scenario = emrakul_on_bobs_board().build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    emrakul = scenario.creature("Emrakul, the Promised End", "bob")

    with pytest.raises(ValueError, match="protection from instants"):
        scenario.cast("Lightning Bolt", username="alice", targets=[emrakul])


def test_the_instant_never_leaves_the_hand_and_nothing_is_dealt():
    """The refused cast is undone whole: no mana spent, no damage, no spell.

    CR 601.2c is where the announcement fails, which is before CR 601.2g's
    mana abilities and CR 601.2h's payment - so the Mountain is still untapped
    and the Bolt is still in hand.
    """
    scenario = emrakul_on_bobs_board().build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    emrakul = scenario.creature("Emrakul, the Promised End", "bob")
    (mountain,) = scenario.untapped_sources("Mountain", username="alice")

    with pytest.raises(ValueError, match="protection from instants"):
        scenario.cast("Lightning Bolt", username="alice", targets=[emrakul])

    assert scenario.find("Lightning Bolt", Zone.HAND, "alice").zone is Zone.HAND
    assert mountain.tapped is False
    assert emrakul.zone is Zone.BATTLEFIELD
    assert emrakul.damage == 0, "no damage was dealt at all"


def test_an_exile_instant_fares_no_better():
    """Swords to Plowshares does not destroy or damage - it still has to target."""
    scenario = emrakul_on_bobs_board().build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    emrakul = scenario.creature("Emrakul, the Promised End", "bob")

    with pytest.raises(ValueError, match="protection from instants"):
        scenario.cast("Swords to Plowshares", username="alice", targets=[emrakul])

    assert emrakul.zone is Zone.BATTLEFIELD


def test_the_resolution_recheck_still_answers_the_same_way():
    """CR 608.2b is the backstop for protection gained after announcement.

    Nothing in this file's pool can grant protection from instants mid-stack,
    so the recheck is asserted against the question it would ask rather than
    through a board that cannot be built: `Game.why_cannot_target` is what
    `Game.legal_target` consults on resolution, and it refuses this pairing
    exactly as the announcement did.
    """
    scenario = emrakul_on_bobs_board().build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    emrakul = scenario.creature("Emrakul, the Promised End", "bob")
    bolt = scenario.find("Lightning Bolt", Zone.HAND, "alice")

    assert scenario.game.why_cannot_target(bolt, emrakul) is not None


def test_the_refusal_names_the_rule_and_the_quality():
    scenario = emrakul_on_bobs_board().build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    emrakul = scenario.creature("Emrakul, the Promised End", "bob")

    refusal = scenario.game.protection_refusal(emrakul, card("Lightning Bolt"))

    assert refusal is not None
    assert "protection from instants" in refusal
    assert "CR 702.16b" in refusal


def test_a_sorcery_is_not_an_instant():
    """The quality is one card type, and only that one."""
    scenario = emrakul_on_bobs_board().build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    emrakul = scenario.creature("Emrakul, the Promised End", "bob")

    assert scenario.game.protection_refusal(emrakul, card("Bone Splinters")) is None
    assert scenario.game.protection_refusal(emrakul, card("Lava Spike")) is None


def test_protection_shields_only_the_permanent_that_has_it():
    """The Bears standing next to Emrakul have none of it."""
    scenario = emrakul_on_bobs_board().build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    bears = scenario.creature("Grizzly Bears", "bob")

    (mountain,) = scenario.untapped_sources("Mountain", username="alice")
    bolt = scenario.cast_onto_stack("Lightning Bolt", mountain, targets=[bears])

    assert not scenario.game.spell_fizzles(bolt)

    scenario.resolve_top()
    assert bears.zone is Zone.GRAVEYARD, "3 damage on a 2/2 (CR 704.5g)"


def test_an_instant_may_still_target_a_player():
    """Emrakul gives its controller nothing; only the permanent is protected."""
    scenario = emrakul_on_bobs_board().build()
    scenario.start_at(Step.PRECOMBAT_MAIN)

    (mountain,) = scenario.untapped_sources("Mountain", username="alice")
    scenario.cast_and_resolve("Lightning Bolt", mountain, targets=["bob"])

    assert scenario.player("bob").life == 17


# -- CR 702.16f: blocking --------------------------------------------------


def test_protection_from_instants_can_never_refuse_a_block():
    """CR 702.16f refuses blockers "that have the stated quality", and no
    creature is ever an instant, so this protection is inert in combat.

    The block below is legal for that reason, not because the engine checked:
    `machines/combat.py` does not read protection at all. See
    `docs/engine-coverage.md`.
    """
    scenario = (
        Scenario()
        .manual_turn_based_actions()
        .player("bob", library=["Island"], battlefield=["Emrakul, the Promised End"])
        .player("alice", library=["Plains"], battlefield=["Serra Angel"])
        .build()
    )
    scenario.start_at(Step.DECLARE_ATTACKERS)
    emrakul = scenario.creature("Emrakul, the Promised End", "bob")
    angel = scenario.creature("Serra Angel", "alice")
    emrakul.summoning_sick = False

    scenario.attack_with(emrakul, defending="alice")
    scenario.advance()

    assert scenario.game.can_block(angel, emrakul), "flying answers flying (CR 702.9b)"


# -- what protection still cannot do here ----------------------------------


def test_announcing_a_protected_target_is_refused_as_the_spell_is_cast():
    """CR 601.2c: an illegal target is refused then, not left to fizzle later."""
    scenario = emrakul_on_bobs_board().build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    emrakul = scenario.creature("Emrakul, the Promised End", "bob")

    with pytest.raises(ValueError, match="protection"):
        scenario.cast("Lightning Bolt", username="alice", targets=[emrakul])


def test_damage_from_an_instant_source_is_prevented():
    """CR 702.16e: even damage that never targeted is prevented.

    "Any damage that would be dealt by sources that have the stated quality to
    a permanent or player with protection is prevented." Nothing in that
    sentence mentions targeting, so this deals the damage through
    `Game.deal_damage` directly rather than by casting anything - CR 702.16b's
    announcement refusal is a different test above, and routing through a cast
    would only ever exercise that one.

    What the damage needs is a *source*, because protection checks a quality
    and an anonymous source has none to check. CR 702.16a: "If the quality is a
    card type ... the ability applies ... to any sources not on the battlefield
    that are of that card type" - so alice's Lightning Bolt, a real instant
    card sitting in her hand, is exactly the kind of source CR 702.16e names,
    and it is the object CR 120.1 would call the source of the damage anyway.
    """
    scenario = emrakul_on_bobs_board().build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    emrakul = scenario.creature("Emrakul, the Promised End", "bob")
    bolt = scenario.find("Lightning Bolt", Zone.HAND, "alice")
    assert "Instant" in bolt.card.type_line

    scenario.game.deal_damage(emrakul, 3, source=bolt)

    assert emrakul.damage == 0


def test_a_player_can_have_protection_too():
    """CR 702.16b covers "a permanent *or player* with protection".

    Runed Halo is **cast** rather than staged onto the battlefield, and that is
    load-bearing: "As this enchantment enters, choose a card name" is a
    CR 614.12a replacement effect, and CR 614.12a puts the choice *before* the
    permanent enters. The scenario harness's staged battlefield skips
    `Game.enter_the_battlefield`, so a staged Halo is a Halo that was never
    asked, and it names nothing to have protection from.
    """
    scenario = (
        Scenario()
        .manual_turn_based_actions()
        .player("bob", hand=["Runed Halo"], battlefield=["Plains", "Plains"])
        .player("alice", hand=["Lightning Bolt"], battlefield=["Mountain"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    sources = scenario.untapped_sources("Plains", "Plains", username="bob")
    scenario.will_choose("Lightning Bolt", username="bob", source="Runed Halo")
    scenario.cast_and_resolve("Runed Halo", *sources, username="bob")

    assert (
        scenario.game.protection_refusal(scenario.player("bob"), card("Lightning Bolt")) is not None
    )
    assert scenario.game.protection_refusal(scenario.player("bob"), card("Shock")) is None, (
        "the chosen name is one name, not every red spell (CR 702.16a)"
    )


# -- protection from spells (Emrakul, the World Anew) ----------------------
#
# CR 702.16a: the quality "can be any characteristic value or information" -
# not only a colour or a card type. "Spell" is CR 112.1's own definition ("A
# spell is a card on the stack"), never one of CR 205.2a's card types, so the
# card-type extension that lets "protection from instants" reach a source
# sitting anywhere (`Game.source_has_quality`'s own "any sources not on the
# battlefield" clause) never applies here: a source only carries this quality
# while it actually is a spell, on the stack, right now - never while it
# sits in a hand or graveyard, and never for an ability, whose own source is
# always a permanent rather than a spell (CR 702.16b's own second half:
# "abilities from a source with the stated quality").


def emrakul_world_anew_on_bobs_board() -> Scenario:
    return (
        Scenario()
        .manual_turn_based_actions()
        .player(
            "alice",
            hand=["Lightning Bolt"],
            battlefield=["Icy Manipulator", "Mountain", "Mountain"],
        )
        .player("bob", library=["Island"], battlefield=["Emrakul, the World Anew"])
    )


def test_the_spells_quality_is_read_off_the_oracle_text():
    assert protection_qualities(card("Emrakul, the World Anew")) == [
        "spells",
        "permanents that were cast this turn",
    ]


def test_a_spell_that_targets_it_is_not_a_legal_target():
    scenario = emrakul_world_anew_on_bobs_board().build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    emrakul = scenario.creature("Emrakul, the World Anew", "bob")

    with pytest.raises(ValueError, match="protection from spells"):
        scenario.cast("Lightning Bolt", username="alice", targets=[emrakul])


def test_the_resolution_recheck_does_not_block_an_abilitys_target():
    """Icy Manipulator's `{1}, {T}: Tap target artifact, creature, or land.`
    comes from a permanent, never a spell - `Game._source_card_of` reads the
    ability's *source* (Icy Manipulator itself), not any zone the ability
    sits in, so "protection from spells" never reaches it."""
    scenario = emrakul_world_anew_on_bobs_board().build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    emrakul = scenario.creature("Emrakul, the World Anew", "bob")
    icy = scenario.find("Icy Manipulator", Zone.BATTLEFIELD, "alice")
    (mountain,) = scenario.untapped_sources("Mountain", username="alice")

    ability = scenario.activate(icy, mountain, targets=[emrakul])

    assert ability is not None
    assert scenario.game.why_cannot_target(ability, emrakul) is None
    scenario.resolve_top()
    assert emrakul.tapped


def test_damage_from_a_spell_still_on_the_stack_is_prevented():
    """CR 702.16e - and, unlike "protection from instants", only while the
    source genuinely is a spell right now."""
    scenario = emrakul_world_anew_on_bobs_board().build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    emrakul = scenario.creature("Emrakul, the World Anew", "bob")
    (mountain,) = scenario.untapped_sources("Mountain", username="alice")
    bolt = scenario.cast_onto_stack("Lightning Bolt", mountain, targets=["bob"])
    assert bolt.zone is Zone.STACK

    scenario.game.deal_damage(emrakul, 3, source=bolt)

    assert emrakul.damage == 0


def test_damage_from_the_same_card_once_it_has_resolved_is_not_prevented():
    """The same card, in the graveyard once it resolves, is no longer a
    spell and no longer carries the quality - "protection from spells" is
    not "protection from spell cards."""
    scenario = emrakul_world_anew_on_bobs_board().build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    emrakul = scenario.creature("Emrakul, the World Anew", "bob")
    (mountain,) = scenario.untapped_sources("Mountain", username="alice")
    bolt = scenario.cast_and_resolve("Lightning Bolt", mountain, targets=["bob"])
    assert bolt.zone is Zone.GRAVEYARD

    scenario.game.deal_damage(emrakul, 3, source=bolt)

    assert emrakul.damage == 3


# -- protection from permanents that were cast this turn (Emrakul, the
# World Anew's other protection quality) -----------------------------------
#
# CR 400.7d: "An ability of a permanent can reference information about the
# spell that became that permanent as it resolved" - the rules precedent for
# tracking this fact at all. CR 400.7's own "new object" rule is what makes a
# flickered or reanimated permanent stop counting, whatever turn any of that
# happened on - a token (CR 111.1) or a permanent an effect merely puts onto
# the battlefield (reanimation) was never cast at all. `Game.was_cast_this_
# turn` answers all of this off `Game.cast_record_of` (re-keyed onto the
# permanent as it resolves, left behind by any *later* zone change) and
# `Game.spells_cast_this_turn` (reset every turn).


def _next_turn(scenario: Scenario) -> None:
    turns = scenario.turn.turns_taken
    while scenario.turn.turns_taken == turns:
        scenario.advance()
        while not scenario.game.stack_is_empty:
            scenario.resolve_top()


def test_a_creature_cast_this_turn_was_cast_this_turn():
    scenario = (
        Scenario()
        .manual_turn_based_actions()
        .player("alice", hand=["Grizzly Bears"], battlefield=["Forest", "Forest"])
        .player("bob")
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    sources = scenario.untapped_sources("Forest", "Forest")

    bears = scenario.cast_and_resolve("Grizzly Bears", *sources)

    assert scenario.game.was_cast_this_turn(bears) is True


def test_the_same_creature_no_longer_counts_once_the_turn_changes():
    scenario = (
        Scenario()
        .manual_turn_based_actions()
        .player("alice", hand=["Grizzly Bears"], battlefield=["Forest", "Forest"])
        .player("bob")
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    sources = scenario.untapped_sources("Forest", "Forest")
    bears = scenario.cast_and_resolve("Grizzly Bears", *sources)
    assert scenario.game.was_cast_this_turn(bears) is True

    _next_turn(scenario)

    assert scenario.game.was_cast_this_turn(bears) is False


def test_a_permanent_already_on_the_battlefield_was_never_cast():
    """The plain baseline every other scenario in this file already relies
    on: a permanent staged directly onto the battlefield - exactly how a
    token or a reanimated creature (put onto the battlefield by an effect,
    never cast) enters - carries no cast record and no `spells_cast_this_
    turn` entry at all."""
    scenario = Scenario().player("alice", battlefield=["Grizzly Bears"]).player("bob").build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    bears = scenario.creature("Grizzly Bears", "alice")

    assert scenario.game.was_cast_this_turn(bears) is False


def test_a_created_token_is_not_cast_either():
    """CR 111.1: "A token is a marker used to represent any permanent that
    isn't represented by a card" - Raise the Alarm's own two Soldiers enter
    without ever being cast (only the sorcery that creates them is)."""
    scenario = (
        Scenario()
        .manual_turn_based_actions()
        .player("alice", hand=["Raise the Alarm"], battlefield=["Plains", "Plains"])
        .player("bob")
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    sources = scenario.untapped_sources("Plains", "Plains")

    scenario.cast_and_resolve("Raise the Alarm", *sources)
    soldiers = [
        state
        for state in scenario.game.battlefield
        if state.name == "Soldier Token" and state.controller == "alice"
    ]

    assert len(soldiers) == 2
    assert all(scenario.game.was_cast_this_turn(soldier) is False for soldier in soldiers)


def test_a_flickered_permanent_is_a_new_object_and_no_longer_counts():
    """CR 400.7: the permanent Ephemerate returns is a new object, even
    though it re-enters in the very turn it was cast."""
    scenario = (
        Scenario()
        .manual_turn_based_actions()
        .player(
            "alice",
            hand=["Grizzly Bears", "Ephemerate"],
            battlefield=["Forest", "Forest", "Plains"],
        )
        .player("bob")
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    (forest1, forest2) = scenario.untapped_sources("Forest", "Forest")
    bears = scenario.cast_and_resolve("Grizzly Bears", forest1, forest2)
    assert scenario.game.was_cast_this_turn(bears) is True

    (plains,) = scenario.untapped_sources("Plains")
    scenario.cast_and_resolve("Ephemerate", plains, targets=[bears])

    assert scenario.game.was_cast_this_turn(bears) is False


def test_damage_from_a_permanent_cast_this_turn_is_prevented():
    """CR 702.16e, the same untargeted-damage shape the "protection from
    spells" section above already exercises."""
    scenario = (
        Scenario()
        .manual_turn_based_actions()
        .player("bob", hand=["Grizzly Bears"], battlefield=["Forest", "Forest"])
        .player("alice", library=["Island"], battlefield=["Emrakul, the World Anew"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    emrakul = scenario.creature("Emrakul, the World Anew", "alice")
    sources = scenario.untapped_sources("Forest", "Forest", username="bob")
    bears = scenario.cast_and_resolve("Grizzly Bears", *sources, username="bob")

    scenario.game.deal_damage(emrakul, 3, source=bears)

    assert emrakul.damage == 0


def test_damage_from_the_same_creature_next_turn_is_not_prevented():
    scenario = (
        Scenario()
        .manual_turn_based_actions()
        .player("bob", hand=["Grizzly Bears"], battlefield=["Forest", "Forest"])
        .player("alice", library=["Island"], battlefield=["Emrakul, the World Anew"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    emrakul = scenario.creature("Emrakul, the World Anew", "alice")
    sources = scenario.untapped_sources("Forest", "Forest", username="bob")
    bears = scenario.cast_and_resolve("Grizzly Bears", *sources, username="bob")

    _next_turn(scenario)

    scenario.game.deal_damage(emrakul, 3, source=bears)

    assert emrakul.damage == 3


def test_protection_quality_against_reads_cast_this_turn_for_blocking_and_attachment():
    """CR 702.16f (blocking) and CR 702.16c/d (enchanting, equipping) all
    share `Game.protection_quality_against` with the damage half (CR
    702.16e) - proven directly against a real cast creature, since all four
    ask the identical question of the identical live `CardState` source
    rather than growing four separate readings of the same fact."""
    scenario = (
        Scenario()
        .manual_turn_based_actions()
        .player("bob", hand=["Grizzly Bears"], battlefield=["Forest", "Forest"])
        .player("alice", library=["Island"], battlefield=["Emrakul, the World Anew"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    emrakul = scenario.creature("Emrakul, the World Anew", "alice")
    sources = scenario.untapped_sources("Forest", "Forest", username="bob")
    bears = scenario.cast_and_resolve("Grizzly Bears", *sources, username="bob")

    assert scenario.game.protection_quality_against(emrakul, bears) is not None

    _next_turn(scenario)

    assert scenario.game.protection_quality_against(emrakul, bears) is None


def test_a_permanent_cast_this_turn_cannot_target_it_with_an_ability():
    """CR 702.16b's ability half: an activated ability's source carries
    this quality exactly when the permanent bearing it does - Icy
    Manipulator is an artifact, so CR 302.6's summoning sickness (creatures
    only) never stops it activating the very turn it is cast."""
    scenario = (
        Scenario()
        .manual_turn_based_actions()
        .player(
            "bob",
            hand=["Icy Manipulator"],
            battlefield=["Mountain", "Mountain", "Mountain", "Mountain", "Mountain"],
        )
        .player("alice", library=["Island"], battlefield=["Emrakul, the World Anew"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    emrakul = scenario.creature("Emrakul, the World Anew", "alice")
    sources = scenario.untapped_sources(
        "Mountain", "Mountain", "Mountain", "Mountain", username="bob"
    )
    icy = scenario.cast_and_resolve("Icy Manipulator", *sources, username="bob")
    assert scenario.game.was_cast_this_turn(icy) is True

    (last_mountain,) = scenario.untapped_sources("Mountain", username="bob")
    ability = scenario.activate(icy, last_mountain, username="bob", targets=[emrakul])

    assert ability is not None
    assert scenario.game.why_cannot_target(ability, emrakul) is not None


def test_the_same_permanent_can_target_it_once_it_is_no_longer_cast_this_turn():
    scenario = (
        Scenario()
        .manual_turn_based_actions()
        .player(
            "bob",
            hand=["Icy Manipulator"],
            battlefield=["Mountain", "Mountain", "Mountain", "Mountain", "Mountain"],
        )
        .player("alice", library=["Island"], battlefield=["Emrakul, the World Anew"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    emrakul = scenario.creature("Emrakul, the World Anew", "alice")
    sources = scenario.untapped_sources(
        "Mountain", "Mountain", "Mountain", "Mountain", username="bob"
    )
    icy = scenario.cast_and_resolve("Icy Manipulator", *sources, username="bob")

    _next_turn(scenario)
    _next_turn(scenario)
    scenario.start_at(Step.PRECOMBAT_MAIN)
    (mountain,) = scenario.untapped_sources("Mountain", username="bob")
    ability = scenario.activate(icy, mountain, username="bob", targets=[emrakul])

    assert ability is not None
    assert scenario.game.why_cannot_target(ability, emrakul) is None


# -- protection is a permanent's, CR 702.16b/110.1/113.6 ---------------------


def _emrakul_spell_on_the_stack() -> tuple[Scenario, CardState]:
    scenario = (
        Scenario()
        .manual_turn_based_actions()
        .player("alice", hand=["Emrakul, the Promised End"], battlefield=["Wastes"] * 13)
        .player("bob", hand=["Consign to Memory"], battlefield=["Island"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    emrakul = scenario.cast_onto_stack("Emrakul, the Promised End", username="alice", auto=True)
    scenario.pass_priority("alice")
    return scenario, emrakul


def test_consign_to_memory_counters_emrakul_while_it_is_a_spell():
    """CR 702.16b protects a permanent; a spell on the stack is not one (CR 110.1)."""
    scenario, emrakul = _emrakul_spell_on_the_stack()
    (island,) = scenario.untapped_sources("Island", username="bob")
    scenario.cast_and_resolve("Consign to Memory", island, username="bob", targets=[emrakul])
    assert emrakul.zone is Zone.GRAVEYARD


def test_emrakul_on_the_stack_is_a_consign_candidate():
    scenario, emrakul = _emrakul_spell_on_the_stack()
    consign = scenario.find("Consign to Memory", Zone.HAND, "bob")
    candidates = {
        candidate
        for action in legal_actions(scenario.game, "bob")
        if action.kind is ActionKind.CAST and action.card_id == consign.id
        for slot in action.target_slots
        for candidate in slot.candidates
    }
    assert emrakul.id in candidates


def test_protection_does_not_follow_a_card_into_the_graveyard():
    """CR 113.6: Progenitus' protection functions only on the battlefield."""
    scenario = (
        Scenario()
        .manual_turn_based_actions()
        .player("alice", hand=["Raise Dead"], battlefield=["Swamp"], graveyard=["Progenitus"])
        .player("bob")
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    progenitus = scenario.find("Progenitus", Zone.GRAVEYARD, "alice")
    (swamp,) = scenario.untapped_sources("Swamp", username="alice")
    scenario.cast_and_resolve("Raise Dead", swamp, username="alice", targets=[progenitus])
    assert progenitus.zone is Zone.HAND


def test_fatal_push_still_cannot_target_emrakul_on_the_battlefield():
    """Pins the protection message, not Fatal Push's mana value check."""
    scenario = (
        Scenario()
        .manual_turn_based_actions()
        .player("alice", hand=["Fatal Push"], battlefield=["Swamp"])
        .player("bob", battlefield=["Emrakul, the Promised End"])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    emrakul = scenario.creature("Emrakul, the Promised End", "bob")
    (swamp,) = scenario.untapped_sources("Swamp", username="alice")
    with pytest.raises(ValueError, match="protection from instants"):
        scenario.cast_and_resolve("Fatal Push", swamp, username="alice", targets=[emrakul])


def test_on_battlefield_only_for_battlefield_cards():
    scenario = (
        Scenario()
        .manual_turn_based_actions()
        .player(
            "alice",
            graveyard=["Grizzly Bears"],
            exile=["Grizzly Bears"],
            battlefield=["Grizzly Bears", "Forest"],
            hand=["Grizzly Bears", "Giant Growth"],
        )
        .player("bob")
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    for zone in (Zone.HAND, Zone.GRAVEYARD, Zone.EXILE):
        assert not on_battlefield(scenario.find("Grizzly Bears", zone, "alice"))
    assert on_battlefield(scenario.creature("Grizzly Bears", "alice"))
    (forest,) = scenario.untapped_sources("Forest", username="alice")
    giant_growth = scenario.cast_onto_stack(
        "Giant Growth",
        forest,
        username="alice",
        targets=[scenario.creature("Grizzly Bears", "alice")],
    )
    assert giant_growth.zone is Zone.STACK
    assert not on_battlefield(giant_growth)
    assert not on_battlefield(scenario.player("alice"))


@pytest.mark.parametrize(
    ("name", "spell", "land"),
    [
        ("Emrakul, the Aeons Torn", "Lightning Bolt", "Mountain"),
        ("Emrakul, the Promised End", "Lightning Bolt", "Mountain"),
        ("Sanctifier en-Vec", "Lightning Bolt", "Mountain"),
        ("Striped Riverwinder", "Lightning Bolt", "Mountain"),
    ],
)
def test_every_printed_protection_or_hexproof_refuses_the_target(name: str, spell: str, land: str):
    """CR 702.16b, CR 702.11b."""
    scenario = (
        Scenario()
        .player("alice", hand=[spell], battlefield=[land])
        .player("bob", battlefield=[name])
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    target = scenario.creature(name, "bob")

    with pytest.raises(ValueError):
        scenario.cast_onto_stack(spell, auto=True, targets=[target])
    assert target.damage == 0
