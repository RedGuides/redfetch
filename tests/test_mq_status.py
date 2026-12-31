"""On patch days, ready.json is edited by hand. Only "yes" means ready."""

from types import SimpleNamespace

import httpx
import pytest

from redfetch import net


async def _mq_down(answer):
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: answer)) as client:
        return await net._is_mq_down_async(client)


@pytest.mark.parametrize(
    "status, down",
    [
        ({"Live": "yes"}, False),
        ({"live": "yes"}, False),
        ({"Live": "no"}, True),
        ({"Live": "wait"}, True),  # ready for donors only
        ({"Test": "yes"}, True),  # Live is missing
        ({}, True),
    ],
)
async def test_only_yes_is_up(monkeypatch, status, down):
    monkeypatch.setattr(net.config, "settings", SimpleNamespace(ENV="LIVE"))
    assert await _mq_down(httpx.Response(200, json={"Status": status})) is down


async def test_invalid_json_counts_as_down(monkeypatch):
    monkeypatch.setattr(net.config, "settings", SimpleNamespace(ENV="LIVE"))
    assert await _mq_down(httpx.Response(200, text='{"Status": {"Live": "yes",}}')) is True


async def test_mq_status_raises_on_503():
    with pytest.raises(httpx.HTTPStatusError):
        await _mq_down(httpx.Response(503))
