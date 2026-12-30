"""Every window, created with real wxWidgets controls but never shown on the screen."""

from __future__ import annotations

import re
import time
import unittest
from unittest import mock

from . import nvda

nvda.install()

import wx  # noqa: E402

application = wx.App()
frame = nvda.make_main_frame()

from globalPlugins import winMate  # noqa: E402
from globalPlugins.winMate import commands, settings  # noqa: E402
from globalPlugins.winMate.app import App  # noqa: E402
from globalPlugins.winMate.core.result import Outcome, Status, WinMateError  # noqa: E402
from globalPlugins.winMate.features import cleaner, network, winget  # noqa: E402
from globalPlugins.winMate.features.winget import Package  # noqa: E402
from globalPlugins.winMate.ui import base, palette, preferences, programs, reports, system  # noqa: E402

PACKAGES = [
	Package("Alpha", "Vendor.Alpha", "1", "2"),
	Package("NVDA", "NVAccess.NVDA", "1", "2"),
	Package("Beta", "V.Beta", "1", "2"),
]


class FakeWinGet:
	def __init__(self) -> None:
		self.calls: list[tuple] = []

	def _packages(self, *_args, **_options):
		return list(PACKAGES)

	search = upgrades = installed = pins = _packages

	def install(self, package, job):
		self.calls.append(("install", package.id))
		return Outcome(Status.OK, f"{package.name} installed.")

	def upgrade(self, package, job, *, include_unknown=False):
		self.calls.append(("upgrade", package.id))
		return Outcome(Status.FAILED if package.name == "Beta" else Status.OK, package.name, "log")


def pump(until, timeout: float = 8.0) -> bool:
	"""Run the event loop until a condition is met."""
	loop = wx.GUIEventLoop()
	with wx.EventLoopActivator(loop):
		deadline = time.monotonic() + timeout
		while time.monotonic() < deadline:
			while loop.Pending():
				loop.Dispatch()
			application.ProcessPendingEvents()
			loop.ProcessIdle()
			if until():
				return True
			time.sleep(0.01)
	return False


