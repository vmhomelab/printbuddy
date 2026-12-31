"""Keeps the 25/50/75% progress milestone of running prints across a Printbuddy restart.

The milestone a print already announced lives in memory (``main._last_progress_milestone``).
After a restart that memory is empty, so the next status update of a print that is already
at, say, 80% announced "75%" again -- once per restart -- and 25 / 50 could never follow.
The milestone is therefore saved (settings key ``progress_milestones``) and put back when the
same print is seen again.
"""

from __future__ import annotations

import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

SETTING_KEY = "progress_milestones"
_UNKNOWN = "unknown"


def split_job_key(key: str | None) -> tuple[str, str]:
    """``"<job id>:<file name>"`` -> (job id, file name); a missing part is ``unknown``."""
    if not key:
        return _UNKNOWN, _UNKNOWN
    job, _, name = key.partition(":")
    return job or _UNKNOWN, name or _UNKNOWN


def same_print(a: str | None, b: str | None) -> bool:
    """Do two job keys belong to one print?

    A printer can report the job id or the file name late or briefly not at all, which turns
    ``123:benchy.3mf`` into ``unknown:benchy.3mf`` and back. That is the same print: a part
    that is unknown on one side does not count as a difference.
    """
    if not a or not b:
        return False
    job_a, name_a = split_job_key(a)
    job_b, name_b = split_job_key(b)
    job_same = job_a == job_b or _UNKNOWN in (job_a, job_b)
    name_same = name_a == name_b or _UNKNOWN in (name_a, name_b)
    # at least one real part has to match, "unknown:unknown" is no evidence
    shared = (job_a == job_b and job_a != _UNKNOWN) or (name_a == name_b and name_a != _UNKNOWN)
    return job_same and name_same and shared


class ProgressMilestoneStore:
    """printer id -> {"job": job key, "m": milestone}, loaded once and written only when it changes."""

    def __init__(self) -> None:
        self._data: dict[str, dict[str, Any]] | None = None

    async def _load(self, db) -> dict[str, dict[str, Any]]:
        if self._data is None:
            from backend.app.api.routes.settings import get_setting

            data: dict[str, dict[str, Any]] = {}
            try:
                raw = await get_setting(db, SETTING_KEY)
                parsed = json.loads(raw) if raw else {}
                if isinstance(parsed, dict):
                    data = {
                        str(k): v
                        for k, v in parsed.items()
                        if isinstance(v, dict) and isinstance(v.get("job"), str) and v.get("m") in (25, 50, 75)
                    }
            except Exception:
                logger.debug("Could not read %s", SETTING_KEY, exc_info=True)
            self._data = data
        return self._data

    def may_hold(self, printer_id: int) -> bool:
        """False once it is known that nothing is saved for this printer (so idle printers cost nothing)."""
        return self._data is None or str(printer_id) in self._data

    async def restore(self, db, printer_id: int, job_key: str | None, progress: float) -> int:
        """The milestone already announced for this print (0 = none known).

        Not restored when the print is not the saved one, or its progress is below the saved
        milestone (a new print of the same file starts from zero again).
        """
        entry = (await self._load(db)).get(str(printer_id))
        if not entry or not same_print(entry["job"], job_key):
            return 0
        milestone = int(entry["m"])
        return milestone if progress >= milestone else 0

    async def save(self, db, printer_id: int, job_key: str | None, milestone: int) -> None:
        """Remember (or, with milestone 0, forget) a printer's milestone; no write when unchanged."""
        data = await self._load(db)
        key = str(printer_id)
        wanted = {"job": job_key, "m": milestone} if milestone in (25, 50, 75) and job_key else None
        if data.get(key) == wanted or (wanted is None and key not in data):
            return
        if wanted is None:
            data.pop(key, None)
        else:
            data[key] = wanted
        try:
            from backend.app.api.routes.settings import set_setting

            await set_setting(db, SETTING_KEY, json.dumps(data))
            await db.commit()
        except Exception:
            logger.warning("Could not save %s", SETTING_KEY, exc_info=True)


progress_milestone_store = ProgressMilestoneStore()
