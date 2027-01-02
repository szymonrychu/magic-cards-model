# The full PREME Oracle run

All 16,733 scenarios of PREME Oracle at the pinned commit (see README.md), cards from
Scryfall's oracle data. A scenario is left out when a card of its setup is not fully
supported by the engine's own verdict. 6,114 scenarios ran before the last three adapter
changes, and the 130 of them those changes could touch ran again; the rest ran with the
final adapter.

| Folder | Run | Passed | Failed | Skipped | Left out: unsupported cards |
|---|---|---|---|---|---|
| core | 1597 | 1030 | 241 | 326 | 407 |
| cards | 9837 | 8040 | 755 | 1042 | 1359 |
| templates | 2273 | 1671 | 172 | 430 | 657 |
| interactions | 445 | 197 | 116 | 132 | 158 |
| all | 14152 | 10938 | 1284 | 1930 | 2581 |

Left out, by the engine's verdict on the worst card: silent 1923, notice 525, unaudited 133.

## Failures

1284 failures: 1155 engine, 108 adapter, 2 scenario, 19 not classified.
Classes follow the Comprehensive Rules, not the scenario. They were assigned by cause, mostly
by symptom and card text and not by replaying each scenario; treat a single line as a lead.
`full-run-failures.tsv` has one line per failure: scenario, class, cause. A failure that is
not classified has no class on purpose.

### Engine bugs

