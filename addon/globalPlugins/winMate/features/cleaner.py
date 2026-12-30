"""Safe cleanup: count first, delete only what the user has chosen, never follow links."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import os
from pathlib import Path
import stat
import tempfile
import time

from ..core.elevation import ElevationDeclined, run_elevated
from ..core.result import Outcome, Status
from ..core.security import is_reparse_point, system_root
from ..core.tasks import Job
from ..core.text import format_size
from ..i18n import _

# Installers and running programs keep fresh files in Temp. Anything younger stays.
MIN_AGE_HOURS = 24


@dataclass(frozen=True)
class Category:
	id: str
	title: str
	admin: bool
	selected: bool
	count: int = 0
	size: int = 0
	partial: bool = False
	folders: tuple[Path, ...] = ()

	def label(self) -> str:
		parts = [self.title, format_size(self.size), _("items: {count}").format(count=self.count)]
		if self.admin:
			parts.append(_("needs administrator rights"))
		if self.partial:
			parts.append(_("some folders could not be read"))
		return ", ".join(parts)


class _RecycleBinInfo(ctypes.Structure):
	_pack_ = 1 if ctypes.sizeof(ctypes.c_void_p) == 4 else 8
	_layout_ = "ms"
	_fields_ = [("cbSize", wintypes.DWORD), ("i64Size", ctypes.c_longlong), ("i64NumItems", ctypes.c_longlong)]


def _recycle_bin() -> tuple[int, int]:
	info = _RecycleBinInfo()
	info.cbSize = ctypes.sizeof(info)
	if ctypes.WinDLL("shell32").SHQueryRecycleBinW(None, ctypes.byref(info)) != 0:
		return 0, 0
	return info.i64NumItems, info.i64Size


def _cutoff(hours: int) -> float:
	return time.time() - hours * 3600


def _is_old(info: os.stat_result, cutoff: float) -> bool:
	created = getattr(info, "st_birthtime", None) or info.st_ctime
	return max(created, info.st_mtime) <= cutoff


def measure(folder: Path, cutoff: float, job: Job) -> tuple[int, int, bool]:
	"""Return the number of files, their size and whether something could not be read."""
	count = size = 0
	partial = False
	stack = [] if is_reparse_point(folder) else [str(folder)]
	while stack:
		job.check()
		try:
			with os.scandir(stack.pop()) as items:
				for item in items:
					try:
						info = item.stat(follow_symlinks=False)
					except OSError:
						partial = True
						continue
					if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
						continue
					if stat.S_ISDIR(info.st_mode):
						stack.append(item.path)
					elif _is_old(info, cutoff):
						count += 1
						size += info.st_size
		except OSError:
			partial = True
	return count, size, partial


def clean_folder(folder: Path, cutoff: float, job: Job) -> tuple[int, int, int]:
	"""Delete old files and the folders that become empty. Return deleted, in use, freed bytes."""
	deleted = busy = freed = 0
	folders: list[tuple[str, os.stat_result]] = []
	stack = [] if is_reparse_point(folder) else [str(folder)]
	while stack and not job.cancelled:
		try:
			with os.scandir(stack.pop()) as items:
				for item in items:
					if job.cancelled:
						break
					try:
						info = item.stat(follow_symlinks=False)
						if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
							continue
						if stat.S_ISDIR(info.st_mode):
							folders.append((item.path, info))
							stack.append(item.path)
						elif _is_old(info, cutoff):
							os.unlink(item.path)
							deleted += 1
							freed += info.st_size
					except OSError:
						busy += 1
		except OSError:
			busy += 1
	for path, info in reversed(folders):
		if job.cancelled:
			break
		created = getattr(info, "st_birthtime", None) or info.st_ctime
		if created <= cutoff:
			try:
				os.rmdir(path)
			except OSError:
				pass
	return deleted, busy, freed


def _user_temp() -> Path:
	"""Return the user's Temp folder only if it really looks like one."""
	folder = Path(tempfile.gettempdir()).resolve()
	local = Path(os.environ.get("LOCALAPPDATA", "")).resolve()
	if folder.name.lower() in ("temp", "tmp") or (local.name and folder.is_relative_to(local / "Temp")):
		return folder
	return local / "Temp"


