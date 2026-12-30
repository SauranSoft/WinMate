"""Validation, protected objects and trusted locations.

Everything that reaches a command line, the registry or an elevated script is checked here first.
"""

from __future__ import annotations

import ipaddress
import os
from pathlib import Path
import re
import stat
import sys

from ..i18n import _
from .result import SecurityError

try:
	import globalVars
except ImportError:
	globalVars = None  # type: ignore[assignment]


# Updating NVDA from inside NVDA stops speech in the middle of the update.
PROTECTED_UPGRADE_IDS = frozenset({"nvaccess.nvda", "nvaccess.nvda.beta"})
PROTECTED_UNINSTALL_IDS = PROTECTED_UPGRADE_IDS | {"microsoft.desktopappinstaller", "microsoft.appinstaller"}

# Store packages that Windows, the Store, WinGet or other programs are built on.
_SYSTEM_PACKAGES = (
	"microsoft.desktopappinstaller",
	"microsoft.directxruntime",
	"microsoft.languageexperiencepack",
	"microsoft.microsoftedge.",
	"microsoft.net.native.",
	"microsoft.sechealthui",
	"microsoft.services.store.",
	"microsoft.storepurchaseapp",
	"microsoft.ui.xaml.",
	"microsoft.vclibs.",
	"microsoft.winappruntime.",
	"microsoft.windowsappruntime.",
	"microsoft.windowsstore",
	"microsoft.winget.",
	"microsoftcorporationii.winappruntime.",
)

PROTECTED_PROCESSES = frozenset(
	{
		"system",
		"system idle process",
		"secure system",
		"registry",
		"memory compression",
		"smss.exe",
		"csrss.exe",
		"wininit.exe",
		"services.exe",
		"lsass.exe",
		"lsaiso.exe",
		"winlogon.exe",
		"dwm.exe",
		"explorer.exe",  # Most programs are its children. It has a separate restart command.
		"svchost.exe",
		"fontdrvhost.exe",
		"sihost.exe",
		"consent.exe",
		"logonui.exe",
		"audiodg.exe",
		"msmpeng.exe",
		"trustedinstaller.exe",
		"tiworker.exe",
	}
)
# NVDA and its helpers, plus other assistive technology the user may depend on.
_ASSISTIVE_PREFIXES = ("nvda", "nvdahelper", "narrator", "jfw", "fsreader", "zoomtext", "supernova", "magnify")

PROTECTED_SERVICES = frozenset(
	{
		"audioendpointbuilder",
		"audiosrv",
		"bfe",
		"brokerinfrastructure",
		"coremessagingregistrar",
		"cryptsvc",
		"dcomlaunch",
		"dhcp",
		"dnscache",
		"eventlog",
		"eventsystem",
		"gpsvc",
		"lsm",
		"mpssvc",
		"netlogon",
		"nsi",
		"nvda",
		"plugplay",
		"power",
		"profsvc",
		"rpceptmapper",
		"rpcss",
		"samss",
		"schedule",
		"securityhealthservice",
		"staterepository",
		"systemeventsbroker",
		"trustedinstaller",
		"usermanager",
		"windefend",
		"winmgmt",
	}
)

MAX_JSON_BYTES = 2 * 1024 * 1024

_QUERY_FORBIDDEN = re.compile(r"[\x00-\x1f\x7f&|;<>`$\"]")
_PACKAGE_ID = re.compile(r"^[^\s\\/:*?\"<>|\x00-\x1f\u2026-][^\s\\/:*?\"<>|\x00-\x1f\u2026]{0,127}$")
# Programs that are not in the WinGet catalogue: Windows registry, Store package, Store product.
_LOCAL_ID = re.compile(r"^(?:(?:ARP|MSIX)\\[^\x00-\x1f\x7f\"\u2026]{1,400}|[0-9A-Z]{12,14})$", re.IGNORECASE)
_LOCALE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,2}$")
_SERVICE = re.compile(r"^[^\x00-\x1f\\/'\"`$;|&<>-][^\x00-\x1f\\/'\"`;|&<>]{0,255}$")
_GUID = re.compile(r"^\{?[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\}?$")


def is_secure_desktop() -> bool:
	"""Return True when NVDA runs on the sign-in or UAC screen, where WinMate must do nothing."""
	if globalVars is None:
		return False
	return bool(getattr(getattr(globalVars, "appArgs", None), "secure", True))


def system_root() -> Path:
	"""Return the Windows directory, as Windows reports it rather than the environment."""
	import ctypes

	buffer = ctypes.create_unicode_buffer(260)
	length = ctypes.WinDLL("kernel32").GetSystemWindowsDirectoryW(buffer, len(buffer))
	if not length:
		raise SecurityError(_("Windows did not report its system directory."))
	return Path(buffer.value)


def native_system_dir() -> Path:
	"""Return the 64-bit system directory, even from a 32-bit NVDA on 64-bit Windows."""
	root = system_root()
	sysnative = root / "Sysnative"
	if sys.maxsize <= 2**32 and sysnative.is_dir():
		return sysnative
	return root / "System32"