| Failures | Cause | CR | What happens, what should | Example |
|---|---|---|---|---|
| 68 | multi-target-spell-applies-all-instructions-to-all-targets | 601.2c, 608.2c | with several targets, every instruction is applied to all of them; each applies only to the target it names | `cards/agony-warp.yaml::same-creature-chosen-for-both-targets` |
| 59 | mana-ability-with-rider-refused | 605.1a, 605.3b | a mana ability that also does something else is refused; it activates and resolves at once | `cards/barbed-battlegear.yaml::cannot-equip-while-chromatic-sphere-ability-on-stack` |
| 47 | x-spell-mana-value-ignores-x | 202.3e | a spell with X on the stack has a mana value without X; X counts there | `cards/abiding-grace.yaml::x-creature-in-graveyard-has-x-zero-and-mv-one-is-legal` |
| 41 | aura-entering-uncast-gets-no-host-choice | 303.4f | an Aura put onto the battlefield without being cast gets no choice of host; its controller chooses one | `cards/archon-of-falling-stars.yaml::returned-aura-attaches-to-hexproof-and-obeys-enchant-restriction` |
| 36 | until-leaves-return-uses-the-stack | 610.3 | the return after "until ... leaves" waits on the stack; it happens at once | `cards/archfiend-of-sorrows.yaml::exile-and-return-clears-unearth-effects-on-archfiend` |
| 35 | lifelink-simultaneous-damage-split-into-events | 119.9, 702.15e | damage one lifelink source deals at once gains life several times; it is one event per source | `cards/ajanis-pridemate.yaml::one-lifelinker-several-recipients-triggers-once` |
| 31 | mass-pump-sentence-not-applied | 608.2c, 611.2a | a sentence that pumps a group does nothing | `cards/hero-of-precinct-one.yaml::trigger-resolves-before-multicolored-spell` |
| 30 | until-eot-keyword-grant-not-applied | 611.2a, 613.1f | a keyword granted until end of turn is missing | `cards/aspect-of-manticore.yaml::leaves-battlefield-before-etb-resolves-still-grants-first-strike` |
| 29 | trigger-condition-qualifier-dropped | 603.2 | a trigger fires although a qualifier of its condition is not met | `cards/curse-of-wizardry.yaml::affects-controller-and-opponent-for-chosen-color-only` |
| 24 | surplus-cost-objects-silently-ignored | 601.2b, 601.2h | more objects than a cost asks for are accepted and ignored; the announcement is illegal | `cards/abjure.yaml::cannot-sacrifice-more-than-one-blue-permanent` |
| 21 | delayed-end-step-return-exile-does-nothing | 603.7 | an exile that returns at the next end step does nothing | `cards/charming-prince.yaml::delayed-trigger-still-returns-if-prince-leaves` |
| 20 | bestowed-aura-keeps-creature-subtypes | 702.103b, 205.1a | a bestowed Aura keeps creature subtypes | `cards/akroan-conscriptor.yaml::bestowed-aura-becomes-creature-under-aura-controllers-control` |
| 19 | dies-trigger-controlled-by-owner | 603.3a | a dies or leaves trigger belongs to the owner; it belongs to the last controller | `cards/avenging-angel.yaml::stolen-angel-dies-controller-chooses-owners-library` |
| 16 | control-change-does-not-cause-summoning-sickness | 302.6 | a creature that just changed control can tap and attack | `cards/burst-of-speed.yaml::affects-only-creatures-controlled-at-resolution` |
| 15 | madness-cast-not-offered | 702.35a | a card discarded with madness is not offered for casting | `cards/geier-reach-sanitarium.yaml::simultaneous-madness-discards-stack-apnap-and-resolve-spell-before-next-trigger` |
| 15 | own-dies-trigger-misses-source-itself | 603.10a | an ability does not trigger on its own source dying | `cards/crossway-troublemakers.yaml::self-dying-triggers` |
| 14 | activated-ability-ignores-protection-or-hexproof | 702.11b, 702.16b | an ability targets a permanent with protection or hexproof against it | `cards/burning-anger.yaml::enchanted-creature-is-the-source-not-burning-anger` |
| 14 | any-color-mana-accepts-colorless | 105.4 | colorless is accepted where a color must be chosen | `cards/chromatic-lantern.yaml::lands-keep-existing-abilities-and-types` |
| 13 | same-object-accepted-for-another-target | 115.3 | the same object can be chosen twice for one instance of "target" ("up to two target creatures"); that is illegal | `cards/basris-acolyte.yaml::cannot-target-only-other-creature-twice-may-choose-one-target` |
| 12 | may-offered-when-action-impossible | 608.2d | an optional action that cannot be done is still offered | `cards/avenging-angel.yaml::exiled-from-graveyard-before-trigger-resolves-stays-exiled` |
| 12 | removed-or-face-down-ability-still-triggers | 603.2, 613.1f | an ability that was removed or turned face down still triggers | `cards/cavalry-master.yaml::creature-that-loses-flanking-gets-no-instance-from-cavalry-master` |
| 11 | doesnt-untap-next-step-rider-dropped | 502.3 | "doesn't untap during the next untap step" is ignored | `cards/cleric-of-chill-depths.yaml::blocked-creature-stays-tapped-even-after-cleric-leaves-battlefield` |
| 11 | suspended-card-not-targetable-or-offered | 702.62b | a suspended card cannot be targeted | `cards/fury-charm.yaml::removes-single-time-counter-from-suspended-card` |
| 10 | aura-without-legal-host-still-enters | 303.4g | an Aura with nothing to enchant enters or triggers; it stays where it is | `cards/archon-of-falling-stars.yaml::returned-aura-with-no-legal-object-remains-in-graveyard` |
| 10 | cleanup-priority-withdrawn-when-stack-empties | 514.3a | after a trigger in cleanup resolves nobody gets priority again | `cards/abyssal-nocturnus.yaml::cleanup-discard-triggers-gives-priority-and-ends-in-second-cleanup` |
| 10 | copy-new-targets-chosen-as-free-announcement | 707.10c, 115.7d | copy retargeting is one flat choice; each target is changed or kept separately, even if illegal, with the same count | `cards/boulderfall.yaml::copy-keeps-division-and-target-count-while-allowing-new-targets` |
| 10 | enters-effects-ignore-as-entering-characteristics | 614.12 | replacement effects ignore what the permanent will be as it enters | `cards/arlinn-voice-of-the-pack.yaml::wolf-and-werewolf-receives-only-one-counter` |
| 10 | target-list-qualifier-applied-to-every-type | 601.2c | in "artifact, enchantment or creature with flying" the qualifier binds every type | `cards/broken-wings.yaml::destroys-artifact` |
| 9 | lki-of-departed-aura-or-equipment-lost | 113.7a, 608.2h | an ability of a departed Aura or Equipment loses its last known information | `cards/adventuring-gear.yaml::gear-destroyed-before-resolution` |
| 8 | additional-cost-text-unreadable | 601.2h | an additional cost cannot be read, so the spell cannot be cast | `cards/scarscale-ritual.yaml::cost-kills-sole-creature-and-blocks-second-cast` |
| 8 | cant-gain-life-still-fires-gain-triggers | 119.9, 603.2g | "whenever you gain life" triggers while the player cannot gain life; no life is gained, so nothing triggers | `cards/giant-cindermaw.yaml::controller-cannot-gain-life-and-triggers-do-not-fire` |
| 8 | exile-then-return-blink-does-nothing | 608.2c, 400.7 | exile and return in one effect does nothing | `cards/meneldor-swift-savior.yaml::targets-owned-creature-controlled-by-opponent-and-refuses-opponents-owned-creature` |
| 8 | repeated-mode-cannot-reuse-target | 700.2d, 601.2c | a mode chosen twice cannot take the same target again; each instance targets independently | `cards/righteous-confluence.yaml::repeated-targeted-mode-allows-different-or-same-target` |
| 7 | discard-at-random-cost-unbuildable | 701.9b, 601.2h | "discard a card at random" cannot be paid as a cost | `cards/draconian-cylix.yaml::random-discard-paid-on-activation-before-responses-and-stays-discarded` |
| 7 | self-and-target-damage-sentence-does-nothing | 120.3, 608.2c | "deals N damage to any target and M damage to itself" deals nothing; both damages are dealt | `templates/damage-3.yaml::psionic-sliver-deals-2-to-planeswalker-and-3-to-itself` |
| 7 | simultaneous-entries-do-not-see-each-other | 603.6a | permanents entering together do not see each other enter | `cards/hinterland-sanctifier.yaml::two-sanctifiers-entering-together-trigger-each-other` |
| 7 | target-quality-restriction-ignored | 601.2c | a restriction on the target is not enforced | `cards/bedeck-bedazzle.yaml::bedazzle-cannot-be-cast-without-opponent-or-planeswalker-target` |
| 7 | that-many-on-it-bound-to-trigger-source | 608.2c | "that many ... on it" acts on the ability's source, not on the object meant | `cards/necropolis-regent.yaml::surviving-trampling-creature-gets-counters-for-player-damage-only` |
| 7 | where-x-that-creatures-power-counters-not-placed | 608.2h | X defined by a power is never counted; no counters are placed | `cards/hamletback-goliath.yaml::entering-creature-leaves-before-resolution-uses-last-known-power` |
| 7 | x-not-forced-to-zero-on-free-cast | 107.3b | X above 0 is accepted on a cast without paying the mana cost | `cards/gadwick-the-wizened.yaml::cast-for-alternative-cost-x-is-zero` |
| 6 | compound-type-target-read-loosely | 601.2c | "artifact creature" accepts a permanent with only one of the two types | `cards/molten-frame.yaml::destroys-creature-made-artifact-by-liquimetal-coating` |
| 6 | damage-counters-attributed-to-recipient-not-source-controller | 120.3b | poison from infect counts as put by the damaged player | `core/counter-replacements.yaml::vorinclex-modifies-wither-and-infect-damage-counters` |
| 6 | embolden-divided-prevention-unsupported | 601.2d | a divided prevention shield cannot be announced | `core/replacement-and-prevention.yaml::divided-prevention-shield-allocates-at-least-one-and-tracks-independently` |
| 6 | equipped-creature-damage-trigger-fires-for-other-creature | 301.5, 603.2 | "equipped creature deals combat damage" also triggers for other creatures, and while unattached; only the equipped creature counts | `cards/bloodforged-battle-axe.yaml::token-copy-enters-unattached-and-has-all-three-abilities` |
| 6 | fiery-annihilation-exile-replacement-not-applied | 614.1a | "exile it instead if it would die" is not applied later in the turn | `cards/aetherling.yaml::exiled-by-another-spell-in-response-does-not-return` |
| 6 | identical-granted-instances-counted-once | 113.2c | two instances of the same granted triggered ability trigger once; each triggers | `cards/antler-skulkin.yaml::multiple-instances-of-persist-each-trigger-second-does-nothing` |
| 6 | linked-target-restriction-not-rechecked | 608.2b | a restriction between targets is not checked again on resolution | `cards/fiery-annihilation.yaml::bounced-creature-target-does-not-exile-equipment` |
| 6 | moved-source-still-found-after-zone-change | 400.7, 608.2h | an ability whose source left and came back reads the new object; it uses the old object's last known information | `cards/aerie-ouphes.yaml::persist-returns-before-ability-resolves-and-damage-uses-sacrificed-power` |
| 6 | no-argument-to-name-return-to-hand-additional-cost | 601.2h | no way to name the permanent returned as a cost (engine interface gap) | `cards/devour-in-flames.yaml::return-land-cost-paid-before-responses` |
| 6 | opponent-or-planeswalker-target-includes-controller | 601.2c | "opponent or planeswalker" also lets the controller be targeted | `cards/manticore-of-the-gauntlet.yaml::removed-from-stack-when-no-legal-opponent-or-planeswalker` |
| 6 | regeneration-shield-destroyed-twice-by-damage-and-deathtouch | 701.19a, 704.7 | lethal damage and deathtouch destroy twice; one shield covers both | `cards/cudgel-troll.yaml::single-shield-saves-from-simultaneous-lethal-and-deathtouch-damage` |
| 6 | sba-counter-annihilation-missing-from-lki | 704.5q, 704.8 | a creature dying as its +1/+1 and -1/-1 counters annihilate is remembered without them; last known information is taken before state-based actions | `cards/putrid-goblin.yaml::lethal-minus-counters-with-plus-counters-prevent-persist` |
| 6 | sba-not-checked-after-land-play | 704.3 | state-based actions are not checked after a land is played | `cards/aeon-chronicler.yaml::marked-damage-becomes-lethal-when-hand-shrinks-same-turn` |
| 6 | spell-copy-lost-when-original-countered | 707.10, 608.2h | no copy is made once the original spell has left the stack; copy it from last known information | `cards/doublecast.yaml::copy-created-after-original-countered-and-copy-resolves-first` |
| 5 | attacks-while-condition-rechecked-at-resolution | 603.4 | "attacks while you control ..." is checked again on resolution; it is a trigger condition, not an intervening "if" | `cards/courageous-goblin.yaml::losing-power-four-creature-before-resolution-still-resolves` |
| 5 | cast-permission-ignores-adventure-face-types | 716.3a, 601.3e | permissions for creature or permanent spells apply to the Adventure face; only the Adventure's characteristics count | `cards/brightcap-badger-fungus-frolic.yaml::adventure-refused-by-creature-and-permanent-cast-permissions` |
| 5 | control-or-type-change-does-not-remove-from-combat | 506.4 | a creature that changes controller or stops being a creature stays in combat | `core/combat.yaml::control-change-or-losing-creature-type-removes-from-combat` |
| 5 | dealt-damage-by-source-dies-trigger-unsupported | 603.2 | "a creature dealt damage by this dies" never triggers | `cards/axelrod-gunnarson.yaml::damaged-creature-dying-into-alices-graveyard-triggers` |
| 5 | doubling-season-doubles-loyalty-cost | 614.16, 606.4 | Doubling Season doubles the counters of a loyalty cost; it applies only to effects | `cards/doubling-season.yaml::planeswalker-enters-with-double-loyalty-but-loyalty-cost-not-doubled` |
| 5 | face-down-creatures-not-counted | 611.3a, 708.2a | face-down creatures are not counted | `templates/face-down-1.yaml::primal-whisperer-bonus-drops-when-face-down-creature-leaves` |
| 5 | graveyard-static-keyword-grant-not-applied | 113.6b | a static ability that works from the graveyard grants nothing | `cards/anger.yaml::graveyard-timestamp-after-ability-removal-grants-haste-when-mountain-enters` |
| 5 | hand-size-condition-ignored-neheb | 611.3a | "as long as you have one or fewer cards in hand" is ignored; the bonus applies only then | `cards/neheb-the-worthy.yaml::combat-damage-trigger-discards-simultaneously-and-enables-buff` |
| 5 | instead-bonus-ignored-mind-carver | 611.3a | the larger "instead" bonus is never applied | `cards/mind-carver.yaml::bonus-replaces-at-eight-cards-in-opponents-graveyard` |
| 5 | land-card-cannot-be-cast-as-spell-face | 716.3a, 702.37c, 305.9 | a land card cannot be cast as its Adventure or face down; both casts are allowed | `core/adventure.yaml::land-adventure-exile-play-timing-and-land-play-limit` |
| 5 | lose-all-abilities-beats-later-grants | 613.7 | "loses all abilities" also removes grants with a later timestamp | `cards/duskmourns-domination.yaml::equipment-attached-after-domination-grants-abilities-that-stay` |
| 5 | ordeal-sacrifice-clause-not-performed | 608.2c | the Ordeal is not sacrificed by its own ability | `cards/ordeal-of-nylea.yaml::search-up-to-two-allows-zero-and-rejects-three` |
| 5 | simultaneous-entrants-counted-by-enters-effects | 614.12 | a permanent's enters effect applies to others entering at the same time; it applies only once it is on the battlefield | `cards/kinjallis-sunwing.yaml::simultaneous-entry-does-not-tap-opponents-creature` |
| 5 | split-spell-half-mana-value | 709.3b, 202.3d | one half of a split card on the stack has the combined mana value; only the half cast counts | `cards/integrity-intervention.yaml::intervention-illegal-target-gains-no-life` |
| 5 | subtype-permanent-card-search-does-nothing | 701.23a | a search for a Rebel permanent card never happens; the library should be searched | `cards/tracker.yaml::kills-amrou-scout-at-instant-speed-while-scouts-ability-resolves` |
| 5 | turn-face-up-ignores-lose-all-abilities | 702.37e, 702.168d | a face-down permanent that lost all abilities can still be turned face up | `core/disguise.yaml::disguise-losing-abilities-prevents-turning-face-up-and-removes-ward` |
| 5 | unqualified-search-may-fail-to-find | 701.23d | a search for just "a card" allows finding nothing | `cards/rune-scarred-demon.yaml::must-find-a-card-when-library-nonempty` |
| 5 | where-x-power-tokens-ignore-lki | 608.2h | X from the power of a departed creature is not read from last known information | `cards/coffin-purge.yaml::exiling-elenda-from-graveyard-with-dies-trigger-on-stack-uses-lki` |

