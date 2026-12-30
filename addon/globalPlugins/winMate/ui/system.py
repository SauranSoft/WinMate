"""Windows for processes, startup, services, options, DNS, cleanup and system files."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

import ui
import wx

from ..app import App
from ..core.result import Outcome, Status
from ..core.tasks import Job
from ..core.text import format_size
from ..features import cleaner, integrity, network, processes, services, startup, tweaks
from ..i18n import _
from .base import CheckListDialog, ListDialog, TaskDialog, assign_access_keys

REFRESH_MS = 3000


class ProcessesDialog(ListDialog):
	def __init__(self, parent: wx.Window | None, app: App) -> None:
		super().__init__(parent, app, _("Processes"))
		self.build_list(_("Programs and processes:"), filter_label=_("Filter:"))
		self._only_apps = self.helper.addItem(wx.CheckBox(self, label=_("Only programs with windows")))
		self._only_apps.Bind(wx.EVT_CHECKBOX, lambda _event: self.apply_filter())
		self._close_app, self._end, _explorer, _refresh = self.finish(
			(_("Close politely"), self._on_close_app),
			(_("End task... (Delete)"), self._on_end),
			(_("Restart Explorer..."), self._on_explorer),
			(_("Refresh (F5)"), self.refresh),
		)
		self.list.Bind(wx.EVT_KEY_DOWN, self._on_list_key)
		self.make_timer(self._auto_refresh).Start(REFRESH_MS)
		self.list.SetFocus()
		self.refresh()

	def key(self, item: processes.AppGroup) -> str:
		return item.key

	def accepts(self, item: processes.AppGroup) -> bool:
		return item.has_window or not self._only_apps.GetValue()

	def update_controls(self) -> None:
		item = self.selected
		free = item is not None and not item.protected
		self._end.Enable(free)
		self._close_app.Enable(free and item.has_window)

	def refresh(self) -> None:
		def show(apps: list[processes.AppGroup]) -> None:
			self.set_items(apps)
			self.say(_("Programs and processes: {count}.").format(count=len(self.visible)))

		self.start_read(_("Reading the list of processes..."), lambda job: processes.list_apps(), show)

	def _auto_refresh(self) -> None:
		"""Keep the order and the selected line still while the user is reading the list."""

		def show(apps: list[processes.AppGroup]) -> None:
			order = {item.key: place for place, item in enumerate(self.items)}
			apps.sort(key=lambda item: order.get(item.key, len(order)))
			reading = self.selected.key if self.selected and self.list.HasFocus() else None
			known = {item.key: item for item in self.items}

			def still(item: processes.AppGroup) -> processes.AppGroup:
				old = known.get(item.key)
				return old if old and item.key == reading and old.has_window == item.has_window else item

			self.set_items([still(item) for item in apps])
			self.set_status(_("Programs and processes: {count}.").format(count=len(self.visible)))

		self.poll(processes.list_apps, show)

	def _on_list_key(self, event: wx.KeyEvent) -> None:
		if event.GetKeyCode() == wx.WXK_DELETE:
			self._on_end()
		else:
			event.Skip()

	def _after(self, _outcome: Outcome) -> None:
		self._auto_refresh()

	@staticmethod
	def _on_current(
		item: processes.AppGroup, action: Callable[[processes.AppGroup, Job], Outcome], job: Job
	) -> Outcome:
		"""The line may be older than the program: act on the processes that run now."""
		now = processes.refreshed(item)
		if now is None:
			return Outcome(Status.OK, _("{name} is not running any more.").format(name=item.name))
		return action(now, job)

	def _on_close_app(self) -> None:
		item = self.selected
		if item is not None:
			self.start_change(
				_("Closing {name}...").format(name=item.name),
				"system",
				"process_close",
				item.name,
				lambda job: self._on_current(item, processes.close_app, job),
				self._after,
			)

	def _on_end(self) -> None:
		item = self.selected
		if item is None or self.busy:
			return
		if item.protected:
			ui.message(_("{name} is protected: Windows or your screen reader needs it.").format(name=item.name))
			return
		if self.confirm(
			_("End {name}? Unsaved work in this program will be lost.").format(name=item.title or item.name)
		):
			self.start_change(
				_("Ending {name}...").format(name=item.name),
				"system",
				"process_end",
				item.name,
				lambda job: self._on_current(item, processes.end_app, job),
				self._after,
			)

	def _on_explorer(self) -> None:
		if self.confirm(_("Restart Explorer? Open folder windows will be closed.")):
			self.start_change(
				_("Restarting Explorer..."),
				"system",
				"explorer_restart",
				"explorer.exe",
				processes.restart_explorer,
				self._after,
			)


class StartupDialog(ListDialog):
	"""The state is a part of every line, and the button says what it will do."""

	def __init__(self, parent: wx.Window | None, app: App) -> None:
		super().__init__(parent, app, _("Programs that start with Windows"))
		self.build_list(_("Programs:"))
		self._toggle, self._details, _refresh = self.finish(
			(_("Switch off (Space)"), self._on_toggle),
			(_("Command line"), self._on_details),
			(_("Refresh (F5)"), self.refresh),
		)
		self.list.Bind(wx.EVT_CHAR, self._on_list_char)
		# Another program, for example Task Manager, may switch entries too.
		self.make_timer(lambda: self.poll(startup.list_entries, self._show)).Start(REFRESH_MS)
		self.list.SetFocus()
		self.refresh()

	def key(self, item: startup.StartupEntry) -> tuple:
		return item.machine, item.approved_key, item.name

	def update_controls(self) -> None:
		item = self.selected
		self._toggle.Enable(item is not None)
		self._details.Enable(item is not None)
		if item is not None:
			label = _("Switch off (Space)") if item.enabled else _("Switch on (Space)")
			if self._toggle.GetLabel().replace("&", "") != label:
				self._toggle.SetLabel(label)
				assign_access_keys(self)
				self.Layout()

	def _show(self, entries: list[startup.StartupEntry]) -> None:
		self.set_items(entries)
		enabled = sum(item.enabled for item in entries)
		self._total = _("Programs: {total}, switched on: {enabled}.").format(total=len(entries), enabled=enabled)

	def refresh(self) -> None:
		def show(entries: list[startup.StartupEntry]) -> None:
			self._show(entries)
			self.say(self._total)

		self.start_read(_("Reading the startup list..."), lambda job: startup.list_entries(), show)

	def _on_list_char(self, event: wx.KeyEvent) -> None:
		if event.GetKeyCode() == wx.WXK_SPACE:
			self._on_toggle()
		else:
			event.Skip()

	def _on_toggle(self) -> None:
		item = self.selected
		if item is None:
			return
		enable = not item.enabled

		def done(outcome: Outcome) -> None:
			# The line and the button change before NVDA reads the control that gets the focus back.
			if outcome.ok:
				self._show(
					[
						replace(entry, enabled=enable) if self.key(entry) == self.key(item) else entry
						for entry in self.items
					]
				)

		self.start_change(
			_("Switching on {name}...").format(name=item.name)
			if enable
			else _("Switching off {name}...").format(name=item.name),
			"system",
			"startup_enable" if enable else "startup_disable",
			item.name,
			lambda job: startup.set_enabled(item, enable, job),
			done,
		)

	def _on_details(self) -> None:
		if self.selected is not None:
			self.show_report(self.selected.name, self.selected.command)


class ServicesDialog(ListDialog):
	def __init__(self, parent: wx.Window | None, app: App) -> None:
		super().__init__(parent, app, _("Windows services"))
		self.build_list(_("Services:"), filter_label=_("Filter:"))
		self._state = self.helper.addLabeledControl(
			_("Show:"), wx.Choice, choices=[_("All services"), _("Running"), _("Stopped")]
		)
		self._state.SetSelection(0)
		self._state.Bind(wx.EVT_CHOICE, lambda _event: self.apply_filter())
		self._type = self.helper.addLabeledControl(
			_("Start type:"), wx.Choice, choices=[services.start_type_name(item) for item in services.START_TYPES]
		)
		self._start_button, self._stop, self._restart, self._apply, _refresh = self.finish(
			(_("Start"), lambda: self._control("start")),
			(_("Stop..."), lambda: self._control("stop")),
			(_("Restart..."), lambda: self._control("restart")),
			(_("Apply start type"), self._on_type),
			(_("Refresh (F5)"), self.refresh),
		)
		self.filter.SetFocus()
		self.refresh()

	def key(self, item: services.Service) -> str:
		return item.name

	def accepts(self, item: services.Service) -> bool:
		choice = self._state.GetSelection()
		return choice == 0 or (item.state == services.RUNNING) == (choice == 1)

	def search_text(self, item: services.Service) -> str:
		return f"{item.label()} {item.name}".lower()

	def update_controls(self) -> None:
		item = self.selected
		free = item is not None and not item.protected
		running = item is not None and item.state == services.RUNNING
		self._start_button.Enable(item is not None and not running and item.start_type != "disabled")
		self._stop.Enable(free and running)
		self._restart.Enable(free and running)
		self._type.Enable(free)
		self._apply.Enable(free)
		if item is not None and item.start_type in services.START_TYPES:
			self._type.SetSelection(services.START_TYPES.index(item.start_type))

	def refresh(self) -> None:
		def show(items: list[services.Service]) -> None:
			self.set_items(items)
			self.say(_("Services: {count}.").format(count=len(self.visible)))

		self.start_read(_("Reading the list of services..."), lambda job: services.list_services(), show)

	def _after(self, _outcome: Outcome) -> None:
		self.start_read(self._status.GetValue(), lambda job: services.list_services(), self.set_items)

	def _control(self, action: str) -> None:
		item = self.selected
		if item is None:
			return
		messages = {
			"start": _("Starting {name}..."),
			"stop": _("Stopping {name}..."),
			"restart": _("Restarting {name}..."),
		}
		questions = {
			"stop": _("Stop the service {name}? Programs that depend on it may stop working."),
			"restart": _("Restart the service {name}? Programs that depend on it may be interrupted."),
		}
		if action in questions and not self.confirm(questions[action].format(name=item.display)):
			return
		self.start_change(
			messages[action].format(name=item.display),
			"services",
			action,
			item.name,
			lambda job: services.control(item, action, job),
			self._after,
		)

	def _on_type(self) -> None:
		item = self.selected
		index = self._type.GetSelection()
		if item is None or index == wx.NOT_FOUND:
			return
		chosen = services.START_TYPES[index]
		if chosen == item.start_type:
			ui.message(_("This start type is already set."))
			return
		self.start_change(
			_("Changing the start type of {name}...").format(name=item.display),
			"services",
			"start_type",
			item.name,
			lambda job: services.set_start_type(item, chosen, job),
			self._after,
		)


class TweaksDialog(TaskDialog):
	def __init__(self, parent: wx.Window | None, app: App) -> None:
		super().__init__(parent, app, _("Quick settings"))
		self._extensions = self.helper.addItem(wx.CheckBox(self, label=_("Show file name extensions in Explorer")))
		self._hidden = self.helper.addItem(wx.CheckBox(self, label=_("Show hidden files in Explorer")))
		self._plans: list[tweaks.PowerPlan] = []
		self._plan = self.helper.addLabeledControl(_("Power plan:"), wx.Choice, choices=[])
		self.finish((_("Apply"), self._on_apply), (_("Refresh (F5)"), self.refresh))
		self._extensions.SetFocus()
		self.refresh()

	def refresh(self) -> None:
		def show(state: tuple[tweaks.ExplorerOptions, list[tweaks.PowerPlan]]) -> None:
			self._options, self._plans = state
			self._extensions.SetValue(self._options.show_extensions)
			self._hidden.SetValue(self._options.show_hidden)
			self._plan.Set([item.name for item in self._plans])
			for index, item in enumerate(self._plans):
				if item.active:
					self._plan.SetSelection(index)
			self.set_status(_("Ready."))

		self.start_read(
			_("Reading the settings..."), lambda job: (tweaks.read_explorer(), tweaks.list_power_plans()), show
		)

	def _on_apply(self) -> None:
		wanted = tweaks.ExplorerOptions(self._extensions.GetValue(), self._hidden.GetValue())
		index = self._plan.GetSelection()
		plan = self._plans[index] if 0 <= index < len(self._plans) else None
		steps = []
		if wanted != self._options:
			steps.append(lambda job: tweaks.write_explorer(wanted, job))
		if plan is not None and not plan.active:
			steps.append(lambda job: tweaks.set_power_plan(plan, job))
		if not steps:
			self.say(_("Nothing has changed."))
			return

		def work(job: Job) -> Outcome:
			outcomes = [step(job) for step in steps]
			failed = next((item for item in outcomes if not item.ok), None)
			return failed or Outcome(outcomes[0].status, " ".join(item.summary for item in outcomes))

		self.start_change(
			_("Applying the settings..."), "system", "quick_settings", "Windows", work, lambda _outcome: self._reload()
		)

	def _reload(self) -> None:
		text = self._status.GetValue()

		def show(state: tuple[tweaks.ExplorerOptions, list[tweaks.PowerPlan]]) -> None:
			self._options, self._plans = state
			self.set_status(text)

		self.start_read(text, lambda job: (tweaks.read_explorer(), tweaks.list_power_plans()), show)


class DnsDialog(TaskDialog):
	def __init__(self, parent: wx.Window | None, app: App) -> None:
		super().__init__(parent, app, _("DNS servers"))
		self._adapters: list[network.Adapter] = []
		self._profiles = network.dns_profiles()
		self._adapter = self.helper.addLabeledControl(_("Connection:"), wx.Choice, choices=[])
		self._adapter.Bind(wx.EVT_CHOICE, lambda _event: self._describe())
		self._profile = self.helper.addLabeledControl(
			_("DNS service:"), wx.Choice, choices=[item.name for item in self._profiles]
		)
		self._profile.SetSelection(0)
		self._apply, _reset, _refresh = self.finish(
			(_("Apply"), self._on_apply),
			(_("Reset the network..."), self._on_reset),
			(_("Refresh (F5)"), self.refresh),
		)
		self._adapter.SetFocus()
		self.refresh()

	def update_controls(self) -> None:
		self._apply.Enable(bool(self._adapters))

	def refresh(self) -> None:
		self._load(lambda: self._describe(speak=True))

	def _load(self, then) -> None:
		index = self._adapter.GetSelection()
		guid = self._adapters[index].guid if 0 <= index < len(self._adapters) else ""

		def show(adapters: list[network.Adapter]) -> None:
			self._adapters = [item for item in adapters if item.up and (item.gateways or item.physical)]
			self._adapter.Set([item.label() for item in self._adapters])
			places = [place for place, item in enumerate(self._adapters) if item.guid == guid]
			if self._adapters:
				self._adapter.SetSelection(places[0] if places else 0)
			self.update_controls()
			then()

		self.start_read(_("Reading the network settings..."), lambda job: network.list_adapters(), show)

	def _describe(self, *, speak: bool = False) -> None:
		index = self._adapter.GetSelection()
		if index == wx.NOT_FOUND:
			self.say(_("There is no active network connection."))
			return
		adapter = self._adapters[index]
		text = _("DNS servers now: {list}").format(list=", ".join(adapter.dns) or _("none"))
		for place, profile in enumerate(self._profiles):
			if (profile.ipv4 and set(profile.ipv4) <= set(adapter.dns)) or (
				not profile.ipv4 and not adapter.static_dns
			):
				self._profile.SetSelection(place)
				break
		(self.say if speak else self.set_status)(text)

	def _on_apply(self) -> None:
		adapter = self._adapters[self._adapter.GetSelection()]
		profile = self._profiles[self._profile.GetSelection()]
		self.start_change(
			_("Changing DNS: {profile}...").format(profile=profile.name),
			"network",
			"set_dns",
			f"{adapter.name}: {profile.id}",
			lambda job: network.set_dns(adapter, profile, job),
			lambda _outcome: self._load(self._describe),
		)

	def _on_reset(self) -> None:
		if self.confirm(
			_(
				"Reset the network settings of Windows (Winsock and TCP/IP)? Manual addresses will be lost, "
				"VPN programs may need to be set up again, and Windows must be restarted."
			)
		):
			self.start_change(
				_("Resetting the network..."), "network", "reset", "Winsock, TCP/IP", network.reset_stack, report=True
			)


class CleanerDialog(CheckListDialog):
	def __init__(self, parent: wx.Window | None, app: App) -> None:
		super().__init__(parent, app, _("Clean up Windows"))
		self.build_checklist(_("What to clean:"))
		self._clean, _refresh = self.finish((_("Clean..."), self._on_clean), (_("Count again (F5)"), self.refresh))
		self._status.SetFocus()
		self.refresh()

	def update_controls(self) -> None:
		super().update_controls()
		self._clean.Enable(bool(self.items))

	def refresh(self) -> None:
		self._load(silent=False)

	def _load(self, *, silent: bool) -> None:
		def show(items: list[cleaner.Category]) -> None:
			self.set_items(items, lambda item: item.selected)
			if not silent:
				total = format_size(sum(item.size for item in items))
				self.say(_("Up to {size} can be freed. Nothing has been deleted yet.").format(size=total))

		self.start_read(_("Counting files. Nothing is deleted..."), cleaner.scan, show)

	def _on_clean(self) -> None:
		chosen = self.checked
		if not chosen:
			ui.message(_("Select at least one item."))
			return
		names = "\n".join(item.label() for item in chosen)
		if not self.confirm(_("Delete these files permanently?") + f"\n\n{names}"):
			return
		self.start_change(
			_("Cleaning..."),
			"maintenance",
			"clean",
			", ".join(item.id for item in chosen),
			lambda job: cleaner.clean(chosen, job),
			lambda _outcome: self._load(silent=True),
			report=True,
		)


class IntegrityDialog(TaskDialog):
	def __init__(self, parent: wx.Window | None, app: App) -> None:
		super().__init__(parent, app, _("Check Windows system files"))
		self._modes = integrity.modes()
		self._mode = self.helper.addLabeledControl(_("Check:"), wx.Choice, choices=[item.title for item in self._modes])
		self._mode.SetSelection(0)
		self._mode.Bind(wx.EVT_CHOICE, lambda _event: self._describe())
		self.finish((_("Start"), self._on_start))
		self._describe()
		self._mode.SetFocus()

	def _describe(self) -> None:
		self.set_status(self._modes[self._mode.GetSelection()].description)

	def _on_start(self) -> None:
		mode = self._modes[self._mode.GetSelection()]
		self.start_change(
			mode.title,
			"maintenance",
			f"integrity_{mode.id}",
			"Windows",
			lambda job: integrity.run_check(mode, job),
			report=True,
		)
