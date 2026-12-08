"""Custom domain exceptions for predictable error handling."""

from __future__ import annotations


class StudioError(Exception):
    """Base exception for all YouTube AI Studio errors."""


class ConfigurationError(StudioError):
    """Raised when application configuration is invalid."""


class ValidationError(StudioError):
    """Raised when user or service input fails validation."""


class WorkflowPolicyError(StudioError):
    """Raised when a workflow transition violates policy (e.g., FFmpeg blocked)."""


class DatabaseError(StudioError):
    """Raised when a SQLAlchemy / SQLite operation fails."""


class AIProviderError(StudioError):
    """Raised when an AI provider call fails or returns unusable output."""


class TTSProviderError(StudioError):
    """Raised when voiceover synthesis or subtitle generation fails."""


class MediaValidationError(StudioError):
    """Raised when asset licensing, resolution, audio, or duration checks fail."""


class YouTubeAuthError(StudioError):
    """Raised when YouTube OAuth 2.0 authentication or token refresh fails."""


class YouTubeAPIError(StudioError):
    """Raised when a YouTube Data or Analytics API request fails."""


class YouTubeQuotaError(YouTubeAPIError):
    """Raised when YouTube Data API quota or rate limits are exceeded."""
