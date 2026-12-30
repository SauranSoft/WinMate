"""WinGet windows: install, update, remove, freeze, save and restore, set up."""

from __future__ import annotations

from pathlib import Path

from gui import guiHelper
import ui
import wx

from .. import settings
from ..app import App
from ..core.result import Outcome, WinMateError
from ..features import winget
from ..features.passport import native_architecture
from ..features.winget import Package
from ..i18n import _
from .base import BaseDialog, ListDialog, TaskDialog
from .queue import QueueDialog

_JSON = "JSON (*.json)|*.json"


class InstallDialog(ListDialog):
	def __init__(self, parent: wx.Window | None, app: App) -> None:
		super().__init__(parent, app, _("Install a program"))
		self._query = self.helper.addLabeledControl(
			_("Name or ID of the program:"), wx.TextCtrl, style=wx.TE_PROCESS_ENTER, size=self.size(640)
		)
		self._query.Bind(wx.EVT_TEXT_ENTER, lambda _event: self.refresh())
		self.build_list(_("Found programs:"))
		_search, self._install, self._details = self.finish(
			(_("Search"), self.refresh), (_("Install"), self._on_install), (_("About the program"), self._on_details)
		)
		self.list.Bind(wx.EVT_LISTBOX_DCLICK, lambda _event: self._on_install())
		self.list.Bind(wx.EVT_KEY_DOWN, self._on_list_key)
		self.update_controls()
		self._query.SetFocus()

	def update_controls(self) -> None:
		ready = self.selected is not None and not self.selected.truncated
		self._install.Enable(ready)
		self._details.Enable(ready)

	def _on_list_key(self, event: wx.KeyEvent) -> None:
		if event.GetKeyCode() in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
			self._on_install()
		else:
			event.Skip()

	def refresh(self) -> None:
		text = self._query.GetValue()
		client = self.app.winget()
		self.start_read(_("Searching..."), lambda job: client.search(text, job), self._found)

	def _found(self, packages: list[Package]) -> None:
		self.set_items(packages)
		if not packages:
			self.say(_("Nothing was found. Try another name."))
			self._query.SetFocus()
			return
		self.list.SetSelection(0)
		self.update_controls()
		self.say(_("Found: {count}. Choose a program and press Enter to install it.").format(count=len(packages)))
		self.list.SetFocus()

	def _on_install(self) -> None:
		package = self.selected
		if package is None or self.busy or package.truncated:
			return
		client = self.app.winget()
		self.start_change(
			_("Installing {name}...").format(name=package.name),
			"winget",
			"install",
			package.id,
			lambda job: client.install(package, job),
		)

	def _on_details(self) -> None:
		package = self.selected
		if package is None:
			return
		client = self.app.winget()

		def show(text: str) -> None:
			self.set_status(_("Ready."))
			self.show_report(package.name, text)

		self.start_read(_("Loading information..."), lambda job: client.details(package, job), show)


class UpgradeDialog(QueueDialog):
	def __init__(self, parent: wx.Window | None, app: App) -> None:
		super().__init__(parent, app, _("Update programs"))
		self.build_checklist(_("Programs with updates:"))
		self._unknown = self.helper.addItem(
			wx.CheckBox(self, label=_("Show programs whose installed version is unknown"))
		)
		self._unknown.SetValue(settings.load().includeUnknownVersions)
		self._unknown.Bind(wx.EVT_CHECKBOX, lambda _event: self.refresh())
		self.add_skip_button()
		self._update, _refresh = self.finish((_("Update selected"), self._on_update), (_("Refresh (F5)"), self.refresh))
		self._status.SetFocus()
		self.refresh()

	def may_select_all(self, item: Package) -> bool:
		return not item.upgrade_protected and not item.truncated

	def update_controls(self) -> None:
		super().update_controls()
		self._update.Enable(bool(self.items))

	def refresh(self) -> None:
		self._load(silent=False)

	def _load(self, *, silent: bool) -> None:
		client = self.app.winget()
		unknown = self._unknown.GetValue()

		def show(packages: list[Package]) -> None:
			self.set_items(packages, self.may_select_all)
			text = (
				_("Updates available: {count}.").format(count=len(packages))
				if packages
				else _("All programs are up to date.")
			)
			if silent:
				self.set_status(text)
			else:
				self.say(text)

		self.start_read(_("Checking for updates..."), lambda job: client.upgrades(job, include_unknown=unknown), show)

	def _on_update(self) -> None:
		packages = [item for item in self.checked if not item.truncated]
		if any(item.upgrade_protected for item in packages):
			ui.message(_("Update NVDA from its Help menu: an update from here would stop speech."))
			packages = [item for item in packages if not item.upgrade_protected]
		if not packages:
			ui.message(_("Select at least one program."))
			return
		client = self.app.winget()
		unknown = self._unknown.GetValue()
		self.run_queue(
			_("Updating programs: {count}...").format(count=len(packages)),
			"upgrade",
			packages,
			lambda package, job: client.upgrade(package, job, include_unknown=unknown),
			lambda: self._load(silent=True),
		)


