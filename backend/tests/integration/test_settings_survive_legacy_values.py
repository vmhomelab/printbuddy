"""A stored setting the schema no longer accepts must not take Settings down.

Printbuddy's own OctoEverywhere integration stored a poll interval of 0
("follow Gadget's recommendation"); upstream's settings schema takes 5-30 s.
One such row made GET /settings/ and /settings/ui-flags answer 500, so the
Settings page did not load at all.
"""

import pytest
from httpx import AsyncClient

from backend.app.models.settings import Settings


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize("path", ["/api/v1/settings/", "/api/v1/settings/ui-flags"])
async def test_an_out_of_range_value_falls_back_to_the_default(async_client: AsyncClient, db_session, path):
    db_session.add(Settings(key="octoeverywhere_poll_interval", value="0"))
    await db_session.commit()

    response = await async_client.get(path)

    assert response.status_code == 200, response.text
    if path.endswith("/settings/"):
        assert response.json()["octoeverywhere_poll_interval"] == 20
