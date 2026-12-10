"""Trefferbilder der Wurfanalyse als Bild-Entitaeten (ab 0.4.0, Tag und Vergleich ab 0.5.0).

Die Bilder kommen vom Relais (/api/wurfbild.png), sobald sich die Wurfanalyse oder die Auswahl aendert, und werden unter
/config/darts_relay/ gespeichert. So bleiben sie auch sichtbar, wenn der Darts-PC aus ist oder Home Assistant neu startet.
- Trefferbild: die letzten 7 Tage.
- Trefferbild Tag: der Spieltag aus "Trefferbild Tag" (Auswahl), jeder Tag einzeln gespeichert.
- Trefferbild Vergleich: dieser Tag und der Tag aus "Trefferbild Vergleich" uebereinander.
"""
import contextlib
import logging
import os
import tempfile
from dataclasses import dataclass
from typing import Any

import aiohttp
from homeassistant.components.image import ImageEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from . import DartsRelayConfigEntry
from .const import DOMAIN
from .coordinator import DartsRelayCoordinator
from .entity import DartsRelayEntity
from .select import game_days

_LOGGER = logging.getLogger(__name__)
PNG = b"\x89PNG\r\n\x1a\n"


async def async_setup_entry(hass: HomeAssistant, entry: DartsRelayConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    async_add_entities([HitMapImage(hass, coordinator, "week"), HitMapImage(hass, coordinator, "day"),
                        HitMapImage(hass, coordinator, "compare")])


def _read(path: str) -> tuple[bytes | None, float | None]:
    try:
        with open(path, "rb") as f:
            return f.read(), os.path.getmtime(path)
    except OSError:
        return None, None


def _write(path: str, data: bytes) -> None:
    # Eigene Zwischendatei je Schreibvorgang: "Tag" und "Vergleich" speichern ohne Vergleichstag dieselbe Datei
    # gleichzeitig; mit einem gemeinsamen .tmp fand das zweite os.replace die Datei nicht mehr (0.6.2).
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=os.path.basename(path) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


@dataclass(frozen=True)
class _Request:
    params: tuple[tuple[str, str], ...]   # Abfrage an /api/wurfbild.png
    path: str                             # gespeichertes Bild in /config/darts_relay/
    key: Any                              # aendert sich, wenn das Bild neu geholt werden muss


KEYS = {"week": "hit_map", "day": "hit_map_day_image", "compare": "hit_map_compare_image"}


class HitMapImage(DartsRelayEntity, ImageEntity):
    _attr_content_type = "image/png"

    def __init__(self, hass: HomeAssistant, coordinator: DartsRelayCoordinator, mode: str) -> None:
        DartsRelayEntity.__init__(self, coordinator, KEYS[mode])
        ImageEntity.__init__(self, hass)
        self._mode = mode
        entry_id = coordinator.config_entry.entry_id
        self._dir = hass.config.path(DOMAIN)
        self._week_path = os.path.join(self._dir, f"{entry_id}_trefferbild.png")
        self._day_dir = os.path.join(self._dir, f"{entry_id}_tage")
        self._image: bytes | None = None
        self._shown: str | None = None   # Datei, aus der das gezeigte Bild stammt
        self._key: Any = None
        self._busy = False
        self._again = False

    @property
    def available(self) -> bool:   # gespeicherte Bilder bleiben sichtbar, auch wenn das Relais aus ist
        return self._image is not None or self.coordinator.online

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._maybe_fetch()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._maybe_fetch()
        super()._handle_coordinator_update()

    def _analysis_key(self) -> Any:
        a = (self.coordinator.data or {}).get("analysis") or {}
        return (a.get("darts_total"), (a.get("t20") or {}).get("darts"), (a.get("double") or {}).get("darts"))

    def _request(self) -> _Request | None:
        """Welches Bild gerade gezeigt werden soll."""
        if self._mode == "week":
            return _Request((), self._week_path, self._analysis_key())
        days = game_days(self.coordinator)
        if not days:
            return None
        day = self.coordinator.hitmap_day if self.coordinator.hitmap_day in days else days[0]
        live = self._analysis_key()   # nur der neueste Tag kann noch wachsen
        if self._mode == "day":
            return _Request((("tag", day),), os.path.join(self._day_dir, f"{day}.png"), (day, live if day == days[0] else None))
        other = self.coordinator.hitmap_compare
        if other not in days or other == day:
            return _Request((("tag", day),), os.path.join(self._day_dir, f"{day}.png"), (day, live if day == days[0] else None))
        grows = days[0] in (day, other)
        return _Request((("tag", day), ("vergleich", other)), os.path.join(self._day_dir, f"vergleich_{day}_{other}.png"),
                        (day, other, live if grows else None))

    @callback
    def _maybe_fetch(self) -> None:
        if self._busy:
            self._again = True
            return
        req = self._request()
        if req is None or (req.path == self._shown and req.key == self._key and self._image is not None):
            return
        self._busy = True
        self.hass.async_create_task(self._update(req))

    async def _update(self, req: _Request) -> None:
        try:
            if req.path != self._shown:   # erst das gespeicherte Bild zeigen (geht auch ohne Relais)
                data, mtime = await self.hass.async_add_executor_job(_read, req.path)
                self._show(data, dt_util.utc_from_timestamp(mtime) if data else None, req.path)
                self._key = None
            if self.coordinator.online and req.key != self._key:
                await self._fetch(req)
        finally:
            self._busy = False
        if self._again:
            self._again = False
            self._maybe_fetch()

    @callback
    def _show(self, data: bytes | None, when: Any, path: str) -> None:
        self._shown = path
        if data == self._image:
            return
        self._image = data
        self._attr_image_last_updated = when or dt_util.utcnow()
        self.async_write_ha_state()

    async def _fetch(self, req: _Request) -> None:
        url = f"http://{self.coordinator.host}:{self.coordinator.port}/api/wurfbild.png"
        try:
            async with self.coordinator.session.get(url, params=dict(req.params),
                                                    timeout=aiohttp.ClientTimeout(total=30)) as resp:
                resp.raise_for_status()
                data = await resp.read()
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.debug("Trefferbild nicht geholt: %s", err)
            return
        if not data.startswith(PNG):
            _LOGGER.debug("Trefferbild: Relais lieferte kein PNG")
            return
        self._key = req.key
        if data == self._image:
            return
        self._show(data, dt_util.utcnow(), req.path)
        try:
            await self.hass.async_add_executor_job(_write, req.path, data)
        except OSError as err:
            _LOGGER.warning("Trefferbild nicht gespeichert: %s", err)

    async def async_image(self) -> bytes | None:
        return self._image