class UninstallDialog(ListDialog):
	def __init__(self, parent: wx.Window | None, app: App) -> None:
		super().__init__(parent, app, _("Remove a program"))
		self.build_list(_("Installed programs:"), filter_label=_("Filter:"))
		self._remove, _refresh = self.finish((_("Remove..."), self._on_remove), (_("Refresh (F5)"), self.refresh))
		self.filter.SetFocus()
		self.refresh()

	def line(self, item: Package) -> str:
		return f"{item.label()}, {_('protected')}" if item.uninstall_protected else item.label()

	def update_controls(self) -> None:
		item = self.selected
		self._remove.Enable(item is not None and not item.uninstall_protected and not item.truncated)

	def refresh(self) -> None:
		client = self.app.winget()

		def show(packages: list[Package]) -> None:
			self.set_items(packages)
			self.say(_("Programs: {count}.").format(count=len(packages)))

		self.start_read(_("Reading the list of installed programs..."), client.removable, show)

	def _on_remove(self) -> None:
		package = self.selected
		if package is None or not self.confirm(
			_("Remove {name}? The program and its files will be deleted.").format(name=package.name)
		):
			return
		client = self.app.winget()

		def done(outcome: Outcome) -> None:
			if outcome.ok:
				self.set_items([item for item in self.items if item.id != package.id])

		self.start_change(
			_("Removing {name}...").format(name=package.name),
			"winget",
			"uninstall",
			package.id,
			lambda job: client.uninstall(package, job),
			done,
		)


class PickPackageDialog(BaseDialog):
	"""Choose one of the installed programs."""

	def __init__(self, parent: wx.Window, packages: list[Package]) -> None:
		super().__init__(parent, _("Choose a program"))
		self._packages = packages
		self._visible = packages
		self._filter = self.helper.addLabeledControl(_("Filter:"), wx.TextCtrl, size=self.size(560))
		self._list = self.helper.addLabeledControl(
			_("Installed programs:"), wx.ListBox, choices=[item.label() for item in packages], size=self.size(560, 240)
		)
		self._list.SetSelection(0)
		self._filter.Bind(wx.EVT_TEXT, lambda _event: self._apply())
		self._list.Bind(wx.EVT_LISTBOX_DCLICK, lambda _event: self.EndModal(wx.ID_OK))
		row = guiHelper.ButtonHelper(wx.HORIZONTAL)
		self._ok = row.addButton(self, id=wx.ID_OK, label=_("Freeze"))
		self._ok.SetDefault()
		row.addButton(self, id=wx.ID_CANCEL, label=_("Cancel"))
		self.helper.addItem(row)
		self.finish_layout()
		self._filter.SetFocus()

	def _apply(self) -> None:
		words = self._filter.GetValue().lower().split()
		self._visible = [item for item in self._packages if all(word in item.label().lower() for word in words)]
		self._list.Set([item.label() for item in self._visible])
		if self._visible:
			self._list.SetSelection(0)
		self._ok.Enable(bool(self._visible))

	@property
	def chosen(self) -> Package | None:
		index = self._list.GetSelection()
		return self._visible[index] if 0 <= index < len(self._visible) else None


