"""Polls Home Assistant select entities bound to printers.

Mirrors ``ha_sensor_manager``: one background loop refreshes every configured
``select.*`` / ``input_select.*`` entity on a fixed cadence and caches its
current option and option list in memory so printer cards and camera toolbars
never fan out per-client requests to Home Assistant.
"""

import asyncio
import logging
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.printer_ha_select import LAST_STATE_MAX_LENGTH, PrinterHASelect
from backend.app.services.ha_sensor_manager import persistable_state
from backend.app.services.homeassistant import extract_select_options, homeassistant_service
from backend.app.utils.local_time import utcnow_naive

logger = logging.getLogger(__name__)

POLL_INTERVAL = 15


@dataclass
class SelectReading:
    """The last thing we read (or successfully selected) for one select entity."""

    state: str | None  # exact-case HA state, None when unset/unavailable/unreadable
    options: list[str] = field(default_factory=list)
    reachable: bool = False


def evaluate_select(payload: dict | None) -> SelectReading:
    """Turn one HA state payload into a ``SelectReading``.

    Preserves exact casing of both ``state`` and ``options`` because HA's
    ``select_option`` service is case-sensitive. An entity whose integration is
    down reports ``"unavailable"`` (marked unreachable). An entity reporting
    ``"unknown"`` (no value chosen yet) remains reachable when it exposes
    selectable options so the user can pick one.
    """
    if not isinstance(payload, dict):
        return SelectReading(state=None, options=[], reachable=False)

    raw_state = payload.get("state")
    if raw_state in (None, "unavailable"):
        return SelectReading(state=None, options=[], reachable=False)

    options = extract_select_options(payload.get("attributes"))
    if raw_state == "unknown":
        return SelectReading(state=None, options=options, reachable=bool(options))

    return SelectReading(state=str(raw_state), options=options, reachable=True)


