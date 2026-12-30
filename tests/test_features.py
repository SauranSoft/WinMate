"""WinGet parsing, cleanup, startup, services and the other features."""

from __future__ import annotations

from dataclasses import replace
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
import zipfile
from unittest import mock

from . import nvda

nvda.install()

from globalPlugins.winMate.core.elevation import ElevatedResult  # noqa: E402
from globalPlugins.winMate.core.process import ProcessResult  # noqa: E402
from globalPlugins.winMate.core.result import SecurityError, Status, WinMateError  # noqa: E402
from globalPlugins.winMate.core.tasks import Job  # noqa: E402
from globalPlugins.winMate.features import (  # noqa: E402
	cleaner,
	integrity,
	network,
	passport,
	processes,
	services,
	startup,
	tweaks,
	updates,
	winget,
)

LIST = (
	"Имя                       ИД           Версия     Доступно\n"
	"-----------------------------------------------------------\n"
	"7-Zip 26.06 (x64 edition) 7zip.7zip    26.06.00.0 \n"
	"日本語アプリ              Vendor.App   1.0        2.0\n"
)
UPGRADE = (
	"Name          Id           Version Available\n"
	"---------------------------------------------\n"
	"NCALayer v1.4 PKI.NCALayer Unknown 1.4-260825\n"
	"NVDA          NVAccess.NVDA 2026.2 2026.3\n"
	"2 upgrades available.\n"
	"\n"
	"The following packages have an upgrade available, but require explicit targeting for upgrade:\n"
	"Name    Id              Version Available\n"
	"-----------------------------------------\n"
	"Discord Discord.Discord 1.0.1   1.0.9\n"
)


