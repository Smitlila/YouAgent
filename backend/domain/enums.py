"""Domain enumerations. Stored as text with CHECK constraints (easy to migrate)."""

from __future__ import annotations

from enum import StrEnum


class UserRole(StrEnum):
    OWNER = "owner"


class ConnectionStatus(StrEnum):
    NOT_CONNECTED = "not_connected"
    CONNECTED = "connected"
    ERROR = "error"
    REVOKED = "revoked"


class RunStatus(StrEnum):
    """Workflow states from spec §05 (transitions are enforced in M2a)."""

    QUEUED = "queued"
    RESEARCHING = "researching"
    SCRIPTING = "scripting"
    STORYBOARDING = "storyboarding"
    AWAITING_SPEND_APPROVAL = "awaiting_spend_approval"
    GENERATING = "generating"
    RENDERING = "rendering"
    QUALITY_REVIEW = "quality_review"
    AWAITING_PUBLISH_APPROVAL = "awaiting_publish_approval"
    APPROVED = "approved"
    SCHEDULED = "scheduled"
    UPLOADING = "uploading"
    PUBLISHED = "published"
    FAILED = "failed"
    CANCELED = "canceled"
    BLOCKED = "blocked"
    UPLOAD_UNKNOWN = "upload_unknown"


class WorkflowStep(StrEnum):
    """Graph nodes. Each execution is recorded as a `step_attempts` row."""

    RESEARCH = "research"
    SCRIPT = "script"
    STORYBOARD = "storyboard"
    SPEND_GATE = "spend_gate"
    NARRATE = "narrate"
    ALIGN = "align"
    RETIME = "retime"
    VISUALS = "visuals"
    RENDER = "render"
    QA = "qa"


class SpendDecision(StrEnum):
    APPROVED = "approved"
    REJECTED = "rejected"


class RunStopReason(StrEnum):
    """`workflow_runs.error_code` values when a run is `blocked`, `failed` or `canceled`."""

    # blocked: the owner must act (or a later phase must exist) before the run can go on
    BUDGET_EXCEEDED = "budget_exceeded"
    PRICING_UNKNOWN = "pricing_unknown"
    PROVIDER_DISABLED = "provider_disabled"
    AMBIGUOUS_PAID_OUTCOME = "ambiguous_paid_outcome"
    QA_FAILED = "qa_failed"
    # Historical (M2a): runs that finished generating before rendering existed. `/retry`
    # moves them on to rendering.
    STAGE_UNAVAILABLE = "stage_unavailable"
    # failed: an error occurred; `/retry` resumes from the last checkpoint
    PROVIDER_ERROR = "provider_error"
    LLM_OUTPUT_INVALID = "llm_output_invalid"
    VALIDATION_ERROR = "validation_error"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    TOO_MANY_ATTEMPTS = "too_many_attempts"
    RENDER_ERROR = "render_error"
    INTERNAL_ERROR = "internal_error"
    # canceled
    SPEND_REJECTED = "spend_rejected"
    OWNER_CANCELED = "owner_canceled"


class StepStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"


class TopicStatus(StrEnum):
    SUGGESTED = "suggested"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    USED = "used"


class TopicOrigin(StrEnum):
    STRATEGY = "strategy"
    OWNER = "owner"


class ClaimStatus(StrEnum):
    SUPPORTED = "supported"
    UNSUPPORTED = "unsupported"
    REJECTED = "rejected"


class ContentAuthor(StrEnum):
    AGENT = "agent"
    OWNER = "owner"


class SceneAssetType(StrEnum):
    ANIMATED_STILL = "animated_still"
    GENERATED_VIDEO = "generated_video"
    MOTION_GRAPHIC = "motion_graphic"


class AssetKind(StrEnum):
    IMAGE = "image"
    VIDEO = "video"
    NARRATION = "narration"
    MUSIC = "music"
    SFX = "sfx"
    CAPTIONS = "captions"
    ALIGNMENT = "alignment"
    OTHER = "other"


class ProviderTier(StrEnum):
    MOCK = "mock"
    LOCAL = "local"
    PAID = "paid"


class AssetStatus(StrEnum):
    PENDING = "pending"
    READY = "ready"
    FAILED = "failed"
    DISCARDED = "discarded"


class RenderKind(StrEnum):
    PREVIEW = "preview"
    FINAL = "final"


class RenderStatus(StrEnum):
    PENDING = "pending"
    READY = "ready"
    FAILED = "failed"


class QAVerdict(StrEnum):
    # "pass" is a verdict, not a password.
    PASS = "pass"  # noqa: S105  # nosec B105
    WARN = "warn"
    FAIL = "fail"


class CheckStatus(StrEnum):
    # "pass" is a check outcome, not a password.
    PASS = "pass"  # noqa: S105  # nosec B105
    WARN = "warn"
    FAIL = "fail"
    INFO = "info"


class ApprovalStatus(StrEnum):
    ACTIVE = "active"
    INVALIDATED = "invalidated"


class PrivacyStatus(StrEnum):
    PRIVATE = "private"
    UNLISTED = "unlisted"
    PUBLIC = "public"


class PublishStatus(StrEnum):
    PENDING = "pending"
    SCHEDULED = "scheduled"
    UPLOADING = "uploading"
    PUBLISHED = "published"
    UPLOAD_UNKNOWN = "upload_unknown"
    FAILED = "failed"
    CANCELED = "canceled"


class AnalyticsWindow(StrEnum):
    H24 = "24h"
    H72 = "72h"
    D7 = "7d"


class DataSource(StrEnum):
    REAL = "real"
    FIXTURE = "fixture"
    MOCK = "mock"


class MemoryKind(StrEnum):
    PREFERENCE_HINT = "preference_hint"
    STYLE_EXAMPLE = "style_example"
    REJECTED_IDEA = "rejected_idea"
    PERFORMANCE_SUMMARY = "performance_summary"


class ExperimentStatus(StrEnum):
    DRAFT = "draft"
    RUNNING = "running"
    COMPLETED = "completed"
    ABANDONED = "abandoned"


class ProposalStatus(StrEnum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class BudgetScope(StrEnum):
    MONTHLY = "monthly"
    DAILY = "daily"
    BRIEF = "brief"
    RUN = "run"


class ReservationStatus(StrEnum):
    RESERVED = "reserved"
    COMMITTED = "committed"
    RELEASED = "released"
    UNKNOWN = "unknown"


class LedgerKind(StrEnum):
    RESERVE = "reserve"
    COMMIT = "commit"
    RELEASE = "release"
    ADJUST = "adjust"


class OutboxStatus(StrEnum):
    PENDING = "pending"
    DISPATCHED = "dispatched"
    FAILED = "failed"


class ActorType(StrEnum):
    USER = "user"
    SYSTEM = "system"
