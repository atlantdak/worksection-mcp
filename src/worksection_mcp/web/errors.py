"""Failures specific to the web sign-in mode."""

from __future__ import annotations

from worksection_mcp.errors import AuthenticationError, WorksectionError


class NotLoggedIn(AuthenticationError):
    """There is no usable web session."""


class RequestRejected(WorksectionError):
    """Worksection refused a request, or the connection broke while sending it."""


class ProtocolChanged(WorksectionError):
    """Worksection answered with something this client does not recognise."""


class NotSaved(WorksectionError):
    """The request was accepted, but reading the task again does not show the change."""