class WinGetTests(unittest.TestCase):
	def client(self, *results: ProcessResult) -> winget.WinGet:
		client = winget.WinGet(list_timeout=10, install_timeout=10, locale="ru")
		self.commands: list[list[str]] = []
		answers = iter(results)

		def run(arguments, job, timeout, on_line=None):
			self.commands.append(arguments)
			return next(answers)

		client._run = run  # type: ignore[method-assign]
		return client

	def test_single_space_columns_and_wide_characters(self) -> None:
		packages = self.client(ProcessResult(0, LIST)).installed(Job())
		self.assertEqual(
			[(item.name, item.id, item.version) for item in packages],
			[("7-Zip 26.06 (x64 edition)", "7zip.7zip", "26.06.00.0"), ("日本語アプリ", "Vendor.App", "1.0")],
		)

	def test_programs_outside_the_catalogue_can_be_removed(self) -> None:
		rows = (
			"Name        Id                     Version Source",
			"---------------------------------------------",
			"UniLoad Pro ARP\\User\\X64\\{3F0}_is1 16.0.0",
			"WhatsApp    9NKSQGP7F2NH           2.26    msstore",
			"7-Zip       7zip.7zip              26.06   winget",
		)
		answer = ProcessResult(0, "\n".join(rows) + "\n")
		client = self.client(answer, answer, ProcessResult(0, ""), ProcessResult(0, ""))
		self.assertEqual([item.id for item in client.installed(Job())], ["7zip.7zip"])
		found = client.removable(Job())
		self.assertNotIn("--source", self.commands[1])
		self.assertEqual([item.name for item in found], ["UniLoad Pro", "WhatsApp", "7-Zip"])
		self.assertEqual(found[0].label(), "UniLoad Pro, 16.0.0")
		client.uninstall(found[0], Job())
		self.assertIn(found[0].id, self.commands[2])
		self.assertNotIn("--source", self.commands[2])
		client.uninstall(found[2], Job())
		self.assertIn("--source", self.commands[3])

	def test_two_tables_and_footers(self) -> None:
		packages = winget._packages(winget.parse_table(UPGRADE), available=True)
		self.assertIn(("PKI.NCALayer", "1.4-260825"), [(item.id, item.available) for item in packages])
		self.assertIn("Discord.Discord", [item.id for item in packages])
		self.assertNotIn("upgrades", " ".join(item.id for item in packages))

	def test_truncated_ids_are_marked(self) -> None:
		text = "Name Id        Version\n----------------------\nApp  Vendor.L… 1.0\n"
		(package,) = winget._packages(winget.parse_table(text))
		self.assertTrue(package.truncated)

	def test_nothing_found_is_not_an_error(self) -> None:
		self.assertEqual(self.client(ProcessResult(winget.NOT_FOUND, "x")).search("abc", Job()), [])
		with self.assertRaises(WinMateError):
			self.client(ProcessResult(0x8A15000F, "x")).search("abc", Job())

	def test_locale_fallback(self) -> None:
		client = self.client(ProcessResult(winget.NO_INSTALLER, ""), ProcessResult(0, ""))
		self.assertTrue(client.install(winget.Package("A", "Vendor.A"), Job()).ok)
		self.assertIn("--locale", self.commands[0])
		self.assertNotIn("--locale", self.commands[1])

	def test_commands_are_exact_and_use_one_source(self) -> None:
		client = self.client(ProcessResult(0, ""))
		client.install(winget.Package("Python", "Python.Python.3.13"), Job())
		command = self.commands[0]
		self.assertIn("--exact", command)
		self.assertEqual(command[command.index("--source") + 1], "winget")
		self.assertIn("PrependPath=1 Include_pip=1", command)
		self.assertNotIn("--ignore-security-hash", command)

	def test_exit_codes(self) -> None:
		run = winget.WinGet._outcome
		self.assertIs(run("A", ProcessResult(0x8A150011, ""), "done").status, Status.FAILED)
		self.assertIn("checksum", run("A", ProcessResult(0x8A150011, ""), "done").summary)
		self.assertTrue(run("A", ProcessResult(3010, ""), "done").reboot_required)
		self.assertIs(run("A", ProcessResult(1, "", skipped=True), "done").status, Status.SKIPPED)
		self.assertIs(
			run("A", ProcessResult(winget.PIN_EXISTS, ""), "done", fine=(winget.PIN_EXISTS,)).status, Status.OK
		)

	def test_nvda_and_winget_are_protected(self) -> None:
		client = self.client()
		with self.assertRaises(SecurityError):
			client.upgrade(winget.Package("NVDA", "NVAccess.NVDA"), Job())
		with self.assertRaises(SecurityError):
			client.uninstall(winget.Package("App Installer", "Microsoft.AppInstaller"), Job())

	def test_progress_does_not_depend_on_language(self) -> None:
		self.assertEqual(winget.parse_percent("  ██▒  5.00 MB / 10.0 MB"), 50)
		self.assertEqual(winget.parse_percent("  ██▒  512 КБ / 2,00 МБ"), 25)
		self.assertIsNone(winget.parse_percent("Downloading https://example.com"))
		seen = []
		job = Job(on_progress=seen.append)
		reader = winget._ProgressReader(job, "A", winget.Phase.DOWNLOAD)
		for line in ("Téléchargement en cours", "██ 1.0 MB / 2.0 MB", "██ 2.0 MB / 2.0 MB", "Hachage vérifié"):
			reader(line)
		self.assertEqual([(item.stage, item.percent) for item in seen][-1], ("install", None))

	def test_backup_file(self) -> None:
		data = {
			"Sources": [
				{
					"SourceDetails": {"Name": "winget"},
					"Packages": [{"PackageIdentifier": "A.B"}, {"PackageIdentifier": "a.b"}],
				},
				{"SourceDetails": {"Name": "msstore"}, "Packages": [{"PackageIdentifier": "9NBLGGH4NNS1"}]},
			]
		}
		with tempfile.TemporaryDirectory() as folder:
			path = Path(folder, "a.json")
			path.write_text(json.dumps(data), encoding="utf-8")
			self.assertEqual([item.id for item in winget.read_backup(path)], ["A.B"])
			data["Sources"][0]["Packages"].append({"PackageIdentifier": "--override calc"})
			path.write_text(json.dumps(data), encoding="utf-8")
			with self.assertRaises(WinMateError):
				winget.read_backup(path)

	def test_failed_export_keeps_the_old_file(self) -> None:
		with tempfile.TemporaryDirectory() as folder:
			path = Path(folder, "a.json")
			path.write_text("precious", encoding="utf-8")
			outcome = self.client(ProcessResult(1, "")).export(path, Job())
			self.assertFalse(outcome.ok)
			self.assertEqual(path.read_text(encoding="utf-8"), "precious")


