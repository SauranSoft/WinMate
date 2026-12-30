"""WinMate settings, stored in the NVDA configuration."""

from __future__ import annotations

from dataclasses import dataclass, fields

from .core.security import normalize_locale

try:
	import config
	import languageHandler
except ImportError:  # Outside NVDA.
	config = None  # type: ignore[assignment]
	languageHandler = None  # type: ignore[assignment]

SECTION = "winMate"
PROGRESS_MODES = ("beep", "speech", "both", "off")
SPEC = {
	"useNvdaLocale": "boolean(default=True)",
	"includeUnknownVersions": "boolean(default=False)",
	"installTimeoutSec": "integer(min=60, max=3600, default=900)",
	"searchTimeoutSec": "integer(min=30, max=600, default=180)",
	"enableAuditLog": "boolean(default=True)",
	"announceProgress": "boolean(default=True)",
	"progressMode": "option('beep', 'speech', 'both', 'off', default='beep')",
	"beepVolume": "integer(min=10, max=100, default=30)",
	"pulseIntervalSec": "integer(min=5, max=60, default=10)",
	"checkUpdates": "boolean(default=True)",
	"skippedVersion": "string(default='')",
}


@dataclass(frozen=True)
class Settings:
	"""A snapshot of the settings. The field names are the configuration keys."""

	useNvdaLocale: bool = True
	includeUnknownVersions: bool = False
	installTimeoutSec: int = 900
	searchTimeoutSec: int = 180
	enableAuditLog: bool = True
	announceProgress: bool = True
	progressMode: str = "beep"
	beepVolume: int = 30
	pulseIntervalSec: int = 10
	checkUpdates: bool = True
	skippedVersion: str = ""


def register() -> None:
	if config is not None:
		config.conf.spec[SECTION] = SPEC


def load() -> Settings:
	if config is None:
		return Settings()
	section = config.conf[SECTION]
	return Settings(**{field.name: section[field.name] for field in fields(Settings)})


def save(settings: Settings) -> None:
	if config is None:
		return
	section = config.conf[SECTION]
	for field in fields(Settings):
		section[field.name] = getattr(settings, field.name)


def installer_locale(settings: Settings) -> str | None:
	"""Return the NVDA language for installers, if the user wants it."""
	if languageHandler is None or not settings.useNvdaLocale:
		return None
	return normalize_locale(languageHandler.getLanguage())
