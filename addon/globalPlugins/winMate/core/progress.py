"""Progress events, the current-operation tracker and quiet audio feedback."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
import threading
import time

from ..i18n import _

BASE_HZ = 110.0
BEEP_MS = 40
PULSE_HZ = 330.0
PULSE_MS = 25


def percent_to_hz(percent: int) -> float:
	"""Return the pitch NVDA itself uses for progress bars: 110 Hz at 0 %, 1760 Hz at 100 %."""
	return round(BASE_HZ * 2 ** (max(0, min(100, percent)) / 25), 2)


def format_duration(seconds: float) -> str:
	"""Format a duration for speech, for example '4 min 3 s'."""
	total = max(0, int(seconds))
	hours, rest = divmod(total, 3600)
	minutes, secs = divmod(rest, 60)
	if hours:
		return _("{hours} h {minutes} min").format(hours=hours, minutes=minutes)
	if minutes:
		return _("{minutes} min {seconds} s").format(minutes=minutes, seconds=secs)
	return _("{seconds} s").format(seconds=secs)


@dataclass(frozen=True)
class Progress:
	"""One step of a running operation."""

	message: str
	percent: int | None = None
	stage: str = ""
	index: int | None = None
	total: int | None = None
	started: float = 0.0
	announce: bool = False

	def status_line(self) -> str:
		"""Text for the status field. It holds no clock, so braille is not redrawn every second."""
		if self.index is not None and self.total is not None and self.total > 1:
			return _("{index} of {total}: {message}").format(index=self.index, total=self.total, message=self.message)
		return self.message

	def spoken(self) -> str:
		"""Status line plus elapsed time, for an explicit status request."""
		line = self.status_line()
		if self.percent is not None and "%" not in line:
			line = f"{line} {self.percent}%"
		elapsed = time.monotonic() - self.started if self.started else 0.0
		if elapsed >= 5:
			line = _("{status} Elapsed: {time}.").format(status=line, time=format_duration(elapsed))
		return line


class ProgressTracker:
	"""Remembers the running operations so that their state can be queried at any time."""

	def __init__(self) -> None:
		self._lock = threading.Lock()
		self._current: dict[int, Progress] = {}

	def update(self, key: int, progress: Progress) -> None:
		with self._lock:
			self._current[key] = progress

	def clear(self, key: int) -> None:
		with self._lock:
			self._current.pop(key, None)

	def current(self) -> Progress | None:
		with self._lock:
			return next(reversed(self._current.values()), None)

	def spoken(self) -> str:
		current = self.current()
		return current.spoken() if current else _("WinMate is idle.")


class Feedback:
	"""Turns progress into sparse, quiet NVDA tones and optional speech. Runs on the GUI thread."""

	def __init__(
		self,
		mode: str,
		volume: int,
		pulse_interval: float,
		*,
		beep: Callable[[float, int, int], None],
		speak: Callable[[str], None],
		clock: Callable[[], float] = time.monotonic,
	) -> None:
		self._use_beep = mode in ("beep", "both")
		self._use_speech = mode in ("speech", "both")
		self._volume = max(10, min(100, volume))
		self._pulse_interval = max(5.0, float(pulse_interval))
		self._beep = beep
		self._speak = speak
		self._clock = clock
		self._last_sound = clock()
		self._percent: int | None = None
		self._spoken_step: tuple[str, int | None, int | None] | None = None

	def handle(self, progress: Progress) -> None:
		"""React to new progress."""
		now = self._clock()
		if self._use_beep and progress.percent is not None:
			changed = self._percent is None or abs(progress.percent - self._percent) >= 2
			if changed and (now - self._last_sound >= 0.5 or progress.percent == 100):
				self._beep(percent_to_hz(progress.percent), BEEP_MS, self._volume)
				self._percent = progress.percent
				self._last_sound = now
		elif progress.percent is None:
			self._percent = None
		if self._use_speech:
			quarter = None if progress.percent is None else progress.percent // 25
			step = (progress.stage, progress.index, quarter)
			if step != self._spoken_step:
				self._spoken_step = step
				self._speak(progress.status_line())

	def tick(self) -> None:
		"""Play a soft pulse when nothing has been heard for a while, so silence never means 'hung'."""
		now = self._clock()
		if self._use_beep and now - self._last_sound >= self._pulse_interval:
			self._beep(PULSE_HZ, PULSE_MS, max(10, self._volume - 5))
			self._last_sound = now

	def finish(self, success: bool) -> None:
		"""Play one short closing tone: high for success, low for failure."""
		if self._use_beep:
			self._beep(660.0 if success else 220.0, 50, self._volume)


def with_queue(progress: Progress, index: int | None, total: int | None) -> Progress:
	"""Attach a queue position to a progress event."""
	return replace(progress, index=index, total=total)
