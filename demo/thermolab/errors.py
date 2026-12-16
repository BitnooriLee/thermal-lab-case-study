"""Typed errors: each has a code, a category and a recommended action for the operator."""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class Category(StrEnum):
    CONNECTION = "connection"
    SAFETY = "safety"
    MEASUREMENT = "measurement"
    ANALYSIS = "analysis"


class LabError(Exception):
    category: Category = Category.MEASUREMENT

    def __init__(self, code: str, message: str, action: str, **details: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.action = action
        self.details = details

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "category": str(self.category),
            "message": self.message,
            "action": self.action,
            "details": self.details,
        }


class ConnectionLost(LabError):
    category = Category.CONNECTION


class SafetyError(LabError):
    category = Category.SAFETY


class MeasurementError(LabError):
    category = Category.MEASUREMENT


class AnalysisError(LabError):
    category = Category.ANALYSIS


class RunCancelled(Exception):
    """Raised inside the worker when the stop flag is seen. Not an error."""
