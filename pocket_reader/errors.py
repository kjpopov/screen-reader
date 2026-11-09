class PocketReaderError(Exception):
    """Base class for errors safe to turn into client-facing messages."""


class ValidationError(PocketReaderError):
    pass


class ModelUnavailable(PocketReaderError):
    pass


class SynthesisFailed(PocketReaderError):
    pass

