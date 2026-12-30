"""Making mana and entering tapped, for the lands of docs/card_audit/listed.txt.

One table per ability, shared by every land: what each mana ability adds and
costs, and whether the land enters tapped on a given board. A land's other
abilities are tested in the file of their mechanic; a land with no mana
ability (the fetch lands) is not listed.

Rules, each read with `mise run rules:find` in the session that wrote this:

- **CR 305.6** - a land with a basic land type has "{T}: Add [mana]" for it.
- **CR 605.3b** - an activated mana ability resolves at once, without the stack.
- **CR 614.1c, 614.1d** - "As [this] enters" and "[This] enters tapped" are
  replacement effects.
"""

import pytest

from magic_cards_model.machines import Step
from magic_cards_model.models import Color, Zone
from tests.scenarios.harness import Scenario

W, U, B = Color.WHITE, Color.BLUE, Color.BLACK
R, G, C = Color.RED, Color.GREEN, Color.COLORLESS


def _typed(*lands):
    """Rows for the intrinsic mana ability of each basic land type (CR 305.6)."""
    return [(name, 0, color, 1, [], 0) for name, colors in lands for color in colors]


#: Modal double-faced cards in the list, by front name, and their land face.
BACK_FACES = {
    "Boggart Trawler": "Boggart Bog",
    "Sink into Stupor": "Soporific Springs",
    "Witch Enchanter": "Witch-Blessed Meadow",
}

#: land, ability index, colour, amount, other permanents (their mana pays the
#: cost), life lost.
MANA = [
    *_typed(
        ("Blood Crypt", (B, R)),
        ("Breeding Pool", (G, U)),
        ("Cinder Glade", (R, G)),
        ("Commercial District", (R, G)),
        ("Dryad Arbor", (G,)),
        ("Elegant Parlor", (R, W)),
        ("Forest", (G,)),
        ("Godless Shrine", (W, B)),
        ("Hallowed Fountain", (W, U)),
        ("Hedge Maze", (G, U)),
        ("Indatha Triome", (W, B, G)),
        ("Island", (U,)),
        ("Lush Portico", (G, W)),
        ("Meticulous Archive", (W, U)),
        ("Mountain", (R,)),
        ("Overgrown Tomb", (B, G)),
        ("Plains", (W,)),
        ("Raucous Theater", (B, R)),
        ("Sacred Foundry", (R, W)),
        ("Shadowy Backstreet", (W, B)),
        ("Snow-Covered Island", (U,)),
        ("Spara's Headquarters", (G, W, U)),
        ("Steam Vents", (U, R)),
        ("Stomping Ground", (R, G)),
        ("Swamp", (B,)),
        ("Temple Garden", (G, W)),
        ("Thundering Falls", (U, R)),
        ("Undercity Sewers", (U, B)),
        ("Underground Mortuary", (B, G)),
        ("Underground Sea", (U, B)),
        ("Watery Grave", (U, B)),
        ("Ziatora's Proving Ground", (B, R, G)),
        ("Gingerbread Cabin", (G,)),
    ),
    ("Abandoned Air Temple", 0, W, 1, [], 0),
    ("Abstergo Entertainment", 0, C, 1, [], 0),
    ("Abstergo Entertainment", 1, R, 1, ["Wastes"], 0),
    ("Adarkar Wastes", 0, C, 1, [], 0),
    ("Adarkar Wastes", 1, W, 1, [], 1),
    ("Adarkar Wastes", 1, U, 1, [], 1),
    ("Arena of Glory", 0, R, 1, [], 0),
    ("Arena of Glory", 1, R, 2, ["Mountain"], 0),
    ("Bleachbone Verge", 0, B, 1, [], 0),
    ("Bleachbone Verge", 1, W, 1, ["Swamp"], 0),
    ("Boggart Trawler", 0, B, 1, [], 3),
    ("Sink into Stupor", 0, U, 1, [], 3),
    ("Witch Enchanter", 0, W, 1, [], 3),
    ("Bojuka Bog", 0, B, 1, [], 0),
    ("Boseiju, Who Endures", 0, G, 1, [], 0),
    ("Boseiju, Who Shelters All", 0, C, 1, [], 2),
    ("Brushland", 0, C, 1, [], 0),
    ("Brushland", 1, G, 1, [], 1),
    ("Brushland", 1, W, 1, [], 1),
    ("Cavern of Souls", 0, C, 1, [], 0),
    ("Cephalid Coliseum", 0, U, 1, [], 1),
    ("Dalkovan Encampment", 0, W, 1, [], 0),
    ("Darkslick Shores", 0, U, 1, [], 0),
    ("Darkslick Shores", 0, B, 1, [], 0),
    ("Eldrazi Temple", 0, C, 1, [], 0),
    ("Eldrazi Temple", 1, C, 2, [], 0),
    ("Emeria, the Sky Ruin", 0, W, 1, [], 0),
    ("Fiery Islet", 0, U, 1, [], 1),
    ("Fiery Islet", 0, R, 1, [], 1),
    ("Flagstones of Trokair", 0, W, 1, [], 0),
    ("Gemstone Caverns", 0, C, 1, [], 0),
    ("Ghost Quarter", 0, C, 1, [], 0),
    ("Gloomlake Verge", 0, U, 1, [], 0),
    ("Gloomlake Verge", 1, B, 1, ["Island"], 0),
    ("Gloomlake Verge", 1, B, 1, ["Swamp"], 0),
    ("Mistrise Village", 0, U, 1, [], 0),
    # Its own ability is printed, so the Plains type's one comes after it.
    ("Mistveil Plains", 1, W, 1, [], 0),
    ("Otawara, Soaring City", 0, U, 1, [], 0),
    ("Sanctum of Ugin", 0, C, 1, [], 0),
    ("Sunbaked Canyon", 0, R, 1, [], 1),
    ("Sunbaked Canyon", 0, W, 1, [], 1),
    ("Ugin's Labyrinth", 0, C, 1, [], 0),
    ("Urza's Mine", 0, C, 1, [], 0),
    ("Urza's Power Plant", 0, C, 1, [], 0),
    ("Urza's Tower", 0, C, 1, [], 0),
    ("Valakut, the Molten Pinnacle", 0, R, 1, [], 0),
    ("Wastes", 0, C, 1, [], 0),
    ("Yavimaya Coast", 0, C, 1, [], 0),
    ("Yavimaya Coast", 1, G, 1, [], 1),
    ("Yavimaya Coast", 1, U, 1, [], 1),
]


