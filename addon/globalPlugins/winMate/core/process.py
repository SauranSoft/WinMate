"""Runs console programs without a window, with live output, cancellation and a timeout."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import os
from pathlib import Path
import queue
import re
import subprocess
import threading
import time

from .security import check_arguments
from .tasks import Job

_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-_])")
_BAR = re.compile(r"[\u2580-\u259f]")
_SPINNER = re.compile(r"^[\s\-\\|/]*$")
MAX_OUTPUT_LINES = 20_000

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateJobObjectW.restype = wintypes.HANDLE
_kernel32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
_kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
_kernel32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
_kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)


@dataclass(frozen=True)
class ProcessResult:
	"""Outcome of a console program."""

	exit_code: int
	output: str
	cancelled: bool = False
	skipped: bool = False
	timed_out: bool = False
	duration: float = 0.0

	@property
	def interrupted(self) -> bool:
		return self.cancelled or self.skipped or self.timed_out


class _JobObject:
	"""Groups a process with its children so that cancelling stops all of them.

	The job is not killed on close: a program that an installer starts on purpose keeps running.
	"""

	def __init__(self, process: subprocess.Popen[bytes]) -> None:
		self._process = process
		self._handle = _kernel32.CreateJobObjectW(None, None)
		if self._handle and not _kernel32.AssignProcessToJobObject(self._handle, int(process._handle)):  # type: ignore[attr-defined]
			self.close()

	def terminate(self) -> None:
		if self._handle:
			_kernel32.TerminateJobObject(self._handle, 1)
		if self._process.poll() is None:
			try:
				self._process.kill()
			except OSError:
				pass

	def close(self) -> None:
		if self._handle:
			_kernel32.CloseHandle(self._handle)
			self._handle = None


def strip_ansi(text: str) -> str:
	return _ANSI.sub("", text)


def clean_output(lines: Sequence[str]) -> str:
	"""Drop progress bars and spinners, keep everything meaningful."""
	kept: list[str] = []
	for line in lines:
		text = line.rstrip()
		if _BAR.search(text) or (text.strip() and _SPINNER.match(text) and len(text.strip()) < 4):
			continue
		if not text and (not kept or not kept[-1]):
			continue
		kept.append(text)
	return "\n".join(kept).strip("\n")


def _read_lines(stream, encoding: str, put: Callable[[str | None], None]) -> None:
	"""Split raw output at CR and LF: progress bars are redrawn with a bare CR."""
	import codecs

	decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
	pending = ""
	try:
		while chunk := stream.read1(8192):
			pending += decoder.decode(chunk)
			*lines, pending = re.split(r"\r\n|\r|\n", pending)
			for line in lines:
				put(line)
		if pending:
			put(pending)
	except (OSError, ValueError):
		pass
	finally:
		put(None)
		stream.close()


def run(
	executable: Path,
	arguments: Sequence[str],
	*,
	job: Job,
	timeout: float,
	on_line: Callable[[str], None] | None = None,
	encoding: str = "utf-8",
) -> ProcessResult:
	"""Run a program without a shell or a console window and collect its output."""
	command = [str(executable), *check_arguments(list(arguments))]
	started = time.monotonic()
	process = subprocess.Popen(
		command,
		stdin=subprocess.DEVNULL,
		stdout=subprocess.PIPE,
		stderr=subprocess.STDOUT,
		creationflags=subprocess.CREATE_NO_WINDOW,
		cwd=os.environ.get("SystemRoot") or None,
	)
	group = _JobObject(process)
	lines: queue.Queue[str | None] = queue.Queue()
	threading.Thread(target=_read_lines, args=(process.stdout, encoding, lines.put), daemon=True).start()

	collected: list[str] = []
	cancelled = skipped = timed_out = False
	exited_at: float | None = None
	try:
		while True:
			try:
				raw = lines.get(timeout=0.1)
				if raw is None:
					break
				line = strip_ansi(raw)
				if len(collected) < MAX_OUTPUT_LINES:
					collected.append(line)
				if on_line is not None and line.strip():
					on_line(line)
			except queue.Empty:
				pass
			if job.cancelled:
				cancelled = True
			elif job.skip_event.is_set():
				skipped = True
			elif time.monotonic() - started > timeout:
				timed_out = True
			if cancelled or skipped or timed_out:
				group.terminate()
				break
			# A child that inherited the pipe must not keep us waiting after the program has ended.
			if process.poll() is not None:
				exited_at = exited_at or time.monotonic()
				if time.monotonic() - exited_at > 3:
					break
		try:
			exit_code = process.wait(timeout=15)
		except subprocess.TimeoutExpired:
			group.terminate()
			exit_code = -1
	except BaseException:
		group.terminate()
		raise
	finally:
		group.close()
	return ProcessResult(
		exit_code=exit_code & 0xFFFFFFFF,
		output=clean_output(collected),
		cancelled=cancelled,
		skipped=skipped,
		timed_out=timed_out,
		duration=time.monotonic() - started,
	)
