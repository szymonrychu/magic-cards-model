# PARTIAL PREME run: stopped after 6114 of 16,733 scenarios

PARTIAL: 6114 of 16,733 scenarios of PREME Oracle at the pinned commit (see README.md), cards from
Scryfall's oracle data. A scenario is left out when a card of its setup is not fully
supported by the engine's own verdict. The run was stopped (usage limit) and nothing was rerun with the final
adapter of the 0 scenarios a later adapter change could touch.

| Folder | Run | Passed | Failed | Skipped | Left out: unsupported cards |
|---|---|---|---|---|---|
| core | 1597 | 1031 | 241 | 325 | 407 |
| cards | 3594 | 2881 | 286 | 427 | 516 |
| templates | 0 | 0 | 0 | 0 | 0 |
| interactions | 0 | 0 | 0 | 0 | 0 |
| all | 5191 | 3912 | 527 | 752 | 923 |

Left out, by the engine's verdict on the worst card: silent 709, notice 177, unaudited 37.

## Failures

527 failures: 341 engine, 10 adapter, 0 scenario, 176 not classified.
Classes follow the Comprehensive Rules, not the scenario. They were assigned by cause, mostly
by symptom and card text and not by replaying each scenario; treat a single line as a lead.
`full-run-failures.tsv` has one line per failure: scenario, class, cause. A failure that is
not classified has no class on purpose.

### Engine bugs

| Failures | Cause | CR | What happens, what should | Example |
|---|---|---|---|---|
| 33 | multi-target-spell-applies-all-instructions-to-all-targets | 601.2c, 608.2c | with several targets, every instruction is applied to all of them; each applies only to the target it names | `cards/agony-warp.yaml::same-creature-chosen-for-both-targets` |
| 26 | x-spell-mana-value-ignores-x | 202.3e | a spell with X on the stack has a mana value without X; X counts there | `cards/abiding-grace.yaml::x-creature-in-graveyard-has-x-zero-and-mv-one-is-legal` |
| 19 | aura-entering-uncast-gets-no-host-choice | 303.4f | an Aura put onto the battlefield without being cast gets no choice of host; its controller chooses one | `cards/archon-of-falling-stars.yaml::returned-aura-attaches-to-hexproof-and-obeys-enchant-restriction` |
| 18 | lifelink-simultaneous-damage-split-into-events | 119.9, 702.15e | damage one lifelink source deals at once gains life several times; it is one event per source | `cards/ajanis-pridemate.yaml::one-lifelinker-several-recipients-triggers-once` |
| 16 | until-eot-keyword-grant-not-applied | 611.2a, 613.1f | a keyword granted until end of turn is missing | `cards/aspect-of-manticore.yaml::leaves-battlefield-before-etb-resolves-still-grants-first-strike` |
| 15 | delayed-end-step-return-exile-does-nothing | 603.7 | an exile that returns at the next end step does nothing | `cards/charming-prince.yaml::delayed-trigger-still-returns-if-prince-leaves` |
| 15 | until-leaves-return-uses-the-stack | 610.3 | the return after "until ... leaves" waits on the stack; it happens at once | `cards/archfiend-of-sorrows.yaml::exile-and-return-clears-unearth-effects-on-archfiend` |
| 12 | bestowed-aura-keeps-creature-subtypes | 702.103b, 205.1a | a bestowed Aura keeps creature subtypes | `cards/akroan-conscriptor.yaml::bestowed-aura-becomes-creature-under-aura-controllers-control` |
| 12 | trigger-condition-qualifier-dropped | 603.2 | a trigger fires although a qualifier of its condition is not met | `cards/curse-of-wizardry.yaml::affects-controller-and-opponent-for-chosen-color-only` |
| 10 | surplus-cost-objects-silently-ignored | 601.2b, 601.2h | more objects than a cost asks for are accepted and ignored; the announcement is illegal | `cards/abjure.yaml::cannot-sacrifice-more-than-one-blue-permanent` |
| 9 | mana-ability-with-rider-refused | 605.1a, 605.3b | a mana ability that also does something else is refused; it activates and resolves at once | `cards/barbed-battlegear.yaml::cannot-equip-while-chromatic-sphere-ability-on-stack` |
| 6 | madness-cast-not-offered | 702.35a | a card discarded with madness is not offered for casting | `cards/geier-reach-sanitarium.yaml::simultaneous-madness-on-opponents-turn-reverses-apnap-order` |
| 5 | additional-cost-text-unreadable | 601.2h | an additional cost cannot be read, so the spell cannot be cast | `core/costs.yaml::choice-additional-cost-pay-life-or-sacrifice-creature-or-enchantment` |
| 5 | control-change-does-not-cause-summoning-sickness | 302.6 | a creature that just changed control can tap and attack | `cards/burst-of-speed.yaml::affects-only-creatures-controlled-at-resolution` |
| 5 | enters-effects-ignore-as-entering-characteristics | 614.12 | replacement effects ignore what the permanent will be as it enters | `cards/arlinn-voice-of-the-pack.yaml::wolf-and-werewolf-receives-only-one-counter` |
| 5 | fiery-annihilation-exile-replacement-not-applied | 614.1a | "exile it instead if it would die" is not applied later in the turn | `cards/fiery-annihilation.yaml::can-target-creature-without-equipment` |
| 5 | no-argument-to-name-return-to-hand-additional-cost | 601.2h | no way to name the permanent returned as a cost (engine interface gap) | `cards/devour-in-flames.yaml::return-land-cost-paid-before-responses` |
| 5 | removed-or-face-down-ability-still-triggers | 603.2, 613.1f | an ability that was removed or turned face down still triggers | `cards/cavalry-master.yaml::creature-that-loses-flanking-gets-no-instance-from-cavalry-master` |
| 5 | target-list-qualifier-applied-to-every-type | 601.2c | in "artifact, enchantment or creature with flying" the qualifier binds every type | `cards/broken-wings.yaml::destroys-artifact` |