class UpdateTests(unittest.TestCase):
	def data(self, version: str = "1.2.0", **changes) -> dict:
		package = self.package()
		asset = {
			"name": f"winMate-{version}.nvda-addon",
			"browser_download_url": f"https://github.com/SauranSoft/WinMate/releases/download/v{version}/winMate-{version}.nvda-addon",
			"size": len(package),
			"digest": "sha256:" + hashlib.sha256(package).hexdigest(),
		}
		return {"tag_name": f"v{version}", "body": "notes", "assets": [{**asset, **changes}]}

	@staticmethod
	def package(name: str = "winMate", version: str = "1.2.0") -> bytes:
		stream = io.BytesIO()
		with zipfile.ZipFile(stream, "w") as archive:
			archive.writestr(zipfile.ZipInfo("manifest.ini"), f"name = {name}\nversion = {version}\n")
		return stream.getvalue()

	def test_only_newer_versions(self) -> None:
		for current, found in (("1.1.0", True), ("1.2.0", False), ("1.10.0", False), ("strange", False)):
			self.assertEqual(updates.parse_release(self.data(), current) is not None, found, current)

	def test_suspicious_releases_are_ignored(self) -> None:
		for changes in (
			{"browser_download_url": "https://example.com/winMate-1.2.0.nvda-addon"},
			{"digest": None},
			{"size": 10**9},
			{"name": "other.nvda-addon"},
		):
			with self.subTest(changes):
				self.assertIsNone(updates.parse_release(self.data(**changes), "1.1.0"))
		self.assertIsNone(updates.parse_release({**self.data(), "prerelease": True}, "1.1.0"))
		self.assertIsNone(updates.parse_release([], "1.1.0"))

	def test_no_network_is_a_plain_message(self) -> None:
		with (
			mock.patch.object(updates, "_open", side_effect=OSError("down")),
			self.assertRaises(updates.ConnectionFailed),
		):
			updates.find_update("1.1.0", Job())

	def test_download_is_verified(self) -> None:
		release = updates.parse_release(self.data(), "1.1.0")
		good = self.package()
		with mock.patch.object(updates, "_open", lambda url: io.BytesIO(good)):
			path = updates.download(release, Job())
		self.assertEqual(path.read_bytes(), good)
		path.unlink()
		before = set(Path(tempfile.gettempdir()).glob("WinMate-*.nvda-addon"))
		foreign = self.package("other")
		for bad, wanted in (
			(good[:-1] + b"x", release),
			(good + b"x", release),
			(good[:-5], release),
			(foreign, replace(release, size=len(foreign), sha256=hashlib.sha256(foreign).hexdigest())),
		):
			with (
				mock.patch.object(updates, "_open", lambda url, data=bad: io.BytesIO(data)),
				self.assertRaises(WinMateError),
			):
				updates.download(wanted, Job())
		self.assertEqual(set(Path(tempfile.gettempdir()).glob("WinMate-*.nvda-addon")), before)


