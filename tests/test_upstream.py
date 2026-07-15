import asyncio
import httpx
import pytest
from pocket_reader.errors import UpstreamFailure
from pocket_reader.upstream import PocketTTSClient


def test_upstream_error_is_bounded_and_typed():
    async def scenario():
        async def handler(request):
            return httpx.Response(503, content=b"x" * 500)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            service = PocketTTSClient("http://tts.test/tts", client)
            with pytest.raises(UpstreamFailure) as caught:
                await service.synthesize("hello")
        assert caught.value.status_code == 503
        assert len(caught.value.detail) == 300
    asyncio.run(scenario())
