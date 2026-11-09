class ScreenReaderError(Exception):
    """Base class for errors safe to turn into client-facing messages."""


class ValidationError(ScreenReaderError):
    pass


class ModelUnavailable(ScreenReaderError):
    pass


class SynthesisFailed(ScreenReaderError):
    pass

