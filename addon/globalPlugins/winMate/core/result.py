"""Result and error types shared by all operations."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Status(Enum):
	"""Final state of an operation that changes the system."""

	OK = "success"
	FAILED = "error"
	CANCELLED = "cancelled"
	SKIPPED = "skipped"


@dataclass(frozen=True)
class Outcome:
	"""What an operation did, in words that can be spoken and in full detail."""

	status: Status
	summary: str
	details: str = ""
	code: int | None = None
	reboot_required: bool = False
	duration: float = 0.0

	@property
	def ok(self) -> bool:
		return self.status is Status.OK

	@property
	def cancelled(self) -> bool:
		return self.status is Status.CANCELLED

	@property
	def report(self) -> str:
		"""Text for a report window: the summary first, then the details."""
		if not self.details or self.details == self.summary:
			return self.summary
		return f"{self.summary}\n\n{self.details}"


class WinMateError(Exception):
	"""An expected failure whose message is ready to be shown to the user."""

	def __init__(self, message: str, details: str = "") -> None:
		super().__init__(message)
		self.message = message
		self.details = details


class SecurityError(WinMateError):
	"""Input or state that WinMate refuses to act on."""


class OperationCancelled(Exception):
	"""The user cancelled the running operation."""


class BusyError(WinMateError):
	"""Another operation that changes the system is still running."""
