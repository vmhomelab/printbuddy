"""Live Activity updates for the Printbuddy iOS app while it is closed.

The app registers the push token of a running Live Activity (one per printer)
with ``POST /notifications/app-devices/live-activity``. On every printer status
change this service decides whether the lock screen needs news (state change,
finish time moved, progress without a finish time) and sends the new content to
the app publisher's relay, which holds the APNs key and forwards to Apple.
Self-hosted servers never see Apple credentials, like with Expo push.

The content mirrors the app (src/lib/liveActivityPlan.ts, toActivityState):
``title``, ``subtitle``, ``timerEndDateInMilliseconds`` (finish time) and
``progress`` (0–1, or the estimated start in epoch ms when a finish time is
known, so the widget's bar moves by itself).

Starting one while the app is closed (iOS 17.2+): the app also hands over its
*push-to-start* token (``POST /notifications/app-devices/live-activity/push-to-start``).
When a printer goes from not printing to printing/preparing and the phone has no
Live Activity for it, the server sends a ``start`` event through the same relay.
iOS creates the activity and wakes the app briefly, which then registers the new
activity's own push token like for any other activity; updates continue as above.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select

from backend.app.services.live_activity_picture import PICTURE_PREFIX, shrink_to_b64

logger = logging.getLogger(__name__)

RELAY_ENV = "PRINTBUDDY_LIVE_ACTIVITY_RELAY_URL"
ACTIVE = {"printing", "preparing", "paused"}
# no more than one routine update per printer and phone in this time (state changes go at once)
MIN_INTERVAL_S = 60
# a finish time that moved by less than this is not worth a push
ETA_SHIFT_S = 120
# progress steps sent when the printer gives no finish time
PROGRESS_STEP = 5
# With a finish time the bar and the countdown run by themselves, but the percentage next to them is only
# read off the timeline when iOS redraws the view, and only an update redraws it. So progress alone is
# worth a (low priority, at most one a minute) update even when the finish time holds.
PROGRESS_STEP_WITH_ETA = 2
# styling the app may hand over for a remotely started activity (LiveActivityAttributes of the widget)
ATTRIBUTE_KEYS = frozenset(
    {
        "name",
        "backgroundColor",
        "titleColor",
        "subtitleColor",
        "progressViewTint",
        "progressViewLabelColor",
        "deepLinkUrl",
        "timerType",
        "padding",
        "paddingDetails",
        "imagePosition",
        "imageWidth",
        "imageHeight",
        "imageWidthPercent",
        "imageHeightPercent",
        "imageAlign",
        "contentFit",
    }
)
DEFAULT_ATTRIBUTES = {"name": "ExpoLiveActivity"}
ATTRIBUTES_TYPE = "LiveActivityAttributes"
# Only a running print starts a Live Activity remotely. "preparing" is not enough: Prusa printers report BUSY
# (mapped to PREPARE) for filament loading/unloading, homing or maintenance moves without any print, and every
# idle -> busy -> idle flap used to start a new, never-ending activity on the lock screen.
START_STATES = {"printing"}
# states that mean "this print already has its activity"; preparing is deliberately not one of them
RUNNING_STATES = {"printing", "paused"}
# A remotely started activity only keeps moving on its own with a finish time (the bar and countdown then run on
# the phone). The first status of a print often has no remaining time yet, so the start waits for it, at most this long.
START_WAIT_S = 180
# ... and for the model picture a little more, once the finish time is known: the cover usually arrives a few
# seconds after the print begins (it comes from the archived 3MF), a start without it is the fallback.
START_PICTURE_WAIT_S = 40
# APNs rejects pushes above 4096 bytes; the picture is dropped from a push that would come close
MAX_PUSH_BYTES = 3800
# when the cover is looked for after a print began (seconds since the last try; the first try is at once)
PICTURE_RETRY_DELAYS_S = (0, 20, 30, 60, 90)
_EXT = re.compile(r"(\.gcode)?\.(gcode|3mf|bgcode|stl|step|stp|obj)$", re.IGNORECASE)


def state_key(state: Any) -> str:
    """The app's StateKey (src/lib/format.ts stateKey)."""
    if not getattr(state, "connected", False):
        return "offline"
    raw = (getattr(state, "state", "") or "").upper()
    if raw in ("IDLE", ""):
        return "idle"
    if raw in ("PREPARE", "SLICING"):
        return "preparing"
    if raw in ("RUNNING", "PRINTING"):
        return "printing"
    if raw in ("PAUSE", "PAUSED"):
        return "paused"
    if raw in ("FINISH", "FINISHED", "COMPLETE"):
        return "finished"
    if raw in ("FAILED", "ERROR", "CANCELLED"):
        return "failed"
    return "unknown"


