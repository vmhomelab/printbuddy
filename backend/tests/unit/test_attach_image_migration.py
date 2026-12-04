"""Printbuddy's notification image toggle carries over to upstream's attach_photo.

``notification_providers.attach_image`` (Printbuddy) was replaced by upstream's
``attach_photo``. A provider whose images were turned off must stay off after
the upgrade, and the old column goes, so the schema matches a fresh install.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.core.database import _migrate_fold_attach_image_into_attach_photo


async def _run(create_sql: str, rows: list[tuple]) -> tuple[list[tuple], list[str]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.execute(text(create_sql))
            for row in rows:
                placeholders = ", ".join(f":v{i}" for i in range(len(row)))
                await conn.execute(
                    text(f"INSERT INTO notification_providers VALUES ({placeholders})"),  # noqa: S608
                    {f"v{i}": v for i, v in enumerate(row)},
                )
            await _migrate_fold_attach_image_into_attach_photo(conn)
            # A second start changes nothing.
            await _migrate_fold_attach_image_into_attach_photo(conn)
            result = (await conn.execute(text("SELECT id, attach_photo FROM notification_providers ORDER BY id"))).all()
            columns = [r[1] for r in (await conn.execute(text("PRAGMA table_info(notification_providers)"))).all()]
            return [tuple(r) for r in result], columns
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_turned_off_images_stay_off_and_the_old_column_goes():
    rows, columns = await _run(
        "CREATE TABLE notification_providers (id INTEGER PRIMARY KEY, attach_photo BOOLEAN, attach_image BOOLEAN)",
        [(1, True, False), (2, True, True), (3, True, None)],
    )

    assert rows == [(1, 0), (2, 1), (3, 1)]
    assert "attach_image" not in columns


@pytest.mark.asyncio
async def test_a_database_without_the_old_column_is_left_alone():
    rows, columns = await _run(
        "CREATE TABLE notification_providers (id INTEGER PRIMARY KEY, attach_photo BOOLEAN)",
        [(1, False)],
    )

    assert rows == [(1, 0)]
    assert columns == ["id", "attach_photo"]
