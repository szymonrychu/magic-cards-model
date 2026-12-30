from __future__ import annotations

import functools
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Literal, NamedTuple
from uuid import UUID

from magic_cards_model.phrases import with_indefinite_article
from magic_cards_model.text_norm import collapsed

from ...clauses.loader import static_builders
from ...data.creature_types import creature_types
from ...data.subtypes import canonical_subtype, subtype_vocabulary
from ...models.card import Color, Supertype, Type
from ...models.card_state import (
    CANT_BECOME_UNTAPPED_TEXT,
    CANT_HAVE_COUNTERS_TEXT,
    CardState,
    ChoiceKind,
)
from ...numbers import COUNT, parse_count, where_x_pattern
from ..abilities import (
    ActivatedAbility,
    _split_top_level_sentences,
    layer_readable_sentences,
    leveler_lines,
    parse_granted_ability_lines,
    self_normalized_effect_text,
    station_creature_threshold,
)
from ..abilities import (
    _is_activated_mana_ability as is_activated_mana_ability,
)
from ..combat import (
    ASSIGN_AS_THOUGH_UNBLOCKED_TEXT,
    ASSIGNS_DAMAGE_AS_THOUGH_POSITIVE_TEXT,
    ASSIGNS_DAMAGE_AS_TOUGHNESS_TEXT,
    ATTACK_WITHOUT_DEFENDER_TEXT,
    Keyword,
    _parse_creature_description,
    block_exception_keyword,
)
from ..designations import split_as_long_as, split_unless
from ..ep02_r2_cards_in_zone_counts import attached_pump_per_zone_count, static_zone_count

if TYPE_CHECKING:
    from ...models.game import Game
from ..attached_restrictions import parse_attached_compound_grant
from ..conditions.cast_record import reads_cast_record
from ..game_rule_statics import parse_opponents_lose_keyword
from ._common import BASIC_LAND_TYPES
from .attached_grants import attached_quoted_texts, parse_attached_sentence
from .group_grants import equipment_by_mana_value_group
from .model import DOESNT_UNTAP_TEXT
from .quoted_grants import group_quoted_grant_of, parse_group_quoted_sentence


#: What the effect does to one object it applies to. Pure: returns a new
#: `Characteristics`, never edits the one it was handed.
def activated_ability_lines(
    lines: Iterable[str], name: str, *, include_mana: bool = True, loyalty: bool = True
) -> tuple[str, ...]:
    """The activated abilities (CR 602.1) among an object's ability `lines`,
    each with its own name rewritten to "this permanent" (CR 201.5b) - the form
    it takes once another object has it, since the self-reference then means
    the object that has the ability, not the card it was printed on.

    What "has all activated abilities of ..." (CR 613.1f) copies: the whole
    ability, cost and effect together, and nothing that is not an activated
    ability (a static, a triggered ability, a keyword line). `loyalty=False`
    leaves out loyalty abilities (CR 606.2): Scheming Fence's "except for
    loyalty abilities".
    """
    found: list[str] = []
    for line in lines:
        if any(
            isinstance(ability, ActivatedAbility)
            and (include_mana or not is_activated_mana_ability(ability))
            and (loyalty or ability.loyalty is None)
            for ability in parse_granted_ability_lines([line])
        ):
            found.append(self_normalized_effect_text(name, line))
    return tuple(dict.fromkeys(found))


def printed_characteristics(
    state: CardState, counters: Mapping[str, int] | None = None
) -> Characteristics:
    """A permanent's characteristics before any continuous effect applies.

    Straight off the Scryfall printing. For an ordinary permanent the copiable
    values layer 1 works on (CR 613.1a, CR 707.2) are just what is printed on
    the card, so this is where layer 2 onwards starts from.

    `counters` defaults to the counters on the permanent itself (CR 122.1); pass
    a mapping to override them, which is what lets a caller ask "what would this
    be with two more +1/+1 counters" without touching the board.

    A face-down permanent is the exception, and it belongs here rather than in a
    later layer: CR 613.2b makes layer 1b "face-down spells and permanents have
    their characteristics modified as defined in rule 708.2", and CR 708.2 makes
    the listed characteristics *copiable* values. So a face-down permanent starts
    from its listed set, not from the printing, and everything layer 2 onwards
    does applies on top of that.
    """
    card = state.card
    on_the_permanent = state.counters.as_dict() if counters is None else dict(counters)
    face_down = state.face_down_characteristics
    if face_down is not None:
        return Characteristics(
            card_id=state.id,
            name=face_down.name,
            # CR 202.3a: no mana cost means a mana value of 0. The card's own
            # cmc is not it - that is the printing, which CR 708.2 says this
            # object does not have while it is face down.
            mana_value=0,
            controller=state.stored_controller,
            owner=state.owner,
            # CR 708.2 leaves it with *no* characteristics beyond those listed,
            # so there are no supertypes and no colors to carry over either.
            supertypes=(),
            types=tuple(face_down.types),
            subtypes=tuple(face_down.subtypes),
            colors=(),
            # Disguise lists ward {2} (CR 702.168b) where morph lists nothing
            # (CR 702.37c). It is a listed characteristic like any other, so it
            # has to reach the board as an ability line, not be dropped because
            # the model happens to keep it in a separate field.
            abilities=(tuple(_ability_lines(face_down.oracle_text)) + tuple(face_down.keywords)),
            power=face_down.power,
            toughness=face_down.toughness,
            counters=on_the_permanent,
            is_token=state.token,
            zone_change_stamp=state.zone_change_stamp,
            attached_to=state.attached_to,
            paired_with=state.paired_with,
            transformed=state.transformed,
            tapped=state.tapped,
        )
    # CR 712.8d/712.8e/712.8f: a double-faced permanent has only the
    # characteristics of the face that is up - the front face by default
    # (CR 712.8a, 712.8d), the back face while it is transformed (CR 712.8e),
    # the land face when an MDFC was played as one (CR 712.8f, CR 712.12).
    # `CardState.up_face` is the one place that choice is made, and every
    # characteristic here is read through the `CardState` property that
    # consults it rather than off the raw `Card`, whose top-level `power`,
    # `toughness`, `oracle_text`, `colors` and `name` are null (or the
    # combined "Front // Back" string) for a `transform` or `modal_dfc` card.
    #
    # CR 202.3b/712.8e is the single exception: mana value is "calculated using
    # the mana cost of its front face" even while the back face is up, which is
    # exactly what `CardState.mana_value` encodes.
    #
    # Power and toughness are read off the face directly rather than through
    # `CardState.power`/`.toughness`, which already fold counters in (CR 122.1a)
    # - these are the *printed* values layer 7a starts from, and CR 613.4c
    # applies the counters again in sublayer 7c.
    up_face = state.up_face
    power = _as_number(up_face.power) if up_face is not None else _as_number(card.power)
    toughness = _as_number(up_face.toughness) if up_face is not None else _as_number(card.toughness)
    prototype = state.prototype_characteristics
    if prototype is not None:
        # CR 718.3b / CR 718.2a: the alternative power and toughness are
        # copiable values, so layer 7a starts from them.
        power, toughness = prototype.power, prototype.toughness
    return Characteristics(
        card_id=state.id,
        name=state.name,
        mana_value=state.mana_value,
        controller=state.stored_controller,
        owner=state.owner,
        supertypes=tuple(state.supertypes),
        # `printed_types`, not `types`: CR 113.6c's off-battlefield grant is
        # not a copiable value (CR 707.2) - see `off_battlefield_characteristics_of`.
        types=tuple(state.printed_types),
        # The type line only: changeling's creature types are its CDA's
        # layer 4 contribution (`_changeling_effects`), not a printed value.
        subtypes=tuple(state.printed_subtypes),
        colors=tuple(state.colors),
        # CR 711.2: a leveler's striated abilities are its level symbols'
        # static abilities' to grant (`_level_symbol_effects`), not printed
        # abilities it has at every level - so only CR 711.4's unstriated
        # lines start here.
        abilities=tuple(leveler_lines(state.oracle_text, None))
        + _keyword_counter_lines(on_the_permanent),
        power=power,
        toughness=toughness,
        defense=state.printed_defense,
        loyalty=state.printed_loyalty,
        counters=on_the_permanent,
        is_token=state.token,
        zone_change_stamp=state.zone_change_stamp,
        attached_to=state.attached_to,
        paired_with=state.paired_with,
        transformed=state.transformed,
        tapped=state.tapped,
    )


def _ability_lines(oracle_text: str | None) -> list[str]:
    return [line.strip() for line in (oracle_text or "").splitlines() if line.strip()]


def _keyword_counter_lines(counters: Mapping[str, int]) -> tuple[str, ...]:
    """CR 122.1b: "A keyword counter on a permanent ... causes that object to
    gain that keyword" - Guide of Souls' own reflexive consequence puts a
    flying counter on a creature that may print no flying anywhere.

    Read as ordinary ability lines feeding straight into the same
    `keywords_in_lines` vocabulary `machines/combat.py::has_keyword` already
    reads off `Characteristics.abilities` for a static or layer-6-granted
    keyword - a keyword counter is neither of those (CR 122.1 counters are
    not continuous effects and have no layer of their own), but the reader on
    the other end cannot tell the difference and does not need to. Only a
    name `machines/combat.py`'s own `Keyword` vocabulary recognises is turned
    into a line; an invented counter name ("charge", "fate") is a counter
    CR 122.1 leaves alone and never becomes an ability.
    """
    return tuple(
        keyword.value.replace("_", " ").title()
        for keyword in Keyword
        if counters.get(keyword.value, 0) > 0
    )


def _as_number(value: str | None) -> int | None:
    """Printed P/T as a number. `*` and `1+*` are None - they need a CDA in 7a."""
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


# --------------------------------------------------------------------------
# Parsed from oracle text: pump, keyword-grant, type-change and P/T-set
# shapes (W5, W6, W7)
# --------------------------------------------------------------------------
#
# `LAYER_EFFECTS` below is a per-card registry, kept only for shapes this
# section's parser does not generalise. The sentences it runs against come from
# `machines/abilities.py`'s own ability parser (`layer_readable_sentences`),
# not a second, independent reading of raw oracle text - see `_effect_sentences`.
#
#     "Target creature gets +N/+N until end of turn."                     (CR 613.4c)
#     "Target creature gets +N/+N and gains <keyword> until end of turn." (CR 613.4c, CR 613.1f)
#     "Target creature gains <keyword> until end of turn."                (CR 613.1f, CR 113.10)
#     "Creatures you control get +N/+N."                                  (CR 613.4c, static)
#     "Creatures you control have <keyword>[, <keyword> and <keyword>]."  (CR 613.1f, static)
#     "This creature has base power and toughness N/N until end of turn." (CR 613.4b)
#     "Until your next turn, up to one target ... becomes a[n] <type>
#      creature with power and toughness each equal to its mana value."   (CR 613.1d, 613.4b, 613.6)
#
# each also read for a permanent's own "this creature" (an activated
# ability's own source, `_basking_rootwalla`'s old shape) and, for the anthem
# and indefinite-keyword-grant ones, the "other creatures you control" /
# "creatures your opponents control" variants Elesh Norn and Elesh Norn's
# keyword-granting cousins print as separate lines. The type-change/P/T-set
# pair (W6) is Karn, the Great Creator's +1 and Flexible Waterbender's
# waterbend ability - a type change plus a P/T *set* (not a modifier) is a
# different rules shape from the pump/anthem ones, which is why sublayer 7b
# (`Sublayer.SET`) rather than 7c (`Sublayer.MODIFY`) is what tells "gets
# +N/+N" and "has base power and toughness N/N" apart once both apply to the
# same creature (CR 613.4).
#
# `effects_for` tries `LAYER_EFFECTS` first and only falls back to
# `parsed_layer_effects` on a miss, so a future printing that needs an
# exception can still get an explicit row that shadows the parser.
#
# **Fail-closed.** A sentence that opens the same way one of these shapes does -
# "target creature gets", "this creature gets", "creatures you control get",
# "creatures you control have", "creatures your opponents control get/have" -
# but does not fully match is never silently dropped: `looks_like_unparsed_
# layer_effect` catches it and `effects_for` records a `LayerNotice` instead of
# producing nothing that looks identical to a card with no effect at all. Fiend
# Artisan's "for each creature card in your graveyard" and Violent Outburst's
# "... until end of turn" team-wide pump are real pool cards this parser cannot
# read, and both are exactly this case; Mosswort Bridge's "if creatures you
# control have total power 10 or greater" is not - it is an activated
# ability's own intervening condition, not the sentence's own opening words
# (see `_indefinite_keyword_grant_builder`'s own remarks), so it is correctly
# never even offered to `_LOOKS_LIKE_LAYER_EFFECT_RE`. Any other sentence -
# "Whenever ...", "Delirium — ...", a bare "Vigilance" line, Dryad of the
# Ilysian Grove's land-drop grant - is not this wave's territory at all and
# produces no notice, the same way `_dryad_of_the_ilysian_grove`'s own
# docstring already documents leaving that
# line to nobody.

#: The subjects this wave's parser reads: a spell's own target, an activated
#: or triggered ability's own source (`create_continuous_effect_of_ability`
#: calls in with `targets=[source]` when the ability names no target of its
#: own), or a triggered ability's own target - "another target creature you
#: control" (Oliphaunt's attack trigger) - which reaches here the same way a
#: spell's "target creature" does, through whatever `targets` the caller
#: resolved. "target `<adjective>` creature" (Psychotic Fury's own "target
#: **multicolored** creature") takes one optional qualifying word between
#: "target" and "creature" the same way `machines/effects.py`'s own
#: `_CONTINUOUS_PUMP_OR_KEYWORD_RE` does - this parser never re-derives who
#: was legally targeted (that already happened at CR 601.2c announcement,
#: `machines/targeting.py`'s job), it only has to recognise which *shape* of
#: sentence this is, so admitting the adjective costs nothing. "this
#: permanent" (CR 700.7) is `effects._self_normalized_effect_text`'s own
#: stand-in for a self-reference spelled out as the card's literal printed
#: name - Ruby, Daring Tracker's "Ruby gets +2/+2 until end of turn." - which
#: is why it is read here interchangeably with "this creature" rather than as
#: a separate, narrower case.
#: The noun a "target"/"another target" subject may carry - a bare
#: "creature"/"permanent", or the "creature or planeswalker" compound this
#: pool's own post-War-of-the-Spark cards print as often as the bare noun
#: (Liliana the Faultless's "another target creature or planeswalker you
#: control gains hexproof until end of turn.").
_SUBJECT_NOUN = r"(?:creature or planeswalker|creature|permanent)"
#: "Up to one target `<noun>`" (CR 115.6a: choosing zero or one of the
#: targets an instruction offers) - Liliana, the Last Hope's own "Up to one
#: target creature gets -2/-1 until your next turn." and Garruk, Veiled
#: Butcher's identically shaped "+2". `resolve_targets` has already reduced
#: this to whatever CR 601.2c/602.2b legally left, exactly as the plain
#: "target `<noun>`" case does - the prefix costs this parser nothing beyond
#: recognising the sentence, same reasoning as the adjective slot below.
_UP_TO_ONE_PREFIX = r"(?:up to one )?"
#: The qualifier a "target"/"another target"/plural-target subject may carry
#: between "target" and its noun - a single bare word (Psychotic Fury's own
#: "target **multicolored** creature"), a hyphenated one-word creature type
#: (CR 205.3m, looked up this session: "Assembly-Worker" is one word, not
#: two, and hyphenated), or the rule's one genuine two-word creature type,
#: "Time Lord" (Tegan Jovanka's own "target **attacking historic** creature"
#: is two adjectives, not a creature type, but the same shape). Lazy, so it
#: never reaches past the qualifier into the noun, "you control", or a verb
#: that happens to also be lowercase words.
_QUALIFIER = r"(?: [a-z][a-z-]*)*?"
#: The controller clause a "target"/"another target" subject may carry after
#: its noun - "you control" (Liliana the Faultless's own shape above) or "an
#: opponent controls" (Deepwater Hypnotist's own Inspired trigger: "target
#: creature an opponent controls gets -3/-0 until end of turn."). Same
#: reasoning as `_QUALIFIER`: this parser never re-derives who was legally
#: targeted, it only has to recognise the shape, so admitting the second
#: possessive costs nothing.
_CONTROLLER_CLAUSE = (
    r"(?: you control| an opponent controls)?"
    # "target creature you control with the greatest power gains ..." (Triumph
    # of Gerrard): the extremum is a target restriction `machines/targeting.
    # ComparisonCount.GROUP_EXTREMUM` enforces, recognised here like the rest.
    r"(?: with the (?:greatest|highest|least|lowest) (?:power|toughness|mana value))?"
)
#: "Up to one other target creature" (Glamer Gifter's, Lizard, Connors's
#: Curse's and Abigale, Eloquent First-Year's own enters triggers) - CR
#: 115.6's "up to one" with "other" excluding the source itself, which
#: `machines/targeting.py` already enforced at announcement
#: (`excludes_source`); recognised here the same recognise-only way as
#: "another target".
_SUBJECT = (
    rf"(?:{_UP_TO_ONE_PREFIX}target{_QUALIFIER} {_SUBJECT_NOUN}{_CONTROLLER_CLAUSE}"
    rf"|this creature|this permanent"
    rf"|another target{_QUALIFIER} {_SUBJECT_NOUN}{_CONTROLLER_CLAUSE}"
    rf"|{_UP_TO_ONE_PREFIX}other target{_QUALIFIER} {_SUBJECT_NOUN}{_CONTROLLER_CLAUSE})"
)

#: A plural target subject - "up to two target creatures" (Dauntless
#: Onslaught's own CR 115.6 shape), "up to 2 target attacking creatures" (a
#: reflexive ability's count written in as a digit, Swashbuckler
#: Extraordinaire, Campsite Cuisine), or "any number of target creatures"
#: (CR 107.1c's own "any positive number or zero", Aerial Formation's and
#: Launch the Fleet's shared strive template) - read with the plural verb
#: ("get", "each get", "gain"). CR 601.2c/603.3d already fixed how many and
#: which were targeted; the builders below apply to every resolved target.
_PLURAL_TARGET_SUBJECT = (
    rf"(?:(?:up to |one or )?(?:\d+|{COUNT})|any number of) target{_QUALIFIER} creatures"
    # "you control" / "an opponent controls" (Rabid Attack's "any number of
    # target creatures you control each get ...") - the same recognise-only
    # controller clause the singular subject carries.
    rf"{_CONTROLLER_CLAUSE}"
)
_PLURAL_PUMP_SUBJECT = rf"{_PLURAL_TARGET_SUBJECT}(?: each)?"

#: Xenagos, God of Revels' own reversed order: "another target creature you
#: control **gains haste and gets** +X/+X until end of turn" - the keyword
#: comes first, not last, so the two verb phrases need their own branch
#: rather than the forward "gets ... and gains ..." shape's trailing
#: optional keyword. Both branches feed the same builder either way.
#: `power`/`toughness` (or the reversed order's own `power2`/`toughness2`)
#: read `x` as well as a literal number - CR 107.3a's X, evaluated through
#: `where_x_pattern`'s tail rather than a fixed digit, for Xenagos' own
#: "where X is that creature's power". The forward shape's keyword may be a
#: list ("gains trample and indestructible"), split by
#: `_split_and_validate_keywords`.
_PUMP_RE = re.compile(
    rf"^(?:{_SUBJECT}|{_PLURAL_PUMP_SUBJECT}) (?:"
    # "an additional" names no new rule - sublayer 7c modifications simply add
    # (CR 613.4c): Faerie Fencing's "That creature gets an additional -3/-3".
    rf"gets? (?:an additional )?(?P<power>[+-](?:{COUNT}|x))/(?P<toughness>[+-](?:{COUNT}|x))"
    # "and gains flying and toxic 1" (Aspirant's Ascent): CR 702.164a's N
    # rides in the keyword list, validated by `_split_and_validate_keywords`.
    rf"(?: and gains? (?P<keyword>[a-z0-9 ,]+?))?"
    rf"|gains (?P<keyword2>[a-z ]+) and gets? "
    rf"(?P<power2>[+-](?:{COUNT}|x))/(?P<toughness2>[+-](?:{COUNT}|x))"
    # "until your next turn" is CR 611.2a's same "lasts as long as stated"
    # duration as the ordinary "until end of turn", just a longer stated
    # span - Liliana, the Last Hope's own "Up to one target creature gets
    # -2/-1 until your next turn." is the identical pump shape with the
    # longer duration, not a different sentence.
    rf") (?P<duration>until end of turn|until your next turn){where_x_pattern()}\.?$",
    re.IGNORECASE,
)

#: "target [attacking/blocking] `<Subtype>` [you control|an opponent controls]
#: gets +N/+N [and gains `<keywords>`] until end of turn." / "another target
#: `<Subtype>` ... gets ..." - old Lorwyn-block templating drops the bare
#: "creature" noun `_SUBJECT_NOUN` requires when a printed creature type (CR
#: 205.3m) already says it: Boggart Prankster's "Whenever you attack, target
#: attacking Goblin you control gets +1/+0 until end of turn." and Vinebred
#: Brawler's "Whenever this creature attacks, another target Elf you control
#: gets +2/+1 until end of turn." Tributary Vaulter's "Whenever this creature
#: becomes tapped, another target Merfolk you control gets +2/+0 until end of
#: turn." and Safewright Cavalry's activated "{5}: Target Elf you control gets
#: +2/+2 until end of turn." are the identical shape off a different trigger/
#: activation. A sibling of `_PUMP_RE` rather than a widening of `_SUBJECT`
#: itself: `_SUBJECT` is interpolated into over a dozen other regexes in this
#: module, and widening its shared `_SUBJECT_NOUN` risks a different sentence
#: shape coincidentally matching a noun it was never printed with; this
#: pattern instead validates its captured word against `canonical_subtype`
#: before `_parse_layer_sentence` accepts it (case-sensitive: Oracle text only
#: ever capitalises a creature type), and never touches `_SUBJECT` at all.
#: Legality of the subtype/combat-state/controller restriction is entirely
#: `machines/targeting.py`'s own business, checked when the ability announces
#: its target (CR 601.2c/602.2b) - this reader only has to recognise the
#: resolution-time shape well enough to hand the already-legal target to the
#: same `_pump_and_keyword_builder` "target creature" already uses.
_SUBTYPE_TARGET_PUMP_RE = re.compile(
    r"^(?:(?i:another) )?(?i:target) (?:(?i:attacking|blocking) )?"
    r"(?P<subtype>[A-Z][a-zA-Z-]*)(?: (?:you control|an opponent controls))? (?i:gets?) "
    r"(?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)"
    r"(?: (?i:and gains?) (?P<keywords>[a-z][a-z ,]*?))? "
    r"(?i:(?P<duration>until end of turn|until your next turn))\.?$"
)

#: "[Subject] gets +N/+N and gains [<keyword>[, <keyword>],[ and]] "<ability>"
#: until end of turn." - Tower Above's "Until end of turn, target creature gets
#: +4/+4 and gains trample, wither, and "When this creature attacks, target
#: creature blocks it this turn if able."" and Dreadmaw's Ire's "... target
#: attacking creature gets +2/+2 and gains trample and "Whenever this creature
#: deals combat damage to a player, ..."" (both read duration-first, normalised
#: before this is tried). `_PUMP_RE`'s own sentence with a quoted ability as
#: the last granted item: CR 113.10's "gains" adds the whole quoted ability,
#: in layer 6 (CR 613.1f) beside each keyword, while the pump is sublayer 7c
#: (CR 613.4c). A sibling rather than a widening of `_PUMP_RE`, whose keyword
#: group is a bare word list and must never swallow a quote.
#:
#: Widened (sos T7) to a plural target subject with the plural verbs - Rabid
#: Attack's "Until end of turn, any number of target creatures you control
#: each get +1/+0 and gain "When this creature dies, draw a card."" and
#: Setessan Tactics' "... any number of target creatures each get +1/+1 and
#: gain "{T}: This creature fights another target creature."" - every
#: resolved target gets the same pump and the same quoted ability.
_PUMP_AND_QUOTED_GRANT_RE = re.compile(
    rf"^(?:{_SUBJECT} gets|{_PLURAL_PUMP_SUBJECT} get) "
    r"(?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)(?:,)? (?:and )?gains? "
    r"(?:(?P<keywords>[a-z][a-z ,]*?),? and )?"
    r'"(?P<granted>[^"]+)"(?P<no_defender>,? and can attack as though (?:it|they) didn\'?t have '
    r"defender)? until end of turn\.?$",
    re.IGNORECASE,
)

#: `_PUMP_AND_QUOTED_GRANT_RE` without the pump - Pain 101's "Until end of
#: turn, target creature gains deathtouch and "When this creature dies,
#: return it to the battlefield tapped under its owner's control."" and
#: Infuse with Vitality's identical grant: keywords and a quoted ability,
#: each its own layer 6 grant (CR 613.1f, CR 113.10), with no 7c effect at
#: all. `_normalize_duration_first` has already moved the duration to the
#: end.
_KEYWORDS_AND_QUOTED_GRANT_RE = re.compile(
    rf"^{_SUBJECT} gains (?P<keywords>[a-z][a-z ,]*?),? and "
    r'"(?P<granted>[^"]+)" until end of turn\.?$',
    re.IGNORECASE,
)

#: "that creature's power" - Xenagos, God of Revels' own X definition, read
#: per target off `CardState.power` (CR 613.5's computed value) at the
#: moment this ability resolves (CR 611.2c fixes the magnitude then, so this
#: is a one-time snapshot, not a live recompute that would let the pump
#: retroactively inflate what defined it).
_THAT_CREATURES_POWER_RE = re.compile(r"^that creature'?s power$", re.IGNORECASE)

#: "Target creature or planeswalker an opponent controls that's red or white
#: loses all abilities until end of turn." (Flourishing Grapple) - CR 613.1f's
#: ability-removing effect, targeted rather than the "Enchanted/Equipped
#: creature" or "All creatures"/"Other creatures" shapes already read above.
#: `_SUBJECT` itself is not reused: it admits only a single adjective in
#: front of one noun, and this subject is a full "target ..." phrase (a type
#: list, a controller clause, a colour clause) the same grammar a spell's own
#: `_targets_understood` already vets independently - re-deriving that
#: grammar here would only be able to disagree with it, never improve on it.
#:
#: Widened (ecl T5) to Abigale, Eloquent First-Year's durationless "up to one
#: other target creature loses all abilities." - no duration is printed, so
#: the loss lasts indefinitely (CR 611.2a's "if no duration is stated, it
#: lasts until the end of the game" reading is the card's own ruling), and
#: the "up to one"/"other" prefix CR 115.6's zero-or-one choice already
#: settled at announcement. A durationless targeted sentence can never be a
#: static ability (CR 115.1: targets are declared as a spell or ability is
#: put on the stack, which a static ability never is).
_TARGETED_LOSES_ALL_ABILITIES_RE = re.compile(
    r"^(?:up to one )?(?:other |another )?target .+? loses all abilities"
    r"(?P<until_eot> until end of turn)?\.?$",
    re.IGNORECASE,
)

#: "This creature can't be blocked this turn." (Matterbending Mage's own
#: {X}-cast trigger, Snooping Page's Repartee trigger) or the targeted
#: "Target creature can't be blocked this turn." - CR 509.1b's restriction,
#: granted for the stated duration rather than printed permanently the way
#: `_CANT_BE_BLOCKED_ITEM_RE`'s indefinite "has hexproof and can't be
#: blocked." already is. `_SUBJECT` is the shared "this creature"/"target
#: [qualifier] creature[ you control]" grammar `_PUMP_RE` already reads, so
#: this is the identical subject vocabulary, not a new one. The granted line
#: itself drops "this turn" - `machines/combat.py`'s evasion reader
#: (`_evasion_restriction_sentences`) already recognises the bare "This
#: creature can't be blocked." sentence (the same text `_RIDER_CANT_BE_
#: BLOCKED_RE`'s builder in `machines/effects.py` grants for an anaphoric
#: rider) - the temporary span comes from this grant's own `Duration.
#: UNTIL_END_OF_TURN`, not from repeating "this turn" inside the granted
#: text.
_SELF_OR_TARGET_CANT_BE_BLOCKED_EOT_RE = re.compile(
    rf"^{_SUBJECT} can'?t be blocked this turn\.?$", re.IGNORECASE
)

#: Echoing Courage: "Target creature and all other creatures with the same name
#: as that creature get +2/+2 until end of turn." A sibling of `_PUMP_RE` and
#: not a widening of it, because the *subject* is two groups joined by a bare
#: "and" - the target, plus a set defined by CR 201.2a's "the same name" - and
#: `_SUBJECT` deliberately describes only the first of them. The optional
#: adjective ("target **legendary** creature") is admitted for the same reason
#: `_SUBJECT` admits it: this parser recognises the shape, it does not
#: re-derive what was legally targeted.
_TARGET_AND_SAME_NAME_PUMP_RE = re.compile(
    rf"^target{_QUALIFIER} creature and all other creatures with the same name as "
    r"that creature get (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+) until end of turn\.?$",
    re.IGNORECASE,
)

#: Fiend Artisan: "This creature gets +1/+1 for each creature card in your
#: graveyard." No duration (CR 611.3: a static ability's own effect, unlike
#: `_PUMP_RE`'s "until end of turn" one-shot), and the magnitude is a live
#: graveyard count rather than a fixed number - `_self_pump_per_graveyard_
#: card_builder` reads `context.graveyard_of` at build time, which
#: `effects_for` recomputes every time the board is (CR 613.5), so this stays
#: current rather than freezing at whatever the graveyard held when the
#: permanent entered.
_SELF_PUMP_PER_GRAVEYARD_CARD_RE = re.compile(
    r"^this (?:creature|permanent|token) gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+) "
    r"for each (?P<qualifier>[a-z]+(?:(?:,\s*| and )[a-z]+)*) cards? in your graveyard\.?$",
    re.IGNORECASE,
)

#: Dark Matter Manipulator: "This creature gets +2/+0 for every seven cards
#: in your graveyard." - the unfiltered, batched twin of the shape above:
#: "every" instead of "each", no card-type qualifier, and a batch size
#: instead of a 1:1 multiplier.
_SELF_PUMP_PER_GRAVEYARD_CARD_BATCH_RE = re.compile(
    r"^this (?:creature|permanent|token) gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+) "
    r"for every (?P<batch>[a-z]+) cards? in your graveyard\.?$",
    re.IGNORECASE,
)

#: "This creature gets +1/+1 for each creature you control and each creature
#: card in your graveyard." (Moon-Vigil Adherents) - the double-count sibling
#: of `_SELF_PUMP_PER_GRAVEYARD_CARD_RE`: a board count (CR 613.5, live) and a
#: graveyard count (CR 601.2c... no - a plain zone read), added together. The
#: backreference to the *same* captured qualifier word on both sides is
#: deliberate: real Oracle text never counts one thing on the battlefield and
#: a differently-worded thing in the graveyard for a single pump, so a
#: sentence naming two different qualifiers is correctly left unmatched
#: rather than guessed at.
_SELF_PUMP_PER_CONTROLLED_AND_GRAVEYARD_RE = re.compile(
    r"^this (?:creature|permanent|token) gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+) "
    r"for each (?P<qualifier>[a-z]+) you control and each (?P=qualifier) "
    r"cards? in your graveyard\.?$",
    re.IGNORECASE,
)


def _self_pump_per_controlled_and_graveyard_builder(
    power: int, toughness: int, qualifier: str, *, line: str
) -> EffectBuilder | None:
    """`_SELF_PUMP_PER_CONTROLLED_AND_GRAVEYARD_RE`'s shape - see its own
    banner. `None` when `qualifier` names neither a CR 205.2a card type nor a
    CR 205.3 subtype `subtype_vocabulary` knows, so the caller fails closed
    rather than building a `Count` that would select nothing."""
    card_type = _card_type_word(qualifier)
    subtype = None if card_type is not None else _singular_subtype_word(qualifier)
    if card_type is None and subtype is None:
        return None

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        graveyard_count = sum(
            1
            for state in context.graveyard_of(source.controller)
            if (
                card_type in state.types
                if card_type is not None
                else any(word.lower() == subtype for word in state.subtypes)
            )
        )
        return [
            ContinuousEffect(
                description=(
                    f"{source.name}: {power:+d}/{toughness:+d} for each {qualifier} you "
                    "control and each in graveyard"
                ),
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.MODIFY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=ModifyPowerToughnessPer(
                    count=CountControlledAndGraveyardCards(
                        username=source.controller,
                        card_type=card_type,
                        subtype=subtype,
                        graveyard_count=graveyard_count,
                    ),
                    power=power,
                    toughness=toughness,
                ),
            )
        ]

    return builder


#: "Creatures you control get +X/+X, where X is the number of creatures that
#: entered the battlefield under your control this turn." (Kinbinding) - a
#: group pump whose magnitude is `LayerContext.turn_count`'s own running
#: total, fixed at build time (CR 611.3a: recomputed on every CR 613.5
#: computation, so the bonus tracks the turn's own count rather than
#: freezing it) the identical way every other turn-count-gated static in this
#: module already is.
_CREATURES_ENTERED_THIS_TURN_GROUP_PUMP_RE = re.compile(
    r"^creatures you control get \+x/\+x, where x is the number of creatures that entered "
    r"the battlefield under your control this turn\.?$",
    re.IGNORECASE,
)


def _creatures_entered_this_turn_group_pump_builder(*, line: str) -> EffectBuilder:
    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        count = context.turn_count("entered_type:creature", source.controller)
        return [
            ContinuousEffect(
                description=(
                    f"{source.name}: creatures you control get +{count}/+{count} "
                    "(entered this turn)"
                ),
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.MODIFY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=CreaturesControlledBy(username=source.controller),
                modification=ModifyPowerToughnessPer(
                    count=FixedCount(value=count), power=1, toughness=1
                ),
            )
        ]

    return builder


#: Master's Councillors: "This creature gets +2/+0 for each graveyard with
#: seven or more cards in it." - counted per *graveyard* (CR 404.1: each
#: player has their own), not per card: a graveyard at or past the threshold
#: counts once, however far past it is.
_SELF_PUMP_PER_FULL_GRAVEYARD_RE = re.compile(
    r"^this (?:creature|permanent|token) gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+) "
    r"for each graveyard with (?P<threshold>[a-z]+|\d+) or more cards in it\.?$",
    re.IGNORECASE,
)


def _card_type_word(word: str) -> Type | None:
    """ "creature[s]" -> `Type.CREATURE` (CR 205.2a), or `None` for anything
    not one of the fifteen printed card types. The same singularisation
    `machines/effects.py::_singular_card_type` does for `count_expression`'s
    identical phrase, kept local rather than imported - `machines/effects.py`
    already imports from this module, so the reverse import would be
    circular.
    """
    singular = word[:-1] if word.lower().endswith("s") else word
    try:
        return Type(singular.lower())
    except ValueError:
        return None


#: The one Latin-plural subtype irregularity in CR 205.3's creature-subtype
#: list that no suffix rule covers - "Fungus" (singular) / "Fungi" (plural),
#: the way it is genuinely printed (The Mycotyrant: "... Fungi and/or
#: Saprolings"). Everything else in the subtype vocabulary pluralises with a
#: bare trailing "s" ("Saproling" -> "Saprolings"), which `_singular_subtype_
#: word` strips directly.
_IRREGULAR_SUBTYPE_PLURALS = {"fungi": "fungus"}


def _singular_subtype_word(word: str) -> str | None:
    """A printed subtype word, singular and lower-cased, or `None` if it
    names no subtype `subtype_vocabulary` recognises - the same fail-closed
    shape `_card_type_word` holds itself to for card types.

    `machines/effects.py::_singular_subtype_for_count_expression` reads the
    identical phrase for a resolving effect's own "number of `<subtype>` you
    control"; kept local rather than imported for the same reverse-import
    reason `_card_type_word`'s own docstring gives.
    """
    lowered = word.lower()
    vocabulary = subtype_vocabulary()
    candidates = [
        _IRREGULAR_SUBTYPE_PLURALS.get(lowered, lowered),
        lowered.removesuffix("s"),
        # "Heroes" -> "hero", "Elves" -> "elf".
        lowered.removesuffix("es"),
        lowered.removesuffix("ves") + "f",
    ]
    if lowered.endswith("ies"):
        # "Allies" -> "ally" (Earthen Ally's "each color among Allies").
        candidates.append(lowered.removesuffix("ies") + "y")
    return next((candidate for candidate in candidates if candidate in vocabulary), None)


#: A controller-relative board count's factory: the controller is only known
#: when the effect is built, so a reader hands back how to make the `Count`.
ControlledCountFactory = Callable[[str | None], "Count"]


def _controlled_count_factory(
    qualifier: str, *, excludes_self: bool = False
) -> ControlledCountFactory | None:
    """ "artifacts" / "Deserts" / "Islands" - the `<qualifier>` of "for each
    `<qualifier>` you control" or "the number of `<qualifier>` you control" -
    as a factory for the `Count` of that many permanents a player controls: a
    CR 205.2a card type first, else a CR 205.3 subtype `subtype_vocabulary`
    knows. `None` for anything else, so the caller fails closed.
    """
    card_type = _card_type_word(qualifier)
    if card_type is not None:
        return lambda username: CountPermanentsControlledBy(
            username=username, card_type=card_type, excludes_self=excludes_self
        )
    subtype = _singular_subtype_word(qualifier)
    if subtype is None:
        return None
    return lambda username: CountPermanentsWithSubtypeControlledBy(
        username=username, subtype=subtype, excludes_self=excludes_self
    )


def _self_pump_per_graveyard_card_builder(
    power: int, toughness: int, card_types: Sequence[Type]
) -> EffectBuilder:
    """Fiend Artisan: "This creature gets +1/+1 for each creature card in
    your graveyard." Winter, Tormented Loner's and-joined list, "+1/+0 for
    each creature and planeswalker card in your graveyard", is the same
    count with more than one card type qualifying a graveyard card for it
    (CR 205.2b: an object satisfies a criterion that applies to any one of
    its card types, so a card counts once even if it is more than one of
    the named types).

    Sublayer 7c (CR 613.4c: "modify power and/or toughness ... don't set") -
    unlike Tarmogoyf's or Boneyard Wurm's characteristic-defining "power and
    toughness are equal to" shape (sublayer 7a, CR 613.4a), this *adds* to the
    printed 1/1 rather than replacing it. No duration (CR 611.3: a static
    ability's effect lasts exactly as long as its source has it), so a
    permanent with an empty graveyard correctly reads as its own printed 1/1,
    not 0/0. The count is read off `context.graveyard_of` at build time, the
    same live-recompute trick Boneyard Wurm's row uses: `effects_for` rebuilds
    this every time the board is computed (CR 613.5), so the bonus tracks the
    controller's graveyard as it grows and shrinks rather than freezing it.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        count = sum(
            1
            for state in context.graveyard_of(source.controller)
            if any(card_type in state.types for card_type in card_types)
        )
        if count == 0:
            return []
        amount_power, amount_toughness = power * count, toughness * count
        kinds = "/".join(card_type.value for card_type in card_types)
        return [
            ContinuousEffect(
                description=(
                    f"{source.name}: {amount_power:+d}/{amount_toughness:+d} from "
                    f"{count} {kinds} card(s) in graveyard"
                ),
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.MODIFY,
                timestamp=timestamp,
                source_id=source.id,
                selector=_only(source.id),
                modification=modify_power_toughness(amount_power, amount_toughness),
            )
        ]

    return builder


def _self_pump_per_full_graveyard_builder(
    power: int, toughness: int, threshold: int, *, line: str
) -> EffectBuilder:
    """`_SELF_PUMP_PER_FULL_GRAVEYARD_RE`'s shape. Sublayer 7c (CR 613.4c),
    no duration (CR 611.3a: a static ability's effect is not locked in). The
    count - how many of `context.graveyard_by_controller`'s graveyards hold
    `threshold` or more cards - is read when the effect is built, which
    `effects_for` does on every CR 613.5 computation, the same live recompute
    `_self_pump_per_graveyard_card_builder` right above relies on.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        count = sum(
            1
            for graveyard in context.graveyard_by_controller.values()
            if len(graveyard) >= threshold
        )
        if count == 0:
            return []
        amount_power, amount_toughness = power * count, toughness * count
        return [
            ContinuousEffect(
                description=(
                    f"{source.name}: {amount_power:+d}/{amount_toughness:+d} from {count} "
                    f"graveyard(s) with {threshold} or more cards"
                ),
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.MODIFY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=modify_power_toughness(amount_power, amount_toughness),
            )
        ]

    return builder


def _self_pump_per_graveyard_card_batch_builder(
    power: int, toughness: int, batch_size: int
) -> EffectBuilder:
    """Dark Matter Manipulator: "This creature gets +2/+0 for every seven
    cards in your graveyard." - `_self_pump_per_graveyard_card_builder`'s
    "for every N cards" twin: unfiltered by card type, and the count is a
    whole batch of `batch_size` (integer floor division: seven cards is one
    batch, thirteen is still one, fourteen is two) rather than a 1:1
    multiplier.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        batches = len(context.graveyard_of(source.controller)) // batch_size
        if batches == 0:
            return []
        amount_power, amount_toughness = power * batches, toughness * batches
        return [
            ContinuousEffect(
                description=(
                    f"{source.name}: {amount_power:+d}/{amount_toughness:+d} from "
                    f"{batches} batch(es) of {batch_size} cards in graveyard"
                ),
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.MODIFY,
                timestamp=timestamp,
                source_id=source.id,
                selector=_only(source.id),
                modification=modify_power_toughness(amount_power, amount_toughness),
            )
        ]

    return builder


#: The Construct token Urza's Saga's chapter II grants: "This token gets
#: +1/+1 for each artifact you control." A live board count, not a
#: graveyard one (`_SELF_PUMP_PER_GRAVEYARD_CARD_RE`'s own sibling) - the
#: subject is "this token" rather than "this creature", since that is what
#: `TokenDefinition.rules_text` prints verbatim (CR 111.3) onto the token's
#: own synthesised `Card.oracle_text`, read by this module's ordinary static-
#: ability sweep the same as any printed creature's would be.
#: "other" (Iron Man, Master of Machines' "for each other artifact you
#: control", Pride Sovereign's "for each other Cat you control", Leonardo, Big
#: Brother's "for each other creature you control") leaves the source out of
#: its own count.
_SELF_PUMP_PER_CONTROLLED_PERMANENT_RE = re.compile(
    r"^this (?:creature|token|permanent) gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+) for each "
    r"(?P<other>other )?(?P<qualifier>[a-z]+) you control\.?$",
    re.IGNORECASE,
)

#: "Equipped creature gets +1/+0 for each artifact you control." (Improvised
#: Arsenal, Cranial Plating) - `_SELF_PUMP_PER_CONTROLLED_PERMANENT_RE`'s
#: live count applied to the attached creature instead of the source
#: (CR 301.5a / CR 303.4b).
_ATTACHED_PUMP_PER_CONTROLLED_RE = re.compile(
    r"^(?P<attachment>equipped|enchanted) creature gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+) "
    r"for each (?P<other>other )?(?P<qualifier>[a-z]+) you control\.?$",
    re.IGNORECASE,
)

#: "Equipped creature gets +X/+0, where X is the number of rev counters on
#: this Equipment." (Chainsaw) / "Equipped creature gets +X/+X, where X is
#: the number of charge counters on this Equipment." (Opaline Bracers) - the
#: attached creature's sublayer 7c bonus (CR 613.4c) scaled by the source's
#: own counters of one kind (CR 122.1), recounted on every computation
#: (CR 611.3a). Each box is "+X", "-X" or a bare "+0"/"-0"; any other fixed
#: number beside an X has no printing and is not read.
_ATTACHED_PUMP_PER_OWN_COUNTER_RE = re.compile(
    r"^(?P<attachment>equipped|enchanted) creature gets "
    r"(?P<power>[+-](?:x|0))/(?P<toughness>[+-](?:x|0)), "
    r"where x is the number of (?P<counter>[a-z0-9+/-]+) counters on this "
    r"(?:equipment|aura|artifact|enchantment|permanent)\.?$",
    re.IGNORECASE,
)


def _attached_pump_per_own_counter_builder(
    power: int, toughness: int, counter: str, *, subject: str, line: str
) -> EffectBuilder:
    """`_ATTACHED_PUMP_PER_OWN_COUNTER_RE`'s shape. `power`/`toughness` are
    the per-counter multipliers (1, -1 or 0). An unattached source gives
    nothing (CR 301.5a)."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        attached = source.attached_to
        if attached is None:
            return []
        return [
            ContinuousEffect(
                description=(
                    f"{source.name}: {subject} creature gets {power:+d}/{toughness:+d} "
                    f"for each {counter} counter on it"
                ),
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.MODIFY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(attached),
                modification=modify_power_toughness_per(
                    CountCountersOnObject(object_id=source.id, counter=counter),
                    power,
                    toughness,
                ),
            )
        ]

    return builder


#: "This creature gets +1/+1 for each oil counter on it." (Evolving Adaptive,
#: Necrosquito, Trawler Drake) / "+1/+0 for each oil counter" (Exuberant
#: Fuseling) / Earthen Goo's age counters: the permanent's own counters of one
#: kind (CR 122.1) scale a self bonus in sublayer 7c (CR 613.4c), recounted on
#: every computation (CR 611.3a). Generic over the counter kind.
_SELF_PUMP_PER_OWN_COUNTER_RE = re.compile(
    r"^this (?:creature|token|permanent) gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+) "
    r"for each (?P<counter>[a-z0-9+/-]+) counter on (?:it|him|her|them)\.?$",
    re.IGNORECASE,
)


def _self_pump_per_own_counter_builder(
    power: int, toughness: int, counter: str, *, line: str
) -> EffectBuilder:
    """`_SELF_PUMP_PER_OWN_COUNTER_RE`'s shape; `power`/`toughness` are the
    per-counter deltas."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=(
                    f"{source.name}: {power:+d}/{toughness:+d} for each {counter} counter on it"
                ),
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.MODIFY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=modify_power_toughness_per(
                    CountCountersOnObject(object_id=source.id, counter=counter),
                    power,
                    toughness,
                ),
            )
        ]

    return builder


#: "This creature gets +1/+1 for each poison counter your opponents have."
#: (Mycosynth Fiend, Vishgraz, the Doomhive) - counters on *players* (CR
#: 122.1) scale a self bonus in sublayer 7c (CR 613.4c). `each` is read by
#: `effects.amounts.parse_player_counter_phrase`, the same grammar the
#: resolving-effect readers use; only the scopes a static ability can name
#: without a target or an event are built.
_SELF_PUMP_PER_PLAYER_COUNTER_RE = re.compile(
    r"^this (?:creature|token|permanent) gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+) "
    r"for each (?P<each>.+?)\.?$",
    re.IGNORECASE,
)
_STATIC_PLAYER_COUNTER_SCOPES = frozenset({"you have", "your opponents have", "among players"})


def _self_pump_per_player_counter_builder(
    power: int, toughness: int, counted: tuple[str, str], *, line: str
) -> EffectBuilder:
    """`_SELF_PUMP_PER_PLAYER_COUNTER_RE`'s shape; `counted` is
    `parse_player_counter_phrase`'s `(kind, whose)`. The count is read when
    the effects are built (`LayerContext.counters_by_player`), and the board
    is rebuilt on every `computed_board()` call (CR 613.5), so it follows the
    counters live (CR 611.3a)."""
    kind, whose = counted

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        if whose == "you have":
            players: list[str] = [source.controller]
        elif whose == "your opponents have":
            players = _opponents_of(source.controller, context.counters_by_player)
        else:
            players = list(context.counters_by_player)
        count = context.player_counters(kind, players)
        return [
            ContinuousEffect(
                description=f"{source.name}: {power:+d}/{toughness:+d} for each {kind} counter",
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.MODIFY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=modify_power_toughness_per(FixedCount(value=count), power, toughness),
            )
        ]

    return builder


#: "Alrund gets +1/+1 for each card in your hand and each foretold card you own
#: in exile." - a self bonus in sublayer 7c (CR 613.4c) counting the controller's
#: hand (CR 402.1) plus the foretold cards (CR 702.143a) they own in exile,
#: both read when the effect is built (`LayerContext`).
_SELF_PUMP_PER_HAND_AND_FORETOLD_RE = re.compile(
    r"^this (?:creature|token|permanent) gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+) "
    r"for each card in your hand and each foretold card you own in exile\.?$",
    re.IGNORECASE,
)


def _self_pump_per_hand_and_foretold_builder(
    power: int, toughness: int, *, line: str
) -> EffectBuilder:
    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        count = context.hand_size_of(source.controller) + context.foretold_in_exile_of(
            source.controller
        )
        return [
            ContinuousEffect(
                description=(
                    f"{source.name}: {power:+d}/{toughness:+d} for each card in hand "
                    "and each foretold card in exile"
                ),
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.MODIFY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=modify_power_toughness_per(FixedCount(value=count), power, toughness),
            )
        ]

    return builder


#: "This creature gets +2/+2 for each Equipment attached to it." (Loxodon
#: Punisher) and Winter Soldier, Icy Assassin's "Winter Soldier gets +2/+0
#: for each Equipment attached to him." (a legend's own pronoun, CR 201.5's
#: name already rewritten to "this permanent") - a count of a subtype
#: attached to the source itself (`CountAttachedWithSubtype`), sublayer 7c
#: (CR 613.4c).
_SELF_PUMP_PER_ATTACHED_RE = re.compile(
    r"^this (?:creature|token|permanent) gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+) for each "
    r"(?P<qualifier>[a-z]+) attached to (?:it|him|her|them)\.?$",
    re.IGNORECASE,
)

#: "This creature gets +1/+1 for each color among other legendary permanents
#: you control." (Sisay, Weatherlight Captain, her name already rewritten to
#: "this permanent"), "This creature gets +1/+0 for each color among Allies you
#: control." (Earthen Ally) - a count of CR 105.1's colors among a group of the
#: controller's permanents rather than of the permanents themselves.
_SELF_PUMP_PER_COLOR_AMONG_RE = re.compile(
    r"^this (?:creature|token|permanent) gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+) for each "
    r"colou?r among (?P<other>other )?(?P<qualifier>[a-z]+(?: [a-z]+)?) you control\.?$",
    re.IGNORECASE,
)

#: The supertype words a color-among group may open with (CR 205.4a).
_SUPERTYPE_WORDS: dict[str, Supertype] = {member.value.lower(): member for member in Supertype}


def _colors_among_count_factory(
    qualifier: str, *, excludes_self: bool
) -> ControlledCountFactory | None:
    """ "legendary permanents" / "permanents" / "Allies" / "creatures" - the
    group `_SELF_PUMP_PER_COLOR_AMONG_RE` counts colors among, as a
    `CountColorsAmongControlledBy` factory: an optional supertype word, then
    "permanents" (every permanent), a card type, or a subtype. `None` for
    anything else."""
    words = qualifier.lower().split()
    supertype = _SUPERTYPE_WORDS.get(words[0]) if len(words) == 2 else None
    if len(words) == 2 and supertype is None:
        return None
    noun = words[-1]
    card_type: Type | None = None
    subtype: str | None = None
    if noun != "permanents":
        card_type = _card_type_word(noun)
        if card_type is None:
            subtype = _singular_subtype_word(noun)
            if subtype is None:
                return None
    return lambda username: CountColorsAmongControlledBy(
        username=username,
        excludes_self=excludes_self,
        card_type=card_type,
        subtype=subtype,
        supertype=supertype,
    )


def _self_pump_per_controlled_permanent_builder(
    power: int, toughness: int, qualifier: str, count: ControlledCountFactory
) -> EffectBuilder:
    """`_SELF_PUMP_PER_CONTROLLED_PERMANENT_RE`'s shape - the Urza's Saga
    Construct token's own pump.

    Sublayer 7c (CR 613.4c), the same "modify, don't set" choice `_self_pump_
    per_graveyard_card_builder` makes for its own graveyard count, just read
    live off the board through `modify_power_toughness_per`/`count_
    permanents_controlled_by` instead of baked in at build time - either
    works for CR 613.5's "continually and automatically" recomputation, but
    reusing the live-count `Modification` here needs no `LayerContext`
    plumbing at all, since the count only ever needs the board the layer
    engine is already threading through every other `Selector`/`Modification`
    in this module.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=(
                    f"{source.name}: {power:+d}/{toughness:+d} for each {qualifier} controlled"
                ),
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.MODIFY,
                timestamp=timestamp,
                source_id=source.id,
                selector=_only(source.id),
                modification=modify_power_toughness_per(count(source.controller), power, toughness),
            )
        ]

    return builder


#: Katilda's Rising Dawn's "Enchanted creature has flying, lifelink, and
#: protection from Vampires, and it gets +X/+X, where X is the number of
#: permanents you control that are Spirits and/or enchantments." - the
#: attached creature's sublayer 7c bonus (CR 613.4c) sized by any count phrase
#: the characteristic-defining reader `_cda_value` reads, recounted on every
#: computation (CR 611.3a), with the keyword list granted in layer 6
#: (CR 613.1f) ahead of it. The keyword-less "Enchanted creature gets +X/+X,
#: where X is ..." (Wreath of Geists, Hedron Matrix) is `attached_grants`'
#: `_PUMP_WHERE_X_RE`, the one reader of that shape.
_ATTACHED_HAS_AND_GETS_X_RE = re.compile(
    r"^(?P<attachment>equipped|enchanted) creature "
    r"has (?P<keywords>[a-z].+?),? and it gets \+x/\+x, where x is (?P<count>.+?)\.?$",
    re.IGNORECASE,
)


def _attached_has_and_gets_x_builder(
    keywords: list[str],
    count: CdaCountFactory,
    *,
    subject: str,
    line: str,
) -> EffectBuilder:
    """`_ATTACHED_HAS_AND_GETS_X_RE`'s shape. The keywords are
    `_attached_creature_static_builder`'s own layer 6 grant; the bonus is one
    sublayer 7c effect on the attached creature, X counted from the source's
    point of view ("you" is the Aura's or Equipment's controller, CR 109.5).
    An unattached source produces nothing (CR 301.5a, CR 303.4b)."""
    grants = _attached_creature_static_builder(0, 0, keywords, subject=subject, line=line)

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        attached = source.attached_to
        if attached is None:
            return []
        effects = list(grants(source, timestamp, targets, context)) if keywords else []
        effects.append(
            ContinuousEffect(
                description=f"{source.name}: {subject} creature gets +X/+X",
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.MODIFY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(attached),
                modification=modify_power_toughness_per(count(source, context), 1, 1),
            )
        )
        return effects

    return builder


def _attached_pump_per_controlled_builder(
    power: int,
    toughness: int,
    qualifier: str,
    count: ControlledCountFactory,
    *,
    subject: str,
    line: str,
) -> EffectBuilder:
    """`_ATTACHED_PUMP_PER_CONTROLLED_RE`'s shape - Improvised Arsenal,
    Cranial Plating.

    Sublayer 7c (CR 613.4c) through the live `modify_power_toughness_per`
    count, recounted on every board computation (CR 611.3a, CR 613.5).
    "You" is the source's own controller (CR 109.5) - an Equipment's
    controller, whoever controls the creature it is attached to. An
    unattached source produces nothing (CR 301.5a)."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        attached = source.attached_to
        if attached is None:
            return []
        return [
            ContinuousEffect(
                description=(
                    f"{source.name}: {subject} creature gets {power:+d}/{toughness:+d} "
                    f"for each {qualifier} controlled"
                ),
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.MODIFY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(attached),
                modification=modify_power_toughness_per(count(source.controller), power, toughness),
            )
        ]

    return builder


#: "This creature gets +1/+1 for each other creature on the battlefield named
#: Relentless Rats." (Relentless Rats) and "This creature gets +1/+1 for each
#: other creature named Seven Dwarves you control." (Seven Dwarves) - the same
#: self-counting-by-name shape `count_other_creatures_named` already reads
#: generally; only the card-name-keyed `LAYER_EFFECTS` row this replaces
#: pinned it to "Relentless Rats" specifically. By the time this dispatcher
#: sees the sentence, `self_normalized_effect_text` (CR 201.5) has already
#: rewritten the card's own printed name to "this permanent" wherever it
#: appears in its own text - both cards name only themselves, so `name` reads
#: literally as "this permanent" for both, resolved back to the *source's own
#: live name* inside `builder` (a DFC or copy effect can change it after this
#: sentence was parsed, so this reads it at build time, not parse time) rather
#: than the captured string itself. A future card whose template somehow named
#: a *different* creature is still covered: only a captured "this permanent"
#: gets the live-name treatment. "on the battlefield" and "you control" are
#: both optional - Relentless Rats prints the first, Seven Dwarves the
#: second, neither prints both.
_SELF_PUMP_PER_OTHER_CREATURE_NAMED_RE = re.compile(
    r"^this creature gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+) for each other creature "
    r"(?:on the battlefield )?named (?P<name>.+?)(?P<you_control> you control)?\.?$",
    re.IGNORECASE,
)


def _self_pump_per_other_creature_named_builder(
    power: int, toughness: int, name: str, controlled_by_source: bool, line: str
) -> EffectBuilder:
    """`_SELF_PUMP_PER_OTHER_CREATURE_NAMED_RE`'s shape - Relentless Rats and
    Seven Dwarves both print this self-counting pump.

    Sublayer 7c (CR 613.4c), the same "modify, don't set" choice `_self_pump_
    per_controlled_permanent_builder` makes for its own live board count -
    `count_other_creatures_named` is `modify_power_toughness_per`'s same
    `Count` machinery, counting by printed name (CR 201.4) instead of by card
    type, scoped to the source's own controller when the sentence prints "you
    control" (Seven Dwarves) and left unscoped when it prints "on the
    battlefield" (Relentless Rats) instead. A static ability's effect (CR
    611.3), switched off the moment the source loses the ability (CR 613.6) -
    `source_ability` is the printed sentence layer 6 removal matches on,
    `_source_line_for` because `line` may already have had its ability word
    or self-normalized name taken off.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        resolved_name = source.name if name.strip().lower() == "this permanent" else name
        return [
            ContinuousEffect(
                description=(
                    f"{source.name}: {power:+d}/{toughness:+d} for each other creature named "
                    f"{resolved_name}"
                ),
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.MODIFY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=modify_power_toughness_per(
                    count_other_creatures_named(
                        resolved_name, controlled_by_source=controlled_by_source
                    ),
                    power,
                    toughness,
                ),
            )
        ]

    return builder


#: "This creature gets +1/+1 for each other creature on the battlefield with
#: flying." (Pride of the Clouds) - the same self-counting shape
#: `_SELF_PUMP_PER_OTHER_CREATURE_NAMED_RE` reads by name, counting by a CR
#: 702 keyword instead. `keyword` is validated against `combat.Keyword`'s own
#: closed vocabulary (`block_exception_keyword`) rather than accepted as any
#: word, so a phrase this engine has no keyword for fails closed instead of
#: silently counting nothing. Only "on the battlefield"/"you control" scopes
#: are read, matching CR's own two templates for this shape (Oracle never
#: leaves the scope out): a bare "for each creature with `<keyword>`" is not
#: this sentence and is left unmatched.
_SELF_PUMP_PER_OTHER_CREATURE_WITH_KEYWORD_RE = re.compile(
    r"^this creature gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+) for each other creature "
    r"(?P<scope>on the battlefield|you control) with (?P<keyword>[a-z][a-z ]*?)\.?$",
    re.IGNORECASE,
)


def _self_pump_per_other_creature_with_keyword_builder(
    power: int, toughness: int, keyword: Keyword, controlled_by_source: bool, line: str
) -> EffectBuilder:
    """`_SELF_PUMP_PER_OTHER_CREATURE_WITH_KEYWORD_RE`'s shape - Pride of the
    Clouds' own flying-counting pump, built the same way `_self_pump_per_
    other_creature_named_builder` is: sublayer 7c (CR 613.4c), switched off
    the moment `source` loses the printed sentence (CR 613.6, `source_ability`).
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=(
                    f"{source.name}: {power:+d}/{toughness:+d} for each other creature with "
                    f"{keyword.value}"
                ),
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.MODIFY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=modify_power_toughness_per(
                    count_other_creatures_with_keyword(
                        keyword.value, excludes_self=True, controlled_by_source=controlled_by_source
                    ),
                    power,
                    toughness,
                ),
            )
        ]

    return builder


#: "This land becomes a copy of target nontoken artifact you control with
#: mana value X." (The Mycosynth Gardens, indefinite) and "This land becomes
#: a copy of target permanent card in your graveyard until end of turn."
#: (Shifting Woodland) - CR 707.4: "Some effects cause a permanent that's
#: copying a permanent to copy a different object while remaining on the
#: battlefield" is exactly this shape, an already-on-the-battlefield object
#: turning into a copy rather than one entering as one (CR 614.1c's
#: `ENTERS_AS_COPY`, a different, still-unbuilt shape - see `docs/engine-
#: coverage.md`). `quality` is read but not used to build the effect - the
#: target has already been checked against it by `machines/targeting.py`
#: before `create_continuous_effect_of_ability` ever calls this builder - so
#: the group only has to be *present*, wide enough to swallow whatever
#: restriction the card prints ("nontoken artifact you control with mana
#: value X", "permanent card in your graveyard") without this shape needing
#: to parse it a second time.
_BECOME_A_COPY_RE = re.compile(
    r"^this (?:land|permanent|artifact|creature) becomes a copy of target "
    r"(?P<quality>.+?)(?P<until_eot> until end of turn)?\.?$",
    re.IGNORECASE,
)


def _become_a_copy_builder(
    *,
    until_eot: bool,
    name_override: str | None = None,
    power_override: int | None = None,
    toughness_override: int | None = None,
    added_types: Sequence[Type] = (),
    added_subtypes: Sequence[str] = (),
    added_abilities: Sequence[str] = (),
    copiable_values: Characteristics | None = None,
    added_supertypes: Sequence[Supertype] = (),
    added_colors: Sequence[Color] = (),
    removed_supertypes: Sequence[Supertype] = (),
) -> EffectBuilder:
    """`_BECOME_A_COPY_RE`'s shape.

    CR 707.2: "the copy acquires the copiable values of the original
    object's characteristics" - name, mana value, supertypes, card types,
    subtypes, colors, abilities (CR 707.2a: color and abilities are
    themselves derived from mana cost/color indicator and rules text, so
    copying those is copying this), and power/toughness. Read once, off
    `targets[0]` at the moment this builder runs (CR 613.7b: a resolution
    effect is built once, when it is created) via `printed_characteristics` -
    the same "printed, pre-layer-1" values that function already gives a
    permanent's own layer 2 a starting point from, which is the ordinary
    case's copiable values (CR 707.2b: once copied, a later change to the
    *original* does not change the copy, so a frozen snapshot rather than a
    live read is correct, not merely convenient). **Known gap**: a target
    itself modified by a characteristic-defining ability or an earlier copy
    effect would have copiable values `printed_characteristics` cannot
    reconstruct (CR 707.2's "as modified by other copy effects") unless the
    caller passes `copiable_values` - the enter-as-a-copy path
    (`replacement._enters_as_copy`) does, from `copiable_characteristics`;
    the "becomes a copy of target creature" path still reads printed values.

    CR 707.4's own "remaining on the battlefield" clause is why this is not
    routed through `ENTERS_AS_COPY`'s enters-the-battlefield machinery: the
    copying object is already on the battlefield and stays there, so no
    enters/leaves trigger fires from the change (a plain continuous effect
    at layer 1 is the whole of it).

    `card_id` is deliberately left off the replacement: it is the copying
    permanent's own board identity (`CardState.id`), not one of CR 707.2's
    copiable values, and every `Selector` in this module keys off it.

    The `*_override` and `added_*` arguments are CR 707.9b's "except ..."
    modifications - Superior Spider-Man's "except his name is Superior
    Spider-Man and he's a 4/4 Spider Human Hero in addition to his other
    types", read by `machines/replacement._parse_copy_exception`. CR 707.9b:
    "Some copy effects modify a characteristic as part of the copying process.
    The final set of values for that characteristic becomes part of the
    copiable values of the copy." They are therefore written *here*, inside the
    one layer 1a effect, and not as separate effects in layers 4 and 7 - which
    would be applied after CR 613.2c had already fixed the copiable values and
    would not be copiable in turn.

    The added types and subtypes are additive (CR 205.1b: "all the object's
    prior card types, supertypes, or subtypes are retained"), which is what
    the printed "in addition to his other types" says. `added_abilities` is
    CR 707.9a's gained ability ("This ability becomes part of the copiable
    values for the copy, along with any other abilities that were copied") -
    Mockingbird's flying, Phantasmal Image's quoted trigger - appended to the
    copied ability lines, once.

    `removed_supertypes` is the opposite exception, "except it isn't legendary"
    (CR 707.9b: the final set of values for the characteristic becomes part of
    the copiable values): the supertype is left out of the copy's own.

    `copiable_values`, when a caller has them, replaces the printed read of
    `targets[0]`: CR 707.2's copiable values are the printed ones "as modified
    by other copy effects", which `copiable_characteristics` computes and
    `printed_characteristics` alone cannot - a Clone copying a
    Mockingbird-as-Grizzly-Bears must copy the Bird and flying too.
    """
    added_types = tuple(added_types)
    added_subtypes = tuple(added_subtypes)
    added_abilities = tuple(added_abilities)
    added_colors = tuple(added_colors)

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        if not targets:
            return []
        copied = (
            copiable_values if copiable_values is not None else printed_characteristics(targets[0])
        )
        types = copied.types + tuple(
            card_type for card_type in added_types if card_type not in copied.types
        )
        subtypes = copied.subtypes + tuple(
            subtype for subtype in added_subtypes if subtype not in copied.subtypes
        )
        modification = BecomeACopy(
            name=name_override if name_override is not None else copied.name,
            mana_value=copied.mana_value,
            # Moritte of the Frost's "legendary and snow in addition to its
            # other types" (CR 707.9b, CR 205.1b).
            supertypes=tuple(
                supertype
                for supertype in copied.supertypes
                + tuple(
                    supertype
                    for supertype in added_supertypes
                    if supertype not in copied.supertypes
                )
                if supertype not in removed_supertypes
            ),
            types=types,
            subtypes=subtypes,
            # Lazotep Convert's own "except it's a 4/4 black Zombie in
            # addition to its other colors and types" - CR 105.3's own
            # "in addition" form: a new color adds to the existing ones
            # rather than replacing them, the identical retaining shape CR
            # 205.1b already gives types/subtypes/supertypes above.
            colors=copied.colors
            + tuple(color for color in added_colors if color not in copied.colors),
            abilities=copied.abilities
            + tuple(ability for ability in added_abilities if ability not in copied.abilities),
            power=power_override if power_override is not None else copied.power,
            toughness=toughness_override if toughness_override is not None else copied.toughness,
            defense=copied.defense,
            loyalty=copied.loyalty,
        )

        return [
            ContinuousEffect(
                description=f"{source.name} becomes a copy of {copied.name}",
                layer=Layer.COPY,
                # CR 613.2a: a copy effect is a 1a effect, applied ahead of
                # every CR 613.2b face-down modification whatever the
                # timestamps say.
                sublayer=CopySublayer.COPIABLE,
                timestamp=timestamp,
                source_id=source.id,
                selector=_only(source.id),
                modification=modification,
                duration=Duration.UNTIL_END_OF_TURN if until_eot else Duration.INDEFINITE,
            )
        ]

    return builder


#: "All creatures have haste." (Mass Hysteria; Lavaleaper) - CR 613.1f's
#: keyword grant to *every* creature on the battlefield, both players' alike,
#: not only the controller's own: the one shape in this module's whole anthem
#: family whose printed subject names no "you control"/"your opponents
#: control" at all, so it is its own regex rather than another qualifier on
#: `_QUALIFIED_CREATURE_SUBJECT` (whose `_SUBJECT_QUALIFIERS` are all about
#: *narrowing* one controller's creatures, never about dropping the
#: controller clause altogether). `every_creature` (`EveryCreature`) is the
#: identical no-controller-filter selector `_other_creatures_are_type_
#: builder` already uses for "Other creatures are `<type>`s" - the same
#: reading, minus that one's own "other" exclusion, since haste applies to
#: the source creature that grants it too, if it is one. A numbered item
#: ("All Sliver creatures have poisonous 1.", CR 702.70a) is read by
#: `_split_and_validate_keywords` like any other.
_ALL_CREATURES_KEYWORD_GRANT_RE = re.compile(
    r"^all (?:(?P<subtype>[a-z]+) )?creatures (?:have|has) "
    r"(?P<keywords>[a-z]+(?: [a-z]+| \d+)?(?:(?:,\s*| and )[a-z]+(?: [a-z]+| \d+)?)*)\.?$",
    re.IGNORECASE,
)


def _all_creatures_keyword_grant_builder(
    keywords: list[str], *, line: str, subtype: str | None = None
) -> EffectBuilder:
    """`_ALL_CREATURES_KEYWORD_GRANT_RE`'s shape - one permanent (CR 611.3,
    indefinite duration) layer 6 grant per keyword, over every creature on
    the battlefield (or, for "All Sliver creatures have flying", every creature
    of that subtype, whoever controls it - CR 205.3)."""
    selector = every_creature if subtype is None else CreaturesWithSubtype(subtype=subtype)

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=f"{source.name}: all {subtype or ''} creatures have {keyword}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=selector,
                modification=grant_keyword(keyword),
            )
            for keyword in keywords
        ]

    return builder


#: "Each creature with mana value of the chosen quality has haste." (Ashling's
#: Prerogative): a CR 611.3 static grant over the creatures whose mana value has
#: the parity the source recorded as it entered (CR 614.12a, `ChoiceKind.
#: ODD_OR_EVEN`); nothing chosen, nothing granted.
_CHOSEN_PARITY_KEYWORD_GRANT_RE = re.compile(
    r"^each creature (?P<without>with|without) mana value of the chosen quality "
    r"(?:has|have) (?P<keywords>[a-z]+(?: [a-z]+)?(?:(?:,\s*| and )[a-z]+(?: [a-z]+)?)*)\.?$",
    re.IGNORECASE,
)


def _chosen_parity_keyword_grant_builder(
    keywords: list[str], *, without: bool, line: str
) -> EffectBuilder:
    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        chosen = source.choice
        if chosen is None or chosen.kind is not ChoiceKind.ODD_OR_EVEN:
            return []
        parity: Literal["odd", "even"] = "even" if chosen.value == "even" else "odd"
        return [
            ContinuousEffect(
                description=f"{source.name}: creatures with a {parity} mana value have {keyword}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=CreaturesOfManaValueParity(parity=parity, without=without),
                modification=grant_keyword(keyword),
            )
            for keyword in keywords
        ]

    return builder


#: "For each non-Human creature you control, you may have that creature
#: assign its combat damage as though it weren't blocked." (Zilortha, Apex
#: of Ikoria) - a distributive static grant (CR 611.3) of `combat.
#: ASSIGN_AS_THOUGH_UNBLOCKED_TEXT` to every qualifying creature the
#: controller controls, worded as "for each ... you may" rather than the
#: ordinary "<subject>s you control have '<ability>'"
#: (`_GROUP_QUOTED_ABILITY_GRANT_RE`) - the permission is still the
#: permanent's own static ability either way (CR 113.6a), read by `combat.
#: may_assign_as_though_unblocked` off the computed board exactly as a
#: printed one (Rhox's) already is.
_FOR_EACH_CREATURE_MAY_ASSIGN_UNBLOCKED_RE = re.compile(
    r"^for each (?:non-(?P<excluded_subtype>[a-z]+) )?creature you control, "
    r"you may have that creature assign its combat damage as though it "
    r"weren'?t blocked\.?$",
    re.IGNORECASE,
)


def _for_each_creature_may_assign_unblocked_builder(
    excluded_subtype: str | None, *, line: str
) -> EffectBuilder | None:
    if excluded_subtype is not None and excluded_subtype.lower() not in subtype_vocabulary():
        return None

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        selector = (
            creatures_controlled_by_with_subtype(
                source.controller, (excluded_subtype,), negate=True
            )
            if excluded_subtype is not None
            else CreaturesControlledBy(username=source.controller)
        )
        return [
            ContinuousEffect(
                description=f"{source.name}: {line}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=selector,
                modification=grant_ability(ASSIGN_AS_THOUGH_UNBLOCKED_TEXT),
            )
        ]

    return builder


#: `keywords` reads one *or more* keyword names, comma/"and"-joined the same
#: way `_INDEFINITE_KEYWORD_GRANT_RE`'s own list does (Fateshaper Aspirant's
#: "It gains vigilance and indestructible until end of turn.") - each is
#: validated separately against `_KNOWN_KEYWORDS` by `_split_and_validate_
#: keywords`, not looked up as one compound string.
_KEYWORD_GRANT_RE = re.compile(
    rf"^(?:{_SUBJECT} gains|{_PLURAL_TARGET_SUBJECT} gain) "
    # NW-04 T2: an item's second word may be CR 702.164a's N ("gains toxic 2
    # until end of turn"); `_split_and_validate_keywords` admits a numbered
    # item only for a keyword some machine reads the N of.
    r"(?P<keywords>[a-z]+(?: (?:[a-z]+|\d+))?(?:(?:,\s*| and )[a-z]+(?: (?:[a-z]+|\d+))?)*) "
    r"(?P<duration>until end of turn|until your next turn)\.?$",
    re.IGNORECASE,
)

#: "Target creature [with flying] loses flying until end of turn." (Crash
#: Landing, Adarkar Windform) - CR 113.10's "loses", the layer 6 removal of
#: CR 613.1f, until end of turn (CR 611.2a). A "with <keyword>" after the
#: noun is a targeting restriction `machines/targeting.py` already enforced;
#: it is only recognised here.
_KEYWORD_LOSS_RE = re.compile(
    rf"^(?:{_SUBJECT}(?: with [a-z]+)? loses|{_PLURAL_TARGET_SUBJECT}(?: with [a-z]+)? lose) "
    r"(?P<keywords>[a-z]+(?: [a-z]+)?(?:(?:,\s*| and )[a-z]+(?: [a-z]+)?)*) "
    r"until end of turn\.?$",
    re.IGNORECASE,
)

#: The qualifier words an anthem's subject may carry, ahead of the noun:
#: "other" (the source itself excluded), a colour negation ("nonblack",
#: CR 105.2) or "colorless" (CR 105.2c: no colour at all, Kozilek, the Broken
#: Reality's own "Other colorless creatures you control") - mutually
#: exclusive, so only one of the two ever reads on a single subject - and
#: "land" (both card types at once, CR 205.2b). The noun itself is either
#: "creatures" or CR 111.1's "creature tokens". Every one of them is
#: optional, so the plain "creatures you control" of Glorious Anthem reads
#: through this fragment exactly as it did before it existed.
#:
#: Written as one fragment because `_ANTHEM_RE` and `_INDEFINITE_KEYWORD_GRANT_
#: RE` are the same subject with two different predicates - Angel of
#: Jubilation's "Other nonblack creatures you control get +1/+1" and Aang,
#: Destined Savior's "Land creatures you control have vigilance" would
#: otherwise need the qualifiers spelled out twice and kept in step by hand.
_SUBJECT_QUALIFIERS = (
    r"(?P<other>other )?"
    r"(?:(?:non(?P<noncolor>white|blue|black|red|green)|(?P<colorless>colorless)) )?"
    r"(?P<legendary>(?:non)?legendary )?"
    r"(?P<nontoken>nontoken )?"
    r"(?:(?P<land>land )|(?P<artifact>artifact ))?"
)
#: "... of the chosen color" after the controller clause - Caged Sun's,
#: Heraldic Banner's and Hall of Triumph's subject, the colour being the one
#: the source chose as it entered (CR 614.12a).
_CHOSEN_COLOR_SUFFIX = r"(?P<chosen> of the chosen colou?r)?"
_QUALIFIED_CREATURE_SUBJECT = (
    _SUBJECT_QUALIFIERS + r"(?P<noun>creature tokens|creatures) "
    r"(?P<whose>you control|your opponents control)" + _CHOSEN_COLOR_SUFFIX
)
#: The singular twin, after "each": Mirror Box's "Each legendary creature you
#: control gets +1/+1." The same qualifier groups, so `qualifiers_from_subject`
#: reads either shape.
_EACH_QUALIFIED_CREATURE_SUBJECT = (
    r"each " + _SUBJECT_QUALIFIERS + r"(?P<noun>creature token|creature) "
    r"(?P<whose>you control|your opponents control)" + _CHOSEN_COLOR_SUFFIX
)

#: "As long as you control <number word> or more <card type>s, " - the printed
#: board condition Fecund Greenshell puts in front of its anthem. CR 604.2:
#: a static ability's effects "are active as long as the permanent with the
#: ability remains on the battlefield and has the ability", and this clause
#: narrows that further to a count taken off the board, so the anthem is asked
#: afresh on every CR 613.5 computation rather than stored with a duration.
_BOARD_COUNT_GATE_RE = re.compile(
    r"^as long as you control (?P<count>[a-z]+) or more (?P<subject>[a-z]+), (?P<rest>.+)$",
    re.IGNORECASE,
)

_ANTHEM_RE = re.compile(
    rf"^{_QUALIFIED_CREATURE_SUBJECT} get "
    r"(?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)\.?$",
    re.IGNORECASE,
)

#: `_EACH_ANTHEM_RE` with a per-object count after it - Mirror Box's "Each
#: nontoken creature you control gets +1/+1 for each other creature you
#: control with the same name as that creature." and Heroes' Podium's "Each
#: legendary creature you control gets +1/+1 for each other legendary creature
#: you control." The counted group is always "other ... creature[s] you
#: control", judged against the creature being pumped (`CountOtherCreatures
#: LikeThatOne`); layer 7c (CR 613.4c).
_EACH_ANTHEM_PER_OTHER_CREATURE_RE = re.compile(
    rf"^{_EACH_QUALIFIED_CREATURE_SUBJECT} gets "
    r"(?P<power>[+-]\d+)/(?P<toughness>[+-]\d+) for each other "
    r"(?P<count_legendary>legendary )?creature you control"
    r"(?P<same_name> with the same name as that creature)?\.?$",
    re.IGNORECASE,
)

#: "This creature has protection from the chosen color." (Voice of All, Order
#: of the Stars) - a self grant (CR 613.1f) whose quality is the colour the
#: permanent chose as it entered (CR 614.12a), read off `CardState.choice` by
#: `_self_protection_from_chosen_color_builder`.
_SELF_PROTECTION_FROM_CHOSEN_COLOR_RE = re.compile(
    r"^this (?:creature|permanent|token) has protection from the chosen colou?r\.?$",
    re.IGNORECASE,
)

#: "This creature has protection from each mana value other than the chosen
#: number." (Haktos the Unscarred) - the chosen-colour grant's twin over the
#: number the permanent chose as it entered (CR 614.12a), as the quality
#: "each mana value other than N" (CR 702.16a: protection from any
#: characteristic value; `models/game/_continuous.py:_characteristic_quality`).
_SELF_PROTECTION_FROM_OTHER_MANA_VALUE_RE = re.compile(
    r"^this (?:creature|permanent|token) has protection from each mana value other than the "
    r"chosen number\.?$",
    re.IGNORECASE,
)

#: "As long as this creature is paired with another creature, both creatures
#: have <keyword(s)>[ and get +N/+N]." (Silverblade Paladin, Nightshade
#: Peddler, Wolfir Silverheart) - CR 702.95a's pair, read live by
#: `PairedPartners` so the grant ends the moment the pair does (CR 702.95e).
_PAIRED_BOTH_RE = re.compile(
    r"^as long as this creature is paired with another creature, both creatures "
    r"(?:(?:have (?P<keywords>[a-z]+(?: [a-z]+)?(?:(?:,\s*| and )[a-z]+(?: [a-z]+)?)*)"
    r"(?: and get (?P<p1>[+-]\d+)/(?P<t1>[+-]\d+))?)"
    r"|(?:get (?P<p2>[+-]\d+)/(?P<t2>[+-]\d+)))\.?$",
    re.IGNORECASE,
)

#: "Creatures you control that are enchanted get +1/+1." (Necromancer's
#: Magemark) - `_ANTHEM_RE` with CR 303.4b's "enchanted" rider after the
#: controller clause, kept off the shared subject fragment so only the anthem
#: reads it (every other predicate leaves the sentence unparsed rather than
#: dropping the rider).
_ENCHANTED_ANTHEM_RE = re.compile(
    rf"^{_QUALIFIED_CREATURE_SUBJECT} that(?:'s| are) enchanted get "
    r"(?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)\.?$",
    re.IGNORECASE,
)

#: `_ANTHEM_RE`'s singular "each" form - Mirror Box's "Each legendary
#: creature you control gets +1/+1." Read by the same builder.
_EACH_ANTHEM_RE = re.compile(
    rf"^{_EACH_QUALIFIED_CREATURE_SUBJECT} gets "
    r"(?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)\.?$",
    re.IGNORECASE,
)

#: "Creatures you control get +0/+1 for each Gate you control and have
#: vigilance." (Hold the Gates) - `_ANTHEM_RE`'s pump scaled by a live count of
#: a card type or subtype the controller controls (CR 611.3a: counted afresh
#: on every CR 613.5 computation), with `_ANTHEM_AND_KEYWORD_GRANT_RE`'s
#: optional keyword grant riding along.
_ANTHEM_PER_COUNT_RE = re.compile(
    rf"^{_QUALIFIED_CREATURE_SUBJECT} get "
    r"(?P<power>[+-]\d+)/(?P<toughness>[+-]\d+) for each (?P<each>[a-z]+) you control"
    r"(?: and (?:have|has) "
    r"(?P<keywords>[a-z]+(?: [a-z]+)?(?:(?:,\s*| and )[a-z]+(?: [a-z]+)?)*))?\.?$",
    re.IGNORECASE,
)

#: "Creature tokens you control get +1/+0 and have vigilance." (Gideon's
#: Memorial) - `_ANTHEM_RE` and `_INDEFINITE_KEYWORD_GRANT_RE`'s two
#: predicates on the same qualified subject in one sentence, tried as its own
#: shape rather than splitting the sentence in two, since either half missing
#: means the "and" join was something else entirely.
_ANTHEM_AND_KEYWORD_GRANT_RE = re.compile(
    rf"^{_QUALIFIED_CREATURE_SUBJECT} get "
    r"(?P<power>[+-]\d+)/(?P<toughness>[+-]\d+) and "
    r"(?:have|has) (?P<keywords>[a-z]+(?: [a-z]+)?(?:(?:,\s*| and )[a-z]+(?: [a-z]+)?)*)\.?$",
    re.IGNORECASE,
)

#: "[Other] creatures [you control|your opponents control] [gain <keyword(s)>
#: and ]get +N/+N until end of turn." (Violent Outburst's own "Creatures you
#: control get +1/+0 until end of turn."; Craterhoof Behemoth's "creatures you
#: control gain trample and get +X/+X until end of turn" once
#: `machines/effects.py` has already substituted a literal number for "X" -
#: see `_mass_pump_ability_effect`/`_mass_pump_spell_effect` there, which read
#: the "where X is ..." magnitude off the *live* board before this regex ever
#: sees the sentence, since this module has no `Game` to ask). CR 611.2's
#: one-shot group pump, told apart from `_ANTHEM_RE`'s CR 611.3 anthem by its
#: explicit duration (`is_resolution_layer_effect_text`'s docstring already
#: documents why an explicit duration can never be the anthem's forever-lasting
#: shape). The row `docs/engine-coverage.md` used to carry for this - "the
#: actual continuous effect for a team-wide temporary pump is still not built" -
#: is closed by this shape plus `_mass_pump_until_eot_builder` below.
#: "all creatures" (Toxic Deluge's own "-X/-X", X already substituted by the
#: caller) is added as a third subject alongside the two controller-scoped
#: ones - no `other`/`whose` group at all, since neither is read for this
#: shape (`machines/effects.py`'s `_run_mass_pump` already resolved the
#: concrete `targets` before this ever runs; see `_mass_creature_group_
#: targets`'s own "all creatures" branch).
#: A keyword list may stand alone too - "Creatures you control gain first
#: strike until end of turn." (Artifist Acumen), "creatures you control gain
#: haste until end of turn." (Ingris Stingerquill's trailing rider) - CR
#: 611.2's one-shot group *ability* grant with no power/toughness change at
#: all. `power`/`toughness` capture the pump when it follows "and get ...";
#: `power_only`/`toughness_only` capture it when there is no keyword grant in
#: front of it at all - two names for the same magnitude because `re` refuses
#: a group name used twice, and `_parse_layer_sentence` reads whichever pair
#: matched.
#: "Permanents you control" (Veil of Summer's own group half, once its
#: compound "You and permanents you control" subject is split - CR 403.3:
#: every object on the battlefield is a permanent, so this is CR 611.2's
#: mass grant over the *whole* board a player controls, not only their
#: creatures) joins the two creature-scoped subjects and "all creatures" as
#: a fourth alternative. It carries no `other`/`whose` capture of its own -
#: neither is read for it downstream, the same way neither is for "all
#: creatures" (see the note above).
#:
#: `keywords` used to be a bare comma/"and"-joined list of one- or two-word
#: items - never wide enough for CR 702.11f's "hexproof from [quality A]
#: and from [quality B]" (Veil's own "gain hexproof from blue and from
#: black"), whose "and from" is not a second keyword at all. Widened to a
#: non-greedy run of letters/commas/apostrophes/hyphens/spaces, bounded by
#: whatever the rest of the pattern needs next (an "and get ..." pump or the
#: closing "until end of turn") the same way `_split_and_validate_keywords`
#: below is already the one place a raw keyword-list string is actually
#: validated - this capture only has to find where the list *ends*, not
#: parse what is in it.
_MASS_PUMP_UNTIL_EOT_RE = re.compile(
    r"^(?:(?P<other>other )?creatures (?P<whose>you control|your opponents control)|"
    r"all creatures|permanents you control) "
    # Dawn's Truce's gift sentence: "permanents you control also gain
    # indestructible" - "also" only says it adds to what came before.
    r"(?:also )?"
    r"(?:"
    r"gain (?P<keywords>[a-z][a-z0-9,'\- ]*?)"
    r"(?: and get (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+))?"
    # Aerie Mystics: "Creatures you control gain shroud until end of turn." -
    # the keyword-only shape, with no "get +N/+N" at all (CR 611.2's mass
    # grant is not required to carry a pump). Ingris Stingerquill's own
    # "Then creatures you control gain haste until end of turn." is the same
    # shape, one clause among several rather than the whole effect.
    # Take to the Streets' / Glistening Deluge's own second sentence: "an
    # additional" names no new rule - sublayer 7c modifications simply add
    # (CR 613.4c) - and a keyword grant may follow the pump ("get an
    # additional +1/+1 and gain vigilance").
    r"|get (?:an additional )?(?P<power_only>[+-]\d+)/(?P<toughness_only>[+-]\d+)"
    r"(?: and gain (?P<keywords_after>[a-z][a-z0-9,'\- ]*?))?"
    # Root Manipulation's "creatures you control get +2/+2 and gain menace
    # and "Whenever this creature attacks, you gain 1 life."" and Storm the
    # Citadel's "... get +2/+2 and gain "Whenever this creature deals combat
    # damage to a player or planeswalker, ..."" (sos T7): a quoted ability
    # as the last granted item, added in layer 6 beside any keyword (CR
    # 113.10, CR 613.1f).
    r"|get (?P<power_quoted>[+-]\d+)/(?P<toughness_quoted>[+-]\d+) and gain "
    r"(?:(?P<keywords_quoted>[a-z][a-z0-9,'\- ]*?),? and )?"
    r'"(?P<granted>[^"]+)"'
    # NW-04 T2: the same quoted grant with no pump at all - Lightning
    # Volley's "creatures you control gain "{T}: ..."", Flame Fusillade's
    # "permanents you control gain ...", and Driven // Despair's keyword
    # beside the quote ("gain trample and "Whenever ...""). Each keyword and
    # the quoted ability are layer 6 grants (CR 613.1f, CR 113.10).
    r"|gain (?:(?P<keywords_granted>[a-z][a-z0-9,'\- ]*?),? and )?"
    r'"(?P<granted_only>[^"]+)"'
    r") (?P<duration>until end of turn|until your next turn)\.?$",
    re.IGNORECASE,
)

#: A keyword list after "have"/"has": one or two words per item, or a word
#: and its cost - CR 702.21a's "ward {1}" (Rith, Liberated Primeval's "Other
#: Dragons you control have ward {2}."; Thorin Oakenshield's "... have ward
#: {1}."). `_split_and_validate_keywords` still validates each item.
_KEYWORD_LIST_WITH_COSTS = (
    r"[a-z]+(?: (?:[a-z]+|(?:\{[^}]+\})+))?"
    r"(?:(?:,\s*| and )[a-z]+(?: (?:[a-z]+|(?:\{[^}]+\})+))?)*"
)

#: "[Other] creatures [you control|your opponents control] have <keyword>[,
#: <keyword>, ... and <keyword>]." (True Conviction: "Creatures you control
#: have double strike and lifelink.") - the anthem shape's keyword-granting
#: twin: no "until end of turn" (CR 611.3's static effect lasts exactly as
#: long as its source does, CR 611.3b), so it lands in layer 6 (CR 613.1f)
#: rather than the temporary layer-6 grant `_KEYWORD_GRANT_RE` reads for a
#: single targeted or self-referential creature. Anything printed after
#: "have"/"has" is checked keyword-by-keyword against `_KNOWN_KEYWORDS` by
#: `_split_and_validate_keywords`, so a card naming something outside that
#: whitelist - or a non-keyword clause "have total power 10 or greater"
#: (Mosswort Bridge) - fails the match and falls to
#: `looks_like_unparsed_layer_effect` instead of granting the wrong thing.
_INDEFINITE_KEYWORD_GRANT_RE = re.compile(
    rf"^{_QUALIFIED_CREATURE_SUBJECT} "
    rf"(?:have|has) (?P<keywords>{_KEYWORD_LIST_WITH_COSTS})\.?$",
    re.IGNORECASE,
)

#: `_INDEFINITE_KEYWORD_GRANT_RE` with a quoted ability as the last granted
#: item: Inga and Esika's "Creatures you control have vigilance and "{T}: Add
#: one mana of any color. Spend this mana only to cast a creature spell."",
#: Esika, God of the Tree's "Other legendary creatures you control have
#: vigilance and "{T}: Add one mana of any color."" and Tocasia, Dig Site
#: Mentor's "... have vigilance and "{T}: Surveil 1."" - each keyword and the
#: quoted line are separate layer 6 grants (CR 613.1f, CR 113.10). Making the
#: quoted line activatable is `quoted_ability_grants`' job, which reads this
#: same pattern.
_INDEFINITE_KEYWORD_AND_QUOTED_GRANT_RE = re.compile(
    rf"^{_QUALIFIED_CREATURE_SUBJECT} "
    rf"(?:have|has) (?P<keywords>{_KEYWORD_LIST_WITH_COSTS}),? and "
    r'"(?P<granted>[^"]+)"\.?$',
    re.IGNORECASE,
)

#: `_INDEFINITE_KEYWORD_GRANT_RE`'s singular-noun twin - Eirdu, Carrier of
#: Dawn's own "Each other nontoken creature you control has persist.": CR
#: 700.7's plain-English "each ... creature ... has" is the identical group
#: this template always was, spelled with a singular noun and CR 611.2c's
#: "each" instead of the plural "creatures", so it reuses `_indefinite_
#: keyword_grant_builder` (and `qualifiers_from_subject`) rather than a
#: second copy of either - the affected set "each other creature you
#: control" and "other creatures you control" pick out is the same set
#: either way.
_EACH_INDEFINITE_KEYWORD_GRANT_RE = re.compile(
    rf"^{_EACH_QUALIFIED_CREATURE_SUBJECT} "
    rf"(?:have|has) (?P<keywords>{_KEYWORD_LIST_WITH_COSTS})\.?$",
    re.IGNORECASE,
)

#: "Other transformed permanents you control have `<keyword(s)>`." - Invasion
#: of Pyrulea's own back face, Gargantuan Slabhorn ("... have trample and
#: ward {2}."). A separate shape from `_INDEFINITE_KEYWORD_GRANT_RE` rather
#: than a widening of `_QUALIFIED_CREATURE_SUBJECT` - that fragment's noun
#: slot is "creatures"/"creature tokens" only (CR 300.1's wider "permanents"
#: is a wholly different subject, not gated on `is_creature` at all: a
#: transformed permanent need not be a creature - Ajani, Nacatl Pariah's own
#: back face is a Planeswalker) and it has no "transformed" adjective to
#: begin with (CR 701.27a/g, `Characteristics.transformed`).
_OTHER_TRANSFORMED_PERMANENTS_KEYWORD_GRANT_RE = re.compile(
    rf"^other transformed permanents you control (?:have|has) "
    rf"(?P<keywords>{_KEYWORD_LIST_WITH_COSTS})\.?$",
    re.IGNORECASE,
)


def _other_transformed_permanents_keyword_grant_builder(
    keywords: list[str], *, line: str
) -> EffectBuilder:
    """`_OTHER_TRANSFORMED_PERMANENTS_KEYWORD_GRANT_RE`'s shape - layer 6 (CR
    613.1f), one grant per keyword, over `other_transformed_permanents_
    controlled_by` (CR 611.3's static ability, timestamped off the source)."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        selector = other_transformed_permanents_controlled_by(source.id, source.controller)
        return [
            ContinuousEffect(
                description=f"{source.name}: {line}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=selector,
                modification=grant_keyword(keyword),
            )
            for keyword in keywords
        ]

    return builder


#: "During your turn, `<type> and <type>` you control have `<keyword(s)>`."
#: (Sorin, Vengeful Bloodlord: "During your turn, creatures and planeswalkers
#: you control have lifelink.") - `_QUALIFIED_CREATURE_SUBJECT`'s own noun
#: slot only ever reads "creatures"/"creature tokens", never a compound of
#: two different card types, so this is a separate shape rather than a
#: widening of it - the same reasoning that already keeps `_INDEFINITE_
#: KEYWORD_AND_PROTECTION_GRANT_RE` apart from the plain keyword grant.
#:
#: The "during your turn" is optional: Thorin Oakenshield's "artifacts and
#: creatures you control have ward {1}" (behind its enduring-story gate,
#: `_parse_designation_gated_sentence`) is the same two-type subject with no
#: turn condition at all, and its keyword a costed one (CR 702.21a's "Ward
#: [cost]").
_DURING_YOUR_TURN_MULTI_TYPE_KEYWORD_GRANT_RE = re.compile(
    r"^(?P<your_turn>during your turn, )?(?P<type1>[a-z]+) and (?P<type2>[a-z]+) you control "
    rf"(?:have|has) (?P<keywords>{_KEYWORD_LIST_WITH_COSTS})\.?$",
    re.IGNORECASE,
)

#: The same indefinite grant, with the list's last item being "protection from
#: <quality>[ and from <quality>]" instead of another bare keyword (Akroma's
#: Memorial: "Creatures you control have flying, first strike, vigilance,
#: trample, haste, and protection from black and from red."). CR 702.16a's
#: protection ability has no keyword name of its own - `_KNOWN_KEYWORDS` only
#: lists `machines/combat.py`'s `Keyword` vocabulary - so `_INDEFINITE_
#: KEYWORD_GRANT_RE`'s per-item cap of two words can never match the
#: multi-word "protection from black and from red" tail, and this is a
#: separate shape rather than a widening of that one. The leading keyword list
#: is optional, so "Creatures you control have protection from red." alone
#: also matches. CR 702.16g makes "protection from A and from B" two separate
#: abilities, split the same way `models/game.py`'s `protection_qualities`
#: splits an ordinary printed protection line.
_INDEFINITE_KEYWORD_AND_PROTECTION_GRANT_RE = re.compile(
    r"^(?P<other>other )?creatures (?P<whose>you control|your opponents control) "
    r"(?:have|has) (?:(?P<keywords>[a-z]+(?: [a-z]+)?(?:,\s*[a-z]+(?: [a-z]+)?)*)"
    r"(?:,)?\s+and\s+)?protection from (?P<qualities>[a-z]+(?: [a-z]+)?(?:\s+and from\s+"
    r"[a-z]+(?: [a-z]+)?)*)\.?$",
    re.IGNORECASE,
)

#: "Attacking creature tokens you control have first strike." (Okoye, Dora
#: Milaje Leader); "Attacking tokens you control have flying." (Starry-Eyed
#: Skyrider) - a layer 6 keyword grant (CR 613.1f) to a group picked out by
#: token status (CR 111.1) and attacking status (CR 508.1k).
_ATTACKING_TOKENS_KEYWORD_GRANT_RE = re.compile(
    r"^attacking (?P<creature>creature )?tokens you control have "
    r"(?P<keywords>[a-z][a-z ,{}0-9]*?)\.?$",
    re.IGNORECASE,
)

#: "As long as there are two or more creature cards in your graveyard,
#: Killmonger gets +2/+1." (Killmonger, Scourge of Wakanda); Threshold's
#: leading form, "As long as there are seven or more cards in your graveyard,
#: this creature gets +3/+0." (Mind Drill Assailant, the ability word already
#: stripped) - `_GRAVEYARD_CARD_COUNT_GATED_SELF_STATIC_RE`'s condition
#: printed first, optionally narrowed to one card type (CR 205.2a).
_LEADING_GRAVEYARD_COUNT_GATED_SELF_STATIC_RE = re.compile(
    r"^as long as there (?:is|are) (?P<count>[a-z]+|\d+) or more "
    r"(?:(?P<qualifier>[a-z]+) )?cards? in your graveyard, "
    r"this (?:creature|permanent|token) gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)"
    r"(?P<rest>(?:,? and has [^.]+)?)\.?$",
    re.IGNORECASE,
)

#: "Each creature you control with toughness greater than its power assigns
#: combat damage equal to its toughness rather than its power." (Ghalta the
#: Immovable) - a fixed sentence, since the condition it names is exactly what
#: `CreaturesControlledByWhereToughnessExceedsPower` already checks; nothing
#: here is a variable to capture.
_GROUP_ASSIGNS_DAMAGE_AS_TOUGHNESS_RE = re.compile(
    r"^each creature(?P<mine> you control)?(?P<gated> with toughness greater than its power)? "
    r"assigns combat damage equal to its toughness rather than its power\.?$",
    re.IGNORECASE,
)

#: "As long as equipped creature's toughness is greater than its power, it
#: assigns combat damage equal to its toughness rather than its power." (Bark
#: of Doran) - the Equipment's own singular twin, over `Equipped
#: CreatureIfToughnessExceedsPower` instead of the whole-team selector above.
_EQUIPPED_ASSIGNS_DAMAGE_AS_TOUGHNESS_RE = re.compile(
    r"^as long as equipped creature'?s toughness is greater than its power, it assigns "
    r"combat damage equal to its toughness rather than its power\.?$",
    re.IGNORECASE,
)

#: "This creature assigns combat damage equal to its toughness rather than its
#: power." (Streetwise Negotiator; also what its backup ability grants) - the
#: singular twin of `_GROUP_ASSIGNS_DAMAGE_AS_TOUGHNESS_RE`, no condition
#: (CR 510.1a: each creature assigns damage equal to its power; this static
#: replaces the quantity for the one creature).
_SELF_ASSIGNS_DAMAGE_AS_TOUGHNESS_RE = re.compile(
    r"^this (?:creature|permanent) assigns combat damage equal to its toughness "
    r"rather than its power\.?$",
    re.IGNORECASE,
)

#: "Creatures you control with power or toughness 1 or less can't be
#: blocked." (Tetsuko Umezawa, Fugitive) - a per-object threshold on either
#: characteristic, granting `machines/combat.py`'s own self-referential
#: "can't be blocked" phrasing.
_GROUP_POWER_OR_TOUGHNESS_UNBLOCKABLE_RE = re.compile(
    r"^creatures you control with power or toughness (?P<threshold>\d+) or less can'?t be "
    r"blocked\.?$",
    re.IGNORECASE,
)

#: "Blue creatures you control can't be blocked." (Deepchannel Mentor - a
#: colour); "Juggernauts you control can't be blocked by Walls." (Graaz,
#: Unstoppable Juggernaut - a bare CR 205.3m subtype for the group itself,
#: plus its own "by `<description>`" restriction on the blocker); "Each
#: creature you control can't be blocked as long as defending player
#: controls an artifact land." (Tanglewalker - no group quality at all, and
#: a condition rather than a blocker-quality tail) - CR 509.1b's evasion
#: ability granted to a *group* the source's controller controls, unlike
#: `_GROUP_POWER_OR_TOUGHNESS_UNBLOCKABLE_RE`'s own single fixed shape
#: above (left untouched: its "with power or toughness `<N>` or less" is a
#: combined either-stat comparison `combat._parse_creature_description`
#: does not itself express, so this general reader is tried only when that
#: one's own fixed anchor - "you control" immediately followed by "with
#: power or toughness" - is not what is printed).
#:
#: `subject` is read by the identical grammar the blocker's own quality
#: already is (`combat._parse_creature_description` - a bare subtype, a
#: colour, a card type, a keyword, a power/toughness comparison, or a
#: disjunction of any two), with a leading "each " accepted and discarded
#: since it names no quality at all (CR 613.5: "each creature you control"
#: is every creature the controller controls, the same set `_parse_
#: creature_description("creature")`'s own empty adjective already answers
#: for the *blocker* side). The optional tail is either a "by
#: `<description>`" restriction on who may block (read the identical way,
#: and granted onto each matching creature verbatim rather than resolved
#: here, so a shape this cannot place still fails closed - `combat.
#: looks_like_unparsed_evasion_restriction` - on the creature it landed on)
#: or an "if"/"as long as" condition (read through the pre-existing `Game.
#: condition_holds`/`condition_is_readable` registry, the same as `combat.
#: _CANT_BE_BLOCKED_IF_CONDITION_RE`'s own tail, since the granted text is
#: that identical self-referential sentence once it lands).
_GROUP_EVASION_GRANT_RE = re.compile(
    r"^(?:each )?(?P<subject>.+?) you control can'?t be blocked"
    r"(?: by (?P<restriction>.+?)|(?: (?P<connector>if|as long as) (?P<condition>.+?)))?"
    r"\.?$",
    re.IGNORECASE,
)

#: "Planeswalkers you control have "`<ability>`"." - Tomik, Orzhov Lawmage's
#: own attack-restriction grant, Sanctum Lurker's and every "Way of the
#: `<name>`" enchantment's own loyalty-ability grant, Avatar of Burgeoning
#: Echoes' `[-10]`. CR 113.10a's quoted-ability grant (already read for a
#: single attached or self-referential permanent by `_ATTACHED_CREATURE_
#: STATIC_RE`/`_GAINS_ABILITY_RE`), widened to CR 611.3's ordinary group
#: subject - a planeswalker is CR 300.1's own card type, so `permanents_
#: controlled_by(..., Type.PLANESWALKER)` is the identical selector every
#: other "`<card type>`s you control" static already reads with, not a new
#: kind of subject. Scoped to "you control" only: nothing in the pool grants
#: an ability to an *opponent's* planeswalkers, and building an untested
#: selector for a shape no card needs would be guessing, not reading.
#:
#: Widened (sos T7) to any printed card-type group and to the chosen-name
#: qualifier: Resonating Lute's "Lands you control have "{T}: Add two mana of
#: any one color. Spend this mana only to cast instant and sorcery spells."",
#: Cryptolith Rite's "Creatures you control have "{T}: Add one mana of any
#: color."" and Petrified Hamlet's "Lands with the chosen name have "{T}: Add
#: {C}."" - the chosen name is the one `CardState.choice` recorded (CR 201.4),
#: read by the same `PermanentsWithName` selector Alpine Moon's own group uses,
#: and with no "you control" it reaches every player's permanents. At least
#: one of the two qualifiers must be printed: a bare "Lands have ..." is a
#: different, unread shape.
#:
#: Widened (ecl T7) to CR 611.3's "other" subject: Hexing Squelcher's "Other
#: creatures you control have "Ward—Pay 2 life."" - the source itself is
#: excluded (`other_creatures_controlled_by`), so it keeps only its printed
#: ward rather than gaining a second instance from its own line.
_GROUP_QUOTED_ABILITY_GRANT_RE = re.compile(
    r"^(?:(?P<other>other )?"
    r"(?P<subject>planeswalkers|creatures|lands|artifacts|enchantments)"
    r"(?P<scope> you control)?(?P<named> with the chosen name)?"
    # CR 205.3m: "All Slivers have "..."" (Cautery Sliver) - every creature of
    # the subtype, whoever controls it.
    r"|all (?P<all_subtype>[a-z]+)"
    # "Non-Spirit creatures have "..."" (Clash of Realities): every creature
    # of either player without the subtype - the negated twin of the "All
    # <subtype>s" arm above (CR 109.2's "non-" negation).
    r"|non-(?P<non_subtype>[a-z]+) creatures)"
    r' have "(?P<ability>.+)"\.?$',
    re.IGNORECASE | re.DOTALL,
)


#: "All Slivers have "If this permanent would be put into a graveyard, ..."" -
#: the whole-battlefield, both-players twin of `_GROUP_QUOTED_ABILITY_GRANT_RE`
#: for a creature subtype (Pulmonic Sliver). CR 613.1f: a layer 6 grant, the
#: source's own subtype included.
_ALL_SUBTYPE_QUOTED_GRANT_RE = re.compile(
    r'^all (?P<subtype>[a-z]+?)s have "(?P<ability>.+)"\.?$', re.IGNORECASE | re.DOTALL
)


def group_quoted_ability_grant_selector(match: re.Match[str], source: CardState) -> Selector | None:
    """The group `_GROUP_QUOTED_ABILITY_GRANT_RE` names, for `source` - `None`
    when neither qualifier is printed, or a chosen-name group's source has no
    card name chosen (it entered without CR 201.4's choice being made)."""
    if match.group("all_subtype") is not None:
        subtype = _singular_subtype_word(match.group("all_subtype"))
        if subtype is None:
            return None
        return creatures_controlled_by_with_subtype(None, [subtype], any_controller=True)
    if match.group("non_subtype") is not None:
        subtype = match.group("non_subtype").lower()
        if subtype not in subtype_vocabulary():
            return None
        return creatures_controlled_by_with_subtype(
            None, [subtype], negate=True, any_controller=True
        )
    card_type = _card_type_word(match.group("subject"))
    if card_type is None:
        return None
    you = match.group("scope") is not None
    if match.group("other") is not None:
        # "Other `<type>`s you control" - only the creature group has an
        # excluding selector, and it is the only one printed.
        if card_type is not Type.CREATURE or not you or match.group("named") is not None:
            return None
        return other_creatures_controlled_by(source.id, source.controller)
    if match.group("named") is None:
        return permanents_controlled_by(source.controller, card_type) if you else None
    chosen = source.choice
    if chosen is None or chosen.kind is not ChoiceKind.CARD_NAME or not chosen.value:
        return None
    return PermanentsWithName(
        name=chosen.value,
        card_type=card_type,
        username=source.controller,
        scope="you" if you else "any",
    )


#: "If Loot's power is negative, he assigns combat damage as though his power
#: were positive." (Loot, the Anomaly) - the card's own name is already
#: rewritten to "this permanent" by `self_normalized_effect_text`; the pronoun
#: that follows is whichever this set's card uses and is not itself read.
_SELF_ASSIGNS_DAMAGE_AS_THOUGH_POSITIVE_RE = re.compile(
    r"^if this (?:creature|permanent|token)'s power is negative, (?:he|she|it|they) "
    r"assigns? combat damage as though (?:his|her|its|their) power (?:were|was) "
    r"positive\.?$",
    re.IGNORECASE,
)

#: "Creatures you control can attack as though they didn't have defender."
#: (Ghalta the Immovable) - `_QUALIFIED_CREATURE_SUBJECT`'s group again,
#: granting the fixed `ATTACK_WITHOUT_DEFENDER_TEXT` rather than a bare
#: keyword, the way `_indefinite_keyword_grant_builder` already accepts any
#: ability text (Akroma's Memorial's "protection from ..." rows are the same
#: trick).
_GROUP_ATTACK_WITHOUT_DEFENDER_RE = re.compile(
    rf"^{_QUALIFIED_CREATURE_SUBJECT} can attack as though (?:it|they) didn'?t have "
    r"defender\.?$",
    re.IGNORECASE,
)

#: "Each [other] creature you control with a[n] <counter kind> counter on it
#: has/have <keyword(s)>." (Gallia, the Merrymaker; Vigorbloom Vanguard) - the
#: `permanents_controlled_by_with_counters` gate named for one counter kind
#: rather than "any counter" (Innkeeper's Talent's own shape). The plural
#: "[Other] creatures you control with counters on them have <keyword(s)>."
#: (Dominion Supervisor's trample, Dr. Joseph M'Benga's hexproof) is the same
#: gate with any counter kind.
_CREATURE_WITH_COUNTER_KEYWORD_GRANT_RE = re.compile(
    r"^(?:each (?P<other>other )?creature you control with (?:an? )?"
    r"(?P<counter>[+-]1/[+-]1|[a-z]+) counter on it"
    r"|(?P<other_plural>other )?creatures you control with counters on them) "
    r"(?:have|has) (?P<keywords>[a-z]+(?: [a-z]+)?(?:(?:,\s*| and )[a-z]+(?: [a-z]+)?)*)\.?$",
    re.IGNORECASE,
)

#: "Lands you control have <keyword(s)>." (Marwyn, the Preserver's hexproof) -
#: the land-subject twin of `_INDEFINITE_KEYWORD_GRANT_RE`, which only ever
#: matches a creature subject.
_LANDS_KEYWORD_GRANT_RE = re.compile(
    r"^lands you control (?:have|has) "
    r"(?P<keywords>[a-z]+(?: [a-z]+)?(?:(?:,\s*| and )[a-z]+(?: [a-z]+)?)*)\.?$",
    re.IGNORECASE,
)

#: "[Subject] has/have base power and toughness N/N until end of turn."
#: (Flexible Waterbender). Sublayer 7b (CR 613.4b: "Effects that refer to the
#: base power and/or toughness of a creature apply in this layer") - a *set*,
#: unlike `_PUMP_RE`'s 7c modifier, which is the whole reason this is a
#: separate shape rather than folded into the pump regex: "gets +N/+N" and
#: "has base power and toughness N/N" land in different sublayers and produce
#: different answers once another effect of the other kind is on the same
#: creature (CR 613.4).
_BASE_PT_SET_RE = re.compile(
    rf"^{_SUBJECT} has base power and toughness (?P<power>\d+)/(?P<toughness>\d+)"
    r" until end of turn\.?$",
    re.IGNORECASE,
)

#: "Creatures you control have base power and toughness N/N until end of
#: turn." (Katara, Water Tribe's Hope; Oko's Hospitality) - the mass-subject
#: twin of `_BASE_PT_SET_RE`: the same sublayer 7b set (CR 613.4b), over a
#: group `machines/effects.py`'s `_run_mass_pump` has already fixed (CR 611.2c).
_MASS_BASE_PT_SET_RE = re.compile(
    r"^(?:creatures (?:you control|your opponents control)|all creatures) "
    r"have base power and toughness (?P<power>\d+)/(?P<toughness>\d+)"
    r" until end of turn\.?$",
    re.IGNORECASE,
)

#: "Vehicles you control become artifact creatures until end of turn." (Armed
#: and Armored) - `machines/effects.py` has already fixed the group (CR 611.2c)
#: and rewritten the Vehicle subject to the plain "creatures" one. CR 205.1b:
#: "artifact creature" adds both card types and keeps every prior card type and
#: subtype, so the Vehicle stays a Vehicle; its printed power and toughness
#: become the creature's (CR 301.7).
_MASS_BECOMES_ARTIFACT_CREATURES_RE = re.compile(
    r"^creatures (?:you control|your opponents control) become artifact creatures"
    r" until end of turn\.?$",
    re.IGNORECASE,
)

#: "Artifacts you control become 5/5 artifact creatures in addition to their
#: other types until end of turn." (Tezzeret the Seeker's -5) and "Artifacts you
#: control become artifact creatures with base power and toughness 5/5 until end
#: of turn." (The Antiquities War's chapter III) - `_MASS_BECOMES_ARTIFACT_
#: CREATURES_RE` with the base power and toughness the instruction also sets
#: (CR 613.4b), over a group `machines/effects.py` has already fixed (CR 611.2c)
#: and rewritten to the plain "creatures" subject.
_MASS_BECOMES_SIZED_ARTIFACT_CREATURES_RE = re.compile(
    r"^creatures (?:you control|your opponents control) become "
    r"(?:(?P<p1>\d+)/(?P<t1>\d+) artifact creatures(?: in addition to their other types)?"
    r"|artifact creatures with base power and toughness (?P<p2>\d+)/(?P<t2>\d+))"
    r" until end of turn\.?$",
    re.IGNORECASE,
)

#: "[Subject] has base power and toughness N/N and becomes a[n] <creature
#: type(s)> in addition to its other types until end of turn." (Minsc, Beloved
#: Ranger's {X} ability, X already substituted) and its group twin "Creatures
#: you control have base power and toughness N/N and gain all creature types
#: until end of turn." (Mirror Entity) - `_BASE_PT_SET_RE`'s sublayer 7b set
#: (CR 613.4b) with a layer 4 rider (CR 613.1d) from the same instruction
#: (CR 613.6). The rider only ever *adds*: "in addition to its other types"
#: keeps every prior type (CR 205.1b), and "all creature types" is additive
#: the same way changeling's "every creature type" is. Read after
#: `_normalize_duration_first`. A group subject reaches the builder already
#: resolved to its fixed set of creatures (CR 611.2c) by `machines/effects.py`'s
#: mass-pump path, so the builder only ever sees `targets`.
#:
#: Widened (ecl T5) to Wings of Velis Vel's "Until end of turn, target
#: creature has base power and toughness 4/4, gains all creature types, and
#: gains flying." - a comma list, and a keyword grant (layer 6, CR 613.1f)
#: riding on the same instruction.
#:
#: Widened to Werewolf Pack Leader's "Until end of turn, this creature has base
#: power and toughness 5/3, gains trample, and is a Werewolf.": keywords before
#: the type part, and "is a[n]" / "becomes a[n]" with no "in addition to" sets
#: the creature types, replacing the old ones (CR 205.1a).
_BASE_PT_SET_AND_TYPE_RE = re.compile(
    rf"^(?:{_SUBJECT} has|creatures you control have) base power and toughness "
    r"(?P<power>\d+)/(?P<toughness>\d+)"
    r"(?:, gains? (?P<early_keywords>[a-z][a-z ,]*?))?(?:,? and|,) "
    r"(?:(?:is|becomes?) an? (?P<subtypes>[A-Za-z][A-Za-z' ]*?)"
    r"(?P<addition> in addition to (?:its|their) other types)?"
    r"|(?P<every>gains? all creature types))"
    r"(?:,? and gains? (?P<keywords>[a-z][a-z ,]*?))?"
    r" until end of turn\.?$",
    re.IGNORECASE,
)

#: The static (CR 611.3) group twin of `_BASE_PT_SET_AND_TYPE_RE`: "Creatures
#: you control have base power and toughness 6/6 and are Oozes in addition to
#: their other types." (March of the World Ooze) and "Other creatures you
#: control have base power and toughness 5/3 and are Juggernauts in addition
#: to their other creature types." (Graaz, Unstoppable Juggernaut). No
#: duration: it lasts as long as the source does (CR 604.2) and reaches
#: whatever the subject names at each moment (CR 611.3a). Sublayer 7b
#: (CR 613.4b) for the set, layer 4 (CR 613.1d) for the additive type rider
#: (CR 205.1b); the rider is optional, so a bare "... have base power and
#: toughness N/N." reads too.
_GROUP_BASE_PT_AND_TYPE_RE = re.compile(
    rf"^{_QUALIFIED_CREATURE_SUBJECT} have base power and toughness "
    r"(?P<power>\d+)/(?P<toughness>\d+)"
    r"(?: and are (?P<subtypes>[A-Za-z][A-Za-z ]*?) in addition to their other "
    r"(?:creature )?types)?\.?$",
    re.IGNORECASE,
)

#: "Target creature gains all creature types until end of turn." / "Target
#: creature loses all creature types until end of turn." (Amoeboid
#: Changeling's two tap abilities) - layer 4 (CR 613.1d). Gaining them is
#: changeling's own "every creature type" (CR 205.3m, CR 702.73a) granted
#: for the duration; losing them is the creature-type set emptied (CR
#: 205.1a), applied after changeling's own CDA (CR 613.3) so even a
#: changeling ends up with none.
_GAINS_OR_LOSES_ALL_CREATURE_TYPES_RE = re.compile(
    rf"^(?:{_SUBJECT}) (?P<verb>gains|loses) all creature types until end of turn\.?$",
    re.IGNORECASE,
)

#: "<subject> gets +N/+N and <type change> until end of turn." - I'm a Doctor,
#: Not a . . .'s "it gets +1/+1 and becomes a Doctor" and Nameless Inversion's
#: "Target creature gets +3/-3 and loses all creature types". Two instructions
#: in one sentence (CR 608.2c): the pump is sublayer 7c (CR 613.4c) and the
#: type change is layer 4 (CR 613.1d), both lasting as stated, so each half is
#: read by the reader of the sentence it would be alone and built from the one
#: resolution, sharing its timestamp (CR 613.7b). The second half is limited to
#: the type-change verbs: any other tail ("gains flying", a quoted ability) has
#: a reader of its own earlier in `_parse_layer_sentence_ungated`.
_PUMP_AND_TYPE_CHANGE_RE = re.compile(
    rf"^(?P<subject>{_SUBJECT}) gets? (?P<pump>[+-]\d+/[+-]\d+) and "
    r"(?P<change>(?:becomes|loses all|gains all) .+?) "
    r"(?P<duration>until end of turn|until your next turn)\.?$",
    re.IGNORECASE,
)


def _parse_pump_and_type_change(sentence: str) -> EffectBuilder | None:
    """`_PUMP_AND_TYPE_CHANGE_RE`'s two halves as one builder, or `None` if
    either half is not a sentence the layer reader already reads alone."""
    match = _PUMP_AND_TYPE_CHANGE_RE.fullmatch(sentence)
    if match is None:
        return None
    subject, duration = match["subject"], match["duration"]
    pump = _parse_layer_sentence_ungated(f"{subject} gets {match['pump']} {duration}.")
    change = _parse_layer_sentence_ungated(f"{subject} {match['change']} {duration}.")
    if pump is None or change is None:
        return None

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            *pump(source, timestamp, targets, context),
            *change(source, timestamp, targets, context),
        ]

    return builder


#: The card types a "becomes a[n] <type> creature" sentence can name besides
#: creature itself - CR 300.1's other permanent types, since only a permanent
#: sits on a battlefield to be targeted this way. Read the same way
#: `machines/targeting.py`'s `_TYPE_NOUNS` reads them, kept separate rather
#: than imported so this module's parser does not reach across into another
#: one's private table for a four-entry set.
_OTHER_PERMANENT_TYPE_WORDS: dict[str, Type] = {
    "artifact": Type.ARTIFACT,
    "enchantment": Type.ENCHANTMENT,
    "land": Type.LAND,
    "planeswalker": Type.PLANESWALKER,
    "battle": Type.BATTLE,
}

#: "Until your next turn, up to one target <restriction> becomes a[n] <type>
#: creature with power and toughness each equal to its mana value." (Karn, the
#: Great Creator's +1). Layer 4 for the type (CR 613.1d) and sublayer 7b for
#: the P/T (CR 613.4b: "Effects that refer to the base power and/or toughness
#: of a creature apply in this layer"), one effect applying in two layers
#: (CR 613.6). The target noun phrase itself ("up to one target noncreature
#: artifact") is not re-parsed here - `targets` already carries whatever the
#: caller resolved, the same contract `_SUBJECT`'s shapes already rely on -
#: only the duration and the type named after "becomes a[n]" matter to the
#: builder.
_BECOMES_CREATURE_WITH_MANA_VALUE_PT_RE = re.compile(
    r"^Until your next turn, up to \S+ target [a-z]+(?: [a-z]+)* becomes an? "
    r"(?P<extra_type>[a-z]+) creature with power and toughness each equal to "
    r"its mana value\.?$",
    re.IGNORECASE,
)

#: "Until end of turn, target creature becomes a white Rabbit with base power
#: and toughness 0/1." (Metamorphic Blast's first mode) and "Until end of
#: turn, target creature loses all abilities and becomes a blue Frog with base
#: power and toughness 1/1." (Turn to Frog) - one template, the colour and the
#: "loses all abilities" optional. Read after `_normalize_duration_first` has
#: moved the duration to the end. Four layers from one effect (CR 613.6):
#: layer 4 sets the creature type (CR 205.1a: it replaces the creature types
#: and nothing else), layer 5 the colour (CR 613.1e), layer 6 removes the
#: abilities (CR 613.1f), sublayer 7b sets the base P/T (CR 613.4b).
#:
#: Widened (C02) to any `_SUBJECT`, several creature types, an "artifact
#: creature" noun and a trailing keyword grant: Reptil, Dinomorpher's "Until
#: end of turn, Reptil becomes a Dinosaur Hero with base power and toughness
#: 3/5 and gains reach and vigilance.", Mordenkainen's Polymorph's "... target
#: creature becomes a Dragon with base power and toughness 4/4 and gains
#: flying." and I Am Iron Man's "... target artifact or creature becomes an
#: artifact creature with base power and toughness 4/4 and gains flying."
#: CR 205.1b: "becomes an 'artifact creature'" retains every prior card type
#: and subtype, "a '[creature type] artifact creature'" every one but the
#: creature types, which it replaces; a bare creature-type list replaces the
#: creature types alone (CR 205.1a).
#:
#: Widened (sos T7) to two colours and a base P/T "each equal to <n>[ plus
#: <m>]" - Fractalize's "Until end of turn, target creature becomes a green
#: and blue Fractal with base power and toughness each equal to X plus 1."
#: X reaches this reader already substituted with the announced value (CR
#: 107.3a) by `machines/effects.create_continuous_effect`; the colours are
#: all set together in layer 5 (CR 613.1e), replacing every other colour.
#:
#: Widened (ecl T5) three ways, none of which a narrower sentence reads
#: differently:
#:
#: - **No duration** - Lizard, Connors's Curse's "up to one other target
#:   creature loses all abilities and becomes a green Lizard creature with
#:   base power and toughness 4/4." and Figure of Fable's own "{G/W}: This
#:   creature becomes a Kithkin Scout with base power and toughness 2/3."
#:   print none, so the effect lasts until the end of the game (CR 611.2a).
#: - **"<creature types> creature"** as the noun (the Lizard's) - CR 205.1a:
#:   the card type is *set* to creature and the creature types to the ones
#:   named, every other card type and subtype going with them.
#: - **A trailing ability list** after the base power and toughness - Figure
#:   of Destiny's "... with base power and toughness 8/8, flying, and first
#:   strike." and Figure of Fable's "... 7/8 and protection from each of your
#:   opponents." (CR 702.16k, CR 702.16i) - the object *has* them, a layer 6
#:   grant (CR 613.1f) from the same instruction (CR 613.6).
_BECOMES_CREATURE_TYPE_WITH_BASE_PT_RE = re.compile(
    rf"^(?:{_SUBJECT}) (?P<loses>loses all abilities and )?becomes an? "
    r"(?:(?P<color>(?:white|blue|black|red|green)(?: and (?:white|blue|black|red|green))?) )?"
    r"(?:(?P<artifact_types>(?:[a-z'-]+ )*?)(?P<artifact>artifact creature)"
    r"|(?P<creature_types>(?:[a-z'-]+ )+?)(?P<creature>creature)"
    r"|(?P<subtype>[a-z'-]+(?: [a-z'-]+)*?)) with base power and "
    r"toughness (?:(?P<power>\d+)/(?P<toughness>\d+)"
    r"|each equal to (?P<each>\d+)(?: plus (?P<plus>\d+))?)"
    r"(?:(?P<with_abilities>(?:,| and) (?!gains |loses )[a-z][a-z ,]*?))?"
    r"(?P<loses_after>,? (?:and )?loses all abilities)?"
    r"(?:,? and gains (?P<keywords>[a-z][a-z ,]*?))?(?P<until_eot> until end of turn)?\.?$",
    re.IGNORECASE,
)

#: "This creature becomes a Human Spirit Warrior with trample and lifelink."
#: (Warden of the First Tree's second step, once its "If this creature is a
#: Warrior, it ..." gate is read - `machines/becomes.py`) -
#: `_BECOMES_CREATURE_TYPE_WITH_BASE_PT_RE`'s twin with no base power and
#: toughness: the creature types set (CR 205.1a, layer 4) and each named
#: keyword granted (layer 6, CR 613.1f), until the end of the game when no
#: duration is printed (CR 611.2a).
_BECOMES_CREATURE_TYPE_WITH_ABILITIES_RE = re.compile(
    rf"^(?:{_SUBJECT}) becomes an? (?P<subtype>[a-z'-]+(?: [a-z'-]+)*?) "
    r"with (?!base power)(?P<abilities>[a-z][a-z ,]*?)(?P<until_eot> until end of turn)?\.?$",
    re.IGNORECASE,
)

#: "This creature becomes a Ferengi Scout with base power and toughness 3/4 and
#: gains "Whenever this creature becomes tapped, surveil 2."" / "... becomes a
#: Ferengi Officer and gains "You may play lands from your graveyard" and "You
#: may play an additional land on each of your turns."" (Nog, Ambitious Cadet)
#: - `_BECOMES_CREATURE_TYPE_WITH_BASE_PT_RE`'s twin whose granted abilities
#: are quoted lines (CR 113.1a-style granted abilities, layer 6), with the base
#: power and toughness optional. No duration printed, so until the end of the
#: game (CR 611.2a).
_BECOMES_CREATURE_TYPE_WITH_QUOTED_ABILITIES_RE = re.compile(
    rf"^(?:{_SUBJECT}) becomes an? (?P<subtype>[a-z'-]+(?: [a-z'-]+)*?)"
    r"(?: with base power and toughness (?P<power>\d+)/(?P<toughness>\d+))?"
    r" and gains (?P<quoted>\"[^\"]+\"(?: and \"[^\"]+\")*)\.?$",
    re.IGNORECASE,
)

#: "Target permanent becomes an artifact in addition to its other types until
#: end of turn." (Liquimetal Coating) - layer 4 (CR 613.1d), and "in addition
#: to" rather than a replacement: `add_type` keeps whatever types the
#: permanent already had, unlike `set_basic_land_type`'s CR 305.7 path (used
#: nowhere near this shape) which would strip them. `extra_type` is read
#: through the same `_OTHER_PERMANENT_TYPE_WORDS` map Karn's own "becomes a[n]
#: <type> creature" shape above uses.
#:
#: Widened to any `_SUBJECT` and an optional keyword grant riding on the same
#: sentence - Stone by Sunlight's "Until end of turn, target creature becomes
#: an artifact in addition to its other types and gains indestructible."
#: (duration-first, normalised before this is tried): layer 4 adds the type,
#: layer 6 the keywords (CR 613.1f), both until end of turn.
_BECOMES_TYPE_IN_ADDITION_RE = re.compile(
    rf"^(?:target permanent|{_SUBJECT}) becomes an? (?P<extra_type>[a-z]+) in addition to its "
    r"other types(?: and gains (?P<keywords>[a-z][a-z ,]*?))? until end of turn\.?$",
    re.IGNORECASE,
)

#: "<subject> becomes a[n] <creature type(s)> in addition to its other types
#: [and gains <keyword>[, <keyword>, ... and <keyword>]] until end of turn." -
#: Enter the Avatar State's "Until end of turn, target creature you control
#: becomes an Avatar in addition to its other types and gains flying, first
#: strike, lifelink, and hexproof." (duration-first, normalised before this is
#: tried) and Archangel Elspeth's -2 rider "It becomes an Angel in addition to
#: its other types and gains flying." (the anaphor rewritten to "target
#: creature" by `machines/effects.py`'s referent rider, and no duration at
#: all: CR 611.2a, "If no duration is stated, it lasts until the end of the
#: game"). The words are CR 205.3m creature
#: types, checked against the real list rather than accepted blind; a card
#: type in this slot is `_BECOMES_TYPE_IN_ADDITION_RE`'s own sentence instead.
#:
#: "his"/"her"/"their" alongside "its" - Sarkhan, Dragon Ascendant's own
#: "Sarkhan becomes a Dragon in addition to his other types and gains
#: flying." (normalised to "this permanent ... his other types" by
#: `self_normalized_effect_text`, which rewrites only the literal printed
#: name, never the pronoun after it): CR 205.1b's "in addition to its other
#: types" is the same addition whichever possessive a legendary creature's
#: own printed gender happens to use, so this reads any of them rather than
#: only the neuter one every other card in the pool used before.
_BECOMES_SUBTYPE_IN_ADDITION_RE = re.compile(
    rf"^{_SUBJECT} becomes an? (?P<subtypes>[A-Za-z][A-Za-z' ]*?) in addition to "
    r"(?:its|his|her|their) other types(?: and gains (?P<keywords>[a-z][a-z ,]*?))?"
    r"(?P<until_eot> until end of turn)?\.?$",
    re.IGNORECASE,
)

#: "<subject> becomes a[n] <creature type(s)> [until end of turn]." with no "in
#: addition to its other types" - Kargan Intimidator's "Target creature becomes a
#: Coward until end of turn." CR 205.1a: "when an effect sets one or more of an
#: object's subtypes, the new subtype(s) replaces any existing subtypes from the
#: appropriate set" - here the creature types - so the card types stay and the
#: creature types become exactly the named ones. The words are checked against
#: CR 205.3m's list (`_creature_type_words`); anything else in the slot (a card
#: type, a colour, a base power and toughness) is some other shape's sentence.
_BECOMES_CREATURE_TYPE_RE = re.compile(
    rf"^{_SUBJECT} becomes an? (?P<subtypes>[A-Za-z][A-Za-z' ]*?)"
    r"(?P<until_eot> until end of turn)?\.?$",
    re.IGNORECASE,
)

#: "Gain control of target creature until end of turn." - the control half of
#: Threaten and every card templated after it ("Untap target creature and gain
#: control of it until end of turn.", confirmed with `resolve_cards`), and of
#: Act of Treason's and Mark of Mutiny's identical clause.
#:
#: Layer 2 (CR 613.1b: "Layer 2: Control-changing effects are applied"), and a
#: duration this shape *requires*: an untimed "gain control of target
#: creature" (Mind Control, Control Magic) is an Aura's or enchantment's own
#: static ability (CR 611.3), which lasts as long as its source is on the
#: battlefield rather than until a cleanup step, and lands on this module's
#: static path instead. Requiring "until end of turn" is what keeps the two
#: apart, exactly as `_ANTHEM_RE` and `_MASS_PUMP_UNTIL_EOT_RE` are kept apart.
#:
#: "it" and "that creature" are admitted alongside `_SUBJECT` because the
#: printed clause is anaphoric - Threaten names its target in the *untap* half
#: of the same sentence and refers back to it here. Nothing is re-derived from
#: the pronoun: `targets` already carries what `machines/targeting.py`
#: legalised at CR 601.2c, the same contract every other shape here relies on.
_GAIN_CONTROL_UNTIL_EOT_RE = re.compile(
    rf"^(?:you )?gain control of (?:{_SUBJECT}|it|that creature|that permanent) "
    r"until end of turn\.?$",
    re.IGNORECASE,
)

#: "Target spell or permanent becomes white." (Purelace, confirmed with
#: `resolve_cards`) - layer 5, the colour-changing layer (CR 613.1e), and the
#: first shape this module reads into it that names a single object rather
#: than a board-wide class the way `_ALL_COLORS_RE` does.
#:
#: The subject alternation is deliberately wider than `_SUBJECT`: Purelace's
#: "target spell or permanent" reaches onto the stack, which none of the
#: pump/keyword shapes ever do (CR 609.2: "Effects apply only to permanents
#: unless the instruction's text states otherwise", and this instruction does
#: state otherwise). Nothing is re-derived from the phrase - `targets` already
#: carries whatever `machines/targeting.py` legalised at CR 601.2c - so the
#: alternation only has to *recognise* the shape.
#:
#: The duration group is optional because CR 611.2a takes the duration from
#: what the card states and Purelace states none: a colour laced on is
#: permanent. "becomes `<colour>` until end of turn" is admitted in the same
#: shape rather than as a second one, since the two differ only in `Duration`.
#:
#: Widened (ecl T5) to "all colors" - Tam, Mindful First-Year's "{T}: Target
#: creature you control becomes all colors until end of turn." and
#: Scrapbasket's "{1}: This creature becomes all colors until end of turn." -
#: every one of CR 105.1's five colours, set together in layer 5.
_BECOMES_COLOR_RE = re.compile(
    r"^(?:target spell or permanent|target permanent|target spell"
    rf"|{_SUBJECT}) becomes (?P<color>white|blue|black|red|green|all colors)"
    r"(?P<until_eot> until end of turn)?\.?$",
    re.IGNORECASE,
)

#: "Until your next turn, he becomes a land and gains "{T}: Add {U}"."
#: (Hydro-Man, Fluid Felon's end step trigger, confirmed with `resolve_cards`).
#: Layer 4 for the type (CR 613.1d) and layer 6 for the granted ability
#: (CR 613.1f), one ability in two layers (CR 613.6), lasting the "until
#: that player's next turn" duration CR 611.2a names.
#:
#: CR 205.1a - "the new card type(s) replaces any existing card types" - is
#: what the card's own reminder text spells out as "He's not a creature during
#: that time", and CR 205.3d ("An object can't gain a subtype that doesn't
#: correspond to one of that object's types") is why the creature types go with
#: it. The pronoun is read as a subject alongside "this permanent": the card
#: prints "he", and `self_normalized_effect_text` only rewrites the literal
#: printed name.
_SELF_BECOMES_TYPE_UNTIL_NEXT_TURN_RE = re.compile(
    r"^until your next turn, (?:he|she|it|they|this permanent|this creature) becomes an? "
    r'(?P<extra_type>[a-z]+)(?: and gains "(?P<ability>[^"]+)")?\.?$',
    re.IGNORECASE,
)


def _self_becomes_type_until_next_turn_builder(
    extra_type: Type, ability: str | None
) -> EffectBuilder:
    """`_SELF_BECOMES_TYPE_UNTIL_NEXT_TURN_RE`'s shape.

    The type change *replaces* (CR 205.1a), unlike `_becomes_type_in_addition_
    builder`'s CR 205.1b form - which is the whole difference between "becomes
    a land" and "becomes a land in addition to its other types", and the reason
    Blood Moon can then see it as a nonbasic land at all (CR 613.8a's
    dependency: making it a land changes the set of objects Blood Moon applies
    to).

    `until_next_turn_of` is the source's controller - the "your" of "until your
    next turn" (CR 611.2a: the continuous effect "lasts as long as stated by
    the spell or ability creating it").
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        become = SetTypesAndSubtypes(types=(extra_type,), subtypes=())

        effects: list[ContinuousEffect] = []
        for target in targets:
            effects.append(
                ContinuousEffect(
                    description=f"{source.name}: {target.name} becomes "
                    f"{with_indefinite_article(extra_type.value)}",
                    layer=Layer.TYPE,
                    timestamp=timestamp,
                    duration=Duration.UNTIL_YOUR_NEXT_TURN,
                    until_next_turn_of=source.controller,
                    selector=only_this_incarnation(target, target.zone_change_stamp),
                    modification=become,
                )
            )
            if ability is not None:
                effects.append(
                    ContinuousEffect(
                        description=f"{source.name}: {target.name} gains {ability}",
                        layer=Layer.ABILITY,
                        timestamp=timestamp,
                        duration=Duration.UNTIL_YOUR_NEXT_TURN,
                        until_next_turn_of=source.controller,
                        selector=only_this_incarnation(target, target.zone_change_stamp),
                        modification=grant_keyword(ability),
                    )
                )
        return effects

    return builder


#: A retention clause on its own - "It's still a land." - which
#: `_RETENTION_CLAUSE_RE` folds back into the sentence in front of it before
#: any shape is tried, so an animation and its retention are read as the one
#: ability they are (CR 205.1b: "Some effects change an object's card type ...
#: but specify that the object retains a prior card type").
#:
#: Folded rather than parsed separately on purpose. Parsed on its own it would
#: make *any* card carrying the clause look partly readable - Jolrael, Voice of
#: Zhalfir's "becomes an X/X green and blue Bird creature with flying and haste
#: ... where X is the number of cards in your hand. It's still a land." would
#: have produced the retention and nothing else, which is half an ability
#: (CR 608.2c has no notion of running half an instruction).
#:
#: The noun phrase is up to four plain words - supertypes, subtypes and the
#: card type, in any case ("It's still a Cave land." - Cavernous Maw) - and
#: never a word that would make it a clause of its own.
_RETENTION_CLAUSE_RE = re.compile(
    r"^[Ii]t's still an? (?!(?:\w+ ){0,3}(?:until|this|that|with|and|or|has|have|gains?)\b)"
    r"[A-Za-z-]+(?: [A-Za-z-]+){0,3}\.?$"
)


def is_retention_clause(sentence: str) -> bool:
    """`_RETENTION_CLAUSE_RE`'s shape, public: "It's still a `<type>`." (CR
    205.1b) never stands as an ability of its own - it only ever qualifies
    the type-changing sentence in front of it. `machines/effects.py` uses
    this to keep such a clause from being misread as an unread sibling
    instruction (`_plain_resolution_sentences`) the way any other trailing
    sentence would be.
    """
    return bool(_RETENTION_CLAUSE_RE.match(sentence.strip()))


def _fold_retention_clauses(sentences: list[str]) -> list[str]:
    """Join every bare "It's still a `<type>`." onto the sentence before it.

    The clause qualifies the type change in front of it (CR 205.1b) and is
    never an ability of its own, so it has to reach a shape as one sentence or
    the shape would read half of one.
    """
    folded: list[str] = []
    for sentence in sentences:
        if folded and _RETENTION_CLAUSE_RE.match(sentence.strip()):
            folded[-1] = f"{folded[-1].rstrip()} {sentence.strip()}"
            continue
        folded.append(sentence)
    return folded


#: "Enchanted creature is a Turtle with base power and toughness 0/1." - the
#: sentence an attached-creature pronoun rider ("It can't attack and loses
#: all abilities.") qualifies. Retro-Mutation and Spider-Man No More print
#: the rider as its own sentence; Lignify folds "and loses all abilities"
#: into the first.
_ATTACHED_IS_A_SUBTYPE_LEAD_RE = re.compile(r"^(?:enchanted|equipped) creature is an? [A-Z]", re.I)

#: The rider sentence itself - "It can't attack and loses all abilities." /
#: "It has defender and loses all other abilities." "It" is the attached
#: creature the sentence before named (CR 608.2c's later-text-refers-back
#: reading, applied to one static ability's two sentences).
_ATTACHED_PRONOUN_RIDER_RE = re.compile(
    r"^It (?:can'?t (?:attack|block)|has |loses all )", re.IGNORECASE
)


def _fold_attached_pronoun_riders(sentences: list[str]) -> list[str]:
    """Join a bare "It `<rider>`." onto the "Enchanted creature is a
    `<Subtype>` ..." sentence before it, so `_ATTACHED_CREATURE_IS_SUBTYPE_RE`
    reads the whole static ability as one - the same reason
    `_fold_retention_clauses` exists: half of it read alone would be worse
    than none."""
    folded: list[str] = []
    for sentence in sentences:
        if (
            folded
            and _ATTACHED_PRONOUN_RIDER_RE.match(sentence.strip())
            and _ATTACHED_IS_A_SUBTYPE_LEAD_RE.match(folded[-1].strip())
        ):
            folded[-1] = f"{folded[-1].rstrip()} {sentence.strip()}"
            continue
        folded.append(sentence)
    return folded


#: A permanent becoming a creature with a stated P/T - the "animation"
#: template, one shape whoever the subject is and however long it lasts:
#:
#: - **itself**, trailing duration: "This land becomes a 2/2 Assembly-Worker
#:   artifact creature until end of turn. It's still a land." (Mishra's
#:   Factory);
#: - **itself**, duration first, with colours and keywords: "Until end of
#:   turn, this land becomes a 7/7 blue Giant creature with ward {3}. It's
#:   still a land." (Hall of Storm Giants; Celestial Colonnade's "4/4 white and
#:   blue Elemental creature with flying and vigilance") - `_normalize_duration_
#:   first` has already moved the duration to the end, ahead of the folded
#:   retention sentence;
#: - **itself, for the rest of the game**: "This land becomes a 3/3 Elemental
#:   artifact creature that's still a land." (Stalking Stones);
#: - **a target**: "Up to one target land you control becomes an X/X green and
#:   blue Bird creature with flying and haste until end of turn ... It's still
#:   a land." (Jolrael, Voice of Zhalfir, X already substituted by
#:   `machines/effects.py`'s `_WHERE_X_IS_RE`);
#: - **an earlier target, by anaphora**: "It becomes a 0/0 Elemental creature
#:   with vigilance and haste that's still a land." (Nissa, Who Shakes the
#:   World's +1, after "Put three +1/+1 counters on up to one target
#:   noncreature land you control. Untap it."), "that land becomes a 0/0
#:   Elemental creature with haste that's still a land." (Wall of
#:   Resurgence).
#:
#: One ability in up to four layers (CR 613.6): layer 4 for the card types
#: and creature type (CR 613.1d), layer 5 for the colours (CR 613.1e), layer 6
#: for the keywords (CR 613.1f), sublayer 7b for the P/T (CR 613.4b), all on
#: one timestamp so nothing reorders against itself.
#:
#: CR 611.2a: "If no duration is stated, it lasts until the end of the game" -
#: so the absent "until end of turn" is `Duration.INDEFINITE`, not an error.
#:
#: CR 205.1b decides what happens to the old types: "It's still a land." /
#: "that's still a land" retains "all the object's prior card types,
#: supertypes, and subtypes" - a Forest Nissa animates is still a Forest, and
#: still taps for her extra {G}; "[creature type] artifact creature" retains
#: every prior type and subtype "other than creature types". Neither phrase
#: printed is CR 205.1a's plain replacement.
#:
#: The keyword slot is read lazily and then validated by
#: `_split_and_validate_keywords`, so "flying and vigilance", "vigilance and
#: haste" and "ward {3}" all read, and a quoted granted ability (Hive of the
#: Eye Tyrant's `"Whenever this creature attacks, ..."`) fails the whole
#: sentence rather than granting half of it.
_ANIMATION_RE = re.compile(
    r"^(?P<subject>[Tt]his (?:land|permanent|artifact|creature|enchantment)"
    r"|(?:[Uu]p to (?:one|two|three|\d+) )?(?:[Tt]arget|[Aa]nother target) [a-z]+(?: [a-z]+)*?"
    r"|[Ii]t|[Tt]hat (?:land|permanent|creature|artifact))"
    r" (?:becomes an?|become) (?:(?P<power>\d+)/(?P<toughness>\d+) )?"
    r"(?P<colors>(?:white|blue|black|red|green)(?:(?:,| and|, and) "
    r"(?:white|blue|black|red|green))* )?"
    r"(?P<subtype>[A-Z][A-Za-z'-]*(?: [A-Z][A-Za-z'-]*)? )?"
    r"(?P<types>(?:artifact |enchantment |land )*creatures?)"
    r"(?: with (?:(?:(?P<quoted_keywords>[^\"]+?) and )?\"(?P<granted>[^\"]+?)\.?\""
    r"|(?P<keywords>[^\"]+?)))?"
    r"(?: that(?:'s| are) still (?:an? )?(?P<retained_inline>(?:[A-Za-z-]+ ){0,3}[a-z]+))?"
    r"(?P<until_eot> until end of turn)?"
    r"(?P<while_tapped> for as long as this (?:land|permanent|artifact|creature|enchantment) "
    r"remains tapped)?\.?"
    r"(?:\s+[Ii]t's still an? (?P<retained>(?:[A-Za-z-]+ ){0,3}[a-z]+)\.?)?$"
)


def _animation_type_modifications(
    types: Sequence[Type], subtype: str | None, retained: Type | None
) -> list[Modification]:
    """What layer 4 does for one `_ANIMATION_RE` match (CR 613.1d).

    - retained ("still a land"): CR 205.1b keeps every prior card type and
      subtype, so the new types and the creature type are *added*;
    - "[creature type] artifact creature" with nothing retained: CR 205.1b's
      last sentence keeps every prior type and subtype except the creature
      types, which the new one replaces;
    - neither: CR 205.1a's replacement - the new types and the one subtype
      are all that is left (CR 205.3d takes the old subtypes with their
      types).
    """
    # "Construct Hero" is two creature types (CR 205.3m), each its own
    # subtype; a phrase the official list does not split (a two-word type
    # such as "Time Lord") stays whole.
    subtypes: tuple[str, ...] = (
        tuple(_creature_type_words(subtype) or [subtype]) if subtype is not None else ()
    )
    if retained is not None:
        added: list[Modification] = [add_type(card_type) for card_type in types]
        added.append(add_type(retained))
        added.extend(AddSubtype(subtype=each) for each in subtypes)
        return added
    if Type.ARTIFACT in types:
        added = [add_type(card_type) for card_type in types]
        if subtypes:
            # CR 205.1a: only an effect that *sets* a creature type replaces
            # the old ones. "Becomes a 4/4 artifact creature" (Firdoch Core,
            # Alloy Animist) names none, so every creature type stays.
            added.append(SetCreatureTypes(subtypes=subtypes))
        return added
    return [SetTypesAndSubtypes(types=tuple(types), subtypes=subtypes)]


def _animation_builder(
    power: int | None,
    toughness: int | None,
    colors: list[Color],
    subtype: str | None,
    types: list[Type],
    keywords: list[str],
    *,
    retained: Type | None,
    anaphoric: bool,
    duration: Duration,
    granted: str | None = None,
    granted_effects: EffectBuilder | None = None,
    every_creature_type: bool = False,
    while_source_tapped: bool = False,
) -> EffectBuilder:
    """`_ANIMATION_RE`'s shape.

    `while_source_tapped` is "for as long as this creature remains tapped"
    (CR 611.2b): every effect it builds carries `RemainsTapped` of the
    resolving ability's source, so it ends the first time that source is
    untapped and never starts if it is not tapped as the ability resolves.

    `every_creature_type` is the keyword slot's "all creature types" item
    (Mutavault's "a 2/2 creature with all creature types"): CR 205.3m's whole
    list of creature types, added in layer 4 (CR 613.1d) after the new card
    types, so the object is a creature by then and CR 205.3d lets it have
    them - the same "every creature type" fact changeling states (CR
    702.73a).

    `granted` is a quoted ability the animated object gains (CR 613.1f) -
    Great Hall of the Biblioplex's "with "Whenever you cast an instant or
    sorcery spell, this creature gets +1/+0 until end of turn."", Iron Man
    Armor's "with flying and "This creature gets +1/+1 for each artifact you
    control"". `granted_effects` is that quoted line's own builder when it is
    a static ability of the object itself: it is built on the animated object
    as its source, keyed by the granted text (`source_ability`) so a later
    layer-6 removal of the ability stops it (CR 613.6), for the same
    duration as the grant.

    The subject is `targets`, which `create_continuous_effect_of_ability`
    fills with what the ability targeted when its text names a target, and
    with the ability's own source when it does not - "this land" needs
    nothing more. "Up to one target ..." legally choosing zero (CR 115.6)
    leaves `targets` empty and animates nothing.

    An anaphoric subject ("it", "that land") refers back to an object an
    earlier instruction of the same ability named, never to the ability's own
    source - the source always calls itself "this". So the source is skipped
    when it is all `targets` holds: an ability whose target is gone
    (CR 608.2b) must animate nothing, not fall back to animating itself.

    The colour list is a *set* (CR 613.1e), not an addition: "becomes a 4/4
    white and blue Elemental creature" states the colours the object has.
    Ward is granted as its own instance (`grant_ability_instance`, CR 702.21a
    has no redundancy clause), every other keyword through `grant_ability`.
    """
    type_modifications: list[Modification] = _animation_type_modifications(types, subtype, retained)
    if every_creature_type:
        type_modifications.append(AddEveryCreatureType())

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        effects: list[ContinuousEffect] = []
        for target in targets:
            if anaphoric and target.id == source.id:
                continue
            stamp = only_this_incarnation(target, target.zone_change_stamp)
            named = f"{subtype} " if subtype is not None else ""
            stats = "" if power is None else f"{power}/{toughness} "
            description = f"{source.name}: {target.name} becomes " + with_indefinite_article(
                f"{stats}{named}" + " ".join(card_type.value for card_type in types)
            )
            for modification in type_modifications:
                effects.append(
                    ContinuousEffect(
                        description=description,
                        layer=Layer.TYPE,
                        timestamp=timestamp,
                        duration=duration,
                        selector=stamp,
                        modification=modification,
                    )
                )
            if colors:
                effects.append(
                    ContinuousEffect(
                        description=(
                            f"{source.name}: {target.name} becomes "
                            f"{' and '.join(color.value for color in colors)}"
                        ),
                        layer=Layer.COLOR,
                        timestamp=timestamp,
                        duration=duration,
                        selector=stamp,
                        modification=set_colors(*colors),
                    )
                )
            for keyword in keywords:
                effects.append(
                    ContinuousEffect(
                        description=f"{source.name}: {target.name} gains {keyword}",
                        layer=Layer.ABILITY,
                        timestamp=timestamp,
                        duration=duration,
                        selector=stamp,
                        modification=(
                            grant_ability_instance(keyword)
                            if keyword.lower().startswith("ward ")
                            else grant_ability(keyword)
                        ),
                    )
                )
            if power is not None and toughness is not None:
                effects.append(
                    ContinuousEffect(
                        description=(
                            f"{source.name}: {target.name} has base P/T {power}/{toughness}"
                        ),
                        layer=Layer.POWER_TOUGHNESS,
                        sublayer=Sublayer.SET,
                        timestamp=timestamp,
                        duration=duration,
                        selector=stamp,
                        modification=set_power_toughness(power, toughness),
                    )
                )
            if granted is not None:
                effects.append(
                    ContinuousEffect(
                        description=f"{source.name}: {target.name} gains {granted!r}",
                        layer=Layer.ABILITY,
                        timestamp=timestamp,
                        duration=duration,
                        selector=stamp,
                        modification=grant_ability(granted),
                    )
                )
            if granted_effects is not None:
                effects.extend(
                    effect.model_copy(
                        update={
                            "timestamp": timestamp,
                            "duration": duration,
                            "source_id": target.id,
                            "source_ability": granted,
                            "selector": stamp,
                        }
                    )
                    for effect in granted_effects(target, timestamp, [target], context)
                )
        if while_source_tapped:
            if source.zone_change_stamp is None:
                return []
            lasting = RemainsTapped(card_id=source.id, stamp=source.zone_change_stamp)
            return [
                effect.model_copy(
                    update={"duration": Duration.FOR_AS_LONG_AS, "condition": lasting}
                )
                for effect in effects
            ]
        return effects

    return builder


#: The animation keyword slot's last item "all creature types" - Mutavault's
#: "with all creature types", Soulstone Sanctuary's and Faceless Haven's "with
#: vigilance and all creature types" (CR 205.3m) - which is a layer 4 type
#: grant, not a keyword, so it is split off before the keyword validator.
_ALL_CREATURE_TYPES_ITEM_RE = re.compile(
    r"^(?:(?P<keywords>.+?),? and )?all creature types$", re.IGNORECASE
)


def _singular_type_word(word: str) -> str:
    """ "creatures" / "lands" (a plural animation: "up to two target lands ...
    become 3/3 Wolf creatures ... that are still lands") read as the card type
    each names."""
    return word[:-1] if word.endswith("s") and _card_type_word(word) is None else word


def _parse_animation_sentence(sentence: str) -> EffectBuilder | None:
    """`_ANIMATION_RE`'s match turned into its builder, or `None`."""
    match = _ANIMATION_RE.fullmatch(sentence)
    if match is None:
        return None
    types = [_card_type_word(_singular_type_word(word)) for word in match.group("types").split()]
    if any(card_type is None for card_type in types):
        return None
    retained_phrase = match.group("retained") or match.group("retained_inline")
    # "It's still a Cave land": the phrase's last word is the card type; the
    # words before it are subtypes or supertypes CR 205.1b already keeps.
    retained_word = retained_phrase.split()[-1] if retained_phrase is not None else None
    retained = (
        _card_type_word(_singular_type_word(retained_word)) if retained_word is not None else None
    )
    if retained_word is not None and retained is None:
        return None
    keywords: list[str] = []
    raw_keywords = match.group("keywords") or match.group("quoted_keywords")
    every_creature_type = False
    if raw_keywords is not None and (
        every := _ALL_CREATURE_TYPES_ITEM_RE.fullmatch(raw_keywords.strip())
    ):
        every_creature_type = True
        raw_keywords = every.group("keywords")
    if raw_keywords is not None:
        validated = _split_and_validate_keywords(raw_keywords)
        if validated is None:
            return None
        keywords = validated
    granted = match.group("granted")
    granted_effects: EffectBuilder | None = None
    if granted is not None:
        granted = granted.strip() + "."
        # CR 613.1f: the quoted ability is added in layer 6 like any other
        # grant. One that is itself a self static ("This creature gets +1/+1
        # for each artifact you control", Iron Man Armor) also has to *apply*
        # while it is had - read it now through this module's own parser; a
        # quoted trigger or activated ability needs nothing more than the
        # grant (`machines/triggers.added_ability_lines` finds it). A quoted
        # self static this parser cannot read fails the whole sentence closed.
        if re.match(r"^this (?:creature|permanent)\b", granted, re.IGNORECASE):
            granted_effects = _parse_layer_sentence(granted)
            if granted_effects is None:
                return None
            if match.group("power") is None:
                # The quoted line defines the stats itself ("This creature's
                # power and toughness are each equal to the number of creature
                # cards in your graveyard", Svogthos): it is read again on
                # every board computation as a static ability the creature
                # has (`sync_granted_ability_texts`), so it follows the count
                # (CR 611.3a) instead of freezing one built here.
                granted_effects = None
    raw_colors = match.group("colors")
    colors = (
        [_COLOR_WORDS[word] for word in re.findall(r"[a-z]+", raw_colors) if word in _COLOR_WORDS]
        if raw_colors
        else []
    )
    subtype = match.group("subtype")
    subject = match.group("subject").lower()
    if match.group("power") is None and granted is None:
        return None  # no stats and nothing to define them: not an animation
    return _animation_builder(
        int(match.group("power")) if match.group("power") else None,
        int(match.group("toughness")) if match.group("toughness") else None,
        colors,
        subtype.strip() if subtype else None,
        [card_type for card_type in types if card_type is not None],
        keywords,
        retained=retained,
        anaphoric=subject == "it" or subject.startswith("that "),
        duration=(Duration.UNTIL_END_OF_TURN if match.group("until_eot") else Duration.INDEFINITE),
        granted=granted,
        granted_effects=granted_effects,
        every_creature_type=every_creature_type,
        while_source_tapped=bool(match.group("while_tapped")),
    )


# --------------------------------------------------------------------------
# Board-wide static shapes, keyed by the printed sentence rather than the name
# --------------------------------------------------------------------------
#
# CR 604.2: "Static abilities create continuous effects ... These effects are
# active as long as the permanent with the ability remains on the battlefield",
# and CR 611.3b: "The effect applies at all times that the permanent generating
# it is on the battlefield". Neither rule mentions the card's name, and that is
# the whole point of this section: a sentence, not a name, is what generates the
# effect. Blood Moon and Harbinger of the Seas print the same sentence with a
# different basic land type in it; Dryad of the Ilysian Grove and Leyline of the
# Guildpact print the same sentence verbatim. Keyed by name, the second card of
# each pair silently did nothing - not even a `LayerNotice`, since these shapes
# do not open the way `_LOOKS_LIKE_LAYER_EFFECT_RE`'s pump/anthem ones do.

#: "This enchantment becomes a Bear creature in addition to its other types
#: and gains "This creature's power and toughness are each equal to the number
#: of lands you control."" (Beorn's Hospitality) and its until-end-of-turn
#: twin "Until end of turn, this enchantment becomes a Monk Avatar creature
#: ... and gains "... equal to the number of lore counters on it."" (Myth
#: Realized; `_normalize_duration_first` has already moved the duration to
#: the end). One instruction in three layers - see
#: `_self_becomes_creature_with_pt_ability_builder`.
_SELF_BECOMES_CREATURE_WITH_PT_ABILITY_RE = re.compile(
    r"^this (?:enchantment|artifact|land|permanent) becomes an? "
    r"(?P<subtypes>[A-Z][A-Za-z'-]*(?: [A-Z][A-Za-z'-]*)*) "
    r"(?P<types>(?:artifact |enchantment )*creature) in addition to its other types "
    r"and gains [\"“](?P<granted>this creature['’]s power and toughness are each equal to "
    r"the number of (?P<counted>[^\"”]+?))\.?[\"”]"
    r"(?P<until_eot> until end of turn)?\.?$",
    re.IGNORECASE,
)

#: The two counted phrases `_SELF_BECOMES_CREATURE_WITH_PT_ABILITY_RE`'s
#: quoted ability is read with: "`<qualifier>` you control" and "`<kind>`
#: counters on it".
_GRANTED_PT_COUNT_YOU_CONTROL_RE = re.compile(r"^(?P<qualifier>[a-z]+) you control$", re.I)
_GRANTED_PT_COUNT_COUNTERS_RE = re.compile(r"^(?P<kind>[a-z+/0-9-]+) counters on it$", re.I)


def _granted_pt_count(counted: str) -> Count | None:
    """The `Count` a granted "power and toughness are each equal to the number
    of `<counted>`" reads, relative to the object that has the ability - or
    `None` for a phrase this module cannot count (fail closed)."""
    counted = counted.strip()
    if match := _GRANTED_PT_COUNT_YOU_CONTROL_RE.fullmatch(counted):
        qualifier = match.group("qualifier")
        card_type = _card_type_word(qualifier)
        if card_type is not None:
            return CountPermanentsControlledByItsController(card_type=card_type)
        subtype = _singular_subtype_word(qualifier)
        if subtype is not None:
            return CountPermanentsControlledByItsController(subtype=subtype)
        return None
    if match := _GRANTED_PT_COUNT_COUNTERS_RE.fullmatch(counted):
        return CountCountersOnIt(counter=match.group("kind").lower())
    return None


def _self_becomes_creature_with_pt_ability_builder(
    subtypes: Sequence[str],
    types: Sequence[Type],
    granted: str,
    count: Count,
    duration: Duration,
) -> EffectBuilder:
    """`_SELF_BECOMES_CREATURE_WITH_PT_ABILITY_RE`'s shape.

    - layer 4 (CR 613.1d): the new card types and creature subtypes are
      *added* - "in addition to its other types" (CR 205.1b);
    - layer 6 (CR 613.1f): the quoted ability is added;
    - sublayer 7b (CR 613.4b): that ability sets power and toughness to the
      count. It is not a characteristic-defining ability - CR 604.3a's fourth
      criterion excludes "an ability that an object grants to itself" - so it
      is never 7a. Its timestamp is the grant's (CR 613.7a: the later of the
      object's and the creating effect's), and it is keyed to the granted
      text (`source_ability`) so a later layer-6 removal of that ability
      stops it before it ever applies (CR 613.6).

    The subject is the ability's own source (`targets` holds it, since the
    text names no target); a source that is no longer this object (CR 400.7)
    is not in `targets` and nothing is built.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        effects: list[ContinuousEffect] = []
        for target in targets:
            selector = only_this_incarnation(target, target.zone_change_stamp)
            named = " ".join(subtypes)
            for modification in (
                *(add_type(card_type) for card_type in types),
                *(AddSubtype(subtype=subtype) for subtype in subtypes),
            ):
                effects.append(
                    ContinuousEffect(
                        description=f"{source.name}: {target.name} becomes a {named} creature",
                        layer=Layer.TYPE,
                        timestamp=timestamp,
                        duration=duration,
                        selector=selector,
                        modification=modification,
                    )
                )
            effects.append(
                ContinuousEffect(
                    description=f"{source.name}: {target.name} gains {granted!r}",
                    layer=Layer.ABILITY,
                    timestamp=timestamp,
                    duration=duration,
                    selector=selector,
                    modification=grant_ability(granted),
                )
            )
            effects.append(
                ContinuousEffect(
                    description=f"{target.name}: {granted}",
                    layer=Layer.POWER_TOUGHNESS,
                    sublayer=Sublayer.SET,
                    timestamp=timestamp,
                    duration=duration,
                    source_id=target.id,
                    source_ability=granted,
                    selector=selector,
                    modification=define_power_toughness(count),
                )
            )
        return effects

    return builder


def _parse_self_becomes_creature_with_pt_ability(sentence: str) -> EffectBuilder | None:
    """`_SELF_BECOMES_CREATURE_WITH_PT_ABILITY_RE`'s match turned into its
    builder, or `None` (an uncountable quoted phrase fails closed)."""
    match = _SELF_BECOMES_CREATURE_WITH_PT_ABILITY_RE.fullmatch(sentence)
    if match is None:
        return None
    types = [_card_type_word(word) for word in match.group("types").split()]
    if any(card_type is None for card_type in types):
        return None
    count = _granted_pt_count(match.group("counted"))
    if count is None:
        return None
    granted = match.group("granted").strip()
    granted = granted[0].upper() + granted[1:] + "."
    return _self_becomes_creature_with_pt_ability_builder(
        match.group("subtypes").split(),
        [card_type for card_type in types if card_type is not None],
        granted,
        count,
        Duration.UNTIL_END_OF_TURN if match.group("until_eot") else Duration.INDEFINITE,
    )


#: "<subject> gains <keyword(s)> for as long as this Saga remains on the
#: battlefield." (Old Fat Spider Can't See Me's chapter I) and "... for as
#: long as you control this creature." (Aegis Angel, Kyodai, Soul of
#: Kamigawa): a layer 6 grant (CR 613.1f) with CR 611.2b's "for as long as"
#: duration, which is the *source's* - the Saga, the Angel - not the
#: target's.
_KEYWORD_GRANT_FOR_AS_LONG_RE = re.compile(
    rf"^(?:{_SUBJECT}) gains? (?P<keywords>[a-z][a-z ,]*?) for as long as "
    r"(?:(?P<remains>this (?:saga|creature|enchantment|artifact|permanent|land)) "
    r"remains on the battlefield"
    r"|you control (?P<controls>this (?:saga|creature|enchantment|artifact|permanent|land)))"
    r"\.?$",
    re.IGNORECASE,
)


def _keyword_grant_for_as_long_builder(
    keywords: Sequence[str], *, while_controlled: bool
) -> EffectBuilder:
    """`_KEYWORD_GRANT_FOR_AS_LONG_RE`'s shape. The condition is built off the
    resolving ability's own source as it resolves: `RemainsOnBattlefield` for
    "remains on the battlefield", `YouStillControl` (its controller now) for
    "you control". A source already gone makes the condition false at once,
    and CR 611.2b's "If the 'for as long as' duration never starts, the
    effect does nothing" is then `ContinuousEffects.add`'s own refusal."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        if source.zone_change_stamp is None:
            return []
        condition: Condition
        if while_controlled:
            if source.controller is None:
                return []
            condition = YouStillControl(
                card_id=source.id, stamp=source.zone_change_stamp, controller=source.controller
            )
        else:
            condition = RemainsOnBattlefield(card_id=source.id, stamp=source.zone_change_stamp)
        return [
            ContinuousEffect(
                description=f"{source.name}: {target.name} gains {keyword}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                duration=Duration.FOR_AS_LONG_AS,
                condition=condition,
                selector=only_this_incarnation(target, target.zone_change_stamp),
                modification=grant_keyword(keyword),
            )
            for target in targets
            for keyword in keywords
        ]

    return builder


#: "Nonbasic lands are Mountains." (Blood Moon, Magus of the Moon) / "Nonbasic
#: lands are Islands." (Harbinger of the Seas, confirmed with `resolve_cards`).
#: Layer 4 (CR 613.1d), and CR 305.7 is what makes it removal as much as a type
#: change: "If an effect sets a land's subtype to one or more of the basic land
#: types, the land no longer has its old land type. It loses all abilities
#: generated from its rules text, its old land types, and any copy effects".
#: Only the five basic land types (CR 305.6) are admitted, since CR 305.7 is
#: written about exactly those.
_NONBASIC_LANDS_ARE_RE = re.compile(
    r"^nonbasic lands are (?P<subtype>plains|islands|swamps|mountains|forests)\.?$",
    re.IGNORECASE,
)

#: "Lands you control are every basic land type in addition to their other
#: types." (Dryad of the Ilysian Grove, Leyline of the Guildpact - both
#: confirmed with `resolve_cards`). Layer 4 (CR 613.1d); "in addition to" is
#: CR 205.1b's retaining form, not CR 305.7's setting one, so nothing is lost,
#: and each basic type gained brings its intrinsic mana ability along
#: (CR 305.6).
_LANDS_ARE_EVERY_BASIC_TYPE_RE = re.compile(
    r"^lands you control are every basic land type in addition to their other types\.?$",
    re.IGNORECASE,
)

#: "Each land is a Swamp in addition to its other land types." (Urborg, Tomb of
#: Yawgmoth) / "Each land is a Forest ..." (Yavimaya, Cradle of Growth). Layer 4
#: (CR 613.1d), CR 205.1b again, CR 305.6 for the mana ability that comes with
#: the type.
_EACH_LAND_IS_RE = re.compile(
    r"^each land is an? (?P<subtype>plains|island|swamp|mountain|forest) in addition to "
    r"its other land types\.?$",
    re.IGNORECASE,
)

#: "Nontoken artifacts you control are lands in addition to their other types."
#: (Toph, the First Metalbender). Layer 4 (CR 613.1d) and CR 205.1b's "retains
#: a prior card type" wording - the board-wide, card-type twin of the land-type
#: grants above. Both nouns are read through `_card_type_word`, so anything
#: outside CR 300.1's card types fails the match rather than granting a
#: made-up type.
_BOARD_WIDE_TYPE_GRANT_RE = re.compile(
    r"^(?P<nontoken>nontoken )?(?P<subject>[a-z]+) you control are (?P<granted>[a-z]+) "
    r"in addition to their other types\.?$",
    re.IGNORECASE,
)

#: "As long as this creature is on the battlefield, it's a land in addition
#: to its other types." (Awakened Skyclave). The battlefield clause is
#: required: a bare "It's a `<type>` ..." is resolution text about another
#: object (Infernal Vessel, Portal to Phyrexia). A static ability functions only
#: on the battlefield (CR 113.6), so "as long as this ... is on the
#: battlefield" states no further condition. Layer 4 (CR 613.1d), additive by
#: CR 205.1b. Every word must be a CR 205.2a card type or a CR 205.3 subtype.
_SELF_TYPE_GRANT_RE = re.compile(
    r"^as long as this [a-z]+ is on the battlefield, "
    r"(?:it's|it is|this [a-z]+ is) (?:also )?an? (?P<words>[a-z][a-z -]*?) "
    r"in addition to its other types\.?$",
    re.IGNORECASE,
)

#: The five basic land types as a sentence spells them, singular or plural, to
#: the stored subtype - `add_subtype`/`set_basic_land_type` both want "Island",
#: never "Islands" (CR 205.3i's land types are stored singular).
_BASIC_LAND_TYPE_WORDS: dict[str, str] = {
    word: subtype
    for subtype in BASIC_LAND_TYPES
    for word in (subtype.lower(), f"{subtype.lower()}s")
}


def _nonbasic_lands_are_builder(subtype: str) -> EffectBuilder:
    """`_NONBASIC_LANDS_ARE_RE`'s shape - Blood Moon's, and every printing that
    says the same thing about a different basic land type.

    Layer 4 (CR 613.1d). CR 305.7 makes this a *setting* effect rather than an
    additive one, so `set_basic_land_type` replaces the land's subtypes and its
    rules-text abilities with the one basic type and the intrinsic mana ability
    that comes with it (CR 305.6). "Nonbasic" is the supertype question
    (CR 205.4c, CR 305.8: "Any land that doesn't have this supertype is a
    nonbasic land, even if it has a basic land type"), which is exactly what
    `nonbasic_lands` asks.
    """
    # "Plains" is already plural (CR 205.3i spells the land type that way), so
    # the printed sentence never doubles the "s".
    plural = subtype if subtype == "Plains" else f"{subtype}s"
    sentence = f"Nonbasic lands are {plural}."

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=f"{source.name}: nonbasic lands are {plural}",
                layer=Layer.TYPE,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, sentence),
                selector=nonbasic_lands,
                modification=set_basic_land_type(subtype, BASIC_LAND_TYPES[subtype]),
            )
        ]

    return builder


def _lands_are_every_basic_type_builder(line: str) -> EffectBuilder:
    """`_LANDS_ARE_EVERY_BASIC_TYPE_RE`'s shape - Dryad of the Ilysian Grove's
    and Leyline of the Guildpact's identical sentence.

    Layer 4 (CR 613.1d). "In addition to their other types" is CR 205.1b, so
    nothing is stripped - this is not CR 305.7's setting form - and every basic
    type gained carries its intrinsic "{T}: Add [mana symbol]" with it
    (CR 305.6), which is why one of these turns every land into a five-colour
    source.

    Neither card's *other* lines are this shape's business: Dryad's extra land
    drop is CR 611.3d's rule-modifying grant (`additional_land_plays`), and
    Leyline of the Guildpact's "Each nonland permanent you control is all
    colors" is a layer 5 effect (CR 613.1e) no shape here reads yet.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=f"{source.name}: your lands are every basic land type",
                layer=Layer.TYPE,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=lands_controlled_by(source.controller),
                modification=add_basic_land_types,
            )
        ]

    return builder


def _each_land_is_builder(subtype: str, line: str) -> EffectBuilder:
    """`_EACH_LAND_IS_RE`'s shape - Urborg, Tomb of Yawgmoth's and Yavimaya,
    Cradle of Growth's. Layer 4 (CR 613.1d), additive (CR 205.1b), with the
    intrinsic mana ability the type carries (CR 305.6).
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=f"{source.name}: each land is {with_indefinite_article(subtype)}",
                layer=Layer.TYPE,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=every_land,
                modification=add_subtype(subtype, BASIC_LAND_TYPES[subtype]),
            )
        ]

    return builder


def _self_type_grant_builder(
    types: tuple[Type, ...], subtypes: tuple[str, ...], line: str
) -> EffectBuilder:
    """`_SELF_TYPE_GRANT_RE`'s shape: the source itself gains each card type
    and subtype named, keeping every other (CR 205.1b), in layer 4
    (CR 613.1d)."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        modifications = [add_type(each) for each in types] + [
            add_subtype(each) for each in subtypes
        ]
        return [
            ContinuousEffect(
                description=f"{source.name}: is also {' '.join([*subtypes, *types])}",
                layer=Layer.TYPE,
                timestamp=timestamp,
                order=order,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=modification,
            )
            for order, modification in enumerate(modifications)
        ]

    return builder


#: Multiversal Passage's own "This land is the chosen type." - CR 614.12a's
#: choice (`chosen_type.py`'s `_CHOOSE_A_BASIC_LAND_TYPE_RE` in
#: `machines/replacement.py`) read back as a self-only, unconditional layer 4
#: type-setting effect, `_nonbasic_lands_are_builder`'s own board-wide shape
#: narrowed to one permanent and one already-recorded type instead of a
#: printed one.
_THIS_LAND_IS_CHOSEN_TYPE_RE = re.compile(r"^this land is the chosen type\.?$", re.IGNORECASE)


#: "Enchanted land is the chosen type." (Convincing Mirage) - Multiversal
#: Passage's setting effect (CR 305.7) aimed at the land this Aura is attached
#: to (CR 303.4b) instead of at the source itself.
_ENCHANTED_LAND_IS_CHOSEN_TYPE_RE = re.compile(
    r"^enchanted land is the chosen type\.?$", re.IGNORECASE
)


def _self_chosen_basic_land_type_builder(line: str, *, enchanted: bool = False) -> EffectBuilder:
    """`_THIS_LAND_IS_CHOSEN_TYPE_RE`'s shape.

    Layer 4 (CR 613.1d), setting rather than additive (CR 305.7 - no "in
    addition to its other types" is printed, unlike Thran Portal's own
    "This land is the chosen type in addition to its other types.", a
    different sentence this regex does not match): `set_basic_land_type`
    replaces the land's subtypes and rules-text abilities with the chosen
    basic type and its intrinsic mana ability, the identical modification
    `_nonbasic_lands_are_builder` gives Blood Moon's board-wide effect, just
    over `_only(source.id)` - this one permanent - instead of every nonbasic
    land, and over `chosen_basic_land_type_of(source)` instead of a type
    fixed at parse time.

    No choice recorded (a permanent that somehow entered without it) grants
    nothing rather than guessing one, the same posture `_chosen_type_anthem_
    builder`'s own missing-choice case already takes.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        chosen = chosen_basic_land_type_of(source)
        mana_ability = BASIC_LAND_TYPES.get(chosen) if chosen is not None else None
        target_id = source.attached_to if enchanted else source.id
        if chosen is None or mana_ability is None or target_id is None:
            return []
        return [
            ContinuousEffect(
                description=f"{source.name}: the land is the chosen type ({chosen})",
                layer=Layer.TYPE,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(target_id),
                modification=set_basic_land_type(chosen, mana_ability),
            )
        ]

    return builder


#: "This creature is the chosen type in addition to its other types." (Metallic
#: Mimic, Roaming Throne) / "This land is the chosen type in addition to its
#: other types." (Thran Portal) - the additive twin of Multiversal Passage's
#: setting sentence just above (CR 205.1b / CR 305.7 contrast: nothing is
#: lost, the choice from CR 614.12a is added).
_SELF_CHOSEN_TYPE_IN_ADDITION_RE = re.compile(
    r"^this (?P<kind>creature|land|permanent) is the chosen type in addition to its other "
    r"types\.?$",
    re.IGNORECASE,
)


def _self_chosen_type_in_addition_builder(kind: str, line: str) -> EffectBuilder:
    """`_SELF_CHOSEN_TYPE_IN_ADDITION_RE`'s shape: layer 4 (CR 613.1d), adding
    the creature type (CR 205.3m) or basic land type (CR 305.6, with its
    intrinsic mana ability) the permanent recorded as it entered. No recorded
    choice grants nothing rather than guessing one."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        if kind == "land":
            chosen = chosen_basic_land_type_of(source)
            mana_ability = BASIC_LAND_TYPES.get(chosen) if chosen is not None else None
            if chosen is None or mana_ability is None:
                return []
            modification = add_subtype(chosen, mana_ability)
        else:
            choice = source.choice
            if choice is None or choice.kind is not ChoiceKind.CREATURE_TYPE or not choice.value:
                return []
            chosen = choice.value
            modification = add_subtype(chosen)
        return [
            ContinuousEffect(
                description=f"{source.name}: is the chosen type ({chosen}) in addition",
                layer=Layer.TYPE,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=modification,
            )
        ]

    return builder


#: "Permanents with ice counters on them are snow." (Rimefeather Owl) -
#: CR 205.4 supertypes are granted in layer 4 (CR 613.1d) to whoever has the
#: counter, whoever controls it.
_PERMANENTS_WITH_COUNTER_ARE_SUPERTYPE_RE = re.compile(
    r"^permanents with (?P<counter>[a-z]+) counters on them are (?P<supertype>snow)\.?$",
    re.IGNORECASE,
)


def _permanents_with_counter_gain_supertype_builder(
    counter: str, supertype: Supertype, line: str
) -> EffectBuilder:
    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=(
                    f"{source.name}: permanents with {counter} counters are {supertype.value}"
                ),
                layer=Layer.TYPE,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=PermanentsWithCounter(counter=counter),
                modification=AddSupertype(supertype=supertype),
            )
        ]

    return builder


#: "<Subject> get(s) +N/+N for each <count>." where `<count>` is anything a
#: characteristic-defining ability could count (`_cda_base_count`), a counter
#: on the source, or a controlled-and-graveyard double count: Aura Gnarlid's
#: "for each Aura on the battlefield", Joraga Warcaller's "Other Elf creatures
#: you control get +1/+1 for each +1/+1 counter on this creature.", Banner of
#: Kinship's chosen-type group, Cid's "Artifact creatures and Heroes you
#: control ... for each Artificer you control and each Artificer card in your
#: graveyard.". CR 613.4c: sublayer 7c, recomputed continuously (CR 611.3a).
_PUMP_PER_COUNT_RE = re.compile(
    r"^(?P<subject>.+?) gets? (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+) for each "
    r"(?P<each>.+?)\.?$",
    re.IGNORECASE,
)
_PUMP_PER_COUNTER_ON_SOURCE_RE = re.compile(
    r"^(?P<counter>[+\-0-9/]+|[a-z]+) counters? on (?:this|it) (?:creature|artifact|permanent|"
    r"enchantment|land)$",
    re.IGNORECASE,
)
_PUMP_PER_CONTROLLED_AND_GRAVEYARD_RE = re.compile(
    r"^(?P<qualifier>[a-z]+) you control and each (?P=qualifier) cards? in your graveyard$",
    re.IGNORECASE,
)
_PUMP_SUBJECT_SELF_RE = re.compile(r"^this (?:creature|token|permanent)$", re.IGNORECASE)
_PUMP_SUBJECT_CHOSEN_TYPE_RE = re.compile(
    r"^creatures you control of the chosen type$", re.IGNORECASE
)
_PUMP_SUBJECT_OTHER_SUBTYPE_RE = re.compile(
    r"^other (?P<subtype>[a-z]+) creatures you control$", re.IGNORECASE
)
_PUMP_SUBJECT_ALL_CREATURES_RE = re.compile(r"^creatures you control$", re.IGNORECASE)
_PUMP_SUBJECT_SUBTYPE_RE = re.compile(r"^(?P<subtype>[a-z]+) you control$", re.IGNORECASE)
#: "other creature you control with a +1/+1 counter on it" (High Sentinels of Arashin).
_PUMP_PER_OTHER_WITH_COUNTER_RE = re.compile(
    r"^other (?P<card_type>[a-z]+) you control with an? (?P<counter>[+\-0-9/]+|[a-z]+) "
    r"counter on (?:it|them)$",
    re.IGNORECASE,
)
_PUMP_SUBJECT_TYPE_AND_SUBTYPE_RE = re.compile(
    r"^(?P<card_type>[a-z]+) creatures and (?P<subtype>[a-z]+) you control$", re.IGNORECASE
)


def _pump_per_count_builder(sentence: str) -> EffectBuilder | None:
    """`_PUMP_PER_COUNT_RE`'s shape, failing closed (`None`) on a subject or
    count it cannot read."""
    match = _PUMP_PER_COUNT_RE.fullmatch(sentence.strip())
    if match is None:
        return None
    subject = match.group("subject").strip()
    each = match.group("each").strip().lower()
    power, toughness = int(match.group("power")), int(match.group("toughness"))

    selector_for: Callable[[CardState], Selector | None]
    if _PUMP_SUBJECT_SELF_RE.fullmatch(subject):

        def selector_for(source: CardState) -> Selector | None:
            return _only(source.id)

    elif _PUMP_SUBJECT_CHOSEN_TYPE_RE.fullmatch(subject):

        def selector_for(source: CardState) -> Selector | None:
            chosen = chosen_creature_type_of(source)
            if chosen is None:
                return None
            return creatures_controlled_by_with_subtype(source.controller, [chosen])

    elif other := _PUMP_SUBJECT_OTHER_SUBTYPE_RE.fullmatch(subject):
        other_subtype = _singular_subtype_word(other.group("subtype"))
        if other_subtype is None:
            return None

        def selector_for(source: CardState) -> Selector | None:
            return creatures_controlled_by_with_subtype(
                source.controller, [other_subtype], other_than=source.id
            )

    elif _PUMP_SUBJECT_ALL_CREATURES_RE.fullmatch(subject):
        # "Creatures you control get +1/+1 for each unity counter on this
        # enchantment" (Call for Unity): every creature its controller has.
        def selector_for(source: CardState) -> Selector | None:
            return creatures_controlled_by(source.controller)

    elif (plural := _PUMP_SUBJECT_SUBTYPE_RE.fullmatch(subject)) and (
        plural_subtype := _singular_subtype_word(plural.group("subtype"))
    ):
        # "Squirrels you control get +1/+1 for each acorn counter on this
        # artifact" (Chitterspitter): every creature of that type, the source
        # included when it is one.
        def selector_for(source: CardState) -> Selector | None:
            return creatures_controlled_by_with_subtype(source.controller, [plural_subtype])

    elif combined := _PUMP_SUBJECT_TYPE_AND_SUBTYPE_RE.fullmatch(subject):
        combined_type = _card_type_word(combined.group("card_type"))
        combined_subtype = _singular_subtype_word(combined.group("subtype"))
        if combined_type is None or combined_subtype is None:
            return None

        def selector_for(source: CardState) -> Selector | None:
            return CreaturesControlledByWithAnyQuality(
                username=source.controller,
                card_types=(combined_type,),
                subtypes=(combined_subtype,),
            )

    else:
        return None

    count_factory: Callable[[CardState, LayerContext], Count] | None
    counter_match = _PUMP_PER_COUNTER_ON_SOURCE_RE.fullmatch(each)
    double = _PUMP_PER_CONTROLLED_AND_GRAVEYARD_RE.fullmatch(each)
    if counter_match is not None:
        kind = counter_match.group("counter").lower()
        count_factory = lambda source, context: CountCountersOnObject(  # noqa: E731
            object_id=source.id, counter=kind
        )
    elif other_with := _PUMP_PER_OTHER_WITH_COUNTER_RE.fullmatch(each):
        other_type = _card_type_word(other_with.group("card_type"))
        if other_type is None:
            return None
        other_kind = other_with.group("counter").lower()
        count_factory = lambda source, context: CountOtherPermanentsWithCounter(  # noqa: E731
            source_id=source.id, card_type=other_type, counter=other_kind
        )
    elif double is not None:
        qualifier = double.group("qualifier")
        double_type = _card_type_word(qualifier)
        double_subtype = None if double_type is not None else _singular_subtype_word(qualifier)
        if double_type is None and double_subtype is None:
            return None

        def count_factory(source: CardState, context: LayerContext) -> Count:
            return CountControlledAndGraveyardCards(
                username=source.controller,
                card_type=double_type,
                subtype=double_subtype,
                graveyard_count=sum(
                    1
                    for state in context.graveyard_of(source.controller)
                    if (
                        double_type in state.types
                        if double_type is not None
                        else any(word.lower() == double_subtype for word in state.subtypes)
                    )
                ),
            )
    else:
        base = _cda_base_count(f"the number of {each}")
        if base is None:
            return None
        count_factory = base

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        selector = selector_for(source)
        if selector is None:
            return []
        return [
            ContinuousEffect(
                description=(
                    f"{source.name}: {subject} get {power:+d}/{toughness:+d} for each {each}"
                ),
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.MODIFY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, sentence),
                selector=selector,
                modification=modify_power_toughness_per(
                    count_factory(source, context), power, toughness
                ),
            )
        ]

    return builder


def _self_type_grant(sentence: str) -> EffectBuilder | None:
    """`_SELF_TYPE_GRANT_RE` read, or `None` when a word is neither a card
    type nor a subtype."""
    match = _SELF_TYPE_GRANT_RE.fullmatch(sentence)
    if match is None:
        return None
    types: list[Type] = []
    subtypes: list[str] = []
    for word in match.group("words").split():
        card_type = _card_type_word(word)
        if card_type is not None:
            types.append(card_type)
        elif word.lower() in subtype_vocabulary():
            subtypes.append(word)
        else:
            return None
    return _self_type_grant_builder(tuple(types), tuple(subtypes), sentence)


def _board_wide_type_grant_builder(
    subject: Type, granted: Type, *, nontoken: bool, line: str
) -> EffectBuilder:
    """`_BOARD_WIDE_TYPE_GRANT_RE`'s shape - Toph, the First Metalbender's
    "Nontoken artifacts you control are lands in addition to their other
    types."

    Layer 4 (CR 613.1d), additive by CR 205.1b: "Some effects change an
    object's card type ... but specify that the object retains a prior card
    type ... In such cases, all the object's prior card types ... are
    retained." An artifact caught by this stays an artifact and becomes a land
    as well, which is what makes it a legal subject for a "nonbasic lands are
    ..." effect in the same layer - CR 613.8's dependency, since applying this
    one changes the set of objects the other applies to.

    The parenthetical Toph prints ("They don't gain the ability to {T} for
    mana") is reminder text (CR 207.2a), already stripped before the sentence
    reaches here, and states no rule of its own: CR 305.6 hands out an
    intrinsic mana ability for a *basic land type*, and this grants the land
    card type with no subtype at all.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=(
                    f"{source.name}: {'nontoken ' if nontoken else ''}{subject.value}s you "
                    f"control are {granted.value}s in addition to their other types"
                ),
                layer=Layer.TYPE,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=permanents_controlled_by(source.controller, subject, nontoken=nontoken),
                modification=add_type(granted),
            )
        ]

    return builder


#: "Creatures you control but don't own are Mercenaries in addition to their
#: other types." (Laughing Jasper Flint). Layer 4 (CR 613.1d), additive by
#: CR 205.1b; "own" is CR 108.3's owner against CR 108.4's controller, so the
#: set follows a control change both ways. The subtype is read through
#: `canonical_subtype`, which refuses a word outside CR 205.3's lists.
_CREATURES_CONTROLLED_NOT_OWNED_ARE_RE = re.compile(
    r"^creatures you control but (?:don'?t|do not) own are (?P<subtype>[a-z]+) in addition to "
    r"their other types\.?$",
    re.IGNORECASE,
)


def _creatures_controlled_not_owned_are_builder(subtype: str, *, line: str) -> EffectBuilder:
    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=f"{source.name}: creatures you control but don't own are {subtype}s",
                layer=Layer.TYPE,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=CreaturesControlledButNotOwnedBy(username=source.controller),
                modification=add_subtype(subtype),
            )
        ]

    return builder


#: The pump/keyword-grant/base-P/T-set/becomes-creature shapes' opening words
#: - everything `_LOOKS_LIKE_LAYER_EFFECT_RE` matches **except** the anthem
#: shape - so a caller can ask "does this look like a one-shot *resolution*
#: effect (CR 611.2)" without the static-only anthem shape (CR 611.3)
#: answering yes. `machines/effects.py`'s routing needs exactly that
#: distinction: see `is_resolution_layer_effect_text`.
_LOOKS_LIKE_RESOLUTION_LAYER_EFFECT_RE = re.compile(
    rf"^(?:{_SUBJECT}|{_PLURAL_TARGET_SUBJECT}) (?:(?:each )?gets?|gains?|has|have)\b"
    r"|^Until your next turn, up to \S+ target\b"
    r"|^target permanent becomes\b",
    re.IGNORECASE,
)

#: "[Other] creatures [you control|your opponents control] get +N/+N." /
#: "... have/has <keyword>[, <keyword> ...]." - `_ANTHEM_RE`'s and
#: `_INDEFINITE_KEYWORD_GRANT_RE`'s shared opening words, loosened the same
#: way `_LOOKS_LIKE_RESOLUTION_LAYER_EFFECT_RE` loosens the other four
#: shapes - Asceticism's "Creatures you control have hexproof." needs the
#: "have" branch to be caught as a failed parse (hexproof is outside
#: `_KNOWN_KEYWORDS`) rather than silently doing nothing. Kept apart from
#: `_LOOKS_LIKE_RESOLUTION_LAYER_EFFECT_RE` (see `is_resolution_layer_effect_text`)
#: because CR 611.3 makes both of these group shapes a permanent's own static
#: ability, never a spell's or ability's one-shot resolution effect (CR
#: 611.2) - Glorious Anthem's *cast* does not create a second, permanent copy
#: of its own anthem, and the same is true of a keyword granted to a group
#: this way.
#:
#: The qualifier words are `_SUBJECT_QUALIFIERS`' - the supertype, "nontoken",
#: "each"'s singular noun and "of the chosen color" included - so Mirror Box's
#: "Each legendary creature you control gets +1/+1." and Caged Sun's
#: "Creatures you control of the chosen color get +1/+1." are excluded from
#: resolution routing as the static abilities they are.
_LOOKS_LIKE_ANTHEM_RE = re.compile(
    r"^(?:as long as [^,]+, )?(?:each )?(?:other )?"
    r"(?:(?:non(?:white|blue|black|red|green)|colorless) )?"
    r"(?:(?:non)?legendary )?(?:nontoken )?(?:land |artifact )?"
    r"(?:creature tokens?|creatures?) (?:you control|your opponents control)"
    r"(?: of the chosen colou?r)? (?:get|gets|have|has)\b",
    re.IGNORECASE,
)

#: The same shapes, loosened to just their opening words, so a sentence that
#: starts like one of them but does not fully match is caught instead of
#: silently producing nothing (see `looks_like_unparsed_layer_effect`).
#:
#: Matched against the *normalised* sentence (`_normalize_duration_first`),
#: so a card that leads with its duration - "Until end of turn, target
#: creature gets ..." (Tower Above) - is read the same way as one that
#: trails it, rather than falling outside every one of these patterns and
#: producing neither an effect nor a notice (CR 611.2a: the duration is
#: "as stated by the spell or ability", with no rule pinning it to one end
#: of the sentence).
_LOOKS_LIKE_LAYER_EFFECT_RE = re.compile(
    _LOOKS_LIKE_RESOLUTION_LAYER_EFFECT_RE.pattern + "|" + _LOOKS_LIKE_ANTHEM_RE.pattern,
    re.IGNORECASE,
)

#: "Until end of turn, <rest>." - the duration named up front rather than
#: trailing the sentence (Tower Above: "Until end of turn, target creature
#: gets +4/+4 and gains trample, wither, and ..."). CR 611.2a states the
#: duration "as stated by the spell or ability" with no rule that fixes its
#: position in the sentence, so this is a phrasing this wave's shapes must
#: read regardless of where "until end of turn" sits.
_DURATION_FIRST_RE = re.compile(
    r"^(?P<duration>until end of turn|until your next turn),\s*(?P<rest>.+)$", re.IGNORECASE
)

#: A sentence-initial sequencing word (CR 608.2c: "the controller ... follows
#: its instructions in the order written") - "Then creatures you control gain
#: haste until end of turn." (Ingris Stingerquill, after an earlier token
#: creation in the same ability). `machines/effects.split_effect_clauses`
#: already strips this same word from an ordinary clause for the identical
#: reason; a layer sentence that happens to follow another instruction in the
#: same paragraph must read the same as if it opened the sentence itself.
_LEADING_THEN_RE = re.compile(r"^then,?\s+", re.IGNORECASE)

#: A folded "It's still a `<type>`" (CR 205.1b) at the very end of a
#: duration-first sentence's remainder - see `_normalize_duration_first`.
#: The period may sit inside a closing quote - Den of the Bugbear's granted
#: `"Whenever this creature attacks, ... tapped and attacking." It's still a
#: land.` - which `quote` keeps so the quoted ability stays whole.
_TRAILING_RETENTION_RE = re.compile(
    r"\.(?P<quote>[\"”]?)\s+(?P<clause>[Ii]t's still an? (?:[A-Z][A-Za-z]+ )*[a-z]+)$"
)


def _normalize_duration_first(sentence: str) -> str:
    """Rewrite "Until end of turn, X" to "X until end of turn." so a
    duration-first sentence reaches `_parse_layer_sentence` and
    `_LOOKS_LIKE_LAYER_EFFECT_RE` the same way the ordinary trailing-duration
    phrasing already does. A sentence that does not open this way is returned
    unchanged. A leading "Then " (`_LEADING_THEN_RE`) is stripped first,
    always, so both the duration check and the shapes read afterward see the
    sentence as it would look on its own.
    """
    sentence = _LEADING_THEN_RE.sub("", sentence.strip())
    match = _DURATION_FIRST_RE.match(sentence)
    if match is None:
        return sentence
    rest = match.group("rest").strip().rstrip(".")
    # A folded CR 205.1b retention sentence ("... with ward {3}. It's still a
    # land.", `_fold_retention_clauses`) qualifies the type change, not the
    # duration: the duration goes back on the type-changing sentence and the
    # retention stays behind it, exactly as a trailing-duration manland
    # (Mishra's Factory) prints the two.
    retention = _TRAILING_RETENTION_RE.search(rest)
    if retention is not None:
        quote = retention.group("quote")
        body = rest[: retention.start()].rstrip()
        body = f"{body}.{quote}" if quote else body.rstrip(".")
        return f"{body} until end of turn. {retention.group('clause')}."
    duration = match.group("duration").lower()
    rewritten = f"{rest} {duration}."
    if duration == "until your next turn" and _KEYWORD_GRANT_RE.fullmatch(rewritten) is None:
        # Only a keyword grant (Vivien, Champion of the Wilds' +1) reads this
        # duration trailing; every other "Until your next turn, ..." sentence
        # (Karn's +1, Gideon's) has its own leading-duration reader.
        return sentence
    return rewritten


#: An ability word and the em dash that follows it - "Domain — ", "Delirium — "
#: - at the very start of a sentence. CR 207.2c: "An ability word appears in
#: italics at the beginning of some abilities. Ability words are similar to
#: keywords in that they tie together cards that have similar functionality,
#: but they have no special rules meaning", so the words in front of the dash
#: are decoration and the ability is everything after it. Capped at two words
#: and required to start with a capital, which is how Oracle prints them -
#: except CR 207.2c's own "descend 4"/"descend 8", whose second word is a
#: bare number rather than another capitalised word, so the second slot
#: accepts one too.
#: CR 207.2d's flavor words share the shape and can run longer - M.O.D.O.K.'s
#: own four-word "Designed Only for Killing" - so up to five words are read.
_ABILITY_WORD_RE = re.compile(r"^[A-Z][a-z']*(?: (?:[A-Za-z][a-z']*|\d+)){0,4} — (?P<rest>.+)$")


def _strip_ability_word(sentence: str) -> str:
    """A sentence with any leading ability word (CR 207.2c) removed, or
    unchanged if it has none.

    Applied only on the parsing path, never to the notice question: a sentence
    behind an ability word never opened the way `_LOOKS_LIKE_LAYER_EFFECT_RE`
    watches for, so it never produced a notice, and stripping here can only
    turn "silently nothing" into a real effect.
    """
    match = _ABILITY_WORD_RE.match(sentence.strip())
    return match.group("rest").strip() if match else sentence


def _effect_sentences(
    oracle_text: str | None,
    *,
    static_only: bool = False,
    card_name: str | None = None,
    legendary: bool = True,
) -> list[str]:
    """`_effect_sentences_uncached`, memoised on every argument - the battlefield
    sweep asks it for every permanent on every board computation, and the answer
    depends on nothing but the printed text and these flags. Each caller gets a
    list of its own, so nobody can edit what the next caller reads.
    """
    return list(_effect_sentences_memo(oracle_text, static_only, card_name, legendary))


def resolution_effect_sentences(text: str | None) -> list[str]:
    """The public entry point onto `_effect_sentences`: every sentence of a
    resolving spell's or ability's own effect text, split the same way
    `is_resolution_layer_effect_text` itself splits it before asking each one
    whether it is a CR 611.2 layer shape.

    `machines/effects.py` uses this to separate a layer-effect sentence from
    a sibling one-shot instruction it must compose rather than drop
    (`_compose_layer_effect_with_remainder`), and to see a compound antecedent
    ("Target creature gets +2/+2 and gains reach until end of turn.") whole,
    ahead of the finer comma/and clause split that would otherwise cut it into
    fragments no anaphoric-pair parser can read back together
    (`_parse_object_anaphor_clause_pair`'s own whole-text pre-check).
    """
    return _effect_sentences(text)


@functools.lru_cache(maxsize=16384)
def _effect_sentences_memo(
    oracle_text: str | None, static_only: bool, card_name: str | None, legendary: bool
) -> tuple[str, ...]:
    return tuple(
        _effect_sentences_uncached(
            oracle_text, static_only=static_only, card_name=card_name, legendary=legendary
        )
    )


def _effect_sentences_uncached(
    oracle_text: str | None,
    *,
    static_only: bool = False,
    card_name: str | None = None,
    legendary: bool = True,
) -> list[str]:
    """Every sentence a continuous effect could come from, off a card's own
    printed text.

    This used to re-derive its sentences from raw oracle text: strip a line's
    trailing reminder text, strip an activation cost or a triggered ability's
    own trigger condition ahead of it, then split what is left on ". "
    boundaries. That duplicated `machines/abilities.py`'s own line classifier -
    which already tells a `StaticAbility` line from an `ActivatedAbility`'s
    cost-and-effect from a `TriggeredAbility`'s condition-and-effect, and
    already strips reminder text (CR 207.2a) anywhere in the line, not only at
    its end - without ever consulting it, so `StaticAbility` was parsed
    upstream and thrown away. `layer_readable_sentences` is that classifier,
    read for exactly the three kinds of line a continuous effect's own
    sentence can be (CR 604.1 static, CR 602.1 activated with its cost split
    off, or CR 603.1 triggered with its condition split off); see its
    docstring for why a keyword or unparsed line is not one of them, and for
    why reading a triggered ability's own effect body here is safe even
    though this same function also feeds the battlefield sweep
    (`static_effects`) for every permanent on the board, not only a resolving
    ability's own effect (`create_continuous_effect_of_ability`) - Oliphaunt's
    attack trigger among them: `static_effects` always calls with an empty
    `targets` sequence, and every shape below produces nothing for an empty
    target set, so the sentence being readable here only ever creates a real
    effect when the ability actually resolves and supplies its targets.

    `static_only=True` narrows this to `StaticAbility` bodies alone - see
    `layer_readable_sentences`'s own docstring for why `effects_for`'s
    `looks_like_unparsed_layer_effect` call needs exactly that restriction
    and the effect-building call does not strictly need it but takes it too,
    for symmetry: a triggered/activated ability's own effect body should
    never be treated as this permanent's *static* (CR 611.3) contribution,
    whether or not it happens to parse.
    """
    return _fold_attached_pronoun_riders(
        _fold_retention_clauses(
            layer_readable_sentences(
                oracle_text, static_only=static_only, card_name=card_name, legendary=legendary
            )
        )
    )


def _targeted_loses_all_abilities_builder(*, until_eot: bool = True) -> EffectBuilder:
    """ "Target `<X>` loses all abilities until end of turn." - CR 613.1f,
    layer 6, one `target`'s incarnation at a time (`only_this_incarnation`,
    the same per-target selector `_pump_and_keyword_builder` uses just
    below), timed to expire at CR 514.2's cleanup step like any other
    "until end of turn" effect (`Duration.UNTIL_END_OF_TURN`) - or, printed
    with no duration at all (Abigale, Eloquent First-Year), never
    (`Duration.INDEFINITE`).
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=f"{source.name}: {target.name} loses all abilities",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                duration=Duration.UNTIL_END_OF_TURN if until_eot else Duration.INDEFINITE,
                selector=only_this_incarnation(target, target.zone_change_stamp),
                modification=lose_all_abilities,
            )
            for target in targets
        ]

    return builder


def _cant_be_blocked_until_eot_builder() -> EffectBuilder:
    """ "[This creature/Target creature] can't be blocked this turn." - CR
    509.1b, layer 6 (CR 613.1f), one target's incarnation at a time, expiring
    at cleanup (CR 514.2) like any other "until end of turn" grant. The
    granted text itself is the plain, undated restriction -
    `machines/combat.py`'s evasion reader already recognises it - so the only
    thing this duration adds beyond the indefinite grant is when it ends.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=f"{target.name} can't be blocked this turn",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                duration=Duration.UNTIL_END_OF_TURN,
                selector=only_this_incarnation(target, target.zone_change_stamp),
                modification=grant_ability("This creature can't be blocked."),
            )
            for target in targets
        ]

    return builder


def _pump_and_keyword_builder(
    power: int, toughness: int, keywords: Sequence[str] = (), *, until_next_turn: bool = False
) -> EffectBuilder:
    """ "[Subject] gets +N/+N [and gains <keyword>[ and <keyword>]] until end
    of turn[/until your next turn]."

    Sublayer 7c for the pump (CR 613.4c: "modify power and/or toughness ...
    don't set"), layer 6 for the keyword (CR 613.1f, CR 113.10). Applies to
    whatever `targets` the caller hands in - a spell's resolved targets
    (`create_continuous_effect`), or an ability's own source
    (`create_continuous_effect_of_ability`, called with `targets=[source]`).
    Called with none at all - what a static sweep of the battlefield does for
    every permanent - correctly produces nothing: this is never a static
    ability's own effect.

    `until_next_turn` is CR 611.2a's longer duration - Liliana, the Last
    Hope's own "Up to one target creature gets -2/-1 until your next turn."
    and Garruk, Veiled Butcher's identically shaped "+2" - which needs
    `until_next_turn_of` naming whose turn (the resolving source's own
    controller, the only player a printed "your" here means), not just the
    longer `Duration` member on its own.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        duration = Duration.UNTIL_YOUR_NEXT_TURN if until_next_turn else Duration.UNTIL_END_OF_TURN
        until_next_turn_of = source.controller if until_next_turn else None
        effects: list[ContinuousEffect] = []
        for target in targets:
            effects.append(
                ContinuousEffect(
                    description=f"{source.name}: {target.name} gets {power:+d}/{toughness:+d}",
                    layer=Layer.POWER_TOUGHNESS,
                    sublayer=Sublayer.MODIFY,
                    timestamp=timestamp,
                    duration=duration,
                    until_next_turn_of=until_next_turn_of,
                    selector=only_this_incarnation(target, target.zone_change_stamp),
                    modification=modify_power_toughness(power, toughness),
                )
            )
            for keyword in keywords:
                effects.append(
                    ContinuousEffect(
                        description=f"{source.name}: {target.name} gains {keyword}",
                        layer=Layer.ABILITY,
                        timestamp=timestamp,
                        duration=duration,
                        until_next_turn_of=until_next_turn_of,
                        selector=only_this_incarnation(target, target.zone_change_stamp),
                        modification=grant_keyword(keyword),
                    )
                )
        return effects

    return builder


def _pump_and_keyword_per_target_power_builder(
    power_sign: int, toughness_sign: int, keywords: Sequence[str] = ()
) -> EffectBuilder:
    """Xenagos, God of Revels' own shape: "[Subject] gets +X/+X [and gains
    <keyword>] until end of turn, where X is that creature's power."

    `power_sign`/`toughness_sign` are `+1`/`-1` off the printed sign in front
    of each X (both `+1` for Xenagos' own "+X/+X"; nothing in the pool prints
    "-X/-X" here, but the mechanism is the same one `_PUMP_RE` already reads
    generally rather than something special-cased to this one card). X is
    read once **per target**, off that target's own `CardState.power` - the
    CR 613.5 computed value, already what `power` gives - at the moment this
    builder runs, which `ContinuousEffects.create` only ever calls once, as
    the ability resolves (CR 611.2c fixes the magnitude then). A target
    without a numeric power (`*`, or gone before this runs) contributes X = 0
    rather than guessing (CR 107.2).
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        effects: list[ContinuousEffect] = []
        for target in targets:
            x = target.power if target.power is not None else 0
            power, toughness = power_sign * x, toughness_sign * x
            effects.append(
                ContinuousEffect(
                    description=f"{source.name}: {target.name} gets {power:+d}/{toughness:+d}",
                    layer=Layer.POWER_TOUGHNESS,
                    sublayer=Sublayer.MODIFY,
                    timestamp=timestamp,
                    duration=Duration.UNTIL_END_OF_TURN,
                    selector=only_this_incarnation(target, target.zone_change_stamp),
                    modification=modify_power_toughness(power, toughness),
                )
            )
            for keyword in keywords:
                effects.append(
                    ContinuousEffect(
                        description=f"{source.name}: {target.name} gains {keyword}",
                        layer=Layer.ABILITY,
                        timestamp=timestamp,
                        duration=Duration.UNTIL_END_OF_TURN,
                        selector=only_this_incarnation(target, target.zone_change_stamp),
                        modification=grant_keyword(keyword),
                    )
                )
        return effects

    return builder


def _target_and_same_name_pump_builder(power: int, toughness: int) -> EffectBuilder:
    """ "Target creature and all other creatures with the same name as that
    creature get +N/+N until end of turn." (Echoing Courage.)

    Sublayer 7c, like `_pump_and_keyword_builder` (CR 613.4c: "modify power
    and/or toughness ... don't set"), but with a `Selector` that is *not*
    fixed to the target's identity. The set of objects an effect affects is
    settled when it begins (CR 611.2c), and here that set is "every creature
    with this name" - which is what `same_name_as` asks the board, so a
    creature that shares the name is pumped and one that merely shares a
    creature type is not (CR 201.2a).

    The target itself has the name, so one effect covers both halves of the
    sentence; the name is read off the target once, at build time, because
    that is the moment the effect begins.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=(
                    f"{source.name}: creatures named {target.name} get {power:+d}/{toughness:+d}"
                ),
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.MODIFY,
                timestamp=timestamp,
                duration=Duration.UNTIL_END_OF_TURN,
                selector=same_name_as(target.name),
                modification=modify_power_toughness(power, toughness),
            )
            for target in targets
        ]

    return builder


#: CR 106.6's additional-effect clause, as a mana ability prints it: "If that
#: mana is spent on a creature spell, it gains haste until end of turn."
#: (Arena of Glory). The subject is the *spell* the mana was spent on, so the
#: card type it names is checked against that spell, and the grant lands on
#: the permanent the spell becomes (CR 400.7b: "if a spell is countered or
#: resolves, the card that represents it ... becomes a new object" - the
#: permanent a resolving permanent spell becomes is the same object it was on
#: the stack, which is why "it gains haste" reaches the creature at all).
_MANA_SPEND_EFFECT_RE = re.compile(
    r"^if (?:any of )?that mana is spent on an? (?P<what>[a-z]+) spell, "
    r"it gains (?P<keyword>[a-z ]+) until end of turn\.?$",
    re.IGNORECASE,
)


def spend_effect_grant(text: str) -> tuple[Type, str] | None:
    """Read a CR 106.6 spend-effect sentence into (card type, keyword).

    `None` for a sentence this module does not recognise, and that is not
    fail-closed on purpose: unlike a spend *restriction*, this clause never
    narrows what the mana may pay for, so an unread one costs the game an
    extra grant and nothing else. Refusing to spend the mana would be strictly
    worse - the land would stop making usable mana over a sentence that only
    ever gives something away.

    Only a known keyword is returned (`_KNOWN_KEYWORDS`), for the same reason
    `_pump_and_keyword_builder`'s own grant checks: `grant_ability` writes the
    word into the object's abilities and something has to be able to read it
    back.
    """
    match = _MANA_SPEND_EFFECT_RE.fullmatch(collapsed(text.strip()))
    if match is None:
        return None
    card_type = _card_type_word(match.group("what"))
    keyword = match.group("keyword").strip().lower()
    if card_type is None or keyword not in _KNOWN_KEYWORDS:
        return None
    return card_type, keyword.capitalize()


#: "`<Name>` has annihilator X, where X is the number of +1/+1 counters on
#: it." (Ulamog, the Defiler; CR 201.5's own name already rewritten to "this
#: permanent" by `layer_readable_sentences`) - a static ability granting its
#: own object a keyword that takes a number (CR 702.86a's "Annihilator N"),
#: printed or X with its definition. Only a keyword `machines/keywords.py`
#: writes out as a triggered ability is read (`writes_triggered_ability`):
#: the granted line has to become a real ability, not a word on the board.
_SELF_HAS_COUNTED_TRIGGER_KEYWORD_RE = re.compile(
    r"^this (?:creature|permanent) has (?P<keyword>[a-z]+(?: [a-z]+)?) (?P<n>\d+|x)"
    r"(?P<where>,\s*where x is [^.]+)?\.?$",
    re.IGNORECASE,
)


def _self_has_counted_trigger_keyword_builder(
    match: re.Match[str], sentence: str
) -> EffectBuilder | None:
    """`_SELF_HAS_COUNTED_TRIGGER_KEYWORD_RE`'s shape: a layer 6 grant (CR
    613.1f) of "`<Keyword>` `<N>`[, where X is `<expr>`]" to the source itself.

    A static ability's effect (CR 611.3, CR 604.2): timestamped off the
    source (CR 613.7a), and keyed to the printed line (`_source_line_for`) so
    a source that loses the ability grants nothing (CR 613.6). The granted
    line keeps its "where X is ..." definition, so the triggered ability it
    becomes counts X itself as it resolves (CR 608.2h), with "it" still the
    same object.
    """
    from ..keywords import writes_triggered_ability

    keyword = match.group("keyword")
    if not writes_triggered_ability(keyword):
        return None
    count = match.group("n").upper()
    where = match.group("where")
    if count == "X" and where is None:
        return None
    granted = f"{keyword.capitalize()} {count}"
    if where is not None:
        definition = re.sub(r"^,\s*where x is\s+", "", where.strip(), flags=re.IGNORECASE)
        granted = f"{granted}, where X is {definition}"

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=f"{source.name} has {granted}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, sentence),
                selector=_only(source.id),
                modification=grant_ability(granted),
            )
        ]

    return builder


def _keyword_grant_builder(
    keywords: Sequence[str], *, until_next_turn: bool = False
) -> EffectBuilder:
    """ "[Subject] gains <keyword>[, <keyword>, and <keyword>] until end of
    turn[/until your next turn]." (CR 613.1f, CR 113.10) - one or more
    keywords, each its own layer 6 grant. `until_next_turn` is CR 611.2a's
    longer stated duration (Vivien, Champion of the Wilds' +1), ending when
    the resolving source's controller's next turn begins
    (`ContinuousEffect.until_next_turn_of`)."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=f"{source.name}: {target.name} gains {keyword}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                duration=Duration.UNTIL_YOUR_NEXT_TURN
                if until_next_turn
                else Duration.UNTIL_END_OF_TURN,
                until_next_turn_of=source.controller if until_next_turn else None,
                selector=only_this_incarnation(target, target.zone_change_stamp),
                modification=grant_keyword(keyword),
            )
            for target in targets
            for keyword in keywords
        ]

    return builder


def _keyword_loss_builder(keywords: Sequence[str]) -> EffectBuilder:
    """ "[Subject] loses <keyword>[ and <keyword>] until end of turn." (CR
    113.10, CR 613.1f) - one layer 6 removal per keyword, on exactly the
    object targeted (CR 400.7), until end of turn (CR 611.2a). A later grant
    with a later timestamp gives it back (CR 613.7)."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=f"{source.name}: {target.name} loses {keyword}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                duration=Duration.UNTIL_END_OF_TURN,
                selector=only_this_incarnation(target, target.zone_change_stamp),
                modification=lose_keyword(keyword),
            )
            for target in targets
            for keyword in keywords
        ]

    return builder


def _anthem_builder(
    power: int,
    toughness: int,
    *,
    other: bool,
    whose: str,
    line: str,
    qualifiers: CreatureQualifiers | None = None,
) -> EffectBuilder:
    """ "[As long as <board condition>, ][other] [non<colour>] [land]
    creature[ token]s [you control|your opponents control] get +N/+N."
    (CR 613.4c).

    A static ability's effect (CR 611.3), so it is timestamped off the source
    permanent (CR 613.7a) and switched off the moment the source loses the
    ability (CR 613.6) - `source_ability` is the exact printed sentence,
    matching what layer 6 removal matches on.

    Every qualifier lives in the `Selector` rather than in the effect, because
    CR 611.3a says a static ability's effect "isn't 'locked in'; it applies at
    any given moment to whatever its text indicates". That is what makes the
    board condition and the colour test re-asked on each CR 613.5 computation
    rather than frozen when the permanent entered.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        selector, subject = _creature_group(source, other=other, whose=whose, qualifiers=qualifiers)
        gate = qualifiers.gate_words if qualifiers is not None else ""
        return [
            ContinuousEffect(
                description=f"{source.name}: {gate}{subject} get {power:+d}/{toughness:+d}",
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.MODIFY,
                timestamp=timestamp,
                source_id=source.id,
                # The printed line, flavor/ability word included (CR 207.2c/d),
                # which is what `_still_exists` finds on the computed board.
                source_ability=_source_line_for(source, line),
                selector=selector,
                modification=modify_power_toughness(power, toughness),
            )
        ]

    return builder


def _self_protection_from_chosen_number_builder(*, line: str) -> EffectBuilder:
    """`_SELF_PROTECTION_FROM_OTHER_MANA_VALUE_RE`'s shape; no number recorded
    grants nothing."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        chosen = source.choice
        if chosen is None or chosen.kind is not ChoiceKind.NUMBER or not chosen.value.isdigit():
            return []
        ability = f"Protection from each mana value other than {chosen.value}"
        return [
            ContinuousEffect(
                description=f"{source.name}: has {ability} (the chosen number)",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=grant_ability(ability),
            )
        ]

    return builder


def _self_protection_from_chosen_color_builder(*, line: str) -> EffectBuilder:
    """`_SELF_PROTECTION_FROM_CHOSEN_COLOR_RE`'s shape: layer 6 (CR 613.1f)
    grants the source "Protection from <colour>" for the colour recorded on it
    as it entered (CR 614.12a). CR 702.16a: "Protection is a static ability,
    written 'Protection from [quality].'" - once the line is in
    `Characteristics.abilities`, every protection reader (targeting CR
    702.16b, enchant CR 702.16c, equip CR 702.16d, damage CR 702.16e, blocking
    CR 702.16f) reads it like a printed one.

    No colour recorded - a permanent that somehow entered without the choice -
    grants nothing rather than guessing one. Keyed to the printed line
    (`source_ability`), so an ability-removing effect (CR 613.1f) takes the
    protection with it.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        color = chosen_color_of(source)
        if color is None:
            return []
        ability = f"Protection from {color.name.lower()}"
        return [
            ContinuousEffect(
                description=f"{source.name}: has {ability} (the chosen color)",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=grant_keyword(ability),
            )
        ]

    return builder


def _paired_both_builder(
    keywords: list[str], power: int, toughness: int, *, line: str
) -> EffectBuilder:
    """`_PAIRED_BOTH_RE`'s shape: a layer 6 grant (CR 613.1f) and/or a 7c pump
    (CR 613.4c) over the source and its soulbond partner."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        selector = PairedPartners(source_id=source.id)
        effects = [
            ContinuousEffect(
                description=f"{source.name}: both paired creatures have {keyword}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=line,
                selector=selector,
                modification=grant_keyword(keyword),
            )
            for keyword in keywords
        ]
        if power or toughness:
            effects.append(
                ContinuousEffect(
                    description=f"{source.name}: both paired get {power:+d}/{toughness:+d}",
                    layer=Layer.POWER_TOUGHNESS,
                    sublayer=Sublayer.MODIFY,
                    timestamp=timestamp,
                    source_id=source.id,
                    source_ability=line,
                    selector=selector,
                    modification=modify_power_toughness(power, toughness),
                )
            )
        return effects

    return builder


def _per_other_creature_anthem_builder(
    power: int,
    toughness: int,
    *,
    other: bool,
    same_name: bool,
    count_legendary: bool,
    line: str,
    qualifiers: CreatureQualifiers,
) -> EffectBuilder:
    """`_EACH_ANTHEM_PER_OTHER_CREATURE_RE`'s shape: `_anthem_builder`'s live
    qualified group (CR 611.3a), pumped in layer 7c (CR 613.4c) by a count
    taken separately for each creature in it (`CountOtherCreaturesLikeThatOne`)
    rather than once for the whole group.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        selector, subject = _creature_group(
            source, other=other, whose="you control", qualifiers=qualifiers
        )
        counted = (
            f"other {'legendary ' if count_legendary else ''}creature you control"
            f"{' with the same name as that creature' if same_name else ''}"
        )
        return [
            ContinuousEffect(
                description=f"{source.name}: {subject} each get "
                f"{power:+d}/{toughness:+d} for each {counted}",
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.MODIFY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=selector,
                modification=modify_power_toughness_per(
                    CountOtherCreaturesLikeThatOne(
                        username=source.controller,
                        same_name=same_name,
                        legendary=count_legendary,
                    ),
                    power,
                    toughness,
                ),
            )
        ]

    return builder


def _anthem_and_keyword_grant_builder(
    power: int,
    toughness: int,
    keywords: list[str],
    *,
    other: bool,
    whose: str,
    line: str,
    qualifiers: CreatureQualifiers | None = None,
    per: tuple[str, ControlledCountFactory] | None = None,
) -> EffectBuilder:
    """ "[Qualified subject] get +N/+N and have <keyword(s)>." - `_anthem_
    builder`'s pump plus `_indefinite_keyword_grant_builder`'s keywords, one
    ability landing in both sublayer 7c (CR 613.4c) and layer 6 (CR 613.1f)
    over the same live selector (CR 611.3a).

    `per` is `_ANTHEM_PER_COUNT_RE`'s "for each `<qualifier>` you control":
    the printed word and the factory of the count the pump is multiplied by,
    built for the source's controller and counted live off the board.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        selector, subject = _creature_group(source, other=other, whose=whose, qualifiers=qualifiers)
        gate = qualifiers.gate_words if qualifiers is not None else ""
        pump = f"{power:+d}/{toughness:+d}"
        modification: Modification = modify_power_toughness(power, toughness)
        if per is not None:
            word, count = per
            pump = f"{pump} for each {word} you control"
            modification = modify_power_toughness_per(count(source.controller), power, toughness)
        effects = [
            ContinuousEffect(
                description=f"{source.name}: {gate}{subject} get {pump}",
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.MODIFY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=line,
                selector=selector,
                modification=modification,
            )
        ]
        effects.extend(
            ContinuousEffect(
                description=f"{source.name}: {gate}{subject} have {keyword}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=line,
                selector=selector,
                modification=grant_keyword(keyword),
            )
            for keyword in keywords
        )
        return effects

    return builder


def _mass_pump_until_eot_builder(
    power: int | None,
    toughness: int | None,
    keywords: list[str],
    *,
    until_next_turn: bool = False,
) -> EffectBuilder:
    """ "[Other] creatures [you control|your opponents control] [gain <keyword(s)>
    and ]get +N/+N until end of turn." (CR 611.2) - or, with `power`/
    `toughness` both `None`, the keyword-only twin with no power/toughness
    change at all ("Creatures you control gain first strike until end of
    turn."): no sublayer 7c modifier is built for that shape, only the
    layer 6 grant(s) below.

    Unlike `_anthem_builder`'s live `Selector` - right because a *static*
    ability's group (CR 611.3) has to keep re-including whoever is on the
    battlefield the moment CR 613.5 recomputes it - this is CR 611.2c's
    fixed-at-resolution shape: "the set of objects it affects is determined
    when the effect begins ... any objects that come under [that] control
    later aren't affected." The caller (`machines/effects.py`'s
    `_run_mass_pump`) resolves `targets` to the concrete creatures this
    affects once, before calling, the same way `_pump_and_keyword_builder`
    already fixes a single subject's id rather than re-selecting it - a
    creature that enters afterward is never swept in, and the sublayer 7c
    modifier plus each layer 6 grant are set-once, not recomputed.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        effects: list[ContinuousEffect] = []
        duration = Duration.UNTIL_YOUR_NEXT_TURN if until_next_turn else Duration.UNTIL_END_OF_TURN
        until_next_turn_of = source.controller if until_next_turn else None
        for target in targets:
            if power is not None and toughness is not None:
                effects.append(
                    ContinuousEffect(
                        description=f"{source.name}: {target.name} gets {power:+d}/{toughness:+d}",
                        layer=Layer.POWER_TOUGHNESS,
                        sublayer=Sublayer.MODIFY,
                        timestamp=timestamp,
                        duration=duration,
                        until_next_turn_of=until_next_turn_of,
                        selector=only_this_incarnation(target, target.zone_change_stamp),
                        modification=modify_power_toughness(power, toughness),
                    )
                )
            for keyword in keywords:
                effects.append(
                    ContinuousEffect(
                        description=f"{source.name}: {target.name} gains {keyword}",
                        layer=Layer.ABILITY,
                        timestamp=timestamp,
                        duration=duration,
                        until_next_turn_of=until_next_turn_of,
                        selector=only_this_incarnation(target, target.zone_change_stamp),
                        modification=grant_keyword(keyword),
                    )
                )
        return effects

    return builder


def _creature_group(
    source: CardState,
    *,
    other: bool,
    whose: str,
    qualifiers: CreatureQualifiers | None = None,
) -> tuple[Selector, str]:
    """The selector and printed subject `_anthem_builder` and
    `_indefinite_keyword_grant_builder` share: "[other] [non<colour>] [land]
    creature[ token]s [you control|your opponents control]", read off the same
    regex groups both shapes parse.

    With no qualifiers this is exactly the three plain shapes it always was,
    and the named selectors are kept for those so `machines/effects.py`'s
    imports and every existing journal line read the same. A qualified subject
    composes `qualified_creatures` instead.
    """
    qualifiers = qualifiers or CreatureQualifiers()
    opponents = whose != "you control"
    if qualifiers.is_empty:
        if opponents:
            return (
                creatures_controlled_by_opponents_of(source.controller),
                "creatures your opponents control",
            )
        selector = (
            other_creatures_controlled_by(source.id, source.controller)
            if other
            else creatures_controlled_by(source.controller)
        )
        return selector, "other creatures you control" if other else "creatures you control"
    return (
        qualified_creatures(
            source.id,
            source.controller,
            other=other,
            opponents=opponents,
            without_color=qualifiers.without_color,
            colorless=qualifiers.colorless,
            land=qualifiers.land,
            also_artifact=qualifiers.also_artifact,
            tokens=qualifiers.tokens,
            gate_card_type=qualifiers.gate_card_type,
            gate_threshold=qualifiers.gate_threshold,
            nontoken=qualifiers.nontoken,
            legendary=qualifiers.legendary,
            of_chosen_color=qualifiers.of_chosen_color,
            chosen_color=chosen_color_of(source) if qualifiers.of_chosen_color else None,
            enchanted=qualifiers.enchanted,
        ),
        f"{'other ' if other else ''}{qualifiers.words}"
        f"{'creature tokens' if qualifiers.tokens else 'creatures'} "
        f"{'your opponents control' if opponents else 'you control'}"
        f"{' that are enchanted' if qualifiers.enchanted else ''}"
        f"{_chosen_color_words(source) if qualifiers.of_chosen_color else ''}",
    )


def chosen_color_of(source: CardState) -> Color | None:
    """The colour `source` chose as it entered (CR 614.12a), or `None` if it
    recorded no colour choice - read off `CardState.choice`, where
    `machines/replacement.py` stores every "as [this] enters, choose ..."
    answer."""
    chosen = source.choice
    if chosen is None or chosen.kind is not ChoiceKind.COLOR:
        return None
    try:
        return Color(chosen.value)
    except ValueError:
        return None


def _chosen_color_words(source: CardState) -> str:
    """ " of the chosen color (green)" for a journal line."""
    color = chosen_color_of(source)
    word = color.name.lower() if color is not None else "none chosen"
    return f" of the chosen color ({word})"


def chosen_creature_type_of(source: CardState) -> str | None:
    """The creature type `source` chose as it entered (CR 614.12a's "choose
    a creature type"), lowercased, or `None` if it recorded no such choice -
    read off `CardState.choice` the same way `chosen_color_of` reads a
    colour choice, both stored there by `machines/replacement.py`'s "as
    [this] enters, choose ..." handling."""
    chosen = source.choice
    if chosen is None or chosen.kind is not ChoiceKind.CREATURE_TYPE or not chosen.value:
        return None
    return chosen.value.lower()


def chosen_basic_land_type_of(source: CardState) -> str | None:
    """The basic land type `source` chose as it entered (Multiversal
    Passage's own "As this land enters, choose a basic land type."), one of
    CR 305.6's five proper-noun spellings ("Island", never "island"), or
    `None` if it recorded no such choice - `chosen_creature_type_of`'s own
    twin, kept capitalised rather than lowercased because `set_basic_land_
    type` (and every other basic-land-type reader in this module) wants the
    proper-noun spelling `BASIC_LAND_TYPES` is keyed by."""
    chosen = source.choice
    if chosen is None or chosen.kind is not ChoiceKind.BASIC_LAND_TYPE or not chosen.value:
        return None
    return chosen.value if chosen.value in BASIC_LAND_TYPES else chosen.value.capitalize()


#: An Unexpected Party's own "Creatures you control of the chosen type get
#: +2/+2." - a CR 611.3 static anthem over the creature type
#: `chosen_creature_type_of` reads off the same enchantment's own CR
#: 614.12a entry choice (`_CHOOSE_A_CREATURE_TYPE_RE` in
#: `machines/replacement.py`), the identical "of the chosen `<quality>`"
#: pattern `_self_protection_from_chosen_color_builder` already gives a
#: colour choice, just for CR 205.3m's own kind of choice instead.
_CHOSEN_TYPE_ANTHEM_RE = re.compile(
    r"^(?P<other>other )?creatures you control of the chosen type get "
    r"(?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)"
    r"(?: and have (?P<keywords>[a-z ,]+?))?\.?$",
    re.IGNORECASE,
)


def _chosen_type_anthem_builder(
    power: int, toughness: int, *, keywords: Sequence[str] = (), line: str, other: bool = False
) -> EffectBuilder:
    """`_CHOSEN_TYPE_ANTHEM_RE`'s shape: layer 7c (CR 613.4c), timestamped
    off the source (CR 613.7a) and live (CR 611.3a) like every other anthem
    in this module - `creatures_controlled_by_with_subtype` already reads
    the computed board (CR 613.5) for a fixed subtype list; a one-item list
    built from the chosen type at builder-call time is the identical
    selector for a type that varies per-source instead.

    `keywords` is Chronicle of Victory's own trailing "and have first strike
    and trample" - the identical pump-plus-keywords shape `_anthem_and_
    keyword_grant_builder` already gives an ordinary anthem, just over this
    selector instead of a fixed subject; each keyword lands as its own layer
    6 (CR 613.1f) grant alongside the layer 7c pump. Oko, Lorwyn Liege's own
    "-6: ... You get an emblem with 'Creatures you control of the chosen
    type get +3/+3 and have vigilance and hexproof.'" reads the identical
    sentence off the emblem itself (`chosen_type.py`'s own emblem builder
    sets `ChoiceKind.CREATURE_TYPE` on the emblem the same way an entering
    permanent's own CR 614.12a choice would), which is why this one builder
    serves both a permanent's own static and a command-zone emblem's.

    No chosen type recorded (a permanent that somehow entered without the
    choice) grants nothing rather than guessing one, the same way
    `_self_protection_from_chosen_color_builder`'s own missing-colour case
    does.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        chosen_type = chosen_creature_type_of(source)
        if chosen_type is None:
            return []
        selector = creatures_controlled_by_with_subtype(
            source.controller, [chosen_type], other_than=source.id if other else None
        )
        description = (
            f"{source.name}: {'other ' if other else ''}creatures you control of the chosen type "
            f"({chosen_type}) get {power:+d}/{toughness:+d}"
        )
        effects = [
            ContinuousEffect(
                description=description,
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.MODIFY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=selector,
                modification=modify_power_toughness(power, toughness),
            )
        ]
        for keyword in keywords:
            effects.append(
                ContinuousEffect(
                    description=f"{description.rsplit(' get', 1)[0]} have {keyword}",
                    layer=Layer.ABILITY,
                    timestamp=timestamp,
                    source_id=source.id,
                    source_ability=_source_line_for(source, line),
                    selector=selector,
                    modification=grant_keyword(keyword),
                )
            )
        return effects

    return builder


def qualifiers_from_subject(
    match: re.Match[str], gate: CreatureQualifiers | None = None
) -> CreatureQualifiers:
    """The `_QUALIFIED_CREATURE_SUBJECT` groups of a match, as qualifiers.

    `gate` carries the board condition parsed off the sentence in front of the
    subject, when there was one; everything else comes off the subject itself.
    """
    color_word = match.group("noncolor")
    legendary = match.group("legendary")
    base = gate or CreatureQualifiers()
    return base.model_copy(
        update={
            "without_color": _COLOR_WORDS[color_word.lower()] if color_word else None,
            "color_word": color_word.lower() if color_word else None,
            "colorless": match.group("colorless") is not None,
            "land": match.group("land") is not None,
            "also_artifact": match.group("artifact") is not None,
            "tokens": match.group("noun").lower() in ("creature tokens", "creature token"),
            "nontoken": match.group("nontoken") is not None,
            "legendary": None if legendary is None else not legendary.lower().startswith("non"),
            "of_chosen_color": match.group("chosen") is not None,
        }
    )


#: "Each other creature you control has hexproof from each of its colors."
#: (Tam, Mindful First-Year) - a static group grant (CR 611.3) whose quality
#: is each affected creature's *own* colours (CR 702.11g), so the
#: modification reads them per creature (`GrantHexproofFromItsColors`).
_HEXPROOF_FROM_EACH_OF_ITS_COLORS_RE = re.compile(
    r"^(?:each )?(?P<other>other )?creatures? (?P<whose>you control|your opponents control) "
    r"(?:has|have) hexproof from each of (?:its|their) colors\.?$",
    re.IGNORECASE,
)

#: "Enchanted land is the chosen color." (Shimmerwilds Growth) - the colour
#: the Aura's own "As this Aura enters, choose a color" recorded (CR
#: 614.12a, `chosen_color_of`), set on what it is attached to in layer 5 (CR
#: 613.1e, CR 105.3: it replaces every other colour).
_ATTACHED_IS_THE_CHOSEN_COLOR_RE = re.compile(
    r"^(?P<attachment>enchanted|equipped) (?:land|creature|permanent|artifact) "
    r"is the chosen colou?r\.?$",
    re.IGNORECASE,
)


def _hexproof_from_each_of_its_colors_builder(
    *, other: bool, whose: str, line: str
) -> EffectBuilder:
    """`_HEXPROOF_FROM_EACH_OF_ITS_COLORS_RE`'s shape: layer 6 (CR 613.1f),
    timestamped with the source (CR 613.7a) and gone with its ability (CR
    613.6), each creature in the group gaining one hexproof per colour of its
    own (CR 702.11g) - read when layer 6 applies, after layer 5."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        selector, subject = _creature_group(source, other=other, whose=whose)
        return [
            ContinuousEffect(
                description=f"{source.name}: {subject} have hexproof from each of their colors",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=line,
                selector=selector,
                modification=GrantHexproofFromItsColors(),
            )
        ]

    return builder


def _attached_is_the_chosen_color_builder(*, subject: str, line: str) -> EffectBuilder:
    """`_ATTACHED_IS_THE_CHOSEN_COLOR_RE`'s shape: the attached permanent is
    exactly the source's chosen colour (layer 5). No colour chosen - an Aura
    that somehow never made the choice - sets nothing (the card's own
    ruling for its mana ability reads the same way)."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        attached = source.attached_to
        color = chosen_color_of(source)
        if attached is None or color is None:
            return []
        return [
            ContinuousEffect(
                description=f"{source.name}: {subject} permanent is {color.value}",
                layer=Layer.COLOR,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(attached),
                modification=set_colors(color),
            )
        ]

    return builder


def _indefinite_keyword_grant_builder(
    abilities: list[str],
    *,
    other: bool,
    whose: str,
    line: str,
    qualifiers: CreatureQualifiers | None = None,
) -> EffectBuilder:
    """ "[Other] [non<colour>] [land] creature[ token]s [you control|your
    opponents control] have <keyword(s)>." (True Conviction's plain form; Aang,
    Destined Savior's "Land creatures you control have vigilance.") - layer 6
    (CR 613.1f), one grant per ability.

    `abilities` is not only bare keywords: Akroma's Memorial's own "... and
    protection from black and from red" reaches here too, as "Protection from
    black" and "Protection from red" - CR 702.16a's protection ability is
    still an ability-adding effect in layer 6, it just has no name of its own
    in `_KNOWN_KEYWORDS`. Either way `grant_ability` only ever adds a line of
    text to `Characteristics.abilities`; nothing here cares which kind it is.

    A static ability's effect (CR 611.3), so - like `_anthem_builder` - it is
    timestamped off the source permanent (CR 613.7a) and stops the moment the
    source loses the ability (CR 613.6): `source_ability` has to be the exact
    line `Characteristics.abilities` stores, matching what layer 6 removal
    (`_still_exists`) matches on - `_source_line_for` recovers it when `line`
    reached here with its own reminder text (CR 207.2a) already stripped by
    `layer_readable_sentences`, the same gap Territorial Kavu's domain line
    exposes for `_attached_doesnt_untap_builder`'s own callers. Isilu, Carrier
    of Twilight's "Each other nontoken creature you control has persist."
    (`_EACH_INDEFINITE_KEYWORD_GRANT_RE`) is this builder's own case of it:
    persist's reminder text is folded into the granting sentence itself
    rather than sitting on a separate keyword line, so without this the
    grant would parse but never survive `_still_exists`'s very next check.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        selector, subject = _creature_group(source, other=other, whose=whose, qualifiers=qualifiers)
        gate = qualifiers.gate_words if qualifiers is not None else ""
        source_ability = _source_line_for(source, line)
        return [
            ContinuousEffect(
                description=f"{source.name}: {gate}{subject} have {ability}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=source_ability,
                selector=selector,
                modification=grant_keyword(ability),
            )
            for ability in abilities
        ]

    return builder


def _during_your_turn_multi_type_keyword_grant_builder(
    card_types: tuple[Type, ...],
    abilities: list[str],
    *,
    line: str,
    during_your_turn: bool = True,
) -> EffectBuilder:
    """ "During your turn, `<type> and <type>` you control have `<keyword(s)>`."
    - Sorin, Vengeful Bloodlord's own "During your turn, creatures and
    planeswalkers you control have lifelink." Two things set this apart from
    the plain `_indefinite_keyword_grant_builder` above: the subject names
    more than one card type at once (`PermanentsOfTypesControlledBy`, not
    `CreaturesControlledBy`), and the whole grant only applies during the
    source's own controller's turn (`LayerContext.active_player`), checked
    once at build time the same way `_graveyard_count_gated_self_static_
    builder`'s graveyard count is - `effects_for` reruns on every `computed_
    board()` (CR 613.5), so the grant disappears the instant the turn passes
    with nothing to store or clear.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        if during_your_turn and context.active_player != source.controller:
            return []
        selector = PermanentsOfTypesControlledBy(username=source.controller, card_types=card_types)
        types_text = " and ".join(f"{card_type.value}s" for card_type in card_types)
        when = " during your turn" if during_your_turn else ""
        return [
            ContinuousEffect(
                description=(f"{source.name}: {types_text} you control have {ability}{when}"),
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=line,
                selector=selector,
                modification=grant_keyword(ability),
            )
            for ability in abilities
        ]

    return builder


def _counter_gated_keyword_grant_builder(
    counter_kind: str | None, keywords: list[str], *, other: bool, line: str
) -> EffectBuilder:
    """ "Each [other] creature you control with a[n] <counter kind> counter on
    it has <keyword(s)>." (Gallia, the Merrymaker's haste; Vigorbloom
    Vanguard's vigilance) - `_indefinite_keyword_grant_builder`'s twin over
    `creatures_controlled_by_with_counter` instead of the plain team, since
    CR 611.3a's "isn't 'locked in'" applies here too: a creature that loses
    its last counter of that kind drops out of the grant immediately.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        selector = creatures_controlled_by_with_counter(
            source.controller, counter_kind, other_than=source.id if other else None
        )
        subject = (
            f"each {'other ' if other else ''}creature you control with a "
            f"{counter_kind} counter on it"
            if counter_kind is not None
            else f"{'other ' if other else ''}creatures you control with counters on them"
        )
        return [
            ContinuousEffect(
                description=f"{source.name}: {subject} has {keyword}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=selector,
                modification=grant_keyword(keyword),
            )
            for keyword in keywords
        ]

    return builder


def _lands_keyword_grant_builder(keywords: list[str], *, line: str) -> EffectBuilder:
    """ "Lands you control have <keyword(s)>." (Marwyn, the Preserver's
    hexproof) - the land-subject twin of `_indefinite_keyword_grant_builder`,
    over `lands_controlled_by` instead of a creature selector.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        selector = lands_controlled_by(source.controller)
        return [
            ContinuousEffect(
                description=f"{source.name}: lands you control have {keyword}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=selector,
                modification=grant_keyword(keyword),
            )
            for keyword in keywords
        ]

    return builder


def _base_pt_set_builder(power: int, toughness: int) -> EffectBuilder:
    """ "[Subject] has base power and toughness N/N until end of turn." (Flexible
    Waterbender). Sublayer 7b (CR 613.4b), not 7c: this *sets* the value rather
    than modifying it, so it lands ahead of any pump on the same creature
    regardless of which was created first (CR 613.4's sublayer order overrides
    CR 613.7's timestamp order between different sublayers).
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=f"{source.name}: {target.name} has base P/T {power}/{toughness}",
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.SET,
                timestamp=timestamp,
                duration=Duration.UNTIL_END_OF_TURN,
                selector=only_this_incarnation(target, target.zone_change_stamp),
                modification=set_power_toughness(power, toughness),
            )
            for target in targets
        ]

    return builder


def _base_pt_set_and_type_builder(
    power: int,
    toughness: int,
    subtypes: Sequence[str],
    *,
    every_creature_type: bool,
    replaces: bool = False,
    keywords: Sequence[str] = (),
) -> EffectBuilder:
    """`_BASE_PT_SET_AND_TYPE_RE`'s shape: per target, one layer 4 addition -
    each named creature type (CR 205.1b) or every creature type, or with
    `replaces` one setting the creature types to the named ones (CR 205.1a) -
    and one
    sublayer 7b set (CR 613.4b), all from one resolution and so sharing its
    one timestamp (CR 613.7b), until end of turn, fixed to the objects the
    caller resolved (CR 611.2c). A later set in 7b wins by timestamp
    (CR 613.7); any 7c pump or counter still applies on top (CR 613.4c)."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        effects: list[ContinuousEffect] = []
        for target in targets:
            selector = only_this_incarnation(target, target.zone_change_stamp)
            parts: list[tuple[str, Layer, Sublayer | None, Modification]] = []
            if every_creature_type:
                parts.append(("gains all creature types", Layer.TYPE, None, AddEveryCreatureType()))
            if replaces:
                parts.append(
                    (
                        f"becomes {with_indefinite_article(' '.join(subtypes))}",
                        Layer.TYPE,
                        None,
                        SetCreatureTypes(subtypes=tuple(subtypes)),
                    )
                )
            else:
                parts.extend(
                    (
                        f"becomes a {subtype} in addition to its other types",
                        Layer.TYPE,
                        None,
                        add_subtype(subtype),
                    )
                    for subtype in subtypes
                )
            parts.extend(
                (f"gains {keyword}", Layer.ABILITY, None, grant_ability(keyword))
                for keyword in keywords
            )
            parts.append(
                (
                    f"has base P/T {power}/{toughness}",
                    Layer.POWER_TOUGHNESS,
                    Sublayer.SET,
                    set_power_toughness(power, toughness),
                )
            )
            effects.extend(
                ContinuousEffect(
                    description=f"{source.name}: {target.name} {what}",
                    layer=layer,
                    sublayer=sublayer,
                    timestamp=timestamp,
                    duration=Duration.UNTIL_END_OF_TURN,
                    selector=selector,
                    modification=modification,
                )
                for what, layer, sublayer, modification in parts
            )
        return effects

    return builder


def _plural_creature_type_words(raw: str) -> list[str] | None:
    """ "Oozes" / "Juggernauts" -> each CR 205.3m creature type as the
    official list spells it, or `None` if any word is not one."""
    known = {kind.lower(): kind for kind in creature_types()}
    found: list[str] = []
    for word in raw.split():
        lowered = word.lower()
        singular = _singular_subtype_word(word)
        candidates = [lowered, singular or "", lowered.removesuffix("es")]
        if lowered.endswith("ves"):
            candidates.append(lowered.removesuffix("ves") + "f")
        kind = next((known[c] for c in candidates if c in known), None)
        if kind is None:
            return None
        found.append(kind)
    return found or None


def _group_base_pt_and_type_builder(
    power: int,
    toughness: int,
    subtypes: Sequence[str],
    *,
    other: bool,
    whose: str,
    line: str,
    qualifiers: CreatureQualifiers | None = None,
) -> EffectBuilder:
    """`_GROUP_BASE_PT_AND_TYPE_RE`'s shape: a static ability's effect (CR
    611.3), timestamped off the source (CR 613.7a) and keyed to its printed
    line so it ends with the source or the ability (CR 604.2, CR 613.6). One
    layer 4 addition per creature type (CR 613.1d, CR 205.1b) and one
    sublayer 7b set (CR 613.4b); counters and pumps still apply on top in 7c
    (CR 613.4c)."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        selector, subject = _creature_group(source, other=other, whose=whose, qualifiers=qualifiers)
        gate = qualifiers.gate_words if qualifiers is not None else ""
        source_ability = _source_line_for(source, line)
        effects = [
            ContinuousEffect(
                description=f"{source.name}: {gate}{subject} are {subtype}s in addition",
                layer=Layer.TYPE,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=source_ability,
                selector=selector,
                modification=add_subtype(subtype),
            )
            for subtype in subtypes
        ]
        effects.append(
            ContinuousEffect(
                description=f"{source.name}: {gate}{subject} have base P/T {power}/{toughness}",
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.SET,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=source_ability,
                selector=selector,
                modification=set_power_toughness(power, toughness),
            )
        )
        return effects

    return builder


def _gains_or_loses_all_creature_types_builder(*, gains: bool) -> EffectBuilder:
    """`_GAINS_OR_LOSES_ALL_CREATURE_TYPES_RE`'s shape: one layer 4 effect per
    target (CR 613.1d), until end of turn, fixed to the objects resolved now
    (CR 611.2c)."""
    modification: Modification = AddEveryCreatureType() if gains else SetCreatureTypes()
    what = "gains all creature types" if gains else "loses all creature types"

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=f"{source.name}: {target.name} {what}",
                layer=Layer.TYPE,
                timestamp=timestamp,
                duration=Duration.UNTIL_END_OF_TURN,
                selector=only_this_incarnation(target, target.zone_change_stamp),
                modification=modification,
            )
            for target in targets
        ]

    return builder


def _becomes_creature_type_with_base_pt_builder(
    subtypes: Sequence[str],
    colors: Sequence[Color],
    power: int | None,
    toughness: int | None,
    *,
    loses_abilities: bool,
    artifact_creature: bool = False,
    creature_card_type: bool = False,
    keywords: Sequence[str] = (),
    until_eot: bool = True,
) -> EffectBuilder:
    """`_BECOMES_CREATURE_TYPE_WITH_BASE_PT_RE`'s shape: one resolving effect
    applied in each layer it names (CR 613.6), until end of turn - or with no
    duration printed, until the end of the game (CR 611.2a) - to each
    target's current incarnation (CR 400.7).

    Layer 4 (CR 613.1d): a creature-type list sets the creature types
    (CR 205.1a); "artifact creature" adds both card types and keeps every
    prior type and subtype, and "<creature types> artifact creature" keeps
    every prior one but the creature types, which it replaces (CR 205.1b);
    "<creature types> creature" sets the card type to creature and the
    subtypes to the ones named (CR 205.1a). Layer 6 (CR 613.1f) grants each
    keyword (a "Protection from ..." line included)."""
    subtypes = tuple(subtypes)
    named = " ".join(subtypes)
    type_parts: list[Modification]
    if artifact_creature:
        type_parts = [add_type(Type.ARTIFACT), add_type(Type.CREATURE)]
        if subtypes:
            type_parts.append(SetCreatureTypes(subtypes=subtypes))
        named = f"{named} artifact creature".strip()
    elif creature_card_type:
        type_parts = [SetTypesAndSubtypes(types=(Type.CREATURE,), subtypes=subtypes)]
        named = f"{named} creature"
    else:
        type_parts = [SetCreatureTypes(subtypes=subtypes)]
    duration = Duration.UNTIL_END_OF_TURN if until_eot else Duration.INDEFINITE

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        effects: list[ContinuousEffect] = []
        for target in targets:
            selector = only_this_incarnation(target, target.zone_change_stamp)
            parts: list[tuple[str, Layer, Sublayer | None, Modification]] = [
                (f"is a {named}", Layer.TYPE, None, modification) for modification in type_parts
            ]
            if colors:
                parts.append(
                    (
                        "is " + " and ".join(color.name.lower() for color in colors),
                        Layer.COLOR,
                        None,
                        set_colors(*colors),
                    )
                )
            if loses_abilities:
                parts.append(("loses all abilities", Layer.ABILITY, None, lose_all_abilities))
            parts.extend(
                (f"gains {keyword}", Layer.ABILITY, None, grant_ability(keyword))
                for keyword in keywords
            )
            if power is not None and toughness is not None:
                parts.append(
                    (
                        f"has base P/T {power}/{toughness}",
                        Layer.POWER_TOUGHNESS,
                        Sublayer.SET,
                        set_power_toughness(power, toughness),
                    )
                )
            effects.extend(
                ContinuousEffect(
                    description=f"{source.name}: {target.name} {what}",
                    layer=layer,
                    sublayer=sublayer,
                    timestamp=timestamp,
                    duration=duration,
                    selector=selector,
                    modification=modification,
                )
                for what, layer, sublayer, modification in parts
            )
        return effects

    return builder


def _with_ability_list(raw: str) -> list[str] | None:
    """The abilities a "becomes a[n] ... with base power and toughness N/N,
    <a>, and <b>" tail names, as ability lines - each keyword validated the
    way every layer 6 grant is (`_split_and_validate_keywords`), and a
    "protection from <quality>" kept whole as its "Protection from ..." line
    (CR 702.16a) - or `None` when any item is neither."""
    text = raw.strip().lstrip(",").strip()
    if text.lower().startswith("and "):
        text = text[4:]
    items = [item.strip() for item in re.split(r",\s*(?:and\s+)?|\s+and\s+", text) if item.strip()]
    abilities: list[str] = []
    for item in items:
        if item.lower().startswith("protection from "):
            abilities.append("Protection from " + item[len("protection from ") :])
            continue
        validated = _split_and_validate_keywords(item)
        if validated is None:
            return None
        abilities.extend(validated)
    return abilities or None


def _becomes_type_in_addition_builder(
    extra_type: Type, keywords: Sequence[str] = ()
) -> EffectBuilder:
    """ "Target permanent becomes an artifact in addition to its other types
    until end of turn." (Liquimetal Coating) - layer 4 only (CR 613.1d),
    additive: `add_type` keeps every type the permanent already had, which is
    the whole difference from Karn's "becomes a[n] <type> creature" shape
    above (that one *replaces* the target's types with the ones it names,
    CR 205.1a - it just happens to name the old type again alongside the
    new one). One-shot and temporary (CR 611.2), unlike a static ability's
    indefinite grant, so it is timestamped and fixed to `targets` here the
    same way `_pump_and_keyword_builder` fixes its own single subject.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        effects: list[ContinuousEffect] = []
        for target in targets:
            selector = only_this_incarnation(target, target.zone_change_stamp)
            effects.append(
                ContinuousEffect(
                    description=f"{source.name}: {target.name} becomes a "
                    f"{extra_type.value} in addition to its other types",
                    layer=Layer.TYPE,
                    timestamp=timestamp,
                    duration=Duration.UNTIL_END_OF_TURN,
                    selector=selector,
                    modification=add_type(extra_type),
                )
            )
            effects.extend(
                ContinuousEffect(
                    description=f"{source.name}: {target.name} gains {keyword}",
                    layer=Layer.ABILITY,
                    timestamp=timestamp,
                    duration=Duration.UNTIL_END_OF_TURN,
                    selector=selector,
                    modification=grant_keyword(keyword),
                )
                for keyword in keywords
            )
        return effects

    return builder


def _becomes_subtype_in_addition_builder(
    subtypes: Sequence[str],
    keywords: Sequence[str],
    duration: Duration,
    *,
    replaces: bool = False,
) -> EffectBuilder:
    """`_BECOMES_SUBTYPE_IN_ADDITION_RE`'s shape: one layer 4 subtype
    addition per creature type (CR 613.1d; CR 205.1b keeps every prior type)
    and one layer 6 grant per keyword (CR 613.1f), all built from the one
    resolution and so sharing its one timestamp (CR 613.7b), fixed to the
    objects the caller resolved (CR 611.2c).

    `replaces` is the same sentence without "in addition to its other types"
    (CR 205.1a): one layer 4 `SetCreatureTypes` for all the named types."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        effects: list[ContinuousEffect] = []
        for target in targets:
            selector = only_this_incarnation(target, target.zone_change_stamp)
            if replaces:
                effects.append(
                    ContinuousEffect(
                        description=f"{source.name}: {target.name} becomes "
                        f"{with_indefinite_article(' '.join(subtypes))}",
                        layer=Layer.TYPE,
                        timestamp=timestamp,
                        duration=duration,
                        selector=selector,
                        modification=SetCreatureTypes(subtypes=tuple(subtypes)),
                    )
                )
            else:
                effects.extend(
                    ContinuousEffect(
                        description=f"{source.name}: {target.name} becomes a {subtype} "
                        "in addition to its other types",
                        layer=Layer.TYPE,
                        timestamp=timestamp,
                        duration=duration,
                        selector=selector,
                        modification=add_subtype(subtype),
                    )
                    for subtype in subtypes
                )
            effects.extend(
                ContinuousEffect(
                    description=f"{source.name}: {target.name} gains {keyword}",
                    layer=Layer.ABILITY,
                    timestamp=timestamp,
                    duration=duration,
                    selector=selector,
                    modification=grant_keyword(keyword),
                )
                for keyword in keywords
            )
        return effects

    return builder


def _creature_type_words(raw: str) -> list[str] | None:
    """ "Avatar" / "Monk Avatar" -> each CR 205.3m creature type as the
    official list spells it, or `None` if any word is not one."""
    known = {kind.lower(): kind for kind in creature_types()}
    words = raw.split()
    found = [known.get(word.lower()) for word in words]
    if not words or any(word is None for word in found):
        return None
    return [word for word in found if word is not None]


def _gain_control_until_eot_builder() -> EffectBuilder:
    """`_GAIN_CONTROL_UNTIL_EOT_RE`'s shape - Threaten's control half.

    Layer 2 (CR 613.1b), lasting until end of turn (CR 611.2a: "as long as
    stated by the spell or ability"), and the new controller is the resolving
    spell's or ability's own controller - "*you* gain control", CR 611.2's
    effect belongs to whoever controlled the object that created it.

    `only_this_incarnation` rather than `_only`: a creature that leaves the
    battlefield and comes back is a new object with no relation to the one
    this effect was applied to (CR 400.7), and CR 400.7a's carry-over is
    written about a permanent *spell* on the stack becoming a permanent, not
    about a permanent that died. DDR#989 turns on exactly that: the stolen
    land is sacrificed and returns under the earthbender's control, not the
    thief's.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        if source.controller is None:
            return []
        return [
            ContinuousEffect(
                description=f"{source.name}: {source.controller} gains control of {target.name}",
                layer=Layer.CONTROL,
                timestamp=timestamp,
                duration=Duration.UNTIL_END_OF_TURN,
                selector=only_this_incarnation(target, target.zone_change_stamp),
                modification=set_controller(source.controller),
            )
            for target in targets
        ]

    return builder


def _becomes_color_builder(*colors: Color, until_eot: bool) -> EffectBuilder:
    """ "[Subject] becomes `<colour>`." - Purelace's "Target spell or permanent
    becomes white." (confirmed with `resolve_cards`).

    Layer 5 (CR 613.1e: "Layer 5: Color-changing effects are applied"), and a
    *set* rather than an addition: CR 105.2 has no "in addition to its other
    colors" wording on this template, so `set_colors` replaces whatever the
    object had. Purelace's own reminder text - "(Mana symbols on that permanent
    remain unchanged.)" - is the rules consequence of that, not an exception to
    it: the mana cost is untouched, and only the *derived* colour (CR 202.2)
    is overwritten here.

    **No duration** unless the sentence prints one. CR 611.2a fixes a
    resolution effect's duration at "as long as stated by the spell or
    ability", and Purelace states none, so the change is permanent - which is
    what makes DDR#32 a question about layers at all rather than about the
    turn ending.

    The selector keys on the **`CardState.id`** rather than on
    `only_this_incarnation`'s zone-change stamp, and that is the whole of
    CR 400.7a: "Effects from spells, activated abilities, and triggered
    abilities that change the characteristics or controller of a permanent
    spell on the stack continue to apply to the permanent that spell becomes."
    Purelace is cast at a Clone still on the stack; the stamp is reissued when
    that spell resolves onto the battlefield, and a stamped selector would
    quietly drop the effect at exactly the moment CR 400.7a says it must
    survive. The id does not change, so keying on it carries the colour over
    for free.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        named = "".join(color.value for color in colors)
        return [
            ContinuousEffect(
                description=f"{source.name}: {target.name} becomes {named}",
                layer=Layer.COLOR,
                timestamp=timestamp,
                duration=Duration.UNTIL_END_OF_TURN if until_eot else Duration.INDEFINITE,
                selector=_only(target.id),
                modification=set_colors(*colors),
            )
            for target in targets
        ]

    return builder


def _becomes_creature_with_mana_value_pt_builder(extra_type: Type) -> EffectBuilder:
    """ "Until your next turn, up to one target ... becomes a[n] <type> creature
    with power and toughness each equal to its mana value." (Karn, the Great
    Creator's +1).

    Two layers from one ability (CR 613.6): `extra_type` plus creature in
    layer 4 (CR 613.1d - CR 205.1a's "new card type(s) replaces any existing
    card types" happens to keep the target's old type here only because the
    ability names it explicitly, "artifact creature", not because this is an
    "in addition to" grant), and the mana-value P/T in sublayer 7b
    (CR 613.4b). The P/T half reuses `set_power_toughness_to_mana_value`,
    which reads `chars.mana_value` fresh every time the board is computed
    (CR 613.5) rather than a number fixed once at resolution - the same
    choice Opalescence's identical clause already makes, and the conservative
    one: a card whose own mana value can change (double-faced, X spells
    already on the battlefield notwithstanding) stays continuously correct
    rather than freezing a snapshot CR 613.5 says should not exist.

    `until_next_turn_of` is `source.controller` - Karn's controller, the "your"
    of "until your next turn" (CR 606.4's activation is always the loyalty
    ability's controller's).
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        effects: list[ContinuousEffect] = []
        for target in targets:
            effects.append(
                ContinuousEffect(
                    description=f"{source.name}: {target.name} becomes a "
                    f"{extra_type.value} creature",
                    layer=Layer.TYPE,
                    timestamp=timestamp,
                    duration=Duration.UNTIL_YOUR_NEXT_TURN,
                    until_next_turn_of=source.controller,
                    selector=only_this_incarnation(target, target.zone_change_stamp),
                    modification=add_type(Type.CREATURE),
                )
            )
            effects.append(
                ContinuousEffect(
                    description=f"{source.name}: {target.name} has power and "
                    "toughness each equal to its mana value",
                    layer=Layer.POWER_TOUGHNESS,
                    sublayer=Sublayer.SET,
                    timestamp=timestamp,
                    duration=Duration.UNTIL_YOUR_NEXT_TURN,
                    until_next_turn_of=source.controller,
                    selector=only_this_incarnation(target, target.zone_change_stamp),
                    modification=set_power_toughness_to_mana_value,
                )
            )
        return effects

    return builder


# --------------------------------------------------------------------------
# Filtered subsets, per-object conditions, and gated self-statics
# --------------------------------------------------------------------------
#
# Every shape below is CR 611.3's static ability again, differing only in who
# it picks out: a creature subtype rather than the whole team, one colour at a
# time, the equipped creature (CR 301.5a/301.5f), or the source itself behind a
# condition. None of them was expressible before, so each of these cards
# generated nothing at all.

#: "Other Dragons you control get +1/+1." (Stormscale Scion) - CR 205.3m's
#: bare creature-type plural standing in for "creatures", the static twin of
#: `machines/effects.py`'s `_MASS_SUBTYPE_SUBJECT_RE`. Deliberately
#: case-sensitive on the subtype: Oracle text only ever capitalizes a creature
#: type, and `_ANTHEM_RE`'s literal "creatures" is tried first, so this never
#: intercepts the plain anthem.
#:
#: `subtypes` is one capitalised plural or several joined by "and"/"or"/commas
#: - Nightpack Ambusher's "Other Wolves and Werewolves you control get +1/+1."
#: and Warg Rider's "Other Orcs and Goblins you control have menace." print the
#: same group as a two-item list. Each item is read back to its type-line
#: singular by `_subtype_list_words` (`data/subtypes.canonical_subtype`, so
#: "Wolves" is "Wolf", not "Wolve"), and the group is any one of them.
_SUBTYPE_LIST = r"(?P<subtypes>[A-Z][a-z-]+(?:(?:,| and|, and| or|, or) [A-Z][a-z-]+)*)"
#: Captivating Vampire's "Other Vampire creatures you control get +1/+1." is
#: the same group with the creature type written as an adjective in front of
#: "creatures" - the older lord templating - so the noun is optional here.
_SUBTYPE_ANTHEM_RE = re.compile(
    rf"^(?P<other>[Oo]ther )?{_SUBTYPE_LIST}(?: creatures)? you control get "
    r"(?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)\.?$"
)

#: "Thopters you control have haste." (Saheeli, Jewel of Avishkar) - the same
#: bare creature-type subject as `_SUBTYPE_ANTHEM_RE`, granting a keyword
#: instead of modifying power/toughness. Case-sensitive on the subtype for the
#: same reason `_SUBTYPE_ANTHEM_RE` is: Oracle text only ever capitalizes a
#: creature type. Rith, Liberated Primeval's "Other Dragons you control have
#: ward {2}." is the same subject with a costed keyword
#: (`_KEYWORD_LIST_WITH_COSTS`).
_SUBTYPE_KEYWORD_GRANT_RE = re.compile(
    rf"^(?P<other>[Oo]ther )?{_SUBTYPE_LIST} you control "
    rf"(?:have|has) (?P<keywords>{_KEYWORD_LIST_WITH_COSTS})\.?$"
)

#: "Other Demons, Devils, Imps, and Tieflings you control get +1/+1 and have
#: lifelink." (Raphael, Fiendish Savior) - `_SUBTYPE_ANTHEM_RE` and
#: `_SUBTYPE_KEYWORD_GRANT_RE`'s two predicates on the same subtype-list
#: subject in one sentence, the identical "and have" join
#: `_ANTHEM_AND_KEYWORD_GRANT_RE` already reads for the bare "creatures you
#: control" subject. `subtypes` is any length list (CR 205.3m), Oxford comma
#: or not, "other" or not - Gisa, the Hellraiser's "Skeletons and Zombies you
#: control get +1/+1 and have menace." is the same shape as a two-item list
#: with no "other" and a different keyword, proving the reader is not fitted
#: to Raphael's own four-item list. Sublayer 7c for the pump (CR 613.4c) and
#: layer 6 for the keyword (CR 613.1f), one ability applying in two layers
#: (CR 613.6), the same split `_filtered_anthem_builder` already builds.
_SUBTYPE_ANTHEM_AND_KEYWORD_GRANT_RE = re.compile(
    rf"^(?P<other>[Oo]ther )?{_SUBTYPE_LIST} you control get "
    r"(?P<power>[+-]\d+)/(?P<toughness>[+-]\d+) and "
    r"(?:have|has) (?P<keywords>[a-z]+(?: [a-z]+)?(?:(?:,\s*| and )[a-z]+(?: [a-z]+)?)*)\.?$"
)

#: "Each other creature you control that's a Cat, Elemental, Nightmare,
#: Dinosaur, or Beast gets +1/+1 and has vigilance." (Kaheera, the Orphanguard,
#: confirmed with `resolve_cards`) - the same filtered subset written out as a
#: subtype list, with a keyword grant riding along. Sublayer 7c for the pump
#: (CR 613.4c) and layer 6 for the keyword (CR 613.1f), one ability applying in
#: two layers (CR 613.6).
_FILTERED_CREATURE_ANTHEM_RE = re.compile(
    r"^each (?P<other>other )?creature you control that's an? "
    r"(?P<subtypes>[A-Za-z][A-Za-z, ]*?) gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)"
    r"(?: and has (?P<keywords>[a-z]+(?: [a-z]+)?(?:(?:,\s*| and )[a-z]+(?: [a-z]+)?)*))?\.?$",
    re.IGNORECASE,
)

#: "This permanent's power and toughness are each equal to the number of basic
#: land types among lands you control." - Territorial Kavu's *domain* ability,
#: with its own name already rewritten to "this permanent" by
#: `self_normalized_effect_text` and the ability word stripped (CR 207.2c:
#: "Ability words ... have no special rules meaning").
#:
#: A characteristic-defining ability (CR 604.3a: "(1) It defines an object's
#: colors, subtypes, power, or toughness; (2) it is printed on the card it
#: affects"), which is why it lands in sublayer 7a (CR 613.4a) rather than 7c -
#: CR 208.2a is the printed side of it, the `*` in the power box.
_BASIC_LAND_TYPE_COUNT_CDA_RE = re.compile(
    r"^this (?:creature|permanent|token)'s power and toughness are each equal to the "
    r"number of basic land types among lands you control\.?$",
    re.IGNORECASE,
)

#: "This permanent's power and toughness are each equal to the number of
#: creatures you control that are `<subtype>`[ and/or `<subtype>`...]." - The
#: Mycotyrant's own CDA ("... Fungi and/or Saprolings"), read generally
#: rather than as a `Boneyard Wurm`-shaped hardcoded row: any number of
#: subtypes, joined by "and/or", plain "or", or a comma list, counts a
#: creature that has *any* of them (CR 205.3's own "and/or" reads as an
#: inclusive "or" - a Fungus Saproling counts once, not twice).
_CREATURE_SUBTYPE_COUNT_CDA_RE = re.compile(
    r"^this (?:creature|permanent|token)'s power and toughness are each equal to the "
    r"number of creatures you control that are "
    r"(?P<subtypes>[a-z]+(?:(?:,\s*| and/or | and | or )[a-z]+)*)\.?$",
    re.IGNORECASE,
)


def _creature_subtype_count_cda_builder(subtypes: tuple[str, ...], *, line: str) -> EffectBuilder:
    """`_CREATURE_SUBTYPE_COUNT_CDA_RE`'s shape - see its own docstring.

    Sublayer 7a (CR 613.4a), the same choice `_basic_land_type_count_cda_
    builder` makes - a CDA defines the value, it never modifies one
    (CR 613.4a against CR 613.4c) - counted live off the board through
    `CountCreaturesWithSubtypesControlledBy` rather than baked in at build
    time, since (unlike Boneyard Wurm's graveyard count) the battlefield is
    already the board the layer engine threads through every `Count` here.

    `source_ability` is `_source_line_for(source, line)`, not `line` itself -
    The Mycotyrant's own printed name is rewritten to "this permanent" by
    `self_normalized_effect_text` on the way to `_parse_layer_sentence`
    (Territorial Kavu's own defect, `_source_line_for`'s docstring), and
    `_still_exists` matches `source_ability` against `Characteristics.
    abilities`, which is the card's lines verbatim - the normalized sentence
    is never one of them, so without this the effect would look, to CR
    613.6's own "has this ability been removed" question, like it already had
    been, and never apply at all.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=(
                    f"{source.name}: power/toughness equal to the number of creatures "
                    f"you control that are {' and/or '.join(subtypes)}"
                ),
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.CHARACTERISTIC_DEFINING,
                characteristic_defining=True,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=define_power_toughness(
                    CountCreaturesWithSubtypesControlledBy(
                        username=source.controller, subtypes=subtypes
                    )
                ),
            )
        ]

    return builder


#: "This creature's/permanent's/token's [base] power is equal to the number
#: of cards in your hand." - Ms. Marvel, Kamala Khan's own granted CDA ("Ms.
#: Marvel's base power is equal to the number of cards in your hand.",
#: self-normalized to "this permanent's..." the same way every other self-
#: reference reaches this dispatcher, CR 201.5c). CR 604.3/613.4a: a
#: characteristic-defining ability written directly on the object it defines
#: sets power in sublayer 7a regardless of the word "base" in front of it -
#: the same layer Tarmogoyf's and Boneyard Wurm's own "power is equal to
#: ..." CDAs use (`_source_line_for`'s comment on those rows applies here
#: too: "base" changes nothing about which layer the ability lands in, CR
#: 613.4a already covers a CDA that merely happens to use the word).
_HAND_SIZE_POWER_CDA_RE = re.compile(
    r"^this (?:creature|permanent|token)'s (?:base )?power is equal to the "
    r"number of cards in (?:your|their) hand\.?$",
    re.IGNORECASE,
)


def _hand_size_power_cda_builder(sentence: str) -> EffectBuilder:
    """`_HAND_SIZE_POWER_CDA_RE`'s shape - see its own docstring.

    `context.hand_size_of` is read at build time the same live-recompute way
    every other off-battlefield `LayerContext` count is (`context.life_of`,
    `context.graveyard_of`, `context.unspent_mana_of`): the board is rebuilt
    on every `computed_board()` call (CR 613.5), and this whole function runs
    again each time, so the count tracks the controller's hand as it grows
    and shrinks through the rest of the turn rather than freezing at whatever
    it was the moment the ability granting this CDA resolved.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        count = context.hand_size_of(source.controller)
        return [
            ContinuousEffect(
                description=f"{source.name}: power {count} from cards in hand",
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.CHARACTERISTIC_DEFINING,
                characteristic_defining=True,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, sentence),
                selector=_only(source.id),
                modification=define_power(FixedCount(value=count)),
            )
        ]

    return builder


#: "This creature gets -1/-1 for each card in the chosen player's hand."
#: (Nyxathid) - a self pump (sublayer 7c, CR 613.4c) scaled by the hand size
#: (CR 402.1) of the player its CR 614.12a "as [this] enters, choose an
#: opponent" named (`CardState.chosen_player`), re-read on every board
#: computation the way `_hand_size_power_cda_builder` reads its own.
_SELF_PUMP_PER_CARD_IN_CHOSEN_PLAYERS_HAND_RE = re.compile(
    r"^this (?:creature|permanent) gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+) for each "
    r"card in the chosen player'?s hand\.?$",
    re.IGNORECASE,
)


def _self_pump_per_card_in_chosen_players_hand_builder(
    power: int, toughness: int, sentence: str
) -> EffectBuilder:
    """`_SELF_PUMP_PER_CARD_IN_CHOSEN_PLAYERS_HAND_RE`'s shape. No chosen
    player (it entered with none to choose) is no count, so no change."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        if source.chosen_player is None:
            return []
        count = context.hand_size_of(source.chosen_player)
        if count == 0:
            return []
        return [
            ContinuousEffect(
                description=(
                    f"{source.name}: {power * count:+d}/{toughness * count:+d} from "
                    f"{count} card(s) in {source.chosen_player}'s hand"
                ),
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.MODIFY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, sentence),
                selector=_only(source.id),
                modification=modify_power_toughness(power * count, toughness * count),
            )
        ]

    return builder


#: "This permanent's power is equal to the number of basic land types among
#: lands you control." (Fblthp, Knows the Way; Nishoba Brawler,
#: `resolve_cards`-confirmed identical wording) - *domain*'s power-only twin:
#: only the power box is `*` (CR 208.2a), the printed toughness is an ordinary
#: number (CR 208.1) that no ability names, so `define_power` is used in place
#: of `_basic_land_type_count_cda_builder`'s `define_power_toughness`, the same
#: split Nighthawk Scavenger's own power-only CDA already draws.
_BASIC_LAND_TYPE_COUNT_POWER_ONLY_CDA_RE = re.compile(
    r"^this (?:creature|permanent|token)'s power is equal to the "
    r"number of basic land types among lands you control\.?$",
    re.IGNORECASE,
)

#: "Equipped creature gets +1/+1 and has trample and haste." (Cori-Steel
#: Cutter); "Enchanted creature gets +2/+0 and has trample." (Rancor);
#: `Equipped creature has "{3}, {Q}: This creature gets +2/+2 until end of
#: turn."` (Umbral Mantle). One shape, three phrasings.
#:
#: CR 301.5a: "The creature an Equipment is attached to is called the
#: 'equipped creature'", and CR 301.5f extends the phrase to any permanent that
#: uses it. CR 303.4b is the Aura's identical sentence: "The object or player
#: an Aura is attached to is called enchanted." Both words name the same fact -
#: `CardState.attached_to` - so both belong to one regex rather than to two
#: kept in step by hand. The subject is read off the source's own `attached_to`
#: link rather than the board, since attachment is not a characteristic.
#:
#: The quoted branch is CR 113.10a's ability-adding grant with the granted
#: ability written out in full: "An effect that adds an activated ability may
#: include activation instructions for that ability. These instructions become
#: part of the ability that's added to the object." It is tried before the bare
#: keyword branch, because the quoted text is not a keyword list and must never
#: be read as one.
#: "Equipped creature gets +2/+0 and has "Whenever this creature attacks, it
#: gains your choice of trample or deathtouch until end of turn."" (Hunter's
#: Axe); "Equipped creature gets +1/+0 and has flying and "Whenever this
#: creature attacks, you gain 1 life."" (Medic's Kitesail) -
#: `_ATTACHED_CREATURE_STATIC_RE`'s "gets P/T[ and has <keywords>]" branch
#: extended with an optional trailing quoted ability, tried first since it is
#: the more specific shape. Both a bare keyword list and a quoted grant can
#: ride the same "and has" the pool already prints separately for each.
#:
#: The pump is optional: Leyline Immersion's "Enchanted creature has ward {2}
#: and "{T}: Add five mana in any combination of colors. ..."" is the same
#: keyword-and-quoted grant with no "gets" in front of it, and a keyword may
#: carry its own cost (CR 702.21a's "ward {2}").
_ATTACHED_CREATURE_PUMP_AND_QUOTED_RE = re.compile(
    r"^(?P<attachment>equipped|enchanted) creature "
    r"(?:gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+) and )?has "
    r"(?:(?P<keywords>[a-z]+(?: [a-z]+)?(?: \{[^}]+\})*"
    r"(?:(?:,\s*| and )[a-z]+(?: [a-z]+)?(?: \{[^}]+\})*)*) and )?"
    r'"(?P<granted>.+)"\.?$',
    re.IGNORECASE | re.DOTALL,
)

#: "Enchanted land has "`<ability>`"." (Security Blockade) and its Equipment
#: twins - CR 113.10a's quoted-ability grant, to the permanent the Aura or
#: Equipment is attached to (CR 303.4b, CR 301.5a) when that is not a creature.
_ATTACHED_PERMANENT_QUOTED_GRANT_RE = re.compile(
    r'^(?P<attachment>equipped|enchanted) (?:land|artifact|permanent) has "(?P<granted>.+)"\.?$',
    re.IGNORECASE | re.DOTALL,
)

_ATTACHED_CREATURE_STATIC_RE = re.compile(
    r"^(?P<attachment>equipped|enchanted) creature "
    r"(?:gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)"
    # Non-greedy: a greedy `.+` swallows the sentence's own trailing period
    # into the captured keyword list itself ("hexproof from monocolored."),
    # which then fails `_split_and_validate_keywords`'s tokenizer outright -
    # not just on the new "from <quality>" shape but on the plain
    # "trample and haste." case too. Non-greedy backtracks down to the
    # shortest match that still lets the trailing `\.?$` consume the period.
    r"(?: and has (?P<keywords>[a-z].+?)|(?P<every> and is all creature types)"
    # Meltstrider's Resolve / Wolfrider's Saddle: "gets +0/+2 and can't be
    # blocked by more than one creature" - the blocker cap (CR 509.1b) with
    # no "has" in front of it, read by the same keyword-list validator.
    r"| and (?P<restriction>can't (?:be blocked .+?|attack alone))"
    # Rope: "gets +1/+2, has reach, and can't be blocked by more than one
    # creature" - the same two grants as a comma list.
    r"|, has (?P<listed>[a-z][a-z ]*?),? and (?P<listed_restriction>can't be blocked .+?))?"
    r'|has "(?P<granted>.+)"'
    # CR 111.10j's Cursed Role: "Enchanted creature has base power and
    # toughness 1/1." - a *set* (sublayer 7b, CR 613.4b), not the `gets`
    # branch's *modify* (7c). No "until end of turn": the Role's grant is a
    # static ability with no stated duration, unlike `_BASE_PT_SET_RE`'s
    # temporary shape above.
    r"|has base power and toughness (?P<base_power>\d+)/(?P<base_toughness>\d+)"
    r"|has (?P<only_keywords>[a-z].+?))\.?$",
    re.IGNORECASE | re.DOTALL,
)

#: "Enchanted creature loses all abilities and is a Toy artifact creature with
#: base power and toughness 0/2 in addition to its other types." (Unable to
#: Scream, read with `resolve_cards`) - one Aura sentence that lands in three
#: layers at once (CR 613.6): layer 6 removes every ability (CR 613.1f), layer
#: 4 adds the card types and the creature type (CR 613.1d, CR 205.1b's "in
#: addition to its other types"), and sublayer 7b sets the base power and
#: toughness (CR 613.4b: "Effects that ... refer to the base power and/or
#: toughness of a creature apply in this layer").
#:
#: Written as its own shape rather than folded into
#: `_ATTACHED_CREATURE_STATIC_RE` because none of that regex's branches is a
#: type change, and a half-read sentence would be worse than an unread one.
#:
#: Widened (C02) to Kenrith's Transformation's "Enchanted creature loses all
#: abilities and is a green Elk creature with base power and toughness 3/3."
#: - a colour (layer 5, CR 613.1e) and no "in addition to its other types",
#: so CR 205.1a's replacement: the new card type and creature type are all
#: that is left.
#:
#: Widened (ecl T5) to Noggle the Mind's "Enchanted creature loses all
#: abilities and is a colorless Noggle with base power and toughness 1/1." -
#: "colorless" is a layer 5 set to no colour at all (CR 105.2c, CR 613.1e),
#: and no card type is named, so the Noggle is CR 205.1a's creature-type set
#: alone: the card types stay, every other creature type goes (the reminder
#: text's "It loses all colors and all other creature types").
_ATTACHED_CREATURE_LOSES_AND_BECOMES_RE = re.compile(
    r"^(?P<attachment>[Ee]quipped|[Ee]nchanted) creature loses all abilities and is an? "
    r"(?:(?P<color>white|blue|black|red|green|colorless) )?"
    r"(?P<subtype>[A-Z][a-z]+)(?: (?P<types>[a-z]+(?: [a-z]+)*))? with base power and toughness "
    r"(?P<power>\d+)/(?P<toughness>\d+)(?P<in_addition> in addition to its other types)?\.?$"
)

#: "Enchanted creature is a Turtle with base power and toughness 0/1. It
#: can't attack and loses all abilities." (Retro-Mutation); "Enchanted
#: creature is a Citizen with base power and toughness 1/1. It has defender
#: and loses all other abilities." (Spider-Man No More); "Enchanted creature
#: is a Treefolk with base power and toughness 0/4 and loses all abilities."
#: (Lignify). `_fold_attached_pronoun_riders` has already joined the "It
#: ..." sentence on. No card type is named, so this is CR 205.1a's subtype
#: *set*: the creature types are replaced (the reminder text's "It also
#: loses all other creature types"), the card types kept.
_ATTACHED_CREATURE_IS_SUBTYPE_RE = re.compile(
    r"^(?P<attachment>[Ee]nchanted|[Ee]quipped) creature is an? "
    r"(?P<subtypes>[A-Z][a-z]+(?: [A-Z][a-z]+)*) with base power and toughness "
    r"(?P<power>\d+)/(?P<toughness>\d+)"
    r"(?: and (?P<loses>loses all abilities))?\.?"
    r"(?: It (?P<rider>[^.]+))?\.?$"
)

#: "Enchanted creature is a Spirit and can't attack or block." (Fog on the
#: Barrow-Downs) - `_ATTACHED_CREATURE_IS_SUBTYPE_RE`'s subtype *set* (CR 205.1a)
#: with no base power and toughness, and the restriction (CR 508.1c, 509.1b)
#: in the same sentence instead of an "It ..." rider.
_ATTACHED_CREATURE_IS_SUBTYPE_AND_CANT_RE = re.compile(
    r"^(?P<attachment>[Ee]nchanted|[Ee]quipped) creature is an? "
    r"(?P<subtypes>[A-Z][a-z]+(?: [A-Z][a-z]+)*) and can'?t "
    r"(?P<what>attack or block|attack|block)\.?$"
)

#: "Enchanted creature can't attack or block and has "{7}: ... Activate only as
#: a sorcery."" (Hold for Ransom) - CR 508.1c/509.1b's restriction and a quoted
#: ability grant (CR 113.10a) in one sentence, each read as its own layer 6
#: grant by `_attached_creature_static_builder`.
_ATTACHED_CREATURE_CANT_AND_HAS_RE = re.compile(
    r"^(?P<attachment>[Ee]nchanted|[Ee]quipped) creature can'?t "
    r'(?P<what>attack or block|attack|block) and has "(?P<granted>.+)"\.?$'
)

#: One part of `_ATTACHED_CREATURE_IS_SUBTYPE_RE`'s rider: CR 508.1c/509.1b's
#: "can't attack [or block]" / "can't block".
_RIDER_RESTRICTION_RE = re.compile(r"^can'?t (?P<what>attack or block|attack|block)$")


def _attached_rider_parts(rider: str) -> tuple[bool, bool, list[str], list[str]] | None:
    """`(loses_all, loses_other, keywords, restrictions)` for the "It ..."
    rider, or `None` when a part is not one this reads - a half-read rider
    fails the whole sentence rather than dropping the rest."""
    loses_all = loses_other = False
    keywords: list[str] = []
    restrictions: list[str] = []
    in_has = False
    for part in (p.strip() for p in re.split(r",\s*(?:and\s+)?|\s+and\s+", rider) if p.strip()):
        lowered = part.lower()
        if lowered == "loses all abilities":
            loses_all, in_has = True, False
        elif lowered == "loses all other abilities":
            loses_other, in_has = True, False
        elif restriction := _RIDER_RESTRICTION_RE.fullmatch(lowered):
            restrictions.append(f"This creature can't {restriction.group('what')}.")
            in_has = False
        elif lowered.startswith("has ") or in_has:
            validated = _split_and_validate_keywords(lowered.removeprefix("has "))
            if validated is None:
                return None
            keywords.extend(validated)
            in_has = True
        else:
            return None
    return loses_all, loses_other, keywords, restrictions


#: "Enchanted creature gets +2/+2, has first strike and vigilance, and is a
#: legendary Soldier in addition to its other types." (Super-Soldier Serum);
#: "Equipped creature gets +1/+0, has flying, and is a Bird in addition to its
#: other types." (Raven Wings); "Enchanted creature gets +3/+3, has reach, and
#: is a Giant in addition to its other types." (Tall as a Beanstalk);
#: "Equipped creature gets +3/+2 and is a Warrior in addition to its other
#: types." (Warrior's Sword, no keyword at all). `_ATTACHED_CREATURE_STATIC_
#: RE`'s pump and keyword grant with a type grant closing the list: sublayer
#: 7c (CR 613.4c), layer 6 (CR 613.1f) and layer 4 (CR 613.1d) - CR 205.1b's
#: "in addition to its other types" keeps everything printed. The subtype
#: words are capitalised, the way Oracle prints a subtype; an optional
#: "legendary" is CR 205.4a's supertype added alongside.
_ATTACHED_CREATURE_PUMP_KEYWORDS_AND_TYPE_RE = re.compile(
    r"^(?P<attachment>[Ee]quipped|[Ee]nchanted) creature gets (?P<power>[+-]\d+)/"
    r"(?P<toughness>[+-]\d+)"
    r"(?:, has (?P<keywords>[a-z][a-z {}0-9]*?(?:,? and [a-z][a-z {}0-9]*?)?),)?"
    r" and is an? (?P<legendary>legendary )?(?P<subtypes>[A-Z][a-z]+(?: [A-Z][a-z]+)*) "
    r"in addition to its other types\.?$"
)

#: "Equipped creature can't be blocked as long as its power is 3 or less."
#: (Thieves' Tools), the unconditional "Equipped creature can't be blocked."
#: (Prowler's Helm), and the quality-gated "Equipped creature can't be
#: blocked by creatures with power 4 or greater." (Hedgewitch's Mask) /
#: "Enchanted creature can't be blocked by Spirits." (Field of Reality) -
#: CR 509.1b's restriction granted in layer 6 (CR 613.1f) to whatever the
#: Equipment or Aura is attached to, as the self-referential sentence
#: `machines/combat.py`'s evasion reader enforces (its own general "by
#: `<description>`" fallback reads the granted quality the identical way it
#: reads a printed one).
_ATTACHED_CREATURE_CANT_BE_BLOCKED_RE = re.compile(
    r"^(?P<attachment>equipped|enchanted) creature can'?t be blocked"
    r"(?:(?P<condition> as long as its power is \d+ or less)"
    r"|(?: by (?P<description>[A-Za-z][A-Za-z0-9' -]*?)))?\.?$",
    re.IGNORECASE,
)

#: Security Bypass: "As long as enchanted creature is attacking alone, it can't
#: be blocked." - the same CR 509.1b grant as `_ATTACHED_CREATURE_CANT_BE_
#: BLOCKED_RE`, gated on CR 506.5's "attacks alone" (`machines/conditions/
#: objects`'s "it's attacking alone"), read live by the evasion reader.
_ATTACHED_CREATURE_CANT_BE_BLOCKED_WHILE_ATTACKING_ALONE_RE = re.compile(
    r"^as long as (?P<attachment>equipped|enchanted) creature is attacking alone, "
    r"it can'?t be blocked\.?$",
    re.IGNORECASE,
)

#: Uneasy Alliance: "Enchanted creature can't attack or block." - CR 508.1c's
#: and CR 509.1b's restrictions granted together in layer 6 (CR 613.1f), the
#: identical family `_ATTACHED_CREATURE_CANT_BE_BLOCKED_RE` above already
#: grants (CR 509.1b alone); read the same self-referential way once granted -
#: `combat._self_attack_restriction_sentence` already accepts "This creature
#: can't attack or block." for the attack half, and this task widens
#: `combat._self_block_restriction_sentences`/`_parse_self_block_restriction`
#: to read the identical text for the block half too.
_ATTACHED_CREATURE_CANT_ATTACK_OR_BLOCK_RE = re.compile(
    r"^(?P<attachment>equipped|enchanted) creature can'?t attack or block\.?$",
    re.IGNORECASE,
)

#: "Enchanted permanent is a Construct creature with base power and
#: toughness 5/5 in addition to its other types." (Puppet Crafting);
#: "Enchanted artifact is a creature with base power and toughness 5/5 in
#: addition to its other types." (Ensoul Artifact, no subtype at all);
#: "Enchanted artifact is a Golem creature with base power and toughness
#: 5/4 in addition to its other types." (Zoetic Glyph) - one shape, an
#: optional subtype. `_ATTACHED_CREATURE_LOSES_AND_BECOMES_RE`'s twin with no
#: "loses all abilities" and a bare "permanent"/"artifact" subject rather
#: than "creature", since the whole point is animating something that was
#: not a creature yet.
_ATTACHED_PERMANENT_BECOMES_CREATURE_RE = re.compile(
    r"^(?P<attachment>[Ee]quipped|[Ee]nchanted) (?P<subject>permanent|artifact|enchantment) is "
    r"an? (?:(?P<subtype>[A-Z][a-z]+) )?creature with base power and toughness "
    r"(?P<power>\d+)/(?P<toughness>\d+) in addition to its other types\.?$"
)


#: "Creatures entering don't cause abilities to trigger." (Torpor Orb);
#: "Artifacts and creatures entering the battlefield don't cause abilities to
#: trigger." (Karn, Argent Defender) - an and-joined card-type list, "the
#: battlefield" optional (Torpor Orb's own Oracle wording drops it).
#: "Permanents entering don't cause abilities of permanents your opponents
#: control to trigger." (Elesh Norn, Mother of Machines) - "permanents" names
#: every entering permanent, and the optional scope narrows which abilities
#: are stopped to those of permanents the source's controller's opponents
#: control.
_DONT_CAUSE_TRIGGERS_RE = re.compile(
    r"^(?P<types>[a-z]+(?:,\s*[a-z]+)*(?:\s+and\s+[a-z]+)?) entering(?: the battlefield)? "
    r"don'?t cause abilities(?P<opponents> of permanents your opponents control)? "
    r"to trigger\.?$",
    re.IGNORECASE,
)

#: "Traxos, Scourge Eternal doesn't untap during your untap step." - the
#: card's own name is already rewritten to "this permanent" by `self_
#: normalized_effect_text`. Basalt Monolith's identical shape on an artifact
#: proves this is the mechanic, not the creature type.
_SELF_DOESNT_UNTAP_RE = re.compile(
    r"^this (?:creature|artifact|permanent|token) (?:enters tapped and )?doesn'?t untap "
    r"during your untap step\.?$",
    re.IGNORECASE,
)

#: "Enchanted creature [loses all abilities and ]doesn't untap during its
#: controller's untap step." (Infinite Coursework and Enchanted River's Grasp
#: share the combined form; Apathy and Bind the Monster print the plain one).
_ATTACHED_DOESNT_UNTAP_RE = re.compile(
    r"^(?P<attachment>equipped|enchanted) (?P<subject>creature|permanent|artifact) "
    r"(?:(?P<loses>loses all abilities) and )?(?:doesn'?t untap during its "
    r"controller'?s untap step|(?P<cant>can'?t become untapped))"
    r"(?: and its activated abilities can'?t be activated(?: unless they'?re mana abilities)?)?"
    r"\.?$",
    re.IGNORECASE,
)

#: "can't have counters put on it", optionally paired with "can't become
#: untapped" in either order joined by "and" - Melira's Keepers' and
#: Tatterkite's own plain "This creature can't have counters put on it.",
#: and Blossombind's Aura "Enchanted creature can't become untapped and
#: can't have counters put on it." Neither half is a keyword
#: (`_ATTACHED_DOESNT_UNTAP_RE`/`_SELF_DOESNT_UNTAP_RE` already read the
#: untap restriction alone, with no counters clause), so this is its own
#: pair of shapes rather than a widening of those two - but the counters
#: half is mandatory in both regexes below, which is what keeps this from
#: ever matching (and so duplicating) a bare "can't become untapped" line
#: those two already own.
_CANT_BECOME_UNTAPPED_CLAUSE = r"can'?t become untapped"
_CANT_HAVE_COUNTERS_CLAUSE = r"can'?t have counters put on it"
_SELF_CANT_HAVE_COUNTERS_RE = re.compile(
    r"^this (?:creature|artifact|permanent|token) "
    rf"(?:(?P<untap_first>{_CANT_BECOME_UNTAPPED_CLAUSE}) and )?"
    rf"{_CANT_HAVE_COUNTERS_CLAUSE}"
    rf"(?: and (?P<untap_second>{_CANT_BECOME_UNTAPPED_CLAUSE}))?\.?$",
    re.IGNORECASE,
)
_ATTACHED_CANT_HAVE_COUNTERS_RE = re.compile(
    r"^(?P<attachment>equipped|enchanted) (?P<subject>creature|permanent|artifact) "
    rf"(?:(?P<untap_first>{_CANT_BECOME_UNTAPPED_CLAUSE}) and )?"
    rf"{_CANT_HAVE_COUNTERS_CLAUSE}"
    rf"(?: and (?P<untap_second>{_CANT_BECOME_UNTAPPED_CLAUSE}))?\.?$",
    re.IGNORECASE,
)


def _cant_have_counters_effects(
    *,
    selector: Selector,
    subject_words: str,
    also_cant_become_untapped: bool,
    source: CardState,
    timestamp: int,
    line: str,
) -> list[ContinuousEffect]:
    """The `ContinuousEffect`s `_self_cant_have_counters_builder` and
    `_attached_cant_have_counters_builder` share: CR 122.6's counter
    prohibition (`CANT_HAVE_COUNTERS_TEXT`, read by `Game.add_counters`),
    plus CR 502.1's untap prohibition (`CANT_BECOME_UNTAPPED_TEXT`, read by
    `CardState.untap`) when the sentence also prints it - both layer 6 (CR
    613.1f), both timestamped and keyed to the same printed line as every
    other static ability here.
    """
    effects = [
        ContinuousEffect(
            description=f"{source.name}: {subject_words} can't have counters put on it",
            layer=Layer.ABILITY,
            timestamp=timestamp,
            source_id=source.id,
            source_ability=_source_line_for(source, line),
            selector=selector,
            modification=grant_ability(CANT_HAVE_COUNTERS_TEXT),
        )
    ]
    if also_cant_become_untapped:
        effects.append(
            ContinuousEffect(
                description=f"{source.name}: {subject_words} can't become untapped",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=selector,
                modification=grant_ability(CANT_BECOME_UNTAPPED_TEXT),
            )
        )
    return effects


#: Solemnity's "Counters can't be put on artifacts, creatures, enchantments,
#: or lands." - the board-wide form of the same CR 122.6 prohibition, over
#: every permanent of the listed card types whoever controls it. A type the
#: list does not name (a planeswalker's loyalty, a battle's defense) is
#: untouched.
_TYPES_CANT_HAVE_COUNTERS_RE = re.compile(
    r"^counters can'?t be put on (?P<types>[a-z, ]+?)\.?$", re.IGNORECASE
)
_PLURAL_CARD_TYPES: dict[str, Type] = {
    f"{card_type.value}s": card_type
    for card_type in (
        Type.ARTIFACT,
        Type.BATTLE,
        Type.CREATURE,
        Type.ENCHANTMENT,
        Type.LAND,
        Type.PLANESWALKER,
    )
}


def _plural_card_type_list(text: str) -> tuple[Type, ...] | None:
    """ "artifacts, creatures, enchantments, or lands" as card types, or None
    when any word is not a permanent card type's plural."""
    words = [w for w in re.split(r",\s*(?:or\s+|and\s+)?|\s+(?:or|and)\s+", text.strip()) if w]
    types = [_PLURAL_CARD_TYPES.get(word.strip().lower()) for word in words]
    if not types or any(card_type is None for card_type in types):
        return None
    return tuple(card_type for card_type in types if card_type is not None)


def _types_cant_have_counters_builder(card_types: tuple[Type, ...], *, line: str) -> EffectBuilder:
    """`_TYPES_CANT_HAVE_COUNTERS_RE`'s shape: Solemnity."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return _cant_have_counters_effects(
            selector=PermanentsOfTypes(card_types=card_types),
            subject_words=", ".join(f"{card_type.value}s" for card_type in card_types),
            also_cant_become_untapped=False,
            source=source,
            timestamp=timestamp,
            line=line,
        )

    return builder


def _self_cant_have_counters_builder(
    *, also_cant_become_untapped: bool, line: str
) -> EffectBuilder:
    """`_SELF_CANT_HAVE_COUNTERS_RE`'s shape: Melira's Keepers, Tatterkite."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return _cant_have_counters_effects(
            selector=_only(source.id),
            subject_words="this permanent",
            also_cant_become_untapped=also_cant_become_untapped,
            source=source,
            timestamp=timestamp,
            line=line,
        )

    return builder


def _attached_cant_have_counters_builder(
    *, subject: str, also_cant_become_untapped: bool, line: str
) -> EffectBuilder:
    """`_ATTACHED_CANT_HAVE_COUNTERS_RE`'s shape: Blossombind's own combined
    line - CR 613.1f for both grants, landing on whatever `attached_to`
    points at, the same as `_attached_doesnt_untap_builder`."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        attached = source.attached_to
        if attached is None:
            return []
        return _cant_have_counters_effects(
            selector=_only(attached),
            subject_words=f"{subject} creature",
            also_cant_become_untapped=also_cant_become_untapped,
            source=source,
            timestamp=timestamp,
            line=line,
        )

    return builder


#: "Other creatures are Food artifacts in addition to their other types and
#: have "{2}, {T}, Sacrifice this permanent: You gain 3 life."" (Ygra, Eater of
#: All, read out of the pool fixture) - a board-wide type grant that reaches
#: *every* other creature, not only its controller's, with a quoted ability
#: riding along.
#:
#: Not `_BOARD_WIDE_TYPE_GRANT_RE`'s shape: that one is scoped by "you control"
#: and names no subtype. Layer 4 for the card type and the subtype (CR 613.1d),
#: layer 6 for the quoted ability (CR 613.1f, CR 113.10a).
_OTHER_CREATURES_ARE_TYPE_RE = re.compile(
    r"^(?P<other>[Oo]ther )?[Cc]reatures are (?P<subtype>[A-Z][a-z]+) (?P<granted>[a-z]+) "
    r"in addition to their other types"
    r'(?: and have "(?P<ability>.+)")?\.?$',
    re.DOTALL,
)

#: "Each nonland permanent you control is all colors." (Leyline of the
#: Guildpact) - layer 5 (CR 613.1e: "Layer 5: Color-changing effects are
#: applied"), setting the object to all five (CR 105.1's colours; CR 105.2's
#: "An object can be one or more of the five colors").
_ALL_COLORS_RE = re.compile(
    r"^each (?P<nonland>nonland )?permanent you control is all colors\.?$",
    re.IGNORECASE,
)

#: "`<self>` is all colors." (self-normalised to "this permanent" by
#: `self_normalized_effect_text`, CR 201.5) - Sphinx of the Guildpact's own
#: characteristic-defining line, and Awaken the Maelstrom's identical one on
#: a spell face rather than a permanent (CR 112.6a: the ability functions in
#: whatever zone the object naming itself is in, on the stack included, so
#: the same layer-5 `set_colors` builder answers for both once `_dispatch_
#: category`/the spell path feed it the normalised "this permanent" text).
_SELF_ALL_COLORS_RE = re.compile(r"^this permanent is all colors\.?$", re.IGNORECASE)

#: "As long as there are four or more card types among cards in your graveyard,
#: this creature gets +2/+2, has flying, and attacks each combat if able."
#: (Dragon's Rage Channeler's *delirium* ability, the ability word stripped -
#: CR 207.2c). A static ability whose effect exists only while its condition
#: holds (CR 604.2: "These effects are active as long as the permanent with the
#: ability remains on the battlefield and has the ability"), rebuilt from the
#: graveyard every time the board is computed (CR 613.5), so no stored
#: `Duration` is involved at all: when the condition is false the sweep simply
#: produces no effect.
#:
#: The pile counted is the only thing the two printings of this shape differ
#: in: delirium's "cards in your graveyard", or Keen-Eyed Curator's "cards
#: exiled with this creature" - CR 607.2a's linked pile, the cards this very
#: object's own exile ability put there ("As long as there are four or more
#: card types among cards exiled with this creature, it gets +4/+4 and has
#: trample."), where the subject is the pronoun "it" rather than "this
#: creature" again.
_GRAVEYARD_CARD_TYPES_GATED_SELF_STATIC_RE = re.compile(
    r"^as long as there are (?P<count>[a-z]+) or more card types among cards "
    r"(?:in your graveyard|(?P<linked>exiled with this \w+)), "
    r"(?:this (?:creature|permanent|token)|it) gets (?P<power>[+-]\d+)/"
    r"(?P<toughness>[+-]\d+)(?P<rest>.*?)\.?$",
    re.IGNORECASE,
)

#: "descend 4"/"descend 8" (CR 207.2c's own ability-word list) - the same
#: gated-self-static shape as delirium above, printed both ways round in the
#: pool: condition-leading (Akawalli, the Seething Tower's own "As long as
#: there are four or more permanent cards in your graveyard, Akawalli gets
#: +2/+2 and has trample.") and condition-trailing (Basking Capybara's "This
#: creature gets +3/+0 as long as there are four or more permanent cards in
#: your graveyard."). CR 700.11's own "permanent card" - artifact, battle,
#: creature, enchantment, land, planeswalker (CR 110.4a) - is `count_
#: permanent_cards`, not `count_card_types`: the two ability words happen to
#: share delirium's gated-static template, not its count.
#: Read after `self_normalized_effect_text` has already rewritten Akawalli's
#: own literal name to "this permanent" (`_layer_readable_sentences_
#: uncached`'s own call), the same normalisation every self-referential
#: static sentence in this module already relies on - so no literal-name
#: branch is needed here, only "this creature/permanent/token".
#:
#: Akawalli's own Descend 8 ("... gets an additional +2/+2 and can't be
#: blocked by more than one creature.") is the same template stacked on top
#: of its own Descend 4: "an additional" is an optional word ahead of the
#: pump delta (CR 613.4c's sublayer 7c applies every static's own +2/+2
#: independently regardless of the printed adjective - it is there only so
#: the two pumps read as additive English, not as a rules instruction), and
#: the trailing grant is `_split_gated_grants`' plain "not `has ...`, so
#: granted verbatim" branch: CR 509.1b's own evasion-restriction shape, read
#: at the combat layer by `machines/combat.py`'s `blocked_by_at_most_one_
#: refusal`, the same way that module already reads Ghalta's/Loot's own
#: literal-text grants rather than a `Keyword` member, because "can't be
#: blocked by more than one creature" has no keyword name of its own.
#:
#: Widened (C02) to any card type in the count - Undercover Skrull's "As long
#: as there are two or more creature cards in your graveyard, this creature
#: gets +2/+2 and is all creature types." - and to the "is all creature
#: types" rider, a layer 4 addition (CR 613.1d) rather than a granted line.
_DESCEND_GATED_SELF_STATIC_LEADING_RE = re.compile(
    r"^as long as there are (?P<count>[a-z]+) or more "
    r"(?P<card_type>permanent|creature|artifact|enchantment|land|instant|sorcery) cards in your "
    r"graveyard, this (?:creature|permanent|token) "
    r"(?:gets (?:an additional )?(?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)(?P<rest>.*?)"
    r"|(?P<grant_only>has .+?))\.?$",
    re.IGNORECASE,
)
_DESCEND_GATED_SELF_STATIC_TRAILING_RE = re.compile(
    r"^this (?:creature|permanent|token) "
    r"(?:gets (?:an additional )?(?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)(?P<rest>.*?)"
    r"|(?P<grant_only>has .+?))"
    r" as long as there are (?P<count>[a-z]+) or more permanent cards in your graveyard\.?$",
    re.IGNORECASE,
)

#: Threshold's own trailing form (CR 207.2c: an ability word, no rules meaning
#: of its own - "Threshold — " is stripped before this is ever reached):
#: "This creature gets +1/+0 and has flying as long as there are seven or more
#: cards in your graveyard." (Theorix Metamage) - the condition trails instead
#: of leading, and counts plain cards rather than card types.
_GRAVEYARD_CARD_COUNT_GATED_SELF_STATIC_RE = re.compile(
    r"^this (?:creature|permanent|token) gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)"
    r"(?P<rest>.*?) as long as there (?:is|are) (?P<count>[a-z]+) or more cards? in your "
    r"graveyard\.?$",
    re.IGNORECASE,
)

#: A self pump/grant gated on the unlocked doors among its controller's Rooms
#: (CR 709.5c) - Rampaging Soulrager's "This creature gets +3/+0 as long as there
#: are two or more unlocked doors among Rooms you control." CR 604.2: active only
#: while the condition holds; CR 611.3a re-reads the count on every computation
#: (`LayerContext.unlocked_doors_by_player`).
_UNLOCKED_DOORS_GATED_SELF_STATIC_TRAILING_RE = re.compile(
    r"^this (?:creature|permanent|token) "
    r"(?:gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)(?P<rest>(?: and has [^.]+?)?)"
    r"|(?P<grant_only>has .+?))"
    r" as long as there (?:is|are) (?P<count>[a-z]+|\d+) or more unlocked doors among "
    r"rooms you control\.?$",
    re.IGNORECASE,
)

#: "Lands your opponents control with the chosen name lose all land types and
#: abilities, and they gain "{T}: Add one mana of any color."" (Alpine Moon) -
#: a group of permanents picked by the name chosen as the source entered (CR
#: 614.12a, `CardState.choice`), losing its land types in layer 4 (CR
#: 613.1d) and its abilities in layer 6 (CR 613.1f), then - later in the same
#: layer, CR 613.3's timestamp order within one effect - gaining the quoted
#: ability.
_CHOSEN_NAME_GROUP_LOSES_RE = re.compile(
    r"^(?P<subject>lands|creatures|permanents)"
    r"(?P<scope> your opponents control| you control)? with the chosen name "
    r"lose all (?P<what>land types and abilities|abilities)"
    r'(?:,? and (?:they )?gain "(?P<granted>[^"]+)")?\.?$',
    re.IGNORECASE,
)

#: A self pump/grant gated on its controller's life total - condition-leading
#: (Serra Ascendant's "As long as you have 30 or more life, this creature gets
#: +5/+5 and has flying.") and condition-trailing (Divinity of Pride's "This
#: creature gets +4/+4 as long as you have 25 or more life."). CR 604.2: the
#: effect is active only while the condition holds, and CR 611.3a re-reads the
#: life total (`LayerContext.life_of`) on every computation. The pump is
#: sublayer 7c (CR 613.4c), the grants layer 6 (CR 613.1f).
_LIFE_GATED_SELF_STATIC_LEADING_RE = re.compile(
    rf"^as long as you have (?P<count>{COUNT}) or more (?P<what>life|unspent mana), "
    r"(?:this (?:creature|permanent|token)|it) "
    r"(?:gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)(?P<rest>.*?)|(?P<grant_only>has .+?))\.?$",
    re.IGNORECASE,
)
_LIFE_GATED_SELF_STATIC_TRAILING_RE = re.compile(
    r"^this (?:creature|permanent|token) "
    r"(?:gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)(?P<rest>(?: and has [^.]+?)?)"
    r"|(?P<grant_only>has .+?))"
    rf" as long as you have (?P<count>{COUNT}) or more (?P<what>life|unspent mana)\.?$",
    re.IGNORECASE,
)

#: A self pump/grant gated on Infusion's own turn-history fact (CR 207.2c)
#: instead of a live life *total* - Tenured Concocter's and Ulna Alley
#: Shopkeep's identical "This creature gets +2/+0 as long as you gained life
#: this turn." `_LIFE_GATED_SELF_STATIC_LEADING_RE`/`_TRAILING_RE`'s own
#: pair, with the condition swapped for `LayerContext.gained_life_this_turn`
#: (the fact CR 604.2/611.3a re-reads on every board computation, same as
#: the life-total gate above) in place of `life_of`.
_GAINED_LIFE_GATED_SELF_STATIC_LEADING_RE = re.compile(
    r"^as long as you gained life this turn, "
    r"(?:this (?:creature|permanent|token)|it) "
    r"(?:gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)(?P<rest>.*?)|(?P<grant_only>has .+?))\.?$",
    re.IGNORECASE,
)
_GAINED_LIFE_GATED_SELF_STATIC_TRAILING_RE = re.compile(
    r"^this (?:creature|permanent|token) "
    r"(?:gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)(?P<rest>(?: and has [^.]+?)?)"
    r"|(?P<grant_only>has .+?))"
    r" as long as you gained life this turn\.?$",
    re.IGNORECASE,
)

#: A *group* pump/keyword grant gated the same way - Thornfist Striker's
#: "Creatures you control get +1/+0 and have trample as long as you gained
#: life this turn." Unlike the self-only pair above (`_only(source.id)`),
#: the affected group is every creature the controller controls (CR 611.3a's
#: live "creatures you control", `creatures_controlled_by`), so this is its
#: own builder (`_context_gated_group_pump_and_keyword_builder`) rather than
#: reusing `_context_gated_self_pump_builder`.
_GAINED_LIFE_GATED_GROUP_STATIC_RE = re.compile(
    r"^creatures you control get (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)"
    r"(?: and (?:have|has) (?P<keywords>[a-z]+(?: [a-z]+)?(?:(?:,\s*| and )[a-z]+(?: [a-z]+)?)*))?"
    r" as long as you gained life this turn\.?$",
    re.IGNORECASE,
)

#: The starting-life comparison itself (CR 103.4), as a fragment shared by
#: every sentence shape below rather than a second copy of the grammar per
#: shape - three printed templates, one comparison:
#:
#: - "your life total is greater/less than [or equal to] your starting life
#:   total" (Path of Bravery's own group static);
#: - the same comparison with a printed numeric gap, "your life total is at
#:   least N greater/less than your starting life total" (Elenda, Saint of
#:   Dusk's own second self-pump, "gets an additional +5/+5 as long as your
#:   life total is at least 10 greater than your starting life total.");
#: - the CR-standard "you have at least N life more/less than your starting
#:   life total" (Leyline of Hope's and Righteous Valkyrie's own group
#:   statics, Ajani/Angel of Destiny/Ayli/Speaker of the Heavens/Chalice of
#:   Life's activation and trigger conditions - the identical wording
#:   `machines/conditions/player.py`'s `_life_against_starting` already
#:   reads for those, never a second grammar for the same words).
#:
#: Embedded verbatim into every sentence-shape regex below, so `_life_
#: against_starting_gate` can read the same group names off any of their
#: matches without a separate reader per shape.
_STARTING_LIFE_CONDITION = (
    r"your life total is (?:(?P<direction>less|greater) than(?P<or_equal> or equal to)?"
    r"|(?P<equal>equal to)|at least (?P<threshold>\d+) (?P<threshold_direction>greater|less) than)"
    r" your starting life total"
    r"|you have at least (?P<amount>\d+) life (?P<amount_direction>more|less|fewer) than"
    r" your starting life total"
)

#: The group pump gated, condition-leading, on `_STARTING_LIFE_CONDITION` -
#: Path of Bravery's own "As long as your life total is greater than or
#: equal to your starting life total, creatures you control get +1/+1." and
#: Leyline of Hope's/Righteous Valkyrie's own "As long as you have at least 7
#: life more than your starting life total, creatures you control get
#: +2/+2." CR 604.2/611.3a: re-read on every computation, off `LayerContext.
#: life_of`/`starting_life_of`.
_STARTING_LIFE_GATED_GROUP_STATIC_RE = re.compile(
    rf"^as long as (?:{_STARTING_LIFE_CONDITION}), "
    r"creatures you control get (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)"
    r"(?: and (?:have|has) (?P<keywords>[a-z]+(?: [a-z]+)?(?:(?:,\s*| and )[a-z]+(?: [a-z]+)?)*))?"
    r"\.?$",
    re.IGNORECASE,
)

#: The self-static twin, condition-leading - Elenda, Saint of Dusk's own "As
#: long as your life total is greater than your starting life total, Elenda
#: gets +1/+1 and has menace." Read after `self_normalized_effect_text` has
#: already rewritten "Elenda" to "this permanent" (`_layer_readable_
#: sentences_uncached`'s own call, the same normalisation `_LIFE_GATED_SELF_
#: STATIC_LEADING_RE`'s own "this creature"/"it" pair already relies on), so
#: no literal-name branch is needed here either.
_STARTING_LIFE_GATED_SELF_STATIC_LEADING_RE = re.compile(
    rf"^as long as (?:{_STARTING_LIFE_CONDITION}), "
    r"(?:this (?:creature|permanent|token)|it) "
    r"(?:gets (?:an additional )?(?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)(?P<rest>.*?)"
    r"|(?P<grant_only>has .+?))\.?$",
    re.IGNORECASE,
)

#: The self-static twin, condition-trailing - Elenda, Saint of Dusk's own
#: second sentence, "Elenda gets an additional +5/+5 as long as your life
#: total is at least 10 greater than your starting life total." (CR 613.4c's
#: sublayer 7c stacks this pump on top of the first static's own +1/+1
#: independently, the same "an additional" adjective `_DESCEND_GATED_SELF_
#: STATIC_LEADING_RE`'s own docstring already reads as rules-inert English).
_STARTING_LIFE_GATED_SELF_STATIC_TRAILING_RE = re.compile(
    rf"^this (?:creature|permanent|token) "
    r"gets (?:an additional )?(?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)"
    r"(?P<rest>(?: and has [^.]+?)?)"
    rf" as long as (?:{_STARTING_LIFE_CONDITION})\.?$",
    re.IGNORECASE,
)


def _life_against_starting_gate(
    match: re.Match[str],
) -> Callable[[CardState, LayerContext], bool]:
    """`_STARTING_LIFE_CONDITION`'s comparison, as a gate - shared by every
    sentence shape that embeds it, since a `re.Match` answers `.group(name)`
    the same way regardless of which of those compiled it."""
    threshold_text = match.group("threshold")
    if threshold_text is not None:
        threshold = int(threshold_text)
        more = (match.group("threshold_direction") or "").lower() == "greater"

        def gate(source: CardState, context: LayerContext) -> bool:
            life = context.life_of(source.controller)
            start = context.starting_life_of(source.controller)
            if life is None or start is None:
                return False
            difference = life - start
            return difference >= threshold if more else -difference >= threshold

        return gate

    amount_text = match.group("amount")
    if amount_text is not None:
        amount = int(amount_text)
        more = (match.group("amount_direction") or "").lower() == "more"

        def gate(source: CardState, context: LayerContext) -> bool:
            life = context.life_of(source.controller)
            start = context.starting_life_of(source.controller)
            if life is None or start is None:
                return False
            difference = life - start
            return difference >= amount if more else -difference >= amount

        return gate

    direction = (match.group("direction") or "").lower()
    or_equal = match.group("or_equal") is not None or match.group("equal") is not None

    def gate(source: CardState, context: LayerContext) -> bool:
        life = context.life_of(source.controller)
        start = context.starting_life_of(source.controller)
        if life is None or start is None:
            return False
        if or_equal and life == start:
            return True
        if direction == "greater":
            return life > start
        if direction == "less":
            return life < start
        return False

    return gate


def _context_gated_group_pump_and_keyword_builder(
    condition: Callable[[CardState, LayerContext], bool],
    power: int,
    toughness: int,
    granted: list[str],
    *,
    line: str,
    description: str,
) -> EffectBuilder:
    """ "Creatures you control get +N/+N [and have `<keywords>`] as long as
    `<condition>`." - `_context_gated_self_pump_builder`'s group-wide twin:
    the same build-time gate (CR 604.2, CR 611.3a: absent outright, not
    merely zeroed, while `condition` is false), over `creatures_controlled_
    by(source.controller)` (CR 611.3a's live group) instead of the source
    alone.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        if not condition(source, context):
            return []
        selector = creatures_controlled_by(source.controller)
        effects: list[ContinuousEffect] = []
        if power or toughness:
            effects.append(
                ContinuousEffect(
                    description=(
                        f"{source.name}: creatures you control get "
                        f"{power:+d}/{toughness:+d} {description}"
                    ),
                    layer=Layer.POWER_TOUGHNESS,
                    sublayer=Sublayer.MODIFY,
                    timestamp=timestamp,
                    source_id=source.id,
                    source_ability=_source_line_for(source, line),
                    selector=selector,
                    modification=modify_power_toughness(power, toughness),
                )
            )
        effects.extend(
            ContinuousEffect(
                description=f"{source.name}: creatures you control have {ability} {description}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=selector,
                modification=grant_keyword(ability),
            )
            for ability in granted
        )
        return effects

    return builder


#: A Theros god's own type removal: "As long as your devotion to red and green
#: is less than seven, Xenagos isn't a creature." (Xenagos, God of Revels);
#: "As long as your devotion to blue is less than five, Thassa isn't a
#: creature." (Thassa, Deep-Dwelling). The self-reference is already "this
#: permanent" (`self_normalized_effect_text`, CR 201.5). Layer 4 (CR 613.1d:
#: "Type-changing effects ... change an object's card type"), active only
#: while the devotion (CR 700.5, `LayerContext.devotion_of`) is under the
#: number (CR 604.2, CR 611.3a).
_DEVOTION_GATED_NOT_A_CREATURE_RE = re.compile(
    r"^as long as your devotion to (?P<colors>(?:white|blue|black|red|green)"
    r"(?:(?:,\s*|,? and )(?:white|blue|black|red|green))*) "
    rf"is less than (?P<count>{COUNT}), "
    r"(?:this [a-z]+|it|(?:he|she|they)) (?:isn't|is not|aren't) a creature\.?$",
    re.IGNORECASE,
)

#: "During your turn, this creature has first strike." (Skilled Battlecarver) -
#: a whole-turn condition (whose turn it is), not something a `Selector` can
#: judge from the board, so it is checked at build time off
#: `LayerContext.active_player` the same way the graveyard-count gates above
#: are checked off `LayerContext.graveyard_of`.
_SELF_DURING_YOUR_TURN_KEYWORD_GRANT_RE = re.compile(
    r"^during your turn, this (?:creature|permanent|token) (?:has|have) "
    r"(?P<keywords>[a-z]+(?: [a-z]+)?(?:(?:,\s*| and )[a-z]+(?: [a-z]+)?)*)\.?$",
    re.IGNORECASE,
)

#: "During your turn, as long as this creature is equipped, it has double strike
#: and indestructible." (Cloud, Planet's Champion) - the turn gate of the rung
#: above plus Brass Knuckles' attachment test (`SelfIfAttachedCount`, CR 301.5:
#: an Equipment attached to it makes it "equipped").
_SELF_DURING_YOUR_TURN_IF_EQUIPPED_KEYWORD_GRANT_RE = re.compile(
    r"^during your turn, as long as this (?:creature|permanent|token) is equipped, "
    r"(?:it|this (?:creature|permanent|token)) (?:has|have) "
    r"(?P<keywords>[a-z]+(?: [a-z]+)?(?:(?:,\s*| and )[a-z]+(?: [a-z]+)?)*)\.?$",
    re.IGNORECASE,
)

#: "This creature has vigilance as long as you control a Jace planeswalker."
#: (Mind Meanderer) - a board-only condition (does the controller control a
#: permanent of this type/subtype), so it lives in `SelfIfControls` rather
#: than being checked at build time.
#:
#: "another" (Bolg's Company's "This creature has haste as long as you
#: control another Goblin.", Dain's Company's "... lifelink ... another
#: Dwarf.", Stampeding Horncrest's "... another Dinosaur.") excludes the
#: source itself, and a bare subtype needs no card type after it.
_SELF_CONTROLS_KEYWORD_GRANT_RE = re.compile(
    r"^this (?:creature|permanent|token) (?:has|have) "
    r"(?P<keywords>[a-z]+(?: [a-z]+)?(?:(?:,\s*| and )[a-z]+(?: [a-z]+)?)*) as long as you "
    r"control (?:an?|(?P<another>another)) "
    r"(?:(?P<subtype>(?-i:[A-Z][a-zA-Z']*))(?: (?P<cardtype>[a-z]+))?|(?P<cardtype_only>[a-z]+))"
    r"\.?$",
    re.IGNORECASE,
)

#: "This creature has deathtouch as long as you control at least three other
#: snow permanents." (Ice-Fang Coatl) / "Svyelun has indestructible as long
#: as you control at least two other Merfolk." (Svyelun of Sea and Sky, its
#: own name already rewritten to "this permanent" by `self_normalized_
#: effect_text`, CR 201.5) / Ephara, Ever-Sheltering's "... as long as you
#: control at least three other enchantments." - `_SELF_CONTROLS_KEYWORD_
#: GRANT_RE`'s identical grant, but counted rather than a bare "a/another
#: `<quality>`": the comparison vocabulary is `machines/triggers.
#: py::_CONTROLLED_SUBTYPE_COUNT`'s own ("at least"/"more than"/"fewer
#: than"/"exactly N", or "N or more"/"N fewer"), read here for a static
#: continuous grant instead of a triggered ability's intervening *if*
#: clause. "Snow" (CR 205.4g's supertype, not a type or subtype) is not
#: read by this shape - no card in the pool needs it read as a static
#: keyword-grant qualifier, so it is left `None`, the honest unmatched
#: fallback, rather than guessed at.
_SELF_CONTROLS_COUNTED_KEYWORD_GRANT_RE = re.compile(
    r"^this (?:creature|permanent|token) (?:has|have) "
    r"(?P<keywords>[a-z]+(?: [a-z]+)?(?:(?:,\s*| and )[a-z]+(?: [a-z]+)?)*) as long as you "
    r"control "
    r"(?:(?P<comparison>at least|more than|fewer than|exactly) (?P<count>[a-z]+)"
    r"|(?P<suffix_count>[a-z]+) or (?P<direction>more|fewer)) "
    r"(?P<other>other )?(?P<qualifier>[a-zA-Z][a-zA-Z']*)\.?$",
    re.IGNORECASE,
)

#: `_SELF_CONTROLS_COUNTED_KEYWORD_GRANT_RE`'s own comparison vocabulary,
#: the identical mapping `machines/triggers.py::_SUBTYPE_COUNT_COMPARISONS`
#: already uses for the same four words, spelled as `ControlledCountRequirement.
#: comparison`'s short `Literal` names rather than as operators directly.
_COUNTED_KEYWORD_GRANT_COMPARISONS: dict[str, Literal["ge", "gt", "lt", "le", "eq"]] = {
    "at least": "ge",
    "more than": "gt",
    "fewer than": "lt",
    "exactly": "eq",
    "more": "ge",
    "fewer": "le",
}

#: "As long as you control an artifact creature or a Plan, Doctor Doom has
#: indestructible." (Doctor Doom, its name already "this creature"), "As long
#: as you control an artifact or enchantment, this creature has flying."
#: (Flutterfox) - the leading form of `_SELF_CONTROLS_KEYWORD_GRANT_RE`, with
#: "or" alternatives, each a card-type list and/or a subtype
#: (`_controlled_quality`). A colour or anything else unread fails closed.
_LEADING_SELF_CONTROLS_KEYWORD_GRANT_RE = re.compile(
    r"^as long as you control (?P<alternatives>an? [^,]+?), "
    r"this (?:creature|permanent|token) (?:has|have) "
    r"(?P<keywords>[a-z]+(?: [a-z]+)?(?:(?:,\s*| and )[a-z]+(?: [a-z]+)?)*)\.?$",
    re.IGNORECASE,
)


def _controlled_quality(phrase: str) -> ControlledQuality | None:
    """ "an artifact creature" / "a Plan" / "enchantment" -> the card types and
    subtype it names (CR 205.2a, 205.3), or `None` for any other word."""
    words = re.sub(r"^an? ", "", phrase.strip(), flags=re.IGNORECASE).split()
    if not words:
        return None
    card_types: list[Type] = []
    subtype: str | None = None
    color: Color | None = None
    for word in words:
        card_type = _card_type_word(word) if word == word.lower() else None
        if word == "permanent":
            continue
        if word in _COLOR_WORDS and color is None:
            color = _COLOR_WORDS[word]
        elif card_type is not None:
            card_types.append(card_type)
        elif word[:1].isupper() and subtype is None and canonical_subtype(word) is not None:
            subtype = canonical_subtype(word)
        else:
            return None
    return ControlledQuality(card_types=tuple(card_types), subtype=subtype, color=color)


#: "This creature gets +1/+0 as long as any player controls a black
#: permanent." (Knight of Grace; Knight of Malice's "a white permanent") - a
#: self pump (CR 613.4c) behind CR 611.3a's live board condition, asked of
#: every player's permanents ("any player"), the controller's ("you") or the
#: opponents' ("an opponent"), matched by computed colour and/or card type.
_SELF_PUMP_WHILE_CONTROLS_RE = re.compile(
    r"^this (?:creature|permanent) gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+) "
    r"as long as (?P<who>any player|you|an opponent) controls? an? "
    r"(?:(?P<color>white|blue|black|red|green) )?(?P<noun>[a-z]+)\.?$",
    re.IGNORECASE,
)

#: "This creature gets +1/+1 as long as you control a Mountain." (Wild Nacatl,
#: one such line per land type), "This creature gets +1/+2 as long as you
#: control a Forest." (Kird Ape) - a self pump (CR 613.4c) behind CR 611.3a's
#: live "you control a `<subtype>`" condition. Only a word the subtype
#: vocabulary knows reads; a card type or colour is `_SELF_PUMP_WHILE_CONTROLS_RE`'s.
_SELF_PUMP_WHILE_CONTROLS_SUBTYPE_RE = re.compile(
    r"^this (?:creature|permanent) gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+) "
    r"as long as you control an? (?P<subtype>[A-Za-z'-]+)\.?$",
    re.IGNORECASE,
)

#: The two turn-fact conditions this shape recognises, each already tracked by
#: `Game.record_turn_fact`/`turn_fact_holds` (`models/game.py`) for the
#: identical "Activate only if ..." restriction - reused here rather than
#: re-derived, since the fact vocabulary is the engine's own, not a per-card
#: invention. `"you"` reads `LayerContext.has_turn_fact` for the source's own
#: controller; `"opponent"` reads `has_turn_fact_for_opponent`.
_TURN_FACT_CONDITION_PHRASES: dict[str, tuple[str, str]] = {
    "you've scried or surveilled this turn": ("scried_or_surveilled", "you"),
    "you have scried or surveilled this turn": ("scried_or_surveilled", "you"),
    "an opponent was dealt noncombat damage this turn": ("dealt_noncombat_damage", "opponent"),
    "an opponent has been dealt noncombat damage this turn": (
        "dealt_noncombat_damage",
        "opponent",
    ),
    # CR 701.21a, recorded by `Game.sacrifice` (Goblin Blast-Runner).
    "you sacrificed a permanent this turn": ("sacrificed_permanent", "you"),
    # CR 119.3: life lost this turn, damage included (Essence Channeler's
    # "As long as you've lost life this turn, this creature has flying and
    # vigilance."), put on the context's ledger by `Game` off
    # `Player.life_lost_this_turn` (`LOST_LIFE_TURN_FACT`).
    "you've lost life this turn": ("lost_life", "you"),
    "you have lost life this turn": ("lost_life", "you"),
    "you lost life this turn": ("lost_life", "you"),
    "an opponent lost life this turn": ("lost_life", "opponent"),
    "an opponent has lost life this turn": ("lost_life", "opponent"),
    # CR 700.13, recorded by `machines/conditions/history.record_crime`
    # (Omenport Vigilante's "has double strike as long as you've committed a
    # crime this turn", Slickshot Vault-Buster's pump).
    "you've cast a noncreature spell this turn": ("cast_noncreature_spell", "you"),
    "you have cast a noncreature spell this turn": ("cast_noncreature_spell", "you"),
    "you've committed a crime this turn": ("committed_crime", "you"),
    "you have committed a crime this turn": ("committed_crime", "you"),
    "you committed a crime this turn": ("committed_crime", "you"),
}

#: The `turn_facts` key `Game` fills from `Player.life_lost_this_turn` for the
#: lost-life phrases above - derived, never recorded by `record_turn_fact`.
LOST_LIFE_TURN_FACT = "lost_life"

#: A permanent's own conditional type change: "[During your turn,] [as long as
#: `<condition>`,] `<this>` is a[n] [`<P/T>`] [`<Subtypes>`] `<types>` creature
#: [in addition to its other types | that's still a `<type>`] [and [it] has |
#: with `<keywords>`]." - Phoenix Fleet Airship ("you control eight or more
#: permanents named Phoenix Fleet Airship ... is an artifact creature"), Grond,
#: the Gatebreaker ("it's your turn and you control an Army"), Kaito, Bane of
#: Nightmares ("During your turn, as long as Kaito has one or more loyalty
#: counters on him, he's a 3/4 Ninja creature and has hexproof") and Idol of
#: False Gods ("... has eight or more +1/+1 counters on it, it's a 0/0
#: creature in addition to its other types and it has annihilator 2"). Every
#: self-reference is already "this permanent" (`self_normalized_effect_text`,
#: CR 201.5); "he's"/"she's"/"it's" is the same object. Types in layer 4 (CR
#: 613.1d), keywords in layer 6 (CR 613.1f), the P/T in layer 7b (CR 613.4b).
_CONDITIONAL_SELF_TYPE_CHANGE_RE = re.compile(
    r"^(?P<your_turn>during your turn, )?(?:as long as (?P<condition>[^,]+), )?"
    r"(?:this [a-z]+ is|(?:he|she|it)(?:'s| is)|they(?:'re| are)) an? "
    r"(?:(?P<power>\d+)/(?P<toughness>\d+) )?"
    r"(?P<subtypes>(?:(?-i:[A-Z][a-zA-Z'-]*) )*)"
    r"(?P<types>(?:[a-z]+ )*creature)"
    r"(?P<in_addition> in addition to its other types)?"
    r"(?: that'?s still an? (?P<still>[a-z]+))?"
    r"(?:(?:,? and (?:it |he |she |they )?(?:has|have)| with) (?P<keywords>[^.]+?))?"
    r"(?: that'?s still an? (?P<still_after>[a-z]+))?\.?$",
    re.IGNORECASE,
)
_ITS_YOUR_TURN_RE = re.compile(r"it(?:'s| is) your turn", re.IGNORECASE)
#: "this permanent has one or more loyalty counters on him" (Kaito), "this
#: artifact has eight or more +1/+1 counters on it" (Idol of False Gods).
_SELF_HAS_N_COUNTERS_RE = re.compile(
    rf"this [a-z]+ has (?P<count>{COUNT}) or more (?P<kind>[a-z0-9+/-]+) counters? "
    r"on (?:it|him|her|them)",
    re.IGNORECASE,
)
_YOU_CONTROL_N_NAMED_RE = re.compile(
    rf"you control (?P<count>{COUNT}) or more permanents named (?P<name>.+)",
    re.IGNORECASE,
)
_YOU_CONTROL_AN_RE = re.compile(r"you control an? (?P<word>[a-z'-]+)", re.IGNORECASE)


#: "This creature gets +2/+0 and has menace as long as you sacrificed a
#: permanent this turn." (Goblin Blast-Runner) - the trailing order of
#: `_TURN_FACT_GATED_SELF_RE`, with a pump (CR 613.4c) and optional keywords,
#: behind one of `_TURN_FACT_CONDITION_PHRASES`.
_TURN_FACT_GATED_SELF_PUMP_RE = re.compile(
    r"^this (?:creature|permanent|token) gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)"
    r"(?P<rest>(?: and has [^.]+?)?) as long as (?P<condition>[^,.]+?)\.?$",
    re.IGNORECASE,
)

#: "As long as you've scried or surveilled this turn, this creature can
#: attack as though it didn't have defender." (Surveillance Phantasm); "As
#: long as an opponent was dealt noncombat damage this turn, this creature has
#: flying and haste." (Whiplash Wordsmith) - one shape, two predicates: the
#: fixed "can attack as though it didn't have defender" text, or an ordinary
#: keyword list.
_TURN_FACT_GATED_SELF_RE = re.compile(
    r"^as long as (?P<condition>.+?), (?:this (?:creature|permanent|token)|(?P<it>it)) "
    r"(?:(?P<no_defender>can attack as though it didn'?t have defender)"
    r"|(?:has|have) (?P<keywords>[a-z]+(?: [a-z]+)?(?:(?:,\s*| and )[a-z]+(?: [a-z]+)?)*))\.?$",
    re.IGNORECASE,
)

#: A self pump/grant behind any condition `_self_static_gate` reads - the
#: general, condition-agnostic pair the narrower life/graveyard/turn-fact
#: shapes above are special cases of. Leading ("As long as an opponent has 10
#: or less life, this creature gets +2/+1 and has intimidate." - Guul Draz
#: Vampire; Nimana Skitter-Sneak) or trailing ("This creature has haste as long
#: as an opponent has 10 or less life." - Bloodghast; "This creature gets +3/+0
#: as long as an opponent has eight or more cards in their graveyard." -
#: Blackbloom Rogue; "This creature has double strike as long as you've
#: committed a crime this turn." - Omenport Vigilante). A condition the reader
#: does not know leaves the sentence unparsed (a notice), never a guess.
_GATED_SELF_LEADING_RE = re.compile(
    r"^as long as (?P<condition>[^,]+), this (?:creature|permanent|token) "
    r"(?:gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)(?P<rest>.*?)|(?P<grant_only>has .+?))\.?$",
    re.IGNORECASE,
)
_GATED_SELF_TRAILING_RE = re.compile(
    r"^this (?:creature|permanent|token) "
    r"(?:gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)(?P<rest>(?: and has [^.]+?)?)"
    r"|(?P<grant_only>has .+?))"
    r" as long as (?P<condition>[^,.]+?)\.?$",
    re.IGNORECASE,
)

#: "an opponent has eight or more cards in their graveyard" (Blackbloom Rogue,
#: Jace's Phantasm, Nimana Skitter-Sneak): some player other than the
#: source's controller holds at least N cards in their graveyard (CR 404.1).
_OPPONENT_GRAVEYARD_COUNT_RE = re.compile(
    rf"^an opponent has (?P<count>{COUNT}) or more cards? in their graveyard$", re.IGNORECASE
)

#: "an opponent has 10 or less life" (Bloodghast, Ruthless Cullblade, Guul
#: Draz Vampire) / "you have 30 or more life": a life-total comparison
#: (CR 119.1) against the controller or any one opponent.
_PLAYER_LIFE_COMPARISON_RE = re.compile(
    rf"^(?P<who>an opponent has|you have) (?P<count>{COUNT}) "
    r"or (?P<direction>more|less|fewer) life$",
    re.IGNORECASE,
)


#: "there are no cards in your library" (Living Conundrum): CR 401.1's zone,
#: counted for the source's controller (`LayerContext.library_size_of`).
_NO_CARDS_IN_YOUR_LIBRARY_RE = re.compile(r"^there are no cards in your library$", re.IGNORECASE)

#: "As long as `<condition>`, this creature has base power and toughness N/N
#: [and has `<keywords>`]." (Living Conundrum) - the gated twin of
#: `_BASE_PT_SET_RE`: a sublayer 7b set (CR 613.4b) plus layer 6 grants
#: (CR 613.1f), both on only while the `_self_static_gate` condition holds.
_GATED_SELF_BASE_PT_RE = re.compile(
    r"^as long as (?P<condition>[^,]+), this (?:creature|permanent) has base power and "
    r"toughness (?P<power>\d+)/(?P<toughness>\d+)(?P<rest>(?: and has [^.]+?)?)\.?$",
    re.IGNORECASE,
)

#: "two or more creatures died under your control this turn" (Gimli,
#: Mournful Avenger): CR 700.4's per-turn count for the source's controller,
#: `LayerContext.creatures_died_under_control`.
_CREATURES_DIED_UNDER_YOUR_CONTROL_RE = re.compile(
    rf"^(?P<count>{COUNT}) or more creatures died under your control this turn$", re.IGNORECASE
)


def _opponents_of(controller: str | None, players: Iterable[str]) -> list[str]:
    return [player for player in players if player != controller]


def _self_static_gate(
    condition: str,
) -> tuple[Callable[[CardState, LayerContext], bool], str] | None:
    """One "as long as `<condition>`" for a self static, as a build-time gate
    over `LayerContext` (CR 604.2, CR 611.3a: re-read on every board
    computation) and a short description, or `None` for a condition not
    read. "A and B" holds when both halves do (Blood Baron of Vizkopa)."""
    text = condition.strip().lower()
    fact = _TURN_FACT_CONDITION_PHRASES.get(text)
    if fact is not None:
        fact_name, subject = fact

        def turn_fact_gate(source: CardState, context: LayerContext) -> bool:
            if subject == "you":
                return context.has_turn_fact(fact_name, source.controller)
            return context.has_turn_fact_for_opponent(fact_name, source.controller)

        return turn_fact_gate, "(turn condition)"
    if match := _OPPONENT_GRAVEYARD_COUNT_RE.fullmatch(text):
        threshold = parse_count(match.group("count"), article=False)
        if threshold is None:
            return None

        def opponent_graveyard_gate(source: CardState, context: LayerContext) -> bool:
            return any(
                len(context.graveyard_of(player)) >= threshold
                for player in _opponents_of(source.controller, context.graveyard_by_controller)
            )

        return opponent_graveyard_gate, f"while an opponent has {threshold}+ graveyard cards"
    if match := _PLAYER_LIFE_COMPARISON_RE.fullmatch(text):
        threshold = parse_count(match.group("count"), article=False)
        if threshold is None:
            return None
        at_least = match.group("direction").lower() == "more"
        you = match.group("who").lower() == "you have"

        def holds(life: int | None) -> bool:
            return life is not None and (life >= threshold if at_least else life <= threshold)

        def life_gate(source: CardState, context: LayerContext) -> bool:
            if you:
                return holds(context.life_of(source.controller))
            return any(
                holds(context.life_of(player))
                for player in _opponents_of(source.controller, context.life_by_player)
            )

        return life_gate, "while the life total condition holds"
    if _NO_CARDS_IN_YOUR_LIBRARY_RE.fullmatch(text):

        def empty_library_gate(source: CardState, context: LayerContext) -> bool:
            return context.library_size_of(source.controller) == 0

        return empty_library_gate, "while its controller's library is empty"
    if match := _CREATURES_DIED_UNDER_YOUR_CONTROL_RE.fullmatch(text):
        died_threshold = parse_count(match.group("count"), article=False)
        if not died_threshold:
            return None

        def died_gate(source: CardState, context: LayerContext) -> bool:
            controller = source.controller
            died = context.creatures_died_under_control
            return controller is not None and died.get(controller, 0) >= died_threshold

        return died_gate, f"while {died_threshold}+ creatures died under your control this turn"
    if " and " in text:
        gates = [_self_static_gate(part) for part in text.split(" and ")]
        if all(gate is not None for gate in gates):
            resolved = [gate for gate in gates if gate is not None]

            def all_gate(source: CardState, context: LayerContext) -> bool:
                return all(gate(source, context) for gate, _ in resolved)

            return all_gate, "while its conditions hold"
    return None


#: "As long as this creature is monstrous, it has hexproof and
#: indestructible." (Fleecemane Lion) - CR 701.37b's own designation, read
#: directly off `CardState.monstrous` rather than through `LayerContext`:
#: unlike the turn-fact conditions above, this one already lives on the
#: object itself, so the condition callable below just reads `source.
#: monstrous` and needs no context lookup at all. CR 611.3a's live
#: reevaluation applies the same way it does to every static ability here -
#: `effects_for` reruns on every CR 613.5 computation, so the grant is on
#: exactly while the designation holds and switches off the instant CR
#: 701.37b's own "until it leaves the battlefield" clears it, with no stored
#: `Duration` needed.
_SELF_MONSTROUS_GATED_RE = re.compile(
    r"^as long as this (?:creature|permanent) is monstrous, "
    r"it (?:has|have) (?P<keywords>[a-z]+(?: [a-z]+)?(?:(?:,\s*| and )[a-z]+(?: [a-z]+)?)*)\.?$",
    re.IGNORECASE,
)

#: "As long as this Spacecraft isn't a creature, it has hexproof." (Romulan
#: Bird-of-Prey's Cloaking Device) - the ability word, if still on the line, is
#: reminder-free flavour (CR 207.2c). The gate asks whether the source is a
#: creature right now: a printed creature, or a Spacecraft whose charge counters
#: have reached its station box (CR 721.2b, `station_creature_threshold`), the
#: layer 4 addition `_station_symbol_effects` builds. Type changes from other
#: sources are not seen: this gate is built before layer 4 has been applied.
_SELF_NOT_A_CREATURE_GATED_RE = re.compile(
    r"^(?:[^.\u2014]+\u2014\s*)?as long as this [a-z]+ isn'?t a creature, "
    r"it (?:has|have) (?P<keywords>[a-z]+(?: [a-z]+)?(?:(?:,\s*| and )[a-z]+(?: [a-z]+)?)*)\.?$",
    re.IGNORECASE,
)


def _source_is_not_a_creature(source: CardState, context: LayerContext) -> bool:
    if Type.CREATURE in source.printed_types:
        return False
    creature_at = station_creature_threshold(source.card, source.oracle_text)
    return creature_at is None or source.counter_count("charge") < creature_at


#: "This creature has hexproof as long as it's untapped." (Illusion Spinners)
#: - CR 110.5's tapped/untapped status, read straight off `CardState.tapped`
#: the same way `_SELF_MONSTROUS_GATED_RE`'s sibling above reads `source.
#: monstrous` directly (neither is a characteristic `LayerContext` snapshots
#: ahead of time): subject-first order, unlike every "as long as `<condition>`,
#: this creature has ..." shape elsewhere in this module, since that is how
#: this template is actually printed.
_SELF_KEYWORD_WHILE_TAP_STATUS_RE = re.compile(
    r"^this (?:creature|permanent) (?:has|have) "
    r"(?P<keywords>[a-z]+(?: [a-z]+)?(?:(?:,\s*| and )[a-z]+(?: [a-z]+)?)*) as long as it'?s "
    r"(?P<status>untapped|tapped)\.?$",
    re.IGNORECASE,
)

#: "As long as you attacked with three or more Merfolk this turn, Merfolk you
#: control get +1/+0." (Deepway Navigator) - a group pump gated on
#: `Game.declare_attackers`' own per-turn, per-subtype attack count
#: (`models.game.attacked_with_type_facts`'s counting twin, `LayerContext.
#: turn_count`), the identical count-not-just-boolean reasoning `_CONDITION_
#: ATTACKED_WITH...`-style conditions elsewhere in this codebase already
#: apply to "did you" facts. The backreference to the same captured subtype
#: word on both sides is deliberate the same way `_SELF_PUMP_PER_CONTROLLED_
#: AND_GRAVEYARD_RE`'s is: real Oracle text never gates a group's own pump on
#: a *different* subtype's attack count.
_ATTACKED_WITH_N_TYPE_GROUP_PUMP_RE = re.compile(
    rf"^(?i:as long as you attacked with) (?P<count>{COUNT}) (?i:or more) "
    r"(?P<subtype>[A-Z][a-z]*) (?i:this turn,) (?P=subtype) (?i:you control get) "
    r"(?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)\.?$"
)


def _attacked_with_n_type_group_pump_builder(
    threshold: int, subtype: str, power: int, toughness: int, *, line: str
) -> EffectBuilder:
    fact = f"attacked_with_subtype:{subtype.lower()}"

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        if context.turn_count(fact, source.controller) < threshold:
            return []
        return [
            ContinuousEffect(
                description=(
                    f"{source.name}: {subtype}s you control get {power:+d}/{toughness:+d} "
                    f"(attacked with {threshold}+ {subtype}s this turn)"
                ),
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.MODIFY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=CreaturesControlledByWithSubtype(
                    username=source.controller, subtypes=(subtype.lower(),)
                ),
                modification=modify_power_toughness(power, toughness),
            )
        ]

    return builder


#: "As long as another creature entered the battlefield under your control
#: this turn, this creature gets +2/+0." (Bristlebane Outrider) - "another"
#: is CR 611.3a's per-object exclusion: the plain "did a creature enter"
#: `_TURN_FACT_CONDITION_PHRASES` dict answers is not enough on its own,
#: because it stays true even on the one turn Bristlebane Outrider itself is
#: the *only* creature that entered - see `LayerContext.entered_this_turn_
#: ids`'s own docstring for the exact test this builds.
_ANOTHER_CREATURE_ENTERED_THIS_TURN_SELF_PUMP_RE = re.compile(
    r"^as long as another creature entered the battlefield under your control "
    r"this turn, this (?:creature|permanent) gets "
    r"(?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)\.?$",
    re.IGNORECASE,
)


def _self_pump_while_untapped_condition(status: str) -> Callable[[CardState, LayerContext], bool]:
    wants_tapped = status.lower() == "tapped"
    return lambda source, _context: source.tapped == wants_tapped


def _another_creature_entered_this_turn_holds(source: CardState, context: LayerContext) -> bool:
    total = context.turn_count("entered_type:creature", source.controller)
    if total >= 2:
        return True
    return total >= 1 and source.id not in context.entered_this_turn_ids


def _self_pump_gated_by_context_builder(
    condition: Callable[[CardState, LayerContext], bool],
    power: int,
    toughness: int,
    *,
    line: str,
    description: str,
) -> EffectBuilder:
    """The sublayer 7c (CR 613.4c) twin of `_context_gated_self_static_
    builder`: a self pump gated by something `LayerContext` carries rather
    than the board itself, rebuilt (and switched off) on every CR 613.5
    computation the identical way that keyword-only sibling already is."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        if not condition(source, context):
            return []
        return [
            ContinuousEffect(
                description=f"{source.name}: {power:+d}/{toughness:+d} {description}",
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.MODIFY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=modify_power_toughness(power, toughness),
            )
        ]

    return builder


#: "Ruric Thar has hexproof as long as they haven't dealt combat damage yet."
#: - the card's own name is already rewritten to "this permanent" by
#: `self_normalized_effect_text` before this is reached, and "they" is this
#: set's pronoun for a single permanent. A per-object "this turn" fact
#: (`LayerContext.combat_damage_dealt_this_turn`), not a per-player one, so it
#: is its own shape rather than folding into `_TURN_FACT_GATED_SELF_RE`.
_SELF_HASNT_DEALT_COMBAT_DAMAGE_RE = re.compile(
    r"^this (?:creature|permanent|token) (?:has|have) "
    r"(?P<keywords>[a-z]+(?: [a-z]+)?(?:(?:,\s*| and )[a-z]+(?: [a-z]+)?)*) as long as "
    r"(?:it|they|he|she) haven'?t dealt combat damage(?: this turn)? yet\.?$",
    re.IGNORECASE,
)

#: "Each creature you control has vigilance if it's white, hexproof if it's
#: blue, lifelink if it's black, first strike if it's red, and trample if it's
#: green." (Scion of Draco, confirmed with `resolve_cards`) - one layer 6 grant
#: (CR 613.1f) per clause, each with its own per-object colour condition, which
#: is a `Selector` question and not a `Duration` one. Colour is judged on the
#: computed board, so layer 5 (CR 613.1e) has already run when layer 6 asks.
_PER_COLOR_KEYWORD_GRANT_RE = re.compile(
    r"^each creature you control has (?P<clauses>.+ if it's .+?)\.?$",
    re.IGNORECASE,
)

_ONE_COLOR_KEYWORD_CLAUSE_RE = re.compile(
    r"^(?P<keyword>[a-z]+(?: [a-z]+)?) if it's (?P<color>white|blue|black|red|green)$",
    re.IGNORECASE,
)


#: "Permanents you control with counters on them have ward {1}." (Innkeeper's
#: Talent's level-2 chapter). CR 702.21a: "Ward is a triggered ability. Ward
#: [cost] means 'Whenever this permanent becomes the target of a spell or
#: ability an opponent controls, counter that spell or ability unless that
#: player pays [cost]'" - so this is an ability-adding effect in layer 6
#: (CR 613.1f) like any other grant, and the cost travels in the granted text.
#:
#: Ward has no redundancy clause of its own - compare CR 702.3c for defender or
#: CR 702.18b for shroud, both of which say multiple instances are redundant -
#: so two of these grant two abilities (CR 113.2c: "An object may have multiple
#: abilities"), which is why this one shape grants through
#: `grant_ability_instance` rather than the deduplicating `grant_ability`.
_PERMANENTS_WITH_COUNTERS_WARD_RE = re.compile(
    r"^permanents you control with counters on them have ward (?P<cost>\{[^}]+\})\.?$",
    re.IGNORECASE,
)


#: Reminder text, anywhere in a line (CR 207.2a: "Reminder text ... appears in
#: italics within parentheses" and "has no game function"). Stripped only for
#: the purpose of matching a parsed sentence back to the line it came from.
_REMINDER_TEXT_RE = re.compile(r"\s*\([^)]*\)")


def _source_line_for(source: CardState, sentence: str) -> str:
    """The permanent's own printed oracle *line* that `sentence` was parsed
    out of, or `sentence` unchanged if no line matches.

    `ContinuousEffect.source_ability` is matched against
    `Characteristics.abilities` - which is the card's lines verbatim - every
    time `_still_exists` asks CR 613.6's question ("an effect that has already
    started applying keeps applying even once the ability generating it is
    gone"). A sentence that reached the parser through
    `layer_readable_sentences` may have had its reminder text (CR 207.2a), its
    ability word (CR 207.2c) or its own printed name (rewritten to "this
    permanent") taken off it on the way, and none of those forms is what layer
    6 removal will be matching on. Territorial Kavu is the card that makes this
    visible: every one of the three happens to its *domain* line at once, and
    without this the effect it generates would look, to `_still_exists`, like
    an effect whose ability had already been removed.
    """
    for raw in (source.oracle_text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line == sentence:
            return line
        source_card = getattr(source, "card", None)
        legendary = source_card is not None and Supertype.LEGENDARY in source_card.supertypes
        normalized = _strip_ability_word(
            self_normalized_effect_text(
                source.name, _REMINDER_TEXT_RE.sub("", line).strip(), legendary=legendary
            )
        )
        if normalized == sentence or normalized.startswith(sentence):
            return line
        # A line holding more than one top-level sentence (CR 608.2c's one
        # instruction, printed as several) - Elenda, Saint of Dusk's own two-
        # sentence static line, "As long as ... menace. Elenda gets an
        # additional +5/+5 ...". A sentence that is not the *first* one on
        # the line is never a prefix of the line's own normalized text, so
        # `startswith` above never matches it - split the line the identical
        # top-level way `layer_readable_sentences` itself already split it
        # into sentences, and match against each one instead of only the
        # whole line.
        if sentence in _split_top_level_sentences(normalized):
            return line
    return sentence


def _subtype_word(word: str) -> str | None:
    """ "Dragons" -> "Dragon" (CR 205.3m's plural), or `None` if the word names
    one of CR 300.1's card types instead - "Artifacts you control are ..." is
    the board-wide *type* shape's sentence, never a subtype anthem's.
    """
    singular = word[:-1] if word.lower().endswith("s") else word
    if _card_type_word(singular) is not None:
        return None
    return singular.capitalize()


def _subtype_list_words(raw: str) -> list[str] | None:
    """ "Wolves and Werewolves" -> ["Wolf", "Werewolf"] (CR 205.3m), or `None`
    if any item is not a printed subtype's plural.

    Each item goes through `data/subtypes.canonical_subtype`, which reads a
    printed plural back to the one subtype it can only be ("Wolves" is "Wolf",
    "Elves" is "Elf", "Merfolk" is itself). A word it cannot place - a card
    type ("Creatures", "Artifacts": a different sentence entirely) or anything
    else - fails the whole list closed rather than granting a narrower group
    than the card prints.
    """
    words = [part.strip() for part in re.split(r",\s*(?:and\s+|or\s+)?|\s+and\s+|\s+or\s+", raw)]
    subtypes: list[str] = []
    for word in words:
        if not word or _card_type_word(word) is not None:
            return None
        subtype = canonical_subtype(word)
        if subtype is None:
            return None
        subtypes.append(subtype.capitalize())
    return subtypes or None


def _filtered_anthem_builder(
    subtypes: list[str],
    power: int,
    toughness: int,
    keywords: list[str],
    *,
    other: bool,
    line: str,
) -> EffectBuilder:
    """An anthem over a filtered subset of the team - Stormscale Scion's "Other
    Dragons you control get +1/+1", Kaheera's five-subtype list with a keyword
    riding along.

    Sublayer 7c for the pump (CR 613.4c: effects that "modify power and/or
    toughness (but don't set ...)") and layer 6 for each keyword (CR 613.1f),
    one ability applying in more than one layer (CR 613.6). A static ability's
    effect (CR 611.3), so it is timestamped off the source permanent
    (CR 613.7a), its selector stays live rather than fixed at resolution
    (CR 611.3a: "isn't 'locked in'; it applies at any given moment to whatever
    its text indicates"), and `source_ability` is the printed sentence so layer
    6 removal has something to match on.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        selector = creatures_controlled_by_with_subtype(
            source.controller, subtypes, other_than=source.id if other else None
        )
        subject = f"{'other ' if other else ''}{'/'.join(subtypes)}s you control"
        effects: list[ContinuousEffect] = []
        if power != 0 or toughness != 0:
            effects.append(
                ContinuousEffect(
                    description=f"{source.name}: {subject} get {power:+d}/{toughness:+d}",
                    layer=Layer.POWER_TOUGHNESS,
                    sublayer=Sublayer.MODIFY,
                    timestamp=timestamp,
                    source_id=source.id,
                    source_ability=_source_line_for(source, line),
                    selector=selector,
                    modification=modify_power_toughness(power, toughness),
                )
            )
        effects.extend(
            ContinuousEffect(
                description=f"{source.name}: {subject} have {keyword}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=selector,
                modification=grant_keyword(keyword),
            )
            for keyword in keywords
        )
        return effects

    return builder


def _basic_land_type_count_cda_builder(line: str) -> EffectBuilder:
    """`_BASIC_LAND_TYPE_COUNT_CDA_RE`'s shape - Territorial Kavu's *domain*
    characteristic-defining ability.

    Sublayer 7a (CR 613.4a: "Effects from characteristic-defining abilities
    that define power and/or toughness are applied"), and `define_power_
    toughness` *sets* both halves rather than adding to them, since a CDA
    defines the value (CR 604.3). The printed box is `*`, which
    `printed_characteristics` reads as no value at all until this runs
    (CR 208.2a), and CR 208.5 covers the gap if layer 6 ever strips the ability.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=f"{source.name}: P/T equal to its controller's domain",
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.CHARACTERISTIC_DEFINING,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                characteristic_defining=True,
                selector=_only(source.id),
                modification=define_power_toughness(
                    count_basic_land_types_among_lands_controlled_by(source.controller)
                ),
            )
        ]

    return builder


#: "This creature's/permanent's/token's power and toughness are each equal
#: to your life total." - Angelic Enforcer's own CDA (Enduring Angel's back
#: face, its own printed name already rewritten to "this creature" by
#: `self_normalized_effect_text`). CR 604.3a/604.3: a characteristic-
#: defining ability that "defines an object's ... power[/toughness]" and "is
#: printed on the card it affects", in sublayer 7a (CR 613.4a), like every
#: other CDA in this file.
_LIFE_TOTAL_POWER_TOUGHNESS_CDA_RE = re.compile(
    r"^this (?:creature|permanent|token)'s power and toughness are each equal to "
    r"your life total\.?$",
    re.IGNORECASE,
)


def _life_total_power_toughness_cda_builder(line: str) -> EffectBuilder:
    """`_LIFE_TOTAL_POWER_TOUGHNESS_CDA_RE`'s shape.

    `context.life_by_player` (CR 119.1) is read at build time, not applied
    time - the identical convention `_boneyard_wurm`'s own graveyard count
    already uses through `FixedCount` - and the whole board is recomputed on
    every `computed_board()` call (CR 613.5), so this tracks the life total
    live: it grows and shrinks with it rather than freezing at whatever it
    was when the permanent entered.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        life = context.life_by_player.get(source.controller, 0)
        return [
            ContinuousEffect(
                description=f"{source.name}: {life}/{life} from its controller's life total",
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.CHARACTERISTIC_DEFINING,
                characteristic_defining=True,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=define_power_toughness(FixedCount(value=life), 0, 0),
            )
        ]

    return builder


#: "Equipped creature has base power and toughness X/X, where X is your life
#: total." (Aettir and Priwen) - a sublayer 7b set (CR 613.4b) on the
#: attached creature, X the source's controller's life total ("your", CR
#: 109.5), read off `context.life_by_player` on every computation the way
#: `_life_total_power_toughness_cda_builder` reads it.
_ATTACHED_BASE_PT_LIFE_TOTAL_RE = re.compile(
    r"^(?P<attachment>equipped|enchanted) creature has base power and toughness "
    r"X/X, where X is your life total\.?$",
    re.IGNORECASE,
)


def _attached_base_pt_life_total_builder(subject: str, *, line: str) -> EffectBuilder:
    """`_ATTACHED_BASE_PT_LIFE_TOTAL_RE`'s shape."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        attached = source.attached_to
        if attached is None:
            return []
        life = context.life_by_player.get(source.controller, 0)
        return [
            ContinuousEffect(
                description=(
                    f"{source.name}: {subject} creature has base power and toughness "
                    f"{life}/{life} from its controller's life total"
                ),
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.SET,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(attached),
                modification=set_power_toughness(life, life),
            )
        ]

    return builder


def _basic_land_type_count_power_only_cda_builder(line: str) -> EffectBuilder:
    """`_BASIC_LAND_TYPE_COUNT_POWER_ONLY_CDA_RE`'s shape - Fblthp, Knows the
    Way's and Nishoba Brawler's power-only *domain* characteristic-defining
    ability.

    Still sublayer 7a (CR 613.4a), still `characteristic_defining=True`, but
    `define_power` rather than `define_power_toughness`: the printed
    toughness box is an ordinary number (CR 208.1), not a `*`, so nothing here
    should ever touch it (CR 208.2a names power alone).
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=f"{source.name}: power equal to its controller's domain",
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.CHARACTERISTIC_DEFINING,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                characteristic_defining=True,
                selector=_only(source.id),
                modification=define_power(
                    count_basic_land_types_among_lands_controlled_by(source.controller)
                ),
            )
        ]

    return builder


#: "This creature's/permanent's/token's power and toughness are each equal
#: to the number of `<type>` you control." - a real, heavily templated
#: "lands matter" archetype (Molimo, Maro-Sorcerer; Old Man Willow; Titania,
#: Gaea Incarnate; Ulvenwald Hydra; Cultivator Colossus; Ashaya, Soul of the
#: Wild - a card search on the exact sentence turns up over a dozen real
#: printings) as well as Wrenn and Seven's own -3 token, which grants the
#: identical sentence in quotes rather than printing it directly - CR 111.3
#: puts the quoted text verbatim onto `TokenDefinition.rules_text`, read by
#: this module's ordinary static-ability sweep the same as a printed card's
#: oracle text (see `_self_pump_per_controlled_permanent_builder`'s own
#: docstring, built for the Urza's Saga Construct token the same way).
#:
#: `<type>` is any of CR 205.2a's fifteen card types, not only "lands" -
#: `_card_type_word` reads whichever one is printed, the same singularisation
#: `_BASIC_LAND_TYPE_COUNT_CDA_RE`'s own domain sibling and `machines/
#: effects.py::count_expression` already use. A subtype ("Zombies you
#: control") is not read here: no real printing in this shape needs one, and
#: guessing at the vocabulary check `count_expression`'s own subtype branch
#: uses would be new, unverified scope.
#: "This Vehicle's power is equal to the number of lands you control."
#: (Lumbering Worldwagon) is the same CDA on a Vehicle's own self-reference; it
#: only does anything while the Vehicle is a creature (CR 208.3a, CR 301.7a).
_QUALIFIER_COUNT_CDA_RE = re.compile(
    r"^this (?:creature|permanent|token|vehicle)'s "
    r"(?P<stats>power and toughness are each|power is) "
    r"equal to the number of (?P<qualifier>[a-z]+) you control\.?$",
    re.IGNORECASE,
)

#: "`<Name>`'s power is equal to the number of colors among permanents you
#: control." (ecl-T1's Squawkroaster, ability word Vivid - CR 207.2c gives it
#: no rules meaning of its own, so its own name already rewritten to "this
#: creature" by `self_normalized_effect_text` before this is tried) - CR
#: 105.1's colors among a group of the controller's own permanents, rather
#: than `_QUALIFIER_COUNT_CDA_RE`'s own count of the permanents themselves.
#: `_colors_among_count_factory` (built for `_SELF_PUMP_PER_COLOR_AMONG_RE`'s
#: sublayer 7c pump, Sisay/Earthen Ally) is the identical qualifier reader,
#: reused here for sublayer 7a's CDA instead.
_COLOR_COUNT_CDA_RE = re.compile(
    r"^this (?:creature|permanent|token)'s (?P<stats>power and toughness are each|power is) "
    r"equal to the number of colou?rs among (?P<other>other )?"
    r"(?P<qualifier>[a-z]+(?: [a-z]+)?) you control\.?$",
    re.IGNORECASE,
)


def _qualifier_count_cda_builder(
    line: str, qualifier: str, count: ControlledCountFactory, *, power_only: bool = False
) -> EffectBuilder:
    """`_QUALIFIER_COUNT_CDA_RE`'s shape - CR 604.3a's characteristic-
    defining ability, sublayer 7a (CR 613.4a), the same "set, not add" shape
    `_basic_land_type_count_cda_builder` right above already is. `qualifier`
    is a card type (Crusader of Odric's "creatures") or a subtype (Eluge, the
    Shoreless Sea's "Islands", Dungrove Elder's "Forests"), counted live off
    the board, so a land that became an Island in layer 4 counts in 7a.

    `power_only` is CR 208.2a's other wording, "[This creature's] power is
    equal to ..." (Esgaroth Garrison, Snow Villiers, Adeline): only the power
    box is a `*`, the printed toughness is never touched (`define_power`).
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=(
                    f"{source.name}: {'power' if power_only else 'P/T'} equal to the number "
                    f"of {qualifier} its controller controls"
                ),
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.CHARACTERISTIC_DEFINING,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                characteristic_defining=True,
                selector=_only(source.id),
                modification=(
                    define_power(count(source.controller))
                    if power_only
                    else define_power_toughness(count(source.controller))
                ),
            )
        ]

    return builder


#: "This permanent's power and toughness are each equal to twice the number
#: of instant and sorcery cards in your graveyard." (Melek, Reforged
#: Researcher) - a CR 604.3a characteristic-defining ability counting card
#: types in the controller's own graveyard (a card with any of the named types
#: counts once), optionally doubled ("twice", CR 107.1's plain arithmetic).
_GRAVEYARD_CARD_COUNT_CDA_RE = re.compile(
    r"^this (?:creature|permanent|token)'s power and toughness are each equal to "
    r"(?P<twice>twice )?the number of "
    r"(?P<types>[a-z]+(?:(?:,\s*| and | or | and/or )[a-z]+)*) cards in your graveyard\.?$",
    re.IGNORECASE,
)


def _graveyard_card_count_cda_builder(
    line: str, card_types: tuple[Type, ...], multiplier: int
) -> EffectBuilder:
    """`_GRAVEYARD_CARD_COUNT_CDA_RE`'s shape. The graveyard is not on the
    board the layer engine threads through, so the count is read off
    `context.graveyard_of` when the effect is built - which `effects_for` does
    on every CR 613.5 computation, the same live-recompute a `FixedCount`
    already gives Tarmogoyf."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        counted = multiplier * sum(
            1
            for card in context.graveyard_of(source.controller)
            if any(card_type in card.types for card_type in card_types)
        )
        return [
            ContinuousEffect(
                description=f"{source.name}: {counted}/{counted} from cards in your graveyard",
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.CHARACTERISTIC_DEFINING,
                characteristic_defining=True,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=define_power_toughness(FixedCount(value=counted)),
            )
        ]

    return builder


# ---------------------------------------------------------------------------
# The general "<this>'s power/toughness is equal to <count>" characteristic-
# defining ability (CR 604.3, CR 604.3a, CR 613.4a)
# ---------------------------------------------------------------------------

#: "`<Name>`'s power is equal to X.", "... toughness is equal to X.", "...
#: power is equal to X and its toughness is equal to Y/that number plus N." and
#: "... power and toughness are each equal to X." - CR 208.2a's two printed
#: wordings of a CDA that sets power and/or toughness, the subject's own name
#: already rewritten to "this creature/permanent/token/vehicle" by
#: `self_normalized_effect_text`. The `X` phrase is `_cda_value`'s business.
_CDA_SENTENCE_RE = re.compile(
    r"^this (?:creature|permanent|token|vehicle)'s "
    r"(?:(?P<each>power and toughness are each)|(?P<stat>power|toughness) is) equal to "
    r"(?P<first>.+?)"
    r"(?: and its (?P<second_stat>toughness|power) is equal to (?P<second>.+?))?\.?$",
    re.IGNORECASE,
)

#: A count of the ways a CDA value is built: given the CDA's source and the
#: transient layer context, the `Count` its modification will ask.
CdaCountFactory = Callable[[CardState, "LayerContext"], "Count"]

_CDA_OFFSET_PREFIX_RE = re.compile(r"^(?P<n>\d+) plus (?P<rest>.+)$")
_CDA_OFFSET_SUFFIX_RE = re.compile(r"^(?P<rest>.+?) (?P<op>plus|minus) (?P<n>\d+)$")
_CDA_GRAVEYARD_SCOPE = r"(?P<where>your graveyard|all graveyards|your opponents' graveyards)"
_CDA_BOARD_SCOPE = r"(?P<who>you control|your opponents control|on the battlefield)"

_CDA_HAND_RE = re.compile(r"^the number of cards in your hand$")
_CDA_HALF_OPPONENT_LIFE_RE = re.compile(
    r"^half the highest life total among your opponents, rounded (?P<direction>up|down)$"
)
_CDA_LIFE_LEAD_RE = re.compile(
    r"^your life total minus the life total of an opponent with the most life$"
)
_CDA_SNOW_COUNT_RE = re.compile(rf"^the number of snow permanents {_CDA_BOARD_SCOPE}$")

_CDA_DEVOTION_RE = re.compile(r"^your devotion to (?P<colors>[a-z, ]+?)$")
_CDA_PARTY_RE = re.compile(r"^the number of creatures in your party$")
_CDA_DRAWN_RE = re.compile(r"^the number of cards you've drawn this turn$")
_CDA_CARD_TYPES_AMONG_RE = re.compile(
    rf"^the number of card types among cards in {_CDA_GRAVEYARD_SCOPE}$"
)
_CDA_OWN_IN_EXILE_RE = re.compile(
    r"^the (?P<total>total )?number of (?:(?P<quality>[a-z ,/-]+?) )?cards you own in exile"
    r"(?P<and_graveyard> and in your graveyard)?$"
)
_CDA_CARDS_IN_GRAVEYARD_RE = re.compile(
    rf"^the number of (?:(?P<quality>[a-z ,/-]+?) )?cards in {_CDA_GRAVEYARD_SCOPE}$"
)
#: "the number of cards exiled with it" (Unlicensed Hearse) - the object's
#: linked pile (CR 607.2a).
_CDA_EXILED_WITH_RE = re.compile(r"^the number of cards exiled with (?:it|this \w+)$")
_CDA_GREATEST_GRAVEYARD_RE = re.compile(
    rf"^the greatest mana value among cards in {_CDA_GRAVEYARD_SCOPE}$"
)
_CDA_GREATEST_BOARD_RE = re.compile(
    rf"^the greatest (?P<measure>mana value|power|toughness) among (?P<quality>[a-z ,/-]+?) "
    rf"{_CDA_BOARD_SCOPE}$"
)
_CDA_COUNTERS_RE = re.compile(
    rf"^the number of (?P<counter>[+\-0-9x]+/[+\-0-9x]+|[a-z]+) counters on "
    rf"(?P<quality>[a-z ,/-]+?) {_CDA_BOARD_SCOPE}$"
)
_CDA_BOARD_COUNT_RE = re.compile(rf"^the number of (?P<quality>[a-z ,/-]+?) {_CDA_BOARD_SCOPE}$")
#: "the number of permanents you control that are Spirits and/or
#: enchantments" (Katilda, Dawnhart Martyr and its Aura back face) - the same
#: board count with the quality after "that are" instead of before the
#: scope; an and/or list is one disjunction (CR 205.2b), so a Spirit
#: enchantment counts once.
_CDA_PERMANENTS_THAT_ARE_RE = re.compile(
    rf"^the number of permanents {_CDA_BOARD_SCOPE} that are (?P<quality>[a-z ,/-]+?)$"
)
_CDA_CRAFT_POWER_RE = re.compile(
    r"^the total power of the exiled cards used to craft (?:it|this (?:creature|permanent))$"
)
_CDA_DOMAIN_RE = re.compile(r"^the number of basic land types among lands you control$")
#: "the number of differently named lands you control" - Captain Pike,
#: Fullness of Time and The Traveler (the *strange new worlds* count).
_CDA_DIFFERENTLY_NAMED_RE = re.compile(
    r"^the number of differently named (?P<qualifier>[a-z]+) you control$"
)
_CDA_SPLIT_RE = re.compile(r",\s*(?:and/or |and |or )?|\s+and/or\s+|\s+and\s+|\s+or\s+")

_PERMANENT_CARD_TYPE_SET = frozenset(
    {Type.ARTIFACT, Type.BATTLE, Type.CREATURE, Type.ENCHANTMENT, Type.LAND, Type.PLANESWALKER}
)


class _CdaQuality(NamedTuple):
    """A "<quality> cards/permanents" noun phrase, read once: `types_any` and
    `subtypes_any` are one disjunction (CR 205.2b), `types_none` its negations
    ("noncreature, nonland"), `nonbasic`/`colorless` the two further narrowing
    words the CDAs print."""

    types_any: tuple[Type, ...]
    types_none: tuple[Type, ...]
    subtypes_any: tuple[str, ...]
    nonbasic: bool
    colorless: bool


@functools.lru_cache(maxsize=512)
def _cda_quality(phrase: str) -> _CdaQuality | None:
    """`phrase` ("instant and sorcery", "noncreature, nonland", "nonbasic
    land", "artifacts and/or enchantments", "Knights", "permanent") as a
    `_CdaQuality`, or `None` for a word it cannot place - the caller then
    fails closed rather than counting too much."""
    types_any: list[Type] = []
    types_none: list[Type] = []
    subtypes_any: list[str] = []
    nonbasic = colorless = False
    for word in _CDA_SPLIT_RE.split(phrase.strip()):
        # "nonbasic land" / "colorless creature" are one token to the splitter:
        # an adjective run ahead of its noun.
        for part in word.split():
            if part == "nonbasic":
                nonbasic = True
            elif part == "colorless":
                colorless = True
            elif part.startswith("non") and (card_type := _card_type_word(part[3:])) is not None:
                types_none.append(card_type)
            elif part in {"permanent", "permanents"}:
                types_any.extend(sorted(_PERMANENT_CARD_TYPE_SET, key=lambda t: t.value))
            elif (card_type := _card_type_word(part)) is not None:
                types_any.append(card_type)
            elif (subtype := _singular_subtype_word(part)) is not None:
                subtypes_any.append(subtype)
            else:
                return None
    return _CdaQuality(
        tuple(dict.fromkeys(types_any)),
        tuple(dict.fromkeys(types_none)),
        tuple(dict.fromkeys(subtypes_any)),
        nonbasic,
        colorless,
    )


def _cda_card_matches(quality: _CdaQuality, card: CardState) -> bool:
    """Whether a card in a graveyard/exile pile satisfies `quality` (CR 205.2b:
    an object with several card types satisfies any criterion naming one)."""
    if quality.types_any or quality.subtypes_any:
        by_type = any(card_type in card.types for card_type in quality.types_any)
        by_subtype = any(word.lower() in quality.subtypes_any for word in card.subtypes)
        if not (by_type or by_subtype):
            return False
    if any(card_type in card.types for card_type in quality.types_none):
        return False
    if quality.nonbasic and Supertype.BASIC in card.supertypes:
        return False
    return not (quality.colorless and card.colors)


def _cda_pile(where: str, source: CardState, context: LayerContext) -> tuple[CardState, ...]:
    """The graveyard(s) a CDA phrase names, for `source`'s controller."""
    if where == "all graveyards":
        return context.graveyards
    if where == "your opponents' graveyards":
        return context.opponents_graveyard_of(source.controller)
    return context.graveyard_of(source.controller)


def _cda_owned_exile(source: CardState, context: LayerContext) -> tuple[CardState, ...]:
    """Every card in exile `source`'s controller owns (CR 108.3)."""
    return tuple(card for card in context.exile if (card.owner or None) == source.controller)


def _cda_board_count(
    quality: _CdaQuality,
    who: str,
    measure: str,
    counter: str | None = None,
    supertype: Supertype | None = None,
) -> CdaCountFactory:
    scope = {"you control": "you", "your opponents control": "opponents"}.get(who, "any")
    count = CountBoardWhere(
        scope=scope,
        types_any=quality.types_any,
        types_none=quality.types_none,
        subtypes_any=quality.subtypes_any,
        nonbasic=quality.nonbasic,
        colorless=quality.colorless,
        measure=measure,
        counter=counter,
        supertype=supertype,
    )
    return lambda source, context: count


@functools.lru_cache(maxsize=1024)
def _cda_base_count(phrase: str) -> CdaCountFactory | None:
    """One count phrase ("the number of instant and sorcery cards in your
    graveyard", "your devotion to red", "the greatest mana value among
    artifacts you control", ...) as the factory of its `Count`, or `None` for
    wording it does not read.

    Counts of cards in a pile off the battlefield (a graveyard, exile) are
    read when the effect is built into a `FixedCount` - the layer engine never
    sees those zones, and the board is rebuilt on every CR 613.5 computation,
    so the value tracks the pile live. Counts of permanents are `Count`s over
    the board as it stands in sublayer 7a, so a land that became an Island in
    layer 4 counts (CR 613.4a).
    """
    if _CDA_PARTY_RE.fullmatch(phrase):
        return lambda source, context: CountParty()
    if " in " in phrase and (zone_count := static_zone_count(phrase)) is not None:
        # EP-02 R2 T2: cards in a hand / graveyard, singular or plural.
        return zone_count
    if _CDA_EXILED_WITH_RE.fullmatch(phrase):
        return lambda source, context: FixedCount(value=len(context.cards_exiled_with(source)))
    if _CDA_HAND_RE.fullmatch(phrase):
        # CR 402.1: the hand is where a player holds cards; it is a zone the
        # layer engine never sees, so the size comes through the context.
        return lambda source, context: FixedCount(
            value=context.hand_size_by_controller.get(source.controller or "", 0)
        )
    if match := _CDA_HALF_OPPONENT_LIFE_RE.fullmatch(phrase):
        # CR 107.1a rounds a half up or down as the card says.
        round_up = match.group("direction") == "up"

        def half_highest_opponent_life(source: CardState, context: LayerContext) -> Count:
            highest = max(context.opponents_life_totals(source.controller), default=0)
            return FixedCount(value=(highest + 1) // 2 if round_up else highest // 2)

        return half_highest_opponent_life
    if _CDA_LIFE_LEAD_RE.fullmatch(phrase):
        # CR 119.1: each player's life total; the lead is signed, so a player
        # behind gets a negative number (CR 208.1 allows a negative P/T).
        def life_lead(source: CardState, context: LayerContext) -> Count:
            own = context.life_by_controller.get(source.controller or "", 0)
            return FixedCount(
                value=own - max(context.opponents_life_totals(source.controller), default=0)
            )

        return life_lead
    if match := _CDA_SNOW_COUNT_RE.fullmatch(phrase):
        return _cda_board_count(
            _CdaQuality((), (), (), False, False),
            match.group("who"),
            "count",
            supertype=Supertype.SNOW,
        )
    if _CDA_DRAWN_RE.fullmatch(phrase):
        return lambda source, context: FixedCount(
            value=context.cards_drawn_this_turn.get(source.controller or "", 0)
        )
    if _CDA_CRAFT_POWER_RE.fullmatch(phrase):
        return lambda source, context: FixedCount(
            value=sum(
                _as_number(card.card.power) or 0
                for card in context.exile
                if card.id in source.crafted_with
            )
        )
    if _CDA_DOMAIN_RE.fullmatch(phrase):
        return lambda source, context: count_basic_land_types_among_lands_controlled_by(
            source.controller
        )
    if match := _CDA_DIFFERENTLY_NAMED_RE.fullmatch(phrase):
        named_type = _card_type_word(match.group("qualifier"))
        if named_type is None:
            return None
        return lambda source, context: count_differently_named_controlled_by(
            source.controller, named_type
        )
    if match := _CDA_DEVOTION_RE.fullmatch(phrase):
        words = [word for word in re.findall(r"[a-z]+", match.group("colors")) if word != "and"]
        if not words or any(word not in _COLOR_WORDS for word in words):
            return None
        colors = tuple(_COLOR_WORDS[word] for word in words)
        return lambda source, context: CountDevotion(
            colors=colors, mana_costs=tuple(context.mana_cost_by_id.items())
        )
    if match := _CDA_CARD_TYPES_AMONG_RE.fullmatch(phrase):
        where = match.group("where")
        return lambda source, context: FixedCount(
            value=count_card_types(_cda_pile(where, source, context))
        )
    if match := _CDA_OWN_IN_EXILE_RE.fullmatch(phrase):
        quality = (
            _cda_quality(match.group("quality"))
            if match.group("quality")
            else _CdaQuality((), (), (), False, False)
        )
        if quality is None:
            return None
        with_graveyard = match.group("and_graveyard") is not None

        def exile_count(source: CardState, context: LayerContext) -> Count:
            cards = list(_cda_owned_exile(source, context))
            if with_graveyard:
                cards.extend(context.graveyard_of(source.controller))
            return FixedCount(value=sum(1 for card in cards if _cda_card_matches(quality, card)))

        return exile_count
    if match := _CDA_CARDS_IN_GRAVEYARD_RE.fullmatch(phrase):
        quality = (
            _cda_quality(match.group("quality"))
            if match.group("quality")
            else _CdaQuality((), (), (), False, False)
        )
        if quality is None:
            return None
        where = match.group("where")
        return lambda source, context: FixedCount(
            value=sum(
                1 for card in _cda_pile(where, source, context) if _cda_card_matches(quality, card)
            )
        )
    if match := _CDA_GREATEST_GRAVEYARD_RE.fullmatch(phrase):
        where = match.group("where")
        return lambda source, context: FixedCount(
            value=max(
                (int(card.mana_value) for card in _cda_pile(where, source, context)), default=0
            )
        )
    if match := _CDA_GREATEST_BOARD_RE.fullmatch(phrase):
        quality = _cda_quality(match.group("quality"))
        if quality is None:
            return None
        measure = "greatest_" + match.group("measure").replace(" ", "_")
        return _cda_board_count(quality, match.group("who"), measure)
    if match := _CDA_COUNTERS_RE.fullmatch(phrase):
        quality = _cda_quality(match.group("quality"))
        if quality is None:
            return None
        return _cda_board_count(quality, match.group("who"), "counters", match.group("counter"))
    if match := _CDA_PERMANENTS_THAT_ARE_RE.fullmatch(phrase):
        quality = _cda_quality(match.group("quality"))
        if quality is None:
            return None
        return _cda_board_count(quality, match.group("who"), "count")
    if match := _CDA_BOARD_COUNT_RE.fullmatch(phrase):
        quality = _cda_quality(match.group("quality"))
        if quality is None:
            return None
        return _cda_board_count(quality, match.group("who"), "count")
    return None


@functools.lru_cache(maxsize=1024)
def _cda_value(phrase: str) -> tuple[CdaCountFactory, int] | None:
    """A CDA value phrase as `(count factory, constant added to it)`: the
    count phrase alone, "1 plus the number of ...", or "... plus/minus N"."""
    text = phrase.strip().rstrip(".").lower()
    offset = 0
    if match := _CDA_OFFSET_PREFIX_RE.fullmatch(text):
        offset, text = int(match.group("n")), match.group("rest")
    elif match := _CDA_OFFSET_SUFFIX_RE.fullmatch(text):
        sign = 1 if match.group("op") == "plus" else -1
        offset, text = sign * int(match.group("n")), match.group("rest")
    factory = _cda_base_count(text)
    return None if factory is None else (factory, offset)


_CDA_THAT_NUMBER_RE = re.compile(r"^that number(?: (?P<op>plus|minus) (?P<n>\d+))?$", re.IGNORECASE)


def _cda_general_builder(
    line: str,
    power: tuple[CdaCountFactory, int] | None,
    toughness: tuple[CdaCountFactory, int] | None,
    *,
    shared: bool,
) -> EffectBuilder:
    """The CDA sentence `_CDA_SENTENCE_RE` read, as sublayer 7a effects
    (CR 613.4a): *defining*, never adding (CR 604.3, CR 208.2a), only the
    half(s) the sentence names - a printed `2` toughness is no `*` and is left
    alone. `shared` is "that number plus N" / "each equal to": one count
    defines both halves."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        def effect(description: str, modification: Modification) -> ContinuousEffect:
            return ContinuousEffect(
                description=f"{source.name}: {description}",
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.CHARACTERISTIC_DEFINING,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                characteristic_defining=True,
                selector=_only(source.id),
                modification=modification,
            )

        if shared and power is not None and toughness is not None:
            count = power[0](source, context)
            return [
                effect(
                    "P/T defined by a characteristic-defining ability",
                    define_power_toughness(count, power[1], toughness[1]),
                )
            ]
        effects = []
        if power is not None:
            effects.append(
                effect("power defined", define_power(power[0](source, context), power[1]))
            )
        if toughness is not None:
            effects.append(
                effect(
                    "toughness defined",
                    define_toughness(toughness[0](source, context), toughness[1]),
                )
            )
        return effects

    return builder


def _cda_general_sentence_builder(sentence: str) -> EffectBuilder | None:
    """`parsed_layer_effects`' reader for `_CDA_SENTENCE_RE`, failing closed
    (`None`) on any value phrase `_cda_value` cannot read."""
    if "equal to" not in sentence.lower():
        return None
    match = _CDA_SENTENCE_RE.fullmatch(sentence.strip())
    if match is None:
        return None
    first = _cda_value(match.group("first"))
    if first is None:
        return None
    if match.group("each") is not None:
        return _cda_general_builder(sentence, first, first, shared=True)
    stat = match.group("stat").lower()
    second_stat = (match.group("second_stat") or "").lower()
    if not second_stat:
        pair = (first, None) if stat == "power" else (None, first)
        return _cda_general_builder(sentence, *pair, shared=False)
    if second_stat == stat:
        return None
    that = _CDA_THAT_NUMBER_RE.fullmatch(match.group("second").strip().rstrip("."))
    if that is not None:
        sign = -1 if (that.group("op") or "").lower() == "minus" else 1
        derived = (first[0], sign * int(that.group("n") or 0))
        pair = (first, derived) if stat == "power" else (derived, first)
        return _cda_general_builder(sentence, *pair, shared=True)
    second = _cda_value(match.group("second"))
    if second is None:
        return None
    pair = (first, second) if stat == "power" else (second, first)
    return _cda_general_builder(sentence, *pair, shared=False)


def _attached_creature_static_builder(
    power: int,
    toughness: int,
    keywords: list[str],
    *,
    subject: str,
    granted: str | None = None,
    base_power: int | None = None,
    base_toughness: int | None = None,
    every_creature_type: bool = False,
    line: str,
) -> EffectBuilder:
    """`_ATTACHED_CREATURE_STATIC_RE`'s shape - Cori-Steel Cutter's "Equipped
    creature gets +1/+1 and has trample and haste.", Rancor's "Enchanted
    creature gets +2/+0 and has trample.", Umbral Mantle's quoted grant.

    CR 301.5a: "The creature an Equipment is attached to is called the
    'equipped creature'"; CR 301.5f extends the phrase to a permanent that is
    not itself an Equipment. CR 303.4b says the same thing for an Aura: "The
    object or player an Aura is attached to is called enchanted." Attachment is
    not a characteristic and never reaches the board, so the subject is read
    off the source's own `attached_to` link either way - and an unattached
    Equipment or Aura produces no effect at all, which is exactly what those
    rules leave it with: no attached creature to talk about. (An Aura is only
    ever unattached briefly; CR 704.5m is the state-based action that bins it.)

    Sublayer 7c (CR 613.4c) for the pump, layer 6 (CR 613.1f) for each keyword
    and for a quoted granted ability, one ability in two layers (CR 613.6).

    `granted` is the quoted ability of Umbral Mantle's `Equipped creature has
    "{3}, {Q}: This creature gets +2/+2 until end of turn."` - CR 113.10a: "An
    effect that adds an activated ability may include activation instructions
    for that ability. These instructions become part of the ability that's
    added to the object." The layer-6 grant here puts the line on the
    creature's *characteristics*; making the ability actually activatable needs
    it on `CardState.granted_ability_texts` as well, which is what
    `sync_granted_ability_texts` does on each battlefield sweep.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        attached = source.attached_to
        if attached is None:
            return []
        effects: list[ContinuousEffect] = []
        if every_creature_type:
            # Stalactite Dagger's "and is all creature types": layer 4
            # (CR 613.1d), additive the way changeling's "every creature
            # type" is.
            effects.append(
                ContinuousEffect(
                    description=f"{source.name}: {subject} creature is all creature types",
                    layer=Layer.TYPE,
                    timestamp=timestamp,
                    source_id=source.id,
                    source_ability=_source_line_for(source, line),
                    selector=_only(attached),
                    modification=AddEveryCreatureType(),
                )
            )
        if base_power is not None and base_toughness is not None:
            effects.append(
                ContinuousEffect(
                    description=(
                        f"{source.name}: {subject} creature has base power and "
                        f"toughness {base_power}/{base_toughness}"
                    ),
                    layer=Layer.POWER_TOUGHNESS,
                    sublayer=Sublayer.SET,
                    timestamp=timestamp,
                    source_id=source.id,
                    source_ability=_source_line_for(source, line),
                    selector=_only(attached),
                    modification=set_power_toughness(base_power, base_toughness),
                )
            )
        if power or toughness:
            effects.append(
                ContinuousEffect(
                    description=(
                        f"{source.name}: {subject} creature gets {power:+d}/{toughness:+d}"
                    ),
                    layer=Layer.POWER_TOUGHNESS,
                    sublayer=Sublayer.MODIFY,
                    timestamp=timestamp,
                    source_id=source.id,
                    source_ability=_source_line_for(source, line),
                    selector=_only(attached),
                    modification=modify_power_toughness(power, toughness),
                )
            )
        effects.extend(
            ContinuousEffect(
                description=f"{source.name}: {subject} creature has {keyword}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(attached),
                modification=grant_keyword(keyword),
            )
            for keyword in keywords
        )
        if granted is not None:
            effects.append(
                ContinuousEffect(
                    description=f'{source.name}: {subject} creature has "{granted}"',
                    layer=Layer.ABILITY,
                    timestamp=timestamp,
                    source_id=source.id,
                    source_ability=_source_line_for(source, line),
                    selector=_only(attached),
                    modification=grant_ability(granted),
                )
            )
        return effects

    return builder


#: "Enchanted creature has intimidate as long as its controller controls no
#: other creatures." (Predator's Gambit); "Enchanted creature has trample as
#: long as you control a blue or red permanent." (Temur Runemark and its four
#: sibling Runemarks); "Equipped creature has double strike as long as two or
#: more Equipment are attached to it." (Brass Knuckles) - the attached
#: creature's keyword grant (CR 303.4b / CR 301.5a, layer 6, CR 613.1f)
#: behind a live board condition (CR 611.3a), read as a `Selector` rather than
#: at build time so it is re-asked on every CR 613.5 computation. The grant
#: lands on the attached creature, so "its controller" is *that creature's*
#: controller (an Aura on an opponent's creature asks the opponent), while
#: "you" stays the source's own controller. "other" (CR 700.4) excludes the
#: attached creature itself. A condition outside these shapes leaves the
#: sentence unparsed (a notice), never a guess.
_ATTACHED_CREATURE_GATED_GRANT_RE = re.compile(
    r"^(?P<attachment>equipped|enchanted) creature (?:has|have) "
    r"(?P<keywords>[a-z]+(?: [a-z]+)?(?:(?:,\s*| and )[a-z]+(?: [a-z]+)?)*) "
    r"as long as (?P<condition>[^,.]+)\.?$",
    re.IGNORECASE,
)
_ITS_CONTROLLER_CONTROLS_NO_OTHER_RE = re.compile(
    r"^its controller controls no other (?P<noun>[a-z]+)$", re.IGNORECASE
)
_YOU_CONTROL_ALTERNATIVES_RE = re.compile(r"^you control (?P<alternatives>an? .+)$", re.IGNORECASE)
_N_OR_MORE_ATTACHED_TO_IT_RE = re.compile(
    rf"^(?P<count>{COUNT}) or more (?P<subtype>[a-z]+) (?:are|is) attached to it$", re.IGNORECASE
)


def _attached_condition_selector(
    condition: str,
) -> Callable[[CardState, UUID], Selector] | None:
    """`_ATTACHED_CREATURE_GATED_GRANT_RE`'s condition as a factory taking the
    source (the Aura or Equipment) and the id of the creature it is attached to, or
    `None` for a condition not read."""
    text = condition.strip()
    if match := _ITS_CONTROLLER_CONTROLS_NO_OTHER_RE.fullmatch(text):
        card_type = _card_type_word(match.group("noun"))
        if card_type is None:
            return None
        requirement = ControlledCountRequirement(
            card_type=card_type, threshold=0, comparison="eq", other=True
        )
        return lambda source, attached_id: SelfIfControlsCounted(
            card_id=attached_id, of_its_controller=True, requirements=(requirement,)
        )
    if match := _YOU_CONTROL_ALTERNATIVES_RE.fullmatch(text):
        qualities = [
            _controlled_quality(phrase)
            for phrase in re.split(r" or ", match.group("alternatives"), flags=re.IGNORECASE)
        ]
        if any(quality is None for quality in qualities):
            return None
        alternatives = tuple(quality for quality in qualities if quality is not None)
        return lambda source, attached_id: SelfIfControlsAnyOf(
            card_id=attached_id, username=source.controller, alternatives=alternatives
        )
    if match := _N_OR_MORE_ATTACHED_TO_IT_RE.fullmatch(text):
        threshold = parse_count(match.group("count"), article=False)
        subtype = canonical_subtype(match.group("subtype"))
        if threshold is None or subtype is None:
            return None
        return lambda source, attached_id: SelfIfAttachedCount(
            card_id=attached_id, subtype=subtype, threshold=threshold
        )
    return None


def _attached_creature_gated_grant_builder(
    keywords: list[str],
    condition: Callable[[CardState, UUID], Selector],
    *,
    subject: str,
    line: str,
) -> EffectBuilder:
    """One layer-6 grant per keyword (CR 613.1f) on the attached creature,
    selected through `condition` so it holds only while the board condition
    does. An unattached source produces no effect (CR 303.4b)."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        attached_id = source.attached_to
        if attached_id is None:
            return []
        selector = condition(source, attached_id)
        return [
            ContinuousEffect(
                description=f"{source.name}: {subject} creature has {keyword} (gated)",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=selector,
                modification=grant_keyword(keyword),
            )
            for keyword in keywords
        ]

    return builder


#: Canonical granted-ability text for "<Type>s entering [the battlefield]
#: don't cause abilities to trigger" - Torpor Orb's "Creatures entering
#: don't cause abilities to trigger." and Karn, Argent Defender's "Artifacts
#: and creatures entering the battlefield don't cause abilities to trigger."
#: both normalise to one fixed string per type named (`dont_cause_triggers_
#: text`), so `Game.emit` checks a literal rather than pattern-matching either
#: printed wording. `None` is "permanents" - every entering permanent,
#: whatever its types.

#: The card types this shape can name.
_DONT_CAUSE_TRIGGERS_TYPES: frozenset[Type | None] = frozenset({Type.CREATURE, Type.ARTIFACT, None})


def dont_cause_triggers_text(card_type: Type | None, *, opponents_only: bool = False) -> str:
    """The canonical granted text for one entering type (None: any
    permanent), unscoped or scoped to abilities of permanents the source's
    controller's opponents control (Elesh Norn, Mother of Machines)."""
    noun = "Permanents" if card_type is None else f"{card_type.value.capitalize()}s"
    scope = " of permanents your opponents control" if opponents_only else ""
    return f"{noun} entering don't cause abilities{scope} to trigger."


def _self_suppresses_etb_triggers_builder(
    card_types: list[Type | None], *, opponents_only: bool, line: str
) -> EffectBuilder:
    """Torpor Orb's "Creatures entering don't cause abilities to trigger.";
    Karn, Argent Defender's "Artifacts and creatures entering the battlefield
    don't cause abilities to trigger."; Elesh Norn's "Permanents entering
    don't cause abilities of permanents your opponents control to trigger." -
    one grant per named type, all landing on the source itself. `Game.emit`
    is the reader: CR 603.2's trigger check for an ENTERS_THE_BATTLEFIELD
    event asks which permanents on the battlefield carry a matching text, and
    drops what each one stops before anything caused by that entrance reaches
    `pending_triggers`.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=f"{source.name}: "
                + dont_cause_triggers_text(card_type, opponents_only=opponents_only),
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=grant_ability(
                    dont_cause_triggers_text(card_type, opponents_only=opponents_only)
                ),
            )
            for card_type in card_types
        ]

    return builder


#: Canonical granted-ability text for "the legend rule doesn't apply to
#: permanents you control" (Mirror Box, Sakashima of a Thousand Faces' own
#: permanent static; Hall of Echoes' "... this turn" one-shot temporal
#: version). `Game._legend_rule_losers` is the reader: CR 704.5j's legend
#: rule is a state-based action over the whole battlefield, not a
#: characteristic a `Selector`/`Modification` changes, so a permanent that
#: carries this text exempts *its own controller* rather than itself.
LEGEND_RULE_EXEMPT_TEXT = "The legend rule doesn't apply to permanents you control."

#: "The 'legend rule' doesn't apply to permanents you control." (Mirror Box;
#: Sakashima of a Thousand Faces) - CR 611.3's ordinary static ability, no
#: duration: exempt for as long as the permanent has the ability (CR 604.2).
_LEGEND_RULE_EXEMPT_RE = re.compile(
    r"^the [\"“]legend rule[\"”] doesn'?t apply to permanents you control\.?$",
    re.IGNORECASE,
)

#: "The 'legend rule' doesn't apply to permanents you control this turn."
#: (Hall of Echoes' own `{5}` ability, riding alongside its "becomes a copy"
#: sentence) - CR 611.2's one-shot temporal version instead: `Duration.
#: UNTIL_END_OF_TURN` on the same grant, landing on the resolving ability's
#: own source the same way any other self-only "until end of turn" grant
#: here does.
_LEGEND_RULE_EXEMPT_THIS_TURN_RE = re.compile(
    r"^the [\"“]legend rule[\"”] doesn'?t apply to permanents you control this "
    r"turn\.?$",
    re.IGNORECASE,
)


def _self_legend_rule_exempt_builder(*, until_end_of_turn: bool, line: str) -> EffectBuilder:
    """Both `_LEGEND_RULE_EXEMPT_RE`'s and `_LEGEND_RULE_EXEMPT_THIS_TURN_RE`'s
    shapes - see either regex's own docstring for the card each reads.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        kwargs: dict[str, object] = {}
        if until_end_of_turn:
            kwargs["duration"] = Duration.UNTIL_END_OF_TURN
        return [
            ContinuousEffect(
                description=f"{source.name}: the legend rule doesn't apply to its "
                "controller's permanents",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=grant_ability(LEGEND_RULE_EXEMPT_TEXT),
                **kwargs,
            )
        ]

    return builder


#: Canonical granted-ability text for "instant and sorcery spells you
#: control have split second" (Samut, Tyrant of Naktamun) - CR 702.61a's
#: split second is a property of a *spell*, not a battlefield permanent, so
#: nothing in this module's board ever carries it directly; this is the
#: group-grant half only (see `_self_grants_split_second_builder`'s own
#: docstring for the reader this hands off to).
SPELLS_HAVE_SPLIT_SECOND_TEXT = "Instant and sorcery spells you control have split second."

#: "Instant and sorcery spells you control have split second." (Samut,
#: Tyrant of Naktamun).
_SPELLS_HAVE_SPLIT_SECOND_RE = re.compile(
    r"^instant and sorcery spells you control have split second\.?$", re.IGNORECASE
)


def _self_grants_split_second_builder(*, line: str) -> EffectBuilder:
    """Samut, Tyrant of Naktamun's static grant - the *reader* is
    `Game.controls_split_second_grant`, since CR 702.61a's split second only
    ever matters while a spell is on the stack, which this module's board
    never sees (`Selector`/`ContinuousEffect` are battlefield-only). The
    grant itself still lands on Samut's own characteristics, the same
    self-only pattern `_self_suppresses_etb_triggers_builder` and `_self_
    doesnt_untap_builder` already use for a board-wide question with one
    watcher: whoever checks a spell for split second asks the battlefield
    for this text rather than the spell for a keyword it was never printed
    with. The base split second keyword itself - what it *does* while the
    spell is on the stack - is FRA stream S10's own build.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=f"{source.name}: instant and sorcery spells you control have "
                "split second",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=grant_ability(SPELLS_HAVE_SPLIT_SECOND_TEXT),
            )
        ]

    return builder


def _self_doesnt_untap_builder(*, line: str, unless: str | None = None) -> EffectBuilder:
    """Traxos, Scourge Eternal: "Traxos doesn't untap during your untap
    step." (self-normalised to "This permanent doesn't untap during your
    untap step." before this is reached) - Basalt Monolith's identical shape,
    read the same way any other self static grant here is.

    `unless` is a designation (`machines/designations.py`) that switches the
    restriction off while the controller holds it - Bombur, Gentle Dreamer's
    "... unless you have an enduring story" (CR 502.3: "effects can keep one
    or more of a player's permanents from untapping"; CR 611.3a asks it at the
    untap step itself).
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        if unless is not None and context.designation_holds(unless, source.controller):
            return []
        return [
            ContinuousEffect(
                description=f"{source.name}: doesn't untap during its controller's untap step",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=grant_ability(DOESNT_UNTAP_TEXT),
            )
        ]

    return builder


def _attached_doesnt_untap_builder(
    *, subject: str, loses_abilities: bool, line: str, text: str = DOESNT_UNTAP_TEXT
) -> EffectBuilder:
    """ "Enchanted creature [loses all abilities and ]doesn't untap during
    its controller's untap step." (Infinite Coursework; Enchanted River's
    Grasp's identical combined shape; Apathy's/Bind the Monster's plain one
    with no ability loss) - CR 613.1f for the removal (when printed) and for
    the grant, both landing on whatever `attached_to` points at.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        attached = source.attached_to
        if attached is None:
            return []
        effects: list[ContinuousEffect] = []
        if loses_abilities:
            effects.append(
                ContinuousEffect(
                    description=f"{source.name}: {subject} creature loses all abilities",
                    layer=Layer.ABILITY,
                    timestamp=timestamp,
                    source_id=source.id,
                    source_ability=_source_line_for(source, line),
                    selector=_only(attached),
                    modification=lose_all_abilities,
                )
            )
        effects.append(
            ContinuousEffect(
                description=f"{source.name}: {subject} creature: {text}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(attached),
                modification=grant_ability(text),
            )
        )
        return effects

    return builder


def quoted_ability_grants(
    source: CardState, permanents: Sequence[CardState]
) -> tuple[set[str], dict[UUID, set[str]]]:
    """What quoted abilities this permanent's static text could grant, and who
    it is granting them to right now.

    Two shapes in the pool put a whole activated ability in quotes:
    `Equipped creature has "..."` (Umbral Mantle), which reaches whatever
    `attached_to` points at (CR 301.5a, CR 303.4b), and `Other creatures are
    ... and have "..."` (Ygra, Eater of All), which reaches every other
    creature on the battlefield.

    Both halves are returned because `sync_granted_ability_texts` needs the
    "could" as well as the "is": an Equipment that has just been unequipped
    grants nothing and must still be able to take its own line back off the
    creature it used to be on.
    """

    grantable: set[str] = set()
    wanted: dict[UUID, set[str]] = {}
    text_to_read = source.class_ability_text
    # Both shapes put the granted ability in double quotes, so a permanent
    # whose text has none cannot be one of them. The board is recomputed
    # continually (CR 613.5), which makes this the difference between
    # re-parsing every permanent's sentences on every sweep and re-parsing the
    # handful that could possibly matter.
    if not text_to_read or '"' not in text_to_read:
        return grantable, wanted
    for sentence in _effect_sentences(
        text_to_read,
        static_only=True,
        card_name=source.name,
        legendary=Supertype.LEGENDARY in source.card.supertypes,
    ):
        normalized = _strip_ability_word(_normalize_duration_first(sentence))
        if equipment_group := equipment_by_mana_value_group(normalized, source):
            # Bludgeon Brawl: the static pump each such artifact has as an
            # Equipment (the equip ability itself is a layer 6 line,
            # `GrantAbilitiesByManaValue`).
            for permanent in permanents:
                printed = printed_characteristics(permanent)
                if equipment_group(printed, {}):
                    text = f"Equipped creature gets +{int(printed.mana_value)}/+0."
                    grantable.add(text)
                    wanted.setdefault(permanent.id, set()).add(text)
            continue
        if match := _ATTACHED_CREATURE_STATIC_RE.fullmatch(normalized):
            text = (match.group("granted") or "").strip()
            if not text:
                continue
            grantable.add(text)
            if source.attached_to is not None:
                wanted.setdefault(source.attached_to, set()).add(text)
            continue
        if match := _ATTACHED_PERMANENT_QUOTED_GRANT_RE.fullmatch(normalized):
            text = match.group("granted").strip()
            grantable.add(text)
            if source.attached_to is not None:
                wanted.setdefault(source.attached_to, set()).add(text)
            continue
        if match := _OTHER_CREATURES_ARE_TYPE_RE.fullmatch(normalized):
            text = (match.group("ability") or "").strip()
            if not text:
                continue
            grantable.add(text)
            other = match.group("other") is not None
            for permanent in permanents:
                if other and permanent.id == source.id:
                    continue
                if printed_characteristics(permanent).is_creature:
                    wanted.setdefault(permanent.id, set()).add(text)
            continue
        from ..face_down_keywords import face_down_group_grant_targets

        if (
            face_down := face_down_group_grant_targets(normalized, source, list(permanents))
        ) is not None:
            # "Face-down creatures you control have "..."" (Etrata, Deadly
            # Fugitive): reached by the CR 708.2 face-down status itself.
            text, reached = face_down
            grantable.add(text)
            for permanent in reached:
                wanted.setdefault(permanent.id, set()).add(text)
            continue
        if match := _GROUP_QUOTED_ABILITY_GRANT_RE.fullmatch(normalized):
            text = (match.group("ability") or "").strip()
            if not text:
                continue
            grantable.add(text)
            selector = group_quoted_ability_grant_selector(match, source)
            if selector is None:
                continue
            other = match.group("other") is not None
            for permanent in permanents:
                if other and permanent.id == source.id:
                    continue
                if selector(printed_characteristics(permanent), {}):
                    wanted.setdefault(permanent.id, set()).add(text)
            continue
        if (match := _ALL_SUBTYPE_QUOTED_GRANT_RE.fullmatch(normalized)) and (
            match.group("subtype").lower() in subtype_vocabulary()
        ):
            text = (match.group("ability") or "").strip()
            subtype = match.group("subtype").lower()
            grantable.add(text)
            for permanent in permanents:
                if subtype in {t.lower() for t in printed_characteristics(permanent).subtypes}:
                    wanted.setdefault(permanent.id, set()).add(text)
            continue
        if match := _INDEFINITE_KEYWORD_AND_QUOTED_GRANT_RE.fullmatch(normalized):
            text = (match.group("granted") or "").strip()
            if not text:
                continue
            grantable.add(text)
            group_selector, _ = _creature_group(
                source,
                other=match.group("other") is not None,
                whose=match.group("whose").lower(),
                qualifiers=qualifiers_from_subject(match),
            )
            for permanent in permanents:
                if group_selector(printed_characteristics(permanent), {}):
                    wanted.setdefault(permanent.id, set()).add(text)
            continue
        if (texts := attached_quoted_texts(normalized)) and (
            "enchanted " in normalized.lower() or "equipped " in normalized.lower()
        ):
            grantable.update(texts)
            if source.attached_to is not None:
                wanted.setdefault(source.attached_to, set()).update(texts)
            continue
        if (group := group_quoted_grant_of(normalized)) is not None:
            grantable.add(group.ability)
            selector = group.selector(source)
            for permanent in permanents:
                if selector(printed_characteristics(permanent), {}):
                    wanted.setdefault(permanent.id, set()).add(group.ability)
    return grantable, wanted


def sync_granted_ability_texts(
    permanents: Sequence[CardState], search_pool: Sequence[CardState] | None = None
) -> None:
    """Keep `CardState.granted_ability_texts` in step with the quoted abilities
    the battlefield's static abilities are granting right now.

    The layer-6 effect already puts the quoted line into the creature's
    computed `Characteristics.abilities`, which is where CR 613.1f wants it.
    It is not where `Game.activated_abilities` looks: that reads the printed
    card plus `CardState.granted_ability_texts`, and `granted_activated_
    abilities_of` parses the stored line back into a real `ActivatedAbility`
    exactly as a printed one. So a permanent's stored list is reconciled here,
    once per battlefield sweep, against what is actually being granted.

    Reconciled rather than appended, which is what makes an unequip take the
    ability away again (CR 604.2: a static ability's effects are active only
    "as long as the permanent with the ability remains on the battlefield and
    has the ability"). Only texts this mechanism is known to grant are ever
    removed, so a line put there by something else - Urza's Saga's chapter II
    grant, which is a resolved one-shot and not a static ability at all - is
    left alone. That is also why the vocabulary of "texts this mechanism is
    known to grant" is never read off `CardState.granted_ability_texts`
    itself: that list mixes both kinds of grant together, and folding it in
    once made a Construct-making Saga lose its own one-shot line the moment
    this function next ran.

    So the vocabulary is `source_grantable` alone (below), read fresh off
    every source's own printed text - which answers "what could this source
    grant" without needing to remember anything, for as long as the source is
    still one of `permanents`. It is not, once a source has actually left the
    battlefield (CR 604.2's own trigger for taking a grant back off): nothing
    in `permanents` prints that quoted line any more, so a sweep scoped to it
    alone has no way to tell "nobody is granting this" from "nothing here has
    ever granted anything", and the still-departed source's own grant would
    never come off. `search_pool` is where that source is found instead -
    every zone a permanent can actually leave the battlefield to, not just
    the battlefield itself (`_every_card_state_in`'s own docstring has the
    one deliberate exclusion, a library, and the evidence behind it) -
    because a card's own text does not change when it changes zones: a
    destroyed Ygra still prints her quoted ability sitting in the graveyard,
    cold-decoded or not, which is what lets this need no process- or
    game-lifetime memory of its own. Defaults to `permanents`, which is what
    a bare battlefield sweep with no
    wider game behind it (`static_effects`, used only by tests) can do.
    """
    wanted: dict[UUID, set[str]] = {}
    grantable: set[str] = set()
    on_board = {permanent.id for permanent in permanents}
    seen: set[UUID] = set()
    for source in (*permanents, *(search_pool or ())):
        if source.id in seen:
            continue
        seen.add(source.id)
        source_grantable, source_wanted = quoted_ability_grants(source, permanents)
        grantable.update(source_grantable)
        if source.id in on_board:
            for subject, texts in source_wanted.items():
                wanted.setdefault(subject, set()).update(texts)
    if not grantable:
        return
    for permanent in permanents:
        mine = wanted.get(permanent.id, set())
        kept = tuple(
            text
            for text in permanent.granted_ability_texts
            if text not in grantable or text in mine
        )
        updated = kept + tuple(text for text in sorted(mine) if text not in kept)
        if updated != permanent.granted_ability_texts:
            permanent.granted_ability_texts = updated


def _stored_self_grant_ability_texts(
    permanent: CardState, stored: Sequence[ContinuousEffect]
) -> frozenset[str]:
    """Every quoted ability a *resolved* spell or ability's own stored grant
    (CR 611.2, CR 613.1f) is putting on `permanent` right now - the
    stored-effect counterpart of `quoted_ability_grants`'s printed-text
    vocabulary, for a grant with no printed source at all: Iron Fist, Living
    Weapon's and Ms. Marvel, Kamala Khan's own "`<this>` gains '`<ability>`'
    until end of turn." triggers, each a hand-built `ContinuousEffect` via
    `grant_ability`/`ContinuousEffects.add` rather than anything read off a
    card's printed text.

    Limited to the two selector shapes every such self-grant in the pool
    actually uses - `Only`/`OnlyThisIncarnation` - matched here by `card_id`
    (and, for the incarnation-scoped kind, `zone_change_stamp`) directly
    rather than through `Selector.__call__`, which needs a `Board` this
    reconcile step runs *before* one exists (it is what decides what goes
    into the next board computation in the first place). A stored grant
    using any other selector shape - none does, in the pool, for a bare
    `GrantAbility`/`GrantAbilityInstance` modification - is left unread
    rather than matched against a board that is not there yet.
    """
    texts: set[str] = set()
    for effect in stored:
        modification = effect.modification
        if modification.kind not in ("grant_ability", "grant_ability_instance"):
            continue
        selector = effect.selector
        if (
            selector.kind == "only"
            and selector.card_id == permanent.id
            or (
                selector.kind == "only_this_incarnation"
                and selector.card_id == permanent.id
                and selector.stamp == permanent.zone_change_stamp
            )
        ):
            texts.add(modification.text)
    # A grant whose line the resolving effect already built into stored
    # effects of its own (Iron Man Armor's and Great Hall of the Biblioplex's
    # "becomes a ... with '<static>'" animation stores the quoted static's
    # layer-7 effect beside the grant) is not swept again - it would apply
    # twice.
    built = {
        effect.source_ability
        for effect in stored
        if effect.modification.kind not in ("grant_ability", "grant_ability_instance")
        and effect.source_ability is not None
        and getattr(effect.selector, "card_id", None) == permanent.id
    }
    return frozenset(texts - built)


def _sync_stored_grant_ability_texts(
    permanents: Sequence[CardState], stored: Sequence[ContinuousEffect]
) -> None:
    """Reconcile `CardState.granted_ability_texts` against every *stored*
    self-grant still running (see `_stored_self_grant_ability_texts`) - the
    stored-effect twin of `sync_granted_ability_texts`, called from
    `ContinuousEffects.all_effects` the same way that one is, once per board
    computation (CR 613.5).

    This is what lets a granted line that is itself a further static/CDA
    sentence - Ms. Marvel, Kamala Khan's power-defining one - reach
    `effects_for`'s static-only battlefield sweep *before* layer 6 has run
    for this computation, the same way a printed line already does: the
    sweep decides what layer-7a effects a permanent contributes by reading
    `source.granted_ability_texts` directly (`_granted_ability_effects`),
    not by waiting for `compute_board` to apply the layer-6 grant first,
    which would be circular (the grant's own layer-6 `ContinuousEffect` is
    itself one of the inputs `compute_board` is about to combine with
    whatever this sweep contributes).

    Reconciled, not appended, for the identical CR 604.2 reason `sync_
    granted_ability_texts` is: the grant comes off again the instant
    `ContinuousEffects.end_the_turn` drops the stored effect (its `duration`
    stops it being one of `stored` any more), with nothing else here to
    remember or clean up.
    """
    grantable: set[str] = {
        effect.modification.text
        for effect in stored
        if effect.modification.kind in ("grant_ability", "grant_ability_instance")
    }
    if not grantable:
        return
    for permanent in permanents:
        mine = _stored_self_grant_ability_texts(permanent, stored)
        kept = tuple(
            text
            for text in permanent.granted_ability_texts
            if text not in grantable or text in mine
        )
        updated = kept + tuple(text for text in sorted(mine) if text not in kept)
        if updated != permanent.granted_ability_texts:
            permanent.granted_ability_texts = updated


def _ungrant_ended_stored_texts(
    ended: Sequence[ContinuousEffect], remaining: Sequence[ContinuousEffect], game: Game
) -> None:
    """Take a stored grant's quoted line back off `CardState.
    granted_ability_texts` once the grant itself has ended (CR 514.2).

    `_sync_stored_grant_ability_texts` only reconciles texts some *running*
    stored grant still names, so a line whose last grant has just been
    dropped was left behind - Pain 101's granted "When this creature dies,
    return it ..." kept triggering on a later turn although the computed
    board no longer had it. Each ended grant's text comes off the permanent
    it named unless a remaining stored grant still gives it that same line;
    a printed static grant of the same line is put back by the next
    `sync_granted_ability_texts` sweep."""
    still = {
        (getattr(effect.selector, "card_id", None), effect.modification.text)
        for effect in remaining
        if effect.modification.kind in ("grant_ability", "grant_ability_instance")
    }
    for effect in ended:
        modification = effect.modification
        if modification.kind not in ("grant_ability", "grant_ability_instance"):
            continue
        card_id = getattr(effect.selector, "card_id", None)
        if card_id is None or (card_id, modification.text) in still:
            continue
        permanent = game.find_by_id(card_id)
        if (
            isinstance(permanent, CardState)
            and modification.text in permanent.granted_ability_texts
        ):
            permanent.granted_ability_texts = tuple(
                text for text in permanent.granted_ability_texts if text != modification.text
            )


def _attached_creature_loses_and_becomes_builder(
    subtype: str,
    types: list[Type],
    power: int,
    toughness: int,
    *,
    subject: str,
    line: str,
    color: Color | None = None,
    colorless: bool = False,
    in_addition: bool = True,
) -> EffectBuilder:
    """`_ATTACHED_CREATURE_LOSES_AND_BECOMES_RE`'s shape - Unable to Scream,
    and Kenrith's Transformation's colour-setting, type-replacing twin
    (`in_addition=False`: CR 205.1a, `SetTypesAndSubtypes`; the colour is a
    layer 5 set, CR 613.1e).

    `types` empty is Noggle the Mind's "is a colorless Noggle": no card type
    is named, so only the creature types are set (CR 205.1a,
    `SetCreatureTypes`) and the card types stay. `colorless` sets the colours
    to none at all in layer 5 (CR 105.2c).

    Three effects from one ability, in three layers (CR 613.6). They are
    deliberately not one:

    - Layer 6 (CR 613.1f) removes the abilities. It is timestamped with the
      Aura, so an ability granted by an *older* effect goes too and one granted
      by a newer effect survives, which is the whole of CR 613.7's ordering.
    - Layer 4 (CR 613.1d) adds the card types and the creature type. "In
      addition to its other types" is CR 205.1b, so nothing printed is lost -
      the enchanted creature is still whatever it was, plus an artifact.
    - Sublayer 7b (CR 613.4b) sets the base power and toughness, so a +1/+1
      counter or an anthem in 7c still lands on top of the 0/2.

    The subject is `attached_to` for the same reason
    `_attached_creature_static_builder`'s is (CR 303.4b), and an Aura attached
    to nothing produces nothing.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        attached = source.attached_to
        if attached is None:
            return []
        selector = _only(attached)
        ability = _source_line_for(source, line)
        named = " ".join(card_type.value for card_type in types)
        effects = [
            ContinuousEffect(
                description=f"{source.name}: {subject} creature loses all abilities",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=ability,
                selector=selector,
                modification=lose_all_abilities,
            ),
            ContinuousEffect(
                description=f"{source.name}: {subject} creature is "
                f"{with_indefinite_article(subtype)} {named}",
                layer=Layer.TYPE,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=ability,
                selector=selector,
                modification=(
                    SetCreatureTypes(subtypes=(subtype,))
                    if not types
                    else _add_types_and_subtype(types, subtype)
                    if in_addition
                    else SetTypesAndSubtypes(types=tuple(types), subtypes=(subtype,))
                ),
            ),
            ContinuousEffect(
                description=(f"{source.name}: {subject} creature has base P/T {power}/{toughness}"),
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.SET,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=ability,
                selector=selector,
                modification=set_power_toughness(power, toughness),
            ),
        ]
        if color is not None or colorless:
            effects.append(
                ContinuousEffect(
                    description=(
                        f"{source.name}: {subject} creature is "
                        f"{color.value if color is not None else 'colorless'}"
                    ),
                    layer=Layer.COLOR,
                    timestamp=timestamp,
                    source_id=source.id,
                    source_ability=ability,
                    selector=selector,
                    modification=set_colors(color) if color is not None else set_colors(),
                )
            )
        return effects

    return builder


def _attached_creature_is_subtype_builder(
    subtypes: tuple[str, ...],
    power: int | None,
    toughness: int | None,
    *,
    subject: str,
    line: str,
    loses_all: bool,
    keywords: list[str],
    restrictions: list[str],
) -> EffectBuilder:
    """`_ATTACHED_CREATURE_IS_SUBTYPE_RE`'s shape - Retro-Mutation,
    Spider-Man No More, Lignify.

    One static ability in up to three layers (CR 613.6), on the Aura's own
    timestamp:

    - Layer 4 (CR 613.1d): the creature types become exactly `subtypes`
      (CR 205.1a - `SetCreatureTypes`), the card types untouched.
    - Layer 6 (CR 613.1f): "loses all [other] abilities" first, then the
      rider's grants - a keyword ("It has defender") and CR 508.1c's
      restriction ("It can't attack"), carried as the self sentence
      `machines/combat.py` enforces. Emitted after the removal so the Aura's
      own removal never strips its own grant ("all *other* abilities"; and
      the restriction is an effect of the Aura, not one of the creature's
      abilities). `ContinuousEffect.order` keeps them in that order.
    - Sublayer 7b (CR 613.4b): the base power and toughness is set, so a
      counter or a pump still applies on top in 7c (CR 613.4c).

    An Aura attached to nothing produces nothing (CR 303.4b).
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        attached = source.attached_to
        if attached is None:
            return []
        selector = _only(attached)
        ability = _source_line_for(source, line)
        named = " ".join(subtypes)
        effects = [
            ContinuousEffect(
                description=(
                    f"{source.name}: {subject} creature is {with_indefinite_article(named)}"
                ),
                layer=Layer.TYPE,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=ability,
                selector=selector,
                modification=SetCreatureTypes(subtypes=subtypes),
            )
        ]
        if loses_all:
            effects.append(
                ContinuousEffect(
                    description=f"{source.name}: {subject} creature loses all abilities",
                    layer=Layer.ABILITY,
                    timestamp=timestamp,
                    source_id=source.id,
                    source_ability=ability,
                    selector=selector,
                    modification=lose_all_abilities,
                )
            )
        effects.extend(
            ContinuousEffect(
                description=f"{source.name}: {subject} creature has {granted}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=ability,
                selector=selector,
                modification=grant_ability(granted),
            )
            for granted in (*keywords, *restrictions)
        )
        if power is not None and toughness is not None:
            effects.append(
                ContinuousEffect(
                    description=(
                        f"{source.name}: {subject} creature has base P/T {power}/{toughness}"
                    ),
                    layer=Layer.POWER_TOUGHNESS,
                    sublayer=Sublayer.SET,
                    timestamp=timestamp,
                    source_id=source.id,
                    source_ability=ability,
                    selector=selector,
                    modification=set_power_toughness(power, toughness),
                )
            )
        return effects

    return builder


def _you_control_attached_builder(*, subject: str, line: str) -> EffectBuilder:
    """`_YOU_CONTROL_ATTACHED_RE`'s shape - Ghastly Haunting.

    Layer 2 (CR 613.1b): the attached permanent's controller becomes the
    source's controller. "You" is the source's own controller (CR 611.3's
    static ability belongs to it), read as its base controller: the layer
    system is what is being computed here, so asking the source for its
    computed controller would ask for this very answer. An Aura attached to
    nothing produces nothing."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        attached = source.attached_to
        controller = source.stored_controller
        if attached is None or controller is None:
            return []
        return [
            ContinuousEffect(
                description=f"{source.name}: {controller} controls the {subject} it is on",
                layer=Layer.CONTROL,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(attached),
                modification=set_controller(controller),
            )
        ]

    return builder


def _attached_permanent_becomes_creature_builder(
    subtype: str | None, power: int, toughness: int, *, subject: str, line: str
) -> EffectBuilder:
    """ "Enchanted [permanent/artifact] is a[n ][<Subtype> ]creature with base
    power and toughness N/N in addition to its other types." (Puppet
    Crafting's Construct; Ensoul Artifact's bare "a creature", no subtype at
    all; Zoetic Glyph's Golem) - Unable to Scream's shape
    (`_attached_creature_loses_and_becomes_builder`) minus the ability
    removal, since none of these prints "loses all abilities": the enchanted
    permanent keeps whatever it could already do and gains a body on top.

    Layer 4 (CR 613.1d) for the creature type and the optional subtype, "in
    addition to" (CR 205.1b) so nothing printed is lost; sublayer 7b
    (CR 613.4b) sets the base power and toughness.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        attached = source.attached_to
        if attached is None:
            return []
        selector = _only(attached)
        ability = _source_line_for(source, line)
        named = f"{with_indefinite_article(subtype)} " if subtype else "a "
        effects = [
            ContinuousEffect(
                description=f"{source.name}: {subject} is {named}creature",
                layer=Layer.TYPE,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=ability,
                selector=selector,
                modification=(
                    _add_types_and_subtype([Type.CREATURE], subtype)
                    if subtype
                    else add_type(Type.CREATURE)
                ),
            ),
            ContinuousEffect(
                description=(f"{source.name}: {subject} has base P/T {power}/{toughness}"),
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.SET,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=ability,
                selector=selector,
                modification=set_power_toughness(power, toughness),
            ),
        ]
        return effects

    return builder


def _attached_creature_pump_keywords_and_type_builder(
    power: int,
    toughness: int,
    keywords: list[str],
    subtypes: tuple[str, ...],
    *,
    legendary: bool,
    subject: str,
    line: str,
) -> EffectBuilder:
    """`_ATTACHED_CREATURE_PUMP_KEYWORDS_AND_TYPE_RE`'s shape: the pump and
    keywords `_attached_creature_static_builder` already builds, plus layer
    4's type grant (CR 613.1d) - each subtype, and CR 205.4a's legendary
    supertype when printed (CR 205.4b: "When an object gains or loses a
    supertype, it retains any other supertypes it had"). One ability in three
    layers (CR 613.6); the subject is the source's `attached_to` link, as for
    every "equipped/enchanted creature" static."""
    pump_and_keywords = _attached_creature_static_builder(
        power, toughness, keywords, subject=subject, line=line
    )

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        attached = source.attached_to
        if attached is None:
            return []
        effects = list(pump_and_keywords(source, timestamp, targets, context))
        ability = _source_line_for(source, line)
        selector = _only(attached)
        if legendary:
            effects.append(
                ContinuousEffect(
                    description=f"{source.name}: {subject} creature is legendary",
                    layer=Layer.TYPE,
                    timestamp=timestamp,
                    source_id=source.id,
                    source_ability=ability,
                    selector=selector,
                    modification=AddSupertype(supertype=Supertype.LEGENDARY),
                )
            )
        effects.extend(
            ContinuousEffect(
                description=f"{source.name}: {subject} creature is {with_indefinite_article(word)}",
                layer=Layer.TYPE,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=ability,
                selector=selector,
                modification=_add_types_and_subtype((), word),
            )
            for word in subtypes
        )
        return effects

    return builder


def _add_types_and_subtype(types: Sequence[Type], subtype: str) -> Modification:
    """Layer 4 (CR 613.1d): gain each card type and the creature type named,
    keeping everything already there (CR 205.1b).
    """
    return AddTypesAndSubtype(types=tuple(types), subtype=subtype)


def _other_creatures_are_type_builder(
    subtype: str,
    granted: Type,
    ability: str | None,
    *,
    other: bool,
    line: str,
) -> EffectBuilder:
    """`_OTHER_CREATURES_ARE_TYPE_RE`'s shape - Ygra, Eater of All's "Other
    creatures are Food artifacts in addition to their other types and have
    "{2}, {T}, Sacrifice this permanent: You gain 3 life.""

    Every other creature on the battlefield, not only the controller's: the
    printed sentence names no controller, and `every_creature` is what "other
    creatures" means with the source excluded. Layer 4 for the card type and
    the subtype (CR 613.1d, CR 205.1b), layer 6 for the quoted ability
    (CR 613.1f, CR 113.10a). A static ability's effect (CR 611.3), so it is
    timestamped off the source (CR 613.7a) and its selector stays live
    (CR 611.3a).

    The quoted ability is put into the computed characteristics here; it is
    put where `Game.activated_abilities` can find it by
    `sync_granted_ability_texts`.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        selector = OtherCreatures(source_id=source.id) if other else every_creature

        subject = "other creatures" if other else "creatures"
        printed = _source_line_for(source, line)
        effects = [
            ContinuousEffect(
                description=f"{source.name}: {subject} are {subtype} {granted.value}s",
                layer=Layer.TYPE,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=printed,
                selector=selector,
                modification=_add_types_and_subtype([granted], subtype),
            )
        ]
        if ability is not None:
            effects.append(
                ContinuousEffect(
                    description=f'{source.name}: {subject} have "{ability}"',
                    layer=Layer.ABILITY,
                    timestamp=timestamp,
                    source_id=source.id,
                    source_ability=printed,
                    selector=selector,
                    modification=grant_keyword(ability),
                )
            )
        return effects

    return builder


def _all_colors_builder(*, nonland: bool, line: str) -> EffectBuilder:
    """`_ALL_COLORS_RE`'s shape - Leyline of the Guildpact's "Each nonland
    permanent you control is all colors."

    Layer 5 (CR 613.1e), setting the object's colours to all five (CR 105.1).
    A static ability's effect (CR 611.3), so it is timestamped off the source
    (CR 613.7a) and re-asked on every computation (CR 613.5) - a permanent that
    stops being a land in layer 4 is caught by this on the same pass, because a
    `Selector` reads the board as layer 5 finds it.
    """
    colors = (Color.WHITE, Color.BLUE, Color.BLACK, Color.RED, Color.GREEN)

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        selector = all_permanents_controlled_by(source.controller, nonland=nonland)
        subject = "nonland permanents you control" if nonland else "permanents you control"
        return [
            ContinuousEffect(
                description=f"{source.name}: {subject} are all colors",
                layer=Layer.COLOR,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=selector,
                modification=set_colors(*colors),
            )
        ]

    return builder


def _self_all_colors_builder(*, line: str) -> EffectBuilder:
    """`_SELF_ALL_COLORS_RE`'s shape - Sphinx of the Guildpact's own "Sphinx
    of the Guildpact is all colors." on a permanent (CR 201.5's
    self-reference, already normalised to "this permanent" by
    `self_normalized_effect_text`).

    Layer 5 (CR 613.1e), the identical `set_colors` modification `_all_
    colors_builder` applies board-wide, narrowed to just this one object
    (`_only`, the same self-selector `_self_cant_have_counters_builder`
    already uses) rather than every permanent its controller has.
    """
    colors = (Color.WHITE, Color.BLUE, Color.BLACK, Color.RED, Color.GREEN)

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=f"{source.name}: this permanent is all colors",
                layer=Layer.COLOR,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=set_colors(*colors),
            )
        ]

    return builder


def _graveyard_card_types_gated_self_static_builder(
    threshold: int, power: int, toughness: int, granted: list[str], *, line: str
) -> EffectBuilder:
    """`_GRAVEYARD_CARD_TYPES_GATED_SELF_STATIC_RE`'s shape - Dragon's Rage
    Channeler's *delirium* ability. A thin alias of `_graveyard_count_gated_
    self_static_builder` over `count_card_types`, kept under its old name
    since every existing call site already spells it out."""
    return _graveyard_count_gated_self_static_builder(
        threshold, power, toughness, granted, line=line, count_fn=count_card_types
    )


def _linked_exile_card_types_gated_self_static_builder(
    threshold: int, power: int, toughness: int, granted: list[str], *, line: str
) -> EffectBuilder:
    """`_GRAVEYARD_CARD_TYPES_GATED_SELF_STATIC_RE`'s linked-exile pile -
    Keen-Eyed Curator. The same gated pump and grant as delirium, counted over
    the cards exiled with this object (CR 607.2a, `LayerContext.cards_
    exiled_with`) rather than a graveyard. CR 205.2a's card types, so an
    artifact creature counts for two; a face-down card has none (CR 406.3a)."""
    return _graveyard_count_gated_self_static_builder(
        threshold,
        power,
        toughness,
        granted,
        line=line,
        count_fn=count_card_types,
        pile=lambda source, context: context.cards_exiled_with(source),
    )


#: `_split_gated_grants`' verbatim line for an "is all creature types" rider,
#: which `_graveyard_count_gated_self_static_builder` turns into a layer 4
#: addition instead of granting it as text.
_ALL_CREATURE_TYPES_GRANT = "Is all creature types"


def _count_cards_of_type(card_type: Type | None) -> Callable[[Iterable[CardState]], int]:
    """How many of the cards counted are of `card_type` (CR 110.4's "a
    <type> card") - the plain filtered count Undercover Skrull's "two or more
    creature cards in your graveyard" asks."""

    def count(cards: Iterable[CardState]) -> int:
        return sum(1 for state in cards if card_type in state.types)

    return count


def _leading_graveyard_count_gated_builder(
    match: re.Match[str], *, line: str
) -> EffectBuilder | None:
    """`_LEADING_GRAVEYARD_COUNT_GATED_SELF_STATIC_RE`'s shape, built by the
    same `_graveyard_count_gated_self_static_builder` threshold and delirium
    use - the count is taken over the controller's own graveyard (CR 404.1)
    at each computation (CR 611.3a), of every card or only of the named card
    type (CR 205.2b: a card of several types counts once)."""
    threshold = parse_count(match.group("count"), article=False)
    if not threshold:
        return None
    granted = _split_gated_grants(match.group("rest") or "")
    if granted is None:
        return None
    qualifier = match.group("qualifier")
    count_fn: Callable[[Iterable[CardState]], int] = len_of
    if qualifier is not None:
        card_type = _card_type_word(qualifier)
        if card_type is None:
            return None

        def count_fn(cards: Iterable[CardState]) -> int:
            return sum(1 for card in cards if card_type in card.types)

    return _graveyard_count_gated_self_static_builder(
        threshold,
        int(match.group("power")),
        int(match.group("toughness")),
        granted,
        line=line,
        count_fn=count_fn,
    )


def len_of(cards: Iterable[CardState]) -> int:
    """How many cards - every card counts, with no type filter."""
    return sum(1 for _ in cards)


def _attacking_tokens_keyword_grant_builder(
    keywords: list[str], *, creatures_only: bool, line: str
) -> EffectBuilder:
    """`_ATTACKING_TOKENS_KEYWORD_GRANT_RE`'s shape: each keyword granted in
    layer 6 (CR 613.1f) to the source controller's attacking tokens, read off
    `LayerContext.attacking` at each computation (CR 613.5)."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        selector = AttackingTokensControlledBy(
            username=source.controller,
            attacking_ids=tuple(sorted(context.attacking, key=str)),
            creatures_only=creatures_only,
        )
        return [
            ContinuousEffect(
                description=f"{source.name}: attacking tokens you control have {keyword}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=selector,
                modification=grant_keyword(keyword),
            )
            for keyword in keywords
        ]

    return builder


def _graveyard_count_gated_self_static_builder(
    threshold: int,
    power: int,
    toughness: int,
    granted: list[str],
    *,
    line: str,
    count_fn: Callable[[Iterable[CardState]], int],
    pile: Callable[[CardState, LayerContext], Iterable[CardState]] | None = None,
    every_creature_type: bool = False,
) -> EffectBuilder:
    """A static pump/grant whose condition is some count over the controller's
    own graveyard - Dragon's Rage Channeler's *delirium* (`count_card_types`)
    and the "descend 4"/"descend 8" ability words (`count_permanent_cards`,
    CR 700.11, CR 207.2c) share this same shape and differ only in what they
    count.

    The condition is counted over the controller's own graveyard through
    `LayerContext.graveyard_of`, and it is checked here, at build time, rather
    than stored: CR 604.2 has a static ability's effect active exactly while
    the ability is there and its condition holds, and `effects_for` is
    re-run every time the board is computed (CR 613.5), so a graveyard that
    stops meeting the threshold simply stops producing the effect on the next
    computation.

    Sublayer 7c for the pump (CR 613.4c) and layer 6 for everything granted
    (CR 613.1f). "Attacks each combat if able" is granted as an ability line
    like any other - `Characteristics.abilities` is ability *text*, and nothing
    in this module needs to know which of the granted lines is a keyword.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        cards = context.graveyard_of(source.controller) if pile is None else pile(source, context)
        if count_fn(cards) < threshold:
            return []
        effects: list[ContinuousEffect] = []
        if every_creature_type:
            effects.append(
                ContinuousEffect(
                    description=f"{source.name}: is all creature types",
                    layer=Layer.TYPE,
                    timestamp=timestamp,
                    source_id=source.id,
                    source_ability=_source_line_for(source, line),
                    selector=_only(source.id),
                    modification=AddEveryCreatureType(),
                )
            )
        if power or toughness:
            effects.append(
                ContinuousEffect(
                    description=f"{source.name}: {power:+d}/{toughness:+d} while delirious",
                    layer=Layer.POWER_TOUGHNESS,
                    sublayer=Sublayer.MODIFY,
                    timestamp=timestamp,
                    source_id=source.id,
                    source_ability=_source_line_for(source, line),
                    selector=_only(source.id),
                    modification=modify_power_toughness(power, toughness),
                )
            )
        effects.extend(
            ContinuousEffect(
                description=f"{source.name}: has {ability} while delirious",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=grant_keyword(ability),
            )
            for ability in granted
        )
        return effects

    return builder


def _graveyard_card_count_gated_self_static_builder(
    threshold: int, power: int, toughness: int, granted: list[str], *, line: str
) -> EffectBuilder:
    """ "This creature gets +1/+0 and has flying as long as there are seven or
    more cards in your graveyard." (Theorix Metamage; Void Extrapolator's
    +1/+1 with no keyword) - Threshold's own ability word (CR 207.2c, stripped
    before this is reached) has no rules meaning of its own; the whole of the
    ability is this trailing condition, counted the same way `_graveyard_
    card_types_gated_self_static_builder`'s delirium counts card *types*,
    except this counts plain cards (CR 110.4's "a card" - no type filter).

    The count is read from `LayerContext.graveyard_of` at build time and the
    condition is not "locked in" (CR 604.2, CR 611.3a): `effects_for` reruns
    on every CR 613.5 computation, so crossing back under the threshold
    (a `bounce`, a `Threshold`-granted line being ignored) removes the effect
    on the very next computation rather than leaving it stuck on.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        if len(context.graveyard_of(source.controller)) < threshold:
            return []
        effects: list[ContinuousEffect] = []
        if power or toughness:
            effects.append(
                ContinuousEffect(
                    description=f"{source.name}: {power:+d}/{toughness:+d} at threshold",
                    layer=Layer.POWER_TOUGHNESS,
                    sublayer=Sublayer.MODIFY,
                    timestamp=timestamp,
                    source_id=source.id,
                    source_ability=_source_line_for(source, line),
                    selector=_only(source.id),
                    modification=modify_power_toughness(power, toughness),
                )
            )
        effects.extend(
            ContinuousEffect(
                description=f"{source.name}: has {ability} at threshold",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=grant_keyword(ability),
            )
            for ability in granted
        )
        return effects

    return builder


def _conditional_self_type_change_builder(change: _SelfTypeChange, *, line: str) -> EffectBuilder:
    """`_CONDITIONAL_SELF_TYPE_CHANGE_RE`'s shape. Whose turn it is and the
    source's own counters are read at build time (`LayerContext.active_player`,
    `CardState.counters`) - `effects_for` rebuilds on every CR 613.5
    computation, so the effect is on exactly while its condition holds (CR
    604.2, CR 611.3a). Every "you control" count lives in
    `SelfIfControlsCounted`, re-asked against the board being computed. A name
    of "this permanent" is the card's own (CR 201.5), taken from the source as
    the effect is built."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        if change.your_turn_only and context.active_player != source.controller:
            return []
        if any(source.counter_count(kind) < threshold for kind, threshold in change.counters):
            return []
        built: list[ControlledCountRequirement] = []
        for kind, value, threshold in change.requirements:
            if kind == "name":
                name = source.name if value == "this permanent" else str(value)
                built.append(ControlledCountRequirement(name=name, threshold=threshold))
            elif kind == "type":
                assert isinstance(value, Type)
                built.append(ControlledCountRequirement(card_type=value, threshold=threshold))
            else:
                built.append(ControlledCountRequirement(subtype=str(value), threshold=threshold))
        selector = SelfIfControlsCounted(
            card_id=source.id, username=source.controller, requirements=tuple(built)
        )
        common = {
            "timestamp": timestamp,
            "source_id": source.id,
            "source_ability": _source_line_for(source, line),
            "selector": selector,
        }
        described = f"{source.name}: as long as its condition holds"
        modifications: list[Modification]
        if not change.retains:
            modifications = [SetTypesAndSubtypes(types=change.types, subtypes=change.subtypes)]
        else:
            modifications = [AddType(card_type=card_type) for card_type in change.types]
            if change.subtypes:
                modifications.append(SetCreatureTypes(subtypes=change.subtypes))
        type_phrase = " ".join((*change.subtypes, *(each.value for each in change.types)))
        effects = [
            ContinuousEffect(
                description=f"{described}, is {with_indefinite_article(type_phrase)}",
                layer=Layer.TYPE,
                modification=modification,
                **common,
            )
            for modification in modifications
        ]
        effects.extend(
            ContinuousEffect(
                description=f"{described}, has {ability}",
                layer=Layer.ABILITY,
                modification=grant_keyword(ability),
                **common,
            )
            for ability in change.granted
        )
        if change.power_toughness is not None:
            power, toughness = change.power_toughness
            effects.append(
                ContinuousEffect(
                    description=f"{described}, has base P/T {power}/{toughness}",
                    layer=Layer.POWER_TOUGHNESS,
                    sublayer=Sublayer.SET,
                    modification=set_power_toughness(power, toughness),
                    **common,
                )
            )
        return effects

    return builder


def _granted_self_keywords(raw: str) -> list[str] | None:
    """The "and has `<keywords>`" / "with `<keywords>`" tail of a self type
    change: `_split_and_validate_keywords`'s whitelist, plus a numbered keyword
    `machines/keywords.py` writes out as a triggered ability (Idol of False
    Gods' "annihilator 2", CR 702.86a) - a grant only ever hands out a keyword
    that will actually do something."""
    from ..keywords import writes_triggered_ability

    validated = _split_and_validate_keywords(raw)
    if validated is not None:
        return validated
    numbered = re.fullmatch(r"(?P<keyword>[a-z]+) (?P<n>\d+)", raw.strip(), re.IGNORECASE)
    if numbered is None or not writes_triggered_ability(numbered.group("keyword")):
        return None
    return [f"{numbered.group('keyword').capitalize()} {numbered.group('n')}"]


def _conditional_self_type_change(sentence: str) -> EffectBuilder | None:
    """`_CONDITIONAL_SELF_TYPE_CHANGE_RE` read whole, or `None`: every part
    of the condition (joined by "and"), every type word, every subtype and
    every granted keyword must read, and there must be a condition at all."""
    match = _CONDITIONAL_SELF_TYPE_CHANGE_RE.fullmatch(sentence.strip())
    if match is None:
        return None
    your_turn_only = match.group("your_turn") is not None
    condition = match.group("condition")
    if condition is None and not your_turn_only:
        return None
    types: list[Type] = []
    for word in match.group("types").split():
        card_type = _card_type_word(word)
        if card_type is None:
            return None
        types.append(card_type)
    known_creature_types = {kind.lower(): kind for kind in creature_types()}
    subtypes: list[str] = []
    for word in match.group("subtypes").split():
        subtype = known_creature_types.get(word.lower())
        if subtype is None:
            return None
        subtypes.append(subtype)
    granted: list[str] = []
    if match.group("keywords") is not None:
        keywords = _granted_self_keywords(match.group("keywords"))
        if keywords is None:
            return None
        granted = keywords
    requirements: list[tuple[str, object, int]] = []
    counters: list[tuple[str, int]] = []
    for part in re.split(r"\s+and\s+", (condition or "").strip()) if condition else []:
        if _ITS_YOUR_TURN_RE.fullmatch(part):
            your_turn_only = True
        elif has_counters := _SELF_HAS_N_COUNTERS_RE.fullmatch(part):
            threshold = parse_count(has_counters.group("count"), article=False)
            if threshold is None:
                return None
            counters.append((has_counters.group("kind").lower(), threshold))
        elif named := _YOU_CONTROL_N_NAMED_RE.fullmatch(part):
            threshold = parse_count(named.group("count"), article=False)
            if threshold is None:
                return None
            requirements.append(("name", named.group("name").strip(), threshold))
        elif control_a := _YOU_CONTROL_AN_RE.fullmatch(part):
            word = control_a.group("word")
            card_type = _card_type_word(word)
            if card_type is not None:
                requirements.append(("type", card_type, 1))
            elif word.lower() in {each.lower() for each in subtype_vocabulary()}:
                requirements.append(("subtype", word, 1))
            else:
                return None
        else:
            return None
    power = match.group("power")
    retains = (
        match.group("in_addition") is not None
        or match.group("still") is not None
        or match.group("still_after") is not None
        or Type.ARTIFACT in types
    )
    return _conditional_self_type_change_builder(
        _SelfTypeChange(
            types=tuple(types),
            subtypes=tuple(subtypes),
            retains=retains,
            power_toughness=(int(power), int(match.group("toughness"))) if power else None,
            granted=tuple(granted),
            your_turn_only=your_turn_only,
            requirements=tuple(requirements),
            counters=tuple(counters),
        ),
        line=sentence,
    )


def _turn_fact_gated_self_pump_builder(
    fact: tuple[str, str], power: int, toughness: int, granted: list[str], *, line: str
) -> EffectBuilder:
    """`_TURN_FACT_GATED_SELF_PUMP_RE`'s shape - Goblin Blast-Runner's "+2/+0
    and has menace as long as you sacrificed a permanent this turn".

    The fact is read off `LayerContext.turn_facts` at build time, the choice
    `_graveyard_card_count_gated_self_static_builder` makes for its own
    trailing condition: `effects_for` reruns on every CR 613.5 computation,
    so the pump is on exactly while the fact holds (CR 604.2, CR 611.3a) and
    gone once a new turn clears it.
    """
    fact_name, subject = fact
    pump = _graveyard_card_count_gated_self_static_builder(0, power, toughness, granted, line=line)

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        holds = (
            context.has_turn_fact(fact_name, source.controller)
            if subject == "you"
            else context.has_turn_fact_for_opponent(fact_name, source.controller)
        )
        if not holds:
            return []
        return [
            effect.model_copy(
                update={
                    "description": effect.description.replace("at threshold", "(turn condition)")
                }
            )
            for effect in pump(source, timestamp, targets, context)
        ]

    return builder


def _self_gated_by_controlling_any_of_builder(
    keywords: list[str], alternatives: tuple[ControlledQuality, ...], *, line: str
) -> EffectBuilder:
    """`_LEADING_SELF_CONTROLS_KEYWORD_GRANT_RE`'s grant, gated by
    `SelfIfControlsAnyOf` (CR 611.3a's live board condition)."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        selector = SelfIfControlsAnyOf(
            card_id=source.id, username=source.controller, alternatives=alternatives
        )
        return [
            ContinuousEffect(
                description=f"{source.name}: has {keyword}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=selector,
                modification=grant_keyword(keyword),
            )
            for keyword in keywords
        ]

    return builder


def _self_gated_by_controlling_keyword_grant_builder(
    keywords: list[str],
    *,
    card_type: Type | None,
    subtype: str | None,
    line: str,
    other: bool = False,
) -> EffectBuilder:
    """ "This creature has vigilance as long as you control a Jace
    planeswalker." (Mind Meanderer) - a board-only condition, so it lives in
    `SelfIfControls` rather than being checked at build time: CR 611.3a's
    "isn't 'locked in'" live re-ask happens for free every time the layer
    engine asks the `Selector` a question, since the board it is handed is the
    live one.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        selector = self_if_controls(
            source.id, source.controller, card_type=card_type, subtype=subtype, other=other
        )
        return [
            ContinuousEffect(
                description=f"{source.name}: has {keyword}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=selector,
                modification=grant_keyword(keyword),
            )
            for keyword in keywords
        ]

    return builder


def _self_gated_by_controlling_counted_keyword_grant_builder(
    keywords: list[str],
    *,
    card_type: Type | None,
    subtype: str | None,
    threshold: int,
    comparison: Literal["ge", "gt", "lt", "le", "eq"],
    other: bool,
    line: str,
) -> EffectBuilder:
    """`_SELF_CONTROLS_COUNTED_KEYWORD_GRANT_RE`'s grant, gated by
    `SelfIfControlsCounted` (CR 611.3a's live board condition) - the counted
    sibling of `_self_gated_by_controlling_keyword_grant_builder`'s bare
    "a/another `<quality>`"."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        selector = SelfIfControlsCounted(
            card_id=source.id,
            username=source.controller,
            requirements=(
                ControlledCountRequirement(
                    card_type=card_type,
                    subtype=subtype,
                    threshold=threshold,
                    comparison=comparison,
                    other=other,
                ),
            ),
        )
        return [
            ContinuousEffect(
                description=f"{source.name}: has {keyword}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=selector,
                modification=grant_keyword(keyword),
            )
            for keyword in keywords
        ]

    return builder


def _self_pump_while_controls_builder(
    power: int,
    toughness: int,
    *,
    card_type: Type | None,
    color: Color | None,
    controlled_by: Literal["you", "any", "opponent"],
    line: str,
) -> EffectBuilder:
    """`_SELF_PUMP_WHILE_CONTROLS_RE`'s pump: sublayer 7c (CR 613.4c), gated
    by `SelfIfControls` so the board condition is re-asked on every CR 613.5
    computation (CR 611.3a) - the pump ends the moment the last matching
    permanent leaves."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=f"{source.name}: {power:+d}/{toughness:+d} while a permanent matches",
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.MODIFY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=self_if_controls(
                    source.id,
                    source.controller,
                    card_type=card_type,
                    color=color,
                    controlled_by=controlled_by,
                ),
                modification=modify_power_toughness(power, toughness),
            )
        ]

    return builder


def _self_pump_while_controlling_subtype_builder(
    power: int, toughness: int, subtype: str, *, line: str
) -> EffectBuilder:
    """`_SELF_PUMP_WHILE_CONTROLS_SUBTYPE_RE`'s pump: sublayer 7c (CR 613.4c),
    gated by `SelfIfControlsCounted` so "you control a `<subtype>`" is re-asked
    against the board being computed (CR 611.3a), following a land that
    enters, leaves or changes type."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=f"{source.name}: {power:+d}/{toughness:+d} with a {subtype}",
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.MODIFY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=SelfIfControlsCounted(
                    card_id=source.id,
                    username=source.controller,
                    requirements=(ControlledCountRequirement(subtype=subtype, threshold=1),),
                ),
                modification=modify_power_toughness(power, toughness),
            )
        ]

    return builder


def _group_assigns_damage_as_toughness_builder(
    *, line: str, mine: bool = True, gated: bool = True
) -> EffectBuilder:
    """Ghalta the Immovable's "Each creature you control with toughness
    greater than its power assigns combat damage equal to its toughness
    rather than its power." - the group twin of Loot, the Anomaly's self
    grant, over `creatures_controlled_by_toughness_exceeds_power` instead of
    `SelfIfPowerNegative`. The ungated wordings (Assault Formation: "Each
    creature you control assigns ..."; Doran, the Siege Tower: "Each creature
    assigns ...") drop the toughness comparison, and the second drops "you
    control" too (CR 510.1a is what "its power" replaces).
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=(
                    f"{source.name}: creatures {'you control ' if mine else ''}"
                    f"{'with toughness greater than power ' if gated else ''}"
                    "assign damage equal to toughness"
                ),
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=(
                    creatures_controlled_by_toughness_exceeds_power(source.controller)
                    if gated
                    else creatures_controlled_by(source.controller)
                    if mine
                    else every_creature
                ),
                modification=grant_ability(ASSIGNS_DAMAGE_AS_TOUGHNESS_TEXT),
            )
        ]

    return builder


def _equipped_assigns_damage_as_toughness_builder(*, line: str) -> EffectBuilder:
    """Bark of Doran's own singular twin of `_group_assigns_damage_as_
    toughness_builder`, granted only to whichever one creature this specific
    Equipment is attached to (CR 301.5a), conditioned live the identical way
    (`EquippedCreatureIfToughnessExceedsPower`)."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=(
                    f"{source.name}: equipped creature with toughness greater than power "
                    "assigns damage equal to toughness"
                ),
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=EquippedCreatureIfToughnessExceedsPower(equipment_id=source.id),
                modification=grant_ability(ASSIGNS_DAMAGE_AS_TOUGHNESS_TEXT),
            )
        ]

    return builder


def _group_power_or_toughness_unblockable_builder(threshold: int, *, line: str) -> EffectBuilder:
    """Tetsuko Umezawa, Fugitive: "Creatures you control with power or
    toughness 1 or less can't be blocked." - granted as the self-referential
    "This creature can't be blocked." line `machines/combat.py`'s
    `_evasion_restriction_sentences` already reads off a computed ability
    (CR 613.5), so no change to that reader is needed: it does not care which
    permanent's static ability put the line there.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=(
                    f"{source.name}: creatures you control with power or toughness "
                    f"{threshold} or less can't be blocked"
                ),
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=creatures_controlled_by_power_or_toughness_at_most(
                    source.controller, threshold
                ),
                modification=grant_ability("This creature can't be blocked."),
            )
        ]

    return builder


def _group_evasion_grant_builder(subject: str, tail: str, *, line: str) -> EffectBuilder:
    """ "`<subject>` you control can't be blocked[ by `<description>`/ if/as
    long as `<condition>`]." - Deepchannel Mentor's plain colour group,
    Graaz's bare-subtype group with its own "by Walls" tail, and
    Tanglewalker's "each creature" group with its own "as long as" tail -
    granted as the self-referential "This creature can't be blocked`<tail>`."
    line `machines/combat.py`'s own evasion reader already reads off a
    computed ability (CR 613.5), so no change to that reader is needed - it
    does not care which permanent's static ability put the line there, the
    same way `_group_power_or_toughness_unblockable_builder` above already
    proves for its own fixed shape. `tail` is the already-validated, already
    -assembled " by ..."/" if ..."/" as long as ..." suffix (or "" for an
    unconditional group grant), never re-parsed here."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=f"{source.name}: {subject} you control can't be blocked{tail}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=CreaturesControlledByQuality(username=source.controller, quality=subject),
                modification=grant_ability(f"This creature can't be blocked{tail}."),
            )
        ]

    return builder


def _group_evasion_grant_dispatch(sentence: str, *, line: str) -> EffectBuilder | None:
    """`_GROUP_EVASION_GRANT_RE`'s match validated and assembled into a
    builder, or `None` when the subject's own quality, the "by
    `<description>`" restriction, or the "if"/"as long as" condition is
    outside what is read elsewhere - a shape this cannot place is never
    guessed at, the same fail-closed discipline `combat._parse_creature_
    description` and `Game.condition_is_readable` already keep for the
    blocker's own side of this identical grammar."""
    match = _GROUP_EVASION_GRANT_RE.fullmatch(sentence)
    if match is None:
        return None
    subject = match.group("subject").strip()
    if _parse_creature_description(subject) is None:
        return None
    restriction = match.group("restriction")
    condition = match.group("condition")
    if restriction is not None:
        restriction = restriction.strip()
        if _parse_creature_description(restriction) is None:
            return None
        tail = f" by {restriction}"
    elif condition is not None:
        from ...models.game import condition_is_readable

        condition = condition.strip()
        if not condition_is_readable(condition):
            return None
        tail = f" {match.group('connector')} {condition}"
    else:
        tail = ""
    return _group_evasion_grant_builder(subject, tail, line=line)


def _group_quoted_ability_grant_builder(
    granted: str, match: re.Match[str], *, line: str
) -> EffectBuilder:
    """ "Planeswalkers you control have "`<ability>`"." - see
    `_GROUP_QUOTED_ABILITY_GRANT_RE` above.

    Layer 6 (CR 613.1f, CR 113.10a), over `permanents_controlled_by(...,
    Type.PLANESWALKER)` - the same board-wide subject `_board_wide_type_
    grant_builder` and every other "`<card type>`s you control" static
    already read with, just handing `grant_ability` a whole quoted line
    instead of a bare keyword. Making the granted line actually activatable
    (not merely present in `Characteristics.abilities`) is `quoted_ability_
    grants`' own job, reconciled onto `CardState.granted_ability_texts` by
    `sync_granted_ability_texts` every sweep - this builder only has to put
    it on the computed board, the same division of labour `_attached_
    creature_static_builder`'s own `granted` parameter already draws.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        selector = group_quoted_ability_grant_selector(match, source)
        if selector is None:
            return []
        subject = (
            match.group("subject")
            or (
                f"non-{match.group('non_subtype')} creatures"
                if match.group("non_subtype") is not None
                else f"all {match.group('all_subtype')}"
            )
        ).lower()
        return [
            ContinuousEffect(
                description=f"{source.name}: {subject}"
                f'{match.group("scope") or ""}{match.group("named") or ""} have "{granted}"',
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=selector,
                modification=grant_ability(granted),
            )
        ]

    return builder


def _self_assigns_damage_as_though_positive_builder(*, line: str) -> EffectBuilder:
    """Loot, the Anomaly: "If Loot's power is negative, he assigns combat
    damage as though his power were positive." - the condition lives in
    `SelfIfPowerNegative` rather than being checked at build time, the same
    choice the group grant above makes.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=f"{source.name}: assigns damage as though power were positive",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=self_if_power_negative(source.id),
                modification=grant_ability(ASSIGNS_DAMAGE_AS_THOUGH_POSITIVE_TEXT),
            )
        ]

    return builder


def _self_assigns_damage_as_toughness_builder(*, line: str) -> EffectBuilder:
    """The source assigns combat damage equal to its toughness rather than its
    power: the text `machines/combat._assignment_power_of` reads off the
    computed board, granted to the source alone."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=f"{source.name}: assigns combat damage equal to its toughness",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=grant_ability(ASSIGNS_DAMAGE_AS_TOUGHNESS_TEXT),
            )
        ]

    return builder


def _chosen_name_group_loses_builder(
    card_type: Type | None,
    scope: Literal["any", "you", "opponents"],
    *,
    land_types: bool,
    granted: str | None,
    line: str,
) -> EffectBuilder:
    """`_CHOSEN_NAME_GROUP_LOSES_RE`'s shape. No name chosen (the source was
    put there without entering through CR 614.12a's choice) picks nothing."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        chosen = source.choice
        if chosen is None or chosen.kind is not ChoiceKind.CARD_NAME or not chosen.value:
            return []
        selector = PermanentsWithName(
            name=chosen.value, card_type=card_type, username=source.controller, scope=scope
        )
        effects: list[ContinuousEffect] = []
        if land_types:
            effects.append(
                ContinuousEffect(
                    description=f"{source.name}: {chosen.value} loses all land types",
                    layer=Layer.TYPE,
                    timestamp=timestamp,
                    source_id=source.id,
                    source_ability=_source_line_for(source, line),
                    selector=selector,
                    modification=LoseAllLandTypes(),
                )
            )
        effects.append(
            ContinuousEffect(
                description=f"{source.name}: {chosen.value} loses all abilities",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=selector,
                modification=lose_all_abilities,
            )
        )
        if granted is not None:
            effects.append(
                ContinuousEffect(
                    description=f"{source.name}: {chosen.value} gains {granted}",
                    layer=Layer.ABILITY,
                    timestamp=timestamp,
                    source_id=source.id,
                    source_ability=_source_line_for(source, line),
                    selector=selector,
                    modification=grant_ability(granted),
                )
            )
        return effects

    return builder


def _context_gated_self_pump_builder(
    condition: Callable[[CardState, LayerContext], bool],
    power: int,
    toughness: int,
    granted: list[str],
    *,
    line: str,
    description: str,
) -> EffectBuilder:
    """A self pump (sublayer 7c, CR 613.4c) plus any grants (layer 6, CR
    613.1f), gated by something `LayerContext` carries - the controller's life
    total (Serra Ascendant, Divinity of Pride). Checked at build time, the
    same choice `_context_gated_self_static_builder` makes: `effects_for`
    reruns on every CR 613.5 computation, so the effect is on exactly while the
    condition holds (CR 604.2, CR 611.3a)."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        if not condition(source, context):
            return []
        effects: list[ContinuousEffect] = []
        if power or toughness:
            effects.append(
                ContinuousEffect(
                    description=f"{source.name}: {power:+d}/{toughness:+d} {description}",
                    layer=Layer.POWER_TOUGHNESS,
                    sublayer=Sublayer.MODIFY,
                    timestamp=timestamp,
                    source_id=source.id,
                    source_ability=_source_line_for(source, line),
                    selector=_only(source.id),
                    modification=modify_power_toughness(power, toughness),
                )
            )
        effects.extend(
            ContinuousEffect(
                description=f"{source.name}: has {ability} {description}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=grant_keyword(ability),
            )
            for ability in granted
        )
        return effects

    return builder


def _context_gated_self_base_pt_builder(
    condition: Callable[[CardState, LayerContext], bool],
    power: int,
    toughness: int,
    granted: list[str],
    *,
    line: str,
    description: str,
) -> EffectBuilder:
    """A self base-P/T set (sublayer 7b, CR 613.4b) plus grants (layer 6, CR
    613.1f) gated by something `LayerContext` carries. Checked at build time,
    like `_context_gated_self_pump_builder`: the effect is on exactly while
    the condition holds (CR 604.2, CR 611.3a)."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        if not condition(source, context):
            return []
        effects = [
            ContinuousEffect(
                description=f"{source.name}: base P/T {power}/{toughness} {description}",
                layer=Layer.POWER_TOUGHNESS,
                sublayer=Sublayer.SET,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=set_power_toughness(power, toughness),
            )
        ]
        effects.extend(
            ContinuousEffect(
                description=f"{source.name}: has {ability} {description}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=grant_keyword(ability),
            )
            for ability in granted
        )
        return effects

    return builder


def _devotion_gated_not_a_creature_builder(
    colors: frozenset[Color], threshold: int, *, line: str
) -> EffectBuilder:
    """A Theros god's "As long as your devotion to <colors> is less than N,
    <this> isn't a creature." - layer 4 (CR 613.1d) removes the creature card
    type from the source itself while its controller's devotion (CR 700.5,
    `SelfIfDevotionBelow`) is under `threshold`."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=f"{source.name}: isn't a creature while devotion is under {threshold}",
                layer=Layer.TYPE,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=SelfIfDevotionBelow(
                    card_id=source.id,
                    colors=colors,
                    threshold=threshold,
                    mana_costs=tuple(context.mana_cost_by_id.items()),
                ),
                modification=RemoveType(card_type=Type.CREATURE),
            )
        ]

    return builder


def _context_gated_self_static_builder(
    condition: Callable[[CardState, LayerContext], bool],
    granted: list[str],
    *,
    line: str,
    description: str,
) -> EffectBuilder:
    """A self keyword/ability grant gated by something `LayerContext` carries
    rather than the board itself - whose turn it is (Skilled Battlecarver's
    "During your turn, ..."), a per-turn fact (Whiplash Wordsmith's "As long
    as an opponent was dealt noncombat damage this turn, ..."; Surveillance
    Phantasm's "As long as you've scried or surveilled this turn, ..."), or a
    per-object one (Ruric Thar's "... as long as they haven't dealt combat
    damage yet").

    Checked at build time, the same choice `_graveyard_card_count_gated_
    self_static_builder` makes and for the identical reason: CR 604.2 has the
    effect active exactly while the ability's condition holds, and
    `effects_for` reruns on every CR 613.5 computation - built from a fresh
    `LayerContext` each time - so the grant switches off the moment the
    condition stops holding rather than needing a stored `Duration`.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        if not condition(source, context):
            return []
        return [
            ContinuousEffect(
                description=f"{source.name}: has {ability} {description}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=_only(source.id),
                modification=grant_keyword(ability),
            )
            for ability in granted
        ]

    return builder


def _during_your_turn_if_equipped_grant_builder(granted: list[str], *, line: str) -> EffectBuilder:
    """`_SELF_DURING_YOUR_TURN_IF_EQUIPPED_KEYWORD_GRANT_RE`'s shape: the turn
    is read at build time off `LayerContext.active_player` (the board is
    rebuilt every CR 613.5 computation), the equipped test live off the board
    (`SelfIfAttachedCount`, at least one Equipment attached, CR 301.5)."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        if context.active_player != source.controller:
            return []
        return [
            ContinuousEffect(
                description=f"{source.name}: has {ability} while equipped during your turn",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=SelfIfAttachedCount(card_id=source.id, subtype="equipment", threshold=1),
                modification=grant_ability(ability),
            )
            for ability in granted
        ]

    return builder


def _per_color_keyword_grant_builder(
    grants: list[tuple[str, Color]], *, line: str
) -> EffectBuilder:
    """`_PER_COLOR_KEYWORD_GRANT_RE`'s shape - Scion of Draco's five
    colour-conditioned grants.

    One layer 6 effect (CR 613.1f) per clause, each selecting only the
    creatures of that colour. The condition is part of *what the effect applies
    to*, not a duration: CR 611.3a says a static ability's effect "isn't
    'locked in'; it applies at any given moment to whatever its text
    indicates", so a creature that becomes blue later is warded by the hexproof
    clause from that moment, with no new effect created.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=f"{source.name}: your {color.value} creatures have {keyword}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=creatures_controlled_by_with_color(source.controller, color),
                modification=grant_keyword(keyword),
            )
            for keyword, color in grants
        ]

    return builder


def _permanents_with_counters_ward_builder(cost: str, *, line: str) -> EffectBuilder:
    """`_PERMANENTS_WITH_COUNTERS_WARD_RE`'s shape - Innkeeper's Talent at
    level 2.

    Layer 6 (CR 613.1f). Granted through `grant_ability_instance`, not
    `grant_ability`: ward is a triggered ability (CR 702.21a) with no
    redundancy clause of its own, so two sources granting it give the permanent
    two of them (CR 113.2c), each triggering separately.

    Whether this ability is live at all is the Class's own question, not this
    shape's - `effects_for` reads `CardState.class_ability_text` (CR 716.2a),
    so a level-1 Innkeeper's Talent never offers this sentence here.
    """

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        return [
            ContinuousEffect(
                description=f"{source.name}: your permanents with counters have ward {cost}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=permanents_controlled_by_with_counters(source.controller),
                modification=grant_ability_instance(f"Ward {cost}"),
            )
        ]

    return builder


def _split_protection_qualities(raw: str) -> list[str]:
    """ "black and from red" -> ["black", "red"] (CR 702.16g).

    The same split `models/game.py`'s `protection_qualities` runs on an
    ordinary printed "protection from A and from B" line - kept as its own
    small copy here rather than imported, since `models/game.py` already
    imports this module and a reverse import would cycle.
    """
    return [part.strip() for part in re.split(r"\s+and from\s+", raw, flags=re.IGNORECASE)]


def _parse_board_gated_group_sentence(sentence: str) -> EffectBuilder | None:
    """ "As long as you control ten or more lands, creatures you control get
    +2/+2." (Fecund Greenshell, read with `resolve_cards`) - a group shape with
    a whole-board condition printed in front of it.

    The condition is not a `Duration`. CR 604.2: a static ability's continuous
    effects "are active as long as the permanent with the ability remains on
    the battlefield and has the ability", and CR 611.3a adds that such an
    effect "isn't 'locked in'; it applies at any given moment to whatever its
    text indicates" - so the count is taken off the computed board every time
    CR 613.5 recomputes it, and the anthem is simply absent while the count is
    short. `_graveyard_card_types_gated_self_static_builder` makes the same
    choice for delirium; this one can go further and keep the test inside the
    `Selector`, because the board a `Selector` is handed is the whole board.

    Only the two group shapes are gated here. A gate in front of anything else
    fails the parse and falls through to `looks_like_unparsed_layer_effect`
    rather than being quietly dropped.
    """
    match = _BOARD_COUNT_GATE_RE.fullmatch(sentence)
    if match is None:
        return None
    threshold = parse_count(match.group("count"), article=False)
    card_type = _card_type_word(match.group("subject"))
    if threshold is None or card_type is None:
        return None
    gate = CreatureQualifiers(
        gate_card_type=card_type,
        gate_threshold=threshold,
        gate_words=f"as long as you control {match.group('count').lower()} or more "
        f"{match.group('subject').lower()}, ",
    )
    rest = match.group("rest").strip()
    if anthem := _ANTHEM_RE.fullmatch(rest):
        return _anthem_builder(
            int(anthem.group("power")),
            int(anthem.group("toughness")),
            other=anthem.group("other") is not None,
            whose=anthem.group("whose").lower(),
            line=sentence,
            qualifiers=qualifiers_from_subject(anthem, gate),
        )
    if grant := _INDEFINITE_KEYWORD_GRANT_RE.fullmatch(rest):
        keywords = _split_and_validate_keywords(grant.group("keywords"))
        if keywords is None:
            return None
        return _indefinite_keyword_grant_builder(
            keywords,
            other=grant.group("other") is not None,
            whose=grant.group("whose").lower(),
            line=sentence,
            qualifiers=qualifiers_from_subject(grant, gate),
        )
    return None


#: The rest of a designation-gated self static: "Ori gets +1/+0 and has
#: vigilance." / "Oin gets +1/+0 and has haste." (self-normalised to "this
#: permanent" before this is reached, CR 201.5) - a self pump (CR 613.4c) and
#: any grants (CR 613.1f), the shape `_LIFE_GATED_SELF_STATIC_LEADING_RE`'s own
#: tail reads behind a life total.
_GATED_SELF_PUMP_RE = re.compile(
    r"^(?:this (?:creature|permanent|token)|it) "
    r"(?:gets (?P<power>[+-]\d+)/(?P<toughness>[+-]\d+)(?P<rest>.*?)|(?P<grant_only>has .+?))\.?$",
    re.IGNORECASE,
)


def _parse_designation_gated_sentence(
    sentence: str, condition: str, rest: str
) -> EffectBuilder | None:
    """ "As long as you have an enduring story, `<static>`." (Fili the
    Pathfinder's anthem, Ori, Keeper of Songs' and Oin the Brave's self pump
    and keyword, Thorin Oakenshield's ward grant) - any static this module
    reads, active only while its controller has the designation (CR 604.2,
    CR 702.195b). Asked at build time off `LayerContext.designation_holds`,
    the same choice every other context gate here makes: `effects_for` reruns
    on every CR 613.5 computation, so the effect is on exactly while the
    designation is held (CR 611.3a).

    `rest` is read by `_parse_layer_sentence` itself, so the gate adds no
    shape of its own beyond the self pump `_GATED_SELF_PUMP_RE` names; each
    effect's `source_ability` is pointed back at the whole printed line, the
    one `_still_exists` (CR 613.6) finds on the permanent.
    """

    def holds(source: CardState, context: LayerContext) -> bool:
        return context.designation_holds(condition, source.controller)

    if match := _GATED_SELF_PUMP_RE.fullmatch(rest):
        grant_only = match.group("grant_only")
        if grant_only is not None:
            granted = _split_gated_grants(grant_only)
            power = toughness = 0
        else:
            granted = _split_gated_grants(match.group("rest") or "")
            power, toughness = int(match.group("power")), int(match.group("toughness"))
        if granted is None:
            return None
        return _context_gated_self_pump_builder(
            holds, power, toughness, granted, line=sentence, description=f"while {condition}"
        )
    inner = _parse_layer_sentence(rest)
    if inner is None:
        return None

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        if not holds(source, context):
            return []
        line = _source_line_for(source, sentence)
        return [
            effect.model_copy(update={"source_ability": line})
            if effect.source_id == source.id
            else effect
            for effect in inner(source, timestamp, targets, context)
        ]

    return builder


#: "`<subject>` gets an additional -3/-3 until end of turn if `<condition>`" -
#: a layer sentence with a trailing "if" rider (Faerie Fencing: "That creature
#: gets an additional -3/-3 until end of turn if you controlled a Faerie as
#: you cast this spell."). The subject is either a "target ..." phrase or the
#: anaphor back to the instruction before it; the anaphor is read as a
#: "target creature" stand-in, the same recognise-only rewrite
#: `machines/effects/text._RIDER_LAYER_SUBJECT_RE` makes - the objects it
#: applies to are handed in as `targets`, never derived from the wording.
_IF_RIDER_ANAPHOR_SUBJECT_RE = re.compile(
    r"^(?:that (?:creature|permanent|token)|it|they|those creatures) (?=gets? |gains? )",
    re.IGNORECASE,
)


def _parse_if_gated_layer_sentence(sentence: str) -> EffectBuilder | None:
    """`_IF_RIDER_ANAPHOR_SUBJECT_RE`'s shape, or `None`.

    The sentence minus its "if `<condition>`" tail must itself be a layer
    shape (`_parse_layer_sentence_ungated`), and the condition one of
    `machines/conditions/cast_record.py`'s own (`reads_cast_record`): how the
    spell was cast and paid for - "as you cast this spell", "was kicked".
    CR 608.2c: the rider is part of the same one-shot instruction, so it is
    asked once, as the effect is created - `LayerContext.condition_holds`,
    which for those reads the spell's own `CastRecord` (CR 601.2i), the fact
    locked as it was cast, never the board as it resolves. An unreadable
    condition parses to `None` here, so the sentence fails closed as before.
    """

    text = sentence.strip().rstrip(".")
    for found in re.finditer(r" if ", text):
        body, condition = text[: found.start()], text[found.end() :].strip()
        if not reads_cast_record(condition):
            continue
        body = _IF_RIDER_ANAPHOR_SUBJECT_RE.sub("Target creature ", body, count=1)
        base = _parse_layer_sentence_ungated(body + ".")
        if base is not None:
            return _if_gated_builder(base, condition)
    return None


def _if_gated_builder(base: EffectBuilder, condition: str) -> EffectBuilder:
    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        if context.condition_holds is None or not context.condition_holds(condition, source):
            return []
        return base(source, timestamp, targets, context)

    return builder


@functools.lru_cache(maxsize=16384)
def _parse_layer_sentence(sentence: str) -> EffectBuilder | None:
    """`_parse_layer_sentence_ungated`, then - for a sentence that is none of
    those shapes - `_parse_if_gated_layer_sentence`'s trailing "if" rider, then
    `_parse_protection_static` (the hexproof / shroud / protection grants own
    their "as long as" conditions too), `conditional_statics`' "as long as" /
    "during your turn" template, the attached compound grant, and the gated
    self static."""
    from ..attacking_statics import parse_gated_self_static
    from ..ep02_r3_static_pumps import parse_static_pump
    from .conditional_statics import parse_conditional_static

    return (
        _parse_layer_sentence_ungated(sentence)
        or _parse_if_gated_layer_sentence(sentence)
        or _parse_protection_static(sentence)
        or parse_conditional_static(sentence)
        or parse_attached_compound_grant(sentence)
        or parse_gated_self_static(sentence)
        or parse_static_pump(sentence)
    )


def _parse_protection_static(sentence: str) -> EffectBuilder | None:
    """`machines/protection_statics.py`'s "<group> have hexproof / shroud /
    protection from <quality>" shapes (CR 702.11, CR 702.18, CR 702.16), tried
    after the ungated and "if"-gated shapes so each of those keeps its reading.
    Imported lazily: that module imports this package."""
    lowered = sentence.lower()
    if "hexproof" not in lowered and "shroud" not in lowered and "protection from" not in lowered:
        return None
    from ..protection_statics import parse_protection_grant

    return parse_protection_grant(sentence)


@functools.lru_cache(maxsize=16384)
def _parse_layer_sentence_ungated(sentence: str) -> EffectBuilder | None:
    """One of the generalised shapes below, or `None` if this is not one of them.

    `sentence` is normalised for a duration-first opening
    (`_normalize_duration_first`) before any shape is tried, so "Until end of
    turn, target creature gets +4/+4" reads the same as "Target creature gets
    +4/+4 until end of turn."
    """
    sentence = _strip_ability_word(_normalize_duration_first(sentence))
    from .other_statics import parse_other_static_sentence

    if (other_static := parse_other_static_sentence(sentence)) is not None:
        return other_static
    if (match := _LEADING_GRAVEYARD_COUNT_GATED_SELF_STATIC_RE.fullmatch(sentence)) and (
        leading_gated := _leading_graveyard_count_gated_builder(match, line=sentence)
    ) is not None:
        # A qualifier this does not read ("permanent cards", descend's own
        # count) falls through to the readers below.
        return leading_gated
    if (match := _ATTACKING_TOKENS_KEYWORD_GRANT_RE.fullmatch(sentence)) and (
        attacking_keywords := _split_and_validate_keywords(match.group("keywords"))
    ) is not None:
        return _attacking_tokens_keyword_grant_builder(
            attacking_keywords, creatures_only=match.group("creature") is not None, line=sentence
        )
    # `machines/attacking_statics.py`: "Attacking creatures you control have
    # `<keywords>`."/"Attacking `<subtype>`s you control have `<keywords>`." -
    # imported here, lazily, rather than at module scope, because that module
    # imports `AttackingGroupControlledBy`/`grant_ability`/etc. *from* this
    # one; importing it back at this module's own top level would be a cycle.
    from ..attacking_statics import parse_attacking_group_keyword_grant

    if (opponents_lose := parse_opponents_lose_keyword(sentence)) is not None:
        return opponents_lose
    attacking_group = parse_attacking_group_keyword_grant(sentence)
    if attacking_group is not None:
        return attacking_group
    # `machines/attacking_statics.py`: "Other tapped creatures you control
    # have `<keywords>`." - the tapped-status twin of the attacking-status
    # grant just above, imported lazily for the identical reason.
    from ..attacking_statics import parse_tapped_group_keyword_grant

    tapped_group = parse_tapped_group_keyword_grant(sentence)
    if tapped_group is not None:
        return tapped_group
    if (
        "enters as" in sentence
        or "face-down creatures" in sentence
        or "exiled card" in sentence
        or ("your choice of" in sentence or "turned face down" in sentence)
        or "chosen creature gets" in sentence
    ):
        from .enters_forms import parse_entering_form_sentence

        if (entering_form := parse_entering_form_sentence(sentence)) is not None:
            return entering_form
    if match := _CHOSEN_PARITY_KEYWORD_GRANT_RE.fullmatch(sentence):
        parity_keywords = _split_and_validate_keywords(match.group("keywords"))
        if parity_keywords is None:
            return None
        return _chosen_parity_keyword_grant_builder(
            parity_keywords, without=match.group("without").lower() == "without", line=sentence
        )
    from ..attacking_statics import parse_keyword_filtered_group_keyword_grant

    keyword_filtered_group = parse_keyword_filtered_group_keyword_grant(sentence)
    if keyword_filtered_group is not None:
        return keyword_filtered_group
    if match := _ALL_CREATURES_KEYWORD_GRANT_RE.fullmatch(sentence):
        all_creatures_keywords = _split_and_validate_keywords(match.group("keywords"))
        grant_subtype = match.group("subtype")
        if all_creatures_keywords is None or (
            grant_subtype is not None and grant_subtype.lower() not in subtype_vocabulary()
        ):
            return None
        return _all_creatures_keyword_grant_builder(
            all_creatures_keywords, line=sentence, subtype=grant_subtype
        )
    if (gated := split_as_long_as(sentence)) is not None:
        return _parse_designation_gated_sentence(sentence, *gated)
    if _BOARD_COUNT_GATE_RE.fullmatch(sentence):
        return _parse_board_gated_group_sentence(sentence)
    self_becomes_creature_with_pt = _parse_self_becomes_creature_with_pt_ability(sentence)
    if self_becomes_creature_with_pt is not None:
        return self_becomes_creature_with_pt
    # `machines/animation.py`: "This Vehicle becomes an artifact creature until
    # end of turn." - imported lazily for the same cycle reason as
    # `machines/attacking_statics.py` above.
    from ..animation import parse_self_becomes_artifact_creature

    self_becomes_artifact_creature = parse_self_becomes_artifact_creature(sentence)
    if self_becomes_artifact_creature is not None:
        return self_becomes_artifact_creature
    if match := _KEYWORD_GRANT_FOR_AS_LONG_RE.fullmatch(sentence):
        for_as_long_keywords = _split_and_validate_keywords(match.group("keywords"))
        if for_as_long_keywords is None:
            return None
        return _keyword_grant_for_as_long_builder(
            for_as_long_keywords, while_controlled=match.group("controls") is not None
        )
    if match := _TARGET_AND_SAME_NAME_PUMP_RE.fullmatch(sentence):
        return _target_and_same_name_pump_builder(
            int(match.group("power")), int(match.group("toughness"))
        )
    if match := _TARGETED_LOSES_ALL_ABILITIES_RE.fullmatch(sentence):
        return _targeted_loses_all_abilities_builder(until_eot=match.group("until_eot") is not None)
    if _SELF_OR_TARGET_CANT_BE_BLOCKED_EOT_RE.fullmatch(sentence):
        return _cant_be_blocked_until_eot_builder()
    if match := _PUMP_RE.fullmatch(sentence):
        power_raw = match.group("power") or match.group("power2")
        toughness_raw = match.group("toughness") or match.group("toughness2")
        keyword_text = match.group("keyword") or match.group("keyword2")
        granted: list[str] = []
        if keyword_text is not None:
            validated = _split_and_validate_keywords(keyword_text)
            if validated is None:
                return None
            granted = validated
        until_next_turn = match.group("duration").strip().lower() == "until your next turn"
        if power_raw.lstrip("+-").lower() == "x" or toughness_raw.lstrip("+-").lower() == "x":
            where_x = match.group("where_x")
            if where_x is None or not _THAT_CREATURES_POWER_RE.fullmatch(where_x.strip()):
                return None
            power_sign = -1 if power_raw.startswith("-") else 1
            toughness_sign = -1 if toughness_raw.startswith("-") else 1
            return _pump_and_keyword_per_target_power_builder(power_sign, toughness_sign, granted)
        power, toughness = int(power_raw), int(toughness_raw)
        return _pump_and_keyword_builder(power, toughness, granted, until_next_turn=until_next_turn)
    if match := _SUBTYPE_TARGET_PUMP_RE.fullmatch(sentence):
        if canonical_subtype(match.group("subtype")) is None:
            # Not a real creature type (CR 205.3m) - a differently-shaped
            # sentence that merely happens to share this skeleton, left for
            # whatever reader actually owns it rather than mis-built here.
            return None
        subtype_keywords: list[str] = []
        if match.group("keywords") is not None:
            subtype_validated = _split_and_validate_keywords(match.group("keywords"))
            if subtype_validated is None:
                return None
            subtype_keywords = subtype_validated
        subtype_until_next_turn = match.group("duration").strip().lower() == "until your next turn"
        return _pump_and_keyword_builder(
            int(match.group("power")),
            int(match.group("toughness")),
            subtype_keywords,
            until_next_turn=subtype_until_next_turn,
        )
    if match := _PUMP_AND_QUOTED_GRANT_RE.fullmatch(sentence):
        granted_keywords: list[str] = []
        if match.group("keywords") is not None:
            validated = _split_and_validate_keywords(match.group("keywords"))
            if validated is None:
                return None
            granted_keywords = validated
        # The Pride of Hull Clade: the quoted ability and "can attack as though
        # it didn't have defender" are separate layer 6 grants (CR 613.1f); the
        # comma that closes the quote in "... equal to its toughness,\" and ..."
        # is list punctuation, not part of the granted ability.
        granted_line = match.group("granted").strip()
        if match.group("no_defender") is not None:
            return _pump_and_keyword_builder(
                int(match.group("power")),
                int(match.group("toughness")),
                [*granted_keywords, granted_line.rstrip(",.") + ".", ATTACK_WITHOUT_DEFENDER_TEXT],
            )
        return _pump_and_keyword_builder(
            int(match.group("power")),
            int(match.group("toughness")),
            [*granted_keywords, granted_line],
        )
    if match := _KEYWORDS_AND_QUOTED_GRANT_RE.fullmatch(sentence):
        quoted_keywords = _split_and_validate_keywords(match.group("keywords"))
        if quoted_keywords is None:
            return None
        return _keyword_grant_builder([*quoted_keywords, match.group("granted").strip()])
    if match := _SELF_PUMP_PER_GRAVEYARD_CARD_RE.fullmatch(sentence):
        words = re.split(r",\s*|\s+and\s+", match.group("qualifier"))
        card_types = [_card_type_word(word) for word in words]
        if any(card_type is None for card_type in card_types):
            return None
        return _self_pump_per_graveyard_card_builder(
            int(match.group("power")),
            int(match.group("toughness")),
            [card_type for card_type in card_types if card_type is not None],
        )
    if match := _SELF_PUMP_PER_FULL_GRAVEYARD_RE.fullmatch(sentence):
        threshold = parse_count(match.group("threshold"), article=False)
        if not threshold:
            return None
        return _self_pump_per_full_graveyard_builder(
            int(match.group("power")), int(match.group("toughness")), threshold, line=sentence
        )
    if match := _SELF_PUMP_PER_GRAVEYARD_CARD_BATCH_RE.fullmatch(sentence):
        batch_size = parse_count(match.group("batch"), article=False)
        if not batch_size:
            return None
        return _self_pump_per_graveyard_card_batch_builder(
            int(match.group("power")), int(match.group("toughness")), batch_size
        )
    if match := _SELF_PUMP_PER_CONTROLLED_AND_GRAVEYARD_RE.fullmatch(sentence):
        return _self_pump_per_controlled_and_graveyard_builder(
            int(match.group("power")),
            int(match.group("toughness")),
            match.group("qualifier").lower(),
            line=sentence,
        )
    if _CREATURES_ENTERED_THIS_TURN_GROUP_PUMP_RE.fullmatch(sentence):
        return _creatures_entered_this_turn_group_pump_builder(line=sentence)
    if match := _SELF_PUMP_PER_CONTROLLED_PERMANENT_RE.fullmatch(sentence):
        # A card type (the Urza's Saga Construct's "artifact") or a subtype
        # (Outcaster Greenblade's "Desert").
        count = _controlled_count_factory(
            match.group("qualifier"), excludes_self=match.group("other") is not None
        )
        if count is None:
            return None
        return _self_pump_per_controlled_permanent_builder(
            int(match.group("power")),
            int(match.group("toughness")),
            f"{match.group('other') or ''}{match.group('qualifier').lower()}",
            count,
        )
    if match := _R2_SELF_PUMP_GROUP_RE.fullmatch(sentence):
        # EP-02-R2-T7: a qualified group ("legendary creature", "basic Island",
        # "land you control named Wastes").
        group = _r2_group_count_factory(match.group("group"))
        if group is not None:
            return _self_pump_per_controlled_permanent_builder(
                int(match.group("power")),
                int(match.group("toughness")),
                match.group("group").lower(),
                group,
            )
    if match := _ATTACHED_PUMP_PER_OWN_COUNTER_RE.fullmatch(sentence):

        def per_counter(box: str) -> int:
            return 0 if box[1:] == "0" else (1 if box[0] == "+" else -1)

        return _attached_pump_per_own_counter_builder(
            per_counter(match.group("power")),
            per_counter(match.group("toughness")),
            match.group("counter").lower(),
            subject=match.group("attachment").lower(),
            line=sentence,
        )
    if match := _ATTACHED_HAS_AND_GETS_X_RE.fullmatch(sentence):
        value = _cda_value(match.group("count"))
        keywords: list[str] | None = []
        if match.group("keywords") is not None:
            keywords = _split_and_validate_keywords(match.group("keywords"))
        if value is None or value[1] != 0 or keywords is None:
            return None
        return _attached_has_and_gets_x_builder(
            keywords,
            value[0],
            subject=match.group("attachment").lower(),
            line=sentence,
        )
    if (
        " for each " in sentence
        and (zone_pump := attached_pump_per_zone_count(sentence)) is not None
    ):
        return zone_pump
    if match := _ATTACHED_PUMP_PER_CONTROLLED_RE.fullmatch(sentence):
        attached_count = _controlled_count_factory(
            match.group("qualifier"), excludes_self=match.group("other") is not None
        )
        if attached_count is None:
            return None
        return _attached_pump_per_controlled_builder(
            int(match.group("power")),
            int(match.group("toughness")),
            f"{match.group('other') or ''}{match.group('qualifier').lower()}",
            attached_count,
            subject=match.group("attachment").lower(),
            line=sentence,
        )
    if match := _SELF_PUMP_PER_ATTACHED_RE.fullmatch(sentence):
        attached_subtype = _singular_subtype_word(match.group("qualifier"))
        if attached_subtype is None:
            return None
        return _self_pump_per_controlled_permanent_builder(
            int(match.group("power")),
            int(match.group("toughness")),
            f"{match.group('qualifier')} attached",
            lambda username: CountAttachedWithSubtype(subtype=attached_subtype),
        )
    if match := _SELF_PUMP_PER_COLOR_AMONG_RE.fullmatch(sentence):
        count_colors = _colors_among_count_factory(
            match.group("qualifier"), excludes_self=match.group("other") is not None
        )
        if count_colors is None:
            return None
        return _self_pump_per_controlled_permanent_builder(
            int(match.group("power")),
            int(match.group("toughness")),
            f"color among {match.group('other') or ''}{match.group('qualifier').lower()}",
            count_colors,
        )
    if match := _SELF_PUMP_PER_OTHER_CREATURE_NAMED_RE.fullmatch(sentence):
        return _self_pump_per_other_creature_named_builder(
            int(match.group("power")),
            int(match.group("toughness")),
            match.group("name").strip(),
            match.group("you_control") is not None,
            sentence,
        )
    if match := _SELF_PUMP_PER_OTHER_CREATURE_WITH_KEYWORD_RE.fullmatch(sentence):
        keyword = block_exception_keyword(match.group("keyword"))
        if keyword is None:
            return None
        return _self_pump_per_other_creature_with_keyword_builder(
            int(match.group("power")),
            int(match.group("toughness")),
            keyword,
            match.group("scope").lower() == "you control",
            sentence,
        )
    if match := _BECOME_A_COPY_RE.fullmatch(sentence):
        return _become_a_copy_builder(until_eot=bool(match.group("until_eot")))
    if match := _SELF_HAS_COUNTED_TRIGGER_KEYWORD_RE.fullmatch(sentence):
        return _self_has_counted_trigger_keyword_builder(match, sentence)
    if match := _KEYWORD_GRANT_RE.fullmatch(sentence):
        keywords = _split_and_validate_keywords(match.group("keywords"))
        if keywords is None:
            return None
        return _keyword_grant_builder(
            keywords, until_next_turn=match.group("duration").lower() == "until your next turn"
        )
    if " lose" in sentence.lower() and (match := _KEYWORD_LOSS_RE.fullmatch(sentence)):
        keywords = _split_and_validate_keywords(match.group("keywords"))
        if keywords is not None:
            return _keyword_loss_builder(keywords)
    if match := _ANTHEM_PER_COUNT_RE.fullmatch(sentence):
        count = _controlled_count_factory(match.group("each"))
        keywords = (
            _split_and_validate_keywords(match.group("keywords"))
            if match.group("keywords") is not None
            else []
        )
        if count is None or keywords is None:
            return None
        return _anthem_and_keyword_grant_builder(
            int(match.group("power")),
            int(match.group("toughness")),
            keywords,
            other=match.group("other") is not None,
            whose=match.group("whose").lower(),
            line=sentence,
            qualifiers=qualifiers_from_subject(match),
            per=(match.group("each").lower(), count),
        )
    if match := _ANTHEM_AND_KEYWORD_GRANT_RE.fullmatch(sentence):
        keywords = _split_and_validate_keywords(match.group("keywords"))
        if keywords is None:
            return None
        return _anthem_and_keyword_grant_builder(
            int(match.group("power")),
            int(match.group("toughness")),
            keywords,
            other=match.group("other") is not None,
            whose=match.group("whose").lower(),
            line=sentence,
            qualifiers=qualifiers_from_subject(match),
        )
    if match := _ENCHANTED_ANTHEM_RE.fullmatch(sentence):
        return _anthem_builder(
            int(match.group("power")),
            int(match.group("toughness")),
            other=match.group("other") is not None,
            whose=match.group("whose").lower(),
            line=sentence,
            qualifiers=qualifiers_from_subject(match).model_copy(update={"enchanted": True}),
        )
    if match := (_ANTHEM_RE.fullmatch(sentence) or _EACH_ANTHEM_RE.fullmatch(sentence)):
        return _anthem_builder(
            int(match.group("power")),
            int(match.group("toughness")),
            other=match.group("other") is not None,
            whose=match.group("whose").lower(),
            line=sentence,
            qualifiers=qualifiers_from_subject(match),
        )
    if match := _MASS_PUMP_UNTIL_EOT_RE.fullmatch(sentence):
        keywords: list[str] = []
        keyword_text = (
            match.group("keywords")
            or match.group("keywords_after")
            or match.group("keywords_quoted")
            or match.group("keywords_granted")
        )
        if keyword_text is not None:
            validated = _split_and_validate_keywords(keyword_text)
            if validated is None:
                return None
            keywords = validated
        if (granted := match.group("granted") or match.group("granted_only")) is not None:
            keywords = [*keywords, granted.strip()]
        power_text = (
            match.group("power") or match.group("power_only") or match.group("power_quoted")
        )
        toughness_text = (
            match.group("toughness")
            or match.group("toughness_only")
            or match.group("toughness_quoted")
        )
        if power_text is None and not keywords:
            return None
        power = int(power_text) if power_text is not None else None
        toughness = int(toughness_text) if toughness_text is not None else None
        return _mass_pump_until_eot_builder(
            power,
            toughness,
            keywords,
            until_next_turn=match.group("duration").lower() == "until your next turn",
        )
    if match := _DURING_YOUR_TURN_MULTI_TYPE_KEYWORD_GRANT_RE.fullmatch(sentence):
        card_type1 = _card_type_word(match.group("type1"))
        card_type2 = _card_type_word(match.group("type2"))
        keywords = _split_and_validate_keywords(match.group("keywords"))
        if card_type1 is None or card_type2 is None or keywords is None:
            return None
        return _during_your_turn_multi_type_keyword_grant_builder(
            (card_type1, card_type2),
            keywords,
            line=sentence,
            during_your_turn=match.group("your_turn") is not None,
        )
    if match := _INDEFINITE_KEYWORD_GRANT_RE.fullmatch(sentence):
        keywords = _split_and_validate_keywords(match.group("keywords"))
        if keywords is None:
            return None
        return _indefinite_keyword_grant_builder(
            keywords,
            other=match.group("other") is not None,
            whose=match.group("whose").lower(),
            line=sentence,
            qualifiers=qualifiers_from_subject(match),
        )
    if match := _GROUP_BASE_PT_AND_TYPE_RE.fullmatch(sentence):
        group_subtypes: list[str] = []
        if match.group("subtypes") is not None:
            read_subtypes = _plural_creature_type_words(match.group("subtypes"))
            if read_subtypes is None:
                return None
            group_subtypes = read_subtypes
        return _group_base_pt_and_type_builder(
            int(match.group("power")),
            int(match.group("toughness")),
            group_subtypes,
            other=match.group("other") is not None,
            whose=match.group("whose").lower(),
            line=sentence,
            qualifiers=qualifiers_from_subject(match),
        )
    if match := _INDEFINITE_KEYWORD_AND_QUOTED_GRANT_RE.fullmatch(sentence):
        keywords = _split_and_validate_keywords(match.group("keywords"))
        granted_line = match.group("granted").strip()
        if keywords is None or not granted_line:
            return None
        return _indefinite_keyword_grant_builder(
            [*keywords, granted_line],
            other=match.group("other") is not None,
            whose=match.group("whose").lower(),
            line=sentence,
            qualifiers=qualifiers_from_subject(match),
        )
    if match := _EACH_INDEFINITE_KEYWORD_GRANT_RE.fullmatch(sentence):
        keywords = _split_and_validate_keywords(match.group("keywords"))
        if keywords is None:
            return None
        return _indefinite_keyword_grant_builder(
            keywords,
            other=match.group("other") is not None,
            whose=match.group("whose").lower(),
            line=sentence,
            qualifiers=qualifiers_from_subject(match),
        )
    if match := _OTHER_TRANSFORMED_PERMANENTS_KEYWORD_GRANT_RE.fullmatch(sentence):
        keywords = _split_and_validate_keywords(match.group("keywords"))
        if keywords is None:
            return None
        return _other_transformed_permanents_keyword_grant_builder(keywords, line=sentence)
    if match := _GROUP_ATTACK_WITHOUT_DEFENDER_RE.fullmatch(sentence):
        return _indefinite_keyword_grant_builder(
            [ATTACK_WITHOUT_DEFENDER_TEXT],
            other=match.group("other") is not None,
            whose=match.group("whose").lower(),
            line=sentence,
            qualifiers=qualifiers_from_subject(match),
        )
    if match := _INDEFINITE_KEYWORD_AND_PROTECTION_GRANT_RE.fullmatch(sentence):
        keywords: list[str] = []
        if match.group("keywords") is not None:
            validated = _split_and_validate_keywords(match.group("keywords"))
            if validated is None:
                return None
            keywords = validated
        qualities = _split_protection_qualities(match.group("qualities"))
        abilities = keywords + [f"Protection from {quality}" for quality in qualities]
        return _indefinite_keyword_grant_builder(
            abilities,
            other=match.group("other") is not None,
            whose=match.group("whose").lower(),
            line=sentence,
        )
    if _MASS_BECOMES_ARTIFACT_CREATURES_RE.fullmatch(sentence):
        return _becomes_creature_type_with_base_pt_builder(
            (), (), None, None, loses_abilities=False, artifact_creature=True
        )
    if match := _MASS_BECOMES_SIZED_ARTIFACT_CREATURES_RE.fullmatch(sentence):
        return _becomes_creature_type_with_base_pt_builder(
            (),
            (),
            int(match.group("p1") or match.group("p2")),
            int(match.group("t1") or match.group("t2")),
            loses_abilities=False,
            artifact_creature=True,
        )
    if match := _BASE_PT_SET_RE.fullmatch(sentence) or _MASS_BASE_PT_SET_RE.fullmatch(sentence):
        return _base_pt_set_builder(int(match.group("power")), int(match.group("toughness")))
    if match := _BASE_PT_SET_AND_TYPE_RE.fullmatch(sentence):
        subtypes: list[str] = []
        if match.group("subtypes") is not None:
            read = _creature_type_words(match.group("subtypes"))
            if read is None:
                return None
            subtypes = read
        granted_keywords: list[str] = []
        for keyword_list in match.group("early_keywords", "keywords"):
            if keyword_list is None:
                continue
            validated_keywords = _split_and_validate_keywords(keyword_list)
            if validated_keywords is None:
                return None
            granted_keywords += validated_keywords
        return _base_pt_set_and_type_builder(
            int(match.group("power")),
            int(match.group("toughness")),
            subtypes,
            every_creature_type=match.group("every") is not None,
            replaces=match.group("every") is None and match.group("addition") is None,
            keywords=granted_keywords,
        )
    if match := _GAINS_OR_LOSES_ALL_CREATURE_TYPES_RE.fullmatch(sentence):
        return _gains_or_loses_all_creature_types_builder(
            gains=match.group("verb").lower() == "gains"
        )
    if match := _BECOMES_CREATURE_WITH_MANA_VALUE_PT_RE.fullmatch(sentence):
        extra_type = _OTHER_PERMANENT_TYPE_WORDS.get(match.group("extra_type").lower())
        if extra_type is None:
            return None
        return _becomes_creature_with_mana_value_pt_builder(extra_type)
    if _GAIN_CONTROL_UNTIL_EOT_RE.fullmatch(sentence):
        return _gain_control_until_eot_builder()
    if match := _BECOMES_COLOR_RE.fullmatch(sentence):
        color_word = match.group("color").lower()
        return _becomes_color_builder(
            *(
                tuple(_COLOR_WORDS.values())
                if color_word == "all colors"
                else (_COLOR_WORDS[color_word],)
            ),
            until_eot=bool(match.group("until_eot")),
        )
    if match := _BECOMES_CREATURE_TYPE_WITH_BASE_PT_RE.fullmatch(sentence):
        artifact = match.group("artifact") is not None
        creature = match.group("creature") is not None
        raw_subtypes = (
            match.group("artifact_types")
            if artifact
            else match.group("creature_types")
            if creature
            else match.group("subtype")
        ).strip()
        subtypes = _creature_type_words(raw_subtypes) if raw_subtypes else []
        if subtypes is None or (not artifact and not subtypes):
            return None
        keywords = (
            _split_and_validate_keywords(match.group("keywords"))
            if match.group("keywords") is not None
            else []
        )
        if keywords is None:
            return None
        if match.group("with_abilities") is not None:
            listed = _with_ability_list(match.group("with_abilities"))
            if listed is None:
                return None
            keywords = [*listed, *keywords]
        color = match.group("color")
        colors = tuple(_COLOR_WORDS[word] for word in color.lower().split(" and ")) if color else ()
        if match.group("each") is not None:
            power = toughness = int(match.group("each")) + int(match.group("plus") or 0)
        else:
            power, toughness = int(match.group("power")), int(match.group("toughness"))
        # A durationless form only ever stands for itself as a resolving
        # instruction when something marks it as one - a target, or an
        # activated ability's own self-reference (the battlefield sweep never
        # reads an activated ability's body, `static_only`), so no static
        # ability is ever read here (CR 611.3).
        return _becomes_creature_type_with_base_pt_builder(
            tuple(subtypes),
            colors,
            power,
            toughness,
            loses_abilities=match.group("loses") is not None
            or match.group("loses_after") is not None,
            artifact_creature=artifact,
            creature_card_type=creature,
            keywords=tuple(keywords),
            until_eot=match.group("until_eot") is not None,
        )
    if match := _BECOMES_CREATURE_TYPE_WITH_QUOTED_ABILITIES_RE.fullmatch(sentence):
        quoted_subtypes = _creature_type_words(match.group("subtype"))
        if not quoted_subtypes:
            return None
        quoted = tuple(re.findall(r'"([^"]+)"', match.group("quoted")))
        has_pt = match.group("power") is not None
        return _becomes_creature_type_with_base_pt_builder(
            tuple(quoted_subtypes),
            (),
            int(match.group("power")) if has_pt else None,
            int(match.group("toughness")) if has_pt else None,
            loses_abilities=False,
            keywords=quoted,
            until_eot=False,
        )
    if match := _BECOMES_CREATURE_TYPE_WITH_ABILITIES_RE.fullmatch(sentence):
        with_subtypes = _creature_type_words(match.group("subtype"))
        with_abilities = _with_ability_list(match.group("abilities"))
        if with_subtypes is None or with_abilities is None:
            return None
        return _becomes_creature_type_with_base_pt_builder(
            tuple(with_subtypes),
            (),
            None,
            None,
            loses_abilities=False,
            keywords=tuple(with_abilities),
            until_eot=match.group("until_eot") is not None,
        )
    if (match := _BECOMES_TYPE_IN_ADDITION_RE.fullmatch(sentence)) and (
        extra_type := _OTHER_PERMANENT_TYPE_WORDS.get(match.group("extra_type").lower())
    ) is not None:
        # A creature type in the slot ("becomes an Avatar in addition to ...",
        # Enter the Avatar State) is `_BECOMES_SUBTYPE_IN_ADDITION_RE`'s
        # sentence, tried next - not a refusal here.
        type_keywords: list[str] = []
        if match.group("keywords") is not None:
            validated_keywords = _split_and_validate_keywords(match.group("keywords"))
            if validated_keywords is None:
                return None
            type_keywords = validated_keywords
        return _becomes_type_in_addition_builder(extra_type, type_keywords)
    if match := _BECOMES_SUBTYPE_IN_ADDITION_RE.fullmatch(sentence):
        subtypes = _creature_type_words(match.group("subtypes"))
        keywords = (
            _split_and_validate_keywords(match.group("keywords"))
            if match.group("keywords") is not None
            else []
        )
        if subtypes is not None and keywords is not None:
            duration = (
                Duration.UNTIL_END_OF_TURN if match.group("until_eot") else Duration.INDEFINITE
            )
            return _becomes_subtype_in_addition_builder(subtypes, keywords, duration)
    if (match := _BECOMES_CREATURE_TYPE_RE.fullmatch(sentence)) and (
        replaced := _creature_type_words(match.group("subtypes"))
    ) is not None:
        return _becomes_subtype_in_addition_builder(
            replaced,
            [],
            Duration.UNTIL_END_OF_TURN if match.group("until_eot") else Duration.INDEFINITE,
            replaces=True,
        )
    if match := _SELF_BECOMES_TYPE_UNTIL_NEXT_TURN_RE.fullmatch(sentence):
        extra_type = _card_type_word(match.group("extra_type"))
        if extra_type is None:
            return None
        return _self_becomes_type_until_next_turn_builder(extra_type, match.group("ability"))
    if (animation := _parse_animation_sentence(sentence)) is not None:
        return animation
    if (builder := _parse_static_layer_sentence(sentence)) is not None:
        return builder

    if (builder := _parse_pump_and_type_change(sentence)) is not None:
        return builder

    return parse_attached_sentence(sentence) or parse_group_quoted_sentence(sentence)


#: CR 701.54e's "your Ring-bearer" as the subject of a static ability - The
#: Ring's own "Your Ring-bearer is legendary and can't be blocked by creatures
#: with greater power." (CR 701.54c). The predicates are read one by one by
#: `_ring_bearer_static_builder`.
_RING_BEARER_STATIC_RE = re.compile(r"^your ring-bearer (?P<predicates>.+?)\.?$", re.IGNORECASE)


def _ring_bearer_static_builder(predicates: str, *, line: str) -> EffectBuilder | None:
    """ "Your Ring-bearer <predicate> [and <predicate>]": "is legendary" is a
    layer 4 supertype addition (CR 613.1d, CR 205.4b), and a "can't be
    blocked ..." restriction is a layer 6 ability the Ring-bearer has (CR
    613.1f) - granted as "This creature can't be blocked ..." so
    `machines/combat.evasion_restriction_refusal` reads it off the
    Ring-bearer's own computed abilities like any printed restriction. Any
    other predicate leaves the whole sentence unread (`None`) rather than
    half-applied.

    Applied to the emblem controller's Ring-bearer as `LayerContext.
    ring_bearers` names it right now - rebuilt on every board computation
    (CR 613.5), so the effect moves the moment the designation does."""
    legendary = False
    grants: list[str] = []
    for predicate in re.split(r"\s+and\s+", predicates.strip()):
        lowered = predicate.strip().lower()
        if lowered == "is legendary":
            legendary = True
        elif lowered.startswith("can't be blocked"):
            grants.append(f"This creature {predicate.strip()}.")
        else:
            return None

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        designation = context.ring_bearers.get(source.controller)
        if designation is None:
            return []
        card_id, stamp = designation
        selector = OnlyThisIncarnation(card_id=card_id, stamp=stamp)
        source_ability = _source_line_for(source, line)
        effects: list[ContinuousEffect] = []
        if legendary:
            effects.append(
                ContinuousEffect(
                    description=f"{source.name}: your Ring-bearer is legendary (CR 701.54c)",
                    layer=Layer.TYPE,
                    timestamp=timestamp,
                    source_id=source.id,
                    source_ability=source_ability,
                    selector=selector,
                    modification=AddSupertype(supertype=Supertype.LEGENDARY),
                )
            )
        effects.extend(
            ContinuousEffect(
                description=f"{source.name}: your Ring-bearer has '{text}' (CR 701.54c)",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                source_id=source.id,
                source_ability=source_ability,
                selector=selector,
                modification=grant_ability(text),
            )
            for text in grants
        )
        return effects

    return builder


#: "<subject> has/have all activated abilities of all <pile>." (CR 613.1f) -
#: the whole family of printed ability-copying statics:
#:
#: - Agatha's Soul Cauldron: "Creatures you control with +1/+1 counters on
#:   them have all activated abilities of all creature cards exiled with
#:   <this>." (read after its own name became "this permanent");
#: - Patchwork Crawler / Dark Impostor: "This creature has all activated
#:   abilities of all creature cards exiled with it."; Myr Welder's "... of all
#:   cards exiled with it." with no card type at all;
#: - Drana and Linvala: "<this> has all activated abilities of all creatures
#:   your opponents control."
#:
#: An exile pile is CR 607.2a's linked pile - only the cards this object's own
#: exile ability put there (`LayerContext.cards_exiled_with`, this incarnation
#: only, CR 400.7); a battlefield pile is read off the board as layer 6 finds
#: it (`GrantActivatedAbilitiesOf`).
_HAS_ALL_ACTIVATED_ABILITIES_RE = re.compile(
    r"^(?:(?P<on_battlefield>as long as this (?:creature|permanent|artifact) is on the "
    r"battlefield), )?"
    r"(?P<subject>this (?:creature|permanent|artifact)|it"
    r"|creatures you control with (?:an? )?(?P<counter>[+-]\d+/[+-]\d+|[a-z]+) counters? on them)"
    r" (?:has|have) all activated abilities of "
    # Scheming Fence: the one permanent chosen as it entered (CR 614.12a),
    # loyalty abilities (CR 606.2) excepted.
    r"(?:(?P<chosen>the chosen permanent)(?P<except_loyalty> except for loyalty abilities)?"
    r"|(?:all )?"
    r"(?:(?:(?P<pile_types>[a-z]+(?:,? (?:and |or )?[a-z]+)*) )?cards exiled with (?:this \w+|it)"
    r"|(?P<the_exiled>the exiled cards?)"
    r"|(?:(?P<graveyard_types>[a-z]+(?:,? (?:and |or )?[a-z]+)*) )?cards in "
    r"(?P<graveyard_whose>your graveyard|all graveyards)"
    r"|(?P<board_types>[a-z]+)(?P<board_whose> your opponents control| you control)?"
    r"(?P<except_mana> except mana abilities)?))\.?$",
    re.IGNORECASE,
)


def all_activated_abilities_grant(sentence: str) -> AllActivatedAbilitiesGrant | None:
    """`sentence` read as an "has all activated abilities of all ..." grant,
    or None. Every card-type word must be one of CR 205.2a's card types."""
    match = _HAS_ALL_ACTIVATED_ABILITIES_RE.fullmatch(sentence.strip())
    if match is None:
        return None
    counter = match.group("counter")
    if counter is not None and not match.group("subject").lower().startswith("creatures"):
        return None

    def types_of(words: str | None) -> tuple[Type, ...] | None:
        if not words:
            return ()
        found = [
            _card_type_word(word)
            for word in re.split(r",\s*|\s+(?:and|or)\s+|\s+", words.strip())
            if word and word.lower() not in {"and", "or"}
        ]
        if any(kind is None for kind in found):
            return None
        return tuple(kind for kind in found if kind is not None)

    graveyard_whose_text = (match.group("graveyard_whose") or "").lower()
    from_graveyard = bool(graveyard_whose_text)
    if match.group("subject").lower() == "it" and match.group("on_battlefield") is None:
        return None
    chosen = match.group("chosen") is not None
    if chosen and counter is not None:
        return None
    from_exile = match.group("board_types") is None and not from_graveyard and not chosen
    except_mana = match.group("except_mana") is not None
    exile_types = types_of(match.group("pile_types"))
    board_types = types_of(match.group("board_types"))
    if exile_types is None or board_types is None:
        return None
    graveyard_types: list[Type] = []
    graveyard_subtypes: list[str] = []
    for word in re.split(
        r",\s*|\s+(?:and|or)\s+|\s+", (match.group("graveyard_types") or "").strip()
    ):
        if not word or word.lower() in {"and", "or"}:
            continue
        kind = _card_type_word(word)
        if kind is not None:
            graveyard_types.append(kind)
            continue
        subtype = canonical_subtype(word)
        if subtype is None:
            return None
        graveyard_subtypes.append(subtype)
    whose_text = (match.group("board_whose") or "").strip().lower()
    whose: Literal["opponents", "you", "any"] = (
        "opponents" if whose_text == "your opponents control" else "you" if whose_text else "any"
    )
    return AllActivatedAbilitiesGrant(
        self_only=counter is None,
        counter_kind=counter,
        from_exile=from_exile,
        exile_types=exile_types,
        board_types=board_types,
        board_whose=whose,
        from_graveyard=from_graveyard,
        graveyard_whose="you" if graveyard_whose_text == "your graveyard" else "any",
        graveyard_types=tuple(graveyard_types),
        graveyard_subtypes=tuple(graveyard_subtypes),
        except_mana=except_mana,
        chosen=chosen,
        except_loyalty=match.group("except_loyalty") is not None,
    )


def _all_activated_abilities_builder(
    grant: AllActivatedAbilitiesGrant, *, line: str
) -> EffectBuilder:
    """Layer 6 (CR 613.1f): one `GrantAbility` per copied line for an exile
    pile, rebuilt with the board (CR 613.5) so a card joining or leaving the
    pile changes what is granted at once; one `GrantActivatedAbilitiesOf` for
    a battlefield pile, which reads the board itself as layer 6 applies it."""

    def builder(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        selector = grant.selector(source)
        if grant.from_graveyard:
            return [
                ContinuousEffect(
                    description=f"{source.name}: grants {text}",
                    layer=Layer.ABILITY,
                    timestamp=timestamp,
                    order=order,
                    source_id=source.id,
                    source_ability=_source_line_for(source, line),
                    selector=selector,
                    modification=grant_ability(text),
                )
                for order, text in enumerate(grant.graveyard_texts(source, context))
            ]
        if not grant.from_exile:
            return [
                ContinuousEffect(
                    description=f"{source.name}: has all activated abilities it names",
                    layer=Layer.ABILITY,
                    timestamp=timestamp,
                    source_id=source.id,
                    source_ability=_source_line_for(source, line),
                    selector=selector,
                    modification=grant.board_modification(source),
                )
            ]
        return [
            ContinuousEffect(
                description=f"{source.name}: grants {text}",
                layer=Layer.ABILITY,
                timestamp=timestamp,
                order=order,
                source_id=source.id,
                source_ability=_source_line_for(source, line),
                selector=selector,
                modification=grant_ability(text),
            )
            for order, text in enumerate(grant.exile_texts(source, context))
        ]

    return builder


@functools.lru_cache(maxsize=16384)
def _parse_static_layer_sentence(sentence: str) -> EffectBuilder | None:
    """`_parse_narrow_static_layer_sentence`, then EP-01 R2 T1's generic group
    subject (`group_grants.py`) - tried last, and also when a narrow shape
    matched the sentence but declined it (a "<subtype>s you control have ..."
    regex reading "Artifacts you control"), so nothing the older shapes read
    changes."""
    from .group_grants import parse_group_static_sentence

    return _parse_narrow_static_layer_sentence(sentence) or parse_group_static_sentence(sentence)


def _parse_narrow_static_layer_sentence(sentence: str) -> EffectBuilder | None:
    """The board-wide and filtered *static* shapes (CR 611.3), split out of
    `_parse_layer_sentence` only to keep either function readable - the two are
    one lookup, tried in this order.

    Every shape here reads a permanent's own printed sentence rather than its
    name, which is the whole of Blood Moon, Harbinger of the Seas, Dryad of the
    Ilysian Grove, Leyline of the Guildpact, Urborg, Yavimaya and Toph.
    """
    from ..counter_effects import parse_static_layer_sentence as counter_static_builder

    if (counter_static := counter_static_builder(sentence)) is not None:
        return counter_static
    if match := _FOR_EACH_CREATURE_MAY_ASSIGN_UNBLOCKED_RE.fullmatch(sentence):
        built = _for_each_creature_may_assign_unblocked_builder(
            match.group("excluded_subtype"), line=sentence
        )
        if built is not None:
            return built
    if ring_bearer := _RING_BEARER_STATIC_RE.fullmatch(sentence):
        return _ring_bearer_static_builder(ring_bearer.group("predicates"), line=sentence)
    if (all_activated := all_activated_abilities_grant(sentence)) is not None:
        return _all_activated_abilities_builder(all_activated, line=sentence)
    if _SELF_PROTECTION_FROM_CHOSEN_COLOR_RE.fullmatch(sentence):
        return _self_protection_from_chosen_color_builder(line=sentence)
    if _SELF_PROTECTION_FROM_OTHER_MANA_VALUE_RE.fullmatch(sentence):
        return _self_protection_from_chosen_number_builder(line=sentence)
    if match := _PAIRED_BOTH_RE.fullmatch(sentence):
        keywords = _split_and_validate_keywords(match["keywords"]) if match["keywords"] else []
        if keywords is not None:
            return _paired_both_builder(
                keywords,
                int(match["p1"] or match["p2"] or 0),
                int(match["t1"] or match["t2"] or 0),
                line=sentence,
            )
    if match := _HEXPROOF_FROM_EACH_OF_ITS_COLORS_RE.fullmatch(sentence):
        return _hexproof_from_each_of_its_colors_builder(
            other=match.group("other") is not None,
            whose=match.group("whose").lower(),
            line=sentence,
        )
    if match := _ATTACHED_IS_THE_CHOSEN_COLOR_RE.fullmatch(sentence):
        return _attached_is_the_chosen_color_builder(
            subject=match.group("attachment").lower(), line=sentence
        )
    if match := _EACH_ANTHEM_PER_OTHER_CREATURE_RE.fullmatch(sentence):
        if match.group("whose").lower() != "you control":
            return None
        return _per_other_creature_anthem_builder(
            int(match.group("power")),
            int(match.group("toughness")),
            other=match.group("other") is not None,
            same_name=match.group("same_name") is not None,
            count_legendary=match.group("count_legendary") is not None,
            line=sentence,
            qualifiers=qualifiers_from_subject(match),
        )
    if match := _NONBASIC_LANDS_ARE_RE.fullmatch(sentence):
        subtype = _BASIC_LAND_TYPE_WORDS[match.group("subtype").lower()]
        return _nonbasic_lands_are_builder(subtype)
    if _LANDS_ARE_EVERY_BASIC_TYPE_RE.fullmatch(sentence):
        return _lands_are_every_basic_type_builder(sentence)
    if match := _EACH_LAND_IS_RE.fullmatch(sentence):
        subtype = _BASIC_LAND_TYPE_WORDS[match.group("subtype").lower()]
        return _each_land_is_builder(subtype, sentence)
    if (self_type_grant := _self_type_grant(sentence)) is not None:
        return self_type_grant
    if match := _CREATURES_CONTROLLED_NOT_OWNED_ARE_RE.fullmatch(sentence):
        word = canonical_subtype(match.group("subtype"))
        if word is None:
            return None
        return _creatures_controlled_not_owned_are_builder(word.title(), line=sentence)
    if match := _BOARD_WIDE_TYPE_GRANT_RE.fullmatch(sentence):
        subject = _card_type_word(match.group("subject"))
        granted = _card_type_word(match.group("granted"))
        if subject is None or granted is None:
            return None
        return _board_wide_type_grant_builder(
            subject,
            granted,
            nontoken=match.group("nontoken") is not None,
            line=sentence,
        )
    if match := _CREATURE_WITH_COUNTER_KEYWORD_GRANT_RE.fullmatch(sentence):
        keywords = _split_and_validate_keywords(match.group("keywords"))
        if keywords is None:
            return None
        return _counter_gated_keyword_grant_builder(
            match.group("counter"),
            keywords,
            other=match.group("other") is not None or match.group("other_plural") is not None,
            line=sentence,
        )
    if match := _LANDS_KEYWORD_GRANT_RE.fullmatch(sentence):
        keywords = _split_and_validate_keywords(match.group("keywords"))
        if keywords is None:
            return None
        return _lands_keyword_grant_builder(keywords, line=sentence)
    if match := _CHOSEN_TYPE_ANTHEM_RE.fullmatch(sentence):
        chosen_type_keywords: list[str] = []
        if match.group("keywords") is not None:
            validated = _split_and_validate_keywords(match.group("keywords"))
            if validated is None:
                return None
            chosen_type_keywords = validated
        return _chosen_type_anthem_builder(
            int(match.group("power")),
            int(match.group("toughness")),
            keywords=chosen_type_keywords,
            line=sentence,
            other=match.group("other") is not None,
        )
    if match := _SUBTYPE_ANTHEM_AND_KEYWORD_GRANT_RE.fullmatch(sentence):
        subtypes = _subtype_list_words(match.group("subtypes"))
        keywords = _split_and_validate_keywords(match.group("keywords"))
        if subtypes is None or keywords is None:
            return None
        return _filtered_anthem_builder(
            subtypes,
            int(match.group("power")),
            int(match.group("toughness")),
            keywords,
            other=match.group("other") is not None,
            line=sentence,
        )
    if match := _SUBTYPE_ANTHEM_RE.fullmatch(sentence):
        subtypes = _subtype_list_words(match.group("subtypes"))
        if subtypes is None:
            return None
        return _filtered_anthem_builder(
            subtypes,
            int(match.group("power")),
            int(match.group("toughness")),
            [],
            other=match.group("other") is not None,
            line=sentence,
        )
    if match := _SUBTYPE_KEYWORD_GRANT_RE.fullmatch(sentence):
        subtypes = _subtype_list_words(match.group("subtypes"))
        keywords = _split_and_validate_keywords(match.group("keywords"))
        if subtypes is None or keywords is None:
            return None
        return _filtered_anthem_builder(
            subtypes,
            0,
            0,
            keywords,
            other=match.group("other") is not None,
            line=sentence,
        )
    if match := _FILTERED_CREATURE_ANTHEM_RE.fullmatch(sentence):
        subtypes = _split_subtype_list(match.group("subtypes"))
        if subtypes is None:
            return None
        keywords: list[str] = []
        if match.group("keywords") is not None:
            validated = _split_and_validate_keywords(match.group("keywords"))
            if validated is None:
                return None
            keywords = validated
        return _filtered_anthem_builder(
            subtypes,
            int(match.group("power")),
            int(match.group("toughness")),
            keywords,
            other=match.group("other") is not None,
            line=sentence,
        )
    if _BASIC_LAND_TYPE_COUNT_CDA_RE.fullmatch(sentence):
        return _basic_land_type_count_cda_builder(sentence)
    if _LIFE_TOTAL_POWER_TOUGHNESS_CDA_RE.fullmatch(sentence):
        return _life_total_power_toughness_cda_builder(sentence)
    if _BASIC_LAND_TYPE_COUNT_POWER_ONLY_CDA_RE.fullmatch(sentence):
        return _basic_land_type_count_power_only_cda_builder(sentence)
    if match := _QUALIFIER_COUNT_CDA_RE.fullmatch(sentence):
        count = _controlled_count_factory(match.group("qualifier"))
        if count is not None:
            return _qualifier_count_cda_builder(
                sentence,
                match.group("qualifier").lower(),
                count,
                power_only=match.group("stats").lower() == "power is",
            )
    if match := _GRAVEYARD_CARD_COUNT_CDA_RE.fullmatch(sentence):
        words = re.split(r",\s*|\s+and/or\s+|\s+and\s+|\s+or\s+", match.group("types"))
        card_types = [_card_type_word(word) for word in words if word]
        if card_types and all(card_type is not None for card_type in card_types):
            return _graveyard_card_count_cda_builder(
                sentence,
                tuple(card_type for card_type in card_types if card_type is not None),
                2 if match.group("twice") else 1,
            )
    if match := _CREATURE_SUBTYPE_COUNT_CDA_RE.fullmatch(sentence):
        words = re.split(r",\s*|\s+and/or\s+|\s+and\s+|\s+or\s+", match.group("subtypes"))
        subtypes = [_singular_subtype_word(word) for word in words if word]
        if not subtypes or any(subtype is None for subtype in subtypes):
            return None
        return _creature_subtype_count_cda_builder(tuple(subtypes), line=sentence)
    if match := _SELF_PUMP_PER_CARD_IN_CHOSEN_PLAYERS_HAND_RE.fullmatch(sentence):
        return _self_pump_per_card_in_chosen_players_hand_builder(
            int(match.group("power")), int(match.group("toughness")), sentence
        )
    if _HAND_SIZE_POWER_CDA_RE.fullmatch(sentence):
        return _hand_size_power_cda_builder(sentence)
    if match := _COLOR_COUNT_CDA_RE.fullmatch(sentence):
        count = _colors_among_count_factory(
            match.group("qualifier"), excludes_self=match.group("other") is not None
        )
        if count is not None:
            return _qualifier_count_cda_builder(
                sentence,
                f"colors among {match.group('qualifier')}",
                count,
                power_only=match.group("stats").lower() == "power is",
            )
    if (cda_builder := _cda_general_sentence_builder(sentence)) is not None:
        return cda_builder
    if match := _ATTACHED_CREATURE_PUMP_AND_QUOTED_RE.fullmatch(sentence):
        keywords = []
        if match.group("keywords") is not None:
            validated = _split_and_validate_keywords(match.group("keywords"))
            if validated is None:
                return None
            keywords = validated
        return _attached_creature_static_builder(
            int(match.group("power") or 0),
            int(match.group("toughness") or 0),
            keywords,
            subject=match.group("attachment").lower(),
            granted=match.group("granted").strip() or None,
            line=sentence,
        )
    if match := _ATTACHED_CREATURE_GATED_GRANT_RE.fullmatch(sentence):
        condition = _attached_condition_selector(match.group("condition"))
        keywords = _split_and_validate_keywords(match.group("keywords"))
        if condition is None or keywords is None:
            return None
        return _attached_creature_gated_grant_builder(
            keywords, condition, subject=match.group("attachment").lower(), line=sentence
        )
    if match := _ATTACHED_PERMANENT_QUOTED_GRANT_RE.fullmatch(sentence):
        return _attached_creature_static_builder(
            0,
            0,
            [],
            subject=match.group("attachment").lower(),
            granted=match.group("granted").strip(),
            line=sentence,
        )
    if match := _ATTACHED_BASE_PT_LIFE_TOTAL_RE.fullmatch(sentence):
        return _attached_base_pt_life_total_builder(
            match.group("attachment").lower(), line=sentence
        )
    if match := _ATTACHED_CREATURE_STATIC_RE.fullmatch(sentence):
        raw_keywords = (
            match.group("keywords") or match.group("only_keywords") or match.group("restriction")
        )
        if match.group("listed") is not None:
            raw_keywords = f"{match.group('listed')} and {match.group('listed_restriction')}"
        keywords = []
        if raw_keywords is not None:
            validated = _split_and_validate_keywords(raw_keywords)
            if validated is None:
                return None
            keywords = validated
        base_power = match.group("base_power")
        base_toughness = match.group("base_toughness")
        return _attached_creature_static_builder(
            int(match.group("power") or 0),
            int(match.group("toughness") or 0),
            keywords,
            subject=match.group("attachment").lower(),
            granted=(match.group("granted") or "").strip() or None,
            base_power=int(base_power) if base_power is not None else None,
            base_toughness=int(base_toughness) if base_toughness is not None else None,
            every_creature_type=match.group("every") is not None,
            line=sentence,
        )
    if match := _ATTACHED_CREATURE_LOSES_AND_BECOMES_RE.fullmatch(sentence):
        types = [_card_type_word(word) for word in (match.group("types") or "").split()]
        if any(card_type is None for card_type in types):
            return None
        color = (match.group("color") or "").lower()
        return _attached_creature_loses_and_becomes_builder(
            match.group("subtype"),
            [card_type for card_type in types if card_type is not None],
            int(match.group("power")),
            int(match.group("toughness")),
            subject=match.group("attachment").lower(),
            line=sentence,
            color=_COLOR_WORDS[color] if color and color != "colorless" else None,
            colorless=color == "colorless",
            in_addition=match.group("in_addition") is not None,
        )
    if match := _ATTACHED_CREATURE_IS_SUBTYPE_RE.fullmatch(sentence):
        rider = match.group("rider")
        parts = _attached_rider_parts(rider) if rider else (False, False, [], [])
        if parts is None:
            return None
        rider_loses_all, loses_other, rider_keywords, restrictions = parts
        return _attached_creature_is_subtype_builder(
            tuple(match.group("subtypes").split()),
            int(match.group("power")),
            int(match.group("toughness")),
            subject=match.group("attachment").lower(),
            line=sentence,
            loses_all=match.group("loses") is not None or rider_loses_all or loses_other,
            keywords=rider_keywords,
            restrictions=restrictions,
        )
    if match := _ATTACHED_CREATURE_CANT_AND_HAS_RE.fullmatch(sentence):
        return _attached_creature_static_builder(
            0,
            0,
            [f"This creature can't {match.group('what')}."],
            subject=match.group("attachment").lower(),
            granted=match.group("granted").strip(),
            line=sentence,
        )
    if match := _ATTACHED_CREATURE_IS_SUBTYPE_AND_CANT_RE.fullmatch(sentence):
        return _attached_creature_is_subtype_builder(
            tuple(match.group("subtypes").split()),
            None,
            None,
            subject=match.group("attachment").lower(),
            line=sentence,
            loses_all=False,
            keywords=[],
            restrictions=[f"This creature can't {match.group('what')}."],
        )
    if match := _ATTACHED_CREATURE_PUMP_KEYWORDS_AND_TYPE_RE.fullmatch(sentence):
        pump_keywords: list[str] = []
        if match.group("keywords") is not None:
            validated_keywords = _split_and_validate_keywords(match.group("keywords"))
            if validated_keywords is None:
                return None
            pump_keywords = validated_keywords
        return _attached_creature_pump_keywords_and_type_builder(
            int(match.group("power")),
            int(match.group("toughness")),
            pump_keywords,
            tuple(match.group("subtypes").split()),
            legendary=match.group("legendary") is not None,
            subject=match.group("attachment").lower(),
            line=sentence,
        )
    if match := _ATTACHED_CREATURE_CANT_BE_BLOCKED_RE.fullmatch(sentence):
        description = match.group("description")
        tail = f" by {description}" if description else (match.group("condition") or "")
        return _attached_creature_static_builder(
            0,
            0,
            [f"This creature can't be blocked{tail}."],
            subject=match.group("attachment").lower(),
            line=sentence,
        )
    if match := _ATTACHED_CREATURE_CANT_BE_BLOCKED_WHILE_ATTACKING_ALONE_RE.fullmatch(sentence):
        return _attached_creature_static_builder(
            0,
            0,
            ["This creature can't be blocked as long as it's attacking alone."],
            subject=match.group("attachment").lower(),
            line=sentence,
        )
    if match := _ATTACHED_CREATURE_CANT_ATTACK_OR_BLOCK_RE.fullmatch(sentence):
        return _attached_creature_static_builder(
            0,
            0,
            ["This creature can't attack or block."],
            subject=match.group("attachment").lower(),
            line=sentence,
        )
    if match := _ATTACHED_PERMANENT_BECOMES_CREATURE_RE.fullmatch(sentence):
        return _attached_permanent_becomes_creature_builder(
            match.group("subtype"),
            int(match.group("power")),
            int(match.group("toughness")),
            subject=match.group("subject").lower(),
            line=sentence,
        )
    if match := _YOU_CONTROL_ATTACHED_RE.fullmatch(sentence):
        return _you_control_attached_builder(subject=match.group("subject"), line=sentence)
    if match := _DONT_CAUSE_TRIGGERS_RE.fullmatch(sentence):
        words = re.split(r",\s*|\s+and\s+", match.group("types"))
        card_types: list[Type | None] = []
        for word in words:
            singular = word.rstrip("sS")
            card_type = None if singular.lower() == "permanent" else _card_type_word(singular)
            if card_type is None and singular.lower() != "permanent":
                return None
            if card_type not in _DONT_CAUSE_TRIGGERS_TYPES:
                return None
            card_types.append(card_type)
        return _self_suppresses_etb_triggers_builder(
            card_types, opponents_only=match.group("opponents") is not None, line=sentence
        )
    if _SPELLS_HAVE_SPLIT_SECOND_RE.fullmatch(sentence):
        return _self_grants_split_second_builder(line=sentence)
    if _LEGEND_RULE_EXEMPT_THIS_TURN_RE.fullmatch(sentence):
        return _self_legend_rule_exempt_builder(until_end_of_turn=True, line=sentence)
    if _LEGEND_RULE_EXEMPT_RE.fullmatch(sentence):
        return _self_legend_rule_exempt_builder(until_end_of_turn=False, line=sentence)
    if (match := _TYPES_CANT_HAVE_COUNTERS_RE.fullmatch(sentence)) and (
        types_named := _plural_card_type_list(match.group("types"))
    ):
        return _types_cant_have_counters_builder(types_named, line=sentence)
    if match := _SELF_CANT_HAVE_COUNTERS_RE.fullmatch(sentence):
        return _self_cant_have_counters_builder(
            also_cant_become_untapped=match.group("untap_first") is not None
            or match.group("untap_second") is not None,
            line=sentence,
        )
    if match := _ATTACHED_CANT_HAVE_COUNTERS_RE.fullmatch(sentence):
        return _attached_cant_have_counters_builder(
            subject=match.group("attachment").lower(),
            also_cant_become_untapped=match.group("untap_first") is not None
            or match.group("untap_second") is not None,
            line=sentence,
        )
    if _SELF_DOESNT_UNTAP_RE.fullmatch(sentence):
        return _self_doesnt_untap_builder(line=sentence)
    if (unless := split_unless(sentence)) is not None and _SELF_DOESNT_UNTAP_RE.fullmatch(
        unless[1]
    ):
        # Bombur, Gentle Dreamer's "... unless you have an enduring story" -
        # CR 502.3's restriction, off while the designation is held.
        return _self_doesnt_untap_builder(line=sentence, unless=unless[0])
    if match := _ATTACHED_DOESNT_UNTAP_RE.fullmatch(sentence):
        return _attached_doesnt_untap_builder(
            subject=match.group("attachment").lower(),
            loses_abilities=match.group("loses") is not None,
            line=sentence,
            text=CANT_BECOME_UNTAPPED_TEXT if match.group("cant") else DOESNT_UNTAP_TEXT,
        )
    if match := _OTHER_CREATURES_ARE_TYPE_RE.fullmatch(sentence):
        granted_type = _card_type_word(match.group("granted"))
        if granted_type is None:
            return None
        ability = (match.group("ability") or "").strip() or None
        return _other_creatures_are_type_builder(
            match.group("subtype"),
            granted_type,
            ability,
            other=match.group("other") is not None,
            line=sentence,
        )
    if match := _ALL_COLORS_RE.fullmatch(sentence):
        return _all_colors_builder(nonland=match.group("nonland") is not None, line=sentence)
    if _SELF_ALL_COLORS_RE.fullmatch(sentence):
        return _self_all_colors_builder(line=sentence)
    if match := _GRAVEYARD_CARD_TYPES_GATED_SELF_STATIC_RE.fullmatch(sentence):
        threshold = parse_count(match.group("count"), article=False)
        if threshold is None:
            return None
        granted = _split_gated_grants(match.group("rest"))
        if granted is None:
            return None
        if match.group("linked") is not None:
            return _linked_exile_card_types_gated_self_static_builder(
                threshold,
                int(match.group("power")),
                int(match.group("toughness")),
                granted,
                line=sentence,
            )
        return _graveyard_card_types_gated_self_static_builder(
            threshold,
            int(match.group("power")),
            int(match.group("toughness")),
            granted,
            line=sentence,
        )
    if match := _CHOSEN_NAME_GROUP_LOSES_RE.fullmatch(sentence):
        subject = match.group("subject").lower()
        group_type = None if subject == "permanents" else _card_type_word(subject.rstrip("s"))
        scope_text = (match.group("scope") or "").strip().lower()
        group_scope: Literal["any", "you", "opponents"] = (
            "opponents"
            if scope_text == "your opponents control"
            else "you"
            if scope_text == "you control"
            else "any"
        )
        return _chosen_name_group_loses_builder(
            group_type,
            group_scope,
            land_types=match.group("what").lower().startswith("land types"),
            granted=match.group("granted"),
            line=sentence,
        )
    for life_re in (_LIFE_GATED_SELF_STATIC_LEADING_RE, _LIFE_GATED_SELF_STATIC_TRAILING_RE):
        if match := life_re.fullmatch(sentence):
            threshold = parse_count(match.group("count"), article=False)
            if threshold is None:
                return None
            grant_only = match.group("grant_only")
            if grant_only is not None:
                granted = _split_gated_grants(grant_only)
                power = toughness = 0
            else:
                granted = _split_gated_grants(match.group("rest") or "")
                power = int(match.group("power"))
                toughness = int(match.group("toughness"))
            if granted is None:
                return None

            if match.group("what").lower() == "unspent mana":
                # CR 106.4: the mana in its controller's pool - every type,
                # read off the same `LayerContext.unspent_mana_by_controller`
                # Omnath, Locus of Mana's count reads (Ozai, the Phoenix
                # King's "has flying and indestructible as long as you have
                # six or more unspent mana").
                def enough_mana(
                    source: CardState, context: LayerContext, threshold: int = threshold
                ) -> bool:
                    unspent = context.unspent_mana_by_controller.get(source.controller or "", {})
                    return sum(unspent.values()) >= threshold

                return _context_gated_self_pump_builder(
                    enough_mana,
                    power,
                    toughness,
                    granted,
                    line=sentence,
                    description=f"while its controller has {threshold} or more unspent mana",
                )

            def enough_life(
                source: CardState, context: LayerContext, threshold: int = threshold
            ) -> bool:
                life = context.life_of(source.controller)
                return life is not None and life >= threshold

            return _context_gated_self_pump_builder(
                enough_life,
                power,
                toughness,
                granted,
                line=sentence,
                description=f"while its controller has {threshold} or more life",
            )
    if match := _DEVOTION_GATED_NOT_A_CREATURE_RE.fullmatch(sentence):
        threshold = parse_count(match.group("count"), article=False)
        if threshold is None:
            return None
        colors = frozenset(
            _COLOR_WORDS[word.lower()]
            for word in re.split(r",\s*(?:and\s+)?|\s+and\s+", match.group("colors"))
            if word.strip()
        )
        return _devotion_gated_not_a_creature_builder(colors, threshold, line=sentence)
    if match := _UNLOCKED_DOORS_GATED_SELF_STATIC_TRAILING_RE.fullmatch(sentence):
        threshold = parse_count(match.group("count"), article=False)
        if threshold is None:
            return None
        grant_only = match.group("grant_only")
        if grant_only is not None:
            granted = _split_gated_grants(grant_only)
            power = toughness = 0
        else:
            granted = _split_gated_grants(match.group("rest") or "")
            power = int(match.group("power"))
            toughness = int(match.group("toughness"))
        if granted is None:
            return None

        def enough_doors(
            source: CardState, context: LayerContext, threshold: int = threshold
        ) -> bool:
            return context.unlocked_doors_by_player.get(source.controller or "", 0) >= threshold

        return _context_gated_self_pump_builder(
            enough_doors,
            power,
            toughness,
            granted,
            line=sentence,
            description=f"while its controller has {threshold} or more unlocked doors",
        )
    if match := _GRAVEYARD_CARD_COUNT_GATED_SELF_STATIC_RE.fullmatch(sentence):
        threshold = parse_count(match.group("count"), article=False)
        if threshold is None:
            return None
        rest = re.sub(r"^\s*and\s+", ", ", match.group("rest"))
        granted = _split_gated_grants(rest)
        if granted is None:
            return None
        return _graveyard_card_count_gated_self_static_builder(
            threshold,
            int(match.group("power")),
            int(match.group("toughness")),
            granted,
            line=sentence,
        )
    for descend_re in (
        _DESCEND_GATED_SELF_STATIC_LEADING_RE,
        _DESCEND_GATED_SELF_STATIC_TRAILING_RE,
    ):
        if match := descend_re.fullmatch(sentence):
            threshold = parse_count(match.group("count"), article=False)
            if threshold is None:
                return None
            grant_only = match.group("grant_only")
            if grant_only is not None:
                granted = _split_gated_grants(grant_only)
                power = toughness = 0
            else:
                granted = _split_gated_grants(match.group("rest") or "")
                power = int(match.group("power"))
                toughness = int(match.group("toughness"))
            if granted is None:
                return None
            every_creature_type = _ALL_CREATURE_TYPES_GRANT in granted
            granted = [line for line in granted if line != _ALL_CREATURE_TYPES_GRANT]
            counted = (match.groupdict().get("card_type") or "permanent").lower()
            count_fn = (
                count_permanent_cards
                if counted == "permanent"
                else _count_cards_of_type(_card_type_word(counted))
            )
            return _graveyard_count_gated_self_static_builder(
                threshold,
                power,
                toughness,
                granted,
                line=sentence,
                count_fn=count_fn,
                every_creature_type=every_creature_type,
            )
    if match := _PER_COLOR_KEYWORD_GRANT_RE.fullmatch(sentence):
        grants = _split_per_color_grants(match.group("clauses"))
        if grants is None:
            return None
        return _per_color_keyword_grant_builder(grants, line=sentence)
    if match := _PERMANENTS_WITH_COUNTERS_WARD_RE.fullmatch(sentence):
        return _permanents_with_counters_ward_builder(match.group("cost"), line=sentence)
    if match := _SELF_DURING_YOUR_TURN_IF_EQUIPPED_KEYWORD_GRANT_RE.fullmatch(sentence):
        keywords = _split_and_validate_keywords(match.group("keywords"))
        if keywords is None:
            return None
        return _during_your_turn_if_equipped_grant_builder(keywords, line=sentence)
    if match := _SELF_DURING_YOUR_TURN_KEYWORD_GRANT_RE.fullmatch(sentence):
        keywords = _split_and_validate_keywords(match.group("keywords"))
        if keywords is None:
            return None
        return _context_gated_self_static_builder(
            lambda source, context: context.active_player == source.controller,
            keywords,
            line=sentence,
            description="during your turn",
        )
    if (match := _SELF_PUMP_WHILE_CONTROLS_SUBTYPE_RE.fullmatch(sentence)) and (
        subtype := canonical_subtype(match.group("subtype"))
    ):
        return _self_pump_while_controlling_subtype_builder(
            int(match.group("power")), int(match.group("toughness")), subtype, line=sentence
        )
    if match := _SELF_PUMP_WHILE_CONTROLS_RE.fullmatch(sentence):
        noun = match.group("noun").lower()
        pumped_type = None if noun == "permanent" else _card_type_word(noun)
        color_word = match.group("color")
        if (noun != "permanent" and pumped_type is None) or (
            pumped_type is None and color_word is None
        ):
            return None
        who = match.group("who").lower()
        return _self_pump_while_controls_builder(
            int(match.group("power")),
            int(match.group("toughness")),
            card_type=pumped_type,
            color=_COLOR_WORDS[color_word.lower()] if color_word else None,
            controlled_by="any" if who == "any player" else "you" if who == "you" else "opponent",
            line=sentence,
        )
    if match := _LEADING_SELF_CONTROLS_KEYWORD_GRANT_RE.fullmatch(sentence):
        keywords = _split_and_validate_keywords(match.group("keywords"))
        alternatives = [
            _controlled_quality(phrase) for phrase in re.split(r" or ", match.group("alternatives"))
        ]
        if keywords is None or any(alternative is None for alternative in alternatives):
            return None
        return _self_gated_by_controlling_any_of_builder(
            keywords, tuple(a for a in alternatives if a is not None), line=sentence
        )
    if match := _SELF_CONTROLS_KEYWORD_GRANT_RE.fullmatch(sentence):
        keywords = _split_and_validate_keywords(match.group("keywords"))
        type_word = match.group("cardtype") or match.group("cardtype_only")
        card_type = _card_type_word(type_word) if type_word is not None else None
        subtype = match.group("subtype")
        if (
            keywords is None
            or (type_word is not None and card_type is None)
            or (subtype is not None and canonical_subtype(subtype) is None)
        ):
            return None
        return _self_gated_by_controlling_keyword_grant_builder(
            keywords,
            card_type=card_type,
            subtype=subtype,
            line=sentence,
            other=match.group("another") is not None,
        )
    if match := _SELF_CONTROLS_COUNTED_KEYWORD_GRANT_RE.fullmatch(sentence):
        keywords = _split_and_validate_keywords(match.group("keywords"))
        comparison_word = match.group("comparison")
        if comparison_word is not None:
            threshold = parse_count(match.group("count"), article=False)
        else:
            comparison_word = match.group("direction")
            threshold = parse_count(match.group("suffix_count"), article=False)
        qualifier = match.group("qualifier")
        card_type = _card_type_word(qualifier)
        subtype = None if card_type is not None else canonical_subtype(qualifier)
        comparison = _COUNTED_KEYWORD_GRANT_COMPARISONS.get(comparison_word.lower())
        if (
            keywords is None
            or threshold is None
            or comparison is None
            or (card_type is None and subtype is None)
        ):
            return None
        return _self_gated_by_controlling_counted_keyword_grant_builder(
            keywords,
            card_type=card_type,
            subtype=subtype,
            threshold=threshold,
            comparison=comparison,
            other=match.group("other") is not None,
            line=sentence,
        )
    conditional_type_change = _conditional_self_type_change(sentence)
    if conditional_type_change is not None:
        return conditional_type_change
    if (match := _GATED_SELF_BASE_PT_RE.fullmatch(sentence)) and (
        gate := _self_static_gate(match.group("condition"))
    ):
        granted = _split_gated_grants(match.group("rest") or "")
        if granted is None:
            return None
        return _context_gated_self_base_pt_builder(
            gate[0],
            int(match.group("power")),
            int(match.group("toughness")),
            granted,
            line=sentence,
            description=gate[1],
        )
    for gated_re in (_GATED_SELF_LEADING_RE, _GATED_SELF_TRAILING_RE):
        if (match := gated_re.fullmatch(sentence)) and (
            gate := _self_static_gate(match.group("condition"))
        ):
            grant_only = match.group("grant_only")
            if grant_only is not None:
                granted = _split_gated_grants(grant_only)
                power = toughness = 0
            else:
                granted = _split_gated_grants(match.group("rest") or "")
                power = int(match.group("power"))
                toughness = int(match.group("toughness"))
            if granted is None:
                return None
            return _context_gated_self_pump_builder(
                gate[0], power, toughness, granted, line=sentence, description=gate[1]
            )
    if match := _SELF_PUMP_PER_OWN_COUNTER_RE.fullmatch(sentence):
        return _self_pump_per_own_counter_builder(
            int(match.group("power")),
            int(match.group("toughness")),
            match.group("counter").lower(),
            line=sentence,
        )
    if match := _SELF_PUMP_PER_HAND_AND_FORETOLD_RE.fullmatch(sentence):
        return _self_pump_per_hand_and_foretold_builder(
            int(match.group("power")), int(match.group("toughness")), line=sentence
        )
    if match := _SELF_PUMP_PER_PLAYER_COUNTER_RE.fullmatch(sentence):
        from ..effects.amounts import parse_player_counter_phrase

        counted = parse_player_counter_phrase(match.group("each"))
        if counted is not None and counted[1] in _STATIC_PLAYER_COUNTER_SCOPES:
            return _self_pump_per_player_counter_builder(
                int(match.group("power")),
                int(match.group("toughness")),
                counted,
                line=sentence,
            )
    if match := _TURN_FACT_GATED_SELF_PUMP_RE.fullmatch(sentence):
        fact = _TURN_FACT_CONDITION_PHRASES.get(match.group("condition").strip().lower())
        granted = _split_gated_grants(re.sub(r"^\s*and\s+", ", ", match.group("rest")))
        if fact is not None and granted is not None:
            return _turn_fact_gated_self_pump_builder(
                fact,
                int(match.group("power")),
                int(match.group("toughness")),
                granted,
                line=sentence,
            )
    if (match := _TURN_FACT_GATED_SELF_RE.fullmatch(sentence)) and not (
        # The "it" subject is read only for the counter gate below; any other
        # "as long as ..., it has ..." (Fleecemane Lion's "is monstrous")
        # belongs to the readers after this one.
        match.group("it")
        and not (
            match.group("no_defender")
            and _SELF_HAS_N_COUNTERS_RE.fullmatch(match.group("condition").strip())
        )
    ):
        fact = _TURN_FACT_CONDITION_PHRASES.get(match.group("condition").strip().lower())
        counters = _SELF_HAS_N_COUNTERS_RE.fullmatch(match.group("condition").strip())
        if fact is None and counters is not None and match.group("no_defender"):
            # Faithbound Judge: "As long as this creature has three or more
            # judgment counters on it, it can attack as though it didn't have
            # defender." - CR 604.2's condition on the source's own counters.
            threshold = parse_count(counters.group("count"), article=False)
            if threshold is None:
                return None
            kind = counters.group("kind")
            return _context_gated_self_static_builder(
                lambda source, context: source.counters[kind] >= threshold,
                [ATTACK_WITHOUT_DEFENDER_TEXT],
                line=sentence,
                description=f"with {threshold}+ {kind} counters",
            )
        if fact is None:
            return None
        fact_name, subject = fact
        if match.group("no_defender"):
            granted = [ATTACK_WITHOUT_DEFENDER_TEXT]
        else:
            keywords = _split_and_validate_keywords(match.group("keywords"))
            if keywords is None:
                return None
            granted = keywords

        def turn_fact_condition(
            source: CardState,
            context: LayerContext,
            fact_name: str = fact_name,
            subject: str = subject,
        ) -> bool:
            if subject == "you":
                return context.has_turn_fact(fact_name, source.controller)
            return context.has_turn_fact_for_opponent(fact_name, source.controller)

        return _context_gated_self_static_builder(
            turn_fact_condition, granted, line=sentence, description="(turn condition)"
        )
    if match := _SELF_HASNT_DEALT_COMBAT_DAMAGE_RE.fullmatch(sentence):
        keywords = _split_and_validate_keywords(match.group("keywords"))
        if keywords is None:
            return None
        return _context_gated_self_static_builder(
            lambda source, context: source.id not in context.combat_damage_dealt_this_turn,
            keywords,
            line=sentence,
            description="before it deals combat damage",
        )
    if match := _SELF_NOT_A_CREATURE_GATED_RE.fullmatch(sentence):
        not_creature_keywords = _split_and_validate_keywords(match.group("keywords"))
        if not_creature_keywords is None:
            return None
        return _context_gated_self_static_builder(
            _source_is_not_a_creature,
            not_creature_keywords,
            line=sentence,
            description="while not a creature",
        )
    if match := _SELF_MONSTROUS_GATED_RE.fullmatch(sentence):
        keywords = _split_and_validate_keywords(match.group("keywords"))
        if keywords is None:
            return None
        return _context_gated_self_static_builder(
            lambda source, context: source.monstrous,
            keywords,
            line=sentence,
            description="while monstrous",
        )
    if match := _SELF_KEYWORD_WHILE_TAP_STATUS_RE.fullmatch(sentence):
        tap_keywords = _split_and_validate_keywords(match.group("keywords"))
        if tap_keywords is None:
            return None
        status = match.group("status").lower()
        return _context_gated_self_static_builder(
            _self_pump_while_untapped_condition(status),
            tap_keywords,
            line=sentence,
            description=f"while {status}",
        )
    if match := _ATTACKED_WITH_N_TYPE_GROUP_PUMP_RE.fullmatch(sentence):
        subtype = match.group("subtype")
        if canonical_subtype(subtype) is None:
            return None
        threshold = parse_count(match.group("count"), article=False)
        if not threshold:
            return None
        return _attacked_with_n_type_group_pump_builder(
            threshold,
            subtype,
            int(match.group("power")),
            int(match.group("toughness")),
            line=sentence,
        )
    if match := _ANOTHER_CREATURE_ENTERED_THIS_TURN_SELF_PUMP_RE.fullmatch(sentence):
        return _self_pump_gated_by_context_builder(
            _another_creature_entered_this_turn_holds,
            int(match.group("power")),
            int(match.group("toughness")),
            line=sentence,
            description="while another creature entered under your control this turn",
        )
    if match := _GROUP_ASSIGNS_DAMAGE_AS_TOUGHNESS_RE.fullmatch(sentence):
        return _group_assigns_damage_as_toughness_builder(
            line=sentence,
            mine=match.group("mine") is not None,
            gated=match.group("gated") is not None,
        )
    if _SELF_ASSIGNS_DAMAGE_AS_TOUGHNESS_RE.fullmatch(sentence):
        return _self_assigns_damage_as_toughness_builder(line=sentence)
    if _EQUIPPED_ASSIGNS_DAMAGE_AS_TOUGHNESS_RE.fullmatch(sentence):
        return _equipped_assigns_damage_as_toughness_builder(line=sentence)
    if _SELF_ASSIGNS_DAMAGE_AS_THOUGH_POSITIVE_RE.fullmatch(sentence):
        return _self_assigns_damage_as_though_positive_builder(line=sentence)
    if match := _GROUP_POWER_OR_TOUGHNESS_UNBLOCKABLE_RE.fullmatch(sentence):
        return _group_power_or_toughness_unblockable_builder(
            int(match.group("threshold")), line=sentence
        )
    if (built := _group_evasion_grant_dispatch(sentence, line=sentence)) is not None:
        return built
    if match := _GROUP_QUOTED_ABILITY_GRANT_RE.fullmatch(sentence):
        granted = match.group("ability").strip()
        if not granted:
            return None
        if match.group("all_subtype") is not None:
            if _singular_subtype_word(match.group("all_subtype")) is None:
                return None
        elif match.group("non_subtype") is not None:
            if match.group("non_subtype").lower() not in subtype_vocabulary():
                return None
        elif _card_type_word(match.group("subject")) is None or (
            match.group("scope") is None and match.group("named") is None
        ):
            return None
        return _group_quoted_ability_grant_builder(granted, match, line=sentence)
    for gained_life_re in (
        _GAINED_LIFE_GATED_SELF_STATIC_LEADING_RE,
        _GAINED_LIFE_GATED_SELF_STATIC_TRAILING_RE,
    ):
        if match := gained_life_re.fullmatch(sentence):
            grant_only = match.group("grant_only")
            if grant_only is not None:
                granted = _split_gated_grants(grant_only)
                power = toughness = 0
            else:
                granted = _split_gated_grants(match.group("rest") or "")
                power = int(match.group("power"))
                toughness = int(match.group("toughness"))
            if granted is None:
                return None
            return _context_gated_self_pump_builder(
                lambda source, context: context.gained_life_this_turn(source.controller),
                power,
                toughness,
                granted,
                line=sentence,
                description="while its controller gained life this turn",
            )
    if match := _GAINED_LIFE_GATED_GROUP_STATIC_RE.fullmatch(sentence):
        granted = (
            _split_and_validate_keywords(match.group("keywords"))
            if match.group("keywords") is not None
            else []
        )
        if granted is None:
            return None
        return _context_gated_group_pump_and_keyword_builder(
            lambda source, context: context.gained_life_this_turn(source.controller),
            int(match.group("power")),
            int(match.group("toughness")),
            granted,
            line=sentence,
            description="while you gained life this turn",
        )
    if match := _STARTING_LIFE_GATED_GROUP_STATIC_RE.fullmatch(sentence):
        granted = (
            _split_and_validate_keywords(match.group("keywords"))
            if match.group("keywords") is not None
            else []
        )
        if granted is None:
            return None
        return _context_gated_group_pump_and_keyword_builder(
            _life_against_starting_gate(match),
            int(match.group("power")),
            int(match.group("toughness")),
            granted,
            line=sentence,
            description="while your life total stands against your starting life total",
        )
    for starting_life_self_re in (
        _STARTING_LIFE_GATED_SELF_STATIC_LEADING_RE,
        _STARTING_LIFE_GATED_SELF_STATIC_TRAILING_RE,
    ):
        if match := starting_life_self_re.fullmatch(sentence):
            grant_only = match.groupdict().get("grant_only")
            if grant_only is not None:
                granted = _split_gated_grants(grant_only)
                power = toughness = 0
            else:
                granted = _split_gated_grants(match.group("rest") or "")
                power = int(match.group("power"))
                toughness = int(match.group("toughness"))
            if granted is None:
                return None
            return _context_gated_self_pump_builder(
                _life_against_starting_gate(match),
                power,
                toughness,
                granted,
                line=sentence,
                description="while its controller's life stands against their starting life",
            )
    if _THIS_LAND_IS_CHOSEN_TYPE_RE.fullmatch(sentence):
        return _self_chosen_basic_land_type_builder(line=sentence)
    if _ENCHANTED_LAND_IS_CHOSEN_TYPE_RE.fullmatch(sentence):
        return _self_chosen_basic_land_type_builder(line=sentence, enchanted=True)
    if match := _SELF_CHOSEN_TYPE_IN_ADDITION_RE.fullmatch(sentence):
        return _self_chosen_type_in_addition_builder(match.group("kind").lower(), sentence)
    if " for each " in sentence.lower() and (built := _pump_per_count_builder(sentence)):
        return built
    if match := _PERMANENTS_WITH_COUNTER_ARE_SUPERTYPE_RE.fullmatch(sentence):
        return _permanents_with_counter_gain_supertype_builder(
            match.group("counter").lower(), Supertype(match.group("supertype").lower()), sentence
        )
    return None


def _split_subtype_list(raw: str) -> list[str] | None:
    """ "Cat, Elemental, Nightmare, Dinosaur, or Beast" -> each subtype,
    capitalised (CR 205.3m), or `None` if any item names one of CR 300.1's card
    types instead - a card type in this position is a different sentence
    entirely, and guessing at it would grant the wrong group.
    """
    parts = [part.strip() for part in re.split(r",\s*|\s+or\s+", raw) if part.strip()]
    # "that's a Soldier or a Knight": the article repeats before each item.
    parts = [re.sub(r"^(?:an?)\s+", "", part, flags=re.IGNORECASE) for part in parts]
    subtypes = [_subtype_word(part) for part in parts]
    if not subtypes or any(subtype is None for subtype in subtypes):
        return None
    return [subtype for subtype in subtypes if subtype is not None]


def _split_gated_grants(rest: str) -> list[str] | None:
    """The tail of a gated self-static - ", has flying, and attacks each combat
    if able" or (Akawalli's own single-grant shape, no comma at all) " and has
    trample" - as the ability lines it grants.

    A "has <keyword(s)>" clause is validated against `_KNOWN_KEYWORDS` the same
    way every other grant here is; any other clause is granted verbatim, since
    `Characteristics.abilities` is ability *text* (CR 613.1f adds the ability,
    it does not say the reader must recognise it). An empty tail grants
    nothing, which is a plain conditional pump.
    """
    tail = rest.strip().lstrip(",").strip()
    tail = re.sub(r"^and\s+", "", tail, flags=re.IGNORECASE)
    if not tail:
        return []
    granted: list[str] = []
    for clause in re.split(r",\s*(?:and\s+)?|\s+and\s+", tail):
        clause = clause.strip()
        if not clause:
            continue
        if clause.lower().startswith("has "):
            validated = _split_and_validate_keywords(clause[4:])
            if validated is None:
                return None
            granted.extend(validated)
            continue
        granted.append(clause[0].upper() + clause[1:])
    return granted


def _split_per_color_grants(clauses: str) -> list[tuple[str, Color]] | None:
    """ "vigilance if it's white, hexproof if it's blue, ... and trample if
    it's green" -> each (ability, colour) pair, or `None` if any clause is not
    that shape or names a keyword outside `_KNOWN_KEYWORDS` - the same
    fail-closed rule the other keyword shapes enforce.
    """
    grants: list[tuple[str, Color]] = []
    for clause in re.split(r",\s*(?:and\s+)?", clauses):
        match = _ONE_COLOR_KEYWORD_CLAUSE_RE.fullmatch(clause.strip())
        if match is None:
            return None
        keyword = match.group("keyword").strip().lower()
        if keyword not in _KNOWN_KEYWORDS:
            return None
        grants.append((keyword.capitalize(), _COLOR_WORDS[match.group("color").lower()]))
    return grants or None


def parsed_layer_effects(
    oracle_text: str | None,
    *,
    static_only: bool = False,
    card_name: str | None = None,
    legendary: bool = True,
) -> EffectBuilder | None:
    """Every sentence of `oracle_text` that is one of the generalised shapes
    above, combined into one builder - or `None` if none of them matched at all.

    Sentences outside this wave's territory (a triggered ability, an
    intervening *if*, a bare keyword line, a token-creation instruction) are
    silently skipped rather than failing the whole card: they belong to a
    different registry or mechanism, not to a continuous effect at all.

    `static_only=True` restricts the sentences considered to `StaticAbility`
    bodies (see `_effect_sentences`) - `effects_for`'s battlefield sweep uses
    it so a triggered/activated ability's own effect text is never read as
    this permanent's static contribution.
    """
    builders = [
        builder
        for sentence in _effect_sentences(
            oracle_text, static_only=static_only, card_name=card_name, legendary=legendary
        )
        if (builder := _parse_layer_sentence(sentence)) is not None
    ]
    if oracle_text and card_name:

        def reads(line: str) -> bool:
            sentences = _effect_sentences(line, card_name=card_name, legendary=legendary)
            return any(_parse_layer_sentence(sentence) for sentence in sentences)

        builders += static_builders(oracle_text, card_name, reads, _source_line_for)
    if not builders:
        return None

    def combined(
        source: CardState,
        timestamp: int,
        targets: Sequence[CardState],
        context: LayerContext,
    ) -> list[ContinuousEffect]:
        result: list[ContinuousEffect] = []
        for builder in builders:
            result.extend(builder(source, timestamp, targets, context))
        # CR 613.6's "already started applying" tracking (`_still_exists`) is
        # keyed by `(source_id, source_ability)` - right for a permanent's own
        # *ongoing* static ability, whose printed line a later effect can
        # genuinely remove out from under it, but wrong here: a "becomes a
        # copy" sentence (Hall of Echoes' own `{5}` ability) overwrites the
        # source's abilities in layer 1, which erases the *other* sentence's
        # printed line before layer 6 ever asks whether it is still there -
        # even though both sentences are one CR 608.2c instruction, resolved
        # together, at the same moment (CR 611.2c). Once any part of a
        # multi-sentence one-shot effect on the same source starts applying,
        # every part of it is "started" together, so every other effect this
        # sweep just built for the same source is re-keyed onto the copy
        # effect's own `source_ability` - the one whose text layer 1 is about
        # to erase.
        has_copy_effect = any(
            effect.source_id == source.id and effect.modification.kind == "become_a_copy"
            for effect in result
        )
        if has_copy_effect:
            copy_ability = next(
                effect.source_ability
                for effect in result
                if effect.source_id == source.id and effect.modification.kind == "become_a_copy"
            )
            result = [
                effect.model_copy(update={"source_ability": copy_ability})
                if effect.source_id == source.id
                else effect
                for effect in result
            ]
        return result

    return combined


def looks_like_unparsed_layer_effect(
    oracle_text: str | None,
    *,
    static_only: bool = False,
    card_name: str | None = None,
    legendary: bool = True,
) -> bool:
    """True if some sentence of `oracle_text` reads like one of the
    pump/keyword-grant/anthem shapes above but did not fully match - the
    fail-closed signal a caller records as a `LayerNotice` instead of
    silently producing nothing, mirroring `looks_like_unparsed_cost_modifier`
    (`machines/cost.py`) and the effect `TargetingNotice`/`InterveningIfNotice`
    (`machines/triggers.py`) already record for targets and intervening *if*.

    `static_only=True` is what `effects_for`'s battlefield sweep passes: see
    `layer_readable_sentences`'s docstring for why an unrestricted call here
    would fire a false notice on a permanent whose triggered ability (Kraul
    Harpooner's undergrowth pump) already resolves correctly through its own
    dedicated parser and never touches this function's answer at all.
    """
    return any(
        _LOOKS_LIKE_LAYER_EFFECT_RE.match(_normalize_duration_first(sentence))
        and _parse_layer_sentence(sentence) is None
        for sentence in _effect_sentences(
            oracle_text, static_only=static_only, card_name=card_name, legendary=legendary
        )
    )


def is_resolution_layer_effect_text(text: str | None) -> bool:
    """True if some sentence of `text` is - or looks like a failed attempt at -
    a one-shot **resolution** effect (CR 611.2) this wave reads: a pump, a
    keyword grant, a base P/T set, or "becomes a[n] <type> creature ...".
    The anthem shape is deliberately excluded (CR 611.3: "creatures you
    control get +N/+N" is always a permanent's own static ability), even
    when it fully parses - and so is Fiend Artisan's durationless "this
    creature gets +N/+N for each ... in your graveyard" self-pump, for the
    identical reason: it opens like `_PUMP_RE`'s one-shot shape but carries no
    "until end of turn", so it is CR 611.3's own static ability, never a
    resolving spell's or ability's effect.

    `machines/effects.py` uses this - not `parsed_layer_effects` or
    `looks_like_unparsed_layer_effect` directly - to decide whether an
    ability's or spell's own effect text should route to
    `create_continuous_effect`/`create_continuous_effect_of_ability` at all.
    Reusing either of those for the routing decision would let a plain
    "Creatures you control get +N/+N." (Glorious Anthem, a permanent spell
    with no resolution effect at all) route there too, creating a *second*,
    permanent copy of the same anthem the battlefield sweep (`effects_for`,
    called for every permanent every time the board is computed, CR 613.5)
    already reapplies on its own - doubling the bonus. `parsed_layer_effects`
    itself is unchanged and still reads the anthem shape, because that sweep
    is exactly where it belongs.
    """
    for sentence in _effect_sentences(text):
        genuine, loose = _classify_resolution_layer_sentence(sentence)
        if genuine or loose:
            return True
    return False


@functools.lru_cache(maxsize=16384)
def _classify_resolution_layer_sentence(sentence: str) -> tuple[bool, bool]:
    """`(genuine, loose)` for one sentence alone - the shared classification
    both `is_resolution_layer_effect_text` and `genuine_resolution_layer_
    text`/`is_genuine_resolution_layer_sentence` build on, so the CR 611.3
    exclusions (a static line, a durationless anthem or self-graveyard-pump)
    are written in exactly one place.

    `genuine` is true only for a sentence `create_continuous_effect`/
    `create_continuous_effect_of_ability` would actually turn into a real
    continuous effect (`_parse_layer_sentence` itself succeeds) and that is
    not one of the excluded CR 611.3 shapes. `loose` is true only when
    nothing here fully parses but the sentence still resembles a failed
    attempt (`_LOOKS_LIKE_RESOLUTION_LAYER_EFFECT_RE`, or an anthem-looking
    opening with an explicit duration that no specific shape below actually
    reads) - the signal `LayerNotice`/`ModeNotice` exist for. The two are
    mutually exclusive by construction: a sentence is never both.

    `_parse_layer_sentence` is tried **before** the anthem-with-duration
    check below, not after: an explicitly-durationed anthem-looking sentence
    ("Creatures you control get +1/+0 until end of turn.", Violent Outburst)
    is exactly `_MASS_PUMP_UNTIL_EOT_RE`'s own shape and genuinely parses,
    even though `_ANTHEM_RE` itself has no duration group to match it -
    checking order here only changes which branch a genuine match is
    attributed to, never `is_resolution_layer_effect_text`'s own `genuine or
    loose` answer, so its behaviour is unchanged.

    One `_parse_static_layer_sentence` shape is deliberately *not* excluded
    by the blanket check below: `_LEGEND_RULE_EXEMPT_THIS_TURN_RE`'s "this
    turn" wording (Hall of Echoes' `{5}` ability) can only ever be CR 611.2's
    one-shot resolution grant - a permanent's own forever CR 611.3 static
    ability (Mirror Box's, Sakashima's plain "... permanents you control.",
    no duration) never carries "this turn" at all, since a static ability
    already applies for as long as its source has it (CR 604.2) and needs no
    turn bound. Excluding it here the same way the durationless shapes are
    excluded left `create_continuous_effect_of_ability`'s own genuine read of
    this exact sentence (`_parse_layer_sentence`'s identical fallback)
    unrecorded as "handled", so the composer logged a `LayerRemainderNotice`
    for a sentence it had already applied.
    """
    normalized = _normalize_duration_first(sentence)
    if _LEGEND_RULE_EXEMPT_THIS_TURN_RE.fullmatch(_strip_ability_word(normalized)):
        return _parse_layer_sentence(sentence) is not None, False
    if _parse_static_layer_sentence(_strip_ability_word(normalized)) is not None:
        # CR 611.3's static shapes: "Nonbasic lands are Mountains", "Lands
        # you control are every basic land type ...", "Other Dragons you
        # control get +1/+1" and their siblings are a *permanent's* own
        # static ability, and the battlefield sweep already reapplies each
        # of them every time the board is computed (CR 613.5). Routing the
        # permanent spell's resolution here as well would create a second,
        # permanent copy of the same effect - doubling an anthem, and
        # leaving a stored effect behind that CR 611.3b says should stop the
        # moment its source leaves the battlefield.
        return False, False
    anthem_opening = _LOOKS_LIKE_ANTHEM_RE.match(normalized)
    self_graveyard_pump_opening = _SELF_PUMP_PER_GRAVEYARD_CARD_RE.match(normalized)
    has_duration = Duration.UNTIL_END_OF_TURN in normalized
    if (anthem_opening or self_graveyard_pump_opening) and not has_duration:
        # CR 611.3's own static shape: "lasts for as long as the object with
        # that static ability remains on the battlefield", i.e. never
        # expires on its own - the two shapes excluded on purpose.
        return False, False
    if _parse_layer_sentence(sentence) is not None:
        return True, False
    if anthem_opening and has_duration:
        # An explicit duration is never CR 611.3's forever-lasting anthem -
        # it can only be CR 611.2's one-shot group pump - but nothing above
        # read this particular sentence into one, so it counts as a failed
        # attempt.
        return False, True
    if _LOOKS_LIKE_RESOLUTION_LAYER_EFFECT_RE.match(normalized):
        return False, True
    return False, False


#: A pump magnitude that is still a bare X - "gets -X/-X" (Faerie Fencing) -
#: has no number until the spell is cast (CR 107.3a), which is what the
#: resolving read substitutes (`_x_substituted_spell_text`); the text a
#: composer classifies is the printed one, so it probes the sentence's
#: *shape* with a placeholder value.
_BARE_X_PUMP_RE = re.compile(r"(?<=[+-])X(?=/|\b)")


def is_x_substituted_layer_sentence(sentence: str) -> bool:
    """Whether `sentence` is a layer shape that only reads once its bare X pump
    magnitude has a value (Faerie Fencing's "Target creature gets -X/-X until
    end of turn."): the resolving spell applies it through its own announced X
    (`create_continuous_effect`), so a composer must not count it as an unread
    remainder beside a sentence that parsed."""
    probed = _BARE_X_PUMP_RE.sub("1", sentence)
    return (
        probed != sentence
        and _parse_layer_sentence(sentence) is None
        and _parse_layer_sentence(probed) is not None
    )


def is_genuine_resolution_layer_sentence(sentence: str) -> bool:
    """Whether `sentence` alone is genuinely, safely one of `machines.
    layers`'s CR 611.2 one-shot resolution shapes - `_classify_resolution_
    layer_sentence`'s own `genuine` half.

    `machines/effects.py`'s composition wave (`_compose_layer_effect_with_
    remainder` and its three siblings) uses this to decide, sentence by
    sentence, which parts of a multi-sentence resolution `create_continuous_
    effect`/`_of_ability` already covers on its own and which are left over
    to compose - never `is_resolution_layer_effect_text` for that per-
    sentence question, since its looser "or looks like one" half would
    wrongly treat a CR 611.3 static/anthem/self-pump sentence sitting beside
    a genuine one as "already handled", when in fact `create_continuous_
    effect` never applies that excluded sentence at all.
    """
    genuine, _ = _classify_resolution_layer_sentence(sentence)
    return genuine


def genuine_resolution_layer_text(text: str | None) -> bool:
    """Whether some sentence of `text` is genuinely, safely a CR 611.2
    layer shape - `is_resolution_layer_effect_text` narrowed to just its
    `genuine` half, with the "or looks like a failed attempt" signal left
    out.

    `machines/effects.py`'s composition wave uses this as its own entry
    gate: `create_continuous_effect` already answers a loose-only match
    correctly on its own, through `effects_for`'s own `LayerNotice` channel,
    and gating composition on the looser test too would treat Glorious
    Anthem's own durationless "Creatures you control get +1/+1." - or Fiend
    Artisan's own durationless self-pump - as something to compose a
    remainder around, when CR 611.3 excludes both from ever being a
    resolution effect at all (CR 608.3a: a permanent spell has nothing to
    resolve).
    """
    return any(
        is_genuine_resolution_layer_sentence(sentence) for sentence in _effect_sentences(text)
    )


# --------------------------------------------------------------------------
# Rule-modifying grants to a player (CR 611.3d)
# --------------------------------------------------------------------------

#: CR 611.3d: "Continuous effects from static abilities may allow a player to
#: play a land or cast a permanent spell..." A grant like these is not a
#: change to any object's characteristics, so it belongs to none of the seven
#: layers - it modifies the game's rules for a player instead. Both shapes are
#: read off the permanent's own computed ability text (CR 613.5), so a
#: permanent that lost its abilities grants nothing.
#:
#: "You may play an additional land on each of your turns." (Icetill Explorer,
#: Dryad of the Ilysian Grove) / "You may play two additional lands on each of
#: your turns." (Azusa, Lost but Seeking) - CR 305.2's "continuous effects may
#: increase this number". The printed "on each of your turns" needs no stored
#: condition: `Game.why_cannot_play_land` refuses any player who is not the
#: active player (CR 305.3), so a grant is only ever read for a player on their
#: own turn, and only its controller's permanents are asked.
_ADDITIONAL_LAND_PLAYS_RE = re.compile(
    rf"^you may play (?P<n>{COUNT}) additional lands? on each of your turns\.?$",
    re.IGNORECASE,
)

#: "You may play lands from your graveyard." (Icetill Explorer, Crucible of
#: Worlds, Ancient Greenwarden) - CR 305.1's land drop from a zone other than
#: the hand, for lands its controller owns. A permission to *play*, never to
#: cast (CR 305.1: a land is never a spell).
_PLAY_LANDS_FROM_YOUR_GRAVEYARD_RE = re.compile(
    r"^you may play lands from your graveyard\.?$", re.IGNORECASE
)


def additional_land_plays_of_line(text: str) -> int | None:
    """How many additional lands one static line lets its controller play on
    each of their turns, or None when the line is not that grant."""
    match = _ADDITIONAL_LAND_PLAYS_RE.fullmatch(text.strip())
    if match is None:
        return None
    return parse_count(match.group("n"), article=True)


def plays_lands_from_graveyard_line(text: str) -> bool:
    """Whether one static line is "You may play lands from your graveyard."."""
    return _PLAY_LANDS_FROM_YOUR_GRAVEYARD_RE.fullmatch(text.strip()) is not None


def additional_land_plays(abilities: Iterable[str]) -> int:
    """The additional land plays a player's permanents grant (CR 305.2, 611.3d),
    summed over the computed ability lines of the permanents that player
    controls - a static ability grants its controller and nobody else, and
    reading the board at every question means the grant is gone the moment
    its source is."""
    return sum(additional_land_plays_of_line(line) or 0 for line in abilities)


class GameOutcomeProhibition(NamedTuple):
    """One read "You can't lose the game and your opponents can't win the
    game." sentence (CR 101.2's "can't" over CR 104.2b/104.3/704.5a-c), or
    either half of it alone. Like CR 611.3d's land grants above it changes no
    characteristic - CR 611.1's "affects players or the rules of the game" -
    so it is read where the rules ask the question (`Game.
    why_cant_lose_the_game` / `why_cant_win_the_game`), not applied in a
    layer. `this_turn` is the resolved-spell form (Angel's Grace), which
    lasts the turn (CR 611.2a)."""

    you_cant_lose: bool
    opponents_cant_win: bool
    this_turn: bool


_CANT_LOSE_HALF = "you can't lose the game"
_CANT_WIN_HALF = "your opponents can't win the game"
_GAME_OUTCOME_HALF = rf"(?:{_CANT_LOSE_HALF}|{_CANT_WIN_HALF})"
#: Both halves carry the same duration or neither does: a mixed sentence is
#: not one effect and is left unread.
_GAME_OUTCOME_PROHIBITION_RE = re.compile(
    rf"^(?P<first>{_GAME_OUTCOME_HALF})(?P<turn>(?: this turn)?)"
    rf"(?: and (?P<second>{_GAME_OUTCOME_HALF})(?P=turn))?\.?$",
    re.IGNORECASE,
)


def read_cant_lose_cant_win(text: str) -> GameOutcomeProhibition | None:
    """`text` as a `GameOutcomeProhibition`, or None. Reads "You can't lose
    the game and your opponents can't win the game." (Platinum Angel, Herald
    of Eternal Dawn), its "this turn" form (Angel's Grace) and either half
    alone ("You can't lose the game.", Lich's Mastery). A half repeated, or
    Abyssal Persecutor's reversed "You can't win the game and your opponents
    can't lose the game.", is not this effect."""
    if "the game" not in text:
        return None
    match = _GAME_OUTCOME_PROHIBITION_RE.fullmatch(collapsed(text))
    if match is None:
        return None
    halves = [match.group("first").lower()]
    if match.group("second") is not None:
        halves.append(match.group("second").lower())
    if len(set(halves)) != len(halves):
        return None
    return GameOutcomeProhibition(
        you_cant_lose=_CANT_LOSE_HALF in halves,
        opponents_cant_win=_CANT_WIN_HALF in halves,
        this_turn=bool(match.group("turn")),
    )


from ..ep02_r2_counted_permanents import (  # noqa: E402
    LAYER_SELF_PUMP_GROUP_RE as _R2_SELF_PUMP_GROUP_RE,
)
from ..ep02_r2_counted_permanents import (  # noqa: E402
    layer_group_count_factory as _r2_group_count_factory,
)
from ._common import _COLOR_WORDS, _KNOWN_KEYWORDS, _YOU_CONTROL_ATTACHED_RE  # noqa: E402
from .apply import EffectBuilder, LayerContext  # noqa: E402
from .model import (  # noqa: E402
    AddEveryCreatureType,
    AddSubtype,
    AddSupertype,
    AddType,
    AddTypesAndSubtype,
    AllActivatedAbilitiesGrant,
    AttackingTokensControlledBy,
    BecomeACopy,
    Characteristics,
    Condition,
    ContinuousEffect,
    ControlledCountRequirement,
    ControlledQuality,
    CopySublayer,
    Count,
    CountAttachedWithSubtype,
    CountBoardWhere,
    CountColorsAmongControlledBy,
    CountControlledAndGraveyardCards,
    CountCountersOnIt,
    CountCountersOnObject,
    CountCreaturesWithSubtypesControlledBy,
    CountDevotion,
    CountOtherCreaturesLikeThatOne,
    CountOtherPermanentsWithCounter,
    CountParty,
    CountPermanentsControlledBy,
    CountPermanentsControlledByItsController,
    CountPermanentsWithSubtypeControlledBy,
    CreatureQualifiers,
    CreaturesControlledButNotOwnedBy,
    CreaturesControlledBy,
    CreaturesControlledByQuality,
    CreaturesControlledByWithAnyQuality,
    CreaturesControlledByWithSubtype,
    CreaturesOfManaValueParity,
    CreaturesWithSubtype,
    Duration,
    EquippedCreatureIfToughnessExceedsPower,
    FixedCount,
    GrantHexproofFromItsColors,
    Layer,
    LoseAllLandTypes,
    Modification,
    ModifyPowerToughnessPer,
    OnlyThisIncarnation,
    OtherCreatures,
    PairedPartners,
    PermanentsOfTypes,
    PermanentsOfTypesControlledBy,
    PermanentsWithCounter,
    PermanentsWithName,
    RemainsOnBattlefield,
    RemainsTapped,
    RemoveType,
    Selector,
    SelfIfAttachedCount,
    SelfIfControlsAnyOf,
    SelfIfControlsCounted,
    SelfIfDevotionBelow,
    SetCreatureTypes,
    SetTypesAndSubtypes,
    Sublayer,
    YouStillControl,
    _only,
    _SelfTypeChange,
    _split_and_validate_keywords,
    add_basic_land_types,
    add_subtype,
    add_type,
    all_permanents_controlled_by,
    count_basic_land_types_among_lands_controlled_by,
    count_card_types,
    count_differently_named_controlled_by,
    count_other_creatures_named,
    count_other_creatures_with_keyword,
    count_permanent_cards,
    creatures_controlled_by,
    creatures_controlled_by_opponents_of,
    creatures_controlled_by_power_or_toughness_at_most,
    creatures_controlled_by_toughness_exceeds_power,
    creatures_controlled_by_with_color,
    creatures_controlled_by_with_counter,
    creatures_controlled_by_with_subtype,
    define_power,
    define_power_toughness,
    define_toughness,
    every_creature,
    every_land,
    grant_ability,
    grant_ability_instance,
    grant_keyword,
    lands_controlled_by,
    lose_all_abilities,
    lose_keyword,
    modify_power_toughness,
    modify_power_toughness_per,
    nonbasic_lands,
    only_this_incarnation,
    other_creatures_controlled_by,
    other_transformed_permanents_controlled_by,
    permanents_controlled_by,
    permanents_controlled_by_with_counters,
    qualified_creatures,
    same_name_as,
    self_if_controls,
    self_if_power_negative,
    set_basic_land_type,
    set_colors,
    set_controller,
    set_power_toughness,
    set_power_toughness_to_mana_value,
)
