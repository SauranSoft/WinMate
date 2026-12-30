"""Runs a bundled PowerShell script as administrator.

How it stays safe:

* nothing is written to disk, so there is no file that another program could replace before it runs;
* the elevated process receives the script through a private named pipe and runs it only if its
  SHA-256 matches the value given on its command line, which Windows shows in the UAC prompt;
* results come back through the same pipe, so the administrator process never writes to a path
  that a normal program controls;
* cancellation is a request: the script stops its own work and reports what really happened.
"""

from __future__ import annotations

import _winapi
import base64
from collections.abc import Callable
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import sys
import time
from typing import Any
import uuid

from ..i18n import _
from .log import log
from .result import WinMateError
from .security import is_secure_desktop, system_root
from .tasks import Job

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
_IS_32BIT = sys.maxsize <= 2**32
CONNECT_TIMEOUT = 60.0
CANCEL_GRACE = 120.0
_ERROR_CANCELLED = 1223
_SEE_MASK_NOCLOSEPROCESS = 0x40
_SEE_MASK_NOASYNC = 0x100
_FILE_FLAG_FIRST_PIPE_INSTANCE = 0x80000
_PIPE_REJECT_REMOTE_CLIENTS = 0x8
_BROKEN = (_winapi.ERROR_BROKEN_PIPE, 232, 233)
# System, administrators and the owner of the object. Nobody else can open the pipe or the event.
_SDDL = "D:P(A;;GA;;;SY)(A;;GA;;;BA)(A;;GA;;;OW)"


class ElevationDeclined(WinMateError):
	"""The user answered No in the UAC prompt."""


@dataclass
class ElevatedResult:
	"""What the elevated script reported."""

	data: dict[str, Any] = field(default_factory=dict)
	log: list[str] = field(default_factory=list)
	error: str = ""
	finished: bool = False
	cancelled: bool = False

	@property
	def ok(self) -> bool:
		return self.finished and not self.error and not self.cancelled


class _ShellExecuteInfo(ctypes.Structure):
	_fields_ = [
		("cbSize", wintypes.DWORD),
		("fMask", ctypes.c_ulong),
		("hwnd", wintypes.HWND),
		("lpVerb", wintypes.LPCWSTR),
		("lpFile", wintypes.LPCWSTR),
		("lpParameters", wintypes.LPCWSTR),
		("lpDirectory", wintypes.LPCWSTR),
		("nShow", ctypes.c_int),
		("hInstApp", wintypes.HINSTANCE),
		("lpIDList", ctypes.c_void_p),
		("lpClass", wintypes.LPCWSTR),
		("hkeyClass", wintypes.HKEY),
		("dwHotKey", wintypes.DWORD),
		("hIcon", wintypes.HANDLE),
		("hProcess", wintypes.HANDLE),
	]


class _SecurityAttributes(ctypes.Structure):
	_fields_ = [
		("nLength", wintypes.DWORD),
		("lpSecurityDescriptor", ctypes.c_void_p),
		("bInheritHandle", wintypes.BOOL),
	]


_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateEventW.restype = wintypes.HANDLE
_kernel32.CreateEventW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)
_kernel32.SetEvent.argtypes = (wintypes.HANDLE,)
_kernel32.GetProcessId.argtypes = (wintypes.HANDLE,)
_kernel32.GetNamedPipeClientProcessId.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.ULONG))
_kernel32.LocalFree.argtypes = (ctypes.c_void_p,)
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = (
	wintypes.LPCWSTR,
	wintypes.DWORD,
	ctypes.POINTER(ctypes.c_void_p),
	ctypes.c_void_p,
)


class _Security:
	"""Owns the security descriptor for the pipe and the cancel event."""

	def __init__(self) -> None:
		self._descriptor = ctypes.c_void_p()
		if not _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
			_SDDL, 1, ctypes.byref(self._descriptor), None
		):
			raise ctypes.WinError(ctypes.get_last_error())
		self.attributes = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), self._descriptor.value, False)

	def close(self) -> None:
		_kernel32.LocalFree(self._descriptor)


def quote(text: str) -> str:
	"""Quote a value as a PowerShell literal. PowerShell also treats typographic quotes as quotes."""
	for char in "'\u2018\u2019\u201a\u201b":
		text = text.replace(char, char * 2)
	return f"'{text}'"


def build_script(name: str, parameters: dict[str, Any]) -> str:
	"""Join the shared prelude, the parameters and a bundled script into one text."""
	common = (SCRIPTS_DIR / "common.ps1").read_text(encoding="utf-8")
	body = (SCRIPTS_DIR / f"{name}.ps1").read_text(encoding="utf-8")
	payload = quote(json.dumps(parameters, ensure_ascii=True))
	return f"{common}\nInvoke-WinMate {{\nparam($Params)\n{body}\n}} {payload}\n"


