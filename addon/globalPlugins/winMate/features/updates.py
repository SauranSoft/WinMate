"""Updates of WinMate itself, published as releases on GitHub."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import tempfile
from typing import Any
import urllib.error
import urllib.request
import zipfile

from ..core.result import WinMateError
from ..core.tasks import Job
from ..i18n import _

REPOSITORY = "SauranSoft/WinMate"
_API = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
_DOWNLOADS = f"https://github.com/{REPOSITORY}/releases/download/"
_MAX_ANSWER = 1024 * 1024
_MAX_PACKAGE = 20 * 1024 * 1024
_TIMEOUT = 20


class ConnectionFailed(WinMateError):
	"""GitHub could not be reached. It makes sense to try again later."""


@dataclass(frozen=True)
class Release:
	version: str
	notes: str
	url: str
	size: int
	sha256: str


def version_key(text: str) -> tuple[int, ...]:
	"""Turn ``v1.10.0`` into numbers that can be compared. Anything unusual is rejected."""
	match = re.fullmatch(r"v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})", text.strip())
	if not match:
		raise ValueError(text)
	return tuple(int(part) for part in match.groups())


def _open(url: str) -> Any:
	request = urllib.request.Request(url, headers={"User-Agent": "WinMate", "Accept": "application/octet-stream, */*"})
	response = urllib.request.urlopen(request, timeout=_TIMEOUT)
	if not response.geturl().startswith("https://"):
		response.close()
		raise WinMateError(_("The update was refused because the connection is not secure."))
	return response


def parse_release(data: Any, current: str) -> Release | None:
	"""Return the release if it is newer than ``current`` and has a package with a checksum."""
	try:
		version = str(data["tag_name"]).removeprefix("v")
		if data.get("draft") or data.get("prerelease") or version_key(version) <= version_key(current):
			return None
		name = f"winMate-{version}.nvda-addon"
		for asset in data["assets"]:
			url, digest = str(asset["browser_download_url"]), str(asset.get("digest") or "")
			if asset["name"] != name:
				continue
			if not url.startswith(_DOWNLOADS) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
				return None
			size = int(asset["size"])
			if 0 < size <= _MAX_PACKAGE:
				return Release(version, str(data.get("body") or "").strip(), url, size, digest[7:])
	except (KeyError, TypeError, ValueError, AttributeError):
		pass
	return None


def find_update(current: str, job: Job) -> Release | None:
	"""Ask GitHub for the latest release. Nothing about the user or the computer is sent."""
	job.check()
	try:
		with _open(_API) as response:
			data = json.loads(response.read(_MAX_ANSWER))
	except urllib.error.HTTPError as exc:
		if exc.code == 404:
			return None
		raise ConnectionFailed(_("GitHub did not answer. Try again later."), str(exc)) from exc
	except (OSError, ValueError) as exc:
		raise ConnectionFailed(_("GitHub did not answer. Check the internet connection."), str(exc)) from exc
	job.check()
	return parse_release(data, current)


def _check_package(path: Path, release: Release) -> None:
	"""Make sure that the file is WinMate of the promised version."""
	try:
		with zipfile.ZipFile(path) as archive:
			manifest = archive.read("manifest.ini").decode("utf-8")
	except (OSError, KeyError, ValueError, zipfile.BadZipFile) as exc:
		raise WinMateError(_("The downloaded update is damaged.")) from exc
	name = re.search(r"^name\s*=\s*\"?([^\"\s]+)", manifest, re.MULTILINE)
	version = re.search(r"^version\s*=\s*\"?([^\"\s]+)", manifest, re.MULTILINE)
	if not name or name[1] != "winMate" or not version or version[1] != release.version:
		raise WinMateError(_("The downloaded update is damaged."))


def download(release: Release, job: Job) -> Path:
	"""Download the package, compare its size and checksum and return its path."""
	message = _("Downloading WinMate {version}").format(version=release.version)
	digest = hashlib.sha256()
	received = 0
	handle = tempfile.NamedTemporaryFile(prefix="WinMate-", suffix=".nvda-addon", delete=False)
	path = Path(handle.name)
	try:
		with handle, _open(release.url) as response:
			while chunk := response.read(64 * 1024):
				job.check()
				received += len(chunk)
				if received > release.size:
					break
				digest.update(chunk)
				handle.write(chunk)
				job.report(message, received * 100 // release.size, stage="download")
		if received != release.size or digest.hexdigest() != release.sha256:
			raise WinMateError(_("The downloaded update is damaged."))
		_check_package(path, release)
	except BaseException as exc:
		path.unlink(missing_ok=True)
		if isinstance(exc, OSError):
			raise WinMateError(
				_("The update could not be downloaded. Check the internet connection."), str(exc)
			) from exc
		raise
	return path
