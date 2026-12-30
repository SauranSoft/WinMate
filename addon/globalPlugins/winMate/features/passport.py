"""System summary, read directly from Windows. It takes a moment and works on every edition."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import shutil
import string
import sys
import winreg

from ..core.progress import format_duration
from ..core.tasks import Job
from ..core.text import format_size
from ..i18n import _
from .tweaks import active_power_plan_name

_MACHINES = {0x8664: "x64", 0xAA64: "ARM64", 0x014C: "x86"}
_VIRTUAL = ("virtual", "vmware", "kvm", "qemu", "xen", "parallels", "bochs", "hvm domu")
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


class _MemoryStatus(ctypes.Structure):
	_fields_ = [
		("dwLength", wintypes.DWORD),
		("dwMemoryLoad", wintypes.DWORD),
		("ullTotalPhys", ctypes.c_ulonglong),
		("ullAvailPhys", ctypes.c_ulonglong),
		("ullTotalPageFile", ctypes.c_ulonglong),
		("ullAvailPageFile", ctypes.c_ulonglong),
		("ullTotalVirtual", ctypes.c_ulonglong),
		("ullAvailVirtual", ctypes.c_ulonglong),
		("ullAvailExtendedVirtual", ctypes.c_ulonglong),
	]


class _PowerStatus(ctypes.Structure):
	_fields_ = [
		("ACLineStatus", ctypes.c_ubyte),
		("BatteryFlag", ctypes.c_ubyte),
		("BatteryLifePercent", ctypes.c_ubyte),
		("SystemStatusFlag", ctypes.c_ubyte),
		("BatteryLifeTime", wintypes.DWORD),
		("BatteryFullLifeTime", wintypes.DWORD),
	]


def native_architecture() -> str:
	"""Return the real architecture of Windows, even when NVDA itself is emulated."""
	process, native = wintypes.USHORT(), wintypes.USHORT()
	try:
		_kernel32.IsWow64Process2.argtypes = (wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p)
		if _kernel32.IsWow64Process2(wintypes.HANDLE(-1), ctypes.byref(process), ctypes.byref(native)):
			return _MACHINES.get(native.value, hex(native.value))
	except AttributeError:
		pass
	import os

	raw = os.environ.get("PROCESSOR_ARCHITEW6432") or os.environ.get("PROCESSOR_ARCHITECTURE", "")
	return {"AMD64": "x64", "ARM64": "ARM64"}.get(raw.upper(), "x86")


def windows_name(product: str, build: int) -> str:
	"""Windows 11 still calls itself Windows 10 in the registry. The build number tells the truth."""
	return product.replace("Windows 10", "Windows 11") if build >= 22000 else product


def _registry(path: str, *names: str) -> list[str]:
	values = [""] * len(names)
	try:
		with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
			for index, name in enumerate(names):
				try:
					values[index] = str(winreg.QueryValueEx(key, name)[0]).strip()
				except OSError:
					pass
	except OSError:
		pass
	return values


def _disks() -> list[str]:
	lines = []
	mask = _kernel32.GetLogicalDrives()
	for index, letter in enumerate(string.ascii_uppercase):
		root = f"{letter}:\\"
		if not mask & (1 << index) or _kernel32.GetDriveTypeW(root) != 3:
			continue
		try:
			usage = shutil.disk_usage(root)
		except OSError:
			continue
		lines.append(
			_("Disk {letter}: {free} free of {total}").format(
				letter=letter, free=format_size(usage.free), total=format_size(usage.total)
			)
		)
	return lines


def _battery() -> str:
	status = _PowerStatus()
	if not _kernel32.GetSystemPowerStatus(ctypes.byref(status)) or status.BatteryFlag in (128, 255):
		return _("Power: mains, no battery")
	source = _("plugged in") if status.ACLineStatus == 1 else _("on battery")
	return _("Battery: {percent}%, {source}").format(percent=status.BatteryLifePercent, source=source)


def passport(job: Job) -> str:
	"""Return the summary, one fact per line, the most useful facts first."""
	product, display, release, build, revision, edition = _registry(
		r"SOFTWARE\Microsoft\Windows NT\CurrentVersion",
		"ProductName",
		"DisplayVersion",
		"ReleaseId",
		"CurrentBuildNumber",
		"UBR",
		"EditionID",
	)
	maker, model = _registry(r"HARDWARE\DESCRIPTION\System\BIOS", "SystemManufacturer", "SystemProductName")
	(processor,) = _registry(r"HARDWARE\DESCRIPTION\System\CentralProcessor\0", "ProcessorNameString")
	memory = _MemoryStatus()
	memory.dwLength = ctypes.sizeof(memory)
	_kernel32.GlobalMemoryStatusEx(ctypes.byref(memory))
	_kernel32.GetTickCount64.restype = ctypes.c_ulonglong
	virtual = any(word in f"{maker} {model}".lower() for word in _VIRTUAL)
	cores = _kernel32.GetActiveProcessorCount(0xFFFF)
	plan = active_power_plan_name()
	lines = [
		_("System: {name}, version {version}").format(
			name=windows_name(product, int(build or 0)), version=display or release
		),
		_("Edition: {edition}").format(edition=edition),
		_("Build: {build}, architecture {architecture}").format(
			build=f"{build}.{revision}", architecture=native_architecture()
		),
		_("Computer: {maker} {model}").format(maker=maker, model=model)
		+ (", " + _("virtual machine") if virtual else ""),
		_("Processor: {name}, logical processors: {count}").format(name=" ".join(processor.split()), count=cores),
		_("Memory: {free} free of {total}").format(
			free=format_size(memory.ullAvailPhys), total=format_size(memory.ullTotalPhys)
		),
		*_disks(),
		_battery(),
	]
	if plan:
		lines.append(_("Power plan: {name}").format(name=plan))
	lines.append(_("Running for: {time}").format(time=format_duration(_kernel32.GetTickCount64() / 1000)))
	try:
		import buildVersion

		bits = "64" if sys.maxsize > 2**32 else "32"
		lines.append(_("NVDA: {version}, {bits}-bit").format(version=buildVersion.version, bits=bits))
	except ImportError:
		pass
	return "\n".join(lines)
