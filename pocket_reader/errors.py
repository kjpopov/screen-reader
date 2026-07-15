class PocketReaderError(Exception):
    """Base class for errors safe to turn into client-facing messages."""


class ValidationError(PocketReaderError):
    pass


class UpstreamUnavailable(PocketReaderError):
    pass


class UpstreamFailure(PocketReaderError):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(f"pocket-tts returned {status_code}: {detail}")


class InvalidWav(PocketReaderError):
    pass


class ClientDisconnected(PocketReaderError):
    pass
