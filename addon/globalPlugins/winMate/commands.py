"""The single list of WinMate commands.

The menu, the command palette and the Input Gestures dialog are all built from this table.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import gui
import tones
import ui
import wx

from .app import App
from .core.audit import format_records
from .core.result import Outcome
from .core.tasks import Job
from .features import network, passport, services, tweaks, winget
from .i18n import _


@dataclass(frozen=True)
class Command:
	"""One command. ``script`` keeps the names of WinMate 0.x, so assigned gestures still work."""

	id: str
	script: str
	menu: str
	title: str
	description: str
	run: Callable[[App], None]
	keywords: str = ""

	def label(self) -> str:
		return f"{self.title.rstrip('.')}, {self.menu}" if self.menu else self.title.rstrip(".")

	def search_text(self) -> str:
		return f"{self.title} {self.menu} {self.description} {self.keywords}".lower()


def _programs(name: str, key: str) -> Callable[[App], None]:
	"""Open a WinGet window, or the setup window when WinGet is missing."""

	def run(app: App) -> None:
		from .ui import programs

		if winget.find_winget() is None:
			ui.message(_("WinGet is not installed."))
			app.show("setup", lambda parent: programs.SetupDialog(parent, app))
		else:
			app.show(key, lambda parent: getattr(programs, name)(parent, app))

	return run


def _setup(app: App) -> None:
	from .ui import programs

	app.show("setup", lambda parent: programs.SetupDialog(parent, app))


def _system(name: str, key: str) -> Callable[[App], None]:
	def run(app: App) -> None:
		from .ui import system

		app.show(key, lambda parent: getattr(system, name)(parent, app))

	return run


def _text(key: str, title: Callable[[], str], work: Callable[[App, Job], str]) -> Callable[[App], None]:
	def run(app: App) -> None:
		from .ui.reports import TextDialog

		app.show(key, lambda parent: TextDialog(parent, app, title(), lambda job: work(app, job)))

	return run


def _repair_source(app: App) -> None:
	app.run_in_background(
		app.change("winget", "repair_source", "WinGet", winget.repair_source), start=_("Repairing the WinGet source...")
	)


def _restart_audio(app: App) -> None:
	def done(outcome: Outcome) -> None:
		if outcome.ok:
			tones.beep(880, 80)
		ui.message(outcome.summary)

	# NVDA needs a moment to reconnect to the sound device before it can speak.
	app.run_in_background(
		app.change("services", "audio_restart", "Audiosrv", services.restart_audio),
		start=_("Restarting Windows audio..."),
		done=done,
		delay=1500,
	)


def _flush_dns(app: App) -> None:
	def work(job: Job) -> Outcome:
		try:
			return network.flush_dns(job)
		except network.FlushNeedsAdmin:
			return network.flush_dns_elevated(job)

	app.run_in_background(app.change("network", "flush_dns", "DNS", work), start=_("Clearing the DNS cache..."))


def _check_updates(app: App) -> None:
	from .ui.update import check_now

	check_now(app)


def _help(app: App) -> None:
	import os

	import addonHandler

	path = addonHandler.getCodeAddon().getDocFilePath()
	if path and os.path.isfile(path):
		os.startfile(path)
	else:
		ui.message(_("The WinMate help was not found."))


def build() -> list[Command]:
	"""Create the table. It is built at start, when the NVDA language is already known."""
	programs, system, care = _("Programs"), _("System"), _("Maintenance")
	services_menu, net = _("Services and sound"), _("Network")
	return [
		Command(
			"winget.install",
			"openInstallDialog",
			programs,
			_("Install a program..."),
			_("Finds a program in WinGet and installs it"),
			_programs("InstallDialog", "install"),
			"winget install search",
		),
		Command(
			"winget.upgrade",
			"openUpgradeDialog",
			programs,
			_("Update programs..."),
			_("Shows available updates and installs the selected ones"),
			_programs("UpgradeDialog", "upgrade"),
			"winget upgrade update",
		),
		Command(
			"winget.uninstall",
			"openUninstallDialog",
			programs,
			_("Remove a program..."),
			_("Removes an installed program"),
			_programs("UninstallDialog", "uninstall"),
			"winget uninstall delete",
		),
		Command(
			"winget.pins",
			"openPinsDialog",
			programs,
			_("Freeze program versions..."),
			_("Protects chosen programs from updates"),
			_programs("PinsDialog", "pins"),
			"winget pin",
		),
		Command(
			"winget.backup",
			"openBackupDialog",
			programs,
			_("Save and restore the list of programs..."),
			_("Moves your set of programs to another computer"),
			_programs("BackupDialog", "backup"),
			"winget json export import backup",
		),
		Command(
			"winget.bootstrap",
			"openSetupDialog",
			programs,
			_("Install or update WinGet..."),
			_("Installs WinGet without the Microsoft Store"),
			_setup,
			"winget setup",
		),
		Command(
			"winget.repair_source",
			"repairWinGetSource",
			programs,
			_("Repair WinGet source"),
			_("Resets the damaged list of programs"),
			_repair_source,
			"winget source reset",
		),
		Command(
			"system.passport",
			"openSystemPassport",
			system,
			_("About this computer..."),
			_("Shows the Windows edition, processor, memory, disks and battery"),
			_text("passport", lambda: _("About this computer"), lambda app, job: passport.passport(job)),
			"system info passport",
		),
		Command(
			"system.processes",
			"openProcessesDialog",
			system,
			_("Processes..."),
			_("Shows running programs and closes them"),
			_system("ProcessesDialog", "processes"),
			"task manager kill explorer",
		),
		Command(
			"system.startup",
			"openStartupDialog",
			system,
			_("Programs that start with Windows..."),
			_("Switches automatic start on and off"),
			_system("StartupDialog", "startup"),
			"startup autorun",
		),
		Command(
			"system.tweaks",
			"openTweaksDialog",
			system,
			_("Quick settings..."),
			_("File extensions, hidden files and the power plan"),
			_system("TweaksDialog", "tweaks"),
			"explorer power tweaks",
		),
		Command(
			"system.path",
			"openPathReport",
			system,
			_("Check the PATH variable..."),
			_("Finds missing and repeated folders, changes nothing"),
			_text("path", lambda: _("PATH variable"), lambda app, job: tweaks.path_report(job)),
			"path environment",
		),
		Command(
			"maintenance.cleaner",
			"openCleanerDialog",
			care,
			_("Clean up Windows..."),
			_("Counts unneeded files first, then deletes only what you select"),
			_system("CleanerDialog", "cleaner"),
			"temp cache recycle bin",
		),
		Command(
			"maintenance.integrity",
			"openRepairDialog",
			care,
			_("Check Windows system files..."),
			_("Checks and repairs Windows with SFC and DISM"),
			_system("IntegrityDialog", "integrity"),
			"sfc dism repair",
		),
		Command(
			"services.manager",
			"openServicesDialog",
			services_menu,
			_("Windows services..."),
			_("Starts, stops and configures services"),
			_system("ServicesDialog", "services"),
			"services",
		),
		Command(
			"services.audio_rescue",
			"runAudioRescue",
			services_menu,
			_("Restart Windows audio"),
			_("Brings the sound back when it has disappeared"),
			_restart_audio,
			"audio sound audiosrv",
		),
		Command(
			"network.summary",
			"openNetworkSummary",
			net,
			_("Network check..."),
			_("Shows connections, addresses and the response time of the internet"),
			_text("network", lambda: _("Network check"), lambda app, job: network.summary(job)),
			"ping ip router wi-fi",
		),
		Command(
			"network.dns",
			"openNetworkDnsDialog",
			net,
			_("DNS servers..."),
			_("Chooses a DNS service and resets the network"),
			_system("DnsDialog", "dns"),
			"cloudflare google quad9 adguard",
		),
		Command(
			"network.flush_dns",
			"flushDnsCache",
			net,
			_("Clear the DNS cache"),
			_("Helps when a site has moved and does not open"),
			_flush_dns,
			"flush ipconfig",
		),
		Command(
			"core.audit_log",
			"openAuditLog",
			"",
			_("History of operations..."),
			_("Shows what WinMate has changed on this computer"),
			_text("history", lambda: _("History of operations"), lambda app, job: format_records(app.audit.recent())),
			"log audit",
		),
		Command(
			"core.updates",
			"checkForUpdates",
			"",
			_("Check for WinMate updates"),
			_("Looks for a new version of WinMate on GitHub"),
			_check_updates,
			"update github version",
		),
		Command("core.help", "openHelp", "", _("WinMate help"), _("Opens the user guide"), _help, "help readme"),
	]


def open_palette(app: App, commands: list[Command]) -> None:
	from .ui.palette import PaletteDialog

	app.show("palette", lambda parent: PaletteDialog(parent, commands, lambda command: command.run(app)))


def build_menu(commands: list[Command], on_select: Callable[[Command | None], None]) -> wx.Menu:
	"""Create the WinMate submenu. ``None`` stands for the command palette."""
	menu = wx.Menu()
	submenus: dict[str, wx.Menu] = {}

	def add(target: wx.Menu, title: str, help_text: str, command: Command | None) -> None:
		item = target.Append(wx.ID_ANY, title, help_text)
		gui.mainFrame.sysTrayIcon.Bind(wx.EVT_MENU, lambda _event: on_select(command), item)

	add(menu, _("Command palette..."), _("Finds any WinMate command"), None)
	for command in commands:
		target = menu
		if command.menu:
			if command.menu not in submenus:
				submenus[command.menu] = wx.Menu()
				menu.AppendSubMenu(submenus[command.menu], command.menu)
			target = submenus[command.menu]
		add(target, command.title, command.description, command)
	return menu