def build_bootstrap(pipe: str, event: str, digest: str, *, from_32bit: bool = False) -> str:
	"""Return the command that fetches the script, verifies it and runs it."""
	command = (
		"$ErrorActionPreference='Stop';"
		f"$WmPipe=New-Object IO.Pipes.NamedPipeClientStream('.','{pipe}',[IO.Pipes.PipeDirection]::InOut);"
		"$WmPipe.Connect(20000);"
		"$r=New-Object IO.StreamReader($WmPipe,[Text.Encoding]::ASCII);"
		"$b=[Convert]::FromBase64String($r.ReadLine());"
		"$h=[BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($b)).Replace('-','');"
		f"if($h -ne '{digest}'){{exit 87}};"
		f"$WmCancel=[Threading.EventWaitHandle]::OpenExisting('{event}');"
		". ([ScriptBlock]::Create([Text.Encoding]::UTF8.GetString($b)))"
	)
	if from_32bit:
		# A 32-bit NVDA may get a 32-bit PowerShell, which cannot service 64-bit Windows.
		encoded = base64.b64encode(command.encode("utf-16-le")).decode("ascii")
		command = (
			"if([Environment]::Is64BitOperatingSystem -and -not [Environment]::Is64BitProcess){"
			"$e=[Environment]::GetFolderPath('Windows')+'\\Sysnative\\WindowsPowerShell\\v1.0\\powershell.exe';"
			f"& $e -NoProfile -NonInteractive -EncodedCommand {encoded};exit $LASTEXITCODE}};"
		) + command
	return command


