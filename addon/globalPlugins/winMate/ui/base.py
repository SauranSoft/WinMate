"""Building blocks of all WinMate windows.

The rules that keep NVDA quiet and responsive are applied here once:

* nothing slow runs on the GUI thread;
* quick operations do not touch the focus, so NVDA does not repeat what the user already knows;
* the status is a read-only field: it can be reviewed at any time and is not spoken by itself;
* reports do not pop up over another program, they wait until the user returns.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
import ctypes
from typing import Any

import api
from gui import guiHelper, nvdaControls
import ui
import wx

from ..app import App, describe_error
from ..core.progress import Feedback, Progress
from ..core.result import BusyError, OperationCancelled, Outcome, Status
from ..core.tasks import Job
from ..i18n import _

BUSY_DELAY_MS = 400
_LABELLED = (wx.TextCtrl, wx.ListBox, wx.Choice, wx.SpinCtrl)


class ProgressBar(wx.Window):
	"""A bar for sighted people. NVDA would beep for a native one on top of WinMate's own tones."""

	def __init__(self, parent: wx.Window) -> None:
		super().__init__(parent, style=wx.BORDER_SIMPLE)
		self.SetMinSize(parent.FromDIP(wx.Size(400, 14)))
		self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
		self._percent = 0
		self.Bind(wx.EVT_PAINT, self._on_paint)

	def AcceptsFocus(self) -> bool:
		return False

	def show(self, percent: int | None) -> None:
		if (percent or 0) != self._percent:
			self._percent = percent or 0
			self.Refresh()

	def _on_paint(self, _event: wx.PaintEvent) -> None:
		dc = wx.AutoBufferedPaintDC(self)
		dc.SetBackground(wx.Brush(wx.SystemSettings.GetColour(wx.SYS_COLOUR_WINDOW)))
		dc.Clear()
		width, height = self.GetClientSize()
		dc.SetPen(wx.TRANSPARENT_PEN)
		dc.SetBrush(wx.Brush(wx.SystemSettings.GetColour(wx.SYS_COLOUR_HIGHLIGHT)))
		dc.DrawRectangle(0, 0, width * self._percent // 100, height)


def assign_access_keys(window: wx.Window) -> None:
	"""Give every labelled control its own Alt+letter in whatever language the labels are.

	Letters that begin a word come first. Text in brackets, such as (F5), is never used.
	"""
	children = list(window.GetChildren())
	used: set[str] = set()
	for place, child in enumerate(children):
		following = children[place + 1] if place + 1 < len(children) else None
		is_label = isinstance(child, wx.StaticText) and isinstance(following, _LABELLED)
		if not is_label and not isinstance(child, (wx.Button, wx.CheckBox)):
			continue
		if child.GetId() in (wx.ID_OK, wx.ID_CANCEL):
			continue
		text = child.GetLabel().replace("&", "")
		usable = text.partition("(")[0]
		places = [index for index, char in enumerate(usable) if char.isalpha()]
		places.sort(key=lambda index: (index > 0 and usable[index - 1].isalpha(), index))
		for index in places:
			letter = usable[index].lower()
			if letter not in used:
				used.add(letter)
				child.SetLabel(f"{text[:index]}&{text[index:]}")
				break


class BaseDialog(wx.Dialog):
	"""A resizable window with NVDA's standard spacing and a row of buttons."""

	def __init__(self, parent: wx.Window | None, title: str) -> None:
		super().__init__(parent, title=f"{title} - WinMate", style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
		self.helper = guiHelper.BoxSizerHelper(self, orientation=wx.VERTICAL)

	def size(self, width: int, height: int = -1) -> wx.Size:
		return self.FromDIP(wx.Size(width, height))

	@property
	def in_front(self) -> bool:
		"""Return True if the user is working in this window right now."""
		return ctypes.windll.user32.GetForegroundWindow() == self.GetHandle()

	def add_buttons(self, *buttons: tuple[str, Callable[[], None]]) -> list[wx.Button]:
		row = guiHelper.ButtonHelper(wx.HORIZONTAL)
		created = []
		for label, handler in buttons:
			button = row.addButton(self, label=label)
			button.Bind(wx.EVT_BUTTON, lambda _event, call=handler: call())
			created.append(button)
		self.helper.addItem(row)
		return created

	def finish_layout(self) -> None:
		assign_access_keys(self)
		outer = wx.BoxSizer(wx.VERTICAL)
		outer.Add(self.helper.sizer, border=guiHelper.BORDER_FOR_DIALOGS, flag=wx.ALL | wx.EXPAND, proportion=1)
		self.SetSizerAndFit(outer)
		self.CentreOnScreen()

	def confirm(self, question: str) -> bool:
		"""Ask a yes or no question. No is the default answer."""
		return (
			wx.MessageBox(question, _("Confirmation") + " - WinMate", wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING, self)
			== wx.YES
		)


class ReportDialog(BaseDialog):
	"""Read-only text that can be reviewed line by line and copied."""

	def __init__(self, parent: wx.Window | None, title: str, text: str) -> None:
		super().__init__(parent, title)
		self._text = self.helper.addLabeledControl(
			_("Report:"),
			wx.TextCtrl,
			value=text,
			style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_RICH2,
			size=self.size(640, 340),
		)
		self.add_buttons((_("Copy"), self._copy))
		close = self.helper.addItem(wx.Button(self, id=wx.ID_CANCEL, label=_("Close")))
		close.SetDefault()
		self.finish_layout()
		self._text.SetInsertionPoint(0)
		self._text.SetFocus()

	def _copy(self) -> None:
		ok = api.copyToClip(self._text.GetValue())
		ui.message(_("Copied.") if ok else _("The text could not be copied."))


class TaskDialog(BaseDialog):
	"""A window that runs jobs. Subclasses add controls and call ``start_read`` or ``start_change``."""

	def __init__(self, parent: wx.Window | None, app: App, title: str) -> None:
		super().__init__(parent, title)
		self.app = app
		self._job: Job | None = None
		self._feedback: Feedback | None = None
		self._focus_before: wx.Window | None = None
		self._shown_busy = False
		self._pending_report: tuple[str, str] | None = None
		self._controls: list[wx.Window] = []
		# The only control besides Cancel that works during a job, and only in queues.
		self.skip_button: wx.Button | None = None
		self._timers: list[wx.Timer] = []
		self._ticker = self.make_timer(lambda: self._feedback and self._feedback.tick())
		self._busy_timer = self.make_timer(self._show_busy)
		self._generation = 0
		self._polling = False
		self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
		self.Bind(wx.EVT_CLOSE, self._on_close)
		self.Bind(wx.EVT_ACTIVATE, self._on_activate)
		self.Bind(wx.EVT_WINDOW_DESTROY, self._on_destroy)

	def make_timer(self, handler: Callable[[], Any]) -> wx.Timer:
		"""Create a timer that never outlives the window.

		A running timer whose window has been destroyed makes wxWidgets use freed memory, which
		closes the whole of NVDA.
		"""
		timer = wx.Timer(self)
		self.Bind(wx.EVT_TIMER, lambda _event: handler(), timer)
		self._timers.append(timer)
		return timer

	def _stop_timers(self) -> None:
		for timer in self._timers:
			timer.Stop()

	def Destroy(self) -> bool:
		self._stop_timers()
		return super().Destroy()

	# Construction

	def finish(self, *buttons: tuple[str, Callable[[], None]]) -> list[wx.Button]:
		"""Add the status, the progress bar, the given buttons and Close."""
		self._controls = [
			child
			for child in self.GetChildren()
			if not isinstance(child, wx.StaticText) and child is not self.skip_button
		]
		self._status = self.helper.addLabeledControl(
			_("Status:"), wx.TextCtrl, value=_("Ready."), style=wx.TE_READONLY, size=self.size(640)
		)
		self._bar = self.helper.addItem(ProgressBar(self), flag=wx.EXPAND)
		row = guiHelper.ButtonHelper(wx.HORIZONTAL)
		created = []
		for label, handler in buttons:
			button = row.addButton(self, label=label)
			button.Bind(wx.EVT_BUTTON, lambda _event, call=handler: call())
			created.append(button)
		self._controls += created
		self._close = row.addButton(self, id=wx.ID_CANCEL, label=_("Close"))
		self._close.Bind(wx.EVT_BUTTON, lambda _event: self._cancel_or_close())
		self.helper.addItem(row)
		self.SetEscapeId(wx.ID_CANCEL)
		self.finish_layout()
		return created

	# To be overridden

	def refresh(self) -> None:
		"""Reload the data. Called for F5 and after a change."""

	def update_controls(self) -> None:
		"""Enable and disable buttons according to the selection."""

	def current_target(self) -> wx.Window | None:
		"""Return the control that should have the focus when the window becomes ready."""
		return None

	# State

	@property
	def busy(self) -> bool:
		return self._job is not None

	def set_status(self, text: str) -> None:
		if self._status.GetValue() != text:
			self._status.ChangeValue(text)

	def say(self, text: str) -> None:
		self.set_status(text)
		ui.message(text)

	# Jobs

	def start_read(self, message: str, work: Callable[[Job], Any], done: Callable[[Any], None]) -> bool:
		"""Load data. Other windows can work at the same time."""
		return self._start(message, work, done, exclusive=False)

	def start_change(
		self,
		message: str,
		module: str,
		action: str,
		target: str,
		work: Callable[[Job], Outcome],
		done: Callable[[Outcome], None] | None = None,
		*,
		report: bool = False,
	) -> bool:
		"""Change something in the system, one operation at a time, with a record in the history."""

		def finished(outcome: Outcome) -> None:
			if outcome.cancelled or self._feedback is None:
				pass
			else:
				self._feedback.finish(outcome.ok)
			self.say(outcome.summary)
			if done is not None:
				done(outcome)
			if (report and outcome.details) or outcome.status is Status.FAILED:
				self.show_report(self.GetTitle().removesuffix(" - WinMate"), outcome.report)

		started = self._start(message, self.app.change(module, action, target, work), finished, exclusive=True)
		if started:
			self.app.announce(message)
		return started

	def _start(self, message: str, work: Callable[[Job], Any], done: Callable[[Any], None], *, exclusive: bool) -> bool:
		if self.busy:
			return False

		def finished(result: Any, error: BaseException | None) -> None:
			if not self:
				return
			self._leave_busy()
			if error is None:
				done(result)
			else:
				self._show_error(error)

		self._feedback = self.app.feedback()
		self._generation += 1
		try:
			self._job = self.app.tasks.start(
				work, finished, exclusive=exclusive, window=self.GetHandle(), on_progress=self._on_progress
			)
		except BusyError as exc:
			self.say(exc.message)
			return False
		self.set_status(message)
		self._ticker.Start(1000)
		if exclusive:
			self._show_busy()
		else:
			# A list that loads at once should not make the focus jump.
			self._busy_timer.StartOnce(BUSY_DELAY_MS)
		return True

	def poll(self, work: Callable[[], Any], done: Callable[[Any], None]) -> None:
		"""Refresh quietly while the user works in this window. It never delays or replaces a job."""
		if self.busy or self._polling or not self.in_front:
			return
		self._polling = True
		generation = self._generation

		def finished(result: Any, error: BaseException | None) -> None:
			if not self:
				return
			self._polling = False
			# Data read before a later change would show the old state again.
			if error is None and generation == self._generation:
				done(result)

		self.app.tasks.start(lambda _job: work(), finished)

	def _show_busy(self) -> None:
		if not self.busy or self._shown_busy:
			return
		self._shown_busy = True
		focus = wx.Window.FindFocus()
		self._focus_before = focus if focus is not None and focus.GetTopLevelParent() is self else None
		self._close.SetLabel(_("Cancel"))
		if self._focus_before in self._controls:
			self._close.SetFocus()
		for control in self._controls:
			control.Disable()

	def _leave_busy(self) -> None:
		self._job = None
		self._ticker.Stop()
		self._busy_timer.Stop()
		self._bar.show(None)
		if not self._shown_busy:
			self.update_controls()
			return
		self._shown_busy = False
		self._close.SetLabel(_("Close"))
		self._close.Enable()
		for control in self._controls:
			control.Enable()
		self.update_controls()
		target = self._focus_before if self._focus_before and self._focus_before.IsEnabled() else self.current_target()
		if self.in_front and target and wx.Window.FindFocus() in (None, self, self._close):
			target.SetFocus()

	def _on_progress(self, progress: Progress) -> None:
		if not self or not self.busy:
			return
		self.set_status(progress.status_line())
		self._bar.show(progress.percent)
		if progress.announce:
			ui.message(progress.message)
		if self._feedback is not None:
			self._feedback.handle(progress)

	def _show_error(self, error: BaseException) -> None:
		message, details = describe_error(error)
		self.say(message)
		if details and not isinstance(error, OperationCancelled):
			self.show_report(_("Error"), f"{message}\n\n{details}")

	def show_report(self, title: str, text: str) -> None:
		"""Show a report now, or when the user comes back to this window."""
		if self.in_front:
			with ReportDialog(self, title, text) as dialog:
				dialog.ShowModal()
		else:
			self._pending_report = (title, text)

	# Events

	def _on_destroy(self, event: wx.WindowDestroyEvent) -> None:
		if event.GetEventObject() is self:
			self._stop_timers()
		event.Skip()

	def _on_activate(self, event: wx.ActivateEvent) -> None:
		event.Skip()
		if event.GetActive() and self._pending_report is not None:
			report, self._pending_report = self._pending_report, None
			wx.CallAfter(lambda: self and self.show_report(*report))

	def _on_key(self, event: wx.KeyEvent) -> None:
		if event.HasAnyModifiers():
			event.Skip()
		elif event.GetKeyCode() == wx.WXK_F2:
			ui.message(self.app.tracker.spoken() if self.busy else self._status.GetValue())
		elif event.GetKeyCode() == wx.WXK_F5:
			if not self.busy:
				self.refresh()
		else:
			event.Skip()

	def _cancel_or_close(self) -> None:
		if self._job is None:
			self.Close()
		elif not self._job.cancelled:
			self._job.cancel()
			self.say(_("Cancelling..."))

	def _on_close(self, _event: wx.CloseEvent) -> None:
		if self._job is not None:
			self._job.cancel()
		self.Destroy()


class ListDialog(TaskDialog):
	"""A window with a filter, a list and actions for the selected item.

	Items need a ``label()``; ``key(item)`` identifies an item between refreshes.
	"""

	def build_list(self, label: str, *, filter_label: str = "") -> None:
		self.items: list[Any] = []
		self.visible: list[Any] = []
		self._labels: list[str] = []
		self.filter: wx.TextCtrl | None = None
		if filter_label:
			self.filter = self.helper.addLabeledControl(filter_label, wx.TextCtrl, size=self.size(640))
			self.filter.Bind(wx.EVT_TEXT, lambda _event: self._on_filter())
			self.filter.Bind(wx.EVT_KEY_DOWN, self._on_filter_key)
		self.list = self.helper.addLabeledControl(label, wx.ListBox, size=self.size(640, 260))
		self.list.Bind(wx.EVT_LISTBOX, lambda _event: self.update_controls())

	def key(self, item: Any) -> Any:
		return item.id

	def accepts(self, item: Any) -> bool:
		"""Additional filter for subclasses."""
		return True

	def current_target(self) -> wx.Window | None:
		return self.list

	@property
	def selected(self) -> Any | None:
		index = self.list.GetSelection()
		return self.visible[index] if 0 <= index < len(self.visible) else None

	def line(self, item: Any) -> str:
		return item.label()

	def set_items(self, items: Sequence[Any]) -> None:
		self.items = list(items)
		self.apply_filter()

	def apply_filter(self) -> None:
		"""Show matching items. The selection stays on the same item, unchanged lines are not redrawn."""
		current = self.selected
		selected_key = self.key(current) if current is not None else None
		index = max(0, self.list.GetSelection())
		words = self.filter.GetValue().lower().split() if self.filter else []
		pairs = [(item, self.line(item)) for item in self.items if self.accepts(item)]
		if words:
			pairs = [pair for pair in pairs if all(word in self.search_text(pair[0]) for word in words)]
		self.visible = [item for item, _label in pairs]
		labels = [label for _item, label in pairs]
		if labels != self._labels:
			if len(labels) == len(self._labels):
				for place, (old, new) in enumerate(zip(self._labels, labels, strict=True)):
					if old != new:
						self.list.SetString(place, new)
			else:
				self.list.Set(labels)
			self._labels = labels
		if labels:
			keys = [self.key(item) for item in self.visible]
			target = keys.index(selected_key) if selected_key in keys else min(index, len(keys) - 1)
			if self.list.GetSelection() != target:
				self.list.SetSelection(target)
		self.update_controls()

	def search_text(self, item: Any) -> str:
		return self.line(item).lower()

	def _on_filter(self) -> None:
		self.apply_filter()
		self.set_status(_("Shown: {shown} of {total}.").format(shown=len(self.visible), total=len(self.items)))

	def _on_filter_key(self, event: wx.KeyEvent) -> None:
		if event.GetKeyCode() == wx.WXK_DOWN and self.visible:
			self.list.SetFocus()
		else:
			event.Skip()


class CheckList(nvdaControls.CustomCheckListBox):
	"""NVDA asks about a line that has just disappeared, and wxWidgets answers with an error."""

	def IsChecked(self, item: int) -> bool:
		return 0 <= item < self.GetCount() and super().IsChecked(item)

	def IsSelected(self, item: int) -> bool:
		return 0 <= item < self.GetCount() and super().IsSelected(item)


class CheckListDialog(TaskDialog):
	"""A window with a list of check boxes."""

	def build_checklist(self, label: str) -> None:
		self.items: list[Any] = []
		self.list = self.helper.addLabeledControl(label, CheckList, size=self.size(640, 260))
		self.add_buttons((_("Select all"), self.select_all), (_("Select none"), self.select_none))

	def current_target(self) -> wx.Window | None:
		return self.list if self.items else self._status

	def update_controls(self) -> None:
		# An empty list has nothing to read.
		if not self.items and self.list.HasFocus():
			self._status.SetFocus()
		self.list.Enable(bool(self.items))

	def may_select_all(self, item: Any) -> bool:
		return True

	def set_items(self, items: Sequence[Any], checked: Callable[[Any], bool]) -> None:
		self.items = list(items)
		self.list.Set([item.label() for item in self.items])
		self.list.SetCheckedItems([index for index, item in enumerate(self.items) if checked(item)])
		if self.items:
			self.list.SetSelection(0)
		self.update_controls()
		if self.items and self._status.HasFocus():
			self.list.SetFocus()

	@property
	def checked(self) -> list[Any]:
		return [self.items[index] for index in self.list.GetCheckedItems()]

	def select_all(self) -> None:
		chosen = [index for index, item in enumerate(self.items) if self.may_select_all(item)]
		self.list.SetCheckedItems(chosen)
		ui.message(_("Selected: {count}.").format(count=len(chosen)))

	def select_none(self) -> None:
		self.list.SetCheckedItems([])
		ui.message(_("Nothing is selected."))
