"""WinMate page in the NVDA settings."""

from __future__ import annotations

from collections.abc import Callable

from gui import guiHelper, nvdaControls
from gui.settingsDialogs import SettingsPanel
import wx

from .. import settings
from ..i18n import _
from .base import assign_access_keys


class WinMatePanel(SettingsPanel):
	title = "WinMate"

	def makeSettings(self, settingsSizer: wx.BoxSizer) -> None:
		helper = guiHelper.BoxSizerHelper(self, sizer=settingsSizer)
		current = settings.load()
		mode_names = {
			"beep": _("Quiet tones"),
			"speech": _("Speech"),
			"both": _("Quiet tones and speech"),
			"off": _("Off"),
		}
		self._mode = helper.addLabeledControl(
			_("Progress of long operations:"), wx.Choice, choices=[mode_names[item] for item in settings.PROGRESS_MODES]
		)
		self._mode.SetSelection(settings.PROGRESS_MODES.index(current.progressMode))
		self._volume = self._number(helper, _("Volume of the tones, percent:"), 10, 100, current.beepVolume)
		self._pulse = self._number(
			helper, _("Seconds between tones when the percentage is unknown:"), 5, 60, current.pulseIntervalSec
		)
		self._announce = self._check(helper, _("Say when an operation starts"), current.announceProgress)
		self._locale = self._check(
			helper, _("Install programs in the language of NVDA when possible"), current.useNvdaLocale
		)
		self._unknown = self._check(
			helper, _("Show updates for programs whose installed version is unknown"), current.includeUnknownVersions
		)
		self._search = self._number(
			helper, _("Time limit for search and lists, seconds:"), 30, 600, current.searchTimeoutSec
		)
		self._install = self._number(
			helper, _("Time limit for installing one program, seconds:"), 60, 3600, current.installTimeoutSec
		)
		self._audit = self._check(helper, _("Keep a history of operations on this computer"), current.enableAuditLog)
		self._updates = self._check(
			helper, _("Look for a new version of WinMate on GitHub when NVDA starts"), current.checkUpdates
		)
		check = helper.addItem(wx.Button(self, label=_("Check for updates now")))
		check.Bind(wx.EVT_BUTTON, lambda _event: self.check_now())
		assign_access_keys(self)

	# Set by the add-on: the page itself does not know the running application.
	check_now: Callable[[], None] = staticmethod(lambda: None)

	def _check(self, helper: guiHelper.BoxSizerHelper, label: str, value: bool) -> wx.CheckBox:
		box = helper.addItem(wx.CheckBox(self, label=label))
		box.SetValue(value)
		return box

	def _number(self, helper: guiHelper.BoxSizerHelper, label: str, low: int, high: int, value: int) -> wx.SpinCtrl:
		return helper.addLabeledControl(label, nvdaControls.SelectOnFocusSpinCtrl, min=low, max=high, initial=value)

	def onSave(self) -> None:
		settings.save(
			settings.Settings(
				useNvdaLocale=self._locale.GetValue(),
				includeUnknownVersions=self._unknown.GetValue(),
				installTimeoutSec=self._install.GetValue(),
				searchTimeoutSec=self._search.GetValue(),
				enableAuditLog=self._audit.GetValue(),
				announceProgress=self._announce.GetValue(),
				progressMode=settings.PROGRESS_MODES[self._mode.GetSelection()],
				beepVolume=self._volume.GetValue(),
				pulseIntervalSec=self._pulse.GetValue(),
				checkUpdates=self._updates.GetValue(),
				skippedVersion=settings.load().skippedVersion,
			)
		)
