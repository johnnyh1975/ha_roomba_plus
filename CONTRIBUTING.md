# Contributing to Roomba+

Issues, translations and pull requests are welcome. For anything larger than a small fix, open an issue first.

- [AGENTS.md](AGENTS.md) has the working rules, for people and coding agents alike: layout, checks, tests, private data, translations, branches.
- The [UX standard](#ux-standard) below says how everything people see is written and arranged. It is as binding as the working rules.

Before you open a pull request, run `bash scripts/check_all.sh`.

## UX standard

It holds for all setup and options dialogs, repairs, entities, actions, error messages, notifications and docs. The [Roomba+ Card](https://github.com/johnnyh1975/ha_roomba_plus_card/blob/main/CONTRIBUTING.md#ux-standard) follows the same twelve rules under the same numbers, worded for a card.

Everything new follows it. Existing texts and dialogs follow step by step. Names of entities, actions and options that people already use change only in a major version, announced in the version before.

### Short and visual

1. **Say what it is for.** Every menu and dialog starts with one sentence: what it is for, and what happens when you submit it.
2. **Short, with details folded.** The help under a field has at most 30 words; the rest goes into the guide for its topic. Values people rarely change go into a collapsed section, below the ones they do. What needs attention comes first, and what is fine is folded.
3. **Pictures before text.** Naming rooms shows the map with their numbers, a care task shows its drawing. Nobody has to look up a number in the diagnostics file.
4. **Every number has a word and leads somewhere.** A number says what it counts and in which unit, and a notice says where to do something about it.

### Clear

5. **Every notice names the next step.** A button does what it says. A repair with a fix button fixes the problem in its dialog. Where Roomba+ cannot fix it, the text says what to do, step by step, or the repair links to the guide.
6. **One name per thing**, the same in entities, actions, options, repairs, docs and the card. Entities of a group carry the group's prefix ([AGENTS.md, rule 7](AGENTS.md#rules)).
7. **Everyday words.** No field names of the robot (`bbrun.hr`), no protocol names (MQTT, SMBus), no internal states or coordinates in a text people read. They belong in the diagnostics download and in attributes.
8. **Say it before something is final.** An action or a button that cannot be undone, or that also changes something at iRobot, says so before it runs. Starting a clean needs no confirmation: it can be stopped.

### Easy to use

9. **One main way.** The entries people need most come first. Where there is only one choice, it is not asked for. **Every kind of robot has the same functions, under the same names**: Classic - ephemeral, Classic - Smart and Prime, unless the robot itself cannot. That nobody has built it yet is no reason. Where a robot cannot, the entity or option is left out, an action says so, and the docs name the reason.
10. **Zero, unknown and missing stay apart.** What the robot does not report is unknown, never 0, and a text says so.
11. **Home Assistant's own building blocks.** Menus, sections, repairs and selectors, no panel of our own, so that light and dark, phone and keyboard work. Colour is never the only sign: a word or an icon goes with it.
12. **Show it before it is merged.** A pull request that changes texts shows them before and after. A new dialog or picture comes with a screenshot on a phone, in light and dark, with invented data only.

### What it is not

Roomba+ starts cleans; it hardly deletes anything. So there are no big delete dialogs, no undo period and no confirmation before a start.