def _caches() -> tuple[Path, ...]:
	local = os.environ.get("LOCALAPPDATA")
	if not local:
		return ()
	candidates = (
		Path(local, "pip", "cache"),
		Path(local, "Packages", "Microsoft.DesktopAppInstaller_8wekyb3d8bbwe", "TempState"),
	)
	return tuple(path for path in candidates if path.is_dir() and not is_reparse_point(path))


def scan(job: Job) -> list[Category]:
	"""Count what can be cleaned. Nothing is deleted."""
	root = system_root()
	plan = [
		Category("userTemp", _("Temporary files of the current user"), False, True, folders=(_user_temp(),)),
		Category("packageCache", _("Download cache of WinGet and pip"), False, True, folders=_caches()),
		Category("recycleBin", _("Recycle Bin"), False, False),
		Category("systemTemp", _("Temporary files of Windows"), True, False, folders=(root / "Temp",)),
		Category(
			"updateCache",
			_("Downloaded Windows updates"),
			True,
			False,
			folders=(root / "SoftwareDistribution" / "Download",),
		),
	]
	result = []
	for index, item in enumerate(plan):
		job.check()
		job.report(_("Counting: {name}...").format(name=item.title), index * 100 // len(plan), stage=item.id)
		count = size = 0
		partial = False
		if item.id == "recycleBin":
			count, size = _recycle_bin()
		cutoff = _cutoff(MIN_AGE_HOURS) if item.id in ("userTemp", "systemTemp") else time.time()
		for folder in item.folders:
			if folder.is_dir():
				found = measure(folder, cutoff, job)
				count, size, partial = count + found[0], size + found[1], partial or found[2]
		result.append(Category(item.id, item.title, item.admin, item.selected, count, size, partial, item.folders))
	return result


def clean(categories: list[Category], job: Job) -> Outcome:
	"""Clean the chosen categories."""
	deleted = busy = freed = 0
	problems: list[str] = []
	lines: list[str] = []
	declined = False
	for index, item in enumerate(entry for entry in categories if not entry.admin):
		if job.cancelled:
			break
		job.report(_("Cleaning: {name}...").format(name=item.title), index * 100 // len(categories), stage=item.id)
		if item.id == "recycleBin":
			before = _recycle_bin()
			if before[0]:
				# No confirmation, no progress window, no sound: the user has already confirmed.
				ctypes.WinDLL("shell32").SHEmptyRecycleBinW(None, None, 0x1 | 0x2 | 0x4)
			after = _recycle_bin()
			result = (before[0] - after[0], after[0], before[1] - after[1])
		else:
			cutoff = _cutoff(MIN_AGE_HOURS) if item.id == "userTemp" else time.time()
			parts = [clean_folder(folder, cutoff, job) for folder in item.folders]
			result = tuple(sum(part[place] for part in parts) for place in range(3))  # type: ignore[assignment]
		deleted, busy, freed = deleted + result[0], busy + result[1], freed + result[2]
		lines.append(f"{item.title}: {format_size(result[2])}")
	admin = {item.id for item in categories if item.admin}
	if admin and not job.cancelled:
		steps = {item.id: item.title for item in categories}
		try:
			answer = run_elevated(
				"cleanup",
				{
					"systemTemp": "systemTemp" in admin,
					"updateCache": "updateCache" in admin,
					"minAgeHours": MIN_AGE_HOURS,
				},
				job=job,
				timeout=1800,
				on_step=lambda code, percent: job.report(
					_("Cleaning: {name}...").format(name=steps.get(code, code)), percent, stage=code
				),
			)
			extra = int(answer.data.get("freed") or 0)
			deleted += int(answer.data.get("deleted") or 0)
			busy += int(answer.data.get("skipped") or 0)
			freed += extra
			lines.append(", ".join(item.title for item in categories if item.admin) + f": {format_size(extra)}")
			problems += filter(None, [answer.error, answer.data.get("updateError"), *answer.log])
		except ElevationDeclined as exc:
			declined = True
			problems.append(exc.message)
	summary = _("Freed: {size}. Files deleted: {count}.").format(size=format_size(freed), count=deleted)
	if busy:
		lines.append(_("Left in place because they are in use: {count}. This is normal.").format(count=busy))
	details = "\n".join([*lines, *problems])
	if job.cancelled:
		return Outcome(Status.CANCELLED, _("Cleanup stopped.") + " " + summary, details)
	if declined:
		return Outcome(Status.FAILED, summary + " " + _("System folders were not cleaned."), details)
	return Outcome(Status.FAILED if problems else Status.OK, summary, details)
