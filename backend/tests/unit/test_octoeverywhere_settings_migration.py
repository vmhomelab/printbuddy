"""Printbuddy's OctoEverywhere sensitivity carries over to upstream's confidence.

Printbuddy's own Gadget integration (PB-35) stored ``octoeverywhere_sensitivity``
(low / medium / high = Gadget confidence levels 4 / 3 / 2). Upstream's
integration, which replaced it, reads ``octoeverywhere_confidence`` by level
name (lowest .. highest = 1 .. 5), so the same level must come out.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.core.database import _migrate_octoeverywhere_sensitivity_to_confidence


async def _settings_after(rows: dict[str, str]) -> dict[str, str]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text('CREATE TABLE settings (id INTEGER PRIMARY KEY, "key" VARCHAR(100) UNIQUE, value TEXT)')
            )
            for key, value in rows.items():
                await conn.execute(text('INSERT INTO settings ("key", value) VALUES (:k, :v)'), {"k": key, "v": value})
            await _migrate_octoeverywhere_sensitivity_to_confidence(conn)
            # A second start changes nothing.
            await _migrate_octoeverywhere_sensitivity_to_confidence(conn)
            result = await conn.execute(text('SELECT "key", value FROM settings'))
            return {r[0]: r[1] for r in result.all()}
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sensitivity", "confidence"),
    [("low", "high"), ("medium", "medium"), ("high", "low"), ("bogus", "medium")],
)
async def test_sensitivity_maps_to_the_same_gadget_level(sensitivity, confidence):
    settings = await _settings_after({"octoeverywhere_sensitivity": sensitivity})

    assert settings["octoeverywhere_confidence"] == confidence


@pytest.mark.asyncio
async def test_existing_confidence_is_left_alone():
    settings = await _settings_after({"octoeverywhere_sensitivity": "high", "octoeverywhere_confidence": "highest"})

    assert settings["octoeverywhere_confidence"] == "highest"


@pytest.mark.asyncio
async def test_nothing_is_written_without_a_sensitivity():
    settings = await _settings_after({})

    assert "octoeverywhere_confidence" not in settings


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stored", "fixed"),
    [("0", "20"), ("120", "30"), ("3", "5"), ("15", "15"), ("auto", "20")],
)
async def test_poll_interval_fits_upstreams_range(stored, fixed):
    """Printbuddy stored 0 for "follow Gadget" and allowed up to 120 s; upstream's
    settings schema takes 5-30 s and failed the whole settings response otherwise."""
    settings = await _settings_after({"octoeverywhere_poll_interval": stored})

    assert settings["octoeverywhere_poll_interval"] == fixed


@pytest.mark.asyncio
async def test_encrypted_api_key_is_stored_decrypted(monkeypatch):
    from backend.app.core import encryption

    monkeypatch.setattr(encryption, "mfa_decrypt", lambda value: "plain-key" if value == "fernet:abc" else value)

    settings = await _settings_after({"octoeverywhere_api_key": "fernet:abc"})

    assert settings["octoeverywhere_api_key"] == "plain-key"


@pytest.mark.asyncio
async def test_undecryptable_api_key_is_emptied(monkeypatch):
    from backend.app.core import encryption

    def _fail(value):
        raise RuntimeError("no key")

    monkeypatch.setattr(encryption, "mfa_decrypt", _fail)

    settings = await _settings_after({"octoeverywhere_api_key": "fernet:abc"})

    assert settings["octoeverywhere_api_key"] == ""


@pytest.mark.asyncio
async def test_a_plain_api_key_is_left_alone():
    settings = await _settings_after({"octoeverywhere_api_key": "oe_plain"})

    assert settings["octoeverywhere_api_key"] == "oe_plain"
