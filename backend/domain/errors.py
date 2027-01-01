from __future__ import annotations


class DomainError(Exception):
    """Base error for the domain layer."""


class LLMError(DomainError):
    """Model call failed (timeout, network, billing, bad response)."""


class ToolDenied(DomainError):
    """Tool call rejected by policy (forbidden command or path outside workspace)."""


class ToolFailed(DomainError):
    """Tool ran but failed."""


class ApprovalRequired(DomainError):
    """Tool call needs explicit user confirmation before it may run."""

    def __init__(self, tool_name: str, arguments: dict, reason: str) -> None:
        super().__init__(reason)
        self.tool_name = tool_name
        self.arguments = arguments
        self.reason = reason


class NotFound(DomainError):
    """Requested entity does not exist."""