def job_name(state: Any) -> str | None:
    name = (
        getattr(state, "subtask_name", None)
        or getattr(state, "current_print", None)
        or getattr(state, "gcode_file", None)
    )
    if not name:
        return None
    return _EXT.sub("", str(name).rsplit("/", 1)[-1]) or None


def _clock(epoch_ms: int, time_zone: str | None, hour12: bool | None) -> str:
    try:
        tz = ZoneInfo(time_zone) if time_zone else None
    except Exception:
        tz = None
    dt = datetime.fromtimestamp(epoch_ms / 1000, tz)
    if hour12:
        return dt.strftime("%I:%M %p").lstrip("0")
    return dt.strftime("%H:%M")


def estimated_start(now_ms: int, eta_ms: int, progress: float) -> int:
    """Same as the app: back-date the start so start…eta sits at the current progress now."""
    p = min(max(progress, 0.0), 0.99)
    remaining = max(0, eta_ms - now_ms)
    return round(now_ms - (remaining * p) / (1 - p))


async def cover_png(printer_id: int) -> bytes | None:
    """The cover of the print running on this printer (the picture the web UI shows), from disk only, or None.

    Never starts an FTP transfer: at print start the archive flow is still fetching the 3MF over the printer's one
    FTP socket. When the cover is not on disk yet, the caller asks again a little later.
    """
    from backend.app.api.routes.printers import local_cover_png

    return await local_cover_png(printer_id)


def _drop_picture(payload: dict) -> bool:
    """Take the picture out of a push; False when it carried none."""
    content = payload.get("content_state") or {}
    if "imageName" not in content:
        return False
    payload["content_state"] = {k: v for k, v in content.items() if k != "imageName"}
    return True


def _unnamed(name: str | None) -> bool:
    """No name, or the "#<id>" placeholder that older app versions registered when they had none."""
    return not name or re.fullmatch(r"#\d+", name) is not None


def build_content(reg: dict, state: Any, now_ms: int, picture: str | None = None) -> tuple[dict, int | None]:
    """Content state for the widget, and the finish time (epoch ms) if known."""
    key = state_key(state)
    pct = round(min(max(float(getattr(state, "progress", 0) or 0), 0.0), 100.0))
    labels = reg.get("labels") or {}
    states = labels.get("states") or {}
    name = reg.get("printer_name") or f"#{reg.get('printer_id')}"
    minutes = getattr(state, "remaining_time", 0) or 0
    eta_ms = now_ms + int(minutes) * 60_000 if key == "printing" and minutes > 0 else None
    parts = [job_name(state)]
    if key == "printing":
        if eta_ms:
            parts.append(
                f"{labels.get('eta_prefix') or 'done'} {_clock(eta_ms, reg.get('time_zone'), reg.get('hour12'))}"
            )
    else:
        parts.append(states.get(key) or key)
    content: dict[str, Any] = {
        "title": name if eta_ms else f"{name} · {pct} %",
        "subtitle": " · ".join(p for p in parts if p),
    }
    if eta_ms:
        content["timerEndDateInMilliseconds"] = eta_ms
        content["progress"] = estimated_start(now_ms, eta_ms, pct / 100)
    else:
        content["progress"] = pct / 100
    if picture and key in ACTIVE:
        # a content-state update replaces the whole state, so every push carries the picture again
        content["imageName"] = PICTURE_PREFIX + picture
    return content, eta_ms


def fill_attributes(attributes: dict, printer_id: int) -> dict:
    """``{printer_id}`` in string values becomes the printer's id.

    The app registers one attribute set per phone; with ``name`` = ``printbuddy:{printer_id}`` it can tell
    later which printer a remotely started activity belongs to (the activity's name comes back in its events).
    """
    return {k: v.replace("{printer_id}", str(printer_id)) if isinstance(v, str) else v for k, v in attributes.items()}


def valid_relay_url(url: str | None) -> bool:
    """https to a public host name only (no IP literals, no local names)."""
    if not url:
        return False
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or not host
        or "." not in host
        or host.endswith((".local", ".lan", ".internal", ".localhost"))
    ):
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        pass
    # The shared public-tier SSRF guard also catches numeric-encoded IPs
    # (``0x7f.0.0.1``), cloud metadata host names and non-ASCII hosts, which
    # the host-name checks above let through.
    from backend.app.api.routes._oidc_helpers import assert_safe_public_https_url

    try:
        assert_safe_public_https_url(url)
    except ValueError:
        return False
    return True