248 more engine failures are in 140 smaller causes, named in the tsv.

### Adapter bugs left

| Failures | Cause | What is missing |
|---|---|---|
| 15 | ward-payment-api-not-used | the adapter does not pay ward through the engine's ward call |
| 12 | replacement-order-skips-prevention-shield | replacement order skips prevention shield |
| 9 | additional-cost-option-choice-not-passed | the chosen additional cost is not passed on |
| 8 | stack-line-of-departed-source-not-read | expected stack line of a source that left its zone is not resolved |
| 7 | command-zone-emblems-not-bound | emblems in the command zone cannot be bound or inspected |
| 7 | crew-without-named-creatures | crew step without named creatures is not carried out |
| 7 | resolving-spell-label-not-found | the label of a spell that is resolving is not found |
| 5 | empty-choice-question-not-auto-answered | scry or surveil with nothing to choose is not answered |
| 3 | cast-choice-answered-with-cost-list | a casts choice with a discard list answers the card pick with the wrong object |
| 3 | forced-counter-removal-choice-not-auto-answered | a forced counter choice is not answered |
| 3 | granted-flashback-cast-with-printed-keyword | a second, granted flashback cost cannot be chosen |
| 3 | trigger-order-keyword-line-not-matched | trigger_order cannot match a keyword trigger by its card line |
| 2 | flashback-implied-when-scenario-names-no-keyword | a graveyard cast with no "using" is assumed to be flashback |
| 2 | identical-trigger-targets-stack-order-not-honoured | trigger_targets of identical triggers are assigned in the reverse of the stack order the scenario means |
| 2 | illegal-casts-card-not-checked | an illegal 'casts' entry is judged on the yes/no only, never on which card was offered |
| 2 | no-advance-through-untap-and-cleanup | `pass_until: stack_empty` does not go on through cleanup |
| 2 | targetless-trigger-order-not-auto-answered | ordering question with a trigger that has no legal target is not answered |
| 2 | turn-face-up-controller-not-checked | the turning player is not checked; use why_cannot_turn_face_up_as |
| 2 | turn-face-up-using-not-distinguished | disguise, morph and megamorph "using" are all passed as morph |
| 2 | unspecified-simultaneous-trigger-order | the format does not say in which order equal triggers go |
| 1 | adapter-setup-counters-wrong | adapter setup counters wrong |
| 1 | forced-combat-damage-assignment-not-auto-answered | a combat damage assignment with one legal recipient is not auto-answered |
| 1 | forced-sacrifice-cost-not-auto-chosen | a forced sacrifice cost is not chosen |
| 1 | graveyard-top-read-from-oldest-end | expect top/bottom of a graveyard reads from the oldest end, but the newest card is last |
| 1 | identical-replacement-choice-not-auto-answered | a replacement order choice between identical effects is not auto-answered |
| 1 | mana-ability-option-index-not-passed | `ability: N` on a multi-colour land is not turned into the chosen mana colour |
| 1 | pay-excludes-source-named-in-pay | the source of an ability cannot pay for it |
| 1 | phased-out-object-characteristics-read-from-board | adapter reads characteristics of a phased-out object from the board and fails instead of reading the object itself |
| 1 | retarget-offer-with-no-other-target-not-declined | a copy's 'choose new targets' offer with no other legal target is not auto-declined |
| 1 | unpayable-ward-payment-not-auto-declined | a ward payment the player cannot make is not declined automatically |

