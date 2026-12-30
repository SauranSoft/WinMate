"""Command palette: find any WinMate command by a few letters."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from gui import guiHelper
import ui
import wx

from ..i18n import _
from .base import BaseDialog


class PaletteDialog(BaseDialog):
	def __init__(self, parent: wx.Window | None, commands: Sequence, run: Callable) -> None:
		super().__init__(parent, _("Command palette"))
		self._commands = list(commands)
		self._visible = list(commands)
		self._run = run
		self._filter = self.helper.addLabeledControl(
			_("Search, then use the up and down arrows and Enter:"), wx.TextCtrl, size=self.size(560)
		)
		self._list = self.helper.addLabeledControl(
			_("Commands:"), wx.ListBox, choices=[item.label() for item in self._visible], size=self.size(560, 300)
		)
		self._list.SetSelection(0)
		row = guiHelper.ButtonHelper(wx.HORIZONTAL)
		start = row.addButton(self, id=wx.ID_OK, label=_("Run"))
		start.SetDefault()
		row.addButton(self, id=wx.ID_CANCEL, label=_("Close"))
		self.helper.addItem(row)
		self.finish_layout()
		self._filter.Bind(wx.EVT_TEXT, lambda _event: self._apply())
		self._filter.Bind(wx.EVT_KEY_DOWN, self._on_filter_key)
		self._list.Bind(wx.EVT_LISTBOX_DCLICK, lambda _event: self._start())
		start.Bind(wx.EVT_BUTTON, lambda _event: self._start())
		self.Bind(wx.EVT_BUTTON, lambda _event: self.Close(), id=wx.ID_CANCEL)
		self.Bind(wx.EVT_CLOSE, lambda _event: self.Destroy())
		self._filter.SetFocus()

	def _apply(self) -> None:
		words = self._filter.GetValue().lower().split()
		self._visible = [item for item in self._commands if all(word in item.search_text() for word in words)]
		self._list.Set([item.label() for item in self._visible])
		if self._visible:
			self._list.SetSelection(0)
			ui.message(f"{self._visible[0].label()}, " + _("1 of {count}").format(count=len(self._visible)))
		else:
			ui.message(_("No commands found."))

	def _on_filter_key(self, event: wx.KeyEvent) -> None:
		step = {wx.WXK_DOWN: 1, wx.WXK_UP: -1}.get(event.GetKeyCode())
		if step is None or not self._visible:
			event.Skip()
			return
		index = max(0, min(len(self._visible) - 1, self._list.GetSelection() + step))
		self._list.SetSelection(index)
		ui.message(self._visible[index].label())

	def _start(self) -> None:
		index = self._list.GetSelection()
		if 0 <= index < len(self._visible):
			command = self._visible[index]
			self.Close()
			wx.CallAfter(self._run, command)
