"""Non-2xx responses must fail delivery without following redirects (#210)."""

from unittest.mock import AsyncMock, patch

import httpx
import pytest

from chatflow_agent.channels.whatsapp import WhatsAppChannel

PHONE = "15555550123"  # Synthetic test number.


@pytest.fixture
def channel() -> WhatsAppChannel:
    return WhatsAppChannel(
        verify_token="test_verify",
        access_token="test_access",
        phone_number_id="test_id",
        verify_signature=False,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [100, 199, 300, 301, 302, 307, 308, 399])
async def test_non_2xx_is_not_success(
    channel: WhatsAppChannel,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    status: int,
) -> None:
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            status,
            headers={"Location": f"https://redirect.invalid/{PHONE}?token=test_access"},
            json={"error": {"code": 131047, "message": f"test_access {PHONE}"}},
        )

    real_client = httpx.AsyncClient
    # Exercise the request-level override even if a client enables redirects.
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda: real_client(transport=httpx.MockTransport(respond), follow_redirects=True),
    )
    hook = AsyncMock()
    channel.on_24h_window_expired = hook
    with patch("asyncio.sleep", new_callable=AsyncMock) as sleep:
        with caplog.at_level("ERROR", logger="chatflow_agent.whatsapp"):
            result = await channel._send_single_outbound_whatsapp(PHONE, "hello")

    assert result is False
    assert len(requests) == 1
    assert requests[0].method == "POST"
    assert requests[0].url.host == "graph.facebook.com"
    sleep.assert_not_awaited()
    hook.assert_not_called()
    assert str(status) in caplog.text
    assert "1555***123" in caplog.text
    assert PHONE not in caplog.text
    assert "test_access" not in caplog.text
    assert "redirect.invalid" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 201, 204, 299])
async def test_2xx_remains_success(channel: WhatsAppChannel, status: int) -> None:
    client = AsyncMock()
    client.post.return_value = httpx.Response(status)
    with patch("httpx.AsyncClient") as client_cls:
        client_cls.return_value.__aenter__.return_value = client
        result = await channel._send_single_outbound_whatsapp(PHONE, "hello")

    assert result is True
    client.post.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [301, 302, 307, 308])
@pytest.mark.parametrize("successful_chunks", [0, 1])
async def test_redirect_stops_remaining_chunks(
    channel: WhatsAppChannel, status: int, successful_chunks: int
) -> None:
    responses = [httpx.Response(200) for _ in range(successful_chunks)]
    responses.append(httpx.Response(status, headers={"Location": "https://redirect.invalid"}))
    client = AsyncMock()
    client.post.side_effect = responses
    with patch("httpx.AsyncClient") as client_cls:
        client_cls.return_value.__aenter__.return_value = client
        await channel._send_outbound_whatsapp(PHONE, "A" * (4096 * 3))

    assert client.post.await_count == successful_chunks + 1