def system_executable(relative: str) -> Path:
	"""Return a program from the system directory. PATH is never consulted."""
	path = native_system_dir() / relative
	if not path.is_file():
		raise SecurityError(_("Windows component {name} was not found.").format(name=Path(relative).name))
	return path


def check_arguments(arguments: list[str]) -> list[str]:
	"""Reject command-line arguments that contain line breaks or NUL characters."""
	for item in arguments:
		if not isinstance(item, str) or any(char in item for char in "\x00\r\n"):
			raise SecurityError(_("A command argument contains characters that are not allowed."))
	return arguments


def check_query(text: str) -> str:
	"""Return a cleaned search query or raise SecurityError with an explanation."""
	cleaned = text.strip()
	if not cleaned:
		raise SecurityError(_("Enter the name or ID of a program."))
	if len(cleaned) > 128:
		raise SecurityError(_("The query is too long: 128 characters at most."))
	if cleaned.startswith(("-", "/")):
		raise SecurityError(_("The query cannot start with a hyphen or a slash."))
	if _QUERY_FORBIDDEN.search(cleaned):
		raise SecurityError(_("The query contains characters that are not allowed."))
	return cleaned


def is_package_id(text: str) -> bool:
	"""Return True if ``text`` is a complete WinGet package identifier."""
	return bool(_PACKAGE_ID.match(text))


def check_package_id(text: str) -> str:
	if not is_package_id(text):
		raise SecurityError(_("Invalid package ID: {id}").format(id=text))
	return text


def is_local_id(text: str) -> bool:
	"""Return True if ``text`` names an installed program that the WinGet catalogue does not have."""
	return bool(_LOCAL_ID.match(text))


def check_installed_id(text: str) -> str:
	return text if is_local_id(text) else check_package_id(text)


def normalize_locale(tag: str | None) -> str | None:
	"""Turn 'pt_BR' into 'pt-BR'; return None for anything that is not a language tag."""
	cleaned = (tag or "").strip().replace("_", "-")
	return cleaned if _LOCALE.match(cleaned) else None


def check_guid(text: str) -> str:
	if not _GUID.match(text.strip()):
		raise SecurityError(_("Invalid identifier: {id}").format(id=text))
	return text.strip().strip("{}").lower()


def check_service_name(text: str) -> str:
	cleaned = text.strip()
	if not _SERVICE.match(cleaned):
		raise SecurityError(_("Invalid service name: {name}").format(name=text))
	return cleaned


def check_ip(text: str) -> str:
	try:
		return str(ipaddress.ip_address(text.strip()))
	except ValueError:
		raise SecurityError(_("Invalid IP address: {address}").format(address=text)) from None


def is_upgrade_protected(package_id: str) -> bool:
	return package_id.strip().lower() in PROTECTED_UPGRADE_IDS


def is_uninstall_protected(package_id: str) -> bool:
	lowered = package_id.strip().lower()
	if lowered in PROTECTED_UNINSTALL_IDS:
		return True
	kind, _separator, rest = lowered.partition("\\")
	if kind == "arp":
		return rest.rpartition("\\")[2] == "nvda"
	return kind == "msix" and rest.startswith(_SYSTEM_PACKAGES)


def is_protected_process(name: str, pid: int) -> bool:
	"""Return True if ending this process could stop Windows, sound or a screen reader."""
	lowered = name.strip().lower()
	return pid <= 4 or pid == os.getpid() or lowered in PROTECTED_PROCESSES or lowered.startswith(_ASSISTIVE_PREFIXES)


def is_protected_service(name: str) -> bool:
	"""Return True if stopping this service could break Windows, sound or the network."""
	return name.strip().lower() in PROTECTED_SERVICES


def is_reparse_point(path: str | os.PathLike[str]) -> bool:
	"""Return True for symlinks, junctions and other reparse points, and for unreadable paths."""
	try:
		attributes = os.lstat(path).st_file_attributes
	except OSError:
		return True
	return bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def check_json_path(path: Path, *, must_exist: bool) -> Path:
	"""Validate a JSON file chosen by the user for import or export."""
	if path.suffix.lower() != ".json":
		raise SecurityError(_("Only files with the .json extension are supported."))
	if path.exists() or path.is_symlink():
		if is_reparse_point(path):
			raise SecurityError(_("Symbolic links are not accepted here."))
	if must_exist:
		if not path.is_file():
			raise SecurityError(_("File not found: {path}").format(path=path))
		size = path.stat().st_size
		if not 0 < size <= MAX_JSON_BYTES:
			raise SecurityError(_("The file is empty or larger than 2 MB."))
	elif not path.parent.is_dir():
		raise SecurityError(_("Folder not found: {path}").format(path=path.parent))
	return path.resolve()


def data_dir() -> Path:
	"""Return WinMate's folder inside the NVDA user configuration, creating it if needed."""
	config_path = getattr(getattr(globalVars, "appArgs", None), "configPath", None)
	base = Path(config_path) if config_path else Path(os.environ["APPDATA"]) / "nvda"
	folder = base / "winMate"
	folder.mkdir(parents=True, exist_ok=True)
	return folder
