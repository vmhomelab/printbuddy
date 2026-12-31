"""A brief MQTT reconnect must not make a running print look new and repeat its milestone.

A Bambu H2C in LAN mode hit ``MQTT disconnected: rc=Keep alive timeout`` every few minutes and
reconnected seconds later. The disconnected status update took the "not printing" branch, which
forgot the print's job key and announced milestone; the reconnect then logged
``reset tracking for new print ... previous_job=None`` and sent "50% complete" again -- five
times in nine minutes.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app import main

pytestmark = pytest.mark.unit

PRINTER = 6161


class _SessionContext:
    def __init__(self, db):
        self.db = db

    async def __aenter__(self):
        return self.db

    async def __aexit__(self, exc_type, exc, tb):
        return False


def _frame(*, state: str = "RUNNING", connected: bool = True, layer: int = 68, total: int = 100):
    return SimpleNamespace(
        connected=connected,
        state=state,
        progress=75,
        layer_num=layer,
        total_layers=total,
        subtask_name="Bubbles AMS Multicolor_plate_1",
        subtask_id="0",
        gcode_file="Bubbles AMS Multicolor_plate_1.gcode.3mf",
        current_print="Bubbles AMS Multicolor_plate_1",
        remaining_time=354,
        temperatures={},
        stg_cur=0,
        cooling_fan_speed=None,
        big_fan1_speed=None,
        big_fan2_speed=None,
        chamber_light=None,
        active_extruder=None,
        tray_now=0,
        door_open=None,
        hms_errors=[],
        raw_data={"subtask_id": "0"},
    )


def _clean():
    main._last_status_broadcast.pop(PRINTER, None)
    main._last_progress_milestone.pop(PRINTER, None)
    main._last_progress_value.pop(PRINTER, None)
    main._progress_job_key.pop(PRINTER, None)
    main._pending_progress_milestone.pop(PRINTER, None)
    main._progress_milestone_restored.discard(PRINTER)
    main._print_almost_done_notified.pop(PRINTER, None)
    main._print_almost_done_last_progress.pop(PRINTER, None)
    main._first_layer_notified.pop(PRINTER, None)


@pytest.fixture(autouse=True)
def _isolated():
    _clean()
    yield
    _clean()


async def _feed(frames) -> int:
    """Feed status frames through the real callback; return how many milestone pushes went out."""
    db = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = SimpleNamespace(name="Mr. Ranger")
    db.execute = AsyncMock(return_value=result)
    store = SimpleNamespace(
        may_hold=MagicMock(return_value=True),
        restore=AsyncMock(return_value=0),
        save=AsyncMock(),
    )

    with (
        patch.object(main, "mqtt_relay") as mqtt_relay,
        patch.object(main, "printer_manager") as printer_manager,
        patch.object(main, "notification_service") as notification_service,
        patch.object(main, "notify_live_activity_service") as live_activity_service,
        patch.object(main, "smart_plug_manager") as smart_plug_manager,
        patch.object(main, "progress_milestone_store", store),
        patch.object(main, "async_session", side_effect=lambda: _SessionContext(db)),
        patch.object(main, "_get_progress_milestone_mode", AsyncMock(return_value="layers")),
        patch.object(main, "_capture_snapshot_for_notification", AsyncMock(return_value=None)),
        patch.object(main.ws_manager, "send_printer_status", new_callable=AsyncMock),
        patch.object(main, "printer_state_to_dict", return_value={"connected": True}),
    ):
        mqtt_relay.on_printer_status = AsyncMock()
        printer_manager.get_printer.return_value = SimpleNamespace(name="Mr. Ranger", provider="bambu")
        printer_manager.get_model.return_value = "H2C"
        printer_manager.is_awaiting_plate_clear.return_value = False
        notification_service.on_print_progress = AsyncMock()
        live_activity_service.on_print_progress = AsyncMock()
        smart_plug_manager.handle_print_state_change = AsyncMock()

        for frame in frames:
            await main.on_printer_status_change(PRINTER, frame)

    return notification_service.on_print_progress.await_count


@pytest.mark.asyncio
async def test_a_reconnect_does_not_repeat_the_milestone():
    """The reporter's log: RUNNING, keep-alive timeout, reconnect, over and over."""
    frames = [_frame(layer=68)]
    for layer in (69, 70, 71, 72):
        frames.append(_frame(state="RUNNING", connected=False, layer=layer - 1))
        frames.append(_frame(state="RUNNING", connected=True, layer=layer))

    assert await _feed(frames) == 1


@pytest.mark.asyncio
async def test_a_presumed_power_off_state_does_not_repeat_the_milestone():
    """``mark_power_off`` blanks the state to "unknown" until the printer talks again."""
    frames = [
        _frame(layer=68),
        _frame(state="unknown", connected=False, layer=68),
        _frame(state="RUNNING", connected=True, layer=69),
    ]

    assert await _feed(frames) == 1


@pytest.mark.asyncio
async def test_a_pause_does_not_repeat_the_milestone():
    frames = [_frame(layer=68), _frame(state="PAUSE", layer=68), _frame(state="RUNNING", layer=69)]

    assert await _feed(frames) == 1


@pytest.mark.asyncio
async def test_the_next_print_still_gets_its_milestones():
    """A finished print really is over: the same file printed again announces 50% again."""
    frames = [_frame(layer=68), _frame(state="FINISH", layer=100), _frame(layer=68)]

    assert await _feed(frames) == 2


def test_only_the_printer_reporting_an_idle_state_ends_a_print():
    assert main._print_has_ended(_frame(state="FINISH"))
    assert main._print_has_ended(_frame(state="IDLE"))
    assert main._print_has_ended(_frame(state="FAILED"))
    assert not main._print_has_ended(_frame(state="FINISH", connected=False))
    assert not main._print_has_ended(_frame(state="unknown", connected=False))
    assert not main._print_has_ended(_frame(state="PAUSE"))
    assert not main._print_has_ended(_frame(state="RUNNING", connected=False))