class WindowTests(unittest.TestCase):
	def setUp(self) -> None:
		nvda.spoken.clear()
		self.app = App()
		self.fake = FakeWinGet()
		self.app.winget = lambda: self.fake  # type: ignore[method-assign,return-value]
		self.addCleanup(self.app.close)
		# The result must not depend on which window happens to be active on the computer.
		patch = mock.patch.object(base.BaseDialog, "in_front", False)
		patch.start()
		self.addCleanup(patch.stop)

	def open(self, factory, *args):
		window = factory(frame, self.app, *args)
		self.addCleanup(lambda: window and window.Destroy())
		if isinstance(window, base.TaskDialog):
			self.assertTrue(pump(lambda: not window.busy), "still busy")
		return window

	def everything(self):
		yield from (
			getattr(module, name)
			for module, names in (
				(
					programs,
					("InstallDialog", "UpgradeDialog", "UninstallDialog", "PinsDialog", "BackupDialog", "SetupDialog"),
				),
				(
					system,
					(
						"ProcessesDialog",
						"StartupDialog",
						"ServicesDialog",
						"TweaksDialog",
						"DnsDialog",
						"CleanerDialog",
						"IntegrityDialog",
					),
				),
			)
			for name in names
		)

	def test_every_window_opens_and_access_keys_are_unique(self) -> None:
		with mock.patch.object(cleaner, "scan", lambda job: [cleaner.Category("userTemp", "Temp", False, True, 1, 5)]):
			for factory in self.everything():
				with self.subTest(factory.__name__):
					window = self.open(factory)
					labels = [child.GetLabel() for child in window.GetChildren() if not isinstance(child, wx.TextCtrl)]
					keys = [match[1].lower() for label in labels if (match := re.search(r"&([^&\s])", label))]
					self.assertEqual(sorted(set(keys)), sorted(keys), labels)

	def test_controls_have_names(self) -> None:
		"""A field must follow its label directly, otherwise NVDA reads it without a name."""
		window = self.open(system.ServicesDialog)
		children = list(window.GetChildren())
		for place, child in enumerate(children):
			if isinstance(child, (wx.TextCtrl, wx.ListBox, wx.Choice)):
				self.assertIsInstance(children[place - 1], wx.StaticText, child)

	def test_install_needs_an_explicit_choice(self) -> None:
		window = self.open(programs.InstallDialog)
		window._query.SetValue("alpha")
		window.refresh()
		self.assertTrue(pump(lambda: not window.busy))
		self.assertEqual(self.fake.calls, [])
		window._on_install()
		self.assertTrue(pump(lambda: not window.busy))
		self.assertEqual(self.fake.calls, [("install", "Vendor.Alpha")])
		self.assertIn("Alpha installed.", nvda.spoken)

	def test_update_queue_leaves_nvda_alone(self) -> None:
		window = self.open(programs.UpgradeDialog)
		self.assertEqual([item.name for item in window.checked], ["Alpha", "Beta"])
		window._on_update()
		self.assertTrue(window.skip_button.IsEnabled())
		self.assertTrue(pump(lambda: not window.busy))
		self.assertEqual([call[1] for call in self.fake.calls], ["Vendor.Alpha", "V.Beta"])
		self.assertIsNotNone(window._pending_report)
		self.assertEqual([item.status for item in self.app.audit.recent(2)], ["error", "success"])

	def test_filter_keeps_the_selected_item(self) -> None:
		window = self.open(programs.UninstallDialog)
		window.list.SetSelection(2)
		window.filter.SetValue("beta")
		self.assertEqual(window.selected.name, "Beta")
		window.filter.SetValue("")
		self.assertEqual(window.selected.name, "Beta")
		window.list.SetSelection(1)
		window.update_controls()
		self.assertFalse(window._remove.IsEnabled())

	def test_unchanged_list_is_not_redrawn(self) -> None:
		window = self.open(programs.UninstallDialog)
		with mock.patch.object(window.list, "Set") as full, mock.patch.object(window.list, "SetString") as line:
			window.set_items(list(PACKAGES))
			window.set_items([PACKAGES[0], PACKAGES[1], Package("Beta", "V.Beta", "9", "10")])
		full.assert_not_called()
		line.assert_called_once()

	def test_quick_work_does_not_disable_controls(self) -> None:
		window = self.open(system.IntegrityDialog)
		window.start_read("x", lambda job: None, lambda result: None)
		self.assertTrue(window._mode.IsEnabled())
		self.assertTrue(pump(lambda: not window.busy))

	def test_slow_work_can_be_cancelled(self) -> None:
		window = self.open(system.IntegrityDialog)

		def work(job):
			while True:
				job.check()
				time.sleep(0.01)

		window.start_read("x", work, lambda result: None)
		self.assertTrue(pump(lambda: window._shown_busy))
		self.assertFalse(window._mode.IsEnabled())
		window._cancel_or_close()
		self.assertTrue(pump(lambda: not window.busy))
		self.assertTrue(window._mode.IsEnabled())
		self.assertIn("Cancelled.", nvda.spoken)

	def test_errors_become_messages(self) -> None:
		def work(job):
			raise WinMateError("Plain words", "details")

		window = self.open(reports.TextDialog, "Test", work)
		self.assertIn("Plain words", nvda.spoken)
		self.assertIn("details", window._pending_report[1])

	def test_report_waits_until_the_user_returns(self) -> None:
		window = self.open(system.IntegrityDialog)
		with mock.patch.object(base, "ReportDialog") as report:
			window.show_report("Title", "text")
			report.assert_not_called()
			with mock.patch.object(base.BaseDialog, "in_front", True):
				window.show_report("Title", "text")
			report.assert_called_once()

	def test_closing_during_work_is_safe(self) -> None:
		window = programs.UninstallDialog(frame, self.app)
		window.start_read("x", lambda job: time.sleep(0.2), lambda result: self.fail("delivered to a closed window"))
		window.Close()
		pump(lambda: False, 0.5)

	def test_backup_selects_missing_programs(self) -> None:
		window = self.open(programs.BackupDialog)
		window.set_items(PACKAGES, lambda item: item.name == "Beta")
		window._on_install()
		self.assertTrue(pump(lambda: not window.busy))
		self.assertEqual(self.fake.calls, [("install", "V.Beta")])

	def test_palette_search(self) -> None:
		table = commands.build()
		started = []
		window = palette.PaletteDialog(frame, table, started.append)
		window._filter.SetValue("audio")
		self.assertEqual([item.id for item in window._visible], ["services.audio_rescue"])
		window._start()
		pump(lambda: bool(started), 2)
		self.assertEqual(started[0].id, "services.audio_rescue")

	def test_settings_round_trip(self) -> None:
		panel = preferences.WinMatePanel(frame)
		self.addCleanup(panel.Destroy)
		panel._mode.SetSelection(1)
		panel._volume.SetValue(55)
		before = settings.load()
		self.addCleanup(settings.save, before)
		panel.onSave()
		self.assertEqual((settings.load().progressMode, settings.load().beepVolume), ("speech", 55))

	def test_dns_flush_falls_back_to_administrator(self) -> None:
		command = next(item for item in commands.build() if item.id == "network.flush_dns")

		def refuse(job):
			raise network.FlushNeedsAdmin("no")

		with (
			mock.patch.object(network, "flush_dns", refuse),
			mock.patch.object(network, "flush_dns_elevated", lambda job: Outcome(Status.OK, "cleared")),
		):
			command.run(self.app)
			self.assertTrue(pump(lambda: "cleared" in nvda.spoken))


