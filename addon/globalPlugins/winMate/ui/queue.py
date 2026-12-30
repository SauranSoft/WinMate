"""Shared logic for installing or updating several programs one after another."""

from __future__ import annotations

from collections.abc import Callable, Sequence

import wx

from ..app import App
from ..core.result import Outcome, Status
from ..core.tasks import Job
from ..features.winget import Package
from ..i18n import _
from .base import CheckListDialog


class QueueDialog(CheckListDialog):
	"""A check list whose items are processed in turn. One item can be skipped."""

	def add_skip_button(self) -> None:
		"""Create the button that works only while the queue is running."""
		self.skip_button = wx.Button(self, label=_("Skip this program"))
		self.skip_button.Bind(wx.EVT_BUTTON, lambda _event: self._skip())
		self.helper.addItem(self.skip_button)
		self.skip_button.Disable()

	def _skip(self) -> None:
		if self._job is not None:
			self._job.skip()
			self.say(_("Skipping..."))

	def run_queue(
		self,
		message: str,
		action: str,
		packages: Sequence[Package],
		work: Callable[[Package, Job], Outcome],
		done: Callable[[], None],
	) -> None:
		app: App = self.app

		def run(job: Job) -> list[Outcome]:
			outcomes = []
			for index, package in enumerate(packages, 1):
				if job.cancelled:
					break
				job.begin_item(index, len(packages))
				step = app.change("winget", action, package.id, lambda job, item=package: work(item, job))
				outcomes.append(step(job))
			return outcomes

		def finished(outcomes: list[Outcome]) -> None:
			self.skip_button.Disable()
			counts = {status: sum(item.status is status for item in outcomes) for status in Status}
			text = _("Done: {ok} of {total}.").format(ok=counts[Status.OK], total=len(packages))
			if counts[Status.FAILED]:
				text += " " + _("Errors: {count}.").format(count=counts[Status.FAILED])
			if counts[Status.SKIPPED]:
				text += " " + _("Skipped: {count}.").format(count=counts[Status.SKIPPED])
			if any(item.reboot_required for item in outcomes):
				text += " " + _("Restart Windows to finish.")
			if self._feedback is not None:
				self._feedback.finish(not counts[Status.FAILED])
			self.say(text)
			failed = [item.report for item in outcomes if item.status is Status.FAILED]
			lines = [item.summary for item in outcomes]
			done()
			if failed or len(outcomes) > 1:
				self.show_report(_("Result"), "\n".join([text, "", *lines, *(["", *failed] if failed else [])]))

		if self._start(message, run, finished, exclusive=True):
			self.app.announce(message)
			if len(packages) > 1:
				self.skip_button.Enable()
