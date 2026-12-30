"""Connects the features to NVDA: jobs, history, speech and windows."""

from __future__ import annotations

from collections.abc import Callable
import time
from typing import Any

import gui
import tones
import ui
import wx

from . import settings
from .core.audit import AuditLog
from .core.elevation import ElevationDeclined
from .core.log import log
from .core.progress import Feedback, Progress, ProgressTracker
from .core.result import BusyError, OperationCancelled, Outcome, Status, WinMateError
from .core.security import data_dir
from .core.tasks import Job, TaskRunner
from .features.winget import WinGet
from .i18n import _


def installed_version() -> str:
	"""Return the version of WinMate that is running."""
	import addonHandler

	return str(addonHandler.getCodeAddon().manifest["version"])


def describe_error(error: BaseException) -> tuple[str, str]:
	"""Turn an exception into a message and details. Unexpected ones go to the NVDA log."""
	if isinstance(error, OperationCancelled):
		return _("Cancelled."), ""
	if isinstance(error, WinMateError):
		return error.message, error.details
	log.error("WinMate: unexpected error", exc_info=(type(error), error, error.__traceback__))
	return _("Unexpected error. The details are in the NVDA log."), f"{type(error).__name__}: {error}"


class App:
	"""Lives as long as the add-on is loaded."""

	def __init__(self) -> None:
		settings.register()
		self.tracker = ProgressTracker()
		self.tasks = TaskRunner(wx.CallAfter, self.tracker)
		self.audit = AuditLog(data_dir() / "logs", enabled=lambda: settings.load().enableAuditLog)
		self._windows: dict[str, wx.Dialog] = {}

	# Windows

	def show(self, key: str, factory: Callable[[wx.Window], wx.Dialog]) -> None:
		"""Open a window or bring the existing one to the front."""
		window = self._windows.get(key)
		if window:
			if window.IsIconized():
				window.Restore()
			window.Raise()
			return
		gui.mainFrame.prePopup()
		try:
			window = factory(gui.mainFrame)
			self._windows[key] = window
			window.Bind(wx.EVT_WINDOW_DESTROY, lambda event: self._forget(key, window, event))
			window.Show()
			window.Raise()
		finally:
			gui.mainFrame.postPopup()

	def _forget(self, key: str, window: wx.Dialog, event: wx.WindowDestroyEvent) -> None:
		if event.GetEventObject() is window and self._windows.get(key) is window:
			del self._windows[key]
		event.Skip()

	def close(self) -> None:
		"""Cancel jobs and destroy windows when NVDA exits or reloads add-ons."""
		self.tasks.shutdown()
		for window in list(self._windows.values()):
			if window:
				window.Destroy()
		self._windows.clear()

	# Operations

	def winget(self) -> WinGet:
		current = settings.load()
		return WinGet(
			list_timeout=current.searchTimeoutSec,
			install_timeout=current.installTimeoutSec,
			locale=settings.installer_locale(current),
		)

	def change(self, module: str, action: str, target: str, work: Callable[[Job], Outcome]) -> Callable[[Job], Outcome]:
		"""Wrap an operation that changes the system: it always ends with an outcome and a record."""

		def run(job: Job) -> Outcome:
			started = time.monotonic()
			try:
				outcome = work(job)
			except OperationCancelled:
				outcome = Outcome(Status.CANCELLED, _("{name}: cancelled.").format(name=target))
			except ElevationDeclined as exc:
				outcome = Outcome(Status.CANCELLED, exc.message)
			except Exception as exc:
				message, details = describe_error(exc)
				outcome = Outcome(Status.FAILED, message, details)
			if not outcome.duration:
				outcome = Outcome(**{**outcome.__dict__, "duration": time.monotonic() - started})
			self.audit.record(module, action, target, outcome)
			return outcome

		return run

	def feedback(self) -> Feedback:
		current = settings.load()
		return Feedback(
			current.progressMode,
			current.beepVolume,
			current.pulseIntervalSec,
			beep=lambda hz, length, volume: tones.beep(hz, length, left=volume, right=volume),
			speak=ui.message,
		)

	def announce(self, text: str) -> None:
		"""Speak about the start of an operation unless the user has switched this off."""
		if settings.load().announceProgress:
			ui.message(text)

	def run_in_background(
		self,
		work: Callable[[Job], Outcome],
		*,
		start: str,
		done: Callable[[Outcome], None] | None = None,
		delay: int = 0,
	) -> None:
		"""Run a command that has no window of its own."""
		feedback = self.feedback()
		timer = wx.Timer(gui.mainFrame)
		handler = lambda _event: feedback.tick()  # noqa: E731
		gui.mainFrame.Bind(wx.EVT_TIMER, handler, timer)

		def on_progress(progress: Progress) -> None:
			if progress.announce:
				ui.message(progress.message)
			feedback.handle(progress)

		def finish(result: Any, error: BaseException | None) -> None:
			timer.Stop()
			gui.mainFrame.Unbind(wx.EVT_TIMER, timer, handler=handler)
			outcome = result if error is None else Outcome(Status.FAILED, describe_error(error)[0])
			if not outcome.cancelled:
				feedback.finish(outcome.ok)
			(done or (lambda item: ui.message(item.summary)))(outcome)

		def deliver(result: Any, error: BaseException | None) -> None:
			wx.CallLater(max(1, delay), finish, result, error)

		try:
			self.tasks.start(work, deliver, exclusive=True, window=gui.mainFrame.GetHandle(), on_progress=on_progress)
		except BusyError as exc:
			ui.message(exc.message)
			return
		timer.Start(1000)
		self.announce(start)

	def speak_status(self) -> None:
		ui.message(self.tracker.spoken())
