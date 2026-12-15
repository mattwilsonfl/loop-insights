from datetime import datetime


class InsightsError(Exception):
    """Base class for errors that map onto an HTTP problem response."""

    status = 500
    title = "Internal error"

    def __init__(self, detail: str, *, retry_after: int | None = None):
        super().__init__(detail)
        self.detail = detail
        self.retry_after = retry_after


class InvalidRequest(InsightsError):
    status = 400
    title = "Invalid request"


class RepoNotFound(InsightsError):
    status = 404
    title = "Repository not found"


class UpstreamRateLimited(InsightsError):
    status = 503
    title = "GitHub rate limit reached"

    @classmethod
    def until(cls, reset_at: datetime | None, now: datetime) -> "UpstreamRateLimited":
        wait = max(1, int((reset_at - now).total_seconds())) if reset_at else 60
        return cls(f"GitHub rate limit exhausted; retry in about {wait} seconds.", retry_after=wait)


class UpstreamError(InsightsError):
    status = 502
    title = "GitHub request failed"


class LlmUnavailable(InsightsError):
    status = 503
    title = "Narrative unavailable"


class LlmBudgetExhausted(InsightsError):
    status = 429
    title = "Daily LLM budget reached"


class LlmFailed(InsightsError):
    status = 502
    title = "Narrative generation failed"