def relay_url_for(reg: dict) -> str | None:
    """The server's own setting wins; otherwise the relay the app was built with."""
    configured = os.environ.get(RELAY_ENV, "").strip()
    if configured:
        return configured
    url = reg.get("relay_url")
    return url if valid_relay_url(url) else None


@dataclass
class _Sent:
    key: str
    eta_ms: int | None
    pct: int
    at: float


@dataclass
class LiveActivityPush:
    """Registrations cached per printer; reloaded from the DB after every change."""

    _by_printer: dict[int, list[tuple[int, dict]]] | None = None
    _starters: list[tuple[int, dict]] = field(default_factory=list)
    _last_key: dict[int, str] = field(default_factory=dict)
    _sent: dict[tuple[int, int], _Sent] = field(default_factory=dict)
    _client: httpx.AsyncClient | None = None
    _names: dict[int, str] = field(default_factory=dict)
    # printer id -> when its print began and the start is still waiting for a finish time
    _pending_start: dict[int, float] = field(default_factory=dict)
    # printer id -> (job, base64 JPEG) of the picture for the print that is running
    _pictures: dict[int, tuple[str, str]] = field(default_factory=dict)
    _picture_jobs: dict[int, str] = field(default_factory=dict)  # job a picture was asked for (also when it failed)
    _picture_tasks: dict[int, asyncio.Task] = field(default_factory=dict)

    def invalidate(self) -> None:
        self._by_printer = None
        self._names.clear()

    async def _registrations(self, printer_id: int) -> list[tuple[int, dict]]:
        if self._by_printer is None:
            self._by_printer, self._starters = await self._load()
        return self._by_printer.get(printer_id, [])

    async def _load(self) -> tuple[dict[int, list[tuple[int, dict]]], list[tuple[int, dict]]]:
        from backend.app.core.database import async_session
        from backend.app.models.notification import NotificationProvider

        out: dict[int, list[tuple[int, dict]]] = {}
        starters: list[tuple[int, dict]] = []
        async with async_session() as db:
            result = await db.execute(
                select(NotificationProvider).where(NotificationProvider.provider_type == "printbuddy_app")
            )
            for provider in result.scalars():
                try:
                    config = (
                        json.loads(provider.config) if isinstance(provider.config, str) else (provider.config or {})
                    )
                except (TypeError, ValueError):
                    continue
                for pid, reg in (config.get("live_activities") or {}).items():
                    if isinstance(reg, dict) and str(pid).isdigit():
                        out.setdefault(int(pid), []).append((provider.id, {**reg, "printer_id": int(pid)}))
                start = config.get("live_activity_start")
                if isinstance(start, dict) and start.get("push_to_start_token"):
                    starters.append((provider.id, start))
        return out, starters

    def should_send(
        self, provider_id: int, printer_id: int, key: str, eta_ms: int | None, pct: int, now: float
    ) -> bool:
        last = self._sent.get((provider_id, printer_id))
        if last is None or last.key != key:
            return True
        if now - last.at < MIN_INTERVAL_S:
            return False
        if eta_ms and last.eta_ms:
            return abs(eta_ms - last.eta_ms) >= ETA_SHIFT_S * 1000 or abs(pct - last.pct) >= PROGRESS_STEP_WITH_ETA
        if eta_ms or last.eta_ms:
            return True
        return abs(pct - last.pct) >= PROGRESS_STEP

    async def _printer_name(self, printer_id: int) -> str:
        """The printer's name from the database, for registrations that came without one."""
        cached = self._names.get(printer_id)
        if cached:
            return cached
        from backend.app.core.database import async_session
        from backend.app.models.printer import Printer

        try:
            async with async_session() as db:
                name = (await db.execute(select(Printer.name).where(Printer.id == printer_id))).scalar_one_or_none()
        except Exception:
            logger.debug("Could not read the name of printer %s", printer_id, exc_info=True)
            return ""
        if name:
            self._names[printer_id] = name
        return name or ""

    def _picture_for(self, printer_id: int, state: Any) -> str | None:
        cached = self._pictures.get(printer_id)
        job = job_name(state)
        return cached[1] if cached and job and cached[0] == job else None

    def _picture_settled(self, printer_id: int, state: Any) -> bool:
        """The picture is there, or it was asked for and is not coming (no cover for this printer)."""
        job = job_name(state)
        task = self._picture_tasks.get(printer_id)
        return self._picture_for(printer_id, state) is not None or (
            job is not None and self._picture_jobs.get(printer_id) == job and (task is None or task.done())
        )

    def _ensure_picture(self, printer_id: int, state: Any) -> None:
        """Fetch the print's cover in the background (it can take a while), once per job."""
        job = job_name(state)
        if not job or self._picture_jobs.get(printer_id) == job:
            return
        self._picture_jobs[printer_id] = job
        self._picture_tasks[printer_id] = asyncio.create_task(self._load_picture(printer_id, job))

    async def _load_picture(self, printer_id: int, job: str) -> None:
        """Look for the cover a few times: the archived 3MF it comes from appears some seconds into the print."""
        for delay in PICTURE_RETRY_DELAYS_S:
            if delay:
                await asyncio.sleep(delay)
            if self._picture_jobs.get(printer_id) != job:
                return  # another print, or this one ended
            try:
                png = await asyncio.wait_for(cover_png(printer_id), timeout=60)
            except Exception:
                logger.debug("No cover for the Live Activity of printer %s", printer_id, exc_info=True)
                continue
            text = shrink_to_b64(png) if png else None
            if text:
                self._pictures[printer_id] = (job, text)
                # a push sent without the picture is on the phone: the next update has to bring it, not wait for a step
                for key in [k for k in self._sent if k[1] == printer_id]:
                    self._sent.pop(key, None)
                return

    def reset_sent(self, printer_id: int, provider_id: int | None = None) -> None:
        """Forget what was last sent, so the next status update goes out at once (a new token, a new picture)."""
        for key in [k for k in self._sent if k[1] == printer_id and (provider_id is None or k[0] == provider_id)]:
            self._sent.pop(key, None)

    def _forget_picture(self, printer_id: int) -> None:
        self._pictures.pop(printer_id, None)
        self._picture_jobs.pop(printer_id, None)
        task = self._picture_tasks.pop(printer_id, None)
        if task is not None and not task.done():
            task.cancel()

    async def observe(self, printer_id: int, state: Any) -> None:
        """Called on every status change of a printer (main.on_printer_status_change)."""
        regs = await self._registrations(printer_id)
        key = state_key(state)
        if key in ("offline", "unknown"):
            return  # no news while the printer can't be reached; the stale date covers it
        previous = self._last_key.get(printer_id)
        self._last_key[printer_id] = key
        if key in START_STATES and previous is not None and previous not in RUNNING_STATES:
            logger.info(
                "Live Activity: printer %s went %s -> %s; phones with a start token: %d, already with an activity: %d",
                printer_id,
                previous,
                key,
                len(self._starters),
                len(regs),
            )
            self._pending_start[printer_id] = time.time()
        if key in ACTIVE and (self._starters or regs):
            self._ensure_picture(printer_id, state)
        elif key not in ACTIVE:
            self._forget_picture(printer_id)
        if key in START_STATES and printer_id in self._pending_start:
            waited = time.time() - self._pending_start[printer_id]
            has_eta = (getattr(state, "remaining_time", 0) or 0) > 0
            ready = has_eta and (self._picture_settled(printer_id, state) or waited >= START_PICTURE_WAIT_S)
            if ready or waited >= START_WAIT_S:
                del self._pending_start[printer_id]
                await self._start_missing(printer_id, state, {pid for pid, _ in regs})
        elif key not in START_STATES and key != "paused":
            self._pending_start.pop(printer_id, None)
        if not regs:
            return
        now = time.time()
        now_ms = int(now * 1000)
        pct = round(float(getattr(state, "progress", 0) or 0))
        for provider_id, reg in regs:
            if _unnamed(reg.get("printer_name")):
                reg = {**reg, "printer_name": await self._printer_name(printer_id)}
            content, eta_ms = build_content(reg, state, now_ms, self._picture_for(printer_id, state))
            ending = key not in ACTIVE
            if not ending and not self.should_send(provider_id, printer_id, key, eta_ms, pct, now):
                continue
            urgent = ending or self._state_changed(provider_id, printer_id, key)
            self._sent[(provider_id, printer_id)] = _Sent(key, eta_ms, pct, now)
            gone = await self._send(reg, "end" if ending else "update", content, eta_ms, now, urgent=urgent)
            if ending or gone:
                await self.remove(provider_id, printer_id)

    async def _start_missing(self, printer_id: int, state: Any, have_activity: set[int]) -> None:
        """A print began: start the Live Activity on phones that have none for this printer.

        Only on the observed idle→active transition. After a server restart in the middle of
        a print there is no previous state, so an activity the user swiped away stays away.
        """
        now = time.time()
        now_ms = int(now * 1000)
        for provider_id, start in list(self._starters):
            if provider_id in have_activity:
                continue  # the app is open and already runs one for this printer
            reg = {
                **start,
                "printer_id": printer_id,
                "printer_name": (start.get("printer_names") or {}).get(str(printer_id))
                or await self._printer_name(printer_id),
            }
            content, eta_ms = build_content(reg, state, now_ms, self._picture_for(printer_id, state))
            attributes = fill_attributes({**DEFAULT_ATTRIBUTES, **(start.get("attributes") or {})}, printer_id)
            alert = {"title": content["title"], "body": content["subtitle"] or content["title"]}
            gone = await self._send(
                {**reg, "activity_token": start["push_to_start_token"]},
                "start",
                content,
                eta_ms,
                now,
                urgent=True,
                extra={"attributes_type": ATTRIBUTES_TYPE, "attributes": attributes, "alert": alert},
            )
            self._sent[(provider_id, printer_id)] = _Sent(
                state_key(state), eta_ms, round(float(getattr(state, "progress", 0) or 0)), now
            )
            if gone:
                await self.remove_starter(provider_id)

    async def remove_starter(self, provider_id: int) -> None:
        """Apple says the push-to-start token is gone: forget it until the app registers a new one."""
        from backend.app.core.database import async_session
        from backend.app.models.notification import NotificationProvider

        async with async_session() as db:
            provider = await db.get(NotificationProvider, provider_id)
            if provider is None:
                return
            config = json.loads(provider.config) if isinstance(provider.config, str) else dict(provider.config or {})
            if config.pop("live_activity_start", None) is None:
                return
            logger.warning(
                "Live Activity: Apple reports the push-to-start token of provider %s as gone; forgotten until the app "
                "registers a new one",
                provider_id,
            )
            provider.config = json.dumps(config)
            await db.commit()
        self.invalidate()

    def _state_changed(self, provider_id: int, printer_id: int, key: str) -> bool:
        last = self._sent.get((provider_id, printer_id))
        return last is None or last.key != key

    async def _send(
        self,
        reg: dict,
        event: str,
        content: dict,
        eta_ms: int | None,
        now: float,
        urgent: bool,
        extra: dict | None = None,
    ) -> bool:
        """POST to the relay. True when Apple says the token is gone (activity ended on the phone)."""
        url = relay_url_for(reg)
        if not url:
            if event == "start":
                logger.warning("Live Activity start for printer %s not sent: no relay address", reg.get("printer_id"))
            return False
        payload: dict[str, Any] = {
            "token": reg.get("activity_token"),
            "environment": reg.get("environment", "production"),
            "bundle_id": reg.get("bundle_id"),
            "event": event,
            "content_state": content,
            "priority": 10 if urgent else 5,
            "timestamp": int(now),
        }
        if extra:
            payload.update(extra)
        if eta_ms:
            payload["stale_date"] = int(eta_ms / 1000) + 15 * 60
        if event == "end":
            # leave the final state on the lock screen for a while, like the app does
            payload["dismissal_date"] = int(now) + 30 * 60
        if len(json.dumps(payload)) > MAX_PUSH_BYTES and _drop_picture(payload):
            logger.info(
                "Live Activity push for printer %s too large with the picture: sent without it", reg.get("printer_id")
            )
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=15)
        try:
            response = await self._client.post(url, json=payload)
            if response.status_code >= 400 and "PayloadTooLarge" in response.text and _drop_picture(payload):
                # a picture must never cost the update: try again without it
                response = await self._client.post(url, json=payload)
        except httpx.HTTPError as exc:
            logger.warning("Live Activity relay not reachable: %s", exc)
            return False
        # start, update and end are each at most one a minute per printer, so one line each stays quiet
        logger.info(
            "Live Activity %s for printer %s: relay answered HTTP %s",
            event,
            reg.get("printer_id"),
            response.status_code,
        )
        if response.status_code == 410:
            return True
        if response.status_code >= 400:
            logger.warning("Live Activity relay HTTP %s: %s", response.status_code, response.text[:200])
        return False

    async def remove(self, provider_id: int, printer_id: int) -> None:
        from backend.app.core.database import async_session
        from backend.app.models.notification import NotificationProvider

        self._sent.pop((provider_id, printer_id), None)
        async with async_session() as db:
            provider = await db.get(NotificationProvider, provider_id)
            if provider is None:
                return
            config = json.loads(provider.config) if isinstance(provider.config, str) else dict(provider.config or {})
            activities = dict(config.get("live_activities") or {})
            if activities.pop(str(printer_id), None) is None:
                return
            config["live_activities"] = activities
            provider.config = json.dumps(config)
            await db.commit()
        self.invalidate()


live_activity_push = LiveActivityPush()
