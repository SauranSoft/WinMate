"""Background jobs.

Every job runs on its own daemon thread, so a hung system call can neither block NVDA nor delay
its exit. Jobs that change the system are exclusive: only one of them runs at a time.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
import itertools
import threading
import time
from typing import Any

from ..i18n import _
from .log import log
from .progress import Progress, ProgressTracker, with_queue
from .result import BusyError, OperationCancelled

Post = Callable[..., Any]


class Job:
	"""Handle given to the working function: cancellation, skipping and progress."""

	def __init__(self, key: int = 0, *, window: int = 0, on_progress: Callable[[Progress], None] | None = None) -> None:
		self.key = key
		self.window = window
		self.cancel_event = threading.Event()
		self.skip_event = threading.Event()
		self.started = time.monotonic()
		self._on_progress = on_progress
		self._queue: tuple[int | None, int | None] = (None, None)

	@property
	def cancelled(self) -> bool:
		return self.cancel_event.is_set()

	@property
	def elapsed(self) -> float:
		return time.monotonic() - self.started

	def cancel(self) -> None:
		self.cancel_event.set()

	def skip(self) -> None:
		"""Skip the current item of a queue and go on with the next one."""
		self.skip_event.set()

	def check(self) -> None:
		"""Raise OperationCancelled if the user cancelled the job."""
		if self.cancelled:
			raise OperationCancelled

	def begin_item(self, index: int, total: int) -> None:
		"""Move on to the next item of a queue."""
		self._queue = (index, total)
		self.skip_event.clear()

	def report(self, message: str, percent: int | None = None, *, stage: str = "", announce: bool = False) -> None:
		"""Publish progress. ``announce`` asks for speech whatever the progress mode is."""
		if self._on_progress is not None:
			progress = Progress(message, percent, stage or message, started=self.started, announce=announce)
			self._on_progress(with_queue(progress, *self._queue))


class _ProgressRelay:
	"""Passes progress to the GUI thread at most once per pending message.

	However fast a console program prints, the GUI thread never has more than one update waiting.
	"""

	def __init__(self, post: Post, deliver: Callable[[Progress], None]) -> None:
		self._post = post
		self._deliver = deliver
		self._lock = threading.Lock()
		self._latest: Progress | None = None

	def push(self, progress: Progress) -> None:
		with self._lock:
			pending = self._latest is not None
			if self._latest is not None and self._latest.announce:
				# The replaced message was meant to be spoken: speak this one instead.
				progress = replace(progress, announce=True)
			self._latest = progress
		if not pending:
			self._post(self._flush)

	def _flush(self) -> None:
		with self._lock:
			progress, self._latest = self._latest, None
		if progress is not None:
			self._deliver(progress)


class TaskRunner:
	"""Starts jobs and returns their results to the GUI thread through ``post``."""

	def __init__(self, post: Post, tracker: ProgressTracker) -> None:
		self._post = post
		self._tracker = tracker
		self._keys = itertools.count(1)
		self._lock = threading.Lock()
		self._jobs: dict[int, Job] = {}
		self._exclusive: int | None = None
		self._closed = False

	@property
	def busy(self) -> bool:
		"""Return True while a job that changes the system is running."""
		with self._lock:
			return self._exclusive is not None

	def start(
		self,
		work: Callable[[Job], Any],
		done: Callable[[Any, BaseException | None], None],
		*,
		exclusive: bool = False,
		window: int = 0,
		on_progress: Callable[[Progress], None] | None = None,
	) -> Job:
		"""Run ``work(job)`` in the background, then call ``done(result, error)`` on the GUI thread."""
		with self._lock:
			if self._closed:
				raise BusyError(_("WinMate is shutting down."))
			if exclusive and self._exclusive is not None:
				raise BusyError(_("Another WinMate operation is still running. Wait for it to finish or cancel it."))
			key = next(self._keys)
			relay = _ProgressRelay(self._post, on_progress) if on_progress else None

			def publish(progress: Progress) -> None:
				self._tracker.update(key, progress)
				if relay is not None:
					relay.push(progress)

			job = Job(key, window=window, on_progress=publish)
			self._jobs[key] = job
			if exclusive:
				self._exclusive = key

		def run() -> None:
			result: Any = None
			error: BaseException | None = None
			try:
				result = work(job)
			except Exception as exc:
				error = exc
			finally:
				with self._lock:
					self._jobs.pop(key, None)
					if self._exclusive == key:
						self._exclusive = None
					closed = self._closed
				self._tracker.clear(key)
			if closed:
				return
			try:
				self._post(done, result, error)
			except Exception:
				log.debug("WinMate: the result could not be delivered", exc_info=True)

		threading.Thread(target=run, name=f"WinMate-{key}", daemon=True).start()
		return job

	def shutdown(self) -> None:
		"""Cancel everything. Nothing is delivered to the GUI after this call."""
		with self._lock:
			self._closed = True
			jobs = list(self._jobs.values())
		for job in jobs:
			job.cancel()