class HASelectManager:
    def __init__(self):
        self._task: asyncio.Task | None = None
        self._poll_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._readings: dict[int, SelectReading] = {}
        # Monotonic per-row version incremented by forget(), refresh_one(), and
        # record_selection() so a slow in-flight poll_once() cannot overwrite a
        # fresher user selection or resurrect a deleted row's cached state.
        self._versions: dict[int, int] = {}

    def _bump(self, select_id: int) -> int:
        next_version = self._versions.get(select_id, 0) + 1
        self._versions[select_id] = next_version
        return next_version

    # -- lifecycle ---------------------------------------------------------

    def start(self):
        if self._task is None:
            self._task = asyncio.create_task(self._poll_loop())
            logger.info("Home Assistant select poller started")

    def stop(self):
        if self._task:
            self._task.cancel()
            self._task = None
            logger.info("Home Assistant select poller stopped")

    # -- cache access ------------------------------------------------------

    def get_reading(self, select_id: int) -> SelectReading | None:
        return self._readings.get(select_id)

    def forget(self, select_id: int):
        """Drop a deleted or repointed select's cached reading."""
        self._bump(select_id)
        self._readings.pop(select_id, None)

    async def configure(self, db: AsyncSession) -> bool:
        """Load Home Assistant URL/token into the shared client; True if usable."""
        from backend.app.api.routes.settings import get_homeassistant_settings

        try:
            ha_settings = await get_homeassistant_settings(db)
        except Exception as e:
            logger.warning("Failed to read Home Assistant settings: %s", e)
            return False
        if not ha_settings["ha_url"] or not ha_settings["ha_token"]:
            return False
        homeassistant_service.configure(ha_settings["ha_url"], ha_settings["ha_token"])
        return True

    # -- polling -----------------------------------------------------------

    async def _poll_loop(self):
        # Poll first, sleep after (matching location_ha_sensor_manager) so
        # controls become reachable right after a restart instead of staying
        # disabled for a full poll interval.
        while True:
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.warning("Home Assistant select poll failed: %s", e)
            try:
                await asyncio.sleep(POLL_INTERVAL)
            except asyncio.CancelledError:
                break

    async def poll_once(self):
        """One pass over every configured select entity."""
        from backend.app.core.database import async_session

        async with self._poll_lock, async_session() as db:
            result = await db.execute(select(PrinterHASelect))
            items = list(result.scalars().all())

            live = {item.id for item in items}
            for stale in set(self._readings) - live:
                self._readings.pop(stale, None)
            for stale in set(self._versions) - live:
                self._versions.pop(stale, None)

            if not items:
                return

            versions = {item.id: self._versions.get(item.id, 0) for item in items}
            if not await self.configure(db):
                async with self._write_lock:
                    for item in items:
                        if self._versions.get(item.id, 0) == versions[item.id]:
                            self._readings[item.id] = SelectReading(state=None, options=[], reachable=False)
                return

            states = await homeassistant_service.fetch_states(sorted({item.entity_id for item in items}))
            await self._apply(db, items, states, versions)

    async def refresh_one(self, db: AsyncSession, item: PrinterHASelect) -> SelectReading:
        """Read a single select entity now on the caller's session."""
        version = self._bump(item.id)
        if not await self.configure(db):
            reading = SelectReading(state=None, options=[], reachable=False)
            async with self._write_lock:
                if self._versions.get(item.id) == version:
                    # Bump again so a poll that captured ``version`` mid-refresh cannot overwrite this.
                    self._bump(item.id)
                    self._readings[item.id] = reading
            return reading

        states = await homeassistant_service.fetch_states([item.entity_id])
        reading = evaluate_select(states.get(item.entity_id))
        async with self._write_lock:
            if self._versions.get(item.id) != version:
                return self._readings.get(item.id, reading)

            self._apply_to_row(item, reading, utcnow_naive())
            await db.commit()
            await db.refresh(item)
            if self._versions.get(item.id) == version:
                # Bump again so a poll that captured ``version`` mid-refresh skips this row.
                self._bump(item.id)
                self._readings[item.id] = reading
            return self._readings.get(item.id, reading)

    async def record_selection(
        self,
        db: AsyncSession,
        item: PrinterHASelect,
        option: str,
        options: list[str],
        *,
        expected_entity_id: str | None = None,
    ) -> SelectReading | None:
        """Persist a just-accepted option immediately after ``select_option`` succeeds.

        Async-backed HA entities (such as MQTT camera-lens selectors) can take
        a moment to echo the new state back to HA; updating the cache and DB
        immediately avoids flashing the old option before the next poll tick
        reconciles. Returns ``None`` if the binding was deleted or rebound to a
        different entity while ``select_option`` was in flight.
        """
        select_id = item.id
        reading = SelectReading(state=option, options=list(options), reachable=True)
        async with self._write_lock:
            # Drop any snapshot opened before a concurrent PATCH/DELETE committed.
            await db.rollback()
            current = await db.get(PrinterHASelect, select_id, populate_existing=True)
            if current is None or (expected_entity_id is not None and current.entity_id != expected_entity_id):
                return None
            version = self._bump(select_id)
            self._apply_to_row(current, reading, utcnow_naive())
            await db.commit()
            await db.refresh(current)
            if self._versions.get(select_id) == version:
                self._readings[select_id] = reading
            return reading

    @staticmethod
    def _apply_to_row(item: PrinterHASelect, reading: SelectReading, now) -> None:
        item.last_checked = now
        if reading.reachable:
            persisted = persistable_state(reading.state, LAST_STATE_MAX_LENGTH)
            if item.last_state != persisted:
                item.last_state = persisted
                item.last_changed = now
            if item.last_options != reading.options:
                item.last_options = list(reading.options)

    async def _apply(
        self,
        db: AsyncSession,
        items: list[PrinterHASelect],
        states: dict[str, dict | None],
        versions: dict[int, int],
    ):
        """Fold poll results into the cache and DB, skipping rows superseded mid-poll."""
        now = utcnow_naive()
        async with self._write_lock:
            updated: list[tuple[int, SelectReading]] = []
            for item in items:
                if self._versions.get(item.id, 0) != versions.get(item.id, 0):
                    continue
                reading = evaluate_select(states.get(item.entity_id))
                self._apply_to_row(item, reading, now)
                updated.append((item.id, reading))
            if updated:
                await db.commit()
                for select_id, reading in updated:
                    if self._versions.get(select_id, 0) == versions.get(select_id, 0):
                        self._readings[select_id] = reading


ha_select_manager = HASelectManager()
