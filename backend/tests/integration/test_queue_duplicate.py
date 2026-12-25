"""Integration tests for duplicating a pending queue item."""

import asyncio

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm import selectinload

from backend.app.core.database import Base, _create_engine
from backend.app.models.archive import PrintArchive
from backend.app.models.print_batch import PrintBatch, PrintBatchPlate
from backend.app.models.print_queue import PrintQueueItem
from backend.app.models.printer import Printer
from backend.app.services.print_batch import duplicate_queue_item

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


@pytest.fixture
async def printer(db_session):
    row = Printer(name="Dup", ip_address="192.168.9.50", serial_number="DUP0001", access_code="12345678", model="X1C")
    db_session.add(row)
    await db_session.commit()
    await db_session.refresh(row)
    return row


@pytest.fixture
async def archives(db_session):
    rows = [
        PrintArchive(
            filename=f"dup_{i}.3mf",
            print_name=f"Dup {i}",
            file_path=f"/tmp/dup_{i}.3mf",  # nosec B108
            file_size=1,
            content_hash=f"dup{i}",
            status="completed",
        )
        for i in (1, 2)
    ]
    db_session.add_all(rows)
    await db_session.commit()
    for row in rows:
        await db_session.refresh(row)
    return rows


async def _add(async_client, printer, archive, **extra):
    response = await async_client.post(
        "/api/v1/queue/", json={"printer_id": printer.id, "archive_id": archive.id, "manual_start": True, **extra}
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _duplicate(async_client, item_id):
    response = await async_client.post(f"/api/v1/queue/{item_id}/duplicate")
    assert response.status_code == 200, response.text
    return response.json()


async def _pending(db_session):
    """Pending items in queue order, as (id, archive_id, batch_id)."""
    db_session.expire_all()
    rows = await db_session.execute(
        select(PrintQueueItem.id, PrintQueueItem.archive_id, PrintQueueItem.batch_id)
        .where(PrintQueueItem.status == "pending")
        .order_by(PrintQueueItem.position, PrintQueueItem.id)
    )
    return [tuple(r) for r in rows.all()]


async def test_ungrouped_copy_goes_to_the_end(async_client, db_session, printer, archives):
    first = await _add(async_client, printer, archives[0], bed_levelling=False, auto_off_after=True)
    last = await _add(async_client, printer, archives[1])

    copy = await _duplicate(async_client, first["id"])

    assert [i for i, _, _ in await _pending(db_session)] == [first["id"], last["id"], copy["id"]]
    assert copy["batch_id"] is None
    for key in ("printer_id", "archive_id", "manual_start", "bed_levelling", "auto_off_after"):
        assert copy[key] == first[key], key


async def test_batch_copy_joins_its_batch(async_client, db_session, printer, archives):
    member = await _add(async_client, printer, archives[0], quantity=2)
    other = await _add(async_client, printer, archives[1], quantity=2)
    batch_id = member["batch_id"]
    assert batch_id is not None

    copy = await _duplicate(async_client, member["id"])

    assert copy["batch_id"] == batch_id
    order = await _pending(db_session)
    # Together with its batch, not after the other one.
    assert [b for _, _, b in order] == [batch_id] * 3 + [other["batch_id"]] * 2
    assert order[2][0] == copy["id"]
    batch = await db_session.get(PrintBatch, batch_id)
    assert batch.quantity == 3
    assert batch.name.endswith("×3")


async def test_batch_copy_raises_the_order_target(async_client, db_session, printer, archives):
    """The copy is one run more, not one of the runs the order already owes."""
    response = await async_client.post(
        "/api/v1/queue/batches",
        json={"name": "Order", "archive_id": archives[0].id, "plates": [{"plate_id": None, "quantity_target": 3}]},
    )
    batch_id = response.json()["id"]
    item = await _add(async_client, printer, archives[0], batch_id=batch_id)

    await _duplicate(async_client, item["id"])

    target = await db_session.scalar(
        select(PrintBatchPlate.quantity_target).where(PrintBatchPlate.batch_id == batch_id)
    )
    assert target == 4
    order = (await async_client.get(f"/api/v1/queue/batches/{batch_id}")).json()
    assert order["pending_count"] == 2
    assert order["remaining_count"] == 2
    assert order["name"] == "Order"


async def _order(async_client, archive, name, targets):
    """An order for *archive* as the print dialog creates it, one target per plate."""
    plates = [{"plate_id": plate_id, "quantity_target": wanted} for plate_id, wanted in targets.items()]
    response = await async_client.post(
        "/api/v1/queue/batches", json={"name": name, "archive_id": archive.id, "plates": plates}
    )
    assert response.status_code == 200, response.text
    return response.json()["id"]


async def _targets(db_session, batch_id):
    db_session.expire_all()
    rows = await db_session.execute(
        select(PrintBatchPlate.plate_id, PrintBatchPlate.quantity_target).where(PrintBatchPlate.batch_id == batch_id)
    )
    return dict(rows.tuples().all())


async def test_multi_plate_copy_raises_only_its_plate(async_client, db_session, printer, archives):
    batch_id = await _order(async_client, archives[0], "Dup 1 · 2 plates", {1: 2, 2: 3})
    await _add(async_client, printer, archives[0], batch_id=batch_id, plate_id=1)
    second = await _add(async_client, printer, archives[0], batch_id=batch_id, plate_id=2)

    copy = await _duplicate(async_client, second["id"])

    assert copy["plate_id"] == 2
    assert await _targets(db_session, batch_id) == {1: 2, 2: 4}
    batch = await db_session.get(PrintBatch, batch_id)
    assert batch.quantity == 6
    assert batch.name == "Dup 1 · 2 plates"


async def test_copy_of_a_plate_the_order_does_not_list(async_client, db_session, printer, archives):
    """An item grouped in by hand: no target to raise, so the total stays their sum."""
    batch_id = await _order(async_client, archives[0], "Order", {1: 2})
    extra = await _add(async_client, printer, archives[0], batch_id=batch_id, plate_id=5)

    await _duplicate(async_client, extra["id"])

    assert await _targets(db_session, batch_id) == {1: 2}
    assert (await db_session.get(PrintBatch, batch_id)).quantity == 2


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Dup 1 ×3", "Dup 1 ×4"),  # what the print dialog names it
        ("Vases for Anna ×3", "Vases for Anna ×3"),  # typed by hand, happens to end in the count
        ("Dup 1 ×7", "Dup 1 ×7"),  # not the count it would have been given
        ("Dup 1", "Dup 1"),
    ],
)
async def test_only_an_automatic_name_is_rewritten(async_client, db_session, printer, archives, name, expected):
    batch_id = await _order(async_client, archives[0], name, {None: 3})
    item = await _add(async_client, printer, archives[0], batch_id=batch_id)

    await _duplicate(async_client, item["id"])

    batch = await db_session.get(PrintBatch, batch_id, populate_existing=True)
    assert (batch.name, batch.quantity) == (expected, 4)