class CleanerTests(unittest.TestCase):
	def setUp(self) -> None:
		self.folder = Path(tempfile.mkdtemp(prefix="WinMateTest-"))
		self.addCleanup(subprocess.run, ["cmd", "/c", "rmdir", "/s", "/q", str(self.folder)], creationflags=0x08000000)

	def test_links_and_fresh_files_stay(self) -> None:
		outside, inside = self.folder / "outside", self.folder / "temp"
		(outside).mkdir()
		(inside / "sub").mkdir(parents=True)
		(outside / "precious.txt").write_text("x")
		old, new = inside / "sub" / "old.tmp", inside / "new.tmp"
		old.write_bytes(b"12345")
		subprocess.run(
			["cmd", "/c", "mklink", "/J", str(inside / "link"), str(outside)],
			capture_output=True,
			creationflags=0x08000000,
			check=True,
		)
		time.sleep(0.05)
		cutoff = time.time()
		time.sleep(0.05)
		new.write_text("x")
		self.assertEqual(cleaner.measure(inside, cutoff, Job())[:2], (1, 5))
		self.assertEqual(cleaner.clean_folder(inside, cutoff, Job()), (1, 0, 5))
		self.assertTrue(new.exists() and (outside / "precious.txt").exists() and (inside / "link").exists())
		self.assertFalse(old.exists() or (inside / "sub").exists())

	def test_root_link_is_refused(self) -> None:
		target = self.folder / "target"
		target.mkdir()
		(target / "a").write_text("x")
		link = self.folder / "root"
		subprocess.run(
			["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, creationflags=0x08000000
		)
		self.assertEqual(cleaner.clean_folder(link, time.time() + 10, Job()), (0, 0, 0))
		self.assertTrue((target / "a").exists())

	def test_files_in_use_are_not_an_error(self) -> None:
		path = self.folder / "busy.tmp"
		with path.open("w") as stream:
			stream.write("x")
			stream.flush()
			category = cleaner.Category("packageCache", "Cache", False, True, folders=(self.folder,))
			with mock.patch.object(cleaner, "_cutoff", lambda hours: time.time() + 10):
				outcome = cleaner.clean([category], Job())
		self.assertTrue(path.exists())
		self.assertTrue(outcome.ok)

	def test_temp_folder_must_look_like_temp(self) -> None:
		with mock.patch.object(cleaner.tempfile, "gettempdir", lambda: str(Path.home())):
			self.assertEqual(cleaner._user_temp(), Path(os.environ["LOCALAPPDATA"]).resolve() / "Temp")


class SystemTests(unittest.TestCase):
	def test_process_tree_skips_protected_branches(self) -> None:
		info = processes.ProcessInfo
		everything = [
			info(100, 1, "app.exe", 0, 1),
			info(101, 100, "child.exe", 0, 1),
			info(102, 100, "nvda.exe", 0, 1),
			info(103, 102, "under_nvda.exe", 0, 1),
			info(104, 100, "older.exe", 0, 1),
		]
		created = {100: 10, 101: 20, 102: 20, 103: 30, 104: 5}
		with mock.patch.object(processes, "_process_created", created.get):
			found = processes._with_children((everything[0],), everything)
		self.assertEqual(sorted(item.pid for item in found), [100, 101])

	def test_end_real_process_tree(self) -> None:
		parent = subprocess.Popen(
			["cmd.exe", "/c", "ping -n 60 127.77.0.8 >nul & rem"], creationflags=subprocess.CREATE_NO_WINDOW
		)
		time.sleep(0.6)
		mine = tuple(item for item in processes.list_processes() if item.pid == parent.pid)
		outcome = processes.end_app(processes.AppGroup("cmd.exe", "", mine, False), Job())
		parent.wait(5)
		self.assertTrue(outcome.ok, outcome)
		self.assertFalse([item for item in processes.list_processes() if parent.pid in (item.pid, item.parent)])

	def test_failed_process_list_is_an_error(self) -> None:
		with mock.patch.object(processes._wtsapi32, "WTSEnumerateProcessesExW", lambda *_args: 0):
			with self.assertRaises(WinMateError):
				processes.list_processes()

	def test_services_list(self) -> None:
		found = {item.name.lower(): item for item in services.list_services()}
		self.assertEqual(found["rpcss"].state, services.RUNNING)
		self.assertEqual(found["rpcss"].start_type, "auto")

	def test_protected_service_cannot_be_restarted(self) -> None:
		service = services.Service("Audiosrv", "Windows Audio", services.RUNNING, "auto")
		for action in ("stop", "restart"):
			with self.subTest(action), self.assertRaises(SecurityError):
				services.control(service, action, Job())

	def test_service_result_is_checked(self) -> None:
		service = services.Service("X", "X", services.RUNNING, "auto")
		with (
			mock.patch.object(services, "run_elevated", lambda *a, **k: ElevatedResult(finished=True)),
			mock.patch.object(services, "find_service", lambda name: service),
		):
			self.assertIs(services.control(service, "stop", Job()).status, Status.FAILED)

	def test_startup_record(self) -> None:
		self.assertTrue(startup.is_enabled(None))
		self.assertTrue(startup.is_enabled(startup.approved_bytes(True)))
		self.assertFalse(startup.is_enabled(startup.approved_bytes(False)))
		self.assertEqual(len(startup.approved_bytes(False)), 12)

	def test_path_analysis(self) -> None:
		entries = tweaks.analyze_path(r"C:\Windows;%SystemRoot%\;C:\no such folder", "")
		self.assertEqual(
			[(item.exists, item.duplicate) for item in entries], [(True, False), (True, True), (False, False)]
		)

	def test_windows_11_name(self) -> None:
		self.assertEqual(passport.windows_name("Windows 10 Pro", 26100), "Windows 11 Pro")
		self.assertEqual(
			passport.windows_name("Windows 10 Enterprise LTSC 2021", 19044), "Windows 10 Enterprise LTSC 2021"
		)

	def test_real_summaries(self) -> None:
		self.assertGreater(len(passport.passport(Job()).splitlines()), 7)
		self.assertTrue(any(plan.active for plan in tweaks.list_power_plans()))
		self.assertIsInstance(network.list_adapters(), list)
		self.assertIsNotNone(network.ping("127.0.0.1"))


class IntegrityTests(unittest.TestCase):
	def test_sfc(self) -> None:
		self.assertTrue(integrity.interpret_sfc(0, "[SR] Repairing 0 components\n[SR] Verify complete")[0])
		self.assertFalse(integrity.interpret_sfc(0, "[SR] Cannot repair member file")[0])
		self.assertFalse(integrity.interpret_sfc(1, "")[0])

	def test_dism(self) -> None:
		self.assertTrue(integrity.interpret_dism("CheckHealth", 0, "No component store corruption detected.")[0])
		self.assertFalse(integrity.interpret_dism("ScanHealth", 0, "The component store is repairable.")[0])
		for code, words in ((0x800F0915, "media"), (0x800F081F, "media"), (0x800F0906, "internet"), (87, "87")):
			good, text = integrity.interpret_dism("RestoreHealth", code, "Error")
			self.assertFalse(good)
			self.assertIn(words, text)


class NetworkTests(unittest.TestCase):
	def test_failed_reset_is_reported(self) -> None:
		answer = ElevatedResult(finished=True, data={"winsock": 5, "ip": 1})
		with mock.patch.object(network, "run_elevated", lambda *a, **k: answer):
			self.assertIs(network.reset_stack(Job()).status, Status.FAILED)
		answer = ElevatedResult(finished=True, data={"winsock": 0, "ip": 1})
		with mock.patch.object(network, "run_elevated", lambda *a, **k: answer):
			self.assertTrue(network.reset_stack(Job()).reboot_required)

	def test_dns_includes_ipv6_only_when_available(self) -> None:
		sent = []

		def run(name, parameters, **_options):
			sent.append(parameters["servers"])
			return ElevatedResult(finished=True)

		profile = network.dns_profiles()[1]
		for index in (0, 7):
			adapter = network.Adapter("{g}", 5, index, "Wi-Fi", "", 71, True, 0, (), (), (), False)
			with (
				mock.patch.object(network, "run_elevated", run),
				mock.patch.object(network, "list_adapters", lambda: []),
			):
				self.assertFalse(network.set_dns(adapter, profile, Job()).ok)
		self.assertEqual([len(servers) for servers in sent], [2, 4])


if __name__ == "__main__":
	unittest.main()