def _launch(bootstrap: str, window: int, verb: str) -> int:
	"""Start PowerShell and return the process handle. Blocks while the UAC prompt is open."""
	info = _ShellExecuteInfo()
	info.cbSize = ctypes.sizeof(info)
	info.fMask = _SEE_MASK_NOCLOSEPROCESS | _SEE_MASK_NOASYNC
	info.hwnd = window or None
	info.lpVerb = verb
	# Windows starts elevated programs from a 64-bit service, which does not know the Sysnative alias.
	info.lpFile = str(system_root() / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")
	info.lpParameters = f'-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -Command "{bootstrap}"'
	info.nShow = 0
	ole32 = ctypes.WinDLL("ole32")
	initialized = ole32.CoInitializeEx(None, 0x2 | 0x4) >= 0
	try:
		shell32 = ctypes.WinDLL("shell32", use_last_error=True)
		if not shell32.ShellExecuteExW(ctypes.byref(info)):
			code = ctypes.get_last_error()
			if code == _ERROR_CANCELLED:
				raise ElevationDeclined(_("Administrator rights were not granted. Nothing was changed."))
			raise WinMateError(
				_("Windows could not start the operation as administrator."), ctypes.FormatError(code).strip()
			)
	finally:
		if initialized:
			ole32.CoUninitialize()
	return info.hProcess


class _Session:
	"""One pipe conversation with one elevated process."""

	def __init__(self, pipe: int, process: int) -> None:
		self._pipe = pipe
		self._process = process

	def _wait(self, operation, deadline: float, tick: Callable[[], None]) -> bool:
		"""Wait for an overlapped operation. Return False when the process ended or time ran out."""
		while True:
			code = _winapi.WaitForMultipleObjects([operation.event, self._process], False, 200)
			if code == _winapi.WAIT_OBJECT_0:
				return True
			if code == _winapi.WAIT_OBJECT_0 + 1:
				# Data written just before exit is still in the pipe.
				if _winapi.WaitForMultipleObjects([operation.event], False, 200) == _winapi.WAIT_OBJECT_0:
					return True
				operation.cancel()
				return False
			tick()
			if time.monotonic() > deadline:
				operation.cancel()
				return False

	def connect(self) -> bool:
		operation = _winapi.ConnectNamedPipe(self._pipe, overlapped=True)
		if not self._wait(operation, time.monotonic() + CONNECT_TIMEOUT, lambda: None):
			return False
		client = wintypes.ULONG()
		_kernel32.GetNamedPipeClientProcessId(self._pipe, ctypes.byref(client))
		# From a 32-bit NVDA the client is a 64-bit child of the process that was started.
		return _IS_32BIT or client.value == _kernel32.GetProcessId(self._process)

	def send(self, data: bytes) -> bool:
		operation, _error = _winapi.WriteFile(self._pipe, data, overlapped=True)
		if not self._wait(operation, time.monotonic() + 30, lambda: None):
			return False
		return operation.GetOverlappedResult(True)[1] == 0

	def read(self, deadline: Callable[[], float], tick: Callable[[], None]) -> bytes | None:
		"""Return the next chunk, b'' at the end of the conversation, None on timeout."""
		try:
			operation, _error = _winapi.ReadFile(self._pipe, 65536, overlapped=True)
			while not self._wait(operation, min(deadline(), time.monotonic() + 1), tick):
				if _winapi.WaitForSingleObject(self._process, 0) == _winapi.WAIT_OBJECT_0:
					return b""
				if time.monotonic() > deadline():
					return None
				operation, _error = _winapi.ReadFile(self._pipe, 65536, overlapped=True)
			count, _error = operation.GetOverlappedResult(True)
			return bytes(operation.getbuffer()[:count])
		except OSError as exc:
			if exc.winerror in _BROKEN:
				return b""
			raise


def run_elevated(
	name: str,
	parameters: dict[str, Any],
	*,
	job: Job,
	timeout: float,
	on_step: Callable[[str, int | None], None] | None = None,
	verb: str = "runas",
) -> ElevatedResult:
	"""Run ``scripts/<name>.ps1`` as administrator and return what it reported.

	``on_step`` receives step codes; the caller turns them into localized messages.
	"""
	if is_secure_desktop():
		raise WinMateError(_("WinMate does not work on Windows secure screens."))
	job.check()
	script = build_script(name, parameters).encode("utf-8")
	digest = hashlib.sha256(script).hexdigest().upper()
	token = uuid.uuid4().hex
	pipe_name, event_name = f"WinMate-{token}", f"Local\\WinMate-{token}"
	security = _Security()
	pipe = event = process = 0
	try:
		address = ctypes.addressof(security.attributes)
		event = _kernel32.CreateEventW(address, True, False, event_name)
		if not event:
			raise ctypes.WinError(ctypes.get_last_error())
		pipe = _winapi.CreateNamedPipe(
			f"\\\\.\\pipe\\{pipe_name}",
			_winapi.PIPE_ACCESS_DUPLEX | _winapi.FILE_FLAG_OVERLAPPED | _FILE_FLAG_FIRST_PIPE_INSTANCE,
			_PIPE_REJECT_REMOTE_CLIENTS,
			1,
			65536,
			65536,
			0,
			address,
		)
		job.report(_("Waiting for your answer in the User Account Control prompt..."), stage="uac", announce=True)
		process = _launch(build_bootstrap(pipe_name, event_name, digest, from_32bit=_IS_32BIT), job.window, verb)
		job.report(_("Administrator rights granted. Working..."), stage="elevated", announce=True)
		session = _Session(pipe, process)
		if not session.connect() or not session.send(base64.b64encode(script) + b"\n"):
			raise WinMateError(
				_("The administrator process did not start correctly."),
				_("PowerShell may be restricted on this computer by your organization."),
			)
		return _converse(session, event, job, timeout, on_step)
	finally:
		for handle in (pipe, process, event):
			if handle:
				_winapi.CloseHandle(handle)
		security.close()


def _converse(
	session: _Session,
	event: int,
	job: Job,
	timeout: float,
	on_step: Callable[[str, int | None], None] | None,
) -> ElevatedResult:
	result = ElevatedResult()
	limit = time.monotonic() + timeout
	stop_at: float | None = None

	def tick() -> None:
		nonlocal stop_at
		if stop_at is None and (job.cancelled or time.monotonic() > limit):
			stop_at = time.monotonic() + CANCEL_GRACE
			_kernel32.SetEvent(event)
			job.report(_("Stopping safely. Please wait..."), stage="stopping", announce=True)

	def deadline() -> float:
		return stop_at if stop_at is not None else limit + CANCEL_GRACE

	pending = b""
	while True:
		tick()
		chunk = session.read(deadline, tick)
		if not chunk:
			break
		*lines, pending = (pending + chunk).split(b"\n")
		for line in lines:
			_handle(line, result, on_step)
	if not result.finished:
		result.error = result.error or _(
			"The administrator process ended without a report, or is still working. Check the result before repeating."
		)
	return result


def _handle(line: bytes, result: ElevatedResult, on_step: Callable[[str, int | None], None] | None) -> None:
	try:
		message = json.loads(line.decode("utf-8"))
		kind = message["t"]
	except (ValueError, KeyError, TypeError):
		log.debug(f"WinMate: unexpected line from the elevated process: {line[:200]!r}")
		return
	if kind == "step":
		if on_step is not None:
			on_step(str(message.get("c", "")), message.get("p"))
	elif kind == "log":
		result.log.append(str(message.get("m", "")))
	elif kind == "done":
		result.finished = True
		result.cancelled = bool(message.get("cancelled"))
		result.error = str(message.get("error") or "")
		data = message.get("data")
		result.data = data if isinstance(data, dict) else {}
