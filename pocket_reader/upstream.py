from __future__ import annotations

import httpx

from .errors import UpstreamFailure, UpstreamUnavailable


class PocketTTSClient:
    def __init__(self, base_url: str, client: httpx.AsyncClient):
        self.base_url = base_url
        self.client = client

    def _payload(self, text: str, voice_url: str | None, voice_wav: bytes | None, voice_name: str):
        data = {"text": text}
        if voice_url:
            data["voice_url"] = voice_url
        files = {"voice_wav": (voice_name, voice_wav, "audio/wav")} if voice_wav else None
        return data, files

    async def synthesize(self, text: str, voice_url: str | None = None,
                         voice_wav: bytes | None = None, voice_name: str = "voice.wav") -> bytes:
        data, files = self._payload(text, voice_url, voice_wav, voice_name)
        try:
            response = await self.client.post(
                self.base_url, data=data, files=files,
                timeout=httpx.Timeout(connect=5.0, read=120.0, write=30.0, pool=5.0),
            )
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise UpstreamUnavailable(f"Could not reach pocket-tts at {self.base_url}") from exc
        except httpx.TimeoutException as exc:
            raise UpstreamUnavailable("pocket-tts timed out") from exc
        except httpx.HTTPError as exc:
            raise UpstreamUnavailable(f"pocket-tts request failed: {exc}") from exc

        if response.status_code >= 400:
            detail = response.content[:300].decode(errors="replace")
            raise UpstreamFailure(response.status_code, detail)
        return response.content

    async def stream(self, text: str, voice_url: str | None = None,
                     voice_wav: bytes | None = None, voice_name: str = "voice.wav"):
        data, files = self._payload(text, voice_url, voice_wav, voice_name)
        request = self.client.build_request("POST", self.base_url, data=data, files=files)
        try:
            response = await self.client.send(request, stream=True)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise UpstreamUnavailable(f"Could not reach pocket-tts at {self.base_url}") from exc
        if response.status_code >= 400:
            body = await response.aread()
            await response.aclose()
            raise UpstreamFailure(response.status_code, body[:300].decode(errors="replace"))
        return response