### Not classified

19 failures, the most frequent symptoms first. A symptom is not a cause.

| Failures | Symptom |
|---|---|
| 5 | <name>: iN no longer exists |
| 2 | Mismatch: <object>.zone differs |
| 1 | <name>: blazer no longer exists |
| 1 | <name>: stack: expected |
| 1 | Mismatch: <object>.battlefield differs |
| 1 | <name>: ooze no longer exists |
| 1 | Mismatch: <object>.hand differs |
| 1 | <name>: hunter no longer exists |
| 1 | <name>: cub no longer exists |
| 1 | Unanswered: question without an answer: choose_targets |
| 1 | Mismatch: <object>.damage differs |
| 1 | <name>: stabN no longer exists |

13 of them (`loser-objects-removed-when-game-ends` in the tsv) expect a two-player game to end with the board as
it was (CR 104.1). The engine removes the loser's objects (CR 104.5, 800.4a). The rules do
not settle which state a finished game shows.

### Wrong scenarios

- `cards/gleaming-barrier.yaml::defender-cannot-attack-and-can-block`: the scenario attacks with the non-active player's creature (CR 508.1a).
- `cards/rune-sealed-wall.yaml::defender-cannot-attack-but-blocks-as-artifact-creature`: the scenario attacks with the non-active player's creature (CR 508.1a).

