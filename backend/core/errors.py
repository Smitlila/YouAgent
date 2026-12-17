"""Domain errors with stable error codes, mapped to HTTP by the API layer."""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class ErrorCode(StrEnum):
    VALIDATION_ERROR = "validation_error"
    UNAUTHENTICATED = "unauthenticated"
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"
    STALE_REVISION = "stale_revision"
    INVALID_TRANSITION = "invalid_transition"
    BUDGET_EXCEEDED = "budget_exceeded"
    PRICING_UNKNOWN = "pricing_unknown"
    PROVIDER_DISABLED = "provider_disabled"
    APPROVAL_REQUIRED = "approval_required"
    RATE_LIMITED = "rate_limited"
    METHOD_NOT_ALLOWED = "method_not_allowed"
    PAYLOAD_TOO_LARGE = "payload_too_large"
    PRECONDITION_REQUIRED = "precondition_required"
    SERVICE_UNAVAILABLE = "service_unavailable"
    INTERNAL_ERROR = "internal_error"


HTTP_STATUS: dict[ErrorCode, int] = {
    ErrorCode.VALIDATION_ERROR: 422,
    ErrorCode.UNAUTHENTICATED: 401,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.CONFLICT: 409,
    ErrorCode.STALE_REVISION: 409,
    ErrorCode.INVALID_TRANSITION: 409,
    ErrorCode.BUDGET_EXCEEDED: 402,
    ErrorCode.PRICING_UNKNOWN: 409,
    ErrorCode.PROVIDER_DISABLED: 409,
    ErrorCode.APPROVAL_REQUIRED: 409,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.METHOD_NOT_ALLOWED: 405,
    ErrorCode.PAYLOAD_TOO_LARGE: 413,
    ErrorCode.PRECONDITION_REQUIRED: 428,
    ErrorCode.SERVICE_UNAVAILABLE: 503,
    ErrorCode.INTERNAL_ERROR: 500,
}


class YouAgentError(Exception):
    """Base class for expected, user-facing errors."""

    code: ErrorCode = ErrorCode.INTERNAL_ERROR

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}

    @property
    def http_status(self) -> int:
        return HTTP_STATUS[self.code]


class ValidationFailedError(YouAgentError):
    code = ErrorCode.VALIDATION_ERROR


class UnauthenticatedError(YouAgentError):
    code = ErrorCode.UNAUTHENTICATED


class ForbiddenError(YouAgentError):
    code = ErrorCode.FORBIDDEN


class NotFoundError(YouAgentError):
    code = ErrorCode.NOT_FOUND


class ConflictError(YouAgentError):
    code = ErrorCode.CONFLICT


class RateLimitedError(YouAgentError):
    code = ErrorCode.RATE_LIMITED

    def __init__(self, message: str, *, retry_after_s: int) -> None:
        super().__init__(message, details={"retry_after_s": retry_after_s})
        self.retry_after_s = retry_after_s


class ServiceUnavailableError(YouAgentError):
    code = ErrorCode.SERVICE_UNAVAILABLE


class InvalidTransitionError(YouAgentError):
    code = ErrorCode.INVALID_TRANSITION


class BudgetExceededError(YouAgentError):
    code = ErrorCode.BUDGET_EXCEEDED


class PricingUnknownError(YouAgentError):
    code = ErrorCode.PRICING_UNKNOWN


class ProviderDisabledError(YouAgentError):
    code = ErrorCode.PROVIDER_DISABLED


class StaleRevisionError(YouAgentError):
    """The client edited a revision that is no longer current (If-Match mismatch)."""

    code = ErrorCode.STALE_REVISION


class PreconditionRequiredError(YouAgentError):
    """A conditional request (If-Match) is required for this edit."""

    code = ErrorCode.PRECONDITION_REQUIRED


class ApprovalRequiredError(YouAgentError):
    """The action needs a current, active approval bound to the exact render and metadata."""

    code = ErrorCode.APPROVAL_REQUIRED
