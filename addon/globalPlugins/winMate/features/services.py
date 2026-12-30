"""Windows services: listing without administrator rights, control and start type."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import winreg

from ..core.elevation import run_elevated
from ..core.result import Outcome, SecurityError, Status, WinMateError
from ..core.security import PROTECTED_SERVICES, check_service_name, is_protected_service
from ..core.tasks import Job
from ..i18n import _

RUNNING = 4
STOPPED = 1
_MORE_DATA = 234
START_TYPES = ("delayed-auto", "auto", "demand", "disabled")


class _Status(ctypes.Structure):
	_fields_ = [
		(name, wintypes.DWORD)
		for name in (
			"dwServiceType",
			"dwCurrentState",
			"dwControlsAccepted",
			"dwWin32ExitCode",
			"dwServiceSpecificExitCode",
			"dwCheckPoint",
			"dwWaitHint",
			"dwProcessId",
			"dwServiceFlags",
		)
	]


class _Entry(ctypes.Structure):
	_fields_ = [("name", wintypes.LPWSTR), ("display", wintypes.LPWSTR), ("status", _Status)]


_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_advapi32.OpenSCManagerW.restype = wintypes.HANDLE
_advapi32.OpenSCManagerW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD)
_advapi32.CloseServiceHandle.argtypes = (wintypes.HANDLE,)
_advapi32.EnumServicesStatusExW.argtypes = (
	wintypes.HANDLE,
	ctypes.c_int,
	wintypes.DWORD,
	wintypes.DWORD,
	ctypes.c_void_p,
	wintypes.DWORD,
	ctypes.POINTER(wintypes.DWORD),
	ctypes.POINTER(wintypes.DWORD),
	ctypes.POINTER(wintypes.DWORD),
	wintypes.LPCWSTR,
)


def state_name(state: int) -> str:
	return {
		1: _("stopped"),
		2: _("starting"),
		3: _("stopping"),
		4: _("running"),
		5: _("resuming"),
		6: _("pausing"),
		7: _("paused"),
	}.get(state, _("unknown"))


def start_type_name(start_type: str) -> str:
	return {
		"auto": _("automatic"),
		"delayed-auto": _("automatic, delayed"),
		"demand": _("manual"),
		"disabled": _("disabled"),
	}.get(start_type, _("unknown"))


@dataclass(frozen=True)
class Service:
	name: str
	display: str
	state: int
	start_type: str

	@property
	def protected(self) -> bool:
		return is_protected_service(self.name)

	def label(self) -> str:
		parts = [self.display, state_name(self.state), start_type_name(self.start_type)]
		if self.protected:
			parts.append(_("protected"))
		return ", ".join(parts)


def _start_type(name: str) -> str:
	try:
		with winreg.OpenKey(
			winreg.HKEY_LOCAL_MACHINE,
			rf"SYSTEM\CurrentControlSet\Services\{name}",
			0,
			winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
		) as key:
			value = winreg.QueryValueEx(key, "Start")[0]
			if value == 2:
				try:
					if winreg.QueryValueEx(key, "DelayedAutostart")[0]:
						return "delayed-auto"
				except OSError:
					pass
	except OSError:
		return ""
	return {2: "auto", 3: "demand", 4: "disabled"}.get(value, "")


def list_services() -> list[Service]:
	"""Ask the Service Control Manager for all Win32 services."""
	manager = _advapi32.OpenSCManagerW(None, None, 0x4)
	if not manager:
		raise WinMateError(
			_("Windows did not return the list of services."), ctypes.FormatError(ctypes.get_last_error())
		)
	needed, count, resume = wintypes.DWORD(), wintypes.DWORD(), wintypes.DWORD()
	services: list[Service] = []
	try:
		size = 256 * 1024
		while True:
			buffer = ctypes.create_string_buffer(size)
			ok = _advapi32.EnumServicesStatusExW(
				manager,
				0,
				0x30,
				0x3,
				buffer,
				size,
				ctypes.byref(needed),
				ctypes.byref(count),
				ctypes.byref(resume),
				None,
			)
			error = ctypes.get_last_error()
			if not ok and error != _MORE_DATA:
				raise WinMateError(_("Windows did not return the list of services."), ctypes.FormatError(error))
			for item in ctypes.cast(buffer, ctypes.POINTER(_Entry))[: count.value]:
				services.append(
					Service(item.name, item.display or item.name, item.status.dwCurrentState, _start_type(item.name))
				)
			if ok:
				break
			size = max(size, needed.value)
	finally:
		_advapi32.CloseServiceHandle(manager)
	return sorted(services, key=lambda item: item.display.lower())


def find_service(name: str) -> Service | None:
	return next((item for item in list_services() if item.name.lower() == name.lower()), None)


def control(service: Service, action: str, job: Job) -> Outcome:
	"""Start, stop or restart a service and verify its real state afterwards."""
	if action not in ("start", "stop", "restart"):
		raise ValueError(action)
	if action != "start" and service.protected:
		raise SecurityError(
			_("{name} is protected: stopping it could break Windows, sound or the network.").format(
				name=service.display
			)
		)
	name = check_service_name(service.name)
	result = run_elevated(
		"service", {"action": action, "name": name, "protected": sorted(PROTECTED_SERVICES)}, job=job, timeout=150
	)
	current = find_service(name)
	details = "\n".join(filter(None, [result.error, *result.log]))
	state = state_name(current.state) if current else _("unknown")
	summary = _("{name}: {state}.").format(name=service.display, state=state)
	expected = STOPPED if action == "stop" else RUNNING
	if result.cancelled:
		return Outcome(Status.CANCELLED, summary, details)
	if result.ok and current is not None and current.state == expected:
		return Outcome(Status.OK, summary, details)
	return Outcome(Status.FAILED, _("The service state was not changed.") + " " + summary, details)


def set_start_type(service: Service, start_type: str, job: Job) -> Outcome:
	if start_type not in START_TYPES:
		raise ValueError(start_type)
	if service.protected:
		raise SecurityError(
			_("{name} is protected: its start type cannot be changed here.").format(name=service.display)
		)
	name = check_service_name(service.name)
	result = run_elevated(
		"service", {"action": "startType", "name": name, "startType": start_type}, job=job, timeout=60
	)
	details = "\n".join(filter(None, [result.error, *result.log]))
	actual = _start_type(name)
	summary = _("{name}: start type is {type}.").format(name=service.display, type=start_type_name(actual))
	return Outcome(Status.OK if result.ok and actual == start_type else Status.FAILED, summary, details)


def restart_audio(job: Job) -> Outcome:
	"""Restart the Windows audio services, for the moment when sound has disappeared."""
	result = run_elevated("audio", {}, job=job, timeout=150)
	details = "\n".join(filter(None, [result.error, *result.log]))
	states = [find_service(name) for name in ("AudioEndpointBuilder", "Audiosrv")]
	if all(item is not None and item.state == RUNNING for item in states):
		if result.ok and result.data.get("restarted"):
			return Outcome(Status.OK, _("Windows audio has been restarted."), details)
		return Outcome(Status.FAILED, _("The audio services are running, but the restart was not complete."), details)
	return Outcome(Status.FAILED, _("The Windows audio services are not running. Restart the computer."), details)