## Skips by reason

| Scenarios | Reason |
|---|---|
| 352 | expect.object: shown_to, visible_to |
| 212 | setup entry: token_of |
| 153 | illegal choice: trigger_targets never judged |
| 98 | expect.object: shown_to |
| 90 | expect.object: visible_to |
| 84 | question without an answer: scry |
| 78 | activate: the engine reads no one ability on that line |
| 65 | setup.player: counters |
| 64 | question without an answer: choose_cards |
| 54 | answer to a question never asked: option |
| 44 | question without an answer: choose_a_quality |
| 36 | lacks_ability: the engine reads no ability on that line |
| 30 | pay shape |
| 27 | expect.stack: the ability is no printed line of its source |
| 26 | expect.object: keyword flash |
| 22 | illegal choice: creature_type never judged |
| 22 | illegal choice: search never asked |
| 21 | lacks_ability: from |
| 19 | expect.object: a keyword given off the battlefield |
| 19 | setup.turn: chooser |
| 19 | trigger_order: from |
| 18 | illegal choice: color never judged |
| 16 | cast: face |
| 16 | illegal: the engine takes targets in any order |
| 15 | mode: the engine's options do not read like the card |
| 14 | illegal choice: new_targets never judged |
| 14 | trigger_order: for |
| 13 | question without an answer: dredge |
| 12 | answer to a question never asked: sacrifice |
| 12 | question without an answer: choose_targets |
| 10 | divide: which targets it is among |
| 10 | illegal choice: new_targets never asked |
| 9 | answer to a question never asked: new_targets |
| 9 | expect.object: keyword suspend |
| 9 | illegal: refused before its choices |
| 9 | setup entry: token_name, token_of |
| 8 | illegal: the engine reads no ability |
| 8 | special: x |
| 8 | trigger_targets: line |
| 7 | no printing |
| 6 | answer to a question never asked: casts |
| 6 | answer to a question never asked: choose |
| 6 | expect.object: keyword madness |
| 6 | expect.player: emblems |
| 6 | trigger_targets: from |
| 5 | answer to a question never asked: search |
| 5 | cast using alternative |
| 5 | cast: a face or a printed cost with other announcements |
| 5 | casts: face |
| 5 | convoke: too many assignments |
| 5 | expect.object: two names |
| 4 | answer to a question never asked: may |
| 4 | answer to a question never asked: pay_cost |
| 4 | expect.object: keyword split second |
| 4 | question without an answer: may |
| 4 | replacement_order: two sources of one name |
| 4 | step named pregame |
| 4 | targets: an ability on the stack |
| 3 | a line the card does not print |
| 3 | attack: enlist |
| 3 | cast: with |
| 3 | casts: kicked |
| 3 | casts: x |
| 3 | illegal choice: casts never asked |
| 3 | illegal choice: casts never judged |
| 3 | illegal choice: damage never judged |
| 3 | illegal choice: sacrifice never asked |
| 3 | illegal: the engine lists no way to cast this without paying |
| 3 | label <label> names no card of the setup |
| 3 | mode: several modes |
| 2 | answer to a question never asked: attach |
| 2 | answer to a question never asked: graveyard_order |
| 2 | answer to a question never asked: scry |
| 2 | answer to a question never asked: trigger_order |
| 2 | answer to a question never asked: trigger_targets |
| 2 | bind: shown_to, visible_to |
| 2 | bind: visible_to |
| 2 | cast: as |
| 2 | casts: face, pay |
| 2 | casts: not cast |
| 2 | choose: a matcher |
| 2 | expect.object: keyword flashback |
| 2 | expect.object: keyword improvise |
| 2 | expect.object: keyword megamorph |
| 2 | lacks_ability: off the battlefield |
| 2 | question without an answer: order_triggers |
| 22 | reasons that occur once |
