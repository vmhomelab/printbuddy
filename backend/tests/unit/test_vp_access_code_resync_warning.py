"""The VP access-code backfill must say loudly when it rewrites a code (#84).

Since v0.2.5.6 a non-proxy VP with a target printer inherits that printer's
access code. The startup backfill rewrites diverged rows; the slicer still holds
the old code and then reports "wrong password". The rewrite must therefore be
logged at WARNING and tell the user to re-enter the code in the slicer.
"""

from __future__ import annotations

import logging

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from backend.app.core.database import run_migrations
from backend.tests.unit.test_library_file_type_backfill_migration import force_sqlite_dialect  # noqa: F401


@pytest.fixture
async def engine():
    from backend.app.core.database import load_all_models

    eng = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with eng.begin() as conn:
        await conn.run_sync(load_all_models().create_all)
    yield eng
    await eng.dispose()


async def _seed(conn, vp_code: str, printer_code: str) -> None:
    from backend.app.models.printer import Printer
    from backend.app.models.virtual_printer import VirtualPrinter

    async with AsyncSession(bind=conn, expire_on_commit=False) as session:
        session.add(Printer(id=1, name="A1", serial_number="S1", ip_address="10.0.0.1", access_code=printer_code))
        session.add(
            VirtualPrinter(
                id=1,
                name="QueueVP",
                mode="queue",
                protocol="bambu",
                target_printer_id=1,
                access_code=vp_code,
                serial_suffix="391800001",
            )
        )
        await session.flush()


@pytest.mark.asyncio
async def test_rewrite_warns_without_leaking_codes(engine, caplog):
    async with engine.begin() as conn:
        await _seed(conn, "OLDCODE1", "REALCODE")
        with caplog.at_level(logging.INFO, logger="backend.app.core.database"):
            await run_migrations(conn)
        code = (await conn.execute(text("SELECT access_code FROM virtual_printers"))).scalar_one()
    assert code == "REALCODE"
    records = [r for r in caplog.records if "access code synced" in r.getMessage()]
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    message = records[0].getMessage()
    assert "slicer" in message.lower()
    assert "OLDCODE1" not in message and "REALCODE" not in message


@pytest.mark.asyncio
async def test_synced_row_logs_nothing(engine, caplog):
    async with engine.begin() as conn:
        await _seed(conn, "REALCODE", "REALCODE")
        with caplog.at_level(logging.INFO, logger="backend.app.core.database"):
            await run_migrations(conn)
    assert not [r for r in caplog.records if "access code synced" in r.getMessage()]


@pytest.mark.asyncio
async def test_rewrite_marks_vp_for_ui_notice(engine):
    async with engine.begin() as conn:
        await _seed(conn, "OLDCODE1", "REALCODE")
        await run_migrations(conn)
        flag = (await conn.execute(text("SELECT access_code_resynced FROM virtual_printers"))).scalar_one()
    assert bool(flag) is True


@pytest.mark.asyncio
async def test_synced_row_is_not_marked(engine):
    async with engine.begin() as conn:
        await _seed(conn, "REALCODE", "REALCODE")
        await run_migrations(conn)
        flag = (await conn.execute(text("SELECT access_code_resynced FROM virtual_printers"))).scalar_one()
    assert bool(flag) is False


@pytest.mark.asyncio
async def test_notice_survives_a_second_start(engine):
    """The flag is durable: a restart must not clear it (only the user does)."""
    async with engine.begin() as conn:
        await _seed(conn, "OLDCODE1", "REALCODE")
        await run_migrations(conn)
        await run_migrations(conn)
        flag = (await conn.execute(text("SELECT access_code_resynced FROM virtual_printers"))).scalar_one()
    assert bool(flag) is True


@pytest.mark.asyncio
async def test_first_fill_of_an_empty_code_is_not_marked(engine):
    """No previous code means no slicer can hold a stale one: nothing to warn about."""
    from sqlalchemy.ext.asyncio import AsyncSession

    from backend.app.models.printer import Printer
    from backend.app.models.virtual_printer import VirtualPrinter

    async with engine.begin() as conn:
        async with AsyncSession(bind=conn, expire_on_commit=False) as session:
            session.add(Printer(id=1, name="A1", serial_number="S1", ip_address="10.0.0.1", access_code="REALCODE"))
            session.add(
                VirtualPrinter(
                    id=1,
                    name="NewVP",
                    mode="queue",
                    protocol="bambu",
                    target_printer_id=1,
                    access_code=None,
                    serial_suffix="391800001",
                )
            )
            await session.flush()
        await run_migrations(conn)
        row = (await conn.execute(text("SELECT access_code, access_code_resynced FROM virtual_printers"))).one()
    assert row.access_code == "REALCODE"
    assert bool(row.access_code_resynced) is False
