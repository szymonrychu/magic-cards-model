"""Which of several legal payments `auto_tap` makes: the one that leaves the
most useful mana untapped (CR 601.2g, CR 118.3c).

No rule says which source to tap, so every case here is about preference: the
least life lost, then colours the hand still needs, then no mana wasted out of a
multi-mana land, then lands with other abilities, then as few sources as possible.
"""

import pytest

from magic_cards_model.machines import Step
from magic_cards_model.machines.cost import payment
from magic_cards_model.models import Zone
from magic_cards_model.models.mana import ManaCost, own_optional_cost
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
        # "Any combination of colors" keeps every colour open, not the first.
        ("Expedition Map", ["Axebane Guardian", "Plains"], ("Shock",), ["Plains"]),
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
        # Channel works only from the hand: Otawara in play is one more Island.
        ("Expedition Map", ["Otawara, Soaring City", "Island"], (), ["Otawara, Soaring City"]),
        ("Expedition Map", ["Island", "Otawara, Soaring City"], (), ["Island"]),
        # Snow mana can pay for more, so it is spent last (CR 107.4h).
        ("Expedition Map", ["Snow-Covered Forest", "Forest"], (), ["Forest"]),
        ("Expedition Map", ["Forest", "Snow-Covered Forest"], (), ["Forest"]),
        # A colour the hand is short of is worth more than the mana a Tron
        # piece wastes, and more than keeping Tron together.
        ("Mind Stone", [*TRON, "Mountain", "Mountain"], ("Shock", "Shock"), ["Urza's Mine"]),
        ("Expedition Map", [*TRON, "Mountain"], ("Shock",), ["Urza's Mine"]),
        (
            "Solemn Simulacrum",
            [*TRON, "Forest", "Forest"],
            ("Sylvan Scrying",),
            ["Urza's Mine", "Urza's Power Plant"],
        ),
        ("Mind Stone", [*TRON, "Mountain", "Mountain"], ("Shock",), ["Urza's Mine"]),
        # A Mountain beyond what the hand asks for is spent before Tron is.
        ("Expedition Map", [*TRON, "Mountain", "Mountain"], ("Shock",), ["Mountain"]),
    ],
)
def test_auto_tap_leaves_the_most_useful_mana_open(spell, battlefield, hand, tapped):
    assert _tapped_after_casting(spell, battlefield, hand) == tapped


@pytest.mark.parametrize("life", [1, 2, 20])
@pytest.mark.parametrize(
    ("spell", "battlefield", "tapped"),
    [
        (
            "Mind Stone",
            ["Caves of Koilos", "Caves of Koilos", "Ancient Tomb"],
            ["Caves of Koilos", "Caves of Koilos"],
        ),
        (
            "Matter Reshaper",
            ["Ghost Quarter", "Wastes", "Watery Grave", "Ancient Tomb"],
            ["Ghost Quarter", "Wastes", "Watery Grave"],
        ),
        # {G/W}{G/W} read as {G}{G} hurts, read as {G}{W} does not.
        (
            "Kitchen Finks",
            ["Llanowar Wastes", "Forest", "Plains"],
            ["Forest", "Llanowar Wastes", "Plains"],
        ),
    ],
)
def test_auto_tap_loses_no_life_when_another_payment_is_free(spell, battlefield, tapped, life):
    """Ancient Tomb's damage (CR 405.6c) is never the price of tidier mana."""
    scenario = Scenario().player("alice", life=life, hand=[spell], battlefield=battlefield).build()
    scenario.start_at(Step.PRECOMBAT_MAIN)

    scenario.cast_onto_stack(spell, username="alice", auto=True)

    permanents = scenario.game.permanents_controlled_by("alice")
    assert sorted(s.name for s in permanents if s.tapped) == tapped
    assert scenario.player("alice").life == life


@pytest.mark.parametrize("life", [1, 20])
def test_auto_tap_counts_the_damage_of_a_becomes_tapped_trigger(life):
    """City of Brass hurts by a triggered ability, not by its mana ability."""
    scenario = (
        Scenario()
        .player(
            "alice",
            life=life,
            hand=["Expedition Map"],
            battlefield=["City of Brass", "Castle Locthwain"],
        )
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)

    scenario.cast_onto_stack("Expedition Map", username="alice", auto=True)

    permanents = scenario.game.permanents_controlled_by("alice")
    assert [s.name for s in permanents if s.tapped] == ["Castle Locthwain"]


