"""WinMate: an accessible control centre for Windows, inside NVDA."""

from __future__ import annotations

import globalPluginHandler
import globalVars


def _make_plugin() -> type:
	"""Create the real plugin class. On secure screens nothing of WinMate is even imported."""
	import core
	import gui
	from gui.settingsDialogs import NVDASettingsDialog
	from scriptHandler import script
	import wx

	from . import commands
	from .app import App
	from .core.log import log
	from .i18n import _
	from .ui.preferences import WinMatePanel
	from .ui.update import StartupCheck, check_now

	table = commands.build()

	class GlobalPlugin(globalPluginHandler.GlobalPlugin):
		scriptCategory = "WinMate"

		def __init__(self) -> None:
			super().__init__()
			self._app = App()
			self._update_check = StartupCheck(self._app)
			WinMatePanel.check_now = staticmethod(lambda: check_now(self._app))
			core.postNvdaStartup.register(self._on_nvda_started)
			NVDASettingsDialog.categoryClasses.append(WinMatePanel)
			self._tools = gui.mainFrame.sysTrayIcon.toolsMenu
			self._menu_item = self._tools.AppendSubMenu(
				commands.build_menu(table, self.run_command), "&WinMate", _("Accessible control centre for Windows")
			)

		def _on_nvda_started(self) -> None:
			self._update_check.start()

		def terminate(self) -> None:
			try:
				core.postNvdaStartup.unregister(self._on_nvda_started)
				self._update_check.stop()
				self._app.close()
				if WinMatePanel in NVDASettingsDialog.categoryClasses:
					NVDASettingsDialog.categoryClasses.remove(WinMatePanel)
				self._tools.DestroyItem(self._menu_item)
			except Exception:
				log.debug("WinMate: cleanup was not complete", exc_info=True)
			super().terminate()

		def run_command(self, command: commands.Command | None) -> None:
			"""Run a command after the menu or the gesture has been fully processed."""
			if command is None:
				wx.CallAfter(commands.open_palette, self._app, table)
			else:
				wx.CallAfter(command.run, self._app)

		@script(description=_("Opens the command palette"))
		def script_openCommandPalette(self, gesture) -> None:
			self.run_command(None)

		@script(description=_("Says what WinMate is doing now"), speakOnDemand=True)
		def script_reportStatus(self, gesture) -> None:
			self._app.speak_status()

	def add_script(command: commands.Command) -> None:
		def run(self, gesture) -> None:
			self.run_command(command)

		run.__name__ = f"script_{command.script}"
		text = f"{command.title.rstrip('.')}. {command.description}"
		setattr(GlobalPlugin, run.__name__, script(description=text)(run))

	for item in table:
		add_script(item)
	return GlobalPlugin


if globalVars.appArgs.secure:
	GlobalPlugin = globalPluginHandler.GlobalPlugin
else:
	GlobalPlugin = _make_plugin()
