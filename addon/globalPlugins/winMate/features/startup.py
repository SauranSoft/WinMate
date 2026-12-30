"""Programs that start with Windows. They are switched the way Task Manager does it, never deleted."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
import struct
import time
import uuid
import winreg

from ..core.elevation import run_elevated
from ..core.result import Outcome, Status
from ..core.tasks import Job
from ..i18n import _

_RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN32 = r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Run"
_APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved"
_STARTUP = "{B97D20BB-F46A-4C97-BA10-5E3608430854}"
_COMMON_STARTUP = "{82A5EA35-D9CD-47C5-9629-E15D2F714E6E}"


@dataclass(frozen=True)
class StartupEntry:
	name: str
	command: str
	machine: bool
	approved_key: str
	enabled: bool

	def label(self) -> str:
		scope = _("all users") if self.machine else _("current user")
		state = _("switched on") if self.enabled else _("switched off")
		return f"{self.name}, {state}, {scope}"


def _known_folder(identifier: str) -> Path | None:
	"""Ask Windows for a folder: the user may have moved it."""
	guid = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(identifier).bytes_le)
	pointer = ctypes.c_void_p()
	shell32 = ctypes.WinDLL("shell32")
	ole32 = ctypes.WinDLL("ole32")
	ole32.CoTaskMemFree.argtypes = (ctypes.c_void_p,)
	try:
		if shell32.SHGetKnownFolderPath(guid, wintypes.DWORD(0), None, ctypes.byref(pointer)):
			return None
		return Path(ctypes.wstring_at(pointer.value or 0))
	finally:
		ole32.CoTaskMemFree(pointer)


def _values(hive: int, path: str) -> dict[str, object]:
	result: dict[str, object] = {}
	try:
		with winreg.OpenKey(hive, path, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
			for index in range(winreg.QueryInfoKey(key)[1]):
				name, value, _kind = winreg.EnumValue(key, index)
				result[name] = value
	except OSError:
		pass
	return result


def is_enabled(raw: object) -> bool:
	"""An odd first byte means that the entry is switched off. No record means it is on."""
	return not (isinstance(raw, bytes) and raw and raw[0] & 1)


def approved_bytes(enabled: bool) -> bytes:
	"""Build the 12-byte record that Windows keeps: a flag and the time of switching off."""
	if enabled:
		return b"\x02" + bytes(11)
	filetime = int((time.time() + 11644473600) * 10_000_000)
	return b"\x03\x00\x00\x00" + struct.pack("<Q", filetime)


def list_entries() -> list[StartupEntry]:
	entries: list[StartupEntry] = []
	for hive, machine, run_key, approved_name in (
		(winreg.HKEY_CURRENT_USER, False, _RUN, "Run"),
		(winreg.HKEY_LOCAL_MACHINE, True, _RUN, "Run"),
		(winreg.HKEY_LOCAL_MACHINE, True, _RUN32, "Run32"),
	):
		approved_key = f"{_APPROVED}\\{approved_name}"
		approved = {name.lower(): value for name, value in _values(hive, approved_key).items()}
		for name, command in _values(hive, run_key).items():
			if name:
				entries.append(
					StartupEntry(name, str(command), machine, approved_key, is_enabled(approved.get(name.lower())))
				)
	for hive, machine, identifier in (
		(winreg.HKEY_CURRENT_USER, False, _STARTUP),
		(winreg.HKEY_LOCAL_MACHINE, True, _COMMON_STARTUP),
	):
		folder = _known_folder(identifier)
		approved_key = f"{_APPROVED}\\StartupFolder"
		approved = {name.lower(): value for name, value in _values(hive, approved_key).items()}
		try:
			files = sorted(folder.iterdir()) if folder else []
		except OSError:
			files = []
		for file in files:
			if file.name.lower() != "desktop.ini" and file.is_file():
				entries.append(
					StartupEntry(
						file.name, str(file), machine, approved_key, is_enabled(approved.get(file.name.lower()))
					)
				)
	return sorted(entries, key=lambda item: (item.machine, item.name.lower()))


def set_enabled(entry: StartupEntry, enabled: bool, job: Job) -> Outcome:
	record = approved_bytes(enabled)
	details = ""
	hive = winreg.HKEY_LOCAL_MACHINE if entry.machine else winreg.HKEY_CURRENT_USER
	if entry.machine:
		result = run_elevated(
			"startup", {"key": entry.approved_key, "name": entry.name, "bytes": list(record)}, job=job, timeout=60
		)
		details = result.error
	else:
		try:
			with winreg.CreateKeyEx(hive, entry.approved_key, 0, winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY) as key:
				winreg.SetValueEx(key, entry.name, 0, winreg.REG_BINARY, record)
		except OSError as exc:
			details = str(exc)
	actual = {name.lower(): value for name, value in _values(hive, entry.approved_key).items()}
	if is_enabled(actual.get(entry.name.lower())) != enabled:
		return Outcome(Status.FAILED, _("{name}: startup could not be changed.").format(name=entry.name), details)
	text = _("{name} will start with Windows.") if enabled else _("{name} will no longer start with Windows.")
	return Outcome(Status.OK, text.format(name=entry.name), details)