@pytest.mark.parametrize(
    ("cost", "battlefield", "life"),
    [
        ("{3}{W/P}", ["Mana Confluence", "City of Brass", "City of Brass"], 4),
        ("{7}{B/P}", ["City of Brass"] * 7, 3),
    ],
)
def test_becomes_tapped_damage_takes_no_life_from_a_phyrexian_symbol(
    cost, battlefield, life, monkeypatch
):
    """The trigger resolves after the cost is paid (CR 603.3), so it never
    sends the payment to the exhaustive solver."""
    scenario = Scenario().player("alice", life=life, battlefield=battlefield).build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    sources = scenario.game.permanents_controlled_by("alice")
    monkeypatch.setattr(payment, "_solve_auto_tap_brute_force", pytest.fail)

    plan = payment.plan_mana_payment(
        ManaCost.try_parse(cost),
        sources,
        game=scenario.game,
        payer="alice",
        candidate_scan=payment.mana_candidate_scan(
            sources, game=scenario.game, payer="alice", include_life_paid=True
        ),
    )

    assert len(plan) == len(battlefield)


def test_auto_tap_still_pays_with_ancient_tomb_when_nothing_else_can():
    scenario = Scenario().player("alice", hand=["Mind Stone"], battlefield=["Ancient Tomb"]).build()
    scenario.start_at(Step.PRECOMBAT_MAIN)

    scenario.cast_onto_stack("Mind Stone", username="alice", auto=True)

    assert scenario.player("alice").life == 18


def _planned(scenario, spell: str, zone: Zone, mana_cost: str) -> list:
    card = scenario.find(spell, zone, "alice")
    (action,) = [
        action
        for action in scenario.game.legal_actions("alice")
        if action.card_id == card.id and action.mana_cost == mana_cost
    ]
    return [entry.card_id for entry in action.pays_with]


