"""Cards reported as broken (S-833): bounce, linked exile, recursion and taxes."""

import pytest

from magic_cards_model.machines import Step
from magic_cards_model.models import Zone
from tests.scenarios.harness import Scenario

PLAINS = ["Plains"] * 6
ISLANDS = ["Island"] * 6


def _main(scenario):
    built = scenario.build()
    built.start_at(Step.PRECOMBAT_MAIN)
    return built


def _cast(built, name, lands, count, **kwargs):
    sources = built.untapped_sources(*[lands] * count)
    return built.cast_and_resolve(name, *sources, **kwargs)


def _settle(built):
    while built.game.stack:
        built.pass_until_resolved()


def test_reflector_mage_returns_the_creature_and_bans_its_name_for_its_owner():
    built = _main(
        Scenario()
        .player("alice", hand=["Reflector Mage"], battlefield=["Plains", "Island", "Island"])
        .player("bob", battlefield=["Grizzly Bears", "Forest", "Forest"])
    )
    bears = built.find("Grizzly Bears", Zone.BATTLEFIELD)
    built.will_choose_targets(bears)
    built.cast_and_resolve("Reflector Mage", *built.untapped_sources("Plains", "Island", "Island"))
    _settle(built)

    assert bears.zone is Zone.HAND
    ban = [e for e in built.game.casting_rule_effects if e.spell_name == "Grizzly Bears"]
    assert ban and ban[0].restricted_player == "bob"
    from magic_cards_model.machines.casting import why_cannot_cast_restriction

    assert "Grizzly Bears" in why_cannot_cast_restriction(bears, "bob", built.game)
    assert why_cannot_cast_restriction(bears, "alice", built.game) is None


def test_temporary_lockdown_exiles_cheap_nonland_permanents_until_it_leaves():
    built = _main(
        Scenario()
        .player("alice", hand=["Temporary Lockdown", "Disenchant"], battlefield=PLAINS)
        .player("bob", battlefield=["Grizzly Bears", "Craw Wurm", "Forest"])
    )
    bears = built.find("Grizzly Bears", Zone.BATTLEFIELD)
    lockdown = _cast(built, "Temporary Lockdown", "Plains", 3)
    _settle(built)

    assert bears.zone is Zone.EXILE
    assert built.find("Craw Wurm", Zone.BATTLEFIELD)
    assert built.find("Forest", Zone.BATTLEFIELD)
    _cast(built, "Disenchant", "Plains", 2, targets=[lockdown])
    _settle(built)
    assert bears.zone is Zone.BATTLEFIELD


def test_ugins_binding_returns_a_permanent_you_do_not_control():
    built = _main(
        Scenario()
        .player("alice", hand=["Ugin's Binding"], battlefield=ISLANDS)
        .player("bob", battlefield=["Grizzly Bears"])
    )
    bears = built.find("Grizzly Bears", Zone.BATTLEFIELD)
    binding = built.cast_onto_stack(
        "Ugin's Binding", *built.untapped_sources(*["Island"] * 3), targets=[bears]
    )
    assert not built.game.characteristics_of(binding).colors  # devoid
    built.pass_until_resolved()

    assert bears.zone is Zone.HAND


def test_ugins_binding_in_the_graveyard_returns_every_opposing_nonland_permanent():
    built = _main(
        Scenario()
        .player(
            "alice",
            hand=["Ulamog, the Ceaseless Hunger"],
            graveyard=["Ugin's Binding"],
            battlefield=["Wastes"] * 10,
        )
        .player("bob", battlefield=["Grizzly Bears", "Craw Wurm", "Forest"])
    )
    bears = built.find("Grizzly Bears", Zone.BATTLEFIELD)
    wurm = built.find("Craw Wurm", Zone.BATTLEFIELD)
    forest = built.find("Forest", Zone.BATTLEFIELD)
    binding = built.find("Ugin's Binding", Zone.GRAVEYARD)
    built.will_choose_targets(forest, bears)
    _cast(built, "Ulamog, the Ceaseless Hunger", "Wastes", 10)
    _settle(built)

    assert binding.zone is Zone.EXILE
    assert bears.zone is Zone.HAND
    assert wurm.zone is Zone.HAND


def test_sevinnes_reclamation_returns_a_permanent_card():
    built = _main(
        Scenario().player(
            "alice",
            hand=["Sevinne's Reclamation"],
            graveyard=["Grizzly Bears"],
            battlefield=PLAINS,
        )
    )
    bears = built.find("Grizzly Bears", Zone.GRAVEYARD)
    _cast(built, "Sevinne's Reclamation", "Plains", 3, targets=[bears])

    assert bears.zone is Zone.BATTLEFIELD


def test_sevinnes_reclamation_cast_from_the_graveyard_copies_itself():
    built = _main(
        Scenario().player(
            "alice",
            graveyard=["Sevinne's Reclamation", "Grizzly Bears", "Sol Ring"],
            battlefield=PLAINS,
        )
    )
    bears = built.find("Grizzly Bears", Zone.GRAVEYARD)
    ring = built.find("Sol Ring", Zone.GRAVEYARD)
    spell = built.find("Sevinne's Reclamation", Zone.GRAVEYARD)
    built.will_choose_targets(ring)
    lands = built.untapped_sources(*["Plains"] * 5)
    casting = built.cast("Sevinne's Reclamation", from_zone=Zone.GRAVEYARD)
    casting.use_keyword("Flashback")
    casting.choose_targets([bears])
    built.pay_with(casting.begin_paying(), *lands)
    built.put_on_stack(casting)
    _settle(built)

    assert bears.zone is Zone.BATTLEFIELD
    assert bears.zone is Zone.BATTLEFIELD
    assert ring.zone is Zone.BATTLEFIELD
    assert spell.zone is Zone.EXILE


def test_defense_grid_taxes_only_spells_cast_outside_their_controllers_turn():
    built = _main(
        Scenario()
        .player(
            "alice", hand=["Opt"], library=["Plains"] * 3, battlefield=["Defense Grid", "Island"]
        )
        .player("bob", hand=["Opt"], library=["Plains"] * 3, battlefield=ISLANDS[:4])
    )
    mine = built.cast_onto_stack("Opt", *built.untapped_sources("Island", username="alice"))
    assert mine.zone is Zone.STACK
    built.pass_until_resolved()

    lands = built.untapped_sources(*["Island"] * 4, username="bob")
    built.pass_priority("alice")
    casting = built.cast("Opt", username="bob")
    payment = casting.begin_paying()
    with pytest.raises(ValueError, match=r"cannot pay \{3\}\{U\}"):
        built.pay_with(payment, lands[0])
    built.pay_with(payment, *lands[1:])
    assert built.put_on_stack(casting).zone is Zone.STACK
