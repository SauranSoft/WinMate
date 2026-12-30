"""Explorer options, power plans and a read-only check of PATH."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import os
import uuid
import winreg

from ..core.result import Outcome, Status, WinMateError
from ..core.security import check_guid
from ..core.tasks import Job
from ..i18n import _

_EXPLORER = r"Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced"
_powrprof = ctypes.WinDLL("powrprof")
_kernel32 = ctypes.WinDLL("kernel32")
_kernel32.LocalFree.argtypes = (ctypes.c_void_p,)
_Guid = ctypes.c_byte * 16


@dataclass(frozen=True)
class ExplorerOptions:
	show_extensions: bool
	show_hidden: bool


@dataclass(frozen=True)
class PowerPlan:
	guid: str
	name: str
	active: bool


@dataclass(frozen=True)
class PathEntry:
	value: str
	expanded: str
	machine: bool
	exists: bool
	duplicate: bool


def read_explorer() -> ExplorerOptions:
	values = {"HideFileExt": 1, "Hidden": 2}
	try:
		with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _EXPLORER) as key:
			for name in values:
				try:
					values[name] = int(winreg.QueryValueEx(key, name)[0])
				except (OSError, ValueError, TypeError):
					pass
	except OSError:
		pass
	return ExplorerOptions(values["HideFileExt"] == 0, values["Hidden"] == 1)


def write_explorer(options: ExplorerOptions, job: Job) -> Outcome:
	try:
		with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _EXPLORER, 0, winreg.KEY_SET_VALUE) as key:
			winreg.SetValueEx(key, "HideFileExt", 0, winreg.REG_DWORD, 0 if options.show_extensions else 1)
			winreg.SetValueEx(key, "Hidden", 0, winreg.REG_DWORD, 1 if options.show_hidden else 2)
	except OSError as exc:
		return Outcome(Status.FAILED, _("Explorer options could not be saved."), str(exc))
	# Tell Explorer that file associations and view options have changed.
	ctypes.WinDLL("shell32").SHChangeNotify(0x08000000, 0, None, None)
	ctypes.WinDLL("user32").SendNotifyMessageW(wintypes.HWND(0xFFFF), 0x001A, 0, ctypes.c_wchar_p(None))
	return Outcome(Status.OK, _("Explorer options saved. Press F5 in open folders to see the change."))


def _guid_text(raw) -> str:
	return str(uuid.UUID(bytes_le=bytes(raw)))


def _plan_name(raw) -> str:
	size = wintypes.DWORD(1024)
	buffer = ctypes.create_unicode_buffer(512)
	if _powrprof.PowerReadFriendlyName(None, raw, None, None, buffer, ctypes.byref(size)) == 0 and buffer.value:
		return buffer.value
	return _guid_text(raw)


def _active_plan() -> str:
	pointer = ctypes.POINTER(_Guid)()
	if _powrprof.PowerGetActiveScheme(None, ctypes.byref(pointer)) != 0:
		return ""
	try:
		return _guid_text(pointer.contents)
	finally:
		_kernel32.LocalFree(pointer)


def list_power_plans() -> list[PowerPlan]:
	active = _active_plan()
	plans: list[PowerPlan] = []
	for index in range(64):
		raw = _Guid()
		size = wintypes.DWORD(16)
		if _powrprof.PowerEnumerate(None, None, None, 16, index, ctypes.byref(raw), ctypes.byref(size)) != 0:
			break
		guid = _guid_text(raw)
		plans.append(PowerPlan(guid, _plan_name(raw), guid == active))
	return plans


def set_power_plan(plan: PowerPlan, job: Job) -> Outcome:
	raw = _Guid.from_buffer_copy(uuid.UUID(check_guid(plan.guid)).bytes_le)
	code = _powrprof.PowerSetActiveScheme(None, ctypes.byref(raw))
	if code == 0 and _active_plan() == plan.guid:
		return Outcome(Status.OK, _("Power plan: {name}.").format(name=plan.name))
	return Outcome(Status.FAILED, _("The power plan could not be changed."), ctypes.FormatError(code), code=code)


def active_power_plan_name() -> str:
	return next((plan.name for plan in list_power_plans() if plan.active), "")


def analyze_path(machine: str, user: str) -> list[PathEntry]:
	entries: list[PathEntry] = []
	seen: set[str] = set()
	for text, is_machine in ((machine, True), (user, False)):
		for part in text.split(";"):
			value = part.strip().strip('"')
			if not value:
				continue
			expanded = os.path.expandvars(value)
			normalized = os.path.normcase(os.path.normpath(expanded))
			entries.append(PathEntry(value, expanded, is_machine, os.path.isdir(expanded), normalized in seen))
			seen.add(normalized)
	return entries


def _read_path(hive: int, key_path: str) -> str:
	try:
		with winreg.OpenKey(hive, key_path) as key:
			return str(winreg.QueryValueEx(key, "Path")[0])
	except OSError:
		return ""


def path_report(job: Job) -> str:
	entries = analyze_path(
		_read_path(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
		_read_path(winreg.HKEY_CURRENT_USER, "Environment"),
	)
	if not entries:
		raise WinMateError(_("The PATH variable could not be read."))
	lines = [
		_("Folders in PATH: {total}. Missing: {missing}. Repeated: {repeated}.").format(
			total=len(entries),
			missing=sum(not item.exists for item in entries),
			repeated=sum(item.duplicate for item in entries),
		),
		_("This report changes nothing."),
		"",
	]
	for item in entries:
		marks = [_("all users") if item.machine else _("current user")]
		if not item.exists:
			marks.append(_("folder not found"))
		if item.duplicate:
			marks.append(_("repeated"))
		lines.append(f"{item.expanded} ({', '.join(marks)})")
	return "\n".join(lines)