@pytest.mark.parametrize(
    "land,index,color,amount,others,life_lost",
    MANA,
    ids=[f"{row[0]}-{row[1]}-{row[2].value}-{''.join(row[4])}" for row in MANA],
)
def test_tapping_the_land_adds_its_mana(land, index, color, amount, others, life_lost):
    face = BACK_FACES.get(land)
    held = {"hand": [land], "battlefield": others} if face else {"battlefield": [land, *others]}
    scenario = Scenario().player("alice", **held).build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    if face:  # the land face of a modal card is up only once it is played
        scenario.will_pay_the_life(True)
        source = scenario.play_land(land, face=face)
    else:
        source = scenario.find(land, Zone.BATTLEFIELD)
    paying = [scenario.find(name, Zone.BATTLEFIELD) for name in others]
    # A Verge's condition reads the board; its cost takes nothing from it.
    paying = paying if scenario.game.activated_abilities(source)[index].costs[1:] else []

    assert scenario.activate(source, *paying, index=index, color=color) is None

    assert scenario.player("alice").mana_pool.floating == {color: amount}
    assert source.tapped
    assert scenario.player("alice").life == 20 - life_lost


#: front name, land face, other lands, pay the life, enters tapped.
ENTERS = [
    *[
        (name, None, [], paid, not paid)
        for name in (
            "Blood Crypt",
            "Breeding Pool",
            "Godless Shrine",
            "Hallowed Fountain",
            "Overgrown Tomb",
            "Sacred Foundry",
            "Steam Vents",
            "Stomping Ground",
            "Temple Garden",
            "Watery Grave",
        )
        for paid in (True, False)
    ],
    *[
        (name, face, [], paid, not paid)
        for name, face in BACK_FACES.items()
        for paid in (True, False)
    ],
    *[
        (name, None, [], None, True)
        for name in (
            "Bojuka Bog",
            "Boseiju, Who Shelters All",
            "Commercial District",
            "Elegant Parlor",
            "Emeria, the Sky Ruin",
            "Hedge Maze",
            "Indatha Triome",
            "Lush Portico",
            "Meticulous Archive",
            "Mistveil Plains",
            "Raucous Theater",
            "Shadowy Backstreet",
            "Spara's Headquarters",
            "Thundering Falls",
            "Undercity Sewers",
            "Underground Mortuary",
            "Valakut, the Molten Pinnacle",
            "Ziatora's Proving Ground",
        )
    ],
    ("Abandoned Air Temple", None, [], None, True),
    ("Abandoned Air Temple", None, ["Wastes"], None, False),
    ("Arena of Glory", None, [], None, True),
    ("Arena of Glory", None, ["Mountain"], None, False),
    ("Cinder Glade", None, ["Mountain"], None, True),
    ("Cinder Glade", None, ["Mountain", "Forest"], None, False),
    ("Dalkovan Encampment", None, ["Forest"], None, True),
    ("Dalkovan Encampment", None, ["Swamp"], None, False),
    ("Dalkovan Encampment", None, ["Mountain"], None, False),
    ("Darkslick Shores", None, ["Forest"] * 2, None, False),
    ("Darkslick Shores", None, ["Forest"] * 3, None, True),
    ("Gingerbread Cabin", None, ["Forest"] * 2, None, True),
    ("Gingerbread Cabin", None, ["Forest"] * 3, None, False),
    ("Mistrise Village", None, ["Swamp"], None, True),
    ("Mistrise Village", None, ["Mountain"], None, False),
    ("Mistrise Village", None, ["Forest"], None, False),
]


@pytest.mark.parametrize(
    "name,face,others,pay,tapped",
    ENTERS,
    ids=[f"{row[0]}-{'+'.join(row[2])}-{row[3]}" for row in ENTERS],
)
def test_the_land_enters_tapped_or_untapped(name, face, others, pay, tapped):
    scenario = Scenario().player("alice", hand=[name], battlefield=others).build()
    scenario.start_at(Step.PRECOMBAT_MAIN)
    if pay is not None:
        scenario.will_pay_the_life(pay)

    land = scenario.play_land(name, face=face)

    assert land.zone is Zone.BATTLEFIELD
    assert land.tapped is tapped
    cost = 3 if face else 2
    assert scenario.player("alice").life == 20 - (cost if pay else 0)