115 more engine failures are in 62 smaller causes, named in the tsv.

### Adapter bugs left

| Failures | Cause | What is missing |
|---|---|---|
| 6 | ward-payment-api-not-used | the adapter does not pay ward through the engine's ward call |
| 1 | forced-counter-removal-choice-not-auto-answered | a forced counter choice is not answered |
| 1 | forced-sacrifice-cost-not-auto-chosen | a forced sacrifice cost is not chosen |
| 1 | granted-flashback-cast-with-printed-keyword | a second, granted flashback cost cannot be chosen |
| 1 | unspecified-simultaneous-trigger-order | the format does not say in which order equal triggers go |

### Not classified

176 failures, the most frequent symptoms first. A symptom is not a cause.

| Failures | Symptom |
|---|---|
| 23 | <name>: stack: expected |
| 19 | Mismatch: the engine accepted an illegal choice |
| 16 | Mismatch: <object>.zone differs |
| 10 | Mismatch: <object>.life differs |
| 9 | Mismatch: <object>.power differs |
| 7 | Mismatch: <object>.battlefield differs |
| 7 | Mismatch: the engine accepted an illegal special |
| 5 | Unanswered: question without an answer: may |
| 5 | Mismatch: the engine accepted an illegal cast |
| 4 | <name>: crewing <name> needs total power N or greater, but nothing totals N (<name> N.Na) |
| 4 | <name>: N validation error for <name>
  <name> error, <name> is a land (<name> N.N); a lan |
| 3 | Mismatch: <object>.damage differs |

### Wrong scenarios


## Skips by reason

| Scenarios | Reason |
|---|---|
| 120 | expect.object: shown_to, visible_to |
| 91 | setup entry: token_of |
| 53 | illegal choice: trigger_targets never judged |
| 34 | activate: the engine reads no one ability on that line |
| 33 | expect.object: shown_to |
| 31 | expect.object: visible_to |
| 30 | question without an answer: choose_cards |
| 28 | question without an answer: scry |
| 27 | setup.player: counters |
| 22 | answer to a question never asked: option |
| 19 | setup.turn: chooser |
| 15 | question without an answer: choose_a_quality |
| 14 | cast: face |
| 14 | pay shape |
| 12 | illegal choice: creature_type never judged |
| 11 | expect.object: keyword flash |
| 11 | lacks_ability: the engine reads no ability on that line |
| 11 | trigger_order: from |
| 8 | expect.stack: the ability is no printed line of its source |
| 8 | illegal choice: new_targets never asked |
| 8 | illegal choice: new_targets never judged |
| 7 | answer to a question never asked: sacrifice |
| 7 | mode: the engine's options do not read like the card |
| 7 | trigger_order: for |
| 6 | question without an answer: choose_targets |
| 5 | convoke: too many assignments |
| 5 | expect.object: two names |
| 5 | illegal choice: color never judged |
| 5 | illegal choice: search never asked |
| 5 | illegal: refused before its choices |
| 5 | lacks_ability: from |
| 5 | trigger_targets: line |
| 4 | answer to a question never asked: casts |
| 4 | divide: which targets it is among |
| 4 | special: x |
| 4 | trigger_targets: from |
| 3 | answer to a question never asked: may |
| 3 | answer to a question never asked: new_targets |
| 3 | answer to a question never asked: pay_cost |
| 3 | casts: face |
| 3 | expect.object: keyword split second |
| 3 | illegal choice: casts never judged |
| 3 | illegal choice: sacrifice never asked |
| 3 | illegal: the engine takes targets in any order |
| 3 | mode: several modes |
| 3 | no printing |
| 3 | replacement_order: two sources of one name |
| 3 | setup entry: token_name, token_of |
| 3 | targets: an ability on the stack |
| 2 | a line the card does not print |
| 2 | answer to a question never asked: attach |
| 2 | answer to a question never asked: trigger_targets |
| 2 | bind: visible_to |
| 2 | casts: kicked |
| 2 | casts: not cast |
| 2 | casts: x |
| 2 | expect.player: emblems |
| 2 | illegal choice: damage never judged |
| 17 | reasons that occur once |
