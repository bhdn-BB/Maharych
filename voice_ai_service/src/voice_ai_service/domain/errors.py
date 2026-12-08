"""Domain and application errors shared across layers.

Transports (HTTP routers, gRPC servicer, broker consumers) map these to their own status codes;
infrastructure adapters translate provider/driver exceptions into them.
"""


class InvalidInterviewID(ValueError):
    pass


class ReportNotFound(LookupError):
    pass


class ResumeTooLarge(ValueError):
    pass


class SilentAudioError(ValueError):
    """The recording decodes but contains (almost) no speech, e.g. a muted or wrong microphone.
    Providers tend to invent an answer for such audio, so it must never reach them."""


class QuestionBankUnavailable(ValueError):
    """The bank cannot provide all topics for the requested interview."""


class ConversationAlreadyExists(Exception):
    """A unique conversation (interview ID) was inserted concurrently by another request."""


class LLMProviderError(RuntimeError):
    """LLM provider call failed; ``retryable`` is True for outages, rate limits and timeouts."""

    def __init__(self, message: str, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable
