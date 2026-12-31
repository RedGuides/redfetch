"""HTTP-level behavior of download_file_async: retry policy and the real streaming path."""

import os

import httpx
import pytest

from redfetch import download


def _run_download(handler, dest, **client_kwargs):
    """Drive download_file_async through a MockTransport, capturing every request."""
    requests: list[httpx.Request] = []

    def recording(request):
        requests.append(request)
        return handler(request)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(recording), **client_kwargs) as client:
            return await download.download_file_async(client, "https://host.example.test/file.bin", str(dest))

    return go, requests


async def test_permanent_403_is_not_retried(tmp_path):
    """A retried 4xx re-sends a byte-identical request, so it can only fail the same way."""
    go, requests = _run_download(
        lambda r: httpx.Response(403, headers={"cf-mitigated": "challenge"}),
        tmp_path / "p.zip",
    )
    with pytest.raises(httpx.HTTPStatusError) as excinfo:
        await go()
    assert len(requests) == 1
    # the signal the patcher bootstrap's error message reads
    assert excinfo.value.response.status_code == 403
    assert excinfo.value.response.headers.get("cf-mitigated") == "challenge"


@pytest.mark.parametrize("code", [503, 429])
async def test_transient_statuses_still_retry(tmp_path, code):
    go, requests = _run_download(lambda r: httpx.Response(code), tmp_path / "s.bin")
    with pytest.raises(httpx.HTTPStatusError):
        await go()
    assert len(requests) == 5


@pytest.mark.parametrize("error", [httpx.ReadError, httpx.RemoteProtocolError])
async def test_download_cut_off_midway_is_retried(tmp_path, error):
    class CutOff(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"half"
            raise error("connection closed")

    def handler(request):
        if len(requests) == 1:
            return httpx.Response(200, stream=CutOff())
        return httpx.Response(200, content=b"whole file")

    dest = tmp_path / "c.bin"
    dest.write_bytes(b"old file")
    go, requests = _run_download(handler, dest)
    assert await go() is True
    assert dest.read_bytes() == b"whole file"
    assert len(requests) == 2
    assert os.listdir(tmp_path) == ["c.bin"]


def _run_install(error, folder):
    """Raise the given HTTP error on every download attempt."""
    requests: list[httpx.Request] = []

    def failing(request):
        requests.append(request)
        raise error("")

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(failing)) as client:
            return await download.download_install_target_async(
                client=client,
                resource_id="1",
                download_url="https://host.example.test/file.bin",
                filename="file.bin",
                file_hash=None,
                folder_path=str(folder),
            )

    return go, requests


async def test_connection_error_is_raised_after_five_tries(tmp_path):
    go, requests = _run_install(httpx.ConnectError, tmp_path)
    with pytest.raises(httpx.ConnectError):
        await go()
    assert len(requests) == 5


async def test_bad_url_fails_one_download_without_retrying(tmp_path):
    go, requests = _run_install(httpx.UnsupportedProtocol, tmp_path)
    assert await go() is False
    assert len(requests) == 1


async def test_download_streams_and_swaps_through_a_real_transport(tmp_path):
    payload = b"\x00\x01" * 550
    dest = tmp_path / "sub" / "x.bin"
    go, requests = _run_download(lambda r: httpx.Response(200, content=payload), dest)
    assert await go() is True
    assert dest.read_bytes() == payload
    assert len(requests) == 1


async def test_redirects_follow_regardless_of_client_flag(tmp_path):
    """Per-request follow_redirects=True wins over the client's own setting."""

    def handler(request):
        if request.url.path == "/file.bin":
            return httpx.Response(302, headers={"location": "https://cdn.example.test/real.bin"})
        return httpx.Response(200, content=b"cdn-bytes")

    dest = tmp_path / "r.bin"
    go, requests = _run_download(handler, dest, follow_redirects=False)
    assert await go() is True
    assert dest.read_bytes() == b"cdn-bytes"
    assert len(requests) == 2
