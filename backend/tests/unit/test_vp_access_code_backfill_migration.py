"""Regression tests for the virtual-printer access-code backfill (#83).

The startup migration copies the target printer's access code into
``virtual_printers.access_code`` (VARCHAR(8)) for non-proxy Bambu virtual
printers. Moonraker/OctoPrint-compatible VPs target non-Bambu printers whose
credential may be longer than eight characters: the copy made PostgreSQL abort
startup (22001) and, on SQLite, wrote a foreign credential into the row.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.core.database import run_migrations
from backend.tests.unit.test_library_file_type_backfill_migration import force_sqlite_dialect  # noqa: F401


@pytest.fixture
async def engine():
    from backend.app.core.database import load_all_models

    base_metadata = load_all_models()
    eng = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with eng.begin() as conn:
        await conn.run_sync(base_metadata.create_all)
    yield eng
    await eng.dispose()


async def _seed_printer(conn, printer_id: int, access_code: str, provider: str) -> None:
    from sqlalchemy.ext.asyncio import AsyncSession

    from backend.app.models.printer import Printer

    async with AsyncSession(bind=conn, expire_on_commit=False) as session:
        session.add(
            Printer(
                id=printer_id,
                name=f"P{printer_id}",
                serial_number=f"S{printer_id}",
                ip_address="10.0.0.1",
                access_code=access_code,
                provider=provider,
            )
        )
        await session.flush()


async def _seed_vp(conn, vp_id: int, *, protocol: str, mode: str, target: int, access_code: str | None) -> None:
    from sqlalchemy.ext.asyncio import AsyncSession

    from backend.app.models.virtual_printer import VirtualPrinter

    async with AsyncSession(bind=conn, expire_on_commit=False) as session:
        session.add(
            VirtualPrinter(
                id=vp_id,
                name=f"VP{vp_id}",
                enabled=False,
                mode=mode,
                protocol=protocol,
                target_printer_id=target,
                access_code=access_code,
                serial_suffix=f"39180000{vp_id}",
            )
        )
        await session.flush()


async def _code(conn, vp_id: int) -> str | None:
    row = await conn.execute(text("SELECT access_code FROM virtual_printers WHERE id = :id"), {"id": vp_id})
    return row.scalar_one()


@pytest.mark.asyncio
async def test_backfill_leaves_moonraker_vp_alone(engine):
    async with engine.begin() as conn:
        await _seed_printer(conn, 1, "a-very-long-moonraker-token", "moonraker")
        await _seed_vp(conn, 1, protocol="moonraker", mode="queue", target=1, access_code=None)
        await run_migrations(conn)
        assert await _code(conn, 1) is None


@pytest.mark.asyncio
async def test_backfill_still_syncs_bambu_vp(engine):
    async with engine.begin() as conn:
        await _seed_printer(conn, 1, "REALCODE", "bambu")
        await _seed_vp(conn, 1, protocol="bambu", mode="queue", target=1, access_code="OLDCODE1")
        await run_migrations(conn)
        assert await _code(conn, 1) == "REALCODE"


@pytest.mark.asyncio
async def test_backfill_skips_overlength_code_and_proxy(engine):
    async with engine.begin() as conn:
        await _seed_printer(conn, 1, "toolongcode123", "bambu")
        await _seed_printer(conn, 2, "PROXYCOD", "bambu")
        await _seed_vp(conn, 1, protocol="bambu", mode="review", target=1, access_code="KEEPME12")
        await _seed_vp(conn, 2, protocol="bambu", mode="proxy", target=2, access_code=None)
        await run_migrations(conn)
        assert await _code(conn, 1) == "KEEPME12"
        assert await _code(conn, 2) is None
