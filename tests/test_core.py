"""Security rules, jobs, progress, history and the process runner."""

from __future__ import annotations

from pathlib import Path
import tempfile
import threading
import time
import unittest

from . import nvda

nvda.install()

from globalPlugins.winMate.core import process, security  # noqa: E402
from globalPlugins.winMate.core.audit import AuditLog, format_records  # noqa: E402
from globalPlugins.winMate.core.progress import Feedback, Progress, ProgressTracker, percent_to_hz  # noqa: E402
from globalPlugins.winMate.core.result import BusyError, OperationCancelled, Outcome, SecurityError, Status  # noqa: E402
from globalPlugins.winMate.core.tasks import Job, TaskRunner  # noqa: E402

PING = Path(r"C:\Windows\System32\ping.exe")


class SecurityTests(unittest.TestCase):
	def test_queries(self) -> None:
		self.assertEqual(security.check_query("  Visual Studio C++ "), "Visual Studio C++")
		for bad in ("", "--help", "/x", "a & b", "a|b", "a\nb", "$(x)", "x" * 129):
			with self.subTest(bad), self.assertRaises(SecurityError):
				security.check_query(bad)

	def test_package_ids(self) -> None:
		for good in ("7zip.7zip", "Notepad++.Notepad++", "Python.Python.3.13"):
			self.assertTrue(security.is_package_id(good), good)
		for bad in ("", "-x", "a b", "a/b", "Microsoft.VisualStudio…", 'a"b'):
			self.assertFalse(security.is_package_id(bad), bad)

	def test_ids_of_local_programs(self) -> None:
		for good in (
			"ARP\\Machine\\X64\\{1CEAC85D-2590}_is1",
			"ARP\\User\\X86\\A (b) & c",
			"MSIX\\A.B_1.0_x64__8wek",
			"9NKSQGP7F2NH",
		):
			self.assertEqual(security.check_installed_id(good), good)
			self.assertFalse(security.is_package_id(good) and "." in good, good)
		for bad in ("", "-x", "ARP\\", 'ARP\\a"b', "ARP\\long…", "MSIX\\a\nb", "HKLM\\a"):
			with self.subTest(bad), self.assertRaises(SecurityError):
				security.check_installed_id(bad)

	def test_parts_of_windows_cannot_be_removed(self) -> None:
		for name in (
			"ARP\\Machine\\X86\\NVDA",
			"MSIX\\Microsoft.WindowsStore_1.0_x64__8wekyb3d8bbwe",
			"MSIX\\Microsoft.DesktopAppInstaller_1.0_x64__8wekyb3d8bbwe",
			"MSIX\\Microsoft.VCLibs.140.00_14.0_x64__8wekyb3d8bbwe",
		):
			self.assertTrue(security.is_uninstall_protected(name), name)
		for name in ("9NKSQGP7F2NH", "ARP\\User\\X64\\App", "MSIX\\LocalSend.App_1.19_x64__jmy6"):
			self.assertFalse(security.is_uninstall_protected(name), name)

	def test_service_names(self) -> None:
		for good in ("Spooler", "MSSQL$SQLEXPRESS", "Dell Data Vault"):
			self.assertEqual(security.check_service_name(good), good)
		for bad in ("", "a;b", "a'b", "a|b", "a\nb", "-Force"):
			with self.subTest(bad), self.assertRaises(SecurityError):
				security.check_service_name(bad)

	def test_screen_readers_and_shell_are_protected(self) -> None:
		for name in (
			"nvda.exe",
			"NVDA_slave.exe",
			"nvdaHelperRemoteLoader.exe",
			"Narrator.exe",
			"lsass.exe",
			"explorer.exe",
		):
			self.assertTrue(security.is_protected_process(name, 5000), name)
		self.assertFalse(security.is_protected_process("notepad.exe", 5000))

	def test_sound_and_network_services_are_protected(self) -> None:
		for name in ("Audiosrv", "RpcSs", "Dhcp", "WinDefend"):
			self.assertTrue(security.is_protected_service(name), name)

	def test_locale(self) -> None:
		self.assertEqual(security.normalize_locale("pt_BR"), "pt-BR")
		self.assertIsNone(security.normalize_locale("Windows; rm"))

	def test_json_path(self) -> None:
		with tempfile.TemporaryDirectory() as folder:
			with self.assertRaises(SecurityError):
				security.check_json_path(Path(folder, "a.exe"), must_exist=False)
			empty = Path(folder, "a.json")
			empty.touch()
			with self.assertRaises(SecurityError):
				security.check_json_path(empty, must_exist=True)

	def test_unknown_secure_state_counts_as_secure(self) -> None:
		class Args:
			pass

		original = security.globalVars.appArgs
		try:
			security.globalVars.appArgs = Args()
			self.assertTrue(security.is_secure_desktop())
		finally:
			security.globalVars.appArgs = original