class PinsDialog(ListDialog):
	def __init__(self, parent: wx.Window | None, app: App) -> None:
		super().__init__(parent, app, _("Freeze program versions"))
		self.build_list(_("Frozen programs, they are never updated:"))
		_add, self._remove, _refresh = self.finish(
			(_("Freeze a program..."), self._on_add),
			(_("Unfreeze"), self._on_remove),
			(_("Refresh (F5)"), self.refresh),
		)
		self.list.SetFocus()
		self.refresh()

	def update_controls(self) -> None:
		self._remove.Enable(self.selected is not None and not self.selected.truncated)

	def refresh(self) -> None:
		self._load(silent=False)

	def _load(self, *, silent: bool) -> None:
		client = self.app.winget()

		def show(packages: list[Package]) -> None:
			self.set_items(packages)
			text = (
				_("Frozen programs: {count}.").format(count=len(packages))
				if packages
				else _("There are no frozen programs.")
			)
			(self.set_status if silent else self.say)(text)

		self.start_read(_("Reading the list of frozen programs..."), client.pins, show)

	def _on_add(self) -> None:
		client = self.app.winget()
		frozen = {item.id.lower() for item in self.items}

		def pick(packages: list[Package]) -> None:
			packages = [item for item in packages if item.id.lower() not in frozen and not item.truncated]
			self.set_status(_("Ready."))
			if not packages:
				self.say(_("There is nothing to freeze."))
				return
			with PickPackageDialog(self, packages) as dialog:
				package = dialog.chosen if dialog.ShowModal() == wx.ID_OK else None
			if package is not None:
				self.start_change(
					_("Freezing {name}...").format(name=package.name),
					"winget",
					"pin_add",
					package.id,
					lambda job: client.pin(package, job),
					lambda outcome: self._load(silent=True),
				)

		self.start_read(_("Reading the list of installed programs..."), client.installed, pick)

	def _on_remove(self) -> None:
		package = self.selected
		client = self.app.winget()
		if package is not None:
			self.start_change(
				_("Unfreezing {name}...").format(name=package.name),
				"winget",
				"pin_remove",
				package.id,
				lambda job: client.unpin(package, job),
				lambda outcome: self._load(silent=True),
			)


class BackupDialog(QueueDialog):
	def __init__(self, parent: wx.Window | None, app: App) -> None:
		super().__init__(parent, app, _("Save and restore the list of programs"))
		save, _open = self.add_buttons(
			(_("Save the list to a file..."), self._on_save), (_("Open a saved list..."), self._on_open)
		)
		self.build_checklist(_("Programs from the file:"))
		self.add_skip_button()
		(self._install,) = self.finish((_("Install selected"), self._on_install))
		self.update_controls()
		save.SetFocus()

	def update_controls(self) -> None:
		super().update_controls()
		self._install.Enable(bool(self.items))

	def _on_save(self) -> None:
		with wx.FileDialog(
			self,
			_("Save the list of programs"),
			defaultFile="programs.json",
			wildcard=_JSON,
			style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
		) as dialog:
			if dialog.ShowModal() != wx.ID_OK:
				return
			path = Path(dialog.GetPath())
		client = self.app.winget()
		self.start_change(
			_("Saving the list of programs..."), "winget", "export", path.name, lambda job: client.export(path, job)
		)

	def _on_open(self) -> None:
		with wx.FileDialog(
			self, _("Open a saved list of programs"), wildcard=_JSON, style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST
		) as dialog:
			if dialog.ShowModal() != wx.ID_OK:
				return
			path = Path(dialog.GetPath())
		client = self.app.winget()

		def load(job) -> tuple[list[Package], set[str]]:
			packages = winget.read_backup(path)
			try:
				return packages, {item.id.lower() for item in client.installed(job)}
			except WinMateError:
				return packages, set()

		def show(result: tuple[list[Package], set[str]]) -> None:
			packages, installed = result
			missing = [item for item in packages if item.id.lower() not in installed]
			self.set_items(packages, lambda item: item in missing)
			self.say(
				_("Programs in the list: {total}. Not installed yet and selected: {missing}.").format(
					total=len(packages), missing=len(missing)
				)
			)
			self.list.SetFocus()

		self.start_read(_("Reading the file..."), load, show)

	def _on_install(self) -> None:
		packages = self.checked
		if not packages:
			ui.message(_("Select at least one program."))
			return
		client = self.app.winget()
		self.run_queue(
			_("Installing programs: {count}...").format(count=len(packages)),
			"install",
			packages,
			client.install,
			lambda: None,
		)


class SetupDialog(TaskDialog):
	def __init__(self, parent: wx.Window | None, app: App) -> None:
		super().__init__(parent, app, _("Install or update WinGet"))
		self.helper.addItem(
			wx.StaticText(
				self,
				label=_(
					"WinGet is the Microsoft program that installs other programs.\n"
					"WinMate downloads it from the official Microsoft page on GitHub (about 250 MB), checks the "
					"Microsoft signature and installs it. The Microsoft Store is not needed."
				),
			)
		)
		(start,) = self.finish((_("Install"), self._on_start))
		ready = winget.find_winget() is not None
		self.set_status(_("WinGet is installed.") if ready else _("WinGet is not installed."))
		start.SetFocus()

	def _on_start(self) -> None:
		architecture = native_architecture()
		self.start_change(
			_("Installing WinGet..."), "winget", "setup", "WinGet", lambda job: winget.setup(architecture, job)
		)