async def test_renamed_batch_keeps_its_name(async_client, db_session, printer, archives):
    item = await _add(async_client, printer, archives[0], quantity=2)
    url = f"/api/v1/queue/batches/{item['batch_id']}"
    assert (await async_client.patch(url, json={"name": "Spare parts ×2"})).status_code == 200

    await _duplicate(async_client, item["id"])

    assert (await async_client.get(url)).json()["name"] == "Spare parts ×2"


async def test_copy_when_no_other_member_is_pending(async_client, db_session, printer, archives):
    """The scheduler has started the other members, also those after the source."""
    member = await _add(async_client, printer, archives[0], quantity=3)
    other = await _add(async_client, printer, archives[1])
    await db_session.execute(
        update(PrintQueueItem)
        .where(PrintQueueItem.batch_id == member["batch_id"], PrintQueueItem.id != member["id"])
        .values(status="printing")
    )
    await db_session.commit()

    copy = await _duplicate(async_client, member["id"])

    assert [i for i, _, _ in await _pending(db_session)] == [member["id"], copy["id"], other["id"]]


async def test_simultaneous_copies_while_the_scheduler_starts_a_member(test_engine, tmp_path):
    """Separate connections, as in production: no lost count, no shared position."""
    engine = test_engine
    if engine.dialect.name == "sqlite":
        # The fixture's database is in memory: every session shares one connection.
        engine = _create_engine(f"sqlite+aiosqlite:///{tmp_path / 'race.db'}")
    session = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with session() as db:
            batch = PrintBatch(name="Order", quantity=3, status="active")
            batch.plates = [PrintBatchPlate(plate_id=1, quantity_target=3)]
            db.add(batch)
            await db.flush()
            members = [PrintQueueItem(batch_id=batch.id, plate_id=1, position=p, status="pending") for p in (1, 2, 3)]
            outsider = PrintQueueItem(position=4, status="pending")
            db.add_all([*members, outsider])
            await db.commit()
        source_id, started_id, outsider_id = members[0].id, members[2].id, outsider.id

        async def duplicate():
            async with session() as db:
                source = await db.get_one(PrintQueueItem, source_id, options=[selectinload(PrintQueueItem.variants)])
                await db.get_one(PrintBatch, batch.id)  # the route has read it too, before the lock
                await duplicate_queue_item(db, source)
                await db.commit()

        async def start_member():
            async with session() as db:
                await db.execute(
                    update(PrintQueueItem)
                    .where(PrintQueueItem.id == started_id, PrintQueueItem.status == "pending")
                    .values(status="printing")
                )
                await db.commit()

        await asyncio.gather(duplicate(), duplicate(), start_member(), duplicate(), duplicate())

        async with session() as db:
            assert (await db.get_one(PrintBatch, batch.id)).quantity == 7
            assert await _targets(db, batch.id) == {1: 7}
            rows = (
                await db.execute(
                    select(PrintQueueItem.id, PrintQueueItem.position)
                    .where(PrintQueueItem.status == "pending")
                    .order_by(PrintQueueItem.position)
                )
            ).all()
            assert (await db.get_one(PrintQueueItem, started_id)).status == "printing"
        assert len(rows) == 7
        assert len({position for _, position in rows}) == 7
        assert rows[-1].id == outsider_id
    finally:
        if engine is not test_engine:
            await engine.dispose()


@pytest.mark.parametrize("status", ["printing", "completed", "cancelled"])
async def test_only_pending_items(async_client, db_session, printer, archives, status):
    item = await _add(async_client, printer, archives[0])
    row = await db_session.get(PrintQueueItem, item["id"])
    row.status = status
    await db_session.commit()

    response = await async_client.post(f"/api/v1/queue/{item['id']}/duplicate")

    assert response.status_code == 400


async def test_cancelled_batch_takes_no_copies(async_client, db_session, printer, archives):
    item = await _add(async_client, printer, archives[0], quantity=2)
    batch = await db_session.get(PrintBatch, item["batch_id"])
    batch.status = "cancelled"
    await db_session.commit()

    assert (await async_client.post(f"/api/v1/queue/{item['id']}/duplicate")).status_code == 400


async def test_unknown_item(async_client):
    assert (await async_client.post("/api/v1/queue/99999/duplicate")).status_code == 404
