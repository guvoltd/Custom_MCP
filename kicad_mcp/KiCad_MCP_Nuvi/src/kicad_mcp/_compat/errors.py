"""Structured errors with actionable remedies for importer and reverse-engineering tools."""

from __future__ import annotations


class KicadMcpError(Exception):
    """Base error whose ``remedy`` guides the caller on what to do next."""

    remedy: str = ""

    def __init__(self, message: str, remedy: str = "") -> None:
        super().__init__(message)
        self.message = message
        if remedy:
            self.remedy = remedy

    def as_dict(self) -> dict:
        out = {"error": type(self).__name__, "message": self.message}
        if self.remedy:
            out["remedy"] = self.remedy
        return out


class ToolInputError(KicadMcpError):
    """Caller passed invalid input; ``remedy`` explains how to fix it."""


class CliError(KicadMcpError):
    """``kicad-cli`` invocation failed or produced unusable output."""

    remedy = "Check the KiCad file path, kicad-cli availability, and that the file is not locked."