class PluginTests(unittest.TestCase):
	def test_plugin_life_cycle(self) -> None:
		plugin = winMate.GlobalPlugin()
		menu = frame.sysTrayIcon.toolsMenu
		self.assertEqual(menu.GetMenuItemCount(), 1)
		self.assertEqual(menu.GetMenuItems()[0].GetSubMenu().GetMenuItemCount(), 8)
		plugin.terminate()
		self.assertEqual(menu.GetMenuItemCount(), 0)
		import gui.settingsDialogs

		self.assertEqual(gui.settingsDialogs.NVDASettingsDialog.categoryClasses, [])

	def test_gestures_of_older_versions_still_work(self) -> None:
		names = (
			"openCommandPalette openInstallDialog openUpgradeDialog openUninstallDialog openPinsDialog openBackupDialog "
			"openSystemPassport openStartupDialog openProcessesDialog openTweaksDialog openCleanerDialog openRepairDialog "
			"openServicesDialog runAudioRescue openNetworkSummary openNetworkDnsDialog flushDnsCache openAuditLog "
			"reportStatus openHelp"
		).split()
		for name in names:
			self.assertTrue(getattr(winMate.GlobalPlugin, f"script_{name}").__doc__, name)

	def test_secure_screen_gets_an_empty_plugin(self) -> None:
		import importlib.util
		import sys

		sys.modules["globalVars"].appArgs.secure = True
		try:
			spec = importlib.util.spec_from_file_location("secure_copy", nvda.PLUGIN / "__init__.py")
			module = importlib.util.module_from_spec(spec)
			spec.loader.exec_module(module)
			self.assertIs(module.GlobalPlugin, sys.modules["globalPluginHandler"].GlobalPlugin)
		finally:
			sys.modules["globalVars"].appArgs.secure = False

	def test_winget_missing_opens_setup(self) -> None:
		opened = []
		app = mock.Mock()
		app.show = lambda key, factory: opened.append(key)
		with mock.patch.object(winget, "find_winget", lambda: None):
			next(item for item in commands.build() if item.id == "winget.install").run(app)
		self.assertEqual(opened, ["setup"])


if __name__ == "__main__":
	unittest.main()
