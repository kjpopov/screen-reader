class ScreenReaderError(Exception):
    """Base class for errors whose message is safe to show to clients.

    Messages must be fixed public strings; put implementation details in logs.
    """


class ValidationError(ScreenReaderError):
    pass


class ModelUnavailable(ScreenReaderError):
    pass


class SynthesisFailed(ScreenReaderError):
    pass


class Overloaded(ScreenReaderError):
    pass


class AlignmentFailed(ScreenReaderError):
    pass
