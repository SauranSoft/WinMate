"""Every window, created with real wxWidgets controls but never shown on the screen."""

from __future__ import annotations

import os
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
from globalPlugins.winMate.features import cleaner, network, processes, startup, updates, winget  # noqa: E402
from globalPlugins.winMate.features.winget import Package  # noqa: E402
from globalPlugins.winMate.ui import base, palette, preferences, programs, reports, system, update  # noqa: E402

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

	search = upgrades = installed = removable = pins = _packages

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

	def test_no_timer_outlives_its_window(self) -> None:
		"""A timer of a destroyed window crashed NVDA."""
		with mock.patch.object(cleaner, "scan", lambda job: []):
			for factory in self.everything():
				for how in ("Close", "Destroy"):
					with self.subTest(factory.__name__, how=how):
						window = factory(frame, self.app)
						timers = list(window._timers)
						window.make_timer(lambda: None).Start(50)
						timers = list(window._timers)
						getattr(window, how)()
						self.assertFalse(any(timer.IsRunning() for timer in timers))

	def test_only_the_base_window_creates_timers(self) -> None:
		for path in (nvda.PLUGIN / "ui").glob("*.py"):
			self.assertEqual(path.read_text(encoding="utf-8").count("wx.Timer("), path.name == "base.py", path.name)

	def test_check_list_answers_about_missing_lines(self) -> None:
		window = self.open(programs.UpgradeDialog)
		self.assertTrue(window.list.IsChecked(0))
		window.list.Set([])
		for line in (-1, 0, 5):
			self.assertFalse(window.list.IsChecked(line))
			self.assertFalse(window.list.IsSelected(line))

	def test_end_task_works_after_the_program_restarted(self) -> None:
		def group(pid: int) -> processes.AppGroup:
			return processes.AppGroup("app.exe", "App", (processes.ProcessInfo(pid, 1, "app.exe", 0, 1),), False)

		ended = []
		running = [group(1)]

		def end(app, job):
			ended.append(app.processes[0].pid)
			return Outcome(Status.OK, "ended")

		with (
			mock.patch.object(processes, "list_apps", lambda: list(running)),
			mock.patch.object(processes, "end_app", end),
			mock.patch.object(base.BaseDialog, "confirm", lambda *_args: True),
		):
			window = self.open(system.ProcessesDialog)
			running[:] = [group(2)]
			window._on_end()
			self.assertTrue(pump(lambda: not window.busy))
			self.assertEqual(ended, [2])
			running.clear()
			window._on_end()
			self.assertTrue(pump(lambda: not window.busy))
			self.assertEqual(ended, [2])
			self.assertIn("app.exe is not running any more.", nvda.spoken)

	def test_empty_check_list_cannot_have_the_focus(self) -> None:
		with mock.patch.object(self.fake, "upgrades", lambda *args, **options: [], create=True):
			window = self.open(programs.UpgradeDialog)
			self.assertFalse(window.list.IsEnabled())
			self.assertIs(window.current_target(), window._status)
		window.refresh()
		self.assertTrue(pump(lambda: not window.busy))
		self.assertTrue(window.list.IsEnabled())

	def test_startup_shows_the_state_and_names_the_action(self) -> None:
		entries = [
			startup.StartupEntry("Alpha", "a", False, "k", True),
			startup.StartupEntry("Beta", "b", False, "k", False),
		]
		label = lambda: window._toggle.GetLabel().replace("&", "")  # noqa: E731
		with mock.patch.object(startup, "list_entries", lambda: list(entries)):
			window = self.open(system.StartupDialog)
			self.assertEqual(
				window.list.GetStrings(), ["Alpha, switched on, current user", "Beta, switched off, current user"]
			)
			self.assertEqual(label(), "Switch off (Space)")
			window.list.SetSelection(1)
			window.update_controls()
			self.assertEqual(label(), "Switch on (Space)")
			with mock.patch.object(startup, "set_enabled", lambda item, on, job: Outcome(Status.OK, "done")):
				window._on_toggle()
				self.assertTrue(pump(lambda: not window.busy))
			self.assertEqual(label(), "Switch off (Space)")
			self.assertEqual(window.list.GetString(1), "Beta, switched on, current user")
			# Now Task Manager switches the entry off again.
			with mock.patch.object(base.BaseDialog, "in_front", True):
				window.poll(startup.list_entries, window._show)
			self.assertTrue(pump(lambda: label() == "Switch on (Space)"))

	def test_failed_switch_keeps_the_state(self) -> None:
		entries = [startup.StartupEntry("Alpha", "a", False, "k", True)]
		with (
			mock.patch.object(startup, "list_entries", lambda: list(entries)),
			mock.patch.object(startup, "set_enabled", lambda item, on, job: Outcome(Status.FAILED, "no")),
		):
			window = self.open(system.StartupDialog)
			window._on_toggle()
			self.assertTrue(pump(lambda: not window.busy))
			self.assertIn("Switch off", window._toggle.GetLabel().replace("&", ""))

	def test_old_poll_result_is_dropped(self) -> None:
		window = self.open(system.IntegrityDialog)
		seen: list = []
		with mock.patch.object(base.BaseDialog, "in_front", True):
			window.poll(lambda: time.sleep(0.1) or "old", seen.append)
		window.start_read("x", lambda job: None, lambda result: None)
		pump(lambda: not window._polling)
		self.assertEqual(seen, [])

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


