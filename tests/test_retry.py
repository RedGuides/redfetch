"""HTTP retry policy and error classification."""

import httpx
import pytest

from redfetch import net


def _status(code):
    request = httpx.Request("GET", "https://example.com/api")
    return httpx.HTTPStatusError("", request=request, response=httpx.Response(code, request=request))


@pytest.mark.parametrize(
    "error, transient, trouble",
    [
        (httpx.ConnectError(""), True, "no_connection"),
        (httpx.ReadTimeout(""), True, "no_connection"),
        (httpx.RemoteProtocolError(""), True, "no_connection"),
        (httpx.UnsupportedProtocol(""), False, None),
        (httpx.LocalProtocolError(""), False, None),
        (_status(503), True, "server_error"),
        (_status(429), True, None),
        (_status(408), True, None),
        (_status(404), False, None),
        (_status(403), False, None),
        (ValueError(), False, None),
    ],
)
def test_errors_are_sorted_by_kind(error, transient, trouble):
    assert net.is_transient(error) is transient
    assert net.trouble(error) == trouble


async def _get_json(handler):
    requests = []

    def recording(request):
        requests.append(request)
        return handler(len(requests))

    async with httpx.AsyncClient(transport=httpx.MockTransport(recording)) as client:
        try:
            return await net.get_json(client, "https://example.com/api"), len(requests)
        except httpx.HTTPError as exc:
            return exc, len(requests)


async def test_get_json_retries_a_busy_server():
    answer, tries = await _get_json(lambda n: httpx.Response(503) if n == 1 else httpx.Response(200, json={"ok": True}))
    assert (answer, tries) == ({"ok": True}, 2)


async def test_get_json_gives_up_after_three_tries():
    answer, tries = await _get_json(lambda n: httpx.Response(503))
    assert isinstance(answer, httpx.HTTPStatusError) and tries == 3


async def test_get_json_does_not_retry_a_404():
    _, tries = await _get_json(lambda n: httpx.Response(404))
    assert tries == 1