class TaskTests(unittest.TestCase):
	def setUp(self) -> None:
		self.tracker = ProgressTracker()
		self.runner = TaskRunner(lambda call, *args: call(*args), self.tracker)

	def wait(self, start, **options):
		done = threading.Event()
		answer = []
		self.runner.start(start, lambda *result: (answer.extend(result), done.set()), **options)
		self.assertTrue(done.wait(5))
		return answer

	def test_result_and_error(self) -> None:
		self.assertEqual(self.wait(lambda job: 5), [5, None])
		self.assertIsInstance(self.wait(lambda job: 1 / 0)[1], ZeroDivisionError)

	def test_only_one_change_at_a_time_but_reading_goes_on(self) -> None:
		release = threading.Event()
		self.runner.start(lambda job: release.wait(5), lambda *_result: None, exclusive=True)
		with self.assertRaises(BusyError):
			self.runner.start(lambda job: None, lambda *_result: None, exclusive=True)
		self.assertEqual(self.wait(lambda job: "read"), ["read", None])
		release.set()

	def test_cancel(self) -> None:
		def work(job: Job) -> None:
			job.cancel()
			job.check()

		self.assertIsInstance(self.wait(work)[1], OperationCancelled)

	def test_a_flood_of_progress_leaves_one_pending_update(self) -> None:
		posted: list = []
		runner = TaskRunner(lambda call, *args: posted.append((call, args)), self.tracker)
		seen: list[Progress] = []

		def work(job: Job) -> None:
			job.report("spoken", announce=True)
			for value in range(1000):
				job.report("x", value % 100)

		runner.start(work, lambda *_result: None, on_progress=seen.append)
		deadline = time.monotonic() + 5
		while len(posted) < 2 and time.monotonic() < deadline:
			time.sleep(0.01)
		self.assertEqual(len(posted), 2)
		for call, args in posted:
			call(*args)
		self.assertEqual([(item.percent, item.announce) for item in seen], [(99, True)])

	def test_nothing_is_delivered_after_shutdown(self) -> None:
		answer: list = []
		release = threading.Event()
		job = self.runner.start(lambda job: release.wait(5), lambda *result: answer.append(result))
		self.runner.shutdown()
		release.set()
		time.sleep(0.1)
		self.assertTrue(job.cancelled)
		self.assertEqual(answer, [])


