"""Applications and background processes: listing, polite closing and forced termination."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import time

from ..core.elevation import run_elevated
from ..core.result import Outcome, Status, WinMateError
from ..core.security import is_protected_process, system_root
from ..core.tasks import Job
from ..core.text import format_size
from ..i18n import _

_TERMINATE = 0x0001
_QUERY_LIMITED = 0x1000
_SYNCHRONIZE = 0x100000
_STILL_THERE = 0x102
_WM_CLOSE = 0x0010
# Their windows belong to other programs or to the shell.
_WINDOW_HOSTS = ("explorer.exe", "applicationframehost.exe")

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
_kernel32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
_kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
_kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4)
_kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
_wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
_user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_user32.GetWindow.restype = wintypes.HWND
_user32.GetWindow.argtypes = (wintypes.HWND, wintypes.UINT)
_EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


class _ProcessInfoEx(ctypes.Structure):
	_fields_ = [
		("SessionId", wintypes.DWORD),
		("ProcessId", wintypes.DWORD),
		("pProcessName", wintypes.LPWSTR),
		("pUserSid", ctypes.c_void_p),
		("NumberOfThreads", wintypes.DWORD),
		("HandleCount", wintypes.DWORD),
		("PagefileUsage", wintypes.DWORD),
		("PeakPagefileUsage", wintypes.DWORD),
		("WorkingSetSize", wintypes.DWORD),
		("PeakWorkingSetSize", wintypes.DWORD),
		("UserTime", wintypes.LARGE_INTEGER),
		("KernelTime", wintypes.LARGE_INTEGER),
	]


class _ProcessEntry(ctypes.Structure):
	_fields_ = [
		("dwSize", wintypes.DWORD),
		("cntUsage", wintypes.DWORD),
		("th32ProcessID", wintypes.DWORD),
		("th32DefaultHeapID", ctypes.c_size_t),
		("th32ModuleID", wintypes.DWORD),
		("cntThreads", wintypes.DWORD),
		("th32ParentProcessID", wintypes.DWORD),
		("pcPriClassBase", ctypes.c_long),
		("dwFlags", wintypes.DWORD),
		("szExeFile", wintypes.WCHAR * 260),
	]


@dataclass(frozen=True)
class ProcessInfo:
	pid: int
	parent: int
	name: str
	memory: int
	session: int


@dataclass(frozen=True)
class AppGroup:
	"""All processes of one program, the way Task Manager groups them."""

	name: str
	title: str
	processes: tuple[ProcessInfo, ...]
	protected: bool

	@property
	def key(self) -> str:
		return self.name.lower()

	@property
	def memory(self) -> int:
		return sum(item.memory for item in self.processes)

	@property
	def has_window(self) -> bool:
		return bool(self.title)

	def label(self) -> str:
		parts = [f"{self.title} ({self.name})" if self.title else self.name, format_size(self.memory)]
		if len(self.processes) > 1:
			parts.append(_("processes: {count}").format(count=len(self.processes)))
		if not self.title:
			parts.append(_("background"))
		if self.protected:
			parts.append(_("protected"))
		return ", ".join(parts)


def _parents() -> dict[int, int]:
	snapshot = _kernel32.CreateToolhelp32Snapshot(0x2, 0)
	if snapshot in (None, wintypes.HANDLE(-1).value):
		return {}
	entry = _ProcessEntry()
	entry.dwSize = ctypes.sizeof(entry)
	result: dict[int, int] = {}
	try:
		found = _kernel32.Process32FirstW(wintypes.HANDLE(snapshot), ctypes.byref(entry))
		while found:
			result[entry.th32ProcessID] = entry.th32ParentProcessID
			found = _kernel32.Process32NextW(wintypes.HANDLE(snapshot), ctypes.byref(entry))
	finally:
		_kernel32.CloseHandle(snapshot)
	return result


def list_processes() -> list[ProcessInfo]:
	"""Return every process. A failure is reported, never shown as an empty list."""
	level = wintypes.DWORD(1)
	buffer = ctypes.POINTER(_ProcessInfoEx)()
	count = wintypes.DWORD()
	if not _wtsapi32.WTSEnumerateProcessesExW(
		None, ctypes.byref(level), 0xFFFFFFFE, ctypes.byref(buffer), ctypes.byref(count)
	):
		raise WinMateError(
			_("Windows did not return the list of processes."), ctypes.FormatError(ctypes.get_last_error())
		)
	parents = _parents()
	try:
		return [
			ProcessInfo(
				pid=item.ProcessId,
				parent=parents.get(item.ProcessId, 0),
				name=item.pProcessName or "",
				memory=item.WorkingSetSize,
				session=item.SessionId,
			)
			for item in buffer[: count.value]
			if item.ProcessId
		]
	finally:
		_wtsapi32.WTSFreeMemoryExW(1, buffer, count)


def _windows() -> dict[int, list[tuple[int, str]]]:
	"""Return visible top-level windows with a title, by process ID."""
	result: dict[int, list[tuple[int, str]]] = {}

	def visit(handle: int, _param: int) -> bool:
		if _user32.IsWindowVisible(wintypes.HWND(handle)) and not _user32.GetWindow(handle, 4):
			text = ctypes.create_unicode_buffer(256)
			_user32.GetWindowTextW(handle, text, 256)
			if text.value.strip():
				pid = wintypes.DWORD()
				_user32.GetWindowThreadProcessId(wintypes.HWND(handle), ctypes.byref(pid))
				result.setdefault(pid.value, []).append((handle, text.value.strip()))
		return True

	_user32.EnumWindows(_EnumWindowsProc(visit), 0)
	return result


def _current_session() -> int:
	session = wintypes.DWORD()
	_kernel32.ProcessIdToSessionId(_kernel32.GetCurrentProcessId(), ctypes.byref(session))
	return session.value


def list_apps() -> list[AppGroup]:
	"""Group the processes of the current user session: programs with windows first, then by memory."""
	windows = _windows()
	session = _current_session()
	groups: dict[str, list[ProcessInfo]] = {}
	for item in list_processes():
		if item.session == session and item.name:
			groups.setdefault(item.name.lower(), []).append(item)
	apps = []
	for items in groups.values():
		titles = [title for item in items for _handle, title in windows.get(item.pid, [])]
		name = items[0].name
		title = "" if name.lower() in _WINDOW_HOSTS else (titles[0] if titles else "")
		protected = any(is_protected_process(item.name, item.pid) for item in items)
		apps.append(AppGroup(name, title, tuple(items), protected))
	apps.sort(key=lambda app: (not app.has_window, -app.memory, app.key))
	return apps


def refreshed(app: AppGroup) -> AppGroup | None:
	"""Return the program as it is now. It may have restarted since the list was read."""
	return next((item for item in list_apps() if item.key == app.key), None)


def _with_children(roots: tuple[ProcessInfo, ...], everything: list[ProcessInfo]) -> list[ProcessInfo]:
	"""Return the processes and their descendants, leaving out protected branches.

	Windows reuses process IDs, so a child counts only if it is younger than its parent.
	"""
	children: dict[int, list[ProcessInfo]] = {}
	for item in everything:
		children.setdefault(item.parent, []).append(item)
	alive = {item.pid: item for item in everything}
	found: dict[int, ProcessInfo] = {}
	stack = [alive[item.pid] for item in roots if item.pid in alive and alive[item.pid].name == item.name]
	while stack:
		item = stack.pop()
		if item.pid in found or is_protected_process(item.name, item.pid):
			continue
		found[item.pid] = item
		born = _process_created(item.pid)
		stack.extend(child for child in children.get(item.pid, []) if 0 < born <= _process_created(child.pid))
	return list(found.values())


def _creation_time(handle: int) -> int:
	times = [wintypes.FILETIME() for _index in range(4)]
	if not _kernel32.GetProcessTimes(handle, *map(ctypes.byref, times)):
		return 0
	return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime


def _process_created(pid: int) -> int:
	handle = _kernel32.OpenProcess(_QUERY_LIMITED, False, pid)
	if not handle:
		return 0
	try:
		return _creation_time(handle)
	finally:
		_kernel32.CloseHandle(handle)


def close_app(app: AppGroup, job: Job) -> Outcome:
	"""Ask the windows of a program to close. The program may ask to save documents."""
	pids = {item.pid for item in app.processes}
	handles = [handle for pid, items in _windows().items() if pid in pids for handle, _title in items]
	if not handles:
		return Outcome(Status.FAILED, _("{name} has no open windows. End the task instead.").format(name=app.name))
	for handle in handles:
		_user32.PostMessageW(handle, _WM_CLOSE, 0, 0)
	for _attempt in range(25):
		job.check()
		time.sleep(0.2)
		left = {pid for pid in _windows() if pid in pids}
		if not left:
			return Outcome(Status.OK, _("{name}: windows closed.").format(name=app.name))
	return Outcome(
		Status.FAILED,
		_("{name} has not closed yet. It may be asking to save your work.").format(name=app.name),
	)


def end_app(app: AppGroup, job: Job) -> Outcome:
	"""End all processes of a program and verify that they are gone."""
	if app.protected:
		return Outcome(
			Status.FAILED, _("{name} is protected: Windows or your screen reader needs it.").format(name=app.name)
		)
	targets = _with_children(app.processes, list_processes())
	handles: list[tuple[int, int, int]] = []
	denied: list[ProcessInfo] = []
	try:
		for item in targets:
			handle = _kernel32.OpenProcess(_TERMINATE | _QUERY_LIMITED | _SYNCHRONIZE, False, item.pid)
			if handle:
				handles.append((item.pid, handle, _creation_time(handle)))
			elif ctypes.get_last_error() == 5:
				denied.append(item)
		for _pid, handle, _created in handles:
			_kernel32.TerminateProcess(handle, 1)
		left = [pid for pid, handle, _created in handles if _kernel32.WaitForSingleObject(handle, 5000) == _STILL_THERE]
	finally:
		for _pid, handle, _created in handles:
			_kernel32.CloseHandle(handle)
	if denied:
		left += _end_elevated(denied, job)
	if left:
		return Outcome(
			Status.FAILED,
			_("{name}: some processes could not be ended: {count}.").format(name=app.name, count=len(left)),
		)
	return Outcome(Status.OK, _("{name}: task ended.").format(name=app.name))


def _end_elevated(items: list[ProcessInfo], job: Job) -> list[int]:
	payload = [{"pid": item.pid, "created": str(_process_created(item.pid))} for item in items]
	payload = [entry for entry in payload if entry["created"] != "0"]
	if not payload:
		return [item.pid for item in items]
	result = run_elevated("processes", {"items": payload}, job=job, timeout=60)
	if not result.ok:
		raise WinMateError(_("The task could not be ended."), "\n".join([result.error, *result.log]))
	return list(result.data.get("left") or [])


def restart_explorer(job: Job) -> Outcome:
	"""Restart the Windows shell of the current session and wait until the taskbar is back."""
	import subprocess

	session = _current_session()
	for item in list_processes():
		if item.name.lower() != "explorer.exe" or item.session != session:
			continue
		handle = _kernel32.OpenProcess(_TERMINATE | _SYNCHRONIZE, False, item.pid)
		if not handle:
			return Outcome(Status.FAILED, _("Windows did not allow Explorer to be restarted."))
		_kernel32.TerminateProcess(handle, 1)
		_kernel32.WaitForSingleObject(handle, 5000)
		_kernel32.CloseHandle(handle)
	# Windows usually starts the shell again by itself. A second copy would only open a folder window.
	for attempt in range(60):
		if _user32.FindWindowW("Shell_TrayWnd", None):
			return Outcome(Status.OK, _("Explorer has been restarted."))
		if attempt == 20:
			subprocess.Popen([str(system_root() / "explorer.exe")])
		time.sleep(0.25)
	return Outcome(Status.FAILED, _("Explorer did not start. Press Ctrl+Shift+Esc and run explorer.exe."))
