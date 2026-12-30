"""The window that offers a new version of WinMate, and the silent check after NVDA starts."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import ui
import wx

from .. import settings
from ..app import App, describe_error, installed_version
from ..core.log import log
from ..core.result import Outcome, Status
from ..core.tasks import Job
from ..features import updates
from ..features.updates import Release
from ..i18n import _
from .base import TaskDialog

START_DELAY_MS = 3000
RETRY_DELAY_MS = 60_000
ATTEMPTS = 3


def install_package(path: Path) -> Outcome:
	"""Hand the package over to NVDA. It replaces the add-on at the next start."""
	from addonStore.install import installAddon

	try:
		installAddon(str(path))
	except Exception as exc:
		log.error("WinMate: the update was not installed", exc_info=True)
		return Outcome(
			Status.FAILED,
			_("NVDA did not accept the update."),
			str(getattr(exc, "displayMessage", "") or exc),
		)
	return Outcome(Status.OK, _("The update is installed. It starts working after NVDA restarts."))


class UpdateDialog(TaskDialog):
	def __init__(self, parent: wx.Window | None, app: App, release: Release) -> None:
		super().__init__(parent, app, _("WinMate update"))
		self._release = release
		text = _("WinMate {new} is available. You have version {old}.").format(
			new=release.version, old=installed_version()
		)
		self._text = self.helper.addLabeledControl(
			_("What is new:"),
			wx.TextCtrl,
			value="\n\n".join(filter(None, [text, release.notes])),
			style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_RICH2,
			size=self.size(640, 240),
		)
		self._update, _skip = self.finish((_("Update"), self._on_update), (_("Skip this version"), self._on_skip))
		self.set_status(text)
		self._update.SetDefault()
		self._text.SetInsertionPoint(0)
		self._text.SetFocus()

	def _on_update(self) -> None:
		message = _("Downloading WinMate {version}").format(version=self._release.version)
		if self._start(message, lambda job: updates.download(self._release, job), self._install, exclusive=True):
			self.app.announce(message)

	def _install(self, path: Path) -> None:
		# NVDA keeps processing keys while it installs: a second press must not start it all again.
		self._update.Disable()
		try:
			work = self.app.change("winmate", "update", self._release.version, lambda _job: install_package(path))
			outcome = work(Job())
		finally:
			try:
				path.unlink(missing_ok=True)
			except OSError:  # For example, an antivirus is still reading the file.
				log.debug("WinMate: the downloaded package was left in Temp")
		if not self:
			return
		if not outcome.ok:
			self._update.Enable()
			self.say(outcome.summary)
			self.show_report(_("Error"), outcome.report)
			return
		from gui.addonGui import promptUserForRestart

		self.Close()
		# NVDA asks whether to restart now, in its own words.
		wx.CallAfter(promptUserForRestart)

	def _on_skip(self) -> None:
		settings.save(replace(settings.load(), skippedVersion=self._release.version))
		ui.message(_("Version {version} will not be offered again.").format(version=self._release.version))
		self.Close()


def show_update(app: App, release: Release) -> None:
	app.show("update", lambda parent: UpdateDialog(parent, app, release))


def check_now(app: App) -> None:
	"""The command: always answers, and offers a skipped version too."""

	def done(release: Release | None, error: BaseException | None) -> None:
		if error is not None:
			ui.message(describe_error(error)[0])
		elif release is None:
			ui.message(_("WinMate {version} is the latest version.").format(version=installed_version()))
		else:
			show_update(app, release)

	ui.message(_("Checking for a new version of WinMate..."))
	current = installed_version()
	app.tasks.start(lambda job: updates.find_update(current, job), done)


class StartupCheck:
	"""Looks for a new version once after NVDA starts. It is silent unless there is one."""

	def __init__(self, app: App) -> None:
		self._app = app
		self._attempts = 0
		self._timer: wx.CallLater | None = None

	def start(self) -> None:
		if settings.load().checkUpdates:
			self._timer = wx.CallLater(START_DELAY_MS, self._check)

	def stop(self) -> None:
		if self._timer is not None:
			self._timer.Stop()
			self._timer = None

	def _check(self) -> None:
		self._attempts += 1
		current = installed_version()
		self._app.tasks.start(lambda job: updates.find_update(current, job), self._done)

	def _done(self, release: Release | None, error: BaseException | None) -> None:
		if isinstance(error, updates.ConnectionFailed):
			# NVDA often starts before the network is ready.
			if self._attempts < ATTEMPTS:
				self._timer = wx.CallLater(RETRY_DELAY_MS, self._check)
		elif error is not None:
			log.debug("WinMate: the update check failed: %s", error)
		elif release is not None and release.version != settings.load().skippedVersion:
			show_update(self._app, release)