RELEASE = updates.Release("9.0.0", "- News", "https://example", 1, "0" * 64)


class UpdateTests(unittest.TestCase):
	setUp = WindowTests.setUp
	open = WindowTests.open

	def check(self, *answers) -> tuple[update.StartupCheck, list]:
		shown: list = []
		queue = iter(answers)

		def find(current, job):
			answer = next(queue)
			if isinstance(answer, Exception):
				raise answer
			return answer

		check = update.StartupCheck(self.app)
		self.addCleanup(check.stop)
		for patch in (
			mock.patch.object(updates, "find_update", find),
			mock.patch.object(update, "show_update", lambda app, release: shown.append(release)),
			mock.patch.object(update, "START_DELAY_MS", 1),
			mock.patch.object(update, "RETRY_DELAY_MS", 1),
		):
			patch.start()
			self.addCleanup(patch.stop)
		return check, shown

	def test_new_version_is_offered_after_start(self) -> None:
		check, shown = self.check(updates.ConnectionFailed("no network yet"), RELEASE)
		check.start()
		self.assertTrue(pump(lambda: bool(shown)))
		self.assertEqual(nvda.spoken, [])

	def test_silent_without_news_or_network(self) -> None:
		check, shown = self.check(*[updates.ConnectionFailed("x")] * 3)
		check.start()
		pump(lambda: False, 0.4)
		self.assertEqual((check._attempts, shown, nvda.spoken), (3, [], []))

	def test_switched_off_check_does_not_run(self) -> None:
		check, _shown = self.check()
		with mock.patch.object(settings, "load", lambda: settings.Settings(checkUpdates=False)):
			check.start()
		pump(lambda: False, 0.1)
		self.assertEqual(check._attempts, 0)

	def test_skip_and_close(self) -> None:
		before = settings.load()
		self.addCleanup(settings.save, before)
		self.open(update.UpdateDialog, RELEASE).Close()
		self.assertEqual(settings.load().skippedVersion, "")
		self.open(update.UpdateDialog, RELEASE)._on_skip()
		self.assertEqual(settings.load().skippedVersion, "9.0.0")
		check, shown = self.check(RELEASE)
		check.start()
		pump(lambda: False, 0.3)
		self.assertEqual((check._attempts, shown), (1, []))

	def test_update_installs_and_asks_for_restart(self) -> None:
		import sys
		import tempfile
		import types

		handle, name = tempfile.mkstemp(prefix="WinMateTest-")
		path = nvda.Path(name)
		restarted: list = []
		installed: list = []
		modules = {
			"addonStore": types.ModuleType("addonStore"),
			"addonStore.install": types.SimpleNamespace(installAddon=installed.append),
			"gui.addonGui": types.SimpleNamespace(promptUserForRestart=lambda: restarted.append(1)),
		}
		with mock.patch.dict(sys.modules, modules), mock.patch.object(updates, "download", lambda release, job: path):
			self.open(update.UpdateDialog, RELEASE)._on_update()
			self.assertTrue(pump(lambda: bool(restarted)))
		self.assertEqual(installed, [str(path)])
		# The open file could not be deleted, and this did not stop the update.
		self.assertTrue(path.exists())
		os.close(handle)
		path.unlink()
		self.assertEqual(self.app.audit.recent(1)[0].action, "update")

	def test_manual_check_always_answers(self) -> None:
		with mock.patch.object(updates, "find_update", lambda current, job: None):
			update.check_now(self.app)
			self.assertTrue(pump(lambda: "WinMate 1.1.1 is the latest version." in nvda.spoken))


class PluginTests(unittest.TestCase):
	def test_plugin_life_cycle(self) -> None:
		plugin = winMate.GlobalPlugin()
		menu = frame.sysTrayIcon.toolsMenu
		self.assertEqual(menu.GetMenuItemCount(), 1)
		self.assertEqual(menu.GetMenuItems()[0].GetSubMenu().GetMenuItemCount(), 9)
		import core

		self.assertEqual(len(core.postNvdaStartup.handlers), 1)
		plugin.terminate()
		self.assertEqual(core.postNvdaStartup.handlers, [])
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
