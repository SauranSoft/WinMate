"""Local history of changes made through WinMate, stored as JSON Lines."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, UTC
import json
from pathlib import Path
import re
import threading

from ..i18n import _
from .log import log
from .result import Outcome

_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


@dataclass(frozen=True)
class AuditRecord:
	"""One line of the history. The field names are compatible with WinMate 0.x."""

	timestamp_utc: str
	module: str
	action: str
	target: str
	status: str
	summary: str
	exit_code: int | None = None
	duration_sec: float | None = None
	reboot_required: bool = False


def _clean(text: str, limit: int) -> str:
	cleaned = _CONTROL.sub(" ", text).strip()
	return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


class AuditLog:
	"""Append-only log with size rotation. A write failure never stops the operation itself."""

	def __init__(self, folder: Path, *, enabled=lambda: True, max_bytes: int = 1_048_576, backups: int = 3) -> None:
		self._file = folder / "audit.jsonl"
		self._enabled = enabled
		self._max_bytes = max_bytes
		self._backups = backups
		self._lock = threading.Lock()

	@property
	def path(self) -> Path:
		return self._file

	def record(self, module: str, action: str, target: str, outcome: Outcome) -> None:
		"""Store the outcome of an operation if the user keeps the history on."""
		if not self._enabled():
			return
		entry = AuditRecord(
			timestamp_utc=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
			module=_clean(module, 64),
			action=_clean(action, 64),
			target=_clean(target, 200),
			status=outcome.status.value,
			summary=_clean(outcome.summary, 512),
			exit_code=outcome.code,
			duration_sec=round(outcome.duration, 1),
			reboot_required=outcome.reboot_required,
		)
		with self._lock:
			try:
				self._file.parent.mkdir(parents=True, exist_ok=True)
				self._rotate()
				with self._file.open("a", encoding="utf-8", newline="\n") as stream:
					stream.write(json.dumps(asdict(entry), ensure_ascii=False) + "\n")
			except OSError:
				log.warning("WinMate: the history could not be written", exc_info=True)

	def _rotate(self) -> None:
		if not self._file.is_file() or self._file.stat().st_size < self._max_bytes:
			return
		for index in range(self._backups - 1, 0, -1):
			older = self._file.with_name(f"audit.jsonl.{index}")
			if older.exists():
				older.replace(self._file.with_name(f"audit.jsonl.{index + 1}"))
		self._file.replace(self._file.with_name("audit.jsonl.1"))

	def recent(self, limit: int = 100) -> list[AuditRecord]:
		"""Return the latest records, newest first. Damaged lines are ignored."""
		with self._lock:
			try:
				lines = self._file.read_text(encoding="utf-8", errors="replace").splitlines()
			except OSError:
				return []
		names = AuditRecord.__dataclass_fields__
		records: list[AuditRecord] = []
		for line in reversed(lines):
			try:
				payload = json.loads(line)
				records.append(AuditRecord(**{key: value for key, value in payload.items() if key in names}))
			except (ValueError, TypeError, AttributeError):
				continue
			if len(records) >= limit:
				break
		return records


def format_records(records: list[AuditRecord]) -> str:
	"""Render the history as short lines in local time."""
	if not records:
		return _("The WinMate history is empty.")
	labels = {
		"success": _("done"),
		"error": _("error"),
		"cancelled": _("cancelled"),
		"skipped": _("skipped"),
	}
	blocks = []
	for item in records:
		try:
			moment = datetime.strptime(item.timestamp_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
			when = moment.astimezone().strftime("%Y-%m-%d %H:%M")
		except ValueError:
			when = item.timestamp_utc
		text = f"{when}, {labels.get(item.status, item.status)}. {item.summary}"
		if item.status == "error" and item.exit_code:
			text += " " + _("Code: {code}.").format(code=f"0x{item.exit_code & 0xFFFFFFFF:X}")
		if item.reboot_required:
			text += " " + _("A restart is required.")
		blocks.append(text)
	return "\n".join(blocks)
