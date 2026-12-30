"""Programs, through the WinGet command line and its open community source."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum
import json
import os
from pathlib import Path
import re
import tempfile
import unicodedata

from ..core import process
from ..core.elevation import run_elevated
from ..core.result import OperationCancelled, Outcome, SecurityError, Status, WinMateError
from ..core.security import (
	check_installed_id,
	check_json_path,
	check_package_id,
	check_query,
	is_local_id,
	is_package_id,
	is_uninstall_protected,
	is_upgrade_protected,
)
from ..core.tasks import Job
from ..i18n import _

SOURCE = "winget"
ANY_SOURCE = ["--accept-source-agreements", "--disable-interactivity"]
COMMON = ["--source", SOURCE, *ANY_SOURCE]
SILENT = ["--exact", "--silent", "--accept-package-agreements", *COMMON]

NOT_FOUND = 0x8A150014
NO_INSTALLER = 0x8A150010
NO_UPDATE = 0x8A15002B
PIN_EXISTS = 0x8A150062
NO_PIN = 0x8A150063
REBOOT_CODES = (3010, 1641, 0x8A150109)

_SEPARATOR = re.compile(r"^-{10,}$")
_SIZES = re.compile(r"(\d+(?:[.,]\d+)?)\s*([KMGКМГ]?)[BБ]\s*/\s*(\d+(?:[.,]\d+)?)\s*([KMGКМГ]?)[BБ]", re.IGNORECASE)
_PERCENT = re.compile(r"(?<!\d)(100|\d{1,2})\s*%")
_FACTOR = {"": 1, "K": 2**10, "К": 2**10, "M": 2**20, "М": 2**20, "G": 2**30, "Г": 2**30}
_PYTHON = re.compile(r"^python\.python\.3\.\d+$", re.IGNORECASE)


@dataclass(frozen=True)
class Package:
	"""A program known to WinGet."""

	name: str
	id: str
	version: str = ""
	available: str = ""
	pin: str = ""

	@property
	def truncated(self) -> bool:
		"""WinGet cuts long identifiers with an ellipsis. Such a package cannot be addressed."""
		return self.id.endswith("…")

	@property
	def local(self) -> bool:
		"""The program is installed, but the WinGet catalogue does not have it."""
		return is_local_id(self.id)

	@property
	def upgrade_protected(self) -> bool:
		return is_upgrade_protected(self.id)

	@property
	def uninstall_protected(self) -> bool:
		return is_uninstall_protected(self.id)

	def label(self) -> str:
		text = self.name
		if self.available:
			text += ", " + _("{old} to {new}").format(old=self.version or _("unknown version"), new=self.available)
		elif self.version:
			text += f", {self.version}"
		# The identifier of a local program is a registry key or a long package name: only noise in speech.
		if self.name.lower() != self.id.lower() and not self.local:
			text += f", {self.id}"
		return text


def find_winget() -> Path | None:
	"""Return the WinGet alias of the current user. PATH is not trusted."""
	local = os.environ.get("LOCALAPPDATA")
	if not local:
		return None
	path = Path(local, "Microsoft", "WindowsApps", "winget.exe")
	# The alias is a reparse point, so only its own entry can be checked.
	return path if os.path.lexists(path) else None


# Table parsing


def _cells(text: str) -> list[str]:
	"""Spread text over console cells. East Asian wide characters take two."""
	cells: list[str] = []
	for char in text:
		if unicodedata.combining(char):
			if cells:
				cells[-1] += char
			continue
		cells.append(char)
		if unicodedata.east_asian_width(char) in "WF":
			cells.append("")
	return cells


def parse_table(output: str) -> list[list[str]]:
	"""Read WinGet tables by the position of the headers, whatever the language of Windows.

	``winget upgrade`` may print a second table, so all of them are read.
	"""
	lines = [_cells(line.rstrip()) for line in output.splitlines()]
	rows: list[list[str]] = []
	for index, line in enumerate(lines):
		if index == 0 or not _SEPARATOR.match("".join(line)):
			continue
		body = []
		for cells in lines[index + 1 :]:
			if not cells or _SEPARATOR.match("".join(cells)):
				break
			body.append(cells)
		starts = _column_starts(lines[index - 1], body)
		for cells in body:
			# A sentence printed right under the table runs across the column borders.
			if any(not _blank(cells, start - 1) for start in starts[1:]):
				continue
			ends = [*starts[1:], max(len(cells), starts[-1])]
			rows.append(["".join(cells[start:end]).strip() for start, end in zip(starts, ends, strict=True)])
	return rows


def _blank(cells: list[str], position: int) -> bool:
	return position >= len(cells) or cells[position] == " "


def _column_starts(header: list[str], body: list[list[str]]) -> list[int]:
	"""Find where the columns begin.

	Two spaces in the header always separate columns. One space is ambiguous: it may be a column
	exactly as wide as its title or a title of two words, so the rows decide.
	"""
	starts: list[int] = []
	for position, cell in enumerate(header):
		if cell in (" ", "") or (position and header[position - 1] != " "):
			continue
		if position < 2 or header[position - 2] == " ":
			starts.append(position)
			continue
		votes = [_blank(row, position - 1) and not _blank(row, position) for row in body]
		if votes and sum(votes) * 2 > len(votes):
			starts.append(position)
	return starts


def _packages(
	rows: Iterable[list[str]], *, available: bool = False, pin: bool = False, local: bool = False
) -> list[Package]:
	found: dict[str, Package] = {}
	for row in rows:
		row = [*row, "", "", "", ""]
		name, identifier, version = row[0], row[1], row[2]
		cut = identifier.endswith("…") and " " not in identifier
		known = is_package_id(identifier) and "." in identifier
		if not (cut or known or (local and is_local_id(identifier))):
			continue
		found.setdefault(
			identifier.lower(),
			Package(name or identifier, identifier, version, row[3] if available else "", row[4] if pin else ""),
		)
	return list(found.values())


# Progress


class Phase(Enum):
	DOWNLOAD = "download"
	VERIFY = "verify"
	INSTALL = "install"
	REMOVE = "remove"


def _phase_text(phase: Phase, name: str) -> str:
	return {
		Phase.DOWNLOAD: _("Downloading {name}"),
		Phase.VERIFY: _("Checking the installer of {name}"),
		Phase.INSTALL: _("Installing {name}"),
		Phase.REMOVE: _("Removing {name}"),
	}[phase].format(name=name)


def parse_percent(line: str) -> int | None:
	"""Extract the percentage from a WinGet progress bar."""
	match = _SIZES.search(line)
	if match:
		done = float(match[1].replace(",", ".")) * _FACTOR[match[2].upper()]
		total = float(match[3].replace(",", ".")) * _FACTOR[match[4].upper()]
		return max(0, min(100, round(done * 100 / total))) if total else None
	match = _PERCENT.search(line)
	return int(match[1]) if match else None


class _ProgressReader:
	"""Follows the phases of an installation without relying on the language of WinGet.

	Only the download has a progress bar. The first plain line after it means that the hash has
	been checked and the installer is starting.
	"""

	def __init__(self, job: Job, name: str, start: Phase) -> None:
		self._job = job
		self._name = name
		self._phase = start
		self._seen_bar = False
		self._percent: int | None = None
		self._report()

	def _report(self) -> None:
		self._job.report(_phase_text(self._phase, self._name), self._percent, stage=self._phase.value)

	def __call__(self, line: str) -> None:
		percent = parse_percent(line)
		if percent is not None and self._phase is Phase.DOWNLOAD:
			self._seen_bar = True
			if percent != self._percent:
				self._percent = percent
				self._report()
		elif percent is None and self._seen_bar and self._phase is Phase.DOWNLOAD and len(line.strip()) > 5:
			self._phase, self._percent = Phase.INSTALL, None
			self._report()


# Exit codes


def explain(code: int) -> str:
	"""Explain a WinGet or Windows Installer code in plain words."""
	messages = {
		0x8A150002: _("WinGet did not accept the command."),
		0x8A150008: _("The installer could not be downloaded. Check the internet connection."),
		0x8A15000F: _("The WinGet source is damaged. Use the command Repair WinGet source."),
		NO_INSTALLER: _("There is no installer for this version or architecture of Windows."),
		0x8A150011: _("The installer does not match its checksum, so it was blocked for your safety. Try again later."),
		NOT_FOUND: _("The program was not found."),
		0x8A150019: _("Administrator rights are required."),
		NO_UPDATE: _("No update is available."),
		0x8A15002C: _("Some updates failed."),
		0x8A150049: _("The installer reported an error."),
		0x8A15004F: _("The installed version is the same or newer."),
		0x8A150056: _("This installer cannot run as administrator. Start NVDA normally and try again."),
		0x8A150061: _("The program is already installed."),
		0x8A150068: _("The version is frozen. Unfreeze it first."),
		0x8A150101: _("The program is running. Close it and try again."),
		0x8A150102: _("Another installation is in progress. Try again later."),
		0x8A150103: _("Some files are in use. Close the program and try again."),
		0x8A15010A: _("Windows must be restarted before this installation."),
		0x8A15010C: _("The installation was cancelled in the installer."),
		0x8A15010D: _("Another version of this program is already installed."),
		0x8A15010F: _("Your organization does not allow this installation."),
		0x80070005: _("Access denied."),
		0x800704C7: _("Administrator rights were not granted."),
		1602: _("The installation was cancelled in the installer."),
		1603: _("The installer reported an error."),
		1618: _("Another installation is in progress. Try again later."),
	}
	return messages.get(code) or _("WinGet returned code {code}.").format(
		code=f"0x{code:08X}" if code > 65535 else code
	)


def _after_install_note(package_id: str) -> str:
	prefixes = ("python.", "git.git", "openjs.nodejs", "rustlang.", "golang.go", "astral-sh.", "microsoft.powershell")
	if package_id.lower().startswith(prefixes):
		return _("Open a new command prompt to use the program: windows that are already open do not see it.")
	return ""


class WinGet:
	"""WinGet operations. Listing methods return data or raise WinMateError."""

	def __init__(self, *, list_timeout: float, install_timeout: float, locale: str | None = None) -> None:
		self._list_timeout = list_timeout
		self._install_timeout = install_timeout
		self._locale = locale

	def _run(self, arguments: list[str], job: Job, timeout: float, on_line: Callable[[str], None] | None = None):
		executable = find_winget()
		if executable is None:
			raise WinMateError(_("WinGet is not installed. Use the command Install or update WinGet."))
		try:
			return process.run(executable, arguments, job=job, timeout=timeout, on_line=on_line)
		except OSError as exc:
			raise WinMateError(_("WinGet could not be started."), str(exc)) from exc

	def _query(self, arguments: list[str], job: Job, *, empty: tuple[int, ...] = (NOT_FOUND,)) -> str:
		result = self._run(arguments, job, self._list_timeout)
		if result.cancelled or result.skipped:
			raise OperationCancelled
		if result.timed_out:
			raise WinMateError(_("WinGet did not answer in time. Check the internet connection."), result.output)
		if result.exit_code and result.exit_code not in empty:
			raise WinMateError(explain(result.exit_code), result.output)
		return "" if result.exit_code else result.output

	def search(self, query: str, job: Job) -> list[Package]:
		text = check_query(query)
		job.report(_("Searching for {query}...").format(query=text))
		return _packages(parse_table(self._query(["search", "--query", text, *COMMON], job)))

	def upgrades(self, job: Job, *, include_unknown: bool = False) -> list[Package]:
		job.report(_("Checking for updates..."))
		extra = ["--include-unknown"] if include_unknown else []
		rows = parse_table(self._query(["upgrade", *extra, *COMMON], job, empty=(NOT_FOUND, NO_UPDATE)))
		return [item for item in _packages(rows, available=True) if item.available]

	def installed(self, job: Job) -> list[Package]:
		job.report(_("Reading the list of installed programs..."))
		return _packages(parse_table(self._query(["list", *COMMON], job)))

	def removable(self, job: Job) -> list[Package]:
		"""Return every installed program, also those that did not come from the WinGet catalogue."""
		job.report(_("Reading the list of installed programs..."))
		return _packages(parse_table(self._query(["list", *ANY_SOURCE], job)), local=True)

	def pins(self, job: Job) -> list[Package]:
		job.report(_("Reading the list of frozen programs..."))
		output = self._query(["pin", "list", "--disable-interactivity"], job, empty=(NOT_FOUND, NO_PIN))
		return _packages(parse_table(output), pin=True)

	def details(self, package: Package, job: Job) -> str:
		job.report(_("Loading information about {name}...").format(name=package.name))
		return self._query(["show", "--id", check_package_id(package.id), "--exact", *COMMON], job, empty=())

	def install(self, package: Package, job: Job) -> Outcome:
		arguments = ["install", "--id", check_package_id(package.id), *SILENT]
		if _PYTHON.match(package.id):
			arguments += ["--custom", "PrependPath=1 Include_pip=1"]
		reader = _ProgressReader(job, package.name, Phase.DOWNLOAD)
		result = None
		if self._locale:
			result = self._run([*arguments, "--locale", self._locale], job, self._install_timeout, reader)
		if result is None or (result.exit_code == NO_INSTALLER and not result.interrupted):
			# There is no installer in the user's language. Take the default one.
			result = self._run(arguments, job, self._install_timeout, reader)
		done = _("{name} installed.").format(name=package.name)
		return self._outcome(package.name, result, done, note=_after_install_note(package.id))

	def upgrade(self, package: Package, job: Job, *, include_unknown: bool = False) -> Outcome:
		if package.upgrade_protected:
			raise SecurityError(_("Update NVDA from its Help menu: an update from here would stop speech."))
		extra = ["--include-unknown"] if include_unknown else []
		reader = _ProgressReader(job, package.name, Phase.DOWNLOAD)
		result = self._run(
			["upgrade", "--id", check_package_id(package.id), *extra, *SILENT], job, self._install_timeout, reader
		)
		return self._outcome(
			package.name, result, _("{name} updated.").format(name=package.name), fine=(NO_UPDATE, 0x8A15004F)
		)

	def uninstall(self, package: Package, job: Job) -> Outcome:
		if package.uninstall_protected:
			raise SecurityError(_("{name} is protected from removal in WinMate.").format(name=package.name))
		reader = _ProgressReader(job, package.name, Phase.REMOVE)
		source = ANY_SOURCE if package.local else COMMON
		result = self._run(
			["uninstall", "--id", check_installed_id(package.id), "--exact", "--silent", *source],
			job,
			self._install_timeout,
			reader,
		)
		return self._outcome(package.name, result, _("{name} removed.").format(name=package.name))

	def pin(self, package: Package, job: Job) -> Outcome:
		job.report(_("Freezing {name}...").format(name=package.name))
		arguments = ["pin", "add", "--id", check_package_id(package.id), "--exact", "--blocking", *COMMON]
		result = self._run(arguments, job, self._list_timeout)
		return self._outcome(
			package.name, result, _("{name}: version frozen.").format(name=package.name), fine=(PIN_EXISTS,)
		)

	def unpin(self, package: Package, job: Job) -> Outcome:
		job.report(_("Unfreezing {name}...").format(name=package.name))
		arguments = ["pin", "remove", "--id", check_package_id(package.id), "--exact", *COMMON]
		result = self._run(arguments, job, self._list_timeout)
		return self._outcome(
			package.name, result, _("{name}: version unfrozen.").format(name=package.name), fine=(NO_PIN,)
		)

	def export(self, path: Path, job: Job) -> Outcome:
		"""Save the list of programs. The chosen file is replaced only by a complete, valid list."""
		target = check_json_path(path, must_exist=False)
		job.report(_("Saving the list of programs..."))
		with tempfile.TemporaryDirectory(prefix="WinMate-") as folder:
			draft = Path(folder, "programs.json")
			result = self._run(["export", "--output", str(draft), *COMMON], job, self._list_timeout)
			if result.cancelled:
				raise OperationCancelled
			try:
				count = len(read_backup(draft))
				if not count:
					raise ValueError
			except (WinMateError, ValueError, OSError):
				reason = explain(result.exit_code) if result.exit_code else ""
				return Outcome(
					Status.FAILED, _("The list was not saved.") + f" {reason}", result.output, result.exit_code
				)
			target.write_bytes(draft.read_bytes())
		return Outcome(
			Status.OK,
			_("List saved. Programs: {count}.").format(count=count),
			_("File: {path}").format(path=target) + f"\n\n{result.output}",
			duration=result.duration,
		)

	@staticmethod
	def _outcome(
		name: str, result: process.ProcessResult, done: str, *, fine: tuple[int, ...] = (), note: str = ""
	) -> Outcome:
		if result.skipped:
			return Outcome(Status.SKIPPED, _("{name} skipped.").format(name=name), duration=result.duration)
		if result.cancelled:
			return Outcome(
				Status.CANCELLED, _("{name}: cancelled.").format(name=name), result.output, duration=result.duration
			)
		if result.timed_out:
			return Outcome(
				Status.FAILED,
				_("{name}: time is up. You can allow more time in the WinMate settings.").format(name=name),
				result.output,
				duration=result.duration,
			)
		code = result.exit_code
		reboot = code in REBOOT_CODES
		if code == 0 or reboot or code in fine:
			summary = done if code == 0 or reboot else f"{name}: {explain(code)}"
			if reboot:
				summary += " " + _("Restart Windows to finish.")
			details = "\n\n".join(filter(None, [note, result.output]))
			return Outcome(Status.OK, summary, details, code, reboot, result.duration)
		return Outcome(Status.FAILED, f"{name}: {explain(code)}", result.output, code, duration=result.duration)


def read_backup(path: Path) -> list[Package]:
	"""Read a WinGet export file. Entries from other sources are left out."""
	source = check_json_path(path, must_exist=True)
	try:
		data = json.loads(source.read_text(encoding="utf-8-sig"))
		blocks = data["Sources"]
		found: dict[str, Package] = {}
		for block in blocks:
			if str(block.get("SourceDetails", {}).get("Name", SOURCE)).lower() != SOURCE:
				continue
			for item in block.get("Packages", []):
				identifier = check_package_id(str(item["PackageIdentifier"]).strip())
				found.setdefault(identifier.lower(), Package(identifier, identifier))
	except (ValueError, KeyError, TypeError, AttributeError) as exc:
		raise WinMateError(_("This is not a list of programs saved by WinGet."), str(exc)) from exc
	return list(found.values())


def repair_source(job: Job) -> Outcome:
	"""Reset the WinGet source and download a fresh index."""
	steps = {"reset": _("Resetting the WinGet source..."), "update": _("Downloading a fresh index...")}
	result = run_elevated(
		"sources",
		{},
		job=job,
		timeout=300,
		on_step=lambda code, percent: job.report(steps.get(code, code), percent, stage=code),
	)
	details = "\n".join(filter(None, [result.error, *result.log]))
	codes = (result.data.get("reset"), result.data.get("update"))
	if result.ok and codes == (0, 0):
		return Outcome(Status.OK, _("The WinGet source has been repaired."), details)
	return Outcome(Status.FAILED, _("The WinGet source was not repaired."), details)


def setup(architecture: str, job: Job) -> Outcome:
	"""Install or update WinGet from the official Microsoft release."""
	steps = {
		"dependencies": _("Downloading the libraries..."),
		"download": _("Downloading WinGet..."),
		"verify": _("Checking the Microsoft signature..."),
		"install": _("Installing WinGet..."),
	}
	result = run_elevated(
		"setup",
		{"arch": architecture.lower()},
		job=job,
		timeout=1200,
		on_step=lambda code, percent: job.report(steps.get(code, code), percent, stage=code),
	)
	details = "\n".join(filter(None, [result.error, *result.log]))
	if result.cancelled:
		return Outcome(Status.CANCELLED, _("The installation of WinGet was stopped."), details)
	if not result.ok:
		return Outcome(Status.FAILED, _("WinGet was not installed."), details)
	if find_winget() is None:
		return Outcome(
			Status.OK,
			_("WinGet is installed for this computer. Sign out of Windows and sign in again to use it."),
			details,
		)
	return Outcome(Status.OK, _("WinGet is installed and ready."), details)
