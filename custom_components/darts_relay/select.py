"""Auswahl des Spieltags fuer das Trefferbild (ab 0.5.0).

Das Relais liefert in /ha unter game_days die Spieltage mit ausgewerteten Darts (ein Spieltag geht von 6 bis 6 Uhr).
"Trefferbild Tag" waehlt den Tag fuer das Tagesbild, "Trefferbild Vergleich" einen zweiten Tag fuer das Vergleichsbild.
Wer den neuesten Tag waehlt, bleibt beim neuesten: am naechsten Spieltag springt die Auswahl mit.
"""
import time

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import DartsRelayConfigEntry
from .coordinator import DartsRelayCoordinator
from .entity import DartsRelayEntity

NONE = "–"
WEEKDAYS = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")


async def async_setup_entry(hass: HomeAssistant, entry: DartsRelayConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    async_add_entities([HitMapDaySelect(coordinator), HitMapCompareSelect(coordinator)])


def label(day: str) -> str:
    """"2026-11-27" -> "Fr 27.11.2026"."""
    try:
        t = time.strptime(day, "%Y-%m-%d")
    except ValueError:
        return day
    return f"{WEEKDAYS[t.tm_wday]} {t.tm_mday:02d}.{t.tm_mon:02d}.{t.tm_year}"


def game_days(coordinator: DartsRelayCoordinator) -> list[str]:
    """Spieltage vom Relais, neueste zuerst ("JJJJ-MM-TT")."""
    out = []
    for item in (coordinator.data or {}).get("game_days") or []:
        day = item[0] if isinstance(item, (list, tuple)) and item else item
        if isinstance(day, str):
            out.append(day)
    return out


class _DaySelect(DartsRelayEntity, SelectEntity, RestoreEntity):
    _attr_icon = "mdi:calendar"
    _attr_has_none = False

    def __init__(self, coordinator: DartsRelayCoordinator, key: str) -> None:
        super().__init__(coordinator, key)
        self._key = key

    @property
    def available(self) -> bool:   # bleibt auch ohne Relais bedienbar (Bilder liegen zwischengespeichert in HA)
        return bool(game_days(self.coordinator))

    def _get(self) -> str | None:
        raise NotImplementedError

    def _set(self, day: str | None) -> None:
        raise NotImplementedError

    @property
    def options(self) -> list[str]:
        opts = [label(d) for d in game_days(self.coordinator)]
        return ([NONE] + opts) if self._attr_has_none else opts

    @property
    def current_option(self) -> str | None:
        days = game_days(self.coordinator)
        day = self._get()
        if day in days:
            return label(day)
        if day is None and self._attr_has_none:
            return NONE
        return label(days[0]) if days else None

    @property
    def extra_state_attributes(self) -> dict:
        days = game_days(self.coordinator)
        day = self._get()
        if day not in days:
            day = None if self._attr_has_none else (days[0] if days else None)
        return {"day": day, "latest": self._get() is None}

    async def async_select_option(self, option: str) -> None:
        days = game_days(self.coordinator)
        if option == NONE:
            day = None
        else:
            day = next((d for d in days if label(d) == option), None)
            if day is None:
                return
            if day == days[0] and not self._attr_has_none:
                day = None   # neuester Tag: beim neuesten bleiben
        self._set(day)
        self.coordinator.async_update_listeners()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and not last.attributes.get("latest"):
            day = last.attributes.get("day")
            self._set(day if isinstance(day, str) else None)
            self.coordinator.async_update_listeners()


class HitMapDaySelect(_DaySelect):
    def __init__(self, coordinator: DartsRelayCoordinator) -> None:
        super().__init__(coordinator, "hit_map_day")

    def _get(self) -> str | None:
        return self.coordinator.hitmap_day

    @callback
    def _set(self, day: str | None) -> None:
        self.coordinator.hitmap_day = day


class HitMapCompareSelect(_DaySelect):
    _attr_has_none = True
    _attr_icon = "mdi:compare-horizontal"

    def __init__(self, coordinator: DartsRelayCoordinator) -> None:
        super().__init__(coordinator, "hit_map_compare")

    def _get(self) -> str | None:
        return self.coordinator.hitmap_compare

    @callback
    def _set(self, day: str | None) -> None:
        self.coordinator.hitmap_compare = day