def test_a_second_copy_in_hand_keeps_its_colour_open_in_plan_and_payment_alike():
    """The spell being cast is in hand for `legal_actions` and on the stack for
    `auto_tap` (CR 601.2a). The other copy is in hand for both."""
    scenario = (
        Scenario()
        .player(
            "alice",
            hand=["Bonecrusher Giant"] * 2,
            battlefield=["Mountain"] * 3 + ["Swamp"] * 2,
        )
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    planned = _planned(scenario, "Bonecrusher Giant", Zone.HAND, "{2}{R}")

    scenario.cast_onto_stack("Bonecrusher Giant", username="alice", auto=True)

    tapped = [s for s in scenario.game.permanents_controlled_by("alice") if s.tapped]
    assert {s.id for s in tapped} == set(planned)
    assert sorted(s.name for s in tapped) == ["Mountain", "Swamp", "Swamp"]


def test_a_flashback_cast_keeps_the_colour_of_the_copy_in_hand_open():
    scenario = (
        Scenario()
        .player(
            "alice",
            hand=["Faithless Looting"],
            graveyard=["Faithless Looting"],
            battlefield=["Mountain", "Mountain", "Swamp", "Swamp"],
        )
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)
    planned = _planned(scenario, "Faithless Looting", Zone.GRAVEYARD, "{2}{R}")

    casting = scenario.cast("Faithless Looting", from_zone=Zone.GRAVEYARD)
    casting.use_keyword("Flashback")
    payment = casting.determine_cost()
    payment.auto_tap(scenario.game.permanents_controlled_by("alice"))

    names = {s.id: s.name for s in scenario.game.permanents_controlled_by("alice")}
    assert set(payment.tapped_for_mana) == set(planned)
    assert sorted(names[id_] for id_ in planned) == ["Mountain", "Swamp", "Swamp"]


@pytest.mark.parametrize(
    ("spell", "battlefield", "hand", "tapped"),
    [
        # "When you cast this spell, you may pay {C}."
        (
            "Vile Redeemer",
            ["Forest", "Mountain", "Swamp", "Wastes"],
            (),
            ["Forest", "Mountain", "Swamp"],
        ),
        # The trigger's {C} and the hand's {R} both stay open.
        (
            "Vile Redeemer",
            ["Forest", "Mountain", "Swamp", "Wastes", "Wastes"],
            ("Shock",),
            ["Forest", "Swamp", "Wastes"],
        ),
        # Only one of them can: the trigger comes first.
        (
            "Vile Redeemer",
            ["Forest", "Island", "Mountain", "Wastes"],
            ("Shock",),
            ["Forest", "Island", "Mountain"],
        ),
        # "When you cast this spell, you may pay {1}{C}."
        (
            "Eldrazi Obligator",
            ["Mountain", "Island", "Swamp", "Wastes", "Wastes"],
            (),
            ["Mountain", "Swamp", "Wastes"],
        ),
        # One land short of {1}{C}: the hand's colour is what counts.
        (
            "Eldrazi Obligator",
            ["Mountain", "Mountain", "Swamp", "Wastes"],
            ("Shock",),
            ["Mountain", "Swamp", "Wastes"],
        ),
        # The cast itself comes first, and so does the caster's life.
        ("Vile Redeemer", ["Forest", "Wastes", "Wastes"], (), ["Forest", "Wastes", "Wastes"]),
        (
            "Vile Redeemer",
            ["Forest", "Wastes", "Wastes", "City of Brass"],
            (),
            ["Forest", "Wastes", "Wastes"],
        ),
        # An enters trigger's payment counts too, in an amount of mana.
        (
            "Itzquinth, Firstborn of Gishath",
            ["Mountain", "Forest", "Urza's Tower", "Urza's Mine"],
            (),
            ["Forest", "Mountain"],
        ),
    ],
)
def test_auto_tap_keeps_the_spells_own_optional_trigger_cost_payable(
    spell, battlefield, hand, tapped
):
    scenario = Scenario().player("alice", hand=[spell, *hand], battlefield=battlefield).build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    card = scenario.find(spell, Zone.HAND, "alice")
    (planned,) = {
        frozenset(entry.card_id for entry in action.pays_with)
        for action in scenario.game.legal_actions("alice")
        if action.card_id == card.id and action.pays_with
    }

    scenario.cast_onto_stack(spell, username="alice", auto=True)

    paid = [s for s in scenario.game.permanents_controlled_by("alice") if s.tapped]
    assert sorted(s.name for s in paid) == tapped
    assert {s.id for s in paid} == planned
    assert scenario.player("alice").life == 20


@pytest.mark.parametrize(
    ("text", "cost"),
    [
        ("When this creature enters, you may pay {2}. If you don't, blight 2.", "{2}"),
        ("Whenever Zoraline enters or attacks, you may pay {W}{B} and 2 life.", "{W}{B}"),
        # Another object's trigger, a later turn's payment, and not mana.
        ("Whenever another artifact you control enters, you may pay {2}.", None),
        ("When Koya enters, draw a card. At the next end step, you may pay {3}{B}.", None),
        ("When this creature enters, you may pay {E}{E}.", None),
    ],
)
def test_which_optional_trigger_costs_are_the_spells_own(text, cost):
    assert own_optional_cost(text) == (cost and ManaCost.parse(cost))


@pytest.mark.parametrize(
    ("forests", "tapped", "triggers"),
    [
        # "if {C} wasn't spent to cast it": the Wastes stays out of the cost.
        (4, ["Forest"] * 4, ["Wumpus Aberration's triggered ability"]),
        # Without a fourth coloured source the spell is still paid.
        (3, ["Forest"] * 3 + ["Wastes"], []),
    ],
)
def test_auto_tap_leaves_out_the_mana_the_cast_trigger_wants_unspent(forests, tapped, triggers):
    scenario = (
        Scenario()
        .player("alice", hand=["Wumpus Aberration"], battlefield=["Wastes", *["Forest"] * forests])
        .player("bob")
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)

    scenario.cast_onto_stack("Wumpus Aberration", username="alice", auto=True)

    alice = scenario.game.permanents_controlled_by("alice")
    assert sorted(s.name for s in alice if s.tapped) == tapped
    assert scenario.stack_names()[1:] == triggers


def test_auto_tap_taps_forests_before_dryad_arbor():
    """Dryad Arbor is a land creature: tapping it costs an attacker or blocker."""
    scenario = (
        Scenario()
        .player("alice", hand=["Grizzly Bears"], battlefield=["Dryad Arbor", "Forest", "Forest"])
        .player("bob")
        .build()
    )
    scenario.start_at(Step.PRECOMBAT_MAIN)

    scenario.cast_onto_stack("Grizzly Bears", username="alice", auto=True)

    alice = scenario.game.permanents_controlled_by("alice")
    assert sorted(s.name for s in alice if s.tapped) == ["Forest", "Forest"]
