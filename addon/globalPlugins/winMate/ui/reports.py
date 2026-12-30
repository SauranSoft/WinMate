"""Windows that show a text and can refresh it: system summary, network, PATH and history."""

from __future__ import annotations

from collections.abc import Callable

import api
import ui
import wx

from ..app import App
from ..core.tasks import Job
from ..i18n import _
from .base import TaskDialog


class TextDialog(TaskDialog):
	"""Collects a text in the background and shows it line by line."""

	def __init__(self, parent: wx.Window | None, app: App, title: str, work: Callable[[Job], str]) -> None:
		super().__init__(parent, app, title)
		self._work = work
		self._text = self.helper.addLabeledControl(
			_("Report:"),
			wx.TextCtrl,
			style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_RICH2,
			size=self.size(640, 340),
		)
		self.finish((_("Refresh (F5)"), self.refresh), (_("Copy"), self._copy))
		self._text.SetFocus()
		self.refresh()

	def current_target(self) -> wx.Window | None:
		return self._text

	def refresh(self) -> None:
		self.start_read(_("Collecting information..."), self._work, self._show)

	def _show(self, text: str) -> None:
		first = self._text.IsEmpty()
		self._text.SetValue(text)
		self._text.SetInsertionPoint(0)
		self.set_status(_("Ready."))
		# The field was announced while it was still empty.
		ui.message(text.splitlines()[0] if first else _("Refreshed."))

	def _copy(self) -> None:
		ok = api.copyToClip(self._text.GetValue())
		ui.message(_("Copied.") if ok else _("The text could not be copied."))
