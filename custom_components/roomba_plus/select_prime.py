"""Multi-step Prime settings, as select entities.

WHY SELECTS AND NOT MORE SWITCHES.

The four setting switches cover the booleans -- child lock, eco charging,
two-pass, extra suction. Suction LEVEL and pad wetness are graduated, and
a switch cannot express three or four steps.

It also lights up something in the xiaomi-vacuum-map-card: its menu icons
read a select entity's `options` attribute and offer them as a map-side
menu. So a select is not just the right entity type, it is the one that
card knows how to use.

WHAT IS OFFERED AND WHAT IS NOT.

`suctionLevel` is offered. Real values 2, 3 and 4 appear in two testers'
per-room operating-mode defaults, mapped to the profiles the app calls
light, normal and deep. 1 and 0 have never been observed, so they are not
offered: a level the robot rejects would fail silently, and a level that
means something else entirely would be worse. Since 4.8 it is not written
to the robot's settings but sent with each start (PrimeSuctionLevelSelect).

`padWetness` is offered where the robot has a wetness choice (`ppWetLvl`
above 1, or not yet said) as `prime_pad_wetness`. Since 4.9.0b3 it is
not written to the robot's settings either but sent with each start
(PrimePadWetnessSelect), under the key the app picks by `ppWetLvl`.
Classic offers two selects, one per pad type, because its wire format
has two fields.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.exceptions import ServiceValidationError
from homeassistant.core import callback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoredExtraData, RestoreEntity

from .const import (
    CLEANING_MODES_PRIME,
    cleaning_mode_select_unique_id,
    cleaning_modes_available,
    cleaning_modes_for,
)
from .models import ConnectionType
from .entity import IRobotEntity
import contextlib
from homeassistant.helpers.dispatcher import async_dispatcher_send
from .prime_room_map import SIGNAL_PRIME_MAP_CHOSEN, SIGNAL_PRIME_ROOM_NAMES
from .commands import ZID_PREFIX
from .structural_failures import record_failure, record_success
from .const import DOMAIN
from .robot_log import robot_logger
from .prime_rest import prime_rest
from .prime_start_choice import (
    PRIME_SUCTION_LEVELS,
    SIGNAL_SUCTION_PICK,
    SIGNAL_WETNESS_PICK,
    last_start_command,
    prime_suction_choice,
    prime_wetness_choice,
    set_prime_suction_pick,
    set_prime_wetness_pick,
    start_marker,
)

if TYPE_CHECKING:
    from .models import RoombaConfigEntry

_LOGGER = logging.getLogger(__name__)

#: Suction levels, keyed by the value the robot uses.
#:
#: CONFIRMED from two independent captures of `operating_mode_defaults`,
#: where each room stores a suctionLevel alongside a profile name:
#:
#:     2 -> "light"    3 -> "normal"    4 -> "deep"
#:
#: The option strings are the profile names rather than the numbers,
#: because that is what the iRobot app showed and what a user recognises.
#: Automations should target them by name for the same reason.
#:
#: SHOWN BY THE LEVEL'S NAME (4.8). The app calls the levels Low, Medium,
#: High, Maximum (3.4.1; the enum is LOW=1 .. TURBO=4), and its Standard
#: is 2 (APK_SAUGSTUFE_RECHERCHE). So "light" (2) shows as Medium,
#: "normal" (3) as High, "deep" (4) as Maximum, as the sensor names the
#: same numbers. The option keys stay until 5.0: automations name them.
#:
#: LEVEL 1 AND THE ROBOT'S OWN RANGE (4.9). The app offers 1 up to
#: `cap.suctionLvl` (a count), and its Light preset is 1; the select
#: offered 2-4 on every robot. Level 1 is "low"; the range is the
#: robot's (prime_start_choice.suction_levels).
SUCTION_LEVELS: dict[int, str] = PRIME_SUCTION_LEVELS


#: THE SIX CONTROLS FROM ISSUE #46, and the value sets are the vendor's
#: rather than this project's.
#:
#: Every set below comes from an enum in app 3.0.0, not from the
#: per-SKU picker lists. That distinction cost real work to find and it
#: matters: `getListBySKU` returns what one product mode's picker shows,
#: and a robot can sit outside it. @chairstacker's reports
#: `autoevacFreq = 1` and `pwReturn = 2` -- neither value appears in the
#: SKU list for his model, and both are correct.
#:
#: A picker built from the narrow list could not have represented his
#: robot's own settings, and his first tap would have changed a setting
#: he never chose to change.

#: `padDryDur` -- how long the dock runs the dryer, in hours.
#:
#: `DryDurType` (app 3.0.0): two=2, three=3, four=4, five=5, six=6.
#:
#: AN EARLIER VERSION OF THIS NOTE SAID NO VENDOR ENUM EXISTED, and
#: that the range was inferred from two field captures. It was written
#: while the Dart snapshot was still considered unreadable. It is
#: readable, `DryDurType` is in it, and the inferred range happened to
#: be exactly right -- which is luck, not method, and would not have
#: been worth relying on.
PAD_DRY_DURATIONS: dict[int, str] = {
    2: "2_hours", 3: "3_hours", 4: "4_hours", 5: "5_hours", 6: "6_hours",
}

#: `pwHeat` -- heated water for pad washing.
#:
#: `HeatType` (app 3.0.0): noHeat=0, defaultHeat=1, highHeat=2.
#:
#: THE MIDDLE ONE IS "DEFAULT", NOT "LOW". An earlier version of this
#: table labelled them off/low/high, which reads as three intensities
#: with the middle one below normal. The vendor's own name says the
#: opposite: 1 is the standard heated setting and 2 is the elevated one.
PAD_WASH_HEAT_LEVELS: dict[int, str] = {
    0: "no_heat", 1: "default_heat", 2: "high_heat",
}

#: `dock.cap.pw` level -> which `HeatType` values that dock offers.
#:
#: `DockPadWashingType` (app 3.0.0) turns what this project treated as
#: an opaque graduated flag into four named states:
#:
#:     0  notSupported        no pad washing at all
#:     1  supported           washing, no heat        <- @chairstacker
#:     2  heatedSupported     adds the default heat
#:     3  highHeatSupported   adds high heat
#:
#: TWO HEAT SETTINGS EXIST AND THIS IS THE GLOBAL ONE.
#:
#: @ratpic83 found `heated_water` per room and per operating mode, under
#: `rooms_metadata[].operating_mode_defaults`, and reasonably asked
#: whether an account-wide select can represent it at all.
#:
#: It can, because they are different fields. `pwHeat` is one of the 24
#: writable rw-settings; `heatedWater` is a field of `CommandParamsDTO`,
#: sent WITH a cleaning command. What he saw are the per-room DEFAULTS
#: for that command parameter -- all `None` on his robot, meaning
#: nothing has been set away from the default.
#:
#: SAME SHAPE AS `swScrub`: a household setting and a per-region
#: parameter for the same idea. Here this project exposes the household
#: one and offers the per-region parameter nowhere, which is a gap rather
#: than an error. (For `swScrub` it is the other way round since
#: 4.5.0b5: per region in clean_room, no household switch -- see
#: roombapy-prime's ScrubSupport.)
#:
#: SO THE OPTION SET PLAUSIBLY DEPENDS ON THE DOCK -- and "plausibly"
#: is the honest word, because this is an inference from the enum's own
#: member names and not a gate anyone has read in the app.
#:
#: THE RESEARCH WARNS ABOUT EXACTLY THIS GUESS. Its correction table
#: records "Vermutung: Gate über dock.cap.pw" as **wrong** for the
#: neighbouring wash-frequency screen: `setWashFreq` calls
#: `ProductMode::getModeBySku()` first, so the SKU decides which UI
#: appears, not a capability field. Nobody has read what gates `pwHeat`.
#:
#: KEPT ANYWAY, and the reason is the direction of the risk. A dock at
#: level 2 offered high heat would accept the write and not produce it
#: -- silent. The fallback is fail-open, so an unreported `pw` still
#: offers everything, and key presence catches the common case on its
#: own. If this turns out to be the wrong gate, the symptom is a
#: missing option on a capable dock, which someone reports.
#:
#: chairstacker's dock reads `pw: 1`, which is why he has no `pwHeat`
#: key at all and why this control will not appear for him. Key presence
#: catches that case; this table catches the one key presence cannot --
#: a dock that HAS the key but not every level.
#:
#: LEVEL 4 SINCE APP 3.2.0, `deepHotWaterWashSupported`, and the gate is
#: read now rather than inferred. `WashHeatViewModel.initData` offers
#: noHeat/defaultHeat/highHeat from `pw` 3 up, noHeat/defaultHeat at 2,
#: and nothing below -- so 4 offers what 3 does. The new
#: `HeatType.deepHeat` (3) is not offered on any dock; the app uses its
#: title to name highHeat "deep heat" on R10 and X10 models.
_PAD_WASH_HEAT_LEVELS_BY_CAP: dict[int, tuple[int, ...]] = {
    0: (),
    1: (),
    2: (0, 1),
    3: (0, 1, 2),
    4: (0, 1, 2),
}


def _pad_wash_heat_options(dock_cap: Any) -> dict[int, str]:
    """The heat levels this dock offers.

    UNKNOWN MEANS OFFER EVERYTHING, the same fail-open contract used
    throughout this file: a dock that has not reported `pw` gets the
    full set rather than an empty control."""
    level = getattr(dock_cap, "pad_wash", None) if dock_cap is not None else None
    allowed = _PAD_WASH_HEAT_LEVELS_BY_CAP.get(level) if isinstance(level, int) else None
    if allowed is None:
        return dict(PAD_WASH_HEAT_LEVELS)
    return {v: label for v, label in PAD_WASH_HEAT_LEVELS.items() if v in allowed}

#: `pwAreaInterval` -- wash the pad every N units of area.
#:
#: `ReturnByArea` (app 3.0.0). Only meaningful while `pwReturn` is 2.
#:
#: THE APP OFFERS THREE OF THESE AND CALLS ONE OF THEM 5.
#: @ratpic83's AutoWash screen has a three-way frequency picker --
#: "Hoch (5 m²) · Mittel (10 m²) · Niedrig (15 m²)" -- against the five
#: values this enum declares. There is no 5 in `ReturnByArea`, so the
#: app is almost certainly displaying 6 rounded, and 10 and 15 are the
#: only two that line up cleanly on both sides.
#:
#: KEPT AT FIVE, and the difference is the point rather than a problem:
#: 8 and 20 are the vendor's own values and unreachable from their own
#: UI. Narrowing to match the app would remove two settings the robot
#: accepts, on the strength of one screenshot from one product mode.
#:
#: WHAT WOULD CHANGE THIS: a robot that rejects 8 or 20, or a second
#: app screen showing a different three. Neither has been seen.
PAD_WASH_AREA_INTERVALS: dict[int, str] = {
    6: "6", 8: "8", 10: "10", 15: "15", 20: "20",
}

#: `pwTimeInterval` -- wash the pad every N minutes.
#:
#: `ReturnByTime` (app 3.0.0). Only meaningful while `pwReturn` is 1.
PAD_WASH_TIME_INTERVALS: dict[int, str] = {
    10: "10", 15: "15", 20: "20", 25: "25",
}

#: `pwReturn` -- TWO RANGES IN ONE FIELD, and that is the vendor's
#: design, not a modelling choice here.
#:
#: `ReturnByMode` (app 3.0.0) declares six values:
#:
#:     0/1/2       evRoom, byTime, byArea -- WHEN to return
#:     100/101/102 mission, refill, refillAndRoom -- WHAT ELSE the
#:                 return is for
#:
#: THE UPPER THREE WERE LABELLED Standard/Medium/High AND THAT WAS
#: INVENTED. `ReturnByMode` names them `mission`, `refill` and
#: `refillAndRoom`; nothing in the extract calls them levels, and
#: nothing grades them. The labels came from an assumption that a
#: three-value range must be a scale.
#:
#: WHAT IT COST, and this is why it is worth the paragraph.
#: @ratpic83 opened the select, read "standard | medium | high" beside
#: a dock reporting `pw: 3`, and reported that the three heat levels
#: were present and confirmed -- a completely reasonable reading of
#: what we showed him. He then went into the app, found no heat control
#: anywhere, and retracted his own correct observation to apologise for
#: "noise". The noise was ours.
#:
#: A WRONG LABEL DOES NOT STAY INSIDE THE CODE. It becomes a field
#: report, and then a retraction of a field report.
#:
#: ONE ENTITY, NOT TWO. `_updateWashFreqByType` branches on the value's
#: type and writes this single field; splitting the ranges into two
#: entities would mean two controls fighting over one wire key.
#:
#: THE APP'S OWN DESCRIPTIONS, FIELD-CAPTURED, AND THEY ARE CUMULATIVE.
#: @chairstacker's Mop Wash Frequency screen (app 3.0.0) spells out what
#: each of the upper three does, and it maps onto the vendor names one
#: for one:
#:
#:   100 mission        "Standard -- before and after cleaning routines"
#:                      CONFIRMED BOTH WAYS: @chairstacker wrote 100
#:                      from Home Assistant and his app showed
#:                      "Standard". The mapping is no longer inferred
#:                      from screenshots of one direction.
#:   101 refill         "Medium   -- DURING REFILLS, and before and after"
#:   102 refillAndRoom  "High     -- IN BETWEEN ROOMS, during refills,
#:                                   and before and after"
#:
#: Each adds a trigger to the one below it. The first labels here said
#: "At mission end", "On refill" and "On refill or new room" -- the
#: first is wrong (it is before AND after) and the other two read as
#: exclusive when they are additive.
#:
#: AND THIS SETTLES THE HEAT QUESTION FOR GOOD. @ratpic83 read
#: standard/medium/high beside a dock reporting `pw: 3` and concluded
#: they were heat levels. They are wash FREQUENCY, and the app says so
#: in its own subtitles.
#:
#: A BEHAVIOUR REPORT WORTH KEEPING. @chairstacker set Medium (101) in
#: the iRobot app and his robot became unusable for mopping: it entered
#: the room, spun on its axis, announced a mid-session pad wash,
#: returned to the dock, washed, came back -- five times before he
#: stopped it. Vacuum-only runs were fine. Setting `byArea` (2) from
#: Home Assistant restored normal behaviour.
#:
#: THE FIRST EXPLANATION WAS WRONG, AND HE DISPROVED IT IN A DAY.
#:
#: His dock reports `cap {evac, pd, pw, pwo}` and no `fr`, so "wash
#: during refills" on a dock that cannot refill looked like a plausible
#: loop. He then set STANDARD (100) -- which washes before and after a
#: routine and involves no refill at all -- and got exactly the same
#: behaviour.
#:
#: So it is not the refill trigger. WHAT MISBEHAVES IS THE UPPER RANGE
#: AS A WHOLE. On his robot 100 and 101 both loop, and `byArea` (2)
#: works. The lower range is fine; the upper range is not honoured,
#: whatever the app offers.
#:
#: A MECHANISM THAT FITS EVERY OBSERVATION, offered as a hypothesis
#: because nobody can read that firmware.
#:
#: The three upper values are CUMULATIVE, and the app's own subtitles
#: say what they share: all three wash "before and after cleaning
#: routines". That trigger is the ONLY thing common to 100, 101 and 102
#: that `byArea` does not have.
#:
#: Now read his sequence again: enter the room, spin twice (the start
#: sequence), announce a wash, go to the dock, wash, come back -- and
#: repeat. If the robot treats RESUMING after a mid-mission dock visit
#: as starting a routine, then "wash before the routine" fires again on
#: every return. It never gets past its own first step.
#:
#: AND THE DRYING IS THE STRONGEST EVIDENCE YET. On the run he made
#: with `mission` (100) set from Home Assistant, the dock started PAD
#: DRYING after the mid-mission wash -- which he had not seen on the
#: earlier attempts and flagged himself as possibly a red herring.
#:
#: It is not. Drying is end-of-routine behaviour. A robot that washes
#: AND dries in the middle of a clean has decided the routine is over.
#: Combined with it then setting off again, that is the robot cycling
#: through routine-end and routine-start rather than failing to leave
#: the dock -- and "before and after cleaning routines" fires on both
#: edges of exactly that cycle.
#:
#: THIS PREDICTS THINGS, WHICH IS WHY IT IS WORTH WRITING DOWN:
#:   - 102 loops too (it includes the same trigger) -- untested, and
#:     not worth a wasted mopping run to confirm
#:   - `byTime` and `evRoom` do NOT loop (no event trigger)
#:   - vacuum-only runs are unaffected, which is what he saw
#:
#: AND IT EXPLAINS WHY THE APP CANNOT HELP HIM. `v3_sku_value_lists.json`
#: gives `pwReturn: [100, 101, 102]` as the STANDARD list -- the lower
#: range appears in no SKU list at all. iRobot's app is built to offer
#: only the upper range, so on a robot where that range loops, every
#: value the app can write is broken and the one that works is one the
#: app never shows.
#:
#: NOT GATED, and now for a better reason than "one robot is not a
#: rule". A gate would have to hide 100/101/102 from robots like his,
#: and nothing yet distinguishes his from @ratpic83's -- whose app
#: shows an entirely different picker for the same field on the same
#: robot model.
#:
#: AN EARLIER VERSION OF THIS PARAGRAPH ARGUED that hiding the three
#: would remove the recovery path. That is wrong, and worth correcting
#: rather than deleting: hiding 100/101/102 leaves 0/1/2, which IS the
#: recovery path. The argument was against hiding them for EVERYONE and
#: got used against hiding them for HIS robot, which is a different
#: question with a different answer.
#:
#: SO THE OBSTACLE IS IDENTIFICATION, NOT DESIRABILITY. This select
#: offers a user three values that make his robot unusable for mopping,
#: and "the app offers them too" is no defence -- writing one from Home
#: Assistant produces the same loop. If we could tell his robot from
#: one where the upper range works, withholding them would be right.
#:
#: WHAT WOULD SETTLE IT: one Combo with a `pw: 3` dock setting
#: `mission` (100) and running a mop job. Loops -> the range is broken
#: everywhere and hiding it is a decision about all Prime robots.
#: Works -> the dock capability separates them and a gate on `pw` has
#: two data points instead of one.
#:
#: RECORDED SO THE NEXT REPORT IS A LOOKUP. "My robot keeps returning
#: to the dock while mopping" -> read `pwReturn`; if it is 100, 101 or
#: 102, write `by_area` from Home Assistant, which the app may not
#: offer.
#:
#: TWO TESTERS, TWO DIFFERENT SCREENS, SAME APP VERSION. Before reading
#: any of this as "3.0.0 removed the area options": @ratpic83's Mop
#: Wash Frequency picker on app 3.0.0 shows three AREA presets --
#: 5, 10 and 15 m² -- while @chairstacker's shows Standard/Medium/High
#: with no areas at all. Both are 405 Combos; their DOCKS differ
#: (`pw: 3` against `pw: 1`).
#:
#: So the picker is not the same everywhere, and neither the removal
#: nor the loop generalises from one household to the other. What
#: generalises is the field: six values in two ranges, whatever any one
#: app build chooses to show.
#:
#: THE APP COULD NOT UNDO IT. Its picker offers only 100/101/102; his
#: previous area-based setting had vanished with the 3.0.0 update.
#: Home Assistant could write `byArea` because this control carries
#: both ranges -- which is the concrete payoff of modelling the field
#: as the vendor declares it rather than as the app presents it.
#:
#: THE APP SHOWS A THIRD THING AGAIN. @ratpic83's AutoWash screen has
#: exactly two entries -- wash frequency and dry duration -- and the
#: frequency picker offers three AREA presets (5/10/15 m²), not modes.
#: So the vendor's own UI collapses `byArea` plus an interval into one
#: three-way choice, which is neither of this field's ranges.
PAD_WASH_RETURN_MODES: dict[int, str] = {
    0: "after_each_room",
    1: "by_time",
    2: "by_area",
    100: "mission",
    101: "refill",
    102: "refill_and_room",
}

#: `autoevacFreq` -- how often the dock empties itself.
#:
#: `ClearFreqType` (app 3.0.0). WHICH SUBSET APPLIES DEPENDS ON
#: `cap.autoevac`, so this full map is filtered per robot at setup --
#: see _autoevac_options().
AUTOEVAC_FREQUENCIES: dict[int, str] = {
    0: "every_routine",
    1: "every_2_routines",
    2: "every_3_routines",
    4: "on_dock_return",
    10: "10", 15: "15", 25: "25", 30: "30", 50: "50",
}

#: `CapAutoEvac` level -> which `ClearFreqType` values that level offers.
#:
#: CONFIRMED AGAINST HARDWARE AND A SCREENSHOT. @chairstacker reports
#: `cap.autoevac = 1` and `autoevacFreq = 1`; his Auto-Empty Frequency
#: screen shows exactly three options. Level 1 is `freqModes`, and
#: `freqModes` is 0/1/2. The two numbers and the picture agree.
#:
#: @utkjmitch reports `cap.autoevac = 1` with NO `autoevacFreq` key and
#: no picker anywhere in the app. So the capability says which values
#: apply IF there is a control; key presence says whether there is one.
#: Both rules are needed and neither replaces the other.
_AUTOEVAC_LEVELS: dict[int, tuple[int, ...]] = {
    0: (),                                    # taskEndOnly: no choice
    1: (0, 1, 2),                             # freqModes
    2: (0, 1, 2, 10, 15, 25, 30, 50),         # freqWithArea
    3: (0, 1, 2, 4, 10, 15, 25, 30, 50),      # taskEndOrDockReturn
}


#: SKU-narrowed option lists (`getListBySKU`, app 3.0.0).
#:
#: FIVE PRODUCT MODES SEE FEWER OPTIONS than the enums declare, and the
#: vendor narrows per ProductMode index rather than per capability:
#:
#:     G2 robot_415_combo   R2 robot_575_combo   Z1 robot_875
#:
#: N2 (robot_515_combo) and V1 (robot_615_combo) appear in the vendor's
#: branch table with NO overrides of their own -- they take the standard
#: lists. An earlier version of this comment listed all five as narrowed
#: because the report's prose names five special cases; two of them are
#: special only in having their own branch.
#:
#: NONE OF THE CURRENT TESTERS IS ONE OF THESE -- G1, N1, W1, Y3 and Y4
#: all take the standard lists. But V1 and Z1 were added to
#: `PRIME_SKU_PREFIXES` in the same session as these controls, so a
#: robot that only just became recognisable would have been offered
#: intervals its own app does not show.
#:
#: THE BRANCH ASSIGNMENT IS PARTLY INFERRED, and the source says so: the
#: assembler does not separate the branches cleanly, and the mapping
#: rests on agreement with `product_profile.json` from 2.2.4. Where the
#: two agree it is solid; N2 and V1 have no list of their own and share
#: a branch with a neighbour.
#:
#: SO NARROWING IS APPLIED ONLY WHERE BOTH SOURCES AGREE. A wrong
#: narrowing hides an option a robot supports, which is worse than
#: offering one it does not -- the second gets rejected, the first is
#: invisible.
#: CORRECTED AGAINST `v3_sku_value_lists.json`. The first version of
#: this table was written from the research report's PROSE and had
#: seven of its ten entries wrong -- padDryDur overrides invented for
#: G2, N2 and R2, a pwTimeInterval override invented for V1 and Z1, a
#: pwAreaInterval override invented for N2, and Z1's real
#: `autoevacFreq` narrowing missed entirely.
#:
#: The data file was in the same package the whole time. Reading the
#: summary of a table instead of the table is the same failure this
#: project keeps finding, one level up: the summary said five SKUs are
#: narrowed, which is true, and said nothing reliable about which
#: fields.
_SKU_VALUE_LISTS: dict[str, dict[str, tuple[int, ...]]] = {
    "G2": {"pwAreaInterval": (6, 8, 10)},
    "R2": {"pwAreaInterval": (10, 15, 20)},
    "Z1": {"padDryDur": (4, 5, 6), "autoevacFreq": (0, 15, 30)},
}


def _sku_narrowed(wire_key: str, sku: str | None, values: dict[int, str]) -> dict[int, str]:
    """The options this robot's product mode offers.

    Unknown SKU means offer everything, the same fail-open contract used
    for capabilities: a robot whose SKU has not arrived should get the
    full list rather than an arbitrary subset.
    """
    if not sku:
        return values
    allowed = _SKU_VALUE_LISTS.get(sku[:2].upper(), {}).get(wire_key)
    if not allowed:
        return values
    return {v: label for v, label in values.items() if v in allowed}


def _autoevac_options(cap: Any) -> dict[int, str]:
    """The auto-evacuation values this robot's capability level offers.

    UNKNOWN MEANS OFFER EVERYTHING, the same contract the rest of this
    file uses: a robot that has not reported `cap.autoevac` gets the
    full set rather than an empty control. Only a level the vendor
    defines narrows it, and only `taskEndOnly` empties it entirely.

    NOT NARROWED BY SKU, AND A SCREENSHOT SAYS WHY. `getListBySKU`
    reports a standard `autoevacFreq` list of [0, 10, 15, 25, 30] --
    area-based values only. @chairstacker's robot is a G1, which takes
    that standard list, and his Auto-Empty Frequency screen shows
    exactly three options: every routine, every 2, every 3. That is
    0/1/2, and none of them is in the SKU list.

    His `cap.autoevac` reads 1 (`freqModes`), which predicts 0/1/2
    exactly. So the capability decides this control and the SKU list
    does not -- and the SKU extraction says of itself that its branch
    assignment is partly inferred. A photograph outranks it.
    """
    level = getattr(cap, "autoevac", None) if cap is not None else None
    allowed = _AUTOEVAC_LEVELS.get(level) if isinstance(level, int) else None
    if allowed is None:
        return dict(AUTOEVAC_FREQUENCIES)
    return {v: label for v, label in AUTOEVAC_FREQUENCIES.items() if v in allowed}


@dataclass(frozen=True, kw_only=True)
class PrimeSelectDescription(SelectEntityDescription):
    """One graduated rw-settings value."""

    #: The wire key set_setting() takes.
    wire_key: str
    #: The RobotSettings attribute the value reads back from. Named
    #: separately because the two differ, and assuming they match has
    #: produced false "field missing" reports in this project before.
    model_attr: str
    #: Robot value -> option string.
    values: dict[int, str]
    #: cap flag that must not be explicitly 0. None means always offer --
    #: unknown is not absent, only an explicit 0 is.
    cap_attr: str | None = None


#: `padWetness.padPlate` — how wet the mopping pad is kept.
#:
#: The range is the app's (APK_WISCHNAESSE_RECHERCHE, 8.12.): level 1 up
#: to `cap.ppWetLvl`, a count, and at most 3; vendor enum CleanWaterLevel.
#: The app knows no 4. A robot reporting `padPlate: 4` (@chairstacker,
#: beside `ppWetLvl: 3`) most likely got it from this select's own
#: write before 4.9.0b3, when it was still a setting.
PAD_WETNESS_LEVELS: Final[dict[int, str]] = {1: "1", 2: "2", 3: "3"}


def _wetness_levels(cap: Any) -> int | None:
    """How many wetness levels the robot offers, from `ppWetLvl`; None
    while it has not said."""
    count = getattr(cap, "pp_wet_lvl", None) if cap is not None else None
    if not isinstance(count, int) or isinstance(count, bool):
        return None
    return 0 if count <= 1 else min(count, 3)


def _wetness_options(levels: int | None = None) -> dict[int, str]:
    """The wetness levels to offer: 1 up to the robot's count, all three
    while it has not said, none for 0. A last start's level outside them
    still shows (PrimePadWetnessSelect.options)."""
    if levels == 0:
        return {}
    count = 3 if levels is None else levels
    return {level: name for level, name in PAD_WETNESS_LEVELS.items() if level <= count}


#: WHICH VENDOR ENUM EACH VALUE SET COMES FROM, declared so a guard can
#: check it rather than a reader having to remember.
#:
#: Two of these were built from recall while the extract sat unread:
#: `padDryDur` shipped claiming no enum existed, and `pwHeat` shipped
#: with wrong labels and no dock gate. Both were caught by somebody
#: asking. This table is what replaces asking.
#:
#: DECLARED, NOT DISCOVERED. Matching value sets against the extract by
#: shape produces false hits -- `{0, 1, 2}` matches four different
#: vendor enums. A match only means something when the name came first.
#:
#: A set with no vendor enum belongs here with None and a reason, not
#: absent from the table.
VENDOR_ENUM_SOURCES: dict[str, str | None] = {
    # The levels are CleanWindSuction's (silent 1 .. max 4); the option
    # keys are this project's, kept until 5.0 (APK_SAUGSTUFE_RECHERCHE).
    "SUCTION_LEVELS": "CleanWindSuction",
    "PRIME_SUCTION_LEVELS": "CleanWindSuction",
    # CleanWaterLevel few 1, more 2, veryMore 3 (APK_WISCHNAESSE_RECHERCHE).
    "PAD_WETNESS_LEVELS": "CleanWaterLevel",
    "PAD_DRY_DURATIONS": "DryDurType",
    "PAD_WASH_HEAT_LEVELS": "HeatType",
    "PAD_WASH_AREA_INTERVALS": "ReturnByArea",
    "PAD_WASH_TIME_INTERVALS": "ReturnByTime",
    "PAD_WASH_RETURN_MODES": "ReturnByMode",
    "AUTOEVAC_FREQUENCIES": "ClearFreqType",
    # Capability LEVELS rather than setting values: the keys are
    # cap values and the payload is which setting values that level
    # permits. Checked against the cap enum's own value set.
    "_AUTOEVAC_LEVELS": "CapAutoEvac",
    "_PAD_WASH_HEAT_LEVELS_BY_CAP": "DockPadWashingType",
}


#: VENDOR VALUES LEFT OUT OF A PICKER ON PURPOSE (4.3.4), each with its
#: reason. App 3.2.0 added one value to each of these enums and offers
#: neither on any screen. scripts/check_vendor_value_tables.py and the
#: tests read this; a value listed here that the table has, or the enum
#: lacks, fails them as stale.
VENDOR_VALUES_NOT_OFFERED: dict[str, dict[int, str]] = {
    "PAD_WETNESS_LEVELS": {
        0: "CleanWaterLevel.none: no wetness, the mode that only vacuums",
        101: "CleanWaterLevel.sprayWater: never sent as padWetness (buildByValues keeps 1-3)",
    },
    "PAD_WASH_HEAT_LEVELS": {
        3: (
            "HeatType.deepHeat: WashHeatViewModel.initData offers noHeat, "
            "defaultHeat and highHeat from dock.cap.pw 3 up, level 4 "
            "included. deepHeat's title only renames highHeat on R10/X10."
        ),
    },
    "PAD_WASH_RETURN_MODES": {
        103: (
            "ReturnByMode.smartMode: no title, no subtitle and no screen "
            "offering it; the wash-frequency view model names the other "
            "six. What a robot does with 103 is unknown, and a value no "
            "robot has reported and the app does not send is not written "
            "from Home Assistant."
        ),
    },
}


PRIME_SELECTS: tuple[PrimeSelectDescription, ...] = (
    PrimeSelectDescription(
        key="prime_suction_level",
        translation_key="prime_suction_level",
        wire_key="suctionLevel",
        model_attr="suction_level",
        values=SUCTION_LEVELS,
        cap_attr="suction_lvl",
        entity_category=EntityCategory.CONFIG,
    ),
    PrimeSelectDescription(
        key="prime_pad_wetness",
        translation_key="prime_pad_wetness",
        wire_key="padWetness.padPlate",
        model_attr="pad_wetness",
        values=PAD_WETNESS_LEVELS,
        # EXPLICIT 0 MEANS NO WETNESS CONTROL. @ratpic83's 405 Combo
        # reports `ppWetLvl: 0` while @chairstacker's reports 3 -- same
        # robot model, different dock, and the first robot this project
        # has seen that should not get this control.
        cap_attr="pp_wet_lvl",
        entity_category=EntityCategory.CONFIG,
    ),
    PrimeSelectDescription(
        key="prime_pad_dry_duration",
        translation_key="prime_pad_dry_duration",
        wire_key="padDryDur",
        model_attr="pad_dry_duration",
        values=PAD_DRY_DURATIONS,
        entity_category=EntityCategory.CONFIG,
    ),
    PrimeSelectDescription(
        key="prime_pad_wash_return",
        translation_key="prime_pad_wash_return",
        wire_key="pwReturn",
        model_attr="pad_wash_return",
        values=PAD_WASH_RETURN_MODES,
        entity_category=EntityCategory.CONFIG,
    ),
    PrimeSelectDescription(
        key="prime_pad_wash_area_interval",
        translation_key="prime_pad_wash_area_interval",
        wire_key="pwAreaInterval",
        model_attr="pad_wash_area_interval",
        values=PAD_WASH_AREA_INTERVALS,
        entity_category=EntityCategory.CONFIG,
    ),
    PrimeSelectDescription(
        key="prime_pad_wash_time_interval",
        translation_key="prime_pad_wash_time_interval",
        wire_key="pwTimeInterval",
        model_attr="pad_wash_time_interval",
        values=PAD_WASH_TIME_INTERVALS,
        entity_category=EntityCategory.CONFIG,
    ),
    PrimeSelectDescription(
        key="prime_pad_wash_heat",
        translation_key="prime_pad_wash_heat",
        wire_key="pwHeat",
        model_attr="pad_wash_heat",
        values=PAD_WASH_HEAT_LEVELS,
        entity_category=EntityCategory.CONFIG,
    ),
    #: LAST, because its options are not fixed. `values` here is the
    #: full ClearFreqType map; the setup narrows it per robot through
    #: _autoevac_options() before constructing the entity.
    PrimeSelectDescription(
        key="prime_autoevac_frequency",
        translation_key="prime_autoevac_frequency",
        wire_key="autoevacFreq",
        model_attr="autoevac_freq",
        values=AUTOEVAC_FREQUENCIES,
        entity_category=EntityCategory.CONFIG,
    ),
)


class PrimeSettingSelect(IRobotEntity, SelectEntity):
    """A graduated setting on the rw-settings shadow.

    Same mechanism as the setting switches: set_setting() to write,
    PrimeStatusCoordinator to read back.
    """
    _live_state = True   # shows a setting the robot reports; stale when unreachable

    _attr_has_entity_name = True
    entity_description: PrimeSelectDescription

    def __init__(
        self,
        blid: str,
        config_entry: RoombaConfigEntry,
        description: PrimeSelectDescription,
        values: dict[int, str] | None = None,
    ) -> None:
        IRobotEntity.__init__(
            self, roomba=None, blid=blid, config_entry=config_entry
        )
        self.entity_description = description
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_{description.key}"
        #: PER-ROBOT OPTIONS, not per-description.
        #:
        #: `autoevacFreq` offers a different set depending on
        #: `cap.autoevac` -- three values on a freqModes dock, nine on a
        #: taskEndOrDockReturn one. Everything else passes its full map
        #: through unchanged.
        self._values = values or description.values
        self._attr_options = list(self._values.values())

    @property
    def suggested_object_id(self) -> str:
        """Locale-independent slug. has_entity_name plus a
        translation_key otherwise has HA derive the entity_id from the
        TRANSLATED name, producing different ids per language."""
        return self.entity_description.key

    @property
    def current_option(self) -> str | None:
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is None or coordinator.data is None:
            return None
        raw = coordinator.data.get("rw-settings")
        if raw is None:
            return None

        from roombapy_prime.models import RobotSettings  # noqa: PLC0415

        value = getattr(
            RobotSettings.from_json(raw), self.entity_description.model_attr, None
        )
        if value is None:
            return None
        # A VALUE OUTSIDE THE KNOWN SET IS SHOWN AS ITSELF, not hidden.
        #
        # This used to return None, which made the entity `unavailable`
        # -- reproducing exactly the "not set" the iRobot app shows for
        # the same situation, and looking like our bug rather than
        # theirs. Issue #46 promised not to do that.
        #
        # It is not hypothetical: @DaRealGuGu's 515 holds
        # `pwAreaInterval = 8`, which belongs to the 410's value set and
        # not to his. His app cannot render it and neither could we.
        #
        # Showing the raw number is honest in a way a guessed label is
        # not: "8" is what the robot reports, where "medium" would be an
        # invention the user cannot check.
        known = self._values.get(int(value))
        if known is not None:
            return known
        return str(int(value))

    @property
    def options(self) -> list[str]:
        """The known options, plus the robot's own value if it is not
        among them.

        Home Assistant rejects a `current_option` that is not in
        `options`, so showing an out-of-list value requires offering it
        here too. Selecting it again is a no-op, which is the right
        behaviour: it is the value the robot already holds.
        """
        base = list(self._values.values())
        current = self.current_option
        if current is not None and current not in base:
            return [*base, current]
        return base

    @property
    def available(self) -> bool:
        """Unknown is not a default.

        A setting whose value has never been read must not render as
        whatever happens to be first in the list -- someone would see
        "light" and believe that is what the robot is set to.
        """
        return super().available and self.current_option is not None

    async def async_select_option(self, option: str) -> None:
        robot = self._config_entry.runtime_data.prime_robot
        if robot is None:
            return
        wire_value = next(
            (v for v, name in self._values.items() if name == option),
            None,
        )
        if wire_value is None:
            robot_logger(_LOGGER, self._config_entry).warning(
                "roomba_plus: %r is not a known option for %s",
                option, self.entity_description.key,
            )
            return
        # THE WRITE, IN THE LOG (#279). The robot's answers are logged by
        # the status coordinator, one line per `rw-settings` report; this
        # line puts the write between them.
        if _LOGGER.isEnabledFor(logging.DEBUG):
            robot_logger(_LOGGER, self._config_entry).debug(
                "roomba_plus: %s: writing %s=%d (%s), was %s",
                self.entity_description.key, self.entity_description.wire_key,
                wire_value, option, self.current_option,
            )
        await robot.set_setting(self.entity_description.wire_key, wire_value)
        # Optimistic, then corrected by the coordinator: the shadow delta
        # arrives within a second or two, and leaving the UI on the old
        # value until then reads as a failed command.
        self._attr_current_option = option
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await IRobotEntity.async_added_to_hass(self)
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is not None:
            self.async_on_remove(
                coordinator.async_add_listener(self.async_write_ha_state)
            )


class PrimeMapSelect(IRobotEntity, RestoreEntity, SelectEntity):
    """Which of several maps the Rooms Map image shows.

    WHY A SELECT AND NOT ONE IMAGE PER MAP. The other design looks better
    on paper -- two dashboards could show different floors -- and the
    person who would live with it asked for this one instead
    (@chairstacker, issue #45). He has two maps, uses one constantly and
    the other rarely, and an entity per map gives no way to keep the rare
    one off a dashboard at all.

    A user with two equally-used floors would answer differently. Nobody
    is asking for that, and the design can change when somebody does.

    "Follow the robot" IS THE DEFAULT and stays the default. A user who
    never touches this sees exactly what they saw before it existed: the
    map the robot reports standing on, falling back to the first.

    ONE ENTITY EVEN WITH ONE MAP. Gating it on map count would make the
    entity appear and disappear as maps are added and removed in the app,
    which is worse than a select with a single option -- an automation
    referencing a vanished entity fails loudly for a reason that has
    nothing to do with automations.
    """

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "prime_map"

    #: Not a map id, so it cannot collide with one.
    FOLLOW_ROBOT = "follow_robot"

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        # Same call shape as PrimeSettingSelect: roomba=None, because a
        # Prime robot has no roombapy object behind it.
        IRobotEntity.__init__(
            self, roomba=None, blid=blid, config_entry=config_entry
        )
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_prime_map"
        self._names: dict[str, str] = {}

    @property
    def suggested_object_id(self) -> str:
        return "prime_map"

    @property
    def options(self) -> list[str]:
        """Map names, with "follow the robot" first.

        Names rather than ids: `hh_..._1752720067` tells a user nothing.
        A map with no name falls back to its id, which is ugly and
        honest -- inventing "Map 2" would put a label on screen that
        matches nothing in the iRobot app.
        """
        return [self.FOLLOW_ROBOT, *self._names.values()]

    @property
    def current_option(self) -> str | None:
        selected = getattr(
            self._config_entry.runtime_data, "prime_selected_map_id", None
        )
        if selected is None:
            return self.FOLLOW_ROBOT
        # A map deleted in the app leaves a selection pointing at
        # nothing. Falling back to following the robot is better than
        # reporting an option that is not in the list, which Home
        # Assistant logs as an error on every state write.
        return self._names.get(selected, self.FOLLOW_ROBOT)

    async def async_select_option(self, option: str) -> None:
        data = self._config_entry.runtime_data
        if option == self.FOLLOW_ROBOT:
            data.prime_selected_map_id = None
        else:
            match = next(
                (mid for mid, name in self._names.items() if name == option), None
            )
            if match is None:
                raise ServiceValidationError(
                    f"{option} is not one of this account's maps", translation_domain=DOMAIN, translation_key="not_an_account_map", translation_placeholders={"option": str(option)}
                )
            data.prime_selected_map_id = match

        # Writing state here is what moves the select itself.
        self.async_write_ha_state()
        self._tell_the_choice_changed()

    def _tell_the_choice_changed(self) -> None:
        # TELL EVERYTHING THAT LISTS ROOMS AND ZONES.
        #
        # The zone select's options depend on which map is chosen, and
        # it learns about changes through SIGNAL_PRIME_ROOM_NAMES --
        # which only the floor-plan build sent. So after picking a map,
        # its list stayed on the old one until a build happened to run,
        # which looked like a long lag or needed a page refresh
        # (@chairstacker).
        #
        # Nothing new is introduced: the signal exists for exactly this,
        # and the listener was already registered. It was only never
        # sent from here.
        with contextlib.suppress(Exception):
            async_dispatcher_send(
                self.hass,
                SIGNAL_PRIME_ROOM_NAMES.format(self._config_entry.entry_id),
            )
            # AND THE ROOMS MAP (#321, @arielgr). It looked at the choice
            # only when somebody asked for its picture, and a dashboard
            # asks when the entity's state changes: the old floor stayed
            # on screen for minutes.
            async_dispatcher_send(
                self.hass,
                SIGNAL_PRIME_MAP_CHOSEN.format(self._config_entry.entry_id),
            )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()

        # RESTORED, NOT PERSISTED IN OPTIONS. Writing the choice into the
        # config entry would reload the integration on every change,
        # which is a heavy price for a dropdown.
        last = await self.async_get_last_state()
        if last is not None and last.state not in (None, "unknown", "unavailable"):
            self._restore = last.state
        await self._async_load_names()

    async def _async_load_names(self) -> None:
        """Map ids to display names, once per setup.

        Map names change when somebody renames one in the app, which is
        rare enough that a cloud call per image request would be the
        wrong trade -- the same reasoning the rooms map itself uses for
        its version check.
        """
        rest = prime_rest(self._config_entry.runtime_data)
        if rest is None:
            return
        try:
            versions = await rest.get_active_map_versions()
            record_success("map name read")
        except Exception:  # noqa: BLE001
            record_failure("map name read", "listing map names")
            _LOGGER.debug(
                "roomba_plus: could not read map names for %s -- the select "
                "will offer only 'follow the robot'", self._blid, exc_info=True,
            )
            return

        names: dict[str, str] = {}
        for entry in versions or []:
            if not isinstance(entry, dict):
                continue
            map_id = entry.get("p2map_id")
            if not map_id:
                continue
            names[str(map_id)] = str(entry.get("name") or map_id)
        self._names = names

        restore = getattr(self, "_restore", None)
        if restore and restore != self.FOLLOW_ROBOT:
            match = next((m for m, n in names.items() if n == restore), None)
            if match is not None:
                self._config_entry.runtime_data.prime_selected_map_id = match
                self._tell_the_choice_changed()
        self.async_write_ha_state()


class PrimeCleaningModeSelect(IRobotEntity, RestoreEntity, SelectEntity):
    """What a cleaning started from Home Assistant will do.

    ASKED FOR BY A USER (@arielgr): the iRobot app offers vacuum, mop, or
    both when starting a clean, and this integration had a suction-level
    control and nothing for the mode. The values had been confirmed for
    weeks; nobody had asked until he did.

    NOT A ROBOT SETTING. Suction level lives in `rw-settings` and the app
    shows it; the mode is sent per command, in the regions of a start.
    So this is a preference of ours -- and rather than leave it a claim
    nobody can check, it is REFLECTED FROM THE ROBOT'S OWN LAST START.

    WHY THE STATUS FIELD IS NOT THE SOURCE, though it looks like one.
    `cleanMissionStatus.operatingMode` is the SAME enum as the command
    -- decompilation of both the app and the firmware settled that --
    but it means something else: what the robot is doing RIGHT NOW,
    not what was asked for. Same words, different tense.

    That is why the values do not line up:

        command 32  (vacuum and mop)   ->  status 6
        command 512 (vacuum then mop)  ->  status 4
        pad wash, no command at all    ->  status 6

    A 6 cannot be told apart from a pad wash, so reading the status would
    make this jump to "vacuum and mop" while the dock cleaned a pad --
    and an automation reading it would get an answer about maintenance.

    `rw-software.lastCommand` carries the real thing, in the command's
    own vocabulary. **Only a `start` counts**: `drypad` and `washpad`
    also carry regions and a mode, and neither is a cleaning choice.
    """
    _live_state = True   # shows a setting the robot reports; stale when unreachable

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "prime_cleaning_mode"

    #: The four the app offers, in the command's vocabulary.
    #: THE PRIME TABLE. Kept as a class attribute because callers reach
    #: for `PrimeCleaningModeSelect.MODES`, but the values now live in
    #: const.py beside the CLASSIC ones -- the two differ on "vacuum
    #: and mop" (32 here, 6 there), and a single table would have to
    #: pick one and be wrong for somebody.
    #:
    #: Use `cleaning_modes_for(is_prime)` in tier-neutral code.
    MODES: dict[str, int] = CLEANING_MODES_PRIME

    #: The robot's last start at the moment the user picked (4.5.3), see
    #: current_option. A class default, so an instance made without
    #: __init__ (and a pick restored without one) reads as "none known".
    _choice_base: Any = None
    _has_choice_base: bool = False

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        IRobotEntity.__init__(
            self, roomba=None, blid=blid, config_entry=config_entry
        )
        self._config_entry = config_entry
        # The reader builds the same id (4.4.3): room_cleaning looked
        # for another one for two years and never found this entity.
        self._attr_unique_id = cleaning_mode_select_unique_id(blid)
        self._restored: str | None = None
        # THE TABLE FOR THIS ROBOT'S GENERATION, shadowing the
        # class-level Prime one. The two differ on "vacuum and mop":
        # 32 is field-verified on Prime, 6 is what the iRobot app sends
        # on a mopping Classic robot (a user's capture on roomba_rest980's
        # issue tracker). Sending the
        # wrong one decides whether water goes on the floor, so the
        # tier picks rather than a single table guessing.
        self.MODES = cleaning_modes_for(
            getattr(config_entry.runtime_data, "connection_type", None)
            is ConnectionType.CLOUD_ONLY
        )

    @property
    def suggested_object_id(self) -> str:
        return "prime_cleaning_mode"

    @property
    def options(self) -> list[str]:
        # ONLY WHAT THIS ROBOT CAN DO.
        #
        # `MODES` is the full vocabulary for the tier. `cap.oMode` says
        # which jobs the hardware actually has, in the same bits as
        # `operatingMode`: an S9+ reports 2, a Braava jet m6 reports 4.
        #
        # Offering all four to every robot meant a mopping mode could be
        # selected on a vacuum, stick, and then be quietly ignored --
        # @chairstacker picked one and the robot went off and vacuumed.
        #
        # Read live rather than cached at construction: capabilities
        # arrive with the first full state, which can be after the
        # entity exists. Unknown falls back to the full list.
        available = cleaning_modes_available(
            self._is_classic_tier, self._robot_o_mode()
        )

        # PLUS WHATEVER THE ROBOT HAS ACTUALLY DONE.
        #
        # `current_option` reports the mode of the last start command --
        # what the robot really did, not what we think it can do. If
        # that falls outside the filtered list, the filter is wrong, not
        # the robot, and Home Assistant would log the current value as
        # invalid on every update.
        #
        # Including it makes the list self-correcting: a capability mask
        # we read too narrowly cannot hide a mode the robot demonstrably
        # performs.
        options = list(available)
        current = self.current_option
        if current is not None and current not in options:
            options.append(current)
        return options

    @property
    def _is_classic_tier(self) -> bool:
        return (
            getattr(self._config_entry.runtime_data, "connection_type", None)
            is ConnectionType.CLOUD_ONLY
        )

    def _robot_o_mode(self) -> object:
        """`cap.oMode`, from wherever this generation puts it.

        TWO PLACES, and missing the second made this filter a no-op on
        exactly the robots it was written for. Classic reports it in the
        MQTT state under `cap`; Prime carries it in the shadow, and
        `device.capabilities` is empty there -- every Prime diagnostics
        file on hand shows `oMode: None` at the Classic path.

        A Roomba Combo reports 38 = 2|4|32: vacuum, mop, and the combo
        mode. That decodes cleanly against the enum in `const.py`, which
        is good evidence the two really are the same vocabulary.
        """
        state = getattr(self, "vacuum_state", None)
        if isinstance(state, dict):
            caps = state.get("cap")
            if isinstance(caps, dict) and caps.get("oMode") is not None:
                return caps["oMode"]

        coordinator = getattr(
            self._config_entry.runtime_data, "prime_status_coordinator", None
        )
        shadows = getattr(coordinator, "data", None)
        if not isinstance(shadows, dict):
            return None
        for body in shadows.values():
            if not isinstance(body, dict):
                continue
            block = body.get("cap")
            if isinstance(block, dict) and block.get("oMode") is not None:
                return block["oMode"]
        return None

    def _last_start(self) -> dict[str, Any] | None:
        """The robot's last command when it was a `start`, else None."""
        return last_start_command(self._config_entry)

    def _start_marker(self) -> Any:
        """What tells one start from the next (prime_start_choice)."""
        return start_marker(self._config_entry)

    def _mode_from_last_start(self) -> str | None:
        """The mode of the robot's last START command, if it had one.

        Reads the first region's params rather than checking every one:
        a mixed-mode command is possible on paper, has never been seen,
        and the app shows a single mode per mission.
        """
        # BOTH TIERS CARRY `lastCommand`, in different places: Prime in
        # the `rw-software` named shadow, Classic in its ordinary state.
        # _last_start() looks in both.
        last = self._last_start()
        if last is None:
            return None
        for region in last.get("regions") or []:
            if not isinstance(region, dict):
                continue
            mode = (region.get("params") or {}).get("operatingMode")
            for name, value in self.MODES.items():
                if mode == value:
                    return name
            # A mode outside the four is left unreported rather than
            # rounded to the nearest one -- the select would then claim
            # something the robot is not doing.
            return None
        return None

    @property
    def current_option(self) -> str | None:
        """What the user chose since the robot's last start, else what
        the robot last started with, else the restored pick.

        THE USER'S PICK HOLDS UNTIL THE ROBOT STARTS AGAIN (4.5.3,
        @ar2000ar). The robot used to win whenever its last start
        carried a mode, which is nearly always: a pick showed for a
        moment and snapped back to the last start's mode, and since a
        clean started from Home Assistant reads the mode from this
        entity, the pick was not used either. It "rarely worked" only
        when the last command was not a start.

        Now a pick is tied to the robot's last start at that moment. A
        new start after it, from the app or from here, is what the
        machine did, and shows. A pick restored without that tie (made
        before 4.5.3) gives way to the robot, as before.
        """
        if (
            self._restored is not None
            and self._has_choice_base
            and self._choice_base == self._start_marker()
        ):
            return self._restored
        return self._mode_from_last_start() or self._restored

    async def async_select_option(self, option: str) -> None:
        if option not in self.MODES:
            raise ServiceValidationError(f"{option} is not a cleaning mode", translation_domain=DOMAIN, translation_key="not_a_cleaning_mode", translation_placeholders={"option": str(option)})
        # A SERVICE CALL BYPASSES THE DROPDOWN.
        #
        # Filtering `options` shapes the UI only. An automation calling
        # `select.select_option` with a mode this robot cannot perform
        # would otherwise set it, have it stick, and have the robot
        # quietly do something else -- which is the exact failure this
        # filter exists to stop (@chairstacker).
        #
        # Refused with the modes it CAN do, rather than ignored. When
        # capabilities are unknown this list is the full one and nothing
        # is refused.
        if option not in self.options:
            raise ServiceValidationError(
                f"This robot cannot {option.replace('_', ' ')}. "
                f"It can: {', '.join(self.options)}", translation_domain=DOMAIN, translation_key="cleaning_mode_unsupported", translation_placeholders={"option": option.replace("_", " "), "supported": ", ".join(self.options)}
            )
        self._restored = option
        self._choice_base = self._start_marker()
        self._has_choice_base = True
        self.async_write_ha_state()

    @property
    def extra_restore_state_data(self) -> ExtraStoredData | None:
        """The start a pick was made after, so it survives a restart."""
        if not self._has_choice_base:
            return None
        return RestoredExtraData({"choice_base": self._choice_base})

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # RESTORED, NOT PERSISTED IN OPTIONS -- writing it into the config
        # entry would reload the integration on every change.
        last = await self.async_get_last_state()
        if last is not None and last.state in self.MODES:
            self._restored = last.state
            extra = await self.async_get_last_extra_data()
            data = extra.as_dict() if extra is not None else {}
            if "choice_base" in data:
                self._choice_base = data["choice_base"]
                self._has_choice_base = True



class PrimeSuctionLevelSelect(IRobotEntity, RestoreEntity, SelectEntity):
    """The suction level a clean started from Home Assistant carries.

    NO LONGER A ROBOT SETTING (4.8-13, #279). It wrote
    `rw-settings.suctionLevel`, which the iRobot app never writes: the
    app sends the level with each start. A lowered level written there
    came back one step higher on @rafgirao's Max 600, from the robot
    itself. Now a pick goes out with the region starts Home Assistant
    sends until the robot starts again (prime_start_choice, commands.
    region_suction); without one the select shows, for information
    only, the level the robot last started with. The robot's stored
    setting is still the suction level sensor's.

    Same entity and options as before: the unique id is the setting
    select's, and the option keys stay until 5.0.
    """
    _live_state = True

    _attr_has_entity_name = True
    entity_description: PrimeSelectDescription

    def __init__(
        self,
        blid: str,
        config_entry: RoombaConfigEntry,
        description: PrimeSelectDescription,
        values: dict[int, str] | None = None,
    ) -> None:
        IRobotEntity.__init__(
            self, roomba=None, blid=blid, config_entry=config_entry
        )
        self.entity_description = description
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_{description.key}"
        # The robot's own levels (4.9), else all.
        self._values = values if values else description.values

    @property
    def suggested_object_id(self) -> str:
        return self.entity_description.key

    @property
    def current_option(self) -> str | None:
        level = prime_suction_choice(self._config_entry)
        if level is None:
            return None
        # A level without a name (above 4) shows as its number, as before.
        return self._values.get(level) or str(level)

    @property
    def options(self) -> list[str]:
        base = list(self._values.values())
        current = self.current_option
        if current is not None and current not in base:
            return [*base, current]
        return base

    async def async_select_option(self, option: str) -> None:
        level = next((v for v, name in self._values.items() if name == option), None)
        if level is None and option.isdigit():
            level = int(option)
        if level is None:
            raise ServiceValidationError(
                f"{option} is not one of this robot's suction levels",
                translation_domain=DOMAIN, translation_key="not_a_suction_level",
                translation_placeholders={"fan_speed": str(option)},
            )
        if _LOGGER.isEnabledFor(logging.DEBUG):
            robot_logger(_LOGGER, self._config_entry).debug(
                "roomba_plus: suction level %d (%s) picked for the next start, was %s",
                level, option, self.current_option,
            )
        set_prime_suction_pick(getattr(self, "hass", None), self._config_entry, level)
        self.async_write_ha_state()

    @property
    def extra_restore_state_data(self) -> ExtraStoredData | None:
        """The pick and the start it was made after, for a restart."""
        pick = self._config_entry.runtime_data.prime_suction_pick
        if pick is None:
            return None
        return RestoredExtraData({"level": pick[0], "choice_base": pick[1]})

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        extra = await self.async_get_last_extra_data()
        data = extra.as_dict() if extra is not None else {}
        if isinstance(data.get("level"), int) and "choice_base" in data:
            set_prime_suction_pick(
                None, self._config_entry, int(data["level"]), data["choice_base"],
            )
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is not None:
            self.async_on_remove(
                coordinator.async_add_listener(self.async_write_ha_state)
            )
        from homeassistant.helpers.dispatcher import async_dispatcher_connect  # noqa: PLC0415

        self.async_on_remove(async_dispatcher_connect(
            self.hass,
            SIGNAL_SUCTION_PICK.format(self._config_entry.runtime_data.blid),
            self.async_write_ha_state,
        ))


class PrimePadWetnessSelect(IRobotEntity, RestoreEntity, SelectEntity):
    """The pad wetness a clean started from Home Assistant carries.

    NO LONGER A ROBOT SETTING (4.9.0b3), as the suction level since #279.
    It wrote `rw-settings.padWetness.padPlate`, which the app never
    writes, and was never created once the settings had arrived. Now a
    pick goes out with the region starts Home Assistant sends until the
    robot starts again (prime_start_choice, commands.region_wetness), for
    the rooms that mop; without one the select shows the wetness the
    robot last started with.

    Same entity as before: the unique id is the setting select's.
    """
    _live_state = True

    _attr_has_entity_name = True
    entity_description: PrimeSelectDescription

    def __init__(
        self,
        blid: str,
        config_entry: RoombaConfigEntry,
        description: PrimeSelectDescription,
        values: dict[int, str] | None = None,
    ) -> None:
        IRobotEntity.__init__(
            self, roomba=None, blid=blid, config_entry=config_entry
        )
        self.entity_description = description
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_{description.key}"
        self._values = values if values else _wetness_options()

    @property
    def suggested_object_id(self) -> str:
        return self.entity_description.key

    @property
    def current_option(self) -> str | None:
        level = prime_wetness_choice(self._config_entry)
        return None if level is None else str(level)

    @property
    def options(self) -> list[str]:
        base = list(self._values.values())
        current = self.current_option
        if current is not None and current not in base:
            return [*base, current]
        return base

    async def async_select_option(self, option: str) -> None:
        level = next((v for v, name in self._values.items() if name == option), None)
        if level is None:
            # The last start's level, shown though it is not one of the
            # robot's: picking it again would be a pick that is not sent.
            raise ServiceValidationError(
                f"Pad wetness {option} is outside 1 to {len(self._values)}",
                translation_domain=DOMAIN, translation_key="pad_wetness_out_of_range",
                translation_placeholders={"level": str(option), "max": str(len(self._values))},
            )
        set_prime_wetness_pick(getattr(self, "hass", None), self._config_entry, level)
        self.async_write_ha_state()

    @property
    def extra_restore_state_data(self) -> ExtraStoredData | None:
        """The pick and the start it was made after, for a restart."""
        pick = self._config_entry.runtime_data.prime_wetness_pick
        if pick is None:
            return None
        return RestoredExtraData({"level": pick[0], "choice_base": pick[1]})

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        extra = await self.async_get_last_extra_data()
        data = extra.as_dict() if extra is not None else {}
        if isinstance(data.get("level"), int) and "choice_base" in data:
            set_prime_wetness_pick(
                None, self._config_entry, int(data["level"]), data["choice_base"],
            )
        coordinator = self._config_entry.runtime_data.prime_status_coordinator
        if coordinator is not None:
            self.async_on_remove(
                coordinator.async_add_listener(self.async_write_ha_state)
            )
        from homeassistant.helpers.dispatcher import async_dispatcher_connect  # noqa: PLC0415

        self.async_on_remove(async_dispatcher_connect(
            self.hass,
            SIGNAL_WETNESS_PICK.format(self._config_entry.runtime_data.blid),
            self.async_write_ha_state,
        ))

def _robot_sku(config_entry: RoombaConfigEntry) -> str | None:
    """This robot's SKU, for the per-product-mode option lists.

    Read from the unnamed THING shadow, which is where `sku` arrives --
    the same place `_set_robot_profile_on_sku` reads it in __init__.py.
    None when the shadow has not landed, and the caller offers the full
    list in that case."""
    coordinator = config_entry.runtime_data.prime_status_coordinator
    if coordinator is None or coordinator.data is None:
        return None
    for key in ("", "thing"):
        raw = coordinator.data.get(key) if key else coordinator.data.get("state")
        if isinstance(raw, dict):
            reported = raw.get("state", {}).get("reported") if "state" in raw else raw
            if isinstance(reported, dict) and reported.get("sku"):
                return str(reported["sku"])
    profile = getattr(config_entry.runtime_data, "robot_profile", None)
    return str(getattr(profile, "sku", "") or "") or None


def _settings_keys(config_entry: RoombaConfigEntry) -> set[str] | None:
    """The rw-settings keys this robot actually reports, or None.

    THE KEY SET IS THE AUTHORITY ON WHICH CONTROLS EXIST, and no
    capability flag substitutes for it.

    @utkjmitch's Y351020 has an auto-empty dock with a bag in it and
    reports `cap.autoevac = 1`. It has no `autoevacFreq` key, and the
    iRobot app offers him no auto-empty frequency control anywhere. So
    the hardware is present and the setting is not.

    His own reading is the one that fits: the key set tracks what is
    USER-CONFIGURABLE on the SKU, not what is installed. Building a
    control from a capability flag alone would have given him a picker
    for a setting his robot does not have.

    None means the shadow has not arrived yet -- the caller offers
    everything in that case, matching the fail-open rule used for
    capabilities. An empty set on a slow first connection would hide
    every control and read as a broken integration.
    """
    coordinator = config_entry.runtime_data.prime_status_coordinator
    if coordinator is None or coordinator.data is None:
        return None
    raw = coordinator.data.get("rw-settings")
    if not isinstance(raw, dict):
        return None
    reported = raw.get("state", {}).get("reported") if "state" in raw else raw
    if not isinstance(reported, dict):
        return None
    return set(reported)



def _map_of(segment_id: str) -> str:
    """The p2map id inside a segment id, or "" when it carries none.

    Room ids are `rid_<map>/<region>`; zone ids are `zid_<map>/<region>`
    since 4.1.2. Older stored ids have no map at all, and an empty
    string is the honest answer for those rather than a guess.
    """
    for prefix in ("rid_", "zid_"):
        if segment_id.startswith(prefix):
            rest = segment_id[len(prefix):]
            return rest.split("/", 1)[0] if "/" in rest else ""
    return ""

def _schedule_room_id(segment_id: str) -> str:
    """A segment id as the schedule actions take it (Card I33).

    `rid_<map>/<room>` is `<map>/<room>`, `zid_<map>/<zone>` and
    `rid_<map>/zid_<zone>` are `<map>/zid_<zone>`: the ids GET
    /schedules lists and `create_schedule`/`update_schedule` accept as
    `rooms`. One without a map keeps just its local part.
    """
    zone = _is_zone_segment(segment_id)
    rest = segment_id
    for prefix in ("rid_", "zid_"):
        if rest.startswith(prefix):
            rest = rest[len(prefix):]
            break
    map_id, _, local = rest.rpartition("/")
    if local.startswith(ZID_PREFIX):
        local = local[len(ZID_PREFIX):]
    local = f"{ZID_PREFIX}{local}" if zone else local
    return f"{map_id}/{local}" if map_id else local


def _unique_labels(
    pairs: list[tuple[str, str]], map_names: dict[str, str],
) -> dict[str, str]:
    """{label: segment id}, a room's name unless two share it (Card I33).

    Keyed by name, two rooms called "Hall" on two floors were one entry,
    and the other floor's hall could not be chosen. A name that occurs
    more than once carries its floor -- "Hall (Upstairs)" -- or, while
    the floors are not named, its map id. A unique name stays as it is.
    """
    counts: dict[str, int] = {}
    for name, _seg_id in pairs:
        counts[name] = counts.get(name, 0) + 1
    labels: dict[str, str] = {}
    for name, seg_id in pairs:
        label = name
        if counts[name] > 1:
            floor = map_names.get(_map_of(seg_id)) or _map_of(seg_id) or seg_id
            label = f"{name} ({floor})"
        if label in labels:
            label = f"{label} ({seg_id})"
        labels[label] = seg_id
    return labels


def _is_zone_segment(segment_id: str) -> bool:
    """Whether a segment id names a zone.

    `zid_<map>/<id>` and `zid_<id>` from the version document -- and
    `rid_<map>/zid_<id>` for a zone that the map's own room list
    carries, which is wrapped as a room id like everything in that list.
    """
    return segment_id.startswith(ZID_PREFIX) or segment_id.rsplit("/", 1)[
        -1
    ].startswith(ZID_PREFIX)


#: How long the zone list goes without a full read from the cloud, at
#: most, when the robot reports no map change (`_on_status_update`).
_ZONE_LIST_READ_EVERY = 15 * 60


def _map_signature(data: Any) -> tuple[tuple[str, str], ...] | None:
    """(map id, active version) of every map the robot reports in
    `ro-currentstate.p2maps`, or None when it reports none. A retrained
    or edited map gets a new active version."""
    current = (data or {}).get("ro-currentstate") if isinstance(data, dict) else None
    p2maps = (current or {}).get("p2maps") if isinstance(current, dict) else None
    if not isinstance(p2maps, list):
        return None
    return tuple(sorted(
        (
            str(entry.get("p2map_id") or ""),
            str(entry.get("active_p2mapv_id") or entry.get("last_p2mapv_ts") or ""),
        )
        for entry in p2maps
        if isinstance(entry, dict)
    ))


class PrimeZoneSelect(IRobotEntity, SelectEntity):
    """Which room or zone the Prime clean-zone button will send the robot to.

    THE PRIME HALF OF A PAIR CLASSIC HAS HAD FOR YEARS. Classic offers
    `select.{name}_select_zone` with a companion button; Prime had the
    `clean_room` and `clean_zone` SERVICES and no control, so a
    dashboard could not send the robot to a room without an automation
    behind it.

    ONE ENTITY, NOT ONE PER MAP. Classic creates one select per map
    because its ids are bare and a map has to disambiguate them. Prime
    ids already carry their map -- `<p2map_id>/<room_id>` -- so a single
    list works, and its size does not grow with the number of maps.

    ROOMS AND ZONES TOGETHER, as Classic does. `get_segments()` is the
    source because it is the only one that holds both: `available_rooms()`
    reads `rooms_metadata`, which carries rooms only, and a zone could
    not appear in a list built from it.
    """

    _attr_translation_key = "prime_zone_select"
    _attr_entity_category = None   # primary control — visible by default

    def __init__(self, blid: str, config_entry: RoombaConfigEntry) -> None:
        """Set up the selector."""
        # roomba=None, as every Prime entity here: a Prime robot has no
        # roombapy object behind it.
        IRobotEntity.__init__(
            self, roomba=None, blid=blid, config_entry=config_entry
        )
        self._config_entry = config_entry
        self._attr_unique_id = f"{self.robot_unique_id}_prime_zone_select"
        self._selected: str | None = None
        #: The chosen one's segment id: a label can change when a floor
        #: cannot be named (review of 4.9.0b5, S5), the id does not.
        self._selected_id: str | None = None
        #: label -> segment id, refreshed on every read.
        self._segments: dict[str, str] = {}
        #: label -> the segment's own name: a label may carry its floor
        #: (review of 4.9.0b5, S4).
        self._segment_names: dict[str, str] = {}
        #: The zone rooms last written to the state: the rooms map
        #: changes prime_zone_rooms before it signals, so a comparison
        #: made after the signal saw no change (review 4.8, C5).
        self._written_zone_rooms: dict[str, str] = {}
        self._segment_maps: dict[str, str] = {}
        self._robot_on_map: str | None = None
        self._robot_map_is_live: bool = False
        #: The maps' names from the last full read, for the robot's
        #: floor between reads.
        self._map_names: dict[str, str] = {}
        #: What `p2maps` said at the last full read that worked, and when.
        self._map_signature: tuple[tuple[str, str], ...] | None = None
        self._last_full_read = time.monotonic()
        self._reload_running = False

    async def async_added_to_hass(self) -> None:
        """Load the room and zone list once the entity is registered.

        NOT `async_update()`, which is what this had at first and why the
        selector shipped in 4.1.0 permanently unavailable (@chairstacker).
        `IRobotEntity` sets `_attr_should_poll = False`, so Home
        Assistant never calls `async_update()` — `_segments` stayed
        empty, `available` returned False, and the companion button had
        nothing to act on.

        Loading here is the pattern `PrimeMapSelect` next door already
        uses, for the same reason: the list comes from the cloud rather
        than from a state delta, so nothing pushes it.
        """
        await super().async_added_to_hass()
        await self._async_load_segments()

        # AND AGAIN WHEN THE MAP CHANGES. Loading once at startup froze
        # the list until the next reload: a map retrained in the app, a
        # zone renamed, or simply a call that had one map fail would
        # leave the selector showing yesterday's rooms with nothing to
        # say so.
        #
        # @chairstacker saw 18 entries here and 17 in the area-mapping
        # dialog, which reads live on every open. Two readings of the
        # same list taken at different times, and only one of them able
        # to notice a change.
        # THE MAP BUILD IS WHAT MATTERS, not the status poll.
        #
        # Zone names arrive in `prime_room_names` when the map image
        # builds a floor plan -- not from the status coordinator. At
        # `async_added_to_hass` no map has been drawn yet, so the first
        # read misses every zone whose name only lives there.
        #
        # @theChef163 saw exactly this: his zone "Litter" was absent
        # from this selector while Home Assistant's own area-mapping
        # dialog found it, because that dialog reads live and this
        # loaded once at startup.
        #
        # `SIGNAL_PRIME_ROOM_NAMES` already exists for this -- it was
        # added when the per-region sensors had the same problem
        # (@chairstacker, #84). Listening to it rather than inventing a
        # second mechanism.
        from homeassistant.helpers.dispatcher import (  # noqa: PLC0415
            async_dispatcher_connect,
        )

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_PRIME_ROOM_NAMES.format(self._config_entry.entry_id),
                self._schedule_segment_reload,
            )
        )

        # And on map changes too: a retrained map changes the rooms
        # themselves, which the name signal does not cover.
        coordinator = getattr(
            self._config_entry.runtime_data, "prime_status_coordinator", None
        )
        if coordinator is not None:
            self._map_signature = _map_signature(coordinator.data)
            self.async_on_remove(
                coordinator.async_add_listener(self._on_status_update)
            )

    @callback
    def _on_status_update(self) -> None:
        """A full read only when a map changed, or every 15 minutes.

        IT READ THE CLOUD ON EVERY STATUS MESSAGE (review 4.8.0b4, F3):
        the list of maps and each map's metadata, several requests a
        message, and a Prime robot sends a message every few seconds
        while it cleans. For a list that changes when somebody edits a
        map in the app.

        A changed map shows as a new active version in `p2maps`, so that
        reads at once. Whether every edit shows there has not been seen
        on a real robot; the read every 15 minutes is there for an edit
        that does not, and costs a few requests an hour. Between reads
        only the robot's floor is updated, from the status itself.
        """
        coordinator = getattr(
            self._config_entry.runtime_data, "prime_status_coordinator", None
        )
        signature = _map_signature(getattr(coordinator, "data", None))
        # A list not read yet, or whose last read failed, is due at once:
        # the signature and the time move only with a read that worked
        # (review before 4.8.0, F4), and one read at a time.
        due = (
            not self._segments
            or time.monotonic() - self._last_full_read >= _ZONE_LIST_READ_EVERY
        )
        if signature != self._map_signature or due:
            if not self._reload_running:
                self._schedule_segment_reload(signature)
            return
        self._config_entry.async_create_background_task(
            self.hass,
            self._async_update_where(),
            name=f"roomba_plus_zone_select_where_{self._blid}",
        )

    async def _async_update_where(self) -> None:
        """The robot's floor from the status, without the cloud."""
        from .room_cleaning import async_get_room_cleaning_backend  # noqa: PLC0415

        if not self._segment_maps:
            return
        backend = async_get_room_cleaning_backend(self._config_entry, self.hass)
        if backend is None:
            return
        try:
            where, live = await backend.where_the_robot_is()
        except Exception:  # noqa: BLE001
            _LOGGER.debug(
                "roomba_plus: could not read the robot's floor for the zone selector",
                exc_info=True,
            )
            return
        on_map = self._map_names.get(where or "")
        if (on_map, live) != (self._robot_on_map, self._robot_map_is_live):
            self._robot_on_map, self._robot_map_is_live = on_map, live
            self.async_write_ha_state()

    @callback
    def _schedule_segment_reload(self, signature: Any = ...) -> None:
        """Re-read the list, off the coordinator's own callback.

        The coordinator calls its listeners synchronously, so the reload
        goes onto the loop as a task rather than blocking the update
        that triggered it. Reading the cloud from inside a coordinator
        callback would hold up every other listener behind it.
        `signature` is the maps' state the read is for; it counts as
        read once the read worked.
        """
        self._reload_running = True
        self._config_entry.async_create_background_task(
            self.hass,
            self._async_reload_segments(signature),
            name=f"roomba_plus_zone_select_reload_{self._blid}",
        )

    def _zone_rooms(self) -> dict[str, str]:
        """{zone name: room name} for the zones this list holds.

        EACH ZONE ON ITS OWN MAP (4.9.0, review 4.8 C10). A zone's room was
        looked up by name across every map, so two floors with a zone of
        the same name gave both the room of whichever map came last. The
        map is in the zone's id; only an id without one falls back to all.
        """
        by_map = getattr(self._config_entry.runtime_data, "prime_zone_rooms", None) or {}
        anywhere: dict[str, str] = {}
        for rooms in by_map.values():
            anywhere.update(rooms)
        found: dict[str, str] = {}
        for label, seg_id in self._segments.items():
            if not _is_zone_segment(seg_id):
                continue
            # By the zone's own name: its label may carry its floor.
            name = self._segment_names.get(label, label)
            map_id = _map_of(seg_id) or None
            room = (by_map.get(map_id) or {}).get(name) if map_id else anywhere.get(name)
            if room is not None:
                found[label] = room
        return found

    async def _async_reload_segments(self, signature: Any = ...) -> None:
        """Reload, then tell Home Assistant only if something changed."""
        before = dict(self._segments)
        try:
            read = await self._async_load_segments()
        finally:
            self._reload_running = False
        if read:
            self._last_full_read = time.monotonic()
            if signature is not ...:
                self._map_signature = signature
        zone_rooms = self._zone_rooms()
        if self._segments != before or zone_rooms != self._written_zone_rooms:
            self._written_zone_rooms = zone_rooms
            self.async_write_ha_state()

    async def _async_load_segments(self) -> bool:
        """Read the rooms and zones this robot knows; True when the list
        was read."""
        from .room_cleaning import async_get_room_cleaning_backend  # noqa: PLC0415

        backend = async_get_room_cleaning_backend(self._config_entry, self.hass)
        if backend is None:
            return False
        try:
            segments = await backend.get_segments()
        except Exception:  # noqa: BLE001
            _LOGGER.debug(
                "roomba_plus: could not read segments for the zone selector",
                exc_info=True,
            )
            return False
        pairs = [(segment.name, segment.id) for segment in segments]
        names_by_id = dict((seg_id, name) for name, seg_id in pairs)
        # With the floors' names from the last read until this one has
        # them: a failed read must not rename the options (review of
        # 4.9.0b5, S5).
        self._segments = _unique_labels(pairs, self._map_names)
        self._segment_names = {
            label: names_by_id[seg_id] for label, seg_id in self._segments.items()
        }

        # WHICH FLOOR EACH ONE IS ON, for the attributes. Best effort:
        # a failure here must not cost the room list, which is what the
        # entity is actually for.
        try:
            map_names = await backend.map_names()
            self._map_names = dict(map_names)
            self._segments = _unique_labels(pairs, dict(map_names))
            self._segment_names = {
                label: names_by_id[seg_id] for label, seg_id in self._segments.items()
            }
            self._segment_maps = {
                label: map_names.get(_map_of(seg_id), "")
                for label, seg_id in self._segments.items()
                if _map_of(seg_id)
            }
            # `where_the_robot_is()`, not `_current_map_id()`: a docked
            # robot reports no map, and docked is when somebody is
            # looking at this. The flag says whether the answer is the
            # robot speaking or the last thing it said.
            _where, _live = await backend.where_the_robot_is()
            self._robot_on_map = map_names.get(_where or "")
            self._robot_map_is_live = _live
        except Exception:  # noqa: BLE001
            _LOGGER.debug(
                "roomba_plus: could not label the room list by map",
                exc_info=True,
            )
            self._segment_maps = {}
            self._robot_on_map = None
            self._robot_map_is_live = False
        return True

    @property
    def options(self) -> list[str]:
        """Every room and zone this robot knows, across all its maps."""
        return sorted(self._segments)

    @property
    def current_option(self) -> str | None:
        """The chosen room, or the first one when nothing is chosen yet.

        Found by its id first: its label may have changed since."""
        if self._selected_id is not None:
            for label, seg_id in self._segments.items():
                if seg_id == self._selected_id:
                    return label
        if self._selected in self._segments:
            return self._selected
        return next(iter(sorted(self._segments)), None)

    async def async_select_option(self, option: str) -> None:
        """Remember the choice. Nothing is sent until the button."""
        self._selected = option
        self._selected_id = self._segments.get(option)
        self.async_write_ha_state()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Which floor each room is on, and which one the robot is on.

        BEFORE THE PRESS, not after. A robot is on one floor at a time;
        sending it to a room on another map means it will search, fail
        to place itself and stop with a navigation error -- three
        minutes and an unexplained error 69 in @chairstacker's case.

        The command is deliberately not blocked: the map the robot
        reports is routinely stale, and refusing on it would block
        missions that work. So the information is offered instead, in
        the place a person looking at this entity will find it.

        Names rather than p2map ids: "Upstairs" means something,
        `a1b2c3...` does not.

        ROOM OR ZONE, per entry (4.2.20, I13). The list holds both and
        the names alone do not say which; the id's prefix does, so it is
        read from there and published whether or not the floors could be
        named -- it needs no second cloud call.
        """
        attrs: dict[str, Any] = {}
        if self._segments:
            attrs["segment_type"] = {
                name: "zone" if _is_zone_segment(seg_id) else "room"
                for name, seg_id in self._segments.items()
            }
            # EACH ONE'S ID (Card I33), as the schedule actions take it
            # (`<map>/<room>`, `<map>/zid_<zone>`): a room sent by id names
            # its floor, and one of another floor is refused instead of
            # read as the room of the same number on the schedule's.
            attrs["segment_id"] = {
                name: _schedule_room_id(seg_id)
                for name, seg_id in self._segments.items()
            }
        # EACH ZONE'S ROOM (card I20), as on Classic: the card lists a
        # zone under the room it lies in. From the maps the rooms map has
        # drawn; a zone in no room is left out.
        zone_room = self._zone_rooms()
        if zone_room:
            attrs["zone_room"] = zone_room
        if not self._segment_maps:
            return attrs
        attrs.update({
            "segment_map": dict(self._segment_maps),
            "robot_on_map": self._robot_on_map,
            # Whether that is the robot speaking or the last thing it
            # said. A remembered floor is right until somebody carries
            # the robot, and showing it without this reads as a
            # measurement.
            "robot_map_is_live": self._robot_map_is_live,
        })
        return attrs

    @property
    def available(self) -> bool:
        """Unavailable while the robot reports no rooms at all."""
        return bool(self._segments)

    @property
    def selected_segment_id(self) -> str | None:
        """The segment id the button should clean.

        Qualified -- `<p2map_id>/<room_id>` for a room, `zid_<id>` for a
        zone -- which is what lets `clean_segments()` pick the right
        region type and the right map without being told.
        """
        chosen = self.current_option
        return self._segments.get(chosen) if chosen else None
