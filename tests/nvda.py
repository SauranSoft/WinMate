"""Minimal stand-ins for the NVDA modules that WinMate uses. Import this before the add-on."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import types

ROOT = Path(__file__).resolve().parent.parent
ADDON = ROOT / "addon"
PLUGIN = ADDON / "globalPlugins" / "winMate"
sys.dont_write_bytecode = True

spoken: list[str] = []
beeps: list[tuple] = []


def _module(name: str, **members) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(members)
	sys.modules[name] = module
	parent, _dot, child = name.rpartition(".")
	if parent:
		setattr(sys.modules[parent], child, module)
	return module


class _GlobalPluginBase:
	def __init__(self) -> None:
		pass

	def terminate(self) -> None:
		pass


def _script(description="", category=None, gesture=None, gestures=None, speakOnDemand=False, **_other):
	def decorate(function):
		function.__doc__ = description
		return function

	return decorate


class _Action:
	def __init__(self) -> None:
		self.handlers: list = []

	def register(self, handler) -> None:
		self.handlers.append(handler)

	def unregister(self, handler) -> None:
		self.handlers.remove(handler)


class _Conf(dict):
	"""Behaves like config.conf: defaults come from the specification."""

	def __init__(self) -> None:
		super().__init__()
		self.spec: dict = {}

	def __missing__(self, section: str) -> dict:
		values = {}
		for key, text in self.spec[section].items():
			raw = text.rsplit("default=", 1)[1].rstrip(")").strip("'")
			values[key] = {"True": True, "False": False}.get(raw, int(raw) if raw.isdigit() else raw)
		self[section] = values
		return values


def install(*, secure: bool = False) -> None:
	"""Register the stand-ins. The user configuration is a new temporary folder."""
	if "globalVars" in sys.modules:
		sys.modules["globalVars"].appArgs.secure = secure
		return
	folder = tempfile.mkdtemp(prefix="WinMateTest-")
	_module("globalVars", appArgs=types.SimpleNamespace(secure=secure, configPath=folder))
	_module("globalPluginHandler", GlobalPlugin=_GlobalPluginBase)
	_module("scriptHandler", script=_script)
	_module("config", conf=_Conf())
	_module("languageHandler", getLanguage=lambda: "ru")
	_module("ui", message=lambda text, *args, **kwargs: spoken.append(text))
	_module("tones", beep=lambda *args, **kwargs: beeps.append((args, kwargs)))
	_module("core", postNvdaStartup=_Action())
	_module(
		"addonHandler",
		getCodeAddon=lambda: types.SimpleNamespace(
			manifest={"version": "1.1.1"}, getDocFilePath=lambda: "", path=str(ADDON)
		),
	)
	_module("api", copyToClip=lambda text, notify=False: True)
	_install_gui()
	package = types.ModuleType("globalPlugins")
	package.__path__ = [str(ADDON / "globalPlugins")]
	sys.modules["globalPlugins"] = package


def _install_gui() -> None:
	try:
		import wx
	except ImportError:
		return

	class ButtonHelper:
		def __init__(self, orientation) -> None:
			self.sizer = wx.BoxSizer(orientation)

		def addButton(self, *args, **kwargs):
			button = wx.Button(*args, **kwargs)
			self.sizer.Add(button)
			return button

	class BoxSizerHelper:
		def __init__(self, parent, orientation=None, sizer=None) -> None:
			self._parent = parent
			self.sizer = sizer or wx.BoxSizer(orientation)

		def addItem(self, item, **kwargs):
			self.sizer.Add(item.sizer if isinstance(item, ButtonHelper) else item, **kwargs)
			return item

		def addLabeledControl(self, label, control, **kwargs):
			self.sizer.Add(wx.StaticText(self._parent, label=label))
			return self.addItem(control(self._parent, **kwargs))

	class SettingsPanel(wx.Panel):
		def __init__(self, parent) -> None:
			super().__init__(parent)
			sizer = wx.BoxSizer(wx.VERTICAL)
			self.makeSettings(sizer)
			self.SetSizer(sizer)

	_module("gui")
	_module("gui.guiHelper", BoxSizerHelper=BoxSizerHelper, ButtonHelper=ButtonHelper, BORDER_FOR_DIALOGS=10)
	_module("gui.nvdaControls", CustomCheckListBox=wx.CheckListBox, SelectOnFocusSpinCtrl=wx.SpinCtrl)
	_module(
		"gui.settingsDialogs", SettingsPanel=SettingsPanel, NVDASettingsDialog=types.SimpleNamespace(categoryClasses=[])
	)


def make_main_frame():
	"""Create a hidden main window with a Tools menu, as NVDA has."""
	import wx

	frame = wx.Frame(None)
	frame.prePopup = frame.postPopup = lambda: None
	frame.sysTrayIcon = types.SimpleNamespace(toolsMenu=wx.Menu(), Bind=frame.Bind)
	sys.modules["gui"].mainFrame = frame
	return frame
