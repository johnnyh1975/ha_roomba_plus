"""A switch for each Prime schedule, and the reading of schedules and quiet hours.

Why: docs/development/schedules.md#one-switch-for-each-schedule
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.core import callback
from homeassistant.components.switch import SwitchEntity

from .entity import IRobotEntity
from .structural_failures import record_failure, record_success
from .robot_log import robot_logger
from .prime_rest import prime_rest
from .schedule_ownership import of_another_robot

if TYPE_CHECKING:
    from .models import RoombaConfigEntry

_LOGGER = logging.getLogger(__name__)

#: One lock for each container, not for each robot: robots of a household write the same
#: ones.
#: Why: docs/development/schedules.md#a-write-replaces-everything
_CONTAINER_LOCKS: dict[str, asyncio.Lock] = {}


def _container_lock(entry_id: str, container_id: str) -> asyncio.Lock:
    del entry_id  # the container is the household's, see above
    return _CONTAINER_LOCKS.setdefault(container_id, asyncio.Lock())


async def async_read_schedule_containers(
    config_entry: RoombaConfigEntry,
) -> list[tuple[str, list[Any]]] | None:
    """The containers as (household_schedule_id, parsed schedules).

    None when the read failed, [] when there is nothing: only the second means that a schedule is gone.
    Why: docs/development/schedules.md#a-write-replaces-everything
    """
    data = config_entry.runtime_data
    rest = prime_rest(data)
    household_id = data.prime_household_id
    if rest is None or not household_id:
        return None

    try:
        response = await rest.get_schedules(household_id)
        record_success("schedule read")
    except Exception:  # noqa: BLE001
        record_failure("schedule read", "get_schedules()")
        _LOGGER.debug("roomba_plus: get_schedules() failed", exc_info=True)
        return None

    from roombapy_prime.models.schedules_dnd import (  # noqa: PLC0415
        HouseholdSchedule,
    )

    containers: list[tuple[str, list[Any]]] = []
    for container in getattr(response, "household_schedules", None) or []:
        container_id = getattr(container, "household_schedule_id", None)
        if not container_id:
            continue
        containers.append((
            container_id,
            [
                HouseholdSchedule.from_json(raw)
                for raw in (getattr(container, "schedules", None) or [])
                if isinstance(raw, dict)
            ],
        ))
    return containers


#: How many rooms a label names before "+n".
_MAX_ROOMS_IN_LABEL = 2


def _schedule_region_ids(options: Any) -> list[str]:
    """The region ids a schedule cleans, in its order. Reads the parsed command and the one
    wrapped in `command`, as the cloud sends it.
    """
    ids: list[str] = []
    for entry in getattr(options, "commands", None) or []:
        if not isinstance(entry, dict):
            continue
        command = entry.get("command") if isinstance(entry.get("command"), dict) else entry
        if not isinstance(command, dict):
            continue
        for region in command.get("regions") or []:
            if not isinstance(region, dict):
                continue
            region_id = region.get("region_id")
            if region_id is not None and str(region_id) not in ids:
                ids.append(str(region_id))
    return ids


def _schedule_days(options: Any, weekday_names: dict[int, str] | None = None) -> str:
    """The weekdays of a label, "Mon-Thu" or "Fri", in Home Assistant's language.

    Only consecutive days become a range. Sorted, since the cloud's order changes between reads.
    """
    start = getattr(options, "start", None)
    raw = getattr(start, "day", None) if start else None
    # Called by a coordinator listener: an error here would harm the whole platform.
    if not raw or not isinstance(weekday_names, dict):
        return ""
    try:
        days = sorted({int(d) for d in raw})
    except (TypeError, ValueError):
        return ""
    labels = [weekday_names.get(d) for d in days]
    if not all(isinstance(label, str) and label for label in labels):
        return ""
    if len(days) > 2 and days == list(range(days[0], days[-1] + 1)):
        return f"{labels[0]}-{labels[-1]}"
    return ", ".join(str(x) for x in labels)


def _schedule_label(
    options: Any,
    room_names: dict[str, str] | None = None,
    weekday_names: dict[int, str] | None = None,
) -> str:
    """"Kitchen, Bathroom +3 Mon-Thu 09:00": what tells one schedule from another.

    Without names the days and the time, without a time the name.
    Why: docs/development/schedules.md#the-label-is-made-of-rooms-days-and-time
    """
    start = getattr(options, "start", None)
    hour = getattr(start, "hour", None) if start else None
    stamp = (
        f"{int(hour):02d}:{int(getattr(start, 'min', 0) or 0):02d}"
        if hour is not None else ""
    )

    days = _schedule_days(options, weekday_names)

    named = [
        name for region_id in _schedule_region_ids(options)
        if (name := (room_names or {}).get(region_id))
    ]
    if named:
        shown = ", ".join(named[:_MAX_ROOMS_IN_LABEL])
        if len(named) > _MAX_ROOMS_IN_LABEL:
            shown = f"{shown} +{len(named) - _MAX_ROOMS_IN_LABEL}"
        return " ".join(part for part in (shown, days, stamp) if part)

    if days or stamp:
        return " ".join(part for part in (days, stamp) if part)
    return (getattr(options, "name", None) or "").strip()


def build_prime_schedule_switches(
    config_entry: RoombaConfigEntry,
    containers: list[tuple[str, list[Any]]],
    room_names: dict[str, str] | None = None,
    weekday_names: dict[int, str] | None = None,
) -> list[PrimeScheduleSwitch]:
    """One switch for each schedule that can have one. Called at every refresh.

    Why: docs/development/schedules.md#quiet-hours-arrive-among-the-schedules
    """
    switches: list[PrimeScheduleSwitch] = []
    # Why: docs/development/schedules.md#whose-a-schedule-is
    other = of_another_robot(
        [s for _cid, items in containers for s in items or []],
        config_entry.runtime_data.blid,
    )
    for container_id, schedules in containers:
        for schedule in schedules:
            if not schedule.schedule_id or other(schedule):
                continue
            options = schedule.options
            # A schedule deleted in the app is usually not sent at all.
            if options.deleted:
                continue
            # Quiet hours: only they have an end.
            if options.end is not None or options.end_commands:
                continue
            # Not sent is not off.
            if options.enabled is None:
                continue
            switches.append(PrimeScheduleSwitch(
                config_entry, container_id, str(schedule.schedule_id),
                _schedule_label(options, room_names, weekday_names),
            ))
    return switches


class PrimeScheduleSwitch(IRobotEntity, SwitchEntity):
    """One schedule, on or off, known by its id.

    Why: docs/development/schedules.md#one-switch-for-each-schedule
    """

    _attr_has_entity_name = True

    #: The coordinator reads for all switches at once.
    _attr_should_poll = False

    def __init__(
        self,
        config_entry: RoombaConfigEntry,
        container_id: str,
        schedule_id: str,
        name: str,
    ) -> None:
        IRobotEntity.__init__(
            self,
            roomba=None,
            blid=config_entry.runtime_data.blid,
            config_entry=config_entry,
        )
        self._config_entry = config_entry
        self._container_id = container_id
        self._schedule_id = schedule_id
        self._attr_translation_key = "prime_schedule"
        self._attr_translation_placeholders = {
            "schedule": name or schedule_id
        }
        self._attr_unique_id = (
            f"{config_entry.runtime_data.blid}_schedule_{schedule_id}"
        )
        self._attr_is_on: bool | None = None

    @property
    def suggested_object_id(self) -> str:
        """From the schedule's id: the same in every language, and unchanged when the label
        changes.
        """
        return f"schedule_{self._schedule_id}"

    @property
    def available(self) -> bool:
        """Unknown is not off."""
        return self._attr_is_on is not None

    async def async_added_to_hass(self) -> None:
        # It sets the device name, on Prime too.
        await super().async_added_to_hass()

        coordinator = self._config_entry.runtime_data.prime_schedule_coordinator
        if coordinator is not None:
            self.async_on_remove(
                coordinator.async_add_listener(self._handle_coordinator_update)
            )
            if coordinator.data is not None:
                self._apply(coordinator.data)
                return
        await self.async_update()

    @callback
    def _handle_coordinator_update(self) -> None:
        coordinator = self._config_entry.runtime_data.prime_schedule_coordinator
        if coordinator is not None and coordinator.data is not None:
            self._apply(coordinator.data)
            self.async_write_ha_state()

    def _apply(self, containers: list[tuple[str, list[Any]]]) -> None:
        """Set is_on from the containers. None stays None, which `available` reads."""
        for container_id, schedules in containers:
            if container_id != self._container_id:
                continue
            for schedule in schedules:
                if schedule.schedule_id == self._schedule_id:
                    self._attr_is_on = schedule.options.enabled
                    self._refresh_label(schedule.options)
                    return
        # Deleted in the app: unknown, not off.
        self._attr_is_on = None

    def _refresh_label(self, options: Any) -> None:
        """Keep the name in step with the rooms, days and time of the schedule.

        Why: docs/development/schedules.md#the-label-is-made-of-rooms-days-and-time
        """
        coordinator = self._config_entry.runtime_data.prime_schedule_coordinator
        label = _schedule_label(
            options,
            coordinator.room_names if coordinator is not None else None,
            coordinator.weekday_names if coordinator is not None else None,
        )
        if label and label != self._attr_translation_placeholders.get("schedule"):
            self._attr_translation_placeholders = {"schedule": label}
            # Home Assistant caches `name`, and a new placeholder does not clear it.
            self.__dict__.pop("name", None)

    async def async_update(self) -> None:
        """Read this schedule again. One that is gone makes the switch unavailable, a failed read
        keeps the state.
        """
        containers = await async_read_schedule_containers(self._config_entry)
        if containers is None:
            return
        self._apply(containers)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_set_enabled(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_set_enabled(False)

    async def _async_set_enabled(self, enabled: bool) -> None:
        """Read, change one flag, write the whole container back.

        Why: docs/development/schedules.md#a-write-replaces-everything
        """
        from dataclasses import replace  # noqa: PLC0415

        data = self._config_entry.runtime_data
        rest = prime_rest(data)
        household_id = data.prime_household_id
        if rest is None or not household_id:
            return

        async with _container_lock(
            self._config_entry.entry_id, self._container_id
        ):
            await self._async_set_enabled_locked(rest, household_id, enabled, replace)

    async def _async_set_enabled_locked(
        self, rest: Any, household_id: str, enabled: bool, replace: Any
    ) -> None:
        containers = await async_read_schedule_containers(self._config_entry)
        if containers is None:
            # Nothing is written from a failed read.
            robot_logger(_LOGGER, self._config_entry).warning(
                "roomba_plus: could not read schedules before writing -- "
                "schedule %s not changed", self._schedule_id,
            )
            return
        for container_id, schedules in containers:
            if container_id != self._container_id:
                continue

            found = False
            updated: list[Any] = []
            for schedule in schedules:
                if schedule.schedule_id == self._schedule_id:
                    options = schedule.options
                    if options.enabled is None:
                        # Invented options would overwrite the real ones.
                        return
                    updated.append(replace(schedule, options=replace(
                        options, enabled=enabled
                    )))
                    found = True
                else:
                    updated.append(schedule)

            if not found:
                # Deleted in the app meanwhile.
                robot_logger(_LOGGER, self._config_entry).warning(
                    "roomba_plus: schedule %s no longer exists on the robot",
                    self._schedule_id,
                )
                return

            await rest.update_schedules(household_id, container_id, updated)
            self._attr_is_on = enabled
            self.async_write_ha_state()
            # Why: docs/development/schedules.md#the-answer-is-what-the-robot-stored
            coordinator = self._config_entry.runtime_data.prime_schedule_coordinator
            if coordinator is not None:
                coordinator.async_set_updated_data([
                    (cid, updated if cid == container_id else items)
                    for cid, items in containers
                ])
            return


def quiet_hours_windows(
    containers: list[tuple[str, list[Any]]],
) -> list[dict[str, Any]]:
    """The quiet hours among the household's schedules. Read only.

    Why: docs/development/schedules.md#quiet-hours-arrive-among-the-schedules
    """
    windows: list[dict[str, Any]] = []
    for _container_id, schedules in containers:
        for schedule in schedules:
            options = getattr(schedule, "options", None)
            if options is None or getattr(options, "deleted", False):
                continue
            end = getattr(options, "end", None)
            if end is None and not getattr(options, "end_commands", None):
                continue
            start = getattr(options, "start", None)
            windows.append({
                "start": _clock(start),
                "end": _clock(end),
                "enabled": getattr(options, "enabled", None),
                "frequency": getattr(options, "frequency", None),
                "schedule_id": str(getattr(schedule, "schedule_id", "") or ""),
            })
    return windows


def _minutes_to_clock(value: Any) -> str | None:
    """Minutes since midnight as HH:MM, the form the sensor compares."""
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        return None
    if not 0 <= minutes < 1440:
        return None
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def prime_quiet_hours_windows(config_entry: RoombaConfigEntry) -> list[dict[str, Any]]:
    """The quiet hours where they are written, else those among the schedules.

    Why: docs/development/prime-robots.md#what-the-cloud-is-asked-for
    """
    coordinator = config_entry.runtime_data.prime_schedule_coordinator
    if coordinator is None:
        return []
    dnd = coordinator.quiet_hours
    start = getattr(dnd, "daily_start", None)
    end = getattr(dnd, "daily_end", None)
    if start is not None and end is not None:
        clock_start = _minutes_to_clock(start)
        clock_end = _minutes_to_clock(end)
        # A window without one of its ends is none.
        if clock_start is None or clock_end is None:
            return []
        return [{
            "start": clock_start,
            "end": clock_end,
            # It sends no flag. The sensor takes unknown as active.
            "enabled": None,
            "source": "dnd endpoint",
        }]
    if coordinator.data is None:
        return []
    return quiet_hours_windows(coordinator.data)


def _clock(value: Any) -> str | None:
    """A schedule time as HH:MM, from fields or from text."""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    hour = getattr(value, "hour", None)
    minute = getattr(value, "min", None)
    if minute is None:
        minute = getattr(value, "minute", None)
    if hour is None:
        return None
    return f"{int(hour):02d}:{int(minute or 0):02d}"
