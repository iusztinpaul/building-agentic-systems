class ModelError(Exception):
    """Base exception for model-related errors."""


class ExtractionError(ModelError):
    """Raised when an LLM or embedding call fails.

    Branch on ``status_code``, the HTTP status, and never on the message. The
    message can contain the raw response of the server.
    """

    def __init__(self, *args: object, status_code: int | None = None) -> None:
        super().__init__(*args)
        self.status_code = status_code


class PipelineValidationError(ModelError):
    """Raised when an LLM-generated pipeline fails safety validation."""
