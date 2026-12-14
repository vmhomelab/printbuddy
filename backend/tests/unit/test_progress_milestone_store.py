"""A progress milestone survives a restart, and a late job id is not a new print."""

import pytest

from backend.app.services.progress_milestone_store import ProgressMilestoneStore, same_print


def test_same_print_ignores_unknown_parts():
    assert same_print("12:benchy.3mf", "12:benchy.3mf")
    assert same_print("12:benchy.3mf", "unknown:benchy.3mf")
    assert same_print("12:unknown", "12:benchy.3mf")
    assert not same_print("12:benchy.3mf", "13:benchy.3mf")
    assert not same_print("12:benchy.3mf", "12:other.3mf")
    assert not same_print("unknown:unknown", "unknown:unknown")
    assert not same_print(None, "12:a")


@pytest.mark.asyncio
async def test_restore_after_restart(db_session):
    store = ProgressMilestoneStore()
    await store.save(db_session, 1, "12:benchy.3mf", 75)

    after_restart = ProgressMilestoneStore()  # new process: nothing in memory
    assert await after_restart.restore(db_session, 1, "12:benchy.3mf", 80) == 75
    assert await after_restart.restore(db_session, 1, "unknown:benchy.3mf", 80) == 75
    # a different print, or the same file started over (progress below the saved milestone)
    assert await after_restart.restore(db_session, 1, "13:benchy.3mf", 80) == 0
    assert await after_restart.restore(db_session, 1, "12:benchy.3mf", 10) == 0
    assert await after_restart.restore(db_session, 2, "12:benchy.3mf", 80) == 0


@pytest.mark.asyncio
async def test_save_zero_forgets_and_idle_printers_cost_nothing(db_session):
    store = ProgressMilestoneStore()
    await store.save(db_session, 1, "12:a.3mf", 50)
    assert store.may_hold(1) and not store.may_hold(2)
    await store.save(db_session, 1, None, 0)
    assert not store.may_hold(1)
    assert await ProgressMilestoneStore().restore(db_session, 1, "12:a.3mf", 99) == 0