class ProgressTests(unittest.TestCase):
	def test_pitch_matches_nvda(self) -> None:
		self.assertEqual((percent_to_hz(0), percent_to_hz(50), percent_to_hz(100)), (110.0, 440.0, 1760.0))

	def test_feedback_is_sparse(self) -> None:
		now = [0.0]
		beeps: list = []
		speech: list[str] = []
		feedback = Feedback(
			"both", 30, 10, beep=lambda *args: beeps.append(args), speak=speech.append, clock=lambda: now[0]
		)
		for percent in range(0, 101):
			now[0] += 0.1
			feedback.handle(Progress("Download", percent, "download"))
		self.assertLess(len(beeps), 25)
		self.assertLessEqual(len(speech), 5)
		count = len(beeps)
		now[0] += 5
		feedback.tick()
		self.assertEqual(len(beeps), count)
		now[0] += 6
		feedback.tick()
		self.assertEqual(len(beeps), count + 1)

	def test_off_is_silent(self) -> None:
		calls: list = []
		feedback = Feedback("off", 30, 5, beep=lambda *a: calls.append(a), speak=calls.append, clock=lambda: 1e9)
		feedback.handle(Progress("x", 50))
		feedback.tick()
		feedback.finish(True)
		self.assertEqual(calls, [])


class AuditTests(unittest.TestCase):
	def test_write_rotate_and_read(self) -> None:
		with tempfile.TemporaryDirectory() as folder:
			log = AuditLog(Path(folder), max_bytes=600, backups=2)
			for index in range(12):
				log.record("test", "do", f"t{index}", Outcome(Status.OK, f"line\n{index}"))
			self.assertLessEqual(len(list(Path(folder).iterdir())), 3)
			newest = log.recent(1)[0]
			self.assertEqual((newest.target, newest.summary), ("t11", "line 11"))

	def test_old_records_and_damaged_lines(self) -> None:
		with tempfile.TemporaryDirectory() as folder:
			Path(folder, "audit.jsonl").write_text(
				'{"timestamp_utc":"2026-12-09T10:00:00Z","module":"winget","action":"upgrade","target":"a",'
				'"status":"error","summary":"s","exit_code":2316632066,"old_field":1}\nbroken\n',
				encoding="utf-8",
			)
			records = AuditLog(Path(folder)).recent()
			self.assertEqual(len(records), 1)
			self.assertIn("0x8A150002", format_records(records))

	def test_switched_off(self) -> None:
		with tempfile.TemporaryDirectory() as folder:
			AuditLog(Path(folder), enabled=lambda: False).record("a", "b", "c", Outcome(Status.OK, "d"))
			self.assertEqual(list(Path(folder).iterdir()), [])


class ProcessTests(unittest.TestCase):
	def test_output_cleaning(self) -> None:
		lines = [
			process.strip_ansi(line) for line in ("\x1b[?25l   - ", "   \\ ", "Ready", "██░░ 50%", "", "", "Result")
		]
		self.assertEqual(process.clean_output(lines), "Ready\n\nResult")

	def test_exit_code_and_lines(self) -> None:
		seen: list[str] = []
		result = process.run(PING, ["-n", "1", "127.0.0.1"], job=Job(), timeout=20, on_line=seen.append, encoding="oem")
		self.assertEqual(result.exit_code, 0)
		self.assertTrue(any("127.0.0.1" in line for line in seen))

	def test_timeout_and_skip(self) -> None:
		result = process.run(PING, ["-n", "30", "127.0.0.1"], job=Job(), timeout=0.5, encoding="oem")
		self.assertTrue(result.timed_out)
		job = Job()
		job.skip()
		self.assertTrue(process.run(PING, ["-n", "30", "127.0.0.1"], job=job, timeout=20, encoding="oem").skipped)

	def test_cancel_stops_children(self) -> None:
		job = Job()
		threading.Timer(0.7, job.cancel).start()
		marker = "127.77.0.9"
		shell = Path(r"C:\Windows\System32\cmd.exe")
		result = process.run(shell, ["/c", f"ping -n 30 {marker}"], job=job, timeout=20, encoding="oem")
		self.assertTrue(result.cancelled)
		self.assertLess(result.duration, 5)

	def test_line_breaks_are_rejected(self) -> None:
		with self.assertRaises(SecurityError):
			process.run(PING, ["a\nb"], job=Job(), timeout=1)


if __name__ == "__main__":
	unittest.main()
